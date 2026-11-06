"""Wire (or unwire) the Familiar hooks into Claude Code's user settings.

python -m familiar.install            add hooks to ~/.claude/settings.json (backup first)
python -m familiar.install --remove   remove only Familiar's hooks
python -m familiar.install --settings-file familiar-hooks.json
                                      write a standalone hooks file for `claude --settings familiar-hooks.json`;
                                      ~/.claude/settings.json is not read or modified
"""
import json, os, shutil, sys, time

SETTINGS = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
EVENTS = ["UserPromptSubmit", "PreToolUse", "Notification", "Stop"]
MARK = "familiar.hook"


def command():
    py = sys.executable.replace("python.exe", "pythonw.exe") if os.name == "nt" else sys.executable
    if not os.path.exists(py):
        py = sys.executable
    return '"%s" -m familiar.hook' % py


def load():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def strip(settings):
    hooks = settings.get("hooks", {})
    for ev in list(hooks):
        groups = []
        for g in hooks[ev]:
            g = dict(g, hooks=[h for h in g.get("hooks", []) if MARK not in h.get("command", "")])
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[ev] = groups
        else:
            del hooks[ev]
    if not hooks:
        settings.pop("hooks", None)
    return settings


def hooks_block():
    hooks = {}
    for ev in EVENTS:
        entry = {"hooks": [{"type": "command", "command": command(), "timeout": 5}]}
        if ev == "PreToolUse":
            entry["matcher"] = "*"
        hooks[ev] = [entry]
    return hooks


def write_settings_file(path):
    """Write {"hooks": ...} to its own file. Refuses to overwrite a file that isn't a Familiar hooks file."""
    path = os.path.abspath(path)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            if MARK not in f.read():
                raise SystemExit("refusing to overwrite %s: it is not a Familiar hooks file" % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"hooks": hooks_block()}, f, indent=2)
    return path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--settings-file" in argv:
        i = argv.index("--settings-file")
        if "--remove" in argv or i + 1 >= len(argv) or argv[i + 1].startswith("--"):
            raise SystemExit("usage: python -m familiar.install --settings-file <path>   (not combinable with --remove)")
        path = write_settings_file(argv[i + 1])
        print("wrote", path)
        print('start Claude Code with:  claude --settings "%s"' % path)
        return
    remove = "--remove" in argv
    s = load()
    if os.path.exists(SETTINGS):
        bak = SETTINGS + ".bak-familiar-" + time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(SETTINGS, bak)
        print("backup:", bak)
    s = strip(s)
    if not remove:
        hooks = s.setdefault("hooks", {})
        for ev, groups in hooks_block().items():
            hooks.setdefault(ev, []).extend(groups)
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    print("removed Familiar hooks" if remove else "installed hooks for " + ", ".join(EVENTS))


if __name__ == "__main__":
    main()
