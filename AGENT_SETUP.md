# Agent Setup Guide (`bili-watch`)

Concise, machine-friendly playbook for AI Agents installing and configuring `bili-watch` on a user's machine.

## 0. Hard Safety Rules

1. **NEVER** read `config.local.json` after the user has put secrets in it, **NEVER** ask the user to paste `SESSDATA` or API keys into chat, and **NEVER** print/echo secret values.
2. **ALWAYS** warn the user clearly before configuring Bilibili Cookie: **never use their primary Bilibili account** (risk of rate-limiting, forced logout, or account restriction); use a disposable secondary account only, and inject via OS user environment variable `BILI_SESSDATA` rather than workspace files.
3. Prefer **Route A (Skill / CLI plugin)** by default — it is end-to-end tested and adds zero persistent MCP tool schema overhead. Offer **Route B (MCP)** only if the host client lacks shell execution or the user explicitly requests MCP.

---

## 1. Preflight Check (Run First)

Check required runtime binaries in one step:

- `python` (>= 3.10)
- `yt-dlp`
- `ffmpeg`

If `yt-dlp` or `ffmpeg` is missing, install or ask the user to install them before proceeding (`pip install yt-dlp`, `winget install Gyan.FFmpeg` / `brew install ffmpeg`). No other Python packages are required for Route A (core uses Python stdlib only).

---

## 2. Install

### Route A: Skill / Antigravity Plugin (Recommended, End-to-End Tested)

1. Target directory:
   - Antigravity (Windows): `%USERPROFILE%\.gemini\config\plugins\bili-watch`
   - Antigravity (macOS/Linux): `~/.gemini/config/plugins/bili-watch`
   - Other Skill-compatible agents: clone into that agent's skills/plugins directory and point it at `skills/bili-watch/SKILL.md`.
2. Copy `config.example.json` to `config.local.json` (do NOT overwrite an existing `config.local.json`).
3. Verify base installation:
   ```bash
   python "<PLUGIN_ROOT>/bili_watch_cli.py" check
   ```

### Route B: Minimal 2-Tool MCP Server (Optional)

1. Ensure the repo is cloned and `config.local.json` exists.
2. Install optional SDK: `pip install mcp`.
3. Register stdio server (or copy `mcp_config.example.json` to `mcp_config.json` inside the Antigravity plugin dir and set `cwd` to `<PLUGIN_ROOT>`):
   ```json
   {
     "mcpServers": {
       "bili-watch": {
         "command": "python",
         "args": ["-m", "bili_watch.mcp_server"],
         "cwd": "<PLUGIN_ROOT>"
       }
     }
   }
   ```
   Exposed tools: `bili_fetch`, `bili_frames`.

---

## 3. Configure ASR Backend (For Subtitle-Free Videos)

Probe the user's machine for an existing ASR setup before asking them to download large models:

1. **Check for existing `whisper.cpp` (Tested & Recommended)**:
   - Check PATH for `whisper-cli` / `whisper-cpp`.
   - On Windows, check PotPlayer's bundled Whisper: `<PotPlayerDir>\Module\Whisper\CUDA\main.exe` (or `Vulkan`/`CPU`) and `<PotPlayerDir>\Model\ggml-*.bin` (prefer `ggml-large-v3-turbo.bin`).
   - If found, write the executable and model paths into `config.local.json` under `asr.backends.whisper_cpp` (`backend: "whisper_cpp"`, `extra_args: ["-fa"]` for CUDA).
   - If none exists, link the user to <https://github.com/ggml-org/whisper.cpp> or offer alternatives:
     - `faster_whisper` (`pip install faster-whisper`)
     - `openai_whisper` (`whisper` CLI)
     - `openai_api` (OpenAI / Groq / SiliconFlow / local `whisper-server` — use `api_key_env`, never hardcode keys)
     - `custom_cmd` (command template with `{audio}`, `{srt}`, `{language}`, `{prompt}` for FunASR / SenseVoice / etc.)

2. Re-run:
   ```bash
   python "<PLUGIN_ROOT>/bili_watch_cli.py" check
   ```
   Confirm the active ASR backend reports `OK`.

---

## 4. Optional: Secondary-Account Cookie Setup

Only suggest this if the user wants **Bilibili AI subtitles** or **1080p frame capture** (guest mode already supports 480p frames + local ASR).

Give the user these exact self-service steps (do NOT run with their secret):
1. Warn strongly: **use a free secondary account ONLY, never their main Bilibili account**, and route `*.bilibili.com` / `*.bilivideo.com` as `DIRECT` if using a proxy.
2. Instruct the user to set the OS user environment variable `BILI_SESSDATA` themselves:
   - Windows PowerShell (works immediately via `HKCU\Environment` fallback, no app restart needed):
     ```powershell
     [Environment]::SetEnvironmentVariable("BILI_SESSDATA", "<THEIR_ALT_SESSDATA>", "User")
     ```
   - macOS / Linux: `export BILI_SESSDATA="<THEIR_ALT_SESSDATA>"`
3. Verify without printing the value:
   ```bash
   python "<PLUGIN_ROOT>/bili_watch_cli.py" check
   ```
   Expect: `Bilibili Cookie (SESSDATA): configured (1080p + AI subs enabled)`.

---

## 5. Acceptance Verification

Run unit tests + health check:

```bash
python -m unittest discover -s "<PLUGIN_ROOT>/tests" -v
python "<PLUGIN_ROOT>/bili_watch_cli.py" check
```

Done when unit tests pass, `yt-dlp` and `ffmpeg` are found, and at least one ASR backend (or `SESSDATA`) is ready.
