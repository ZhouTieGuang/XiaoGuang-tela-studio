# Tela 自带图片模型生图规范

本项目默认使用 **Tela 自带图片模型 Ideogram 4.6** 生成资产图；不要把外部 `image_gen` / 第三方在线模型作为默认生图路径。

## 1. 模型与预设

- 模型文件：`ideogram_4.6_int8_convrot.safetensors`
  - 官方仓库：`ideogram-ai/Ideogram-4.6-dev-Comfy`
  - 同目录需有文本编码器 `qwen3vl_8b_int8_convrot.safetensors` 与 `flux2-vae.safetensors`（Tela Studio 设置页会检查组件状态）。
- 预设文件：`E:\AITools\Tela\presets\ideogram4.6.txt`
  - `--steps 12`
  - `--sampler euler`
  - `--width 1024`
  - `--height 1024`
  - `--quant dit=int8`
  - `--quant text=int8`
- Tela Studio 默认图片模型参数：`--steps 12 --sampler euler --quant dit=int8 --quant text=int8 --vram-budget 7gb`

## 2. 使用方式（优先 Tela Studio）

1. 启动 **Tela Studio**（`E:\AITools\Tela\web\启动 Tela Studio.cmd` 或 `tela-studio.py`）。
2. 在设置/顶部模式切换里切到 **「图片生成」**（`active_mode=image`），等待 `tela serve` 用 Ideogram 4.6 权重重启就绪。
3. 把资产库里的单条提示词粘进图片模式提示词框：
   - 人物 / 场景：9:16 竖版（如 `768x1360`）
   - 道具：3:4 竖版（如 `768x1024`）
   - 负面/风格前缀按资产库要求添加；提示词已包含 `无文字、无水印、无 logo` 时不要删。
4. 生成后在 Tela Studio 图片库中按资产编号命名归档，例如 `C03_糜夫人.png`、`SC03_乱军包围圈.png`、`P04_固定布带.png`。
5. 切回「视频生成」模式（`active_mode=video`）前，确认没有正在跑的图片任务；GPU 一次只跑一个任务。

## 3. 脚本调用本地 Tela API

Tela Studio / 本地 `tela serve` 的图片接口：

```
POST http://127.0.0.1:8765/v1/images/generations
Content-Type: application/json
```

请求体示例（Ideogram 4.6）：

```json
{
  "model": "ideogram_4.6_int8_convrot.safetensors",
  "prompt": "9:16竖屏……无文字，无水印",
  "size": "768x1360",
  "steps": 12,
  "sampler": "euler",
  "response_format": "url",
  "output_format": "png"
}
```

注意：

- Ideogram 4.6 为 CFG-free、只支持 `euler`；**不要发送** `prompt_neg` / `cfg>1` / `shift` / `refmod` / `dial` / `ref-tokens` 等参数。
- 参考图（如已有角色设定图做编辑/一致性参考）以 dataURL 字符串传入 `refs` 数组，不带 `:size` / `:w` 修饰符。
- 多图融合（≥2 张参考）时在 `options` 加 `"snapback=off"`；单张编辑保持默认 `on`。
- 返回的图片 URL 只短暂有效，应立即下载保存到项目资产目录，不要长期引用临时 URL。
- 服务未就绪 / 模型未加载时，先让用户在 Tela Studio 切到图片模式并等待加载；**不要静默改用外部生图模型**。

## 4. 与资产库的配合

- 资产库每条提示词只生成“一张独立资产图”；禁止把赵云与白马、场景与角色合在一张图里。
- 已有参考图（如 C01 赵云、C02 白马、C06 张飞）沿用现图，不自动重生成。
- 生成图片后按 `<项目名>_资产库` 中的资产编号归档；分镜里的 `<Picture N>` 只是每次生成的传图顺序，不是文件名。
- 生图完成后可把资产路径回填到资产库条目（可选），分镜文档只保留编号与名称，不嵌入图片链接。