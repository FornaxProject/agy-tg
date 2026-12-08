---
title: Local Voice STT (faster-whisper)
description: Enable offline CPU speech-to-text for Telegram voice and audio messages with automatic idle RAM unloading.
---

# Local Voice STT (`faster-whisper`)

`agy-tg` can transcribe incoming Telegram `voice` (Opus `.ogg`) and `audio` messages completely locally on CPU without external transcription APIs.

## Installation

Install the optional `voice` dependency group (includes `faster-whisper` and PyAV `< 19` for native `.ogg`/Opus decoding without requiring system `ffmpeg`):

```bash
uv sync --extra voice
```

## Configuration

```ini
AGY_TG_VOICE_ENABLED=true
AGY_TG_VOICE_MODEL=small          # tiny | base | small | medium
# AGY_TG_VOICE_LANGUAGE=en        # optional; auto-detect when omitted
AGY_TG_VOICE_IDLE_UNLOAD_SEC=600  # unload model from RAM after 10 min idle
AGY_TG_VOICE_MAX_BYTES=20971520   # 20 MB Telegram Bot API file limit
```

## Model Recommendations (CPU `int8`)

Measured on cold-start Debian 13 hosts (`5s` voice clip, `vad_filter=True` unless noted):

| Model | Peak RSS (x86_64 / ARM64) | 5s Audio Latency (2 vCPU x86_64 / Orange Pi Zero 3 ARM64) | Recommended Host & Quality |
| --- | --- | --- | --- |
| `base` | **~662 MB** / **~368 MB** | **1.3 s** / **8.5 s** | Recommended for **2 GB RAM VMs & ARM64 SBCs**; good accuracy |
| `small` *(default)* | **~754–1520 MB** | **~2 s** (4 vCPU AVX2) / **24.6 s** (ARM64) | Recommended for **≥ 4 GB RAM**; strong multilingual (EN + RU + technical terms) |
| `medium` | **~1.8+ GB** | **~4–6 s** (4 vCPU AVX2) | Highest CPU accuracy (≥ 8 GB RAM x86_64) |

> **Tip for 2 GB RAM VMs without swap:** set `AGY_TG_VOICE_MODEL=base` so transcription stays comfortably within RAM alongside active `agy` ACP workers.

The model loads lazily on the first voice message, executes off the asyncio event loop via `asyncio.to_thread()`, and unloads automatically back to `0 MB` after `AGY_TG_VOICE_IDLE_UNLOAD_SEC`.
