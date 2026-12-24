# -*- coding: utf-8 -*-
"""SQLite 运行态存储（workspace/studio.db）：连接、PRAGMA、事务与 schema 迁移。

架构文档 §5.3 / ADR-003 / ADR-008：
- ``journal_mode=PERSIST``（不用 WAL：同机实测 WAL 的 -shm 回收窗口会被误判只读导致任务卡死）；
- ``busy_timeout=5000``；stdlib ``sqlite3``，无 ORM；
- ``PRAGMA user_version`` 管 schema 版本（当前 v1）；
- 表：jobs（视频/生图任务统一索引）、events（事件，P3 SSE 复用）、media（媒体索引）、
  kv（运行态单文档，例如 batch 状态）。

路径随 ``RT.layout["workspace"]`` 走（测试/多实例用 STUDIO_ROOT 或临时布局隔离）。
"""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .runtime import RT

SCHEMA_VERSION = 1
DB_FILENAME = "studio.db"
BUSY_TIMEOUT_MS = 5000

_WRITE_LOCK = threading.RLock()
_READY: set[str] = set()

_DDL = (
    """CREATE TABLE IF NOT EXISTS jobs (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        position INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (kind, id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_jobs_kind_pos ON jobs(kind, position)",
    """CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at REAL NOT NULL,
        type TEXT NOT NULL,
        payload TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS media (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        project_id TEXT,
        path TEXT NOT NULL,
        sha256 TEXT NOT NULL DEFAULT '',
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        duration_s REAL NOT NULL DEFAULT 0,
        poster_path TEXT NOT NULL DEFAULT '',
        origin TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL,
        deleted_at INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_media_kind ON media(kind)",
    "CREATE INDEX IF NOT EXISTS idx_media_project ON media(project_id)",
    """CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )""",
)


def db_path() -> str:
    """当前布局下 studio.db 的绝对路径（workspace/studio.db）。"""
    layout = RT.layout or {}
    ws = layout.get("workspace")
    if ws:
        return str(Path(ws) / DB_FILENAME)
    return str(Path(RT.root) / "workspace" / DB_FILENAME)


def _connect(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # isolation_level=None：手工 BEGIN/COMMIT，避免隐式事务和 BEGIN IMMEDIATE 打架
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
    conn.execute("PRAGMA journal_mode = PERSIST")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def ensure_db(path: str | None = None) -> str:
    """确保数据库文件、表和 user_version 就绪（幂等，进程内缓存已初始化的路径）。"""
    p = path or db_path()
    if p in _READY and os.path.isfile(p):
        return p
    with _WRITE_LOCK:
        if p in _READY and os.path.isfile(p):
            return p
        conn = _connect(p)
        try:
            ver = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            if ver < SCHEMA_VERSION:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in _DDL:
                        conn.execute(stmt)
                    conn.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
        finally:
            conn.close()
        _READY.add(p)
    return p


@contextmanager
def connect(path: str | None = None):
    """只读/无事务连接：yield sqlite3.Connection，用完即关。"""
    p = ensure_db(path)
    conn = _connect(p)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(path: str | None = None):
    """写事务：进程内写锁 + BEGIN IMMEDIATE，异常回滚。"""
    p = ensure_db(path)
    with _WRITE_LOCK:
        conn = _connect(p)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()


def reset_cache() -> None:
    """测试用：清掉“已初始化路径”缓存（例如临时删库后重建）。"""
    with _WRITE_LOCK:
        _READY.clear()