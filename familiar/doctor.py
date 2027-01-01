"""Check a Familiar install and say what to fix.

python -m familiar.doctor

Read-only: it changes no files. It runs the installed hook once with an event the hook ignores, to prove
that the command Claude Code will run actually starts. Exits 1 when something needs fixing.
"""
import importlib, os, re, subprocess, sys, time

from . import hook, install
from .files import read_json
from .persona import MOODS, Persona, default_persona

OK, WARN, FAIL = "ok", "warn", "FAIL"
PROBE = b'{"hook_event_name": "FamiliarDoctor"}'      # not an event the hook knows, so it exits without writing
CODEX_PARTS = re.compile(r'& "([^"]+)" -I "([^"]+)"')
unquote = lambda s: s.replace("`$", "$").replace("``", "`")      # undo install.codex_entry's PowerShell quoting


def packages():
    out = []
    for mod, pip, need, why in (("PIL", "pillow", True, "drawing"), ("numpy", "numpy", True, "drawing"),
                                ("psutil", "psutil", False, "CPU and RAM columns show a dash without it"),
                                ("zstandard", "zstandard", False, "compressed OpenClaw events aren't counted without it")):
        try:
            importlib.import_module(mod)
            out.append((OK, "%s is installed" % pip))
        except ImportError:
            if need:
                out.append((FAIL, "%s is missing (needed for %s): pip install %s" % (pip, why, pip)))
            else:
                out.append((WARN, "%s is not installed: %s" % (pip, why)))
    return out


def config():
    """(checks, config dict or None when it can't be read)."""
    if not os.path.exists(install.CONFIG):
        return [(OK, "no config.json yet, so the defaults are used")], {}
    try:
        cfg = read_json(install.CONFIG)
    except (OSError, ValueError) as e:
        return [(FAIL, "%s has a mistake in it: %s" % (install.CONFIG, e))], None
    out = [(OK, "config.json reads cleanly")]
    for a in cfg.get("claude_accounts") or []:
        if not isinstance(a, dict) or not a.get("dir"):
            out.append((WARN, "a claude_accounts entry has no \"dir\": %r" % (a,)))
        elif not os.path.isdir(os.path.expanduser(a["dir"])):
            out.append((WARN, "Claude account %r: folder %s doesn't exist" % (a.get("label") or "?", a["dir"])))
    return out, cfg


def persona(cfg):
    folder = (cfg or {}).get("persona") or default_persona()
    try:
        p = Persona(os.path.expanduser(folder))
    except (OSError, ValueError, TypeError, AttributeError) as e:
        return [(FAIL, "can't load the persona in %s: %s" % (folder, e))]
    if not p.frames("idle"):
        return [(FAIL, "persona %s has no idle frames in %s" % (p.name, os.path.join(p.folder, "frames")))]
    missing = [m for m in MOODS if not p.frames(m)]
    if missing:
        return [(WARN, "persona %s has no art for %s, so those moods show idle" % (p.name, ", ".join(missing)))]
    return [(OK, "persona %s has all %d moods" % (p.name, len(MOODS)))]


def ours(settings, events):
    """{event: [Familiar's hook entries]} for the wanted events."""
    hooks = settings.get("hooks") if isinstance(settings.get("hooks"), dict) else {}
    found = {}
    for ev in events:
        for g in hooks.get(ev) or []:
            inner = g.get("hooks") if isinstance(g, dict) else None
            found.setdefault(ev, []).extend(h for h in (inner if isinstance(inner, list) else []) if install.ours(h))
    return {ev: hs for ev, hs in found.items() if hs}


def run_probe(h, codex=False):
    """Start the hook the way the client would, with an event it ignores. None when it ran, else the problem."""
    if codex:
        m = CODEX_PARTS.fullmatch(str(h.get("command") or ""))
        cmd = [unquote(m[1]), "-I", unquote(m[2])] if m else None
    elif isinstance(h.get("args"), list):
        cmd = [str(h.get("command"))] + [str(a) for a in h["args"]]
    else:
        return "it uses the old command format"
    if not cmd:
        return "the command can't be read"
    for path in (cmd[0], cmd[-1]):
        if not os.path.exists(path):
            return "%s doesn't exist (Python or Familiar moved?)" % path
    try:
        r = subprocess.run(cmd, input=PROBE, capture_output=True, timeout=20,
                           creationflags=0x08000000 if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "it didn't run: %s" % e
    return None if r.returncode == 0 else "it exited with %d" % r.returncode


def hooks(folder, codex=False):
    name = "hooks.json" if codex else "settings.json"
    path = os.path.join(folder, name)
    label = ("Codex " if codex else "Claude Code ") + path
    try:
        settings = read_json(path)
    except (OSError, ValueError) as e:
        return [(FAIL, "%s can't be read: %s" % (label, e))]
    events = install.CODEX_EVENTS if codex else install.EVENTS
    found = ours(settings, events)
    fix = "python -m familiar.install" + ("" if codex or folder == os.path.join(install.HOME, ".claude") else ' --dir "%s"' % folder)
    if not found:
        return [(FAIL, "%s: Familiar's hooks aren't installed. Run %s" % (label, fix))]
    out = []
    missing = [ev for ev in events if ev not in found]
    if missing:
        out.append((FAIL, "%s: no hook for %s. Run %s" % (label, ", ".join(missing), fix)))
    make = install.codex_entry if codex else install.entry
    stale = [ev for ev, hs in found.items() if any(h not in make(ev)["hooks"] for h in hs) or len(hs) > 1]
    if stale:
        out.append((WARN, "%s: hooks for %s differ from this install (another copy of Familiar, or older settings). Run %s"
                    % (label, ", ".join(stale), fix)))
    problem = run_probe(found[next(iter(found))][0], codex)
    if problem:
        out.append((FAIL, "%s: the hook can't start: %s. Run %s" % (label, problem, fix)))
    elif not out:
        out.append((OK, "%s: hooks installed and the hook runs" % label))
    else:
        out.append((OK, "%s: the hook runs" % label))
    if codex:
        out.append((OK, "in Codex, type /hooks and check that Familiar's hooks are trusted (Codex doesn't say outside the app)"))
    return out


def activity(now=None):
    now = now or time.time()
    try:
        times = [os.path.getmtime(os.path.join(hook.SESSIONS, n)) for n in os.listdir(hook.SESSIONS) if n.endswith(".json")]
    except OSError:
        times = []
    if not times:
        return [(WARN, "no hook events recorded yet. Start or continue a Claude Code session, then run this again")]
    mins = max(0, (now - max(times)) / 60)
    return [(OK, "last hook event %s ago" % ("%d min" % mins if mins < 120 else "%.0f h" % (mins / 60)))]


def checks():
    out = [(OK if sys.version_info >= (3, 10) else FAIL, "Python %d.%d at %s" % (sys.version_info[:2] + (sys.executable,)))]
    if os.name != "nt":
        out.append((WARN, "the window is Windows-only for now; hooks and data sources can still be checked"))
    out += packages()
    found, cfg = config()
    out += found
    out += persona(cfg)
    try:
        folders = install.folders([]) if cfg is not None else [os.path.join(install.HOME, ".claude")]
    except SystemExit:      # folders() exits on a config mistake, already reported above
        folders = [os.path.join(install.HOME, ".claude")]
    for folder in folders:
        out += hooks(folder)
    if (cfg or {}).get("codex") is not False:
        codex_home = os.environ.get("CODEX_HOME") or os.path.join(install.HOME, ".codex")
        if os.path.isdir(codex_home):
            out += hooks(codex_home, codex=True)
    out += activity()
    return out


def main():
    results = checks()
    for level, text in results:
        print("%-4s  %s" % (level, text))
    bad = sum(level == FAIL for level, _ in results)
    print("\n" + ("%d problem%s to fix." % (bad, "" if bad == 1 else "s") if bad else "Everything needed is in place."))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
