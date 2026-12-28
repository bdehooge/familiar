"""Headless footer checks: python -m pytest tests"""
import struct
from PIL import Image
from familiar import render, sources

SYS = {"cpu": {"load": 30, "temp": 63, "power": 73}, "gpu": {"load": 20, "temp": 55, "power": 26}, "ram": {"load": 70, "free_gb": 9, "total_gb": 31}}
CLAUDE = {"five": {"pct": 9, "resets": None}, "week": {"pct": 77, "resets": None}}
CODEX = {"primary": {"pct": 7, "resets": None, "name": "30d"}, "secondary": None}


def test_hardware_table_is_optional():
    full, usage_only = render.footer_h(True), render.footer_h(False)
    assert usage_only < full
    spr = Image.new("RGBA", (50, 50))
    for hw, h in ((True, full), (False, usage_only)):
        img = render.compose(spr, 0, None, {"system": SYS, "claude": CLAUDE, "codex": CODEX, "tokens": 5000, "hardware": hw}, 300)
        # footer panel starts exactly footer_h above the bottom: the pixel just above it is transparent
        assert img.getpixel((150, 300 - h - 4))[3] == 0
        assert img.getpixel((150, 300 - h + 4))[3] > 0


def test_components_are_rows_and_readings_are_columns():
    from unittest.mock import Mock
    dr = Mock()
    dr.textlength = lambda s, font: len(s) * 6
    render.hardware_table(dr, 0, 322, 10, 5, 72, 76, SYS["cpu"], {}, SYS["ram"])
    lines = {}
    for c in dr.text.call_args_list:
        (x, y), s = c.args
        lines.setdefault(round((y - 5) / 15), []).append((x, s))
    assert [[s for _, s in sorted(lines[r])] for r in range(4)] == [
        ["LOAD %", "TEMP " + chr(176) + "C", "POWER W"], ["CPU", "30", "63", "73"], ["GPU", "-", "-", "-"], ["RAM", "70", "9.0G free", "of 31G"]]


def test_stale_usage_keeps_its_color():
    from unittest.mock import Mock
    def colors(stale, resets=None):
        dr = Mock()
        dr.textlength = lambda s, font: len(s) * 6
        win = lambda pct, name: {"pct": pct, "resets": resets, "name": name}
        rows = {"five": win(100, "5h"), "week": win(75, "wk"), "stale": stale}
        codex = {"primary": win(100, "5h"), "secondary": win(16, "7d"), "stale": stale}
        render.usage(dr, 10, 5, 322, 100, rows, codex, None, None, rows)
        return [c.kwargs["fill"] for c in dr.text.call_args_list if c.args[1].endswith("%")]
    hot, warm, cool = render.HOT, render.WARM, render.COOL
    assert colors(False) == [hot, warm, hot, cool, hot, warm]
    old = colors(True)
    assert old == [render.usage_color(p, True) for p in (100, 75, 100, 16, 100, 75)]
    assert len(set(old)) == 3 and not set(old) & {render.DIM, hot, warm, cool}
    assert set(colors(True, "2020-01-01T00:00:00Z")) == {render.DIM}      # that window is over, so the number means nothing


def test_afterburner_parse():
    hdr = struct.pack("<IIIII", 0x4D41484D, 0x20000, 32, 3, 1324) + b"\0" * 12
    def entry(name, val, units):
        e = bytearray(1324)
        e[0:len(name)] = name.encode()
        e[260:260 + len(units)] = units.encode()
        struct.pack_into("<f", e, 1300, val)
        return bytes(e)
    buf = hdr + entry("CPU temperature", 63.4, "C") + entry("CPU power", 73.2, "W") + entry("GPU1 usage", 12, "%")
    v = sources.parse_mahm(buf)
    assert round(v["CPU temperature"], 1) == 63.4 and round(v["CPU power"], 1) == 73.2 and v["GPU1 usage"] == 12
