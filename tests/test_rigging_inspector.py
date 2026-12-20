"""Pruebas del inspector sobre escenas desechables de Maya standalone."""

import json
from pathlib import Path
import sys
import unittest

from maya import cmds

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.rigging_inspector import Issue, inspect_joints, issues_to_dicts


class IssueSerializationTests(unittest.TestCase):
    def setUp(self):
        self.issue = Issue("ISOLATED_JOINT", "warning", "|rig|joint", "Joint aislado en la jerarquía.")

    def test_empty_list(self):
        self.assertEqual(issues_to_dicts([]), [])

    def test_single_issue(self):
        self.assertEqual(issues_to_dicts([self.issue]), [{
            "code": "ISOLATED_JOINT",
            "severity": "warning",
            "node_path": "|rig|joint",
            "description": "Joint aislado en la jerarquía.",
        }])

    def test_multiple_issues_keep_the_input_order(self):
        other = Issue("NON_UNIT_SCALE", "info", "|a", "Escala local distinta de uno.")
        converted = issues_to_dicts(iter([self.issue, other, self.issue]))
        self.assertEqual([item["code"] for item in converted], [self.issue.code, other.code, self.issue.code])

    def test_json_dumps_preserves_spanish_text(self):
        converted = issues_to_dicts([self.issue])
        payload = json.dumps(converted, ensure_ascii=False)
        self.assertIn("jerarquía", payload)
        self.assertEqual(json.loads(payload), converted)

    def test_output_can_be_edited_without_changing_originals(self):
        originals = [self.issue, self.issue]
        converted = issues_to_dicts(originals)
        converted[0]["description"] = "Otro texto"
        self.assertEqual(converted[1]["description"], "Joint aislado en la jerarquía.")
        self.assertEqual(self.issue.description, "Joint aislado en la jerarquía.")
        self.assertEqual(originals, [self.issue, self.issue])

    def test_invalid_arguments_and_fields(self):
        for value in (None, "", {}, [self.issue, {}], [Issue("X", "info", "|a", object())]):
            with self.subTest(value=value), self.assertRaises(TypeError):
                issues_to_dicts(value)
        with self.assertRaises(ValueError):
            issues_to_dicts([Issue("X", "unknown", "|a", "Descripción")])


class RiggingInspectorTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)

    def create_node(self, name, parent=None, *, kind="joint"):
        options = {"parent": parent} if parent else {}
        cmds.createNode(kind, name=name, skipSelect=True, **options)
        return f"{parent or ''}|{name}"

    def chain(self, name="root"):
        root = self.create_node(name)
        return root, self.create_node("tip", root)

    def test_empty_scene_and_empty_branch(self):
        group = self.create_node("empty", kind="transform")
        self.assertEqual(inspect_joints(), [])
        self.assertEqual(inspect_joints(group), [])

    def test_valid_chain_under_transform(self):
        group = self.create_node("rig", kind="transform")
        root = self.create_node("root", group)
        self.create_node("tip", root)
        self.assertEqual(inspect_joints(), [])

    def test_duplicate_names_are_reported_in_dag_order(self):
        _, tip_b = self.chain("rigB")
        _, tip_a = self.chain("rigA")
        issues = inspect_joints()
        self.assertTrue(all(isinstance(issue, Issue) for issue in issues))
        self.assertEqual([(issue.code, issue.node_path) for issue in issues], [
            ("DUPLICATE_SHORT_NAME", tip_a),
            ("DUPLICATE_SHORT_NAME", tip_b),
        ])

    def test_local_scale_respects_tolerance(self):
        root, tip = self.chain()
        cmds.setAttr(f"{root}.scaleX", 2)
        cmds.setAttr(f"{tip}.scaleY", 1.00001)
        issues = inspect_joints(tolerance=0.0001)
        self.assertEqual([(issue.code, issue.severity, issue.node_path) for issue in issues], [
            ("NON_UNIT_SCALE", "info", root),
        ])
        self.assertEqual(len(inspect_joints()), 2)

    def test_negative_scale_warns_independently_of_tolerance(self):
        _, tip = self.chain()
        cmds.setAttr(f"{tip}.scaleZ", -1)
        issues = inspect_joints(tolerance=3)
        self.assertEqual([(issue.code, issue.severity, issue.node_path) for issue in issues], [
            ("NEGATIVE_SCALE", "warning", tip),
        ])

    def test_intermediate_transform_between_joints(self):
        root = self.create_node("root")
        spacer = self.create_node("spacer", root, kind="transform")
        tip = self.create_node("tip", spacer)
        self.assertEqual([(issue.code, issue.node_path) for issue in inspect_joints(spacer)], [
            ("INTERMEDIATE_NON_JOINT", tip),
        ])

    def test_isolated_joint_is_warning(self):
        self.chain()
        group = self.create_node("group", kind="transform")
        isolated = self.create_node("solo", group)
        self.create_node("helper", isolated, kind="transform")
        issues = inspect_joints()
        self.assertEqual([(issue.code, issue.severity, issue.node_path) for issue in issues], [
            ("ISOLATED_JOINT", "warning", isolated),
        ])

    def test_scope_includes_root_and_excludes_sibling_branch(self):
        root_a, tip_a = self.chain("rigA")
        root_b, _ = self.chain("rigAB")
        cmds.setAttr(f"{root_a}.scaleX", 2)
        cmds.setAttr(f"{root_b}.scaleY", -1)
        self.assertEqual([(issue.code, issue.node_path) for issue in inspect_joints(root_a)], [
            ("NON_UNIT_SCALE", root_a),
        ])
        self.assertEqual(inspect_joints(tip_a), [])

    def test_missing_and_ambiguous_roots_report_value_error(self):
        self.chain("rigA")
        self.chain("rigB")
        for root in ("|missing", "tip", "rig*"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                inspect_joints(root)

    def test_scene_and_selection_remain_unchanged(self):
        root, tip = self.chain()
        cmds.setAttr(f"{root}.scaleX", -2)
        cmds.select(tip, root, replace=True)
        cmds.file(modified=False)

        def snapshot():
            return (
                sorted(cmds.ls(long=True, dependencyNodes=True)),
                cmds.ls(selection=True, long=True),
                cmds.listRelatives(tip, parent=True, fullPath=True),
                cmds.getAttr(f"{root}.scale"),
                cmds.getAttr(f"{tip}.scale"),
                cmds.file(query=True, modified=True),
            )

        before = snapshot()
        self.assertTrue(inspect_joints())
        self.assertTrue(inspect_joints(root))
        self.assertEqual(snapshot(), before)
