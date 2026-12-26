"""Swapping the video model to Seedance: routing, request shape, cost guards, resume.

fal is faked at the HTTP layer; nothing here needs a key or spends money.
Tests that make a clip need ffmpeg, like test_pipeline.
"""
import contextlib
import io
import json
import os
import shutil
import socket
import ssl
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from dramaforge.cli import main
from dramaforge.generate import BudgetExceeded, _only_one_gen, generate_episode
from dramaforge.flow_batch import flow_status, ingest, load_cards, todo
from dramaforge.ledger import Ledger
from dramaforge.media import MediaError
from dramaforge.next_step import next_steps
from dramaforge.project import Project
from dramaforge.providers import fal_seedance, video_provider
from dramaforge.providers.base import AccountError, NotReady, ProviderError, VideoRequest, VideoResult
from dramaforge.providers.fal_seedance import VERSIONS, FalSeedanceVideo, build_call
from dramaforge.providers.gemini import GeminiOmniVideo
from dramaforge.providers.mock import MockVideo
from dramaforge.router import choose
from dramaforge.schema import SchemaError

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
        self.submit_error = None

    def req(self, url, body=None):
        if body is not None:
            self.submits.append((url, body))
            if self.submit_error:
                raise self.submit_error
            return {"request_id": f"r{len(self.submits)}-{id(self)}", "status_url": Q + "/status", "response_url": Q}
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

    def gen(self, *shots):
        generate_episode(self.p, self.ep, resolution="360p", takes=1, only=list(shots) or None, log=QUIET)

    def clip(self):
        f = self.tmp / "src.mp4"
        MockVideo().generate(VideoRequest(episode=1, shot_id="X", prompt="x", seconds=6), f)
        return f.read_bytes()

    @staticmethod
    def locked(suffix):
        real = Path.write_text

        def write(path, *a, **kw):
            if path.suffix == suffix:
                raise PermissionError("locked")
            return real(path, *a, **kw)
        return write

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
        self.assertEqual(body["aspect_ratio"], "auto")  # the only value 2.5/2.6 accept here
        self.assertEqual(build_call(VERSIONS["seedance-fal"], self.req(first_frame=a))[1]["aspect_ratio"], "9:16")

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
            fal.status = TimeoutError("offline")  # already on disk: no network needed
            FalSeedanceVideo().generate(self.req(), out)
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(out.read_bytes(), b"clip")
        self.assertAlmostEqual(res.cost_usd, 4 * 0.3034)
        self.assertEqual(len(list(self.tmp.glob(".*.fal-job"))), 1)  # closed by generate.py, once recorded

    def test_still_running_job_is_kept(self):
        fal = FakeFal()
        fal.status = {"status": "IN_PROGRESS"}
        with fal.patch(), mock.patch.object(fal_seedance, "WAIT_SECONDS", 0):
            for _ in range(2):
                with self.assertRaises(NotReady):
                    FalSeedanceVideo().generate(self.req(), self.tmp / "t01.mp4")
        self.assertEqual(len(fal.submits), 1)

    def test_unclear_submit_never_falls_through_to_another_paid_provider(self):
        self.p.config.video_providers = ["seedance-fal", "seedance-2.5-fal"]
        fal = FakeFal()
        fal.submit_error = TimeoutError("read")
        with fal.patch():
            with self.assertRaises(NotReady):
                self.gen("P01")
            for _ in range(2):  # later runs must not submit again either
                self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(next_steps(self.p)[0].kind, "human")

    def test_rejected_submit_stops_the_shot(self):
        self.p.config.video_providers = ["seedance-fal", "seedance-2.5-fal"]
        fal = FakeFal()
        fal.submit_error = urllib.error.HTTPError(Q, 422, "x", None, io.BytesIO(b"bad"))
        with fal.patch():
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(list(self.p.root.rglob(".*.fal-job")), [])
        self.p.config.budget_usd = 100
        step = next_steps(self.p)[0]  # the others go on by themselves, this one doesn't
        self.assertEqual(step.kind, "run")
        self.assertNotIn("P01", step.command)

    def test_no_balance_stops_everything_until_a_person_acts(self):
        fal = FakeFal()
        fal.submit_error = urllib.error.HTTPError(Q, 403, "x", None, io.BytesIO(b"Exhausted balance"))
        with fal.patch(), self.assertRaises(AccountError):
            self.gen()
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(list(self.p.root.rglob(".*.fal-job")), [])
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("Exhausted balance", step.what)
        self.p.config.video_providers = ["flow"]  # switching goes on at once
        self.assertEqual(next_steps(self.p)[0].kind, "run")

    def test_no_ffmpeg_means_no_spending(self):
        fal = FakeFal(self.clip())
        with fal.patch(), mock.patch("dramaforge.media.shutil.which", return_value=None):
            for _ in range(3):
                with self.assertRaises(MediaError):
                    self.gen("P01")
        self.assertEqual(fal.submits, [])

    def test_errors_after_the_download_never_buy_again(self):
        """Whatever breaks between saving the clip and closing the job, it is one submit, one ledger row."""
        breaks = [mock.patch("dramaforge.generate.review_take", side_effect=FileNotFoundError("ffprobe")),
                  mock.patch.object(Path, "write_text", autospec=True, side_effect=self.locked(".json")),
                  mock.patch.object(Ledger, "record", side_effect=PermissionError("locked")),
                  mock.patch.object(Project, "save_episode", side_effect=PermissionError("locked")),
                  mock.patch.object(Path, "unlink", side_effect=PermissionError("locked"))]
        for i, broken in enumerate(breaks):
            shot = self.ep.shots[i]
            shot.continue_from = None
            fal = FakeFal(self.clip())
            with self.subTest(i), fal.patch():
                with broken, self.assertRaises(OSError):
                    self.gen(shot.id)
                self.ep = self.p.load_episode(1)
                self.ep.shots[i].continue_from = None
                self.gen(shot.id)
                self.assertEqual(len(fal.submits), 1)
                self.assertEqual(self.p.load_episode(1).shots[i].selected_take, f"takes/ep01/{shot.id}/t01.mp4")
                self.assertEqual(sum(r["shot"] == shot.id for r in Ledger(self.p.root).entries()), 1)
                self.assertEqual(list(self.p.root.rglob(".*.fal-job")), [])

    def test_prompt_log_open_in_excel_does_not_stop_anything(self):
        fal = FakeFal(self.clip())
        with fal.patch(), mock.patch.object(Ledger, "_rewrite_csv", side_effect=PermissionError("locked")):
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertIsNotNone(self.ep.shots[0].selected_take)
        self.assertEqual(list(self.p.root.rglob(".*.fal-job")), [])

    def test_bad_paid_takes_are_not_retried_by_next(self):
        fal = FakeFal(b"not a video")
        with fal.patch():
            self.gen("P01")
            self.assertEqual(len(fal.submits), 1)  # damaged file: download again, don't buy again
            self.assertIn("no new charge", next_steps(self.p)[0].what)
            for _ in range(2):
                self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.ep.shots = self.ep.shots[:1]
        self.p.save_episode(self.ep)
        with mock.patch("dramaforge.next_step.validate_episode", return_value=[]):
            step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("already had a paid try", step.what)

    def test_collecting_that_keeps_failing_goes_to_a_human(self):
        fal = FakeFal()
        fal.status = urllib.error.HTTPError(Q, 500, "x", None, None)
        with fal.patch():
            self.gen("P01")
            self.assertEqual(next_steps(self.p)[0].kind, "run")
            for _ in range(2):
                self.gen("P01")
        self.assertEqual(next_steps(self.p)[0].kind, "human")
        self.assertEqual(len(fal.submits), 1)

    def test_strange_status_url_keeps_the_job(self):
        fal = FakeFal()
        with fal.patch():
            fal.status = NotReady("unexpected fal URL")
            self.gen("P01")
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)

    def test_upscaled_take_does_not_hide_the_open_job(self):
        d = self.p.takes_dir(1, "P01")
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.gen("P01")
            (d / "t01_1080p.json").write_text("{}", encoding="utf-8")
            fal.download_error = None
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)

    def test_collect_after_the_project_moved(self):
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.gen("P01")
            shutil.move(self.p.root, self.tmp / "elsewhere")
            self.p = Project.load(self.tmp / "elsewhere")
            self.p.config.video_providers = ["seedance-fal"]
            self.ep = self.p.load_episode(1)
            fal.download_error = None
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertIsNotNone(self.ep.shots[0].selected_take)

    def test_late_forced_job_respects_a_newer_pick(self):
        fal = FakeFal(self.clip())
        shot = self.ep.shots[0]
        with fal.patch():
            self.gen("P01")
            fal.download_error = TimeoutError("slow")
            generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], force=True, log=QUIET)
            self.assertNotIn("--force", next_steps(self.p)[0].command)
            job = next(self.p.root.rglob(".*.fal-job"))
            saved, fal.download_error = job.read_bytes(), None
            self.gen("P01")  # nothing changed since: the re-render replaces the pick
            self.assertTrue(shot.selected_take.endswith("t02.mp4"))
            job.write_bytes(saved)
            shot.selected_take, shot.trim_start = "takes/ep01/P01/t09.mp4", 0.4  # the user picked another one
            self.gen("P01")
        self.assertEqual((shot.selected_take, shot.trim_start), ("takes/ep01/P01/t09.mp4", 0.4))
        self.assertEqual(len(fal.submits), 2)

    def test_edits_made_while_generating_win(self):
        fal = FakeFal(self.clip())
        root = str(self.p.root)
        with fal.patch():
            self.gen("P01")
            shutil.copy(self.p.root / "takes/ep01/P01/t01.mp4", self.p.root / "takes/ep01/P01/t07.mp4")
            real = fal.download

            def download(url):  # someone else works on the project while P02 is being made
                if len(fal.submits) == 2:
                    main(["select", root, "-e", "1", "P01", "t07", "--trim", "0.3"])
                    main(["select", root, "-e", "1", "P02", "t07"])
                    other = self.p.load_episode(1)
                    other.shots[2].action = "NEW ACTION"
                    self.p.save_episode(other)
                return real(url)
            fal.download = download
            shutil.copy(self.p.root / "takes/ep01/P01/t01.mp4", self.p.takes_dir(1, "P02") / "t07.mp4")
            self.gen("P02", "P03")
        shots = self.p.load_episode(1).shots
        self.assertEqual((shots[0].selected_take, shots[0].trim_start), ("takes/ep01/P01/t07.mp4", 0.3))
        self.assertEqual(shots[1].selected_take, "takes/ep01/P02/t07.mp4")
        self.assertEqual(shots[2].action, "NEW ACTION")
        self.assertIn("NEW ACTION", fal.submits[2][1]["prompt"])
        self.assertIsNotNone(shots[2].selected_take)

    def test_shot_edited_while_it_is_generated_is_not_selected(self):
        fal = FakeFal(self.clip())

        def download(url):
            other = self.p.load_episode(1)
            other.shots[0].action = "NEW ACTION"
            self.p.save_episode(other)
            return fal.clip
        fal.download = download
        with fal.patch():
            self.gen("P01")
        self.assertIsNone(self.p.load_episode(1).shots[0].selected_take)
        self.assertEqual(self.p.load_episode(1).shots[0].action, "NEW ACTION")
        self.assertEqual(len(fal.submits), 1)

    def test_switching_workflow_stops_a_running_gen(self):
        fal = FakeFal(self.clip())

        def download(url):
            main(["workflow", str(self.p.root), "flow"])
            main(["workflow", str(self.p.root), "seedance"])
            return fal.clip
        fal.download = download
        with fal.patch():
            self.gen()
        self.assertEqual(len(fal.submits), 1)
        self.assertIsNotNone(self.ep.shots[0].selected_take)

    def test_settings_changed_in_one_episode_stop_the_next_ones(self):
        """`gen` without -e, changed during a middle shot or the last one of episode 1."""
        root = self.p.root
        main(["workflow", str(root), "seedance"])
        settings = (root / "project.json").read_bytes()

        def lower_budget():
            data = json.loads(settings)
            (root / "project.json").write_text(json.dumps({**data, "budget_usd": 0.01}), encoding="utf-8")

        def to_flow():
            main(["workflow", str(root), "flow"])
        clip = self.clip()
        for shots, change in ((2, lower_budget), (1, lower_budget), (2, to_flow), (1, to_flow)):
            with self.subTest(shots=shots, change=change.__name__):
                (root / "project.json").write_bytes(settings)
                shutil.rmtree(root / "takes")
                for n in (1, 2):
                    ep = Project.load(POC).load_episode(1)
                    ep.number, ep.shots = n, ep.shots[:shots]
                    self.p.save_episode(ep)
                fal = FakeFal(clip)

                def download(url, change=change):
                    change()
                    return clip
                fal.download = download
                out = io.StringIO()
                with fal.patch(), contextlib.redirect_stdout(out):
                    main(["gen", str(root)])
                self.assertEqual(len(fal.submits), 1)
                self.assertEqual(self.p.load_episode(1).shots[0].selected_take, "takes/ep01/P01/t01.mp4")
                self.assertEqual(out.getvalue().count("was changed while running"), 1)
                self.assertNotIn("ep02", out.getvalue())

    def test_settings_changed_after_loading_are_never_ignored(self):
        """What counts is the file the project was loaded from, not the one found when an episode starts."""
        fal = FakeFal(self.clip())
        main(["workflow", str(self.p.root), "seedance-2.5-fal"])
        with fal.patch():
            self.gen("P01")
        self.assertEqual(fal.submits, [])

    def gen_reviewed(self, takes, *reviews):
        """`gen` P01 where each review gives (issues, take the user picks meanwhile)."""
        self.ep.shots[0].selected_take = None
        self.p.save_episode(self.ep)
        shutil.rmtree(self.p.root / "takes")
        fal, left = FakeFal(), list(reviews)

        def review(path, shot):
            issues, pick = left.pop(0)
            if pick:
                main(["select", str(self.p.root), "-e", "1", "P01", pick])
            return issues, []
        with fal.patch(), mock.patch("dramaforge.generate.review_take", side_effect=review):
            generate_episode(self.p, self.ep, resolution="360p", takes=takes, only=["P01"], log=QUIET)
        return len(fal.submits), self.p.load_episode(1).shots[0].selected_take

    # ---- the project changes while `gen` works
    def reviewing(self, change, *results):
        """review_take that lets `change()` happen while the first take is looked at."""
        left, seen = list(results), []

        def review(path, shot):
            if not seen:
                change()
            seen.append(path)
            return left.pop(0) if left else ([], [])
        return mock.patch("dramaforge.generate.review_take", side_effect=review)

    def saved(self, change):
        ep = self.p.load_episode(1)
        change(ep)
        self.p.save_episode(ep)

    def test_pick_and_edits_made_during_the_review_win(self):
        fal = FakeFal(self.clip())
        (self.p.takes_dir(1, "P01") / "t07.mp4").write_bytes(fal.clip)

        def change():
            with contextlib.redirect_stdout(io.StringIO()):
                main(["select", str(self.p.root), "-e", "1", "P01", "t07", "--trim", "0.3"])
            self.saved(lambda ep: setattr(ep.shots[2], "action", "NEW ACTION"))
        with fal.patch(), self.reviewing(change):
            self.gen("P01")
        now = self.p.load_episode(1).shots
        self.assertEqual((now[0].selected_take, now[0].trim_start), ("takes/ep01/P01/t07.mp4", 0.3))
        self.assertEqual(now[2].action, "NEW ACTION")

    def test_edit_during_flow_filing_wins(self):
        self.p.config.video_providers = ["flow"]
        self.gen("P01")
        self.p.p("handoff", "inbox", "ep01_P01_t01.mp4").write_bytes(self.clip())
        with self.reviewing(lambda: self.saved(lambda ep: setattr(ep.shots[2], "action", "NEW ACTION"))):
            self.gen("P01")
        now = self.p.load_episode(1).shots
        self.assertEqual((now[0].selected_take, now[2].action), ("takes/ep01/P01/t01.mp4", "NEW ACTION"))

    def test_no_paid_retry_for_a_shot_that_was_taken_out(self):
        fal = FakeFal(self.clip())
        with fal.patch(), self.reviewing(lambda: self.saved(lambda ep: ep.shots.pop(0)), (["hard cut"], [])):
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertNotIn("P01", [s.id for s in self.p.load_episode(1).shots])

    def test_new_pick_of_the_shot_before_stops_and_unpicks_the_next(self):
        clip = self.clip()
        for name in ("t01.mp4", "t07.mp4"):
            (self.p.takes_dir(1, "P04") / name).write_bytes(clip)

        def pick(take):
            def change(ep):
                next(s for s in ep.shots if s.id == "P04").selected_take = f"takes/ep01/P04/{take}.mp4"
            self.saved(change)
        for results in ([(["hard cut"], [])], []):  # failed or good, the take goes on from an old frame
            fal = FakeFal(clip)
            pick("t01")
            self.ep = self.p.load_episode(1)
            with fal.patch(), self.reviewing(lambda: pick("t07"), *results):
                self.gen("P05")
            self.assertEqual(len(fal.submits), 1)
            self.assertIsNone(next(s for s in self.p.load_episode(1).shots if s.id == "P05").selected_take)

    def test_paid_clip_is_in_the_books_even_if_the_shot_list_breaks(self):
        """Gemini has no job to collect again, so nothing else would remember the cost."""
        clip, calls, path = self.clip(), [], self.p.episode_path(1)
        good = path.read_text(encoding="utf-8")

        def generate(_, req, out):
            calls.append(req)
            out.write_bytes(clip)
            path.write_text(good[:-20], encoding="utf-8")
            return VideoResult(path=out, model="m", seconds=req.seconds, cost_usd=1.0)
        self.p.config.video_providers = ["gemini-omni"]
        with mock.patch.multiple(GeminiOmniVideo, available=lambda _: True, generate=generate):
            with self.assertRaisesRegex(ProviderError, "can't read"):
                self.gen("P01")
            self.assertEqual(Ledger(self.p.root).total_cost(), 1.0)
            path.write_text(good, encoding="utf-8")
            self.assertTrue(self.p.p("takes", "ep01", "P01", "t01.json").exists())
            self.assertNotIn("P01", next_steps(self.p)[0].command)  # a person looks before it is bought again
        self.assertEqual(len(calls), 1)

    def test_paid_clip_is_in_the_books_even_if_it_cannot_be_reviewed(self):
        def generate(_, req, out):
            out.write_bytes(b"clip")
            return VideoResult(path=out, model="m", seconds=req.seconds, cost_usd=1.0)
        self.p.config.video_providers = ["gemini-omni"]
        with mock.patch.multiple(GeminiOmniVideo, available=lambda _: True, generate=generate), \
                mock.patch("dramaforge.generate.review_take", side_effect=OSError("disk")), self.assertRaises(OSError):
            self.gen("P01")
        self.assertEqual(Ledger(self.p.root).total_cost(), 1.0)
        self.assertIsNone(self.ep.shots[0].selected_take)

    def test_two_shots_with_one_name_stop_gen_and_lose_nothing(self):
        self.saved(lambda ep: setattr(ep.shots[1], "id", "P01"))
        before = self.p.episode_path(1).read_bytes()
        fal = FakeFal()
        with fal.patch(), self.assertRaisesRegex(ProviderError, "more than one shot called P01"):
            generate_episode(self.p, self.p.load_episode(1), resolution="360p", takes=1, log=QUIET)
        self.assertEqual((fal.submits, self.p.episode_path(1).read_bytes()), ([], before))

    def test_new_character_description_stops_a_running_gen(self):
        fal, bible = FakeFal(self.clip()), self.p.p("bible.json")
        with fal.patch(), self.reviewing(lambda: bible.write_bytes(bible.read_bytes() + b"\n")):
            self.gen("P01", "P02")
        self.assertEqual(len(fal.submits), 1)

    def test_one_failed_download_does_not_send_a_paid_shot_to_flow(self):
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.p.config.video_providers = ["flow"]
            self.gen("P01")  # a card from before the switch
            self.p.config.video_providers = ["seedance-fal"]
            self.gen("P01")
            self.p.config.video_providers = ["flow"]
            for _ in range(2):
                step = next_steps(self.p)[0]
                self.assertEqual((step.kind, step.command.split()[-1]), ("run", "P01"))
                self.assertEqual(todo(load_cards(self.p)), [])
                self.gen("P01")
            fal.download_error = None
            self.gen("P01")
        self.assertEqual(self.p.load_episode(1).shots[0].selected_take, "takes/ep01/P01/t02.mp4")
        self.assertEqual(len(fal.submits), 1)

    def test_a_forced_run_that_stops_says_what_is_left(self):
        fal, said = FakeFal(self.clip()), []
        refused = urllib.error.HTTPError(Q, 403, "no balance", {}, io.BytesIO(b""))
        real = fal.req

        def req(url, body=None):
            if body is not None and len(fal.submits) == 1:
                raise refused
            return real(url, body)
        fal.req = req
        with fal.patch(), self.assertRaises(AccountError):
            generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01", "P02", "P03"], force=True,
                             log=said.append)
        self.assertIn("`-e 1 --shots P02,P03`", said[-1])  # P01 is made and paid for

    def test_copied_episode_file_never_overwrites_the_first(self):
        shutil.copyfile(self.p.episode_path(1), self.p.episode_path(2))
        with self.assertRaisesRegex(SchemaError, "it must be 2"):
            self.p.load_episode(2)

    def test_paid_job_of_a_renamed_shot_is_mentioned(self):
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.gen("P01")
        self.saved(lambda ep: setattr(ep.shots[0], "id", "P01b"))
        self.assertIn("P01 left the shot list", next_steps(self.p)[0].what)

    def test_request_id_is_told_when_the_job_file_cannot_be_written(self):
        fal, real, calls = FakeFal(), fal_seedance.write_job, []

        def write(path, job):
            calls.append(1)
            if len(calls) == 2:
                raise PermissionError("locked")
            real(path, job)
        with fal.patch(), mock.patch.object(fal_seedance, "write_job", write), \
                self.assertRaisesRegex(ProviderError, "request r1-"):
            self.gen("P01")

    def test_pick_made_while_fit_works_is_kept(self):
        def fit(project, ep):
            self.saved(lambda ep: setattr(ep.shots[0], "selected_take", "takes/ep01/P01/t01.mp4"))
            old = ep.shots[1].duration
            ep.shots[1].duration = old + 1
            return [(ep.shots[1].id, old, old + 1)]
        before = self.ep.shots[1].duration
        with mock.patch("dramaforge.cli.fit_durations", fit), contextlib.redirect_stdout(io.StringIO()):
            main(["fit", str(self.p.root), "-e", "1", "--apply"])
        now = self.p.load_episode(1).shots
        self.assertEqual((now[0].selected_take, now[1].duration), ("takes/ep01/P01/t01.mp4", before + 1))

    def test_no_paid_retry_once_the_user_picked_a_take(self):
        self.assertEqual(self.p.config.auto_retry, 1)
        bad, none, t01, t02 = ["hard cut"], None, "takes/ep01/P01/t01.mp4", "takes/ep01/P01/t02.mp4"
        for takes, reviews, expect in (
                (1, [(bad, none), ([], none)], (2, t02)),  # nobody picked: retry
                (1, [(bad, "t01"), ([], none)], (1, t01)),
                # --takes 2: the second take was asked for, a retry on top of it was not
                (2, [(bad, "t01"), (bad, none), ([], none)], (2, t01)),
                (2, [([], none), (bad, "t02"), ([], none)], (2, t02)),
                (2, [([], none), (bad, none), ([], none)], (3, t01))):  # t01 is gen's own pick, not the user's
            with self.subTest(takes=takes, reviews=reviews):
                self.assertEqual(self.gen_reviewed(takes, *reviews), expect)

    def test_bad_certificate_means_nothing_was_sent(self):
        fal = FakeFal()
        fal.submit_error = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate"))
        with fal.patch(), self.assertRaises(AccountError):
            self.gen()
        self.assertEqual(len(fal.submits), 1)
        self.assertEqual(list(self.p.root.rglob(".*.fal-job")), [])
        self.assertIn("nothing was sent", next_steps(self.p)[0].what)

    def test_unclear_submit_stops_everything_at_the_first_shot(self):
        for error in (urllib.error.HTTPError(Q, 503, "x", None, io.BytesIO(b"")), TimeoutError("read"),
                      urllib.error.URLError(ssl.SSLError("bad record mac"))):
            shutil.rmtree(self.p.root / "takes")
            fal = FakeFal()
            fal.submit_error = error
            with self.subTest(error=error), fal.patch():
                with self.assertRaisesRegex(ProviderError, "may have been charged"):
                    self.gen()
                self.assertEqual(len(fal.submits), 1)
                self.assertEqual(len(list(self.p.root.rglob(".*.fal-job"))), 1)
                self.assertEqual(next_steps(self.p)[0].kind, "human")

    def test_offline_stops_everything_once(self):
        fal = FakeFal()
        fal.submit_error = urllib.error.URLError(socket.gaierror("no dns"))
        with fal.patch(), self.assertRaises(AccountError):
            self.gen()
        self.assertEqual(len(fal.submits), 1)
        self.assertIn("nothing was sent", next_steps(self.p)[0].what)

    # ---- the two workflows alternate
    def test_switching_back_and_forth_loses_nothing(self):
        main(["workflow", str(self.p.root), "seedance-2.5-fal"])
        self.assertEqual(Project.load(self.p.root).config.video_providers, ["seedance-2.5-fal", "flow"])
        main(["workflow", str(self.p.root), "flow"])
        main(["workflow", str(self.p.root), "seedance"])  # remembers the version
        self.p = Project.load(self.p.root)
        self.assertEqual(self.p.config.video_providers, ["seedance-2.5-fal", "flow"])
        self.assertEqual(self.p.config.title, Project.load(POC).config.title)

        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.gen("P01")  # paid job open, then switch to Flow
            main(["workflow", str(self.p.root), "flow"])
            self.p = Project.load(self.p.root)
            self.assertIn("no new charge", next_steps(self.p)[0].what)
            with mock.patch.dict(os.environ, {"FAL_KEY": ""}):  # can't collect now: Flow goes on
                self.assertEqual((next_steps(self.p)[0].kind, next_steps(self.p)[0].command.split()[1]), ("run", "gen"))
                self.gen("P01")
            self.assertTrue((self.p.root / "handoff/ep01_P01_t02.json").exists())
            fal.download_error = None
            self.gen("P01")
            self.assertEqual(self.ep.shots[0].selected_take, "takes/ep01/P01/t01.mp4")
            # a Flow clip downloaded before switching to Seedance is used, not bought again
            self.gen("P02")
            (self.p.root / "handoff/inbox/ep01_P02_t01.mp4").write_bytes(self.clip())
            main(["workflow", str(self.p.root), "seedance"])
            self.p = Project.load(self.p.root)
            step = next_steps(self.p)[0]
            self.assertEqual(step.kind, "run")
            self.assertTrue(step.command.endswith("--shots P02"), step.command)
            self.gen("P02")
        self.assertEqual(self.ep.shots[1].selected_take, "takes/ep01/P02/t01.mp4")
        self.assertEqual(len(fal.submits), 1)

    def test_flow_failure_never_turns_into_a_paid_call(self):
        self.p.config.video_providers = ["flow", "seedance-fal"]
        fal = FakeFal()
        with fal.patch(), mock.patch("dramaforge.providers.flow_handoff._copy_assets",
                                     side_effect=PermissionError("locked")):
            self.gen("P01")
        self.assertEqual(fal.submits, [])

    def test_new_flow_clip_of_a_picked_shot_can_be_filed(self):
        self.p.config.video_providers = ["flow"]
        self.ep.shots[0].selected_take = "takes/ep01/P01/t01.mp4"
        self.p.save_episode(self.ep)
        generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], force=True, log=QUIET)
        (self.p.root / "handoff/inbox/ep01_P01_t01.mp4").write_bytes(b"x")
        self.assertTrue(next_steps(self.p)[0].command.endswith("--shots P01"))

    def test_the_workflows_never_claim_the_same_take(self):
        """Flow card open, then a paid job that hangs, then back to Flow (and with the job deleted)."""
        for i, (first, delete) in enumerate((f, d) for f in ("flow", "seedance-fal") for d in (False, True)):
            shot = self.ep.shots[i]
            shot.continue_from = None
            other = "seedance-fal" if first == "flow" else "flow"
            fal = FakeFal(self.clip())
            fal.submit_error = TimeoutError("read")
            with self.subTest(first=first, delete=delete), fal.patch():
                for name in (first, other):
                    self.p.config.video_providers = [name]
                    with contextlib.suppress(NotReady):  # the hanging submit ends that run
                        self.gen(shot.id)
                if delete:
                    next(self.p.takes_dir(1, shot.id).glob(".*.fal-job")).unlink()
                card = next(c for c in todo(load_cards(self.p)) if shot.id in c["card"])
                (self.p.root / card["save_result_as"]).write_bytes(self.clip())
                self.p.config.video_providers = ["seedance-fal"]
                self.gen(shot.id)  # filed under either workflow, stuck job or not
                self.assertEqual(shot.selected_take, f"takes/ep01/{shot.id}/{card['card'][-3:]}.mp4")
                self.assertEqual(len(fal.submits), 1)

    def test_clip_of_a_card_no_longer_needed_is_not_given_to_another_shot(self):
        self.p.config.video_providers = ["flow"]
        self.gen("P01", "P02")
        fal = FakeFal(self.clip())
        self.p.config.video_providers = ["seedance-fal"]
        with fal.patch():
            self.gen("P01")
        self.assertEqual(self.ep.shots[0].selected_take, "takes/ep01/P01/t02.mp4")
        self.assertEqual([c["card"] for c in todo(load_cards(self.p))], ["ep01_P02_t01"])
        dl = self.tmp / "dl"
        dl.mkdir()
        (dl / "video.mp4").write_bytes(self.clip())
        r = ingest(self.p, dl)
        self.assertEqual(r.matched, [])
        self.assertIn("ep01_P01_t01", r.stopped)
        self.p.config.video_providers = ["flow"]
        self.assertIn("rename it", next_steps(self.p)[0].what)
        self.assertIn("檔名都要改成卡片名稱", flow_status(self.p)["batch"].read_text(encoding="utf-8"))
        (dl / "video.mp4").rename(dl / "ep01_P02_t01.mp4")
        self.assertEqual(len(ingest(self.p, dl).matched), 1)

    def test_several_flow_takes_end_and_keep_the_users_pick(self):
        self.p.config.video_providers = ["flow"]
        shot = self.ep.shots[0]
        gen = lambda: generate_episode(self.p, self.ep, resolution="360p", takes=2, only=["P01"], log=QUIET)  # noqa: E731
        gen()
        for n in (1, 2):
            (self.p.root / f"handoff/inbox/ep01_P01_t0{n}.mp4").write_bytes(self.clip())
            gen()
            if n == 1:
                self.assertEqual(len(todo(load_cards(self.p))), 1)  # the second take is still wanted
                shot.trim_start = 0.5
        self.assertEqual((shot.selected_take, shot.trim_start), ("takes/ep01/P01/t01.mp4", 0.5))
        self.assertEqual(todo(load_cards(self.p)), [])
        self.assertEqual(len(list(self.p.root.glob("handoff/ep01_P01_*.json"))), 2)

    def test_forced_flow_take_replaces_only_what_it_was_made_for(self):
        self.p.config.video_providers = ["flow"]
        shot = self.ep.shots[0]
        for pick, expect in (("takes/ep01/P01/t08.mp4", "t01"), ("takes/ep01/P01/t09.mp4", "t09")):
            shot.selected_take = "takes/ep01/P01/t08.mp4"
            self.p.save_episode(self.ep)
            generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], force=True, log=QUIET)
            card = todo(load_cards(self.p))[0]
            shot.selected_take = pick
            (self.p.root / card["save_result_as"]).write_bytes(self.clip())
            self.gen("P01")
            self.assertEqual(Path(shot.selected_take).stem, expect)

    def test_flow_clip_survives_a_crash_while_filing(self):
        self.p.config.video_providers = ["flow"]
        self.gen("P01")
        (self.p.root / "handoff/inbox/ep01_P01_t01.mp4").write_bytes(self.clip())
        with mock.patch.object(Ledger, "record", side_effect=PermissionError("locked")), self.assertRaises(OSError):
            self.gen("P01")
        self.gen("P01")
        self.assertEqual(self.ep.shots[0].selected_take, "takes/ep01/P01/t01.mp4")
        self.assertEqual(len(Ledger(self.p.root).entries()), 1)

    def test_two_gens_at_once_are_refused(self):
        fal = FakeFal(self.clip())
        with fal.patch(), _only_one_gen(self.p), self.assertRaisesRegex(ProviderError, "another `gen`"):
            self.gen("P01")
        self.assertEqual(fal.submits, [])
        with fal.patch():
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)

    def test_local_write_error_keeps_the_paid_job(self):
        self.p.config.video_providers = ["seedance-fal", "seedance-2.5-fal"]
        fal = FakeFal(self.clip())
        with fal.patch():
            with mock.patch.object(Path, "write_bytes", side_effect=PermissionError("locked")):
                self.gen("P01")
            self.assertIsNone(self.ep.shots[0].selected_take)
            self.gen("P01")
        self.assertEqual(len(fal.submits), 1)
        self.assertIsNotNone(self.ep.shots[0].selected_take)

    def test_lost_and_corrupt_jobs_go_to_a_human(self):
        fal = FakeFal()
        fal.result = urllib.error.HTTPError(Q, 410, "x", None, io.BytesIO(b""))
        with fal.patch():
            self.gen("P01")
            step = next_steps(self.p)[0]
            self.assertEqual(step.kind, "human")
            self.assertIn("can't be collected", step.what)
            job = next(self.p.root.rglob(".*.fal-job"))
            job.write_text("", encoding="utf-8")
            logged = []
            generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], log=logged.append)
        self.assertIn(job.name, " ".join(logged))
        self.assertEqual(len(fal.submits), 1)

    def test_changed_settings_collect_without_selecting_or_paying(self):
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            self.gen("P01")
            fal.download_error = None
            self.ep.shots[0].action = "something else"
            self.gen("P01")
            self.assertEqual(len(fal.submits), 1)
            self.assertIsNone(self.ep.shots[0].selected_take)
            self.assertTrue((self.p.root / "takes/ep01/P01/t01.mp4").exists())
            self.gen("P01")
        self.assertEqual(len(fal.submits), 2)
        self.assertEqual(self.ep.shots[0].selected_take, "takes/ep01/P01/t02.mp4")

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

    def test_submitted_jobs_count_against_the_budget_and_can_be_collected(self):
        self.p.config.budget_usd = 1.0
        fal = FakeFal(self.clip())
        fal.download_error = TimeoutError("slow")
        with fal.patch():
            with self.assertRaises(BudgetExceeded):
                self.gen()
            n = len(fal.submits)
            self.assertLessEqual(sum(0.145 * int(b["duration"]) for _, b in fal.submits), 1.0)
            fal.download_error = None
            step = next_steps(self.p)[0]
            self.assertEqual(step.kind, "run")
            self.assertIn("no new charge", step.what)
            self.p.config.budget_usd = 0.0  # already paid for, so the budget can't block collecting
            self.gen("P01")
        self.assertEqual(len(fal.submits), n)
        self.assertIsNotNone(self.ep.shots[0].selected_take)

    def test_budget_with_unknown_price_stops(self):
        self.p.config.budget_usd = 100
        fal = FakeFal()
        with fal.patch(), mock.patch.dict(VERSIONS["seedance-fal"].usd_per_second, {"480p": None}), \
                self.assertRaisesRegex(BudgetExceeded, "no price"):
            generate_episode(self.p, self.ep, resolution="360p", takes=1, log=QUIET)
        self.assertEqual(fal.submits, [])

    def test_next_uses_the_key_when_there_is_one_and_stops_when_not(self):
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("No spending limit", step.what)
        self.p.config.budget_usd = 100
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "run")
        self.assertIn("at most US$", step.what)
        self.assertIn("gen", step.command)
        self.p.config.budget_usd = 0.1
        self.assertEqual(next_steps(self.p)[0].kind, "human")
        self.p.config.budget_usd = None
        with mock.patch.dict(os.environ, {"FAL_KEY": ""}):
            step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("not available", step.what)

    def test_leftover_flow_cards_do_not_block_after_switch(self):
        self.p.config.video_providers = ["flow"]
        generate_episode(self.p, self.ep, resolution="360p", takes=1, only=["P01"], log=QUIET)
        self.assertEqual(next_steps(self.p)[0].kind, "browser")
        self.p.config.video_providers = ["seedance-fal"]
        self.assertIn("paid: about", next_steps(self.p)[0].what)
        self.ep.shots[0].provider = "flow"  # still pinned to Flow -> the card counts
        self.p.save_episode(self.ep)
        self.assertEqual(next_steps(self.p)[0].kind, "browser")

    def test_flow_clip_in_inbox_never_leads_to_unapproved_spending(self):
        self.p.config.video_providers = ["flow"]
        self.gen("P01")
        (self.p.root / "handoff/inbox/ep01_P01_t01.mp4").write_bytes(b"x")
        self.ep.shots[1].provider = "seedance-fal"
        self.p.save_episode(self.ep)
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "run")
        self.assertTrue(step.command.endswith("--shots P01"))
        self.p.config.video_providers = ["seedance-fal"]
        self.assertEqual(next_steps(self.p)[0].command, step.command)

    def test_one_impossible_shot_does_not_hold_up_the_rest(self):
        self.p.config.video_providers = ["flow"]
        self.ep.shots[0].kind = "still"
        self.ep.shots[0].notes = "TEXT T1 [紙張/印刷] 內容"
        self.ep.shots[0].provider = "flow"  # which cannot make one
        self.p.save_episode(self.ep)
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "run")
        self.assertNotIn("P01", step.command)

    def test_next_reports_selected_takes_missing_from_this_machine(self):
        self.ep.shots[0].selected_take = "takes/ep01/P01/t01.mp4"
        self.p.save_episode(self.ep)
        step = next_steps(self.p)[0]
        self.assertEqual(step.kind, "human")
        self.assertIn("P01 are not on this machine", step.what)

    # ---- process log
    def test_old_windows_paths_are_still_marked_as_used(self):
        ledger = Ledger(self.p.root)
        for name in ("a", "b"):
            f = self.p.audio_dir(1) / f"{name}.wav"
            f.write_bytes(b"x")
            ledger.record(kind="tts", episode=1, shot="P01", tool="mock", model="m", prompt="p", refs=[], output=f)
        rows = [{**r, "output": r["output"].replace("/", "\\")} for r in ledger.entries()]
        ledger.jsonl.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        for used in ("audio/ep01/a.wav", "audio\\ep01\\a.wav"):  # an old project's picks have old paths too
            ledger.mark_selected({used})
            self.assertEqual([r["selected"] for r in ledger.entries()], [True, False])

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
        self.assertIn("@Image1 is", row["prompt"])
        last = json.loads((self.p.root / "log/ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual([Path(r).name for r in last["refs"]], ["ep01_P04_t01_out.png"])
        self.assertEqual(row["output"], "takes/ep01/P01/t01.mp4")


if __name__ == "__main__":
    unittest.main()
