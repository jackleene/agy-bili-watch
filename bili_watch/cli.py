"""Entry A: Lightweight single-step CLI for Agent Skills and terminal usage."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .config import load_config
from .pipeline import (
    capture_video_frames,
    check_environment,
    render_check_report,
    render_fetch_report,
    render_frames_report,
    watch_video,
)


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bili-watch",
        description="Token-efficient Bilibili video comprehension CLI.",
    )
    parser.add_argument("--config", help="Path to config JSON file")
    parser.add_argument("--cache-dir", help="Override cache directory path")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser(
        "fetch",
        help="Fetch metadata, compact transcript (CC/AI/ASR), sprites, and danmaku.",
    )
    p_fetch.add_argument("video", help="Bilibili URL, b23.tv short link, BV id, or av id")
    p_fetch.add_argument("--no-sprites", action="store_true", help="Skip sprite sheets")
    p_fetch.add_argument("--no-danmaku", action="store_true", help="Skip danmaku")
    p_fetch.add_argument("--no-asr", action="store_true", help="Do not run local/API ASR fallback")
    p_fetch.add_argument("--force", action="store_true", help="Ignore local cache and re-fetch")
    p_fetch.add_argument("--backend", help="Override ASR backend name")
    p_fetch.add_argument("--lang", help="Override ASR language (e.g., auto, zh, en)")
    p_fetch.add_argument("--prompt", help="Override ASR initial prompt")
    p_fetch.add_argument("--max-chars", type=int, default=120000, help="Inline transcript char cap")
    p_fetch.add_argument("--json", action="store_true", dest="as_json", help="Output JSON")

    p_frames = sub.add_parser(
        "frames",
        help="Capture 1-8 crisp frames at specific timestamps without downloading the full video.",
    )
    p_frames.add_argument("video", help="Bilibili URL, b23.tv short link, BV id, or av id")
    p_frames.add_argument(
        "--at",
        required=True,
        help="Comma-separated timestamps, e.g. '01:20,05:45,12:10'",
    )
    p_frames.add_argument(
        "--height",
        type=int,
        default=None,
        help="Target max video height (default 1080; 1080p requires SESSDATA)",
    )
    p_frames.add_argument(
        "--out",
        default=None,
        help="Optional target directory to directly export captured JPGs",
    )
    p_frames.add_argument(
        "--names",
        default=None,
        help="Optional comma-separated filenames matching --at order when using --out",
    )
    p_frames.add_argument(
        "--max-frames",
        type=int,
        default=8,
        help="Max frames per call (default 8)",
    )
    p_frames.add_argument(
        "--force",
        action="store_true",
        help="Re-capture frames even if already cached",
    )
    sheet_group = p_frames.add_mutually_exclusive_group()
    sheet_group.add_argument(
        "--contact-sheet",
        action="store_true",
        default=None,
        help="Always generate a 1-image labeled preview sheet of captured frames",
    )
    sheet_group.add_argument(
        "--no-contact-sheet",
        action="store_false",
        dest="contact_sheet",
        help="Disable automatic contact-sheet preview for 3+ frames",
    )
    p_frames.add_argument("--json", action="store_true", dest="as_json", help="Output JSON")

    p_check = sub.add_parser(
        "check",
        help="Verify yt-dlp, ffmpeg, Cookie status, and registered ASR backends.",
    )
    p_check.add_argument("--backend", help="Inspect a specific ASR backend as active")
    p_check.add_argument("--json", action="store_true", dest="as_json", help="Output JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    if args.cache_dir:
        from pathlib import Path

        cfg["cache_dir"] = str(Path(args.cache_dir).resolve())

    try:
        if args.command == "fetch":
            res = watch_video(
                args.video,
                cfg=cfg,
                with_sprites=not args.no_sprites,
                with_danmaku=not args.no_danmaku,
                allow_asr=not args.no_asr,
                force=args.force,
                backend_name=args.backend,
                language=args.lang,
                subtitle_max_chars=args.max_chars,
                asr_prompt=args.prompt,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(render_fetch_report(res))
            return 0

        if args.command == "frames":
            res = capture_video_frames(
                args.video,
                timestamps=args.at,
                cfg=cfg,
                max_height=args.height,
                export_dir=args.out,
                names=args.names,
                contact_sheet=args.contact_sheet,
                force=args.force,
                max_frames=args.max_frames,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(render_frames_report(res))
            return 0

        if args.command == "check":
            info = check_environment(cfg=cfg, backend_name=args.backend)
            if args.as_json:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            else:
                print(render_check_report(info))
            return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
