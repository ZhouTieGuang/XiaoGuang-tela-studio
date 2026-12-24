# -*- coding: utf-8 -*-
from studio.domain.compose_plan import build_concat_command
from studio.services import subtitles as S


def test_nominal_times_follow_dialogue_tags():
    prompt = "0.5s 抬头。\n1.2s 张飞喊：<d>第一句</d>\n3.8s 关羽说：<d>第二句</d>"
    assert S.parse_nominal_times(prompt, 2) == [1.2, 3.8]
    assert S.parse_nominal_times("没有时间码 <d>一句</d>", 1) == [None]


def test_split_text_chunks_keeps_original_text_and_limits_width():
    chunks = S.split_text_chunks("我路过，一刀劈了他。官府画影图形，我推车贩枣，走了五六年。")
    assert chunks == ["我路过，一刀劈了他", "官府画影图形，我推车贩枣", "走了五六年"]
    assert all(len(x) <= S.MAX_CUE_CHARS for x in chunks)


def test_align_dialogue_uses_asr_when_matched_and_falls_back_when_not():
    # 识别字「庄客备乌牛白马摆香案」各字均匀 0.3s，从 1.0s 起
    chars = S._align_norm("庄客备乌牛白马摆香案")
    ts = [(1.0 + i * 0.3, 1.0 + (i + 1) * 0.3) for i in range(len(chars))]
    cues, meta = S.align_dialogue(["庄客！备乌牛白马，摆香案！"], "1.0s <d>庄客！备乌牛白马，摆香案！</d>",
                                  6.0, chars, ts)
    assert meta == {"matched_lines": 1, "fallback_lines": 0}
    assert cues and cues[0]["start"] == 0.95 and abs(cues[0]["end"] - 4.15) < 0.01

    cues2, meta2 = S.align_dialogue(["完全对不上的台词"], "2.0s <d>完全对不上的台词</d>",
                                    6.0, "abc", [(0.1, 0.2), (0.2, 0.3), (0.3, 0.4)])
    assert meta2 == {"matched_lines": 0, "fallback_lines": 1}
    assert cues2 and cues2[0]["start"] == 2.0 and cues2[0]["end"] > 2.5


def test_write_ass_srt_and_concat_ass_filter(tmp_path):
    cues = [{"start": 0.5, "end": 2.0, "text": "庄客！备乌牛白马，摆香案！"}]
    ass = tmp_path / "final.ass"
    srt = tmp_path / "final.srt"
    S.write_ass_srt(cues, 736, 1312, str(ass), str(srt))
    a = ass.read_text(encoding="utf-8")
    s = srt.read_text(encoding="utf-8")
    assert "PlayResX: 736" in a and "PlayResY: 1312" in a
    assert "Dialogue: 0,0:00:00.50,0:00:02.00,Default" in a
    assert "00:00:00,500 --> 00:00:02,000" in s and "庄客！备乌牛白马，摆香案！" in s

    infos = [{"duration": 2.0, "width": 736, "height": 1312, "has_audio": True}]
    out = build_concat_command("ffmpeg", ["a.mp4"], infos, "final.mp4", ass_name="final.ass")
    fc = out["cmd"][out["cmd"].index("-filter_complex") + 1]
    assert "concat=n=1:v=1:a=1[catv][outa]" in fc
    assert "[catv]ass=filename=final.ass[outv]" in fc