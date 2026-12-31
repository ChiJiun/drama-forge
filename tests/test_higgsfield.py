"""Offline unit tests for the Open Higgsfield API video provider."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from dramaforge.providers import VIDEO_PROVIDERS, video_provider, workflow_family
from dramaforge.providers.base import AccountError, ChargedError, ProviderError, VideoRequest, sent_path
from dramaforge.providers.higgsfield import DEFAULT_BASE_URL, MODELS, HiggsfieldVideo, build_call


class HiggsfieldProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="df_hf_"))

    def test_registry_and_workflow_family(self):
        fam = workflow_family("higgsfield")
        self.assertEqual(fam, list(MODELS))
        for name in MODELS:
            self.assertIn(name, VIDEO_PROVIDERS)
            p = video_provider(name, self.tmp)
            self.assertIsInstance(p, HiggsfieldVideo)
            self.assertEqual(p.name, name)

    def test_available_reads_hf_key_and_hf_credentials(self):
        p = HiggsfieldVideo("higgsfield-happy-wan")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(p.available())
        with mock.patch.dict(os.environ, {"HF_KEY": "id:secret"}, clear=True):
            self.assertTrue(p.available())
        with mock.patch.dict(os.environ, {"HF_CREDENTIALS": "id:secret"}, clear=True):
            self.assertTrue(p.available())

    def test_build_call_t2v_i2v_and_ref2v(self):
        img = self.tmp / "frame.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        # t2v
        req = VideoRequest(episode=1, shot_id="S01", prompt="rainy alley", seconds=5.0, resolution="720p")
        ep, body = build_call(MODELS["higgsfield-happy-wan"], req)
        self.assertEqual(ep, "alibaba/happy-wan/text-to-video")
        self.assertEqual(body["duration"], 5)
        self.assertEqual(body["aspect_ratio"], "9:16")
        self.assertTrue(body["generate_audio"])

        # i2v with local first_frame + hosted last_frame
        end_url = DEFAULT_BASE_URL + "/media/end.png"
        req_i2v = VideoRequest(
            episode=1, shot_id="S02", prompt="slow push in", seconds=4.0, resolution="720p",
            first_frame=str(img), last_frame=end_url,
        )
        ep2, body2 = build_call(MODELS["higgsfield-seedance-2.5"], req_i2v)
        self.assertEqual(ep2, "bytedance/seedance-2.5/image-to-video")
        self.assertTrue(body2["image_url"].startswith("data:image/png;base64,"))
        self.assertEqual(body2["end_image_url"], end_url)
        self.assertEqual(body2["aspect_ratio"], "9:16")

        # Kling 4.0 i2v omits aspect_ratio and generate_audio per API reference
        ep_k, body_k = build_call(MODELS["higgsfield-kling-4.0"], req_i2v)
        self.assertEqual(ep_k, "kling-video/v4.0/image-to-video")
        self.assertNotIn("aspect_ratio", body_k)
        self.assertNotIn("generate_audio", body_k)

        # ref2v
        req_ref = VideoRequest(
            episode=1, shot_id="S03", prompt="character turns", seconds=5.0, resolution="720p",
            ref_images=[str(img)], ref_labels=["Mei"],
        )
        ep_r, body_r = build_call(MODELS["higgsfield-seedance-2.5"], req_ref)
        self.assertEqual(ep_r, "bytedance/seedance-2.5/reference-to-video")
        self.assertIn("@Image1 is Mei", body_r["prompt"])
        self.assertEqual(len(body_r["image_urls"]), 1)

    def test_generate_submits_polls_and_downloads(self):
        out = self.tmp / "t01.mp4"
        p = HiggsfieldVideo("higgsfield-happy-wan")
        calls: list[tuple[str, dict | None]] = []
        status_url = f"{DEFAULT_BASE_URL}/requests/req-123/status"
        video_url = f"{DEFAULT_BASE_URL}/outputs/req-123.mp4"
        responses = iter([
            {"request_id": "req-123", "status": "queued", "status_url": status_url},
            {"request_id": "req-123", "status": "in_progress"},
            {"request_id": "req-123", "status": "completed", "video": {"url": video_url}},
        ])

        def fake_req(url, body=None):
            calls.append((url, body))
            return next(responses)

        with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True), \
             mock.patch.object(p, "_req", side_effect=fake_req), \
             mock.patch.object(p, "_download", return_value=b"MP4DATA"), \
             mock.patch("dramaforge.providers.higgsfield.time.sleep"):
            res = p.generate(VideoRequest(episode=1, shot_id="S01", prompt="city night", seconds=4.0, resolution="480p"), out)

        self.assertEqual(out.read_bytes(), b"MP4DATA")
        self.assertEqual(res.model, "alibaba/happy-wan/text-to-video")
        self.assertEqual(res.cost_usd, 0.2)
        self.assertEqual(res.raw["request_id"], "req-123")
        self.assertEqual(calls[0][0], f"{DEFAULT_BASE_URL}/alibaba/happy-wan/text-to-video")
        self.assertEqual(calls[1][0], status_url)
        self.assertTrue(sent_path(out).exists())  # generate.py removes sent_path after logging to ledger

    def test_failed_and_nsfw_unlink_sent_note_and_raise_provider_error(self):
        out = self.tmp / "t02.mp4"
        p = HiggsfieldVideo("higgsfield-happy-wan")
        status_url = f"{DEFAULT_BASE_URL}/requests/req-fail/status"
        responses = iter([
            {"request_id": "req-fail", "status": "queued", "status_url": status_url},
            {"request_id": "req-fail", "status": "nsfw", "error": "blocked"},
        ])
        with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True), \
             mock.patch.object(p, "_req", side_effect=lambda *a, **k: next(responses)), \
             mock.patch("dramaforge.providers.higgsfield.time.sleep"):
            with self.assertRaises(ProviderError):
                p.generate(VideoRequest(episode=1, shot_id="S02", prompt="x", seconds=4.0, resolution="480p"), out)
        self.assertFalse(sent_path(out).exists())

    def test_401_and_429_raise_account_error_without_charging(self):
        out = self.tmp / "t03.mp4"
        p = HiggsfieldVideo("higgsfield-happy-wan")
        for code in (401, 429):
            err = urllib.error.HTTPError(f"{DEFAULT_BASE_URL}/x", code, "err", {}, io.BytesIO(b"nope"))
            with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True), \
                 mock.patch.object(p, "_req", side_effect=err):
                with self.assertRaises(AccountError):
                    p.generate(VideoRequest(episode=1, shot_id="S03", prompt="x", seconds=4.0, resolution="480p"), out)
            self.assertFalse(sent_path(out).exists())

    def test_download_failure_raises_charged_error_and_keeps_sent_note(self):
        out = self.tmp / "t04.mp4"
        p = HiggsfieldVideo("higgsfield-happy-wan")
        status_url = f"{DEFAULT_BASE_URL}/requests/req-dl/status"
        responses = iter([
            {"request_id": "req-dl", "status": "queued", "status_url": status_url},
            {"request_id": "req-dl", "status": "completed", "video": {"url": f"{DEFAULT_BASE_URL}/outputs/v.mp4"}},
        ])
        with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True), \
             mock.patch.object(p, "_req", side_effect=lambda *a, **k: next(responses)), \
             mock.patch.object(p, "_download", side_effect=OSError("connection reset")):
            with self.assertRaises(ChargedError):
                p.generate(VideoRequest(episode=1, shot_id="S04", prompt="x", seconds=4.0, resolution="480p"), out)
        self.assertTrue(sent_path(out).exists())

    def test_req_rejects_traversal_and_foreign_host_and_creates_parent_dir(self):
        p = HiggsfieldVideo("higgsfield-happy-wan")
        with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True):
            for bad_url in (
                DEFAULT_BASE_URL.replace("higgsfield.ai", "invalid.local") + "/requests/1/status",
                f"{DEFAULT_BASE_URL}/requests/../admin",
                DEFAULT_BASE_URL.replace("https://", "http://") + "/requests/1/status",
            ):
                with self.assertRaises(ProviderError):
                    p._req(bad_url)

        nested_out = self.tmp / "new_dir" / "sub" / "t05.mp4"
        status_url = f"{DEFAULT_BASE_URL}/requests/req-nested/status"
        responses = iter([
            {"request_id": "req-nested", "status": "completed", "status_url": status_url},
            {"request_id": "req-nested", "status": "completed", "video": {"url": f"{DEFAULT_BASE_URL}/outputs/v.mp4"}},
        ])
        with mock.patch.dict(os.environ, {"HF_KEY": "kid:ksec"}, clear=True), \
             mock.patch.object(p, "_req", side_effect=lambda *a, **k: next(responses)), \
             mock.patch.object(p, "_download", return_value=b"fake-mp4"):
            res = p.generate(VideoRequest(episode=1, shot_id="S05", prompt="x", seconds=4.0, resolution="480p"), nested_out)
        self.assertTrue(res.path.exists())


if __name__ == "__main__":
    unittest.main()
