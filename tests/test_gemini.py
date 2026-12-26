"""Gemini Omni requests, with a fake client: no key, no network, no ffmpeg."""
import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from dramaforge.providers import gemini
from dramaforge.generate import committed_cost, generate_episode
from dramaforge.ledger import Ledger
from dramaforge.next_step import next_steps
from dramaforge.project import Project
from dramaforge.providers.base import AccountError, ChargedError, ProviderError, VideoRequest
from dramaforge.script_import import import_script

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
URI = "https://generativelanguage.googleapis.com/v1beta/files/abc123:download?alt=media"


class FakeClient:
    def __init__(self, video=None, error=None, states=("PROCESSING", "ACTIVE")):
        self.sent, self.states, self.asked, self.downloaded = None, list(states), [], None
        self.creates = 0
        self.files = NS(upload=lambda file: NS(uri=f"up://{Path(file).name}", mime_type="image/png", state="ACTIVE"),
                        get=self._get, download=self._download)
        self.interactions = NS(create=self._create)
        self.video, self.error = video or NS(data=None, uri=URI), error

    def _create(self, **kw):
        self.sent = kw
        self.creates += 1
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
        self.clients = []

        def make(**kw):
            self.clients.append(kw)
            return client
        with mock.patch.object(gemini, "_client", make), mock.patch.object(gemini, "POLL_SECONDS", 0):
            return gemini.GeminiOmniVideo().generate(req, self.out)

    def test_references_request_and_uri_download(self):
        c = FakeClient()
        res = self.run_it(c, kind="ref2v", resolution="360p", ref_images=["a.png", "s.png"],
                          ref_labels=["阿哲", "the store"])
        self.assertEqual(self.clients, [{}, {"once": True}])  # the paid submit goes through the one that never resends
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
        with self.assertRaises(ChargedError):  # it may have been made
            self.run_it(FakeClient(error=TimeoutError("lost")))
        with self.assertRaisesRegex(ChargedError, "i1"):
            self.run_it(FakeClient(states=["FAILED"]))
        c = FakeClient()
        c.files.get = mock.Mock(side_effect=[ConnectionError("reset"), NS(state="ACTIVE")])
        self.run_it(c)  # asks again for a clip that is paid for
        self.assertEqual((c.creates, c.downloaded), (1, URI))
        c = FakeClient()
        c.files.upload = mock.Mock(side_effect=ConnectionError("offline"))
        with self.assertRaises(AccountError):  # nothing was sent, and the other shots would fail the same way
            self.run_it(c, kind="ref2v", ref_images=["a.png"], ref_labels=["阿哲"])
        bad = RuntimeError("bad prompt")
        bad.status_code = 400
        with self.assertRaises(ProviderError) as e:
            self.run_it(FakeClient(error=bad))
        self.assertNotIsInstance(e.exception, (AccountError, ChargedError))
        with self.assertRaises(ProviderError):
            self.run_it(FakeClient(), kind="frames2v", seconds=12.0)

    def test_download_is_tried_again_before_giving_up(self):
        c = FakeClient()
        good, tries = c.files.download, []

        def flaky(**kw):
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionError("reset")
            good(**kw)
        c.files.download = flaky
        self.run_it(c)
        self.assertEqual((len(tries), self.out.read_bytes()), (3, b"clip"))

    def test_a_run_killed_while_waiting_leaves_the_cost_on_record(self):
        c = FakeClient()
        good = c._get
        c.files.get = mock.Mock(side_effect=KeyboardInterrupt)
        p, gen = self.project(c, budget=0.15)
        with self.assertRaises(KeyboardInterrupt):
            gen()
        self.assertAlmostEqual(committed_cost(p), 0.0928)
        self.assertEqual((next_steps(p)[0].kind, next_steps(p)[0].command.split()[-1]), ("run", "S01"))
        c.files.get = good
        gen("S01")  # only writes it down
        self.assertEqual((c.creates, committed_cost(p)), (1, 0.0))
        self.assertAlmostEqual(Ledger(p.root).total_cost(), 0.0928)
        self.assertIn("i1", Ledger(p.root).entries()[-1]["extra"]["error"])
        self.assertNotIn("S01", next_steps(p)[0].command)  # a person decides about paying again
        with self.assertRaisesRegex(ProviderError, "budget"):
            gen()
        self.assertEqual(c.creates, 1)

    def test_nothing_is_on_record_when_nothing_was_sent(self):
        c = FakeClient()
        c.files.upload = mock.Mock(side_effect=KeyboardInterrupt)
        p, gen = self.project(c)
        with self.assertRaises(KeyboardInterrupt):
            gen()
        self.assertEqual((c.creates, committed_cost(p), list(p.root.rglob(".*.sent"))), (0, 0.0, []))

    def project(self, client, budget=None):
        """(project, gen) that make shots with the fake client."""
        root = Path(self.tmp.name) / "show"
        import_script(root, TEMPLATES / "script-example.md")
        p = Project.load(root)
        p.config.video_providers, p.config.budget_usd, p.config.confirm_storyboard = ["gemini-omni"], budget, False
        for item in [*p.bible.characters, *p.bible.locations]:
            for ref in item.ref_images:
                p.resolve(ref).write_bytes(b"x")
        for patch in (mock.patch.object(gemini, "_client", lambda **_: client), mock.patch.object(gemini, "POLL_SECONDS", 0),
                      mock.patch.object(gemini, "_sdk_installed", lambda: True),
                      mock.patch.dict("os.environ", {"GEMINI_API_KEY": "fake"}),
                      mock.patch("dramaforge.generate.require_ffmpeg")):
            patch.start()
            self.addCleanup(patch.stop)

        def gen(*shots):
            generate_episode(p, p.load_episode(1), resolution="360p", takes=1, only=list(shots) or None,
                             log=lambda *_: None)
        return p, gen

    def test_a_charge_without_a_clip_is_counted_and_stops_the_run(self):
        c = FakeClient(states=["ACTIVE"])
        c.files.download = mock.Mock(side_effect=ConnectionError("reset"))
        p, gen = self.project(c, budget=0.15)
        with self.assertRaises(ChargedError):
            gen()
        self.assertEqual(c.creates, 1)  # not one per shot
        self.assertAlmostEqual(Ledger(p.root).total_cost() + committed_cost(p), 0.0928)  # and only counted once
        step = next_steps(p)[0]  # only the text cards, which are free, may go on
        self.assertTrue(step.kind == "run" and step.command.endswith("--shots S07,S13"), step)
        with self.assertRaisesRegex(ProviderError, "budget"):
            gen()
        self.assertEqual(c.creates, 1)


if __name__ == "__main__":
    unittest.main()
