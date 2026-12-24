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