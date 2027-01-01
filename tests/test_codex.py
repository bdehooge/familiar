import datetime, json, os, sys
from unittest.mock import Mock
import pytest
from familiar import files, hook, install, render, sources


def test_codex_install_and_trust(tmp_path, monkeypatch, capsys):
    home = tmp_path / "custom"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(sys, "argv", ["install"])
    exe = r"C:\Program Files\Python313\pythonw.exe"
    script = r"C:\my project\familiar\hook.py"
    monkeypatch.setattr(install, "python", lambda: exe)
    monkeypatch.setattr(install, "HOOK", script)
    old = {"type": "command", "command": '"%s" -m familiar.hook' % exe}
    other = {"type": "command", "command": "echo python -m familiar.hook"}
    p = home / "hooks.json"
    files.write_json(str(p), {"hooks": {"Stop": [{"hooks": [old, other]}]}, "keep": 1})
    before = p.read_bytes()
    install.main()
    assert "type /hooks" in capsys.readouterr().out
    assert next(home.glob("hooks.json.bak-*")).read_bytes() == before
    data = files.read_json(p)
    groups = data["hooks"]
    assert set(groups) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "Interrupt", "SessionEnd"}
    for ev, entries in groups.items():
        h = {"type": "command", "command": '& "%s" -I "%s"' % (exe, script), "timeout": 3 if ev in ("Interrupt", "SessionEnd") else 5}
        if ev in ("PreToolUse", "PostToolUse"):
            h["async"] = True
            assert entries[-1]["matcher"] == "*"
        assert entries[-1]["hooks"] == [h] and install.ours(h)
    assert groups["Stop"][0] == {"hooks": [other]}
    groups["Stop"].append({"hooks": [other]})
    p.write_text(json.dumps(data))
    os.utime(p, (1000, 1000))
    install.main()
    assert p.stat().st_mtime == 1000 and str(home) not in capsys.readouterr().out
    files.write_json(install.CONFIG, {"codex": False})
    sys.argv.append("--remove")
    install.main()
    assert files.read_json(p) == {"keep": 1, "hooks": {"Stop": [{"hooks": [other]}] * 2}}
    assert "type /hooks" not in capsys.readouterr().out      # a POSIX path can contain "/hooks.json"


def test_codex_scope(tmp_path, monkeypatch):
    p = tmp_path / ".codex" / "hooks.json"
    monkeypatch.setattr(sys, "argv", ["install"])
    install.main()
    assert not p.parent.exists()
    p.parent.mkdir()
    files.write_json(install.CONFIG, {"codex": False})
    install.main()
    assert not p.exists()
    files.write_json(install.CONFIG, {})
    monkeypatch.setattr(sys, "argv", ["install", "--dir", str(tmp_path)])
    install.main()
    assert not p.exists() and (tmp_path / "settings.json").exists()
    monkeypatch.setattr(sys, "argv", ["install"])
    install.main()
    assert p.exists()


def test_unrelated_commands():
    assert not install.ours({"command": "echo", "args": ["-I", "C:/familiar/hook.py"]})
    for cmd in ("echo python -m familiar.hook", "mypython -m familiar.hook", 'python -m familiar.hook.extra',
                '& "python.exe" -I "C:/unfamiliar/hook.py"', '& "python.exe" -I "C:/familiar/hook.py" extra'):
        assert not install.ours({"command": cmd})


def test_codex_concurrent_edit(tmp_path, monkeypatch):
    p = tmp_path / "hooks.json"
    p.write_text("{}")
    copy = install.shutil.copy2

    def edit(src, dest):
        copy(src, dest)
        p.write_text('{"keep": true}')
    monkeypatch.setattr(install.shutil, "copy2", edit)
    with pytest.raises(ValueError, match="changed"):
        install.update(str(tmp_path), codex=True)
    assert files.read_json(p) == {"keep": True}


def test_permission():
    h = {"tool_use_id": "a", "tool_name": "Bash"}
    s = hook.step({}, "PermissionRequest", h, 1)
    assert s["state"] == "waiting"
    assert hook.step(s, "PostToolUse", {"tool_use_id": "b"}, 2) is None
    assert hook.step(s, "PostToolUse", h, 3)["state"] == "working"
    denied = hook.step(s, "PreToolUse", {"tool_use_id": "c", "tool_name": "Bash"}, 3)
    assert denied["state"] == "working" and "wait_id" not in denied


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_patch_is_edit():
    from familiar import app
    assert "apply_patch" in dict(app.TOOL_KINDS)["edit"]


def rollout(home, days, name):
    day = datetime.date.today() - datetime.timedelta(days=days)
    d = home / "sessions" / day.strftime("%Y/%m/%d")
    d.mkdir(parents=True, exist_ok=True)
    return d / ("rollout-" + name + ".jsonl")


def event(total, last, seconds=0):
    local = datetime.datetime.now().replace(microsecond=0) + datetime.timedelta(seconds=seconds - 3600)
    ts = local.astimezone(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    info = {"total_token_usage": {"total_tokens": total}, "last_token_usage": {"total_tokens": last, "cached_input_tokens": 4}}
    return json.dumps({"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": info}}) + "\n"


def test_rollouts_incremental(tmp_path, monkeypatch):
    home = tmp_path / "custom"
    monkeypatch.setenv("CODEX_HOME", str(home))
    p = rollout(home, 1, "main")
    p.write_text(event(100, 100, -sources.DAY) + 'broken "token_count"\n{"type":"event_msg","payload":{"type":"token_count","info":null}}\n')
    os.utime(p, (1000, 1000))
    assert sources.tokens_today([]) == 0
    shared = event(150, 10, 2)
    with p.open("a") as f:
        f.write(event(100, 100) + shared + event(150, 10, 3) + event(170, 20, 4).rstrip())
    os.utime(p, (1000, 1000))
    fork = rollout(home, 0, "fork")
    fork.write_text(shared + event(180, 30, 4))
    os.utime(fork, (1000, 1000))
    assert sources.tokens_today([]) == 40
    with p.open("a") as f:
        f.write("\n")
    assert sources.tokens_today([]) == 60
    p.write_text(event(6, 6, 6))
    assert sources.tokens_today([]) == 66


def test_combined_tokens(tmp_path, monkeypatch):
    d = tmp_path / "projects"
    d.mkdir()
    (d / "c.jsonl").write_text(json.dumps({"timestamp": datetime.datetime.now().isoformat(), "message": {"usage": {"input_tokens": 7}}}) + "\n")
    count = lambda **kw: sources.tokens_today([str(tmp_path)], **kw)
    assert count() == 7
    rollout(tmp_path / ".codex", 8, "resumed").write_text(event(90, 9))
    assert count() == 16 and count(codex=False) == 7
    rollout(tmp_path / ".codex-coding-agent", 0, "worker").write_text(event(120, 12, 5))
    assert count() == 28 and count(codex=False) == 7
    with monkeypatch.context() as m:
        m.setattr(sources, "_claude_tokens", Mock(side_effect=OSError))
        assert count() == 21
    monkeypatch.setattr(sources, "_codex_tokens", Mock(side_effect=OSError))
    assert count() == 7


def test_today_label():
    dr = Mock()
    render.usage(dr, 0, 0, 300, 72, None, None, 12300000, None)
    assert [c.args[1] for c in dr.text.call_args_list[-2:]] == ["Tokens:", "12.3M last 24H"]
