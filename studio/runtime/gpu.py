# -*- coding: utf-8 -*-
"""GpuArbiter：GPU 租约协调器（单卡 8GB 下同一时刻只允许一个重型模型任务持有 GPU）。

- ``with GPU_ARBITER.lease(kind, holder=..., cancel_event=...)``：阻塞等待直到拿到租约；
  等待/就绪/释放都会发 ``runtime.changed`` 事件（phase: waiting | ready | idle）；
- kind 用资源描述符：``gpu:tela:video`` / ``gpu:tela:image`` / ``gpu:comfy:image``；
- 排队中可被 cancel_event 打断（抛 GpuLeaseCancelled，属于 JobCancelled）；
- 只做租约串行化与状态广播；模型加载/切换细节仍由 tela_process 负责（自动切换策略在后续阶段接入）。
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager

from .events import HUB
from .scheduler import JobLeaseCancelled


class ConfirmationRequired(Exception):
    """model_switch_policy=ask 时预留给前端的确认信号（P3 暂未启用自动切换）。"""

    def __init__(self, from_kind: str, to_kind: str, queued_ahead: int = 0):
        super().__init__("需要确认切换模型：%s → %s" % (from_kind, to_kind))
        self.from_kind = str(from_kind or "")
        self.to_kind = str(to_kind or "")
        self.queued_ahead = int(queued_ahead or 0)


class GpuBusy(RuntimeError):
    """非阻塞抢占 GPU 租约失败：当前有任务（或另一个独占操作）持有 GPU。"""

    def __init__(self, status: dict | None = None):
        st = status if isinstance(status, dict) else {}
        self.holder = str(st.get("holder") or "")
        self.kind = str(st.get("kind") or "")
        super().__init__("GPU 正被占用：%s" % (self.kind or self.holder or "busy"))

    def to_dict(self) -> dict:
        return {"code": "gpu_busy", "message": str(self), "holder": self.holder, "kind": self.kind}


class GpuArbiter:
    def __init__(self, hub=None):
        self._hub = hub or HUB
        self._cond = threading.Condition(threading.RLock())
        self._holder = ""
        self._holder_name = ""
        self._kind = ""
        self._waiters = 0
        self._acquired_count = 0
        self._last_wait_s = 0.0

    @contextmanager
    def lease(self, kind: str, holder: str = "", cancel_event: threading.Event | None = None):
        holder_id = str(holder or "") or ("lease-" + uuid.uuid4().hex[:8])
        kind = str(kind or "gpu")
        waited = False
        t0 = time.time()
        with self._cond:
            if self._holder and self._holder != holder_id:
                waited = True
                self._waiters += 1
                try:
                    self._hub.publish("runtime.changed", {
                        "phase": "waiting", "kind": kind, "holder": holder_id,
                        "current_kind": self._kind, "waiters": self._waiters,
                    }, persist=True)
                    while self._holder and self._holder != holder_id:
                        if cancel_event is not None and cancel_event.is_set():
                            raise JobLeaseCancelled("排队等待 GPU 时任务已取消")
                        self._cond.wait(0.2)
                finally:
                    self._waiters = max(0, self._waiters - 1)
            if cancel_event is not None and cancel_event.is_set():
                raise JobLeaseCancelled("排队等待 GPU 时任务已取消")
            self._holder = holder_id
            self._holder_name = holder_id
            self._kind = kind
            self._acquired_count += 1
            if waited:
                self._last_wait_s = round(time.time() - t0, 2)
        self._hub.publish("runtime.changed", {
            "phase": "ready", "kind": kind, "holder": holder_id,
            "waited_s": round(time.time() - t0, 2) if waited else 0.0,
        }, persist=True)
        try:
            yield {"kind": kind, "holder": holder_id}
        finally:
            self._release(holder_id, kind)

    def _release(self, holder_id: str, kind: str) -> None:
        with self._cond:
            if self._holder == holder_id:
                self._holder = ""
                self._holder_name = ""
                self._kind = ""
                self._cond.notify_all()
        self._hub.publish("runtime.changed", {
            "phase": "idle", "kind": kind, "holder": holder_id,
        }, persist=True)

    @contextmanager
    def try_lease(self, kind: str, holder: str = ""):
        """非阻塞抢占租约：GPU 已被占用时立刻抛 GpuBusy（用于切换模型、重启服务等独占操作）。"""
        holder_id = str(holder or "") or ("lease-" + uuid.uuid4().hex[:8])
        kind = str(kind or "gpu")
        with self._cond:
            if self._holder and self._holder != holder_id:
                raise GpuBusy(self.status())
            self._holder = holder_id
            self._holder_name = holder_id
            self._kind = kind
            self._acquired_count += 1
        self._hub.publish("runtime.changed", {
            "phase": "ready", "kind": kind, "holder": holder_id, "waited_s": 0.0,
        }, persist=True)
        try:
            yield {"kind": kind, "holder": holder_id}
        finally:
            self._release(holder_id, kind)

    def is_busy(self) -> bool:
        with self._cond:
            return bool(self._holder)

    def status(self) -> dict:
        with self._cond:
            return {
                "busy": bool(self._holder),
                "holder": self._holder,
                "kind": self._kind,
                "waiters": self._waiters,
                "acquired": self._acquired_count,
                "last_wait_s": self._last_wait_s,
            }

    def reset(self) -> None:
        """测试/异常恢复用：强制清空租约。"""
        with self._cond:
            self._holder = ""
            self._holder_name = ""
            self._kind = ""
            self._cond.notify_all()


#: 全局 GPU 仲裁器
GPU_ARBITER = GpuArbiter()