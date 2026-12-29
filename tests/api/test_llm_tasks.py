# -*- coding: utf-8 -*-
"""后端托管 LLM 任务：流式思考透传、快照、去重、取消。"""
import threading
import time

from studio.domain.storyboard.templates import MOCK_OUTLINE_TEXT
from studio.services import generation, llm_tasks


def _wait(pred, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_outline_task_streams_reasoning_and_snapshot(api_env, monkeypatch):
    from studio.services import story as story_service
    proj = story_service.create_project("任务测试", "赤壁", "电影感", "16:9")
    pid = proj["id"]
    gate = threading.Event()

    def fake_llm(cfg, messages, temperature=0.4, max_tokens=65536, effort=None, json_mode=False):
        yield {"reasoning": "先分析主题"}
        yield {"reasoning": "，再列场次"}
        gate.wait(3.0)
        yield {"delta": MOCK_OUTLINE_TEXT}

    monkeypatch.setattr(generation, "llm_stream_events", fake_llm)
    monkeypatch.setattr(generation, "llm_cfg", lambda cfg: {"provider": "custom_fake", "model": "m", "reasoning_effort": "low"})
    llm_tasks.reset_for_tests()
    try:
        task = llm_tasks.start_outline(api_env, pid, "赤壁", {"style": ""})
        tid = task["id"]
        assert task["status"] == "running"

        # 等服务线程收到两段思考
        assert _wait(lambda: llm_tasks.get_task(tid)["reasoning"] == "先分析主题，再列场次")
        # 同范围重复启动 → 复用运行中任务
        again = llm_tasks.start_outline(api_env, pid, "赤壁", {"style": ""})
        assert again["id"] == tid and again.get("deduped") is True

        events = []
        it = llm_tasks.stream_events(tid)
        first = next(it)  # snapshot：已累积 reasoning，正文尚空
        assert first["type"] == "snapshot"
        assert first["task"]["reasoning"] == "先分析主题，再列场次"
        assert first["task"]["text"] == ""
        assert first["task"]["status"] == "running"
        gate.set()
        for ev in it:
            events.append(ev)
        assert any(e.get("type") == "delta" for e in events)
        final = [e for e in events if e.get("type") == "done"]
        assert final and final[0]["result"]["outline"]
        snap = llm_tasks.get_task(tid)
        assert snap["status"] == "done" and snap["reasoning"] == "先分析主题，再列场次"
        assert snap["result"]["scenes"]
    finally:
        gate.set()
        llm_tasks.reset_for_tests()


def test_task_cancel_and_404_stream():
    llm_tasks.reset_for_tests()
    task = llm_tasks.LlmTask("llm_x", "outline", "p1")
    from studio.services import llm_tasks as svc
    with svc._LOCK:
        svc._TASKS[task.id] = task
    try:
        res = llm_tasks.cancel_task("llm_x")
        assert res["status"] == "cancelled"
        evs = list(llm_tasks.stream_events("llm_x"))
        assert len(evs) == 1 and evs[0]["type"] == "snapshot" and evs[0]["task"]["status"] == "cancelled"
        assert list(llm_tasks.stream_events("missing")) == []
        assert llm_tasks.get_task("missing") is None
    finally:
        llm_tasks.reset_for_tests()


def test_llm_tasks_api_smoke(api_env, client, monkeypatch):
    def fake_llm(cfg, messages, temperature=0.4, max_tokens=65536, effort=None, json_mode=False):
        yield {"reasoning": "思考中"}
        yield {"delta": MOCK_OUTLINE_TEXT}

    monkeypatch.setattr(generation, "llm_stream_events", fake_llm)
    monkeypatch.setattr(generation, "llm_cfg", lambda cfg: {"provider": "custom_fake", "model": "m", "reasoning_effort": "low"})
    llm_tasks.reset_for_tests()
    try:
        r = client.post("/api/v1/projects", json={"name": "任务测试", "theme": "赤壁", "style": "电影感", "aspect": "16:9"})
        assert r.status_code == 201, r.text
        pid = r.json()["project"]["id"]
        r = client.post(f"/api/v1/projects/{pid}/outline:start", json={"theme": "赤壁", "style": ""})
        assert r.status_code == 200, r.text
        tid = r.json()["task"]["id"]
        with client.stream("GET", f"/api/v1/llm-tasks/{tid}/stream") as sr:
            assert sr.status_code == 200
            assert "no-store" in (sr.headers.get("cache-control") or "")
            body = "".join(sr.iter_text())
        assert '"type": "snapshot"' in body or '"type":"snapshot"' in body
        assert '"type": "done"' in body or '"type":"done"' in body
        r = client.get(f"/api/v1/projects/{pid}/llm-tasks")
        assert r.status_code == 200 and r.json()["tasks"]
        r = client.get("/api/v1/llm-tasks/llm_missing/stream")
        assert r.status_code == 404
    finally:
        llm_tasks.reset_for_tests()