"""Render a persona pack's preview.gif for store pages: all 9 moods animating side by side in a 3x3 grid.

  python tools/preview.py personas/orion9                  # writes personas/orion9/preview.gif
  python tools/preview.py personas/orion9 -o out.gif [--cell 200] [--seconds 4] [--fps 10]

Uses the app's own frame timing (persona.json frame_sec) and scale, on a plain dark background. No ffmpeg needed.
Missing moods are drawn as an empty labelled cell (python -m familiar.persona validate will tell you what is missing).
"""
import argparse, os, sys
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from familiar.persona import Persona  # noqa: E402

MOOD_ORDER = ["idle", "think", "work", "wait", "happy", "alert", "sad", "gpu", "sleep"]
BG, FG = (20, 26, 40), (200, 220, 240)


def pick(frames, sec, t):
    """Same rule as the app: base pose for `sec`, then loop the animation frames."""
    if len(frames) == 1 or t < sec:
        return frames[0]
    return frames[1 + int((t - sec) / sec) % (len(frames) - 1)]


def fit(im, box):
    k = min(box[0] / im.width, box[1] / im.height)
    return im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)


def render_preview(folder, out, cell=200, seconds=4.0, fps=10):
    p = Persona(folder)
    try:
        font = ImageFont.truetype("segoeui.ttf", 15)
    except OSError:
        font = ImageFont.load_default()
    label_h, pad = 24, 8
    sprites = {m: [Image.open(f).convert("RGBA") for f in p.frames(m)] for m in MOOD_ORDER}
    sprites = {m: v for m, v in sprites.items() if v}
    if not sprites:
        raise SystemExit("no frames found in " + folder)
    # one scale for the whole pack so moods keep their relative size
    big = max(max(im.width for im in v) for v in sprites.values()), max(max(im.height for im in v) for v in sprites.values())
    k = min((cell - 2 * pad) / big[0], (cell - label_h - 2 * pad) / big[1])
    scaled = {m: [im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS) for im in v] for m, v in sprites.items()}
    w = h = 3 * cell
    out_frames = []
    for i in range(max(1, int(seconds * fps))):
        t = i / fps
        img = Image.new("RGBA", (w, h), BG + (255,))
        dr = ImageDraw.Draw(img)
        for n, mood in enumerate(MOOD_ORDER):
            x0, y0 = (n % 3) * cell, (n // 3) * cell
            if mood in scaled:
                sp = pick(scaled[mood], p.frame_sec.get(mood, 0.25), t)
                img.alpha_composite(sp, (x0 + (cell - sp.width) // 2, y0 + cell - label_h - pad - sp.height))
            tw = dr.textlength(mood, font=font)
            dr.text((x0 + (cell - tw) / 2, y0 + cell - label_h), mood, font=font, fill=FG)
        out_frames.append(img.convert("RGB").quantize(colors=128, method=Image.Quantize.MEDIANCUT))
    out_frames[0].save(out, save_all=True, append_images=out_frames[1:], duration=int(1000 / fps), loop=0, optimize=True, disposal=1)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("persona", help="persona/pack directory")
    ap.add_argument("-o", "--out")
    ap.add_argument("--cell", type=int, default=200, help="px per mood cell (output is 3x3 cells)")
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--fps", type=int, default=10)
    a = ap.parse_args(argv)
    out = a.out or os.path.join(a.persona, "preview.gif")
    render_preview(a.persona, out, a.cell, a.seconds, a.fps)
    print("wrote %s (%.0f KB)" % (out, os.path.getsize(out) / 1024))


if __name__ == "__main__":
    main()
