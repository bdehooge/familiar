"""Tray icon: struct layout, icon from the persona's art, and the menu's commands."""
import ctypes, os, types
import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows only")
if os.name == "nt":
    from PIL import Image
    from familiar import app, tray
    from familiar.persona import Persona, default_persona


def test_notifyicondata_matches_the_windows_layout():
    assert ctypes.sizeof(tray.NOTIFYICONDATAW) == (976 if ctypes.sizeof(ctypes.c_void_p) == 8 else 956)


def test_icon_from_persona_art():
    frame = Persona(default_persona()).frames("idle")[0]
    with Image.open(frame) as im:
        data = tray.square(im)
        icon = tray.make_icon(im)
    assert len(data) == 32 * 32 * 4 and any(data[3::4])      # some pixels are opaque
    assert icon and tray.user32.DestroyIcon(icon)


def test_tray_toggles_hiding_and_resets(monkeypatch):
    me = app.Familiar.__new__(app.Familiar)
    now = [1000.0]
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: now[0]))
    me.hidden_until, said, reset = 0.0, [], []
    me.say = lambda text, secs=7: said.append(text)
    me.reset_position = lambda: reset.append(1)
    me.tray_command(1)
    assert me.hidden_until == 1000 + 3600
    me.tray_command(1)
    assert me.hidden_until == 0 and said == ["I'm back."]
    me.tray_command(2)
    assert reset == [1]


def test_start_with_windows_round_trip(monkeypatch):
    from familiar import startup
    monkeypatch.setattr(startup, "RUN_KEY", r"Software\FamiliarTest\Run")
    startup.set_enabled(False)
    assert startup.enabled() is False
    assert startup.set_enabled(True) is True and startup.command().endswith('" -m familiar')
    assert startup.set_enabled(False) is False and startup.set_enabled(False) is False


def test_tray_toggles_start_with_windows(monkeypatch):
    me = app.Familiar.__new__(app.Familiar)
    state, said = [False], []
    monkeypatch.setattr(app.startup, "enabled", lambda: state[0])
    monkeypatch.setattr(app.startup, "set_enabled", lambda on: state.__setitem__(0, on) or on)
    me.say = lambda text, secs=7: said.append(text)
    me.tray_command(3)
    me.tray_command(3)
    assert state == [False] and said == ["I'll start with Windows.", "I won't start with Windows."]
