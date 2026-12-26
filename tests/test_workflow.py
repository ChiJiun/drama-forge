"""Text cards, moving to another account or app, and the stops of `next` / `run` (needs ffmpeg)."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dramaforge.cli import main
from dramaforge.flow_batch import load_cards, todo
from dramaforge.generate import generate_episode, review_take
from dramaforge.ledger import Ledger
from dramaforge.media import MediaError, fingerprint, probe, run, summary, unlike
from dramaforge.next_step import next_steps
from dramaforge.project import Project
from dramaforge.providers.base import ProviderError, VideoRequest
from dramaforge.providers.gemini import GeminiImage, GeminiTTS
from dramaforge.providers.mock import MockVideo
from dramaforge.providers.textcard import TextCardVideo, _fit, _wrap, layout, parse_note
from dramaforge.review import failed_looks, not_looked_at
from dramaforge.schema import Line, to_json, validate_episode

POC = Path(__file__).resolve().parents[1] / "examples" / "poc"
QUIET = lambda *_: None


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "my show"  # a space, like most Windows folders
        shutil.copytree(POC, self.root)
        self.settings()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def settings(self, **changes):
        f = self.root / "project.json"
        f.write_text(json.dumps({**json.loads(f.read_text(encoding="utf-8")), **changes}), encoding="utf-8")
        self.p = Project.load(self.root)
        self.ep = self.p.load_episode(1)

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            main([args[0], str(self.root), *args[1:]])
        self.p = Project.load(self.root)
        self.ep = self.p.load_episode(1)
        return out.getvalue()

    def pictures(self):
        for item in [*self.p.bible.characters, *self.p.bible.locations]:
            for r in item.ref_images:
                run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=gray:s=180x320:d=1",
                     "-frames:v", "1", str(self.p.resolve(r))])

    def keep(self, *ids):
        self.ep.shots = [s for s in self.ep.shots if s.id in ids]
        self.p.save_episode(self.ep)
        self.settings(spec={"preset": "veryfast", "min_seconds": 1.0})

    # ---- writing
    def test_text_shots_are_typeset_whatever_the_workflow(self):
        self.settings(video_providers=["seedance-fal"])  # no key: every other shot has to wait
        self.pictures()
        shot = self.ep.shots[0]
        shot.kind, shot.characters, shot.lines, shot.notes = "still", [], [], "TEXT T1 [紙張/手寫] 初八：林月"
        shot.duration = 2.25
        self.p.save_episode(self.ep)
        generate_episode(self.p, self.ep, resolution="360p", takes=1, only=[shot.id], log=QUIET)
        clip = self.p.resolve(shot.selected_take)
        self.assertEqual((summary(clip)["width"], summary(clip)["height"]), (1080, 1920))
        self.assertEqual(review_take(clip, shot), ([], []))
        row = Ledger(self.root).entries()[-1]
        self.assertEqual((row["tool"], row["cost_usd"], row["prompt"]), ("textcard", 0.0, shot.notes))

    def test_text_shot_without_text_is_reported(self):
        shot = self.ep.shots[0]
        shot.kind = "still"
        self.assertTrue(any("still needs" in x for x in validate_episode(self.ep, self.p.bible, self.p.config.spec)))
        shot.notes = "TEXT T1 [紙張/印刷] 內容"
        self.assertFalse(any("still needs" in x for x in validate_episode(self.ep, self.p.bible, self.p.config.spec)))

    def test_text_layout(self):
        self.assertEqual(parse_note("TEXT T1 [紙張/印刷表格] 班表／初一：阿哲"), ("紙張", "印刷表格", ["班表", "初一：阿哲"]))
        rows = "\n".join(layout("紙張", "印刷表格", ["班表，初一到初七：阿哲"]).rows)
        for word in ("班表", "初一到初七", "阿哲"):
            self.assertIn("}" + word, rows)
        self.assertIn("Iansui", "\n".join(layout("紙張", "手寫", ["初八"]).rows))
        with self.assertRaises(ProviderError):
            layout("紙張", "印刷", ["字" * 600])

    def test_lines_break_between_words(self):
        for line, whole in (("民國一百一十三年七月失蹤", ["民國一百一十三年", "七月"]),
                            ("末班車在今天晚上 23:10 已經離站了請改搭計程車", ["23:10"]),
                            ("我今天晚上不回去吃飯了，你們先吃，不用等我。", ["你們先吃，", "不用等我。"])):
            rows = _fit([line], 700, 800, 130)[1]
            self.assertEqual("".join(rows).replace(" ", ""), line.replace(" ", ""))
            for word in whole:
                self.assertTrue(any(word in r for r in rows), (word, rows))

    def test_dates_numbers_and_table_notes_keep_their_place(self):
        for text, whole in (("請於2026年12月31日前到店", "2026年12月31日"), ("明天下午3點30分面試", "3點30分"),
                            ("電話０９１２３４５６７８請來電", "０９１２３４５６７８"), ("7-ELEVEN門口見面", "7-ELEVEN")):
            for most in (10, 11, 13):
                self.assertTrue(any(whole in row for row in _wrap(text, most)), (text, most))
        rows = layout("紙張", "表格", ["班表", "初一：阿哲", "初二：店長", "請準時上班"]).rows
        words = [r.split("}")[-1] for r in rows if "\\p1" not in r]
        self.assertEqual(words, ["班表", "初一", "阿哲", "初二", "店長", "請準時上班"])
        rows = "\n".join(layout("紙張", "表格", ["班表", "初一：阿哲", "以下未定", "初三：店長"]).rows)
        self.assertLess(rows.index("以下未定"), rows.index("初三：店長"))
        sheet = layout("紙張", "表格", ["班表", *(f"{i}號：阿哲" for i in range(1, 13))]).rows[1]
        self.assertGreater(int(sheet.split("\\pos(90,")[1].split(")")[0]), 60)  # the paper stays in the picture
        self.assertIsNone(parse_note("TEXT T1 [紙張/印刷] ／"))

    def test_text_card_does_not_go_on_from_the_shot_before(self):
        self.keep("P01", "P02")
        self.settings(video_providers=["mock"], image_providers=["mock"])
        self.pictures()
        card = self.ep.shots[1]
        card.kind, card.characters, card.lines, card.notes = "still", [], [], "TEXT T1 [紙張/手寫] 初八"
        card.continue_from = "P01"
        self.p.save_episode(self.ep)
        self.assertIn("nothing to do", self.cli("run"))
        made = json.loads(self.p.resolve(self.ep.shots[1].selected_take).with_suffix(".json").read_text(encoding="utf-8"))
        self.assertIsNone(made["request"]["first_frame"])

    def test_changed_text_card_is_made_again(self):
        self.settings(visual_review=True)
        self.pictures()
        self.keep("P01")
        shot = self.ep.shots[0]
        shot.kind, shot.characters, shot.lines, shot.notes = "still", [], [], "TEXT T1 [紙張/印刷] 初七"
        shot.duration = 1.5
        self.p.save_episode(self.ep)
        self.assertIn("[review]", self.cli("run"))
        self.cli("review", "-e", "1", "P01", "pass")
        self.ep.shots[0].notes = "TEXT T1 [紙張/印刷] 初八"
        self.p.save_episode(self.ep)
        self.assertIn("[review]", self.cli("run"))  # typeset again, and to be looked at again
        self.assertTrue(self.ep.shots[0].selected_take.endswith("t02.mp4"))

        self.cli("review", "-e", "1", "P01", "fail", "--note", "斷行")
        self.assertEqual(next_steps(self.p)[0].kind, "human")  # the same card again would not help
        self.ep.shots[0].notes = "TEXT T1 [紙張/印刷] 初／八"
        self.p.save_episode(self.ep)
        self.assertEqual(next_steps(self.p)[0].kind, "run")

    def test_verdict_is_void_when_the_shot_is_described_differently(self):
        self.settings(video_providers=["mock"], visual_review=True)
        self.pictures()
        self.keep("P01")
        self.cli("run")
        self.cli("review", "-e", "1", "P01", "pass")
        self.assertNotEqual(next_steps(self.p)[0].kind, "review")
        self.ep.shots[0].action = "She closes the door."
        self.p.save_episode(self.ep)
        self.assertEqual(next_steps(self.p)[0].kind, "review")

    def test_own_picture_replaces_the_typeset_card(self):
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=300x300:d=1", "-frames:v", "1",
             str(self.tmp / "own.png")])
        out = self.tmp / "own.mp4"
        TextCardVideo().generate(VideoRequest(1, "S", "", 1, kind="still", first_frame=str(self.tmp / "own.png")), out)
        self.assertAlmostEqual(summary(out)["duration"], 1, delta=0.05)

    # ---- moving
    def test_open_cards_follow_to_another_app_and_finished_takes_stay(self):
        self.pictures()
        self.keep("P01", "P02")
        self.cli("gen", "-e", "1")
        flow_cards = {c["card"]: c for c in todo(load_cards(self.p))}
        self.assertEqual({c["provider"] for c in flow_cards.values()}, {"flow"})
        inbox = self.root / "handoff" / "inbox"
        MockVideo().generate(VideoRequest(1, "P01", "x", self.ep.shots[0].duration + 1), inbox / "ep01_P01_t01.mp4")
        self.cli("gen", "-e", "1")
        kept = self.ep.shots[0].selected_take
        self.assertIsNotNone(kept)

        out = self.cli("workflow", "gemini-app", "--account", "帳號B")
        self.assertIn("in use: gemini-app", out)
        self.assertEqual((self.p.config.account, self.p.config.image_providers[0]), ("帳號B", "gemini-app"))
        self.cli("run")
        cards = todo(load_cards(self.p))
        self.assertEqual([(c["card"], c["provider"], c["account"]) for c in cards],
                         [("ep01_P02_t01", "gemini-app", "帳號B")])
        self.assertIn("Image 1 is", cards[0]["prompt"])
        self.assertIn("9:16", cards[0]["prompt"])
        self.assertLessEqual(len(cards[0]["files"]), 5)
        self.assertEqual(self.ep.shots[0].selected_take, kept)
        self.assertIn("Gemini", (self.root / "handoff/AGENT_PROMPT.md").read_text(encoding="utf-8"))

        MockVideo().generate(VideoRequest(1, "P02", "x", self.ep.shots[1].duration + 1), inbox / "ep01_P02_t01.mp4")
        self.cli("gen", "-e", "1")
        row = Ledger(self.root).entries()[-1]
        self.assertEqual((row["tool"], row["extra"]["account"], row["prompt"]), ("gemini-app", "帳號B", cards[0]["prompt"]))
        first = next(r for r in Ledger(self.root).entries() if r["shot"] == "P01")
        self.assertEqual(first["tool"], "flow")

    def test_a_retake_card_moves_too(self):
        self.settings(video_providers=["mock"])
        self.pictures()
        self.keep("P01")
        self.cli("gen", "-e", "1")
        kept = self.ep.shots[0].selected_take
        self.settings(video_providers=["flow"], image_providers=["flow"])
        self.cli("gen", "-e", "1", "--force")
        out = self.cli("workflow", "gemini-app")
        self.assertIn("moved: 1 open cards", out)
        batch = (self.root / "handoff/BATCH.md").read_text(encoding="utf-8")
        self.assertIn("Gemini app 批次工作表", batch)
        self.assertIn("Create a ", batch)
        self.assertIn("檔名都要改成卡片名稱", batch)
        self.assertEqual((next_steps(self.p)[0].kind, self.ep.shots[0].selected_take), ("browser", kept))
        self.assertIn("not redone by themselves", self.cli("workflow", "seedance"))

    def test_new_account_relabels_open_cards_and_packs_the_material(self):
        self.pictures()
        self.keep("P01", "P02")
        self.cli("gen", "-e", "1")
        before = {c["card"]: c["prompt"] for c in todo(load_cards(self.p))}
        out = self.cli("workflow", "--account", "帳號B", "--credits", "50")
        self.assertIn("moved: 2 open cards", out)
        cards = todo(load_cards(self.p))
        self.assertEqual({c["card"]: c["prompt"] for c in cards}, before)
        self.assertEqual({(c["provider"], c["account"]) for c in cards}, {("flow", "帳號B")})
        self.assertEqual(self.p.config.flow_credits_available, 50)
        pack = self.root / "handoff" / "pack"
        names = {f.name for f in pack.iterdir()}
        for c in self.p.bible.characters:
            self.assertTrue(any(n.startswith(f"角色_{c.name}") for n in names), names)
            self.assertIn(c.description, (pack / "素材說明.md").read_text(encoding="utf-8"))
        self.assertIn("帳號B", next_steps(self.p)[0].what)

    def download(self, *cards, sec=5):
        for name in cards:
            MockVideo().generate(VideoRequest(1, name, name, sec), self.p.p("handoff", "inbox", f"{name}.mp4"))

    def test_upscale_cards_are_only_for_picked_takes_and_can_be_turned_off(self):
        self.keep("P01", "P02")
        self.settings(account="A")
        self.pictures()
        self.cli("run")
        self.download("ep01_P01_t01", "ep01_P02_t01")
        self.cli("run")
        self.cli("workflow", "gemini-app", "--account", "G")
        self.assertRegex(next_steps(self.p)[0].what, "upscale 2 picked clips in Google Flow, account A")
        self.assertIn("升級卡", self.p.p("handoff", "AGENT_PROMPT.md").read_text(encoding="utf-8"))
        self.cli("review", "-e", "1", "P01", "fail", "--note", "臉")
        self.assertEqual([c["card"] for c in todo(load_cards(self.p))], ["up_ep01_P02_t01"])
        self.settings(flow_upscale=None)
        self.assertEqual(todo(load_cards(self.p)), [])
        self.assertRegex(next_steps(self.p)[0].what, "generate 1 shots")

    def clips(self, folder, **colors):
        """Downloads without a card name, in this order: another moving picture for each."""
        folder.mkdir(exist_ok=True)
        for i, (name, (color, size)) in enumerate(colors.items()):
            f = folder / f"flow ({i}).mp4"
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                 f"testsrc2=s={size}:r=24:d=5,colorchannelmixer={color}", "-pix_fmt", "yuv420p", str(f)])
            os.utime(f, (time.time() + 10 * i, time.time() + 10 * i))

    RED, GREEN, BLUE = "rr=1:gg=.2:bb=.2", "rr=.2:gg=1:bb=.2", "rr=.2:gg=.2:bb=1"

    def test_upscales_find_their_clip_when_only_one_account_is_done(self):
        self.keep("P01", "P02", "P03")
        for s in self.ep.shots:  # all the same length: only the picture can tell them apart
            s.duration = 5
        self.p.save_episode(self.ep)
        self.pictures()
        self.settings(visual_review=False)
        self.cli("run")
        self.clips(self.tmp / "a", P01=(self.RED, "360x640"), P02=(self.GREEN, "360x640"))
        self.cli("run", "--from", str(self.tmp / "a"))
        self.cli("workflow", "--account", "帳號B")
        self.clips(self.tmp / "b", P03=(self.BLUE, "360x640"))
        self.cli("run", "--from", str(self.tmp / "b"))
        self.assertIn("帳號B (1)", next_steps(self.p)[0].what)
        self.assertIn("not named (2)", next_steps(self.p)[0].what)
        self.assertIn("最早的帳號", self.p.p("handoff", "BATCH.md").read_text(encoding="utf-8"))
        self.clips(self.tmp / "c", P03=(self.BLUE, "1080x1920"))  # only the one of the account now logged in
        self.cli("run", "--from", str(self.tmp / "c"))
        self.assertEqual([Path(s.selected_take).stem for s in self.ep.shots], ["t01", "t01", "t01_1080p"])
        self.clips(self.tmp / "d", P02=(self.GREEN, "1080x1920"), P01=(self.RED, "1080x1920"))  # any order
        self.cli("flow", "ingest", "--from", str(self.tmp / "d"))
        for s, color in zip(self.ep.shots, (self.RED, self.GREEN, self.BLUE)):
            self.clips(self.tmp / "e", X=(color, "360x640"))
            self.assertLess(unlike(fingerprint(self.p.resolve(s.selected_take)), fingerprint(self.tmp / "e" / "flow (0).mp4")), 12)

    def test_upscales_of_another_account_hold_up_only_their_own_cut(self):
        self.keep("P01", "P02")
        self.pictures()
        self.settings(visual_review=False, confirm_final=False)
        self.cli("gen", "-e", "1", "--shots", "P01")
        self.download("ep01_P01_t01")
        self.cli("gen", "-e", "1", "--shots", "P01")
        self.cli("flow", "upscale", "-e", "1")
        self.assertIn("Action", load_cards(self.p)[-1]["prompt"])
        batch = self.p.p("handoff", "BATCH.md")
        self.cli("flow")
        self.assertIn(self.ep.shots[0].action[:20], batch.read_text(encoding="utf-8"))
        self.cli("workflow", "--account", "帳號B")
        step = next_steps(self.p)[0]
        self.assertEqual((step.kind, "--shots" in step.command or "gen" in step.command), ("run", True))  # P02 goes on
        self.cli("run")
        self.download("ep01_P02_t01")
        out = self.cli("run")  # all that is left: both upscales, each in its own account
        self.assertIn("upscale 2 picked clips", out)
        self.assertFalse(self.p.p("out", "ep01_final.mp4").exists())
        ep2 = self.p.load_episode(1)
        ep2.number = 2
        for s in ep2.shots:
            s.selected_take = None
        self.p.save_episode(ep2)
        self.assertIn("ep02", next_steps(self.p, 2)[0].what)

    def test_filing_a_picture_never_calls_the_paid_service(self):
        self.settings(image_providers=["gemini-image", "flow"])
        with mock.patch("dramaforge.providers.gemini.GeminiImage.available", return_value=False):
            self.cli("refs")
        card = next(c for c in load_cards(self.p) if c["type"] == "image")
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=180x320:d=1", "-frames:v", "1",
             str(self.p.p("handoff", "inbox", card["card"] + ".png"))])
        with mock.patch("dramaforge.providers.gemini.GeminiImage.available", return_value=True), \
                mock.patch("dramaforge.providers.gemini.GeminiImage.generate") as pay:
            out = self.cli("run")
        pay.assert_not_called()
        self.assertTrue(self.p.resolve(card["target"]).exists())
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=180x320:d=1", "-frames:v", "1",
             str(self.p.p("handoff", "inbox", "img_store_plate.png"))])
        f = self.root / "bible.json"
        f.write_text(f.read_text(encoding="utf-8").replace('"store"', '"shop"'), encoding="utf-8")
        self.assertNotIn("store", next_steps(Project.load(self.root))[0].command)  # nobody needs that picture any more
        self.assertIn("[browser] generate 2 cards", out)  # the others stay with the tool their cards are for

    def test_a_sound_file_among_the_downloads_is_skipped(self):
        self.keep("P01")
        self.pictures()
        self.settings(visual_review=False)
        self.cli("run")
        folder = self.tmp / "s"
        folder.mkdir()
        sound = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=4", "-c:a", "aac"]
        run([*sound, str(folder / "voice.mp4")])
        self.cli("run", "--from", str(folder))
        self.assertIsNone(self.ep.shots[0].selected_take)
        self.download("ep01_P01_t01")
        self.cli("run")  # now an upscale card is open
        run([*sound, str(folder / "voice2.mp4")])
        self.cli("run", "--from", str(folder))
        self.assertTrue(self.ep.shots[0].selected_take.endswith("t01.mp4"))

    def test_a_cut_that_failed_is_not_a_finished_episode(self):
        self.keep("P01")
        self.pictures()
        self.settings(video_providers=["mock"], visual_review=False, confirm_final=False)
        self.cli("gen", "-e", "1")
        from dramaforge import assemble
        real = assemble._run

        def broken(cmd, **kw):
            if cmd[-1].endswith("final.mp4"):
                (Path(kw.get("cwd") or ".") / cmd[-1]).write_bytes(b"half")
                raise MediaError("no space")
            return real(cmd, **kw)
        with mock.patch.object(assemble, "_run", broken), self.assertRaises(MediaError):
            assemble.assemble_episode(self.p, self.ep, log=lambda *a: None)
        self.assertIn("assemble", next_steps(self.p)[0].what)
        self.assertIn("nothing to do", self.cli("run"))

    def test_trimming_more_than_the_clip_has_is_said(self):
        self.keep("P01")
        self.pictures()
        self.settings(video_providers=["mock"], visual_review=False, confirm_final=False)
        self.cli("gen", "-e", "1")
        self.assertNotIn("held", self.cli("select", "-e", "1", "P01", "t01"))
        self.assertIn("last frame is held", self.cli("select", "-e", "1", "P01", "t01", "--trim", "3"))
        self.assertIn("last frame is held", self.cli("build", "-e", "1"))
        streams = probe(self.p.p("out", "ep01_final.mp4"))["streams"]  # held to the end, also in the last shot
        self.assertLess(abs(float(streams[0]["duration"]) - float(streams[1]["duration"])), 0.1)
        for bad in ("60", "-1"):
            with self.assertRaisesRegex(SystemExit, "error: "):
                self.cli("select", "-e", "1", "P01", "t01", "--trim", bad)
        self.assertEqual(self.ep.shots[0].trim_start, 3)
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=360x640:r=24:d=2", "-pix_fmt", "yuv420p",
             str(self.p.resolve("takes/ep01/P01/t02.mp4"))])
        with self.assertRaisesRegex(SystemExit, "add --trim 0"):  # the old trim is longer than the new clip
            self.cli("select", "-e", "1", "P01", "t02")
        self.cli("select", "-e", "1", "P01", "t02", "--trim", "0")

    def test_a_finished_episode_in_a_paid_draft_resolution_is_said(self):
        self.keep("P01")
        self.pictures()
        self.settings(video_providers=["mock"], visual_review=False, confirm_final=True, budget_usd=9)
        self.cli("gen", "-e", "1")
        side = self.p.resolve(self.ep.shots[0].selected_take).with_suffix(".json")
        meta = json.loads(side.read_text(encoding="utf-8"))
        meta["provider"], meta["request"]["resolution"] = "seedance-fal", "480p"
        side.write_text(json.dumps(meta), encoding="utf-8")
        self.cli("build", "-e", "1")
        self.settings(video_providers=["seedance-fal"], final_resolution="720p")
        with mock.patch.dict(os.environ, {"FAL_KEY": "x"}):
            step = next_steps(self.p)[0]
            self.assertIn("1 shots are 480p drafts", step.what)
            self.assertIn("at most US$", step.what)
            self.assertNotIn("is left", step.what)
            self.settings(budget_usd=0.01)
            self.assertIn("only US$0.01 of the limit is left", next_steps(self.p)[0].what)
            self.settings(video_providers=["flow"], budget_usd=9)
            self.assertIn("P01: remaking in 720p needs seedance-fal", next_steps(self.p)[0].what)
            self.settings(video_providers=["seedance-fal"])
            self.assertIn("--final --force --takes 1 --shots P01", step.what)
            self.assertIn("approve", step.command)
            meta["request"]["resolution"] = "720p"
            side.write_text(json.dumps(meta), encoding="utf-8")
            self.assertNotIn("drafts", next_steps(self.p)[0].what)
            # that one fails the look: the next one is not a draft again
            self.ep.shots[0].selected_take = None
            self.p.save_episode(self.ep)
            Ledger(self.root).record(kind="video", episode=1, shot="P01", tool="seedance-fal", model="m", prompt="", refs=[],
                                     output=side.with_suffix(".mp4"), request={"resolution": "720p"})
            step = next_steps(self.p)[0]
            self.assertEqual(step.kind, "human")
            self.assertIn("(720p, about US$", step.what)
            self.assertIn("--final --shots P01", step.command)
            # and once more: the step for a shot that keeps failing must not either
            for i in range(3):
                self.p.p("log", "reviews").mkdir(parents=True, exist_ok=True)
                self.p.p("log", "reviews", f"ep01_P01_t0{i}.json").write_text('{"verdict": "fail"}', encoding="utf-8")
            step = next_steps(self.p)[0]
            self.assertIn("failed the look", step.what)
            self.assertIn("(720p, about US$", step.what)
            self.assertIn("--final --shots P01", step.command)

    def test_every_gen_command_keeps_the_final_resolution(self):
        """Whatever the reason for making a shot again: 720p stays 720p, drafts stay drafts."""
        ids = ["P01", "P02", "P03", "P04"]
        self.keep(*ids)
        self.pictures()
        for s in self.ep.shots:
            s.lines, s.continue_from = [], None
        self.ep.shots[1].continue_from, self.ep.shots[2].continue_from = "P01", "P02"
        self.p.save_episode(self.ep)
        self.settings(video_providers=["seedance-fal"], final_resolution="720p", budget_usd=50, visual_review=False)
        ledger = Ledger(self.root)

        def made(shot, resolution):
            ledger.record(kind="video", episode=1, shot=shot, tool="seedance-fal", model="m", prompt="", refs=[],
                          output=None, request={"resolution": resolution})
        made("P01", "480p")
        made("P01", "720p")
        with mock.patch.dict(os.environ, {"FAL_KEY": "x"}):
            step = next_steps(self.p)[0]
            self.assertEqual((step.kind, "--shots P04" in step.command, "--final" in step.command), ("run", True, False), step)
            self.ep.shots[3].selected_take = "takes/ep01/P04/t01.mp4"
            take = self.p.resolve(self.ep.shots[3].selected_take)
            take.parent.mkdir(parents=True, exist_ok=True)
            take.write_bytes(b"x")
            self.p.save_episode(self.ep)
            step = next_steps(self.p)[0]  # P02 and P03 go on from P01, so that one is first
            self.assertEqual(step.kind, "human")
            self.assertTrue(step.command.endswith("--final --shots P01"), step.command)
            for shot in self.ep.shots:  # another computer without takes/
                shot.selected_take = f"takes/ep01/{shot.id}/t09.mp4"
            self.p.save_episode(self.ep)
            step = next_steps(self.p)[0]
            self.assertTrue(step.command.endswith("--shots P04 --force"), step.command)
            self.ep.shots[3].selected_take = "takes/ep01/P04/t01.mp4"
            self.p.save_episode(self.ep)
            step = next_steps(self.p)[0]
            self.assertIn("(720p, about US$", step.what)
            self.assertTrue(step.command.endswith("--final --shots P01 --force"), step.command)
            job = self.p.p("takes", "ep01", "P01", ".t03.fal-job")  # a 720p job on its way
            job.parent.mkdir(parents=True, exist_ok=True)
            job.write_text(json.dumps({"provider": "seedance-fal", "status_url": "u", "request": {"resolution": "720p"}}),
                           encoding="utf-8")
            step = next_steps(self.p)[0]
            self.assertIn("P01 --final", step.command)
            job.unlink()

            def says_720p():
                step = next_steps(self.p)[0]
                self.assertEqual(step.kind, "human", step)
                self.assertIn("(720p, about US$", step.what)
                self.assertIn("--final --shots P01", step.command)
            with mock.patch.dict(os.environ, {"FAL_KEY": ""}):  # a terminal without the key
                self.assertIn("(720p, about US$", next_steps(self.p)[0].what)
                self.assertIn("--final --shots P01", next_steps(self.p)[0].command)
            for shot in self.ep.shots[:3]:
                shot.selected_take = None
            self.p.save_episode(self.ep)
            says_720p()
            with mock.patch.dict(os.environ, {"FAL_KEY": ""}):
                says_720p()
            self.settings(video_providers=["seedance-2.5-fal"])  # another paid tool: asks, and stays at 720p
            says_720p()
            self.settings(video_providers=["flow"])  # nothing to pay: no option needed
            self.assertNotIn("--final", next_steps(self.p)[0].command)

    def test_a_tired_shot_waits_for_the_one_it_goes_on_from(self):
        self.keep("P04", "P05")
        self.pictures()
        self.p.p("log", "reviews").mkdir(parents=True, exist_ok=True)
        for i in range(3):
            self.p.p("log", "reviews", f"ep01_P05_t0{i}.json").write_text('{"verdict": "fail"}', encoding="utf-8")
        self.assertIn("P04", next_steps(self.p)[0].what)
        self.assertEqual(next_steps(self.p)[0].kind, "run")

    def test_own_pictures_make_the_open_cards_unnecessary(self):
        self.cli("refs")
        self.assertEqual(next_steps(self.p)[0].kind, "browser")
        f = self.root / "bible.json"
        f.write_text(f.read_text(encoding="utf-8").replace("refs/", "refs/my_"), encoding="utf-8")
        self.p = Project.load(self.root)
        self.pictures()
        self.assertEqual([c["card"] for c in todo(load_cards(self.p)) if c["type"] == "image"], [])

    def test_a_cut_that_is_being_played_gives_a_plain_message(self):
        self.keep("P01")
        self.pictures()
        self.settings(video_providers=["mock"], visual_review=False, confirm_final=False)
        self.cli("gen", "-e", "1")
        with mock.patch("dramaforge.assemble.os.replace", side_effect=PermissionError(13, "in use")), \
                self.assertRaisesRegex(SystemExit, "error: can't replace .*close the player"):
            self.cli("build", "-e", "1")
        self.assertIn("nothing to do", self.cli("run"))

    def test_free_upscales_wait_while_a_paid_tool_goes_on(self):
        self.keep("P01", "P02")
        self.pictures()
        self.settings(visual_review=False, confirm_final=False, budget_usd=50)
        self.cli("gen", "-e", "1", "--shots", "P01")
        self.download("ep01_P01_t01")
        self.cli("gen", "-e", "1", "--shots", "P01")
        self.cli("flow", "upscale", "-e", "1")
        with mock.patch.dict(os.environ, {"FAL_KEY": "x"}):
            self.cli("workflow", "seedance")
            self.assertIn("generate 1 shots (P02)", next_steps(self.p)[0].what)

    def test_writing_breaks_at_the_comma_and_wide_tables_stay_tables(self):
        def words(*a):
            return [r.split("}")[-1] for r in layout(*a).rows if "\\p1" not in r]
        self.assertEqual(words("告示", "印刷", ["本店監視器24小時錄影中，偷竊者依法究辦"]),
                         ["本店監視器24小時錄影中，", "偷竊者依法究辦"])
        for cell in ("113年12月31日", "0912-345-678", "晚班 22:00-06:00", "大夜班 23:00～07:00", "店長兼任大夜班代理人"):
            sheet = layout("紙張", "印刷表格", ["班表", f"初一：{cell}", "初二：店長"]).rows
            self.assertGreater(sum("\\p1" in r for r in sheet), 4, cell)  # the lines of the table
        sizes = {r.split("\\fs")[1].split("\\")[0] for r in
                 layout("紙張", "印刷", ["1. 不要回頭", "2. 不要應門", "3. 不要說話"]).rows if "\\fs" in r}
        self.assertEqual(len(sizes), 1)
        words("紙張", "印刷表格", ["，甲：乙"])
        self.assertEqual(words("紙張", "印刷表格", ["班表", "22：00～06：00：阿哲", "初二：22：00"]),
                         ["班表", "22：00～06：00", "阿哲", "初二", "22：00"])
        self.assertNotIn("第一條", words("紙張", "印刷", ["第一條 凌晨三點後不要開後門，也不要回應敲門聲"]))
        rules = ["一、凌晨三點後不要開後門，也不要回應敲門聲", "二、看到穿雨衣的客人請低頭"]
        self.assertEqual(words("紙張", "印刷", rules),
                         ["一、凌晨三點後不要開後門，", "也不要回應敲門聲", "二、看到穿雨衣的客人請低頭"])
        self.assertEqual(len({r.split("\\fs")[1].split("\\")[0] for r in
                              layout("紙張", "印刷", ["①不要回頭", "②不要應門", "③不要說話"]).rows if "\\fs" in r}), 1)

    def test_trimming_an_upscaled_take_keeps_the_upscale(self):
        self.keep("P01")
        self.pictures()
        self.settings(visual_review=False, confirm_final=False)
        self.cli("run")
        self.download("ep01_P01_t01")
        self.cli("run")
        shutil.copy(self.p.resolve(self.ep.shots[0].selected_take), self.p.p("handoff", "inbox", "up_ep01_P01_t01.mp4"))
        self.cli("run")  # put there by hand
        self.assertTrue(self.ep.shots[0].selected_take.endswith("t01_1080p.mp4"))
        self.cli("select", "-e", "1", "P01", "t01", "--trim", "0.5")
        self.assertTrue(self.ep.shots[0].selected_take.endswith("t01_1080p.mp4"))
        self.ep.shots[0].selected_take = "takes/ep01/P01/t01.mp4"  # by hand in the shot list
        self.p.save_episode(self.ep)
        out = self.cli("run")
        self.assertNotIn("just run", out)
        self.assertEqual((self.ep.shots[0].selected_take, self.ep.shots[0].trim_start), ("takes/ep01/P01/t01_1080p.mp4", 0.5))

    def test_gemini_app_pictures_need_names_too(self):
        self.settings(video_providers=["gemini-app"], image_providers=["gemini-app"])
        self.cli("run")
        folder = self.tmp / "g"
        folder.mkdir()
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=180x320:d=1", "-frames:v", "1",
             str(folder / "download.png")])
        self.assertIn("STOPPED", self.cli("flow", "ingest", "--from", str(folder)))
        (folder / "download.png").unlink()
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=4", "-c:a", "aac", str(folder / "voice.mp4")])
        self.assertNotIn("STOPPED", self.cli("flow", "ingest", "--from", str(folder)))

    def test_a_named_account_is_not_an_account_error(self):
        self.keep("P01")
        self.pictures()
        self.settings(account="帳號B", prices={"flow:360p": 0.01, "flow:720p": 0.01}, budget_usd=5)
        Ledger(self.root).record(kind="video", episode=1, shot="P01", tool="flow", model="m", prompt="", refs=[],
                                 output=None, extra={"account": "帳號B"})
        self.assertIn("already had a paid try", next_steps(self.p)[0].what)

    def test_no_voice_service_stops_before_the_cut(self):
        self.keep("P01")
        self.ep.shots[0].lines = [Line("narrator", "那天晚上", mode="vo")]
        self.p.save_episode(self.ep)
        self.pictures()
        self.settings(visual_review=False, flow_upscale=None, confirm_final=False, tts_providers=["mock"])
        self.cli("run")
        self.download("ep01_P01_t01")
        self.assertIn("no voice service", self.cli("run"))
        self.cli("build", "-e", "1")  # a rough cut, on purpose
        self.assertEqual(next_steps(self.p), [])

    def test_line_breaks_keep_brackets_and_typed_colons_make_a_table(self):
        for text in ("店長說「快跑」然後就消失了再也沒有回來", "看《大夜班守則》第三條和第四條", "簽名並交給「店長」本人"):
            for most in (5, 6, 7, 8, 9):
                for row in _wrap(text, most) or []:
                    self.assertNotIn(row[-1], "「『（《", (text, most))
                    self.assertNotIn(row[0], "」』）》", (text, most))
        typed, right = (layout("紙張", "印刷表格", ["班表", f"初一{c}阿哲", f"初二{c}店長 22:00"]).rows for c in ":：")
        self.assertEqual(typed, right)

    def test_paid_generation_asks_for_a_limit_first(self):
        self.keep("P01", "P02")
        self.pictures()
        self.settings(budget_usd=None)
        with mock.patch.dict(os.environ, {"FAL_KEY": "x"}):
            self.assertIn("no spending limit", self.cli("workflow", "seedance"))
            with mock.patch("dramaforge.cli.generate_episode") as gen:
                self.assertIn("ask the user", self.cli("run"))
            gen.assert_not_called()
            self.assertIn("limit US$20", self.cli("workflow", "--budget", "20"))
            self.assertEqual((self.p.config.budget_usd, self.p.config.video_providers[0]), (20.0, "seedance-fal"))
            self.assertEqual(next_steps(self.p)[0].kind, "run")

    def test_a_shot_that_goes_on_from_a_new_take_is_looked_at_again(self):
        self.keep("P04", "P05")
        self.pictures()
        self.cli("run")
        for take, card in (("t01", "ep01_P04_t01"), ("t01", "ep01_P05_t01")):
            self.download(card)
            self.cli("run")
        self.cli("review", "-e", "1", "P04", "pass")
        self.cli("review", "-e", "1", "P05", "pass")
        self.assertEqual(not_looked_at(self.p, self.ep), [])
        shutil.copy(self.p.resolve("takes/ep01/P04/t01.mp4"), self.p.resolve("takes/ep01/P04/t02.mp4"))
        self.cli("select", "-e", "1", "P04", "t02")
        self.assertEqual(not_looked_at(self.p, self.ep), ["P04", "P05"])

    def test_a_card_with_an_old_first_frame_is_written_again(self):
        self.keep("P04", "P05")
        self.pictures()
        self.cli("run")
        self.download("ep01_P04_t01")
        self.cli("run")
        self.assertEqual([c["card"] for c in todo(load_cards(self.p))], ["ep01_P05_t01"])
        self.cli("review", "-e", "1", "P04", "fail", "--note", "臉")
        self.assertEqual(todo(load_cards(self.p)), [])  # waits for the new P04
        self.cli("run")
        self.assertEqual([c["card"] for c in todo(load_cards(self.p))], ["ep01_P04_t02"])
        self.download("ep01_P04_t02")
        self.cli("run")
        (card,) = todo(load_cards(self.p))
        self.assertEqual(card["card"], "ep01_P05_t01")
        self.assertIn("P04_t02", "".join(f["path"] for f in card["files"]))

    def test_move_waits_for_the_shot_to_go_on_from(self):
        self.keep("P04", "P05")
        self.pictures()
        self.cli("run")
        self.download("ep01_P04_t01")
        self.cli("gen", "-e", "1")
        self.cli("review", "-e", "1", "P04", "fail", "--note", "臉")
        self.cli("workflow", "gemini-app")
        self.assertIn("[browser] generate 1 cards in Gemini app", self.cli("run"))
        self.assertNotIn("ep01_P05", self.p.p("handoff", "BATCH.md").read_text(encoding="utf-8"))

    def test_gemini_downloads_need_names_and_second_takes_stay_second(self):
        self.keep("P01", "P02")
        self.pictures()
        self.cli("gen", "-e", "1", "--takes", "2")
        self.download("ep01_P01_t01")
        self.cli("gen", "-e", "1", "--takes", "2")
        self.cli("workflow", "gemini-app")
        cards = {c["card"]: c for c in todo(load_cards(self.p))}
        self.assertEqual(sorted(cards), ["ep01_P01_t02", "ep01_P02_t01"])
        self.assertEqual({c["provider"] for c in cards.values()}, {"gemini-app"})
        self.assertEqual({c.get("replaces") for c in cards.values()}, {None})
        got = self.tmp / "dl"
        got.mkdir()
        MockVideo().generate(VideoRequest(1, "x", "x", 5), got / "download.mp4")
        self.assertIn("STOPPED", self.cli("flow", "ingest", "--from", str(got)))

    def test_reference_picture_can_be_made_again(self):
        self.keep("P01")
        self.pictures()
        self.cli("run")
        self.cli("refs", "--force", "--only", "azhe")
        self.assertEqual([c["card"] for c in todo(load_cards(self.p)) if c["type"] == "image"], ["img_azhe_sheet"])
        self.assertEqual(len(list(self.p.p("refs", "old").glob("azhe_sheet_*.png"))), 1)
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=180x320:d=1", "-frames:v", "1",
             str(self.p.p("handoff", "inbox", "img_azhe_sheet.png"))])
        self.cli("run")
        for f in self.p.p("handoff", "assets").rglob("reference_azhe_sheet.png"):  # the open video card shows the new one
            self.assertEqual(f.read_bytes(), self.p.p("refs", "azhe_sheet.png").read_bytes())

    def test_paid_pictures_and_voices_ask_first(self):
        self.keep("P01", "P02")
        self.settings(video_providers=["mock"], image_providers=["gemini-image"], tts_providers=["gemini-tts"])
        for c in self.p.bible.characters:
            c.voice = {"provider": "gemini-tts", "voice": "Kore"}
        self.p.p("bible.json").write_text(to_json(self.p.bible), encoding="utf-8")
        self.ep.shots[0].lines = [Line(self.p.bible.characters[0].id, "好", 0.3, "vo")]
        self.p.save_episode(self.ep)
        paid = mock.Mock(side_effect=AssertionError("paid"))
        with mock.patch.multiple(GeminiImage, available=lambda s: True, generate=paid), \
                mock.patch.multiple(GeminiTTS, available=lambda s: True, synthesize=paid):
            self.assertIn("[human] 3 reference images are missing and gemini-image charges", self.cli("run"))
            self.pictures()
            self.assertRegex(self.cli("run"), r"\[human\] .*1 voice lines with gemini-tts")

    def test_storyboard_page_is_made_again_when_a_character_changes(self):
        self.keep("P01")
        self.settings(video_providers=["mock"], confirm_storyboard=True)
        self.pictures()
        self.cli("run")
        self.assertEqual(next_steps(self.p)[0].kind, "human")
        board = self.p.p("out", "ep01_board.html")
        os.utime(board, (board.stat().st_atime, self.p.p("bible.json").stat().st_mtime - 5))
        self.assertIn("storyboard page", next_steps(self.p)[0].what)

    def test_image_cards_move_too(self):
        self.cli("refs")
        self.assertEqual(next_steps(self.p)[0].kind, "browser")
        self.cli("workflow", "gemini-app")
        cards = todo(load_cards(self.p))
        self.assertTrue(cards)
        self.assertEqual({(c["type"], c["provider"]) for c in cards}, {("image", "gemini-app")})

    # ---- stops
    def test_run_goes_through_with_a_stop_for_each_decision(self):
        self.settings(video_providers=["mock"], image_providers=["mock"], auto_retry=1, confirm_storyboard=True,
                      visual_review=True, confirm_final=True)
        self.keep("P01", "P02")
        out = self.cli("run")
        self.assertIn("[human] ep01: show the user", out)
        self.assertFalse(any(s.selected_take for s in self.ep.shots))  # nothing is made before the go-ahead
        self.cli("approve", "-e", "1")
        self.assertIn("[review]", self.cli("run"))
        self.assertTrue((self.root / "out/ep01_board.html").exists())

        pictures = self.cli("review", "-e", "1")
        self.assertIn("2 to look at", pictures)
        self.assertTrue((self.root / "log/reviews/ep01_P01_t01.jpg").exists())
        with self.assertRaises(SystemExit):
            self.cli("review", "-e", "1", "P01", "fail")  # says nothing about what is wrong
        self.cli("review", "-e", "1", "P02", "pass")
        self.cli("review", "-e", "1", "P01", "fail", "--note", "假字")
        self.assertIsNone(self.ep.shots[0].selected_take)
        self.cli("run")
        self.assertTrue(self.ep.shots[0].selected_take.endswith("t02.mp4"))
        self.assertIn("(P01)", next_steps(self.p)[0].what)
        self.cli("review", "-e", "1", "P01", "fail", "--note", "還是假字")
        self.assertEqual(failed_looks(self.p, 1, self.ep.shots[0]), 2)
        self.assertEqual(next_steps(self.p)[0].kind, "human")  # used up the retries: ask, don't go on

        self.cli("select", "-e", "1", "P01", "t01")
        self.cli("review", "-e", "1", "P01", "pass", "--note", "使用者接受")
        self.assertIn("the user watches", self.cli("run"))
        self.cli("approve", "-e", "1", "--final")
        self.assertEqual(next_steps(self.p), [])
        self.ep.shots[1].duration -= 0.25
        self.p.save_episode(self.ep)  # a later change: build again and watch again
        self.assertIn("the user watches", self.cli("run"))


if __name__ == "__main__":
    unittest.main()
