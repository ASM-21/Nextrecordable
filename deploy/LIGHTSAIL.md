# Deploying on AWS Lightsail (2 GB)

A step-by-step walkthrough for the chosen host: one Lightsail instance with 2 GB of memory, 2 vCPUs and a 60 GB disk, running the app and Caddy with Docker Compose. It fills in the host-specific parts of `RUNBOOK.md`; the launch order there (data, legal read, domain, host, DNS, Stripe, email, live mode) still holds.

Nothing here has been done. Steps marked **[Andrew]** need your accounts, your payment details, your identity or your DNS, and only you can do them. Steps marked **$** cost money. Everything else is a command to paste on the host.

## What it costs

| item | cost | notes |
|---|---|---|
| Lightsail instance, 2 GB, public IPv4 | $12/month | 2 vCPU (burstable), 60 GB SSD, 3 TB transfer. The IPv6-only plan is $10 but leaves IPv4-only visitors and some email providers out. |
| Automatic snapshots | about $0.50 to $1/month | $0.05 per GB-month of stored snapshot data; Lightsail keeps the last 7 daily snapshots. |
| Static IP | $0 while attached | Lightsail bills a static IP that is left unattached, so release one you stop using. |
| Optional off-host backup bucket | $1/month | Lightsail object storage, 5 GB. Step 11, option B. |
| Domain | about $10 to $20/year | Any registrar. |
| Stripe | per charge | 2.9% + 30 cents per US card charge on the standard plan; fees on a refunded charge are not returned. |

Prices are from the Lightsail pricing page as of December 2026. Check them when you sign up.

## Before you start

- The database and model are built on a bigger machine (the full build peaked near 11 GB of memory) and copied over. Finish `DATA-GAPS.md` first so the copy you deploy is the osha.gov build, not the third-party one.
- The legal read in `RUNBOOK.md` step 2 can run in parallel, but live mode (step 14 here) waits for it.
- Have ready: the domain you will use (say `risk.example.com` below), an email address for certificate notices, and the Stripe sandbox values from the December 14 setup.

## 1. [Andrew] $ Create the instance

1. Sign in to the AWS console (create an AWS account if you have none; it needs a card) and open Lightsail.
2. **Create instance**:
   - Region: **US East (N. Virginia), us-east-1**. Close to East Coast buyers; any zone.
   - Platform **Linux/Unix**, blueprint **OS Only > Ubuntu 24.04 LTS**.
   - SSH key: **create a new key pair** or upload your own public key. Download the private key and keep it somewhere you back up; Lightsail cannot show it again.
   - Turn on **Enable automatic snapshots** and pick a time, say 07:00 UTC (2 AM Eastern).
   - Network type: **Dual-stack**. Plan: **$12 USD** (2 GB memory, 2 vCPUs, 60 GB SSD).
   - Name it `nextrecordable-1`.
3. **Networking > Create static IP**, attach it to `nextrecordable-1`. Write it down: it is what DNS points at, and it survives replacing the instance.
4. **Instance > Networking > IPv4 firewall**: keep SSH (22) and HTTP (80), add **HTTPS (443)**. Do the same under **IPv6 firewall**. Optional: restrict SSH to your home IP and tick "Allow Lightsail browser SSH" so the browser console still works.

Use the Lightsail firewall, not `ufw`: Docker writes its own iptables rules and bypasses `ufw` for published ports. The app's port 8000 is never published; only Caddy's 80 and 443 are.

## 2. Prepare the host

Connect with `ssh -i path/to/key.pem ubuntu@<static-ip>`, then:

```bash
# Updates. Ubuntu applies security updates on its own (unattended-upgrades); check it is on.
sudo apt update && sudo apt -y full-upgrade
systemctl is-active unattended-upgrades

# 2 GB of swap. The image build (pip installing LightGBM and DuckDB) and a large batch
# upload can briefly need more than 2 GB; swap turns an out-of-memory kill into a slow minute.
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee /etc/sysctl.d/99-swappiness.conf && sudo sysctl --system

# Docker Engine and the compose plugin, from Docker's own apt repository.
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt update
sudo apt -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker ubuntu
exit   # log out and back in so the docker group applies
```

Check after logging back in: `docker run --rm hello-world` and `docker compose version`.

## 3. Get the code

```bash
cd ~ && git clone https://github.com/ASM-21/nextrecordable.git
cd nextrecordable && git log --oneline -1
mkdir -p data
```

If the repository is private by then, add a read-only deploy key: `ssh-keygen -t ed25519 -f ~/.ssh/nextrecordable_deploy -N ""`, paste the `.pub` file into GitHub (repository Settings > Deploy keys, read access only), and clone with `git clone git@github.com:ASM-21/nextrecordable.git` after adding a `Host github.com` entry with `IdentityFile ~/.ssh/nextrecordable_deploy` to `~/.ssh/config`.

## 4. Copy the data from the build machine

From the machine that built them (not the host), copy the database and model into a staging folder:

```bash
rsync -avP -e "ssh -i path/to/key.pem" \
  data/nextrecordable.duckdb data/model ubuntu@<static-ip>:incoming/
```

Then on the host, move them into place and hand `data/` to the app's user (uid 10001 inside the container):

```bash
mv ~/incoming/nextrecordable.duckdb ~/incoming/model ~/nextrecordable/data/
sudo chown -R 10001:10001 ~/nextrecordable/data
```

The database never goes through git. Keep the build machine's copy: it is the rebuildable half of a restore.

## 5. [Andrew] $ Domain and DNS

1. Buy the domain at any registrar.
2. Add records for the name you will serve (a subdomain such as `risk.` or the bare domain):
   - `A` to the static IP.
   - `AAAA` to the instance's IPv6 address (Lightsail instance page, Networking tab).
   - TTL 300 seconds while you set up; raise it to 3600 once stable.
3. Wait until it resolves before step 7, or Caddy's certificate request fails and backs off:

```bash
dig +short A risk.example.com
dig +short AAAA risk.example.com
```

Lightsail also offers free DNS zones, but moving the domain's nameservers there adds a step; leaving DNS at the registrar is fine.

## 6. Configure

```bash
cd ~/nextrecordable/deploy
cp env.example .env && chmod 600 .env
nano .env
```

Fill in:

- `DOMAIN` and `NEXTRECORDABLE_BASE_URL` (no trailing slash): your domain.
- `ACME_EMAIL`: where Let's Encrypt sends certificate warnings.
- `NEXTRECORDABLE_CONTACT_EMAIL`: shown on the terms, privacy and refund pages.
- Stripe: the **sandbox** values from December 14 (Payment Links, `plink_` map, portal login link). The webhook secret belongs to one endpoint URL: if the sandbox test used a different URL, add a sandbox endpoint for `https://<domain>/stripe/webhook` with the four events in `RUNBOOK.md` step 9 and use its secret.
- Leave `NEXTRECORDABLE_MAIL_PROVIDER=dryrun` until step 13.

Check before every start:

```bash
docker compose run --rm app nextrecordable check-config
```

Errors stop the server; warnings are expected in sandbox (test links, dry-run mail).

## 7. Start

```bash
cd ~/nextrecordable/deploy
docker compose --env-file .env up -d --build    # first build takes a few minutes on 2 vCPUs
docker compose ps                               # app should reach "healthy" in about two minutes
docker compose logs caddy | grep -i certificate # look for "certificate obtained successfully"
curl -s https://risk.example.com/health
```

Then open `/`, `/pricing`, `/book` and `/terms` in a browser.

## 8. Cron: backups and the watchdog

`crontab -e` as `ubuntu` and add:

```cron
# Daily accounts backup at 07:15 UTC, after the 07:00 snapshot; keeps the newest 14.
15 7 * * * cd /home/ubuntu/nextrecordable/deploy && docker compose run --rm app nextrecordable accounts backup >> /home/ubuntu/backup.log 2>&1
# Restart a hung app, start a missing one, warn when the disk passes 85%.
*/5 * * * * /home/ubuntu/nextrecordable/deploy/healthwatch.sh
```

Check the next morning: `tail backup.log` and `ls ~/nextrecordable/data/backups/`. Watchdog actions: `journalctl -t nextrecordable-healthwatch`.

## 9. [Andrew] Monitoring alarms

In Lightsail, **instance > Metrics**:

1. Add a notification contact (your email; confirm the message AWS sends).
2. Alarms:
   - **Status check failed (any)**: 1 or more, 2 of 2 five-minute periods. The host or its hardware is down.
   - **CPU utilization**: above 80% for 3 of 3 periods. A batch upload storm or a runaway process.
   - **Burst capacity (percentage)**: below 20%. These plans are burstable; when the burst balance runs out the CPU is throttled to its baseline and lookups slow down. Sustained low burst means it is time for the 4 GB plan.

Lightsail cannot see inside the server, so also add one **external uptime check** on `https://<domain>/health` every 5 minutes with email alerts (any free uptime service; creating that account is yours). It catches what the alarms cannot: an expired certificate, a DNS mistake, Caddy down, the app returning errors.

Stripe emails the account owner when a webhook endpoint keeps failing; leave that on.

## 10. Weekly two-minute check

```bash
cd ~/nextrecordable/deploy
docker compose ps                          # both services up, app healthy
df -h /                                    # disk under 85%
ls -t ../data/backups | head -3            # a backup from today
journalctl -t nextrecordable-healthwatch --since "7 days ago"   # any restarts?
```

And in Stripe: Developers > Webhooks shows no failed deliveries.

## 11. Off-host backups

The accounts file is the only file that cannot be rebuilt. The daily backup lands on the same disk, and automatic snapshots copy the whole disk but share its account and region. Copy `data/backups/` somewhere else too. The backups hold customer emails and key hashes (never the keys), so keep the copy on an encrypted disk.

- **Option A, $0 (fine until the first paying customer):** from your laptop, weekly:

```bash
rsync -av -e "ssh -i path/to/key.pem" --rsync-path="sudo rsync" \
  ubuntu@<static-ip>:nextrecordable/data/backups/ ~/nextrecordable-backups/
```

- **Option B, [Andrew] $1/month (once money is coming in):** create a Lightsail bucket (Storage > Create bucket, 5 GB plan), create an access key for that bucket only, then on the host install the AWS CLI (`sudo snap install aws-cli --classic`), store the key with `aws configure --profile backups`, and add to cron after the backup line:

```cron
30 7 * * * aws s3 sync /home/ubuntu/nextrecordable/data/backups s3://<bucket-name>/accounts --profile backups >> /home/ubuntu/backup.log 2>&1
```

Test a restore once (section "Rollback", item 4) before relying on either.

## 12. Deploying new code

```bash
cd ~/nextrecordable
git rev-parse HEAD > ~/last-good-commit            # what to roll back to
git pull
cd deploy && docker compose run --rm app nextrecordable check-config
docker compose up -d --build
docker compose ps && curl -s https://risk.example.com/health
```

Deploy at a quiet hour; the app is down for about a minute while it restarts and loads the database.

## 13. [Andrew] $ Email provider

As `RUNBOOK.md` step 10: pick an SMTP provider, verify the sending domain (SPF and DKIM records at the registrar), fill the `NEXTRECORDABLE_SMTP_*` values, set `NEXTRECORDABLE_MAIL_PROVIDER=smtp`, run `check-config`, `docker compose up -d`, and repeat a sandbox purchase to a real inbox. Lightsail blocks outbound port 25 by default; use the provider's port 587, which the env file already assumes.

## 14. [Andrew] Stripe live-mode cutover

The sandbox setup from December 14 proves the flow; none of its objects carry over to live mode. Do this only after the legal read (draft banners removed from `/terms`, `/privacy`, `/refunds`), the osha.gov data, and a sandbox purchase that reached a real inbox.

1. **[Andrew] Activate payments** in the nextrecordable Stripe account. Stripe asks for the business type, legal name, tax ID (EIN, or SSN as a sole proprietor), a bank account for payouts, a public business name, a statement descriptor (what appears on the broker's card statement, such as `NEXTRECORDABLE`), a support email and the website. Stripe may review the site, so the pricing, terms and refund pages must be live and final. These are your identity and banking details; enter them yourself.
2. **[Andrew] Tax.** Decide with an accountant whether sales tax applies to the subscription in your state and in the states your buyers are in, and whether to turn on Stripe Tax (extra fee per transaction). This document does not answer that question.
3. In **live mode**, create products **Pro, $79/month** and **Team, $499/month** (recurring monthly), then one Payment Link each, set up the same way as the sandbox links. Note each `plink_` id.
4. **Live webhook**: Developers > Webhooks > add endpoint `https://<domain>/stripe/webhook` with `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `customer.subscription.deleted`. Reveal its signing secret.
5. **Live customer portal**: Settings > Billing > Customer portal (live settings are separate from sandbox): allow cancel at period end and card updates; copy the login link.
6. On the host, keep the sandbox settings and swap in the live ones:

```bash
cd ~/nextrecordable/deploy
cp .env .env.sandbox && chmod 600 .env.sandbox
nano .env   # five values: PAYMENT_LINK_PRO, PAYMENT_LINK_TEAM, STRIPE_LINK_TIERS, STRIPE_WEBHOOK_SECRET, STRIPE_PORTAL_URL
docker compose run --rm app nextrecordable check-config --strict   # must pass: nothing left in test mode
docker compose up -d
```

7. **[Andrew] $ One real purchase.** Buy Pro with your own card from `/pricing`. Check: the key email reaches your inbox; the key works on `/sst-exposure-pdf`; `/account` shows the portal link. Then cancel the subscription immediately from the Stripe dashboard (the webhook drops the account to Free) and refund the charge. Stripe keeps its fee on a refunded charge, about $2.59 on $79.
8. Settings > Customer emails: turn on receipts for successful payments.

If anything goes wrong after the switch, deactivate the live Payment Links in the dashboard to stop new sales while you fix it. Stripe retries a failed live webhook for up to three days, and any event can be resent from the dashboard, so a fix within that window still delivers every key.

## Rollback

| what broke | how to go back |
|---|---|
| **1. New code** | `cd ~/nextrecordable && git checkout "$(cat ~/last-good-commit)" && cd deploy && docker compose up -d --build`. Return to `main` with `git checkout main` once fixed. |
| **2. A `.env` change** | Copy the earlier file back (keep one before each edit: `cp .env .env.$(date +%F)`), run `check-config`, `docker compose up -d`. To leave live mode, `cp .env.sandbox .env`. |
| **3. A data refresh** | See "Refreshing data" below: move `data/previous/` back and restart. |
| **4. The accounts file** | `docker compose stop app`, `sudo cp ../data/backups/accounts-<time>.sqlite ../data/accounts.sqlite`, `sudo chown 10001:10001 ../data/accounts.sqlite`, `docker compose start app`. Purchases after that backup are missing: resend their `checkout.session.completed` events from Stripe (Developers > Events) and the keys are issued again. |
| **5. The whole host** | Lightsail > Snapshots > newest automatic snapshot > **Create new instance** (same or larger plan). Detach the static IP from the old instance and attach it to the new one; DNS does not change. If the snapshot is older than the newest off-host accounts backup, restore that backup as in item 4. |

## Refreshing data (yearly)

Build and retrain on the build machine (`DATA-GAPS.md`), then keep the old copy beside the new one so a bad build is one move away from undone:

```bash
# from the build machine
rsync -avP -e "ssh -i path/to/key.pem" data/nextrecordable.duckdb data/model ubuntu@<static-ip>:incoming/

# on the host
cd ~/nextrecordable/deploy && docker compose stop app
sudo rm -rf ../data/previous && sudo mkdir ../data/previous
sudo mv ../data/nextrecordable.duckdb ../data/model ../data/previous/
sudo mv ~/incoming/nextrecordable.duckdb ~/incoming/model ../data/
sudo chown -R 10001:10001 ../data
docker compose start app && docker compose ps
```

To undo: stop the app, move the two items from `data/previous/` back, start it. Accounts are not touched either way.

## When to move up a size

Go to the 4 GB plan ($24/month) when the burst capacity alarm fires repeatedly, memory stays above about 1.5 GB in `docker stats`, or several Team accounts upload 5,000-row books at the same time. Lightsail can create a larger instance from a snapshot; move the static IP and nothing else changes.
