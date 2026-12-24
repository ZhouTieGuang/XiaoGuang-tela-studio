"""合成计划纯函数：范围归一化、镜头清单、合成指纹、ffmpeg concat 命令构造。"""
import hashlib
import json
import re


def normalize_compose_scope(scope) -> str:
    """合成范围：all=全部场次；S01 等=单场。非法字符返回空串。"""
    s = str(scope or "").strip()
    if not s or s.lower() in ("all", "__all__", "*"):
        return "all"
    if not re.match(r"^[A-Za-z0-9_-]{1,32}$", s):
        return ""
    return s.upper()


def compose_shot_list(proj: dict, scope: str = "all"):
    """按 scenes -> shots 顺序列出镜头及已选成片 vid（shot_media 键统一大写匹配）。
    scope=all 全部场次；scope=S01 只列该场。"""
    want = normalize_compose_scope(scope) or "all"
    media_map = {}
    for k, v in (proj.get("shot_media") or {}).items():
        if isinstance(v, dict):
            media_map[str(k).strip().upper()] = v
    out = []
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        sc_id = str(sc.get("id") or "").strip()
        if want != "all" and sc_id.upper() != want:
            continue
        for s in sc.get("shots") or []:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            sid = str(s.get("id")).strip().upper()
            item = media_map.get(sid) or {}
            picked = str(item.get("picked") or "").strip()
            out.append({"shot": sid, "scene": sc_id, "title": str(s.get("title") or ""),
                        "frames": s.get("frames") or 0, "vid": picked})
    return out


def compose_fingerprint(shots):
    raw = json.dumps([[x["shot"], x["vid"]] for x in shots], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def compose_scope_exists(proj: dict, scope: str) -> bool:
    if scope == "all":
        return True
    for sc in proj.get("scenes") or []:
        if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == scope:
            return True
    return False


def build_concat_command(ff: str, paths, infos, out_path: str, fps: int = 24, ass_name: str = ""):
    """构造「多段成片规范化为同分辨率/24fps/48k 立体声后 concat」的 ffmpeg 命令。

    infos 来自 probe_media：{"duration", "width", "height", "has_audio"}。
    ass_name 非空时在 concat 后对视频流烧录 ASS 字幕（调用方需把 cwd 设为 ASS 所在目录，
    这里只传相对文件名，避免 Windows 盘符冒号在 filtergraph 里的转义问题）。
    返回 {"cmd", "width", "height", "total_duration", "fps"}。
    """
    total = len(paths)
    if total == 0 or len(infos) != total:
        raise ValueError("paths 与 infos 数量不一致或为空")
    w0 = int(infos[0]["width"]) // 2 * 2
    h0 = int(infos[0]["height"]) // 2 * 2
    total_dur = sum(max(0.05, float(x["duration"] or 0)) for x in infos)
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
    for p in paths:
        cmd += ["-i", p]
    fc, pairs = [], []
    for idx, info in enumerate(infos):
        d = max(0.05, float(info["duration"] or 0))
        fc.append("[%d:v:0]scale=%d:%d:force_original_aspect_ratio=decrease,"
                  "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,fps=%d,setsar=1,format=yuv420p[v%d]"
                  % (idx, w0, h0, w0, h0, fps, idx))
        if info.get("has_audio"):
            fc.append("[%d:a:0]aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo[a%d]"
                      % (idx, idx))
        else:
            fc.append("anullsrc=r=48000:cl=stereo,atrim=0:%.3f,asetpts=PTS-STARTPTS[a%d]" % (d, idx))
        pairs.append("[v%d][a%d]" % (idx, idx))
    if ass_name:
        fc.append("%sconcat=n=%d:v=1:a=1[catv][outa]" % ("".join(pairs), total))
        fc.append("[catv]ass=filename=%s[outv]" % ass_name)
    else:
        fc.append("%sconcat=n=%d:v=1:a=1[outv][outa]" % ("".join(pairs), total))
    cmd += ["-filter_complex", ";".join(fc), "-map", "[outv]", "-map", "[outa]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", out_path]
    return {"cmd": cmd, "width": w0, "height": h0, "total_duration": total_dur, "fps": fps}