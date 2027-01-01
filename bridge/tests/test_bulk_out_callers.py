"""Nothing in the bridge writes to the cutter's bulk OUT except through wire.write_command."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "seamripper_bridge"


def _bulk_out_uses():
    for path in sorted(SRC.glob("*.py")):
        tree = ast.parse(path.read_text(), str(path))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "bulk_out":
                yield path.name, node, parents


def _enclosing_function(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef):
            return node.name
    return None


def test_bulk_out_is_only_reached_through_write_command():
    uses = list(_bulk_out_uses())
    assert uses, "expected to find the cutter's bulk_out uses"
    for filename, node, parents in uses:
        parent = parents[node]
        where = f"{filename}:{node.lineno}"
        if isinstance(parent, ast.Call) and parent.func is node:
            # A direct call: only the byte-counting wrapper `send` hands to write_command.
            assert (filename, _enclosing_function(node, parents)) == (
                "cutter.py",
                "counting_out",
            ), f"{where} writes to bulk OUT outside write_command"
        else:
            # Any other mention must be the writer handed to write_command.
            assert isinstance(parent, ast.Call), f"{where} passes bulk_out around"
            assert getattr(parent.func, "id", None) == "write_command", (
                f"{where} hands bulk_out to something other than write_command"
            )
            assert parent.args and parent.args[0] is node, f"{where}"


def test_counting_out_is_only_handed_to_write_command():
    tree = ast.parse((SRC / "cutter.py").read_text())
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    names = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "counting_out"]
    assert names
    for name in names:
        parent = parents[name]
        assert isinstance(parent, ast.Call)
        assert getattr(parent.func, "id", None) == "write_command"
        assert parent.args[0] is name
