# Decisions log

Judgment calls made while taking nextrecordable to real data (November 2026), newest last. Each says what was decided, why, and what would change it.

## Starting point

1. **The repo differs from the handoff notes, and the repo wins.** Notes put the last commit at f1d99af with about 137 tests, plus billing (API keys, tier metering, a Stripe webhook), a pricing page with Stripe Payment Links, `/score-pdf` and Docker. The repo at `ebc687b` has 100 tests and none of those; splink had already been replaced by a fixed-weight matcher. No other branch holds them. So "remaining launch work" here includes building compact versions of keys, metering, the webhook, a pricing page and Docker. Prices follow the notes (Free, Pro $79/mo, Team $499/mo, Enterprise).

## Data

2. **ITA files from a third-party copy, clearly labeled.** osha.gov's CDN refused every request from the build machine. A search for the exact file names found a public GitHub repo (a 2024 student project) holding OSHA's 300A CSVs for 2019 to 2023 with the official column layout. I used them rather than stop, because a real run with a labeled caveat beats no real run. Safeguards: `data/raw/SOURCES.json` records origin, commit and snapshot; `provenance.py` puts a notice in every API response, PDF and METRICS.md until official files replace them; DATA-GAPS.md gives the swap in under an hour.
3. **DOL enforcement from data.dol.gov bulk files.** The old catalog (enforcedata.dol.gov) now redirects to data.dol.gov, whose React app hides a predictable bulk URL (`/data-catalog/OSHA/<table>/OSHA_<table>.zip`). Loaded from 2006 onward; the panel looks back at most ten years.
4. **The directive text was read from Hawaii's republished copy** (HIOSH adopted CPL 02-01-067 in its entirety and includes the federal cover page). Quotes in `data/sst_cpl_02_01_067.json` are verbatim from it.

## Data quality rules (each has a reproduction test)

5. **Implausible exposure gets no rate.** Employees between 1 and 100,000 and hours per employee between 100 and 8,760 (hours in a year). About 1.7% of establishment-years fail. They keep their counts; their hours and rates are NULL. Rejecting rather than capping, because a capped typo is still a made-up number.
6. **Implausible case counts get no rate and are never a training label.** More than five cases and more than two per employee. 223 rows; the threshold is loose on purpose so a genuinely bad year at a small site is kept.
7. **Identifier cleanup.** Trailing ".0"/".00" removed from IDs, NAICS, size and establishment type; four timestamp formats parsed.

## Models

8. **Serve the credibility estimate, not the boosted rate model,** whenever the boosted model fails to beat it on the holdout year. On real data it lost (-7.1% deviance skill in 2022, a tie in 2021). Both are still reported. The rule is automatic, so a better model on official data will be served without a code change.
9. **Kept the binary model.** It beats size + NAICS within every size band, on unseen establishments and on a second test year (FINDINGS.md).

## SST exposure report

10. **No numeric cutoff for the high-rate list.** The directive says separate manufacturing and non-manufacturing DART cutoffs exist and publishes neither. The report gives percentile position within each group and says plainly that OSHA does not publish the cutoff.
11. **Upward trending: our reading is labeled as ours.** "Twice the private sector national average in CY 2022" does not say which rate. Read as DART, with the BLS 2022 private-industry DART rate 1.7, so 3.4, and "trend upward annually" as strictly rising 2021 < 2022 < 2023. Both conditions are shown separately.
12. **"No filing found", never "non-responder".** Year-over-year churn is 30 to 33% in complete years, so a missing filing is usually a rename, closure or move. The report gives the measured churn next to the flag.
13. **Scope.** In comparison means: filed for CY 2023, 20 or more employees, NAICS not 23, a usable rate, and not marked state or local government (ITA establishment_type 2 or 3). Federal agencies are not flagged by ITA's type codes and stay in.
14. **36-month deletion context** uses DOL `insp_scope = 'A'` (complete inspection) as "comprehensive". Inspections are linked by name and address, so the report says a missing record is not proof of none.
15. **No Form 301 data anywhere in the report path**, enforced by a test on the module's code.
16. **Example report on a real establishment kept out of git.** `reports/examples/` is gitignored. The establishment's data is OSHA-published, but the README's own rule is no republishing scores about named establishments without legal review, and the repo is public.

## Launch plumbing

17. **Accounts in SQLite, separate from DuckDB.** The analytics file is rebuilt on every data refresh; accounts must survive it. Keys are stored as SHA-256 hashes, shown once in the email.
18. **Quotas are first guesses:** Free 100 lookups a month and no batch, Pro 2,000 and 1,000-row batches, Team 25,000 and 5,000-row batches. Anonymous lookups: 20 a day per IP, counted in memory (resets on restart, which is acceptable for one process). All in `data/tiers.json`.
19. **Email is dry-run by default** (writes .eml files to `data/outbox`). SMTP is the only live provider, because every transactional service offers it; an HTTP provider can be added behind the same `Mailer` interface.
20. **Stripe Payment Links map to tiers by link id** through `NEXTRECORDABLE_STRIPE_LINK_TIERS`. Webhook events are processed once each; cancellation drops to Free rather than revoking the key.
21. **Caddy for TLS** on one host: automatic certificates, about ten lines of config. Not tested here (no Docker daemon in the build environment); the server's startup path was smoke-tested directly.

## Process

22. One DuckDB segmentation fault during a build that reused inspection links. Every step succeeded run alone, and the full build succeeded on retry. Not reproduced; noted in case it recurs.
23. Commits carry Andrew's noreply identity. No secrets, keys, customer emails or local paths are in the repo; `deploy/env.example` holds placeholders only.

## After the first merge

24. **The credibility constant stays at 200,000 hours.** Fitting it on the validation year picks about 100,000 hours, which does worse on the holdout year; holdout deviance is flat between roughly 150,000 and 300,000. A hand-set value that sits on a flat optimum beats a fitted one that chases one year.
25. **Drivers only for a served boosted model.** With the experience-rated estimate served, `/score` shows no drivers and says why, instead of showing binary-model log-odds under a rate heading.
26. **Batch SST and region summaries for extension centers.** `/sst-batch` reuses the single-report logic (a test checks they agree). `region-summary` publishes counts only and suppresses counts from 1 to 4, so a regional table cannot point at one plant.
27. **Link precision was labeled by Claude**, not a second person: 80 of 80 sampled fuzzy links were the same establishment. A human spot-check of the closest calls in `reports/link_audit.json` would make it stronger.
28. **Key recovery by emailed link**, never by showing a key in the browser. The request answers the same way for unknown addresses, is capped at five a day per client, and the link is single use and expires in an hour. Usage stays with the account.
29. **Container check in CI.** No Docker daemon was available while writing the Dockerfile, so CI builds the image and starts it on a synthetic database on every push.

## Broker demo (December 2026)

30. **Broker documents are generated, not written.** `docs/broker/*.md` and the one-pager PDF are rendered from `reports/*.json` by `broker_docs.py`, and a test fails if the committed files differ from what the committed results produce. A sales page is where numbers drift first.
31. **The pitch leads with ranking a book by expected cases** (served rate times hours), not with the chance of any case. The chance of any case mostly tracks headcount; expected cases is what a loss-control or renewal decision uses, and its baseline (largest sites first) is printed beside it.
32. **The served rate's level is reported, not hidden.** On the holdout year expected cases ran above realized cases. The one-pager says to use the rate to rank and compare, not as a loss pick, and `validate` measures whether one scale factor fitted on the validation year would fix the level on the holdout year. Serving that factor is a separate decision, made only if it helps on the holdout year.
33. **The committed sample report is a fictional site** (`docs/broker/sample-report.json`, ZIP 00000, "(fictional)" in the name, a banner on every page). Real-site examples come from `demo-pack`, which writes only to the gitignored `reports/examples/`, under item 16. Sites in a demo pack are picked one per risk band by a hash of the key, so the pack is not cherry-picked.
34. **Pricing and packaging notes stay out of this public repository.** The tiers in `tiers.json` are the public price list; anything about discounts, channel deals or target accounts lives elsewhere.

## Broker features (December 2026)

35. **Stale data says so.** The loaded filings are stale when the newest year is older than today's year minus two: OSHA collects year Y by March of Y+1 and publishes during Y+1, so by then a newer year has very likely been published. Every report, export and PDF carries the note, and a site whose own latest filing is older than the rest of the data gets its own note, since a missing filing is often a rename, not a closure.
36. **The change report is stateless.** Uploaded books are never stored (privacy page), so `/book-changes` reads back an earlier `/score-batch?format=csv` export and re-scores it by establishment key, without re-matching names. The export's stamp (newest filing year, data source, model year, rate method) says whether anything could have moved; when nothing did, the report says so instead of implying a quiet book.
37. **The explanation reproduces the served number.** "Why this number" shows the credibility arithmetic on the site's own filings, and a test checks it equals the served estimate for every scored site. A model adjustment appears only when the boosted model is the one served (item 25).
38. **Renewal topics describe, never predict.** Each topic cites the filing or inspection record it rests on and ends in a question for the insured. A test bans wording that predicts an inspection or a loss, the same rule the SST report follows.
39. **One pull request for the four broker features.** The working branch is fixed for this work, so the book export, explanations, renewal prep and change report land as one commit each in one PR rather than four PRs.

## Renewal calendar (December 2026)

40. **Renewal dates come from the broker's own upload.** Producers work a book by x-date, and the incumbents they already pay for (x-date and prospecting tools) sell exactly that. This tool has no policy data and should not try to; an optional `renewal_date` column lets the book summary list accounts renewing in the next 120 days next to their expected cases. A date already past rolls forward a year, because policies renew annually and brokers often paste last term's dates. Unreadable dates are counted, never guessed. Books are still never stored.
41. **Pennsylvania safety committee topic.** Every Pennsylvania account's renewal sheet asks whether the site has a certified workplace safety committee, because the state gives a 5% premium discount for one and certification is renewed every year. It is a question, not a finding about the site: certification status is not in the OSHA data.
42. **Band order follows the model's bands.** The book PDF listed "similar to peers" last because its display order still used an older label. The order now comes from `RISK_BANDS`, so a renamed band cannot fall out of place again.
43. **The demo pack includes a sample book.** A broker buys the book workflow, not single-site PDFs, so `demo-pack` also scores up to 40 recent filers in the territory and writes the same ranked spreadsheet, book summary and renewal sheets an upload returns. Sites are picked by a hash of the key, like the per-band sites, so the sample is not chosen by score. It has no renewal dates rather than invented ones; the meeting shows the calendar on the broker's own upload. Output stays in the gitignored `reports/examples/` folder with the internal header on every file (item 16).

## First customers (December 2026)

44. **Accounts are run from the CLI, not from Python one-liners.** The runbook told the operator to open a Python prompt inside the container and call `AccountStore` methods to reissue a key. `nextrecordable accounts` (list, issue, reissue, set-tier, deactivate, reactivate) does the same through one tested path. Pilots and invoiced customers get keys this way before Stripe is live. A reissued key keeps the account's tier, usage and Stripe link; the old one stops working at once.
45. **No key before the money clears.** A Checkout Session paid by bank debit completes with `payment_status` "unpaid". The key used to go out then, and stayed valid if the debit later failed. Now an unpaid session creates nothing, and `checkout.session.async_payment_succeeded` creates the account and sends the key. Card payments are unchanged.
46. **A cancellation downgrades only what it paid for.** `customer.subscription.deleted` used to drop every account of the Stripe customer to Free. A broker who bought Team and then cancelled the old Pro subscription lost Team while still paying for it. Accounts now record the subscription that pays for them (updated on upgrade), and a cancellation downgrades only those. Accounts made before the id was recorded fall back to the customer, as before.
47. **Per-client limits count the address the proxy saw.** The free-lookup and recovery limits counted the left-most `X-Forwarded-For` entry, which the client writes. Anyone reaching the app without Caddy in front (a published port, a different proxy) could send a new made-up address with each request and get unlimited free lookups. The header is now believed only from loopback and private addresses (`NEXTRECORDABLE_TRUSTED_PROXIES` overrides), and the right-most address the proxies did not add is the client.
48. **The home refresh checks the machine first.** `refresh-official` runs about an hour and builds a 2.3 GB database; filling the disk halfway costs the hour and can leave a half-written file. It now stops before the first download when free disk is short, and warns when memory is under 12 GB. `--skip-checks` overrides.
49. **Settings are checked at startup, not at the first payment.** A malformed `NEXTRECORDABLE_STRIPE_LINK_TIERS` used to be parsed on every webhook, so the first sign of a typo was a 500 on a paying broker's checkout and no key. The server now checks the account, Stripe and mail settings when it starts and refuses to run on anything that would lose a key or a payment (bad link map, unknown tier, smtp without a host, Payment Links without a webhook secret, a non-https Payment Link). Test-mode values (dry-run mail on a public domain, test Payment Links, placeholders from `env.example`) are logged warnings, so the launch checklist still runs step by step. `nextrecordable check-config` prints the same list before a restart. With no settings at all (local use, CI) nothing is reported.
50. **Account backups use SQLite's backup API, from the app's own command.** The runbook's backup line needed the `sqlite3` program on the host, which a fresh host does not have, and a plain file copy can catch the file mid-write. `nextrecordable accounts backup` runs inside the app container, copies with the online backup API, refuses a copy that fails `PRAGMA integrity_check`, and only then gives it its final name, so a broken run never leaves a file that looks like a good backup. It keeps the newest 14; the off-host copy stays the operator's job.
51. **Cancelling is self-serve through Stripe's portal link, not an API integration.** A broker who wanted to cancel or change the card had to email, and a cancellation nobody answers turns into a chargeback. Stripe's no-code customer portal signs the customer in by a code sent to the billing email, so one static link (`NEXTRECORDABLE_STRIPE_PORTAL_URL`) is enough: no Stripe API key on the server, no session endpoint. The link is shown in `/account`, the key email and the refunds page, only to accounts with a Stripe customer (pilots issued by hand have nothing to manage there). Until it is set, the refunds page keeps its open decision.
52. **Books are uploaded from a page, not from the API docs.** The lookup page sent anyone with a book of business to `/docs`, where uploading means the Swagger form or curl. Producers and account managers do not use either, and the book workflow is what a broker pays for. `/book` is a plain page that takes the API key and a CSV and returns the ranked spreadsheet, the summary PDF or the changes since an earlier export, with a template CSV. It calls the same endpoints, so quotas, row limits and errors are the API's own; the key stays in the page's memory and is never stored, and the book is never stored, as before.
53. **Renewal sheets come for the whole renewal month, not one lookup at a time.** The book summary listed the accounts renewing in the next 120 days and said a renewal sheet for each lists what to ask, but getting those sheets meant one `/renewal-pdf` call per account, typed in by hand. `/book-renewals-pdf` takes the same upload and returns one PDF: a contents page, then each account's sheet, soonest first. It is billed like the other book outputs (one lookup per uploaded row, batch and PDF tiers) and caps at 25 sheets, about 50 pages, so a file stays something a producer reads before calls; the contents page says how many were left out. An upload without a renewal date column is refused with a message rather than returning an empty file. The lookup page gains a Renewal PDF button for a single account.
