# -*- coding: utf-8 -*-
"""运行态单文档（kv 表）与事件表（P3 SSE 复用）。

- kv：key → JSON 文档。当前用于 batch 状态（取代 workspace/state/batch.json）；
- events：append-only 事件流（job.updated / batch.updated / ...），P2 先建表提供读写，
  P3 EventHub/SSE 在此基础上做断线重放。
"""
from __future__ import annotations

import json
import time

from ...core import db


def doc_get(key: str):
    with db.connect() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", (str(key),)).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row["value"])
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def doc_set(key: str, data: dict) -> None:
    if not isinstance(data, dict):
        raise ValueError("kv document must be a dict")
    payload = json.dumps(data, ensure_ascii=False)
    now = int(time.time())
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO kv(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (str(key), payload, now),
        )


def doc_delete(key: str) -> None:
    with db.transaction() as conn:
        conn.execute("DELETE FROM kv WHERE key = ?", (str(key),))


def event_append(type_: str, payload: dict) -> int:
    """追加一条事件，返回自增 id。"""
    with db.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO events(at, type, payload) VALUES(?,?,?)",
            (time.time(), str(type_), json.dumps(payload or {}, ensure_ascii=False)),
        )
        return int(cur.lastrowid)


def events_after(after_id: int = 0, limit: int = 1000) -> list[dict]:
    """id > after_id 的事件，按 id 升序（SSE Last-Event-ID 断线重放用）。"""
    n = max(1, min(5000, int(limit or 1000)))
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, at, type, payload FROM events WHERE id > ? ORDER BY id ASC LIMIT ?",
            (int(after_id or 0), n),
        ).fetchall()
    out = []
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            payload = {}
        out.append({"id": int(row["id"]), "at": float(row["at"]), "type": row["type"], "payload": payload})
    return out


def events_tail(limit: int = 50) -> list[dict]:
    """最近 N 条事件，按 id 升序返回（最早在前）。"""
    n = max(1, min(1000, int(limit or 50)))
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, at, type, payload FROM events ORDER BY id DESC LIMIT ?", (n,)
        ).fetchall()
    out = []
    for row in reversed(rows):
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            payload = {}
        out.append({"id": int(row["id"]), "at": float(row["at"]), "type": row["type"], "payload": payload})
    return out


def event_prune(keep_last: int = 5000, max_age_days: float = 14.0) -> int:
    """事件保留策略：只保留最近 keep_last 条且不超过 max_age_days 的事件，返回删除条数。"""
    keep = max(100, int(keep_last or 5000))
    cutoff_at = time.time() - max(1.0, float(max_age_days or 14.0)) * 86400.0
    with db.transaction() as conn:
        row = conn.execute("SELECT MAX(id) AS mx FROM events").fetchone()
        mx = int(row["mx"] or 0) if row else 0
        min_keep_id = max(0, mx - keep)
        cur = conn.execute("DELETE FROM events WHERE id <= ? OR at < ?", (min_keep_id, cutoff_at))
        return int(cur.rowcount or 0)