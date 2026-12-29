# XiaoGuang

**本地单机 AI 动态漫 / AI 短剧创作台**：把「故事大纲 → 分场剧本 → 结构化分镜（提取资产）→ 资产卡与出图 → 出片（视频生成）→ 成片合成与字幕 → 归档回填」整条链路放进一个本地 Web 界面。

- **后端**：Python 3.10+ / FastAPI + SQLite + 统一任务调度器（`studio/`）
- **前端**：Vue 3 + Pinia + TypeScript + Vite（`web/ui/`，构建产物在 `web/app/`）
- **推理引擎**：上游 [Tela](https://github.com/sfumato-ai/tela)（`tela serve`），视频默认 **MiniMax-H3**，图片默认 **ComfyUI z-image** 或 Tela 本机 **Ideogram 4.6**
- **编剧大脑**：任意 OpenAI 兼容 LLM（内置商汤 SenseNova 预设、自定义与 Mock）
- **默认地址**：Studio `http://127.0.0.1:8770/`，API 文档 `http://127.0.0.1:8770/api/v1/docs`，Tela serve `http://127.0.0.1:8765`

> 所有数据都在项目目录里（全相对路径），整个文件夹可以整体拷贝、改名或换盘；引擎、模型、运行数据不进 Git 仓库。

---

## 目录

1. [功能一览](#1-功能一览)
2. [界面与创作流程](#2-界面与创作流程)
3. [系统要求](#3-系统要求)
4. [快速开始](#4-快速开始)
5. [仅源码启动：引擎安装与模型准备](#5-仅源码启动引擎安装与模型准备)
6. [模型清单与放置位置](#6-模型清单与放置位置)
7. [画幅比例与视频分辨率](#7-画幅比例与视频分辨率)
8. [分镜、提示词与校验](#8-分镜提示词与校验)
9. [生成、归档、合成与字幕](#9-生成归档合成与字幕)
10. [目录结构与数据布局](#10-目录结构与数据布局)
11. [配置说明](#11-配置说明)
12. [HTTP API 一览](#12-http-api-一览)
13. [远程访问与安全](#13-远程访问与安全)
14. [开发指南](#14-开发指南)
15. [测试与质量门](#15-测试与质量门)
16. [常见问题 FAQ](#16-常见问题-faq)
17. [相关文档与上游](#17-相关文档与上游)

---

## 1. 功能一览

| 模块 | 能力 |
| --- | --- |
| 多项目管理 | 一个项目 = 一部片子；新建时选名称、主题、画面风格（33 张内置风格卡）、画幅比例；项目数据独立存盘、带 revision 冲突检测与每日快照 |
| 故事 / 剧本 | LLM 生成故事大纲、分场剧本、逐场改写；后端托管流式任务，实时显示思考过程与正文，刷新页面或短暂断网后自动重连恢复；任务状态在 Studio 进程内存中（重启后失效），完成结果已落盘 |
| 资产库 | 角色 / 道具 / 场景资产卡；每个资产有出图提示词、负面词、参考图绑定、主图锁定；支持一键生图、从图片库选图、大图预览 |
| 分镜 | LLM 按场生成结构化分镜（镜号 `SH01…`、时长帧数、参考槽、台词、分镜提示词）；以文字阅读 / 编辑为主，阅读态把 `0.5s / 1.0s…` 时间点逐行展示；支持自动拆镜、场次增删/移动后自动重排镜号并迁移绑定；校验问题面板；只负责生成分镜与提取资产，不再承担视频生成 |
| 出片 | 视频卡片优先：成片 / 实时进度 / 时长 / 参考就绪 / 沿用上一帧常显；支持单镜「生视频 / 重新生成」、按场或全部「一键生成视频」、成片候选切换与归档换片；分镜文字默认折叠只读，可展开查看并「复制 Prompt」或跳去分镜页编辑；卡片直接提供「去片场细调」 |
| 片场（生成） | 从资产或出片卡片一键预填（参考图、尾帧硬首帧、分辨率、提示词）；手动加自定义参考图 / 音频 / 视频参考；提交视频或图片任务，实时预览、进度、取消；草稿服务端持久化，刷新不丢 |
| 批量生成 | 服务端串行队列：资产一键生图、出片页分镜一键生视频（可按场），SSE 推送进度 |
| 成片归档 | 视频生成完成后自动归档、抽取封面与尾帧、按需柔化音轨、回填镜头成片；归档页统一查看与回绑，并跳回出片页 |
| 合成与字幕 | 按场或全片 ffmpeg 规范化拼接成片；本地 faster-whisper 对齐分镜台词生成 ASS/SRT 字幕；缺镜严格模式拦截 |
| 中文编辑 + 英文生成稿 | 项目里始终编辑中文分镜稿；发送给模型前由服务端翻译成英文六段式（视频）/ 自然英文（图片），保护标签、时间码与原始台词 |
| 硬首帧承接 | 上一镜有尾帧且本镜勾选 `prev_tail` 时，自动把上一镜尾帧作为本镜 `first_frame` 传给 Tela，保证跨镜人物一致与动作连续；同一场次内「承接上一镜」的镜头即使 LLM 漏写也会自动补 `prev_tail` |
| 引擎一键安装/升级 | 仅源码也能用：从 GitHub Release 下载 Windows 版 Tela 引擎包，校验、解压、备份、失败回滚、重启 serve |
| 模型检查与提示 | 启动 / 切换模型 / 安装引擎后自动检查 H3 视频栈与 Ideogram 图片栈，缺文件时返回明确清单与 Hugging Face 下载提示 |
| 运行时管理 | 停止 / 启动 / 重启 `tela serve`，视频模型 ↔ 图片模型切换（GPU 独占 + 忙检查），日志查看，GPU 状态 |
| 远程访问 | 可选 ZeroTier 额外监听 + LAN 令牌闸 + Host/Origin 校验，手机或别的电脑也能打开 |
| 任务中心 | 全局任务台（生图 / 视频 / 批量 / 合成），基于统一 SQLite 调度器 + SSE 事件流，刷新后可恢复；视频任务入口跳转「出片」页 |

---

## 2. 界面与创作流程

### 界面预览（示例项目《桃园结义》真实页面）

<table>
  <tr>
    <td width="50%" align="center"><a href="docs/screenshots/01-story.jpg"><img src="docs/screenshots/01-story.jpg" alt="故事页：分场大纲" width="100%"></a><br><sub><b>① 故事</b>：分场大纲、阅读 / 编辑与项目设置</sub></td>
    <td width="50%" align="center"><a href="docs/screenshots/02-script.jpg"><img src="docs/screenshots/02-script.jpg" alt="剧本页：逐场剧本" width="100%"></a><br><sub><b>② 剧本</b>：逐场生成剧本，阅读 / 编辑两种视图</sub></td>
  </tr>
  <tr>
    <td width="50%" align="center"><a href="docs/screenshots/03-shots.jpg"><img src="docs/screenshots/03-shots.jpg" alt="分镜页：文字阅读与时间点换行" width="100%"></a><br><sub><b>③ 分镜</b>：文字阅读 / 编辑，时间点自动换行与结构校验</sub></td>
    <td width="50%" align="center"><a href="docs/screenshots/04-assets.jpg"><img src="docs/screenshots/04-assets.jpg" alt="资产页：人物与道具资产卡" width="100%"></a><br><sub><b>④ 资产</b>：人物 / 道具 / 场景资产卡与主图绑定</sub></td>
  </tr>
  <tr>
    <td width="50%" align="center"><a href="docs/screenshots/05-produce.jpg"><img src="docs/screenshots/05-produce.jpg" alt="出片页：视频卡片与成片候选" width="100%"></a><br><sub><b>⑤ 出片</b>：视频卡片、成片候选、沿用上一帧与去片场细调</sub></td>
    <td width="50%" align="center"><a href="docs/screenshots/06-compose.jpg"><img src="docs/screenshots/06-compose.jpg" alt="合成页：成片预览与分镜胶条" width="100%"></a><br><sub><b>⑥ 合成</b>：按场 / 全片合成、成片预览与分镜胶条</sub></td>
  </tr>
</table>

前端路由与页面（`web/ui/src/router.ts`）：

| 页面 | 路径 | 作用 |
| --- | --- | --- |
| 项目 | `/projects` | 新建 / 打开 / 重命名 / 删除项目；选择画幅与风格 |
| 故事（第 1 步） | `/story` | 生成与编辑大纲；分场列表；项目设置（画风、画幅、标题、导出） |
| 剧本（第 2 步） | `/script` | 逐场生成 / 修改场次剧本 |
| 分镜（第 3 步） | `/shots` | 按场生成分镜、文字阅读 / 编辑、校验与提取资产；阅读态时间点自动换行；不再放置视频生成入口 |
| 资产（第 4 步） | `/assets` | 角色 / 道具 / 场景资产卡，生图、绑图、设主图；底部引导去出片页 |
| 出片（第 5 步） | `/produce` | 视频卡片为主：单镜 / 一键生视频、成片候选、沿用上一帧、折叠分镜文字与复制 Prompt、去片场细调 / 去分镜页编辑 |
| 合成（第 6 步） | `/compose` | 选场次、看胶条时间线、合成成片、下载 MP4 / SRT |
| 片场 | `/gen` | 工作台：图片 / 视频参数、参考槽、提示词、实时预览、任务台；由出片卡片「去片场细调」预填进入 |
| 归档成片 | `/gen/archive` | 历史归档成片列表、预览、回绑镜头（跳转出片页） |
| 归档图片 | `/gen/images` | 图片库归档列表与预览 |
| 设置 | `/settings` | LLM 接入、tela serve、视频模型、图片模型、生图引擎、路径与输出、Tela 升级 |

**推荐流程（左侧 6 步导航，另有归档辅助入口）：**

1. **新建项目**：填名称 / 主题，选画面风格与画幅（`9:16` / `16:9` / `3:4` / `4:3` / `1:1`）。
2. **故事**：LLM 生成大纲 → 拆成场次；生成过程实时显示思考与正文，刷新或断线可重连。
3. **剧本**：在「剧本」页逐场生成或手改剧本。
4. **分镜**：按场生成分镜（镜号连续自动对齐，自动提取人物 / 道具 / 场景资产）；在分镜页阅读或编辑文字——阅读态把 `0.5s / 1.0s…` 时间点逐行展示，编辑态可改标题、六段式提示词和台词；校验只报结构性问题。
5. **资产**：为角色 / 道具 / 场景维护资产卡；绑图或一键生图（生图后自动设为主图）。
6. **出片**：按分镜与资产主图生成视频——按场或全部「一键生成视频」、单镜「生视频 / 重新生成」，或点「去片场细调」预填参考图 / 尾帧 / 分辨率 / 提示词后单独生成；成片候选可切换 / 解绑或从归档换片；「沿用上一帧」按镜控制；缺资产图可直接「去补图」；展开文字可「复制 Prompt」或跳去分镜页编辑；完成后自动归档并回填成片。
7. **合成**：进入「合成」页选择场次或全片合成，带字幕导出 MP4 / SRT。
8. **归档（辅助）**：成片统一保存在归档目录，归档页可预览、下载、重新绑定到镜头。

---

## 3. 系统要求

| 项 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11 x86_64（一键安装/升级 Tela 引擎仅支持 Windows）。后端其余部分跨平台可跑 |
| Python | 3.10 及以上（`setup.cmd` 会建 `.venv`） |
| GPU | NVIDIA 显卡 + 已装驱动。实测 8GB 显存笔记本卡可跑 H3 视频 / Ideogram 图片（两类模型同一时间只能驻留一个） |
| FFmpeg | 合成、抽帧、归档需要 `ffmpeg` / `ffprobe`，留空自动发现（见 [FAQ](#16-常见问题-faq)） |
| Node.js | **仅改前端 / 重新构建 UI 时需要**（仓库自带 `web/app` 构建产物，日常运行不需要 Node） |
| 磁盘 | 模型权重体积较大（H3 栈约 18GB+，Ideogram 栈约 18GB），建议 SSD 并预留充足空间 |
| 网络 | 生成 LLM 内容需能访问所配 LLM 接口；安装/升级引擎需能访问 GitHub Release；缺模型时按提示去 Hugging Face 下载 |

---

## 4. 快速开始

### 4.1 一键脚本（Windows）

1. 安装 Python 3.10+（安装时勾选 **Add python.exe to PATH**）。
2. 双击项目根目录的 **`setup.cmd`**：自动创建 `.venv` 并安装 `requirements.txt` 依赖。
3. 双击 **`启动 XiaoGuang.cmd`**：等价于 `.venv\Scripts\python.exe -m studio`。
4. 浏览器自动打开 `http://127.0.0.1:8770/`。

首次启动会自动完成：

- 按相对项目根的路径创建 `workspace/`、`models/`、`runtime/`、`config/` 等全部目录；
- 初始化 SQLite 运行态库 `workspace/studio.db`；
- 注册并启动统一任务调度器 worker；
- 若未配置视频 checkpoint，会在 `models/diffusion_models/` 中自动挑选优先的 H3 权重；
- 自动拉起 `tela serve`（默认 `127.0.0.1:8765`），后台启动归档监听与更新检查。

### 4.2 手动启动与命令行参数

```powershell
# 在项目根目录
.venv\Scripts\python.exe -m studio

# 常用参数
.venv\Scripts\python.exe -m studio --no-open          # 不自动打开浏览器
.venv\Scripts\python.exe -m studio --no-autostart     # 只起 Studio，不拉起 tela serve
.venv\Scripts\python.exe -m studio --port 8770 --host 127.0.0.1
.venv\Scripts\python.exe -m studio --tela http://127.0.0.1:8765
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--host` | `127.0.0.1` | 监听地址；非回环地址或配置了 `extra_listen` 时启用 LAN 令牌闸 |
| `--port` | `8770` | 监听端口；被占用时自动向后尝试最多 20 个端口（8770–8789） |
| `--tela` | 取配置 `listen` | 覆盖上游 Tela serve 地址 |
| `--no-autostart` | 关 | 不自动拉起 `tela serve`（复用已有服务） |
| `--no-open` | 关 | 不自动打开浏览器 |

- **单实例**：已有同端口 Studio 在跑时，只打开浏览器后退出，不会重复启动。
- 退出 Studio（Ctrl+C）不会杀掉已经拉起的 `tela serve`；可在页面「设置 → tela serve」里停止或重启。
- macOS / Linux：`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m studio`（Tela 引擎需手动准备，见下节）。

---

## 5. 仅源码启动：引擎安装与模型准备

Git 仓库只包含 **源码 + 前端构建产物**。`runtime/`（Tela 引擎）、`models/`（模型权重）、`workspace/`（项目数据）、`config/` 都被 `.gitignore` 排除，所以拿到源码只有代码，没有 Tela 和模型。

### 5.1 没有 Tela 引擎能启动服务吗？

**能。** Studio 后端本身只依赖 Python 包（FastAPI / Uvicorn / Pydantic / faster-whisper）与 `web/app` 静态前端：

- 页面、项目数据、大纲 / 剧本 / 分镜的 LLM 文本链路都正常；
- 只是视频 / 图片生成依赖的 `tela serve` 不会就绪，运行时状态显示为未启动 / 失败并带原因。

**一键安装 Tela 引擎：**

1. 进入「设置 → Tela 升级」，点「检查更新」；没有检测到引擎时返回 `needs_install=true`，按钮变为「安装 Tela 引擎 vX」。
2. 点击确认后，后端会（`studio/services/update.py`）：
   - 从 `sfumato-ai/tela` 的 GitHub Release 获取最新版；
   - 按 `nvidia-smi` 驱动支持的 CUDA 版本自动选择 Windows 安装包（`tela-windows-x86_64-cu134.zip` 或 `cu128.zip`，也可在配置里用 `cuda_variant` 指定）；
   - 下载到 `runtime/downloads/`，校验 sha256sums；
   - 旧版本同盘改名备份 → 把 zip 中的 `bin / lib / assets / presets / include` 等允许条目直接解压进引擎目录（默认 `runtime/tela/`）；
   - 失败自动回滚旧版本；
   - 安装完成后检查视频模型是否齐全：缺模型时提示「Tela 引擎已安装；缺少视频模型，服务尚未启动」并给出缺失清单，**不会** 自动启动一个必然失败的 serve。
3. 也可以手动下载 Tela Release 包解压到 `runtime/tela/`（保证 `runtime/tela/bin/tela.exe` 存在）。

相关接口：`GET /api/v1/runtime/update`（状态 / 是否需要安装 / 最新版本）、`POST /api/v1/runtime/update`（开始安装或升级）。升级期间有任务在跑会被忙检查拒绝；升级会停止并重启 `tela serve`。

> 说明：一键安装/升级只写 Tela 运行时文件，**不会动 Studio 的项目、成片、草稿、备份**，也**不会自动下载模型权重**。

### 5.2 缺少模型会报错吗？会提示下载吗？

**会，且是结构化错误 + 明确清单**，不会静默失败：

| 触发时机 | 行为 |
| --- | --- |
| 启动 / 重启 `tela serve`（`POST /api/v1/runtime/start`、`restart`） | 先检查模型栈；不齐时不拉起进程，接口返回 409（`tela_start_failed`），错误信息包含「缺少…需要放到模型目录：…（模型目录：…）请到设置里查看下载提示」，`details.code = "missing_model"` 并附缺失清单对象 |
| 切换模型（`POST /api/v1/runtime/switch-model`） | 返回 HTTP **409**，`error.code = "model_missing"`，`details.need_download = true`，并附完整 `stack / missing` 清单（每项含角色、子目录、文件名、大小、目标路径、Hugging Face 链接） |
| 页面「设置 → 视频模型 / 图片模型」 | 展示各组件状态（已找到 / 缺失）、缺失文件名、目标路径、HF 仓库链接；图片栈还会给出可直接复制的 `huggingface-cli download … --local-dir` 命令 |
| 引擎安装完成 | 若视频模型缺失，安装任务 `phase=done` 但带 `warning`：「缺少视频模型…」，服务未启动 |

**检查规则：**

- **视频模型**：先检查当前配置的 checkpoint 是否存在（`models/diffusion_models/<checkpoint>`）；当 checkpoint 名称包含 `h3` / `minimax` 时，额外检查 H3 三件套（文本编码器、视频 VAE、音频 VAE）。其它视频模型只检查 checkpoint 本身。
- **图片模型（Ideogram 4.6）**：检查 DiT 主模型 + 文本编码器 + VAE 三件（见下表）。
- 模型根目录按顺序查找：`paths.models`（默认 `<ROOT>/models`）→ 环境变量 `TELA_MODELS` / `COMFYUI_MODELS` → `~/.tela/models` → `~/ComfyUI/models`。如果已有模型目录，可以直接用目录联接挂到 `models/` 下，或设置 `TELA_MODELS`。

---

## 6. 模型清单与放置位置

模型统一放在 `models/` 下（支持用 `TELA_MODELS` 指向已有模型根）：

```
models/
├─ diffusion_models/   # 视频 / 图片 DiT 主模型（checkpoint）
├─ text_encoders/      # 文本编码器
├─ vae/                # 视频 VAE / 音频 VAE / 图片 VAE
├─ loras/              # LoRA（可选，启动参数里用 --lora 文件名:权重:fold 引用）
└─ checkpoints/        # 预留
```

### 6.1 视频模型：MiniMax-H3（默认）

| 组件 | 可用文件名（任一命中即可） | 建议位置 | 参考大小 | 来源（Hugging Face） |
| --- | --- | --- | --- | --- |
| DiT 主模型 | `minimax-h3-ref2va-int4.safetensors`（多图参考，优先）、`minimax-h3-fl2va-int4.safetensors`、`minimax_h3_ref2va_pruned_int8_convrot.safetensors`、`minimax_h3_fl2va_pruned_int8_convrot.safetensors` | `models/diffusion_models/` | 以仓库标注为准 | `sfumato-ai/MiniMax-H3-INT4`（仓库内 `dit/…`）或 `Comfy-Org/MiniMax-H3`（仓库内 `diffusion_models/…`） |
| 文本编码器 Qwen3-VL-32B | `qwen3vl_32b_minimax_h3_int4.safetensors`（14.7 GB）、`qwen3vl_32b_minimax_h3_int8_convrot.safetensors`、`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`、`qwen3vl_32b_minimax_h3-Q2_K_M.gguf` | `models/text_encoders/` | 14.7 GB（INT4） | `sfumato-ai/MiniMax-H3-INT4`、`Comfy-Org/MiniMax-H3` |
| 视频 VAE | `minimax_h3_video_vae_int8_convrot.safetensors`（2.6 GB）、`minimax_h3_video_vae_fp16.safetensors` | `models/vae/` | 2.6 GB | `Comfy-Org/MiniMax-H3` |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` | `models/vae/` | 560 MB | `Comfy-Org/MiniMax-H3` |

> 仓库内的子目录（`dit/`）与本地目标目录（`models/diffusion_models/`）不同，下载时注意目标路径。页面缺失清单里会给出每一项的 HF 链接和本地目标路径。

### 6.2 图片模型：Ideogram 4.6（Tela 本地通道）

| 组件 | 期望文件名（备选名也识别） | 位置 | 参考大小 | 来源 |
| --- | --- | --- | --- | --- |
| DiT 主模型 | `ideogram_4.6_int8_convrot.safetensors`（备选 `ideogram_4.6_bf16.safetensors`） | `models/diffusion_models/` | 9.0 GB | `ideogram-ai/Ideogram-4.6-dev-Comfy` |
| 文本编码器 Qwen3-VL-8B | `qwen3vl_8b_int8_convrot.safetensors`（备选 `qwen3vl_8b_bf16.safetensors`） | `models/text_encoders/` | 8.8 GB | `ideogram-ai/Ideogram-4.6-dev-Comfy` |
| VAE Flux.2 | `flux2-vae.safetensors`（备选 `flux2_vae.safetensors`） | `models/vae/` | 321 MB | `ideogram-ai/Ideogram-4.6-dev-Comfy` |

设置页的「图片模型」会给出类似命令（缺哪些列哪些）：

```powershell
huggingface-cli download ideogram-ai/Ideogram-4.6-dev-Comfy `
  diffusion_models/ideogram_4.6_int8_convrot.safetensors `
  text_encoders/qwen3vl_8b_int8_convrot.safetensors `
  vae/flux2-vae.safetensors --local-dir models
```

### 6.3 生图引擎：ComfyUI 或 Tela（Ideogram）

「设置 → 生图引擎」选择（配置项 `image_provider`）：

| 通道 | 说明 |
| --- | --- |
| `comfyui`（默认） | 直连本机 ComfyUI（默认 `http://127.0.0.1:8001`，模型 `z_image_turbo_int8_convrot.safetensors` + `qwen_3_4b_fp8_mixed.safetensors` + `ae.safetensors`）。**纯文生图**，不支持参考图；速度快，显存占用约 5.9GB |
| `tela` | 走 Tela 本机 Ideogram 4.6 通道；支持最多 4 张参考图和「拿主图再生成」；需要 `tela serve` 加载图片模型（`设置 → 图片模型`） |

视频模型（H3）与图片模型不能同时驻留（尤其 8GB 显卡）；在片场切换「视频 / 图片」模式或设置里切换模型时，会先确认、停止旧 serve 再加载新模型，有任务占用 GPU 时返回 409。

### 6.4 LLM 接入

「设置 → LLM 接入」（或 `POST /api/v1/llm`）：

| 预设 | 说明 |
| --- | --- |
| `sensenova` | 商汤 SenseNova，默认 `https://token.sensenova.cn/v1`，模型 `sensenova-6.9-flash` |
| `custom` | 任意 OpenAI 兼容接口（填 `base_url` / `model` / `api_key`） |
| `mock` | Mock 测试，不出网（自动化测试用） |

可选 `temperature`、`reasoning_effort`（`none` / `low` / `high` / `max`）。大纲、分场剧本、场次分镜、提示词中译英都使用这套 LLM；分镜生成未显式配置或值无效时回落到 `low`（不会强制 `high`），生成过程的思考增量与正文增量都会流式展示。API Key 只在配置与请求进程内使用，不写入任务表与事件流。

---

## 7. 画幅比例与视频分辨率

新建项目时选择画幅比例；画幅决定 **分镜构图说明、场景空镜出图尺寸、视频默认输出尺寸**。故事页改画幅后立即对后续分镜 / 生图 / 预填生效。

### 7.1 五种画幅 × 高 / 中 / 低三档

中档 = **H3 原生 768p**（短边 768 px、宽高均为 32 的倍数），也是默认档；所有尺寸都是 32 的倍数：

| 画幅 | 低（快速试镜） | **中（H3 原生 · 默认）** | 高（精细） | 场景空镜出图尺寸 |
| --- | --- | --- | --- | --- |
| **16:9 横屏** | `1024×576` | **`1344×768`** | `1536×864` | `1344×768` |
| **9:16 竖屏** | `576×1024` | **`768×1344`** | `864×1536` | `768×1344` |
| **3:4 竖屏** | `576×768` | **`768×1024`** | `864×1152` | `768×1024` |
| **4:3 横屏** | `768×576` | **`1024×768`** | `1152×864` | `1024×768` |
| **1:1 方形** | `576×576` | **`768×768`** | `960×960` | `1024×1024` |

### 7.2 默认档与选择规则

- **新建项目 / 切换项目**：片场默认分辨率自动落到该项目画幅的 **中档**。例：新建 16:9 项目 → 默认 `1344×768`；3:4 项目 → 默认 `768×1024`；9:16 → `768×1344`；4:3 → `1024×768`；1:1 → `768×768`。
- **故事页修改画幅**：片场默认同步切换到新画幅的中档。
- **手动选择**：在下拉里选高档 / 低档 / 自定义分辨率（或 `自适应 0.92mp`）后，刷新页面会保留手动选择；但新建 / 切换项目时会重新从新项目画幅的中档开始。
- **后端默认**：预填接口（`GET /projects/{pid}/shots/{sid}/prefill`）与批量生成视频（`POST /projects/{pid}/batches`）都取 `project_video_size(proj)`，即项目画幅的中档；代码里也可传 `tier="high" | "medium" | "low"` 取指定档位。
- **引擎自适应**：下拉顶部保留 Tela 自带的 `0.92mp`（由引擎按参考自适应）。
- **自定义分辨率**：宽高 64–4096 且均为 32 的倍数，可保存为常用；删除当前自定义尺寸时回退到当前项目画幅中档。
- **帧数网格**：24 fps，帧数遵循 `17k + 5` 网格（如 3 秒 → 73 帧、8 秒 → 192 帧），界面按秒选，自动换算到合法帧数。

---

## 8. 分镜、提示词与校验

### 8.1 结构化生成

- 分镜按「场」生成，产出 JSON：场次信息、镜头数组、新增资产等；解析带 JSON 容错抽取（`studio/domain/text/json_salvage.py`）。
- 大纲 / 剧本 / 分镜均由**后端托管 LLM 任务**执行：前端先 `:start` 创建任务，再通过 `/llm-tasks/{tid}/stream` 订阅；思考内容与正文均实时流式输出，刷新页面或断网后会自动查询进行中任务并先恢复 snapshot 再续传增量。任务只保存在 Studio 进程内存中，服务重启后旧任务失效（完成结果已落盘）；旧的直连 `:stream` 接口保留兼容。
- 每场镜号全局连续：`SH01…SHN`。场次下移 / 删除 / 重生成后，服务端与前端都会重排镜号，并同步迁移 `shot.scene`、`shot_media`（成片绑定）、`prev_tail`（首帧承接）、`issues`，避免串号。
- 重生成中间场次时，重排使用独立映射，不会与其它场次已有绑定冲突。
- 分镜页默认阅读态：一镜一段展示标题、参考资产、摘要、台词、详细描述、声音与完整提示词折叠；阅读态会把 `detailed_description` 中每个 `0.5s / 1.0s / 1.5s…` 时间点自动另起一行（仅展示换行，不修改原始 prompt）。编辑态按镜头块编辑标题、完整提示词和台词行。

### 8.2 中文编辑稿 → 英文发送稿

- 项目里保存与编辑的始终是**中文源稿**（可读、可改）；真正发给视频 / 图片模型前由服务端翻译层（`studio/services/translation.py`）生成英文发送稿。
- **视频（MiniMax-H3 / Ref2VA）**：严格六段结构；代码保护结构头、`<Subject N>`、`<Picture K>`、`(S#)`、`[Shot N]`、时间码、保留动词、`<d>[Chinese]…</d>` 原始台词，仅翻译自然语言部分。
  - 硬首帧（`first_frame`）不占 `<Picture K>` 槽位；发送稿会移除未在参考列表里的 `<Picture N>` / `<Subject N>` 引用。
- **图片**：翻译为自然英文句子，不加六段结构与 `<Picture K>`，画幅由 `--size` 决定。
- **缓存**：按块 / 行 / 段落缓存在 `workspace/state/translation_cache.json`，未改动块直接复用。
- **失败保护**：翻译失败不缓存；翻译后做结构 / 标签 / 中文残留检查，不通过会阻止发送并报错（不会静默把中文发给模型）。
- 可在界面打开英文发送稿预览，或调用 `POST /api/v1/translate/preview`。

### 8.3 资产与角色一致性

- 角色 / 道具 / 场景的外观统一来自**资产库**（资产卡提示词 / 锁定信息）。分镜提示词只决定「这一镜有哪些人物 / 道具 / 场景出场」以及站位、动作、镜头，不让 LLM 重复输出外观描述。
- 发送视频前由系统按资产库拼装 `subject_definitions` 等定义段。
- 33 张内置画面风格卡（真人实拍、三维 CG、国风 / 水墨、插画 / 漫画、二维动画、定格动画等）给出一致的风格锚句与负向词；新建项目选风格后，资产与分镜共用同一套画风。

### 8.4 分镜结构校验（只做结构层）

校验只检查 JSON / 结构 / 模型硬约束，不增加内容规则校验：

- 字段类型与必填（`shots`、`refs`、`dialogue`、`frames` 等）；
- 镜号连续与场景归属；
- `frames` 在合法帧数网格内；
- 参考槽 `refs` 规则：第 1 槽必须是场景资产（`SC`）；总参考数 ≤ 9；自定义参考槽（`type: "custom"` 或无 `asset` 但有 `iid`）不能放第 1 槽、`iid` 格式合法且同镜不重复；上一镜尾帧槽 `prev_tail` 规则；
- 引用的资产编号必须存在于资产库；同一份分镜内的说话人 / 音色绑定等。

### 8.5 长台词自动拆镜与自然断句

分镜系统提示词里内置了「长台词自动拆镜与自然断句」硬规则（`studio/domain/storyboard/templates.py`）：

- 台词超过单镜约 8 秒能从容念完的量（按约 4 字 / 秒并预留换气与动作余量估算）时，自动拆成连续多镜承接，不删字、不抢念；
- 优先在句号 / 叹号 / 问号等句末标点处断开；单句仍超长时只断在语义完整的分句边界（优先逗号、分号处），并将断点处上一镜句尾逗号收为句号，**除断点标点外不改原台词**；
- 禁止把动宾 / 主谓 / 偏正词组拦腰拆开，禁止以顿号或半截连词收尾，禁止下一镜以依赖上半句的谓语 / 补语残段开场；
- 拆出的相邻镜时长与各自字数匹配，保持站位、景别与机位逻辑连续。

### 8.6 硬首帧承接（prev_tail）

- 某镜引用了上一镜尾帧（`prev_tail`）时，预填接口会在上一镜已有成片尾帧的情况下返回 `first_frame_mode: true` 与 `first_frame_iid`，并在发送视频任务时作为 `first_frame`（data URI）传给 Tela——Tela 会把它追加为最后一个 `<Picture N>`。
- 预填同时会对提示词做硬首帧适配：去掉开头状态里重复的静态朝向 / 姿态（以首帧为准）、精简首帧约束、修正旧稿里「尾帧仅作参考」的表述。
- 生成分镜后，同一场次内 `start_state` 以「承接上一镜 / 上镜 / 上一镜头」开头、且不是换景 / 时间跳跃 / 反打的镜头，即使 LLM 漏写也会由 `ensure_scene_prev_tails` 自动补上 `prev_tail` 槽位；出片页每个镜头可单独查看 / 切换「沿用上一帧」。
- 上一镜还没有成片尾帧时会明确提示缺少哪一镜尾帧。

### 8.7 敏感资产提示词

对尸体 / 无头 / 血迹 / 伤口等敏感资产，模板引导 LLM 使用合规的视觉替代（如白布覆盖身形、封闭漆木长匣），不写血腥写实细节，资产编号与名称不变。

---

## 9. 生成、归档、合成与字幕

### 9.1 片场生成

- **预填**：从资产卡或出片页卡片「去片场细调」进入片场时，自动带出提示词、参考图（场景 / 角色 / 道具 / 自定义参考 / 上一镜尾帧）、帧数、分辨率（项目画幅中档）；预填后的修改可写回资产 / 分镜。
- **草稿持久化**：提示词、参考图文件、首帧选择等草稿保存在服务端 `workspace/drafts/`，刷新或重开页面不丢；同时按项目 / 任务上下文恢复绑定。
- **任务**：视频与图片任务都走统一任务调度器（SQLite `jobs` 表），支持排队、取消、进度、阶段、SSE 推送；视频支持实时低清预览接口（`/api/v1/video-jobs/{jid}/preview`）与流式状态。
- **批量**：`POST /api/v1/projects/{pid}/batches`，`kind = asset_image`（资产一键生图）或 `shot_video`（分镜一键生视频，可传 `scene` 只跑某场）；服务端串行执行，通过 SSE `batch.updated` 推送进度，可取消。
- **自动回填**：视频任务完成后自动归档并绑定到对应镜头（`shot_media.picked`）；图片任务完成后自动绑定到资产。

### 9.2 出片（视频生成）

- **卡片布局**：视频优先，卡片顶部显示成片封面 / 生成中进度 / 未出片占位；标题行右侧固定露出「去片场细调」与「生成 / 重新生成 / 生视频」两个按钮（手机端按钮放到下一行等宽并排）；下方常显时长、耗时、参考就绪度与「沿用上一帧」开关。
- **选片**：已有成片时在「成片候选」行切换候选、解绑或「从归档换片」；未出片卡片在视频区提供「从归档选片」。
- **批量 / 单镜**：顶部「一键生成视频」按当前筛选场次或全部场次串行排队（只跑还没有成片的分镜）；单卡按钮直接提交单镜视频任务，刷新页面不中断，完成后自动归档并设为成片。
- **文字与复制**：分镜文字默认折叠为只读；展开可看台词、开场 / 收尾、参考明细和完整提示词，六段式 Prompt 上方提供「复制 Prompt」，展开区顶部可「去分镜页编辑」。
- **缺图处理**：参考资产未绑主图时显示「去补图」，点击跳到资产页并打开对应资产；缺上一镜成片时给出明确提示。

### 9.3 归档

- 归档目录默认 `workspace/media/videos`（可在配置 `archive_dir` 指定）；每个成片有元数据 JSON、封面、尾帧图。
- `audio_soft`（默认开启）对 H3 生成音频做柔化：`highpass=f=60,lowpass=f=8000`，压掉高频嘶声床。
- 归档页（`/gen/archive`）可统一浏览历史归档成片、预览、下载，并重新回绑到镜头；卡片跳转回出片页定位对应镜头。

### 9.4 合成与字幕

- **合成**：按场次或全片，把已选成片按分镜顺序规范化（同分辨率 / 帧率 / 音频编码）后用 ffmpeg `concat` 输出 `final.mp4`（存放在项目目录 `workspace/projects/<pid>/compose/`）。严格模式缺镜会拦截并返回 400；也支持 `allow_partial` 部分合成（只拼已有成片）。
- **字幕**：`studio/services/subtitles.py` 用本地 `faster-whisper`（small / int8 / CPU）逐镜识别找语音起止时间，再与分镜 `dialogue` 原文做序列匹配对齐；字幕正文永远取分镜台词原文。
  - 识别质量差或匹配不上时，回退到提示词 `<d>` 前的名义时间码 + 语速估算；
  - 对齐结果按「视频 vid + 台词文本 + 名义时间」缓存到项目 `compose/` 目录；
  - 可导出 `ASS` / `SRT`；
  - 首次使用会下载 faster-whisper small 模型到 `workspace/state/subtitle_models/`。
- 合成接口：`GET/POST/DELETE /api/v1/projects/{pid}/compose`，下载 `…/compose/video`、`…/compose/srt`、`…/compose/poster`。

### 9.5 FFmpeg 查找顺序

`studio/services/archive.py` 的 `find_ffmpeg` 依次查找：配置 `paths.ffmpeg` → `runtime/ffmpeg/ffmpeg.exe`（或 `ffmpeg`）→ 环境变量 `TELA_FFMPEG` → Tela 可执行文件同目录 → `PATH` 中的 `ffmpeg` → 常见安装位置。找不到时合成 / 归档 / 抽帧相关操作会报错。

---

## 10. 目录结构与数据布局

### 10.1 代码结构

```
Tela/
├─ studio/                       # Python 后端（FastAPI）
│  ├─ __main__.py                # 入口：python -m studio
│  ├─ main.py                    # 启动流程：配置/目录/SQLite → 调度器 → FastAPI → tela serve
│  ├─ api/                       # FastAPI 应用工厂、LAN 令牌鉴权、Tela 同源代理、统一错误包络
│  │  └─ routers/                # system.py / projects.py / jobs.py / media.py / translate.py / llm_tasks.py
│  ├─ core/                      # 配置（studio.json）、相对路径布局、SQLite、全局运行态 RT、常量与模型清单
│  ├─ domain/                    # 纯函数领域层（无 IO）
│  │  ├─ media.py                # 画幅、分辨率三档、帧数网格
│  │  ├─ style_cards.py          # 风格卡与风格锚句
│  │  ├─ project_validate.py     # 项目结构校验
│  │  ├─ compose_plan.py         # 合成顺序与 ffmpeg 拼接计划
│  │  ├─ storyboard/             # templates（提示词模板）/ normalize（清洗合并）/ validate / render
│  │  ├─ assets/                 # 资产提示词归一化、敏感词替代
│  │  └─ text/                   # JSON 容错抽取
│  ├─ runtime/                   # 统一任务调度器（SQLite + 车道配额）、GPU 仲裁、SSE 事件总线、worker 注册
│  ├─ services/                  # 业务服务
│  │  ├─ story.py / generation.py / llm_tasks.py # 项目存储、LLM 大纲/剧本/分镜生成、后端托管任务与 SSE 订阅
│  │  ├─ style.py / image_store.py / image_gen.py   # 风格、图片库、生图（ComfyUI / Tela Ideogram）
│  │  ├─ video_gen.py / video_jobs.py / prefill.py  # 视频提交、任务跟踪、预填
│  │  ├─ batch.py                # 一键批量（资产生图 / 分镜生视频）
│  │  ├─ archive.py              # 成片归档、抽帧、音轨柔化、回填
│  │  ├─ compose.py / subtitles.py                  # 合成与字幕
│  │  ├─ translation.py / llm.py # 英文发送稿翻译与校验、LLM 接入
│  │  ├─ tela_process.py / models.py / update.py    # tela serve 进程管理、模型检查、引擎安装升级
│  │  └─ draft.py / jobs_store.py                   # 片场草稿、持久化辅助
│  ├─ adapters/repos/            # 数据读写：project_repo / media_repo / job_repo / state_repo
│  └─ tools/                     # export_openapi / migrate_legacy_data / scrub_job_secrets
├─ web/
│  ├─ app/                       # 前端构建产物（Vite 输出，已提交；由后端以 /app 托管）
│  └─ ui/                        # 前端源码（Vue 3 + Pinia + TypeScript + Vite）
│     └─ src/
│        ├─ api/                 # 统一 fetch 封装、类型化 API、schema.d.ts（由 OpenAPI 生成）
│        ├─ stores/              # app / story / workbench 等 Pinia store
│        ├─ features/            # 按页面拆分：projects / story / shots / assets / produce / compose / gen / settings
│        ├─ components/          # 顶栏、导航、任务台、弹窗等通用组件
│        ├─ styles/              # 全局样式
│        └─ router.ts            # 页面路由
├─ tests/                        # pytest：api / data / domain / runtime
├─ qa/                           # gate.py（单一质量门）、smoke.py（隔离冒烟）
├─ docs/                         # 架构设计方案、OpenAPI 契约（openapi.json）、示例提示词文档、README 页面截图（screenshots/）
├─ setup.cmd / 启动 XiaoGuang.cmd
├─ requirements.txt / requirements-dev.txt
└─ pytest.ini
```

### 10.2 运行期数据（不在 Git 仓库中，启动时自动创建）

| 路径 | 内容 |
| --- | --- |
| `config/studio.json` | 主配置（路径、Tela、模型、生图引擎、LLM、远程监听等） |
| `config/ui-state.json` | 界面状态（侧栏、上次页签等） |
| `workspace/studio.db` | SQLite：统一任务表 `jobs`、事件表 `events`、媒体索引、kv 状态等 |
| `workspace/projects/<project_id>/project.json` | 项目全量数据：名称、主题、风格、画幅、大纲、场次、剧本、说话人、资产、分镜 `shots`、绑定 `shot_media`、revision 等 |
| `workspace/projects/<project_id>/compose/` | 该项目的合成成片、字幕与对齐缓存 |
| `workspace/projects/active.json` | 当前激活项目 |
| `workspace/media/images/` | 图片库（资产图、片场生成图、导入图） |
| `workspace/media/videos/` | 归档成片默认目录（`archive_dir` 留空时） |
| `workspace/media/audio/` | 音频素材 |
| `workspace/drafts/` | 片场草稿：`draft.json` + `files/` 参考文件 + `prompt_guard.json` |
| `workspace/import/` | 导入收件箱（外部素材） |
| `workspace/backups/` | 项目快照（保存时按日留快照） |
| `workspace/logs/serve.log` | 运行日志 |
| `workspace/state/` | `serve_state.json`（tela serve 状态）、`translation_cache.json`（翻译缓存）、`subtitle_models/`（whisper 模型缓存） |
| `models/` | 模型权重根目录（见第 6 节） |
| `runtime/tela/` | 上游 Tela 引擎（`bin/tela.exe`、`lib/`、`assets/`、`presets/`、`include/`） |
| `runtime/downloads/` | 引擎升级包缓存、旧版本备份、临时文件 |

### 10.3 路径可移植性

- 项目根 `ROOT` 由代码位置推导（`<ROOT>/studio/core/paths.py`），与当前工作目录、用户 home、盘符无关；可用环境变量 **`STUDIO_ROOT`** 覆盖（测试与多实例用，`qa/smoke.py` 即如此隔离）。
- `config/studio.json` 的 `paths` 全部默认写相对 `ROOT` 的 POSIX 路径；只有用户显式填了绝对路径才按绝对路径处理。
- 因此**整个目录可以整体拷贝 / 改名 / 换盘**；把 `runtime/`、`models/`、`workspace/`、`config/` 一起带走就是完整迁移。

---

## 11. 配置说明

配置在 `config/studio.json`（也可在「设置」页修改，自动保存）。主要字段：

```jsonc
{
  "schema_version": 1,
  "paths": {
    "workspace": "workspace",
    "import_dir": "workspace/import",
    "drafts": "workspace/drafts",
    "backups": "workspace/backups",
    "logs": "workspace/logs",
    "models": "models",
    "engine": "runtime/tela",
    "downloads": "runtime/downloads",
    "ffmpeg": ""                    // 留空 = 自动发现
  },
  "listen": "127.0.0.1:8765",       // tela serve 监听地址
  "archive_dir": "",                // 留空 = workspace/media/videos
  "output_dir": "",
  "api_key": "",                    // 可选：传给 tela serve 的 API Key
  "active_mode": "video",           // 当前 tela serve 加载的是 video 还是 image
  "models": {
    "video": { "checkpoint": "", "extra_args": "" },
    "image": { "checkpoint": "ideogram_4.6_int8_convrot.safetensors",
               "extra_args": "--steps 12 --sampler euler --quant dit=int8 --quant text=int8 --vram-budget 7gb" }
  },
  "image_provider": "comfyui",      // comfyui | tela
  "comfyui": {                      // ComfyUI 通道默认值
    "base_url": "http://127.0.0.1:8001",
    "model": "z_image_turbo_int8_convrot.safetensors",
    "text_encoder": "qwen_3_4b_fp8_mixed.safetensors",
    "vae": "ae.safetensors",
    "steps": 8, "cfg": 1.0, "sampler": "res_multistep", "scheduler": "simple",
    "shift": 3.0, "timeout": 300
  },
  "llm": {                          // LLM 接入（见 6.4）
    "provider": "sensenova",
    "base_url": "https://token.sensenova.cn/v1",
    "model": "sensenova-6.9-flash",
    "api_key": "",
    "temperature": 0.8,
    "reasoning_effort": "low"
  },
  "audio_soft": true,               // 归档时柔化 H3 高频嘶声
  "extra_listen": "",               // 可选：额外监听地址（逗号/分号分隔，ZeroTier 远程访问）
  "lan_token": "",                  // 非回环监听时的 LAN 令牌（首次自动生成）
  "cuda_variant": ""                // 可选：cu134 | cu128，留空按驱动自动探测
}
```

常用环境变量：

| 变量 | 作用 |
| --- | --- |
| `STUDIO_ROOT` | 覆盖项目根（数据目录整体隔离，测试 / 多实例用） |
| `TELA_MODELS` / `COMFYUI_MODELS` | 追加模型根目录（与 `models/` 一起扫描，`off` 可禁用） |
| `TELA_FFMPEG` | 指定 ffmpeg 可执行文件 |
| `TELA_STUDIO_REPO` / `TELA_UPDATE_API_BASE` | 覆盖 Tela 引擎一键安装的 GitHub 仓库 / API 地址 |

> 说明：`config/studio.json` 里的 `tela_exe` 是派生字段（由 `paths.engine` 推导），不落盘；`api_key` / `lan_token` / `llm` 不会进入任务表与事件流。

---

## 12. HTTP API 一览

- 基础路径：`http://127.0.0.1:8770/api/v1`
- 交互式文档：`/api/v1/docs`；机器可读契约：`docs/openapi.json`（由代码导出，门禁检查漂移）
- 错误统一包络：`{"error": {"code": "…", "message": "…", "details": …}}` + 对应 HTTP 状态码
- SSE 事件形状：`{"id": int, "at": float, "type": str, "data": dict}`；`GET /api/v1/events` 为全局事件流，支持 `Last-Event-ID` 回放
- 上游 Tela 原生接口（`/v1/*`、`/health`、`/metrics` 等）由 Studio 同源反向代理到 `tela serve`

### 项目与故事

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / POST | `/projects` | 项目列表 / 新建项目（name、theme、style、aspect） |
| GET / PATCH / DELETE | `/projects/{pid}` | 项目摘要 / 重命名 / 删除 |
| POST | `/projects/{pid}/activate` | 切换当前项目 |
| GET / PUT / PATCH | `/projects/{pid}/story` | 读取 / 保存项目全量（含 revision 冲突检测） |
| GET | `/projects/{pid}/story/export` | 导出项目 Markdown |
| GET | `/projects/{pid}/validate` | 项目结构校验（含场次 `validation` / `issues`） |
| POST | `/projects/{pid}/outline:start` | 启动后端托管大纲任务 |
| POST | `/projects/{pid}/scenes/{sid}/script:start` | 启动后端托管场次剧本任务 |
| POST | `/projects/{pid}/scenes/{sid}/storyboard:start` | 启动后端托管场次分镜任务 |
| POST | `/projects/{pid}/outline:stream`、`…/script:stream`、`…/storyboard:stream` | 旧版直连 SSE 接口（兼容保留） |

### LLM 托管任务（大纲 / 剧本 / 分镜）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/projects/{pid}/llm-tasks` | 项目 LLM 任务列表（`active=1` 仅进行中） |
| GET | `/llm-tasks/{tid}` | 任务快照（状态、已累积思考 / 正文、结果或错误） |
| GET | `/llm-tasks/{tid}/stream?after=0` | SSE 订阅：先发 snapshot，再续传思考 / 正文增量，直到 done / error / cancelled；断线重连可带 `after` |
| POST | `/llm-tasks/{tid}/cancel` | 取消 LLM 任务 |

### 资产、镜头与预填

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/projects/{pid}/assets/{code}/prefill` | 资产生图预填 |
| POST | `/projects/{pid}/assets/{code}/generate` | 提交资产出图任务 |
| POST | `/projects/{pid}/assets/{code}/bind` | 绑定资产图 / 设主图 |
| GET | `/projects/{pid}/shots/{sid}/prefill` | 镜头生视频预填（参考图、尾帧硬首帧、帧数、项目画幅中档分辨率、提示词） |
| POST | `/projects/{pid}/shots/{sid}/bind` | 绑定镜头成片 |
| GET / POST / DELETE | `/images`、`/images/{iid}`、`/images/{iid}/file` | 图片库列表 / 导入图（片场自定义参考图登记） / 删除 / 取文件 |
| GET | `/styles`、`/models`、`/loras`、`/checkpoints` | 风格卡、模型与组件状态、LoRA、视频 checkpoint 列表 |
| POST | `/comfy/status` | ComfyUI 连通性与状态 |

### 任务、批量与生成

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST / GET | `/video-jobs`、`/video-jobs/{jid}/preview`、`/video-jobs/{jid}/stream` | 提交视频任务 / 实时预览 / 进度流 |
| POST / GET | `/image-jobs`、`/image-jobs/{jid}/cancel` | 提交生图任务 / 列表 / 取消 |
| GET | `/jobs`、`/jobs/{jid}`，POST `/jobs/{jid}/cancel` | 统一任务列表 / 详情 / 取消 |
| POST | `/projects/{pid}/batches` | 启动一键批量（`asset_image` / `shot_video`） |
| GET | `/batches`，POST `/batches/cancel`、`/batches/{bid}/cancel` | 批量状态与取消 |

### 归档、合成与字幕

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/archive` | 归档成片列表 |
| POST / DELETE | `/archive/{aid}` | 归档 / 删除 |
| GET | `/archive/{aid}/meta`、`/poster`、`/video` | 归档元数据 / 封面 / 视频 |
| GET / DELETE / POST | `/projects/{pid}/compose` | 合成状态 / 清除 / 提交合成（可按场或全片、严格模式或 `allow_partial`） |
| GET | `/projects/{pid}/compose/video`、`/srt`、`/poster` | 下载合成成片 / 字幕 / 封面 |
| GET | `/media`、`/media/{mid}`、`/media/{mid}/file`、`/media/{mid}/poster` | 媒体库 |

### 草稿、翻译与系统

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET / PUT / PATCH | `/draft`，`/draft/files/{fid}` | 片场草稿读写与参考文件存取 |
| POST | `/translate/preview` | 生成英文发送稿预览 |
| GET | `/health` | 健康检查（含 `app: "xiaoguang"`） |
| GET | `/runtime`，POST `/runtime/start`、`/stop`、`/restart`、`/switch-model` | 运行时状态 / 启动 / 停止 / 重启 / 切换视频·图片模型 |
| GET / POST | `/runtime/update` | 检查 Tela 引擎安装 / 升级状态 / 开始安装升级 |
| GET | `/runtime/logs`、`/runtime/open-dir` | 运行日志 / 打开归档目录 |
| GET / POST / PATCH | `/settings` | 读取 / 保存设置 |
| GET / POST / PATCH | `/llm`，POST `/llm/chat` | LLM 配置与对话 |
| GET / PUT / PATCH | `/ui-state` | 界面状态持久化 |
| GET | `/events` | 全局 SSE 事件流 |

> 完整请求 / 响应结构以 `docs/openapi.json` 与 `/api/v1/docs` 为准。

---

## 13. 远程访问与安全

- 默认只监听 `127.0.0.1`（本机回环请求免令牌）。
- 需要从别的设备访问（如 ZeroTier 组网的手机 / 电脑）：在 `config/studio.json` 设置 `extra_listen`（逗号 / 分号分隔的 IP），或用 `--host` 监听非回环地址。此时首次启动会自动生成 `lan_token` 并启用令牌闸：
  - 请求需带 `Authorization: Bearer <token>`、`X-API-Key: <token>`、Cookie `studio_token`，或首次访问 `http://<ip>:8770/?token=<token>` 换取 HttpOnly Cookie；
  - Host 头必须在允许列表内；带 Origin 的跨站请求会被拒绝（防 DNS rebinding / CSRF）。
- API Key、LLM 密钥、LAN 令牌只在配置与请求进程内使用，不写任务表、不进 SSE 事件流（`studio/tools/scrub_job_secrets.py` 用于清理历史任务里的敏感字段）。

---

## 14. 开发指南

### 14.1 后端分层

| 层 | 目录 | 约定 |
| --- | --- | --- |
| API 层 | `studio/api/` | FastAPI 路由、请求校验、统一错误包络、SSE 包装、Tela 代理 |
| 服务层 | `studio/services/` | 业务流程编排（生成流、预填、批量、生图、视频、归档、合成、字幕、翻译、引擎进程、升级、模型检查） |
| 领域层 | `studio/domain/` | **纯函数、无 IO**（模板、清洗合并、校验、画幅分辨率、帧数网格、风格卡、合成计划、JSON 容错）；由 `tests/domain/test_domain_purity.py` 守卫 |
| 运行时层 | `studio/runtime/` | 统一任务调度器（SQLite `jobs`、车道配额 gpu=1 / ffmpeg=1 / llm=2 / cpu=4、单飞去重、取消、重启恢复）、GPU 仲裁、SSE EventHub、worker 注册 |
| 适配层 | `studio/adapters/repos/` | 项目、媒体、任务、状态的数据读写与 revision 冲突检测 |
| 核心层 | `studio/core/` | 配置、相对路径解析、SQLite、全局运行态、常量与模型清单 |

分层依赖由 `tests/runtime/test_layering.py` 守卫。新增能力建议：领域纯函数 → 服务 → 路由 → 测试。

### 14.2 前端开发

```powershell
cd web\ui
npm install          # 首次
npm run dev          # 开发服务 http://localhost:5173（/api、/v1 代理到 127.0.0.1:8770）
npm run typecheck    # vue-tsc --noEmit
npm run build        # 构建到 ..\app（即 web/app/，已提交到仓库）
npm run typegen      # 按 docs/openapi.json 生成 src/api/schema.d.ts
```

- 修改前端后需要 `npm run build` 重新生成 `web/app/`（后端从 `web/app` 静态托管，`/` 返回 `web/app/index.html`）。
- 前端不引入额外的 UI 组件库：Vue 3 `<script setup>` + Pinia + 原生 CSS。

### 14.3 修改 API 契约

只要改了路由 / 请求响应模型，按顺序执行：

```powershell
# 1. 重新导出 OpenAPI 契约
.venv\Scripts\python.exe -m studio.tools.export_openapi --out docs\openapi.json
# 2. 更新前端 TS 类型
cd web\ui; npm run typegen
# 3. 跑全量门禁（会检查两份契约是否与代码一致）
cd ..\..; .venv\Scripts\python.exe qa\gate.py
```

### 14.4 其它工具

- `python -m studio.tools.export_openapi --out docs/openapi.json`：导出 OpenAPI。
- `python -m studio.tools.migrate_legacy_data`：旧版数据迁移工具（历史遗留，一般不需要）。
- `python -m studio.tools.scrub_job_secrets`：清理任务 / 事件记录中的敏感字段。
- 修改分镜提示词只需改 `studio/domain/storyboard/templates.py`，不要在前端或校验里重复加内容规则。

---

## 15. 测试与质量门

### 15.1 一键质量门（推荐）

```powershell
# 全量：Python 编译检查 → 前端 vue-tsc → vite build → OpenAPI 漂移 → TS 类型漂移 → pytest fast + integration
.venv\Scripts\python.exe qa\gate.py

.venv\Scripts\python.exe qa\gate.py --fast-only      # 只跑编译 + pytest fast（<10s）
.venv\Scripts\python.exe qa\gate.py --skip-frontend  # 跳过 npm 检查与构建（仍做契约漂移）
```

门禁需要 Node.js（`npm` 在 PATH 中）。当前全量基线：**142 项测试通过**（`fast` 63 + `integration` 79），前后端类型检查、构建、OpenAPI / TS 契约漂移检查全部通过。

### 15.2 pytest 分层

`pytest.ini` 定义了四个 marker：

| marker | 范围 | 说明 |
| --- | --- | --- |
| `fast` | 纯函数 / 结构守卫 | 预算 <10s |
| `integration` | 数据层 / 运行时 / API 集成 | 预算 <2min |
| `e2e` | 端到端 | 真实服务或独立进程 |
| `smoke` | 人工 / 真实服务冒烟 | 默认质量门不跑 |

```powershell
.venv\Scripts\python.exe -m pytest -m fast -q
.venv\Scripts\python.exe -m pytest -m integration -q
```

测试目录：

- `tests/domain/`：画幅与分辨率（`test_media.py`）、分镜清洗校验（`test_storyboard_normalize_validate.py`）、`prev_tail` 自动回填（`test_prev_tail_autofill.py`）、项目校验、合成计划与字幕、翻译保护、风格与资产、领域纯度守卫等；
- `tests/data/`：项目 / 媒体 / 任务数据层、任务敏感字段清理；
- `tests/runtime/`：调度器与运行时、分层依赖守卫；
- `tests/api/`：FastAPI 集成（P4/P5、流式、后端托管 LLM 任务 `test_llm_tasks.py`、翻译流程、视频任务生命周期、自定义参考槽、全流程回归 `test_flow_regressions.py`）。

### 15.3 隔离冒烟

```powershell
.venv\Scripts\python.exe qa\smoke.py
```

用临时 `STUDIO_ROOT` 真起一个服务进程，验证：启动、静态页、健康检查、Mock LLM 大纲 → 剧本 → 分镜主链路、各类接口错误包络，不连接真实模型（把 Tela / ComfyUI 指向关闭端口），不会污染真实项目数据。

---

## 16. 常见问题 FAQ

**Q：启动后页面能开，但视频 / 图片生成报 `tela` 未就绪？**
A：多半是缺 Tela 引擎或缺模型。先看「设置 → Tela 升级」是否能一键安装引擎；装完再看「设置 → 视频模型 / 图片模型」的组件状态，按缺失清单去 Hugging Face 下载放到 `models/` 对应子目录，然后重启 `tela serve`。

**Q：提示 `model_missing`（HTTP 409）怎么办？**
A：这是模型不齐的结构化错误，`details` 里带 `stack` / `missing` 与 HF 链接；按缺失项下载到 `models/diffusion_models`、`models/text_encoders`、`models/vae` 后重启服务即可。视频模型文件很大（14.7GB 级），下载要留够磁盘。

**Q：已有 ComfyUI / Tela 的模型目录，不想重复下怎么办？**
A：两种方式：设置 `TELA_MODELS`（或 `COMFYUI_MODELS`）环境变量指向已有模型根；或者在 `models/` 下用 Windows 目录联接（`mklink /J`）把子目录挂过来。程序会按 `paths.models → TELA_MODELS → ~/.tela/models → ~/ComfyUI/models` 去重扫描。

**Q：为什么视频模型和图片模型不能一起加载？**
A：显存有限（8GB 笔记本卡实测）。切换模型会重启 `tela serve` 并占用 GPU 独占租约，有任务在跑时会拒绝切换并返回 409；等任务结束再切。

**Q：端口被占用了？**
A：Studio 会自动向后尝试最多 20 个端口（8770–8789）；如果已有同端口 Studio 在跑，只会打开浏览器。`tela serve` 默认 8765，可在「设置 → tela serve」修改 `listen`。

**Q：`ffmpeg` 找不到？**
A：把 `ffmpeg.exe` / `ffprobe.exe` 放到 `runtime/ffmpeg/`，或设置环境变量 `TELA_FFMPEG`，或在 `config/studio.json` 的 `paths.ffmpeg` 填路径；也可直接放进系统 PATH。

**Q：字幕识别首次很慢 / 需要联网？**
A：字幕用 `faster-whisper small`（CPU int8），首次会下载模型缓存到 `workspace/state/subtitle_models/`；之后离线可用。识别不上时会自动回退到时间码 + 语速估算，不影响出字幕。

**Q：数据怎么备份 / 迁移到另一台机器？**
A：整个项目目录（或至少 `workspace/`、`config/`、`models/`、`runtime/`）一起拷贝即可；全部是相对路径，不依赖盘符或用户目录。`workspace/backups/` 里还有项目快照。

**Q：怎么删掉某个测试项目？**
A：在「项目」页点删除（不可恢复，但已生成的图片 / 归档视频文件本身不会被删）。开发环境可随意重建测试项目。

**Q：改画面风格 / 画幅后，之前的分镜会变吗？**
A：不会自动重写已有分镜与资产（新设置对之后重新生成的分镜、空镜生图、预填与视频输出尺寸生效）；需要旧场次按新画幅重新生成一次分镜即可。

**Q：浏览器本地存储了旧的表单默认值（如旧分辨率）？**
A：前端已做自动校正：若本地没有手动选择过分辨率（或旧值不属于当前项目画幅的合法档位），片场会自动回落到当前项目画幅的中档。也可以手动在下拉里重选一次。

---

## 17. 相关文档与上游

- [`docs/架构设计方案_V1.md`](docs/架构设计方案_V1.md)：分层架构、统一任务调度、GPU 仲裁、数据与存储、API 契约、路径可移植性、ADR 与演进记录。
- [`docs/openapi.json`](docs/openapi.json)：由代码导出的完整 OpenAPI 契约（`web/ui/src/api/schema.d.ts` 由它生成）。
- `docs/赵云单骑救主_*.md`：项目早期沉淀的分镜 / 资产 / 结构化提示词范例文档，可作为写提示词与资产卡的参考。
- 上游引擎：[sfumato-ai/tela](https://github.com/sfumato-ai/tela)；模型仓库：`sfumato-ai/MiniMax-H3-INT4`、`Comfy-Org/MiniMax-H3`、`ideogram-ai/Ideogram-4.6-dev-Comfy`。
- 模型权重的授权与使用条款以各自仓库 / 发布方的许可为准；本仓库不包含任何模型权重与引擎二进制。

---

## 18. License

本项目自有源码（`studio/`、`web/`、`tests/`、`docs/` 等，不含第三方依赖）采用 [MIT License](LICENSE) 开源。

你可以自由使用、复制、修改、合并、发布、分发、再许可和/或销售本软件，只需在所有副本或重要部分中保留版权声明与许可声明（即署名）。

以下内容不适用 MIT 许可，也不随本仓库分发：

- 上游引擎 [sfumato-ai/tela](https://github.com/sfumato-ai/tela) 及其二进制（由 `runtime/tela/` 在运行时下载），遵循上游项目许可；
- 模型权重及生成的图片 / 视频 / 音频等素材，遵循各自模型仓库与发布方的使用条款；
- 第三方 npm / Python 依赖，保持各自的开源许可证。