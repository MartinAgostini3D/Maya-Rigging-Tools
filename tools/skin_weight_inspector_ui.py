"""Análisis y selección de vértices con Skin Weight Inspector en Maya 2026.1."""

from array import array
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from math import hypot, tan

from maya import cmds
from maya.OpenMayaUI import MQtUtil
from PySide6 import QtCore, QtWidgets
from shiboken6 import delete, wrapInstance

from .skin_weight_inspector import SkinWeightInspection, inspect_mesh


WINDOW_NAME = "skinWeightInspectorDialog"
HEADERS = ("Severidad", "Código", "SkinCluster", "Vértice", "Influencia", "Descripción")
SEVERITY_LABELS = {"error": "Error", "warning": "Advertencia", "info": "Información"}
SEVERITY_PRIORITY = {"info": 0, "warning": 1, "error": 2}
DETAIL_RADIUS_FRACTION = 0.025
MIN_CAMERA_DISTANCE = 0.05
MIN_NEAR_CLIP = 0.01


def _inspect_selection() -> SkinWeightInspection:
    selection = cmds.ls(selection=True, long=True) or []
    if not selection:
        raise ValueError("Selecciona una malla o su transform en Maya.")
    if len(selection) != 1:
        raise ValueError("Selecciona exactamente un objeto DAG.")
    path = selection[0]
    if not path.startswith("|") or "." in path:
        raise ValueError("Selecciona un objeto DAG completo, como una malla o su transform.")
    return inspect_mesh(path)


def _short_name(path):
    return path.rsplit("|", 1)[-1].lstrip(":")


@dataclass(frozen=True)
class _MeshSignature:
    uuid: str
    vertex_count: int
    topology: bytes


def _mesh_signature(path):
    from maya.api import OpenMaya as om

    try:
        dag = om.MSelectionList().add(path).getDagPath(0)
        if dag.fullPathName() != path or not dag.node().hasFn(om.MFn.kMesh):
            raise ValueError("La ruta ya no identifica la shape analizada.")
        mesh = om.MFnMesh(dag)
        face_sizes, vertex_ids = mesh.getVertices()
        digest = sha256(array("i", face_sizes))
        digest.update(array("i", vertex_ids))
        return _MeshSignature(mesh.uuid().asString(), mesh.numVertices, digest.digest())
    except (RuntimeError, ValueError, TypeError) as exc:
        raise ValueError(f"No se pudo verificar la malla «{path}». Vuelve a analizar la selección.") from exc


def _select_report_vertex(path, vertex, signature):
    current = _mesh_signature(path)
    if not 0 <= vertex < current.vertex_count:
        raise ValueError(f"El vértice {vertex} ya no existe. Vuelve a analizar la selección.")
    if current != signature:
        raise ValueError("La malla ha cambiado desde el análisis. Vuelve a analizar la selección.")
    cmds.select(f"{path}.vtx[{vertex}]", replace=True)


@contextmanager
def _temporary_view_edit():
    """Preserve scene and undo state around synchronous edits to owned resources."""
    was_modified = cmds.file(query=True, modified=True)
    undo_enabled = cmds.undoInfo(query=True, state=True)
    if undo_enabled:
        cmds.undoInfo(stateWithoutFlush=False)
    try:
        yield
    finally:
        try:
            if not was_modified and cmds.file(query=True, modified=True):
                cmds.file(modified=False)
        finally:
            if undo_enabled:
                cmds.undoInfo(stateWithoutFlush=True)


class _InspectionCamera:
    """Owns a non-renderable camera and deletes its exact DAG node."""

    def __init__(self):
        from maya.api import OpenMaya as om

        camera = om.MFnCamera()
        camera.create()
        transform = om.MFnTransform(camera.parent(0))
        self._transform = om.MObjectHandle(transform.object())
        try:
            transform.setDoNotWrite(True)
            transform.setName("skinWeightInspectionCamera#")
            camera.setDoNotWrite(True)
            camera.findPlug("renderable", False).setBool(False)
            self._shape = om.MObjectHandle(camera.object())
            self._base_focal_length = camera.focalLength
            self._base_field_of_view = min(camera.horizontalFieldOfView(), camera.verticalFieldOfView())
        except Exception:
            self.close()
            raise

    def is_valid(self):
        return all(handle.isValid() and handle.isAlive() for handle in (self._transform, self._shape))

    def path(self):
        from maya.api import OpenMaya as om

        return om.MDagPath.getAPathTo(self._shape.object()).fullPathName()

    def frame_vertex(self, mesh_path, vertex):
        from maya.api import OpenMaya as om

        dag = om.MSelectionList().add(mesh_path).getDagPath(0)
        mesh = om.MFnMesh(dag)
        target = mesh.getPoint(vertex, om.MSpace.kWorld)
        bounds = mesh.boundingBox
        bounds.transformUsing(dag.inclusiveMatrix())
        diagonal = hypot(bounds.width, bounds.height, bounds.depth)
        radius = diagonal * DETAIL_RADIUS_FRACTION
        distance = max(radius / tan(self._base_field_of_view / 2.0), MIN_CAMERA_DISTANCE)

        back = mesh.getVertexNormal(vertex, False, om.MSpace.kWorld)
        if back.length() < 1e-8:
            back = om.MVector(0.5, 0.35, 1.0)
        back.normalize()
        rotation = om.MVector(0.0, 0.0, 1.0).rotateTo(back)
        transform = om.MFnTransform(om.MDagPath.getAPathTo(self._transform.object()))
        transform.setRotation(rotation, om.MSpace.kTransform)
        transform.setTranslation(om.MVector(target) + back * distance, om.MSpace.kWorld)
        camera = om.MFnCamera(self._shape.object())
        camera.centerOfInterest = distance
        camera.setNearFarClippingPlanes(
            max(distance / 1000.0, MIN_NEAR_CLIP), max(diagonal * 2.0, distance * 30.0),
        )

    def set_zoom(self, factor):
        from maya.api import OpenMaya as om

        om.MFnCamera(self._shape.object()).focalLength = self._base_focal_length * factor

    def close(self):
        from maya.api import OpenMaya as om

        if self._transform.isValid() and self._transform.isAlive():
            modifier = om.MDagModifier()
            modifier.deleteNode(self._transform.object())
            modifier.doIt()


class _VertexViewer:
    """Owns one floating Maya window, its native model panel and camera."""

    def __init__(self):
        self._window = None
        self._panel = None
        self._camera = None
        self._zoom_control = None
        self._vertex_label = None

    def inspect(self, mesh_path, vertex):
        with _temporary_view_edit():
            try:
                if (self._window is None or not cmds.window(self._window, exists=True)
                        or not cmds.modelPanel(self._panel, exists=True)
                        or self._camera is None or not self._camera.is_valid()):
                    self.close()
                    self._create()
                cmds.modelPanel(self._panel, edit=True, camera=self._camera.path(), menuBarVisible=False)
                self._camera.frame_vertex(mesh_path, vertex)
                cmds.text(self._vertex_label, edit=True, label=f"Vértice {vertex}")
                if not cmds.window(self._window, query=True, visible=True):
                    cmds.showWindow(self._window)
            except Exception:
                self.close()
                raise

    def _create(self):
        self._camera = _InspectionCamera()
        self._window = cmds.window(title="Vista de vértice · Skin Weight Inspector",
                                   widthHeight=(640, 480), retain=False)
        camera = self._camera
        cmds.scriptJob(uiDeleted=(self._window, lambda: self._window_deleted(camera)), runOnce=True)
        layout = cmds.formLayout(parent=self._window)
        self._zoom_control = cmds.floatSliderGrp(
            parent=layout, label="Acercamiento", field=True, adjustableColumn=3,
            minValue=0.75, maxValue=2.0, fieldMinValue=0.75, fieldMaxValue=2.0,
            value=1.0, precision=2, changeCommand=self._change_zoom,
        )
        self._vertex_label = cmds.text(parent=layout, label="", align="right")
        pane = cmds.paneLayout(parent=layout)
        cmds.formLayout(
            layout, edit=True,
            attachForm=[
                (self._zoom_control, "top", 4), (self._zoom_control, "left", 4),
                (self._vertex_label, "top", 7), (self._vertex_label, "right", 8),
                (pane, "left", 0),
                (pane, "right", 0), (pane, "bottom", 0),
            ],
            attachControl=[
                (self._zoom_control, "right", 8, self._vertex_label),
                (pane, "top", 4, self._zoom_control),
            ],
        )
        self._panel = cmds.modelPanel(parent=pane)
        editor = cmds.modelPanel(self._panel, query=True, modelEditor=True)
        cmds.modelEditor(editor, edit=True, allObjects=False)
        cmds.modelEditor(editor, edit=True, displayAppearance="smoothShaded",
                         selectionHiliteDisplay=True, polymeshes=True, grid=False)
        try:
            cmds.modelEditor(editor, edit=True, activeComponentsXray=True)
        except (RuntimeError, TypeError) as exc:
            cmds.warning(f"No se pudo activar el modo X-Ray de componentes del visor. {exc}")
        pointer = MQtUtil.findWindow(self._window)
        if pointer:
            widget = wrapInstance(int(pointer), QtWidgets.QWidget)
            widget.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)

    def _change_zoom(self, *_):
        if self._zoom_control is None or self._camera is None or not self._camera.is_valid():
            return
        try:
            factor = cmds.floatSliderGrp(self._zoom_control, query=True, value=True)
            with _temporary_view_edit():
                self._camera.set_zoom(factor)
        except (RuntimeError, ValueError, TypeError) as exc:
            cmds.warning(f"No se pudo cambiar el acercamiento del visor. {exc}")

    def _window_deleted(self, camera):
        if camera is not self._camera:
            return
        self._window = self._panel = self._zoom_control = self._vertex_label = None
        with _temporary_view_edit():
            self._delete_camera()

    def _delete_camera(self):
        if self._camera is not None:
            self._camera.close()
            self._camera = None

    def close(self):
        if self._window is None and self._camera is None:
            return
        with _temporary_view_edit():
            try:
                if self._window is not None and cmds.window(self._window, exists=True):
                    cmds.deleteUI(self._window, window=True)
            finally:
                self._window = self._panel = self._zoom_control = self._vertex_label = None
                self._delete_camera()


@dataclass(frozen=True)
class _IssueRow:
    severity: str
    code: str
    cluster: str
    vertex: int | None
    influences: tuple[str, ...]
    description: str


def _inspection_rows(inspection):
    rows = []
    if inspection.diagnostic is not None:
        diagnostic = inspection.diagnostic
        severity = "info" if diagnostic.code == "NO_SKIN_CLUSTER" else "error"
        rows.append(_IssueRow(severity, diagnostic.code, "", None, (), diagnostic.description))
    for cluster in inspection.clusters:
        if cluster.diagnostic is not None:
            diagnostic = cluster.diagnostic
            rows.append(_IssueRow("error", diagnostic.code, cluster.skin_cluster, None, (), diagnostic.description))
            continue
        if cluster.report is None:
            continue
        for issue in cluster.report.issues:
            influences = tuple(cluster.report.influence_paths[index] for index in issue.influence_indices)
            rows.append(_IssueRow(
                issue.severity, issue.code, cluster.skin_cluster,
                issue.vertex_index, influences, issue.description,
            ))
    return sorted(rows, key=lambda row: (
        row.cluster, row.vertex is None, row.vertex, row.code,
        row.influences, row.severity, row.description,
    ))


class IssuesModel(QtCore.QAbstractTableModel):
    """Presenta las incidencias por skinCluster y conserva sus rutas completas."""

    def __init__(self, parent):
        super().__init__(parent)
        self._source_rows = ()
        self._rows = ()

    def set_rows(self, rows):
        self._source_rows = tuple(rows)
        self._replace_rows(self._source_rows)

    def _replace_rows(self, rows):
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def sort(self, column, order=QtCore.Qt.SortOrder.AscendingOrder):
        descending = order == QtCore.Qt.SortOrder.DescendingOrder
        if column == -1:
            ordered = self._source_rows
        elif column == 3:
            indexed = sorted(
                (row for row in self._source_rows if row.vertex is not None),
                key=lambda row: row.vertex,
                reverse=descending,
            )
            # Keep diagnostics and other rows without a vertex at the end in both directions.
            indexed.extend(row for row in self._source_rows if row.vertex is None)
            ordered = tuple(indexed)
        else:
            keys = {
                0: lambda row: SEVERITY_PRIORITY[row.severity],
                1: lambda row: row.code.casefold(),
                2: lambda row: row.cluster.casefold(),
                4: lambda row: tuple(_short_name(path).casefold() for path in row.influences),
                5: lambda row: row.description.casefold(),
            }
            if column not in keys:
                return
            ordered = tuple(sorted(self._source_rows, key=keys[column], reverse=descending))
        if ordered != self._rows:
            self._replace_rows(ordered)

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def vertex_at(self, index):
        if index.isValid() and index.model() is self and 0 <= index.row() < len(self._rows):
            return self._rows[index.row()].vertex
        return None

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if orientation == QtCore.Qt.Orientation.Horizontal and role == QtCore.Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(HEADERS):
                return HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            if column == 4:
                return ", ".join(map(_short_name, row.influences)) or "—"
            return (
                SEVERITY_LABELS[row.severity], row.code, row.cluster or "—",
                row.vertex if row.vertex is not None else "—", None, row.description,
            )[column]
        if role == QtCore.Qt.ItemDataRole.ToolTipRole:
            if column == 4:
                return "\n".join(row.influences) or None
            return (None, row.code, row.cluster or None, None, None, row.description)[column]
        return None


class SkinWeightInspectorDialog(QtWidgets.QDialog):
    """Analiza la selección explícitamente y muestra el informe de pesos."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName(WINDOW_NAME)
        self.setWindowTitle("Skin Weight Inspector")
        self.setWindowFlag(QtCore.Qt.WindowType.WindowContextHelpButtonHint, False)
        self.resize(1040, 460)
        self._viewer = _VertexViewer()

        self.selection_button = QtWidgets.QPushButton("Analizar selección")
        self.selection_button.clicked.connect(self._analyze_selection)
        self.mesh_summary = QtWidgets.QLabel()
        self.mesh_summary.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.issue_summary = QtWidgets.QLabel()
        self.status = QtWidgets.QLabel("Selecciona una malla o su transform para analizar sus pesos.")
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)

        self.model = IssuesModel(self)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.model)
        self.table.doubleClicked.connect(self._select_issue_vertex)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSortIndicator(-1, QtCore.Qt.SortOrder.AscendingOrder)
        self.table.setSortingEnabled(True)
        for column, width in enumerate((105, 220, 145, 65, 150)):
            self.table.setColumnWidth(column, width)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.selection_button, alignment=QtCore.Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.mesh_summary)
        layout.addWidget(self.issue_summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._set_results()

    def _set_results(self, inspection=None):
        rows = [] if inspection is None else _inspection_rows(inspection)
        self._selection_target = None
        if inspection is not None and any(row.vertex is not None for row in rows):
            signature = _mesh_signature(inspection.mesh_path)
            if signature.vertex_count != inspection.vertex_count:
                raise ValueError("La malla ha cambiado durante el análisis. Vuelve a analizar la selección.")
            self._selection_target = (inspection.mesh_path, signature)
        counts = Counter(row.severity for row in rows)
        sorting_enabled = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        try:
            self.model.set_rows(rows)
        finally:
            self.table.setSortingEnabled(sorting_enabled)
        if inspection is None:
            self.mesh_summary.setText("Malla: —    ·    Vértices: —    ·    SkinClusters: —")
            self.mesh_summary.setToolTip("")
        else:
            self.mesh_summary.setText(
                f"Malla: {_short_name(inspection.mesh_path)}    ·    Vértices: {inspection.vertex_count}"
                f"    ·    SkinClusters: {len(inspection.clusters)}"
            )
            self.mesh_summary.setToolTip(inspection.mesh_path)
        self.issue_summary.setText(
            f"Total: {len(rows)}    ·    Errores: {counts['error']}    ·    "
            f"Advertencias: {counts['warning']}    ·    Información: {counts['info']}"
        )
        return len(rows)

    def _select_issue_vertex(self, index):
        vertex = self.model.vertex_at(index)
        if vertex is None or self._selection_target is None:
            return
        path, signature = self._selection_target
        try:
            _select_report_vertex(path, vertex, signature)
        except (RuntimeError, ValueError, TypeError) as exc:
            self.status.setText(f"No se pudo seleccionar el vértice {vertex}. {exc}")
            return
        try:
            self._viewer.inspect(path, vertex)
        except Exception as exc:
            self.status.setText(f"Vértice {vertex} seleccionado. No se pudo abrir el visor. {exc}")
            return
        self.status.setText(f"Vértice {vertex} seleccionado en «{_short_name(path)}».")

    def closeEvent(self, event):
        try:
            self._viewer.close()
        except Exception as exc:
            self.status.setText(f"No se pudo cerrar el visor de inspección. {exc}")
            event.ignore()
            return
        super().closeEvent(event)

    def _analyze_selection(self):
        self._set_results()
        self.status.setText("Analizando selección…")
        self.selection_button.setEnabled(False)
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            count = self._set_results(_inspect_selection())
        except Exception as exc:
            self.status.setText(f"No se pudo completar el análisis. {exc}")
        else:
            self.status.setText("Análisis completado." if count else "No se encontraron incidencias.")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.selection_button.setEnabled(True)


def show():
    """Abre o recupera la ventana en la sesión interactiva de Maya."""
    pointer = MQtUtil.mainWindow()
    if not pointer:
        raise RuntimeError("Abre Skin Weight Inspector desde una sesión interactiva de Maya.")

    parent = wrapInstance(int(pointer), QtWidgets.QWidget)
    dialog = parent.findChild(QtWidgets.QDialog, WINDOW_NAME)
    if dialog is not None and type(dialog) is not SkinWeightInspectorDialog:
        if not dialog.close():
            raise RuntimeError("No se pudo cerrar la versión anterior de Skin Weight Inspector.")
        delete(dialog)
        dialog = None
    if dialog is None:
        dialog = SkinWeightInspectorDialog(parent)
    dialog.showNormal()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
