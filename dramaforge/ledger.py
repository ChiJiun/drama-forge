"""Append-only process log.

The contest can ask, within 14 days, for prompts, intermediate outputs and project
files that match the declared tools. Every generation call (video, image, TTS,
manual Flow ingest) goes through `Ledger.record`, which writes:

  log/ledger.jsonl    one JSON object per call (full request + result + sha256)
  log/prompt_log.csv  時間,集,鏡號,工具,模型,prompt,參考圖檔名,輸出檔名,是否採用,秒數,估計費用USD

`mark_selected` rewrites the CSV's 是否採用 column from the ledger so the CSV
always reflects which take made the cut.
"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

CSV_HEADER = ["時間", "集", "鏡號", "類型", "工具", "模型", "prompt", "參考圖檔名",
              "輸出檔名", "是否採用", "秒數", "估計費用USD", "sha256"]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Ledger:
    def __init__(self, root: Path):
        self.root = root
        self.jsonl = root / "log" / "ledger.jsonl"
        self.csv = root / "log" / "prompt_log.csv"
        self.jsonl.parent.mkdir(parents=True, exist_ok=True)

    def entries(self) -> list[dict[str, Any]]:
        if not self.jsonl.exists():
            return []
        with open(self.jsonl, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def record(self, *, kind: str, episode: int | None, shot: str | None, tool: str,
               model: str, prompt: str, refs: list[str], output: Path | None,
               seconds: float | None = None, cost_usd: float | None = None,
               request: dict[str, Any] | None = None, extra: dict[str, Any] | None = None
               ) -> dict[str, Any]:
        rel_out = None
        digest = None
        if output is not None and output.exists():
            rel_out = output.resolve().relative_to(self.root).as_posix()
            digest = sha256_file(output)
        entry = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            "episode": episode,
            "shot": shot,
            "tool": tool,
            "model": model,
            "prompt": prompt,
            "refs": refs,
            "output": rel_out,
            "sha256": digest,
            "seconds": seconds,
            "cost_usd": cost_usd,
            "selected": False,
            "request": request or {},
            "extra": extra or {},
        }
        with open(self.jsonl, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._write_csv()
        return entry

    def mark_selected(self, selected_outputs: set[str]) -> None:
        """selected_outputs: project-relative output paths that are in the cut."""
        rows = self.entries()
        used = {p.replace("\\", "/") for p in selected_outputs}  # older Windows projects stored backslashes
        for r in rows:
            if r.get("output"):
                r["selected"] = r["output"].replace("\\", "/") in used
        with open(self.jsonl, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self._write_csv(rows)

    def total_cost(self) -> float:
        return round(sum((r.get("cost_usd") or 0.0) for r in self.entries()), 4)

    def _write_csv(self, rows: list[dict[str, Any]] | None = None) -> None:
        rows = rows if rows is not None else self.entries()
        try:
            self._rewrite_csv(rows)
        except PermissionError:  # open in Excel; the jsonl has everything and the next write catches up
            print(f"  warn: {self.csv} is open in another program; close it, the next `gen` or `build` updates it",
                  file=sys.stderr)

    def _rewrite_csv(self, rows: list[dict[str, Any]]) -> None:
        # utf-8-sig so Excel opens the Chinese header correctly
        with open(self.csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(CSV_HEADER)
            for r in rows:
                w.writerow([
                    r["ts"], r.get("episode") or "", r.get("shot") or "", r["kind"],
                    r["tool"], r["model"], r["prompt"],
                    ";".join(Path(x).name for x in r.get("refs", [])),
                    r.get("output") or "", "是" if r.get("selected") else "否",
                    r.get("seconds") or "", r.get("cost_usd") if r.get("cost_usd") is not None else "",
                    r.get("sha256") or "",
                ])
