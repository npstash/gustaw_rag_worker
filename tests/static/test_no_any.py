"""Reject Any aliases in annotations without rejecting normal calls to ``any``."""

import ast
from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]
SOURCE_ROOT: Path = PROJECT_ROOT / "src"


def _annotation_nodes(module: ast.Module) -> list[ast.expr]:
    annotations: list[ast.expr] = []
    for node in ast.walk(module):
        if isinstance(node, ast.AnnAssign):
            annotations.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            annotations.extend(
                argument.annotation
                for argument in arguments
                if argument.annotation is not None
            )
            if node.args.vararg is not None and node.args.vararg.annotation is not None:
                annotations.append(node.args.vararg.annotation)
            if node.args.kwarg is not None and node.args.kwarg.annotation is not None:
                annotations.append(node.args.kwarg.annotation)
            if node.returns is not None:
                annotations.append(node.returns)
    return annotations


def test_source_annotations_do_not_use_any() -> None:
    violations: list[str] = []
    for source_file in sorted(SOURCE_ROOT.rglob("*.py")):
        module = ast.parse(source_file.read_text(encoding="utf-8"), filename=str(source_file))
        for annotation in _annotation_nodes(module):
            for expression in ast.walk(annotation):
                if isinstance(expression, ast.Name) and expression.id in {"Any", "any"}:
                    violations.append(f"{source_file.relative_to(PROJECT_ROOT)}:{expression.lineno}")
                elif isinstance(expression, ast.Attribute) and expression.attr in {"Any", "any"}:
                    violations.append(f"{source_file.relative_to(PROJECT_ROOT)}:{expression.lineno}")
    assert not violations, "Explicit Any annotations found: " + ", ".join(violations)
