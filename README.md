# Money Tracker

A personal income and expense tracker. Django 6, no JavaScript build step.
SQLite locally, Postgres when `DATABASE_URL` is set — the same code either way.
Amounts are in Australian dollars (`A$ 1,840.00`), with the rupiah equivalent
shown beside the figures that matter.

- **Two currencies, one source of truth** — amounts are entered and stored in
  AUD; every `Rp` figure is converted at the current rate, never stored. The
  rate is fetched from a public API, cached, and can be pinned by hand.
- **Scan a receipt** — photograph it and the form fills itself in: total, date,
  and the best-fitting category from your own list. Reads Australian and
  Indonesian receipts, converting rupiah to dollars before it fills anything in.
- **Categories you control** — add, rename, recolour, archive. A category decides
  whether a transaction counts as income or expense.
- **Totals grouped per day, week, or month**, over any date range.
- **Charts** — income vs expense over time, a donut breakdown of where the money
  goes, and budget meters. Hand-drawn SVG, so they work offline.
- **Monthly budgets** per expense category, with progress meters.
- **Wallets** — cash, bank, e-wallet — with balances computed from your
  transactions, a pie of where your money is sitting, and a growth chart whose
  columns are the total money you held each period — coloured, and marked with
  a caret, to show whether that was up or down on the period before. Any date
  range, grouped by week or month.
- **Transfers between wallets** — topping up GoPay from your bank moves the
  balance without counting as income or an expense, so your totals, budgets and
  charts stay honest. Marked in yellow wherever it appears.
- **CSV export and import**, including re-importing your own export without
  creating duplicates.
- Responsive: sidebar on desktop, bottom tab bar on a phone. Light and dark
  themes.

## Setup

```bash
# 1. Install dependencies (Python 3.12+ required; 3.14 is what this was built on)
.venv/Scripts/python.exe -m pip install -r requirements.txt

# 2. Create the database
python manage.py migrate

# 3. Create your login
python manage.py createsuperuser

# 4. Optional: fill it with sample data so the charts have something to show
python manage.py seed_demo

# 5. Run it
python manage.py runserver
```

Open http://127.0.0.1:8000 and sign in.

> Django 6.0 is required because this project runs on Python 3.14. Django 5.2
> LTS supports only Python 3.10–3.13.

### Sample data

```bash
python manage.py seed_demo                     # 6 months of history
python manage.py seed_demo --months 12         # a year
python manage.py seed_demo --reset             # wipe first, then regenerate
```

`--reset` deletes **all** transactions, budgets, categories, and wallets.

## The exchange rate

Amounts are stored in AUD. Every rupiah figure on screen is `amount × rate`,
computed at render time, so there is exactly one number to be right about.

The rate is fetched from [open.er-api.com](https://open.er-api.com), falling
back to [frankfurter.dev](https://frankfurter.dev) if that is unreachable.
Neither needs an API key. It is refetched when the stored rate is more than
twelve hours old, which means roughly one page view a day pays for a network
round trip. To keep that out of page renders entirely, run

```bash
python manage.py fetch_rate          # point Task Scheduler or cron at this
python manage.py fetch_rate --force  # replace a hand-pinned rate too
```

**A failed fetch is never an error page.** The last known rate keeps being used
and the dashboard says the check failed. With no rate ever stored — a fresh
clone with no network — a built-in default applies until the first successful
fetch. Set `DJANGO_FX_FETCH=false` to stop it trying at all.

The strip under the dashboard filters shows the current rate, its age, and
where it came from. **Set manually** pins your own — useful when your bank gave
you a rate the market did not — and **Use live rate** goes back to fetching.

> Migration `0003_amounts_to_aud` restated every existing rupiah amount at a
> **pinned** rate of 12,621, not a live one: a migration has to give the same
> result on every machine and every replay. It is reversible, but rounding to
> cents is lossy, so **back up `db.sqlite3` before migrating**. Override the
> rate with `DJANGO_FX_MIGRATION_RATE` if you run it fresh.

## Scanning receipts

The reader talks to any **OpenAI-compatible** endpoint, so the provider is
configuration rather than code:

```
AI_API_KEY=sk-...
AI_BASE_URL=https://api.deepseek.com
AI_MODEL=deepseek-chat
AI_VISION=false
```

> **Reading a photo needs a model that can see, and DeepSeek's public API is
> text-only** — `deepseek-chat` and `deepseek-reasoner` both reject images.
> With the defaults above the **Scan a receipt** button is not rendered. To use
> scanning, point `AI_BASE_URL` and `AI_MODEL` at an OpenAI-compatible vision
> model and set `AI_VISION=true`. That flag is a statement about the model, not
> a preference: without it the button is hidden rather than offered and then
> failing on every photo.

Without a key nothing is rendered either, and nothing else changes — the app
still runs with no environment at all.

With scanning on, a **Scan a receipt** button appears on the New Transaction
page. Tapping it opens the camera; the photo is downscaled in the browser, read
by the configured model, and the answer fills in the amount, date, category and
note for you to check before saving.

*Migrating from an earlier version:* `ANTHROPIC_API_KEY` is no longer read.
Replace it with the four `AI_*` variables above — there is no fallback, because
an Anthropic key pointed at another provider just fails authentication.

Three things worth knowing about how it behaves:

- **It never saves anything.** The scan fills the form; you still press *Add
  transaction*. So a scanned entry goes through exactly the same validation as
  a typed one, and a misread total is something you correct before it lands
  rather than after.
- **It only fills blank fields.** Scan again after correcting the amount and
  your correction survives.
- **Photos are not stored.** The image is held in memory for the length of one
  request and dropped — nothing on disk, nothing in the database.

It reads the currency off the receipt rather than assuming. A rupiah receipt is
converted at your current rate and the page shows both figures, so you can see
the conversion rather than trust it. A receipt in some third currency is
refused outright rather than guessed at.

Categories come from your own list, sent with each scan — rename a category or
add one and the next scan uses it, with no code change. If nothing fits, the
category is left blank rather than forced.

## Using it from your phone

Both devices need to be on the same Wi-Fi.

```bash
# Find your PC's LAN address
ipconfig | findstr IPv4

# Bind to all interfaces instead of just localhost
python manage.py runserver 0.0.0.0:8000
```

Then open `http://<your-PC-IP>:8000` on the phone — for example
`http://192.168.1.10:8000`.

In `DEBUG` mode any host is accepted, so no configuration is needed. If Windows
Firewall prompts about Python accepting connections, allow it on private
networks.

## Deploying for real

`DEBUG` off changes several defaults, so work through all of these:

1. **Generate a secret key.** With `DJANGO_DEBUG=false` the app refuses to start
   without one — deliberately, since a predictable key lets anyone forge a
   session cookie.
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(50))"
   ```
2. **Set the environment.** Copy `.env.example` and fill it in:
   ```
   DJANGO_DEBUG=false
   DJANGO_SECRET_KEY=<the key from step 1>
   DJANGO_ALLOWED_HOSTS=tracker.example.com
   DJANGO_CSRF_TRUSTED_ORIGINS=https://tracker.example.com
   DJANGO_HTTPS=true
   ```
   Only set `DJANGO_HTTPS=true` when TLS is actually terminated in front of the
   app. On plain HTTP it marks the session cookie `Secure`, the browser stops
   sending it back, and login silently fails.
3. **Collect static files** (optional but worth it). WhiteNoise serves them
   either way — without a manifest it reads `static/` directly, with one it
   serves hashed, permanently cacheable filenames:
   ```bash
   python manage.py collectstatic --noinput
   ```
   The app picks the manifest up automatically when `staticfiles/staticfiles.json`
   exists, so a forgotten `collectstatic` costs you caching, not the site.
4. **Check the deployment warnings:**
   ```bash
   python manage.py check --deploy
   ```
5. **Run under a real server**, not `runserver`:
   ```bash
   python -m gunicorn config.wsgi:application     # Linux
   python -m waitress --port=8000 config.wsgi:application   # Windows
   ```
   Neither is in `requirements.txt` — add whichever you use.
6. **Back up `db.sqlite3`.** It is the entire database. Copy it while the app is
   stopped, or use `sqlite3 db.sqlite3 ".backup backup.sqlite3"` while running.

SQLite is genuinely fine here: one user, a few thousand rows a year. WAL mode is
enabled so a page load never blocks on a form submit.

## Deploying to Vercel with Neon

Vercel runs the app as a serverless function. Two things follow from that, and
they are the whole reason this section exists:

* **The filesystem is read-only and not shared between invocations**, so SQLite
  cannot be the database. Postgres is required, and the app refuses to start on
  Vercel without `DATABASE_URL` rather than appearing to work and losing writes.
* **A function is frozen between requests**, so a connection it thinks it still
  holds is one Neon is still counting. Connections are closed with the response
  (`CONN_MAX_AGE=0`), and you should point at Neon's pooled endpoint.

### 1. Create the Neon database

In the Neon console, create a project and copy the connection string. Take the
**pooled** one — its host has `-pooler` in it:

```
postgresql://owner:PASSWORD@ep-something-123456-pooler.ap-southeast-1.aws.neon.tech/tracker?sslmode=require
```

The app detects the `-pooler` host and turns off server-side cursors, because
Neon's pooler is PgBouncer in transaction mode and cannot keep one between
statements — the CSV export streams with `.iterator()` and would otherwise fail
on the deployed site only.

### 2. Create the schema, from your machine

Migrations are not run on deploy: a build that migrates is a build that can
half-migrate. Run them yourself against Neon before the first deploy, and again
after any deploy that adds one.

```bash
# PowerShell
$env:DATABASE_URL = "postgresql://...-pooler.../tracker?sslmode=require"
python manage.py migrate
python manage.py createsuperuser
```

```bash
# bash
export DATABASE_URL="postgresql://...-pooler.../tracker?sslmode=require"
python manage.py migrate
python manage.py createsuperuser
```

**Moving the data you already have** out of SQLite, if you want to keep it:

```bash
# with DATABASE_URL unset, so this reads the local file
python manage.py dumpdata --natural-foreign --natural-primary \
  -e contenttypes -e auth.Permission -e sessions --indent 2 > transfer.json

# then with DATABASE_URL set, into the freshly migrated Neon database
python manage.py loaddata transfer.json
```

Delete `transfer.json` afterwards — it contains every transaction in plaintext.

### 3. Set the environment variables in Vercel

Project → Settings → Environment Variables:

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | the pooled Neon string from step 1 |
| `DJANGO_SECRET_KEY` | `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_TIME_ZONE` | `Asia/Jakarta` |
| `AI_API_KEY` | optional — the key for your OpenAI-compatible provider |
| `AI_BASE_URL` | optional — defaults to `https://api.deepseek.com` |
| `AI_MODEL` | optional — defaults to `deepseek-chat` |
| `AI_VISION` | optional — `true` only if `AI_MODEL` can read images |

That is the whole required set. `DJANGO_DEBUG`, `DJANGO_HTTPS`,
`DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` all default correctly
on Vercel — debug off, HTTPS on, and the deployment's own `*.vercel.app`
hostnames trusted, including the preview URL that changes on every push. Add
`DJANGO_ALLOWED_HOSTS` only for a custom domain; it is appended to those
defaults, not a replacement for them.

Set `DJANGO_FX_FETCH=false` if you would rather the rate never be fetched during
a request. Each cold start has its own memory, so the in-request refresh runs
more often on serverless than it does on a long-lived server.

### 4. Deploy

Run `commit.bat` (see below) to put the code on GitHub, then import the repo at
[vercel.com/new](https://vercel.com/new). Every later run of the script is a
deploy, since Vercel builds on push.

Or go straight from this directory with the CLI, no GitHub involved:

```bash
npx vercel        # preview
npx vercel --prod
```

`vercel.json` routes every path to `api/index.py`, which is the WSGI callable.
Static files are served by WhiteNoise from inside the function, so there is no
build step and nothing to configure.

### Committing and pushing: `commit.bat`

Double-click it, or run it from a terminal in this folder:

```bat
commit.bat                          :: auto message, commit and push
commit.bat "Fix the range control"  :: your subject line, auto body
commit.bat --no-push                :: commit only
```

It creates the repository and adds the
[money-tracker](https://github.com/Athoillah21/money-tracker) remote on first
run, so there is nothing to set up beforehand except telling Git who you are:

```bat
git config --global user.name  "Your Name"
git config --global user.email "you@example.com"
```

The message is built from `git diff --cached`, so it always describes the
commit it is attached to:

```
Update tracker: 3 files, +47 / -12

Added:
tracker/forms.py

Modified:
tracker/models.py
tracker/views.py

Summary: 1 added, 2 modified, 0 deleted, 0 renamed
Lines:   +47 / -12
```

The subject names the folder when every change is inside one, names the file
when there is only one, and picks Add / Remove / Update from what actually
happened. Pass your own subject as the first argument when the *why* matters
more than the *what* — the body is still generated.

**It refuses to commit `db.sqlite3`, `.env`, or `transfer.json`**, by name,
before writing anything. Those are in `.gitignore`, but a file that was tracked
before the rule existed stays tracked, and `git add -A` would keep publishing
it — which for this app means every transaction you have, or your secret key,
in a public repo. If it stops you, untrack the file and keep it on disk:

```bat
git rm --cached db.sqlite3
```

### Afterwards

* `python manage.py check --deploy` with the production environment set should
  report nothing.
* Neon's free tier suspends an idle database. The first request after a suspend
  waits for it to wake, so an occasional slow page load is expected, not a bug.
* Backups are Neon's job now, not a file copy: use its branching/restore
  features, or `pg_dump` on a schedule.

## CSV format

```csv
date,kind,category,wallet,amount,note
2026-07-01,Income,Salary,BCA,675.00,July payroll
2026-07-02,Expense,Food,Cash,4.50,Lunch
```

| Column | Required | Notes |
|---|---|---|
| `date` | yes | `YYYY-MM-DD` |
| `kind` | see note | `Income`/`Expense`, `Masuk`/`Keluar`, `Credit`/`Debit`. Optional if the category already exists — its type is used. |
| `category` | yes | Matched by name, case-insensitive |
| `wallet` | no | Falls back to your first wallet |
| `amount` | yes | Australian dollars: `1840`, `1840.00`, or `1,840.00` |
| `note` | no | |

Comma and semicolon separators both work, as do UTF-8 and Windows-1252 files.

The export covers **income and expense only**. Transfers between your own
wallets are not in it, and should not be: they are not money earned or spent, so
including them would double-count on re-import.

A rupiah-style `1.500.000` is **rejected**, not silently read as 1500000. Files
exported before the switch to AUD are in rupiah, and importing one as dollars
would multiply every amount by about 12,000 with nothing on screen to show it.

**An import is all-or-nothing.** If any row is malformed, nothing is written and
every problem is listed by row number. That way a failed import never leaves you
guessing which half of the file landed.

## Testing

```bash
python manage.py test
```

239 tests, covering day/week/month bucketing (including week/month boundaries,
zero-filled gaps, and the range control that feeds it), rupiah parsing and
formatting round-trips, budget thresholds, wallet balances, the CSV round trip,
`DATABASE_URL` parsing, receipt reading and its currency conversion, and that
every view requires a login.

The suite runs against whatever `DATABASE_URL` points at, so to check the app
against Neon rather than SQLite, set it and run the same command. Django creates
and drops a `test_` database, which the Neon role must be allowed to do.

## How it is put together

```
api/index.py    Vercel entrypoint -- the WSGI app, nothing else
vercel.json     routes every path to it
config/         settings, URLs, WSGI
tracker/
  models.py     Category, Wallet, Transaction, Transfer, Budget, ExchangeRate
  analytics.py  all the grouping and totalling
  charts.py     SVG geometry, computed in Python
  money.py      AUD and rupiah formatting and parsing
  rates.py      fetching, caching, and applying the AUD -> IDR rate
  receipts.py   reading a receipt photo through an OpenAI-compatible model
  context.py    puts the current rate into every template
  forms.py      forms, incl. the dollar-aware amount field
  views.py      pages, CSV export/import, rate controls
templates/      one directory, extending base.html
static/         app.css (design tokens) and app.js (theme + tooltips)
```

A few decisions worth knowing before you change things:

- **`Transaction.date` is a `DateField`, not a `DateTimeField`.** Grouping a
  datetime into days depends on the active timezone, so an 11pm entry can land in
  the wrong day's bucket. A plain date cannot drift.
- **Income vs expense is not stored on a transaction** — it is read through
  `category__kind`. Storing it in both places would let a row claim "income"
  while pointing at an expense category, with nothing to reconcile them.
- **Money is always `Decimal`.** Never introduce a `float` into an amount path.
- **Empty buckets are returned with zero totals, not skipped.** An omitted bucket
  silently compresses the chart's x-axis and misreports the trend.
- **A named range preset beats any `start`/`end` sent with it.** The filter's
  date boxes always hold the current range, so if they were read alongside the
  preset dropdown they would overrule the preset just chosen and the control
  would look stuck. The two are separate `<form>`s for the same reason.
- **A grouping too fine for its range is stepped down, not honoured.**
  `?range=all&period=day` over several years asks for thousands of columns;
  `analytics.clamp_period` coarsens to the finest grouping that still fits.
- **Wallet balances are computed, never stored.** A cached column would drift the
  moment a row is edited through the admin or a CSV import.
- **A transfer is its own table, not two transactions.** Direction on a
  transaction comes from its category, and no category means "neither in nor
  out" — a synthetic one would have to claim income or expense and would then
  land in every KPI, category total, budget and chart, suppressible only by an
  `exclude()` that every future query has to remember. A separate table makes
  "a transfer is not income or expense" true of the schema instead. The cost is
  that `Wallet.balance()` and `analytics.wallet_balances()` both have to account
  for it; a test pins the two together so they cannot drift apart.
- **Categories in use cannot be deleted**, only archived — the foreign key is
  `PROTECT`, and the delete page routes you to archiving instead.
- **The rupiah figure is always derived, never stored.** One rate, applied at
  render time, to past and present amounts alike. A per-transaction rate column
  would be more historically accurate, and was deliberately not built: it makes
  every total depend on when each row happened to be entered.
- **A page render never depends on the network.** `rates.py` swallows every
  fetch failure and falls back to the last stored rate; nothing above
  `fetch_remote()` raises. `receipts.py` follows the same rule — every failure
  becomes a message, never an exception in a view.
- **Scanning fills the form; it never writes.** The scan endpoint returns JSON
  and nothing else, so `TransactionForm` stays the only path money takes into
  the database, with one set of validation to keep correct.
- **A receipt in an unrecognised currency is refused, not converted.** Read as
  dollars, a Rp 150.000 receipt would become an A$150,000 transaction with
  nothing on screen to reveal it — the same class of bug `parse_aud` guards.
- **Chart colours are chosen for colourblind separation**, and the category
  colour picker offers a fixed set of swatches rather than a freeform hex field
  so no choice can make two series indistinguishable. The dark theme has its own
  set of steps rather than an inverted flip of the light ones — and the eight
  slots exist twice, in `models.py` and as `--slot-*` in `app.css`, so a
  category's legend dot and its donut arc must be changed together.
- **The breakdown is a donut with a ranked legend, not a bare pie.** The ring
  answers "what share", the rows under it answer "how much, exactly" and carry
  the names. Arcs are separated by a 2px gap and floored at 3px of length, so
  two neighbours never merge and a sub-1% category never vanishes while its row
  is still listed. The floor borrows length the ring does not have, so
  `_slice_arcs` pays it back out of the larger arcs — otherwise the last slice
  wraps past twelve o'clock and overlaps the first.
