"""Compiler support files must survive packaging."""

import ast
from fnmatch import fnmatch
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[2]
ZIG_TEST_FILES = [
    f"ziglang/lib/std/crypto/pcurves/tests/{name}.zig" for name in ("p256", "p384", "secp256k1")
]


def collected_files(source):
    """Exercise both spec filters on the paths missing from diagnostic 14."""
    fixtures = {"ziglang": ZIG_TEST_FILES, "numpy": ["numpy/tests/data/sample.npz", "numpy/core/data.npz"]}

    def collect(package, **options):
        kept = [
            name
            for name in fixtures.get(package, [])
            if not any(fnmatch(name, pattern) for pattern in options["exclude_datas"])
        ]
        return [(name, str(Path(name).parent)) for name in kept], [], []

    namespace = dict(collect_all=collect, datas=[], binaries=[], hidden=[], Path=Path)
    tree = ast.parse(source)
    loop = next(
        node
        for node in tree.body
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == "package"
    )
    exec(compile(ast.Module(body=[loop], type_ignores=[]), "<package collection>", "exec"), namespace)
    namespace["a"] = SimpleNamespace(datas=[(name, name, "DATA") for name, _ in namespace["datas"]])
    final_filter = next(
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Attribute) and target.attr == "datas" for target in node.targets)
    )
    exec(
        compile(ast.Module(body=[final_filter], type_ignores=[]), "<final data filter>", "exec"), namespace
    )
    return {row[0] for row in namespace["a"].datas}


def test_zig_library_imports_survive_both_filters_while_python_tests_are_omitted():
    files = collected_files((ROOT / "dev/desktop/desktop.spec").read_text(encoding="utf-8"))
    assert set(ZIG_TEST_FILES) <= files
    assert "numpy/core/data.npz" in files
    assert "numpy/tests/data/sample.npz" not in files
