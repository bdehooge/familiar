"""Pack preview GIF: python -m pytest tests"""
import os, sys

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import preview  # noqa: E402
from familiar import pack  # noqa: E402
from test_pack import make_pack  # noqa: E402


def test_preview_is_a_looping_grid_gif_and_passes_pack_validation(tmp_path):
    d = make_pack(tmp_path / "p", n=4, size=(30, 40))
    out = tmp_path / "x.gif"
    preview.main([str(d), "-o", str(out), "--cell", "60", "--seconds", "1", "--fps", "8"])
    im = Image.open(out)
    assert im.format == "GIF" and im.size == (180, 180) and im.n_frames >= 2 and im.info["loop"] == 0
    preview.main([str(d), "--cell", "40", "--seconds", "0.5"])         # default location: <pack>/preview.gif
    assert (d / "preview.gif").is_file()
    assert pack.validate(str(d))[0] == []


def test_pick_matches_app_timing():
    fr = ["base", "a", "b"]
    assert preview.pick(fr, 0.25, 0.1) == "base"
    assert [preview.pick(fr, 0.25, t) for t in (0.25, 0.5, 0.75)] == ["a", "b", "a"]


def test_missing_moods_still_render(tmp_path):
    d = make_pack(tmp_path / "p", moods=["idle"])
    preview.render_preview(str(d), str(tmp_path / "o.gif"), cell=50, seconds=0.3, fps=10)
    assert Image.open(tmp_path / "o.gif").size == (150, 150)
