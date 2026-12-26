"""Claude Code and Codex hook handler, wired by "python -m familiar.install" and run by its full path.

Reads the hook JSON on stdin and records each session's state in its own file under ~/.familiar/sessions.
Pass --antigravity only for explicitly forwarded, compatible events.
Never prints, never blocks for long, always exits 0 so it can't disturb Claude Code. Standard library only.
"""
import hashlib, json, os, sys, time

SESSIONS = os.path.join(os.path.expanduser("~"), ".familiar", "sessions")
KEEP_SEC = 6 * 3600
MAX_INPUT = 8 * 1024 * 1024

# Tools that block on the user. They only show up as PreToolUse, never as a Notification.
ASK_TOOLS = ("AskUserQuestion", "ExitPlanMode")
# Notification types that mean "nothing to approve": the 60s idle nudge, login done.
IDLE_NOTES = ("idle_prompt", "auth_success")
TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
EVENTS = TOOL_EVENTS + ("UserPromptSubmit", "Notification", "PermissionRequest", "Stop", "StopFailure", "Interrupt", "SessionEnd")


def identifier(value):
    """Keep short tool names and IDs, never objects or command lines."""
    if isinstance(value, str) and len(value) <= 256 and not any(c.isspace() for c in value):
        return value
    return ""


def account_id(folder):
    """A Claude Code config folder as a short hash, so the state files don't contain its path."""
    path = os.path.normcase(os.path.realpath(os.path.expanduser(folder)))
    return "claude:" + hashlib.sha256(path.encode("utf-8", "replace")).hexdigest()[:16]


def identity(h, antigravity=False):
    """Which agent and account sent this event, or "" when the event doesn't prove it."""
    if antigravity:
        return "antigravity"
    path = h.get("transcript_path")
    path = os.path.expanduser(path) if isinstance(path, str) else ""
    # Codex first: started from a Claude Code session, it inherits CLAUDE_CONFIG_DIR.
    if identifier(h.get("turn_id")) or os.path.basename(path).startswith("rollout-"):
        return "codex"
    folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join("~", ".claude")
    projects = os.path.join(os.path.realpath(os.path.expanduser(folder)), "projects", "")
    inside = path and os.path.normcase(os.path.realpath(path)).startswith(os.path.normcase(projects))
    return account_id(folder) if inside else ""


def state_for(ev, h):
    if ev in ("Stop", "StopFailure", "Interrupt", "SessionEnd"):
        return "idle"
    if ev == "PermissionRequest":
        return "waiting"
    if ev == "Notification":
        kind = h.get("notification_type") or ""
        if kind in IDLE_NOTES:
            return "idle"
        if not kind and "waiting for your input" in (h.get("message") or ""):
            return "idle"
        return "waiting"
    if ev == "PreToolUse" and h.get("tool_name") in ASK_TOOLS:
        return "waiting"
    return "working"


def step(prev, ev, h, ts):
    """The session's next state, or None when this event should not change it."""
    if ts < prev.get("ts", 0):
        if (ev in TOOL_EVENTS and prev.get("event") in ("Stop", "SessionEnd") and not prev.get("last_tool")
                and 0 <= prev.get("stopped", 0) - ts < 1500 and identifier(h.get("tool_name"))):
            return dict(prev, last_tool=identifier(h["tool_name"]))
        return None      # tool hooks run in the background, so an older event can finish after a newer one
    if ev in TOOL_EVENTS:
        if h.get("agent_id") and prev.get("state") == "idle":
            return None      # a background agent still busy after the turn ended
        moved_on = ev == "PreToolUse" and prev.get("event") == "PermissionRequest"      # denied: the agent tries something else
        if prev.get("wait_id") and prev["wait_id"] != h.get("tool_use_id") and not moved_on:
            return None      # another tool, while a question is still open
    state = state_for(ev, h)
    tool = ""
    if ev in TOOL_EVENTS and state == "working":
        tool = identifier(h.get("tool_name")) or identifier(prev.get("tool"))
    elif state == "working" and ev != "UserPromptSubmit" and prev.get("state") == "working":
        tool = identifier(prev.get("tool"))
    new = {"state": state, "tool": tool, "event": ev, "ts": ts,
           "stopped": ts if ev == "Stop" else prev.get("stopped", 0)}      # last normal finish
    # Retain a display hint across fast Stop -> SessionEnd, not a live session.
    if ev == "Stop" and prev.get("state") == "working":
        new["last_tool"] = identifier(prev.get("tool"))
    elif ev == "SessionEnd" and prev.get("event") == "Stop":
        new["last_tool"] = identifier(prev.get("last_tool"))
    wait_id = identifier(h.get("tool_use_id"))
    if ev in ("PreToolUse", "PermissionRequest") and state == "waiting" and wait_id:
        new["wait_id"] = wait_id
    return new


def started_ms():
    """When this process was created. Startup time varies, so this orders events better than the clock does later."""
    now = time.time() * 1000
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.WinDLL("kernel32")
            k.GetCurrentProcess.restype = ctypes.c_void_p
            k.GetProcessTimes.argtypes = [ctypes.c_void_p] * 5
            t = [ctypes.c_uint64() for _ in range(4)]
            if k.GetProcessTimes(k.GetCurrentProcess(), *[ctypes.byref(x) for x in t]):
                ms = t[0].value / 1e4 - 11644473600000
                if 0 <= now - ms < 60000:
                    return ms
        except Exception:
            pass
    return now


def lock(path):
    for _ in range(40):
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except OSError:
            try:
                if time.time() - os.path.getmtime(path) > 5:
                    os.remove(path)      # left behind by a hook that was killed
                    continue
            except OSError:
                pass
            time.sleep(0.025)
    return False


def record(h, ev, ts, prefix=""):
    os.makedirs(SESSIONS, exist_ok=True)
    sid = hashlib.sha256(str(h.get("session_id") or "unknown").encode("utf-8", "replace")).hexdigest()[:24]
    path = os.path.join(SESSIONS, prefix + sid + ".json")
    tmp, lk = "%s.%d.tmp" % (path, os.getpid()), path + ".lock"
    held = lock(lk)
    try:
        try:
            with open(path, "rb") as f:
                prev = json.loads(f.read(8192))
                if not isinstance(prev, dict):
                    prev = {}
        except (OSError, ValueError):
            prev = {}
        new = step(prev, ev, h, ts)
        if new is None:
            return
        who = identity(h, bool(prefix)) or identifier(prev.get("who"))
        if who:
            new["who"] = who
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(new, f)
        for _ in range(40):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:      # Familiar is reading it right now
                time.sleep(0.025)
    finally:
        for p in ([tmp] if os.path.exists(tmp) else []) + ([lk] if held else []):
            try:
                os.remove(p)
            except OSError:
                pass


def cleanup():
    old = time.time() - KEEP_SEC
    for name in os.listdir(SESSIONS):
        p = os.path.join(SESSIONS, name)
        try:
            if os.path.getmtime(p) < old:
                os.remove(p)
        except OSError:
            pass


def main():
    try:
        ts = started_ms()
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return
        h = json.loads(raw.decode("utf-8", "replace"))
        ev = h.get("hook_event_name") or ""
        if ev not in EVENTS:
            return
        prefix = ""
        if sys.argv[1:]:
            if sys.argv[1:] != ["--antigravity"] or not identifier(h.get("session_id")):
                return
            prefix = "antigravity-"
        record(h, ev, ts, prefix)
        if ev == "UserPromptSubmit":
            cleanup()
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
