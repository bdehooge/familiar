"""Familiar: a desktop companion that shows what Claude Code is doing, in your persona's voice.

python -m familiar [--persona PATH]      (config: ~/.familiar/config.json)
Left-drag moves it, left-click boops it, Ctrl+wheel resizes it, right-click opens the menu. Hides over fullscreen apps.
"""
import ctypes, ctypes.wintypes as W, datetime, json, math, os, random, sys, threading, time, traceback, urllib.error
import numpy as np
from PIL import Image

from . import files, hook, render, sources, startup, tray
from .activity import ACTIONS, TOOL_KINDS, WORK_KINDS, merge, session_lines  # noqa: F401 (TOOL_KINDS: tests read app.TOOL_KINDS)
from .persona import MOODS, Persona, default_persona, find_personas
from . import win32 as w32
from .win32 import user32, gdi32, kernel32

HOME = os.path.expanduser("~")
CFG_DIR = os.path.join(HOME, ".familiar")
CFG = os.path.join(CFG_DIR, "config.json")
LOGF = os.path.join(CFG_DIR, "familiar.log")
USAGE = os.path.join(CFG_DIR, "usage.json")      # last reading per account, so a restart neither forgets nor asks again
CH_STATS, CH_BARE = 470, 360
GPU_BUSY, HOT_C, COOL_C, SAD_PCT = 60, 83, 78, 95
SIZES, SIZE_MIN, SIZE_MAX, SIZE_ID = (75, 100, 125, 150, 175, 200, 250), 0.5, 3.0, 20      # SIZE_ID: menu ids
PERSONA_ID, MAX_PERSONAS = 100, 40
USAGE_SEC, BACKOFF_SEC, RENEW_SEC, LOCAL_SEC = 300, 1200, 1800, 30      # the usage endpoint rate-limits hard, so poll gently


def clamp_size(v):
    try:
        return min(SIZE_MAX, max(SIZE_MIN, float(v)))
    except (TypeError, ValueError):
        return 1.0


def resized_pos(x, y, old, new, work):
    """Top-left after a resize: keep the feet (bottom centre) in place, then keep it inside the work area."""
    (w0, h0), (w1, h1), (l, t, r, b) = old, new, work
    nx, ny = x + (w0 - w1) // 2, y + h0 - h1
    return max(l, min(nx, r - w1)), max(t, min(ny, b - h1))


def clamp_pos(x, y, size, work):
    """Top-left moved just enough to be inside the work area."""
    (w, h), (l, t, r, b) = size, work
    return max(l, min(x, r - w)), max(t, min(y, b - h))


def covers(rect, mon, resizable, maximized):
    """True for a fullscreen window. An ordinary maximized window also fills the screen when the taskbar auto-hides."""
    return rect[0] <= mon[0] and rect[1] <= mon[1] and rect[2] >= mon[2] and rect[3] >= mon[3] and not (resizable and maximized)


def alert_ids(alerts):
    """One id per alert; each ! is a step up in severity, so a dismissed warning comes back when it gets worse."""
    return [a["id"] + "!" * (2 if a.get("level") == "CRIT" else 1 if a.get("alarm") else 0) for a in alerts]


def undismissed(alerts, dismissed):
    known = set(dismissed.split(","))
    return [a for a, k in zip(alerts, alert_ids(alerts)) if not any(k + "!" * n in known for n in range(3))]


def log(msg):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        if os.path.exists(LOGF) and os.path.getsize(LOGF) > 1000000:
            os.replace(LOGF, LOGF + ".old")
        with open(LOGF, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + msg + chr(10))
    except Exception:
        pass


def fatal(msg):
    """Familiar has no console, so a problem that stops it from starting needs a message box."""
    log("fatal " + msg)
    user32.MessageBoxW(None, msg + "\n\nLog: " + LOGF, "Familiar can't start", 0x10)


def load_sprites(persona):
    """Frame files per mood. ValueError when there is nothing to show."""
    sprites = {m: persona.frames(m) for m in MOODS}
    sprites = {m: files for m, files in sprites.items() if files}
    if "idle" not in sprites:
        raise ValueError("This persona has no idle frames: " + persona.folder)
    return sprites


class Poller(threading.Thread):
    daemon = True

    def __init__(self, plugins, accounts, codex=True, openclaw=True):
        super().__init__()
        self.codex, self.openclaw = codex, openclaw
        self.plugins, self.accounts, self.lock = plugins, accounts, threading.Lock()
        self.data = {"system": None, "claude": [{"label": a["label"]} for a in accounts], "codex": None, "antigravity": None, "tokens": None, "err": None, "alerts": None}      # alerts: None until the first poll
        self.last_alerts, self.plugin_err = {}, {}
        self.last_activity = {}
        self.saved = self.load_saved()

    def load_saved(self):
        """Show the last readings straight away, greyed out until they are refreshed."""
        try:
            saved = files.read_json(USAGE)
        except (OSError, ValueError):
            return {}
        for a, row in zip(self.accounts, self.data["claude"]):
            s = saved.get(a["dir"])
            if isinstance(s, dict) and time.time() - s.get("at", 0) < 86400:
                row.update(five=s.get("five"), week=s.get("week"), stale=time.time() - s["at"] > 2 * USAGE_SEC)
        return saved

    def put(self, **kw):
        with self.lock:
            self.data = dict(self.data, **kw)

    def _saved_at(self, folder, now):
        s = self.saved.get(folder)
        at = s.get("at") if isinstance(s, dict) else None
        if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) and 0 < at <= now + 5:
            return float(at)
        return 0.0

    def _set_claude_row(self, i, row):
        with self.lock:
            rows = list(self.data["claude"])
            rows[i] = row
            self.data = dict(self.data, claude=rows)

    def _local_claude(self, a, state, now):
        if not self.openclaw:
            return None
        local = sources.claude_limits_usage(a["dir"], max_age=2 * USAGE_SEC, now=now)
        if not local:
            return None
        known_at = max(state.get("at", 0.0), self._saved_at(a["dir"], now))
        return local if local["at"] > known_at else None

    def _apply_claude(self, i, a, state, reading, at, now, from_local):
        row = {"label": a["label"], "five": reading.get("five"), "week": reading.get("week"), "stale": False}
        state["at"], state["error"], state["http_err"] = at, None, False
        if from_local:
            next_due = min(now + USAGE_SEC, at + 2 * USAGE_SEC)
            state["next"] = max(state.get("next", 0), next_due)
        else:
            state["limited"], state["backoff_until"] = 0, 0
            state["next"] = now + USAGE_SEC
        self.saved[a["dir"]] = {"at": at, "five": row["five"], "week": row["week"]}
        try:
            files.write_json(USAGE, self.saved)
        except OSError:
            pass
        self._set_claude_row(i, row)

    def poll_account(self, i, state):
        """Refresh one account's row. Prefer fresh local Limits data; on failure keep last numbers, marked stale."""
        a, now, row = self.accounts[i], time.time(), dict(self.data["claude"][i])
        if not state:      # first time since the start: a recent saved reading is good enough
            saved_at = self._saved_at(a["dir"], now)
            state["at"] = saved_at
            state["next"] = saved_at + USAGE_SEC if saved_at else 0
            if now < state["next"] <= now + USAGE_SEC:
                state["local_next"] = now + LOCAL_SEC
                local = self._local_claude(a, state, now)
                if local:
                    self._apply_claude(i, a, state, local, local["at"], now, from_local=True)
                return
        if now < state.get("next", 0):
            # During HTTP backoff or transient errors, pick up fresh local Limits data without spamming disk or HTTP.
            if not self.openclaw or not (now < state.get("backoff_until", 0) or state.get("http_err")):
                return
            if now < state.get("local_next", 0):
                return
            state["local_next"] = now + LOCAL_SEC
            local = self._local_claude(a, state, now)
            if local:
                self._apply_claude(i, a, state, local, local["at"], now, from_local=True)
            elif (row.get("five") or row.get("week")) and not row.get("stale") and state.get("at") and now - state["at"] > 2 * USAGE_SEC:
                row["stale"] = True
                self._set_claude_row(i, row)
            return

        state["local_next"] = now + LOCAL_SEC
        local = self._local_claude(a, state, now)
        if local:
            self._apply_claude(i, a, state, local, local["at"], now, from_local=True)
            return

        state["next"] = now + USAGE_SEC
        renew = a["renew"] and now >= state.get("renew", 0)
        if renew and self.needs_login(a, now):
            state["renew"] = now + RENEW_SEC      # set first, so a renewal that hangs isn't tried again right away
        try:
            got = sources.claude_usage(a["dir"], renew)
            self._apply_claude(i, a, state, got, now, now, from_local=False)
            return
        except Exception as e:
            if isinstance(e, sources.LoginError):
                note = str(e)
                state["http_err"] = False
                if not e.rejected:
                    state["next"] = now + 30      # local file check only: notice a new sign-in quickly
            else:
                note = "usage unavailable"
                state["http_err"] = True
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                    state["limited"] = state.get("limited", 0) + 1      # keep getting refused: wait 20, 40, then 60 min
                    backoff = now + BACKOFF_SEC * min(state["limited"], 3)
                    state["next"] = state["backoff_until"] = backoff
            row.update(note=note, stale=True)
            if state.get("error") != str(e):      # log each new problem once
                state["error"] = str(e)
                log("claude usage %s: %s" % (a["label"], str(e)[:200]))
        self._set_claude_row(i, row)

    @staticmethod
    def needs_login(a, now=None):
        try:
            return sources._expired(sources._claude_login(a["dir"]), now=now)
        except sources.LoginError:
            return False

    def poll_codex(self, state):
        """Like poll_account: keep the last numbers but grey them out, and log each new problem once."""
        now = time.time()
        if now < state.get("next", 0):
            return
        state["next"] = now + USAGE_SEC
        try:
            self.put(codex=sources.codex_usage())
            state["error"] = None
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                state["next"] = now + BACKOFF_SEC
            if self.data["codex"]:
                self.put(codex=dict(self.data["codex"], stale=True))
            if state.get("error") != str(e):
                state["error"] = str(e)
                log("codex usage: " + str(e)[:200])

    def poll_alerts(self):
        """All plugins' alerts. A plugin that fails keeps its last alerts: no answer doesn't mean all clear."""
        out = []
        for i, p in enumerate(self.plugins):
            try:
                self.last_alerts[i] = p.alerts()
                self.plugin_err[i] = None
            except Exception as e:
                if self.plugin_err.get(i) != repr(e):
                    self.plugin_err[i] = repr(e)
                    log("plugin " + traceback.format_exc())
            out += self.last_alerts.get(i, [])
        return out

    def usage_loop(self):
        """Plan usage on its own thread: a login renewal can take a while and must not freeze the hardware table."""
        states, codex = [{} for _ in self.accounts], {}
        while True:
            for i, st in enumerate(states):
                try:
                    self.poll_account(i, st)
                except Exception:
                    log("claude " + traceback.format_exc())
            if self.codex:
                self.poll_codex(codex)
            time.sleep(5)

    def poll_activity(self):
        now = time.monotonic()
        readers = [sources.claude_code]
        if self.openclaw:
            readers.extend((sources.openclaw_activity, sources.subagent_activity))
        for read in readers:
            try:
                state = read()
            except Exception:
                continue  # one broken data source must not stop the other activity readers
            if state is not None:
                self.last_activity[read] = (now, state)
        # Briefly bridge a sharing violation or a locked DB, independently for each source.
        self.put(activity=merge(*(s for at, s in self.last_activity.values() if now - at < 5)))

    def activity_loop(self):
        while True:
            self.poll_activity()
            time.sleep(1)

    def run(self):
        threading.Thread(target=self.activity_loop, daemon=True).start()
        threading.Thread(target=self.usage_loop, daemon=True).start()
        next_tokens = 0
        while True:
            d = {}
            try:
                d["system"] = sources.system()
            except Exception:
                log("system " + traceback.format_exc())
            now = time.time()
            if now >= next_tokens:
                next_tokens = now + 60
                d["antigravity"] = sources.antigravity_usage() if self.openclaw else None
                try:
                    d["tokens"] = sources.tokens_today([a["dir"] for a in self.accounts] + [sources.CLAUDE_DIR], codex=self.codex,
                                                       openclaw=self.openclaw)
                except Exception:
                    pass
            d["alerts"] = self.poll_alerts()
            self.put(**d)
            time.sleep(5)


class Familiar:
    agents, account_ids = {}, []

    def __init__(self, persona, cfg):
        self.p, self.cfg = persona, cfg
        self.sprites, self.scaled = load_sprites(persona), {}      # frame files per mood; frames scaled on first use
        self.drag, self.accounts = None, sources.claude_accounts(cfg)
        self.agents = sources.known_agents(cfg, self.accounts)      # once: it resolves folder paths
        self.account_ids = [hook.account_id(a["dir"]) for a in self.accounts]
        self.show_stats = cfg.get("stats", True)
        # Hardware table: "auto" (default) shows it once a CPU sensor source (Afterburner / LibreHardwareMonitor)
        # is found; true/false pins it. The usage rows below it always show with the footer.
        self.hardware = cfg.get("hardware", "auto")
        self.dismissed = cfg.get("dismissed", "")
        self.place()
        self.mood, self.mood_t0 = "idle", time.time()
        self.bubble, self.bubble_until = "", 0.0
        self.react_until = 0.0
        self.hidden_until, self.shown, self.last_key, self.tray = 0.0, False, None, None
        self.prev = {"alert": "", "hot": False}
        self.blit_failed, self.last_error, self.cfg_warned = False, None, False
        self.sessions = {"kind": None, "waiting": 0, "stopped": 0.0}
        self.cc = {"working": False, "kind": "think", "since": 0.0, "next_say": 0.0}
        self.next_quip = time.time() + random.uniform(20 * 60, 40 * 60)
        self.next_late = 0.0
        self.poller = Poller(load_plugins(cfg), self.accounts, cfg.get("codex", True) is not False, cfg.get("openclaw", True) is not False)
        self.poller.start()

    def load(self, f):
        im = Image.open(f).convert("RGBA")
        k = self.p.scale * self.k()
        return im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)

    def sprite(self):
        f = self.sprites[self.mood][self.frame()]
        if f not in self.scaled:
            self.scaled[f] = self.load(f)
        return self.scaled[f]

    def personas(self):
        """Personas to offer in the menu: the included ones, ~/.familiar/personas, and those next to the current one."""
        return find_personas([os.path.dirname(default_persona()), os.path.join(CFG_DIR, "personas"), os.path.dirname(self.p.folder)])[:MAX_PERSONAS]

    def switch_persona(self, folder):
        """Change persona without a restart. Everything is loaded first, so a broken one leaves the current pet alone."""
        try:
            persona = Persona(folder)
            sprites = load_sprites(persona)
            for files_ in sprites.values():
                with Image.open(files_[0]) as im:
                    im.load()
        except Exception as e:
            log("switch persona %s: %s" % (folder, e))
            self.say("I couldn't load that persona, so I'm staying.", 6)
            return False
        self.p, self.sprites, self.scaled = persona, sprites, {}
        self.mood, self.mood_t0, self.last_key = "idle", time.time(), None
        self.say(persona.greeting, 6)
        if getattr(self, "tray", None):
            self.tray.update(self.tray_icon(), persona.name)
        self.save(persona=persona.folder.replace("\\", "/"))
        return True

    # -- persistence
    def save(self, **extra):
        try:
            c = files.read_json(CFG)
        except (OSError, ValueError) as e:      # someone is editing it: never overwrite what we can't read
            if not self.cfg_warned:
                self.cfg_warned = True
                log("config.json not saved: %s" % e)
                self.say("There's a mistake in config.json, so I'm leaving it alone and not saving changes.", 12)
            return
        self.cfg_warned = False
        c.update(x=self.x, y=self.y, size=self.size, dpi_aware=True, stats=self.show_stats, hardware=self.hardware, dismissed=self.dismissed, **extra)
        try:
            files.write_json(CFG, c)
        except OSError as e:
            log("config.json not saved: %s" % e)

    def ch(self):
        """Window height at 100%; one more row for each extra Claude account."""
        return CH_STATS + render.ROW_H * (len(self.accounts) - 1) if self.show_stats else CH_BARE

    def k(self, size=None):
        """Drawing scale: the size you picked times the monitor's display scale."""
        return (size or self.size) * self.dpi

    def px(self, size=None):
        k = self.k(size)
        return round(render.CW * k), round(self.ch() * k)

    def set_size(self, size):
        m = self.area()
        size = min(clamp_size(size), (m[3] - m[1]) / self.ch() / self.dpi, (m[2] - m[0]) / render.CW / self.dpi)
        if abs(size - self.size) < 0.001:
            return
        self.x, self.y = resized_pos(self.x, self.y, self.px(), self.px(size), m)
        self.size, self.scaled = size, {}
        self.save()
        self.render(force=True)      # the layered-window update applies the new size and position

    def monitor(self, flag=2):
        """The monitor under the middle of the pet; with flag 0, None when it is on no monitor."""
        w, h = self.px()
        return user32.MonitorFromPoint(W.POINT(self.x + w // 2, self.y + h // 2), flag)

    def area(self):
        r = w32.monitor_info(self.monitor()).rcWork
        return r.left, r.top, r.right, r.bottom

    def place(self):
        """Starting size and position from the config, or the bottom right corner of the main screen."""
        c = self.cfg
        try:
            pos = int(c["x"]), int(c["y"])
        except (KeyError, TypeError, ValueError):
            pos = None
        main = user32.MonitorFromPoint(W.POINT(0, 0), 1)
        mon = user32.MonitorFromPoint(W.POINT(pos[0] + 150, pos[1] + 150), 2) if pos else main
        self.dpi, self.size = w32.dpi_scale(mon), clamp_size(c.get("size", 1.0))
        if "size" in c and not c.get("dpi_aware"):
            self.size = clamp_size(self.size / self.dpi)      # saved before display scaling counted: keep the same look
        if pos:
            self.x, self.y = pos
            if self.monitor(0):
                return
        r = w32.monitor_info(main).rcWork
        self.dpi = w32.dpi_scale(main)
        self.x, self.y = r.right - self.px()[0] - 20, r.bottom - self.px()[1]

    def settle(self):
        """After a move or a display change: follow the monitor's scale, and come back if the monitor is gone."""
        if self.drag:
            return
        here, old = self.monitor(0), self.px()
        dpi = w32.dpi_scale(here or self.monitor())
        if here and dpi == self.dpi:
            return
        area = self.area()
        if dpi != self.dpi:
            self.dpi, self.scaled = dpi, {}
        self.x, self.y = resized_pos(self.x, self.y, old, self.px(), area)
        self.last_key = None

    def say(self, text, secs=7):
        self.bubble, self.bubble_until = text, time.time() + secs

    # -- alerts (plugins)
    def alert_key(self):
        return ",".join(sorted(alert_ids(self.poller.data.get("alerts") or [])))

    def active_alerts(self):
        return undismissed(self.poller.data.get("alerts") or [], self.dismissed)

    def alert_text(self, al):
        return "; ".join(a["text"] for a in al[:2])[:200]

    # -- state, once a second
    def think(self):
        now, d = time.time(), self.poller.data
        g = (d.get("system") or {}).get("gpu", {})
        temp, util = g.get("temp") or 0, g.get("load") or 0
        fives = [c["five"].get("pct", 0) for c in d.get("claude") or [] if c.get("five") and not c.get("stale")]
        five = min(fives, default=0)      # sad only when every account is used up
        al = self.active_alerts()
        key = ",".join(sorted(alert_ids(al)))
        idle, hour = w32.idle_s(), datetime.datetime.now().hour
        late = hour >= 23 or hour < 6
        if d.get("alerts") == [] and self.dismissed:
            self.dismissed = ""
            self.save()
        if key and key != self.prev["alert"]:
            self.say(self.alert_text(al) + ". Right-click > Dismiss to clear.", 14)
        elif not key and self.prev["alert"] and not d.get("alerts"):
            self.say("All clear again.", 6)
        self.prev["alert"] = key
        alarming = any(a.get("alarm") for a in al)

        previous_stop = self.cc.get("last_stop", 0)
        self.sessions = d.get("activity") or self.sessions
        kind, cc = self.sessions["kind"], self.cc
        who = sources.agent(self.sessions.get("who"), self.agents)[1]
        cc["last_stop"] = max(previous_stop, self.sessions["stopped"])
        flash = (not kind and not cc.get("saw_work") and self.sessions.get("flash")
                 and self.sessions["stopped"] > previous_stop and 0 <= now - self.sessions["stopped"] < 3)
        cc["saw_work"] = bool(kind and (kind in WORK_KINDS or cc.get("saw_work")))
        if kind:
            if not cc["working"]:
                if cc.pop("done", None) == self.bubble:
                    self.bubble_until = 0
                cc.update(working=True, since=now, next_say=0, done_until=0)
            # Two busy agents take turns being the latest, so a change of name alone waits a few seconds.
            if kind != cc["kind"] or now > cc["next_say"] or (who != cc.get("who") and now > cc.get("said", 0) + 4):
                if now > self.bubble_until or self.bubble.endswith("…"):
                    n = self.sessions["waiting"]
                    phrase = random.choice(self.p.phrases.get(kind) or self.p.phrases["think"])
                    if who:
                        phrase = "%s is %s. %s" % (who, ACTIONS.get(kind, "working"), phrase)
                    self.say(("%d sessions are waiting on you" % n if n > 1 else phrase) + "…", 9)
                    cc.update(next_say=now + random.uniform(14, 22), who=who, said=now)
                cc["kind"] = kind
        elif cc["working"]:
            cc["working"] = False
            stopped = self.sessions["stopped"]
            if now - cc["since"] > 20 and stopped > previous_stop and 0 <= now - stopped < 10:
                cc.update(done=random.choice(self.p.done), done_until=now + 3)
                self.say(cc["done"], 6)

        hot = temp >= HOT_C or (self.prev["hot"] and temp > COOL_C)
        if hot and not self.prev["hot"]:
            self.say("GPU at %d°C." % temp, 8)
        self.prev["hot"] = hot

        if now < self.react_until or (not kind and now < cc.get("done_until", 0)):
            mood = "happy"
        elif alarming or hot:
            mood = "alert"
        elif kind == "wait":
            mood = "wait"
        elif kind:
            mood = "work" if kind in WORK_KINDS else "think"
        elif flash:
            mood = "work"
        elif five >= SAD_PCT:
            mood = "sad"
        elif util >= GPU_BUSY:
            mood = "gpu"
        elif idle > 600 or (late and idle > 120):
            mood = "sleep"
        else:
            mood = "idle"
        mood = mood if mood in self.sprites else ("think" if mood in ("work", "wait") and "think" in self.sprites else "idle")
        if mood != self.mood:
            self.mood, self.mood_t0 = mood, now

        if idle < 60 and now > self.bubble_until:
            if late and hour < 5 and now > self.next_late and self.p.late:
                self.say(random.choice(self.p.late), 8)
                self.next_late = now + 45 * 60
            elif mood == "idle" and now > self.next_quip and self.p.quips:
                self.say(random.choice(self.p.quips), 7)
                self.next_quip = now + random.uniform(35 * 60, 70 * 60)

        visible = not (now < self.hidden_until or self.fullscreen_here())
        if visible:
            self.settle()
        self.set_visible(visible)
        if self.shown and int(now) % 30 == 0:
            user32.SetWindowPos(self.hwnd, w32.HWND_TOPMOST, 0, 0, 0, 0, w32.SWP)

    def on_click(self):
        al = self.active_alerts()
        if al:
            self.say(self.alert_text(al), 12)
            return
        self.react_until = time.time() + 2.5
        self.say(random.choice(self.p.boops), 4)

    def fullscreen_here(self):
        fg = user32.GetForegroundWindow()
        if not fg or fg == self.hwnd:
            return False
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(fg, buf, 64)
        if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return False
        r = W.RECT()
        user32.GetWindowRect(fg, ctypes.byref(r))
        mon = user32.MonitorFromWindow(fg, 2)
        if mon != user32.MonitorFromWindow(self.hwnd, 2):
            return False
        m = w32.monitor_info(mon).rcMonitor
        return covers((r.left, r.top, r.right, r.bottom), (m.left, m.top, m.right, m.bottom),
                      bool(user32.GetWindowLongW(fg, w32.GWL_STYLE) & w32.WS_THICKFRAME), bool(user32.IsZoomed(fg)))

    def set_visible(self, vis):
        if vis and not self.shown:
            self.last_key = None
            self.render()
            user32.ShowWindow(self.hwnd, 4)
            self.shown = True
        elif not vis and self.shown:
            user32.ShowWindow(self.hwnd, 0)
            self.shown = False

    # -- drawing
    def frame(self):
        fr = self.sprites[self.mood]
        if len(fr) == 1:
            return 0
        t = time.time() - self.mood_t0
        sec = self.p.frame_sec.get(self.mood, 0.25)
        order = self.p.frame_order.get(self.mood)
        if order:
            i = order[int(t / sec) % len(order)]
            return i if i < len(fr) else 0
        if t < sec:
            return 0  # base pose first, then loop the animation frames
        return 1 + int((t - sec) / sec) % (len(fr) - 1)

    def stats(self):
        if not self.show_stats:
            return None
        d = self.poller.data
        rows = {sources.agent(w, self.agents)[0] for w in self.sessions.get("active") or ()} - {None}
        return {"system": d.get("system"), "claude": [dict(c, id=i) for c, i in zip(d.get("claude") or [], self.account_ids)],
                "codex": d.get("codex"), "antigravity": d.get("antigravity"), "tokens": d.get("tokens"), "err": d.get("err"),
                "hardware": self.hardware_on(), "active": sorted(rows)}

    def hardware_on(self):
        if self.hardware == "auto":
            return bool(((self.poller.data.get("system") or {}).get("sensors")))
        return bool(self.hardware)

    def render(self, force=False):
        if time.time() > self.bubble_until:
            self.bubble = ""
        st = self.stats()
        key = (self.mood, self.frame(), self.bubble, json.dumps(st, default=str, sort_keys=True))
        if key == self.last_key and not force:
            return
        if self.blit(render.compose(self.sprite(), 0, self.bubble, st, self.ch(), self.k())):
            self.last_key = key

    def blit(self, img):
        a = np.asarray(img, dtype=np.uint16)
        al = a[..., 3:4]
        rgb = (a[..., :3] * al + 127) // 255
        bgra = np.ascontiguousarray(np.concatenate([rgb[..., ::-1], al], axis=2).astype(np.uint8))
        h, w = bgra.shape[:2]
        bmi = w32.BITMAPINFO()
        hd = bmi.bmiHeader
        hd.biSize, hd.biWidth, hd.biHeight, hd.biPlanes, hd.biBitCount, hd.biCompression = ctypes.sizeof(w32.BITMAPINFOHEADER), w, -h, 1, 32, 0
        screen = mem = hbmp = old = None
        ok = False
        try:
            screen = user32.GetDC(None)
            mem = screen and gdi32.CreateCompatibleDC(screen)
            bits = ctypes.c_void_p()
            hbmp = mem and gdi32.CreateDIBSection(screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            if hbmp and bits.value:
                ctypes.memmove(bits, bgra.ctypes.data, bgra.nbytes)
                old = gdi32.SelectObject(mem, hbmp)
                blend = w32.BLENDFUNCTION(0, 0, 255, 1)
                ok = bool(user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(W.POINT(self.x, self.y)), ctypes.byref(W.SIZE(w, h)),
                                                     mem, ctypes.byref(W.POINT(0, 0)), 0, ctypes.byref(blend), 2))
        finally:
            if old:
                gdi32.SelectObject(mem, old)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if mem:
                gdi32.DeleteDC(mem)
            if screen:
                user32.ReleaseDC(None, screen)
        if not ok and not self.blit_failed:
            log("drawing failed, will keep trying")
        self.blit_failed = not ok
        return ok

    def tray_icon(self):
        with Image.open(self.sprites["idle"][0]) as im:
            return tray.make_icon(im)

    def reset_position(self):
        """Back to the bottom right corner of the main screen, and visible again."""
        main = user32.MonitorFromPoint(W.POINT(0, 0), 1)
        r = w32.monitor_info(main).rcWork
        self.dpi, self.scaled, self.last_key, self.hidden_until = w32.dpi_scale(main), {}, None, 0.0
        self.x, self.y = r.right - self.px()[0] - 20, r.bottom - self.px()[1]
        self.save()
        user32.SetWindowPos(self.hwnd, None, self.x, self.y, *self.px(), 0x0004 | 0x0010)

    def tray_command(self, cmd):
        if cmd == 1:
            if self.hidden_until > time.time():
                self.hidden_until = 0.0
                self.say("I'm back.", 4)
            else:
                self.hidden_until = time.time() + 3600
        elif cmd == 2:
            self.reset_position()
        elif cmd == 3:
            try:
                on = startup.set_enabled(not startup.enabled())
                self.say("I'll start with Windows." if on else "I won't start with Windows.", 5)
            except OSError as e:
                log("startup: %s" % e)
                self.say("I couldn't change that setting in Windows.", 6)
        elif cmd == 9:
            user32.PostMessageW(self.hwnd, w32.WM_CLOSE, 0, 0)

    def tray_menu(self):
        m = user32.CreatePopupMenu()
        user32.AppendMenuW(m, 0, 1, "Show" if self.hidden_until > time.time() else "Hide for 1 hour")
        user32.AppendMenuW(m, 0, 2, "Reset position")
        user32.AppendMenuW(m, 0x8 if startup.enabled() else 0, 3, "Start with Windows")
        user32.AppendMenuW(m, 0x800, 0, None)
        user32.AppendMenuW(m, 0, 9, "Quit " + self.p.name)
        pt = W.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)      # without this the menu doesn't close when you click elsewhere
        cmd = user32.TrackPopupMenu(m, 0x0100 | 0x0002, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(m)
        self.tray_command(cmd)

    def session_menu(self):
        """("Sessions: 3 live, 1 waiting", [one line per session]) for the right-click menu."""
        live = (self.sessions or {}).get("sessions") or []
        if not live:
            return "No live sessions", []
        waiting = sum(s["waiting"] for s in live)
        title = "Sessions: %d live" % len(live) + (", %d waiting on you" % waiting if waiting else "")
        return title, session_lines(live, lambda who: sources.agent(who, self.agents)[1], time.time())

    def menu(self):
        m = user32.CreatePopupMenu()
        user32.AppendMenuW(m, 0x8 if self.show_stats else 0, 1, "Show status footer")
        if self.show_stats:
            user32.AppendMenuW(m, 0x8 if self.hardware_on() else 0, 3, "  Hardware table (CPU / GPU / RAM)")
        sub = user32.CreatePopupMenu()
        for i, pct in enumerate(SIZES):
            user32.AppendMenuW(sub, 0x8 if round(self.size * 100) == pct else 0, SIZE_ID + i, "%d%%" % pct)
        user32.AppendMenuW(m, 0x10, sub, "Size (or Ctrl + mouse wheel)")      # DestroyMenu(m) frees the submenu too
        personas = self.personas()
        if len(personas) > 1:
            sub, here = user32.CreatePopupMenu(), os.path.normcase(os.path.realpath(self.p.folder))
            for i, (name, folder) in enumerate(personas):
                user32.AppendMenuW(sub, 0x8 if os.path.normcase(os.path.realpath(folder)) == here else 0, PERSONA_ID + i, name.replace("&", "&&"))
            user32.AppendMenuW(m, 0x10, sub, "Personas")
        user32.AppendMenuW(m, 0, 2, "Hide for 1 hour")
        title, lines = self.session_menu()
        if lines:
            sub = user32.CreatePopupMenu()
            for line in lines:
                user32.AppendMenuW(sub, 0x1, 0, line.replace("&", "&&"))      # grayed: a list to read, not to click
            user32.AppendMenuW(m, 0x10, sub, title)
        else:
            user32.AppendMenuW(m, 0x1, 0, title)
        if self.poller.data.get("alerts"):
            user32.AppendMenuW(m, 0x800, 0, None)
            user32.AppendMenuW(m, 0, 4, "Explain the alert")
            if self.active_alerts():
                user32.AppendMenuW(m, 0, 5, "Dismiss alert (until something new fails)")
        user32.AppendMenuW(m, 0x800, 0, None)
        user32.AppendMenuW(m, 0, 9, "Quit " + self.p.name)
        pt = W.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(m, 0x0100 | 0x0002, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(m)
        if cmd == 1:
            self.show_stats = not self.show_stats
            self.x, self.y = clamp_pos(self.x, self.y, self.px(), self.area())      # the footer needs room below
            self.save()
            user32.SetWindowPos(self.hwnd, None, self.x, self.y, *self.px(), 0x0004 | 0x0010)
        elif cmd == 3:
            self.hardware = not self.hardware_on()
            self.save()
            if self.hardware and not (self.poller.data.get("system") or {}).get("sensors"):
                self.say("No CPU sensors found. Run MSI Afterburner (or LibreHardwareMonitor's web server) for CPU temp and power.", 10)
        elif cmd == 2:
            self.hidden_until = time.time() + 3600
        elif cmd == 4:
            al = self.poller.data.get("alerts") or []
            if al:
                self.say(self.alert_text(al), 14)
        elif cmd == 5:
            self.dismissed = self.alert_key()
            self.save()
            self.say("Dismissed. I'll speak up if something new breaks.", 6)
        elif SIZE_ID <= cmd < SIZE_ID + len(SIZES):
            self.set_size(SIZES[cmd - SIZE_ID] / 100)
        elif PERSONA_ID <= cmd < PERSONA_ID + len(personas):
            self.switch_persona(personas[cmd - PERSONA_ID][1])
        elif cmd == 9:
            user32.PostMessageW(self.hwnd, w32.WM_CLOSE, 0, 0)
        self.render(force=True)

    def wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == w32.WM_TIMER:
                if wp != 1:
                    self.think()
                elif self.shown:      # nothing to draw while hidden
                    self.render()
                return 0
            if msg == w32.WM_MOUSEACTIVATE:
                return 3
            if msg == w32.WM_LBUTTONDOWN:
                pt = W.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                self.drag = (pt.x, pt.y, self.x, self.y, False)
                user32.SetCapture(hwnd)
                return 0
            if msg == w32.WM_MOUSEMOVE and self.drag:
                pt = W.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                cx, cy, ox, oy, moved = self.drag
                dx, dy = pt.x - cx, pt.y - cy
                if moved or abs(dx) + abs(dy) > 4:
                    self.drag = (cx, cy, ox, oy, True)
                    self.x, self.y = ox + dx, oy + dy
                    user32.SetWindowPos(hwnd, None, self.x, self.y, 0, 0, 0x0001 | 0x0004 | 0x0010)
                return 0
            if msg == w32.WM_LBUTTONUP and self.drag:
                moved = self.drag[4]
                self.drag = None
                user32.ReleaseCapture()
                if moved:
                    self.settle()
                    self.save()
                else:
                    self.on_click()
                    self.render(force=True)
                return 0
            if msg == w32.WM_CAPTURECHANGED and self.drag:      # another window took the mouse mid-drag
                moved, self.drag = self.drag[4], None
                if moved:
                    self.settle()
                    self.save()
                return 0
            if msg in (w32.WM_DISPLAYCHANGE, w32.WM_DPICHANGED):
                if self.shown:
                    self.settle()
                return 0
            if msg == w32.WM_MOUSEWHEEL and wp & 0x0008 and not self.drag:      # MK_CONTROL
                self.set_size(self.size + 0.1 * ctypes.c_short((wp >> 16) & 0xFFFF).value / 120)
                return 0
            if msg == w32.WM_RBUTTONUP:
                self.menu()
                return 0
            if msg == tray.WM_TRAY:
                if lp == w32.WM_LBUTTONUP:
                    self.tray_command(1)
                elif lp == w32.WM_RBUTTONUP:
                    self.tray_menu()
                return 0
            if tray.TASKBAR_CREATED and msg == tray.TASKBAR_CREATED and getattr(self, "tray", None):
                self.tray.add()
                return 0
            if msg == w32.WM_CLOSE:
                self.save()
                user32.DestroyWindow(hwnd)
                return 0
            if msg == w32.WM_DESTROY:
                if getattr(self, "tray", None):
                    self.tray.remove()
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            err = traceback.format_exc()
            if err != self.last_error:      # timers repeat: log each new problem once
                self.last_error = err
                log("wndproc " + err)
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._proc = w32.WNDPROC(self.wndproc)
        wc = w32.WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(w32.WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = "FamiliarWindow"
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(w32.EX, "FamiliarWindow", self.p.name, w32.WS_POPUP, self.x, self.y, *self.px(), None, None, hinst, None)
        if not self.hwnd:
            raise RuntimeError("CreateWindowEx failed %d" % ctypes.get_last_error())
        try:
            self.tray = tray.Tray(self.hwnd, self.tray_icon(), self.p.name)
            if not self.tray.add():
                log("tray icon not added")
        except Exception:
            log("tray " + traceback.format_exc())
        time.sleep(0.3)
        self.say(self.p.greeting, 6)
        self.think()
        self.set_visible(True)
        user32.SetTimer(self.hwnd, 1, 66, None)
        user32.SetTimer(self.hwnd, 2, 1000, None)
        msg = W.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def load_plugins(cfg):
    out = []
    for name, opts in (cfg.get("plugins") or {}).items():
        try:
            mod = __import__("familiar.plugins." + name, fromlist=["Plugin"])
            out.append(mod.Plugin(opts or {}))
        except Exception:
            log("plugin load %s: %s" % (name, traceback.format_exc()))
    return out


def main():
    if os.name != "nt":
        raise SystemExit("Familiar's window is Windows-only for now (see README: cross-platform roadmap).")
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        user32.SetProcessDPIAware()
    kernel32.CreateMutexW(None, False, "Local/FamiliarSingleton")
    if ctypes.get_last_error() == 183:
        return
    args = sys.argv[1:]
    try:
        cfg = files.read_json(CFG)
    except (OSError, ValueError) as e:
        return fatal("There is a mistake in %s:\n%s\n\nFix it and start Familiar again. In paths, use / instead of \\." % (CFG, e))
    if args and args[-1] == "--persona":
        return fatal("--persona needs a folder after it.")
    folder = args[args.index("--persona") + 1] if "--persona" in args else cfg.get("persona") or default_persona()
    log("start persona=" + folder)
    try:
        persona = Persona(folder)
    except (OSError, ValueError) as e:
        return fatal("Can't load the persona in %s:\n%s" % (folder, e))
    try:
        Familiar(persona, cfg).run()
    except Exception as e:
        log("crash " + traceback.format_exc())
        fatal(str(e) or type(e).__name__)
    log("exit")
