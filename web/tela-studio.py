#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tela Studio 控制台启动器
========================
双击后做四件事：
  1. 检查本机 8765 上是不是已经有 tela serve 在跑，没有就自动拉起来（可 --no-autostart 关掉）；
  2. 起一个本地 HTTP 服务，托管新版 Vue 前端（web/app/）并反代 tela 接口；
  3. 把 /v1/*、/health 等请求反代到 tela serve（同源，绕开浏览器跨域限制）；
  4. 提供 /__studio/* 管理接口：启动、停止、重启、看日志、读写配置、列检查点。

用法：
    python tela-studio.py                     # 默认：自动启动 tela，端口 8770
    python tela-studio.py --no-autostart      # 只开页面，不自动拉起模型
    python tela-studio.py --port 8770 --tela http://127.0.0.1:8765
"""

import argparse
import base64
import hashlib
import http.client
import json
import math
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

APP_ID = "tela-studio"
ROOT = os.path.dirname(os.path.abspath(__file__))
# 新 Vue 前端的入口（web/app/index.html）；旧 web/*.html 已移除
APP_ENTRY = "index.html"
CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".tela-studio")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
UI_STATE_PATH = os.path.join(CONFIG_DIR, "ui-state.json")
LOG_PATH = os.path.join(CONFIG_DIR, "serve.log")
# tela serve 的成片只在内存/临时目录保留约 1 小时，重启即丢；
# 工作台在任务完成后立刻把 mp4 抓到这个目录长期保存。
ARCHIVE_DIR_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "output")
DRAFT_DIR = os.path.join(CONFIG_DIR, "draft")
DRAFT_FILES_DIR = os.path.join(DRAFT_DIR, "files")
DRAFT_JSON_PATH = os.path.join(DRAFT_DIR, "draft.json")
# 防止「后台改了草稿提示词，但旧页面关闭时 beforeunload 的 sendBeacon 把旧提示词回写覆盖」
# 文件内容：{"old": 旧提示词原文, "prompt": 新提示词, "until": 过期时间戳}；仅短期生效，自动过期
DRAFT_PROMPT_GUARD_PATH = os.path.join(DRAFT_DIR, "prompt_guard.json")
JOBS_PATH = os.path.join(CONFIG_DIR, "jobs.json")
# 记录当前 tela serve 是用哪个模型的哪一类配置拉起的（控制台重启后复用外部 serve 时还能认出来）
SERVE_STATE_PATH = os.path.join(CONFIG_DIR, "serve_state.json")
# 服务端后台生图任务（刷新/重启页面不丢，完成后自动回绑资产）
GEN_JOBS_PATH = os.path.join(CONFIG_DIR, "gen_jobs.json")
# 画面风格库（33 张内置风格卡，源自 E:\动态漫\knowledge\style_cards.yaml，已转成 JSON）
STYLE_CARDS_PATH = os.path.join(ROOT, "style_cards.json")
# Tela 一键升级：仅在用户确认后才会下载/替换；临时文件放配置目录，备份放安装目录 _backup/
TELA_REPO = (os.environ.get("TELA_STUDIO_REPO") or "sfumato-ai/tela").strip()
TELA_UPDATE_API_BASE = (os.environ.get("TELA_UPDATE_API_BASE") or "https://api.github.com").rstrip("/")
UPDATE_DIR = os.path.join(CONFIG_DIR, "update")
TELA_UPDATE_ALLOWED_ENTRIES = {
    "bin", "lib", "assets", "presets", "include",
    "LICENSE", "LICENSE.LGPL-2.1", "THIRD_PARTY_NOTICES.txt",
}
DEFAULT_STYLE_ID = "real"
# 生图适配器默认配置：默认走 ComfyUI 的 z-image（快）；image_provider="tela" 时走原 Ideogram 4.6（保留不删）
COMFY_DEFAULTS = {
    "base_url": "http://127.0.0.1:8001",
    "model": "z_image_turbo_int8_convrot.safetensors",
    "text_encoder": "qwen_3_4b_fp8_mixed.safetensors",
    "vae": "ae.safetensors",
    "steps": 8,
    "cfg": 1.0,
    "sampler": "res_multistep",
    "scheduler": "simple",
    "shift": 3.0,
    "timeout": 300,
}

# Ideogram 4.6（图片模型）官方权重清单：TELA_MODELS 下按 ComfyUI 目录布局放置
IMAGE_MODEL_FILE = "ideogram_4.6_int8_convrot.safetensors"
IMAGE_MODEL_ARGS_DEFAULT = "--steps 12 --sampler euler --quant dit=int8 --quant text=int8 --vram-budget 7gb"
IMAGE_HF_REPO = "ideogram-ai/Ideogram-4.6-dev-Comfy"
IMAGE_STACK = [
    {"key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
     "names": ["ideogram_4.6_int8_convrot.safetensors", "ideogram_4.6_bf16.safetensors"],
     "want": "ideogram_4.6_int8_convrot.safetensors", "size": "9.0 GB"},
    {"key": "text", "role": "文本编码器 Qwen3-VL-8B", "subdir": "text_encoders",
     "names": ["qwen3vl_8b_int8_convrot.safetensors", "qwen3vl_8b_bf16.safetensors"],
     "want": "qwen3vl_8b_int8_convrot.safetensors", "size": "8.8 GB"},
    {"key": "vae", "role": "VAE Flux.2", "subdir": "vae",
     "names": ["flux2-vae.safetensors", "flux2_vae.safetensors"],
     "want": "flux2-vae.safetensors", "size": "321 MB"},
]

# MiniMax H3 视频模型运行所需权重（仅检查 Minimax/H3 权重；其他视频模型只检查 checkpoint 本身）
VIDEO_H3_STACK = [
    {"key": "text", "role": "文本编码器 Qwen3-VL-32B", "subdir": "text_encoders",
     "names": ["qwen3vl_32b_minimax_h3_int4.safetensors",
               "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
               "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
               "qwen3vl_32b_minimax_h3-Q2_K_M.gguf"],
     "want": "qwen3vl_32b_minimax_h3_int4.safetensors", "size": "14.7 GB"},
    {"key": "video_vae", "role": "视频 VAE", "subdir": "vae",
     "names": ["minimax_h3_video_vae_int8_convrot.safetensors",
               "minimax_h3_video_vae_fp16.safetensors"],
     "want": "minimax_h3_video_vae_int8_convrot.safetensors", "size": "2.6 GB"},
    {"key": "audio_vae", "role": "音频 VAE", "subdir": "vae",
     "names": ["minimax_h3_audio_vae_fp32.safetensors"],
     "want": "minimax_h3_audio_vae_fp32.safetensors", "size": "560 MB"},
]

# 文件 → (Hugging Face 仓库, 仓库内路径)，仅用于缺失模型时的下载提示
MODEL_HF_FILES = {
    "minimax-h3-ref2va-int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "dit/minimax-h3-ref2va-int4.safetensors"),
    "minimax-h3-fl2va-int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "dit/minimax-h3-fl2va-int4.safetensors"),
    "minimax_h3_ref2va_pruned_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
    "minimax_h3_fl2va_pruned_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
    "qwen3vl_32b_minimax_h3_int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors"),
    "qwen3vl_32b_minimax_h3_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors"),
    "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    "minimax_h3_video_vae_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_int8_convrot.safetensors"),
    "minimax_h3_video_vae_fp16.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
    "minimax_h3_audio_vae_fp32.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
}

PROXY_PREFIX = ("/v1/", "/v1", "/health", "/free", "/metrics", "/events")
STUDIO_PREFIX = "/__studio"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".map": "application/json; charset=utf-8",
}

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}


def log(msg: str) -> None:
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


# ============================================================
# 配置
# ============================================================
def default_config() -> dict:
    here = os.path.dirname(ROOT)
    exe = os.path.join(here, "bin", "tela.exe")
    return {
        "tela_exe": exe if os.path.isfile(exe) else "tela",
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


def load_config() -> dict:
    cfg = default_config()
    raw = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        cfg.update(raw)
    except (OSError, ValueError):
        raw = {}
    return _normalize_image_provider(_normalize_models(cfg, raw if isinstance(raw, dict) else {}), raw if isinstance(raw, dict) else {})


def save_config(cfg: dict) -> None:
    sync_active_fields(cfg)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def active_serve_params(cfg: dict):
    """当前 active_mode 对应的 (mode, checkpoint, extra_args)"""
    mode = cfg.get("active_mode") if cfg.get("active_mode") in ("video", "image") else "video"
    m = (cfg.get("models") or {}).get(mode) or {}
    ckpt = str(m.get("checkpoint") or "").strip()
    extras = str(m.get("extra_args") or "").strip()
    return mode, ckpt, extras


def _read_serve_state() -> dict:
    try:
        with open(SERVE_STATE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_serve_state(data: dict) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = SERVE_STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, SERVE_STATE_PATH)
    except OSError:
        pass


def _clear_serve_state() -> None:
    try:
        os.remove(SERVE_STATE_PATH)
    except OSError:
        pass


def find_stack_file(cfg: dict, item: dict):
    for root in model_roots(cfg):
        d = os.path.join(root, item["subdir"])
        for n in item["names"]:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = 0
                return {"name": n, "path": p, "dir": d, "bytes": size}
    return None


def image_stack_status(cfg: dict) -> dict:
    """Ideogram 4.6 所需权重是否齐全（DiT + Qwen3-VL-8B 文本编码器 + Flux.2 VAE）"""
    roots = model_roots(cfg)
    base = roots[0] if roots else os.path.join(os.path.expanduser("~"), ".tela", "models")
    stack, missing, found = [], [], {}
    for item in IMAGE_STACK:
        hit = find_stack_file(cfg, item)
        stack.append({
            "key": item["key"], "role": item["role"], "subdir": item["subdir"],
            "want": item["want"], "size": item["size"], "ok": bool(hit),
            "name": hit["name"] if hit else "",
            "path": hit["path"] if hit else os.path.join(base, item["subdir"], item["want"]),
            "bytes": hit["bytes"] if hit else 0,
        })
        if hit:
            found[item["key"]] = hit["name"]
        else:
            missing.append(stack[-1])
    tok = ""
    exe_dir = os.path.dirname(cfg.get("tela_exe") or "")
    if exe_dir:
        for rel in ("assets/qwen2-tokenizer", "../assets/qwen2-tokenizer", "../../assets/qwen2-tokenizer"):
            cand = os.path.normpath(os.path.join(exe_dir, rel))
            if os.path.isdir(cand):
                tok = cand
                break
    need = []
    for item in IMAGE_STACK:
        if item["key"] in found:
            continue
        need.append(item["subdir"] + "/" + item["want"])
    cmd = ""
    if need:
        cmd = 'huggingface-cli download %s %s --local-dir "%s"' % (IMAGE_HF_REPO, " ".join(need), base)
    return {
        "ready": not missing,
        "checkpoint": found.get("dit") or "",
        "stack": stack,
        "missing": missing,
        "tokenizer": tok,
        "tokenizer_ok": bool(tok),
        "hf_repo": IMAGE_HF_REPO,
        "root": base,
        "download_files": need,
        "download_cmd": cmd,
    }


def _hf_info_for_file(name: str, subdir: str, root: str):
    """返回缺失模型文件的仓库链接与目标路径（未知文件只给目标路径）。"""
    item = MODEL_HF_FILES.get(name or "")
    if not item:
        return "", "", "", os.path.join(root, subdir, name) if name else ""
    repo, repo_path = item
    url = "https://huggingface.co/%s/blob/main/%s" % (repo, repo_path)
    return repo, repo_path, url, os.path.join(root, subdir, name)


def video_stack_status(cfg: dict) -> dict:
    """当前视频模型是否齐全：检查 checkpoint；H3 还检查文本编码器、视频 VAE、音频 VAE。"""
    roots = model_roots(cfg)
    base = roots[0] if roots else os.path.join(os.path.expanduser("~"), ".tela", "models")
    vm = ((cfg or {}).get("models") or {}).get("video") or {}
    configured = str(vm.get("checkpoint") or cfg.get("checkpoint") or "").strip()
    stack, missing = [], []
    if not configured:
        item = {
            "key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
            "want": "", "size": "", "ok": False, "name": "", "path": "",
            "bytes": 0, "target": os.path.join(base, "diffusion_models"),
            "repo": "", "repo_file": "", "hf_url": "",
        }
        stack.append(item)
        missing.append(item)
    else:
        dit_item = {
            "key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
            "names": [configured], "want": configured, "size": "",
        }
        hit = find_stack_file(cfg, dit_item)
        repo, repo_file, url, target = _hf_info_for_file(configured, "diffusion_models", base)
        item = {
            "key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
            "want": configured, "size": "", "ok": bool(hit), "name": hit["name"] if hit else "",
            "path": hit["path"] if hit else target, "bytes": hit["bytes"] if hit else 0,
            "target": target, "repo": repo, "repo_file": repo_file, "hf_url": url,
        }
        stack.append(item)
        if not hit:
            missing.append(item)
        low = configured.lower()
        if "h3" in low or "minimax" in low:
            for it in VIDEO_H3_STACK:
                hit2 = find_stack_file(cfg, it)
                repo2, repo_file2, url2, target2 = _hf_info_for_file(it["want"], it["subdir"], base)
                stack.append({
                    "key": it["key"], "role": it["role"], "subdir": it["subdir"],
                    "want": it["want"], "size": it["size"], "ok": bool(hit2),
                    "name": hit2["name"] if hit2 else "", "path": hit2["path"] if hit2 else target2,
                    "bytes": hit2["bytes"] if hit2 else 0, "target": target2,
                    "repo": repo2, "repo_file": repo_file2, "hf_url": url2,
                })
                if not hit2:
                    missing.append(stack[-1])
    ready = bool(configured) and not missing
    err = ""
    if not configured:
        err = "尚未配置视频模型。请先下载模型文件，再在下方 checkpoint 中选择。"
    elif missing:
        err = "缺少视频模型文件：" + "、".join((x.get("role") or "模型") + "（" + (x.get("want") or "未命名") + "）" for x in missing)
    return {
        "ready": ready,
        "configured": configured,
        "checkpoint": configured,
        "stack": stack,
        "missing": missing,
        "root": base,
        "error": err,
        "is_h3": bool(configured and ("h3" in configured.lower() or "minimax" in configured.lower())),
    }


def video_missing_error(vst: dict) -> str:
    vst = vst or {}
    msg = vst.get("error") or "视频模型文件不完整"
    items = []
    for m in (vst.get("missing") or []):
        if m.get("want"):
            items.append("%s\\%s" % (m.get("subdir") or "", m.get("want")))
    if items:
        msg += "。需要放到模型目录：" + "、".join(items)
    if vst.get("root"):
        msg += "（模型目录：%s）" % vst["root"]
    msg += "。请到「设置 → 模型与启动参数」查看下载提示。"
    return msg


def models_overview(cfg: dict, url: str) -> dict:
    img = image_stack_status(cfg)
    installed = [x["name"] for x in list_checkpoints(cfg)]
    vid = video_stack_status(cfg)
    vid["exists"] = bool(vid.get("checkpoint")) and any(
        x.get("key") == "dit" and x.get("ok") for x in (vid.get("stack") or [])
    )
    vid["installed"] = [n for n in installed if mode_for_checkpoint(n) == "video"]
    img["configured"] = ((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or ""
    img["exists"] = bool(img.get("checkpoint")) and img["checkpoint"] in installed
    img["installed"] = [n for n in installed if mode_for_checkpoint(n) == "image"]
    return {
        "ok": True,
        "roots": model_roots(cfg),
        "active_mode": cfg.get("active_mode") or "video",
        "models": cfg.get("models") or {},
        "video": vid,
        "image": img,
        "image_provider": cfg.get("image_provider") or "comfyui",
        "comfyui": comfy_cfg(cfg),
        "served": served_info(cfg, url),
    }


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
    tmp = UI_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, UI_STATE_PATH)
    return state


def model_roots(cfg: dict):
    roots = []
    for key in ("TELA_MODELS", "COMFYUI_MODELS"):
        v = os.environ.get(key)
        if v and v.lower() != "off":
            roots.append(v)
    roots.append(os.path.join(os.path.expanduser("~"), ".tela", "models"))
    roots.append(os.path.join(os.path.expanduser("~"), "ComfyUI", "models"))
    seen, out = set(), []
    for r in roots:
        p = os.path.abspath(os.path.expanduser(r))
        if p not in seen and os.path.isdir(p):
            seen.add(p)
            out.append(p)
    return out


def list_checkpoints(cfg: dict):
    items = []
    for root in model_roots(cfg):
        d = os.path.join(root, "diffusion_models")
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            low = name.lower()
            if not low.endswith(".safetensors"):
                continue
            if any(k in low for k in ("upscal", "relayvsr", "seedvr")):
                continue  # 超分模型不能当主模型用
            path = os.path.join(d, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            items.append({"name": name, "bytes": size, "dir": d})
    items.sort(key=lambda x: -x["bytes"])
    return items


def preferred_checkpoint(items):
    """优先挑多图参考（ref2va）的 H3 权重。"""
    for key in ("ref2va", "h3", "int4"):
        for it in items:
            if key in it["name"].lower():
                return it["name"]
    return items[0]["name"] if items else ""


def list_loras(cfg: dict):
    """扫描模型根目录 loras/ 下的 safetensors，供设置页 LoRA 下拉选择。"""
    items, seen = [], set()
    for root in model_roots(cfg):
        d = os.path.join(root, "loras")
        if not os.path.isdir(d):
            continue
        for dirpath, _dirnames, filenames in os.walk(d):
            for name in filenames:
                low = name.lower()
                if not low.endswith(".safetensors"):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, d).replace("\\", "/")
                if rel in seen:
                    continue
                seen.add(rel)
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                rl = rel.lower()
                kind = "video" if any(k in rl for k in ("h3", "anyflow2", "minimax", "pika")) else "other"
                items.append({"name": rel, "bytes": size, "kind": kind})
    items.sort(key=lambda x: (x["kind"] != "video", -x["bytes"], x["name"]))
    return items


# ============================================================
# 成片归档
# ============================================================
ARCHIVE_LOCK = threading.Lock()
ARCHIVE_META_LOCK = threading.RLock()
ARCHIVING = set()


def archive_dir(cfg: dict) -> str:
    d = (cfg.get("archive_dir") or "").strip() or ARCHIVE_DIR_DEFAULT
    d = os.path.abspath(os.path.expanduser(d))
    os.makedirs(d, exist_ok=True)
    return d


def valid_job_id(jid: str) -> bool:
    return bool(jid) and len(jid) <= 128 and all(c.isalnum() or c in "_-" for c in jid)


def _archive_paths(d: str, jid: str):
    return (
        os.path.join(d, jid + ".mp4"),
        os.path.join(d, jid + ".json"),
        os.path.join(d, jid + ".part"),
    )


def archive_poster_path(d: str, jid: str) -> str:
    return os.path.join(d, jid + ".jpg")


def find_ffmpeg(cfg: dict) -> str:
    cands = []
    envp = (os.environ.get("TELA_FFMPEG") or "").strip()
    if envp:
        cands.append(envp)
    exe_dir = os.path.dirname(cfg.get("tela_exe") or "")
    if exe_dir:
        cands += [os.path.join(exe_dir, "ffmpeg.exe"), os.path.join(exe_dir, "ffmpeg")]
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    cands += [
        os.path.expanduser(r"~\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def archive_poster_gen(cfg: dict, jid: str) -> bool:
    """用 ffmpeg 截取成片第一帧做封面（id.jpg）。"""
    if not valid_job_id(jid):
        return False
    d = archive_dir(cfg)
    mp4 = os.path.join(d, jid + ".mp4")
    jpg = archive_poster_path(d, jid)
    if os.path.isfile(jpg) and os.path.getsize(jpg) > 0:
        return True
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        return False
    ff = find_ffmpeg(cfg)
    if not ff:
        return False
    tmp = jpg + ".tmp.jpg"
    cmd = [ff, "-y", "-loglevel", "error", "-i", mp4, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, **kwargs)
    except Exception:
        return False
    try:
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, jpg)
            return True
    except OSError:
        pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def _spawn_poster(cfg: dict, jid: str):
    threading.Thread(target=archive_poster_gen, args=(cfg, jid), daemon=True).start()


def tail_frame_image(cfg: dict, vid: str, label: str = "") -> str:
    """把归档视频的最后一帧抽成图片库条目（iid=tail_<vid>），供 prev_tail 参考预填使用。
    返回图片库 iid；视频不存在、无 ffmpeg 或抽帧失败时返回空串。"""
    if not valid_job_id(vid):
        return ""
    d = archive_dir(cfg)
    mp4 = os.path.join(d, vid + ".mp4")
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        return ""
    iid = ("tail_" + vid)[:120]
    png, jp, _ = image_paths(cfg, iid)
    try:
        if os.path.isfile(png) and os.path.isfile(jp) and os.path.getmtime(png) >= os.path.getmtime(mp4):
            return iid
    except OSError:
        pass
    ff = find_ffmpeg(cfg)
    if not ff:
        return ""
    tmp = png + ".tmp.png"
    # -sseof -1 + -update 1：从结尾前 1 秒开始逐帧覆盖写同一文件，最终留下最后一帧
    cmd = [ff, "-y", "-loglevel", "error", "-sseof", "-1", "-i", mp4, "-an", "-update", "1", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, **kwargs)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return ""
    try:
        if not (os.path.isfile(tmp) and os.path.getsize(tmp) > 0):
            raise OSError("empty tail frame")
        with open(tmp, "rb") as fh:
            blob = fh.read()
        image_save(cfg, {
            "id": iid,
            "createdAt": int(time.time()),
            "prompt": "上一镜结束帧（自动抽取自 %s%s）" % (vid, (" · " + label) if label else ""),
            "model": "tail-frame",
            "refsCount": 0,
            "data": "data:image/png;base64," + base64.b64encode(blob).decode("ascii"),
        })
        return iid
    except Exception:
        return ""
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


AUDIO_SOFT_FILTER = "highpass=f=60,lowpass=f=8000"


def audio_soft_pass(cfg: dict, mp4: str) -> bool:
    """音轨柔化：衰减 H3 音频生成的高频嘶声床（60Hz 高通 + 8kHz 低通），视频流无损 copy。
    失败或无 ffmpeg 时保留原音轨（返回 False）。"""
    ff = find_ffmpeg(cfg)
    if not ff or not os.path.isfile(mp4):
        return False
    tmp = mp4 + ".soft.mp4"
    cmd = [ff, "-y", "-loglevel", "error", "-i", mp4,
           "-map", "0:v:0", "-c:v", "copy",
           "-map", "0:a?", "-af", AUDIO_SOFT_FILTER, "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, **kwargs)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    try:
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, mp4)
            return True
        if os.path.isfile(tmp):
            os.remove(tmp)
    except OSError:
        pass
    return False


def archive_list(cfg: dict):
    d = archive_dir(cfg)
    out = []
    for name in os.listdir(d):
        if not name.endswith(".mp4"):
            continue
        jid = name[:-4]
        mp4 = os.path.join(d, name)
        try:
            st = os.stat(mp4)
        except OSError:
            continue
        meta = {}
        jp = os.path.join(d, jid + ".json")
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                meta = {}
        jpg = archive_poster_path(d, jid)
        poster = os.path.isfile(jpg) and os.path.getsize(jpg) > 0
        elapsed = meta.get("elapsed")
        if elapsed is None and isinstance(meta.get("upstream"), dict):
            elapsed = meta["upstream"].get("elapsed_s")
        try:
            elapsed = round(float(elapsed), 3) if elapsed is not None and elapsed != "" else None
        except (TypeError, ValueError):
            elapsed = None
        out.append({"id": jid, "size": st.st_size, "mtime": int(st.st_mtime), "poster": poster,
                    "elapsed": elapsed, "meta": meta})
    out.sort(key=lambda x: -x["mtime"])
    return out


def _upstream_headers(cfg: dict) -> dict:
    key = (cfg.get("api_key") or "").strip()
    if not key:
        return {}
    return {"X-API-Key": key, "Authorization": "Bearer " + key}


def archive_save_meta(cfg: dict, jid: str, extra) -> None:
    if not valid_job_id(jid) or not isinstance(extra, dict):
        return
    d = archive_dir(cfg)
    _, jp, _ = _archive_paths(d, jid)
    with ARCHIVE_META_LOCK:
        meta = {}
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                meta = {}
        for k, v in extra.items():
            if v is not None and v != "":
                meta[k] = v
        meta["archived_at"] = int(time.time())
        _write_json_atomic(jp, meta, indent=2)


def archive_fetch(cfg: dict, jid: str, tela_url: str) -> dict:
    """从 tela content 接口完整拉取成片并原子落盘。"""
    if not valid_job_id(jid):
        return {"ok": False, "error": "bad job id"}
    d = archive_dir(cfg)
    mp4, _, part = _archive_paths(d, jid)
    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
        # 已归档也确保封面同步生成：批量任务/刷新后立即能显示封面
        jpg = archive_poster_path(d, jid)
        if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
            archive_poster_gen(cfg, jid)
        return {"ok": True, "already": True, "size": os.path.getsize(mp4)}

    with ARCHIVE_LOCK:
        if jid in ARCHIVING:
            return {"ok": True, "started": True, "note": "already archiving"}
        ARCHIVING.add(jid)
    tmp = "%s.%d" % (part, os.getpid())
    conn = None
    try:
        parts = urlsplit(tela_url)
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=600)
        conn.request("GET", "/v1/videos/%s/content" % jid, headers=_upstream_headers(cfg))
        resp = conn.getresponse()
        if resp.status != 200:
            body = resp.read(2000).decode("utf-8", "replace")
            return {"ok": False, "status": resp.status, "error": body or ("HTTP %s" % resp.status)}
        n = 0
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
                n += len(chunk)
        if n <= 0:
            return {"ok": False, "error": "empty content"}
        os.replace(tmp, mp4)
        if cfg.get("audio_soft", True):
            if audio_soft_pass(cfg, mp4):
                log("  [archive] %s 音轨已柔化（60Hz-8kHz）" % jid)
            else:
                log("  [archive] %s 音轨柔化失败，保留原始音轨" % jid)
        archive_poster_gen(cfg, jid)
        return {"ok": True, "size": n}
    except Exception as exc:
        return {"ok": False, "error": exc.__class__.__name__ + ": " + str(exc)}
    finally:
        if conn is not None:
            conn.close()
        if os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        with ARCHIVE_LOCK:
            ARCHIVING.discard(jid)


def archive_start(cfg: dict, jid: str, tela_url: str, meta=None) -> dict:
    if not valid_job_id(jid):
        return {"ok": False, "error": "bad job id"}
    d = archive_dir(cfg)
    mp4, _, _ = _archive_paths(d, jid)
    if meta:
        try:
            archive_save_meta(cfg, jid, meta)
        except OSError:
            pass
    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
        jpg = archive_poster_path(d, jid)
        if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
            archive_poster_gen(cfg, jid)
        auto_bind_archived_shot(cfg, jid)
        return {"ok": True, "already": True}

    def run():
        r = archive_fetch(cfg, jid, tela_url)
        if r.get("ok"):
            if meta:
                try:
                    archive_save_meta(cfg, jid, meta)
                except OSError:
                    pass
            auto_bind_archived_shot(cfg, jid)
            log("  [archive] %s 已归档（%.1f MB）" % (jid, r.get("size", 0) / 1048576))
        else:
            log("  [archive] %s 失败：%s" % (jid, r.get("error")))

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "started": True}


def archive_watcher(cfg: dict, tela_url: str):
    """轮询 tela 任务列表，completed 的成片立刻归档（结果约 1 小时过期、重启即丢）。"""
    time.sleep(5)
    while True:
        try:
            h = tela_health(tela_url, 2.0)
            if h and h.get("ready"):
                parts = urlsplit(tela_url)
                conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=8)
                try:
                    conn.request("GET", "/v1/videos?limit=100", headers=_upstream_headers(cfg))
                    resp = conn.getresponse()
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                        for item in data.get("data") or []:
                            if item.get("status") != "completed":
                                continue
                            jid = item.get("id")
                            if not jid or not valid_job_id(jid):
                                continue
                            d = archive_dir(cfg)
                            mp4, _, _ = _archive_paths(d, jid)
                            jpg = archive_poster_path(d, jid)
                            if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
                                if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                                    archive_poster_gen(cfg, jid)
                                continue
                            archive_start(cfg, jid, tela_url, {"upstream": item})
                finally:
                    conn.close()
        except Exception:
            pass
        time.sleep(6)


# ============================================================
# 任务记录（最近任务 / 全部任务，服务端 JSON 持久化，浏览器清缓存/换浏览器不丢）
# ============================================================
JOB_FIELDS = (
    "id", "createdAt", "prompt", "model", "size", "frames", "seed", "status",
    "progress", "error", "archived", "missing", "poster", "elapsed", "first_frame",
    # owner: 这条视频任务属于哪个镜头（{type:'shot', shot:'SH01'}），刷新后自动回绑用；bound: 是否已自动回绑
    "owner", "bound",
)


JOBS_IO_LOCK = threading.RLock()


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


def jobs_load() -> dict:
    with JOBS_IO_LOCK:
        try:
            with open(JOBS_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("jobs"), list):
                return {"jobs": data["jobs"], "updated_at": data.get("updated_at")}
            if isinstance(data, list):
                return {"jobs": data, "updated_at": None}
        except (OSError, ValueError):
            pass
        return {"jobs": [], "updated_at": None}


def _jobs_clean(raw) -> list:
    if isinstance(raw, dict):
        raw = raw.get("jobs")
    if not isinstance(raw, list):
        raw = []
    jobs = []
    for j in raw[:500]:
        if not isinstance(j, dict):
            continue
        jid = str(j.get("id", ""))
        if not valid_job_id(jid):
            continue
        item = {k: j.get(k) for k in JOB_FIELDS if k in j}
        item["id"] = jid
        poster = item.get("poster")
        # 已归档的封面在服务端 jpg 里；dataURL 只保留给尚未归档的旧任务，控制文件体积
        if not isinstance(poster, str) or item.get("archived") or len(poster) > 200000:
            item.pop("poster", None)
        jobs.append(item)
    return jobs


def jobs_save(data) -> dict:
    with JOBS_IO_LOCK:
        jobs = _jobs_clean(data)
        out = {"jobs": jobs, "updated_at": int(time.time())}
        _write_json_atomic(JOBS_PATH, out)
        return out


def jobs_merge_client(data) -> dict:
    """浏览器只登记服务端还没有的任务；已有任务绝不整条覆盖（保留服务端 owner/bound/progress 等）。
    不删除服务端记录，返回完整保存结果。"""
    incoming = _jobs_clean(data)
    with JOBS_IO_LOCK:
        cur = jobs_load().get("jobs") or []
        have = {str(j.get("id")) for j in cur if isinstance(j, dict)}
        added = 0
        for item in incoming:
            jid = str(item.get("id"))
            if jid in have:
                continue
            cur.append(item)
            have.add(jid)
            added += 1
        out = {"jobs": cur, "updated_at": int(time.time())}
        _write_json_atomic(JOBS_PATH, out)
        out["_added"] = added
        return out


def jobs_patch_locked(jid: str, patch: dict) -> bool:
    """在 JOBS_IO_LOCK 内按 id 局部修改任务；进度做单调钳制（完成才允许 100）。"""
    with JOBS_IO_LOCK:
        cur = jobs_load().get("jobs") or []
        target = None
        for j in cur:
            if isinstance(j, dict) and j.get("id") == jid:
                target = j
                break
        if target is None:
            return False
        patch = dict(patch or {})
        if "progress" in patch:
            try:
                oldp = int(round(float(target.get("progress") or 0)))
            except (TypeError, ValueError):
                oldp = 0
            try:
                newp = int(round(float(patch.get("progress") or 0)))
            except (TypeError, ValueError):
                newp = oldp
            if patch.get("status") == "completed":
                newp = 100
            elif patch.get("status") not in ("failed", "cancelled"):
                newp = max(oldp, newp)
            patch["progress"] = max(0, min(100, newp))
        target.update(patch)
        _write_json_atomic(JOBS_PATH, {"jobs": cur, "updated_at": int(time.time())})
        return True


JOBS_RECONCILE_LOCK = threading.Lock()
JOBS_RECONCILE_STATE = {"at": 0.0}


def reconcile_video_jobs(cfg: dict, tela_url: str, force: bool = False) -> int:
    """把 jobs.json 里残留的 queued/in_progress 与 Tela 实际状态对账。

    Tela 已 404 的任务（服务重启/过期）不再让前端永久转圈：
    - 已归档 -> 标记 completed + archived
    - 未归档 -> 标记 failed 并写明原因
    """
    now = time.time()
    with JOBS_RECONCILE_LOCK:
        if not force and now - float(JOBS_RECONCILE_STATE.get("at") or 0) < 5.0:
            return 0
        with JOBS_IO_LOCK:
            data = jobs_load()
            jobs = data.get("jobs") or []
            active = [j for j in jobs if isinstance(j, dict) and j.get("status") in ("queued", "in_progress")]
            if not active:
                JOBS_RECONCILE_STATE["at"] = now
                return 0
            h = tela_health(tela_url, 1.5)
            if h is None:
                # Tela 还没起来/暂时连不上：不要误杀任务，下次再对账
                JOBS_RECONCILE_STATE["at"] = 0.0
                return 0
            changed = 0
            arch_dir = archive_dir(cfg)
            for j in active:
                jid = str(j.get("id") or "")
                if not valid_job_id(jid):
                    continue
                try:
                    st, raw = _tela_http_json(tela_url, "GET", "/v1/videos/" + jid, None, None, timeout=5)
                except Exception:
                    continue
                if st == 404:
                    mp4, _meta, _part = _archive_paths(arch_dir, jid)
                    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
                        j["status"] = "completed"
                        j["progress"] = 100
                        j["archived"] = True
                        j["error"] = None
                    else:
                        j["status"] = "failed"
                        j["error"] = "Tela 已无此任务（服务重启或结果过期），已自动清理"
                    changed += 1
                    continue
                if st != 200:
                    continue
                try:
                    d = json.loads(raw.decode("utf-8", "replace") or "{}")
                except ValueError:
                    d = {}
                if d.get("elapsed_s") is not None:
                    try:
                        j["elapsed"] = round(float(d.get("elapsed_s")), 3)
                        changed += 1
                    except (TypeError, ValueError):
                        pass
                status = str(d.get("status") or "")
                if status in ("failed", "cancelled"):
                    err_obj = d.get("error")
                    if isinstance(err_obj, dict):
                        emsg = str(err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False))
                    else:
                        emsg = str(err_obj or ("任务已取消" if status == "cancelled" else "视频生成失败"))
                    j["status"] = status
                    j["error"] = emsg
                    changed += 1
                elif status == "completed":
                    j["status"] = "completed"
                    j["progress"] = 100
                    j["error"] = None
                    mp4, _meta, _part = _archive_paths(arch_dir, jid)
                    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
                        j["archived"] = True
                    else:
                        try:
                            archive_start(cfg, jid, tela_url)
                        except Exception:
                            pass
                    changed += 1
                else:
                    try:
                        prog = int(round(float(d.get("progress")))) if d.get("progress") is not None else 0
                    except (TypeError, ValueError):
                        prog = 0
                    prog = max(0, min(100, prog))
                    old_prog = int(j.get("progress") or 0)
                    if prog > old_prog:
                        j["progress"] = prog
                        changed += 1
            if changed:
                _write_json_atomic(JOBS_PATH, {"jobs": jobs, "updated_at": int(time.time())})
            return changed


# ============================================================
# 工作草稿（提示词 + 参考素材，重启服务/刷新页面后可继续）
# ============================================================
def draft_ref_has_file(ref) -> bool:
    """草稿里的参考素材在磁盘上是否真的还有文件（元数据与文件可能不同步）。"""
    if not isinstance(ref, dict):
        return False
    jid = str(ref.get("id") or "")
    if not valid_job_id(jid):
        return False
    return os.path.isfile(os.path.join(DRAFT_FILES_DIR, jid))


def draft_load() -> dict:
    try:
        with open(DRAFT_JSON_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("prompt", "")
            data.setdefault("refs", [])
            data.setdefault("first_frame_iid", "")
            for r in data.get("refs") or []:
                if isinstance(r, dict):
                    r["hasFile"] = draft_ref_has_file(r)
            return data
    except (OSError, ValueError):
        pass
    return {"prompt": "", "refs": [], "first_frame_iid": "", "updated_at": None}


def draft_save(data: dict) -> dict:
    os.makedirs(DRAFT_DIR, exist_ok=True)
    cur = draft_load()
    if isinstance(data.get("prompt"), str):
        incoming = data["prompt"]
        keep_old = False
        try:
            with open(DRAFT_PROMPT_GUARD_PATH, "r", encoding="utf-8") as fh:
                guard = json.load(fh)
            if (isinstance(guard, dict) and time.time() < float(guard.get("until") or 0)
                    and incoming == guard.get("old") and cur.get("prompt") == guard.get("prompt")):
                keep_old = True   # 旧页面关闭时的旧快照回写，忽略
            elif isinstance(guard, dict):
                try:
                    os.remove(DRAFT_PROMPT_GUARD_PATH)
                except OSError:
                    pass
        except (OSError, ValueError, TypeError):
            pass
        if not keep_old:
            cur["prompt"] = incoming
    if isinstance(data.get("refs"), list):
        refs = []
        for r in data["refs"][:12]:
            if not isinstance(r, dict) or not valid_job_id(str(r.get("id", ""))):
                continue
            refs.append({
                "id": str(r["id"]),
                "kind": r.get("kind") if r.get("kind") in ("image", "video", "audio") else "image",
                "name": str(r.get("name") or "")[:200],
                "bytes": int(r.get("bytes") or 0),
                "w": int(r.get("w") or 0),
                "h": int(r.get("h") or 0),
                "role": str(r.get("role") or "")[:200],
                "sizeMode": str(r.get("sizeMode") or "match"),
                "sizeMp": float(r.get("sizeMp") or 0.92),
                "win": str(r.get("win") or "")[:64],
                "promptOnly": bool(r.get("promptOnly")),
                "autoDesc": str(r.get("autoDesc") or "")[:400],
            })
        cur["refs"] = refs
    if "first_frame_iid" in data:
        ff = str(data.get("first_frame_iid") or "").strip()
        cur["first_frame_iid"] = ff if (ff and valid_job_id(ff)) else ""
    cur["updated_at"] = int(time.time())
    tmp = DRAFT_JSON_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, DRAFT_JSON_PATH)
    return cur


def draft_file_paths(jid: str):
    return (
        os.path.join(DRAFT_FILES_DIR, jid),
        os.path.join(DRAFT_FILES_DIR, jid + ".mime"),
        os.path.join(DRAFT_FILES_DIR, jid + ".part"),
    )


# ============================================================
# 图片生成归档（图片生成 UI 的结果：PNG + JSON 落盘到 归档目录\images，重启不丢）
# ============================================================
IMAGE_FIELDS = ("id", "createdAt", "prompt", "size", "w", "h", "seed", "model", "steps", "sampler", "cfg", "shift", "refsCount", "elapsed")


def images_dir(cfg: dict) -> str:
    d = os.path.join(archive_dir(cfg), "images")
    os.makedirs(d, exist_ok=True)
    return d


def image_paths(cfg: dict, iid: str):
    d = images_dir(cfg)
    return (
        os.path.join(d, iid + ".png"),
        os.path.join(d, iid + ".json"),
        os.path.join(d, iid + ".part"),
    )


def images_list(cfg: dict) -> list:
    d = images_dir(cfg)
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        iid = name[:-5]
        if not valid_job_id(iid):
            continue
        png, jp, _ = image_paths(cfg, iid)
        if not os.path.isfile(png):
            continue
        meta = {}
        try:
            with open(jp, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, ValueError):
            pass
        meta["id"] = iid
        try:
            meta["mtime"] = int(os.path.getmtime(png))
            meta["bytes"] = os.path.getsize(png)
        except OSError:
            meta["mtime"] = 0
            meta.setdefault("bytes", 0)
        out.append(meta)
    out.sort(key=lambda x: (-(int(x.get("createdAt") or 0)), -(int(x.get("mtime") or 0))))
    return out


def image_save(cfg: dict, data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("body must be object")
    iid = str(data.get("id") or "").strip()
    if not valid_job_id(iid):
        raise ValueError("bad image id")
    raw = data.get("data") or ""
    if not isinstance(raw, str) or not raw.startswith("data:image/"):
        raise ValueError("missing image data url")
    _, _, b64 = raw.partition(",")
    try:
        blob = base64.b64decode(b64, validate=False)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("bad base64 image: %s" % exc)
    if not blob:
        raise ValueError("empty image")
    png, jp, part = image_paths(cfg, iid)
    with open(part, "wb") as fh:
        fh.write(blob)
    os.replace(part, png)
    meta = {k: data.get(k) for k in IMAGE_FIELDS if k in data}
    meta["id"] = iid
    if not meta.get("createdAt"):
        meta["createdAt"] = int(time.time())
    if not meta.get("w") or not meta.get("h"):
        # PNG IHDR 宽高在固定偏移
        try:
            if blob[:8] == b"\x89PNG\r\n\x1a\n" and blob[12:16] == b"IHDR":
                meta["w"] = int.from_bytes(blob[16:20], "big")
                meta["h"] = int.from_bytes(blob[20:24], "big")
        except Exception:  # noqa: BLE001
            pass
    meta["bytes"] = len(blob)
    meta["mtime"] = int(time.time())
    tmp = jp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    os.replace(tmp, jp)
    return meta


def image_delete(cfg: dict, iid: str) -> bool:
    png, jp, part = image_paths(cfg, iid)
    removed = False
    for p in (png, jp, part):
        try:
            os.remove(p)
            removed = True
        except OSError:
            pass
    return removed


# ============================================================
# 生图适配器：ComfyUI (z-image) / Tela 本机 (Ideogram 4.6)
# + 服务端后台生图任务（刷新页面不中断，完成后自动回绑资产）
# ============================================================
def comfy_cfg(cfg: dict) -> dict:
    cc = dict(COMFY_DEFAULTS)
    cur = cfg.get("comfyui") if isinstance(cfg.get("comfyui"), dict) else {}
    for k, v in cur.items():
        if k in cc and v is not None and v != "":
            cc[k] = v
    addr = str(cc.get("base_url") or "").strip()
    if not addr.startswith("http"):
        addr = "http://" + addr
    cc["base_url"] = addr.rstrip("/")
    return cc


class _ComfyHttp:
    """直连本机 ComfyUI 的极简 HTTP 客户端（不走系统代理）。"""

    def __init__(self, base_url, timeout=30):
        u = urlsplit(base_url)
        self.host = u.hostname or "127.0.0.1"
        self.port = u.port or 80
        self.timeout = timeout

    def request(self, method, path, body=None, timeout=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
        try:
            headers, data = {}, None
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, raw
        finally:
            try:
                conn.close()
            except Exception:
                pass


def _comfy_error_text(raw) -> str:
    try:
        d = json.loads((raw or b"").decode("utf-8", "replace"))
    except Exception:
        return ""
    if not isinstance(d, dict):
        return ""
    msg = ""
    err = d.get("error")
    if isinstance(err, dict):
        msg = "；".join(x for x in [str(err.get("message") or ""), str(err.get("details") or "")] if x)
    elif err:
        msg = str(err)
    ne = d.get("node_errors") or {}
    if isinstance(ne, dict):
        for nid, info in list(ne.items())[:2]:
            if not isinstance(info, dict):
                continue
            for e in (info.get("errors") or [])[:2]:
                if isinstance(e, dict):
                    t = str(e.get("message") or "") + (("：" + str(e.get("details"))) if e.get("details") else "")
                    if t.strip():
                        msg = (msg + "；" if msg else "") + "节点%s %s" % (nid, t.strip())
    return msg or (raw or b"").decode("utf-8", "replace")[:300]


def _comfy_history_error(entry: dict) -> str:
    st = entry.get("status") or {}
    for m in reversed(st.get("messages") or []):
        if isinstance(m, (list, tuple)) and len(m) == 2 and m[0] == "execution_error":
            info = m[1] if isinstance(m[1], dict) else {}
            node = info.get("node_type") or info.get("node_id") or ""
            msg = info.get("exception_message") or str(info)
            return ("%s: %s" % (node, str(msg).strip())) if node else str(msg).strip()
    return str(st.get("status_str") or "未知错误")


def comfy_ping(cfg: dict) -> dict:
    cc = comfy_cfg(cfg)
    cli = _ComfyHttp(cc["base_url"], timeout=4)
    try:
        status, raw = cli.request("GET", "/system_stats")
    except Exception as exc:
        return {"ok": False, "url": cc["base_url"],
                "error": "连不上 ComfyUI（%s）：%s" % (cc["base_url"], exc)}
    if status != 200:
        return {"ok": False, "url": cc["base_url"], "error": "ComfyUI HTTP %d" % status}
    info = {}
    try:
        d = json.loads(raw.decode("utf-8", "replace")) or {}
        si = d.get("system") or {}
        devs = d.get("devices") or []
        dev = devs[0] if devs and isinstance(devs[0], dict) else {}
        info = {"version": si.get("comfyui_version") or "", "python": si.get("python_version") or "",
                "device": dev.get("name") or "", "vram_total": dev.get("vram_total") or 0,
                "vram_free": dev.get("vram_free") or 0}
    except Exception:
        pass
    return {"ok": True, "url": cc["base_url"], **info}


def _pick_seed(seed):
    if seed not in (None, ""):
        try:
            return abs(int(float(seed))) % (2 ** 48)
        except (TypeError, ValueError):
            pass
    return (int(time.time() * 1000) ^ int.from_bytes(os.urandom(4), "big")) % (2 ** 48)


def size_to_wh(size, default=(1024, 1024)):
    m = _re.match(r"^\s*(\d{2,5})\s*[x×*]\s*(\d{2,5})\s*$", str(size or ""))
    if not m:
        return default
    w = max(256, min(2048, int(m.group(1))))
    h = max(256, min(2048, int(m.group(2))))
    w = max(16, int(round(w / 16.0)) * 16)
    h = max(16, int(round(h / 16.0)) * 16)
    return w, h


def comfy_zimage_graph(cc: dict, prompt: str, width: int, height: int, seed: int, steps=None, cfg_scale=None) -> dict:
    """z-image-turbo 文生图 API 版工作流（对应 ComfyUI 工作流 image_z_image_turbo_int8.json）。"""
    try:
        steps_i = int(steps or cc.get("steps") or 8)
    except (TypeError, ValueError):
        steps_i = 8
    steps_i = max(1, min(60, steps_i))
    try:
        cfgv = float(cfg_scale if cfg_scale not in (None, "") else (cc.get("cfg") if cc.get("cfg") not in (None, "") else 1.0))
    except (TypeError, ValueError):
        cfgv = 1.0
    try:
        shift = float(cc.get("shift") or 3.0)
    except (TypeError, ValueError):
        shift = 3.0
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": cc["model"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": cc["text_encoder"], "type": "lumina2", "weight_dtype": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": cc["vae"]}},
        "4": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": shift}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "EmptySD3LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0], "latent_image": ["7", 0],
            "seed": int(seed), "control_after_generate": "fixed", "steps": steps_i, "cfg": cfgv,
            "sampler_name": cc.get("sampler") or "res_multistep", "scheduler": cc.get("scheduler") or "simple",
            "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "tela_studio"}},
    }


def comfy_generate(cfg: dict, prompt: str, size: str = "1024x1024", seed=None, steps=None,
                   progress_cb=None, timeout=None) -> dict:
    """调 ComfyUI 的 z-image 工作流出图（文生图）。返回 {blob, w, h, size, seed, model, steps, elapsed}。"""
    cc = comfy_cfg(cfg)
    try:
        tmo = float(timeout or cc.get("timeout") or 300)
    except (TypeError, ValueError):
        tmo = 300.0
    w, h = size_to_wh(size)
    sd = _pick_seed(seed)
    graph = comfy_zimage_graph(cc, prompt, w, h, sd, steps=steps)
    cli = _ComfyHttp(cc["base_url"], timeout=20)
    t0 = time.time()
    try:
        status, raw = cli.request("POST", "/prompt", {"prompt": graph, "client_id": "tela-studio"})
    except Exception as exc:
        raise RuntimeError("连不上 ComfyUI（%s）。请先启动 ComfyUI（端口 8001），或到设置里把生图引擎切回 Tela(Ideogram)：%s"
                           % (cc["base_url"], exc))
    if status != 200:
        msg = _comfy_error_text(raw) or ("HTTP %d" % status)
        raise RuntimeError("ComfyUI 拒绝了任务：%s" % msg)
    try:
        res = json.loads(raw.decode("utf-8", "replace")) or {}
    except Exception:
        raise RuntimeError("ComfyUI 返回无法解析")
    pid = str(res.get("prompt_id") or "")
    if not pid:
        raise RuntimeError("ComfyUI 没有返回 prompt_id：%s" % (_comfy_error_text(raw) or raw[:200]))
    if progress_cb:
        progress_cb(6, "ComfyUI 已接收，排队/加载模型中…")
    deadline = time.time() + tmo
    est = max(10.0, float(steps or cc.get("steps") or 8) * 2.5 + 8)
    last_p = -1
    while time.time() < deadline:
        time.sleep(1.0)
        try:
            st, rb = cli.request("GET", "/history/" + pid, timeout=15)
        except Exception:
            continue
        if st != 200:
            continue
        try:
            hist = json.loads(rb.decode("utf-8", "replace")) or {}
        except Exception:
            continue
        entry = hist.get(pid)
        if entry:
            status_str = str((entry.get("status") or {}).get("status_str") or "")
            if status_str == "error":
                raise RuntimeError("ComfyUI 执行失败：%s" % _comfy_history_error(entry))
            outputs = entry.get("outputs") or {}
            for node in outputs.values():
                if not isinstance(node, dict):
                    continue
                for im in (node.get("images") or []):
                    if not isinstance(im, dict) or not im.get("filename"):
                        continue
                    path = "/view?" + urlencode({"filename": im.get("filename"),
                                                 "subfolder": im.get("subfolder") or "",
                                                 "type": im.get("type") or "output"})
                    try:
                        st2, blob = cli.request("GET", path, timeout=60)
                    except Exception as exc:
                        raise RuntimeError("取回 ComfyUI 图片失败：%s" % exc)
                    if st2 != 200 or not blob:
                        raise RuntimeError("取回 ComfyUI 图片失败 HTTP %d" % st2)
                    return {"blob": blob, "w": w, "h": h, "size": "%dx%d" % (w, h), "seed": sd,
                            "model": cc["model"], "steps": int(steps or cc.get("steps") or 8),
                            "sampler": cc.get("sampler") or "", "cfg": cc.get("cfg") or "",
                            "shift": cc.get("shift") or "", "elapsed": round(time.time() - t0, 1)}
            # 完成但没有图片输出
            raise RuntimeError("ComfyUI 跑完了但没有返回图片")
        if progress_cb:
            p = min(92, int(6 + (time.time() - t0) / est * 86))
            if p != last_p:
                last_p = p
                progress_cb(p, "ComfyUI · z-image 生成中…")
    try:
        cli.request("POST", "/interrupt", {})
    except Exception:
        pass
    raise RuntimeError("ComfyUI 生成超时（%d 秒）" % int(tmo))


def _tela_http_json(url: str, method: str, path: str, body=None, headers=None, timeout=600):
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    try:
        hd = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hd["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=hd)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, raw
    finally:
        try:
            conn.close()
        except Exception:
            pass


def tela_image_generate(cfg: dict, tela_url: str, prompt: str, size: str = "1024x1024", seed=None,
                        steps=None, refs_data=None, progress_cb=None) -> dict:
    """走 tela serve 的 Ideogram 4.6 出图（保留原通道，支持参考图/LoRA 启动参数）。"""
    t0 = time.time()
    model = ((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or IMAGE_MODEL_FILE
    refs = [str(x) for x in (refs_data or [])[:4] if isinstance(x, str) and x.startswith("data:image/")]
    sd = _pick_seed(seed) if seed not in (None, "") else None
    payload = {"prompt": prompt, "refs": refs, "model": model, "size": size or "1024x1024",
               "steps": int(steps or 12), "sampler": "euler", "response_format": "url", "output_format": "png"}
    if sd is not None:
        payload["seed"] = sd
    options = []
    if len(refs) >= 2:
        options.append("snapback=off")
    if options:
        payload["options"] = options
    if progress_cb:
        progress_cb(8, "Tela · Ideogram 出图中…")
    try:
        status, raw = _tela_http_json(tela_url, "POST", "/v1/images/generations", payload,
                                      _upstream_headers(cfg), timeout=900)
    except Exception as exc:
        raise RuntimeError("连不上 tela serve（%s）：%s" % (tela_url, exc))
    if status != 200:
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
            msg = (d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else d.get("error")
        except Exception:
            msg = ""
        msg_txt = msg or raw[:200].decode("utf-8", "replace")
        hint = ""
        if "no such file or directory" in str(msg_txt).lower():
            hint = "（LoRA 等模型文件未找到；请用「启动 Tela Studio.cmd」重启服务，会自动把 --lora 文件名解析成模型库绝对路径）"
        raise RuntimeError("Tela 生图失败 HTTP %d：%s%s" % (status, msg_txt, hint))
    try:
        res = json.loads(raw.decode("utf-8", "replace")) or {}
    except Exception:
        raise RuntimeError("tela 返回无法解析")
    item = (res.get("data") or [{}])[0] if isinstance(res.get("data"), list) and res.get("data") else {}
    blob = b""
    if item.get("b64_json"):
        try:
            blob = base64.b64decode(item["b64_json"])
        except Exception:
            blob = b""
    elif item.get("url"):
        u = str(item["url"])
        up = urlsplit(u)
        path = up.path + (("?" + up.query) if up.query else "")
        if up.scheme in ("http", "https") and up.hostname not in ("127.0.0.1", "localhost"):
            parts = urlsplit(tela_url)
            conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=120)
            try:
                conn.request("GET", u, headers=_upstream_headers(cfg))
                r2 = conn.getresponse()
                blob = r2.read() if r2.status == 200 else b""
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        else:
            st2, b2 = _tela_http_json(tela_url, "GET", path, None, _upstream_headers(cfg), timeout=120)
            blob = b2 if st2 == 200 else b""
    if not blob:
        raise RuntimeError("tela 返回里没有图片数据")
    wh = str(res.get("size") or size or "1024x1024").split("x")
    return {"blob": blob, "w": int(wh[0] or 0) if wh and str(wh[0]).isdigit() else 0,
            "h": int(wh[1] or 0) if len(wh) > 1 and str(wh[1]).isdigit() else 0,
            "size": res.get("size") or size or "1024x1024", "seed": sd if sd is not None else "",
            "model": res.get("model") or model, "steps": payload["steps"], "sampler": "euler",
            "elapsed": round(time.time() - t0, 1)}


# ---------- 生图后台任务（持久化，页面刷新/断开都不中断） ----------
GEN_JOBS_LOCK = threading.Lock()
GEN_JOBS_CACHE = {"loaded": False, "jobs": []}
GEN_JOB_REFS = {}  # jid -> [dataUrl]（参考图 base64 太大，只放内存，不写进 gen_jobs.json）
GEN_JOB_FIELDS_PUBLIC = ("id", "kind", "status", "progress", "stage", "createdAt", "updatedAt",
                         "owner", "prompt", "size", "model", "provider", "elapsed", "error", "result",
                         "requested_refs", "refs_used", "bound")


def _gen_jobs_load() -> list:
    if GEN_JOBS_CACHE["loaded"]:
        return GEN_JOBS_CACHE["jobs"]
    jobs = []
    try:
        with open(GEN_JOBS_PATH, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and isinstance(d.get("jobs"), list):
            jobs = [j for j in d["jobs"] if isinstance(j, dict) and j.get("id")]
    except (OSError, ValueError):
        jobs = []
    # 上次进程退出时还在 running 的任务：已中断，标失败（线程已不在）
    changed = False
    for j in jobs:
        if j.get("status") == "running":
            j["status"] = "failed"
            j["error"] = "服务重启，任务被中断（请重新点击生成）"
            j["updatedAt"] = int(time.time())
            changed = True
    GEN_JOBS_CACHE["jobs"] = jobs
    GEN_JOBS_CACHE["loaded"] = True
    if changed:
        _gen_jobs_write()
    return jobs


def _gen_jobs_write() -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = GEN_JOBS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"jobs": GEN_JOBS_CACHE["jobs"][:60]}, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, GEN_JOBS_PATH)
    except OSError:
        pass


def _gen_job_find(jid: str):
    for j in GEN_JOBS_CACHE["jobs"]:
        if j.get("id") == jid:
            return j
    return None


def _gen_job_public(j: dict) -> dict:
    return {k: j.get(k) for k in GEN_JOB_FIELDS_PUBLIC}


def gen_jobs_public(active_only: bool = False) -> list:
    with GEN_JOBS_LOCK:
        jobs = _gen_jobs_load()
        out = [_gen_job_public(j) for j in jobs if (not active_only or j.get("status") == "running")]
    return out[:40]


def _gen_job_update(jid: str, **patch) -> None:
    with GEN_JOBS_LOCK:
        j = _gen_job_find(jid)
        if not j:
            return
        j.update(patch)
        j["updatedAt"] = int(time.time())
        _gen_jobs_write()


_IMAGE_POLICY_ERR_RE = re.compile(
    r"content[_ -]?policy|safety|sensitive|moderation|nsfw|violat|blocked|not allowed|refus|reject|"
    r"unacceptable|prohibited|审核|敏感|违规|拒绝|违法|禁止", re.I)


def _is_image_policy_error(msg) -> bool:
    return bool(_IMAGE_POLICY_ERR_RE.search(str(msg or "")))


def _image_safe_retry_prompt(prompt: str, owner: dict, cfg: dict) -> str:
    """生图被内容审核拒绝时，尝试用合规替代描述重试一次。"""
    owner = owner if isinstance(owner, dict) else {}
    code = str(owner.get("code") or "").strip().upper()
    pid = owner.get("project") or active_project_id()
    if owner.get("type") == "asset" and code:
        try:
            proj = normalize_story_project(load_story_project(pid))
            asset = find_asset_in(proj.get("assets") or {}, code) or {}
            name = str(asset.get("name") or "")
            kind = sensitive_asset_proxy_kind(name, prompt)
            if kind:
                return compose_asset_prompt("", proj, code)
        except Exception:
            pass
    # 通用兜底：剔除含血腥/尸体/伤口字眼的分句，再补干净画面说明
    keep = []
    for c in re.split(r"[，,；;。\n]+", str(prompt or "")):
        c = c.strip()
        if not c or _GORE_TEXT_RE.search(c):
            continue
        keep.append(c)
    out = "，".join(keep).strip("，")
    if out and not re.search(r"画面干净|画面整洁", out):
        out += "，画面整洁干净，无文字无水印"
    return out if out and out != str(prompt or "").strip() else ""


def _gen_image_worker(jid: str, cfg: dict, tela_url: str) -> None:
    with GEN_JOBS_LOCK:
        j = _gen_job_find(jid)
        job = dict(j) if j else None
    if not job:
        return
    t0 = time.time()
    last = {"p": 0}

    def cb(p, stage):
        p = max(0, min(99, int(p)))
        if p <= last["p"] and stage == last.get("stage"):
            return
        last["p"] = p
        last["stage"] = stage
        _gen_job_update(jid, progress=p, stage=stage, elapsed=round(time.time() - t0, 1))

    try:
        provider = job.get("provider") or "comfyui"
        prompt = job.get("prompt") or ""
        size = job.get("size") or "1024x1024"
        seed = job.get("seed")
        steps = job.get("steps")
        if provider == "comfyui":
            res = comfy_generate(cfg, prompt, size=size, seed=seed, steps=steps, progress_cb=cb)
            refs_used = 0
        else:
            refs_data = GEN_JOB_REFS.pop(jid, []) or []
            try:
                res = tela_image_generate(cfg, tela_url, prompt, size=size, seed=seed, steps=steps,
                                          refs_data=refs_data, progress_cb=cb)
            except Exception as exc:
                retry_prompt = ""
                if _is_image_policy_error(str(exc)):
                    retry_prompt = _image_safe_retry_prompt(prompt, job.get("owner") or {}, cfg)
                if not retry_prompt or retry_prompt == prompt:
                    raise
                prompt = retry_prompt
                _gen_job_update(jid, prompt=prompt, stage="触发内容审核，改用合规描述重试…")
                cb(15, "触发内容审核，改用合规描述重试…")
                res = tela_image_generate(cfg, tela_url, prompt, size=size, seed=seed, steps=steps,
                                          refs_data=refs_data, progress_cb=cb)
            refs_used = len(refs_data)
        cb(96, "保存图片并回填…")
        iid = "img_" + base64.b32encode(os.urandom(6)).decode("ascii").lower().replace("=", "")[:8] + "_" + \
              format(int(time.time() * 1000) % 0xFFFFFF, "x")
        data_url = "data:image/png;base64," + base64.b64encode(res["blob"]).decode("ascii")
        meta = {
            "id": iid, "createdAt": int(time.time()), "prompt": prompt, "size": res.get("size") or size,
            "w": res.get("w") or 0, "h": res.get("h") or 0, "seed": res.get("seed") if res.get("seed") is not None else "",
            "model": res.get("model") or "", "steps": res.get("steps") or "", "sampler": res.get("sampler") or "",
            "cfg": res.get("cfg", ""), "shift": res.get("shift", ""),
            "refsCount": refs_used, "elapsed": res.get("elapsed") or round(time.time() - t0, 1),
            "provider": provider, "data": data_url,
        }
        saved = image_save(cfg, meta)
        result = {k: saved.get(k) for k in ("id", "w", "h", "size", "seed", "model", "elapsed", "createdAt")}
        result["iid"] = saved.get("id")
        bound = None
        owner = job.get("owner") if isinstance(job.get("owner"), dict) else {}
        if owner.get("type") == "asset" and owner.get("code"):
            ok, payload = bind_asset_image(cfg, str(owner.get("code")), saved["id"], True, owner.get("project"))
            bound = {"ok": bool(ok), "asset": (payload or {}).get("asset") if ok else None,
                     "status_changed": bool((payload or {}).get("status_changed")),
                     "error": "" if ok else (payload or {}).get("error") or ""}
            if not ok:
                result["bind_error"] = bound["error"]
        _gen_job_update(jid, status="done", progress=100, stage="完成", result=result, bound=bound,
                        refs_used=refs_used, elapsed=round(time.time() - t0, 1))
    except Exception as exc:
        GEN_JOB_REFS.pop(jid, None)
        _gen_job_update(jid, status="failed", stage="失败", error=str(exc), elapsed=round(time.time() - t0, 1))


def gen_image_submit(cfg: dict, tela_url: str, body: dict) -> tuple:
    """校验并提交一个后台生图任务；返回 (http_status, payload)。"""
    body = body if isinstance(body, dict) else {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return 400, {"ok": False, "error": "生图提示词为空"}
    provider = str(cfg.get("image_provider") or "comfyui").strip().lower()
    if provider not in ("comfyui", "tela"):
        provider = "comfyui"
    owner = body.get("owner") if isinstance(body.get("owner"), dict) else {"type": "gen"}
    o = {"type": str(owner.get("type") or "gen")}
    if o["type"] == "asset" and owner.get("code"):
        o["code"] = str(owner.get("code")).strip().upper()
    if owner.get("project"):
        o["project"] = str(owner.get("project"))
    owner = o
    # 资产生图：按资产类型套风格锚句（场景/道具去掉人物相关词），清理冲突画幅并统一追加正确画幅
    if owner["type"] == "asset" and owner.get("code"):
        try:
            prompt = compose_asset_prompt(prompt, load_story_project(owner.get("project") or active_project_id()), owner["code"])
        except Exception:
            pass
    # 参考图：ref_iids 从图片库读文件转 dataURL；refs_data 直接是前端给的 dataURL（工作台参考素材用）
    refs_data = []
    for iid in [str(x) for x in (body.get("ref_iids") or []) if x][:4]:
        png, _jp, _part = image_paths(cfg, iid)
        try:
            with open(png, "rb") as fh:
                refs_data.append("data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii"))
        except OSError:
            continue
    for x in (body.get("refs_data") or [])[:4]:
        if isinstance(x, str) and x.startswith("data:image/") and len(x) <= 12 * 1024 * 1024:
            refs_data.append(x)
    refs_data = refs_data[:4]
    size = str(body.get("size") or "1024x1024").strip()
    steps = body.get("steps")
    seed = body.get("seed")
    with GEN_JOBS_LOCK:
        jobs = _gen_jobs_load()
        # 已有同一归属资产在跑的生图：直接返回那一条，避免重复提交
        for j in jobs:
            if j.get("status") == "running" and owner["type"] == "asset" and \
                    (j.get("owner") or {}).get("type") == "asset" and (j.get("owner") or {}).get("code") == owner.get("code"):
                return 200, {"ok": True, "job": _gen_job_public(j), "reused": True,
                             "provider": j.get("provider")}
        # 同时只允许一个生图任务（GPU 一次一个）；若已有别的在跑则排队拒绝
        running = [j for j in jobs if j.get("status") == "running"]
        if running:
            return 409, {"ok": False, "error": "已有图片正在生成（%s），等它跑完再点" %
                         ((running[0].get("owner") or {}).get("code") or "工作台"),
                         "job": _gen_job_public(running[0])}
        jid = "gi_" + base64.b32encode(os.urandom(6)).decode("ascii").lower().replace("=", "")[:8]
        job = {
            "id": jid, "kind": "image", "status": "running", "progress": 2, "stage": "已提交",
            "createdAt": int(time.time()), "updatedAt": int(time.time()),
            "owner": owner, "prompt": prompt, "size": size, "seed": seed,
            "steps": steps if steps not in ("", None) else None,
            "provider": provider,
            "requested_refs": len(refs_data),
            "model": (comfy_cfg(cfg)["model"] if provider == "comfyui"
                      else (((cfg.get("models") or {}).get("image") or {}).get("checkpoint") or IMAGE_MODEL_FILE)),
            "error": "", "result": None,
        }
        jobs.insert(0, job)
        GEN_JOBS_CACHE["jobs"] = jobs[:60]
        _gen_jobs_write()
    if refs_data and provider == "tela":
        GEN_JOB_REFS[jid] = refs_data
    cfg_snap = json.loads(json.dumps(cfg))
    threading.Thread(target=_gen_image_worker, args=(jid, cfg_snap, tela_url), daemon=True).start()
    return 200, {"ok": True, "job": _gen_job_public(job), "provider": provider}


# ============================================================
# tela serve 进程管理
# ============================================================
STATE = {
    "proc": None,
    "pid": None,
    "started_at": None,
    "phase": "idle",      # idle | starting | ready | failed | stopped
    "error": "",
    "external": False,
    "checkpoint": "",     # 本控制台拉起的 tela serve 用的 checkpoint
    "mode": "",           # video | image
}
LOCK = threading.Lock()


def tela_health(url: str, timeout: float = 1.5):
    """直接问 tela 的 /health（不走代理）。"""
    try:
        parts = urlsplit(url)
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status == 200:
            return json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return None
    return None


def read_log_tail(lines: int = 60) -> str:
    try:
        with open(LOG_PATH, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            chunk = min(size, 64 * 1024)
            fh.seek(size - chunk)
            data = fh.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-lines:])
    except OSError:
        return ""


def _wait_ready(url: str, proc, timeout: float = 600.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if STATE.get("proc") is not proc:
            return  # 已被 stop/restart 换掉，别再改状态
        if proc is not None and proc.poll() is not None:
            with LOCK:
                STATE["phase"] = "failed"
                STATE["error"] = "tela serve 已退出（code %s），看日志" % proc.returncode
            return
        h = tela_health(url, 2.0)
        if h:
            with LOCK:
                STATE["phase"] = "ready" if h.get("ready") else "starting"
            if h.get("ready"):
                return
        else:
            with LOCK:
                if STATE["phase"] == "ready":
                    STATE["phase"] = "starting"
        time.sleep(1.0)
    with LOCK:
        if STATE["phase"] != "ready":
            STATE["phase"] = "failed"
            STATE["error"] = "等待模型加载超时（%.0fs）" % timeout


def _run_native(args, timeout: int = 15) -> str:
    """运行原生 Windows 工具（netstat/tasklist/taskkill 等），返回容错解码后的 stdout。
    控制台 Python 可能处于 UTF-8 模式，而原生工具在中文系统输出 GBK，
    text=True 会触发 UnicodeDecodeError 令读取线程崩溃（表现为拿不到 PID），这里统一用字节模式解码。"""
    try:
        raw = subprocess.run(args, capture_output=True, timeout=timeout).stdout or b""
    except Exception:
        return ""
    if os.name == "nt":
        try:
            return raw.decode("mbcs", errors="replace")
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace")


def _port_listeners(port: int):
    """所有监听 port 的进程 PID（Windows: netstat -ano）"""
    pids = set()
    if os.name != "nt":
        return pids
    out = _run_native(["netstat", "-ano", "-p", "TCP"])
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" \
                and parts[1].rsplit(":", 1)[-1] == str(port) and parts[4].isdigit():
            pids.add(int(parts[4]))
    return pids


def _listen_port(cfg: dict) -> int:
    listen = cfg.get("listen") or "127.0.0.1:8765"
    try:
        return int(str(listen).rsplit(":", 1)[-1])
    except ValueError:
        return 8765


def served_info(cfg: dict, url: str):
    """当前 tela serve 实际加载的是哪个模型（无法确定时按配置推断）"""
    h = tela_health(url)
    if not h:
        return None
    with LOCK:
        proc = STATE.get("proc")
        alive = bool(proc is not None and proc.poll() is None)
        pid = STATE.get("pid")
        ckpt = STATE.get("checkpoint") or ""
        mode = STATE.get("mode") or ""
    if alive and ckpt:
        return {"checkpoint": ckpt, "mode": mode or mode_for_checkpoint(ckpt), "pid": pid,
                "managed": True, "inferred": False}
    st = _read_serve_state()
    if st.get("checkpoint"):
        pids = _port_listeners(_listen_port(cfg))
        if not pids or st.get("pid") in pids:
            return {"checkpoint": st.get("checkpoint"),
                    "mode": st.get("mode") or mode_for_checkpoint(st.get("checkpoint")),
                    "pid": st.get("pid"), "managed": alive, "inferred": False}
    # 外部进程（例如手动 tela serve 拉起）：按当前 active_mode 的配置推断
    mode = cfg.get("active_mode") if cfg.get("active_mode") in ("video", "image") else "video"
    ckpt = ((cfg.get("models") or {}).get(mode) or {}).get("checkpoint") or cfg.get("checkpoint") or ""
    return {"checkpoint": ckpt, "mode": mode, "pid": None, "managed": alive, "inferred": True}


def _kill_external_serve(cfg: dict, url: str, wait: float = 10.0):
    """前端绝对控制：强制结束占用服务端口的 tela 进程（无论由谁拉起），返回被结束的 PID 列表"""
    listen = cfg.get("listen") or "127.0.0.1:8765"
    try:
        port = int(str(listen).rsplit(":", 1)[-1])
    except ValueError:
        port = 8765
    killed = []
    for pid in sorted(_port_listeners(port)):
        out = _run_native(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"])
        if "tela" not in out.lower():
            continue  # 端口被其他程序占用，不碰
        _run_native(["taskkill", "/PID", str(pid), "/F", "/T"])
        killed.append(pid)
    if killed:
        deadline = time.time() + wait
        while time.time() < deadline and tela_health(url, 1.5):
            time.sleep(0.4)
    return killed


# ---------- tela serve 启动参数修正：把 --lora 的相对文件名补全为绝对路径 ----------
# tela 0.5.21 的图片模型（Ideogram 4.6）懒加载读 --lora 时不会自动去模型库 loras/ 目录找文件，
# 裸文件名会报 "xxx.safetensors: no such file or directory"；启动前解析成绝对路径即可。
def _split_lora_spec(spec: str):
    """把 'file[:scale[:mode]]' 拆成 (file, suffix)，兼容 Windows 盘符里的冒号。"""
    s = str(spec or "").strip().strip('"').strip("'")
    if not s or s.lower() == "none":
        return s, ""
    file_part, suffix = s, ""
    m = re.match(r"^(.*):(fold|branch|ref)$", file_part, re.I)
    if m:
        file_part = m.group(1)
        suffix = ":" + m.group(2) + suffix
    m = re.match(r"^(.*):([0-9]*\.?[0-9]+)$", file_part)
    if m:
        file_part = m.group(1)
        suffix = ":" + m.group(2) + suffix
    return file_part.strip(), suffix


def resolve_lora_spec(spec: str, cfg: dict = None, models_dir: str = "") -> str:
    """把 --lora 的 file[:scale[:mode]] 解析为绝对路径（保留 scale/mode 后缀）。"""
    file_part, suffix = _split_lora_spec(spec)
    if not file_part or file_part.lower() == "none":
        return file_part or str(spec or "").strip()
    if os.path.isabs(file_part):
        return os.path.abspath(file_part) + suffix
    roots = []
    if models_dir:
        roots.append(os.path.abspath(os.path.expanduser(models_dir)))
    try:
        for r in model_roots(cfg or {}):
            if r not in roots:
                roots.append(r)
    except Exception:
        pass
    cands = []
    for root in roots:
        cands.append(os.path.join(root, "loras", file_part))
        cands.append(os.path.join(root, file_part))
    cands.append(os.path.abspath(file_part))
    for c in cands:
        if os.path.isfile(c):
            return os.path.abspath(c) + suffix
    return file_part + suffix


def prepare_tela_extra_args(extras: str, cfg: dict = None) -> list:
    """拆分 extra_args，并把其中 --lora 的文件名解析为绝对路径。"""
    if not extras or not str(extras).strip():
        return []
    try:
        tokens = shlex.split(extras, posix=False)
    except ValueError:
        tokens = extras.split()
    models_dir = ""
    for i, tok in enumerate(tokens):
        t = tok.strip().strip('"').strip("'")
        if t == "--models" and i + 1 < len(tokens):
            models_dir = tokens[i + 1].strip().strip('"').strip("'")
        elif t.startswith("--models="):
            models_dir = t.split("=", 1)[1].strip().strip('"').strip("'")
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        bare = tok.strip('"').strip("'")
        if bare == "--lora" and i + 1 < len(tokens):
            out.append(tok)
            out.append(resolve_lora_spec(tokens[i + 1], cfg, models_dir))
            i += 2
            continue
        if bare.startswith("--lora="):
            out.append("--lora=" + resolve_lora_spec(bare.split("=", 1)[1], cfg, models_dir))
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def start_serve(cfg: dict, url: str, takeover: bool = True):
    with LOCK:
        proc = STATE["proc"]
        if proc is not None and proc.poll() is None:
            return {"ok": True, "pid": proc.pid, "reused": True, "note": "服务已在运行（本启动器管理）"}

    if tela_health(url):
        if not takeover:
            h = tela_health(url)
            with LOCK:
                STATE.update(phase="ready" if (h or {}).get("ready") else "starting", external=True)
            return {"ok": False, "error": "端口上已有 tela serve 在跑（外部进程）", "external": True}
        # 前端绝对控制：结束占用端口的外部 tela 进程，再由本启动器重新拉起
        _kill_external_serve(cfg, url)
        if tela_health(url, 2.0):
            return {"ok": False, "error": "已强制结束 tela 进程，但端口仍被占用（可能是其他程序监听该端口）"}

    with LOCK:
        exe = cfg.get("tela_exe") or "tela"
        exe_resolved = exe if os.path.isabs(os.path.expanduser(exe)) else (shutil.which(exe) or exe)
        if not os.path.isfile(os.path.expanduser(exe_resolved)):
            err = "未检测到 Tela 引擎（%s）。请到「设置 → Tela 升级」点击「安装 Tela 引擎」，安装完成后会自动下载并启动。" % exe
            STATE.update(phase="failed", error=err)
            return {"ok": False, "error": err, "code": "missing_engine"}
        listen = cfg.get("listen") or "127.0.0.1:8765"
        mode, ckpt, extras = active_serve_params(cfg)
        if mode == "video":
            vst = video_stack_status(cfg)
            if not vst.get("ready"):
                err = video_missing_error(vst)
                STATE.update(phase="failed", error=err)
                return {"ok": False, "error": err, "missing_model": vst, "code": "missing_model"}
            ckpt = ckpt or vst.get("checkpoint") or ""
        args = [exe, "serve", "--listen", listen]
        if ckpt:
            args += ["--checkpoint", ckpt]
        if cfg.get("api_key"):
            args += ["--api-key", cfg["api_key"]]
        if extras:
            args += prepare_tela_extra_args(extras, cfg)

        env = os.environ.copy()
        if cfg.get("output_dir"):
            env["TELA_OUTPUT_DIR"] = cfg["output_dir"]

        os.makedirs(CONFIG_DIR, exist_ok=True)
        logf = open(LOG_PATH, "ab", buffering=0)
        logf.write(("\n\n===== %s  %s =====\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(args))).encode("utf-8"))

        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                args,
                cwd=os.path.dirname(exe) or None,
                stdout=logf,
                stderr=logf,
                stdin=subprocess.DEVNULL,
                env=env,
                **kwargs,
            )
        except FileNotFoundError:
            return {"ok": False, "error": "找不到 tela 可执行文件：%s" % exe}
        except OSError as exc:
            return {"ok": False, "error": "启动失败：%s" % exc}

        STATE.update(proc=proc, pid=proc.pid, started_at=time.time(), phase="starting", error="", external=False,
                     checkpoint=ckpt, mode=mode)
        _write_serve_state({"pid": proc.pid, "mode": mode, "checkpoint": ckpt, "extra_args": extras,
                            "started_at": STATE["started_at"], "args": args})
        threading.Thread(target=_wait_ready, args=(url, proc), daemon=True).start()
        return {"ok": True, "pid": proc.pid, "mode": mode, "checkpoint": ckpt}


def stop_serve(cfg: dict = None, url: str = None):
    """前端绝对控制：停掉托管进程 + 强制结束端口上所有 tela 服务进程（无论由谁拉起）"""
    cfg = cfg or {}
    url = url or "http://127.0.0.1:8765"
    notes = []
    with LOCK:
        proc = STATE["proc"]
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                notes.append("已停止托管进程 (pid %s)" % proc.pid)
            except OSError as exc:
                notes.append("停止托管进程失败：%s" % exc)
        STATE.update(proc=None, pid=None, phase="stopped", started_at=None, error="", external=False,
                     checkpoint="", mode="")
        _clear_serve_state()
    killed = _kill_external_serve(cfg, url)
    if killed:
        notes.append("已强制结束端口上的 tela 进程：%s" % ", ".join(map(str, killed)))
    deadline = time.time() + 8.0
    while time.time() < deadline and tela_health(url, 1.5):
        time.sleep(0.4)
    if tela_health(url, 1.5):
        return {"ok": False, "error": "；".join(notes) or "端口仍有服务响应（可能被其他程序占用）"}
    notes.append("服务已停止")
    return {"ok": True, "note": "；".join(notes), "killed": killed}


# ============================================================
# Tela 一键升级（GitHub Release 检查 → 展示 Release Notes → 下载/校验/替换/回滚/重启）
# ============================================================
UPDATE_ACTIVE_PHASES = ("queued", "downloading", "verifying", "extracting", "backing_up", "replacing", "restarting")
UPDATE_JOB_INIT = {
    "phase": "idle", "kind": "", "message": "", "progress": 0, "downloaded": 0, "total": 0,
    "asset_name": "", "target_version": "", "installed_version": "",
    "error": "", "backup_path": "", "started_at": 0, "finished_at": 0, "output": "",
    "warning": "",
}
_UPDATE_LOCK = threading.RLock()
_UPDATE_FETCH_LOCK = threading.Lock()
_UPDATE_CHECK = {"checked_at": 0.0, "data": None, "error": "", "checking": False}
_UPDATE_JOB = dict(UPDATE_JOB_INIT)
_TELA_VERSION_CACHE = {"key": "", "version": ""}


class UpdateError(Exception):
    pass


def _http_get_bytes(url: str, timeout: float = 30.0, max_bytes: int = 4 * 1024 * 1024) -> bytes:
    import urllib.request
    import urllib.error
    headers = {"User-Agent": "TelaStudio/2.0", "Accept": "application/vnd.github+json"}
    token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if token and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise UpdateError("远程文件过大（超过 %d MB）" % (max_bytes // (1024 * 1024)))
            return data
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        try:
            msg = (json.loads(body) or {}).get("message") or ""
        except Exception:
            msg = body[:180]
        if exc.code == 403 and "rate limit" in (msg or "").lower():
            raise UpdateError("GitHub API 访问频率受限，请稍后再试（可在环境变量 GITHUB_TOKEN 配置 Token）")
        if exc.code == 404:
            raise UpdateError("没有找到 GitHub Release：%s" % url)
        raise UpdateError("请求 GitHub 失败（HTTP %s）：%s" % (exc.code, msg or exc.reason))
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError("连接 GitHub 失败：%s" % exc)


def _semver_tuple(version: str):
    s = str(version or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", s)
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def version_is_newer(latest: str, current: str) -> bool:
    a, b = _semver_tuple(latest), _semver_tuple(current)
    if a is None or b is None:
        return bool(latest and current and str(latest).strip().lstrip("vV") != str(current).strip().lstrip("vV"))
    return a > b


def _run_exe_version(exe: str, timeout: int = 20) -> str:
    """运行 exe --version 并解析 `sfumato tela 0.5.26 (abi v5)`。"""
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or exe)
    if not os.path.isfile(path):
        return ""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        raw = subprocess.run([path, "--version"], capture_output=True, timeout=timeout, **kwargs).stdout or b""
    except Exception:
        return ""
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:
        text = ""
    m = re.search(r"\btela\s+v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", text, re.I)
    if not m:
        m = re.search(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", text)
    return m.group(1) if m else ""


def tela_installed_version(cfg: dict, refresh: bool = False) -> str:
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or exe)
    try:
        st = os.stat(path)
        key = "%s|%s|%s" % (os.path.abspath(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return ""
    if not refresh and _TELA_VERSION_CACHE.get("key") == key and _TELA_VERSION_CACHE.get("version"):
        return _TELA_VERSION_CACHE["version"]
    ver = _run_exe_version(path)
    if ver:
        _TELA_VERSION_CACHE.update(key=key, version=ver)
    return ver


def _tela_install_dir(cfg: dict) -> str:
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if not exe:
        return ""
    path = exe if os.path.isabs(exe) else (shutil.which(exe) or "")
    if not path:
        return ""
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        return ""
    d = os.path.dirname(path)
    if os.path.basename(d).lower() in ("bin", "bin64"):
        root = os.path.dirname(d)
    else:
        root = d
    if os.path.isdir(os.path.join(root, "assets")) or os.path.isdir(os.path.join(root, "bin")):
        return root
    return ""


def _tela_target_dir(cfg: dict) -> str:
    """一键安装/升级的目标根目录；未安装时退回项目根目录（tela-studio.py 上一级）。"""
    existing = _tela_install_dir(cfg)
    if existing:
        return existing
    exe = str((cfg or {}).get("tela_exe") or "").strip()
    if exe and os.path.isabs(os.path.expanduser(exe)):
        d = os.path.dirname(os.path.abspath(os.path.expanduser(exe)))
        if os.path.basename(d).lower() in ("bin", "bin64"):
            return os.path.dirname(d)
        return d
    return os.path.abspath(os.path.join(ROOT, ".."))


def _driver_cuda_version():
    """读取 nvidia-smi 驱动支持的最高 CUDA 版本，用于全新安装时选择 cu134 / cu128。"""
    try:
        raw = _run_native(["nvidia-smi"], timeout=8)
    except Exception:
        return None
    m = re.search(r"CUDA(?:\s+UMD)?\s+Version:\s*(\d+)\.(\d+)", raw or "", re.I)
    if not m:
        return None
    try:
        return (int(m.group(1)), int(m.group(2)))
    except Exception:
        return None


def detect_tela_cuda_variant(cfg: dict) -> str:
    env = (os.environ.get("TELA_CUDA") or "").strip().lower()
    if env in ("cu128", "cu134"):
        return env
    cfg_var = str((cfg or {}).get("cuda_variant") or "").strip().lower()
    if cfg_var in ("cu128", "cu134"):
        return cfg_var
    root = _tela_install_dir(cfg)
    if root:
        bin_dir = os.path.join(root, "bin")
        names = set()
        try:
            names = {n.lower() for n in os.listdir(bin_dir)}
        except OSError:
            pass
        if "cudart64_13.dll" in names or "cublaslt64_13.dll" in names:
            return "cu134"
        if "cudart64_12.dll" in names or "cublaslt64_12.dll" in names:
            return "cu128"
        try:
            for n in os.listdir(root):
                m = re.search(r"tela-windows-x86_64-(cu\d+)\.zip$", n, re.I)
                if m:
                    return m.group(1).lower()
        except OSError:
            pass
    drv = _driver_cuda_version()
    if drv:
        return "cu134" if drv >= (13, 0) else "cu128"
    return "cu128"


def fetch_latest_tela_release() -> dict:
    url = "%s/repos/%s/releases/latest" % (TELA_UPDATE_API_BASE, TELA_REPO)
    raw = _http_get_bytes(url, timeout=25.0)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise UpdateError("GitHub Release 返回不是合法 JSON：%s" % exc)
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("GitHub Release 返回缺少 tag_name")
    return data


def _pick_release_asset(release: dict, variant: str):
    if not sys.platform.startswith("win"):
        return None, "当前一键升级仅支持 Windows x86_64 安装包"
    want = ("tela-windows-x86_64-%s.zip" % variant).lower()
    assets = release.get("assets") if isinstance(release.get("assets"), list) else []
    picked = None
    sums = None
    candidates = []
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        low = name.lower()
        if low == want:
            picked = a
        if low.startswith("tela-windows-x86_64-cu") and low.endswith(".zip"):
            candidates.append(a)
        if low == "sha256sums.txt":
            sums = a
    if not picked and candidates:
        # 期望通道缺包时回退到 Release 中另一个可用的 Windows 包
        other = "cu128" if variant == "cu134" else "cu134"
        want_other = ("tela-windows-x86_64-%s.zip" % other).lower()
        for a in candidates:
            if str(a.get("name") or "").lower() == want_other:
                picked = a
                break
        if not picked:
            picked = candidates[0]
    if not picked:
        return None, "Release %s 中没有找到安装包 %s" % (release.get("tag_name") or "", want)
    url = picked.get("browser_download_url") or picked.get("url") or ""
    if not url:
        return None, "Release 资产 %s 缺少下载地址" % want
    return {
        "name": str(picked.get("name") or ""),
        "size": int(picked.get("size") or 0),
        "url": str(url),
        "checksum_url": str((sums or {}).get("browser_download_url") or ""),
        "checksum_name": str((sums or {}).get("name") or ""),
    }, ""


def build_update_info(release: dict, cfg: dict) -> dict:
    variant = detect_tela_cuda_variant(cfg)
    asset, asset_err = _pick_release_asset(release, variant)
    if asset and asset.get("name"):
        m = re.search(r"tela-windows-x86_64-(cu\d+)\.zip$", asset["name"], re.I)
        if m:
            variant = m.group(1).lower()
    current = tela_installed_version(cfg, refresh=True)
    installed = bool(current)
    latest = str(release.get("tag_name") or "").strip().lstrip("vV")
    has_update = bool(installed and latest and version_is_newer(latest, current))
    needs_install = bool(latest and not installed)
    return {
        "repo": TELA_REPO,
        "installed": installed,
        "needs_install": needs_install,
        "current_version": current,
        "latest_version": latest,
        "has_update": has_update,
        "tag_name": str(release.get("tag_name") or ""),
        "release_name": str(release.get("name") or ""),
        "release_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
        "release_notes": str(release.get("body") or ""),
        "prerelease": bool(release.get("prerelease")),
        "cuda_variant": variant,
        "install_dir": _tela_target_dir(cfg),
        "asset": asset,
        "asset_error": asset_err,
        "checked_at": int(time.time()),
    }


def update_check(cfg: dict, force: bool = False) -> dict:
    now = time.time()
    with _UPDATE_LOCK:
        if not force and _UPDATE_CHECK["data"] and now - float(_UPDATE_CHECK.get("checked_at") or 0) < 600:
            return dict(_UPDATE_CHECK["data"])
    with _UPDATE_FETCH_LOCK:
        # 双检查：等待网络锁期间可能已有其它线程完成刷新
        with _UPDATE_LOCK:
            if not force and _UPDATE_CHECK["data"] and time.time() - float(_UPDATE_CHECK.get("checked_at") or 0) < 600:
                return dict(_UPDATE_CHECK["data"])
            _UPDATE_CHECK["checking"] = True
        try:
            release = fetch_latest_tela_release()
            info = build_update_info(release, cfg)
            with _UPDATE_LOCK:
                _UPDATE_CHECK["data"] = info
                _UPDATE_CHECK["checked_at"] = time.time()
                _UPDATE_CHECK["error"] = ""
            return dict(info)
        except UpdateError as exc:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = str(exc)
            raise
        except Exception as exc:
            msg = "检查更新失败：%s" % exc
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = msg
            raise UpdateError(msg)
        finally:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["checking"] = False


def _job_snapshot() -> dict:
    with _UPDATE_LOCK:
        d = dict(_UPDATE_JOB)
    d["active"] = d.get("phase") in UPDATE_ACTIVE_PHASES
    return d


def _job_set(**kw):
    with _UPDATE_LOCK:
        _UPDATE_JOB.update(kw)


def update_status_payload(cfg: dict) -> dict:
    current = tela_installed_version(cfg, refresh=False)
    installed = bool(current)
    with _UPDATE_LOCK:
        data = dict(_UPDATE_CHECK["data"]) if isinstance(_UPDATE_CHECK.get("data"), dict) else {}
        error = _UPDATE_CHECK.get("error") or ""
        checking = bool(_UPDATE_CHECK.get("checking"))
        checked_at = _UPDATE_CHECK.get("checked_at") or 0
    if data:
        data["current_version"] = current or data.get("current_version") or ""
        latest = data.get("latest_version") or ""
        data["installed"] = installed
        data["has_update"] = bool(installed and current and latest and version_is_newer(latest, current))
        data["needs_install"] = bool(latest and not installed)
    job = _job_snapshot()
    latest_val = data.get("latest_version") or ""
    install_dir = data.get("install_dir") or _tela_target_dir(cfg)
    return {
        "ok": True,
        "checked": bool(data),
        "checked_at": int(checked_at or 0),
        "checking": checking,
        "check_error": error,
        "installed": installed,
        "needs_install": bool(latest_val and not installed),
        "current_version": current,
        "latest_version": latest_val,
        "has_update": bool(data.get("has_update")),
        "release": {
            "tag_name": data.get("tag_name") or "",
            "name": data.get("release_name") or "",
            "url": data.get("release_url") or "",
            "published_at": data.get("published_at") or "",
            "notes": data.get("release_notes") or "",
            "prerelease": bool(data.get("prerelease")),
        } if data else None,
        "asset": data.get("asset"),
        "asset_error": data.get("asset_error") or "",
        "cuda_variant": data.get("cuda_variant") or detect_tela_cuda_variant(cfg),
        "install_dir": install_dir,
        "repo": TELA_REPO,
        "job": job,
    }


def _parse_sha256sums(text: str, asset_name: str) -> str:
    want = os.path.basename(asset_name).strip().lower()
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not m:
            continue
        name = m.group(2).strip().lstrip("*").replace("\\", "/")
        if os.path.basename(name).lower() == want:
            return m.group(1).lower()
    return ""


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _download_update_file(url: str, dest: str, on_progress=None) -> tuple:
    import urllib.request
    headers = {"User-Agent": "TelaStudio/2.0", "Accept": "application/octet-stream"}
    req = urllib.request.Request(url, headers=headers)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    downloaded = 0
    last_cb = 0.0
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as fh:
            total = int(resp.headers.get("Content-Length") or 0)
            if on_progress:
                on_progress(0, total)
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
                now = time.time()
                if on_progress and (now - last_cb >= 0.35):
                    on_progress(downloaded, total)
                    last_cb = now
        os.replace(part, dest)
        if on_progress:
            on_progress(downloaded, total or downloaded)
        return downloaded, total
    except Exception as exc:
        try:
            if os.path.isfile(part):
                os.remove(part)
        except OSError:
            pass
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError("下载安装包失败：%s" % exc)


def _zip_safe_entries(zip_path: str) -> list:
    import zipfile
    with zipfile.ZipFile(zip_path, "r") as zf:
        tops = set()
        for info in zf.infolist():
            raw = info.filename
            if not raw:
                continue
            name = raw.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise UpdateError("升级包包含非法绝对路径：%s" % raw)
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise UpdateError("升级包包含路径穿越条目：%s" % raw)
            if parts:
                tops.add(parts[0])
    unknown = sorted(t for t in tops if t not in TELA_UPDATE_ALLOWED_ENTRIES)
    if unknown:
        raise UpdateError("升级包包含未允许的顶层条目：%s" % "、".join(unknown))
    if "bin" not in tops:
        raise UpdateError("升级包缺少 bin 目录")
    return sorted(tops)


def _extract_zip_safely(zip_path: str, dest: str) -> list:
    import zipfile
    tops = _zip_safe_entries(zip_path)
    dest_abs = os.path.abspath(dest)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if not parts:
                continue
            target = os.path.abspath(os.path.join(dest_abs, *parts))
            if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
                raise UpdateError("升级包条目越界：%s" % info.filename)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    return tops


def _remove_path(path: str):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.exists(path) or os.path.islink(path):
        os.remove(path)


def _apply_package(stage: str, install_dir: str, entries: list, backup_dir: str) -> str:
    """把 stage 中的 Tela 运行时条目替换进 install_dir，替换前将旧条目移动到 backup_dir。失败自动回滚。"""
    os.makedirs(backup_dir, exist_ok=True)
    applied = []
    try:
        for entry in entries:
            src = os.path.join(stage, entry)
            if not os.path.exists(src):
                continue
            dst = os.path.join(install_dir, entry)
            bak = os.path.join(backup_dir, entry)
            existed = os.path.exists(dst)
            if existed:
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                if os.path.exists(bak):
                    _remove_path(bak)
                shutil.move(dst, bak)
            applied.append((entry, existed))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isdir(src):
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        return backup_dir
    except Exception as exc:
        rb_errors = []
        for entry, existed in reversed(applied):
            dst = os.path.join(install_dir, entry)
            bak = os.path.join(backup_dir, entry)
            try:
                if os.path.exists(dst):
                    _remove_path(dst)
                if existed and os.path.exists(bak):
                    shutil.move(bak, dst)
            except Exception as e2:
                rb_errors.append("%s: %s" % (entry, e2))
        tail = "；回滚异常：" + "；".join(rb_errors) if rb_errors else "；已回滚旧文件"
        raise UpdateError("替换 Tela 运行时失败：%s%s" % (exc, tail))


def _restore_backup(backup_dir: str, install_dir: str, entries: list):
    errors = []
    for entry in entries:
        dst = os.path.join(install_dir, entry)
        bak = os.path.join(backup_dir, entry)
        try:
            if os.path.exists(dst):
                _remove_path(dst)
            if os.path.exists(bak):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(bak, dst)
        except Exception as exc:
            errors.append("%s: %s" % (entry, exc))
    if errors:
        raise UpdateError("回滚失败：" + "；".join(errors))


def _wait_new_serve(url: str, timeout: float = 300.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        h = tela_health(url, 2.0)
        if h and h.get("ready"):
            return True
        with LOCK:
            phase = STATE.get("phase")
            err = STATE.get("error") or ""
            proc = STATE.get("proc")
        if phase == "failed" or (proc is not None and proc.poll() is not None):
            raise UpdateError("新版 tela serve 启动失败：%s" % (err or "进程退出，详见服务日志"))
        time.sleep(1.0)
    raise UpdateError("等待新版 tela serve 就绪超时（%.0fs）" % timeout)


def _cleanup_update_dir(path: str):
    try:
        if path and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def _cache_installed_version(version: str):
    with _UPDATE_LOCK:
        if isinstance(_UPDATE_CHECK.get("data"), dict):
            _UPDATE_CHECK["data"]["installed"] = True
            _UPDATE_CHECK["data"]["needs_install"] = False
            _UPDATE_CHECK["data"]["current_version"] = version
            _UPDATE_CHECK["data"]["has_update"] = False


def _update_worker(cfg: dict, url: str, info: dict, install_dir: str):
    asset = info.get("asset") or {}
    target = str(info.get("latest_version") or "").lstrip("vV")
    current = str(info.get("current_version") or "")
    inst_flag = info.get("installed")
    is_install = (inst_flag is False) or (inst_flag is None and not current)
    kind = "install" if is_install else "upgrade"
    action = "安装" if is_install else "升级"
    run_dir = os.path.join(UPDATE_DIR, "run_%d" % int(time.time()))
    zip_path = os.path.join(run_dir, asset.get("name") or "tela-update.zip")
    stage_dir = os.path.join(run_dir, "stage")
    backup_dir = ""
    entries = []
    swapped = False
    serve_stopped = False
    started_at = time.time()
    _job_set(phase="downloading", kind=kind, message="正在下载 %s …" % (asset.get("name") or ""),
             progress=0, downloaded=0, total=int(asset.get("size") or 0), error="", warning="",
             backup_path="", asset_name=asset.get("name") or "", target_version=target,
             installed_version=current, started_at=started_at, finished_at=0, output="")
    try:
        os.makedirs(run_dir, exist_ok=True)
        def on_dl(done, total):
            pct = 0
            if total and total > 0:
                pct = 5 + int(min(1.0, done / float(total)) * 55)
            _job_set(phase="downloading", downloaded=int(done), total=int(total or asset.get("size") or 0),
                     progress=pct, message="正在下载 %s（%s）" % (asset.get("name") or "", _fmt_bytes(done)))
        _download_update_file(asset.get("url") or "", zip_path, on_dl)

        _job_set(phase="verifying", progress=58, message="正在校验安装包 SHA256 …")
        sums_url = asset.get("checksum_url") or ""
        if not sums_url:
            raise UpdateError("Release 缺少 SHA256SUMS.txt，无法校验安装包完整性")
        sums_raw = _http_get_bytes(sums_url, timeout=20.0, max_bytes=1024 * 1024)
        expected = _parse_sha256sums(sums_raw.decode("utf-8", "replace"), asset.get("name") or "")
        if not expected:
            raise UpdateError("SHA256SUMS.txt 中没有 %s 的校验值" % (asset.get("name") or ""))
        actual = sha256_file(zip_path)
        if actual.lower() != expected:
            raise UpdateError("安装包 SHA256 校验失败（期望 %s…，实际 %s…）" % (expected[:12], actual[:12]))
        _job_set(progress=66, message="SHA256 校验通过，正在解压安装包 …")

        _job_set(phase="extracting", progress=68, message="正在解压安装包 …")
        entries = _extract_zip_safely(zip_path, stage_dir)
        staged_exe = os.path.join(stage_dir, "bin", "tela.exe")
        if not os.path.isfile(staged_exe):
            raise UpdateError("升级包缺少 bin/tela.exe")
        _job_set(progress=74, message="正在验证安装包内 tela.exe 版本 …")
        staged_ver = _run_exe_version(staged_exe)
        if not staged_ver:
            raise UpdateError("无法验证安装包内的 tela.exe --version（可能包损坏或缺少运行库）")
        if target and staged_ver.lstrip("vV") != target:
            raise UpdateError("升级包版本不匹配：包内为 v%s，期望 v%s" % (staged_ver, target))
        _job_set(progress=78, message=("安装包验证通过，正在准备安装目录 …" if is_install else "升级包验证通过，正在停止 tela serve …"))

        _job_set(phase="backing_up", progress=80, message=("正在准备安装目录 …" if is_install else "正在停止 tela serve 并备份旧版本 …"))
        res = stop_serve(cfg, url)
        serve_stopped = True
        if not res.get("ok"):
            raise UpdateError("停止 tela serve 失败：%s" % (res.get("error") or res.get("note") or "未知错误"))
        time.sleep(0.6)

        backup_dir = os.path.join(install_dir, "_backup",
                                  "update-v%s-%s" % (current or "new", time.strftime("%Y%m%d-%H%M%S")))
        _job_set(phase="replacing", progress=84,
                 message=("正在安装 Tela 运行时文件 …" if is_install else "正在备份旧版并替换 Tela 运行时文件 …"),
                 backup_path=("" if is_install else backup_dir))
        _apply_package(stage_dir, install_dir, entries, backup_dir)
        swapped = True
        _job_set(progress=90, message=("运行时文件安装完成，正在启动 tela serve …" if is_install else "运行时文件已替换，正在重启 tela serve …"))

        if is_install:
            exe_path = os.path.join(install_dir, "bin", "tela.exe")
            cfg["tela_exe"] = exe_path
            save_config(cfg)
            _TELA_VERSION_CACHE.update(key="", version="")
            for d in (backup_dir, os.path.dirname(backup_dir)):
                try:
                    os.rmdir(d)  # 仅空目录可删
                except OSError:
                    pass
            new_ver = _run_exe_version(exe_path) or target
            vst = video_stack_status(cfg)
            if not vst.get("ready"):
                warn = video_missing_error(vst)
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；缺少视频模型，服务尚未启动" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            start_res = start_serve(cfg, url)
            if not start_res.get("ok"):
                warn = "Tela 引擎已安装，但 tela serve 启动失败：%s" % (start_res.get("error") or "未知错误")
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；服务尚未启动" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            try:
                _wait_new_serve(url, timeout=300.0)
            except UpdateError as exc:
                warn = "Tela 引擎已安装，但服务启动验证失败：%s" % exc
                _cache_installed_version(new_ver)
                _job_set(phase="done", progress=100, kind=kind,
                         message="Tela 引擎已安装（v%s）；服务尚未就绪" % new_ver,
                         installed_version=new_ver, finished_at=time.time(), warning=warn)
                _cleanup_update_dir(run_dir)
                return
            _cache_installed_version(new_ver)
            _job_set(phase="done", progress=100, kind=kind, message="安装完成：Tela v%s，服务已启动" % new_ver,
                     installed_version=new_ver, finished_at=time.time())
            _cleanup_update_dir(run_dir)
            return

        _TELA_VERSION_CACHE.update(key="", version="")
        _job_set(phase="restarting", progress=92, message="正在重启 tela serve 并加载权重 …")
        start_res = start_serve(cfg, url)
        if not start_res.get("ok"):
            raise UpdateError("重启 tela serve 失败：%s" % (start_res.get("error") or "未知错误"))
        _wait_new_serve(url, timeout=300.0)
        new_ver = _run_exe_version(os.path.join(install_dir, "bin", "tela.exe")) or target
        _cache_installed_version(new_ver)
        _job_set(phase="done", progress=100, kind=kind, message="升级完成：Tela v%s" % new_ver,
                 installed_version=new_ver, finished_at=time.time())
        _cleanup_update_dir(run_dir)
        return
    except Exception as exc:
        err_msg = str(exc) or exc.__class__.__name__
        rolled_back = False
        if swapped and backup_dir:
            try:
                if is_install:
                    _job_set(phase="replacing", message="安装失败，正在清理本次写入的文件 …")
                    stop_serve(cfg, url)
                    _restore_backup(backup_dir, install_dir, entries)
                    for d in (backup_dir, os.path.dirname(backup_dir)):
                        try:
                            os.rmdir(d)
                        except OSError:
                            pass
                    rolled_back = True
                    err_msg += "（已清理本次安装文件）"
                else:
                    _job_set(phase="replacing", message="新版启动失败，正在回滚到 v%s …" % (current or "旧版本"))
                    stop_serve(cfg, url)
                    _restore_backup(backup_dir, install_dir, entries)
                    rolled_back = True
                    _TELA_VERSION_CACHE.update(key="", version="")
                    try:
                        start_serve(cfg, url)
                    except Exception:
                        pass
                    err_msg += "（已自动回滚到 v%s）" % (current or "旧版本")
            except Exception as rb_exc:
                err_msg += "；自动回滚失败：%s（备份：%s）" % (rb_exc, backup_dir)
        elif serve_stopped and not is_install:
            # 替换前失败或 _apply_package 内部已回滚：尽量把旧版服务重新拉起
            try:
                start_serve(cfg, url)
                err_msg += "（已恢复启动旧版 tela serve）"
            except Exception:
                pass
        _job_set(phase="failed", kind=kind, error=err_msg, message=action + "失败：" + err_msg,
                 finished_at=time.time())
        _cleanup_update_dir(run_dir)


def _fmt_bytes(n) -> str:
    try:
        v = float(n or 0)
    except Exception:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return ("%.1f %s" % (v, unit)) if unit != "B" else ("%d B" % int(v))
        v /= 1024.0
    return "—"


def begin_tela_update(cfg: dict, url: str):
    with _UPDATE_LOCK:
        if _UPDATE_JOB.get("phase") in UPDATE_ACTIVE_PHASES:
            return 409, {"ok": False, "busy": True, "error": "已有升级任务正在进行中"}
    try:
        info = update_check(cfg, force=True)
    except UpdateError as exc:
        return 502, {"ok": False, "error": str(exc)}
    is_install = (info.get("installed") is False) or (info.get("installed") is None and not info.get("current_version"))
    if not is_install and not info.get("has_update"):
        return 409, {"ok": False, "error": "当前已是最新版本（v%s）" % (info.get("current_version") or "?")}
    asset = info.get("asset")
    if not asset or not asset.get("url"):
        return 409, {"ok": False, "error": info.get("asset_error") or "Release 中没有可用安装包"}
    install_dir = info.get("install_dir") or _tela_target_dir(cfg)
    if not install_dir:
        return 409, {"ok": False, "error": "无法确定 Tela 安装目录（请检查 设置 → 路径与接口 → tela_exe）"}
    if not is_install and not os.path.isfile(os.path.join(install_dir, "bin", "tela.exe")):
        return 409, {"ok": False, "error": "安装目录缺少 bin/tela.exe：%s" % install_dir}
    if is_install:
        try:
            os.makedirs(install_dir, exist_ok=True)
        except OSError as exc:
            return 409, {"ok": False, "error": "无法创建安装目录 %s：%s" % (install_dir, exc)}
    h = tela_health(url)
    if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
        return 409, {"ok": False, "busy": True,
                     "error": "当前有生成任务在运行（队列 %s / 进行中 %s），等任务结束后再%s"
                              % (h.get("jobs_queued", 0), h.get("jobs_in_progress", 0), "安装" if is_install else "升级")}
    try:
        batch = _batch_snapshot() or {}
        if batch.get("status") == "running":
            return 409, {"ok": False, "busy": True, "error": "分场批量生成任务正在进行，等任务结束后再升级"}
    except Exception:
        pass
    try:
        active_gen = gen_jobs_public(active_only=True)
        if active_gen:
            return 409, {"ok": False, "busy": True, "error": "有生图任务正在进行，等任务结束后再升级"}
    except Exception:
        pass
    with _UPDATE_LOCK:
        if _UPDATE_JOB.get("phase") in UPDATE_ACTIVE_PHASES:
            return 409, {"ok": False, "busy": True, "error": "已有升级任务正在进行中"}
        _UPDATE_JOB.clear()
        _UPDATE_JOB.update(UPDATE_JOB_INIT)
        _UPDATE_JOB.update(phase="queued", kind=("install" if is_install else "upgrade"),
                           message=("安装任务已创建" if is_install else "升级任务已创建"), started_at=time.time(),
                           target_version=info.get("latest_version") or "",
                           installed_version=info.get("current_version") or "",
                           asset_name=asset.get("name") or "",
                           total=int(asset.get("size") or 0))
    threading.Thread(target=_update_worker, args=(cfg, url, info, install_dir), daemon=True).start()
    return 200, {"ok": True, "job": _job_snapshot(), "target_version": info.get("latest_version") or "",
                 "kind": "install" if is_install else "upgrade"}


def update_checker_loop(cfg: dict):
    """启动后台检查一次，之后每 6 小时检查 GitHub Release，供前端提醒。"""
    time.sleep(2.0)
    while True:
        try:
            update_check(cfg, force=True)
        except Exception as exc:
            with _UPDATE_LOCK:
                _UPDATE_CHECK["error"] = str(exc)
        time.sleep(6 * 3600)


# ============================================================
# 创作间：LLM（OpenAI 兼容协议）+ 故事 → 分镜
# ============================================================
import re as _re
import urllib.error as _urlerr
import urllib.request as _urlreq

# 商汤 SenseNova：token.sensenova.cn/v1 为 OpenAI 兼容入口（sensenova-6.9-flash 支持流式/多模态/JSON 模式/思考强度）
LLM_PRESETS = {
    "sensenova": {"label": "商汤 SenseNova", "base_url": "https://token.sensenova.cn/v1", "model": "sensenova-6.9-flash"},
    "custom": {"label": "自定义（OpenAI 兼容）", "base_url": "", "model": ""},
    "mock": {"label": "Mock 测试（不出网）", "base_url": "", "model": "mock"},
}
LLM_EFFORTS = ("none", "low", "high", "max")
STORY_DIR = os.path.join(CONFIG_DIR, "story")
# 旧版单项目路径（v3 之前就存在的数据；首次启动多项目时自动迁成第一个项目）
STORY_PROJECT_PATH = os.path.join(STORY_DIR, "project.json")
# 多项目：~/.tela-studio/projects/<id>/project.json，~/.tela-studio/projects/active.json 记当前项目
PROJECTS_DIR = os.path.join(CONFIG_DIR, "projects")
PROJECTS_ACTIVE_PATH = os.path.join(PROJECTS_DIR, "active.json")
PROJECT_ID_RE = r"^[a-z0-9][a-z0-9_-]{1,39}$"
# 项目画幅：决定视频输出尺寸（32 的倍数）、场景空镜尺寸和分镜提示词构图说明
PROJECT_ASPECT_INFO = {
    "9:16": {"label": "9:16 竖屏", "orientation": "竖屏", "video_size": "736x1312",
             "scene_size": "768x1344", "scene_aspect": "9:16 竖构图"},
    "16:9": {"label": "16:9 横屏", "orientation": "横屏", "video_size": "1312x736",
             "scene_size": "1344x768", "scene_aspect": "16:9 横构图"},
    "4:3": {"label": "4:3 横屏", "orientation": "横屏", "video_size": "1024x768",
            "scene_size": "1024x768", "scene_aspect": "4:3 横构图"},
    "1:1": {"label": "1:1 方形", "orientation": "方形", "video_size": "960x960",
            "scene_size": "1024x1024", "scene_aspect": "1:1 方形构图"},
}
DEFAULT_PROJECT_ASPECT = "9:16"


def normalize_project_aspect(aspect) -> str:
    s = str(aspect or "").strip().replace("：", ":")
    return s if s in PROJECT_ASPECT_INFO else DEFAULT_PROJECT_ASPECT


def project_aspect_info(proj) -> dict:
    aspect = normalize_project_aspect((proj or {}).get("aspect") if isinstance(proj, dict) else "")
    info = dict(PROJECT_ASPECT_INFO[aspect])
    info["aspect"] = aspect
    return info


def project_video_size(proj) -> str:
    return project_aspect_info(proj)["video_size"]

STORY_SYSTEM = (
    "你是短剧编剧。把用户给的主题写成 400-600 字的连贯故事：有明确的起承转合、"
    "具体的场景与动作、人物动机清晰；只讲故事本身，分自然段，不写镜头术语，"
    "不出现任何制作说明或戏外解释。"
)


MOCK_STORY = (
    "长坂坡的晨雾还没有散，赵云勒住白马，回身望了一眼当阳桥。桥那头是张飞的吼声和渐渐远去的百姓，"
    "桥这头，是曹操十万铁骑扬起的烟尘。\n"
    "阿斗在襁褓里睡得正沉。赵云把他紧紧缚在胸前的甲缝里，一夹马腹，白马冲进了烟尘。\n"
    "第一拨曹军骑兵迎面撞来。赵云不闪不避，长枪平举，枪尖在晨光里划出一道冷光，最前面的两名骑兵被掀翻在地。"
    "白马踏过倒下的旗杆，继续向前。\n"
    "枪折了。他反手抽出青釭剑，剑身映着火光。围上来的曹兵越聚越多，他借着马势左右冲杀，"
    "白袍染尘，银甲上添了新的划痕，却没有一处伤到要害。\n"
    "曹操立在山冈上远远望见，问左右那是何人。有人答：常山赵子龙。曹操攥紧了缰绳：不许放冷箭，我要活的。\n"
    "赵云杀透重围，马蹄踏碎河面的薄冰。怀里的阿斗哭了一声，又睡去。他抬头看了看天色，朝当阳桥的方向，"
    "再次冲进了烟尘深处。"
)

# ---------------------------------------------------------------------------
# P2：tela-h3-storyboard 技能版分镜 schema v2
# ---------------------------------------------------------------------------

FRAME_GRID = [17 * k + 5 for k in range(0, 12)]  # 5,22,...,192


def snap_frames(seconds):
    """目标秒数 -> 17k+5 帧网格（向上取整，上限 192）。"""
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return None
    if s <= 0:
        return None
    frames = 17 * math.ceil((24.0 * s - 5.0) / 17.0) + 5
    return min(frames, 192)


def snap_frames_raw(n):
    """任意帧数 -> 吸附到最近的合法网格帧（向上）。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    if n < 5:
        return 5
    for g in FRAME_GRID:
        if n <= g:
            return g
    return 192


STORYBOARD_SYSTEM_V2 = r"""你是 Tela/MiniMax-H3 分镜提示词专家，任务是把【参考稿】转换成可直接用于 H3 Ref2VA 逐镜生成的结构化分镜 JSON。

## 输出格式（严格遵守，只输出一个 JSON 对象，不要 markdown 代码块）
{
  "title": "项目名",
  "speakers": [{"id": "S1", "name": "角色名"}],
  "assets": {
    "characters": [{"code": "C01", "name": "名称", "status": "existing|need_image|optional", "appears": "SH01 P2、SH03 P3", "image_prompt": "需出图时给单条可复制提示词", "negative": "需出图时给负面词", "notes": "沿用现图时写锁定要点"}],
    "props": [...同结构...],
    "scenes": [...同结构...]
  },
  "shots": [{
    "id": "SH01",
    "scene": "S01",
    "title": "镜名",
    "frames": 158,
    "refs": [{"slot": 1, "asset": "SC01", "name": "资产名", "reuse": true}],
    "dialogue": [{"speaker": "S1", "text": "台词"}],
    "prompt": "subject_definitions:\n<Scene 1>: <Picture 1> ...\n<Subject 1>: <Picture 2> ...\n\nsummary:\n[reference generation] 一两句话。对白：角色名“台词”（N字）。\n\nretention_analysis:\n<Scene 1> (贯穿 [Shot 1]): 视觉锚点 fully_preserved from <Picture 1>.\n<Subject 1> (贯穿 [Shot 1]): ... fully_preserved from <Picture 2>.\n\ndetailed_description:\n[Shot 1] 【开头状态】...。0.5s ...。1.0s 角色名（S1）说道：<d>[Chinese] 台词</d> ...。\n【物理反馈】布料/尘土/马鬃/武器等具体反馈。\n【结束状态】与下一镜开头可衔接的收尾。画面无字幕、无水印。\n\noverall_soundscape:\n只写环境音与动作音（不含台词）。\n\nnon_diegetic_music: N/A",
    "start_state": "本镜开头人物位置/姿态/朝向/手持道具（有 prev_tail 时只写人物所在画面区域与人数，具体朝向/姿态/景别/手持道具以首帧为准）",
    "end_state": "本镜结束状态，须与下一镜开头状态衔接"
  }]
}

## 硬规则（违反任何一条即废稿）
1. 一镜 = 一次 H3 Ref2VA 独立生成；单镜 3-8 秒。frames 只能在 17k+5 网格：5,22,39,56,73,90,107,124,141,158,175,192，且 ≤192。换算：frames = 17*ceil((24*目标秒-5)/17)+5（3s→73、4s→107、5s→124、6s→158、7s→175、8s→192）。seconds = frames/24，不用单独输出。
2. refs 槽位从 1 连续编号；`<Scene 1>` 永远对应 `<Picture 1>`（场景空镜放第 1 槽）；`<Subject N>` 对应 `<Picture N+1>`。一槽一图，禁止多物合图；同一资产跨镜复用时 refs 标 reuse=true。可选的 `prev_tail` 尾帧槽也按连续编号固定放最后一个槽位（见规则 12）。
3. 资产编号：人物 C01…（含战马等角色配套动物）、道具 P01…、场景 SC01…；refs 里的 asset 编号必须能在 assets 里找到；优先复用同一编号保证一致性。用户已确认过参考图的角色标 status=existing，image_prompt 留空、notes 写锁定要点；需要新出图的标 need_image。每个需要出图的资产都必须写 image_prompt 并严格遵守硬规则 13 的分类型规范，negative 也按硬规则 13 写。
4. prompt 字段六段式固定顺序且不得增删改名：subject_definitions / summary / retention_analysis / detailed_description / overall_soundscape / non_diegetic_music。段名后跟冒号。
5. subject_definitions 每行一条映射：`<Scene 1>: <Picture 1> 描述...`、`<Subject 1>: <Picture 2> 描述...`；retention_analysis 每行 `<Scene 1> (贯穿 [Shot 1]): 锚点 fully_preserved from <Picture 1>.`、`<Subject 1> (贯穿 [Shot 1]): ... fully_preserved from <Picture 2>.`，逐 Subject 对应其 Picture。
6. detailed_description 以 `[Shot 1] ` 开头：必含【开头状态】、逐 0.5s 时间码的动作线（镜头运动写进时间线，每镜一个主运镜）、【物理反馈】、【结束状态】。开头/结束状态必须与 start_state/end_state 完全一致，开头状态明确写出画内人物、各自在画面左/中/右的位置（无 `prev_tail` 的镜头还必须写朝向；有 `prev_tail` 的镜头只写位置区域和人数，不写静态朝向）；有人入画、出画、换位时必须写清方向和动作结果。结束状态以“画面无字幕、无水印”收尾。不写抽象评价词（电影感/震撼等），只写可拍摄的具体动作与画面。朝向书写规则：①无 `prev_tail` 的镜头，【开头状态】必须写清开场朝向；②有 `prev_tail`（硬首帧）的镜头，【开头状态】只写人物所在画面左/中/右区域与人数，并注明“具体朝向、姿态、景别与道具位置以首帧为准”，不重新规定静态朝向，初始站位/朝向不得与尾帧冲突；③无论哪种镜头，画内人物之间发生说话、对视、拱手、递物、推挡、交手等互动时，动作发出者的朝向必须用“面向/转向 + 画面左（或右）侧 + 角色名 + <Subject N>”双锚定（如“关羽转向画面左侧的刘备（<Subject 4>），面向刘备拱手说话”），目光、手势和身体朝向落到同一对象，禁止只写孤立“面朝左/右”而不写对象；互动对象在画外时才写面向画外某侧。
7. summary 以 `[reference generation] ` 开头；有对白时必须写“对白：角色名“台词”（N字）”，N = 台词实际汉字数（语速 3-4 字/秒，动作密集段 2-3 字/秒，超时删词）。所有台词只能写在 detailed_description 的时间线里，在开口时间点写 `角色名（S#）说道：<d>[Chinese] 台词</d>`；overall_soundscape 只写环境音与动作音，禁止出现台词、说话人编号或 `<d>` 标签。
8. 全局说话人表 speakers：S1、S2…按出场顺序分配，跨镜不复用冲突编号；shots[].dialogue 与 prompt 文本中的台词必须一致。
9. 镜间连贯与站位轨迹（同一场所有镜头必须严格执行，但不输出额外字段）：
- 生成每场分镜时，先在内部维护一条“本场人物位置轨迹”（不要写进 JSON，只用于推理）：每个镜头开始前记住画内/画外有谁、每人在画面左/中/右、朝向、手持道具、与场景中物体的相对位置；每写完一镜就按本镜动作更新轨迹，下一镜必须从更新后的真实状态出发。
- start_state 必须承接上一镜 end_state（站位/朝向/手持道具/场景残留/动作延续；有 `prev_tail` 时只接人物所在画面区域与人数，具体朝向/姿态/手持道具/景别直接以硬首帧为准），不能回到本场开场的固定站位，也不能整场每个镜头都写同一套左右位置。上一镜已经换位、走开、出画、蹲下或倒地，下一镜开头必须如实承接。
- 站位统一用“画面左/中/右 + 朝向 + 与画面中人/物的相对位置”描述（有 `prev_tail` 的镜头，起始静态朝向以首帧为准，只列人物所在画面区域，动作过程中的朝向变化与互动对象仍须写清）。人物走动或换位时，必须在逐 0.5s 时间线里写出移动路径、经过位置和结果（如“从画面左侧绕过案几走到画面右侧”）；本镜内完成换位后，end_state 明确写出新的站位，下一镜据此开始。禁止没有动作过程的瞬移。
- 互动朝向双锚定：写“谁对谁”优先于孤立左右朝向。凡画内两个及以上人物对话、对视、拱手、递物、推挡、交手，必须写清“面向/转向画面左（或右）侧的<角色名>（<Subject N>）”，角色名与屏幕方位同时给出，并同步写目光/手势指向该对象；不要只写“面朝左”让模型猜对象，也不要让互动人物面向镜头说话。若对象在画外，写“面向画面左/右画外”。有 `prev_tail` 时，若首帧已经面对目标人物，动作线写“保持面向画面x侧的<角色名>……”；若本镜内需要转向，写“转向/侧身面向画面x侧的<角色名>……”并写清转身动作与时机。
- 人数守恒：start_state 和 end_state 都必须明确画面内有谁、画面外有谁（可用“画面内：A 在左、B 在右；画外：C”格式）。人物入画、出画、倒地、离开必须写清从哪一侧、什么动作、发生在什么时间；上一镜出画的人下一镜不得凭空出现，上一镜在场的人也不得无故消失；新人物出现必须写出入画动作。refs 里只放本镜实际出现在画面中的人物，画外人物不得写进镜头画面描述。
- 同场景保持轴线：同机位/同侧镜头画面左右延续上一镜；反打镜头按新机位重新换算左右，并在 start_state 明确写“反打：A 在画面右、B 在画面左”，必须维持人物真实空间关系，不得无故越轴。换景别、推近或拉远按新构图描述人物在画面中的位置，但真实空间位置承接上一镜。跨镜省略/时间省略要标注，并写清省略后的站位如何从上一镜 end_state 推导。避免连续三镜同景别同机位。
10. 中文输出。参考稿已有具体台词/动作时保留原意，只做结构化与规范适配，不擅自改台词。
11. JSON 必须一次性完整闭合输出，禁止半截 JSON。若担心长度：优先减少镜头数（最少 3 镜）或压缩 detailed_description 的短句，不得删掉 assets；一般 4-10 镜即可覆盖一个短篇。
12. 可选：承接上一镜尾帧（`prev_tail`）。仅当本镜开头直接延续同一场内上一镜结束瞬间（人物姿态、站位、手持道具、光线时刻一致），且上一镜结束站位稳定时，在 refs 最后追加一槽：`{"slot": N, "type": "prev_tail", "from_shot": "本场内上一镜编号如 SH01", "asset": "TAIL_SH01", "name": "上一镜结束帧"}`；该槽固定为最后一个 `<Picture N>`，不占用 `<Picture 1>`，系统会把尾帧作为硬首帧（first_frame，第 0 帧）。有 `prev_tail` 时按以下简短口径写：subject_definitions 写 `<Subject M>: <Picture N> 本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。`；retention_analysis 写 `<Subject M> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图、景别、站位与朝向 from <Picture N>.`；shot 的 start_state 与 detailed_description 的【开头状态】只写画面内人物所在区域与人数（格式如“画面中：刘备；画面右：张飞”），并注明“朝向、姿态与景别以首帧为准”，禁止写“面朝左/右、退开半步、手扶车把”等静态朝向/姿态描述，禁止开头重摆位；动作线写清方向、目标与结果，人物互动按规则 6/9 用“面向/转向 + 画面左/右侧 + 角色名 + <Subject N>”双锚定。本场第一镜（SH01）、反打、换景、换主体、时间跳跃，或上一镜已走位/换位而本镜构图变化时，不加 `prev_tail`，改由 start_state 承接上一镜实际 end_state。
13. 资产 image_prompt 分类型规范（违反会直接污染出图，系统还会兜底清洗）：
- 人物 characters：只写“时代/地域身份 + 年龄性别 + 族裔面貌 + 脸型五官须发 + 体型 + 衣着/头饰/鞋履/随身配饰（仅穿戴在身上的）”。中国古代人物必须在前部写明“东亚华夏面孔，黑发黑眼，自然东亚肤色”，避免西方面孔；只写静态外观，禁止写背景/场景/环境/光线/镜头/构图/画幅/画风词，禁止写坐/跪/盘坐/侧身/奔跑/小跑/身体前倾等姿势动作，禁止写手持/怀抱/膝上/放在等剧情道具与动作，禁止写半身/侧面/全身照/纯白背景（系统会统一加正面全身站姿、双臂自然下垂、纯白无缝背景与 9:16 竖构图）。示例：“战国时期燕国少年，东亚华夏面孔，黑发黑眼，自然东亚肤色，约十三四岁，身形单薄，圆脸，束发，身穿深褐粗麻短褐，腰间系麻绳，脚穿麻履”。
- 道具 props：只写“时代 + 材质 + 造型/结构/尺寸 + 纹饰/颜色/旧化”，只要道具本身；禁止写人物/手/持握/摆放台面或地面/布料/背景/光线/景深/倾斜/残留液体/散落物；系统会自动加纯白无缝背景、居中展示与 3:4 竖构图。示例：“战国青铜三足酒爵，圆腹、长流、双柱、三棱尖足，器身铸饕餮纹与云雷纹，铜色青绿带锈斑”。
- 场景 scenes：只写“时代/地域 + 地点 + 建筑结构 + 陈设 + 光线时刻”，保持空镜无人物；不写人物动作/对白/画风词/画幅/镜头术语；系统会自动加空镜无人物与项目画幅构图。
- 敏感资产（尸体/尸身/无头/遗体/首级/头颅/断头/血迹/伤口等，出图模型会拒绝血腥内容）：禁止把尸体断面、血迹、首级、无头等血腥描述写进 image_prompt；必须改用合规视觉替代，资产名称与编号保持不变：遗体/尸身写“素白麻布完整覆盖的平卧身形，头部位置完全遮盖，只见深褐色旧战袍下摆与黑色布靴，无血迹、无人物面部”；首级/断头写“一只封闭的深色漆木长匣，匣盖严合，匣身用素白麻布包裹并以麻绳十字捆扎，无人物”；negative 加“血腥、血迹、伤口、内脏、残肢、恐怖”。系统会自动把这类资产替换为合规出图模板。
- negative：人物写“西方面孔、欧美五官、外国人、混血、现代服装、背景、场景、坐姿、跪姿、动作、手持道具、半身、文字、水印”；道具写“人物、手、台面、地面、背景、其他道具、文字、水印”；场景写“人物、文字、水印”。

【参考稿】
"""

# ---------------------------------------------------------------------------
# P3：创作间 2.0 —— 大纲 / 分场剧本 / 按场分镜（长篇分层结构）
# ---------------------------------------------------------------------------

OUTLINE_SYSTEM = r"""你是短剧策划。把用户给的主题/原著要求，拆成一份分场大纲。

输出纯文本（不要 JSON、不要 markdown 代码块），格式严格如下：
《标题》
S01｜场名｜本场梗概一两句：地点、出场人物、核心情节点、与下一场的钩子。
S02｜场名｜……
（3-12 场）
建议成片时长：约 X 分钟（按每场 30-60 秒估）

要求：
1. 大纲要覆盖故事的完整起承转合——所有重要情节点都必须出现在某一场里，宁多勿漏。
2. 每场是一个可独立拍摄的场景块：单一主地点、2-4 个出场人物、一个核心冲突或事件。
3. 场与场之间有因果衔接，钩子写进本场梗概末尾。
4. 中文输出，梗概具体（有动作、有冲突），不写空洞的"气氛渲染"。
"""

SCENE_SYSTEM = r"""你是短剧编剧。根据【分场大纲】写【本场剧本】。

只输出本场剧本正文（纯文本，不要标题、不要 JSON、不要代码块），要求：
1. 500-800 字：本场从哪一拍进入、关键动作与台词（台词直接写"角色：台词"）、冲突如何升级、结尾钩子向下一场。
2. 开头自然承接上一场的结尾状态（上下文会给出）；结尾为下一场留出入口。
3. 人物动作具体可拍（位置、朝向、手持物），台词精炼口语，总台词量 ≤ 120 字。
4. 不写镜头术语（近景/推拉），不写"画面上出现"之类的制作说明。
"""

STORYBOARD_SCENE_APPENDIX = r"""

## 本次任务：按「场」生成分镜（长篇模式）
本次输入是【某一场的剧本】，不是整个故事。额外规则：
1. 本场输出 4-10 镜（shots 数组），覆盖本场剧本的全部情节点；一场讲不完就提高每镜信息密度，不许偷懒省情节。
2. shots[].id 从 SH01 开始按本场内顺序编号即可（系统会自动改成全局镜号，编号无需你操心）。
3. 【全局资产库】里已有的资产优先复用其编号；本场新出现的人物/道具/场景用新编号（C/P/SC 接着现有最大号往后编），并在 assets 里给出完整定义。
4. 全局说话人表已有的 S# 沿用；本场新说话人按顺序新增到 speakers。
5. 「承接上下文」里给了上一场最后一镜的结束状态：本场第一镜的 start_state 必须承接它（跨场时间省略要标注）。本场生成时同样要在内部维护“本场人物位置轨迹”（不输出）：写出第一镜后，每写一镜都先根据上一镜动作更新站位、朝向、手持道具和画内/画外人数，再写本镜 start_state；不能整场固定同一站位，也不能无视上一镜已经发生的换位/走位/进出画。站位、人数守恒、反打左右换算和轴线规则按系统硬规则 9 执行，反打/换景/换站位时不要强加 `prev_tail`。
6. 输出 JSON：{"shots":[...], "assets":{...仅新增或修订的...}, "speakers":[...仅新增的...]}，结构与之前一致。
7. 同一场内相邻镜头若本镜开头直接承接上一镜结束瞬间，在 refs 最后加一槽 `prev_tail`（from_shot 填本场内上一镜编号如 SH01，asset 写 TAIL_SH01），不替换 `<Picture 1>` 场景槽，并按系统规则 12 写对应 subject_definitions / retention_analysis（该尾帧会被系统作为硬首帧 first_frame 锁定第 0 帧构图与站位，后续动作从该画面延续）；本场第一镜、反打、换景、换主体或时间跳跃时不加。
8. 所有台词必须写在 detailed_description 的时间线里（`角色名（S#）说道：<d>[Chinese] 台词</d>`）；overall_soundscape 只写环境音与动作音，不写台词。
9. 画面风格与资产提示词：镜头描述按输入【画面风格】的统一锚句保持画风一致；assets 里 need_image 的 image_prompt 不要写画风词、画幅/比例/横竖屏/分辨率词（如 16:9 横构图、9:16 竖屏），也不要写“角色一致性/同一张脸/任何角度保持同一张脸/五官比例全片统一”这类系统统一处理的词。资产 image_prompt 严格按系统硬规则 13 分类型写：人物只写时代背景 + 东亚华夏人物静态外观（中国古代人物写明东亚华夏面孔、黑发黑眼；不写背景/光线/姿势/手持物/坐姿），道具只写道具本身（不写人物/手/台面/地面/布料/背景/光线/其他道具），场景只写时代与空镜环境（无人物）；negative 按硬规则 13 写。遇到尸体/尸身/无头/首级/断头/血迹/伤口等敏感资产，禁止写血腥写实细节，按硬规则 13 改成合规视觉替代（白布覆盖身形 / 封闭漆木长匣），名称与编号不变。系统生图时会自动套用纯白底/正面全身/空镜规范与对应画幅。
"""

MOCK_OUTLINE_TEXT = """《赤壁》
S01｜舌战群儒｜诸葛亮随鲁肃过江东，柴桑大堂上以三寸之舌驳倒张昭等主降派，坚定孙权抗曹之心，孙权拔剑斫案定盟。
S02｜蒋干盗书｜曹操谋士蒋干夜访周瑜叙旧，周瑜佯醉设局，诱蒋干盗走伪造的蔡瑁张允降书，曹操中计斩水军都督。
S03｜草船借箭｜周瑜限诸葛亮十日造十万支箭，诸葛亮立军令状只求三日；第三日凌晨大雾锁江，二十只草船逼近曹营擂鼓呐喊，曹操疑有伏兵令弓弩齐射，草船满载箭矢而归。
S04｜苦肉计与连环计｜黄盖与周瑜当众顶撞，周瑜怒而杖责，黄盖诈降曹操；庞统献连环计，曹军战船铁索连舟铺成旱地。
S05｜借东风｜冬至将至，周瑜忧虑风向吐血病倒，诸葛亮开方“欲破曹公，宜用火攻，万事俱备，只欠东风”，登七星坛作法，东南风骤起。
S06｜火烧赤壁｜黄盖率二十只火船直插曹军水寨，火借风势，铁索连环的船阵一片火海，曹操在张辽护卫下弃船登岸突围。
S07｜华容道｜曹操败走华容道，泥泞难行三次大笑诸葛亮无谋，关羽奉诸葛亮之命率兵拦截，曹操求情念旧义，关羽长叹一声放行。
建议成片时长：约 5 分钟
"""

MOCK_SCENE_SCRIPTS = {
    "S01": "鲁肃的船靠岸时，柴桑大堂已经吵成一团。张昭率先发难：曹操百万之众，将军凭什么挡？诸葛亮摇着羽扇慢悠悠开口：将军可知，投降之后，孙将军还能坐这把交椅吗？一句话把满堂主降派问得哑火。他步步紧逼，把投降的下场一层层剥开——不是安享富贵，是配给州郡、妻离子散。孙权在屏风后听完全程，起身拔剑，一剑斫去案角：再言降者，如同此案。盟约就此定下。诸葛亮与鲁肃对视一眼，转身出堂，江风扑面，大战的序章拉开。",
    "S02": "蒋干踌躇满志渡江而来，自以为能凭同窗之谊说降周瑜。周瑜在帐中大摆宴席，只叙旧情不谈军事，一杯接一杯把蒋干灌得晕头转向。夜里，周瑜佯装大醉，故意把一封“蔡瑁张允愿献曹丞相首级”的假书信留在案头，倒头酣睡，鼾声如雷。蒋干蹑手蹑脚摸黑翻帐，见到书信如获至宝，揣进怀里连夜溜回曹营。曹操看罢勃然大怒，不问真假，推出蔡瑁张允斩首示众。刀落之时，江东大营里，周瑜对着江面轻轻一笑。",
    "S03": "军令状立下，只给三天。前两天诸葛亮按兵不动，只向鲁肃借了二十只船、六百名军士、青布幔子和草人千个。第三日凌晨，大雾锁江，对面不见人。二十只草船用绳索连成一排，逼近曹军水寨，擂鼓呐喊。曹操闻报疑有伏兵，下令：雾大不可轻出，只准弓弩退敌。万箭齐发，箭雨钉进草人，船身渐渐吃满，诸葛亮令船队掉转另一面受箭。日高雾散，二十只船满载十余万支箭返航，军士齐呼谢丞相赐箭。周瑜听完鲁肃回报，沉默半晌：诸葛亮神机妙算，我不如他。",
    "S04": "黄盖夜里闯帐，当众顶撞周瑜，言必称曹军不可敌。周瑜勃然大怒，喝令推出杖责一百，打得皮开肉绽。当夜，黄盖的密信送进曹营：愿携粮船来降。曹操半信半疑，蒋干再次请命过江探虚实，又带回了庞统。庞统登船观阵，献上连环计：北军不习水战，把大小战船用铁环锁连，铺平如地，人马行走如履平川。曹操大喜采纳。铁索落扣的那一夜，江面上船阵连成一片旱地，也连成了一片等着火星的干柴。",
    "S05": "隆冬时节尽是西北风，周瑜看着江面突然大叫一声，口吐鲜血昏倒。诸葛亮入帐探病，提笔写下十六字：“欲破曹公，宜用火攻；万事俱备，只欠东风。”周瑜霍然坐起。诸葛亮请命登七星坛借风，沐浴斋戒三日。冬至子时，旗幡忽然转向，东南风大起，江面浊浪排空。周瑜按剑立于坛下，望着风向的转变，轻声说：“此人有夺天地造化之法，不能留。”丁奉徐盛领命追上七星坛时，诸葛亮已登上赵云接应的小船，笑称已借东风，告辞了。",
    "S06": "黄盖的二十只火船趁着东南风直插曹军水寨，船头泼油点火，火焰借着风势腾空而起。铁索连着的船阵解不开、逃不掉，火借风威，一夜之间烧穿百里连营，江面映得如同白昼，喊杀声与爆裂声混成一片。曹操在张辽护卫下弃船登岸，回望水寨已成火海，数十万大军一战崩塌。他收拢残部沿江岸向江陵方向突围，身后火光冲天，映红了他的披风。",
    "S07": "华容道上泥泞没膝，曹操三次在马上仰天大笑，笑诸葛亮无谋、周瑜少智，“若在此处伏兵一队，吾等束手矣。”笑声未落，炮声响处，关羽提青龙刀率五百校刀手拦住去路。曹军亡魂丧胆，曹操上前求情：望将军以昔日之义放行。关羽低头看到旧日恩义与军令状在眼前撕扯，长叹一声，侧马让出一条路。曹操率残部通过华容道，回望关羽，神色复杂。诸葛亮在帐中早已算定此局：曹操命不该绝，留他一命，天下大势才好继续。",
}

MOCK_ASSETS = {
    "characters": [
        {"code": "C01", "name": "诸葛亮", "status": "existing", "appears": "", "image_prompt": "", "negative": "",
         "notes": "沿用已确认设定图：鹤氅纶巾、手摇羽扇、面如冠玉，米黄宣纸底"},
        {"code": "C02", "name": "周瑜", "status": "need_image", "appears": "",
         "image_prompt": "工笔重彩国风角色设定图，传统工笔人物画质感，细而稳的墨线勾勒，平涂淡彩，矿物色设色，仿古米黄宣纸纹理背景，汉末儒将装束，绯色战袍外披银白软甲，束发玉冠，身姿挺拔英气，全身站立居中，9:16 竖版，无背景场景，无文字、无字幕、无水印。",
         "negative": "3D渲染，写实摄影，厚涂油画，高饱和荧光色，日系动漫，现代物件，血腥伤口，畸形手指，乱码文字，水印，logo，三视图拼贴。"},
        {"code": "C03", "name": "曹操", "status": "existing", "appears": "", "image_prompt": "", "negative": "",
         "notes": "沿用已有设定图：皂色披风、金冠长髯、目光锐利"},
    ],
    "props": [
        {"code": "P01", "name": "羽扇", "status": "existing", "appears": "", "image_prompt": "", "negative": "",
         "notes": "沿用已有道具图：白羽扇面、青玉扇柄"},
        {"code": "P02", "name": "假书信", "status": "need_image", "appears": "",
         "image_prompt": "淡彩水墨国风道具单体图，3:4 竖版，中性米色背景，一封摊开的汉简样式书信，麻绳封缄，字迹隐约，材质真实但保留手绘笔触，无文字可读、无水印。",
         "negative": "高饱和艳色，现代物件，塑料质感，乱码文字，水印，logo，低清晰度。"},
    ],
    "scenes": [
        {"code": "SC01", "name": "柴桑大堂", "status": "need_image", "appears": "",
         "image_prompt": "淡彩水墨国风空镜，青绿山水基调，宣纸肌理，低饱和青绿色，汉末议事大堂，梁柱林立、案几分列，晨光从大门斜入，9:16 竖屏，电影级自然光影，无人物主体，无文字、无字幕、无水印。",
         "negative": "高饱和艳色，现代物件，人物主体，塑料质感，乱码文字，水印，logo，低清晰度。"},
        {"code": "SC02", "name": "大雾江面", "status": "need_image", "appears": "",
         "image_prompt": "淡彩水墨国风空镜，青绿山水基调，宣纸肌理，低饱和青绿色，大雾弥漫的宽阔江面，远山剪影隐约，水汽氤氲，9:16 竖屏，电影级自然光影，无人物主体，无文字、无字幕、无水印。",
         "negative": "高饱和艳色，现代物件，人物主体，塑料质感，乱码文字，水印，logo，低清晰度。"},
        {"code": "SC03", "name": "七星坛", "status": "need_image", "appears": "",
         "image_prompt": "淡彩水墨国风空镜，青绿山水基调，宣纸肌理，低饱和青绿色，江畔高台七星坛，坛上旗幡林立，夜空星斗，9:16 竖屏，电影级自然光影，无人物主体，无文字、无字幕、无水印。",
         "negative": "高饱和艳色，现代物件，人物主体，塑料质感，乱码文字，水印，logo，低清晰度。"},
    ],
}

MOCK_SPEAKERS = [{"id": "S1", "name": "诸葛亮"}, {"id": "S2", "name": "周瑜"}]


def _mock_six_part(sc_name, a1, a2, dialogue=None, speaker=None, tail_from=None):
    """按技能规范拼一段保证能过校验的六段式 mock prompt。"""
    dlg_summary = ""
    dlg_line = ""
    if dialogue and speaker:
        dlg_summary = "对白：%s“%s”（%d字）。" % (speaker["name"], dialogue, _han_count(dialogue))
        dlg_line = "1.4s %s（%s）说道：<d>[Chinese] %s</d> " % (speaker["name"], speaker["id"], dialogue)
    tail_def, tail_ret = "", ""
    if tail_from:
        tail_def = ("<Subject 3>: <Picture 4> 中的上一镜结束帧，仅承接人物姿态、站位朝向、道具位置与光线时刻；"
                    "不复刻其景别、构图和虚化背景，场景空间、光色与布局以 <Picture 1> 为准。\n")
        tail_ret = ("<Subject 3> (贯穿 [Shot 1]): 仅承接上一镜尾帧的姿态、道具位置与光线时刻，"
                    "不沿用其景别与构图 from <Picture 4>.\n")
    return ("subject_definitions:\n"
            "<Scene 1>: <Picture 1> %s空镜，低饱和青绿基调，光影方向自画左。\n"
            "<Subject 1>: <Picture 2> %s全身基准，立于%s中。\n"
            "<Subject 2>: <Picture 3> %s特写基准。\n"
            + tail_def +
            "\nsummary:\n"
            "[reference generation] %s一场的核心交锋镜头。%s\n"
            "\nretention_analysis:\n"
            "<Scene 1> (贯穿 [Shot 1]): 场景结构与光影方向全程一致 fully_preserved from <Picture 1>.\n"
            "<Subject 1> (贯穿 [Shot 1]): %s外观特征不变 fully_preserved from <Picture 2>.\n"
            "<Subject 2> (贯穿 [Shot 1]): %s特征不变 fully_preserved from <Picture 3>.\n"
            + tail_ret +
            "\ndetailed_description:\n"
            "[Shot 1] 【开头状态】%s立于%s中段，面朝画右，%s在其手边或身侧。0.5s 镜头低角度缓慢推近。1.0s %s抬手做出动作，衣摆轻扬。"
            + dlg_line +
            "1.8s 对面%s做出回应动作，二人对峙。2.2s 镜头小幅横移保持两人（物）同框。2.7s %s收势站定，尘埃微起。3.2s 画面渐稳，对峙收尾。\n"
            "【物理反馈】衣摆随动作轻摆，地面微尘翻卷，器物反光随移动变化。\n"
            "【结束状态】%s立于原地，与%s对峙收尾，姿态安定。画面无字幕、无水印。\n"
            "\noverall_soundscape:\n"
            "环境风声、地面摩擦与器物轻响，无对白。\n"
            "\nnon_diegetic_music: N/A") % (
        sc_name, a1["name"], sc_name, a2["name"],
        a1["name"], dlg_summary,
        a1["name"], a2["name"],
        a1["name"], sc_name, a2["name"], a1["name"], a2["name"], a1["name"],
        a1["name"], a2["name"])


def mock_scene_storyboard(scene, assets, speakers):
    """mock：按场生成 2 镜（复用全局资产，保证能过校验）。"""
    s_id = scene.get("id") or "S01"
    idx = 0
    try:
        idx = int(_re.sub(r"\D", "", s_id) or 1) - 1
    except ValueError:
        pass
    sc_codes = [a["code"] for a in assets.get("scenes", [])]
    c_codes = [a["code"] for a in assets.get("characters", [])]
    p_codes = [a["code"] for a in assets.get("props", [])]
    amap = {}
    for g in ("characters", "props", "scenes"):
        for a in assets.get(g, []):
            amap[a["code"]] = a
    sc = amap.get(sc_codes[idx % len(sc_codes)] if sc_codes else "SC01",
                  {"code": "SC01", "name": "场景"})
    a1 = amap.get(c_codes[idx % len(c_codes)] if c_codes else "C01",
                  {"code": "C01", "name": "主角"})
    rest_c = [c for c in c_codes if c != a1["code"]]
    a2 = amap.get(rest_c[idx % len(rest_c)], None) if rest_c else None
    if a2 is None:
        a2 = amap.get(p_codes[idx % len(p_codes)] if p_codes else "P01",
                      {"code": "P01", "name": "道具"})
    spk = speakers[0] if speakers else {"id": "S1", "name": "主角"}
    has_dlg = (idx % 2 == 1)
    dlg = "此计，可破曹操。" if has_dlg else ""
    shots = [
        {"id": "SH01", "scene": s_id, "title": (scene.get("title") or "本场") + "·起势",
         "frames": 107,
         "refs": [{"slot": 1, "asset": sc["code"], "name": sc["name"], "reuse": True},
                  {"slot": 2, "asset": a1["code"], "name": a1["name"], "reuse": idx > 0},
                  {"slot": 3, "asset": a2["code"], "name": a2["name"], "reuse": idx > 0}],
         "dialogue": [],
         "prompt": _mock_six_part(sc["name"], a1, a2),
         "start_state": "承接上场结尾" if idx > 0 else "本场开场，%s立于%s中段" % (a1["name"], sc["name"]),
         "end_state": "%s立于原地，与%s对峙收尾" % (a1["name"], a2["name"])},
        {"id": "SH02", "scene": s_id, "title": (scene.get("title") or "本场") + "·收束",
         "frames": 124,
         "refs": [{"slot": 1, "asset": sc["code"], "name": sc["name"], "reuse": True},
                  {"slot": 2, "asset": a1["code"], "name": a1["name"], "reuse": True},
                  {"slot": 3, "asset": a2["code"], "name": a2["name"], "reuse": True},
                  {"slot": 4, "type": "prev_tail", "from_shot": "SH01", "asset": "TAIL_SH01",
                   "name": "上一镜结束帧", "reuse": False}],
         "dialogue": [{"speaker": spk["id"], "text": dlg}] if has_dlg else [],
         "prompt": _mock_six_part(sc["name"], a1, a2,
                                  dialogue=dlg if has_dlg else None,
                                  speaker=spk if has_dlg else None,
                                  tail_from="SH01"),
         "start_state": "承接上镜：" + ("%s立于原地，与%s对峙" % (a1["name"], a2["name"])),
         "end_state": "本场收束，钩子留给下一场"},
    ]
    return shots


def _parse_outline(text):
    """解析大纲文本 -> (标题, scenes[])。"""
    title = ""
    scenes = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = _re.match(r"^《(.+?)》", line)
        if m and not title:
            title = m.group(1).strip()[:80]
            continue
        m = _re.match(r"^(S\d{1,2})\s*[｜|]\s*(.+?)\s*[｜|]\s*(.+)$", line)
        if m:
            scenes.append({"id": m.group(1).upper(), "title": m.group(2).strip()[:40],
                           "gist": m.group(3).strip()[:300], "script": "", "confirmed": False,
                           "shots": [], "validation": {}, "generated": False})
    return title, scenes


def _global_shot_no(proj):
    mx = 0
    for sc in proj.get("scenes", []) if isinstance(proj.get("scenes"), list) else []:
        for s in sc.get("shots", []) if isinstance(sc, dict) and isinstance(sc.get("shots"), list) else []:
            m = _re.match(r"SH(\d+)", str(s.get("id") or ""))
            if m:
                mx = max(mx, int(m.group(1)))
    return mx


def _last_end_state(proj):
    for sc in reversed(proj.get("scenes", []) if isinstance(proj.get("scenes"), list) else []):
        if isinstance(sc, dict) and isinstance(sc.get("shots"), list):
            for s in reversed(sc["shots"]):
                if isinstance(s, dict) and s.get("end_state"):
                    return str(s["end_state"])
    return ""


def _merge_assets(assets, raw_assets, proj=None):
    """把 LLM 返回的资产合并进全局资产库（已有编号不动），返回新增编号列表。"""
    added = []
    raw = raw_assets if isinstance(raw_assets, dict) else {}
    for g in ("characters", "props", "scenes"):
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        have = {a.get("code") for a in arr if isinstance(a, dict)}
        for a in raw.get(g) if isinstance(raw.get(g), list) else []:
            if not isinstance(a, dict):
                continue
            code = _re.sub(r"\s+", "", str(a.get("code") or "")).upper()
            if not code or code in have:
                continue
            aname = str(a.get("name") or "").strip()[:40] or code
            arr.append({"code": code, "name": aname,
                        "status": _norm_status(a.get("status")), "appears": "",
                        "image_prompt": normalize_asset_prompt(a.get("image_prompt"), g, proj=proj, code=code, name=aname)[:2000],
                        "negative": str(a.get("negative") or "").strip()[:1000],
                        "notes": str(a.get("notes") or "").strip()[:400],
                        "images": [], "picked": ""})
            have.add(code)
            added.append(code)
        assets[g] = arr
    return added


def _merge_speakers(speakers, raw_speakers):
    added = []
    have = {s.get("id") for s in speakers if isinstance(s, dict)}
    for s in raw_speakers if isinstance(raw_speakers, list) else []:
        if not isinstance(s, dict):
            continue
        sid = _re.sub(r"\s+", "", str(s.get("id") or "")).upper()
        if not _re.fullmatch(r"S\d{1,2}", sid) or sid in have:
            continue
        speakers.append({"id": sid, "name": str(s.get("name") or "").strip()[:30] or sid})
        have.add(sid)
        added.append(sid)
    return added


def _is_prev_tail_ref(r) -> bool:
    if not isinstance(r, dict):
        return False
    if str(r.get("type") or "").strip().lower() == "prev_tail":
        return True
    return str(r.get("asset") or "").strip().upper().startswith("TAIL_")


def _renumber_scene_shots(raw_shots, start_no):
    items, mapping, n = [], {}, start_no
    for s in raw_shots:
        if not isinstance(s, dict):
            continue
        s = dict(s)
        old = _re.sub(r"\s+", "", str(s.get("id") or "")).upper()
        new = "SH%02d" % n
        if old:
            mapping[old] = new
        s["id"] = new
        items.append(s)
        n += 1
    # prev_tail 的 from_shot 是 LLM 写的本场局部镜号，重编号后映射为全局镜号
    for s in items:
        refs = s.get("refs")
        if not isinstance(refs, list):
            continue
        new_refs = []
        for r in refs:
            if not _is_prev_tail_ref(r):
                new_refs.append(r)
                continue
            r2 = dict(r)
            r2["type"] = "prev_tail"
            old = _re.sub(r"\s+", "", str(r2.get("from_shot") or "")).upper()
            if not old:
                am = _re.match(r"^TAIL[_-]?(SH\d+)$", str(r2.get("asset") or "").upper())
                old = am.group(1) if am else ""
            if old in mapping:
                r2["from_shot"] = mapping[old]
            elif old:
                r2["from_shot"] = old
            r2["asset"] = "TAIL_" + (r2.get("from_shot") or "")
            r2["name"] = "上一镜结束帧"
            new_refs.append(r2)
        s["refs"] = new_refs
    return items, n


def _build_scene_storyboard(proj, scene, raw):
    """按场生成分镜：重编号 -> 合并资产/说话人 -> 结构校验 -> 渲染复检。"""
    if not isinstance(raw, dict):
        raise ValueError("输出不是 JSON 对象")
    shots_raw = raw.get("shots")
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("shots 缺失或为空")
    assets = proj.setdefault("assets", {})
    if not isinstance(assets, dict):
        assets = proj["assets"] = {}
    speakers = proj.setdefault("speakers", [])
    if not isinstance(speakers, list):
        speakers = proj["speakers"] = []
    added_assets = _merge_assets(assets, raw.get("assets"), proj)
    added_speakers = _merge_speakers(speakers, raw.get("speakers"))
    start = _global_shot_no(proj) + 1
    renumbered, _next = _renumber_scene_shots(shots_raw, start)
    view = {"title": proj.get("title") or "未命名", "speakers": speakers,
            "assets": {g: (assets.get(g) if isinstance(assets.get(g), list) else [])
                       for g in ("characters", "props", "scenes")},
            "shots": renumbered}
    clean, validation = _build_storyboard_project(view, proj)
    validation["added_assets"] = added_assets
    validation["added_speakers"] = added_speakers
    validation["validator_ok"], _rep = _validate_rendered_md(_render_storyboard_md(clean))
    return clean["shots"], validation


def llm_cfg(cfg: dict) -> dict:
    c = cfg.get("llm")
    if not isinstance(c, dict):
        c = {}
    p = c.get("provider") if c.get("provider") in LLM_PRESETS else "sensenova"
    preset = LLM_PRESETS[p]
    out = {
        "provider": p,
        "base_url": str(c.get("base_url") or preset["base_url"]).strip().rstrip("/"),
        "model": str(c.get("model") or preset["model"]).strip(),
        "api_key": str(c.get("api_key") or ""),
        "temperature": c.get("temperature", 0.8),
        "reasoning_effort": c.get("reasoning_effort") if c.get("reasoning_effort") in LLM_EFFORTS else "low",
    }
    try:
        out["temperature"] = min(2.0, max(0.0, float(out["temperature"])))
    except (TypeError, ValueError):
        out["temperature"] = 0.8
    if p == "sensenova":
        # sensenova-6.9-flash 的 temperature 合法区间是 [0,1]
        out["temperature"] = min(1.0, out["temperature"])
    cfg["llm"] = out
    return out


# ---------- 画面风格库（内置风格卡，参考 E:\动态漫\knowledge\style_cards.yaml） ----------
STYLE_FAMILY_LABELS = {"realistic": "真人实拍", "anime": "二次元 · 插画 · 定格", "3d": "三维 CG"}
STYLE_GROUP_LABELS = {
    "live_action": "真人实拍", "cg3d": "三维 CG", "chinese_ink": "国风 / 水墨",
    "illustration": "插画 / 漫画", "animation": "二维动画", "stop_motion": "定格动画",
}
STYLE_CONSISTENCY = {
    "realistic": "；角色一致性：五官比例、发型、肤色、体型与服装材质全片同一标准，同一角色任何角度都保持同一张脸",
    "3d": "；三维角色一致性：模型比例、服装分件、材质粗糙度与毛发方向全片固定，同一角色任何角度都保持同一张脸",
    "anime": "；二维角色一致性：线稿粗细、色指定、阴影分层规则全片统一，同一角色任何角度都保持同一张脸",
}
_STYLE_CACHE = {"mtime": 0.0, "data": None}


def load_style_cards() -> dict:
    global _STYLE_CACHE
    try:
        mt = os.path.getmtime(STYLE_CARDS_PATH)
    except OSError:
        mt = 0.0
    if _STYLE_CACHE["data"] is not None and _STYLE_CACHE["mtime"] == mt:
        return _STYLE_CACHE["data"]
    cards = []
    default = DEFAULT_STYLE_ID
    try:
        with open(STYLE_CARDS_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
        default = str(raw.get("default") or DEFAULT_STYLE_ID)
        for s in raw.get("styles") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            if str(s.get("status") or "active") != "active":
                continue
            cards.append({
                "id": str(s.get("id")), "label": str(s.get("label") or s.get("id")),
                "family": str(s.get("family") or ""), "group": str(s.get("group") or ""),
                "anchor": str(s.get("anchor") or ""), "negative": str(s.get("negative") or ""),
            })
    except (OSError, ValueError):
        cards = []
    data = {"default": default, "styles": cards}
    _STYLE_CACHE = {"mtime": mt, "data": data}
    return data


def default_style_id() -> str:
    d = load_style_cards()
    ids = [c["id"] for c in d["styles"]]
    return d["default"] if d["default"] in ids else (ids[0] if ids else DEFAULT_STYLE_ID)


def style_card(sid: str):
    for c in load_style_cards()["styles"]:
        if c["id"] == sid:
            return c
    return None


def style_full_anchor(card: dict) -> str:
    a = str((card or {}).get("anchor") or "").strip()
    suf = STYLE_CONSISTENCY.get(str((card or {}).get("family") or ""), "")
    if a and suf and "角色一致性" not in a:
        a += suf
    return a


# 只属于人物的风格分句：生成场景/道具资产图时要去掉，避免空镜里冒出“同一张脸/皮肤毛孔”
_CHAR_ONLY_CLAUSE_RE = re.compile(
    r"角色一致性|同一张脸|任何角度|五官比例|角色|人物|皮肤|肤色|妆面|毛孔|绒毛|血色|五官|面部|脸部|脸|发型|眼神|表情|体型|双人|单人|群像|身姿|服饰|服装")
_NO_CHAR_KEEP_RE = re.compile(r"无人物|无人|没有人物|不出现.*人物|空镜")

# 人物/道具参考图是纯白底：风格锚句里与背景、光线、镜头构图、调色、场景氛围有关的分句要剔除；
# 只保留画风本体（笔触/线稿/材质/渲染/着色方式），再由系统统一追加纯白底棚拍指令。
_ASSET_NO_FRAME_CLAUSE_RE = re.compile(
    r"构图|取景|镜头|景深|视角|机位|仰拍|俯拍|平拍|远景|全景|中景|近景|特写|景别|"
    r"背景|前景|留白|三分线|画面|透视|展开|"
    r"布光|侧光|逆光|顶光|顺光|自然光|灯光|光源|光线|光照|照明|光影|阴影|投影|明暗|曝光|暗角|光斑|体积光|光束|"
    r"火光|暖灯|荧光灯|背光|发光|光效|仪表光|"
    r"体积雾|雾气|薄雾|烟雾|山雾|尘土|浮动|流动|风吹|"
    r"场景|建筑|街|城市|都市|空间|棚拍|低照度|照度|主光|补光|轮廓光|硬光|柔光|反射|霓虹|"
    r"天空|云层|植被|田园|小镇|压迫感|驾驶舱|推进器|运动模糊|动态线|"
    r"动作|晃动|手持摄影机|白平衡|颗粒|氛围|暧昧|疏离")
_ASSET_COLOR_CLAUSE_RE = re.compile(
    r"调色|色调|低饱和|配色|色彩|颜色|主调|色对比|色板|主色|点染|暗部|亮部|高饱和|饱和度|对比|为主|光比|柔和光|"
    r"洋红|青绿|青蓝|粉金|粉紫|奶油|米白|浅杏|雾蓝|暖金|墨绿|黛青|绛红|赭石|米黄|冷白|冷蓝|警示橙")
_PROP_STYLE_EXTRA_RE = re.compile(r"兵器|盔甲")


def _asset_anchor_bad(c: str, group: str) -> bool:
    if _ASSET_NO_FRAME_CLAUSE_RE.search(c) or _ASSET_COLOR_CLAUSE_RE.search(c):
        return True
    if group == "props":
        if _CHAR_ONLY_CLAUSE_RE.search(c) or _PROP_STYLE_EXTRA_RE.search(c):
            return True
    if group == "characters" and re.search(r"道具为|道具", c):
        return True
    return False


def style_anchor_for_asset(card: dict, group: str = "characters") -> str:
    """资产用风格锚句：
    - 场景：保留环境/光线/构图风格，只剔除只属于人物的分句；
    - 人物/道具：只保留画风本体与材质/笔触，剔除背景/光线/构图/调色/场景/道具等会污染纯白底参考图的词。"""
    base = str((card or {}).get("anchor") or "").strip()
    if not base:
        return ""
    segs = []
    first_done = False
    for seg in re.split(r"[；;]", base):
        kept = []
        for clause in re.split(r"[，,]", seg):
            c = clause.strip()
            if not c:
                continue
            if group == "scenes":
                if _NO_CHAR_KEEP_RE.search(c) or not _CHAR_ONLY_CLAUSE_RE.search(c):
                    kept.append(c)
                continue
            if not first_done:
                first_done = True
                m = re.match(r"^([^：:]+)[：:](.+)$", c)
                if m:
                    title, desc = m.group(1).strip(), m.group(2).strip()
                    if desc and not _asset_anchor_bad(desc, group):
                        kept.append(title + "：" + desc)
                    else:
                        kept.append(title)
                    continue
            if _asset_anchor_bad(c, group):
                continue
            kept.append(c)
        if kept:
            segs.append("，".join(kept))
    anchor = "；".join(segs)
    if group == "scenes":
        anchor = re.sub(r"写实真人", "写实", anchor)
        anchor = re.sub(r"真人(?=电影|剧|实拍)", "", anchor)
    return anchor


def asset_group_for_code(code: str) -> str:
    c = str(code or "").strip().upper()
    if c.startswith("SC"):
        return "scenes"
    if c.startswith("P"):
        return "props"
    return "characters"


ASSET_ASPECT_TEXT = {"characters": "9:16 竖构图", "props": "3:4 竖构图", "scenes": "9:16 竖构图"}
ASSET_ASPECT_INFO = {
    "characters": {"aspect": "9:16", "size": "768x1344"},
    "props": {"aspect": "3:4", "size": "896x1152"},
    "scenes": {"aspect": "9:16", "size": "768x1344"},
}


def asset_aspect_info(proj, group: str) -> dict:
    """人物/道具保持竖版参考图；场景空镜跟随项目画幅，便于宽屏/方屏项目使用。"""
    if group == "scenes":
        pi = project_aspect_info(proj)
        return {"aspect": pi["aspect"], "size": pi["scene_size"]}
    return ASSET_ASPECT_INFO.get(group) or ASSET_ASPECT_INFO["characters"]


def asset_aspect_text(proj, group: str) -> str:
    if group == "scenes":
        return project_aspect_info(proj)["scene_aspect"]
    return ASSET_ASPECT_TEXT.get(group, "9:16 竖构图")

# 画幅/比例/横竖屏 说明词：LLM 或旧数据写的可能与实际出图尺寸冲突，统一剥掉后按资产类型追加
_ASPECT_PHRASE_RE = re.compile(
    r"(?:(?<!\d)\d{1,2}\s*[:：]\s*\d{1,2}(?!\d)|横构图|竖构图|横屏|竖屏|横版|竖版|横画幅|竖画幅|宽银幕|横图|竖图|画幅比例|画幅)")
_CHAR_CONSISTENCY_TEXT_RE = re.compile(r"[；;，,\s]*(?:三维|二维)?角色一致性[:：][^。；;\n]*[。]?")
_CHAR_SAME_FACE_TEXT_RE = re.compile(r"[；;，,\s]*同一角色任何角度都保持同一张脸[。]?")

# 人物/道具/场景的统一出图规范（最终提示词和整理后的 image_prompt 都会带上）
ASSET_CHAR_CN_PREFIX = "中国古代人物，东亚华夏面孔，黑发黑眼，自然东亚肤色"
_CN_SETTING_RE = re.compile(
    r"战国|先秦|秦朝|秦末|秦汉|秦王|西汉|东汉|汉末|汉朝|三国|魏晋|南北朝|隋朝|唐朝|宋朝|元朝|明朝|清朝|民国|"
    r"古代|古装|朝服|官服|深衣|汉服|燕国|秦国|楚国|赵国|齐国|魏国|韩国|太子|皇帝|中国|华夏|中原|荆轲|秦始皇")
_CHAR_GROUP_RE = re.compile(r"群像|一队|一列|多名|数名|十余名|八名|几名|众人|群臣|百姓|人群")


def _is_cn_setting(proj, text: str = "") -> bool:
    blob = " ".join([
        str((proj or {}).get("theme") or "") if isinstance(proj, dict) else "",
        str((proj or {}).get("name") or "") if isinstance(proj, dict) else "",
        str((proj or {}).get("title") or "") if isinstance(proj, dict) else "",
        str(text or ""),
    ])
    return bool(_CN_SETTING_RE.search(blob))


def _is_group_character(core: str, name: str = "") -> bool:
    return bool(_CHAR_GROUP_RE.search("%s %s" % (name or "", core or "")))


# ===== 敏感资产合规替代（尸体/尸身/首级等会被出图模型审核拒绝，或 LLM 直接留空） =====
# 出图时绝不写血腥/尸体/断头字眼，改用安全的视觉替代：
#   - 遗体/尸身 → 素白麻布完整覆盖的平卧身形（头部位置全部遮盖、只见衣摆与布靴）
#   - 首级/断头 → 封闭的深色漆木长匣（史书里的“函封”，白布包裹、麻绳捆扎）
_SENSITIVE_HEAD_NAME_RE = re.compile(r"首级|头颅|人头|断头|斩首|砍头|人头匣|函首")
_SENSITIVE_BODY_NAME_RE = re.compile(r"尸身|尸体|尸首|死尸|遗骸|遗体|无头尸|无头")
_GORE_TEXT_RE = re.compile(
    r"无头|断头|断口|断颈|颈部断|尸身|尸体|尸首|死尸|遗体|遗骸|首级|头颅|人头|"
    r"血腥|血迹|血污|鲜血|血液|血肉|带血|沾血|伤口|创口|断面|内脏|残肢|残躯|斩首|砍头|割喉|剖开")
_SAFE_PROXY_CORE = {
    "covered_body": "素白麻布完整覆盖的平卧身形，头部位置完全遮盖，只露出深褐色旧战袍下摆与黑色布靴，布面平整干净，无人物面部、无裸露皮肤",
    "head_box": "一只封闭的深色漆木长匣，匣盖严合，匣身用素白麻布包裹并以麻绳十字捆扎，木纹清晰，漆面旧化，无人物",
}
_SAFE_PROXY_DIRECTIVE = {
    "covered_body": "合规概念示意图：平卧在纯白无缝背景上的白布覆盖身形，全身完整入画，无人物面部、无裸露皮肤、无场景、无其他人物，画面整洁干净，柔和均匀棚拍光，无文字无水印",
    "head_box": "合规道具示意图：木匣完整居中展示，纯白无缝背景，无人物、无手、无其他道具、无台面布景，柔和均匀棚拍光，画面干净，无文字无水印",
}


def sensitive_asset_proxy_kind(name: str = "", prompt: str = "") -> str:
    """命中敏感资产时返回合规替代类型：covered_body / head_box；否则空字符串。"""
    n = str(name or "")
    if _SENSITIVE_HEAD_NAME_RE.search(n):
        return "head_box"
    if _SENSITIVE_BODY_NAME_RE.search(n):
        return "covered_body"
    p = str(prompt or "")
    if re.search(r"尸身|尸体|尸首|死尸|遗骸|无头", p):
        if _SENSITIVE_HEAD_NAME_RE.search(p) and not re.search(r"尸身|尸体|遗体", p):
            return "head_box"
        return "covered_body"
    return ""


def proxy_style_anchor(proj, group: str = "characters") -> str:
    """合规替代图只保留画风本身（写实/水墨等），剔掉皮肤/布光/镜头/构图等会干扰的词。"""
    try:
        anchor = resolve_project_style(proj, group).get("anchor") or ""
    except Exception:
        anchor = ""
    keep = []
    for c in re.split(r"[；;，,\n]+", str(anchor or "")):
        c = c.strip()
        if not c:
            continue
        if re.search(r"皮肤|毛孔|绒毛|血色|妆容|妆面|五官|发型|发丝|服装|衣料|布料|皮革|金属|人物|角色|人脸|"
                     r"镜头|景深|构图|三分线|布光|轮廓光|光源|光线|光照|调色|青橙|阴影|高光|反光|日光", c):
            continue
        if c not in keep:
            keep.append(c)
        if len(keep) >= 2:
            break
    if not keep and str((proj or {}).get("style") or "") == "real":
        keep = ["写实电影质感"]
    return "，".join(keep)


def asset_directive_text(group: str, core: str = "", name: str = "", proxy_kind: str = "") -> str:
    kind = proxy_kind or sensitive_asset_proxy_kind(name, core)
    if kind in _SAFE_PROXY_DIRECTIVE:
        return _SAFE_PROXY_DIRECTIVE[kind]
    if group == "characters":
        if _is_group_character(core, name):
            return ("角色群像定妆照：多人并排正面全身站立，队列整齐，正面平视镜头，每个人头顶到脚底完整入画，"
                    "纯白无缝背景，无场景、无道具、无其他人物，柔和均匀棚拍光，画面干净，无文字无水印")
        return ("角色定妆照：正面全身站立，双臂自然下垂，平视镜头，头顶到脚底完整入画，"
                "纯白无缝背景，无场景、无道具、无其他人物，柔和均匀棚拍光，画面干净，无文字无水印")
    if group == "props":
        return ("道具单体图：完整居中展示，纯白无缝背景，无人物、无手、无其他道具、无台面布景，"
                "柔和均匀棚拍光，画面干净，无文字无水印")
    return "场景空镜：无人物、无文字、无水印"


# 旧提示词里常见“从场景分镜里摘出来”的污染分句：背景/姿势/手持动作/光线/镜头/影调，整理时整句剔除
_CHAR_DROP_CLAUSE_RE = re.compile(
    r"背景|场景|环境|室内|室外|庭院|酒肆|街巷|街头|人群|远处|虚化|石阶|青石|青砖|地面|土坡|枯草|"
    r"墙面|窗户|窗外|木门|院门|房门|门框|门口|门廊|廊柱|建筑|天空|河面|殿内|"
    r"坐在|盘坐|侧坐|坐姿|坐于|跪坐|跪|蹲|躺|卧|站姿|站立|站在|立于|位于|分列|半身|侧身|身体|前倾|小跑|奔跑|行走|骑马|"
    r"双手|右手|左手|手指|指节|手背|手掌|手持|握|攥|捧|按|托|端着|端在|持剑|持刀|持着|膝上|横置|横放|横于|"
    r"目光低垂|低头|抬头|仰头|张口|呼喊|侧后|背对|回头|前扑|后退|姿态|被风吹|风吹乱|"
    r"顶光|侧光|逆光|顺光|布光|补光|轮廓光|自然光|光线|光照|光源|照亮|灯光|日光|晨光|暮光|阳光|天光|烛光|冷光|光下|泛冷光|光影|阴影|投影|高光|反光|"
    r"浅景深|景深|广角|镜头|构图|三分线|视角|机位|写实|电影质感|微距质感|细节清晰|"
    r"纯白背景|纯白底|纯灰背景|中性灰背景|灰色背景|无人物|空镜|"
    r"角色一致性|同一张脸|任何角度|五官比例|全身正面|正面全身|全身照|正面照|半身照|半身像|全身像|三视图|多视图|拼图|"
    r"中国古代人物|中国古人|东亚华夏|华夏面孔|东亚面孔|中国古人相貌|黑发黑眼|自然东亚肤色|双臂自然下垂|平视镜头|全身完整入画|"
    r"纯白无缝|无场景|无道具|无其他人物|柔和均匀棚拍光|棚拍光|角色定妆照|角色群像定妆照|道具单体图|正面站立|头顶到脚底|"
    r"完整入画|无手|无其他道具|无台面布景|画面干净|无文字|无水印|多人并排|队列整齐|完整居中|"
    r"皮肤偏白|肤色偏白|白皙|金发|卷发|蓝眼|绿眼|高鼻深目|络腮胡|欧美|西方面孔|外国人|混血|"
    r"高清|超清")
_PROP_DROP_CLAUSE_RE = re.compile(
    r"背景|场景|环境|室内|室外|地面|青砖|青石|石阶|台面|桌面|案上|桌上|麻布上|麻布背景|布上|远处|虚化|"
    r"人物|角色|手指|双手|右手|左手|一只手|手中|手持|手拿|被手|指节|握|攥|捧|拿|端着|端在|托|按|摆|横置|横放|横于|"
    r"放在|置于|平放|歪倒|侧卧|倒卧|斜靠|停于|"
    r"残留|浸湿|水痕|酒液|液体|血迹|旁边|散落|周围|旁置|"
    r"顶光|侧光|逆光|顺光|布光|补光|轮廓光|自然光|光线|光照|光源|照亮|灯光|日光|晨光|暮光|阳光|天光|烛光|冷光|光下|柔和光|光影|阴影|投影|短影|投下|高光|反光|"
    r"浅景深|景深|广角|镜头|构图|视角|机位|俯视|写实|电影质感|细节清晰|纯白背景|纯白底|纯灰背景|中性灰背景|灰色背景|无人物|空镜|"
    r"角色一致性|同一张脸|任何角度|全身|半身|正面照|正面图|正面视图|特写|"
    r"中国古代人物|中国古人|东亚华夏|华夏面孔|黑发黑眼|自然东亚肤色|"
    r"单体道具|完整居中|纯白无缝|无手|无其他道具|无台面布景|柔和均匀棚拍光|棚拍光|无其他人物|无场景|无道具|"
    r"角色定妆照|道具单体图|正面站立|头顶到脚底|完整入画|画面干净|无文字|无水印|多人并排|队列整齐|"
    r"泥土地|车辙|碎石|案后|夯土高台|冷调|高清|超清")
_CHAR_CUT_MARKERS = re.compile(r"(?:分列|站在|坐在|盘坐|侧坐|跪坐|端坐|立于|位于|列成|排成|停在|坐于)")
_PROP_CUT_MARKERS = re.compile(r"(?:停在|停于|放在|置于|横置|横放|斜靠|平放|倒卧|侧卧)")
_SCENE_STYLE_ONLY_RE = re.compile(
    r"无人物|无字幕|无文字|无水印|写实(?:电影)?质感|电影质感|微距质感|细节清晰|高清|超清|8k|4k|广角|空镜|无人", re.I)


def strip_aspect_phrases(text: str) -> str:
    """去掉提示词里的画幅/比例/横竖屏说明（如 16:9 横构图、9:16 竖屏），统一由系统按资产类型追加。"""
    s = str(text or "").strip()
    if not s:
        return ""
    kept = []
    for clause in re.split(r"[，,；;。\n]+", s):
        c = clause.strip()
        if not c:
            continue
        if _ASPECT_PHRASE_RE.search(c):
            rest = _ASPECT_PHRASE_RE.sub("", c)
            rest = re.sub(r"^[的、\s]+|[的、\s]+$", "", rest).strip()
            if not rest or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", rest):
                continue
            if re.fullmatch(r"(?:画面|画幅|比例|构图|横|竖|版|屏|图)+", rest):
                continue
            kept.append(rest)
            continue
        kept.append(c)
    return "，".join(kept).strip("，")


def _strip_consistency_text(text: str) -> str:
    p = _CHAR_CONSISTENCY_TEXT_RE.sub("", str(text or ""))
    p = _CHAR_SAME_FACE_TEXT_RE.sub("", p)
    return p.strip()


def sanitize_asset_core(prompt: str, group: str) -> str:
    """把资产描述清洗成纯内容核心（不含画风/画幅/背景/姿势/镜头/纯白底指令等）。"""
    p = str(prompt or "").strip()
    if not p:
        return ""
    kept = []
    for clause in re.split(r"[，,；;。\n]+", p):
        c = clause.strip()
        if not c:
            continue
        c2 = _ASPECT_PHRASE_RE.sub("", c).strip(" 的、，；;")
        if not c2:
            continue
        if _GORE_TEXT_RE.search(c2):
            continue
        if group == "characters":
            if re.fullmatch(r"(?:全身|全身体|全身照|正面|正面照|半身|半身照)", c2):
                continue
            if _CHAR_DROP_CLAUSE_RE.search(c2):
                m = _CHAR_CUT_MARKERS.search(c2)
                if m:
                    pre = c2[:m.start()].strip("，,、 ")
                    if len(pre) >= 4 and not _CHAR_DROP_CLAUSE_RE.search(pre):
                        kept.append(pre)
                continue
            kept.append(c2)
        elif group == "props":
            if re.fullmatch(r"(?:全身|全身照|半身|半身照|正面|正面照|特写)", c2):
                continue
            if _PROP_DROP_CLAUSE_RE.search(c2):
                m = _PROP_CUT_MARKERS.search(c2)
                if m:
                    pre = c2[:m.start()].strip("，,、 ")
                    if len(pre) >= 4 and not _PROP_DROP_CLAUSE_RE.search(pre):
                        kept.append(pre)
                continue
            kept.append(c2)
        else:
            rest = _SCENE_STYLE_ONLY_RE.sub("", c2)
            rest = re.sub(r"[\s：:，,、；;。]+", "", rest)
            if not rest or rest == "场景":
                continue
            kept.append(c2)
    return "，".join(kept).strip("，")


def _asset_name_for_code(proj, code: str) -> str:
    code = str(code or "").strip().upper()
    ad = (proj or {}).get("assets") if isinstance(proj, dict) else {}
    if isinstance(ad, dict):
        for g in ("characters", "props", "scenes"):
            for a in (ad.get(g) or []):
                if isinstance(a, dict) and str(a.get("code") or "").upper() == code:
                    return str(a.get("name") or "")
    return ""


def _strip_style_anchor_text(p: str, proj, group: str) -> str:
    p = str(p or "").strip()
    if not p:
        return ""
    card = style_card(str(((proj or {}).get("style") if isinstance(proj, dict) else "") or "").strip()) \
        or style_card(default_style_id())
    anchors = []
    if card:
        anchors.extend([style_full_anchor(card), str(card.get("anchor") or "")])
    try:
        anchors.append(resolve_project_style(proj, group).get("anchor") or "")
    except Exception:
        pass
    for cand in sorted({a.strip() for a in anchors if a and a.strip()}, key=len, reverse=True):
        if cand in p:
            p = p.replace(cand, "", 1).strip()
        elif len(cand) > 28 and cand[:28] in p:
            p = "\n".join(ln for ln in p.splitlines() if cand[:28] not in ln).strip()
    return p.strip(" \n，,；;")


def normalize_asset_prompt(prompt: str, group: str, proj=None, code: str = "", name: str = "") -> str:
    """整理资产 image_prompt：清洗成纯内容（人物只留时代/人物外观，道具只留道具，场景只留空镜），
    再按资产类型追加正面全身/纯白底/空镜指令与正确画幅。幂等。"""
    p = str(prompt or "").strip()
    kind = sensitive_asset_proxy_kind(name, p)
    if kind:
        # 尸体/尸身/首级等敏感资产：强制改用合规视觉替代，忽略模型可能写出的血腥描述或空提示词
        core = _SAFE_PROXY_CORE[kind]
        return "，".join([core, _SAFE_PROXY_DIRECTIVE[kind],
                          asset_aspect_text(proj, group)])
    if not p:
        return ""
    if proj is not None:
        p = _strip_style_anchor_text(p, proj, group)
    p = _strip_consistency_text(p)
    p = strip_aspect_phrases(p)
    core = sanitize_asset_core(p, group)
    if not core:
        return ""
    parts = []
    if group == "characters" and _is_cn_setting(proj, core):
        parts.append(ASSET_CHAR_CN_PREFIX)
    parts.append(core)
    parts.append(asset_directive_text(group, core, name, proxy_kind=kind))
    parts.append(asset_aspect_text(proj, group))
    return "，".join(parts)


def compose_asset_prompt(prompt: str, proj, code: str) -> str:
    """生成资产图最终提示词：资产专用风格锚句 + 清洗后的纯内容 + 正面全身/纯白底/空镜指令 + 画幅。
    人物/道具纯白底、人物正面全身、场景空镜；支持重复调用（幂等）。"""
    group = asset_group_for_code(code)
    name = _asset_name_for_code(proj, code)
    p = str(prompt or "").strip()
    kind = sensitive_asset_proxy_kind(name, p)
    if kind:
        core = _SAFE_PROXY_CORE[kind]
        parts = []
        anchor = proxy_style_anchor(proj, group)
        if anchor:
            parts.append(anchor)
        parts.append(core)
        parts.append(_SAFE_PROXY_DIRECTIVE[kind])
        parts.append(asset_aspect_text(proj, group))
        return "\n".join(parts)
    p = _strip_style_anchor_text(p, proj, group)
    p = _strip_consistency_text(p)
    p = strip_aspect_phrases(p)
    core = sanitize_asset_core(p, group)
    if not core:
        return ""
    anchor = resolve_project_style(proj, group).get("anchor") or ""
    if group == "characters" and _is_cn_setting(proj, core):
        core = ASSET_CHAR_CN_PREFIX + "，" + core
    parts = []
    if anchor:
        parts.append(anchor)
    parts.append(core)
    parts.append(asset_directive_text(group, core, name, proxy_kind=kind))
    parts.append(asset_aspect_text(proj, group))
    return "\n".join(parts)


def styles_payload() -> dict:
    d = load_style_cards()
    items = []
    for c in d["styles"]:
        it = dict(c)
        it["family_label"] = STYLE_FAMILY_LABELS.get(c["family"], c["family"])
        it["group_label"] = STYLE_GROUP_LABELS.get(c["group"], c["group"])
        items.append(it)
    return {"ok": True, "default": default_style_id(), "families": STYLE_FAMILY_LABELS,
            "groups": STYLE_GROUP_LABELS, "styles": items}


def resolve_project_style(proj, asset_group: str = "") -> dict:
    sid = str(((proj or {}).get("style") if isinstance(proj, dict) else "") or "").strip()
    card = style_card(sid) or style_card(default_style_id())
    if not card:
        return {"id": DEFAULT_STYLE_ID, "label": "写实真人", "family": "realistic", "group": "live_action", "anchor": ""}
    anchor = style_anchor_for_asset(card, asset_group) if asset_group in ("characters", "props", "scenes") else style_full_anchor(card)
    return {"id": card["id"], "label": card["label"], "family": card["family"], "group": card["group"],
            "anchor": anchor}


def prepend_style(prompt: str, proj) -> str:
    """把项目风格的锚句放在生图提示词最前面（已有锚句不重复加）。"""
    p = str(prompt or "").strip()
    anchor = resolve_project_style(proj).get("anchor") or ""
    if not anchor:
        return p
    if anchor[:28] and anchor[:28] in p:
        return p
    return (anchor + "\n" + p) if p else anchor


def _empty_story_project(pid="", name=""):
    now = int(time.time())
    return {"id": pid, "name": name or "未命名项目", "theme": "", "outline": "", "title": "",
            "style": default_style_id(), "aspect": DEFAULT_PROJECT_ASPECT,
            "scenes": [], "speakers": [], "assets": {}, "shot_media": {},
            "created_at": now, "updated_at": 0}


def _valid_project_id(pid):
    return bool(pid and _re.match(PROJECT_ID_RE, str(pid)))


def _project_dir(pid):
    return os.path.join(PROJECTS_DIR, pid)


def _project_path(pid):
    return os.path.join(_project_dir(pid), "project.json")


def _read_project_raw(pid):
    if not _valid_project_id(pid):
        return None
    try:
        with open(_project_path(pid), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _project_summary(pid, raw=None):
    d = raw if isinstance(raw, dict) else (_read_project_raw(pid) or {})
    scenes = d.get("scenes") if isinstance(d.get("scenes"), list) else []
    shots = 0
    for sc in scenes:
        if isinstance(sc, dict) and isinstance(sc.get("shots"), list):
            shots += len(sc["shots"])
    assets = d.get("assets") if isinstance(d.get("assets"), dict) else {}
    n_assets = 0
    for g in ("characters", "props", "scenes"):
        if isinstance(assets.get(g), list):
            n_assets += len(assets[g])
    name = (str(d.get("name") or "").strip() or str(d.get("title") or "").strip()
            or str(d.get("theme") or "").strip()[:24] or "未命名项目")
    st = resolve_project_style(d)
    asp = project_aspect_info(d)
    return {"id": pid, "name": name, "title": str(d.get("title") or ""),
            "theme": str(d.get("theme") or ""), "scenes": len(scenes), "shots": shots,
            "assets": n_assets, "style": st["id"], "style_label": st["label"],
            "aspect": asp["aspect"], "aspect_label": asp["label"],
            "created_at": d.get("created_at") or 0,
            "updated_at": d.get("updated_at") or 0}


def list_projects():
    items = []
    try:
        names = os.listdir(PROJECTS_DIR)
    except OSError:
        names = []
    for pid in names:
        if _valid_project_id(pid) and os.path.isfile(_project_path(pid)):
            items.append(_project_summary(pid))
    items.sort(key=lambda x: (x.get("updated_at") or 0, x.get("created_at") or 0), reverse=True)
    return items


def _read_active_project_id():
    try:
        with open(PROJECTS_ACTIVE_PATH, "r", encoding="utf-8") as f:
            return str((json.load(f) or {}).get("id") or "")
    except (OSError, ValueError, AttributeError, TypeError):
        return ""


def _write_active_project(pid):
    try:
        os.makedirs(PROJECTS_DIR, exist_ok=True)
        tmp = PROJECTS_ACTIVE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": pid}, f)
        os.replace(tmp, PROJECTS_ACTIVE_PATH)
    except OSError:
        pass


def create_project(name="", theme="", style="", aspect=""):
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    pid = "p%d_%s" % (int(time.time()), os.urandom(2).hex())
    proj = _empty_story_project(pid, (name or "").strip()[:60] or "未命名项目")
    proj["theme"] = str(theme or "")
    sid = str(style or "").strip()
    proj["style"] = sid if style_card(sid) else default_style_id()
    proj["aspect"] = normalize_project_aspect(aspect)
    proj["created_at"] = int(time.time())
    save_story_project(proj, pid)
    return proj


def active_project_id():
    """当前活动项目 id；没有就迁移旧单项目 / 新建默认项目。"""
    os.makedirs(PROJECTS_DIR, exist_ok=True)
    pid = _read_active_project_id()
    if _valid_project_id(pid) and os.path.isfile(_project_path(pid)):
        return pid
    items = list_projects()
    if items:
        _write_active_project(items[0]["id"])
        return items[0]["id"]
    # 旧版单项目（~/.tela-studio/story/project.json）迁成第一个项目
    legacy = None
    try:
        with open(STORY_PROJECT_PATH, "r", encoding="utf-8") as f:
            legacy = json.load(f)
    except (OSError, ValueError):
        legacy = None
    if isinstance(legacy, dict) and (legacy.get("theme") or legacy.get("outline") or legacy.get("scenes")):
        npid = "p%d_legacy" % int(time.time())
        name = (str(legacy.get("title") or "").strip() or str(legacy.get("theme") or "").strip()[:24]
                or "我的第一个项目")
        proj = _empty_story_project(npid, name)
        for k in ("theme", "outline", "title", "speakers"):
            proj[k] = legacy.get(k) if isinstance(legacy.get(k), (str, list)) else proj[k]
        proj["scenes"] = legacy.get("scenes") if isinstance(legacy.get("scenes"), list) else []
        proj["assets"] = legacy.get("assets") if isinstance(legacy.get("assets"), dict) else {}
        proj["shot_media"] = legacy.get("shot_media") if isinstance(legacy.get("shot_media"), dict) else {}
        proj["created_at"] = int(legacy.get("created_at") or legacy.get("updated_at") or time.time())
        proj["updated_at"] = int(legacy.get("updated_at") or 0)
        save_story_project(proj, npid)
        _write_active_project(npid)
        return npid
    proj = create_project("未命名项目")
    _write_active_project(proj["id"])
    return proj["id"]


def set_active_project(pid):
    pid = str(pid or "").strip()
    if not _valid_project_id(pid) or not os.path.isfile(_project_path(pid)):
        return False
    _write_active_project(pid)
    return True


def rename_project(pid, name):
    raw = _read_project_raw(pid)
    if raw is None:
        return None
    raw["name"] = str(name or "").strip()[:60] or str(raw.get("title") or "").strip() or "未命名项目"
    save_story_project(raw, pid)
    return _project_summary(pid, raw)


def delete_project(pid):
    pid = str(pid or "").strip()
    if not _valid_project_id(pid) or not os.path.isdir(_project_dir(pid)):
        return False, "项目不存在"
    was_active = _read_active_project_id() == pid
    shutil.rmtree(_project_dir(pid), ignore_errors=True)
    if was_active:
        items = list_projects()
        if items:
            _write_active_project(items[0]["id"])
        else:
            proj = create_project("未命名项目")
            _write_active_project(proj["id"])
    return True, ""


def load_story_project(pid=None) -> dict:
    pid = pid or active_project_id()
    try:
        with open(_project_path(pid), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            scenes = d.get("scenes") if isinstance(d.get("scenes"), list) else []
            sid = str(d.get("style") or "").strip()
            return {
                "id": pid,
                "name": str(d.get("name") or d.get("title") or ""),
                "theme": str(d.get("theme") or ""),
                "outline": str(d.get("outline") or ""),
                "title": str(d.get("title") or ""),
                "style": sid if style_card(sid) else default_style_id(),
                "aspect": normalize_project_aspect(d.get("aspect")),
                "scenes": scenes if all(isinstance(s, dict) for s in scenes) else [],
                "speakers": d.get("speakers") if isinstance(d.get("speakers"), list) else [],
                "assets": d.get("assets") if isinstance(d.get("assets"), dict) else {},
                "shot_media": d.get("shot_media") if isinstance(d.get("shot_media"), dict) else {},
                "created_at": d.get("created_at") or 0,
                "updated_at": d.get("updated_at") or 0,
            }
    except (OSError, ValueError):
        pass
    return {"id": pid, "name": "", "theme": "", "outline": "", "title": "",
            "style": default_style_id(), "aspect": DEFAULT_PROJECT_ASPECT,
            "scenes": [], "speakers": [], "assets": {}, "shot_media": {}, "created_at": 0, "updated_at": 0}


def _default_asset(a):
    """资产条目补齐字段（绑图信息等）。"""
    if not isinstance(a, dict):
        return a
    out = dict(a)
    out.setdefault("images", [])
    out.setdefault("picked", "")
    if not isinstance(out["images"], list):
        out["images"] = []
    return out


def normalize_story_project(proj: dict) -> dict:
    if isinstance(proj, dict):
        proj["aspect"] = normalize_project_aspect(proj.get("aspect"))
    assets = proj.get("assets")
    if isinstance(assets, dict):
        for g in ("characters", "props", "scenes"):
            if isinstance(assets.get(g), list):
                arr = []
                for a in assets[g]:
                    out = _default_asset(a)
                    if isinstance(out, dict) and not str(out.get("image_prompt") or "").strip():
                        nm = str(out.get("name") or "")
                        if sensitive_asset_proxy_kind(nm):
                            out["image_prompt"] = normalize_asset_prompt(
                                "", g, proj=proj, code=str(out.get("code") or ""), name=nm)[:2000]
                    arr.append(out)
                assets[g] = arr
    return proj


def _story_has_content(p) -> bool:
    if not isinstance(p, dict):
        return False
    scenes = p.get("scenes")
    if isinstance(scenes, list) and len(scenes) > 0:
        return True
    a = p.get("assets")
    if isinstance(a, dict) and any(isinstance(a.get(g), list) and len(a.get(g)) > 0
                                   for g in ("characters", "props", "scenes")):
        return True
    if isinstance(p.get("speakers"), list) and len(p["speakers"]) > 0:
        return True
    if str(p.get("outline") or "").strip() or str(p.get("theme") or "").strip():
        return True
    return False


def save_story_project(proj: dict, pid=None, allow_empty: bool = False) -> None:
    pid = pid or active_project_id()
    pdir = _project_dir(pid)
    os.makedirs(pdir, exist_ok=True)
    proj["id"] = pid
    proj["updated_at"] = int(time.time())
    path = _project_path(pid)
    # 数据保护：读取异常时 load_story_project 会退回空项目；禁止用这种空项目覆盖已有的完整项目
    if not allow_empty and os.path.isfile(path) and not _story_has_content(proj):
        old = None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old = json.load(fh)
        except Exception:
            old = None
        old_has = _story_has_content(old) if old is not None else (os.path.getsize(path) > 1000)
        if old_has:
            raise RuntimeError("拒绝用空项目覆盖已有项目（可能是项目读取异常，请刷新页面后重试）")
    # 每个写入独立临时文件 + os.replace 短重试，避免并发保存互相抢占或 Windows 文件占用
    try:
        _write_json_atomic(path, proj, indent=1)
    except Exception:
        raise


def find_asset_in(assets, code):
    code = str(code or "").strip().upper()
    if not isinstance(assets, dict):
        return None
    for g in ("characters", "props", "scenes"):
        for a in (assets.get(g) if isinstance(assets.get(g), list) else []):
            if isinstance(a, dict) and str(a.get("code") or "").upper() == code:
                return a
    return None


def bind_asset_image(cfg: dict, code: str, iid: str, make_picked: bool = True, pid=None):
    """把图片库里的一张图绑到资产（可设为主参考图），need_image 自动改为 existing。"""
    if not any(x.get("id") == iid for x in images_list(cfg)):
        return False, {"ok": False, "error": "生成记录里没有这张图：%s" % iid}
    proj = load_story_project(pid)
    asset = find_asset_in(proj.get("assets") or {}, code)
    if asset is None:
        return False, {"ok": False, "error": "资产 %s 不存在" % code}
    status_changed = False
    imgs = asset.setdefault("images", [])
    if not isinstance(imgs, list):
        imgs = []
        asset["images"] = imgs
    if iid not in imgs:
        imgs.append(iid)
    if not asset.get("picked") or make_picked:
        asset["picked"] = iid
    if asset.get("status") == "need_image":
        asset["status"] = "existing"
        status_changed = True
    try:
        save_story_project(proj, pid or proj.get("id"))
    except RuntimeError as exc:
        return False, {"ok": False, "error": str(exc)}
    return True, {"ok": True, "asset": asset, "status_changed": status_changed}


def bind_shot_media(cfg: dict, shot: str, vid: str, make_picked: bool = True, pid=None):
    shot = str(shot or "").strip().upper()
    vid = str(vid or "").strip()
    if not shot or not vid:
        return False, {"ok": False, "error": "shot 和 vid 必填"}
    if not any(x.get("id") == vid for x in archive_list(cfg)):
        return False, {"ok": False, "error": "归档里没有这条视频：%s" % vid}
    proj = load_story_project(pid)
    media = proj.setdefault("shot_media", {})
    item = media.setdefault(shot, {"videos": [], "picked": ""})
    if not isinstance(item.get("videos"), list):
        item["videos"] = []
    changed = False
    if vid not in item["videos"]:
        item["videos"].append(vid)
        changed = True
    if (not item.get("picked") or make_picked) and item.get("picked") != vid:
        item["picked"] = vid
        changed = True
    if not changed:
        return True, {"ok": True, "already": True, "shot": shot, "media": item}
    try:
        save_story_project(proj, pid or proj.get("id"))
    except RuntimeError as exc:
        return False, {"ok": False, "error": str(exc)}
    return True, {"ok": True, "shot": shot, "media": item}


def auto_bind_archived_shot(cfg: dict, jid: str) -> None:
    """视频归档完成后，若这条任务带 owner（属于某镜头），自动回填为该镜成片（页面关着也能完成）。"""
    try:
        owner = None
        for j in jobs_load().get("jobs") or []:
            if not isinstance(j, dict) or j.get("id") != jid:
                continue
            owner = j.get("owner") if isinstance(j.get("owner"), dict) else {}
            break
        if not owner or owner.get("type") != "shot" or not owner.get("shot"):
            return
        ok, payload = bind_shot_media(cfg, owner.get("shot"), jid, True, owner.get("project"))
        if ok:
            if not (payload or {}).get("already"):
                log("  [archive] %s 已自动回填为 %s 成片" % (jid, owner.get("shot")))
            try:
                jobs_patch_locked(jid, {"archived": True, "bound": True})
            except OSError:
                pass
    except Exception:
        pass


# ============================================================
# 合成：按分镜顺序把已选成片拼成一条完整成片（每项目独立）
# ============================================================
COMPOSE_LOCK = threading.Lock()
COMPOSE_RUNNING = set()  # 正在合成的项目 id


def normalize_compose_scope(scope) -> str:
    """合成范围：all=全部场次；S01 等=单场。非法字符返回空串。"""
    s = str(scope or "").strip()
    if not s or s.lower() in ("all", "__all__", "*"):
        return "all"
    if not re.match(r"^[A-Za-z0-9_-]{1,32}$", s):
        return ""
    return s.upper()


def compose_dir(pid):
    d = os.path.join(_project_dir(pid), "compose")
    os.makedirs(d, exist_ok=True)
    return d


def compose_scope_dir(pid, scope="all"):
    s = normalize_compose_scope(scope) or "all"
    base = compose_dir(pid)
    if s == "all":
        return base
    d = os.path.join(base, "scenes", s)
    os.makedirs(d, exist_ok=True)
    return d


def _compose_final(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.mp4")


def _compose_poster(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.jpg")


def _compose_state_path(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "state.json")


def compose_state_load(pid, scope="all"):
    try:
        with open(_compose_state_path(pid, scope), "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def compose_state_save(pid, st, scope="all"):
    try:
        p = _compose_state_path(pid, scope)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except OSError:
        pass


def find_ffprobe(cfg: dict) -> str:
    ff = find_ffmpeg(cfg)
    if ff:
        exe = "ffprobe.exe" if os.name == "nt" else "ffprobe"
        cand = os.path.join(os.path.dirname(ff), exe)
        if os.path.isfile(cand):
            return cand
    w = shutil.which("ffprobe")
    if w:
        return w
    for c in (
        os.path.expanduser(r"~\AppData\Local\Microsoft\WinGet\Links\ffprobe.exe"),
        r"C:\ffmpeg\bin\ffprobe.exe",
    ):
        if os.path.isfile(c):
            return c
    return ""


def probe_media(cfg: dict, path: str):
    """ffprobe 读片段信息：{duration, width, height, fps, has_audio}；失败返回 None。"""
    fp = find_ffprobe(cfg)
    if not fp or not os.path.isfile(path):
        return None
    cmd = [fp, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height,r_frame_rate", "-of", "json", path]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, **kwargs)
        info = json.loads((r.stdout or b"{}").decode("utf-8", "replace"))
    except Exception:
        return None
    dur = 0.0
    try:
        dur = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    w = h = 0
    has_audio = False
    fps = 24.0
    for st in info.get("streams") or []:
        if st.get("codec_type") == "video" and not w:
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            fr = str(st.get("r_frame_rate") or "")
            try:
                if "/" in fr:
                    a, b = fr.split("/", 1)
                    if float(b):
                        fps = float(a) / float(b)
            except (ValueError, ZeroDivisionError):
                pass
        if st.get("codec_type") == "audio":
            has_audio = True
    return {"duration": round(dur, 3), "width": w, "height": h, "fps": round(fps, 3), "has_audio": has_audio}


def compose_shot_list(proj: dict, scope: str = "all"):
    """按 scenes -> shots 顺序列出镜头及已选成片 vid（shot_media 键统一大写匹配）。
    scope=all 全部场次；scope=S01 只列该场。"""
    want = normalize_compose_scope(scope) or "all"
    media_map = {}
    for k, v in (proj.get("shot_media") or {}).items():
        if isinstance(v, dict):
            media_map[str(k).strip().upper()] = v
    out = []
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sc_id = str(sc.get("id") or "").strip()
        if want != "all" and sc_id.upper() != want:
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            sid = str(s.get("id")).strip().upper()
            item = media_map.get(sid) or {}
            picked = str(item.get("picked") or "").strip()
            out.append({"shot": sid, "scene": sc_id, "title": str(s.get("title") or ""),
                        "frames": s.get("frames") or 0, "vid": picked})
    return out


def compose_fingerprint(shots):
    raw = json.dumps([[x["shot"], x["vid"]] for x in shots], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def compose_scope_exists(proj: dict, scope: str) -> bool:
    if scope == "all":
        return True
    for sc in proj.get("scenes") or []:
        if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == scope:
            return True
    return False


def compose_snapshot(cfg: dict, pid: str, scope: str = "all"):
    want = normalize_compose_scope(scope) or "all"
    proj = normalize_story_project(load_story_project(pid))
    arc = set(x.get("id") for x in archive_list(cfg))
    all_shots = compose_shot_list(proj)
    for x in all_shots:
        x["ready"] = bool(x["vid"] and x["vid"] in arc)
    shots = [x for x in all_shots if want == "all" or x["scene"].upper() == want]
    scenes = []
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id") or "").strip()
        if not sid:
            continue
        ss = [x for x in all_shots if x["scene"].upper() == sid.upper()]
        scenes.append({"id": sid, "title": str(sc.get("title") or sc.get("name") or sid),
                       "total": len(ss), "ready": sum(1 for x in ss if x["ready"])})
    fp = compose_fingerprint(shots)
    missing = [x["shot"] for x in shots if not x["ready"]]
    st = compose_state_load(pid, want)
    status = st.get("status") or "idle"
    error = st.get("error") or ""
    if status == "running" and pid not in COMPOSE_RUNNING:
        status = "failed"
        error = error or "服务重启，合成中断，请重新合成"
    final = _compose_final(pid, want)
    has_video = os.path.isfile(final) and os.path.getsize(final) > 0
    try:
        mtime = int(os.path.getmtime(final)) if has_video else 0
    except OSError:
        mtime = 0
    used_fp = st.get("fingerprint") or ""
    state = {
        "scope": want,
        "status": status, "progress": st.get("progress") or 0, "step": st.get("step") or "",
        "error": error, "fingerprint": used_fp,
        "duration": st.get("duration") or 0, "width": st.get("width") or 0, "height": st.get("height") or 0,
        "count": st.get("count") or 0, "total_shots": st.get("total_shots") or len(shots),
        "partial": bool(st.get("partial")), "skipped": st.get("skipped") or [],
        "created_at": st.get("created_at") or 0, "finished_at": st.get("finished_at") or 0,
        "shots": st.get("shots") or [],
    }
    return {"ok": True, "project_id": pid, "scope": want,
            "state": state, "has_video": has_video, "mtime": mtime,
            "fingerprint": fp, "stale": bool(has_video and status == "done" and used_fp != fp),
            "shots": shots, "missing": missing, "total": len(shots), "ready": len(shots) - len(missing),
            "scenes": scenes}


def compose_run(cfg: dict, pid: str, scope: str = "all"):
    """后台线程：ffmpeg 把 plan 里的成片依次规范化（同分辨率/24fps/48k 立体声）后 concat 成 final.mp4。"""
    want = normalize_compose_scope(scope) or "all"
    od = compose_scope_dir(pid, want)
    final = _compose_final(pid, want)
    tmp = os.path.join(od, "final.part.mp4")
    errlog = os.path.join(od, "ffmpeg.err.log")

    def upd(**kw):
        cur = compose_state_load(pid, want)
        cur.update(kw)
        compose_state_save(pid, cur, want)

    try:
        ff = find_ffmpeg(cfg)
        if not ff:
            raise RuntimeError("找不到 ffmpeg，无法合成（请确认 ffmpeg 在 PATH 或 Tela 同目录）")
        plan = compose_state_load(pid, want).get("plan") or []
        total = len(plan)
        if not total:
            raise RuntimeError("没有可合成的镜头")
        ad = archive_dir(cfg)
        paths = [os.path.join(ad, str(it.get("vid") or "") + ".mp4") for it in plan]
        for it, p in zip(plan, paths):
            if not os.path.isfile(p) or os.path.getsize(p) <= 0:
                raise RuntimeError("找不到镜头 %s 的成片文件：%s" % (it.get("shot"), it.get("vid")))
        infos = []
        for i, (it, p) in enumerate(zip(plan, paths)):
            info = probe_media(cfg, p)
            if not info or info["width"] <= 0 or info["height"] <= 0:
                raise RuntimeError("片段无法读取：%s（%s）" % (it.get("shot"), it.get("vid")))
            infos.append(info)
            upd(progress=int(3 + 15 * (i + 1) / total),
                step="探测片段 %d/%d（%s）" % (i + 1, total, it.get("shot") or ""))

        w0 = int(infos[0]["width"]) // 2 * 2
        h0 = int(infos[0]["height"]) // 2 * 2
        fps = 24
        total_dur = sum(max(0.05, float(x["duration"] or 0)) for x in infos)
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
        for p in paths:
            cmd += ["-i", p]
        fc, pairs = [], []
        for idx, info in enumerate(infos):
            d = max(0.05, float(info["duration"] or 0))
            fc.append("[%d:v:0]scale=%d:%d:force_original_aspect_ratio=decrease,"
                      "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,fps=%d,setsar=1,format=yuv420p[v%d]"
                      % (idx, w0, h0, w0, h0, fps, idx))
            if info.get("has_audio"):
                fc.append("[%d:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo[a%d]"
                          % (idx, idx))
            else:
                fc.append("anullsrc=r=48000:cl=stereo,atrim=0:%.3f,asetpts=PTS-STARTPTS[a%d]" % (d, idx))
            pairs.append("[v%d][a%d]" % (idx, idx))
        fc.append("%sconcat=n=%d:v=1:a=1[outv][outa]" % ("".join(pairs), total))
        cmd += ["-filter_complex", ";".join(fc), "-map", "[outv]", "-map", "[outa]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
                "-progress", "pipe:1", "-nostats", tmp]
        upd(progress=22, step="正在拼接 %d 个镜头（ffmpeg 转码）" % total)
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        t0 = time.time()
        last_prog = 22
        with open(errlog, "wb") as errfh:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errfh, **kwargs)
            try:
                for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        try:
                            sec = int(line.split("=", 1)[1]) / 1e6
                        except ValueError:
                            continue
                        if total_dur > 0:
                            prog = int(22 + 71 * min(1.0, sec / total_dur))
                            if prog > last_prog:
                                last_prog = prog
                                upd(progress=prog, step="正在拼接 %d 个镜头（%.0f / %.0f 秒）"
                                    % (total, min(sec, total_dur), total_dur))
                    if time.time() - t0 > 1800:
                        proc.kill()
                        raise RuntimeError("合成超时（30 分钟）")
                proc.wait(timeout=120)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                raise
        if proc.returncode != 0 or not (os.path.isfile(tmp) and os.path.getsize(tmp) > 0):
            err_text = ""
            try:
                with open(errlog, "r", encoding="utf-8", errors="replace") as fh:
                    err_text = fh.read().strip()
            except OSError:
                pass
            raise RuntimeError("ffmpeg 拼接失败：" + (err_text[-500:] or ("退出码 %s" % proc.returncode)))
        os.replace(tmp, final)
        upd(progress=95, step="生成成片封面")
        jpg = _compose_poster(pid, want)
        try:
            if os.path.isfile(jpg):
                os.remove(jpg)
        except OSError:
            pass
        ptmp = jpg + ".tmp.jpg"
        try:
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", final, "-frames:v", "1",
                            "-vf", "scale=640:-2", "-q:v", "3", ptmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, **kwargs)
            if os.path.isfile(ptmp) and os.path.getsize(ptmp) > 0:
                os.replace(ptmp, jpg)
        except Exception:
            pass
        fin = probe_media(cfg, final) or {}
        upd(status="done", progress=100, step="合成完成", error="",
            duration=round(float(fin.get("duration") or total_dur), 2),
            width=int(fin.get("width") or w0), height=int(fin.get("height") or h0),
            finished_at=int(time.time()))
        log("  [compose] %s/%s 合成完成：%d 镜 · %.1fs" % (pid, want, total, float(fin.get("duration") or total_dur)))
    except Exception as exc:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
        upd(status="failed", step="合成失败", error=str(exc), finished_at=int(time.time()))
        log("  [compose] %s/%s 合成失败：%s" % (pid, want, exc))
    finally:
        with COMPOSE_LOCK:
            COMPOSE_RUNNING.discard(pid)


def _llm_stream_events(llm: dict, messages, temperature=None, max_tokens=2048, effort=None, json_mode=False):
    """逐段产出 {"delta": 文本} 或 {"error": 信息}，供 SSE 转发。"""
    temp = llm["temperature"] if temperature is None else temperature
    if llm["provider"] == "sensenova":
        temp = min(1.0, max(0.0, temp))
    eff = effort or llm.get("reasoning_effort")
    payload = {"model": llm["model"], "messages": messages, "stream": True,
               "temperature": temp, "max_tokens": max_tokens}
    if eff in LLM_EFFORTS:
        payload["reasoning_effort"] = eff
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    req = _urlreq.Request(
        llm["base_url"] + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream",
                 "Authorization": "Bearer " + llm["api_key"]},
        method="POST")
    try:
        resp = _urlreq.urlopen(req, timeout=300)
    except _urlerr.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:600]
        except Exception:
            pass
        yield {"error": "LLM HTTP %s：%s" % (e.code, body or "(无响应体)")}
        return
    except Exception as e:
        yield {"error": "LLM 连接失败：%s" % e}
        return
    try:
        finish = None
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if isinstance(obj.get("error"), (dict, str)):
                yield {"error": json.dumps(obj["error"], ensure_ascii=False)[:600] if isinstance(obj["error"], dict) else str(obj["error"])}
                return
            try:
                ch0 = (obj.get("choices") or [{}])[0]
                d = ch0.get("delta") or ch0.get("message") or {}
                delta = d.get("content") or ""
                reasoning = d.get("reasoning") or d.get("reasoning_content") or ""
                fr = ch0.get("finish_reason")
                if fr:
                    finish = fr
            except Exception:
                delta, reasoning = "", ""
            if delta:
                yield {"delta": str(delta)}
            elif reasoning:
                # 思考阶段：模型在出正文前先推理，告知前端显示"思考中"
                yield {"note": "reasoning"}
        if finish == "length":
            # 输出在 max_tokens 处被硬截断：告知调用方（正文可能已不完整）
            yield {"note": "truncated"}
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _extract_json(text: str):
    t = (text or "").strip()
    m = _re.search(r"```(?:json)?\s*(.+?)```", t, _re.S)
    if m:
        t = m.group(1).strip()
    s, e = t.find("{"), t.rfind("}")
    if s < 0 or e <= s:
        raise ValueError("输出里没有找到 JSON 对象")
    frag = t[s:e + 1]
    try:
        return json.loads(frag)
    except ValueError:
        # 截断救回：LLM 输出在 max_tokens 处被切断时，尽量保住已完整的前 N 镜
        fixed = _salvage_truncated_json(frag)
        if fixed is not None:
            return fixed
        raise


def _salvage_truncated_json(t):
    """截断的 JSON 里找回 shots 数组中已完整闭合的对象，返回能解析的 dict 或 None。"""
    m = _re.search(r'"shots"\s*:\s*\[', t)
    if not m:
        return None
    arr = m.end()
    depth, in_str, esc, ends = 0, False, False, []
    for i in range(arr, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}" and depth > 0:
                depth -= 1
                if depth == 0:
                    ends.append(i)
    for pos in reversed(ends):
        cand = t[:pos + 1] + "]}"
        try:
            return json.loads(cand)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# P2：技能版分镜 schema v2 —— 清洗/结构校验/渲染/外部复检
# ---------------------------------------------------------------------------

PROMPT_SECTIONS = ("subject_definitions:", "summary:", "retention_analysis:",
                   "detailed_description:", "overall_soundscape:", "non_diegetic_music:")
MAX_SHOT_REFS = 9  # 工作台图片参考上限（包含 prev_tail 尾帧槽）
ASSET_GROUPS = (("characters", "C", "人物资产（C）"), ("props", "P", "道具资产（P）"), ("scenes", "SC", "场景资产（SC）"))
ASSET_STATUS_CN = {"existing": "已有参考图（沿用）", "need_image": "需出图", "optional": "可选配套（不占槽）"}
ASSET_FORM = {"characters": "9:16 角色设定图", "props": "3:4 单体道具图", "scenes": "9:16 空镜"}
VALIDATOR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "tela-h3-storyboard", "scripts", "validate_storyboard.py")


def _norm_status(v):
    v = str(v or "").strip()
    if v in ("existing", "need_image", "optional"):
        return v
    if "需出图" in v or v == "need":
        return "need_image"
    if "可选" in v or v == "optional2":
        return "optional"
    return "existing"


def _han_count(text):
    return len(_re.findall(r"[\u4e00-\u9fff]", text or ""))


def _clean_assets(assets, issues, proj=None):
    out = {"characters": [], "props": [], "scenes": []}
    codes = set()
    if not isinstance(assets, dict):
        issues.append("assets 缺失或格式不对（应为 characters/props/scenes 三组）")
        return out, codes
    for g, prefix, _label in ASSET_GROUPS:
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        seen = set()
        for i, a in enumerate(arr[:80]):
            if not isinstance(a, dict):
                continue
            code = _re.sub(r"\s+", "", str(a.get("code") or "")).upper()
            if not _re.fullmatch(prefix + r"\d{2}", code):
                issues.append("资产编号「%s」不符合 %sNN 格式（%s 第 %d 条）" % (code or "空", prefix, g, i + 1))
                continue
            if code in seen:
                issues.append("资产编号重复：%s" % code)
                continue
            seen.add(code)
            aname = str(a.get("name") or "").strip()[:40] or code
            out[g].append({
                "code": code,
                "name": aname,
                "status": _norm_status(a.get("status")),
                "appears": str(a.get("appears") or "").strip()[:200],
                "image_prompt": normalize_asset_prompt(a.get("image_prompt"), g, proj=proj, code=code, name=aname)[:2000],
                "negative": str(a.get("negative") or "").strip()[:1000],
                "notes": str(a.get("notes") or "").strip()[:400],
            })
        codes.update(seen)
    if not any(out[g] for g, _p, _l in ASSET_GROUPS):
        issues.append("资产库为空：每个 <Picture N> 都必须对应资产库中的一张图")
    return out, codes


def _clean_shot(s, idx, asset_codes, speaker_ids, issues, prev_sid=None):
    sid = _re.sub(r"\s+", "", str(s.get("id") or "")).upper()
    if not _re.fullmatch(r"SH\d{2,}", sid):
        issues.append("第 %d 镜 id「%s」不符合 SHnn 格式，已按顺序改为 SH%02d" % (idx + 1, sid or "空", idx + 1))
        sid = "SH%02d" % (idx + 1)
    raw_frames = s.get("frames")
    if raw_frames in (None, ""):
        raw_frames = snap_frames(s.get("seconds")) or 107
    frames = snap_frames_raw(raw_frames)
    if frames != raw_frames:
        issues.append("%s frames=%s 不在 17k+5 网格，已吸附为 %d" % (sid, raw_frames, frames))
    refs, seen_slot_assets, tail_seen = [], set(), False
    raw_refs = s.get("refs") if isinstance(s.get("refs"), list) else []
    if not raw_refs:
        issues.append("%s 缺少 refs（场景空镜 + 每个主体各占一槽）" % sid)
    if len(raw_refs) > MAX_SHOT_REFS:
        issues.append("%s refs 共 %d 槽，超过工作台图片参考上限 %d 张，已截断"
                      % (sid, len(raw_refs), MAX_SHOT_REFS))
    for i, r in enumerate(raw_refs[:MAX_SHOT_REFS]):
        if not isinstance(r, dict):
            continue
        if _is_prev_tail_ref(r):
            if tail_seen:
                issues.append("%s 只能有一个 prev_tail 尾帧槽位" % sid)
                continue
            tail_seen = True
            if prev_sid is None:
                issues.append("%s 是本场第一镜，不能引用上一镜尾帧（prev_tail 仅用于同场相邻镜承接）" % sid)
                continue
            if i != len(raw_refs) - 1 and len(raw_refs) <= MAX_SHOT_REFS:
                issues.append("%s prev_tail 必须放在 refs 最后一个槽位" % sid)
            from_sid = _re.sub(r"\s+", "", str(r.get("from_shot") or "")).upper()
            if not from_sid:
                am = _re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").upper())
                from_sid = am.group(1) if am else prev_sid
            if from_sid != prev_sid:
                issues.append("%s prev_tail 只能承接紧邻的上一镜 %s，已修正（原写 %s）"
                              % (sid, prev_sid, from_sid or "空"))
                from_sid = prev_sid
            refs.append({"slot": len(refs) + 1, "type": "prev_tail", "asset": "TAIL_" + from_sid,
                         "from_shot": from_sid, "name": "上一镜结束帧（%s）" % from_sid,
                         "reuse": False})
            continue
        code = _re.sub(r"\s+", "", str(r.get("asset") or r.get("code") or "")).upper()
        if code not in asset_codes:
            issues.append("%s 引用的资产编号「%s」不在资产库中" % (sid, code or "空"))
        if code in seen_slot_assets:
            issues.append("%s 同一资产 %s 占多个槽位（一槽一图，禁止多物合图）" % (sid, code))
        seen_slot_assets.add(code)
        refs.append({"slot": len(refs) + 1, "asset": code,
                     "name": str(r.get("name") or "").strip()[:40],
                     "reuse": bool(r.get("reuse"))})
    tail = next((r for r in refs if r.get("type") == "prev_tail"), None)
    if tail and prev_sid is not None:
        if tail["slot"] != len(refs):
            issues.append("%s prev_tail 尾帧槽必须在 refs 最后一个槽位" % sid)
    slots = [r["slot"] for r in refs]
    if slots and slots != list(range(1, len(refs) + 1)):
        issues.append("%s refs 槽位不连续（应为 1..%d），已按顺序重排" % (sid, len(refs)))
        for i, r in enumerate(refs):
            r["slot"] = i + 1
    speakers = []
    for d in (s.get("dialogue") if isinstance(s.get("dialogue"), list) else [])[:8]:
        if not isinstance(d, dict):
            continue
        sp = _re.sub(r"\s+", "", str(d.get("speaker") or "")).upper()
        if not _re.fullmatch(r"S\d{1,2}", sp):
            issues.append("%s 台词说话人「%s」不符合 S# 格式" % (sid, sp or "空"))
        elif speaker_ids and sp not in speaker_ids:
            issues.append("%s 说话人 %s 不在全局说话人表中" % (sid, sp))
        speakers.append({"speaker": sp, "text": str(d.get("text") or "").strip()[:120]})
    prompt = str(s.get("prompt") or "").strip()
    pos = -1
    for sec in PROMPT_SECTIONS:
        cur = prompt.find(sec)
        if cur < 0:
            issues.append("%s prompt 缺少 %s 段" % (sid, sec.rstrip(":")))
        elif cur < pos:
            issues.append("%s prompt 六段顺序不对：%s 应在其前" % (sid, sec.rstrip(":")))
        else:
            pos = cur
    if prompt:
        if "[Shot 1]" not in prompt:
            issues.append("%s detailed_description 缺少 [Shot 1] 开头" % sid)
        for mark in ("【开头状态】", "【物理反馈】", "【结束状态】"):
            if mark not in prompt:
                issues.append("%s prompt 缺少 %s 标记" % (sid, mark))
        if "画面无字幕" not in prompt:
            issues.append("%s 结束状态未写「画面无字幕、无水印」" % sid)
        m = _re.search(r"<Scene\s*1>:\s*<Picture\s*(\d+)>", prompt)
        if not m or m.group(1) != "1":
            issues.append("%s 缺少「<Scene 1>: <Picture 1>」映射（场景空镜永远占第 1 槽）" % sid)
        elif len(refs) < 2:
            pass
        subj_defs = _re.findall(r"^<Subject\s+(\d+)>:\s*<Picture\s+(\d+)>", prompt, _re.M)
        for n, p in subj_defs:
            if int(p) != int(n) + 1:
                issues.append("%s subject_definitions 中 <Subject %s> 应对应 <Picture %d>，实际是 <Picture %s>"
                              % (sid, n, int(n) + 1, p))
        subj_ret = _re.findall(r"^<Subject\s+(\d+)>\s*\(贯穿[^)]*\):[^.]*<Picture\s+(\d+)>", prompt, _re.M)
        for n, p in subj_ret:
            if int(p) != int(n) + 1:
                issues.append("%s retention_analysis 中 <Subject %s> 应对应 <Picture %d>，实际是 <Picture %s>"
                              % (sid, n, int(n) + 1, p))
        scene_ret = _re.findall(r"^<Scene\s*1>\s*\(贯穿[^)]*\):[^.]*<Picture\s*(\d+)>", prompt, _re.M)
        for p in scene_ret:
            if p != "1":
                issues.append("%s retention_analysis 中 <Scene 1> 应对应 <Picture 1>，实际是 <Picture %s>" % (sid, p))
        used = set(_re.findall(r"<Picture\s*(\d+)>", prompt))
        want = set(str(r["slot"]) for r in refs)
        if used != want:
            issues.append("%s prompt 用到的槽位 %s 与 refs 槽位 %s 不一致"
                          % (sid, "、".join(sorted(used, key=int)) or "无", "、".join(sorted(want, key=int)) or "无"))
        if tail:
            k = tail["slot"]
            m_subj = k - 1
            if not _re.search(r"^<Subject\s+%d>:\s*<Picture\s+%d>[^\n]*上一镜结束帧" % (m_subj, k), prompt, _re.M):
                issues.append("%s prev_tail 槽位应在 subject_definitions 写「<Subject %d>: <Picture %d> 中的上一镜结束帧…（仅承接状态，场景以 <Picture 1> 为准）」"
                              % (sid, m_subj, k))
        m_det = _re.search(r"detailed_description:(.*?)(?:\n\s*overall_soundscape:|$)", prompt, _re.S)
        m_over = _re.search(r"overall_soundscape:(.*?)(?:\n\s*non_diegetic_music:|$)", prompt, _re.S)
        if speakers and "<d>" not in prompt:
            issues.append("%s 有台词但 prompt 中没有 <d>…</d> 台词格式（应写在 detailed_description 时间线内）" % sid)
        elif speakers and m_det and "<d>" not in m_det.group(1):
            issues.append("%s 有台词但 detailed_description 时间线内没有 <d>…</d> 台词" % sid)
        if m_over and ("<d>" in m_over.group(1) or _re.search(r"S\d+\s*[）)]\s*说道", m_over.group(1))):
            issues.append("%s 台词不能写在 overall_soundscape 段，应放在 detailed_description 时间线内" % sid)
        total_han = sum(_han_count(d["text"]) for d in speakers)
        max_han = int(frames / 24 * 4) + 2
        if total_han > max_han:
            issues.append("%s 对白共 %d 字，%0.2f 秒内念不完（最多约 %d 字），建议删词或加帧" % (sid, total_han, frames / 24.0, max_han))
    return {
        "id": sid,
        "scene": _re.sub(r"\s+", "", str(s.get("scene") or "")).upper() or None,
        "title": str(s.get("title") or "").strip()[:40],
        "frames": frames,
        "refs": refs,
        "dialogue": speakers,
        "prompt": prompt,
        "start_state": str(s.get("start_state") or "").strip()[:200],
        "end_state": str(s.get("end_state") or "").strip()[:200],
    }


def _build_storyboard_project(raw, proj=None):
    """LLM 原始 JSON -> 清洗后的项目结构（就地修复能修的，其余记为 issue）。"""
    if not isinstance(raw, dict):
        raise ValueError("输出不是 JSON 对象")
    issues = []
    shots_raw = raw.get("shots")
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("shots 缺失或为空")
    speakers, speaker_ids, seen_s = [], set(), set()
    for sp in (raw.get("speakers") if isinstance(raw.get("speakers"), list) else [])[:20]:
        if not isinstance(sp, dict):
            continue
        sid = _re.sub(r"\s+", "", str(sp.get("id") or "")).upper()
        if not _re.fullmatch(r"S\d{1,2}", sid) or sid in seen_s:
            continue
        seen_s.add(sid)
        speakers.append({"id": sid, "name": str(sp.get("name") or "").strip()[:30]})
    speaker_ids = {s["id"] for s in speakers}
    if not speaker_ids:
        issues.append("speakers 全局说话人表为空（有台词时会校验不过）")
    assets, codes = _clean_assets(raw.get("assets"), issues, proj)
    shots, seen_ids, prev_sid = [], set(), None
    for i, s in enumerate(shots_raw[:60]):
        if not isinstance(s, dict):
            continue
        shot = _clean_shot(s, len(shots), codes, speaker_ids, issues, prev_sid=prev_sid)
        if shot["id"] in seen_ids:
            issues.append("镜号重复：%s" % shot["id"])
        seen_ids.add(shot["id"])
        shots.append(shot)
        prev_sid = shot["id"]
    if not shots:
        raise ValueError("分镜内容为空")
    if raw.get("_salvaged"):
        issues.insert(0, "上次输出在长度上限被截断，已自动救回 %d 个完整镜头；可能缺后面的镜，建议点「重新生成分镜」拿全量" % len(shots))
    if not issues:
        issues = []
    total_frames = sum(s["frames"] for s in shots)
    return {
        "title": str(raw.get("title") or "").strip()[:60] or "未命名项目",
        "speakers": speakers,
        "assets": assets,
        "shots": shots,
    }, {"issues": issues,
        "total_shots": len(shots),
        "total_frames": total_frames,
        "total_seconds": round(total_frames / 24.0, 2)}


def _render_storyboard_md(proj, only_scene=None):
    lines = ["# %s 分镜提示词 V3" % (proj.get("title") or "未命名"), ""]
    lines.append("> 由 Tela Studio 创作间生成 · tela-h3-storyboard 规范 · 每镜 = 一次 H3 Ref2VA 独立生成")
    lines.append("")
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else None
    total = 0
    count = 0
    if scenes:
        blocks = []
        for sc in scenes:
            if not isinstance(sc, dict):
                continue
            if only_scene and sc.get("id") != only_scene:
                continue
            shots = sc.get("shots") if isinstance(sc.get("shots"), list) else []
            if not shots:
                continue
            t = sum(s.get("frames", 0) for s in shots if isinstance(s, dict))
            total += t
            count += len(shots)
            blocks.append("## %s｜%s（%d 镜 · %d 帧 · %.2f 秒）" % (sc.get("id"), sc.get("title") or "", len(shots), t, t / 24.0))
            blocks.append("")
            blocks.extend(_render_shot_blocks(shots))
            blocks.append("")
        if only_scene:
            lines = lines  # 保持文档头
        lines.append("- 场次：%d ｜ 总镜数：%d ｜ 总帧数：%d ｜ 约合 %.2f 秒" % (
            len([b for b in blocks if b.startswith("## ")]), count, total, total / 24.0))
        if proj.get("speakers"):
            lines.append("- 说话人：" + "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj["speakers"] if isinstance(s, dict)))
        lines.append("")
        lines.extend(blocks)
    else:
        shots = proj.get("shots") if isinstance(proj.get("shots"), list) else []
        if not shots:
            return "\n".join(lines)
        total = sum(s.get("frames", 0) for s in shots if isinstance(s, dict))
        lines.append("- 镜数：%d ｜ 总帧数：%d ｜ 约合 %.2f 秒" % (len(shots), total, total / 24.0))
        if proj.get("speakers"):
            lines.append("- 说话人：" + "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj["speakers"] if isinstance(s, dict)))
        lines.append("")
        lines.extend(_render_shot_blocks(shots))
        lines.append("")
    return "\n".join(lines)


def _render_shot_blocks(shots):
    lines = []
    for s in shots:
        if not isinstance(s, dict):
            continue
        lines.append("### %s｜%s" % (s.get("id") or "SH??", s.get("title") or ""))
        lines.append("")
        lines.append("| Tela shot 字段 | 值 |")
        lines.append("| --- | --- |")
        ref_parts = []
        for r in (s.get("refs") or []):
            if not isinstance(r, dict):
                continue
            if r.get("type") == "prev_tail":
                from_sid = r.get("from_shot") or ""
                code = r.get("asset") or ("TAIL_" + from_sid)
                ref_parts.append("`<Picture %d>` %s 上一镜结束帧（承接 %s）" % (r["slot"], code, from_sid))
            else:
                ref_parts.append("`<Picture %d>` %s %s%s" % (r["slot"], r["asset"], r.get("name") or "",
                                                             "（复用）" if r.get("reuse") else ""))
        refs = "；".join(ref_parts)
        lines.append("| refs 顺序 | %s |" % (refs or "—"))
        frames = s.get("frames") or 107
        lines.append("| frames | %d |" % frames)
        lines.append("| seconds | %.2f |" % (frames / 24.0))
        dlg = "、".join("%s：%s" % (d.get("speaker"), d.get("text")) for d in (s.get("dialogue") or []) if isinstance(d, dict))
        lines.append("| 台词 | %s |" % (dlg or "无"))
        if s.get("scene"):
            lines.append("| 所属场 | %s |" % s["scene"])
        lines.append("")
        lines.append("```")
        lines.append(s.get("prompt") or "")
        lines.append("```")
        lines.append("")
    return lines


ASSET_GENERIC_RULES = """
## 通用出图规范

**人物设定图规范**：默认风格由用户指定（项目风格锚句会在生图时自动加到提示词最前）；若已给角色设定基准图，必须以其为准。规格：9:16 竖版、全身居中站立、单一角色、无复杂背景、无文字/水印/logo、不做三视图拼贴。

**道具与场景规范**：道具 3:4 竖版、单体完整居中、中性背景；场景 9:16 竖屏空镜，不出现主要角色，画面中给角色留出行动空间。
""".strip()


def _render_assets_md(proj):
    st = resolve_project_style(proj)
    lines = ["# %s 资产库 V3" % (proj.get("title") or "未命名"), ""]
    if st.get("label"):
        lines += ["- 画面风格：**%s**（%s）" % (st.get("label"), st.get("id")), ""]
    assets = proj.get("assets") or {}
    usage = {}
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    for sc in scenes:
        if not isinstance(sc, dict):
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict):
                continue
            for r in s.get("refs") or []:
                if isinstance(r, dict) and r.get("type") != "prev_tail":
                    usage.setdefault(r.get("asset"), []).append("%s P%s" % (s.get("id"), r.get("slot")))
    lines.append(ASSET_GENERIC_RULES)
    lines.append("")
    for g, _prefix, label in ASSET_GROUPS:
        arr = assets.get(g) if isinstance(assets.get(g), list) else []
        lines.append("## %s" % label)
        lines.append("")
        lines.append("| 编号 | 名称 | 形式 | 状态 | 已绑参考图 | 使用镜号与槽位 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for a in arr:
            if not isinstance(a, dict):
                continue
            form = "已有参考图" if a.get("status") == "existing" else ASSET_FORM[g]
            use = a.get("appears") or "、".join(usage.get(a.get("code"), [])) or "—"
            imgs = "%d 张" % len(a.get("images") or []) if a.get("images") else "—"
            lines.append("| %s | %s | %s | %s | %s | %s |" % (a.get("code"), a.get("name"), form,
                                                             ASSET_STATUS_CN.get(a.get("status"), "—"), imgs, use))
        lines.append("")
        for a in arr:
            if not isinstance(a, dict):
                continue
            lines.append("### %s｜%s" % (a["code"], a.get("name") or a["code"]))
            lines.append("")
            if a.get("status") == "existing":
                lines.append("- **状态**：已有参考图（沿用现图）")
                lines.append("- **锁定要点**：%s" % (a.get("notes") or "以已确认参考图为准，禁止换脸换形"))
            elif a.get("status") == "need_image":
                lines.append("- **状态**：需出图")
                lines.append("- **建议构图**：%s" % ASSET_FORM[g])
                lines.append("- **提示词**：%s" % (a.get("image_prompt") or "（待补）"))
                lines.append("- **负面词**：%s" % (a.get("negative") or "（待补）"))
            else:
                lines.append("- **状态**：可选配套（不占槽）")
                if a.get("notes"):
                    lines.append("- **说明**：%s" % a["notes"])
            if a.get("picked"):
                lines.append("- **主参考图**：%s（生成记录编号，工作台可查看）" % a["picked"])
            elif a.get("images"):
                lines.append("- **备选参考图**：%s" % "、".join(a["images"]))
            lines.append("")
    return "\n".join(lines)


def _validate_rendered_md(md_text):
    """调用技能自带 validate_storyboard.py 复检渲染出的分镜文档。"""
    if not os.path.isfile(VALIDATOR_SCRIPT):
        return False, "校验脚本不存在：%s" % VALIDATOR_SCRIPT
    tmp = os.path.join(PROJECTS_DIR, "_check_%d.md" % os.getpid())
    try:
        os.makedirs(PROJECTS_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(md_text)
        proc = subprocess.run([sys.executable, VALIDATOR_SCRIPT, tmp],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, cwd=os.path.dirname(VALIDATOR_SCRIPT))
        return proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:
        return False, "校验器运行失败：%s" % exc
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ============================================================
# 批量任务：资产一键生图 / 分镜一键生视频
# 服务端串行队列 + batch.json 持久化：GPU 一次只跑一个，刷新页面不中断，完成后自动回填
# ============================================================
BATCH_PATH = os.path.join(CONFIG_DIR, "batch.json")
BATCH_LOCK = threading.RLock()
_BATCH_CACHE = {"loaded": False, "data": None}
_BATCH_CANCEL = threading.Event()
BATCH_KIND_LABEL = {"asset_image": "资产一键生图", "shot_video": "分镜一键生视频"}


def _batch_write(data) -> None:
    # 写盘的同时必须同步内存缓存：否则“首次读取时还没有 batch.json -> 缓存 None”，
    # 之后 batch_start 写盘并立即 _batch_snapshot() 仍会拿到旧的 None，前端报 null.total，
    # worker 也拿不到 items，batch.json 会永远停在 running。
    with BATCH_LOCK:
        try:
            _write_json_atomic(BATCH_PATH, data, indent=1)
        except OSError:
            pass
        _BATCH_CACHE["loaded"] = True
        _BATCH_CACHE["data"] = data


def _batch_recount(data: dict) -> None:
    items = [x for x in (data.get("items") or []) if isinstance(x, dict)]
    data["items"] = items
    data["total"] = len(items)
    data["doneCount"] = sum(1 for x in items if x.get("status") == "done")
    data["failedCount"] = sum(1 for x in items if x.get("status") == "failed")
    data["skippedCount"] = int(data.get("skippedPre") or 0) + sum(1 for x in items if x.get("status") == "skipped")
    data["processedCount"] = data["doneCount"] + data["failedCount"] + sum(
        1 for x in items if x.get("status") == "skipped")
    cur = next((x.get("key") for x in items if x.get("status") == "running"), "")
    if cur:
        data["current"] = cur
    data["updatedAt"] = int(time.time())


def _batch_read():
    """读取批量状态；若上次服务退出时还在跑，则标记中断并把未执行项标为跳过。"""
    if _BATCH_CACHE["loaded"]:
        return _BATCH_CACHE["data"]
    data = None
    try:
        with open(BATCH_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("status") == "running":
        data["status"] = "failed"
        data["error"] = "Studio 服务重启，批量任务被中断"
        data["finishedAt"] = int(time.time())
        data["cancelRequested"] = False
        data["current"] = ""
        for it in data.get("items") or []:
            if isinstance(it, dict) and it.get("status") in ("pending", "running"):
                it["status"] = "skipped"
                it["error"] = "服务重启，未执行"
        _batch_recount(data)
        _batch_write(data)
    _BATCH_CACHE["loaded"] = True
    _BATCH_CACHE["data"] = data
    return data


def _batch_snapshot():
    with BATCH_LOCK:
        d = _batch_read()
        return json.loads(json.dumps(d)) if isinstance(d, dict) else None


def _batch_patch_item(idx: int, **patch) -> None:
    with BATCH_LOCK:
        data = _batch_read()
        if not isinstance(data, dict):
            return
        items = data.get("items") or []
        if idx < 0 or idx >= len(items) or not isinstance(items[idx], dict):
            return
        patch = dict(patch)
        if "progress" in patch:
            try:
                oldp = int(round(float(items[idx].get("progress") or 0)))
            except (TypeError, ValueError):
                oldp = 0
            try:
                newp = int(round(float(patch.get("progress") or 0)))
            except (TypeError, ValueError):
                newp = oldp
            old_status = str(items[idx].get("status") or "")
            new_status = str(patch.get("status") or old_status)
            starting = new_status == "running" and old_status != "running" and not patch.get("stage")
            if new_status == "done":
                newp = 100
            elif not starting and new_status not in ("failed",):
                newp = max(oldp, newp)
            patch["progress"] = max(0, min(100, newp))
        items[idx].update(patch)
        _batch_recount(data)
        _batch_write(data)


def _batch_finish(status: str, error: str = "") -> None:
    with BATCH_LOCK:
        data = _batch_read()
        if not isinstance(data, dict):
            return
        for it in data.get("items") or []:
            if isinstance(it, dict) and it.get("status") in ("pending", "running"):
                it["status"] = "skipped"
                it["error"] = it.get("error") or ("批量任务已取消" if status == "cancelled" else "未执行")
        data["status"] = status
        data["error"] = error or ""
        data["cancelRequested"] = False
        data["finishedAt"] = int(time.time())
        data["current"] = ""
        _batch_recount(data)
        _batch_write(data)


def _batch_running() -> bool:
    with BATCH_LOCK:
        d = _batch_read()
        return bool(isinstance(d, dict) and d.get("status") == "running")


def _gen_job_get(jid: str):
    with GEN_JOBS_LOCK:
        _gen_jobs_load()
        for j in GEN_JOBS_CACHE["jobs"]:
            if j.get("id") == jid:
                return _gen_job_public(j)
    return None


def _studio_jobs_upsert(entry: dict) -> None:
    """批量 worker 把视频任务写入服务端 jobs.json（带 owner，供刷新恢复/自动回填）。"""
    jid = entry.get("id")
    if not valid_job_id(str(jid or "")):
        return
    with JOBS_IO_LOCK:
        data = jobs_load()
        jobs = data.get("jobs") if isinstance(data.get("jobs"), list) else []
        for j in jobs:
            if isinstance(j, dict) and j.get("id") == jid:
                j.update(entry)
                break
        else:
            jobs.insert(0, entry)
        try:
            _write_json_atomic(JOBS_PATH, {"jobs": _jobs_clean(jobs), "updated_at": int(time.time())})
        except OSError:
            pass


def _studio_jobs_patch(jid: str, **patch) -> None:
    try:
        jobs_patch_locked(str(jid or ""), patch)
    except OSError:
        pass


def _find_shot_in_project(proj: dict, sid: str):
    sid = str(sid or "").strip().upper()
    for sc in (proj or {}).get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for s in sc.get("shots") or []:
            if isinstance(s, dict) and str(s.get("id") or "").upper() == sid:
                return s
    return None


def _strip_first_frame_start_facing(prompt: str) -> str:
    """硬首帧镜头的【开头状态】不再重复静态朝向/姿态：只保留“区域：人物名”，其余以首帧为准。
    兼容两种旧稿：规则更新前 LLM 写的“面朝左/退开半步/手扶车把”，以及之前只加了括号说明但没删朝向的稿子。"""
    p = str(prompt or "")
    di = p.find("detailed_description:")
    if di < 0:
        return p
    si = p.find("【开头状态】", di)
    if si < 0:
        return p
    start = si + len("【开头状态】")
    tail = p[start:]
    end_len = len(tail)
    mt = _re.search(r"(?<![\d.])\d+(?:\.\d+)?s", tail)
    if mt:
        end_len = mt.start()
    for stop in ("【物理反馈】", "【结束状态】", "\n"):
        j = tail.find(stop)
        if 0 <= j < end_len:
            end_len = j
    seg = tail[:end_len].strip()
    # 去掉旧版插在【开头状态】后的括号说明（之前只加说明没删朝向留下的）
    while seg.startswith("（") and "）" in seg:
        inner = seg[1:seg.find("）")]
        if any(w in inner for w in ("以首帧为准", "仅列", "人物朝向", "画面区域", "首帧")):
            seg = seg[seg.find("）") + 1:].strip()
        else:
            break
    # 从 subject_definitions 提取角色名（排除硬首帧槽本身）
    names = []
    for m in _re.finditer(r"<Subject\s+\d+>\s*:\s*<Picture\s+\d+>\s*([^\n，,。；;]+)", p[:di]):
        nm = m.group(1).strip()
        if nm and not _re.match(r"^(本镜硬首帧|上一镜|首帧)", nm) and nm not in names:
            names.append(nm)
    seg = seg.strip(" 。\t；;")
    mapping = []
    for c in _re.split(r"[；;。]", seg):
        c = c.strip(" \t。")
        if not c:
            continue
        mc = _re.match(r"^([^：:]{1,16})[：:]\s*(.+)$", c)
        if mc:
            loc, body = mc.group(1).strip(), mc.group(2)
            found = [nm for nm in names if nm in body]
            found.sort(key=lambda nm: body.find(nm))
            if found:
                mapping.append("%s：%s" % (loc, "、".join(found)))
    if mapping:
        new_seg = "【开头状态】" + "；".join(mapping) + "。朝向、姿态与景别以首帧为准。"
    else:
        new_seg = "【开头状态】画面内人物站位、朝向与景别以首帧为准。"
    return p[:si] + new_seg + tail[end_len:]


def adapt_prompt_for_first_frame(prompt: str, slot: int = 0) -> str:
    """把旧版「尾帧仅作参考、不复刻构图」提示词改成适配硬首帧 first_frame 的表述，并加首帧约束。
    prev_tail 槽固定为最后一个 <Picture N>；Tela 会把 first_frame 追加为同一个末尾 <Picture N>。"""
    p = str(prompt or "")
    pic = "<Picture %s>" % slot if slot else "首帧"
    p = _re.sub(
        r"中的上一镜结束帧，仅承接人物姿态、站位朝向、衣饰状态、道具位置与光线时刻；不复刻其景别、构图和虚化背景，场景空间、光色与布局以\s*<Picture 1>\s*为准。",
        "本镜硬首帧（上一镜结束帧）：起始画面严格保持其人物站位/朝向、姿态、衣饰状态、道具位置、景别、构图、场景布局与光线时刻；"
        "场景外观可参考 <Picture 1>，但不得改变首帧构图与人物站位；后续动作从该首帧画面自然延续，如需拉远/推近/移动镜头必须在时间线中写出连续运镜过程。",
        p,
    )
    p = _re.sub(
        r"仅承接上一镜尾帧的姿态、道具位置与光线时刻，不沿用其景别与构图\s+from\s+(<Picture \d+>)\.?",
        r"首帧严格承接上一镜尾帧的构图、景别、人物站位与姿态、道具位置与光线时刻 from \1.",
        p,
    )
    # 精简硬首帧映射/继承句（兼容之前写过的长版）
    p = _re.sub(
        r"(<Subject\s+\d+>\s*:\s*<Picture\s+\d+>\s*)本镜硬首帧（上一镜结束帧）：[^\n]*",
        r"\1本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。",
        p, count=1,
    )
    p = _re.sub(
        r"(<Subject\s+\d+>\s*\(贯穿 \[Shot 1\]\)): 首帧严格承接上一镜尾帧[^\n]*? from (<Picture \d+>)\.?",
        r"\1: 首帧承接上一镜尾帧的构图、景别、站位与朝向 from \2.",
        p, count=1,
    )
    marker = "【首帧约束】第 0 帧与 %s 硬首帧完全一致，保持其景别、构图、人物站位、朝向与场景布局。" % pic
    di = p.find("detailed_description:")
    if "【首帧约束】" not in p and di >= 0:
        si = p.find("[Shot 1]", di)
        if si >= 0:
            end = si + len("[Shot 1]")
            p = p[:end] + " " + marker + p[end:]
    elif di >= 0:
        # 旧版长【首帧约束】统一替换成精简句（保留第一句，去掉后面冗长的全程稳定性描述）
        p = _re.sub(r"【首帧约束】[^【\n]*?(?=【|\n)", marker + " ", p, count=1)
    if di >= 0:
        p = _strip_first_frame_start_facing(p)
    return p


def shot_prefill_payload(cfg: dict, proj: dict, sid: str):
    """镜头生视频预填（独立函数，供 /story/prefill 与批量 worker 共用）。返回 (ok, payload_or_error)。"""
    sid = str(sid or "").strip().upper()
    found = _find_shot_in_project(proj, sid)
    if found is None:
        return False, "镜头 %s 不存在" % sid
    refs, missing = [], []
    tail_iid, tail_slot = "", 0
    for r in found.get("refs") or []:
        if not isinstance(r, dict):
            continue
        if _is_prev_tail_ref(r):
            from_sid = _re.sub(r"\s+", "", str(r.get("from_shot") or "")).upper()
            if not from_sid:
                am = _re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").upper())
                from_sid = am.group(1) if am else ""
            media = (proj.get("shot_media") or {}).get(from_sid) or {}
            vid = str(media.get("picked") or "").strip()
            if not vid and isinstance(media.get("videos"), list) and media["videos"]:
                vid = str(media["videos"][-1] or "").strip()
            iid = tail_frame_image(cfg, vid, from_sid) if vid else ""
            if iid and not tail_iid:
                tail_iid = iid
                try:
                    tail_slot = int(r.get("slot") or 0)
                except (TypeError, ValueError):
                    tail_slot = 0
            refs.append({"slot": r.get("slot"), "type": "prev_tail", "from_shot": from_sid,
                         "asset": "TAIL_" + from_sid, "name": "上一镜结束帧（%s）" % (from_sid or "?"),
                         "iid": iid, "vid": vid, "first_frame": bool(iid)})
            if not iid:
                missing.append("上一镜尾帧 %s（需先生成并绑定 %s 成片）" % (from_sid or "?", from_sid or "上一镜"))
            continue
        code = str(r.get("asset") or "").upper()
        a = None
        for g in ("characters", "props", "scenes"):
            for x in ((proj.get("assets") or {}).get(g) or []):
                if isinstance(x, dict) and str(x.get("code") or "").upper() == code:
                    a = x
                    break
            if a:
                break
        iid = (a or {}).get("picked") or ""
        refs.append({"slot": r.get("slot"), "asset": r.get("asset"),
                     "name": (a or {}).get("name") or r.get("name") or "", "iid": iid})
        if not iid:
            missing.append(str(r.get("asset") or ""))
    prompt = found.get("prompt") or ""
    if tail_iid:
        prompt = adapt_prompt_for_first_frame(prompt, tail_slot)
    return True, {"ok": True, "type": "shot", "id": sid, "prompt": prompt,
                  "frames": found.get("frames") or 107, "refs": refs, "missing": missing,
                  "size": project_video_size(proj),
                  "first_frame_iid": tail_iid, "first_frame_slot": tail_slot,
                  "first_frame_mode": bool(tail_iid)}


def _batch_wait_asset_ready(tela_url: str):
    """等 GPU 空闲且生图通道可用；被取消返回 None，通道失效抛 RuntimeError。"""
    while True:
        if _BATCH_CANCEL.is_set():
            return None
        if gen_jobs_public(active_only=True):
            time.sleep(1.0)
            continue
        cfg_now = load_config()
        provider = str(cfg_now.get("image_provider") or "comfyui").strip().lower()
        h = tela_health(tela_url, 1.5)
        if provider == "tela":
            if not h or not h.get("ready"):
                raise RuntimeError("Tela 服务未就绪或已退出，批量生图已中止")
            info = served_info(cfg_now, tela_url) or {}
            if info.get("mode") != "image":
                raise RuntimeError("Tela 已切到视频模型，批量生图已中止")
        if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
            time.sleep(1.5)
            continue
        return cfg_now


def _batch_wait_shot_ready(tela_url: str):
    """等 GPU 空闲且 tela 视频通道可用；被取消返回 None，通道失效抛 RuntimeError。"""
    health_fail = 0
    while True:
        if _BATCH_CANCEL.is_set():
            return None
        if gen_jobs_public(active_only=True):
            time.sleep(1.0)
            continue
        h = tela_health(tela_url, 2.5)
        if not h:
            # 视频生成占用 GPU 时 /health 偶发超过超时很常见，不能一次超时就中断整批
            health_fail += 1
            if health_fail >= 12:
                raise RuntimeError("Tela 服务无响应，批量生视频已中止")
            time.sleep(1.5)
            continue
        health_fail = 0
        if h.get("ready"):
            cfg_now = load_config()
            info = served_info(cfg_now, tela_url) or {}
            if info.get("mode") == "image" or "ideogram" in str(info.get("checkpoint") or "").lower():
                raise RuntimeError("Tela 已切到图片模型，批量生视频已中止")
            if int(h.get("jobs_in_progress") or 0) == 0 and int(h.get("jobs_queued") or 0) == 0:
                return cfg_now
        time.sleep(1.5)


def _batch_asset_worker(pid: str, tela_url: str) -> None:
    data = _batch_snapshot() or {}
    items = data.get("items") or []
    if not items:
        _batch_finish("failed", "批量生图初始化失败：队列为空")
        return
    try:
        for idx, it in enumerate(items):
            if _BATCH_CANCEL.is_set():
                break
            code = it.get("key") or ""
            _batch_patch_item(idx, status="running", progress=0, stage="准备中")
            try:
                proj = normalize_story_project(load_story_project(pid))
                asset = None
                for g in ("characters", "props", "scenes"):
                    for x in ((proj.get("assets") or {}).get(g) or []):
                        if isinstance(x, dict) and str(x.get("code") or "").upper() == code.upper():
                            asset = x
                            break
                    if asset:
                        break
                if not asset:
                    _batch_patch_item(idx, status="failed", error="资产已不存在")
                    continue
                if str(asset.get("picked") or "").strip():
                    _batch_patch_item(idx, status="skipped", stage="已有主图", error="已有主图")
                    continue
                raw_prompt = str(asset.get("image_prompt") or "").strip()
                group = asset_group_for_code(code)
                if not normalize_asset_prompt(raw_prompt, group, proj=proj, code=code, name=asset.get("name") or ""):
                    _batch_patch_item(idx, status="failed", error="提示词为空")
                    continue
                cfg_now = _batch_wait_asset_ready(tela_url)
                if cfg_now is None:
                    break
                size = asset_aspect_info(proj, group)["size"]
                body = {"prompt": raw_prompt, "size": size,
                        "owner": {"type": "asset", "code": code.upper(), "project": pid}}
                status, payload = gen_image_submit(cfg_now, tela_url, body)
                if status != 200 or not payload.get("ok"):
                    _batch_patch_item(idx, status="failed",
                                      error=str(payload.get("error") or ("HTTP %s" % status)))
                    continue
                job = payload.get("job") or {}
                jid = job.get("id") or ""
                if not jid:
                    _batch_patch_item(idx, status="failed", error="生图任务提交后没有返回任务号")
                    continue
                _batch_patch_item(idx, job=jid, stage="生图中")
                t0 = time.time()
                while True:
                    if time.time() - t0 > 1800:
                        _batch_patch_item(idx, status="failed", error="等待生图超时（30 分钟）")
                        break
                    j = _gen_job_get(jid)
                    st = (j or {}).get("status")
                    if st == "done":
                        res = (j or {}).get("result") or {}
                        if res.get("bind_error"):
                            _batch_patch_item(idx, status="failed", iid=res.get("iid") or "",
                                              error="已出图但回填失败：%s" % res.get("bind_error"))
                        else:
                            _batch_patch_item(idx, status="done", progress=100, stage="完成",
                                              iid=res.get("iid") or res.get("id") or "")
                        break
                    if st == "failed":
                        _batch_patch_item(idx, status="failed", error=(j or {}).get("error") or "生图失败")
                        break
                    _batch_patch_item(idx, progress=max(1, int((j or {}).get("progress") or 0)),
                                      stage=(j or {}).get("stage") or "生图中")
                    time.sleep(0.5)
            except RuntimeError:
                raise
            except Exception as exc:
                _batch_patch_item(idx, status="failed", error="%s: %s" % (exc.__class__.__name__, exc))
        if _BATCH_CANCEL.is_set():
            _batch_finish("cancelled")
        else:
            _batch_finish("done")
    except RuntimeError as exc:
        _batch_finish("failed", str(exc))
    except Exception as exc:
        _batch_finish("failed", "%s: %s" % (exc.__class__.__name__, exc))


def _batch_shot_worker(pid: str, tela_url: str) -> None:
    data = _batch_snapshot() or {}
    items = data.get("items") or []
    if not items:
        _batch_finish("failed", "批量生视频初始化失败：队列为空")
        return
    try:
        for idx, it in enumerate(items):
            if _BATCH_CANCEL.is_set():
                break
            sid = it.get("key") or ""
            _batch_patch_item(idx, status="running", progress=0, stage="准备参考素材")
            try:
                proj = normalize_story_project(load_story_project(pid))
                media = (proj.get("shot_media") or {}).get(sid) or {}
                if isinstance(media, dict) and str(media.get("picked") or "").strip():
                    _batch_patch_item(idx, status="skipped", stage="已有成片", error="已有成片")
                    continue
                cfg_now = _batch_wait_shot_ready(tela_url)
                if cfg_now is None:
                    break
                okp, pre = shot_prefill_payload(cfg_now, proj, sid)
                if not okp:
                    _batch_patch_item(idx, status="failed", error=str(pre))
                    continue
                missing = pre.get("missing") or []
                if missing:
                    _batch_patch_item(idx, status="failed",
                                      error="参考图不全：缺 %s" % "、".join(str(x) for x in missing))
                    continue
                prompt = str(pre.get("prompt") or "").strip()
                if not prompt:
                    _batch_patch_item(idx, status="failed", error="分镜提示词为空")
                    continue
                first_iid = str(pre.get("first_frame_iid") or "")
                ref_iids = []
                for r in (pre.get("refs") or []):
                    if not isinstance(r, dict) or not r.get("iid"):
                        continue
                    if first_iid and r.get("type") == "prev_tail":
                        continue
                    ref_iids.append(str(r.get("iid")))
                ref_iids = ref_iids[:9]
                refs_payload = []
                for iid in ref_iids:
                    png, _jp, _pt = image_paths(cfg_now, iid)
                    try:
                        with open(png, "rb") as fh:
                            blob = fh.read()
                    except OSError:
                        blob = b""
                    if not blob:
                        refs_payload = []
                        break
                    refs_payload.append({"data": "data:image/png;base64," + base64.b64encode(blob).decode("ascii"),
                                         "size": "match"})
                if len(refs_payload) != len(ref_iids):
                    _batch_patch_item(idx, status="failed", error="读取参考图文件失败")
                    continue
                first_frame_data = ""
                if first_iid:
                    png_ff, _jp_ff, _pt_ff = image_paths(cfg_now, first_iid)
                    try:
                        with open(png_ff, "rb") as fh:
                            ff_blob = fh.read()
                    except OSError:
                        ff_blob = b""
                    if not ff_blob:
                        _batch_patch_item(idx, status="failed", error="读取上一镜尾帧失败（首帧承接）")
                        continue
                    first_frame_data = "data:image/png;base64," + base64.b64encode(ff_blob).decode("ascii")
                frames = int(pre.get("frames") or 107)
                req_size = str(pre.get("size") or project_video_size(proj))
                _batch_patch_item(idx, stage="提交任务")
                payload = {"prompt": prompt, "refs": refs_payload, "frames": frames,
                           "preview": True, "size": req_size}
                if first_frame_data:
                    payload["first_frame"] = first_frame_data
                try:
                    st, raw = _tela_http_json(tela_url, "POST", "/v1/videos", payload,
                                              _upstream_headers(cfg_now), timeout=90)
                except Exception as exc:
                    _batch_patch_item(idx, status="failed", error="提交视频任务失败：%s" % exc)
                    continue
                try:
                    d = json.loads(raw.decode("utf-8", "replace") or "{}")
                except Exception:
                    d = {}
                # tela serve 提交视频任务返回 HTTP 202 Accepted（带 job id），不是 200，按任意 2xx 处理
                if not (200 <= int(st) < 300) or not d.get("id"):
                    emsg = ""
                    if isinstance(d.get("error"), dict):
                        emsg = str(d["error"].get("message") or d["error"])
                    elif d.get("error"):
                        emsg = str(d.get("error"))
                    _batch_patch_item(idx, status="failed",
                                      error="提交视频任务失败 HTTP %s：%s" % (st, emsg or raw[:200].decode("utf-8", "replace")))
                    continue
                jid = str(d.get("id"))
                owner = {"type": "shot", "shot": sid, "project": pid}
                entry = {"id": jid, "createdAt": d.get("created_at") or int(time.time()), "prompt": prompt,
                         "model": d.get("model") or "", "size": d.get("size") or req_size,
                         "frames": d.get("frames") or frames, "seed": d.get("seed", -1),
                         "status": d.get("status") or "queued", "progress": 0, "error": None,
                         "poster": "", "archived": False, "owner": owner, "bound": False,
                         "first_frame": bool(first_frame_data)}
                _studio_jobs_upsert(entry)
                _batch_patch_item(idx, job=jid, stage="视频生成中")
                t0 = time.time()
                fail_streak = 0
                terminal = ""
                last_status = entry["status"]
                last_job_prog = -1
                final_elapsed = None
                while True:
                    if time.time() - t0 > 7200:
                        _batch_patch_item(idx, status="failed", error="等待视频生成超时（120 分钟）")
                        _studio_jobs_patch(jid, status="failed", error="等待视频生成超时")
                        terminal = "failed"
                        break
                    try:
                        st2, raw2 = _tela_http_json(tela_url, "GET", "/v1/videos/" + jid, None,
                                                    _upstream_headers(cfg_now), timeout=15)
                    except Exception:
                        st2, raw2 = 0, b""
                    if st2 != 200:
                        fail_streak += 1
                        if fail_streak >= 30:
                            _batch_patch_item(idx, status="failed", error="查询视频任务失败（HTTP %s）" % st2)
                            _studio_jobs_patch(jid, status="failed", error="查询视频任务失败（HTTP %s）" % st2)
                            terminal = "failed"
                            break
                        time.sleep(1.5)
                        continue
                    fail_streak = 0
                    try:
                        dj = json.loads(raw2.decode("utf-8", "replace") or "{}")
                    except Exception:
                        dj = {}
                    status = str(dj.get("status") or "")
                    prog = dj.get("progress")
                    try:
                        prog = int(round(float(prog))) if prog is not None else 0
                    except (TypeError, ValueError):
                        prog = 0
                    prog = max(0, min(100, prog))
                    elapsed_now = None
                    if dj.get("elapsed_s") is not None:
                        try:
                            elapsed_now = round(float(dj.get("elapsed_s")), 3)
                        except (TypeError, ValueError):
                            elapsed_now = None
                    if status and (status != last_status or prog >= last_job_prog + 2 or prog >= 100):
                        last_status = status
                        last_job_prog = max(last_job_prog, prog)
                        jp = {"status": status, "progress": prog}
                        if elapsed_now is not None:
                            jp["elapsed"] = elapsed_now
                        _studio_jobs_patch(jid, **jp)
                    if status == "completed":
                        terminal = "completed"
                        final_elapsed = elapsed_now if elapsed_now is not None else round(time.time() - t0, 3)
                        break
                    if status in ("failed", "cancelled"):
                        err_obj = dj.get("error")
                        if isinstance(err_obj, dict):
                            emsg = str(err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False))
                        else:
                            emsg = str(err_obj or ("任务已取消" if status == "cancelled" else "视频生成失败"))
                        _batch_patch_item(idx, status="failed", error=emsg)
                        _studio_jobs_patch(jid, status=status, error=emsg)
                        terminal = "failed"
                        break
                    _batch_patch_item(idx, progress=prog, stage="视频生成中")
                    time.sleep(2.0)
                if terminal != "completed":
                    continue
                # 生成完成：归档成片 -> 自动回填到该镜头
                _batch_patch_item(idx, progress=100, stage="归档成片")
                cfg_now = load_config()
                elapsed = final_elapsed if final_elapsed is not None else round(time.time() - t0, 3)
                meta = {"prompt": prompt, "frames": frames, "model": d.get("model") or "",
                        "size": d.get("size") or req_size, "requested_size": req_size,
                        "elapsed": elapsed, "owner": owner,
                        "first_frame": bool(first_frame_data)}
                try:
                    archive_save_meta(cfg_now, jid, meta)
                except OSError:
                    pass
                _studio_jobs_patch(jid, status="completed", progress=100, elapsed=elapsed)
                ar = archive_fetch(cfg_now, jid, tela_url)
                d_arch = archive_dir(cfg_now)
                mp4, _meta_path, _part_path = _archive_paths(d_arch, jid)
                jpg = archive_poster_path(d_arch, jid)
                if ar.get("started"):
                    deadline = time.time() + 180
                    while time.time() < deadline and not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
                        time.sleep(1.0)
                    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
                        ar = {"ok": False, "error": "等待归档超时"}
                if not ar.get("ok"):
                    err = "成片已生成但归档失败：%s" % (ar.get("error") or "未知错误")
                    _batch_patch_item(idx, status="failed", error=err)
                    _studio_jobs_patch(jid, error=err)
                    continue
                if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                    archive_poster_gen(cfg_now, jid)
                okb, pb = bind_shot_media(cfg_now, sid, jid, True, pid)
                if not okb:
                    _batch_patch_item(idx, status="failed",
                                      error="成片已归档但回填镜头失败：%s" % ((pb or {}).get("error") or ""))
                    continue
                try:
                    archive_save_meta(cfg_now, jid, {"elapsed": elapsed})
                except OSError:
                    pass
                _studio_jobs_patch(jid, archived=True, bound=True, status="completed", progress=100,
                                   error=None, elapsed=elapsed)
                _batch_patch_item(idx, status="done", progress=100, stage="完成", vid=jid, elapsed=elapsed)
            except RuntimeError:
                raise
            except Exception as exc:
                _batch_patch_item(idx, status="failed", error="%s: %s" % (exc.__class__.__name__, exc))
        if _BATCH_CANCEL.is_set():
            _batch_finish("cancelled")
        else:
            _batch_finish("done")
    except RuntimeError as exc:
        _batch_finish("failed", str(exc))
    except Exception as exc:
        _batch_finish("failed", "%s: %s" % (exc.__class__.__name__, exc))


def _collect_pending_shot_items(proj: dict, scene_filter: str = "") -> tuple:
    """收集还要生成视频的分镜：已有成片（picked）或提示词为空的跳过；
    scene_filter 非空时只收该场次的分镜（一键生成视频按当前选中场次的范围跑）。"""
    scene_filter = str(scene_filter or "").strip().upper()
    scenes = [sc for sc in (proj.get("scenes") or []) if isinstance(sc, dict)]
    if scene_filter:
        scenes = [sc for sc in scenes
                  if str(sc.get("id") or sc.get("sid") or "").strip().upper() == scene_filter]
        if not scenes:
            return None, 0, "场次 %s 不存在" % scene_filter
    items, skipped_pre = [], 0
    shot_media = proj.get("shot_media") or {}
    for sc in scenes:
        sc_id = str(sc.get("id") or sc.get("sid") or "")
        for s in sc.get("shots") or []:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "").strip().upper()
            if not sid:
                continue
            media = shot_media.get(sid) or {}
            if isinstance(media, dict) and str(media.get("picked") or "").strip():
                skipped_pre += 1
                continue
            if not str(s.get("prompt") or "").strip():
                skipped_pre += 1
                continue
            items.append({"key": sid, "name": str(s.get("title") or s.get("name") or ""),
                          "scene": sc_id,
                          "status": "pending", "progress": 0, "stage": "", "error": ""})
    return items, skipped_pre, ""


def batch_start(cfg: dict, tela_url: str, body: dict) -> tuple:
    kind = str((body or {}).get("kind") or "").strip()
    if kind not in BATCH_KIND_LABEL:
        return 400, {"ok": False, "error": "kind 只支持 asset_image / shot_video"}
    pid = str((body or {}).get("project") or "").strip() or active_project_id()
    if not _valid_project_id(pid) or not os.path.isfile(_project_path(pid)):
        return 404, {"ok": False, "error": "项目不存在"}
    with BATCH_LOCK:
        cur = _batch_read()
        if isinstance(cur, dict) and cur.get("status") == "running":
            return 409, {"ok": False, "error": "已有批量任务在运行（%s），等它结束或先取消"
                         % BATCH_KIND_LABEL.get(cur.get("kind"), cur.get("kind") or "")}
        gen_running = gen_jobs_public(active_only=True)
        h = tela_health(tela_url, 2.0)
        if kind == "asset_image":
            if gen_running:
                return 409, {"ok": False, "error": "已有图片正在生成，等它跑完再一键生图"}
            provider = str(cfg.get("image_provider") or "comfyui").strip().lower()
            if provider == "tela":
                if not h or not h.get("ready"):
                    return 409, {"ok": False, "error": "Tela 服务还没就绪，等模型加载完再一键生图"}
                info = served_info(cfg, tela_url) or {}
                if info.get("mode") != "image":
                    return 409, {"ok": False, "error": "当前 Tela 加载的是视频模型，请先切到图片模型（Ideogram），或把生图引擎切到 ComfyUI"}
            else:
                p = comfy_ping(cfg)
                if not p.get("ok"):
                    return 409, {"ok": False, "error": p.get("error") or "连不上 ComfyUI"}
            if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
                return 409, {"ok": False, "error": "当前有视频任务在跑，等它结束再一键生图"}
            proj = normalize_story_project(load_story_project(pid))
            ad = proj.get("assets") or {}
            items, skipped_pre = [], 0
            for g in ("characters", "props", "scenes"):
                for a in (ad.get(g) or []):
                    if not isinstance(a, dict):
                        continue
                    code = str(a.get("code") or "").strip().upper()
                    if not code:
                        continue
                    if str(a.get("picked") or "").strip():
                        skipped_pre += 1
                        continue
                    if not normalize_asset_prompt(a.get("image_prompt") or "", g, proj=proj, code=code, name=a.get("name") or ""):
                        skipped_pre += 1
                        continue
                    items.append({"key": code, "name": str(a.get("name") or ""), "group": g,
                                  "status": "pending", "progress": 0, "stage": "", "error": ""})
            if not items:
                return 400, {"ok": False, "error": "没有需要生图的资产（都已有主图或提示词为空）"}
            data = {"kind": kind, "project": pid, "status": "running", "items": items,
                    "skippedPre": skipped_pre, "skippedNote": "已有主图/空提示词 %d 个" % skipped_pre,
                    "current": "", "error": "", "cancelRequested": False,
                    "startedAt": int(time.time()), "updatedAt": int(time.time()), "finishedAt": 0}
            _batch_recount(data)
            _batch_write(data)
            _BATCH_CANCEL.clear()
            threading.Thread(target=_batch_asset_worker, args=(pid, tela_url), daemon=True).start()
            return 200, {"ok": True, "batch": _batch_snapshot()}

        # shot_video
        if gen_running:
            return 409, {"ok": False, "error": "有图片正在生成，等它跑完再一键生成视频（GPU 一次只跑一个）"}
        if not h or not h.get("ready"):
            return 409, {"ok": False, "error": "Tela 服务还没就绪，等模型加载完再一键生成视频"}
        info = served_info(cfg, tela_url) or {}
        if info.get("mode") == "image" or "ideogram" in str(info.get("checkpoint") or "").lower():
            return 409, {"ok": False, "error": "当前 Tela 加载的是图片模型，请先切到视频模型（MiniMax H3）"}
        if int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0:
            return 409, {"ok": False, "error": "当前有视频任务在跑，等它结束再一键生成"}
        proj = normalize_story_project(load_story_project(pid))
        scene_filter = str((body or {}).get("scene") or (body or {}).get("scene_id") or "").strip().upper()
        items, skipped_pre, scene_err = _collect_pending_shot_items(proj, scene_filter)
        if scene_err:
            return 400, {"ok": False, "error": scene_err}
        if not items:
            if scene_filter:
                return 400, {"ok": False, "error": "场次 %s 没有需要生成视频的分镜（都已有成片或还没有分镜）" % scene_filter}
            return 400, {"ok": False, "error": "没有需要生成视频的分镜（都已有成片或还没有分镜）"}
        scope = ("场次 %s · " % scene_filter) if scene_filter else ""
        data = {"kind": kind, "project": pid, "scene": scene_filter, "status": "running", "items": items,
                "skippedPre": skipped_pre, "skippedNote": scope + ("已有成片 %d 镜" % skipped_pre),
                "current": "", "error": "", "cancelRequested": False,
                "startedAt": int(time.time()), "updatedAt": int(time.time()), "finishedAt": 0}
        _batch_recount(data)
        _batch_write(data)
        _BATCH_CANCEL.clear()
        threading.Thread(target=_batch_shot_worker, args=(pid, tela_url), daemon=True).start()
        return 200, {"ok": True, "batch": _batch_snapshot()}

# ============================================================
# HTTP 处理
# ============================================================
class StudioHTTPServer(ThreadingHTTPServer):
    """客户端刷新/锁屏/断网导致的连接中止属正常现象，不打印整段 traceback。"""
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054, 10058):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TelaStudio/2.0"

    tela_url = "http://127.0.0.1:8765"
    cfg = None

    def log_message(self, fmt, *args):
        pass

    # ---------- 基础输出 ----------
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-API-Key, X-Request-Id")
        self.send_header("Access-Control-Max-Age", "86400")

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
        except ValueError:
            return {}

    # ---------- 路由 ----------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors()
        self.end_headers()

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("HEAD")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method):
        path = urlsplit(self.path).path
        if path.startswith(STUDIO_PREFIX):
            self._studio(method, path)
        elif path.startswith(PROXY_PREFIX):
            self._proxy(method)
        else:
            self._static(method)

    # ---------- /__studio/* ----------
    def _studio(self, method, path):
        cfg = self.cfg
        if path == "/__studio/ping":
            self._json(200, {"ok": True, "app": APP_ID, "entry": self.tela_url})
            return

        # ---------- 多项目：列表 / 新建 / 切换 / 重命名 / 删除 ----------
        if path == "/__studio/projects":
            if method == "POST":
                data = self._read_body()
                if not isinstance(data, dict):
                    data = {}
                proj = create_project(data.get("name") or "", data.get("theme") or "", data.get("style") or "",
                                      data.get("aspect") or "")
                _write_active_project(proj["id"])
                self._json(200, {"ok": True, "active": proj["id"], "summary": _project_summary(proj["id"], proj),
                                 "project": normalize_story_project(load_story_project(proj["id"])),
                                 "projects": list_projects()})
            else:
                self._json(200, {"ok": True, "active": active_project_id(), "projects": list_projects()})
            return

        if path == "/__studio/projects/active":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            data = self._read_body()
            pid = str((data or {}).get("id") or "").strip()
            if not set_active_project(pid):
                self._json(404, {"ok": False, "error": "项目不存在：%s" % pid})
                return
            self._json(200, {"ok": True, "active": pid, "project": normalize_story_project(load_story_project(pid)),
                             "projects": list_projects()})
            return

        if path == "/__studio/projects/rename":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            data = self._read_body()
            if not isinstance(data, dict):
                data = {}
            pid = str(data.get("id") or active_project_id()).strip()
            item = rename_project(pid, data.get("name"))
            if item is None:
                self._json(404, {"ok": False, "error": "项目不存在：%s" % pid})
                return
            self._json(200, {"ok": True, "summary": item, "projects": list_projects()})
            return

        if path.startswith("/__studio/projects/"):
            pid = path[len("/__studio/projects/"):].strip("/")
            if method == "DELETE":
                ok, err = delete_project(pid)
                if not ok:
                    self._json(404, {"ok": False, "error": err})
                    return
                self._json(200, {"ok": True, "active": active_project_id(), "projects": list_projects()})
                return
            if method == "GET":
                if not _valid_project_id(pid) or _read_project_raw(pid) is None:
                    self._json(404, {"ok": False, "error": "项目不存在"})
                    return
                self._json(200, {"ok": True, "project": normalize_story_project(load_story_project(pid)),
                                 "summary": _project_summary(pid)})
                return
            self._json(405, {"ok": False, "error": "method not allowed"})
            return

        if path == "/__studio/config":
            if method == "POST":
                data = self._read_body()
                if not isinstance(data, dict):
                    data = {}
                for key in ("tela_exe", "listen", "output_dir", "archive_dir", "api_key"):
                    if key in data and isinstance(data[key], str):
                        cfg[key] = data[key].strip()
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
                    # 旧前端/旧脚本：顶层 checkpoint / extra_args 属于视频模型（原来唯一的模型）
                    if isinstance(data.get("checkpoint"), str):
                        models.setdefault("video", {"checkpoint": "", "extra_args": ""})["checkpoint"] = data["checkpoint"].strip()
                    if isinstance(data.get("extra_args"), str):
                        models.setdefault("video", {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
                if data.get("active_mode") in ("video", "image"):
                    cfg["active_mode"] = data["active_mode"]
                # 生图适配器：image_provider = comfyui | tela；comfyui 为 ComfyUI 连接/模型参数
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
                if any(k in data for k in ("tela_exe", "listen")):
                    _TELA_VERSION_CACHE.update(key="", version="")
                with LOCK:
                    STATE["error"] = ""
                self._json(200, {"ok": True, "config": cfg})
            else:
                self._json(200, {"ok": True, "config": cfg, "config_path": CONFIG_PATH})
            return

        if path == "/__studio/models":
            self._json(200, models_overview(cfg, self.tela_url))
            return

        if path == "/__studio/loras":
            self._json(200, {"ok": True, "roots": model_roots(cfg), "loras": list_loras(cfg)})
            return

        if path == "/__studio/styles":
            self._json(200, styles_payload())
            return

        if path == "/__studio/comfy/status":
            if method == "POST":
                data = self._read_body()
                if isinstance(data, dict):
                    if isinstance(data.get("base_url"), str) and data["base_url"].strip():
                        cur = cfg.get("comfyui") if isinstance(cfg.get("comfyui"), dict) else dict(COMFY_DEFAULTS)
                        cur["base_url"] = data["base_url"].strip()
                        cfg["comfyui"] = cur
                        cfg = _normalize_image_provider(cfg, cfg)
                        save_config(cfg)
            res = comfy_ping(cfg)
            res.update({"image_provider": cfg.get("image_provider") or "comfyui", "comfyui": comfy_cfg(cfg),
                        "has_template": True, "t2i_only": True})
            self._json(200, res)
            return

        if path == "/__studio/gen/image":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            data = self._read_body()
            status, payload = gen_image_submit(cfg, self.tela_url, data if isinstance(data, dict) else {})
            self._json(status, payload)
            return

        if path == "/__studio/gen/jobs":
            qs = parse_qs(urlsplit(self.path).query)
            active_only = (qs.get("active") or [""])[0] in ("1", "true")
            self._json(200, {"ok": True, "jobs": gen_jobs_public(active_only=active_only),
                             "image_provider": cfg.get("image_provider") or "comfyui"})
            return

        if path == "/__studio/batch":
            self._json(200, {"ok": True, "batch": _batch_snapshot()})
            return

        if path == "/__studio/batch/start":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            data = self._read_body()
            status, payload = batch_start(cfg, self.tela_url, data if isinstance(data, dict) else {})
            self._json(status, payload)
            return

        if path == "/__studio/batch/cancel":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            _BATCH_CANCEL.set()
            with BATCH_LOCK:
                d = _batch_read()
                if isinstance(d, dict) and d.get("status") == "running":
                    d["cancelRequested"] = True
                    _batch_write(d)
            self._json(200, {"ok": True, "batch": _batch_snapshot()})
            return

        if path == "/__studio/switch-model":
            if method != "POST":
                self._json(405, {"ok": False, "error": "use POST"})
                return
            data = self._read_body()
            if not isinstance(data, dict):
                data = {}
            mode = data.get("mode")
            if mode not in ("image", "video"):
                self._json(400, {"ok": False, "error": "mode 必须是 video 或 image"})
                return
            h = tela_health(self.tela_url)
            if h and (int(h.get("jobs_in_progress") or 0) > 0 or int(h.get("jobs_queued") or 0) > 0):
                self._json(409, {"ok": False, "busy": True,
                                 "error": "当前有任务在跑（队列 %s / 进行中 %s），等它结束再切换模型"
                                          % (h.get("jobs_queued", 0), h.get("jobs_in_progress", 0))})
                return
            if mode == "image":
                st = image_stack_status(cfg)
                if not st["ready"]:
                    miss = "、".join(x["subdir"] + "\\" + x["want"] for x in st["missing"])
                    self._json(409, {"ok": False, "need_download": True, "image": st,
                                     "error": "图片模型 Ideogram 4.6 还没下载完整，缺少：" + miss})
                    return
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
                        self._json(409, {"ok": False, "error": "找不到视频模型文件：%s（可能没下完整或被移动）" % ckpt})
                        return
                else:
                    self._json(409, {"ok": False, "error": "还没配置视频模型 checkpoint，请先到「设置 → 服务 → 视频模型」里选择"})
                    return
            cfg["active_mode"] = mode
            sync_active_fields(cfg)
            save_config(cfg)
            stop_res = stop_serve(cfg, self.tela_url)
            if not stop_res.get("ok"):
                self._json(500, {"ok": False, "error": stop_res.get("error") or "卸载旧模型失败"})
                return
            time.sleep(0.6)
            result = start_serve(cfg, self.tela_url)
            result.update({"mode": mode, "checkpoint": ckpt, "phase": STATE["phase"],
                           "unloaded": stop_res.get("note", "")})
            self._json(200 if result.get("ok") else 409, result)
            return

        if path == "/__studio/ui-state":
            if method == "POST":
                data = self._read_body()
                if not isinstance(data, dict):
                    self._json(400, {"ok": False, "error": "body must be object"})
                    return
                state = save_ui_state(data)
                self._json(200, {"ok": True, "state": state})
            else:
                self._json(200, {"ok": True, "state": load_ui_state(), "path": UI_STATE_PATH})
            return

        if path == "/__studio/jobs":
            if method in ("PUT", "POST"):
                data = self._read_body()
                if not isinstance(data, (dict, list)):
                    self._json(400, {"ok": False, "error": "body must be object or list"})
                    return
                saved = jobs_merge_client(data)
                self._json(200, {"ok": True, "count": len(saved["jobs"]), "added": saved.get("_added", 0),
                                 "updated_at": saved["updated_at"]})
            else:
                try:
                    reconcile_video_jobs(cfg, self.tela_url)
                except Exception:
                    pass
                data = jobs_load()
                data["ok"] = True
                data["path"] = JOBS_PATH
                self._json(200, data)
            return

        if path == "/__studio/draft":
            if method in ("PUT", "POST"):
                data = self._read_body()
                if not isinstance(data, dict):
                    self._json(400, {"ok": False, "error": "body must be object"})
                    return
                self._json(200, {"ok": True, "draft": draft_save(data)})
            else:
                self._json(200, {"ok": True, "draft": draft_load(), "dir": DRAFT_DIR})
            return

        if path.startswith("/__studio/draft/file/"):
            self._draft_file(method, path)
            return

        if path == "/__studio/images":
            if method == "POST":
                data = self._read_body()
                try:
                    item = image_save(cfg, data)
                except ValueError as exc:
                    self._json(400, {"ok": False, "error": str(exc)})
                    return
                self._json(200, {"ok": True, "item": item})
            else:
                self._json(200, {"ok": True, "dir": images_dir(cfg), "data": images_list(cfg)})
            return

        if path.startswith("/__studio/images/"):
            self._image(method, path)
            return

        if path == "/__studio/checkpoints":
            self._json(200, {"ok": True, "data": list_checkpoints(cfg)})
            return

        if path == "/__studio/status":
            h = tela_health(self.tela_url)
            model_info = served_info(cfg, self.tela_url)   # 注意：内部会拿 LOCK，必须在 with LOCK 之外调用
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
                    "uptime_s": round(time.time() - STATE["started_at"], 1) if STATE["started_at"] and alive else None,
                    "health": h,
                    "tela_version": (h or {}).get("version") or "",
                    "tela_abi": (h or {}).get("abi_version"),
                    "config": cfg,
                    "active_mode": cfg.get("active_mode") or "video",
                    "model": model_info,
                    "log_tail": read_log_tail(40) if phase in ("failed", "starting") else "",
                }
            self._json(200, payload)
            return

        if path == "/__studio/update/status":
            qs = parse_qs(urlsplit(self.path).query)
            force = (qs.get("force") or [""])[0].lower() in ("1", "true", "yes")
            if force:
                try:
                    update_check(cfg, force=True)
                except UpdateError as exc:
                    self._json(502, {"ok": False, "error": str(exc)})
                    return
            self._json(200, update_status_payload(cfg))
            return

        if path == "/__studio/update/upgrade":
            if method != "POST":
                self._json(405, {"ok": False, "error": "POST only"})
                return
            status, payload = begin_tela_update(cfg, self.tela_url)
            self._json(status, payload)
            return

        if path == "/__studio/start":
            data = self._read_body()
            if not isinstance(data, dict):
                data = {}
            for key in ("listen", "output_dir", "archive_dir", "api_key"):
                if data.get(key):
                    cfg[key] = str(data[key]).strip()
            if isinstance(data.get("extra_args"), str):
                cfg.setdefault("models", {}).setdefault(cfg.get("active_mode") or "video", {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
            if data.get("checkpoint"):
                ck = str(data["checkpoint"]).strip()
                mode = mode_for_checkpoint(ck)
                cfg.setdefault("models", {}).setdefault(mode, {"checkpoint": "", "extra_args": ""})["checkpoint"] = ck
                cfg["active_mode"] = mode
            sync_active_fields(cfg)
            save_config(cfg)
            result = start_serve(cfg, self.tela_url)
            result["phase"] = STATE["phase"]
            self._json(200 if result.get("ok") else 409, result)
            return

        if path == "/__studio/stop":
            self._json(200, stop_serve(cfg, self.tela_url))
            return

        if path == "/__studio/restart":
            data = self._read_body()
            if isinstance(data, dict):
                for key in ("tela_exe", "listen", "output_dir", "archive_dir", "api_key"):
                    if key in data and isinstance(data[key], str):
                        cfg[key] = data[key].strip()
                if data.get("checkpoint"):
                    ck = str(data["checkpoint"]).strip()
                    mode = mode_for_checkpoint(ck)
                    cfg.setdefault("models", {}).setdefault(mode, {"checkpoint": "", "extra_args": ""})["checkpoint"] = ck
                    cfg["active_mode"] = mode
                if isinstance(data.get("extra_args"), str):
                    cfg.setdefault("models", {}).setdefault(cfg.get("active_mode") or "video", {"checkpoint": "", "extra_args": ""})["extra_args"] = data["extra_args"].strip()
                save_config(cfg)
                _TELA_VERSION_CACHE.update(key="", version="")
            stop_serve(cfg, self.tela_url)
            time.sleep(1.0)
            result = start_serve(cfg, self.tela_url)
            result["phase"] = STATE["phase"]
            self._json(200 if result.get("ok") else 409, result)
            return

        if path == "/__studio/logs":
            qs = parse_qs(urlsplit(self.path).query)
            tail = int((qs.get("tail") or ["80"])[0])
            self._json(200, {"ok": True, "path": LOG_PATH, "text": read_log_tail(tail)})
            return

        if path == "/__studio/open-browser":
            webbrowser.open(self.tela_url and "http://127.0.0.1:%d/" % self.server.server_port)
            self._json(200, {"ok": True})
            return

        if path == "/__studio/archive":
            self._json(200, {"ok": True, "dir": archive_dir(cfg), "data": archive_list(cfg)})
            return

        if path == "/__studio/open-dir":
            d = archive_dir(cfg)
            try:
                if os.name == "nt":
                    os.startfile(d)  # type: ignore[attr-defined]
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", d])
                else:
                    subprocess.Popen(["xdg-open", d])
                self._json(200, {"ok": True, "dir": d})
            except Exception as exc:
                self._json(500, {"ok": False, "error": str(exc), "dir": d})
            return

        if path == "/__studio/llm":
            if method == "GET":
                c = llm_cfg(cfg)
                self._json(200, {"ok": True, "provider": c["provider"], "base_url": c["base_url"],
                                 "model": c["model"], "temperature": c["temperature"],
                                 "reasoning_effort": c["reasoning_effort"],
                                 "has_key": bool(c["api_key"]),
                                 "key_tail": c["api_key"][-4:] if c["api_key"] else "",
                                 "presets": LLM_PRESETS})
            elif method == "POST":
                data = self._read_body()
                if not isinstance(data, dict):
                    data = {}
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
                self._json(200, {"ok": True})
            return

        if path == "/__studio/llm/chat":
            self._llm_chat(method)
            return

        if path == "/__studio/story":
            if method == "GET":
                self._json(200, {"ok": True, "project": normalize_story_project(load_story_project())})
            elif method == "PUT":
                data = self._read_body()
                if not isinstance(data, dict):
                    data = {}
                proj = load_story_project()
                if isinstance(data.get("theme"), str):
                    proj["theme"] = data["theme"]
                if isinstance(data.get("name"), str) and data["name"].strip():
                    proj["name"] = data["name"].strip()[:60]
                if isinstance(data.get("outline"), str):
                    proj["outline"] = data["outline"]
                if isinstance(data.get("title"), str):
                    proj["title"] = data["title"][:80]
                if isinstance(data.get("scenes"), list):
                    proj["scenes"] = data["scenes"]
                if isinstance(data.get("speakers"), list):
                    proj["speakers"] = data["speakers"]
                if isinstance(data.get("assets"), dict):
                    proj["assets"] = data["assets"]
                if isinstance(data.get("shot_media"), dict):
                    proj["shot_media"] = data["shot_media"]
                if isinstance(data.get("style"), str) and style_card(data["style"].strip()):
                    proj["style"] = data["style"].strip()
                if isinstance(data.get("aspect"), str) and data["aspect"].strip() in PROJECT_ASPECT_INFO:
                    proj["aspect"] = data["aspect"].strip()
                try:
                    save_story_project(proj)
                except RuntimeError as exc:
                    self._json(409, {"ok": False, "error": str(exc)})
                    return
                self._json(200, {"ok": True, "updated_at": proj["updated_at"]})
            else:
                self._json(405, {"ok": False, "error": "method not allowed"})
            return

        if path.startswith("/__studio/story/export"):
            typ = "storyboard"
            scene_filter = ""
            try:
                qs = parse_qs(urlsplit(self.path).query)
                typ = (qs.get("type") or ["storyboard"])[0]
                scene_filter = (qs.get("scene") or [""])[0].strip().upper()
            except Exception:
                pass
            proj = normalize_story_project(load_story_project())
            has_shots = bool(proj.get("scenes")) and any(
                isinstance(sc, dict) and sc.get("shots") for sc in proj["scenes"])
            if typ == "assets":
                md = _render_assets_md(proj)
                fname = "%s_资产库_V3.md" % (proj.get("title") or "未命名")
            else:
                if not has_shots:
                    self._json(404, {"ok": False, "error": "还没有分镜，先在分镜页生成"})
                    return
                md = _render_storyboard_md(proj, only_scene=scene_filter or None)
                fname = "%s_%s分镜提示词_V3.md" % (proj.get("title") or "未命名",
                                                 (scene_filter + "_") if scene_filter else "")
            body = md.encode("utf-8")
            from urllib.parse import quote as _q
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition",
                             "attachment; filename*=UTF-8''%s" % _q(fname))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/__studio/outline/stream":
            self._outline_stream(method)
            return

        if path == "/__studio/scene/stream":
            self._scene_stream(method)
            return

        if path == "/__studio/storyboard/stream":
            self._scene_storyboard_stream(method)
            return

        if path == "/__studio/story/asset-image":
            self._bind_asset_image(method)
            return

        if path == "/__studio/story/shot-media":
            self._bind_shot_media(method)
            return

        if path == "/__studio/story/prefill":
            self._story_prefill(method)
            return

        if path == "/__studio/compose" or path.startswith("/__studio/compose/"):
            self._compose(method, path)
            return

        if path.startswith("/__studio/archive/"):
            self._archive(method, path)
            return

        self._json(404, {"ok": False, "error": "unknown studio endpoint"})

    # ---------- 创作间：LLM 对话（SSE 流式） ----------
    def _llm_chat(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        if not isinstance(data, dict):
            data = {}
        msgs = data.get("messages")
        if not isinstance(msgs, list) or not msgs:
            self._json(400, {"ok": False, "error": "messages required"})
            return
        c = llm_cfg(self.cfg)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.close_connection = True
        self.end_headers()

        def emit(obj):
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        try:
            if c["provider"] == "mock":
                text = str(data.get("mock_text") or MOCK_STORY)
                for i in range(0, len(text), 8):
                    emit({"delta": text[i:i + 8]})
                    time.sleep(0.02)
            else:
                for ev in _llm_stream_events(c, msgs, data.get("temperature"), data.get("max_tokens") or 2048,
                                             effort=data.get("reasoning_effort")):
                    emit(ev)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            try:
                emit({"error": str(exc)})
            except Exception:
                pass
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass

    # ---------- 创作间 2.0：大纲生成（SSE 流式） ----------
    def _outline_stream(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        theme = str((data or {}).get("theme") or "").strip()
        if not theme:
            self._json(400, {"ok": False, "error": "先输入主题或原著要求"})
            return
        pid = active_project_id()
        c = llm_cfg(self.cfg)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.close_connection = True
        self.end_headers()

        def emit(obj):
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        try:
            if c["provider"] == "mock":
                text = MOCK_OUTLINE_TEXT
                for i in range(0, len(text), 10):
                    emit({"delta": text[i:i + 10]})
                    time.sleep(0.02)
            else:
                messages = [
                    {"role": "system", "content": OUTLINE_SYSTEM},
                    {"role": "user", "content": "【主题/原著要求】\n" + theme + "\n\n请输出分场大纲。"},
                ]
                text = ""
                for ev in _llm_stream_events(c, messages, data.get("temperature"), 4096,
                                             effort=data.get("reasoning_effort")):
                    if "error" in ev:
                        emit({"error": ev["error"]})
                        text = ""
                        break
                    if "note" in ev:
                        emit({"note": ev["note"]})
                        continue
                    if ev.get("delta"):
                        text += ev["delta"]
                        emit({"delta": ev["delta"]})
                if not text:
                    raise ValueError("LLM 未返回内容")
            title, scenes = _parse_outline(text)
            if not scenes:
                raise ValueError("大纲里没解析出任何场次（每行需要 S01｜场名｜梗概 格式）")
            proj = load_story_project(pid)
            proj["theme"] = theme
            proj["outline"] = text
            proj["title"] = title or "未命名"
            if not str(proj.get("name") or "").strip() or proj.get("name") in ("未命名项目", "我的第一个项目"):
                proj["name"] = (title or "未命名项目")[:60]
            proj["scenes"] = scenes
            save_story_project(proj, pid)
            emit({"outline": text, "title": proj["title"], "name": proj.get("name") or proj["title"],
                  "scenes": scenes, "mock": c["provider"] == "mock"})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            try:
                emit({"error": str(exc)})
            except Exception:
                pass
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass

    # ---------- 创作间 2.0：单场剧本生成（SSE 流式） ----------
    def _scene_stream(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        try:
            idx = int((data or {}).get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        pid = active_project_id()
        proj = load_story_project(pid)
        scenes = proj.get("scenes") or []
        if idx < 0 or idx >= len(scenes):
            self._json(400, {"ok": False, "error": "场次序号无效（先在项目页生成大纲）"})
            return
        scene = scenes[idx]
        c = llm_cfg(self.cfg)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.close_connection = True
        self.end_headers()

        def emit(obj):
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        def save_script(text):
            p2 = load_story_project(pid)
            if 0 <= idx < len(p2.get("scenes") or []):
                p2["scenes"][idx]["script"] = text
                p2["scenes"][idx]["generated"] = bool(text.strip())
                save_story_project(p2, pid)

        try:
            prev = scenes[idx - 1] if idx > 0 else None
            nxt = scenes[idx + 1] if idx + 1 < len(scenes) else None
            ctx = "【分场大纲】\n" + (proj.get("outline") or "")
            ctx += "\n\n【本场】%s：%s" % (scene.get("id"), scene.get("gist") or scene.get("title"))
            if prev:
                tail = (prev.get("script") or "")[-160:]
                ctx += "\n\n【上一场 %s %s 结尾】\n%s" % (prev.get("id"), prev.get("title"), tail or "（上一场还没写剧本，按大纲衔接）")
            if nxt:
                ctx += "\n\n【下一场】%s：%s" % (nxt.get("id"), nxt.get("gist") or "")
            if c["provider"] == "mock":
                text = MOCK_SCENE_SCRIPTS.get(scene.get("id")) or MOCK_SCENE_SCRIPTS.get("S01")
                for i in range(0, len(text), 10):
                    emit({"delta": text[i:i + 10]})
                    time.sleep(0.02)
                save_script(text)
                emit({"index": idx, "script": text, "mock": True})
            else:
                messages = [
                    {"role": "system", "content": SCENE_SYSTEM},
                    {"role": "user", "content": ctx + "\n\n请写本场剧本。"},
                ]
                text = ""
                for ev in _llm_stream_events(c, messages, data.get("temperature"), 4096,
                                             effort=data.get("reasoning_effort")):
                    if "error" in ev:
                        emit({"error": ev["error"]})
                        text = ""
                        break
                    if "note" in ev:
                        emit({"note": ev["note"]})
                        continue
                    if ev.get("delta"):
                        text += ev["delta"]
                        emit({"delta": ev["delta"]})
                if not text:
                    raise ValueError("LLM 未返回内容")
                save_script(text)
                emit({"index": idx, "script": text})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            try:
                emit({"error": str(exc)})
            except Exception:
                pass
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass

    # ---------- 创作间 2.0：按场生成分镜（SSE 流式，全局镜号接续） ----------
    def _scene_storyboard_stream(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        scene_id = str((data or {}).get("scene_id") or "").strip().upper()
        pid = active_project_id()
        proj = load_story_project(pid)
        scene = None
        for sc in proj.get("scenes") or []:
            if isinstance(sc, dict) and str(sc.get("id") or "").upper() == scene_id:
                scene = sc
                break
        if scene is None:
            self._json(400, {"ok": False, "error": "找不到场次 %s" % scene_id})
            return
        if not str(scene.get("script") or "").strip():
            self._json(400, {"ok": False, "error": "本场还没有剧本，先在「剧本」页生成剧本"})
            return
        c = llm_cfg(self.cfg)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.close_connection = True
        self.end_headers()

        def emit(obj):
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        def save_scene(shots, validation):
            p2 = load_story_project(pid)
            for sc in p2.get("scenes") or []:
                if isinstance(sc, dict) and str(sc.get("id") or "").upper() == scene_id:
                    sc["shots"] = shots
                    sc["validation"] = validation
                    sc["generated"] = True
                    break
            # _build_scene_storyboard 在内存 proj 上合并了新资产/说话人，一并落盘（否则本场新增资产丢失）
            if isinstance(proj.get("assets"), dict) and any(
                    (proj["assets"].get(g) or []) for g in ("characters", "props", "scenes")):
                p2["assets"] = proj["assets"]
            if proj.get("speakers"):
                p2["speakers"] = proj["speakers"]
            save_story_project(p2, pid)

        try:
            assets_txt = ""
            for g, cn in (("characters", "人物"), ("props", "道具"), ("scenes", "场景")):
                for a in (proj.get("assets") or {}).get(g, []) if isinstance(proj.get("assets"), dict) else []:
                    if isinstance(a, dict):
                        bound = "（已绑图）" if a.get("picked") else ""
                        assets_txt += "- %s %s%s\n" % (a.get("code"), a.get("name"), bound)
            spk_txt = "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj.get("speakers") or [])
            st = resolve_project_style(proj)
            style_txt = ""
            if st.get("anchor"):
                style_txt = "【画面风格｜%s（%s）】\n%s\n（本片所有镜头描述按此画风；资产 image_prompt 不要写画风词，系统会按资产类型自动套用适配纯白底/空镜的风格锚句）\n\n" % (
                    st.get("label") or st.get("id"), st.get("id"), st["anchor"])
            asp = project_aspect_info(proj)
            aspect_txt = "【项目画幅】%s %s（本片所有镜头的景别、构图与人物站位按%s画幅组织；不要写画幅比例词）\n\n" % (
                asp["aspect"], asp["orientation"], asp["orientation"])
            ctx = aspect_txt + style_txt + ("【本场剧本：%s %s】\n%s\n\n【全局资产库（优先复用编号）】\n%s\n【全局说话人】%s\n"
                   "【全局镜号】已有 %d 镜，本场从新镜号继续（你只需本场内从 SH01 顺序编号）\n"
                   "【承接上下文】上一场最后一镜结束状态：%s") % (
                scene.get("id"), scene.get("title"), scene.get("script"),
                assets_txt or "（空，全部新建）", spk_txt or "（空）",
                _global_shot_no(proj), _last_end_state(proj) or "（这是第一场，自由开场）")
            if c["provider"] == "mock":
                # 空资产/空说话人时播种赤壁样例（经 raw 合并进全局库，模拟 LLM 首场输出）
                have_assets = any((proj.get("assets") or {}).get(g) for g in ("characters", "props", "scenes"))
                seed_assets = json.loads(json.dumps(MOCK_ASSETS)) if not have_assets else {}
                seed_speakers = json.loads(json.dumps(MOCK_SPEAKERS)) if not (proj.get("speakers") or []) else []
                eff_assets = proj.get("assets") if have_assets else MOCK_ASSETS
                eff_speakers = proj.get("speakers") or MOCK_SPEAKERS
                shots = mock_scene_storyboard(scene, eff_assets, eff_speakers)
                raw = json.dumps({"shots": shots, "assets": seed_assets, "speakers": seed_speakers},
                                 ensure_ascii=False, indent=1)
                for i in range(0, len(raw), 24):
                    emit({"delta": raw[i:i + 24]})
                    time.sleep(0.015)
                new_shots, validation = _build_scene_storyboard(proj, scene, json.loads(raw))
                save_scene(new_shots, validation)
                emit({"scene": scene_id, "shots": new_shots, "validation": validation, "mock": True})
            else:
                messages = [
                    {"role": "system", "content": STORYBOARD_SYSTEM_V2 + STORYBOARD_SCENE_APPENDIX},
                    {"role": "user", "content": ctx + "\n\n请按系统规则输出本场分镜 JSON。"},
                ]
                sb_effort = c.get("reasoning_effort") if c.get("reasoning_effort") in ("high", "max") else "high"
                err = ""
                emitted_error = False
                done = False
                for attempt in (1, 2):
                    text = ""
                    truncated = False
                    for ev in _llm_stream_events(c, messages, 0.4, 65536, effort=sb_effort,
                                                 json_mode=(c["provider"] == "sensenova")):
                        if "error" in ev:
                            err = ev["error"]
                            emitted_error = True
                            emit({"error": err})
                            text = ""
                            break
                        if "note" in ev:
                            if ev["note"] == "truncated":
                                truncated = True
                            emit({"note": ev["note"]})
                            continue
                        if ev.get("delta"):
                            text += ev["delta"]
                            emit({"delta": ev["delta"]})
                    if not text:
                        if err:
                            break
                        err = "LLM 未返回内容"
                        continue
                    try:
                        new_shots, validation = _build_scene_storyboard(proj, scene, _extract_json(text))
                        save_scene(new_shots, validation)
                        emit({"scene": scene_id, "shots": new_shots, "validation": validation})
                        done = True
                        break
                    except (ValueError, TypeError) as exc:
                        err = "第 %d 次输出不合法：%s" % (attempt, exc)
                        retry_msg = ("你的上一条输出因达到长度上限被截断。请大幅压缩后重新输出完整 JSON："
                                     "本场镜头数不超过 5 镜，detailed_description 每个时间点用短句，"
                                     "确保 JSON 完整闭合，不要代码块，不要解释。"
                                     if truncated else
                                     "你的输出不符合要求：%s。请重新输出：只给一个 JSON 对象"
                                     "（shots/assets/speakers），不要代码块包裹，不要解释。" % exc)
                        emit({"note": "retry", "retry_error": err})
                        messages = messages + [
                            {"role": "assistant", "content": text[:1500]},
                            {"role": "user", "content": retry_msg}]
                if not done and not emitted_error:
                    try:
                        emit({"error": err or "分镜生成失败"})
                    except Exception:
                        pass
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            try:
                emit({"error": str(exc)})
            except Exception:
                pass
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass

    # ---------- 创作间 2.0：资产绑图 / 镜头成片 ----------
    def _find_asset(self, assets, code):
        return find_asset_in(assets, code)

    def _bind_asset_image(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        code = str((data or {}).get("code") or "").strip().upper()
        iid = str((data or {}).get("iid") or "").strip()
        make_picked = bool((data or {}).get("make_picked"))
        if not code or not iid:
            self._json(400, {"ok": False, "error": "code 和 iid 必填"})
            return
        ok, payload = bind_asset_image(self.cfg, code, iid, make_picked)
        self._json(200 if ok else 404, payload)

    def _bind_shot_media(self, method):
        if method != "POST":
            self._json(405, {"ok": False, "error": "POST only"})
            return
        data = self._read_body()
        shot = str((data or {}).get("shot") or "").strip().upper()
        vid = str((data or {}).get("vid") or "").strip()
        make_picked = bool((data or {}).get("make_picked"))
        if not shot or not vid:
            self._json(400, {"ok": False, "error": "shot 和 vid 必填"})
            return
        ok, payload = bind_shot_media(self.cfg, shot, vid, make_picked)
        self._json(200 if ok else 404, payload)

    def _story_prefill(self, method):
        if method != "GET":
            self._json(405, {"ok": False, "error": "GET only"})
            return
        qs = parse_qs(urlsplit(self.path).query)
        typ = (qs.get("type") or [""])[0]
        proj = normalize_story_project(load_story_project())
        if typ == "asset":
            code = (qs.get("code") or [""])[0].strip().upper()
            asset = self._find_asset(proj.get("assets") or {}, code)
            if asset is None:
                self._json(404, {"ok": False, "error": "资产 %s 不存在" % code})
                return
            group = asset_group_for_code(code)
            info = asset_aspect_info(proj, group)
            aspect, size = info["aspect"], info["size"]
            raw_stored = asset.get("image_prompt") or ""
            raw_prompt = normalize_asset_prompt(raw_stored, group, proj=proj, code=code, name=asset.get("name") or "")
            styled = compose_asset_prompt(raw_prompt, proj, code)
            st = resolve_project_style(proj, group)
            self._json(200, {"ok": True, "type": "asset", "code": code, "name": asset.get("name") or "",
                             "prompt": raw_prompt, "styled_prompt": styled,
                             "negative": asset.get("negative") or "",
                             "style": st["id"], "style_label": st["label"], "style_anchor": st["anchor"],
                             "aspect": aspect, "size": size, "picked": asset.get("picked") or "",
                             "images": asset.get("images") or []})
            return
        if typ == "shot":
            sid = (qs.get("id") or [""])[0].strip().upper()
            ok, payload = shot_prefill_payload(self.cfg, proj, sid)
            if not ok:
                self._json(404, {"ok": False, "error": payload})
                return
            self._json(200, payload)
            return

        self._json(400, {"ok": False, "error": "type 只支持 asset / shot"})

    # ---------- 合成（按分镜顺序拼接已选成片） ----------
    def _compose(self, method, path):
        cfg = self.cfg
        pid = active_project_id()
        tail = path[len("/__studio/compose"):].strip("/")
        qs = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        q_scope = normalize_compose_scope((qs.get("scope") or [""])[0])
        if not q_scope:
            self._json(400, {"ok": False, "error": "scope 参数不合法"})
            return
        proj = normalize_story_project(load_story_project(pid))
        if not compose_scope_exists(proj, q_scope):
            self._json(404, {"ok": False, "error": "场次不存在：%s" % q_scope})
            return

        if method in ("GET", "HEAD") and tail in ("video", "mp4"):
            f = _compose_final(pid, q_scope)
            if not (os.path.isfile(f) and os.path.getsize(f) > 0):
                self._json(404, {"ok": False, "error": "还没有合成成片"})
                return
            self._serve_file(f, "video/mp4", method == "HEAD")
            return

        if method in ("GET", "HEAD") and tail in ("poster", "jpg"):
            jpg = _compose_poster(pid, q_scope)
            if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                src = _compose_final(pid, q_scope)
                ff = find_ffmpeg(cfg)
                if ff and os.path.isfile(src):
                    tmp = jpg + ".tmp.jpg"
                    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
                    try:
                        subprocess.run([ff, "-y", "-loglevel", "error", "-i", src, "-frames:v", "1",
                                        "-vf", "scale=640:-2", "-q:v", "3", tmp],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, **kwargs)
                        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                            os.replace(tmp, jpg)
                    except Exception:
                        pass
            if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                self._json(404, {"ok": False, "error": "还没有合成封面"})
                return
            self._serve_file(jpg, "image/jpeg", method == "HEAD")
            return

        if tail:
            self._json(404, {"ok": False, "error": "unknown compose resource"})
            return

        if method == "GET":
            self._json(200, compose_snapshot(cfg, pid, q_scope))
            return

        if method == "DELETE":
            with COMPOSE_LOCK:
                if pid in COMPOSE_RUNNING:
                    self._json(409, {"ok": False, "error": "正在合成中，等它结束再清空"})
                    return
            od = compose_scope_dir(pid, q_scope)
            for f in (_compose_state_path(pid, q_scope), _compose_final(pid, q_scope), _compose_poster(pid, q_scope),
                      os.path.join(od, "final.part.mp4"), os.path.join(od, "ffmpeg.err.log")):
                try:
                    os.remove(f)
                except OSError:
                    pass
            self._json(200, compose_snapshot(cfg, pid, q_scope))
            return

        if method != "POST":
            self._json(405, {"ok": False, "error": "method not allowed"})
            return

        data = self._read_body()
        if not isinstance(data, dict):
            data = {}
        scope = normalize_compose_scope(data.get("scope") or q_scope or "all")
        if not scope:
            self._json(400, {"ok": False, "error": "scope 参数不合法"})
            return
        if not compose_scope_exists(proj, scope):
            self._json(404, {"ok": False, "error": "场次不存在：%s" % scope})
            return
        allow_partial = bool(data.get("allow_partial"))
        shots = compose_shot_list(proj, scope)
        scene_title = ""
        if scope != "all":
            for sc in proj.get("scenes") or []:
                if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == scope:
                    scene_title = str(sc.get("title") or sc.get("name") or "").strip()
                    break
        scope_label = ("场次 %s%s" % (scope, (" " + scene_title) if scene_title else "")) if scope != "all" else "全部场次"
        if not shots:
            if scope != "all":
                self._json(400, {"ok": False, "error": "%s 还没有分镜，先去「分镜」页生成" % scope_label})
            else:
                self._json(400, {"ok": False, "error": "项目还没有分镜，先去「分镜」页生成"})
            return
        arc = set(x.get("id") for x in archive_list(cfg))
        missing = [x["shot"] for x in shots if not x["vid"] or x["vid"] not in arc]
        if missing and not allow_partial:
            tail_txt = "、".join(missing[:12]) + ("…" if len(missing) > 12 else "")
            self._json(400, {"ok": False, "missing": missing, "scope": scope,
                             "error": "%s 还有 %d 个镜头没有选定成片：%s" % (scope_label, len(missing), tail_txt)})
            return
        plan = [x for x in shots if x["vid"] and x["vid"] in arc]
        if not plan:
            self._json(400, {"ok": False, "missing": missing, "scope": scope,
                             "error": "%s 还没有任何镜头选定成片，先去分镜页生视频或选片" % scope_label})
            return
        with COMPOSE_LOCK:
            if pid in COMPOSE_RUNNING:
                self._json(409, {"ok": False, "error": "这个项目正在合成中，请稍候"})
                return
            COMPOSE_RUNNING.add(pid)
        st = {
            "scope": scope,
            "status": "running", "progress": 1, "step": "准备合成 %s…" % scope_label, "error": "",
            "fingerprint": compose_fingerprint(shots), "created_at": int(time.time()), "finished_at": 0,
            "total_shots": len(shots), "count": len(plan), "partial": bool(missing), "skipped": missing,
            "plan": plan,
            "shots": [{"shot": x["shot"], "vid": x["vid"], "scene": x.get("scene") or "",
                       "title": x.get("title") or "", "frames": x.get("frames") or 0} for x in plan],
        }
        compose_state_save(pid, st, scope)
        threading.Thread(target=compose_run, args=(cfg, pid, scope), daemon=True).start()
        self._json(200, compose_snapshot(cfg, pid, scope))

    # ---------- 归档成片 ----------
    def _archive(self, method, path):
        cfg = self.cfg
        rest = path[len("/__studio/archive/"):]
        parts = [p for p in rest.split("/") if p]
        if not parts:
            self._json(404, {"ok": False, "error": "bad archive path"})
            return
        jid = parts[0]
        if not valid_job_id(jid):
            self._json(400, {"ok": False, "error": "bad job id"})
            return
        d = archive_dir(cfg)
        mp4, jp, _ = _archive_paths(d, jid)
        tail = parts[1] if len(parts) > 1 else "video"

        if method == "POST" and len(parts) == 1:
            data = self._read_body()
            self._json(200, archive_start(cfg, jid, self.tela_url, data))
            return

        if method == "DELETE" and len(parts) == 1:
            for f in (mp4, jp, archive_poster_path(d, jid), archive_poster_path(d, jid) + ".tmp.jpg"):
                try:
                    os.remove(f)
                except OSError:
                    pass
            self._json(200, {"ok": True})
            return

        if method == "GET" and tail == "meta":
            meta = {}
            if os.path.isfile(jp):
                try:
                    with open(jp, "r", encoding="utf-8") as fh:
                        meta = json.load(fh)
                except (OSError, ValueError):
                    pass
            self._json(200, {"ok": True, "id": jid, "meta": meta})
            return

        if method in ("GET", "HEAD") and tail in ("video", "mp4"):
            if not os.path.isfile(mp4):
                self._json(404, {"ok": False, "error": "not archived"})
                return
            self._serve_file(mp4, "video/mp4", method == "HEAD")
            return

        if method in ("GET", "HEAD") and tail in ("poster", "jpg"):
            jpg = archive_poster_path(d, jid)
            if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                archive_poster_gen(cfg, jid)
            if not os.path.isfile(jpg):
                self._json(404, {"ok": False, "error": "poster unavailable"})
                return
            self._serve_file(jpg, "image/jpeg", method == "HEAD")
            return

        self._json(404, {"ok": False, "error": "unknown archive resource"})

    def _serve_file(self, full: str, ctype: str, head_only: bool = False):
        try:
            size = os.path.getsize(full)
        except OSError:
            self._json(404, {"ok": False, "error": "file missing"})
            return
        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            try:
                a, b = rng[6:].split("-", 1)
                if a:
                    start = int(a)
                    if b:
                        end = min(int(b), size - 1)
                elif b:
                    start = max(0, size - int(b))
            except ValueError:
                start, end = 0, size - 1
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self._cors()
                self.end_headers()
                return
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        if head_only:
            return
        try:
            with open(full, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(1 << 16, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---------- 草稿参考文件 ----------
    def _draft_file(self, method, path):
        rest = path[len("/__studio/draft/file/"):]
        jid = rest.split("/", 1)[0]
        if not valid_job_id(jid):
            self._json(400, {"ok": False, "error": "bad id"})
            return
        os.makedirs(DRAFT_FILES_DIR, exist_ok=True)
        data_path, mime_path, part_path = draft_file_paths(jid)

        if method == "PUT":
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0:
                self._json(400, {"ok": False, "error": "empty file"})
                return
            ctype = (self.headers.get("Content-Type") or "application/octet-stream")[:120]
            remaining = n
            try:
                with open(part_path, "wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(1 << 16, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
                if remaining:
                    raise IOError("upload truncated")
                os.replace(part_path, data_path)
                with open(mime_path, "w", encoding="utf-8") as fh:
                    fh.write(ctype)
                self._json(200, {"ok": True, "id": jid, "size": n})
            except Exception as exc:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
                self._json(500, {"ok": False, "error": str(exc)})
            return

        if method in ("GET", "HEAD"):
            if not os.path.isfile(data_path):
                self._json(404, {"ok": False, "error": "draft file missing"})
                return
            ctype = "application/octet-stream"
            if os.path.isfile(mime_path):
                try:
                    with open(mime_path, "r", encoding="utf-8") as fh:
                        ctype = fh.read().strip() or ctype
                except OSError:
                    pass
            self._serve_file(data_path, ctype, method == "HEAD")
            return

        if method == "DELETE":
            for p in (data_path, mime_path, part_path):
                try:
                    os.remove(p)
                except OSError:
                    pass
            self._json(200, {"ok": True})
            return

        self._json(405, {"ok": False, "error": "method not allowed"})

    # ---------- 图片生成归档 ----------
    def _image(self, method, path):
        rest = path[len("/__studio/images/"):]
        parts = [p for p in rest.split("/") if p]
        if not parts:
            self._json(404, {"ok": False, "error": "bad image path"})
            return
        iid = parts[0]
        if not valid_job_id(iid):
            self._json(400, {"ok": False, "error": "bad image id"})
            return
        tail = parts[1] if len(parts) > 1 else ""
        cfg = self.cfg
        png, _, _ = image_paths(cfg, iid)
        if method == "DELETE" and not tail:
            image_delete(cfg, iid)
            self._json(200, {"ok": True})
            return
        if method in ("GET", "HEAD") and tail in ("file", "png"):
            if not os.path.isfile(png):
                self._json(404, {"ok": False, "error": "image missing"})
                return
            self._serve_file(png, "image/png", method == "HEAD")
            return
        self._json(404, {"ok": False, "error": "unknown image endpoint"})

    # ---------- 静态 ----------
    def _static(self, method):
        if method not in ("GET", "HEAD"):
            self._json(405, {"ok": False, "error": "method not allowed"})
            return
        path = urlsplit(self.path).path
        root_abs = os.path.abspath(ROOT)
        if path in ("/", "", "/index.html", "/app", "/app/", "/app/index.html"):
            rel = "app/index.html"
        else:
            rel = os.path.normpath(path.lstrip("/")).replace("\\", "/")
        full = os.path.abspath(os.path.join(root_abs, rel))
        if not (full == root_abs or full.startswith(root_abs + os.sep)):
            self._json(404, {"ok": False, "error": "not found"})
            return
        if not os.path.isfile(full):
            if rel == "app/index.html":
                self._json(503, {"ok": False, "error": "新前端尚未构建，请在 web/ui 执行 npm run build"})
            else:
                self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            with open(full, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            self._json(500, {"ok": False, "error": str(exc)})
            return
        ext = os.path.splitext(full)[1].lower()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        if method == "GET":
            self.wfile.write(data)

    # ---------- 反代 ----------
    def _proxy(self, method):
        parts = urlsplit(self.tela_url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        target = (parts.path.rstrip("/")) + self.path

        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None

        headers = {}
        for key, value in self.headers.items():
            if key.lower() in HOP_BY_HOP or key.lower() in ("host", "accept-encoding"):
                continue
            headers[key] = value
        headers["Host"] = parts.netloc

        conn = http.client.HTTPConnection(host, port, timeout=3600)
        try:
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
        except (ConnectionRefusedError, socket.timeout, OSError) as exc:
            conn.close()
            self._json(502, {"error": {
                "message": "tela serve 没在 %s 上响应（%s）" % (parts.netloc, exc.__class__.__name__),
                "type": "upstream_unavailable"}})
            return

        self.send_response(resp.status)
        passthrough_len = None
        for key, value in resp.getheaders():
            low = key.lower()
            if low in HOP_BY_HOP:
                continue
            if low == "content-length":
                passthrough_len = value
                continue
            self.send_header(key, value)
        self._cors()
        stream = (resp.getheader("Content-Type") or "").startswith("text/event-stream")
        if passthrough_len is not None:
            self.send_header("Content-Length", passthrough_len)
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        if stream:
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        if method == "HEAD":
            conn.close()
            return
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                if stream:
                    self.wfile.flush()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        finally:
            conn.close()


# ============================================================
# 启动
# ============================================================
def port_free(host, port) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def already_running(port) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        conn.request("GET", "/__studio/ping")
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        conn.close()
        return data.get("app") == APP_ID
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description="Tela Studio 控制台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--tela", default=None, help="tela serve 地址，默认取配置里的 listen")
    parser.add_argument("--no-autostart", action="store_true", help="不自动拉起 tela serve")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    if not os.path.isfile(os.path.join(ROOT, "app", "index.html")):
        log("  警告：缺少 web/app/index.html（请先在 web/ui 执行 npm run build）")

    cfg = load_config()
    if args.tela:
        Handler.tela_url = args.tela.rstrip("/")
    else:
        listen = cfg.get("listen") or "127.0.0.1:8765"
        Handler.tela_url = "http://" + listen
    Handler.cfg = cfg

    # 单实例：已经有一份在跑就只开浏览器
    if already_running(args.port):
        url = "http://127.0.0.1:%d/" % args.port
        log("  已有一个 Tela Studio 在运行：%s" % url)
        if not args.no_open:
            webbrowser.open(url)
        return

    port = args.port
    for offset in range(20):
        if port_free(args.host, port):
            break
        port += 1
    else:
        raise SystemExit("端口 %d-%d 都被占用了" % (args.port, args.port + 19))

    httpd = StudioHTTPServer((args.host, port), Handler)
    httpd.daemon_threads = True
    url = "http://%s:%d/" % ("127.0.0.1" if args.host in ("0.0.0.0", "") else args.host, port)

    # 附加监听（ZeroTier 远程访问）：config.json 的 extra_listen 填附加 IP（逗号分隔可多个），
    # 与本机 127.0.0.1 并行服务；不绑定 0.0.0.0，避免暴露到物理局域网
    extra_servers = []
    raw_extra = str(cfg.get("extra_listen") or "").strip()
    if raw_extra:
        for a in [x.strip() for x in raw_extra.replace(";", ",").split(",") if x.strip()]:
            if a in (args.host, "127.0.0.1", "0.0.0.0", ""):
                continue
            try:
                h2 = StudioHTTPServer((a, port), Handler)
                h2.daemon_threads = True
                extra_servers.append((a, h2))
            except OSError as exc:
                log("  附加监听 %s:%d 失败：%s（该地址远程不可用）" % (a, port, exc))

    log("")
    log("  Tela Studio")
    log("  " + "-" * 46)
    log("  页面      %s" % url)
    log("  后端      %s" % Handler.tela_url)
    log("  配置      %s" % CONFIG_PATH)
    log("  日志      %s" % LOG_PATH)
    log("  Ctrl+C 退出（不会关掉已启动的 tela 进程）")
    log("")

    if not args.no_autostart:
        h = tela_health(Handler.tela_url, 1.0)
        if h:
            log("  检测到已有 tela serve，直接复用")
        else:
            if not cfg.get("checkpoint"):
                ckpts = list_checkpoints(cfg)
                if ckpts:
                    cfg["checkpoint"] = preferred_checkpoint(ckpts)
                    save_config(cfg)
                    log("  未配置 checkpoint，自动选用 %s" % cfg["checkpoint"])
            log("  正在拉起 tela serve …")
            res = start_serve(cfg, Handler.tela_url)
            log("  %s" % ("已启动 pid=%s" % res.get("pid") if res.get("ok") else "启动失败：%s" % res.get("error")))

    threading.Thread(target=archive_watcher, args=(cfg, Handler.tela_url), daemon=True).start()
    threading.Thread(target=update_checker_loop, args=(cfg,), daemon=True).start()

    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    for a, h2 in extra_servers:
        threading.Thread(target=h2.serve_forever, daemon=True).start()
        log("  远程      http://%s:%d/（ZeroTier）" % (a, port))

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("\n  已退出（tela serve 仍在后台，可在页面里停止）")
    finally:
        httpd.server_close()
        for _a, h2 in extra_servers:
            try:
                h2.server_close()
            except Exception:
                pass


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    main()