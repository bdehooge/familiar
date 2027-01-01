"""Normalize hook and OpenClaw metadata into the persona's activity vocabulary."""

TOOL_KINDS = [
    ("read", ("Read", "Grep", "Glob", "LS", "NotebookRead", "view_image", "read_file", "view_file", "list_dir",
              "grep_search", "find_by_name", "sessions_history", "sessions_search")),
    ("shell", ("Bash", "PowerShell", "exec", "process", "terminal", "shell", "shell_command", "exec_command",
               "gateway_exec", "run_terminal_cmd", "write_stdin", "run_command", "run_shell_command", "execute_command", "send_command_input")),
    ("edit", ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch", "edit_file", "write_file", "write_to_file",
              "create_file", "patch", "apply_diff", "multi_edit", "str_replace", "replace", "replace_string_in_file",
              "replace_file_content", "multi_replace_file_content", "gateway_edit", "gateway_write", "gateway_apply_patch")),
    ("web", ("search_web", "read_url_content", "WebFetch", "WebSearch", "web_fetch", "web_search", "browser")),
    ("agent", ("Agent", "Task", "sessions_spawn", "sessions_send", "subagents", "Workflow")),
    ("memory", ("memory_search", "memory_get")),
    ("media", ("image_generate", "music_generate", "video_generate")),
]
WORK_KINDS = ("shell", "edit")
ACTIONS = {"think": "thinking", "read": "reading", "shell": "running a command", "edit": "editing", "web": "browsing",
           "agent": "delegating", "memory": "checking memory", "media": "making media", "wait": "waiting on you"}


def tool_kind(name, kinds=TOOL_KINDS):
    """Match the whole tool name after a namespace such as mcp__server__ or functions."""
    if isinstance(name, str):
        base = name.rsplit("__", 1)[-1].rsplit(".", 1)[-1].rsplit(":", 1)[-1].lower()
        for kind, aliases in kinds:
            if any(base == alias.lower() for alias in aliases):
                return kind
    return "think"


def claude_name(label):
    return "Claude" if label.upper() == "CLAUDE" else "Claude (%s)" % label


def identity(provider, profile=None):
    """OpenClaw's "provider" or "provider@profile" in lower case. Only looked up, never shown."""
    provider = provider.strip().lower() if isinstance(provider, str) else ""
    profile = profile.strip().lower() if isinstance(profile, str) else ""
    return provider + "@" + profile if provider and profile.startswith(provider + ":") else provider


def model_identity(ref):
    """Identity from an OpenClaw model reference: provider/model or provider/model@profile."""
    provider, slash, model = ref.partition("/") if isinstance(ref, str) else ("", "", "")
    return identity(provider, model.partition("@")[2]) if slash else ""


MAX_SESSIONS = 10


def sessions_of(live):
    """Every live session, flattening states that merge() already combined: waiting first, then the newest."""
    out = []
    for s in live:
        if isinstance(s.get("sessions"), list):
            out.extend(s["sessions"])
        else:
            out.append({"who": s.get("who"), "kind": "wait" if s.get("waiting") else s["kind"], "at": s["at"],
                        "waiting": bool(s.get("waiting"))})
    return sorted(out, key=lambda s: (not s["waiting"], -s["at"]))[:MAX_SESSIONS]


def session_lines(sessions, name, now):
    """Menu lines for the session list. name(who) gives the agent's display name or None."""
    lines = []
    for s in sessions:
        line = "%s: %s" % (name(s.get("who")) or "An agent", ACTIONS.get(s["kind"], "working"))
        quiet = int((now - s["at"]) // 60)
        if quiet >= 1 and not s["waiting"]:
            line += ", quiet for %d min" % quiet
        lines.append(line)
    return lines


def merge(*states):
    """Waiting wins, otherwise show the most recent live session. Times here are seconds."""
    waiting = sum(s.get("waiting", 0) for s in states)
    live = [s for s in states if s.get("kind")]
    latest = max(live, default={}, key=lambda s: (s["at"], s["kind"] in WORK_KINDS))
    speaker = max((s for s in live if s.get("waiting")), default=latest, key=lambda s: s["at"])
    return {"kind": "wait" if waiting else latest.get("kind"), "at": latest.get("at", 0), "waiting": waiting,
            "who": speaker.get("who"), "active": sorted({w for s in live for w in s.get("active") or [s.get("who")] if w}),
            "flash": any(s.get("flash") for s in states), "sessions": sessions_of(live),
            "stopped": max((s.get("stopped", 0) for s in states), default=0)}


WRITER_MS, TOOL_MS = 300_000, 30_000

# GLOB lets SQLite use the session_key index. Limit candidates before inspecting JSON.
WRITERS = """
    WITH recent AS (
        SELECT session_key FROM session_nodes
        WHERE (session_key = 'agent:main:main' OR session_key GLOB 'agent:main:subagent:?*')
          AND session_key || ':' NOT LIKE '%:cron:%'
          AND updated_at BETWEEN ? AND ?
        ORDER BY session_key = 'agent:main:main' DESC, updated_at DESC LIMIT 32
    )
    SELECT current_session_id, updated_at,
           substr(coalesce(CASE WHEN json_type(entry_json,'$.providerOverride')='text'
               THEN nullif(trim(json_extract(entry_json,'$.providerOverride')),'') END,
               CASE WHEN json_type(entry_json,'$.modelProvider')='text' THEN json_extract(entry_json,'$.modelProvider') END), 1, 128),
           CASE WHEN json_type(entry_json,'$.authProfileOverride')='text' THEN substr(json_extract(entry_json, '$.authProfileOverride'), 1, 128) END
    FROM session_nodes
    WHERE session_key IN recent
      AND length(current_session_id) BETWEEN 1 AND 256
      AND CASE WHEN length(CAST(entry_json AS BLOB)) <= 65536 AND json_valid(entry_json)
               THEN json_type(entry_json, '$.activeWriterRunId') = 'text'
                    AND trim(json_extract(entry_json, '$.activeWriterRunId')) != ''
                    AND coalesce(json_extract(entry_json, '$.status'), '') NOT IN ('done','failed','killed','timeout','interrupted')
                    AND json_extract(entry_json, '$.archivedAt') IS NULL
                    AND json_extract(entry_json, '$.endedAt') IS NULL
                    AND json_extract(entry_json, '$.activeWriterRunId') != coalesce(json_extract(entry_json, '$.lastRunId'), '') END
"""

# Select the newest sequence before checking its age, role or compression. Only the
# timestamp and tool name cross into Python, even when content includes text/arguments.
LATEST = """
    WITH latest AS (
        SELECT created_at, CASE WHEN message_role = 'assistant' AND length(CAST(event_json AS BLOB)) <= 65536
            THEN event_json END AS body
        FROM transcript_events WHERE session_id = ? ORDER BY seq DESC LIMIT 1
    )
    SELECT created_at, CASE WHEN created_at >= ? AND json_valid(body)
        AND json_extract(body, '$.message.stopReason') = 'toolUse' THEN (
            SELECT json_extract(part.value, '$.name') FROM json_each(body, '$.message.content') AS part
            WHERE part.type = 'object' AND json_extract(part.value, '$.type') IN ('toolCall','toolUse','functionCall')
              AND json_type(part.value, '$.name') = 'text' AND length(json_extract(part.value, '$.name')) <= 256
            LIMIT 1
        ) END
    FROM latest WHERE created_at BETWEEN ? AND ?
"""


def openclaw(db, now):
    """A fresh writer is busy even during assistant 'stop' progress. Only hooks confirm success."""
    db.set_progress_handler(lambda: 1, 100_000)      # also bound scans if an index is missing
    db.execute("BEGIN")      # consistent snapshot of writers and events
    ms = int(now * 1000)
    live = []
    for sid, updated, provider, profile in db.execute(WRITERS, (ms - 3600000, ms + 100)):
        latest = db.execute(LATEST, (sid, ms - TOOL_MS, ms - WRITER_MS, ms + 100)).fetchone()
        at, name = latest or (updated, None)
        seen = max(at, updated)
        if ms - seen <= WRITER_MS:
            live.append({"kind": tool_kind(name), "at": seen / 1000, "who": identity(provider, profile)})
    return merge(*live)
