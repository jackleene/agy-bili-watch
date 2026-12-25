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
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .bilibili import (
    BiliClient,
    DEFAULT_UA,
    _ff_escape_fontfile,
    _ff_escape_text,
    _find_overlay_font,
    fetch_playurl_streams,
    fmt_ts,
    jpeg_dimensions,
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


def parse_names(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,;]+", raw.strip()) if t.strip()]
    else:
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    cleaned: list[str] = []
    for t in tokens:
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", t).strip(" .")
        if safe:
            cleaned.append(safe)
    return cleaned


def _find_cached_frame(
    frames_dir: Path, tag: str, min_height: int
) -> tuple[Path, int] | None:
    if not frames_dir.is_dir():
        return None
    best: tuple[int, Path] | None = None
    for p in frames_dir.glob(f"frame_{tag}_*p.jpg"):
        if not p.is_file() or p.stat().st_size == 0:
            continue
        m = re.search(r"_(\d+)p\.jpg$", p.name)
        h = int(m.group(1)) if m else 0
        dims = jpeg_dimensions(p)
        real_h = dims[1] if dims else h
        if real_h >= min_height:
            if best is None or real_h > best[0]:
                best = (real_h, p)
    return (best[1], best[0]) if best else None


def build_contact_sheet(
    ff: str,
    frame_items: list[dict[str, Any]],
    dst: Path,
    tile_w: int = 640,
    tile_h: int = 360,
) -> Path | None:
    """Combine 2+ captured frames into a single labeled contact-sheet JPG for
    low-token visual verification in 1 image read."""
    valid = [
        (idx + 1, item)
        for idx, item in enumerate(frame_items)
        if item.get("ok") and item.get("cache_path") and Path(item["cache_path"]).is_file()
    ]
    if len(valid) < 2:
        return None

    n = len(valid)
    cols = 2 if n <= 4 else 3
    rows = (n + cols - 1) // cols
    font = _find_overlay_font()
    font_arg = f"fontfile='{_ff_escape_fontfile(font)}':" if font else ""

    cmd: list[str] = [ff, "-y", "-v", "error"]
    filter_parts: list[str] = []
    concat_inputs: list[str] = []

    for i, (orig_idx, item) in enumerate(valid):
        cmd += ["-i", str(item["cache_path"])]
        label = _ff_escape_text(f"#{orig_idx} {item['timestamp']}")
        filter_parts.append(
            f"[{i}:v]scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
            f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:black,"
            f"drawtext={font_arg}text='{label}':x=10:y=10:fontsize=26:"
            f"fontcolor=white:box=1:boxcolor=black@0.78:boxborderw=5[v{i}]"
        )
        concat_inputs.append(f"[v{i}]")

    filter_parts.append(
        f"{''.join(concat_inputs)}concat=n={n}:v=1:a=0,tile={cols}x{rows}:margin=4:padding=4:color=0x222222[out]"
    )

    script_path = dst.with_suffix(".sheet.ff")
    tmp_out = dst.with_name(f"{dst.stem}._tmp{dst.suffix}")
    try:
        script_path.write_text(";\n".join(filter_parts), encoding="utf-8")
        # FFmpeg 7+ uses -/filter_complex <file>; older versions use -filter_complex_script
        for opt_flag in ("-/filter_complex", "-filter_complex_script"):
            full_cmd = cmd + [
                opt_flag,
                str(script_path),
                "-map",
                "[out]",
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(tmp_out),
            ]
            proc = subprocess.run(full_cmd, capture_output=True, timeout=90)
            if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
                tmp_out.replace(dst)
                return dst
        return None
    except Exception:
        return None
    finally:
        for p in (script_path, tmp_out):
            if p.is_file():
                try:
                    p.unlink()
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
    export_dir: Path | None = None,
    names: list[str] | None = None,
    contact_sheet: bool | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Capture crisp frames at requested timestamps (default cap: 8 frames).

    Supports frame-level cache reuse, direct export to a user target directory
    (`export_dir` + optional `names`), parallel HTTP range seeking, accurate
    actual-pixel reporting, and an optional 1-image contact-sheet preview.
    """
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg is required for frame capture")
    if not timestamps:
        raise ValueError("At least one timestamp is required")

    cap = max(1, int(max_frames or 8))
    truncated_count = max(0, len(timestamps) - cap)
    target_ts = timestamps[:cap]
    frames_dir = out_dir / "frames"
    if not frames_dir.is_dir():
        frames_dir.mkdir(parents=True, exist_ok=True)
    url = video_page_url(bvid, page_num)

    # Check frame-level cache first so repeated/exported calls avoid hitting network
    min_cached_h = 720 if (sessdata and max_height >= 720) else 1
    cached_hits: dict[int, tuple[Path, int]] = {}
    uncached_indices: list[int] = []
    for idx, sec in enumerate(target_ts):
        tag = fmt_ts(sec).replace(":", "-")
        hit = None if force else _find_cached_frame(frames_dir, tag, min_cached_h)
        if hit is not None:
            cached_hits[idx] = hit
        else:
            uncached_indices.append(idx)

    stream_urls: list[str] = []
    auth_mode = "cookie" if sessdata else "guest"
    actual_height = max_height

    if uncached_indices:
        # Strategy 1: direct Bilibili playurl with multiple CDN mirrors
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

    def _capture_one(idx: int) -> dict[str, Any]:
        sec = target_ts[idx]
        tag = fmt_ts(sec).replace(":", "-")

        if idx in cached_hits:
            cache_file, real_h = cached_hits[idx]
            dims = jpeg_dimensions(cache_file)
            return {
                "timestamp": fmt_ts(sec),
                "seconds": sec,
                "cache_path": str(cache_file.resolve()),
                "path": str(cache_file.resolve()),
                "width": dims[0] if dims else 0,
                "height": dims[1] if dims else real_h,
                "ok": True,
                "method": "cache",
            }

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

        width = 0
        height = 0
        if ok:
            dims = jpeg_dimensions(dst)
            if dims:
                width, height = dims
                # Fix filename if actual stream height differs (e.g. yt-dlp guest 480p fallback)
                if height > 0 and height != actual_height:
                    corrected = frames_dir / f"frame_{tag}_{height}p.jpg"
                    try:
                        dst.replace(corrected)
                        dst = corrected
                    except OSError:
                        pass

        return {
            "timestamp": fmt_ts(sec),
            "seconds": sec,
            "cache_path": str(dst.resolve()) if ok else "",
            "path": str(dst.resolve()) if ok else "",
            "width": width,
            "height": height,
            "ok": ok,
            "method": method,
        }

    if len(uncached_indices) > 1:
        results_map: dict[int, dict[str, Any]] = {}
        for idx in cached_hits:
            results_map[idx] = _capture_one(idx)
        with ThreadPoolExecutor(max_workers=min(3, len(uncached_indices))) as pool:
            for idx, item in zip(uncached_indices, pool.map(_capture_one, uncached_indices)):
                results_map[idx] = item
        results = [results_map[i] for i in range(len(target_ts))]
    else:
        results = [_capture_one(i) for i in range(len(target_ts))]

    # Direct export to user target directory if requested
    exported_dir_str = ""
    if export_dir is not None:
        export_path = Path(export_dir)
        export_path.mkdir(parents=True, exist_ok=True)
        exported_dir_str = str(export_path.resolve())
        clean_names = names or []
        for idx, item in enumerate(results):
            if not item["ok"] or not item.get("cache_path"):
                continue
            src = Path(item["cache_path"])
            if idx < len(clean_names) and clean_names[idx]:
                fname = clean_names[idx]
                if not fname.lower().endswith(".jpg"):
                    fname += ".jpg"
            else:
                fname = src.name
            dst_export = export_path / fname
            if src.resolve() != dst_export.resolve():
                shutil.copy2(src, dst_export)
            item["path"] = str(dst_export.resolve())

    # Determine real max height across captured frames
    real_heights = [int(it["height"]) for it in results if it.get("ok") and it.get("height")]
    reported_height = max(real_heights) if real_heights else actual_height

    # Optional 1-image contact-sheet preview (auto when >= 3 frames unless disabled)
    ok_count = sum(1 for it in results if it.get("ok"))
    want_sheet = (
        contact_sheet if contact_sheet is not None else (ok_count >= 3)
    )
    sheet_path_str = ""
    if want_sheet and ok_count >= 2:
        sheet = build_contact_sheet(ff, results, frames_dir / "frames_preview.jpg")
        if sheet is not None:
            sheet_path_str = str(sheet.resolve())

    return {
        "bvid": bvid,
        "page": page_num,
        "auth_mode": auth_mode,
        "max_height": reported_height,
        "export_dir": exported_dir_str,
        "contact_sheet": sheet_path_str,
        "truncated_timestamps": truncated_count,
        "frames": results,
    }
