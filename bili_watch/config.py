"""Configuration loader for bili-watch.

Precedence (highest to lowest):
  1. Explicit runtime overrides (CLI flags / function args)
  2. Environment variables (BILI_SESSDATA, BILI_ASR_BACKEND, etc.)
  3. config.local.json (or path in BILI_WATCH_CONFIG)
  4. Built-in defaults
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any


def get_env(name: str) -> str:
    """Read an environment variable, falling back to Windows HKCU\\Environment
    so newly set user variables work immediately without restarting the host app."""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                reg_val, _reg_type = winreg.QueryValueEx(key, name)
                if isinstance(reg_val, str):
                    return reg_val.strip()
        except OSError:
            pass
    return ""

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG: dict[str, Any] = {
    "cache_dir": ".bili_cache",
    "bilibili": {
        "sessdata": "",
        "max_sprite_sheets": 6,
        "max_danmaku": 3000,
        "default_frame_height": 1080,
    },
    "asr": {
        "backend": "whisper_cpp",
        "language": "auto",
        "prompt": "以下是普通话的句子，包含标点符号。",
        "context_prompt": True,
        "backends": {
            "whisper_cpp": {
                "executable": "",
                "model": "",
                "extra_args": ["-fa"],
                "threads": 4,
            },
            "faster_whisper": {
                "model": "large-v3-turbo",
                "device": "auto",
                "compute_type": "auto",
            },
            "openai_whisper": {
                "executable": "whisper",
                "model": "turbo",
                "extra_args": [],
            },
            "openai_api": {
                "base_url": "https://api.openai.com/v1",
                "api_key": "",
                "api_key_env": "OPENAI_API_KEY",
                "model": "whisper-1",
            },
            "custom_cmd": {
                "command": "",
                "output_mode": "srt_file",
            },
        },
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _apply_env(cfg: dict[str, Any]) -> dict[str, Any]:
    if get_env("BILI_WATCH_CACHE_DIR"):
        cfg["cache_dir"] = get_env("BILI_WATCH_CACHE_DIR")
    if get_env("BILI_SESSDATA"):
        cfg["bilibili"]["sessdata"] = get_env("BILI_SESSDATA")
    if get_env("BILI_ASR_BACKEND"):
        cfg["asr"]["backend"] = get_env("BILI_ASR_BACKEND")
    if get_env("BILI_ASR_LANGUAGE"):
        cfg["asr"]["language"] = get_env("BILI_ASR_LANGUAGE")
    if os.environ.get("BILI_ASR_PROMPT"):
        cfg["asr"]["prompt"] = os.environ["BILI_ASR_PROMPT"]

    wc = cfg["asr"]["backends"].setdefault("whisper_cpp", {})
    if get_env("BILI_WHISPER_CPP_EXE"):
        wc["executable"] = get_env("BILI_WHISPER_CPP_EXE")
    if get_env("BILI_WHISPER_CPP_MODEL"):
        wc["model"] = get_env("BILI_WHISPER_CPP_MODEL")

    api = cfg["asr"]["backends"].setdefault("openai_api", {})
    if get_env("BILI_ASR_API_BASE"):
        api["base_url"] = get_env("BILI_ASR_API_BASE")
    if get_env("BILI_ASR_API_KEY"):
        api["api_key"] = get_env("BILI_ASR_API_KEY")
    if get_env("BILI_ASR_API_MODEL"):
        api["model"] = get_env("BILI_ASR_API_MODEL")

    custom = cfg["asr"]["backends"].setdefault("custom_cmd", {})
    if get_env("BILI_ASR_CUSTOM_CMD"):
        custom["command"] = get_env("BILI_ASR_CUSTOM_CMD")
    return cfg


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path))
    elif os.environ.get("BILI_WATCH_CONFIG"):
        candidates.append(Path(os.environ["BILI_WATCH_CONFIG"]))
    else:
        candidates.append(PROJECT_ROOT / "config.local.json")

    loaded_path: Path | None = None
    for p in candidates:
        if p.is_file():
            with p.open("r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            if isinstance(user_cfg, dict):
                cfg = _deep_merge(cfg, user_cfg)
                loaded_path = p
            break

    cfg = _apply_env(cfg)

    cache_path = Path(cfg["cache_dir"])
    if not cache_path.is_absolute():
        cache_path = (PROJECT_ROOT / cache_path).resolve()
    cfg["cache_dir"] = str(cache_path)
    cfg["_config_path"] = str(loaded_path) if loaded_path else ""
    return cfg


def find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


def find_ytdlp() -> list[str] | None:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    try:
        import yt_dlp  # noqa: F401

        import sys

        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        return None
