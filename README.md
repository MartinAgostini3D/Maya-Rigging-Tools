# Maya Rigging Tools

Three Python tools by Martín Agostini Castro for Autodesk Maya 2026.1 on Windows. The tools use Maya commands, API 2.0 and PySide6. The interface and source comments are in Spanish. [Character portfolio](https://www.artstation.com/ag0stini)

| Tool | Purpose | Changes to the scene |
| --- | --- | --- |
| Joint Chain Builder | Create an evenly spaced joint chain along X, Y or Z from the origin. | Creates joints in one undo step. |
| Rigging Inspector | Find duplicate joint names, non-unit scale and negative scale in a branch or across a scene. | Read-only inspection. |
| Skin Weight Inspector | Check skin weights, normalization and influence counts. The default limit is four significant influences. | Reports issues without rewriting weights. |

## Run in Maya

Download and extract the repository. Open a new scene for the example. In the Python tab of Maya's Script Editor, set the path to the folder containing `tools` and run the following.

```python
import sys
sys.path.insert(0, r"C:\path\to\Maya-Rigging-Tools")
from tools import joint_chain_builder_ui, rigging_inspector_ui, skin_weight_inspector_ui

joint_chain_builder_ui.show()
rigging_inspector_ui.show()
skin_weight_inspector_ui.show()
```

## Scripted example

In a fresh scene, build a five-joint chain at intervals of two scene units, then inspect the resulting branch.

```python
from tools.joint_chain_builder import build_joint_chain
from tools.rigging_inspector import inspect_joints, issues_to_dicts

joints = build_joint_chain(5, "demoSpine", 2.0, "Y")
print(joints)
print(issues_to_dicts(inspect_joints(joints[0])))
```

For a skinned polygon mesh, substitute its full DAG path below. The reader processes weights in blocks of 4,096 vertices. Check diagnostics before interpreting an empty report.

```python
from tools.skin_weight_inspector import inspect_mesh, inspection_to_dict

report = inspect_mesh("|character|body")
print(inspection_to_dict(report))
```

## Tests

Run from the repository root in PowerShell with Maya closed or in a separate process. Tests reset their standalone scene. Do not run them in an interactive session with unsaved work.

```powershell
& "C:\Program Files\Autodesk\Maya2026\bin\mayapy.exe" -B -c "import maya.standalone as m,unittest,sys; m.initialize(name='python'); result=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests')); m.uninitialize(); sys.exit(not result.wasSuccessful())"
```

Verified locally with Maya standalone on Windows. All 86 tests passed. No character files, studio assets or third-party rigs are included.
