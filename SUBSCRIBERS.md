# Low Noise: email sign-ups for other people

This adds a public sign-up page. People tell you what they do, what jobs they
want and where. Each person then gets their own job email, on the days they
choose. Support (a coffee or £1 a month) is optional and goes through Ko-fi.

Your personal internbot (`fetch.py`) does not change. This runs next to it.

---

## How it works

```
 sign-up page (GitHub Pages, docs/)
        │  subscribe()
        ▼
 Supabase database ──► confirmation email (Resend)
        ▲                     │ person taps the link
        │ confirm_subscription()  ◄── docs/confirm.html
        │
 GitHub Actions, every morning: subscribers.py
        │  reads active subscribers (secret key)
        │  searches Reed + Adzuna for each person
        ▼
 one email per person (Resend), with an unsubscribe link
```

| Part | Where | Cost |
|---|---|---|
| Sign-up page | GitHub Pages, from the `docs/` folder | Free |
| Database | Supabase free plan | Free |
| Emails | Resend free plan (3,000 a month, 100 a day) | Free |
| Your own domain for sending | Any registrar | About £5 to £12 a year |
| Daily run | GitHub Actions (this repo is public) | Free |
| Support payments | Ko-fi | Ko-fi and PayPal/Stripe fees |

**Why a domain?** Without one, Resend only sends to your own email address,
and mail from a Gmail address to strangers often goes to spam. A cheap
`.co.uk` or `.uk` fixes both.

**The data is never in this repo.** The repo is public. Subscriber details stay
in Supabase. The workflow only prints the first 3 letters of each email.

---

## Setup, about 45 minutes

### 1. Supabase (the database)

1. Make a free account at supabase.com. Make a new project. Choose the
   **London (eu-west-2)** region.
2. Go to **SQL Editor**, then **New query**. Paste all of
   [`supabase/schema.sql`](supabase/schema.sql) and click **Run**.
3. Go to **Project Settings**, then **API Keys**. Copy these:
   - the **Project URL**
   - the **anon / publishable** key. This one is public. It goes in `docs/config.js`.
   - the **service_role / secret** key. This one is **secret**. It goes only
     in GitHub Secrets. Never put it in a file.

### 2. Resend (sending email)

1. Buy a domain if you do not have one.
2. Make a free account at resend.com. Go to **Domains**, add your domain and
   add the DNS records it shows you at your registrar. Wait for "Verified".
3. Go to **API Keys** and make a key with "Sending access".
4. Back in Supabase, open a **new** SQL query and run this with your real key.
   Do not save the key in any file:

   ```sql
   select vault.create_secret('re_YOUR_KEY_HERE', 'resend_api_key');
   update private.settings set value = 'Low Noise <jobs@your-domain.co.uk>' where key = 'email_from';
   ```

### 3. Ko-fi (optional support)

1. Make a Ko-fi page. Copy its link, for example `https://ko-fi.com/yourname`.
2. For £1 a month, turn on monthly support or make a membership tier, and copy
   that link too.

About the money:

- On £1, the payment provider keeps a fixed fee of about 20p to 30p. A one-off
  £3 coffee loses much less in percentage. Keep both buttons and let people
  choose.
- Support is a tip, not a payment for the service. Everybody gets the same
  emails. This keeps it simple: no payment code, no card data, no refunds
  to handle.
- In the UK, the first £1,000 a year of this type of income is covered by the
  trading allowance. Check gov.uk if it grows.

### 4. Fill in the settings

**`docs/config.js`** (public, used by the website):

```js
supabaseUrl: "https://abcdxyz.supabase.co",
supabaseAnonKey: "sb_publishable_...",      // the PUBLIC key
coffeeUrl: "https://ko-fi.com/yourname",
monthlyUrl: "https://ko-fi.com/yourname/tiers",
contactEmail: "you@your-domain.co.uk",
makerName: "Your first name",          // signs the "Why I made this" note
```

**`config.json`**, the `subscribers` block (used by the daily emails):

| Key | What it does |
|---|---|
| `brand_name` | Name in the emails (Low Noise). Change it in `docs/config.js` and the database too |
| `site_url` | Address of the sign-up page, used for links |
| `email_from` | Sender. Must use your verified Resend domain |
| `coffee_url`, `monthly_url` | Support buttons in the emails. Empty hides them |
| `max_jobs_per_email` | Most jobs in one email (12) |
| `min_score` | Lowest score that gets sent (35 of 100) |
| `max_days_old` | Ignore adverts older than this (14) |
| `max_calls_per_source` | Most Reed and most Adzuna calls in one run (120 each) |

### 5. Turn on the website

GitHub repo, **Settings**, **Pages**. Source: **Deploy from a branch**.
Branch: `main`, folder: `/docs`. Save. After a minute the page is at
`https://mrspoonpog.github.io/Jobs-Search-Assistant/`.

### 6. GitHub Secrets

**Settings**, **Secrets and variables**, **Actions**. Add these next to the
ones internbot already uses:

| Secret | Value |
|---|---|
| `SUPABASE_URL` | the Project URL |
| `SUPABASE_SERVICE_KEY` | the **secret** service_role key |
| `RESEND_API_KEY` | your Resend key |

`ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and `REED_API_KEY` are already there.

### 7. Test it

1. Sign up on your own page with your own email. Tap the confirmation link.
2. GitHub, **Actions**, **subscriber emails**, **Run workflow**. Keep
   "Dry run" ticked. The log shows what each person would get.
3. Run it again with "Dry run" not ticked. Your first email arrives.

After that it runs every morning by itself.

If the confirmation email does not arrive, run this in the Supabase SQL Editor:

```sql
select id, status_code, content from net._http_response order by id desc limit 10;
```

A `403` or `422` from Resend usually means the domain is not verified yet or
`email_from` does not use that domain.

---

## What people get

- **The first email** comes at the next morning run after they confirm, on any day.
- **After that**, on their days: every weekday, Mondays and Thursdays, or Mondays.
- **No new jobs, no email.** A job is never sent to the same person twice.
- **Changing settings:** they fill in the form again with the same email. The
  new settings apply only after they tap the new confirmation link, so nobody
  can change someone else's settings.
- **Unsubscribe** is one click and deletes their row and history.

### How jobs are picked

Each person's job titles (up to 3) are searched on Reed and Adzuna near their
location. People who search for the same thing in the same place share one
search. Each job then gets a score out of 100:

| Points | For |
|---|---|
| up to 45 | The job title matches what they asked for |
| up to 18 | The level matches (internship, entry, junior, mid, senior) |
| up to 20 | Posted in the last 2 days (12 in a week, 5 in two weeks) |
| up to 12 | The advert mentions their skills |
| 8 | Salary at or above their lowest salary |
| 5 to 10 | Location or remote fit, job type fit |

These remove a job: no title match, a senior title for someone who wants
entry level or junior, a salary under their lowest, the wrong job type, or a
"remote" result that does not say remote.

---

## Limits and things to watch

- **API limits.** Reed and Adzuna free keys have rate limits, and internbot
  uses the same keys. `max_calls_per_source` stops one run from using them
  all. If the limit stops a run, the people not done are first in the queue
  the next morning. Each person costs at most 3 calls per source, or 6 with
  remote. Check the limits on your Adzuna and Reed developer pages.
- **Resend free plan:** 100 emails a day. That is about 100 daily subscribers,
  or more if most choose twice a week or weekly.
- **Supabase free plan** pauses a project after a week with no activity. The
  daily run uses it, so this does not happen while the workflow runs.
- **Spam protection.** The form has a hidden field for bots. One address gets
  at most one confirmation email every 10 minutes. The whole site sends at
  most 60 confirmation emails an hour.

## The legal part (UK)

You collect personal data, so:

- **Privacy notice:** `docs/privacy.html` is done. Add your contact email in
  `docs/config.js` so it shows.
- **Consent:** the sentence next to the button says what people get, and the confirmation email (double opt-in) proves they asked for it.
- **Unsubscribe in every email:** done, and it deletes the data.
- **ICO fee:** people who process personal data may have to pay the ICO a
  small yearly fee. Do the 2-minute self-assessment at ico.org.uk to check.

## Files

| File | What it is |
|---|---|
| `docs/index.html` | The sign-up page |
| `docs/sample-email.html` | The example email shown on the sign-up page. Make it again with `python subscribers.py --preview docs/sample-email.html` |
| `docs/confirm.html` | Page the confirmation link opens |
| `docs/unsubscribe.html` | Page the unsubscribe link opens |
| `docs/privacy.html` | Privacy notice |
| `docs/style.css` | The theme: Teal Slate background, Forest Green type. All colours are at the top |
| `docs/fonts/` | Source Sans 3 and JetBrains Mono, hosted here |
| `docs/config.js` | Public settings for the pages |
| `supabase/schema.sql` | Database tables and functions. Run once |
| `subscribers.py` | The daily emails |
| `.github/workflows/subscribers.yml` | Runs `subscribers.py` every morning |

## Commands

```bash
python subscribers.py --preview email.html   # sample email, no keys needed
```

```bash
python subscribers.py --dry-run              # real search, sends nothing
```

```bash
python subscribers.py --only you@example.com --force   # just you, any day
```
