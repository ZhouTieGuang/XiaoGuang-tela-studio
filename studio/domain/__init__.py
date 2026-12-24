"""领域层（纯函数，无 I/O）

约束（见 docs/架构设计方案_V1.md §3）：
- 不 import os / subprocess / socket / time，不读写文件、不访问网络、不起线程；
- 时间戳、随机数、路径、外部数据一律由调用方以参数传入；
- 只依赖 Python 标准库的纯逻辑模块（re / math / json / hashlib）。

子包：
  media.py             画幅信息、17k+5 帧数网格、时长↔帧换算
  project.py           项目基础常量
  project_validate.py  项目 JSON 结构校验（只做结构 + 引用存在性）
  style_cards.py       风格卡解析/选择/风格锚句
  assets/sensitive.py  敏感资产（尸体/首级等）合规替代
  assets/normalize.py  资产出图提示词整理（纯内容 + 统一规范）
  text/json_salvage.py LLM JSON 提取与截断救回
  storyboard/          分镜 schema、模板、清洗、渲染、md 校验、参考图规划
  compose_plan.py      合成镜头清单 / 指纹 / ffmpeg 命令构造
  fingerprint.py       资产图与视频帧的内容指纹（防漂移）
"""