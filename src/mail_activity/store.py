"""SQLite store: one row per message, one per recipient, and a step history per recipient.

Status per recipient: queued, sent (handed to a relay, no final answer yet), delivered, deferred (the local
MTA is retrying), delayed (the relay is retrying), bounced, complaint. A final status never goes back.
"""
import json
import os
import sqlite3
import time

FINAL = ("delivered", "bounced", "complaint")

SCHEMA = """
CREATE TABLE IF NOT EXISTS msg(id TEXT PRIMARY KEY, ts INTEGER, sender TEXT, domain TEXT, auth TEXT,
    subject TEXT, size INTEGER, client TEXT, rev INTEGER);
CREATE TABLE IF NOT EXISTS rcpt(id TEXT, rcpt TEXT, route TEXT, status TEXT, detail TEXT, remote TEXT,
    relay_id TEXT, t INTEGER, PRIMARY KEY(id, rcpt));
CREATE TABLE IF NOT EXISTS ev(id TEXT, rcpt TEXT, t INTEGER, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS link(token TEXT PRIMARY KEY, scope TEXT, created INTEGER, note TEXT);
CREATE INDEX IF NOT EXISTS msg_dom ON msg(domain, ts);
CREATE INDEX IF NOT EXISTS msg_rev ON msg(rev);
CREATE INDEX IF NOT EXISTS rcpt_relay ON rcpt(relay_id);
CREATE INDEX IF NOT EXISTS rcpt_addr ON rcpt(rcpt);
CREATE INDEX IF NOT EXISTS ev_id ON ev(id);
"""


def private_dir(db):
    """create the database directory readable by its owner only: it holds addresses and subjects"""
    d = os.path.dirname(db)
    if d and not os.path.isdir(d):
        os.makedirs(d, mode=0o700)


class Store:
    def __init__(self, path):
        self.c = sqlite3.connect(path, timeout=30)
        self.c.executescript(SCHEMA)
        self.rev = self.meta("rev", 0)

    # ---- meta
    def meta(self, k, default=None):
        r = self.c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_meta(self, k, v):
        self.c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v)))

    def bump(self, mid):
        self.rev += 1
        self.c.execute("UPDATE msg SET rev=? WHERE id=?", (self.rev, mid))

    def commit(self):
        self.set_meta("rev", self.rev)
        self.c.commit()

    # ---- writes used by the parsers
    def known(self, mid):
        return self.c.execute("SELECT 1 FROM msg WHERE id=?", (mid,)).fetchone() is not None

    def add_ev(self, mid, rcpt, t, kind, detail=""):
        last = self.c.execute("SELECT kind, detail FROM ev WHERE id=? AND rcpt=? ORDER BY rowid DESC LIMIT 1",
                              (mid, rcpt)).fetchone()
        if last and last[0] == kind and (last[1] or "") == (detail or ""):
            return
        self.c.execute("INSERT INTO ev VALUES(?,?,?,?,?)", (mid, rcpt, int(t or time.time()), kind, (detail or "")[:300]))

    def message(self, mid, t, sender, auth="", subject="", size=0, client=""):
        sender = (sender or "").lower()
        cur = self.c.execute("INSERT OR IGNORE INTO msg(id, ts, sender, domain, auth, subject, size, client, rev) "
                             "VALUES(?,?,?,?,?,?,?,?,0)",
                             (mid, int(t), sender, sender.rsplit("@", 1)[-1], (auth or "").lower(),
                              (subject or "")[:250], int(size or 0), client or ""))
        if cur.rowcount:
            self.add_ev(mid, "", t, "received", client)
            self.bump(mid)

    def update_message(self, mid, **kw):
        if kw:
            sets = ", ".join("%s=?" % k for k in kw)
            self.c.execute("UPDATE msg SET %s WHERE id=?" % sets, (*kw.values(), mid))
            self.bump(mid)

    def recipient(self, mid, rcpt, **kw):
        rcpt = rcpt.lower()
        cur = self.c.execute("SELECT status FROM rcpt WHERE id=? AND rcpt=?", (mid, rcpt)).fetchone()
        if cur and cur[0] in FINAL and kw.get("status") not in FINAL:
            return
        if cur:
            sets = ", ".join("%s=?" % k for k in kw)
            self.c.execute("UPDATE rcpt SET %s WHERE id=? AND rcpt=?" % sets, (*kw.values(), mid, rcpt))
        else:
            cols = ["id", "rcpt"] + list(kw)
            self.c.execute("INSERT INTO rcpt(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                           (mid, rcpt, *kw.values()))
        if kw.get("status"):
            self.add_ev(mid, rcpt, kw.get("t"), kw["status"], kw.get("detail") or "")
        self.bump(mid)

    def drop(self, mid):
        for t in ("ev", "rcpt", "msg"):
            self.c.execute("DELETE FROM %s WHERE id=?" % t, (mid,))

    def merge(self, mid, into):
        """mid turned out to be the same message as into: move its recipients and steps there"""
        self.c.execute("UPDATE OR REPLACE rcpt SET id=? WHERE id=?", (into, mid))
        self.c.execute("UPDATE ev SET id=? WHERE id=? AND kind != 'received'", (into, mid))
        self.drop(mid)
        self.bump(into)

    def by_relay_id(self, relay_id, rcpt):
        r = self.c.execute("SELECT id FROM rcpt WHERE relay_id=? AND rcpt=?", (relay_id, rcpt.lower())).fetchone()
        return r[0] if r else None

    def expire(self, keep_days):
        old = int(time.time()) - keep_days * 86400
        for t in ("ev", "rcpt"):
            self.c.execute("DELETE FROM %s WHERE id IN (SELECT id FROM msg WHERE ts < ?)" % t, (old,))
        self.c.execute("DELETE FROM msg WHERE ts < ?", (old,))

    # ---- reads
    def rows(self, where, args, limit=100000, order="ts DESC"):
        out = []
        for m in self.c.execute("SELECT id, ts, sender, domain, subject, size, rev FROM msg WHERE %s ORDER BY %s LIMIT ?"
                                % (where, order), (*args, limit)).fetchall():
            evs = self.c.execute("SELECT rcpt, t, kind, detail FROM ev WHERE id=? ORDER BY t, rowid", (m[0],)).fetchall()
            rc = [dict(zip(("rcpt", "route", "status", "detail", "remote", "t"), r)) for r in self.c.execute(
                "SELECT rcpt, route, status, detail, remote, t FROM rcpt WHERE id=? ORDER BY rcpt", (m[0],))]
            for r in rc:
                r["ev"] = [[t, k, d or ""] for rr, t, k, d in evs if rr in ("", r["rcpt"])]
            out.append(dict(zip(("id", "ts", "sender", "domain", "subject", "size", "rev"), m), rcpts=rc))
        return out
