"""Tests for living backgrounds (env_motion), 2V lint guardrails, visual board, and 0-credit animatic."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from dramaforge.animatic import build_animatic
from dramaforge.board import build_board
from dramaforge.lint import lint_episode
from dramaforge.media import run, summary
from dramaforge.project import Project
from dramaforge.prompts import build_prompt
from dramaforge.schema import Bible, Character, Episode, Line, Location, ProjectConfig, Shot, to_json


def _make_project(root: Path, *, locations: list[Location], shots: list[Shot]) -> tuple[Project, Episode]:
    cfg = ProjectConfig(
        title="Previs Test",
        video_providers=["mock"],
        image_providers=["mock"],
        tts_providers=["mock"],
    )
    bible = Bible(
        style="cinematic 9:16 Taiwan drama",
        negative="no watermark, no logo",
        characters=[
            Character(id="c01", name="阿哲", description="25yo Taiwanese man",
                      voice={"provider": "edge-tts", "voice": "zh-TW-YunJheNeural"}),
            Character(id="c02", name="小美", description="24yo Taiwanese woman",
                      voice={"provider": "edge-tts", "voice": "zh-TW-HsiaoChenNeural"}),
        ],
        locations=locations,
    )
    ep = Episode(number=1, title="Test EP01", shots=shots)
    p = Project.init(root, cfg.title)
    p.p("project.json").write_text(to_json(cfg), encoding="utf-8")
    p.p("bible.json").write_text(to_json(bible), encoding="utf-8")
    p = Project.load(root)
    p.save_episode(ep)
    return p, ep


class PrevisAndLivingBgTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="df_previs_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_env_motion_inheritance_override_and_anti_freeze_camera(self):
        loc_live = Location(id="l01", name="騎樓", description="rainy arcade",
                            env_motion="fine rain streaks falling through green streetlight halo")
        loc_empty = Location(id="l02", name="房間", description="small room")
        ff = self.tmp / "refs" / "f1.png"
        ff.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=navy:s=360x640:d=0.1",
             "-frames:v", "1", str(ff)])

        s_inherit = Shot(id="S01", duration=4.0, size="MCU", kind="i2v", first_frame="refs/f1.png",
                         location="l01", characters=["c01"], camera="static 85mm", action="Azhe blinks slowly.")
        s_override = Shot(id="S02", duration=4.0, size="MS", kind="ref2v",
                          location="l01", characters=["c01"], camera="slow push-in",
                          env_motion="curtains swaying in wind", action="Azhe steps back.")
        s_none = Shot(id="S03", duration=3.0, size="CU", kind="i2v", first_frame="refs/f1.png",
                      location="l01", characters=["c01"], camera="static locked",
                      env_motion="none", action="Time freezes.")
        s_fallback = Shot(id="S04", duration=4.0, size="MCU", kind="ref2v",
                          location="l02", characters=["c01"], camera="handheld", action="Azhe nods.")

        p, _ = _make_project(self.tmp, locations=[loc_live, loc_empty],
                             shots=[s_inherit, s_override, s_none, s_fallback])

        p1 = build_prompt(p, s_inherit)
        self.assertIn("never a frozen static backdrop", p1)
        self.assertIn("Background motion: fine rain streaks falling through green streetlight halo.", p1)
        self.assertIn("breathing micro-drift", p1)
        self.assertIn("gentle hair strands", p1)

        p2 = build_prompt(p, s_override)
        self.assertIn("Background motion: curtains swaying in wind.", p2)
        self.assertNotIn("rain streaks", p2)
        self.assertNotIn("breathing micro-drift", p2)

        p3 = build_prompt(p, s_none)
        self.assertNotIn("Background motion:", p3)
        self.assertNotIn("breathing micro-drift", p3)

        p4 = build_prompt(p, s_fallback)
        self.assertIn("never looks like a frozen still photo", p4)

        # Backward compatibility: old JSON without env_motion loads cleanly
        raw_loc = {"id": "l99", "name": "舊場景", "description": "legacy"}
        raw_shot = {"id": "S99", "duration": 4.0, "size": "MS", "action": "walks", "location": "l99"}
        self.assertEqual(Location(**raw_loc).env_motion, "")
        self.assertIsNone(Shot.from_dict(raw_shot).env_motion)

    def test_2v_preflight_lint_guardrails(self):
        loc_no_env = Location(id="l01", name="大廳", description="hall")
        loc_with_env = Location(id="l02", name="窗邊", description="window",
                                env_motion="curtains gently swaying")
        bad_shots = [
            # 1) static i2v without env_motion + 2) SFX physical object 'bell' absent from action
            Shot(id="S01", duration=4.0, size="MCU", kind="i2v", location="l01", characters=["c01"],
                 camera="static 85mm", action="Azhe looks up.", sfx="crystal bell chimes",
                 lines=[Line(speaker="c01", text="我可以重抽嗎？98分！", mode="native")]),
            # 3) phone without unbranded/blank + 4) risky 2V motif 'mirror' + dense action in <=4s
            Shot(id="S02", duration=4.0, size="MS", kind="ref2v", location="l02", characters=["c01"],
                 camera="slow push-in",
                 action=("Azhe holds smartphone near a mirror then walks across then sits down then turns "
                         "and waves his arms repeatedly while checking every detail around the hallway."),
                 lines=[Line(speaker="c01", text="九十八分", spoken_text="九十八分", mode="native")]),
        ]
        p, ep = _make_project(self.tmp, locations=[loc_no_env, loc_with_env], shots=bad_shots)
        warns = "\n".join(lint_episode(p, ep))
        self.assertIn("frozen green-screen backdrop", warns)
        self.assertIn("physical object 'bell'", warns)
        self.assertIn("contains digits", warns)
        self.assertIn("polyphone word(s) 重抽", warns)
        self.assertIn("without explicit 'unbranded / blank / no logo / no UI'", warns)
        self.assertIn("1-shot-1-beat", warns)
        self.assertIn("high-risk 2V motif 'mirror'", warns)

        # Clean version clears all 5 warnings
        clean_shots = [
            Shot(id="S01", duration=4.0, size="MCU", kind="i2v", location="l02", characters=["c01"],
                 camera="static 85mm", action="Azhe looks up holding an unbranded matte black phone, blank screen, no logo, no UI.",
                 sfx="soft crystalline shimmer",
                 lines=[Line(speaker="c01", text="我可以重抽嗎？", spoken_text="我可以，蟲抽嗎？", mode="native")]),
        ]
        p_clean, ep_clean = _make_project(self.tmp / "clean", locations=[loc_with_env], shots=clean_shots)
        clean_warns = "\n".join(lint_episode(p_clean, ep_clean))
        self.assertNotIn("frozen green-screen", clean_warns)
        self.assertNotIn("physical object", clean_warns)
        self.assertNotIn("polyphone", clean_warns)
        self.assertNotIn("contains digits", clean_warns)
        self.assertNotIn("unbranded", clean_warns)
        self.assertNotIn("1-shot-1-beat", clean_warns)
        self.assertNotIn("high-risk 2V motif", clean_warns)

    def test_visual_board_and_zero_credit_animatic(self):
        loc = Location(id="l01", name="走廊", description="hallway",
                       ambience="room:indoor", env_motion="soft ceiling light flicker")
        ff = self.tmp / "refs" / "s02.png"
        ff.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x223344:s=360x640:d=0.1",
             "-frames:v", "1", str(ff)])

        shots = [
            Shot(id="S01", duration=3.0, size="MCU", kind="ref2v", location="l01", characters=["c01"],
                 camera="slow push-in", resolution="720p", action="Azhe glances up.",
                 lines=[Line(speaker="c01", text="我可以重抽嗎？", spoken_text="我可以，蟲抽嗎？", mode="native")]),
            Shot(id="S02", duration=3.0, size="MS", kind="i2v", first_frame="refs/s02.png",
                 location="l01", characters=["c01", "c02"], camera="pull-back",
                 action="Both turn toward the door.",
                 lines=[Line(speaker="narrator", text="系統已經開始倒數。", mode="vo")]),
            Shot(id="S03", duration=3.0, size="INSERT", kind="still", location="l01",
                 action="System card", notes="TEXT T1 [系統/結算] 系統結算：剩餘三秒"),
        ]
        p, ep = _make_project(self.tmp, locations=[loc], shots=shots)

        board_path = build_board(p, ep)
        html_text = board_path.read_text(encoding="utf-8")
        self.assertIn("胸上近景", html_text)
        self.assertIn('class="sketch"', html_text)
        self.assertIn('class="pbar"', html_text)
        self.assertIn("720p Hero", html_text)
        self.assertIn("動態背景：soft ceiling light flicker", html_text)
        self.assertIn("發音引導：我可以，蟲抽嗎？", html_text)

        out_mp4 = build_animatic(p, ep, voice_preview=True, width=360, height=640, log=lambda *_: None)
        self.assertTrue(out_mp4.exists())
        info = summary(out_mp4)
        self.assertEqual(info["width"], 360)
        self.assertEqual(info["height"], 640)
        self.assertTrue(info["has_audio"])
        self.assertAlmostEqual(info["duration"], 9.0, delta=0.6)
        # Animatic audio must stay isolated and never pollute production audio/ or ledger
        self.assertFalse(any(p.audio_dir(1).glob("*.wav")))
        self.assertFalse(p.p("log", "ledger.jsonl").exists())

    def test_narrative_continuity_lint_guardrails(self):
        locs = [Location(id=f"l0{i}", name=f"場{i}", description=f"loc {i}") for i in range(1, 6)]
        cfg = ProjectConfig(title="Continuity Test", video_providers=["mock"], image_providers=["mock"], tts_providers=["mock"])
        bible = Bible(
            style="cinematic 9:16",
            characters=[
                Character(id="c01", name="陳志哲", description="25yo man", voice={"provider": "edge-tts", "voice": "zh-TW-YunJheNeural"}),
                Character(id="c02", name="少年志哲", description="16yo boy", base_character="c01", voice={"provider": "edge-tts", "voice": "zh-TW-YunJheNeural"}),
                Character(id="c03", name="廠服志哲", description="fab suit", base_character="c01", voice={"provider": "edge-tts", "voice": "zh-TW-YunJheNeural"}),
                Character(id="c04", name="西裝志哲", description="suit", base_character="c01", voice={"provider": "edge-tts", "voice": "zh-TW-YunJheNeural"}),
            ],
            locations=locs,
        )
        shots = [
            Shot(id="S01", duration=4.0, size="MS", kind="ref2v", location="l01", characters=["c01"], action="walks"),
            Shot(id="S02", duration=4.0, size="MS", kind="ref2v", location="l02", characters=["c02"], action="walks"),
            Shot(id="S03", duration=4.0, size="MS", kind="ref2v", location="l03", characters=["c03"], action="walks"),
            Shot(id="S04", duration=4.0, size="MS", kind="ref2v", location="l04", characters=["c04"], action="walks"),
            Shot(id="S05", duration=4.0, size="INSERT", kind="still", location="l05", action="card", notes="TEXT T1 [識別/科技] 員工：陳志哲"),
        ]
        ep = Episode(number=1, title="Overloaded", shots=shots)
        p = Project.init(self.tmp / "cont", cfg.title)
        p.p("project.json").write_text(to_json(cfg), encoding="utf-8")
        p.p("bible.json").write_text(to_json(bible), encoding="utf-8")
        p = Project.load(self.tmp / "cont")
        p.save_episode(ep)

        warns = "\n".join(lint_episode(p, ep))
        self.assertIn("5 distinct locations", warns)
        self.assertIn("4 outfit/age variants", warns)
        self.assertIn("textcard mentions character name '陳志哲'", warns)

        # Introducing the name in earlier dialogue clears the cold-viewer textcard warning
        ep.shots[0].lines = [Line(speaker="c01", text="陳志哲，輪到你了。", mode="native")]
        warns2 = "\n".join(lint_episode(p, ep))
        self.assertNotIn("textcard mentions character name '陳志哲'", warns2)

    def test_board_and_lint_resilient_to_missing_refs_and_empty_episode(self):
        # Empty episode should not crash _pacing_bar_html / build_board / lint_episode
        empty_ep = Episode(number=2, title="Empty", shots=[])
        p, _ = _make_project(self.tmp, locations=[Location(id="l01", name="房", description="room")], shots=[])
        p.save_episode(empty_ep)
        board_empty = build_board(p, empty_ep)
        self.assertTrue(board_empty.exists())
        self.assertIsInstance(lint_episode(p, empty_ep), list)

        # Missing location/character IDs should render board with validation warnings instead of raising SchemaError
        bad_ep = Episode(
            number=3,
            title="BadRefs",
            shots=[
                Shot(
                    id="S01", duration=4.0, size="MS", kind="ref2v",
                    location="l99", characters=["c99"], action="walks",
                    lines=[Line(speaker="c99", text="你好", mode="vo")],
                )
            ],
        )
        p.save_episode(bad_ep)
        board_bad = build_board(p, bad_ep)
        html_txt = board_bad.read_text(encoding="utf-8")
        self.assertIn("[missing:l99]", html_txt)
        self.assertIn("[missing:c99]", html_txt)
        self.assertIsInstance(lint_episode(p, bad_ep), list)


if __name__ == "__main__":
    unittest.main()
