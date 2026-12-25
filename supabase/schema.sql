-- ============================================================================
-- Low Noise: subscriber sign-ups
--
-- Run this once in Supabase: Dashboard > SQL Editor > New query > paste > Run.
-- It is safe to run again. It makes only what is missing and replaces the
-- functions with the latest version.
--
-- How it fits together:
--   * The sign-up page (docs/index.html) calls public.subscribe() with the
--     public "anon" key. That key can call 4 functions and nothing else.
--   * subscribe() saves the details as PENDING and sends a confirmation email
--     through Resend (pg_net does the HTTP call from inside the database).
--   * The link in that email opens docs/confirm.html. When the person presses
--     Confirm there, it calls public.confirm_subscription(). Only then does the
--     person get job emails. (Not on page load: link scanners open every link.)
--   * subscribers.py (GitHub Actions, once a day) reads active subscribers with
--     the SECRET service key and sends each person their own digest.
--   * The unsubscribe link deletes the person's row and everything sent to them.
--
-- After you run this file, do the 2 steps at the bottom (Resend key, settings).
-- ============================================================================

create extension if not exists pg_net with schema extensions;

create schema if not exists private;
revoke all on schema private from public;
revoke all on schema private from anon, authenticated;


-- ----------------------------------------------------------------------------
-- tables
-- ----------------------------------------------------------------------------

-- Settings that the confirmation email needs. Edit them in Table Editor
-- (choose the "private" schema) or with the UPDATE statements at the bottom.
create table if not exists private.settings (
  key   text primary key,
  value text not null
);

insert into private.settings (key, value) values
  ('site_url',   'https://mrspoonpog.github.io/Jobs-Search-Assistant'),
  ('email_from', 'Low Noise <jobs@YOUR-DOMAIN.co.uk>'),
  ('brand_name', 'Low Noise'),
  -- Confirmation emails share the Resend quota (free plan: 100 a day) with
  -- the job emails. These caps keep a flood of fake sign-ups from using it up.
  ('confirm_emails_per_hour', '20'),
  ('confirm_emails_per_day',  '50')
on conflict (key) do nothing;


-- One row per confirmation email sent: the time only, no address.
-- subscribe() counts these for the caps above and deletes rows after 2 days.
create table if not exists private.confirm_log (
  sent_at timestamptz not null default now()
);

create index if not exists confirm_log_sent_at_idx on private.confirm_log (sent_at);


create table if not exists public.subscribers (
  id              uuid primary key default gen_random_uuid(),
  email           text not null unique,
  status          text not null default 'pending'
                    check (status in ('pending', 'active')),
  prefs           jsonb,          -- live preferences (set on confirm)
  pending_prefs   jsonb,          -- waiting for the person to click confirm
  manage_token    uuid not null default gen_random_uuid(),  -- unsubscribe link
  confirm_token   uuid,
  confirm_sent_at timestamptz,
  created_at      timestamptz not null default now(),
  confirmed_at    timestamptz,
  last_sent_at    timestamptz
);

-- Columns added after the first version. "add column if not exists" makes
-- this safe on a database made from an older copy of this file.
alter table public.subscribers add column if not exists last_checked_at timestamptz;  -- last daily check, match or not
alter table public.subscribers add column if not exists confirm_count   integer not null default 0;  -- confirmation emails since confirm_window
alter table public.subscribers add column if not exists confirm_window  timestamptz;

create index if not exists subscribers_status_idx  on public.subscribers (status);
create index if not exists subscribers_confirm_idx on public.subscribers (confirm_token);
create index if not exists subscribers_manage_idx  on public.subscribers (manage_token);
create index if not exists subscribers_sent_idx    on public.subscribers (confirm_sent_at);


-- One row per job already emailed to a person, so nobody sees a job twice.
create table if not exists public.sent_jobs (
  subscriber_id uuid not null references public.subscribers (id) on delete cascade,
  job_key       text not null,
  sent_at       timestamptz not null default now(),
  primary key (subscriber_id, job_key)
);

create index if not exists sent_jobs_sent_at_idx on public.sent_jobs (sent_at);


-- Lock the tables. RLS on with NO policies means the public anon key cannot
-- read or write a single row. Only the service key (GitHub Actions, with the
-- grants below) and the functions below can.
alter table public.subscribers enable row level security;
alter table public.sent_jobs   enable row level security;
alter table private.settings   enable row level security;
alter table private.confirm_log enable row level security;

revoke all on public.subscribers from anon, authenticated;
revoke all on public.sent_jobs   from anon, authenticated;
revoke all on private.settings   from anon, authenticated;
revoke all on private.confirm_log from anon, authenticated;

-- The daily run (subscribers.py) uses the secret service key, which acts as
-- service_role. Supabase projects made after May 2026 do not give new tables
-- in "public" to service_role, so give it the rights the daily run uses.
-- Without this, the run stops with "42501 permission denied".
grant select, insert, update, delete on public.subscribers to service_role;
grant select, insert, update, delete on public.sent_jobs   to service_role;


-- ----------------------------------------------------------------------------
-- private helpers (not reachable through the API)
-- ----------------------------------------------------------------------------

-- Every function sets search_path to "pg_catalog, pg_temp", not to ''.
-- With '', PostgreSQL looks in pg_temp FIRST for type names, so a session
-- could make "text" its own type and run its code as the owner of the function.

create or replace function private.setting(p_key text)
returns text
language sql
stable
security definer
set search_path = pg_catalog, pg_temp
as $$
  select value from private.settings where key = p_key
$$;


-- HTML-escape text before it goes into an email.
create or replace function private.h(t text)
returns text
language sql
immutable
set search_path = pg_catalog, pg_temp
as $$
  select replace(replace(replace(replace(replace(coalesce(t, ''),
         '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '"', '&quot;'), '''', '&#39;')
$$;


create or replace function private.send_email(p_to text, p_subject text,
                                              p_html text, p_text text)
returns void
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
  v_key text;
begin
  select decrypted_secret into v_key
    from vault.decrypted_secrets
   where name = 'resend_api_key';

  if v_key is null then
    raise exception 'resend_api_key is missing from Vault (see the bottom of schema.sql)';
  end if;

  -- pg_net queues this and sends it after the transaction commits.
  perform net.http_post(
    url     := 'https://api.resend.com/emails',
    headers := jsonb_build_object('Authorization', 'Bearer ' || v_key,
                                  'Content-Type',  'application/json'),
    body    := jsonb_build_object('from',    private.setting('email_from'),
                                  'to',      jsonb_build_array(p_to),
                                  'subject', p_subject,
                                  'html',    p_html,
                                  'text',    p_text,
                                  -- a new id each time: Gmail does not join repeat
                                  -- confirmation emails into one thread and hide
                                  -- the newest button behind "..."
                                  'headers', jsonb_build_object('X-Entity-Ref-ID',
                                                                gen_random_uuid()::text))
  );
end;
$$;


-- The first version also took a first name. Anyone can type anything in the
-- form, so the confirmation email no longer shows any text from it.
drop function if exists private.send_confirm_email(text, text, uuid, boolean);

create or replace function private.send_confirm_email(p_to text, p_token uuid,
                                                      p_is_update boolean)
returns void
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
  v_brand text := coalesce(private.setting('brand_name'), 'Low Noise');
  v_link  text := rtrim(private.setting('site_url'), '/') || '/confirm.html?token=' || p_token;
  v_head  text := case when p_is_update then 'Confirm your new settings' else 'Confirm your email address' end;
  -- "the link below" is true in both parts: a button in HTML, a link in text.
  v_line  text := case when p_is_update
                       then 'Someone asked to change the settings for your job emails. If this was you, open the link below. That page shows the new settings. If they are correct, press Confirm to apply them.'
                       else 'Open the link below. Then press Confirm on that page. After that, I search for new job ads the next time my daily search runs, early in the morning (UK time). Then I search on the days that you chose. I email you only when I find new job ads that fit your settings.' end;
  -- The button only opens the page; the person confirms there.
  v_btn   text := 'Open the confirmation page';
  v_foot  text := case when p_is_update
                       then 'The link works for 7 days. If you did not ask for this, ignore this email. Your current settings stay as they are.'
                       else 'The link works for 7 days. If you did not ask for this, ignore this email. Nothing happens. I delete your email address and settings after 7 days.' end;
  v_html  text;
  v_text  text;
begin
  -- The link also shows as text under the button: some email apps turn off
  -- buttons (Outlook in its Junk folder), and confirm.html tells people to
  -- copy the whole link.
  -- Tables, not divs, for the width and the button: Outlook for Windows
  -- ignores max-width, and padding on a link. %7$s is the inbox preview text.
  -- "light only" stops the Gmail apps' dark mode from changing the colours.
  -- They ignore "dark". Same colours as docs/style.css: neutral type on a dark
  -- grey with a faint green tint; green only for the line, brand and button.
  v_html := format($html$
<!doctype html>
<html lang="en-GB" dir="ltr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">
<meta name="format-detection" content="telephone=no,date=no,address=no,email=no">
<style>a[x-apple-data-detectors]{color:inherit!important;text-decoration:none!important;font:inherit!important}</style>
<title>%1$s</title></head>
<body style="margin:0;padding:0;background:#121815">
<div style="display:none;font-size:1px;line-height:1px;max-height:0;max-width:0;opacity:0;overflow:hidden;mso-hide:all;color:#121815">%7$s%8$s</div>
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" border="0" bgcolor="#121815" lang="en-GB" dir="ltr"><tr><td style="padding:28px 16px">
<!--[if mso]><table role="presentation" width="600" align="center" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
  <div style="max-width:600px;margin:0 auto">
    <table role="presentation" width="100%%" cellpadding="0" cellspacing="0" border="0"><tr><td style="font:600 13px 'JetBrains Mono',ui-monospace,Menlo,Consolas,monospace;color:#7fc49a;border-top:3px solid #2f7350;padding-top:16px">%1$s</td></tr></table>
    <h1 style="font:600 28px/1.2 'Source Sans 3','Segoe UI',Arial,sans-serif;color:#eef2ef;margin:16px 0 8px">%2$s</h1>
    <p style="font:18px/1.6 'Source Sans 3','Segoe UI',Arial,sans-serif;color:#d5ddd8;margin:0 0 24px">%3$s</p>
    <table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
      <td bgcolor="#2f7350" style="border-radius:8px;border-bottom:4px solid #1c4a33;mso-padding-alt:12px 24px">
        <a href="%4$s" style="display:inline-block;padding:12px 24px;color:#f4f7f5;font:600 18px 'Source Sans 3','Segoe UI',Arial,sans-serif;text-decoration:none">%5$s</a>
      </td></tr></table>
    <p style="font:15px/1.6 'Source Sans 3','Segoe UI',Arial,sans-serif;color:#97a59d;margin:16px 0 0">If the button does not work, copy this link into your browser:<br>
      <a href="%4$s" style="color:#d5ddd8;text-decoration:underline;word-break:break-all">%4$s</a></p>
    <p style="font:15px/1.6 'Source Sans 3','Segoe UI',Arial,sans-serif;color:#97a59d;margin:32px 0 0">%6$s</p>
  </div>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table>
</body></html>$html$,
    private.h(v_brand), private.h(v_head), private.h(v_line), private.h(v_link), private.h(v_btn),
    private.h(v_foot),
    -- not the subject again: the inbox shows the subject just before it
    private.h('The link works for 7 days. If you did not ask for this, ignore this email.'),
    -- filler after the preview text, so the inbox does not run on into the body
    repeat('&#847;&zwnj;&nbsp;', 40));

  v_text := v_brand || E'\n\n' || v_head || E'\n\n' || v_line || E'\n\n' || v_btn || E':\n' || v_link ||
            E'\n\n' || v_foot;

  perform private.send_email(
    p_to,
    case when p_is_update then 'Confirm the new settings for your job emails'
         else 'Confirm your email address to start your job emails' end,
    v_html, v_text);
end;
$$;

revoke all on all functions in schema private from public, anon, authenticated;


-- ----------------------------------------------------------------------------
-- public functions - the ONLY things the sign-up page can call
-- ----------------------------------------------------------------------------

-- One inbox can have many addresses: "sam+1@gmail.com" and "s.am@gmail.com"
-- both go to "sam@gmail.com". The per-address cap counts them together.
create or replace function private.mailbox(p text)
returns text
language sql
immutable
set search_path = pg_catalog, pg_temp
as $$
  select case when split_part(b, '@', 2) in ('gmail.com', 'googlemail.com')
              then replace(split_part(b, '@', 1), '.', '') || '@gmail.com'
              else b end
    from (select regexp_replace(p, '\+[^@]*@', '@') as b) s
$$;
revoke all on function private.mailbox(text) from public, anon, authenticated;

create or replace function public.subscribe(p_email text, p_prefs jsonb,
                                            p_website text default '')
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
  v_email  text := lower(btrim(coalesce(p_email, '')));
  v_token  uuid := gen_random_uuid();
  v_row    public.subscribers;
  v_hour   integer;
  v_day    integer;
  v_count  integer;
begin
  -- Honeypot. People never see the "website" field, bots fill it in.
  -- Say "ok" so the bot learns nothing.
  if coalesce(p_website, '') <> '' then
    return jsonb_build_object('ok', true);
  end if;

  -- The browser's own email rule (type="email"), with a dot in the domain.
  -- It refuses < > " , ; ( ) and spaces, so "a<sam@example.com>" is not one
  -- more address for the same inbox.
  if length(v_email) > 254
     or v_email !~ '^[a-z0-9.!#$%&''*+/=?^_`{|}~-]+@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$' then
    return jsonb_build_object('ok', false, 'error', 'invalid_email');
  end if;

  if p_prefs is null or jsonb_typeof(p_prefs) <> 'object'
     or length(p_prefs::text) > 4000
     or coalesce(btrim(p_prefs ->> 'wants'), '') = ''
     -- The same limits as the form. The confirm page shows first_name.
     or length(p_prefs ->> 'first_name') > 40
     or length(p_prefs ->> 'wants') > 200
     or length(p_prefs ->> 'skills') > 200
     or length(p_prefs ->> 'exclude') > 160      -- words to leave out (optional)
     or length(p_prefs ->> 'location') > 60
     -- These fields are text (or null), not a number, a list or an object.
     or exists (select 1 from jsonb_each(p_prefs) e
                 where e.key in ('first_name', 'wants', 'skills', 'exclude', 'location')
                   and jsonb_typeof(e.value) not in ('string', 'null'))
     -- No digits, @ / : . < or > in a first name: every job email shows it
     -- ("Hi Sam"), so a stranger must not put a phone number or a link in it.
     or coalesce(p_prefs ->> 'first_name', '') ~ '[0-9@/:.<>]' then
    return jsonb_build_object('ok', false, 'error', 'invalid_prefs');
  end if;

  -- One lock, so two sign-ups at the same moment cannot both pass a count.
  perform pg_advisory_xact_lock(hashtext('low_noise_confirm_log'));

  -- In total: caps from private.settings, counted by emails actually sent.
  -- This comes first: if it came after the per-address check, "busy" or "ok"
  -- would show a stranger whether an address got a link a short time ago.
  delete from private.confirm_log where sent_at < now() - interval '2 days';
  select count(*) filter (where sent_at > now() - interval '1 hour'),
         count(*) filter (where sent_at > now() - interval '24 hours')
    into v_hour, v_day
    from private.confirm_log;
  if v_hour >= coalesce(private.setting('confirm_emails_per_hour'), '20')::int
     or v_day >= coalesce(private.setting('confirm_emails_per_day'), '50')::int then
    return jsonb_build_object('ok', false, 'error', 'busy');
  end if;

  -- Per inbox: at most 1 confirmation email every 10 minutes and 3 a day,
  -- so nobody can use this form to fill someone else's inbox. All the
  -- addresses of one inbox count together. Say "ok" so the form tells a
  -- stranger nothing about which addresses are signed up.
  -- The same inbox with another spelling ("s.am@gmail.com", "sam+jobs@gmail.com")
  -- changes the same row, not a second subscription. The email goes to the
  -- address in the row, so only that address can confirm the change.
  select * into v_row from public.subscribers
   where private.mailbox(email) = private.mailbox(v_email)
   order by (status = 'active') desc, created_at
   limit 1
   for update;
  -- The count starts again only after 24 hours with no link. (A count that
  -- started again 24 hours after the FIRST link let 5 links through in 41 minutes.)
  v_count := case when v_row.confirm_sent_at > now() - interval '24 hours'
                  then v_row.confirm_count else 0 end;
  if exists (select 1 from public.subscribers s
              where private.mailbox(s.email) = private.mailbox(v_email)
                and s.confirm_sent_at > now() - interval '10 minutes')
     or (select coalesce(sum(s.confirm_count), 0) from public.subscribers s
          where private.mailbox(s.email) = private.mailbox(v_email)
            and s.confirm_sent_at > now() - interval '24 hours') >= 3 then
    return jsonb_build_object('ok', true);
  end if;

  if v_row.id is not null then
    update public.subscribers
       set pending_prefs   = p_prefs,
           confirm_token   = v_token,
           confirm_sent_at = now(),
           confirm_count   = v_count + 1,
           confirm_window  = case when v_count = 0 then now() else confirm_window end
     where id = v_row.id;

    perform private.send_confirm_email(v_row.email, v_token, v_row.status = 'active');
  else
    insert into public.subscribers (email, pending_prefs, confirm_token, confirm_sent_at,
                                    confirm_count, confirm_window)
    values (v_email, p_prefs, v_token, now(), 1, now());

    perform private.send_confirm_email(v_email, v_token, false);
  end if;

  insert into private.confirm_log default values;

  return jsonb_build_object('ok', true);
end;
$$;


create or replace function public.confirm_subscription(p_token uuid)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
  v_row public.subscribers;
begin
  update public.subscribers
     set prefs           = coalesce(pending_prefs, prefs),
         pending_prefs   = null,
         status          = 'active',
         confirmed_at    = coalesce(confirmed_at, now()),
         confirm_token   = null
   where confirm_token = p_token
     and confirm_sent_at > now() - interval '7 days'
  returning * into v_row;

  if not found then
    return jsonb_build_object('ok', false);
  end if;

  return jsonb_build_object(
    'ok',         true,
    'first_name', left(v_row.prefs ->> 'first_name', 40),
    'frequency',  v_row.prefs ->> 'frequency',
    'manage',     v_row.manage_token);
end;
$$;


-- What a confirmation link will apply, so confirm.html can show it BEFORE the
-- person presses Confirm. A stranger can send the form with someone else's
-- address: the person must see that the settings are not theirs. Read only,
-- so a link scanner that opens the page changes nothing.
create or replace function public.confirm_preview(p_token uuid)
returns jsonb
language sql
stable
security definer
set search_path = pg_catalog, pg_temp
as $$
  select coalesce(
    (select jsonb_build_object(
              'ok',         true,
              'update',     s.status = 'active',
              'first_name', left(x.p ->> 'first_name', 40),
              'wants',      left(x.p ->> 'wants', 200),
              'location',   left(x.p ->> 'location', 60),
              'remote',     coalesce(x.p ->> 'remote', '') = 'true',
              'frequency',  left(x.p ->> 'frequency', 20))
       from public.subscribers s
       cross join lateral (select coalesce(s.pending_prefs, s.prefs) as p) x
      where s.confirm_token = p_token
        and s.confirm_sent_at > now() - interval '7 days'),
    jsonb_build_object('ok', false))
$$;


-- Unsubscribing deletes the person completely (sent_jobs goes with it).
create or replace function public.unsubscribe(p_token uuid)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
begin
  delete from public.subscribers where manage_token = p_token;
  return jsonb_build_object('ok', found);
end;
$$;


revoke all on function public.subscribe(text, jsonb, text)  from public;
revoke all on function public.confirm_subscription(uuid)    from public;
revoke all on function public.confirm_preview(uuid)         from public;
revoke all on function public.unsubscribe(uuid)             from public;
grant execute on function public.subscribe(text, jsonb, text) to anon, authenticated;
grant execute on function public.confirm_subscription(uuid)   to anon, authenticated;
grant execute on function public.confirm_preview(uuid)        to anon, authenticated;
grant execute on function public.unsubscribe(uuid)            to anon, authenticated;


-- ============================================================================
-- AFTER YOU RUN THE FILE ABOVE, do these 2 steps in a NEW query.
-- Do not save your real key in this file - the repo is public.
--
-- 1. Store your Resend API key in Vault (encrypted):
--
--      select vault.create_secret('re_YOUR_KEY_HERE', 'resend_api_key');
--
--    To change it later:
--      select vault.update_secret(
--        (select id from vault.secrets where name = 'resend_api_key'),
--        're_NEW_KEY');
--
-- 2. Set your own values:
--
--      update private.settings set value = 'Low Noise <jobs@your-domain.co.uk>' where key = 'email_from';
--      update private.settings set value = 'Low Noise' where key = 'brand_name';   -- the name in emails
--      update private.settings set value = 'https://mrspoonpog.github.io/Jobs-Search-Assistant' where key = 'site_url';
--
--    Optional - the caps on confirmation emails (defaults 20 an hour, 50 a day).
--    Keep the daily cap well below your Resend quota, so the job emails still fit:
--      update private.settings set value = '50' where key = 'confirm_emails_per_day';
--
-- To see whether confirmation emails went out:
--      select id, status_code, content from net._http_response order by id desc limit 10;
-- ============================================================================
