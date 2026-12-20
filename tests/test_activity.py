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
        page = open(os.path.join(d, "www", token, "index.html"), encoding="utf-8").read()
        self.assertIn('"admin": false', page)
        rows = json.load(open(os.path.join(d, "www", token, "w.json"), encoding="utf-8"))["rows"]
        self.assertEqual({r["r"] for r in rows}, {"client@example.org", "slow@example.net", "nobody@example.net"})
        self.assertIn("Sent mail activity | سجل البريد المرسل", page)
        with redirect_stdout(io.StringIO()):
            cli.main(["link", "remove", "example.com"])
        self.assertFalse(os.path.exists(os.path.join(d, "www", token)))
        self.assertEqual(len(Store(cfg.get("general", "db")).c.execute("SELECT * FROM link").fetchall()), 1)
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
