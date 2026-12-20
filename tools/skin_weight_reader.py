"""Lectura por bloques de pesos de skinning para Maya 2026.1."""

from dataclasses import dataclass
import threading

from maya import cmds
from maya.api import OpenMaya as om
from maya.api import OpenMayaAnim as oma

from .skin_weight_rules import RuleOptions, SkinWeightAnalysis, VertexWeights, WeightReport


_WEIGHT_BUFFER_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class ReadDiagnostic:
    code: str
    description: str


@dataclass(frozen=True)
class SkinClusterResult:
    skin_cluster: str
    output_index: int | None = None
    normalization_mode: int | None = None
    member_count: int | None = None
    report: WeightReport | None = None
    diagnostic: ReadDiagnostic | None = None


@dataclass(frozen=True)
class MeshWeightResult:
    mesh_path: str
    vertex_count: int
    clusters: tuple[SkinClusterResult, ...]
    diagnostic: ReadDiagnostic | None = None


def _resolve_mesh(path):
    if not isinstance(path, str) or not path.startswith("|") or any(char in path for char in "*?[]"):
        raise ValueError("Indica la ruta DAG completa de una shape poligonal o de su transform.")
    try:
        selection = om.MSelectionList().add(path)
        dag, component = selection.getComponent(0)
    except (RuntimeError, TypeError) as exc:
        raise ValueError(f"No se pudo resolver el nodo DAG «{path}».") from exc
    if selection.length() != 1 or not component.isNull():
        raise ValueError("Indica un único nodo DAG completo.")

    if dag.node().hasFn(om.MFn.kTransform):
        transform = om.MFnDagNode(dag)
        shapes = [
            child for index in range(transform.childCount())
            if (child := transform.child(index)).hasFn(om.MFn.kMesh)
            and not om.MFnDagNode(child).isIntermediateObject
        ]
        if len(shapes) != 1:
            raise ValueError("El transform debe contener una única shape poligonal no intermedia. Indica la shape explícitamente.")
        dag.push(shapes[0])
    if not dag.node().hasFn(om.MFn.kMesh) or om.MFnDagNode(dag).isIntermediateObject:
        raise ValueError(f"«{path}» no identifica una shape poligonal no intermedia.")
    return dag


def _verified_outputs(shape):
    """Sigue solo conexiones con identidad de índices conocida, aguas arriba."""
    destination = om.MFnDependencyNode(shape.node()).findPlug("inMesh", False)
    outputs = {}
    visited = set()
    while True:
        sources = destination.connectedTo(True, False)
        if len(sources) != 1:
            break
        source = sources[0]
        node = om.MFnDependencyNode(source.node())
        plug_name = source.name()
        if plug_name in visited:
            break
        visited.add(plug_name)

        if node.typeName == "groupParts" and source.attribute() == node.attribute("outputGeometry"):
            # groupParts añade información de pertenencia sin renumerar vértices.
            destination = node.findPlug("inputGeometry", False)
        elif (node.typeName == "skinCluster" and source.isElement
              and source.attribute() == node.attribute("outputGeometry")):
            index = source.logicalIndex()
            inputs = node.findPlug("input", False)
            if index not in inputs.getExistingArrayAttributeIndices():
                break
            input_element = inputs.elementByLogicalIndex(index)
            outputs[node.name()] = (index, input_element)
            destination = input_element.child(node.attribute("inputGeometry"))
        else:
            break
    return outputs


def _member_vertices(skin, node, index, input_element, vertex_count):
    component = skin.getComponentAtIndex(index)
    if component.isNull() or not component.hasFn(om.MFn.kMeshVertComponent):
        raise RuntimeError("Maya no devolvió una pertenencia válida de vértices.")
    membership = om.MFnSingleIndexedComponent(component)
    if membership.isComplete and membership.getCompleteData() != vertex_count:
        raise RuntimeError("La pertenencia completa no coincide con el dominio de vértices.")

    expression = input_element.child(node.attribute("componentTagExpression")).asString().strip()
    if expression not in ("", "*"):
        plug = input_element.child(node.attribute("inputGeometry"))
        ids = cmds.geometryAttrInfo(plug.name(), componentTagExpression=expression,
                                    pointIndices=True, castToVerts=True)
        if ids is None:
            raise RuntimeError(f"Maya no pudo verificar los vértices de la etiqueta «{expression}».")
    elif membership.isComplete:
        return range(vertex_count)
    else:
        ids = membership.getElements()
    members = frozenset(ids)
    if len(members) != len(ids) or any(not 0 <= index < vertex_count for index in members):
        raise RuntimeError("La pertenencia contiene índices repetidos o fuera de la malla.")
    if expression not in ("", "*") and not membership.isComplete:
        group = frozenset(membership.getElements())
        covers_mesh = len(group) == vertex_count and all(0 <= index < vertex_count for index in group)
        if group != members and not covers_mesh:
            raise RuntimeError("La combinación de grupos de vértices y etiquetas de componentes es ambigua.")
    return members


def _read_block(skin, path, vertices, members, influence_count):
    ids = [index for index in vertices if index in members]
    if not ids:
        return (VertexWeights(index, is_member=False) for index in vertices)

    component = om.MFnSingleIndexedComponent()
    obj = component.create(om.MFn.kMeshVertComponent)
    component.addElements(ids)
    ordered_ids = component.getElements()
    if tuple(ordered_ids) != tuple(ids):
        raise RuntimeError("Maya cambió los índices del bloque de vértices.")
    weights, columns = skin.getWeights(path, obj)
    if columns != influence_count or len(weights) != len(ids) * columns:
        raise RuntimeError("El bloque de pesos no coincide con los vértices y las influencias.")

    def rows():
        offset = 0
        for index in vertices:
            if index in members:
                yield VertexWeights(index, tuple(weights[offset + column] for column in range(columns)))
                offset += columns
            else:
                yield VertexWeights(index, is_member=False)

    return rows()


def _read_cluster(name, shape, vertex_count, output, block_size, options):
    if output is None:
        return SkinClusterResult(name, diagnostic=ReadDiagnostic(
            "UNVERIFIED_VERTEX_MAPPING",
            "La ruta geométrica hasta la shape incluye nodos o conexiones cuya numeración de vértices no se puede verificar.",
        ))
    index, input_element = output
    node = om.MFnDependencyNode(input_element.node())
    skin = oma.MFnSkinCluster(input_element.node())
    try:
        indices = [skin.indexForOutputConnection(i) for i in range(skin.numOutputConnections())]
        if index not in indices or skin.getPathAtIndex(index).fullPathName() != shape.fullPathName():
            raise RuntimeError("La salida geométrica no identifica la ruta DAG solicitada.")
        input_geometry = input_element.child(node.attribute("inputGeometry")).asMObject()
        if om.MFnMesh(input_geometry).numVertices != vertex_count:
            raise RuntimeError("El dominio de vértices de entrada no coincide con la shape de salida.")
    except (RuntimeError, TypeError) as exc:
        return SkinClusterResult(name, output_index=index, diagnostic=ReadDiagnostic(
            "UNVERIFIED_VERTEX_MAPPING", f"No se pudo verificar la correspondencia de vértices. {exc}",
        ))

    mode = node.findPlug("normalizeWeights", False).asInt()
    try:
        members = _member_vertices(skin, node, index, input_element, vertex_count)
    except (RuntimeError, TypeError, ValueError) as exc:
        return SkinClusterResult(name, index, mode, diagnostic=ReadDiagnostic(
            "UNVERIFIED_MEMBERSHIP", f"No se pudo verificar la pertenencia al deformador. {exc}",
        ))

    try:
        paths = tuple(path.fullPathName() for path in skin.influenceObjects())
        analysis = SkinWeightAnalysis(paths, expected_member_count=len(members), options=options)
        # Limit the native dense buffer even when a requested block is very large.
        size = min(block_size, max(1, _WEIGHT_BUFFER_BYTES // (8 * max(1, len(paths)))))
        for start in range(0, vertex_count, size):
            vertices = range(start, min(start + size, vertex_count))
            analysis.add_block(_read_block(skin, shape, vertices, members, len(paths)))
        return SkinClusterResult(name, index, mode, len(members), analysis.report())
    except (RuntimeError, TypeError, ValueError) as exc:
        return SkinClusterResult(name, index, mode, len(members), diagnostic=ReadDiagnostic(
            "WEIGHT_READ_FAILED", f"No se pudieron leer los pesos de «{name}». {exc}",
        ))


def read_skin_weights(mesh_path: str, *, block_size: int = 4096,
                      options: RuleOptions = RuleOptions()) -> MeshWeightResult:
    """Analiza una shape o un transform inequívoco, sin modificar Maya.

    Debe llamarse desde el hilo principal. Devuelve un resultado por skinCluster
    del historial geométrico, ordenado por nombre. Una cadena de salida que no
    pueda verificarse produce un diagnóstico y carece de informe de pesos.
    """
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("La lectura de pesos debe ejecutarse en el hilo principal de Maya.")
    if isinstance(block_size, bool) or not isinstance(block_size, int) or block_size < 1:
        raise ValueError("El tamaño de bloque debe ser un entero positivo.")
    if not isinstance(options, RuleOptions):
        raise TypeError("Las opciones deben ser un objeto RuleOptions.")

    shape = _resolve_mesh(mesh_path)
    path = shape.fullPathName()
    try:
        vertex_count = om.MFnMesh(shape).numVertices
        history = cmds.listHistory(path) or []
        clusters = sorted(set(cmds.ls(history, type="skinCluster") or [])) if history else []
        outputs = _verified_outputs(shape) if clusters and not shape.isInstanced() else {}
    except (RuntimeError, TypeError) as exc:
        raise RuntimeError(f"No se pudo consultar el historial geométrico de «{path}». {exc}") from exc

    if not clusters:
        return MeshWeightResult(path, vertex_count, (), ReadDiagnostic(
            "NO_SKIN_CLUSTER", "La shape no tiene ningún skinCluster en su historial geométrico.",
        ))
    return MeshWeightResult(path, vertex_count, tuple(
        _read_cluster(name, shape, vertex_count, outputs.get(name), block_size, options)
        for name in clusters
    ))
