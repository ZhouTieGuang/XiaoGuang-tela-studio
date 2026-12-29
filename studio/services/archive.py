# -*- coding: utf-8 -*-
"""成片归档：视频落盘到归档目录、封面/尾帧抽取、音轨柔化、归档任务回填镜头成片。"""
from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit

from ..adapters.repos import media_repo
from ..core import paths as _paths
from ..core.constants import AUDIO_SOFT_FILTER
from ..core.runtime import RT, log, valid_job_id, write_json_atomic, upstream_headers
from .image_store import image_paths, image_save, make_thumb, remove_thumbs, clamp_thumb_width
from .jobs_store import jobs_load, jobs_patch_locked
from .story import active_project_id, load_story_project, mutate_project
from .tela_process import tela_health


ARCHIVE_LOCK = threading.Lock()
ARCHIVE_META_LOCK = threading.RLock()
ARCHIVING = set()


def archive_dir(cfg: dict) -> str:
    raw = (cfg.get("archive_dir") or "").strip()
    d = str(_paths.resolve(raw, RT.archive_dir_default)) if raw else RT.archive_dir_default
    os.makedirs(d, exist_ok=True)
    return d




def archive_paths(d: str, jid: str):
    return (
        os.path.join(d, jid + ".mp4"),
        os.path.join(d, jid + ".json"),
        os.path.join(d, jid + ".part"),
    )


def archive_poster_path(d: str, jid: str) -> str:
    return os.path.join(d, jid + ".jpg")


def find_ffmpeg(cfg: dict) -> str:
    cands = []
    ffp = RT.layout.get("ffmpeg")
    if ffp:
        cands.append(str(ffp))
    cands += [os.path.join(RT.root, "runtime", "ffmpeg", "ffmpeg.exe"),
              os.path.join(RT.root, "runtime", "ffmpeg", "ffmpeg")]
    envp = (os.environ.get("TELA_FFMPEG") or "").strip()
    if envp:
        cands.append(envp)
    exe_dir = os.path.dirname(cfg.get("tela_exe") or "")
    if exe_dir:
        cands += [os.path.join(exe_dir, "ffmpeg.exe"), os.path.join(exe_dir, "ffmpeg")]
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    cands += [
        os.path.expanduser(r"~\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def archive_poster_gen(cfg: dict, jid: str) -> bool:
    """用 ffmpeg 截取成片第一帧做封面（id.jpg）。"""
    if not valid_job_id(jid):
        return False
    d = archive_dir(cfg)
    mp4 = os.path.join(d, jid + ".mp4")
    jpg = archive_poster_path(d, jid)
    if os.path.isfile(jpg) and os.path.getsize(jpg) > 0:
        return True
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        return False
    ff = find_ffmpeg(cfg)
    if not ff:
        return False
    tmp = jpg + ".tmp.jpg"
    cmd = [ff, "-y", "-loglevel", "error", "-i", mp4, "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, **kwargs)
    except Exception:
        return False
    try:
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, jpg)
            return True
    except OSError:
        pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def archive_poster_thumb(cfg: dict, jid: str, w: int) -> str:
    """成片封面缩略图：<archive_dir>/thumbs/<jid>_w<w>.jpg（封面缺失时先抽帧）。失败返回空串。"""
    if not valid_job_id(jid):
        return ""
    w = clamp_thumb_width(w)
    if w <= 0:
        return ""
    d = archive_dir(cfg)
    src = archive_poster_path(d, jid)
    if not (os.path.isfile(src) and os.path.getsize(src) > 0):
        if not archive_poster_gen(cfg, jid):
            return ""
    ff = find_ffmpeg(cfg)
    out = os.path.join(d, "thumbs", "%s_w%d.jpg" % (jid, w))
    return make_thumb(src, out, w, ff)


def _spawn_poster(cfg: dict, jid: str):
    threading.Thread(target=archive_poster_gen, args=(cfg, jid), daemon=True).start()


def archive_delete(cfg: dict, aid: str):
    """删除归档成片；被任何项目引用（镜头 videos/picked）时拒绝。

    返回 (ok, code, message)，code ∈ ok / not_found / in_use。
    与图片删除一致：先查引用，再删文件并登记 media.deleted_at。
    """
    aid = str(aid or "").strip()
    if not valid_job_id(aid):
        return False, "not_found", "归档不存在：%s" % aid
    d = archive_dir(cfg)
    mp4, jp, _poster = archive_paths(d, aid)
    jpg = archive_poster_path(d, aid)
    if not any(os.path.isfile(f) for f in (mp4, jp, jpg)):
        return False, "not_found", "归档不存在：%s" % aid
    refs = media_repo.referencing_projects(aid)
    if refs:
        return False, "in_use", "成片仍被项目引用（%s），请先在项目里取消绑定再删除" % "、".join(refs)
    for f in (mp4, jp, jpg, jpg + ".tmp.jpg"):
        try:
            os.remove(f)
        except OSError:
            pass
    remove_thumbs(os.path.join(d, "thumbs"), aid)
    try:
        media_repo.mark_deleted(aid)
    except Exception:
        pass
    return True, "ok", ""


def tail_frame_image(cfg: dict, vid: str, label: str = "") -> str:
    """把归档视频的最后一帧抽成图片库条目（iid=tail_<vid>），供 prev_tail 参考预填使用。
    返回图片库 iid；视频不存在、无 ffmpeg 或抽帧失败时返回空串。"""
    if not valid_job_id(vid):
        return ""
    d = archive_dir(cfg)
    mp4 = os.path.join(d, vid + ".mp4")
    if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
        return ""
    iid = ("tail_" + vid)[:120]
    png, jp, _ = image_paths(cfg, iid)
    try:
        if os.path.isfile(png) and os.path.isfile(jp) and os.path.getmtime(png) >= os.path.getmtime(mp4):
            return iid
    except OSError:
        pass
    ff = find_ffmpeg(cfg)
    if not ff:
        return ""
    tmp = png + ".tmp.png"
    # -sseof -1 + -update 1：从结尾前 1 秒开始逐帧覆盖写同一文件，最终留下最后一帧
    cmd = [ff, "-y", "-loglevel", "error", "-sseof", "-1", "-i", mp4, "-an", "-update", "1", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, **kwargs)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return ""
    try:
        if not (os.path.isfile(tmp) and os.path.getsize(tmp) > 0):
            raise OSError("empty tail frame")
        with open(tmp, "rb") as fh:
            blob = fh.read()
        image_save(cfg, {
            "id": iid,
            "createdAt": int(time.time()),
            "prompt": "上一镜结束帧（自动抽取自 %s%s）" % (vid, (" · " + label) if label else ""),
            "model": "tail-frame",
            "refsCount": 0,
            "data": "data:image/png;base64," + base64.b64encode(blob).decode("ascii"),
        })
        return iid
    except Exception:
        return ""
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass




def audio_soft_pass(cfg: dict, mp4: str) -> bool:
    """音轨柔化：衰减 H3 音频生成的高频嘶声床（60Hz 高通 + 8kHz 低通），视频流无损 copy。
    失败或无 ffmpeg 时保留原音轨（返回 False）。"""
    ff = find_ffmpeg(cfg)
    if not ff or not os.path.isfile(mp4):
        return False
    tmp = mp4 + ".soft.mp4"
    cmd = [ff, "-y", "-loglevel", "error", "-i", mp4,
           "-map", "0:v:0", "-c:v", "copy",
           "-map", "0:a?", "-af", AUDIO_SOFT_FILTER, "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", tmp]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, **kwargs)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
    try:
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
            os.replace(tmp, mp4)
            return True
        if os.path.isfile(tmp):
            os.remove(tmp)
    except OSError:
        pass
    return False


def archive_list(cfg: dict):
    d = archive_dir(cfg)
    out = []
    for name in os.listdir(d):
        if not name.endswith(".mp4"):
            continue
        jid = name[:-4]
        mp4 = os.path.join(d, name)
        try:
            st = os.stat(mp4)
        except OSError:
            continue
        meta = {}
        jp = os.path.join(d, jid + ".json")
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                meta = {}
        jpg = archive_poster_path(d, jid)
        poster = os.path.isfile(jpg) and os.path.getsize(jpg) > 0
        elapsed = meta.get("elapsed")
        if elapsed is None and isinstance(meta.get("upstream"), dict):
            elapsed = meta["upstream"].get("elapsed_s")
        try:
            elapsed = round(float(elapsed), 3) if elapsed is not None and elapsed != "" else None
        except (TypeError, ValueError):
            elapsed = None
        out.append({"id": jid, "size": st.st_size, "mtime": int(st.st_mtime), "poster": poster,
                    "elapsed": elapsed, "meta": meta})
    out.sort(key=lambda x: -x["mtime"])
    return out




def _index_archived(cfg: dict, jid: str) -> None:
    """把归档成片登记进 studio.db 媒体索引（文件缺失则跳过；索引失败不影响归档）。"""
    try:
        d = archive_dir(cfg)
        mp4, _, _ = archive_paths(d, jid)
        if not (os.path.isfile(mp4) and os.path.getsize(mp4) > 0):
            return
        meta = {}
        jp = os.path.join(d, jid + ".json")
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded, dict):
                    meta = loaded
            except (OSError, ValueError):
                meta = {}
        jpg = archive_poster_path(d, jid)
        poster = jpg if (os.path.isfile(jpg) and os.path.getsize(jpg) > 0) else ""
        media_repo.upsert_video(meta, jid, mp4, poster)
    except Exception:
        pass


def archive_save_meta(cfg: dict, jid: str, extra) -> None:
    if not valid_job_id(jid) or not isinstance(extra, dict):
        return
    d = archive_dir(cfg)
    _, jp, _ = archive_paths(d, jid)
    with ARCHIVE_META_LOCK:
        meta = {}
        if os.path.isfile(jp):
            try:
                with open(jp, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                meta = {}
        for k, v in extra.items():
            if v is not None and v != "":
                meta[k] = v
        meta["archived_at"] = int(time.time())
        write_json_atomic(jp, meta, indent=2)
    _index_archived(cfg, jid)


def archive_fetch(cfg: dict, jid: str, tela_url: str, tela_id: str = "") -> dict:
    """从 tela content 接口完整拉取成片并原子落盘。

    jid 是归档 id（统一 Job 时代即调度任务 id）；tela_id 是上游 Tela 任务 id，
    不传时按旧行为直接用 jid 去拉（旧任务 / 批量归档）。"""
    if not valid_job_id(jid):
        return {"ok": False, "error": "bad job id"}
    upstream_id = str(tela_id or "").strip() or jid
    if not valid_job_id(upstream_id):
        return {"ok": False, "error": "bad tela id"}
    d = archive_dir(cfg)
    mp4, _, part = archive_paths(d, jid)
    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
        # 已归档也确保封面同步生成：批量任务/刷新后立即能显示封面
        jpg = archive_poster_path(d, jid)
        if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
            archive_poster_gen(cfg, jid)
        _index_archived(cfg, jid)
        return {"ok": True, "already": True, "size": os.path.getsize(mp4)}

    with ARCHIVE_LOCK:
        if jid in ARCHIVING:
            return {"ok": True, "started": True, "note": "already archiving"}
        ARCHIVING.add(jid)
    tmp = "%s.%d" % (part, os.getpid())
    conn = None
    try:
        parts = urlsplit(tela_url)
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=600)
        conn.request("GET", "/v1/videos/%s/content" % upstream_id, headers=upstream_headers(cfg))
        resp = conn.getresponse()
        if resp.status != 200:
            body = resp.read(2000).decode("utf-8", "replace")
            return {"ok": False, "status": resp.status, "error": body or ("HTTP %s" % resp.status)}
        n = 0
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                fh.write(chunk)
                n += len(chunk)
        if n <= 0:
            return {"ok": False, "error": "empty content"}
        os.replace(tmp, mp4)
        if cfg.get("audio_soft", True):
            if audio_soft_pass(cfg, mp4):
                log("  [archive] %s 音轨已柔化（60Hz-8kHz）" % jid)
            else:
                log("  [archive] %s 音轨柔化失败，保留原始音轨" % jid)
        archive_poster_gen(cfg, jid)
        _index_archived(cfg, jid)
        return {"ok": True, "size": n}
    except Exception as exc:
        return {"ok": False, "error": exc.__class__.__name__ + ": " + str(exc)}
    finally:
        if conn is not None:
            conn.close()
        if os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        with ARCHIVE_LOCK:
            ARCHIVING.discard(jid)


def archive_start(cfg: dict, jid: str, tela_url: str, meta=None, tela_id: str = "", owner=None) -> dict:
    if not valid_job_id(jid):
        return {"ok": False, "error": "bad job id"}
    d = archive_dir(cfg)
    mp4, _, _ = archive_paths(d, jid)
    if meta:
        try:
            meta = dict(meta)
            mo = meta.get("owner") if isinstance(meta.get("owner"), dict) else {}
            if not (mo.get("type") == "shot" and mo.get("shot") and mo.get("project")):
                try:
                    job = next((j for j in (jobs_load().get("jobs") or [])
                                if isinstance(j, dict) and j.get("id") == jid), None)
                except Exception:
                    job = None
                jo = job.get("owner") if isinstance(job, dict) and isinstance(job.get("owner"), dict) else {}
                if jo.get("type") == "shot" and jo.get("shot") and jo.get("project"):
                    meta["owner"] = {"type": "shot", "shot": jo.get("shot"), "project": jo.get("project")}
            archive_save_meta(cfg, jid, meta)
        except OSError:
            pass
    if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
        jpg = archive_poster_path(d, jid)
        if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
            archive_poster_gen(cfg, jid)
        auto_bind_archived_shot(cfg, jid, owner=owner)
        try:
            from ..runtime.events import HUB as _HUB
            _HUB.publish("media.created", {"kind": "video", "id": jid, "project_id": ""})
        except Exception:
            pass
        return {"ok": True, "already": True}

    def run():
        r = archive_fetch(cfg, jid, tela_url, tela_id=tela_id)
        if r.get("ok"):
            if meta:
                try:
                    archive_save_meta(cfg, jid, meta)
                except OSError:
                    pass
            auto_bind_archived_shot(cfg, jid, owner=owner)
            log("  [archive] %s 已归档（%.1f MB）" % (jid, r.get("size", 0) / 1048576))
            try:
                from ..runtime.events import HUB as _HUB
                _HUB.publish("media.created", {"kind": "video", "id": jid, "project_id": ""})
            except Exception:
                pass
        else:
            log("  [archive] %s 失败：%s" % (jid, r.get("error")))

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "started": True}


def archive_watcher(cfg: dict, tela_url: str):
    """轮询 tela 任务列表，completed 的成片立刻归档（结果约 1 小时过期、重启即丢）。"""
    time.sleep(5)
    while True:
        try:
            h = tela_health(tela_url, 2.0)
            if h and h.get("ready"):
                parts = urlsplit(tela_url)
                conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=8)
                try:
                    conn.request("GET", "/v1/videos?limit=100", headers=upstream_headers(cfg))
                    resp = conn.getresponse()
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                        for item in data.get("data") or []:
                            if item.get("status") != "completed":
                                continue
                            jid = item.get("id")
                            if not jid or not valid_job_id(jid):
                                continue
                            try:
                                from .video_gen import tela_id_managed
                                if tela_id_managed(jid):
                                    continue  # 统一 Job 的 video.generate 自己归档，看门狗不重复落一份
                            except Exception:
                                pass
                            d = archive_dir(cfg)
                            mp4, _, _ = archive_paths(d, jid)
                            jpg = archive_poster_path(d, jid)
                            if os.path.isfile(mp4) and os.path.getsize(mp4) > 0:
                                if not (os.path.isfile(jpg) and os.path.getsize(jpg) > 0):
                                    archive_poster_gen(cfg, jid)
                                continue
                            archive_start(cfg, jid, tela_url, {"upstream": item})
                finally:
                    conn.close()
        except Exception:
            pass
        time.sleep(6)
def bind_shot_media(cfg: dict, shot: str, vid: str, make_picked: bool = True, pid=None, manual: bool = False):
    shot = str(shot or "").strip().upper()
    vid = str(vid or "").strip()
    if not shot or not vid:
        return False, {"ok": False, "code": "bad_request", "error": "shot 和 vid 必填"}
    if not any(x.get("id") == vid for x in archive_list(cfg)):
        return False, {"ok": False, "code": "archive_not_found", "error": "归档里没有这条视频：%s" % vid}
    target_pid = pid or active_project_id()
    cur_msg = (load_story_project(target_pid).get("shot_media") or {}).get(shot)
    if isinstance(cur_msg, dict) and isinstance(cur_msg.get("videos"), list) and vid in cur_msg["videos"]:
        if cur_msg.get("picked") == vid or (cur_msg.get("picked") and not make_picked):
            try:
                jobs_patch_locked(vid, {"archived": True, "bound": True})
            except OSError:
                pass
            return True, {"ok": True, "already": True, "shot": shot, "media": cur_msg}

    # 已经处理过的任务不再被老的自动回填（未带 manual）覆盖 picked，也不能把用户清空的分镜重新绑回来。
    # 手动从归档换片会带 manual=True，不受此限制。
    if make_picked and not manual:
        try:
            job = next((j for j in jobs_load().get("jobs") or [] if isinstance(j, dict) and j.get("id") == vid), None)
        except Exception:
            job = None
        cur_picked = cur_msg.get("picked") if isinstance(cur_msg, dict) else ""
        if job and job.get("bound") and cur_picked != vid:
            return True, {"ok": True, "already": True, "ignored": True, "shot": shot,
                          "media": cur_msg if isinstance(cur_msg, dict) else {"videos": [], "picked": ""}}

    def _apply(proj):
        media = proj.setdefault("shot_media", {})
        item = media.setdefault(shot, {"videos": [], "picked": ""})
        if not isinstance(item.get("videos"), list):
            item["videos"] = []
        if vid not in item["videos"]:
            item["videos"].append(vid)
        if (not item.get("picked") or make_picked) and item.get("picked") != vid:
            item["picked"] = vid
        return item

    try:
        item, _saved = mutate_project(target_pid, _apply)
    except RuntimeError as exc:
        return False, {"ok": False, "code": "save_conflict", "error": str(exc)}
    try:
        jobs_patch_locked(vid, {"archived": True, "bound": True})
    except OSError:
        pass
    return True, {"ok": True, "shot": shot, "media": item}


def auto_bind_archived_shot(cfg: dict, jid: str, owner=None) -> bool:
    """视频归档完成后，若这条任务带 owner（属于某镜头），自动回填为该镜成片（页面关着也能完成）。

    只处理尚未处理过的任务，且必须带 project，避免历史任务/旧项目任务被回填到当前项目。
    owner 由统一 Job 的 worker 显式传入（payload 里有 owner）；不传时回落到旧 jobs 记录。
    返回是否已回填（或此前已处理）。
    """
    try:
        if owner is None:
            job = None
            for j in jobs_load().get("jobs") or []:
                if isinstance(j, dict) and j.get("id") == jid:
                    job = j
                    break
            if not job or job.get("bound"):
                return False
            owner = job.get("owner") if isinstance(job.get("owner"), dict) else {}
        if not isinstance(owner, dict):
            return False
        if owner.get("type") != "shot" or not owner.get("shot"):
            return False
        pid = str(owner.get("project") or "").strip()
        if not pid:
            return False
        ok, payload = bind_shot_media(cfg, owner.get("shot"), jid, True, pid)
        if ok:
            if not (payload or {}).get("already"):
                log("  [archive] %s 已自动回填为 %s 成片" % (jid, owner.get("shot")))
            try:
                jobs_patch_locked(jid, {"archived": True, "bound": True})
            except OSError:
                pass
            return True
    except Exception:
        pass
    return False
