# -*- coding: utf-8 -*-
"""数据层实体的结构 schema（Pydantic v2）。

口径（用户确认）：校验只做 JSON / 结构层（字段类型、必填），不照抄内容质量规则，
不限制 LLM 输出；所有模型 ``extra="allow"``，未知字段原样保留、不丢弃。
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class SchemaError(ValueError):
    """结构校验失败（上层转成 HTTP 400）。"""


class ProjectPatch(BaseModel):
    """PUT/PATCH 项目时允许出现的顶层字段；未提交的字段在 model_fields_set 里没有。"""

    model_config = ConfigDict(extra="allow")

    name: Optional[str] = None
    theme: Optional[str] = None
    outline: Optional[str] = None
    title: Optional[str] = None
    style: Optional[str] = None
    aspect: Optional[str] = None
    scenes: Optional[list[Any]] = None
    speakers: Optional[list[Any]] = None
    assets: Optional[dict[str, Any]] = None
    shot_media: Optional[dict[str, Any]] = None


class ProjectDoc(BaseModel):
    """project.json 的顶层结构（只做结构描述，内容字段保持宽松）。"""

    model_config = ConfigDict(extra="allow")

    id: str
    schema_version: int = 1
    revision: int = 0
    name: str = ""
    theme: str = ""
    outline: str = ""
    title: str = ""
    style: str = ""
    aspect: str = ""
    scenes: list[Any] = Field(default_factory=list)
    speakers: list[Any] = Field(default_factory=list)
    assets: dict[str, Any] = Field(default_factory=dict)
    shot_media: dict[str, Any] = Field(default_factory=dict)
    created_at: int = 0
    updated_at: int = 0


class MediaRecord(BaseModel):
    """媒体索引实体（studio.db 的 media 表）。"""

    model_config = ConfigDict(extra="allow")

    id: str
    kind: Literal["image", "video", "audio"]
    project_id: Optional[str] = None
    path: str
    sha256: str = ""
    width: int = 0
    height: int = 0
    duration_s: float = 0
    poster_path: str = ""
    origin: dict[str, Any] = Field(default_factory=dict)
    created_at: int = 0
    deleted_at: Optional[int] = None


class JobRecord(BaseModel):
    """任务索引的最小结构约束（具体字段随 kind 不同，统一放 data JSON）。"""

    model_config = ConfigDict(extra="allow")

    id: str
    kind: Optional[str] = None
    status: Optional[str] = None


def clean_project_patch(raw: Any) -> dict:
    """结构校验并返回“仅提交中出现过的键”的 dict（对应“键存在即采用”）。

    显式传 null 的字段视为未提交（不会清空旧值）；空字符串 / 空列表保留，表示清空。
    """
    if not isinstance(raw, dict):
        raise SchemaError("patch 必须是 JSON 对象")
    try:
        model = ProjectPatch.model_validate(raw)
    except ValidationError as exc:
        raise SchemaError("项目 patch 结构不合法：%s" % exc.errors()[0].get("msg", "invalid"))
    out = {}
    extra = model.model_extra or {}
    for key in model.model_fields_set:
        if key in ProjectPatch.model_fields:
            val = getattr(model, key, None)
            if val is None:
                continue
            out[key] = val.model_dump() if isinstance(val, BaseModel) else val
        else:
            # extra 字段交给上层过滤（merge_project_patch 只认可编辑字段）
            out[key] = extra.get(key)
    return out


def validate_media_record(record: Any) -> dict:
    try:
        return MediaRecord.model_validate(record).model_dump()
    except ValidationError as exc:
        raise SchemaError("媒体记录结构不合法：%s" % exc.errors()[0].get("msg", "invalid"))


def validate_job_record(record: Any) -> dict:
    try:
        JobRecord.model_validate(record)
    except ValidationError as exc:
        raise SchemaError("任务记录结构不合法：%s" % exc.errors()[0].get("msg", "invalid"))
    return record