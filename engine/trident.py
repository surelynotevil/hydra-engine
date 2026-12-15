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
    """Why nothing should be planned now ('' = go ahead)."""
    if slot.control().get("posting_paused"):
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


def to_ist(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    t = datetime.datetime.combine(day, datetime.time(h, m), tzinfo=TZ) + datetime.timedelta(minutes=jitter(day, hhmm))
    t = t.astimezone(IST)
    return t.date().isoformat(), t.strftime("%H%M")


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
            day_plan = slot.plan(slot.ramp_day(d))[0]
        for i, hhmm in enumerate(sorted(day_plan)):
            if (ds, hhmm) in done:
                continue
            date_ist, slot_ist = to_ist(d, hhmm)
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
            q = publish.pick_quote(posted + others)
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
        results.append(dict(j, video=mp4, cover=stem + ".jpg", caption=cap, extra=extra))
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
