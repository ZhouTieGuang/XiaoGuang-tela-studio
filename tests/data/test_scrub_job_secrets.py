# -*- coding: utf-8 -*-
"""studio.tools.scrub_job_secrets：历史任务/事件里的配置密钥清理。"""
import json
import os
import sqlite3


def _seed(path):
    from studio.core import db
    db.ensure_db(str(path))
    conn = sqlite3.connect(str(path))
    leaked_job = {
        "id": "job_1", "kind": "compose.run", "status": "succeeded",
        "payload": {"project": "p1", "scope": "all", "cfg": {
            "paths": {"workspace": "w"}, "archive_dir": "a",
            "api_key": "up-secret", "lan_token": "lan-secret",
            "llm": {"provider": "sensenova", "api_key": "llm-secret", "base_url": "http://x"},
        }},
    }
    legacy_job = {"id": "vid_1", "kind": "video", "status": "completed"}
    with conn:
        conn.execute("INSERT INTO jobs(kind, id, position, status, data, updated_at) VALUES(?,?,?,?,?,?)",
                     ("compose.run", "job_1", 0, "succeeded", json.dumps(leaked_job, ensure_ascii=False), 1))
        conn.execute("INSERT INTO jobs(kind, id, position, status, data, updated_at) VALUES(?,?,?,?,?,?)",
                     ("video", "vid_1", 0, "completed", json.dumps(legacy_job, ensure_ascii=False), 1))
        conn.execute("INSERT INTO events(at, type, payload) VALUES(?,?,?)",
                     (1.0, "job.updated", json.dumps({"job": leaked_job}, ensure_ascii=False)))
        conn.execute("INSERT INTO events(at, type, payload) VALUES(?,?,?)",
                     (2.0, "batch.updated", json.dumps({"batch": {"status": "done"}}, ensure_ascii=False)))
    conn.close()
    return leaked_job


def test_scrub_database_removes_secrets_and_keeps_runtime_keys(tmp_path):
    from studio.tools.scrub_job_secrets import scrub_database

    db_file = tmp_path / "studio.db"
    _seed(db_file)

    # dry-run 不改库
    stats = scrub_database(str(db_file), apply=False)
    assert stats["jobs_changed"] == 1 and stats["events_changed"] == 1
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT data FROM jobs WHERE kind='compose.run'").fetchone()
    assert "api_key" in row[0]
    conn.close()

    stats = scrub_database(str(db_file), apply=True)
    assert stats["jobs_changed"] == 1 and stats["events_changed"] == 1
    assert stats["backup"] and os.path.isfile(stats["backup"])

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    job_data = json.loads(conn.execute("SELECT data FROM jobs WHERE kind='compose.run'").fetchone()["data"])
    cfg = job_data["payload"]["cfg"]
    assert cfg == {"paths": {"workspace": "w"}, "archive_dir": "a"}
    assert job_data["payload"]["project"] == "p1"
    legacy = json.loads(conn.execute("SELECT data FROM jobs WHERE kind='video'").fetchone()["data"])
    assert legacy == {"id": "vid_1", "kind": "video", "status": "completed"}

    events = conn.execute("SELECT id, type, payload FROM events ORDER BY id").fetchall()
    ev_job = json.loads(events[0]["payload"])["job"]
    assert "payload" not in ev_job and ev_job["id"] == "job_1"
    assert "secret" not in json.dumps(ev_job, ensure_ascii=False)
    assert json.loads(events[1]["payload"]) == {"batch": {"status": "done"}}
    conn.close()

    # 幂等：再扫一遍没有变化
    stats2 = scrub_database(str(db_file), apply=True)
    assert stats2["jobs_changed"] == 0 and stats2["events_changed"] == 0