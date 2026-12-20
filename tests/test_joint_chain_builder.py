"""Integration tests for Joint Chain Builder in Maya standalone."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from maya import cmds, standalone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.joint_chain_builder import build_joint_chain


class JointChainBuilderTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")

    def assert_chain(self, count, prefix, spacing, axis, *, root_qualifier=""):
        paths = build_joint_chain(count, prefix, spacing, axis)
        self.assertEqual(len(paths), count)
        parent = ""
        for index, path in enumerate(paths):
            self.assertEqual(path, f"{parent}|{root_qualifier}{prefix}_{index + 1:02d}")
            self.assertTrue(cmds.objExists(path))
            self.assertEqual(cmds.nodeType(path), "joint")
            self.assertEqual(cmds.listRelatives(path, parent=True, fullPath=True) or [], [parent] if parent else [])
            position = cmds.xform(path, query=True, worldSpace=True, translation=True)
            expected = [index * spacing if component == axis.upper() else 0.0 for component in "XYZ"]
            for actual, target in zip(position, expected):
                self.assertAlmostEqual(actual, target)
            parent = path

    def test_two_joints_on_x_preserve_selection(self):
        existing = cmds.createNode("joint", name="existing")
        cmds.select(existing)
        self.assert_chain(2, "arm", 1.5, "X")
        self.assertEqual(cmds.ls(selection=True, long=True), ["|existing"])

    def test_five_joints_on_y(self):
        self.assert_chain(5, "spine", 2.25, "y")

    def test_ten_joints_on_z_in_scene_units(self):
        cmds.currentUnit(linear="m")
        self.assert_chain(10, "tail", 0.5, "Z")

    def test_invalid_inputs_leave_scene_unchanged(self):
        cases = [
            (0, "chain", 1, "X"), (True, "chain", 1, "X"), (2.5, "chain", 1, "X"),
            (2, "", 1, "X"), (2, "1chain", 1, "X"), (2, "rig:chain", 1, "X"),
            (2, "chain", 0, "X"), (2, "chain", -1, "X"), (2, "chain", float("nan"), "X"),
            (2, "chain", float("inf"), "X"), (2, "chain", True, "X"), (2, "chain", "1", "X"),
            (3, "chain", 1e308, "X"), (2, "chain", 1, "XY"), (2, "chain", 1, None),
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    build_joint_chain(*arguments)
                self.assertEqual(cmds.ls(type="joint", long=True), [])

    def test_name_conflict_preserves_existing_joint(self):
        group = cmds.createNode("transform", name="existing_group")
        existing = cmds.createNode("joint", name="chain_03", parent=group)
        path = f"|{group}|{existing}"
        cmds.setAttr(f"{path}.translateX", 7)
        with self.assertRaisesRegex(ValueError, "chain_03"):
            build_joint_chain(5, "chain", 2, "X")
        self.assertEqual(cmds.ls(type="joint", long=True), [path])
        self.assertEqual(cmds.getAttr(f"{path}.translateX"), 7)

    def test_default_namespace_is_preserved(self):
        cmds.namespace(add="character")
        cmds.namespace(set=":character")
        cmds.namespace(relativeNames=True)
        self.addCleanup(cmds.namespace, relativeNames=False)
        self.assert_chain(2, "arm", 1, "X", root_qualifier=":")
        self.assertEqual(cmds.namespaceInfo(currentNamespace=True, absoluteName=True), ":character")
        self.assertTrue(cmds.namespace(query=True, relativeNames=True))

    def test_build_failure_removes_partial_chain_only(self):
        existing = cmds.createNode("joint", name="existing")
        with patch.object(cmds, "setAttr", side_effect=RuntimeError("fallo simulado")):
            with self.assertRaisesRegex(RuntimeError, "fallo simulado"):
                build_joint_chain(5, "chain", 2, "X")
        self.assertEqual(cmds.ls(type="joint", long=True), [f"|{existing}"])

    def test_interactive_branch_groups_commands_in_one_undo(self):
        cmds.undoInfo(state=True)
        with patch.object(cmds, "about", return_value=False):
            self.assert_chain(2, "arm", 1, "X")
        self.assertEqual(cmds.undoInfo(query=True, undoName=True), "Joint Chain Builder")
        cmds.undo()
        self.assertEqual(cmds.ls(type="joint", long=True), [])


if __name__ == "__main__":
    standalone.initialize(name="python")
    try:
        unittest.main(verbosity=2)
    finally:
        standalone.uninitialize()
