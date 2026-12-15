"""TRIDENT entry for one head (HEAD_DIR): plan and render its Reels ahead of time on a separate render machine.

The render machine calls this; a posting service publishes the queued Reels at their times (music and the
sister-channel comment are added there, at publish time). Same rules as publish.py and slot.py:
  - nothing is planned while posting is paused (control.json or the head's config) or the head isn't live
  - each day's slots come from slot.plan (ramp, slow relaunch, best-slot testing); once a day has a queued Reel
    its plan is frozen, so later insights never add extra posts to a day already under way
  - control.json jitter_minutes moves each post a fixed random 0..N minutes after its slot
  - quotes: the next unused one, counting Reels already queued as used

  python engine/trident.py plan   IN.json OUT.json   IN: {"days": 4, "queued": [items]}  OUT: [jobs]
  python engine/trident.py render IN.json OUT.json   IN: {"jobs": [...], "queued": [items], "out": dir}  OUT: [results]
A queued item is {"date", "slot", "status", "hash", "extra"} (dates and slots in IST). Output goes to files, not stdout,
because stdout is filtered for long numbers.
"""
import datetime, glob, hashlib, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402
from paths import HEAD, CFG, ENGINE, TZ  # noqa: E402
import slot  # noqa: E402

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NAME = os.path.basename(HEAD.rstrip("/\\"))


def held():
    """Why nothing should be planned now ('' = go ahead). While Hydra posting is paused but control.json has
    render_while_paused, Reels are still planned and made, but kept on the render machine (see on_hold)."""
    if slot.control().get("posting_paused") and not slot.control().get("render_while_paused"):
        return "Hydra posting is paused"
    if CFG.get("paused"):
        return "channel paused"
    if CFG.get("live") is not True:
        return "channel not live"
    return ""


def code_hash():
    h = hashlib.sha1()
    for f in (os.path.join(ENGINE, "engine", "render.py"), os.path.join(HEAD, "card.png"), os.path.join(ENGINE, "assets", "fonts", "Lora.ttf")):
        h.update(open(f, "rb").read())
    h.update(json.dumps([CFG["card"], CFG["instagram_username"], CFG["reel_seconds"]], sort_keys=True).encode())
    return h.hexdigest()[:12]


def jitter(day, hhmm):
    n = int(slot.control().get("jitter_minutes") or 0)
    if not n:
        return 0
    return int(hashlib.sha1(f"{NAME}|{day}|{hhmm}".encode()).hexdigest(), 16) % (n + 1)


def style_for(day, i):
    """A/B test (control.json style_test): alternate styles through each day's Reels, starting point flipping daily,
    so about half of every day's Reels (and every slot over time) use each style."""
    T = slot.control().get("style_test") or {}
    styles = T.get("styles") or ["static"]
    if T.get("ended") or len(styles) < 2:
        return T.get("winner") or styles[0]
    return styles[(i + day.toordinal()) % len(styles)]


def on_hold():
    """Made, but not sent for posting (Hydra posting paused)."""
    return bool(slot.control().get("posting_paused"))


# ---------- plan v2 (Amit, 15 Dec 2026): one start day for every channel, a ramp, random times ----------

def v2():
    return slot.control().get("plan_v2") or {}


def v2_count(day):
    """Reels on this date under plan_v2 (0 before the start)."""
    P = v2()
    n = (day - datetime.date.fromisoformat(P["start"])).days + 1
    for lo, hi, k in P.get("ramp", []):
        if n >= lo and (hi is None or n <= hi):
            return k
    return 0


def v2_times(day, n):
    """n random times for the day, inside this channel's audience hours: n of its candidate slots picked at random
    (at least min_gap_min apart where possible), each moved a random -spread..+spread minutes. Seeded by channel and
    date, so a re-plan gives the same times."""
    import random
    R = random.Random(f"{NAME}|{day}")
    P = v2().get("random_times") or {}
    gap, spread = int(P.get("min_gap_min", 120)), int(P.get("spread_min", 40))
    mins = lambda s: int(s[:2]) * 60 + int(s[3:])
    slots = list(CFG["slots_local"])
    for _ in range(200):
        pick = R.sample(slots, min(n, len(slots)))
        ts = sorted((mins(s) + R.randint(-spread, spread)) % 1440 for s in pick)
        if all((b - a) >= gap for a, b in zip(ts, ts[1:])) and (len(ts) < 2 or (ts[0] + 1440 - ts[-1]) >= gap):
            break
    return [f"{t // 60:02d}:{t % 60:02d}" for t in ts]


def day_plan_for(d):
    if v2().get("start"):
        return v2_times(d, v2_count(d)) if v2_count(d) else []
    return slot.plan(slot.ramp_day(d))[0]


def to_ist(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    t = datetime.datetime.combine(day, datetime.time(h, m), tzinfo=TZ) + datetime.timedelta(minutes=jitter(day, hhmm))
    t = t.astimezone(IST)
    return t.date().isoformat(), t.strftime("%H%M")


def _ist_plain(day, hhmm):
    """plan_v2 times are already random: no extra jitter."""
    h, m = map(int, hhmm.split(":"))
    t = datetime.datetime.combine(day, datetime.time(h, m), tzinfo=TZ).astimezone(IST)
    return t.date().isoformat(), t.strftime("%H%M")


def punch_score(text):
    """Higher = a better line for a quote Reel: a real setup and a short punchline after a sentence break."""
    import render as R
    setup, punch = R.split_hook(text)
    if not setup:
        return 0
    s = 1 + (1 if setup.rstrip()[-1:] in ".?!…" else 0)
    share = len(punch) / max(1, len(text))
    return s + (2 if share <= 0.4 else 1 if share <= 0.55 else 0)


def pick(posted_like, quotes_all):
    """publish.pick_quote's order (theme cycle, intel line length), but among the next 25 fresh lines of the theme
    take the best-scoring one (punch_score), for every style alike so the A/B test stays fair."""
    import publish
    used = {p["quote_id"] for p in posted_like}
    theme = publish.THEME_CYCLE[len(posted_like) % len(publish.THEME_CYCLE)]
    for t in [theme] + [x for x in dict.fromkeys(publish.THEME_CYCLE) if x != theme]:
        fresh = [q for q in quotes_all if q["id"] not in used and q["theme"] == t][:25]
        if fresh:
            return max(fresh, key=lambda q: (punch_score(q["text"]), -fresh.index(q)))
    return publish.pick_quote(posted_like)


def plan(days, queued):
    if held():
        return []
    frozen = {}
    for q in queued:
        e = q.get("extra") or {}
        if e.get("local_date") and e.get("day_plan") is not None and not (q.get("status") == "skipped" and q.get("error") == "paused"):
            frozen[e["local_date"]] = e["day_plan"]
    done = slot._posted_slots()   # posted before the hand-over (or by a manual run)
    today = slot.now_local().date()
    h = code_hash()
    jobs = []
    for k in range(days + 1):
        d = today + datetime.timedelta(days=k)
        ds = d.isoformat()
        day_plan = frozen.get(ds)
        if day_plan is None:
            day_plan = day_plan_for(d)
        for i, hhmm in enumerate(sorted(day_plan)):
            if (ds, hhmm) in done:
                continue
            date_ist, slot_ist = to_ist(d, hhmm) if not v2().get("start") else _ist_plain(d, hhmm)
            st = style_for(d, i)
            jobs.append({"date": date_ist, "slot": slot_ist, "hash": f"{h}-{st}",
                         "extra": {"local_date": ds, "slot_local": hhmm, "day_plan": day_plan, "style": st}})
    return jobs


def render(jobs, queued, out):
    import publish
    import render as R
    from PIL import Image
    os.makedirs(out, exist_ok=True)
    posted = publish.load_posted()
    quotes = {q["id"]: q for q in __import__("csv").DictReader(open(publish.QUOTES, encoding="utf-8"))}
    # Reels already queued count as used, so the same line is never queued twice
    keep = {(q["date"], q["slot"]): q for q in queued}
    fake = [{"quote_id": (q.get("extra") or {}).get("quote_id", ""), "posted_utc": q["date"] + " 00:00"}
            for q in sorted(queued, key=lambda q: (q["date"], q["slot"])) if q.get("status") in ("ready", "container", "preparing", "publishing")]
    promo_on = slot.control().get("promo_comments") is not False
    results = []
    for j in sorted(jobs, key=lambda j: (j["date"], j["slot"])):
        old = (keep.get((j["date"], j["slot"])) or {}).get("extra") or {}
        q = quotes.get(old.get("quote_id")) if old.get("quote_id") else None
        others = [f for f in fake if f["quote_id"] != old.get("quote_id")]
        if not q:
            q = pick(posted + others, list(quotes.values()))
        cap, cta = publish.caption(q)
        stem = os.path.join(out, f"{j['date']}-{j['slot']}")
        png = R.card(q["text"], stem + ".png")   # the full card is also the cover, whatever the style
        if (j.get("extra") or {}).get("style") == "reveal":
            mp4 = R.reveal(q["text"], stem + ".mp4")
        else:
            mp4 = R.video(png, stem + ".mp4")
        Image.open(png).convert("RGB").save(stem + ".jpg", quality=92)
        os.remove(png)
        extra = dict(j.get("extra") or {}, quote_id=q["id"], theme=q["theme"], cta=cta)
        n = len(posted) + len(others) + 1   # this Reel's number on the channel, roughly
        if promo_on and n % publish.PROMO_EVERY == 0:
            s = publish.sister()
            if s:
                extra.update(comment=f"{s['promo_line']} 👉 @{s['instagram_username']}", promo=s["instagram_username"])
        fake.append({"quote_id": q["id"], "posted_utc": j["date"] + " 00:00"})
        results.append(dict(j, video=mp4, cover=stem + ".jpg", caption=cap, extra=extra, held=on_hold()))
    return results


def main():
    cmd, src, dst = sys.argv[1], sys.argv[2], sys.argv[3]
    a = json.load(open(src, encoding="utf-8"))
    if cmd == "plan":
        out = plan(int(a.get("days", 4)), a.get("queued", []))
    elif cmd == "render":
        out = render(a["jobs"], a.get("queued", []), a["out"])
    else:
        raise SystemExit("plan or render")
    json.dump(out, open(dst, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{cmd}: {len(out)}" + (f" ({held()})" if cmd == "plan" and held() else ""))


if __name__ == "__main__":
    main()
