"""Motor de Joint Chain Builder para Autodesk Maya 2026.1."""

import math
from numbers import Real
import re

from maya import cmds


def build_joint_chain(joint_count: int, prefix: str, spacing: float, axis: str) -> list[str]:
    """Crea una cadena desde el origen y devuelve sus rutas DAG de raíz a punta.

    ``joint_count`` debe ser un entero positivo. ``prefix`` debe comenzar por
    una letra ASCII o un guion bajo y solo puede contener letras ASCII,
    dígitos y guiones bajos. Los nombres siguen el patrón ``prefijo_01`` y se
    crean en el espacio de nombres raíz.

    ``spacing`` es una distancia positiva y finita en las unidades lineales
    de la escena. ``axis`` admite X, Y o Z, también en minúscula. El eje define
    la dirección de la cadena. Los joints conservan su orientación inicial.

    Lanza ValueError para entradas inválidas o nombres ocupados y RuntimeError
    si Maya no puede construir la cadena. Ejecutar en el hilo principal de Maya.
    En una sesión interactiva agrupa la operación si Undo está habilitado.
    """
    if isinstance(joint_count, bool) or not isinstance(joint_count, int) or joint_count < 1:
        raise ValueError("El número de joints debe ser un entero positivo.")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prefix):
        raise ValueError(
            "El prefijo debe empezar por una letra o un guion bajo y solo "
            "admite letras ASCII, dígitos y guiones bajos."
        )
    if isinstance(spacing, bool) or not isinstance(spacing, Real):
        raise ValueError("La separación debe ser un número positivo y finito.")
    try:
        spacing = float(spacing)
        length = spacing * (joint_count - 1)
    except OverflowError as exc:
        raise ValueError("La separación y la longitud de la cadena deben ser finitas.") from exc
    if spacing <= 0 or not math.isfinite(spacing) or not math.isfinite(length):
        raise ValueError("La separación debe ser positiva y la longitud de la cadena debe ser finita.")
    if not isinstance(axis, str) or axis.upper() not in ("X", "Y", "Z"):
        raise ValueError("El eje de construcción debe ser X, Y o Z.")

    names = [f"{prefix}_{index:02d}" for index in range(1, joint_count + 1)]
    for name in names:
        if cmds.ls(f":{name}"):
            raise ValueError(f"El nombre «{name}» ya está en uso en el espacio de nombres raíz.")

    offset = [0.0, 0.0, 0.0]
    offset["XYZ".index(axis.upper())] = spacing
    use_undo = not cmds.about(batch=True) and cmds.undoInfo(query=True, state=True)
    created = []
    paths = []
    if use_undo:
        cmds.undoInfo(openChunk=True, chunkName="Joint Chain Builder")
    try:
        for name in names:
            parent = paths[-1] if paths else ""
            options = {"parent": parent} if parent else {}
            node = cmds.createNode("joint", name=f":{name}", skipSelect=True, **options)
            leaf = node.rsplit("|", 1)[-1].lstrip(":")
            created.append(f":{leaf}")
            path, = cmds.ls(created[-1], long=True)
            if leaf != name or path.rsplit("|", 1)[0] != parent:
                raise RuntimeError(f"Maya asignó un nombre o un padre inesperado al joint «{name}».")
            paths.append(path)
            if parent:
                cmds.setAttr(f"{path}.translate", *offset, type="double3")
    except Exception as exc:
        try:
            for node in reversed(created):
                cmds.delete(node)
        except Exception as cleanup_error:
            raise RuntimeError(
                f"La cadena no se pudo construir ({exc}). "
                f"Maya tampoco pudo completar la limpieza ({cleanup_error})."
            ) from cleanup_error
        raise RuntimeError(f"No se pudo construir la cadena de joints: {exc}") from exc
    finally:
        if use_undo:
            cmds.undoInfo(closeChunk=True)

    return paths
