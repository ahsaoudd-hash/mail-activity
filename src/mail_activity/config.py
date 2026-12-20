"""Configuration: INI file, default /etc/mail-activity/mail-activity.conf (env MAIL_ACTIVITY_CONFIG)."""
import configparser
import os

DEFAULT_PATH = "/etc/mail-activity/mail-activity.conf"

DEFAULTS = {
    "general": {
        "db": "/var/lib/mail-activity/activity.db",
        "keep_days": "90",
        "timezone": "UTC",
        # en | ar | en+ar  (labels in one or both languages)
        "language": "en",
    },
    "source": {
        # exim | postfix
        "mta": "exim",
        "log": "",
        # authenticated = only mail sent by logged-in users (SMTP AUTH); all = every outgoing message
        "track": "authenticated",
        # postfix: lines are matched only for these syslog program names
        "postfix_programs": "postfix",
    },
    "routes": {
        # remote host suffix = label shown on the page (first match wins, case-insensitive)
        "amazonaws.com": "SES",
        "smtp2go.com": "SMTP2GO",
        "sendgrid.net": "SendGrid",
        "mailgun.org": "Mailgun",
        "sparkpostmail.com": "SparkPost",
    },
    "ses": {
        # JSONL event files written by ses-relay-kit (or anything producing the same format);
        # empty = no SES tracking
        "events_glob": "",
    },
    "pages": {
        "output_dir": "/var/www/mail-activity",
        # printed by `link add` (e.g. https://activity.example.com)
        "base_url": "",
        "page_days": "30",
        # do not show mail sent to the domain's own addresses
        "skip_internal": "yes",
        # replace relay provider names in details with the word 'relay'
        "hide_relay_names": "no",
        "title": "Sent mail activity",
        "brand_color": "#25949B",
    },
}


class Config:
    def __init__(self, path=None):
        self.path = path or os.environ.get("MAIL_ACTIVITY_CONFIG") or DEFAULT_PATH
        self.cp = configparser.ConfigParser(interpolation=None)
        self.cp.read_dict(DEFAULTS)
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.cp.read_file(f)

    def get(self, s, k, fallback=None):
        return self.cp.get(s, k, fallback=fallback)

    def getint(self, s, k):
        return self.cp.getint(s, k)

    def getbool(self, s, k):
        return self.cp.getboolean(s, k)

    def routes(self):
        return [(k.lower(), v) for k, v in self.cp.items("routes")]

    def log_path(self):
        p = self.get("source", "log")
        if p:
            return p
        return "/var/log/exim4/mainlog" if self.get("source", "mta") == "exim" else "/var/log/mail.log"
