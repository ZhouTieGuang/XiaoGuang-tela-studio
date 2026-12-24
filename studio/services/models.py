# -*- coding: utf-8 -*-
"""模型库扫描与齐全性检查（模型根解析、checkpoint/lora 列表、图片/视频权重栈状态）。

只读文件系统与 constants 里的权重清单；不启动进程、不依赖其它服务。
"""
from __future__ import annotations

import os

from ..core import paths as _paths
from ..core.constants import IMAGE_STACK, IMAGE_HF_REPO, VIDEO_H3_STACK, MODEL_HF_FILES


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
def model_roots(cfg: dict):
    roots = []
    # 第一顺位 = paths.models（默认 ROOT/models，可在设置里改成任意相对/绝对路径）
    try:
        roots.append(str(_paths.resolve_paths((cfg or {}).get("paths") or {})["models"]))
    except Exception:
        pass
    for key in ("TELA_MODELS", "COMFYUI_MODELS"):
        v = os.environ.get(key)
        if v and v.lower() != "off":
            roots.append(v)
    roots.append(os.path.join(os.path.expanduser("~"), ".tela", "models"))
    roots.append(os.path.join(os.path.expanduser("~"), "ComfyUI", "models"))
    seen, out = set(), []
    for r in roots:
        p = os.path.abspath(os.path.expanduser(r))
        # 按真实路径去重：models/ 下用目录联接挂进来的目录与 TELA_MODELS 指向同一处时只算一次
        key = os.path.normcase(os.path.realpath(p))
        if key not in seen and os.path.isdir(p):
            seen.add(key)
            out.append(p)
    return out


def list_checkpoints(cfg: dict):
    items, seen = [], set()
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
            if low in seen:
                continue  # 多个模型根（models/ 目录联接与 TELA_MODELS）指向同一文件时只列一次
            seen.add(low)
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


def models_overview(cfg: dict, url: str) -> dict:
    """模型总览：图片/视频权重栈、已安装 checkpoint、Tela served 状态与 ComfyUI 配置。"""
    from ..core.config import mode_for_checkpoint
    from .image_gen import comfy_cfg
    from .tela_process import served_info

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
