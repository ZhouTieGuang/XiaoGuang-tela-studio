# -*- coding: utf-8 -*-
"""视频任务记录存储（SQLite workspace/studio.db 的 jobs 表 kind='video'）。

P2 起不再读写 workspace/state/jobs.json：读取、清洗、合并、按 id 局部修改都经
``adapters.repos.job_repo.JobRepo``。对外函数名与返回结构保持旧版兼容。
"""
from __future__ import annotations

import threading
import time

from ..adapters.repos.job_repo import VIDEO_JOBS
from ..core.runtime import valid_job_id

JOB_FIELDS = (
    "id", "createdAt", "prompt", "model", "size", "frames", "seed", "status",
    "progress", "error", "archived", "missing", "poster", "elapsed", "first_frame",
    # owner: 这条视频任务属于哪个镜头（{type:'shot', shot:'SH01'}）；bound: 是否已回填/已由用户处理，不再自动回填
    "owner", "bound",
)

JOBS_IO_LOCK = threading.RLock()


def jobs_load() -> dict:
    with JOBS_IO_LOCK:
        return {"jobs": VIDEO_JOBS.list(), "updated_at": VIDEO_JOBS.updated_at()}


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
        # 已归档的封面在服务端 jpg 里；dataURL 只保留给尚未归档的旧任务，控制体积
        if not isinstance(poster, str) or item.get("archived") or len(poster) > 200000:
            item.pop("poster", None)
        jobs.append(item)
    return jobs


def jobs_save(data) -> dict:
    with JOBS_IO_LOCK:
        jobs = _jobs_clean(data)
        VIDEO_JOBS.replace_all(jobs)
        return {"jobs": jobs, "updated_at": VIDEO_JOBS.updated_at() or int(time.time())}


def jobs_upsert(entry: dict) -> None:
    """单条写入：已存在则合并更新（保留原位置），不存在则插到最前。"""
    cleaned = _jobs_clean([entry]) if isinstance(entry, dict) else []
    if not cleaned:
        return
    item = cleaned[0]
    jid = item["id"]
    with JOBS_IO_LOCK:
        cur = VIDEO_JOBS.get(jid)
        if cur is not None:
            cur.update(item)
            VIDEO_JOBS.upsert(cur)
        else:
            VIDEO_JOBS.upsert(item, front=True)


def jobs_merge_client(data) -> dict:
    """浏览器只登记服务端还没有的任务；已有任务绝不整条覆盖（保留服务端 owner/bound/progress 等）。
    不删除服务端记录，返回完整保存结果。"""
    incoming = _jobs_clean(data)
    with JOBS_IO_LOCK:
        cur = VIDEO_JOBS.list()
        have = {str(j.get("id")) for j in cur if isinstance(j, dict)}
        added = 0
        for item in incoming:
            jid = str(item.get("id"))
            if jid in have:
                continue
            VIDEO_JOBS.upsert(item, front=False)
            cur.append(item)
            have.add(jid)
            added += 1
        out = {"jobs": cur, "updated_at": VIDEO_JOBS.updated_at() or int(time.time())}
        out["_added"] = added
        return out


def jobs_mark_shot_handled(pid: str, shot: str) -> int:
    """用户手动修改/解绑某镜成片后，把该镜已有历史任务标记为已处理，避免刷新或重启后自动回填。"""
    target_shot = str(shot or "").strip().upper()
    target_pid = str(pid or "").strip()
    if not target_shot:
        return 0
    changed = 0
    with JOBS_IO_LOCK:
        for j in VIDEO_JOBS.list():
            if not isinstance(j, dict) or j.get("bound"):
                continue
            owner = j.get("owner") if isinstance(j.get("owner"), dict) else {}
            if str(owner.get("type") or "") != "shot":
                continue
            if str(owner.get("shot") or "").strip().upper() != target_shot:
                continue
            owner_pid = str(owner.get("project") or "").strip()
            if owner_pid and target_pid and owner_pid != target_pid:
                continue
            j["bound"] = True
            VIDEO_JOBS.upsert(j)
            changed += 1
    return changed


def jobs_patch_locked(jid: str, patch: dict) -> bool:
    """在 JOBS_IO_LOCK 内按 id 局部修改任务；进度做单调钳制（完成才允许 100）。"""
    with JOBS_IO_LOCK:
        target = VIDEO_JOBS.get(jid)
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
        VIDEO_JOBS.upsert(target)
        return True