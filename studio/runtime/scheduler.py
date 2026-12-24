# -*- coding: utf-8 -*-
"""JobScheduler：统一任务通道（SQLite jobs 表 + 车道配额 + 单飞/去重 + 取消 + 重启恢复 + SSE 事件）。

任务模型（架构文档 §5.1）：
    id / kind / status(queued→running→succeeded|failed|cancelled；重启后 interrupted)
    priority / resource / payload / result / progress / stage / parent_id / attempts / error
    idempotency_key / created_at / started_at / finished_at

调度规则：
- 单调度线程（Condition 队列），按 priority 高→低、created_at 早→晚选 queued 任务；
- 车道配额：gpu=1（另有 GpuArbiter 在 worker 内再兜一层租约）、ffmpeg=1（cpu:ffmpeg）、
  llm=2（net:llm）、cpu=4（batch 父任务等不占 GPU 的工作）；
- 单飞 / 去重：同 idempotency_key、同 single_flight_key 或注册了 dedupe_same_kind 的 kind
  有 active(queued/running) 任务时，submit 直接返回已有任务（带 _deduped=True）；
- 取消：queued 直接置 cancelled；running 立刻置 cancelled + 触发 cancel_event + on_cancel 钩子，
  worker 之后无论返回什么结果都保持 cancelled（产物丢弃）；
- 写库失败不丢任务：状态更新失败的 job 放进 dirty 表，调度线程每 tick 重试落库；
- 重启恢复：start() 时把 scheduler kinds 下残留的 queued/running 置 interrupted 并发 job.updated。

任务状态变更与进度更新统一通过 EventHub 发 ``job.updated``（{"job": {...}}）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
import time
import traceback

from ..adapters.repos.job_repo import JobRepo
from .events import HUB

#: scheduler 管理的任务 kind（与 legacy 的 kind='video'/'image' 历史任务记录区分开）
SCHEDULER_KINDS = (
    "image.generate",
    "video.generate",
    "compose.run",
    "batch.asset_image",
    "batch.shot_video",
)

DEFAULT_LANE_QUOTAS = {"gpu": 1, "ffmpeg": 1, "llm": 2, "cpu": 4}

_ULID_CHARS = "0123456789abcdefghjkmnpqrstvwxyz"


class JobCancelled(Exception):
    """worker 协作式取消：抛出后任务置 cancelled（不写 error）。"""


class JobError(RuntimeError):
    """带结构化信息的任务失败。"""

    def __init__(self, message: str, code: str = "job_error", detail=None):
        super().__init__(message)
        self.code = code
        self.detail = detail

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": str(self)}
        if self.detail is not None:
            out["detail"] = self.detail
        return out


class JobLeaseCancelled(JobCancelled):
    pass


def new_job_id() -> str:
    """job_ + 26 位时间有序 ULID（Crockford base32 小写）。"""
    val = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_ULID_CHARS[val & 31])
        val >>= 5
    return "job_" + "".join(reversed(chars))


def lane_of(resource: str) -> str:
    r = str(resource or "").strip().lower()
    if r.startswith("gpu:"):
        return "gpu"
    if r == "cpu:ffmpeg":
        return "ffmpeg"
    if r == "net:llm":
        return "llm"
    return "cpu"


def _error_payload(exc: Exception) -> dict:
    if isinstance(exc, JobError):
        return exc.to_dict()
    return {"code": exc.__class__.__name__, "message": str(exc)}


def public_job(job):
    """对外可见的任务视图：剔除 payload（运行参数快照，历史版本可能带配置密钥）。"""
    if not isinstance(job, dict):
        return None
    return {k: v for k, v in job.items() if k != "payload"}


class JobContext:
    """传给 worker 的上下文：查取消 + 汇报进度/阶段。"""

    def __init__(self, scheduler: "JobScheduler", job: dict, cancel_event: threading.Event):
        self._sched = scheduler
        self.job = job
        self.cancel_event = cancel_event

    @property
    def job_id(self) -> str:
        return str(self.job.get("id") or "")

    @property
    def kind(self) -> str:
        return str(self.job.get("kind") or "")

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set() or self.job.get("status") == "cancelled":
            raise JobCancelled("任务已取消")

    def update(self, progress=None, stage=None) -> bool:
        """更新进度/阶段并落库、发 job.updated；任务已取消/结束时忽略。"""
        return self._sched._ctx_update(self.job, progress=progress, stage=stage)


class JobScheduler:
    def __init__(self, kinds=None, lane_quotas=None, hub=None):
        base = tuple(kinds or SCHEDULER_KINDS)
        self.kinds: tuple = base
        self.repos: dict = {k: JobRepo(k) for k in base}
        self.lane_quotas = dict(DEFAULT_LANE_QUOTAS)
        self.lane_quotas.update(lane_quotas or {})
        self.hub = hub or HUB
        self._cond = threading.Condition(threading.RLock())
        self._workers: dict = {}
        self._queue: dict = {}      # job_id -> job（queued，内存队列；与 DB queued 行同步）
        self._running: dict = {}    # job_id -> {"job", "cancel": Event, "lane", "ctx", "on_cancel", "thread"}
        self._dirty: dict = {}      # (kind, job_id) -> job（写库失败待重试）
        self._stop = threading.Event()
        self._thread = None
        self._recovered = False

    # ---------- 注册 ----------
    def register(self, kind: str, worker, *, resource: str = "cpu", priority: int = 0,
                 lane: str = "", dedupe_same_kind: bool = False, on_cancel=None) -> None:
        kind = str(kind)
        if kind not in self.repos:
            self.kinds = tuple(self.kinds) + (kind,)
            self.repos[kind] = JobRepo(kind)
        self._workers[kind] = {
            "fn": worker, "resource": str(resource or "cpu"), "priority": int(priority or 0),
            "lane": str(lane or lane_of(resource)), "dedupe_same_kind": bool(dedupe_same_kind),
            "on_cancel": on_cancel,
        }

    def has_worker(self, kind: str) -> bool:
        return bool((self._workers.get(kind) or {}).get("fn"))

    # ---------- 落库（失败进 dirty 重试） ----------
    def _save_job_locked(self, job: dict) -> bool:
        kind = str(job.get("kind") or "")
        jid = str(job.get("id") or "")
        repo = self.repos.get(kind)
        if repo is None:
            return False
        try:
            repo.upsert(job)
            self._dirty.pop((kind, jid), None)
            return True
        except Exception:
            self._dirty[(kind, jid)] = copy.deepcopy(job)
            return False

    def _flush_dirty_locked(self) -> None:
        for key, job in list(self._dirty.items()):
            kind, jid = key
            repo = self.repos.get(kind)
            if repo is None:
                self._dirty.pop(key, None)
                continue
            try:
                repo.upsert(job)
                self._dirty.pop(key, None)
            except Exception:
                pass

    # ---------- 提交 ----------
    def _active_jobs_locked(self, kind: str) -> list:
        repo = self.repos.get(kind)
        rows = repo.list() if repo is not None else []
        out = {}
        for j in rows:
            if j.get("status") in ("queued", "running"):
                out[str(j.get("id"))] = j
        for jid, j in self._queue.items():
            if j.get("kind") == kind:
                out[jid] = j
        for jid, rec in self._running.items():
            j = rec.get("job") or {}
            if j.get("kind") == kind and j.get("status") == "running":
                out[jid] = j
        return [out[k] for k in out]

    def submit(self, kind: str, payload: dict | None = None, *, resource: str | None = None,
               priority: int | None = None, parent_id: str = "", idempotency_key: str = "",
               single_flight_key: str = "", legacy_id: str = "", now=None) -> dict:
        spec = self._workers.get(kind) or {}
        if not spec or kind not in self.repos:
            raise ValueError("未注册的任务类型：%s" % kind)
        with self._cond:
            key = str(idempotency_key or "")
            sf_key = str(single_flight_key or "")
            if key or sf_key or spec.get("dedupe_same_kind"):
                for existing in self._active_jobs_locked(kind):
                    if key and str(existing.get("idempotency_key") or "") == key:
                        out = copy.deepcopy(existing); out["_deduped"] = True; return out
                    if sf_key and str(existing.get("single_flight_key") or "") == sf_key:
                        out = copy.deepcopy(existing); out["_deduped"] = True; return out
                    if spec.get("dedupe_same_kind"):
                        out = copy.deepcopy(existing); out["_deduped"] = True; return out
            res = str(resource if resource is not None else spec.get("resource") or "cpu")
            job = {
                "id": new_job_id(),
                "kind": str(kind),
                "status": "queued",
                "priority": int(priority if priority is not None else spec.get("priority") or 0),
                "resource": res,
                "lane": str(spec.get("lane") or lane_of(res)),
                "payload": json.loads(json.dumps(payload if isinstance(payload, dict) else {}, ensure_ascii=False)),
                "result": None,
                "progress": 0,
                "stage": "排队中",
                "parent_id": str(parent_id or ""),
                "attempts": 0,
                "error": None,
                "idempotency_key": key,
                "single_flight_key": sf_key,
                "created_at": int(now if now is not None else time.time()),
                "started_at": 0,
                "finished_at": 0,
            }
            if legacy_id:
                job["legacy_id"] = str(legacy_id)
            self._queue[job["id"]] = job
            self._save_job_locked(job)
            self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            self._cond.notify_all()
            return copy.deepcopy(job)

    # ---------- 取消 ----------
    def cancel(self, jid: str):
        jid = str(jid or "")
        hook = None
        with self._cond:
            job = None
            if jid in self._queue:
                job = self._queue.pop(jid)
                hook = (self._workers.get(job.get("kind")) or {}).get("on_cancel")
            elif jid in self._running:
                rec = self._running[jid]
                job = rec["job"]
                rec["cancel"].set()
                hook = rec.get("on_cancel")
            else:
                # 回落到 DB（可能刚被别的线程写完）
                found = self._find_job_locked(jid)
                if found and found.get("status") == "queued":
                    job = found
                elif found and found.get("status") == "running":
                    job = found
                    hook = (self._workers.get(job.get("kind")) or {}).get("on_cancel")
                elif not found:
                    return None
            if job is None:
                return None
            if job.get("status") not in ("queued", "running"):
                return None
            job["status"] = "cancelled"
            job["stage"] = "已取消"
            job["result"] = None
            job["finished_at"] = int(time.time())
            self._save_job_locked(job)
            self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            self._cond.notify_all()
        if callable(hook):
            try:
                hook(job)
            except Exception:
                pass
        return copy.deepcopy(job)

    # ---------- worker 上下文更新 ----------
    def _ctx_update(self, job: dict, progress=None, stage=None) -> bool:
        with self._cond:
            if job.get("status") != "running":
                return False
            changed = False
            stage_changed = False
            if progress is not None:
                try:
                    p = int(round(float(progress)))
                except (TypeError, ValueError):
                    p = None
                if p is not None:
                    p = max(0, min(99, p))
                    if p != job.get("progress"):
                        job["progress"] = p
                        changed = True
            if stage is not None and str(stage) != str(job.get("stage") or ""):
                job["stage"] = str(stage)
                changed = True
                stage_changed = True
            if not changed:
                return False
            if stage_changed:
                self._save_job_locked(job)
                self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            else:
                # 纯进度 tick：只广播给在线订阅者，不每 tick 写库/写 events 表（避免进度事件双写刷爆事件流）
                self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=False)
            return True

    def external_update(self, jid: str, progress=None, stage=None) -> bool:
        """供批处理等外部循环更新运行中任务的进度/阶段（不改变状态）。"""
        jid = str(jid or "")
        if not jid:
            return False
        with self._cond:
            rec = self._running.get(jid)
            if not rec:
                return False
            job = rec["job"]
            if job.get("status") != "running":
                return False
            changed = False
            stage_changed = False
            if progress is not None:
                try:
                    p = max(0, min(99, int(round(float(progress)))))
                except (TypeError, ValueError):
                    p = None
                if p is not None and p != job.get("progress"):
                    job["progress"] = p
                    changed = True
            if stage is not None and str(stage) != str(job.get("stage") or ""):
                job["stage"] = str(stage)
                changed = True
                stage_changed = True
            if not changed:
                return False
            if stage_changed:
                self._save_job_locked(job)
                self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            else:
                self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=False)
            return True

    # ---------- 调度循环 ----------
    def _dispatch_locked(self) -> None:
        lane_used = {lane: 0 for lane in self.lane_quotas}
        for rec in self._running.values():
            lane = rec.get("lane") or "cpu"
            lane_used[lane] = lane_used.get(lane, 0) + 1
        queued = sorted(
            [j for j in self._queue.values() if j.get("status") == "queued"],
            key=lambda j: (-int(j.get("priority") or 0), int(j.get("created_at") or 0), str(j.get("id"))),
        )
        for job in queued:
            jid = job["id"]
            spec = self._workers.get(job.get("kind"))
            if not spec or not callable(spec.get("fn")):
                continue
            lane = job.get("lane") or spec.get("lane") or lane_of(job.get("resource") or "")
            job["lane"] = lane
            quota = int(self.lane_quotas.get(lane, 1))
            if lane_used.get(lane, 0) >= quota:
                continue
            job["status"] = "running"
            job["started_at"] = int(time.time())
            job["attempts"] = int(job.get("attempts") or 0) + 1
            job["stage"] = job.get("stage") if job.get("stage") not in ("排队中", "") else "开始执行"
            self._save_job_locked(job)
            cancel_ev = threading.Event()
            ctx = JobContext(self, job, cancel_ev)
            rec = {"job": job, "cancel": cancel_ev, "lane": lane, "ctx": ctx,
                   "on_cancel": spec.get("on_cancel"), "thread": None}
            self._running[jid] = rec
            lane_used[lane] = lane_used.get(lane, 0) + 1
            self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            t = threading.Thread(target=self._run_worker, args=(job, spec["fn"], ctx),
                                 name="job-%s" % jid[-8:], daemon=True)
            rec["thread"] = t
            t.start()

    def _run_worker(self, job: dict, fn, ctx: JobContext) -> None:
        jid = job["id"]
        result = None
        err = None
        try:
            result = fn(job, ctx)
        except JobCancelled:
            err = None
        except Exception as exc:  # noqa: BLE001
            err = _error_payload(exc)
            try:
                traceback.print_exc()
            except Exception:
                pass
        with self._cond:
            rec = self._running.pop(jid, None)
            self._queue.pop(jid, None)
            cancelled = ctx.cancel_event.is_set() or job.get("status") == "cancelled"
            if cancelled:
                job["status"] = "cancelled"
                job["stage"] = "已取消"
                job["result"] = None
                job["error"] = None
            elif err is not None:
                job["status"] = "failed"
                job["stage"] = "失败"
                job["error"] = err
            else:
                job["status"] = "succeeded"
                job["stage"] = "完成"
                job["progress"] = 100
                job["error"] = None
                job["result"] = result if isinstance(result, dict) else ({"value": result} if result is not None else None)
            job["finished_at"] = int(time.time())
            self._save_job_locked(job)
            self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
            if rec and rec.get("thread") is threading.current_thread():
                pass
            self._cond.notify_all()

    def _loop(self) -> None:
        last_err_log = 0.0
        last_prune = 0.0
        while not self._stop.is_set():
            with self._cond:
                try:
                    self._flush_dirty_locked()
                    self._dispatch_locked()
                except Exception:
                    # 不能静默吞异常：调度循环一旦持续抛错（脏任务、DB 异常），所有任务都会停摆
                    now = time.time()
                    if now - last_err_log >= 5.0:
                        last_err_log = now
                        try:
                            traceback.print_exc()
                        except Exception:
                            pass
                self._cond.wait(0.15)
            now = time.time()
            if now - last_prune >= 3600.0:
                last_prune = now
                try:
                    from ..adapters.repos import state_repo
                    state_repo.event_prune()
                except Exception:
                    pass

    # ---------- 启动 / 恢复 / 停止 ----------
    def recover_stale(self) -> int:
        """把 scheduler kinds 下残留的 queued/running 置 interrupted（服务重启后调用一次）。"""
        count = 0
        now = int(time.time())
        for kind in self.kinds:
            repo = self.repos.get(kind)
            if repo is None:
                continue
            try:
                rows = repo.list()
            except Exception:
                continue
            for job in rows:
                if job.get("status") not in ("queued", "running"):
                    continue
                job["status"] = "interrupted"
                job["stage"] = "服务重启，任务已中断"
                job["finished_at"] = now
                job["error"] = {"code": "interrupted", "message": "服务重启，任务已中断"}
                try:
                    repo.upsert(job)
                except Exception:
                    pass
                self.hub.publish("job.updated", {"job": public_job(copy.deepcopy(job))}, persist=True)
                count += 1
        return count

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            if not self._recovered:
                self._recovered = True
                self.recover_stale()
            self._thread = threading.Thread(target=self._loop, name="job-scheduler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
            t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    # ---------- 查询 ----------
    def _find_job_locked(self, jid: str):
        if jid in self._running:
            return self._running[jid]["job"]
        if jid in self._queue:
            return self._queue[jid]
        for (kind, k_jid), job in self._dirty.items():
            if k_jid == jid:
                return job
        for kind in self.kinds:
            repo = self.repos.get(kind)
            if repo is None:
                continue
            try:
                job = repo.get(jid)
            except Exception:
                job = None
            if job is not None:
                return job
        return None

    def get_job(self, jid: str):
        with self._cond:
            job = self._find_job_locked(str(jid or ""))
            return copy.deepcopy(job) if job is not None else None

    def list_jobs(self, active_only: bool = False, limit: int = 100, kind: str = "") -> list:
        merged = {}
        only_kind = str(kind or "")
        for kind in ([only_kind] if only_kind else self.kinds):
            repo = self.repos.get(kind)
            if repo is None:
                continue
            try:
                for j in repo.list():
                    if j.get("id"):
                        merged[str(j["id"])] = j
            except Exception:
                continue
        for (_, jid), job in self._dirty.items():
            merged[jid] = copy.deepcopy(job)
        for jid, job in self._queue.items():
            merged[jid] = copy.deepcopy(job)
        for jid, rec in self._running.items():
            merged[jid] = copy.deepcopy(rec["job"])
        out = list(merged.values())
        if only_kind:
            out = [j for j in out if str(j.get("kind") or "") == only_kind]
        if active_only:
            out = [j for j in out if j.get("status") in ("queued", "running")]
        out.sort(key=lambda j: (int(j.get("created_at") or 0), str(j.get("id") or "")), reverse=True)
        try:
            limit = max(1, min(1000, int(limit or 100)))
        except (TypeError, ValueError):
            limit = 100
        return out[:limit]

    def stats(self) -> dict:
        with self._cond:
            lanes = {}
            for rec in self._running.values():
                lane = rec.get("lane") or "cpu"
                lanes[lane] = lanes.get(lane, 0) + 1
            queued = sum(1 for j in self._queue.values() if j.get("status") == "queued")
            running = [{"id": jid, "kind": rec["job"].get("kind"), "lane": rec.get("lane"),
                        "stage": rec["job"].get("stage"), "progress": rec["job"].get("progress")}
                       for jid, rec in self._running.items()]
            return {
                "workers": sorted(self._workers.keys()),
                "queued": queued,
                "running": running,
                "lanes": {lane: {"used": lanes.get(lane, 0), "quota": int(q)}
                          for lane, q in self.lane_quotas.items()},
                "dirty": len(self._dirty),
                "subscribers": self.hub.subscriber_count(),
            }


#: 全局调度器（main() 里 start；测试用独立实例）
SCHEDULER = JobScheduler()