# Runbook

One small host, Docker Compose, Caddy for TLS. Everything here is prepared and nothing is live: no domain is bought, no DNS record exists, Stripe is in test mode, and email is dry-run.

## Launch checklist (Andrew, in order)

Steps marked **$** cost money or change something public, and none have been done.

1. **Finish the data.** Follow `DATA-GAPS.md` on a machine that can reach osha.gov, so no output carries the third-party-copy notice. Commit the new `reports/`.
2. **Legal read.** Have someone read the README's "Read before relying on a score", the SST report PDF (`nextrecordable` writes one for any establishment through `/sst-exposure-pdf`) and the pricing page fine print. The SST report names real employers; decide whether reports about an establishment are sold only to that establishment, or to anyone. The same reviewer reads the draft `/terms`, `/privacy` and `/refunds` pages (`nextrecordable/static/legal/`): fill the bracketed items, then remove the draft banner from each.
3. **$ Buy the domain.** Any registrar.
4. **$ Rent the host.** The chosen host is AWS Lightsail, 2 GB: `deploy/LIGHTSAIL.md` walks through steps 4 to 11 on it, with backups, alarms and rollback. In general: 1 to 2 vCPU, 2 GB RAM, 25 GB disk is enough for the API: the database is 2.3 GB on disk, and the server measured about 0.4 GB of memory after startup with lookups answering in about 0.14 s. Build and train on a bigger machine (the full build peaked near 11 GB) and copy the results over. Ubuntu 24.04 LTS with Docker Engine and the compose plugin. Open ports 22, 80 and 443 only.
5. **Copy code and data.** `git clone` the repo on the host, then copy `data/nextrecordable.duckdb` and `data/model/` from the machine that built them into `data/` beside the code (rsync over SSH; the database never goes through git).
6. **$ DNS.** Add an A record (and AAAA if the host has IPv6) for the chosen name pointing at the host. Wait for it to resolve before step 8, or Caddy's certificate request fails and retries.
7. **Configure.** `cp deploy/env.example deploy/.env` on the host and fill it in. Leave `NEXTRECORDABLE_MAIL_PROVIDER=dryrun` and the Stripe test values for now.
   After every change to `.env`, run `docker compose run --rm app nextrecordable check-config` from `deploy/`. Errors (a malformed link map, smtp without a host, Payment Links without a webhook secret) stop the server from starting, so a typo shows up now and not as a paying broker with no key. Warnings list what is still in test mode (dry-run mail, test Payment Links, placeholders); clear them all before step 11. `check-config --strict` exits 1 while any warning remains, so it is the gate for step 11.
8. **Start.**

```bash
cd deploy && docker compose --env-file .env up -d --build
```

Then check `https://<domain>/health` (should show `"status": "ok"`), `/pricing` and the lookup page.

9. **Stripe in test mode.** Create Payment Links for Pro and Team (recurring monthly). Put each link URL in `NEXTRECORDABLE_PAYMENT_LINK_PRO` / `_TEAM`, and map each link id (`plink_...`) to its tier in `NEXTRECORDABLE_STRIPE_LINK_TIERS`. Add a webhook endpoint `https://<domain>/stripe/webhook` for `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `customer.subscription.deleted` (the two async events matter if bank debit is turned on: the key goes out when the money clears, not at checkout), and put its signing secret in `NEXTRECORDABLE_STRIPE_WEBHOOK_SECRET`. Turn on the customer portal (Stripe: Settings > Billing > Customer portal; allow cancelling and updating the card, cancel at period end) and put its login link in `NEXTRECORDABLE_STRIPE_PORTAL_URL`: paying customers then see it in `/account`, their key email and the refunds page, and can cancel or change cards without emailing you. Restart with `docker compose up -d`. Buy Pro with a Stripe test card and confirm a key email appears in `data/outbox/`, then that the key works on `/sst-exposure-pdf`.
10. **$ Email provider.** Pick one with SMTP (Postmark, SES, Resend, Mailgun), verify the sending domain (more DNS records: SPF, DKIM), fill in the `NEXTRECORDABLE_SMTP_*` values, set `NEXTRECORDABLE_MAIL_PROVIDER=smtp`, restart, and repeat the test purchase to a real inbox.
11. **$ Stripe live mode.** Recreate the Payment Links and the webhook in live mode, replace the five Stripe values in `.env` (the portal link has a live-mode version too), run `docker compose run --rm app nextrecordable check-config --strict` until it passes, restart. Make one real purchase and refund it.
12. **Tell people.** The MRC pitch and the broker channel.

## Routine operations

**Logs.** `docker compose logs -f app` (requests) and `docker compose logs caddy` (certificates).

**Restart a hung app.** Docker restarts the app if it exits, not if it hangs. `deploy/healthwatch.sh` restarts it when the container's health check reports unhealthy, starts it if it is missing, and logs a warning when the disk passes 85%. Add it to cron every five minutes (`*/5 * * * * /path/to/deploy/healthwatch.sh`) and read what it did with `journalctl -t nextrecordable-healthwatch`. Container logs are capped at 3 x 10 MB per service in `docker-compose.yml`.

**Restart after an `.env` change.** `docker compose up -d` (it recreates only what changed).

**Deploy new code.**

```bash
git pull && cd deploy && docker compose up -d --build
```

**Back up accounts.** `data/accounts.sqlite` is the only file that cannot be rebuilt. Back it up daily with a cron job on the host, from `deploy/`:

```bash
docker compose run --rm app nextrecordable accounts backup
```

It copies the file with SQLite's backup API (safe while the server is writing; a plain `cp` can catch it mid-write), checks the copy opens and passes an integrity check, writes it to `data/backups/accounts-<UTC time>.sqlite`, and keeps the newest 14 (`--keep`). Then copy `data/backups/` off the host: a backup on the same disk does not survive the disk. To restore, stop the app, copy a backup over `data/accounts.sqlite`, and start it.

**Refresh data (yearly).** ITA data for a calendar year is due March 2 of the next year, and OSHA publishes it some months later. When a new year appears: add its URL to `config.py`, rebuild and retrain on the build machine (DATA-GAPS.md steps 3 to 7), copy the new `nextrecordable.duckdb` and `model/` to the host, and restart the app. Accounts are untouched.

**Watch for a new SST directive.** CPL 02-01-067 runs two years from May 20, 2025 unless replaced. When OSHA issues a successor, add a new data file beside `nextrecordable/data/sst_cpl_02_01_067.json` with its quotes, data years and source, and point `sst.DIRECTIVE_FILE` at it. Until then every report prints the directive's dates, so a stale report is visibly stale.

**Reissue a lost or leaked key.** Customers can do this themselves: `POST /account/recover` with their email sends a one-hour, single-use link; opening it replaces the key and emails the new one. If that fails (old email address, mail bouncing), on the host:

```bash
docker compose exec app nextrecordable accounts list
docker compose exec app nextrecordable accounts reissue <id> --send    # or --print to read it out yourself
```

The new key keeps the account's tier, usage and Stripe link, and the old key stops working at once.

**Pilots and invoiced customers.** A broker trying the service before Stripe is live, or paying by invoice, gets an account by hand:

```bash
docker compose exec app nextrecordable accounts issue broker@example.com --tier team --send
docker compose exec app nextrecordable accounts set-tier <id> pro       # change tier, same key
docker compose exec app nextrecordable accounts deactivate <id>         # end the pilot; `reactivate` undoes it
```

`--send` uses the configured mailer (dry-run writes to `data/outbox/`); `--print` shows the key once in the terminal. Only the key's hash is stored, so a key that was not saved has to be reissued.

**Per-client limits behind a proxy.** Free lookups and recovery requests are counted per client address. The app believes `X-Forwarded-For` only from loopback and private addresses, which covers Caddy on the Compose network. If another proxy or load balancer sits in front with a public address, list it in `NEXTRECORDABLE_TRUSTED_PROXIES` (comma-separated addresses or CIDRs), or every request will count against the proxy's address.

## When something is wrong

| symptom | look at | likely fix |
|---|---|---|
| site down, Caddy log shows ACME errors | DNS for the domain | the A record is missing or points elsewhere |
| app restarting, log says "Fix these settings before starting the server" | `docker compose logs app` | a setting in `.env` is wrong; the log lists each one. Fix it and run `nextrecordable check-config` before `docker compose up -d` |
| `/health` 502 from Caddy | `docker compose logs app` | app still loading (about a minute), or `data/` missing or unreadable by uid 10001 |
| paid customer got no email | `data/outbox/` (dry-run) or provider dashboard; webhook delivery log in Stripe | provider still `dryrun`, or `NEXTRECORDABLE_STRIPE_LINK_TIERS` lacks the link id (the webhook answers `ignored`) |
| webhook 400 "Bad signature" | Stripe webhook secret | test and live secrets differ; replace and restart |
| 429 for a customer | `GET /account` with their key | monthly quota reached; upgrade tier or raise the quota in `data/tiers.json` and redeploy |
