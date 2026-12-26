"""Project folder layout and loading.

  <project>/
    project.json  bible.json
    refs/                 character sheets, location plates, first frames
    episodes/epXX.shots.json
    takes/epXX/SYY/       every generated take (kept, used or not) + .json sidecar
    audio/epXX/           TTS lines
    build/epXX/           normalized clips, subtitles, intermediate mixes
    out/                  final MP4s
    handoff/              job cards for Google Flow (browser) + inbox for downloads
    log/ledger.jsonl      append-only record of every generation call
    log/prompt_log.csv    the same, as the spreadsheet the contest plan asks for
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .schema import Bible, Episode, ProjectConfig, SchemaError, load_json, to_json

SUBDIRS = ["refs", "episodes", "takes", "audio", "build", "out", "handoff/inbox", "log"]


@dataclass
class Project:
    root: Path
    config: ProjectConfig
    bible: Bible
    settings: bytes = b""  # project.json and bible.json as they were read, to notice later changes

    # ---- paths
    def p(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def episode_path(self, n: int) -> Path:
        return self.p("episodes", f"ep{n:02d}.shots.json")

    def takes_dir(self, n: int, shot_id: str) -> Path:
        d = self.p("takes", f"ep{n:02d}", shot_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def build_dir(self, n: int) -> Path:
        d = self.p("build", f"ep{n:02d}")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def audio_dir(self, n: int) -> Path:
        d = self.p("audio", f"ep{n:02d}")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def resolve(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        path = Path(rel)
        return path if path.is_absolute() else self.root / path

    def use_workflow(self, family: list[str], **settings) -> str:
        """Put a provider of `family` first in video_providers, preferring the version already
        listed. Only that key and `settings` change in project.json."""
        names = self.config.video_providers
        pick = next((n for n in names if n in family), family[0])
        self.config.video_providers = [pick] + [n for n in names if n != pick]
        path = self.p("project.json")
        current = self.read_settings(self.root) == self.settings
        data = load_json(path)
        data["video_providers"] = self.config.video_providers
        for k, v in settings.items():
            setattr(self.config, k, v)
            data[k] = v
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if current:  # our own change; somebody else's before it must still be noticed
            self.settings = self.read_settings(self.root)
        return pick

    # ---- episodes
    def episodes(self) -> list[int]:
        out = []
        for f in sorted(self.p("episodes").glob("ep*.shots.json")):
            out.append(int(f.name[2:4]))
        return out

    def load_episode(self, n: int) -> Episode:
        ep = Episode.from_dict(load_json(self.episode_path(n)))
        if ep.number != n:  # e.g. a copied file: it would be saved over the other episode
            raise SchemaError(f"{self.episode_path(n).name} says \"number\": {ep.number}, it must be {n}")
        return ep

    def save_episode(self, ep: Episode) -> None:
        self.episode_path(ep.number).write_text(to_json(ep), encoding="utf-8")

    # ---- io
    @staticmethod
    def read_settings(root: Path) -> bytes:
        return b"\0".join((root / f).read_bytes() for f in ("project.json", "bible.json"))

    @staticmethod
    def load(root: str | Path) -> "Project":
        root = Path(root).resolve()
        settings = Project.read_settings(root)  # first: a change in between must show up later
        cfg = ProjectConfig.from_dict(load_json(root / "project.json"))
        bible = Bible.from_dict(load_json(root / "bible.json"))
        for d in SUBDIRS:
            (root / d).mkdir(parents=True, exist_ok=True)
        return Project(root=root, config=cfg, bible=bible, settings=settings)

    @staticmethod
    def init(root: str | Path, title: str) -> "Project":
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        for d in SUBDIRS:
            (root / d).mkdir(parents=True, exist_ok=True)
        if not (root / "project.json").exists():
            (root / "project.json").write_text(
                to_json(ProjectConfig(title=title)), encoding="utf-8"
            )
        if not (root / "bible.json").exists():
            (root / "bible.json").write_text(
                json.dumps(
                    {"style": "vertical 9:16, cinematic, natural skin, no on-screen text",
                     "negative": "no watermark, no logo, no captions, no QR code",
                     "characters": [], "locations": []},
                    ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return Project.load(root)
