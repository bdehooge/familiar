import datetime, json, sqlite3
from familiar import sources

MIDNIGHT = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp() * 1000


def test_openclaw_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "OC_CHUNK", 3)
    folder = tmp_path / ".openclaw" / "agents" / "main" / "agent"
    folder.mkdir(parents=True)
    db = sqlite3.connect(str(folder / "openclaw-agent.sqlite"))
    db.execute("CREATE TABLE transcript_events (created_at INTEGER, message_role TEXT, event_json TEXT)")

    def add(rid, tokens, at=1000, api="anthropic-messages", role="assistant"):
        m = {"role": role, "api": api, "timestamp": MIDNIGHT + at, "responseId": rid, "usage": {"totalTokens": tokens}}
        db.execute("INSERT INTO transcript_events VALUES (?, ?, ?)", (MIDNIGHT + at, role, json.dumps({"message": m})))
        db.commit()

    count = lambda **kw: sources.tokens_today([], **kw)
    for i in range(7):
        add("old%d" % i, 1000, at=-5000)
    add("a", 10)
    add("a", 10)                    # copied into another session
    add("b", 500, api="cli")        # Claude Code logs this one itself
    add("c", 700, role="user")
    db.execute("INSERT INTO transcript_events VALUES (?, 'assistant', 'not json')", (MIDNIGHT + 1000,))
    add("d", 20)
    assert count() == 30
    add("e", 5)
    assert count() == 35 and count(openclaw=False) == 0
    db.execute("DROP TABLE transcript_events")
    db.commit()
    assert count() == 35            # unreadable: keep what was counted
    db.close()
