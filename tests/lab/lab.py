"""End-to-end lab, run as root on a throwaway Ubuntu VM (GitHub Actions): lab.py exim|postfix|amavis

Installs a real MTA (amavis = Postfix with amavisd-new as content filter, the iRedMail and ISPConfig layout), sends
mail through it as a logged-in user to a fake remote server that accepts, defers or rejects, and compares what
mail-activity shows with what really happened. The log is rotated halfway."""
import json
import os
import re
import shutil
import smtplib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email.header import Header

KIND = sys.argv[1]
MTA = "exim" if KIND == "exim" else "postfix"
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
LOG = "/var/log/exim4/mainlog" if MTA == "exim" else "/var/log/mail.log"
failed = []

REMOTE = '''
import time
from aiosmtpd.controller import Controller
class H:
    async def handle_RCPT(self, server, session, envelope, address, options):
        if address.startswith("gone"): return "550 5.1.1 No such user"
        if address.startswith("slow"): return "451 4.7.1 Try again later"
        envelope.rcpt_tos.append(address)
        return "250 2.1.5 Ok"
    async def handle_DATA(self, server, session, envelope):
        return "250 2.0.0 Ok: queued as LAB"
Controller(H(), hostname="10.99.0.2", port=25).start()
while True: time.sleep(60)
'''


def sh(cmd, check=True):
    r = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       stdin=subprocess.DEVNULL)
    if check and r.returncode:
        raise SystemExit("FAIL command: %s\n%s" % (cmd, r.stdout[-3000:]))
    return r.stdout


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failed.append(what)
        print("     " + str(detail)[-3000:].replace("\n", "\n     "), flush=True)


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def until(fn, seconds=30):
    for _ in range(seconds):
        if fn():
            return True
        time.sleep(1)
    return False


def port_open(port, host="127.0.0.1"):
    try:
        socket.create_connection((host, port), 2).close()
        return True
    except OSError:
        return False


def machine():
    os.environ["DEBIAN_FRONTEND"] = "noninteractive"
    sh("echo 'postfix postfix/main_mailer_type select Internet Site' | debconf-set-selections")
    sh("hostname mail.lab.test; printf '\\n10.99.0.2 mx.remote.test\\n127.0.0.1 mail.lab.test mail\\n' >> /etc/hosts")
    sh("apt-get update -q && apt-get install -yq nginx rsyslog python3-venv python3-aiosmtpd " + {
        "exim": "exim4-daemon-heavy", "postfix": "postfix dovecot-core dovecot-lmtpd",
        "amavis": "postfix dovecot-core dovecot-lmtpd amavisd-new"}[KIND])
    sh("ip netns add remote && ip link add lab0 type veth peer name lab1 netns remote && ip addr add 10.99.0.1/24 dev lab0 "
       "&& ip link set lab0 up && ip -n remote addr add 10.99.0.2/24 dev lab1 && ip -n remote link set lab1 up && ip -n remote link set lo up")
    write("/root/remote.py", REMOTE)
    subprocess.Popen(["ip", "netns", "exec", "remote", "/usr/bin/python3", "/root/remote.py"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not until(lambda: port_open(25, "10.99.0.2"), 15):
        raise SystemExit("FAIL the fake remote server did not start")
    sh("id vmail || useradd -r -m -d /var/vmail vmail")


def exim():
    write("/etc/exim4/exim4.conf", """
primary_hostname = mail.lab.test
domainlist local_domains = lab.example
log_selector = +subject
acl_smtp_rcpt = acl_rcpt
auth_advertise_hosts = *
begin acl
acl_rcpt:
  accept authenticated = *
  accept domains = +local_domains
  deny
begin routers
remote:
  driver = manualroute
  domains = ! +local_domains
  transport = remote_smtp
  route_list = * 10.99.0.2 byname
box:
  driver = accept
  local_parts = me
  transport = box_file
begin transports
remote_smtp:
  driver = smtp
box_file:
  driver = appendfile
  file = /var/vmail/box
  user = vmail
begin retry
* * F,2h,1m
begin authenticators
server_plain:
  driver = plaintext
  public_name = PLAIN
  server_prompts = :
  server_condition = ${if eq{$auth3}{pw}}
  server_set_id = $auth2
""")
    sh("exim4 -bV && systemctl restart exim4")


def postfix():
    write("/etc/dovecot/dovecot.conf", """
protocols = lmtp
ssl = no
disable_plaintext_auth = no
auth_mechanisms = plain
mail_location = maildir:/var/vmail/%n
passdb {
  driver = static
  args = password=pw
}
userdb {
  driver = static
  args = uid=vmail gid=vmail home=/var/vmail/%n
}
service auth {
  unix_listener /var/spool/postfix/private/auth {
    mode = 0660
    user = postfix
    group = postfix
  }
}
service lmtp {
  unix_listener /var/spool/postfix/private/dovecot-lmtp {
    mode = 0600
    user = postfix
    group = postfix
  }
}
""")
    # the header check from the README
    with open(REPO + "/README.md", encoding="utf-8") as f:
        block = re.search(r"(?s)```\n# main\.cf\n(.*?)\n# /etc/postfix/header_checks\n(.*?)```", f.read())
    write("/etc/postfix/header_checks", block.group(2))
    for c in (block.group(1), "myhostname = mail.lab.test", "mydestination = localhost", "relayhost = [mx.remote.test]",
              "virtual_mailbox_domains = lab.example", "virtual_transport = lmtp:unix:private/dovecot-lmtp",
              "smtp_host_lookup = native", "smtpd_sasl_auth_enable = yes", "smtpd_sasl_type = dovecot",
              "smtpd_sasl_path = private/auth",
              "smtpd_relay_restrictions = permit_sasl_authenticated, reject_unauth_destination"):
        sh("postconf -e '%s'" % c)
    if KIND == "amavis":
        sh("chmod go-w /usr/local/bin /usr/local/sbin")     # world-writable on GitHub's image; amavis refuses that
        write("/etc/amavis/conf.d/60-lab", "use strict;\n$myhostname = 'mail.lab.test';\n1;\n")
        sh("postconf -e 'content_filter = smtp-amavis:[127.0.0.1]:10024'")
        sh("postconf -M 'smtp-amavis/unix=smtp-amavis unix - - n - 2 smtp'")
        sh("postconf -M '127.0.0.1:10025/inet=127.0.0.1:10025 inet n - n - - smtpd -o content_filter= "
           "-o mynetworks=127.0.0.0/8 -o smtpd_relay_restrictions=permit_mynetworks,reject "
           "-o receive_override_options=no_header_body_checks -o smtpd_sasl_auth_enable=no'")
        sh("systemctl restart amavis")
        if not until(lambda: port_open(10024)):
            raise SystemExit("FAIL amavis: " + sh("journalctl -u amavis -n 30", False))
    sh("systemctl restart rsyslog dovecot && systemctl restart postfix")


def send(rcpts, subject, sender="user@lab.example", login=True):
    until(lambda: port_open(25), 20)
    with smtplib.SMTP("127.0.0.1", 25, local_hostname="[192.168.1.5]", timeout=30) as s:
        if login:
            s.login(sender, "pw")
        s.sendmail(sender, rcpts, "From: <%s>\r\nTo: <%s>\r\nSubject: %s\r\n\r\nhello\r\n"
                   % (sender, rcpts[0], Header(subject, "utf-8").encode() if not subject.isascii() else subject))


def ma(args):
    return sh("/usr/local/bin/mail-activity " + args)


def statuses():
    ma("collect")

    def subject(s):                             # the MTAs log only the beginning of a long subject
        return ARABIC if s.endswith("…") and len(s) > 20 and ARABIC.startswith(s[:-1].rstrip()) else s
    return {(subject(m["subject"]), r["rcpt"]): (r["status"], r["route"])
            for m in json.loads(ma("export 0"))["messages"] for r in m["rcpts"]}


def expect(want, what):
    until(lambda: statuses() == want)
    have = statuses()
    ok(have == want, what, "%s\n%s" % ({k: (have.get(k), want.get(k)) for k in set(have) | set(want)
                                        if have.get(k) != want.get(k)}, sh("tail -n 60 " + LOG)))


machine()
exim() if MTA == "exim" else postfix()
# the README's install steps
sh("cd %s && python3 -m venv /opt/mail-activity && /opt/mail-activity/bin/pip install -q . && "
   "ln -s /opt/mail-activity/bin/mail-activity /usr/local/bin/mail-activity" % REPO)
with open(REPO + "/examples/mail-activity.conf") as f:
    write("/etc/mail-activity/mail-activity.conf", f.read().replace("mta = exim", "mta = " + MTA))

ARABIC = "عرض أسعار طويل لا يتسع في سطر واحد من سطور الترويسة لأنه طويل جداً"
send(["fine@remote.test", "me@lab.example", "slow@remote.test", "gone@remote.test"], "Quarterly report")
send(["fine@remote.test"], ARABIC)
send(["me@lab.example"], "Inbound A=server_plain:user@lab.example", "stranger@remote.test", login=False)
direct = {("Quarterly report", "fine@remote.test"): ("delivered", "direct"),
          ("Quarterly report", "me@lab.example"): ("delivered", "local"),
          ("Quarterly report", "slow@remote.test"): ("deferred", "direct"),
          ("Quarterly report", "gone@remote.test"): ("bounced", "direct"),
          (ARABIC, "fine@remote.test"): ("delivered", "direct")}
expect(direct, "every recipient has the right status, inbound mail is not shown")
rows = json.loads(ma("export 0"))["messages"]
ok(len(rows) == 2, "one row per message", rows)

send(["fine@remote.test"], "Before rotation")
until(lambda: "queued as LAB" in sh("tail -n 6 " + LOG), 20)
os.rename(LOG, LOG + ".1")
sh("systemctl restart exim4" if MTA == "exim" else "systemctl kill -s HUP rsyslog")
send(["fine@remote.test"], "After rotation")
direct.update({(s, "fine@remote.test"): ("delivered", "direct") for s in ("Before rotation", "After rotation")})
expect(direct, "nothing is lost or doubled when the log rotates")

# pages, served by nginx with the packaged settings
url = ma("link add lab.example").strip()
token = url.rstrip("/").rsplit("/", 1)[-1]
with open(REPO + "/packaging/nginx.conf") as f:
    write("/etc/nginx/sites-enabled/lab", f.read().replace("listen 443 ssl;", "listen 8081;"))
sh("systemctl restart nginx")
ma("pages")


def get(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8081/" + path, timeout=10) as r:
            return r.status, r.read().decode(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, "", e.headers


code, page, headers = get(token + "/")
ok(code == 200 and "Quarterly report" in page and headers["Referrer-Policy"] == "no-referrer", "nginx serves the page", code)
ok(len(json.loads(get(token + "/w.json")[1])["rows"]) == 6, "the page leaves out mail to the domain's own addresses")
listing = sh("runuser -u www-data -- ls /var/www/mail-activity", False)
ok(token not in listing and token not in get("")[1], "links cannot be listed", listing)
ok("Permission denied" in sh("runuser -u www-data -- cat /var/lib/mail-activity/activity.db", False),
   "the database is private")
ma("link remove lab.example")
ok(get(token + "/")[0] == 404, "a removed link stops working")
shutil.copy(REPO + "/packaging/cron", "/etc/cron.d/mail-activity")
send(["fine@remote.test"], "From cron")
ok(until(lambda: any(m["subject"] == "From cron" and m["rcpts"] for m in json.loads(ma("export 0"))["messages"]), 100),
   "the packaged cron job collects")
print("%s: %s" % (KIND, "FAILED: %d" % len(failed) if failed else "all passed"))
sys.exit(bool(failed))
