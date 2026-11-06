"""Runtime persona switching (no window needed): python -m pytest tests"""
import json
import pytest
from PIL import Image

from familiar import app
from familiar.persona import MOODS
from test_pack import make_pack  # noqa: F401  (fixture helper)


@pytest.fixture
def fam(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "CFG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(app, "CFG", str(tmp_path / "cfg" / "config.json"))
    monkeypatch.setenv("FAMILIAR_PERSONAS_DIR", str(tmp_path / "personas"))
    f = app.Familiar.__new__(app.Familiar)          # skip window/poller setup
    f.said = []
    f.say = lambda text, secs=5: f.said.append(text)
    first = app.Persona(str(make_pack(tmp_path / "a", meta={"name": "A"})))
    f.p, f.mood, f.mood_t0 = first, "think", 0
    f.sprites = f.load_sprites(first)
    return f


def test_switch_replaces_sprites_and_saves(fam, tmp_path):
    b = make_pack(tmp_path / "b", size=(20, 30), meta={"name": "B", "scale": 1})
    assert fam.switch_persona(str(b)) is True
    assert fam.p.name == "B" and set(fam.sprites) == set(MOODS)
    assert fam.sprites["idle"][0].size == (20, 30)
    assert json.load(open(app.CFG))["persona"] == fam.p.folder
    assert fam.said[-1].startswith("B is here")


def test_switch_failure_keeps_current(fam, tmp_path):
    before = (fam.p, fam.sprites)
    assert fam.switch_persona(str(tmp_path / "missing")) is False
    only_sad = make_pack(tmp_path / "c", moods=["sad"])      # no idle frames
    assert fam.switch_persona(str(only_sad)) is False
    assert (fam.p, fam.sprites) == before and fam.p.name == "A"


def test_switch_resets_mood_the_new_persona_lacks(fam, tmp_path):
    fam.mood = "gpu"
    d = make_pack(tmp_path / "d", moods=["idle"], meta={"name": "D"})
    assert fam.switch_persona(str(d)) and fam.mood == "idle"
