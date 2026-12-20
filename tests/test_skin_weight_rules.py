"""Pruebas de las reglas numéricas de skinning sin importar Maya."""

from dataclasses import FrozenInstanceError
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.skin_weight_rules import RuleOptions, SkinWeightAnalysis, VertexWeights


class SkinWeightRulesTests(unittest.TestCase):
    def analyze(self, weights, *, options=RuleOptions()):
        paths = [f"|influence{column}" for column in range(len(weights))]
        analysis = SkinWeightAnalysis(paths, options=options)
        analysis.add_block([VertexWeights(7, weights)])
        return analysis.report().issues

    def test_zero_effective_weight_suppresses_unnormalized_issue(self):
        for weights in ((0.0, 0.0), (1e-8, 0.0)):
            with self.subTest(weights=weights):
                issues = self.analyze(weights)
                self.assertEqual([(issue.code, issue.vertex_index) for issue in issues], [
                    ("ZERO_EFFECTIVE_WEIGHT", 7),
                ])
        self.assertEqual([issue.code for issue in self.analyze((8e-9, 8e-9))], [
            "NON_NORMALIZED_WEIGHTS",
        ])

    def test_excluded_vertex_does_not_contribute_weights_or_coverage(self):
        analysis = SkinWeightAnalysis(["|joint"], expected_member_count=1)
        analysis.add_block([VertexWeights(0, (1.0,), is_member=False)])
        report = analysis.report()
        self.assertEqual((report.analyzed_members, report.excluded_vertices, report.complete), (0, 1, False))
        self.assertEqual(report.issues, ())
        analysis.add_block([VertexWeights(1, (0.0,))])
        self.assertEqual([issue.code for issue in analysis.report().issues], [
            "ZERO_EFFECTIVE_WEIGHT", "UNUSED_INFLUENCE",
        ])

    def test_weights_summing_exactly_to_one(self):
        self.assertEqual(self.analyze((0.25, 0.75)), ())

    def test_normalization_uses_absolute_tolerance(self):
        options = RuleOptions(normalization_tolerance=0.125)
        self.assertEqual(self.analyze((0.9375,), options=options), ())
        self.assertEqual(self.analyze((0.875,), options=options), ())
        issue, = self.analyze((0.75,), options=options)
        self.assertEqual((issue.code, issue.weight_sum), ("NON_NORMALIZED_WEIGHTS", 0.75))

    def test_four_influences_are_allowed(self):
        self.assertEqual(self.analyze((0.25, 0.25, 0.25, 0.25)), ())

    def test_five_significant_influences_report_physical_columns(self):
        issue, = self.analyze((0.125, 0, 0.125, 0.25, 0.25, 0.25))
        self.assertEqual((issue.code, issue.influence_indices), ("EXCESS_INFLUENCES", (0, 2, 3, 4, 5)))

    def test_threshold_is_inclusive_for_significant_and_exclusive_for_small(self):
        options = RuleOptions(small_weight_threshold=0.125, significant_weight_threshold=0.125, max_influences=1)
        issue, = self.analyze((0.875, 0.125), options=options)
        self.assertEqual((issue.code, issue.influence_indices), ("EXCESS_INFLUENCES", (0, 1)))

    def test_small_weights_ignore_zero_and_epsilon(self):
        options = RuleOptions(zero_epsilon=0.03125, small_weight_threshold=0.125, significant_weight_threshold=0.125)
        issue, = self.analyze((0.90625, 0.0625, 0.03125, 0), options=options)
        self.assertEqual((issue.code, issue.influence_indices, issue.weight_values), ("SMALL_WEIGHTS", (1,), (0.0625,)))

    def test_unused_influence_only_after_full_coverage(self):
        analysis = SkinWeightAnalysis(["|rig|first", "|rig|second"], expected_member_count=1)
        analysis.add_block([VertexWeights(3, (1.0, 1e-8))])
        report = analysis.report()
        self.assertTrue(report.complete)
        issue, = report.issues
        self.assertEqual((issue.code, issue.influence_indices), ("UNUSED_INFLUENCE", (1,)))
        self.assertEqual(report.influence_paths[issue.influence_indices[0]], "|rig|second")

    def test_influence_used_only_in_later_block_is_not_reported(self):
        analysis = SkinWeightAnalysis(["|a", "|b"], expected_member_count=2)
        analysis.add_block([VertexWeights(0, (1.0, 0.0))])
        self.assertFalse(analysis.report().complete)
        self.assertEqual(analysis.report().issues, ())
        analysis.add_block(iter([VertexWeights(2, (0.0, 1.0))]))
        self.assertTrue(analysis.report().complete)
        self.assertEqual(analysis.report().issues, ())

    def test_nan_suppresses_sum_based_diagnostics(self):
        issue, = self.analyze((0.0, float("nan")))
        self.assertEqual((issue.code, issue.influence_indices, issue.weight_sum), ("NAN_WEIGHT", (1,), None))

    def test_positive_and_negative_infinity_are_reported(self):
        issue, = self.analyze((float("inf"), float("-inf"), 0.5))
        self.assertEqual((issue.code, issue.influence_indices, issue.weight_sum), ("INFINITE_WEIGHT", (0, 1), None))

    def test_negative_weights_have_a_specific_diagnostic(self):
        issue, = self.analyze((1.125, -0.125))
        self.assertEqual((issue.code, issue.influence_indices, issue.weight_values), ("NEGATIVE_WEIGHT", (1,), (-0.125,)))

    def test_non_finite_column_is_not_reported_as_unused(self):
        analysis = SkinWeightAnalysis(["|a", "|b", "|c"], expected_member_count=1)
        analysis.add_block([VertexWeights(0, (1.0, float("nan"), 0.0))])
        self.assertEqual([(issue.code, issue.influence_indices) for issue in analysis.report().issues], [
            ("NAN_WEIGHT", (1,)), ("UNUSED_INFLUENCE", (2,)),
        ])

    def test_reports_are_deterministic_and_immutable(self):
        paths = ["|a", "|b"]
        rows = [VertexWeights(9, (0.5, 1e-5)), VertexWeights(2, (1.0, -0.25))]
        first = SkinWeightAnalysis(paths, expected_member_count=2)
        second = SkinWeightAnalysis(paths, expected_member_count=2)
        first.add_block(rows)
        second.add_block(rows[1:])
        second.add_block(rows[:1])
        report = first.report()
        self.assertEqual(report, second.report())
        self.assertEqual([issue.vertex_index for issue in report.issues[:4]], [2, 2, 9, 9])
        with self.assertRaises(FrozenInstanceError):
            report.complete = False
        with self.assertRaises(FrozenInstanceError):
            report.issues[0].code = "OTHER"

    def test_unknown_or_incomplete_coverage_never_emits_unused(self):
        for total in (None, 3):
            with self.subTest(total=total):
                analysis = SkinWeightAnalysis(["|a", "|b"], expected_member_count=total)
                analysis.add_block([VertexWeights(4, (0.75, 0.0))])
                report = analysis.report()
                self.assertFalse(report.complete)
                self.assertEqual([issue.code for issue in report.issues], ["NON_NORMALIZED_WEIGHTS"])

    def test_invalid_options(self):
        for options in (
            {"zero_epsilon": -1}, {"zero_epsilon": float("nan")},
            {"normalization_tolerance": float("inf")}, {"normalization_tolerance": True},
            {"small_weight_threshold": 1e-8}, {"significant_weight_threshold": 0},
            {"max_influences": 0}, {"max_influences": 2.5}, {"max_influences": True},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                RuleOptions(**options)

    def test_invalid_rows_and_duplicate_vertices_cannot_complete_coverage(self):
        analysis = SkinWeightAnalysis(["|a", "|b"], expected_member_count=2)
        analysis.add_block([VertexWeights(0, (1.0, 0.0))])
        for row in (VertexWeights(0, (1.0, 0.0)), VertexWeights(1, (0.0,)), VertexWeights(-1, (1.0, 0.0))):
            with self.subTest(row=row), self.assertRaises(ValueError):
                analysis.add_block([row])
        with self.assertRaises(TypeError):
            analysis.add_block([VertexWeights(1, (1.0, "0"))])
        self.assertFalse(analysis.report().complete)
        self.assertEqual(analysis.report().analyzed_members, 1)
