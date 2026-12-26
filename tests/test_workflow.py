"""Text cards, moving to another account or app, and the stops of `next` / `run` (needs ffmpeg)."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from dramaforge.cli import main
from dramaforge.flow_batch import load_cards, todo
from dramaforge.generate import generate_episode, review_take
from dramaforge.ledger import Ledger
from dramaforge.media import run, summary
from dramaforge.next_step import next_steps
from dramaforge.project import Project
from dramaforge.providers.base import ProviderError, VideoRequest
from dramaforge.providers.mock import MockVideo
from dramaforge.providers.textcard import TextCardVideo, _fit, layout, parse_note
from dramaforge.review import failed_looks
from dramaforge.schema import validate_episode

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
