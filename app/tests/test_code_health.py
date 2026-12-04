"""Whole-codebase safety checks.

A function-level `from .. import x` when `x` is already imported at the top of the file makes `x`
a LOCAL name for the whole function; any use above that line crashes with UnboundLocalError.
That bug once broke sending chat messages, so this test scans every file for it.
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "pillway"


class NoShadowingImportsTest(unittest.TestCase):
    def test_no_function_reimports_a_module_level_name(self):
        problems = []
        for path in ROOT.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            top = {(a.asname or a.name).split(".")[0]
                   for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom)) for a in node.names}
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(fn):
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        for alias in node.names:
                            name = (alias.asname or alias.name).split(".")[0]
                            if name in top:
                                problems.append(f"{path.relative_to(ROOT)}:{node.lineno} {fn.name} re-imports {name}")
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
