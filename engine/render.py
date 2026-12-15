"""Puts one quote on the fixed mascot card and turns it into a 15-second silent Reel video.

The image never changes: only the quote text does. Music is attached by Instagram at publish time
(audio_configuration), so the video itself carries a silent audio track.
"""
import json, os, re, subprocess
from PIL import Image, ImageDraw, ImageFont

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paths import HEAD, CFG, FONTS, OUT  # noqa: E402


def _font(size):
    f = ImageFont.truetype(os.path.join(FONTS, "Lora.ttf"), size)
    try:
        f.set_variation_by_name("Medium")
    except Exception:  # noqa: BLE001
        pass
    return f


def _wrap(draw, text, font, width):
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if draw.textlength(trial, font=font) <= width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def card(quote, out_png):
    """Draw the quote in the plain top area of the head's card.png. Font shrinks for long quotes."""
    c = CFG["card"]
    im = Image.open(os.path.join(HEAD, "card.png")).convert("RGB")
    if im.size != (1080, 1920):
        im = im.resize((1080, 1920), Image.LANCZOS)
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = c["text_box"]
    for size in range(c["font_max"], c["font_min"] - 1, -2):
        font = _font(size)
        lines = _wrap(d, quote, font, x1 - x0)
        lh = int(size * 1.32)
        if len(lines) * lh <= (y1 - y0):
            break
    total = len(lines) * lh
    y = y0 + ((y1 - y0) - total) // 2
    color = tuple(c["text_rgb"])
    for line in lines:
        w = d.textlength(line, font=font)
        d.text(((1080 - w) / 2, y), line, font=font, fill=color)
        y += lh
    hf = _font(c["handle_size"])
    handle = "@" + CFG["instagram_username"]
    hx, hy = c["handle_xy"]
    d.text(((1080 - d.textlength(handle, font=hf)) / 2 if hx < 0 else hx - d.textlength(handle, font=hf), hy), handle, font=hf, fill=tuple(c["handle_rgb"]))
    im.save(out_png)
    return out_png


# ---------- "reveal" style (A/B test from Dec 2026): setup word by word, a beat, then the punchline; seamless loop ----------

def split_hook(quote):
    """Setup and punchline: split at the last sentence end, else the last comma, else no split."""
    q = quote.strip()
    for pat in (r"[.?!…]\s+(?=\S)", r"[,;:]\s+(?=\S)"):
        cuts = [m.end() for m in re.finditer(pat, q)]
        cuts = [c for c in cuts if 12 <= c <= len(q) - 8]
        if cuts:
            return q[:cuts[-1]].strip(), q[cuts[-1]:].strip()
    return "", q


def _layout(parts):
    """Word positions for the text box, with the punchline starting on its own line. Same font rules as card()."""
    c = CFG["card"]
    x0, y0, x1, y1 = c["text_box"]
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    for size in range(c["font_max"], c["font_min"] - 1, -2):
        font = _font(size)
        blocks = [_wrap(d, p, font, x1 - x0) for p in parts if p]
        lh = int(size * 1.32)
        gap = lh // 2 if len(blocks) > 1 else 0
        total = sum(len(b) for b in blocks) * lh + gap
        if total <= (y1 - y0):
            break
    y = y0 + ((y1 - y0) - total) // 2
    words = []   # (block index, x, y, text)
    for bi, lines in enumerate(blocks):
        for line in lines:
            x = (1080 - d.textlength(line, font=font)) / 2
            for w in line.split(" "):
                words.append((bi, x, y, w))
                x += d.textlength(w + " ", font=font)
            y += lh
        y += gap
    return font, words


def _base():
    c = CFG["card"]
    im = Image.open(os.path.join(HEAD, "card.png")).convert("RGB")
    if im.size != (1080, 1920):
        im = im.resize((1080, 1920), Image.LANCZOS)
    d = ImageDraw.Draw(im)
    hf = _font(c["handle_size"])
    handle = "@" + CFG["instagram_username"]
    hx, hy = c["handle_xy"]
    d.text(((1080 - d.textlength(handle, font=hf)) / 2 if hx < 0 else hx - d.textlength(handle, font=hf), hy), handle, font=hf, fill=tuple(c["handle_rgb"]))
    return im


def reveal(quote, out_mp4, seconds=None):
    """Word-by-word Reel: blank card, setup words pop in, a beat, punchline words pop in, hold, then the text fades out
    so the last frame equals the first (Instagram loops it seamlessly). Silent track; music is added at publish."""
    seconds = seconds or CFG["reel_seconds"]
    setup, punch = split_hook(quote)
    font, words = _layout([setup, punch])
    color = tuple(CFG["card"]["text_rgb"])
    base = _base()
    n_setup = sum(1 for w in words if w[0] == 0) if setup else 0
    # timing: 0.4 s blank, 0.22 s a word (faster for long lines), 0.9 s beat before the punchline,
    # at least 40% of the Reel holding the full line, 0.5 s fade back to the blank card
    lead, beat, fade = 0.4, (0.9 if n_setup else 0), 0.5
    per = min(0.22, max(0.08, (seconds * 0.6 - lead - beat - fade) / max(1, len(words))))
    work = os.path.join(OUT, "frames-" + os.path.basename(out_mp4).rsplit(".", 1)[0])
    os.makedirs(work, exist_ok=True)
    segs, t = [], 0.0
    def add(img, dur):
        f = os.path.join(work, f"{len(segs):03d}.png")
        img.save(f)
        segs.append((f, dur))
    add(base, lead)
    t = lead
    im = base.copy()
    d = ImageDraw.Draw(im)
    for i, (bi, x, y, w) in enumerate(words):
        d.text((x, y), w, font=font, fill=color)
        dur = per + (beat if n_setup and i == n_setup - 1 else 0)
        add(im.copy(), dur)
        t += dur
    full = im
    hold = max(0.5, seconds - t - fade)
    segs[-1] = (segs[-1][0], segs[-1][1] + hold)
    steps = 8
    for k in range(1, steps + 1):
        add(Image.blend(full, base, k / steps), fade / steps)
    lst = os.path.join(work, "list.txt")
    with open(lst, "w") as fh:
        for f, dur in segs:
            fh.write(f"file '{os.path.basename(f)}'\nduration {dur:.3f}\n")
        fh.write(f"file '{os.path.basename(segs[-1][0])}'\n")   # concat needs the last file twice
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", str(seconds), "-r", "30", "-vf", "fps=30,format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", os.path.abspath(out_mp4),
    ], check=True, cwd=work)
    import shutil
    shutil.rmtree(work, ignore_errors=True)
    return out_mp4


def video(png, out_mp4, seconds=None):
    """Static image -> H.264 Reel (1080x1920, 30 fps) with a silent AAC track."""
    seconds = seconds or CFG["reel_seconds"]
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-i", png,
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-t", str(seconds), "-r", "30",
        "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k", "-shortest", "-movflags", "+faststart", out_mp4,
    ], check=True)
    return out_mp4


if __name__ == "__main__":
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "I bought a plant to keep me company while I read. Now we both just sit here, slowly turning toward the window."
    os.makedirs(OUT, exist_ok=True)
    p = card(q, os.path.join(OUT, "test.png"))
    print(video(p, os.path.join(OUT, "test.mp4")))
