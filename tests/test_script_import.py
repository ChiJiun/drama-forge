"""Script template -> project files (no ffmpeg, no network)."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dramaforge import script_import
from dramaforge.cli import main
from dramaforge.project import Project
from dramaforge.prompts import build_prompt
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
                ("合計：86 秒", "合計：86 秒\n\n#### 第 2 集：不見了", "剛好三個 #"),
                ("合計：86 秒", "合計：86 秒\n\n## 7. 補充\n\nS05 要慢動作", "看不懂標題「7. 補充」"),
                ("合計：86 秒", "- 備註：S05 要慢動作\n\n合計：86 秒", "看不懂這一行「- 備註：S05 要慢動作」"),
                ("## 4. 場景（每個場景一份）\n", "## 4. 場景（每個場景一份）\n\n都在晚上拍\n", "看不懂這一行「都在晚上拍」"),
                ("- 臉與髮型（必填）：黑色短髮，", "\n有鬍渣\n- 臉與髮型（必填）：黑色短髮，", "看不懂這一行「有鬍渣」"),
                ("| S19 |", "S19 |", "都要用半形的「|」"),
                ("| S19 |", "｜ S19 |", "都要用半形的「|」"),
                ("| T2 | 紙張", "| T3 | 紙張", "畫面文字「T3」沒有任何一鏡用到"),
                ("### 店長\n", "### 【角色名】\n", "沒有寫名稱"),
                ("### 第 1 集：年終", "### 第【】集：年終", "沒有寫是第幾集"),
                ("寫實、深夜冷色日光燈、輕微底片顆粒", "【例：復古錄影帶】", "還有【】"),
                ("- Flow 點數上限（選 A 必填）：300", "- Flow 點數上限（選 A 必填）：1千點", "要是一個數字"),
                ("- 選版本：A", "- 選版本：A／B", "選版本要填 A 或 B"),
                (line, "阿哲：謝謝！ 路人：不客氣", "「路人：」看起來是另一個人說話"),
                (line, "阿哲（OS）：我完了", "內心話"),
                (line, "阿哲（心想）：我完了", "內心話"),
                (line, "阿哲〔慌張，OS〕：我完了", "內心話"),
                (line, "阿哲：（鞠躬）謝謝", "會被唸出來"),
                ("阿哲雙手接過紅包鞠躬", "接 S03 的動作：鞠躬", "請寫成「接 S03：動作」"),
                ("阿哲雙手接過紅包鞠躬", "阿哲鞠躬（接 S03）", "畫面動作提到「S03」"),
                ("冷白日光燈，外面下雨\n", "冷白日光燈\n\n場景裡的海報是藍色的\n", "看不懂這一行「場景裡的海報是藍色的」"),
                ("- 選版本：A", "- 選版本：A 或 B", "只寫字母"),
                ("- Flow 點數上限（選 A 必填）：300", "- Flow 點數上限（選 A 必填）：每集 300 點", "整部作品的合計"),
                ("阿哲雙手接過紅包鞠躬", "接上一鏡的動作，阿哲鞠躬", "請寫成「接 S03：動作」")):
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
        for new in ("承上一鏡：阿哲鞠躬", "延續 S03：阿哲鞠躬", "接鏡頭 S03：阿哲鞠躬", "接上一個鏡頭：阿哲鞠躬", "接 s03：阿哲鞠躬", "接上一鏡：阿哲鞠躬", "「接 S03：」阿哲鞠躬", "**接 S03：**阿哲鞠躬"):
            _, _, (ep,), _ = parsed("阿哲雙手接過紅包鞠躬", new)
            self.assertEqual((ep.shots[3].continue_from, ep.shots[3].action), ("S03", "阿哲鞠躬"), new)
        _, _, (ep,), _ = parsed("阿哲雙手接過紅包鞠躬", "接 3 通電話，阿哲鞠躬")
        self.assertEqual((ep.shots[3].continue_from, ep.shots[3].action), (None, "接 3 通電話，阿哲鞠躬"))
        _, bible, _, _ = parsed("黑色短髮，黑色粗框眼鏡，偏瘦", "黑色短髮\n黑色粗框眼鏡，偏瘦")  # no indent
        self.assertIn("黑色短髮，黑色粗框眼鏡，偏瘦", bible.characters[0].description)
        _, bible, _, _ = parsed("- 絕對不要出現的東西（選填）：無", "• 絕對不要出現的東西（選填）：\n蛇、小孩")
        self.assertIn("蛇、小孩", bible.negative)
        _, _, (ep,), _ = parsed("阿哲〔感動〕：謝謝店長！", "阿哲（內心慌張但裝鎮定）：謝謝店長！")
        self.assertEqual(ep.shots[3].lines[0].style, "內心慌張但裝鎮定")
        other = EXAMPLE.replace("### 店長", "### 阿哲（便服）\n" + EXAMPLE.split("### 阿哲\n")[1].split("### 店長")[0] + "### 店長")
        (ep,) = parse_script(other.replace("| S04 | 4 | 便利商店 | 阿哲 |", "| S04 | 4 | 便利商店 | 阿哲（便服） |")
                             .replace("阿哲〔感動〕：謝謝店長！", "阿哲（便服）〔感動〕：謝謝店長！"))[2]
        self.assertEqual((ep.shots[3].characters, ep.shots[3].lines[0].speaker, ep.shots[3].lines[0].style),
                         (["c02"], "c02", "感動"))
        _, _, (ep,), _ = parsed("| S07 | 4 |", "<!-- 想再改 -->\n| S07 | 4 |")
        self.assertEqual(len(ep.shots), 19)
        section = EXAMPLE[EXAMPLE.index("## 5."):]  # the whole section copied for the next episode
        eps = parse_script(EXAMPLE + "\n" + section.replace("第 1 集", "第 2 集", 1))[2]
        self.assertEqual([(e.number, len(e.shots)) for e in eps], [(1, 19), (2, 19)])
        episode = EXAMPLE[EXAMPLE.index("### 第 1 集"):]
        eps = parse_script(EXAMPLE + "\n" + episode.replace("第 1 集", "第十二集", 1))[2]
        self.assertEqual([(e.number, len(e.shots)) for e in eps], [(1, 19), (12, 19)])

    def test_voice_and_tone_reach_the_video_model(self):
        with tempfile.TemporaryDirectory() as d:
            p, _, _ = import_script(Path(d) / "show", TEMPLATES / "script-example.md")
            shots = {s.id: build_prompt(p, s) for s in p.load_episode(1).shots}
        self.assertIn('阿哲 (voice: 年輕男生，偏低，講話慢; tone: 小聲) says in Taiwanese Mandarin: "等一下，初八是誰？"',
                      shots["S12"])
        self.assertIn("店長 (voice: 熱情，很會凹人; tone: 得意) says", shots["S08"])
        self.assertIn("Avoid: watermark, logo, readable brand names, on-screen text", shots["S12"])  # not "avoid no logo"

    def test_every_field_goes_somewhere(self):
        """A mark in every field of the template: it reaches the prompts, or is one of the known others."""
        fields = {"類型與語氣（必填）：輕喜劇": "p", "畫面風格（選填）：寫實": "p", "絕對不要出現的東西（選填）：": "p", "年齡、性別（必填）：21": "p",
                  "臉與髮型（必填）：黑色": "p", "服裝，含顏色（必填）：": "p", "一個辨識特徵（必填）：": "p", "個性與說話方式（必填）：": "p",
                  "聲音（選填）：": "p", "地點與時間（必填）：": "p", "一定要有的東西（必填）：": "p", "光線與天氣（選填）：": "p",
                  "環境動態（選填）：": "p", "劇名（必填）：": "title"}
        for label in script_import.WORK + script_import.PERSON + script_import.PLACE:
            if label not in ("一句話故事", "這次要做的集數"):  # the template says these are for people; and a check
                key = label.replace(" ", "")
                self.assertTrue(any(f.replace(" ", "").startswith(key) for f in fields), label)
        for field, goes in fields.items():
            self.assertIn(field, EXAMPLE)
            config, bible, (ep,), _ = parse_script(EXAMPLE.replace(field, field + "記號甲", 1))
            shots = [build_prompt(mock.Mock(bible=bible), s) for s in ep.shots if s.lines]
            self.assertTrue(any("記號甲" in x for x in shots) if goes == "p" else "記號甲" in config.title, field)
        row = "| S03 | 5 | 便利商店 | 店長、阿哲 | 店長笑著雙手遞紅包給阿哲 | 店長〔熱情〕：阿哲，今年辛苦了，年終。 | 無 | 中景 | |"
        self.assertIn(row, EXAMPLE)
        new = "| S03 | 5 | 便利商店 | 店長、阿哲 | 店長甲笑 | 店長〔乙熱情〕：阿哲，丙年終。 | 無 | 中景丁 | 戊聲 |"
        _, bible, (ep,), _ = parse_script(EXAMPLE.replace(row, new))
        said = build_prompt(mock.Mock(bible=bible), ep.shots[2])
        for mark in "甲乙丙丁戊":
            self.assertIn(mark, said)
        self.assertIn("| T2 | 物件特寫 | |", EXAMPLE)
        _, _, _, notes = parse_script(EXAMPLE.replace("| T2 | 物件特寫 | |", "| T2 | 物件特寫 | 紙張聲 |"))
        self.assertIn("S13「紙張聲」", "".join(notes))  # a text card has no sound of its own

    def test_no_retries_means_none(self):
        field = "- 每鏡最多重生幾次："
        rest = next(x for x in EXAMPLE.splitlines() if x.startswith(field))
        for value, tries in (("無", 0), ("沒有", 0), ("0", 0), ("3 次", 3), ("", 2), ("【預設 2 次】", 2)):
            self.assertEqual(parse_script(EXAMPLE.replace(rest, field + value))[0].auto_retry, tries, value)

    def test_mirrors_and_phone_cameras_are_not_shots(self):
        for action in ("阿哲對著手機前鏡頭比讚", "阿哲看著眼前鏡子裡的自己", "阿哲把字條貼上鏡子"):
            _, _, (ep,), _ = parse_script(EXAMPLE.replace("阿哲雙手接過紅包鞠躬", action))
            self.assertEqual((ep.shots[3].action, ep.shots[3].continue_from), (action, None))

    def test_what_the_template_leaves_open(self):
        cast = "| S04 | 4 | 便利商店 | 阿哲 | 阿哲雙手接過紅包鞠躬 | 阿哲〔感動〕：謝謝店長！ | 無 | "
        self.assertIn(cast + "近景", EXAMPLE)
        for camera, size, said in (("CU 慢推", "CU", False), ("半身，慢推", "MS", True), ("中景", "MS", False), ("", "MS", False)):
            _, _, (ep,), notes = parse_script(EXAMPLE.replace(cast + "近景", cast + camera))
            self.assertEqual((ep.shots[3].size, any("看不出鏡位" in n for n in notes)), (size, said), camera)
        voice = next(x for x in EXAMPLE.splitlines() if x.startswith("- 聲音（選填）："))
        light = next(x for x in EXAMPLE.splitlines() if x.startswith("- 光線與天氣（選填）："))
        look = next(x for x in EXAMPLE.splitlines() if x.startswith("- 畫面風格（選填）："))
        text = EXAMPLE
        for line in (voice, light, look):
            text = text.replace(line, line.split("：")[0] + "：無")
        _, bible, _, _ = parse_script(text)
        self.assertEqual(bible.characters[0].voice["style"], "老實，反應慢半拍")
        self.assertNotIn("無", bible.locations[0].description + bible.style)
        row = "| T1 | 【紙張／手機／告示】 | 【】 | 【印刷／手寫／手機訊息】 |"  # the template's own, not used
        parse_script(EXAMPLE.replace("| T2 | 紙張 |", row.replace("T1", "T9") + "\n| T2 | 紙張 |"))
        for old, new, said in (
                ("| 店長得意地比讚 |", "| 接 S07：店長得意地比讚 |", "S07 是文字鏡頭"),
                ("- Flow 點數上限（選 A 必填）：300", "- Flow 點數上限（選 A 必填）：1000/月", "整部作品的合計")):
            self.assertIn(said, self.problems(old, new))
        with self.assertRaisesRegex(ScriptError, "第 2 集：初八」寫在第 6 節"):
            parse_script(EXAMPLE + "\n## 6. 交稿前檢查\n\n### 第 2 集：初八\n")

    def test_a_voice_from_outside_the_frame(self):
        old = "| S04 | 4 | 便利商店 | 阿哲 |"
        _, bible, (ep,), _ = parse_script(EXAMPLE.replace(old, "| S04 | 4 | 便利商店 | 店長 |"))
        said = build_prompt(mock.Mock(bible=bible), ep.shots[3])
        self.assertIn("says from off screen, not seen, in Taiwanese Mandarin", said)
        self.assertIn("closed mouth", said)

    def test_choices_the_program_cannot_carry_out_are_passed_on(self):
        text = EXAMPLE
        for old, new in (("- 選版本：A", "- 選版本：B"), ("- 審片：A", "- 審片：B"), ("- 旁白：沒有", "- 旁白：有"),
                         ("合計：86 秒", "合計：90 秒"), ("這次要做的集數（必填）：第 1 集", "這次要做的集數（必填）：第 1–3 集"),
                         ("- 影片生成方式：A", "- 影片生成方式：B. Seedance"), ("- 對白聲音：A", "- 對白聲音：B"),
                         ("| S04 | 4 | 便利商店 | 阿哲 |", "| S04 | 4 | 便利商店 | 店長 |"), ("選 B 或 C 必填）：", "選 B 或 C 必填）：15")):
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        config, _, _, notes = parse_script(text)
        for said in ("選版本填 B", "審片填 B", "旁白填了「有」", "合計寫 90 秒，分鏡表加起來是 86 秒", "劇本裡只有第 1 集",
                     "替每個角色挑聲線", "S04：說話的「阿哲」不在這一鏡"):
            self.assertTrue(any(said in n for n in notes), said)
        self.assertEqual(config.final_resolution, "720p")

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
