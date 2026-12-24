# -*- coding: utf-8 -*-
"""批量任务：资产一键生图 / 分镜一键生视频（P5 自 legacy 迁出）。

服务端串行队列；状态存 SQLite kv key='batch'；由统一 JobScheduler 的 batch.* 父任务驱动，
通过 EventHub 发布 batch.updated，并在批内调用生图/视频/归档/回填服务。
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time

from ..adapters.repos import state_repo as _state_repo
from ..core.config import load_config
from ..core.runtime import RT, _upstream_headers, valid_job_id
from ..domain.media import project_video_size
from ..runtime.events import HUB as _EVENT_HUB
from ..runtime.scheduler import SCHEDULER as _SCHEDULER, JobCancelled as _JobCancelled
from .archive import (_archive_paths, archive_dir, archive_fetch, archive_poster_gen,
                      archive_poster_path, archive_save_meta, bind_shot_media)
from .image_gen import (GEN_JOBS_CACHE, GEN_JOBS_LOCK, _gen_job_public, _gen_jobs_load,
                        _tela_http_json, comfy_ping, gen_image_submit, gen_jobs_public)
from .image_store import image_paths
from .jobs_store import jobs_patch_locked, jobs_upsert
from .prefill import shot_prefill_payload
from .story import (active_project_id, _project_path, _valid_project_id, load_story_project,
                    normalize_story_project)
from .style import asset_aspect_info, asset_group_for_code, normalize_asset_prompt
from .tela_process import served_info, tela_health


# ============================================================
# 批量任务：资产一键生图 / 分镜一键生视频
# 服务端串行队列 + batch.json 持久化：GPU 一次只跑一个，刷新页面不中断，完成后自动回填
# ============================================================
# 批量任务状态（P2 起存 SQLite studio.db 的 kv 表 key='batch'，不再写 workspace/state/batch.json）
BATCH_LOCK = threading.RLock()
_BATCH_CACHE = {"loaded": False, "data": None}
_BATCH_CANCEL = threading.Event()
BATCH_KIND_LABEL = {"asset_image": "资产一键生图", "shot_video": "分镜一键生视频"}


_BATCH_EVENT_SIG = {"sig": None}


def _batch_write(data) -> None:
    # 写库的同时必须同步内存缓存：否则“首次读取时还没有记录 -> 缓存 None”，
    # 之后 batch_start 写库并立即 _batch_snapshot() 仍会拿到旧的 None，前端报 null.total，
    # worker 也拿不到 items，批量任务会永远停在 running。
    with BATCH_LOCK:
        try:
            _state_repo.doc_set("batch", data if isinstance(data, dict) else {})
        except Exception:
            pass
        _BATCH_CACHE["loaded"] = True
        _BATCH_CACHE["data"] = data
    if not isinstance(data, dict):
        return
    # P3：SSE batch.updated 事件（状态/计数/当前项/进度桶变化时才发，避免每个 tick 写事件表）；
    # 同时把进度同步给调度器里对应的批量父任务。
    try:
        items = [x for x in (data.get("items") or []) if isinstance(x, dict)]
        total = max(1, len(items))
        avg = int(round(sum(float(x.get("progress") or 0) for x in items) / total))
        sig = (data.get("status"), data.get("doneCount"), data.get("failedCount"), data.get("skippedCount"),
               data.get("current"), data.get("error"), len(items), avg // 5)
        if sig != _BATCH_EVENT_SIG["sig"]:
            _BATCH_EVENT_SIG["sig"] = sig
            _EVENT_HUB.publish("batch.updated", {"batch": json.loads(json.dumps(data))}, persist=True)
        jid = str(data.get("job_id") or "")
        if jid:
            _SCHEDULER.external_update(jid, progress=min(99, avg), stage=str(data.get("status") or ""))
    except Exception:
        pass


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
        raw = _state_repo.doc_get("batch")
        if isinstance(raw, dict):
            data = raw
    except Exception:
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
    """批量 worker 把视频任务写入服务端任务库（SQLite jobs 表，带 owner，供刷新恢复/自动回填）。"""
    jid = entry.get("id") if isinstance(entry, dict) else ""
    if not valid_job_id(str(jid or "")):
        return
    try:
        jobs_upsert(entry)
    except Exception:
        pass


def _studio_jobs_patch(jid: str, **patch) -> None:
    try:
        jobs_patch_locked(str(jid or ""), patch)
    except OSError:
        pass


# ---------- 镜头预填（studio/services/prefill.py） ----------
from .prefill import (_find_shot_in_project, _strip_first_frame_start_facing,
                      adapt_prompt_for_first_frame, shot_prefill_payload)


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


# ---------- 批量任务接入统一 JobScheduler（P3：batch.* 父任务；批内的资产图任务另走 image.generate） ----------
def _batch_cancel_hook(job: dict) -> None:
    # 调度器取消批量父任务时，联动旧的协作式取消事件，让批处理循环尽快退出
    _BATCH_CANCEL.set()


def _sched_batch_worker(kind: str):
    def _run(job, ctx):
        p = job.get("payload") or {}
        pid = str(p.get("project") or "")
        tela_url = str(p.get("tela_url") or "")
        if kind == "batch.asset_image":
            _batch_asset_worker(pid, tela_url)
        else:
            _batch_shot_worker(pid, tela_url)
        data = _batch_snapshot() or {}
        if ctx.cancel_event.is_set() or _BATCH_CANCEL.is_set() or data.get("status") == "cancelled":
            raise _JobCancelled("批量任务已取消")
        if data.get("status") == "failed":
            raise RuntimeError(str(data.get("error") or "批量任务失败"))
        return {
            "batch_status": data.get("status"), "kind": kind, "project": pid,
            "total": data.get("total") or 0, "done": data.get("doneCount") or 0,
            "failed": data.get("failedCount") or 0,
            "items": [{"key": it.get("key"), "status": it.get("status"), "vid": it.get("vid") or "",
                       "iid": it.get("iid") or "", "error": it.get("error") or ""}
                      for it in (data.get("items") or []) if isinstance(it, dict)],
        }
    return _run


def ensure_batch_workers() -> None:
    for kind in ("batch.asset_image", "batch.shot_video"):
        if not _SCHEDULER.has_worker(kind):
            _SCHEDULER.register(kind, _sched_batch_worker(kind), resource="cpu:batch",
                                priority=5, dedupe_same_kind=True, on_cancel=_batch_cancel_hook)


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
            job_id = ""
            try:
                ensure_batch_workers()
                sj = _SCHEDULER.submit(
                    "batch.asset_image",
                    payload={"project": pid, "tela_url": tela_url, "kind": kind,
                             "cfg": json.loads(json.dumps(cfg))},
                    resource="cpu:batch", priority=5, idempotency_key="batch:asset_image")
                job_id = str(sj.get("id") or "")
            except Exception:
                job_id = ""
            if job_id:
                data["job_id"] = job_id
                _batch_write(data)
            else:
                # 调度器不可用时退回旧后台线程，保证批量任务不丢
                threading.Thread(target=_batch_asset_worker, args=(pid, tela_url), daemon=True).start()
            return 200, {"ok": True, "batch": _batch_snapshot(), "job_id": job_id}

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
        job_id = ""
        try:
            ensure_batch_workers()
            sj = _SCHEDULER.submit(
                "batch.shot_video",
                payload={"project": pid, "tela_url": tela_url, "kind": kind,
                         "cfg": json.loads(json.dumps(cfg))},
                resource="cpu:batch", priority=5, idempotency_key="batch:shot_video")
            job_id = str(sj.get("id") or "")
        except Exception:
            job_id = ""
        if job_id:
            data["job_id"] = job_id
            _batch_write(data)
        else:
            threading.Thread(target=_batch_shot_worker, args=(pid, tela_url), daemon=True).start()
        return 200, {"ok": True, "batch": _batch_snapshot(), "job_id": job_id}


# ---------- P5 服务公开接口（路由层不再直接改内部状态） ----------
def batch_snapshot():
    return _batch_snapshot()


def batch_cancel():
    _BATCH_CANCEL.set()
    with BATCH_LOCK:
        d = _batch_read()
        if isinstance(d, dict) and d.get("status") == "running":
            d["cancelRequested"] = True
            _batch_write(d)
            jid = str(d.get("job_id") or "")
            if jid:
                try:
                    _SCHEDULER.cancel(jid)
                except Exception:
                    pass
    return _batch_snapshot()


def batch_cancel_by_id(bid: str):
    bid = str(bid or "").strip()
    cur = _batch_snapshot() or {}
    active = cur.get("status") == "running" and str(cur.get("job_id") or "") in (bid, "")
    if not active:
        return None
    if bid:
        try:
            _SCHEDULER.cancel(bid)
        except Exception:
            pass
    else:
        _BATCH_CANCEL.set()
    return _batch_snapshot()
