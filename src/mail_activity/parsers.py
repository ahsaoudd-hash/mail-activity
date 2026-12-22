"""MTA log parsers. Each one turns log lines into Store calls (message / recipient)."""
import binascii
import re
import time
from datetime import datetime

RELAY_ID = re.compile(r"^250[ -](?:2\.\d\.\d )?Ok:? (?:queued as )?(\S+)", re.I)


WORD = re.compile(r"=\?([^?\s*]+)(?:\*[^?\s]*)?\?([bq])\?([^?\s]*)(\?=)?", re.I)


def decode_subject(s):
    """RFC 2047 subject -> text. Both MTAs cut long subjects in the log, so the last encoded word may be incomplete:
    what is there is decoded and followed by an ellipsis."""
    out, run, charset, end, cut = [], b"", None, 0, False

    def flush(broken=False):
        if run:
            try:
                text = run.decode(charset, "replace")
            except LookupError:
                text = run.decode("utf-8", "replace")
            out.append(text.rstrip("\ufffd") if broken else text)
    for m in WORD.finditer(s):
        gap = s[end:m.start()]
        if not end or gap.strip() or m.group(1).lower() != charset:     # else: one text split over several words
            flush()
            run = b""
            if not end or gap.strip():
                out.append(gap)
        charset, end, cut = m.group(1).lower(), m.end(), not m.group(4)
        data = m.group(3)
        if m.group(2) in "bB":
            data = re.sub(r"[^A-Za-z0-9+/]", "", data)
            data = data[:len(data) - 1] if len(data) % 4 == 1 else data
            run += binascii.a2b_base64(data + "=" * (-len(data) % 4))
        else:
            run += re.sub(rb"=([0-9A-Fa-f]{2})", lambda x: bytes([int(x.group(1), 16)]),
                          re.sub(r"=[0-9A-Fa-f]?$", "", data).replace("_", " ").encode())
    flush(cut)
    out.append("\u2026" if cut else s[end:])
    return " ".join("".join(out).split())[:250]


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


EXIM_SUBJECT = re.compile(r' T="((?:[^"\\]|\\.)*)"')
# H=host (helo) [ip]: the helo itself may be an address in brackets, e.g. H=([192.168.1.5]) [203.0.113.5]
EXIM_CLIENT = re.compile(r"(?:^| )H=(?:[^ ([]\S* )?(?:\([^)]*\) )?\[([0-9a-fA-F.:]+)\]")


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
        elif s[i] == "\\" and s[i + 1:i + 2] in ("n", "r", "t"):     # a folded header line
            b += b" "
            i += 2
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
            subj = EXIM_SUBJECT.search(rest)
            if subj:                            # the subject is the sender's text: ' A=...' in it means nothing
                rest = rest[:subj.start()] + rest[subj.end():]
            if rest.startswith("<>") or (self.track == "authenticated" and not _field(rest, "A")):
                return
            ip = EXIM_CLIENT.search(rest)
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
FILTERED = re.compile(r"relay=(?:127\.0\.0\.1|localhost|::1)\[.*status=sent \(250 .*queued as ([0-9A-Za-z]{5,})\)+$")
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

    Content filters (amavis on iRedMail and ISPConfig): the filter hands the message back to Postfix under a new
    queue id, without the login. The first queue id's "250 ... queued as <new id>" from this same host joins the
    two. The new id can be delivered before that line is logged, so its deliveries are held until then.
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
            if p["client"] in ("127.0.0.1", "::1"):
                p["held"] = []                  # maybe a filter handing a message back
            sa = re.search(r"sasl_username=(\S+)", rest)
            if sa:
                p["auth"] = sa.group(1).rstrip(",")
                p.pop("held", None)
        elif agent == "cleanup" and "header Subject: " in rest:
            subj = rest.split("header Subject: ", 1)[1].rsplit(" from ", 1)[0]
            p["subject"] = decode_subject(subj.replace("?=? =?", "?= =?"))      # Postfix logs a line break as "?"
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
            p.pop("held", None)
            self.s.message(p["mid"], p["t"], sender, auth=p.get("auth", ""), subject=p.get("subject", ""),
                           size=int(size.group(1)) if size else 0, client=p.get("client", ""))
        elif rest.startswith("to=<") and FILTERED.search(rest):
            new = FILTERED.search(rest).group(1)
            child = self.pending.pop(new, None) or {"t": t}
            if p.get("mid"):
                if child.get("mid") not in (None, p["mid"]):    # track = all: the second queue id was stored as its own message
                    self.s.merge(child["mid"], p["mid"])
                self.pending[new] = {"t": child["t"], "mid": p["mid"]}
                for old in child.get("held") or []:
                    self.line(old)
                if child.get("done"):
                    self.pending.pop(new, None)
        elif rest.startswith("to=<") and "held" in p:
            p["held"].append(line)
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
            elif status in ("deliverable", "undeliverable"):    # an address probe (reject_unverified_*), not mail
                self.s.drop(p.pop("mid"))
            elif status in ("bounced", "expired"):
                self.s.recipient(p["mid"], rcpt, route=route, status="bounced", detail=why[:300], t=t)
        elif agent == "qmgr" and rest == "removed":
            if p.get("held"):
                p["done"] = 1                   # the filter's answer may still come
            else:
                self.pending.pop(qid, None)
        if not p.get("mid") and len(p) == 1:
            self.pending.pop(qid, None)               # nothing learned from this line
