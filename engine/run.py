"""Runs one job for every Hydra head, so a time slot costs the same whether there is 1 head or 20.

  python engine/run.py check    -> prints whether any head posts in this slot (and sets active=true/false)
  python engine/run.py post     -> posts for every head whose plan includes this slot
  python engine/run.py insights -> pulls insights for every live head
  python engine/run.py topup    -> tops up quotes for every head

Heads are the folders under $CONTENT_DIR/heads that contain a config.json. A head with "paused": true is
skipped, and control.json {"posting_paused": true} pauses posting on every head. One head failing never stops the others; the job fails at the end if any head failed.
"""
import glob, json, os, random, subprocess, sys, time

ENGINE = os.path.dirname(os.path.abspath(__file__))
CONTENT = os.path.abspath(os.environ.get("CONTENT_DIR") or os.path.join(ENGINE, "..", "content"))


def heads():
    out = []
    for cfg in sorted(glob.glob(os.path.join(CONTENT, "heads", "*", "config.json"))):
        c = json.load(open(cfg))
        if not c.get("paused"):
            out.append(os.path.dirname(cfg))
    return out


def posting_paused():
    """Hydra-wide pause switch: control.json at the top of the content repo (set from O.D.I.N).
    While paused, nothing is posted or commented on any channel (dry runs still work); insights and top-ups carry on."""
    try:
        return bool(json.load(open(os.path.join(CONTENT, "control.json"))).get("posting_paused"))
    except Exception:  # noqa: BLE001
        return False


def run(script, head, extra=None):
    env = dict(os.environ, HEAD_DIR=head, **(extra or {}))
    return subprocess.run([sys.executable, os.path.join(ENGINE, script)], env=env, capture_output=True, text=True)


def main(cmd):
    hs = heads()
    import paths
    for h in hs:   # hide head names before anything is printed
        paths.mask_head(json.load(open(os.path.join(h, "config.json"))), os.path.basename(h))
    if not hs:
        print("no heads found")
        return 0
    if (cmd == "check" or (cmd == "post" and os.environ.get("DRY_RUN") != "1")) and posting_paused():
        print("Hydra posting is PAUSED (control.json); nothing posted.")
        if cmd == "check" and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write("active=false\n")
        return 0
    if cmd == "check":
        active = []
        for h in hs:
            r = run("slot.py", h, {"GITHUB_OUTPUT": "", "WRITE_PLAN": "1"})
            if "-> POST" in r.stdout:
                active.append(os.path.basename(h))
        print("heads posting in this slot:", len(active))
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"active={'true' if active else 'false'}\n")
        return 0
    script = {"post": "publish.py", "insights": "insights.py", "topup": "topup.py"}[cmd]
    failed = []
    jitter = 0
    if cmd == "post" and os.environ.get("DRY_RUN") != "1":
        try:
            jitter = int(json.load(open(os.path.join(CONTENT, "control.json"))).get("jitter_minutes") or 0)
        except Exception:  # noqa: BLE001
            jitter = 0
        if jitter:   # post at a random moment inside the slot so times don't look machine-made
            wait = random.randint(0, jitter * 60)
            print(f"waiting {wait // 60} min before posting")
            time.sleep(wait)
    posted_last = False
    for i, h in enumerate(hs, 1):
        if jitter and posted_last:   # a few minutes between channels, never back to back
            time.sleep(random.randint(45, 240))
        name = os.path.basename(h)
        r = run(script, h)
        posted_last = cmd == "post" and r.returncode == 0 and "Not a posting slot" not in r.stdout and "skipping" not in r.stdout
        print(f"===== head {i} =====")
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr[-2000:] if r.returncode else "")
        if r.returncode:
            failed.append(name)
    if failed:
        print("FAILED:", len(failed), "head(s)")
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, ENGINE)
    os.environ.setdefault("HEAD_DIR", next(iter(heads()), ENGINE))   # so paths' log filter loads here too
    import paths  # noqa: F401  (log redaction for this process)
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "check"))
