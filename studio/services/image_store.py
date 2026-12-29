# -*- coding: utf-8 -*-
"""图片库存储（workspace/media/images 或 archive_dir/images）：PNG + 同名 JSON 元数据。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import time

from ..adapters.repos import media_repo
from ..core import paths as _paths
from ..core.runtime import RT, valid_job_id


IMAGE_FIELDS = ("id", "createdAt", "prompt", "prompt_zh", "name", "origin", "size", "w", "h", "seed", "model", "steps", "sampler", "cfg", "shift", "refsCount", "elapsed")


def images_dir(cfg: dict) -> str:
    raw = (cfg.get("archive_dir") or "").strip()
    if raw:
        d = os.path.join(str(_paths.resolve(raw, "")), "images")
    else:
        d = str(RT.layout["images"])  # workspace/media/images
    os.makedirs(d, exist_ok=True)
    return d


def image_paths(cfg: dict, iid: str):
    d = images_dir(cfg)
    return (
        os.path.join(d, iid + ".png"),
        os.path.join(d, iid + ".json"),
        os.path.join(d, iid + ".part"),
    )


# 缩略图宽度档位（请求宽度就近向上落档，避免任意宽度生成过多缓存文件）
THUMB_WIDTHS = (160, 240, 320, 360, 480, 640, 720, 960, 1280)


def clamp_thumb_width(w) -> int:
    try:
        n = int(w or 0)
    except (TypeError, ValueError):
        return 0
    if n <= 0:
        return 0
    for step in THUMB_WIDTHS:
        if n <= step:
            return step
    return THUMB_WIDTHS[-1]


def make_thumb(src: str, out: str, w: int, ff: str) -> str:
    """用 ffmpeg 把 src 缩成宽不超过 w 的 JPEG 写到 out（原子替换；输出比源新则复用）。失败返回空串。"""
    if not (ff and src and os.path.isfile(src) and os.path.getsize(src) > 0):
        return ""
    try:
        if os.path.isfile(out) and os.path.getsize(out) > 0 and os.path.getmtime(out) >= os.path.getmtime(src):
            return out
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
    except OSError:
        pass
    tmp = out + ".tmp.jpg"
    cmd = [ff, "-y", "-loglevel", "error", "-i", src, "-frames:v", "1",
           "-vf", "scale='min(%d,iw)':-2" % int(w), "-q:v", "4", tmp]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, **kwargs)
    except Exception:
        return ""
    try:
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, out)
            return out
    except OSError:
        pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return ""


def remove_thumbs(tdir: str, prefix: str):
    """删除某个 id 的全部缩略图缓存（<id>_w<宽>.jpg）。"""
    if not os.path.isdir(tdir):
        return
    head = prefix + "_w"
    try:
        names = os.listdir(tdir)
    except OSError:
        return
    for name in names:
        if name.startswith(head) and name.endswith(".jpg"):
            try:
                os.remove(os.path.join(tdir, name))
            except OSError:
                pass


def image_thumb(cfg: dict, iid: str, w: int) -> str:
    """生成/复用图片缩略图：<images_dir>/thumbs/<iid>_w<w>.jpg。源优先同名 jpg 再 png。失败返回空串。"""
    if not valid_job_id(iid):
        return ""
    w = clamp_thumb_width(w)
    if w <= 0:
        return ""
    png, _jp, _part = image_paths(cfg, iid)
    jpg = os.path.splitext(png)[0] + ".jpg"
    src = jpg if (os.path.isfile(jpg) and os.path.getsize(jpg) > 0) else png
    if not (os.path.isfile(src) and os.path.getsize(src) > 0):
        return ""
    from . import archive as archive_service  # 延迟导入，避免与 archive 模块循环依赖
    ff = archive_service.find_ffmpeg(cfg)
    out = os.path.join(images_dir(cfg), "thumbs", "%s_w%d.jpg" % (iid, w))
    return make_thumb(src, out, w, ff)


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
    # P2：登记媒体索引（studio.db media 表）；索引失败不影响已落盘的图片与 sidecar
    try:
        media_repo.upsert_image(meta, png, hashlib.sha256(blob).hexdigest())
    except Exception:
        pass
    return meta


def image_delete(cfg: dict, iid: str) -> bool:
    """低层删除（只删文件 + 标记索引删除；是否被项目引用由 delete_image 检查）。"""
    png, jp, part = image_paths(cfg, iid)
    removed = False
    for p in (png, jp, part):
        try:
            os.remove(p)
            removed = True
        except OSError:
            pass
    remove_thumbs(os.path.join(images_dir(cfg), "thumbs"), iid)
    try:
        media_repo.mark_deleted(iid)
    except Exception:
        pass
    return removed


def delete_image(cfg: dict, iid: str) -> tuple:
    """删除图片前先查引用：仍被任何项目的资产 images/picked 引用则拒绝。返回 (ok, error)。"""
    try:
        refs = media_repo.referencing_projects(iid)
    except Exception:
        refs = []
    if refs:
        return False, "图片仍被项目引用（%s），先在资产里解除绑定再删除" % "、".join(refs)
    return (True, "") if image_delete(cfg, iid) else (False, "图片不存在")
