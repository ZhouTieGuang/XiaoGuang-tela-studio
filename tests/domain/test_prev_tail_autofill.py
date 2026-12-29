# -*- coding: utf-8 -*-
"""分镜 prev_tail 自动补全：非首镜明确承接上一镜时自动加尾帧槽。"""
from studio.domain.storyboard.normalize import MAX_SHOT_REFS, ensure_scene_prev_tails, renumber_scene_shots


def _shot(sid, start_state, refs=None):
    return {"id": sid, "start_state": start_state, "end_state": "画面无字幕、无水印",
            "refs": list(refs if refs is not None else [{"slot": 1, "asset": "SC01"}])}


def test_auto_adds_prev_tail_for_continuation_shots():
    shots = [
        _shot("SH01", "画面中：刘备在画面左"),
        _shot("SH02", "承接上一镜：周瑜在画面右侧案前，面向诸葛亮"),
        _shot("SH03", "时间省略：是夜，场景转至周瑜营帐"),
        _shot("SH04", "承接上一镜：周瑜抬头看向帐门"),
    ]
    added = ensure_scene_prev_tails(shots)
    assert [a[0] for a in added] == ["SH02", "SH04"]
    t2 = [r for r in shots[1]["refs"] if r.get("type") == "prev_tail"]
    assert len(t2) == 1 and t2[0]["from_shot"] == "SH01" and t2[0]["asset"] == "TAIL_SH01"
    assert t2[0]["slot"] == 2 and t2[0]["reuse"] is False
    assert not any(r.get("type") == "prev_tail" for r in shots[2]["refs"])
    t4 = [r for r in shots[3]["refs"] if r.get("type") == "prev_tail"]
    assert t4 and t4[0]["from_shot"] == "SH03"
    # 再跑一次幂等
    assert ensure_scene_prev_tails(shots) == []


def test_auto_skips_first_full_and_reverse_shots():
    full_refs = [{"slot": i + 1, "asset": f"C{i + 1:02d}"} for i in range(MAX_SHOT_REFS)]
    shots = [
        _shot("SH01", "承接上一镜：本场第一镜不应加", refs=[]),
        _shot("SH02", "承接上一镜：反打，诸葛亮在画面左", refs=full_refs),
        _shot("SH03", "承接上一镜：诸葛亮继续说话", refs=[dict(r) for r in full_refs]),
    ]
    added = ensure_scene_prev_tails(shots)
    assert added == []
    assert not any(r.get("type") == "prev_tail" for s in shots for r in s["refs"])


def test_renumber_scene_shots_maps_auto_tail_to_global_ids():
    raw = [
        _shot("SH01", "画面中：A"),
        _shot("SH02", "承接上一镜：B 看向 A"),
    ]
    items, nxt = renumber_scene_shots(raw, 30)
    assert nxt == 32
    assert items[0]["id"] == "SH30" and items[1]["id"] == "SH31"
    t = [r for r in items[1]["refs"] if r.get("type") == "prev_tail"]
    assert t and t[0]["from_shot"] == "SH30" and t[0]["asset"] == "TAIL_SH30"