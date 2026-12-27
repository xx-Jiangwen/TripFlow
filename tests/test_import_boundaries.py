"""AST-only dependency guard for the backend module graph."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src"


@dataclass(frozen=True)
class ImportRecord:
    source: str
    target: str
    names: tuple[str, ...]


def _modules() -> dict[str, tuple[Path, bool]]:
    result: dict[str, tuple[Path, bool]] = {}
    for path in sorted(ROOT.rglob("*.py")):
        parts = list(path.relative_to(ROOT.parent).with_suffix("").parts)
        is_package = parts[-1] == "__init__"
        if is_package:
            parts = parts[:-1]
        result[".".join(parts)] = (path, is_package)
    return result


def _is_type_checking(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Name) and node.id == "TYPE_CHECKING"
    ) or (
        isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"
    )


def _imports(tree: ast.Module):
    """Yield imports, including function-local ones, but skip TYPE_CHECKING."""

    def walk(node: ast.AST):
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            for child in node.orelse:
                yield from walk(child)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield ("import", alias.name, ())
        elif isinstance(node, ast.ImportFrom):
            yield (
                "from",
                node.module or "",
                tuple(alias.name for alias in node.names),
                node.level,
            )
        for child in ast.iter_child_nodes(node):
            yield from walk(child)

    return walk(tree)


def _import_records() -> list[ImportRecord]:
    modules = _modules()
    known = set(modules)
    records: list[ImportRecord] = []
    for source, (path, is_package) in modules.items():
        tree = ast.parse(path.read_text(), filename=str(path))
        package_parts = source.split(".") if is_package else source.split(".")[:-1]
        for item in _imports(tree):
            if item[0] == "import":
                target = item[1]
                if target in known:
                    records.append(ImportRecord(source, target, ()))
                continue
            _, module, names, level = item
            if level:
                keep = len(package_parts) - level + 1
                base_parts = package_parts[:keep]
                target = ".".join(base_parts + ([module] if module else []))
            else:
                target = module
            for name in names or ("*",):
                candidate = f"{target}.{name}" if name != "*" else target
                resolved = candidate if candidate in known else target
                if resolved in known:
                    records.append(ImportRecord(source, resolved, names))
    return records


def _graph() -> dict[str, set[str]]:
    graph = {module: set() for module in _modules()}
    for record in _import_records():
        graph[record.source].add(record.target)
    return graph


def _strong_components(graph: dict[str, set[str]]) -> list[set[str]]:
    index = 0
    indexes: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[set[str]] = []

    def visit(module: str) -> None:
        nonlocal index
        indexes[module] = lowlinks[module] = index
        index += 1
        stack.append(module)
        on_stack.add(module)
        for target in graph[module]:
            if target not in indexes:
                visit(target)
                lowlinks[module] = min(lowlinks[module], lowlinks[target])
            elif target in on_stack:
                lowlinks[module] = min(lowlinks[module], indexes[target])
        if lowlinks[module] != indexes[module]:
            return
        component: set[str] = set()
        while True:
            member = stack.pop()
            on_stack.remove(member)
            component.add(member)
            if member == module:
                break
        components.append(component)

    for module in sorted(graph):
        if module not in indexes:
            visit(module)
    return components


def _cycle_path(component: set[str], graph: dict[str, set[str]]) -> list[str]:
    start = min(component)

    def search(node: str, path: list[str]) -> list[str] | None:
        for target in sorted(graph[node] & component):
            if target == start:
                return [*path, target]
            if target not in path:
                found = search(target, [*path, target])
                if found is not None:
                    return found
        return None

    return search(start, [start]) or [start]


def _package(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def test_module_graph_is_acyclic() -> None:
    graph = _graph()
    cycles = [
        _cycle_path(component, graph)
        for component in _strong_components(graph)
        if len(component) > 1
    ]
    assert not cycles, "\n".join(" -> ".join(cycle) for cycle in cycles)


def _assert_no_edges(source: str, forbidden: tuple[str, ...]) -> None:
    graph = _graph()
    allowed = (source == "src.plugin_host.runtime"
               and graph[source].intersection({"src.plugin_host.registry"}))
    targets = sorted(
        target for target in graph[source]
        if any(_package(target, package) for package in forbidden)
        and target not in (allowed or set())
    )
    assert not targets, f"{source} must not import {targets}"


def test_llm_is_below_business_layers() -> None:
    _assert_no_edges("src.llm", (
        "src.agent", "src.memory", "src.trips", "src.auth",
        "src.plugin_host",
    ))


def test_memory_does_not_depend_on_upper_or_sibling_packages() -> None:
    graph = _graph()
    forbidden = ("src.agent", "src.auth", "src.plugin_host", "src.api")
    violations = {
        module: sorted(
            target for target in targets
            if any(_package(target, package) for package in forbidden)
        )
        for module, targets in graph.items()
        if _package(module, "src.memory")
    }
    assert not {module: targets for module, targets in violations.items() if targets}


def test_trips_package_keeps_service_boundaries() -> None:
    graph = _graph()
    forbidden = (
        "src.memory", "src.agent", "src.plugin_host", "src.llm", "src.api",
    )
    violations = {
        module: sorted(
            target for target in targets
            if any(_package(target, package) for package in forbidden)
        )
        for module, targets in graph.items()
        if _package(module, "src.trips")
    }
    assert not {module: targets for module, targets in violations.items() if targets}


def test_plugin_host_does_not_depend_on_business_layers() -> None:
    graph = _graph()
    forbidden = (
        "src.memory", "src.agent", "src.llm",
    )
    violations = {
        module: sorted(
            target for target in targets
            if any(_package(target, package) for package in forbidden)
        )
        for module, targets in graph.items()
        if _package(module, "src.plugin_host")
    }
    assert not {module: targets for module, targets in violations.items() if targets}


def test_models_imports_no_application_modules() -> None:
    targets = sorted(
        target for target in _graph()["src.models"]
        if target.startswith("src.")
    )
    assert not targets


def test_agent_route_parsing_boundaries() -> None:
    graph = _graph()
    assert "src.agent.resolver" not in graph["src.agent.semantic.parser"]
    assert "src.agent.resolver" not in graph["src.agent.semantic.questions"]
    assert "src.agent.route_plan" not in graph["src.agent.semantic.questions"]
    assert "src.agent.resolver" not in graph["src.agent.route_plan"]
    assert "src.agent.route_plan" not in graph["src.agent.resolver"]


def test_host_planner_is_isolated_from_host_shell() -> None:
    """Planner is a lower capability and must not import the host loop/router."""

    graph = _graph()
    forbidden = ("src.agent.loop", "src.agent.router", "src.agent.route")
    violations = {
        module: sorted(
            target for target in targets
            if any(_package(target, package) for package in forbidden)
        )
        for module, targets in graph.items()
        if _package(module, "src.agent.planner")
    }
    assert not {module: targets for module, targets in violations.items() if targets}


def test_plugin_registry_runtime_boundaries() -> None:
    graph = _graph()
    assert "src.plugin_host.runtime" not in graph["src.plugin_host.registry"]
    runtime_to_registry = [
        record for record in _import_records()
        if record.source == "src.plugin_host.runtime"
        and record.target == "src.plugin_host.registry"
    ]
    assert all(record.names == ("PluginRegistry",) for record in runtime_to_registry)
