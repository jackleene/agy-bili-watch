"""High-level orchestration shared by both CLI (Skill) and MCP entrypoints."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .asr import BACKENDS, create_backend, download_audio_to_wav
from .bilibili import (
    BiliClient,
    compact_srt,
    count_sprite_cells,
    fetch_danmaku,
    fetch_meta,
    fetch_sprites,
    fetch_subtitles_wbi,
    fetch_subtitles_ytdlp,
    fmt_ts,
    parse_video_ref,
)
from .config import find_ffmpeg, find_ytdlp, load_config
from .frames import capture_frames, parse_timestamps


def _video_cache_dir(cfg: dict[str, Any], bvid: str, page_num: int) -> Path:
    folder = f"{bvid}_p{page_num}" if page_num > 1 else bvid
    out_dir = Path(cfg["cache_dir"]) / folder
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _find_cached_subtitles(out_dir: Path) -> list[Path]:
    subs = [
        p
        for p in out_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (".srt", ".vtt")
    ]
    # Prefer official Bilibili / CC subtitles over ASR, and Chinese over other langs
    def _rank(p: Path) -> tuple[int, int, str]:
        name = p.name.lower()
        is_asr = 1 if name.startswith("asr_") else 0
        is_zh = 0 if "zh" in name else 1
        return (is_asr, is_zh, name)

    return sorted(subs, key=_rank)


def watch_video(
    video: str,
    cfg: dict[str, Any] | None = None,
    with_sprites: bool = True,
    with_danmaku: bool = True,
    allow_asr: bool = True,
    force: bool = False,
    backend_name: str | None = None,
    language: str | None = None,
    subtitle_max_chars: int = 120000,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    bili_cfg = cfg.get("bilibili") or {}
    asr_cfg = cfg.get("asr") or {}
    sessdata = (bili_cfg.get("sessdata") or "").strip()

    cache_root = Path(cfg["cache_dir"])
    client = BiliClient(sessdata=sessdata, state_dir=cache_root)
    bvid, page_num = parse_video_ref(video, client=client)
    out_dir = _video_cache_dir(cfg, bvid, page_num)
    notes: list[str] = []

    meta_path = out_dir / "metadata.json"
    if meta_path.is_file() and not force:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        notes.append("cache: reused metadata")
    else:
        meta = fetch_meta(bvid, page_num, client)
        meta_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    cid = meta.get("cid")
    duration = int(meta.get("duration") or 0)

    # 1. Subtitles / transcript waterfall
    sub_files = [] if force else _find_cached_subtitles(out_dir)
    sub_source = "cache" if sub_files else "none"

    if not sub_files and cid and client.has_cookie:
        wbi_subs, wbi_status = fetch_subtitles_wbi(bvid, cid, out_dir, client)
        if wbi_subs:
            sub_files = wbi_subs
            sub_source = "bilibili_wbi"
        elif wbi_status == "cookie_expired":
            notes.append(
                "SESSDATA appears expired or invalid; fell back to guest mode."
            )

    if not sub_files:
        yt_subs = fetch_subtitles_ytdlp(bvid, page_num, out_dir, sessdata=sessdata)
        if yt_subs:
            sub_files = yt_subs
            sub_source = "ytdlp_cc"

    if not sub_files and allow_asr:
        backend = create_backend(cfg, backend_name=backend_name)
        avail, detail = backend.is_available()
        if avail:
            wav_path: Path | None = None
            try:
                wav_path = download_audio_to_wav(
                    bvid, page_num, out_dir, sessdata=sessdata, cid=cid
                )
                lang = language or asr_cfg.get("language") or "auto"
                prompt = asr_cfg.get("prompt") or ""
                asr_srt = backend.transcribe(
                    wav_path, out_dir, language=lang, prompt=prompt
                )
                sub_files = [asr_srt]
                sub_source = f"asr:{backend.name}"
            except Exception as exc:
                notes.append(f"ASR ({backend.name}) failed: {exc}")
            finally:
                if wav_path and wav_path.is_file():
                    try:
                        wav_path.unlink()
                    except OSError:
                        pass
        else:
            notes.append(f"ASR ({backend.name}) unavailable: {detail}")

    compact_text = ""
    truncated = False
    compact_path: Path | None = None
    if sub_files:
        full_compact = compact_srt(sub_files[0], seg_sec=60)
        compact_path = out_dir / "transcript_compact.txt"
        compact_path.write_text(full_compact, encoding="utf-8")
        if len(full_compact) > subtitle_max_chars:
            compact_text = full_compact[:subtitle_max_chars]
            truncated = True
        else:
            compact_text = full_compact

    # 2. Login-free sprite contact sheets
    sprite_files: list[Path] = []
    sprite_cells: int | None = None
    sprite_grid = (10, 10)
    if with_sprites and cid:
        cached_sprites = sorted(out_dir.glob("sprite_*.jpg"))
        if cached_sprites and not force:
            sprite_files = cached_sprites
            sprite_cells = count_sprite_cells(sprite_files, 10, 10)
        else:
            sprite_files, sprite_cells, sprite_grid = fetch_sprites(
                bvid,
                cid,
                out_dir,
                client,
                max_sheets=int(bili_cfg.get("max_sprite_sheets") or 6),
            )

    # 3. Login-free danmaku
    danmaku_path: Path | None = None
    danmaku_count = 0
    if with_danmaku and cid:
        cached_dm = out_dir / "danmaku.txt"
        if cached_dm.is_file() and not force:
            danmaku_path = cached_dm
            danmaku_count = len(
                [ln for ln in cached_dm.read_text(encoding="utf-8").splitlines() if ln]
            )
        else:
            danmaku_path, danmaku_count = fetch_danmaku(
                cid,
                out_dir,
                client,
                cap=int(bili_cfg.get("max_danmaku") or 3000),
            )

    return {
        "bvid": bvid,
        "page": page_num,
        "page_count": meta.get("page_count", 1),
        "part_title": meta.get("part_title", ""),
        "title": meta.get("title", bvid),
        "up": meta.get("up", ""),
        "duration": duration,
        "upload_date": meta.get("upload_date", ""),
        "view": meta.get("view"),
        "desc": (meta.get("desc") or "").strip(),
        "auth_mode": "cookie" if client.has_cookie else "guest",
        "out_dir": str(out_dir.resolve()),
        "subtitle_source": sub_source,
        "subtitle_files": [str(p.resolve()) for p in sub_files],
        "compact_transcript_path": str(compact_path.resolve()) if compact_path else "",
        "transcript": compact_text,
        "transcript_truncated": truncated,
        "sprite_files": [str(p.resolve()) for p in sprite_files],
        "sprite_cells": sprite_cells,
        "sprite_grid": sprite_grid,
        "danmaku_path": str(danmaku_path.resolve()) if danmaku_path else "",
        "danmaku_count": danmaku_count,
        "notes": notes,
    }


def capture_video_frames(
    video: str,
    timestamps: str | list[str | int | float],
    cfg: dict[str, Any] | None = None,
    max_height: int | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    bili_cfg = cfg.get("bilibili") or {}
    sessdata = (bili_cfg.get("sessdata") or "").strip()
    height = int(max_height or bili_cfg.get("default_frame_height") or 1080)

    cache_root = Path(cfg["cache_dir"])
    client = BiliClient(sessdata=sessdata, state_dir=cache_root)
    bvid, page_num = parse_video_ref(video, client=client)
    out_dir = _video_cache_dir(cfg, bvid, page_num)
    meta_path = out_dir / "metadata.json"
    cid: int | None = None
    if meta_path.is_file():
        try:
            cid = json.loads(meta_path.read_text(encoding="utf-8")).get("cid")
        except Exception:
            cid = None
    if not cid:
        try:
            cid = fetch_meta(bvid, page_num, client).get("cid")
        except Exception:
            cid = None
    secs = parse_timestamps(timestamps)
    return capture_frames(
        bvid=bvid,
        page_num=page_num,
        timestamps=secs,
        out_dir=out_dir,
        max_height=height,
        sessdata=sessdata,
        cid=cid,
    )


def check_environment(
    cfg: dict[str, Any] | None = None, backend_name: str | None = None
) -> dict[str, Any]:
    cfg = cfg or load_config()
    bili_cfg = cfg.get("bilibili") or {}
    asr_cfg = cfg.get("asr") or {}
    active_name = backend_name or asr_cfg.get("backend") or "whisper_cpp"

    backend_statuses: dict[str, dict[str, Any]] = {}
    for name in sorted(BACKENDS):
        b = create_backend(cfg, backend_name=name)
        ok, detail = b.is_available()
        backend_statuses[name] = {
            "available": ok,
            "detail": detail,
            "active": name == active_name,
        }

    return {
        "python": sys.version.split()[0],
        "config_path": cfg.get("_config_path") or "(defaults/env only)",
        "cache_dir": cfg.get("cache_dir"),
        "yt_dlp": " ".join(find_ytdlp() or []) or "NOT FOUND",
        "ffmpeg": find_ffmpeg() or "NOT FOUND",
        "cookie_configured": bool((bili_cfg.get("sessdata") or "").strip()),
        "active_asr_backend": active_name,
        "asr_backends": backend_statuses,
    }


def render_fetch_report(res: dict[str, Any]) -> str:
    title = res["title"]
    if res.get("page_count", 1) > 1:
        part = f" - {res['part_title']}" if res.get("part_title") else ""
        title = f"{title} [P{res['page']}/{res['page_count']}{part}]"

    lines = [
        f"# {title}",
        (
            f"UP: {res['up']} | Duration: {fmt_ts(res['duration'])} | "
            f"BV: {res['bvid']} (p={res['page']}) | Mode: {res['auth_mode']}"
        ),
        f"Cache: {res['out_dir']}",
    ]
    if res.get("desc"):
        short_desc = res["desc"].replace("\n", " ")[:200]
        lines.append(f"Desc: {short_desc}")
    if res.get("notes"):
        lines.append("Notes: " + " ; ".join(res["notes"]))
    lines.append("")

    if res["transcript"]:
        lines.append(
            f"## Transcript (source: {res['subtitle_source']}, compact 1 line/min)"
        )
        lines.append(res["transcript"])
        if res["transcript_truncated"]:
            lines.append(
                f"... (truncated; full transcript at {res['compact_transcript_path']})"
            )
    else:
        lines.append(f"## Transcript: none (source={res['subtitle_source']})")
    lines.append("")

    if res["sprite_files"]:
        cells = res.get("sprite_cells")
        dur = res["duration"] or 0
        gx, gy = res.get("sprite_grid") or (10, 10)
        if cells and dur:
            lines.append(
                f"## Sprite Sheets ({len(res['sprite_files'])} jpg, {gx}x{gy} grid, "
                f"{cells} active cells; cell k ~= k * {dur} / {cells}s)"
            )
        else:
            lines.append(
                f"## Sprite Sheets ({len(res['sprite_files'])} jpg, {gx}x{gy} grid)"
            )
        for p in res["sprite_files"]:
            lines.append(f"  - {p}")
    if res["danmaku_path"]:
        lines.append(
            f"## Danmaku: {res['danmaku_count']} comments -> {res['danmaku_path']}"
        )

    lines += [
        "",
        "Next step: if you need to read slides/code/charts, inspect sprite JPG(s) "
        "to locate timestamps, then run `frames` with `--at mm:ss,mm:ss` for 1-3 crisp frames.",
    ]
    return "\n".join(lines)


def render_frames_report(res: dict[str, Any]) -> str:
    lines = [
        f"# Captured Frames: {res['bvid']} (p={res['page']})",
        f"Auth mode: {res['auth_mode']} | Target max height: {res['max_height']}p",
    ]
    for item in res["frames"]:
        if item["ok"]:
            lines.append(
                f"  - [{item['timestamp']}] {item['path']} ({item['method']})"
            )
        else:
            lines.append(f"  - [{item['timestamp']}] FAILED")
    return "\n".join(lines)


def render_check_report(info: dict[str, Any]) -> str:
    lines = [
        "# bili-watch Environment Check",
        f"- Python: {info['python']}",
        f"- Config: {info['config_path']}",
        f"- Cache dir: {info['cache_dir']}",
        f"- yt-dlp: {info['yt_dlp']}",
        f"- ffmpeg: {info['ffmpeg']}",
        f"- Bilibili Cookie (SESSDATA): {'configured (1080p + AI subs enabled)' if info['cookie_configured'] else 'not set (guest mode)'}",
        f"- Active ASR backend: {info['active_asr_backend']}",
        "",
        "## Registered ASR Backends",
    ]
    for name, st in info["asr_backends"].items():
        mark = "*" if st["active"] else " "
        ok_str = "OK" if st["available"] else "UNAVAILABLE"
        lines.append(f"  [{mark}] {name}: {ok_str} — {st['detail']}")
    return "\n".join(lines)
