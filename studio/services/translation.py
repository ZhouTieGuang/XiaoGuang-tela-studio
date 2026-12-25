# -*- coding: utf-8 -*-
"""提示词中译英发送层：中文源稿保留在项目里，提交给模型前生成英文发送稿。

设计要点：
- 视频（MiniMax-H3 / Tela Ref2VA）：严格六段结构；结构头、<Subject N>、<Picture K>、
  (S#)、[Shot N]、时间码、retention 动词与 <d>...</d> 原始台词由代码保留/保护，只翻译自然语言；
  --first-frame 硬首帧不占 <Picture K> 槽位，发送稿会移除尾帧的 <Picture>/<Subject> 引用；
- 图片（Ideogram 4.6）：翻译为自然英文句子，不加六段结构、不加 <Picture K>，画幅交给 --size；
- 缓存：按块/行/段落缓存到 workspace/state/translation_cache.json，未改动块直接复用；
- 失败不缓存，翻译后做结构/标签/中文残留检查，失败阻止发送（不静默发送中文）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import time

from ..core.runtime import RT
from ..domain.storyboard.schema import PROMPT_SECTIONS
from ..domain.text.json_salvage import extract_json
from .llm import llm_cfg, llm_stream_events

TRANSLATION_VERSION = "2026-12-25.2"
_CACHE_FILE = "translation_cache.json"
_CACHE_MAX_ENTRIES = 4000
_CACHE_LOCK = threading.Lock()

_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_DIALOGUE_RE = re.compile(r"<d>.*?</d>", re.S)

# 常见专名，保证跨镜一致；其他中文专名交给模型按标准拼音处理
_GLOBAL_GLOSSARY = {
    "刘备": "Liu Bei",
    "关羽": "Guan Yu",
    "张飞": "Zhang Fei",
    "桃园": "Peach Garden",
    "桃园结义": "the Oath of the Peach Garden",
    "涿郡": "Zhuo Commandery",
    "黄巾": "Yellow Turbans",
    "汉室": "the Han dynasty",
}

_TOKEN_PATTERNS = [
    r"<d>.*?</d>",
    r"<Subject\s+\d+>",
    r"<Picture\s+\d+>",
    r"<Scene\s+\d+>",
    r"\(S\d+\)",
    r"\[Shot\s+\d+\]",
    r"\[(?:reference generation|keyframe completion[^\]]*|audio reference[^\]]*)\]",
    r"(?<![\d.])\d+(?:\.\d+)?s\b",
    r"\b(?:fully_preserved|partially_preserved|attribute_transfer|weak_reference|newly_generated|"
    r"fully_copy|partially_copy)\b",
]
_QUOTE_PATTERNS = [r'"[^"\n]*"', r"“[^”\n]*”"]


class TranslationError(RuntimeError):
    """翻译失败或结果未通过结构检查；调用方应阻止发送。"""


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
def cache_path() -> str:
    state_dir = str(getattr(RT, "state_dir", "") or "")
    if not state_dir:
        state_dir = os.path.join(str(getattr(RT, "projects_dir", ""), "").rsplit("projects", 1)[0], "state")
    return os.path.join(state_dir, _CACHE_FILE)


def _cache_load_unlocked() -> dict:
    path = cache_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "entries": {}}


def _cache_get_many(keys: list[str]) -> dict[str, str]:
    if not keys:
        return {}
    with _CACHE_LOCK:
        data = _cache_load_unlocked()
    entries = data.get("entries") or {}
    out = {}
    for k in keys:
        ent = entries.get(k)
        if isinstance(ent, dict) and isinstance(ent.get("text"), str):
            out[k] = ent["text"]
        elif isinstance(ent, str):
            out[k] = ent
    return out


def _cache_put_many(items: dict[str, str]) -> None:
    if not items:
        return
    with _CACHE_LOCK:
        data = _cache_load_unlocked()
        entries = data.setdefault("entries", {})
        now = time.time()
        for k, text in items.items():
            entries[k] = {"text": str(text), "ts": now}
        if len(entries) > _CACHE_MAX_ENTRIES:
            ordered = sorted(entries.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
            for k, _v in ordered[: len(entries) - _CACHE_MAX_ENTRIES]:
                entries.pop(k, None)
        path = cache_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            # 缓存落盘失败不影响本次翻译结果返回
            pass


# ---------------------------------------------------------------------------
# 保护占位符与基础校验
# ---------------------------------------------------------------------------
def _placeholder_re(protect_quotes: bool = False):
    pats = list(_TOKEN_PATTERNS)
    if protect_quotes:
        pats = _QUOTE_PATTERNS + pats
    return re.compile("|".join("(?:%s)" % p for p in pats), re.S)


def _protect_tokens(text: str, protect_quotes: bool = False) -> tuple[str, list[str]]:
    mapping: list[str] = []
    rx = _placeholder_re(protect_quotes=protect_quotes)

    def repl(m):
        mapping.append(m.group(0))
        return "[[T%d]]" % (len(mapping) - 1)

    return rx.sub(repl, str(text or "")), mapping


def _restore_tokens(translated: str, mapping: list[str]) -> str | None:
    text = str(translated or "")
    found = re.findall(r"\[\[T(\d+)\]\]", text)
    try:
        nums = [int(x) for x in found]
    except ValueError:
        return None
    if sorted(nums) != list(range(len(mapping))):
        return None
    return re.sub(r"\[\[T(\d+)\]\]", lambda m: mapping[int(m.group(1))], text)


def _has_han_outside_dialogue(text: str, allow_quoted: bool = False) -> bool:
    s = _DIALOGUE_RE.sub("", str(text or ""))
    if allow_quoted:
        s = re.sub(r'"[^"\n]*"', "", s)
        s = re.sub(r"“[^”\n]*”", "", s)
    return bool(_HAN_RE.search(s))


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


# ---------------------------------------------------------------------------
# 项目上下文 / 词汇表
# ---------------------------------------------------------------------------
def _project_terms(project: dict | None) -> tuple[dict, list]:
    """返回 (glossary, proper_names)；只用于翻译一致性，不改动项目数据。"""
    glossary = dict(_GLOBAL_GLOSSARY)
    names: list[str] = []
    proj = project if isinstance(project, dict) else {}
    for sp in proj.get("speakers") or []:
        if not isinstance(sp, dict):
            continue
        nm = str(sp.get("name") or "").strip()
        if nm and nm not in names:
            names.append(nm)
    assets = proj.get("assets") if isinstance(proj.get("assets"), dict) else {}
    for g in ("characters", "props", "scenes"):
        for a in assets.get(g) or []:
            if not isinstance(a, dict):
                continue
            nm = str(a.get("name") or "").strip()
            if nm and nm not in names:
                names.append(nm)
    return glossary, names


def _context_info(project: dict | None) -> dict:
    glossary, names = _project_terms(project)
    proj = project if isinstance(project, dict) else {}
    return {
        "glossary": glossary,
        "proper_names": names,
        "project_title": str(proj.get("title") or proj.get("name") or "")[:80],
        "project_theme": str(proj.get("theme") or "")[:200],
    }


def _context_sig(project: dict | None) -> str:
    info = _context_info(project)
    raw = json.dumps(info, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _cache_key(kind: str, text: str, model_sig: str, context_sig: str) -> str:
    raw = "\x1f".join([TRANSLATION_VERSION, kind, model_sig, context_sig, str(text)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# LLM 批量翻译
# ---------------------------------------------------------------------------
_SYSTEM_VIDEO = """You are an expert English translator for MiniMax-H3 / Tela Ref2VA video generation prompts.
Translate each Chinese block into clear, precise, natural English for video generation.
STRICT RULES:
- Placeholders like [[T0]], [[T1]] are protected tokens (tags, timecodes, retention verbs, and original-language dialogue). Keep every placeholder EXACTLY as written, once each; never translate, delete, duplicate, reorder or alter a placeholder.
- Do not translate content inside <d>...</d>; it is protected as a placeholder and must stay in its original language.
- Preserve meaning, subject identity, screen direction, camera movement, timing, physical reactions, props, lighting, atmosphere and sound details. Do not add or omit content.
- Do not write explanations, notes, headings, quotes or markdown. Output English only; no Chinese characters may remain outside placeholders.
- Use standard pinyin for Chinese proper names (surname + given name, e.g. Liu Bei, Guan Yu, Zhang Fei). Follow the glossary and proper-name list consistently.
- Keep the tone concise and production-ready; avoid vague buzzwords not present in the source.
Return ONLY a JSON object: {"translations": {"b0": "...", "b1": "..."}}."""

_SYSTEM_IMAGE = """You are an expert English prompt writer for the Ideogram 4.6 image generation model.
Translate each Chinese block into clear, natural English sentences describing exactly what should appear in the image.
STRICT RULES:
- Placeholders like [[T0]], [[T1]] are protected tokens. Keep every placeholder EXACTLY as written, once each; never translate, delete, duplicate, reorder or alter a placeholder.
- Do NOT use MiniMax-H3 six-section formatting, do NOT add <Picture 1> or <Subject 1> tags, and do NOT write negative prompts or resolution/frame-size instructions; the model receives size separately.
- Describe only what should appear: subject appearance, clothing, materials, pose, composition, environment, lighting, camera/lens, art style and texture, faithfully preserving the source.
- Exact visible text in quotes is protected as a placeholder; keep it unchanged.
- Do not write explanations, notes, headings, quotes wrapping the whole answer, or markdown. Output English only; no Chinese characters may remain outside placeholders.
- Use natural pinyin for Chinese proper names and consistent terminology from the glossary.
Return ONLY a JSON object: {"translations": {"b0": "...", "b1": "..."}}."""


def _llm_mock(cfg: dict) -> bool:
    try:
        return llm_cfg(cfg).get("provider") == "mock"
    except Exception:
        return False


def _complete_once(llm: dict, messages: list[dict], max_tokens: int, json_mode: bool, timeout: float) -> str:
    text = ""
    err = ""
    for ev in llm_stream_events(llm, messages, temperature=0.2, max_tokens=max_tokens,
                                 effort="none", json_mode=json_mode, timeout=timeout):
        if ev.get("error"):
            err = str(ev.get("error"))
            break
        if ev.get("note") == "truncated":
            raise TranslationError("英文翻译输出被截断（max_tokens 不足）")
        if ev.get("delta"):
            text += str(ev["delta"])
    if err:
        raise TranslationError("LLM 翻译失败：%s" % err)
    if not text.strip():
        raise TranslationError("LLM 翻译未返回内容")
    return text


def _request_translations(llm: dict, items: list[dict], domain: str, context: dict) -> dict:
    """items: [{'id':'b0','text':'已保护占位符的中文'}]；返回 {id: 英文（含占位符）}。"""
    system = _SYSTEM_VIDEO if domain == "video" else _SYSTEM_IMAGE
    total_chars = sum(len(i.get("text") or "") for i in items)
    max_tokens = max(1024, min(8192, 1024 + total_chars * 2))
    user = {
        "task": ("Translate video prompt blocks from Chinese to English." if domain == "video"
                 else "Translate image prompt blocks from Chinese into natural English."),
        "glossary": context.get("glossary") or {},
        "proper_names": context.get("proper_names") or [],
        "project_title": context.get("project_title") or "",
        "project_theme": context.get("project_theme") or "",
        "blocks": {str(it["id"]): str(it["text"]) for it in items},
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]
    json_mode = (llm.get("provider") == "sensenova")
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            raw = _complete_once(llm, messages, max_tokens=max_tokens,
                                 json_mode=(json_mode and attempt == 0), timeout=60.0)
            obj = extract_json(raw)
            trans = obj.get("translations") if isinstance(obj, dict) else None
            if not isinstance(trans, dict):
                # 兼容模型直接把 blocks 映射放在顶层
                if isinstance(obj, dict) and all(str(it["id"]) in obj for it in items):
                    trans = obj
                else:
                    raise ValueError("缺少 translations 对象")
            out = {}
            for it in items:
                key = str(it["id"])
                val = trans.get(key)
                if not isinstance(val, str) or not val.strip():
                    raise ValueError("缺少块 %s 的译文" % key)
                out[key] = val.strip()
            return out
        except Exception as exc:  # noqa: BLE001 - 失败后重试一次
            last_err = exc
            if isinstance(exc, TranslationError) and ("HTTP 401" in str(exc) or "HTTP 403" in str(exc)):
                break
            # 第二次去掉 json_mode，用更直接的用户提醒重试
            if attempt == 0:
                messages = [
                    {"role": "system", "content": system + "\nRespond with valid JSON only."},
                    {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
                ]
    raise TranslationError(str(last_err) if last_err else "LLM 翻译失败")


def _translate_texts(cfg: dict, kind: str, texts: list[str], *, project: dict | None = None,
                     domain: str = "video", protect_quotes: bool = False,
                     allow_quoted_han: bool = False) -> tuple[list[str], dict]:
    """批量翻译自然语言片段；按片段命中缓存，未命中的合并成一次 LLM 请求。"""
    srcs = [str(t or "") for t in texts]
    if not srcs:
        return [], {"cached": 0, "translated": 0, "mock": False}
    llm = llm_cfg(cfg)
    if llm.get("provider") == "mock":
        return srcs, {"cached": len(srcs), "translated": 0, "mock": True}
    if not str(llm.get("api_key") or "").strip():
        raise TranslationError("LLM 未配置 API Key，无法生成英文发送稿；请先在「设置 > LLM」配置")

    model_sig = "%s:%s:%s" % (llm.get("provider") or "", llm.get("model") or "", TRANSLATION_VERSION)
    ctx_sig = _context_sig(project)
    keys = [_cache_key(kind, s, model_sig, ctx_sig) for s in srcs]
    cached = _cache_get_many(keys)
    results: list[str | None] = [None] * len(srcs)
    miss: list[int] = []
    for i, s in enumerate(srcs):
        if not _HAN_RE.search(s):
            results[i] = s
            continue
        if keys[i] in cached:
            results[i] = cached[keys[i]]
        else:
            miss.append(i)

    cached_hits = sum(1 for i, s in enumerate(srcs) if _HAN_RE.search(s) and keys[i] in cached)
    translated_count = 0
    if miss:
        context = _context_info(project)
        pending = list(miss)
        protected: dict[int, tuple[str, list[str]]] = {}
        # 分片请求，避免一次输出过大导致截断
        for start in range(0, len(pending), 40):
            chunk = pending[start:start + 40]
            batch_items = []
            for idx in chunk:
                prot, mapping = _protect_tokens(srcs[idx], protect_quotes=protect_quotes)
                protected[idx] = (prot, mapping)
                batch_items.append({"id": "b%d" % idx, "text": prot})
            # 若单片源文本过长，拆成更小批次
            if sum(len(it["text"]) for it in batch_items) > 3500:
                sub_batches = []
                cur, cur_len = [], 0
                for it in batch_items:
                    if cur and cur_len + len(it["text"]) > 3500:
                        sub_batches.append(cur)
                        cur, cur_len = [], 0
                    cur.append(it)
                    cur_len += len(it["text"])
                if cur:
                    sub_batches.append(cur)
                batches = sub_batches
            else:
                batches = [batch_items]
            for batch in batches:
                unresolved = list(batch)
                for attempt in range(2):
                    if not unresolved:
                        break
                    raw_map = _request_translations(llm, unresolved, domain, context)
                    still = []
                    to_cache: dict[str, str] = {}
                    for it in unresolved:
                        idx = int(str(it["id"])[1:])
                        prot, mapping = protected[idx]
                        restored = _restore_tokens(raw_map.get(it["id"], ""), mapping)
                        bad = restored is None or _has_han_outside_dialogue(restored, allow_quoted=allow_quoted_han)
                        if bad:
                            still.append(it)
                            continue
                        results[idx] = restored
                        to_cache[keys[idx]] = restored
                    if to_cache:
                        _cache_put_many(to_cache)
                        translated_count += len(to_cache)
                    unresolved = still
                if unresolved:
                    sample = (srcs[int(str(unresolved[0]["id"])[1:])] or "")[:60].replace("\n", " ")
                    raise TranslationError("英文翻译结果未通过检查（占位符/标签丢失或仍有中文）：%s" % sample)

    out = [r if r is not None else "" for r in results]
    return out, {"cached": cached_hits, "translated": translated_count, "mock": False}


# ---------------------------------------------------------------------------
# 六段结构解析 / 组装
# ---------------------------------------------------------------------------
_SECTION_NAMES = tuple(PROMPT_SECTIONS)
_SECTION_LINE_RE = re.compile(
    r"(?m)^[ \t]*(subject_definitions:|summary:|retention_analysis:|detailed_description:|"
    r"overall_soundscape:|non_diegetic_music:)[ \t]*(?:\r?\n)?"
)


def _split_sections(prompt: str) -> tuple[str, list[dict]]:
    """把提示词切成 preamble + [{name, body}]，保留每个 section 的原文 body。"""
    text = str(prompt or "")
    ms = list(_SECTION_LINE_RE.finditer(text))
    if not ms:
        return text, []
    preamble = text[:ms[0].start()]
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        out.append({"name": m.group(1), "body": text[m.end():end].strip("\r\n")})
    return preamble, out


def _assemble_sections(preamble: str, sections: list[dict]) -> str:
    parts = []
    for sec in sections:
        name = sec["name"]
        body = str(sec.get("body") or "")
        if name == "non_diegetic_music:":
            parts.append(name + (" " + body.strip() if body.strip() else " N/A"))
        else:
            parts.append(name + "\n" + body.strip())
    text = "\n\n".join(parts).strip()
    return (str(preamble or "").strip() + "\n" + text).strip() if str(preamble or "").strip() else text


def _has_any_section(prompt: str) -> bool:
    return bool(_SECTION_LINE_RE.search(str(prompt or "")))


def _validate_section_structure(prompt: str, require_all: bool = True) -> list[str]:
    _, sections = _split_sections(prompt)
    issues = []
    names = [s["name"] for s in sections]
    if require_all:
        for sec in _SECTION_NAMES:
            if sec not in names:
                issues.append("缺少 %s 段" % sec.rstrip(":"))
        order = [sec for sec in _SECTION_NAMES if sec in names]
        present = [n for n in names if n in _SECTION_NAMES]
        if present != order:
            issues.append("六段顺序不符合官方顺序")
        for s in sections:
            if not str(s.get("body") or "").strip():
                issues.append("%s 段为空" % s["name"].rstrip(":"))
    return issues


# ---------------------------------------------------------------------------
# 视频：硬首帧引用清理
# ---------------------------------------------------------------------------
_SUBJECT_PREFIX_RE = re.compile(
    r"^(\s*(?:<Subject\s+\d+>|<Scene\s+\d+>)\s*(?:\([^)]*\))?\s*:\s*(?:<Picture\s+\d+>\s*)?)(.*)$", re.S
)


def _infer_tail_slot(prompt: str) -> int:
    text = str(prompt or "")
    m = re.search(r"<Subject\s+\d+>\s*:\s*<Picture\s+(\d+)>[^\n]*(?:本镜硬首帧|上一镜结束帧|硬首帧)", text)
    if m:
        return int(m.group(1))
    m = re.search(r"【首帧约束】[^【\n]*<Picture\s+(\d+)>", text)
    if m:
        return int(m.group(1))
    m = re.search(r"首帧[^\n]*?from\s+<Picture\s+(\d+)>", text)
    if m:
        return int(m.group(1))
    return 0


def strip_first_frame_refs(prompt_zh: str, has_first_frame: bool, tail_slot: int = 0) -> tuple[str, int]:
    """发送稿适配：硬首帧是 --first-frame keyframe，不占 <Picture K> 槽位。

    返回 (清理后的中文源, 推断到的 tail_slot)。项目内可编辑中文稿不改；只用于生成英文发送稿。
    """
    text = str(prompt_zh or "")
    if not has_first_frame:
        return text, int(tail_slot or 0)
    slot = int(tail_slot or 0) or _infer_tail_slot(text)
    subj = slot - 1 if slot > 0 else 0

    def _is_tail_line(line: str) -> bool:
        s = line or ""
        if re.search(r"本镜硬首帧|上一镜结束帧|上一镜尾帧|硬首帧", s):
            return True
        if re.search(r"首帧承接|首帧严格承接", s):
            return True
        if slot > 0 and ("<Picture %d>" % slot) in s and ("尾帧" in s or "首帧" in s):
            return True
        return False

    if _has_any_section(text):
        preamble, sections = _split_sections(text)
        out_sections = []
        for sec in sections:
            name, body = sec["name"], sec["body"]
            if name == "subject_definitions:":
                kept = [ln for ln in body.splitlines() if not _is_tail_line(ln)]
                body = "\n".join(kept).strip("\n")
            elif name == "retention_analysis:":
                kept = [ln for ln in body.splitlines() if not _is_tail_line(ln)]
                body = "\n".join(kept).strip("\n")
            elif name == "detailed_description:":
                b = body
                if slot > 0:
                    b = re.sub(r"(?:与\s*)?<Picture\s+%d>\s*(?:本镜)?硬首帧" % slot, "本镜硬首帧", b)
                    b = re.sub(r"(?:与\s*)?<Picture\s+%d>\s*首帧" % slot, "本镜硬首帧", b)
                b = re.sub(r"【首帧约束】[^【\n]*", "【首帧约束】第 0 帧与本镜硬首帧完全一致，保持其景别、构图、人物站位、朝向与场景布局。", b)
                if "【首帧约束】" not in b:
                    # 硬首帧镜头补一句最小首帧约束（只约束第 0 帧，不改动作时间线）
                    b = re.sub(r"(\[Shot\s+1\])", r"\1 【首帧约束】第 0 帧与本镜硬首帧完全一致，保持其景别、构图、人物站位、朝向与场景布局。", b, count=1)
                if slot > 0:
                    b = re.sub(r"<Picture\s+%d>" % slot, "本镜硬首帧", b)
                if subj > 0:
                    b = re.sub(r"<Subject\s+%d>" % subj, "首帧中的人物", b)
                body = b
            elif slot > 0:
                if name == "summary:":
                    body = re.sub(r"<Picture\s+%d>" % slot, "本镜硬首帧", body)
                if subj > 0:
                    body = re.sub(r"<Subject\s+%d>" % subj, "首帧中的人物", body)
            out_sections.append({"name": name, "body": body})
        return _assemble_sections(preamble, out_sections), slot

    # 非结构化自由 prompt：直接清理首帧引用
    if slot > 0:
        text = re.sub(r"(?:与\s*)?<Picture\s+%d>\s*(?:本镜)?硬首帧" % slot, "本镜硬首帧", text)
        text = re.sub(r"<Picture\s+%d>" % slot, "本镜硬首帧", text)
    if subj > 0:
        text = re.sub(r"<Subject\s+%d>" % subj, "首帧中的人物", text)
    text = re.sub(r"【首帧约束】[^【\n]*", "【首帧约束】第 0 帧与本镜硬首帧完全一致，保持其景别、构图、人物站位、朝向与场景布局。", text)
    return text, slot


# ---------------------------------------------------------------------------
# 视频：分段/分块翻译
# ---------------------------------------------------------------------------
_PREFIX_MAP = {
    "【开头状态】": "Opening state: ",
    "【物理反馈】": "Physical feedback: ",
    "【结束状态】": "Final state: ",
    "【首帧约束】": "Opening frame constraint: ",
}
_PREFIX_TOKEN = r"(?:\[Shot\s+\d+\]|【开头状态】|【物理反馈】|【结束状态】|【首帧约束】|(?<![\d.])\d+(?:\.\d+)?s)"
_PREFIX_HEAD_RE = re.compile(
    r"^(\s*(?:" + _PREFIX_TOKEN + r")(?:\s+|(?=[\u3400-\u4dbf\u4e00-\u9fff])|(?=[，。；、])|$))"
)
_DETAIL_SPLIT_RE = re.compile(
    r"(?=(?:\[Shot\s+\d+\]|【开头状态】|【物理反馈】|【结束状态】|【首帧约束】|(?<![\d.])\d+(?:\.\d+)?s))"
)


def _prefix_to_en(prefix: str) -> str:
    out = prefix
    for zh, en in _PREFIX_MAP.items():
        out = out.replace(zh, en)
    return re.sub(r" {2,}", " ", out)


def _split_detailed_chunks(text: str) -> list[dict]:
    """把 detailed_description 切成带前缀的块，前缀由代码保留，正文单独缓存翻译。"""
    chunks = []
    for raw in _DETAIL_SPLIT_RE.split(str(text or "")):
        if raw == "":
            continue
        rest = raw
        prefixes = []
        while True:
            m = _PREFIX_HEAD_RE.match(rest)
            if not m:
                break
            prefixes.append(m.group(1))
            rest = rest[m.end():]
            if not rest:
                break
        body = rest
        stripped = body.strip()
        if stripped:
            lead = body[: len(body) - len(body.lstrip())]
            trail = body[len(body.rstrip()):]
            core = body.strip()
        else:
            lead = body
            trail = ""
            core = ""
        chunks.append({
            "prefix_zh": "".join(prefixes),
            "prefix_en": _prefix_to_en("".join(prefixes)),
            "lead": lead,
            "trail": trail,
            "core": core,
        })
    return chunks


def _join_detailed(chunks: list[dict], translated_cores: list[str], cursor: int = 0) -> tuple[str, int]:
    parts = []
    for ch in chunks:
        pre = ch["prefix_en"]
        if ch["core"]:
            en = translated_cores[cursor] if cursor < len(translated_cores) else ch["core"]
            cursor += 1
            parts.append(pre + ch["lead"] + str(en).strip() + ch["trail"])
        else:
            # 只有前缀/空白的 chunk：把前缀里中文标记也换成英文；保留原始空白
            parts.append(re.sub(r" {2,}", " ", pre) + ch["lead"])
    out = "".join(parts)
    # 译文与后续时间码/段落标记之间补空格，避免 "in.1.0s"
    out = re.sub(r"(?<!\d)([.!?])(?=(?:\d+(?:\.\d+)?s\b|Opening state:|Physical feedback:|Final state:|\[Shot\s+\d+\]))", r"\1 ", out)
    return out, cursor


def _translate_lines(cfg: dict, kind: str, body: str, *, project, domain="video",
                     preserve_prefix: bool = False) -> tuple[str, dict]:
    """逐行翻译（保留换行与可选行前缀）；空行原样保留。"""
    lines = str(body or "").splitlines()
    if not lines:
        return "", {"cached": 0, "translated": 0, "mock": False}
    prefixes, cores, trails = [], [], []
    for ln in lines:
        if not ln.strip():
            prefixes.append("")
            cores.append("")
            trails.append("")
            continue
        pre = ""
        rest = ln
        if preserve_prefix:
            m = _SUBJECT_PREFIX_RE.match(ln)
            if m:
                pre, rest = m.group(1), m.group(2)
        if rest.strip():
            lead = rest[: len(rest) - len(rest.lstrip())]
            trail = rest[len(rest.rstrip()):]
            core = rest.strip()
        else:
            lead, trail, core = rest, "", ""
        prefixes.append(pre + lead)
        cores.append(core)
        trails.append(trail)
    idxs = [i for i, c in enumerate(cores) if c and _HAN_RE.search(c)]
    texts = [cores[i] for i in idxs]
    translated, stats = _translate_texts(cfg, kind, texts, project=project, domain=domain)
    out_lines = []
    tpos = 0
    for i, ln in enumerate(lines):
        if not ln.strip():
            out_lines.append(ln)
            continue
        if i in idxs:
            val = translated[tpos]
            tpos += 1
            out_lines.append(prefixes[i] + str(val).strip() + trails[i])
        else:
            out_lines.append(ln)
    return "\n".join(out_lines), stats


def _merge_stats(a: dict, b: dict) -> dict:
    return {
        "cached": int(a.get("cached") or 0) + int(b.get("cached") or 0),
        "translated": int(a.get("translated") or 0) + int(b.get("translated") or 0),
        "mock": bool(a.get("mock") or b.get("mock")),
    }


def _normalize_summary_prefix(summary_en: str, has_first_frame: bool) -> str:
    text = str(summary_en or "").strip()
    prefix = ""
    m = re.match(r"^\[[^\]]+\]\s*", text)
    if m:
        prefix = m.group(0).strip()
        text = text[m.end():].strip()
    if not prefix:
        prefix = "[keyframe completion + reference generation]" if has_first_frame else "[reference generation]"
    elif has_first_frame and prefix.lower() == "[reference generation]":
        prefix = "[keyframe completion + reference generation]"
    return (prefix + " " + text).strip()


def translate_video_prompt(cfg: dict, prompt_zh: str, *, has_first_frame: bool = False,
                           tail_slot: int = 0, project: dict | None = None) -> dict:
    """生成视频英文发送稿。

    返回 {prompt_zh, prompt_en, has_first_frame, tail_slot, structured, cached, translated, mock}。
    翻译失败抛出 TranslationError。
    """
    source = str(prompt_zh or "").strip()
    if not source:
        raise TranslationError("视频提示词为空")
    if _llm_mock(cfg):
        # 单元测试 mock provider：不出网、原样返回，专门验证走 monkeypatch
        return {"prompt_zh": source, "prompt_en": source, "has_first_frame": bool(has_first_frame),
                "tail_slot": int(tail_slot or 0), "structured": _has_any_section(source),
                "cached": 1, "translated": 0, "mock": True}
    src_for_send, used_tail = strip_first_frame_refs(source, has_first_frame, tail_slot)
    total = {"cached": 0, "translated": 0, "mock": False}

    if _has_any_section(src_for_send):
        preamble, sections = _split_sections(src_for_send)
        issues = _validate_section_structure(src_for_send, require_all=True)
        if issues:
            raise TranslationError("提示词结构不完整：" + "；".join(issues))
        by_name = {s["name"]: s for s in sections}
        out_sections = []
        for sec in sections:
            name = sec["name"]
            body = sec["body"]
            if name == "subject_definitions:":
                en, st = _translate_lines(cfg, "video_subject", body, project=project, preserve_prefix=True)
                total = _merge_stats(total, st)
            elif name == "retention_analysis:":
                en, st = _translate_lines(cfg, "video_retention", body, project=project, preserve_prefix=False)
                total = _merge_stats(total, st)
            elif name == "summary:":
                prefix = ""
                rest = body.strip()
                m = re.match(r"^(\[[^\]]+\])\s*(.*)$", rest, re.S)
                if m:
                    prefix, rest = m.group(1), m.group(2)
                # 「对白共N字」是中文稿的编辑提示，不是模型画面/声音描述，发送稿不带
                rest = re.sub(r"对白共\s*\d+\s*字[。.]?\s*", "", rest)
                rest = re.sub(r"Dialogue totals\s*\d+\s*characters[.。]?\s*", "", rest, flags=re.I).strip()
                rest = rest.strip()
                if rest and _HAN_RE.search(rest):
                    vals, st = _translate_texts(cfg, "video_summary", [rest], project=project, domain="video")
                    total = _merge_stats(total, st)
                    rest_en = vals[0].strip()
                else:
                    rest_en = rest
                en = ((prefix + " ") if prefix else "") + rest_en
                en = _normalize_summary_prefix(en, has_first_frame)
            elif name == "detailed_description:":
                chunks = _split_detailed_chunks(body)
                cores = [c["core"] for c in chunks if c["core"]]
                vals, st = _translate_texts(cfg, "video_detailed", cores, project=project, domain="video")
                total = _merge_stats(total, st)
                en, _ = _join_detailed(chunks, vals, 0)
            elif name == "overall_soundscape:":
                vals, st = _translate_texts(cfg, "video_soundscape", [body], project=project, domain="video")
                total = _merge_stats(total, st)
                en = vals[0].strip() if vals else body
            elif name == "non_diegetic_music:":
                if body.strip() and _HAN_RE.search(body):
                    vals, st = _translate_texts(cfg, "video_music", [body], project=project, domain="video")
                    total = _merge_stats(total, st)
                    en = vals[0].strip()
                else:
                    en = body.strip() or "N/A"
            else:
                en = body
            out_sections.append({"name": name, "body": en})
        out_sections.sort(key=lambda s: _SECTION_NAMES.index(s["name"]) if s["name"] in _SECTION_NAMES else 99)
        out_en = _assemble_sections("", out_sections)

        # 结构 / 标签 / 台词 / 中文残留检查（必要结构层，不新增内容规则）
        issues = _validate_section_structure(out_en, require_all=True)
        if issues:
            raise TranslationError("英文发送稿结构检查失败：" + "；".join(issues))
        src_d = _DIALOGUE_RE.findall(src_for_send)
        out_d = _DIALOGUE_RE.findall(out_en)
        if src_d != out_d:
            raise TranslationError("英文发送稿改动了 <d>...</d> 台词内容，已阻止发送")
        src_sp = re.findall(r"\(S\d+\)", src_for_send)
        out_sp = re.findall(r"\(S\d+\)", out_en)
        if src_sp != out_sp:
            raise TranslationError("英文发送稿改动了说话人 (S#) 标签，已阻止发送")
        if used_tail > 0 and ("<Picture %d>" % used_tail) in out_en:
            raise TranslationError("英文发送稿仍引用硬首帧 <Picture %d>，已阻止发送" % used_tail)
        if _has_han_outside_dialogue(out_en):
            raise TranslationError("英文发送稿仍包含中文，已阻止发送")
        structured = True
    else:
        # 自由视频提示词：保留自然语言与标签翻译，不强套六段
        vals, st = _translate_texts(cfg, "video_plain", [src_for_send], project=project, domain="video")
        total = _merge_stats(total, st)
        out_en = vals[0].strip()
        src_d = _DIALOGUE_RE.findall(src_for_send)
        out_d = _DIALOGUE_RE.findall(out_en)
        if src_d != out_d:
            raise TranslationError("英文发送稿改动了 <d>...</d> 台词内容，已阻止发送")
        if _has_han_outside_dialogue(out_en):
            raise TranslationError("英文发送稿仍包含中文，已阻止发送")
        structured = False

    return {
        "prompt_zh": source,
        "prompt_en": out_en,
        "has_first_frame": bool(has_first_frame),
        "tail_slot": used_tail,
        "structured": structured,
        "cached": total["cached"],
        "translated": total["translated"],
        "mock": total["mock"],
    }


# ---------------------------------------------------------------------------
# 图片：Ideogram 4.6 自然英文提示词
# ---------------------------------------------------------------------------
_ASPECT_LINE_RE = re.compile(
    r"^\s*(?:\d{1,2}\s*[:：]\s*\d{1,2}\s*(?:竖构图|横构图|方形构图|竖屏|横屏|竖版|横版|方形)?|"
    r"竖构图|横构图|方形构图|竖屏|横屏|竖版|横版|竖画幅|横画幅|方形画幅)\s*$"
)


def translate_image_prompt(cfg: dict, prompt_zh: str, *, project: dict | None = None) -> dict:
    """生成图片英文发送稿（Ideogram 4.6 自然英文句子，画幅交给 size 参数）。"""
    source = str(prompt_zh or "").strip()
    if not source:
        raise TranslationError("生图提示词为空")
    llm = llm_cfg(cfg)
    if llm.get("provider") == "mock":
        return {"prompt_zh": source, "prompt_en": source, "cached": 1, "translated": 0,
                "mock": True, "dropped_aspect": []}
    lines = [ln for ln in source.splitlines() if ln.strip()]
    dropped = [ln for ln in lines if _ASPECT_LINE_RE.match(ln)]
    kept = [ln.strip() for ln in lines if not _ASPECT_LINE_RE.match(ln)]
    if not kept:
        kept = [source]
    if len(kept) > 1:
        vals, stats = _translate_texts(cfg, "image_part", kept, project=project, domain="image",
                                      protect_quotes=True, allow_quoted_han=True)
        out_en = "\n".join(str(v).strip() for v in vals if str(v).strip())
    else:
        vals, stats = _translate_texts(cfg, "image_plain", kept, project=project, domain="image",
                                      protect_quotes=True, allow_quoted_han=True)
        out_en = str(vals[0]).strip()
    if _has_han_outside_dialogue(out_en, allow_quoted=True):
        raise TranslationError("图片英文发送稿仍包含中文，已阻止发送")
    return {
        "prompt_zh": source,
        "prompt_en": out_en,
        "cached": stats["cached"],
        "translated": stats["translated"],
        "mock": stats["mock"],
        "dropped_aspect": dropped,
    }


__all__ = [
    "TranslationError",
    "TRANSLATION_VERSION",
    "translate_video_prompt",
    "translate_image_prompt",
    "strip_first_frame_refs",
    "cache_path",
]