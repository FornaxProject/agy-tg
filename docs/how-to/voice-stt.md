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

| Model | RAM while loaded | Latency (10s voice on 4 vCPU AVX2) | Quality |
| --- | --- | --- | --- |
| `base` | ~150 MB | ~0.8–1.5 s | Good for clean English |
| `small` *(default)* | ~450 MB | ~1.5–2.5 s | Strong multilingual (EN + RU + technical terms) |
| `medium` | ~1.1 GB | ~4–6 s | Highest CPU accuracy |

The model loads lazily on the first voice message, executes off the asyncio event loop via `asyncio.to_thread()`, and unloads automatically back to `0 MB` after `AGY_TG_VOICE_IDLE_UNLOAD_SEC`.
