"""分层约束：router 之间不互相依赖；下层（domain/runtime/adapters/services）不反向依赖 api。"""
import ast
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[2] / "studio"
ROUTERS = STUDIO / "api" / "routers"
ROUTER_NAMES = {p.stem for p in ROUTERS.glob("*.py") if p.stem != "__init__"}
LOWER_LAYERS = ("domain", "runtime", "adapters", "services", "core")


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            yield (node.level, node.module or "", [a.name for a in node.names])
        elif isinstance(node, ast.Import):
            for a in node.names:
                yield (0, a.name, [])


def test_routers_have_no_function_level_imports():
    """路由文件统一模块级 import，禁止在函数体内做延迟 import。"""
    bad = []
    for path in sorted(ROUTERS.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for sub in ast.walk(node):
                if isinstance(sub, (ast.Import, ast.ImportFrom)):
                    bad.append((path.name, sub.lineno))
    assert bad == [], f"路由内仍有函数级 import: {sorted(bad)}"


def test_routers_do_not_import_each_other():
    bad = []
    for path in sorted(ROUTERS.glob("*.py")):
        for level, mod, names in _imports(path):
            if level == 1 and mod in ROUTER_NAMES:
                bad.append((path.name, "from .%s import ..." % mod))
            if mod.startswith("studio.api.routers.") and mod.split(".")[-1] in ROUTER_NAMES:
                bad.append((path.name, mod))
            if level == 1 and mod == "" and any(n in ROUTER_NAMES for n in names):
                bad.append((path.name, "from . import %s" % ",".join(names)))
    assert bad == [], f"router 之间出现直接依赖: {bad}"


def test_lower_layers_do_not_import_api():
    bad = []
    for layer in LOWER_LAYERS:
        base = STUDIO / layer
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            for level, mod, _names in _imports(path):
                if mod == "api" or mod.startswith("api.") or "studio.api" in mod or ".api.routers" in mod:
                    bad.append((str(path.relative_to(STUDIO)), mod))
    assert bad == [], f"下层反向依赖 api 层: {bad}"


def _module_aliases(path: Path):
    """文件里指向其它模块的导入别名（import x as y / from . import a as b）。"""
    aliases = {}
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name.split(".")[0]] = a.name
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name != "*":
                    aliases[a.asname or a.name] = "%s.%s" % ("." * node.level + (node.module or ""), a.name)
    return aliases


def test_no_cross_module_private_imports():
    """跨模块只能引用公开符号：禁止 from x import _private，也禁止 module_alias._private。"""
    bad = []
    for path in sorted(STUDIO.rglob("*.py")):
        for level, mod, names in _imports(path):
            for name in names:
                if name.startswith("_") and not name.startswith("__"):
                    bad.append((str(path.relative_to(STUDIO)), "from %s%s import %s" % ("." * level, mod, name)))
        aliases = _module_aliases(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            attr = node.attr
            if not attr.startswith("_") or attr.startswith("__"):
                continue
            if isinstance(node.value, ast.Name) and node.value.id in aliases and "." in aliases[node.value.id]:
                bad.append((str(path.relative_to(STUDIO)), "%s.%s" % (node.value.id, attr)))
    bad = sorted(set(bad))
    assert bad == [], f"存在跨模块私有符号引用: {bad}"


def test_tests_do_not_import_studio_privates():
    """测试同样只依赖 studio 的公开符号。"""
    bad = []
    for path in sorted((STUDIO.parent / "tests").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            mod = node.module or ""
            if not mod.startswith("studio"):
                continue
            for a in node.names:
                if a.name.startswith("_") and not a.name.startswith("__"):
                    bad.append((str(path.relative_to(STUDIO.parent)), mod, a.name))
    assert bad == [], f"测试引用了 studio 私有符号: {sorted(set(bad))}"