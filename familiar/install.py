"""Wire (or unwire) the Familiar hooks into Claude Code and Codex.

python -m familiar.install               add hooks to Claude Code accounts and Codex if present
python -m familiar.install --dir PATH    only this Claude Code folder
python -m familiar.install --remove      remove only Familiar's hooks

Existing files are backed up first.
"""
import copy, os, re, shutil, sys, time

from .files import read_json, write_json

HOME = os.path.expanduser("~")
CONFIG = os.path.join(HOME, ".familiar", "config.json")
HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook.py")
TOOL_EVENTS = ["PreToolUse", "PostToolUse", "PostToolUseFailure"]
EVENTS = ["UserPromptSubmit"] + TOOL_EVENTS + ["Notification", "Stop", "StopFailure", "Interrupt", "SessionEnd"]
CODEX_EVENTS = ["UserPromptSubmit", "PreToolUse", "PostToolUse", "PermissionRequest", "Stop", "Interrupt", "SessionEnd"]
PYTHON = re.compile(r'pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?', re.I)
OLD_COMMAND = re.compile(r'("[^"]+"|[^\s"]+) -m familiar\.hook\s*', re.I)
CODEX_COMMAND = re.compile(r'& "([^"]+)" -I "[^"]*[\\/]familiar[\\/]hook\.py"', re.I)


def python():
    if os.name == "nt":
        w = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(w):
            return w
    return sys.executable


def entry(ev):
    """No shell and a full path, so it runs the same way everywhere and always runs Familiar's own file."""
    h = {"type": "command", "command": python(), "args": ["-I", HOOK], "timeout": 5, "onFailure": "continue"}
    if ev in TOOL_EVENTS:
        h["async"] = True      # don't make every tool call wait for Python to start
        return {"matcher": "*", "hooks": [h]}
    return {"hooks": [h]}


def codex_entry(ev):
    # PowerShell needs & to run a quoted path.
    quote = lambda path: path.replace("`", "``").replace("$", "`$")
    cmd = '& "%s" -I "%s"' % (quote(python()), quote(HOOK))
    h = {"type": "command", "command": cmd, "timeout": 3 if ev in ("Interrupt", "SessionEnd") else 5}
    if ev in TOOL_EVENTS:
        h["async"] = True
        return {"matcher": "*", "hooks": [h]}
    return {"hooks": [h]}


def ours(h):
    if not isinstance(h, dict) or h.get("type", "command") != "command":
        return False
    cmd, args = str(h.get("command") or ""), h.get("args")
    if isinstance(args, list):
        path = str(args[-1]).replace("\\", "/").lower() if args else ""
        if len(args) != 2 or args[0] != "-I" or not path.endswith("/familiar/hook.py"):
            return False
    else:
        match = OLD_COMMAND.fullmatch(cmd) or CODEX_COMMAND.fullmatch(cmd)
        if not match:
            return False
        cmd = match[1].strip('"')
    return bool(PYTHON.fullmatch(cmd.replace("\\", "/").split("/")[-1]))


def strip(settings, wanted=None):
    """Keep correct Codex groups in place. Moving one invalidates its trust."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict) or not hooks:
        return settings
    for ev in list(hooks):
        if not isinstance(hooks[ev], list):
            continue
        groups, changed = [], False
        for g in hooks[ev]:
            if wanted and ev in wanted and g == wanted[ev]:
                groups.append(wanted.pop(ev))
                continue
            inner = g.get("hooks") if isinstance(g, dict) else None
            if isinstance(inner, list) and any(ours(h) for h in inner):
                changed = True
                rest = [h for h in inner if not ours(h)]
                if rest:
                    groups.append(dict(g, hooks=rest))
            else:
                groups.append(g)
        if groups:
            hooks[ev] = groups
        elif changed:
            del hooks[ev]
    if not hooks:
        settings.pop("hooks")
    return settings


def folders(argv):
    """Claude Code folders to change: --dir, else the normal one plus every account in Familiar's config."""
    if "--dir" in argv:
        i = argv.index("--dir") + 1
        if i >= len(argv):
            sys.exit("--dir needs a folder")
        return [os.path.abspath(os.path.expanduser(argv[i]))]
    found = [os.path.join(HOME, ".claude"), os.environ.get("CLAUDE_CONFIG_DIR")]
    try:
        accounts = read_json(CONFIG).get("claude_accounts") or []
    except ValueError as e:
        sys.exit("%s has a mistake in it: %s" % (CONFIG, e))
    found += [a.get("dir") for a in accounts if isinstance(a, dict)]
    out, seen = [], set()
    for i, d in enumerate(found):
        d = d and os.path.abspath(os.path.expanduser(d))
        if d and (i == 0 or os.path.isdir(d)) and os.path.realpath(d) not in seen:
            seen.add(os.path.realpath(d))
            out.append(d)
    return out


def raw(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def update(folder, remove=False, codex=False):
    path = os.path.join(folder, "hooks.json" if codex else "settings.json")
    before = raw(path)
    if before is None and remove:
        return
    s = read_json(path)
    original = copy.deepcopy(s) if codex else None
    events, make = (CODEX_EVENTS, codex_entry) if codex else (EVENTS, entry)
    wanted = {} if remove else {ev: make(ev) for ev in events}
    strip(s, wanted if codex else None)
    if not remove:
        hooks = s.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError('"hooks" is not an object')
        for ev, group in wanted.items():
            hooks.setdefault(ev, []).append(group)
    if s == original:
        return
    if before is not None:
        bak = path + ".bak-familiar-" + time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, bak)
        print("backup:", bak)
    if raw(path) != before:
        raise ValueError("it changed while Familiar was working on it; run this again")
    write_json(path, s)
    print("removed Familiar's hooks from" if remove else "installed hooks in", path)
    if codex and not remove:
        print("Open Codex, type /hooks and trust Familiar's hooks.")


def main():
    failed = False
    remove = "--remove" in sys.argv
    targets = [(d, False) for d in folders(sys.argv)]
    if "--dir" not in sys.argv and (remove or read_json(CONFIG).get("codex") is not False):
        home = os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex")
        if os.path.isdir(home):
            targets.append((home, True))
    for d, codex in targets:
        try:
            update(d, remove, codex)
        except (OSError, ValueError, AttributeError) as e:
            failed = True
            print("left %s unchanged: %s" % (os.path.join(d, "hooks.json" if codex else "settings.json"), e))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
