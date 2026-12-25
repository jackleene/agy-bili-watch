"""On-demand high-resolution frame capture at specific timestamps.

Instead of downloading the full video and dumping dozens of frames, this module:
  1. Resolves the direct video stream URL via `yt-dlp -g` (up to 1080p when
     SESSDATA is provided; falls back cleanly to guest quality without Cookie).
  2. Uses `ffmpeg -ss <sec>` HTTP range-seeking to grab 1 crisp JPG per timestamp.
  3. Falls back to `yt-dlp --download-sections` (3-second micro-clip) if direct
     remote seeking fails for a specific stream.
"""

from __future__ import annotations

import glob
import re
import subprocess
from pathlib import Path
from typing import Any

from .bilibili import (
    BiliClient,
    DEFAULT_UA,
    fetch_playurl_streams,
    fmt_ts,
    video_page_url,
)
from .config import find_ffmpeg, find_ytdlp


def parse_timestamp(value: str | int | float) -> float:
    """Parse '95', '01:35', '1:02:05', or '01:35.5' into seconds."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    s = str(value).strip()
    if not s:
        raise ValueError("Empty timestamp")
    if ":" not in s:
        return max(0.0, float(s))
    parts = s.split(":")
    if len(parts) == 2:
        m, sec = parts
        return max(0.0, int(m) * 60 + float(sec))
    if len(parts) == 3:
        h, m, sec = parts
        return max(0.0, int(h) * 3600 + int(m) * 60 + float(sec))
    raise ValueError(f"Invalid timestamp format: {value!r}")


def parse_timestamps(raw: str | list[str | int | float]) -> list[float]:
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,;\s]+", raw.strip()) if t.strip()]
    else:
        tokens = list(raw)
    return [parse_timestamp(t) for t in tokens]


def _resolve_stream_url(
    url: str, max_height: int, sessdata: str = ""
) -> tuple[str | None, str]:
    ytdlp = find_ytdlp()
    if not ytdlp:
        raise RuntimeError("yt-dlp is required for frame capture")

    fmt = (
        f"bestvideo[height<={max_height}][ext=mp4]/"
        f"bestvideo[height<={max_height}]/"
        f"best[height<={max_height}]/best"
    )
    attempts = [(sessdata, "cookie")] if sessdata else []
    attempts.append(("", "guest"))

    for ck, mode in attempts:
        cmd = list(ytdlp) + [
            "-g",
            "--no-playlist",
            "--no-warnings",
            "--socket-timeout",
            "30",
            "-f",
            fmt,
        ]
        if ck:
            cmd += ["--add-headers", f"Cookie: SESSDATA={ck}"]
        cmd.append(url)

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc.returncode == 0:
            lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            if lines:
                return lines[0], mode
    return None, "failed"


def _grab_frame_from_stream(
    ff: str, stream_url: str, sec: float, dst: Path
) -> bool:
    headers = (
        f"Referer: https://www.bilibili.com/\r\n"
        f"User-Agent: {DEFAULT_UA}\r\n"
    )
    cmd = [
        ff,
        "-y",
        "-v",
        "error",
        "-headers",
        headers,
        "-ss",
        f"{sec:.3f}",
        "-i",
        stream_url,
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    return proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0


def _grab_frame_via_section(
    ff: str,
    url: str,
    sec: float,
    max_height: int,
    dst: Path,
    tmp_dir: Path,
    sessdata: str = "",
) -> bool:
    ytdlp = find_ytdlp()
    if not ytdlp:
        return False
    start = max(0.0, sec - 1.0)
    end = sec + 2.0
    stem = tmp_dir / f"_clip_{int(sec * 1000)}"
    fmt = (
        f"bestvideo[height<={max_height}][ext=mp4]/"
        f"bestvideo[height<={max_height}]/"
        f"best[height<={max_height}]/best"
    )
    cmd = list(ytdlp) + [
        "--no-playlist",
        "--no-warnings",
        "--no-part",
        "--ffmpeg-location",
        ff,
        "-f",
        fmt,
        "--download-sections",
        f"*{start:.2f}-{end:.2f}",
        "-o",
        f"{stem}.%(ext)s",
    ]
    if sessdata:
        cmd += ["--add-headers", f"Cookie: SESSDATA={sessdata}"]
    cmd.append(url)

    try:
        subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        hits = glob.glob(f"{stem}.*")
        if not hits:
            return False
        clip = Path(hits[0])
        offset = max(0.0, sec - start)
        proc = subprocess.run(
            [
                ff, "-y", "-v", "error",
                "-ss", f"{offset:.3f}",
                "-i", str(clip),
                "-frames:v", "1", "-q:v", "2",
                str(dst),
            ],
            capture_output=True,
            timeout=60,
        )
        return proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0
    finally:
        for leftover in glob.glob(f"{stem}.*"):
            try:
                Path(leftover).unlink()
            except OSError:
                pass


def capture_frames(
    bvid: str,
    page_num: int,
    timestamps: list[float],
    out_dir: Path,
    max_height: int = 1080,
    sessdata: str = "",
    max_frames: int = 8,
    cid: int | None = None,
) -> dict[str, Any]:
    """Capture crisp frames at requested timestamps (default cap: 8 frames)."""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg is required for frame capture")
    if not timestamps:
        raise ValueError("At least one timestamp is required")

    target_ts = timestamps[:max_frames]
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    url = video_page_url(bvid, page_num)

    stream_urls: list[str] = []
    auth_mode = "guest"
    actual_height = max_height

    # Strategy 1: direct Bilibili playurl with multiple CDN mirrors (avoids single-node 567)
    if cid:
        try:
            client = BiliClient(sessdata=sessdata, state_dir=out_dir.parent)
            info = fetch_playurl_streams(bvid, cid, client, max_height=max_height)
            stream_urls = info.get("video_urls") or []
            if stream_urls:
                auth_mode = info.get("auth_mode") or "guest"
                if info.get("video_height"):
                    actual_height = int(info["video_height"])
        except Exception:
            stream_urls = []

    # Strategy 2: fallback to yt-dlp -g
    if not stream_urls:
        yt_url, auth_mode = _resolve_stream_url(url, max_height, sessdata=sessdata)
        if yt_url:
            stream_urls = [yt_url]

    results: list[dict[str, Any]] = []
    for sec in target_ts:
        tag = fmt_ts(sec).replace(":", "-")
        dst = frames_dir / f"frame_{tag}_{actual_height}p.jpg"
        ok = False
        method = "playurl_seek"
        for s_url in stream_urls:
            if _grab_frame_from_stream(ff, s_url, sec, dst):
                ok = True
                break
        if not ok:
            method = "section_clip"
            ok = _grab_frame_via_section(
                ff,
                url,
                sec,
                max_height,
                dst,
                frames_dir,
                sessdata=sessdata if auth_mode == "cookie" else "",
            )
        results.append(
            {
                "timestamp": fmt_ts(sec),
                "seconds": sec,
                "path": str(dst.resolve()) if ok else "",
                "ok": ok,
                "method": method,
            }
        )

    return {
        "bvid": bvid,
        "page": page_num,
        "auth_mode": auth_mode,
        "max_height": actual_height,
        "frames": results,
    }
