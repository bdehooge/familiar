"""Persona pack tooling (spec: docs/PACK_FORMAT.md).

python -m familiar.persona list
python -m familiar.persona validate <dir|zip>
python -m familiar.persona install <zip|dir> [--activate] [--force]
python -m familiar.persona export <persona> -o <file.familiar.zip>
python -m familiar.persona remove <name>

Pack archives are untrusted input: every entry name is checked (zip-slip), only allow-listed files are ever
extracted, and sizes are enforced while reading, not just from the zip's declared sizes.
"""
import argparse, io, json, os, re, shutil, sys, tempfile, time, zipfile
from urllib.parse import urlparse

from PIL import Image

from .persona import MOODS

BUNDLED_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "personas")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
FRAME_RE = re.compile(r"^frames/([a-z]+)_(\d+)\.png$")
OPTIONAL_FILES = ("preview.gif", "LICENSE.txt")
META_FIELDS = ("id", "version", "author", "license", "homepage")
PHRASE_KEYS = ("working_phrases", "done_phrases", "boops", "quips", "late_night")

MIN_FRAMES, MAX_FRAMES = 2, 32            # per mood: base pose + at least one animation frame
MAX_ENTRIES = 500
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
MAX_DIM = 2048                            # px, per side; guards against decompression bombs


class PackError(Exception):
    pass


def user_dir():
    """Where installed packs live: $FAMILIAR_PERSONAS_DIR, else ~/.familiar/personas (resolved at call time)."""
    return os.environ.get("FAMILIAR_PERSONAS_DIR") or os.path.join(os.path.expanduser("~"), ".familiar", "personas")


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40]
    return s if ID_RE.match(s) else ""


def list_personas():
    """[(name, folder, origin)] bundled first, then installed. Dirs without persona.json are skipped."""
    out = []
    for origin, root in (("bundled", BUNDLED_DIR), ("installed", user_dir())):
        if os.path.isdir(root):
            for n in sorted(os.listdir(root)):
                d = os.path.join(root, n)
                if os.path.isfile(os.path.join(d, "persona.json")) and not os.path.islink(d):
                    out.append((n, d, origin))
    return out


def find_persona(ref):
    """Resolve a directory path, or a name searched in bundled personas then the user dir. None if not found."""
    if os.path.isfile(os.path.join(ref, "persona.json")):
        return os.path.abspath(ref)
    if ID_RE.match(ref) or re.match(r"^[A-Za-z0-9_-]+$", ref):
        for n, d, _ in list_personas():
            if n == ref:
                return d
    return None


# ---- sources: a uniform read-only view over a zip or a directory ------------------------------------------

class Source:
    def __init__(self, path):
        self.path = path
        self.zf = None
        self.problems = []                # entries rejected while listing
        if os.path.isdir(path):
            self.names = self._walk_dir()
        elif zipfile.is_zipfile(path):
            self.zf = zipfile.ZipFile(path)
            self.names = self._list_zip()
        else:
            raise PackError("not a directory or zip file: " + path)

    def _walk_dir(self):
        names = []
        for root, dirs, files in os.walk(self.path):
            for n in list(dirs) + files:
                if os.path.islink(os.path.join(root, n)):
                    raise PackError("symlinks are not allowed: " + n)
            for n in files:
                names.append(os.path.relpath(os.path.join(root, n), self.path).replace(os.sep, "/"))
            if len(names) > MAX_ENTRIES:
                raise PackError("too many files (max %d)" % MAX_ENTRIES)
        return names

    def _list_zip(self):
        infos = self.zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise PackError("too many entries (max %d)" % MAX_ENTRIES)
        names = []
        for i in infos:
            n = i.filename
            if i.is_dir():
                continue
            bad = (n.startswith(("/", "\\")) or "\\" in n or re.match(r"^[A-Za-z]:", n) or "\x00" in n
                   or any(p in ("..", ".", "") for p in n.split("/")))
            if bad:
                raise PackError("unsafe path in archive (zip-slip): %r" % n)
            if (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise PackError("symlink entries are not allowed: %r" % n)
            if i.flag_bits & 0x1:
                raise PackError("encrypted entries are not supported: %r" % n)
            names.append(n)
        if len(set(names)) != len(names):
            raise PackError("duplicate entries in archive")
        return names

    def size(self, name):
        if self.zf:
            return self.zf.getinfo(name).file_size
        return os.path.getsize(os.path.join(self.path, *name.split("/")))

    def read(self, name):
        """Read a file, enforcing MAX_FILE_BYTES on the bytes actually produced."""
        f = self.zf.open(name) if self.zf else open(os.path.join(self.path, *name.split("/")), "rb")
        with f:
            data = f.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise PackError("%s is larger than %d MB" % (name, MAX_FILE_BYTES // 2**20))
        return data

    def close(self):
        if self.zf:
            self.zf.close()


# ---- validation -------------------------------------------------------------------------------------------

def check_meta(cfg, errors, warnings):
    if not isinstance(cfg, dict):
        errors.append("persona.json must be a JSON object")
        return
    if not isinstance(cfg.get("name"), str) or not cfg["name"].strip():
        errors.append("persona.json: 'name' is required (non-empty string)")
    for k in META_FIELDS + ("description", "greeting", "reference"):
        if k in cfg and not isinstance(cfg[k], str):
            errors.append("persona.json: '%s' must be a string" % k)
    if isinstance(cfg.get("id"), str) and not ID_RE.match(cfg["id"]):
        errors.append("persona.json: 'id' must match %s (lowercase letters, digits, - and _; 2-40 chars)" % ID_RE.pattern)
    if isinstance(cfg.get("homepage"), str) and cfg["homepage"] and urlparse(cfg["homepage"]).scheme not in ("http", "https"):
        errors.append("persona.json: 'homepage' must be an http(s) URL")
    if "scale" in cfg:
        s = cfg["scale"]
        if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 < s <= 4:
            errors.append("persona.json: 'scale' must be a number in (0, 4]")
    wp = cfg.get("working_phrases", {})
    if not isinstance(wp, dict) or any(not _strlist(v) for v in wp.values()):
        errors.append("persona.json: 'working_phrases' must map names to lists of strings")
    for k in PHRASE_KEYS[1:]:
        if k in cfg and not _strlist(cfg[k]):
            errors.append("persona.json: '%s' must be a list of strings" % k)
    fs = cfg.get("frame_sec", {})
    if not isinstance(fs, dict) or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in fs.values()):
        errors.append("persona.json: 'frame_sec' must map moods to positive numbers")
    elif set(fs) - set(MOODS):
        warnings.append("persona.json: frame_sec has unknown moods: " + ", ".join(sorted(set(fs) - set(MOODS))))
    for k in ("id", "version", "author", "license"):
        if k not in cfg:
            warnings.append("persona.json: no '%s' (recommended for distributed packs)" % k)


def _strlist(v):
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def validate(path):
    """Returns (errors, warnings, info). Never raises for bad packs; info has name/id/frames/size when readable."""
    errors, warnings, info = [], [], {}
    try:
        src = Source(path)
    except PackError as e:
        return [str(e)], warnings, info
    except zipfile.BadZipFile as e:
        return ["corrupt zip: %s" % e], warnings, info
    try:
        names = set(src.names)
        total = 0
        for n in src.names:
            sz = src.size(n)
            total += sz
            if sz > MAX_FILE_BYTES:
                errors.append("%s is larger than %d MB" % (n, MAX_FILE_BYTES // 2**20))
        if total > MAX_TOTAL_BYTES:
            errors.append("pack is larger than %d MB uncompressed" % (MAX_TOTAL_BYTES // 2**20))
        if errors:
            return errors, warnings, info
        if "persona.json" not in names:
            return ["persona.json is missing at the pack root"], warnings, info
        try:
            cfg = json.loads(src.read("persona.json").decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as e:
            return ["persona.json is not valid JSON: %s" % e], warnings, info
        check_meta(cfg, errors, warnings)
        if isinstance(cfg, dict):
            info.update(name=cfg.get("name"), id=cfg.get("id"), version=cfg.get("version"), author=cfg.get("author"))

        frames = {}
        for n in sorted(names):
            m = FRAME_RE.match(n)
            if m:
                if m.group(1) in MOODS:
                    frames.setdefault(m.group(1), []).append(int(m.group(2)))
                else:
                    warnings.append("ignored frame for unknown mood: " + n)
            elif n != "persona.json" and n not in OPTIONAL_FILES:
                warnings.append("ignored unexpected file: " + n)
        for mood in MOODS:
            idx = sorted(frames.get(mood, []))
            if not idx:
                errors.append("mood '%s' has no frames (all %d moods are required)" % (mood, len(MOODS)))
            elif idx != list(range(len(idx))):
                errors.append("mood '%s': frames must be numbered 0..N with no gaps or duplicates (found %s)" % (mood, idx))
            elif not MIN_FRAMES <= len(idx) <= MAX_FRAMES:
                errors.append("mood '%s' has %d frames (need %d-%d)" % (mood, len(idx), MIN_FRAMES, MAX_FRAMES))
        info["frames"] = {m: len(v) for m, v in frames.items()}

        # Frames within a mood must share one size (the animation is aligned per mood); moods may differ.
        mood_size = {}
        for n in sorted(names):
            m = FRAME_RE.match(n)
            if m and m.group(1) in MOODS:
                try:
                    sz = _png_size(src.read(n))
                    mood_size.setdefault(m.group(1), {}).setdefault(sz, []).append(n)
                except PackError as e:
                    errors.append("%s: %s" % (n, e))
        for mood, sizes in mood_size.items():
            if len(sizes) > 1:
                common = max(sizes, key=lambda k: len(sizes[k]))
                odd = [n for k, v in sizes.items() if k != common for n in v]
                errors.append("mood '%s': frame sizes are not consistent (most are %dx%d, but %s differ)" % ((mood,) + common + (", ".join(odd),)))
        info["sizes"] = {m: max(v, key=lambda k: len(v[k])) for m, v in mood_size.items()}
        if "preview.gif" in names:
            try:
                im = Image.open(io.BytesIO(src.read("preview.gif")))
                if im.format != "GIF" or max(im.size) > 4096:
                    errors.append("preview.gif is not a valid GIF (max 4096 px)")
            except Exception:
                errors.append("preview.gif is not a valid GIF")
    except PackError as e:
        errors.append(str(e))
    finally:
        src.close()
    return errors, warnings, info


def _png_size(data):
    try:
        im = Image.open(io.BytesIO(data))
        if im.format != "PNG":
            raise PackError("not a PNG")
        w, h = im.size
        if not (0 < w <= MAX_DIM and 0 < h <= MAX_DIM):
            raise PackError("image is %dx%d (max %d per side)" % (w, h, MAX_DIM))
        im.load()                           # catches truncated/corrupt data
        return (w, h)
    except PackError:
        raise
    except Exception:
        raise PackError("not a readable PNG")


# ---- install / export / remove ----------------------------------------------------------------------------

def pack_id(path):
    """The folder name a pack installs under: its 'id', else a slug of its name."""
    src = Source(path)
    try:
        cfg = json.loads(src.read("persona.json").decode("utf-8-sig"))
    finally:
        src.close()
    return cfg.get("id") or slug(cfg.get("name", ""))


def install(path, force=False):
    """Validate then install into the user dir. Returns (pack_id, folder). Raises PackError."""
    errors, _, _ = validate(path)
    if errors:
        raise PackError("invalid pack:\n  " + "\n  ".join(errors))
    pid = pack_id(path)
    if not ID_RE.match(pid or ""):
        raise PackError("cannot derive a valid id from the pack; set 'id' in persona.json")
    root = user_dir()
    dest = os.path.join(root, pid)
    if os.path.exists(dest) and not force:
        raise PackError("'%s' is already installed (use --force to replace it)" % pid)
    os.makedirs(root, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".install-", dir=root)
    src = Source(path)
    try:
        for n in src.names:
            if n == "persona.json" or n in OPTIONAL_FILES or FRAME_RE.match(n) and FRAME_RE.match(n).group(1) in MOODS:
                out = os.path.join(tmp, *n.split("/"))
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with open(out, "wb") as f:
                    f.write(src.read(n))
        for attempt in range(10):           # Windows: antivirus/indexers briefly hold freshly written dirs
            try:
                if os.path.exists(dest):
                    shutil.rmtree(dest)
                os.rename(tmp, dest)
                break
            except PermissionError:
                if attempt == 9:
                    raise PackError("could not move the pack into place (is a file in %s open?)" % dest)
                time.sleep(0.2)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        src.close()
    return pid, dest


def export(ref, out):
    folder = find_persona(ref)
    if not folder:
        raise PackError("persona not found: " + ref)
    errors, _, _ = validate(folder)
    if errors:
        raise PackError("persona is not a valid pack:\n  " + "\n  ".join(errors))
    parent = os.path.dirname(os.path.abspath(out))
    os.makedirs(parent, exist_ok=True)
    src = Source(folder)
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for n in sorted(src.names):
                m = FRAME_RE.match(n)
                if n == "persona.json" or n in OPTIONAL_FILES or (m and m.group(1) in MOODS):
                    z.writestr(n, src.read(n))
    finally:
        src.close()


def remove(name):
    if not ID_RE.match(name):
        raise PackError("invalid pack name: %r" % name)
    dest = os.path.join(user_dir(), name)
    if not os.path.isdir(dest) or os.path.islink(dest):
        raise PackError("'%s' is not an installed pack (bundled personas cannot be removed)" % name)
    shutil.rmtree(dest)


# ---- CLI --------------------------------------------------------------------------------------------------

def activate(folder):
    """Record the persona in ~/.familiar/config.json (the app reads it at start; the tray menu also switches live)."""
    cfg_path = os.path.join(os.path.dirname(user_dir()), "config.json")   # ~/.familiar/config.json
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (FileNotFoundError, ValueError):
        cfg = {}
    cfg["persona"] = folder
    os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return cfg_path


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m familiar.persona", description="Familiar persona packs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list bundled and installed personas")
    p = sub.add_parser("validate", help="check a pack directory or zip")
    p.add_argument("path")
    p = sub.add_parser("install", help="install a pack zip or directory")
    p.add_argument("path")
    p.add_argument("--activate", action="store_true", help="make it the persona Familiar starts with")
    p.add_argument("--force", action="store_true", help="replace an installed pack of the same id")
    p = sub.add_parser("export", help="write a persona as a .familiar.zip pack")
    p.add_argument("persona", help="name or directory")
    p.add_argument("-o", "--out", required=True)
    p = sub.add_parser("remove", help="remove an installed pack")
    p.add_argument("name")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            for n, d, origin in list_personas():
                errs, _, info = validate(d)
                extra = " ".join(str(info[k]) for k in ("version", "author") if info.get(k))
                print("%-20s %-10s %-6s %s" % (n, origin, "ok" if not errs else "INVALID", extra))
        elif a.cmd == "validate":
            errs, warns, info = validate(a.path)
            for w in warns:
                print("warning:", w)
            for e in errs:
                print("error:", e)
            if errs:
                print("INVALID (%d error%s)" % (len(errs), "" if len(errs) == 1 else "s"))
                return 1
            print("OK: %s (%d moods, %d frames)" % (info.get("name"), len(info["frames"]), sum(info["frames"].values())))
        elif a.cmd == "install":
            pid, dest = install(a.path, a.force)
            print("installed %s -> %s" % (pid, dest))
            if a.activate:
                print("activated in", activate(dest))
        elif a.cmd == "export":
            export(a.persona, a.out)
            print("wrote", a.out)
        elif a.cmd == "remove":
            remove(a.name)
            print("removed", a.name)
    except PackError as e:
        print("error:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
