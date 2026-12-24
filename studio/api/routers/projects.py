# -*- coding: utf-8 -*-
"""项目、故事流（含流式 LLM）、资产/分镜绑定与预填。"""
from __future__ import annotations

import json
import time
from urllib.parse import quote

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .. import context
from ..errors import ApiError
from ..deps import (read_json_object as _read_json_object, require_project as _require_project,
                    sse_events_response as _sse_events_response)
from ..schemas import ValidationEnvelope

router = APIRouter(tags=["projects"])


@router.get("/projects")
def list_projects():
    from ...services.story import active_project_id, list_projects as _list
    return {"active": active_project_id(), "projects": _list()}


@router.post("/projects", status_code=201)
def create_project(body: dict | None = Body(default=None)):
    from ...services.story import (_project_summary, _write_active_project, active_project_id,
                                  create_project as _create, list_projects as _list,
                                  load_story_project, normalize_story_project)
    data = body if isinstance(body, dict) else {}
    proj = _create(data.get("name") or "", data.get("theme") or "", data.get("style") or "",
                   data.get("aspect") or "")
    _write_active_project(proj["id"])
    return {
        "active": proj["id"],
        "summary": _project_summary(proj["id"], proj),
        "project": normalize_story_project(load_story_project(proj["id"])),
        "projects": _list(),
    }


@router.get("/projects/{pid}")
def get_project(pid: str):
    from ...services.story import _project_summary, load_story_project, normalize_story_project
    _require_project(pid)
    return {"project": normalize_story_project(load_story_project(pid)), "summary": _project_summary(pid)}


@router.patch("/projects/{pid}")
def patch_project(pid: str, body: dict = Body(...)):
    from ...services.story import list_projects as _list, rename_project
    _require_project(pid)
    data = body if isinstance(body, dict) else {}
    if "name" in data:
        item = rename_project(pid, data.get("name"))
        if item is None:
            raise ApiError(404, "project_not_found", "项目不存在：%s" % pid)
        return {"summary": item, "projects": _list()}
    raise ApiError(400, "bad_request", "目前只支持修改 name（项目内容请用 PATCH /projects/{pid}/story）")


@router.post("/projects/{pid}/activate")
def activate_project(pid: str):
    from ...services.story import (active_project_id, list_projects as _list, load_story_project,
                                  normalize_story_project, set_active_project)
    _require_project(pid)
    if not set_active_project(pid):
        raise ApiError(404, "project_not_found", "项目不存在：%s" % pid)
    return {"active": pid, "project": normalize_story_project(load_story_project(pid)), "projects": _list()}


@router.delete("/projects/{pid}")
def remove_project(pid: str):
    from ...services.story import active_project_id, delete_project, list_projects as _list
    _require_project(pid)
    ok, err = delete_project(pid)
    if not ok:
        raise ApiError(404, "project_not_found", err or "项目不存在")
    return {"active": active_project_id(), "projects": _list()}


@router.get("/projects/{pid}/story")
def get_story(pid: str):
    from ...services.story import load_story_project, normalize_story_project
    _require_project(pid)
    proj = normalize_story_project(load_story_project(pid))
    return {"revision": proj.get("revision"), "updated_at": proj.get("updated_at"), "project": proj}


@router.get("/projects/{pid}/validate", response_model=ValidationEnvelope)
def validate_project_api(pid: str):
    """项目 JSON 结构校验（只做结构 + 引用存在性，不限制 LLM 内容写法）。"""
    from ...domain.project_validate import validate_project
    from ...services.archive import archive_list
    from ...services.story import load_story_project, normalize_story_project
    _require_project(pid)
    proj = normalize_story_project(load_story_project(pid))
    media_ids = None
    try:
        media_ids = [str(x.get("id")) for x in archive_list(context.cfg()) if isinstance(x, dict) and x.get("id")]
    except Exception:
        media_ids = None
    return {"revision": proj.get("revision"), "validation": validate_project(proj, media_ids=media_ids)}


@router.patch("/projects/{pid}/story")
@router.put("/projects/{pid}/story")
def patch_story(pid: str, request: Request, body: dict = Body(...)):
    from ...services.story import load_story_project, save_project_patch
    _require_project(pid)
    data = dict(body) if isinstance(body, dict) else {}
    old_media = None
    if "shot_media" in data:
        old_media = (load_story_project(pid).get("shot_media") or {})
    base = data.pop("base_revision", None)
    if base in (None, ""):
        q = request.query_params.get("base_revision")
        if q not in (None, ""):
            base = q
    if base in (None, ""):
        im = (request.headers.get("if-match") or "").strip().strip('"')
        if im.isdigit():
            base = int(im)
    if base not in (None, ""):
        try:
            base = int(base)
        except (TypeError, ValueError):
            raise ApiError(400, "bad_base_revision", "base_revision 必须是整数")
    else:
        base = None
    try:
        proj = save_project_patch(pid, data, base_revision=base)
    except ValueError as exc:
        raise ApiError(400, "invalid_patch", str(exc))
    except RuntimeError as exc:
        raise ApiError(409, "revision_conflict", str(exc))
    except LookupError:
        raise ApiError(404, "project_not_found", "项目不存在")
    if isinstance(old_media, dict):
        from ...services.jobs_store import jobs_mark_shot_handled
        new_media = proj.get("shot_media") if isinstance(proj.get("shot_media"), dict) else {}
        for sid in set(old_media) | set(new_media):
            if old_media.get(sid) != new_media.get(sid):
                try:
                    jobs_mark_shot_handled(pid, sid)
                except Exception:
                    pass
    return {"revision": proj.get("revision"), "updated_at": proj.get("updated_at"), "project": proj}


@router.get("/projects/{pid}/story/export")
def export_story(pid: str, type: str = Query("storyboard"), scene: str = Query("")):
    from ...domain.storyboard import render as sb_render
    from ...services.story import load_story_project, normalize_story_project
    from ...services.style import resolve_project_style
    _require_project(pid)
    typ = (type or "storyboard").strip().lower()
    scene_filter = (scene or "").strip().upper()
    proj = normalize_story_project(load_story_project(pid))
    has_shots = bool(proj.get("scenes")) and any(
        isinstance(sc, dict) and sc.get("shots") for sc in proj["scenes"])
    if typ == "assets":
        md = sb_render.render_assets_md(proj, resolve_project_style(proj))
        fname = "%s_资产库_V3.md" % (proj.get("title") or "未命名")
    else:
        if not has_shots:
            raise ApiError(404, "no_storyboard", "还没有分镜，先在分镜页生成")
        md = sb_render.render_storyboard_md(proj, only_scene=scene_filter or None)
        fname = "%s_%s分镜提示词_V3.md" % (proj.get("title") or "未命名",
                                         (scene_filter + "_") if scene_filter else "")
    headers = {"Content-Disposition": "attachment; filename*=UTF-8''%s" % quote(fname),
               "Cache-Control": "no-store"}
    return Response(content=md.encode("utf-8"), media_type="text/markdown; charset=utf-8", headers=headers)


@router.post("/projects/{pid}/outline:stream")
async def stream_outline(pid: str, request: Request):
    from ...services import generation
    _require_project(pid)
    payload = await _read_json_object(request)
    theme = str(payload.get("theme") or "").strip()
    if not theme:
        raise ApiError(400, "bad_request", "先输入主题或原著要求")
    return _sse_events_response(generation.outline_stream_events(context.cfg(), pid, theme, payload))


@router.post("/projects/{pid}/scenes/{sid}/script:stream")
async def stream_scene_script(pid: str, sid: str, request: Request):
    from ...services import generation
    from ...services.story import load_story_project
    _require_project(pid)
    payload = await _read_json_object(request)
    proj = load_story_project(pid)
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    if "index" in payload:
        try:
            idx = int(payload.get("index"))
        except (TypeError, ValueError):
            idx = -1
    else:
        idx = None
        for i, sc in enumerate(scenes):
            if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == str(sid).strip().upper():
                idx = i
                break
        if idx is None:
            raise ApiError(404, "scene_not_found", "场次不存在：%s" % sid)
    if idx is None or idx < 0 or idx >= len(scenes):
        raise ApiError(400, "bad_request", "场次序号无效（先在项目页生成大纲）")
    payload["index"] = idx
    return _sse_events_response(generation.scene_script_stream_events(context.cfg(), pid, idx, payload))


@router.post("/projects/{pid}/scenes/{sid}/storyboard:stream")
async def stream_scene_storyboard(pid: str, sid: str, request: Request):
    from ...services import generation
    from ...services.story import load_story_project
    _require_project(pid)
    payload = await _read_json_object(request)
    scene_id = str(sid).strip().upper()
    payload["scene_id"] = scene_id
    proj = load_story_project(pid)
    scene = None
    for sc in proj.get("scenes") or []:
        if isinstance(sc, dict) and str(sc.get("id") or "").upper() == scene_id:
            scene = sc
            break
    if scene is None:
        raise ApiError(400, "bad_request", "找不到场次 %s" % scene_id)
    if not str(scene.get("script") or "").strip():
        raise ApiError(400, "bad_request", "本场还没有剧本，先在「剧本」页生成剧本")
    return _sse_events_response(generation.storyboard_stream_events(context.cfg(), pid, scene_id, payload))


# ---------- 资产 / 镜头：预填、绑定、生成 ----------
@router.get("/projects/{pid}/assets/{code}/prefill")
def prefill_asset(pid: str, code: str):
    from ...services.story import find_asset_in, load_story_project, normalize_story_project
    from ...services.style import (asset_aspect_info, asset_group_for_code, compose_asset_prompt,
                                  normalize_asset_prompt, resolve_project_style)
    _require_project(pid)
    proj = normalize_story_project(load_story_project(pid))
    code = str(code or "").strip().upper()
    asset = find_asset_in(proj.get("assets") or {}, code)
    if asset is None:
        raise ApiError(404, "asset_not_found", "资产 %s 不存在" % code)
    group = asset_group_for_code(code)
    info = asset_aspect_info(proj, group)
    aspect, size = info["aspect"], info["size"]
    raw_stored = asset.get("image_prompt") or ""
    raw_prompt = normalize_asset_prompt(raw_stored, group, proj=proj, code=code, name=asset.get("name") or "")
    styled = compose_asset_prompt(raw_prompt, proj, code)
    st = resolve_project_style(proj, group)
    return {"type": "asset", "code": code, "name": asset.get("name") or "",
            "prompt": raw_prompt, "styled_prompt": styled,
            "negative": asset.get("negative") or "",
            "style": st["id"], "style_label": st["label"], "style_anchor": st["anchor"],
            "aspect": aspect, "size": size, "picked": asset.get("picked") or "",
            "images": asset.get("images") or []}


@router.get("/projects/{pid}/shots/{sid}/prefill")
def prefill_shot(pid: str, sid: str):
    from ...services.prefill import shot_prefill_payload
    from ...services.story import load_story_project, normalize_story_project
    _require_project(pid)
    proj = normalize_story_project(load_story_project(pid))
    ok, payload = shot_prefill_payload(context.cfg(), proj, str(sid).strip().upper())
    if not ok:
        raise ApiError(404, "shot_not_found", str(payload))
    return payload


@router.post("/projects/{pid}/assets/{code}/bind")
def bind_asset(pid: str, code: str, body: dict = Body(...)):
    from ...services.story import bind_asset_image
    _require_project(pid)
    data = body if isinstance(body, dict) else {}
    code = str(code or data.get("code") or "").strip().upper()
    iid = str(data.get("iid") or "").strip()
    if not code or not iid:
        raise ApiError(400, "bad_request", "code 和 iid 必填")
    ok, payload = bind_asset_image(context.cfg(), code, iid, bool(data.get("make_picked")), pid=pid)
    if not ok:
        code_ = str((payload or {}).get("code") or "asset_bind_failed")
        status = 409 if code_ == "save_conflict" else (400 if code_ == "bad_request" else 404)
        raise ApiError(status, code_, str(payload.get("error") or "绑定失败"), payload)
    payload.pop("ok", None)
    return payload


@router.post("/projects/{pid}/shots/{sid}/bind")
def bind_shot(pid: str, sid: str, body: dict = Body(...)):
    from ...services.archive import bind_shot_media
    _require_project(pid)
    data = body if isinstance(body, dict) else {}
    shot = str(sid or data.get("shot") or "").strip().upper()
    vid = str(data.get("vid") or "").strip()
    if not shot or not vid:
        raise ApiError(400, "bad_request", "shot 和 vid 必填")
    ok, payload = bind_shot_media(context.cfg(), shot, vid, bool(data.get("make_picked")), pid=pid,
                                  manual=bool(data.get("manual")))
    if not ok:
        code_ = str((payload or {}).get("code") or "shot_bind_failed")
        status = 409 if code_ == "save_conflict" else (400 if code_ == "bad_request" else 404)
        raise ApiError(status, code_, str(payload.get("error") or "绑定失败"), payload)
    payload.pop("ok", None)
    return payload


@router.post("/projects/{pid}/assets/{code}/generate", status_code=202)
def generate_asset_image(pid: str, code: str, body: dict | None = Body(default=None)):
    from ...services.image_gen import gen_image_submit
    from ...services.story import find_asset_in, load_story_project, normalize_story_project
    from ...services.style import asset_group_for_code, compose_asset_prompt, normalize_asset_prompt
    _require_project(pid)
    cfg = context.cfg()
    url = context.tela_url()
    code = str(code or "").strip().upper()
    data = dict(body) if isinstance(body, dict) else {}
    proj = normalize_story_project(load_story_project(pid))
    asset = find_asset_in(proj.get("assets") or {}, code)
    if asset is None:
        raise ApiError(404, "asset_not_found", "资产 %s 不存在" % code)
    prompt = str(data.get("prompt") or "").strip()
    if not prompt:
        group = asset_group_for_code(code)
        raw = normalize_asset_prompt(asset.get("image_prompt") or "", group, proj=proj, code=code,
                                     name=asset.get("name") or "")
        prompt = compose_asset_prompt(raw, proj, code)
    data["prompt"] = prompt
    data["owner"] = {"type": "asset", "code": code, "project": pid}
    if not data.get("size"):
        from ...services.style import asset_aspect_info
        data["size"] = asset_aspect_info(proj, asset_group_for_code(code))["size"]
    status, payload = gen_image_submit(cfg, url, data)
    if status != 200 or not payload.get("ok"):
        raise ApiError(status if status >= 400 else 409, "image_job_rejected",
                       str(payload.get("error") or "无法提交生图任务"), payload)
    job = payload.get("job") or {}
    return {"job_id": job.get("id"), "job": job, "provider": payload.get("provider"),
            "reused": bool(payload.get("reused"))}