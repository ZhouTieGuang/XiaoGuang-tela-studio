# -*- coding: utf-8 -*-
"""媒体索引仓储（SQLite studio.db 的 media 表）。

媒体文件本身仍在 workspace 文件系统（workspace/media/images、workspace/media/videos），
这里只登记索引：id → 路径 / sha256 / 尺寸 / 来源（origin）/ 删除时间。
文件只增不改：新产物新 id；删除媒体前先查项目引用（referencing_projects）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time

from ...core import db
from ...core.runtime import RT
from ...domain.schemas import validate_media_record


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _row(row) -> dict:
    out = dict(row)
    try:
        out["origin"] = json.loads(out.get("origin") or "{}")
    except (TypeError, ValueError):
        out["origin"] = {}
    return out


def upsert(record: dict) -> dict:
    rec = validate_media_record(record)
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO media(id, kind, project_id, path, sha256, width, height, duration_s,
                                 poster_path, origin, created_at, deleted_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 kind = excluded.kind,
                 project_id = COALESCE(excluded.project_id, media.project_id),
                 path = excluded.path,
                 sha256 = excluded.sha256,
                 width = excluded.width,
                 height = excluded.height,
                 duration_s = excluded.duration_s,
                 poster_path = excluded.poster_path,
                 origin = excluded.origin,
                 created_at = excluded.created_at""",
            (
                rec["id"], rec["kind"], rec.get("project_id"), rec["path"], rec.get("sha256") or "",
                int(rec.get("width") or 0), int(rec.get("height") or 0), float(rec.get("duration_s") or 0),
                rec.get("poster_path") or "", json.dumps(rec.get("origin") or {}, ensure_ascii=False),
                int(rec.get("created_at") or int(time.time())), rec.get("deleted_at"),
            ),
        )
    return rec


def upsert_image(meta: dict, path: str, sha256: str) -> dict:
    """把 image_store.image_save 写下的图片登记进索引。"""
    provider = str(meta.get("provider") or ("tela" if meta.get("model") else "") or "")
    rec = {
        "id": str(meta.get("id") or ""),
        "kind": "image",
        "project_id": None,
        "path": str(path),
        "sha256": str(sha256 or ""),
        "width": int(meta.get("w") or 0),
        "height": int(meta.get("h") or 0),
        "duration_s": 0,
        "poster_path": "",
        "origin": {
            "job_id": str(meta.get("job_id") or ""),
            "provider": provider,
            "model": str(meta.get("model") or ""),
            "prompt_text": str(meta.get("prompt") or ""),
            "seed": meta.get("seed"),
            "params": {k: meta.get(k) for k in ("size", "steps", "sampler", "cfg", "shift", "refsCount")
                       if meta.get(k) not in (None, "")},
            "refs": [],
            "elapsed": meta.get("elapsed"),
        },
        "created_at": int(meta.get("createdAt") or time.time()),
    }
    return upsert(rec)


def upsert_video(meta: dict, jid: str, mp4_path: str, poster_path: str = "", sha256: str = "") -> dict:
    """把归档成片登记进索引（sidecar meta 可后到，重复调用会更新 origin）。"""
    meta = meta if isinstance(meta, dict) else {}
    owner = meta.get("owner") if isinstance(meta.get("owner"), dict) else {}
    if not sha256:
        old = get(jid)
        if old and old.get("path") == str(mp4_path) and old.get("sha256"):
            sha256 = old["sha256"]
        else:
            sha256 = sha256_file(mp4_path)
    rec = {
        "id": str(jid),
        "kind": "video",
        "project_id": str(owner.get("project") or "") or None,
        "path": str(mp4_path),
        "sha256": str(sha256 or ""),
        "width": 0,
        "height": 0,
        "duration_s": float(meta.get("duration_s") or 0),
        "poster_path": str(poster_path or ""),
        "origin": {
            "job_id": str(jid),
            "provider": "tela",
            "model": str(meta.get("model") or ""),
            "prompt_text": str(meta.get("prompt") or ""),
            "seed": meta.get("seed"),
            "params": {k: meta.get(k) for k in ("frames", "size", "requested_size", "first_frame")
                       if meta.get(k) not in (None, "")},
            "refs": [],
            "elapsed": meta.get("elapsed"),
        },
        "created_at": int(meta.get("archived_at") or time.time()),
    }
    return upsert(rec)


def get(media_id: str):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM media WHERE id = ?", (str(media_id),)).fetchone()
    return _row(row) if row else None


def list_media(kind: str = "", project_id: str = "", include_deleted: bool = False) -> list[dict]:
    sql = "SELECT * FROM media WHERE 1=1"
    args: list = []
    if kind:
        sql += " AND kind = ?"
        args.append(str(kind))
    if project_id:
        sql += " AND project_id = ?"
        args.append(str(project_id))
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    sql += " ORDER BY created_at DESC"
    with db.connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_row(r) for r in rows]


def mark_deleted(media_id: str, when: int | None = None) -> bool:
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE media SET deleted_at = ? WHERE id = ?",
            (int(when if when is not None else time.time()), str(media_id)),
        )
        return cur.rowcount > 0


def project_references_media(doc: dict, media_id: str) -> bool:
    """项目文档是否引用了某媒体 id（资产 images/picked、镜头成片 videos/picked）。"""
    mid = str(media_id or "")
    if not mid or not isinstance(doc, dict):
        return False
    assets = doc.get("assets")
    if isinstance(assets, dict):
        for g in ("characters", "props", "scenes"):
            for a in assets.get(g) or []:
                if not isinstance(a, dict):
                    continue
                if str(a.get("picked") or "") == mid:
                    return True
                imgs = a.get("images")
                if isinstance(imgs, list) and mid in [str(x) for x in imgs]:
                    return True
    sm = doc.get("shot_media")
    if isinstance(sm, dict):
        for item in sm.values():
            if not isinstance(item, dict):
                continue
            if str(item.get("picked") or "") == mid:
                return True
            vids = item.get("videos")
            if isinstance(vids, list) and mid in [str(x) for x in vids]:
                return True
    scenes = doc.get("scenes")
    if isinstance(scenes, list):
        for sc in scenes:
            if not isinstance(sc, dict):
                continue
            for shot in sc.get("shots") or []:
                if not isinstance(shot, dict):
                    continue
                for ref in shot.get("refs") or []:
                    if isinstance(ref, dict) and str(ref.get("iid") or "") == mid:
                        return True
    return False


def referencing_projects(media_id: str) -> list[str]:
    """扫描 workspace/projects/*/project.json，返回仍引用该媒体的项目 id 列表。"""
    mid = str(media_id or "")
    if not mid:
        return []
    out = []
    try:
        names = os.listdir(RT.projects_dir)
    except OSError:
        return out
    for pid in names:
        path = os.path.join(RT.projects_dir, pid, "project.json")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and project_references_media(doc, mid):
            out.append(pid)
    return sorted(out)