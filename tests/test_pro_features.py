"""Tests for Phase 3 pro workflow features: SFX layer, multi-segment BGM, flow watch, and auto QA."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from dramaforge.assemble import assemble_episode, check_spec
from dramaforge.cli import _split_csv
from dramaforge.flow_batch import watch_ingest
from dramaforge.generate import generate_episode
from dramaforge.lint import lint_episode
from dramaforge.media import summary
from dramaforge.project import Project
from dramaforge.qa import qa_episode, text_similarity
from dramaforge.schema import BgmSegment, Character, Episode, Line, Location, SfxCue, Shot, to_json, validate_episode
from dramaforge.sfx import SFX_PRESETS, build_bgm_track, build_sfx_track, synthesize_preset


def _make_tone_wav(path: Path, freq: float, duration: float, volume: float = 0.25) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", f"sine=frequency={freq}:duration={duration}:sample_rate=48000",
         "-af", f"volume={volume},aformat=channel_layouts=stereo",
         "-c:a", "pcm_s16le", str(path)],
        check=True,
    )
    return path


def _make_clip(path: Path, duration: float, *, audio_mode: str = "silent") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if audio_mode == "silent":
        aud = "anullsrc=channel_layout=stereo:sample_rate=48000"
    elif audio_mode in {"loud", "speech_clean_tail"}:
        aud = "sine=frequency=440:sample_rate=48000"
    else:
        raise ValueError(audio_mode)
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "lavfi", "-i", f"color=c=#203040:s=360x640:r=24:d={duration}",
           "-f", "lavfi", "-i", aud, "-t", f"{duration:.3f}"]
    if audio_mode == "speech_clean_tail":
        cmd += ["-af", f"atrim=0:{max(0.5, duration - 0.8):.2f},volume=2.0,apad=whole_dur={duration:.3f},aformat=channel_layouts=stereo"]
    elif audio_mode == "loud":
        cmd += ["-af", "volume=2.5,aformat=channel_layouts=stereo"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", str(path)]
    subprocess.run(cmd, check=True)
    return path


class ProFeaturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dramaforge_pro_"))
        self.proj = Project.init(self.tmp / "show", "測試劇")
        self.proj.config.video_providers = ["mock"]
        self.proj.config.image_providers = ["mock"]
        self.proj.config.tts_providers = ["mock"]
        self.proj.config.spec.min_seconds = 6.0
        self.proj.config.spec.max_seconds = 12.0
        self.proj.config.spec.target_seconds = 9.0
        self.proj.config.spec.preset = "veryfast"
        (self.proj.root / "project.json").write_text(to_json(self.proj.config), encoding="utf-8")

        self.proj.bible.characters = [
            Character(id="c01", name="阿哲", description="22歲工程師", voice={"provider": "mock", "voice": "v1"})
        ]
        self.proj.bible.locations = [
            Location(id="l01", name="辦公室", description="冷白日光燈辦公室")
        ]
        (self.proj.root / "bible.json").write_text(to_json(self.proj.bible), encoding="utf-8")
        self.proj = Project.load(self.proj.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sfx_presets_and_multi_segment_bgm_assemble(self):
        cache = self.tmp / "sfx_cache"
        for name in SFX_PRESETS:
            wav = synthesize_preset(name, cache / f"{name}.wav")
            self.assertTrue(wav.exists())
            info = summary(wav)
            self.assertTrue(info["has_audio"])
            self.assertGreater(info["duration"], 0.1)

        bgm_a = _make_tone_wav(self.proj.p("audio", "bgm_a.wav"), 220, 4.0)
        bgm_b = _make_tone_wav(self.proj.p("audio", "bgm_b.wav"), 330, 4.0)

        ep = Episode(
            number=1,
            title="音效與分段配樂測試",
            shots=[
                Shot(id="S01", duration=3.0, size="MCU", kind="t2v", action="開場", location="l01", characters=["c01"],
                     lines=[Line(speaker="c01", text="第一句台詞", start=0.2, mode="native")],
                     sfx_cues=[SfxCue(sound="preset:whoosh", start=0.0, gain_db=-4.0)]),
                Shot(id="S02", duration=3.0, size="INSERT", action="結算卡", location="l01", kind="still",
                     notes="TEXT T1 [系統/結算] 負債 230 萬／地獄級",
                     sfx_cues=[SfxCue(sound="preset:ding", start=0.05, gain_db=-3.0),
                               SfxCue(sound="preset:impact", start=1.2, gain_db=-6.0)]),
                Shot(id="S03", duration=3.0, size="MCU", kind="t2v", action="反轉", location="l01", characters=["c01"],
                     sfx_cues=[SfxCue(sound="preset:buzz", start=0.2, gain_db=-5.0)]),
            ],
            bgm_segments=[
                BgmSegment(file=bgm_a.relative_to(self.proj.root).as_posix(), start_shot="S01", end_shot="S01", fade_in=0.2, fade_out=0.2),
                BgmSegment(file="silence", start_shot="S02", end_shot="S02"),
                BgmSegment(file=bgm_b.relative_to(self.proj.root).as_posix(), start_shot="S03", end_shot="S03", gain_db=-14.0, fade_in=0.2, fade_out=0.2),
            ],
        )
        self.proj.save_episode(ep)
        ep = self.proj.load_episode(1)
        self.assertEqual(len(ep.shots[1].sfx_cues), 2)
        self.assertEqual(len(ep.bgm_segments), 3)
        self.assertEqual(validate_episode(ep, self.proj.bible, self.proj.config.spec), [])
        warns = lint_episode(self.proj, ep)
        self.assertFalse(any("no `bgm`" in w for w in warns))

        generate_episode(self.proj, ep, resolution="360p", takes=1, log=lambda *_: None)
        ep = self.proj.load_episode(1)
        bdir = self.proj.build_dir(1)
        sfx_wav = build_sfx_track(self.proj, ep, ep.duration, bdir)
        self.assertIsNotNone(sfx_wav)
        bgm_info = build_bgm_track(self.proj, ep, ep.duration, bdir)
        self.assertIsNotNone(bgm_info)
        self.assertTrue(bgm_info[1])

        out = assemble_episode(self.proj, ep, log=lambda *_: None)
        self.assertTrue(out.exists())
        self.assertEqual(check_spec(out, self.proj.config.spec), [])

    def test_sfx_and_bgm_validation_and_lint_guardrails(self):
        ep = Episode(
            number=1,
            title="護欄測試",
            shots=[
                Shot(id="S01", duration=3.0, size="MCU", action="測試", location="l01",
                     sfx_cues=[SfxCue(sound="preset:nonexistent", start=0.1),
                               SfxCue(sound="audio/missing.wav", start=5.0)]),
                Shot(id="S02", duration=4.0, size="MCU", action="測試2", location="l01"),
            ],
            bgm_segments=[
                BgmSegment(file="audio/missing_bgm.mp3", start_shot="S02", end_shot="S01"),
            ],
        )
        probs = validate_episode(ep, self.proj.bible, self.proj.config.spec)
        self.assertTrue(any("sfx_cue start" in x for x in probs))
        self.assertTrue(any("before start_shot" in x for x in probs))

        warns = lint_episode(self.proj, ep)
        self.assertTrue(any("unknown SFX preset" in w for w in warns))
        self.assertTrue(any("SFX audio file missing" in w for w in warns))
        self.assertTrue(any("bgm_segment file missing" in w for w in warns))

    def test_flow_watch_ingests_and_ignores_crdownload(self):
        self.proj.config.video_providers = ["flow"]
        (self.proj.root / "project.json").write_text(to_json(self.proj.config), encoding="utf-8")
        self.proj = Project.load(self.proj.root)
        ep = Episode(
            number=1,
            title="Watch測試",
            shots=[
                Shot(id="S01", duration=4.0, size="MCU", kind="t2v", action="測試", location="l01", characters=["c01"]),
                Shot(id="S02", duration=4.0, size="MCU", kind="t2v", action="測試2", location="l01", characters=["c01"]),
            ],
        )
        self.proj.save_episode(ep)
        generate_episode(self.proj, ep, resolution="360p", takes=1, log=lambda *_: None)

        dl = self.tmp / "Downloads"
        dl.mkdir()
        part = dl / "ep01_S01_t01.mp4.crdownload"
        part.write_bytes(b"partial")
        r1 = watch_ingest(self.proj, dl, interval=0.1, once=True, log=lambda *_: None)
        self.assertEqual(r1.matched, [])

        part.unlink()
        _make_clip(dl / "ep01_S01_t01.mp4", 4.0)
        _make_clip(dl / "ep01_S02_t01.mp4", 4.0)
        r2 = watch_ingest(self.proj, dl, interval=0.1, once=True, log=lambda *_: None)
        self.assertEqual(len(r2.matched), 2)
        self.assertTrue(self.proj.p("handoff", "inbox", "ep01_S01_t01.mp4").exists())
        self.assertTrue(self.proj.p("handoff", "inbox", "ep01_S02_t01.mp4").exists())

    def test_auto_qa_asr_heuristics_vision_and_apply(self):
        self.assertGreater(text_similarity("我還沒出生就欠錢？", "我還沒出生就欠錢"), 0.99)
        self.assertLess(text_similarity("我還沒出生就欠錢？", "完全不相關的台詞"), 0.3)

        t_clean = _make_clip(self.proj.p("takes", "ep01", "S01", "t01.mp4"), 3.0, audio_mode="speech_clean_tail")
        t_silent = _make_clip(self.proj.p("takes", "ep01", "S02", "t01.mp4"), 3.0, audio_mode="silent")
        t_clipped = _make_clip(self.proj.p("takes", "ep01", "S03", "t01.mp4"), 3.0, audio_mode="loud")

        ep = Episode(
            number=1,
            title="QA測試",
            shots=[
                Shot(id="S01", duration=3.0, size="MCU", action="說話正常", location="l01", characters=["c01"],
                     lines=[Line(speaker="c01", text="我還沒出生就欠錢？", start=0.2, mode="native")],
                     selected_take=t_clean.relative_to(self.proj.root).as_posix()),
                Shot(id="S02", duration=3.0, size="MCU", action="沒聲音", location="l01", characters=["c01"],
                     lines=[Line(speaker="c01", text="這句沒錄進去", start=0.2, mode="native")],
                     selected_take=t_silent.relative_to(self.proj.root).as_posix()),
                Shot(id="S03", duration=3.0, size="MCU", action="尾音切斷", location="l01", characters=["c01"],
                     lines=[Line(speaker="c01", text="這句尾音被切斷了", start=0.2, mode="native")],
                     selected_take=t_clipped.relative_to(self.proj.root).as_posix()),
            ],
        )
        self.proj.save_episode(ep)

        def fake_asr(wav: Path, lang: str) -> str:
            return "我還沒出生就欠錢" if "S01" in wav.name else "講錯字了"

        def fake_vision(sheet_path: Path, exp: str) -> tuple[bool, float, list[str]]:
            self.assertTrue(sheet_path.exists())
            if "沒聲音" in exp:
                return False, 0.4, ["face drift"]
            return True, 0.95, []

        results = qa_episode(
            self.proj, ep, run_asr=True, run_vision=True, apply=True,
            transcribe_fn=fake_asr, vision_fn=fake_vision,
        )
        by_id = {r.shot_id: r for r in results}
        self.assertTrue(by_id["S01"].passed)
        self.assertFalse(by_id["S02"].passed)
        self.assertTrue(any("silent" in x for x in by_id["S02"].issues))
        self.assertTrue(any("vision: face drift" in x for x in by_id["S02"].issues))
        self.assertFalse(by_id["S03"].passed)
        self.assertTrue(any("clipped tail" in x for x in by_id["S03"].issues))
        self.assertTrue(any("ASR mismatch" in x for x in by_id["S03"].issues))

        reloaded = self.proj.load_episode(1)
        self.assertIsNotNone(reloaded.shots[0].selected_take)
        self.assertIsNone(reloaded.shots[1].selected_take)
        self.assertIsNone(reloaded.shots[2].selected_take)

    def test_powershell_csv_arg_helper(self):
        self.assertEqual(_split_csv("S03,S09,S18"), ["S03", "S09", "S18"])
        self.assertEqual(_split_csv(["S03", "S09", "S18"]), ["S03", "S09", "S18"])
        self.assertEqual(_split_csv(["S03,S09", "S18"]), ["S03", "S09", "S18"])
        self.assertEqual(_split_csv(None), [])

    def test_edge_tts_provider_voice_style_and_synthesis(self):
        import sys
        import types
        from unittest import mock as _mock
        from dramaforge.providers import TTS_PROVIDERS, tts_provider
        from dramaforge.providers.base import TTSRequest
        from dramaforge.providers.edge_tts import parse_style, resolve_voice
        from dramaforge.sfx import synthesize_preset

        self.assertIn("edge-tts", TTS_PROVIDERS)
        prov = tts_provider("edge-tts")
        self.assertFalse(prov.paid)
        self.assertEqual(resolve_voice("male"), "zh-TW-YunJheNeural")
        self.assertEqual(resolve_voice("system"), "zh-TW-HsiaoYuNeural")
        self.assertEqual(resolve_voice("narrator"), "zh-TW-HsiaoChenNeural")
        self.assertEqual(resolve_voice("zh-TW-YunJheNeural"), "zh-TW-YunJheNeural")
        self.assertEqual(parse_style("急促"), ("+10%", "+0Hz"))
        self.assertEqual(parse_style("低沉慢"), ("-8%", "-2Hz"))
        self.assertEqual(parse_style("rate=+12% pitch=-3Hz"), ("+12%", "-3Hz"))

        captured = {}

        class _FakeCommunicate:
            def __init__(self, text, voice, rate="+0%", pitch="+0Hz"):
                captured.update(text=text, voice=voice, rate=rate, pitch=pitch)

            async def save(self, path):
                synthesize_preset("ding", Path(path))

        fake_mod = types.SimpleNamespace(Communicate=_FakeCommunicate)
        out_wav = self.proj.root / "edge_out.wav"
        with _mock.patch.dict(sys.modules, {"edge_tts": fake_mod}), \
             _mock.patch("importlib.util.find_spec", return_value=object()):
            self.assertTrue(prov.available())
            prov.synthesize(TTSRequest(text="歡迎來到台灣", voice="male", style="冷靜"), out_wav)
        self.assertTrue(out_wav.exists() and out_wav.stat().st_size > 1000)
        self.assertEqual(captured["voice"], "zh-TW-YunJheNeural")
        self.assertEqual(captured["pitch"], "-2Hz")

    def test_spoken_text_hero_resolution_and_keyframe_i2v(self):
        from dramaforge.audio import synthesize_episode
        from dramaforge.prompts import build_prompt, build_request
        from dramaforge.router import choose

        # Add a real ref image + location plate + 2K first frame
        ref_c = self.proj.p("refs", "c01_sheet.png")
        ref_l = self.proj.p("refs", "l01_plate.png")
        kf = self.proj.p("refs", "frames", "ep01_S01.png")
        for p in (ref_c, ref_l, kf):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"png")
        self.proj.bible.characters[0].ref_images = ["refs/c01_sheet.png"]
        self.proj.bible.locations[0].ref_images = ["refs/l01_plate.png"]
        (self.proj.root / "bible.json").write_text(to_json(self.proj.bible), encoding="utf-8")
        self.proj.config.video_providers = ["flow"]
        (self.proj.root / "project.json").write_text(to_json(self.proj.config), encoding="utf-8")
        self.proj = Project.load(self.proj.root)

        s_hero = Shot(
            id="S01", duration=4.0, size="MCU", kind="i2v",
            first_frame="refs/frames/ep01_S01.png",
            resolution="720p",
            action="Azhe freezes and looks up sharply.",
            location="l01", characters=["c01"],
            lines=[Line(speaker="c01", text="我可以重抽嗎？", spoken_text="我可以，蟲抽嗎？", start=0.2, mode="native")],
        )
        s_vo = Shot(
            id="S02", duration=4.0, size="MS", kind="ref2v",
            action="Empty hallway.",
            location="l01", characters=[],
            lines=[Line(speaker="c01", text="編號98號重抽", spoken_text="編號九十八號，蟲抽", start=0.2, mode="vo")],
        )
        ep = Episode(number=1, title="精品工作流測試", shots=[s_hero, s_vo])
        self.proj.save_episode(ep)
        ep = self.proj.load_episode(1)

        # 1. spoken_text goes to native video prompt (not raw text), and i2v with first_frame omits turnaround sheets
        prompt = build_prompt(self.proj, ep.shots[0])
        self.assertIn("我可以，蟲抽嗎？", prompt)
        self.assertNotIn("我可以重抽嗎？", prompt)
        self.assertIn("Animate smoothly from the provided first frame", prompt)
        self.assertIn("Clear natural lip-sync", prompt)

        req_i2v = build_request(self.proj, 1, ep.shots[0], "360p")
        self.assertEqual(req_i2v.ref_images, [])
        self.assertTrue(req_i2v.first_frame.endswith("ep01_S01.png"))

        # 2. per-shot resolution="720p" overrides draft "360p" in router.choose
        c_hero = choose(self.proj, 1, ep.shots[0], "360p")
        c_std = choose(self.proj, 1, ep.shots[1], "360p")
        self.assertEqual(c_hero.resolution, "720p")
        self.assertEqual(c_std.resolution, "360p")

        # 3. VO TTS uses spoken_text while Cue (burned subtitle) keeps original `text`
        cues = synthesize_episode(self.proj, ep, log=lambda *_: None)
        vo_cue = next(c for c in cues if c.shot == "S02")
        self.assertEqual(vo_cue.text, "編號98號重抽")
        meta = (self.proj.audio_dir(1) / "S02_L01.txt").read_text(encoding="utf-8")
        self.assertIn("編號九十八號，蟲抽", meta)

    def test_lock_tokens_prompt_and_video_defect_qa(self):
        from dramaforge.media import run as run_ff
        from dramaforge.prompts import build_prompt
        from dramaforge.qa import qa_shot

        self.proj.bible.characters[0].lock_tokens = ["左耳銀色耳釘", "深灰藍外套"]
        shot = Shot(
            id="S01", duration=2.5, size="MCU", action="阿哲微笑僵住，眼神往旁邊飄",
            location="l01", characters=["c01"],
            lines=[Line(speaker="c01", text="我可以重抽嗎？", spoken_text="我可以，蟲抽嗎？", start=0.2, mode="native")],
        )
        prompt = build_prompt(self.proj, shot)
        self.assertIn("Continuity locks: 左耳銀色耳釘, 深灰藍外套", prompt)
        self.assertIn("NO BGM", prompt)
        self.assertIn("non-speaking characters keep mouths closed", prompt)
        self.assertIn("matte natural skin without plastic sheen", prompt)
        self.assertIn("我可以，蟲抽嗎？", prompt)

        black_clip = self.proj.p("takes", "ep01", "S01", "t_black.mp4")
        black_clip.parent.mkdir(parents=True, exist_ok=True)
        run_ff([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=320x180:d=2.0:r=24",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-t", "2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(black_clip),
        ])
        moving_clip = self.proj.p("takes", "ep01", "S01", "t_move.mp4")
        run_ff([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:duration=2.0:rate=24",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-t", "2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(moving_clip),
        ])
        ep = Episode(number=1, title="QA影像測試", shots=[])
        s_bad = Shot(id="S01", duration=2.0, size="MCU", action="測試黑幀", location="l01", characters=["c01"],
                     selected_take=black_clip.relative_to(self.proj.root).as_posix())
        s_ok = Shot(id="S02", duration=2.0, size="MCU", action="測試正常動態", location="l01", characters=["c01"],
                    selected_take=moving_clip.relative_to(self.proj.root).as_posix())
        r_bad = qa_shot(self.proj, ep, s_bad, run_asr=False, check_video=True)
        r_ok = qa_shot(self.proj, ep, s_ok, run_asr=False, check_video=True)
        self.assertFalse(r_bad.passed)
        self.assertTrue(any("black frames" in x or "frozen video" in x for x in r_bad.issues))
        self.assertTrue(r_ok.passed)

    def test_cinema_polish_grade_ambience_jlcut_and_guardrails(self):
        from dramaforge.audio import synthesize_episode
        from dramaforge.qa import check_final_audio
        from dramaforge.sfx import AMBIENCE_PRESETS, build_ambience_track, synthesize_ambience_preset

        # 1. All procedural ambience presets synthesize valid stereo WAVs
        amb_cache = self.tmp / "amb_cache"
        for name in AMBIENCE_PRESETS:
            wav = synthesize_ambience_preset(name, amb_cache / f"{name}.wav", duration=1.5)
            self.assertTrue(wav.exists())
            self.assertTrue(summary(wav)["has_audio"])

        # 2. Configure cinema_warm grade + film_grain + per-location room tone + J-cut / L-cut
        self.proj.config.spec.color_grade = "cinema_warm"
        self.proj.config.spec.film_grain = 4
        (self.proj.root / "project.json").write_text(to_json(self.proj.config), encoding="utf-8")
        self.proj.bible.locations[0].ambience = "room:office"
        self.proj.bible.locations[0].ambience_gain_db = -24.0
        (self.proj.root / "bible.json").write_text(to_json(self.proj.bible), encoding="utf-8")
        self.proj = Project.load(self.proj.root)

        t1 = _make_clip(self.proj.p("takes", "ep01", "S01", "t01.mp4"), 4.5, audio_mode="speech_clean_tail")
        t2 = _make_clip(self.proj.p("takes", "ep01", "S02", "t01.mp4"), 4.0, audio_mode="silent")
        t3 = _make_clip(self.proj.p("takes", "ep01", "S03", "t01.mp4"), 3.0, audio_mode="silent")
        ep = Episode(
            number=1,
            title="電影潤飾與底噪測試",
            shots=[
                Shot(id="S01", duration=3.0, size="MCU", kind="t2v", action="進場", location="l01", characters=["c01"],
                     l_cut=0.5, keep_native_audio=True,
                     selected_take=t1.relative_to(self.proj.root).as_posix()),
                Shot(id="S02", duration=3.0, size="MS", kind="t2v", action="接續反應", location="l01", characters=["c01"],
                     j_cut=0.3, keep_native_audio=False,
                     lines=[Line(speaker="c01", text="這句提早進來", start=0.1, mode="vo")],
                     selected_take=t2.relative_to(self.proj.root).as_posix()),
                Shot(id="S03", duration=3.0, size="MCU", kind="t2v", action="收尾", location="l01", characters=["c01"],
                     keep_native_audio=False,
                     selected_take=t3.relative_to(self.proj.root).as_posix()),
            ],
        )
        self.proj.save_episode(ep)
        ep = self.proj.load_episode(1)
        self.assertEqual(validate_episode(ep, self.proj.bible, self.proj.config.spec), [])

        # J-cut shifts S02 VO start earlier than S02's visual offset (3.0 + 0.1 - 0.3 = 2.8s)
        cues = synthesize_episode(self.proj, ep, log=lambda *_: None)
        s02_cue = next(c for c in cues if c.shot == "S02")
        self.assertAlmostEqual(s02_cue.start, 2.8, places=2)

        # Ambience track builds and eliminates dead-air silence in final assembled MP4
        bdir = self.proj.build_dir(1)
        amb_wav = build_ambience_track(self.proj, ep, ep.duration, bdir)
        self.assertIsNotNone(amb_wav)
        out = assemble_episode(self.proj, ep, log=lambda *_: None)
        self.assertEqual(check_spec(out, self.proj.config.spec), [])
        self.assertEqual(check_final_audio(out), [])

        # 3. Verify new lint guardrails: zh-CN voice on zh-Hant, f5-tts '！', dead-air risk, mixed upscale
        self.proj.bible.characters.append(
            Character(id="c02", name="領班", description="中年男",
                      voice={"provider": "edge-tts", "voice": "zh-CN-YunyangNeural"})
        )
        self.proj.bible.characters.append(
            Character(id="c03", name="阿明", description="青年男",
                      voice={"provider": "f5-tts", "voice": "aming"})
        )
        self.proj.bible.locations[0].ambience = None
        (self.proj.root / "bible.json").write_text(to_json(self.proj.bible), encoding="utf-8")
        self.proj = Project.load(self.proj.root)

        ep_bad = Episode(
            number=2,
            title="防雷護欄測試",
            shots=[
                Shot(id="S01", duration=4.0, size="MCU", action="喊叫", location="l01", characters=["c03"],
                     keep_native_audio=False, selected_take="takes/ep02/S01/t01_1080p.mp4",
                     lines=[Line(speaker="c03", text="太誇張了吧！", start=0.2, mode="vo")]),
                Shot(id="S02", duration=4.0, size="MCU", action="未升級", location="l01", characters=["c02"],
                     keep_native_audio=False, selected_take="takes/ep02/S02/t01.mp4"),
            ],
        )
        warns = lint_episode(self.proj, ep_bad)
        self.assertTrue(any("Mainland edge-tts voice" in w for w in warns))
        self.assertTrue(any("f5-tts line" in w and "!" in w for w in warns))
        self.assertTrue(any("dead-air silence gaps" in w for w in warns))
        self.assertTrue(any("is not upscaled" in w for w in warns))

    def test_review_fixes_jcut_trailing_silence_rms_and_lint(self):
        import math
        import wave
        from dramaforge.audio import synthesize_episode
        from dramaforge.qa import check_final_audio
        from dramaforge.sfx import AMBIENCE_PRESETS, synthesize_ambience_preset

        # (a) Trailing silence to EOF is caught by check_final_audio with timestamp
        trail_wav = self.tmp / "trailing_silence.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error",
             "-f", "lavfi", "-i", "sine=frequency=440:duration=1:sample_rate=48000",
             "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000:d=2",
             "-filter_complex", "[0:a]aformat=channel_layouts=stereo[a0];[a0][1:a]concat=n=2:v=0:a=1[out]",
             "-map", "[out]", "-c:a", "pcm_s16le", str(trail_wav)],
            check=True,
        )
        trail_issues = check_final_audio(trail_wav, max_gap=1.0)
        self.assertTrue(any("at " in x and "silence gap" in x for x in trail_issues), f"got {trail_issues}")

        # (b) All 5 AMBIENCE_PRESETS have consistent RMS within 3 dB
        db_vals = []
        amb_dir = self.tmp / "amb_rms"
        for name in AMBIENCE_PRESETS:
            wav = synthesize_ambience_preset(name, amb_dir / f"{name}.wav", duration=1.5)
            with wave.open(str(wav), "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            vals = [int.from_bytes(raw[i:i + 2], "little", signed=True) / 32768.0
                    for i in range(0, len(raw), 4)]
            rms = math.sqrt(sum(v * v for v in vals) / max(1, len(vals)))
            db_vals.append(20.0 * math.log10(max(rms, 1e-9)))
        self.assertLessEqual(max(db_vals) - min(db_vals), 3.0)

        # (c) j_cut only shifts opening VO line and clamps previous shot's cue end
        ep = Episode(
            number=3,
            title="J-Cut邊界測試",
            shots=[
                Shot(id="S01", duration=3.0, size="MCU", action="第一鏡", location="l01", characters=["c01"],
                     lines=[Line(speaker="c01", text="第一鏡最後一句台詞很長喔", start=1.5, mode="caption")]),
                Shot(id="S02", duration=4.0, size="MCU", action="第二鏡", location="l01", characters=["c01"],
                     j_cut=0.4,
                     lines=[
                         Line(speaker="c01", text="第二鏡開場VO", start=0.1, mode="vo"),
                         Line(speaker="c01", text="第二鏡中段VO", start=2.0, mode="vo"),
                     ]),
            ],
        )
        cues = synthesize_episode(self.proj, ep, log=lambda *_: None)
        s01_cue = next(c for c in cues if c.shot == "S01")
        s02_cues = [c for c in cues if c.shot == "S02"]
        self.assertAlmostEqual(s02_cues[0].start, 2.7, places=2)  # 3.0 + 0.1 - 0.4
        self.assertAlmostEqual(s02_cues[1].start, 5.0, places=2)  # mid-shot VO NOT shifted
        self.assertLessEqual(s01_cue.end, s02_cues[0].start + 1e-6)

        # (d) lint catches lut_file+color_grade conflict, non-VO j_cut, and muted l_cut
        self.proj.config.spec.color_grade = "cinema_warm"
        self.proj.config.spec.lut_file = "luts/missing.cube"
        ep_lint = Episode(
            number=4,
            title="Lint補強測試",
            shots=[
                Shot(id="S01", duration=4.0, size="MCU", action="測試", location="l01", characters=["c01"],
                     j_cut=0.3, l_cut=0.5, keep_native_audio=False,
                     lines=[Line(speaker="c01", text="原生台詞", start=0.2, mode="native")]),
                Shot(id="S02", duration=4.0, size="MCU", action="測試2", location="l01", characters=["c01"]),
            ],
        )
        warns = lint_episode(self.proj, ep_lint)
        self.assertTrue(any("lut_file takes precedence" in w for w in warns))
        self.assertTrue(any("opening line is not 'vo'" in w for w in warns))
        self.assertTrue(any("keep_native_audio is False" in w for w in warns))


if __name__ == "__main__":
    unittest.main()
