# -*- coding: utf-8 -*-
"""worker 注册：把 services 里的执行函数包装成 JobScheduler worker。

调度器持有的任务类型：
- image.generate：生图（ComfyUI / Tela），payload 里自带 cfg 快照、tela_url、legacy_id（gi_xxx）；
- video.generate：交互式视频（Tela），worker 内持 GPU 租约完成提交/轮询/归档/回填；
- compose.run：成片合成（cpu:ffmpeg 车道），worker 内跑 clip_qc；
- batch.*：由 legacy 组合根注册（依赖 legacy 里的批处理循环）。

任务 payload 在 submit 时冻结为 JSON 快照，worker 不再读界面/全局可变状态。
"""
from __future__ import annotations

from .gpu import GPU_ARBITER
from .scheduler import SCHEDULER, JobError


def _image_worker(job: dict, ctx):
    from ..services import image_gen
    from ..services.tela_process import served_mode_error

    payload = job.get("payload") or {}
    cfg = payload.get("cfg") if isinstance(payload.get("cfg"), dict) else {}
    tela_url = str(payload.get("tela_url") or "")
    resource = str(job.get("resource") or "gpu:tela:image")
    # GPU 租约：与其它 GPU 任务互斥；排队时被取消会抛 JobLeaseCancelled(JobCancelled)
    with GPU_ARBITER.lease(resource, holder=job.get("id") or "", cancel_event=ctx.cancel_event):
        if str(payload.get("provider") or "") == "tela":
            err = served_mode_error(cfg, tela_url, "image")
            if err:
                raise JobError(err, code="runtime_not_ready" if "未就绪" in err else "model_mismatch")
        return image_gen._gen_image_worker(payload, cfg, tela_url, sched_ctx=ctx, raise_on_error=True)


def _video_worker(job: dict, ctx):
    from ..services import video_gen

    return video_gen.run_video_job(job, ctx)


def _compose_worker(job: dict, ctx):
    from ..services import compose

    payload = job.get("payload") or {}
    cfg = payload.get("cfg") if isinstance(payload.get("cfg"), dict) else {}
    pid = str(payload.get("project") or payload.get("pid") or "")
    scope = str(payload.get("scope") or "all")
    return compose.compose_run(cfg, pid, scope, ctx=ctx)


def _image_cancel_hook(job: dict) -> None:
    from ..services import image_gen

    lid = str((job.get("payload") or {}).get("legacy_id") or "")
    if lid:
        try:
            with image_gen._GEN_REFS_LOCK:
                image_gen.GEN_JOB_REFS.pop(lid, None)
        except Exception:
            pass


def _video_cancel_hook(job: dict) -> None:
    from ..services import video_gen

    key = str((job.get("payload") or {}).get("ref_key") or "")
    if key:
        try:
            with video_gen.VIDEO_TELA_LOCK:
                video_gen.VIDEO_REFS.pop(key, None)
        except Exception:
            pass


def _compose_cancel_hook(job: dict) -> None:
    from ..services import compose

    payload = job.get("payload") or {}
    pid = str(payload.get("project") or payload.get("pid") or "")
    scope = str(payload.get("scope") or "all")
    if pid:
        try:
            compose.cancel_mark(pid, scope)
        except Exception:
            pass


def ensure_registered(sched=None) -> None:
    """幂等注册 runtime 层负责的 worker（main 启动与各提交入口都会调）。"""
    s = sched or SCHEDULER
    if not s.has_worker("image.generate"):
        s.register("image.generate", _image_worker, resource="gpu:tela:image", priority=10,
                   on_cancel=_image_cancel_hook)
    if not s.has_worker("video.generate"):
        s.register("video.generate", _video_worker, resource="gpu:tela:video", priority=10,
                   on_cancel=_video_cancel_hook)
    if not s.has_worker("compose.run"):
        s.register("compose.run", _compose_worker, resource="cpu:ffmpeg", priority=10,
                   on_cancel=_compose_cancel_hook)