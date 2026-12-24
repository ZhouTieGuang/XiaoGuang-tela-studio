# -*- coding: utf-8 -*-
"""HTTP 响应模型（OpenAPI 契约层）。

外层信封与任务/批量/校验的公开字段都给出稳定类型，供 OpenAPI 与前端 ``schema.d.ts``
消费；内部演进字段用 ``extra="allow"`` 透传，不因新增字段破坏旧前端。
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


# ---------- 通用错误 / 任务 ----------
class JobError(_Model):
    code: str = ""
    message: str = ""
    detail: Any = None


class JobModel(_Model):
    """调度器任务公开视图（scheduler.public_job 已剔除 payload）或旧视频任务记录。"""
    id: str
    kind: str = ""
    status: str = ""
    progress: int = 0
    stage: str = ""
    priority: int = 0
    resource: str = ""
    lane: str = ""
    parent_id: str = ""
    attempts: int = 0
    legacy_id: str = ""
    idempotency_key: str = ""
    single_flight_key: str = ""
    error: Any = None
    result: dict[str, Any] | None = None
    created_at: int = 0
    started_at: int = 0
    finished_at: int = 0
    source: str = ""
    # 旧视频任务（camelCase）历史字段
    createdAt: int | None = None
    updatedAt: int | None = None
    prompt: str | None = None
    model: str | None = None
    size: str | None = None
    frames: int | None = None
    seed: Any = None
    poster: str | None = None
    elapsed: Any = None
    archived: bool | None = None
    bound: Any = None
    first_frame: bool | None = None
    owner: dict[str, Any] | None = None
    job_id: str | None = None


class JobEnvelope(_Model):
    job: JobModel


class JobListResponse(_Model):
    jobs: list[JobModel]
    total: int
    stats: dict[str, Any]


# ---------- 视频任务投影（video_job_public） ----------
class VideoJobModel(_Model):
    id: str
    job_id: str = ""
    createdAt: int = 0
    prompt: str = ""
    model: str = ""
    size: str = ""
    frames: int = 0
    seed: Any = None
    status: str = ""
    progress: int = 0
    stage: str = ""
    error: str | None = None
    poster: str = ""
    elapsed: float | int | None = None
    archived: bool = False
    bound: bool = False
    first_frame: bool = False
    owner: dict[str, Any] | None = None


class VideoJobListResponse(_Model):
    jobs: list[VideoJobModel]
    updated_at: int


class VideoJobSubmitResponse(_Model):
    job_id: str
    job: VideoJobModel


# ---------- 生图任务投影（image_job_public） ----------
class ImageJobResult(_Model):
    iid: str | None = None
    id: str | None = None
    w: int | None = None
    h: int | None = None
    size: str | None = None
    seed: Any = None
    model: str | None = None
    elapsed: float | None = None
    refs_used: int | None = None
    bind_error: str | None = None
    bound: Any = None


class ImageJobModel(_Model):
    id: str
    sched_id: str = ""
    kind: str = "image"
    status: str = ""
    progress: int = 0
    stage: str = ""
    createdAt: int = 0
    updatedAt: int = 0
    owner: dict[str, Any] | None = None
    prompt: str = ""
    size: str = ""
    seed: Any = None
    steps: Any = None
    provider: str = ""
    model: str = ""
    requested_refs: int = 0
    refs_used: int = 0
    elapsed: float | int | None = None
    error: str = ""
    result: ImageJobResult | None = None
    bound: Any = None


class ImageJobListResponse(_Model):
    jobs: list[ImageJobModel]


class ImageJobSubmitResponse(_Model):
    job_id: str | None = None
    job: ImageJobModel
    provider: str | None = None
    reused: bool = False


# ---------- 批量任务快照（batch_snapshot） ----------
class BatchItemModel(_Model):
    key: str
    name: str = ""
    group: str = ""
    scene: str = ""
    status: str = ""
    progress: int | float = 0
    stage: str = ""
    error: str = ""
    job: str = ""
    iid: str = ""
    vid: str = ""
    elapsed: float | int | None = None


class BatchModel(_Model):
    kind: str = ""
    project: str = ""
    scene: str = ""
    status: str = ""
    items: list[BatchItemModel] = Field(default_factory=list)
    total: int = 0
    doneCount: int = 0
    failedCount: int = 0
    skippedCount: int = 0
    processedCount: int = 0
    skippedPre: int = 0
    skippedNote: str = ""
    current: str = ""
    error: str = ""
    cancelRequested: bool = False
    job_id: str = ""
    startedAt: int | float | None = None
    updatedAt: int | float | None = None
    finishedAt: int | float | None = None


class BatchEnvelope(_Model):
    batch: BatchModel | None = None


class BatchStartResponse(_Model):
    batch: BatchModel | None = None
    job_id: str | None = None


# ---------- 项目校验 ----------
class ValidationResultModel(_Model):
    ok: bool
    errors: list[Any] = Field(default_factory=list)
    warnings: list[Any] = Field(default_factory=list)


class ValidationEnvelope(_Model):
    revision: Any = None
    validation: ValidationResultModel