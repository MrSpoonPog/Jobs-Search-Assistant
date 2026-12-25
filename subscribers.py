#!/usr/bin/env python3
"""
Subscriber digests - sends each person who signed up on the website their own
job email, based on what they told us.

Separate from fetch.py on purpose. fetch.py is your personal London internship
bot and stays as it is. This script reuses its helpers but has its own simple
scoring, because subscribers want all kinds of jobs, not CS internships.

Data lives in Supabase (never in this public repo). Jobs come from the Reed and
Adzuna APIs, NHS Jobs, Teaching Vacancies and (with a key) Find an
apprenticeship. postcodes.io finds where each person's place is. Emails go out
through Resend, or SMTP as a fallback.

Usage:
    python subscribers.py                  # normal daily run
    python subscribers.py --dry-run        # search and print, send and save nothing
    python subscribers.py --only a@b.com --force   # just one subscriber, any day (testing)
    python subscribers.py --preview out.html   # write a sample email, no keys needed

Environment:
    SUPABASE_URL, SUPABASE_SERVICE_KEY     required (service_role / secret key)
    RESEND_API_KEY                         recommended (else SMTP_* is used)
    ADZUNA_APP_ID, ADZUNA_APP_KEY, REED_API_KEY
    APPRENTICESHIP_API_KEY                 optional: Find an apprenticeship

See SUBSCRIBERS.md for setup.
"""

import argparse
import hashlib
import json
import math
import os
import re
import smtplib
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from html import escape, unescape
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import requests

import fetch as base
from fetch import NOW, TIMEOUT, UA, clean, norm, parse_date

try:
    UK = ZoneInfo("Europe/London")   # closing times are UK times
except KeyError:                     # no time zone data on this computer
    UK = timezone.utc
TODAY = NOW.astimezone(UK).date()

DEFAULTS = {
    "brand_name": "Low Noise",
    "site_url": "https://mrspoonpog.github.io/Jobs-Search-Assistant",
    "email_from": "Low Noise <jobs@YOUR-DOMAIN.co.uk>",
    "coffee_url": "",
    "monthly_url": "",
    "max_jobs_per_email": 12,
    "min_score": 35,
    "max_days_old": 14,
    "max_calls_per_source": 100,
    "max_emails_per_run": 50,
    # GitHub stops the job at 30 minutes (timeout-minutes), set-up included.
    # A stop in the middle of one person can leave them marked as checked
    # with no email, or emailed with no history saved. So the run stops by
    # itself before that, and the people not checked go first next time.
    "max_run_minutes": 22,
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
# Always senior, unless the person asked for that word ("head chef").
SENIOR = ["senior", "snr", "sr", "principal", "head of", "head",
          "director", "chief", "vp", "vice president"]
# Senior, unless the title also says it is an entry job ("Trainee Store Manager",
# "Graduate Architect") or the person asked for that word.
SENIOR_SOFT = ["lead", "manager", "architect", "staff engineer", "staff scientist",
               "staff software engineer"]
# A first step up: wants some experience, so not for internship or entry level.
SUPERVISOR = ["supervisor", "team leader", "shift leader"]
# Too senior for someone who wants a mid-level job, unless asked for.
TOP = ["head of", "director", "chief", "vp", "vice president", "principal"]
# Words for the person in the job.
ENTRY_MARK = ["graduate", "grad", "trainee", "apprentice", "junior", "jr",
              "entry level", "entry-level"]
# A scheme word after the senior word names the job ("Product Manager Intern
# Summer 2027", "Area Manager Placement Year"), unless a word for running the
# scheme comes next ("Manager - Apprenticeship Programme", "Lead Apprenticeship
# Coach"). A scheme word before the senior word ("Placement Lead") never counts.
RUNS_SCHEME = ("programme|program|team|manager|lead|coordinator|officer|partner|advisor|adviser|"
               "specialist|recruiter|director|coach|tutor|trainer|assessor|mentor")
SCHEME = rf"(?:intern|internship|placement|apprenticeship)(?!\w)(?!\s+(?:{RUNS_SCHEME})(?!\w))"

# Which weekdays each frequency goes out on (Monday = 0).
SEND_DAYS = {"daily": {0, 1, 2, 3, 4}, "twice_weekly": {0, 3}, "weekly": {0}}
# If a send day was missed (API budget used up, a failed run), check again on
# the next weekday once this much time has passed since the last check.
CATCH_UP = {"daily": timedelta(days=3), "twice_weekly": timedelta(days=4), "weekly": timedelta(days=7)}
# Job types come in 2 separate groups. Adzuna can tag a job with one from each.
TYPE_GROUPS = ({"full_time", "part_time"}, {"permanent", "contract", "temp"})

# Public job services. NHS Jobs needs no key and searches by job words and
# place. Teaching Vacancies needs no key and has no search: it gives its whole
# list, newest first, so it is read once a run. Find an apprenticeship needs a
# free key and searches by map point, with no job words. postcodes.io finds
# the map point of a person's place.
NHS_URL = "https://www.jobs.nhs.uk/api/v1/search_xml"
SCHOOLS_URL = "https://teaching-vacancies.service.gov.uk/api/v1/jobs.json"
APPRENTICE_URL = "https://api.apprenticeships.education.gov.uk/vacancies/vacancy"
POSTCODES_URL = "https://api.postcodes.io"
# NHS Jobs reads a place it does not know as a place in England ("Belfast"
# gave jobs in Plymouth), so it gets only places that postcodes.io found.
# NHS Jobs has no Northern Ireland jobs.
NHS_COUNTRY = {"England": "GB-ENG", "Scotland": "GB-SCT", "Wales": "GB-WLS"}
NHS_UNPAID = {"voluntary", "honorary"}          # contract types with no pay
NHS_TYPES = {"permanent": "permanent", "fixed-term": "contract", "bank": "temp", "locum": "temp"}
SCHOOL_TYPES = {"FULL_TIME": "full_time", "PART_TIME": "part_time", "TEMPORARY": "temp"}
# A Find an apprenticeship wage with no figure, as the email says it.
# "CompetitiveSalary" tells nothing about the pay, so it shows nothing.
APPRENTICE_WAGE = {"ApprenticeshipMinimum": "apprentice minimum wage", "NationalMinimum": "National Minimum Wage"}
# "Leeds" is a city and a village in Kent: take the biggest place of that name.
PLACE_RANK = {"City": 0, "Town": 1, "Other Settlement": 2, "Suburban Area": 3, "Village": 4, "Hamlet": 5}
# Short names that people use for a city or a big town. postcodes.io knows only
# the full name, so "Newcastle" found a part of Fife, "Stoke" a part of Coventry
# and "Hull" nothing. A person who means another place types its full name.
SHORT_PLACE = {"newcastle": "newcastle upon tyne", "hull": "kingston upon hull", "stoke": "stoke on trent",
               "southend": "southend on sea", "stockton": "stockton on tees", "burton": "burton upon trent",
               "weston": "weston super mare", "henley": "henley on thames", "berwick": "berwick upon tweed",
               "ashton": "ashton under lyne", "hemel": "hemel hempstead", "leamington": "leamington spa",
               "kingston": "kingston upon thames"}
# A nation or a county that postcodes.io takes for a small place of the same
# name: "Scotland" is a hamlet in Leeds, "Wales" a village near Rotherham and
# "Kent" a hamlet in Hampshire, so NHS Jobs and the school lists gave ads near
# those places. Now these get no map point, as "Cornwall" and "Essex" do:
# Adzuna and Reed search the name as typed.
NOT_ONE_PLACE = {"england", "scotland", "wales", "northern ireland", "kent"}


def place_name(text):
    """A place name to compare: "King's Lynn" is "kings lynn", "Stoke-on-Trent"
    is "stoke on trent" and "Royal Tunbridge Wells" is "tunbridge wells"."""
    name = re.sub(r"['\u2019]", "", norm(text or "").replace("&", " and "))
    return re.sub(r"^royal ", "", " ".join(re.findall(r"[a-z0-9]+", name)))

POSTCODE = re.compile(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}")
OUTCODE = re.compile(r"[A-Z]{1,2}\d[A-Z\d]?")
# Ads that only the employer's own staff can apply for ("Corporate Safeguarding
# Administrator **Internal Applicants Only**"). In the text, only a clear
# "only": "internal applicants should talk to their manager" is not one.
# "Internal applications" and "internal staff" need "only": "Internal
# Applications Developer" and "Internal Staff Bank Coordinator" are real jobs.
INTERNAL_TITLE = re.compile(r"(?<!\w)(?:internal (?:applicants?|candidates?|vacancy|only)"
                            r"|internal (?:applications?|staff) only"
                            r"|(?:existing|current) (?:staff|employees) only)(?!\w)")
INTERNAL_TEXT = re.compile(r"(?<!\w)(?:internal (?:applicants?|candidates?) only"
                           r"|(?<!not )only open to (?:internal|existing|current) (?:applicants?|candidates?|staff|employees))(?!\w)")


# ----------------------------------------------------------------------------
# settings
# ----------------------------------------------------------------------------

# The secrets. A key with a line break at the end (a copy and paste) made
# requests put the whole key in its error text, and the run log is public.
SECRET_ENV = ("SUPABASE_SERVICE_KEY", "RESEND_API_KEY", "REED_API_KEY", "ADZUNA_APP_ID",
              "ADZUNA_APP_KEY", "APPRENTICESHIP_API_KEY", "SMTP_PASS")


def env(name):
    """A setting from the environment, with no space or line break at the ends."""
    return (os.getenv(name) or "").strip()


def settings():
    cfg = base.load_json(base.CONFIG_PATH, {}) or {}
    st = {**DEFAULTS, **{k: v for k, v in cfg.get("subscribers", {}).items()
                         if not k.startswith("_")}}
    # The support links go into every email: only an https link, never a
    # "javascript:" or "data:" one, even by mistake.
    for k in ("coffee_url", "monthly_url"):
        url = safe_url(st[k])
        st[k] = url if url.lower().startswith("https://") else ""
    return st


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
            # safe(): an error that is not caught prints this text in full.
            raise RuntimeError(f"Supabase {method} {path.split('?')[0]} -> {r.status_code}: {safe(r.text)}")
        return r.json() if r.text else None

    def _all(self, path, page=1000):
        """GET every row. Supabase gives at most 1,000 rows a request, so page."""
        rows, offset = [], 0
        while True:
            batch = self._req("GET", f"{path}&limit={page}&offset={offset}") or []
            rows += batch
            if len(batch) < page:
                return rows
            offset += page

    def active_subscribers(self):
        # People checked longest ago go first, so nobody waits for ever when
        # the API budget runs out.
        return self._all("subscribers?status=eq.active"
                         "&select=id,email,prefs,manage_token,last_sent_at,last_checked_at,confirmed_at"
                         "&order=last_checked_at.asc.nullsfirst,id.asc")

    def sent_keys(self, sub_id):
        """Keys of the job ads sent in the last 90 days, each with its send time."""
        rows = self._all(f"sent_jobs?subscriber_id=eq.{sub_id}&select=job_key,sent_at&order=job_key.asc")
        return {r["job_key"]: r.get("sent_at") for r in rows}

    def mark_checked(self, sub_id):
        """Set last_checked_at. Returns False if the person has unsubscribed."""
        rows = self._req("PATCH", f"subscribers?id=eq.{sub_id}&status=eq.active",
                         headers={"Prefer": "return=representation"},
                         # The real time, not the run's start time: if everyone
                         # got the same time, the id order would put the same
                         # people last every day when a limit stops the run.
                         data=json.dumps({"last_checked_at": datetime.now(timezone.utc).isoformat()}))
        return bool(rows)

    def unmark_checked(self, sub_id, old):
        """Put last_checked_at back after a failed send: try again next run."""
        self._req("PATCH", f"subscribers?id=eq.{sub_id}",
                  data=json.dumps({"last_checked_at": old}))

    def record_sent(self, sub_id, keys):
        self._req("PATCH", f"subscribers?id=eq.{sub_id}",
                  headers={"Prefer": "return=minimal"},
                  data=json.dumps({"last_sent_at": NOW.isoformat()}))
        if keys:
            # merge, not ignore: a key sent again gets the new time, so the
            # title+company hold in pick_jobs counts from the latest send
            self._req("POST", "sent_jobs",
                      headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                      data=json.dumps([{"subscriber_id": sub_id, "job_key": k, "sent_at": NOW.isoformat()}
                                       for k in keys]))

    def cleanup(self):
        """Delete never-confirmed sign-ups and never-confirmed new settings after
        7 days (the link stops working then), and old history after 90."""
        week = quote((NOW - timedelta(days=7)).isoformat())
        months = quote((NOW - timedelta(days=90)).isoformat())
        self._req("DELETE", f"subscribers?status=eq.pending&confirm_sent_at=lt.{week}",
                  headers={"Prefer": "return=minimal"})
        self._req("PATCH", f"subscribers?status=eq.active&confirm_token=not.is.null&confirm_sent_at=lt.{week}",
                  headers={"Prefer": "return=minimal"},
                  data=json.dumps({"pending_prefs": None, "confirm_token": None}))
        self._req("DELETE", f"sent_jobs?sent_at=lt.{months}",
                  headers={"Prefer": "return=minimal"})


# ----------------------------------------------------------------------------
# preferences - never trust what came in from the public form
# ----------------------------------------------------------------------------

# Words that make "in X" a place, not a sector: "my local area", "the north west",
# "north wales", "the uk".
PLACE_WORDS = {"me", "my", "your", "our", "this", "here", "local", "area", "nearby", "town", "city",
               "centre", "uk", "britain", "kingdom", "england", "scotland", "wales", "ireland",
               "north", "south", "east", "west", "midlands"}


def singular(words):
    """ "care homes" -> "care home", "charities" -> "charity": a long word
    matches only the start of a word, so a plural misses the singular.
    "physics", "campus", "analysis" and "business" are not plurals. "sales"
    stays, because "sale" (4 letters) must be a whole word: "Salesperson"."""
    return re.sub(r"(?<=[a-z]{3})(?<![sui])(?<!ic)(?<!\bsale)(ie)?s\b", lambda m: "y" if m.group(1) else "", words)


def want_core(w, place=""):
    """ "marketing jobs", "jobs in marketing", "a role as a nurse" -> the job
    itself. Every word must be in the ad, and ads rarely say "jobs".
    "admin jobs in Leeds" -> "admin" when Leeds is the person's place;
    "engineer roles in renewable energy" -> "engineer renewable energy"."""
    typed = w.strip()
    w = re.sub(r"^(?:an?\s+)?(?:jobs?|roles?|positions?|vacanc(?:y|ies))\s+(?:in|as)\s+(?:an?\s+|the\s+)?", "",
               typed, flags=re.I)
    if w != typed:                       # "jobs in the energy sector" -> "energy"
        w = re.sub(r"\s+(?:sector|industry|field)s?$", "", w, flags=re.I)
        if w == w.lower() and not set(re.findall(r"\w+", w)) & (PLACE_WORDS | set(re.findall(r"\w+", place.lower()))):
            w = singular(w)              # "jobs in care homes" -> "care home"
    m = re.search(r"\s+(?:jobs?|roles?|positions?|vacanc(?:y|ies))(?:\s+(in|near|around)\s+(.*?))?[\s.!?]*$",
                  w, flags=re.I)
    if m:
        head, prep, tail = w[:m.start()], (m.group(1) or "").lower(), (m.group(2) or "").strip(" .!?")
        tail = re.sub(r"^the\s+|\s+(?:sector|industry|field|area)s?$", "", tail, flags=re.I).strip()
        # Keep it only if it looks like a sector: in lower case, with no place
        # word and no word of the person's place. A place name left in would
        # make every job ad fail, and the person would get nothing and not know why.
        if (prep == "in" and tail and tail == tail.lower()
                and not set(re.findall(r"\w+", tail)) & (PLACE_WORDS | set(re.findall(r"\w+", place.lower())))):
            tail = singular(tail)        # after the place check: "leeds" stays
            head = f"{head} {tail}"
        w = head
    return w.strip(" .!?")


# Words that people type in Where but that are not places. A job board reads
# them as a place name and finds nothing, or ignores them.
REMOTE_PLACE = re.compile(r"(?:or )?(?:uk |u\.k\.? )?(?:fully |100% )?(?:remote(?:ly)?|wfh|work(?:ing)? from home|home[ -]?based"
                          r"|home ?working)(?: only| working| work| jobs?)?"
                          r"(?:[ -]+(?:(?:in|within|across) )?(?:the )?(?:uk|u\.k\.?|united kingdom)(?: only)?)?", re.I)
# "Leeds (hybrid)": a work mode, not a place. Hybrid jobs near Leeds come from the place search.
HYBRID_PLACE = re.compile(r"hybrid(?: working| work| only| jobs?)?", re.I)
ALL_UK = re.compile(r"(?:the )?(?:uk|u\.k\.?|united kingdom|great britain|britain|anywhere|everywhere|any|all"
                    r"|nationwide|uk[ -]?wide|(?:anywhere in|all of) (?:the )?uk)", re.I)


def clean_place(loc):
    """Where -> (place, remote asked, remote only). "Remote" -> ("", True, True);
    "Leeds or remote" -> ("Leeds", True, False); "UK or remote" -> ("", True,
    False), but "Remote (UK)" -> ("", True, True); "UK" -> ("", False, False).
    Any other text goes to the boards as typed."""
    either = re.search(r" or ", loc, re.I)
    parts = []
    for x in re.split(r"[/,;+()]| or ", loc, flags=re.I):
        # "Brighton & Hove" is one place; "Leeds & remote" is a place and remote.
        bits = [b.strip() for b in re.split(r"&| and ", x, flags=re.I)]
        parts += bits if any(REMOTE_PLACE.fullmatch(b) for b in bits) else [x.strip()]
    parts = [x for x in parts if x]
    places = [x for x in parts if not REMOTE_PLACE.fullmatch(x)]
    remote = len(places) < len(parts)
    mode = [x for x in places if HYBRID_PLACE.fullmatch(x)]
    if mode and (remote or len(mode) < len(places)):
        places = [x for x in places if x not in mode]
    else:
        mode = []                  # "hybrid" alone stays as typed: it is not "anywhere in the UK"
    if remote or mode:
        loc = ", ".join(x for x in places if not ALL_UK.fullmatch(x))
    if ALL_UK.fullmatch(loc):
        loc = ""
    return loc, remote, remote and not loc and not (either and places)


def place_text(prefs):
    """Where, as the email says it."""
    if prefs.get("remote_only"):
        return "remote work only"
    return (prefs["location"] or "anywhere in the UK") + (" or remote" if prefs["remote"] else "")


def clean_prefs(p):
    p = p if isinstance(p, dict) else {}

    def text(key, limit):
        return re.sub(r"\s+", " ", str(p.get(key) or "")).strip()[:limit]

    def pick(key, allowed, default):
        v = str(p.get(key) or "")
        return v if v in allowed else default

    place, remote_typed, remote_only = clean_place(text("location", 60))
    # The same split as the sign-up page. " or " in any case: "nurse OR
    # midwife" was 1 job with the word "or", and got no ads. No split at a
    # "/" next to a number, and "24/7" is a shift pattern, not a job word:
    # "24/7 support worker" was "24" (a job that found every ad with "24" in
    # it) and "7 support worker".
    typed = []
    for part in re.split(r"[,;\n]| or ", text("wants", 200), flags=re.I):
        part = re.sub(r"(?<!\w)24\s*/\s*7(?!\w)", " ", part)
        typed += [part] if re.search(r"\d\s*/|/\s*\d", part) else part.split("/")
    wants = [want_core(w, place) for w in typed]
    # A job with no letter and no number (only emoji or marks) matches no ad:
    # do not search for it. "L&D" stays.
    wants = [w for w in wants if len(w) > 1 and re.search(r"[a-z0-9]", norm(w))][:3]
    skills = [s.strip() for s in re.split(r"[,;\n]", text("skills", 200)) if len(s.strip()) > 1][:10]
    # Words to leave out: up to 5, each 2 to 30 characters with a letter or a
    # number ("-" alone would find every "Driver - Leeds"). A word that is
    # also in a wanted job is ignored: "sales" with "sales assistant" would
    # leave out every ad, and the person would get nothing and not know why.
    raw = p.get("exclude")
    exclude = []
    for t in re.split(r"[,;\n]", raw if isinstance(raw, str) else ""):
        t = norm(t).strip()
        if 1 < len(t) <= 30 and re.search(r"[a-z0-9]", t) and t not in exclude:
            exclude.append(t)
    exclude = [t for t in exclude[:5]
               if not any(re.search(left_out_rx(t), norm(w)) for w in wants)]
    try:
        radius = max(1, min(int(p.get("radius") or 10), 50))
    except (TypeError, ValueError, OverflowError):
        radius = 10
    try:
        salary = int(p.get("min_salary") or 0)
        salary = salary if 0 < salary < 500_000 else None
    except (TypeError, ValueError, OverflowError):
        salary = None
    raw = p.get("job_types")
    types = [t for t in (raw if isinstance(raw, list) else []) if isinstance(t, str) and t in
             ("full_time", "part_time", "permanent", "contract", "temp")]

    return {
        # Not a name with digits, @ / : . < or > (the database refuses them
        # now; this is for rows from before that rule).
        "first_name": "" if re.search(r"[0-9@/:.<>]", text("first_name", 40)) else text("first_name", 40),
        "situation": pick("situation", {"student", "graduate", "working", "between",
                                        "career_change", "other"}, "other"),
        "level": pick("level", set(LEVEL_WORDS) | {"any"}, "any"),
        "wants": wants,
        "skills": skills,
        "exclude": exclude,
        "job_types": types,
        "min_salary": salary,
        "location": place,
        "radius": radius,
        "remote": bool(p.get("remote")) or remote_typed,
        "remote_only": remote_only,
        "frequency": pick("frequency", set(SEND_DAYS), "twice_weekly"),
        # Settings sent before the tick box existed have no "tips": they get tips.
        "tips": p.get("tips") is not False,
    }


def is_due(sub, prefs):
    seen = [d for d in (parse_date(sub.get("last_sent_at")),
                        parse_date(sub.get("last_checked_at"))) if d]
    last = max(seen) if seen else None
    if last is None:
        return True                      # first check is at the next run
    # One check on each UK day: a repeated run sends no second email. Not
    # "20 hours": after a run that GitHub started 4 hours late, or a re-run
    # by hand at noon, the next morning's run skipped everyone checked then.
    # The 12 hours stop 2 emails close together after a run late at night.
    if last.astimezone(UK).date() >= TODAY or NOW - last < timedelta(hours=12):
        return False
    freq = prefs["frequency"]
    if TODAY.weekday() in SEND_DAYS[freq]:          # the UK day, as above
        return True
    # A missed day is made up on the next weekday, not a week later.
    return TODAY.weekday() < 5 and NOW - last >= CATCH_UP[freq] - timedelta(hours=4)


# ----------------------------------------------------------------------------
# job search - one cached call per unique (phrase, place) across everyone
# ----------------------------------------------------------------------------

BOARD_NAMES = {"adzuna": "Adzuna", "reed": "Reed", "nhs": "NHS Jobs", "schools": "Teaching Vacancies",
               "apprenticeships": "Find an apprenticeship", "postcodes": "postcodes.io"}
# A board that answers just under TIMEOUT (25 seconds) every time is not
# stopped by the other rules, and the run reaches 22 minutes with fewer
# emails. So an answer that takes SLOW_CALL seconds or more is slow, and
# SLOW_CALLS slow answers in a row stop the board for the rest of the run,
# as a 429 does.
SLOW_CALL = 15
SLOW_CALLS = 3
# The Teaching Vacancies list is about 40 pages and 1 to 2 minutes (see
# SUBSCRIBERS.md). After this many seconds, use the pages read so far.
SCHOOL_LIST_SECONDS = 240


class Searcher:
    def __init__(self, limit, max_days):
        self.cache = {}
        self.calls = {"adzuna": 0, "reed": 0, "nhs": 0, "schools": 0, "apprenticeships": 0, "postcodes": 0}
        self.answered = 0
        self.limit = limit
        self.max_days = max_days
        self.adzuna = (env("ADZUNA_APP_ID"), env("ADZUNA_APP_KEY"))
        self.reed = env("REED_API_KEY")
        self.apprentice_key = env("APPRENTICESHIP_API_KEY")
        self.places = {}             # place as typed -> map point, or None
        self.points = {}             # postcode -> (latitude, longitude), or None
        self.schools = None          # the Teaching Vacancies list, read once
        self.apprentices = {}        # (area, miles) -> Find an apprenticeship ads
        self.down = {}               # board -> why it stopped in this run: "401", "no answer", ...
        self.errors = Counter()      # "reed 503" -> how many answers like that, for the log
        self.slow = Counter()        # board -> slow answers in a row (see SLOW_CALL)

    def out_of_budget(self):
        """True when the main boards (Reed and Adzuna, if they have a key) have
        used their calls. Then the people not checked go first on the next run,
        and do not get a check with only NHS and school jobs. With no Reed or
        Adzuna key, NHS Jobs is the main board. Teaching Vacancies and Find an
        apprenticeship are asked once a run or once a place, so they do not count."""
        return self.room() <= 0

    def room(self):
        """How many more searches the main boards can make in this run."""
        return max(self.limit - self.calls[src] for src in self.main_boards())

    def main_boards(self):
        return [src for src, ok in (("adzuna", all(self.adzuna)), ("reed", bool(self.reed))) if ok] or ["nhs"]

    def stop(self, src, why):
        """Do not ask this board again in this run. Keep the reason for the end of the run."""
        self.calls[src] = max(self.calls[src], self.limit * (5 if src == "postcodes" else 1))
        self.down.setdefault(src, str(why))
        self.errors[f"{src} {why}"] += 1

    def _timed(self, src, get, *args, **kw):
        """One call to a board, timed. After SLOW_CALLS slow answers in a row,
        the board is not asked again in this run. A main board stays on if it
        is the last one with calls left: a slow run is better than no run.
        No answer, 401, 403 and 429 have their own rule in the caller."""
        start = time.monotonic()
        r = get(*args, **kw)
        slow = r is not None and r.status_code not in (401, 403, 429) and time.monotonic() - start >= SLOW_CALL
        self.slow[src] = self.slow[src] + 1 if slow else 0
        others = [b for b in self.main_boards() if b != src and self.calls[b] < self.limit]
        if self.slow[src] >= SLOW_CALLS and (src not in self.main_boards() or others):
            self.stop(src, "slow")
            print(f"  ! {BOARD_NAMES[src]} answered slowly {SLOW_CALLS} times in a row - not asked again in this run")
        return r

    def need(self, prefs):
        """How many calls this person's searches (see jobs_for) need from each
        main board. A search already in the cache needs none."""
        keys = {(norm(p), "", 0, True) if remote else (norm(p), norm(prefs["location"]), prefs["radius"], False)
                for p in prefs["wants"] for remote in (False, True)
                if (prefs["remote"] if remote else not prefs.get("remote_only"))}
        return len(keys - self.cache.keys())

    def search(self, phrase, where, radius, remote=False):
        """Job ads from all boards. Counts in self.answered how many searches
        got an answer from at least one board, so a run where every board
        failed is not taken as "no new job ads"."""
        key = (norm(phrase), norm(where), radius, remote)
        COUNTS["shared searches"] += key in self.cache
        if key not in self.cache:
            found = [self._ask(src, fn, phrase, where, radius, remote) for src, fn in (
                ("adzuna", self._adzuna), ("reed", self._reed), ("nhs", self._nhs),
                ("schools", self._schools), ("apprenticeships", self._apprentices))]
            self.cache[key] = ([j for f in found if f for j in f], any(f is not None for f in found))
        jobs, ok = self.cache[key]
        self.answered += ok
        return jobs

    def _ask(self, src, fn, *args):
        """One board's job ads. A board that sends an answer that cannot be
        read (a web page in place of JSON, a list in place of an object) is
        not used for the rest of this run. Before, the error stopped the
        search for every person, so nobody got an email that day."""
        try:
            return fn(*args)
        except Exception as e:                                   # noqa: BLE001
            self.stop(src, "unreadable")
            print(f"  ! {BOARD_NAMES[src]} sent an answer that I cannot read ({type(e).__name__})"
                  " - not used for the rest of this run")
            return None

    def _adzuna(self, phrase, where, radius, remote):
        app_id, app_key = self.adzuna
        if not (app_id and app_key) or self.calls["adzuna"] >= self.limit:
            return None
        params = {"app_id": app_id, "app_key": app_key, "results_per_page": 50,
                  "what": f"{phrase} remote" if remote else phrase,
                  "max_days_old": self.max_days, "sort_by": "date",
                  "content-type": "application/json"}
        if where and not remote:
            # Adzuna takes kilometres, Reed takes miles.
            params.update({"where": where, "distance": round(radius * 1.609)})
        self.calls["adzuna"] += 1
        r = self._timed("adzuna", base.get, "https://api.adzuna.com/v1/api/jobs/gb/search/1", params=params)
        time.sleep(1)
        if r is None or r.status_code in (401, 403, 429):
            # No answer after 3 tries, a refused key, or the limit: asking again
            # for every person only uses up the run's 30 minutes.
            self.stop("adzuna", "no answer" if r is None else r.status_code)
            print(f"  ! Adzuna {'did not answer' if r is None else r.status_code} - not used for the rest of this run")
        elif r.status_code != 200:
            self.errors[f"adzuna {r.status_code}"] += 1     # a 500 or 503: asked again, counted for the log
        if not r or r.status_code != 200:
            return None
        out = []
        for j in r.json().get("results", []):
            # We asked for ads up to max_days_old. An older date (such as 1 Jan
            # 1970) is wrong: leave the ad out. A date more than 1 day ahead is
            # wrong too: the ad shows no age and gets no points for it.
            created = parse_date(j.get("created"))
            age = days_ago(created)
            if age is not None and age > self.max_days:
                continue
            created = created if age is not None else None
            job = base.mk(j.get("title"), clean((j.get("company") or {}).get("display_name")) or "Unknown",
                          j.get("redirect_url") or "", (j.get("location") or {}).get("display_name"),
                          created, "adzuna", None, j.get("description"))
            set_closing(job, (None, None, None))   # Adzuna gives no closing date
            job["salary_min"] = j.get("salary_min")
            job["salary_max"] = j.get("salary_max")
            # Adzuna guesses a salary for ads that give none, and marks the guess
            # with salary_is_predicted. A guess is not the employer's offer: do not
            # show it and do not use it to drop an ad.
            if str(j.get("salary_is_predicted", "")).strip().lower() in ("1", "true"):
                job["salary_min"] = job["salary_max"] = None
            job["types"] = {j.get("contract_time"), j.get("contract_type")} - {None}
            job["remote"] = remote
            out.append(tidy(job))
        return out

    def _reed(self, phrase, where, radius, remote):
        if not self.reed or self.calls["reed"] >= self.limit:
            return None
        params = {"keywords": f"{phrase} remote" if remote else phrase, "resultsToTake": 100}
        if where and not remote:
            params.update({"locationName": where, "distanceFromLocation": radius})
        self.calls["reed"] += 1
        try:
            r = self._timed("reed", requests.get, "https://www.reed.co.uk/api/1.0/search", auth=(self.reed, ""),
                            headers=UA, timeout=TIMEOUT, params=params)
        except requests.RequestException:
            self.stop("reed", "no answer")       # not asked again in this run
            print("  ! Reed did not answer - not used for the rest of this run")
            return None
        time.sleep(1)
        if r.status_code in (401, 403, 429):
            self.stop("reed", r.status_code)
            print(f"  ! Reed {r.status_code} - not used for the rest of this run")
        elif r.status_code != 200:
            self.errors[f"reed {r.status_code}"] += 1       # a 500 or 503: asked again, counted for the log
        if r.status_code != 200:
            return None
        out = []
        for j in r.json().get("results", []):
            posted = reed_date(j.get("date"))
            age = days_ago(posted)
            # Reed has no age filter, so apply the Adzuna limit here. An ad with
            # no date, or a date more than 1 day ahead, is left out too.
            if age is None or age > self.max_days:
                continue
            # The closing date is the last day to apply. After it, the ad is left out.
            ends = closing(j.get("expirationDate"))
            if closed(ends):
                continue
            job = base.mk(j.get("jobTitle"), clean(j.get("employerName")) or "Unknown",
                          j.get("jobUrl") or "", j.get("locationName"), posted, "reed", None,
                          j.get("jobDescription"))
            set_closing(job, ends)
            job["salary_min"] = j.get("minimumSalary")
            job["salary_max"] = j.get("maximumSalary")
            job["types"] = set()
            job["remote"] = remote
            out.append(tidy(job))
        return out

    # -- where a place is ---------------------------------------------------

    def _postcodes_io(self, path, payload=None):
        """One postcodes.io call. None if it fails or knows no such place.
        Each search can need a call (a new place, new job postcodes), so it
        gets 5 times the cap of a job board."""
        if self.calls["postcodes"] >= self.limit * 5:
            return None
        self.calls["postcodes"] += 1
        try:
            if payload is None:
                r = self._timed("postcodes", requests.get, POSTCODES_URL + path, headers=UA, timeout=TIMEOUT)
            else:
                r = self._timed("postcodes", requests.post, POSTCODES_URL + path, json=payload, headers=UA,
                                timeout=TIMEOUT)
        except requests.RequestException:
            r = None
        if r is None or r.status_code >= 500 or r.status_code == 429:
            self.calls["postcodes"] = self.limit * 5  # not asked again in this run
            print("  ! postcodes.io did not answer - not used for the rest of this run")
            return None
        try:
            return r.json().get("result") if r.status_code == 200 else None
        except ValueError:
            return None

    def _place(self, where):
        """The person's place -> {"lat", "lon", "country", "code"}, or None.
        "code" is a postcode or the first half of one, which NHS Jobs reads
        with no doubt. A place that postcodes.io does not know, or that has
        more than one meaning ("North London"), gives None."""
        key = norm(where)
        if key not in self.places:
            self.places[key] = self._look_up(where)
        return self.places[key]

    def _look_up(self, where):
        first = where.split(",")[0].strip()
        code = re.sub(r"\s+", "", first.upper())
        if POSTCODE.fullmatch(code) or OUTCODE.fullmatch(code):
            full = POSTCODE.fullmatch(code)
            r = self._postcodes_io(f"/{'postcodes' if full else 'outcodes'}/{quote(code)}")
            if not isinstance(r, dict) or r.get("latitude") is None:
                return None
            country = r.get("country")
            country = country[0] if isinstance(country, list) and len(country) == 1 else country
            return {"lat": r["latitude"], "lon": r["longitude"], "country": country if isinstance(country, str) else "",
                    "code": r.get("postcode") or r.get("outcode") or code}
        name = place_name(first)
        name = SHORT_PLACE.get(name, name)
        if not name or name in NOT_ONE_PLACE:
            return None
        # A Welsh place has its Welsh name first ("Abertawe") and its English
        # name second ("Swansea"), so both count.
        r = self._postcodes_io(f"/places?limit=20&q={quote(name)}")
        same = [x for x in (r if isinstance(r, list) else []) if x.get("latitude") is not None
                and name in (place_name(x.get("name_1")), place_name(x.get("name_2")))]
        if not same:
            return None
        best = min(same, key=lambda x: PLACE_RANK.get(x.get("local_type"), 9))
        return {"lat": best["latitude"], "lon": best["longitude"], "country": best.get("country") or "",
                "code": best.get("outcode") or ""}

    def _locate(self, postcodes):
        """Map points for job postcodes, 100 to a call, kept for the run."""
        todo = sorted({p for p in postcodes if p and p not in self.points})
        for i in range(0, len(todo), 100):
            part = todo[i:i + 100]
            r = self._postcodes_io("/postcodes", {"postcodes": part})
            if not isinstance(r, list):
                break
            for x in r:
                hit = x.get("result") if isinstance(x, dict) else None
                if isinstance(hit, dict) and hit.get("latitude") is not None:
                    self.points[x.get("query")] = (hit["latitude"], hit["longitude"])
            for p in part:
                self.points.setdefault(p, None)

    # -- NHS Jobs -----------------------------------------------------------

    def _nhs(self, phrase, where, radius, remote):
        # NHS Jobs has a "remote-working" filter, but its ads give only a short
        # text, so the remote check in score() cannot see that a job is remote.
        if remote or self.calls["nhs"] >= self.limit:
            return None
        # Job titles only: the full text gives any ad with one of the words in it
        # ("data analyst" gave 117 ads near Manchester and none was a data analyst),
        # and an NHS ad has only a short text, so a match in it gets few points.
        params = {"keyword": phrase, "keywordFields": "title", "limit": 100, "sort": "publicationDateDesc",
                  "publishedFrom": (NOW - timedelta(days=self.max_days)).strftime("%Y-%m-%d")}
        if where:
            spot = self._place(where)
            if not spot or spot["country"] not in NHS_COUNTRY or not spot["code"]:
                return None
            params.update({"location": spot["code"], "distance": radius, "countryCode": NHS_COUNTRY[spot["country"]]})
        rows = self._nhs_page(params)
        if rows is None:
            return None
        # 100 ads to a page, newest first. A full page 1 can leave out ads from
        # this week ("nurse" near London: 159 ads in 14 days, page 1 went back
        # 8 days), so read page 2 then. No more: 12 ads go in an email.
        if len(rows) >= params["limit"] and self.calls["nhs"] < self.limit:
            rows += self._nhs_page({**params, "page": 2}) or []
        out = []
        for v in rows:
            kind = norm(v.findtext("type") or "").strip()
            ends = closing(v.findtext("closeDate"))
            posted = parse_date((v.findtext("postDate") or "")[:19])
            if kind in NHS_UNPAID or closed(ends):
                continue
            if posted is None or (NOW - posted).days > self.max_days:
                continue
            title = v.findtext("title") or ""
            if kind == "apprenticeship" and not re.search(r"apprentice", title, re.I):
                title += " (apprenticeship)"     # so the level rules see it
            places = [x.text for x in v.iter("location") if x.text]
            job = base.mk(title, clean(v.findtext("employer")) or "Unknown", v.findtext("url") or "",
                          town_name(places[0].split(",")[0]) if places else "", posted, "nhs", None,
                          v.findtext("description"))
            job["salary_min"], job["salary_max"] = nhs_pay(v.findtext("salary"))
            set_closing(job, ends)
            job["types"] = {NHS_TYPES[kind]} if kind in NHS_TYPES else set()
            job["remote"] = False
            # "Leeds, LS1 3EX" -> "LS1 3EX", to check the distance below.
            job["postcodes"] = [re.sub(r"\s+", " ", x.rsplit(",", 1)[1]).strip().upper() for x in places if "," in x]
            out.append(tidy(job))
        if where:
            # NHS Jobs gives some ads from further away than asked (Harrogate,
            # 13 miles from Leeds, for 10 miles). Keep an ad if one of its
            # places is within the distance, or if no place has a map point.
            self._locate(p for j in out for p in j["postcodes"])
            here = (spot["lat"], spot["lon"])
            out = [j for j in out if not [p for p in j["postcodes"] if self.points.get(p)]
                   or any(miles(here, self.points[p]) <= radius for p in j["postcodes"] if self.points.get(p))]
        return out

    def _nhs_page(self, params):
        """One page of NHS Jobs ads (XML elements), or None if it failed."""
        self.calls["nhs"] += 1
        r = self._timed("nhs", base.get, NHS_URL, params=params)
        time.sleep(1)
        if r is None or r.status_code in (401, 403, 429):
            self.stop("nhs", "no answer" if r is None else r.status_code)
            print(f"  ! NHS Jobs {'did not answer' if r is None else r.status_code} - not used for the rest of this run")
        if not r or r.status_code != 200 or b"<!ENTITY" in r.content:
            return None
        try:
            return list(ET.fromstring(r.content).iter("vacancyDetails"))
        except ET.ParseError:
            return None

    # -- Teaching Vacancies -------------------------------------------------

    def _school_list(self):
        """Every school ad from the last max_days days. Pages come newest
        first, so stop at the first page that goes back further than that.
        "Further" is the test of _school_ad: an ad has only a date, so on
        25 Dec all of 11 Dec is 14 days old. With "older than 14 days to the
        minute", the list stopped at the first ad from 11 Dec (page 39 of 44)."""
        if self.schools is not None:
            return self.schools or None
        out, ok, page, start = [], False, 1, time.monotonic()
        while self.calls["schools"] < self.limit:
            if page > 1 and time.monotonic() - start > SCHOOL_LIST_SECONDS:
                print(f"  ! Teaching Vacancies: {page - 1} pages took {SCHOOL_LIST_SECONDS // 60} minutes"
                      f" - using {len(out)} school ads")
                break
            self.calls["schools"] += 1
            r = self._timed("schools", base.get, SCHOOLS_URL, params={"page": page})
            try:
                data = r.json() if r is not None and r.status_code == 200 else None
            except ValueError:
                data = None
            if not isinstance(data, dict):
                print(f"  ! Teaching Vacancies page {page} did not load - using {len(out)} school ads")
                break
            ok = True
            rows = [x for x in data.get("data") or [] if isinstance(x, dict)]
            out += [j for j in map(self._school_ad, rows) if j]
            dates = [d for d in (parse_date(x.get("datePosted")) for x in rows) if d]
            if not rows or not (data.get("links") or {}).get("next") or (dates and (NOW - min(dates)).days > self.max_days):
                break
            page += 1
            time.sleep(0.5)
        self.schools = out if ok else []
        return out if ok else None

    def _school_ad(self, x):
        posted = parse_date(x.get("datePosted"))
        ends = closing(x.get("validThrough"))
        if posted is None or (NOW - posted).days > self.max_days or closed(ends):
            return None
        spot = x.get("jobLocation")
        spot = (spot[0] if spot else {}) if isinstance(spot, list) else spot or {}
        addr = (spot.get("address") or {}) if isinstance(spot, dict) else {}
        addr = addr if isinstance(addr, dict) else {}
        org = x.get("hiringOrganization") or {}
        box = (x.get("baseSalary") or {}).get("value") or {}
        pay = box.get("value") if isinstance(box, dict) else box
        job = base.mk(x.get("title"), clean(org.get("name") if isinstance(org, dict) else "") or "Unknown",
                      x.get("url") or "", town_name(addr.get("addressLocality") or addr.get("addressRegion")),
                      posted, "schools", None, x.get("description"))
        # Only the first line: the lines after it are pay scales ("MPS 1-6").
        first = re.split(r"[\r\n]", str(pay or ""))[0]
        job["salary_min"], job["salary_max"] = pay_range(first)
        job["pay_text"] = "" if job["salary_min"] else pro_rata_text(first) or hour_text(first, box)
        set_closing(job, ends)
        kinds = x.get("employmentType") or []
        job["types"] = {SCHOOL_TYPES[t] for t in ([kinds] if isinstance(kinds, str) else kinds) if t in SCHOOL_TYPES}
        job["remote"] = False
        job["postcode"] = re.sub(r"\s+", " ", str(addr.get("postalCode") or "").upper()).strip()
        return tidy(job)

    def _schools(self, phrase, where, radius, remote):
        if remote:
            return None
        spot = self._place(where) if where else None
        if where and not spot:
            return None
        jobs = self._school_list()
        if jobs is None:
            return None
        # No search, so keep only titles with at least half the job words.
        hits = [j for j in jobs if title_share(phrase, j["title"]) >= 0.5]
        if spot:
            self._locate(j["postcode"] for j in hits)
            hits = [j for j in hits if self.points.get(j["postcode"])
                    and miles((spot["lat"], spot["lon"]), self.points[j["postcode"]]) <= radius]
        return hits

    # -- Find an apprenticeship ---------------------------------------------

    def _apprentices(self, phrase, where, radius, remote):
        if remote or not self.apprentice_key:
            return None
        spot = self._place(where) if where else None
        if where and not spot:
            return None
        key = (spot["code"], radius) if spot else ("", 0)
        if key not in self.apprentices:
            self.apprentices[key] = self._apprentice_list(spot, radius)
        jobs = self.apprentices[key]
        if jobs is None:
            return None
        # No job words in this search, so keep only titles with at least half of them.
        return [j for j in jobs if title_share(phrase, j["title"]) >= 0.5]

    def _apprentice_list(self, spot, radius):
        """Up to 300 of the newest apprenticeships near the place."""
        params = {"PageSize": 100, "PostedInLastNumberOfDays": self.max_days, "IncludeDetails": "true"}
        if spot:
            # A national advert can be anywhere in England, so leave those out.
            params.update({"Lat": spot["lat"], "Lon": spot["lon"], "DistanceInMiles": radius,
                           "ExcludeRecruitingNationally": "true"})
        head = {**UA, "Ocp-Apim-Subscription-Key": self.apprentice_key, "X-Version": "2"}
        out, ok = [], False
        for page in (1, 2, 3):
            if self.calls["apprenticeships"] >= self.limit:
                break
            self.calls["apprenticeships"] += 1
            try:
                r = self._timed("apprenticeships", requests.get, APPRENTICE_URL, headers=head,
                                params={**params, "PageNumber": page}, timeout=TIMEOUT)
            except requests.RequestException:
                r = None
            if r is None or r.status_code in (401, 403, 429):
                self.calls["apprenticeships"] = self.limit
                print(f"  ! Find an apprenticeship {'did not answer' if r is None else r.status_code}"
                      " - not used for the rest of this run")
                break
            try:
                data = r.json() if r.status_code == 200 else None
            except ValueError:
                data = None
            if not isinstance(data, dict):
                break
            ok = True
            out += [j for j in map(self._apprentice_ad, data.get("vacancies") or []) if j]
            if page >= (data.get("totalPages") or 1):
                break
            time.sleep(1)
        return out if ok else None

    def _apprentice_ad(self, v):
        if not isinstance(v, dict):
            return None
        posted = parse_date(v.get("postedDate"))
        ends = closing(v.get("closingDate"))
        if posted is None or (NOW - posted).days > self.max_days or closed(ends):
            return None
        title = v.get("title") or ""
        if not re.search(r"apprentice", title, re.I):
            title += " (apprenticeship)"         # so the level rules see it
        addr = (v.get("addresses") or [{}])[0] or {}
        lines = [addr.get(f"addressLine{i}") for i in (1, 2, 3, 4) if addr.get(f"addressLine{i}")]
        desc = " ".join(str(v.get(k) or "") for k in ("description", "fullDescription", "trainingDescription"))
        job = base.mk(title, clean(v.get("employerName")) or "Unknown", v.get("vacancyUrl") or "",
                      lines[-1] if lines else "", posted, "apprenticeships", None, desc)
        # Only a set wage is a figure. The API gives it as a yearly wage.
        wage = v.get("wage") or {}
        amount = wage.get("wageAmount") if wage.get("wageType") == "Custom" else None
        job["salary_min"] = job["salary_max"] = amount if isinstance(amount, (int, float)) and amount >= 5000 else None
        # With no set wage, the email says which minimum wage the ad pays.
        job["pay_text"] = "" if job["salary_min"] else APPRENTICE_WAGE.get(wage.get("wageType"), "")
        set_closing(job, ends)
        job["types"] = set()
        job["remote"] = False
        return tidy(job)


PRO_RATA = re.compile(r"(?<!\w)(?:pro[ -]rata|fte|full[ -]time equivalent)(?!\w)")


def pro_rata_text(text):
    """ "£26,016.00 Annually (FTE)" -> "£26,016 pro rata". The email shows
    this full-time yearly pay, but it does not remove an ad (see pay_range).
    "" for any other text."""
    t = norm(text)
    if not PRO_RATA.search(t):
        return ""
    low, top = pay_range(PRO_RATA.sub(" ", t))
    if not low or low < 5000:
        return ""
    return f"£{int(low):,}" + (f"-£{int(top):,}" if top > low else "") + " pro rata"


def hour_text(first, box):
    """ "£13.69" with unitText "HOUR" -> "£13.69 an hour": the unit is only in
    unitText. Shown only, as with pro_rata_text: it gives no points and does
    not remove an ad (a known pay gives points also on a weak title match).
    "" for any other pay."""
    if not (isinstance(box, dict) and box.get("unitText") == "HOUR"):
        return ""
    low, top = pay_range(first + " an hour")
    return (f"£{low:.2f}" + (f"-£{top:.2f}" if top > low else "") + " an hour") if low else ""


def pay_range(text):
    """ "£28392.00 to £31157.00" -> (28392.0, 31157.0); "£12.21 an hour" ->
    (12.21, 12.21). (None, None) when there is no figure, or for a day, week,
    month or session rate, or a full-time figure for a part-time job ("pro
    rata", "FTE"): those do not compare with a yearly salary. An added part
    is not the low end: "£32.25 per hour plus £7.85 holiday pay" -> (32.25, 32.25)."""
    t = norm(text)
    if re.search(r"(?<!\w)(?:day|daily|week|weekly|month|monthly|session|sessional|pro[ -]rata|fte)(?!\w)", t):
        return None, None
    main = re.split(r"(?:(?<!\w)plus|\+)\s*£", t)[0]
    nums = [float(x.replace(",", "")) for x in re.findall(r"£\s?(\d[\d,]*(?:\.\d+)?)", main)][:2]
    if not nums:
        return None, None
    low, top = min(nums), max(nums)
    hourly = re.search(r"(?<!\w)(?:hour|hourly|hr|ph)(?!\w)", t) is not None
    if (hourly and top > 60) or (not hourly and top < 5000):
        return None, None
    return low, top


# Job families. A title is a different job when the title names a family
# here, the wanted job names a family here, and they share none: "Kitchen
# Assistant" for "healthcare assistant" (when the hospital ad text says
# "healthcare"), and also when the title has all the wanted words: "Auto
# Electrician" for "electrician", "Window Cleaner" for "cleaner" and
# "Registered Veterinary Nurse" for "registered nurse". Each family lists
# whole job phrases, not single general words, and a word that is in no
# family never stops a match: "Store Assistant" and "Customer Assistant"
# are retail, so they stay for "retail assistant".
JOB_FAMILIES = {
    "care": r"care (?:assistant|worker|giver|home|support|team leader)s?|carers?|caregivers?|healthcare|health care"
            r"|nursing (?:assistant|auxiliary|associate)s?|support workers?|hcas?|clinical support|domiciliary|personal care",
    "childcare": r"nursery|childcare|child care|early years|eyfs|pre ?school|nann(?:y|ies)|creche|childminders?",
    # School support jobs. Teaching Vacancies keeps a school ad when half of the
    # job words are in its title, so "Teaching Assistant" came to people who want
    # a "care assistant" (with "pastoral care" in the ad text) or "admin assistant".
    "school support": r"teach\w* (?:and learning )?assi\w*|learning (?:support )?assistants?|classroom assistants?"
                      r"|hltas?|lsas?|tas?|send? (?:teaching |learning |support |classroom )?assistants?"
                      r"|(?:mid ?day|lunch ?time) (?:\w+ )?(?:supervisor\w*|assistant)s?|msas?|cover supervisors?"
                      r"|(?:exam\w* )?invigilators?|(?:achievement|pupil|behaviour) (?:support )?assistants?"
                      r"|inclusion (?:support (?:assistant|worker)|assistant)s?|learning partners?|breakfast club \w+"
                      r"|after school club \w+|wrap ?around care",
    "nursing": r"(?:staff|registered|adult|general|ward|mental health|community|practice|theatre|scrub|district"
               r"|paediatric|neonatal|school) nurses?|rgn|rmn|nurse practitioners?",
    "dental": r"dental|dentists?",
    "veterinary": r"veterinary|vets? (?:nurse|receptionist|assistant|surgeon|practice|care assistant)s?|rvn",
    "kitchen": r"kitchen|catering|chefs?(?! de rang)|cooks?|commis|sous chefs?|chef de partie",
    "front of house": r"waiters?|waitress(?:es)?|waiting staff|chef de rang|bar (?:staff|person|tender)s?|bartenders?"
                      r"|front of house|baristas?",
    "cleaning": r"(?<!window )(?<!dry )(?:cleaners?|cleaning)|housekeep\w*|domestic (?:assistant|operative)s?|janitors?",
    "laundry": r"laundry|launderette|dry clean\w*",
    "outdoor cleaning": r"window clean\w*|gutter clean\w*|(?:jet|pressure) wash\w*",
    "retail": r"retail|sales assistants?|shop|stores? (?:assistant|colleague|associate|staff|manager|supervisor)s?"
              r"|customer assistants?|cashiers?|checkout|shop floor|sales floor|merchandis\w*",
    "customer service": r"customer (?:service|services|support|advisor|adviser|experience)|call cent(?:re|er)"
                        r"|contact cent(?:re|er)|service (?:advisor|adviser)s?",
    "it": r"it (?:support|technician|engineer|analyst|helpdesk|service desk|apprentice|manager)s?|ict|help ?desk"
          r"|service desk|desktop (?:support|engineer|analyst)s?|technical support|(?:1st|2nd|3rd|first|second|third) line"
          r"|systems? (?:administrator|admin|engineer|analyst)s?|network (?:engineer|administrator|technician)s?"
          r"|infrastructure|data cent(?:re|er)|database (?:administrator|admin)s?|dbas?",
    "office": r"office (?:administrator|admin|assistant|manager|junior|coordinator)s?"
              r"|admin(?:istrative|istration)? (?:assistant|officer|support|apprentice|clerk|coordinator)s?"
              r"|receptionists?|secretar(?:y|ies)|data entry|clerks?",
    "finance": r"account(?:ant|ants|ancy|s|ing)|finance|financial|payroll|tax|bookkeep\w*|audit\w*|credit control\w*"
               r"|(?:purchase|sales) ledger",
    "sales": r"sales (?:executive|representative|rep|manager|consultant|advisor|adviser|agent|negotiator|person"
             r"|coordinator)s?|business development|telesales|telemarketing|account managers?|lead generation",
    "marketing": r"marketing|social media|seo|ppc|brand (?:executive|manager|assistant)s?"
                 r"|content (?:executive|writer|marketing|creator|manager)s?|campaigns?",
    "maths": r"math(?:s|ematics)?",
    "science": r"science|physics|chemistry|biology",
    "english": r"english|literacy",
    "humanities": r"history|geography",
    "music": r"music",
    "languages": r"french|spanish|german|mfl|modern (?:foreign )?languages",
    "electrical": r"(?<!auto )(?<!vehicle )electric(?:al|ian|ians)|sparky",
    "plumbing": r"plumb(?:er|ers|ing)|heating|gas (?:engineer|safe)",
    "joinery": r"joiner(?:s|y)?|carpent(?:er|ers|ry)",
    "building": r"brick(?:layer|layers|laying|work)|plaster(?:er|ers|ing)|painters?|decorat(?:or|ors|ing)|roof(?:er|ers|ing)",
    "engineering": r"(?:mechanical|civil|structural|design|chemical|process|manufacturing|production|quality|project"
                   r"|aerospace|automotive) engineers?",
    "mechanic": r"mechanics?|(?:vehicle|motor|car|hgv|plant|bus|fleet|mobile) (?:mechanic|technician|fitter)s?"
                r"|mot (?:tester|technician)s?|tyre fitters?|(?:auto|vehicle) electricians?",
    # Driving jobs only: an "HGV Technician" mends lorries.
    "hgv": r"(?:hgv|lgv)(?! (?:technician|mechanic|fitter|driving instructor|instructor|trainer)s?(?!\w))"
           r"|class (?:1|2|one|two)|c ?\+ ?e|cat(?:egory)? c|tipper|artic",
    "delivery": r"delivery drivers?|van drivers?|couriers?|multi ?drop|parcel|last mile",
    "warehouse": r"warehouse|fork ?lifts?|flt|reach truck|counterbalance|pickers?|packers?|picking|packing|goods in",
    "bus": r"bus drivers?|coach drivers?|pcv",
    "training": r"(?:nvq|trainer|training|apprenticeship|end point|epa|skills|learning|vocational|qualifications?"
                r"|teaching) assessors?|assessor trainers?|trainer assessors?|trainers?|tutors?|learning and development"
                r"|driving instructors?",
    "insurance": r"(?:claims?|damage|motor|loss|property|insurance) assessors?|loss adjusters?|claims? handlers?",
    "health assessment": r"(?:disability|pip|health|occupational|clinical|functional|mental health|needs) assessors?"
                         r"|assessment practitioners?",
    "energy": r"(?:domestic energy|energy|epc|retrofit|heat loss) assessors?",
    "data analysis": r"data (?:analyst|analysis|analytics|insight|visuali[sz]ation|reporting)s?|insights?|analytics"
                     r"|business intelligence|bi (?:analyst|developer)s?|reporting analysts?|mi analysts?|data scien\w*",
    "data engineering": r"data engineers?|analytics engineers?|machine learning|ml engineers?|data platform"
                        r"|data architects?|etl|big data",
    "business analysis": r"business analysts?|business analysis",
    "software": r"(?:software|web|front ?end|back ?end|full ?stack|python|java|javascript|php|mobile|ios|android"
                r"|application|game) (?:developer|engineer|programmer)s?|developers?|programmers?|devops",
    "project": r"project (?:manager|coordinator|officer|lead|support|administrator)s?"
               r"|programme (?:manager|coordinator|lead)s?|delivery managers?|pmo|scrum masters?",
    "legal": r"legal|paralegals?|solicitors?|conveyanc\w*|litigation|lawyers?",
    "social work": r"social workers?|social work",
    "security": r"security (?:officer|guard)s?|door supervisors?|cctv",
}
FAMILY_RX = {name: re.compile(rf"(?<!\w)(?:{rx})(?!\w)") for name, rx in JOB_FAMILIES.items()}


def families(text):
    text = re.sub(r"\s+", " ", re.sub(r"[-/]", " ", norm(text)))
    return {name for name, rx in FAMILY_RX.items() if rx.search(text)}


def other_job(phrase, title):
    """True when the title is a different kind of job from the wanted one:
    both name a job family, and they share none."""
    want, have = families(phrase), families(title)
    return bool(want and have and not want & have)


# A job abroad. Every part of the board's place field is a foreign place
# ("Dubai", "Madrid, Spain"), or the title ends with one ("Maths Teacher -
# Earn £40k+ in Dubai", "Civil Engineer - Overseas (Middle East)"). UK places
# such as "Bishop Auckland", "Denmark Hill" and "New York, Tyne and Wear" stay,
# and in a title a place counts only after "in", "-", "(", ",", "/" or "|"
# and before the end or a mark, so "Turkey Processing Operative", "Overseas
# Sales Manager" and "Teacher - New York Primary School" stay. No UK place
# name is in the list: not Boston, Melbourne, Perth or "Ireland".
ABROAD_PLACES = (
    r"overseas|abroad|middle east|the gulf|dubai|abu dhabi|sharjah|uae|united arab emirates|saudi arabia|saudi|riyadh"
    r"|jeddah|qatar|doha|kuwait|bahrain|oman|muscat|egypt|cairo|singapore|hong kong|malaysia|kuala lumpur|thailand"
    r"|bangkok|vietnam|hanoi|ho chi minh|china|shanghai|beijing|shenzhen|japan|tokyo|south korea|seoul|taiwan"
    r"|india|bangalore|bengaluru|mumbai|delhi|hyderabad|pune|chennai|australia|sydney|perth,? (?:wa|australia)"
    r"|brisbane|new zealand|auckland|canada|toronto|vancouver|montreal|usa|united states|new york|san francisco"
    r"|los angeles|germany|berlin|munich|frankfurt|hamburg|france|paris|netherlands|amsterdam|rotterdam|belgium"
    r"|brussels|spain|madrid|barcelona|portugal|lisbon|italy|milan|switzerland|zurich|geneva|austria|vienna"
    r"|sweden|stockholm|norway|oslo|denmark|copenhagen|finland|helsinki|poland|warsaw|krakow|czech republic"
    r"|czechia|prague|hungary|budapest|romania|bucharest|greece|athens|cyprus|malta|south africa|cape town"
    r"|johannesburg|nigeria|lagos|kenya|nairobi|republic of ireland|dublin|cork, ireland|europe|asia|africa")
ABROAD_PART = re.compile(rf"(?:the )?(?:{ABROAD_PLACES})")
ABROAD_TITLE = re.compile(rf"(?:(?<!\w)in|[-(,/|])\s*(?:the )?(?:{ABROAD_PLACES})(?=\s*(?:$|[-(),/|]))")
# "Remote (UK/Europe)", "London, UK or Dublin": open to someone in the UK.
UK_TOO = re.compile(r"(?<!\w)(?:uk|u\.k|united kingdom|great britain|britain|england|scotland|wales|northern ireland"
                    r"|london|gb)(?!\w)")


def abroad(job, prefs):
    """The place in the job's place field or title end, if it is abroad and the person did not ask for it."""
    place_field, title = norm(job.get("location") or ""), norm(job["title"])
    parts = [x.strip() for x in re.split(r"[-,/|()]", place_field) if x.strip()]
    if parts and all(ABROAD_PART.fullmatch(x) for x in parts):
        place = parts[0]
    else:
        m = ABROAD_TITLE.search(title) if not UK_TOO.search(title) else None
        if not m:
            return None
        place = re.sub(r"^(?:in|[-(,/|])\s*(?:the )?", "", m.group())
    asked = norm(" ".join([prefs.get("location") or ""] + list(prefs.get("wants") or [])))
    return None if re.search(rf"(?<!\w){re.escape(place)}(?!\w)", asked) else place


# NHS Jobs gives most bank and locum pay as pounds and pence with no unit.
NHS_HOURLY = re.compile(r"\s*£\s?(\d{1,2}\.\d{2})(?:\s*(?:to|-|–)\s*£\s?(\d{1,2}\.\d{2}))?\s*")


def nhs_pay(text):
    """NHS Jobs pay. As pay_range, and also: pounds and pence from £5 to £60
    with no unit and no other words ("£14.80", "£16.40 to £19.97") is an
    hourly rate. Of 1,199 live NHS ads, 186 gave pay like this, from £12.21
    (the lowest adult wage an hour) to £55.68 (a GP). A whole figure ("£17")
    and any other words keep the pay unknown."""
    low, top = pay_range(text)
    if low is not None:
        return low, top
    m = NHS_HOURLY.fullmatch(str(text or ""))
    if not m:
        return None, None
    nums = [float(x) for x in m.groups() if x]
    return (min(nums), max(nums)) if all(5 <= x <= 60 for x in nums) else (None, None)


def internal_only(title, desc):
    """True for an ad that only the employer's own staff can apply for."""
    return bool(INTERNAL_TITLE.search(norm(title)) or INTERNAL_TEXT.search(norm(desc)))


def town_name(text):
    """ "harrogate" -> "Harrogate". A name with any capital letter stays as it is."""
    text = str(text or "").strip()
    return text.title() if text.islower() else text


# Job words that ads write as 1 word, 2 words or with "-": "Healthcare
# Assistant" and "Health Care Assistant", "Coordinator" and "Co-ordinator".
_JOIN = [("health", "care"), ("home", "care"), ("day", "care"), ("child", "care"), ("child", "minder"),
         ("book", "keep"), ("house", "keep"), ("green", "keep"), ("grounds", "keep"), ("fork", "lift"),
         ("care", "tak"), ("care", "giv"), ("copy", "writ"), ("proof", "read"), ("hair", "dress"),
         ("tele", "sales"), ("tele", "market"), ("pay", "roll"), ("sales", "person"), ("store", "person"),
         ("bar", "tend"), ("ground", "work"), ("brick", "lay"), ("key", "work"), ("lunch", "time"),
         ("mid", "day"), ("dev", "ops"), ("front", "end"), ("back", "end"), ("full", "stack"), ("e", "commerce"),
         ("e", "learning"), ("fire", "fight"), ("life", "guard"), ("handy", "m[ae]n"), ("post", "m[ae]n"),
         ("co", "ordinat"), ("re", "ablement"), ("multi", "drop")]
JOIN_RX = re.compile(r"(?<!\w)(?:" + "|".join(rf"{a}[\s-]+{b}" for a, b in _JOIN) + ")")


def joined(text):
    """The text with those job words as 1 word: "health care" is "healthcare"."""
    return JOIN_RX.sub(lambda m: re.sub(r"[\s-]+", "", m.group()), text)


def title_share(phrase, title):
    """How much of the phrase is in the title: "teaching assistant" in "SEN
    Teaching Assistant" is 1.0, in "Teacher" 0.0. The words as typed and as
    joined() both count, so "healthcare assistant" in "Health Care Assistant"
    is 1.0 too."""
    title = norm(title)
    best = 0
    for words, text in ((_words(phrase), title), (_words(joined(norm(phrase))), joined(title))):
        if words:
            best = max(best, sum(1 for w in words if _hit(w, text, words)) / len(words))
    words = _words(phrase)
    if words and all(_title_hit(w, title, words) for w in words):   # "maths teacher" in "Teacher of Mathematics"
        best = 1
    if trade_name(phrase, title):                                   # "vehicle mechanic" in "MOT Tester"
        best = 1
    return best


def miles(a, b):
    """Straight-line miles between two (latitude, longitude) points."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


# Characters that can hide or turn text: line breaks and other control
# characters, zero-width spaces and right-to-left marks. A job board's
# "&#10;" could put a false line, such as a false unsubscribe link, into
# the plain-text email. Not the zero-width joiner (U+200D): emoji use it.
CONTROL = re.compile(r"[\x00-\x1f\x7f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# The longest title, company and place in an email. 12 very long titles made
# the email longer than Gmail shows (about 102 KB), so the unsubscribe link
# was hidden.
CUT = {"title": 150, "company": 80, "location": 80}


def safe_url(url):
    """The link if it is an http or https link with no line break, quote,
    angle bracket or backslash, else "". Not "javascript:" or "data:". A
    plain space becomes %20, as a browser does."""
    url = str(url or "").strip().replace(" ", "%20")
    return url if re.fullmatch(r"(?i)https?://[^\s\"'<>\\]+", url) else ""


def tidy(job):
    """fetch.clean() decodes only a few HTML codes. Decode the rest, so a title
    shows "–" and not "&ndash;". render() escapes everything again. Also
    removes CONTROL characters, cuts long fields (CUT), and drops an unsafe
    link (safe_url), so that pick_jobs() leaves the ad out."""
    for k in ("title", "company", "location", "desc"):
        text = re.sub(r"\s+", " ", CONTROL.sub(" ", unescape(job.get(k) or ""))).strip()
        if k in CUT and len(text) > CUT[k]:
            text = text[:CUT[k]].rsplit(" ", 1)[0].rstrip(" ,-–·") + "…"
        job[k] = text
    job["url"] = safe_url(job.get("url"))
    return job


def reed_date(value):
    """A Reed date: dd/mm/yyyy ("23/12/2026"), which parse_date would read
    wrongly. An ISO date ("2026-12-23") is read too. Returns a UTC datetime
    (midnight for dd/mm/yyyy), or None for no date or a bad date ("31/02/2026",
    "soon")."""
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)", str(value or ""))
    if not m:
        return parse_date(value) if isinstance(value, str) else None
    try:
        return datetime(int(m[3]), int(m[2]), int(m[1]), tzinfo=timezone.utc)
    except ValueError:
        return None


def days_ago(when):
    """Whole days from a date to today, in calendar days (UTC), so an ad from
    23:00 yesterday is 1 day old, not 0. Up to 1 day ahead counts as today
    (clocks differ). None for no date, or a bad one (more than 1 day ahead)."""
    if not isinstance(when, datetime):
        when = parse_date(when)
    try:
        if when is None or when > NOW + timedelta(days=1):
            return None
        return max(0, (NOW.date() - when.astimezone(timezone.utc).date()).days)
    except (OverflowError, TypeError, ValueError):
        return None


def closing(value):
    """When an ad closes, in UK time: (the last day to apply, the closing
    time on that day or None, the moment it closes or None).
    - A date only ("2027-01-04", or Reed's "04/01/2027"): all of that day.
    - A date and a time ("2027-01-29T09:00:00+00:00"): that day, up to 9am.
      23:59 or later is the end of the day, so no time is shown.
    - Midnight ("2027-01-29T00:00:00"): the start of 29 January, so the last
      day is 28 January. If the job board meant the end of the day, the email
      shows a day too early, never a day too late.
    (None, None, None) for no date or a bad date."""
    text = str(value or "").strip()
    if re.match(r"\d{1,2}/\d{1,2}/\d{4}", text):
        when = reed_date(text)
        return (when.date(), None, None) if when else (None, None, None)
    when = parse_date(text) if text else None
    if when is None:
        return None, None, None
    # parse_date reads a bad time ("2019-08-24T:14:15") as the date alone.
    if not re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text):
        return when.date(), None, None
    # A time with no zone ("2027-06-30T09:00:00") is a UK time. parse_date
    # reads it as UTC, which is 1 hour late in summer.
    if not re.search(r"(?:Z|[+-]\d{2}(?::?\d{2})?)$", text):
        when = when.replace(tzinfo=UK)
    try:
        local = when.astimezone(UK)
    except (OverflowError, ValueError):
        return None, None, None
    if (local.hour, local.minute) == (0, 0):
        return local.date() - timedelta(days=1), None, when
    if (local.hour, local.minute) >= (23, 59):
        return local.date(), None, when
    return local.date(), clock_text(local), when


def clock_text(t):
    """9am, 5:30pm, midday (the GOV.UK style)."""
    if (t.hour, t.minute) == (12, 0):
        return "midday"
    return f"{t.hour % 12 or 12}{f':{t.minute:02d}' if t.minute else ''}{'am' if t.hour < 12 else 'pm'}"


# The email goes out soon after the run (06:47 UTC), and people read it some
# time later. So an ad that closes less than CLOSE_LEAD after the run is left
# out: "closes today at 9am" is no use in an email that is read at 10am. An
# ad that closes at midday stays, with "closes today" in bold: some
# applications are short, and the person can decide.
CLOSE_LEAD = timedelta(hours=3)


def closed(ends):
    """True when the closing date from closing() has gone, or when its closing
    time is less than CLOSE_LEAD away."""
    day, _, moment = ends
    return day is not None and (day < TODAY or (moment is not None and moment <= NOW + CLOSE_LEAD))


def set_closing(job, ends):
    job["closes"] = ends[0].isoformat() if ends[0] else None
    job["closes_time"] = ends[1]


def jobs_for(prefs, searcher):
    found = []
    for phrase in prefs["wants"]:
        if not prefs.get("remote_only"):        # Where was "Remote": no office jobs
            found += searcher.search(phrase, prefs["location"], prefs["radius"])
        if prefs["remote"]:
            found += searcher.search(phrase, "", 0, remote=True)
    return found


# ----------------------------------------------------------------------------
# scoring - simple and readable on purpose
# ----------------------------------------------------------------------------

def _words(text):
    return [w for w in re.findall(r"[a-z0-9+#]+", norm(text)) if len(w) > 1]


# A longer word can be the start of a word, but not of these other words:
# "nurse" is not "nursery", so a school nursery ad does not go to a person
# who wants "staff nurse". If the wanted job also has the longer word
# ("nursery nurse"), "nurse" still finds "nursery", as before. The others:
# "design" is not "designated" ("Designated Safeguarding Lead" is in many
# school ads), "account" is not "accountable", "product" is not
# "production" or "productivity", "mechanic" is not "mechanical", and
# "nursey" is a typo of "nursery". Not "office" and "officer": an
# "Administration Officer" is a good ad for "office administrator".
NOT_AFTER = {"nurse": "ry|ries|y", "design": "at", "account": "ab", "product": "ion|iv", "mechanic": "al"}


def _hit(word, text, also=()):
    """Is the word in the text? Short words must be whole words ("java" is not
    "JavaScript", "it" is not "Italian", "data" is not "database"). Longer
    words can be the start of a word ("analyst" finds "analysts"), but not
    as NOT_AFTER says. also: the other words of the wanted job."""
    end = r"(?:s|es)?(?!\w)" if len(word) <= 4 else ""
    if word in NOT_AFTER and not any(w != word and w.startswith(word) for w in also):
        end = rf"(?!{NOT_AFTER[word]})"
    if word in ("internship", "apprenticeship"):   # also finds "Intern", "Apprentice"
        word, end = word[:-4], r"(?:s|ships?)?(?!\w)"
    return re.search(rf"(?<!\w){re.escape(word)}{end}", text) is not None


# A school subject with 2 names in job titles: "Teacher of Mathematics" and
# "Mathematics Teacher" are "maths teacher" jobs, and "Maths Teacher" is a
# "mathematics teacher" job. Only in a title, and only when the title then
# has all the wanted words: "Head of Mathematics" is not a close match for
# "maths teacher", and "Teacher of Mathematics" is not one for "head of maths".
# Also the names of special needs work: "SEND Teaching Assistant" and "Special
# Needs Teaching Assistant" are "SEN teaching assistant" jobs ("sen" is a short
# word, so it must be a whole word, and "send" is not "sen"), and a "SENDCo"
# is a "SENCO". Not in an ad text: "send" there is often "send your CV".
# In Scotland the name is "ASN" (additional support needs), and in Wales "ALN"
# (additional learning needs): an "Additional Support Needs Assistant" is an
# "ASN assistant" job.
_SPECIAL = r"special (?:educational )?needs?"
SAME_IN_TITLE = {"maths": "mathematics", "math": "mathematics", "mathematics": "maths?",
                 "sen": rf"send|{_SPECIAL}", "send": rf"sen|{_SPECIAL}", "senco": r"sendcos?", "sendco": r"sencos?",
                 "asn": r"additional support needs?", "aln": r"additional learning needs?"}


def _title_hit(word, title, also=()):
    """_hit(), or the other name in SAME_IN_TITLE as a whole word."""
    return _hit(word, title, also) or (
        word in SAME_IN_TITLE and re.search(rf"(?<!\w)(?:{SAME_IN_TITLE[word]})(?!\w)", title) is not None)


# Trade names: the same job under another name in a title. Each line is a
# wanted job (the whole phrase as typed) and the title names of that job:
# "FLT Driver" is a "forklift driver" job, and "Vehicle Technician", "MOT
# Tester" and "Motor Mechanic" are "vehicle mechanic" jobs. A title with one
# of the names is a full title match. Whole phrases, in the title only. Not
# "technician" alone (a lab, IT, dental or pharmacy technician is not a
# mechanic), not "Heavy Vehicle Technician", "Forklift Engineer" or
# "Forklift Trainer". HGV names (Class 1, LGV 1, Cat CE) are not here: in a
# test, more Class 1 ads pushed a good "HGV 1 Driver" ad out of a full email.
_NOT_TRAINER = r"(?! (?:trainer|instructor|assessor|mentor)s?(?!\w))"
# Names of RE (religious education) in a title: "Religious Studies",
# "Philosophy, Religion & Ethics", "RS", and in Scotland "RPE" and "RMPS".
# "re" only as a word: not "Re-advertised", "Re: maternity cover", "We're" or
# "RES". Not "PRE" ("Pre-School") and not "RSE" (sex education).
_RE_WANT = r"re|rs|rpe|rmps|religious (?:education|studies)"
_RE_NAME = (r"(?<!['\u2019])re(?![-:'\u2019])(?!\s*advert)|rs|rpe|rmps|religious (?:education|studies)"
            r"|religious,? (?:and )?moral|philosophy,? (?:and |& )?religion|religion,? (?:and |& )?philosophy")
# Guards for the job families below: words in a title that make it a
# different job. Whole words only.
_JOB_LEAD = (r"trainers?|tutors?|assessors?|lecturers?|teachers?|instructors?|recruit\w*|consultants?|managers?"
             r"|coordinators?|co-ordinators?|officers?|advis[eo]rs?|lead|leads|leaders?|supervisors?|directors?"
             r"|coach(?:es)?|mentors?")
# Care: a care job for children, pupils or animals, a job in a shop, salon or
# garden, a foster carer, or a carers' support worker.
_CARE_NOT = (rf"{_JOB_LEAD}|educators?|administrators?|schedulers?|nurses?|deputy|customers?|clients?|guests?|animals?|pets?"
             r"|dogs?|kennels?|cattery|veterinary|vets?|equine|horses?|child\w*|bab(?:y|ies)|nursery|early years"
             r"|wrap[- ]?around|breakfast club|after[- ]?school|holiday (?:club|camp|scheme)s?|play(?:worker|leader)?s?"
             r"|mid[- ]?day|lunch[- ]?time|day ?care|skin|hair|nails?|beauty|foot|eye|optical|grounds?|gardeners?"
             r"|gardening|foster\w*|young|youth|sen|send|school(?! leavers?)|schools|pupils?|classroom|pastoral|primary"
             r"|carers?'? (?:support|centre|center|liaison|champions?|services?|hub|network|engagement|assessments?)")
_HCSW_NOT = rf"{_JOB_LEAD}|educators?|practice development"
# Early years: a plant nursery, and lead, teacher and trainer posts ("EYFS
# Lead Practitioner" is a senior teacher).
_EY_NOT = rf"{_JOB_LEAD}|plant|garden\w*|horticultur\w*|trees?|specialist"
# Lunchtime school jobs: a title that also names another job ("Teaching
# Assistant/MSA", "Kitchen Assistant / Midday Supervisor") or another place
# ("Lunchtime Bar Supervisor", "Lunchtime Assistant - Care Home").
_MID = r"mid[- ]?day|lunch[- ]?time"
_MID_NOT = (r"teach\w*|tas?|lsas?|hltas?|learning|pastoral|kitchen|catering|cooks?|chefs?|cleaner|cleaning|caretaker"
            r"|site|bar|restaurant|cafe|canteen|club|wrap[- ]?around|breakfast|after[- ]?school|admin\w*|receptionist"
            r"|office|clerk|retail|shop|store|customer|motorway|hotel|pub|waiting|waiter|waitress|nurse|hospital|ward"
            r"|care home|analyst|legal|contracts?|commercial|engineer|developer|trainer|recruit\w*|consultant|manager"
            r"|medical|secretar\w*|staffing|clinic\w*|patients?|surgery|dental|pharmacy|gp|nhs")
# "CDP" is also a "Customer Data Platform", "Carbon Disclosure Project" and
# other jobs.
_CDP_NOT = (r"data|analyst|analytics|engineer|developer|specialist|consultant|architect|marketing|crm|platform"
            r"|customer|carbon|climate|sustainability|esg|disclosure|environmental|reporting|salesforce|adobe"
            r"|software|product|implementation|programme|project|community|development|clinical|practitioner"
            r"|trainer|recruit\w*|manager")
_CLEAN_NOT = (rf"{_JOB_LEAD}|window|gutter|carpet|upholstery|car (?:cleaners?|wash\w*)|vehicles?|valet\w*|dry|oven"
              r"|drain|pressure|jet|chimney|pool|street|road|sewer|abuse|violence|energy|gas|heating|electric\w*"
              r"|plumb\w*|engineers?|installers?|appliances?|sales|franchise|self[- ]employed")
TRADE_NAMES = [(re.compile(want), re.compile(names)) for want, names in [
    (r"(?:fork[- ]?lift|flt)(?: truck)? (?:driver|operator)s?",
     rf"(?<!\w)(?:fork[- ]?lift|flt)(?: truck)? (?:driver|operator)s?(?!\w){_NOT_TRAINER}"),
    (r"(?:(?:motor|car|vehicle|motor vehicle|light vehicle) )?mechanics?|(?:(?:motor|light|car) )?vehicle technicians?",
     r"(?<!\w)(?:(?:motor|car|mobile|vehicle|motor vehicle|light vehicle) mechanics?"
     r"|(?<!heavy )(?<!goods )(?<!commercial )(?:(?:motor|light|car) )?vehicle technicians?"
     r"|automotive technicians?|mot (?:tester|technician)s?)(?!\w)"),
    # Short forms, both ways: a "TA" is a "Teaching Assistant", and an "LSA"
    # (Learning Support Assistant) does the same work. An "HLTA" (Higher Level
    # Teaching Assistant) is a teaching assistant job, but a plain TA job is not
    # an HLTA job. "HCA" is "Healthcare Assistant" (not "HCA Healthcare", a
    # hospital group) and "ODP" "Operating Department Practitioner". Not a
    # trainer of teaching assistants ("Teaching Assistant Course Tutor"), and
    # not a "Talent Acquisition (TA)" job.
    (r"(?:ta|teaching assistant|lsa|learning support assistant)s?",
     r"^(?!.*(?<!\w)(?:trainer|consultant|assessor|lecturer|recruiter|talent|business partner"
     r"|(?:course|apprenticeship|qualification) tutor)s?(?!\w)).*?"
     r"(?<!\w)(?:tas?|teaching assistants?|lsas?|learning support assistants?|hltas?|higher level teaching assistants?)(?!\w)"),
    (r"(?:hlta|higher level teaching assistant)s?", r"(?<!\w)(?:hltas?|higher level teaching assistants?)(?!\w)"),
    (r"(?:hca|health ?care assistant)s?", r"(?<!\w)(?:hcas?(?!\w)(?! healthcare)|health ?care assistants?(?!\w))"),
    (r"(?:odp|operating department practitioner)s?", r"(?<!\w)(?:odps?|operating department practitioners?)(?!\w)"),
    # One way only: "RGN" finds "Registered (General) Nurse", "RMN" "(Registered)
    # Mental Health Nurse" and "GP" "General Practitioner". In a title "RGN" and
    # "RMN" are often what the job asks for ("Care Home Manager (RGN)"): in a
    # test "registered nurse" then found that manager ad and pushed 2 good nurse
    # ads out of a full email. "GP" is often the place ("Paramedic (GP)",
    # "Clinical Pharmacist - GP"), so "general practitioner" does not find "GP".
    # Not an RMN or learning disability nurse post for "RGN", and no lecturer.
    (r"rgns?", r"^(?!.*(?<!\w)(?:rmns?|rnlds?|lecturers?)(?!\w)).*?(?<!\w)registered (?:general )?nurses?(?!\w)"),
    (r"rmns?", r"^(?!.*(?<!\w)lecturers?(?!\w)).*?(?<!\w)(?:registered )?mental health nurses?(?!\w)"),
    (r"gps?", r"(?<!\w)general practitioners?(?!\w)"),
    # "PA" is "Personal Assistant", both ways. Not "Physician Associate (PA)",
    # "Personal Adviser (PA)", "Production Assistant (PA)", a "PA System" or a
    # sound engineer, "10 PAs" (programmed activities) or a sum ("£24,000 pa",
    # "£24,000 (FTE) pa").
    (r"(?:pa|personal assistant)s?",
     r"^(?!.*(?:physicians?'? (?:associate|assistant)|anaesthesia associate|personal advis[eo]r|production assistant"
     r"|(?<!\w)(?:sound|audio)(?!\w)|(?<!\w)pa (?:system|hire)s?(?!\w))).*?"
     r"(?<!\w)(?:(?<!\d )(?<!\dk )(?<!\) )pas?|personal assistants?)(?!\w)"),
    # RE teacher: "Teacher of Religious Studies" and "Religious Studies
    # Teacher" are "RE teacher" jobs, and "Teacher of RE" is a "religious
    # studies teacher" job. Only with "teacher" in the title: "Head of
    # Religious Studies" is not a close match, as for "Head of Mathematics".
    (rf"(?:{_RE_WANT}) teachers?|teachers? of (?:{_RE_WANT})",
     rf"^(?=.*(?<!\w)teachers?(?!\w)).*(?<!\w)(?:{_RE_NAME})(?!\w)"),
    # Job families with more than one name: a name finds the others in a
    # title, with the guards above. Care: "care assistant" and "care worker"
    # find "Carer", "Care Assistant", "Care Worker" and "Care and Support
    # Worker". One way only for "carer": in a test, "Care Assistant" ads for
    # "carer, support worker" pushed a good "Carer" ad out of a full email.
    # Not "support worker" alone: that is also a school, family, peer or IT
    # support job.
    (r"(?:care assistant|care worker)s?",
     rf"^(?!.*(?<!\w)(?:{_CARE_NOT})(?!\w)).*?(?<!\w)(?:carers?|care (?:assistant|worker)s?"
     r"|care (?:and |& )?support workers?)(?!\w)"),
    # "Healthcare Support Worker" is the NHS name of a healthcare assistant.
    (r"(?:hca|health ?care assistant)s?",
     rf"^(?!.*(?<!\w)(?:{_HCSW_NOT})(?!\w)).*?(?<!\w)(?:health ?care support workers?|hcsws?)(?!\w)"),
    (r"(?:health ?care support worker|hcsw)s?",
     rf"^(?!.*(?<!\w)(?:{_HCSW_NOT})(?!\w)).*?(?<!\w)(?:hcas?(?!\w)(?! healthcare)|health ?care assistants?(?!\w))"),
    # Early years: "Nursery Nurse", "Nursery Practitioner", "Early Years
    # Practitioner", "Early Years Educator", "EYFS Practitioner" and "EYP". An
    # "EYE" (Early Years Educator) only as the wanted job: "Eye" in a title
    # is an eye clinic. "Nursery Assistant" and "Early Years Assistant" are
    # the same job, but not a practitioner job.
    (r"(?:nursery (?:nurse|practitioner)|early years (?:practitioner|educator)|eyfs practitioner|eyp|eye)s?",
     rf"^(?!.*(?<!\w)(?:{_EY_NOT})(?!\w)).*?(?<!\w)(?:nursery (?:nurse|practitioner)s?|early years (?:practitioner"
     r"|educator)s?|eyfs\)? practitioners?|eyps?)(?!\w)"),
    (r"(?:nursery|early years) assistants?",
     rf"^(?!.*(?<!\w)(?:{_EY_NOT})(?!\w)).*?(?<!\w)(?:nursery|early years|eyfs\)?) assistants?(?!\w)"),
    # Lunchtime school jobs: "Midday Supervisor", "Midday Supervisory
    # Assistant" (MSA, MDSA), "Midday Assistant", "Lunchtime Supervisor".
    # "MSA" only in a title, with no medical word: as a wanted job it can
    # also be a medical secretary or support assistant.
    (rf"(?:(?:{_MID}) (?:supervisor|supervisory assistant|supervisor assistant|assistant)|mdsa)s?",
     rf"^(?!.*(?<!\w)(?:{_MID_NOT})(?!\w)).*?(?<!\w)(?:(?:{_MID}) (?:(?:welfare|support|care|play|activity) )?"
     r"(?:supervisor|supervisory assistant|supervisor assistant|assistant)s?|mdsas?|msas?)(?!\w)"),
    # "KP" is a "Kitchen Porter" (not "KP Snacks", a company, or a nursery
    # "Key Person (KP)").
    (r"(?:kitchen porter|kp)s?",
     r"^(?!.*(?<!\w)(?:kp (?:snacks|nuts)|key persons?|nursery|trainer|recruit\w*|consultant|manager)(?!\w)).*?"
     r"(?<!\w)(?:kitchen porters?|kps?)(?!\w)"),
    # "CDP" is a "Chef de Partie".
    (r"(?:chef de partie|cdp)s?",
     rf"^(?!.*(?<!\w)(?:{_CDP_NOT})(?!\w)).*?(?<!\w)(?:chefs? de partie|cdps?)(?!\w)"),
    # Cleaning: "Cleaner", "Cleaning Operative", "Cleaning Assistant",
    # "Domestic Assistant", "Domestic Operative" and a "Domestic" alone
    # ("Relief Domestic", "Facilities Assistant (Domestic)"). Not a "Domestic
    # Electrician", "Plumber - Domestic" or "Domestic Abuse Worker", and not a
    # window, carpet, car, dry or oven cleaner.
    (r"(?:cleaner|cleaning operative|cleaning assistant|domestic assistant|domestic operative|domestic)s?",
     rf"^(?!.*(?<!\w)(?:{_CLEAN_NOT})(?!\w)).*?(?:(?<!\w)(?:cleaners?|cleaning (?:operative|assistant)s?"
     r"|domestic (?:assistant|operative)s?)(?!\w)"
     r"|^(?:(?:relief|bank|ward|hospital|school|senior|casual|part[- ]time|full[- ]time) )?domestics?"
     r"(?=\s*(?:$|[-\u2013(),/|:]))|(?<!\w)facilities assistants?[\s\-\u2013(]*(?:relief |bank )?domestic(?!\w))"),
]]


def trade_name(phrase, title):
    """Is the title one of the TRADE_NAMES of the wanted job? title: norm()."""
    want = re.sub(r"\s+", " ", norm(phrase)).strip()
    return any(w.fullmatch(want) and t.search(title) for w, t in TRADE_NAMES)


# "it" and "hr" are also everyday words ("it is", "37.5 hrs"), so they count
# only in capitals, or as "Human Resources". Else "IT support" found any
# "Support" title and "HR assistant" any "Assistant" title, because the ad
# text had "it" or "hrs" in it. A title can also have "It", "Hr" or "ICT"
# ("1st Line It Technician", "ICT Technician"), but not "It's" or "18 Hrs".
# Not "ICT" in an ad text: a school ad names ICT as a subject.
CAPS_WORDS = {
    "it": (re.compile(r"(?<![A-Za-z0-9])IT(?![A-Za-z0-9])"),
           re.compile(r"(?<![A-Za-z0-9])(?:IT|It|ICT|Ict)(?![A-Za-z0-9'\u2019])")),
    "hr": (re.compile(r"(?<![A-Za-z0-9])HR(?![A-Za-z0-9])|(?i:human resources)"),
           re.compile(r"(?<![A-Za-z0-9])(?:HR|Hr)(?![A-Za-z0-9])|(?i:human resources)")),
}
# Other short forms are everyday text too. "pa" is "per annum" ("£24,000 pa"),
# "re" is in "we're" and "re-advertised", and "pa", "ta" and "pe" are the cut
# end of a long ad text ("how these will be ta"). So "PA", "TA", "PE", "OT"
# and "RE" (religious education) count in an ad text only in capitals, and not
# after a sum ("£24,000 PA", "10 PAs": programmed activities). A title can
# also have "Pa", "Ta", "Pe", "Ot" or "Re", but not "We're", "Re-advertised",
# "Re Advert" or "RES".
_NOT_SUM = r"(?<!\d)(?<!\d )(?<!\dk)(?<!\dk )"
_NOT_RE = r"(?![A-Za-z0-9'\u2019:-])(?!\s*(?i:advert))"
CAPS_WORDS.update({
    "pa": (re.compile(rf"(?<![A-Za-z0-9]){_NOT_SUM}PAs?(?![A-Za-z0-9@])"),
           re.compile(rf"(?<![A-Za-z0-9]){_NOT_SUM}(?:PA|Pa)s?(?![A-Za-z0-9@])")),
    "ta": (re.compile(r"(?<![A-Za-z0-9])TAs?(?![A-Za-z0-9])"), re.compile(r"(?<![A-Za-z0-9])(?:TA|Ta)s?(?![A-Za-z0-9])")),
    "pe": (re.compile(r"(?<![A-Za-z0-9])PE(?![A-Za-z0-9])"), re.compile(r"(?<![A-Za-z0-9])(?:PE|Pe)(?![A-Za-z0-9])")),
    "ot": (re.compile(r"(?<![A-Za-z0-9])OTs?(?![A-Za-z0-9])"), re.compile(r"(?<![A-Za-z0-9])(?:OT|Ot)s?(?![A-Za-z0-9])")),
    "re": (re.compile(rf"(?<![A-Za-z0-9'\u2019])RE{_NOT_RE}"), re.compile(rf"(?<![A-Za-z0-9'\u2019])(?:RE|Re){_NOT_RE}")),
})
# A wanted "GP" alone is a doctor's job, but in an ad text "GP" is mostly a
# staff benefit ("24/7 online GP service") in ads for other jobs. So "GP"
# alone counts only in a title. In a longer wanted job ("GP receptionist") GP
# in the text is the place of work, so there it counts as before.
ALONE_TITLE_ONLY = {"gp"}
# "Our state-of-the-art labs" is not "art".
NOT_PHRASE = {"art": re.compile(r"state[- ]of[- ]the[- ]art(?!\w)")}


def _text_hit(word, text, raw, title=False, also=()):
    """_hit() for an ad text or title: text is norm(raw)."""
    if not title and word in ALONE_TITLE_ONLY and also and all(w == word for w in also):
        return False
    if word in CAPS_WORDS:
        return CAPS_WORDS[word][title].search(raw) is not None
    if word in NOT_PHRASE:
        text = NOT_PHRASE[word].sub(" ", text)
    return _hit(word, text, also)


def left_out_rx(term):
    """The pattern for a word or phrase to leave out: whole words, and the
    last word also as a plural. A space and "-" are the same. "night shifts"
    finds "Night Shift" and "Night-Shift"; "agency" finds "Agencies"; "sales"
    does not find "Salesperson" or "Sale" (a town)."""
    words = [w for w in re.split(r"[\s-]+", singular(term)) if w]
    last = words.pop()
    if re.search(r"[b-df-hj-np-tv-z]y$", last):          # agency, agencies
        last = re.escape(last[:-1]) + "(?:y|ies)"
    else:
        last = re.escape(last) + "(?:s|es)?"
    return r"(?<!\w)" + r"[\s-]+".join([re.escape(w) for w in words] + [last]) + r"(?!\w)"


# Ads that cost the job seeker money or pay only commission: pay-to-train bait
# ("our course costs £2,995, finance available"), a fee for the job ("a £45
# registration fee is taken from your first wage"), a paid starter kit, and
# commission-only selling. A hidden real ad is never seen, so every rule asks
# for THE APPLICANT to pay, or for commission with no basic pay, and stays
# quiet when the money is a duty ("collect course fees from students",
# "pay the licence fees from the client account") or the employer pays ("we
# pay your DBS", "no course fees", "training fee of £2,000 paid by us").
# Honest chair or desk rent ("rent a chair for £150 a week") is not marked.

# Things nobody should pay for to get a job.
_FOR = (r"(?:course|training|programme|diploma|bootcamp|academy|certificate|certification|qualification"
        r"|exam|licen[cs]e|registration|enrolment|enrollment|admin|administration|processing|application"
        r"|placement|interview|assessment|evaluation|induction|onboarding|compliance|medical|vetting|dbs|background"
        r"|criminal record|id|badge|uniform|hi-vis|ppe|kit|starter|laptop|headset|equipment)(?:s|es)?(?!\w)")
_WHAT = rf"(?<!\w){_FOR}(?:(?:,\s*|\s+and\s+|\s*&\s*|\s+)(?:[a-z+]+\s+)?(?<!\w){_FOR})*"
_FEE = r"(?:fees?|charges?|costs?|deposits?)(?!\w)"
_ADJ = r"(?:(?:a|an|one-off|one off|small|refundable|non-refundable|upfront|up-front|initial|nominal|single)\s+)*"
# An amount that is not a wage: not "£25k", "£12 per hour", "£300 a day", "£24,000 basic".
_MONEY = (r"£\s?\d[\d,]*(?:\.\d\d)?(?![\d,.]*\s*(?:k\b|\+|per |an? (?:hour|day|week|month|year)|p/?h\b|pa\b"
          r"|pro rata|salary|basic|ote|(?:-|to)\s*£))")
_NOT_PAY = r"(?:(?!\b(?:work|earn|earning|paid|pay|salary|wage|rate)\b)[^.£])"

APPLICANT_PAYS = re.compile(
    # "course fee £1,250", "registration and medical fee of £295", "course costs £2,995"
    rf"{_WHAT}\s+(?:\w+\s+)?{_FEE}\s*(?:of|is|:|-|at|just|only|=)?\s*{_MONEY}"
    # "£35 administration charge", "a £45 registration, DBS and PPE fee"
    rf"|{_MONEY}\s+{_ADJ}{_WHAT}\s+(?:and\s+[a-z]+\s+)?{_FEE}"
    # "their own SIA course (£220)", "our assessment (£149)", "a background check (£35)"
    rf"|(?<!\w)(?:our|own|your|their|a)\s+(?:[a-z0-9+-]+\s+){{0,4}}?{_WHAT}[^.()]{{0,15}}\(\s*{_MONEY}\s*(?:\)|,|(?:course )?fee)"
    # "evaluation challenge (£99 fee)", "(£149 course fee, payable before your start date)"
    rf"|\(\s*{_MONEY}\s+(?:\w+\s+)?fee(?!\w)"
    # "forklift licence in just 3 days for £399", "buy your starter kit for £49"
    rf"|{_WHAT}{_NOT_PAY}{{0,40}}?(?<!\w)for (?:just |only )?{_MONEY}"
    # "course fee payable in monthly instalments", "fee payable before your start date"
    rf"|{_WHAT}\s+(?:and\s+[a-z]+\s+)?{_FEE}\s+(?:is |are )?payable"
    # "candidates pay a one-off processing and admin fee", "you must pay £60 for your DBS",
    # "applicants must pay for a background check", "candidates cover the cost of their own SIA course"
    r"|(?<!\w)(?:you|you'll|candidates?|applicants?|trainees?|recruits?|new starters?|successful applicants?)"
    r"\s+(?:will\s+|must\s+|need\s+to\s+|have\s+to\s+|are\s+(?:required|expected|asked)\s+to\s+"
    r"|should\s+|are\s+responsible\s+for\s+)*"
    r"(?:pay(?:ing)?|cover(?:ing)?\s+the\s+costs?\s+of|the\s+costs?\s+of|purchase|buy)\s+"
    rf"(?:{_MONEY}|(?:a|an)\s+(?:[a-z,-]+\s+){{0,5}}?{_FEE}|(?:your|their)\s+(?:own\s+)?(?:[a-z]+\s+){{0,2}}?{_FEE}"
    rf"|{_WHAT}\s+{_FEE}|for\s+(?:your|their|a|an|the)\s+(?:own\s+)?(?:[a-z]+\s+){{0,3}}?{_WHAT}"
    rf"|(?:your|their)\s+own\s+(?:[a-z]+\s+){{0,3}}?{_WHAT})"
    # A sentence that starts with an order to pay: "Pay a one-off £250 training fee", "Pay for your
    # own basic DBS", "Pay for our accelerated AAT and ACCA course", "Buy your starter kit"
    rf"|^(?:pay|buy|purchase)\s+(?:{_ADJ}(?:[a-z,-]+\s+){{0,4}}?{_MONEY}\s+(?:upfront|up front|(?:{_ADJ}{_WHAT}\s+)?{_FEE}"
    rf"|(?:for|towards)\s+(?:your|a|an|the|our)\s+(?:[a-z0-9+-]+\s+){{0,5}}?{_WHAT})(?!\w)|{_ADJ}{_WHAT}\s+{_FEE}"
    rf"|for\s+(?:your\s+own|our)\s+(?:[a-z0-9+-]+\s+){{0,5}}?{_WHAT}|your\s+(?:own\s+)?{_WHAT})"
    # "Enhanced DBS also required at your own cost", "uniform must be purchased (£25)"
    rf"|{_WHAT}[^.]{{0,40}}?(?:at|from) your own (?:cost|expense|pocket)"
    rf"|{_WHAT}\s+(?:must|needs to|has to|will need to|should) be (?:purchased|bought|paid for)"
    # "a £40 training charge is taken from your first wage"
    rf"|(?:{_WHAT}|{_MONEY})[^.]{{0,60}}?(?:fee|charge|cost)[^.]{{0,40}}?(?:taken|deducted|recovered|withheld)"
    r" (?:from|out of) your (?:first )?(?:wages?|pay|payslip|salary|payments?|earnings)"
    # Paid starter kits and deposits: "starter kit just £149", "small starter pack investment",
    # "small refundable deposit for your laptop", "minimum deposit of £200 required to start"
    rf"|starter (?:kit|pack)s?[^.]{{0,20}}?(?:{_MONEY}|investment)"
    rf"|(?<!\w)(?:small|initial|minimum|upfront|refundable)\s+(?:refundable\s+|initial\s+)?(?:{_MONEY}\s+)?(?:investment|deposit|top-up)"
    r"[^.]{0,40}?(?:required|needed|to start|to unlock|to open your|for your)"
    r"|top-up required"
    # Pay-to-train sold on credit: "our accredited online training programme (flexible payment plans available)"
    rf"|(?<!\w)our\s+(?:[a-z0-9+-]+\s+){{0,5}}?{_WHAT}[^.]{{0,60}}?"
    r"(?:payment plans?|finance(?: plans?| options?)?|instalments?)(?: are| is)? available")

# A sum over £5,000 is often someone else's ("tuition fees of £9,250"), but
# not when it is sold on credit or with a job promise: "the course costs
# £5,495 with finance available". With a job promise, "learners" are the
# reader too: "our course costs £395 and every learner gets a guaranteed job
# interview with a local warehouse". The Disability Confident "guaranteed
# interview scheme" is not a job promise.
ON_CREDIT = re.compile(r"(?<!\w)(?:finance (?:available|options?|plans?)|payment plans?|instalments?|interest[- ]free"
                       r"|spread the cost)(?!\w)|£\s?\d[\d,.]*\s*(?:a|per) month")
JOB_PROMISE = re.compile(r"(?<!\w)(?:guarantee[ds]?|promised?) (?:you )?(?:a |an )?(?:(?:job|placement|employment)(?!\w)"
                         r"|(?:job )?interview (?:with|at) )|(?<!\w)(?:job|placement|employment) guarantee")
# A franchise is a business to buy, not a job: "Franchise fee £9,950".
FRANCHISE = re.compile(r"(?<!\w)franchise (?:fee|investment|cost|price|package)s?\s*(?:of|is|:|-|=|from|just|only"
                       r"|starts? (?:at|from))?\s*£\s?\d"
                       r"|£\s?\d[\d,]*(?:\.\d\d)?k?\s+franchise (?:fee|investment|cost|price|package)")
# A money mule: "receive payments from our clients into your own bank account
# and forward them to our suppliers". This is a crime, whatever the pay.
MULE_IN = re.compile(r"(?<!\w)(?:receiv|accept|tak|collect|handl|process)\w* (?:\w+ ){0,5}?"
                     r"(?:payments?|money|funds|transfers?|deposits?) (?:\w+ ){0,5}?"
                     r"(?:into|in|to|through|via) your (?:own |personal )(?:bank )?account")
MULE_OUT = re.compile(r"(?<!\w)(?:forward|transfer|pass|send|mov|wir)\w* (?:them|it|the money|the funds|the payments)(?!\w)")

# Commission only. "Commission-based" and "revenue share" count only beside
# "self-employed", "paid per sale" or "no salary".
COMMISSION_ONLY = re.compile(r"(?<!\w)(?:commission[- ]only|(?:purely|entirely|solely|only|100%) (?:on )?commission)(?!\w)")
COMMISSION_SOFT = re.compile(r"(?<!\w)(?:commission[- ]based|revenue share|paid per (?:sale|sign-up|signup|donor|deal|policy))(?!\w)")
NO_SALARY = re.compile(r"(?<!\w)(?:self[- ]employed|no (?:fixed |basic |base )?(?:salary|wage)|no basic(?: pay)?(?=[,.;]|$| pay)"
                       r"|no base pay|without (?:a )?(?:basic )?salary)")
NOT_BEFORE = re.compile(r"(?<!\w)(?:not|never|no|unlike|isn't|aren't|nor|rather than|instead of|forget|tired of|avoid)"
                        r"\s+(?:(?:a|an|the|just|purely|simply|strictly|another|typical|those|other|your)\s+){0,2}$")
# Self-employed service work keeps a share of its own takings ("50% commission
# on services"): honest, like chair rent, so the commission rules leave it alone.
OWN_TAKINGS = re.compile(r"(?<!\w)(?:hair\w*|barbers?|stylists?|salon|beauty|nails?|lash\w*|brows?|tattoo\w*|massage"
                         r"|therapists?|tutors?|instructors?|personal trainers?|photographers?|make-?up)(?!\w)")
# A real wage anywhere in the ad: then "commission-only" is a contrast, not the pay.
REAL_PAY = re.compile(
    r"(?<!no )(?<!without )(?<!without a )(?<!\w)(?:basic|base)(?: salary| pay| wage)?(?: of)?:?\s*£"
    r"|£\s?\d[\d,.]*k?\s*(?:basic|base)(?!\w)"
    r"|(?<!no )(?<!without )(?<!without a )(?<!\w)(?:basic|base) (?:salary|pay|wage)(?!\w)"
    r"|(?<!\w)salary(?: of)?:? (?:of )?£|£\s?\d[\d,.]*k?\s*(?:salary|per annum|a year|pa)(?!\w)|(?<!\w)salaried"
    r"|(?<!self-)(?<!self )(?<!\w)employed (?:role|position|post|job|contract)"
    r"|£\s?\d[\d.]*\s*(?:per|an|/)\s*(?:hour|hr)(?!\w)|(?<!\w)guaranteed (?:wage|salary|hourly)"
    r"|(?:on top of|plus|\+) (?:your |a |the )?(?:basic|base)(?!\w)|(?<!no )(?<!\w)(?:basic|base) (?:plus|\+|and) (?:uncapped )?commission")

# The money is the employer's, or it is not asked for at all.
EMPLOYER_PAYS = re.compile(
    r"(?<!\w)(?:we(?:'ll| will)? (?:pay|cover|fund|refund|reimburse|meet|sponsor)"
    r"|(?:paid|covered|funded|met|reimbursed|refunded|sponsored|waived)(?: in full)?(?: for)? by"
    r"|(?:fully|100%) (?:paid|funded|covered|reimbursed)|(?:company|employer|school|trust|firm) (?:pays|covers|funds)"
    r"|free|at no cost|no cost|no charge|worth|allowance|budget|levy|benefits?|bonus(?:es)?|provided|supplied"
    r"|reimbursed|refunded|repaid|paid back|waived|discount\w*|reduced|subsidi[sz]ed"
    r"|value|included|complimentary|gift|given|welcome pack"
    r"|(?:fees?|costs?|charges?) (?:is |are |will be )?(?:fully |all |in full )?(?:paid|covered|funded|met)"
    r"|no (?:\w+ ){0,2}fees?|nothing to pay|without (?:any )?(?:fees?|costs?|charges?)"
    r"|(?:not|never|don't|do not|won't|will not|doesn't|does not) (?:\w+ ){0,2}(?:pay|charge))(?!\w)")
# The money is part of the job: "collect course fees from students", "pay the
# licence fees from the client account", "explain finance options to customers".
DUTY_VERB = re.compile(
    r"(?<!\w)(?:collect|collecting|process|processes|chase|chasing|manage|managing|track|tracking|record|recording"
    r"|issue|issuing|invoice|invoicing|reconcile|reconciling|allocate|allocating|calculate|calculating|explain|explaining"
    r"|advise|advising|negotiate|negotiating|agree|agreeing|set up|setting up|handle|handling|take|taking|raise|raising"
    r"|post|posting|bill|billing|monitor|monitoring|validate|validating|administer|arrange|arranging|promote|promoting"
    r"|sell|selling|sign up|help|helping|support|supporting|enrol|enrolling|book|booking|recharge|apply|applying"
    r"|recruit|recruiting|coach|coaching|lead|leading|pay supplier|check that)(?!\w)")
# Other people whose money it is: "fees from students", "deposits from tenants".
_PEOPLE = (r"customers?|clients?|students?|members?|parents?|learners?|tenants?|landlords?|buyers?|vendors?"
           r"|residents?|patients?|delegates?|guests?|players?|leaseholders?|suppliers?|families|couples|supporters?"
           r"|businesses|companies|organisations|schools|pupils|publishers|users|visitors|lenders|insurers|creditors"
           r"|the public")
THIRD_PARTY = rf"(?:{_PEOPLE}|agents|drivers|candidates|applicants)(?!\w)"
THIRD = re.compile(rf"(?<!\w){THIRD_PARTY}")
# Fee rules only: anyone else in the same sentence ("tuition fees (£9,250) for
# prospective students", "£50 registration fee for runners"), or a cost of
# daily life, not of the job ("accommodation costs £50 a week, deducted from your wages").
OTHERS = re.compile(
    rf"(?<!\w)(?:{_PEOPLE}|sponsors?|participants?|runners?|entrants?|attendees?|riders?|athletes?|competitors?"
    r"|volunteers?|accommodation|housing|rent|parking|permits?|meals?|food|lunch|canteen|childcare|gym"
    r"|membership|travel|fuel|season tickets?)(?!\w)")
FOR_THIRD = re.compile(rf"(?<!\w)(?:from|to|with|by|of) (?:our |the |their |your |new |prospective |international |adult )?"
                       rf"(?:\w+ )?{THIRD_PARTY}|on behalf of|client account|clients'")


def _sentences(title, desc):
    text = norm(f"{title}. {desc}").replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    return [s.strip(" -|") for s in re.split(r"(?<=[.!?;])\s+|\s+[-|]\s+|\s*\u2022\s*", text) if s.strip(" -|")]


def _duty(sentence, start):
    """The money in this sentence belongs to someone else, or is the employer's."""
    return bool(EMPLOYER_PAYS.search(sentence)
                or FOR_THIRD.search(sentence)
                or DUTY_VERB.search(sentence[max(0, start - 25):start])
                or (DUTY_VERB.search(sentence) and THIRD.search(sentence)))


def _duty_fee(sentence, start):
    """As _duty, and also when someone else or a cost of daily life is in the sentence."""
    return _duty(sentence, start) or bool(OTHERS.search(sentence))


def harmful(title, desc):
    """True if the ad asks the job seeker for money or pays only commission."""
    sentences = _sentences(title, desc)
    ad = " ".join(sentences)
    sold = bool(JOB_PROMISE.search(ad))
    for s in sentences:
        for m in APPLICANT_PAYS.finditer(s):
            big = any(int(a.replace(",", "")) > 5000 for a in re.findall(r"£\s?(\d[\d,]*)", m.group()))
            if big and not (sold or ON_CREDIT.search(s)):
                continue
            if not (_duty(s, m.start()) if sold else _duty_fee(s, m.start())):
                return True
        for m in FRANCHISE.finditer(s):
            if not _duty(s, m.start()):
                return True
    if MULE_IN.search(ad) and MULE_OUT.search(ad):
        return True
    if REAL_PAY.search(ad) or OWN_TAKINGS.search(sentences[0] if sentences else ""):
        return False
    for s in sentences:
        for m in COMMISSION_ONLY.finditer(s):
            if not (NOT_BEFORE.search(s[:m.start()]) or _duty(s, m.start())):
                return True
    if NO_SALARY.search(ad):
        for s in sentences:
            for m in COMMISSION_SOFT.finditer(s):
                if not (NOT_BEFORE.search(s[:m.start()]) or _duty(s, m.start())):
                    return True
    return False


# A job from the remote search that needs days in an office: "Hybrid: 3 days a
# week in our Leeds office", "office based", "monthly office days". Not for
# someone who asked for remote work only, and not when the office is outside
# their place: the place search would have found it.
OFFICE_DAYS = re.compile(
    r"(?<!\w)(?:hybrid(?:\s*[:(]|\s+[-\u2013]\s|\s+(?:working|role|basis|pattern|position|opportunity)(?!\w))"
    r"|(?:\d|one|two|three|four) days? (?:a |per |each )?(?:week |month )?(?:in|at) (?:the|our|an?) "
    r"(?:[a-z]+ ){0,2}(?:office|site|hub|branch)(?!\w)"
    r"|(?:\d|one|two|three|four) days? (?:a |per |each )?(?:week |month )?on[- ]?site(?!\w)"
    r"|office[- ]based|office days?(?!\w)|commuting distance"
    r"|regular (?:travel|visits?) to (?:our |the |an? )?(?:[a-z]+ ){0,3}(?:offices?|schools?|sites?|hub|branch(?:es)?)(?!\w)"
    r"|(?:remote(?:ly)?|from home) and on[- ]?site|on[- ]?site and (?:remote(?:ly)?|from home))")
FULLY_REMOTE = re.compile(r"(?<!\w)(?:fully remote|100% remote|remote[- ]first|remote only|entirely remote)(?!\w)")
# Said so plainly, even in a "remote-first" ad: "on-site only, no remote
# working is possible", "most work is on-site, with remote working one day
# a week", "you must come to our London office every Tuesday". Not after
# "not", "no need" or "never": "you won't be required to come to the office".
MUST_OFFICE = re.compile(
    r"(?<!\w)(?:on[- ]?site only|office[- ]based only|(?:fully|100%|entirely) (?:on[- ]?site|office[- ]based)"
    r"|no (?:remote|home|hybrid) (?:working|work|options?)|(?:remote|home) (?:working|work) is not (?:possible|available"
    r"|offered|an option)|(?:this|it) is not a remote (?:role|job|position)"
    r"|most (?:of (?:the|your) )?(?:work|time|week) (?:is|will be) (?:on[- ]?site|in (?:the|our|an?) (?:[a-z]+ ){0,2}office)"
    r"|(?:remote working|working from home|work from home|wfh|home working) (?:is )?(?:only )?(?:for )?(?:one|1) day"
    r" (?:a|per) week"
    r"|(?:must|will need to|need to|required to|expected to|have to) (?:come|attend|be|work)(?: in| into| to| at| from)?"
    r" (?:our|the|an?) (?:[a-z]+ ){0,2}office"
    r"|(?:regular|daily|weekly) presence (?:in|at|on) (?:the |our |an? )?(?:[a-z]+ ){0,2}(?:school|office|site|campus)s?)(?!\w)")
NOT_HERE = re.compile(r"(?:(?<!\w)(?:not|no|never|without)|n't)(?: \w+){0,3} $")


def needs_office(title, desc):
    """True if a remote-search ad says the job needs days in an office."""
    if any(not NOT_HERE.search(desc[max(0, m.start() - 30):m.start()]) for m in MUST_OFFICE.finditer(desc)):
        return True
    if FULLY_REMOTE.search(f"{title} {desc}"):
        return False
    # Not after "no" or "not", as above: "no office days", "no regular travel to our offices".
    return bool(re.search(r"(?<!\w)hybrid(?!\w)", title)
                or any(not NOT_HERE.search(desc[max(0, m.start() - 30):m.start()]) for m in OFFICE_DAYS.finditer(desc)))


def in_place(job, prefs):
    """Is the ad's place the person's own place? ("Leeds, West Yorkshire" for "Leeds")"""
    mine = norm(prefs["location"]).split(",")[0].strip()
    theirs = norm(job.get("location") or "")
    first = theirs.split(",")[0].strip()
    return bool(mine) and (re.search(rf"(?<!\w){re.escape(mine)}(?!\w)", theirs) is not None
                           or bool(first) and re.search(rf"(?<!\w){re.escape(first)}(?!\w)", mine) is not None)


def score(job, prefs):
    """Return (points, reasons), or (None, why not) if the job is not a fit.
    "why not" is a fixed word, counted in the quality: lines of the log."""
    title = norm(job["title"])
    desc = norm(job["desc"])
    why, pts = [], 0
    if harmful(title, desc):
        return None, "asks for money"
    # Any board: Adzuna also gets ads from NHS Jobs and other public boards.
    if internal_only(title, desc):
        return None, "internal only"
    if abroad(job, prefs):
        return None, "abroad"
    # The title only: an ad text says "no sales experience needed" or "no
    # agencies, please" in an ad that the person wants.
    if any(re.search(left_out_rx(t), title) for t in prefs["exclude"]):
        return None, "left out"

    # 1. Title fit - the big one.
    best = 0
    jtitle = joined(title)
    raw, raw_title = str(job.get("desc") or ""), str(job.get("title") or "")

    for phrase in prefs["wants"]:
        words = _words(phrase)

        def in_title(w, text=title):
            return _text_hit(w, text, raw_title, title=True, also=words)

        def in_desc(w):
            return _text_hit(w, desc, raw, also=words)

        if not words or other_job(phrase, title):   # "Kitchen Assistant" for "healthcare assistant",
            continue                                # "Auto Electrician" for "electrician"
        share = sum(1 for w in words if in_title(w)) / len(words)
        # With joined() in the wanted job and the title, "healthcare assistant"
        # is all in "Health Care Assistant", and "coordinator" in "Co-ordinator".
        # Only for a full match: as 2 words, "assistant" alone is half of
        # "health care assistant", so any "Assistant" would be a close match.
        jwords = _words(joined(norm(phrase)))
        same = all(in_title(w) or w in SAME_IN_TITLE and _title_hit(w, title, words) for w in words)
        if share == 1 or same or trade_name(phrase, title) or (jwords and all(in_title(w, jtitle) for w in jwords)):
            best = max(best, 45)
        elif share >= 0.5 and all(in_title(w) or in_desc(w) for w in words):   # "Data Engineer"
            best = max(best, 28)                                         # is not a "data analyst" job
        elif all(in_desc(w) for w in words):
            best = max(best, 12)
    if not best:
        return None, "no match"
    pts += best
    why.append({45: "title match", 28: "close title match", 12: "match in the text"}[best])

    # 2. Level fit.
    level = prefs["level"]
    asked = " ".join(norm(w) for w in prefs["wants"])
    hard = [w for w in SENIOR if not base.word_hit([w], asked)]
    soft = [w for w in SENIOR_SOFT if not base.word_hit([w], asked)]
    soft_alt = "|".join(re.escape(w) for w in soft)
    # "Head Office Administrator", "Sales Executive - Lead Generation", "Care
    # Assistant - Senior Living", "Teacher - Junior School": fixed phrases,
    # not ranks. "Head of Office Administration" stays senior.
    rank = re.sub(r"(?<!\w)(?:head office|lead gen(?:eration)?|senior (?:living|school|citizens?)|junior school)(?!\w)",
                  " ", title)
    if level == "junior":
        # "Senior Care Assistant" is a front-line job that wants some experience, not a senior post.
        rank = re.sub(r"(?<!\w)senior (?=carers?(?!\w)|(?:care|support|healthcare|sales|retail|teaching)"
                      r" (?:assistant|worker)s?(?!\w))", " ", rank)
    entry_title = base.word_hit(ENTRY_MARK, rank) or (
        soft and re.search(rf"(?<!\w)(?:{soft_alt})(?!\w).*(?<!\w){SCHEME}", rank))
    senior_title = base.word_hit(hard, rank) or (base.word_hit(soft, rank) and not entry_title)
    if level in ("intern", "entry", "junior") and senior_title:
        return None, "level"
    if (level in ("intern", "entry") and not entry_title
            and base.word_hit([w for w in SUPERVISOR if not base.word_hit([w], asked)], rank)):
        return None, "level"
    if level == "intern" and not base.word_hit(LEVEL_WORDS["intern"], title):
        return None, "level"
    if level in ("mid", "senior"):
        # No graduate, trainee, apprentice, junior or intern jobs. "Graduate
        # Recruitment Manager" hires graduates, so it is not one.
        own = re.sub(r"(?<!\w)(?:graduate|trainee|apprentice|junior)s? (?:recruit\w*|coordinator|officer|advisor"
                     r"|coach|tutor|trainer|assessor|mentor)(?!\w)", " ", rank)
        if (base.word_hit([w for w in ENTRY_MARK if not base.word_hit([w], asked)], own)
                or re.search(rf"(?<!\w){SCHEME}", own)):
            return None, "level"
        if level == "mid" and base.word_hit([w for w in TOP if not base.word_hit([w], asked)], rank):
            return None, "level"
    # "senior" only for a senior title: not for "Staff Nurse" or "Trainee Manager".
    if level == "senior" and senior_title or level not in ("any", "senior") and base.word_hit(LEVEL_WORDS[level], title):
        pts += 18
        why.append({"intern": "internship", "entry": "entry level", "junior": "junior",
                    "mid": "mid level", "senior": "senior"}[level])
    elif level == "any" and prefs["situation"] in ("student", "graduate") and senior_title:
        pts -= 15
    else:
        pts += 6

    # 3. Salary. Reed gives an hourly rate as it is (12.21). The person gives a
    # yearly salary, so an hourly rate counts as 37.5 hours a week for 52 weeks.
    # A daily and a weekly rate look alike (£95 a day, £600 a week), so those
    # are not compared and not shown.
    smin, smax = job.get("salary_min"), job.get("salary_max")
    top, low = max(smin or 0, smax or 0), smin or smax
    hourly = 0 < top <= 60
    yearly = top * 1950 if hourly else top
    if prefs["min_salary"] and yearly >= 5000:
        if yearly < prefs["min_salary"]:
            return None, "salary"
        pts += 8
    if top >= 5000:
        why.append(f"£{int(low):,}" + (f"-£{int(top):,}" if top > low else ""))
    elif hourly:
        why.append(f"£{low:.2f}" + (f"-£{top:.2f}" if top > low else "") + " an hour")
    elif job.get("pay_text"):
        why.append(job["pay_text"])        # shown only: it gives no points and removes no ad

    # 4. Job type, where the board tells us.
    # Compare each group on its own: "full-time" says nothing about "permanent".
    want = set(prefs["job_types"])
    have = job.get("types") or set()
    for group in TYPE_GROUPS:
        w, h = want & group, have & group
        if w and h and not (w & h):
            return None, "job type"
    if want & have:
        pts += 5

    # 5. Freshness. Early applications get read.
    age = days_ago(job.get("posted"))
    if age is not None:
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
            return None, "not remote"
        if needs_office(title, desc):
            # An office job that only the remote search found: fine if the
            # office is in their place (or they said anywhere in the UK).
            if prefs.get("remote_only") or (prefs["location"] and not in_place(job, prefs)):
                return None, "office days"
            pts += 10
        else:
            why.append("remote")
            pts += 6
    else:
        pts += 10

    return max(0, min(pts, 100)), why


# Placeholders that fetch.mk() and Searcher put in when a board leaves a field empty.
HIDE = {"Unknown", "Unspecified"}


# Parts that differ between two listings of one advert. Company: a legal
# ending, "the", "uk" or "group" ("Acme Ltd" is "Acme"). Title: a work-mode or
# pay tag ("(Remote)", "- £28k"), "URGENT", "Immediate start" or a reference
# code. Not a town or other brackets: "Support Worker - Leeds" and "Admin
# Assistant (Maternity Cover)" can be other jobs.
CO_NOISE = re.compile(r"(?<!\w)(?:the|ltd|limited|plc|llp|llc|inc|uk|group)(?!\w)")
TITLE_NOISE = re.compile(
    r"\burgent(?:ly)?\b(?! care| treatment| response)|\b(?:immediate(?:ly)? start|start (?:asap|immediately|today)"
    r"|asap|apply (?:now|today)|full training(?: provided| given)?|no experience (?:needed|required|necessary))\b"
    r"|\b(?:job )?(?:ref(?:erence)?|req)\b\W{0,3}[a-z]*[/-]?\d[\w/-]*")
MODE_WORDS = {"remote", "fully", "uk", "hybrid", "home", "based", "wfh", "first", "working", "only"}


def _role_title(title):
    title = norm(title).replace("&", " and ")      # "Health & Social Care" is "Health and Social Care"
    keep = []
    for seg in re.split(r"[-\u2013\u2014|()\[\],/]", TITLE_NOISE.sub(" ", title)):
        words = re.findall(r"[a-z0-9+#]+", seg)
        if "£" in seg or (words and set(words) <= MODE_WORDS):
            continue
        keep.append(seg)
    # A title of work-mode words only ("Home Based") stays whole: else every
    # such job from one company would look like the same job.
    return " ".join(keep) if re.search(r"[a-z0-9]", " ".join(keep)) else title


def same_role_key(job):
    """Adzuna and Reed often list the same advert - match on title + company.
    With no company, use the link: one title alone would block other employers."""
    if job["company"] in HIDE:
        return base.job_key(job)
    company = CO_NOISE.sub(" ", norm(job["company"]).replace("&", " and "))
    return re.sub(r"[^a-z0-9]", "", _role_title(job["title"]) + company)


def order_free_key(job):
    """(The title words in any order, the company's words), or None. For one run
    only: history keeps same_role_key, so the jobs saved before still match."""
    if job["company"] in HIDE:
        return None
    company = tuple(re.findall(r"[a-z0-9]+", CO_NOISE.sub(" ", norm(job["company"]).replace("&", " and "))))
    return " ".join(sorted(re.findall(r"[a-z0-9+#]+", _role_title(job["title"])))), company


# Words that a board can add to a company name without making it another company.
CO_SUFFIX = {"services", "service", "practice", "engineers", "engineering", "consulting", "consultants", "solutions",
             "associates", "partners", "partnership", "international", "holdings", "company", "co", "nhs", "trust",
             "foundation", "and"}


def same_job(a, b):
    """One job from two boards: "Staff Nurse - Community" and "Community Staff
    Nurse" from one company, or one title from "Headington Dental" and
    "Headington Dental Practice". The shorter company name needs 2 words or
    more, and the longer one may add only words such as "Services" or "NHS
    Trust": "Kings College" and "Kings College Hospital" stay apart. "Senior
    Staff Nurse" and "Staff Nurse" have other words, so they stay apart too."""
    (title_a, co_a), (title_b, co_b) = a, b
    short, long_ = sorted((co_a, co_b), key=len)
    return title_a == title_b and (short == long_ or len(short) >= 2 and long_[:len(short)] == short
                                   and set(long_[len(short):]) <= CO_SUFFIX)


def old_role_key(job):
    """The key that history saved before 23 Dec 2026. Checked too, so that a job
    sent before is not sent again. Delete it after 23 Mar 2027 (90 days)."""
    if job["company"] in HIDE:
        return base.job_key(job)
    return re.sub(r"[^a-z0-9]", "", norm(job["title"] + job["company"]))


def town(job):
    """First part of the place name: "Headingley, Leeds" -> "headingley"."""
    loc = job.get("location") or ""
    return "" if loc in HIDE else re.sub(r"[^a-z0-9]", "", norm(loc.split(",")[0]))


# A postcode or only its first half: "LS9 7TF", "DY12LZ", "LS9" -> "LS9", "DY1".
# Not POSTCODE (above): place lookup needs that one.
DISTRICT_RX = re.compile(r"([A-Z]{1,2}[0-9][A-Z0-9]?) ?(?:[0-9][A-Z]{2})?")
PAY_GAP = 1.25
# A 2nd post takes a free place only while its employer has fewer ads than
# this in the email. The rest go in 1 line under the same job: see pick_jobs.
EMPLOYER_CAP = 3


def districts(job):
    """The first halves of the ad's postcodes. Teaching Vacancies gives 1
    postcode, NHS Jobs 1 for each place, Adzuna and Reed none."""
    codes = [job.get("postcode")] + list(job.get("postcodes") or [])
    found = (DISTRICT_RX.fullmatch(re.sub(r"\s+", " ", str(c or "")).strip().upper()) for c in codes)
    return {m.group(1) for m in found if m}


def pay_band(job):
    """("hour" or "year", lowest, highest), or None: no pay, or a figure that
    is neither £5 to £60 (an hour) nor £5,000 or more (a year)."""
    nums = [x for x in (job.get("salary_min"), job.get("salary_max"))
            if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    low, top = (min(nums), max(nums)) if nums else (0, 0)
    return ("hour", low, top) if 5 <= low and top <= 60 else ("year", low, top) if low >= 5000 else None


def other_post(a, b):
    """2 ads with one title and employer that show 2 posts: both give postcodes
    and they share no first half (2 schools called "Trinity Church of England
    First School", BH31 and BA11), or both give a pay in one unit and the low
    end of the higher pay is more than 25% above the top of the other pay
    (£13,308 and £19,223 at one school: other hours). A range and 1 figure
    compare the same way. 25% leaves room for 2 copies of one ad: rounding,
    "up to", or a yearly figure from 35 or 40 hours a week (14%). With no
    postcode or no pay on one ad, that test is not used: the ads stay joined.
    The place name is not used: boards name one place in other ways."""
    da, db = districts(a), districts(b)
    if da and db and not da & db:
        return True
    pa, pb = pay_band(a), pay_band(b)
    return bool(pa and pb and pa[0] == pb[0] and max(pa[1], pb[1]) > PAY_GAP * min(pa[2], pb[2]))


def pick_jobs(found, prefs, already, limit, min_score, repost_days=14):
    """already: {job key: send time} for the last 90 days.

    Not sent again: the same link (90 days); the same title, company and town
    (90 days: a re-post); the same title and company anywhere (repost_days:
    the same ad on both boards, often with different place names). After
    repost_days, the same job in another town is a new opening, so it is sent.
    In one email, 1 copy of each job, unless other_post() shows 2 posts. The
    2nd post then only takes a free place: it pushes out no other ad. When
    its employer already has EMPLOYER_CAP ads in the email, it goes in the
    "more" list of the same job: 1 line with its place and link. A post in
    that line is saved as sent, as the cards are."""
    cutoff = NOW - timedelta(days=repost_days)

    def recent(k):
        if k not in already:
            return False
        when = parse_date(already[k]) if already[k] else None
        return when is None or when >= cutoff

    COUNTS["ads found"] += len(found)
    ranked, second, seen, seen_free = [], [], {}, {}
    for job in found:
        if not safe_url(job.get("url")):
            continue
        key = base.job_key(job)
        dup = same_role_key(job)
        place = f"p:{dup}@{town(job)}"
        old = old_role_key(job)
        free = order_free_key(job)
        if (key in already or place in already or recent(dup)
                or any(not other_post(job, j) for j in seen.get(dup, ()))
                or (free and any(same_job(free, f) and not other_post(job, j) for f, j in seen_free.get(free[0], ())))
                or recent(old) or f"p:{old}@{town(job)}" in already):
            continue
        later = dup in seen or bool(free and any(same_job(free, f) for f, _ in seen_free.get(free[0], ())))
        COUNTS["ads new"] += 1
        pts, why = score(job, prefs)
        if pts is None or pts < min_score:
            COUNTS[f"not a fit: {why}" if pts is None else "ads low score"] += 1
            continue
        seen.setdefault(dup, []).append(job)
        if free:
            seen_free.setdefault(free[0], []).append((free, job))
        (second if later else ranked).append({**job, "score": pts, "why": why, "key": key, "dup": dup, "place": place})
    # Best score first. With the same score, an ad in the person's own place
    # goes first (it is nearer than one found by distance), then the newest.
    order = lambda j: (j["score"], in_place(j, prefs), j.get("posted") or "")
    ranked.sort(key=order, reverse=True)
    second.sort(key=order, reverse=True)
    top = ranked[:limit]
    boss = lambda j: (order_free_key(j) or (0, j["key"]))[1]
    count, extra, more = Counter(boss(j) for j in top), [], []
    for j in second:
        if len(extra) >= limit - len(top):
            break
        if count[boss(j)] >= EMPLOYER_CAP:
            more.append(j)
            continue
        count[boss(j)] += 1
        extra.append(j)
    picked = sorted(top + extra, key=order, reverse=True)
    for j in more:
        free = order_free_key(j)
        host = next((x for x in picked[::-1] if x["dup"] == j["dup"] or free and same_job(free, order_free_key(x))),
                    None) or next(x for x in picked[::-1] if boss(x) == boss(j))
        host.setdefault("more", []).append(j)
    COUNTS["ads picked"] += len(picked)
    return picked


# ----------------------------------------------------------------------------
# tips: 1 short tip a week for the kind of job the person wants
# ----------------------------------------------------------------------------

# Each tip is a free course, a work experience scheme, a grant or an exam
# discount, on the provider's own page. docs/tips.json holds them, and the
# site shows the same file as docs/tips.html. A tip goes out only while its
# check is less than TIP_MAX_AGE old and its end date has not passed, so an
# old offer is never sent. There are no paid or referral links.
TIPS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "tips.json")
TIP_MAX_AGE = timedelta(days=183)

# The kinds of job, in the order they are tried, and the words in a wanted
# job that show each kind. A wanted job can show more than 1 kind.
FIELD_WORDS = {
    "cyber": r"cyber|(?:it|information|network|cloud|application|soc|security operations) security|"
             r"security (?:analyst|engineer|architect|consultant|operations|specialist|tester)|"
             r"soc analyst|penetration|pen ?test\w*|ethical hack\w*|infosec|threat|vulnerability|grc analyst",
    "cloud": r"cloud|aws|azure|gcp|google cloud|devops|dev ops|site reliability|sre|kubernetes|"
             r"platform engineer|infrastructure engineer|solutions? architect",
    "it_support": r"it (?:support|technician|engineer|officer|analyst|apprentice\w*|assistant|helpdesk|help desk|"
                  r"manager|consultant|trainee|graduate|administrator|operations)|it$|"
                  r"ict(?! teach\w*)|service desk|help ?desk|desktop (?:support|engineer)|tech support|"
                  r"(?:computer|pc) (?:technician|support|repair\w*)|data cent(?:re|er)|"
                  r"(?:1st|2nd|3rd|first|second|third) line|network (?:engineer|technician|administrator)|"
                  r"system(?:s)? (?:administrator|admin)|sysadmin|technical support",
    "software": r"software|developer|programmer|web dev\w*|front ?end|back ?end|full ?stack|(?<!clinical )cod(?:er|ing)|"
                r"python|javascript|java|\.net|games? (?:developer|programmer|tester)|app developer|"
                r"(?:qa|test|automation) (?:engineer|tester|analyst)|software tester",
    "data": r"data(?! (?:entry|input|clerk|administrator|admin\w*|protection|cent(?:re|er)))|database\w*|"
            r"business intelligence|bi (?:analyst|developer)|machine learning|ml engineer|"
            r"ai engineer|statistic\w*|insight\w* analyst|reporting analyst|analytics|"
            r"(?:social|operational) research\w*|research (?:officer|analyst)",
    "healthcare": r"(?<!vet )(?<!veterinary )(?<!nursery )nurs(?!er(?:y|ies))\w*|midwi\w*|paramedic|physio\w*|"
                  r"radiograph\w*|pharmac\w*|phlebotom\w*|"
                  r"health ?care|hca|clinical|hospital|nhs|doctor|dental|dentist|medical|"
                  r"(?:occupational|speech and language|speech|physio|radio) ?therap\w*|optometr\w*|optician\w*|"
                  r"(?:ward|theatre|patient|mortuary) porter|ward (?:clerk|host)|"
                  r"psycholog\w*|mental health|ambulance|"
                  r"emergency care (?:assistant|support worker)|maternity support|"
                  r"theatre (?:assistant|practitioner|support worker)|operating department|"
                  r"physician\w*|(?<!tree )surgeon|gp|sonograph\w*|dietit\w*|dietic\w*|podiatr\w*|audiolog\w*",
    "social_care": r"(?<!emergency )care (?:assistant|worker|home|coordinator|manager)|carer|"
                   r"(?<!healthcare )(?<!clinical )(?<!maternity )(?<!theatre )(?<!learning )support worker|"
                   r"social work\w*|social care|domiciliary|residential (?:care|worker)|senior carer|"
                   r"personal assistant|homecare\w*|caregiver|reablement",
    "teaching": r"(?:head|school)?teach\w*|tutor|lecturer|early years|nurser(?:y|ies)|"
                r"childcare|child care|childminder|nann(?:y|ies)|daycare|hlta|lsa|cover supervisor|education|"
                r"educator|senco|sendco|(?:deputy|assistant) head\w*(?! (?:chef|cook|housekeeper|gardener|groundsman|porter|waiter|receptionist|of (?:housekeeping|catering|kitchen|security|maintenance)))|"
                r"learning support (?:assistant|worker|practitioner)|classroom assistant|learning mentor|"
                r"pgce|qts",
    "public_sector": r"civil serv\w*|government|council|policy (?:officer|adviser|advisor|analyst)|"
                     r"(?<!chief )executive officer|administrative officer|police|pcso|prison|probation|"
                     r"fire ?fighter|dwp|hmrc|local authority|work coach|jobcentre|border force",
    "finance": r"accountan\w*|accounting|(?<!key )accounts|"
               r"bookkeep\w*|finance|financial|payroll|audit\w*|tax|credit control\w*|"
               r"(?:purchase|sales) ledger|actuar\w*|banking|bank (?:clerk|cashier|teller)|treasury|"
               r"aat|acca|cima|mortgage\w*|insurance|underwrit\w*|investment\w*",
    "admin": r"(?<!system )(?<!systems )(?<!database )(?<!network )(?<!it )(?<!server )(?<!azure )admin\w*|"
             r"receptionist|reception(?! (?:teach\w*|class|year))|"
             r"(?<!post )(?<!box )office(?! cleaner| cleaning)|"
             r"secretar\w*|data (?:entry|input)|clerk|coordinator|co ordinator|personal assistant|"
             r"virtual assistant|executive assistant|pa|typist",
    "trades_construction": r"electrician|plumb\w*|carpent\w*|joiner\w*|bricklay\w*|construction|labourer|"
                           r"(?<!school )(?<!academy )site (?:manager|supervisor|engineer)|plaster\w*|roof\w*|decorat\w*|scaffold\w*|"
                           r"groundwork\w*|hvac|gas engineer|builder|tiler|multi ?trade|apprentice electrician|"
                           r"(?:kitchen|bathroom) fitter|heating (?:engineer|technician)|"
                           r"(?:quantity |building |land )?surveyor|handym[ae]n|glazier|"
                           r"maintenance (?:operative|person|worker|assistant)|property maintenance",
    "engineering": r"mechanical|electrical engineer|civil engineer|structural engineer|manufactur\w*|cnc|"
                   r"machinist|weld\w*|fabricat\w*|maintenance (?:engineer|technician)|quality engineer|"
                   r"engineering|aerospace|automotive|process engineer|design engineer|"
                   r"mechanics?|(?:motor )?vehicle technician|electronic\w*|"
                   r"(?:marine|chemical|nuclear|rail|mechatronics?|controls?|instrumentation|field service|"
                   r"service|graduate|trainee|apprentice|renewables?|wind turbine) engineer",
    "hospitality_retail": r"retail|shop|sales assistant|store|cashier|barista|chef|cook|"
                          r"kitchen(?! (?:fitter|designer|installer|planner))|waiter|"
                          r"waitress|waiting staff|bar (?:staff|person|tender|work\w*|manager|supervisor|assistant)|bartender|hotel|hospitality|"
                          r"housekeep\w*|customer service|front of house|catering|restaurant|pub|supermarket|"
                          r"shelf (?:stacker|filler)|merchandis\w*|fast food|crew member|(?:night|hotel) porter|"
                          r"call cent(?:re|er)|contact cent(?:re|er)|customer (?:care|advisor|adviser)",
    "marketing_creative": r"marketing|social media|content|copywrit\w*|seo|"
                          r"digital (?:media|content|producer|executive|officer|campaign\w*|designer|artist)|"
                          r"graphic design\w*|designer|ux|ui|creative|video\w*|photograph\w*|communications|brand|"
                          r"public relations|journalis\w*|editor|advertising|reporter|illustrat\w*|"
                          r"animat(?:or|ion)|media|pr (?:executive|officer|assistant|manager|account \w+)",
    "hr": r"hr|human resources|recruit\w*|talent|people (?:partner|adviser|advisor|officer)|"
          r"learning and development|l and d|l ?& ?d|cipd|employee relations",
    "law": r"law|legal|solicitor|paralegal|barrister|conveyanc\w*|lawyer|"
           r"chartered legal executive|court (?:clerk|usher|associate)|litigation",
    "science": r"(?<!computer )(?<!data )(?:geo|neuro|bio)?scien\w*|lab|laboratory|"
               r"(?:bio)?chemist\w*|\w*biolog\w*|research (?:assistant|scientist|technician|associate|fellow)|"
               r"biomedical|physics|physicist|environmental|ecolog\w*|geolog\w*|forensic\w*|postdoc\w*",
    # Lorry and van drivers. Not "bus driver", "taxi driver", "forklift
    # driver" or "reach truck driver" (the tips here are for HGV training),
    # and not "HGV mechanic".
    "driving": r"(?:hgv|lgv)(?! (?:mechanic|technician|fitter|engineer|vehicle|tyre|parts|workshop))|lorry drivers?|"
               r"(?:class ?[12]|cat(?:egory)? ?c1?(?: ?\+ ?e)?|c ?\+ ?e|c1|7 ?\.? ?5 ?(?:t|tonnes?)|"
               r"van|delivery|multidrop|courier|tipper|tanker|haulage|dray) drivers?",
}

# A wanted job that names a teacher, lecturer or tutor is a teaching job: the
# subject in it ("science teacher", "teacher of law", "IT teacher") is not a
# kind of its own. Office kinds stay: "PA to the headteacher".
TEACHER_RX = re.compile(r"(?<![a-z0-9])(?:(?:head|school)?teach(?:er|ers|ing)?|lecturer|tutor)(?![a-z0-9])")
# A qualified teacher, for tips with "only_for_teachers" (extra pay and
# qualifications for teachers). Not "teaching assistant" or "tutor".
TEACHER_ONLY_RX = re.compile(r"(?<![a-z0-9])(?:(?:head|school)?teachers?|lecturers?|senco)(?![a-z0-9])")
# A doctor or dentist, for tips with "only_for_doctors_dentists" (the NHS
# Bursary is for medical and dental students; nursing and most other health
# students have the NHS Learning Support Fund). Not "GP receptionist",
# "doctor's surgery", "physician associate", "dental nurse" or "vet surgeon".
DOCTOR_ONLY_RX = re.compile(
    r"(?<![a-z0-9])(?<!vet )(?<!veterinary )(?<!tree )"
    r"(?:doctors?|dentists?|gps?|physicians?|surgeons?|(?:medical|dental) students?)"
    r"(?!'?s? (?:receptionist|surgery|secretary|admin\w*|practice|associate|assistant|nurse|clerk|coordinator|manager))"
    r"(?![a-z0-9])")
# A teacher or a leader of a school, a nursery or a childminding setting,
# for tips with "only_for_teachers_leaders" (national professional
# qualifications). Not "teaching assistant" or "nursery nurse".
TEACHER_LEADER_RX = re.compile(
    r"(?<![a-z0-9])(?:(?:head|school)?teachers?|lecturers?|senco|sendco|(?:deputy|assistant) head\w*(?! (?:chef|cook|housekeeper|gardener|groundsman|porter|waiter|receptionist|of (?:housekeeping|catering|kitchen|security|maintenance)))|"
    r"(?:nursery|early[ -]years) (?:deputy )?(?:manager|leader|lead)s?|early[ -]years coordinators?|childminders?)"
    r"(?![a-z0-9])")
# The optional "only_for_..." tip fields, and the wanted job that each needs.
ONLY_FOR = {"only_for_teachers": TEACHER_ONLY_RX, "only_for_doctors_dentists": DOCTOR_ONLY_RX,
            "only_for_teachers_leaders": TEACHER_LEADER_RX}
# Health jobs whose courses the NHS Learning Support Fund does not cover:
# medicine and dentistry (the NHS Bursary), pharmacy and healthcare science
# (travel costs only), pharmacy technician, optometry, psychology and
# physician associate. Not "dental student" (dental hygiene and dental
# therapy are on the list), and not "GP receptionist" or "doctor's surgery".
LSF_EXCLUDED_RX = re.compile(
    r"(?<![a-z0-9])(?<!vet )(?<!veterinary )(?<!tree )"
    r"(?:doctors?|dentists?|gps?|surgeons?|medical students?|physicians?(?: associates?)?|"
    r"pharmacists?|pharmacy (?:students?|technicians?)|(?:clinical|healthcare) scientists?|audiologists?|"
    r"optometrists?|opticians?|psychologists?)"
    r"(?!'?s? (?:receptionist|surgery|secretary|admin\w*|practice|assistant|nurse|clerk|coordinator|manager))"
    r"(?![a-z0-9])")
# Primary and early years teachers: the teacher training bursaries are for
# subjects such as chemistry, maths and languages, and the extra pay is for
# secondary, special school and FE teachers.
PRIMARY_TEACHER_RX = re.compile(
    r"(?<![a-z0-9])(?:primary|nursery|early[ -]years|eyfs|reception|infants?|ks ?[12]|key stage [12]) "
    r"(?:school )?(?:head)?teachers?(?![a-z0-9])")
# Lecturers and FE teachers: not for tips for school teachers (extra pay at
# a school, bursaries for training that leads to qualified teacher status).
LECTURER_RX = re.compile(r"(?<![a-z0-9])(?:lecturers?|(?:fe|further education|college) (?:teachers?|tutors?))(?![a-z0-9])")
# Secondary teachers: not for tips for FE teachers.
SECONDARY_TEACHER_RX = re.compile(r"(?<![a-z0-9])(?:secondary|high) (?:school )?(?:head)?teachers?(?![a-z0-9])")
# The optional "not_for_..." tip fields, and the wanted jobs that each stops.
# A wanted job that one of these names does not count for that tip, so the
# tip still goes out for another wanted job ("nurse, doctor").
NOT_FOR = {"not_for_lsf_excluded_courses": LSF_EXCLUDED_RX, "not_for_primary_teachers": PRIMARY_TEACHER_RX,
           "not_for_lecturers": LECTURER_RX, "not_for_secondary_teachers": SECONDARY_TEACHER_RX}
# A wanted job that is an internship or a student placement gets tips for
# students too. Not "graduate scheme": tips such as GitHub's student pack
# need a current student.
INTERN_RX = re.compile(r"(?<![a-z0-9])(?:interns?|internships?|placement year|year in industry|industrial placement|"
                       r"sandwich (?:year|placement)|summer placement)(?![a-z0-9])")
FIELD_RX = {k: re.compile(rf"(?<![a-z0-9])(?:{v})(?![a-z0-9])") for k, v in FIELD_WORDS.items()}
FIELD_NAME = {"cyber": "cyber security", "cloud": "cloud", "it_support": "IT support",
              "software": "software", "data": "data", "healthcare": "health", "social_care": "care",
              "teaching": "teaching and school", "public_sector": "public sector", "finance": "finance",
              "admin": "office and admin", "trades_construction": "trade and construction",
              "engineering": "engineering", "hospitality_retail": "hospitality and retail",
              "marketing_creative": "marketing and creative", "hr": "HR", "law": "law", "science": "science",
              "driving": "lorry and van driving"}
NATIONS = {"uk", "england", "scotland", "wales", "northern ireland"}


def job_fields(prefs):
    """The kinds of job that the person wants, in the order of their wanted
    jobs. "students" is added for students, recent graduates and people who
    want an internship, as the level or in the wanted job ("summer
    internship"). Not for entry level: a career changer can choose it, and
    tips such as GitHub's student pack are not for them."""
    found = []
    for want in prefs["wants"]:
        text = joined(norm(want))
        kinds = [k for k, rx in FIELD_RX.items() if rx.search(text)]
        if TEACHER_RX.search(text):
            kinds = [k for k in kinds if k in ("teaching", "admin")]
        found += [k for k in kinds if k not in found]
    if (prefs["situation"] in ("student", "graduate") or prefs["level"] == "intern"
            or any(INTERN_RX.search(norm(w)) for w in prefs["wants"])):
        found.append("students")
    return found


def _tip_date(v):
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def tip_problem(t):
    """Why a tip cannot go out, or "" if it can."""
    if not isinstance(t, dict):
        return "not an object"
    for k in ("id", "fields", "title", "cost", "who", "what", "url", "checked", "nations"):
        if not t.get(k):
            return f"no {k}"
    if not re.fullmatch(r"https://[^\s\"'<>]+", str(t["url"])):
        return "the link is not https"
    if not isinstance(t["fields"], list) or not set(t["fields"]) <= set(FIELD_WORDS) | {"students", "all"}:
        return "an unknown field"
    if not isinstance(t["nations"], list) or not set(t["nations"]) <= NATIONS:
        return "an unknown nation"
    if t.get("situations") and not (isinstance(t["situations"], list) and set(t["situations"])
                                    <= {"student", "graduate", "working", "between", "career_change", "other"}):
        return "an unknown situation"
    if t.get("levels") and not (isinstance(t["levels"], list) and set(t["levels"]) <= set(LEVEL_WORDS) | {"any"}):
        return "an unknown level"
    for k in [*ONLY_FOR, *NOT_FOR]:
        if k in t and not isinstance(t[k], bool):
            return f"{k} is not true or false"
    if len(str(t["what"]).split()) > 25 or "!" in str(t["what"]) + str(t["title"]):
        return "the text is too long or has '!'"
    checked = _tip_date(t["checked"])
    if not checked or NOW - checked > TIP_MAX_AGE:
        return "the check is too old"
    ends = _tip_date(t.get("ends") or "")
    if ends and ends.date() < NOW.date():
        return "the offer ended"
    return ""


_TIPS = None


def load_tips(path=TIPS_FILE):
    """The tips that can go out today. A bad tip is left out, never sent."""
    global _TIPS
    if _TIPS is not None and path == TIPS_FILE:
        return _TIPS
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        print(f"  ! tips not loaded: {e}")
        raw = {}
    good = []
    for t in raw.get("tips", []) if isinstance(raw, dict) else []:
        why = tip_problem(t)
        if why:
            COUNTS["tips left out"] += 1
            print(f"  ! tip {t.get('id') if isinstance(t, dict) else '?'} left out: {why}")
        else:
            good.append(t)
    if path == TIPS_FILE:
        _TIPS = good
    return good


def pick_tip(sub, prefs, country="", tips=None):
    """1 tip for this email, or None. A person gets a tip in the first email
    of each week only, so a twice-weekly email does not repeat it. The tip
    changes each week."""
    if not prefs.get("tips", True):
        return None
    last = parse_date(sub.get("last_sent_at"))
    if last and last.isocalendar()[:2] == NOW.isocalendar()[:2]:
        return None
    tips = load_tips() if tips is None else tips
    nation = (country or "").lower()

    def here(t):
        # With no known nation, a tip for England is shown with its "who"
        # line, which says "England only".
        return "uk" in t["nations"] or nation in t["nations"] or (not nation and "england" in t["nations"])

    def fits(t):
        # "situations", "levels" and the "only_for_..." fields (all optional)
        # keep a tip for the people that it is for: a student grant for
        # students, an apprenticeship not for a person who wants senior jobs,
        # extra pay for teachers not for a teaching assistant, the medical and
        # dental bursary not for a student nurse. A wanted job that a
        # "not_for_..." field names does not count: then 1 of the other
        # wanted jobs must give 1 of the tip's kinds of job.
        wants = [j for j in (joined(norm(w)) for w in prefs["wants"])
                 if not any(t.get(k) and rx.search(j) for k, rx in NOT_FOR.items())]
        return (here(t) and (not t.get("situations") or prefs["situation"] in t["situations"])
                and (not t.get("levels") or prefs["level"] in t["levels"])
                and all(not t.get(k) or any(rx.search(j) for j in wants) for k, rx in ONLY_FOR.items())
                and (not any(t.get(k) for k in NOT_FOR)
                     or any(FIELD_RX[f].search(j) for j in wants for f in t["fields"] if f in FIELD_RX)))

    # Tips for the person's kinds of job come first. 1 place in the turn is
    # for a tip for any job, and that place has a different one each time.
    special, seen = [], set()
    for f in job_fields(prefs):
        for t in tips:
            if f in t["fields"] and fits(t) and t["id"] not in seen:
                special.append((f, t))
                seen.add(t["id"])
    general = [("all", t) for t in tips if "all" in t["fields"] and fits(t) and t["id"] not in seen]
    week = NOW.toordinal() // 7
    turn = int(hashlib.sha256(str(sub.get("id") or "").encode()).hexdigest()[:8], 16)
    if not special and not general:
        return None
    if not special:
        field, tip = general[(week + turn) % len(general)]
    else:
        n = len(special) + bool(general)
        i = (week + turn) % n
        field, tip = special[i] if i < len(special) else general[((week + turn) // n) % len(general)]
    label = ("A tip for students and graduates" if field == "students"
             else "A tip for any job" if field == "all" or field not in FIELD_NAME
             else f"A tip for {FIELD_NAME[field]} jobs")
    return {**tip, "label": label}


def tip_checked(tip):
    d = _tip_date(tip["checked"])
    return f"{d.day} {d:%B %Y}" if d else ""


# ----------------------------------------------------------------------------
# email
# ----------------------------------------------------------------------------

# Same colours as docs/style.css: neutral type on a dark grey with a faint
# green tint. Green is only an accent (the top line, the brand, "New", links
# to support), so the job ads come first.
C = {"bg": "#121815", "head": "#eef2ef", "text": "#d5ddd8", "strong": "#eef2ef",
     "muted": "#97a59d", "link": "#9fd3b2", "rule": "#2b3630", "btn": "#2f7350",
     "accent": "#7fc49a"}
F = "'Source Sans 3','Segoe UI',Arial,sans-serif"
M = "'JetBrains Mono',ui-monospace,Menlo,Consolas,monospace"


def show_address(email):
    """The person's address as plain text. A long student address must wrap,
    or the whole email scrolls sideways. The "@" and the dots in their own
    spans: a client that makes addresses or domains into blue links finds no
    whole address or domain to link. Copying still gives the exact address."""
    def cut(part):
        return escape(part).replace(".", '<span style="color:inherit">.</span>')
    local, _, domain = email.partition("@")
    return (f'<span style="color:inherit;overflow-wrap:anywhere;word-break:break-word">'
            f'{cut(local)}<span style="color:inherit">@</span>{cut(domain)}</span>')


# The job type, as the email says it. Adzuna, NHS Jobs and Teaching Vacancies
# give it. Reed's search answer and Find an apprenticeship have no job type, so
# their ads show none. A value that is not in this list is not shown.
TYPE_TEXT = {"full_time": "full-time", "part_time": "part-time",
             "permanent": "permanent", "contract": "contract", "temp": "temporary"}


# The credit under each job ad: the service that has the ad. Adzuna's terms ask
# for "Jobs by Adzuna" on each Adzuna job ad.
CREDIT = {"adzuna": ("Jobs by Adzuna", "https://www.adzuna.co.uk"),
          "nhs": ("NHS Jobs", "https://www.jobs.nhs.uk"),
          "schools": ("Teaching Vacancies", "https://teaching-vacancies.service.gov.uk"),
          "apprenticeships": ("Find an apprenticeship", "https://www.findapprenticeship.service.gov.uk")}
# Teaching Vacancies gives its ads under the Open Government Licence, which
# asks for this line. Find an apprenticeship is a GOV.UK service too.
OGL_SOURCES = {"schools", "apprenticeships"}
OGL_URL = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
OGL_TEXT = "Some job ads in this email contain public sector information licensed under the Open Government Licence v3.0."


def job_type(job):
    """ "full-time, permanent", or "" when the board gives no job type. An ad
    for full-time or part-time work (Teaching Vacancies) says "or"."""
    have = job.get("types") or ()
    kind = ", ".join(text for t, text in TYPE_TEXT.items() if t in have)
    return kind.replace("full-time, part-time", "full-time or part-time")


def reasons(job):
    """The short line under each job: why it fits, the pay and the job type.
    The job type comes after the pay, or where the pay would be:
    "title match · junior · £24,000 · full-time, permanent · mentions SQL"."""
    why = [w for w in job["why"] if w not in ("new", "remote")]
    # "remote" always shows: it came 5th after title, level, pay and skills,
    # and the cut to 4 took it away from the best remote ads.
    why = why[:3] + ["remote"] if "remote" in job["why"] else why[:4]
    if kind := job_type(job):
        pay = [i + 1 for i, w in enumerate(why) if w.startswith("£") or w == job.get("pay_text")]
        rest = [i for i, w in enumerate(why) if w.startswith("mentions ") or w == "remote"]
        why.insert((pay or rest or [len(why)])[0], kind)
    return why


def age_text(days):
    """ "posted today", "posted 1 day ago", "posted 5 days ago", or "" when
    there is no date. "posted", so that it is not read as the closing day."""
    return ("" if days is None else "posted today" if days == 0
            else f"posted {days} day{'s' if days != 1 else ''} ago")


def closes_text(job):
    """ "closes today, Mon 4 Jan, at 9am", "closes tomorrow, Tue 5 Jan" or
    "closes in 3 days, Thu 7 Jan" when the
    ad closes in 7 days or less, else "". The time shows only for today and
    tomorrow, and only when the ad closes before the end of the day. Adzuna
    gives no closing date."""
    try:
        left = (datetime.strptime(job.get("closes") or "", "%Y-%m-%d").date() - TODAY).days
    except (TypeError, ValueError):
        return ""
    if not 0 <= left <= 7:
        return ""
    # The date too: the person can read the email days later.
    day = TODAY + timedelta(days=left)
    when = "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days"
    at = f", at {job['closes_time']}" if left <= 1 and job.get("closes_time") else ""
    return f"closes {when}, {day:%a} {day.day} {day:%b}{at}"


def tip_html(tip, st):
    """The tip block. The provider's name is the link, and the reader sees
    who can use it, what it costs, and when I checked it."""
    if not tip:
        return ""
    site = escape(st["site_url"].rstrip("/"), quote=True)
    link = f"color:{C['link']};text-decoration:underline"
    more = f'<a href="{site}/tips.html" style="color:{C["text"]};text-decoration:underline">See all tips</a>'
    return f"""
  <h2 style="margin:28px 0 0;padding-top:20px;border-top:1px solid {C['rule']};font:600 17px/1.4 {F};color:{C['head']}">{escape(tip['label'])}</h2>
  <p style="font:17px/1.5 {F};color:{C['text']};margin:8px 0 0"><a href="{escape(tip['url'], quote=True)}" style="{link}">{escape(tip['title'])}</a>&nbsp;· {escape(tip['cost'])}&nbsp;· {escape(tip['who'])}</p>
  <p style="font:17px/1.5 {F};color:{C['text']};margin:4px 0 0">{escape(tip['what'])}</p>
  <p style="font:15px/1.6 {F};color:{C['muted']};margin:4px 0 0">I checked this on {tip_checked(tip)}. Offers can change, so read the page first. I get nothing for this link. {more}</p>"""


def more_text(more, job):
    """ "3 more posts at Akari Care Limited": the start of the line for the
    posts in job["more"] (see pick_jobs)."""
    co = job["company"] if job["company"] not in HIDE else "this employer"
    return f"{len(more)} more post{'s' if len(more) != 1 else ''} at {co}"


def more_place(post, job):
    """The place of 1 post in that line, and its title when it is not the
    title of the job above it."""
    loc = post.get("location") if post.get("location") not in HIDE else ""
    return ", ".join(x for x in (post["title"] if post["dup"] != job["dup"] else "", loc) if x) or "another place"


def preheader(jobs):
    """The inbox text after the subject: the best job ad, its employer and its
    place ("Health Care Assistant at Aire Valley Surgery, Yeadon").
    The subject gives the number of ads and the place the person asked for;
    the best ad can be in another town. "Closes today" comes first when the
    best ad closes today, so a short preview does not cut it off."""
    top = jobs[0]
    co = top["company"] if top["company"] not in HIDE else ""
    loc = top["location"] if top["location"] not in HIDE else ""
    if loc and re.search(rf"\b{re.escape(loc)}\b", co, re.I):   # "St Leonard's Catholic School, Durham"
        loc = ""
    text = top["title"] + (f" at {co}" if co else "") + (f", {loc}" if loc else "")
    if closes_text(top).startswith("closes today"):
        text = f"Closes today{' at ' + top['closes_time'] if top.get('closes_time') else ''}: {text}"
    return text


def render(jobs, prefs, manage_url, st, email="", tip=None):
    """The job email. Links are underlined, the only filled shape is none:
    each job title IS the link, so nothing looks clickable that is not."""
    hi = f"Hi {escape(prefs['first_name'])}" if prefs["first_name"] else "Hi"
    what = escape(", ".join(prefs["wants"]))
    where = escape(place_text(prefs))
    site = escape(st["site_url"].rstrip("/"), quote=True)
    link = f"color:{C['link']};text-decoration:underline"
    title_link = f"color:{C['head']};text-decoration:underline"

    rows = []
    for j in jobs:
        days = days_ago(j.get("posted"))
        age, ends = age_text(days), closes_text(j)
        nowrap = lambda x: f'<span style="white-space:nowrap">{x}</span>'
        # "&nbsp;·" keeps each dot at the end of a line, not at the start of the next.
        meta = "&nbsp;· ".join([escape(x) for x in (j["company"], j["location"]) if x and x not in HIDE]
                               + ([nowrap(age)] if age else []))
        if ends:
            # A closing date in 7 days or less is in bold, in the brightest text
            # colour: weight, not colour, shows that it matters.
            # Each part stays on one line, but the text can break at its
            # commas: "closes tomorrow, Fri 25 Dec, at 12:05pm" is too wide
            # for a 320px phone on one line.
            ends = ", ".join(nowrap(escape(x)) for x in ends.split(", "))
            meta += ("&nbsp;· " if meta else "") + f'<strong style="font-weight:600;color:{C["strong"]}">{ends}</strong>'
        new = (f'<span style="font:600 13px {F};color:{C["accent"]}">New</span>&nbsp; '
               if days is not None and days <= 2 else "")
        # The pay and the job type each stay on one line.
        why = [nowrap(escape(w)) if w.startswith("£") or w in (job_type(j), j.get("pay_text")) else escape(w)
               for w in reasons(j)]
        url = escape(j["url"], quote=True)
        also = ""
        if more := j.get("more"):
            places = "&nbsp;· ".join(f'<a href="{escape(x["url"], quote=True)}" style="{link}">{escape(more_place(x, j))}</a>'
                                     for x in more)
            also = (f'\n  <p style="font:17px/1.5 {F};color:{C["text"]};margin:4px 0 0">'
                    f'{escape(more_text(more, j))}: {places}</p>')
        name, home = CREDIT.get(j.get("source"), ("", ""))
        # The credit is the last fact, after the why line, as in the plain
        # text: the facts that help the person choose come first.
        if name:
            why.append(f'<a href="{home}" style="color:{C["muted"]};text-decoration:underline;white-space:nowrap">{name}</a>')
        why = "&nbsp;· ".join(why)
        facts = f'\n  <p style="font:17px/1.5 {F};color:{C["text"]};margin:4px 0 0">{meta}</p>' if meta else ""
        why = f'\n  <p style="font:400 15px/1.5 {F};color:{C["muted"]};margin:4px 0 0">{why}</p>' if why else ""
        # The title is a heading, so a screen reader can jump from job to job,
        # and each job's details come after its title, as in the plain text.
        rows.append(f"""
<tr><td style="padding:20px 0;border-top:1px solid {C['rule']};word-wrap:break-word">
  <h2 style="margin:0;font:600 21px/1.3 {F};color:{C['head']}">{new}<a href="{url}" style="font:600 21px/1.3 {F};{title_link}">{escape(j['title'])}</a></h2>{facts}{why}{also}
</td></tr>""")

    support = ""
    links = [(st["coffee_url"], "buy me a coffee"), (st["monthly_url"], "give £1 a month")]
    links = [f'<a href="{escape(u, quote=True)}" style="{link}">{t}</a>' for u, t in links if u]
    if links:
        support = f"""
  <p style="font:17px/1.6 {F};color:{C['text']};margin:28px 0 0;padding-top:20px;border-top:1px solid {C['rule']}">
    One person runs this for free. If it helps you, you can {' or '.join(links)}. It is optional.
  </p>"""

    ogl = ""
    if any(j.get("source") in OGL_SOURCES for j in jobs):
        licence = (f'<a href="{OGL_URL}" style="color:{C["text"]};text-decoration:underline">'
                   "Open Government Licence v3.0</a>")
        ogl = (f'<p style="font:15px/1.6 {F};color:{C["muted"]};margin:28px 0 0">'
               + OGL_TEXT.replace("Open Government Licence v3.0", licence) + "</p>\n  ")
    n = len(jobs)
    # The inbox shows this after the subject. Without it, it shows the brand
    # and the heading again. The filler stops the body text from following it.
    pre = escape(preheader(jobs))
    # "light only" stops the Gmail apps' dark mode from changing these colours.
    # They ignore "dark". Every colour here is set, so the email stays dark.
    return f"""<!doctype html>
<html lang="en-GB" dir="ltr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">
<meta name="format-detection" content="telephone=no,date=no,address=no,email=no">
<style>a[x-apple-data-detectors]{{color:inherit!important;text-decoration:none!important;font:inherit!important}}</style>
<title>{escape(st['brand_name'])}</title></head>
<body style="margin:0;padding:0;background:{C['bg']}">
<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all;color:{C['bg']}">{pre}{'&#847;&zwnj;&nbsp;' * 40}</div>
<!-- Outlook for Windows ignores max-width on a div, so it gets a fixed-width table. -->
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{C['bg']}" lang="en-GB" dir="ltr"><tr><td style="padding:28px 16px">
<!--[if mso]><table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
<div style="max-width:600px;margin:0 auto;overflow-wrap:anywhere;word-break:break-word">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td style="font:600 13px {M};color:{C['accent']};border-top:3px solid {C['btn']};padding-top:16px">{escape(st['brand_name'])}</td></tr></table>
  <h1 style="font:600 28px/1.2 {F};color:{C['head']};margin:16px 0 8px">{hi}, {n} job ad{'s' if n != 1 else ''} for&nbsp;you</h1>
  <p style="font:17px/1.5 {F};color:{C['text']};margin:0 0 20px">{what} · {where}.{' The best job ads are at the top.' if n > 1 else ''}</p>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;border-collapse:collapse;table-layout:fixed">{''.join(rows)}</table>
  <p style="font:17px/1.6 {F};color:{C['text']};margin:8px 0 0">
    Apply early. Many employers read applications as they arrive.
  </p>{tip_html(tip, st)}{support}
  {ogl}<p style="font:15px/2 {F};color:{C['muted']};margin:28px 0 0">
    You get this because you signed up at <a href="{site}/" style="color:{C['text']};text-decoration:underline">{escape(st['brand_name'])}</a>.
  </p>
  <p style="font:15px/2 {F};color:{C['muted']};margin:12px 0 0">
    To change your settings, <a href="{site}/" style="color:{C['text']};text-decoration:underline">send the form again</a> with {show_address(email) if email else 'this email address'}. Your new settings replace all your earlier settings. Send all of them again, not only the changes. I send you a link to confirm them. Until you confirm, your current settings stay.<br>
    <a href="{escape(manage_url, quote=True)}" style="color:{C['text']};text-decoration:underline">Unsubscribe and delete my details</a>
  </p>
</div>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table>
</body></html>"""


def subject_line(jobs, prefs):
    n = len(jobs)
    what = prefs["wants"][0] if len(prefs["wants"]) == 1 else "matching"
    what = re.sub(r"\s+jobs?$", "", what, flags=re.I)       # "marketing jobs" -> "marketing"
    if len(what) > 30:
        what = "matching"
    where = f" near {prefs['location']}" if prefs["location"] else ""
    if prefs.get("remote_only"):
        where = ", remote only"
    elif prefs["remote"]:
        where += " or remote" if prefs["location"] else ", remote included"
    # The UK date, as in closes_text(): a manual run after 23:00 UTC in summer is the next day.
    return f"{n} {what} job ad{'s' if n != 1 else ''}{where} · {TODAY:%a} {TODAY.day} {TODAY:%b}"


def render_text(jobs, prefs, manage_url, st, email="", tip=None):
    """The plain-text part. Same content as the HTML, for text-only readers."""
    n = len(jobs)
    hi = f"Hi {prefs['first_name']}" if prefs["first_name"] else "Hi"
    where = place_text(prefs)
    lines = [f"{hi}, {n} job ad{'s' if n != 1 else ''} for you",
             f"{', '.join(prefs['wants'])} - {where}." + (" The best job ads are at the top." if n > 1 else ""), ""]
    for j in jobs:
        days = days_ago(j.get("posted"))
        age = age_text(days)
        why = " · ".join(reasons(j))
        meta = " · ".join(x for x in (j["company"], j["location"], age, closes_text(j)) if x and x not in HIDE)
        # "New: " as in the HTML heading. The ad's own link comes first under
        # its title, before any credit link.
        lines += [("New: " if days is not None and days <= 2 else "") + j["title"], f"  {j['url']}"]
        lines += [f"  {meta}"] if meta else []
        lines += [f"  {why}"] if why else []
        # The credit before the "more" line, as in the HTML: after the list it
        # reads as 1 more post ("NHS Jobs: https://www.jobs.nhs.uk").
        name, home = CREDIT.get(j.get("source"), ("", ""))
        lines += [f"  {name}: {home}"] if name else []
        if more := j.get("more"):
            lines += [f"  {more_text(more, j)}:"] + [f"    {more_place(x, j)}: {x['url']}" for x in more]
        lines += [""]
    site = st["site_url"].rstrip("/") + "/"
    lines += ["Apply early. Many employers read applications as they arrive.", ""]
    if tip:
        lines += [tip["label"], f"{tip['title']} - {tip['cost']} - {tip['who']}", tip["what"], tip["url"],
                  f"I checked this on {tip_checked(tip)}. Offers can change, so read the page first. "
                  "I get nothing for this link.",
                  f"See all tips: {site}tips.html", ""]
    support = [f"{t}: {u}" for u, t in ((st["coffee_url"], "Buy me a coffee"), (st["monthly_url"], "Give £1 a month")) if u]
    if support:
        lines += ["One person runs this for free. If it helps you, you can support it. It is optional."] + support + [""]
    if any(j.get("source") in OGL_SOURCES for j in jobs):
        lines += [OGL_TEXT, OGL_URL, ""]
    lines += [f"You get this because you signed up at {st['brand_name']}.",
              f"To change your settings, send the form again with {email or 'this email address'}.",
              "Your new settings replace all your earlier settings. Send all of them again, not only the changes.",
              "I send you a link to confirm them. Until you confirm, your current settings stay.",
              "The form:", site, "",
              "Unsubscribe and delete my details:", manage_url]
    return "\n".join(lines)


class SendLimit(Exception):
    """The email service says no more emails for now (Resend 429)."""


def send(to, subject, html, text, manage_url, st, once_key=""):
    headers = {"List-Unsubscribe": f"<{manage_url}>"}
    key = env("RESEND_API_KEY")
    if key:
        auth = {"Authorization": f"Bearer {key}"}
        if once_key:
            # If a send times out but did go out, a retry with the same key
            # does not send it again (Resend keeps the key for 24 hours).
            auth["Idempotency-Key"] = once_key
        timeouts = 0
        for attempt in (1, 2, 3):
            try:
                r = requests.post("https://api.resend.com/emails", timeout=TIMEOUT, headers=auth,
                                  json={"from": st["email_from"], "to": [to], "subject": subject,
                                        "html": html, "text": text, "headers": headers})
            except (requests.Timeout, requests.ConnectionError):
                # It may still go out. Wait, then try with the same Idempotency-Key:
                # Resend does not send a second copy. No answer twice: Resend is
                # down, so stop the run; the people not emailed go first next time.
                timeouts += 1
                if timeouts == 2 or attempt == 3:
                    raise SendLimit("Resend did not answer")
                time.sleep(5)
                continue
            # 409 "concurrent": Resend is still sending the first try with this key
            busy = r.status_code == 409 and "concurrent" in r.text
            if not (r.status_code == 429 or busy) or attempt == 3:
                break
            time.sleep(5 if busy else 2)     # 2 a second is the limit
        if r.status_code == 429:
            raise SendLimit(r.text[:200])
        if r.status_code >= 300:
            raise RuntimeError(f"Resend {r.status_code}: {r.text[:200]}")
        return

    user, pw = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS")
    if not (user and pw):
        raise RuntimeError("no RESEND_API_KEY and no SMTP_USER / SMTP_PASS")
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, formataddr((st["brand_name"], user)), to
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=user.split("@")[-1])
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
        {"title": "Junior Data Analyst", "company": "Millbrook Analytics", "location": "Manchester",
         "posted": (NOW - day * 0).isoformat(), "url": "https://example.com/1", "source": "reed",
         "why": ["title match", "junior", "£26,000-£30,000", "new"]},
        {"title": "Graduate Developer (Python)", "company": "Larkfield Software", "location": "Salford",
         "posted": (NOW - day * 2).isoformat(), "url": "https://example.com/2", "source": "adzuna",
         "why": ["close title match", "mentions Python, SQL", "new"]},
        {"title": "Data Analyst - Remote", "company": "Hollin Health", "location": "UK (remote)",
         "posted": (NOW - day * 5).isoformat(), "url": "https://example.com/3", "source": "reed",
         "closes": (NOW + day * 3).date().isoformat(), "why": ["title match", "remote", "£28,000"]},
    ]
    st = {**st, "coffee_url": st["coffee_url"] or "https://ko-fi.com/",
          "monthly_url": st["monthly_url"] or "https://ko-fi.com/"}
    # The first data tip, so the sample does not change from week to week.
    tip = next(({**t, "label": "A tip for data jobs"} for t in load_tips() if "data" in t["fields"]), None)
    html = render(jobs, prefs, st["site_url"].rstrip("/") + "/unsubscribe.html?token=preview", st,
                  email="sam@example.com", tip=tip)
    # The sign-up page shows this file in a frame: links must open a new tab,
    # not load inside the frame.
    html = html.replace("<head>", '<head><base target="_blank">', 1)
    # Only in this sample file, not in the job emails: no scripts, images,
    # fonts or forms, only the email's own styles.
    html = html.replace('<meta charset="utf-8">', '<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" '
                        """content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""", 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {path}")


PAGE_HEAD = """<!doctype html>
<html lang="en-GB">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' https://*.supabase.co; img-src 'self'; font-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Tips for your next job - Low Noise</title>
  <meta name="description" content="Free courses, work experience, paid training jobs, grants and exam discounts for many kinds of job in the UK, on the providers' own pages.">
  <meta name="theme-color" content="#121815">
  <link rel="icon" href="favicon.svg" type="image/svg+xml">
  <link rel="preload" href="fonts/source-sans-3.woff2" as="font" type="font/woff2" crossorigin>
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <div class="wrap">
    <header class="top">
      <a class="brand" href="./"><span class="pill" aria-hidden="true"></span><span data-brand>Low Noise</span></a>
      <nav aria-label="Page"><a href="tips.html" aria-current="page">Tips</a><a href="privacy.html">Privacy</a></nav>
    </header>
    <main class="page">
      <div class="prose">
"""
PAGE_FOOT = """      </div>
    </main>
    <footer>
      <span data-brand>Low Noise</span> · <a href="./">Home</a> · <a href="tips.html" aria-current="page">Tips</a> · <a href="privacy.html">Privacy</a>
    </footer>
  </div>

  <script src="config.js"></script>
  <script src="app.js"></script>
</body>
</html>
"""


def tips_page(path):
    """docs/tips.html: every tip that can go out today, by kind of job.
    Made from docs/tips.json, so the page and the emails say the same."""
    tips = load_tips(TIPS_FILE)
    # "Apprenticeships" is a page-only group: the tips with "apprentice" in
    # the title, so a person who wants one finds them all in 1 place.
    groups = ([("all", "Any job"), ("students", "Students and graduates"), ("apprenticeships", "Apprenticeships")]
              + list(FIELD_NAME.items()))
    newest = max((_tip_date(t["checked"]) for t in tips), default=None)
    out = [PAGE_HEAD,
           "        <h1>Tips for your next job</h1>\n",
           "        <p>Free courses, work experience, paid training jobs, grants and exam discounts, "
           "on the providers' own pages. The job email can add 1 tip a week for the job that you want. "
           "A tip can be in more than 1 group.</p>\n"]
    shown = [(k, name.capitalize() if k not in ("hr", "it_support") else name,
              [t for t in tips if k in t["fields"] or k == "apprenticeships" and "apprentice" in t["title"].lower()])
             for k, name in groups]
    shown = [g for g in shown if g[2]]
    # The list of kinds comes before the long note, so it is on the first screen of a phone.
    out.append('        <nav id="kinds" aria-labelledby="kinds-label"><p id="kinds-label" class="label">Go to your kind of job</p>'
               '<ul class="jump">'
               + "".join(f'<li><a href="#{k}">{escape(n)}</a></li>' for k, n, _ in shown) + "</ul></nav>\n")
    out.append(f"        <p>I checked each tip on the date that it shows{f' (the newest on {newest.day} {newest:%B %Y})' if newest else ''}. "
               "Offers can change, so read the page first. I get nothing for these links, "
               "and I do not work with these providers.</p>\n")
    for k, name, items in shown:
        out.append(f'        <h2 id="{k}">{escape(name)}</h2>\n        <ul class="tip-list">\n')
        for t in items:
            ends = t.get("ends") or ""
            ends = f" Ends {_tip_date(ends).day} {_tip_date(ends):%B %Y}." if _tip_date(ends) else ""
            # The site that the link opens ("on gov.uk"), and a label on the
            # "who" line, so the 2 parts of the grey line are clear.
            host = (urlparse(t["url"]).hostname or "").removeprefix("www.")
            out.append(f'          <li><a href="{escape(t["url"], quote=True)}">{escape(t["title"])}</a>'
                       f'<span class="tip-meta"> on {escape(host)} · {escape(t["cost"])} · For: {escape(t["who"])}</span>'
                       f'<br>{escape(t["what"])}'
                       f'<br><span class="tip-meta">Checked on {tip_checked(t)}.{ends}</span></li>\n')
        out.append('        </ul>\n        <p class="back"><a href="#kinds">Back to the kinds of job</a></p>\n')
    out.append(PAGE_FOOT)
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(out))
    print(f"Wrote {path} ({len(tips)} tips)")


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def safe(e):
    """Error text for the public log, with any key, email address and id taken out."""
    # An address can hold an apostrophe (o'neil@...), so the part before @ may
    # too. Taking out a little more than the address is safe.
    text = str(e)
    # A service can echo a key in its error text. GitHub hides only the whole
    # key, and the cut at the end can leave a part of it: take keys out first.
    for name in SECRET_ENV:
        if len(env(name)) >= 6:
            text = text.replace(env(name), "<key>")
    text = re.sub(r"[^\s@\"<>]+@[^\s@\"'<>]+", "<email>", text)
    # A Supabase error can name the person's row id ("Key (subscriber_id)=(...)").
    text = re.sub(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<id>", text)
    return text[:120]


# Counts for the "quality:" lines at the end of the run log.
COUNTS = Counter()
EMAILED = {}                 # person id -> the scores of the ads in their email


def quality(subs, searcher, st, dry_run):
    """Print the run's quality: lines. The log is public: numbers and fixed
    words only, never an address, a name, a job word, a place or ad text.
    SUBSCRIBERS.md says what each line means."""
    c = COUNTS
    print(f"  quality: searches {len(searcher.cache)}, shared {c['shared searches']}")
    why = {k.removeprefix("not a fit: "): n for k, n in c.most_common() if k.startswith("not a fit: ")}
    fit = c["ads new"] - sum(why.values())
    print(f"  quality: ads found {c['ads found']}, left after each step: new {c['ads new']}, a fit {fit}, "
          f"score {int(st['min_score'])}+ {fit - c['ads low score']}, "
          f"up to {int(st['max_jobs_per_email'])} an email {c['ads picked']}")
    print("  quality: why not a fit: " + (", ".join(f"{k} {n}" for k, n in why.items()) or "none"))
    scores = sorted(n for v in EMAILED.values() for n in v)
    print(f"  quality: emails {'to send (dry run)' if dry_run else 'sent'} {len(EMAILED)}, ads in them {len(scores)}"
          + (f", scores lowest {scores[0]}, middle {scores[len(scores) // 2]}, highest {scores[-1]}" if scores else "")
          + (f", with a tip {c['emails with a tip']}" if scores and not dry_run else ""))
    checked, not_due, reached = c["people checked"], c["people not due"], c["people reached"]
    print(f"  quality: people {len(subs)}: checked {checked}, check failed {reached - checked - not_due}, "
          f"not due {not_due}, not reached {len(subs) - reached}")
    # Only people who confirmed 14 or more days ago can go 14 days without one.
    cut = NOW - timedelta(days=14)
    quiet = sum(1 for x in subs if x.get("id") not in EMAILED
                and (parse_date(x.get("confirmed_at")) or NOW) <= cut
                and (parse_date(x.get("last_sent_at")) or cut) <= cut)
    print(f"  quality: people with no job email for 14+ days: {quiet}")
    print("  quality: board errors: " + (", ".join(f"{k} x{n}" for k, n in sorted(searcher.errors.items()))
                                         or "none"))


def run_one(sub, db, searcher, st, args, who):
    """Check one subscriber. Returns sent, nothing, failed, skip or later."""
    COUNTS["people reached"] += 1
    prefs = clean_prefs(sub.get("prefs"))
    if not prefs["wants"] or not (args.force or is_due(sub, prefs)):
        COUNTS["people not due"] += 1
        return "skip"

    head = bool(sub.get("last_checked_at")) and not COUNTS["checked before and due"]
    COUNTS["checked before and due"] += bool(sub.get("last_checked_at"))
    if searcher.need(prefs) > searcher.room() and not head:
        # Too few API calls left for all of this person's searches. A check
        # with only some of them puts the person last: they go first next run.
        # But the person checked longest ago goes with the calls left: new
        # sign-ups go first, and could leave too few calls every day.
        COUNTS["people reached"] -= 1
        return "later"
    searcher.answered = 0
    found = jobs_for(prefs, searcher)
    if not searcher.answered:
        # Every board failed or had no budget: this is not "no new job ads".
        print(f"  {who:<5} no job board answered - try again next run")
        return "failed"
    already = db.sent_keys(sub["id"])
    # One board can list a copy some days after the other, and keeps it for
    # max_days_old: hold title+company a week longer than that.
    jobs = pick_jobs(found, prefs, already, int(st["max_jobs_per_email"]), int(st["min_score"]),
                     repost_days=int(st["max_days_old"]) + 7)
    COUNTS["people checked"] += 1
    print(f"  {who:<5} {len(found):>4} found, {len(jobs):>2} to send")

    if args.dry_run:
        # GitHub Actions logs are public in a public repo, and job titles show
        # what a person wants. Show them only on your own computer.
        if not os.getenv("GITHUB_ACTIONS"):
            for j in jobs[:5]:
                print(f"           {j['score']:>3}  {j['company'][:22]:<24} {j['title'][:50]}")
        if jobs:
            EMAILED[sub["id"]] = [j["score"] for j in jobs]
        return "nothing" if not jobs else "skip"

    # Also tells us if the person unsubscribed while we searched.
    if not db.mark_checked(sub["id"]):
        print(f"  {who:<5} unsubscribed during the run - not sent")
        return "skip"
    if not jobs:
        return "nothing"

    manage = st["site_url"].rstrip("/") + f"/unsubscribe.html?token={sub['manage_token']}"
    once = hashlib.sha256(f"{sub['id']}|{'|'.join(sorted(j['key'] for j in jobs))}".encode()).hexdigest()
    # A problem with a tip never stops the job email: the email goes without it.
    try:
        spot = searcher._place(prefs["location"]) if prefs["location"] else None
        tip = pick_tip(sub, prefs, (spot or {}).get("country", ""))
    except Exception as e:                                       # noqa: BLE001
        print(f"  ! no tip for {who}: {safe(e)}")
        tip = None
    COUNTS["emails with a tip"] += bool(tip)
    try:
        send(sub["email"], subject_line(jobs, prefs), render(jobs, prefs, manage, st, sub["email"], tip),
             render_text(jobs, prefs, manage, st, sub["email"], tip), manage, st, once_key=once)
    except Exception as e:                                       # noqa: BLE001
        # Not sent, so not checked: this person goes first on the next run.
        try:
            db.unmark_checked(sub["id"], sub.get("last_checked_at"))
        except Exception as e2:                                  # noqa: BLE001
            # Then this person waits until their next send day.
            print(f"  ! could not put {who} first for the next run: {type(e2).__name__}")
        if isinstance(e, SendLimit):
            raise
        print(f"  ! send failed for {who}: {safe(e)}")
        return "failed"
    time.sleep(0.6)                          # Resend free tier: 2 requests a second
    try:
        # the link, title+company and title+company+town: see pick_jobs
        # The posts in a "more" line count as sent too: the person saw them
        # with their links, so they must not come back as cards later.
        shown = jobs + [x for j in jobs for x in j.get("more", ())]
        db.record_sent(sub["id"], sorted({k for j in shown for k in (j["key"], j["dup"], j["place"])}))
    except Exception as e:                                       # noqa: BLE001
        COUNTS["history not saved"] += 1
        print(f"  ! sent to {who}, but could not save the history: {safe(e)}")
    EMAILED[sub["id"]] = [j["score"] for j in jobs]
    return "sent"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="search and print, send nothing")
    ap.add_argument("--only", help="run for this one email address")
    ap.add_argument("--force", action="store_true", help="ignore the send days (testing)")
    ap.add_argument("--preview", metavar="FILE", help="write a sample email and stop")
    ap.add_argument("--tips-page", metavar="FILE", help="write the tips page from docs/tips.json and stop")
    args = ap.parse_args()

    st = settings()
    if args.tips_page:
        tips_page(args.tips_page)
        return
    if args.preview:
        preview(args.preview, st)
        return

    url, key = env("SUPABASE_URL"), env("SUPABASE_SERVICE_KEY")
    if not (url and key):
        sys.exit("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set")
    db = DB(url, key)

    deadline = time.monotonic() + float(st["max_run_minutes"]) * 60
    print(f"Run: {NOW:%Y-%m-%d %H:%M} UTC  subscribers{' (dry run)' if args.dry_run else ''}")
    if not args.dry_run:
        try:
            db.cleanup()
        except Exception as e:                                   # noqa: BLE001
            # The job emails still go. The next run deletes these rows.
            print(f"  ! cleanup failed ({type(e).__name__}) - old rows stay until the next run")

    subs = db.active_subscribers()
    # The cap is for the day, not for each run: a second run on the same day
    # (a re-run, or a manual run) sent 50 more, and with the confirmation
    # emails that went past Resend's 100 a day. 20 hours, not the UK day, so
    # that room for confirmation emails stays after a late run.
    recent = NOW - timedelta(hours=20)
    sent_before = sum(1 for x in subs if (parse_date(x.get("last_sent_at")) or recent) > recent)
    cap = max(0, int(st["max_emails_per_run"]) - sent_before)
    if args.only:
        subs = [s for s in subs if s["email"] == args.only.lower().strip()]
    print(f"  {len(subs)} active subscribers")

    searcher = Searcher(int(st["max_calls_per_source"]), int(st["max_days_old"]))
    sent = skipped = failed = later = 0
    COUNTS.clear()                           # a test can run main() twice
    EMAILED.clear()

    for i, sub in enumerate(subs, 1):
        # The repo is public, so its run logs are too: print a number, never
        # an address or what the person wants.
        who = f"#{i}"
        if searcher.out_of_budget():
            if all(b in searcher.down for b in searcher.main_boards()):
                print("  ! " + " and ".join(BOARD_NAMES[b] for b in searcher.main_boards())
                      + " failed (see above) - the people not checked go first on the next run")
            else:
                print("  ! API budget used up - the people not checked go first on the next run")
            break
        if sent >= cap:
            # Resend's free plan has 100 emails a day for job emails and
            # confirmation emails together. Keep room for confirmations.
            print(f"  ! {sent + sent_before} job emails sent today, the most for one day - "
                  "the people not checked go first on the next run")
            break
        if time.monotonic() > deadline:
            print(f"  ! the run reached {st['max_run_minutes']} minutes - "
                  "the people not checked go first on the next run")
            break
        try:
            result = run_one(sub, db, searcher, st, args, who)
        except SendLimit as e:
            failed += 1
            print(f"  ! the email service limit is reached ({safe(e)[:80]}) - "
                  "the people not emailed go first on the next run")
            break
        except Exception as e:                                   # noqa: BLE001
            # One bad row or one failed request must not stop everyone else.
            result = "failed"
            print(f"  ! error for {who}: {type(e).__name__}: {safe(e)}")
        sent += result == "sent"
        skipped += result == "nothing"
        failed += result == "failed"
        later += result == "later"

    if later:
        print(f"  ! {later} not checked: too few API calls left for all their searches - "
              "they go first on the next run")
    try:
        quality(subs, searcher, st, args.dry_run)
    except Exception as e:                                       # noqa: BLE001
        print(f"  quality: no summary this time ({type(e).__name__})")   # counts never stop the run
    print(f"  sent {sent}, nothing new for {skipped}, failed {failed}, API calls "
          + " ".join(f"{src}={n}" for src, n in searcher.calls.items()))
    # A failed run (red in GitHub Actions) makes GitHub email the owner. Red
    # means "you must look": nobody got an email because of failures, the
    # main boards failed, a board refused its key, or no history was saved.
    # Some people failing, a limit, or 22 minutes stays green: the next run
    # puts those people first, and the lines above say so.
    why = []
    if failed and not sent:
        why.append(f"no email sent, {failed} failed")
    if all(b in searcher.down for b in searcher.main_boards()):
        why.append("the main job boards failed")
    why += [f"{BOARD_NAMES[b]} refused the key ({w})" for b, w in sorted(searcher.down.items())
            if b in ("adzuna", "reed") and w in ("401", "403")]      # NHS Jobs has no key
    if sent and COUNTS["history not saved"] >= sent:
        why.append("no history saved, so the same ads go again")
    if why:
        print("  RUN FAILED: " + "; ".join(why) + ' - see "When a run fails" in SUBSCRIBERS.md')
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main())
