# -*- coding: utf-8 -*-
"""LLM 生成任务（后端托管）：大纲 / 剧本 / 分镜改为服务端后台任务。

- 任务在独立线程里跑，页面刷新或网络断开不会中断，结果照常落盘；
- 运行中实时累积 reasoning（模型思考原文）与 text（正文），SSE 订阅可随时重连：
  重连先收到 snapshot（已累积内容 + 状态 + 最终结果），再接后续增量；
- 同项目同范围（大纲 / 某场剧本 / 某场分镜）已有运行中任务时直接复用，防重复提交；
- 任务只保存在内存（完成后保留 1 小时，最多 80 个）；服务重启后旧任务失效。
"""
from __future__ import annotations

import copy
import queue
import threading
import time
import uuid

from . import generation

MAX_TEXT_CHARS = 400_000
MAX_REASONING_CHARS = 400_000
KEEP_FINISHED_SECONDS = 3600
KEEP_TASKS = 80
STREAM_IDLE_SECONDS = 10.0

_LOCK = threading.RLock()
_TASKS: dict = {}


def new_task_id() -> str:
    return "llm_" + uuid.uuid4().hex[:20]


class _Subscriber:
    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=4000)
        self.closed = False


class LlmTask:
    def __init__(self, tid: str, op: str, project_id: str, scene_id: str = "",
                 scene_index: int = -1, meta=None):
        self.id = str(tid)
        self.op = str(op)
        self.project_id = str(project_id)
        self.scene_id = str(scene_id or "").upper()
        self.scene_index = int(scene_index if scene_index is not None else -1)
        self.meta = dict(meta or {})
        self.status = "running"  # running | done | error | cancelled
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.finished_at = 0.0
        self.seq = 0
        self.text = ""
        self.reasoning = ""
        self.note = ""
        self.error = ""
        self.result = None
        self._cancel = False
        self._cond = threading.Condition()
        self._subs: set = set()

    # ---------- 状态 ----------
    def _snapshot_locked(self) -> dict:
        out = {
            "id": self.id, "op": self.op, "project_id": self.project_id,
            "scene_id": self.scene_id, "scene_index": self.scene_index,
            "status": self.status,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "finished_at": self.finished_at, "seq": self.seq,
            "text": self.text, "reasoning": self.reasoning, "note": self.note,
            "error": self.error, "result": copy.deepcopy(self.result),
            "text_len": len(self.text), "reasoning_len": len(self.reasoning),
        }
        out.update(self.meta)
        return out

    def snapshot(self) -> dict:
        with self._cond:
            return self._snapshot_locked()

    def summary(self) -> dict:
        with self._cond:
            return {k: v for k, v in self._snapshot_locked().items()
                    if k not in ("text", "reasoning", "result")}

    @property
    def cancel_requested(self) -> bool:
        with self._cond:
            return self._cancel or self.status != "running"

    def _emit_locked(self, ev: dict) -> None:
        for sub in list(self._subs):
            if sub.closed:
                continue
            try:
                sub.q.put_nowait(ev)
            except queue.Full:
                try:
                    sub.q.get_nowait()
                    sub.q.put_nowait(ev)
                except Exception:
                    pass

    def push_reasoning(self, delta: str) -> None:
        if not delta:
            return
        with self._cond:
            if self.status != "running":
                return
            self.seq += 1
            room = MAX_REASONING_CHARS - len(self.reasoning)
            if room > 0:
                chunk = delta[:room]
                self.reasoning += chunk
                self._emit_locked({"type": "reasoning", "delta": chunk, "seq": self.seq})
            self.updated_at = time.time()

    def push_delta(self, delta: str) -> None:
        if not delta:
            return
        with self._cond:
            if self.status != "running":
                return
            self.seq += 1
            room = MAX_TEXT_CHARS - len(self.text)
            if room > 0:
                chunk = delta[:room]
                self.text += chunk
                self.note = ""
                self._emit_locked({"type": "delta", "delta": chunk, "seq": self.seq})
            self.updated_at = time.time()

    def push_note(self, note: str, extra: dict | None = None) -> None:
        with self._cond:
            if self.status != "running":
                return
            self.note = str(note or "")
            self.seq += 1
            ev = {"type": "note", "note": self.note, "seq": self.seq}
            if isinstance(extra, dict):
                for k in ("retry_error",):
                    if extra.get(k):
                        ev[k] = extra[k]
            self._emit_locked(ev)
            self.updated_at = time.time()

    def finish(self, result: dict) -> None:
        with self._cond:
            if self.status != "running":
                return
            self.status = "done"
            self.note = ""
            self.result = copy.deepcopy(result)
            self.finished_at = time.time()
            self.updated_at = self.finished_at
            self.seq += 1
            self._emit_locked({"type": "done", "result": copy.deepcopy(self.result), "seq": self.seq})

    def fail(self, message: str) -> None:
        with self._cond:
            if self.status != "running":
                return
            self.status = "error"
            self.note = ""
            self.error = str(message or "生成失败")
            self.finished_at = time.time()
            self.updated_at = self.finished_at
            self.seq += 1
            self._emit_locked({"type": "error", "message": self.error, "seq": self.seq})

    def cancel(self) -> bool:
        with self._cond:
            if self.status != "running":
                return False
            self._cancel = True
            self.status = "cancelled"
            self.note = ""
            self.finished_at = time.time()
            self.updated_at = self.finished_at
            self.seq += 1
            self._emit_locked({"type": "cancelled", "seq": self.seq})
            return True

    # ---------- 订阅 ----------
    def subscribe(self):
        with self._cond:
            snap = self._snapshot_locked()
            sub = None
            if self.status == "running":
                sub = _Subscriber()
                self._subs.add(sub)
            return snap, sub

    def unsubscribe(self, sub) -> None:
        if sub is None:
            return
        with self._cond:
            self._subs.discard(sub)
            sub.closed = True


def _prune_locked() -> None:
    now = time.time()
    finished = [t for t in _TASKS.values() if t.status != "running"]
    for t in finished:
        if t.finished_at and now - t.finished_at > KEEP_FINISHED_SECONDS:
            _TASKS.pop(t.id, None)
    if len(_TASKS) > KEEP_TASKS:
        finished = sorted((t for t in _TASKS.values() if t.status != "running"),
                          key=lambda t: t.finished_at or 0.0)
        while len(_TASKS) > KEEP_TASKS and finished:
            old = finished.pop(0)
            _TASKS.pop(old.id, None)


def _run_task(task: LlmTask, gen_factory) -> None:
    result = None
    try:
        gen = gen_factory()
        try:
            for ev in gen:
                if task.cancel_requested:
                    return
                if not isinstance(ev, dict):
                    continue
                if ev.get("error"):
                    task.fail(str(ev.get("error")))
                    return
                if ev.get("reasoning"):
                    task.push_reasoning(str(ev.get("reasoning")))
                if ev.get("delta"):
                    task.push_delta(str(ev.get("delta")))
                if ev.get("note"):
                    task.push_note(str(ev.get("note")), ev)
                if any(k in ev for k in ("outline", "script", "shots")):
                    result = ev
        finally:
            try:
                gen.close()
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        task.fail(str(exc))
        return
    if task.cancel_requested:
        return
    if result is None:
        task.fail("LLM 未返回结果")
    else:
        task.finish(result)


def _start(op: str, project_id: str, scene_id: str, scene_index: int, cfg: dict,
           gen_factory, meta=None) -> dict:
    pid = str(project_id or "")
    sid = str(scene_id or "").upper()
    with _LOCK:
        _prune_locked()
        for t in _TASKS.values():
            if (t.status == "running" and t.op == op and t.project_id == pid
                    and t.scene_id == sid):
                snap = t.snapshot()
                snap["deduped"] = True
                return snap
        tid = new_task_id()
        task = LlmTask(tid, op, pid, sid, scene_index, meta)
        _TASKS[tid] = task
    cfg_copy = copy.deepcopy(cfg)
    t = threading.Thread(target=_run_task, args=(task, lambda: gen_factory(cfg_copy)),
                         name="llm-task-%s" % tid[-6:], daemon=True)
    t.start()
    return task.snapshot()


# ---------- 对外：启动 ----------
def start_outline(cfg: dict, pid: str, theme: str, payload: dict | None = None) -> dict:
    data = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    data.pop("theme", None)
    return _start("outline", pid, "", -1, cfg,
                  lambda c: generation.outline_stream_events(c, pid, theme, data))


def start_script(cfg: dict, pid: str, idx: int, scene_id: str, payload: dict | None = None) -> dict:
    data = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    data["index"] = idx
    return _start("script", pid, scene_id, idx, cfg,
                  lambda c: generation.scene_script_stream_events(c, pid, idx, data),
                  meta={"index": idx})


def start_storyboard(cfg: dict, pid: str, scene_id: str, payload: dict | None = None) -> dict:
    data = copy.deepcopy(payload) if isinstance(payload, dict) else {}
    sid = str(scene_id or "").strip().upper()
    data["scene_id"] = sid
    idx = -1
    return _start("storyboard", pid, sid, idx, cfg,
                  lambda c: generation.storyboard_stream_events(c, pid, sid, data))


# ---------- 对外：查询 / 订阅 / 取消 ----------
def _get_obj(tid: str):
    with _LOCK:
        return _TASKS.get(str(tid or ""))


def get_task(tid: str) -> dict | None:
    task = _get_obj(tid)
    return task.snapshot() if task is not None else None


def list_tasks(project_id: str = "", active_only: bool = False, limit: int = 30) -> list:
    pid = str(project_id or "")
    try:
        limit = max(1, min(200, int(limit or 30)))
    except (TypeError, ValueError):
        limit = 30
    with _LOCK:
        tasks = list(_TASKS.values())
    out = []
    for t in tasks:
        if pid and t.project_id != pid:
            continue
        if active_only and t.status != "running":
            continue
        out.append(t.summary())
    out.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    return out[:limit]


def cancel_task(tid: str) -> dict | None:
    task = _get_obj(tid)
    if task is None:
        return None
    task.cancel()
    return task.snapshot()


def stream_events(tid: str, after: int = 0):
    """SSE 事件生成器：先发 snapshot（完整当前状态），再推送后续增量直到终态。"""
    task = _get_obj(tid)
    if task is None:
        return
    snap, sub = task.subscribe()
    yield {"type": "snapshot", "task": snap}
    if sub is None:
        return
    try:
        while True:
            try:
                ev = sub.q.get(timeout=STREAM_IDLE_SECONDS)
            except queue.Empty:
                cur = task.snapshot()
                yield {"type": "ping", "seq": cur.get("seq", 0), "status": cur.get("status", "")}
                if cur.get("status") != "running":
                    return
                continue
            if ev is None:
                return
            yield ev
            if ev.get("type") in ("done", "error", "cancelled"):
                return
    finally:
        task.unsubscribe(sub)


def reset_for_tests() -> None:
    with _LOCK:
        for t in list(_TASKS.values()):
            try:
                t.cancel()
            except Exception:
                pass
        _TASKS.clear()