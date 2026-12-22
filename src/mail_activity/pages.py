"""Static pages: one directory per secret link under [pages] output_dir:
    <output_dir>/<token>/index.html   (last 24 h inline)  d.json / w.json / m.json  (24 h / 7 d / N days)
Any web server can serve them; no code runs on the web side. A token is the only key, so serve over HTTPS,
send `Referrer-Policy: no-referrer`, and keep directory listing off.
"""
import html
import json
import os
import re
import secrets
import shutil
import time

from .store import Store, private_dir

TOKEN_RX = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
HERE = os.path.dirname(os.path.abspath(__file__))

TEXT = {
    "title": ("Sent mail activity", "سجل البريد المرسل"),
    "updated": ("updated:", "آخر تحديث:"),
    "per_d": ("Last 24 hours", "آخر 24 ساعة"),
    "per_w": ("Last 7 days", "آخر 7 أيام"),
    "per_m": ("Last 30 days", "آخر 30 يوماً"),
    "search": ("Search: recipient, sender or subject", "بحث: المستلم، المرسل أو الموضوع"),
    "refresh": ("Refresh", "تحديث"),
    "close": ("Close", "إغلاق"),
    "details": ("Message details", "تفاصيل الرسالة"),
    "all": ("All", "كل الحالات"),
    "total": ("Total", "المجموع"),
    "c_ok": ("Delivered", "وصلت"),
    "c_info": ("Sent", "أُرسلت"),
    "c_warn": ("Retrying", "إعادة محاولة"),
    "c_bad": ("Not delivered", "لم تصل"),
    "st_delivered": ("Delivered", "وصلت"),
    "st_sent": ("Sent", "أُرسلت"),
    "st_queued": ("Queued", "بالانتظار"),
    "st_deferred": ("Retrying", "إعادة محاولة"),
    "st_delayed": ("Retrying", "إعادة محاولة"),
    "st_bounced": ("Not delivered", "لم تصل"),
    "st_complaint": ("Spam report", "بلاغ سبام"),
    "time": ("Time", "الوقت"),
    "date": ("Date", "الوقت"),
    "from": ("From", "من"),
    "to": ("To", "إلى"),
    "subject": ("Subject", "الموضوع"),
    "status": ("Status", "الحالة"),
    "route": ("Route", "طريق الإرسال"),
    "size": ("Size", "الحجم"),
    "id": ("ID", "المعرّف"),
    "events": ("Events", "المراحل"),
    "none": ("No messages", "لا توجد رسائل"),
    "more": ("Showing 500 of {n} - use search", "يتم عرض 500 من {n} - استخدم البحث"),
    "r_local": ("Internal", "داخلي"),
    "r_direct": ("Direct", "مباشر"),
    "ev_received": ("Accepted by our mail server", "استلمها خادمنا من جهاز المرسل"),
    "ev_sent": ("Handed to the sending service", "سُلّمت لخدمة الإرسال"),
    "ev_delivered": ("Accepted by the recipient's server", "قبلها خادم المستلم"),
    "ev_mailbox": ("Delivered to the mailbox", "وصلت إلى صندوق المستلم"),
    "ev_deferred": ("Temporary failure, retrying", "تأخير مؤقت، إعادة محاولة"),
    "ev_delayed": ("Delayed, still retrying", "تأخير، ما زالت المحاولة مستمرة"),
    "ev_bounced": ("Rejected by the recipient's server", "رفضها خادم المستلم"),
    "ev_complaint": ("Recipient reported it as spam", "أبلغ المستلم عنها كرسالة مزعجة"),
    "ev_queued": ("Queued", "بالانتظار"),
    "no_final": ("No final answer from the recipient's server yet.", "لم يصل تأكيد نهائي من خادم المستلم بعد."),
    "help": ('"Sent" means the message left the server through a relay and no final confirmation came back yet. '
             '"Not delivered" shows the reason given by the recipient\'s server. Click a message to see its steps.',
             '"أُرسلت" تعني أن الرسالة خرجت من الخادم عبر خدمة الإرسال ولم يصل تأكيد نهائي بعد. '
             '"لم تصل" تعرض سبب الرفض من خادم المستلم. اضغط على أي رسالة لعرض مراحلها.'),
}


def texts(lang):
    out = {}
    for k, (en, ar) in TEXT.items():
        if lang == "ar":
            out[k] = ar
        elif lang in ("en+ar", "ar+en"):
            out[k] = ("%s | %s" % (ar, en)) if lang == "ar+en" else ("%s | %s" % (en, ar))
        else:
            out[k] = en
    return out


# ---------------------------------------------------------------- links
def add_link(store, scope, note=""):
    token = secrets.token_urlsafe(24)
    store.c.execute("INSERT INTO link VALUES(?,?,?,?)", (token, scope, int(time.time()), note))
    store.c.commit()
    return token


def remove_link(store, what):
    n = store.c.execute("DELETE FROM link WHERE token=? OR scope=?", (what, what)).rowcount
    store.c.commit()
    return n


def links(store):
    return store.c.execute("SELECT token, scope, created, note FROM link ORDER BY scope").fetchall()


# ---------------------------------------------------------------- build
def flat(store, scope, days, skip_internal):
    since = int(time.time()) - days * 86400
    if scope == "*":
        msgs = store.rows("ts >= ?", (since,))
    else:
        msgs = store.rows("ts >= ? AND domain = ?", (since, scope))
    out = []
    for m in msgs:
        for r in m["rcpts"]:
            if skip_internal and r["rcpt"].rsplit("@", 1)[-1] == m["domain"]:
                continue
            out.append({"t": m["ts"], "s": m["sender"], "r": r["rcpt"], "j": m["subject"] or "", "st": r["status"],
                        "d": r["detail"] or "", "rt": r["route"] or "", "z": int((m["size"] or 0) / 1024),
                        "id": m["id"], "h": r["ev"]})
    return out


def write_atomic(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def build(cfg):
    out_dir = cfg.get("pages", "output_dir")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
        os.chmod(out_dir, 0o711)            # the web server can open a page, nobody can list the links
    private_dir(cfg.get("general", "db"))
    store = Store(cfg.get("general", "db"))
    lang = cfg.get("general", "language")
    t = texts(lang)
    t["title"] = cfg.get("pages", "title") if cfg.get("pages", "title") != "Sent mail activity" else t["title"]
    days = cfg.getint("pages", "page_days")
    t["per_m"] = t["per_m"].replace("30", str(days))
    skip = cfg.getbool("pages", "skip_internal")
    hide = None
    if cfg.getbool("pages", "hide_relay_names"):
        names = [re.escape(k) for k, _ in cfg.routes()] + [re.escape(v) for _, v in cfg.routes()]
        hide = "|".join(sorted(set(names), key=len, reverse=True))
    with open(os.path.join(HERE, "page.html"), encoding="utf-8") as f:
        tpl = f.read()
    updated = time.strftime("%Y-%m-%d %H:%M")
    keep = set()
    for token, scope, _, _ in links(store):
        if not TOKEN_RX.match(token):
            continue
        rows = flat(store, scope, days, skip)
        now = time.time()
        per = {"d": [r for r in rows if r["t"] > now - 86400], "w": [r for r in rows if r["t"] > now - 7 * 86400],
               "m": rows}
        conf = {"t": t, "tz": cfg.get("general", "timezone"), "hide": hide, "admin": scope == "*"}
        page = (tpl.replace("__LANG__", "ar" if lang.startswith("ar") else "en")
                .replace("__DIR__", "rtl" if lang.startswith("ar") else "ltr")
                .replace("__TITLE__", html.escape(t["title"]))
                .replace("__SCOPE__", html.escape("all domains" if scope == "*" else scope))
                .replace("__COLOR__", html.escape(cfg.get("pages", "brand_color")))
                .replace("__UPDATED__", updated)
                .replace("__CFG__", json.dumps(conf, ensure_ascii=False).replace("</", "<\\/"))
                .replace("__DATA__", json.dumps(per["d"], ensure_ascii=False).replace("</", "<\\/")))
        d = os.path.join(out_dir, token)
        os.makedirs(d, exist_ok=True)
        write_atomic(os.path.join(d, "index.html"), page)
        for k, v in per.items():
            write_atomic(os.path.join(d, k + ".json"), json.dumps({"u": updated, "rows": v}, ensure_ascii=False))
        keep.add(token)
    for e in os.listdir(out_dir):
        if TOKEN_RX.match(e) and e not in keep and os.path.isdir(os.path.join(out_dir, e)):
            shutil.rmtree(os.path.join(out_dir, e))
    for fn, txt in (("robots.txt", "User-agent: *\nDisallow: /\n"),
                    ("index.html", "<!DOCTYPE html><meta name=robots content=noindex><title>Not found</title>Not found\n")):
        if not os.path.exists(os.path.join(out_dir, fn)):
            write_atomic(os.path.join(out_dir, fn), txt)
    return len(keep)
