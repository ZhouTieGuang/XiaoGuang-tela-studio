"""媒体常量与纯函数：项目画幅、17k+5 帧数网格、时长↔帧换算。"""
import math

FPS = 24
MIN_FRAMES = 5
MAX_FRAMES = 192

DEFAULT_PROJECT_ASPECT = "9:16"
# 项目画幅：决定视频输出尺寸（32 的倍数）、场景空镜尺寸和分镜提示词构图说明。
# 视频分高/中/低三档（video_sizes），中档 = H3 原生 768p（短边 768，32 对齐），也是默认尺寸 video_size。
VIDEO_SIZE_TIERS = ("high", "medium", "low")
PROJECT_ASPECT_INFO = {
    "9:16": {"label": "9:16 竖屏", "orientation": "竖屏", "video_size": "768x1344",
             "video_sizes": {"high": "864x1536", "medium": "768x1344", "low": "576x1024"},
             "scene_size": "768x1344", "scene_aspect": "9:16 竖构图"},
    "16:9": {"label": "16:9 横屏", "orientation": "横屏", "video_size": "1344x768",
             "video_sizes": {"high": "1536x864", "medium": "1344x768", "low": "1024x576"},
             "scene_size": "1344x768", "scene_aspect": "16:9 横构图"},
    "3:4": {"label": "3:4 竖屏", "orientation": "竖屏", "video_size": "768x1024",
            "video_sizes": {"high": "864x1152", "medium": "768x1024", "low": "576x768"},
            "scene_size": "768x1024", "scene_aspect": "3:4 竖构图"},
    "4:3": {"label": "4:3 横屏", "orientation": "横屏", "video_size": "1024x768",
            "video_sizes": {"high": "1152x864", "medium": "1024x768", "low": "768x576"},
            "scene_size": "1024x768", "scene_aspect": "4:3 横构图"},
    "1:1": {"label": "1:1 方形", "orientation": "方形", "video_size": "768x768",
            "video_sizes": {"high": "960x960", "medium": "768x768", "low": "576x576"},
            "scene_size": "1024x1024", "scene_aspect": "1:1 方形构图"},
}

# H3 帧数网格：17k+5（5, 22, ..., 192）
FRAME_GRID = [17 * k + 5 for k in range(0, 12)]


def normalize_project_aspect(aspect) -> str:
    s = str(aspect or "").strip().replace("：", ":")
    return s if s in PROJECT_ASPECT_INFO else DEFAULT_PROJECT_ASPECT


def project_aspect_info(proj) -> dict:
    aspect = normalize_project_aspect((proj or {}).get("aspect") if isinstance(proj, dict) else "")
    info = dict(PROJECT_ASPECT_INFO[aspect])
    info["video_sizes"] = dict(info["video_sizes"])
    info["aspect"] = aspect
    return info


def project_video_size(proj, tier: str = "") -> str:
    """项目视频尺寸：默认原生（中档），可指定 tier=high/medium/low 取对应挡位。"""
    info = project_aspect_info(proj)
    t = str(tier or "").strip().lower()
    if t in VIDEO_SIZE_TIERS:
        return info["video_sizes"][t]
    return info["video_size"]


def snap_frames(seconds):
    """目标秒数 -> 17k+5 帧网格（向上取整，上限 192）。"""
    try:
        s = float(seconds)
    except (TypeError, ValueError):
        return None
    if s <= 0:
        return None
    frames = 17 * math.ceil((24.0 * s - 5.0) / 17.0) + 5
    return min(frames, MAX_FRAMES)


def snap_frames_raw(n):
    """任意帧数 -> 吸附到最近的合法网格帧（向上）。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    if n < MIN_FRAMES:
        return MIN_FRAMES
    for g in FRAME_GRID:
        if n <= g:
            return g
    return MAX_FRAMES


def is_valid_frames(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and n in FRAME_GRID


def frames_to_seconds(frames) -> float:
    try:
        return round(float(frames) / float(FPS), 2)
    except (TypeError, ValueError):
        return 0.0


def duration_choices(start: int = 1, end: int = 10) -> list:
    """1–10 秒下拉选项 -> [{"seconds": s, "frames": snap_frames(s)}]（去重后按秒数升序）。"""
    out, seen = [], set()
    for s in range(int(start), int(end) + 1):
        fr = snap_frames(s)
        if fr is None or fr in seen:
            continue
        seen.add(fr)
        out.append({"seconds": s, "frames": fr})
    return out