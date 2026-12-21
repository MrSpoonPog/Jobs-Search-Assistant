#!/usr/bin/env python3
"""
Subscriber digests - sends each person who signed up on the website their own
job email, based on what they told us.

Separate from fetch.py on purpose. fetch.py is your personal London internship
bot and stays as it is. This script reuses its helpers but has its own simple
scoring, because subscribers want all kinds of jobs, not CS internships.

Data lives in Supabase (never in this public repo). Jobs come from the Reed and
Adzuna APIs. Emails go out through Resend, or SMTP as a fallback.

Usage:
    python subscribers.py                  # normal daily run
    python subscribers.py --dry-run        # search and print, send and save nothing
    python subscribers.py --only a@b.com   # just one subscriber (testing)
    python subscribers.py --preview out.html   # write a sample email, no keys needed

Environment:
    SUPABASE_URL, SUPABASE_SERVICE_KEY     required (service_role / secret key)
    RESEND_API_KEY                         recommended (else SMTP_* is used)
    ADZUNA_APP_ID, ADZUNA_APP_KEY, REED_API_KEY

See SUBSCRIBERS.md for setup.
"""

import argparse
import json
import os
import re
import smtplib
import sys
import time
from datetime import timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from urllib.parse import quote

import requests

import fetch as base
from fetch import NOW, TIMEOUT, UA, clean, norm, parse_date

DEFAULTS = {
    "brand_name": "Job Search Assistant",
    "site_url": "https://mrspoonpog.github.io/Jobs-Search-Assistant",
    "email_from": "Job Search Assistant <jobs@YOUR-DOMAIN.co.uk>",
    "coffee_url": "",
    "monthly_url": "",
    "max_jobs_per_email": 12,
    "min_score": 35,
    "max_days_old": 14,
    "max_calls_per_source": 120,
}

LEVEL_WORDS = {
    "intern": ["intern", "internship", "placement", "industrial placement",
               "year in industry", "work experience", "summer analyst"],
    "entry": ["graduate", "grad", "entry level", "entry-level", "trainee",
              "apprentice", "apprenticeship", "junior", "assistant", "associate"],
    "junior": ["junior", "jr", "graduate", "entry level", "trainee", "associate",
               "assistant"],
    "mid": ["mid", "mid-level", "intermediate", "ii", "experienced"],
    "senior": ["senior", "snr", "sr", "lead", "principal", "staff", "head of",
               "manager"],
}
SENIOR = ["senior", "snr", "sr", "lead", "principal", "staff", "head of", "head",
          "director", "chief", "vp", "vice president", "manager", "architect"]

# Which weekdays each frequency goes out on (Monday = 0).
SEND_DAYS = {"daily": {0, 1, 2, 3, 4}, "twice_weekly": {0, 3}, "weekly": {0}}


# ----------------------------------------------------------------------------
# settings
# ----------------------------------------------------------------------------

def settings():
    cfg = base.load_json(base.CONFIG_PATH, {}) or {}
    return {**DEFAULTS, **{k: v for k, v in cfg.get("subscribers", {}).items()
                           if not k.startswith("_")}}


# ----------------------------------------------------------------------------
# Supabase (PostgREST) - service key, server side only
# ----------------------------------------------------------------------------

class DB:
    def __init__(self, url, key):
        self.url = url.rstrip("/") + "/rest/v1"
        self.h = {"apikey": key, "Content-Type": "application/json"}
        # Old service_role keys are JWTs and also go in Authorization.
        # New "sb_secret_" keys go in apikey only.
        if key.startswith("eyJ"):
            self.h["Authorization"] = f"Bearer {key}"

    def _req(self, method, path, **kw):
        r = requests.request(method, f"{self.url}/{path}", headers={**self.h, **kw.pop("headers", {})},
                             timeout=TIMEOUT, **kw)
        if r.status_code >= 300:
            raise RuntimeError(f"Supabase {method} {path.split('?')[0]} -> {r.status_code}: {r.text[:200]}")
        return r.json() if r.text else None

    def active_subscribers(self):
        return self._req("GET", "subscribers?status=eq.active"
                                "&select=id,email,prefs,manage_token,last_sent_at,confirmed_at"
                                "&order=last_sent_at.asc.nullsfirst")

    def sent_keys(self, sub_id):
        rows = self._req("GET", f"sent_jobs?subscriber_id=eq.{sub_id}&select=job_key")
        return {r["job_key"] for r in rows}

    def record_sent(self, sub_id, keys):
        if keys:
            self._req("POST", "sent_jobs",
                      headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
                      data=json.dumps([{"subscriber_id": sub_id, "job_key": k} for k in keys]))
        self._req("PATCH", f"subscribers?id=eq.{sub_id}",
                  headers={"Prefer": "return=minimal"},
                  data=json.dumps({"last_sent_at": NOW.isoformat()}))

    def cleanup(self):
        """Delete never-confirmed sign-ups after 7 days and old history after 90."""
        week = quote((NOW - timedelta(days=7)).isoformat())
        months = quote((NOW - timedelta(days=90)).isoformat())
        self._req("DELETE", f"subscribers?status=eq.pending&confirm_sent_at=lt.{week}",
                  headers={"Prefer": "return=minimal"})
        self._req("DELETE", f"sent_jobs?sent_at=lt.{months}",
                  headers={"Prefer": "return=minimal"})


# ----------------------------------------------------------------------------
# preferences - never trust what came in from the public form
# ----------------------------------------------------------------------------

def clean_prefs(p):
    p = p if isinstance(p, dict) else {}

    def text(key, limit):
        return re.sub(r"\s+", " ", str(p.get(key) or "")).strip()[:limit]

    def pick(key, allowed, default):
        v = str(p.get(key) or "")
        return v if v in allowed else default

    wants = [w.strip() for w in re.split(r"[,;/\n]| or ", text("wants", 200)) if len(w.strip()) > 1][:3]
    skills = [s.strip() for s in re.split(r"[,;\n]", text("skills", 200)) if len(s.strip()) > 1][:10]
    try:
        radius = max(1, min(int(p.get("radius") or 10), 50))
    except (TypeError, ValueError):
        radius = 10
    try:
        salary = int(p.get("min_salary") or 0)
        salary = salary if 0 < salary < 500_000 else None
    except (TypeError, ValueError):
        salary = None
    types = [t for t in (p.get("job_types") or []) if t in
             ("full_time", "part_time", "permanent", "contract", "temp")]

    return {
        "first_name": text("first_name", 40),
        "situation": pick("situation", {"student", "graduate", "working", "between",
                                        "career_change", "other"}, "other"),
        "level": pick("level", set(LEVEL_WORDS) | {"any"}, "any"),
        "wants": wants,
        "skills": skills,
        "job_types": types,
        "min_salary": salary,
        "location": text("location", 60),
        "radius": radius,
        "remote": bool(p.get("remote")),
        "frequency": pick("frequency", set(SEND_DAYS), "twice_weekly"),
    }


def is_due(sub, prefs):
    last = parse_date(sub.get("last_sent_at"))
    if last is None:
        return True                      # first email goes out at the next run
    if NOW - last < timedelta(hours=20):
        return False                     # stops doubles if the run is repeated
    return NOW.weekday() in SEND_DAYS[prefs["frequency"]]


# ----------------------------------------------------------------------------
# job search - one cached call per unique (phrase, place) across everyone
# ----------------------------------------------------------------------------

class Searcher:
    def __init__(self, limit, max_days):
        self.cache = {}
        self.calls = {"adzuna": 0, "reed": 0}
        self.limit = limit
        self.max_days = max_days
        self.adzuna = (os.getenv("ADZUNA_APP_ID"), os.getenv("ADZUNA_APP_KEY"))
        self.reed = os.getenv("REED_API_KEY")

    def out_of_budget(self):
        return all(n >= self.limit for n in self.calls.values())

    def search(self, phrase, where, radius, remote=False):
        key = (norm(phrase), norm(where), radius, remote)
        if key not in self.cache:
            self.cache[key] = self._adzuna(phrase, where, radius, remote) + \
                              self._reed(phrase, where, radius, remote)
        return self.cache[key]

    def _adzuna(self, phrase, where, radius, remote):
        app_id, app_key = self.adzuna
        if not (app_id and app_key) or self.calls["adzuna"] >= self.limit:
            return []
        params = {"app_id": app_id, "app_key": app_key, "results_per_page": 50,
                  "what": f"{phrase} remote" if remote else phrase,
                  "max_days_old": self.max_days, "sort_by": "date",
                  "content-type": "application/json"}
        if where and not remote:
            # Adzuna takes kilometres, Reed takes miles.
            params.update({"where": where, "distance": round(radius * 1.609)})
        self.calls["adzuna"] += 1
        r = base.get("https://api.adzuna.com/v1/api/jobs/gb/search/1", params=params)
        time.sleep(1)
        if not r or r.status_code != 200:
            return []
        out = []
        for j in r.json().get("results", []):
            job = base.mk(j.get("title"), (j.get("company") or {}).get("display_name", "Unknown"),
                          j.get("redirect_url", ""), (j.get("location") or {}).get("display_name", ""),
                          parse_date(j.get("created")), "adzuna", None, j.get("description", ""))
            job["salary_min"] = j.get("salary_min")
            job["salary_max"] = j.get("salary_max")
            job["types"] = {j.get("contract_time"), j.get("contract_type")} - {None}
            job["remote"] = remote
            out.append(job)
        return out

    def _reed(self, phrase, where, radius, remote):
        if not self.reed or self.calls["reed"] >= self.limit:
            return []
        params = {"keywords": f"{phrase} remote" if remote else phrase, "resultsToTake": 100}
        if where and not remote:
            params.update({"locationName": where, "distanceFromLocation": radius})
        self.calls["reed"] += 1
        try:
            r = requests.get("https://www.reed.co.uk/api/1.0/search", auth=(self.reed, ""),
                             headers=UA, timeout=TIMEOUT, params=params)
        except requests.RequestException:
            return []
        time.sleep(1)
        if r.status_code != 200:
            return []
        out = []
        for j in r.json().get("results", []):
            # Reed dates are dd/mm/yyyy - parse_date would read them wrongly.
            posted = None
            if m := re.match(r"(\d{2})/(\d{2})/(\d{4})", str(j.get("date") or "")):
                posted = parse_date(f"{m[3]}-{m[2]}-{m[1]}")
            job = base.mk(j.get("jobTitle"), j.get("employerName", "Unknown"), j.get("jobUrl", ""),
                          j.get("locationName", ""), posted, "reed", None,
                          j.get("jobDescription", ""))
            job["salary_min"] = j.get("minimumSalary")
            job["salary_max"] = j.get("maximumSalary")
            job["types"] = set()
            job["remote"] = remote
            out.append(job)
        return out


def jobs_for(prefs, searcher):
    found = []
    for phrase in prefs["wants"]:
        found += searcher.search(phrase, prefs["location"], prefs["radius"])
        if prefs["remote"]:
            found += searcher.search(phrase, "", 0, remote=True)
    return found


# ----------------------------------------------------------------------------
# scoring - simple and readable on purpose
# ----------------------------------------------------------------------------

def _words(text):
    return [w for w in re.findall(r"[a-z0-9+#]+", norm(text)) if len(w) > 1]


def score(job, prefs):
    """Return (points, reasons) or (None, None) if the job is not a fit."""
    title = norm(job["title"])
    desc = norm(job["desc"])
    why, pts = [], 0

    # 1. Title fit - the big one.
    best = 0
    for phrase in prefs["wants"]:
        words = _words(phrase)
        if not words:
            continue
        in_title = sum(1 for w in words if re.search(rf"(?<!\w){re.escape(w)}", title))
        share = in_title / len(words)
        if share == 1:
            best = max(best, 45)
        elif share >= 0.5:
            best = max(best, 28)
        elif all(re.search(rf"(?<!\w){re.escape(w)}", desc) for w in words):
            best = max(best, 12)
    if not best:
        return None, None
    pts += best
    why.append({45: "title match", 28: "close title match", 12: "mentioned in the description"}[best])

    # 2. Level fit.
    level = prefs["level"]
    senior_title = base.word_hit(SENIOR, title)
    if level in ("intern", "entry", "junior") and senior_title:
        return None, None
    if level == "intern" and not base.word_hit(LEVEL_WORDS["intern"], title):
        return None, None
    if level != "any" and base.word_hit(LEVEL_WORDS[level], title):
        pts += 18
        why.append({"intern": "internship", "entry": "entry level", "junior": "junior",
                    "mid": "mid level", "senior": "senior"}[level])
    elif level == "any" and prefs["situation"] in ("student", "graduate") and senior_title:
        pts -= 15
    else:
        pts += 6

    # 3. Salary.
    smin, smax = job.get("salary_min"), job.get("salary_max")
    top = smax or smin
    if prefs["min_salary"] and top:
        # very low numbers are hourly or daily rates - do not compare them
        if top >= 5000 and top < prefs["min_salary"]:
            return None, None
        if top >= prefs["min_salary"]:
            pts += 8
    if smin and smin >= 5000:
        why.append(f"£{int(smin):,}" + (f"-£{int(smax):,}" if smax and smax > smin else ""))

    # 4. Job type, where the board tells us.
    want = set(prefs["job_types"])
    have = job.get("types") or set()
    if want and have:
        if not (want & have):
            return None, None
        pts += 5

    # 5. Freshness. Early applications get read.
    posted = parse_date(job.get("posted"))
    if posted:
        age = (NOW - posted).days
        if age <= 2:
            pts += 20
            why.append("new")
        elif age <= 7:
            pts += 12
        elif age <= 14:
            pts += 5

    # 6. Skills mentioned in the advert.
    hits = [s for s in prefs["skills"] if base.word_hit([s], f"{title} {desc}")]
    if hits:
        pts += min(4 * len(hits), 12)
        why.append("mentions " + ", ".join(hits[:2]))

    # 7. Where.
    if job.get("remote"):
        if not re.search(r"remote|home based|work from home|wfh", f"{title} {desc} {norm(job['location'])}"):
            return None, None
        why.append("remote")
        pts += 6
    else:
        pts += 10

    return max(0, min(pts, 100)), why


def same_role_key(job):
    """Adzuna and Reed often list the same advert - match on title + company."""
    return re.sub(r"[^a-z0-9]", "", norm(job["title"] + job["company"]))


def pick_jobs(found, prefs, already, limit, min_score):
    ranked, seen = [], set()
    for job in found:
        if not job.get("url"):
            continue
        key = base.job_key(job)
        dup = same_role_key(job)
        if key in already or dup in already or dup in seen:
            continue
        pts, why = score(job, prefs)
        if pts is None or pts < min_score:
            continue
        seen.add(dup)
        ranked.append({**job, "score": pts, "why": why, "key": key, "dup": dup})
    ranked.sort(key=lambda j: (j["score"], j.get("posted") or ""), reverse=True)
    return ranked[:limit]


# ----------------------------------------------------------------------------
# email
# ----------------------------------------------------------------------------

# Teal Slate colours, exactly as in docs/style.css
C = {"bg": "#1a2023", "card": "#222b2f", "hover": "#30393d", "line": "#3c4144",
     "text": "#ebe5d1", "muted": "#95a2a4", "accent": "#2ccab7", "head": "#8fc8be"}
F = "'Source Sans 3','Segoe UI',Arial,sans-serif"
M = "'JetBrains Mono',ui-monospace,Menlo,Consolas,monospace"


def render(jobs, prefs, manage_url, st):
    hi = f"Hey {escape(prefs['first_name'])}" if prefs["first_name"] else "Hey"
    what = escape(", ".join(prefs["wants"]))
    where = escape(prefs["location"] or "anywhere in the UK")
    if prefs["remote"]:
        where += " + remote"
    site = escape(st["site_url"].rstrip("/"), quote=True)

    rows = []
    for j in jobs:
        posted = parse_date(j.get("posted"))
        age = ("today" if (NOW - posted).days == 0 else f"{(NOW - posted).days}d ago") if posted else ""
        meta = " · ".join(escape(x) for x in (j["company"], j["location"], age) if x)
        chips = "".join(
            f'<span style="display:inline-block;margin:0 6px 6px 0;padding:3px 10px;border-radius:8px;'
            f'background:{C["hover"]};color:{C["head"]};font:12.5px {M}">{escape(w)}</span>'
            for w in j["why"][:4])
        url = escape(j["url"], quote=True)
        rows.append(f"""
<tr><td style="padding:18px 0;border-bottom:1px solid {C['line']}">
  <a href="{url}" style="font:900 21px/1.3 {F};color:{C['head']};text-decoration:none">{escape(j['title'])}</a>
  <div style="font:17px/1.5 {F};color:{C['text']};margin:4px 0 10px">{meta}</div>
  <div>{chips}</div>
  <a href="{url}" style="display:inline-block;margin-top:6px;padding:9px 18px;border-radius:8px;
     background:{C['accent']};color:{C['bg']};font:700 14px {M};text-decoration:none">View job</a>
</td></tr>""")

    support = ""
    links = [(st["coffee_url"], "Buy me a coffee"), (st["monthly_url"], "£1 a month")]
    links = [(escape(u, quote=True), t) for u, t in links if u]
    if links:
        btns = " ".join(
            f'<a href="{u}" style="display:inline-block;margin:10px 6px 0 0;padding:8px 16px;border-radius:8px;'
            f'border:1px solid {C["line"]};color:{C["accent"]};font:700 14px {M};text-decoration:none">{t}</a>'
            for u, t in links)
        support = f"""
  <div style="margin-top:24px;padding:18px;border:1px solid {C['line']};border-radius:8px;font:17px/1.5 {F};color:{C['text']}">
    One person runs this for free. If it helps you, a coffee keeps it going. It is optional.
    <div>{btns}</div>
  </div>"""

    n = len(jobs)
    return f"""<!doctype html>
<html><head><meta name="color-scheme" content="dark light"><meta name="supported-color-schemes" content="dark light"></head>
<body style="margin:0;padding:0;background:{C['bg']}">
<div style="padding:28px 14px;background:{C['bg']}">
<div style="max-width:600px;margin:0 auto;background:{C['card']};border:1px solid {C['line']};border-radius:8px;padding:30px 26px">
  <div style="font:700 12.5px {M};letter-spacing:.08em;text-transform:uppercase;color:{C['muted']}">{escape(st['brand_name'])}</div>
  <div style="font:900 28px/1.2 {F};color:{C['head']};margin:12px 0 6px">{hi}, {n} job{'s' if n != 1 else ''} for you</div>
  <div style="font:14px/1.5 {M};color:{C['muted']}">{what} · {where}</div>
  <table role="presentation" style="width:100%;border-collapse:collapse;margin-top:8px">{''.join(rows)}</table>
  <div style="font:17px/1.5 {F};color:{C['muted']};margin-top:18px">
    Best fits first. Apply early, because many employers read applications as they arrive.
  </div>{support}
</div>
<div style="max-width:600px;margin:18px auto 0;font:12.5px/1.6 {M};color:{C['muted']};text-align:center">
  You get this because you signed up at <a href="{site}/" style="color:{C['muted']}">{escape(st['brand_name'])}</a>.<br>
  <a href="{site}/" style="color:{C['muted']}">Change what you get</a> ·
  <a href="{escape(manage_url, quote=True)}" style="color:{C['muted']}">Unsubscribe and delete my details</a>
</div>
</div>
</body></html>"""


def render_text(jobs, prefs, manage_url):
    lines = [f"{len(jobs)} jobs for you: {', '.join(prefs['wants'])}", ""]
    for j in jobs:
        lines += [j["title"], f"  {j['company']} - {j['location']}", f"  {j['url']}", ""]
    lines += ["Unsubscribe and delete my details: " + manage_url]
    return "\n".join(lines)


def send(to, subject, html, text, manage_url, st):
    headers = {"List-Unsubscribe": f"<{manage_url}>"}
    key = os.getenv("RESEND_API_KEY")
    if key:
        r = requests.post("https://api.resend.com/emails", timeout=TIMEOUT,
                          headers={"Authorization": f"Bearer {key}"},
                          json={"from": st["email_from"], "to": [to], "subject": subject,
                                "html": html, "text": text, "headers": headers})
        if r.status_code >= 300:
            raise RuntimeError(f"Resend {r.status_code}: {r.text[:200]}")
        return

    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    if not (user and pw):
        raise RuntimeError("no RESEND_API_KEY and no SMTP_USER / SMTP_PASS")
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg["List-Unsubscribe"] = headers["List-Unsubscribe"]
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP(os.getenv("SMTP_HOST", "smtp.gmail.com"), int(os.getenv("SMTP_PORT", 587))) as s:
        s.starttls()
        s.login(user, pw)
        s.send_message(msg)


# ----------------------------------------------------------------------------
# preview - a sample email with made-up jobs, for checking the design
# ----------------------------------------------------------------------------

def preview(path, st):
    prefs = clean_prefs({"first_name": "Sam", "wants": "data analyst, junior developer",
                         "location": "Manchester", "radius": 10, "remote": True,
                         "skills": "Excel, SQL, Python", "level": "junior",
                         "frequency": "twice_weekly"})
    day = timedelta(days=1)
    jobs = [
        {"title": "Junior Data Analyst", "company": "Northern Rail Analytics", "location": "Manchester",
         "posted": (NOW - day * 0).isoformat(), "url": "https://example.com/1",
         "why": ["title match", "junior", "£26,000-£30,000", "new"]},
        {"title": "Graduate Developer (Python)", "company": "Brightside Software", "location": "Salford",
         "posted": (NOW - day * 2).isoformat(), "url": "https://example.com/2",
         "why": ["close title match", "mentions Python, SQL", "new"]},
        {"title": "Data Analyst - Remote", "company": "Kindred Health", "location": "UK (remote)",
         "posted": (NOW - day * 5).isoformat(), "url": "https://example.com/3",
         "why": ["title match", "remote", "£28,000"]},
    ]
    st = {**st, "coffee_url": st["coffee_url"] or "https://ko-fi.com/",
          "monthly_url": st["monthly_url"] or "https://ko-fi.com/"}
    html = render(jobs, prefs, st["site_url"].rstrip("/") + "/unsubscribe.html?token=preview", st)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {path}")


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="search and print, send nothing")
    ap.add_argument("--only", help="run for this one email address")
    ap.add_argument("--force", action="store_true", help="ignore the send days (testing)")
    ap.add_argument("--preview", metavar="FILE", help="write a sample email and stop")
    args = ap.parse_args()

    st = settings()
    if args.preview:
        preview(args.preview, st)
        return

    url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY")
    if not (url and key):
        sys.exit("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set")
    db = DB(url, key)

    print(f"Run: {NOW:%Y-%m-%d %H:%M} UTC  subscribers{' (dry run)' if args.dry_run else ''}")
    if not args.dry_run:
        db.cleanup()

    subs = db.active_subscribers()
    if args.only:
        subs = [s for s in subs if s["email"] == args.only.lower().strip()]
    print(f"  {len(subs)} active subscribers")

    searcher = Searcher(int(st["max_calls_per_source"]), int(st["max_days_old"]))
    sent = skipped = failed = 0

    for sub in subs:
        prefs = clean_prefs(sub.get("prefs"))
        who = sub["email"][:3] + "***"        # never print full addresses in public logs
        if not prefs["wants"]:
            continue
        if not (args.force or is_due(sub, prefs)):
            continue
        if searcher.out_of_budget():
            print("  ! API budget used up - the rest go first on the next run")
            break

        found = jobs_for(prefs, searcher)
        already = db.sent_keys(sub["id"])
        jobs = pick_jobs(found, prefs, already, int(st["max_jobs_per_email"]), int(st["min_score"]))
        print(f"  {who:<8} {len(found):>4} found, {len(jobs):>2} to send  ({', '.join(prefs['wants'])})")

        if not jobs:
            skipped += 1
            continue
        if args.dry_run:
            for j in jobs[:5]:
                print(f"           {j['score']:>3}  {j['company'][:22]:<24} {j['title'][:50]}")
            continue

        manage = st["site_url"].rstrip("/") + f"/unsubscribe.html?token={sub['manage_token']}"
        subject = (f"{len(jobs)} new {prefs['wants'][0]} job{'s' if len(jobs) != 1 else ''}"
                   + (f" near {prefs['location']}" if prefs["location"] else ""))
        try:
            send(sub["email"], subject, render(jobs, prefs, manage, st),
                 render_text(jobs, prefs, manage), manage, st)
        except Exception as e:                                   # noqa: BLE001
            failed += 1
            print(f"  ! send failed for {who}: {str(e)[:120]}")
            continue
        # keys for both the URL and the title+company, so a re-post is not resent
        db.record_sent(sub["id"], sorted({j["key"] for j in jobs} | {j["dup"] for j in jobs}))
        sent += 1
        time.sleep(0.6)                      # Resend free tier: 2 requests a second

    print(f"  sent {sent}, nothing new for {skipped}, failed {failed}, "
          f"API calls adzuna={searcher.calls['adzuna']} reed={searcher.calls['reed']}")


if __name__ == "__main__":
    main()
