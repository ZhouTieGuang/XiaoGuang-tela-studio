# -*- coding: utf-8 -*-
"""中译英发送层：六段结构、标签保护、硬首帧清理、图片自然英文与缓存。"""
import re

import pytest

from studio.services import translation as T


@pytest.fixture
def cfg():
    return {"llm": {"provider": "custom", "model": "test", "base_url": "http://example.invalid", "api_key": "k"}}


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    p = tmp_path / "translation_cache.json"
    monkeypatch.setattr(T, "cache_path", lambda: str(p))
    return p


def _fake_request_factory(calls):
    def fake(llm, items, domain, context):
        calls.append([it["id"] for it in items])
        out = {}
        for it in items:
            # 只替换中文为英文占位词，保留 [[T0]] 占位符与所有英文/数字，足够过结构校验
            en = re.sub(r"[\u3400-\u4dbf\u4e00-\u9fff]+", "word", it["text"])
            en = en.replace("，", ", ").replace("。", ". ").replace("：", ": ")
            out[it["id"]] = en.strip()
        return out
    return fake


VIDEO_PROMPT = """subject_definitions:
<Scene 1>: <Picture 1> 桃园结义空地，午后斜阳。
<Subject 1>: <Picture 2> 关羽，长须垂胸。
<Subject 2>: <Picture 3> 本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。

summary:
[reference generation] 关羽抬眼立誓。对白共10字。

retention_analysis:
<Scene 1> (贯穿 [Shot 1]): 场景布局 fully_preserved from <Picture 1>.
<Subject 1> (贯穿 [Shot 1]): 关羽的外观 fully_preserved from <Picture 2>.
<Subject 2> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图 from <Picture 3>.

detailed_description:
[Shot 1] 【首帧约束】第 0 帧与 <Picture 3> 硬首帧完全一致。 【开头状态】关羽在画面左。0.5s <Subject 1> (S3) 男声，关羽抬眼说道：<d>[Chinese] 不求同年同月同日生。</d> 1.5s 镜头回稳，关羽仍跪在案前。
【物理反馈】长须微动。
【结束状态】关羽在画面左跪。

overall_soundscape:
桃园风声。

non_diegetic_music: N/A"""


def test_video_translation_structure_first_frame_tags_and_cache(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(T, "_request_translations", _fake_request_factory(calls))
    first = T.translate_video_prompt(cfg, VIDEO_PROMPT, has_first_frame=True, tail_slot=3)
    out = first["prompt_en"]
    names = ["subject_definitions:", "summary:", "retention_analysis:", "detailed_description:",
             "overall_soundscape:", "non_diegetic_music:"]
    positions = [out.index(n) for n in names]
    assert positions == sorted(positions)
    # 硬首帧不占 <Picture K>：尾帧 Subject/Picture 行、首帧承接 retention 行和 Picture 3 引用都被清理
    assert "<Picture 3>" not in out
    assert "<Subject 2>" not in out
    assert "本镜硬首帧" in VIDEO_PROMPT and "本镜硬首帧" not in out
    # task prefix 升级为 keyframe completion + reference generation；中文稿里的「对白共N字」不进发送稿
    assert "[keyframe completion + reference generation]" in out
    assert "对白共" not in out and "Dialogue totals" not in out
    # 标签/时间码/台词/说话人保持
    assert "0.5s" in out and "1.5s" in out
    assert "0. 5s" not in out and "1. 5s" not in out
    assert "<d>[Chinese] 不求同年同月同日生。</d>" in out
    assert "(S3)" in out and "<Subject 1>" in out
    assert "Opening frame constraint:" in out and "Opening state:" in out
    assert "Physical feedback:" in out and "Final state:" in out
    assert first["translated"] > 0
    assert not T._has_han_outside_dialogue(out)

    # 第二次相同调用全部命中缓存，不再请求 LLM
    n_calls = len(calls)
    second = T.translate_video_prompt(cfg, VIDEO_PROMPT, has_first_frame=True, tail_slot=3)
    assert second["prompt_en"] == out
    assert second["translated"] == 0 and second["cached"] > 0
    assert len(calls) == n_calls


def test_video_translation_rejects_incomplete_structure(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(T, "_request_translations", _fake_request_factory(calls))
    broken = VIDEO_PROMPT.replace("detailed_description:\n", "")
    broken = broken.replace("【首帧约束】第 0 帧与 <Picture 3> 硬首帧完全一致。 【开头状态】关羽在画面左。0.5s <Subject 1> (S3) 男声，关羽抬眼说道：<d>[Chinese] 不求同年同月同日生。</d> 1.5s 镜头回稳，关羽仍跪在案前。\n【物理反馈】长须微动。\n【结束状态】关羽在画面左跪。\n", "")
    with pytest.raises(T.TranslationError, match="结构不完整"):
        T.translate_video_prompt(cfg, broken, has_first_frame=True, tail_slot=3)


def test_video_translation_rejects_changed_dialogue(cfg, monkeypatch):
    def fake(llm, items, domain, context):
        # 故意把受保护的 [[T*]] 全删掉，模拟翻译改坏台词
        return {it["id"]: re.sub(r"[\u3400-\u4dbf\u4e00-\u9fff]+", "word", re.sub(r"\[\[T\d+\]\]", "", it["text"]))
                for it in items}
    monkeypatch.setattr(T, "_request_translations", fake)
    with pytest.raises(T.TranslationError):
        T.translate_video_prompt(cfg, VIDEO_PROMPT, has_first_frame=True, tail_slot=3)


def test_image_translation_ideogram_natural_and_part_cache(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(T, "_request_translations", _fake_request_factory(calls))
    prompt1 = "统一中国水墨写意动画风格：宣纸水墨，墨分五色。\n关羽，红脸长须，绿袍。\n角色定妆照：正面全身站立，纯白无缝背景。\n9:16 竖构图"
    r1 = T.translate_image_prompt(cfg, prompt1)
    assert r1["dropped_aspect"] == ["9:16 竖构图"]
    assert "9:16" not in r1["prompt_en"] and "<Picture" not in r1["prompt_en"]
    assert "subject_definitions:" not in r1["prompt_en"]
    assert not T._has_han_outside_dialogue(r1["prompt_en"], allow_quoted=True)
    assert r1["translated"] == 3
    n1 = len(calls)

    # 第二张资产复用相同风格/指令行，只翻译新的主体行
    prompt2 = "统一中国水墨写意动画风格：宣纸水墨，墨分五色。\n张飞，豹头环眼，黑短褐。\n角色定妆照：正面全身站立，纯白无缝背景。\n9:16 竖构图"
    r2 = T.translate_image_prompt(cfg, prompt2)
    assert r2["translated"] == 1 and r2["cached"] == 2
    assert len(calls) == n1 + 1
    assert len(calls[-1]) == 1


def test_mock_provider_keeps_source_for_unit_tests(monkeypatch):
    calls = []
    monkeypatch.setattr(T, "_request_translations", _fake_request_factory(calls))
    cfg = {"llm": {"provider": "mock", "model": "mock"}}
    out = T.translate_video_prompt(cfg, VIDEO_PROMPT, has_first_frame=True, tail_slot=3)
    assert out["prompt_en"] == VIDEO_PROMPT.strip()
    assert out["mock"] is True and calls == []
    img = T.translate_image_prompt(cfg, "山间小屋，9:16 竖构图")
    assert img["prompt_en"] == "山间小屋，9:16 竖构图" and img["mock"] is True