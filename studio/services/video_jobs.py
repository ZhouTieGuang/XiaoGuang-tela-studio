# -*- coding: utf-8 -*-
"""视频任务对账（P5 自 legacy 迁出）：把任务库中残留的 queued/in_progress 与 Tela 实际状态对齐。"""
from __future__ import annotations

import json
import os
import threading
import time

from ..core.runtime import valid_job_id
from .archive import _archive_paths, archive_dir, archive_start
from .image_gen import _tela_http_json
from .jobs_store import JOBS_IO_LOCK, jobs_load, jobs_save
from .tela_process import tela_health

JOBS_RECONCILE_LOCK = threading.Lock()
JOBS_RECONCILE_STATE = {"at": 0.0, "repaired": False}


def _archive_elapsed(arch_dir: str, jid: str):
    """从归档 sidecar 读取真实生成耗时（秒）；无归档/无有效值返回 None。"""
    mp4, jp, _part = _archive_paths(arch_dir, jid)
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        return None
    meta = {}
    if os.path.isfile(jp):
        try:
            with open(jp, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, ValueError):
            meta = {}
    val = meta.get("elapsed")
    if val is None and isinstance(meta.get("upstream"), dict):
        val = meta["upstream"].get("elapsed_s")
    try:
        n = round(float(val), 3)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _repair_archived_jobs(arch_dir: str, jobs: list) -> int:
    """一次性修复历史任务：补 archived/bound，异常 0s 耗时按归档元数据补正。"""
    changed = 0
    for j in jobs or []:
        if not isinstance(j, dict) or j.get("status") != "completed":
            continue
        jid = str(j.get("id") or "")
        if not valid_job_id(jid):
            continue
        mp4, _jp, _part = _archive_paths(arch_dir, jid)
        if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
            continue
        dirty = False
        if not j.get("archived"):
            j["archived"] = True
            dirty = True
        try:
            bad_elapsed = j.get("elapsed") is None or float(j.get("elapsed")) < 1.0
        except (TypeError, ValueError):
            bad_elapsed = True
        if bad_elapsed:
            real = _archive_elapsed(arch_dir, jid)
            if real is not None:
                j["elapsed"] = real
                dirty = True
        owner = j.get("owner") if isinstance(j.get("owner"), dict) else {}
        if owner.get("type") == "shot" and not j.get("bound"):
            j["bound"] = True
            dirty = True
        if dirty:
            changed += 1
    return changed


def reconcile_video_jobs(cfg: dict, tela_url: str, force: bool = False) -> int:
    """把任务库里残留的 queued/in_progress 与 Tela 实际状态对账。

    Tela 已 404 的任务（服务重启/过期）不再让前端永久转圈：
    - 已归档 -> 标记 completed + archived（并从归档元数据补真实耗时）
    - 未归档 -> 标记 failed 并写明原因
    """
    now = time.time()
    with JOBS_RECONCILE_LOCK:
        if not force and now - float(JOBS_RECONCILE_STATE.get("at") or 0) < 5.0:
            return 0
        with JOBS_IO_LOCK:
            data = jobs_load()
            jobs = data.get("jobs") or []
            arch_dir = archive_dir(cfg)
            changed = 0
            if not JOBS_RECONCILE_STATE.get("repaired"):
                changed += _repair_archived_jobs(arch_dir, jobs)
                JOBS_RECONCILE_STATE["repaired"] = True
            active = [j for j in jobs if isinstance(j, dict) and j.get("status") in ("queued", "in_progress")]
            if not active:
                if changed:
                    jobs_save({"jobs": jobs})
                JOBS_RECONCILE_STATE["at"] = now
                return changed
            h = tela_health(tela_url, 1.5)
            if h is None:
                # Tela 还没起来/暂时连不上：不要误杀任务，下次再对账
                if changed:
                    jobs_save({"jobs": jobs})
                JOBS_RECONCILE_STATE["at"] = 0.0
                return changed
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
                        real = _archive_elapsed(arch_dir, jid)
                        if real is not None:
                            j["elapsed"] = real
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
                try:
                    ev = float(d.get("elapsed_s"))
                    if ev > 0:
                        j["elapsed"] = round(ev, 3)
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
                        real = _archive_elapsed(arch_dir, jid)
                        try:
                            bad_elapsed = j.get("elapsed") is None or float(j.get("elapsed")) < 1.0
                        except (TypeError, ValueError):
                            bad_elapsed = True
                        if real is not None and bad_elapsed:
                            j["elapsed"] = real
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
                jobs_save({"jobs": jobs})
            return changed