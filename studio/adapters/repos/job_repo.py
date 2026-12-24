# -*- coding: utf-8 -*-
"""任务仓储（SQLite studio.db 的 jobs 表）。

视频任务（kind='video'）与生图任务（kind='image'）共用一张表：
``position`` 维护对外列表顺序（越小越靠前），``data`` 存完整任务 JSON，
``status`` 只是冗余列便于查询（P3 调度器用）。写入统一经本仓储，不再读写
workspace/state/jobs.json、gen_jobs.json。
"""
from __future__ import annotations

import json
import time

from ...core import db
from ...domain.schemas import validate_job_record


class JobRepo:
    def __init__(self, kind: str):
        self.kind = str(kind or "")

    # ---------- 读 ----------
    def list(self) -> list[dict]:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT data FROM jobs WHERE kind = ? ORDER BY position ASC, rowid ASC",
                (self.kind,),
            ).fetchall()
        out = []
        for row in rows:
            try:
                item = json.loads(row["data"])
            except (TypeError, ValueError):
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    def get(self, jid: str):
        with db.connect() as conn:
            row = conn.execute(
                "SELECT data FROM jobs WHERE kind = ? AND id = ?", (self.kind, str(jid))
            ).fetchone()
        if not row:
            return None
        try:
            item = json.loads(row["data"])
        except (TypeError, ValueError):
            return None
        return item if isinstance(item, dict) else None

    def count(self) -> int:
        with db.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM jobs WHERE kind = ?", (self.kind,)).fetchone()
        return int(row["n"] or 0)

    def updated_at(self):
        """该 kind 所有任务中最新的写入时间；没有任务返回 None。"""
        with db.connect() as conn:
            row = conn.execute("SELECT MAX(updated_at) AS u FROM jobs WHERE kind = ?", (self.kind,)).fetchone()
        return int(row["u"]) if row and row["u"] is not None else None

    # ---------- 写 ----------
    def upsert(self, item: dict, front: bool = False) -> dict:
        """单条写入：已存在则更新 data/status（位置不变）；新任务 front=True 插到最前，否则追加到末尾。"""
        validate_job_record(item)
        jid = str(item.get("id") or "")
        if not jid:
            raise ValueError("job id required")
        data = json.dumps(item, ensure_ascii=False)
        now = int(time.time())
        status = str(item.get("status") or "")
        with db.transaction() as conn:
            row = conn.execute(
                "SELECT position FROM jobs WHERE kind = ? AND id = ?", (self.kind, jid)
            ).fetchone()
            if row is not None:
                conn.execute(
                    "UPDATE jobs SET status = ?, data = ?, updated_at = ? WHERE kind = ? AND id = ?",
                    (status, data, now, self.kind, jid),
                )
            else:
                if front:
                    mn = conn.execute(
                        "SELECT MIN(position) AS p FROM jobs WHERE kind = ?", (self.kind,)
                    ).fetchone()["p"]
                    pos = (int(mn) - 1) if mn is not None else 0
                else:
                    mx = conn.execute(
                        "SELECT MAX(position) AS p FROM jobs WHERE kind = ?", (self.kind,)
                    ).fetchone()["p"]
                    pos = (int(mx) + 1) if mx is not None else 0
                conn.execute(
                    "INSERT INTO jobs(kind, id, position, status, data, updated_at) VALUES(?,?,?,?,?,?)",
                    (self.kind, jid, pos, status, data, now),
                )
        return item

    def replace_all(self, items: list) -> None:
        """整册替换（列表顺序即 position）：用于批量保存 / 截断到上限。"""
        rows = []
        seen = set()
        for item in items or []:
            if not isinstance(item, dict):
                continue
            validate_job_record(item)
            jid = str(item.get("id") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            rows.append((self.kind, jid, len(rows), str(item.get("status") or ""),
                         json.dumps(item, ensure_ascii=False), int(time.time())))
        with db.transaction() as conn:
            conn.execute("DELETE FROM jobs WHERE kind = ?", (self.kind,))
            if rows:
                conn.executemany(
                    "INSERT INTO jobs(kind, id, position, status, data, updated_at) VALUES(?,?,?,?,?,?)",
                    rows,
                )

    def patch(self, jid: str, patch: dict):
        """按 id 局部更新（位置不变）；任务不存在返回 None。"""
        patch = dict(patch or {})
        now = int(time.time())
        with db.transaction() as conn:
            row = conn.execute(
                "SELECT data FROM jobs WHERE kind = ? AND id = ?", (self.kind, str(jid))
            ).fetchone()
            if row is None:
                return None
            try:
                item = json.loads(row["data"])
            except (TypeError, ValueError):
                return None
            if not isinstance(item, dict):
                return None
            item.update(patch)
            conn.execute(
                "UPDATE jobs SET status = ?, data = ?, updated_at = ? WHERE kind = ? AND id = ?",
                (str(item.get("status") or ""), json.dumps(item, ensure_ascii=False), now,
                 self.kind, str(jid)),
            )
            return item

    def delete(self, jid: str) -> bool:
        with db.transaction() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE kind = ? AND id = ?", (self.kind, str(jid)))
            return cur.rowcount > 0


#: 常用单例
VIDEO_JOBS = JobRepo("video")
IMAGE_JOBS = JobRepo("image")