# -*- coding: utf-8 -*-
"""任务、事件流（SSE）、批量任务、草稿。"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ...core.runtime import RT, valid_job_id
from ...runtime.events import CLOSED, HUB
from ...runtime.scheduler import SCHEDULER, public_job
from ...services import batch as batch_service
from ...services import draft as draft_service
from ...services import image_gen as image_gen_service
from ...services import image_store
from ...services import jobs_store
from ...services import video_gen as video_gen_service
from ...services.archive import find_ffmpeg, upstream_headers
from .. import context
from ..deps import require_project as _require_project
from ..errors import ApiError
from ..schemas import (BatchEnvelope, BatchStartResponse, ImageJobListResponse, ImageJobSubmitResponse,
                       JobEnvelope, JobListResponse, VideoJobListResponse, VideoJobSubmitResponse)

router = APIRouter(tags=["jobs"])


# ---------- 视频任务（统一 Job：kind=video.generate + 旧 VIDEO_JOBS 历史行只读兼容） ----------
@router.get("/video-jobs", response_model=VideoJobListResponse)
def get_video_jobs():
    jobs = video_gen_service.video_jobs_public()
    updated = max([int(j.get("createdAt") or 0) for j in jobs] or [0])
    return {"jobs": jobs, "updated_at": updated}


@router.post("/video-jobs", status_code=202, response_model=VideoJobSubmitResponse)
def create_video_job(body: dict | None = Body(default=None)):
    data = body if isinstance(body, dict) else {}
    status, payload = video_gen_service.submit_video_job(context.cfg(), context.tela_url(), data)
    if status != 200 or not payload.get("ok"):
        raise ApiError(status if status >= 400 else 409,
                       str((payload or {}).get("code") or "video_job_rejected"),
                       str((payload or {}).get("error") or "无法提交视频任务"), payload)
    return {"job_id": payload.get("job_id"), "job": payload.get("job")}


@router.get("/video-jobs/{jid}/preview")
def get_video_job_preview(jid: str):
    """实时预览帧：前端只认统一任务 id，由服务端映射到 Tela 上游任务 id 再取图。"""
    jid = str(jid or "").strip()
    res = video_gen_service.fetch_preview_for_job(context.cfg(), context.tela_url(), jid)
    if not res:
        raise ApiError(404, "preview_unavailable", "预览不可用")
    status, raw, ctype = res
    if status != 200 or not raw:
        raise ApiError(404, "preview_unavailable", "预览不可用")
    return Response(content=raw, media_type=ctype, headers={"Cache-Control": "no-store"})


def _tela_video_get(tela_url: str, cfg: dict, jid: str):
    parts = urlsplit(tela_url)
    conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", parts.port or 80, timeout=6)
    try:
        conn.request("GET", "/v1/videos/" + jid, headers=upstream_headers(cfg))
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {"error": {"message": raw[:200]}}
        return r.status, data
    finally:
        conn.close()


@router.get("/video-jobs/{jid}/stream")
async def stream_video_job(jid: str, request: Request):
    """视频任务进度 SSE。

    统一 Job 时代：从调度任务（video.generate）投影成 video.updated 事件（不再轮询 Tela）；
    只有历史遗留的旧任务 id（不在调度器里）才回落到旧的 Tela 直查路径。
    """
    jid = str(jid or "").strip()
    if not jid or not jid.replace("-", "").replace("_", "").isalnum():
        raise ApiError(400, "bad_id", "bad job id")
    cfg = context.cfg()
    tela = context.tela_url()

    def _sse(job: dict) -> str:
        return "event: video.updated\ndata: %s\n\n" % json.dumps(
            video_gen_service.video_update_from_job(job), ensure_ascii=False)

    async def gen():
        t0 = time.time()
        yield ": connected\n\n"
        # 1) 统一 Job：从调度任务投影进度
        try:
            job = await run_in_threadpool(SCHEDULER.get_job, jid)
        except Exception:
            job = None
        if job is not None and job.get("kind") == "video.generate":
            yield _sse(job)
            if str(job.get("status") or "") in ("queued", "running"):
                sub = HUB.open_subscription(None)
                last_out = time.time()
                try:
                    while True:
                        if await request.is_disconnected():
                            break
                        if time.time() - t0 > 45 * 60:
                            yield "event: video.error\ndata: %s\n\n" % json.dumps(
                                {"message": "任务等待超时（超过 45 分钟没有结束）"}, ensure_ascii=False)
                            break
                        # 非阻塞轮询事件队列（不占线程池线程），空转时每 5s 发一次 ping
                        ev = sub.next_event_nowait()
                        if ev is None:
                            if time.time() - last_out >= 5.0:
                                last_out = time.time()
                                yield ": ping\n\n"
                            await asyncio.sleep(0.1)
                            continue
                        last_out = time.time()
                        if ev is CLOSED:
                            break
                        if ev.get("type") != "job.updated":
                            continue
                        j = (ev.get("data") or {}).get("job") or {}
                        if str(j.get("id") or "") != jid or j.get("kind") != "video.generate":
                            continue
                        yield _sse(j)
                        if str(j.get("status") or "") not in ("queued", "running"):
                            break
                finally:
                    try:
                        sub.close()
                    except Exception:
                        pass
            return
        # 2) 历史任务 id（旧版直接提交 Tela 留下的记录）：保持原来的 Tela 轮询路径
        while True:
            if await request.is_disconnected():
                break
            if time.time() - t0 > 45 * 60:
                yield "event: video.error\ndata: %s\n\n" % json.dumps(
                    {"message": "任务等待超时（超过 45 分钟没有结束）"}, ensure_ascii=False)
                break
            try:
                status, data = await run_in_threadpool(_tela_video_get, tela, cfg, jid)
            except Exception as exc:
                yield "event: video.error\ndata: %s\n\n" % json.dumps(
                    {"message": "查询任务状态失败：%s" % exc, "retry": True}, ensure_ascii=False)
                await asyncio.sleep(1.5)
                continue
            if status == 404:
                yield "event: video.error\ndata: %s\n\n" % json.dumps(
                    {"message": "Tela 已无此任务（服务重启或结果过期）", "status": 404}, ensure_ascii=False)
                break
            if status != 200:
                msg = ""
                if isinstance(data, dict):
                    msg = str((data.get("error") or {}).get("message") or data.get("error") or "")
                yield "event: video.error\ndata: %s\n\n" % json.dumps(
                    {"message": msg or ("HTTP %d" % status), "status": status}, ensure_ascii=False)
                break
            yield "event: video.updated\ndata: %s\n\n" % json.dumps(data, ensure_ascii=False)
            st = str((data or {}).get("status") or "")
            if st not in ("queued", "in_progress"):
                patch = {"status": st}
                if st == "completed":
                    patch["progress"] = 100
                    patch["error"] = None
                elif st in ("failed", "cancelled"):
                    err_obj = (data or {}).get("error")
                    if isinstance(err_obj, dict):
                        patch["error"] = str(err_obj.get("message") or json.dumps(err_obj, ensure_ascii=False))
                    else:
                        patch["error"] = str(err_obj or ("任务已取消" if st == "cancelled" else "视频生成失败"))
                try:
                    ev = float((data or {}).get("elapsed_s"))
                    if ev > 0:
                        patch["elapsed"] = round(ev, 3)
                except (TypeError, ValueError):
                    pass
                try:
                    await run_in_threadpool(jobs_store.jobs_patch_locked, jid, patch)
                except Exception:
                    pass
                break
            await asyncio.sleep(0.7)

    return StreamingResponse(gen(), media_type="text/event-stream; charset=utf-8",
                             headers={"Cache-Control": "no-cache, no-transform",
                                      "X-Accel-Buffering": "no"})


# ---------- 图片生成任务 ----------
@router.get("/image-jobs", response_model=ImageJobListResponse)
def list_image_jobs(active_only: bool = Query(False)):
    return {"jobs": image_gen_service.gen_jobs_public(active_only=active_only)}


@router.post("/image-jobs", status_code=202, response_model=ImageJobSubmitResponse)
def create_image_job(body: dict | None = Body(default=None)):
    data = body if isinstance(body, dict) else {}
    status, payload = image_gen_service.gen_image_submit(context.cfg(), context.tela_url(), data)
    if status != 200 or not payload.get("ok"):
        raise ApiError(status if status >= 400 else 409, "image_job_rejected",
                       str((payload or {}).get("error") or "无法提交生图任务"), payload)
    job = payload.get("job") or {}
    return {"job_id": job.get("id"), "job": job, "provider": payload.get("provider"),
            "reused": bool(payload.get("reused"))}


@router.post("/image-jobs/{jid}/cancel", response_model=JobEnvelope)
def cancel_image_job(jid: str):
    jid = str(jid or "").strip()
    for j in SCHEDULER.list_jobs(active_only=True, limit=1000):
        if j.get("kind") != "image.generate":
            continue
        if str(j.get("legacy_id") or "") == jid or str(j.get("id") or "") == jid:
            job = SCHEDULER.cancel(str(j.get("id") or ""))
            return {"job": public_job(job or j)}
    raise ApiError(404, "job_not_found", "没有运行中的生图任务：%s" % jid)


# ---------- 统一任务列表（调度器 Job + 旧 video 任务记录） ----------
def _video_jobs() -> list:
    try:
        data = jobs_store.jobs_load() or {}
        return [j for j in (data.get("jobs") or []) if isinstance(j, dict)]
    except Exception:
        return []


def _is_active(j: dict) -> bool:
    return j.get("status") in ("queued", "running", "in_progress")


def _merged_jobs(active_only: bool = False, kind: str = "", status: str = "", limit: int = 100) -> list:
    out = {}
    try:
        for j in SCHEDULER.list_jobs(active_only=active_only, limit=1000):
            item = public_job(j)
            item.setdefault("source", "scheduler")
            out[str(item.get("id"))] = item
    except Exception:
        pass
    for j in _video_jobs():
        jid = str(j.get("id") or "")
        if not jid or jid in out:
            continue
        item = dict(j)
        item["source"] = "video"
        item.setdefault("kind", "video")
        out[jid] = item
    items = list(out.values())
    if active_only:
        items = [j for j in items if _is_active(j)]
    if kind:
        k = str(kind)
        if k == "video":
            items = [j for j in items if j.get("source") == "video" or j.get("kind") in ("video", "video.generate")]
        elif k == "image":
            items = [j for j in items if j.get("kind") in ("image", "image.generate")]
        else:
            items = [j for j in items if j.get("kind") == k]
    if status:
        st = str(status)
        items = [j for j in items if j.get("status") == st]
    items.sort(key=lambda j: (int(j.get("created_at") or j.get("createdAt") or 0), str(j.get("id") or "")),
               reverse=True)
    try:
        lim = max(1, min(1000, int(limit or 100)))
    except (TypeError, ValueError):
        lim = 100
    return items[:lim]


@router.get("/jobs", response_model=JobListResponse)
def list_jobs(active: bool = Query(False), kind: str = Query(""), status: str = Query(""),
              limit: int = Query(100, ge=1, le=1000)):
    items = _merged_jobs(active_only=active, kind=kind, status=status, limit=limit)
    return {"jobs": items, "total": len(items), "stats": SCHEDULER.stats()}


@router.get("/jobs/{jid}", response_model=JobEnvelope)
def get_job(jid: str):
    jid = str(jid or "").strip()
    job = SCHEDULER.get_job(jid)
    if job is not None:
        job = public_job(dict(job))
        job.setdefault("source", "scheduler")
        return {"job": job}
    for j in _video_jobs():
        if str(j.get("id") or "") == jid:
            item = dict(j)
            item["source"] = "video"
            return {"job": item}
    # 兼容：用旧 image job id 查调度器里对应的任务
    for j in SCHEDULER.list_jobs(limit=1000):
        if str(j.get("legacy_id") or "") == jid:
            return {"job": public_job(j)}
    raise ApiError(404, "job_not_found", "任务不存在：%s" % jid)


@router.post("/jobs/{jid}/cancel", response_model=JobEnvelope)
def cancel_job(jid: str):
    jid = str(jid or "").strip()
    job = SCHEDULER.cancel(jid)
    if job is None:
        # 兼容旧 image job id（legacy_id）
        for j in SCHEDULER.list_jobs(active_only=True, limit=1000):
            if str(j.get("legacy_id") or "") == jid:
                job = SCHEDULER.cancel(str(j.get("id") or ""))
                break
    if job is None:
        for j in _video_jobs():
            if str(j.get("id") or "") == jid:
                if _is_active(j):
                    raise ApiError(409, "cancel_unsupported",
                                   "交互式视频任务由 Tela 直接管理，当前暂不支持取消")
                raise ApiError(404, "job_not_active", "任务已结束，无法取消")
        raise ApiError(404, "job_not_found", "任务不存在：%s" % jid)
    return {"job": public_job(job)}


def image_event_for_job_update(ev: dict):
    """job.updated(image.generate) → 附带一份投影好的 image.updated，兼容前端既有生图监听。"""
    if not isinstance(ev, dict) or ev.get("type") != "job.updated":
        return None
    j = (ev.get("data") or {}).get("job") or {}
    if not isinstance(j, dict) or j.get("kind") != "image.generate":
        return None
    try:
        full = SCHEDULER.get_job(str(j.get("id") or "")) or j
        pub = image_gen_service.image_job_public(full)
        if not pub.get("id"):
            return None
        return {"at": ev.get("at"), "type": "image.updated", "data": {"job": pub}}
    except Exception:
        return None


# ---------- 事件流 /api/v1/events（SSE，支持 Last-Event-ID 回放） ----------
@router.get("/events")
async def events(request: Request, last_id: str = Query(""), timeout: float = Query(0.0, ge=0, le=60)):
    raw = (request.headers.get("last-event-id") or last_id or "").strip()
    lid = int(raw) if raw.isdigit() else None
    sub = HUB.open_subscription(lid)

    async def gen():
        t0 = time.time()
        last_out = time.time()
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                remaining = None if timeout <= 0 else timeout - (time.time() - t0)
                if remaining is not None and remaining <= 0:
                    break
                ev = sub.next_event_nowait()
                if ev is CLOSED:
                    break
                if ev is None:
                    if timeout > 0 and time.time() - t0 >= timeout:
                        break
                    if time.time() - last_out >= 10.0:
                        last_out = time.time()
                        yield ": ping\n\n"
                    await asyncio.sleep(0.1)
                    continue
                last_out = time.time()
                chunk = ""
                if ev.get("id"):
                    chunk += "id: %s\n" % ev["id"]
                chunk += "event: %s\n" % ev.get("type", "message")
                chunk += "data: %s\n\n" % json.dumps(ev, ensure_ascii=False)
                extra = await run_in_threadpool(image_event_for_job_update, ev)
                if extra:
                    chunk += "event: image.updated\ndata: %s\n\n" % json.dumps(extra, ensure_ascii=False)
                yield chunk
        finally:
            try:
                sub.close()
            except Exception:
                pass

    return StreamingResponse(gen(), media_type="text/event-stream; charset=utf-8",
                             headers={"Cache-Control": "no-cache, no-transform",
                                      "X-Accel-Buffering": "no"})


# ---------- 批量任务 ----------
@router.get("/batches", response_model=BatchEnvelope)
def get_batch():
    return {"batch": batch_service.batch_snapshot()}


@router.post("/projects/{pid}/batches", status_code=202, response_model=BatchStartResponse)
def start_batch(pid: str, body: dict | None = Body(default=None)):
    _require_project(pid)
    data = dict(body) if isinstance(body, dict) else {}
    data["project"] = pid
    if data.get("scene_id") and not data.get("scene"):
        data["scene"] = data.get("scene_id")
    status, payload = batch_service.batch_start(context.cfg(), context.tela_url(), data)
    if status != 200 or not payload.get("ok"):
        err = payload.get("error") if isinstance(payload, dict) else None
        raise ApiError(status if status >= 400 else 409, "batch_rejected",
                       str(err or "无法启动批量任务"), payload)
    return {"batch": payload.get("batch"), "job_id": payload.get("job_id") or ""}


@router.post("/batches/cancel", response_model=BatchEnvelope)
def cancel_batch():
    return {"batch": batch_service.batch_cancel()}


@router.post("/batches/{bid}/cancel", response_model=BatchEnvelope)
def cancel_batch_by_id(bid: str):
    bid = str(bid or "").strip()
    snap = batch_service.batch_cancel_by_id(bid)
    if snap is None:
        raise ApiError(404, "batch_not_found", "没有找到运行中的批量任务：%s" % bid)
    return {"batch": snap}


# ---------- 草稿 ----------
@router.get("/draft")
def get_draft():
    return {"draft": draft_service.draft_load(), "dir": RT.draft_dir}


@router.put("/draft")
@router.patch("/draft")
def put_draft(body: dict = Body(...)):
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "body must be object")
    return {"draft": draft_service.draft_save(body)}


@router.put("/draft/files/{fid}")
async def put_draft_file(fid: str, request: Request):
    if not valid_job_id(fid):
        raise ApiError(400, "bad_id", "bad id")
    raw = await request.body()
    if not raw:
        raise ApiError(400, "empty_file", "empty file")
    os.makedirs(RT.draft_files_dir, exist_ok=True)
    data_path, mime_path, part_path = draft_service.draft_file_paths(fid)
    ctype = (request.headers.get("content-type") or "application/octet-stream")[:120]

    def _write():
        try:
            with open(part_path, "wb") as fh:
                fh.write(raw)
            os.replace(part_path, data_path)
            with open(mime_path, "w", encoding="utf-8") as fh:
                fh.write(ctype)
        except Exception:
            try:
                os.remove(part_path)
            except OSError:
                pass
            raise
    try:
        await run_in_threadpool(_write)
    except Exception as exc:
        raise ApiError(500, "draft_file_write_failed", str(exc))
    return {"id": fid, "size": len(raw)}


@router.get("/draft/files/{fid}")
def get_draft_file(fid: str, w: int = Query(0)):
    if not valid_job_id(fid):
        raise ApiError(400, "bad_id", "bad id")
    data_path, mime_path, _part = draft_service.draft_file_paths(fid)
    if not os.path.isfile(data_path):
        raise ApiError(404, "draft_file_missing", "draft file missing")
    ctype = "application/octet-stream"
    if os.path.isfile(mime_path):
        try:
            with open(mime_path, "r", encoding="utf-8") as fh:
                ctype = fh.read().strip() or ctype
        except OSError:
            pass
    if w > 0 and ctype.lower().startswith("image/"):
        tw = image_store.clamp_thumb_width(w)
        out = os.path.join(RT.draft_files_dir, "thumbs", "%s_w%d.jpg" % (fid, tw))
        thumb = image_store.make_thumb(data_path, out, tw, find_ffmpeg(context.cfg()))
        if thumb:
            return FileResponse(thumb, media_type="image/jpeg",
                                headers={"Cache-Control": "private, max-age=604800"})
    # 带 w= 的请求会落到缩略图分支；原文件仍交给浏览器校验（可能被同 id 重新上传覆盖）
    return FileResponse(data_path, media_type=ctype, headers={"Cache-Control": "no-cache"})


@router.delete("/draft/files/{fid}")
def delete_draft_file(fid: str):
    if not valid_job_id(fid):
        raise ApiError(400, "bad_id", "bad id")
    data_path, mime_path, part_path = draft_service.draft_file_paths(fid)
    for p in (data_path, mime_path, part_path):
        try:
            os.remove(p)
        except OSError:
            pass
    return {"ok": True}