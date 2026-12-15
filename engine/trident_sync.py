"""Keeps the posting service (TRIDENT) in step with the content repo, every 15 minutes:

  1. sends each head's posting settings: token, account, pause state, music rules, sister comments
     (paused = control.json posting_paused, or the head is paused / not live, or SOCIAL_LIVE isn't "true";
     pausing there also empties that head's queue)
  2. appends Reels it published to the head's posted.csv (insights and intel read it)
  3. rewrites the head's plan.json from what is actually queued (the dashboard's next-post timer)

Env: TRIDENT_URL, TRIDENT_ADMIN_TOKEN, META_TOKEN, SOCIAL_LIVE, CONTENT_DIR. Prints counts only (public logs).
"""
import csv, datetime, glob, json, os, sys, urllib.error, urllib.parse, urllib.request

ENGINE = os.path.dirname(os.path.abspath(__file__))
CONTENT = os.path.abspath(os.environ.get("CONTENT_DIR") or os.path.join(ENGINE, "..", "content"))
URL = os.environ.get("TRIDENT_URL", "").rstrip("/")
ADMIN = os.environ.get("TRIDENT_ADMIN_TOKEN", "")
TOKEN = os.environ.get("META_TOKEN", "")
LIVE = os.environ.get("SOCIAL_LIVE", "").lower() == "true"
PREFIX = "hydra-"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
PCOLS = ["posted_utc", "slot", "quote_id", "theme", "media_id", "permalink", "audio_id", "audio_title", "audio_artist", "audio_source", "cta", "promo", "style"]
UA = {"User-Agent": "HydraEngine/1.0"}


def admin(method, path, body=None):
    req = urllib.request.Request(URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={**UA, "Authorization": f"Bearer {ADMIN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {path.split('?')[0]} -> {e.code}") from None
    except urllib.error.URLError:
        raise RuntimeError(f"{method} {path.split('?')[0]} -> unreachable") from None


def permalink(media_id):
    try:
        q = urllib.parse.urlencode({"fields": "permalink", "access_token": TOKEN})
        with urllib.request.urlopen(urllib.request.Request(f"https://graph.facebook.com/v22.0/{media_id}?{q}", headers=UA), timeout=30) as r:
            return json.loads(r.read()).get("permalink", "")
    except Exception:  # noqa: BLE001
        return ""


def mood_first(default):
    """Hydra intel overrides the head default when trending vs mood-search music differs clearly (as audio.py)."""
    try:
        sys.path.insert(0, ENGINE)
        os.environ.setdefault("CONTENT_DIR", CONTENT)
        import intel
        mu = {k: v for k, v in (intel.load().get("music") or {}).items() if v.get("solid")}
        if "trending music" in mu and "mood search" in mu:
            gap = mu["trending music"]["lift"] - mu["mood search"]["lift"]
            if abs(gap) >= 0.15:
                return gap < 0
    except Exception:  # noqa: BLE001
        pass
    return default


def return_date(control, name):
    R = control.get("relaunch") or {}
    if not R.get("resumed_on") or name not in (R.get("order") or []):
        return None
    return datetime.date.fromisoformat(R["resumed_on"]) + datetime.timedelta(days=R["order"].index(name) * int(R.get("stagger_days", 2)))


def main():
    if not (URL and ADMIN):
        print("TRIDENT_URL / TRIDENT_ADMIN_TOKEN not set: nothing to sync")
        return 0
    try:
        control = json.load(open(os.path.join(CONTENT, "control.json")))
    except Exception:  # noqa: BLE001
        control = {}
    heads = {os.path.basename(os.path.dirname(p)): json.load(open(p)) for p in sorted(glob.glob(os.path.join(CONTENT, "heads", "*", "config.json")))}
    paused_n = 0
    for name, c in heads.items():
        paused = bool(control.get("posting_paused") or c.get("paused") or c.get("live") is not True or not LIVE)
        paused_n += paused
        rd = return_date(control, name)
        a = dict(c.get("audio") or {})
        a["mood_first"] = mood_first(a.get("mood_first", True))
        admin("POST", "/admin/config", {
            "project": PREFIX + name, "group": "hydra", "label": c.get("brand") or name, "ig_username": c["instagram_username"],
            "meta_token": TOKEN, "paused": paused, "promo_comments": control.get("promo_comments") is not False,
            "audio": a, "reel_seconds": c.get("reel_seconds", 15), "slots": [], "flex_slots": True,
            "start_date": rd.isoformat() if rd else None})
    items = admin("GET", f"/admin/items?prefix={PREFIX}&days=4")["items"]
    added = 0
    for name, c in heads.items():
        hd = os.path.join(CONTENT, "heads", name)
        off = datetime.timedelta(minutes=int(c.get("utc_offset_minutes", 0)))
        mine = [i for i in items if i["project"] == PREFIX + name]
        # 2. posted.csv
        pp = os.path.join(hd, "posted.csv")
        rows = list(csv.DictReader(open(pp))) if os.path.exists(pp) else []
        have = {r.get("media_id") for r in rows}
        new = []
        for i in mine:
            if i["status"] != "posted" or not i.get("ig_media_id") or i["ig_media_id"] in have:
                continue
            e, au = i.get("extra") or {}, (i.get("extra") or {}).get("audio") or {}
            new.append({"posted_utc": datetime.datetime.fromtimestamp(i["post_at"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M"),
                        "slot": e.get("slot_local", ""), "quote_id": e.get("quote_id", ""), "theme": e.get("theme", ""),
                        "media_id": i["ig_media_id"], "permalink": permalink(i["ig_media_id"]) if TOKEN else "",
                        "audio_id": au.get("id", ""), "audio_title": au.get("title", ""), "audio_artist": au.get("artist", ""),
                        "audio_source": au.get("source", "silent"), "cta": e.get("cta", ""),
                        "promo": e.get("promo", "") if e.get("comment_done") else "", "style": e.get("style", "static")})
        if new:
            if rows and set(PCOLS) - set(rows[0].keys()):
                rows = [{k: r.get(k, "") for k in PCOLS} for r in rows]
            with open(pp, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=PCOLS, extrasaction="ignore")
                w.writeheader(); w.writerows(rows + sorted(new, key=lambda r: r["posted_utc"]))
            added += len(new)
        # 3. plan.json from the real queue (local times, as the dashboard expects)
        today = (datetime.datetime.now(datetime.timezone.utc) + off).date()
        days = {(today + datetime.timedelta(days=k)).isoformat(): [] for k in (0, 1)}
        for i in mine:
            if i["status"] in ("ready", "container", "preparing", "publishing", "posted"):
                t = datetime.datetime.fromtimestamp(i["post_at"] / 1000, datetime.timezone.utc) + off
                if t.date().isoformat() in days:
                    days[t.date().isoformat()].append(t.strftime("%H:%M"))
        rd = return_date(control, name)
        out = {"utc_offset_minutes": int(c.get("utc_offset_minutes", 0)), "days": {d: sorted(set(v)) for d, v in days.items()},
               "why": "TRIDENT queue", "returns_on": rd.isoformat() if rd and rd > today else None}
        pj = os.path.join(hd, "plan.json")
        try:
            same = json.load(open(pj)) == out
        except Exception:  # noqa: BLE001
            same = False
        if not same:
            json.dump(out, open(pj, "w"), indent=1)
    print(f"synced {len(heads)} heads ({paused_n} paused); {added} new posts logged")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:
        print("sync failed:", e)
        sys.exit(1)
