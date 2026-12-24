# -*- coding: utf-8 -*-
"""合成字幕：本地 ASR 逐镜对齐 → 使用分镜 dialogue 原文生成 ASS/SRT。

字幕正文永远取分镜的 ``dialogue`` 字段，ASR 只负责找语音的起止时间：
- 优先用 faster-whisper（small/int8/CPU）逐镜识别，把识别字与台词字做序列匹配；
- 识别质量差/匹配不上时，回退到提示词 ``<d>`` 前的名义时间码 + 语速估算；
- 对齐结果按「视频 vid + 台词文本 + 名义时间」缓存到项目 compose 目录。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import os
import re
import subprocess
import threading
import time
import unicodedata

from ..core import paths as _paths
from ..core.runtime import log
from .story import _project_dir, load_story_project, normalize_story_project

ASR_MODEL_NAME = "small"
ASR_MODEL_REPO = "models--Systran--faster-whisper-small"
ALIGN_VERSION = "fw-small-int8-align-v1"
MAX_CUE_CHARS = 16
MIN_CUE_DUR = 0.8
ASR_BEAM_SIZE = 3

_ASR_LOCK = threading.Lock()
_ASR_STATE = {"model": None, "error": "", "loaded": False}

_CJK_RE = re.compile(r"[0-9a-z\u4e00-\u9fff]")
_DIALOGUE_RE = re.compile(r"<d>(.*?)</d>", re.S)
_TIME_RE = re.compile(r"(\d+(?:\.\d+)?)\s*s")
_SPLIT_PUNCT = "，。！？；：、,.!?;:"
_STRIP_TAIL = "，。；：、,.;: \t\r\n"
_QUOTES = "“”\"'「」『』"


def _align_norm(text: str) -> str:
    """只保留用于对齐的字符：中文/字母/数字，统一小写。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return "".join(_CJK_RE.findall(s))


def _display_clean(text: str) -> str:
    s = str(text or "").strip()
    if len(s) >= 2 and s[0] in _QUOTES and s[-1] in _QUOTES:
        s = s[1:-1].strip()
    return s


def parse_nominal_times(prompt: str, n_lines: int):
    """从提示词按顺序提取每个 ``<d>`` 前最近的时间码（秒）。缺失返回 None。"""
    times = []
    prev = 0
    for m in _DIALOGUE_RE.finditer(str(prompt or "")):
        pre = str(prompt)[prev:m.start()]
        ms = _TIME_RE.findall(pre)
        try:
            times.append(float(ms[-1]) if ms else None)
        except (TypeError, ValueError):
            times.append(None)
        prev = m.end()
    if len(times) < n_lines:
        times.extend([None] * (n_lines - len(times)))
    return times[:n_lines]


def split_text_chunks(text: str, max_chars: int = MAX_CUE_CHARS):
    """按标点把台词拆成不超过 max_chars 的字幕块，去掉块尾逗号/句号，保留问号感叹号。"""
    raw = _display_clean(text)
    if not raw:
        return []
    parts, buf = [], ""
    for ch in raw:
        buf += ch
        if ch in _SPLIT_PUNCT:
            if buf.strip():
                parts.append(buf.strip())
            buf = ""
    if buf.strip():
        parts.append(buf.strip())
    if not parts:
        parts = [raw]

    def _split_long(part: str):
        p = part.strip()
        if len(p) <= max_chars:
            return [p]
        n = int(math.ceil(len(p) / float(max_chars)))
        size = int(math.ceil(len(p) / float(n)))
        return [p[i:i + size].strip() for i in range(0, len(p), size) if p[i:i + size].strip()]

    chunks, cur = [], ""
    for part in parts:
        for piece in _split_long(part):
            if not cur:
                cur = piece
            elif len(cur) + len(piece) <= max_chars:
                cur += piece
            else:
                chunks.append(cur)
                cur = piece
    if cur:
        chunks.append(cur)
    out = []
    for c in chunks:
        c = c.strip().rstrip(_STRIP_TAIL).strip()
        if c:
            out.append(c)
    return out


def _wrap_text(text: str, max_line: int):
    """按画布宽度把单条字幕折成最多两行。"""
    s = str(text or "")
    max_line = max(6, int(max_line))
    if len(s) <= max_line:
        return [s]
    lines = []
    rest = s
    while len(rest) > max_line and len(lines) < 2:
        cut = max_line
        # 优先在标点/空格处断行，避免把词拆得太生硬
        window = rest[:max_line + 1]
        for i in range(min(len(window) - 1, max_line), max(2, max_line // 2), -1):
            if window[i - 1] in _SPLIT_PUNCT + "—… ":
                cut = i
                break
        lines.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        lines.append(rest)
    if len(lines) > 2:
        lines = [lines[0], "".join(lines[1:])]
    return lines


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, float(t)) * 100))
    h = cs // 360000
    m = (cs // 6000) % 60
    s = (cs // 100) % 60
    c = cs % 100
    return "%d:%02d:%02d.%02d" % (h, m, s, c)


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, float(t)) * 1000))
    h = ms // 3600000
    m = (ms // 60000) % 60
    s = (ms // 1000) % 60
    r = ms % 1000
    return "%02d:%02d:%02d,%03d" % (h, m, s, r)


def _ass_escape(text: str) -> str:
    return str(text or "").replace("\\", "\\\\").replace("{", "｛").replace("}", "｝")


def write_ass_srt(cues, width: int, height: int, ass_path: str, srt_path: str):
    """把绝对时间线的字幕写成 ASS（白字黑边/底部安全区）与 SRT。"""
    w0 = max(2, int(width or 736))
    h0 = max(2, int(height or 1312))
    font_size = max(26, min(76, int(round(w0 * 0.052))))
    margin_lr = max(22, int(round(w0 * 0.048)))
    margin_v = max(48, int(round(h0 * 0.098)))
    outline = max(2, int(round(font_size / 14.0)))
    shadow = max(1, int(round(font_size / 38.0)))
    spacing = round(font_size * 0.03, 1)
    max_line = max(8, int((w0 - margin_lr * 2) / (font_size * 1.04)))

    rows = []
    for c in cues or []:
        text = str(c.get("text") or "").strip()
        start, end = float(c.get("start") or 0), float(c.get("end") or 0)
        if not text or end - start < 0.08:
            continue
        rows.append((start, end, _wrap_text(text, max_line)))

    os.makedirs(os.path.dirname(os.path.abspath(ass_path)), exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(srt_path)), exist_ok=True)

    ass_head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: %d" % w0,
        "PlayResY: %d" % h0,
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Microsoft YaHei,%d,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,%.1f,0,1,%d,%d,2,%d,%d,%d,1"
        % (font_size, spacing, outline, shadow, margin_lr, margin_lr, margin_v),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ass_lines = list(ass_head)
    srt_lines = []
    for idx, (start, end, lines) in enumerate(rows, 1):
        ass_text = "\\N".join(_ass_escape(x) for x in lines)
        ass_lines.append("Dialogue: 0,%s,%s,Default,,0,0,0,,%s" % (_ass_time(start), _ass_time(end), ass_text))
        srt_lines.append(str(idx))
        srt_lines.append("%s --> %s" % (_srt_time(start), _srt_time(end)))
        srt_lines.extend(lines)
        srt_lines.append("")

    tmp_a, tmp_s = ass_path + ".tmp", srt_path + ".tmp"
    with open(tmp_a, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(ass_lines) + "\n")
    with open(tmp_s, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(srt_lines).rstrip() + "\n")
    os.replace(tmp_a, ass_path)
    os.replace(tmp_s, srt_path)


def _model_root(cfg: dict) -> str:
    raw = (cfg or {}).get("paths") if isinstance((cfg or {}).get("paths"), dict) else None
    try:
        layout = _paths.resolve_paths(raw)
        root = layout["state"] / "subtitle_models"
    except Exception:
        root = _paths.ROOT / "workspace" / "state" / "subtitle_models"
    os.makedirs(str(root), exist_ok=True)
    return str(root)


def _find_local_model(root: str) -> str:
    base = os.path.join(root, ASR_MODEL_REPO, "snapshots")
    if not os.path.isdir(base):
        return ""
    cands = []
    for name in os.listdir(base):
        d = os.path.join(base, name)
        if os.path.isfile(os.path.join(d, "model.bin")):
            try:
                cands.append((os.path.getmtime(d), d))
            except OSError:
                cands.append((0, d))
    if not cands:
        return ""
    cands.sort(reverse=True)
    return cands[0][1]


def _ensure_model(cfg: dict):
    """懒加载 faster-whisper small 模型；不可用时返回 None 并记录原因。"""
    with _ASR_LOCK:
        if _ASR_STATE["loaded"]:
            return _ASR_STATE["model"]
        _ASR_STATE["loaded"] = True
        try:
            from faster_whisper import WhisperModel  # 延迟导入，未安装也不影响普通合成
            root = _model_root(cfg)
            local_dir = _find_local_model(root)
            if not local_dir:
                raise RuntimeError("未找到本地 whisper small 模型（%s）" % os.path.join(root, ASR_MODEL_REPO))
            threads = max(2, min(8, (os.cpu_count() or 4) // 2))
            _ASR_STATE["model"] = WhisperModel(
                local_dir, device="cpu", compute_type="int8",
                cpu_threads=threads, num_workers=1, local_files_only=True,
            )
            log("  [subtitle] 已加载本地 ASR 模型：%s" % os.path.basename(local_dir)[:12])
        except Exception as exc:
            _ASR_STATE["error"] = str(exc)
            _ASR_STATE["model"] = None
            log("  [subtitle] ASR 模型不可用，改用提示词时间兜底：%s" % exc)
        return _ASR_STATE["model"]


def _load_audio_16k(ff: str, path: str):
    if not ff:
        raise RuntimeError("找不到 ffmpeg")
    cmd = [ff, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"]
    kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, **kwargs)
    if r.returncode != 0:
        raise RuntimeError("音频解码失败：" + (r.stderr or b"").decode("utf-8", "replace")[-200:])
    import numpy as np
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def _transcribe_words(cfg: dict, ff: str, path: str, prompt: str):
    """返回 (ok, words, error)。ok=True 表示 ASR 引擎成功运行（即使没识别到词）。"""
    model = _ensure_model(cfg)
    if model is None:
        return False, [], _ASR_STATE.get("error") or "ASR 模型不可用"
    try:
        audio = _load_audio_16k(ff, path)
        if audio.size == 0:
            return True, [], ""
        with _ASR_LOCK:
            segments, _info = model.transcribe(
                audio,
                language="zh",
                beam_size=ASR_BEAM_SIZE,
                word_timestamps=True,
                vad_filter=True,
                initial_prompt=prompt or None,
                condition_on_previous_text=False,
                hallucination_silence_threshold=0.5,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
            )
            words = []
            for seg in segments:
                try:
                    if float(seg.avg_logprob) < -1.0 or float(getattr(seg, "no_speech_prob", 0.0)) > 0.92:
                        continue
                except (TypeError, ValueError):
                    pass
                for w in seg.words or []:
                    try:
                        words.append((str(w.word or ""), float(w.start), float(w.end), float(getattr(w, "probability", 0.0))))
                    except (TypeError, ValueError):
                        continue
        return True, words, ""
    except Exception as exc:
        return False, [], str(exc)


def _chars_from_words(words):
    chars, ts = [], []
    for word, start, end, _prob in words or []:
        norm = _align_norm(word)
        if not norm:
            continue
        start = max(0.0, float(start or 0.0))
        end = max(start + 0.02, float(end or 0.0))
        n = len(norm)
        for i, ch in enumerate(norm):
            chars.append(ch)
            ts.append((start + (end - start) * i / n, start + (end - start) * (i + 1) / n))
    return "".join(chars), ts


def _match_line_in_asr(line_norm: str, rest_chars: str, rest_ts):
    """在剩余识别字里按顺序找一行台词；返回 (start, end, new_cursor) 或 None。"""
    if not line_norm or not rest_chars:
        return None
    sm = difflib.SequenceMatcher(None, line_norm, rest_chars, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size > 0]
    if not blocks:
        return None
    matched = sum(b.size for b in blocks)
    n = len(line_norm)
    ratio = matched / float(n)
    need = 1.0 if n <= 2 else (0.75 if n <= 3 else (0.6 if n <= 6 else 0.5))
    if ratio + 1e-9 < need:
        return None
    # 用匹配块覆盖到的第一个/最后一个识别字的时间
    first_j = min(b.b for b in blocks)
    last_j = max(b.b + b.size - 1 for b in blocks)
    if last_j >= len(rest_ts):
        last_j = len(rest_ts) - 1
    if first_j > last_j:
        return None
    start = float(rest_ts[first_j][0])
    end = float(rest_ts[last_j][1])
    new_cursor = last_j + 1
    return start, end, new_cursor


def _fix_line_spans(spans, dur: float):
    """保证多句时间不重叠、都在片段内。spans: [(start, end, matched_bool), ...]"""
    n = len(spans)
    if not n or dur <= 0:
        return []
    max_t = max(0.1, dur - 0.05)
    norm = []
    for s, e, ok in spans:
        s = max(0.05, min(float(s), max_t - 0.1))
        e = max(s + 0.25, min(float(e), max_t))
        norm.append([s, e, ok])
    # 向后推，避免当前句早于上一句结束
    for i in range(1, n):
        if norm[i][0] < norm[i - 1][1] + 0.06:
            norm[i][0] = norm[i - 1][1] + 0.06
        if norm[i][0] >= max_t:
            norm[i][0] = max(0.05, max_t - 0.3)
        if norm[i][1] <= norm[i][0]:
            norm[i][1] = min(max_t, norm[i][0] + 0.4)
    # 向前收尾，避免压到下一句开头
    for i in range(n - 2, -1, -1):
        limit = norm[i + 1][0] - 0.06
        if norm[i][1] > limit:
            norm[i][1] = max(norm[i][0] + 0.25, limit)
    # 最后一句不得超出片尾
    if norm[-1][1] > max_t:
        norm[-1][1] = max_t
        if norm[-1][0] > max_t - 0.2:
            norm[-1][0] = max(0.05, max_t - 0.4)
    return [(a, b, c) for a, b, c in norm if b - a >= 0.1]


def _allocate_chunks(start: float, end: float, chunks):
    n = len(chunks)
    total = max(0.15, end - start)
    if n <= 1:
        return [(start, end, chunks[0])] if chunks else []
    weights = [max(1, len(_align_norm(c))) for c in chunks]
    min_d = min(MIN_CUE_DUR, total / n)
    fixed = {}
    rem_total, rem_weight = total, float(sum(weights))
    while True:
        rest = [i for i in range(n) if i not in fixed]
        if not rest:
            break
        raw = {i: rem_total * weights[i] / max(1e-6, rem_weight) for i in rest}
        low = min(rest, key=lambda i: raw[i])
        if raw[low] >= min_d - 1e-6 or len(rest) == 1:
            for i in rest:
                fixed[i] = max(0.08, raw[i])
            break
        fixed[low] = min_d
        rem_total -= min_d
        rem_weight -= weights[low]
        if rem_total <= 0.05:
            for i in range(n):
                if i not in fixed:
                    fixed[i] = 0.08
            break
    # 归一化，防止浮点误差导致总长跑偏
    ssum = sum(fixed.get(i, 0.08) for i in range(n)) or 1.0
    durs = [max(0.08, fixed.get(i, 0.08)) * total / ssum for i in range(n)]
    out, t = [], start
    gap = 0.03 if total / n > 0.5 else 0.0
    for i, ch in enumerate(chunks):
        d = durs[i]
        c_start = t
        c_end = end if i == n - 1 else t + d - gap
        if c_end - c_start >= 0.08:
            out.append((c_start, c_end, ch))
        t += d
    return out


def align_dialogue(lines, prompt: str, dur: float, asr_chars: str, asr_ts):
    """把分镜台词对齐到片段内时间线。返回 (cues, meta)。

    cues 是相对片头的时间：``[{start,end,text}]``。ASR 命中不足的句子按提示词时间兜底。
    """
    lines = [_display_clean(x) for x in (lines or []) if _display_clean(x)]
    if not lines or dur <= 0:
        return [], {"matched_lines": 0, "fallback_lines": 0}
    nominal = parse_nominal_times(prompt, len(lines))
    cursor = 0
    raw_spans, matched_flags = [], []
    for i, text in enumerate(lines):
        norm = _align_norm(text)
        hit = None
        if asr_chars and asr_ts and cursor < len(asr_chars):
            hit = _match_line_in_asr(norm, asr_chars[cursor:], asr_ts[cursor:])
        if hit:
            s0, e0, used = hit
            cursor += used
            start = max(0.05, s0 - 0.05)
            end = min(dur - 0.05, e0 + 0.15)
            raw_spans.append((start, end, True))
            matched_flags.append(True)
        else:
            ts = nominal[i] if i < len(nominal) else None
            if ts is None:
                ts = (raw_spans[-1][1] + 0.15) if raw_spans else 0.6
            start = max(0.05, float(ts))
            est = max(1.1, len(norm) / 4.2 + 0.35)
            end = start + est
            # 下一句有名义时间时，不越过下一句起点
            nxt = next((nominal[j] for j in range(i + 1, len(lines)) if nominal[j] is not None), None)
            if nxt is not None and end > nxt - 0.1:
                end = max(start + 0.55, nxt - 0.1)
            end = min(dur - 0.05, end)
            raw_spans.append((start, end, False))
            matched_flags.append(False)

    spans = _fix_line_spans(raw_spans, dur)
    cues = []
    for i, (start, end, ok) in enumerate(spans):
        chunks = split_text_chunks(lines[i])
        for cs, ce, text in _allocate_chunks(start, end, chunks):
            cues.append({"start": round(max(0.0, cs), 3), "end": round(max(cs + 0.05, ce), 3), "text": text})
    matched_lines = sum(1 for x in matched_flags if x)
    return cues, {"matched_lines": matched_lines, "fallback_lines": len(lines) - matched_lines}


def _load_cache(cache_path: str):
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and isinstance(d.get("entries"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"version": 1, "entries": {}}


def _save_cache(cache_path: str, cache: dict):
    try:
        entries = cache.get("entries") or {}
        if len(entries) > 1200:
            ordered = sorted(entries.items(), key=lambda kv: float((kv[1] or {}).get("updated_at") or 0), reverse=True)
            cache["entries"] = dict(ordered[:900])
        os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
        tmp = cache_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, cache_path)
    except OSError:
        pass


def _cache_key(vid: str, lines, nominal) -> str:
    raw = json.dumps({"v": ALIGN_VERSION, "vid": vid, "lines": lines, "nominal": nominal}, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def build_subtitles(cfg: dict, pid: str, plan, infos, width: int, height: int,
                    ass_path: str, srt_path: str, proj: dict | None = None,
                    progress_cb=None, check_cancel=None):
    """为一次合成计划构建字幕文件（ass_path/srt_path），并返回字幕统计信息。

    plan 是 compose 的镜头条目；infos 与 plan 一一对应，含 duration。
    """
    if proj is None:
        proj = normalize_story_project(load_story_project(pid))
    dia_map = {}
    for sc in proj.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for sh in sc.get("shots") or []:
            if not isinstance(sh, dict) or not sh.get("id"):
                continue
            ds = sh.get("dialogue") or []
            if isinstance(ds, str):
                ds = [{"text": ds}]
            lines = []
            for d in ds:
                t = d.get("text") if isinstance(d, dict) else d
                if str(t or "").strip():
                    lines.append(_display_clean(str(t)))
            dia_map[str(sh.get("id")).strip().upper()] = {
                "lines": lines, "prompt": str(sh.get("prompt") or ""),
            }

    offsets, acc = [], 0.0
    for info in infos:
        offsets.append(acc)
        acc += max(0.05, float((info or {}).get("duration") or 0))
    total_dur = acc

    cache_path = os.path.join(_project_dir(pid), "compose", "subtitle_cache.json")
    cache = _load_cache(cache_path)
    entries = cache["entries"]

    from .archive import archive_dir, find_ffmpeg
    ff = find_ffmpeg(cfg)
    ad = archive_dir(cfg)

    work = []
    for idx, it in enumerate(plan):
        sid = str(it.get("shot") or "").strip().upper()
        d = dia_map.get(sid)
        if d and d["lines"]:
            work.append((idx, it, d))

    cues_all = []
    asr_shots = fallback_shots = cached_shots = matched_lines_total = 0
    warnings = []
    asr_error = ""
    cache_dirty = False
    n_work = len(work)
    if progress_cb:
        progress_cb(0, n_work, "字幕对齐")

    for wi, (idx, it, d) in enumerate(work):
        if check_cancel:
            check_cancel()
        lines, prompt = d["lines"], d["prompt"]
        nominal = parse_nominal_times(prompt, len(lines))
        vid = str(it.get("vid") or "")
        key = _cache_key(vid, lines, nominal)
        ent = entries.get(key)
        dur = max(0.05, float((infos[idx] or {}).get("duration") or 0))
        if isinstance(ent, dict) and isinstance(ent.get("cues"), list):
            cues = ent["cues"]
            m_lines = int(ent.get("matched_lines") or 0)
            f_lines = int(ent.get("fallback_lines") or 0)
            cached_shots += 1
        else:
            if progress_cb:
                progress_cb(wi, n_work, "识别台词 %s" % (it.get("shot") or vid))
            asr_chars, asr_ts = "", []
            ok, words, err = _transcribe_words(cfg, ff, os.path.join(ad, vid + ".mp4"), " ".join(lines))
            if not ok:
                asr_error = err or asr_error
            else:
                asr_chars, asr_ts = _chars_from_words(words)
            cues, meta = align_dialogue(lines, prompt, dur, asr_chars, asr_ts)
            m_lines, f_lines = meta["matched_lines"], meta["fallback_lines"]
            if ok:
                entries[key] = {"cues": cues, "matched_lines": m_lines, "fallback_lines": f_lines,
                                "vid": vid, "updated_at": int(time.time())}
                cache_dirty = True
        asr_shots += 1 if m_lines > 0 else 0
        fallback_shots += 1 if f_lines > 0 else 0
        matched_lines_total += m_lines
        off = offsets[idx]
        for c in cues:
            try:
                st = max(0.0, float(c.get("start") or 0) + off)
                en = max(st + 0.05, float(c.get("end") or 0) + off)
                txt = str(c.get("text") or "").strip()
            except (TypeError, ValueError):
                continue
            if txt and st < total_dur - 0.05:
                cues_all.append({"start": round(st, 3), "end": round(min(en, max(st + 0.05, total_dur - 0.05)), 3),
                                 "text": txt})
        if progress_cb:
            progress_cb(wi + 1, n_work, "字幕对齐 %s" % (it.get("shot") or ""))

    if cache_dirty:
        _save_cache(cache_path, cache)

    if asr_error and not _ASR_STATE.get("model"):
        warnings.append("ASR 模型不可用，已按提示词时间兜底：%s" % asr_error)
    if fallback_shots:
        warnings.append("%d 个镜头的语音识别置信度不足，部分或全部字幕按提示词时间兜底" % fallback_shots)

    # 按时间排序并消除极端重叠（正常对齐已保证；跨镜头拼接处再兜底一次）
    cues_all.sort(key=lambda c: (c["start"], c["end"]))
    for i in range(1, len(cues_all)):
        if cues_all[i]["start"] < cues_all[i - 1]["end"] - 0.02:
            prev_start = cues_all[i - 1]["start"]
            cues_all[i]["start"] = round(max(prev_start + 0.05, cues_all[i - 1]["end"] - 0.02), 3)
        if cues_all[i]["end"] <= cues_all[i]["start"] + 0.05:
            cues_all[i]["end"] = round(cues_all[i]["start"] + 0.2, 3)

    total_lines = sum(len(d["lines"]) for _, _, d in work)
    meta = {
        "enabled": True,
        "count": len(cues_all),
        "dialogue_shots": n_work,
        "asr_shots": asr_shots,
        "fallback_shots": fallback_shots,
        "cached_shots": cached_shots,
        "fallback_lines": max(0, total_lines - matched_lines_total),
        "warnings": warnings,
    }

    if cues_all:
        write_ass_srt(cues_all, width, height, ass_path, srt_path)
    else:
        for p in (ass_path, srt_path):
            try:
                os.remove(p)
            except OSError:
                pass
    return {"ass_written": bool(cues_all), "cues": cues_all, "meta": meta}