"""End-to-end test with the offline mock providers (needs ffmpeg with libass)."""
import json
import os
import shutil
import time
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
        self.p.config.spec.preset = "veryfast"
        # the demo defaults to Google Flow hand-off; tests run offline on the mock
        self.p.config.video_providers = ["mock"]
        self.p.config.image_providers = ["mock"]

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_demo_validates(self):
        ep = self.p.load_episode(1)
        self.assertEqual(validate_episode(ep, self.p.bible, self.p.config.spec), [])

    def test_missing_key_stops_unless_cheapest_is_asked_for(self):
        self.p.config.video_providers = ["gemini-omni", "seedance-fal", "mock"]
        shot = self.p.load_episode(1).shots[0]
        self.assertIsNone(choose(self.p, 1, shot, "720p").provider)  # no key: stop, don't switch
        self.p.config.route_strategy = "cheapest"
        c = choose(self.p, 1, shot, "720p")
        self.assertEqual(c.provider, "mock")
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

    def test_continuity_uses_previous_last_frame(self):
        ep = self.p.load_episode(1)
        generate_episode(self.p, ep, resolution="360p", takes=1, only=["S14", "S15"],
                         log=lambda *_: None)
        side = json.loads((self.p.root / "takes/ep01/S15/t01.json").read_text(encoding="utf-8"))
        self.assertIn("ep01_S14_t01_out.png", side["request"]["first_frame"])
        self.assertTrue(side["request"]["prompt"].startswith("Continue seamlessly"))

    def test_review_blocks_hard_cut_and_black(self):
        from dramaforge.generate import review_take
        from dramaforge.media import run
        clip = self.tmp / "cut.mp4"
        run(["ffmpeg", "-y", "-loglevel", "error",
             "-f", "lavfi", "-i", "testsrc2=s=360x640:r=24:d=2",
             "-f", "lavfi", "-i", "color=c=black:s=360x640:r=24:d=1",
             "-f", "lavfi", "-i", "color=c=red:s=360x640:r=24:d=2",
             "-filter_complex", "[0][1][2]concat=n=3:v=1", "-t", "5", "-pix_fmt", "yuv420p", str(clip)])
        shot = self.p.load_episode(1).shots[0]
        shot.duration = 4.5
        block, _ = review_take(clip, shot)
        self.assertTrue(any("black" in b for b in block))
        self.assertTrue(any("cut" in b for b in block))

    def test_fit_lengthens_shot_for_long_line(self):
        from dramaforge.audio import fit_durations
        ep = self.p.load_episode(1)
        s = ep.shots[2]
        s.lines[0].text = "這是一句非常非常長的台詞，長到三秒的鏡頭一定講不完，所以要自動拉長。"
        old = s.duration
        changed = fit_durations(self.p, ep)
        self.assertEqual(changed[0][0], s.id)
        self.assertGreater(s.duration, old)

    def test_fit_leaves_lines_the_video_model_speaks(self):
        from dramaforge.audio import READ_RATE, fit_durations
        ep = self.p.load_episode(1)
        for s in ep.shots:  # as much as `import` allows in every shot
            s.lines = s.lines[:1]
            for ln in s.lines:
                ln.mode, ln.start, ln.text = "native", 0.0, "字" * int(s.duration * READ_RATE)
        self.assertEqual(fit_durations(self.p, ep), [])

    def test_banned_term_is_reported(self):
        ep = self.p.load_episode(1)
        ep.shots[0].action += " with a 7-Eleven sign"
        probs = validate_episode(ep, self.p.bible, self.p.config.spec)
        self.assertTrue(any("banned term" in x for x in probs))

    def test_board_and_flow_batch(self):
        from dramaforge.board import build_board
        from dramaforge.flow_batch import flow_status
        self.p.config.video_providers = ["flow"]
        ep = self.p.load_episode(1)
        generate_episode(self.p, ep, resolution="720p", takes=1, only=["S01", "S02"], log=lambda *_: None)
        st = flow_status(self.p)
        self.assertEqual(len(st["pending"]), 2)
        self.assertIn("ep01_S01_t01", st["batch"].read_text(encoding="utf-8"))
        self.assertTrue(build_board(self.p, ep).exists())

    def test_budget_guard_stops_before_spending(self):
        from dramaforge.generate import BudgetExceeded
        self.p.config.budget_usd = 0.5
        self.p.config.prices = {"mock:360p": 0.1}  # 3 s shot = $0.30, second shot would pass $0.50
        ep = self.p.load_episode(1)
        with self.assertRaises(BudgetExceeded):
            generate_episode(self.p, ep, resolution="360p", takes=1, only=["S01", "S02"],
                             log=lambda *_: None)
        self.assertIsNotNone(ep.shots[0].selected_take)
        self.assertIsNone(ep.shots[1].selected_take)

    def test_flow_ingest_from_downloads_and_free_upscale(self):
        import os
        import time
        from dramaforge.flow_batch import flow_status, ingest, load_cards, make_upscale_cards, todo
        from dramaforge.media import run
        self.p.config.video_providers = ["flow"]
        ep = self.p.load_episode(1)
        ep.shots = ep.shots[:3]
        quiet = lambda *_: None
        generate_episode(self.p, ep, resolution="360p", takes=1, log=quiet)
        st = flow_status(self.p)
        self.assertEqual(len(st["todo"]), 3)
        self.assertGreater(st["credits"], 0)
        self.assertTrue(st["agent"].exists())
        dl = self.tmp / "Downloads"
        dl.mkdir()

        def fake_downloads(prefix, size):
            for i, c in enumerate(todo(load_cards(self.p))):
                d = c["settings"]["duration_seconds"]
                f = dl / f"{prefix}{i}.mp4"
                run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                     f"testsrc2=s={size}:r=24:d={d}", "-pix_fmt", "yuv420p", str(f)])
                os.utime(f, (time.time() + i, time.time() + i))

        fake_downloads("Flow_clip_", "384x688")
        r = ingest(self.p, dl)
        self.assertEqual([c for _, c in r.matched], ["ep01_S01_t01", "ep01_S02_t01", "ep01_S03_t01"])
        generate_episode(self.p, ep, resolution="360p", takes=1, log=quiet)
        self.assertTrue(all(s.selected_take for s in ep.shots))
        self.assertEqual(len(make_upscale_cards(self.p, [1])), 3)
        fake_downloads("upscaled_", "1080x1920")
        r = ingest(self.p, dl)  # these three clips are the same test picture: nobody can tell which is which
        self.assertEqual(r.matched, [])
        self.assertIn("look almost the same", r.stopped)
        for c, f in zip(todo(load_cards(self.p)), sorted(dl.glob("upscaled_*"))):
            f.rename(dl / f"{c['card']}.mp4")
        ingest(self.p, dl)
        ep = self.p.load_episode(1)
        self.assertTrue(ep.shots[0].selected_take.endswith("t01_1080p.mp4"))

    def test_flow_ingest_stops_on_length_mismatch(self):
        from dramaforge.flow_batch import ingest
        from dramaforge.media import run
        self.p.config.video_providers = ["flow"]
        ep = self.p.load_episode(1)
        ep.shots = ep.shots[:2]
        generate_episode(self.p, ep, resolution="360p", takes=1, log=lambda *_: None)
        dl = self.tmp / "dl"
        dl.mkdir()
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=384x688:r=24:d=12",
             "-pix_fmt", "yuv420p", str(dl / "wrong.mp4")])
        r = ingest(self.p, dl)
        self.assertEqual(r.matched, [])
        self.assertIsNotNone(r.stopped)

    def test_poc_report_on_poc_example(self):
        from dramaforge.poc import poc_report
        shutil.copytree(DEMO.parent / "poc", self.tmp / "poc")
        p = Project.load(self.tmp / "poc")
        p.config.video_providers = ["mock"]
        p.config.spec.preset = "veryfast"
        ep = p.load_episode(1)
        generate_episode(p, ep, resolution="360p", takes=1, log=lambda *_: None)
        m = poc_report(p, ep, log=lambda *_: None)
        self.assertEqual(m["spec_problems"], [])
        self.assertEqual(m["continuity"][0]["to"], "P05")
        self.assertIsNotNone(m["continuity"][0]["ssim"])
        self.assertEqual(m["lipsync"][0]["shot"], "P02")
        self.assertTrue((p.root / "out" / "poc_report.html").exists())

    def test_next_step_walks_the_flow_pipeline(self):
        from dramaforge.flow_batch import ingest
        from dramaforge.media import run
        from dramaforge.next_step import next_steps
        shutil.copytree(DEMO.parent / "poc", self.tmp / "poc")
        p = Project.load(self.tmp / "poc")  # defaults: Flow hand-off
        self.assertIn("refs", next_steps(p)[0].command)
        from dramaforge.cli import main
        main(["refs", str(p.root)])
        self.assertEqual(next_steps(p)[0].kind, "browser")
        up = self.tmp / "uploads"
        up.mkdir()
        for i in range(3):  # uploads saved under an id, no extension
            f = up / f"file{i}"
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=gray:s=1376x768:d=1",
                 "-frames:v", "1", "-f", "image2", str(f)])
            os.utime(f, (time.time() + i, time.time() + i))
        self.assertEqual(len(ingest(p, up).matched), 3)
        self.assertIn("refs", next_steps(p)[0].command)
        main(["refs", str(p.root)])
        self.assertIn("gen", next_steps(p)[0].command)

    def test_wrap_cjk(self):
        self.assertEqual(wrap_cjk("短句", 14), "短句")
        wrapped = wrap_cjk("這是一個非常非常非常非常非常長的句子需要被換行", 14)
        self.assertIn(r"\N", wrapped)
        # No 1-2 char orphan lines on S13/S23-like dialogue
        for line in (
            "請放心，所有玩家皆享有平等的努力機會。",
            "即使您正在休息，仍有其他玩家正在為您努力。",
        ):
            parts = wrap_cjk(line, 15).split(r"\N")
            self.assertTrue(all(len(p.rstrip("，。！？")) >= 3 for p in parts), parts)

    def test_location_plate_override_and_angle_directive(self):
        from dramaforge.prompts import build_prompt, build_request
        ep = self.p.load_episode(1)
        shot = ep.shots[0]
        shot.size = "ELS"
        shot.camera = "大遠景，正上方俯拍"
        shot.location_plate = "none"
        req = build_request(self.p, 1, shot, "360p")
        self.assertFalse(any("plate" in r for r in req.ref_images))
        prompt = build_prompt(self.p, shot)
        self.assertIn("Frame strictly from the specified camera angle", prompt)

    def test_cinematic_textcard_layouts(self):
        from dramaforge.providers.textcard import layout
        for carrier, style, lines in [
            ("系統", "結算", ["台灣伺服器", "家庭負債 230 萬", "地獄級"]),
            ("識別", "科技", ["TS MC HOTDOG", "製程工程部"]),
            ("手機", "通知", ["薪資 ＋65,000", "房租 －18,000"]),
        ]:
            ass = layout(carrier, style, lines)
            self.assertGreaterEqual(len(ass.rows), 5)

    def test_refs_angles_and_base_character_and_lint_guardrails(self):
        from dramaforge.cli import main
        from dramaforge.lint import lint_episode
        from dramaforge.schema import Character, to_json
        self.p.bible.characters.append(
            Character(id="c99", name="西裝阿哲", description="22 歲，西裝", ref_images=["refs/c99_sheet.png"])
        )
        self.p.bible.characters.append(
            Character(id="c98", name="便服阿哲", description="22 歲，便服", ref_images=["refs/c98_sheet.png"])
        )
        (self.p.root / "bible.json").write_text(to_json(self.p.bible), encoding="utf-8")
        loc_id = self.p.bible.locations[0].id
        (self.p.root / "project.json").write_text(to_json(self.p.config), encoding="utf-8")
        main(["refs", str(self.p.root), "--only", loc_id, "--angles", "side,topdown"])
        self.assertTrue((self.p.root / f"refs/{loc_id}_side_plate.png").exists())
        self.assertTrue((self.p.root / f"refs/{loc_id}_topdown_plate.png").exists())
        ep = self.p.load_episode(1)
        warns = lint_episode(self.p, ep)
        self.assertTrue(any("base_character" in w for w in warns), warns)
        self.assertTrue(any("consecutive shots" in w for w in warns), warns)


if __name__ == "__main__":
    unittest.main()


class LetterboxTest(unittest.TestCase):
    """Flow's "extend" can bake black bars into a 9:16 file; review flags it, build fills it."""

    def test_detect_and_fill(self):
        import subprocess
        from dramaforge.assemble import normalize_clip
        from dramaforge.media import letterbox, summary
        from dramaforge.schema import OutputSpec

        tmp = Path(tempfile.mkdtemp())
        try:
            src = tmp / "lb.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=360x484:rate=24:duration=2", "-vf",
                            "pad=360:640:0:78:black", "-c:v", "libx264", "-preset", "veryfast",
                            str(src)], check=True)
            lb = letterbox(src)
            self.assertIsNotNone(lb)
            self.assertAlmostEqual(lb[1], 484, delta=4)
            full = tmp / "full.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=360x640:rate=24:duration=2", "-c:v", "libx264",
                            "-preset", "veryfast", str(full)], check=True)
            self.assertIsNone(letterbox(full))
            spec = OutputSpec()
            out = normalize_clip(src, tmp / "n", start=0, duration=1.5, spec=spec, keep_audio=False)
            info = summary(out)
            self.assertEqual((info["width"], info["height"]), (spec.width, spec.height))
            self.assertIsNone(letterbox(out))
        finally:
            shutil.rmtree(tmp)
