"""Data sources, polled on a background thread. Each returns plain dicts; missing data is None, never an exception.

- system():        CPU / GPU / RAM load, temperature and power for the footer table
- claude_usage():  Claude plan 5-hour and weekly utilization (same endpoint Claude Code's /usage shows)
- tokens_today():  Claude Code, Codex and OpenClaw tokens today, summed from local transcripts
- claude_code(), openclaw_activity(): current activity from hook files and local session metadata
"""
import datetime, glob, json, os, pathlib, shutil, sqlite3, struct, subprocess, time, urllib.error, urllib.parse, urllib.request
from contextlib import closing
from itertools import islice

from . import activity

HOME = os.path.expanduser("~")
CC_SESSIONS = os.path.join(HOME, ".familiar", "sessions")
CC_STALE = 15 * 60
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

try:
    import psutil
except ImportError:  # optional: CPU/RAM columns show a dash without it
    psutil = None


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class SameHostOnly(urllib.request.HTTPRedirectHandler):
    """Requests that carry a login must never follow a redirect to somewhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        a, b = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc):
            raise urllib.error.HTTPError(req.full_url, code, "refused a redirect to another site", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_with_login(req, timeout=15):
    return urllib.request.build_opener(SameHostOnly).open(req, timeout=timeout)


_lhm_retry = 0.0


def _lhm():
    """LibreHardwareMonitor's optional web server (Options > Remote Web Server) is the only no-admin
    way to read CPU temperature and package power on Windows. Returns {"cpu_temp", "cpu_power"}."""
    global _lhm_retry
    if time.time() < _lhm_retry:
        return {}
    try:
        with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=1.5) as r:
            tree = json.load(r)
    except Exception:
        _lhm_retry = time.time() + 60      # not running: don't knock every 5 seconds
        return {}
    out = {}

    def walk(n, path):
        t = n.get("Text", "")
        v = _num(str(n.get("Value", "")).split(" ")[0].replace(",", "."))
        p = path + [t]
        joined = "/".join(p).lower()
        if v is not None and ("cpu" in joined or "ryzen" in joined or "intel" in joined):
            if t in ("CPU Package", "Core (Tctl/Tdie)", "Package") and "temperatures" in joined and "cpu_temp" not in out:
                out["cpu_temp"] = v
            if t in ("CPU Package", "Package") and "powers" in joined and "cpu_power" not in out:
                out["cpu_power"] = v
        for c in n.get("Children", []):
            walk(c, p)

    walk(tree, [])
    return out


def sane_mahm(hsize, n, esize):
    return 20 <= hsize <= 4096 and n <= 4096 and 1304 <= esize <= 65536


def parse_mahm(buf):
    """MSI Afterburner hardware-monitor shared memory -> {source name: value}. Layout: v2 header
    (signature 'MAHM', version, header size, entry count, entry size), then entries of
    name[260] units[260] localName[260] localUnits[260] format[260] data:float ..."""
    sig, _ver, hsize, n, esize = struct.unpack_from("<IIIII", buf, 0)
    if sig != 0x4D41484D or not sane_mahm(hsize, n, esize) or len(buf) < hsize + n * esize:
        return {}
    out = {}
    for i in range(n):
        o = hsize + i * esize
        name = bytes(buf[o:o + 260]).split(b"\0")[0].decode("latin1")
        out[name] = struct.unpack_from("<f", buf, o + 1300)[0]
    return out


def _afterburner():
    """Read MSI Afterburner's hardware monitor (Windows, Afterburner running, no admin needed).
    Must run in the user's desktop session, which the pet always does. Returns {} when unavailable."""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenFileMappingW.restype = wintypes.HANDLE
    k.MapViewOfFile.restype = ctypes.c_void_p
    k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.OpenFileMappingW(0x0004, False, "MAHMSharedMemory")  # FILE_MAP_READ
    if not h:
        return {}
    try:
        p = k.MapViewOfFile(h, 0x0004, 0, 0, 0)
        if not p:
            return {}
        try:
            sig, _v, hsize, n, esize = struct.unpack("<IIIII", ctypes.string_at(p, 20))
            if sig != 0x4D41484D or not sane_mahm(hsize, n, esize):
                return {}
            return parse_mahm(ctypes.string_at(p, hsize + n * esize))
        finally:
            k.UnmapViewOfFile(p)
    finally:
        k.CloseHandle(h)


_nv = {"lib": None, "dev": None, "retry": 0.0, "smi": None}


def _nvml():
    """NVIDIA GPU 0 through the driver's own library, without starting a program. None when unavailable."""
    if os.name != "nt" or time.time() < _nv["retry"]:
        return None
    import ctypes
    try:
        if _nv["dev"] is None:
            lib = ctypes.WinDLL(os.path.join(os.environ.get("SystemRoot", r"C:Windows"), "System32", "nvml.dll"))
            dev = ctypes.c_void_p()
            if lib.nvmlInit_v2() or lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(dev)):
                raise OSError("NVML did not start")
            _nv.update(lib=lib, dev=dev)
        lib, dev = _nv["lib"], _nv["dev"]
        util, mem = (ctypes.c_uint * 2)(), (ctypes.c_ulonglong * 3)()      # {gpu, memory} and {total, free, used}
        temp, power = ctypes.c_uint(), ctypes.c_uint()
        if lib.nvmlDeviceGetUtilizationRates(dev, util):
            raise OSError("NVML stopped answering")
        ok_t = lib.nvmlDeviceGetTemperature(dev, 0, ctypes.byref(temp)) == 0
        ok_p = lib.nvmlDeviceGetPowerUsage(dev, ctypes.byref(power)) == 0
        ok_m = lib.nvmlDeviceGetMemoryInfo(dev, mem) == 0
        return {"load": float(util[0]), "temp": float(temp.value) if ok_t else None, "power": power.value / 1000 if ok_p else None,
                "vram_gb": mem[2] / 2**30 if ok_m else 0, "vram_total_gb": mem[0] / 2**30 if ok_m else 0}
    except (OSError, AttributeError):
        _nv.update(dev=None, retry=time.time() + 600)
        return None


def _nvidia_smi():
    """Fallback for NVIDIA drivers without a usable NVML. The program is looked up once."""
    if _nv["smi"] is None:
        _nv["smi"] = shutil.which("nvidia-smi") or ""
    if not _nv["smi"]:
        return None
    try:
        q = "utilization.gpu,temperature.gpu,power.draw,memory.used,memory.total"
        line = subprocess.run([_nv["smi"], "--query-gpu=" + q, "--format=csv,noheader,nounits"], capture_output=True,
                              text=True, timeout=10, creationflags=NO_WINDOW).stdout.strip().splitlines()[0]
        u, t, p, mu, mt = [_num(x.strip()) for x in line.split(",")]
        return {"load": u, "temp": t, "power": p, "vram_gb": (mu or 0) / 1024, "vram_total_gb": (mt or 0) / 1024}
    except Exception:
        return None


def system():
    """Footer table data. Sources, best first: MSI Afterburner (CPU temp/power, any GPU), LibreHardwareMonitor's
    web server (CPU temp/power), NVML or nvidia-smi (NVIDIA GPU), psutil (CPU/RAM load). s["sensors"] names the CPU
    sensor source, or None when nothing reads CPU temperature (the app hides the table by default then)."""
    s = {"cpu": {}, "gpu": {}, "ram": {}, "sensors": None}
    if psutil:
        s["cpu"]["load"] = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        s["ram"] = {"load": vm.percent, "free_gb": vm.available / 2**30, "total_gb": vm.total / 2**30}
    ab = {}
    try:
        ab = _afterburner()
    except Exception:
        pass
    if ab.get("CPU temperature") is not None:
        s["cpu"]["temp"], s["cpu"]["power"], s["sensors"] = ab.get("CPU temperature"), ab.get("CPU power"), "afterburner"
        if s["cpu"].get("load") is None:
            s["cpu"]["load"] = ab.get("CPU usage")
    else:
        lhm = _lhm()
        s["cpu"]["temp"], s["cpu"]["power"] = lhm.get("cpu_temp"), lhm.get("cpu_power")
        if lhm.get("cpu_temp") is not None:
            s["sensors"] = "librehardwaremonitor"
    # Non-NVIDIA fallback: Afterburner's busiest GPU (NVIDIA's own numbers below replace this when present)
    gpus = sorted({k.split()[0] for k in ab if k.startswith("GPU") and k.split()[0][3:].isdigit()})
    if gpus:
        g = max(gpus, key=lambda x: ab.get(x + " memory usage") or 0)
        s["gpu"] = {"load": ab.get(g + " usage"), "temp": ab.get(g + " temperature"), "power": ab.get(g + " power")}
    s["gpu"] = _nvml() or _nvidia_smi() or s["gpu"]
    return s

CLAUDE_DIR = os.path.join(HOME, ".claude")


class LoginError(Exception):
    """The account has no usable Claude Code login; the message is short enough for the footer."""
    rejected = False      # True when the server said no, rather than the local file


def claude_accounts(cfg):
    """Accounts to track: config "claude_accounts" = [{"label", "dir", "renew"}], else just the default login."""
    out = []
    for a in cfg.get("claude_accounts") or []:
        if isinstance(a, dict) and a.get("dir"):
            out.append({"label": str(a.get("label") or "CLAUDE").upper()[:9], "dir": os.path.abspath(os.path.expanduser(a["dir"])),
                        "renew": bool(a.get("renew"))})
    return out or [{"label": "CLAUDE", "dir": CLAUDE_DIR, "renew": False}]


def _claude_login(folder):
    try:
        with open(os.path.join(folder, ".credentials.json"), encoding="utf-8") as f:
            o = json.load(f).get("claudeAiOauth") or {}
    except (OSError, ValueError):
        o = {}
    if not o.get("accessToken"):
        raise LoginError("not signed in")
    return o


def _expired(o):
    return bool(o.get("expiresAt")) and o["expiresAt"] / 1000 < time.time() + 60


# Settings that would send Claude Code to a paid API or another provider instead of the subscription
PROVIDER_ENV = ("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "AWS_BEARER_TOKEN_BEDROCK")


def renew_claude(folder):
    """Let Claude Code renew its own expired login. Tries the free status command, then a one-word Haiku prompt.
    API keys and provider switches are removed from the environment, and the prompt runs without the user's
    settings (hooks, key helpers), tools or saved session."""
    exe = os.path.join(HOME, ".local", "bin", "claude.exe")
    exe = exe if os.path.exists(exe) else shutil.which("claude")
    if not exe:
        return
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(PROVIDER_ENV)}
    if os.path.normcase(folder) != os.path.normcase(CLAUDE_DIR):
        env["CLAUDE_CONFIG_DIR"] = folder
    prompt = ["-p", "Reply with OK", "--model", "haiku", "--max-turns", "1", "--tools", "", "--setting-sources", "",
              "--strict-mcp-config", "--no-session-persistence"]
    for args in (["auth", "status"], prompt):
        try:
            subprocess.run([exe] + args, env=env, cwd=HOME, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                           creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            continue
        if not _expired(_claude_login(folder)):
            return

def claude_usage(folder=CLAUDE_DIR, renew=False):
    """5-hour and weekly plan utilization for the Claude Code login in folder. Never writes the login itself."""
    o = _claude_login(folder)
    if _expired(o) and renew:
        renew_claude(folder)
        o = _claude_login(folder)
    if _expired(o):
        raise LoginError("login expired: open Claude Code")
    tok = o["accessToken"]
    req = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
        "Authorization": "Bearer " + tok, "anthropic-beta": "oauth-2025-04-20", "User-Agent": "familiar/0.1"})
    try:
        with open_with_login(req) as r:
            u = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        err = LoginError("login rejected: sign in again")
        err.rejected = True
        raise err from None
    pick = lambda w: w and {"pct": float(w.get("utilization") or 0), "resets": w.get("resets_at")}
    return {"five": pick(u.get("five_hour")), "week": pick(u.get("seven_day"))}


def codex_usage():
    """Codex (ChatGPT plan) rate-limit windows, from the token the Codex CLI stores in ~/.codex/auth.json; read-only.
    Same undocumented endpoint the Codex CLI's /status uses, so it may change. Returns None when Codex isn't signed in."""
    path = os.path.join(HOME, ".codex", "auth.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        t = json.load(f).get("tokens") or {}
    if not t.get("access_token"):
        return None
    req = urllib.request.Request("https://chatgpt.com/backend-api/wham/usage", headers={
        "Authorization": "Bearer " + t["access_token"], "ChatGPT-Account-Id": t.get("account_id", ""), "User-Agent": "familiar/0.1"})
    with open_with_login(req) as r:
        u = json.load(r)

    def win(w):
        if not w:
            return None
        secs = w.get("limit_window_seconds") or 0
        name = "%dd" % (secs // 86400) if secs >= 86400 else "%dh" % (secs // 3600)
        resets = w.get("reset_at") and datetime.datetime.fromtimestamp(w["reset_at"], datetime.timezone.utc).isoformat()
        return {"pct": float(w.get("used_percent") or 0), "resets": resets, "name": name}

    rl = u.get("rate_limit") or {}
    return {"primary": win(rl.get("primary_window")), "secondary": win(rl.get("secondary_window")), "plan": u.get("plan_type")}


_tok = {"key": None, "pos": {}, "seen": {}}
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def tokens_today(folders=None, codex=True, openclaw=True):
    """Keep the other totals visible if one source fails."""
    try:
        total = _claude_tokens((CLAUDE_DIR,) if folders is None else folders)
    except Exception:
        total = 0
    if codex:
        try:
            total += _codex_tokens()
        except Exception:
            pass
    if openclaw:
        try:
            total += _openclaw_tokens()
        except Exception:
            pass
    return total


def _claude_tokens(folders):
    """Sum of input + output + cache tokens in today's Claude Code transcripts (projects/**/*.jsonl, subagents included).
    Claude Code can log one response on several lines, so each response counts once. Only new lines are read."""
    today = datetime.date.today()
    key = (today, tuple(folders))
    if _tok["key"] != key:
        _tok.update(key=key, pos={}, seen={})
    start = datetime.datetime.combine(today, datetime.time()).timestamp()
    pos, seen = _tok["pos"], _tok["seen"]
    files = {os.path.realpath(f) for d in folders for f in glob.glob(os.path.join(glob.escape(d), "projects", "**", "*.jsonl"), recursive=True)}
    for fn in files:
        try:
            st = os.stat(fn)
            at = pos.get(fn, 0)
            if st.st_mtime < start or st.st_size == at:
                continue
            if st.st_size < at:
                at = 0      # replaced by a shorter file: read it again, responses already seen don't count twice
            with open(fn, "rb") as f:
                f.seek(at)
                for line in f:
                    if not line.endswith(b"\n"):
                        break      # still being written
                    if b'"usage"' in line:
                        _count(line, start, (fn, at), seen)
                    at += len(line)
            pos[fn] = at
        except OSError:
            continue
    return sum(seen.values())


def _count(line, start, where, seen):
    try:
        j = json.loads(line)
        if datetime.datetime.fromisoformat(j["timestamp"].replace("Z", "+00:00")).timestamp() < start:
            return
        m = j.get("message") or {}
        n = sum(int(m["usage"].get(k) or 0) for k in TOKEN_FIELDS)
    except (ValueError, KeyError, TypeError, AttributeError):
        return
    k = (m["id"], j.get("requestId")) if m.get("id") else where
    seen[k] = max(n, seen.get(k, 0))


_codex_tok = {"key": None, "pos": {}, "seen": {}}


def _codex_tokens():
    home = os.environ.get("CODEX_HOME") or os.path.join(HOME, ".codex")
    root = os.path.join(home, "sessions")
    today = datetime.date.today()
    key = (today, root)
    if _codex_tok["key"] != key:
        _codex_tok.update(key=key, pos={}, seen={})
    pos, seen = _codex_tok["pos"], _codex_tok["seen"]
    start = datetime.datetime.combine(today, datetime.time()).timestamp()
    recent = {os.path.join(root, day.strftime("%Y"), day.strftime("%m"), day.strftime("%d"))
              for day in (today, today - datetime.timedelta(days=1))}
    for fn in glob.iglob(os.path.join(glob.escape(root), "*", "*", "*", "rollout-*.jsonl")):
        try:
            st = os.stat(fn)
            # Windows can leave the mtime unchanged until Codex closes the file.
            if st.st_mtime < start and os.path.dirname(fn) not in recent:
                continue
            at, prev = pos.get(fn, (0, None))
            if st.st_size == at:
                continue
            if st.st_size < at:
                at, prev = 0, None
            with open(fn, "rb") as f:
                f.seek(at)
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    if b'"token_count"' in line:
                        prev = _count_codex(line, today, prev, seen)
                    at += len(line)
            pos[fn] = at, prev
        except OSError:
            continue
    return sum(seen.values())


def _count_codex(line, today, prev, seen):
    try:
        j = json.loads(line)
        if j["type"] != "event_msg" or j["payload"]["type"] != "token_count":
            return prev
        info = j["payload"]["info"]
        total = info["total_token_usage"]["total_tokens"]
        if total == prev or type(total) is not int:
            return prev
        ts = datetime.datetime.fromisoformat(j["timestamp"].replace("Z", "+00:00")).astimezone()
        if ts.date() == today:
            last = info["last_token_usage"]["total_tokens"]
            if type(last) is int and last >= 0:
                seen[ts, total] = last      # forks can include a copy of the parent's events
        return total      # yesterday's last total can repeat today
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
        return prev


_oc_tok = {"key": None, "pos": {}, "seen": {}}
OC_CHUNK = 2000


def _openclaw_root():
    return os.environ.get("OPENCLAW_STATE_DIR") or os.path.join(HOME, ".openclaw")


def _openclaw_tokens():
    """OpenClaw's own model calls today, from its session databases (opened read-only). Calls it made through another
    CLI (api "cli") are skipped, since Claude Code logs those itself. The format is undocumented and may change."""
    root = _openclaw_root()
    today = datetime.date.today()
    if _oc_tok["key"] != (today, root):
        _oc_tok.update(key=(today, root), pos={}, seen={})
    pos, seen = _oc_tok["pos"], _oc_tok["seen"]
    start = datetime.datetime.combine(today, datetime.time()).timestamp() * 1000
    for fn in glob.glob(os.path.join(glob.escape(root), "agents", "*", "agent", "openclaw-agent.sqlite")):
        db = None
        try:
            db = sqlite3.connect(pathlib.Path(fn).as_uri() + "?mode=ro", uri=True, timeout=1)
            newest = db.execute("SELECT max(rowid) FROM transcript_events").fetchone()[0] or 0
            done, hi = pos.get(fn, 0), newest
            if hi < done:
                done = 0      # the newest rows were deleted, so their numbers can be used again
            while hi > done:      # newest first, so the first read can stop at yesterday
                lo = max(done, hi - OC_CHUNK)
                rows = db.execute("SELECT created_at, message_role, event_json FROM transcript_events WHERE rowid > ? AND rowid <= ?",
                                  (lo, hi)).fetchall()
                for _, role, text in rows:
                    if role == "assistant" and text:
                        _count_openclaw(text, start, seen)
                if rows and max(r[0] for r in rows) < start:
                    break
                hi = lo
            pos[fn] = newest
        except sqlite3.Error:
            continue
        finally:
            if db:
                db.close()
    return sum(seen.values())


def _count_openclaw(text, start, seen):
    try:
        m = json.loads(text)["message"]
        if m["timestamp"] >= start and m.get("api") != "cli":
            k = m.get("responseId") or (m["timestamp"], m.get("model"))      # copied transcripts repeat a response
            seen[k] = max(int(m["usage"].get("totalTokens") or 0), seen.get(k, 0))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass


def subagent_activity():
    """Some CLI-backed children run without a transcript writer. Never infer a tool."""
    path = pathlib.Path(_openclaw_root(), "state", "openclaw.sqlite")
    try:
        if path.is_file():
            now = time.time()
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
                db.set_progress_handler(lambda: 1, 100_000)
                row = db.execute("""
                    WITH recent AS MATERIALIZED (
                        SELECT created_at, CASE WHEN length(CAST(payload_json AS BLOB)) <= 65536
                            THEN payload_json END AS body FROM subagent_runs
                        WHERE requester_session_key = 'agent:main:main'
                          AND child_session_key GLOB 'agent:main:subagent:?*'
                          AND child_session_key NOT LIKE '%:cron:%'
                          AND created_at BETWEEN ? AND ?
                        ORDER BY created_at DESC LIMIT 32
                    )
                    SELECT created_at FROM recent WHERE CASE WHEN json_valid(body)
                        THEN json_extract(body, '$.execution.status') = 'running' END
                    ORDER BY created_at DESC LIMIT 1
                """, (int((now - 1800) * 1000), int(now * 1000))).fetchone()
                if row:
                    return {"kind": "think", "at": row[0] / 1000}
        return activity.merge()
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None


def openclaw_activity():
    path = pathlib.Path(_openclaw_root(), "agents", "main", "agent", "openclaw-agent.sqlite")
    try:
        if not path.is_file():
            return activity.merge()
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
            return activity.openclaw(db, time.time())
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None


def claude_code(tool_kinds=activity.TOOL_KINDS):
    """Claude Code, Codex and explicitly forwarded hooks. None means temporarily unreadable."""
    try:
        with os.scandir(CC_SESSIONS) as entries:
            paths = [e.path for e in islice(entries, 512) if e.name.endswith(".json") and e.is_file(follow_symlinks=False)]
    except FileNotFoundError:
        return activity.merge()
    except OSError:
        return None
    now, states = time.time(), []
    for path in paths:
        try:
            with open(path, "rb") as f:
                s = json.loads(f.read(8192))
            ts = s.get("ts", 0) / 1000
            stopped = s.get("stopped", 0) / 1000
        except FileNotFoundError:
            continue
        except OSError:
            return None
        except (ValueError, AttributeError, TypeError, OverflowError, RecursionError):
            continue
        if 0 < stopped <= now:
            flash = now - stopped < 2.2 and activity.tool_kind(s.get("last_tool"), tool_kinds) in activity.WORK_KINDS
            states.append({"stopped": stopped, "flash": flash})
        if s.get("state") in ("working", "waiting") and -0.1 <= now - ts < CC_STALE:
            states.append({"kind": activity.tool_kind(s.get("tool"), tool_kinds), "at": ts, "waiting": s["state"] == "waiting"})
    return activity.merge(*states)
