# -*- coding: utf-8 -*-
"""配置读写与路径布局应用（config/studio.json、ui-state.json、serve_state.json）。

所有路径默认相对项目根（见 core.paths）；用户改了 paths 后：
``save_config`` → ``apply_layout`` → 刷新 ``RT`` → 通知 layout listener（legacy 旧全局同步更新）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time

from . import paths as _paths
from .constants import COMFY_DEFAULTS, IMAGE_MODEL_FILE, IMAGE_MODEL_ARGS_DEFAULT
from .runtime import RT, log, _read_json_dict

# 配置目录固定为 ROOT/config（配置本身的位置不能再由配置决定）
CONFIG_DIR = str(_paths.ROOT / "config")
CONFIG_PATH = os.path.join(CONFIG_DIR, "studio.json")
UI_STATE_PATH = os.path.join(CONFIG_DIR, "ui-state.json")

_LAYOUT_LISTENERS = []
_CONFIG_WRITE_LOCK = threading.RLock()


def _write_json_atomic_locked(path: str, data) -> None:
    """配置/界面状态/服务状态原子写：进程内互斥 + 独立临时文件（不再共用固定 .tmp）+ 占用短重试。"""
    tmp = "%s.%d.%d.%s.tmp" % (path, os.getpid(), threading.get_ident(), os.urandom(4).hex())
    with _CONFIG_WRITE_LOCK:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            last = None
            for attempt in range(8):
                try:
                    os.replace(tmp, path)
                    return
                except OSError as exc:
                    last = exc
                    time.sleep(0.05 * (attempt + 1))
            if last is not None:
                raise last
        finally:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except OSError:
                pass


def register_layout_listener(fn) -> None:
    """注册布局变化回调：apply_layout 后以解析出的 layout dict 调用（legacy 用来同步旧全局）。"""
    if fn not in _LAYOUT_LISTENERS:
        _LAYOUT_LISTENERS.append(fn)


def apply_layout(cfg: dict) -> dict:
    """按 cfg['paths'] 重新计算全部运行期目录：刷新 RT，并通知监听者。"""
    raw = cfg.get("paths") if isinstance(cfg, dict) and isinstance(cfg.get("paths"), dict) else {}
    layout = RT.apply(raw)
    for fn in list(_LAYOUT_LISTENERS):
        try:
            fn(layout)
        except Exception:
            pass
    return layout


def default_config() -> dict:
    return {
        "schema_version": 1,
        # 全部为相对项目根的路径（见 studio/core/paths.py 与架构文档 §5.6）；想放别处可改成绝对路径
        "paths": dict(_paths.DEFAULT_PATHS),
        "checkpoint": "",
        "listen": "127.0.0.1:8765",
        "output_dir": "",
        "archive_dir": "",
        "api_key": "",
        "extra_args": "",
        "audio_soft": True,
        # 分模式模型：视频生成用 H3，图片生成用 Ideogram 4.6；active_mode = 当前 tela serve 加载的是哪一类
        "active_mode": "video",
        "models": {
            "video": {"checkpoint": "", "extra_args": ""},
            "image": {"checkpoint": IMAGE_MODEL_FILE, "extra_args": IMAGE_MODEL_ARGS_DEFAULT},
        },
        # 生图适配器：comfyui = ComfyUI z-image（默认，快）；tela = 原 Ideogram 4.6（保留，可切回）
        "image_provider": "comfyui",
        "comfyui": dict(COMFY_DEFAULTS),
    }


def _normalize_image_provider(cfg: dict, raw: dict) -> dict:
    prov = str(raw.get("image_provider") or "").strip().lower()
    cfg["image_provider"] = prov if prov in ("tela", "comfyui") else "comfyui"
    rc = raw.get("comfyui") if isinstance(raw.get("comfyui"), dict) else {}
    cc = {}
    for k, dv in COMFY_DEFAULTS.items():
        v = rc.get(k, dv)
        if isinstance(dv, bool):
            v = bool(v)
        elif isinstance(dv, (int, float)):
            try:
                v = type(dv)(v)
            except (TypeError, ValueError):
                v = dv
        else:
            v = str(v).strip() if v is not None else dv
            if not v:
                v = dv
        cc[k] = v
    addr = cc.get("base_url") or COMFY_DEFAULTS["base_url"]
    if not addr.startswith("http"):
        addr = "http://" + addr
    cc["base_url"] = addr.rstrip("/")
    cfg["comfyui"] = cc
    return cfg


def mode_for_checkpoint(name: str) -> str:
    return "image" if "ideogram" in (name or "").lower() else "video"


def sync_active_fields(cfg: dict) -> dict:
    """把顶层 checkpoint / extra_args 同步成 active_mode 对应那一类模型的配置（兼容旧代码/旧前端）。"""
    if cfg.get("active_mode") not in ("video", "image"):
        cfg["active_mode"] = "video"
    m = (cfg.get("models") or {}).get(cfg["active_mode"]) or {}
    cfg["checkpoint"] = m.get("checkpoint", "")
    cfg["extra_args"] = m.get("extra_args", "")
    return cfg


def _normalize_models(cfg: dict, raw: dict) -> dict:
    raw_models = raw.get("models") if isinstance(raw.get("models"), dict) else None
    if raw_models is None:
        # 旧配置迁移：原来的 checkpoint / extra_args 是视频模型（H3），图片模型给官方 Ideogram 4.6 默认值
        vid = {"checkpoint": str(raw.get("checkpoint") or cfg.get("checkpoint") or "").strip(),
               "extra_args": str(raw.get("extra_args") or cfg.get("extra_args") or "").strip()}
        img = {"checkpoint": IMAGE_MODEL_FILE, "extra_args": IMAGE_MODEL_ARGS_DEFAULT}
        cfg["models"] = {"video": vid, "image": img}
        if raw.get("active_mode") not in ("video", "image"):
            cfg["active_mode"] = "video"
    else:
        defaults = {"video": {"checkpoint": "", "extra_args": ""},
                    "image": {"checkpoint": IMAGE_MODEL_FILE, "extra_args": IMAGE_MODEL_ARGS_DEFAULT}}
        for m in ("video", "image"):
            cur = raw_models.get(m) if isinstance(raw_models.get(m), dict) else {}
            cfg["models"][m] = {
                "checkpoint": str(cur.get("checkpoint", defaults[m]["checkpoint"]) or "").strip(),
                "extra_args": str(cur.get("extra_args", defaults[m]["extra_args"]) or "").strip(),
            }
        if raw.get("active_mode") not in ("video", "image"):
            cfg["active_mode"] = "video"
    return sync_active_fields(cfg)


def _layout_public() -> dict:
    """解析后的绝对路径（给设置页展示最终落点用）。"""
    out = {}
    for k, v in (RT.layout or {}).items():
        if v is not None:
            out[k] = str(v)
    return out


def _normalize_paths(cfg: dict, raw: dict) -> dict:
    """paths 段：空则回退相对项目根的默认值，用户显式填的值（相对或绝对）原样保留。"""
    rp = raw.get("paths") if isinstance(raw, dict) and isinstance(raw.get("paths"), dict) else {}
    out = {}
    for k, dv in _paths.DEFAULT_PATHS.items():
        v = rp.get(k)
        s = v.strip() if isinstance(v, str) else ""
        out[k] = s or dv
    cfg["paths"] = out
    return cfg


def _derived_tela_exe(cfg: dict) -> str:
    """tela 可执行文件由 paths.engine 推导（<engine>/bin/tela.exe），不再写进配置。"""
    return str(_paths.engine_exe(RT.layout["engine"]))


def _legacy_config_seed() -> dict:
    """首次生成 config/studio.json 时的一次性设置搬运：只抄旧 ~/.tela-studio/config.json 里的
    设置项（模型参数 / provider / LLM / extra_listen 等），不搬旧项目/任务/草稿等数据，
    也不抄旧的绝对路径（tela_exe / output_dir / archive_dir）。STUDIO_ROOT 指到测试目录时不读。"""
    if (os.environ.get("STUDIO_ROOT") or "").strip():
        return {}
    old = _read_json_dict(os.path.join(os.path.expanduser("~"), ".tela-studio", "config.json"))
    if not old:
        return {}
    keep = ("checkpoint", "listen", "api_key", "extra_args", "audio_soft", "active_mode",
            "models", "image_provider", "comfyui", "llm", "extra_listen", "cuda_variant")
    return {k: old[k] for k in keep if k in old}


def load_config() -> dict:
    cfg = default_config()
    exists = os.path.isfile(CONFIG_PATH)
    raw = _read_json_dict(CONFIG_PATH) if exists else {}
    first_time = not exists
    if first_time:
        raw = _legacy_config_seed()
    cfg.update(raw)
    raw = raw if isinstance(raw, dict) else {}
    _normalize_paths(cfg, raw)
    _normalize_image_provider(_normalize_models(cfg, raw), raw)
    apply_layout(cfg)
    cfg["tela_exe"] = _derived_tela_exe(cfg)
    if first_time:
        try:
            save_config(cfg)
            log("  已生成新配置 %s" % CONFIG_PATH)
        except OSError as exc:
            log("  写入配置失败：%s" % exc)
    return cfg


def save_config(cfg: dict) -> None:
    sync_active_fields(cfg)
    _normalize_paths(cfg, cfg)
    apply_layout(cfg)
    cfg["tela_exe"] = _derived_tela_exe(cfg)
    try:
        _paths.bootstrap_dirs(raw=cfg.get("paths"), layout=RT.layout)
    except OSError:
        pass
    os.makedirs(CONFIG_DIR, exist_ok=True)
    # tela_exe 是派生字段，不落盘；其余照常保存
    data = dict(cfg)
    data.pop("tela_exe", None)
    with _CONFIG_WRITE_LOCK:
        _write_json_atomic_locked(CONFIG_PATH, data)


def active_serve_params(cfg: dict):
    """当前 active_mode 对应的 (mode, checkpoint, extra_args)"""
    mode = cfg.get("active_mode") if cfg.get("active_mode") in ("video", "image") else "video"
    m = (cfg.get("models") or {}).get(mode) or {}
    ckpt = str(m.get("checkpoint") or "").strip()
    extras = str(m.get("extra_args") or "").strip()
    return mode, ckpt, extras


#: 可进入持久化任务 payload 的配置白名单（运行时/媒体/合成 worker 实际读取的键）。
#: 明确不含 api_key / lan_token / llm（LLM 密钥只在请求进程内使用，绝不落任务表、进事件流）。
JOB_CFG_KEYS = (
    "paths", "models", "checkpoint", "extra_args", "active_mode",
    "image_provider", "comfyui", "output_dir", "archive_dir", "audio_soft", "tela_exe",
)


def job_cfg_snapshot(cfg: dict) -> dict:
    """给 JobScheduler payload 用的配置快照：只拷贝白名单键，深拷贝且剔除密钥。"""
    src = cfg if isinstance(cfg, dict) else {}
    snap = {}
    for k in JOB_CFG_KEYS:
        if k in src:
            snap[k] = copy.deepcopy(src[k])
    return snap


def _read_serve_state() -> dict:
    try:
        with open(RT.serve_state_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_serve_state(data: dict) -> None:
    try:
        os.makedirs(RT.state_dir, exist_ok=True)
        _write_json_atomic_locked(RT.serve_state_path, data)
    except OSError:
        pass


def _clear_serve_state() -> None:
    try:
        os.remove(RT.serve_state_path)
    except OSError:
        pass


def load_ui_state() -> dict:
    try:
        with open(UI_STATE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _deep_merge(base: dict, patch: dict) -> dict:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def save_ui_state(patch: dict) -> dict:
    """合并写入前端设置（form/out/ui 等），顶层分模块，避免互相覆盖。"""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    state = load_ui_state()
    if isinstance(patch, dict):
        _deep_merge(state, patch)
    state["updated_at"] = int(time.time())
    _write_json_atomic_locked(UI_STATE_PATH, state)
    return state