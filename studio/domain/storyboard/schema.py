"""分镜 schema 常量（tela-h3-storyboard 规范：资产编号、槽位上限、六段式 prompt 段名）。"""

PROMPT_SECTIONS = ("subject_definitions:", "summary:", "retention_analysis:",
                   "detailed_description:", "overall_soundscape:", "non_diegetic_music:")
MAX_SHOT_REFS = 9  # 工作台图片参考上限（包含 prev_tail 尾帧槽）
ASSET_GROUPS = (("characters", "C", "人物资产（C）"), ("props", "P", "道具资产（P）"), ("scenes", "SC", "场景资产（SC）"))
ASSET_GROUP_KEYS = ("characters", "props", "scenes")
ASSET_PREFIX = {"characters": "C", "props": "P", "scenes": "SC"}
ASSET_STATUSES = ("existing", "need_image", "optional")
ASSET_STATUS_CN = {"existing": "已有参考图（沿用）", "need_image": "需出图", "optional": "可选配套（不占槽）"}
ASSET_FORM = {"characters": "9:16 角色设定图", "props": "3:4 单体道具图", "scenes": "9:16 空镜"}

SHOT_ID_RE = r"^SH\d{2,}$"
SCENE_ID_RE = r"^S\d{1,2}$"
SPEAKER_ID_RE = r"^S\d{1,2}$"
PROJECT_ID_RE = r"^[a-z0-9][a-z0-9_-]{1,39}$"