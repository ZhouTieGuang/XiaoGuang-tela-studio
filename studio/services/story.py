# -*- coding: utf-8 -*-
"""多项目故事项目 IO：workspace/projects/<id>/project.json 的读取、保存、资产绑图。

P2 起落盘统一走 ``studio.adapters.repos.project_repo``（revision CAS + schema_version），
保存语义由 ``studio.domain.project.merge_project_patch`` 定义（键存在即采用、缺省继承、
产物字段不可覆盖）。对外函数名与返回结构保持旧版兼容。
"""
from __future__ import annotations

import json
import os
import re as _re
import time

from ..adapters.repos import project_repo
from ..core.runtime import RT
from ..runtime.events import HUB as _EVENT_HUB
from ..domain.media import (DEFAULT_PROJECT_ASPECT, PROJECT_ASPECT_INFO,
                            normalize_project_aspect, project_aspect_info)
from ..domain.project import PROJECT_ID_RE, PROJECT_SCHEMA_VERSION
from ..domain.schemas import clean_project_patch
from .image_store import images_list
from .style import (default_style_id, style_card, resolve_project_style,
                    normalize_asset_prompt, sensitive_asset_proxy_kind)

_UNSET = object()


def _empty_story_project(pid="", name=""):
    now = int(time.time())
    return {"id": pid, "name": name or "未命名项目", "theme": "", "outline": "", "title": "",
            "style": default_style_id(), "aspect": DEFAULT_PROJECT_ASPECT,
            "scenes": [], "speakers": [], "assets": {}, "shot_media": {},
            "schema_version": PROJECT_SCHEMA_VERSION, "revision": 0,
            "created_at": now, "updated_at": 0}


def valid_project_id(pid):
    return bool(pid and _re.match(PROJECT_ID_RE, str(pid)))


def project_dir(pid):
    return project_repo.project_dir(pid)


def project_path(pid):
    return project_repo.project_path(pid)


def read_project_raw(pid):
    """读取项目落盘原文（含 revision/schema_version）；不存在/损坏返回 None。"""
    return project_repo.load(pid)


def project_summary(pid, raw=None):
    d = raw if isinstance(raw, dict) else (read_project_raw(pid) or {})
    scenes = d.get("scenes") if isinstance(d.get("scenes"), list) else []
    shots = 0
    for sc in scenes:
        if isinstance(sc, dict) and isinstance(sc.get("shots"), list):
            shots += len(sc["shots"])
    assets = d.get("assets") if isinstance(d.get("assets"), dict) else {}
    n_assets = 0
    for g in ("characters", "props", "scenes"):
        if isinstance(assets.get(g), list):
            n_assets += len(assets[g])
    name = (str(d.get("name") or "").strip() or str(d.get("title") or "").strip()
            or str(d.get("theme") or "").strip()[:24] or "未命名项目")
    st = resolve_project_style(d)
    asp = project_aspect_info(d)
    return {"id": pid, "name": name, "title": str(d.get("title") or ""),
            "theme": str(d.get("theme") or ""), "scenes": len(scenes), "shots": shots,
            "assets": n_assets, "style": st["id"], "style_label": st["label"],
            "aspect": asp["aspect"], "aspect_label": asp["label"],
            "created_at": d.get("created_at") or 0,
            "updated_at": d.get("updated_at") or 0,
            "revision": int(d.get("revision") or 0)}


def list_projects():
    items = [project_summary(pid) for pid in project_repo.list_ids()]
    items.sort(key=lambda x: (x.get("updated_at") or 0, x.get("created_at") or 0), reverse=True)
    return items


def _read_active_project_id():
    try:
        with open(RT.projects_active_path, "r", encoding="utf-8") as f:
            return str((json.load(f) or {}).get("id") or "")
    except (OSError, ValueError, AttributeError, TypeError):
        return ""


def write_active_project(pid):
    try:
        os.makedirs(RT.projects_dir, exist_ok=True)
        tmp = RT.projects_active_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"id": pid}, f)
        os.replace(tmp, RT.projects_active_path)
    except OSError:
        pass


def create_project(name="", theme="", style="", aspect=""):
    os.makedirs(RT.projects_dir, exist_ok=True)
    pid = "p%d_%s" % (int(time.time()), os.urandom(2).hex())
    proj = _empty_story_project(pid, (name or "").strip()[:60] or "未命名项目")
    proj["theme"] = str(theme or "")
    sid = str(style or "").strip()
    proj["style"] = sid if style_card(sid) else default_style_id()
    proj["aspect"] = normalize_project_aspect(aspect)
    proj["created_at"] = int(time.time())
    return project_repo.save(pid, proj, base_revision=0, now=int(time.time()))


def active_project_id():
    """当前活动项目 id；没有就用已有项目或新建默认项目。"""
    os.makedirs(RT.projects_dir, exist_ok=True)
    pid = _read_active_project_id()
    if valid_project_id(pid) and project_repo.exists(pid):
        return pid
    items = list_projects()
    if items:
        write_active_project(items[0]["id"])
        return items[0]["id"]
    proj = create_project("未命名项目")
    write_active_project(proj["id"])
    return proj["id"]


def set_active_project(pid):
    pid = str(pid or "").strip()
    if not valid_project_id(pid) or not project_repo.exists(pid):
        return False
    write_active_project(pid)
    return True


def rename_project(pid, name):
    for _ in range(4):
        raw = read_project_raw(pid)
        if raw is None:
            return None
        new_name = str(name or "").strip()[:60] or str(raw.get("title") or "").strip() or "未命名项目"
        raw["name"] = new_name
        try:
            saved = project_repo.save(pid, raw, base_revision=int(raw.get("revision") or 0))
            return project_summary(pid, saved)
        except project_repo.RevisionConflict:
            time.sleep(0.05)
    return project_summary(pid)


def delete_project(pid):
    pid = str(pid or "").strip()
    if not valid_project_id(pid) or not os.path.isdir(project_dir(pid)):
        return False, "项目不存在"
    was_active = _read_active_project_id() == pid
    project_repo.delete_dir(pid)
    if was_active:
        items = list_projects()
        if items:
            write_active_project(items[0]["id"])
        else:
            proj = create_project("未命名项目")
            write_active_project(proj["id"])
    return True, ""


def load_story_project(pid=None) -> dict:
    pid = pid or active_project_id()
    d = read_project_raw(pid)
    if isinstance(d, dict):
        scenes = d.get("scenes") if isinstance(d.get("scenes"), list) else []
        sid = str(d.get("style") or "").strip()
        return {
            "id": pid,
            "name": str(d.get("name") or d.get("title") or ""),
            "theme": str(d.get("theme") or ""),
            "outline": str(d.get("outline") or ""),
            "title": str(d.get("title") or ""),
            "style": sid if style_card(sid) else default_style_id(),
            "aspect": normalize_project_aspect(d.get("aspect")),
            "scenes": scenes if all(isinstance(s, dict) for s in scenes) else [],
            "speakers": d.get("speakers") if isinstance(d.get("speakers"), list) else [],
            "assets": d.get("assets") if isinstance(d.get("assets"), dict) else {},
            "shot_media": d.get("shot_media") if isinstance(d.get("shot_media"), dict) else {},
            "schema_version": int(d.get("schema_version") or PROJECT_SCHEMA_VERSION),
            "revision": int(d.get("revision") or 0),
            "created_at": d.get("created_at") or 0,
            "updated_at": d.get("updated_at") or 0,
        }
    return {"id": pid, "name": "", "theme": "", "outline": "", "title": "",
            "style": default_style_id(), "aspect": DEFAULT_PROJECT_ASPECT,
            "scenes": [], "speakers": [], "assets": {}, "shot_media": {},
            "schema_version": PROJECT_SCHEMA_VERSION, "revision": 0,
            "created_at": 0, "updated_at": 0}


def _default_asset(a):
    """资产条目补齐字段（绑图信息等）。"""
    if not isinstance(a, dict):
        return a
    out = dict(a)
    out.setdefault("images", [])
    out.setdefault("picked", "")
    if not isinstance(out["images"], list):
        out["images"] = []
    return out


def normalize_story_project(proj: dict) -> dict:
    if isinstance(proj, dict):
        proj["aspect"] = normalize_project_aspect(proj.get("aspect"))
    assets = proj.get("assets")
    if isinstance(assets, dict):
        for g in ("characters", "props", "scenes"):
            if isinstance(assets.get(g), list):
                arr = []
                for a in assets[g]:
                    out = _default_asset(a)
                    if isinstance(out, dict) and not str(out.get("image_prompt") or "").strip():
                        nm = str(out.get("name") or "")
                        if sensitive_asset_proxy_kind(nm):
                            out["image_prompt"] = normalize_asset_prompt(
                                "", g, proj=proj, code=str(out.get("code") or ""), name=nm)[:2000]
                    arr.append(out)
                assets[g] = arr
    return proj


def _story_has_content(p) -> bool:
    if not isinstance(p, dict):
        return False
    scenes = p.get("scenes")
    if isinstance(scenes, list) and len(scenes) > 0:
        return True
    a = p.get("assets")
    if isinstance(a, dict) and any(isinstance(a.get(g), list) and len(a.get(g)) > 0
                                   for g in ("characters", "props", "scenes")):
        return True
    if isinstance(p.get("speakers"), list) and len(p["speakers"]) > 0:
        return True
    if str(p.get("outline") or "").strip() or str(p.get("theme") or "").strip():
        return True
    return False


def save_story_project(proj: dict, pid=None, allow_empty: bool = False, base_revision=_UNSET) -> dict:
    """整份保存项目（服务端内部写用，如流式生成、绑图、重命名）。

    - base_revision 未指定时用 ``proj['revision']``（从磁盘读出来的版本）；冲突抛 RevisionConflict
      （RuntimeError 子类，legacy 路由统一转 409）；
    - 空项目覆盖已有完整项目的保护保留；
    - 返回落盘后的文档，并同步更新传入的 proj（含新 revision / updated_at）。
    """
    pid = pid or active_project_id()
    # 数据保护：读取异常时 load_story_project 会退回空项目；禁止用这种空项目覆盖已有的完整项目
    if not allow_empty and not _story_has_content(proj):
        old = project_repo.load(pid)
        if old is not None and _story_has_content(old):
            raise RuntimeError("拒绝用空项目覆盖已有项目（可能是项目读取异常，请刷新页面后重试）")
    if base_revision is _UNSET:
        rev = proj.get("revision") if isinstance(proj, dict) else None
        base_revision = rev if isinstance(rev, int) else None
    saved = project_repo.save(pid, proj, base_revision=base_revision, now=int(time.time()))
    if isinstance(proj, dict):
        proj.clear()
        proj.update(saved)
    try:
        _EVENT_HUB.publish("project.updated", {"project_id": pid, "revision": saved.get("revision"),
                                               "updated_at": saved.get("updated_at")}, persist=True)
    except Exception:
        pass
    return saved


def save_project_patch(pid=None, patch: dict = None, base_revision=None) -> dict:
    """客户端 PUT/PATCH 保存入口：Pydantic 结构校验 + 保存语义合并 + revision CAS。

    - patch 里出现某键 = 明确意图（空串清空）；没出现继承旧值；
    - 产物字段（PROJECT_FIELDS.product + scenes[].validation）只认旧值；
    - base_revision=None 时用刚读到的当前 revision 做 CAS（读-改-写之间被并发修改也会 409）。
    """
    pid = pid or active_project_id()
    cur = project_repo.load(pid)
    if cur is None:
        raise project_repo.ProjectNotFound(pid)
    raw = dict(patch) if isinstance(patch, dict) else {}
    raw.pop("base_revision", None)
    keep_client_scene_validation = bool(raw.pop("keep_client_scene_validation", False))
    cleaned = clean_project_patch(raw)  # 结构不合法抛 SchemaError(ValueError)
    clean = {}
    for key, value in cleaned.items():
        if key in ("theme", "outline") and isinstance(value, str):
            clean[key] = value
        elif key == "title" and isinstance(value, str):
            clean[key] = value[:80]
        elif key == "name" and isinstance(value, str):
            if value.strip():  # 空名称忽略（沿用旧行为，不允许把项目名清空）
                clean[key] = value.strip()[:60]
        elif key == "style" and isinstance(value, str) and style_card(value.strip()):
            clean[key] = value.strip()
        elif key == "aspect" and isinstance(value, str) and value.strip() in PROJECT_ASPECT_INFO:
            clean[key] = value.strip()
        elif key == "scenes" and isinstance(value, list):
            clean["scenes"] = value
        elif key == "speakers" and isinstance(value, list):
            clean["speakers"] = value
        elif key == "assets" and isinstance(value, dict):
            clean["assets"] = value
        elif key == "shot_media" and isinstance(value, dict):
            clean["shot_media"] = value
    old_has = _story_has_content(cur)

    def _guard(merged):
        return (not old_has) or _story_has_content(merged)

    base = int(base_revision) if base_revision is not None else int(cur.get("revision") or 0)
    saved = project_repo.save_patch(pid, clean, base_revision=base, now=int(time.time()),
                                    empty_guard=_guard,
                                    keep_client_scene_validation=keep_client_scene_validation)
    try:
        _EVENT_HUB.publish("project.updated", {"project_id": pid, "revision": saved.get("revision"),
                                               "updated_at": saved.get("updated_at")}, persist=True)
    except Exception:
        pass
    return saved


def mutate_project(pid, fn, retries: int = 4):
    """读-改-写项目：fn(proj) 原地修改并返回结果；revision 冲突时重读重试。

    返回 (fn 的返回值, 落盘后的项目文档)。用于绑图 / 绑成片这类后台并发写。
    """
    pid = pid or active_project_id()
    last = None
    for attempt in range(max(1, int(retries))):
        proj = load_story_project(pid)
        res = fn(proj)
        try:
            saved = save_story_project(proj, pid, base_revision=int(proj.get("revision") or 0))
            return res, saved
        except project_repo.RevisionConflict as exc:
            last = exc
            time.sleep(0.05 * (attempt + 1))
    raise last if last is not None else RuntimeError("项目保存冲突")


def find_asset_in(assets, code):
    code = str(code or "").strip().upper()
    if not isinstance(assets, dict):
        return None
    for g in ("characters", "props", "scenes"):
        for a in (assets.get(g) if isinstance(assets.get(g), list) else []):
            if isinstance(a, dict) and str(a.get("code") or "").upper() == code:
                return a
    return None


def bind_asset_image(cfg: dict, code: str, iid: str, make_picked: bool = True, pid=None):
    """把图片库里的一张图绑到资产（可设为主参考图），need_image 自动改为 existing。"""
    if not any(x.get("id") == iid for x in images_list(cfg)):
        return False, {"ok": False, "code": "image_not_found", "error": "生成记录里没有这张图：%s" % iid}
    target_pid = pid or active_project_id()

    def _apply(proj):
        asset = find_asset_in(proj.get("assets") or {}, code)
        if asset is None:
            raise LookupError("资产 %s 不存在" % code)
        status_changed = False
        imgs = asset.setdefault("images", [])
        if not isinstance(imgs, list):
            imgs = []
            asset["images"] = imgs
        if iid not in imgs:
            imgs.append(iid)
        if not asset.get("picked") or make_picked:
            asset["picked"] = iid
        if asset.get("status") == "need_image":
            asset["status"] = "existing"
            status_changed = True
        return asset, status_changed, proj.get("id") or target_pid

    try:
        (asset, status_changed, real_pid), _saved = mutate_project(target_pid, _apply)
    except LookupError as exc:
        return False, {"ok": False, "code": "asset_not_found", "error": str(exc)}
    except RuntimeError as exc:
        # mutate_project 重试耗尽（revision 并发冲突）
        return False, {"ok": False, "code": "save_conflict", "error": str(exc)}
    return True, {"ok": True, "asset": asset, "status_changed": status_changed, "project": real_pid}