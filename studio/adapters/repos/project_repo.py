# -*- coding: utf-8 -*-
"""项目仓储：workspace/projects/<pid>/project.json（可读 JSON + schema_version + revision CAS）。

- 读：旧文件没有 schema_version / revision 时按默认值（当前版本 / 0）在内存补齐，不改文件；
- 写：原子写 + revision 递增；带 base_revision 时必须与磁盘当前 revision 相等，否则抛
  RevisionConflict（legacy 路由捕获 RuntimeError → HTTP 409）；
- 备份：每日首次改写前把旧版本快照到 workspace/backups/<pid>/project-<YYYYMMDD>.json。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time

from ...core.runtime import RT, write_json_atomic
from ...domain import project as _p

PROJECT_LOCK = threading.RLock()
_SNAPSHOT_DAYS: set = set()


class RevisionConflict(RuntimeError):
    """写入携带的 base_revision 与磁盘当前 revision 不一致（并发写冲突）。"""

    def __init__(self, current_revision: int, message: str = ""):
        self.current_revision = int(current_revision or 0)
        super().__init__(message or ("项目已被其他操作修改（当前 revision=%d），请刷新后重试" % self.current_revision))


class ProjectNotFound(LookupError):
    pass


def valid_project_id(pid) -> bool:
    return bool(pid and re.match(_p.PROJECT_ID_RE, str(pid)))


def project_dir(pid: str) -> str:
    return os.path.join(RT.projects_dir, str(pid))


def project_path(pid: str) -> str:
    return os.path.join(project_dir(pid), "project.json")


def _read_file(pid: str):
    if not valid_project_id(pid):
        return None
    try:
        with open(project_path(pid), "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def _with_defaults(doc: dict) -> dict:
    if not isinstance(doc.get("revision"), int):
        try:
            doc["revision"] = int(doc.get("revision") or 0)
        except (TypeError, ValueError):
            doc["revision"] = 0
    if not isinstance(doc.get("schema_version"), int):
        try:
            doc["schema_version"] = int(doc.get("schema_version") or _p.PROJECT_SCHEMA_VERSION)
        except (TypeError, ValueError):
            doc["schema_version"] = _p.PROJECT_SCHEMA_VERSION
    return doc


def load(pid: str):
    """读取项目原始文档（含 schema_version/revision 默认值）；不存在或损坏返回 None。"""
    doc = _read_file(pid)
    return _with_defaults(doc) if doc is not None else None


def exists(pid: str) -> bool:
    return valid_project_id(pid) and os.path.isfile(project_path(pid))


def list_ids() -> list[str]:
    try:
        names = os.listdir(RT.projects_dir)
    except OSError:
        return []
    return [pid for pid in names if valid_project_id(pid) and os.path.isfile(project_path(pid))]


def current_revision(pid: str) -> int:
    doc = load(pid)
    return int(doc.get("revision") or 0) if doc else 0


def _maybe_daily_snapshot(pid: str, old_doc: dict) -> None:
    """每日首次改写前留一份旧版本快照（workspace/backups/<pid>/project-<YYYYMMDD>.json）。"""
    backups = RT.layout.get("backups") if isinstance(RT.layout, dict) else None
    if not backups or not isinstance(old_doc, dict):
        return
    day = time.strftime("%Y%m%d")
    key = (str(backups), str(pid), day)
    if key in _SNAPSHOT_DAYS:
        return
    try:
        bdir = os.path.join(str(backups), str(pid))
        os.makedirs(bdir, exist_ok=True)
        target = os.path.join(bdir, "project-%s.json" % day)
        if not os.path.isfile(target):
            write_json_atomic(target, old_doc, indent=1)
        _SNAPSHOT_DAYS.add(key)
    except Exception:
        pass


def save(pid: str, doc: dict, *, base_revision=None, now=None, snapshot: bool = True) -> dict:
    """整份保存（revision CAS + 递增）。返回落盘后的文档（含新 revision / updated_at）。"""
    if not valid_project_id(pid):
        raise ValueError("invalid project id")
    if not isinstance(doc, dict):
        raise ValueError("project doc must be a dict")
    with PROJECT_LOCK:
        old = _read_file(pid)
        cur_rev = int((old or {}).get("revision") or 0)
        if base_revision is not None and int(base_revision) != cur_rev:
            raise RevisionConflict(cur_rev)
        out = copy.deepcopy(doc)
        out["id"] = str(pid)
        out["schema_version"] = _p.PROJECT_SCHEMA_VERSION
        out["revision"] = cur_rev + 1
        out["updated_at"] = int(now if now is not None else time.time())
        if snapshot and old:
            _maybe_daily_snapshot(pid, old)
        os.makedirs(project_dir(pid), exist_ok=True)
        write_json_atomic(project_path(pid), out, indent=1)
        return out


def save_patch(pid: str, patch: dict, *, base_revision=None, now=None, empty_guard=None,
               keep_client_scene_validation: bool = False) -> dict:
    """按保存语义合并 patch 后保存：键存在即采用、缺省继承旧值、PRODUCT_FIELDS 只认旧值。"""
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dict")
    with PROJECT_LOCK:
        old = load(pid)
        if old is None:
            raise ProjectNotFound(pid)
        cur_rev = int(old.get("revision") or 0)
        if base_revision is not None and int(base_revision) != cur_rev:
            raise RevisionConflict(cur_rev)
        merged = _p.merge_project_patch(old, patch,
                                        keep_client_scene_validation=keep_client_scene_validation)
        if empty_guard is not None and not empty_guard(merged):
            raise RuntimeError("拒绝用空项目覆盖已有项目（可能是项目读取异常，请刷新页面后重试）")
        return save(pid, merged, base_revision=cur_rev, now=now, snapshot=True)


def delete_dir(pid: str) -> None:
    """删除项目目录（引用检查 / 活动项目切换由服务层处理）。"""
    import shutil

    shutil.rmtree(project_dir(pid), ignore_errors=True)