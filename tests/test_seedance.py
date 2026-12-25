"""Swapping the video model to Seedance: routing, request shape, cost guards, resume.

fal is faked at the HTTP layer; nothing here needs a key or spends money.
Tests that make a clip need ffmpeg, like test_pipeline.
"""
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from dramaforge.generate import BudgetExceeded, generate_episode
from dramaforge.next_step import next_steps
from dramaforge.project import Project
from dramaforge.providers import fal_seedance, video_provider
from dramaforge.providers.base import NotReady, ProviderError, VideoRequest
from dramaforge.providers.fal_seedance import VERSIONS, FalSeedanceVideo, build_call
from dramaforge.providers.mock import MockVideo
from dramaforge.router import choose

POC = Path(__file__).resolve().parents[1] / "examples" / "poc"
QUIET = lambda *_: None  # noqa: E731
Q = "https://queue.fal.run/bytedance/seedance-2.0/requests/r1"


class FakeFal:
    """Stands in for FalSeedanceVideo._req / _download."""

    def __init__(self, clip: bytes = b"clip"):
        self.clip = clip
        self.submits = []
        self.status = {"status": "COMPLETED"}
        self.result = {"video": {"url": "https://cdn/x.mp4"}, "seed": 7}
        self.download_error = None

    def req(self, url, body=None):
        if body is not None:
            self.submits.append((url, body))
            return {"request_id": "r1", "status_url": Q + "/status", "response_url": Q}
        answer = self.status if url.endswith("/status") else self.result
        if isinstance(answer, Exception):
            raise answer
        return answer

    def download(self, url):
        if self.download_error:
            raise self.download_error
        return self.clip

    def patch(self):
        return mock.patch.multiple(FalSeedanceVideo, _req=lambda s, u, b=None: self.req(u, b),
                                   _download=lambda s, u: self.download(u))


class SeedanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        shutil.copytree(POC, self.tmp / "poc")
        env = mock.patch.dict(os.environ, {"FAL_KEY": "test"})
        env.start()
        self.addCleanup(env.stop)
        self.p = Project.load(self.tmp / "poc")
        self.p.config.video_providers = ["seedance-fal"]
        for path in [r for c in self.p.bible.characters for r in c.ref_images] + \
                    [r for loc in self.p.bible.locations for r in loc.ref_images]:
            self.p.p(path).write_bytes(b"png")
        self.ep = self.p.load_episode(1)

    def req(self, **kw):
        return VideoRequest(episode=1, shot_id="S01", prompt="P", seconds=4, resolution="720p", **kw)

    def image(self, name):
        f = self.tmp / name
        f.write_bytes(b"png")
        return str(f)

    # ---- routing
    def test_every_version_is_registered_and_priced(self):
        for name in VERSIONS:
            prov = video_provider(name, self.p.root)
            self.assertEqual(prov.name, name)
            self.assertTrue(all(prov.caps.cost(4, r) for r in prov.caps.resolutions))

    def test_draft_resolution_moves_up_to_what_the_model_has(self):
        shot = self.ep.shots[0]
        c = choose(self.p, 1, shot, "360p")
        self.assertEqual((c.provider, c.resolution), ("seedance-fal", "480p"))
        self.assertAlmostEqual(c.est_cost, 0.145 * c.gen_seconds)
        self.p.config.video_providers = ["seedance-2.6-fal"]
        self.assertEqual(choose(self.p, 1, shot, "360p").resolution, "720p")
        self.p.config.video_providers = ["seedance-fast-fal"]  # never silently lower
        self.assertIsNone(choose(self.p, 1, shot, "1080p").provider)

    # ---- request shape
    def test_endpoint_follows_the_inputs(self):
        v = VERSIONS["seedance-2.5-fal"]
        a, b = self.image("a.png"), self.image("b.png")
        model, body = build_call(v, self.req())
        self.assertEqual(model, "bytedance/seedance-2.5/text-to-video")
        self.assertEqual(body["duration"], "4")
        model, body = build_call(v, self.req(ref_images=[a, b], ref_labels=["阿哲", "店"]))
        self.assertEqual(model, "bytedance/seedance-2.5/reference-to-video")
        self.assertEqual(len(body["image_urls"]), 2)
        self.assertIn("@Image1 is 阿哲; @Image2 is 店", body["prompt"])
        model, body = build_call(v, self.req(first_frame=a, last_frame=b, ref_images=[a]))
        self.assertEqual(model, "bytedance/seedance-2.5/image-to-video")
        self.assertIn("image_url", body)
        self.assertIn("end_image_url", body)
        self.assertNotIn("image_urls", body)

    def test_key_is_only_sent_to_fal(self):
        with self.assertRaises(ProviderError):
            FalSeedanceVideo()._req("https://queue.fal.run.evil.example/x")

    # ---- paid jobs are resumed, not bought twice
    def test_interrupted_job_is_resumed(self):
        fal, out = FakeFal(), self.tmp / "t01.mp4"
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            with self.assertRaises(NotReady):
                FalSeedanceVideo().generate(self.req(), out)
            fal.download_error = None
            res = FalSeedanceVideo().generate(self.req(), out)
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(out.read_bytes(), b"clip")
        self.assertAlmostEqual(res.cost_usd, 4 * 0.3034)
        self.assertEqual(list(self.tmp.glob(".*.fal-job")), [])

    def test_still_running_job_is_kept(self):
        fal = FakeFal()
        fal.status = {"status": "IN_PROGRESS"}
        with fal.patch(), mock.patch.object(fal_seedance, "WAIT_SECONDS", 0):
            for _ in range(2):
                with self.assertRaises(NotReady):
                    FalSeedanceVideo().generate(self.req(), self.tmp / "t01.mp4")
        self.assertEqual(len(fal.submits), 1)

    def test_changed_request_is_a_new_job(self):
        fal, out = FakeFal(), self.tmp / "t01.mp4"
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            for seconds in (4, 5):
                r = self.req()
                r.seconds = seconds
                with self.assertRaises(NotReady):
                    FalSeedanceVideo().generate(r, out)
        self.assertEqual(len(fal.submits), 2)

    def test_failed_job_is_dropped(self):
        blocked = urllib.error.HTTPError(Q, 422, "x", None, io.BytesIO(b"content policy"))
        for status, result in (({"status": "COMPLETED", "error": "boom"}, None),
                               ({"status": "COMPLETED"}, blocked)):
            fal = FakeFal()
            fal.status, fal.result = status, result
            with fal.patch(), self.assertRaises(ProviderError) as e:
                FalSeedanceVideo().generate(self.req(), self.tmp / "t01.mp4")
            self.assertNotIsInstance(e.exception, NotReady)
            self.assertEqual(list(self.tmp.glob(".*.fal-job")), [])

    # ---- spending guards
    def test_budget_stops_before_submit(self):
        fal = FakeFal()
        self.p.config.budget_usd = 0.1
        with fal.patch(), self.assertRaises(BudgetExceeded):
            generate_episode(self.p, self.ep, resolution="360p", takes=1, log=QUIET)
        self.assertEqual(fal.submits, [])

    def test_budget_with_unknown_price_stops(self):
        self.p.config.budget_usd = 100
        fal = FakeFal()
        with fal.patch(), mock.patch.dict(VERSIONS["seedance-fal"].usd_per_second, {"480p": None}), \
                self.assertRaisesRegex(BudgetExceeded, "no price"):
            generate_episode(self.p, self.ep, resolution="360p", takes=1, log=QUIET)
        self.assertEqual(fal.submits, [])

    def test_next_asks_before_paid_generation(self):
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("US$", step.what)
        self.assertIn("gen", step.command)
        with mock.patch.dict(os.environ, {"FAL_KEY": ""}):
            step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("not available", step.what)

    def test_leftover_flow_cards_do_not_block_after_switch(self):
        self.p.config.video_providers = ["flow"]
        generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], log=QUIET)
        self.assertEqual(next_steps(self.p)[0].kind, "browser")
        self.p.config.video_providers = ["seedance-fal"]
        self.assertIn("approve paid generation", next_steps(self.p)[0].what)
        self.ep.shots[0].provider = "flow"  # still pinned to Flow -> the card counts
        self.p.save_episode(self.ep)
        self.assertEqual(next_steps(self.p)[0].kind, "browser")

    def test_next_reports_selected_takes_missing_from_this_machine(self):
        self.ep.shots[0].selected_take = "takes/ep01/P01/t01.mp4"
        self.p.save_episode(self.ep)
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("P01 are not on this machine", step.what)

    # ---- whole path
    def test_generate_with_seedance_records_portable_paths(self):
        clip = self.tmp / "src.mp4"
        MockVideo().generate(VideoRequest(episode=1, shot_id="X", prompt="x", seconds=6), clip)
        fal = FakeFal(clip.read_bytes())
        with fal.patch():
            generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01", "P04", "P05"], log=QUIET)
        self.assertEqual(self.ep.shots[0].selected_take, "takes/ep01/P01/t01.mp4")
        self.assertTrue(fal.submits[0][0].endswith("/reference-to-video"))
        self.assertEqual(fal.submits[0][1]["resolution"], "480p")
        self.assertTrue(fal.submits[-1][0].endswith("/image-to-video"))  # P05 continues from P04
        row = json.loads((self.p.root / "log/ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(row["tool"], "seedance-fal")
        self.assertEqual(row["model"], "bytedance/seedance-2.0/reference-to-video")
        self.assertGreater(row["cost_usd"], 0)
        self.assertEqual(row["output"], "takes/ep01/P01/t01.mp4")


if __name__ == "__main__":
    unittest.main()
