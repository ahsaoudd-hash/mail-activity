"""Build a demo page with made-up data:  python examples/demo.py [outdir] [language]
Then open <outdir>/<token>/index.html through any local web server (the page fetches d/w/m.json)."""
import os
import random
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="mail-activity-demo-")
lang = sys.argv[2] if len(sys.argv) > 2 else "en"
os.makedirs(out, exist_ok=True)
cfgp = os.path.join(out, "demo.conf")
with open(cfgp, "w") as f:
    f.write("[general]\ndb = %s/demo.db\nlanguage = %s\n[pages]\noutput_dir = %s/www\n" % (out, lang, out))
os.environ["MAIL_ACTIVITY_CONFIG"] = cfgp

from mail_activity import pages            # noqa: E402
from mail_activity.config import Config    # noqa: E402
from mail_activity.store import Store      # noqa: E402

cfg = Config(cfgp)
if os.path.exists(cfg.get("general", "db")):
    os.unlink(cfg.get("general", "db"))
s = Store(cfg.get("general", "db"))
random.seed(7)
senders = ["sales@example.com", "info@example.com", "accounts@example.com"]
rcpts = ["orders@example.org", "jane@example.net", "procurement@example.net", "team@example.org",
         "old.contact@example.net", "ceo@example.org", "billing@example.net"]
subjects = ["Quotation #2231", "Invoice December", "Meeting tomorrow", "Re: delivery schedule", "Price list 2027",
            "Contract draft", "Welcome aboard"]
now = int(time.time())
for i in range(60):
    t = now - random.randint(60, 6 * 86400)
    mid = "1demo%d-%011d-Ab%02d" % (i % 10, i, i % 100)
    s.message(mid, t, random.choice(senders), auth="x", subject=random.choice(subjects),
              size=random.randint(20, 9000) * 1024, client="203.0.113.%d" % random.randint(2, 200))
    for r in random.sample(rcpts, random.randint(1, 2)):
        roll = random.random()
        s.recipient(mid, r, route="SES", status="sent", detail="250 Ok 0102018c-demo", remote="email-smtp.example",
                    relay_id="demo-%d" % i, t=t + 1)
        if roll < 0.75:
            s.recipient(mid, r, status="delivered", detail="250 2.6.0 Queued as ABC (in 1.4s)", t=t + 3)
        elif roll < 0.85:
            s.recipient(mid, r, status="delayed", detail="MailboxFull: 452 4.2.2 Mailbox full", t=t + 600)
        elif roll < 0.95:
            s.recipient(mid, r, status="bounced", detail="550 5.1.1 The email account does not exist (Permanent/General)",
                        t=t + 4)
s.commit()
token = pages.add_link(s, "example.com", "demo")
pages.build(cfg)
print(os.path.join(out, "www", token, "index.html"))
