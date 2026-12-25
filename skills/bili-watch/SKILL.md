---
name: bili-watch
description: Token-efficient Bilibili video comprehension. Use whenever the user shares a Bilibili link (bilibili.com/video/BV..., b23.tv/...) or BV/av id and asks to watch, summarize, transcribe, explain, or inspect slides, charts, or code in the video.
---

# Bili Watch

Resolve `<PLUGIN_ROOT>` as the directory two levels above this `SKILL.md` (containing `bili_watch_cli.py`).
If this plugin is not configured yet (missing ASR backend or first-time setup), follow `<PLUGIN_ROOT>/AGENT_SETUP.md`.

## 3-Step Token-Efficient Workflow

### Step 1: Fetch compact transcript + timestamped sprite paths (1 command, 0 images)

```powershell
python -B "<PLUGIN_ROOT>/bili_watch_cli.py" --cache-dir "./.bili_cache" fetch "<VIDEO_URL_OR_BVID>"
```

- Automatically handles `b23.tv` short links, `?p=N` multi-P videos, local cache reuse, and subtitle waterfall (`Bilibili WBI AI/CC` -> `yt-dlp CC` -> `pluggable ASR` with automatic title/desc context prompt).
- **Talking-head / verbal videos**: stop here and answer directly from the compact `[mm:ss]` transcript without reading any image — **except** when `subtitle_source` is local ASR (`asr:*`) and the video compares similar-sounding English/technical terms or numbers; always cross-check proper nouns against `Title`/`Desc` (and inspect key frames if charts/tables exist).

### Step 2: Coarse visual localization (only when visuals matter)

Only for PPT, code, chart, UI, or visual-evidence requests:
1. Inspect 1–2 `sprite_*.jpg` files from Step 1 with `read_file` (`MediaResolution: "medium"`). Each active cell already has its exact `mm:ss` timestamp burned into the top-left corner.
2. **NEVER slice or crop `sprite_*.jpg` into individual tiles** (do NOT run `ffmpeg`, `PIL`, or scripts to split sprite grids into dozens of images). If a brief visual falls between cells, search the cached raw `.srt` file in the `Cache` directory (millisecond-accurate, zero vision cost) to pinpoint the exact second, and account for +2–4s animation settle delay on slides/charts/lists.

### Step 3: On-demand frame capture, direct export & low-token verification

```powershell
python -B "<PLUGIN_ROOT>/bili_watch_cli.py" --cache-dir "./.bili_cache" frames "<VIDEO_URL_OR_BVID>" --at "01:25,06:40" --out "<TARGET_DIR>" --names "01_summary,02_chart"
```

- **Direct export**: when the user asks to save screenshots to a specific folder, pass `--out "<TARGET_DIR>"` (and optional `--names "01_summary,02_chart"`) so frames export directly without extra copy/rename turns.
- **Frame count & 1-image verification**: capture 1–3 frames for single-point checks, or 5–8 for multi-slide conclusion decks. When capturing 3+ frames, `frames` automatically generates a labeled `frames_preview.jpg` contact sheet — inspect that **1 preview image first** (`MediaResolution: "medium"`) to verify every slide is complete, then read individual frames at `MediaResolution: "high"` only when dense small text/code requires close inspection.
- **Verify animation completeness & numbers**: confirm trailing bullet points, chart bars, and summary boxes have finished animating in; if a frame is mid-animation, re-capture 2–4s later and delete the incomplete/duplicate frame. For 480p guest-mode tables/bars, cross-check arithmetic consistency (e.g. parts sum to total) against `Desc` / `metadata.json`.
- **Guest 480p archive hint**: if `auth_mode` is `guest` (480p cap) and the user needs HD archival screenshots or dense code/small-font tables, briefly mention that setting an optional disposable secondary account's `BILI_SESSDATA` unlocks 1080p + Bilibili AI subtitles.

## Report & Output Formatting (when saving files)

- **Embed screenshots inline** in Markdown reports using relative paths (`![caption](./01_filename.jpg)`) under their matching sections, and keep filenames concise.
- **Avoid bare ASCII `~` for numeric ranges** in Markdown prose/tables (use `–` or `～`, e.g. `5–15 秒`, `13%～25%`), because GFM parses two `~` in the same line as strikethrough.
- **Stay strictly inside scope**: always pass `--cache-dir "./.bili_cache"` (with `python -B`) so all cache writes and image/subtitle reads stay inside the current workspace with zero writes to `<PLUGIN_ROOT>`. Only read/write the user-specified output directory and `./.bili_cache`; in Git repositories, never commit `.bili_cache/` (add to `.gitignore` or remove when done), and do NOT recursively scan unrelated parent workspaces or leave temporary files behind.

## Diagnostics & Safety Rules

- Health check: `python -B "<PLUGIN_ROOT>/bili_watch_cli.py" check`
- Optional cache override: keep `--cache-dir "./.bili_cache"` by default; pass a different `--cache-dir "<DIR>"` before `fetch` / `frames` only when the user requests another cache location.
- **Never** read `<PLUGIN_ROOT>/config.local.json`, **never** ask the user to paste `SESSDATA` or API keys into chat, and **never** echo secret values.
- If the user asks about enabling 1080p frames or AI subtitles, warn them **never to use their main Bilibili account** (use a disposable secondary account only via OS user env `BILI_SESSDATA`, and keep Bilibili domains `DIRECT` in proxy rules).
- Keep usage personal and low-volume; rely on local cache for follow-up questions on the same video.
