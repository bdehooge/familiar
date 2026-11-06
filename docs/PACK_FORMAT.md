# Familiar persona pack format (v1)

A pack is a zip (conventionally `<id>.familiar.zip`) or a directory with this layout at its root:

```
persona.json
frames/<mood>_<n>.png      every mood below, n = 0..N
preview.gif                optional, store/gallery preview (tools/preview.py makes it)
LICENSE.txt                optional, the pack's license terms
```

Anything else in a pack is ignored on install (never extracted). `reference.jpg` and generation scratch files are not part of a pack; `export` leaves them out.

## Moods and frames

All nine moods are required: `idle sleep happy alert think work wait sad gpu`.

- Files are `frames/<mood>_<n>.png`, numbered `0..N` with no gaps. Frame 0 is the base pose; frames 1..N loop as the animation.
- 2 to 32 frames per mood (the generator makes 10: base + 9).
- Frames within a mood must all be the same pixel size (moods may differ from each other). Max 2048 px per side. PNG with alpha.

## persona.json

```json
{
  "name": "Orion",
  "id": "orion",
  "version": "1.2.0",
  "author": "Ben",
  "license": "CC-BY-NC-4.0",
  "homepage": "https://example.com/orion",
  "description": "visual description used by tools/generate.py",
  "scale": 0.5,
  "greeting": "Orion's in the den.",
  "working_phrases": {"think": ["Sniffing the air"], "read": ["..."], "shell": ["..."], "edit": ["..."]},
  "done_phrases": ["Done."], "boops": ["Hi."], "quips": [], "late_night": [],
  "frame_sec": {"idle": 0.4}
}
```

| Field | Type | Notes |
|---|---|---|
| `name` | string, **required** | shown in the menu and greeting |
| `id` | string, optional | `^[a-z0-9][a-z0-9_-]{1,39}$`; the install folder name. Falls back to a slug of `name` |
| `version` | string, optional | free-form, semver recommended |
| `author`, `license` | string, optional | `license` is a name or SPDX id; put full terms in `LICENSE.txt` |
| `homepage` | string, optional | `http(s)` URL only |
| `scale` | number in (0, 4], default 0.5 | display scale of the PNGs |
| `working_phrases` | object of string lists | keys: think read shell edit web agent memory media wait |
| `done_phrases`, `boops`, `quips`, `late_night` | string lists | |
| `frame_sec` | object mood → seconds > 0 | per-frame time, default 0.25 |
| `description`, `reference`, `greeting` | string | |

The metadata fields (`id version author license homepage`) are optional so older personas keep working; `validate` warns when they are missing. Unknown keys are allowed.

## Limits and safety

Packs are untrusted input. `validate` and `install` reject, with a clear message:

- zip entries with absolute paths, `..`, `.` or empty segments, backslashes, drive letters, symlinks, encryption, or duplicate names (zip-slip);
- more than 500 entries, any file over 10 MB, or more than 60 MB uncompressed (checked on the bytes actually read, not only the zip header);
- PNGs that are unreadable or larger than 2048 px per side.

Install extracts only `persona.json`, `frames/<known mood>_<n>.png`, `preview.gif` and `LICENSE.txt`, into a temporary folder next to the destination and renames it into place, so a failed install leaves nothing behind.

## Where packs live

Bundled personas: `personas/` in the Familiar checkout. Installed packs: `~/.familiar/personas/<id>/` (override with the `FAMILIAR_PERSONAS_DIR` environment variable). The app looks up persona *names* in the bundled folder first, then the installed one; `"persona"` in `~/.familiar/config.json` may be a name or a directory path. Right-click > Personas switches at runtime.

## CLI

```
python -m familiar.persona list
python -m familiar.persona validate <dir|zip>
python -m familiar.persona install <zip|dir> [--activate] [--force]
python -m familiar.persona export <persona> -o <id>.familiar.zip
python -m familiar.persona remove <name>
```

`validate` exits 1 on errors (warnings do not fail it), so it can gate a release script. `install --activate` sets `"persona"` in `~/.familiar/config.json`; a running app picks it up via the Personas menu or on next start. `remove` only deletes installed packs, never bundled ones.

## Making a store preview

```
python tools/preview.py <pack dir>        # writes <pack dir>/preview.gif: all 9 moods, 3x3
```
