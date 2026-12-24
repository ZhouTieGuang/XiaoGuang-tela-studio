"""领域层纯净性约束：不 import I/O / 时间 / 线程 / 网络模块，也不反向依赖 legacy。"""
import ast
from pathlib import Path

DOMAIN_DIR = Path(__file__).resolve().parents[2] / "studio" / "domain"
BANNED_TOP = {"os", "subprocess", "socket", "time", "threading", "http", "urllib",
              "shutil", "requests", "sqlite3", "random"}


def _domain_files():
    return sorted(DOMAIN_DIR.rglob("*.py"))


def test_domain_has_modules():
    names = {p.relative_to(DOMAIN_DIR).as_posix() for p in _domain_files()}
    for required in ("media.py", "fingerprint.py", "project_validate.py", "compose_plan.py",
                     "style_cards.py", "assets/normalize.py", "assets/sensitive.py",
                     "text/json_salvage.py", "storyboard/templates.py", "storyboard/normalize.py",
                     "storyboard/render.py", "storyboard/validate.py", "storyboard/ref_plan.py"):
        assert required in names, f"缺少领域模块 {required}"


def test_domain_imports_no_io():
    bad = []
    for path in _domain_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in BANNED_TOP:
                        bad.append((path.name, alias.name))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                top = mod.split(".")[0]
                if top in BANNED_TOP:
                    bad.append((path.name, mod))
                if "legacy" in mod or mod.startswith("core") or mod.startswith("studio.legacy"):
                    bad.append((path.name, mod))
    assert bad == [], f"领域层出现禁止的依赖: {bad}"


def test_templates_expose_prompt_rev():
    from studio.domain.storyboard import templates
    assert isinstance(templates.TEMPLATE_VERSION, str) and templates.TEMPLATE_VERSION
    assert isinstance(templates.PROMPT_REV, str) and templates.PROMPT_REV
    assert "subject_definitions:" in templates.STORYBOARD_SYSTEM_V2