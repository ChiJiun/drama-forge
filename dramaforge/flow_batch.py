"""Google Flow / Gemini app hand-off: status, batch sheet, material pack, browser-agent brief, ingest, upscale.

    dramaforge flow PROJECT                    status + handoff/BATCH.md + handoff/AGENT_PROMPT.md
    dramaforge flow PROJECT ingest --from ~/Downloads [--dry-run]
    dramaforge flow PROJECT upscale [-e 1]     cards to upscale picked takes to 1080p (free <= 10 s)

Ingest matches downloads to cards without renaming: a file whose name contains a
card name goes to that card; a 1080p upscale goes to the clip it looks like; the
rest are matched in download order to pending cards in BATCH order, checking each clip's length against its card. On the first
mismatch it stops, so a skipped card never shifts every later clip.
"""
from __future__ import annotations

import filecmp
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .generate import _continuity_path, good_takes, open_job
from .ledger import Ledger
from .media import MediaError, fingerprint, summary, unlike
from .project import Project
from .providers.fal_seedance import job_blocked
from .providers.flow_handoff import HANDOFF
from .router import choose
from .schema import SchemaError, Shot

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
    card was written: making it would waste credits. An upscale is for the picked take only."""
    if c["type"] == "upscale" and not project.config.flow_upscale:
        return False
    if c["type"] == "image":  # of somebody or some place still in the bible, without a picture from elsewhere
        x = next((x for x in [*project.bible.characters, *project.bible.locations]
                  if c["card"] in (f"img_{x.id}_sheet", f"img_{x.id}_plate")), None)
        if x is not None:
            return (not x.ref_images or c["target"] in x.ref_images
                    or not all(project.resolve(r).exists() for r in x.ref_images))
        # Multi-angle location plates (e.g. img_l01_side_plate, img_l09_low_plate)
        return any(c["card"].startswith(f"img_{loc.id}_") and c["card"].endswith("_plate")
                   for loc in project.bible.locations)
    if c["type"] == "upscale":
        n, shot_id = c["episode"], c["shot"]
    else:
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
    if c["type"] == "upscale":
        return shot.selected_take == c["source"]
    job = open_job(project, n, shot)
    if job is not None and not job_blocked(*job):  # paid for elsewhere already: collect that one first
        return False
    if shot.continue_from and shot.kind != "still":  # drawn from the end of another shot: has that been picked again?
        cont = _continuity_path(project, episodes[n], shot)
        frame = next((f["path"] for f in c.get("files", []) if f["role"] == "first_frame"), "")
        if cont is None or not frame.endswith(cont[0].name):
            return False  # `gen` writes the card again when there is a frame to go on from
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
        c.setdefault("provider", "flow")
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


def card_shot(project: Project, card: dict) -> tuple[int, Shot | None]:
    ep, shot_id, _ = _parse_video_card(card["card"])
    n = int(ep[2:])
    if n not in project.episodes():
        return n, None
    return n, next((s for s in project.load_episode(n).shots if s.id == shot_id), None)


def flow_wanted(project: Project, card: dict) -> bool:
    """False for cards left over from before the project (or that shot) moved to another tool."""
    if card["type"] == "image":
        return card["provider"] == next((n for n in project.config.image_providers if n in HANDOFF), None)
    if card["type"] == "upscale":
        return True
    try:
        n, shot = card_shot(project, card)
        return shot is not None and choose(project, n, shot, project.config.draft_resolution).provider == card["provider"]
    except SchemaError:  # broken shot list: `validate` reports it, don't hide the card
        return True


def cards_to_move(project: Project) -> dict[int, list[str]]:
    """{episode: shots} whose open cards were written for another hand-off app than the one in use."""
    out: dict[int, list[str]] = {}
    for c in todo(load_cards(project)):
        if c["type"] != "video":
            continue
        try:
            n, shot = card_shot(project, c)
        except SchemaError:
            continue
        if shot is not None and shot.continue_from and shot.kind != "still":
            before = next((s for s in project.load_episode(n).shots if s.id == shot.continue_from), None)
            if before is None or not before.selected_take:
                continue  # can't be written before that shot has its clip; `gen` does it then
        if shot is not None and shot.id not in out.get(n, []) and not flow_wanted(project, c) \
                and choose(project, n, shot, project.config.draft_resolution).provider in HANDOFF:
            out.setdefault(n, []).append(shot.id)
    return out


# --------------------------------------------------------------------- status
def flow_status(project: Project) -> dict:
    h = project.p("handoff")
    cards = load_cards(project)
    names = {c["card"] for c in cards}
    stray = [p.name for p in sorted((h / "inbox").glob("*"))
             if p.suffix.lower() in VIDEO_EXT | IMAGE_EXT and p.stem not in names]
    pending = [c for c in cards if not c["_done"]]
    work = [c for c in todo(cards) if flow_wanted(project, c)]
    _renew_assets(project, work)
    credits = sum((c["settings"].get("credits") or 0) for c in work)
    write_pack(project)
    write_batch(project, work, credits, names=needs_names(project, cards))
    write_agent_prompt(project, any(c["type"] == "upscale" for c in work))
    return {"cards": cards, "pending": pending, "todo": work, "stray": stray,
            "credits": credits, "batch": h / "BATCH.md", "agent": h / "AGENT_PROMPT.md"}


def _renew_assets(project: Project, work: list[dict]) -> None:
    """A character sheet made again since the card was written."""
    for c in work:
        for f in c.get("files", []):
            src = project.p("refs", Path(f["path"]).name.removeprefix("reference_"))
            dst = project.p(f["path"])
            if f["role"] == "reference" and src.exists() and dst.exists() and not filecmp.cmp(src, dst, shallow=False):
                shutil.copy2(src, dst)


def needs_names(project: Project, cards: list[dict]) -> bool:
    """Download order can't be trusted while a card that is no longer needed is open, nor in the
    Gemini app, where the length is only asked for in words."""
    return current_tool(project) == "gemini-app" or any(
        c["type"] == "video" and not c["_needed"] for c in open_cards(cards))


def current_tool(project: Project) -> str:
    """The hand-off app in use: the video workflow's, else the one the images are made in."""
    names = [project.config.video_providers[0], *project.config.image_providers]
    return next((n for n in names if n in HANDOFF), "flow")


def write_pack(project: Project) -> Path:
    """handoff/pack/: the material a new account or app has to be given first, named so a person
    can tell what is what. Copies only; `refs/` stays the original."""
    pack = project.p("handoff", "pack")
    pack.mkdir(parents=True, exist_ok=True)
    for old in [*pack.glob("角色_*"), *pack.glob("場景_*")]:
        old.unlink()
    lines = ["# 素材包", "", "換帳號或換工具後，先把這個資料夾的圖片全部上傳到新的專案，再照 `BATCH.md` 繼續。",
             "舊帳號做好的影片都在這台電腦的 `takes/`，不用搬，也不用重做。", ""]
    for kind, items in (("角色", project.bible.characters), ("場景", project.bible.locations)):
        for it in items:
            safe = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in it.name)
            names = []
            for i, ref in enumerate(it.ref_images, 1):
                src = project.resolve(ref)
                if src.exists():
                    names.append(f"{kind}_{safe}{'' if len(it.ref_images) == 1 else f'_{i}'}{src.suffix}")
                    shutil.copy2(src, pack / names[-1])
            voice = f"\n- 聲音：{it.voice['style']}" if kind == "角色" and it.voice.get("style") else ""
            lines += [f"## {kind}：{it.name}", "", f"- 圖片：{'、'.join(f'`{n}`' for n in names) or '還沒有'}{voice}",
                      "- 固定描述（原文貼上，不要改）：", "", "```", it.description, "```", ""]
    (pack / "素材說明.md").write_text("\n".join(lines), encoding="utf-8")
    return pack


def move_cards(project: Project) -> int:
    """After a change of account: put the new label on every card that is still to be made.
    (After a change of app, `gen` / `refs` rewrite those cards for the new one.)"""
    n = 0
    for c in open_cards(load_cards(project)):
        if c["type"] == "upscale" or c.get("account", "") == project.config.account:
            continue  # an upscale has to be done in the account that made the clip
        f = project.p("handoff", f"{c['card']}.json")
        data = json.loads(f.read_text(encoding="utf-8"))
        f.write_text(json.dumps({**data, "account": project.config.account}, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
        n += 1
    return n


def account_label(project: Project, c: dict) -> str:
    """Whose clip an upscale card is about: said whenever more than one account may be involved."""
    if c.get("account"):
        return f"帳號「{c['account']}」"
    return "最早的帳號（當時沒有取名）" if project.config.account else ""


def _which(project: Project, c: dict) -> int:
    """The how-manieth clip of its shot that account made: other tools and accounts count the takes on."""
    source, n = project.resolve(c["source"]), 0
    for side in sorted(source.parent.glob("t[0-9][0-9].json")):
        meta = json.loads(side.read_text(encoding="utf-8"))
        n += meta.get("provider") == "flow" and (meta.get("raw") or {}).get("account", "") == c.get("account", "")
        if side.stem == source.stem:
            break
    return max(n, 1)


def _action(prompt: str) -> str:
    """The part of a prompt that tells one shot from another; the start is the same style text for all."""
    text = prompt.partition("Action: ")[2] or prompt
    line = text.splitlines()[0] if text else ""
    return line if len(line) <= 90 else line[:90] + "…"


def write_batch(project: Project, work: list[dict], credits: float, names: bool = False) -> Path:
    tool = HANDOFF[current_tool(project)].tool
    account = f"（帳號：{project.config.account}）" if project.config.account else ""
    lines = [f"# {tool} 批次工作表{account}", "",
             *(["第一次用這個帳號做這部戲時，先把 `handoff/pack/` 的圖片全部上傳到專案。", ""]
               if current_tool(project) == "flow" else []),
             f"待做 {len(work)} 張" + (f"，約 {credits:.0f} 點 Flow 額度" if credits else "") + "。照順序做，下載完執行 "
             "`dramaforge run PROJECT --from <下載資料夾>`"
             + ("。**這批每個檔名都要改成卡片名稱（例如 `ep01_S03_t01.mp4`）**，"
                "只靠下載順序可能會對錯。" if names else "，不用改檔名。"), ""]
    section = None
    for i, c in enumerate(work, 1):
        if c["type"] != section:
            section = c["type"]
            lines += [{"image": f"## A. 定裝圖與場景圖（{tool} 生圖）",
                       "video": "## B. 鏡頭",
                       "upscale": "## C. 升級 1080p（選定的鏡頭，10 秒內免費，只能在原本的 Google Flow 帳號做；"
                                  "不是目前登入的帳號就先跳過，不用照順序，程式會看畫面對應）"}[section], ""]
        s = c["settings"]
        if c["type"] == "upscale":
            lines += [f"### {i}. {c['card']}", "",
                      f"- 在 Flow {account_label(project, c)}找到這個鏡頭：prompt 裡有「{_action(c['prompt'])}」；"
                      f"同一鏡做過好幾次時，是這個帳號第 {_which(project, c)} 次做的那一支",
                      f"- Upscale → {s['resolution']}（0 點），下載", ""]
            continue
        head = (f"- {s['mode']} · {s['aspect_ratio']} · {s['duration_seconds']} 秒 · {s['resolution']}"
                + (f" · 約 {s['credits']:.0f} 點" if s["credits"] else "")) if c["type"] == "video" else f"- 生圖 · {s['aspect_ratio']}"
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
5. 把 `handoff/pack/` 的圖片上傳到專案素材，之後每張卡直接從素材選它列的附檔，不用重複上傳。
6. 選用：用「角色」功能（右上 + → 建立角色）替角色綁固定聲音，描述貼 `pack/素材說明.md` 的那一段。
   有綁的話，鏡頭裡選角色就好，不要再附同一人的參考圖。
7. Flow 頁面很重，操作後常要等 5–10 秒才有反應；畫面沒反應時先等，不要重複點同一個按鈕（可能重複扣點）。

每張影片卡：
1. 依卡上「模式」選文生影片／素材生影片／首尾影格。
2. 比例 9:16、長度照卡上秒數、畫質照卡上（預設 360p，省額度）。
3. 加入卡上列的附檔（參考圖、首影格）。
4. 原文貼上 prompt，不要改字，生成。
5. 可平行排隊加速（同時進行 2–4 張卡，每張間隔約 5–15 秒）：按生成後先等 3–5 秒確認進度卡出現，再清空 prompt 並**務必移除上一張的參考圖／首影格**，才能設定下一張；有 `continue_from` 依賴的卡不可與前鏡平行。平行完成的順序可能亂掉，下載時務必對照卡片上的 prompt 文字，**改檔名為卡片名稱（如 `ep01_S03_t01.mp4`）或等該批全完成後嚴格照 `BATCH.md` 順序逐張下載**，以免收件錯配。
6. 畫面明顯壞掉（多手指、臉跑掉、有字或浮水印）也照樣下載，審片由 drama-forge 和使用者決定。

每張升級卡（C 段）：在專案裡找到 prompt 有卡上那段動作的鏡頭 → Upscale → 1080p → 下載。10 秒內的鏡頭升級不扣點。
卡上寫的帳號不是目前登入的帳號時，跳過那一張，最後回報使用者要換到哪個帳號做。

全部做完（或停下）時，回報：做了哪幾張、剩哪幾張、目前剩多少額度（Flow 右上角設定可看）。
不要刪除 Flow 專案裡的任何生成紀錄，那是比賽要的「AI 生成」證據。
"""


GEMINI_PROMPT = """# 給瀏覽器 agent 的 Gemini App 操作說明

你在使用者自己的瀏覽器裡操作 Gemini（gemini.google.com），依 `handoff/BATCH.md` 的順序一張一張做。

開始前：
1. 只用使用者已經開好、已登入的分頁。看到登入頁就停下，請使用者自己登入。
2. 不要按任何升級、訂閱、購買的按鈕；到達上限就停下，回報還剩幾張沒做。
3. **先只做第一張，下載後看四個角落有沒有可見的浮水印。有的話立刻停下回報，不要繼續做**：比賽禁止浮水印，也不可以把浮水印去掉或裁掉。

每張影片卡：
1. 每張卡開一個新對話，選「製作影片」。
2. 照卡上的順序上傳附檔（最多 5 張圖），順序不能換，prompt 裡的 Image 1、Image 2 就是這個順序。
3. 如果可以選比例，選直式 9:16。預設是橫式。
4. 原文貼上 prompt，不要改字，送出。做好後用「分享 → 下載影片」。
5. 檔名改成卡片名稱（例如 `ep01_S03_t01.mp4`）。Gemini 的片長不一定剛好，只靠下載順序可能對不上。
6. 不是直式、壞掉或有字也照樣下載，審片由 drama-forge 和使用者決定。

圖片卡：新對話貼上 prompt 生圖，挑最好的一張下載，檔名改成卡片名稱。

全部做完（或停下）時，回報做了哪幾張、剩哪幾張。不要刪除對話紀錄，那是比賽要的「AI 生成」證據。
"""


UPSCALE_IN_FLOW = """
升級卡（C 段）不在 Gemini 做：到 Google Flow（labs.google/flow）卡上寫的帳號，找到 prompt 有卡上那段動作的鏡頭
→ Upscale → 1080p → 下載，檔名改成卡片名稱。10 秒內的鏡頭升級不扣點。那個帳號沒有登入就跳過，回報使用者。
"""


def write_agent_prompt(project: Project, upscales: bool = False) -> Path:
    out = project.p("handoff", "AGENT_PROMPT.md")
    gemini = GEMINI_PROMPT + (UPSCALE_IN_FLOW if upscales else "")
    out.write_text(gemini if current_tool(project) == "gemini-app" else AGENT_PROMPT, encoding="utf-8")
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


class _Originals:
    """Finds the upscale card a download belongs to by its picture. Order says nothing here: the cards of
    another account are left out, and most shots are about equally long."""
    SAME, CLEAR = 12.0, 1.5  # at most this unlike the original; any other one at least this much more unlike

    def __init__(self, project: Project):
        self.project = project
        self.cards = [c for c in load_cards(project) if c["type"] == "upscale" and project.resolve(c["source"]).exists()]
        self.looks: dict[str, bytes] = {}

    def find(self, f: Path) -> tuple[dict | None, str | None]:
        """(card, None), or (None, why it can't be told); (None, None) for a clip that isn't an upscale."""
        info = summary(f)
        if min(info["width"], info["height"]) < 1000:
            return None, None
        look = fingerprint(f)
        for c in self.cards:
            if c["source"] not in self.looks:
                self.looks[c["source"]] = fingerprint(self.project.resolve(c["source"]))
        near = sorted((unlike(look, self.looks[c["source"]]), i) for i, c in enumerate(self.cards))
        if near[0][0] > self.SAME:
            return None, "is in 1080p but doesn't look like any clip that was to be upscaled"
        if len(near) > 1 and near[1][0] - near[0][0] < self.CLEAR:
            two = [self.cards[i]["card"] for _, i in near[:2]]
            return None, f"could be {two[0]} or {two[1]}, which look almost the same"
        return self.cards[near[0][1]], None


def ingest(project: Project, src_dir: Path, *, dry_run: bool = False,
           tolerance: float = 1.6) -> IngestResult:
    if not src_dir.is_dir():
        raise SchemaError(f"no such folder: {src_dir}")
    res = IngestResult()
    cards = open_cards(load_cards(project))
    if not cards:
        if not dry_run:
            apply_upscales(project)  # put in the inbox by hand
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
    for f in [f for f in files if kinds[f][0] == "video"]:
        try:
            if "width" not in summary(f):  # sound only
                files.remove(f)
                res.skipped.append(f.name)
        except MediaError:
            pass  # reported below, unless its name says which card it is for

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
    extra = [c["card"] for c in left if c["type"] == "video" and not c["_needed"]]
    in_app = [c["card"] for c in left if c["type"] != "upscale"] if current_tool(project) == "gemini-app" else []
    if not extra and len(in_app) > 1:  # see needs_names
        extra = in_app
    originals = _Originals(project)
    for f in files:
        is_img = kinds[f][0] == "image"
        if not is_img and originals.cards:  # an upscale shows the clip it was made from: no need to count
            try:
                c, why = originals.find(f)
            except MediaError:
                res.skipped.append(f.name)
                continue
            if c is not None:
                if (here := next((x for x in left if x["card"] == c["card"]), None)) is not None:
                    place(f, here)
                else:
                    res.skipped.append(f.name)  # has its 1080p already
                continue
            if why and any(x["type"] == "upscale" for x in left):
                res.stopped = f"{f.name} {why}. Put the card name in the file name or move the file away, then ingest again."
                break
        if extra and (not is_img or in_app):  # was it made before or after that shot got its take elsewhere?
            res.stopped = (f"can't tell by download order which card {f.name} belongs to: {', '.join(extra[:4])} "
                           "may or may not have been made. Put the card name in each file name, then ingest again.")
            break
        c = next((c for c in left if c["type"] == kinds[f][0] and c["_needed"]), None)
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
                "episode": n, "shot": s.id, "account": (meta.get("raw") or {}).get("account", ""),
            }, [f"# Flow upscale {name}", "", f"Upscale the clip made from card ep{n:02d}_{s.id}_{take.stem} "
                f"to {target_res} (0 credits up to 10 s) and download it."])
            made.append(name)
    return made


def upscaled(project: Project, take: str) -> str:
    """The 1080p copy of a take when there is one, else the take itself."""
    old = Path(take)
    copy = old.with_name(f"{old.stem}_{project.config.flow_upscale}{old.suffix}").as_posix()
    return copy if project.config.flow_upscale and project.resolve(copy).exists() else take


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


TEMP_DOWNLOAD_EXT = {".crdownload", ".part", ".tmp", ".download"}


def _has_growing_downloads(src_dir: Path, prev_sizes: dict[str, int]) -> tuple[bool, dict[str, int]]:
    """Return (any_in_progress, current_sizes) so watch never grabs a half-written browser download."""
    curr: dict[str, int] = {}
    busy = False
    for f in src_dir.iterdir():
        if not f.is_file() or f.name.startswith("."):
            continue
        if f.suffix.lower() in TEMP_DOWNLOAD_EXT:
            busy = True
            continue
        try:
            sz = f.stat().st_size
        except OSError:
            continue
        key = str(f.resolve())
        curr[key] = sz
        if key in prev_sizes and prev_sizes[key] != sz:
            busy = True
    return busy, curr


def watch_ingest(
    project: Project,
    src_dir: Path,
    *,
    interval: float = 2.0,
    timeout: float = 0.0,
    once: bool = False,
    tolerance: float = 1.6,
    log=print,
) -> IngestResult:
    """Poll `src_dir` and automatically ingest finished Flow downloads into `handoff/inbox/`."""
    if not src_dir.is_dir():
        raise SchemaError(f"no such folder: {src_dir}")
    total = IngestResult()
    prev_sizes: dict[str, int] = {}
    t0 = time.monotonic()
    while True:
        busy, prev_sizes = _has_growing_downloads(src_dir, prev_sizes)
        if not busy:
            r = ingest(project, src_dir, dry_run=False, tolerance=tolerance)
            for fname, card in r.matched:
                total.matched.append((fname, card))
                log(f"  [watch] {fname}  ->  {card}")
            if r.stopped:
                total.stopped = r.stopped
                log(f"  [watch] STOPPED: {r.stopped}")
                break
        left = [c for c in todo(load_cards(project)) if flow_wanted(project, c)]
        if not left:
            log("  [watch] all open Flow cards are matched!")
            break
        if once:
            break
        if timeout > 0 and (time.monotonic() - t0) >= timeout:
            log(f"  [watch] timed out after {timeout:.0f}s ({len(left)} cards remaining)")
            break
        try:
            time.sleep(max(0.1, interval))
        except KeyboardInterrupt:
            log(f"  [watch] stopped by user ({len(left)} cards remaining)")
            break
    return total
