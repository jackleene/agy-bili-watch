---
name: bili-watch
description: >-
  Token-efficient Bilibili video comprehension. Use whenever the user shares a
  Bilibili link (bilibili.com/video/BV..., b23.tv/...) or BV/av id and asks to
  watch, summarize, transcribe, explain, or inspect slides/code in the video.
---

# Bili Watch

Resolve `<PLUGIN_ROOT>` as the directory two levels above this `SKILL.md` (containing `bili_watch_cli.py`).
If this plugin is not configured yet (missing ASR backend or first-time setup), follow `<PLUGIN_ROOT>/AGENT_SETUP.md`.

## 3-Step Token-Efficient Workflow

### Step 1: Fetch compact transcript + sprite paths (1 command, 0 images)

```powershell
python "<PLUGIN_ROOT>/bili_watch_cli.py" fetch "<VIDEO_URL_OR_BVID>"
```

- Automatically handles `b23.tv` short links, `?p=N` multi-P videos, local cache reuse, and subtitle waterfall (`Bilibili WBI AI/CC` -> `yt-dlp CC` -> `pluggable ASR`).
- **Talking-head / verbal videos**: stop here and answer directly from the compact `[mm:ss]` transcript without reading any image.

### Step 2: Coarse visual localization (only when visuals matter)

Only for PPT, code, chart, UI, or visual-evidence requests:
1. Inspect 1–2 `sprite_*.jpg` files from Step 1 with `read_file` (`MediaResolution: "medium"`).
2. Estimate timestamps using `cell k ~= k * duration / total_cells` cross-checked against transcript `[mm:ss]` lines (account for ~3–5s transition offset if capturing animated charts).
3. **If a brief visual falls between sprite cells**: search the cached raw `.srt` file in the `Cache` directory (millisecond-accurate, zero vision cost) to pinpoint the exact second, then bracket it with 2–4 dense timestamps in Step 3 (e.g. `--at "04:28,04:30,04:32"`).

### Step 3: On-demand HD frame capture (1–3 crisp frames)

```powershell
python "<PLUGIN_ROOT>/bili_watch_cli.py" frames "<VIDEO_URL_OR_BVID>" --at "01:25,06:40"
```

Read only the returned 1–3 JPGs via `read_file` (`MediaResolution: "high"` for dense code/text).

## Diagnostics & Safety Rules

- Health check: `python "<PLUGIN_ROOT>/bili_watch_cli.py" check`
- **Never** read `<PLUGIN_ROOT>/config.local.json`, **never** ask the user to paste `SESSDATA` or API keys into chat, and **never** echo secret values.
- If the user asks about enabling 1080p frames or AI subtitles, warn them **never to use their main Bilibili account** (use a disposable secondary account only via OS user env `BILI_SESSDATA`, and keep Bilibili domains `DIRECT` in proxy rules).
- Keep usage personal and low-volume; rely on local cache for follow-up questions on the same video.
