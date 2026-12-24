# -*- coding: utf-8 -*-
"""
全相对路径与自包含目录布局（架构文档 §5.6 / ADR-007）。

约定：
- 项目根 ``ROOT`` 由本文件位置推导（<ROOT>/studio/core/paths.py → parents[2]），
  与当前工作目录、用户 home、盘符无关；测试/多实例可用环境变量 ``STUDIO_ROOT`` 覆盖。
- 配置里的目录默认值一律写相对 ``ROOT`` 的 POSIX 路径（如 ``workspace``、``runtime/tela``），
  只有用户显式填了绝对路径才按绝对路径处理；相对路径一律相对 ``ROOT``，不是相对 cwd。
- 启动时 ``bootstrap_dirs()`` 自动把所有目录建出来；业务代码只经本模块解析路径。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# studio/core/paths.py -> parents[0]=core, [1]=studio, [2]=项目根
_CODE_ROOT = Path(__file__).resolve().parents[2]


def _detect_root() -> Path:
    env = (os.environ.get("STUDIO_ROOT") or "").strip()
    if env:
        return Path(os.path.expanduser(env)).resolve()
    return _CODE_ROOT


#: 项目根（数据、引擎、模型、代码都在它下面；整个目录可整体拷贝/改名/换盘）
ROOT: Path = _detect_root()

#: 默认目录清单（相对 ROOT）——写进 config/studio.json 的 paths 段；新增目录须同时登记到
#: 这里、bootstrap_dirs() 与 .gitignore
DEFAULT_PATHS: dict[str, str] = {
    "workspace": "workspace",          # 运行数据根（项目/媒体/导入/草稿/备份/日志/state）
    "import_dir": "workspace/import",  # 导入收件箱：外部素材放这里，扫描后入库
    "drafts": "workspace/drafts",      # 片场工作草稿（draft.json + files/）
    "backups": "workspace/backups",    # 项目快照
    "logs": "workspace/logs",          # studio.log / serve.log
    "models": "models",                # 模型权重根（可用目录联接挂载已有模型目录）
    "engine": "runtime/tela",          # 上游 Tela 发行包（bin/ lib/ assets/ presets/ include/）
    "downloads": "runtime/downloads",  # 升级包缓存、备份、临时文件
    "ffmpeg": "",                      # 留空 = 自动发现
}

#: workspace 下自动创建的子目录（相对 workspace）
WORKSPACE_SUBDIRS = (
    "projects", "media", "media/images", "media/videos", "media/audio",
    "import", "drafts", "backups", "logs", "state",
)

#: models 下自动创建的子目录
MODEL_SUBDIRS = ("diffusion_models", "text_encoders", "vae", "loras", "checkpoints")

#: 配置里明确可改的路径键（config_dir 固定为 ROOT/config，不参与覆盖）
CONFIGURABLE_KEYS = tuple(DEFAULT_PATHS.keys())

_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def resolve(value=None, default: str = "") -> Path:
    """把配置值解析为绝对路径：显式值优先；空则用 default；相对路径相对 ROOT。"""
    raw = str(value).strip() if value is not None else ""
    if raw:
        raw = os.path.expanduser(raw)
    else:
        raw = str(default or "").strip()
    if not raw:
        raise ValueError("path value and default are both empty")
    p = Path(raw)
    if not p.is_absolute():
        p = ROOT / p
    return p.resolve()


def is_portable_default(value: str) -> bool:
    """默认值必须是不带盘符、不带 ~ 的相对路径（CI / review 约束）。"""
    s = str(value or "").strip()
    if not s:
        return True
    return not (_DRIVE_RE.match(s) or s.startswith("~") or s.startswith("%"))


def resolve_paths(raw: dict | None = None) -> dict[str, Path]:
    """按 config['paths'] 算出全部运行期目录的绝对路径。"""
    raw = raw if isinstance(raw, dict) else {}

    def _explicit(key: str) -> str:
        v = raw.get(key)
        return v.strip() if isinstance(v, str) and v.strip() else ""

    workspace = resolve(_explicit("workspace"), DEFAULT_PATHS["workspace"])
    layout: dict[str, Path] = {
        "workspace": workspace,
        "projects": resolve(_explicit("projects"), str(workspace / "projects")),
        "media": resolve(_explicit("media"), str(workspace / "media")),
        "import_dir": resolve(_explicit("import_dir"), str(workspace / "import")),
        "drafts": resolve(_explicit("drafts"), str(workspace / "drafts")),
        "backups": resolve(_explicit("backups"), str(workspace / "backups")),
        "logs": resolve(_explicit("logs"), str(workspace / "logs")),
        "state": resolve(_explicit("state"), str(workspace / "state")),
        # 配置目录固定为 ROOT/config（配置本身的位置不能再由配置决定）
        "config_dir": ROOT / "config",
        "models": resolve(_explicit("models"), DEFAULT_PATHS["models"]),
        "engine": resolve(_explicit("engine"), DEFAULT_PATHS["engine"]),
        "downloads": resolve(_explicit("downloads"), DEFAULT_PATHS["downloads"]),
        "web": ROOT / "web",
    }
    layout["images"] = layout["media"] / "images"
    layout["videos"] = layout["media"] / "videos"
    layout["audio"] = layout["media"] / "audio"
    ff = _explicit("ffmpeg")
    layout["ffmpeg"] = resolve(ff, "") if ff else None  # 留空 = 自动发现
    return layout


def engine_exe(engine_dir) -> Path:
    """tela 可执行文件位置由引擎目录推导（不再写进配置）。"""
    return Path(engine_dir) / "bin" / ("tela.exe" if os.name == "nt" else "tela")


def bootstrap_dirs(raw: dict | None = None, layout: dict | None = None) -> dict[str, Path]:
    """启动时创建全部默认目录（已存在则跳过），返回解析后的布局。"""
    layout = layout or resolve_paths(raw)
    for key in ("workspace", "config_dir", "import_dir", "drafts", "backups", "logs",
                "projects", "media", "images", "videos", "audio", "state"):
        layout[key].mkdir(parents=True, exist_ok=True)
    models = layout["models"]
    models.mkdir(parents=True, exist_ok=True)
    for sub in MODEL_SUBDIRS:
        (models / sub).mkdir(exist_ok=True)
    layout["engine"].mkdir(parents=True, exist_ok=True)
    layout["downloads"].mkdir(parents=True, exist_ok=True)
    return layout


def safe_join(base, *parts) -> Path:
    """在 base 目录内拼路径，越界（.. / 绝对路径 / 盘符）抛 ValueError。"""
    base_p = Path(base).resolve()
    target = base_p.joinpath(*parts).resolve()
    if target != base_p and base_p not in target.parents:
        raise ValueError("path escapes base %s: %r" % (base_p, parts))
    return target


def display(p) -> str:
    """给人看的路径：在 ROOT 内的显示为相对路径，否则原样绝对路径。"""
    try:
        pp = Path(p).resolve()
        return pp.relative_to(ROOT).as_posix()
    except Exception:
        return str(p)