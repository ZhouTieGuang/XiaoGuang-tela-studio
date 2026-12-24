# -*- coding: utf-8 -*-
"""把旧版数据一次性迁移到新目录 / SQLite（不改旧数据，原文件保留作备份）。

迁移内容：
1. 旧项目 ~/.tela-studio/projects/<pid>/project.json → workspace/projects/<pid>/project.json
   （补齐 schema_version=1 / revision=1，保留 id/created_at/updated_at；旧单项目 story/project.json 是
   已由 p1797648943_legacy 接管的旧快照，不重复导入）；
2. 旧成片 output/vid_*.{mp4,jpg,json} → workspace/media/videos/ 并登记 media 表；
3. 旧图片库 output/images/*.{png,json} → workspace/media/images/ 并登记 media 表；
4. 旧草稿 ~/.tela-studio/draft/{draft.json,files/*} → workspace/drafts/（缺失文件的历史 ref 自动剔除）；
5. 旧任务/批量状态：jobs.json → SQLite jobs(kind='video')，gen_jobs.json → jobs(kind='image')，
   batch.json → kv['batch']。

用法：
    .venv\\Scripts\\python.exe -m studio.tools.migrate_legacy_data --dry-run
    .venv\\Scripts\\python.exe -m studio.tools.migrate_legacy_data
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_file(src: Path, dst: Path, dry: bool) -> bool:
    """复制文件（目标已存在且大小一致则跳过）。返回是否实际复制。"""
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return False
    if dry:
        return True
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".migrating")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    return True


def _backup_db(db_path: Path, backup_dir: Path) -> Path | None:
    if not db_path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / ("studio.db.before-migrate-%s" % time.strftime("%Y%m%d-%H%M%S"))
    src = sqlite3.connect(str(db_path))
    out = sqlite3.connect(str(dst))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dst


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="迁移旧版 Tela Studio 数据到新工作区")
    ap.add_argument("--legacy-home", default=str(Path.home() / ".tela-studio"))
    ap.add_argument("--legacy-output", default=str(ROOT / "output"))
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写任何文件/数据库")
    args = ap.parse_args(argv)

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from studio.adapters.repos import media_repo, project_repo, state_repo
    from studio.adapters.repos.job_repo import IMAGE_JOBS, VIDEO_JOBS
    from studio.core import config as core_config
    from studio.core import db as core_db
    from studio.core import paths as core_paths
    from studio.core.runtime import RT, valid_job_id
    from studio.services import jobs_store, story

    legacy_home = Path(args.legacy_home)
    legacy_out = Path(args.legacy_output)
    dry = bool(args.dry_run)
    cfg = core_config.load_config()
    layout = core_config.apply_layout(cfg)
    if not dry:
        core_paths.bootstrap_dirs(layout=layout)
        core_db.ensure_db()
    images_dir = Path(layout["images"])
    videos_dir = Path(layout["videos"])
    projects_dir = Path(layout["projects"])
    drafts_dir = Path(layout["drafts"])

    report: dict = {"dry_run": dry, "legacy_home": str(legacy_home), "legacy_output": str(legacy_out)}
    if not dry:
        bak = _backup_db(Path(RT.db_path), Path(layout["backups"]))
        report["db_backup"] = str(bak) if bak else ""

    # ---------- 1. 图片库 ----------
    src_images = legacy_out / "images"
    img_copied = img_indexed = 0
    if src_images.is_dir():
        for jp in sorted(src_images.glob("*.json")):
            iid = jp.stem
            png = src_images / (iid + ".png")
            if not valid_job_id(iid) or not png.is_file():
                continue
            dst_png = images_dir / png.name
            dst_jp = images_dir / jp.name
            if _copy_file(png, dst_png, dry):
                img_copied += 1
            _copy_file(jp, dst_jp, dry)
            if not dry:
                try:
                    meta = json.loads(jp.read_text(encoding="utf-8"))
                    if not isinstance(meta, dict):
                        meta = {}
                    meta["id"] = iid
                    media_repo.upsert_image(meta, str(dst_png), _sha256(dst_png))
                    img_indexed += 1
                except Exception as exc:
                    print("  [WARN] 图片索引失败 %s: %s" % (iid, exc))
    report["images"] = {"copied": img_copied, "indexed": img_indexed}

    # ---------- 2. 成片归档 ----------
    vid_copied = vid_indexed = 0
    if legacy_out.is_dir():
        for mp4 in sorted(legacy_out.glob("*.mp4")):
            if ".soft." in mp4.name:
                continue
            jid = mp4.stem
            if not valid_job_id(jid):
                continue
            dst_mp4 = videos_dir / mp4.name
            if _copy_file(mp4, dst_mp4, dry):
                vid_copied += 1
            jpg = legacy_out / (jid + ".jpg")
            jp = legacy_out / (jid + ".json")
            dst_jpg = videos_dir / jpg.name
            dst_jp = videos_dir / jp.name
            if jpg.is_file():
                _copy_file(jpg, dst_jpg, dry)
            meta = {}
            if jp.is_file():
                _copy_file(jp, dst_jp, dry)
                if not dry:
                    try:
                        loaded = json.loads(jp.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            meta = loaded
                    except Exception:
                        meta = {}
            if not dry:
                try:
                    meta = dict(meta)
                    if not meta.get("archived_at"):
                        meta["archived_at"] = int(mp4.stat().st_mtime)
                    media_repo.upsert_video(meta, jid, str(dst_mp4),
                                            str(dst_jpg) if dst_jpg.is_file() else "")
                    vid_indexed += 1
                except Exception as exc:
                    print("  [WARN] 成片索引失败 %s: %s" % (jid, exc))
    report["videos"] = {"copied": vid_copied, "indexed": vid_indexed}

    # ---------- 3. 旧项目 ----------
    old_projects_dir = legacy_home / "projects"
    migrated_pids, skipped_pids = [], []
    if old_projects_dir.is_dir():
        for pdir in sorted(old_projects_dir.iterdir()):
            if not pdir.is_dir():
                continue
            pid = pdir.name
            pfile = pdir / "project.json"
            if not pfile.is_file() or not project_repo.valid_project_id(pid):
                continue
            if project_repo.exists(pid):
                skipped_pids.append(pid)
                continue
            doc = json.loads(pfile.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                continue
            doc = copy.deepcopy(doc)
            story.normalize_story_project(doc)
            if not dry:
                saved = project_repo.save(pid, doc, base_revision=None,
                                          now=int(doc.get("updated_at") or time.time()))
                migrated_pids.append({"id": pid, "name": saved.get("name") or saved.get("title") or "",
                                      "revision": saved.get("revision"),
                                      "scenes": len(saved.get("scenes") or []),
                                      "updated_at": saved.get("updated_at")})
            else:
                migrated_pids.append({"id": pid, "name": doc.get("name") or doc.get("title") or "",
                                      "revision": 1, "scenes": len(doc.get("scenes") or []),
                                      "updated_at": doc.get("updated_at")})
    report["projects"] = {"migrated": migrated_pids, "skipped_existing": skipped_pids}

    # 活动项目：沿用旧 active.json（若对应项目已在新库）
    active_pid = ""
    active_file = old_projects_dir / "active.json"
    if active_file.is_file():
        try:
            active_pid = str((json.loads(active_file.read_text(encoding="utf-8")) or {}).get("id") or "")
        except Exception:
            active_pid = ""
    if active_pid and (project_repo.exists(active_pid) or active_pid in [x["id"] for x in migrated_pids]):
        if not dry:
            story._write_active_project(active_pid)
        report["active_project"] = active_pid
    elif migrated_pids:
        pick = max(migrated_pids, key=lambda x: int(x.get("updated_at") or 0))
        if not dry:
            story._write_active_project(pick["id"])
        report["active_project"] = pick["id"]

    # ---------- 4. 草稿 ----------
    draft_info = {"files_copied": 0, "refs_kept": 0, "refs_dropped": 0, "prompt_chars": 0}
    old_draft_dir = legacy_home / "draft"
    if (old_draft_dir / "draft.json").is_file():
        for src in sorted((old_draft_dir / "files").glob("*")):
            if src.is_file():
                if _copy_file(src, drafts_dir / "files" / src.name, dry):
                    draft_info["files_copied"] += 1
        old_draft = json.loads((old_draft_dir / "draft.json").read_text(encoding="utf-8"))
        if isinstance(old_draft, dict):
            refs_kept, refs_dropped = [], 0
            for r in old_draft.get("refs") or []:
                if not isinstance(r, dict):
                    continue
                rid = str(r.get("id") or "")
                has_file = valid_job_id(rid) and (drafts_dir / "files" / rid).is_file()
                if has_file:
                    refs_kept.append(r)
                else:
                    refs_dropped += 1
            cleaned = {
                "prompt": str(old_draft.get("prompt") or ""),
                "refs": refs_kept,
                "first_frame_iid": str(old_draft.get("first_frame_iid") or ""),
                "updated_at": old_draft.get("updated_at") or int(time.time()),
            }
            target = drafts_dir / "draft.json"
            if not dry:
                tmp = str(target) + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(cleaned, fh, ensure_ascii=False, indent=2)
                os.replace(tmp, target)
            draft_info.update({"refs_kept": len(refs_kept), "refs_dropped": refs_dropped,
                               "prompt_chars": len(cleaned["prompt"])})
    report["draft"] = draft_info

    # ---------- 5. 任务与批量状态 ----------
    jobs_info = {"video_old": 0, "video_new": 0, "image_old": 0, "image_new": 0, "batch": False}
    old_jobs_file = legacy_home / "jobs.json"
    if old_jobs_file.is_file():
        raw = json.loads(old_jobs_file.read_text(encoding="utf-8"))
        old_list = json.loads(json.dumps(raw.get("jobs") if isinstance(raw, dict) else raw)) or []
        jobs_info["video_old"] = len(old_list)
        cur = VIDEO_JOBS.list()
        seen = {str(j.get("id")) for j in cur}
        merged = list(cur) + [j for j in old_list if isinstance(j, dict) and str(j.get("id")) not in seen]
        jobs_info["video_new"] = len(merged)
        if not dry:
            jobs_store.jobs_save({"jobs": merged})
    old_gen_file = legacy_home / "gen_jobs.json"
    if old_gen_file.is_file():
        raw = json.loads(old_gen_file.read_text(encoding="utf-8"))
        old_list = json.loads(json.dumps(raw.get("jobs") if isinstance(raw, dict) else raw)) or []
        jobs_info["image_old"] = len(old_list)
        cur = IMAGE_JOBS.list()
        seen = {str(j.get("id")) for j in cur}
        merged = (list(cur) + [j for j in old_list if isinstance(j, dict) and str(j.get("id")) not in seen])[:60]
        jobs_info["image_new"] = len(merged)
        if not dry:
            IMAGE_JOBS.replace_all(merged)
    old_batch_file = legacy_home / "batch.json"
    if old_batch_file.is_file():
        old_batch = json.loads(old_batch_file.read_text(encoding="utf-8"))
        if isinstance(old_batch, dict) and old_batch.get("items"):
            cur_batch = state_repo.doc_get("batch") if not dry else None
            running = isinstance(cur_batch, dict) and cur_batch.get("status") == "running"
            if not running:
                jobs_info["batch"] = True
                if not dry:
                    state_repo.doc_set("batch", old_batch)
    report["jobs"] = jobs_info

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not dry:
        print("迁移完成：旧数据原文件保留在 %s 与 %s" % (legacy_home, legacy_out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())