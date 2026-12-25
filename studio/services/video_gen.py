# -*- coding: utf-8 -*-
"""交互式视频生成：统一走 JobScheduler（kind=video.generate）。

- 任务 id 用调度任务 id（job_xxx），归档目录、绑定、前端任务列表都用它；
  Tela 上游任务 id 只存在运行期映射 ``VIDEO_TELA_IDS`` 与归档 sidecar 的 ``tela_id`` / ``upstream``。
- worker 在 ``GPU_ARBITER.lease("gpu:tela:video")`` 下提交 Tela、轮询、归档并自动回填镜头；
  取消时尽力请求 Tela DELETE，若上游不支持取消则等它自然终态（期间仍持租约，避免并发抢显存）。
- 参考图 data URI 只放进程内 ``VIDEO_REFS``，不进调度任务 payload（避免把大段 base64 写库）。
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
from urllib.parse import urlsplit

from ..core.config import job_cfg_snapshot
from ..core.runtime import upstream_headers
from ..runtime.events import HUB
from ..runtime.gpu import GPU_ARBITER
from ..runtime.scheduler import SCHEDULER, JobCancelled, JobError
from .archive import archive_fetch, archive_save_meta, auto_bind_archived_shot
from .image_gen import tela_http_json
from .tela_process import served_mode_error
from .translation import TranslationError, translate_video_prompt

MAX_REFS = 9
VIDEO_TELA_LOCK = threading.Lock()
VIDEO_REFS: dict[str, dict] = {}      # ref_key -> {"refs": [...], "first_frame": "data:..."}
VIDEO_TELA_IDS: dict[str, str] = {}   # 调度任务 id -> Tela 视频 id（运行期：预览/取消）

_STATUS_MAP = {
    "queued": "queued",
    "running": "in_progress",
    "succeeded": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "failed",
}


def _clean_owner(owner) -> dict:
    if not isinstance(owner, dict):
        return {"type": "gen"}
    typ = str(owner.get("type") or "gen").strip().lower()
    if typ == "shot":
        shot = str(owner.get("shot") or "").strip().upper()
        pid = str(owner.get("project") or "").strip()
        if shot and pid:
            return {"type": "shot", "shot": shot, "project": pid}
    return {"type": "gen"}


def _owner_project_context(owner: dict) -> tuple[dict | None, int]:
    """读 owner 镜头所属项目与 prev_tail 槽位（只用于翻译上下文/硬首帧清理）。"""
    if not isinstance(owner, dict) or owner.get("type") != "shot":
        return None, 0
    pid = str(owner.get("project") or "").strip()
    sid = str(owner.get("shot") or "").strip().upper()
    if not pid or not sid:
        return None, 0
    try:
        from .story import load_story_project, normalize_story_project
        proj = normalize_story_project(load_story_project(pid))
    except Exception:
        return None, 0
    tail_slot = 0
    for sc in (proj.get("scenes") or []):
        for sh in ((sc or {}).get("shots") or []):
            if not isinstance(sh, dict) or str(sh.get("id") or "").upper() != sid:
                continue
            for r in (sh.get("refs") or []):
                if isinstance(r, dict) and r.get("type") == "prev_tail":
                    try:
                        tail_slot = int(r.get("slot") or 0)
                    except (TypeError, ValueError):
                        tail_slot = 0
                    break
    return proj, tail_slot


def _error_message(job: dict, status: str) -> str:
    if status == "failed":
        err = job.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or "视频生成失败")
        return str(err or "视频生成失败")
    if status == "cancelled":
        return "任务已取消"
    return ""


def _map_status(sched_status: str) -> str:
    return _STATUS_MAP.get(str(sched_status or ""), str(sched_status or ""))


def video_job_public(job: dict) -> dict:
    """调度任务 → 前端 ``Job`` 形状（camelCase，兼容 useVideoJobs 现有字段）。"""
    job = job if isinstance(job, dict) else {}
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    st = _map_status(job.get("status"))
    progress = 100 if st == "completed" else int(job.get("progress") or 0)
    created = int(job.get("created_at") or 0)
    started = int(job.get("started_at") or 0)
    finished = int(job.get("finished_at") or 0)
    elapsed = result.get("elapsed")
    if elapsed in (None, "") and st in ("completed", "failed") and started and finished:
        elapsed = round(max(0.0, float(finished - started)), 2)
    seed = result.get("seed")
    if seed is None:
        seed = payload.get("seed")
    if seed is None:
        seed = job.get("seed", -1)
    return {
        "id": str(job.get("id") or ""),
        "createdAt": created,
        "prompt": str(payload.get("prompt_zh") or payload.get("prompt") or ""),
        "prompt_en": (str(payload.get("prompt") or "") if payload.get("prompt_zh") else ""),
        "model": str(result.get("model") or payload.get("model") or ""),
        "size": str(result.get("size") or payload.get("size") or ""),
        "frames": int(result.get("frames") or payload.get("frames") or 0),
        "seed": seed,
        "status": st,
        "progress": progress,
        "stage": str(job.get("stage") or ""),
        "error": _error_message(job, st) or None,
        "poster": "",
        "elapsed": elapsed,
        "archived": bool(result.get("archived")),
        "bound": bool(result.get("bound")),
        "first_frame": bool(payload.get("has_first_frame")),
        "owner": payload.get("owner") if isinstance(payload.get("owner"), dict) else None,
        "job_id": str(job.get("id") or ""),
    }


def video_jobs_public(limit: int = 300) -> list:
    """统一视频任务列表：调度器里的 video.generate 任务 + 旧版 VIDEO_JOBS 历史行（只读兼容）。"""
    out: dict[str, dict] = {}
    try:
        for j in SCHEDULER.list_jobs(kind="video.generate", limit=limit):
            item = video_job_public(j)
            if item.get("id"):
                out[item["id"]] = item
    except Exception:
        pass
    try:
        from .jobs_store import jobs_load
        legacy = (jobs_load() or {}).get("jobs") or []
        for j in legacy:
            if not isinstance(j, dict):
                continue
            jid = str(j.get("id") or "")
            if not jid or jid in out:
                continue
            item = dict(j)
            item.setdefault("createdAt", int(j.get("createdAt") or j.get("created_at") or 0))
            out[jid] = item
    except Exception:
        pass
    items = list(out.values())
    items.sort(key=lambda j: (int(j.get("createdAt") or 0), str(j.get("id") or "")), reverse=True)
    try:
        lim = max(1, min(1000, int(limit or 300)))
    except (TypeError, ValueError):
        lim = 300
    return items[:lim]


def video_job_by_id(jid: str):
    """按统一任务 id 查任务（内部 job，含 payload）；旧记录返回 None。"""
    job = SCHEDULER.get_job(str(jid or ""))
    if job is not None and job.get("kind") == "video.generate":
        return job
    return None


def tela_id_for_job(jid: str) -> str:
    jid = str(jid or "")
    with VIDEO_TELA_LOCK:
        tid = VIDEO_TELA_IDS.get(jid)
    if tid:
        return tid
    job = video_job_by_id(jid)
    if job:
        res = job.get("result") if isinstance(job.get("result"), dict) else {}
        return str(res.get("tela_id") or "")
    return ""


def tela_id_managed(tela_id: str) -> bool:
    """该 Tela 视频 id 是否已由统一视频任务接管（归档看门狗跳过，避免重复归档）。"""
    tela_id = str(tela_id or "")
    if not tela_id:
        return False
    with VIDEO_TELA_LOCK:
        if tela_id in VIDEO_TELA_IDS.values():
            return True
    try:
        for j in SCHEDULER.list_jobs(kind="video.generate", limit=200):
            res = j.get("result") if isinstance(j.get("result"), dict) else {}
            if str(res.get("tela_id") or "") == tela_id:
                return True
            if j.get("status") in ("queued", "running") and isinstance(j.get("payload"), dict):
                pass
    except Exception:
        pass
    return False


def _normalize_frames(v) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = 73
    return max(1, min(1000, n))


def _normalize_seed(seed):
    if seed in (None, ""):
        return None
    try:
        return int(seed)
    except (TypeError, ValueError):
        return None


def submit_video_job(cfg: dict, tela_url: str, body: dict) -> tuple:
    """POST /api/v1/video-jobs → (http_status, payload)。同步完成校验与入队，不阻塞等 GPU。"""
    body = body if isinstance(body, dict) else {}
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return 400, {"ok": False, "error": "视频提示词为空", "code": "bad_request"}
    err = served_mode_error(cfg, tela_url, "video")
    if err:
        code = "runtime_not_ready" if "未就绪" in err else "model_mismatch"
        return (503 if code == "runtime_not_ready" else 409), {"ok": False, "error": err, "code": code}
    refs = []
    for x in (body.get("refs") or [])[:MAX_REFS]:
        if isinstance(x, dict) and isinstance(x.get("data"), str) and x["data"].startswith("data:image/"):
            refs.append({"data": x["data"], "size": str(x.get("size") or "match")})
    first_frame = ""
    ff = body.get("first_frame")
    if isinstance(ff, str) and ff.startswith("data:image/"):
        first_frame = ff
    frames = _normalize_frames(body.get("frames"))
    size = str(body.get("size") or "").strip()
    seed = _normalize_seed(body.get("seed"))
    model = str(body.get("model") or "").strip()
    options = [str(x) for x in (body.get("options") or []) if isinstance(x, str)][:16]
    owner = _clean_owner(body.get("owner"))
    # 中文源稿保留在项目/任务里；发给 Tela 的必须是英文发送稿
    project_ctx, tail_slot = _owner_project_context(owner)
    prompt_zh = prompt
    try:
        tr = translate_video_prompt(cfg, prompt_zh, has_first_frame=bool(first_frame),
                                    tail_slot=tail_slot, project=project_ctx)
        prompt = str(tr["prompt_en"])
    except TranslationError as exc:
        return 502, {"ok": False, "error": "英文翻译失败：%s" % exc, "code": "translation_failed"}
    except Exception as exc:  # noqa: BLE001
        return 502, {"ok": False, "error": "英文翻译失败：%s" % exc, "code": "translation_failed"}
    ref_key = "ref_" + os.urandom(8).hex()
    with VIDEO_TELA_LOCK:
        VIDEO_REFS[ref_key] = {"refs": refs, "first_frame": first_frame}
    payload = {
        "owner": owner,
        "prompt": prompt,
        "prompt_zh": prompt_zh,
        "translation": {"cached": tr.get("cached"), "translated": tr.get("translated"),
                        "mock": bool(tr.get("mock")), "tail_slot": tr.get("tail_slot")},
        "frames": frames,
        "size": size,
        "seed": seed,
        "model": model,
        "options": options,
        "preview": bool(body.get("preview", True)),
        "ref_count": len(refs),
        "has_first_frame": bool(first_frame),
        "ref_key": ref_key,
        "tela_url": str(tela_url or ""),
        "cfg": job_cfg_snapshot(cfg),
    }
    from ..runtime import workers as _runtime_workers
    _runtime_workers.ensure_registered()
    try:
        job = SCHEDULER.submit("video.generate", payload=payload, resource="gpu:tela:video", priority=10)
    except Exception as exc:
        with VIDEO_TELA_LOCK:
            VIDEO_REFS.pop(ref_key, None)
        return 503, {"ok": False, "error": "调度器不可用：%s" % exc, "code": "scheduler_unavailable"}
    return 200, {"ok": True, "job_id": job.get("id"), "job": video_job_public(job)}


def _fetch_preview_bytes(cfg: dict, tela_url: str, tela_id: str):
    """从 Tela 拉实时预览图字节，返回 (status, bytes, content_type)。"""
    parts = urlsplit(tela_url)
    conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", parts.port or 80, timeout=10)
    try:
        conn.request("GET", "/v1/videos/%s/preview" % tela_id, headers=upstream_headers(cfg))
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type") or "image/jpeg"
        return resp.status, raw, ctype
    finally:
        try:
            conn.close()
        except Exception:
            pass


def fetch_preview_for_job(cfg: dict, tela_url: str, jid: str):
    tela_id = tela_id_for_job(jid)
    if not tela_id:
        return None
    try:
        return _fetch_preview_bytes(cfg, tela_url, tela_id)
    except Exception:
        return None


def video_update_from_job(job: dict) -> dict:
    """调度任务 → ``video.updated`` SSE data（Tela 状态机形状 + 预览/归档信息）。"""
    job = job if isinstance(job, dict) else {}
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    jid = str(job.get("id") or "")
    st = _map_status(job.get("status"))
    progress = 100 if st == "completed" else int(job.get("progress") or 0)
    elapsed_s = result.get("elapsed")
    if elapsed_s in (None, ""):
        started = int(job.get("started_at") or 0)
        finished = int(job.get("finished_at") or 0)
        if st in ("completed", "failed") and started and finished:
            elapsed_s = round(max(0.0, float(finished - started)), 2)
    with VIDEO_TELA_LOCK:
        tela_id = VIDEO_TELA_IDS.get(jid) or str(result.get("tela_id") or "")
    data = {
        "id": jid,
        "status": st,
        "progress": progress,
        "frames": int(result.get("frames") or payload.get("frames") or 0) or None,
        "size": result.get("size") or payload.get("size") or None,
        "elapsed_s": elapsed_s,
        "elapsed": elapsed_s,
        "archived": bool(result.get("archived")),
        "bound": bool(result.get("bound")),
        "preview_available": bool(tela_id) and st == "in_progress",
    }
    if tela_id:
        data["tela"] = {"id": tela_id}
    if st in ("failed", "cancelled"):
        err = job.get("error")
        if st == "cancelled":
            data["error"] = {"message": "任务已取消"}
        elif isinstance(err, dict):
            data["error"] = {"message": str(err.get("message") or err.get("code") or "视频生成失败")}
        else:
            data["error"] = {"message": str(err or "视频生成失败")}
    else:
        data["error"] = None
    return data


def _publish_media_created(jid: str, owner: dict) -> None:
    try:
        HUB.publish("media.created", {"kind": "video", "id": jid,
                                     "project_id": str((owner or {}).get("project") or "")})
    except Exception:
        pass


def run_video_job(job: dict, ctx) -> dict:
    """video.generate 的 worker：持有 GPU 租约完成 Tela 提交 → 轮询 → 归档 → 自动回填。"""
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    cfg = payload.get("cfg") if isinstance(payload.get("cfg"), dict) else {}
    tela_url = str(payload.get("tela_url") or "")
    jid = str(job.get("id") or "")
    ref_key = str(payload.get("ref_key") or "")
    with VIDEO_TELA_LOCK:
        refs_bundle = VIDEO_REFS.pop(ref_key, None) or {"refs": [], "first_frame": ""}
    refs = refs_bundle.get("refs") or []
    first_frame = str(refs_bundle.get("first_frame") or "")
    owner = payload.get("owner") if isinstance(payload.get("owner"), dict) else {"type": "gen"}
    try:
        with GPU_ARBITER.lease("gpu:tela:video", holder=jid, cancel_event=ctx.cancel_event):
            ctx.check_cancelled()
            err = served_mode_error(cfg, tela_url, "video")
            if err:
                raise JobError(err, code="runtime_not_ready" if "未就绪" in err else "model_mismatch")
            body = {
                "prompt": str(payload.get("prompt") or ""),
                "refs": refs,
                "frames": int(payload.get("frames") or 73),
                "preview": bool(payload.get("preview", True)),
            }
            if payload.get("size"):
                body["size"] = payload["size"]
            if payload.get("seed") is not None:
                body["seed"] = payload["seed"]
            if payload.get("model"):
                body["model"] = payload["model"]
            if payload.get("options"):
                body["options"] = list(payload["options"])
            if first_frame:
                body["first_frame"] = first_frame
            ctx.update(progress=3, stage="提交 Tela")
            try:
                st, raw = tela_http_json(tela_url, "POST", "/v1/videos", body, upstream_headers(cfg), timeout=120)
            except Exception as exc:
                raise JobError("连不上 tela serve（%s）：%s" % (tela_url, exc), code="runtime_not_ready")
            try:
                d = json.loads(raw.decode("utf-8", "replace") or "{}")
            except ValueError:
                d = {}
            if not (200 <= int(st) < 300) or not d.get("id"):
                eo = d.get("error")
                if isinstance(eo, dict):
                    msg = str(eo.get("message") or eo)
                elif eo:
                    msg = str(eo)
                else:
                    msg = raw[:200].decode("utf-8", "replace")
                raise JobError("提交视频任务失败 HTTP %s：%s" % (st, msg), code="tela_rejected")
            tela_id = str(d["id"])
            with VIDEO_TELA_LOCK:
                VIDEO_TELA_IDS[jid] = tela_id
            t0 = time.time()
            ctx.update(progress=5, stage="视频生成中")
            cancel_sent = False
            last_prog = -1
            dj = d
            while True:
                cancel_now = ctx.cancel_event.is_set() or job.get("status") == "cancelled"
                if cancel_now and not cancel_sent:
                    cancel_sent = True
                    # 尽力请求 Tela 取消；上游不支持时继续等它自己终态（仍持租约，避免并发抢显存）
                    try:
                        tela_http_json(tela_url, "DELETE", "/v1/videos/" + tela_id, None,
                                        upstream_headers(cfg), timeout=10)
                    except Exception:
                        pass
                if time.time() - t0 > 7200:
                    raise JobError("等待视频生成超时（120 分钟）", code="timeout")
                try:
                    st2, raw2 = tela_http_json(tela_url, "GET", "/v1/videos/" + tela_id, None,
                                                upstream_headers(cfg), timeout=15)
                except Exception:
                    st2, raw2 = 0, b""
                if st2 == 404:
                    if cancel_sent:
                        raise JobCancelled("任务已取消")
                    raise JobError("Tela 已无此任务（服务重启或结果过期）", code="upstream_lost")
                if st2 != 200:
                    time.sleep(1.0)
                    continue
                try:
                    dj = json.loads(raw2.decode("utf-8", "replace") or "{}")
                except ValueError:
                    dj = {}
                status = str(dj.get("status") or "")
                if cancel_sent:
                    if status in ("completed", "failed", "cancelled"):
                        break
                    time.sleep(1.0)
                    continue
                if status in ("failed", "cancelled"):
                    eo = dj.get("error")
                    if isinstance(eo, dict):
                        emsg = str(eo.get("message") or json.dumps(eo, ensure_ascii=False))
                    else:
                        emsg = str(eo or ("任务已取消" if status == "cancelled" else "视频生成失败"))
                    raise JobError(emsg, code=status)
                if status == "completed":
                    break
                try:
                    prog = int(round(float(dj.get("progress")))) if dj.get("progress") is not None else 0
                except (TypeError, ValueError):
                    prog = 0
                prog = max(5, min(90, prog))
                if prog != last_prog:
                    last_prog = prog
                    ctx.update(progress=prog, stage="视频生成中")
                time.sleep(0.8)

            if str(dj.get("status") or "") != "completed":
                if cancel_sent:
                    raise JobCancelled("任务已取消")
                raise JobError("Tela 任务未完成：%s" % str(dj.get("status") or "unknown"), code="upstream_not_completed")

            ctx.update(progress=92, stage="归档成片")
            elapsed = None
            try:
                ev = float(dj.get("elapsed_s"))
                if ev > 0:
                    elapsed = round(ev, 3)
            except (TypeError, ValueError):
                pass
            if elapsed is None:
                elapsed = round(time.time() - t0, 2)
            meta = {
                "prompt": str(payload.get("prompt") or ""),
                "prompt_zh": str(payload.get("prompt_zh") or ""),
                "translation": payload.get("translation") or {},
                "frames": int(payload.get("frames") or 73),
                "model": dj.get("model") or payload.get("model") or "",
                "size": dj.get("size") or payload.get("size") or "",
                "requested_size": payload.get("size") or "",
                "seed": dj.get("seed", payload.get("seed")),
                "elapsed": elapsed,
                "owner": owner,
                "first_frame": bool(payload.get("has_first_frame")),
                "tela_id": tela_id,
                "upstream": {k: dj.get(k) for k in ("id", "status", "model", "size", "frames", "seed",
                                                    "created_at", "elapsed_s") if k in dj},
            }
            ar = archive_fetch(cfg, jid, tela_url, tela_id=tela_id)
            if not ar.get("ok"):
                raise JobError("成片已生成但归档失败：%s" % (ar.get("error") or "未知错误"),
                               code="archive_failed")
            try:
                archive_save_meta(cfg, jid, meta)
            except OSError:
                pass
            bound = False
            try:
                bound = bool(auto_bind_archived_shot(cfg, jid, owner=owner))
            except Exception:
                bound = False
            _publish_media_created(jid, owner)
            if cancel_sent:
                raise JobCancelled("任务已取消")
            ctx.update(progress=99, stage="已归档")
            return {
                "video_id": jid,
                "tela_id": tela_id,
                "archived": True,
                "bound": bound,
                "elapsed": elapsed,
                "size": dj.get("size") or payload.get("size") or "",
                "frames": dj.get("frames") or payload.get("frames") or 0,
                "model": dj.get("model") or payload.get("model") or "",
                "seed": dj.get("seed", payload.get("seed")),
            }
    finally:
        with VIDEO_TELA_LOCK:
            VIDEO_REFS.pop(ref_key, None)
            VIDEO_TELA_IDS.pop(jid, None)