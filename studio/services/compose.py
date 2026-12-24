# -*- coding: utf-8 -*-
"""成片合成：按分镜顺序把已选成片规范化（同分辨率/帧率/音频）后 concat 成 final.mp4。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time

from ..core.runtime import log
from ..domain.compose_plan import (normalize_compose_scope, compose_shot_list,
                                   compose_fingerprint, build_concat_command)
from ..runtime import clip_qc as _clip_qc
from ..runtime.scheduler import JobCancelled
from .archive import archive_dir, archive_list, find_ffmpeg
from .story import _project_dir, load_story_project, normalize_story_project


COMPOSE_LOCK = threading.Lock()
COMPOSE_RUNNING = set()  # 正在合成的项目 id



def compose_dir(pid):
    d = os.path.join(_project_dir(pid), "compose")
    os.makedirs(d, exist_ok=True)
    return d


def compose_scope_dir(pid, scope="all"):
    s = normalize_compose_scope(scope) or "all"
    base = compose_dir(pid)
    if s == "all":
        return base
    d = os.path.join(base, "scenes", s)
    os.makedirs(d, exist_ok=True)
    return d


def _compose_final(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.mp4")


def _compose_poster(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.jpg")


def _compose_ass(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.ass")


def _compose_srt(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "final.srt")


def _compose_state_path(pid, scope="all"):
    return os.path.join(compose_scope_dir(pid, scope), "state.json")


def compose_state_load(pid, scope="all"):
    try:
        with open(_compose_state_path(pid, scope), "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def compose_state_save(pid, st, scope="all"):
    try:
        p = _compose_state_path(pid, scope)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except OSError:
        pass


def find_ffprobe(cfg: dict) -> str:
    ff = find_ffmpeg(cfg)
    if ff:
        exe = "ffprobe.exe" if os.name == "nt" else "ffprobe"
        cand = os.path.join(os.path.dirname(ff), exe)
        if os.path.isfile(cand):
            return cand
    w = shutil.which("ffprobe")
    if w:
        return w
    for c in (
        os.path.expanduser(r"~\AppData\Local\Microsoft\WinGet\Links\ffprobe.exe"),
        r"C:\ffmpeg\bin\ffprobe.exe",
    ):
        if os.path.isfile(c):
            return c
    return ""


def probe_media(cfg: dict, path: str):
    """ffprobe 读片段信息：{duration, width, height, fps, has_audio}；失败返回 None。"""
    fp = find_ffprobe(cfg)
    if not fp or not os.path.isfile(path):
        return None
    cmd = [fp, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height,r_frame_rate", "-of", "json", path]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, **kwargs)
        info = json.loads((r.stdout or b"{}").decode("utf-8", "replace"))
    except Exception:
        return None
    dur = 0.0
    try:
        dur = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    w = h = 0
    has_audio = False
    fps = 24.0
    for st in info.get("streams") or []:
        if st.get("codec_type") == "video" and not w:
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
            fr = str(st.get("r_frame_rate") or "")
            try:
                if "/" in fr:
                    a, b = fr.split("/", 1)
                    if float(b):
                        fps = float(a) / float(b)
            except (ValueError, ZeroDivisionError):
                pass
        if st.get("codec_type") == "audio":
            has_audio = True
    return {"duration": round(dur, 3), "width": w, "height": h, "fps": round(fps, 3), "has_audio": has_audio}



def compose_snapshot(cfg: dict, pid: str, scope: str = "all"):
    want = normalize_compose_scope(scope) or "all"
    proj = normalize_story_project(load_story_project(pid))
    arc = set(x.get("id") for x in archive_list(cfg))
    all_shots = compose_shot_list(proj)
    for x in all_shots:
        x["ready"] = bool(x["vid"] and x["vid"] in arc)
    shots = [x for x in all_shots if want == "all" or x["scene"].upper() == want]
    scenes = []
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id") or "").strip()
        if not sid:
            continue
        ss = [x for x in all_shots if x["scene"].upper() == sid.upper()]
        scenes.append({"id": sid, "title": str(sc.get("title") or sc.get("name") or sid),
                       "total": len(ss), "ready": sum(1 for x in ss if x["ready"])})
    fp = compose_fingerprint(shots)
    missing = [x["shot"] for x in shots if not x["ready"]]
    st = compose_state_load(pid, want)
    status = st.get("status") or "idle"
    error = st.get("error") or ""
    if status == "running" and pid not in COMPOSE_RUNNING:
        status = "failed"
        error = error or "服务重启，合成中断，请重新合成"
    final = _compose_final(pid, want)
    has_video = os.path.isfile(final) and os.path.getsize(final) > 0
    srt_file = _compose_srt(pid, want)
    has_srt = os.path.isfile(srt_file) and os.path.getsize(srt_file) > 0
    try:
        mtime = int(os.path.getmtime(final)) if has_video else 0
    except OSError:
        mtime = 0
    used_fp = st.get("fingerprint") or ""
    sub_meta = st.get("subtitles")
    if not isinstance(sub_meta, dict):
        if "subtitles_enabled" in st:
            sub_meta = {"enabled": bool(st.get("subtitles_enabled"))}
        else:
            # 旧版合成状态没有字幕字段：下次合成默认开启字幕，但当前成片尚未带字幕
            sub_meta = {"enabled": True, "count": 0, "legacy": True}
    state = {
        "scope": want,
        "status": status, "progress": st.get("progress") or 0, "step": st.get("step") or "",
        "error": error, "fingerprint": used_fp,
        "duration": st.get("duration") or 0, "width": st.get("width") or 0, "height": st.get("height") or 0,
        "count": st.get("count") or 0, "total_shots": st.get("total_shots") or len(shots),
        "partial": bool(st.get("partial")), "skipped": st.get("skipped") or [],
        "created_at": st.get("created_at") or 0, "finished_at": st.get("finished_at") or 0,
        "job_id": st.get("job_id") or "",
        "shots": st.get("shots") or [],
        "subtitles": sub_meta,
    }
    return {"ok": True, "project_id": pid, "scope": want,
            "state": state, "has_video": has_video, "mtime": mtime,
            "has_srt": has_srt,
            "fingerprint": fp, "stale": bool(has_video and status == "done" and used_fp != fp),
            "shots": shots, "missing": missing, "total": len(shots), "ready": len(shots) - len(missing),
            "scenes": scenes, "qc": st.get("qc") or {}}


def cancel_mark(pid: str, scope: str = "all") -> None:
    """调度层取消（含排队中被取消）时，把 compose 状态标成失败并释放运行标记。"""
    try:
        want = normalize_compose_scope(scope) or "all"
        st = compose_state_load(pid, want)
        if st.get("status") == "running":
            st.update(status="failed", step="已取消", error="合成已取消", finished_at=int(time.time()))
            compose_state_save(pid, st, want)
    except Exception:
        pass
    with COMPOSE_LOCK:
        COMPOSE_RUNNING.discard(pid)


def compose_run(cfg: dict, pid: str, scope: str = "all", ctx=None):
    """ffmpeg 把 plan 里的成片依次规范化（同分辨率/24fps/48k 立体声）后 concat 成 final.mp4。

    由 JobScheduler（compose.run, cpu:ffmpeg 车道）调用；ctx 为调度上下文（进度/取消）。
    """
    want = normalize_compose_scope(scope) or "all"
    od = compose_scope_dir(pid, want)
    final = _compose_final(pid, want)
    final_ass = _compose_ass(pid, want)
    final_srt = _compose_srt(pid, want)
    tmp = os.path.join(od, "final.part.mp4")
    ass_tmp = os.path.join(od, "final.part.ass")
    srt_tmp = os.path.join(od, "final.part.srt")
    errlog = os.path.join(od, "ffmpeg.err.log")

    def upd(**kw):
        cur = compose_state_load(pid, want)
        cur.update(kw)
        compose_state_save(pid, cur, want)
        try:
            from ..runtime.events import HUB as _HUB
            _HUB.publish("compose.updated", {
                "project_id": pid, "scope": want,
                **{k: cur.get(k) for k in ("status", "progress", "step", "error", "duration", "count",
                                           "started_at", "finished_at")},
            }, persist=(("status" in kw) and kw.get("status") in ("done", "failed")))
        except Exception:
            pass
        if ctx is not None and ("progress" in kw or "step" in kw):
            try:
                ctx.update(progress=kw.get("progress"), stage=kw.get("step"))
            except Exception:
                pass

    def _check_cancel():
        if ctx is not None:
            ctx.check_cancelled()

    proc = None
    try:
        ff = find_ffmpeg(cfg)
        if not ff:
            raise RuntimeError("找不到 ffmpeg，无法合成（请确认 ffmpeg 在 PATH 或 Tela 同目录）")
        plan = compose_state_load(pid, want).get("plan") or []
        total = len(plan)
        if not total:
            raise RuntimeError("没有可合成的镜头")
        ad = archive_dir(cfg)
        paths = [os.path.join(ad, str(it.get("vid") or "") + ".mp4") for it in plan]
        for it, p in zip(plan, paths):
            if not os.path.isfile(p) or os.path.getsize(p) <= 0:
                raise RuntimeError("找不到镜头 %s 的成片文件：%s" % (it.get("shot"), it.get("vid")))
        infos = []
        for i, (it, p) in enumerate(zip(plan, paths)):
            _check_cancel()
            info = probe_media(cfg, p)
            if not info or info["width"] <= 0 or info["height"] <= 0:
                raise RuntimeError("片段无法读取：%s（%s）" % (it.get("shot"), it.get("vid")))
            infos.append(info)
            upd(progress=int(3 + 12 * (i + 1) / total),
                step="探测片段 %d/%d（%s）" % (i + 1, total, it.get("shot") or ""))

        # P3：合成前画质门检 clip_qc（逐镜黑场/静止/时长漂移；出错返回 unreadable，不拦合成）
        _check_cancel()
        upd(progress=17, step="画质门检（%d 个镜头）" % total)
        qc_summary = _clip_qc.qc_plan(cfg, plan, ad)
        st_now = compose_state_load(pid, want)
        shots_meta = st_now.get("shots") if isinstance(st_now.get("shots"), list) else []
        for sm in shots_meta:
            if isinstance(sm, dict):
                sm["qc"] = (qc_summary.get("shots") or {}).get(str(sm.get("shot") or "")) or {}
        qc_public = {"checked": qc_summary.get("checked", 0), "ok": qc_summary.get("ok", 0),
                     "bad": qc_summary.get("bad") or []}
        w0 = int(infos[0]["width"]) // 2 * 2
        h0 = int(infos[0]["height"]) // 2 * 2
        sub_on = bool(st_now.get("subtitles_enabled", True))
        sub_meta = {"enabled": sub_on, "count": 0}
        ass_name = ""
        ass_written = False
        if sub_on:
            from . import subtitles as _subs

            def _sub_progress(done, tot, label):
                _check_cancel()
                pct = 22 + int(8 * (done / float(max(1, tot))))
                step_txt = ("%s（%d/%d）" % (label, done, tot)) if tot else label
                upd(progress=pct, step=step_txt, shots=shots_meta, qc=qc_public, subtitles=sub_meta)

            upd(progress=22, step="字幕对齐（本地 ASR）", shots=shots_meta, qc=qc_public, subtitles=sub_meta)
            try:
                proj = normalize_story_project(load_story_project(pid))
                sres = _subs.build_subtitles(
                    cfg, pid, plan, infos, w0, h0, ass_tmp, srt_tmp, proj=proj,
                    progress_cb=_sub_progress, check_cancel=_check_cancel,
                )
                sub_meta = sres.get("meta") or sub_meta
                ass_written = bool(sres.get("ass_written"))
                if ass_written:
                    ass_name = os.path.basename(ass_tmp)
                    sub_meta["ass_file"] = "final.ass"
                    sub_meta["srt_file"] = "final.srt"
            except JobCancelled:
                raise
            except Exception as exc:
                ass_written = False
                ass_name = ""
                sub_meta = {"enabled": True, "count": 0, "warnings": ["字幕生成失败，已跳过字幕：" + str(exc)]}
                log("  [compose] %s/%s 字幕生成失败，继续无字幕合成：%s" % (pid, want, exc))
            upd(progress=31 if sub_on else 21,
                step=("字幕就绪 %d 条，正在拼接 %d 个镜头（ffmpeg 转码）" % (int(sub_meta.get("count") or 0), total))
                     if sub_on else ("正在拼接 %d 个镜头（ffmpeg 转码）" % total),
                shots=shots_meta, qc=qc_public, subtitles=sub_meta)
        else:
            upd(progress=21, step="正在拼接 %d 个镜头（ffmpeg 转码）" % total,
                shots=shots_meta, qc=qc_public, subtitles=sub_meta)

        _concat = build_concat_command(ff, paths, infos, tmp, ass_name=ass_name)
        w0, h0, total_dur = _concat["width"], _concat["height"], _concat["total_duration"]
        cmd = _concat["cmd"]
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        popen_kw = dict(kwargs)
        if ass_name:
            popen_kw["cwd"] = od  # ASS 滤镜只写相对文件名，cwd 固定在成片输出目录
        t0 = time.time()
        last_prog = 31 if sub_on else 21
        p_lo, p_hi = (32, 94) if sub_on else (22, 93)
        with open(errlog, "wb") as errfh:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errfh, **popen_kw)
            try:
                for raw in proc.stdout:
                    if ctx is not None and ctx.cancel_event.is_set():
                        proc.kill()
                        raise JobCancelled("合成已取消")
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        try:
                            sec = int(line.split("=", 1)[1]) / 1e6
                        except ValueError:
                            continue
                        if total_dur > 0:
                            prog = int(p_lo + (p_hi - p_lo) * min(1.0, sec / total_dur))
                            if prog > last_prog:
                                last_prog = prog
                                upd(progress=prog, step="正在拼接 %d 个镜头%s（%.0f / %.0f 秒）"
                                    % (total, "并烧录字幕" if ass_name else "",
                                       min(sec, total_dur), total_dur))
                    if time.time() - t0 > 1800:
                        proc.kill()
                        raise RuntimeError("合成超时（30 分钟）")
                proc.wait(timeout=120)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                raise
        if proc.returncode != 0 or not (os.path.isfile(tmp) and os.path.getsize(tmp) > 0):
            err_text = ""
            try:
                with open(errlog, "r", encoding="utf-8", errors="replace") as fh:
                    err_text = fh.read().strip()
            except OSError:
                pass
            raise RuntimeError("ffmpeg 拼接失败：" + (err_text[-500:] or ("退出码 %s" % proc.returncode)))
        os.replace(tmp, final)
        if sub_on and ass_written and os.path.isfile(ass_tmp) and os.path.isfile(srt_tmp):
            os.replace(ass_tmp, final_ass)
            os.replace(srt_tmp, final_srt)
        else:
            # 本次没有字幕（关闭字幕 / 无台词 / 字幕失败）：清掉旧字幕，避免和成片错配
            for p in (final_ass, final_srt):
                try:
                    os.remove(p)
                except OSError:
                    pass
        upd(progress=95, step="生成成片封面")
        jpg = _compose_poster(pid, want)
        try:
            if os.path.isfile(jpg):
                os.remove(jpg)
        except OSError:
            pass
        ptmp = jpg + ".tmp.jpg"
        try:
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", final, "-frames:v", "1",
                            "-vf", "scale=640:-2", "-q:v", "3", ptmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, **kwargs)
            if os.path.isfile(ptmp) and os.path.getsize(ptmp) > 0:
                os.replace(ptmp, jpg)
        except Exception:
            pass
        fin = probe_media(cfg, final) or {}
        dur = round(float(fin.get("duration") or total_dur), 2)
        upd(status="done", progress=100, step="合成完成", error="",
            duration=dur,
            width=int(fin.get("width") or w0), height=int(fin.get("height") or h0),
            finished_at=int(time.time()), qc=qc_public, subtitles=sub_meta)
        sub_note = (" · 字幕 %d 条" % int(sub_meta.get("count") or 0)) if sub_on else ""
        log("  [compose] %s/%s 合成完成：%d 镜 · %.1fs%s" % (pid, want, total, float(fin.get("duration") or total_dur), sub_note))
        return {"project_id": pid, "scope": want, "duration": dur, "count": total, "qc": qc_public,
                "subtitles": sub_meta}
    except JobCancelled:
        for p in (tmp, ass_tmp, srt_tmp):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass
        upd(status="failed", step="已取消", error="合成已取消", finished_at=int(time.time()))
        log("  [compose] %s/%s 合成已取消" % (pid, want))
        raise
    except Exception as exc:
        for p in (tmp, ass_tmp, srt_tmp):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass
        upd(status="failed", step="合成失败", error=str(exc), finished_at=int(time.time()))
        log("  [compose] %s/%s 合成失败：%s" % (pid, want, exc))
        if ctx is not None:
            raise
        return None
    finally:
        with COMPOSE_LOCK:
            COMPOSE_RUNNING.discard(pid)
