# -*- coding: utf-8 -*-
"""跨层共享的静态常量（模型清单、ComfyUI 默认参数、Tela 升级源等）。

从 legacy.py 抽出，本身不读写任何运行期状态；目录相关的值不在这里（见 core.paths / runtime.RT）。
"""
from __future__ import annotations

import os

APP_ID = "tela-studio"

# Tela 一键升级：仅在用户确认后才会下载/替换；下载/备份放 paths.downloads，zip 直接解压进 paths.engine
TELA_REPO = (os.environ.get("TELA_STUDIO_REPO") or "sfumato-ai/tela").strip()
TELA_UPDATE_API_BASE = (os.environ.get("TELA_UPDATE_API_BASE") or "https://api.github.com").rstrip("/")
TELA_UPDATE_ALLOWED_ENTRIES = {
    "bin", "lib", "assets", "presets", "include",
    "LICENSE", "LICENSE.LGPL-2.1", "THIRD_PARTY_NOTICES.txt",
}

DEFAULT_STYLE_ID = "real"

# 音轨柔化：衰减 H3 音频生成的高频嘶声床（60Hz 高通 + 8kHz 低通）
AUDIO_SOFT_FILTER = "highpass=f=60,lowpass=f=8000"

# 生图适配器默认配置：默认走 ComfyUI 的 z-image（快）；image_provider="tela" 时走原 Ideogram 4.6（保留不删）
COMFY_DEFAULTS = {
    "base_url": "http://127.0.0.1:8001",
    "model": "z_image_turbo_int8_convrot.safetensors",
    "text_encoder": "qwen_3_4b_fp8_mixed.safetensors",
    "vae": "ae.safetensors",
    "steps": 8,
    "cfg": 1.0,
    "sampler": "res_multistep",
    "scheduler": "simple",
    "shift": 3.0,
    "timeout": 300,
}

# Ideogram 4.6（图片模型）官方权重清单：TELA_MODELS 下按 ComfyUI 目录布局放置
IMAGE_MODEL_FILE = "ideogram_4.6_int8_convrot.safetensors"
IMAGE_MODEL_ARGS_DEFAULT = "--steps 12 --sampler euler --quant dit=int8 --quant text=int8 --vram-budget 7gb"
IMAGE_HF_REPO = "ideogram-ai/Ideogram-4.6-dev-Comfy"
IMAGE_STACK = [
    {"key": "dit", "role": "DiT 主模型", "subdir": "diffusion_models",
     "names": ["ideogram_4.6_int8_convrot.safetensors", "ideogram_4.6_bf16.safetensors"],
     "want": "ideogram_4.6_int8_convrot.safetensors", "size": "9.0 GB"},
    {"key": "text", "role": "文本编码器 Qwen3-VL-8B", "subdir": "text_encoders",
     "names": ["qwen3vl_8b_int8_convrot.safetensors", "qwen3vl_8b_bf16.safetensors"],
     "want": "qwen3vl_8b_int8_convrot.safetensors", "size": "8.8 GB"},
    {"key": "vae", "role": "VAE Flux.2", "subdir": "vae",
     "names": ["flux2-vae.safetensors", "flux2_vae.safetensors"],
     "want": "flux2-vae.safetensors", "size": "321 MB"},
]

# MiniMax H3 视频模型运行所需权重（仅检查 Minimax/H3 权重；其他视频模型只检查 checkpoint 本身）
VIDEO_H3_STACK = [
    {"key": "text", "role": "文本编码器 Qwen3-VL-32B", "subdir": "text_encoders",
     "names": ["qwen3vl_32b_minimax_h3_int4.safetensors",
               "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
               "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
               "qwen3vl_32b_minimax_h3-Q2_K_M.gguf"],
     "want": "qwen3vl_32b_minimax_h3_int4.safetensors", "size": "14.7 GB"},
    {"key": "video_vae", "role": "视频 VAE", "subdir": "vae",
     "names": ["minimax_h3_video_vae_int8_convrot.safetensors",
               "minimax_h3_video_vae_fp16.safetensors"],
     "want": "minimax_h3_video_vae_int8_convrot.safetensors", "size": "2.6 GB"},
    {"key": "audio_vae", "role": "音频 VAE", "subdir": "vae",
     "names": ["minimax_h3_audio_vae_fp32.safetensors"],
     "want": "minimax_h3_audio_vae_fp32.safetensors", "size": "560 MB"},
]

# 文件 → (Hugging Face 仓库, 仓库内路径)，仅用于缺失模型时的下载提示
MODEL_HF_FILES = {
    "minimax-h3-ref2va-int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "dit/minimax-h3-ref2va-int4.safetensors"),
    "minimax-h3-fl2va-int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "dit/minimax-h3-fl2va-int4.safetensors"),
    "minimax_h3_ref2va_pruned_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"),
    "minimax_h3_fl2va_pruned_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors"),
    "qwen3vl_32b_minimax_h3_int4.safetensors": ("sfumato-ai/MiniMax-H3-INT4", "text_encoders/qwen3vl_32b_minimax_h3_int4.safetensors"),
    "qwen3vl_32b_minimax_h3_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors"),
    "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors": ("Comfy-Org/MiniMax-H3", "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"),
    "minimax_h3_video_vae_int8_convrot.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_int8_convrot.safetensors"),
    "minimax_h3_video_vae_fp16.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_video_vae_fp16.safetensors"),
    "minimax_h3_audio_vae_fp32.safetensors": ("Comfy-Org/MiniMax-H3", "vae/minimax_h3_audio_vae_fp32.safetensors"),
}