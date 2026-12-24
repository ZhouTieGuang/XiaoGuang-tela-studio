# -*- coding: utf-8 -*-
"""HTTP 响应模型（OpenAPI 契约层）。

只固定稳定的外层形状（列表/单条/提交回执）；job / batch / validation 内部是演进中的
JSON 快照，保留 dict 由前端 schema 继续以 Record<string, unknown> 消费，避免把内部
字段冻结成强类型后每次字段调整都变成破坏性契约变更。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class JobEnvelope(_Model):
    job: dict[str, Any]


class JobListResponse(_Model):
    jobs: list[dict[str, Any]]
    total: int
    stats: dict[str, Any]


class VideoJobSubmitResponse(_Model):
    job_id: str
    job: dict[str, Any]


class VideoJobListResponse(_Model):
    jobs: list[dict[str, Any]]
    updated_at: int


class ImageJobSubmitResponse(_Model):
    job_id: str | None = None
    job: dict[str, Any]
    provider: str | None = None
    reused: bool = False


class ImageJobListResponse(_Model):
    jobs: list[dict[str, Any]]


class BatchEnvelope(_Model):
    batch: dict[str, Any] | None = None


class BatchStartResponse(_Model):
    batch: dict[str, Any] | None = None
    job_id: str | None = None


class ValidationEnvelope(_Model):
    revision: Any = None
    validation: dict[str, Any]