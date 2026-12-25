"""Pluggable ASR (Speech-to-Text) adapter layer.

Built-in backends:
  - whisper_cpp    : Any whisper.cpp CLI executable + ggml-*.bin model
                     (e.g., PotPlayer's bundled CUDA/Vulkan/CPU main.exe)
  - faster_whisper : Python `faster-whisper` library
  - openai_whisper : OpenAI `whisper` CLI
  - openai_api     : Any OpenAI-compatible /v1/audio/transcriptions HTTP API
                     (OpenAI, Groq, SiliconFlow, local whisper-server, etc.)
  - custom_cmd     : Generic shell command template for any future model
                     (FunASR, SenseVoice, Paraformer, WhisperX, etc.)

Third-party extensions can call `register_backend(name, cls)` at import time.
"""

from __future__ import annotations

import glob
import os
import shlex
import shutil
import subprocess
import urllib.request
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from .bilibili import BiliClient, DEFAULT_HEADERS, fetch_playurl_streams, fmt_srt_ts, video_page_url
from .config import find_ffmpeg, find_ytdlp, get_env


class ASRBackend(ABC):
    name: str = "base"

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options: dict[str, Any] = dict(options or {})

    @abstractmethod
    def is_available(self) -> tuple[bool, str]:
        """Return (ok, human_readable_status)."""

    @abstractmethod
    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        """Transcribe 16kHz mono WAV and return path to generated .srt file."""


class WhisperCppBackend(ASRBackend):
    name = "whisper_cpp"

    def _exe(self) -> str:
        exe = (self.options.get("executable") or "").strip()
        if exe:
            return exe
        for cand in ("whisper-cli", "whisper-cpp", "main"):
            hit = shutil.which(cand)
            if hit:
                return hit
        return ""

    def _model(self) -> str:
        return (self.options.get("model") or "").strip()

    def is_available(self) -> tuple[bool, str]:
        exe = self._exe()
        model = self._model()
        if not exe:
            return False, "whisper_cpp executable not configured or not on PATH"
        if not Path(exe).is_file() and not shutil.which(exe):
            return False, f"whisper_cpp executable not found: {exe}"
        if not model:
            return False, "whisper_cpp model path not configured"
        if not Path(model).is_file():
            return False, f"whisper_cpp model file not found: {model}"
        return True, f"exe={exe} | model={Path(model).name}"

    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        ok, detail = self.is_available()
        if not ok:
            raise RuntimeError(detail)

        prefix = out_dir / "asr_whisper_cpp"
        cmd = [
            self._exe(),
            "-m",
            self._model(),
            "-f",
            str(audio_wav),
            "-l",
            language or "auto",
            "-osrt",
            "-of",
            str(prefix),
        ]
        threads = self.options.get("threads")
        if threads:
            cmd += ["-t", str(int(threads))]
        if prompt:
            cmd += ["--prompt", prompt]
        vad_model = (self.options.get("vad_model") or "").strip()
        if vad_model and Path(vad_model).is_file():
            cmd += ["--vad", "-vm", vad_model]
        for arg in self.options.get("extra_args") or []:
            cmd.append(str(arg))

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
        )
        srt_path = Path(f"{prefix}.srt")
        if proc.returncode != 0 or not srt_path.is_file():
            err = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(
                f"whisper_cpp failed (exit={proc.returncode}): {err}"
            )
        return srt_path


class FasterWhisperBackend(ASRBackend):
    name = "faster_whisper"

    def is_available(self) -> tuple[bool, str]:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False, "Python package 'faster-whisper' is not installed"
        model = self.options.get("model", "large-v3-turbo")
        device = self.options.get("device", "auto")
        return True, f"faster-whisper model={model} device={device}"

    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        from faster_whisper import WhisperModel  # type: ignore

        model_name = self.options.get("model", "large-v3-turbo")
        device = self.options.get("device", "auto")
        compute_type = self.options.get("compute_type", "auto")
        model = WhisperModel(model_name, device=device, compute_type=compute_type)
        lang_arg = None if not language or language == "auto" else language
        segments, _info = model.transcribe(
            str(audio_wav),
            language=lang_arg,
            initial_prompt=prompt or None,
            vad_filter=True,
        )
        lines: list[str] = []
        for idx, seg in enumerate(segments, 1):
            text = (seg.text or "").strip()
            if not text:
                continue
            lines.append(str(idx))
            lines.append(f"{fmt_srt_ts(seg.start)} --> {fmt_srt_ts(seg.end)}")
            lines.append(text)
            lines.append("")
        srt_path = out_dir / "asr_faster_whisper.srt"
        srt_path.write_text("\n".join(lines), encoding="utf-8")
        return srt_path


class OpenAIWhisperBackend(ASRBackend):
    name = "openai_whisper"

    def _exe(self) -> str:
        return (self.options.get("executable") or "whisper").strip()

    def is_available(self) -> tuple[bool, str]:
        exe = self._exe()
        if not Path(exe).is_file() and not shutil.which(exe):
            return False, f"openai_whisper CLI not found: {exe}"
        return True, f"exe={exe} | model={self.options.get('model', 'turbo')}"

    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        ok, detail = self.is_available()
        if not ok:
            raise RuntimeError(detail)

        cmd = [
            self._exe(),
            str(audio_wav),
            "--model",
            str(self.options.get("model", "turbo")),
            "--output_format",
            "srt",
            "--output_dir",
            str(out_dir),
        ]
        if language and language != "auto":
            cmd += ["--language", language]
        if prompt:
            cmd += ["--initial_prompt", prompt]
        for arg in self.options.get("extra_args") or []:
            cmd.append(str(arg))

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
        )
        generated = out_dir / f"{audio_wav.stem}.srt"
        if proc.returncode != 0 or not generated.is_file():
            err = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"openai_whisper failed (exit={proc.returncode}): {err}")
        dst = out_dir / "asr_openai_whisper.srt"
        generated.replace(dst)
        return dst


class OpenAIAPIBackend(ASRBackend):
    name = "openai_api"

    def _api_key(self) -> str:
        direct = (self.options.get("api_key") or "").strip()
        if direct:
            return direct
        env_name = (self.options.get("api_key_env") or "OPENAI_API_KEY").strip()
        return get_env(env_name)

    def is_available(self) -> tuple[bool, str]:
        base = (self.options.get("base_url") or "").strip()
        if not base:
            return False, "openai_api base_url not configured"
        key = self._api_key()
        is_local = any(h in base for h in ("127.0.0.1", "localhost"))
        if not key and not is_local:
            env_name = self.options.get("api_key_env") or "OPENAI_API_KEY"
            return False, f"openai_api key missing (set api_key or env {env_name})"
        return True, f"endpoint={base} | model={self.options.get('model', 'whisper-1')}"

    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        ok, detail = self.is_available()
        if not ok:
            raise RuntimeError(detail)

        base = self.options["base_url"].rstrip("/")
        url = (
            base
            if base.endswith("/audio/transcriptions")
            else f"{base}/audio/transcriptions"
        )
        boundary = f"----BiliWatchBoundary{uuid.uuid4().hex}"
        fields: list[tuple[str, str]] = [
            ("model", str(self.options.get("model", "whisper-1"))),
            ("response_format", "srt"),
        ]
        if language and language != "auto":
            fields.append(("language", language))
        if prompt:
            fields.append(("prompt", prompt))

        body = bytearray()
        for name, val in fields:
            body.extend(f"--{boundary}\r\n".encode())
            body.extend(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
            )
            body.extend(val.encode("utf-8"))
            body.extend(b"\r\n")

        body.extend(f"--{boundary}\r\n".encode())
        body.extend(
            f'Content-Disposition: form-data; name="file"; filename="{audio_wav.name}"\r\n'.encode()
        )
        body.extend(b"Content-Type: audio/wav\r\n\r\n")
        body.extend(audio_wav.read_bytes())
        body.extend(f"\r\n--{boundary}--\r\n".encode())

        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        req = urllib.request.Request(
            url, data=bytes(body), headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            text = resp.read().decode("utf-8", errors="replace")

        dst = out_dir / "asr_openai_api.srt"
        if "-->" not in text:
            text = f"1\n00:00:00,000 --> 00:00:01,000\n{text.strip()}\n"
        dst.write_text(text, encoding="utf-8")
        return dst


class CustomCmdBackend(ASRBackend):
    """Generic command-template adapter for any external ASR model/CLI.

    Supported placeholders in `command`:
      {audio}, {audio_wav}, {out_dir}, {out_prefix}, {srt}, {language}, {prompt}
    `output_mode`:
      - "srt_file" (default): expects the command to create `{srt}`
      - "stdout": captures stdout as SRT (or wraps plain text into SRT)
    """

    name = "custom_cmd"

    def is_available(self) -> tuple[bool, str]:
        tpl = self.options.get("command")
        if isinstance(tpl, list):
            if not tpl:
                return False, "custom_cmd command list is empty"
            return True, f"template={' '.join(str(x) for x in tpl)[:60]}"
        tpl_str = str(tpl or "").strip()
        if not tpl_str:
            return False, "custom_cmd command template is empty"
        return True, f"template={tpl_str[:60]}"

    def transcribe(
        self,
        audio_wav: Path,
        out_dir: Path,
        language: str = "auto",
        prompt: str = "",
    ) -> Path:
        ok, detail = self.is_available()
        if not ok:
            raise RuntimeError(detail)

        prefix = out_dir / "asr_custom"
        srt_path = out_dir / "asr_custom.srt"
        mapping = {
            "audio": str(audio_wav),
            "audio_wav": str(audio_wav),
            "out_dir": str(out_dir),
            "out_prefix": str(prefix),
            "srt": str(srt_path),
            "language": language or "auto",
            "prompt": prompt or "",
        }
        tpl = self.options["command"]
        use_shell = bool(self.options.get("shell", False))
        if isinstance(tpl, list):
            cmd = [str(tok).format(**mapping) for tok in tpl]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1800,
            )
        elif use_shell:
            rendered = str(tpl).format(**mapping)
            proc = subprocess.run(
                rendered,
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1800,
            )
        else:
            raw_tokens = shlex.split(str(tpl), posix=(os.name != "nt"))
            cleaned_tokens = [
                t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t
                for t in raw_tokens
            ]
            cmd = [tok.format(**mapping) for tok in cleaned_tokens]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1800,
            )

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"custom_cmd failed (exit={proc.returncode}): {err}")

        mode = (self.options.get("output_mode") or "srt_file").strip()
        if mode == "stdout" or not srt_path.is_file():
            out_text = (proc.stdout or "").strip()
            if not srt_path.is_file() and out_text:
                if "-->" not in out_text:
                    out_text = f"1\n00:00:00,000 --> 00:00:01,000\n{out_text}\n"
                srt_path.write_text(out_text, encoding="utf-8")

        if not srt_path.is_file():
            raise RuntimeError(f"custom_cmd succeeded but did not produce {srt_path}")
        return srt_path


BACKENDS: dict[str, type[ASRBackend]] = {
    "whisper_cpp": WhisperCppBackend,
    "faster_whisper": FasterWhisperBackend,
    "openai_whisper": OpenAIWhisperBackend,
    "openai_api": OpenAIAPIBackend,
    "custom_cmd": CustomCmdBackend,
}


def register_backend(name: str, cls: type[ASRBackend]) -> None:
    """Register a custom ASRBackend class for open-source/plugin extensibility."""
    BACKENDS[name] = cls


def create_backend(cfg: dict[str, Any], backend_name: str | None = None) -> ASRBackend:
    asr_cfg = cfg.get("asr") or {}
    name = (backend_name or asr_cfg.get("backend") or "whisper_cpp").strip()
    cls = BACKENDS.get(name)
    if cls is None:
        supported = ", ".join(sorted(BACKENDS))
        raise ValueError(f"Unknown ASR backend {name!r}. Supported: {supported}")
    opts = (asr_cfg.get("backends") or {}).get(name) or {}
    return cls(opts)


def _download_from_mirrors(
    urls: list[str], dst: Path, timeout: int = 60, chunk_size: int = 1024 * 1024
) -> bool:
    """Download a Bilibili DASH stream using bounded HTTP Range chunks.

    Bilibili CDN nodes often return HTTP 567 on full-file non-Range GETs,
    while bounded Range requests (matching browser DASH/MSE behavior) succeed.
    """
    for url in urls:
        try:
            total: int | None = None
            offset = 0
            with dst.open("wb") as f:
                while True:
                    end = (
                        min(offset + chunk_size - 1, total - 1)
                        if total is not None
                        else offset + chunk_size - 1
                    )
                    headers = dict(DEFAULT_HEADERS)
                    headers["Range"] = f"bytes={offset}-{end}"
                    req = urllib.request.Request(url, headers=headers, method="GET")
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        data = resp.read()
                        if not data:
                            break
                        f.write(data)
                        offset += len(data)
                        if total is None:
                            cr = resp.headers.get("Content-Range") or ""
                            if "/" in cr:
                                tail = cr.rsplit("/", 1)[-1].strip()
                                if tail.isdigit():
                                    total = int(tail)
                            elif resp.status == 200:
                                break
                        if total is not None and offset >= total:
                            break
            if dst.is_file() and dst.stat().st_size > 1024 and (total is None or offset >= total):
                return True
        except Exception:
            pass
        if dst.is_file():
            try:
                dst.unlink()
            except OSError:
                pass
    return False


def download_audio_to_wav(
    bvid: str,
    page_num: int,
    out_dir: Path,
    sessdata: str = "",
    cid: int | None = None,
) -> Path:
    """Download audio-only stream (playurl mirror failover -> yt-dlp fallback)
    and convert to 16kHz mono PCM WAV."""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("ffmpeg is required to convert audio to 16kHz WAV")

    stem = out_dir / "_tmp_audio"
    raw_audio: Path | None = None

    try:
        # Strategy 1: direct Bilibili playurl with automatic CDN mirror failover
        if cid:
            client = BiliClient(sessdata=sessdata, state_dir=out_dir.parent)
            info = fetch_playurl_streams(bvid, cid, client, max_height=480)
            audio_urls = info.get("audio_urls") or []
            if audio_urls:
                direct_dst = Path(f"{stem}.m4s")
                if _download_from_mirrors(audio_urls, direct_dst):
                    raw_audio = direct_dst

        # Strategy 2: fallback to yt-dlp
        if raw_audio is None:
            ytdlp = find_ytdlp()
            if not ytdlp:
                raise RuntimeError("Direct audio download failed and yt-dlp is not available")
            url = video_page_url(bvid, page_num)
            cmd = list(ytdlp) + [
                "--no-playlist",
                "--no-warnings",
                "--no-part",
                "--socket-timeout",
                "30",
                "-f",
                "bestaudio/worst",
                "-o",
                f"{stem}.%(ext)s",
            ]
            if sessdata:
                cmd += ["--add-headers", f"Cookie: SESSDATA={sessdata}"]
            cmd.append(url)
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
            )
            hits = [
                Path(p)
                for p in glob.glob(f"{stem}.*")
                if not p.endswith(".wav")
            ]
            if proc.returncode != 0 or not hits:
                err = (proc.stderr or proc.stdout or "").strip()[-400:]
                raise RuntimeError(f"Audio download failed: {err}")
            raw_audio = hits[0]

        wav_path = out_dir / "_tmp_audio_16k.wav"
        ff_proc = subprocess.run(
            [
                ff,
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_audio),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if ff_proc.returncode != 0 or not wav_path.is_file():
            raise RuntimeError(f"ffmpeg wav conversion failed: {ff_proc.stderr}")
        return wav_path
    finally:
        for leftover in glob.glob(f"{stem}.*"):
            if not leftover.endswith("_16k.wav"):
                try:
                    Path(leftover).unlink()
                except OSError:
                    pass
