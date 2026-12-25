# -*- coding: utf-8 -*-
"""提示词英文发送稿预览：只读，不提交任务、不修改项目中文源稿。"""
from __future__ import annotations

from fastapi import APIRouter, Body

from ...services import story as story_service
from ...services import style as style_service
from ...services.translation import (
    TranslationError,
    translate_image_prompt,
    translate_video_prompt,
)
from .. import context
from ..errors import ApiError

router = APIRouter(tags=["translate"])


def _project_and_tail(owner: dict) -> tuple[dict | None, int]:
    if not isinstance(owner, dict) or owner.get("type") != "shot":
        return None, 0
    pid = str(owner.get("project") or "").strip()
    sid = str(owner.get("shot") or "").strip().upper()
    if not pid:
        return None, 0
    try:
        proj = story_service.normalize_story_project(story_service.load_story_project(pid))
    except Exception:
        return None, 0
    tail_slot = 0
    for sc in (proj.get("scenes") or []):
        for sh in ((sc or {}).get("shots") or []):
            if isinstance(sh, dict) and str(sh.get("id") or "").upper() == sid:
                for r in (sh.get("refs") or []):
                    if isinstance(r, dict) and r.get("type") == "prev_tail":
                        try:
                            tail_slot = int(r.get("slot") or 0)
                        except (TypeError, ValueError):
                            tail_slot = 0
                        break
    return proj, tail_slot


@router.post("/translate/preview")
def translate_preview(body: dict | None = Body(default=None)):
    data = body if isinstance(body, dict) else {}
    kind = str(data.get("kind") or "").strip().lower()
    prompt = str(data.get("prompt") or "").strip()
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    if kind not in ("video", "image"):
        raise ApiError(400, "bad_request", "kind 必须是 video 或 image")
    if not prompt:
        raise ApiError(400, "bad_request", "提示词为空")
    cfg = context.cfg()
    try:
        if kind == "video":
            proj, tail_slot = _project_and_tail(owner)
            try:
                if data.get("tail_slot"):
                    tail_slot = int(data.get("tail_slot") or 0)
            except (TypeError, ValueError):
                pass
            out = translate_video_prompt(
                cfg, prompt,
                has_first_frame=bool(data.get("has_first_frame")),
                tail_slot=tail_slot, project=proj,
            )
            return {"ok": True, "kind": "video", **out}

        # 图片：资产模式下按最终组装稿预览，与提交时一致
        proj = None
        if owner.get("type") == "asset" and owner.get("code"):
            pid = owner.get("project") or story_service.active_project_id()
            try:
                proj = story_service.normalize_story_project(story_service.load_story_project(pid))
                prompt = style_service.compose_asset_prompt(prompt, proj, str(owner.get("code") or "").upper())
            except Exception:
                proj = None
        elif owner.get("project"):
            try:
                proj = story_service.normalize_story_project(story_service.load_story_project(owner.get("project")))
            except Exception:
                proj = None
        out = translate_image_prompt(cfg, prompt, project=proj)
        return {"ok": True, "kind": "image", **out}
    except TranslationError as exc:
        raise ApiError(502, "translation_failed", "英文翻译失败：%s" % exc)
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ApiError(502, "translation_failed", "英文翻译失败：%s" % exc)