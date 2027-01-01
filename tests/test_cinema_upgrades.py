import tempfile
import unittest
from pathlib import Path

from dramaforge.audio import Cue, write_ass
from dramaforge.providers.textcard import layout
from dramaforge.schema import Episode, HudOverlay, Line, OutputSpec, Shot
from dramaforge.sfx import SFX_PRESETS, synthesize_preset


class CinemaUpgradeTests(unittest.TestCase):
    def test_hud_overlay_and_highlight_written_to_ass(self) -> None:
        ep = Episode(
            number=1,
            title="test",
            shots=[
                Shot(
                    id="S01",
                    duration=4.0,
                    size="MCU",
                    action="shock",
                    location="l01",
                    hud_overlays=[
                        HudOverlay(lines=["台灣伺服器", "陳志哲・家庭負債 230 萬", "地獄級"], style="alert", start=0.2, duration=2.5),
                        HudOverlay(lines=["智力:92", "努力:98"], style="stat", start=0.3, duration=2.0),
                        HudOverlay(lines=["租金入帳 ＋18,000", "付款人 陳志哲"], style="toast", start=0.1, duration=2.2),
                    ],
                )
            ],
        )
        cues = [Cue(0.1, 2.5, "我智力九十二，努力九十八耶！", "Dialogue", None, "S01", 2.5)]
        spec = OutputSpec()
        with tempfile.TemporaryDirectory() as td:
            ass_path = Path(td) / "subs.ass"
            write_ass(cues, spec, ass_path, ep=ep)
            txt = ass_path.read_text(encoding="utf-8")
            self.assertIn("Style: HUD", txt)
            self.assertIn(r"{\c&H0048D6FF&}九十二{\c&H00FFFFFF&}", txt)
            self.assertIn("台灣伺服器", txt)
            self.assertIn("即時通知", txt)
            self.assertIn("智力", txt)
            self.assertEqual(spec.subtitle_margin_v, 240)

    def test_textcard_auto_routes_system_keywords_to_dark_hud(self) -> None:
        ass = layout("告示", "印刷", ["台灣伺服器", "陳志哲・家庭負債 230 萬", "地獄級"])
        joined = "\n".join(ass.rows)
        # Crimson dark HUD accent instead of green school bulletin board (#324A24)
        self.assertIn("5252EB", joined)
        self.assertNotIn("324A24", joined)

    def test_new_foley_sfx_presets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for name in ("splash", "keys", "footstep", "boom"):
                self.assertIn(name, SFX_PRESETS)
                wav = synthesize_preset(name, Path(td) / f"{name}.wav")
                self.assertTrue(wav.exists())
                self.assertGreater(wav.stat().st_size, 10000)

    def test_shot_from_dict_parses_hud_overlays(self) -> None:
        s = Shot.from_dict({
            "id": "S02",
            "duration": 3.0,
            "size": "ELS",
            "action": "key drops",
            "location": "l01",
            "hud_overlays": [{"lines": ["A", "B"], "style": "reward", "start": 0.4, "duration": 2.0}],
        })
        self.assertEqual(len(s.hud_overlays), 1)
        self.assertEqual(s.hud_overlays[0].style, "reward")


if __name__ == "__main__":
    unittest.main()
