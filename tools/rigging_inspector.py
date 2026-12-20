"""Inspección de joints en modo de solo lectura para Maya 2026.1."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import math
from typing import Literal


@dataclass(frozen=True)
class Issue:
    """Incidencia asociada a una ruta DAG completa."""

    code: str
    severity: Literal["error", "warning", "info"]
    node_path: str
    description: str


def issues_to_dicts(issues: Iterable[Issue]) -> list[dict[str, str]]:
    """Devuelve diccionarios nuevos, serializables a JSON y en el orden recibido.

    Acepta un iterable de objetos Issue. Lanza TypeError si la entrada o
    alguno de sus elementos no tiene el tipo esperado, y ValueError si una
    severidad queda fuera de los valores admitidos.
    """
    invalid_input = "Se esperaba un iterable de objetos Issue."
    if isinstance(issues, (str, bytes, bytearray, Mapping)):
        raise TypeError(invalid_input)
    try:
        iterator = iter(issues)
    except TypeError as exc:
        raise TypeError(invalid_input) from exc

    result = []
    for index, issue in enumerate(iterator):
        if not isinstance(issue, Issue):
            raise TypeError(f"El elemento en la posición {index} debe ser un objeto Issue.")
        entry = {
            "code": issue.code,
            "severity": issue.severity,
            "node_path": issue.node_path,
            "description": issue.description,
        }
        for field, value in entry.items():
            if not isinstance(value, str):
                raise TypeError(f"El campo «{field}» de la incidencia en la posición {index} debe ser texto.")
        if issue.severity not in ("error", "warning", "info"):
            raise ValueError(f"La severidad de la incidencia en la posición {index} no es válida.")
        result.append(entry)
    return result


def inspect_joints(root: str | None = None, *, tolerance: float = 1e-6) -> list[Issue]:
    """Analiza la escena o la rama DAG indicada, incluida su raíz si es un joint.

    La raíz puede ser una ruta DAG o un nombre inequívoco. Una raíz inexistente
    o ambigua produce ValueError. Una rama sin joints devuelve una lista vacía.
    Los nombres repetidos se comparan dentro del ámbito y conservan el namespace.
    Para evaluar el parentesco se considera la jerarquía completa de la escena.
    La tolerancia absoluta se aplica a la comparación de la escala local con 1.
    El resultado se ordena por ruta DAG y código. Ejecutar en el hilo de Maya.
    """
    from maya import cmds

    if (isinstance(tolerance, bool) or not isinstance(tolerance, (int, float))
            or not math.isfinite(tolerance) or tolerance < 0):
        raise ValueError("La tolerancia debe ser un número finito mayor o igual que cero.")

    if root is not None:
        if not isinstance(root, str) or not root.strip() or any(char in root for char in "*?[]"):
            raise ValueError("Indica el nombre inequívoco o la ruta DAG completa de un nodo.")
        matches = {
            path for path in cmds.ls(root, long=True, allPaths=True, objectsOnly=True) or []
            if path.startswith("|")
        }
        if len(matches) != 1:
            raise ValueError(f"La raíz «{root}» no existe en el DAG o es ambigua. Indica una ruta completa.")
        root = matches.pop()

    scene_joints = set(cmds.ls(dag=True, type="joint", long=True, allPaths=True) or [])
    joints = (
        scene_joints if root is None else
        {path for path in scene_joints if path == root or path.startswith(root + "|")}
    )
    if not joints:
        return []

    by_name = {}
    for path in joints:
        name = path.rsplit("|", 1)[-1].lstrip(":")
        by_name.setdefault(name, []).append(path)

    # Walk each DAG path to the closest joint ancestor, including across the scope boundary.
    nearest_ancestors = {}
    joints_with_descendants = set()
    for path in scene_joints:
        parent = path.rpartition("|")[0]
        ancestor = parent
        while ancestor and ancestor not in scene_joints:
            ancestor = ancestor.rpartition("|")[0]
        if ancestor:
            joints_with_descendants.add(ancestor)
            if path in joints:
                nearest_ancestors[path] = (ancestor, parent)

    issues = []
    for name, paths in by_name.items():
        if len(paths) > 1:
            for path in paths:
                issues.append(Issue("DUPLICATE_SHORT_NAME", "warning", path,
                                    f"El nombre corto «{name}» aparece en {len(paths)} rutas DAG del ámbito."))

    for path in joints:
        scale, = cmds.getAttr(f"{path}.scale")
        if any(not math.isclose(value, 1.0, rel_tol=0.0, abs_tol=tolerance) for value in scale):
            issues.append(Issue("NON_UNIT_SCALE", "info", path,
                                f"La escala local {scale} difiere de (1, 1, 1)."))
        if any(value < 0 for value in scale):
            issues.append(Issue("NEGATIVE_SCALE", "warning", path,
                                f"La escala local {scale} contiene componentes negativas."))

        if path in nearest_ancestors:
            ancestor, parent = nearest_ancestors[path]
            if ancestor != parent:
                issues.append(Issue("INTERMEDIATE_NON_JOINT", "warning", path,
                                    f"Hay nodos que no son joints entre este joint y «{ancestor}»."))
        elif path not in joints_with_descendants:
            issues.append(Issue("ISOLATED_JOINT", "warning", path,
                                "El joint no tiene ancestros ni descendientes de tipo joint en el DAG."))

    return sorted(issues, key=lambda issue: (issue.node_path, issue.code))
