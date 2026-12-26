"""Gemini Omni requests, with a fake client: no key, no network, no ffmpeg."""
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from dramaforge.providers import gemini
from dramaforge.providers.base import AccountError, ProviderError, VideoRequest

URI = "https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media"


class FakeClient:
    def __init__(self, video=None, error=None, states=("PROCESSING", "ACTIVE")):
        self.sent, self.states, self.asked, self.downloaded = None, list(states), [], None
        self.files = NS(upload=lambda file: NS(uri=f"up://{Path(file).name}", mime_type="image/png", state="ACTIVE"),
                        get=self._get, download=self._download)
        self.interactions = NS(create=self._create)
        self.video, self.error = video or NS(data=None, uri=URI), error

    def _create(self, **kw):
        self.sent = kw
        if self.error:
            raise self.error
        return NS(id="i1", output_video=self.video)

    def _get(self, name):
        self.asked.append(name)
        return NS(state=self.states.pop(0) if len(self.states) > 1 else self.states[0])

    def _download(self, file, destination):
        self.downloaded = file
        Path(destination).write_bytes(b"clip")


class GeminiOmniTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "t01.mp4"

    def run_it(self, client, **kw):
        req = VideoRequest(1, "S01", "a prompt", kw.pop("seconds", 5.0), **kw)
        with mock.patch.object(gemini, "_client", lambda: client), mock.patch.object(gemini, "POLL_SECONDS", 0):
            return gemini.GeminiOmniVideo().generate(req, self.out)

    def test_references_request_and_uri_download(self):
        c = FakeClient()
        res = self.run_it(c, kind="ref2v", resolution="360p", ref_images=["a.png", "s.png"],
                          ref_labels=["阿哲", "the store"])
        self.assertEqual(c.sent["response_format"], {"type": "video", "aspect_ratio": "9:16", "resolution": "360p",
                                                     "duration": "5s", "delivery": "uri"})
        self.assertEqual(c.sent["generation_config"], {"video_config": {"task": "reference_to_video"}})
        self.assertEqual([p.get("uri") for p in c.sent["input"]], ["up://a.png", "up://s.png", None])
        self.assertNotIn("role", c.sent["input"][0])
        self.assertIn("image 1 is 阿哲; image 2 is the store", c.sent["input"][-1]["text"])
        self.assertEqual((c.asked, c.downloaded), (["files/abc123"] * 2, URI))
        self.assertEqual(self.out.read_bytes(), b"clip")
        self.assertAlmostEqual(res.cost_usd, 0.116)

    def test_first_frame_goes_alone_and_two_frames_keep_their_order(self):
        c = FakeClient(NS(data=base64.b64encode(b"inline").decode(), uri=None))
        res = self.run_it(c, kind="i2v", first_frame="f.png", ref_images=["a.png"], ref_labels=["阿哲"])
        self.assertEqual(res.sent_refs, ["f.png"])
        self.assertEqual(c.sent["generation_config"], {"video_config": {"task": "image_to_video"}})
        self.assertEqual(self.out.read_bytes(), b"inline")
        c = FakeClient()
        self.run_it(c, kind="frames2v", first_frame="f.png", last_frame="l.png")
        self.assertEqual([p.get("uri") for p in c.sent["input"]], ["up://f.png", "up://l.png", None])
        self.assertNotIn("generation_config", c.sent)

    def test_errors_are_provider_errors(self):
        refused = RuntimeError("no balance")
        refused.status_code = 429
        with self.assertRaises(AccountError):
            self.run_it(FakeClient(error=refused))
        with self.assertRaises(ProviderError) as e:
            self.run_it(FakeClient(error=TimeoutError("lost")))
        self.assertNotIsInstance(e.exception, AccountError)
        with self.assertRaisesRegex(ProviderError, "i1"):
            self.run_it(FakeClient(states=["FAILED"]))
        with self.assertRaises(ProviderError):
            self.run_it(FakeClient(), kind="frames2v", seconds=12.0)


if __name__ == "__main__":
    unittest.main()
