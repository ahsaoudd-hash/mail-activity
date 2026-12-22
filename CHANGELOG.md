# Changelog

## 1.0.0 - 2026-12-22

### Added
- Postfix with a content filter (amavis on iRedMail and ISPConfig): the two queue IDs of a message are joined, so its real status is shown instead of "delivered" to the filter.
- `Reject` relay events: a message SES refuses after accepting it is shown as not delivered.
- An end-to-end lab with Exim, Postfix and amavis that runs on every push (`tests/lab`).
- `mail-activity --version`, and a warning when the log file does not exist.

### Fixed
- A relay event that arrived while the log was being read could be skipped, leaving the message at "Sent" forever.
- A log line read while it was still being written was cut in two and lost.
- Logs rotated with `copytruncate` were not read again until they grew past their old size.
- Exim: the client address was wrong when a mail program announced itself with an address (`H=([192.168.1.5])`).
- Exim: an inbound message with ` A=` in its subject was treated as sent by a logged-in user.
- Long non-English subjects, which the MTAs fold or cut in the log, were shown as code.
- Postfix with `track = all`: address probes were listed as messages.

### Security
- The database directory is created readable by root only, and the pages directory can no longer be listed by other local users, because the links are the only key. **Upgrading from 0.1:** run `chmod 700 /var/lib/mail-activity && chmod 711 /var/www/mail-activity`.

## 0.1.0 - 2026-12-20

First public version.
