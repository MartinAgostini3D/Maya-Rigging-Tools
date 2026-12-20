"""Pruebas de selección en Maya standalone y del diálogo en Qt sin pantalla."""

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RiggingInspectorUiTests(unittest.TestCase):
    def test_qt_dialog_in_offscreen_process(self):
        # Maya standalone already owns a QGuiApplication, which cannot host widgets.
        result = subprocess.run(
            [sys.executable, "-B", __file__],
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, repr(result.stdout + result.stderr))

    def test_real_dag_selection_is_used_without_scene_changes(self):
        from maya import cmds
        from tools import rigging_inspector_ui as ui

        cmds.file(new=True, force=True)
        root = cmds.createNode("transform", name="rig", skipSelect=True)
        cmds.createNode("joint", name="solo", parent=root, skipSelect=True)
        cmds.createNode("joint", name="outside", skipSelect=True)
        cmds.select(root, replace=True)
        cmds.file(modified=False)

        def snapshot():
            return (
                cmds.ls(selection=True, long=True),
                sorted(cmds.ls(dag=True, long=True)),
                cmds.getAttr("|rig|solo.scale"),
                cmds.file(query=True, modified=True),
            )

        before = snapshot()
        issues = ui._inspect_selection()
        self.assertEqual([(issue.code, issue.node_path) for issue in issues], [
            ("ISOLATED_JOINT", "|rig|solo"),
        ])
        self.assertEqual(snapshot(), before)


if __name__ == "__main__":
    from PySide6 import QtCore, QtWidgets
    from shiboken6 import getCppPointer
    from tools import rigging_inspector
    from tools.rigging_inspector import Issue

    app = QtWidgets.QApplication(["rigging-inspector-tests", "-platform", "offscreen"])

    class QtImportTests(unittest.TestCase):
        def test_import_has_no_effects(self):
            import runpy
            import maya

            before = app.topLevelWidgets()
            with patch.object(maya, "cmds", Mock(), create=True) as maya_cmds:
                with patch.object(rigging_inspector, "inspect_joints") as inspect:
                    runpy.run_module("tools.rigging_inspector_ui")
                inspect.assert_not_called()
                self.assertEqual(maya_cmds.mock_calls, [])
            self.assertEqual(app.topLevelWidgets(), before)

    class QtDialogTests(unittest.TestCase):
        def setUp(self):
            from tools import rigging_inspector_ui as ui

            self.ui = ui
            self.parent = QtWidgets.QMainWindow()
            self.addCleanup(self.parent.close)
            self.addCleanup(self.parent.deleteLater)
            pointer = lambda: getCppPointer(self.parent)[0]
            self.enterContext(patch.object(ui, "MQtUtil", SimpleNamespace(mainWindow=pointer)))
            self.cmds = self.enterContext(patch.object(ui, "cmds"))
            self.inspect = self.enterContext(patch.object(ui, "inspect_joints"))
            self.dialog = ui.show()
            self.addCleanup(self.dialog.close)

        def test_single_window_can_be_reopened(self):
            self.assertIs(self.ui.show(), self.dialog)
            self.assertIs(self.dialog.parentWidget(), self.parent)
            self.dialog.close()
            self.assertIs(self.ui.show(), self.dialog)
            self.inspect.assert_not_called()
            self.assertEqual(self.cmds.mock_calls, [])

        def test_updates_results_counters_and_preserves_original_data(self):
            description = "Descripción completa de la incidencia, sin recortes. " * 5
            source = [
                Issue("C", "info", "|z", "Info"),
                Issue("A", "warning", "|a|rig:joint", description),
                Issue("B", "error", "|a|rig:joint", "Error"),
            ]
            self.inspect.return_value = source
            self.dialog.scene_button.click()
            self.inspect.assert_called_once_with()
            model = self.dialog.model
            self.assertEqual(model.rowCount(), 3)
            self.assertEqual([model.index(row, 1).data() for row in range(3)], ["A", "B", "C"])
            joint_index = model.index(0, 2)
            self.assertEqual(joint_index.data(), "rig:joint")
            self.assertEqual(joint_index.data(QtCore.Qt.ItemDataRole.ToolTipRole), "|a|rig:joint")
            self.assertEqual(joint_index.data(QtCore.Qt.ItemDataRole.UserRole), "|a|rig:joint")
            self.assertEqual(model.index(0, 3).data(), description)
            for text in ("Total: 3", "Errores: 1", "Advertencias: 1", "Información: 1"):
                self.assertIn(text, self.dialog.summary.text())
            self.assertEqual([issue.code for issue in source], ["C", "A", "B"])
            self.inspect.return_value = []
            self.dialog.scene_button.click()
            self.assertEqual(model.rowCount(), 0)
            self.assertIn("Total: 0", self.dialog.summary.text())

        def test_single_dag_selection_is_forwarded_with_its_full_path(self):
            self.cmds.ls.return_value = ["|rig|joint"]
            self.inspect.return_value = []
            self.dialog.selection_button.click()
            self.inspect.assert_called_once_with(root="|rig|joint")
            self.cmds.ls.assert_called_once_with(selection=True, long=True)
            self.assertEqual(len(self.cmds.mock_calls), 1)

        def test_invalid_selection_never_runs_analysis(self):
            for selection in ([], ["|one", "|two"], ["utility"], ["|mesh.vtx[0]"]):
                with self.subTest(selection=selection):
                    self.cmds.ls.return_value = selection
                    self.dialog.selection_button.click()
                    self.assertIn("Selecciona", self.dialog.status.text())
                    self.assertEqual(self.dialog.model.rowCount(), 0)
            self.inspect.assert_not_called()

        def test_engine_error_is_visible_and_clears_previous_results(self):
            self.inspect.return_value = [Issue("X", "warning", "|joint", "Aviso")]
            self.dialog.scene_button.click()
            self.inspect.side_effect = RuntimeError("Fallo simulado")
            self.dialog.scene_button.click()
            self.assertTrue(self.dialog.isVisible())
            self.assertIn("Fallo simulado", self.dialog.status.text())
            self.assertEqual(self.dialog.model.rowCount(), 0)
            self.assertIn("Total: 0", self.dialog.summary.text())

    unittest.main(defaultTest=("QtImportTests", "QtDialogTests"), verbosity=2)
