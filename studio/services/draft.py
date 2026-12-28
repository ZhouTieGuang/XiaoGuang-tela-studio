# -*- coding: utf-8 -*-
"""工作草稿（提示词 + 参考素材，重启服务/刷新页面后可继续；P5 自 legacy 迁出）。"""
from __future__ import annotations

import json
import os
import time

from ..core.runtime import RT, valid_job_id


def draft_ref_has_file(ref) -> bool:
    """草稿里的参考素材在磁盘上是否真的还有文件（元数据与文件可能不同步）。"""
    if not isinstance(ref, dict):
        return False
    jid = str(ref.get("id") or "")
    if not valid_job_id(jid):
        return False
    return os.path.isfile(os.path.join(RT.draft_files_dir, jid))


def _clean_refs(items) -> list:
    refs = []
    for r in (items if isinstance(items, list) else [])[:12]:
        if not isinstance(r, dict) or not valid_job_id(str(r.get("id", ""))):
            continue
        refs.append({
            "id": str(r["id"]),
            "kind": r.get("kind") if r.get("kind") in ("image", "video", "audio") else "image",
            "name": str(r.get("name") or "")[:200],
            "bytes": int(r.get("bytes") or 0),
            "w": int(r.get("w") or 0),
            "h": int(r.get("h") or 0),
            "role": str(r.get("role") or "")[:200],
            "sizeMode": str(r.get("sizeMode") or "match"),
            "sizeMp": float(r.get("sizeMp") or 0.92),
            "win": str(r.get("win") or "")[:64],
            "promptOnly": bool(r.get("promptOnly")),
            "autoDesc": str(r.get("autoDesc") or "")[:400],
            "asset": str(r.get("asset") or "").strip().upper()[:32],
            "iid": str(r.get("iid") or "").strip()[:80],
            "custom": bool(r.get("custom")),
        })
    return refs


def _clean_mode_patch(src: dict, base: dict | None = None) -> dict:
    out = dict(base) if isinstance(base, dict) else {}
    if isinstance(src.get("prompt"), str):
        out["prompt"] = src["prompt"]
    if isinstance(src.get("refs"), list):
        out["refs"] = _clean_refs(src["refs"])
    if "first_frame_iid" in src:
        ff = str(src.get("first_frame_iid") or "").strip()
        out["first_frame_iid"] = ff if (ff and valid_job_id(ff)) else ""
    if "tail_selected" in src:
        out["tail_selected"] = bool(src.get("tail_selected"))
    return out


def _mark_ref_files(refs) -> None:
    for r in refs or []:
        if isinstance(r, dict):
            r["hasFile"] = draft_ref_has_file(r)


def draft_load() -> dict:
    try:
        with open(RT.draft_json_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            data.setdefault("prompt", "")
            data.setdefault("refs", [])
            data.setdefault("first_frame_iid", "")
            data.setdefault("tail_selected", False)
            _mark_ref_files(data.get("refs"))
            modes = data.get("modes")
            if isinstance(modes, dict):
                for m in ("video", "image"):
                    block = modes.get(m)
                    if not isinstance(block, dict):
                        continue
                    block.setdefault("prompt", "")
                    block.setdefault("refs", [])
                    block.setdefault("first_frame_iid", "")
                    block.setdefault("tail_selected", False)
                    _mark_ref_files(block.get("refs"))
            return data
    except (OSError, ValueError):
        pass
    return {"prompt": "", "refs": [], "first_frame_iid": "", "tail_selected": False, "updated_at": None}


def draft_save(data: dict) -> dict:
    os.makedirs(RT.draft_dir, exist_ok=True)
    cur = draft_load()
    if isinstance(data.get("prompt"), str):
        incoming = data["prompt"]
        keep_old = False
        try:
            with open(RT.draft_prompt_guard_path, "r", encoding="utf-8") as fh:
                guard = json.load(fh)
            if (isinstance(guard, dict) and time.time() < float(guard.get("until") or 0)
                    and incoming == guard.get("old") and cur.get("prompt") == guard.get("prompt")):
                keep_old = True   # 旧页面关闭时的旧快照回写，忽略
            elif isinstance(guard, dict):
                try:
                    os.remove(RT.draft_prompt_guard_path)
                except OSError:
                    pass
        except (OSError, ValueError, TypeError):
            pass
        if not keep_old:
            cur["prompt"] = incoming
    if isinstance(data.get("refs"), list):
        cur["refs"] = _clean_refs(data["refs"])
    if "first_frame_iid" in data:
        ff = str(data.get("first_frame_iid") or "").strip()
        cur["first_frame_iid"] = ff if (ff and valid_job_id(ff)) else ""
    if "tail_selected" in data:
        cur["tail_selected"] = bool(data.get("tail_selected"))
    if isinstance(data.get("mode"), str) and data["mode"] in ("video", "image"):
        cur["mode"] = data["mode"]
    if isinstance(data.get("modes"), dict):
        modes = cur.get("modes") if isinstance(cur.get("modes"), dict) else {}
        for m in ("video", "image"):
            block = data["modes"].get(m)
            if isinstance(block, dict):
                modes[m] = _clean_mode_patch(block, modes.get(m))
        cur["modes"] = modes
    cur["updated_at"] = int(time.time())
    tmp = RT.draft_json_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cur, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, RT.draft_json_path)
    return cur


def draft_file_paths(jid: str):
    return (
        os.path.join(RT.draft_files_dir, jid),
        os.path.join(RT.draft_files_dir, jid + ".mime"),
        os.path.join(RT.draft_files_dir, jid + ".part"),
    )