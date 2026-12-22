"""mail-activity collect: read new MTA log lines and relay events into the database (run every minute).

Relay events (optional) are JSON lines, one per event, in files matching [ses] events_glob:
  {"type": "Delivery" | "Bounce" | "DeliveryDelay" | "Complaint" | "Reject",
   "t": "2026-12-20T10:00:00Z", "id": "<relay message id>", "rcpt": ["a@b.c"],
   "smtp": "250 ok", "ms": 1234,                    # Delivery
   "diag": {"a@b.c": "550 5.1.1 ..."}, "btype": "Permanent", "bsub": "General",   # Bounce / DeliveryDelay
   "delay": "MailboxFull",                          # DeliveryDelay
   "ftype": "abuse",                                # Complaint
   "reason": "Bad content"}                         # Reject
ses-relay-kit writes exactly this from Amazon SES notifications; anything else can too.
The relay id is matched against the id in the relay's SMTP reply ("250 Ok <id>").
"""
import glob
import json
import os
import sys
import time
from datetime import datetime

from .config import Config
from .parsers import Exim, Postfix
from .store import Store, private_dir


def full_lines(f, end=None):
    """Lines of a binary file from its current position; a line still being written is left for the next run.
    Afterwards f stands at the start of the first line that was not read."""
    pos = f.tell()
    while end is None or pos < end:
        line = f.readline()
        if not line.endswith(b"\n"):
            break
        pos += len(line)
        yield line.decode("utf-8", "replace").rstrip("\r\n")
    f.seek(pos)


def read_new(store, path, key):
    """Yield lines added to a growing log since the last run; follows one rotation (path.1 or copytruncate)."""
    st = store.meta(key)
    try:
        now = os.stat(path)
    except FileNotFoundError:
        return
    ino = now.st_ino
    if st and st[0] == ino and now.st_size < st[1]:         # truncated in place (logrotate copytruncate)
        st = None
    if st and st[0] != ino:
        old = path + ".1"
        if os.path.exists(old) and os.stat(old).st_ino == st[0]:
            with open(old, "rb") as f:
                f.seek(st[1])
                yield from full_lines(f)
        st = None
    with open(path, "rb") as f:
        f.seek(st[1] if st else 0)
        yield from full_lines(f)
        store.set_meta(key, [os.fstat(f.fileno()).st_ino, f.tell()])


def iso(t):
    try:
        return int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp())
    except (AttributeError, ValueError):
        return int(time.time())


def event_sizes(pattern):
    return {p: os.path.getsize(p) for p in sorted(glob.glob(pattern))} if pattern else {}


def relay_events(store, pattern, sizes=None):
    """sizes: how far each file may be read. It is taken before the MTA log is read: an event that arrives later
    may belong to a message whose log line was not read yet, so it waits for the next run."""
    done = store.meta("event_files", {})
    for p, end in (event_sizes(pattern) if sizes is None else sizes).items():
        name = os.path.basename(p)
        with open(p, "rb") as f:
            f.seek(done.get(name, 0))
            for line in full_lines(f, end):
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
                    elif typ == "Reject":
                        store.recipient(mid, r, status="bounced", t=t,
                                        detail="rejected by the relay: %s" % (e.get("reason") or "-"))
            done[name] = f.tell()
    store.set_meta("event_files", {k: v for k, v in done.items()
                                   if os.path.exists(os.path.join(os.path.dirname(pattern), k))})


def collect(cfg):
    private_dir(cfg.get("general", "db"))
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
    if not os.path.exists(log):
        print("mail-activity: %s does not exist - set [source] log" % log, file=sys.stderr)
    pattern = cfg.get("ses", "events_glob")
    sizes = event_sizes(pattern)
    if s.meta("log_pos") is None and os.path.exists(log + ".1"):     # first run: yesterday's log too
        with open(log + ".1", encoding="utf-8", errors="replace") as f:
            for line in f:
                p.line(line.rstrip("\n"))
    for line in read_new(s, log, "log_pos"):
        p.line(line)
    if hasattr(p, "save"):
        p.save()
    if pattern:
        relay_events(s, pattern, sizes)
    s.expire(cfg.getint("general", "keep_days"))
    s.commit()
    return 0


def main():
    return collect(Config())
