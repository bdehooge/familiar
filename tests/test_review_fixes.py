"""One test per problem found in docs/REVIEW-2026-12-22.md: python -m pytest tests"""
import json, os, subprocess, sys, time, types
import numpy as np
import pytest
from PIL import Image, ImageDraw
import frames, generate
from familiar import files, hook, install, render, sources
from familiar.persona import MOODS, Persona
from familiar.plugins.alert_file import Plugin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KINDS = [("shell", ("Bash",)), ("read", ("Read",))]
app = pytest.importorskip("familiar.app") if os.name == "nt" else None
windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


# ---- start and config
@windows
def test_default_persona_is_complete():
    p = Persona(app.default_persona())
    assert all(len(p.frames(m)) > 1 for m in MOODS)


@pytest.mark.parametrize("name", ["orion9", "ducky"])
def test_included_personas_have_every_mood(name):
    p = Persona(os.path.join(ROOT, "personas", name))
    for m in MOODS:
        assert len(p.frames(m)) > 1 and all(Image.open(f).mode in ("RGBA", "P") for f in p.frames(m)), m


def test_config_reads_bom_and_reports_mistakes(tmp_path):
    p = tmp_path / "c.json"
    assert files.read_json(str(p)) == {}
    p.write_bytes(b'\xef\xbb\xbf{"persona": "x"}')
    assert files.read_json(str(p)) == {"persona": "x"}
    for bad in (b'{"persona": "x",}', b'{"persona": "C:\\Users"}', b"[]"):
        p.write_bytes(bad)
        with pytest.raises(ValueError):
            files.read_json(str(p))


@windows
def test_save_never_overwrites_a_config_it_cannot_read(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    monkeypatch.setattr(app, "CFG", str(p))
    monkeypatch.setattr(app, "log", lambda m: None)
    said = []
    me = types.SimpleNamespace(cfg_warned=False, x=1, y=2, size=1.0, show_stats=True, hardware="auto", dismissed="", say=lambda *a: said.append(a))
    p.write_text('{"persona": "mine",}')
    app.Familiar.save(me)
    app.Familiar.save(me)
    assert p.read_text() == '{"persona": "mine",}' and len(said) == 1
    p.write_text('{"persona": "mine"}')
    app.Familiar.save(me)
    assert json.loads(p.read_text())["persona"] == "mine" and json.loads(p.read_text())["x"] == 1


def test_failed_write_keeps_the_original(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{}")
    with pytest.raises(TypeError):
        files.write_json(str(p), {"a": object()})
    assert p.read_text() == "{}" and os.listdir(tmp_path) == ["c.json"]


@windows
def test_startup_problems_show_a_message(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(app, "fatal", shown.append)
    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app.kernel32, "CreateMutexW", lambda *a: 1)
    monkeypatch.setattr(app.ctypes, "get_last_error", lambda: 0)
    monkeypatch.setattr(app, "CFG", str(tmp_path / "config.json"))
    for argv in (["--persona"], ["--persona", str(tmp_path / "nope")]):
        monkeypatch.setattr(sys, "argv", ["familiar"] + argv)
        app.main()
    (tmp_path / "config.json").write_text("{oops")
    app.main()
    assert len(shown) == 3


def test_bad_frame_times_fall_back(tmp_path):
    (tmp_path / "persona.json").write_text('{"frame_sec": {"idle": 0, "work": "x", "think": 0.1}, "scale": -1}')
    p = Persona(str(tmp_path))
    assert p.frame_sec == {"idle": 0.25, "work": 0.25, "think": 0.1} and p.scale == 0.5


# ---- installing the hook
def test_install_keeps_other_hooks_and_undoes_itself(tmp_path):
    p = tmp_path / "settings.json"
    old = '"C:\\Program Files\\Python313\\pythonw.exe" -m familiar.hook'
    mine = {"type": "http", "url": "x", "command": None}
    other = {"type": "command", "command": "python -m unfamiliar.hook"}
    before = {"theme": "dark", "hooks": {"Stop": [{"hooks": [mine, other]}], "PreCompact": [{"hooks": []}]}}
    with_old = json.loads(json.dumps(before))
    with_old["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": old, "timeout": 5}]})
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps(with_old).encode())
    install.update(str(tmp_path))
    install.update(str(tmp_path))      # twice: still one entry per event
    s = json.loads(p.read_text())
    for ev in install.EVENTS:
        assert sum(install.ours(h) for g in s["hooks"][ev] for h in g["hooks"]) == 1
    install.update(str(tmp_path), remove=True)
    assert json.loads(p.read_text()) == before


def test_install_leaves_broken_settings_alone(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text("{broken")
    monkeypatch.setattr(sys, "argv", ["install", "--dir", str(tmp_path)])
    with pytest.raises(SystemExit):
        install.main()
    assert (tmp_path / "settings.json").read_text() == "{broken" and len(os.listdir(tmp_path)) == 1


def test_install_covers_every_account(tmp_path, monkeypatch):
    for d in (".claude", ".claude-work"):
        (tmp_path / d).mkdir()
    (tmp_path / "config.json").write_text(json.dumps({"claude_accounts": [{"dir": str(tmp_path / ".claude-work")}, {"dir": str(tmp_path / "gone")}]}))
    monkeypatch.setattr(install, "HOME", str(tmp_path))
    monkeypatch.setattr(install, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert [os.path.basename(d) for d in install.folders([])] == [".claude", ".claude-work"]


# ---- the hook itself, run the way Claude Code runs it
def fire(home, events, cwd=None, args=()):
    h = install.entry("PreToolUse")["hooks"][0]
    assert h["command"] == install.python() and h["args"] == ["-I", install.HOOK]
    assert h["async"] and h["onFailure"] == "continue"
    env = dict(os.environ, USERPROFILE=str(home), HOME=str(home))
    ps = []
    for e in events:
        p = subprocess.Popen([h["command"], *h["args"], *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=str(cwd or home), env=env)
        p.stdin.write(json.dumps(e, ensure_ascii=False).encode("utf-8"))
        p.stdin.close()
        ps.append(p)
    out = [p.stdout.read() for p in ps]
    assert [p.wait() for p in ps] == [0] * len(ps) and not any(out)


def states(home):
    d = home / ".familiar" / "sessions"
    assert all(n.endswith(".json") for n in os.listdir(d)), os.listdir(d)      # no leftovers
    return [json.loads((d / n).read_text()) for n in os.listdir(d)]


def test_hook_ignores_files_in_the_project(tmp_path):
    proj = tmp_path / "proj"
    (proj / "familiar").mkdir(parents=True)
    for f in ("familiar/__init__.py", "familiar/hook.py", "json.py", "hashlib.py"):
        (proj / f).write_text("print('project code ran')")
    fire(tmp_path, [{"hook_event_name": "UserPromptSubmit", "session_id": "a", "prompt": "caf\u00e9 \u201d"}], proj)
    assert states(tmp_path)[0]["state"] == "working"


def test_explicit_antigravity_hook(tmp_path):
    event = dict(hook_event_name="PreToolUse", session_id="same", tool_name="run_command",
                 prompt="secret", tool_input={"command": "secret"})
    fire(tmp_path, [dict(event, tool_name="Bash")])
    fire(tmp_path, [event, dict(event, hook_event_name="Unknown", session_id="other"),
                    dict(event, session_id="")], args=["--antigravity"])
    assert sorted(s["tool"] for s in states(tmp_path)) == ["Bash", "run_command"]
    assert "secret" not in str(states(tmp_path))
    fire(tmp_path, [dict(event, hook_event_name="Stop")], args=["--antigravity"])
    assert sorted(s["state"] for s in states(tmp_path)) == ["idle", "working"]


def test_simultaneous_hooks_lose_nothing(tmp_path):
    fire(tmp_path, [{"hook_event_name": "PreToolUse", "session_id": str(i), "tool_name": "Bash"} for i in range(16)])
    assert len(states(tmp_path)) == 16


def test_hook_survives_a_reader(tmp_path):
    fire(tmp_path, [{"hook_event_name": "PreToolUse", "session_id": "a", "tool_name": "Bash"}])
    d = tmp_path / ".familiar" / "sessions"
    import threading
    f = open(d / os.listdir(d)[0])
    threading.Timer(0.6, f.close).start()
    fire(tmp_path, [{"hook_event_name": "Stop", "session_id": "a"}])
    assert states(tmp_path)[0]["event"] == "Stop"


def run_steps(*evs):
    s = {}
    for i, (ev, h) in enumerate(evs):
        s = hook.step(s, ev, h, i + 1) or s
    return s


def test_state_after_approval_interrupt_and_errors():
    ask = ("Notification", {"notification_type": "permission_prompt"})
    bash = ("PreToolUse", {"tool_name": "Bash", "tool_use_id": "1"})
    assert run_steps(bash, ask)["state"] == "waiting"
    assert run_steps(bash, ask, ("PostToolUse", {"tool_name": "Bash", "tool_use_id": "1"}))["state"] == "working"
    for ev in ("Interrupt", "StopFailure", "Stop", "SessionEnd"):
        assert run_steps(bash, (ev, {}))["state"] == "idle"
    q = ("PreToolUse", {"tool_name": "AskUserQuestion", "tool_use_id": "q"})
    other = ("PostToolUse", {"tool_name": "Read", "tool_use_id": "2"})
    assert run_steps(q, other)["state"] == "waiting"
    assert run_steps(q, other, ("PostToolUse", {"tool_name": "AskUserQuestion", "tool_use_id": "q"}))["state"] == "working"


def test_a_finish_is_remembered_after_the_session_closes():
    s = run_steps(("UserPromptSubmit", {}), ("Stop", {}), ("SessionEnd", {}))
    assert s["event"] == "SessionEnd" and s["stopped"] == 2


def test_late_and_background_events_do_not_wake_a_finished_turn():
    stop = {"state": "idle", "ts": 100}
    assert hook.step(stop, "PostToolUse", {"tool_name": "Bash"}, 90) is None
    assert hook.step(stop, "PreToolUse", {"tool_name": "Bash", "agent_id": "x"}, 110) is None
    assert hook.step(stop, "UserPromptSubmit", {}, 110)["state"] == "working"


# ---- reading the state
def put(folder, name, **s):
    (folder / (name + ".json")).write_text(json.dumps(dict({"tool": "", "event": "", "ts": time.time() * 1000}, **s)))


def test_waiting_session_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "CC_SESSIONS", str(tmp_path))
    put(tmp_path, "a", state="waiting", ts=time.time() * 1000 - 5000)
    put(tmp_path, "b", state="working", tool="Bash")
    assert sources.claude_code(KINDS)["kind"] == "wait"
    put(tmp_path, "a", state="idle", event="SessionEnd", stopped=time.time() * 1000)
    got = sources.claude_code(KINDS)
    assert got["kind"] == "shell" and time.time() - got["stopped"] < 5
    put(tmp_path, "b", state="working", ts=time.time() * 1000 - 3600e3)
    (tmp_path / "c.json").write_text("half a fi")
    assert sources.claude_code(KINDS)["kind"] is None


class Pet:
    """think() without a window."""
    def __init__(self, monkeypatch, alerts=()):
        self.now, self.said = 1000.0, []
        me = self.me = app.Familiar.__new__(app.Familiar)
        me.poller = types.SimpleNamespace(data={"alerts": list(alerts) if alerts is not None else None, "claude": []})
        me.p = types.SimpleNamespace(phrases={"think": ["Hm"], "wait": ["Waiting"]}, done=["Done!"], late=[], quips=[])
        me.sprites, me.mood, me.mood_t0, me.dismissed = {"idle": 1, "happy": 1, "think": 1}, "idle", 0, ""
        me.bubble, me.bubble_until, me.react_until, me.hidden_until, me.shown = "", 0, 0, 0, False
        me.prev = {"alert": "", "hot": False}
        me.cc = {"working": False, "kind": "think", "since": 0.0, "next_say": 0.0}
        me.sessions = {"kind": None, "waiting": 0, "stopped": 0.0}
        me.next_quip = me.next_late = 9e9
        me.save, me.settle, me.set_visible, me.fullscreen_here = (lambda *a: None), (lambda: None), (lambda v: None), (lambda: False)
        me.say = lambda text, secs=7: self.said.append(text)
        monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: self.now))
        monkeypatch.setattr(app.sources, "claude_code", lambda *a: pytest.fail("hook I/O on UI thread"))
        monkeypatch.setattr(app.sources, "openclaw_activity", lambda: pytest.fail("SQLite on UI thread"))
        monkeypatch.setattr(app.w32, "idle_s", lambda: 100)

    def tick(self, state=None, secs=1):
        self.now += secs
        self.me.poller.data["activity"] = state
        self.me.think()
        return self.me.mood


@windows
def test_only_a_real_finish_is_celebrated(monkeypatch):
    busy, quiet = {"kind": "think", "waiting": 0, "stopped": 0}, {"kind": None, "waiting": 0, "stopped": 0}
    p = Pet(monkeypatch)
    p.tick(busy)
    assert p.tick(None, 60) == "think"      # state unreadable for a moment
    assert p.tick(quiet) == "idle" and "Done!" not in p.said      # Esc, error or timeout
    p.tick(busy)
    assert p.tick(dict(quiet, stopped=p.now + 60), 60) == "happy" and "Done!" in p.said
    p.tick(dict(busy, kind="wait", waiting=2), 100)
    assert any(s.startswith("2 sessions") for s in p.said)


@windows
def test_a_stop_while_busy_is_not_replayed(monkeypatch):
    p = Pet(monkeypatch)
    busy = {"kind": "think", "waiting": 0, "stopped": 0}
    p.tick(busy)
    other = dict(busy, stopped=p.now + 30)
    assert p.tick(other, 30) == "think"
    assert p.tick(dict(other, kind=None)) == "idle" and "Done!" not in p.said


@windows
def test_new_work_cancels_the_done_reaction(monkeypatch):
    p = Pet(monkeypatch)
    p.me.say = types.MethodType(app.Familiar.say, p.me)
    busy = {"kind": "think", "waiting": 0, "stopped": 0}
    p.tick(busy)
    assert p.tick(dict(busy, kind=None, stopped=p.now + 30), 30) == "happy"
    assert p.tick(busy) == "think" and p.me.bubble != "Done!"


# ---- alerts
def alerts(tmp_path, data, **opts):
    (tmp_path / "ALERT.txt").write_bytes(data)
    return Plugin(dict(opts, path=str(tmp_path / "ALERT.txt"))).alerts()


def test_alert_levels_in_any_case(tmp_path):
    for line in (b"[crit] disk: full", b"[Critical] disk: full", b"[CRIT] disk: full"):
        a = alerts(tmp_path, line)[0]
        assert a["alarm"] is True and a["level"] == "CRIT"
    assert alerts(tmp_path, b"[warn] disk: 80%")[0] == {"id": "disk", "text": "disk: 80%", "alarm": False, "level": "WARN"}


def test_alert_file_reads_bom_and_braces(tmp_path):
    assert alerts(tmp_path, b"\xef\xbb\xbf[CRIT] disk: full")[0]["alarm"] is True
    assert alerts(tmp_path, b"[WARN] a{0}: b{x}")[0]["text"] == "a{0}: b{x}"
    assert alerts(tmp_path, b"[WARN] d: 9%", meanings={"d": {"text": "Disk {msg} {free}"}})[0]["text"] == "Disk 9% {free}"


@windows
def test_dismissed_warning_returns_when_critical():
    warn, crit = {"id": "disk", "level": "WARN"}, {"id": "disk", "level": "CRIT", "alarm": True}
    d = ",".join(app.alert_ids([warn]))
    assert app.undismissed([warn], d) == [] and app.undismissed([crit], d) == [crit]
    assert app.undismissed([warn], ",".join(app.alert_ids([crit]))) == []
    loud = {"id": "disk", "level": "WARN", "alarm": True}
    assert app.undismissed([crit], ",".join(app.alert_ids([loud]))) == [crit]


@windows
def test_failing_plugin_is_not_all_clear(monkeypatch):
    logged = []
    monkeypatch.setattr(app, "log", logged.append)
    a = [{"id": "x", "text": "x"}]
    answers = iter([a, OSError("busy"), OSError("busy"), []])

    def poll():
        r = next(answers)
        if isinstance(r, Exception):
            raise r
        return r
    p = app.Poller([types.SimpleNamespace(alerts=poll)], [])
    assert [p.poll_alerts() for _ in range(4)] == [a, a, a, []] and len(logged) == 1


@windows
def test_restart_keeps_a_dismissal(monkeypatch):
    p = Pet(monkeypatch, alerts=None)
    p.me.dismissed = "disk"
    p.tick({"kind": None, "waiting": 0, "stopped": 0})
    assert p.me.dismissed == "disk"
    p.me.poller.data["alerts"] = [{"id": "disk", "text": "x"}]
    p.tick({"kind": None, "waiting": 0, "stopped": 0})
    assert p.said == [] and p.me.dismissed == "disk"
    p.me.poller.data["alerts"] = []
    p.tick({"kind": None, "waiting": 0, "stopped": 0})
    assert p.me.dismissed == ""


# ---- usage and logins
@windows
def test_hanging_renewal_waits_half_an_hour(monkeypatch):
    tried, clock = [], [1e9]
    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sources, "_claude_login", lambda d: {"accessToken": "x", "expiresAt": 1})

    def usage(d, renew):
        tried.append(renew)
        raise subprocess.TimeoutExpired("claude", 120)
    monkeypatch.setattr(sources, "claude_usage", usage)
    p, st = app.Poller([], [{"label": "X", "dir": "x", "renew": True}]), {}
    for _ in range(720):
        p.poll_account(0, st)
        clock[0] += 5
    assert sum(tried) == 2


@windows
def test_usage_survives_a_restart_and_backs_off(monkeypatch):
    asked, clock, answer = [], [1e9], [None]
    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))

    def usage(d, renew):
        asked.append(clock[0])
        if answer[0]:
            raise answer[0]
        return {"five": {"pct": 7}, "week": {"pct": 4}}
    monkeypatch.setattr(sources, "claude_usage", usage)
    new = lambda: app.Poller([], [{"label": "S", "dir": "x", "renew": False}])
    p, st = new(), {}
    p.poll_account(0, st)
    clock[0] += 60
    p, st = new(), {}      # restarted a minute later: numbers are there, nobody asks again
    p.poll_account(0, st)
    row = p.data["claude"][0]
    assert row["five"]["pct"] == 7 and not row["stale"] and len(asked) == 1
    clock[0] += 3600
    answer[0] = sources.urllib.error.HTTPError("u", 429, "limited", {}, None)
    p, st = new(), {}
    assert p.data["claude"][0]["stale"]
    for _ in range(2000):
        p.poll_account(0, st)
        clock[0] += 5
    assert p.data["claude"][0]["week"]["pct"] == 4 and p.data["claude"][0]["stale"]
    assert [round((b - a) / 60) for a, b in zip(asked[1:], asked[2:])] == [20, 40, 60]


@windows
def test_renewal_prompt_uses_no_provider_settings(monkeypatch):
    seen = []
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.invalid")
    monkeypatch.setattr(sources.shutil, "which", lambda n: "claude")
    monkeypatch.setattr(sources, "_claude_login", lambda d: {"accessToken": "x", "expiresAt": 1})

    def run(cmd, env, **k):
        seen.append((cmd, env))
        raise subprocess.TimeoutExpired(cmd, 120)
    monkeypatch.setattr(sources.subprocess, "run", run)
    sources.renew_claude("x")
    assert len(seen) == 2 and not any(k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_")) for _, e in seen for k in e)
    cmd = seen[1][0]
    assert cmd[cmd.index("--setting-sources") + 1] == "" and cmd[cmd.index("--tools") + 1] == ""


@pytest.mark.parametrize("mod", [sources, generate])
def test_logins_do_not_follow_redirects_elsewhere(mod):
    req = sources.urllib.request.Request("https://a.invalid/x", headers={"Authorization": "Bearer t"})
    go = lambda url: mod.SameHostOnly().redirect_request(req, None, 302, "", {}, url)
    assert go("https://a.invalid/y").full_url == "https://a.invalid/y"
    for url in ("https://b.invalid/x", "http://a.invalid/x"):
        with pytest.raises(sources.urllib.error.HTTPError):
            go(url)


@windows
def test_codex_failure_greys_out_and_logs_once(monkeypatch):
    logged, clock = [], [1e9]
    monkeypatch.setattr(app, "log", logged.append)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    p, st = app.Poller([], []), {}
    monkeypatch.setattr(sources, "codex_usage", lambda: {"primary": {"pct": 5, "name": "5h"}})
    p.poll_codex(st)
    assert not p.data["codex"].get("stale")

    def fail():
        raise OSError("offline")
    monkeypatch.setattr(sources, "codex_usage", fail)
    for _ in range(3):
        clock[0] += 400
        p.poll_codex(st)
    assert p.data["codex"]["stale"] and p.data["codex"]["primary"]["pct"] == 5 and len(logged) == 1


def test_tokens_count_each_response_once(tmp_path):
    d = tmp_path / "projects" / "p"
    (d / "s1" / "subagents").mkdir(parents=True)
    now = sources.datetime.datetime.now(sources.datetime.timezone.utc).isoformat()
    line = lambda mid, n, ts=now: json.dumps({"timestamp": ts, "requestId": "r", "message": {"id": mid, "usage": {"input_tokens": n}}}) + "\n"
    f = d / "s1.jsonl"
    f.write_text(line("m", 400) + line("m", 1000) * 2 + line("old", 5000, "2020-01-01T00:00:00Z") + "not json \"usage\"\n")
    (d / "s1" / "subagents" / "a.jsonl").write_text(line("m2", 1000))
    count = lambda: sources.tokens_today((str(tmp_path),))
    assert count() == 2000 and count() == 2000
    with open(f, "a") as h:
        h.write(line("m3", 7)[:-1])
    assert count() == 2000      # line not finished yet
    with open(f, "a") as h:
        h.write("\n")
    assert count() == 2007
    f.write_text(line("m3", 7))
    assert count() == 2007


def test_bad_afterburner_header_is_ignored():
    assert sources.parse_mahm(sources.struct.pack("<IIIII", 0x4D41484D, 0x20000, 32, 4000000000, 1324)) == {}


# ---- window
@windows
def test_maximized_is_not_fullscreen():
    mon = (0, 0, 1920, 1080)
    assert app.covers(mon, mon, False, False) and app.covers(mon, mon, False, True)
    assert not app.covers((-8, -8, 1928, 1088), mon, True, True) and not app.covers((0, 0, 1920, 1040), mon, False, False)


@windows
def test_footer_stays_on_screen():
    assert app.clamp_pos(100, 700, (330, 470), (0, 0, 1920, 1040)) == (100, 570)
    assert app.clamp_pos(100, 200, (330, 470), (0, 0, 1920, 1040)) == (100, 200)


@windows
def test_display_scale_keeps_the_old_look(monkeypatch):
    monkeypatch.setattr(app.w32, "dpi_scale", lambda m: 1.5)
    monkeypatch.setattr(app.user32, "MonitorFromPoint", lambda p, f: 1)
    monkeypatch.setattr(app.w32, "monitor_info", lambda m: types.SimpleNamespace(rcWork=app.W.RECT(0, 0, 3840, 2100)))
    me = app.Familiar.__new__(app.Familiar)
    me.show_stats, me.accounts = True, [1]
    for cfg, k in (({"x": 5, "y": 6, "size": 1.5}, 1.5), ({"x": 5, "y": 6, "size": 1.5, "dpi_aware": True}, 2.25), ({}, 1.5), ({"x": 5}, 1.5)):
        me.cfg = cfg
        me.place()
        assert abs(me.k() - k) < 1e-6 and me.x == (5 if "y" in cfg else 3840 - me.px()[0] - 20)


@windows
def test_failed_drawing_cleans_up_and_retries(monkeypatch):
    calls = []
    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app.user32, "GetDC", lambda h: 11)
    monkeypatch.setattr(app.gdi32, "CreateCompatibleDC", lambda h: 22)
    monkeypatch.setattr(app.gdi32, "CreateDIBSection", lambda *a: None)
    monkeypatch.setattr(app.gdi32, "DeleteDC", lambda h: calls.append(h))
    monkeypatch.setattr(app.user32, "ReleaseDC", lambda w, h: calls.append(h))
    me = app.Familiar.__new__(app.Familiar)
    me.blit_failed = False
    assert me.blit(Image.new("RGBA", (4, 4))) is False and calls == [22, 11]


def test_long_paths_fit_the_bubble():
    dr = render.Canvas(Image.new("RGBA", (10, 10)))
    path = "C:/Users/someone/projects/a-very-long-folder-name/another-long-folder-name/ALERT.txt"
    lines = render.wrap(dr, path + " failed", 276, render.F_BUBBLE)
    assert "" not in lines and "".join(lines).replace(" ", "") == path + "failed"
    lines = render.wrap(dr, "word " * 400, 276, render.F_BUBBLE)
    assert len(lines) == 6 and lines[-1].endswith("\u2026")
    assert all(dr.textlength(s, font=render.F_BUBBLE) <= 276 for s in lines)


# ---- art tools
def test_empty_cells_do_not_crash():
    a = np.zeros((200, 400, 4), np.uint8)
    a[40:160, 60:197] = 255
    assert [c is None for c in frames.cells(a, 2, 1)] == [False, True]


def test_magenta_background_keeps_green_characters(tmp_path):
    im = Image.new("RGB", (100, 100), (255, 0, 255))
    ImageDraw.Draw(im).rectangle([30, 30, 70, 70], fill=(60, 200, 80))
    im.save(tmp_path / "s.png")
    out = frames.key_green(str(tmp_path / "s.png"), "magenta")
    assert tuple(out[50, 50]) == (60, 200, 80, 255) and out[5, 5, 3] == 0


def sheet(path, cells):
    im = Image.new("RGB", (300, 300), (0, 255, 0))
    for i in cells:
        x, y = i % 3 * 100, i // 3 * 100
        ImageDraw.Draw(im).rectangle([x + 30, y + 20, x + 69, y + 79], fill=(230, 240, 255))
    im.save(path)


def test_bad_sheet_keeps_old_frames(tmp_path, monkeypatch, capsys):
    out, s = tmp_path / "frames", tmp_path / "s.png"
    a = types.SimpleNamespace(sheet=str(s), out=str(out), grid="3x3", moods=",".join(frames.MOODS), mood="idle", key="green")
    sheet(s, range(9))
    frames.cmd_base(a)
    frames.cmd_anim(a)
    assert len(list(out.glob("idle_*.png"))) == 10
    sheet(s, [])
    with pytest.raises(SystemExit):
        frames.cmd_anim(a)
    assert len(list(out.glob("idle_*.png"))) == 10
    sheet(s, [0, 1, 2, 4])
    frames.cmd_anim(a)
    assert "cells [4, 6, 7, 8, 9] are empty" in capsys.readouterr().out
    assert sorted(p.name for p in out.glob("idle_*")) == ["idle_%d.png" % i for i in range(5)] and not [p for p in out.iterdir() if p.is_dir()]


def test_finished_moods_are_skipped(tmp_path):
    s, f = tmp_path / "idle.png", tmp_path / "idle_1.png"
    s.write_text("")
    assert not generate.finished("idle", [None, str(s)], str(tmp_path))
    f.write_text("")
    os.utime(s, (1000, 1000))
    assert generate.finished("idle", [None, str(s)], str(tmp_path))
    os.utime(f, (500, 500))
    assert not generate.finished("idle", [None, str(s)], str(tmp_path))


@windows
def test_session_menu_counts_live_and_waiting(monkeypatch):
    p = Pet(monkeypatch)
    p.me.agents = app.sources.known_agents({}, [])
    assert p.me.session_menu() == ("No live sessions", [])
    p.me.sessions = app.merge({"kind": "edit", "at": p.now, "who": "codex"}, {"kind": "read", "at": p.now, "waiting": 1, "who": "codex"})
    title, lines = p.me.session_menu()
    assert title == "Sessions: 2 live, 1 waiting on you" and lines == ["Codex: waiting on you", "Codex: editing"]
