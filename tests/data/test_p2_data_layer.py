"""P2 数据层测试：studio.db（PERSIST）、ProjectRepo(revision CAS + 保存语义)、MediaRepo、JobRepo。"""
import base64
import json
import os
import sqlite3
import threading

import pytest

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.fixture
def env(tmp_path):
    """把 RT 布局切到临时目录（独立 studio.db / projects / media），测试后恢复默认布局。"""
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


def test_sqlite_init_persist_and_schema(env):
    from studio.core import db
    from studio.core.runtime import RT

    path = db.ensure_db()
    assert path == str(RT.db_path)
    assert path.endswith(os.path.join("ws", "studio.db"))
    assert os.path.isfile(path)
    conn = sqlite3.connect(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == db.SCHEMA_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"jobs", "events", "media", "kv"} <= tables
    finally:
        conn.close()
    # journal_mode=PERSIST 是每连接生效设置（只有 WAL 会写进库头），所以经 db.connect() 建立的连接必须重申
    with db.connect() as c:
        assert str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "persist"
        assert int(c.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000


def test_project_save_semantics_and_revision_cas(env):
    from studio.adapters.repos import project_repo
    from studio.services import story

    proj = story.create_project("测试项目", "三国", "", "9:16")
    pid = proj["id"]
    disk = json.loads(open(story._project_path(pid), encoding="utf-8").read())
    assert disk["schema_version"] == 1
    assert disk["revision"] == 1

    # 键存在即采用（空串表示清空）；没出现的键继承旧值
    saved = story.save_project_patch(pid, {"name": "改名", "outline": "第一场"}, base_revision=1)
    assert saved["name"] == "改名" and saved["outline"] == "第一场" and saved["theme"] == "三国"
    assert saved["aspect"] == "9:16" and saved["revision"] == 2
    saved = story.save_project_patch(pid, {"theme": ""}, base_revision=2)
    assert saved["theme"] == "" and saved["name"] == "改名" and saved["revision"] == 3

    # 服务端内部写（带产物字段 validation）→ 客户端 patch 不能覆盖产物字段
    cur = story.load_story_project(pid)
    cur["scenes"] = [{"id": "S01", "title": "旧标题", "validation": {"ok": True, "issues": []}}]
    story.save_story_project(cur, pid, base_revision=cur["revision"])
    saved = story.save_project_patch(pid, {
        "scenes": [
            {"id": "S01", "title": "新标题", "validation": {"hacked": True}},
            {"id": "S02", "title": "新场", "validation": {"hacked": True}},
        ],
        "id": "hack", "schema_version": 77, "revision": 99, "created_at": 1, "updated_at": 2,
    }, base_revision=4)
    assert saved["id"] == pid and saved["schema_version"] == 1 and saved["revision"] == 5
    assert saved["created_at"] == proj["created_at"]
    s1, s2 = saved["scenes"]
    assert s1["title"] == "新标题" and s1["validation"] == {"ok": True, "issues": []}
    assert "validation" not in s2

    # 过期 base_revision → 409 语义（RevisionConflict 是 RuntimeError 子类）
    with pytest.raises(project_repo.RevisionConflict) as ei:
        story.save_project_patch(pid, {"title": "不该成功"}, base_revision=1)
    assert ei.value.current_revision == 5
    assert isinstance(ei.value, RuntimeError)
    assert story.load_story_project(pid)["title"] == ""

    # 不合法的 JSON 结构 → SchemaError(ValueError)
    from studio.domain.schemas import SchemaError
    with pytest.raises(SchemaError):
        story.save_project_patch(pid, {"scenes": "not-a-list"})


def test_concurrent_same_base_revision_one_conflicts(env):
    from studio.adapters.repos import project_repo
    from studio.services import story

    proj = story.create_project("并发测试")
    pid = proj["id"]
    base = proj["revision"]
    barrier = threading.Barrier(2)
    results = []

    def worker(i):
        barrier.wait()
        try:
            project_repo.save_patch(pid, {"theme": "t%d" % i}, base_revision=base)
            results.append("ok")
        except project_repo.RevisionConflict:
            results.append("conflict")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["conflict", "ok"]
    assert story.load_story_project(pid)["revision"] == base + 1


def test_media_repo_image_index_and_reference_guard(env):
    from studio.adapters.repos import media_repo
    from studio.services import image_store, story

    cfg = {"archive_dir": ""}
    iid = "img_testp2a"
    data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")
    image_store.image_save(cfg, {"id": iid, "prompt": "测试图", "data": data_url})
    png = image_store.image_paths(cfg, iid)[0]
    rec = media_repo.get(iid)
    assert rec is not None and rec["kind"] == "image" and rec["path"] == png
    assert len(rec["sha256"]) == 64
    assert rec["origin"]["prompt_text"] == "测试图"
    assert os.path.isfile(png)

    proj = story.create_project("媒体引用")
    pid = proj["id"]
    p = story.load_story_project(pid)
    p["assets"] = {"characters": [{"code": "C01", "name": "角色", "images": [iid], "picked": iid}]}
    story.save_story_project(p, pid, base_revision=p["revision"])

    ok, err = image_store.delete_image(cfg, iid)
    assert ok is False and "引用" in err
    assert os.path.isfile(png)
    assert media_repo.get(iid)["deleted_at"] is None

    p = story.load_story_project(pid)
    p["assets"]["characters"][0]["images"] = []
    p["assets"]["characters"][0]["picked"] = ""
    story.save_story_project(p, pid, base_revision=p["revision"])
    ok, err = image_store.delete_image(cfg, iid)
    assert ok is True and err == ""
    assert not os.path.isfile(png)
    assert media_repo.get(iid)["deleted_at"] is not None
    assert media_repo.list_media(kind="image") == []


def test_jobs_repo_sqlite_persist_merge_and_patch(env):
    from studio.adapters.repos import state_repo
    from studio.adapters.repos.job_repo import IMAGE_JOBS
    from studio.services import jobs_store

    assert jobs_store.jobs_load() == {"jobs": [], "updated_at": None}
    jobs_store.jobs_upsert({"id": "job_old", "status": "completed", "progress": 100, "prompt": "a"})
    jobs_store.jobs_upsert({"id": "job_new", "status": "queued", "progress": 0, "prompt": "b"})
    jobs = jobs_store.jobs_load()["jobs"]
    assert [j["id"] for j in jobs] == ["job_new", "job_old"]  # 新任务插到最前

    # 浏览器只登记服务端没有的任务：已有任务不覆盖，新任务追加到末尾
    res = jobs_store.jobs_merge_client({"jobs": [
        {"id": "job_old", "status": "failed", "prompt": "hack"},
        {"id": "job_client", "status": "completed", "createdAt": 1},
    ]})
    assert res["_added"] == 1
    got = {j["id"]: j for j in res["jobs"]}
    assert got["job_old"]["status"] == "completed" and got["job_old"]["prompt"] == "a"
    assert res["jobs"][-1]["id"] == "job_client"

    # 进度单调钳制：完成才允许 100
    assert jobs_store.jobs_patch_locked("job_new", {"progress": 40}) is True
    jobs_store.jobs_patch_locked("job_new", {"progress": 10})
    assert jobs_store.jobs_load()["jobs"][0]["progress"] == 40
    jobs_store.jobs_patch_locked("job_new", {"status": "completed", "progress": 10})
    assert jobs_store.jobs_load()["jobs"][0]["progress"] == 100
    assert jobs_store.jobs_patch_locked("missing_job", {"progress": 1}) is False

    # 同表不同 kind 互不干扰
    IMAGE_JOBS.replace_all([{"id": "gi_1", "kind": "image", "status": "running", "progress": 5}])
    IMAGE_JOBS.upsert({"id": "gi_1", "kind": "image", "status": "done", "progress": 100})
    assert [j["id"] for j in IMAGE_JOBS.list()] == ["gi_1"]
    assert IMAGE_JOBS.list()[0]["status"] == "done"
    assert "job_new" not in [j["id"] for j in IMAGE_JOBS.list()]

    # kv 单文档（batch）与事件表
    state_repo.doc_set("batch", {"status": "running", "total": 2})
    assert state_repo.doc_get("batch") == {"status": "running", "total": 2}
    eid = state_repo.event_append("job.updated", {"id": "job_new"})
    tail = state_repo.events_tail(10)
    assert tail[-1]["id"] == eid and tail[-1]["type"] == "job.updated"
    assert tail[-1]["payload"]["id"] == "job_new"


def test_image_jobs_projected_from_scheduler_only(env):
    from studio.adapters.repos.job_repo import IMAGE_JOBS
    from studio.services import image_gen

    # 统一 Job 后列表只看调度器（kind=image.generate）：legacy gen_jobs 表里的历史行不再作为任务来源
    IMAGE_JOBS.replace_all([{"id": "gi_run", "kind": "image", "status": "running", "progress": 30}])
    assert all(j.get("id") != "gi_run" for j in image_gen.gen_jobs_public())
    # 服务重启被中断的调度任务 → 投影为 failed 且带明确提示
    job = {"id": "job_restart", "kind": "image.generate", "status": "interrupted", "progress": 30,
           "payload": {"legacy_id": "gi_x", "owner": {"type": "gen"}, "prompt": "p",
                       "size": "1024x1024", "provider": "tela", "model": "m"}}
    pub = image_gen.image_job_public(job)
    assert pub["id"] == "gi_x" and pub["status"] == "failed" and "重启" in pub["error"]
    # 成功任务投影为 done + result 透传
    ok = dict(job, status="succeeded", progress=100, result={"iid": "img_1", "elapsed": 12.3, "bound": {"ok": True}})
    pub_ok = image_gen.image_job_public(ok)
    assert pub_ok["status"] == "done" and pub_ok["progress"] == 100 and pub_ok["elapsed"] == 12.3
    assert pub_ok["result"]["iid"] == "img_1"