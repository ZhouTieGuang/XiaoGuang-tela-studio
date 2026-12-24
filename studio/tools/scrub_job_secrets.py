# -*- coding: utf-8 -*-
"""清理 studio.db 历史任务/事件里残留的配置密钥。

背景：P5 迁移后的一段时间内，调度器任务 payload 存的是整份 cfg 快照（含
``llm.api_key`` / ``lan_token``），并随 ``job.updated`` 事件写进了 events 表。
修复后新任务只带白名单配置快照（``core.config.job_cfg_snapshot``），本工具清存量。

用法：
    python -m studio.tools.scrub_job_secrets --dry-run   # 只统计，不改库
    python -m studio.tools.scrub_job_secrets --apply     # 先备份 studio.db 再清理
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time

from ..core.config import JOB_CFG_KEYS
from ..core.db import db_path, ensure_db

#: 事件/任务 payload 中出现即视为密钥的字段
_SECRET_KEYS = ("api_key", "lan_token")


def clean_cfg(cfg):
    """只保留 JOB_CFG_KEYS 白名单键（历史 cfg 里的 llm / api_key / lan_token 被剔除）。"""
    if not isinstance(cfg, dict):
        return cfg
    return {k: cfg[k] for k in JOB_CFG_KEYS if k in cfg}


def clean_job(job):
    """清理单个任务对象；返回 (job, changed)。"""
    if not isinstance(job, dict):
        return job, False
    payload = job.get("payload")
    if isinstance(payload, dict) and "cfg" in payload:
        new_cfg = clean_cfg(payload.get("cfg"))
        if new_cfg != payload.get("cfg"):
            job = dict(job)
            new_payload = dict(payload)
            new_payload["cfg"] = new_cfg
            job["payload"] = new_payload
            return job, True
    return job, False


def scrub_obj(obj):
    """递归剥离事件 data 里的密钥与 job.payload；返回 (obj, changed)。"""
    if isinstance(obj, dict):
        changed = False
        out = {}
        for k, v in obj.items():
            if k in _SECRET_KEYS:
                changed = True
                continue
            if k == "llm" and isinstance(v, dict) and ("api_key" in v or "base_url" in v):
                changed = True
                continue
            if k == "cfg" and isinstance(v, dict):
                nv = clean_cfg(v)
                if nv != v:
                    changed = True
                out[k] = nv
                continue
            if k == "job" and isinstance(v, dict):
                nj, ch = clean_job(v)
                if ch:
                    changed = True
                if "payload" in nj:
                    nj = {kk: vv for kk, vv in nj.items() if kk != "payload"}
                    changed = True
                out[k] = nj
                continue
            nv, ch = scrub_obj(v)
            if ch:
                changed = True
            out[k] = nv
        return out, changed
    if isinstance(obj, list):
        changed = False
        out = []
        for it in obj:
            ni, ch = scrub_obj(it)
            if ch:
                changed = True
            out.append(ni)
        return out, changed
    return obj, False


def _backup_db(db_file: str) -> str:
    backups = os.path.join(os.path.dirname(db_file), "backups")
    os.makedirs(backups, exist_ok=True)
    dest = os.path.join(backups, "studio.db.before-scrub-%s.bak" % time.strftime("%Y%m%d-%H%M%S"))
    src = sqlite3.connect(db_file)
    dst = sqlite3.connect(dest)
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def scrub_database(db_file: str, apply: bool = False) -> dict:
    """扫描并清理 jobs / events 表；apply=False 时只统计不写库。"""
    ensure_db(db_file)
    stats = {"jobs_scanned": 0, "jobs_changed": 0, "events_scanned": 0, "events_changed": 0}
    conn = sqlite3.connect(db_file, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        job_updates = []
        for row in conn.execute("SELECT kind, id, data FROM jobs"):
            stats["jobs_scanned"] += 1
            try:
                job = json.loads(row["data"])
            except (TypeError, ValueError):
                continue
            nj, changed = clean_job(job)
            if changed:
                stats["jobs_changed"] += 1
                job_updates.append((json.dumps(nj, ensure_ascii=False), row["kind"], row["id"]))
        ev_updates = []
        for row in conn.execute("SELECT id, payload FROM events"):
            stats["events_scanned"] += 1
            try:
                data = json.loads(row["payload"])
            except (TypeError, ValueError):
                continue
            nd, changed = scrub_obj(data)
            if changed:
                stats["events_changed"] += 1
                ev_updates.append((json.dumps(nd, ensure_ascii=False), row["id"]))
        stats["backup"] = ""
        if apply and (job_updates or ev_updates):
            stats["backup"] = _backup_db(db_file)
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany("UPDATE jobs SET data = ? WHERE kind = ? AND id = ?", job_updates)
                conn.executemany("UPDATE events SET payload = ? WHERE id = ?", ev_updates)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        elif apply:
            stats["backup"] = _backup_db(db_file)
    finally:
        conn.close()
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="清理 studio.db 历史任务/事件中的配置密钥")
    ap.add_argument("--db", default="", help="studio.db 路径（默认当前布局 workspace/studio.db）")
    ap.add_argument("--apply", action="store_true", help="写库（默认 dry-run，只统计）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写库（默认行为）")
    args = ap.parse_args(argv)
    target = args.db or db_path()
    apply = bool(args.apply and not args.dry_run)
    if not os.path.isfile(target):
        print("studio.db not found: %s" % target)
        return 1
    stats = scrub_database(target, apply=apply)
    mode = "APPLIED" if apply else "DRY-RUN"
    print("[%s] %s" % (mode, target))
    print("  jobs:   scanned=%(jobs_scanned)d changed=%(jobs_changed)d" % stats)
    print("  events: scanned=%(events_scanned)d changed=%(events_changed)d" % stats)
    if stats.get("backup"):
        print("  backup: %s" % stats["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())