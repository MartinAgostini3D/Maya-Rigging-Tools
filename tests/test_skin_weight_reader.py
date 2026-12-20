"""Integración del lector con escenas desechables de Maya standalone."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest

from maya import cmds
from maya.api import OpenMaya as om
from maya.api import OpenMayaAnim as oma

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.skin_weight_reader import read_skin_weights
from tools.skin_weight_rules import RuleOptions


class SkinWeightReaderTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        self.mesh = cmds.polyPlane(name="target", sx=1, sy=1, constructionHistory=False)[0]
        self.transform = f"|{self.mesh}"
        self.shape, = cmds.listRelatives(self.mesh, shapes=True, fullPath=True)

    def joint(self, name):
        return cmds.createNode("joint", name=name, skipSelect=True)

    def bind(self, *influences, **options):
        skin, = cmds.skinCluster(
            *influences, self.mesh, toSelectedBones=True, normalizeWeights=0, **options,
        )
        return skin

    def set_weights(self, skin, index, *weights):
        cmds.skinPercent(
            skin, f"{self.mesh}.vtx[{index}]", transformValue=list(weights), normalize=False,
        )

    def test_polygon_without_skin_cluster(self):
        result = read_skin_weights(self.shape)
        self.assertEqual((result.mesh_path, result.vertex_count, result.clusters), (self.shape, 4, ()))
        self.assertEqual(result.diagnostic.code, "NO_SKIN_CLUSTER")

    def test_bound_polygon_accepts_explicit_shape_or_unambiguous_transform(self):
        skin = self.bind(self.joint("jointA"), useComponentTags=True)
        result = read_skin_weights(self.transform)
        self.assertEqual(result, read_skin_weights(self.shape))
        self.assertEqual(result.mesh_path, self.shape)
        cluster, = result.clusters
        self.assertEqual((cluster.skin_cluster, cluster.output_index, cluster.normalization_mode), (skin, 0, 0))
        self.assertEqual(cluster.member_count, 4)
        self.assertEqual(cluster.report.analyzed_members, 4)
        self.assertTrue(cluster.report.complete)
        self.assertEqual(cluster.report.issues, ())

    def test_known_weights_keep_vertex_ids_and_physical_columns_across_blocks(self):
        joint = self.joint("jointA")
        removed = self.joint("removedJoint")
        transform = cmds.createNode("transform", name="transformInfluence", skipSelect=True)
        name = self.bind(joint, removed, useComponentTags=False)
        cmds.skinCluster(name, edit=True, addInfluence=transform, weight=0)
        cmds.skinCluster(name, edit=True, removeInfluence=removed)
        skin = oma.MFnSkinCluster(om.MSelectionList().add(name).getDependNode(0))
        self.assertEqual([skin.indexForInfluenceObject(path) for path in skin.influenceObjects()], [0, 2])
        for index, pair in enumerate(((0.25, 0.0625), (0, 1), (0.125, 0.5), (1, 0))):
            self.set_weights(name, index, (joint, pair[0]), (transform, pair[1]))

        options = RuleOptions(small_weight_threshold=0.125)
        expected = read_skin_weights(self.shape, block_size=1, options=options)
        for size in (2, 3, 8):
            with self.subTest(size=size):
                self.assertEqual(read_skin_weights(self.shape, block_size=size, options=options), expected)
        report = expected.clusters[0].report
        self.assertEqual(report.influence_paths, ("|jointA", "|transformInfluence"))
        self.assertEqual([(item.vertex_index, item.code) for item in report.issues], [
            (0, "NON_NORMALIZED_WEIGHTS"), (0, "SMALL_WEIGHTS"), (2, "NON_NORMALIZED_WEIGHTS"),
        ])
        self.assertEqual(report.issues[0].weight_sum, 0.3125)
        self.assertEqual(report.issues[1].influence_indices, (1,))
        self.assertEqual(report.issues[1].weight_values, (0.0625,))
        self.assertEqual(report.issues[2].weight_sum, 0.625)

    def test_classic_partial_membership_keeps_zero_weight_member(self):
        joint = self.joint("jointA")
        name = self.bind(joint, useComponentTags=False)
        skin = oma.MFnSkinCluster(om.MSelectionList().add(name).getDependNode(0))
        set_name = om.MFnDependencyNode(skin.deformerSet).name()
        cmds.sets([f"{self.mesh}.vtx[1]", f"{self.mesh}.vtx[3]"], remove=set_name)
        self.set_weights(name, 2, (joint, 0.0))
        cluster, = read_skin_weights(self.shape, block_size=1).clusters
        self.assertEqual(cluster.member_count, 2)
        self.assertEqual((cluster.report.analyzed_members, cluster.report.excluded_vertices), (2, 2))
        self.assertEqual([(item.vertex_index, item.code) for item in cluster.report.issues], [
            (2, "ZERO_EFFECTIVE_WEIGHT"),
        ])

    def test_component_tag_expression_resolves_partial_membership(self):
        cmds.componentTag(
            f"{self.shape}.vtx[0]", f"{self.shape}.vtx[2]", create=True, newTagName="skinSubset",
        )
        name = self.bind(self.joint("jointA"), useComponentTags=True)
        cmds.setAttr(f"{name}.input[0].componentTagExpression", "skinSubset", type="string")
        cluster, = read_skin_weights(self.shape, block_size=2).clusters
        self.assertIsNone(cluster.diagnostic)
        self.assertEqual(cluster.member_count, 2)
        self.assertEqual((cluster.report.analyzed_members, cluster.report.excluded_vertices), (2, 2))
        self.assertEqual(cluster.report.issues, ())

    def test_missing_component_tag_produces_diagnostic_without_weight_issues(self):
        name = self.bind(self.joint("jointA"), useComponentTags=True)
        cmds.setAttr(f"{name}.input[0].componentTagExpression", "missingSubset", type="string")
        cluster, = read_skin_weights(self.shape).clusters
        self.assertEqual(cluster.diagnostic.code, "UNVERIFIED_MEMBERSHIP")
        self.assertIsNone(cluster.report)

    def test_two_skin_clusters_have_separate_reports(self):
        first_joint, second_joint = self.joint("firstJoint"), self.joint("secondJoint")
        first = self.bind(first_joint, useComponentTags=False)
        self.set_weights(first, 0, (first_joint, 0.25))
        second = self.bind(second_joint, multi=True, useComponentTags=False)
        self.set_weights(second, 0, (second_joint, 0.75))
        results = {cluster.skin_cluster: cluster for cluster in read_skin_weights(self.shape).clusters}
        self.assertEqual(set(results), {first, second})
        for name, influence, weight in ((first, first_joint, 0.25), (second, second_joint, 0.75)):
            with self.subTest(name=name):
                report = results[name].report
                self.assertEqual(report.influence_paths, (f"|{influence}",))
                issue, = report.issues
                self.assertEqual((issue.vertex_index, issue.weight_sum), (0, weight))

    def test_sibling_shape_is_not_treated_as_bound_and_transform_is_ambiguous(self):
        self.bind(self.joint("jointA"))
        other = cmds.polyPlane(name="other", sx=1, sy=1, constructionHistory=False)[0]
        other_shape, = cmds.listRelatives(other, shapes=True, fullPath=True)
        cmds.parent(other_shape, self.mesh, shape=True, relative=True)
        shapes = cmds.listRelatives(self.mesh, shapes=True, noIntermediate=True, fullPath=True)
        sibling, = set(shapes) - {self.shape}
        self.assertEqual(read_skin_weights(sibling).diagnostic.code, "NO_SKIN_CLUSTER")
        self.assertEqual(len(read_skin_weights(self.shape).clusters), 1)
        for invalid in (self.transform, "|doesNotExist", f"{self.shape}.vtx[0]", "|persp|perspShape"):
            with self.subTest(path=invalid), self.assertRaises(ValueError):
                read_skin_weights(invalid)

    def test_same_vertex_count_after_topology_operation_is_not_proof(self):
        skin = self.bind(self.joint("jointA"), useComponentTags=False)
        original_count = cmds.polyEvaluate(self.shape, vertex=True)
        cmds.polyTriangulate(self.shape, constructionHistory=True)
        self.assertEqual(cmds.polyEvaluate(self.shape, vertex=True), original_count)
        cluster, = read_skin_weights(self.shape).clusters
        self.assertEqual(cluster.skin_cluster, skin)
        self.assertEqual(cluster.diagnostic.code, "UNVERIFIED_VERTEX_MAPPING")
        self.assertIsNone(cluster.report)

    def test_read_preserves_selection_weights_connections_and_scene_dirty_state(self):
        joint = self.joint("jointA")
        skin = self.bind(joint, useComponentTags=False)
        self.set_weights(skin, 0, (joint, 0.625))
        cmds.select(joint, replace=True)
        cmds.file(modified=False)

        def snapshot():
            return (
                cmds.ls(selection=True, long=True),
                tuple(cmds.skinPercent(skin, f"{self.mesh}.vtx[{index}]", query=True, value=True)[0]
                      for index in range(4)),
                sorted(cmds.listConnections(skin, connections=True, plugs=True)),
                sorted(cmds.ls(dependencyNodes=True, long=True)),
                cmds.file(query=True, modified=True),
            )

        before = snapshot()
        result = read_skin_weights(self.shape)
        self.assertIsNone(result.clusters[0].diagnostic)
        self.assertEqual(snapshot(), before)

    def test_invalid_block_size_and_worker_thread_are_rejected(self):
        for size in (0, -1, True, 1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                read_skin_weights(self.shape, block_size=size)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(read_skin_weights, self.shape)
            with self.assertRaisesRegex(RuntimeError, "hilo principal"):
                future.result()
