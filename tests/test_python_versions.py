"""The source of PeerCheck imports only what the oldest Python of pyproject.toml holds."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Names of the typing module that Python 3.11 or a later release added.
LATER_TYPING = {
    "LiteralString", "Never", "NotRequired", "Required", "Self", "TypeVarTuple", "Unpack", "assert_never",
    "assert_type", "clear_overloads", "dataclass_transform", "get_overloads", "reveal_type",
    "TypeAliasType", "override",
    "NoDefault", "ReadOnly", "TypeIs", "get_protocol_members", "is_protocol",
}


def test_pyproject_names_python_3_10_as_the_oldest_release():
    assert 'requires-python = ">=3.10"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_source_and_tests_import_no_typing_name_that_python_3_10_lacks():
    found = []
    for path in sorted([*(ROOT / "src").rglob("*.py"), *(ROOT / "tests").rglob("*.py")]):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "typing":
                found += [f"{path.relative_to(ROOT)}: {alias.name}" for alias in node.names if alias.name in LATER_TYPING]
    assert found == []
