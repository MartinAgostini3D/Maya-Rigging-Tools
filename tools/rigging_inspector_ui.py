"""Interfaz de solo lectura de Rigging Inspector para Maya 2026.1."""

from collections import Counter

from maya import cmds
from maya.OpenMayaUI import MQtUtil
from PySide6 import QtCore, QtWidgets
from shiboken6 import wrapInstance

from .rigging_inspector import inspect_joints


WINDOW_NAME = "riggingInspectorDialog"
HEADERS = ("Severidad", "Código", "Joint", "Descripción")
SEVERITY_LABELS = {"error": "Error", "warning": "Advertencia", "info": "Información"}


def _inspect_selection():
    selection = cmds.ls(selection=True, long=True) or []
    if len(selection) != 1:
        raise ValueError("Selecciona exactamente un nodo DAG en Maya.")
    path = selection[0]
    if not path.startswith("|") or "." in path:
        raise ValueError("Selecciona un nodo DAG completo, como un joint o un grupo.")
    return inspect_joints(root=path)


class IssuesModel(QtCore.QAbstractTableModel):
    """Presenta las incidencias y conserva sus datos completos."""

    def __init__(self, parent):
        super().__init__(parent)
        self._issues = []

    def set_issues(self, issues):
        ordered = sorted(issues, key=lambda item: (item.node_path, item.code, item.severity, item.description))
        counts = Counter(item.severity for item in ordered)
        self.beginResetModel()
        self._issues = ordered
        self.endResetModel()
        return len(ordered), counts

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self._issues)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if orientation == QtCore.Qt.Orientation.Horizontal and role == QtCore.Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return super().headerData(section, orientation, role)

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        issue = self._issues[index.row()]
        column = index.column()
        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            return (
                SEVERITY_LABELS[issue.severity],
                issue.code,
                issue.node_path.rsplit("|", 1)[-1].lstrip(":"),
                issue.description,
            )[column]
        if role == QtCore.Qt.ItemDataRole.ToolTipRole:
            return (None, issue.code, issue.node_path, issue.description)[column]
        if role == QtCore.Qt.ItemDataRole.UserRole:
            return issue.node_path
        return None


class RiggingInspectorDialog(QtWidgets.QDialog):
    """Presenta los resultados del inspector sin editar la escena."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName(WINDOW_NAME)
        self.setWindowTitle("Rigging Inspector")
        self.setWindowFlag(QtCore.Qt.WindowType.WindowContextHelpButtonHint, False)
        self.resize(860, 440)

        self.scene_button = QtWidgets.QPushButton("Analizar escena")
        self.selection_button = QtWidgets.QPushButton("Analizar selección")
        self.scene_button.clicked.connect(self._analyze_scene)
        self.selection_button.clicked.connect(self._analyze_selection)
        actions = QtWidgets.QHBoxLayout()
        actions.addWidget(self.scene_button)
        actions.addWidget(self.selection_button)
        actions.addStretch()

        self.summary = QtWidgets.QLabel()
        self.status = QtWidgets.QLabel("Elige el alcance del análisis.")
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)

        self.model = IssuesModel(self)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(QtCore.Qt.TextElideMode.ElideNone)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((105, 215, 150)):
            self.table.setColumnWidth(column, width)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(actions)
        layout.addWidget(self.summary)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self._display_issues([])

    def _display_issues(self, issues):
        total, counts = self.model.set_issues(issues)
        self.summary.setText(
            f"Total: {total}    ·    Errores: {counts['error']}    ·    "
            f"Advertencias: {counts['warning']}    ·    Información: {counts['info']}"
        )
        self.table.resizeRowsToContents()
        return total

    def _analyze(self, inspect):
        try:
            total = self._display_issues(inspect())
        except Exception as exc:
            self._display_issues([])
            self.status.setText(f"No se pudo completar el análisis. {exc}")
        else:
            self.status.setText("Análisis completado." if total else "No se encontraron incidencias.")

    def _analyze_scene(self):
        self._analyze(inspect_joints)

    def _analyze_selection(self):
        self._analyze(_inspect_selection)


def show():
    """Abre o recupera el diálogo desde la sesión interactiva de Maya."""
    pointer = MQtUtil.mainWindow()
    if not pointer:
        raise RuntimeError("Abre Rigging Inspector desde una sesión interactiva de Maya.")

    parent = wrapInstance(int(pointer), QtWidgets.QWidget)
    dialog = parent.findChild(QtWidgets.QDialog, WINDOW_NAME)
    if dialog is None:
        dialog = RiggingInspectorDialog(parent)
    dialog.showNormal()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
