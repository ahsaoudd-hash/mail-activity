"""MTA log parsers. Each one turns log lines into Store calls (message / recipient)."""
import email.header
import re
import time
from datetime import datetime

RELAY_ID = re.compile(r"^250[ -](?:2\.\d\.\d )?Ok:? (?:queued as )?(\S+)", re.I)


def decode_subject(s):
    try:
        return str(email.header.make_header(email.header.decode_header(s)))[:250]
    except Exception:                       # noqa: BLE001 - broken encodings stay as they are
        return s[:250]


def classify(remote, local, routes):
    """'local' (mailbox on this server), a relay label from [routes], or 'direct'."""
    if local:
        return "local"
    r = (remote or "").lower()
    for suffix, label in routes:
        if suffix and suffix in r:
            return label
    return "direct"


def first_status(route):
    return "delivered" if route in ("local", "direct") else "sent"


# ------------------------------------------------------------------------------------------ Exim
EXIM_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.\d+)?(?: [+-]\d{4})? (?:\[\d+\] )?"
                       r"(\w{6}-\w{6,11}-\w{2,4}) (<=|=>|->|==|\*\*) (.*)$")


def _field(rest, name):
    m = re.search(r"(?:^| )" + name + r"=(\S+)", rest)
    return m.group(1) if m else ""


def _unoct(s):
    """Exim writes non-ASCII subject bytes as \\ooo octal (raw UTF-8 subjects) -> text."""
    b, i = bytearray(), 0
    while i < len(s):
        if s[i] == "\\" and re.match(r"[0-7]{3}", s[i + 1:i + 4]):
            b.append(int(s[i + 1:i + 4], 8))
            i += 4
        elif s[i] == "\\" and i + 1 < len(s):
            b += s[i + 1].encode()
            i += 2
        else:
            b += s[i].encode()
            i += 1
    return b.decode("utf-8", "replace")


def _exim_addr(rest):
    m = re.match(r"(\S+) <([^>]+)>", rest)
    a = m.group(2) if m else rest.split(" ", 1)[0]
    return a.strip("<>").lower()


class Exim:
    """Needs `log_selector = +subject` for subjects (and +tls_sni is handy)."""

    def __init__(self, store, routes, track="authenticated"):
        self.s, self.routes, self.track = store, routes, track

    def line(self, line):
        m = EXIM_LINE.match(line)
        if not m:
            return
        ts, mid, flag, rest = m.groups()
        t = int(time.mktime(time.strptime(ts, "%Y-%m-%d %H:%M:%S")))
        if flag == "<=":
            if rest.startswith("<>") or (self.track == "authenticated" and " A=" not in rest):
                return
            subj = re.search(r' T="((?:[^"\\]|\\.)*)"', rest)
            ip = re.search(r"\[([0-9a-fA-F.:]+)\]", rest)
            self.s.message(mid, t, rest.split(" ", 1)[0], auth=_field(rest, "A").split(":", 1)[-1],
                           subject=decode_subject(_unoct(subj.group(1))) if subj else "",
                           size=int(_field(rest, "S") or 0), client=ip.group(1) if ip else "")
            return
        if not self.s.known(mid):
            return
        rcpt = _exim_addr(rest)
        remote = _field(rest, "H")
        route = classify(remote, not remote and flag in ("=>", "->"), self.routes)
        if flag in ("=>", "->"):
            cm = re.search(r' C="([^"]*)"', rest)
            conf = cm.group(1) if cm else ""
            rid = RELAY_ID.match(conf) if route not in ("local", "direct") else None
            self.s.recipient(mid, rcpt, route=route, status=first_status(route),
                             detail=conf[:300] or ("delivered to the mailbox" if route == "local" else ""),
                             remote=remote, relay_id=rid.group(1) if rid else None, t=t)
        elif flag == "==":
            d = rest.split(" defer ", 1)[-1] if " defer " in rest else rest
            self.s.recipient(mid, rcpt, route=route, status="deferred", detail=d[:300], t=t)
        elif flag == "**":
            d = rest.split(": ", 1)[-1] if ": " in rest else rest
            self.s.recipient(mid, rcpt, route=route, status="bounced", detail=d[:300], t=t)


# ------------------------------------------------------------------------------------------ Postfix
PF_LINE = re.compile(r"^(?P<ts>\d{4}-\d\d-\d\dT\S+|\w{3} +\d+ \d\d:\d\d:\d\d) \S+ "
                     r"(?P<prog>[\w.-]+(?:/[\w.-]+)+)\[\d+\]: (?P<qid>[0-9A-Za-z]{5,}): (?P<rest>.*)$")
LOCAL_AGENTS = ("lmtp", "local", "virtual", "pipe")


def pf_time(ts):
    if "T" in ts:
        return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
    now = time.localtime()
    t = time.mktime(time.strptime("%d %s" % (now.tm_year, " ".join(ts.split())), "%Y %b %d %H:%M:%S"))
    if t > time.time() + 86400:             # 'Dec 31' read in January
        t = time.mktime(time.strptime("%d %s" % (now.tm_year - 1, " ".join(ts.split())), "%Y %b %d %H:%M:%S"))
    return int(t)


class Postfix:
    """Postfix logs a message over several lines keyed by the queue id. Subjects need a header check:
         header_checks = regexp:/etc/postfix/header_checks     /^Subject:/ WARN
    """

    def __init__(self, store, routes, track="authenticated", programs=("postfix",)):
        self.s, self.routes, self.track = store, routes, track
        self.programs = tuple(programs)
        self.pending = store.meta("postfix_pending", {})     # qid -> {t, auth, client, subject, mid}

    def save(self):
        cutoff = time.time() - 3 * 86400
        self.pending = {k: v for k, v in self.pending.items() if v.get("t", 0) > cutoff}
        self.s.set_meta("postfix_pending", self.pending)

    def line(self, line):
        m = PF_LINE.match(line)
        if not m or not m.group("prog").startswith(self.programs):
            return
        prog, qid, rest = m.group("prog"), m.group("qid"), m.group("rest")
        agent = prog.rsplit("/", 1)[-1]
        t = pf_time(m.group("ts"))
        p = self.pending.setdefault(qid, {"t": t})
        if agent == "smtpd" and rest.startswith("client="):
            ip = re.search(r"\[([0-9a-fA-F.:]+)\]", rest)
            p["client"] = ip.group(1) if ip else ""
            sa = re.search(r"sasl_username=(\S+)", rest)
            if sa:
                p["auth"] = sa.group(1).rstrip(",")
        elif agent == "cleanup" and "header Subject: " in rest:
            subj = rest.split("header Subject: ", 1)[1].rsplit(" from ", 1)[0]
            p["subject"] = decode_subject(subj)
            if p.get("mid"):
                self.s.update_message(p["mid"], subject=p["subject"])
        elif agent == "qmgr" and rest.startswith("from=<"):
            sender = rest[6:].split(">", 1)[0]
            if p.get("mid") or not sender:
                return
            if self.track == "authenticated" and not p.get("auth"):
                return
            size = re.search(r"size=(\d+)", rest)
            p["mid"] = "%s-%d" % (qid, p["t"])
            self.s.message(p["mid"], p["t"], sender, auth=p.get("auth", ""), subject=p.get("subject", ""),
                           size=int(size.group(1)) if size else 0, client=p.get("client", ""))
        elif rest.startswith("to=<") and p.get("mid"):
            rcpt = rest[4:].split(">", 1)[0]
            relay = re.search(r"relay=([^,\s]+)", rest)
            relay = relay.group(1) if relay else ""
            st = re.search(r"status=(\w+) \((.*)\)$", rest)
            if not st:
                return
            local = agent in LOCAL_AGENTS or relay.startswith(("private/", "local", "dovecot"))
            route = classify(relay, local, self.routes)
            status, why = st.groups()
            if status == "sent":
                rid = RELAY_ID.match(why) if route not in ("local", "direct") else None
                self.s.recipient(p["mid"], rcpt, route=route, status=first_status(route), detail=why[:300],
                                 remote=relay, relay_id=rid.group(1) if rid else None, t=t)
            elif status == "deferred":
                self.s.recipient(p["mid"], rcpt, route=route, status="deferred", detail=why[:300], t=t)
            elif status in ("bounced", "expired"):
                self.s.recipient(p["mid"], rcpt, route=route, status="bounced", detail=why[:300], t=t)
        elif agent == "qmgr" and rest == "removed":
            self.pending.pop(qid, None)
        if not p.get("mid") and len(p) == 1:
            self.pending.pop(qid, None)               # nothing learned from this line
