"""Turn a filled-in templates/script-template.md into project.json, bible.json and episodes.

Only the layout is read here (headings, "- label：value" lines, tables). Wording is kept as the
writer wrote it; an agent may polish `action` afterwards (short-drama-storyboard skill).
Anything missing, over a limit or not understood is reported with its place, and nothing is
written: a silently dropped line of dialogue would only show up after the clips were paid for.
So every line of sections 1-5 has to end up somewhere: a heading, a field, a table row or a note
of the template itself (PROSE). Any other line is an error, not something to skip.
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
PLACE = ["地點與時間", "一定要有的東西", "光線與天氣", "環境動態"]
STORY = ["這集發生什麼事", "開頭3秒的鉤子", "結尾懸念"]
SHOT_COLUMNS = ["鏡", "秒", "場景", "人物", "畫面動作", "台詞", "文字", "鏡位", "音效"]
TEXT_COLUMNS = ["編號", "出現在", "確切內容", "樣式"]
# what the template has in its 【】, besides 【】: still there means not filled in
BLANKS = {"例：懸疑帶一點幽默", "例：寫實、深夜冷色日光燈、輕微底片顆粒", "例：左手腕紅繩", "例：年輕男生，偏低，講話慢",
          "例：窗簾微飄、遠處車燈緩慢滑過",
          "誰，遇到什麼事，想要什麼，什麼擋住他", "第 1 集／第 1–3 集", "A／B／C／D", "整部作品最多幾點", "預設 2 次",
          "A. 先給我看定裝圖和分鏡（建議）／B. 直接生成到成片",
          "A. agent 自己選，最後給我看成片／B. 每集選好後先給我確認",
          "A. agent 抽影格檢查，聲音由我自己聽／B. 再把影片上傳 Gemini 檢查台詞與口型",
          "A. 影片模型直接講國語，不另外花錢／B. 配音服務，會另外收費，要先談好用哪家",
          "沒有／有。有旁白就一定要選配音服務", "沒有／我提供檔案，來源與授權：___", "角色名", "場景名", "集名",
          "T1 或 無", "紙張／手機／告示", "印刷／手寫／手機訊息"}


# the template's own notes (whole lines, compared without bullets and *): they say nothing about this drama
PROSE = {
    "整集只選一種，混用時臉和色調容易跑掉。",
    "整集只選一種，混用時臉和色調容易跑掉。中途要換帳號或換工具，一個指令就能搬過去。",
    "外型寫定後，整部劇不改；換裝請當成另一個造型另外寫一份。",
    "場景裡的海報、包裝、招牌預設不放可讀文字。需要觀眾讀懂的字寫在每集的「畫面文字」表。",
    "分鏡表（必填。鏡位、音效可留空）",
    "動作要緊接上一鏡時，在動作最前面寫「接 S01：」。",
    "同一鏡兩個人都講話時，依先後寫，中間用「／」隔開，字數合併計算。",
    "「一句話故事」和每集的三欄說明只給拆鏡與審片的人看，不會送給影片模型；一定要看到的畫面請寫進分鏡表。",
    "Flow 點數上限只用來估算夠不夠，程式看不到你的 Flow 餘額。",
    "鏡位可以寫：大特寫、特寫、近景、中景、中遠景、全景、大遠景、過肩、主觀、物件特寫。",
    "畫面文字（觀眾必須讀懂的字才寫，一字不差）",
    "有文字的鏡頭請獨立一鏡，只拍那個東西，不放人物和台詞，至少 3 秒。這種鏡頭沒有聲音，音效寫在前後的鏡頭。",
    "每張建議 20 字以內；表格類只寫觀眾要看懂的那幾格。",
    "換行用「／」。樣式寫「印刷表格」時，「初一：阿哲」會排成左右兩欄，例如：`春節排班表／初一：阿哲／初二：阿哲`。",
    "字由程式用真字型排版，不會出現假字。",
}
ALSO = r"合計\s*[：:].*|分鏡表|畫面文字|\| *(?:影片生成方式|[A-D]\.) .*"  # the total, bare titles, the table of section 2
BULLET = r"(?:[-*•·‧+－]|\d+[.)、])[ \t]*"
INNER = r"(?i)(?<![a-z])(?:o\.?s\.?|v\.?o\.?)(?![a-z])|內心(?:$|[話獨ov，,、 ])|心想|心聲|心裡話|畫外音|^旁白"  # a voice the lips must not follow


class ScriptError(SchemaError):
    pass


def _none(value: str) -> bool:
    return value.strip("（）()。. ") in NONE


def _skip(line: str) -> bool:
    """Blank, a rule or code fence, a table's |---| line, or one of the template's own notes."""
    bare = re.sub(rf"^\s*(?:{BULLET})?", "", line).replace("*", "").strip()
    return not re.sub(r"[-=_|:`\s]", "", bare) or bare in PROSE or re.fullmatch(rf"```\w*|{ALSO}", bare) is not None


def _unread(line: str, bad: list[str], where: str) -> None:
    what = "標題" if line.lstrip().startswith("#") else "這一行"
    bad.append(f"{where}：看不懂{what}「{line.strip()[:30]}」，不知道要放進哪一欄。請移到對應的欄位或表格，不需要就刪掉")


def _filled(value: str, bad: list[str], where: str) -> str:
    """The value, or "" while the 【...】 of the template is still there."""
    value = value.strip()
    if m := re.fullmatch(r"【([^【】]*)】(?:（.*）)?", value):
        if not m[1].strip() or m[1] in BLANKS:
            return ""
    if "【" in value or "】" in value:
        bad.append(f"{where}：「{value[:30]}」還有【】。填好的內容請把【】拿掉；是內容的一部分就改用「」")
    return value


def _fields(block: str, known: list[str], bad: list[str], where: str) -> dict[str, str]:
    """`- label（note）：value` lines, by label without the note or spaces. Lines right below belong to the value."""
    raw: dict[str, str] = {}
    label = None
    for line in block.splitlines():
        if _skip(line):
            label = None
            continue
        m = re.match(rf"\s*({BULLET})?([^：:\n]+){COLON}(.*)$", line)
        name = re.split(r"[（(，,]", m[2])[0].replace(" ", "").strip("*") if m else ""
        if m and (name in known or m[1] and not line[0].isspace()):
            label = name
            if label not in known:
                bad.append(f"{where}：看不懂「{label}」這一欄，欄名要和範本一樣")
            elif label in raw:
                bad.append(f"{where}：「{label}」寫了兩次")
            raw[label] = m[3].strip().removeprefix("**").strip()
        elif re.match(BULLET, line):
            label = None
            bad.append(f"{where}：看不懂「{line[:30]}」，要寫成「- 欄名：內容」")
        elif label and not line.lstrip().startswith(("#", "|", "｜", ">")):
            more = re.sub(rf"^\s*(?:{BULLET})?", "", line).strip()
            raw[label] = f"{raw[label].rstrip('，。、')}，{more}" if raw[label] else more
        else:
            label = None
            _unread(line, bad, where)
    return {k: _filled(v, bad, f"{where}的「{k}」") for k, v in raw.items()}


def _parts(text: str, mark: str) -> list[tuple[str, str]]:
    """(heading, body) for every heading that starts with exactly `mark`."""
    found = list(re.finditer(rf"^{mark} (.+)$", text, re.M))
    return [(m[1].strip(), text[m.end(): found[i + 1].start() if i + 1 < len(found) else len(text)])
            for i, m in enumerate(found)]


def _tables(lines: list[str], bad: list[str], where: str) -> dict[str, list[dict[str, str]]]:
    """Rows of the shot table and the text table, keyed by their first column's name."""
    tables: dict[str, list[dict[str, str]]] = {"鏡": [], "編號": []}
    head: list[str] | None = None
    for line in map(str.strip, lines):
        if not line.startswith("|"):
            if not _skip(line):
                if head is not None and re.search(r"[|｜]", line):
                    bad.append(f"{where}：「{line[:30]}」這一列的開頭和格子之間都要用半形的「|」")
                else:
                    _unread(line, bad, where)
            if "|" not in line and "｜" not in line:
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
        if all(not c or c[:1] + c[-1:] == "【】" and (c[1:-1].strip() in BLANKS | {""}) for c in cells[1:]):  # an unused row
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
    m = re.fullmatch(rf"[^\d.-]*(\d+(?:\.\d+)?)\s*(?:{unit})?(?![\s]*[十百千萬kK])[^\d]*", value)
    if m is None:
        bad.append(f"{where}：「{value[:20]}」要是一個數字，只寫阿拉伯數字")
    return float(m[1]) if m else None


def _choice(rules: dict[str, str], label: str, options: str, bad: list[str]) -> str:
    """The letter picked for `label`; the first of `options` when left empty."""
    value = unicodedata.normalize("NFKC", rules.get(label) or options[0]).strip().upper()
    if value[0] not in options or re.match(rf"[A-Z](?![.、。:： (（]|$)|[A-Z]\s*[、或和/]\s*[{options}]", value):
        bad.append(f"事先授權：{label}要填 {'、'.join(options[:-1])} 或 {options[-1]} 其中一個，只寫字母，"
                   f"現在是「{rules.get(label)}」")
        return options[0]
    return value[0]


def parse_script(text: str) -> tuple[ProjectConfig, Bible, list[Episode], list[str]]:
    """(config, bible, episodes, notes); raises ScriptError listing everything that must be fixed."""
    text = re.sub(r"^[ \t]*<!--.*?-->[ \t]*\n|<!--.*?-->", "", text.replace("\r\n", "\n").replace("\r", "\n"),
                  flags=re.S | re.M)
    bad: list[str] = []
    notes: list[str] = []
    sections: dict[str, str] = {}
    for heading, body in _parts(text, "##"):
        m = re.match(r"[0-6](?!\d)", unicodedata.normalize("NFKC", heading))
        if m:  # a section copied for every character or episode is still one section
            sections[m[0]] = sections.get(m[0], "") + "\n\n" + body
        elif not all(map(_skip, body.splitlines())):
            bad.append(f"看不懂標題「{heading[:30]}」，它下面的內容不會用到。要像範本一樣寫成「## 5. 分集劇本」，不需要就刪掉")
    for n in "06":
        for heading, _ in _parts(sections.get(n, ""), "###"):
            bad.append(f"「{heading[:30]}」寫在第 {n} 節，那一節不會讀。集數要移到第 5 節，角色移到第 3 節，場景移到第 4 節")
    for n in "345":
        for line in re.split(r"^### ", sections.get(n, ""), maxsplit=1, flags=re.M)[0].splitlines():
            if not _skip(line):
                _unread(line, bad, f"第 {n} 節")

    def need(fields: dict[str, str], label: str, where: str) -> str:
        if not fields.get(label):
            bad.append(f"{where}：「{label}」沒有填")
        return fields.get(label, "")

    def optional(fields: dict[str, str], label: str) -> str:
        return "" if _none(fields.get(label, "")) else fields[label]

    work, rules = _fields(sections.get("1", ""), WORK, bad, "作品設定"), _fields(sections.get("2", ""), RULES, bad, "事先授權")
    title = need(work, "劇名", "作品設定")
    for label in ("一句話故事", "類型與語氣", "這次要做的集數"):
        need(work, label, "作品設定")
    letter = _choice(rules, "影片生成方式", "".join(WORKFLOWS), bad)
    config = ProjectConfig(title=title, video_providers=[WORKFLOWS[letter]])
    if letter in "BC":
        config.final_resolution = "720p"  # the free upscale to 1080p is Flow's
    if letter == "D":
        config.image_providers = ["gemini-app"]
    money = rules.get("花費上限", "")
    if re.search(r"台幣|臺幣|NT|TWD", money, re.I) or ("元" in money and "美" not in money):
        bad.append(f"事先授權：花費上限要寫美元，現在是「{money}」")
    config.budget_usd = _number(money, bad, "事先授權的花費上限")
    for label in ("花費上限", "Flow點數上限"):
        if re.search(r"(?:每|單|一|/|／)\s*[一個]?\s*(?:集|鏡|天|週|月|人)", rules.get(label, "")):
            bad.append(f"事先授權：{label}要寫整部作品的合計，現在是「{rules[label]}」")
    credits = _number(rules.get("Flow點數上限", ""), bad, "事先授權的 Flow 點數上限")
    config.flow_credits_available = int(credits) if credits is not None else None
    again = rules.get("每鏡最多重生幾次", "")
    retries = 0 if again and _none(again) else _number(again, bad, "事先授權的重生次數")  # 無 is none, not the default
    config.auto_retry = int(retries) if retries is not None else 2
    if letter in "BC" and config.budget_usd is None:
        bad.append("事先授權：選 B 或 C 時一定要填「花費上限」")
    if letter == "A" and config.flow_credits_available is None:
        bad.append("事先授權：選 A 時一定要填「Flow 點數上限」")
    dubbed = _choice(rules, "對白聲音", "AB", bad) == "B"
    config.visual_review = config.confirm_final = True
    config.confirm_storyboard = _choice(rules, "生成前確認", "AB", bad) == "A"
    if _choice(rules, "選版本", "AB", bad) == "B":
        notes.append("選版本填 B：每集選好版本後，要先給使用者確認才組片")
    if _choice(rules, "審片", "AB", bad) == "B":
        notes.append("審片填 B：影格檢查之外，還要把影片上傳 Gemini 檢查台詞與口型")
    if not _none(rules.get("音樂", "")):
        notes.append("音樂要手動放進專案，並在分鏡檔填 bgm")

    def entries(section: str, known: list[str], labels: list[str], extra: list[str], kind: str,
                prefix: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for name, body in _parts(sections.get(section, ""), "###"):
            name = _filled(name.strip("* "), bad, f"{kind}名稱")
            f = _fields(body, known, bad, f"{kind}「{name or '（沒有名稱）'}」")
            if not name:
                if any(f.values()):
                    bad.append(f"{kind}：有一個填了內容，但「###」後面沒有寫名稱")
                continue
            words = [need(f, label, f"{kind}「{name}」") for label in labels] + [optional(f, x) for x in extra]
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
        p["personality"] = need(p["fields"], "個性與說話方式", f"角色「{p['name']}」")
    look = "，".join(w for w in (optional(work, "畫面風格"), work.get("類型與語氣", "")) if w)
    avoid = work.get("絕對不要出現的東西", "")
    bible = Bible.from_dict({
        "style": STYLE + (f", {look}" if look else ""),
        "negative": NEGATIVE + (f", {avoid}" if not _none(avoid) else ""),
        "characters": [{"id": p["id"], "name": p["name"], "description": p["description"],
                        "personality": p["personality"],
                        "ref_images": [f"refs/{p['id']}_sheet.png"],
                        "voice": {"provider": "mock", "voice": p["id"],
                                  "style": optional(p["fields"], "聲音") or p["personality"]}}
                       for p in people.values()],
        "locations": [{"id": p["id"], "name": p["name"], "description": p["description"],
                       "env_motion": optional(p["fields"], "環境動態"),
                       "ref_images": [f"refs/{p['id']}_plate.png"]} for p in places.values()],
    })

    episodes: list[Episode] = []
    for heading, body in _parts(sections.get("5", ""), "###"):
        m = re.match(rf"第\s*(.+?)\s*集\s*{COLON}?\s*(.*)", heading)
        if m and m[1] == "【】":  # the template's own empty episode
            top, rest = _split_story(body)
            if any(_fields("\n".join(top), STORY, [], "").values()) \
                    or any(v for r in _tables(rest, [], "")["鏡"] for k, v in r.items() if k != "鏡"):
                bad.append("分集劇本：有一集填了內容，但標題沒有寫是第幾集")
            continue
        number = _episode_number(m[1]) if m else None
        if number is None:
            bad.append(f"分集劇本：看不懂標題「{heading[:30]}」，要寫成「### 第 1 集：集名」")
            continue
        where = f"第 {number} 集"
        if any(e.number == number for e in episodes):
            bad.append(f"{where}重複")
        top, rest = _split_story(body)
        story = _fields("\n".join(top), STORY, bad, where)
        for label in STORY:
            need(story, label, where)
        tables = _tables(rest, bad, where)
        texts = {r["編號"]: r for r in tables["編號"] if r.get("編號")}
        if len(texts) < len(tables["編號"]):
            bad.append(f"{where}：畫面文字表的編號重複或空白")
        shots: list[dict] = []
        for r in tables["鏡"]:
            shots.append(_shot(r, where, people, places, texts, dubbed, [x["id"] for x in shots], bad))
        ids = [x["id"].lower() for x in shots]
        for x in shots:
            if not re.fullmatch(r"[A-Za-z0-9]+", x["id"]):
                bad.append(f"{where}：鏡號「{x['id']}」只能用英文和數字，例如 S01")
            elif ids.count(x["id"].lower()) > 1:
                bad.append(f"{where}：鏡號 {x['id']} 重複")
        used = {r["文字"] for r in tables["鏡"]}
        if spare := [k for k in texts if k not in used]:
            bad.append(f"{where}：畫面文字「{'、'.join(spare)}」沒有任何一鏡用到，請在分鏡表的「文字」欄填編號，不需要就刪掉")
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
                        bad.append(f"{where} {s.id}：文字太多，或有一串字太長（例如網址），一張放不下。請拆成兩鏡或縮短（{e}）")
            if mute := [f"{s.id}「{s.sfx}」" for s in ep.shots if s.kind == "still" and s.sfx]:
                notes.append(f"{where}：文字鏡頭沒有聲音，{'、'.join(mute)}要改放前後的鏡頭，或剪輯時另外加")
        if any(ln.mode == "vo" for s in ep.shots for ln in s.lines):
            notes.append(f"{where}：有配音台詞，要先在 bible.json 與 project.json 設定配音服務，"
                         "並照第 3 節的「聲音」替每個角色挑聲線")
        cards = {s.id for s in ep.shots if s.kind == "still"}
        for s in ep.shots:
            if s.continue_from in cards and s.id not in cards:
                bad.append(f"{where} {s.id}：{s.continue_from} 是文字鏡頭，畫面接不起來。請改接更前面的人物鏡頭，或直接寫這一鏡的動作")
            if s.camera and not any(k in s.camera for k, _ in SIZES) and s.kind != "still" and s.size == "MS":
                notes.append(f"{where} {s.id}：看不出鏡位「{s.camera}」是哪一種景別，先當成中景；範本第 5 節有可以用的寫法")
            if off := [p["name"] for p in people.values() if p["id"] not in s.characters
                       and any(ln.speaker == p["id"] for ln in s.lines)]:
                notes.append(f"{where} {s.id}：說話的「{'、'.join(off)}」不在這一鏡的人物欄，會當成畫面外的聲音")
        total = re.search(rf"^\W*合計\W*?{COLON}\D{{0,3}}(\d+(?:\.\d+)?)", body, re.M)
        if total and float(total[1]) != ep.duration:
            notes.append(f"{where}：合計寫 {total[1]} 秒，分鏡表加起來是 {ep.duration:g} 秒，請確認有沒有漏掉一鏡")
        episodes.append(ep)
    if odd := [h for h in re.findall(r"^#+ *(第.+集.*)$", text, re.M) if f"### {h}" not in text.splitlines()]:
        bad.append(f"分集劇本：集的標題前面要剛好三個 #，請改「{odd[0][:30]}」")
    if not _none(rules.get("旁白", "")) and not any(ln.speaker == "narrator" for e in episodes for s in e.shots for ln in s.lines):
        notes.append("旁白填了「有」，但分鏡表裡沒有「旁白：…」的台詞")
    planned = [_episode_number(x) for x in re.split(r"[^\d一二三四五六七八九十]+", unicodedata.normalize("NFKC", work.get("這次要做的集數", ""))) if x]
    if episodes and planned and None not in planned and max(planned) > max(e.number for e in episodes):
        notes.append(f"這次要做的集數寫「{work['這次要做的集數']}」，劇本裡只有第 {'、'.join(str(e.number) for e in episodes)} 集")
    if not episodes:
        bad.append("分集劇本：找不到「### 第 1 集：集名」")
    if bad:
        raise ScriptError("劇本需要修改：\n  - " + "\n  - ".join(dict.fromkeys(bad)))
    return config, bible, episodes, notes


def _split_story(body: str) -> tuple[list[str], list[str]]:
    """The fields of an episode, and everything from its first table on."""
    lines = body.splitlines()
    end = next((i for i, ln in enumerate(lines) if ln.strip().startswith("|")), len(lines))
    return lines[:end], lines[end:]


def _follows(action: str, before: list[str], bad: list[str], where: str) -> tuple[str, str | None]:
    """(action, shot it goes on from) for an action that starts with 接 S03： or 接上一鏡："""
    last = r"[上前]一?個?鏡(?!子)頭?"
    other = "|".join([r"[上前](?:一個?|個)鏡(?!子)頭?"] + [rf"(?<![A-Za-z0-9]){re.escape(b)}(?![A-Za-z0-9])" for b in before if not b.isdigit()])
    m = re.match(rf"[*「『（(]*\s*(?:[緊承延]?[接續][續著]?|承)\s*({last}|(?:鏡頭?\s*)?[A-Za-z0-9]+)", action)
    found, rest = None, action
    if m:
        said, rest = re.sub(r"^鏡頭?\s*", "", m[1]), action[m.end():]
        previous = re.fullmatch(last, said)
        found = (before[-1] if before else None) if previous else next((b for b in before if b.lower() == said.lower()), None)
        end = re.match(r"\s*[：:，,。」』）)*]+[：:，,、\s*]*|\s+(?![的、和與])|$", rest)
        if said.isdigit() and not re.match(r"\s*[：:]", rest) or \
                found is None and not previous and not re.fullmatch(r"[A-Za-z]{1,3}\d+", said) and not re.match(r"\s*[：:]", rest):
            found, rest = None, action  # 接 3 通電話
        elif found is None:
            bad.append(f"{where}：要接的「{said}」不是前面的鏡號")
            return rest, None
        elif end is None:
            bad.append(f"{where}：動作要接上一鏡時，請寫成「接 {found}：動作」")
            return rest, found
        else:
            rest = rest[end.end():]
    if odd := re.search(other, rest, re.I):
        bad.append(f"{where}：畫面動作提到「{odd[0]}」，影片模型看不到別的鏡頭。要接著拍，請在最前面寫「接 "
                   f"{before[-1] if before else 'S01'}：」；不是的話，請直接寫這一鏡看得到什麼")
    return rest, found


def _shot(row: dict[str, str], where: str, people: dict, places: dict, texts: dict, dubbed: bool,
          before: list[str], bad: list[str]) -> dict:
    row = {c: row.get(c, "") for c in SHOT_COLUMNS}
    sid = row["鏡"]
    where = f"{where} {sid}"
    seconds = _number(row["秒"], bad, f"{where} 的秒數", "秒") or 0
    if not (MIN_SHOT <= seconds <= MAX_SHOT and seconds == int(seconds)):
        bad.append(f"{where}：秒數要是 {MIN_SHOT}–{MAX_SHOT} 的整數")
    place = places.get(row.get("場景", ""))
    if place is None:
        bad.append(f"{where}：場景「{row.get('場景', '')}」沒有在第 4 節寫")
    cast = [n for n in re.split(r"[、，,／/]", row.get("人物", "")) if not _none(n) and n.strip() != "無人"]
    if len(cast) > MAX_CHARS:
        bad.append(f"{where}：一鏡最多 {MAX_CHARS} 個角色")
    for n in cast:
        if n.strip() not in people:
            bad.append(f"{where}：人物「{n.strip()}」沒有在第 3 節寫（第 3 節的名字是「{'」「'.join(people)}」，要一字不差）")
    action, follows = _follows(row.get("畫面動作", ""), before, bad, where)
    if not action:
        bad.append(f"{where}：畫面動作沒有填")

    lines, start = [], 0.3  # a little room before the first word, unless the lines need all of the shot
    spoken = row.get("台詞", "")
    names = "|".join(map(re.escape, sorted([*people, "旁白"], key=len, reverse=True)))
    says = rf"(?:{names})\s*(?:[〔（(][^〕）)]*[〕）)])?\s*{COLON}"  # someone starts to speak
    # ... or somebody who isn't in the cast: a short name and a colon after the end of a sentence
    other = rf"[\s！。？!?…；;~～」]\s*([^\s\d：:，。！？!?、；;]{{1,8}})\s*(?:OS|VO)?\s*(?:[〔（(][^〕）)]*[〕）)])?\s*{COLON}(?!\d)"
    for part in [] if _none(spoken) else re.split(rf"／|<br\s*/?>|/(?=\s*{says})", spoken):
        m = re.fullmatch(rf"\s*({names}|[^〔（(：:]+?)\s*(?:[〔（(](.*?)[〕）)])?\s*{COLON}\s*(.+?)\s*", part)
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
        if odd := re.search(other, m[3], re.I):
            bad.append(f"{where}：「{odd[1]}：」看起來是另一個人說話，中間要用「／」隔開；是同一句話就不要用冒號")
            continue
        if m[2] and not narrator and re.search(INNER, m[2].strip()):
            bad.append(f"{where}：「{m[2]}」是內心話，嘴巴不會動。請改成「旁白：…」（要配音），或改成小聲說出來")
            continue
        if odd := re.search(r"[（(〔][^）)〕]*[）)〕]", m[3]):
            bad.append(f"{where}：台詞裡的「{odd[0]}」會被唸出來。動作寫在「畫面動作」，語氣寫在角色名後面的〔〕")
            continue
        lines.append({"speaker": "narrator" if narrator else people[m[1]]["id"], "text": m[3],
                      "start": round(max(0, min(start, seconds - len(m[3]) / READ_RATE)), 2), "mode": "vo" if narrator or dubbed else "native",
                      "style": m[2] or ""})
        start += len(m[3]) / READ_RATE
    if (chars := sum(len(ln["text"]) for ln in lines)) > seconds * READ_RATE:
        bad.append(f"{where}：台詞 {chars} 字，{seconds:g} 秒最多 {int(seconds * READ_RATE)} 字")
        lines = []

    card = row.get("文字", "")
    note = ""
    if not _none(card):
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
    size = "INSERT" if note else next((v for k, v in SIZES if k in camera), None) or \
        next((v for _, v in SIZES if re.search(rf"(?<![A-Za-z]){v}(?![A-Za-z])", camera)), "MS")
    return {"id": sid, "duration": float(seconds), "size": size, "location": place["id"] if place else "",
            "characters": [people[n.strip()]["id"] for n in cast if n.strip() in people],
            "action": action, "camera": camera, "sfx": "" if _none(row.get("音效", "")) else row["音效"],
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
            *(root / "episodes" / f"ep{ep.number:02d}.shots.json" for ep in episodes), *([] if kept else [copy])]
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
