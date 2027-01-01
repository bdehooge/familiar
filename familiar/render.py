"""Pure PIL drawing: sprite + speech bubble + status footer. No windowing here, so it can be previewed headless."""
import datetime, functools
from PIL import Image, ImageDraw, ImageFont

from .activity import claude_name

CW = 330
BG, EDGE = (10, 16, 30, 222), (60, 150, 210, 200)
COOL, WARM, HOT, DIM, TEXT = (120, 220, 255, 255), (255, 196, 90, 255), (255, 110, 110, 255), (140, 165, 190, 255), (220, 236, 250, 255)


@functools.lru_cache(maxsize=None)
def font(size, bold=False):
    # Segoe UI first, then Arial-width fallbacks so labels fit off Windows too; DejaVu is wider and cuts names short.
    names = (["seguisb.ttf", "segoeuib.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"] if bold
             else ["segoeui.ttf", "LiberationSans-Regular.ttf", "Arial.ttf", "DejaVuSans.ttf"])
    for name in names:
        for base in ("C:/Windows/Fonts/", "/usr/share/fonts/truetype/liberation/", "/usr/share/fonts/truetype/dejavu/",
                     "/Library/Fonts/", "/System/Library/Fonts/Supplemental/", ""):
            try:
                return ImageFont.truetype(base + name, size)
            except Exception:
                pass
    return ImageFont.load_default()


F_BUBBLE, F_CELL, F_HEAD = (14, False), (12, True), (11, True)      # (size, bold), scaled by Canvas


class Canvas:
    """ImageDraw in layout units: everything is laid out at 100% and drawn at scale k, so text stays sharp."""

    def __init__(self, img, k=1.0):
        self.dr, self.k = ImageDraw.Draw(img), k

    def _xy(self, v):
        return [self._xy(i) for i in v] if isinstance(v[0], (tuple, list)) else tuple(i * self.k for i in v)

    def _w(self, width):
        return max(1, round(width * self.k))

    def _font(self, f):
        return font(max(1, round(f[0] * self.k)), f[1])

    def textlength(self, s, font):
        return self.dr.textlength(s, font=self._font(font)) / self.k

    def text(self, xy, s, font, fill):
        self.dr.text(self._xy(xy), s, font=self._font(font), fill=fill)

    def line(self, xy, fill, width=1):
        self.dr.line(self._xy(xy), fill=fill, width=self._w(width))

    def polygon(self, xy, fill):
        self.dr.polygon(self._xy(xy), fill=fill)

    def rounded_rectangle(self, xy, radius, fill, outline, width=1):
        self.dr.rounded_rectangle(self._xy(xy), radius=radius * self.k, fill=fill, outline=outline, width=self._w(width))


def level(v, warm, hot):
    if v is None:
        return DIM
    return COOL if v < warm else (WARM if v < hot else HOT)


def usage_color(pct, stale=False, reset=False):
    """Same thresholds for every row. An old reading keeps its color, a bit darker; it only goes grey once its window has reset."""
    if stale and reset:
        return DIM
    col = level(pct, 70, 90)
    return tuple(round(c * 0.8) for c in col[:3]) + (255,) if stale else col


def until(iso):
    try:
        s = (datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
    except Exception:
        return ""
    if s <= 0:
        return "now"
    d, h, m = int(s // 86400), int(s % 86400 // 3600), int(s % 3600 // 60)
    return "%dd %dh" % (d, h) if d else "%dh %02dm" % (h, m)


def wrap(dr, text, width, fnt):
    """Up to 6 lines that fit width. Words that are too long (file paths) are split; dropped text ends in an ellipsis."""
    fits = lambda s: dr.textlength(s, font=fnt) <= width
    lines, cur = [], ""
    for w in text.split():
        nxt = (cur + " " + w).strip()
        if fits(nxt):
            cur = nxt
            continue
        if cur:
            lines.append(cur)
        while len(w) > 1 and not fits(w):
            n = next((i for i in range(len(w) - 1, 1, -1) if fits(w[:i])), 1)
            lines.append(w[:n])
            w = w[n:]
        cur = w
    lines.append(cur)
    if len(lines) > 6:
        last = lines[5]
        while last and not fits(last + chr(8230)):
            last = last[:-1]
        lines = lines[:5] + [last + chr(8230)]
    return lines


HW_H, USAGE_H, ROW_H, NAME_W = 64, 75, 15, 100


def claude_rows(claude):
    """Usage rows for one account (a dict) or several (a list of dicts with a label)."""
    return claude if isinstance(claude, list) and claude else [claude or {}]


def footer_h(hardware=True, accounts=1):
    """Footer height: the usage rows always, the hardware table only when enabled."""
    return USAGE_H + ROW_H * (accounts - 1) + (HW_H if hardware else 0)


def footer(dr, x0, y0, w, sysd, claude, tokens, err=None, codex=None, hardware=True, antigravity=None, active=()):
    """Optional hardware table:   LOAD %  TEMP °C  POWER W
                       CPU      12      63       73
                       GPU      87      62      173
                       RAM      61  9.1G free  of 31G
       then one row per Claude account, Codex, Antigravity and tokens in the last 24 hours."""
    dr.rounded_rectangle([x0, y0, x0 + w, y0 + footer_h(hardware, len(claude_rows(claude))) - 2], radius=11, fill=BG, outline=EDGE, width=1)
    cpu, gpu, ram = (sysd or {}).get("cpu", {}), (sysd or {}).get("gpu", {}), (sysd or {}).get("ram", {})
    label_w, col_w = 72, (w - 20 - 72) / 3
    lx, top = x0 + 10, y0 + 5
    if hardware:
        hardware_table(dr, x0, w, lx, top, label_w, col_w, cpu, gpu, ram)
        y = top + 15 + 3 * 15 + 4
        dr.line([(lx, y - 2), (x0 + w - 10, y - 2)], fill=(40, 60, 85, 255), width=1)
    else:
        y = top - 2
    usage(dr, lx, y, w, NAME_W, claude, codex, tokens, err, antigravity, active)


def hardware_table(dr, x0, w, lx, top, label_w, col_w, cpu, gpu, ram):
    """One row per component, one column per reading. Cells: (value, warm from, hot from, format)."""
    def centered(i, y, s, fnt, fill):
        dr.text((lx + label_w + col_w * (i + 0.5) - dr.textlength(s, font=fnt) / 2, y), s, font=fnt, fill=fill)

    for i, h in enumerate(("LOAD %", "TEMP °C", "POWER W")):
        centered(i, top, h, F_HEAD, DIM)
    free = ram.get("free_gb")      # RAM has no temp or power: show free and total instead
    rows = [
        ("CPU", [(cpu.get("load"), 70, 90, "%d"), (cpu.get("temp"), 75, 88, "%d"), (cpu.get("power"), 1e9, 1e9, "%d")]),
        ("GPU", [(gpu.get("load"), 70, 90, "%d"), (gpu.get("temp"), 70, 80, "%d"), (gpu.get("power"), 1e9, 1e9, "%d")]),
        ("RAM", [(ram.get("load"), 75, 90, "%d"), (free, 0, 0, "%.1fG free"), (ram.get("total_gb") if free is not None else None, 1e9, 1e9, "of %.0fG")]),
    ]
    for r, (label, cells) in enumerate(rows):
        y = top + 15 + r * 15
        dr.text((lx, y), label, font=F_HEAD, fill=DIM)
        for i, (v, warm, hot, fmt) in enumerate(cells):
            col = level(v, warm, hot)
            if label == "RAM" and i == 1 and v is not None:      # less free is worse
                col = HOT if v < 2.5 else (WARM if v < 4 else COOL)
            centered(i, y - 1, fmt % v if v is not None else "-", F_CELL, col)


def usage(dr, lx, y, w, label_w, claude, codex, tokens, err, antigravity=None, active=()):
    """Rows never move: a source with nothing to report shows a dash. A dot marks the rows in active."""
    half = (w - 20 - label_w) / 2

    def row_name(y, label, row=None):
        if row is not None and row in active:
            dr.text((lx - 6, y), chr(8226), font=F_CELL, fill=COOL)
        dr.text((lx, y + 1), label, font=F_HEAD, fill=TEXT if row in active else DIM)

    def value(y, s, fnt=F_HEAD, fill=DIM):
        dr.text((lx + label_w, y + (fnt == F_HEAD)), s, font=fnt, fill=fill)

    def windows(y, wins, stale=False):
        """Up to two windows as 'NAME 38% · 2h 10m', colored by how full they are. No bars: % is enough."""
        for i, (name, wd) in enumerate(wins[:2]):
            x = lx + label_w + half * i
            pct = round(wd.get("pct", 0))
            dr.text((x, y + 1), name, font=F_HEAD, fill=DIM)
            x += dr.textlength(name + " ", font=F_HEAD)
            s = "%d%%" % pct
            t = until(wd.get("resets") or "")
            dr.text((x, y), s, font=F_CELL, fill=usage_color(pct, stale, t == "now"))
            if t:
                dr.text((x + dr.textlength(s + " ", font=F_CELL), y + 1), "· " + t, font=F_HEAD, fill=DIM)

    yy = y + 2
    for c in claude_rows(claude):
        label = claude_name(c.get("label") or "CLAUDE")
        if label != "Claude" and dr.textlength(label, font=F_HEAD) > label_w - 4:
            while label and dr.textlength(label + chr(8230), font=F_HEAD) > label_w - 4:
                label = label[:-1]
            label += chr(8230)
        row_name(yy, label, c.get("id"))
        if c.get("five") or c.get("week"):
            windows(yy, [(n, v) for n, v in (("5h", c.get("five")), ("wk", c.get("week"))) if v], c.get("stale"))
        else:
            value(yy, c.get("note") or ("usage unavailable" if err else "loading" + chr(8230)))
        yy += ROW_H
    row_name(yy, "Codex", "codex")
    wins = [(v["name"], v) for v in ((codex or {}).get("primary"), (codex or {}).get("secondary")) if v]
    if wins:
        windows(yy, wins, codex.get("stale"))
    else:
        value(yy, "-")
    yy += ROW_H
    row_name(yy, "Antigravity", "antigravity")
    wins = [(n, v) for n, v in (("5h", (antigravity or {}).get("five")), ("wk", (antigravity or {}).get("week"))) if v]
    if wins:
        windows(yy, wins, antigravity.get("stale"))
    else:
        value(yy, "-")
    yy += ROW_H
    row_name(yy, "Tokens:")
    if tokens is None:
        value(yy, "-")
    else:
        value(yy, ("%.1fM" % (tokens / 1e6) if tokens >= 1e6 else "%dk" % (tokens // 1000)) + " last 24H", F_CELL, TEXT)


def compose(sprite, bob, bubble, stats, ch, k=1.0):
    """stats = None or dict(system, claude, codex, antigravity, tokens, err, hardware, active). ch is the height at 100%;
    k is the window scale, and the sprite must already be scaled by it."""
    img = Image.new("RGBA", (round(CW * k), round(ch * k)), (0, 0, 0, 0))
    dr = Canvas(img, k)
    fh = footer_h(stats.get("hardware", True), len(claude_rows(stats.get("claude")))) if stats else 0
    base = ch - (fh + 6 if stats else 8)
    sx, sy = (img.width - sprite.width) // 2, round((base + bob) * k) - sprite.height
    img.alpha_composite(sprite, (sx, max(sy, 0)))
    if stats:
        footer(dr, 4, ch - fh - 2, CW - 8, stats.get("system"), stats.get("claude"), stats.get("tokens"), stats.get("err"),
               stats.get("codex"), stats.get("hardware", True), stats.get("antigravity"), stats.get("active") or ())
    if bubble:
        lines = wrap(dr, bubble, CW - 54, F_BUBBLE)
        lh = 19
        bw = int(max(dr.textlength(ln, font=F_BUBBLE) for ln in lines)) + 24
        bh = lh * len(lines) + 14
        bx = (CW - bw) // 2
        by = max(2, base - sprite.height / k - bh - 14)
        dr.rounded_rectangle([bx, by, bx + bw, by + bh], radius=12, fill=(12, 20, 36, 238), outline=(76, 201, 255, 255), width=2)
        tx = CW // 2 + 18
        dr.polygon([(tx - 9, by + bh - 1), (tx + 5, by + bh - 1), (tx - 6, by + bh + 11)], fill=(12, 20, 36, 238))
        dr.line([(tx - 9, by + bh), (tx - 6, by + bh + 11), (tx + 5, by + bh)], fill=(76, 201, 255, 255), width=2)
        for i, ln in enumerate(lines):
            dr.text((bx + 12, by + 6 + i * lh), ln, font=F_BUBBLE, fill=(232, 244, 255, 255))
    return img
