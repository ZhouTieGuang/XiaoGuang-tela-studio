from studio.domain import media


def test_frame_grid_and_snap():
    assert media.FRAME_GRID == [5, 22, 39, 56, 73, 90, 107, 124, 141, 158, 175, 192]
    assert media.snap_frames(3) == 73
    assert media.snap_frames(4) == 107
    assert media.snap_frames(5) == 124
    assert media.snap_frames(6) == 158
    assert media.snap_frames(8) == 192
    assert media.snap_frames(20) == 192
    assert media.snap_frames(0) is None
    assert media.snap_frames("abc") is None


def test_snap_frames_raw():
    assert media.snap_frames_raw(1) == 5
    assert media.snap_frames_raw(5) == 5
    assert media.snap_frames_raw(6) == 22
    assert media.snap_frames_raw(108) == 124
    assert media.snap_frames_raw(999) == 192
    assert media.snap_frames_raw(None) is None
    assert media.is_valid_frames(107) is True
    assert media.is_valid_frames(100) is False
    assert media.is_valid_frames(True) is False


def test_aspect_info():
    assert media.normalize_project_aspect("16：9") == "16:9"
    assert media.normalize_project_aspect("3：4") == "3:4"
    assert media.normalize_project_aspect("2:1") == media.DEFAULT_PROJECT_ASPECT
    assert set(media.PROJECT_ASPECT_INFO) == {"16:9", "9:16", "3:4", "4:3", "1:1"}
    natives = {"16:9": "1344x768", "9:16": "768x1344", "3:4": "768x1024", "4:3": "1024x768", "1:1": "768x768"}
    for aspect, native in natives.items():
        info = media.project_aspect_info({"aspect": aspect})
        assert info["video_size"] == native and info["video_sizes"]["medium"] == native
        assert media.project_video_size({"aspect": aspect}) == native
        for tier in ("high", "medium", "low"):
            w, h = map(int, info["video_sizes"][tier].split("x"))
            assert w % 32 == 0 and h % 32 == 0
            assert media.project_video_size({"aspect": aspect}, tier) == info["video_sizes"][tier]
        assert (int(native.split("x")[0]) * int(native.split("x")[0]) > 0)
    proj = {"aspect": "16:9"}
    info = media.project_aspect_info(proj)
    assert info["scene_size"] == "1344x768"
    assert info["aspect"] == "16:9"
    assert media.project_video_size({"aspect": "3:4"}, "bad") == "768x1024"
    assert media.project_aspect_info(None)["aspect"] == "9:16"


def test_duration_choices_cover_1_to_10s():
    choices = media.duration_choices(1, 10)
    secs = [c["seconds"] for c in choices]
    # 8/9/10s 都会吸附到 192 帧，去重后只留 8s（下拉仍是 1-10 秒，由调用方按需展示）
    assert secs == list(range(1, 9))
    assert all(c["frames"] in media.FRAME_GRID for c in choices)
    assert choices[-1] == {"seconds": 8, "frames": 192}
    assert media.frames_to_seconds(107) == 4.46