"""Text cards: shots of writing the audience has to read (kind "still").

Video models garble Chinese, so these shots are typeset with a real font and rendered by
ffmpeg, free and offline, whichever workflow makes the other shots. The writing sits on a
darkened, blurred copy of the shot's location plate so it matches the scene, with a slow
push-in. A `first_frame` replaces the typeset card with your own picture.

The writing comes from the shot's `notes`, one line per card:
  TEXT T1 [載體/樣式] 第一行／第二行／左欄：右欄
載體 or 樣式 pick the look: 手機 / 訊息 -> chat bubble, 告示 / 招牌 / 看板 -> board, anything else
-> paper. 手寫 uses a handwriting font, 表格 rules the "左欄：右欄" lines as a table.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from ..media import run
from .base import Capabilities, ProviderError, VideoRequest, VideoResult

W, H, FPS = 1080, 1920, 24
FONTS = Path(__file__).resolve().parents[1] / "fonts"
PRINT, HAND = "Noto Sans TC", "Iansui"
NOTE = re.compile(r"^TEXT\s+(\S+)\s+\[([^/\]]*)/?([^\]]*)\]\s*(.+)$", re.M)
BREAK_AFTER = "，。！？；、：…"
_HAN, _UNIT = "〇零一二兩三四五六七八九十百千萬", "[年月日號歲點時分秒元樓個天週次位張份折集班]"
WORD = re.compile(  # what a line break may not cut
    rf"[「『（《〈【〔“]*(?:(?:民國|西元)?(?:(?:[0-9０-９][0-9０-９.,:]*|[{_HAN}]+) ?{_UNIT} ?){{1,4}}半?"  # a whole date, time or amount
    rf"|[!-~]+{_UNIT}?|[０-９]+(?:[－．：，][０-９]+)*{_UNIT}?|[{_HAN}]+|[^!-~]) ?[{BREAK_AFTER}」』）》〉】〕”]*")


ITEM = re.compile(r"[（(]?[0-9０-９一二三四五六七八九十]+(?:[、)）]|[.．](?![0-9０-９]))|第[0-9０-９一二三四五六七八九十]+[條項點則][ ：:，、]|[-－‧・•●★☆◆◇■□▲※✓①-⑳]")  # the first of a list, not a headline


def parse_note(notes: str) -> tuple[str, str, list[str]] | None:
    """(carrier, style, lines) of the first TEXT line, or None."""
    m = NOTE.search(notes or "")
    if not m:
        return None
    lines = [x.strip() for x in re.split(r"[／\n]", m[4]) if x.strip()]
    return (m[2].strip(), m[3].strip(), lines) if lines else None


def _wide(text: str) -> float:
    """Width in full-width characters."""
    return sum(0.6 if ch.isascii() else 1 for ch in text)


def _wrap(text: str, most: float) -> list[str] | None:
    """Few and even lines, broken at punctuation or spaces where that costs no more than one extra line,
    never inside a number, a date or a Latin word. None if a single word is wider than a line."""
    words = WORD.findall(text)
    if number := ITEM.match(text):  # of a list item: stays with its text
        head = 1
        while len("".join(words[:head])) < number.end():
            head += 1
        words[:head + 1] = ["".join(words[:head + 1])]
    best: list[tuple | None] = [(0.0, [])]  # per number of words used: (cost, the lines)
    for end in range(1, len(words) + 1):
        options = []
        for start in range(end - 1, -1, -1):
            line = "".join(words[start:end]).strip()
            if _wide(line) > most:
                break
            if best[start] is None:
                continue
            cost, before = best[start]
            nice = end == len(words) or words[end - 1][-1] in BREAK_AFTER + " "
            options.append((cost + 12 + (0 if nice else 24) + 0.15 * (most - _wide(line)) ** 2, before + [line]))
        best.append(min(options, default=None))
    return best[-1][1] if best[-1] else None


def _cuts(text: str, rows: list[str]) -> int:
    """Line breaks that are not at punctuation or a space, so that may have cut a word."""
    at = cuts = 0
    for row in rows[:-1]:
        at = text.index(row, at) + len(row)
        if row[-1] not in BREAK_AFTER + "」』）》〉】〕”" and not text[at:at + 1].isspace():
            cuts += 1
    return cuts


def _fit(lines: list[str], width: int, height: int, biggest: int) -> tuple[int, list[str]]:
    """(font size, lines): unbroken lines if they stay big enough, else wrapped, a bit smaller when that
    saves cutting a phrase in two."""
    whole = min(biggest, int(width / max(map(_wide, lines))), int(height / 1.5 / len(lines)))
    if whole >= 64:
        return whole, lines
    fallback, fewest = None, 0
    for size in range(biggest, 35, -4):
        if fallback and size < 52:
            break
        parts = [_wrap(ln, width / size) for ln in lines]
        if None not in parts and sum(map(len, parts)) * size * 1.5 <= height:
            made = size, [row for part in parts for row in part]
            cuts = sum(map(_cuts, lines, parts))
            if not cuts:
                return made
            if fallback is None or cuts < fewest:
                fallback, fewest = made, cuts
    if fallback:
        return fallback
    raise ProviderError("too much writing for one text card, or one long word that can't be broken (a web address?); "
                        "split it into two shots or shorten it")


def _esc(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")


class _Ass:
    def __init__(self, tilt: float = 0.0):
        self.rows, self.tilt = [], f"\\org({W // 2},{H // 2})\\frz{tilt}"

    def _add(self, tags: str, text: str) -> None:
        self.rows.append(f"Dialogue: {len(self.rows)},0:00:00.00,0:01:00.00,D,,0,0,0,,{{{tags}{self.tilt}}}{text}")

    def box(self, x: int, y: int, w: int, h: int, color: str, *, alpha: str = "00", blur: int = 0, r: int = 0) -> None:
        k = round(r * 0.45)  # round corners
        path = (f"m {r} 0 l {w - r} 0 b {w - k} 0 {w} {k} {w} {r} l {w} {h - r} b {w} {h - k} {w - k} {h} {w - r} {h} "
                f"l {r} {h} b {k} {h} 0 {h - k} 0 {h - r} l 0 {r} b 0 {k} {k} 0 {r} 0")
        self._add(f"\\an7\\pos({x},{y})\\p1\\bord0\\shad0\\1c&H{color}&\\1a&H{alpha}&\\blur{blur}", path)

    def text(self, x: int, y: int, text: str, size: int, color: str, *, font: str = PRINT, bold: bool = False,
             align: int = 5) -> None:
        self._add(f"\\an{align}\\pos({x},{y})\\fn{font}\\fs{int(size * 1.35)}\\bord{size * (0.02 if bold else 0.012):.1f}\\shad0"
                  f"\\1c&H{color}&\\3c&H{color}&",
                  _esc(text))

    def write(self, path: Path) -> None:
        path.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, Alignment
Style: D,{PRINT},60,&H00000000,7

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(self.rows) + "\n", encoding="utf-8")


def layout(carrier: str, style: str, lines: list[str]) -> _Ass:
    """Colours are ASS style, blue-green-red (BBGGRR)."""
    look, font = carrier + style, HAND if "手寫" in style else PRINT
    joined_all = " ".join(lines)
    is_hud_content = any(k in joined_all for k in ("伺服器", "地獄級", "任務完成", "自訂任務", "NPC", "派班指令", "家庭契約"))
    if any(k in look for k in ("系統", "結算", "介面", "HUD", "hud")) or is_hud_content:
        # Dark translucent cinematic HUD / system card with semantic gold or crimson accent
        joined = " ".join(lines)
        warn = any(k in joined for k in ("負債", "地獄", "警告", "失敗", "扣除", "歸零"))
        accent = "5252EB" if warn else "48B8E6"  # crimson (#EB5252) or warm gold (#E6B848)
        badge_bg = "241C42" if warn else "1C2E3A"
        a = _Ass()
        if len(lines) >= 2:
            eyebrow = lines[0]
            body = lines[1:]
            eye_size = min(54, max(38, int(740 / max(1.0, _wide(eyebrow)))))
            size, rows = _fit(body, 740, 620, 112)
            body_h = int(len(rows) * size * 1.55)
            h = max(body_h + 290, 520)
            top = (H - 180 - h) // 2
            a.box(88, top + 20, 904, h, "000000", alpha="55", blur=24, r=28)
            a.box(84, top, 912, h, accent, alpha="30", r=28)
            a.box(88, top + 4, 904, h - 8, "1E1612", alpha="12", r=25)
            a.box(88, top + 4, 904, 10, accent, r=4)  # top accent bar
            a.box(W // 2 - 220, top + 58, 440, 66, badge_bg, r=33)
            a.text(W // 2, top + 91, eyebrow, eye_size, accent, font=font, bold=True)
            y = top + 170
            for i, row in enumerate(rows):
                is_last_tag = i == len(rows) - 1 and len(rows) >= 2 and _wide(row) <= 8
                col = accent if is_last_tag else "F6F4F0"
                a.text(W // 2, y + int((i + 0.5) * size * 1.55), row, size, col, font=font, bold=True)
            return a
        size, rows = _fit(lines, 740, 640, 116)
        h = max(int(len(rows) * size * 1.55) + 220, 460)
        top = (H - 180 - h) // 2
        a.box(88, top + 20, 904, h, "000000", alpha="55", blur=24, r=28)
        a.box(84, top, 912, h, accent, alpha="30", r=28)
        a.box(88, top + 4, 904, h - 8, "1E1612", alpha="12", r=25)
        a.box(88, top + 4, 904, 10, accent, r=4)
        for i, row in enumerate(rows):
            a.text(W // 2, top + 110 + int((i + 0.5) * size * 1.55), row, size, "F6F4F0", font=font, bold=True)
        return a

    if any(k in look for k in ("識別", "名牌", "廠牌", "科技")):
        # Clean semiconductor / corporate ID badge with lanyard slot and cool steel-blue header
        a = _Ass()
        head = lines[0] if len(lines) >= 2 else ""
        body = lines[1:] if head else lines
        head_size = min(70, max(44, int(740 / max(1.0, _wide(head))))) if head else 0
        size, rows = _fit(body, 740, 520, 86)
        header_h = 176 if head else 84
        body_h = int(len(rows) * size * 1.55)
        white_h = max(body_h + 150, 320)
        h = header_h + white_h
        top = (H - 180 - h) // 2
        a.box(92, top + 22, 896, h, "000000", alpha="55", blur=24, r=26)
        a.box(88, top, 904, h, "F6F4F0", r=26)
        a.box(88, top, 904, header_h, "3E2A1C", r=24)  # dark tech-navy header
        a.box(88, top + header_h - 6, 904, 10, "D89830")  # cyan-blue accent line
        a.box(W // 2 - 76, top + 26, 152, 22, "F6F4F0", r=11)  # lanyard slot
        if head:
            a.text(W // 2, top + 114, head, head_size, "FFFFFF", font=font, bold=True)
        y = top + header_h + (white_h - body_h) // 2
        for i, row in enumerate(rows):
            a.text(W // 2, y + int((i + 0.5) * size * 1.55), row, size, "26201C", font=font, bold=True)
        return a

    if any(k in look for k in ("手機", "訊息", "通知")):
        # Sleek dark-mode smartphone lockscreen notification card with semantic +/- amount colors
        size, rows = _fit(lines, 680, 720, 72)
        card_h = int(len(rows) * size * 1.6) + 150
        a = _Ass()
        top = 500
        a.box(96, 158, 888, 1410, "000000", alpha="55", blur=24, r=112)
        a.box(92, 146, 896, 1424, "2C2826", r=112)  # titanium bezel
        a.box(106, 160, 868, 1396, "141210", r=100)  # dark bezel inner
        a.box(118, 172, 844, 1372, "221D1A", r=90)  # dark lockscreen wallpaper
        a.box(W // 2 - 92, 200, 184, 44, "0C0A08", r=22)  # dynamic island
        # Frosted dark notification card
        a.box(148, top + 12, 784, card_h, "000000", alpha="50", blur=16, r=42)
        a.box(148, top, 784, card_h, "3A332E", alpha="10", r=42)
        # Small app dot & subtle divider
        joined = " ".join(rows)
        dot_col = "6BD658" if ("＋" in joined or "+" in joined) and not ("－" in joined or "-" in joined) else "E0A040"
        a.box(188, top + 40, 34, 34, dot_col, r=10)
        a.box(238, top + 48, 180, 18, "787068", r=9)
        a.box(184, top + 96, 712, 2, "524A44")
        for i, row in enumerate(rows):
            if "＋" in row or "+" in row:
                col = "7AE068"  # emerald green (BGR)
            elif "－" in row or "-" in row:
                col = "6B6BFF"  # coral red (BGR)
            else:
                col = "F4F2F0"
            a.text(192, top + 124 + int((i + 0.5) * size * 1.6), row, size, col, font=font, bold=(i == 0), align=4)
        return a

    if any(k in look for k in ("告示", "招牌", "看板")):
        size, rows = _fit(lines, 780, 760, 140)
        h, a = int(len(rows) * size * 1.55) + 200, _Ass()
        top = (H - 160 - h) // 2
        a.box(84, top + 18, 920, h, "000000", alpha="65", blur=20, r=20)
        a.box(80, top, 920, h, "324A24", r=20)
        a.box(98, top + 18, 884, h - 36, "F4F6F4", r=12)
        for i, row in enumerate(rows):
            a.text(W // 2, top + 100 + int((i + 0.5) * size * 1.55), row, size, "243B1B", font=font, bold=font == PRINT)
        return a

    if "表" in style:  # 初一:阿哲 typed with a half-width colon, but not 22:00
        lines = [re.sub(r"(?<![0-9A-Za-z]):|:(?![0-9/])", "：", ln) for ln in lines]
    ink, a = ("5A2E1E" if font == HAND else "2E2826"), _Ass(tilt=1.6)
    pairs = [ln for ln in lines if "：" in ln] if "表" in style else []
    first = next((i for i, ln in enumerate(lines) if ln in pairs), len(lines))
    heads, feet = lines[:first], lines[first + len(pairs):]
    if lines[first:first + len(pairs)] != pairs:  # something between the rows: keep the order, as plain lines
        pairs = []
    if len(pairs) == 1 and not heads and pairs[0].split("：")[0].find("，") > 0:  # 標題，左欄：右欄
        head, pairs[0] = pairs[0].split("，", 1)
        heads = [head]
    cells = []
    for ln in pairs:  # at the first colon that isn't in a time: 22：00～06：00：阿哲
        colon = re.search(r"(?<![0-9０-９])：|：(?![0-9０-９])", ln) or re.search("：", ln)
        cells.append([ln[:colon.start()].strip(), ln[colon.end():].strip()])
    title, head_rows = _fit(heads, 780, 330, 96) if pairs and heads else (0, [])
    small, foot_rows = _fit(feet, 780, 240, 60) if pairs and feet else (0, [])
    rest = int((len(head_rows) * title + len(foot_rows) * small) * 1.5) + 200 + 30 * bool(feet)  # all but the table
    wide = [max((_wide(row[i]) for row in cells), default=1) or 1 for i in (0, 1)]  # of each column
    size = min(76, int((1500 - rest) / 1.9 / max(1, len(pairs))), int(680 / sum(wide)))
    if size < 36:  # doesn't fit in two columns: plain lines
        pairs = []
    if pairs:
        row_h = int(size * 1.9)
        h = rest + row_h * len(pairs)
    else:
        # three lines or more under a short first one: a notice with a headline
        head = lines[0] if font == PRINT and len(lines) >= 3 and _wide(lines[0]) <= 6 and not ITEM.match(lines[0]) else ""
        big = min(170, int(740 / _wide(head))) if head else 0
        size, rows = _fit(lines[1:] if head else lines, 740, 900 - int(big * 1.6), 100 if head else 130)
        h = max(int(len(rows) * size * 1.5 + big * 1.6) + 260, 620)
    top = (H - 160 - h) // 2
    a.box(96, top + 26, 900, h, "000000", alpha="60", blur=26)
    a.box(90, top, 900, h, "E8F0F3", r=4)
    if not pairs:
        y = top + (h - int(len(rows) * size * 1.5 + big * 1.6)) // 2
        if head:
            a.text(W // 2, y + int(big * 0.7), head, big, ink, font=font, bold=True)
            y += int(big * 1.6)
        for i, row in enumerate(rows):
            a.text(W // 2, y + int((i + 0.5) * size * 1.5), row, size, ink, font=font)
        return a
    y = top + 90
    for row in head_rows:
        a.text(W // 2, y + int(title * 0.75), row, title, ink, font=font, bold=font == PRINT)
        y += int(title * 1.5)
    y += 20
    for i in range(len(pairs) + 1):
        a.box(160, y + i * row_h, 760, 4, ink)
    left = 380  # half of the table each, unless one column needs more
    if wide[0] * size > 340:
        left = int(wide[0] * size) + 40
    elif wide[1] * size > 340:
        left = 760 - int(wide[1] * size) - 40
    for x in (160, 160 + left, 916):
        a.box(x, y, 4, row_h * len(pairs) + 4, ink)
    for i, cell in enumerate(cells):
        for x, word in zip((160 + left // 2, 160 + (left + 760) // 2), cell):
            a.text(x, y + int((i + 0.5) * row_h), word, size, ink, font=font)
    y += row_h * len(pairs) + 30
    for i, row in enumerate(foot_rows):
        a.text(W // 2, y + int((i + 0.5) * small * 1.5), row, small, ink, font=font)
    return a


class TextCardVideo:
    name = "textcard"
    model = "drama-forge text card (ffmpeg, Noto Sans TC / Iansui)"
    caps = Capabilities(
        durations=[x / 4 for x in range(4, 61)],
        resolutions=["1080p"],
        max_ref_images=99,
        kinds={"still"},
        usd_per_second={"1080p": 0.0},
    )

    def available(self) -> bool:
        return True

    def generate(self, req: VideoRequest, out: Path) -> VideoResult:
        note = parse_note(req.prompt)
        if note is None and not req.first_frame:
            raise ProviderError("a still shot needs `TEXT T1 [載體/樣式] 內容` in notes, or a first_frame")
        with tempfile.TemporaryDirectory() as td:
            picture = Path(td) / "card.png"
            if req.first_frame:
                if not Path(req.first_frame).exists():
                    raise ProviderError(f"first_frame not found: {req.first_frame}")
                run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(Path(req.first_frame).resolve()), "-vf",
                     f"scale={2 * W}:{2 * H}:force_original_aspect_ratio=increase:flags=lanczos,crop={2 * W}:{2 * H}",
                     "-frames:v", "1", str(picture)])
            else:
                self._typeset(note, req.ref_images, Path(td), picture)
            frames = max(1, round(req.seconds * FPS))
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(picture), "-vf",
                 f"zoompan=z='1+0.05*on/{frames}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d={frames}:s={W}x{H}:fps={FPS},"
                 "format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", str(out)])
        return VideoResult(path=out, model=self.model, seconds=req.seconds, cost_usd=0.0, sent_prompt=req.prompt)

    @staticmethod
    def _typeset(note: tuple[str, str, list[str]], plates: list[str], td: Path, picture: Path) -> None:
        layout(*note).write(td / "card.ass")
        shutil.copy2(FONTS / "Iansui-Regular.ttf", td)
        plate = next((p for p in plates if Path(p).exists()), None)
        if plate:  # never near black: `letterbox` would take a dark surround for bars
            source = ["-i", str(Path(plate).resolve())]
            back = (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=28,"
                    "format=yuv420p,lutyuv=y='clip(val*0.6,48,150)'")
        else:
            source = ["-f", "lavfi", "-i", f"gradients=s={W}x{H}:c0=0x5a6660:c1=0x39423e:x0=0:y0=0:x1=0:y1={H}:d=1"]
            back = "format=yuv420p"
        run(["ffmpeg", "-y", "-loglevel", "error", *source, "-vf",
             f"{back},scale={2 * W}:{2 * H}:flags=lanczos,ass=card.ass:fontsdir=.", "-frames:v", "1", picture.name], cwd=td)
