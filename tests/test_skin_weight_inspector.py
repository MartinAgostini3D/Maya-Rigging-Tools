"""Contrato público de Skin Weight Inspector en Maya standalone."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from maya import cmds

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.skin_weight_inspector import inspect_mesh, inspection_to_dict
from tools.skin_weight_reader import MeshWeightResult, ReadDiagnostic, SkinClusterResult
from tools.skin_weight_rules import RuleOptions


class SkinWeightInspectorTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        mesh, = cmds.polyPlane(name="body", sx=1, sy=1, constructionHistory=False)
        self.mesh = f"|{mesh}"
        self.shape, = cmds.listRelatives(self.mesh, shapes=True, fullPath=True)

    def bind(self, name, joint_name, **options):
        joint = cmds.createNode("joint", name=joint_name, skipSelect=True)
        skin, = cmds.skinCluster(
            joint, self.mesh, name=name, toSelectedBones=True, normalizeWeights=0, **options,
        )
        return skin, joint

    def set_weight(self, skin, joint, vertex, weight):
        cmds.skinPercent(skin, f"{self.mesh}.vtx[{vertex}]", transformValue=[(joint, weight)], normalize=False)

    def test_explicit_polygon_shape_without_skin_cluster(self):
        result = inspect_mesh(self.shape)
        self.assertEqual((result.mesh_path, result.vertex_count, result.clusters), (self.shape, 4, ()))
        self.assertEqual(result.options, RuleOptions())
        self.assertEqual(result.diagnostic.code, "NO_SKIN_CLUSTER")
        self.assertEqual(inspection_to_dict(result)["diagnostic"]["code"], "NO_SKIN_CLUSTER")

    def test_transform_with_single_visible_shape_matches_explicit_shape(self):
        self.bind("skin", "jointA")
        self.assertEqual(inspect_mesh(self.mesh), inspect_mesh(self.shape))

    def test_transform_with_multiple_shapes_requires_explicit_shape(self):
        self.bind("skin", "jointA")
        other, = cmds.polyPlane(name="other", sx=1, sy=1, constructionHistory=False)
        other_shape, = cmds.listRelatives(other, shapes=True, fullPath=True)
        cmds.parent(other_shape, self.mesh, shape=True, relative=True)
        with self.assertRaisesRegex(ValueError, "shape explícitamente"):
            inspect_mesh(self.mesh)
        self.assertEqual(inspect_mesh(self.shape).clusters[0].skin_cluster, "skin")

    def test_bound_mesh_reports_metadata_and_influences(self):
        skin, joint = self.bind("skin", "jointA")
        result = inspect_mesh(self.shape)
        cluster, = result.clusters
        self.assertIsNone(result.diagnostic)
        self.assertIsNone(cluster.diagnostic)
        self.assertEqual((cluster.skin_cluster, cluster.output_index, cluster.normalization_mode), (skin, 0, 0))
        self.assertEqual(cluster.member_count, 4)
        self.assertEqual(cluster.report.influence_paths, (f"|{joint}",))
        self.assertTrue(cluster.report.complete)
        self.assertEqual(cluster.report.issues, ())

    def test_two_skin_clusters_are_separate_and_ordered_by_name(self):
        first, first_joint = self.bind("zSkin", "jointZ")
        self.set_weight(first, first_joint, 0, 0.25)
        second, second_joint = self.bind("aSkin", "jointA", multi=True)
        self.set_weight(second, second_joint, 0, 0.75)
        result = inspect_mesh(self.shape)
        self.assertEqual([cluster.skin_cluster for cluster in result.clusters], [second, first])
        self.assertEqual([cluster.report.influence_paths for cluster in result.clusters], [
            (f"|{second_joint}",), (f"|{first_joint}",),
        ])
        self.assertEqual([cluster.report.issues[0].weight_sum for cluster in result.clusters], [0.75, 0.25])

    def test_custom_options_are_applied_and_serialized(self):
        skin, joint = self.bind("skin", "jointA")
        self.set_weight(skin, joint, 0, 0.875)
        defaults = inspect_mesh(self.shape)
        options = RuleOptions(normalization_tolerance=0.125)
        relaxed = inspect_mesh(self.shape, options=options)
        self.assertEqual(defaults.clusters[0].report.issues[0].code, "NON_NORMALIZED_WEIGHTS")
        self.assertIs(relaxed.options, options)
        self.assertEqual(relaxed.clusters[0].report.issues, ())
        self.assertEqual(inspection_to_dict(relaxed)["options"]["normalization_tolerance"], 0.125)

    def test_block_sizes_produce_identical_ordered_reports(self):
        skin, joint = self.bind("skin", "jointA")
        for vertex, weight in ((3, 0.25), (0, 0.5), (2, 0)):
            self.set_weight(skin, joint, vertex, weight)
        baseline = inspect_mesh(self.shape, block_size=1)
        self.assertEqual([issue.vertex_index for issue in baseline.clusters[0].report.issues], [0, 2, 3])
        for size in (2, 3, 4096):
            with self.subTest(size=size):
                self.assertEqual(inspection_to_dict(inspect_mesh(self.shape, block_size=size)), inspection_to_dict(baseline))

    def test_unverified_mapping_keeps_diagnostic_and_no_report(self):
        skin, _ = self.bind("skin", "jointA")
        cmds.polyTriangulate(self.shape, constructionHistory=True)
        result = inspect_mesh(self.shape)
        cluster, = result.clusters
        self.assertEqual(cluster.skin_cluster, skin)
        self.assertEqual(cluster.diagnostic.code, "UNVERIFIED_VERTEX_MAPPING")
        self.assertIsNone(cluster.report)
        data, = inspection_to_dict(result)["clusters"]
        self.assertEqual(data["diagnostic"]["code"], "UNVERIFIED_VERTEX_MAPPING")
        self.assertIsNone(data["report"])

    def test_unverified_membership_keeps_diagnostic_and_no_report(self):
        skin, _ = self.bind("skin", "jointA", useComponentTags=True)
        cmds.setAttr(f"{skin}.input[0].componentTagExpression", "missingSubset", type="string")
        data, = inspection_to_dict(inspect_mesh(self.shape))["clusters"]
        self.assertEqual(data["diagnostic"]["code"], "UNVERIFIED_MEMBERSHIP")
        self.assertIsNone(data["report"])

    def test_other_reader_diagnostic_is_forwarded_unchanged(self):
        diagnostic = ReadDiagnostic("WEIGHT_READ_FAILED", "No se pudo leer el bloque.")
        cluster = SkinClusterResult("skin", output_index=0, member_count=4, diagnostic=diagnostic)
        with patch("tools.skin_weight_reader.read_skin_weights", return_value=MeshWeightResult(
            self.shape, 4, (cluster,),
        )) as reader:
            result = inspect_mesh(self.shape, block_size=2)
        reader.assert_called_once_with(self.shape, options=RuleOptions(), block_size=2)
        self.assertIs(result.clusters[0], cluster)
        self.assertEqual(inspection_to_dict(result)["clusters"][0]["diagnostic"], {
            "code": "WEIGHT_READ_FAILED", "description": "No se pudo leer el bloque.",
        })

    def test_json_round_trip_keeps_metadata_and_incidence_values(self):
        skin, joint = self.bind("skin", "jointA")
        self.set_weight(skin, joint, 0, 0)
        result = inspect_mesh(self.shape)
        payload = inspection_to_dict(result)
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        self.assertEqual(json.loads(encoded), payload)
        self.assertIn("vértice", encoded)
        self.assertEqual(payload["mesh_path"], self.shape)
        data = payload["clusters"][0]["report"]
        self.assertEqual(data["influence_paths"], [f"|{joint}"])
        self.assertEqual(data["issues"][0]["code"], "ZERO_EFFECTIVE_WEIGHT")
        self.assertEqual(data["issues"][0]["vertex_index"], 0)
        data["influence_paths"].clear()
        self.assertEqual(result.clusters[0].report.influence_paths, (f"|{joint}",))

    def test_analysis_preserves_selection_and_scene(self):
        skin, joint = self.bind("skin", "jointA")
        self.set_weight(skin, joint, 0, 0.5)
        cmds.select(joint, replace=True)
        cmds.file(modified=False)

        def snapshot():
            return (
                cmds.ls(selection=True, long=True),
                sorted(cmds.ls(dependencyNodes=True, long=True)),
                sorted(cmds.listConnections(skin, connections=True, plugs=True)),
                cmds.skinPercent(skin, f"{self.mesh}.vtx[0]", query=True, value=True),
                cmds.file(query=True, modified=True),
            )

        before = snapshot()
        self.assertTrue(inspect_mesh(self.shape).clusters[0].report.complete)
        self.assertEqual(snapshot(), before)
