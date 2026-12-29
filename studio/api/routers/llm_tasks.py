# -*- coding: utf-8 -*-
"""LLM 生成任务（后端托管）：大纲 / 剧本 / 分镜的启动、状态查询、SSE 订阅与取消。

前端不再直接用 POST 流式接口维持生成：先 start 拿到 task id（服务端后台线程继续跑），
再通过 GET stream 订阅；刷新页面或断网后重新调用 stream 会先收到 snapshot（已累积的
思考/正文 + 当前状态），随后继续接收增量，直到 done / error / cancelled。
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request

from ...services import llm_tasks as llm_task_service
from ...services import story as story_service
from .. import context
from ..deps import (read_json_object as _read_json_object, require_project as _require_project,
                    sse_events_response as _sse_events_response)
from ..errors import ApiError

router = APIRouter(tags=["llm-tasks"])


@router.post("/projects/{pid}/outline:start")
async def start_outline(pid: str, request: Request):
    _require_project(pid)
    payload = await _read_json_object(request)
    theme = str(payload.get("theme") or "").strip()
    if not theme:
        raise ApiError(400, "bad_request", "先输入主题或原著要求")
    task = llm_task_service.start_outline(context.cfg(), pid, theme, payload)
    return {"ok": True, "task": task}


@router.post("/projects/{pid}/scenes/{sid}/script:start")
async def start_scene_script(pid: str, sid: str, request: Request):
    _require_project(pid)
    payload = await _read_json_object(request)
    proj = story_service.load_story_project(pid)
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    idx = None
    if "index" in payload:
        try:
            idx = int(payload.get("index"))
        except (TypeError, ValueError):
            idx = -1
    else:
        for i, sc in enumerate(scenes):
            if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == str(sid).strip().upper():
                idx = i
                break
        if idx is None:
            raise ApiError(404, "scene_not_found", "场次不存在：%s" % sid)
    if idx is None or idx < 0 or idx >= len(scenes):
        raise ApiError(400, "bad_request", "场次序号无效（先在项目页生成大纲）")
    scene = scenes[idx] if isinstance(scenes[idx], dict) else {}
    scene_id = str(scene.get("id") or sid).strip().upper()
    task = llm_task_service.start_script(context.cfg(), pid, idx, scene_id, payload)
    return {"ok": True, "task": task}


@router.post("/projects/{pid}/scenes/{sid}/storyboard:start")
async def start_scene_storyboard(pid: str, sid: str, request: Request):
    _require_project(pid)
    payload = await _read_json_object(request)
    scene_id = str(sid).strip().upper()
    proj = story_service.load_story_project(pid)
    scene = None
    for sc in proj.get("scenes") or []:
        if isinstance(sc, dict) and str(sc.get("id") or "").upper() == scene_id:
            scene = sc
            break
    if scene is None:
        raise ApiError(400, "bad_request", "找不到场次 %s" % scene_id)
    if not str(scene.get("script") or "").strip():
        raise ApiError(400, "bad_request", "本场还没有剧本，先在「剧本」页生成剧本")
    task = llm_task_service.start_storyboard(context.cfg(), pid, scene_id, payload)
    return {"ok": True, "task": task}


@router.get("/projects/{pid}/llm-tasks")
def list_project_llm_tasks(pid: str, active: int = Query(0), limit: int = Query(30)):
    _require_project(pid)
    tasks = llm_task_service.list_tasks(pid, active_only=bool(active), limit=limit)
    return {"tasks": tasks}


@router.get("/llm-tasks/{tid}")
def get_llm_task(tid: str):
    task = llm_task_service.get_task(tid)
    if task is None:
        raise ApiError(404, "task_not_found", "任务不存在或已过期（服务可能已重启）")
    return {"task": task}


@router.get("/llm-tasks/{tid}/stream")
def stream_llm_task(tid: str, after: int = Query(0)):
    task = llm_task_service.get_task(tid)
    if task is None:
        raise ApiError(404, "task_not_found", "任务不存在或已过期（服务可能已重启）")
    return _sse_events_response(llm_task_service.stream_events(tid, after))


@router.post("/llm-tasks/{tid}/cancel")
def cancel_llm_task(tid: str):
    task = llm_task_service.cancel_task(tid)
    if task is None:
        raise ApiError(404, "task_not_found", "任务不存在或已过期（服务可能已重启）")
    return {"ok": True, "task": task}