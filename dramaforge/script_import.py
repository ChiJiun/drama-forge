"""Turn a filled-in templates/script-template.md into project.json, bible.json and episodes.

Only the layout is read here (headings, "- label：value" lines, tables). Wording is kept as the
writer wrote it; an agent may polish `action` afterwards (short-drama-storyboard skill).
Anything missing, over a limit or not understood is reported with its place, and nothing is
written: a silently dropped line of dialogue would only show up after the clips were paid for.
"""
from __future__ import annotations

import re
import unicodedata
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
COLON = "[：:]"
WORK = ["劇名", "一句話故事", "類型與語氣", "畫面風格", "這次要做的集數", "絕對不要出現的東西"]
RULES = ["影片生成方式", "花費上限", "Flow點數上限", "每鏡最多重生幾次", "生成前確認", "選版本", "審片", "對白聲音", "旁白", "音樂"]
PERSON = ["年齡、性別", "臉與髮型", "服裝", "一個辨識特徵", "個性與說話方式", "聲音"]
PLACE = ["地點與時間", "一定要有的東西", "光線與天氣"]
STORY = ["這集發生什麼事", "開頭3秒的鉤子", "結尾懸念"]
SHOT_COLUMNS = ["鏡", "秒", "場景", "人物", "畫面動作", "台詞", "文字", "鏡位", "音效"]
TEXT_COLUMNS = ["編號", "出現在", "確切內容", "樣式"]
# what the template has in its 【】, besides 【】 and 【例：…】: still there means not filled in
BLANKS = {"誰，遇到什麼事，想要什麼，什麼擋住他", "第 1 集／第 1–3 集", "A／B／C／D", "整部作品最多幾點", "預設 2 次",
          "A. 先給我看定裝圖和分鏡（建議）／B. 直接生成到成片",
          "A. agent 自己選，最後給我看成片／B. 每集選好後先給我確認",
          "A. agent 抽影格檢查，聲音由我自己聽／B. 再把影片上傳 Gemini 檢查台詞與口型",
          "A. 影片模型直接講國語，不另外花錢／B. 配音服務，會另外收費，要先談好用哪家",
          "沒有／有。有旁白就一定要選配音服務", "沒有／我提供檔案，來源與授權：___", "角色名", "場景名", "集名",
          "T1 或 無", "紙張／手機／告示", "印刷／手寫／手機訊息"}


class ScriptError(SchemaError):
    pass


def _filled(value: str, bad: list[str], where: str) -> str:
    """The value, or "" while the 【...】 of the template is still there."""
    value = value.strip()
    if m := re.fullmatch(r"【([^【】]*)】(?:（.*）)?", value):
        if not m[1].strip() or m[1].startswith("例：") or m[1] in BLANKS:
            return ""
    if "【" in value or "】" in value:
        bad.append(f"{where}：「{value[:30]}」還有【】。填好的內容請把【】拿掉；是內容的一部分就改用「」")
    return value


def _fields(block: str, known: list[str], bad: list[str], where: str) -> dict[str, str]:
    """`- label（note）：value` lines, by label without the note or spaces. Indented lines below belong to the value."""
    raw: dict[str, str] = {}
    label = None
    for line in block.splitlines():
        if m := re.match(rf"[-*] *([^：:\n]+){COLON}(.*)$", line):
            label = re.split(r"[（(，,]", m[1])[0].replace(" ", "").strip("*")
            if label not in known:
                bad.append(f"{where}：看不懂「{label}」這一欄，欄名要和範本一樣")
            elif label in raw:
                bad.append(f"{where}：「{label}」寫了兩次")
            raw[label] = m[2].strip().removeprefix("**").strip()
        elif re.match(r"[-*] ", line):
            label = None
            bad.append(f"{where}：看不懂「{line[:30]}」，要寫成「- 欄名：內容」")
        elif label and re.match(r"\s+\S", line):
            more = re.sub(r"^\s*(?:[-*] )?", "", line).strip()
            raw[label] = f"{raw[label].rstrip('，。、')}，{more}" if raw[label] else more
        elif line.strip():
            label = None
    return {k: _filled(v, bad, f"{where}的「{k}」") for k, v in raw.items()}


def _parts(text: str, mark: str) -> list[tuple[str, str]]:
    """(heading, body) for every heading that starts with exactly `mark`."""
    found = list(re.finditer(rf"^{mark} (.+)$", text, re.M))
    return [(m[1].strip(), text[m.end(): found[i + 1].start() if i + 1 < len(found) else len(text)])
            for i, m in enumerate(found)]


def _tables(block: str, bad: list[str], where: str) -> dict[str, list[dict[str, str]]]:
    """Rows of the shot table and the text table, keyed by their first column's name."""
    tables: dict[str, list[dict[str, str]]] = {"鏡": [], "編號": []}
    head: list[str] | None = None
    for line in block.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            head = None
            continue
        cells = [c.replace("\\|", "|").strip().strip("*").strip()
                 for c in re.split(r"(?<!\\)\|", re.sub(r"(?<!\\)\|$", "", line[1:]))]
        if head is None:
            head = [re.split(r"[（(]", c)[0].replace(" ", "") for c in cells]
            want = {"鏡": SHOT_COLUMNS, "編號": TEXT_COLUMNS}.get(head[0])
            if want is None:
                bad.append(f"{where}：看不懂「{line[:30]}」這個表格。表格中間不能空行，第一列要是範本的欄名")
            elif sorted(head) != sorted(want):
                lost, odd = [c for c in want if c not in head], [c for c in head if c not in want]
                bad.append(f"{where}：表格欄名要和範本一樣" + (f"，少了「{'、'.join(lost)}」" if lost else "")
                           + (f"，看不懂「{'、'.join(odd)}」" if odd else ""))
            continue
        if head[0] not in tables or re.fullmatch(r"[-: ]*", "".join(cells)):
            continue
        if not any(cells[1:]):  # an unused row
            continue
        at = f"{where} {cells[0] or '（沒有編號的一列）'}"
        if len(cells) != len(head):
            bad.append(f"{at}：這一列有 {len(cells)} 格，應該是 {len(head)} 格。內容裡不要用「|」")
            continue
        tables[head[0]].append({h: _filled(c, bad, at) for h, c in zip(head, cells)})
    return tables


_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}


def _episode_number(text: str) -> int | None:
    """第 1 集, 第１集, 第一集 ... 第九十九集"""
    text = unicodedata.normalize("NFKC", text).strip()
    if text.isdecimal():
        return int(text)
    if m := re.fullmatch(r"([一二三四五六七八九]?)(十?)([一二三四五六七八九]?)", text):
        if text and (m[2] or not (m[1] and m[3])):
            return (_DIGITS.get(m[1], 1) * 10 + _DIGITS.get(m[3], 0)) if m[2] else _DIGITS[m[1] or m[3]]
    return None


def _number(value: str, bad: list[str], where: str, unit: str = "") -> float | None:
    """One number, maybe with a unit; anything unclear (4-6) is reported instead of guessed."""
    value = unicodedata.normalize("NFKC", value).replace(",", "").strip()
    if value in NONE:
        return None
    m = re.fullmatch(rf"[^\d.-]*(\d+(?:\.\d+)?)\s*(?:{unit})?[^\d]*", value)
    if m is None:
        bad.append(f"{where}：「{value[:20]}」要是一個數字")
    return float(m[1]) if m else None


def _letter(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()[:1].upper()


def parse_script(text: str) -> tuple[ProjectConfig, Bible, list[Episode], list[str]]:
    """(config, bible, episodes, notes); raises ScriptError listing everything that must be fixed."""
    text = text.replace("\r\n", "\n")
    bad: list[str] = []
    notes: list[str] = []
    sections = {m[0]: body for h, body in _parts(text, "##") if (m := re.match(r"\d+", h))}

    def need(fields: dict[str, str], label: str, where: str) -> str:
        if not fields.get(label):
            bad.append(f"{where}：「{label}」沒有填")
        return fields.get(label, "")

    work, rules = _fields(sections.get("1", ""), WORK, bad, "作品設定"), _fields(sections.get("2", ""), RULES, bad, "事先授權")
    title = need(work, "劇名", "作品設定")
    for label in ("一句話故事", "類型與語氣", "這次要做的集數"):
        need(work, label, "作品設定")
    letter = _letter(rules.get("影片生成方式") or "A")
    if letter not in WORKFLOWS:
        bad.append(f"事先授權：影片生成方式要填 A、B、C 或 D，現在是「{letter}」")
    config = ProjectConfig(title=title, video_providers=[WORKFLOWS.get(letter, "flow")])
    if letter == "D":
        config.image_providers = ["gemini-app"]
    money = rules.get("花費上限", "")
    if re.search(r"台幣|臺幣|NT|TWD", money, re.I) or ("元" in money and "美" not in money):
        bad.append(f"事先授權：花費上限要寫美元，現在是「{money}」")
    config.budget_usd = _number(money, bad, "事先授權的花費上限")
    credits = _number(rules.get("Flow點數上限", ""), bad, "事先授權的 Flow 點數上限")
    config.flow_credits_available = int(credits) if credits is not None else None
    retries = _number(rules.get("每鏡最多重生幾次", ""), bad, "事先授權的重生次數")
    config.auto_retry = int(retries) if retries is not None else 2
    if letter in "BC" and config.budget_usd is None:
        bad.append("事先授權：選 B 或 C 時一定要填「花費上限」")
    if letter == "A" and config.flow_credits_available is None:
        bad.append("事先授權：選 A 時一定要填「Flow 點數上限」")
    voice = _letter(rules.get("對白聲音") or "A")
    if voice not in "AB":
        bad.append(f"事先授權：對白聲音要填 A 或 B，現在是「{rules['對白聲音']}」")
    dubbed = voice == "B"
    config.visual_review = config.confirm_final = True
    first = _letter(rules.get("生成前確認") or "A")
    if first not in "AB":
        bad.append(f"事先授權：生成前確認要填 A 或 B，現在是「{rules['生成前確認']}」")
    config.confirm_storyboard = first != "B"
    if rules.get("音樂", "") not in NONE:
        notes.append("音樂要手動放進專案，並在分鏡檔填 bgm")

    def entries(section: str, known: list[str], labels: list[str], optional: list[str], kind: str,
                prefix: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name, body in _parts(sections.get(section, ""), "###"):
            name = _filled(name, bad, f"{kind}名稱")
            if not name:
                continue
            f = _fields(body, known, bad, f"{kind}「{name}」")
            words = [need(f, label, f"{kind}「{name}」") for label in labels] + [f.get(o, "") for o in optional]
            if name in out:
                bad.append(f"{kind}「{name}」重複")
            out[name] = {"id": f"{prefix}{len(out) + 1:02d}", "name": name,
                         "description": "，".join(w.rstrip("。，") for w in words if w), "fields": f}
        if not out:
            bad.append(f"至少要有一個{kind}")
        return out

    people = entries("3", PERSON, ["年齡、性別", "臉與髮型", "服裝", "一個辨識特徵"], [], "角色", "c")
    places = entries("4", PLACE, ["地點與時間", "一定要有的東西"], ["光線與天氣"], "場景", "l")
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
        m = re.match(rf"第\s*(.+?)\s*集\s*{COLON}?\s*(.*)", heading)
        if m and m[1] == "【】":  # the template's own empty episode
            continue
        number = _episode_number(m[1]) if m else None
        if number is None:
            bad.append(f"分集劇本：看不懂標題「{heading[:30]}」，要寫成「### 第 1 集：集名」")
            continue
        where = f"第 {number} 集"
        if any(e.number == number for e in episodes):
            bad.append(f"{where}重複")
        story = _fields("\n".join(_story_lines(body)), STORY, bad, where)
        for label in STORY:
            need(story, label, where)
        tables = _tables(body, bad, where)
        texts = {r["編號"]: r for r in tables["編號"] if r.get("編號")}
        if len(texts) < len(tables["編號"]):
            bad.append(f"{where}：畫面文字表的編號重複或空白")
        shots = [_shot(r, where, people, places, texts, dubbed, bad) for r in tables["鏡"]]
        ids = [x["id"].lower() for x in shots]
        for x in shots:
            if not re.fullmatch(r"[A-Za-z0-9]+", x["id"]):
                bad.append(f"{where}：鏡號「{x['id']}」只能用英文和數字，例如 S01")
            elif ids.count(x["id"].lower()) > 1:
                bad.append(f"{where}：鏡號 {x['id']} 重複")
            if x["continue_from"] and x["continue_from"].lower() not in ids[:ids.index(x["id"].lower())]:
                bad.append(f"{where} {x['id']}：要接的「{x['continue_from']}」不是前面的鏡號")
        ep = Episode.from_dict({"number": number, "title": _filled(m[2], bad, where) or where, "shots": shots})
        if not shots:
            bad.append(f"{where}：分鏡表是空的")
        elif not config.spec.min_seconds <= ep.duration <= config.spec.max_seconds:
            bad.append(f"{where}：各鏡加起來 {ep.duration:g} 秒，要在 {config.spec.min_seconds:g}–{config.spec.max_seconds:g} 秒")
        said = ("unknown", "duplicate shot id", "continue_from", ": total ", "duration must be")  # said above, in Chinese
        bad += [f"{where}：{p}" for p in validate_episode(ep, bible, config.spec) if not any(x in p for x in said)]
        if any(s.kind == "still" for s in ep.shots):
            notes.append(f"{where}：文字鏡頭 {'、'.join(s.id for s in ep.shots if s.kind == 'still')} "
                         "用真字型排版，不送影片模型")
            for s in ep.shots:
                if s.kind == "still":
                    try:
                        layout(*(parse_note(s.notes) or ("", "", ["？"])))  # no line at all is reported by _shot
                    except ProviderError as e:
                        bad.append(f"{where} {s.id}：文字太多，一張放不下，請拆成兩鏡（{e}）")
        if any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
            notes.append(f"{where}：有配音台詞，要先在 bible.json 與 project.json 設定配音服務")
        episodes.append(ep)
    if odd := [h for h in re.findall(r"^#+ *(第.+集.*)$", text, re.M) if f"### {h}" not in text.splitlines()]:
        bad.append(f"分集劇本：集的標題前面要剛好三個 #，請改「{odd[0][:30]}」")
    if not episodes:
        bad.append("分集劇本：找不到「### 第 1 集：集名」")
    if bad:
        raise ScriptError("劇本需要修改：\n  - " + "\n  - ".join(dict.fromkeys(bad)))
    return config, bible, episodes, notes


def _story_lines(body: str) -> list[str]:
    """The part of an episode above its tables; the bullets below are the template's own notes."""
    lines = body.splitlines()
    end = next((i for i, ln in enumerate(lines) if ln.strip().startswith("|")), len(lines))
    return lines[:end]


def _shot(row: dict[str, str], where: str, people: dict, places: dict, texts: dict, dubbed: bool,
          bad: list[str]) -> dict:
    row = {c: row.get(c, "") for c in SHOT_COLUMNS}
    sid = row["鏡"]
    where = f"{where} {sid}"
    seconds = _number(row["秒"], bad, f"{where} 的秒數", "秒") or 0
    if not (MIN_SHOT <= seconds <= MAX_SHOT and seconds == int(seconds)):
        bad.append(f"{where}：秒數要是 {MIN_SHOT}–{MAX_SHOT} 的整數")
    place = places.get(row.get("場景", ""))
    if place is None:
        bad.append(f"{where}：場景「{row.get('場景', '')}」沒有在第 4 節寫")
    cast = [n for n in re.split(r"[、，,／/]", row.get("人物", "")) if n.strip() not in NONE]
    if len(cast) > MAX_CHARS:
        bad.append(f"{where}：一鏡最多 {MAX_CHARS} 個角色")
    for n in cast:
        if n.strip() not in people:
            bad.append(f"{where}：人物「{n.strip()}」沒有在第 3 節寫")
    action, follows = row.get("畫面動作", ""), None
    if m := re.match(r"接\s*([A-Za-z][A-Za-z0-9]*)\s*[：:，,、]?\s*", action):
        action, follows = action[m.end():], m[1]
    if not action:
        bad.append(f"{where}：畫面動作沒有填")

    lines, start = [], 0.3
    spoken = row.get("台詞", "")
    names = "|".join(map(re.escape, sorted([*people, "旁白"], key=len, reverse=True)))
    says = rf"(?:{names})\s*(?:[〔（(][^〕）)]*[〕）)])?\s*{COLON}"  # someone starts to speak
    for part in [] if spoken in NONE else re.split(rf"／|<br\s*/?>|/(?=\s*{says})", spoken):
        m = re.fullmatch(rf"\s*([^〔（(：:]+?)\s*(?:[〔（(](.*?)[〕）)])?\s*{COLON}\s*(.+?)\s*", part)
        if not m:
            bad.append(f"{where}：台詞要寫成「角色〔語氣〕：內容」，兩個人之間用「／」隔開")
            continue
        narrator = m[1] == "旁白"
        if not narrator and m[1] not in people:
            bad.append(f"{where}：說話的「{m[1]}」沒有在第 3 節寫")
            continue
        if re.search(says, m[3]):
            bad.append(f"{where}：一格裡有兩個人說話，中間要用「／」隔開")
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
            if not t["確切內容"].strip("／ "):
                bad.append(f"{where}：文字「{card}」只有換行符號，沒有內容")
            note = f"TEXT {card} [{t.get('出現在', '')}/{t.get('樣式', '')}] {t['確切內容']}"
        if cast or lines:
            bad.append(f"{where}：文字鏡頭要獨立一鏡，不放人物和台詞")
        if follows:
            bad.append(f"{where}：文字鏡頭是另外排版的，不能接上一鏡，請拿掉「接 {follows}」")
    camera = row.get("鏡位", "")
    size = "INSERT" if note else next((v for k, v in SIZES if k in camera), "MS")
    return {"id": sid, "duration": float(seconds), "size": size, "location": place["id"] if place else "",
            "characters": [people[n.strip()]["id"] for n in cast if n.strip() in people],
            "action": action, "camera": camera, "sfx": "" if row.get("音效", "") in NONE else row["音效"],
            "kind": "still" if note else "ref2v", "lines": lines, "continue_from": follows, "notes": note}


def import_script(root: str | Path, script: str | Path) -> tuple[Project, list[int], list[str]]:
    """Create a project from the script. An existing project is never overwritten."""
    root = Path(root)
    try:
        text = Path(script).read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ScriptError(f"讀不到劇本檔 {script}：{e.strerror}") from e
    except UnicodeDecodeError as e:
        raise ScriptError(f"{script} 不是 UTF-8 文字檔，請用記事本另存新檔，編碼選 UTF-8") from e
    config, bible, episodes, notes = parse_script(text)
    taken = [f for f in ("project.json", "bible.json") if (root / f).exists()]
    taken += [f.name for f in (root / "episodes").glob("ep*.shots.json")]
    copy = root / "script.md"
    kept = copy.exists() and copy.read_bytes() == Path(script).read_bytes()  # imported from there
    if copy.exists() and not kept:
        taken.append("script.md（內容和這次匯入的不同）")
    if taken:
        raise ScriptError(f"{root} 已經有 {'、'.join(taken)}，請換一個新的資料夾")
    root.mkdir(parents=True, exist_ok=True)
    made = [root / "project.json", root / "bible.json",
            *(root / "episodes" / f"ep{ep.number:02d}.shots.json" for ep in episodes)]
    try:
        made[0].write_text(to_json(config), encoding="utf-8")
        made[1].write_text(to_json(bible), encoding="utf-8")
        p = Project.load(root)
        for ep in episodes:
            p.save_episode(ep)
        if not kept:
            copy.write_text(text, encoding="utf-8")
    except OSError:  # no half project that blocks the next try; none of these were here before
        for f in made:
            f.unlink(missing_ok=True)
        raise
    return p, [e.number for e in episodes], notes


__all__ = ["ScriptError", "import_script", "parse_script"]
