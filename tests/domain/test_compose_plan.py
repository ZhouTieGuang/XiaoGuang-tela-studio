from studio.domain import compose_plan as C


PROJ = {
    "scenes": [
        {"id": "S01", "shots": [{"id": "SH01", "title": "起", "frames": 107}, {"id": "SH02", "frames": 124}]},
        {"id": "S02", "shots": [{"id": "SH03", "frames": 73}]},
    ],
    "shot_media": {"sh01": {"picked": "vidA"}, "SH03": {"picked": ""}},
}


def test_scope():
    assert C.normalize_compose_scope(None) == "all"
    assert C.normalize_compose_scope("__all__") == "all"
    assert C.normalize_compose_scope("s01") == "S01"
    assert C.normalize_compose_scope("bad/scope") == ""
    assert C.compose_scope_exists(PROJ, "all") is True
    assert C.compose_scope_exists(PROJ, "S02") is True
    assert C.compose_scope_exists(PROJ, "S09") is False


def test_shot_list_and_fingerprint():
    all_shots = C.compose_shot_list(PROJ)
    assert [s["shot"] for s in all_shots] == ["SH01", "SH02", "SH03"]
    assert all_shots[0]["vid"] == "vidA" and all_shots[1]["vid"] == ""
    s2 = C.compose_shot_list(PROJ, "S02")
    assert [s["shot"] for s in s2] == ["SH03"]
    fp = C.compose_fingerprint(all_shots)
    assert fp == C.compose_fingerprint(C.compose_shot_list(PROJ))
    assert fp != C.compose_fingerprint(C.compose_shot_list(PROJ, "S01"))


def test_build_concat_command():
    infos = [
        {"duration": 4.46, "width": 736, "height": 1312, "has_audio": True},
        {"duration": 3.0, "width": 737, "height": 1311, "has_audio": False},
    ]
    out = C.build_concat_command("ffmpeg", ["a.mp4", "b.mp4"], infos, "final.mp4")
    cmd = out["cmd"]
    assert out["width"] == 736 and out["height"] == 1312
    assert round(out["total_duration"], 2) == 7.46
    assert cmd.count("-i") == 2 and cmd[-1] == "final.mp4"
    fc = cmd[cmd.index("-filter_complex") + 1]
    assert "scale=736:1312:force_original_aspect_ratio=decrease" in fc
    assert "fps=24" in fc
    assert "aresample=48000" in fc
    assert "anullsrc=r=48000:cl=stereo,atrim=0:3.000" in fc
    assert "concat=n=2:v=1:a=1[outv][outa]" in fc
    assert "-pix_fmt" in cmd and "yuv420p" in cmd
    try:
        C.build_concat_command("ffmpeg", ["a.mp4"], [], "x.mp4")
    except ValueError:
        pass
    else:
        raise AssertionError("空 infos 应抛 ValueError")