"""Bilibili fetching primitives (standard library + yt-dlp + ffmpeg).

Dual-mode design:
  - Login-free mode: metadata, multi-P cid, CC subtitles, sprite sheets, danmaku.
  - Authenticated mode (optional SESSDATA): additionally unlocks Bilibili AI
    subtitles via WBI-signed player/wbi/v2 and 1080p stream access.

Sprite cell luma counting and compact SRT folding are adapted from
Liber1917/bilibili-watch-mcp (MIT License). See THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import hashlib
import html
import http.cookiejar
import json
import os
import re
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

from .config import find_ffmpeg, find_ytdlp

API_BASE = "https://api.bilibili.com"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Referer": "https://www.bilibili.com/",
}
MIXIN_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]
_WBI_FILTER_RE = re.compile(r"[!'()*]")
_SRT_TS_RE = re.compile(
    r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)"
)
_VTT_TS_RE = re.compile(
    r"(?:(\d+):)?(\d+):(\d+)\.(\d+)\s*-->\s*(?:(\d+):)?(\d+):(\d+)\.(\d+)"
)


class BiliClient:
    """Thin stdlib HTTP client for Bilibili with optional in-memory SESSDATA.

    When `state_dir` is provided, caches non-secret public metadata (`buvid3`
    and daily WBI mixin key) in `_session_state.json` to avoid hitting `/nav`
    on every short-lived CLI invocation. `SESSDATA` is NEVER persisted.
    """

    def __init__(
        self,
        sessdata: str = "",
        timeout: int = 20,
        state_dir: Path | None = None,
    ) -> None:
        self.sessdata = (sessdata or "").strip()
        self.timeout = timeout
        self.state_path: Path | None = (
            Path(state_dir) / "_session_state.json" if state_dir else None
        )
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self._wbi_key: str | None = None
        self._wbi_date: str = ""
        self._buvid3: str = ""
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path or not self.state_path.is_file():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._buvid3 = str(data.get("buvid3") or "")
                today = time.strftime("%Y-%m-%d")
                if data.get("wbi_date") == today and data.get("wbi_key"):
                    self._wbi_key = str(data["wbi_key"])
                    self._wbi_date = today
        except Exception:
            pass

    def _save_state(self) -> None:
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "buvid3": self._buvid3,
                "wbi_key": self._wbi_key or "",
                "wbi_date": self._wbi_date,
            }
            self.state_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @property
    def has_cookie(self) -> bool:
        return bool(self.sessdata)

    def ensure_buvid(self) -> str:
        """Obtain and cache a login-free buvid3 identifier once via finger/spi."""
        if self._buvid3:
            return self._buvid3
        try:
            resp = self.get_json(f"{API_BASE}/x/frontend/finger/spi")
            b3 = ((resp.get("data") or {}).get("b_3") or "").strip()
            if b3:
                self._buvid3 = b3
                self._save_state()
        except Exception:
            pass
        return self._buvid3

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = dict(DEFAULT_HEADERS)
        cookies: list[str] = []
        if self._buvid3:
            cookies.append(f"buvid3={self._buvid3}")
        if self.sessdata:
            cookies.append(f"SESSDATA={self.sessdata}")
        if cookies:
            h["Cookie"] = "; ".join(cookies)
        if extra:
            h.update(extra)
        return h

    def get_bytes(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> bytes:
        if params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        with self.opener.open(req, timeout=timeout or self.timeout) as resp:
            return resp.read()

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        timeout: int | None = None,
    ) -> dict[str, Any]:
        raw = self.get_bytes(url, params=params, timeout=timeout)
        return json.loads(raw.decode("utf-8", errors="replace"))

    def resolve_redirect(self, url: str) -> str:
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        with self.opener.open(req, timeout=self.timeout) as resp:
            return resp.geturl()

    def get_wbi_mixin_key(self, force_refresh: bool = False) -> tuple[str, bool]:
        """Return (mixin_key, is_logged_in). Reuses daily cached WBI key on disk."""
        today = time.strftime("%Y-%m-%d")
        if not force_refresh and self._wbi_key and self._wbi_date == today:
            return self._wbi_key, self.has_cookie
        payload = self.get_json(f"{API_BASE}/x/web-interface/nav")
        data = payload.get("data") or {}
        wbi = data.get("wbi_img") or {}
        img_url = wbi.get("img_url") or ""
        sub_url = wbi.get("sub_url") or ""
        if not img_url or not sub_url:
            raise RuntimeError("Failed to obtain WBI keys from /x/web-interface/nav")
        img_key = img_url.rsplit("/", 1)[-1].split(".")[0]
        sub_key = sub_url.rsplit("/", 1)[-1].split(".")[0]
        raw = img_key + sub_key
        key = "".join(raw[i] for i in MIXIN_TAB if i < len(raw))[:32]
        self._wbi_key = key
        self._wbi_date = today
        self._save_state()
        return key, bool(data.get("isLogin"))


def sign_wbi_params(
    params: dict[str, Any], mixin_key: str, wts: int | None = None
) -> dict[str, Any]:
    """Standard Bilibili WBI parameter signing (filters !'()*, sorts, appends key)."""
    signed: dict[str, str] = {}
    for k, v in params.items():
        cleaned = _WBI_FILTER_RE.sub("", str(v))
        signed[str(k)] = cleaned
    signed["wts"] = str(int(time.time()) if wts is None else int(wts))
    ordered = sorted(signed.items(), key=lambda kv: kv[0])
    query = urllib.parse.urlencode(ordered)
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    result = dict(ordered)
    result["w_rid"] = w_rid
    return result


def fmt_ts(sec: float | int | str) -> str:
    if isinstance(sec, str) and ":" in sec:
        return sec
    try:
        total = max(0, int(round(float(sec))))
    except (TypeError, ValueError):
        return str(sec)
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_srt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    whole = int(sec)
    ms = int(round((sec - whole) * 1000))
    if ms >= 1000:
        whole += 1
        ms = 0
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_video_ref(
    text: str, client: BiliClient | None = None
) -> tuple[str, int]:
    """Extract (bvid, page_num) from BV id, av id, full URL, or b23.tv short URL."""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("Empty video input")

    if "b23.tv/" in raw:
        m_url = re.search(r"https?://b23\.tv/[0-9A-Za-z]+", raw)
        short_url = m_url.group(0) if m_url else raw
        cli = client or BiliClient()
        raw = cli.resolve_redirect(short_url)

    page_num = 1
    parsed = urllib.parse.urlparse(raw)
    if parsed.query:
        qs = urllib.parse.parse_qs(parsed.query)
        p_vals = qs.get("p")
        if p_vals and p_vals[0].isdigit():
            page_num = max(1, int(p_vals[0]))
    else:
        m_p = re.search(r"[?&]p=(\d+)", raw)
        if m_p:
            page_num = max(1, int(m_p.group(1)))

    m_bv = re.search(r"(BV[0-9A-Za-z]{10})", raw)
    if m_bv:
        return m_bv.group(1), page_num

    m_av = re.search(r"av(\d+)", raw, re.I)
    if m_av:
        cli = client or BiliClient()
        resp = cli.get_json(
            f"{API_BASE}/x/web-interface/view", params={"aid": int(m_av.group(1))}
        )
        if resp.get("code") == 0 and (resp.get("data") or {}).get("bvid"):
            return resp["data"]["bvid"], page_num
        raise ValueError(f"Failed to resolve av{m_av.group(1)}: {resp.get('message')}")

    raise ValueError(f"Could not extract BV/av id from input: {text!r}")


def video_page_url(bvid: str, page_num: int = 1) -> str:
    base = f"https://www.bilibili.com/video/{bvid}"
    return f"{base}/?p={page_num}" if page_num > 1 else base


def fetch_meta(
    bvid: str, page_num: int, client: BiliClient
) -> dict[str, Any]:
    """Fetch video metadata and exact cid for the requested page (login-free)."""
    data: dict[str, Any] | None = None
    for endpoint in ("x/web-interface/view", "x/web-interface/wbi/view"):
        try:
            resp = client.get_json(f"{API_BASE}/{endpoint}", params={"bvid": bvid})
            if resp.get("code") == 0 and resp.get("data"):
                data = resp["data"]
                break
        except Exception:
            continue

    if not data:
        raise RuntimeError(f"Failed to fetch video metadata for {bvid}")

    pages = data.get("pages") or []
    if not pages:
        try:
            pl = client.get_json(f"{API_BASE}/x/player/pagelist", params={"bvid": bvid})
            if pl.get("code") == 0:
                pages = pl.get("data") or []
        except Exception:
            pages = []

    selected_page: dict[str, Any] = {}
    if pages:
        idx = min(max(page_num - 1, 0), len(pages) - 1)
        selected_page = pages[idx]
        for pg in pages:
            if pg.get("page") == page_num:
                selected_page = pg
                break

    cid = selected_page.get("cid") or data.get("cid")
    duration = int(selected_page.get("duration") or data.get("duration") or 0)
    owner = data.get("owner") or {}
    stat = data.get("stat") or {}
    pubdate = data.get("pubdate")

    return {
        "bvid": data.get("bvid", bvid),
        "aid": data.get("aid"),
        "cid": cid,
        "page": page_num,
        "page_count": len(pages) or 1,
        "part_title": selected_page.get("part") or "",
        "title": data.get("title") or bvid,
        "up": owner.get("name") or "",
        "mid": owner.get("mid"),
        "duration": duration,
        "pubdate": pubdate,
        "upload_date": time.strftime("%Y-%m-%d", time.localtime(pubdate))
        if pubdate
        else "",
        "view": stat.get("view"),
        "like": stat.get("like"),
        "danmaku_count": stat.get("danmaku"),
        "tname": data.get("tname") or "",
        "desc": data.get("desc") or "",
        "webpage_url": video_page_url(bvid, page_num),
        "thumbnail": data.get("pic") or "",
    }


def _collect_stream_urls(stream: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    for key in ("baseUrl", "base_url"):
        u = stream.get(key)
        if u and u not in urls:
            urls.append(u)
    for key in ("backupUrl", "backup_url"):
        for u in stream.get(key) or []:
            if u and u not in urls:
                urls.append(u)
    return urls


def fetch_playurl_streams(
    bvid: str,
    cid: int,
    client: BiliClient,
    max_height: int = 1080,
) -> dict[str, Any]:
    """Resolve DASH audio & video mirror URLs directly via Bilibili playurl API.

    Uses WBI-signed /x/player/wbi/playurl when SESSDATA is configured (unlocking
    1080p qn=80), and automatically falls back to login-free /x/player/playurl.
    """
    qn = 80 if max_height >= 1080 else (64 if max_height >= 720 else 32)
    payload: dict[str, Any] | None = None
    auth_mode = "guest"

    if client.has_cookie:
        try:
            client.ensure_buvid()
            mixin_key, is_login = client.get_wbi_mixin_key()
            if is_login:
                params = sign_wbi_params(
                    {"bvid": bvid, "cid": cid, "qn": qn, "fnval": 16, "fourk": 0},
                    mixin_key,
                )
                resp = client.get_json(f"{API_BASE}/x/player/wbi/playurl", params=params)
                if resp.get("code") in (-403, -352):
                    mixin_key, is_login = client.get_wbi_mixin_key(force_refresh=True)
                    if is_login:
                        params = sign_wbi_params(
                            {"bvid": bvid, "cid": cid, "qn": qn, "fnval": 16, "fourk": 0},
                            mixin_key,
                        )
                        resp = client.get_json(
                            f"{API_BASE}/x/player/wbi/playurl", params=params
                        )
                if resp.get("code") == 0 and resp.get("data"):
                    payload = resp["data"]
                    auth_mode = "cookie"
        except Exception:
            payload = None

    if payload is None:
        resp = client.get_json(
            f"{API_BASE}/x/player/playurl",
            params={"bvid": bvid, "cid": cid, "qn": min(qn, 64), "fnval": 16},
        )
        if resp.get("code") == 0 and resp.get("data"):
            payload = resp["data"]
            auth_mode = "guest"

    if not payload:
        return {"auth_mode": "failed", "audio_urls": [], "video_urls": [], "video_height": 0}

    dash = payload.get("dash") or {}
    audio_urls: list[str] = []
    audios = sorted(
        dash.get("audio") or [],
        key=lambda a: int(a.get("bandwidth") or 0),
    )
    for a in audios:
        for u in _collect_stream_urls(a):
            if u not in audio_urls:
                audio_urls.append(u)

    videos = dash.get("video") or []
    # Prefer highest height <= max_height, then H.264 (codecid=7) > HEVC (12) > AV1 (13)
    codec_pref = {7: 0, 12: 1, 13: 2}
    eligible = [v for v in videos if int(v.get("height") or 0) <= max_height]
    pool = eligible or videos
    pool = sorted(
        pool,
        key=lambda v: (
            -int(v.get("height") or 0),
            codec_pref.get(int(v.get("codecid") or 99), 9),
            -int(v.get("bandwidth") or 0),
        ),
    )
    video_urls: list[str] = []
    video_height = int(pool[0].get("height") or 0) if pool else 0
    for v in pool[:3]:
        for u in _collect_stream_urls(v):
            if u not in video_urls:
                video_urls.append(u)

    # Fallback for non-DASH legacy durl streams
    if not video_urls and payload.get("durl"):
        for item in payload["durl"]:
            for u in _collect_stream_urls(item):
                if u not in video_urls:
                    video_urls.append(u)
            if not audio_urls:
                audio_urls = list(video_urls)

    return {
        "auth_mode": auth_mode,
        "audio_urls": audio_urls,
        "video_urls": video_urls,
        "video_height": video_height,
    }


def fetch_subtitles_wbi(
    bvid: str, cid: int, out_dir: Path, client: BiliClient
) -> tuple[list[Path], str]:
    """Fetch CC + AI subtitles via WBI-signed /x/player/wbi/v2 (requires SESSDATA)."""
    if not client.has_cookie:
        return [], "no_cookie"

    try:
        client.ensure_buvid()
        mixin_key, is_login = client.get_wbi_mixin_key()
        if not is_login:
            return [], "cookie_expired"
        params = sign_wbi_params({"bvid": bvid, "cid": cid}, mixin_key)
        resp = client.get_json(f"{API_BASE}/x/player/wbi/v2", params=params)
        if resp.get("code") in (-403, -352):
            mixin_key, is_login = client.get_wbi_mixin_key(force_refresh=True)
            if not is_login:
                return [], "cookie_expired"
            params = sign_wbi_params({"bvid": bvid, "cid": cid}, mixin_key)
            resp = client.get_json(f"{API_BASE}/x/player/wbi/v2", params=params)
        if resp.get("code") == -101:
            return [], "cookie_expired"
        if resp.get("code") != 0:
            return [], f"api_error:{resp.get('code')}"
        sub_info = (resp.get("data") or {}).get("subtitle") or {}
        tracks = sub_info.get("subtitles") or []
        if not tracks and (resp.get("data") or {}).get("need_login_subtitle"):
            return [], "cookie_expired"
        if not tracks:
            return [], "no_tracks"

        # Prefer Chinese (CC zh before ai-zh, then others)
        def _rank(t: dict[str, Any]) -> tuple[int, int]:
            lan = (t.get("lan") or "").lower()
            is_zh = 0 if "zh" in lan else 1
            is_ai = 1 if lan.startswith("ai-") else 0
            return (is_zh, is_ai)

        tracks = sorted(tracks, key=_rank)
        saved: list[Path] = []
        for idx, track in enumerate(tracks[:2]):
            url = track.get("subtitle_url") or track.get("json_url") or ""
            if not url:
                continue
            if url.startswith("//"):
                url = "https:" + url
            body = client.get_json(url).get("body") or []
            if not body:
                continue
            lines: list[str] = []
            for j, seg in enumerate(body, 1):
                content = (seg.get("content") or "").strip()
                if not content:
                    continue
                lines.append(str(j))
                lines.append(
                    f"{fmt_srt_ts(seg.get('from', 0))} --> {fmt_srt_ts(seg.get('to', 0))}"
                )
                lines.append(content)
                lines.append("")
            lan = re.sub(r"[^0-9A-Za-z_-]", "_", str(track.get("lan") or idx))
            dst = out_dir / f"sub_bili_{lan}.srt"
            dst.write_text("\n".join(lines), encoding="utf-8")
            saved.append(dst)

        return (saved, "ok") if saved else ([], "empty_tracks")
    except Exception as exc:
        return [], f"wbi_failed:{exc}"


def fetch_subtitles_ytdlp(
    bvid: str, page_num: int, out_dir: Path, sessdata: str = ""
) -> list[Path]:
    """Fetch login-free CC subtitles via yt-dlp."""
    ytdlp = find_ytdlp()
    if not ytdlp:
        return []

    cmd = list(ytdlp) + [
        "--skip-download",
        "--no-playlist",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs",
        "all.*",
        "--sub-format",
        "srt/vtt/best",
        "--convert-subs",
        "srt",
        "--no-warnings",
        "--socket-timeout",
        "30",
        "-o",
        str(out_dir / "sub_ytdlp.%(ext)s"),
    ]
    ff = find_ffmpeg()
    if ff:
        cmd += ["--ffmpeg-location", ff]
    if sessdata:
        cmd += ["--add-headers", f"Cookie: SESSDATA={sessdata}"]
    cmd.append(video_page_url(bvid, page_num))

    subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    return sorted(
        p for p in out_dir.iterdir()
        if p.name.startswith("sub_ytdlp") and p.suffix.lower() in (".srt", ".vtt")
    )


def _sprite_cell_luma(
    path: Path, x_len: int, y_len: int, px: int = 16
) -> list[float] | None:
    """Compute average center luma (0-255) for each cell in a sprite contact sheet."""
    ff = find_ffmpeg()
    if not ff:
        return None
    w, h = x_len * px, y_len * px
    try:
        proc = subprocess.run(
            [
                ff, "-v", "error", "-i", str(path),
                "-vf", f"scale={w}:{h}:flags=area",
                "-f", "rawvideo", "-pix_fmt", "gray", "-",
            ],
            capture_output=True,
            timeout=60,
        )
    except Exception:
        return None
    buf = proc.stdout
    if len(buf) < w * h:
        return None
    lo, hi = px // 4, px - px // 4
    area = float((hi - lo) * (hi - lo))
    lumas: list[float] = []
    for cy in range(y_len):
        for cx in range(x_len):
            total = 0
            for yy in range(lo, hi):
                start = (cy * px + yy) * w + cx * px + lo
                total += sum(buf[start : start + hi - lo])
            lumas.append(total / area)
    return lumas


def count_sprite_cells(
    paths: list[Path], x_len: int, y_len: int, blank_below: float = 8.0
) -> int | None:
    """Count active (non-trailing-black) frames across sprite sheets."""
    last = 0
    per_sheet = x_len * y_len
    for idx, p in enumerate(paths):
        lumas = _sprite_cell_luma(p, x_len, y_len)
        if lumas is None:
            return None
        for k, val in enumerate(lumas):
            if val > blank_below:
                last = idx * per_sheet + k + 1
    return last or None


def jpeg_dimensions(path: Path) -> tuple[int, int] | None:
    """Read (width, height) from a JPEG file header using stdlib only."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    idx = 2
    n = len(data)
    while idx + 4 <= n:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and data[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in (
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        ):
            if idx + 7 <= n:
                height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return (width, height)
            break
        idx += seg_len
    return None


def _find_overlay_font() -> str | None:
    """Locate a crisp sans/monospace font for ffmpeg drawtext across OSes."""
    candidates: list[str]
    if sys.platform == "win32":
        win_dir = os.environ.get("WINDIR", r"C:\Windows")
        candidates = [
            f"{win_dir}/Fonts/consolab.ttf",
            f"{win_dir}/Fonts/arialbd.ttf",
            f"{win_dir}/Fonts/consola.ttf",
            f"{win_dir}/Fonts/arial.ttf",
        ]
    elif sys.platform == "darwin":
        candidates = [
            "/System/Library/Fonts/Menlo.ttc",
            "/System/Library/Fonts/Helvetica.ttc",
            "/Library/Fonts/Arial Bold.ttf",
            "/Library/Fonts/Arial.ttf",
        ]
    else:
        candidates = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        ]
    for cand in candidates:
        if Path(cand).is_file():
            return Path(cand).as_posix()
    return None


def _ff_escape_fontfile(path_posix: str) -> str:
    return path_posix.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _ff_escape_text(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("%", r"\%")
    )


def normalize_sprite_index(
    raw_index: list[Any] | None,
    total_cells: int | None,
    duration: int = 0,
) -> list[int]:
    """Normalize Bilibili videoshot `index` into a per-cell second array.

    Bilibili's `/x/player/videoshot?index=1` typically prefixes a sentinel `0`,
    returning `[0, 0, 5, 10, ...]` of length `active_cells + 1`.
    """
    cleaned: list[int] = []
    if raw_index:
        for v in raw_index:
            try:
                cleaned.append(max(0, int(round(float(v)))))
            except (TypeError, ValueError):
                continue

    if cleaned:
        if (
            total_cells
            and len(cleaned) == total_cells + 1
            and cleaned[0] == 0
        ):
            cleaned = cleaned[1:]
        elif len(cleaned) >= 2 and cleaned[0] == 0 and cleaned[1] == 0:
            cleaned = cleaned[1:]
        if total_cells and len(cleaned) > total_cells:
            cleaned = cleaned[:total_cells]
        if total_cells and len(cleaned) < total_cells:
            step = (
                (cleaned[-1] - cleaned[-2])
                if len(cleaned) >= 2 and cleaned[-1] > cleaned[-2]
                else max(1, int(round(duration / max(total_cells, 1))))
            )
            while len(cleaned) < total_cells:
                cleaned.append(cleaned[-1] + step)
        return cleaned

    if total_cells and total_cells > 0 and duration > 0:
        return [
            int(round(k * duration / total_cells)) for k in range(total_cells)
        ]
    return []


def annotate_sprite_sheet(
    path: Path,
    x_len: int,
    y_len: int,
    cell_timestamps: list[int],
    sheet_offset: int,
    fallback_cell_size: tuple[int, int] = (0, 0),
) -> bool:
    """Burn crisp mm:ss timestamp badges into the top-left of active sprite cells."""
    ff = find_ffmpeg()
    if not ff or not cell_timestamps:
        return False

    dims = jpeg_dimensions(path)
    if dims:
        img_w, img_h = dims
    elif fallback_cell_size[0] > 0 and fallback_cell_size[1] > 0:
        img_w = fallback_cell_size[0] * x_len
        img_h = fallback_cell_size[1] * y_len
    else:
        return False

    per_sheet = x_len * y_len
    end_idx = min(len(cell_timestamps), sheet_offset + per_sheet)
    if end_idx <= sheet_offset:
        return False

    cell_w = img_w / x_len
    cell_h = img_h / y_len
    fontsize = max(14, min(48, int(round(cell_h * 0.145))))
    pad_x = max(4, int(round(cell_w * 0.015)))
    pad_y = max(3, int(round(cell_h * 0.02)))
    border = max(3, int(round(fontsize * 0.16)))

    font = _find_overlay_font()
    font_arg = f"fontfile='{_ff_escape_fontfile(font)}':" if font else ""

    filters: list[str] = []
    for k in range(end_idx - sheet_offset):
        sec = cell_timestamps[sheet_offset + k]
        cx = k % x_len
        cy = k // x_len
        x_pos = int(round(cx * cell_w)) + pad_x
        y_pos = int(round(cy * cell_h)) + pad_y
        label = _ff_escape_text(fmt_ts(sec))
        filters.append(
            f"drawtext={font_arg}text='{label}':x={x_pos}:y={y_pos}:"
            f"fontsize={fontsize}:fontcolor=white:box=1:boxcolor=black@0.78:"
            f"boxborderw={border}"
        )

    if not filters:
        return False

    script_path = path.with_suffix(".drawtext.ff")
    tmp_out = path.with_name(f"{path.stem}._ts{path.suffix}")
    try:
        script_path.write_text(",\n".join(filters), encoding="utf-8")
        # FFmpeg 7+ uses -/filter:v <file>; older versions use -filter_script:v <file>
        for opt_flag in ("-/filter:v", "-filter_script:v"):
            proc = subprocess.run(
                [
                    ff,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    opt_flag,
                    str(script_path),
                    "-q:v",
                    "3",
                    str(tmp_out),
                ],
                capture_output=True,
                timeout=90,
            )
            if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
                tmp_out.replace(path)
                return True
        return False
    except Exception:
        return False
    finally:
        for p in (script_path, tmp_out):
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass


def load_sprites_meta(out_dir: Path) -> dict[str, Any]:
    meta_path = out_dir / "sprites_meta.json"
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def fetch_sprites(
    bvid: str,
    cid: int,
    out_dir: Path,
    client: BiliClient,
    max_sheets: int = 6,
    duration: int = 0,
    annotate_timestamps: bool = True,
) -> tuple[list[Path], int | None, tuple[int, int]]:
    """Download Bilibili progress-bar sprite contact sheets (login-free)
    and optionally burn exact per-cell mm:ss timestamps onto each cell."""
    resp = client.get_json(
        f"{API_BASE}/x/player/videoshot",
        params={
            "bvid": bvid,
            "cid": cid,
            "index": 1,
            "ptoken": "",
            "md5": "",
            "type": "json2",
        },
    )
    dt = resp.get("data") or {}
    imgs = dt.get("image") or []
    x_len = int(dt.get("img_x_len") or 10)
    y_len = int(dt.get("img_y_len") or 10)
    x_size = int(dt.get("img_x_size") or 0)
    y_size = int(dt.get("img_y_size") or 0)
    raw_index = dt.get("index") or []

    saved: list[Path] = []
    for i, url in enumerate(imgs[:max_sheets], 1):
        full_url = ("https:" + url) if url.startswith("//") else url
        try:
            raw = client.get_bytes(full_url, timeout=30)
            dst = out_dir / f"sprite_{i}.jpg"
            dst.write_bytes(raw)
            saved.append(dst)
        except Exception:
            continue

    total_cells = count_sprite_cells(saved, x_len, y_len) if saved else None
    cell_timestamps = normalize_sprite_index(
        raw_index, total_cells=total_cells, duration=duration
    )
    if total_cells is None and cell_timestamps:
        total_cells = len(cell_timestamps)

    annotated = False
    if annotate_timestamps and saved and cell_timestamps:
        per_sheet = x_len * y_len
        ok_all = True
        for idx, sp_path in enumerate(saved):
            ok_sheet = annotate_sprite_sheet(
                sp_path,
                x_len=x_len,
                y_len=y_len,
                cell_timestamps=cell_timestamps,
                sheet_offset=idx * per_sheet,
                fallback_cell_size=(x_size, y_size),
            )
            ok_all = ok_all and ok_sheet
        annotated = ok_all

    if saved:
        meta_payload = {
            "grid": [x_len, y_len],
            "active_cells": total_cells,
            "timestamps_annotated": annotated,
            "index_source": "bilibili_api" if raw_index else "interpolated",
            "cell_timestamps": cell_timestamps,
        }
        try:
            (out_dir / "sprites_meta.json").write_text(
                json.dumps(meta_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    return saved, total_cells, (x_len, y_len)


def fetch_danmaku(
    cid: int, out_dir: Path, client: BiliClient, cap: int = 3000
) -> tuple[Path | None, int]:
    """Fetch login-free danmaku XML (supports raw deflate and gzip/zlib)."""
    try:
        body = client.get_bytes(f"{API_BASE}/x/v1/dm/list.so", params={"oid": cid})
    except Exception:
        return None, 0

    xml_bytes = body
    for wbits in (-zlib.MAX_WBITS, zlib.MAX_WBITS | 32, zlib.MAX_WBITS):
        try:
            xml_bytes = zlib.decompress(body, wbits)
            break
        except zlib.error:
            continue

    raw_items = re.findall(rb"<d[^>]*>([^<]+)</d>", xml_bytes)[:cap]
    lines = [
        html.unescape(x.decode("utf-8", errors="replace")).strip()
        for x in raw_items
    ]
    lines = [ln for ln in lines if ln]
    dst = out_dir / "danmaku.txt"
    dst.write_text("\n".join(lines), encoding="utf-8")
    return dst, len(lines)


def _parse_subtitle_segments(path: Path) -> list[tuple[int, str]]:
    segs: list[tuple[int, str]] = []
    start: int | None = None
    buf: list[str] = []
    is_vtt = path.suffix.lower() == ".vtt"

    with path.open("r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if is_vtt and line.upper() == "WEBVTT":
                continue
            m = _SRT_TS_RE.search(line)
            if m:
                if buf and start is not None:
                    segs.append((start, " ".join(buf).strip()))
                g = m.groups()
                start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2])
                buf = []
                continue
            if is_vtt:
                mv = _VTT_TS_RE.search(line)
                if mv:
                    if buf and start is not None:
                        segs.append((start, " ".join(buf).strip()))
                    g = mv.groups()
                    h = int(g[0] or 0)
                    start = h * 3600 + int(g[1]) * 60 + int(g[2])
                    buf = []
                    continue
            if line and not line.isdigit() and start is not None:
                clean = re.sub(r"<[^>]+>", "", line).strip()
                if clean:
                    buf.append(clean)

    if buf and start is not None:
        segs.append((start, " ".join(buf).strip()))
    return segs


def compact_srt(path: Path, seg_sec: int = 60) -> str:
    """Fold SRT/VTT lines into one line per `seg_sec` bucket with [mm:ss] prefix."""
    segs = _parse_subtitle_segments(path)
    buckets: list[tuple[int, str]] = []
    cur_key: int | None = None
    cur_parts: list[str] = []
    last_text = ""

    for sec, text in segs:
        if text == last_text:
            continue
        last_text = text
        key = sec // seg_sec
        if key != cur_key and cur_parts and cur_key is not None:
            buckets.append((cur_key, " ".join(cur_parts)))
            cur_parts = []
        cur_key = key
        cur_parts.append(text)

    if cur_parts and cur_key is not None:
        buckets.append((cur_key, " ".join(cur_parts)))

    return "\n".join(f"[{fmt_ts(k * seg_sec)}] {t}" for k, t in buckets)
