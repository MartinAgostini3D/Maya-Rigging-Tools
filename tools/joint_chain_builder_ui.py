"""Interfaz de Joint Chain Builder para Autodesk Maya 2026.1.

Con Maya_2026 en sys.path, llama a tools.joint_chain_builder_ui.show()
desde la pestaña Python del Script Editor de Maya.
"""

from maya.OpenMayaUI import MQtUtil
from PySide6 import QtCore, QtWidgets
from shiboken6 import wrapInstance

from .joint_chain_builder import build_joint_chain


WINDOW_NAME = "jointChainBuilderDialog"


class JointChainBuilderDialog(QtWidgets.QDialog):
    """Recoge los parámetros y muestra el resultado del motor de rigging."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName(WINDOW_NAME)
        self.setWindowTitle("Joint Chain Builder")
        self.setWindowFlag(QtCore.Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(340)

        self.prefix = QtWidgets.QLineEdit("cadena")
        self.prefix.setToolTip("Empieza por una letra ASCII o un guion bajo. Admite también dígitos.")

        self.joint_count = QtWidgets.QSpinBox()
        self.joint_count.setRange(2, 20)
        self.joint_count.setValue(5)

        self.spacing = QtWidgets.QDoubleSpinBox()
        self.spacing.setDecimals(4)
        self.spacing.setRange(0.0001, 1000000.0)
        self.spacing.setValue(1.0)
        self.spacing.setToolTip("Distancia entre joints en las unidades lineales de la escena.")

        self.axis = QtWidgets.QComboBox()
        self.axis.addItems(["X", "Y", "Z"])

        form = QtWidgets.QFormLayout()
        form.addRow("&Prefijo", self.prefix)
        form.addRow("&Número de joints", self.joint_count)
        form.addRow("&Separación", self.spacing)
        form.addRow("&Eje", self.axis)

        create_button = QtWidgets.QPushButton("Crear cadena de joints")
        create_button.clicked.connect(self._create_chain)

        self.status = QtWidgets.QLabel()
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(create_button)
        layout.addWidget(self.status)

    def _create_chain(self):
        try:
            paths = build_joint_chain(
                joint_count=self.joint_count.value(),
                prefix=self.prefix.text(),
                spacing=self.spacing.value(),
                axis=self.axis.currentText(),
            )
        except Exception as exc:
            self.status.setText(f"No se pudo crear la cadena. {exc}")
        else:
            root_name = paths[0].rsplit("|", 1)[-1].lstrip(":")
            self.status.setText(f"Cadena creada: {len(paths)} joints. Raíz: {root_name}.")
        self.status.show()


def show():
    """Abre o recupera el diálogo en la sesión interactiva de Maya."""
    pointer = MQtUtil.mainWindow()
    if not pointer:
        raise RuntimeError("Abre Joint Chain Builder desde una sesión interactiva de Maya.")

    parent = wrapInstance(int(pointer), QtWidgets.QWidget)
    dialog = parent.findChild(QtWidgets.QDialog, WINDOW_NAME)
    if dialog is None:
        dialog = JointChainBuilderDialog(parent)
    dialog.showNormal()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
