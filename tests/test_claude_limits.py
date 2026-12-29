"""Synthetic regression tests for reading matched local OpenClaw Limits Claude usage."""
import datetime, json, os, types, urllib.error
import pytest
from familiar import files, sources

app = pytest.importorskip("familiar.app") if os.name == "nt" else None
windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")
NOW = 1_800_000_000.0


def iso(ts, z=True):
    s = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat()
    return s.replace("+00:00", "Z") if z else s


def setup_account(folder, email="alpha@example.test", expires_at=NOW + 3600, meta_in_home=None):
    folder.mkdir(parents=True, exist_ok=True)
    if expires_at is not None:
        (folder / ".credentials.json").write_text(json.dumps({
            "claudeAiOauth": {"accessToken": "synthetic-token", "expiresAt": expires_at * 1000}
        }), encoding="utf-8")
    if email is not None:
        meta = meta_in_home if meta_in_home is not None else folder / ".claude.json"
        meta.write_text(json.dumps({"oauthAccount": {"emailAddress": email}}), encoding="utf-8")
    return folder


def make_entry(folder, email="alpha@example.test", at=NOW - 60, five_pct=42, week_pct=19,
               five_resets=NOW + 3600, week_resets=NOW + 86400, **overrides):
    entry = {
        "id": "acct-a",
        "label": "Alpha",
        "dir": str(folder),
        "email": email,
        "at": iso(at) if isinstance(at, (int, float)) else at,
        "who": {"email": email, "at": int((NOW - 120) * 1000)},
        "error": None,
        "backoffUntil": None,
        "usage": {
            "tier": "pro",
            "session": None if five_pct is None else {"pct": five_pct, "resets": iso(five_resets) if isinstance(five_resets, (int, float)) else five_resets},
            "weekly": None if week_pct is None else {"pct": week_pct, "resets": iso(week_resets) if isinstance(week_resets, (int, float)) else week_resets},
        },
    }
    entry.update(overrides)
    return entry


def write_state(tmp_path, accounts, source_at=NOW, source_error=None, root=None):
    base = root if root is not None else tmp_path / ".openclaw"
    path = base / "workspace" / "dashboards" / "limits" / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": 2,
        "generatedAt": iso(NOW),
        "sources": {
            "claude": {
                "at": iso(source_at) if isinstance(source_at, (int, float)) else source_at,
                "error": source_error,
                "data": {"mode": "auto", "order": [], "accounts": accounts},
            }
        },
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---- sources.claude_limits_usage unit tests
def test_matches_normalized_folder_and_verified_identity_ignoring_label_and_order(tmp_path):
    a_dir = setup_account(tmp_path / ".claude-one", email="One@Example.Test")
    b_dir = setup_account(tmp_path / ".claude-two", email="two@example.test")
    # Put accounts in reversed order with misleading labels and non-canonical path forms.
    alt_a = str(a_dir).replace("\\", "/") + "/."
    alt_b = "~/.claude-two/"
    write_state(tmp_path, [
        make_entry(b_dir, email="two@example.test", dir=alt_b, label="One", id="one", at=NOW - 45, five_pct=77, week_pct=33),
        make_entry(a_dir, email="one@example.test", dir=alt_a, label="Two", id="two", at=NOW - 90, five_pct=15, week_pct=8),
    ])
    got_a = sources.claude_limits_usage(str(a_dir), now=NOW)
    got_b = sources.claude_limits_usage(str(b_dir), now=NOW)
    assert got_a == {
        "five": {"pct": 15.0, "resets": iso(NOW + 3600)},
        "week": {"pct": 8.0, "resets": iso(NOW + 86400)},
        "at": NOW - 90,
    }
    assert got_b == {
        "five": {"pct": 77.0, "resets": iso(NOW + 3600)},
        "week": {"pct": 33.0, "resets": iso(NOW + 86400)},
        "at": NOW - 45,
    }


def test_default_claude_dir_prefers_home_metadata_over_stale_inner_file(tmp_path):
    default_dir = setup_account(tmp_path / ".claude", email="stale@example.test")
    (tmp_path / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "live@example.test"}}), encoding="utf-8")
    write_state(tmp_path, [make_entry(default_dir, email="stale@example.test", five_pct=99)])
    assert sources.claude_limits_usage(str(default_dir), now=NOW) is None
    write_state(tmp_path, [make_entry(default_dir, email="live@example.test", five_pct=12)])
    got = sources.claude_limits_usage(str(default_dir), now=NOW)
    assert got is not None and got["five"]["pct"] == 12.0


def test_respects_openclaw_state_dir_and_bom(tmp_path, monkeypatch):
    custom_oc = tmp_path / "custom-oc"
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(custom_oc))
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")
    p = write_state(tmp_path, [make_entry(acct, at=NOW - 20, five_pct=21, week_pct=None)], root=custom_oc)
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
    got = sources.claude_limits_usage(str(acct), now=NOW)
    assert got == {"five": {"pct": 21.0, "resets": iso(NOW + 3600)}, "week": None, "at": NOW - 20}


def test_never_matches_by_label_order_or_email_without_exact_dir(tmp_path):
    acct = setup_account(tmp_path / ".claude-personal", email="alpha@example.test")
    other = tmp_path / ".claude-other"
    other.mkdir()
    for bad in (
        {k: v for k, v in make_entry(acct, label="Personal").items() if k != "dir"},
        make_entry(acct, dir=None, label="Personal"),
        make_entry(acct, dir="", label="Personal"),
        make_entry(acct, dir=".claude-personal", label="Personal"),      # relative path rejected
        make_entry(other, email="alpha@example.test", label="Personal"),  # wrong folder even with matching email + label
    ):
        write_state(tmp_path, [bad])
        assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Duplicate entries for the same normalized folder are ambiguous and must be rejected.
    write_state(tmp_path, [
        make_entry(acct, dir=str(acct), five_pct=10),
        make_entry(acct, dir=str(acct).replace("\\", "/") + "/", five_pct=20),
    ])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None


def test_rejects_identity_mismatches_and_unverified_entries(tmp_path):
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")
    for overrides in (
        {"who": None},
        {"who": {}},
        {"who": {"email": ""}},
        {"who": {"email": "not-an-email"}},
        {"who": {"email": "beta@example.test"}},                         # differs from local .claude.json and email
        {"email": "beta@example.test", "who": {"email": "alpha@example.test"}},  # internal mismatch
        {"email": None, "who": {"email": "alpha@example.test"}},         # explicit null email field
    ):
        write_state(tmp_path, [make_entry(acct, **overrides)])
        assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Missing or unreadable local .claude.json -> cannot verify identity -> reject.
    (acct / ".claude.json").unlink()
    write_state(tmp_path, [make_entry(acct)])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None


def test_rejects_errors_stale_future_invalid_and_expired_readings(tmp_path):
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")

    # Source-level error even with fresh account data
    write_state(tmp_path, [make_entry(acct)], source_error="timed out")
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Account-level error even with fresh timestamp
    write_state(tmp_path, [make_entry(acct, error="HTTP 429")])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None
    write_state(tmp_path, [make_entry(acct, error="", errorAt=iso(NOW - 30), at=NOW - 60)])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Real account timestamp stale even when top-level source_at is fresh
    write_state(tmp_path, [make_entry(acct, at=NOW - sources.CLAUDE_LIMITS_MAX_AGE)], source_at=NOW)
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Future account timestamp (>1s ahead) rejected
    write_state(tmp_path, [make_entry(acct, at=NOW + 5)])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Naive timestamps (no timezone) rejected
    write_state(tmp_path, [make_entry(acct, at="2027-01-15T08:00:00")])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Expired usage windows (resets <= now) rejected
    write_state(tmp_path, [make_entry(acct, five_resets=NOW)])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None
    write_state(tmp_path, [make_entry(acct, week_resets=NOW - 1)])
    assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Null resets with valid pct is allowed (no active window yet)
    write_state(tmp_path, [make_entry(acct, five_pct=0, five_resets=None, week_pct=12)])
    got = sources.claude_limits_usage(str(acct), now=NOW)
    assert got is not None and got["five"] == {"pct": 0.0, "resets": None}

    # Invalid window values / shapes rejected
    for overrides in (
        {"usage": None},
        {"usage": {}},
        {"usage": {"session": None, "weekly": None}},
        {"usage": {"session": {"pct": True, "resets": None}, "weekly": None}},
        {"usage": {"session": {"pct": "10", "resets": None}, "weekly": None}},
        {"usage": {"session": {"pct": -1, "resets": None}, "weekly": None}},
        {"usage": {"session": {"pct": 101, "resets": None}, "weekly": None}},
        {"usage": {"session": {"resets": iso(NOW + 3600)}, "weekly": None}},
        {"usage": {"session": {"pct": 10, "resets": "2027-01-15T10:00:00"}, "weekly": None}},
        {"usage": {"session": {"pct": 10, "resets": ""}, "weekly": None}},
        {"usage": {"session": "bad", "weekly": {"pct": 5, "resets": None}}},
    ):
        write_state(tmp_path, [make_entry(acct, **overrides)])
        assert sources.claude_limits_usage(str(acct), now=NOW) is None

    # Expired or missing local login rejected
    expired_acct = setup_account(tmp_path / ".claude-exp", email="alpha@example.test", expires_at=NOW - 10)
    write_state(tmp_path, [make_entry(expired_acct)])
    assert sources.claude_limits_usage(str(expired_acct), now=NOW) is None

    signed_out = setup_account(tmp_path / ".claude-out", email="alpha@example.test", expires_at=None)
    write_state(tmp_path, [make_entry(signed_out)])
    assert sources.claude_limits_usage(str(signed_out), now=NOW) is None


# ---- Poller.poll_account integration tests
@windows
def test_poll_account_prefers_fresh_local_limits_with_real_timestamp(tmp_path, monkeypatch):
    clock, asked, logged = [NOW], [], []
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")
    real_at = NOW - 120
    write_state(tmp_path, [make_entry(acct, at=real_at, five_pct=34, week_pct=18)])

    monkeypatch.setattr(app, "log", logged.append)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sources, "claude_usage", lambda d, r: asked.append((d, r)) or {"five": {"pct": 99}, "week": {"pct": 99}})

    p, st = app.Poller([], [{"label": "Alpha", "dir": str(acct), "renew": False}]), {}
    p.poll_account(0, st)

    row = p.data["claude"][0]
    assert asked == [] and logged == []
    assert row["five"]["pct"] == 34.0 and row["week"]["pct"] == 18.0 and not row["stale"]
    saved = files.read_json(app.USAGE)
    assert saved[str(acct)]["at"] == real_at

    # Older reading in state.json must never overwrite a newer reading.
    clock[0] += app.USAGE_SEC
    write_state(tmp_path, [make_entry(acct, at=real_at - 30, five_pct=5, week_pct=5)])
    p.poll_account(0, st)
    assert len(asked) == 1 and p.data["claude"][0]["five"]["pct"] == 99


@windows
def test_poll_account_checks_local_data_during_429_backoff_without_spamming(tmp_path, monkeypatch):
    clock, http_calls, local_calls, writes, logged = [NOW], [], [], [], []
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")

    monkeypatch.setattr(app, "log", logged.append)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))

    def fail_429(d, r):
        http_calls.append(clock[0])
        raise urllib.error.HTTPError("https://api.anthropic.com/api/oauth/usage", 429, "rate limited", {}, None)

    real_limits = sources.claude_limits_usage

    def spy_limits(*args, **kwargs):
        local_calls.append(clock[0])
        return real_limits(*args, **kwargs)

    real_write = files.write_json

    def spy_write(path, data):
        writes.append((clock[0], path))
        return real_write(path, data)

    monkeypatch.setattr(sources, "claude_usage", fail_429)
    monkeypatch.setattr(sources, "claude_limits_usage", spy_limits)
    monkeypatch.setattr(files, "write_json", spy_write)

    p, st = app.Poller([], [{"label": "Alpha", "dir": str(acct), "renew": False}]), {}
    # Initial poll fails with 429 -> enters 20-minute HTTP backoff.
    p.poll_account(0, st)
    assert len(http_calls) == 1 and len(logged) == 1 and p.data["claude"][0]["stale"]

    # Advance 55s in 5s ticks while state.json is still absent: local check throttled to LOCAL_SEC, zero HTTP/writes/extra logs.
    for _ in range(11):
        clock[0] += 5
        p.poll_account(0, st)
    assert len(http_calls) == 1 and len(logged) == 1 and len(writes) == 0
    assert len(local_calls) == 2  # initial poll + 1 throttled check at +30s

    # Fresh matched reading arrives in state.json while still inside 20-minute HTTP backoff.
    fresh_at = clock[0] - 5
    write_state(tmp_path, [make_entry(acct, at=fresh_at, five_pct=61, week_pct=29,
                                      five_resets=clock[0] + 3600, week_resets=clock[0] + 86400)])
    clock[0] += 5  # reaches +60s -> local check fires
    p.poll_account(0, st)

    row = p.data["claude"][0]
    assert row["five"]["pct"] == 61.0 and row["week"]["pct"] == 29.0 and not row["stale"] and "note" not in row
    assert len(http_calls) == 1 and len(writes) == 1
    assert files.read_json(app.USAGE)[str(acct)]["at"] == fresh_at

    # Repeated ticks with the same state.json reading do not re-write usage.json or break HTTP backoff.
    for _ in range(30):  # +150s (still well inside 1200s HTTP backoff)
        clock[0] += 5
        p.poll_account(0, st)
    assert len(http_calls) == 1 and len(writes) == 1 and len(logged) == 1
    assert st["next"] >= NOW + app.BACKOFF_SEC  # HTTP backoff not shortened

    # If state.json stops updating during a long backoff, the adopted reading becomes stale once > 2 * USAGE_SEC old.
    for _ in range(100):  # +500s -> reading age > 600s, still before 1200s backoff ends
        clock[0] += 5
        p.poll_account(0, st)
    assert len(http_calls) == 1 and p.data["claude"][0]["stale"]

    # Once the 20-minute HTTP backoff actually finishes, direct polling resumes normally.
    clock[0] = NOW + app.BACKOFF_SEC
    p.poll_account(0, st)
    assert len(http_calls) == 2


@windows
def test_poll_account_respects_openclaw_false_and_fallback_when_unmatched(tmp_path, monkeypatch):
    clock, asked = [NOW], []
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")
    write_state(tmp_path, [make_entry(acct, at=NOW - 10, five_pct=11, week_pct=22)])

    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sources, "claude_usage", lambda d, r: asked.append(d) or {"five": {"pct": 55}, "week": {"pct": 44}})

    p, st = app.Poller([], [{"label": "Alpha", "dir": str(acct), "renew": False}], openclaw=False), {}
    p.poll_account(0, st)
    assert asked == [str(acct)] and p.data["claude"][0]["five"]["pct"] == 55


def test_tilde_folder_argument_matches_and_validates(tmp_path):
    acct = setup_account(tmp_path / ".claude-tilde", email="tilde@example.test")
    write_state(tmp_path, [make_entry(acct, email="tilde@example.test", at=NOW - 15, five_pct=27, week_pct=9)])
    got = sources.claude_limits_usage("~/.claude-tilde", now=NOW)
    assert got is not None and got["five"]["pct"] == 27.0 and got["at"] == NOW - 15


@windows
def test_multi_account_isolation_and_startup_upgrade(tmp_path, monkeypatch):
    clock, asked = [NOW], []
    a_dir = setup_account(tmp_path / ".claude-a", email="alpha@example.test")
    b_dir = setup_account(tmp_path / ".claude-b", email="beta@example.test")
    # Account A has a fresh matched entry; Account B has an error entry -> B must fall back to direct polling.
    write_state(tmp_path, [
        make_entry(b_dir, email="beta@example.test", label="Beta", error="HTTP 429", at=NOW - 10, five_pct=88),
        make_entry(a_dir, email="alpha@example.test", label="Alpha", at=NOW - 30, five_pct=14, week_pct=6),
    ])

    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sources, "claude_usage", lambda d, r: asked.append(d) or {"five": {"pct": 51}, "week": {"pct": 22}})

    accts = [
        {"label": "Alpha", "dir": str(a_dir), "renew": False},
        {"label": "Beta", "dir": str(b_dir), "renew": False},
    ]
    p, states = app.Poller([], accts), [{}, {}]
    p.poll_account(0, states[0])
    p.poll_account(1, states[1])
    assert asked == [str(b_dir)]
    assert p.data["claude"][0]["five"]["pct"] == 14.0 and not p.data["claude"][0]["stale"]
    assert p.data["claude"][1]["five"]["pct"] == 51 and not p.data["claude"][1]["stale"]

    # Restart 20s later with an even newer state.json reading for Alpha: upgrades immediately without HTTP.
    clock[0] += 20
    newer_at = clock[0] - 2
    write_state(tmp_path, [
        make_entry(a_dir, email="alpha@example.test", label="Alpha", at=newer_at, five_pct=19, week_pct=7,
                   five_resets=clock[0] + 3600, week_resets=clock[0] + 86400),
    ])
    p2, st2 = app.Poller([], accts), {}
    p2.poll_account(0, st2)
    assert asked == [str(b_dir)]
    assert p2.data["claude"][0]["five"]["pct"] == 19.0 and files.read_json(app.USAGE)[str(a_dir)]["at"] == newer_at


@windows
def test_poll_account_does_not_mask_login_rejected_during_wait(tmp_path, monkeypatch):
    clock, asked = [NOW], []
    acct = setup_account(tmp_path / ".claude-a", email="alpha@example.test")

    def reject(d, r):
        asked.append(clock[0])
        err = sources.LoginError("login rejected: sign in again")
        err.rejected = True
        raise err

    monkeypatch.setattr(app, "log", lambda m: None)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(sources, "claude_usage", reject)

    p, st = app.Poller([], [{"label": "Alpha", "dir": str(acct), "renew": False}]), {}
    p.poll_account(0, st)
    assert p.data["claude"][0]["note"] == "login rejected: sign in again" and p.data["claude"][0]["stale"]

    # Fresh state.json arrives 60s later: must not mask a 401 rejected login during the wait window.
    clock[0] += 60
    write_state(tmp_path, [make_entry(acct, at=clock[0] - 5, five_pct=12, week_pct=4,
                                      five_resets=clock[0] + 3600, week_resets=clock[0] + 86400)])
    p.poll_account(0, st)
    assert len(asked) == 1
    assert p.data["claude"][0]["note"] == "login rejected: sign in again" and p.data["claude"][0]["stale"]
