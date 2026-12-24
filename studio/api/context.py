# -*- coding: utf-8 -*-
"""API 运行期上下文：当前配置与上游 Tela 地址（由 studio.main 启动时注入，测试可覆盖）。"""
from __future__ import annotations

_CFG: dict | None = None
_TELA_URL: str = ""


def set_config(cfg: dict | None) -> None:
    """只更新配置引用，保留已设置的 tela_url（create_app 测试/热注入用）。"""
    global _CFG
    _CFG = cfg


def set_runtime(cfg: dict | None, tela_url: str = "") -> None:
    global _CFG, _TELA_URL
    _CFG = cfg
    _TELA_URL = (tela_url or "").rstrip("/")


def reset_runtime() -> None:
    global _CFG, _TELA_URL
    _CFG = None
    _TELA_URL = ""


def cfg() -> dict:
    if _CFG is not None:
        return _CFG
    from ..core.config import load_config
    return load_config()


def tela_url() -> str:
    if _TELA_URL:
        return _TELA_URL
    return str(cfg().get("tela_url") or "http://127.0.0.1:8765").rstrip("/")