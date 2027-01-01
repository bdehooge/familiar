"""python -m familiar.doctor: checks an install without changing it."""
import json, os, sys
import pytest
from familiar import doctor, files, hook, install


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "SESSIONS", str(tmp_path / ".familiar" / "sessions"))
    monkeypatch.setattr(sys, "argv", ["install"])
    return tmp_path


def levels(results, word):
    return [level for level, text in results if word in text]


def test_fresh_machine_says_to_install(home):
    results = doctor.checks()
    assert levels(results, "settings.json") == [doctor.FAIL]
    assert any("python -m familiar.install" in t for _, t in results)
    assert levels(results, "no hook events") == [doctor.WARN]
    assert levels(results, "persona") == [doctor.OK]      # the bundled default is complete


def test_installed_hooks_run_and_nothing_is_written(home, capsys):
    install.main()
    settings = home / ".claude" / "settings.json"
    os.utime(settings, (1000, 1000))
    results = doctor.checks()
    assert [l for l, t in results if ".claude" in t] == [doctor.OK]
    assert "the hook runs" in next(t for _, t in results if ".claude" in t)
    assert settings.stat().st_mtime == 1000 and not (home / ".familiar" / "sessions").exists()
    with pytest.raises(SystemExit) as done:
        doctor.main()
    assert done.value.code == 0 and "Everything needed is in place." in capsys.readouterr().out


def test_moved_python_or_missing_event_is_a_problem(home, monkeypatch):
    install.main()
    p = home / ".claude" / "settings.json"
    data = files.read_json(str(p))
    for groups in data["hooks"].values():
        groups[0]["hooks"][0]["command"] = str(home / "gone" / "python.exe")
    del data["hooks"]["Interrupt"]
    files.write_json(str(p), data)
    text = [t for l, t in doctor.checks() if l == doctor.FAIL]
    assert any("no hook for Interrupt" in t for t in text)
    assert any("can't start" in t and "doesn't exist" in t for t in text)
    with pytest.raises(SystemExit) as done:
        doctor.main()
    assert done.value.code == 1


def test_config_mistake_is_reported_not_raised(home):
    (home / ".familiar").mkdir()
    (home / ".familiar" / "config.json").write_text('{"persona": "C:\\nope"')
    results = doctor.checks()
    assert levels(results, "config.json has a mistake") == [doctor.FAIL]
    assert levels(results, "settings.json") == [doctor.FAIL]      # still checks the normal Claude Code folder


def test_bad_persona_and_missing_account_folder(home):
    files.write_json(install.CONFIG, {"persona": str(home / "nobody"), "claude_accounts": [{"label": "Work", "dir": str(home / "w")}]})
    results = doctor.checks()
    assert levels(results, "can't load the persona") == [doctor.FAIL]
    assert levels(results, "'Work'") == [doctor.WARN]


def test_codex_hooks_are_probed(home, monkeypatch):
    codex = home / "codex"
    codex.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex))
    install.main()
    results = doctor.checks()
    assert [l for l, t in results if t.startswith("Codex ")] == [doctor.OK]
    assert any("/hooks" in t for _, t in results)
    files.write_json(install.CONFIG, {"codex": False})
    assert not any(t.startswith("Codex ") for _, t in doctor.checks())


def test_last_event_age(home):
    os.makedirs(hook.SESSIONS)
    p = os.path.join(hook.SESSIONS, "a.json")
    with open(p, "w") as f:
        json.dump({"state": "idle"}, f)
    os.utime(p, (1000, 1000))
    assert doctor.activity(now=1000 + 5 * 60) == [(doctor.OK, "last hook event 5 min ago")]
    assert doctor.activity(now=1000 + 5 * 3600)[0][1] == "last hook event 5 h ago"
