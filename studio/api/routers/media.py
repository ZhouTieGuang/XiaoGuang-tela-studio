# -*- coding: utf-8 -*-
"""媒体（图片/成片档案/合成）资源面。"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid

from fastapi import APIRouter, Body, Query
from fastapi.responses import FileResponse

from ...adapters.repos import media_repo
from ...core.config import job_cfg_snapshot
from ...domain.compose_plan import compose_scope_exists, normalize_compose_scope
from ...runtime import workers as runtime_workers
from ...runtime.events import HUB
from ...runtime.scheduler import SCHEDULER
from ...services import archive as archive_service
from ...services import compose as compose_service
from ...services import image_store
from ...services import story as story_service
from .. import context
from ..errors import ApiError
from ..deps import require_project as _require_project

router = APIRouter(tags=["media"])


# ---------- 生成图片 ----------
@router.get("/images")
def list_images():
    cfg = context.cfg()
    return {"images": image_store.images_list(cfg), "dir": image_store.images_dir(cfg)}


@router.post("/images")
def import_image(body: dict = Body(...)):
    """把片场添加的自定义参考图登记进图片库，供分镜参考槽持久化/预填/批量生成复用。"""
    if not isinstance(body, dict):
        raise ApiError(400, "bad_image_payload", "请求内容应为对象")
    data = body.get("data")
    if not isinstance(data, str) or not data.startswith(("data:image/png;base64,", "data:image/jpeg;base64,",
                                                          "data:image/jpg;base64,", "data:image/webp;base64,")):
        raise ApiError(400, "bad_image_data", "参考图必须是 PNG / JPEG / WebP 的 data URL")
    if len(data) > 40 * 1024 * 1024:
        raise ApiError(413, "image_too_large", "参考图过大（上限约 30MB）")
    meta = {
        "id": "ref_" + uuid.uuid4().hex[:12],
        "data": data,
        "createdAt": int(time.time()),
        "name": str(body.get("name") or "").strip()[:80],
        "origin": "shot_ref",
    }
    for key in ("w", "h"):
        try:
            val = int(body.get(key) or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            meta[key] = val
    try:
        saved = image_store.image_save(context.cfg(), meta)
    except ValueError as exc:
        raise ApiError(400, "image_save_failed", str(exc))
    return {"ok": True, "image": saved}


@router.delete("/images/{iid}")
def delete_image(iid: str):
    ok, err = image_store.delete_image(context.cfg(), str(iid or "").strip())
    if not ok:
        status = 404 if "不存在" in str(err or "") or "找不到" in str(err or "") else 409
        raise ApiError(status, "image_delete_failed", str(err or "删除失败"))
    return {"ok": True, "id": iid}


@router.get("/images/{iid}/file")
def image_file(iid: str, variant: str = Query(""), w: int = Query(0), t: str = Query("")):
    """图片文件。带 w= 时返回缩略图（JPEG，按 THUMB_WIDTHS 落档并缓存到 thumbs/），省流量用。
    带 t=（前端传的图片 mtime 版本号）或缩略图时可以长缓存，否则让浏览器每次校验。"""
    cfg = context.cfg()
    iid = str(iid or "").strip()
    if w > 0:
        thumb = image_store.image_thumb(cfg, iid, w)
        if thumb:
            return FileResponse(thumb, media_type="image/jpeg",
                                headers={"Cache-Control": "private, max-age=604800"})
    png, _meta_json, _part = image_store.image_paths(cfg, iid)
    jpg = os.path.splitext(png)[0] + ".jpg"
    p = jpg if (variant == "jpg" and os.path.isfile(jpg)) else png
    if not (os.path.isfile(p) and os.path.getsize(p) > 0):
        if os.path.isfile(jpg):
            p = jpg
        else:
            raise ApiError(404, "image_not_found", "图片不存在：%s" % iid)
    cache = "private, max-age=604800" if t else "no-cache"
    return FileResponse(p, media_type="image/jpeg" if p.lower().endswith(".jpg") else "image/png",
                        headers={"Cache-Control": cache})


# ---------- 媒体表（P2 media 索引） ----------
@router.get("/media")
def list_media(kind: str = Query(""), project_id: str = Query(""), include_deleted: bool = Query(False)):
    return {"media": media_repo.list_media(kind=kind, project_id=project_id, include_deleted=include_deleted)}


@router.get("/media/{mid}")
def get_media(mid: str):
    m = media_repo.get(str(mid or "").strip())
    if not m:
        raise ApiError(404, "media_not_found", "媒体不存在：%s" % mid)
    return {"media": m}


def _media_file_response(rel_path: str, label: str):
    if not rel_path:
        raise ApiError(404, "media_file_missing", "%s 没有文件路径" % label)
    if not os.path.isabs(rel_path):
        rel_path = os.path.join(context.cfg().get("output_dir") or "", rel_path)
    if not (os.path.isfile(rel_path) and os.path.getsize(rel_path) > 0):
        raise ApiError(404, "media_file_missing", "%s 文件不存在" % label)
    mt = "video/mp4" if rel_path.lower().endswith(".mp4") else (
        "image/jpeg" if rel_path.lower().endswith((".jpg", ".jpeg")) else "image/png")
    return FileResponse(rel_path, media_type=mt, headers={"Cache-Control": "no-store"})


@router.get("/media/{mid}/file")
def media_file(mid: str):
    m = media_repo.get(str(mid or "").strip())
    if not m:
        raise ApiError(404, "media_not_found", "媒体不存在：%s" % mid)
    return _media_file_response(str(m.get("file_path") or m.get("path") or ""), "媒体 %s" % mid)


@router.get("/media/{mid}/poster")
def media_poster(mid: str):
    m = media_repo.get(str(mid or "").strip())
    if not m:
        raise ApiError(404, "media_not_found", "媒体不存在：%s" % mid)
    return _media_file_response(str(m.get("poster_path") or ""), "媒体 %s 封面" % mid)


# ---------- 成片档案 ----------
@router.get("/archive")
def list_archive():
    cfg = context.cfg()
    items = archive_service.archive_list(cfg)
    return {"archive": items, "data": items, "dir": archive_service.archive_dir(cfg)}


def archive_paths(cfg: dict, aid: str):
    aid = str(aid or "").strip()
    if not aid.replace("-", "").replace("_", "").isalnum():
        raise ApiError(400, "bad_id", "bad archive id")
    return archive_service.archive_paths(archive_service.archive_dir(cfg), aid)


@router.get("/archive/{aid}/meta")
def archive_meta(aid: str):
    mp4, jp, _poster = archive_paths(context.cfg(), aid)
    meta = {}
    if os.path.isfile(jp):
        try:
            with open(jp, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            pass
    return {"id": aid, "meta": meta}


@router.post("/archive/{aid}")
def archive_start(aid: str, body: dict | None = Body(default=None)):
    cfg = context.cfg()
    data = body if isinstance(body, dict) else {}
    res = archive_service.archive_start(cfg, str(aid or "").strip(), context.tela_url(), data)
    if isinstance(res, dict) and res.get("ok") is False:
        raise ApiError(502, "archive_failed", str(res.get("error") or "归档失败"), res)
    return res


@router.delete("/archive/{aid}")
def archive_delete(aid: str):
    ok, code, msg = archive_service.archive_delete(context.cfg(), str(aid or "").strip())
    if not ok:
        raise ApiError(409 if code == "in_use" else 404, code, msg)
    return {"ok": True, "id": aid}


@router.get("/archive/{aid}/video")
def archive_video(aid: str):
    mp4, _jp, _poster = archive_paths(context.cfg(), aid)
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        raise ApiError(404, "archive_not_found", "not archived")
    # 归档 id 唯一不可变，可放心让浏览器缓存；FileResponse 原生支持 Range，<video> 可按需拉流
    return FileResponse(mp4, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/archive/{aid}/poster")
def archive_poster(aid: str, w: int = Query(0), t: str = Query("")):
    cfg = context.cfg()
    _mp4, _jp, _poster = archive_paths(cfg, aid)
    if w > 0:
        thumb = archive_service.archive_poster_thumb(cfg, aid, w)
        if thumb:
            return FileResponse(thumb, media_type="image/jpeg",
                                headers={"Cache-Control": "private, max-age=604800"})
    jpg = archive_service.archive_poster_path(archive_service.archive_dir(cfg), aid)
    if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
        archive_service.archive_poster_gen(cfg, aid)
    if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
        raise ApiError(404, "poster_unavailable", "poster unavailable")
    cache = "private, max-age=604800" if (w > 0 or t) else "no-cache"
    return FileResponse(jpg, media_type="image/jpeg", headers={"Cache-Control": cache})


# ---------- 合成 ----------
def _norm_scope(val) -> str:
    return normalize_compose_scope(val)


@router.get("/projects/{pid}/compose")
def get_compose(pid: str, scope: str = Query("all")):
    _require_project(pid)
    sc = _norm_scope(scope)
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    return compose_service.compose_snapshot(context.cfg(), pid, sc)


@router.delete("/projects/{pid}/compose")
def delete_compose(pid: str, scope: str = Query("all")):
    _require_project(pid)
    sc = _norm_scope(scope)
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    proj = story_service.normalize_story_project(story_service.load_story_project(pid))
    if not compose_scope_exists(proj, sc):
        raise ApiError(404, "scene_not_found", "场次不存在：%s" % sc)
    with compose_service.COMPOSE_LOCK:
        if pid in compose_service.COMPOSE_RUNNING:
            raise ApiError(409, "busy", "正在合成中，等它结束再清空")
    od = compose_service.compose_scope_dir(pid, sc)
    for f in (compose_service.compose_state_path(pid, sc), compose_service.compose_final(pid, sc),
              compose_service.compose_poster(pid, sc), compose_service.compose_ass(pid, sc),
              compose_service.compose_srt(pid, sc),
              os.path.join(od, "final.part.mp4"), os.path.join(od, "final.part.ass"),
              os.path.join(od, "final.part.srt"), os.path.join(od, "ffmpeg.err.log")):
        try:
            os.remove(f)
        except OSError:
            pass
    return compose_service.compose_snapshot(context.cfg(), pid, sc)


@router.post("/projects/{pid}/compose", status_code=202)
def submit_compose(pid: str, body: dict | None = Body(default=None), scope: str = Query("")):
    _require_project(pid)
    cfg = context.cfg()
    data = body if isinstance(body, dict) else {}
    sc = _norm_scope(data.get("scope") or scope or "all")
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    proj = story_service.normalize_story_project(story_service.load_story_project(pid))
    if not compose_scope_exists(proj, sc):
        raise ApiError(404, "scene_not_found", "场次不存在：%s" % sc)
    allow_partial = bool(data.get("allow_partial"))
    sub_on = bool(data.get("subtitles", True))
    shots = compose_service.compose_shot_list(proj, sc)
    scene_title = ""
    if sc != "all":
        for s in proj.get("scenes") or []:
            if isinstance(s, dict) and str(s.get("id") or "").strip().upper() == sc:
                scene_title = str(s.get("title") or s.get("name") or "").strip()
                break
    scope_label = ("场次 %s%s" % (sc, (" " + scene_title) if scene_title else "")) if sc != "all" else "全部场次"
    if not shots:
        raise ApiError(400, "no_shots", ("%s 还没有分镜，先去「分镜」页生成" % scope_label) if sc != "all"
                       else "项目还没有分镜，先去「分镜」页生成")
    arc = set(str(x.get("id")) for x in archive_service.archive_list(cfg))
    missing = [x["shot"] for x in shots if not x["vid"] or x["vid"] not in arc]
    if missing and not allow_partial:
        tail_txt = "、".join(missing[:12]) + ("…" if len(missing) > 12 else "")
        raise ApiError(400, "missing_media",
                       "%s 还有 %d 个镜头没有选定成片：%s" % (scope_label, len(missing), tail_txt),
                       {"missing": missing, "scope": sc})
    plan = [x for x in shots if x["vid"] and x["vid"] in arc]
    if not plan:
        raise ApiError(400, "no_media", "%s 还没有任何镜头选定成片，先去分镜页生视频或选片" % scope_label,
                       {"missing": missing, "scope": sc})
    with compose_service.COMPOSE_LOCK:
        if pid in compose_service.COMPOSE_RUNNING:
            raise ApiError(409, "busy", "这个项目正在合成中，请稍候")
        compose_service.COMPOSE_RUNNING.add(pid)
    st = {
        "scope": sc,
        "status": "running", "progress": 1, "step": "准备合成 %s…" % scope_label, "error": "",
        "fingerprint": compose_service.compose_fingerprint(shots), "created_at": int(time.time()), "finished_at": 0,
        "total_shots": len(shots), "count": len(plan), "partial": bool(missing), "skipped": missing,
        "plan": plan,
        "subtitles_enabled": sub_on,
        "subtitles": {"enabled": sub_on, "count": 0},
        "shots": [{"shot": x["shot"], "vid": x["vid"], "scene": x.get("scene") or "",
                   "title": x.get("title") or "", "frames": x.get("frames") or 0} for x in plan],
    }
    try:
        runtime_workers.ensure_registered()
        sj = SCHEDULER.submit(
            "compose.run",
            payload={"project": pid, "scope": sc, "cfg": job_cfg_snapshot(cfg)},
            resource="cpu:ffmpeg", priority=10,
            idempotency_key="compose:%s:%s" % (pid, sc))
        st["job_id"] = str(sj.get("id") or "")
    except Exception as exc:
        with compose_service.COMPOSE_LOCK:
            compose_service.COMPOSE_RUNNING.discard(pid)
        st.update(status="failed", step="合成提交失败", error="无法提交合成任务：%s" % exc,
                  finished_at=int(time.time()))
        compose_service.compose_state_save(pid, st, sc)
        raise ApiError(500, "compose_submit_failed", st["error"])
    compose_service.compose_state_save(pid, st, sc)
    try:
        HUB.publish("compose.updated", {
            "project_id": pid, "scope": sc,
            **{k: st.get(k) for k in ("status", "progress", "step", "error", "duration", "count",
                                      "created_at", "finished_at")},
        }, persist=False)
    except Exception:
        pass
    return compose_service.compose_snapshot(cfg, pid, sc)


@router.get("/projects/{pid}/compose/video")
def compose_video(pid: str, scope: str = Query("all"), t: str = Query("")):
    _require_project(pid)
    sc = _norm_scope(scope)
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    f = compose_service.compose_final(pid, sc)
    if not (os.path.isfile(f) and os.path.getsize(f) > 0):
        raise ApiError(404, "compose_not_ready", "还没有合成成片")
    cache = "private, max-age=86400" if t else "no-cache"
    return FileResponse(f, media_type="video/mp4", headers={"Cache-Control": cache})


@router.get("/projects/{pid}/compose/srt")
def compose_srt(pid: str, scope: str = Query("all")):
    _require_project(pid)
    sc = _norm_scope(scope)
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    f = compose_service.compose_srt(pid, sc)
    if not (os.path.isfile(f) and os.path.getsize(f) > 0):
        raise ApiError(404, "subtitle_not_ready", "还没有字幕文件，请先开启「合成时加字幕」并重新合成")
    return FileResponse(f, media_type="application/x-subrip; charset=utf-8",
                        headers={"Cache-Control": "no-store",
                                 "Content-Disposition": 'attachment; filename="subtitles.srt"'})

@router.get("/projects/{pid}/compose/poster")
def compose_poster(pid: str, scope: str = Query("all"), t: str = Query(""), w: int = Query(0)):
    _require_project(pid)
    sc = _norm_scope(scope)
    if not sc:
        raise ApiError(400, "bad_scope", "scope 参数不合法")
    jpg = compose_service.compose_poster(pid, sc)
    if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
        src = compose_service.compose_final(pid, sc)
        ff = archive_service.find_ffmpeg(context.cfg())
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
        raise ApiError(404, "compose_poster_missing", "还没有合成封面")
    if w > 0:
        ff = archive_service.find_ffmpeg(context.cfg())
        out = os.path.join(os.path.dirname(jpg), "thumbs", os.path.basename(jpg) + "_w%d.jpg" % w)
        thumb = image_store.make_thumb(jpg, out, image_store.clamp_thumb_width(w), ff)
        if thumb:
            return FileResponse(thumb, media_type="image/jpeg",
                                headers={"Cache-Control": "private, max-age=604800"})
    cache = "private, max-age=604800" if (w > 0 or t) else "no-cache"
    return FileResponse(jpg, media_type="image/jpeg", headers={"Cache-Control": cache})