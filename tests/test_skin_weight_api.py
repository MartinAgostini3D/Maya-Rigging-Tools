"""Contrato de lectura de skinClusters en escenas desechables de Maya 2026.1."""

import unittest

from maya import cmds
from maya.api import OpenMaya as om
from maya.api import OpenMayaAnim as oma


def mesh_components(indices):
    component = om.MFnSingleIndexedComponent()
    obj = component.create(om.MFn.kMeshVertComponent)
    component.addElements(indices)
    return obj, list(component.getElements())


class SkinWeightApiTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)
        self.addCleanup(cmds.file, new=True, force=True)
        self.mesh = cmds.polyPlane(name="target", sx=1, sy=1, constructionHistory=False)[0]

    def bind(self, *influences, **options):
        name, = cmds.skinCluster(
            *influences, self.mesh, toSelectedBones=True, normalizeWeights=0, **options,
        )
        node = om.MSelectionList().add(name).getDependNode(0)
        return name, oma.MFnSkinCluster(node)

    def bind_with_index_gap(self):
        root = cmds.createNode("joint", name="jointA", skipSelect=True)
        removed = cmds.createNode("joint", name="removedJoint", skipSelect=True)
        transform = cmds.createNode("transform", name="transformInfluence", skipSelect=True)
        name, skin = self.bind(root, removed, useComponentTags=False)
        cmds.skinCluster(name, edit=True, addInfluence=transform, weight=0)
        cmds.skinCluster(name, edit=True, removeInfluence=removed)
        return name, skin, root, transform

    def set_weights(self, skin, vertex, *weights):
        cmds.skinPercent(
            skin, f"{self.mesh}.vtx[{vertex}]", transformValue=list(weights), normalize=False,
        )

    def output(self, skin):
        self.assertEqual(skin.numOutputConnections(), 1)
        index = skin.indexForOutputConnection(0)
        return index, skin.getPathAtIndex(index)

    def test_dense_weights_follow_component_and_influence_order(self):
        name, skin, joint, transform = self.bind_with_index_gap()
        _, shape = self.output(skin)
        self.assertEqual(om.MFnMesh(shape).numVertices, 4)
        self.set_weights(name, 0, (joint, 0.25), (transform, 0.5))
        self.set_weights(name, 1, (joint, 0.5), (transform, 0.125))
        self.set_weights(name, 2, (joint, 0.625), (transform, 0.25))
        self.set_weights(name, 3, (joint, 0.75), (transform, 0.25))
        self.assertEqual([path.fullPathName() for path in skin.influenceObjects()], [
            "|jointA", "|transformInfluence",
        ])

        components, rows = mesh_components([3, 0, 2])
        weights, columns = skin.getWeights(shape, components)
        self.assertEqual(rows, [0, 2, 3])
        self.assertEqual(columns, 2)
        self.assertEqual(len(weights), len(rows) * columns)
        self.assertEqual(list(weights), [0.25, 0.5, 0.625, 0.25, 0.75, 0.25])

    def test_physical_columns_differ_from_logical_matrix_indices(self):
        name, skin, joint, transform = self.bind_with_index_gap()
        _, shape = self.output(skin)
        influences = skin.influenceObjects()
        self.assertEqual([skin.indexForInfluenceObject(path) for path in influences], [0, 2])
        self.assertTrue(influences[0].node().hasFn(om.MFn.kJoint))
        self.assertEqual(om.MFnDependencyNode(influences[1].node()).typeName, "transform")
        self.set_weights(name, 0, (joint, 0.125), (transform, 0.875))

        components, _ = mesh_components([0])
        self.assertEqual(list(skin.getWeights(shape, components, 0)), [0.125])
        self.assertEqual(list(skin.getWeights(shape, components, 1)), [0.875])
        reversed_columns = om.MIntArray([1, 0])
        self.assertEqual(list(skin.getWeights(shape, components, reversed_columns)), [0.875, 0.125])

    def test_partial_classic_membership_distinguishes_excluded_and_zero_weight_vertices(self):
        joint = cmds.createNode("joint", name="jointA", skipSelect=True)
        name, skin = self.bind(joint, useComponentTags=False)
        index, shape = self.output(skin)
        deformer_set = om.MFnDependencyNode(skin.deformerSet).name()
        cmds.sets([f"{self.mesh}.vtx[1]", f"{self.mesh}.vtx[3]"], remove=deformer_set)
        self.set_weights(name, 0, (joint, 0.625))
        self.set_weights(name, 2, (joint, 0.0))

        membership = om.MFnSingleIndexedComponent(skin.getComponentAtIndex(index))
        self.assertFalse(membership.isComplete)
        self.assertEqual(list(membership.getElements()), [0, 2])
        components, rows = mesh_components([0, 1, 2, 3])
        weights, columns = skin.getWeights(shape, components)
        self.assertEqual(rows, [0, 1, 2, 3])
        self.assertEqual(columns, 1)
        self.assertEqual(list(weights), [0.625, 0.0, 0.0, 0.0])

    def test_component_tags_full_membership(self):
        joint = cmds.createNode("joint", name="jointA", skipSelect=True)
        _, skin = self.bind(joint, useComponentTags=True)
        index, shape = self.output(skin)
        membership_obj = skin.getComponentAtIndex(index)
        self.assertFalse(membership_obj.isNull())
        membership = om.MFnSingleIndexedComponent(membership_obj)
        self.assertEqual(list(membership.getElements()), [0, 1, 2, 3])
        weights, columns = skin.getWeights(shape, membership_obj)
        self.assertEqual(columns, 1)
        self.assertEqual(list(weights), [1.0] * 4)

    def test_output_path_resolves_bound_shape_and_rejects_a_sibling_shape(self):
        joint = cmds.createNode("joint", name="jointA", skipSelect=True)
        visible_shape, = cmds.listRelatives(self.mesh, shapes=True, fullPath=True)
        _, skin = self.bind(joint)
        other = cmds.polyPlane(name="other", sx=1, sy=1, constructionHistory=False)[0]
        other_shape, = cmds.listRelatives(other, shapes=True, fullPath=True)
        cmds.parent(other_shape, self.mesh, shape=True, relative=True)
        visible_shapes = cmds.listRelatives(self.mesh, shapes=True, noIntermediate=True, fullPath=True)
        self.assertEqual(len(visible_shapes), 2)
        sibling, = set(visible_shapes) - {visible_shape}
        _, shape = self.output(skin)
        self.assertEqual(shape.fullPathName(), visible_shape)
        components, _ = mesh_components([0])
        weights, columns = skin.getWeights(shape, components)
        self.assertEqual((list(weights), columns), ([1.0], 1))
        sibling_path = om.MSelectionList().add(sibling).getDagPath(0)
        with self.assertRaises(RuntimeError):
            skin.getWeights(sibling_path, components)

    def test_two_skin_clusters_on_the_same_shape_keep_separate_weights(self):
        first_joint = cmds.createNode("joint", name="firstJoint", skipSelect=True)
        second_joint = cmds.createNode("joint", name="secondJoint", skipSelect=True)
        first_name, first = self.bind(first_joint, useComponentTags=False)
        self.set_weights(first_name, 0, (first_joint, 0.25))
        second_name, second = self.bind(second_joint, multi=True, useComponentTags=False)
        self.set_weights(second_name, 0, (second_joint, 0.75))

        shape_name, = cmds.listRelatives(self.mesh, shapes=True, noIntermediate=True, fullPath=True)
        history = cmds.ls(cmds.listHistory(shape_name), type="skinCluster")
        self.assertEqual(set(history), {first_name, second_name})
        components, _ = mesh_components([0])
        for skin, joint, expected in ((first, first_joint, 0.25), (second, second_joint, 0.75)):
            with self.subTest(influence=joint):
                _, shape = self.output(skin)
                self.assertEqual(shape.fullPathName(), shape_name)
                influence, = skin.influenceObjects()
                self.assertEqual(influence.fullPathName(), f"|{joint}")
                weights, columns = skin.getWeights(shape, components)
                self.assertEqual((list(weights), columns), ([expected], 1))
