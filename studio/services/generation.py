# -*- coding: utf-8 -*-
"""创作间生成流（大纲 / 场次剧本 / 场次分镜 / LLM 对话；P5 独立服务）。

产出统一为事件字典（delta / note / error / 最终结果），由 FastAPI 路由包装成 SSE 文本；
直接以项目 id 为参数，不依赖“当前激活项目”。
"""
from __future__ import annotations

import copy
import json
import re
import time

from ..domain.media import project_aspect_info
from ..domain.storyboard import normalize as _sb_norm
from ..domain.storyboard import render as _sb_render
from ..domain.storyboard import validate as _sb_validate
from ..domain.storyboard.templates import (MOCK_ASSETS, MOCK_OUTLINE_TEXT, MOCK_SCENE_SCRIPTS,
                                          MOCK_SPEAKERS, MOCK_STORY, OUTLINE_SYSTEM, SCENE_SYSTEM,
                                          STORYBOARD_SCENE_APPENDIX, STORYBOARD_SYSTEM_V2)
from ..domain.text.json_salvage import extract_json as _extract_json
from .llm import LLM_EFFORTS, llm_stream_events, llm_cfg
from .story import load_story_project, save_story_project
from .style import normalize_asset_prompt, resolve_project_style


def merge_assets(assets, raw_assets, proj=None):
    return _sb_norm.merge_assets(assets, raw_assets, proj, normalize_prompt=normalize_asset_prompt)


def build_storyboard_project(raw, proj=None):
    return _sb_norm.build_storyboard_project(raw, proj, normalize_prompt=normalize_asset_prompt)


def _render_storyboard_md(proj, only_scene=None):
    return _sb_render.render_storyboard_md(proj, only_scene)


def _scene_index(scenes, scene_id):
    sid = str(scene_id or "").strip().upper()
    for i, sc in enumerate(scenes or []):
        if isinstance(sc, dict) and str(sc.get("id") or "").strip().upper() == sid:
            return i
    return -1


def _scene_start_no(proj, scene):
    """本场第一个镜头的全局起始号：前面所有场次的镜头数 + 1（重生成中场场次也不乱序）。"""
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    idx = -1
    for i, sc in enumerate(scenes):
        if sc is scene:
            idx = i
            break
    if idx < 0 and isinstance(scene, dict):
        idx = _scene_index(scenes, scene.get("id"))
    if idx < 0:
        return _sb_norm.global_shot_no(proj) + 1
    n = 1
    for sc in scenes[:idx]:
        if isinstance(sc, dict) and isinstance(sc.get("shots"), list):
            n += sum(1 for s in sc["shots"] if isinstance(s, dict))
    return n


def _scene_prev_end_state(proj, scene):
    """本场在 scenes 中紧邻的前一场最后一镜 end_state（不能拿后续场次或全片末镜冒充上一场）。"""
    scenes = proj.get("scenes") if isinstance(proj.get("scenes"), list) else []
    idx = -1
    for i, sc in enumerate(scenes):
        if sc is scene or (isinstance(sc, dict) and isinstance(scene, dict)
                           and str(sc.get("id") or "").upper() == str(scene.get("id") or "").upper()):
            idx = i
            break
    if idx <= 0:
        return "（这是第一场，自由开场）"
    prev_sc = scenes[idx - 1] if isinstance(scenes[idx - 1], dict) else {}
    for s in reversed(prev_sc.get("shots") or []):
        if isinstance(s, dict) and s.get("end_state"):
            return str(s["end_state"])
    return "（前一场 %s 尚未生成分镜，按本场剧本开头与大纲梗概自然衔接）" % (prev_sc.get("id") or "")


def build_scene_storyboard(proj, scene, raw):
    """按场生成分镜：重编号 -> 合并资产/说话人 -> 结构校验 -> 渲染复检。"""
    if not isinstance(raw, dict):
        raise ValueError("输出不是 JSON 对象")
    shots_raw = raw.get("shots")
    if not isinstance(shots_raw, list) or not shots_raw:
        raise ValueError("shots 缺失或为空")
    assets = proj.setdefault("assets", {})
    if not isinstance(assets, dict):
        assets = proj["assets"] = {}
    speakers = proj.setdefault("speakers", [])
    if not isinstance(speakers, list):
        speakers = proj["speakers"] = []
    added_assets = merge_assets(assets, raw.get("assets"), proj)
    added_speakers = _sb_norm.merge_speakers(speakers, raw.get("speakers"))
    start = _scene_start_no(proj, scene)
    renumbered, _next = _sb_norm.renumber_scene_shots(shots_raw, start)
    view = {"title": proj.get("title") or "未命名", "speakers": speakers,
            "assets": {g: (assets.get(g) if isinstance(assets.get(g), list) else [])
                       for g in ("characters", "props", "scenes")},
            "shots": renumbered}
    clean, validation = build_storyboard_project(view, proj)
    scene_code = str((scene or {}).get("id") or "").strip().upper()
    if scene_code:
        for sh in clean["shots"]:
            if isinstance(sh, dict):
                sh["scene"] = scene_code
    validation["added_assets"] = added_assets
    validation["added_speakers"] = added_speakers
    try:
        res = _sb_validate.validate_rendered_md(_render_storyboard_md(clean))
        validation["validator_ok"] = bool(res.get("ok"))
    except Exception:
        validation["validator_ok"] = False
    return clean["shots"], validation


def llm_chat_events(cfg: dict, data: dict):
    """LLM 对话流式事件（frontend /llm/chat）。"""
    c = llm_cfg(cfg)
    msgs = data.get("messages") or []
    try:
        if c["provider"] == "mock":
            text = str(data.get("mock_text") or MOCK_STORY)
            for i in range(0, len(text), 8):
                yield {"delta": text[i:i + 8]}
                time.sleep(0.02)
        else:
            for ev in llm_stream_events(c, msgs, data.get("temperature"), data.get("max_tokens") or 2048,
                                         effort=data.get("reasoning_effort")):
                yield ev
    except Exception as exc:
        yield {"error": str(exc)}


def outline_stream_events(cfg: dict, pid: str, theme: str, data: dict | None = None):
    """大纲生成：流式 delta → 解析分场 → 写回项目；最终事件带 revision/updated_at。"""
    data = data if isinstance(data, dict) else {}
    c = llm_cfg(cfg)
    try:
        if c["provider"] == "mock":
            text = MOCK_OUTLINE_TEXT
            for i in range(0, len(text), 10):
                yield {"delta": text[i:i + 10]}
                time.sleep(0.02)
        else:
            messages = [
                {"role": "system", "content": OUTLINE_SYSTEM},
                {"role": "user", "content": "【主题/原著要求】\n" + theme + "\n\n请输出分场大纲。"},
            ]
            text = ""
            for ev in llm_stream_events(c, messages, data.get("temperature"), 4096,
                                         effort=data.get("reasoning_effort")):
                if "error" in ev:
                    yield {"error": ev["error"]}
                    text = ""
                    break
                if ev.get("reasoning"):
                    yield {"reasoning": ev["reasoning"]}
                    continue
                if "note" in ev:
                    yield {"note": ev["note"]}
                    continue
                if ev.get("delta"):
                    text += ev["delta"]
                    yield {"delta": ev["delta"]}
            if not text:
                raise ValueError("LLM 未返回内容")
        title, scenes = _sb_norm.parse_outline(text)
        if not scenes:
            raise ValueError("大纲里没解析出任何场次（每行需要 S01｜场名｜梗概 格式）")
        proj = load_story_project(pid)
        proj["theme"] = theme
        proj["outline"] = text
        proj["title"] = title or "未命名"
        if not str(proj.get("name") or "").strip() or proj.get("name") in ("未命名项目", "我的第一个项目"):
            proj["name"] = (title or "未命名项目")[:60]
        proj["scenes"] = scenes
        saved = save_story_project(proj, pid)
        yield {"outline": text, "title": saved.get("title") or proj["title"],
               "name": saved.get("name") or proj.get("name") or proj["title"],
               "scenes": saved.get("scenes") or scenes,
               "revision": saved.get("revision"), "updated_at": saved.get("updated_at"),
               "mock": c["provider"] == "mock"}
    except Exception as exc:
        yield {"error": str(exc)}


def scene_script_stream_events(cfg: dict, pid: str, idx: int, data: dict | None = None):
    """单场剧本生成：结合前后场上下文流式生成，写回 scenes[idx].script。"""
    data = data if isinstance(data, dict) else {}
    c = llm_cfg(cfg)
    proj = load_story_project(pid)
    scenes = proj.get("scenes") or []
    scene = scenes[idx]

    def save_script(text):
        p2 = load_story_project(pid)
        if 0 <= idx < len(p2.get("scenes") or []):
            p2["scenes"][idx]["script"] = text
            p2["scenes"][idx]["generated"] = bool(text.strip())
            return save_story_project(p2, pid)
        return p2

    try:
        prev = scenes[idx - 1] if idx > 0 else None
        nxt = scenes[idx + 1] if idx + 1 < len(scenes) else None
        ctx = "【分场大纲】\n" + (proj.get("outline") or "")
        ctx += "\n\n【本场】%s：%s" % (scene.get("id"), scene.get("gist") or scene.get("title"))
        if prev:
            tail = (prev.get("script") or "")[-160:]
            ctx += "\n\n【上一场 %s %s 结尾】\n%s" % (prev.get("id"), prev.get("title"),
                                                     tail or "（上一场还没写剧本，按大纲衔接）")
        if nxt:
            ctx += "\n\n【下一场】%s：%s" % (nxt.get("id"), nxt.get("gist") or "")
        if c["provider"] == "mock":
            text = MOCK_SCENE_SCRIPTS.get(scene.get("id")) or MOCK_SCENE_SCRIPTS.get("S01")
            for i in range(0, len(text), 10):
                yield {"delta": text[i:i + 10]}
                time.sleep(0.02)
            saved = save_script(text)
            yield {"index": idx, "script": text, "revision": saved.get("revision"),
                   "updated_at": saved.get("updated_at"), "mock": True}
        else:
            messages = [
                {"role": "system", "content": SCENE_SYSTEM},
                {"role": "user", "content": ctx + "\n\n请写本场剧本。"},
            ]
            text = ""
            for ev in llm_stream_events(c, messages, data.get("temperature"), 4096,
                                         effort=data.get("reasoning_effort")):
                if "error" in ev:
                    yield {"error": ev["error"]}
                    text = ""
                    break
                if ev.get("reasoning"):
                    yield {"reasoning": ev["reasoning"]}
                    continue
                if "note" in ev:
                    yield {"note": ev["note"]}
                    continue
                if ev.get("delta"):
                    text += ev["delta"]
                    yield {"delta": ev["delta"]}
            if not text:
                raise ValueError("LLM 未返回内容")
            saved = save_script(text)
            yield {"index": idx, "script": text, "revision": saved.get("revision"),
                   "updated_at": saved.get("updated_at")}
    except Exception as exc:
        yield {"error": str(exc)}


def storyboard_stream_events(cfg: dict, pid: str, scene_id: str, data: dict | None = None):
    """按场生成分镜：全局镜号接续、合并资产/说话人、校验失败自动重试一次。"""
    data = data if isinstance(data, dict) else {}
    c = llm_cfg(cfg)
    proj = load_story_project(pid)
    scene = None
    for sc in proj.get("scenes") or []:
        if isinstance(sc, dict) and str(sc.get("id") or "").upper() == scene_id:
            scene = sc
            break

    def _asset_codes(assets_doc):
        out = {}
        if isinstance(assets_doc, dict):
            for g in ("characters", "props", "scenes"):
                out[g] = {str(a.get("code") or "").upper()
                          for a in (assets_doc.get(g) or []) if isinstance(a, dict)}
        return out

    # 生成开始时的基线：save_scene 只落盘「本轮新增」的资产/说话人（见下）
    init_asset_codes = _asset_codes(proj.get("assets"))
    init_speaker_ids = {str(s.get("id") or "").upper()
                        for s in (proj.get("speakers") or []) if isinstance(s, dict)}

    def save_scene(shots, validation):
        p2 = load_story_project(pid)
        target_idx = _scene_index(p2.get("scenes"), scene_id)
        if target_idx < 0:
            raise ValueError("场次不存在：%s" % scene_id)
        new_shots = copy.deepcopy(shots) if isinstance(shots, list) else []
        for idx, sc in enumerate(p2.get("scenes") or []):
            if idx == target_idx and isinstance(sc, dict):
                sc["shots"] = new_shots
                sc["validation"] = copy.deepcopy(validation) if isinstance(validation, dict) else {}
                sc["generated"] = True
                break
        # 只把本轮生成新增的资产/说话人按 code/id 合并进最新文档。
        # 不能用生成开始时的整份快照覆盖：LLM 生成期间用户可能已绑图、改提示词或新增资产，
        # 整份覆盖会把那些修改静默丢掉，而且这里用的是最新 revision，CAS 也拦不住。
        cur_assets = proj.get("assets") if isinstance(proj.get("assets"), dict) else {}
        dst_assets = p2.get("assets") if isinstance(p2.get("assets"), dict) else {}
        p2["assets"] = dst_assets
        for g in ("characters", "props", "scenes"):
            src_list = cur_assets.get(g) if isinstance(cur_assets.get(g), list) else []
            dst_list = dst_assets.get(g) if isinstance(dst_assets.get(g), list) else []
            have = {str(a.get("code") or "").upper() for a in dst_list if isinstance(a, dict)}
            for a in src_list:
                if not isinstance(a, dict):
                    continue
                code = str(a.get("code") or "").upper()
                if code and code not in init_asset_codes.get(g, set()) and code not in have:
                    dst_list.append(a)
                    have.add(code)
            dst_assets[g] = dst_list
        cur_spk = proj.get("speakers") if isinstance(proj.get("speakers"), list) else []
        dst_spk = p2.get("speakers") if isinstance(p2.get("speakers"), list) else []
        have_spk = {str(s.get("id") or "").upper() for s in dst_spk if isinstance(s, dict)}
        for s in cur_spk:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "").upper()
            if sid and sid not in init_speaker_ids and sid not in have_spk:
                dst_spk.append(s)
                have_spk.add(sid)
        p2["speakers"] = dst_spk

        # 按场次顺序统一重排全局镜号 SH01..SHN，避免重生成中间场次后镜号排在后一场之后或出现空洞。
        # 未重生成场次的 shot_media（已绑成片）与 prev_tail from_shot 按 old_id -> new_id 迁移；
        # 重生成场次是全新分镜内容，不把旧镜号上的成片自动套到新镜头上（旧成片仍保留在归档里）。
        sc_list = p2.get("scenes") if isinstance(p2.get("scenes"), list) else []
        old_media = {}
        for k, v in (p2.get("shot_media") or {}).items():
            if isinstance(v, dict):
                old_media[str(k).strip().upper()] = copy.deepcopy(v)
        final_ids = []
        n = 1
        for sc in sc_list:
            cnt = sum(1 for s in (sc.get("shots") or []) if isinstance(s, dict)) if isinstance(sc, dict) else 0
            final_ids.append(["SH%02d" % k for k in range(n, n + cnt)])
            n += cnt
        # 注意：未重生成场次的 prev_tail.from_shot 处于「落盘前 p2 的全局镜号」命名空间，
        # 而目标场次新镜头的 prev_tail.from_shot 处于「new_shots 内部预编号」命名空间，两者可能重叠。
        # 因此分开映射：非目标场次查 old_to_new；目标场次按本场内部位置（target_pos_map）取同行 final id。
        old_to_new = {}        # 未重生成场次旧镜号 -> 最终新镜号（迁移 shot_media 与非目标场次 from_shot）
        target_pos_map = {}    # 目标场次 new_shots 内部预编号 -> 本场内位置 pos
        for idx, sc in enumerate(sc_list):
            if not isinstance(sc, dict):
                continue
            for pos, (sh, new_id) in enumerate(zip(sc.get("shots") or [], final_ids[idx])):
                if isinstance(sh, dict):
                    old_id = re.sub(r"\s+", "", str(sh.get("id") or "")).upper()
                    if idx == target_idx:
                        if old_id and old_id not in target_pos_map:
                            target_pos_map[old_id] = pos
                    elif old_id and old_id not in old_to_new:
                        old_to_new[old_id] = new_id
        new_media = {}
        for idx, sc in enumerate(sc_list):
            if not isinstance(sc, dict):
                continue
            sc_code = str(sc.get("id") or "").strip().upper()
            row = final_ids[idx]
            for pos, sh in enumerate(sc.get("shots") or []):
                if not isinstance(sh, dict):
                    continue
                old_id = re.sub(r"\s+", "", str(sh.get("id") or "")).upper()
                sh["id"] = row[pos]
                sh["scene"] = sc_code
                for r in (sh.get("refs") or []):
                    if not isinstance(r, dict) or not _sb_norm.is_prev_tail_ref(r):
                        continue
                    fr = re.sub(r"\s+", "", str(r.get("from_shot") or "")).upper()
                    if not fr:
                        am = re.match(r"^TAIL[_-]?(SH\d+)$", str(r.get("asset") or "").upper())
                        fr = am.group(1) if am else ""
                    if idx == target_idx:
                        if fr in target_pos_map:
                            new_fr = row[target_pos_map[fr]]
                        elif pos > 0:
                            new_fr = row[pos - 1]
                        else:
                            new_fr = fr
                    else:
                        new_fr = old_to_new.get(fr, fr)
                    if new_fr:
                        r["from_shot"] = new_fr
                        r["asset"] = "TAIL_" + new_fr
                if idx != target_idx and old_id in old_media:
                    item = copy.deepcopy(old_media[old_id])
                    cur = new_media.get(row[pos])
                    if isinstance(cur, dict):
                        for v in (item.get("videos") or []):
                            if v not in (cur.setdefault("videos", [])):
                                cur["videos"].append(v)
                        if item.get("picked") and not cur.get("picked"):
                            cur["picked"] = item["picked"]
                    else:
                        new_media[row[pos]] = item
            if idx != target_idx:
                val = sc.get("validation")
                if isinstance(val, dict) and isinstance(val.get("issues"), list):
                    val["issues"] = [
                        re.sub(r"\bSH\d+\b", lambda m: old_to_new.get(m.group(0), m.group(0)), str(msg))
                        for msg in val["issues"]
                    ]
        p2["shot_media"] = new_media
        return save_story_project(p2, pid)

    def _saved_scene_shots(saved):
        for sc in (saved or {}).get("scenes") or []:
            if isinstance(sc, dict) and str(sc.get("id") or "").upper() == str(scene_id).upper():
                return sc.get("shots") or []
        return []

    try:
        assets_txt = ""
        for g, _cn in (("characters", "人物"), ("props", "道具"), ("scenes", "场景")):
            for a in (proj.get("assets") or {}).get(g, []) if isinstance(proj.get("assets"), dict) else []:
                if isinstance(a, dict):
                    bound = "（已绑图）" if a.get("picked") else ""
                    assets_txt += "- %s %s%s\n" % (a.get("code"), a.get("name"), bound)
        spk_txt = "、".join("%s=%s" % (s.get("id"), s.get("name")) for s in proj.get("speakers") or [])
        st = resolve_project_style(proj)
        style_txt = ""
        if st.get("anchor"):
            style_txt = "【画面风格｜%s（%s）】\n%s\n（本片所有镜头描述按此画风；资产 image_prompt 不要写画风词，系统会按资产类型自动套用适配纯白底/空镜的风格锚句）\n\n" % (
                st.get("label") or st.get("id"), st.get("id"), st["anchor"])
        asp = project_aspect_info(proj)
        aspect_txt = "【项目画幅】%s %s（本片所有镜头的景别、构图与人物站位按%s画幅组织；不要写画幅比例词）\n\n" % (
            asp["aspect"], asp["orientation"], asp["orientation"])
        ctx = aspect_txt + style_txt + ("【本场剧本：%s %s】\n%s\n\n【全局资产库（优先复用编号）】\n%s\n【全局说话人】%s\n"
               "【全局镜号】全片现有 %d 镜（系统按场次顺序统一分配全局镜号，你只需本场内从 SH01 顺序编号）\n"
               "【承接上下文】上一场最后一镜结束状态：%s") % (
            scene.get("id"), scene.get("title"), scene.get("script"),
            assets_txt or "（空，全部新建）", spk_txt or "（空）",
            _sb_norm.global_shot_no(proj), _scene_prev_end_state(proj, scene))
        if c["provider"] == "mock":
            have_assets = any((proj.get("assets") or {}).get(g) for g in ("characters", "props", "scenes"))
            seed_assets = json.loads(json.dumps(MOCK_ASSETS)) if not have_assets else {}
            seed_speakers = json.loads(json.dumps(MOCK_SPEAKERS)) if not (proj.get("speakers") or []) else []
            eff_assets = proj.get("assets") if have_assets else MOCK_ASSETS
            eff_speakers = proj.get("speakers") or MOCK_SPEAKERS
            shots = _sb_norm.mock_scene_storyboard(scene, eff_assets, eff_speakers)
            raw = json.dumps({"shots": shots, "assets": seed_assets, "speakers": seed_speakers},
                             ensure_ascii=False, indent=1)
            for i in range(0, len(raw), 24):
                yield {"delta": raw[i:i + 24]}
                time.sleep(0.015)
            new_shots, validation = build_scene_storyboard(proj, scene, json.loads(raw))
            saved = save_scene(new_shots, validation)
            yield {"scene": scene_id, "shots": _saved_scene_shots(saved), "validation": validation,
                   "revision": saved.get("revision"), "updated_at": saved.get("updated_at"), "mock": True}
        else:
            messages = [
                {"role": "system", "content": STORYBOARD_SYSTEM_V2 + STORYBOARD_SCENE_APPENDIX},
                {"role": "user", "content": ctx + "\n\n请按系统规则输出本场分镜 JSON。"},
            ]
            cfg_eff = c.get("reasoning_effort")
            sb_effort = cfg_eff if cfg_eff in LLM_EFFORTS else "low"
            err = ""
            emitted_error = False
            done = False
            for attempt in (1, 2):
                text = ""
                truncated = False
                for ev in llm_stream_events(c, messages, 0.4, 65536, effort=sb_effort,
                                             json_mode=(c["provider"] == "sensenova")):
                    if "error" in ev:
                        err = ev["error"]
                        emitted_error = True
                        yield {"error": err}
                        text = ""
                        break
                    if ev.get("reasoning"):
                        yield {"reasoning": ev["reasoning"]}
                        continue
                    if "note" in ev:
                        if ev["note"] == "truncated":
                            truncated = True
                        yield {"note": ev["note"]}
                        continue
                    if ev.get("delta"):
                        text += ev["delta"]
                        yield {"delta": ev["delta"]}
                if not text:
                    if err:
                        break
                    err = "LLM 未返回内容"
                    continue
                try:
                    new_shots, validation = build_scene_storyboard(proj, scene, _extract_json(text))
                    saved = save_scene(new_shots, validation)
                    yield {"scene": scene_id, "shots": _saved_scene_shots(saved), "validation": validation,
                           "revision": saved.get("revision"), "updated_at": saved.get("updated_at")}
                    done = True
                    break
                except (ValueError, TypeError) as exc:
                    err = "第 %d 次输出不合法：%s" % (attempt, exc)
                    retry_msg = ("你的上一条输出因达到长度上限被截断。请大幅压缩后重新输出完整 JSON："
                                 "本场镜头数不超过 5 镜，detailed_description 每个时间点用短句，"
                                 "确保 JSON 完整闭合，不要代码块，不要解释。"
                                 if truncated else
                                 "你的输出不符合要求：%s。请重新输出：只给一个 JSON 对象"
                                 "（shots/assets/speakers），不要代码块包裹，不要解释。" % exc)
                    yield {"note": "retry", "retry_error": err}
                    messages = messages + [
                        {"role": "assistant", "content": text[:1500]},
                        {"role": "user", "content": retry_msg}]
            if not done and not emitted_error:
                yield {"error": err or "分镜生成失败"}
    except Exception as exc:
        yield {"error": str(exc)}