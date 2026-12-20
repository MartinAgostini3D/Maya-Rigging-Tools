"""Pruebas de Skin Weight Inspector en Maya standalone y Qt sin pantalla."""

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class SkinWeightInspectorUiTests(unittest.TestCase):
    def test_qt_checks_in_offscreen_process(self):
        # Maya standalone owns a QGuiApplication, so widgets need a separate process.
        result = subprocess.run(
            [sys.executable, "-B", __file__], capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, repr(result.stdout + result.stderr))

    def test_real_shape_and_transform_selection_preserve_scene(self):
        from maya import cmds
        from tools.skin_weight_inspector_ui import _inspect_selection

        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        mesh, = cmds.polyPlane(name="body", sx=1, sy=1, constructionHistory=False)
        shape, = cmds.listRelatives(mesh, shapes=True, fullPath=True)
        joint = cmds.createNode("joint", name="rootJoint", skipSelect=True)
        skin, = cmds.skinCluster(joint, mesh, toSelectedBones=True, normalizeWeights=0)
        cmds.skinPercent(skin, f"{mesh}.vtx[0]", transformValue=[(joint, 0.5)], normalize=False)

        def snapshot():
            return (
                cmds.ls(selection=True, long=True),
                sorted(cmds.ls(dependencyNodes=True, long=True)),
                sorted(cmds.listConnections(skin, connections=True, plugs=True)),
                cmds.skinPercent(skin, f"{mesh}.vtx[0]", query=True, value=True),
                cmds.file(query=True, modified=True),
            )

        for path in (f"|{mesh}", shape):
            with self.subTest(path=path):
                cmds.select(path, replace=True)
                cmds.file(modified=False)
                before = snapshot()
                result = _inspect_selection()
                self.assertEqual(result.mesh_path, shape)
                issue, = result.clusters[0].report.issues
                self.assertEqual((issue.code, issue.vertex_index), ("NON_NORMALIZED_WEIGHTS", 0))
                self.assertEqual(snapshot(), before)

    def test_selecting_real_vertex_preserves_weights_geometry_and_scene(self):
        from maya import cmds
        from maya.api import OpenMaya as om
        from tools.skin_weight_inspector_ui import _mesh_signature, _select_report_vertex

        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        mesh, = cmds.polyPlane(name="body", sx=1, sy=1, constructionHistory=False)
        shape, = cmds.listRelatives(mesh, shapes=True, fullPath=True)
        joint = cmds.createNode("joint", name="rootJoint", skipSelect=True)
        skin, = cmds.skinCluster(joint, mesh, toSelectedBones=True, normalizeWeights=0)
        cmds.skinPercent(skin, f"{mesh}.vtx[2]", transformValue=[(joint, 0.5)], normalize=False)
        cmds.select(joint, replace=True)
        cmds.file(modified=False)

        def scene_state():
            return (
                _mesh_signature(shape),
                cmds.xform(f"{shape}.vtx[*]", query=True, objectSpace=True, translation=True),
                cmds.skinPercent(skin, f"{mesh}.vtx[2]", query=True, value=True),
                sorted(cmds.listConnections(skin, connections=True, plugs=True)),
                sorted(cmds.ls(dependencyNodes=True, long=True)),
                cmds.file(query=True, modified=True),
            )

        before = scene_state()
        _select_report_vertex(shape, 2, before[0])
        active = om.MGlobal.getActiveSelectionList()
        self.assertEqual(active.length(), 1)
        path, component = active.getComponent(0)
        self.assertEqual(path.fullPathName(), shape)
        self.assertEqual(list(om.MFnSingleIndexedComponent(component).getElements()), [2])
        self.assertEqual(scene_state(), before)

    def test_topology_change_with_same_vertex_count_rejects_old_incidence(self):
        from maya import cmds
        from tools.skin_weight_inspector_ui import _mesh_signature, _select_report_vertex

        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        mesh, = cmds.polyPlane(name="body", sx=1, sy=1, constructionHistory=False)
        shape, = cmds.listRelatives(mesh, shapes=True, fullPath=True)
        signature = _mesh_signature(shape)
        cmds.polyTriangulate(shape, constructionHistory=False)
        cmds.select(mesh, replace=True)
        before = cmds.ls(selection=True, long=True)
        current = _mesh_signature(shape)
        self.assertEqual(current.vertex_count, signature.vertex_count)
        self.assertNotEqual(current.topology, signature.topology)
        with self.assertRaisesRegex(ValueError, "malla ha cambiado"):
            _select_report_vertex(shape, 2, signature)
        self.assertEqual(cmds.ls(selection=True, long=True), before)

    def test_temporary_camera_centers_real_vertices_without_leaving_scene_changes(self):
        from maya import cmds
        from maya.api import OpenMaya as om
        from tools.skin_weight_inspector_ui import _InspectionCamera, _temporary_view_edit

        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        mesh, = cmds.polyPlane(name="body", sx=1, sy=1, constructionHistory=False)
        shape, = cmds.listRelatives(mesh, shapes=True, fullPath=True)
        cmds.move(3, 4, 5, mesh)

        def existing_cameras():
            return {
                path: (
                    cmds.xform(path.rsplit("|", 1)[0], query=True, worldSpace=True, matrix=True),
                    cmds.getAttr(f"{path}.centerOfInterest"),
                )
                for path in cmds.ls(type="camera", long=True)
            }

        previous = existing_cameras()
        selection = cmds.ls(selection=True, long=True)
        cmds.file(modified=False)
        undo_state = tuple(cmds.undoInfo(query=True, **{flag: True})
                           for flag in ("state", "undoQueueEmpty", "redoQueueEmpty", "undoName"))
        camera = None
        try:
            with _temporary_view_edit():
                camera = _InspectionCamera()
            path = camera.path()
            dag = om.MSelectionList().add(path).getDagPath(0)
            fn = om.MFnCamera(dag)
            self.assertFalse(fn.canBeWritten())
            self.assertFalse(om.MFnDependencyNode(fn.parent(0)).canBeWritten())
            self.assertFalse(fn.findPlug("renderable", False).asBool())
            for vertex in (0, 2):
                with self.subTest(vertex=vertex), _temporary_view_edit():
                    camera.frame_vertex(shape, vertex)
                    eye = fn.eyePoint(om.MSpace.kWorld)
                    center = eye + fn.viewDirection(om.MSpace.kWorld) * fn.centerOfInterest
                    target = cmds.pointPosition(f"{shape}.vtx[{vertex}]", world=True)
                    for value, expected in zip((center.x, center.y, center.z), target):
                        self.assertAlmostEqual(value, expected)
                    self.assertGreater(fn.centerOfInterest, fn.nearClippingPlane)
                    self.assertLess(fn.centerOfInterest, fn.farClippingPlane)
            self.assertFalse(cmds.file(query=True, modified=True))
        finally:
            if camera is not None:
                with _temporary_view_edit():
                    camera.close()
        self.assertEqual(existing_cameras(), previous)
        self.assertEqual(cmds.ls(selection=True, long=True), selection)
        self.assertFalse(cmds.file(query=True, modified=True))
        self.assertEqual(tuple(cmds.undoInfo(query=True, **{flag: True})
                               for flag in ("state", "undoQueueEmpty", "redoQueueEmpty", "undoName")), undo_state)

    def test_initial_frame_scales_with_mesh_and_fov_and_zoom_is_optical(self):
        from math import hypot, tan

        from maya import cmds
        from maya.api import OpenMaya as om
        from tools.skin_weight_inspector_ui import _InspectionCamera, _temporary_view_edit

        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        meshes = [cmds.polyPlane(width=size, height=size, sx=1, sy=1, constructionHistory=False)[0]
                  for size in (0.001, 10, 100)]
        cmds.file(modified=False)
        with _temporary_view_edit():
            camera = _InspectionCamera()
            try:
                fn = om.MFnCamera(om.MSelectionList().add(camera.path()).getDagPath(0))
                fov = min(fn.horizontalFieldOfView(), fn.verticalFieldOfView())
                focal_length = fn.focalLength
                for mesh, size in zip(meshes, (0.001, 10, 100)):
                    with self.subTest(size=size):
                        shape, = cmds.listRelatives(mesh, shapes=True, fullPath=True)
                        camera.frame_vertex(shape, 0)
                        diagonal = hypot(size, size)
                        self.assertAlmostEqual(
                            fn.centerOfInterest, max(diagonal * 0.025 / tan(fov / 2.0), 0.05),
                            places=5,
                        )
                        if size >= 10:
                            self.assertLess(fn.centerOfInterest, diagonal * 0.18)
                        self.assertLess(fn.nearClippingPlane, fn.centerOfInterest * 0.5)
                        self.assertGreater(fn.farClippingPlane, diagonal + fn.centerOfInterest)

                dag = om.MSelectionList().add(shape).getDagPath(0)
                normal = om.MFnMesh(dag).getVertexNormal(0, False, om.MSpace.kWorld)
                self.assertAlmostEqual(fn.viewDirection(om.MSpace.kWorld) * normal, -1.0)
                eye = fn.eyePoint(om.MSpace.kWorld)
                clipping = (fn.nearClippingPlane, fn.farClippingPlane)
                camera.set_zoom(1.5)
                self.assertAlmostEqual(fn.focalLength, focal_length * 1.5)
                self.assertLess(fn.verticalFieldOfView(), fov)
                self.assertEqual(fn.eyePoint(om.MSpace.kWorld), eye)
                self.assertEqual((fn.nearClippingPlane, fn.farClippingPlane), clipping)
                camera.frame_vertex(shape, 2)
                self.assertAlmostEqual(fn.focalLength, focal_length * 1.5)
            finally:
                camera.close()
        self.assertFalse(cmds.file(query=True, modified=True))

    def test_installed_maya_documents_native_highlight_flags(self):
        from maya import cmds

        help_text = cmds.help("modelEditor")
        self.assertIn("-activeComponentsXray", help_text)
        self.assertIn("-selectionHiliteDisplay", help_text)


class VertexViewerLifecycleTests(unittest.TestCase):
    def setUp(self):
        from tools import skin_weight_inspector_ui as ui

        self.viewer = ui._VertexViewer()
        self.camera = Mock()
        self.camera.path.return_value = "|tempCamera|tempCameraShape"
        self.camera.is_valid.return_value = True
        self.cmds = self.enterContext(patch.object(ui, "cmds"))
        self.create_camera = self.enterContext(patch.object(ui, "_InspectionCamera", return_value=self.camera))
        self.enterContext(patch.object(ui, "MQtUtil", SimpleNamespace(findWindow=lambda _: None)))
        self.cmds.file.return_value = False
        self.cmds.undoInfo.return_value = True
        self.cmds.window.side_effect = lambda *args, **flags: (
            True if flags.get("exists") else self.cmds.showWindow.called if flags.get("query") else "viewerWindow"
        )
        self.cmds.formLayout.return_value = "viewerLayout"
        self.cmds.paneLayout.return_value = "viewerPane"
        self.cmds.text.return_value = "vertexLabel"
        self.cmds.floatSliderGrp.side_effect = lambda *args, **flags: 1.5 if flags.get("query") else "zoom"
        self.cmds.modelPanel.side_effect = lambda *args, **flags: (
            True if flags.get("exists") else "viewerEditor" if flags.get("query") else "viewerPanel"
        )

    def test_native_panel_reuses_window_and_frames_each_selected_vertex(self):
        self.viewer.inspect("|body|bodyShape", 2)
        self.viewer.inspect("|body|bodyShape", 7)
        self.create_camera.assert_called_once_with()
        self.cmds.paneLayout.assert_called_once_with(parent="viewerLayout")
        self.cmds.modelPanel.assert_any_call(parent="viewerPane")
        self.assertEqual(self.cmds.modelEditor.call_args_list, [
            call("viewerEditor", edit=True, allObjects=False),
            call("viewerEditor", edit=True, displayAppearance="smoothShaded",
                 selectionHiliteDisplay=True, polymeshes=True, grid=False),
            call("viewerEditor", edit=True, activeComponentsXray=True),
        ])
        self.cmds.setAttr.assert_not_called()
        self.cmds.editDisplayLayerMembers.assert_not_called()
        self.assertEqual(self.camera.frame_vertex.call_args_list, [
            call("|body|bodyShape", 2), call("|body|bodyShape", 7),
        ])
        self.assertEqual(self.cmds.text.call_args_list, [
            call(parent="viewerLayout", label="", align="right"),
            call("vertexLabel", edit=True, label="Vértice 2"),
            call("vertexLabel", edit=True, label="Vértice 7"),
        ])
        self.cmds.scriptJob.assert_called_once()
        self.assertTrue(self.cmds.scriptJob.call_args.kwargs["runOnce"])
        for args, flags in self.cmds.modelPanel.call_args_list:
            if flags.get("edit"):
                self.assertEqual(args, ("viewerPanel",))
                self.assertEqual(flags["camera"], "|tempCamera|tempCameraShape")
        self.cmds.showWindow.assert_called_once_with("viewerWindow")
        self.cmds.setFocus.assert_not_called()

    def test_zoom_control_only_updates_the_owned_camera(self):
        self.viewer.inspect("|body|bodyShape", 2)
        change_zoom = self.cmds.floatSliderGrp.call_args.kwargs["changeCommand"]
        change_zoom(1.5)
        self.camera.set_zoom.assert_called_once_with(1.5)
        self.cmds.floatSliderGrp.assert_called_with("zoom", query=True, value=True)
        self.cmds.undoInfo.assert_called_with(stateWithoutFlush=True)
        self.viewer.close()
        change_zoom(1.5)
        self.camera.set_zoom.assert_called_once_with(1.5)

    def test_native_window_close_deletes_camera_independently(self):
        self.viewer.inspect("|body|bodyShape", 2)
        _, deleted = self.cmds.scriptJob.call_args.kwargs["uiDeleted"]
        deleted()
        self.viewer.close()
        self.camera.close.assert_called_once_with()
        self.cmds.deleteUI.assert_not_called()

    def test_explicit_close_consumes_the_window_cleanup_callback_once(self):
        self.viewer.inspect("|body|bodyShape", 2)
        window, deleted = self.cmds.scriptJob.call_args.kwargs["uiDeleted"]
        self.cmds.deleteUI.side_effect = lambda *args, **kwargs: deleted()
        self.viewer.close()
        self.viewer.close()
        self.cmds.deleteUI.assert_called_once_with(window, window=True)
        self.cmds.scriptJob.assert_called_once()
        self.camera.close.assert_called_once_with()

    def test_unsupported_xray_keeps_the_native_viewer_running(self):
        def model_editor(editor, **flags):
            if flags.get("activeComponentsXray"):
                raise RuntimeError("Opción no disponible")

        self.cmds.modelEditor.side_effect = model_editor
        self.viewer.inspect("|body|bodyShape", 2)
        self.cmds.warning.assert_called_once()
        self.assertIn("modo X-Ray", self.cmds.warning.call_args.args[0])
        self.cmds.showWindow.assert_called_once_with("viewerWindow")
        self.cmds.deleteUI.assert_not_called()
        self.camera.close.assert_not_called()

    def test_panel_creation_failure_cleans_up_and_restores_undo(self):
        self.cmds.modelPanel.side_effect = RuntimeError("Fallo de panel")
        with self.assertRaisesRegex(RuntimeError, "Fallo de panel"):
            self.viewer.inspect("|body|bodyShape", 2)
        self.cmds.deleteUI.assert_called_once_with("viewerWindow", window=True)
        self.camera.close.assert_called_once_with()
        self.cmds.undoInfo.assert_called_with(stateWithoutFlush=True)


if __name__ == "__main__":
    from PySide6 import QtCore, QtTest, QtWidgets
    from shiboken6 import getCppPointer, isValid
    from tools import skin_weight_inspector
    from tools.skin_weight_inspector import SkinWeightInspection
    from tools.skin_weight_rules import RuleOptions, WeightIssue, WeightReport

    app = QtWidgets.QApplication(["skin-weight-inspector-tests", "-platform", "offscreen"])
    shape_path = "|character|body|bodyShape"

    class QtImportTests(unittest.TestCase):
        def test_import_does_not_open_windows_or_query_maya(self):
            import runpy
            import maya

            before = app.topLevelWidgets()
            with patch.object(maya, "cmds", Mock(), create=True) as maya_cmds:
                with patch.object(skin_weight_inspector, "inspect_mesh") as inspect:
                    runpy.run_module("tools.skin_weight_inspector_ui")
                maya_cmds.assert_not_called()
                self.assertEqual(maya_cmds.mock_calls, [])
                inspect.assert_not_called()
            self.assertEqual(app.topLevelWidgets(), before)

    class QtDialogTests(unittest.TestCase):
        def setUp(self):
            from tools import skin_weight_inspector_ui as ui

            self.ui = ui
            self.parent = QtWidgets.QMainWindow()
            self.addCleanup(self.parent.deleteLater)
            self.addCleanup(self.parent.close)
            main_window = SimpleNamespace(mainWindow=lambda: getCppPointer(self.parent)[0])
            self.enterContext(patch.object(ui, "MQtUtil", main_window))
            self.cmds = self.enterContext(patch.object(ui, "cmds"))
            self.inspect = self.enterContext(patch.object(ui, "inspect_mesh"))
            self.viewer = Mock()
            self.enterContext(patch.object(ui, "_VertexViewer", return_value=self.viewer))
            self.signature = self.enterContext(patch.object(ui, "_mesh_signature"))
            self.signature.side_effect = lambda path: ui._MeshSignature(
                "mesh-id", self.inspect.return_value.vertex_count, b"topology",
            )
            self.dialog = ui.show()
            self.addCleanup(lambda: self.dialog.close() if isValid(self.dialog) else None)
            self.cmds.ls.return_value = [shape_path]

        def inspection(self, *clusters, diagnostic=None):
            return SkinWeightInspection(shape_path, 4, RuleOptions(), clusters, diagnostic)

        def sort_fixture(self):
            paths = ("|rig|zJoint", "|rig|aJoint")
            a_report = WeightReport(paths, 15, 0, True, (
                WeightIssue("C", "error", "Gamma", 2, (0,)),
                WeightIssue("A", "warning", "Alfa", 10, (1,)),
            ))
            z_report = WeightReport(paths, 15, 0, True, (
                WeightIssue("B", "info", "Beta", 3, (1,)),
            ))
            diagnostic = SimpleNamespace(code="D", description="Diagnóstico sin vértice.")
            return SkinWeightInspection(shape_path, 15, RuleOptions(), (
                SimpleNamespace(skin_cluster="zSkin", report=z_report, diagnostic=None),
                SimpleNamespace(skin_cluster="aSkin", report=a_report, diagnostic=None),
                SimpleNamespace(skin_cluster="diagnosticSkin", report=None, diagnostic=diagnostic),
            ))

        def table_values(self, column, role=QtCore.Qt.ItemDataRole.DisplayRole):
            model = self.dialog.model
            return [model.index(row, column).data(role) for row in range(model.rowCount())]

        def test_window_is_parented_reused_and_reopened_without_analysis(self):
            self.assertIs(self.dialog.parentWidget(), self.parent)
            self.assertIs(self.ui.show(), self.dialog)
            self.dialog.close()
            self.assertFalse(self.dialog.isVisible())
            self.assertIs(self.ui.show(), self.dialog)
            self.assertTrue(self.dialog.isVisible())
            self.inspect.assert_not_called()
            self.assertEqual(self.cmds.mock_calls, [])

        def test_selected_dag_path_is_forwarded_without_changing_selection(self):
            self.inspect.return_value = self.inspection()
            self.dialog.selection_button.click()
            self.cmds.ls.assert_called_once_with(selection=True, long=True)
            self.assertEqual(len(self.cmds.mock_calls), 1)
            self.inspect.assert_called_once_with(shape_path)
            self.assertIn("No se encontraron incidencias", self.dialog.status.text())

        def test_invalid_selections_display_clear_messages(self):
            for selection, message in (
                ([], "Selecciona una malla"),
                (["|meshA", "|meshB"], "exactamente un objeto DAG"),
                (["time1"], "objeto DAG completo"),
                (["|mesh|shape.vtx[0]"], "objeto DAG completo"),
            ):
                with self.subTest(selection=selection):
                    self.cmds.ls.return_value = selection
                    self.dialog.selection_button.click()
                    self.assertIn(message, self.dialog.status.text())
                    self.assertEqual(self.dialog.model.rowCount(), 0)
            self.inspect.assert_not_called()

        def test_no_skin_cluster_is_a_visible_informational_diagnostic(self):
            diagnostic = SimpleNamespace(code="NO_SKIN_CLUSTER", description="La malla no tiene skinCluster.")
            self.inspect.return_value = self.inspection(diagnostic=diagnostic)
            self.dialog.selection_button.click()
            self.assertEqual(self.dialog.model.index(0, 1).data(), "NO_SKIN_CLUSTER")
            self.assertIn("SkinClusters: 0", self.dialog.mesh_summary.text())
            self.assertIn("Información: 1", self.dialog.issue_summary.text())

        def test_table_keeps_clusters_separate_and_shows_full_paths_in_tooltips(self):
            paths = ("|rig|jointA", "|rig|jointB")
            weights = WeightReport(paths, 4, 0, True, (
                WeightIssue("SMALL_WEIGHTS", "warning", "Peso pequeño.", 2, (0, 1)),
                WeightIssue("ZERO_EFFECTIVE_WEIGHT", "error", "Peso cero.", 0),
            ))
            diagnostic = SimpleNamespace(
                code="UNVERIFIED_VERTEX_MAPPING", description="Correspondencia sin verificar.",
            )
            contradictory = SimpleNamespace(skin_cluster="zSkin", report=weights, diagnostic=diagnostic)
            valid = SimpleNamespace(skin_cluster="aSkin", report=weights, diagnostic=None)
            self.inspect.return_value = self.inspection(contradictory, valid)
            self.dialog.selection_button.click()
            model = self.dialog.model
            self.assertEqual(model.rowCount(), 3)
            self.assertEqual([model.index(row, 1).data() for row in range(3)], [
                "ZERO_EFFECTIVE_WEIGHT", "SMALL_WEIGHTS", "UNVERIFIED_VERTEX_MAPPING",
            ])
            self.assertEqual([model.index(row, 2).data() for row in range(3)], ["aSkin", "aSkin", "zSkin"])
            self.assertEqual(model.index(0, 3).data(), 0)
            self.assertEqual(model.index(1, 4).data(), "jointA, jointB")
            self.assertEqual(model.index(1, 4).data(QtCore.Qt.ItemDataRole.ToolTipRole), "\n".join(paths))
            self.assertEqual(self.dialog.mesh_summary.toolTip(), shape_path)
            for text in ("bodyShape", "Vértices: 4", "SkinClusters: 2"):
                self.assertIn(text, self.dialog.mesh_summary.text())
            for text in ("Total: 3", "Errores: 2", "Advertencias: 1", "Información: 0"):
                self.assertIn(text, self.dialog.issue_summary.text())

        def test_clears_previous_results_before_analysis_and_keeps_window_on_error(self):
            self.inspect.return_value = self.inspection(
                diagnostic=SimpleNamespace(code="NO_SKIN_CLUSTER", description="Sin skinCluster."),
            )
            self.dialog.selection_button.click()
            self.assertEqual(self.dialog.model.rowCount(), 1)

            def fail_after_check(path):
                self.assertEqual(self.dialog.model.rowCount(), 0)
                self.assertEqual(self.dialog.mesh_summary.toolTip(), "")
                raise RuntimeError("Fallo simulado")

            self.inspect.side_effect = fail_after_check
            self.dialog.selection_button.click()
            self.assertIn("Fallo simulado", self.dialog.status.text())
            self.assertTrue(self.dialog.isVisible())
            self.assertTrue(self.dialog.selection_button.isEnabled())
            self.assertIsNone(QtWidgets.QApplication.overrideCursor())

        def test_header_click_toggles_numeric_vertex_order_with_missing_values_last(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            header = self.dialog.table.horizontalHeader()
            x = header.sectionViewportPosition(3) + header.sectionSize(3) // 2
            position = QtCore.QPoint(x, header.height() // 2)
            ascending = QtCore.Qt.SortOrder.AscendingOrder
            descending = QtCore.Qt.SortOrder.DescendingOrder
            orders = {
                ascending: [2, 3, 10, "—"],
                descending: [10, 3, 2, "—"],
            }
            QtTest.QTest.mouseClick(header.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=position)
            self.assertEqual(header.sortIndicatorSection(), 3)
            first_order = header.sortIndicatorOrder()
            self.assertEqual(self.table_values(3), orders[first_order])
            QtTest.QTest.mouseClick(header.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=position)
            self.assertNotEqual(header.sortIndicatorOrder(), first_order)
            self.assertEqual(self.table_values(3), orders[header.sortIndicatorOrder()])
            self.cmds.ls.assert_called_once_with(selection=True, long=True)
            self.assertEqual(len(self.cmds.mock_calls), 1)

        def test_sorting_all_columns_keeps_row_values_and_tooltips_together(self):
            source = self.sort_fixture()
            self.inspect.return_value = source
            self.dialog.selection_button.click()
            expected = {
                0: ["B", "A", "C", "D"],
                1: ["A", "B", "C", "D"],
                2: ["C", "A", "D", "B"],
                4: ["D", "A", "B", "C"],
                5: ["A", "B", "D", "C"],
            }
            for column, codes in expected.items():
                with self.subTest(column=column):
                    self.dialog.table.sortByColumn(column, QtCore.Qt.SortOrder.AscendingOrder)
                    self.assertEqual(self.table_values(1), codes)
                    self.dialog.table.sortByColumn(column, QtCore.Qt.SortOrder.DescendingOrder)
                    # Equal keys retain their original deterministic order.
                    descending = {0: ["C", "D", "A", "B"], 2: ["B", "D", "C", "A"], 4: ["C", "A", "B", "D"]}
                    self.assertEqual(self.table_values(1), descending.get(column, list(reversed(codes))))

            self.dialog.table.sortByColumn(1, QtCore.Qt.SortOrder.AscendingOrder)
            model = self.dialog.model
            self.assertEqual([model.index(0, column).data() for column in range(6)], [
                "Advertencia", "A", "aSkin", 10, "aJoint", "Alfa",
            ])
            self.assertEqual(model.index(0, 4).data(QtCore.Qt.ItemDataRole.ToolTipRole), "|rig|aJoint")
            self.assertEqual(model.index(0, 5).data(QtCore.Qt.ItemDataRole.ToolTipRole), "Alfa")
            self.assertEqual(self.dialog.mesh_summary.toolTip(), shape_path)
            self.assertEqual([issue.code for issue in source.clusters[1].report.issues], ["C", "A"])

        def test_reanalysis_restores_active_sort_after_rebuilding_rows(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            table = self.dialog.table
            table.sortByColumn(3, QtCore.Qt.SortOrder.DescendingOrder)
            observed = []
            self.dialog.model.modelAboutToBeReset.connect(lambda: observed.append(table.isSortingEnabled()))
            report = WeightReport((), 20, 0, True, (
                WeightIssue("NEW_A", "warning", "Otra incidencia.", 2),
                WeightIssue("NEW_B", "warning", "Otra incidencia.", 12),
            ))
            self.inspect.return_value = self.inspection(
                SimpleNamespace(skin_cluster="newSkin", report=report, diagnostic=None),
            )
            self.dialog.selection_button.click()
            self.assertFalse(observed[0])
            self.assertTrue(table.isSortingEnabled())
            self.assertEqual(table.horizontalHeader().sortIndicatorSection(), 3)
            self.assertEqual(table.horizontalHeader().sortIndicatorOrder(), QtCore.Qt.SortOrder.DescendingOrder)
            self.assertEqual(self.table_values(3), [12, 2])
            self.assertEqual(self.table_values(1), ["NEW_B", "NEW_A"])

        def test_only_double_click_selects_vertex_from_full_analyzed_shape_path(self):
            self.cmds.ls.return_value = ["|character|body"]
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            self.cmds.select.assert_not_called()
            self.signature.assert_called_once_with(shape_path)
            table = self.dialog.table
            index = self.dialog.model.index(0, 1)
            position = table.visualRect(index).center()
            QtTest.QTest.mouseClick(table.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=position)
            self.cmds.select.assert_not_called()
            QtTest.QTest.mouseDClick(table.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=position)
            self.cmds.select.assert_called_once_with(f"{shape_path}.vtx[2]", replace=True)
            self.viewer.inspect.assert_called_once_with(shape_path, 2)
            self.assertTrue(self.dialog.isVisible())

        def test_double_click_uses_sorted_rows_regardless_of_column(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            table = self.dialog.table
            for column, expected in ((0, 3), (1, 10), (2, 2), (3, 2), (5, 10)):
                with self.subTest(column=column):
                    self.cmds.select.reset_mock()
                    table.sortByColumn(column, QtCore.Qt.SortOrder.AscendingOrder)
                    self.cmds.select.assert_not_called()
                    table.doubleClicked.emit(self.dialog.model.index(0, column))
                    self.cmds.select.assert_called_once_with(f"{shape_path}.vtx[{expected}]", replace=True)
            self.cmds.select.reset_mock()
            table.sortByColumn(4, QtCore.Qt.SortOrder.DescendingOrder)
            table.doubleClicked.emit(self.dialog.model.index(0, 4))
            self.cmds.select.assert_called_once_with(f"{shape_path}.vtx[2]", replace=True)

        def test_double_click_on_diagnostic_does_not_query_or_select_mesh(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            row = self.table_values(1).index("D")
            self.signature.reset_mock()
            self.dialog.table.doubleClicked.emit(self.dialog.model.index(row, 5))
            self.signature.assert_not_called()
            self.cmds.select.assert_not_called()
            self.viewer.inspect.assert_not_called()

        def test_missing_mesh_or_vertex_leaves_selection_intact(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            for state, message in (
                (ValueError("No se pudo verificar la malla."), "No se pudo verificar la malla"),
                (self.ui._MeshSignature("mesh-id", 2, b"topology"), "ya no existe"),
                (self.ui._MeshSignature("different-id", 15, b"topology"), "malla ha cambiado"),
            ):
                with self.subTest(state=state):
                    self.signature.side_effect = [state]
                    self.dialog.table.doubleClicked.emit(self.dialog.model.index(0, 1))
                    self.assertIn(message, self.dialog.status.text())
                    self.cmds.select.assert_not_called()
                    self.viewer.inspect.assert_not_called()
                    self.assertTrue(self.dialog.isVisible())

        def test_closing_inspector_closes_viewer_and_stale_dialog_is_rebuilt(self):
            self.dialog.close()
            self.viewer.close.assert_called_once_with()
            with patch.object(self.ui, "SkinWeightInspectorDialog", type(
                "UpdatedDialog", (self.ui.SkinWeightInspectorDialog,), {},
            )):
                current = self.ui.show()
            self.addCleanup(current.close)
            self.assertIsNot(current, self.dialog)
            self.assertEqual(len(self.parent.findChildren(QtWidgets.QDialog, self.ui.WINDOW_NAME)), 1)

        def test_viewer_failure_keeps_inspector_open_and_reports_error(self):
            self.inspect.return_value = self.sort_fixture()
            self.dialog.selection_button.click()
            self.viewer.inspect.side_effect = RuntimeError("Fallo de panel")
            self.dialog.table.doubleClicked.emit(self.dialog.model.index(0, 1))
            self.assertTrue(self.dialog.isVisible())
            self.assertIn("No se pudo abrir el visor", self.dialog.status.text())

    unittest.main(defaultTest=("QtImportTests", "QtDialogTests"), verbosity=2)
