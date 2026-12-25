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
        ▲                     │ person opens the link, presses Confirm
        │ confirm_subscription()  ◄── docs/confirm.html
        │
 GitHub Actions, every morning: subscribers.py
        │  reads active subscribers (secret key)
        │  searches Reed, Adzuna, NHS Jobs and GOV.UK job services for each person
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

**The data is never in this repo.** The repo is public, so its workflow logs
are public too. Subscriber details stay in Supabase. In GitHub, the workflow log
shows only a number and counts for each person, and counts for the whole run
(the `quality:` lines), also in a dry run. It never shows an email address,
the jobs a person wants, or the job titles found.

---

## Setup, about 45 minutes

### 1. Supabase (the database)

1. Make a free account at supabase.com. Make a new project. Choose the
   **London (eu-west-2)** region. The privacy page says London: if you
   choose another region, change that line in `docs/privacy.html`.
2. Go to **SQL Editor**, then **New query**. Paste all of
   [`supabase/schema.sql`](supabase/schema.sql) and click **Run**.
   Supabase can warn "This query includes destructive operations". This is
   because one line replaces an old function. Click **Run query**.
   If you ran an older copy of this file before, run the new one again. It
   adds the new columns and keeps your data.

   The file also gives the secret key access to the 2 tables. New Supabase
   projects do not do this by themselves. Without it, the daily run stops with
   `42501` or `permission denied for table subscribers`.
3. Click **Connect** at the top of the project page. Copy the **Project URL**
   (it starts with `https://` and ends with `.supabase.co`). Then go to
   **Project Settings**, then **API Keys**. (The old anon and service_role
   keys are behind "View legacy API keys". They also work, but Supabase is
   retiring them.) Copy these:
   - the **publishable** key (`sb_publishable_...`). This one is public. It goes in `docs/config.js`.
   - the **secret** key (`sb_secret_...`). This one is **secret**. It goes only
     in GitHub Secrets. Never put it in a file. Click the eye icon to show it.

### 2. Resend (sending email)

1. Buy a domain if you do not have one, from a registrar (a company that
   sells domain names, such as Cloudflare, Namecheap or 123 Reg). Its DNS
   records are on a page called DNS or Manage DNS.
2. Make a free account at resend.com. Go to **Domains**, add your domain and
   add the DNS records it shows you at your registrar. "Verified" can take
   from a few minutes to 1 day. You need it only for the test in step 7, so
   continue with the next steps. Also add 2 more things at your registrar:
   - A TXT record with the name `_dmarc` and the value `v=DMARC1; p=none;`.
     It helps stop other people from sending fake email from your domain.
   - Email forwarding from `jobs@your-domain.co.uk` to an inbox you read.
     Most registrars have this for free. People sometimes reply "stop"; if
     the reply bounces, they often press "Report spam" instead.

   In Resend, if it offers click tracking or open tracking for your domain,
   leave both off. Click tracking changes every link in the email, so the
   tracking service would get each person's unsubscribe link.
3. Go to **API Keys**, then **Create API Key**, and choose "Sending access".
   Copy the key now: Resend shows it only once. You need it in the next step,
   in step 5, and for a real test on your computer.
4. Back in Supabase, open a **new** SQL query. Change `re_YOUR_KEY_HERE` to
   your Resend key and `your-domain.co.uk` to your domain. Then run it. Do not
   save the key in any file:

   ```sql
   select vault.create_secret('re_YOUR_KEY_HERE', 'resend_api_key');
   update private.settings set value = 'Low Noise <jobs@your-domain.co.uk>' where key = 'email_from';
   update private.settings set value = 'Low Noise' where key = 'brand_name';
   update private.settings set value = 'https://mrspoonpog.github.io/Jobs-Search-Assistant' where key = 'site_url';
   ```

   The SQL Editor can keep your queries in its list on the left. After the
   query runs, delete it from that list, or change the key in it back to
   `re_YOUR_KEY_HERE`, so the key stays only in Vault.

   `site_url` must be the same as `site_url` in `config.json`. The
   confirmation link uses the database value, and the job emails use
   `config.json`.

   Run the `vault.create_secret` line only once: a second time fails with
   `duplicate key`, and the other lines in that run do not save. To run the
   block again, delete that line first. To change the key later, run this.
   Change `re_NEW_KEY` to your new key. Then change `RESEND_API_KEY` in
   GitHub Secrets too:

   ```sql
   select vault.update_secret(
     (select id from vault.secrets where name = 'resend_api_key'),
     're_NEW_KEY');
   ```

### 3. Ko-fi (optional support)

1. Make a Ko-fi page. Copy its link, for example `https://ko-fi.com/yourname`.
2. For £1 a month, go to **Memberships**. Set the mode to **Membership
   tiers**, make one £1 tier and publish it. Your link is
   `https://ko-fi.com/yourname/tiers`.

About the money:

- On £1, the payment provider keeps a fixed fee of about 20p to 30p. A one-off
  £3 coffee loses much less in percentage. Keep both buttons and let people
  choose.
- Support is a tip, not a payment for the service. Everybody gets the same
  emails. This keeps it simple: no payment code, no card data, no refunds
  to handle.
- In the UK, the first £1,000 a year of this type of income is covered by the
  trading allowance. Check gov.uk if it grows.

### 4. Edit the settings

**`docs/config.js`** (public, used by the website). Open the file and type
each value between its empty quotes `""`. Do not delete or change the other
lines, such as `window.JSA_CONFIG = {` and `};`: without them the form
sends nothing. The lines that you fill in look like this:

```js
supabaseUrl: "https://abcdxyz.supabase.co",
supabaseAnonKey: "sb_publishable_...",      // the PUBLIC key
coffeeUrl: "https://ko-fi.com/yourname",
monthlyUrl: "https://ko-fi.com/yourname/tiers",
contactEmail: "you@gmail.com",          // an address you read
makerName: "Your first name",          // signs the "Why I made this" note
```

The pages may connect only to an address that ends in `.supabase.co`
(their Content-Security-Policy). If you use a custom domain for Supabase,
change `connect-src` in that policy: it is a `<meta>` line near the top of
`docs/index.html`, `docs/confirm.html`, `docs/unsubscribe.html` and
`docs/privacy.html`, and in `PAGE_HEAD` in `subscribers.py` (for the tips
page: then make `docs/tips.html` again, see "Updating the tips"). Change
all 5 the same way.

**`config.json`**, the `subscribers` block (used by the daily emails):

| Key | What it does |
|---|---|
| `brand_name` | Name in the emails (Low Noise). If you change it, also change `brand` in `docs/config.js` and `brand_name` in the database (step 2) |
| `site_url` | Address of the sign-up page, used for links |
| `email_from` | Sender. Must use your verified Resend domain |
| `coffee_url`, `monthly_url` | Support buttons in the emails. Empty hides them. Each must start with `https://`, or it is hidden |
| `max_jobs_per_email` | Most jobs in one email (12) |
| `min_score` | Lowest score that gets sent (35 of 100) |
| `max_days_old` | Ignore adverts older than this, on all boards (14). Reed, NHS Jobs, Teaching Vacancies and Find an apprenticeship also ignore adverts with no date |
| `max_calls_per_source` | Most calls to each service in one run (100 each): Reed, Adzuna, NHS Jobs, Teaching Vacancies pages and Find an apprenticeship. postcodes.io gets 5 times this (500). Do not set it below 50: 14 days of school ads take about 45 pages, and a busy NHS Jobs search can take 2 calls |
| `max_emails_per_run` | Most job emails in 20 hours (50), for all runs together, so 50 of Resend's 100 a day stay for confirmation emails. A second run in those 20 hours sends only what is left |
| `max_run_minutes` | (optional) The run stops by itself after this many minutes (22), before GitHub's 30-minute limit. The people not checked go first on the next run |

You must change 3 values in `config.json`: `email_from` (the same sender as
in Supabase), `coffee_url` and `monthly_url` (the same links as in
`docs/config.js`, or empty). Until you change `email_from`, every job email
fails with "Resend 403". Keep the other values.

Make these edits before you merge. To edit a file on GitHub:
1. Open the pull request and find the branch name after "from". It starts
   with `claude/`.
2. On the repo's main page, click the button that says **main** and choose
   that branch.
3. Open the file and click the pencil icon. Make the change.
4. Click **Commit changes...**, then **Commit changes** again.

If you already merged, make the same edits on **main**.

### 5. GitHub Secrets

Do this before you merge. After the merge, the daily run can start the next
morning, and without the secrets it fails.

**Settings**, **Secrets and variables**, **Actions**. Add these next to the
ones internbot already uses. For each secret, click **New repository
secret**, type the name and the value, then click **Add secret**:

| Secret | Value |
|---|---|
| `SUPABASE_URL` | the Project URL |
| `SUPABASE_SERVICE_KEY` | the **secret** key |
| `RESEND_API_KEY` | your Resend key |

`ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and `REED_API_KEY` are already there.

NHS Jobs, Teaching Vacancies and postcodes.io need no key.

**Optional: apprenticeships.** Find an apprenticeship (GOV.UK) needs a free
key. Without it, the run does not search for apprenticeships. To get one:

1. Go to developer.apprenticeships.education.gov.uk and find "If you're
   working on your own".
2. Create an account and get a key for the **Display Advert API**.
3. Add it as the secret `APPRENTICESHIP_API_KEY`.

You can add it at any time. The next run uses it.

### 6. Merge, then turn on the website

The new files are on a branch until you merge its pull request. GitHub Pages
and the daily workflow both use `main`, so merge the pull request now.

Then go to the GitHub repo, **Settings**, **Pages**. Source: **Deploy from a branch**.
Branch: `main`, folder: `/docs`. Save. After a minute the page is at
`https://mrspoonpog.github.io/Jobs-Search-Assistant/`.

### 7. Test it

1. Sign up on your own page with your own email. Open the link in the
   confirmation email, then press **Confirm** on the page that opens. Wait
   until it says "Confirmed".
2. GitHub, **Actions**, **subscriber emails**, **Run workflow**. Keep
   "Dry run" ticked. When the run has a green tick, click it, then **run**,
   then **Send subscriber digests**. That step shows how many jobs it found
   for each person.
   To see the job titles too, do the dry run on your computer (see Commands).
3. Run it again with "Dry run" not ticked. The line that starts with `sent`
   says `sent 1` when your email went out (look in spam too), `nothing new for 1`
   when no job scored 35 or more (the dry run said `0 to send`), or
   `failed 1`, with the reason on a line above. With `failed 1`, the run is
   red and the last line starts with `RUN FAILED`. A second real run on the same day sends nothing. To
   test again on the same day, use `--only` with `--force` on your computer
   (see Commands). You get only job ads that you did not get before, so a
   repeat test soon after usually sends nothing.

After that it runs every morning at 06:47 UTC (06:47 UK time in winter, 07:47
in summer) while the repo has activity. GitHub can start a scheduled run late.
See "GitHub stops idle schedules" below.

If the workflow log shows `42501` or `permission denied for table`, run this
in the Supabase SQL Editor:

```sql
grant select, insert, update, delete on public.subscribers, public.sent_jobs to service_role;
```

If the confirmation email does not arrive, run this in the Supabase SQL Editor.
Run it within 6 hours of the sign-up: Supabase keeps the replies for 6 hours only.

```sql
select id, status_code, content from net._http_response order by id desc limit 10;
```

A `403` or `422` from Resend usually means the domain is not verified yet or
`email_from` does not use that domain. After you fix it, wait 10 minutes,
then sign up again. One inbox gets at most 1 confirmation email every 10
minutes and 3 in 24 hours; the count starts again after 24 hours with no
confirmation email. Emails that failed count too. Addresses that go to the
same inbox count together: `you+test@gmail.com` and `y.ou@gmail.com` count
as `you@gmail.com`. They are also the same sign-up: a form sent with
`y.ou@gmail.com` changes the settings of `you@gmail.com`, and the
confirmation email goes to `you@gmail.com`. If you already signed up 3 times
in the last 24 hours, run this first, with your own address. It keeps your
settings:

```sql
update public.subscribers set confirm_count = 0, confirm_sent_at = now() - interval '10 minutes'
 where private.mailbox(email) = private.mailbox(lower('you@example.com'))
 returning email;
```

It shows each address that it changed. If it shows no rows, check the address.

---

## What people get

- **The first check** is at the next morning run after they confirm, on any
  day. If it finds a match, the first email goes out then.
- **After that**, on their days: every weekday, Mondays and Thursdays, or Mondays.
  If a day is missed (for example, the API limit stopped the run), they get
  checked on the next weekday. Each person is checked once on each UK day,
  and not twice in 12 hours: a run that starts late, or a run by hand at
  noon, does not stop the next morning's email.
- **No new jobs, no email.** A job ad is not sent to the same person again
  for 90 days: not the same link, and not the same title and company in the
  same town (a re-post). The same title and company in any town is held back
  for 3 weeks (`max_days_old` plus 7 days), because the job boards often list
  one ad with different place names, some days apart. After that, the same job in another town counts as
  a new opening. To find the same title and company, I ignore a legal ending
  ("Ltd", "plc"), "the", "UK" and "Group" in the company name. In the title,
  I ignore a work-mode or pay part ("(Remote)", "- £28k"), "URGENT",
  "Immediate start" and a reference code, and "&" is "and". A town or other brackets stay, so
  "Admin Assistant (Maternity Cover)" is another job. In one email, the
  title words can also be in another order ("Staff Nurse - Community" and
  "Community Staff Nurse"), and the company name can have more words such
  as "Practice", "Services" or "NHS Trust" ("Headington Dental" and
  "Headington Dental Practice"). The shorter name needs 2 words or more, so
  "Kings College" and "Kings College Hospital" stay apart.
  2 such ads in one email stay apart when they show 2 posts: both give
  postcodes in different districts, or both give a pay and one is more
  than 25% above the other. A second post takes only a free place: it
  pushes out no other ad. When the employer already has 3 ads in the
  email, its other posts go in 1 line under the same job ("4 more posts
  at Akari Care Limited: Prudhoe · Gateshead · …"), each place with its
  own link. These posts count as sent.
- **A weekly tip:** the first job email of each week can add 1 tip for the
  kind of job that the person wants: a free course, work experience, a paid
  training job, a grant or an exam discount (for example AWS Skill Builder for a cloud job, or
  TryHackMe for a cyber security job). The kind of job comes from the words
  of each wanted job ("cloud engineer" is cloud, "staff nurse" is health).
  A wanted job that names a teacher, lecturer or tutor gets only teaching
  and office tips ("science teacher" is teaching). Students, recent graduates, and people who chose an internship also get
  tips for students. When no kind fits, the tip is one for any
  job (for example Skills Bootcamps). When a kind fits, a tip for any job
  still takes 1 turn. A tip for 1 nation only goes only to people in that
  nation; with no known place, a tip for England can go, and its "who" line
  names the nations ("Adults in England"). The tip changes each week. People can take
  the **Tips** tick off in the form. Emails with no job ads are not sent, so
  a tip never comes alone.
- **Changing settings:** they send the form again with the same email
  address. The new settings apply only after they open the new confirmation
  link and press **Confirm**, so nobody can change someone else's settings.
  The new settings replace all the earlier ones, so they must send every
  setting again, not only the changes. If they do not confirm within 7 days,
  the new settings are deleted and the earlier ones stay.
- **Unsubscribe:** the link in every job email opens a page. Right after a
  person presses **Confirm**, the confirm page shows the same link, so they
  can leave before their first job email. One button press there deletes
  their row and history. Nothing happens when the page only
  loads, so link scanners cannot unsubscribe anyone.
- **A reply that says "stop":** on the same day, open a new SQL query in
  Supabase. Change `their@address.com` to their address. Then run it:

  ```sql
  delete from public.subscribers
   where private.mailbox(email) = private.mailbox(lower('their@address.com'))
   returning email;
  ```

  This deletes their details and history, as the unsubscribe link does. It
  shows each address that it deleted. If it shows no rows, check the address.

### How jobs are picked

Each person's job titles (up to 3) are searched near their location, within
their travel distance, on these job boards:

| Board | Key | How it searches |
|---|---|---|
| Reed and Adzuna | Yes | Job words and place |
| NHS Jobs | No | Job words in the job title, and place. NHS jobs in England, Scotland and Wales |
| Teaching Vacancies (GOV.UK) | No | It has no search. The run reads its list of school jobs from the last `max_days_old` days once (about 40 pages), and keeps the ads that have half or more of the job words in the title, within the travel distance |
| Find an apprenticeship (GOV.UK) | Yes, free | It has no job-word search. The run gets up to 300 new apprenticeships near each place once, and keeps the ads that have half or more of the job words in the title |

postcodes.io (free, no key) finds where the person's place is on a map.
NHS Jobs, Teaching Vacancies and Find an apprenticeship get only places that
postcodes.io finds: a town or city name, a postcode or the first half of a
postcode. A place with more than one meaning, such as "North London", or a
place in Northern Ireland, gets only Reed and Adzuna. "King's Lynn" and
"Kings Lynn", "Stoke-on-Trent" and "Stoke on Trent", and "Tunbridge Wells"
and "Royal Tunbridge Wells" are the same place, and a Welsh place can have
its English or Welsh name ("Swansea" or "Abertawe"). Some short names mean
the city or big town, because postcodes.io knows only the full name:
"Newcastle" is Newcastle upon Tyne (it found a part of Fife before), "Hull"
is Kingston upon Hull and "Stoke" is Stoke-on-Trent. The list is
`SHORT_PLACE` in `subscribers.py`. A person who means another place types
its full name, such as "Newcastle-under-Lyme". (NHS Jobs reads a place
that it does not know as a place in England: "Belfast" gave jobs in Plymouth.)
"England", "Scotland", "Wales", "Northern Ireland" and "Kent" also get only
Reed and Adzuna: postcodes.io takes them for small places of the same name
("Scotland" is a hamlet in Leeds). The list is `NOT_ONE_PLACE`.

The jobs field takes up to 3 jobs, split at a comma, a semicolon, a new
line, " or " (in any case) and "/" ("admin/receptionist" is 2 jobs). A "/"
next to a number does not split, and "24/7" is left out: "24/7 support
worker" is "support worker". A job with no letter and no number (only emoji
or marks) is not searched, and the sign-up page asks for a job.

If they type "Remote" or "work from home" in Where, only remote job ads are
searched, on Reed and Adzuna only; "UK" or "anywhere" means all of the UK.
"Remote UK", "UK remote", "Remote - UK", "Remote in the UK" and "home
working" also mean remote only; "Leeds (or remote)" means Leeds or remote.
"Hybrid" next to a place is a work mode, not a place: "Leeds (hybrid)" is
Leeds, and hybrid ads near Leeds come from that search.
People who search for the same thing in the same place, with the same
distance, share one search. Each job then gets a score out of 100:

| Points | For |
|---|---|
| 45, 28 or 12 | All words of a wanted job in the title (45); half of them or more in the title and the rest in the description (28); or all of them only in the description (12) |
| 18 or 6 | A word for their level in the title (18), else 6. For "senior", only a senior title gets 18. A senior title gets −15 instead when a student or graduate chose "any level" |
| 20, 12 or 5 | Posted in the last 2 days (20), 7 days (12) or 14 days (5). Days are calendar days, so an ad from 11pm yesterday is 1 day old |
| 4 a skill, up to 12 | Each of their skills that the advert names |
| 8 | Salary at or above their lowest salary. An hourly rate counts as 37.5 hours a week for 52 weeks |
| 5 | Job type matches, when the board gives one. Full-time or part-time and permanent or contract are checked as 2 separate questions |
| 10 or 6 | A local result (10), or a remote result that says remote (6). A remote result that needs office days in their own place counts as local (10) |

The most is 100. A job needs `min_score` (35) to go in an email. The
highest score goes first. With the same score, an ad in the person's own
place goes before an ad found by distance, then the newest goes first.

Words of 4 letters or fewer must match a whole word, so "java" does not
find "JavaScript" and "IT" does not find "Italian". Longer words can match
the start of a word, so "admin" finds "Administrator". A wanted
"internship" or "apprenticeship" also finds "Intern" or "Apprentice".
Job words that ads write as 1 word, 2 words or with "-" match in all
forms: "healthcare assistant" finds "Health Care Assistant", and
"coordinator" finds "Co-ordinator". The list is `_JOIN` in
`subscribers.py`. The words as typed count too, so "care assistant" still
finds "Home Care Assistant".

A title that shares words with the wanted job can be a different job:
"Kitchen Assistant" for "healthcare assistant" (when the hospital ad text
says "healthcare"), or "Auto Electrician" for "electrician", "Window
Cleaner" for "cleaner" and "Registered Veterinary Nurse" for "registered
nurse". So `JOB_FAMILIES` in `subscribers.py` lists about 45 kinds of job,
such as care, childcare, school support, kitchen, retail, IT and office
work, each as whole job phrases. When the title and the wanted job each
name a kind of job, and they share none, the ad is left out (`no match` in
the log). A word that is in no family never stops a match, so "Store
Assistant" still finds "retail assistant", and a bare "nurse" still finds
"Veterinary Nurse". School support (teaching assistant, learning support
assistant, HLTA, midday supervisor, cover supervisor, exam invigilator)
stops school ads such as "Teaching Assistant" for a "care assistant" whose
ad text says "pastoral care", or for an "admin assistant". Early years
school ads ("EYFS Teaching Assistant") are childcare too, so they stay for
nursery jobs. To add a kind of job, add a line to `JOB_FAMILIES` (this is
for matching job ads; the kinds of job for tips are in "Updating the tips").

"IT" and "HR" count only in capitals (or as "Human Resources"), because
"it" and "hrs" are in almost every ad text: before, "IT support" found any
"Support" title, and "HR assistant" any "Assistant" title. In a title,
"It", "Hr" and "ICT" count too ("1st Line It Technician", "ICT
Technician"), but not in an ad text, where a school ad names ICT as a
subject. The list is `CAPS_WORDS` in `subscribers.py`.

Words such as "jobs", "roles" and "vacancies" are taken out of the wanted
job, so "marketing jobs" and "jobs in marketing" both search for "marketing".
After "jobs in", a place is taken out: "admin jobs in Leeds" and "admin jobs
in Greater London" search for "admin". Words in lower case stay when they have
no place word (such as "local", "north" or "england") and share no word with
the person's place. "the" at the start and "sector", "industry", "field" or
"area" at the end are taken out. So "engineer roles in renewable energy"
searches for "engineer renewable energy", and "engineer jobs in the energy
sector" for "engineer energy". A plural after "in" is made singular, so "nurse
jobs in care homes" finds "Care Home". Words such as "physics", "business"
and "sales" stay as they are. "jobs in the energy sector" searches for
"energy".

These remove a job:

- The ad asks the job seeker to pay: a fee, a course, a kit or a deposit
  ("Our course costs £1,950", "a £45 uniform fee is taken from your first
  wage"). Or the pay is commission only, with no basic wage. A franchise
  fee also counts, because a franchise is a business to buy, not a job.
  Money that is part of the job ("collect course fees from students"), that
  the employer pays ("we pay your DBS fee") or honest self-employed rent (a
  barber's chair) does not count. A sum over £5,000 counts only when the
  ad sells it on credit or with a job promise ("finance available",
  "a guaranteed job interview with one of our partners"). The Disability
  Confident "guaranteed interview scheme" is not a job promise. The rule
  prefers to miss a bad ad than to remove a real one.
- The ad asks the job seeker to take payments into their own bank account
  and send them on ("receive payments from our clients into your own bank
  account and forward them"). This is a money mule scam.
- The job is abroad: every part of the board's place field is a foreign
  place ("Dubai", "Madrid, Spain"), or the title ends with one ("Maths
  Teacher - Earn £40k+ in Dubai"). UK places with a foreign name, such as
  "Bishop Auckland" and "Denmark Hill", stay. So does a title that also
  names the UK ("Remote (UK/Europe)"), or a place that the person asked
  for.
- The title has a word that the person asked to leave out (see "Words to
  leave out" below).
- The wanted job is not in the title or description.
- A senior title for someone who wants internship, entry level or junior.
- A supervisor, team leader or shift leader title for someone who wants
  internship or entry level.
- A graduate, trainee, apprentice, junior or internship title for someone
  who wants mid level or senior. "Graduate Recruitment Manager" hires
  graduates, so it stays.
- A "head of", director, chief, VP or principal title for someone who wants
  mid level.
- No internship word in the title for someone who wants an internship.
- A known salary under their lowest.
- A known job type that is wrong.
- A remote result that does not say remote.
- A remote result that needs days in an office ("Hybrid: 3 days a week in
  our Leeds office", "office based"), for someone who asked for remote
  only, or when the office is not in their place. "Fully remote" or
  "remote-first" in the ad keeps it, unless the ad also says plainly that
  the job needs the office: "on-site only, no remote working is possible",
  "remote working one day a week", "you must come to our London office
  every Tuesday". "You won't be required to come to the office" does not
  count. Also counted: "Hybrid - home-based", "a hybrid opportunity", "3
  days a week on site", "regular travel to our schools", "both remotely and
  on-site" and "a regular presence in school", but not after "no" or "not"
  ("no office days").
- An advert older than `max_days_old`, or with a closing date that has
  passed.
- An unpaid NHS post (a voluntary or honorary contract).
- An ad that only the employer's own staff can apply for: "Internal
  Applicants Only", "Internal Only" or "Internal Vacancy" in the title, or
  "internal applicants only" or "only open to existing staff" in the text.
  This is for all boards, because Adzuna also gets ads from NHS Jobs and
  other public boards. "Internal applications" and "internal staff" in a
  title need "only", because "Internal Applications Developer" and
  "Internal Staff Bank Coordinator" are real jobs.
- An NHS Jobs ad from further away than the travel distance. NHS Jobs gives
  some ads from further away (Harrogate, 13 miles from Leeds, for 10 miles),
  so postcodes.io checks each ad's postcode. An ad with no postcode that
  postcodes.io knows stays.

For the level rules:

- A word that the person asked for does not count, such as "head" in "head
  chef".
- "Head Office", "Lead Generation", "Senior Living", "Senior School" and
  "Junior School" are not ranks.
- For junior, "Senior Care Assistant" and "Senior Support Worker" are not
  senior posts.
- "Manager", "lead" and "architect" do not count when the title also says
  "graduate", "trainee", "apprentice", "junior" or "jr", or has "intern",
  "internship", "placement" or "apprenticeship" after it, as in "Product
  Manager Intern". "Manager - Apprenticeship Programme", "Lead
  Apprenticeship Coach", "Apprenticeship Manager" and "Placement Lead" run a
  scheme, so they stay senior.
- An NHS Jobs or Find an apprenticeship ad for an apprenticeship whose
  title does not say so gets "(apprenticeship)" after its title. So the
  level rules see it, and the person sees it too.

Salaries:

- Reed gives an hourly rate as it is, such as 12.21. An hourly rate (60 or
  less) counts as 37.5 hours a week for 52 weeks, so £12.21 an hour is
  £23,810 a year. The email shows "£12.21 an hour".
- A daily and a weekly rate look alike (£95 a day, £600 a week). So a rate
  from 61 to 4,999 does not remove an ad, and it does not show in the email.
- Adzuna guesses a salary for some ads that give none. I ignore a guessed
  salary: it does not show in the email, and it does not remove an ad.
- NHS Jobs and Teaching Vacancies give the pay as text. I use a figure only
  when it is clearly a year or an hour. NHS Jobs gives most bank and locum
  pay as pounds and pence with no unit ("£14.80", "£16.40 to £19.97"). I
  read that as an hourly rate when each figure is from £5 to £60 and the
  text has no other words. (Of 1,199 live NHS ads, 186 were like this, from
  £12.21 to £55.68.) A whole figure with no unit, such as "£17", stays
  unknown. I do not use a day, week, month or
  session rate, a full-time figure for a part-time job ("pro rata", "FTE"),
  or a figure with no unit that is less than £5,000. A Teaching Vacancies
  figure with "FTE" or "pro rata" still shows in the email ("£26,016 pro
  rata"), but it gives no points and the lowest salary filter does not use
  it. The same for a Teaching Vacancies figure whose unit is only in the
  feed's unit field ("£13.69" with the unit "HOUR" shows as "£13.69 an
  hour"). A part added with "plus £" or "+ £" is not part of the range:
  "£32.25 per hour plus £7.85 per hour holiday pay" is £32.25 an hour.
- Find an apprenticeship: I use only a set yearly wage. "Apprenticeship
  minimum wage" and "competitive salary" have no figure. With no set wage,
  the email says "apprentice minimum wage" or "National Minimum Wage" when
  the ad says so (no points, no filter); a "competitive salary" shows
  nothing.

Closing dates:

- Reed, NHS Jobs, Teaching Vacancies and Find an apprenticeship give a
  closing date. Adzuna does not.
- When the ad closes in 7 days or less, the email shows "closes in 3
  days, Thu 7 Jan", "closes tomorrow, Tue 5 Jan" or "closes today, Mon 4
  Jan", in bold. The date is there because people can read the email
  days later. Later dates do not show, so the email stays short.
- For today and tomorrow, the email also shows the time when the ad closes
  before the end of the day: "closes today, Mon 4 Jan, at 9am". Many
  Teaching Vacancies ads close at 9am or midday.
- Times are UK times. A time with no time zone from a job board is read
  as a UK time. A closing time of midnight is the start of that day,
  so the last day to apply is the day before. If the job board meant the
  end of the day, the email shows the date 1 day too early, never 1 day
  too late.
- An ad whose closing date or time has passed is left out. So is an ad
  that closes less than 3 hours after the run (`CLOSE_LEAD` in
  subscribers.py): an ad that closes at 9am is no use in an email that
  arrives at 7am and is read later. An ad that closes at midday stays.

Words to leave out (optional, "Leave out job ads with these words" on the
form):

- A person can type up to 5 words or phrases, with commas, such as "sales,
  agency, night shifts". Each one needs 2 to 30 characters, with a letter or
  a number. Capital letters do not matter.
- Only the job title counts. The description does not count, because ad
  text often says "no sales experience needed", "no nights" or "work with
  our senior developers", in ads that the person wants.
- Only whole words count, so "sales" does not leave out "Salesperson" or
  "Telesales". A space and "-" are the same.
- The last word can also be a plural: "agency" also leaves out "Agencies".
  A plural that they type also finds the singular, so "night shifts" leaves
  out "Night Shift" and "Night-Shift". As for wanted jobs, "sales",
  "business" and "physics" stay as they are.
- A word that is also in a job they want is ignored. For example, "sales"
  is ignored for someone who wants "sales assistant". If it was not ignored,
  most of their job ads would be left out.
- The job boards never get these words. The searches do not change, so
  people who search for the same thing still share one search.
- To change the words, the person sends the form again, as for any other
  setting.

### The quality: lines in the log

Just before the line that starts with `sent`, each run prints 7 lines that start with
`quality:`. They are counts for everyone together, never for one person.
Compare them from day to day: a big change shows where to look.

- `searches`: the different searches in this run. `shared`: searches
  already made earlier in the run, so they cost no API calls.
- `ads found`: every ad found, counted once for each person it was found
  for. Then the ads left after each step: `new` (has a link, not sent to
  that person before, not a second copy), `a fit`, `score 35+`
  (`min_score`) and `up to 12 an email` (`max_jobs_per_email`).
- `why not a fit`: how many ads each rule above removed. `no match`: the
  wanted job is not in the title or description. `level`, `salary` and
  `job type`: those rules. `not remote`: a remote result that does not say
  remote. `office days`: a remote result that needs days in an office.
  `asks for money`: an ad that asks the job seeker to pay, pays
  commission only, or is a money mule scam. `internal only`: an ad that
  only the employer's own staff can apply for. `abroad`: a job outside
  the UK. `left out`: an ad with a word in its title that the
  person asked to leave out.
- `emails sent`: the job emails, the ads in them, and their lowest, middle
  and highest score. A dry run says `to send (dry run)`.
- `people`: everyone active. `checked`: searched, and their ads picked.
  A person whose email did not send is still `checked`: see `failed` on
  the last line. `check failed`: no job board answered, or an error (the
  reason is on a line above). `not due`: not their day, or no job words. `not reached`:
  the run stopped first.
- `board errors`: answers from a job board that were not job ads, such as
  `reed 503 x4` (Reed was down 4 times) or `adzuna 401 x1` (Adzuna refused
  the key). `nhs slow x1`: NHS Jobs answered slowly 3 times in a row, so
  the run stopped it (`schools` is Teaching Vacancies, `postcodes` is
  postcodes.io). `none` on a normal day.
- `people with no job email for 14+ days`: people who confirmed 14 or
  more days ago and got no job email in the last 14 days, this run
  included. If it grows, their searches may be too narrow, or a rule
  removes too much. These people get no email at all, so they cannot
  know that their settings find nothing. To see who they are, run this
  in the Supabase SQL Editor:

  ```sql
  select email, prefs->>'wants' as wants, prefs->>'location' as place,
         prefs->>'radius' as miles, confirmed_at, last_sent_at
    from public.subscribers
   where status = 'active' and confirmed_at <= now() - interval '14 days'
     and (last_sent_at is null or last_sent_at <= now() - interval '14 days')
   order by last_sent_at nulls first;
  ```

If the counts go wrong, one line says `quality: no summary this time`. The
emails and the rest of the run are not affected.

---

## When a run fails

GitHub can email you when a run fails (a red cross in **Actions**). A
green run sends no email. Check this once: on GitHub, your picture,
**Settings**, **Notifications**. Under "System", then "Actions", select
"Email" and "Only notify for failed workflows", then **Save**.

For a scheduled run, GitHub emails the person who last changed the
`cron:` line, or who last turned the workflow on. To make sure that it
is you, turn it off and on once: in **Actions**, click **subscriber
emails**, then the `...` button, **Disable workflow**, and then **Enable
workflow**.

The last line of a red run says why. Open the run, then **Send subscriber
digests**.

| The log says | What happened | What to do |
|---|---|---|
| `Resend 401`, `Resend 403` or `Resend 422` | Resend refused the email. The text after the number says why | A key problem: make a new key in Resend and put it in the `RESEND_API_KEY` secret. Also put it in Vault (step 2, point 4), or the confirmation emails stop. A domain problem: check the domain in Resend and `email_from` in `config.json` |
| `the email service limit is reached` and `sent 0` | Resend's 100 a day was used first (confirmation emails count) | Nothing. The next run sends. If it happens often, lower `confirm_emails_per_day` |
| `Supabase GET subscribers -> 401` at the end | Wrong `SUPABASE_SERVICE_KEY` | Copy the **secret** key again into the secret |
| `SUPABASE_URL and SUPABASE_SERVICE_KEY must be set` | A secret is missing, or its name is not correct | Add it as in step 5. Type the name exactly as in the table there |
| `ConnectionError`, or `Supabase ... -> 5xx` | Supabase did not answer | Open the project in Supabase and check that it runs. If it happens once, the next run tries again |
| `the main job boards failed`, often with `Adzuna and Reed failed` above it | Both main boards failed, so the run stopped early | Read the `!` lines above. A `401` or `403` is a key problem. A `429` is the board's own limit: lower `max_calls_per_source` in `config.json`, but not below 50. "did not answer" or "answered slowly": nothing if it happens once |
| `Reed refused the key` or `Adzuna refused the key` | That key is wrong or ended | Check the key on the board's developer page |
| `no history saved` | Emails went, but Supabase did not save them, so the same ads go again | See the `42501` fix in step 7 |
| `no email sent` and `no job board answered` | Every board was down | Nothing if it happens once. If it repeats, check the keys |

These stay green, and the log says so: one person fails, the Resend limit
stops the run after some emails, the run reaches 22 minutes, one board is
down (`board errors`). The people not done go first on the next run. Look
at the `quality:` lines now and then to see these.

## Limits and things to watch

- **API limits.** Reed and Adzuna free keys have rate limits, and internbot
  uses the same keys. `max_calls_per_source` stops one run from using them
  all. The people checked longest ago go first, so if the limit stops a run,
  the people not checked go first the next time they are due. Each person costs at
  most 3 calls per source, or 6 with remote. Searches that other people
  already made in the same run cost nothing. If too few calls are left for
  all of a person's searches, that person is not checked with only some of
  them: they go first on the next run. The log says how many. The person
  checked longest ago is always checked, with the calls that are left, so
  nobody waits for ever. Adzuna's free limits are
  usually about 250 calls a day and 2,500 a month for each key, for
  internbot and this together. People are checked only on weekdays, apart
  from the first check of a new person. So most runs that make calls are on
  the 23 or fewer weekdays in a month. At 100 calls a run, that is about 2,300
  Adzuna calls a month, plus the first checks at weekends. Check the limits on your Adzuna and Reed
  developer pages. If you have many subscribers, set a lower
  `max_calls_per_source`, or ask Adzuna for a higher limit.
- **The other boards' limits.** Each run uses about 40 calls to read the
  Teaching Vacancies list (about 20 MB) and about 1 to 2 minutes, but only
  when someone is checked. NHS Jobs gets 1 call for each search and Find an
  apprenticeship 1 to 3 calls for each place. postcodes.io gets 1 call for
  each place and 1 call for each 100 new job postcodes. None of them states
  a limit. `max_calls_per_source` caps each of them (postcodes.io: 5 times
  it). If postcodes.io stops, the run cannot find new places. Then a
  person whose place is new in the run gets only Reed and Adzuna job ads.
- **If Reed and Adzuna stop.** When both have used `max_calls_per_source`,
  the run stops, as before, so the people not checked go first on the next
  run. It does not go on with only NHS and school jobs. With no Reed or
  Adzuna key, NHS Jobs takes their place. If both stop because of an error
  (no answer, a refused key, their limit), the last line says `the main job
  boards failed` and the run is red.
- **If a board is slow.** An answer that takes 15 seconds or more is slow.
  After 3 slow answers in a row, the run does not ask that board again, and
  the log says `answered slowly 3 times in a row`. A main board that is the
  last one left stays on, so a slow board alone does not make the run red.
  But if the other main board then stops because of an error, the run is
  red (`the main job boards failed`). The run still uses the answers that
  the slow board gave before it stopped. A stopped board counts as a board
  that used all its calls: the `API calls` count in the `sent ...` line shows
  the cap, not the calls that it made.
  The Teaching Vacancies list stops after 4 minutes (on a normal day it takes
  1 to 2), and the run uses the newest school ads that it read. The log then
  says `Teaching Vacancies: ... pages took 4 minutes`. Nothing to do if it
  happens once. If you see these lines on most days, the limits may be too
  low for that board: they are `SLOW_CALL` and `SCHOOL_LIST_SECONDS` in
  `subscribers.py`.
- **Credits.** Adzuna's terms ask for a credit on each Adzuna job ad. Each
  Adzuna job ad in a job email shows "Jobs by Adzuna", with a link to
  Adzuna. Do not remove it. NHS Jobs, Teaching Vacancies and Find an
  apprenticeship ads show the board's name in the same place.
- **Open Government Licence.** Teaching Vacancies lets anyone reuse its job
  ads under the Open Government Licence v3.0. The licence asks for a credit,
  so an email with a Teaching Vacancies or Find an apprenticeship ad has the
  line "Some job ads in this email contain public sector information
  licensed under the Open Government Licence v3.0." Its terms also say that
  you must never charge a fee or commission for contacting, interviewing or
  hiring the people who apply. Low Noise does not. Do not remove the line.
- **Resend free plan:** 100 emails a day, for job emails and confirmation
  emails together. All runs in 20 hours send at most `max_emails_per_run` (50)
  job emails together, so 50 stay for confirmation emails (`confirm_emails_per_day` in the
  database, also 50). Keep the two at 100 or less together. The people not
  emailed go first on the next run, so on a busy Monday some people get
  their job email on Tuesday. When Resend says the limit is reached, the run
  also stops sending. If
  Resend does not answer 2 times, the run also stops: the same thing happens.
- **Failures are tried again.** If a send fails, or no job board answers,
  that person is not marked as checked, so the next run tries them again.
  If one board does not answer, or refuses (for example at its limit), the
  run does not ask it again and uses the other boards for everyone else.
  A board that answers with an error (such as 503) is asked again for the
  next search. For Reed and Adzuna, the `board errors` line counts both.
  For the other boards it counts only some errors, so read the `!` lines too.
- **GitHub stops idle schedules.** In a public repo, GitHub turns off
  scheduled workflows after 60 days with no activity in the repo. This
  workflow does not commit, and internbot commits only when it finds a new
  job. Push a commit to `main` before 60 days pass. If a workflow stops, go
  to **Actions**, select the workflow and turn it on again (GitHub shows a
  button for this at the top of the workflow page).
- **Supabase free plan** pauses a project after a week with no activity. The
  daily run uses it, so this does not happen while the workflow runs. If the
  workflow stops, Supabase pauses a week later. Then the sign-up page and the
  confirmation links stop working. Supabase sends you an email before it
  pauses. To fix it, open the project in Supabase and click **Resume
  project**. Your data is kept, but do it soon: Supabase keeps a paused free
  project for a limited time only. Then turn the GitHub workflow on again.
- **Spam protection.** The form has a hidden field for bots. One address gets
  at most 1 confirmation email every 10 minutes and 3 in 24 hours (the
  count starts again after 24 hours with no confirmation email). Before the
  person presses Confirm, confirm.html shows the settings that the link
  applies (`confirm_preview()`, read only), so a person can see when someone
  else sent the form with their address. The whole
  site sends at most 20 confirmation emails an hour and 50 a day. Change the
  caps with `confirm_emails_per_hour` and `confirm_emails_per_day` in
  `private.settings`: in a new SQL query, run
  `update private.settings set value = '50' where key = 'confirm_emails_per_day';`
  with your number in place of `50`. Keep the daily cap well under your Resend quota, so the
  job emails still go out. During a flood of fake sign-ups, real people see
  "I have too many sign-ups at the moment" until the cap clears.
- **One bad row does not stop the run.** If one person's check fails, the log
  shows the error and the run goes on to the next person.

## The legal part (UK)

You collect personal data, so:

- **Privacy notice:** `docs/privacy.html` is done. Add your contact email in
  `docs/config.js` before you take sign-ups. The privacy page tells people
  with no job email to contact you, so they can ask you to delete their
  details. Use an address that you read, such as your Gmail address. Step 2
  sets up your domain only to send email, so an address at that domain gets
  no email unless you set up email forwarding at your registrar.
- **Consent:** the sentence next to the button says what people get, and the confirmation email (double opt-in) proves they asked for it.
- **Unsubscribe in every email:** done, and it deletes the data.
- **Data that leaves the UK:** the privacy page says which safeguards Resend
  and GitHub use (checked in December 2026: Resend is certified under the
  UK–US data bridge; GitHub uses standard contract clauses). Check these
  again once a year, and if you add another service. This guide is not
  legal advice.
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
| `docs/tips.json` | The tips: each has its provider's page, the cost, who can use it, the nations, and the date of the check. See "Updating the tips" |
| `docs/tips.html` | The tips page. Make it again with `python subscribers.py --tips-page docs/tips.html` |
| `docs/style.css` | The theme: neutral text on a dark grey with a faint green tint. Green is only for links, buttons and the brand mark. All colours are at the top |
| `docs/fonts/` | Source Sans 3 and JetBrains Mono, hosted here |
| `docs/config.js` | Public settings for the pages |
| `docs/app.js` | Shared page code: fills in the settings and calls the database |
| `docs/sign-up.js`, `docs/confirm.js`, `docs/unsubscribe.js` | The code of each page. Put page code in files like these: the pages' Content-Security-Policy blocks a `<script>` with code inside it, a `<style>` and a `style=""` attribute, with no message on the page (only in the browser console) |
| `docs/noscript.css` | Hides the form and the buttons when JavaScript is off |
| `docs/favicon.svg` | The icon in the browser tab |
| `supabase/schema.sql` | Database tables and functions. Run it again after an update. It keeps your data |
| `subscribers.py` | The daily emails |
| `.github/workflows/subscribers.yml` | Runs `subscribers.py` every morning |

## Updating the tips

Each tip in `docs/tips.json` goes out only while its `checked` date is less
than 6 months old (183 days), and never after its `ends` date. A tip that
fails a check is left out, and the run log shows `tip ... left out` with the
reason. So an old offer is never sent, but the tips stop when nobody checks
them. Every 3 months or so:

1. Open each tip's page. If the offer still exists and the cost and the
   "who" line are still true, change `checked` to today's date
   (`YYYY-MM-DD`) and `check` to `opened`. If not, correct the tip or
   delete it.
2. To add a tip, copy one and change every field. Use the provider's own
   page, never a referral or paid link. `fields` are the kinds of job
   (`cloud`, `cyber`, `it_support`, `software`, `data`, `healthcare`,
   `social_care`, `teaching`, `public_sector`, `finance`, `admin`,
   `trades_construction`, `engineering`, `hospitality_retail`,
   `marketing_creative`, `hr`, `law`, `science`, `driving`), `students`, or
   `all`.
   `nations` is `uk`, or any of `england`, `scotland`, `wales` and
   `northern ireland`; if it is not `uk`, name the nations in `who`.
   `situations` (optional) limits the tip to people who chose `student`,
   `graduate`, `working`, `between`, `career_change` or `other` ("Prefer
   not to say" is `other`). `levels` (optional) limits it to people who
   chose one of these levels: `any`, `intern`, `entry`, `junior`, `mid`,
   `senior` (the apprenticeships do not go to people who want mid or senior
   jobs). `"only_for_teachers": true` (optional) sends it only to people
   who want a teacher or lecturer job, not a teaching assistant.
   `"only_for_doctors_dentists": true` (optional) sends it only to people
   who want a doctor or dentist job, not a nurse or a GP receptionist (the
   NHS Bursary is for medical and dental students).
   `"only_for_teachers_leaders": true` (optional) sends it only to teachers
   and to leaders of a school, a nursery or a childminding setting.
   `"not_for_lsf_excluded_courses"`, `"not_for_primary_teachers"`,
   `"not_for_secondary_teachers"` and `"not_for_lecturers"` (optional,
   `true`) stop it for those wanted jobs: a person with one of those jobs
   gets the tip only for another wanted job of the tip's kind. The rules are
   `ONLY_FOR` and `NOT_FOR` in `subscribers.py`. `ends` is
   `YYYY-MM-DD` (the tip goes out until that day) or `no end date shown`.
   `check` is `opened`, `opened (official source files)` or `search` (only
   a note for you: the code does not read it). Every other field must be
   filled, and `url` must start with `https://`. Keep `what` to 1 or 2
   short sentences (25 words at most) and the title to 6 words, with no "!".
   To add a kind of job for tips, add its words to `FIELD_WORDS` and its
   name to `FIELD_NAME` in `subscribers.py`. Without a name, the email
   says "A tip for any job" and the tips page has no group for it.
3. Run `python subscribers.py --tips-page docs/tips.html` and
   `python subscribers.py --preview docs/sample-email.html` (see
   "Commands"). Then, on the repo's GitHub page, open the `docs` folder,
   click **Add file**, then **Upload files**. Drag in `tips.json`,
   `tips.html` and `sample-email.html`, and click **Commit changes**.

## Commands

First, once: install Python 3 from python.org. On Windows, tick the box
that adds Python to PATH on the first screen of the installer. On a Mac or
Linux, type `python3` where this guide says `python`. On the repo's GitHub
page, click **Code**, then **Download ZIP**, and unzip it. Open a terminal
in that folder:
- Windows: open the folder in File Explorer, click the address bar, type
  `powershell` and press Enter.
- Mac: open Terminal, type `cd` and a space, drag the folder into the
  window, then press Enter.

Then run `python -m pip install -r requirements.txt`. Set each key in
the same terminal window: `export SUPABASE_URL="https://..."` on a Mac or
Linux, or `$env:SUPABASE_URL="https://..."` in Windows PowerShell. When you
close the window, the keys are gone. Do not save them in a file.

The preview needs no keys. A dry run needs `SUPABASE_URL` and
`SUPABASE_SERVICE_KEY`. Copy them from Supabase again (step 1, point 3):
GitHub does not show a saved secret again. For the same results as the
daily run, also set `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` and `REED_API_KEY`
(from your Adzuna and Reed developer accounts), and `APPRENTICESHIP_API_KEY`
if you use it. Without them, the dry run searches fewer job boards. On your
computer, the dry run also shows the top 5 job titles for each person.

A real run also needs `RESEND_API_KEY`. If you did not keep it, make a new
key in Resend (step 2, point 3). Without it, the email goes through Gmail
if `SMTP_USER` and `SMTP_PASS` are set, so it does not test Resend. Then
the sender is `SMTP_USER`, not `email_from`, and the server is
`SMTP_HOST` and `SMTP_PORT` (if you do not set them: `smtp.gmail.com` and
`587`). If `SMTP_USER` and `SMTP_PASS` are not set, the send fails.

```bash
python subscribers.py --preview email.html   # sample email, no keys needed
```

```bash
python subscribers.py --dry-run              # real search for everyone, sends nothing
```

```bash
python subscribers.py --only you@example.com --force --dry-run   # just you, any day, sends nothing
```

A run without `--dry-run` sends real email and saves the jobs as sent. It
also deletes unconfirmed sign-ups older than 7 days, unconfirmed new settings
older than 7 days (the earlier settings stay), and history older than 90
days.

```bash
python subscribers.py --only you@example.com --force   # just you, any day, sends a REAL email
```
