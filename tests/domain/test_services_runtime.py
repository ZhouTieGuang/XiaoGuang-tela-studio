"""P5 结构守卫：目录布局同步、依赖方向、legacy 已删除、升级忙检查注入。"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STUDIO = ROOT / "studio"
SERVICES = STUDIO / "services"
CORE = STUDIO / "core"


def test_apply_layout_syncs_rt(tmp_path):
    from studio.core import config as core_config
    from studio.core.runtime import RT

    layout = core_config.apply_layout({"paths": {
        "workspace": str(tmp_path / "ws"), "drafts": str(tmp_path / "drafts"),
        "logs": str(tmp_path / "logs"), "downloads": str(tmp_path / "dl"),
    }})
    try:
        assert RT.layout == layout
        assert RT.draft_dir == str(tmp_path / "drafts")
        assert RT.log_path == str(tmp_path / "logs" / "serve.log")
        assert RT.update_dir == str(tmp_path / "dl")
        assert RT.projects_dir == str(tmp_path / "ws" / "projects")
        assert RT.db_path == str(tmp_path / "ws" / "studio.db")
        # P5：旧 JSON 状态（jobs/gen_jobs/batch/单项目 story）路径已移除
        for old in ("jobs_path", "gen_jobs_path", "batch_path", "story_dir", "story_project_path"):
            assert not hasattr(RT, old), old
    finally:
        core_config.apply_layout({})


def test_legacy_monolith_removed_and_dependency_direction():
    assert not (STUDIO / "legacy.py").exists(), "P5 应删除 legacy.py"
    bad = []
    for path in list(STUDIO.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "legacy" or mod.endswith(".legacy") or mod.startswith("studio.legacy"):
                    bad.append((path.relative_to(STUDIO).as_posix(), mod))
                for alias in node.names:
                    if alias.name == "legacy":
                        bad.append((path.relative_to(STUDIO).as_posix(), mod + "." + alias.name))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "studio.legacy" or alias.name.endswith(".legacy"):
                        bad.append((path.relative_to(STUDIO).as_posix(), alias.name))
    assert bad == []


def test_no_compat_prefix_refs_in_backend_or_frontend():
    hits = []
    for path in list(STUDIO.rglob("*.py")):
        if "/__studio" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(ROOT).as_posix())
    ui = ROOT / "web" / "ui" / "src"
    for path in list(ui.rglob("*.ts")) + list(ui.rglob("*.vue")):
        if path.name == "schema.d.ts":
            continue
        if "__studio" in path.read_text(encoding="utf-8"):
            hits.append(path.relative_to(ROOT).as_posix())
    assert hits == []


def test_update_busy_check_registered_by_main():
    from studio import main
    from studio.services import update

    main.register_busy_checks()
    assert main._studio_upgrade_busy_reason in update.BUSY_CHECKERS
    # 空闲状态下返回空串（不误拦升级）
    assert isinstance(main._studio_upgrade_busy_reason(), str)