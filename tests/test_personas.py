"""Switching personas while running: python -m pytest tests"""
import json, os
import pytest
from PIL import Image
from familiar.persona import Persona, find_personas

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = pytest.importorskip("familiar.app") if os.name == "nt" else pytest.skip("Windows only", allow_module_level=True)


def make(root, name, cfg=None, frames=("idle_0", "idle_1")):
    d = root / name
    (d / "frames").mkdir(parents=True)
    (d / "persona.json").write_text(cfg if cfg is not None else json.dumps({"name": name.title(), "greeting": "Hi from " + name}))
    for f in frames:
        Image.new("RGBA", (20, 30), (255, 0, 0, 255)).save(d / "frames" / (f + ".png"))
    return str(d)


def pet(tmp_path, monkeypatch, folder):
    monkeypatch.setattr(app, "CFG", str(tmp_path / "config.json"))
    monkeypatch.setattr(app, "log", lambda m: None)
    me = app.Familiar.__new__(app.Familiar)
    me.p = Persona(folder)
    me.sprites, me.scaled, me.mood, me.mood_t0, me.last_key = app.load_sprites(me.p), {"old": 1}, "work", 0, "k"
    me.x, me.y, me.size, me.dpi, me.show_stats, me.hardware, me.dismissed, me.cfg_warned = 1, 2, 1.0, 1.0, True, "auto", "", False
    me.said = []
    me.say = lambda text, secs=7: me.said.append(text)
    return me


def test_find_personas_skips_broken_ones_and_duplicates(tmp_path):
    make(tmp_path, "zoe")
    make(tmp_path, "bob")
    make(tmp_path, "bad", cfg="{oops")
    make(tmp_path, "list", cfg="[]")
    make(tmp_path, "empty", frames=())
    assert [n for n, _ in find_personas([str(tmp_path), str(tmp_path), str(tmp_path / "missing")])] == ["Bob", "Zoe"]


def test_included_personas_have_different_names():
    names = [n for n, _ in find_personas([os.path.join(ROOT, "personas")])]
    assert {"Orion", "Ducky"} <= set(names) and len(names) == len(set(names))


def test_frame_order_sets_the_pace(tmp_path, monkeypatch):
    cfg = {"name": "A", "frame_sec": {"idle": 0.1}, "frame_order": {"idle": [0, 0, 1, 9], "work": [], "wait": ["x"], "sad": 3}}
    me = pet(tmp_path, monkeypatch, make(tmp_path, "a", cfg=json.dumps(cfg)))
    assert me.p.frame_order == {"idle": [0, 0, 1, 9]}
    me.mood, clock = "idle", [100.0]
    me.mood_t0 = 100.0
    monkeypatch.setattr(app.time, "time", lambda: clock[0])
    seen = []
    for i in range(5):
        clock[0] = 100.05 + i / 10
        seen.append(me.frame())
    assert seen == [0, 0, 1, 0, 0]      # 9 does not exist, so it shows the base pose


def test_switch_is_immediate_and_remembered(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text('{"persona": "old", "claude_accounts": [{"dir": "x"}]}')
    me = pet(tmp_path, monkeypatch, make(tmp_path, "a"))
    new = make(tmp_path, "b")
    assert me.switch_persona(new) is True
    assert me.p.name == "B" and me.mood == "idle" and me.scaled == {} and me.said == ["Hi from b"]
    assert me.sprite().size == (10, 15)
    saved = json.loads((tmp_path / "config.json").read_text())
    assert os.path.samefile(saved["persona"], new) and saved["claude_accounts"] == [{"dir": "x"}]


def test_broken_persona_leaves_the_current_one(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text('{"persona": "old"}')
    me = pet(tmp_path, monkeypatch, make(tmp_path, "a"))
    broken = make(tmp_path, "b")
    with open(os.path.join(broken, "frames", "idle_0.png"), "wb") as f:
        f.write(b"not a picture")
    for folder in (broken, make(tmp_path, "c", frames=()), str(tmp_path / "gone")):
        assert me.switch_persona(folder) is False
    assert me.p.name == "A" and json.loads((tmp_path / "config.json").read_text()) == {"persona": "old"}
