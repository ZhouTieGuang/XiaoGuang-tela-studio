# -*- coding: utf-8 -*-
"""系统与运行时：/health /runtime /settings /models /styles /loras /ui-state /llm 等。"""
from __future__ import annotations

import json
import shutil
import time
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .. import context
from ..errors import ApiError

router = APIRouter(tags=["system"])


@router.get("/health")
def health():
    import socket
    from urllib.parse import urlsplit
    from ...core.constants import APP_ID
    from ...core.runtime import RT
    from ...services import archive as archive_service
    from ...services.image_gen import comfy_cfg
    from ...services.tela_process import tela_health
    from ...runtime.gpu import GPU_ARBITER
    from ...runtime.scheduler import SCHEDULER

    cfg = context.cfg()
    url = context.tela_url()
    tela = tela_health(url, 1.0)
    cc = comfy_cfg(cfg)
    comfy_ok, comfy_err = False, ""
    try:
        parts = urlsplit(cc["base_url"])
        with socket.create_connection((parts.hostname or "127.0.0.1", parts.port or 80), timeout=0.4):
            comfy_ok = True
    except OSError:
        comfy_err = "连不上 ComfyUI（%s）" % cc["base_url"]
    comfy = {"ok": comfy_ok, "url": cc["base_url"], "error": comfy_err}
    ff = archive_service.find_ffmpeg(cfg)
    try:
        disk = shutil.disk_usage(RT.root)
        disk_info = {"free_bytes": int(disk.free), "total_bytes": int(disk.total)}
    except OSError:
        disk_info = {}
    ready = bool(tela and tela.get("ready"))
    return {
        "ok": True,
        "status": "ok" if ready else "degraded",
        "app": APP_ID,
        "tela": {"ready": ready, "health": tela},
        "comfyui": comfy,
        "ffmpeg": {"available": bool(ff), "path": ff or ""},
        "disk": disk_info,
        "scheduler": SCHEDULER.stats(),
        "gpu": GPU_ARBITER.status(),
        "db": RT.db_path,
    }


@router.get("/runtime")
def runtime_status():
    from ...core.constants import APP_ID
    from ...core.runtime import RT
    from ...runtime.gpu import GPU_ARBITER
    from ...runtime.scheduler import SCHEDULER
    from ...services.tela_process import LOCK, STATE, read_log_tail, served_info, tela_health

    cfg = context.cfg()
    url = context.tela_url()
    h = tela_health(url)
    model_info = served_info(cfg, url)  # 内部会拿 LOCK，必须在 with LOCK 之外调用
    with LOCK:
        proc = STATE["proc"]
        alive = bool(proc and proc.poll() is None)
        phase = STATE["phase"]
        if h and h.get("ready") and phase != "stopped":
            phase = "ready"
        payload = {
            "ok": True,
            "app": APP_ID,
            "managed": alive,
            "pid": STATE["pid"],
            "alive": alive,
            "phase": phase,
            "error": STATE["error"],
            "started_at": STATE["started_at"],
            "uptime_s": round(time.time() - STATE["started_at"], 1)
            if STATE["started_at"] and alive else None,
            "health": h,
            "tela_version": (h or {}).get("version") or "",
            "tela_abi": (h or {}).get("abi_version"),
            "config": cfg,
            "active_mode": cfg.get("active_mode") or "video",
            "model": model_info,
            "log_tail": read_log_tail(40) if phase in ("failed", "starting") else "",
            "scheduler": SCHEDULER.stats(),
            "gpu": GPU_ARBITER.status(),
            "db": RT.db_path,
        }
    return payload


@router.post("/runtime/start")
def runtime_start(body: dict | None = Body(default=None)):
    from ...core.config import mode_for_checkpoint, save_config, sync_active_fields
    from ...services.tela_process import STATE, start_serve

    cfg = context.cfg()
    url = context.tela_url()
    data = body if isinstance(body, dict) else {}
    for key in ("listen", "output_dir", "archive_dir", "api_key"):
        if data.get(key):
            cfg[key] = str(data[key]).strip()
    if isinstance(data.get("extra_args"), str):
        cfg.setdefault("models", {}).setdefault(cfg.get("active_mode") or "video",
                                                  {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
    if data.get("checkpoint"):
        ck = str(data["checkpoint"]).strip()
        mode = mode_for_checkpoint(ck)
        cfg.setdefault("models", {}).setdefault(mode, {"checkpoint": "", "extra_args": ""})["checkpoint"] = ck
        cfg["active_mode"] = mode
    sync_active_fields(cfg)
    save_config(cfg)
    result = start_serve(cfg, url)
    result["phase"] = STATE["phase"]
    if not result.get("ok"):
        raise ApiError(409, "tela_start_failed", str(result.get("error") or "启动 tela 失败"), result)
    return result


@router.post("/runtime/stop")
def runtime_stop():
    from ...services.tela_process import stop_serve
    return stop_serve(context.cfg(), context.tela_url())


@router.post("/runtime/restart")
def runtime_restart(body: dict | None = Body(default=None)):
    from ...core.config import mode_for_checkpoint, save_config
    from ...runtime.gpu import GPU_ARBITER, GpuBusy
    from ...services.tela_process import STATE, start_serve, stop_serve
    from ...services.update import _TELA_VERSION_CACHE

    cfg = context.cfg()
    url = context.tela_url()
    data = body if isinstance(body, dict) else {}
    for key in ("listen", "output_dir", "archive_dir", "api_key"):
        if key in data and isinstance(data[key], str):
            cfg[key] = data[key].strip()
    if data.get("checkpoint"):
        ck = str(data["checkpoint"]).strip()
        mode = mode_for_checkpoint(ck)
        cfg.setdefault("models", {}).setdefault(mode, {"checkpoint": "", "extra_args": ""})["checkpoint"] = ck
        cfg["active_mode"] = mode
    if isinstance(data.get("extra_args"), str):
        cfg.setdefault("models", {}).setdefault(cfg.get("active_mode") or "video",
                                                  {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
    save_config(cfg)
    # 唯一准入：重启 tela 会换掉 GPU 上的模型，必须独占 GPU 租约；有任务在跑就直接拒绝
    try:
        lease_cm = GPU_ARBITER.try_lease("gpu:restart", holder="runtime-restart")
        lease_cm.__enter__()
    except GpuBusy as exc:
        raise ApiError(409, "gpu_busy", "GPU 正被任务占用（%s），等当前任务结束再重启" % (exc.kind or exc.holder),
                       {"busy": True, "gpu": exc.to_dict()})
    try:
        _TELA_VERSION_CACHE.update(key="", version="")
        stop_serve(cfg, url)
        time.sleep(1.0)
        result = start_serve(cfg, url)
        result["phase"] = STATE["phase"]
        if not result.get("ok"):
            raise ApiError(409, "tela_restart_failed", str(result.get("error") or "重启 tela 失败"), result)
        return result
    finally:
        lease_cm.__exit__(None, None, None)


@router.post("/runtime/open-dir")
def runtime_open_dir():
    import os
    import subprocess
    import sys
    from ...services.archive import archive_dir
    cfg = context.cfg()
    d = archive_dir(cfg)
    try:
        os.makedirs(d, exist_ok=True)
        if os.name == "nt":
            os.startfile(d)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])
    except Exception as exc:
        raise ApiError(500, "open_dir_failed", str(exc))
    return {"ok": True, "dir": d}


@router.get("/runtime/logs")
def runtime_logs(tail: int = Query(80, ge=1, le=2000)):
    from ...core.runtime import RT
    from ...services.tela_process import read_log_tail
    return {"path": RT.log_path, "text": read_log_tail(tail)}


@router.get("/runtime/update")
def runtime_update_status(force: bool = Query(False)):
    from ...services.update import update_check, update_status_payload
    cfg = context.cfg()
    if force:
        try:
            update_check(cfg, force=True)
        except Exception as exc:
            raise ApiError(502, "update_check_failed", str(exc))
    return update_status_payload(cfg)


@router.post("/runtime/update")
def runtime_update_start():
    from ...services.update import begin_tela_update
    status, payload = begin_tela_update(context.cfg(), context.tela_url())
    if status >= 400 or (isinstance(payload, dict) and payload.get("ok") is False):
        raise ApiError(status if status >= 400 else 409, "update_failed",
                       str((payload or {}).get("error") or "更新失败"), payload)
    return JSONResponse(status_code=status if status != 200 else 202, content=payload)


@router.post("/runtime/switch-model")
def runtime_switch_model(body: dict = Body(...)):
    from ...core.config import mode_for_checkpoint, save_config, sync_active_fields
    from ...runtime.gpu import GPU_ARBITER, GpuBusy
    from ...services.models import image_stack_status, list_checkpoints, preferred_checkpoint
    from ...services.tela_process import STATE, start_serve, stop_serve, tela_health
    from ...services.update import _TELA_VERSION_CACHE
    from ...core.constants import IMAGE_MODEL_ARGS_DEFAULT

    cfg = context.cfg()
    url = context.tela_url()
    mode = (body or {}).get("mode")
    if mode not in ("image", "video"):
        raise ApiError(400, "bad_mode", "mode 必须是 video 或 image")
    # 唯一准入：切换模型 = 卸载旧模型 + 加载新模型，必须独占 GPU 租约；
    # 有生图/视频任务持有租约或排队时直接 409，不再只看 Tela /health
    try:
        lease_cm = GPU_ARBITER.try_lease("gpu:switch", holder="switch-model:%s" % mode)
        lease_cm.__enter__()
    except GpuBusy as exc:
        raise ApiError(409, "gpu_busy", "当前有任务正在使用 GPU（%s），等它结束再切换模型" % (exc.kind or exc.holder),
                       {"busy": True, "gpu": exc.to_dict()})
    try:
        h = tela_health(url)
        if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
            raise ApiError(409, "busy", "当前有任务在跑（队列 %s / 进行中 %s），等它结束再切换模型"
                           % (h.get("jobs_queued", 0), h.get("jobs_in_progress", 0)),
                           {"busy": True})
        if mode == "image":
            st = image_stack_status(cfg)
            if not st["ready"]:
                miss = "、".join(x["subdir"] + "\\" + x["want"] for x in st["missing"])
                raise ApiError(409, "model_missing", "图片模型 Ideogram 4.6 还没下载完整，缺少：" + miss,
                               {"need_download": True, "image": st})
            ckpt = st["checkpoint"]
            cfg.setdefault("models", {}).setdefault("image", {"checkpoint": ckpt, "extra_args": IMAGE_MODEL_ARGS_DEFAULT})
            cfg["models"]["image"]["checkpoint"] = ckpt
        else:
            ckpt = (((cfg.get("models") or {}).get("video") or {}).get("checkpoint") or "").strip()
            if not ckpt:
                cands = [x["name"] for x in list_checkpoints(cfg) if mode_for_checkpoint(x["name"]) == "video"]
                ckpt = preferred_checkpoint([{"name": n} for n in cands]) if cands else ""
                if ckpt:
                    cfg.setdefault("models", {}).setdefault("video", {"checkpoint": "", "extra_args": ""})["checkpoint"] = ckpt
            if ckpt:
                avail = [x["name"] for x in list_checkpoints(cfg)]
                if ckpt not in avail:
                    raise ApiError(409, "model_missing", "找不到视频模型文件：%s（可能没下完整或被移动）" % ckpt)
            else:
                raise ApiError(409, "model_not_configured", "还没配置视频模型 checkpoint，请先到「设置 → 服务 → 视频模型」里选择")
        cfg["active_mode"] = mode
        sync_active_fields(cfg)
        save_config(cfg)
        stop_res = stop_serve(cfg, url)
        if not stop_res.get("ok"):
            raise ApiError(500, "unload_failed", str(stop_res.get("error") or "卸载旧模型失败"), stop_res)
        time.sleep(0.6)
        result = start_serve(cfg, url)
        result.update({"mode": mode, "checkpoint": ckpt, "phase": STATE["phase"],
                       "unloaded": stop_res.get("note", "")})
        if not result.get("ok"):
            raise ApiError(409, "switch_failed", str(result.get("error") or "切换模型失败"), result)
        return result
    finally:
        lease_cm.__exit__(None, None, None)


@router.get("/settings")
def get_settings():
    from ...core.config import CONFIG_PATH, _layout_public
    cfg = context.cfg()
    return {"config": cfg, "config_path": CONFIG_PATH, "resolved": _layout_public()}


@router.patch("/settings")
@router.post("/settings")
def patch_settings(body: dict = Body(...)):
    from ...core import paths as _paths
    from ...core.config import CONFIG_PATH, UI_STATE_PATH, _layout_public, _normalize_image_provider, load_ui_state, save_config, save_ui_state
    from ...services.tela_process import LOCK, STATE
    from ...services.update import _TELA_VERSION_CACHE
    from ...core.constants import COMFY_DEFAULTS, IMAGE_MODEL_ARGS_DEFAULT, IMAGE_MODEL_FILE

    cfg = context.cfg()
    data = body if isinstance(body, dict) else {}
    for key in ("listen", "output_dir", "archive_dir", "api_key"):
        if key in data and isinstance(data[key], str):
            cfg[key] = data[key].strip()
    if "extra_listen" in data and isinstance(data["extra_listen"], str):
        cfg["extra_listen"] = data["extra_listen"].strip()
    if "lan_token" in data and isinstance(data["lan_token"], str):
        cfg["lan_token"] = data["lan_token"].strip()
    if isinstance(data.get("paths"), dict):
        cur_paths = cfg.get("paths") if isinstance(cfg.get("paths"), dict) else {}
        for k in _paths.CONFIGURABLE_KEYS:
            if k in data["paths"] and isinstance(data["paths"][k], str):
                v = data["paths"][k].strip()
                cur_paths[k] = v or _paths.DEFAULT_PATHS[k]
        cfg["paths"] = cur_paths
    if "audio_soft" in data:
        cfg["audio_soft"] = bool(data["audio_soft"])
    models = cfg.setdefault("models", {"video": {"checkpoint": "", "extra_args": ""},
                                       "image": {"checkpoint": IMAGE_MODEL_FILE, "extra_args": IMAGE_MODEL_ARGS_DEFAULT}})
    if isinstance(data.get("models"), dict):
        for m in ("video", "image"):
            patch = data["models"].get(m)
            if isinstance(patch, dict):
                for k in ("checkpoint", "extra_args"):
                    if k in patch and isinstance(patch[k], str):
                        models.setdefault(m, {"checkpoint": "", "extra_args": ""})[k] = patch[k].strip()
    else:
        if isinstance(data.get("checkpoint"), str):
            models.setdefault("video", {"checkpoint": "", "extra_args": ""})["checkpoint"] = data["checkpoint"].strip()
        if isinstance(data.get("extra_args"), str):
            models.setdefault("video", {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
    if data.get("active_mode") in ("video", "image"):
        cfg["active_mode"] = data["active_mode"]
    if isinstance(data.get("image_provider"), str) and data["image_provider"].strip().lower() in ("comfyui", "tela"):
        cfg["image_provider"] = data["image_provider"].strip().lower()
    if isinstance(data.get("comfyui"), dict):
        cur = cfg.get("comfyui") if isinstance(cfg.get("comfyui"), dict) else dict(COMFY_DEFAULTS)
        for k in COMFY_DEFAULTS:
            if k in data["comfyui"] and data["comfyui"][k] is not None:
                cur[k] = data["comfyui"][k]
        cfg["comfyui"] = cur
    cfg = _normalize_image_provider(cfg, cfg)
    save_config(cfg)
    if any(k in data for k in ("paths", "listen", "extra_listen")):
        _TELA_VERSION_CACHE.update(key="", version="")
    with LOCK:
        STATE["error"] = ""
    return {"ok": True, "config": cfg, "config_path": CONFIG_PATH, "resolved": _layout_public()}


@router.get("/models")
def get_models():
    from ...services.models import models_overview
    return models_overview(context.cfg(), context.tela_url())


@router.get("/loras")
def get_loras():
    from ...services.models import list_loras, model_roots
    cfg = context.cfg()
    return {"ok": True, "roots": model_roots(cfg), "loras": list_loras(cfg)}


@router.get("/styles")
def get_styles():
    from ...services.style import styles_payload
    return styles_payload()


@router.get("/checkpoints")
def get_checkpoints():
    from ...services.models import list_checkpoints
    return {"ok": True, "data": list_checkpoints(context.cfg())}


@router.get("/ui-state")
def get_ui_state():
    from ...core.config import UI_STATE_PATH, load_ui_state
    return {"ok": True, "state": load_ui_state(), "path": UI_STATE_PATH}


@router.patch("/ui-state")
@router.put("/ui-state")
def put_ui_state(body: dict = Body(...)):
    from ...core.config import save_ui_state
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "body must be object")
    state = save_ui_state(body)
    return {"ok": True, "state": state}


@router.post("/comfy/status")
def comfy_status(body: dict | None = Body(default=None)):
    from ...core.config import _normalize_image_provider, save_config
    from ...core.constants import COMFY_DEFAULTS
    from ...services.image_gen import comfy_cfg, comfy_ping

    cfg = context.cfg()
    data = body if isinstance(body, dict) else {}
    if isinstance(data.get("base_url"), str) and data["base_url"].strip():
        cur = cfg.get("comfyui") if isinstance(cfg.get("comfyui"), dict) else dict(COMFY_DEFAULTS)
        cur["base_url"] = data["base_url"].strip()
        cfg["comfyui"] = cur
        cfg = _normalize_image_provider(cfg, cfg)
        save_config(cfg)
    res = comfy_ping(cfg)
    res.update({"image_provider": cfg.get("image_provider") or "comfyui", "comfyui": comfy_cfg(cfg),
                "has_template": True, "t2i_only": True})
    return res


@router.get("/llm")
def get_llm():
    from ...services.llm import LLM_PRESETS, llm_cfg
    c = llm_cfg(context.cfg())
    return {"ok": True, "provider": c["provider"], "base_url": c["base_url"], "model": c["model"],
            "temperature": c["temperature"], "reasoning_effort": c["reasoning_effort"],
            "has_key": bool(c["api_key"]), "key_tail": c["api_key"][-4:] if c["api_key"] else "",
            "presets": LLM_PRESETS}


@router.patch("/llm")
@router.post("/llm")
def patch_llm(body: dict = Body(...)):
    from ...services.llm import LLM_EFFORTS, LLM_PRESETS, llm_cfg
    from ...core.config import save_config
    cfg = context.cfg()
    data = body if isinstance(body, dict) else {}
    c = llm_cfg(cfg)
    if data.get("provider") in LLM_PRESETS:
        c["provider"] = data["provider"]
    for k in ("base_url", "model"):
        if isinstance(data.get(k), str):
            c[k] = data[k].strip()
    if isinstance(data.get("api_key"), str) and data["api_key"].strip():
        c["api_key"] = data["api_key"].strip()
    if data.get("clear_key"):
        c["api_key"] = ""
    if isinstance(data.get("temperature"), (int, float)):
        c["temperature"] = float(data["temperature"])
    if data.get("reasoning_effort") in LLM_EFFORTS:
        c["reasoning_effort"] = data["reasoning_effort"]
    save_config(cfg)
    return get_llm()


@router.post("/llm/chat")
async def llm_chat(request: Request):
    """LLM 对话流式接口（SSE）。"""
    from ...services import generation
    from ..deps import sse_events_response as _sse_events_response
    raw = await request.body()
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}") if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    msgs = data.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise ApiError(400, "bad_request", "messages required")
    return _sse_events_response(generation.llm_chat_events(context.cfg(), data))