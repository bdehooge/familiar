"""Installer: python -m pytest tests"""
import json
import pytest

from familiar import install


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "SETTINGS", str(tmp_path / "claude" / "settings.json"))
    return tmp_path


def test_settings_file_is_standalone_and_leaves_settings_json_alone(home, capsys):
    real = home / "claude" / "settings.json"
    real.parent.mkdir()
    real.write_text('{"theme": "dark"}')
    out = home / "sub" / "familiar-hooks.json"
    install.main(["--settings-file", str(out)])
    data = json.loads(out.read_text())
    assert list(data) == ["hooks"] and set(data["hooks"]) == set(install.EVENTS)
    assert data["hooks"]["PreToolUse"][0]["matcher"] == "*"
    assert all(install.MARK in g["hooks"][0]["command"] for gs in data["hooks"].values() for g in gs)
    assert real.read_text() == '{"theme": "dark"}'
    assert [p.name for p in real.parent.iterdir()] == ["settings.json"]      # no backup, nothing created
    assert "claude --settings" in capsys.readouterr().out


def test_settings_file_without_existing_settings_json(home):
    install.main(["--settings-file", str(home / "h.json")])
    assert not (home / "claude").exists()


def test_settings_file_rewrite_ok_but_foreign_file_refused(home):
    out = home / "h.json"
    install.main(["--settings-file", str(out)])
    install.main(["--settings-file", str(out)])
    assert len(json.loads(out.read_text())["hooks"]["Stop"]) == 1            # rewritten, not appended
    out.write_text('{"mine": true}')
    with pytest.raises(SystemExit):
        install.main(["--settings-file", str(out)])
    assert out.read_text() == '{"mine": true}'


@pytest.mark.parametrize("argv", [["--settings-file"], ["--settings-file", "--remove"], ["--settings-file", "x.json", "--remove"]])
def test_settings_file_bad_usage(home, argv):
    with pytest.raises(SystemExit):
        install.main(argv)


def test_default_install_and_remove_still_work(home):
    real = home / "claude" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}))
    install.main([])
    s = json.loads(real.read_text())
    assert len(s["hooks"]["Stop"]) == 2 and set(install.EVENTS) <= set(s["hooks"])
    install.main(["--remove"])
    s = json.loads(real.read_text())
    assert s == {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}
