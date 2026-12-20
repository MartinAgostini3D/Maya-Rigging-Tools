"""Reglas de pesos de skinning sobre datos numéricos, independientes de Maya."""

from collections.abc import Iterable
from dataclasses import dataclass
import math
from numbers import Real
from typing import Literal


@dataclass(frozen=True)
class RuleOptions:
    """Tolerancias absolutas y límite de influencias por vértice."""

    zero_epsilon: float = 1e-8
    normalization_tolerance: float = 1e-5
    small_weight_threshold: float = 1e-4
    significant_weight_threshold: float = 1e-4
    max_influences: int = 4

    def __post_init__(self):
        for name in (
            "zero_epsilon", "normalization_tolerance", "small_weight_threshold",
            "significant_weight_threshold",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Real) or not 0 <= value <= 1:
                raise ValueError(f"«{name}» debe ser un número real finito entre 0 y 1.")
        for name in ("small_weight_threshold", "significant_weight_threshold"):
            if getattr(self, name) <= self.zero_epsilon:
                raise ValueError(f"«{name}» debe ser mayor que «zero_epsilon».")
        if (isinstance(self.max_influences, bool) or not isinstance(self.max_influences, int)
                or self.max_influences < 1):
            raise ValueError("«max_influences» debe ser un entero positivo.")


@dataclass(frozen=True)
class VertexWeights:
    """Fila de entrada. Los pesos de vértices excluidos se ignoran."""

    vertex_index: int
    weights: Iterable[float] = ()
    is_member: bool = True


@dataclass(frozen=True)
class WeightIssue:
    """Incidencia con índices de vértice y columnas físicas cuando proceda."""

    code: str
    severity: Literal["error", "warning", "info"]
    description: str
    vertex_index: int | None = None
    influence_indices: tuple[int, ...] = ()
    weight_values: tuple[float, ...] = ()
    weight_sum: float | None = None


@dataclass(frozen=True)
class WeightReport:
    """Resultado inmutable de una geometría y un deformador."""

    influence_paths: tuple[str, ...]
    analyzed_members: int
    excluded_vertices: int
    complete: bool
    issues: tuple[WeightIssue, ...]


class SkinWeightAnalysis:
    """Acumula resultados por bloques sin guardar la matriz de pesos.

    Las rutas se suministran en el orden físico de las columnas. El adaptador
    puede indicar el número total de miembros del deformador, obtenido de forma
    independiente de los bloques. Sin ese dato se considera que la cobertura es
    incompleta y se omiten los avisos de influencias sin uso.
    """

    def __init__(
        self,
        influence_paths: Iterable[str],
        *,
        expected_member_count: int | None = None,
        options: RuleOptions = RuleOptions(),
    ):
        if isinstance(influence_paths, (str, bytes)):
            raise TypeError("Se esperaba un iterable de rutas de influencia.")
        self._paths = tuple(influence_paths)
        if any(not isinstance(path, str) or not path.strip() for path in self._paths):
            raise ValueError("Las rutas de influencia deben ser cadenas no vacías.")
        if expected_member_count is not None and (
            isinstance(expected_member_count, bool) or not isinstance(expected_member_count, int)
            or expected_member_count < 0
        ):
            raise ValueError("El total de vértices miembros debe ser un entero no negativo.")
        if not isinstance(options, RuleOptions):
            raise TypeError("Las opciones deben ser un objeto RuleOptions.")

        self._options = options
        self._expected_members = expected_member_count
        self._seen = set()
        self._members = 0
        self._excluded = 0
        self._used = set()
        self._indeterminate = set()
        self._issues = []

    def add_block(self, vertices: Iterable[VertexWeights]) -> None:
        """Consume filas con IDs únicos. Los bloques pueden llegar en cualquier orden.

        Si una fila es inválida se rechaza y se conservan las filas ya aceptadas.
        """
        for vertex in vertices:
            index = vertex.vertex_index
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError("El índice de vértice debe ser un entero no negativo.")
            if index in self._seen:
                raise ValueError(f"El vértice {index} ya se ha incluido en el análisis.")
            if not isinstance(vertex.is_member, bool):
                raise TypeError("La pertenencia del vértice debe ser un valor booleano.")
            if vertex.is_member:
                if self._members == self._expected_members:
                    raise ValueError("Se han recibido más vértices miembros que el total indicado.")
                weights = tuple(vertex.weights)
                if len(weights) != len(self._paths):
                    raise ValueError(f"El vértice {index} debe tener un peso por columna de influencia.")
                if any(isinstance(weight, bool) or not isinstance(weight, Real) for weight in weights):
                    raise TypeError(f"Los pesos del vértice {index} deben ser números reales.")
                self._analyze_vertex(index, tuple(map(float, weights)))
                self._members += 1
            else:
                self._excluded += 1
            self._seen.add(index)

    def _analyze_vertex(self, index, weights):
        options = self._options
        negatives, nans, infinities, small, significant = [], [], [], [], []
        for column, weight in enumerate(weights):
            if math.isnan(weight):
                nans.append(column)
            elif math.isinf(weight):
                infinities.append(column)
            elif weight < 0:
                negatives.append(column)
            elif weight > options.zero_epsilon:
                self._used.add(column)
                if weight < options.small_weight_threshold:
                    small.append(column)
                if weight >= options.significant_weight_threshold:
                    significant.append(column)

        self._indeterminate.update(nans)
        self._indeterminate.update(infinities)
        for code, columns, description in (
            ("NEGATIVE_WEIGHT", negatives, "El vértice contiene pesos negativos."),
            ("NAN_WEIGHT", nans, "El vértice contiene pesos NaN."),
            ("INFINITE_WEIGHT", infinities, "El vértice contiene pesos infinitos."),
        ):
            if columns:
                values = tuple(weights[column] for column in columns) if code == "NEGATIVE_WEIGHT" else ()
                self._issues.append(WeightIssue(code, "error", description, index, tuple(columns), values))

        if small:
            self._issues.append(WeightIssue(
                "SMALL_WEIGHTS", "warning", "El vértice contiene pesos inferiores al umbral.",
                index, tuple(small), tuple(weights[column] for column in small),
            ))
        if len(significant) > options.max_influences:
            self._issues.append(WeightIssue(
                "EXCESS_INFLUENCES", "warning",
                f"El vértice tiene {len(significant)} influencias significativas. El límite es {options.max_influences}.",
                index, tuple(significant),
            ))

        if nans or infinities:
            return
        if _sum_weights(weight for weight in weights if weight > 0) <= options.zero_epsilon:
            self._issues.append(WeightIssue(
                "ZERO_EFFECTIVE_WEIGHT", "error", "El vértice miembro no tiene peso efectivo.", index,
            ))
            return

        total = _sum_weights(weights)
        if not math.isclose(total, 1.0, rel_tol=0.0, abs_tol=options.normalization_tolerance):
            self._issues.append(WeightIssue(
                "NON_NORMALIZED_WEIGHTS", "warning", "La suma de pesos almacenados difiere de 1.",
                index, weight_sum=total if math.isfinite(total) else None,
            ))

    def report(self) -> WeightReport:
        """Devuelve una instantánea ordenada por vértice, código y columna física."""
        complete = self._members == self._expected_members
        issues = sorted(self._issues, key=lambda issue: (issue.vertex_index, issue.code))
        if complete:
            for column, path in enumerate(self._paths):
                if column not in self._used and column not in self._indeterminate:
                    issues.append(WeightIssue(
                        "UNUSED_INFLUENCE", "info", f"La influencia «{path}» no aporta peso efectivo.",
                        influence_indices=(column,),
                    ))
        return WeightReport(self._paths, self._members, self._excluded, complete, tuple(issues))


def _sum_weights(weights):
    values = tuple(weights)
    try:
        return math.fsum(values)
    except OverflowError:
        scale = max(map(abs, values))
        return math.fsum(value / scale for value in values) * scale
