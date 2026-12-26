"""Turn a filled-in templates/script-template.md into project.json, bible.json and episodes.

Only the layout is read here (headings, "- label：value" lines, tables). Wording is kept as the
writer wrote it; an agent may polish `action` afterwards (short-drama-storyboard skill).
Anything missing or over a limit is reported with its place, and nothing is written.
"""
from __future__ import annotations

import re
from pathlib import Path

from .audio import READ_RATE
from .project import Project
from .providers.base import ProviderError
from .providers.textcard import layout, parse_note
from .schema import Bible, Episode, ProjectConfig, SchemaError, to_json, validate_episode

WORKFLOWS = {"A": "flow", "B": "seedance-fal", "C": "gemini-omni", "D": "gemini-app"}
# longest names first: 大特寫 contains 特寫
SIZES = [("物件特寫", "INSERT"), ("大特寫", "ECU"), ("大遠景", "ELS"), ("中遠景", "MLS"), ("特寫", "CU"),
         ("近景", "MCU"), ("中景", "MS"), ("全景", "LS"), ("遠景", "LS"), ("過肩", "OTS"), ("主觀", "POV")]
STYLE = "vertical 9:16 live-action, cinematic, natural skin, Taiwan setting"
NEGATIVE = ("no watermark, no logo, no readable brand names, no on-screen text or captions, no QR code, no gore, "
            "no readable writing on signs, posters or packaging")
NONE = {"", "無", "沒有", "-", "—"}
MIN_SHOT, MAX_SHOT, MAX_CHARS = 3, 10, 2


class ScriptError(SchemaError):
    pass


def _filled(value: str) -> str:
    """The value, or "" while the 【...】 of the template is still there."""
    value = value.strip()
    return "" if "【" in value else value


def _fields(block: str) -> dict[str, str]:
    """`- label（note）：value` lines, by label without the note."""
    out = {}
    for m in re.finditer(r"^- ([^：\n]+)：(.*)$", block, re.M):
        out[re.split(r"[（，]", m[1])[0].strip()] = _filled(m[2])
    return out


def _parts(text: str, mark: str) -> list[tuple[str, str]]:
    """(heading, body) for every heading that starts with exactly `mark`."""
    found = list(re.finditer(rf"^{mark} (.+)$", text, re.M))
    return [(m[1].strip(), text[m.end(): found[i + 1].start() if i + 1 < len(found) else len(text)])
            for i, m in enumerate(found)]


def _rows(block: str, first: str) -> list[dict[str, str]]:
    """Rows of the table whose first column is called `first`, keyed by column name without notes."""
    rows, head = [], None
    for line in block.splitlines():
        if not line.strip().startswith("|"):
            head = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if head is None:
            head = [re.split(r"（", c)[0] for c in cells]
        elif head[0] == first and not re.fullmatch(r"[-: ]*", "".join(cells)):
            cells += [""] * (len(head) - len(cells))
            if any(cells[1:]):
                rows.append({h: _filled(c) for h, c in zip(head, cells)})
    return rows


def _number(value: str) -> float | None:
    m = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
    return float(m[0]) if m else None


def parse_script(text: str) -> tuple[ProjectConfig, Bible, list[Episode], list[str]]:
    """(config, bible, episodes, notes); raises ScriptError listing everything that must be fixed."""
    text = text.replace("\r\n", "\n")
    bad: list[str] = []
    notes: list[str] = []
    sections = {h.split(".")[0]: body for h, body in _parts(text, "##")}

    def need(fields: dict[str, str], label: str, where: str) -> str:
        if not fields.get(label):
            bad.append(f"{where}：「{label}」沒有填")
        return fields.get(label, "")

    work, rules = _fields(sections.get("1", "")), _fields(sections.get("2", ""))
    title = need(work, "劇名", "作品設定")
    letter = (rules.get("影片生成方式") or "A")[0].upper()
    if letter not in WORKFLOWS:
        bad.append(f"事先授權：影片生成方式要填 A、B、C 或 D，現在是「{letter}」")
    config = ProjectConfig(title=title, video_providers=[WORKFLOWS.get(letter, "flow")])
    if letter == "D":
        config.image_providers = ["gemini-app"]
    config.budget_usd = _number(rules.get("花費上限", ""))
    credits = _number(rules.get("Flow 點數上限", ""))
    config.flow_credits_available = int(credits) if credits is not None else None
    retries = _number(rules.get("每鏡最多重生幾次", ""))
    if retries is not None:
        config.auto_retry = int(retries)
    if letter in "BC" and config.budget_usd is None:
        bad.append("事先授權：選 B 或 C 時一定要填「花費上限」")
    config.visual_review = config.confirm_final = True
    config.confirm_storyboard = not rules.get("生成前確認", "").upper().startswith("B")
    dubbed = rules.get("對白聲音", "").upper().startswith("B")
    if rules.get("音樂", "") not in NONE:
        notes.append("音樂要手動放進專案，並在分鏡檔填 bgm")

    def entries(section: str, labels: list[str], optional: list[str], kind: str, prefix: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name, body in _parts(sections.get(section, ""), "###"):
            if not _filled(name):
                continue
            f = _fields(body)
            words = [need(f, label, f"{kind}「{name}」") for label in labels] + [f.get(o, "") for o in optional]
            if name in out:
                bad.append(f"{kind}「{name}」重複")
            out[name] = {"id": f"{prefix}{len(out) + 1:02d}", "name": name,
                         "description": "，".join(w.rstrip("。，") for w in words if w), "fields": f}
        if not out:
            bad.append(f"至少要有一個{kind}")
        return out

    people = entries("3", ["年齡、性別", "臉與髮型", "服裝", "一個辨識特徵"], [], "角色", "c")
    places = entries("4", ["地點與時間", "一定要有的東西"], ["光線與天氣"], "場景", "l")
    for p in people.values():
        need(p["fields"], "個性與說話方式", f"角色「{p['name']}」")
    look = "，".join(w for w in (work.get("畫面風格", ""), work.get("類型與語氣", "")) if w)
    avoid = work.get("絕對不要出現的東西", "")
    bible = Bible.from_dict({
        "style": STYLE + (f", {look}" if look else ""),
        "negative": NEGATIVE + (f", {avoid}" if avoid not in NONE else ""),
        "characters": [{"id": p["id"], "name": p["name"], "description": p["description"],
                        "ref_images": [f"refs/{p['id']}_sheet.png"],
                        "voice": {"provider": "mock", "voice": p["id"],
                                  "style": p["fields"].get("聲音") or p["fields"].get("個性與說話方式", "")}}
                       for p in people.values()],
        "locations": [{"id": p["id"], "name": p["name"], "description": p["description"],
                       "ref_images": [f"refs/{p['id']}_plate.png"]} for p in places.values()],
    })

    episodes: list[Episode] = []
    for heading, body in _parts(sections.get("5", ""), "###"):
        m = re.match(r"第\s*(\d+)\s*集[：:]?\s*(.*)", heading)
        if not m:
            continue
        number, where = int(m[1]), f"第 {m[1]} 集"
        if any(e.number == number for e in episodes):
            bad.append(f"{where}重複")
        texts = {r["編號"]: r for r in _rows(body, "編號") if r["編號"]}
        shots = [_shot(r, where, people, places, texts, dubbed, bad) for r in _rows(body, "鏡")]
        ep = Episode.from_dict({"number": number, "title": _filled(m[2]) or where, "shots": shots})
        if not shots:
            bad.append(f"{where}：分鏡表是空的")
        bad += [f"{where}：{p}" for p in validate_episode(ep, bible, config.spec) if "unknown" not in p]
        if any(s.kind == "still" for s in ep.shots):
            notes.append(f"{where}：文字鏡頭 {'、'.join(s.id for s in ep.shots if s.kind == 'still')} "
                         "用真字型排版，不送影片模型")
            for s in ep.shots:
                if s.kind == "still":
                    try:
                        layout(*(parse_note(s.notes) or ("", "", ["？"])))
                    except ProviderError as e:
                        bad.append(f"{where} {s.id}：文字太多，一張放不下，請拆成兩鏡（{e}）")
        if any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
            notes.append(f"{where}：有配音台詞，要先在 bible.json 與 project.json 設定配音服務")
        episodes.append(ep)
    if not episodes:
        bad.append("分集劇本：找不到「### 第 1 集：集名」")
    if bad:
        raise ScriptError("劇本需要修改：\n  - " + "\n  - ".join(dict.fromkeys(bad)))
    return config, bible, episodes, notes


def _shot(row: dict[str, str], where: str, people: dict, places: dict, texts: dict, dubbed: bool,
          bad: list[str]) -> dict:
    sid = row["鏡"]
    where = f"{where} {sid}"
    seconds = _number(row.get("秒", "")) or 0
    if not (MIN_SHOT <= seconds <= MAX_SHOT and seconds == int(seconds)):
        bad.append(f"{where}：秒數要是 {MIN_SHOT}–{MAX_SHOT} 的整數")
    place = places.get(row.get("場景", ""))
    if place is None:
        bad.append(f"{where}：場景「{row.get('場景', '')}」沒有在第 4 節寫")
    cast = [n for n in re.split(r"[、，,]", row.get("人物", "")) if n.strip() not in NONE]
    if len(cast) > MAX_CHARS:
        bad.append(f"{where}：一鏡最多 {MAX_CHARS} 個角色")
    for n in cast:
        if n.strip() not in people:
            bad.append(f"{where}：人物「{n.strip()}」沒有在第 3 節寫")
    action, follows = row.get("畫面動作", ""), None
    if m := re.match(r"接\s*(\w+)\s*[：:]\s*", action):
        action, follows = action[m.end():], m[1]
    if not action:
        bad.append(f"{where}：畫面動作沒有填")

    lines, start = [], 0.3
    spoken = row.get("台詞", "")
    for part in [] if spoken in NONE else spoken.split("／"):
        m = re.fullmatch(r"\s*([^〔：:]+?)\s*(?:〔(.*?)〕)?\s*[：:]\s*(.+?)\s*", part)
        if not m:
            bad.append(f"{where}：台詞要寫成「角色〔語氣〕：內容」，兩個人之間用「／」隔開")
            continue
        narrator = m[1] == "旁白"
        if not narrator and m[1] not in people:
            bad.append(f"{where}：說話的「{m[1]}」沒有在第 3 節寫")
            continue
        lines.append({"speaker": "narrator" if narrator else people[m[1]]["id"], "text": m[3],
                      "start": round(start, 2), "mode": "vo" if narrator or dubbed else "native",
                      "style": m[2] or ""})
        start += len(m[3]) / READ_RATE
    if (chars := sum(len(ln["text"]) for ln in lines)) > seconds * READ_RATE:
        bad.append(f"{where}：台詞 {chars} 字，{seconds:g} 秒最多 {int(seconds * READ_RATE)} 字")
        lines = []

    card = row.get("文字", "")
    note = ""
    if card not in NONE:
        if not (texts.get(card) or {}).get("確切內容"):
            bad.append(f"{where}：文字「{card}」在畫面文字表沒有內容")
        else:
            t = texts[card]
            note = f"TEXT {card} [{t.get('出現在', '')}/{t.get('樣式', '')}] {t['確切內容']}"
        if cast or lines:
            bad.append(f"{where}：文字鏡頭要獨立一鏡，不放人物和台詞")
    camera = row.get("鏡位", "")
    size = "INSERT" if note else next((v for k, v in SIZES if k in camera), "MS")
    return {"id": sid, "duration": float(seconds), "size": size, "location": place["id"] if place else "",
            "characters": [people[n.strip()]["id"] for n in cast if n.strip() in people],
            "action": action, "camera": camera, "sfx": "" if row.get("音效", "") in NONE else row["音效"],
            "kind": "still" if note else "ref2v", "lines": lines, "continue_from": follows, "notes": note}


def import_script(root: str | Path, script: str | Path) -> tuple[Project, list[int], list[str]]:
    """Create a project from the script. An existing project is never overwritten."""
    root = Path(root)
    config, bible, episodes, notes = parse_script(Path(script).read_text(encoding="utf-8-sig"))
    taken = [f for f in ("project.json", "bible.json") if (root / f).exists()]
    taken += [f.name for f in (root / "episodes").glob("ep*.shots.json")]
    if taken:
        raise ScriptError(f"{root} 已經有 {'、'.join(taken)}，請換一個新的資料夾")
    root.mkdir(parents=True, exist_ok=True)
    (root / "project.json").write_text(to_json(config), encoding="utf-8")
    (root / "bible.json").write_text(to_json(bible), encoding="utf-8")
    p = Project.load(root)
    for ep in episodes:
        p.save_episode(ep)
    p.p("script.md").write_text(Path(script).read_text(encoding="utf-8-sig"), encoding="utf-8")
    return p, [e.number for e in episodes], notes


__all__ = ["ScriptError", "import_script", "parse_script"]
