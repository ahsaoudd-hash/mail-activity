"""mail-activity collect: read new MTA log lines and relay events into the database (run every minute).

Relay events (optional) are JSON lines, one per event, in files matching [ses] events_glob:
  {"type": "Delivery" | "Bounce" | "DeliveryDelay" | "Complaint",
   "t": "2026-12-20T10:00:00Z", "id": "<relay message id>", "rcpt": ["a@b.c"],
   "smtp": "250 ok", "ms": 1234,                    # Delivery
   "diag": {"a@b.c": "550 5.1.1 ..."}, "btype": "Permanent", "bsub": "General",   # Bounce / DeliveryDelay
   "delay": "MailboxFull",                          # DeliveryDelay
   "ftype": "abuse"}                                # Complaint
ses-relay-kit writes exactly this from Amazon SES notifications; anything else can too.
The relay id is matched against the id in the relay's SMTP reply ("250 Ok <id>").
"""
import glob
import json
import os
import time
from datetime import datetime

from .config import Config
from .parsers import Exim, Postfix
from .store import Store


def read_new(store, path, key):
    """Yield lines added to a growing log since the last run; follows one rotation (path.1)."""
    st = store.meta(key)
    try:
        ino = os.stat(path).st_ino
    except FileNotFoundError:
        return
    if st and st[0] != ino:
        old = path + ".1"
        if os.path.exists(old) and os.stat(old).st_ino == st[0]:
            with open(old, errors="replace") as f:
                f.seek(st[1])
                for line in f:
                    yield line.rstrip("\n")
        st = None
    with open(path, errors="replace") as f:
        f.seek(st[1] if st else 0)
        for line in f:
            yield line.rstrip("\n")
        store.set_meta(key, [ino, f.tell()])


def iso(t):
    try:
        return int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp())
    except (AttributeError, ValueError):
        return int(time.time())


def relay_events(store, pattern):
    done = store.meta("event_files", {})
    for p in sorted(glob.glob(pattern)):
        name = os.path.basename(p)
        with open(p, errors="replace") as f:
            f.seek(done.get(name, 0))
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                typ, t = e.get("type"), iso(e.get("t"))
                diag = e.get("diag") or {}
                for r in e.get("rcpt") or []:
                    mid = store.by_relay_id(e.get("id"), r)
                    if not mid:
                        continue
                    if typ == "Delivery":
                        took = " (in %.1fs)" % (e["ms"] / 1000) if isinstance(e.get("ms"), (int, float)) else ""
                        store.recipient(mid, r, status="delivered", detail=((e.get("smtp") or "") + took)[:300], t=t)
                    elif typ == "Bounce":
                        store.recipient(mid, r, status="bounced", t=t, detail=(
                            "%s (%s/%s)" % (diag.get(r, ""), e.get("btype"), e.get("bsub")))[:300])
                    elif typ == "DeliveryDelay":
                        store.recipient(mid, r, status="delayed", t=t,
                                        detail=("%s: %s" % (e.get("delay"), diag.get(r, "")))[:300])
                    elif typ == "Complaint":
                        store.recipient(mid, r, status="complaint", t=t,
                                        detail="spam complaint (%s)" % (e.get("ftype") or "-"))
            done[name] = f.tell()
    store.set_meta("event_files", {k: v for k, v in done.items()
                                   if os.path.exists(os.path.join(os.path.dirname(pattern), k))})


def collect(cfg):
    os.makedirs(os.path.dirname(cfg.get("general", "db")), exist_ok=True)
    if os.name != "nt":
        import fcntl
        lock = open(cfg.get("general", "db") + ".lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
    s = Store(cfg.get("general", "db"))
    mta, track = cfg.get("source", "mta"), cfg.get("source", "track")
    if mta == "exim":
        p = Exim(s, cfg.routes(), track)
    elif mta == "postfix":
        p = Postfix(s, cfg.routes(), track,
                    [x.strip() for x in cfg.get("source", "postfix_programs").split(",") if x.strip()])
    else:
        raise SystemExit("unknown [source] mta %r (exim or postfix)" % mta)
    log = cfg.log_path()
    if s.meta("log_pos") is None and os.path.exists(log + ".1"):     # first run: yesterday's log too
        with open(log + ".1", errors="replace") as f:
            for line in f:
                p.line(line.rstrip("\n"))
    for line in read_new(s, log, "log_pos"):
        p.line(line)
    if hasattr(p, "save"):
        p.save()
    pattern = cfg.get("ses", "events_glob")
    if pattern:
        relay_events(s, pattern)
    s.expire(cfg.getint("general", "keep_days"))
    s.commit()
    return 0


def main():
    return collect(Config())
