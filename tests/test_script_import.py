"""Script template -> project files (no ffmpeg, no network)."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dramaforge.cli import main
from dramaforge.project import Project
from dramaforge.schema import validate_episode
from dramaforge.script_import import ScriptError, import_script, parse_script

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
        self.assertIn("春節排班表／初一：阿哲", s7.notes)
        self.assertIn("S07、S13", out.getvalue())

    def test_mistakes_are_named(self):
        self.assertIn("S03：台詞", self.problems("阿哲，今年辛苦了，年終。", "很長的台詞" * 6))
        self.assertIn("人物「路人」", self.problems("| S01 | 4 | 便利商店 | 店長 |", "| S01 | 4 | 便利商店 | 路人 |"))
        self.assertIn("要在 81–99 秒", self.problems("| S01 | 4 |", "| S01 | 40 |"))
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
        for false_alarm in ("還有【】", "看不懂", "格，應該是"):  # the template's own blanks and notes are fine
            self.assertNotIn(false_alarm, str(e.exception))

    def test_nothing_is_dropped_without_saying_so(self):
        columns = "| 鏡 | 秒 | 場景 | 人物 | 畫面動作 | 台詞 | 文字 | 鏡位 | 音效 |"
        line = "阿哲〔感動〕：謝謝店長！"
        for old, new, said in (
                (columns, columns.replace("台詞", "對白"), "少了「台詞」"),
                (columns, columns.replace("人物", "角色"), "看不懂「角色」"),
                (line, "阿哲：謝謝！ 店長：不客氣", "S04：一格裡有兩個人說話"),
                (line, f"【{line}】", "還有【】"),
                (line, "阿哲：【公告】謝謝", "還有【】"),
                ("自動門叮咚、雨聲 |\n| S02", "自動門|雨聲 |\n| S02", "S01：這一列有 10 格"),
                ("| S11 | 4 |", "\n| S11 | 4 |", "表格中間不能空行"),
                ("| S02 |", "| S01/2 |", "只能用英文和數字"),
                ("| S02 |", "| s01 |", "重複"),
                ("| S01 | 4 |", "| S01 | 4-6 |", "要是一個數字"),
                ("阿哲雙手接過紅包鞠躬", "接 S99：阿哲鞠躬", "「S99」不是前面的鏡號"),
                ("- 臉與髮型（必填）", "- 髮型（必填）", "看不懂「髮型」"),
                ("- 生成前確認：A", "- 生成前確認：直接做", "生成前確認要填 A 或 B"),
                ("春節排班表／初一", "【春節排班表】／初一", "還有【】"),
                ("- 對白聲音：A", "- 對白聲音：配音服務", "要填 A 或 B"),
                ("- Flow 點數上限（選 A 必填）：300", "- Flow 點數上限（選 A 必填）：", "選 A 時一定要填"),
                ("合計：86 秒", "合計：86 秒\n\n### 下集預告\n\n內容", "看不懂標題「下集預告」"),
                ("合計：86 秒", "合計：86 秒\n\n#### 第 2 集：不見了", "剛好三個 #")):
            self.assertIn(said, self.problems(old, new), new)

    def test_other_ways_to_write_the_same(self):
        def parsed(old, new):
            self.assertIn(old, EXAMPLE)
            return parse_script(EXAMPLE.replace(old, new, 1))
        _, bible, _, _ = parsed("- 絕對不要出現的東西（選填）：無", "- 絕對不要出現的東西(選填): 蛇")
        self.assertIn("蛇", bible.negative)
        _, bible, _, _ = parsed("黑色短髮，黑色粗框眼鏡，偏瘦", "黑色短髮\n  - 黑色粗框眼鏡\n  偏瘦")
        self.assertIn("黑色短髮，黑色粗框眼鏡，偏瘦", bible.characters[0].description)
        for new in ("阿哲：謝謝/店長：不客氣", "阿哲(笑): 謝謝<br>店長：不客氣"):
            _, _, (ep,), _ = parsed("阿哲〔感動〕：謝謝店長！", new)
            self.assertEqual([(ln.speaker, ln.text) for ln in ep.shots[3].lines], [("c01", "謝謝"), ("c02", "不客氣")])
        _, _, (ep,), _ = parsed("阿哲雙手接過紅包鞠躬", "接 S03，阿哲鞠躬")
        self.assertEqual((ep.shots[3].continue_from, ep.shots[3].action), ("S03", "阿哲鞠躬"))
        episode = EXAMPLE[EXAMPLE.index("### 第 1 集"):]
        eps = parse_script(EXAMPLE + "\n" + episode.replace("第 1 集", "第十二集", 1))[2]
        self.assertEqual([(e.number, len(e.shots)) for e in eps], [(1, 19), (12, 19)])

    def test_other_files_in_the_folder_are_kept(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "show"
            root.mkdir()
            (root / "script.md").write_text("編劇原稿", encoding="utf-8")
            with self.assertRaisesRegex(ScriptError, "script.md"):
                import_script(root, TEMPLATES / "script-example.md")
            self.assertEqual([f.name for f in root.iterdir()], ["script.md"])
            (root / "script.md").write_bytes((TEMPLATES / "script-example.md").read_bytes())
            with mock.patch.object(Project, "save_episode", side_effect=OSError("disk full")), self.assertRaises(OSError):
                import_script(root, root / "script.md")
            import_script(root, root / "script.md")  # the failed try left nothing in the way
            (root / "big5.md").write_bytes("劇本".encode("big5"))
            with self.assertRaisesRegex(ScriptError, "UTF-8"):
                import_script(Path(d) / "other", root / "big5.md")


if __name__ == "__main__":
    unittest.main()
