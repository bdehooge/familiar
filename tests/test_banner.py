"""The usage rows, who is doing what, and the rolling 24-hour token count."""
import datetime, json, os, sqlite3, time, types
from contextlib import closing
from unittest.mock import Mock
import pytest
from PIL import Image
from familiar import activity, hook, render, sources

NOW = 1.8e9
iso = lambda at: datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat()


# ---- rolling 24 hours
def test_tokens_leave_after_24_hours_not_at_midnight(tmp_path, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr(sources.time, "time", lambda: clock[0])
    ages = {23: 1, 12: 10, 25: 1000}      # hours ago: tokens
    claude = tmp_path / ".claude" / "projects" / "p"
    codex = tmp_path / ".codex" / "sessions" / "2027" / "01" / "15"
    claw = tmp_path / ".openclaw" / "agents" / "main" / "agent"
    for d in (claude, codex, claw):
        d.mkdir(parents=True)
    lines, rollout, total = [], [], 0
    with closing(sqlite3.connect(claw / "openclaw-agent.sqlite")) as db:
        db.execute("CREATE TABLE transcript_events (created_at INTEGER, message_role TEXT, event_json TEXT)")
        for h, n in sorted(ages.items(), reverse=True):
            at, total = NOW - h * 3600, total + n
            lines.append({"timestamp": iso(at), "message": {"id": str(h), "usage": {"input_tokens": n}}})
            info = {"total_token_usage": {"total_tokens": total}, "last_token_usage": {"total_tokens": n}}
            rollout.append({"timestamp": iso(at), "type": "event_msg", "payload": {"type": "token_count", "info": info}})
            for api in ("anthropic-messages", "cli"):      # "cli" calls are already in the CLI's own log
                m = {"timestamp": at * 1000, "responseId": api + str(h), "api": api, "usage": {"totalTokens": n}}
                db.execute("INSERT INTO transcript_events VALUES (?, 'assistant', ?)", (at * 1000, json.dumps({"message": m})))
        db.commit()
    for path, rows in ((claude / "s.jsonl", lines), (codex / "rollout-a.jsonl", rollout)):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        os.utime(path, (NOW, NOW))
    assert sources.tokens_today() == 33
    clock[0] += 2 * 3600
    reads = Mock(side_effect=AssertionError("unchanged files are not read again"))
    monkeypatch.setattr(sources, "open", reads, raising=False)
    assert sources.tokens_today() == 30
    clock[0] += 12 * 3600
    assert sources.tokens_today() == 0


# ---- identity
def test_hook_identity(tmp_path, monkeypatch):
    school, personal = tmp_path / ".claude-school", tmp_path / ".claude"
    log = lambda d: {"transcript_path": str(d / "projects" / "p" / "s.jsonl")}
    assert hook.identity(log(personal)) == hook.account_id(str(personal))
    assert hook.identity(log(school)) == ""      # not the folder this process uses
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(school))
    assert hook.identity(log(school)) == hook.account_id("~/.claude-school")
    assert hook.identity({"turn_id": "t", "transcript_path": None}) == "codex"      # inherits Claude's folder
    assert hook.identity({"transcript_path": str(tmp_path / "rollout-1.jsonl")}) == "codex"
    assert hook.identity({}) == "" and hook.identity({"transcript_path": 5}) == "" and hook.identity({}, True) == "antigravity"


def test_state_file_keeps_identity_without_paths_or_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(hook, "SESSIONS", str(tmp_path / "s"))
    monkeypatch.setattr(sources, "CC_SESSIONS", str(tmp_path / "s"))
    now = time.time() * 1000
    hook.record({"session_id": "secret-id", "turn_id": "secret-turn", "tool_name": "Bash", "prompt": "secret"}, "PreToolUse", now - 9)
    hook.record({"session_id": "secret-id", "tool_name": "Bash"}, "PostToolUse", now - 5)      # says less: keep what is known
    text = "".join(p.read_text() for p in (tmp_path / "s").iterdir())
    assert json.loads(text)["who"] == "codex" and "secret" not in text
    assert sources.claude_code()["who"] == "codex" and sources.claude_code()["active"] == ["codex"]


def agents(tmp_path, **cfg):
    cfg["claude_accounts"] = [{"label": n, "dir": str(tmp_path / n)} for n in ("Personal", "School")]
    accounts = sources.claude_accounts(cfg)
    known = sources.known_agents(cfg, accounts)
    return accounts, known, lambda who: sources.agent(who, known)


def test_accounts_are_never_guessed(tmp_path):
    accounts, _, who = agents(tmp_path)
    school = hook.account_id(accounts[1]["dir"])
    assert who(school) == (school, "Claude (School)")
    assert who("claude:other") == who("anthropic@anthropic:school") == who("claude-cli") == (None, "Claude")
    assert who("openai") == (None, "OpenAI") and who("antigravity-cli")[0] == "antigravity"
    assert who("strata") == who(None) == (None, None)
    _, _, who = agents(tmp_path, openclaw_accounts={"anthropic:school": "School", "openai": "codex", "google": "nobody"})
    assert who("anthropic@anthropic:school")[0] == school and who("anthropic") == (None, "Claude")
    assert who("openai") == ("codex", "Codex") and who("google") == (None, "Gemini")


def test_waiting_agent_speaks_and_every_live_one_is_marked():
    a = activity.merge({"kind": "shell", "at": 9, "who": "codex"}, {"kind": "edit", "at": 1, "who": "x"})
    b = activity.merge(a, {"kind": "read", "at": 5, "waiting": 1, "who": "antigravity"}, {"stopped": 3, "who": "gone"})
    assert a["who"] == "codex" and b["who"] == "antigravity" and b["active"] == ["antigravity", "codex", "x"]


# ---- Antigravity
def test_antigravity_usage(tmp_path, monkeypatch):
    folder = tmp_path / ".openclaw" / "workspace" / "dashboards" / "limits"
    folder.mkdir(parents=True)
    now = time.time()
    z = lambda secs: iso(now + secs).replace("+00:00", "Z")

    def read(data, age=0):
        (folder / "state.json").write_text(json.dumps({"sources": {"antigravity": {"at": z(-age), "data": data}}}))
        return sources.antigravity_usage()

    assert sources.antigravity_usage() is None
    five, week = {"pct": 11.3, "resets": z(3900)}, {"pct": 4, "resets": z(90000)}
    assert read({"five": five, "week": week}) == {"five": five, "week": week, "stale": False}
    assert read({"five": five, "week": None}, 1000) == {"five": five, "week": None, "stale": True}
    assert read({"five": dict(five, resets=z(-5))})["five"] == {"pct": 0.0, "resets": None}      # started again
    assert read({"five": {"pct": 0, "resets": None}})["five"] == {"pct": 0.0, "resets": None}
    assert read({"five": five}, 90000) is None
    for bad in (None, "junk", {}, {"quota": None}, {"five": {"resets": z(5)}}, {"five": {"pct": 1, "resets": "2026-12-26T10:00:00"}}):
        assert read(bad) is None


# ---- drawing
def drawn(**kw):
    """{row: [(x, text)]} as drawn, using real text widths, plus the right edge of the widest text."""
    real, rows, right = render.Canvas(Image.new("RGBA", (10, 10))), {}, 0
    dr = Mock(textlength=real.textlength)
    render.usage(dr, 14, 0, 322, render.NAME_W, kw.pop("claude", None), kw.pop("codex", None), kw.pop("tokens", None), None, **kw)
    for c in dr.text.call_args_list:
        (x, y), s = c.args
        rows.setdefault(int(y - 2) // render.ROW_H, []).append((x, s))
        right = max(right, x + real.textlength(s, c.kwargs["font"]))
    return [[s for _, s in sorted(rows[r])] for r in sorted(rows)], right


def test_five_rows_fit_and_mark_who_is_active():
    win = lambda name, days: {"name": name, "pct": 100, "resets": iso(time.time() + days * 86400 - 60)}
    claude = [{"label": n, "id": n, "five": win("5h", 0.2), "week": win("wk", 7)} for n in ("Personal", "School")]
    rows, right = drawn(claude=claude, codex={"primary": win("5h", 0.2), "secondary": win("30d", 30)}, tokens=12_300_000,
                        antigravity={"five": win("5h", 0.2), "week": win("wk", 7)}, active=["School", "codex"])
    dot = chr(8226)
    assert [r[:2] if r[0] == dot else r[:1] for r in rows] == [
        ["Claude (Personal)"], [dot, "Claude (School)"], [dot, "Codex"], ["Antigravity"], ["Tokens:"]]
    assert rows[3][1:3] == ["5h", "100%"] and rows[3][4:6] == ["wk", "100%"] and rows[4][1] == "12.3M last 24H"
    assert "· 6d 23h" in rows[0] and right <= 4 + 322 - 6


def test_missing_readings_are_dashes_in_fixed_rows():
    rows, _ = drawn(claude=[{"label": "CLAUDE", "note": "not signed in"}])
    assert rows == [["Claude", "not signed in"], ["Codex", "-"], ["Antigravity", "-"], ["Tokens:", "-"]]
    rows, _ = drawn(claude=[{"label": "A very long account name", "note": "x"}])
    assert rows[0][0].startswith("Claude (A very") and rows[0][0].endswith(chr(8230))


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_pet_names_the_agent_and_marks_its_row(tmp_path, monkeypatch):
    from test_review_fixes import Pet
    p = Pet(monkeypatch)
    accounts, p.me.agents, _ = agents(tmp_path)
    ids = p.me.account_ids = [hook.account_id(a["dir"]) for a in accounts]
    p.me.show_stats, p.me.hardware = True, False
    p.me.poller.data["claude"] = [{"label": a["label"]} for a in accounts]
    busy = lambda who: dict(kind="think", waiting=0, stopped=0, who=who, active=[ids[1], "codex", "claude-cli"])
    p.tick(busy(ids[1]))
    assert p.said == ["Claude (School) is thinking. Hm…"]
    p.tick(busy("codex"))
    assert len(p.said) == 1      # two busy agents don't make the bubble flicker
    p.now += 5
    p.me.bubble = p.said[-1]
    p.tick(busy("codex"))
    assert p.said[-1] == "Codex is thinking. Hm…"
    st = p.me.stats()
    assert st["active"] == sorted([ids[1], "codex"]) and [c["id"] for c in st["claude"]] == ids


def test_compressed_antigravity(tmp_path, monkeypatch):
    zstd = pytest.importorskip("zstandard")
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    root = tmp_path / "agents/main/agent"
    root.mkdir(parents=True)
    now = int(time.time()*1000)
    with closing(sqlite3.connect(root / "openclaw-agent.sqlite")) as db:
        db.execute("CREATE TABLE transcript_events(created_at,message_role,event_json,event_zstd)")
        for provider, n in [("antigravity-cli", 42), ("claude-cli", 100)]:
            msg = dict(timestamp=now, provider=provider, responseId=provider, api="cli", usage={"totalTokens":n})
            raw = json.dumps({"message":msg}).encode()
            for blob in (zstd.ZstdCompressor().compress(raw), b"bad", zstd.ZstdCompressor().compress(raw)):
                db.execute("INSERT INTO transcript_events VALUES(?, 'assistant', NULL, ?)", (now,blob))
        db.commit()
    assert sources._openclaw_tokens() == 42
