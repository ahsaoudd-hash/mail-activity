# mail-activity

An outgoing-mail log for **Exim** and **Postfix** servers, with a private status page for each domain.
Your customers or colleagues can answer "did my email arrive?" themselves: delivered, retrying or bounced,
the reason the recipient's server gave, and every step with a timestamp.

![Sent mail activity page](docs/screenshot.png)

- **Works with any control panel, or with none.** It only reads the MTA log: HestiaCP, cPanel, DirectAdmin, Plesk, ISPConfig, iRedMail, mailcow, or a hand-built server.
- **Static pages.** One secret link per domain, plus an optional admin link that covers every domain. No code runs on the web server, there is no login, and there is nothing to patch there.
- **English, Arabic or both** (`language = en | ar | en+ar | ar+en`). Right-to-left layout is used when Arabic comes first.
- **A complete picture of delivery when you send through a relay.** It understands Amazon SES events (delivery, bounce, delay, complaint), so "Sent" turns into "Delivered" or into the real bounce reason from the recipient's server.

> **Works with [ses-relay-kit](https://github.com/ahsaoudd-hash/ses-relay-kit).** ses-relay-kit connects your server to Amazon SES. It writes SES notifications as JSON lines in the format mail-activity reads (`[ses] events_glob`). Install both and every message on the page is followed through to the recipient's mailbox. mail-activity also works on its own: without relay events, mail handed to a relay stays at "Sent", and direct deliveries show their final status from the log.

<details><summary>Arabic layout</summary>

![Arabic page](docs/screenshot-ar.png)
</details>

## Status

**0.1 alpha.** The design runs in production on a HestiaCP + Exim + SES server: tens of domains, about 90 days of history. This repository is a clean, panel-neutral rewrite. The tests cover the Exim and Postfix parsers, SES events and the pages. The Postfix parser has not yet run on a live server. Please open an issue with anonymised log lines if something is not recognised.

## How it works

```
 MTA log (exim mainlog / postfix mail.log) ──┐
                                             ├─► mail-activity collect ─► SQLite ─► mail-activity pages ─► /var/www/mail-activity/<token>/
 relay events (optional, JSONL) ─────────────┘        (every minute)                (every 2 minutes)      index.html + d/w/m.json
```

- **Messages tracked.** By default, only mail sent by authenticated users (SMTP AUTH), that is, what your users send. Inbound mail and system mail are ignored. `track = all` records everything.
- **Status per recipient.**
  - `sent`: handed to a relay; waiting for its answer.
  - `delivered`
  - `deferred`: the local MTA is retrying.
  - `delayed`: the relay is retrying.
  - `bounced`
  - `complaint`
- **Statuses never go back.** A final status is never overwritten by a later temporary one.
- **Every step is kept.** The detail view shows each step: accepted from the client's IP → handed to the relay → accepted, delayed or rejected by the recipient's server, with the SMTP reply.
- **Relay messages are matched by their ID.** The relay's message ID is taken from its SMTP reply (`250 Ok <id>`) and matched against the relay events.

## Install

```sh
pip install .                       # Python >= 3.8, standard library only
mkdir -p /etc/mail-activity && cp examples/mail-activity.conf /etc/mail-activity/
cp packaging/cron /etc/cron.d/mail-activity
mail-activity collect               # first run also reads yesterday's rotated log
mail-activity link add example.com  # prints https://activity.example.com/<token>/
mail-activity link add '*' admins   # one page with every domain
```

Serve `output_dir` over HTTPS (see [packaging/nginx.conf](packaging/nginx.conf)). The token is the only key: keep directory listing off and send `Referrer-Policy: no-referrer`. To revoke a page, run `mail-activity link remove example.com`.

### MTA settings

**Exim.** Subjects are logged only with `log_selector = +subject`. Add it to the main section of your Exim config. On Hestia and Debian that is `/etc/exim4/exim4.conf.template`; then run `update-exim4.conf`. Authenticated submissions are recognised by `A=` on the `<=` line.

**Postfix.** Authenticated users are recognised by `sasl_username=` on the smtpd line, which Postfix logs by default. For subjects, add a header check that only logs:

```
# main.cf
header_checks = regexp:/etc/postfix/header_checks
# /etc/postfix/header_checks
/^Subject:/ WARN
```

Both traditional syslog timestamps (`Dec 20 10:00:00`) and RFC 3339 ones (`2026-12-20T10:00:00.123+00:00`) are read.

### Relay labels

A remote host containing `amazonaws.com` shows as **SES**. SMTP2GO, SendGrid, Mailgun and SparkPost are built in too. Add your own under `[routes]`. With `hide_relay_names = yes`, provider names in the details are replaced by "relay".

## Other commands

```sh
mail-activity search example.net 7     # terminal view: messages to/from an address or domain
mail-activity export 0 > changes.json  # changed messages after a revision, for other tools (dashboards, CRMs, bots)
```

## Relay event format

This is one JSON object per line, in files matching `[ses] events_glob`. [ses-relay-kit](https://github.com/ahsaoudd-hash/ses-relay-kit) writes it from SES. Any other relay's webhooks can be converted to it.

```json
{"type": "Delivery", "t": "2026-12-20T10:00:03Z", "id": "<relay message id>", "rcpt": ["a@example.org"], "smtp": "250 ok", "ms": 1830}
{"type": "Bounce", "t": "...", "id": "...", "rcpt": ["a@example.org"], "diag": {"a@example.org": "550 5.1.1 user unknown"}, "btype": "Permanent", "bsub": "General"}
{"type": "DeliveryDelay", "t": "...", "id": "...", "rcpt": ["..."], "delay": "MailboxFull", "diag": {"...": "452 4.2.2 Mailbox full"}}
{"type": "Complaint", "t": "...", "id": "...", "rcpt": ["..."], "ftype": "abuse"}
```

## Privacy

The pages show sender, recipient, subject and delivery details. They never show message bodies. Data older than `keep_days` is deleted. Tell your users what is recorded, and treat the links like passwords.

## Try it

```sh
python examples/demo.py /tmp/ma-demo en+ar        # made-up data
python -m http.server 8000 --directory /tmp/ma-demo/www   # open http://127.0.0.1:8000/<token>/
```

## License

MIT
