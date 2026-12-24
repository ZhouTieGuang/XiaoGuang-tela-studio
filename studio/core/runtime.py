# -*- coding: utf-8 -*-
"""运行期上下文（RT）+ 各层共享的基础工具（日志、ID 校验、原子 JSON 读写、上游鉴权头）。

背景：旧版 legacy.py 把所有运行期目录都做成模块级全局（LAYOUT / JOBS_PATH / ...），
``_apply_layout(cfg)`` 在 load_config / save_config 时重新赋值。拆成多模块后，
各服务不能各自 ``from legacy import JOBS_PATH`` 拿一份字符串快照（布局一变就过期），
所以统一读 ``RT`` 单例的属性，由 ``core.config.apply_layout()`` 负责刷新；
legacy 通过 ``register_layout_listener`` 把新布局同步回自己的旧全局，保持旧代码可调用。
"""
from __future__ import annotations

import json
import os
import threading
import time

from . import paths as _paths


def log(msg: str) -> None:
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def valid_job_id(jid: str) -> bool:
    return bool(jid) and len(jid) <= 128 and all(c.isalnum() or c in "_-" for c in jid)


def _write_json_atomic(path: str, obj, indent=None, retries: int = 10) -> None:
    """Windows 安全的 JSON 原子写：独立临时文件 + os.replace 对占用错误短重试。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = "%s.%d.%d.%s.tmp" % (path, os.getpid(), threading.get_ident(), os.urandom(4).hex())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=indent)
        last = None
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp, path)
                return
            except OSError as exc:
                last = exc
                winerr = getattr(exc, "winerror", None)
                if winerr in (5, 32, 33) or getattr(exc, "errno", None) in (5, 13, 16):
                    time.sleep(0.06 * (attempt + 1))
                    continue
                raise
        raise last  # type: ignore[misc]
    finally:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _read_json_dict(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _upstream_headers(cfg: dict) -> dict:
    """反代/直连 tela serve 时的鉴权头（配置了 api_key 才带）。"""
    key = (cfg.get("api_key") or "").strip()
    if not key:
        return {}
    return {"X-API-Key": key, "Authorization": "Bearer " + key}


class Runtime:
    """解析后的运行期目录（绝对路径）。所有属性随 ``apply()`` 整体刷新。"""

    def __init__(self) -> None:
        self.layout: dict = {}
        self.root: str = str(_paths.ROOT)
        self.state_dir: str = ""
        self.log_path: str = ""
        self.archive_dir_default: str = ""
        self.draft_dir: str = ""
        self.draft_files_dir: str = ""
        self.draft_json_path: str = ""
        self.draft_prompt_guard_path: str = ""
        self.serve_state_path: str = ""
        self.update_dir: str = ""
        self.projects_dir: str = ""
        self.projects_active_path: str = ""
        self.db_path: str = ""
        self.apply({})

    def apply(self, raw_paths: dict | None = None) -> dict:
        layout = _paths.resolve_paths(raw_paths if isinstance(raw_paths, dict) else {})
        ws = layout["workspace"]
        self.layout = layout
        self.root = str(_paths.ROOT)
        self.state_dir = str(layout["state"])
        self.log_path = str(layout["logs"] / "serve.log")
        # 成片默认存 workspace/media/videos，图片默认存 workspace/media/images（见 image_store.images_dir）
        self.archive_dir_default = str(layout["videos"])
        self.draft_dir = str(layout["drafts"])
        self.draft_files_dir = os.path.join(self.draft_dir, "files")
        self.draft_json_path = os.path.join(self.draft_dir, "draft.json")
        self.draft_prompt_guard_path = os.path.join(self.draft_dir, "prompt_guard.json")
        self.serve_state_path = os.path.join(self.state_dir, "serve_state.json")
        self.update_dir = str(layout["downloads"])
        self.projects_dir = str(layout["projects"])
        self.projects_active_path = os.path.join(self.projects_dir, "active.json")
        # 运行态 SQLite（jobs/events/media 索引/kv），见 core/db.py
        self.db_path = str(ws / "studio.db")
        return layout


#: 全局唯一运行期上下文（单进程单实例；测试可用 STUDIO_ROOT 指向临时目录后重新 apply）
RT = Runtime()