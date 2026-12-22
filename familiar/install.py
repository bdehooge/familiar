"""Wire (or unwire) the Familiar hooks into Claude Code's user settings.

python -m familiar.install               add hooks to your Claude Code folder and every account Familiar tracks
python -m familiar.install --dir PATH    only this Claude Code folder
python -m familiar.install --remove      remove only Familiar's hooks

Each settings.json is backed up first.
"""
import os, re, shutil, sys, time

from .files import read_json, write_json

HOME = os.path.expanduser("~")
CONFIG = os.path.join(HOME, ".familiar", "config.json")
HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook.py")
TOOL_EVENTS = ["PreToolUse", "PostToolUse", "PostToolUseFailure"]
EVENTS = ["UserPromptSubmit"] + TOOL_EVENTS + ["Notification", "Stop", "StopFailure", "Interrupt", "SessionEnd"]
OLD_COMMAND = re.compile(r'^"?[^"]*python[^"]*"? -m familiar\.hook\s*$', re.I)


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


def ours(h):
    if not isinstance(h, dict):
        return False
    args = h.get("args")
    if isinstance(args, list):
        path = str(args[-1]).replace("\\", "/").lower() if args else ""
        return len(args) == 2 and args[0] == "-I" and path.endswith("/familiar/hook.py")
    return bool(OLD_COMMAND.match(str(h.get("command") or "")))


def strip(settings):
    """Remove Familiar's own hooks and leave everything else exactly as it was."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return settings
    for ev in list(hooks):
        if not isinstance(hooks[ev], list):
            continue
        groups, changed = [], False
        for g in hooks[ev]:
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


def update(folder, remove=False):
    path = os.path.join(folder, "settings.json")
    before = raw(path)
    if before is None and remove:
        return
    s = strip(read_json(path))
    if not remove:
        hooks = s.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError('"hooks" is not an object')
        for ev in EVENTS:
            hooks.setdefault(ev, []).append(entry(ev))
    if before is not None:
        bak = path + ".bak-familiar-" + time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, bak)
        print("backup:", bak)
    if raw(path) != before:
        raise ValueError("it changed while Familiar was working on it; run this again")
    write_json(path, s)
    print("removed Familiar's hooks from" if remove else "installed hooks in", path)


def main():
    failed = False
    for d in folders(sys.argv):
        try:
            update(d, "--remove" in sys.argv)
        except (OSError, ValueError, AttributeError) as e:
            failed = True
            print("left %s unchanged: %s" % (os.path.join(d, "settings.json"), e))
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
