"""Persona packs: a folder with persona.json and frames/<mood>_<n>.png.

Moods are fixed slots the app knows how to trigger. A pack can leave any out; missing moods fall back
to 'idle'. Frame 0 is the base pose; frames 1..N are the animation loop (N is usually 9, from a 3x3 sheet).
"""
import glob, json, os, re

MOODS = {
    "idle":  "nothing happening",
    "sleep": "you've been away a while (or it's late)",
    "happy": "Claude Code just finished, or you booped it",
    "alert": "a plugin raised a real problem, or the GPU is hot",
    "think": "Claude Code is thinking, reading or searching",
    "work":  "Claude Code is running commands or editing files",
    "wait":  "Claude Code is waiting on you (permission or input)",
    "sad":   "your Claude usage window is (nearly) used up",
    "gpu":   "the GPU is busy (games, renders, local models)",
}

DEFAULT_PHRASES = {
    "think": ["Thinking"], "read": ["Reading"], "shell": ["Running commands"], "edit": ["Editing"],
    "web": ["Browsing"], "agent": ["Delegating"], "memory": ["Remembering"], "media": ["Drawing"], "wait": ["Waiting on you"],
}


def default_persona():
    """The bundled persona: inside the package when installed, next to it in a git checkout."""
    here = os.path.dirname(os.path.abspath(__file__))
    found = [os.path.join(d, "personas", "orion9") for d in (here, os.path.dirname(here))]
    return next((p for p in found if os.path.exists(os.path.join(p, "persona.json"))), found[-1])


def positive(v, default):
    """v as a usable positive number, else the default."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return v if 0 < v < 1000 else default


def find_personas(folders):
    """[(name, folder)] of every persona directly inside the given folders, sorted by name. Broken ones are left out."""
    out, seen = [], set()
    for root in folders:
        for cfg in sorted(glob.glob(os.path.join(glob.escape(root), "*", "persona.json"))):
            folder = os.path.dirname(os.path.abspath(cfg))
            key = os.path.normcase(os.path.realpath(folder))
            if key in seen:
                continue
            seen.add(key)
            try:
                p = Persona(folder)
                if p.frames("idle"):
                    out.append((str(p.name), folder))
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return sorted(out, key=lambda x: x[0].lower())


class Persona:
    def __init__(self, folder):
        self.folder = os.path.abspath(folder)
        with open(os.path.join(self.folder, "persona.json"), encoding="utf-8-sig") as f:
            self.cfg = json.load(f)
        self.name = self.cfg.get("name", os.path.basename(self.folder))
        self.phrases = dict(DEFAULT_PHRASES, **{k: v for k, v in self.cfg.get("working_phrases", {}).items() if v})
        self.done = self.cfg.get("done_phrases") or ["Done."]
        self.boops = self.cfg.get("boops") or ["Hi."]
        self.quips = self.cfg.get("quips") or []
        self.late = self.cfg.get("late_night") or []
        self.greeting = self.cfg.get("greeting") or (self.name + " is here. Right-click for options.")
        self.frame_sec = {m: positive(v, 0.25) for m, v in (self.cfg.get("frame_sec") or {}).items()}
        self.scale = positive(self.cfg.get("scale"), 0.5)
        # Optional playing order per mood, as frame numbers: repeat one to hold it, so a blink can be quick
        self.frame_order = {m: v for m, v in (self.cfg.get("frame_order") or {}).items()
                            if isinstance(v, list) and v and all(type(i) is int and i >= 0 for i in v)}

    def frames(self, mood):
        """Sorted frame paths for a mood: [base, anim1..animN]."""
        fdir = os.path.join(self.folder, "frames")
        files = glob.glob(os.path.join(fdir, mood + "_*.png"))
        key = lambda p: int(re.search(r"_(\d+)\.png$", p).group(1))
        return sorted([p for p in files if re.search(r"_(\d+)\.png$", p)], key=key)
