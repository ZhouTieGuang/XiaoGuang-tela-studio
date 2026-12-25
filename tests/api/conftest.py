import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    """隔离的工作区/配置：不改真实 config/studio.json，所有数据落 tmp_path。"""
    from studio.api import context
    from studio.core import config as core_config
    from studio.core import db, paths

    ws = tmp_path / "ws"
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    # 隔离配置文件落点：PATCH /settings、/llm、/comfy/status、/ui-state 等不得写真实 config/
    for mod in (core_config,):
        monkeypatch.setattr(mod, "CONFIG_DIR", str(cfg_dir), raising=False)
        monkeypatch.setattr(mod, "CONFIG_PATH", str(cfg_dir / "studio.json"), raising=False)
        monkeypatch.setattr(mod, "UI_STATE_PATH", str(cfg_dir / "ui-state.json"), raising=False)
    cfg = core_config.default_config()
    cfg["paths"] = {
        "workspace": str(ws),
        "import_dir": str(ws / "import"),
        "drafts": str(ws / "drafts"),
        "backups": str(ws / "backups"),
        "logs": str(ws / "logs"),
        "models": str(tmp_path / "models"),
        "engine": str(tmp_path / "runtime" / "tela"),
        "downloads": str(tmp_path / "runtime" / "downloads"),
        "ffmpeg": "",
    }
    cfg["image_provider"] = "tela"
    cfg["active_mode"] = "video"
    cfg["extra_listen"] = ""
    cfg["lan_token"] = "secret-token"
    # 单元测试默认用 Mock LLM（不出网）；翻译层在 mock provider 下原样返回，专门测试可 monkeypatch
    cfg["llm"] = {"provider": "mock", "model": "mock"}
    layout = core_config.apply_layout(cfg)
    paths.bootstrap_dirs(layout=layout)
    db.reset_cache()
    db.ensure_db()

    context.set_runtime(cfg, "http://127.0.0.1:1")
    try:
        yield cfg
    finally:
        context.reset_runtime()
        core_config.apply_layout({})
        db.reset_cache()


@pytest.fixture
def client(api_env):
    from fastapi.testclient import TestClient
    from studio.api.app import create_app
    app = create_app(config=api_env)
    with TestClient(app) as c:
        yield c