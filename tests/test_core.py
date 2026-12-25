"""Unit tests for bili-watch core logic, WBI signing, ASR registry, and CLI."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from bili_watch.asr import ASRBackend, CustomCmdBackend, create_backend, register_backend
from bili_watch.bilibili import BiliClient, compact_srt, fmt_srt_ts, fmt_ts, parse_video_ref, sign_wbi_params
from bili_watch.config import load_config
from bili_watch.frames import parse_timestamp, parse_timestamps
from bili_watch.pipeline import check_environment


class TestBilibiliCore(unittest.TestCase):
    def test_wbi_sign_standard(self) -> None:
        key = "ea1db124af3c7062474693fa704f4ff8"
        params = {"bvid": "BV1xx411c7mD", "cid": 12345, "note": "a!b'c(d)e*f"}
        signed = sign_wbi_params(params, key, wts=1700000000)
        self.assertEqual(signed["wts"], "1700000000")
        self.assertEqual(signed["note"], "abcdef")
        expected_q = "bvid=BV1xx411c7mD&cid=12345&note=abcdef&wts=1700000000"
        expected_rid = hashlib.md5((expected_q + key).encode("utf-8")).hexdigest()
        self.assertEqual(signed["w_rid"], expected_rid)

    def test_parse_video_ref_bv_and_multipage(self) -> None:
        self.assertEqual(parse_video_ref("BV1GJ411x7h7"), ("BV1GJ411x7h7", 1))
        self.assertEqual(
            parse_video_ref("https://www.bilibili.com/video/BV1GJ411x7h7/?p=4&spm_id_from=333"),
            ("BV1GJ411x7h7", 4),
        )
        with self.assertRaises(ValueError):
            parse_video_ref("not-a-bilibili-video")

    def test_timestamps(self) -> None:
        self.assertAlmostEqual(parse_timestamp("95"), 95.0)
        self.assertAlmostEqual(parse_timestamp("01:35"), 95.0)
        self.assertAlmostEqual(parse_timestamp("1:02:05.5"), 3725.5)
        self.assertEqual(parse_timestamps("00:10, 01:00; 120"), [10.0, 60.0, 120.0])
        self.assertEqual(fmt_ts(95), "01:35")
        self.assertEqual(fmt_srt_ts(65.25), "00:01:05,250")

    def test_compact_srt(self) -> None:
        srt = (
            "1\n00:00:02,000 --> 00:00:05,000\n你好，欢迎来到本节课程。\n\n"
            "2\n00:00:10,000 --> 00:00:15,000\n你好，欢迎来到本节课程。\n\n"
            "3\n00:00:35,000 --> 00:00:40,000\n今天讲 <b>Whisper</b> 接入。\n\n"
            "4\n00:01:05,000 --> 00:01:12,000\n第二分钟进入代码演示。\n"
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.srt"
            p.write_text(srt, encoding="utf-8")
            out = compact_srt(p, seg_sec=60)
        lines = out.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "[00:00] 你好，欢迎来到本节课程。 今天讲 Whisper 接入。")
        self.assertEqual(lines[1], "[01:00] 第二分钟进入代码演示。")


class TestPluggableASR(unittest.TestCase):
    def test_custom_cmd_stdout_backend(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "dummy.wav"
            wav.write_bytes(b"RIFF")
            cmd = f'"{sys.executable}" -c "print(\'hello from custom asr\')"'
            backend = CustomCmdBackend({"command": cmd, "output_mode": "stdout"})
            ok, _ = backend.is_available()
            self.assertTrue(ok)
            srt = backend.transcribe(wav, Path(td))
            self.assertTrue(srt.is_file())
            self.assertIn("hello from custom asr", srt.read_text(encoding="utf-8"))

    def test_register_custom_backend(self) -> None:
        class DummyBackend(ASRBackend):
            name = "dummy_test"

            def is_available(self) -> tuple[bool, str]:
                return True, "dummy ready"

            def transcribe(
                self, audio_wav: Path, out_dir: Path, language: str = "auto", prompt: str = ""
            ) -> Path:
                dst = out_dir / "dummy.srt"
                dst.write_text("1\n00:00:00,000 --> 00:00:01,000\nok\n", encoding="utf-8")
                return dst

        register_backend("dummy_test", DummyBackend)
        cfg = load_config()
        b = create_backend(cfg, backend_name="dummy_test")
        self.assertEqual(b.is_available(), (True, "dummy ready"))

    def test_check_environment_never_leaks_cookie(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "cfg.json"
            cfg_file.write_text(
                json.dumps({"bilibili": {"sessdata": "SECRET_COOKIE_VALUE_12345"}}),
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            info = check_environment(cfg)
            self.assertTrue(info["cookie_configured"])
            dumped = json.dumps(info)
            self.assertNotIn("SECRET_COOKIE_VALUE_12345", dumped)

    def test_state_cache_never_persists_sessdata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            c = BiliClient(sessdata="TOP_SECRET_SESSDATA", state_dir=Path(td))
            c._buvid3 = "TEST-BUVID3-INFOC"
            c._wbi_key = "0123456789abcdef0123456789abcdef"
            c._wbi_date = "2099-01-01"
            c._save_state()
            state_file = Path(td) / "_session_state.json"
            self.assertTrue(state_file.is_file())
            raw = state_file.read_text(encoding="utf-8")
            self.assertIn("TEST-BUVID3-INFOC", raw)
            self.assertNotIn("TOP_SECRET_SESSDATA", raw)
            hdrs = c._headers()
            self.assertIn("buvid3=TEST-BUVID3-INFOC", hdrs["Cookie"])
            self.assertIn("SESSDATA=TOP_SECRET_SESSDATA", hdrs["Cookie"])


if __name__ == "__main__":
    unittest.main()
