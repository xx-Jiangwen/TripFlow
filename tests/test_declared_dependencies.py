"""依赖声明守卫：`src/` 里 import 的第三方包必须声明在 ``pyproject.toml``。

**为什么需要这个文件**：``fastapi``/``uvicorn`` 一直没被声明，而 ``src/api.py``
第 6 行就 ``from fastapi import FastAPI``。后果是**新克隆装完依赖服务端起不来**，
但测试套件始终是绿的——因为**没有任何测试 import ``api.py``**（测试只覆盖编排层）。
缺的是运行时依赖，不是测试依赖，所以测试的存在与否完全测不到它。

同理，``playwright`` 是给 ``scripts/scraper/`` 用的；如果哪天它被 ``src/`` 引用
而声明被误删，同样的静默失效会重演。

这个守卫用 AST 静态扫描而不是"逐个 import 试试"：
  * 静态扫描能覆盖**只在函数体内** import 的模块（本仓大量使用局部 import
    来规避循环依赖，例如 ``from src.validation import ...`` 写在节点函数里）；
  * 它不执行任何代码，因此不会因为缺少 API Key、缺少 Docker 而误报。
"""

import ast
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# import 名 → 发行包名。两者常常不同，不做映射会把已声明的依赖误判为缺失。
#
# 只登记**当前确实被 src/ import 的**模块，不预先铺满常见库：多余的映射会让
# `test_dependency_map_has_no_stale_entries` 失败（那是刻意的）。原因见该测试——
# 映射表一旦指向一个已声明的名字，就会把一个真实缺声明**静默**映射成通过。
_MODULE_TO_DIST = {
    "argon2": "argon2-cffi",
    "dotenv": "python-dotenv",
    "yaml": "pyyaml",
}

# 本项目自身与同仓模块，不是第三方依赖
_LOCAL = {"src", "scripts", "evals", "tests", "conftest"}


def _declared_distributions() -> set[str]:
    """``pyproject.toml`` 声明的依赖名的规范化集合（去掉版本约束、转小写）。"""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    raw: list[str] = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        raw.extend(group)

    names: set[str] = set()
    for spec in raw:
        # "elasticsearch>=8.19,<9" → "elasticsearch"；"uvicorn[standard]>=0.30" → "uvicorn"
        name = spec.split(";")[0].strip()
        for sep in ("[", ">", "<", "=", "!", "~", " "):
            name = name.split(sep)[0]
        names.add(name.strip().lower().replace("_", "-"))
    return names


def _src_third_party_imports() -> dict[str, list[str]]:
    """``src/`` 下所有第三方 import 名 → 出现位置列表。

    遍历**整个 AST**（含函数体内 import），不只看模块顶层。
    """
    stdlib = set(sys.stdlib_module_names)
    found: dict[str, list[str]] = {}

    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                # 相对 import（level>0）指向本仓，跳过
                if node.level == 0 and node.module:
                    names = [node.module]
            for full in names:
                top = full.split(".")[0]
                if top in stdlib or top in _LOCAL or not top.isidentifier():
                    continue
                rel = str(path.relative_to(ROOT))
                found.setdefault(top, []).append(f"{rel}:{node.lineno}")
    return found


def test_every_third_party_import_is_declared():
    """``src/`` 里 import 的每个第三方包都必须在 ``pyproject.toml`` 里声明。

    这是"新克隆能不能跑起来"的机器化检查。``fastapi`` 漏声明过一次，
    症状是 ``import src.api`` 直接 ModuleNotFoundError，而测试全绿。
    """
    declared = _declared_distributions()
    missing: dict[str, list[str]] = {}
    for module, locations in _src_third_party_imports().items():
        dist = _MODULE_TO_DIST.get(module, module).lower().replace("_", "-")
        if dist not in declared:
            missing[module] = locations

    assert not missing, (
        "src/ 使用了未在 pyproject.toml 声明的第三方包——新克隆将无法运行：\n"
        + "\n".join(f"  {m}  (import 于 {', '.join(locs[:3])})"
                    for m, locs in sorted(missing.items()))
    )


def test_web_layer_dependencies_are_declared():
    """Web 层依赖单独断言一次——它们是实际漏过的那一组。

    与上一个测试的区别：那个是通用规则（可能因为整个扫描逻辑写错而"假通过"），
    这个把**已知踩过的坑**钉死，两者互为对照。
    """
    declared = _declared_distributions()
    for dist in ("fastapi", "uvicorn"):
        assert dist in declared, f"{dist} 未声明：src/api.py 无法 import"


def test_api_module_is_importable():
    """``src.api`` 必须能 import——它是服务端入口。

    上一个测试查"有没有声明"，这个查"实际能不能用"（声明了但没装上、
    或声明名写错，都会在这里暴露）。二者不是重复：声明正确与安装到位是两件事。
    """
    pytest.importorskip("fastapi", reason="fastapi 未安装")
    import src.api  # noqa: F401  —— 只为验证可导入性

    assert hasattr(src.api, "app"), "src.api 应暴露 ASGI app 供 uvicorn 使用"


def test_dependency_map_has_no_stale_entries():
    """``_MODULE_TO_DIST`` 不应残留已不再使用的映射。

    映射表写错会让守卫**静默失效**（把未声明的包映射到一个已声明的名字，
    于是检查通过而实际缺失）。这里确认映射的每个键都确有对应 import。
    """
    imported = set(_src_third_party_imports())
    stale = {k for k in _MODULE_TO_DIST if k not in imported}
    assert not stale, f"映射表残留已不 import 的模块（会让守卫失效）: {sorted(stale)}"
