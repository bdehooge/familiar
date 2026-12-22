"""Several Claude accounts and window scaling: python -m pytest tests"""
import json, os, time
import pytest
from PIL import Image
from familiar import render, sources


def login(folder, expires_in):
    folder.mkdir()
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": "x", "expiresAt": (time.time() + expires_in) * 1000}}))
    return str(folder)


def test_accounts_default_and_configured():
    assert [a["label"] for a in sources.claude_accounts({})] == ["CLAUDE"]
    got = sources.claude_accounts({"claude_accounts": [{"label": "school", "dir": "~/.claude-school", "renew": True}]})
    assert got == [{"label": "SCHOOL", "dir": os.path.join(sources.HOME, ".claude-school"), "renew": True}]


def test_login_problems_are_named(tmp_path):
    with pytest.raises(sources.LoginError, match="not signed in"):
        sources.claude_usage(str(tmp_path / "none"))
    with pytest.raises(sources.LoginError, match="expired"):
        sources.claude_usage(login(tmp_path / "old", -10))


def test_renew_never_passes_api_keys(tmp_path, monkeypatch):
    folder, seen = login(tmp_path / "old", -10), []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "elsewhere")
    monkeypatch.setattr(sources.shutil, "which", lambda n: "claude")
    monkeypatch.setattr(sources.subprocess, "run", lambda cmd, env, **k: seen.append(env))
    sources.renew_claude(folder)
    assert len(seen) == 2 and all("ANTHROPIC_API_KEY" not in e and e["CLAUDE_CONFIG_DIR"] == folder for e in seen)


def test_each_account_adds_a_row_and_scale_sizes_the_window():
    assert render.footer_h(True, 2) - render.footer_h(True) == render.ROW_H
    rows = [{"label": "PERSONAL", "note": "not signed in"}, {"label": "SCHOOL", "five": {"pct": 62}, "week": {"pct": 4}}]
    for k in (0.5, 1.0, 1.5, 3.0):
        img = render.compose(Image.new("RGBA", (50, 50)), 0, "Hello there", {"claude": rows, "tokens": 5000}, 485, k)
        assert img.size == (round(render.CW * k), round(485 * k))


def test_resize_keeps_feet_and_stays_on_screen():
    app = pytest.importorskip("familiar.app") if os.name == "nt" else pytest.skip("Windows only")
    work = (0, 0, 1920, 1040)
    assert app.resized_pos(800, 300, (330, 470), (660, 740), work) == (635, 30)
    assert app.resized_pos(1580, 100, (330, 470), (660, 940), work) == (1260, 0)
    assert app.clamp_size("junk") == 1.0 and app.clamp_size(9) == app.SIZE_MAX
