"""mail-activity - outgoing mail log with per-domain status pages.

usage:
  mail-activity collect                    read new log lines + relay events (cron, every minute)
  mail-activity pages                      rebuild the static pages (cron, every 2 minutes)
  mail-activity run                        collect + pages
  mail-activity link add DOMAIN [NOTE]     new secret page for one domain ('*' = every domain, for admins)
  mail-activity link list
  mail-activity link remove TOKEN|DOMAIN
  mail-activity search TERM [DAYS]         domain, address or part of one, in the terminal
  mail-activity export REV [LIMIT]         JSON of messages changed after REV (for other tools)
"""
import json
import os
import sys
import time

from . import __version__, collect, pages
from .config import Config
from .store import Store, private_dir

ICON = {"delivered": "OK  ", "sent": "SENT", "queued": "WAIT", "deferred": "WAIT", "delayed": "WAIT",
        "bounced": "FAIL", "complaint": "SPAM"}


def store(cfg):
    private_dir(cfg.get("general", "db"))
    return Store(cfg.get("general", "db"))


def url(cfg, token):
    base = cfg.get("pages", "base_url", fallback="")
    return (base.rstrip("/") + "/" + token + "/") if base else token


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    cfg = Config()
    cmd = a[0] if a else ""
    if cmd in ("--version", "version"):
        print("mail-activity " + __version__)
        return 0
    if cmd == "collect":
        return collect.collect(cfg)
    if cmd == "pages":
        pages.build(cfg)
        return 0
    if cmd == "run":
        collect.collect(cfg)
        pages.build(cfg)
        return 0
    if cmd == "link" and len(a) >= 2:
        s = store(cfg)
        if a[1] == "add" and len(a) >= 3:
            print(url(cfg, pages.add_link(s, a[2].lower(), " ".join(a[3:]))))
            pages.build(cfg)
            return 0
        if a[1] == "list":
            for token, scope, created, note in pages.links(s):
                print("%-30s %s  %s  %s" % (scope, time.strftime("%Y-%m-%d", time.localtime(created)),
                                            url(cfg, token), note))
            return 0
        if a[1] == "remove" and len(a) >= 3:
            n = pages.remove_link(s, a[2].lower() if "." in a[2] or a[2] == "*" else a[2])
            pages.build(cfg)
            print("removed %d link(s)" % n)
            return 0
    if cmd == "search" and len(a) >= 2:
        s = store(cfg)
        term = a[1].lower()
        days = int(a[2]) if len(a) > 2 else 7
        like = "%" + term + "%"
        found = s.rows("ts >= ? AND (sender LIKE ? OR domain = ? OR id IN (SELECT id FROM rcpt WHERE rcpt LIKE ?))",
                       (int(time.time()) - days * 86400, like, term, like), 30)
        if not found:
            print("no outgoing mail matching %s in the last %d days" % (term, days))
        for m in found:
            print('%s  %s  "%s"' % (time.strftime("%m-%d %H:%M", time.localtime(m["ts"])), m["sender"],
                                    (m["subject"] or "(no subject)")[:60]))
            for r in m["rcpts"]:
                why = " - " + r["detail"][:90] if r["status"] in ("bounced", "deferred", "delayed", "complaint") else ""
                print("   %s %s (%s)%s" % (ICON.get(r["status"], "?"), r["rcpt"], r["route"], why))
        return 0
    if cmd == "export" and len(a) >= 2:
        s = store(cfg)
        since, limit = int(a[1]), int(a[2]) if len(a) > 2 else 5000
        data = s.rows("rev > ?", (since,), limit, "rev ASC")
        print(json.dumps({"rev": max([m["rev"] for m in data], default=since), "more": len(data) >= limit,
                          "messages": data}, ensure_ascii=False))
        return 0
    print(__doc__.strip())
    return 2


if __name__ == "__main__":
    sys.exit(main())
