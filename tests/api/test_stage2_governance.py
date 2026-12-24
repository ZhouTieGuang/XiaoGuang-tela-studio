"""阶段 2 治理：事件保留策略、配置原子并发写、绑定路由 typed error、SSE 非阻塞取事件。"""
import json
import threading
from pathlib import Path

from studio.adapters.repos import state_repo
from studio.api import context
from studio.core import config as core_config


def test_event_prune_keeps_recent_window(api_env):
    for i in range(130):
        state_repo.event_append("test.tick", {"i": i})
    deleted = state_repo.event_prune(keep_last=100, max_age_days=14)
    assert deleted == 30
    tail = state_repo.events_tail(500)
    assert len(tail) == 100
    assert tail[-1]["payload"]["i"] == 129
    assert tail[0]["payload"]["i"] == 30


def test_save_config_concurrent_writes_no_tmp_left(api_env):
    cfg = context.cfg()
    errors = []

    def _write(n: int):
        try:
            data = dict(cfg)
            data["concurrent_marker"] = "w%d" % n
            core_config.save_config(data)
        except Exception as exc:  # pragma: no cover - 失败时由断言汇总
            errors.append(exc)

    threads = [threading.Thread(target=_write, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert errors == []
    saved = json.loads(Path(core_config.CONFIG_PATH).read_text(encoding="utf-8"))
    assert saved["concurrent_marker"].startswith("w")
    leftovers = list(Path(core_config.CONFIG_DIR).glob("*.tmp"))
    assert leftovers == []


def test_bind_routes_return_typed_error_codes(client):
    r = client.post("/api/v1/projects", json={"name": "阶段2绑定"})
    assert r.status_code == 201, r.text
    pid = r.json()["active"]

    r = client.post(f"/api/v1/projects/{pid}/assets/C99/bind", json={"iid": "img-none"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "image_not_found"

    r = client.post(f"/api/v1/projects/{pid}/shots/SH01/bind", json={"vid": ""})
    assert r.status_code == 400 and r.json()["error"]["code"] == "bad_request"
    r = client.post(f"/api/v1/projects/{pid}/shots/SH01/bind", json={"vid": "no-such-vid"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "archive_not_found"


def test_subscription_next_event_nowait(api_env):
    from studio.runtime.events import HUB
    sub = HUB.open_subscription(None)
    try:
        assert sub.next_event_nowait() is None
        HUB.publish("probe.event", {"n": 1}, persist=False)
        ev = sub.next_event_nowait()
        assert ev and ev["type"] == "probe.event" and ev["data"]["n"] == 1
        assert sub.next_event_nowait() is None
    finally:
        sub.close()