"""Entry B: Minimal 2-tool stdio MCP server sharing the exact same core pipeline.

Requires optional dependency: `pip install mcp` (or `pip install ".[mcp]"`).
Run: `python -m bili_watch.mcp_server`
"""

from __future__ import annotations

from .config import load_config
from .pipeline import (
    capture_video_frames,
    render_fetch_report,
    render_frames_report,
    watch_video,
)


def _create_mcp_server():
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore

        return FastMCP(
            "bili-watch",
            instructions=(
                "Token-efficient Bilibili video reader. Call bili_fetch first to get "
                "the compact transcript and sprite paths. For talking-head videos, "
                "stop there (0 images). For PPT/code tutorials, inspect 1-2 sprite JPGs "
                "to find timestamps, then call bili_frames with 1-3 timestamps."
            ),
        )
    except ImportError:
        from mcp.server.mcpserver import MCPServer  # type: ignore

        return MCPServer(
            "bili-watch",
            instructions=(
                "Token-efficient Bilibili video reader. Call bili_fetch first, then "
                "bili_frames only for 1-3 needed timestamps."
            ),
        )


def build_server():
    server = _create_mcp_server()

    @server.tool()
    def bili_fetch(
        video: str,
        with_sprites: bool = True,
        with_danmaku: bool = True,
        allow_asr: bool = True,
        force: bool = False,
        asr_backend: str = "",
    ) -> str:
        """Fetch Bilibili video metadata, compact per-minute transcript (CC -> AI -> local ASR),
        login-free progress-bar sprite sheets, and danmaku.

        Args:
            video: Bilibili URL, b23.tv short link, BV id, or av id (supports ?p=N).
            with_sprites: Download login-free 10x10 progress-bar preview sheets.
            with_danmaku: Download login-free danmaku text file.
            allow_asr: Fall back to configured local/API ASR when no subtitles exist.
            force: Bypass local cache and re-fetch.
            asr_backend: Optional override (whisper_cpp, faster_whisper, openai_api, custom_cmd).
        """
        try:
            cfg = load_config()
            res = watch_video(
                video,
                cfg=cfg,
                with_sprites=with_sprites,
                with_danmaku=with_danmaku,
                allow_asr=allow_asr,
                force=force,
                backend_name=asr_backend or None,
            )
            return render_fetch_report(res)
        except Exception as exc:
            return f"ERROR: {exc}"

    @server.tool()
    def bili_frames(
        video: str,
        timestamps: str,
        max_height: int = 1080,
        out_dir: str = "",
        names: str = "",
        contact_sheet: bool = True,
        force: bool = False,
    ) -> str:
        """Capture crisp frames at 1-8 specific timestamps without downloading the full video.

        Args:
            video: Bilibili URL, b23.tv short link, BV id, or av id.
            timestamps: Comma-separated timestamps like '01:20,05:45,12:10'.
            max_height: Max video height (1080p when SESSDATA is set; auto-falls back in guest mode).
            out_dir: Optional target directory to export captured JPGs directly.
            names: Optional comma-separated filenames matching timestamps order when out_dir is set.
            contact_sheet: Generate a 1-image labeled preview sheet when capturing 2+ frames.
            force: Re-capture frames even if already cached.
        """
        try:
            cfg = load_config()
            res = capture_video_frames(
                video,
                timestamps=timestamps,
                cfg=cfg,
                max_height=max_height,
                export_dir=out_dir or None,
                names=names or None,
                contact_sheet=contact_sheet,
                force=force,
            )
            return render_frames_report(res)
        except Exception as exc:
            return f"ERROR: {exc}"

    return server


def main() -> None:
    try:
        server = build_server()
    except ImportError as exc:
        raise SystemExit(
            "MCP SDK is not installed. Run `pip install mcp` to use the MCP entrypoint."
        ) from exc
    server.run()


if __name__ == "__main__":
    main()
