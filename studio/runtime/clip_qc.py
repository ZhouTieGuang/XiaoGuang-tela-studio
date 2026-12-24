# -*- coding: utf-8 -*-
"""成片画质门检 clip_qc（ffmpeg 实测，不抛异常、不拦合成）。

检测项（架构文档 §5.1）：
- black：近黑帧占比 ≥ 90%（ffmpeg blackdetect d=0.10 pix_th=0.10 累计黑场时长 / 总时长）；
- static：相邻帧差近 0（ffmpeg freezedetect n=0.003 d=0.5 累计冻结时长 / 总时长 ≥ 90%）；
- duration_drift：给了 expected_duration 且偏差超过阈值（默认 25%）；
- unreadable：文件缺失/为 0/ffprobe 或 ffmpeg 读不了 → status="unreadable"，只记录不抛异常。

返回：{"status": "ok"|"defect"|"unreadable", "defects": [{"code","message",...}],
       "metrics": {...}}；可直接写进 compose state 与 job result。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess

from ..core.runtime import log
from ..services.archive import find_ffmpeg

_BLACK_RE = re.compile(r"black_start:\s*([0-9.]+).*?black_duration:\s*([0-9.]+)")
# ffmpeg 的 freezedetect：解冻时才会输出 freeze_end/freeze_duration；一直冻到 EOF 只输出 freeze_start，
# 所以同时解析 start/end 成对区间（没配到 end 的按“冻到片尾”计），兼容只给 duration 的版本。
_FREEZE_START_RE = re.compile(r"freeze_start:\s*([0-9.]+)")
_FREEZE_END_RE = re.compile(r"freeze_end:\s*([0-9.]+)")
_FREEZE_DUR_RE = re.compile(r"freeze_duration:\s*([0-9.]+)")

BLACK_RATIO_THRESHOLD = 0.9
FREEZE_RATIO_THRESHOLD = 0.9
DURATION_DRIFT_THRESHOLD = 0.25


def _find_ffprobe(ffmpeg: str) -> str:
    if ffmpeg:
        exe = "ffprobe.exe" if os.name == "nt" else "ffprobe"
        cand = os.path.join(os.path.dirname(ffmpeg), exe)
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


def _probe(ffprobe: str, path: str):
    if not ffprobe:
        return None
    cmd = [ffprobe, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height", "-of", "json", path]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, **kwargs)
        import json
        info = json.loads((r.stdout or b"{}").decode("utf-8", "replace"))
    except Exception:
        return None
    try:
        dur = float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    w = h = 0
    for st in info.get("streams") or []:
        if st.get("codec_type") == "video" and not w:
            w = int(st.get("width") or 0)
            h = int(st.get("height") or 0)
    if dur <= 0 or w <= 0 or h <= 0:
        return None
    return {"duration": dur, "width": w, "height": h}


def analyze_clip(cfg: dict, path: str, expected_duration: float | None = None,
                 ffmpeg: str | None = None, timeout: int = 180) -> dict:
    """检测单个片段；任何异常都收敛成 unreadable 结果，不向外抛。"""
    try:
        if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
            return {"status": "unreadable", "defects": [{"code": "unreadable", "message": "文件缺失或为空"}],
                    "metrics": {}}
        ff = ffmpeg or find_ffmpeg(cfg or {})
        if not ff:
            return {"status": "unreadable", "defects": [{"code": "unreadable", "message": "找不到 ffmpeg"}],
                    "metrics": {}}
        fp = _find_ffprobe(ff)
        info = _probe(fp, path)
        if not info:
            return {"status": "unreadable", "defects": [{"code": "unreadable", "message": "片段无法读取"}],
                    "metrics": {}}
        dur = float(info["duration"])
        vf = "blackdetect=d=0.10:pix_th=0.10,freezedetect=n=0.003:d=0.5"
        cmd = [ff, "-hide_banner", "-nostats", "-i", path, "-vf", vf, "-an", "-f", "null", "-"]
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        try:
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               timeout=timeout, **kwargs)
            text = (r.stderr or b"").decode("utf-8", "replace")
            rc = r.returncode
        except subprocess.TimeoutExpired:
            return {"status": "unreadable", "defects": [{"code": "unreadable", "message": "画质检测超时"}],
                    "metrics": {"duration_s": round(dur, 3)}}
        if rc != 0:
            return {"status": "unreadable", "defects": [{"code": "unreadable", "message": "ffmpeg 解码失败"}],
                    "metrics": {"duration_s": round(dur, 3)}}

        black_dur = 0.0
        for m in _BLACK_RE.finditer(text):
            try:
                black_dur += float(m.group(2))
            except (TypeError, ValueError):
                pass
        freeze_dur = 0.0
        f_starts = [float(m.group(1)) for m in _FREEZE_START_RE.finditer(text)]
        f_ends = [float(m.group(1)) for m in _FREEZE_END_RE.finditer(text)]
        if f_starts:
            for i, s in enumerate(f_starts):
                e = f_ends[i] if i < len(f_ends) else dur
                freeze_dur += max(0.0, min(dur, e) - max(0.0, s))
        else:
            for m in _FREEZE_DUR_RE.finditer(text):
                try:
                    freeze_dur += float(m.group(1))
                except (TypeError, ValueError):
                    pass
        black_ratio = max(0.0, min(1.0, black_dur / dur)) if dur > 0 else 0.0
        freeze_ratio = max(0.0, min(1.0, freeze_dur / dur)) if dur > 0 else 0.0

        defects = []
        if black_ratio >= BLACK_RATIO_THRESHOLD:
            defects.append({"code": "black", "message": "近黑帧占比 %.0f%%" % (black_ratio * 100),
                            "ratio": round(black_ratio, 3)})
        if freeze_ratio >= FREEZE_RATIO_THRESHOLD:
            defects.append({"code": "static", "message": "画面近乎静止（冻结时长占比 %.0f%%）" % (freeze_ratio * 100),
                            "ratio": round(freeze_ratio, 3)})
        if expected_duration is not None:
            try:
                exp = float(expected_duration)
            except (TypeError, ValueError):
                exp = 0.0
            if exp > 0:
                drift = abs(dur - exp) / exp
                if drift > DURATION_DRIFT_THRESHOLD:
                    defects.append({"code": "duration_drift",
                                    "message": "时长漂移 %.0f%%（实际 %.2fs / 预期 %.2fs）" % (drift * 100, dur, exp),
                                    "actual": round(dur, 3), "expected": round(exp, 3), "drift": round(drift, 3)})
        return {
            "status": "defect" if defects else "ok",
            "defects": defects,
            "metrics": {
                "duration_s": round(dur, 3),
                "width": int(info["width"]),
                "height": int(info["height"]),
                "black_ratio": round(black_ratio, 3),
                "freeze_ratio": round(freeze_ratio, 3),
            },
        }
    except Exception as exc:  # noqa: BLE001
        log("  [clip_qc] 检测异常：%s" % exc)
        return {"status": "unreadable", "defects": [{"code": "unreadable", "message": str(exc)[:200]}],
                "metrics": {}}


def qc_plan(cfg: dict, plan: list, archive_dir: str) -> dict:
    """逐镜检测合成计划里的成片。返回 {"checked", "bad": [...], "shots": {shot: result}}。"""
    shots = {}
    bad = []
    for it in plan or []:
        if not isinstance(it, dict):
            continue
        shot = str(it.get("shot") or "")
        vid = str(it.get("vid") or "")
        path = os.path.join(archive_dir, vid + ".mp4") if vid else ""
        exp = it.get("duration")
        if not exp and it.get("frames"):
            try:
                exp = float(it.get("frames")) / 24.0  # 合成按 24fps 出片，没有显式时长时按帧数折算
            except (TypeError, ValueError):
                exp = None
        res = analyze_clip(cfg, path, expected_duration=exp)
        shots[shot] = {"vid": vid, **res}
        if res.get("status") != "ok":
            bad.append({
                "shot": shot, "vid": vid, "status": res.get("status"),
                "defects": [d.get("code") for d in (res.get("defects") or [])],
                "message": "；".join(str(d.get("message") or "") for d in (res.get("defects") or []) if d.get("message")),
            })
    return {"checked": len(shots), "ok": len(shots) - len(bad), "bad": bad, "shots": shots}