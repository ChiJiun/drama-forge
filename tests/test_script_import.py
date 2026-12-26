"""Script template -> project files (no ffmpeg, no network)."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from dramaforge.cli import main
from dramaforge.project import Project
from dramaforge.schema import validate_episode
from dramaforge.script_import import ScriptError, parse_script

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
EXAMPLE = (TEMPLATES / "script-example.md").read_text(encoding="utf-8")


class ScriptImportTest(unittest.TestCase):
    def problems(self, old, new):
        self.assertIn(old, EXAMPLE)
        with self.assertRaises(ScriptError) as e:
            parse_script(EXAMPLE.replace(old, new, 1))
        return str(e.exception)

    def test_example_becomes_a_valid_contest_project(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            root = Path(d) / "show"
            main(["import", str(root), str(TEMPLATES / "script-example.md")])
            p = Project.load(root)
            ep = p.load_episode(1)
            self.assertEqual(validate_episode(ep, p.bible, p.config.spec), [])
            with self.assertRaises(SystemExit):  # never overwrite a project
                main(["import", str(root), str(TEMPLATES / "script-example.md")])
        self.assertEqual((len(ep.shots), ep.duration), (19, 86.0))
        self.assertEqual((p.config.video_providers, p.config.flow_credits_available, p.config.auto_retry),
                         (["flow"], 300, 2))
        self.assertEqual([c.name for c in p.bible.characters], ["阿哲", "店長"])
        s3, s7 = ep.shots[2], ep.shots[6]
        self.assertEqual((s3.size, s3.lines[0].speaker, s3.lines[0].mode, s3.lines[0].text),
                         ("MS", "c02", "native", "阿哲，今年辛苦了，年終。"))
        self.assertEqual((s7.kind, s7.size), ("still", "INSERT"))
        self.assertIn("春節排班表，初一到初七：阿哲", s7.notes)
        self.assertIn("S07、S13", out.getvalue())

    def test_mistakes_are_named(self):
        self.assertIn("S03：台詞", self.problems("阿哲，今年辛苦了，年終。", "很長的台詞" * 6))
        self.assertIn("人物「路人」", self.problems("| S01 | 4 | 便利商店 | 店長 |", "| S01 | 4 | 便利商店 | 路人 |"))
        self.assertIn("81.0-99.0s", self.problems("| S01 | 4 |", "| S01 | 40 |"))
        self.assertIn("文字「T9」", self.problems("| T1 | 物件特寫", "| T9 | 物件特寫"))
        self.assertIn("花費上限", self.problems("- 影片生成方式：A", "- 影片生成方式：C"))
        self.assertIn("「服裝」沒有填", self.problems("深綠色店員背心，灰色連帽衣", "【】"))

    def test_two_speakers_continuation_and_paid_workflow(self):
        text = (EXAMPLE.replace("- 影片生成方式：A", "- 影片生成方式：C").replace("選 B 或 C 必填）：", "選 B 或 C 必填）：15")
                .replace("| 阿哲雙手接過紅包鞠躬 | 阿哲〔感動〕：謝謝店長！", "| 接 S03：阿哲鞠躬 | 阿哲：謝謝！／店長〔笑〕：不客氣。"))
        config, _, (ep,), _ = parse_script(text)
        self.assertEqual((config.video_providers, config.budget_usd), (["gemini-omni"], 15.0))
        s4 = ep.shots[3]
        self.assertEqual((s4.continue_from, s4.action, [ln.speaker for ln in s4.lines]), ("S03", "阿哲鞠躬", ["c01", "c02"]))
        self.assertLess(s4.lines[0].start, s4.lines[1].start)

    def test_blank_template_is_refused(self):
        with self.assertRaises(ScriptError) as e:
            parse_script((TEMPLATES / "script-template.md").read_text(encoding="utf-8"))
        self.assertIn("「劇名」沒有填", str(e.exception))


if __name__ == "__main__":
    unittest.main()
