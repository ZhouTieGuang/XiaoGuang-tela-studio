"""P3 运行时测试：EventHub / JobScheduler / GpuArbiter / clip_qc / legacy 调度接入。"""
import os
import shutil
import subprocess
import threading
import time

import pytest


def _wait_until(pred, timeout=5.0, interval=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(interval)
    return bool(pred())


@pytest.fixture
def env(tmp_path):
    from studio.core import config as core_config
    from studio.core import db, paths

    ws = tmp_path / "ws"
    layout = core_config.apply_layout({"paths": {
        "workspace": str(ws),
        "import_dir": str(ws / "import"),
        "drafts": str(ws / "drafts"),
        "backups": str(ws / "backups"),
        "logs": str(ws / "logs"),
    }})
    paths.bootstrap_dirs(layout=layout)
    db.reset_cache()
    try:
        yield layout
    finally:
        core_config.apply_layout({})
        db.reset_cache()


def test_eventhub_publish_replay_and_last_id(env):
    from studio.runtime.events import EventHub, CLOSED

    hub = EventHub()
    sub_live = hub.open_subscription(None)
    e1 = hub.publish("demo.one", {"n": 1})
    e2 = hub.publish("demo.two", {"n": 2})
    assert e1["id"] > 0 and e2["id"] > e1["id"]
    got = sub_live.next_event(timeout=1)
    assert got["type"] == "demo.one" and got["data"]["n"] == 1
    sub_live.close()

    # 全量回放（last_id=0）
    sub_all = hub.open_subscription(0)
    r1 = sub_all.next_event(timeout=1)
    r2 = sub_all.next_event(timeout=1)
    assert [r1["id"], r2["id"]] == [e1["id"], e2["id"]]
    # 回放结束后继续接实时
    e3 = hub.publish("demo.three", {"n": 3})
    r3 = sub_all.next_event(timeout=1)
    assert r3["id"] == e3["id"] and r3["type"] == "demo.three"
    sub_all.close()

    # 断点续传（Last-Event-ID=e1）：只补 e2 之后的新事件
    sub_resume = hub.open_subscription(e1["id"])
    r = sub_resume.next_event(timeout=1)
    assert r["id"] == e2["id"]
    r = sub_resume.next_event(timeout=1)
    assert r["id"] == e3["id"]
    assert sub_resume.next_event(timeout=0.1) is None
    hub.close_all()
    assert sub_resume.next_event(timeout=1) is CLOSED


def test_scheduler_lane_serialization_and_dedupe_cancel(env):
    from studio.runtime.events import EventHub
    from studio.runtime.scheduler import JobContext, JobScheduler, JobCancelled

    hub = EventHub()
    sched = JobScheduler(kinds=("t.gpu", "t.cpu"), lane_quotas={"gpu": 1, "ffmpeg": 1, "llm": 2, "cpu": 4}, hub=hub)
    active = {"now": 0, "max": 0, "events": []}
    lock = threading.Lock()
    gate = threading.Event()
    started = threading.Event()

    def worker(job, ctx: JobContext):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            active["events"].append(job["payload"].get("name"))
        started.set()
        ctx.update(progress=30, stage="working")
        # 协作式取消：等 gate 或取消
        deadline = time.time() + 5
        while not gate.is_set() and time.time() < deadline:
            ctx.check_cancelled()
            time.sleep(0.02)
        ctx.check_cancelled()
        with lock:
            active["now"] -= 1
        return {"name": job["payload"].get("name")}

    sched.register("t.gpu", worker, resource="gpu:test", priority=10)
    sched.start()
    try:
        j1 = sched.submit("t.gpu", {"name": "a"}, resource="gpu:test")
        assert started.wait(2.0)
        j2 = sched.submit("t.gpu", {"name": "b"}, resource="gpu:test")
        assert _wait_until(lambda: sched.get_job(j2["id"])["status"] == "queued")
        assert sched.get_job(j1["id"])["status"] == "running"
        assert active["max"] == 1
        gate.set()
        assert _wait_until(lambda: sched.get_job(j1["id"])["status"] == "succeeded")
        assert _wait_until(lambda: sched.get_job(j2["id"])["status"] == "succeeded")
        assert active["max"] == 1
        assert sched.get_job(j1["id"])["progress"] == 100
        assert sched.get_job(j1["id"])["result"] == {"name": "a"}

        # 单飞：同 kind 有 active 任务时 submit 直接返回已有任务
        sched.register("t.single", lambda job, ctx: {"ok": 1}, resource="cpu:test",
                       priority=5, dedupe_same_kind=True)
        blocked = threading.Event()
        run_gate = threading.Event()

        def blocking(job, ctx):
            blocked.set()
            while not run_gate.is_set():
                ctx.check_cancelled()
                time.sleep(0.02)
            return {"ok": 1}

        sched.register("t.single", blocking, resource="cpu:test", priority=5, dedupe_same_kind=True)
        a = sched.submit("t.single", {})
        assert blocked.wait(2.0)
        b = sched.submit("t.single", {})
        assert b.get("_deduped") is True and b["id"] == a["id"]
        # 取消 running：立即 cancelled + cancel_event + 钩子
        hook_calls = []
        sched.register("t.single", blocking, resource="cpu:test", priority=5, dedupe_same_kind=True,
                       on_cancel=lambda job: hook_calls.append(job["id"]))
        got = sched.cancel(a["id"])
        assert got["status"] == "cancelled"
        assert hook_calls == [a["id"]]
        assert _wait_until(lambda: a["id"] not in sched._running)
        final = sched.get_job(a["id"])
        assert final["status"] == "cancelled" and final["result"] is None

        # 取消 queued：直接 cancelled，钩子同样触发；不占车道
        lane_gate = threading.Event()
        lane_started = threading.Event()

        def lane_worker(job, ctx):
            lane_started.set()
            while not lane_gate.is_set():
                ctx.check_cancelled()
                time.sleep(0.02)
            return {}

        sched.register("t.ff", lane_worker, resource="cpu:ffmpeg")
        f1 = sched.submit("t.ff", {})
        assert lane_started.wait(2.0)
        q_hooks = []
        sched.register("t.ff", lane_worker, resource="cpu:ffmpeg", on_cancel=lambda job: q_hooks.append(job["id"]))
        f2 = sched.submit("t.ff", {})
        # 注意：注册会覆盖 worker 但不会替换已运行线程；f2 在 ffmpeg 车道排队
        assert _wait_until(lambda: sched.get_job(f2["id"])["status"] == "queued")
        c = sched.cancel(f2["id"])
        assert c["status"] == "cancelled"
        assert q_hooks == [f2["id"]]
        lane_gate.set()
        assert _wait_until(lambda: sched.get_job(f1["id"])["status"] == "succeeded")

        # 写库失败：进 dirty 队列，下一 tick 重试落库，不丢任务
        flaky = {"fail": True}
        repo = sched.repos["t.cpu"]
        orig_upsert = repo.upsert

        def flaky_upsert(job):
            if flaky["fail"]:
                raise RuntimeError("db busy")
            return orig_upsert(job)

        repo.upsert = flaky_upsert
        sched.register("t.cpu", lambda job, ctx: {"done": job["payload"].get("v")}, resource="cpu:test")
        d = sched.submit("t.cpu", {"v": 7})
        assert d["id"] in sched._queue
        assert len(sched._dirty) >= 1
        flaky["fail"] = False
        assert _wait_until(lambda: sched.get_job(d["id"])["status"] == "succeeded")
        row = repo.get(d["id"])
        assert row["status"] == "succeeded" and row["result"] == {"done": 7}

        # 事件里包含 job.updated
        assert _wait_until(lambda: any(e.get("type") == "job.updated" for e in _hub_events(hub)))
    finally:
        sched.stop()


def _hub_events(hub):
    from studio.adapters.repos import state_repo
    return state_repo.events_after(0, 500)


def test_scheduler_recover_stale_marks_interrupted(env):
    from studio.adapters.repos import job_repo
    from studio.runtime.events import EventHub
    from studio.runtime.scheduler import JobScheduler

    repo = job_repo.JobRepo("t.recover")
    repo.upsert({"id": "job_q", "kind": "t.recover", "status": "queued", "created_at": 1})
    repo.upsert({"id": "job_r", "kind": "t.recover", "status": "running", "created_at": 2})
    repo.upsert({"id": "job_done", "kind": "t.recover", "status": "succeeded", "created_at": 3})

    sched = JobScheduler(kinds=("t.recover",), hub=EventHub())
    n = sched.recover_stale()
    assert n == 2
    q = repo.get("job_q")
    r = repo.get("job_r")
    assert q["status"] == "interrupted" and q["error"]["code"] == "interrupted"
    assert r["status"] == "interrupted"
    assert repo.get("job_done")["status"] == "succeeded"
    # start() 只恢复一次；再次 recover 不会重复计数
    assert sched.recover_stale() == 0


def test_gpu_arbiter_exclusive_and_cancel_waiting(env):
    from studio.runtime.events import EventHub
    from studio.runtime.gpu import GpuArbiter
    from studio.runtime.scheduler import JobLeaseCancelled

    arb = GpuArbiter(hub=EventHub())
    hold = threading.Event()
    entered = threading.Event()
    order = []

    def holder():
        with arb.lease("gpu:tela:image", holder="h1"):
            order.append("h1")
            entered.set()
            while not hold.is_set():
                time.sleep(0.02)

    t1 = threading.Thread(target=holder)
    t1.start()
    assert entered.wait(2.0)
    assert arb.status()["busy"] is True

    cancel_ev = threading.Event()
    err = {}

    def waiter():
        try:
            with arb.lease("gpu:tela:video", holder="h2", cancel_event=cancel_ev):
                order.append("h2")
        except Exception as exc:  # noqa: BLE001
            err["exc"] = exc

    t2 = threading.Thread(target=waiter)
    t2.start()
    assert _wait_until(lambda: arb.status()["waiters"] == 1)
    cancel_ev.set()
    t2.join(timeout=2.0)
    assert isinstance(err.get("exc"), JobLeaseCancelled)

    # 另一个等待者拿到租约后才进入
    got_h3 = threading.Event()

    def waiter3():
        with arb.lease("gpu:tela:video", holder="h3"):
            order.append("h3")
            got_h3.set()

    t3 = threading.Thread(target=waiter3)
    t3.start()
    assert _wait_until(lambda: arb.status()["waiters"] == 1)
    assert "h3" not in order
    hold.set()
    t1.join(timeout=2.0)
    assert got_h3.wait(2.0)
    t3.join(timeout=2.0)
    assert order == ["h1", "h3"]
    assert arb.status()["busy"] is False
    assert arb.status()["acquired"] == 2  # h1 + h3；h2 等待阶段被取消，不算拿到租约
    arb.reset()


def _ffmpeg_or_skip():
    ff = shutil.which("ffmpeg") or os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe")
    if not ff or not os.path.isfile(ff):
        pytest.skip("ffmpeg not available")
    return ff


def _make_clip(ff, out, source, duration=2):
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", "%s:duration=%s" % (source, duration),
           "-pix_fmt", "yuv420p", "-r", "12", out]
    if source.startswith("color="):
        cmd = [ff, "-y", "-hide_banner", "-loglevel", "error",
               "-f", "lavfi", "-i", "%s:d=%s" % (source, duration),
               "-pix_fmt", "yuv420p", "-r", "12", out]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    if r.returncode != 0 or not os.path.isfile(out):
        pytest.skip("ffmpeg cannot generate test clip: %s" % (r.stderr or b"")[:200])


def test_clip_qc_good_black_static_drift_unreadable(tmp_path):
    from studio.runtime import clip_qc

    ff = _ffmpeg_or_skip()
    good = str(tmp_path / "good.mp4")
    black = str(tmp_path / "black.mp4")
    blue = str(tmp_path / "blue.mp4")
    _make_clip(ff, good, "testsrc=size=160x90:rate=12")
    _make_clip(ff, black, "color=c=black:s=160x90:r=12")
    _make_clip(ff, blue, "color=c=blue:s=160x90:r=12")

    r_good = clip_qc.analyze_clip({}, good, expected_duration=2.0, ffmpeg=ff)
    assert r_good["status"] == "ok", r_good
    assert r_good["defects"] == []
    assert r_good["metrics"]["width"] == 160 and r_good["metrics"]["height"] == 90

    r_black = clip_qc.analyze_clip({}, black, ffmpeg=ff)
    assert r_black["status"] == "defect"
    assert "black" in [d["code"] for d in r_black["defects"]]

    r_blue = clip_qc.analyze_clip({}, blue, ffmpeg=ff)
    assert r_blue["status"] == "defect"
    assert "static" in [d["code"] for d in r_blue["defects"]]

    r_drift = clip_qc.analyze_clip({}, good, expected_duration=4.0, ffmpeg=ff)
    assert r_drift["status"] == "defect"
    assert "duration_drift" in [d["code"] for d in r_drift["defects"]]

    r_missing = clip_qc.analyze_clip({}, str(tmp_path / "nope.mp4"), ffmpeg=ff)
    assert r_missing["status"] == "unreadable"
    assert r_missing["defects"][0]["code"] == "unreadable"
    r_empty = clip_qc.analyze_clip({}, "", ffmpeg=ff)
    assert r_empty["status"] == "unreadable"

    ad = tmp_path / "archive"
    ad.mkdir()
    shutil.copy(good, str(ad / "vid_good.mp4"))
    shutil.copy(black, str(ad / "vid_black.mp4"))
    summary = clip_qc.qc_plan({"ffmpeg": ff}, [
        {"shot": "S01-1", "vid": "vid_good", "duration": 2.0},
        {"shot": "S01-2", "vid": "vid_black"},
    ], str(ad))
    assert summary["checked"] == 2 and summary["ok"] == 1
    assert len(summary["bad"]) == 1
    bad = summary["bad"][0]
    assert bad["shot"] == "S01-2" and bad["vid"] == "vid_black"
    assert "black" in bad["defects"]
    assert summary["shots"]["S01-1"]["status"] == "ok"


def test_runtime_wiring_and_batch_event(env):
    from studio.adapters.repos import state_repo
    from studio.runtime import workers as runtime_workers
    from studio.runtime.scheduler import SCHEDULER
    from studio.services import batch as batch_service

    runtime_workers.ensure_registered()
    batch_service.ensure_batch_workers()
    for kind in ("image.generate", "compose.run", "batch.asset_image", "batch.shot_video"):
        assert SCHEDULER.has_worker(kind), kind

    # 取消钩子联动批量取消事件
    batch_service._BATCH_CANCEL.clear()
    batch_service._batch_cancel_hook({"kind": "batch.asset_image"})
    assert batch_service._BATCH_CANCEL.is_set()
    batch_service._BATCH_CANCEL.clear()

    # _batch_write 同步缓存 + 发 batch.updated 事件（状态/进度桶变化时）
    batch_service._BATCH_EVENT_SIG["sig"] = None
    data = {"status": "running", "total": 1, "doneCount": 0, "failedCount": 0, "skippedCount": 0,
            "current": "a1", "error": "", "items": [{"key": "a1", "progress": 10}]}
    batch_service._batch_write(data)
    assert batch_service.batch_snapshot()["status"] == "running"
    events = state_repo.events_after(0, 500)
    assert any(e["type"] == "batch.updated" for e in events)
    n0 = len([e for e in events if e["type"] == "batch.updated"])
    # 同签名不重复写事件
    batch_service._batch_write(dict(data))
    events2 = state_repo.events_after(0, 500)
    assert len([e for e in events2 if e["type"] == "batch.updated"]) == n0