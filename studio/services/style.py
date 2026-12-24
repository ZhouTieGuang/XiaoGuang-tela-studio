# -*- coding: utf-8 -*-
"""画面风格库 / 资产提示词薄包装：读取 web/style_cards.json（mtime 缓存），纯逻辑在 studio/domain。"""
from __future__ import annotations

import json
import os

from ..core import paths as _paths
from ..core.constants import DEFAULT_STYLE_ID
from ..domain import style_cards as _d_style
from ..domain.assets import normalize as _d_assets_norm
from ..domain.assets import sensitive as _d_assets_sens

STYLE_CARDS_PATH = os.path.join(str(_paths.ROOT), "web", "style_cards.json")


STYLE_FAMILY_LABELS = _d_style.STYLE_FAMILY_LABELS
STYLE_GROUP_LABELS = _d_style.STYLE_GROUP_LABELS
STYLE_CONSISTENCY = _d_style.STYLE_CONSISTENCY
_GORE_TEXT_RE = _d_assets_sens._GORE_TEXT_RE
ASSET_ASPECT_TEXT = _d_assets_norm.ASSET_ASPECT_TEXT
ASSET_ASPECT_INFO = _d_assets_norm.ASSET_ASPECT_INFO
_STYLE_CACHE = {"mtime": 0.0, "data": None}


def load_style_cards() -> dict:
    """读取 web/style_cards.json（带 mtime 缓存）并交给领域层解析。"""
    global _STYLE_CACHE
    try:
        mt = os.path.getmtime(STYLE_CARDS_PATH)
    except OSError:
        mt = 0.0
    if _STYLE_CACHE["data"] is not None and _STYLE_CACHE["mtime"] == mt:
        return _STYLE_CACHE["data"]
    raw = {}
    try:
        with open(STYLE_CARDS_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh) or {}
    except (OSError, ValueError):
        raw = {}
    data = _d_style.parse_style_cards(raw, DEFAULT_STYLE_ID)
    _STYLE_CACHE = {"mtime": mt, "data": data}
    return data


def default_style_id() -> str:
    return _d_style.default_style_id(load_style_cards())


def style_card(sid: str):
    return _d_style.style_card(load_style_cards(), sid)


def style_full_anchor(card: dict) -> str:
    return _d_style.style_full_anchor(card)


def style_anchor_for_asset(card: dict, group: str = "characters") -> str:
    return _d_style.style_anchor_for_asset(card, group)


asset_group_for_code = _d_assets_norm.asset_group_for_code
sensitive_asset_proxy_kind = _d_assets_sens.sensitive_asset_proxy_kind
asset_directive_text = _d_assets_sens.asset_directive_text
strip_aspect_phrases = _d_assets_norm.strip_aspect_phrases
_strip_consistency_text = _d_assets_norm._strip_consistency_text
sanitize_asset_core = _d_assets_norm.sanitize_asset_core
_asset_name_for_code = _d_assets_norm._asset_name_for_code


def asset_aspect_info(proj, group: str) -> dict:
    return _d_assets_norm.asset_aspect_info(proj, group)


def asset_aspect_text(proj, group: str) -> str:
    return _d_assets_norm.asset_aspect_text(proj, group)


def _is_cn_setting(proj, text: str = "") -> bool:
    return _d_assets_norm._is_cn_setting(proj, text)


def _is_group_character(core: str, name: str = "") -> bool:
    return _d_assets_sens._is_group_character(core, name)


def proxy_style_anchor(proj, group: str = "characters") -> str:
    return _d_assets_sens.proxy_style_anchor(proj, group, cards=load_style_cards())


def normalize_asset_prompt(prompt: str, group: str, proj=None, code: str = "", name: str = "") -> str:
    return _d_assets_norm.normalize_asset_prompt(prompt, group, proj=proj, code=code, name=name,
                                                 cards=load_style_cards())


def compose_asset_prompt(prompt: str, proj, code: str) -> str:
    return _d_assets_norm.compose_asset_prompt(prompt, proj, code, cards=load_style_cards())


def styles_payload() -> dict:
    return _d_style.styles_payload(load_style_cards())


def resolve_project_style(proj, asset_group: str = "") -> dict:
    return _d_style.resolve_project_style(load_style_cards(), proj, asset_group)


def prepend_style(prompt: str, proj) -> str:
    anchor = resolve_project_style(proj).get("anchor") or ""
    return _d_style.prepend_style(prompt, anchor)
