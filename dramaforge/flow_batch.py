"""Google Flow hand-off: status, batch sheet, browser-agent brief, ingest, upscale.

    dramaforge flow PROJECT                    status + handoff/BATCH.md + handoff/AGENT_PROMPT.md
    dramaforge flow PROJECT ingest --from ~/Downloads [--dry-run]
    dramaforge flow PROJECT upscale [-e 1]     cards to upscale picked takes to 1080p (free <= 10 s)

Ingest matches downloads to cards without renaming: a file whose name contains a
card name goes to that card; the rest are matched in download order to pending
cards in BATCH order, checking each clip's length against its card. On the first
mismatch it stops, so a skipped card never shifts every later clip.
"""
from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .generate import good_takes, open_job
from .ledger import Ledger
from .media import MediaError, summary
from .project import Project
from .providers.fal_seedance import job_blocked
from .schema import SchemaError

VIDEO_EXT = {".mp4", ".mov", ".webm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}


# --------------------------------------------------------------------- cards
def _parse_video_card(name: str) -> tuple[str, str, str]:
    ep, rest = name.split("_", 1)
    shot, take = rest.rsplit("_", 1)
    return ep, shot, take


def _done(project: Project, c: dict) -> bool:
    t = c.get("type", "video")
    if t == "video":
        ep, shot, take = _parse_video_card(c["card"])
        d = project.p("takes", ep, shot)
        return any((d / f"{take}{ext}").exists() for ext in VIDEO_EXT)
    if t == "image":
        return project.p(c["target"]).exists()
    if t == "upscale":
        return project.p(c["target"]).exists()
    return False


def _in_inbox(project: Project, c: dict) -> bool:
    exts = IMAGE_EXT if c.get("type") == "image" else VIDEO_EXT
    return any((project.p("handoff", "inbox", f"{c['card']}{e}")).exists() for e in exts)


def _needed(project: Project, c: dict, episodes: dict) -> bool:
    """False when the shot got its take some other way (Seedance, a manual pick) after the
    card was written: making it would waste credits."""
    if c["type"] != "video":
        return True
    ep, shot_id, _ = _parse_video_card(c["card"])
    n = int(ep[2:])
    if n not in episodes:
        try:
            episodes[n] = project.load_episode(n) if project.episode_path(n).exists() else None
        except SchemaError:  # `validate` reports it; don't hide the card
            return True
    shot = next((s for s in episodes[n].shots if s.id == shot_id), None) if episodes[n] else None
    if shot is None:
        return False
    job = open_job(project, n, shot)
    if job is not None and not job_blocked(*job):  # paid for elsewhere already: collect that one first
        return False
    if "takes" not in c:
        return True
    return not shot.selected_take or shot.selected_take == c.get("replaces") \
        or good_takes(project, n, shot) < c["takes"]


def load_cards(project: Project) -> list[dict]:
    cards, episodes = [], {}
    for f in project.p("handoff").glob("*.json"):
        try:
            c = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if "card" not in c:
            continue
        c.setdefault("type", "video")
        c["_done"] = _done(project, c)
        c["_in_inbox"] = _in_inbox(project, c)
        c["_needed"] = _needed(project, c, episodes)
        cards.append(c)
    order = {"image": 0, "video": 1, "upscale": 2}
    cards.sort(key=lambda c: (order.get(c["type"], 9), c["card"]))
    return cards


def todo(cards: list[dict]) -> list[dict]:
    """Cards that still have to be made in Flow."""
    return [c for c in open_cards(cards) if c["_needed"]]


def open_cards(cards: list[dict]) -> list[dict]:
    """Cards without a clip, also those no longer needed (their clip may still turn up)."""
    return [c for c in cards if not c["_done"] and not c["_in_inbox"]]


# --------------------------------------------------------------------- status
def flow_status(project: Project) -> dict:
    h = project.p("handoff")
    cards = load_cards(project)
    names = {c["card"] for c in cards}
    stray = [p.name for p in sorted((h / "inbox").glob("*"))
             if p.suffix.lower() in VIDEO_EXT | IMAGE_EXT and p.stem not in names]
    pending = [c for c in cards if not c["_done"]]
    work = todo(cards)
    credits = sum((c["settings"].get("credits") or 0) for c in work)
    write_batch(project, work, credits, names=needs_names(cards))
    write_agent_prompt(project)
    return {"cards": cards, "pending": pending, "todo": work, "stray": stray,
            "credits": credits, "batch": h / "BATCH.md", "agent": h / "AGENT_PROMPT.md"}


def needs_names(cards: list[dict]) -> bool:
    """Download order can't be trusted while a card that is no longer needed is open."""
    return any(not c["_needed"] for c in open_cards(cards))


def write_batch(project: Project, work: list[dict], credits: float, names: bool = False) -> Path:
    lines = ["# Google Flow 批次工作表", "",
             f"待做 {len(work)} 張，約 {credits:.0f} 點 Flow 額度。照順序做，下載完執行 "
             "`dramaforge flow PROJECT ingest --from <下載資料夾>`"
             + ("。**這批每個檔名都要改成卡片名稱（例如 `ep01_S03_t01.mp4`）**，"
                "因為有不再需要的舊卡，無法照下載順序判斷。" if names else "，不用改檔名。"), ""]
    section = None
    for i, c in enumerate(work, 1):
        if c["type"] != section:
            section = c["type"]
            lines += [{"image": "## A. 定裝圖與場景圖（Flow 生圖）",
                       "video": "## B. 鏡頭（Omni Flash 1.2）",
                       "upscale": "## C. 升級 1080p（選定的鏡頭，10 秒內免費）"}[section], ""]
        s = c["settings"]
        if c["type"] == "upscale":
            lines += [f"### {i}. {c['card']}", "",
                      f"- 在 Flow 找到這個鏡頭（prompt 開頭：「{c['prompt'][:60]}…」）",
                      f"- Upscale → {s['resolution']}（0 點），下載", ""]
            continue
        head = (f"- {s['mode']} · {s['aspect_ratio']} · {s['duration_seconds']} 秒 · {s['resolution']} · "
                f"約 {s['credits']:.0f} 點") if c["type"] == "video" else f"- 生圖 · {s['aspect_ratio']}"
        lines += [f"### {i}. {c['card']}", "", head,
                  *[f"- 附檔（{f['role']}）：`{f['path']}`" for f in c["files"]],
                  "", "```", c["prompt"], "```", ""]
    out = project.p("handoff", "BATCH.md")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


AGENT_PROMPT = """# 給瀏覽器 agent 的 Flow 操作說明

你在使用者自己的 Chrome 裡操作 Google Flow（labs.google/flow），用他 Google AI Pro 方案的 Flow 額度，
依 `handoff/BATCH.md` 的順序一張一張做。

開始前：
1. 只用使用者已經開好、已登入的 Flow 分頁。看到登入頁就停下，請使用者自己登入。
2. 不要按任何購買額度、升級方案、訂閱的按鈕；額度不夠就停下回報還剩幾張沒做。
3. 確認設定裡「可見浮水印」是關的（個人帳號才有這個設定），模型選 Omni Flash 1.2。
4. 每一集開一個 Flow 專案，例如「drama ep01」。
5. 角色用 Flow 內建的「角色」功能建立（右上 + → 建立角色）：描述貼 `bible.json` 的角色描述段，模型用 Nano Banana 3，
   名稱用角色名（例如「阿哲」）。之後在鏡頭提示詞裡選用這個角色，Flow 會自己帶參考圖，比手動上傳穩。
   角色頁的「選取語音」可以幫角色綁固定聲音，有中文聲線就綁上，口型鏡頭會用到。
6. 場景用「新場景」建立，或把 `refs/` 的場景圖上傳進專案素材。
7. Flow 頁面很重，操作後常要等 5–10 秒才有反應；畫面沒反應時先等，不要重複點同一個按鈕（可能重複扣點）。

每張影片卡：
1. 依卡上「模式」選文生影片／素材生影片／首尾影格。
2. 比例 9:16、長度照卡上秒數、畫質照卡上（預設 360p，省額度）。
3. 加入卡上列的附檔（參考圖、首影格）。
4. 原文貼上 prompt，不要改字，生成。
5. 一次只生成一支；生成完直接下載，接著做下一張。要不要改檔名，看 BATCH.md 最上面的說明。
6. 畫面明顯壞掉（多手指、臉跑掉、有字或浮水印）也照樣下載，審片由 drama-forge 和使用者決定。

每張升級卡（C 段）：在專案裡找到 prompt 開頭相符的鏡頭 → Upscale → 1080p → 下載。10 秒內的鏡頭升級不扣點。

全部做完（或停下）時，回報：做了哪幾張、剩哪幾張、目前剩多少額度（Flow 右上角設定可看）。
不要刪除 Flow 專案裡的任何生成紀錄，那是比賽要的「AI 生成」證據。
"""


def write_agent_prompt(project: Project) -> Path:
    out = project.p("handoff", "AGENT_PROMPT.md")
    out.write_text(AGENT_PROMPT, encoding="utf-8")
    return out


# --------------------------------------------------------------------- ingest
@dataclass
class IngestResult:
    matched: list[tuple[str, str]] = field(default_factory=list)  # (file, card)
    skipped: list[str] = field(default_factory=list)
    stopped: str | None = None


def media_kind(f: Path) -> tuple[str, str] | None:
    """('video'|'image', extension) by suffix, or by probing files that have none
    (uploads saved under an id, browser downloads without a name)."""
    ext = f.suffix.lower()
    if ext in VIDEO_EXT:
        return "video", ext
    if ext in IMAGE_EXT:
        return "image", ext
    if ext:
        return None
    try:
        from .media import probe
        info = probe(f)
    except (MediaError, OSError, ValueError):
        return None
    fmt = info.get("format", {}).get("format_name", "")
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if v is None:
        return None
    if any(k in fmt for k in ("png", "jpeg", "webp", "image2")) or v.get("codec_name") in {"png", "mjpeg", "webp"}:
        return "image", {"mjpeg": ".jpg", "webp": ".webp"}.get(v.get("codec_name"), ".png")
    return "video", ".mp4" if "mp4" in fmt else ".mov" if "mov" in fmt else ".webm"


def _epoch(ts: str) -> float:
    return time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S"))


def ingest(project: Project, src_dir: Path, *, dry_run: bool = False,
           tolerance: float = 1.6) -> IngestResult:
    res = IngestResult()
    cards = open_cards(load_cards(project))
    if not cards:
        return res
    seen_file = project.p("handoff", "ingested.json")
    seen = json.loads(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else {}
    since = min(_epoch(c["created"]) for c in cards) - 60
    files = [f for f in src_dir.iterdir()
             if f.is_file() and not f.name.startswith(".")
             and f.stat().st_mtime >= since and seen.get(str(f.resolve())) != f.stat().st_mtime]
    kinds = {f: media_kind(f) for f in files}
    files = [f for f in files if kinds[f] is not None]
    files.sort(key=lambda f: f.stat().st_mtime)
    left = list(cards)

    def place(f: Path, c: dict) -> None:
        res.matched.append((f.name, c["card"]))
        left.remove(c)
        if dry_run:
            return
        dst = project.p("handoff", "inbox", f"{c['card']}{kinds[f][1]}")
        shutil.copy2(f, dst)
        seen[str(f.resolve())] = f.stat().st_mtime

    # 1) explicit names win
    for f in list(files):
        c = next((c for c in left if c["card"] in f.stem), None)
        if c:
            place(f, c)
            files.remove(f)
    # 2) download order, type and length must agree
    extra = [c["card"] for c in left if not c["_needed"]]
    for f in files:
        is_img = kinds[f][0] == "image"
        if extra and not is_img:  # was it made before or after that shot got its take elsewhere?
            res.stopped = (f"can't tell by download order which card {f.name} belongs to: {', '.join(extra[:4])} "
                           "may or may not have been made. Put the card name in each file name, then ingest again.")
            break
        want = "image" if is_img else ("video", "upscale")
        c = next((c for c in left if c["type"] in want), None)
        if c is None:
            res.skipped.append(f.name)
            continue
        if not is_img:
            try:
                dur = summary(f)["duration"]
            except MediaError:
                res.skipped.append(f.name)
                continue
            expect = c["settings"].get("duration_seconds") or 0
            if expect and abs(dur - expect) > tolerance:
                res.stopped = (f"{f.name} is {dur:.1f}s but next card {c['card']} wants {expect}s; "
                               "stopped so later clips don't shift. Put the card name in the file name "
                               "or move the file away, then ingest again.")
                break
        place(f, c)
    if not dry_run:
        seen_file.write_text(json.dumps(seen, indent=2) + "\n", encoding="utf-8")
        apply_upscales(project)
    return res


# --------------------------------------------------------------------- upscale
def make_upscale_cards(project: Project, episodes: list[int]) -> list[str]:
    from .providers.flow_handoff import _write_card

    target_res = project.config.flow_upscale
    made = []
    if not target_res:
        return made
    for n in episodes:
        ep = project.load_episode(n)
        for s in ep.shots:
            if not s.selected_take:
                continue
            take = project.resolve(s.selected_take)
            side = take.with_suffix(".json")
            meta = json.loads(side.read_text(encoding="utf-8")) if side.exists() else {}
            if meta.get("provider") != "flow" or meta.get("upscaled_from"):
                continue
            secs = meta.get("request", {}).get("seconds", 0)
            if secs > 10:
                continue  # not free; ffmpeg scaling in `build` is used instead
            name = f"up_ep{n:02d}_{s.id}_{take.stem}"
            target = take.with_name(f"{take.stem}_{target_res}{take.suffix}")
            if target.exists():
                continue
            _write_card(project.root, name, {
                "type": "upscale", "tool": "Google Flow", "model": "Upscale",
                "settings": {"aspect_ratio": "9:16", "duration_seconds": int(round(secs)),
                             "resolution": target_res, "mode": "upscale", "credits": 0},
                "prompt": meta.get("request", {}).get("prompt", ""), "files": [],
                "source": s.selected_take, "target": target.relative_to(project.root).as_posix(),
                "episode": n, "shot": s.id,
            }, [f"# Flow upscale {name}", "", f"Upscale the clip made from card ep{n:02d}_{s.id}_{take.stem} "
                f"to {target_res} (0 credits up to 10 s) and download it."])
            made.append(name)
    return made


def apply_upscales(project: Project) -> list[str]:
    """Move upscaled clips from the inbox next to their take and select them."""
    done = []
    ledger = Ledger(project.root)
    for c in load_cards(project):
        if c["type"] != "upscale" or c["_done"] or not c["_in_inbox"]:
            continue
        src = next(project.p("handoff", "inbox", f"{c['card']}{e}") for e in VIDEO_EXT
                   if project.p("handoff", "inbox", f"{c['card']}{e}").exists())
        target = project.p(c["target"])
        shutil.move(str(src), target)
        side = target.with_suffix(".json")
        side.write_text(json.dumps({"provider": "flow", "model": "Flow upscale",
                                    "upscaled_from": c["source"], "review": [], "warnings": []},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ep = project.load_episode(c["episode"])
        for s in ep.shots:
            if s.id == c["shot"] and s.selected_take == c["source"]:
                s.selected_take = c["target"]
        project.save_episode(ep)
        ledger.record(kind="upscale", episode=c["episode"], shot=c["shot"], tool="flow",
                      model="Flow upscale", prompt="", refs=[c["source"]], output=target,
                      seconds=summary(target)["duration"], cost_usd=0.0)
        done.append(c["card"])
    return done
