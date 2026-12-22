"""Guard canonical package imports and the resolved module/package names."""

from __future__ import annotations

import ast
from importlib import import_module, util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = ROOT / "jobpipe"
CANONICAL_PACKAGES = {
    "applicant",
    "application",
    "assessment",
    "analytics",
    "configuration",
    "core",
    "discovery",
    "inbox",
    "interfaces",
    "preparation",
    "use_cases",
    "workers",
    "workflows",
}


def _canonical_modules() -> dict[str, Path]:
    """Map canonical Python module names to source paths."""
    modules = {}
    for package in CANONICAL_PACKAGES:
        for path in (PACKAGE_ROOT / package).rglob("*.py"):
            relative = path.relative_to(ROOT).with_suffix("")
            parts = list(relative.parts)
            if parts[-1] == "__init__":
                parts.pop()
            modules[".".join(parts)] = path
    return modules


def _import_targets(tree: ast.Module, module: str, path: Path) -> set[str]:
    """Return local absolute module names imported by one source file."""
    targets = set()
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names if alias.name.startswith("jobpipe."))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = util.resolve_name("." * node.level + (node.module or ""), package)
            else:
                base = node.module or ""
            if base.startswith("jobpipe"):
                targets.add(base)
                targets.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
    return targets


def test_canonical_subsystem_import_graph_has_no_cycles() -> None:
    """Keep local import dependencies acyclic, including function-local imports."""
    modules = _canonical_modules()
    graph = {name: set() for name in modules}
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for target in _import_targets(tree, name, path):
            while target not in modules and "." in target:
                target = target.rpartition(".")[0]
            if target in modules and target != name:
                graph[name].add(target)

    complete: set[str] = set()
    active: list[str] = []

    def visit(name: str) -> None:
        """Reject a back edge and report the complete import cycle."""
        if name in active:
            start = active.index(name)
            raise AssertionError("Canonical import cycle: " + " -> ".join([*active[start:], name]))
        if name in complete:
            return
        active.append(name)
        for dependency in sorted(graph[name]):
            visit(dependency)
        active.pop()
        complete.add(name)

    for name in sorted(graph):
        visit(name)


def test_canonical_modules_do_not_import_flat_compatibility_facades() -> None:
    """Keep transitional root modules out of canonical subsystem code."""
    facades = {path.stem for path in PACKAGE_ROOT.glob("*.py")} | {"providers"}
    offenders = []
    for package in CANONICAL_PACKAGES:
        for path in (PACKAGE_ROOT / package).rglob("*.py"):
            module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for target in _import_targets(tree, module, path):
                parts = target.split(".")
                if len(parts) == 2 and parts[1] in facades:
                    offenders.append(f"{path.relative_to(ROOT)} -> {target}")
    assert offenders == []


def test_colliding_import_names_resolve_to_package_directories() -> None:
    """Ensure analytics, inbox, and provider imports select their packages."""
    analytics = import_module("jobpipe.analytics")
    inbox = import_module("jobpipe.inbox")
    providers = import_module("jobpipe.discovery.providers")

    assert Path(analytics.__file__).parent.name == "analytics"
    assert Path(inbox.__file__).parent.name == "inbox"
    assert Path(providers.__file__).parent.name == "providers"
