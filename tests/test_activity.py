"""Local, synthetic activity sources only."""
import json, os, sqlite3, time
from contextlib import closing
import pytest
from familiar import activity, sources


@pytest.mark.parametrize("tool, kind", [
    ("exec_command", "shell"), ("mcp__server__gateway_exec", "shell"), ("functions.exec_command", "shell"),
    ("PowerShell", "shell"), ("run_command", "shell"), ("mcp__fs__write_file", "edit"),
    ("mcp__fs__apply_patch", "edit"), ("replace_file_content", "edit"), ("write", "edit"), ("Read", "read"),
    ("multi_edit", "edit"), ("apply_diff", "edit"), ("run_shell_command", "shell"),
    ("memory_search", "memory"), ("not_exec_command", "think"), ({"args": "secret"}, "think"),
])
def test_aliases(tool, kind):
    assert activity.tool_kind(tool) == kind


def test_short_claude_action_between_polls(tmp_path, monkeypatch):
    from familiar import hook
    monkeypatch.setattr(sources, "CC_SESSIONS", str(tmp_path))
    monkeypatch.setattr(hook, "SESSIONS", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: 102)
    for event, ms in [("PreToolUse", 100980), ("PostToolUse", 101360), ("Stop", 101700), ("SessionEnd", 101740)]:
        hook.record({"session_id": "quick", "tool_name": "Bash"}, event, ms)
    state = sources.claude_code()
    assert state["flash"] and state["kind"] is None
    assert activity.merge(state, {"kind": "wait", "waiting": 1, "at": 101})["kind"] == "wait"
    monkeypatch.setattr(time, "time", lambda: 104)
    assert not sources.claude_code()["flash"]


def test_simultaneous_work_is_visible():
    working = {"kind": "edit", "at": 100}
    assert activity.merge({"kind": "think", "at": 100}, working)["kind"] == "edit"
    assert activity.merge(working, {"kind": "read", "at": 101})["kind"] == "read"


MAIN = "agent:main:main"
SUB = "agent:main:subagent:child"


@pytest.fixture
def claw(tmp_path, monkeypatch):
    root = tmp_path / "state #1"
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(root))
    folder = root / "agents" / "main" / "agent"
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "openclaw-agent.sqlite", isolation_level=None)) as db:
        db.execute("CREATE TABLE session_nodes(session_key TEXT PRIMARY KEY, current_session_id, entry_json, updated_at INTEGER)")
        db.execute("CREATE TABLE transcript_events(session_id, seq, event_json, created_at INTEGER, message_role, PRIMARY KEY(session_id,seq))")
        yield db


def node(db, key=MAIN, sid="current", writer="run", age=0):
    entry = json.dumps({"activeWriterRunId": writer, "description": "secret"})
    db.execute("INSERT OR REPLACE INTO session_nodes VALUES(?,?,?,?)", (key, sid, entry, int((time.time() - age) * 1000)))


def event(db, seq, tool=None, sid="current", age=0, route="claude", role="assistant"):
    content = [{"type": "text", "text": "secret"}]
    if tool:
        content.append({"type": "toolCall", "name": tool, "arguments": {"cmd": "secret"}})
    msg = dict(content=content, stopReason="toolUse" if tool else "stop", model=route, api="cli")
    db.execute("INSERT INTO transcript_events VALUES(?,?,?,?,?)",
               (sid, seq, json.dumps({"message": msg}), int((time.time() - age) * 1000), role))


def test_openclaw_writer_outweighs_progress_and_follows_current_session(claw):
    node(claw)
    event(claw, 10, "Edit", sid="before")
    assert sources.openclaw_activity()["kind"] == "think"
    event(claw, 1, "mcp__tools__gateway_exec", age=2)
    assert sources.openclaw_activity()["kind"] == "shell"
    event(claw, 2)
    progress = sources.openclaw_activity()
    assert progress["kind"] == "think" and not progress["stopped"]
    node(claw, SUB, "child")
    event(claw, 1, "write_to_file", sid="child", route="antigravity")
    node(claw, writer=None)
    state = sources.openclaw_activity()
    assert state["kind"] == "edit" and "secret" not in str(state)
    node(claw, SUB, "child", writer=None)
    assert not sources.openclaw_activity()["kind"]


def test_openclaw_freshness_and_scope(claw):
    for key in ("agent:main:cron:id:run:1", SUB + ":cron:id", "agent:main:other"):
        node(claw, key)
    event(claw, 1, "exec")
    assert not sources.openclaw_activity()["kind"]
    node(claw, age=3600)
    claw.execute("UPDATE transcript_events SET created_at=0")
    assert not sources.openclaw_activity()["kind"]
    node(claw)
    assert sources.openclaw_activity()["kind"] == "think"
    event(claw, 2, "exec", age=90)
    assert sources.openclaw_activity()["kind"] == "think"
    event(claw, 3, "edit", role="user")
    assert sources.openclaw_activity()["kind"] == "think"


def test_history_does_not_hide_live_subagent(claw):
    now = int(time.time() * 1000)
    claw.execute("BEGIN")
    claw.executemany("INSERT INTO session_nodes VALUES(?, 'old', '{}', ?)",
                     (("agent:main:cron:%d" % i, now) for i in range(20000)))
    claw.commit()
    node(claw, SUB, age=600)      # long run, fresh event in the current session
    event(claw, 1, "exec_command")
    assert sources.openclaw_activity()["kind"] == "shell"


def test_openclaw_no_replay_past_unreadable_events(claw):
    node(claw)
    event(claw, 1, "exec")
    event(claw, 2, "edit")
    oversized = claw.execute("SELECT event_json FROM transcript_events WHERE seq=2").fetchone()[0] + " " * 100000
    for text in (None, "broken", "{}", oversized):
        claw.execute("UPDATE transcript_events SET event_json=? WHERE seq=2", (text,))
        assert sources.openclaw_activity()["kind"] == "think"
    claw.execute("UPDATE session_nodes SET entry_json='bad'")
    assert not sources.openclaw_activity()["kind"]


def test_sqlite_only_returns_bounded_metadata(claw, monkeypatch):
    rows = []
    connect = sqlite3.connect

    def reader(path, **options):
        assert path.endswith("?mode=ro") and options["uri"] and options["timeout"] < 1
        db = connect(path, **options)
        db.row_factory = lambda cursor, row: rows.append(row) or row
        return db

    monkeypatch.setattr(sqlite3, "connect", reader)
    for i in range(40):
        node(claw, SUB + str(i), str(i))
        event(claw, 1, "exec", sid=str(i))
    assert sources.openclaw_activity()["kind"] == "shell"
    assert 0 < len(rows) <= 64 and "secret" not in str(rows)


def test_missing_or_busy_db(tmp_path, monkeypatch, claw):
    claw.execute("BEGIN EXCLUSIVE")
    assert sources.openclaw_activity() is None
    claw.rollback()
    claw.execute("DROP TABLE session_nodes")
    assert sources.openclaw_activity() is None
    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    assert not sources.openclaw_activity()["kind"] and not (tmp_path / ".openclaw").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_poll_merges_only_enabled_sources(tmp_path, monkeypatch, claw):
    from familiar import app
    monkeypatch.setattr(sources, "CC_SESSIONS", str(tmp_path))
    node(claw)
    event(claw, 1, "exec_command")
    (tmp_path / "stopped.json").write_text(json.dumps(dict(state="idle", stopped=time.time() * 1000)))
    p = app.Poller([], [])
    p.poll_activity()
    assert p.data["activity"]["kind"] == "shell" and p.data["activity"]["stopped"]
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text(json.dumps(dict(state="waiting", ts=(time.time() - 30) * 1000)))
    p.poll_activity()
    assert p.data["activity"]["kind"] == "wait" and p.data["activity"]["waiting"] == 2
    monkeypatch.setattr(sources, "openclaw_activity", lambda: pytest.fail("disabled"))
    p = app.Poller([], [], openclaw=False)
    p.poll_activity()
    assert p.data["activity"]["kind"] == "wait"


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_busy_database_only_briefly_keeps_last_activity(tmp_path, monkeypatch, claw):
    from familiar import app
    monkeypatch.setattr(sources, "CC_SESSIONS", str(tmp_path))
    p = app.Poller([], [])
    node(claw)
    clock = [100]
    monkeypatch.setattr(app.time, "monotonic", lambda: clock[0])
    p.poll_activity()
    claw.execute("BEGIN EXCLUSIVE")
    p.poll_activity()
    assert p.data["activity"]["kind"] == "think"
    clock[0] += 6
    p.poll_activity()
    assert not p.data["activity"]["kind"] and not p.data["activity"]["stopped"]


def test_writerless_child(claw):
    path = os.path.join(os.environ["OPENCLAW_STATE_DIR"], "state")
    os.mkdir(path)
    with closing(sqlite3.connect(os.path.join(path, "openclaw.sqlite"), isolation_level=None)) as db:
        db.execute("CREATE TABLE subagent_runs(requester_session_key,child_session_key,created_at,payload_json)")
        db.execute("INSERT INTO subagent_runs VALUES(?,?,?,?)", (MAIN,SUB,int(time.time()*1000)-500000,
                   json.dumps({"execution":{"status":"running"}})))
        assert sources.subagent_activity()["kind"] == "think"
        db.execute("UPDATE subagent_runs SET payload_json=replace(payload_json,'running','terminal')")
        assert not sources.subagent_activity()["kind"]


def test_openclaw_says_which_provider(claw):
    def who(**entry):
        entry = json.dumps(dict(entry, activeWriterRunId="run", description="secret"))
        claw.execute("INSERT OR REPLACE INTO session_nodes VALUES(?,'current',?,?)", (MAIN, entry, int(time.time() * 1000)))
        return sources.openclaw_activity()["who"]
    assert who(modelProvider="antigravity-cli") == "antigravity-cli"
    assert who(modelProvider="openai", providerOverride="anthropic", authProfileOverride="anthropic:school") == "anthropic@anthropic:school"
    assert who(modelProvider="openai", authProfileOverride="anthropic:school") == "openai"      # left over from another provider
    assert not who() and not who(modelProvider={"a": 1}, authProfileOverride=5)
    assert who(providerOverride="", modelProvider="openai") == "openai"


def test_running_children_show_their_models(claw):
    path = os.path.join(os.environ["OPENCLAW_STATE_DIR"], "state")
    os.mkdir(path)
    now = int(time.time() * 1000)
    runs = [("running", "antigravity-cli/gemini-4-neon"), ("running", "anthropic/claude-opus-5-6@anthropic:school"),
            ("terminal", "openai-codex/gpt"), ("running", None)]
    with closing(sqlite3.connect(os.path.join(path, "openclaw.sqlite"), isolation_level=None)) as db:
        db.execute("CREATE TABLE subagent_runs(requester_session_key,child_session_key,created_at,payload_json)")
        for i, (status, model) in enumerate(runs):
            db.execute("INSERT INTO subagent_runs VALUES(?,?,?,?)", (MAIN, SUB + str(i), now - i * 1000 - 1000,
                       json.dumps({"execution": {"status": status}, "model": model, "task": "secret"})))
    state = sources.subagent_activity()
    assert state["who"] == "antigravity-cli" and state["active"] == ["anthropic@anthropic:school", "antigravity-cli"]
    assert "secret" not in str(state)


def test_terminal_writer_and_old_subagents(claw):
    claw.execute("BEGIN")
    claw.executemany("INSERT INTO session_nodes VALUES(?, 'old', '{}', 0)",
                     ((SUB + str(i),) for i in range(5000)))
    claw.commit()
    node(claw)
    event(claw, 1, "default_api:run_command")
    assert sources.openclaw_activity()["kind"] == "shell"
    claw.execute("UPDATE session_nodes SET entry_json=? WHERE session_key=?",
                 (json.dumps(dict(activeWriterRunId="run", lastRunId="run", status="done", endedAt=123)), MAIN))
    assert not sources.openclaw_activity()["kind"]


def test_late_claude_hook_keeps_hint_without_waking():
    from familiar import hook
    assert hook.step({}, "PostToolUse", {"tool_name": "Bash"}, 10)["tool"] == "Bash"
    stopped = hook.step({}, "Stop", {}, 1000)
    late = hook.step(stopped, "PostToolUse", {"tool_name": "Edit"}, 950)
    assert late["last_tool"] == "Edit" and late["state"] == "idle"


def test_session_list_puts_waiting_first_and_flattens_merges():
    hooks = activity.merge({"kind": "edit", "at": 90, "who": "a"}, {"kind": "read", "at": 95, "waiting": True, "who": "b"})
    claw = activity.merge({"kind": "shell", "at": 99, "who": "c"})
    both = activity.merge(hooks, claw, {"stopped": 50})
    assert [(s["who"], s["kind"], s["waiting"]) for s in both["sessions"]] == [("b", "wait", True), ("c", "shell", False), ("a", "edit", False)]
    assert activity.merge()["sessions"] == [] and len(activity.merge(*({"kind": "think", "at": i} for i in range(30)))["sessions"]) == 10
    names = {"a": "Claude (School)", "b": "Codex"}.get
    assert activity.session_lines(both["sessions"], names, 99 + 150) == [
        "Codex: waiting on you", "An agent: running a command, quiet for 2 min", "Claude (School): editing, quiet for 2 min"]
