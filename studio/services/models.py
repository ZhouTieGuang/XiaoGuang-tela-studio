# -*- coding: utf-8 -*-
"""模型库扫描与齐全性检查（模型根解析、checkpoint/lora 列表、图片/视频权重栈状态）。

只读文件系统与 constants 里的权重清单；不启动进程、不依赖其它服务。
"""
from __future__ import annotations

import os
import shlex

from ..core import paths as _paths
from ..core.constants import IMAGE_STACK, IMAGE_HF_REPO, VIDEO_H3_STACK, MODEL_HF_FILES


def extra_arg_value(extras: str, flag: str) -> str:
    """从 extra_args 字符串中取某个 flag 的值（支持 `--flag v` 与 `--flag=v`）。"""
    raw = str(extras or "").strip()
    if not raw:
        return ""
    try:
        tokens = shlex.split(raw, posix=False)
    except ValueError:
        tokens = raw.split()
    for i, tok in enumerate(tokens):
        bare = tok.strip().strip('"').strip("'")
        if bare == flag and i + 1 < len(tokens):
            return tokens[i + 1].strip().strip('"').strip("'")
        if bare.startswith(flag + "="):
            return bare.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def find_model_file(cfg: dict, subdir: str, name: str):
    """在模型根的指定子目录里查找单个文件；name 可为目标文件名或绝对路径。"""
    name = str(name or "").strip()
    if not name:
        return None
    candidates = []
    if os.path.isabs(name):
        candidates.append(name)
    else:
        for root in model_roots(cfg):
            candidates.append(os.path.join(root, subdir, name))
    for p in candidates:
        if os.path.isfile(p):
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            return {"name": os.path.basename(p), "path": p, "dir": os.path.dirname(p), "bytes": size}
    return None


def _display_name(name: str) -> str:
    return os.path.basename(name) if os.path.isabs(name) else name


def find_stack_file(cfg: dict, item: dict):
    names = item.get("names") or ([item["want"]] if item.get("want") else [])
    for n in names:
        hit = find_model_file(cfg, item["subdir"], n)
        if hit:
            return hit
    return None


def image_stack_status(cfg: dict) -> dict:
    """Ideogram 4.6 所需权重是否齐全（DiT + Qwen3-VL-8B 文本编码器 + Flux.2 VAE）。

    设置页里显式选了主模型 / 文本编码器 / VAE 时，按所选文件检查；没选时沿用官方默认文件。
    """
    roots = model_roots(cfg)
    base = roots[0] if roots else os.path.join(os.path.expanduser("~"), ".tela", "models")
    im = ((cfg or {}).get("models") or {}).get("image") or {}
    configured_ck = str(im.get("checkpoint") or "").strip()
    extras = str(im.get("extra_args") or "")
    explicit = {
        "dit": configured_ck,
        "text": extra_arg_value(extras, "--text-encoder"),
        "vae": extra_arg_value(extras, "--vae") or extra_arg_value(extras, "--image-vae"),
    }
    stack, missing, found = [], [], {}
    for item in IMAGE_STACK:
        key = item["key"]
        subdir = item["subdir"]
        exp = explicit.get(key) or ""
        if exp:
            hit = find_model_file(cfg, subdir, exp)
            display = _display_name(exp)
            want = display
            size_label = ""
            target = exp if os.path.isabs(exp) else os.path.join(base, subdir, display)
            is_default = False
        else:
            hit = find_stack_file(cfg, item)
            want = hit["name"] if hit else item["want"]
            display = want
            size_label = item.get("size", "")
            target = os.path.join(base, subdir, want)
            is_default = True
        ok = bool(hit)
        hf_url = ""
        if not ok and is_default:
            hf_url = "https://huggingface.co/%s/blob/main/%s/%s" % (IMAGE_HF_REPO, subdir, want)
        elif not ok:
            _, _, hf_url, _ = _hf_info_for_file(want, subdir, base)
        stack.append({
            "key": key, "role": item["role"], "subdir": subdir,
            "want": want, "size": size_label or (item.get("size", "") if ok and is_default else ""),
            "ok": ok, "name": hit["name"] if hit else "",
            "path": hit["path"] if hit else target,
            "bytes": hit["bytes"] if hit else 0,
            "target": target, "hf_url": hf_url,
            "custom": not is_default,
        })
        if hit:
            found[key] = hit["name"]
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
    for x in missing:
        if not x.get("custom"):
            need.append(x["subdir"] + "/" + x["want"])
    cmd = ""
    if need:
        cmd = 'huggingface-cli download %s %s --local-dir "%s"' % (IMAGE_HF_REPO, " ".join(need), base)
    dit_name = found.get("dit") or configured_ck or ""
    return {
        "ready": not missing,
        "configured": configured_ck,
        "checkpoint": dit_name,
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
    """当前视频模型是否齐全：检查 checkpoint；H3 还检查文本编码器、视频 VAE、音频 VAE。

    支持在 extra_args 里显式指定 --text-encoder / --video-vae / --audio-vae（设置页下拉选择），
    未指定时按 Tela 默认文件名查找。
    """
    roots = model_roots(cfg)
    base = roots[0] if roots else os.path.join(os.path.expanduser("~"), ".tela", "models")
    vm = ((cfg or {}).get("models") or {}).get("video") or {}
    configured = str(vm.get("checkpoint") or cfg.get("checkpoint") or "").strip()
    extras = str(vm.get("extra_args") or cfg.get("extra_args") or "")
    stack, missing = [], []

    def add_item(key, role, subdir, explicit_name="", names=None, want_default="", size="",
                 required=True):
        names = names or []
        exp = str(explicit_name or "").strip()
        if exp:
            hit = find_model_file(cfg, subdir, exp)
            want = _display_name(exp)
            target = exp if os.path.isabs(exp) else os.path.join(base, subdir, want)
            custom = True
        else:
            hit = None
            want = ""
            for n in names:
                hit = find_model_file(cfg, subdir, n)
                if hit:
                    want = hit["name"]
                    break
            if not want:
                want = want_default or (names[0] if names else "")
            target = os.path.join(base, subdir, want)
            custom = False
        if hit and exp:
            want = hit["name"]
        repo, repo_file, url = "", "", ""
        if not hit:
            repo, repo_file, url, _ = _hf_info_for_file(want, subdir, base)
        item = {
            "key": key, "role": role, "subdir": subdir,
            "want": want, "size": size, "ok": bool(hit), "name": hit["name"] if hit else "",
            "path": hit["path"] if hit else target, "bytes": hit["bytes"] if hit else 0,
            "target": target, "repo": repo, "repo_file": repo_file, "hf_url": url,
            "custom": custom,
        }
        stack.append(item)
        if not hit and required:
            missing.append(item)
        return item

    if not configured:
        item = {
            "key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
            "want": "", "size": "", "ok": False, "name": "", "path": "",
            "bytes": 0, "target": os.path.join(base, "diffusion_models"),
            "repo": "", "repo_file": "", "hf_url": "", "custom": False,
        }
        stack.append(item)
        missing.append(item)
    else:
        add_item("dit", "DiT 主模型", "diffusion_models", explicit_name=configured)
        low = configured.lower()
        if "h3" in low or "minimax" in low:
            exp_text = extra_arg_value(extras, "--text-encoder")
            exp_vv = extra_arg_value(extras, "--video-vae")
            exp_vvd = extra_arg_value(extras, "--video-vae-decode")
            exp_audio = extra_arg_value(extras, "--audio-vae")
            for it in VIDEO_H3_STACK:
                if it["key"] == "text":
                    add_item("text", it["role"], it["subdir"], explicit_name=exp_text,
                             names=it["names"], want_default=it["want"], size=it["size"])
                elif it["key"] == "video_vae":
                    add_item("video_vae", it["role"], it["subdir"], explicit_name=(exp_vv or exp_vvd),
                             names=it["names"], want_default=it["want"], size=it["size"])
                    if exp_vv and exp_vvd and _display_name(exp_vv) != _display_name(exp_vvd):
                        add_item("video_vae_decode", "视频 VAE 解码器", it["subdir"],
                                 explicit_name=exp_vvd, size=it["size"])
                elif it["key"] == "audio_vae":
                    add_item("audio_vae", it["role"], it["subdir"], explicit_name=exp_audio,
                             names=it["names"], want_default=it["want"], size=it["size"])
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
                if any(k in rl for k in ("h3", "anyflow", "minimax", "pika")):
                    kind = "video"
                elif any(k in rl for k in ("ideogram", "z_image", "z-image", "flux-2", "flux2", "qwen-image")):
                    kind = "image"
                else:
                    kind = "other"
                items.append({"name": rel, "bytes": size, "kind": kind})
    items.sort(key=lambda x: ({"video": 0, "image": 1}.get(x["kind"], 2), -x["bytes"], x["name"]))
    return items


def list_model_assets(cfg: dict):
    """扫描模型根目录 text_encoders/ 与 vae/ 下的权重文件，供设置页下拉选择。"""
    out = {"text_encoders": [], "vae": []}
    specs = {"text_encoders": (".safetensors", ".gguf"), "vae": (".safetensors",)}
    for subdir, exts in specs.items():
        items, seen = [], set()
        for root in model_roots(cfg):
            d = os.path.join(root, subdir)
            if not os.path.isdir(d):
                continue
            for dirpath, _dirnames, filenames in os.walk(d):
                for name in filenames:
                    if not name.lower().endswith(exts):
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
                    items.append({"name": rel, "bytes": size})
        items.sort(key=lambda x: (-x["bytes"], x["name"]))
        out[subdir] = items
    return out
