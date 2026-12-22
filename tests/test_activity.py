"""python -m unittest discover -s tests"""
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from email.header import Header

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
DATA = os.path.join(HERE, "data")


def setup(mta, log, events=True, extra=""):
    d = tempfile.mkdtemp(prefix="ma-")
    shutil.copy(os.path.join(DATA, log), os.path.join(d, "log"))
    cfgp = os.path.join(d, "ma.conf")
    with open(cfgp, "w") as f:
        f.write("[general]\ndb = %s/a.db\nlanguage = en+ar\n[source]\nmta = %s\nlog = %s/log\n"
                "[ses]\nevents_glob = %s\n[pages]\noutput_dir = %s/www\n%s"
                % (d, mta, d, os.path.join(DATA, "events-*.jsonl") if events else "", d, extra))
    os.environ["MAIL_ACTIVITY_CONFIG"] = cfgp
    from mail_activity.config import Config
    return d, Config(cfgp)


def status(store):
    return {(r[0], r[1]): r[2] for r in store.c.execute(
        "SELECT m.sender, r.rcpt, r.status FROM rcpt r JOIN msg m ON m.id=r.id")}


class EximTest(unittest.TestCase):
    def test_collect(self):
        from mail_activity.collect import collect
        from mail_activity.store import Store
        d, cfg = setup("exim", "exim_mainlog")
        collect(cfg)
        s = Store(cfg.get("general", "db"))
        st = status(s)
        self.assertEqual(st[("user@example.com", "client@example.org")], "delivered")   # SES event
        self.assertEqual(st[("user@example.com", "colleague@example.com")], "delivered")
        self.assertEqual(st[("user@example.com", "slow@example.net")], "deferred")
        self.assertEqual(st[("user@example.com", "nobody@example.net")], "bounced")
        self.assertFalse(any(k[0] == "stranger@example.net" for k in st))            # not authenticated
        subj = dict(s.c.execute("SELECT id, subject FROM msg").fetchall())
        self.assertEqual(subj["1bbbbb-00000000002-EfGh"], "تست")
        route = dict(s.c.execute("SELECT rcpt, route FROM rcpt").fetchall())
        self.assertEqual(route["client@example.org"], "SES")
        self.assertEqual(route["colleague@example.com"], "local")
        self.assertEqual(route["nobody@example.net"], "direct")
        kinds = [k for (k,) in s.c.execute("SELECT kind FROM ev WHERE rcpt='client@example.org' ORDER BY rowid")]
        self.assertEqual(kinds, ["sent", "delivered"])
        # second run reads nothing new and changes nothing
        rev = s.meta("rev")
        s.c.close()
        collect(cfg)
        self.assertEqual(Store(cfg.get("general", "db")).meta("rev"), rev)
        shutil.rmtree(d, ignore_errors=True)


class PostfixTest(unittest.TestCase):
    def test_collect(self):
        from mail_activity.collect import collect
        from mail_activity.store import Store
        d, cfg = setup("postfix", "postfix_mail.log")
        collect(cfg)
        s = Store(cfg.get("general", "db"))
        st = status(s)
        self.assertEqual(st[("user@example.com", "a@example.org")], "bounced")       # SES bounce event
        self.assertEqual(st[("user@example.com", "me@example.com")], "delivered")
        self.assertEqual(st[("boss@example.com", "gone@example.net")], "bounced")
        self.assertFalse(any(k[0] == "stranger@example.net" for k in st))
        self.assertEqual(s.c.execute("SELECT subject FROM msg WHERE sender='user@example.com'").fetchone()[0], "تجربة")
        self.assertEqual(s.meta("postfix_pending"), {k: v for k, v in s.meta("postfix_pending").items()
                                                     if k != "4XyZ1A2b3C"})
        shutil.rmtree(d, ignore_errors=True)


def parse(cls, lines, **kw):
    from mail_activity.config import DEFAULTS
    from mail_activity.store import Store
    s = Store(":memory:")
    p = cls(s, list(DEFAULTS["routes"].items()), **kw)
    for line in lines:
        p.line(line)
    return s, p


class ParserTest(unittest.TestCase):
    def test_exim_client_and_forged_subject(self):
        from mail_activity.parsers import Exim
        head = "2026-12-20 10:00:00 1aaaaa-0000000000%d-AbCd <= u@example.com H=%s P=esmtp%s S=1 T=\"%s\""
        s, _ = parse(Exim, [
            head % (1, "([192.168.1.5]) [203.0.113.5]:4431", "sa A=login:u@example.com", "Hi"),
            head % (2, "host.example (pc) [2001:db8::5]", "sa A=login:u@example.com", "a [1.2.3.4]"),
            head % (3, "[203.0.113.7]", "sa A=login:u@example.com", "x"),
            head % (4, "evil.example [198.51.100.66]", "", "x A=login:u@example.com P=esmtpsa"),
        ])
        self.assertEqual([r[0] for r in s.c.execute("SELECT client FROM msg ORDER BY id")],
                         ["203.0.113.5", "2001:db8::5", "203.0.113.7"])

    def test_subjects(self):
        from mail_activity.parsers import Exim, decode_subject
        text = "عرض أسعار طويل لا يتسع في سطر واحد"
        words = Header(text, "utf-8", maxlinelen=40).encode()
        self.assertEqual(decode_subject(words), text)
        self.assertEqual(decode_subject("Re: =?UTF-8?Q?Caf=C3=A9_au?= lait"), "Re: Café au lait")
        self.assertEqual(decode_subject("=?windows-1256?B?x+Hh?= =?utf-8?Q?_ok?="), "الل ok")
        self.assertEqual(decode_subject("plain  text"), "plain text")
        self.assertEqual(decode_subject("=?no-such?B?QUJD?="), "ABC")
        for n in range(20, len(words)):                                     # cut anywhere: no garbage, no crash
            got = decode_subject(words[:n])
            if got.endswith("…"):
                self.assertTrue(text.startswith(got[:-1].rstrip()), (n, got))
        s, _ = parse(Exim, ["2026-12-20 10:00:00 1aaaaa-00000000001-AbCd <= u@example.com H=[203.0.113.5] A=l:u S=1 T=\"%s\""
                            % words.replace("\n", "\\n")])
        self.assertEqual(s.c.execute("SELECT subject FROM msg").fetchone()[0], text)

    FILTER = [
        "2026-12-20T10:00:00+00:00 mx postfix/submission/smtpd[1]: AAAAA11111: client=pc[203.0.113.5], sasl_method=PLAIN, sasl_username=u@example.com",
        "2026-12-20T10:00:00+00:00 mx postfix/qmgr[2]: AAAAA11111: from=<u@example.com>, size=900, nrcpt=2 (queue active)",
        "2026-12-20T10:00:01+00:00 mx postfix/smtpd[3]: BBBBB22222: client=localhost[127.0.0.1]",
        "2026-12-20T10:00:01+00:00 mx postfix/qmgr[2]: BBBBB22222: from=<u@example.com>, size=1200, nrcpt=2 (queue active)",
        "2026-12-20T10:00:01+00:00 mx postfix/lmtp[4]: BBBBB22222: to=<me@example.com>, relay=mx[private/dovecot-lmtp], delay=0.1, dsn=2.0.0, status=sent (250 2.0.0 Saved)",
        "2026-12-20T10:00:02+00:00 mx postfix/lmtp[5]: AAAAA11111: to=<me@example.com>, relay=127.0.0.1[127.0.0.1]:10024, delay=2, dsn=2.0.0, status=sent (250 2.0.0 from MTA(smtp:[127.0.0.1]:10025): 250 2.0.0 Ok: queued as BBBBB22222)",
        "2026-12-20T10:00:02+00:00 mx postfix/lmtp[5]: AAAAA11111: to=<no@example.net>, relay=127.0.0.1[127.0.0.1]:10024, delay=2, dsn=2.0.0, status=sent (250 2.0.0 from MTA(smtp:[127.0.0.1]:10025): 250 2.0.0 Ok: queued as BBBBB22222)",
        "2026-12-20T10:00:02+00:00 mx postfix/qmgr[2]: AAAAA11111: removed",
        "2026-12-20T10:00:03+00:00 mx postfix/smtp[6]: BBBBB22222: to=<no@example.net>, relay=mx.example.net[198.51.100.9]:25, delay=2, dsn=5.1.1, status=bounced (host said: 550 5.1.1 unknown)",
        "2026-12-20T10:00:03+00:00 mx postfix/qmgr[2]: BBBBB22222: removed",
    ]

    def test_postfix_content_filter(self):
        from mail_activity.parsers import Postfix
        for track in ("authenticated", "all"):
            s, p = parse(Postfix, self.FILTER, track=track)
            self.assertEqual(s.c.execute("SELECT sender, client FROM msg").fetchall(), [("u@example.com", "203.0.113.5")])
            self.assertEqual(dict(s.c.execute("SELECT rcpt, status FROM rcpt").fetchall()),
                             {"me@example.com": "delivered", "no@example.net": "bounced"}, track)
            self.assertEqual(p.pending, {})

    def test_postfix_filter_inbound(self):
        from mail_activity.parsers import Postfix
        s, p = parse(Postfix, [l.replace(", sasl_method=PLAIN, sasl_username=u@example.com", "") for l in self.FILTER])
        self.assertEqual(s.c.execute("SELECT count(*) FROM msg").fetchone()[0], 0)
        self.assertEqual(p.pending, {})


    def test_postfix_address_probe(self):
        from mail_activity.parsers import Postfix
        s, _ = parse(Postfix, [
            "2026-12-20T10:00:00+00:00 mx postfix/qmgr[2]: CCCCC33333: from=<double-bounce@mx.example.com>, size=240, nrcpt=1 (queue active)",
            "2026-12-20T10:00:01+00:00 mx postfix/smtp[6]: CCCCC33333: to=<x@example.com>, relay=10.0.0.5[10.0.0.5]:25, delay=1, dsn=2.1.5, status=deliverable (250 2.1.5 ok)",
        ], track="all")
        self.assertEqual(s.c.execute("SELECT count(*) FROM msg").fetchone()[0], 0)


class CollectTest(unittest.TestCase):
    LINE = "2026-12-20 10:00:0%d 1aaaaa-0000000000%d-AbCd <= u@example.com H=[203.0.113.5] P=esmtpsa A=l:u S=1 T=\"n%d\"\n"

    def test_growing_log(self):
        from mail_activity.collect import read_new
        from mail_activity.store import Store
        d = tempfile.mkdtemp(prefix="ma-")
        log, s = os.path.join(d, "log"), Store(":memory:")
        a, b, c = (self.LINE % (i, i, i) for i in (1, 2, 3))

        def read():
            return [x[-3:-1] for x in read_new(s, log, "pos")]

        def write(mode, text):
            with open(log, mode, newline="") as f:
                f.write(text)
        write("w", a + b[:40])                                    # the second line is only half written
        self.assertEqual(read(), ["n1"])
        write("a", b[40:])
        self.assertEqual(read(), ["n2"])
        self.assertEqual(read(), [])
        write("w", c)                                             # copytruncate
        self.assertEqual(read(), ["n3"])
        if os.name != "nt":
            write("a", a)
            os.rename(log, log + ".1")                            # normal rotation
            write("w", b)
            self.assertEqual(read(), ["n1", "n2"])
        shutil.rmtree(d, ignore_errors=True)

    def test_event_before_log_line(self):
        from mail_activity.collect import event_sizes, relay_events
        from mail_activity.store import Store
        d, s = tempfile.mkdtemp(prefix="ma-"), Store(":memory:")
        glob = os.path.join(d, "events-*.jsonl")
        with open(os.path.join(d, "events-1.jsonl"), "w") as f:
            f.write("")
        sizes = event_sizes(glob)
        with open(os.path.join(d, "events-1.jsonl"), "w") as f:   # arrives while the log is being read
            f.write(json.dumps({"type": "Reject", "t": "2026-12-20T10:00:03Z", "id": "R1", "rcpt": ["a@example.org"],
                                "reason": "Bad content"}) + "\n")
        relay_events(s, glob, sizes)
        s.message("m", 1, "u@example.com")
        s.recipient("m", "a@example.org", status="sent", relay_id="R1", t=1)
        relay_events(s, glob)
        self.assertEqual(s.c.execute("SELECT status FROM rcpt").fetchone()[0], "bounced")
        shutil.rmtree(d, ignore_errors=True)


class PagesTest(unittest.TestCase):
    def test_links_and_pages(self):
        from mail_activity import cli
        from mail_activity.store import Store
        d, cfg = setup("exim", "exim_mainlog")
        # move the sample to "now" so it falls inside the page window
        with open(os.path.join(d, "log")) as f:
            text = f.read().replace("2026-12-20 10:0", time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 3600))[:-1])
        with open(os.path.join(d, "log"), "w") as f:
            f.write(text)
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["collect"])
            cli.main(["link", "add", "example.com"])
            cli.main(["link", "add", "*", "admin"])
        token = out.getvalue().split()[0]
        with open(os.path.join(d, "www", token, "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('"admin": false', page)
        with open(os.path.join(d, "www", token, "w.json"), encoding="utf-8") as f:
            rows = json.load(f)["rows"]
        self.assertEqual({r["r"] for r in rows}, {"client@example.org", "slow@example.net", "nobody@example.net"})
        self.assertIn("Sent mail activity | سجل البريد المرسل", page)
        with redirect_stdout(io.StringIO()):
            cli.main(["link", "remove", "example.com"])
        self.assertFalse(os.path.exists(os.path.join(d, "www", token)))
        self.assertEqual(len(Store(cfg.get("general", "db")).c.execute("SELECT * FROM link").fetchall()), 1)
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
