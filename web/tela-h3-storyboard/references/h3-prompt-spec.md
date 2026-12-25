# MiniMax H3 六段式提示词规范

每镜 = 1 个 Tela storyboard shot = 1 次 MiniMax H3 Ref2VA 独立生成。每镜必须先写 Tela shot 字段表，再写一个代码块，代码块内严格包含以下六段（顺序固定）。

## 1. 每镜字段表

```markdown
| Tela shot 字段 | 值 |
| --- | --- |
| frames | 158 |
| seconds | 6.58（脚本目标 6s，Tela 按 24fps 取整） |
| refs 顺序 | `<Picture 1>` SC02 断墙托孤处；`<Picture 2>` C01 赵云；`<Picture 3>` C03 糜夫人；`<Picture 4>` P03 阿斗与襁褓 |
```

- `frames` 必须属于 `17k+5` 网格且 ≤192。
- `seconds` = frames / 24，保留两位小数。
- `refs 顺序` 数量 = 代码块内 `<Picture N>` 的最大编号 N；编号从 1 连续。每个槽位标注资产编号与名称，复用写“复用”。

## 2. 六段式结构

```
subject_definitions:
<Scene 1>: <Picture 1> 中的[场景资产名]，保持其空间布局、地形结构、色调与光照方向不变。
<Subject 1>: <Picture 2> 中的[角色/道具]，保持其面容、发型、体型、服饰/结构完全不变。
...

summary:
[reference generation] 一句话概括本镜事件、动作与画面节奏（普通镜头用此前缀；含 prev_tail 硬首帧的镜头改为 [keyframe completion + reference generation]，不写“对白共N字”等编辑统计）。

retention_analysis:
<Scene 1> (贯穿 [Shot 1]): [场景保留点] fully_preserved from <Picture 1>。
<Subject 1> (贯穿 [Shot 1]): [主体保留点] fully_preserved from <Picture 2>。
...

detailed_description:
[Shot 1] 【开头状态】0.0s [景别/机位/状态] ... 0.5s ... 【物理反馈】... 【结束状态】... 画面无字幕、无水印。

overall_soundscape:
[环境声、动作声，不含台词文本]

non_diegetic_music: N/A
```

## 3. 字段规则

### subject_definitions

- `<Scene 1>` 永远对应 `<Picture 1>`，写场景名 + 保持项（布局、地形、光线、色调）。
- `<Subject N>` 对应 `<Picture N+1>`；编号连续、从 1 开始；与 refs 表数量一致。
- 可选的上一镜尾帧参考 `prev_tail` 固定放最后一个槽位（如 `<Picture 4>` 对应 `TAIL_SH01`），同样按 `<Subject 3>: <Picture 4>` 编号；`subject_definitions` 写“本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续”。发送稿中该槽作为 `--first-frame` 硬首帧使用，会移除对应的 `<Picture K>`/`<Subject N>` 引用。
- 只写“保持/不变”的锁定项，不写本镜新动作。
- 复用的角色/场景可注明“（与 SHxx 同一角色/场景）”。

### summary

- 普通镜头以 `[reference generation]` 开头；含 `prev_tail` 硬首帧的镜头以 `[keyframe completion + reference generation]` 开头。
- 覆盖：本镜发生了什么、关键动作与画面节奏。有对白时写清说话动作，但不摘抄台词原文、不写引号台词，也不写“对白共N字”这类字数统计；无对白只写画面动作。
- 所有台词原文只写在 `detailed_description` 的 `<d>` 标签内。

### retention_analysis

- 必须覆盖 `<Scene 1>` 和全部 `<Subject N>`。
- 每行格式：`<Subject N> (贯穿 [Shot 1]): 保留点 fully_preserved from <Picture N+1>。`
- 跨镜承接时，保留点写“与 SHxx 同一场景/服装状态/道具位置”。
- `prev_tail` 槽位写：`<Subject N> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图、景别、站位与朝向 from <Picture N+1>.`（发送稿会移除该行）。

### detailed_description

- 以 `[Shot 1]` 开头；每镜默认只有 `[Shot 1]` 一个连续镜头。若 prompt 内真的需要硬切，才使用 `[Shot 2] At 00:SS.mmm`，并在 summary 说明。
- 必含 `【开头状态】`、逐 0.5s 左右时间码动作、`【物理反馈】`、`【结束状态】`。
- 景别、机位、推拉摇移、跟随、俯仰等运镜全部写在时间线里，不另设【镜头】段。
- 动作要具体可拍：身体重心、手部、兵器、马匹/道具运动、尘土、布料反馈。
- 台词格式：`<Subject N> (S#) 角色名说道：<d>[Chinese] 台词</d>`，N 为说话人在本镜 refs 的槽位号减 1；本镜首次发声在标签外补简洁声音身份；画外音写 `角色名 (S#)（画外）说道`。只允许使用定义过的 `<Subject N>`，禁止 `<Object N>` 等未定义标签。
- 结束状态必须标“画面无字幕、无水印”；无血腥、无伤口特写（除非题材需要）。
- 不要写“完美、震撼、电影感爆棚”等抽象评价，写可见画面。

### overall_soundscape

- 只写环境声、动作声、兵器/布料/马蹄/呼吸声；不写配乐，也不写台词文本、说话人编号或 `<d>` 标签（所有 `<d>` 台词只写在 `detailed_description` 的时间线里）。

### non_diegetic_music

- 默认 `N/A`；只有用户明确要求配乐方向时才改为简短描述。

## 4. 帧数与时间码

- 24fps；Tela 帧网格为 `17k + 5`：
  `5, 22, 39, 56, 73, 90, 107, 124, 141, 158, 175, 192`。
- 公式：`frames = 17 * ceil((24 * target_seconds - 5) / 17) + 5`，上限 192；超出则拆镜。
- 实际时长（秒）= `frames / 24`；保留两位小数。
- 总时长 = 所有镜头 frames 之和 / 24；在总览表下方注明“约 XXs”。

常用换算：

| 目标时长 | 目标帧 | Tela frames | 实际秒 |
| --- | --- | --- | --- |
| 3s | 72 | 73 | 3.04 |
| 4s | 96 | 107 | 4.46 |
| 5s | 120 | 124 | 5.17 |
| 6s | 144 | 158 | 6.58 |
| 7s | 168 | 175 | 7.29 |
| 8s | 192 | 192 | 8.00 |

## 5. 槽位映射规则

- 一槽一图：`<Picture N>` 只能对应单张独立资产图。
- 反例：`<Picture 5> 远处赵云与白马`、`<Picture 1> 曹军旗阵与绊马索`（两个以上独立物体合在一张参考图）。
- 正例：`<Picture 4> 赵云`、`<Picture 5> 白马`；障碍/人群/烟尘如果没有独立图，写进场景文字描述。
- `<Picture 1>` 通常固定给场景，但必须在 refs 表中体现，不能只在正文里引用而漏掉槽位。
- 场景必须来自资产库 SC 清单；不得写没出图的场景名充数。

## 6. 对白与说话人

- 在全局开篇建说话人表：`S1 赵云；S2 糜夫人；S3 曹操；S4 曹洪；S5 张飞；S6 刘备；S7 旁白；S8 曹将`。
- 首次出现的角色补进表，跨镜不复用冲突编号。
- `<d>[Chinese] 台词</d>` 内的文字即实际对白，不要在其中写标点以外说明。
- 语速参考：正常 3–4 字/秒，紧张/动作段 2–3 字/秒；每镜对白字数 ≤ 时长×4，避免嘴型赶不上。

## 7. 上一镜硬首帧（prev_tail，可选）

只用于**同一场相邻镜头、本镜开头直接延续上一镜结束瞬间**（姿态、站位、手持道具、光线时刻一致）；本场第一镜、反打、换景、换主体或时间跳跃不加。项目稿中尾帧槽固定放 refs 最后、**不替换 `<Picture 1>` 场景槽**；Tela 预填时会抽取上一镜成片最后一帧，作为 `--first-frame` 第 0 帧硬首帧，**发送稿不占 `<Picture K>` 槽**。

- refs 最后追加一槽：`| refs 顺序 | ...；`<Picture 4>` TAIL_SH01 上一镜结束帧（承接 SH01） |`
- subject_definitions：`<Subject 3>: <Picture 4> 本镜硬首帧（上一镜结束帧）：第 0 帧以该首帧为准，保持其景别、构图、人物站位、朝向与场景布局；后续动作从首帧自然延续。`
- retention_analysis：`<Subject 3> (贯穿 [Shot 1]): 首帧承接上一镜尾帧的构图、景别、站位与朝向 from <Picture 4>.`
- summary：以 `[keyframe completion + reference generation]` 开头；`detailed_description` 的【开头状态】只写画面内人物所在区域与人数（静态朝向/姿态/景别以首帧为准），需要指代开场画面时写“本镜硬首帧/首帧”，不要把尾帧槽写成 `<Subject N>`/`<Picture N>` 或当作新增人物，也不要自行编写【首帧约束】（系统预填/发送时补充）。
- 发送稿会移除尾帧的 `<Subject N>`/`<Picture K>` 行与引用，把首帧约束写为“第 0 帧与本镜硬首帧完全一致”，并将 summary 前缀升级为 `[keyframe completion + reference generation]`。
- Tela Studio 预填时会自动抽取上一镜成片视频的最后一帧作为硬首帧；若上一镜尚未绑定成片，会提示缺失。

## 8. 完整示例骨架（仅结构示范）

```
subject_definitions:
<Scene 1>: <Picture 1> 中的长坂坡断墙托孤处，保持其空间布局、残垣结构、冷灰底色与墙缝暖光方向不变。
<Subject 1>: <Picture 2> 中的赵云，保持其面容、发型、体型、银白甲胄与白色披风完全不变。
<Subject 2>: <Picture 3> 中的糜夫人，保持其面容、发型、汉服、体态与服饰颜色完全不变。
<Subject 3>: <Picture 4> 中的阿斗与襁褓，保持其面容、襁褓结构、布料颜色和包裹方式完全不变。

summary:
[reference generation] 赵云走入断墙角落，糜夫人将阿斗双手递出，赵云稳稳接住，镜头缓慢推近两人；含 prev_tail 硬首帧时改用 [keyframe completion + reference generation] 开头。

retention_analysis:
<Scene 1> (贯穿 [Shot 1]): 断墙、残木、碎石、左侧入画通道和冷暖光线 fully_preserved from <Picture 1>。
<Subject 1> (贯穿 [Shot 1]): 赵云面容、发型、甲胄、披风与体态 fully_preserved from <Picture 2>。
<Subject 2> (贯穿 [Shot 1]): 糜夫人面容、发型、汉服和坐姿 fully_preserved from <Picture 3>。
<Subject 3> (贯穿 [Shot 1]): 阿斗襁褓颜色、包裹结构和体积 fully_preserved from <Picture 4>。

detailed_description:
[Shot 1] 【开头状态】0.0s 中近景平视固定，糜夫人坐在断墙旁，怀中抱着阿斗，赵云尚未入画。0.5s <Subject 1> (S1) 赵云从画面左侧走入，镜头缓慢右移跟随，说道：<d>[Chinese] 夫人莫慌。</d> ... 【物理反馈】... 【结束状态】... 画面无字幕、无水印。

overall_soundscape:
断墙外风声，远处厮杀声，脚步踩碎石声，襁褓布料摩擦声。

non_diegetic_music: N/A
```