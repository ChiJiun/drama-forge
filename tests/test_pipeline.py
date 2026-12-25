"""End-to-end test with the offline mock providers (needs ffmpeg with libass)."""
import shutil
import tempfile
import unittest
from pathlib import Path

from dramaforge.assemble import assemble_episode, check_spec
from dramaforge.audio import wrap_cjk
from dramaforge.generate import generate_episode
from dramaforge.ledger import Ledger
from dramaforge.project import Project
from dramaforge.router import choose
from dramaforge.schema import validate_episode

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(DEMO, self.tmp / "demo")
        self.p = Project.load(self.tmp / "demo")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_demo_validates(self):
        ep = self.p.load_episode(1)
        self.assertEqual(validate_episode(ep, self.p.bible, self.p.config.spec), [])

    def test_router_skips_unavailable_and_falls_back(self):
        self.p.config.video_providers = ["gemini-omni", "seedance-fal", "mock"]
        shot = self.p.load_episode(1).shots[0]
        c = choose(self.p, 1, shot, "720p")
        self.assertEqual(c.provider, "mock")  # no keys in CI -> falls through to mock
        self.assertTrue(any("not available" in r for r in c.reasons))

    def test_flow_handoff_writes_card_and_ingests(self):
        self.p.config.video_providers = ["flow"]
        ep = self.p.load_episode(1)
        ep.shots = ep.shots[:1]
        generate_episode(self.p, ep, resolution="720p", takes=1, log=lambda *_: None)
        cards = list((self.p.root / "handoff").glob("*.md"))
        self.assertEqual(len(cards), 1)
        self.assertIsNone(ep.shots[0].selected_take)
        # simulate the browser agent dropping the downloaded Flow clip in the inbox
        from dramaforge.providers.mock import MockVideo
        from dramaforge.providers.base import VideoRequest
        name = cards[0].stem
        MockVideo().generate(VideoRequest(episode=1, shot_id="S01", prompt="x", seconds=3,
                                          resolution="720p"), self.p.root / "handoff" / "inbox" / f"{name}.mp4")
        generate_episode(self.p, ep, resolution="720p", takes=1, log=lambda *_: None)
        self.assertIsNotNone(ep.shots[0].selected_take)

    def test_end_to_end_meets_contest_spec(self):
        ep = self.p.load_episode(1)
        generate_episode(self.p, ep, resolution="360p", takes=1, log=lambda *_: None)
        out = assemble_episode(self.p, ep, log=lambda *_: None)
        self.assertEqual(check_spec(out, self.p.config.spec), [])
        rows = Ledger(self.p.root).entries()
        self.assertTrue(all(r["sha256"] for r in rows if r["output"]))
        self.assertEqual(sum(1 for r in rows if r["kind"] == "video" and r["selected"]), len(ep.shots))

    def test_wrap_cjk(self):
        self.assertEqual(wrap_cjk("短句", 14), "短句")
        self.assertIn(r"\N", wrap_cjk("這是一個非常非常非常非常非常長的句子需要被換行", 14))


if __name__ == "__main__":
    unittest.main()
