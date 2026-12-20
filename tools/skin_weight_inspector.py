"""API pública de Skin Weight Inspector para Autodesk Maya 2026.1."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .skin_weight_rules import RuleOptions

if TYPE_CHECKING:
    from .skin_weight_reader import ReadDiagnostic, SkinClusterResult


@dataclass(frozen=True)
class SkinWeightInspection:
    """Informe de una shape, con un resultado independiente por skinCluster."""

    mesh_path: str
    vertex_count: int
    options: RuleOptions
    clusters: tuple[SkinClusterResult, ...]
    diagnostic: ReadDiagnostic | None = None


def inspect_mesh(
    mesh: str, *, options: RuleOptions | None = None, block_size: int = 4096,
) -> SkinWeightInspection:
    """Analiza una malla en el hilo principal de Maya, en modo de solo lectura.

    Acepta la ruta DAG completa de una shape poligonal no intermedia o de un
    transform con una única shape de este tipo. Una ruta inválida o ambigua
    produce ValueError. Los fallos de lectura de cada deformer se devuelven
    como diagnósticos y el informe de pesos de ese deformer queda ausente.
    """
    from .skin_weight_reader import read_skin_weights

    resolved_options = RuleOptions() if options is None else options
    result = read_skin_weights(mesh, options=resolved_options, block_size=block_size)
    return SkinWeightInspection(
        result.mesh_path, result.vertex_count, resolved_options, result.clusters, result.diagnostic,
    )


def _diagnostic_to_dict(diagnostic: ReadDiagnostic | None) -> dict | None:
    if diagnostic is None:
        return None
    return {"code": diagnostic.code, "description": diagnostic.description}


def _cluster_to_dict(cluster: SkinClusterResult) -> dict:
    report = cluster.report
    return {
        "skin_cluster": cluster.skin_cluster,
        "output_index": cluster.output_index,
        "normalization_mode": cluster.normalization_mode,
        "member_count": cluster.member_count,
        "diagnostic": _diagnostic_to_dict(cluster.diagnostic),
        "report": None if report is None else {
            "influence_paths": list(report.influence_paths),
            "analyzed_members": report.analyzed_members,
            "excluded_vertices": report.excluded_vertices,
            "complete": report.complete,
            "issues": [
                {
                    "code": issue.code,
                    "severity": issue.severity,
                    "description": issue.description,
                    "vertex_index": issue.vertex_index,
                    "influence_indices": list(issue.influence_indices),
                    "weight_values": list(issue.weight_values),
                    "weight_sum": issue.weight_sum,
                }
                for issue in report.issues
            ],
        },
    }


def inspection_to_dict(inspection: SkinWeightInspection) -> dict:
    """Devuelve datos compatibles con JSON sin consultar Maya ni escribir archivos."""
    if not isinstance(inspection, SkinWeightInspection):
        raise TypeError("Se esperaba un informe de tipo SkinWeightInspection.")
    options = inspection.options
    return {
        "mesh_path": inspection.mesh_path,
        "vertex_count": inspection.vertex_count,
        "options": {
            "zero_epsilon": float(options.zero_epsilon),
            "normalization_tolerance": float(options.normalization_tolerance),
            "small_weight_threshold": float(options.small_weight_threshold),
            "significant_weight_threshold": float(options.significant_weight_threshold),
            "max_influences": options.max_influences,
        },
        "diagnostic": _diagnostic_to_dict(inspection.diagnostic),
        "clusters": [_cluster_to_dict(cluster) for cluster in inspection.clusters],
    }
