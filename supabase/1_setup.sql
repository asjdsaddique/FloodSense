-- =====================================================================================================
-- FloodSense database, STEP 1 of 3: SETUP
-- Tables, enums, indexes, functions, triggers, views, storage buckets and realtime. No security rules, no data.
-- Run on a NEW Supabase project: SQL Editor -> New query -> paste this whole file -> Run.
-- Needs the PostGIS and pgcrypto extensions (both are included in Supabase; enabled below).
-- It is safe to run twice. Next: 2_rls.sql, then 3_seed.sql.
-- =====================================================================================================

create extension if not exists pgcrypto;
create extension if not exists postgis;

-- ======================================================================
-- PART A: Core app: users, cities, risk model, watchlist, alert rules, history
-- ======================================================================

do $$ begin create type public.app_role      as enum ('user', 'volunteer', 'officer', 'analyst', 'admin');          exception when duplicate_object then null; end $$;

do $$ begin create type public.notify_channel as enum ('email', 'push', 'in_app');          exception when duplicate_object then null; end $$;

do $$ begin create type public.notify_status  as enum ('queued', 'sent', 'failed', 'skipped'); exception when duplicate_object then null; end $$;

do $$ begin create type public.alert_kind     as enum ('threshold', 'broadcast', 'manual'); exception when duplicate_object then null; end $$;

-- ---------- generic trigger: updated_at ----------
create or replace function public.set_updated_at() returns trigger
language plpgsql as $$ begin new.updated_at = now(); return new; end $$;

-- ---------- profiles (1 row per auth user) ----------
create table if not exists public.profiles (
  id               uuid primary key references auth.users (id) on delete cascade,
  email            text,
  full_name        text,
  avatar_url       text,
  role             public.app_role not null default 'user',
  is_active        boolean not null default true,
  preferred_city_id text,
  phone            text,
  locale           text not null default 'en',
  timezone         text not null default 'Asia/Karachi',
  email_alerts     boolean not null default true,
  push_alerts      boolean not null default false,
  in_app_alerts    boolean not null default true,
  last_seen_at     timestamptz,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

create index if not exists profiles_role_idx on public.profiles (role);

create index if not exists profiles_email_idx on public.profiles (lower(email));

drop trigger if exists trg_profiles_updated on public.profiles;

create trigger trg_profiles_updated before update on public.profiles for each row execute function public.set_updated_at();

-- ---------- cities ----------
create table if not exists public.cities (
  id          text primary key check (id ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
  name        text not null,
  province    text not null,
  country     text not null default 'PK',
  lat         double precision not null check (lat between -90 and 90),
  lon         double precision not null check (lon between -180 and 180),
  population  integer check (population is null or population >= 0),
  is_active   boolean not null default true,
  created_by  uuid references public.profiles (id) on delete set null,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create index if not exists cities_province_idx on public.cities (province);

drop trigger if exists trg_cities_updated on public.cities;

create trigger trg_cities_updated before update on public.cities for each row execute function public.set_updated_at();

alter table public.profiles drop constraint if exists profiles_preferred_city_fk;

alter table public.profiles add constraint profiles_preferred_city_fk
  foreign key (preferred_city_id) references public.cities (id) on delete set null;

-- ---------- factors (the 20 model inputs; reference data) ----------
create table if not exists public.factors (
  key         text primary key,
  label       text not null,
  group_name  text not null,
  hint        text,
  sort_order  integer not null default 0
);

-- ---------- model versions (coefficients let SQL score risk exactly like the Ridge model) ----------
create table if not exists public.model_versions (
  id            uuid primary key default gen_random_uuid(),
  name          text not null,
  kind          text not null check (kind in ('tabular', 'image')),
  version       text not null,
  coefficients  jsonb,
  metrics       jsonb not null default '{}'::jsonb,
  is_active     boolean not null default false,
  notes         text,
  created_at    timestamptz not null default now(),
  unique (name, version)
);

create unique index if not exists model_versions_one_active_per_kind on public.model_versions (kind) where is_active;

-- ---------- city snapshots (history of factor values + computed risk per city) ----------
create table if not exists public.city_snapshots (
  id                uuid primary key default gen_random_uuid(),
  city_id           text not null references public.cities (id) on delete cascade,
  factors           jsonb not null,
  monsoon_level     text not null default 'Medium' check (monsoon_level in ('Low', 'Medium', 'High')),
  probability       numeric(6,5) not null check (probability between 0 and 1),
  risk_level        text not null check (risk_level in ('Low', 'Moderate', 'High', 'Severe')),
  model_version_id  uuid references public.model_versions (id) on delete set null,
  source            text not null default 'admin' check (source in ('seed', 'admin', 'api', 'cron', 'import')),
  note              text,
  created_by        uuid references public.profiles (id) on delete set null,
  created_at        timestamptz not null default now()
);

create index if not exists city_snapshots_city_time_idx on public.city_snapshots (city_id, created_at desc);

-- ---------- user predictions ----------
create table if not exists public.predictions (
  id                uuid primary key default gen_random_uuid(),
  user_id           uuid not null references public.profiles (id) on delete cascade,
  city_id           text references public.cities (id) on delete set null,
  city_label        text not null,
  factors           jsonb not null,
  monsoon_level     text not null check (monsoon_level in ('Low', 'Medium', 'High')),
  probability       numeric(6,5) not null check (probability between 0 and 1),
  risk_level        text not null check (risk_level in ('Low', 'Moderate', 'High', 'Severe')),
  high_risk         boolean not null,
  source            text not null default 'web' check (source in ('web', 'scenario', 'batch', 'api')),
  model_version_id  uuid references public.model_versions (id) on delete set null,
  note              text,
  created_at        timestamptz not null default now()
);

create index if not exists predictions_user_time_idx on public.predictions (user_id, created_at desc);

create index if not exists predictions_city_idx on public.predictions (city_id);

create index if not exists predictions_time_idx on public.predictions (created_at desc);

-- ---------- watchlist ----------
create table if not exists public.watchlist (
  user_id     uuid not null references public.profiles (id) on delete cascade,
  city_id     text not null references public.cities (id) on delete cascade,
  created_at  timestamptz not null default now(),
  primary key (user_id, city_id)
);

create index if not exists watchlist_city_idx on public.watchlist (city_id);

-- ---------- alert rules (per user) ----------
create table if not exists public.alert_rules (
  id                 uuid primary key default gen_random_uuid(),
  user_id            uuid not null references public.profiles (id) on delete cascade,
  city_id            text not null references public.cities (id) on delete cascade,
  min_probability    numeric(4,3) not null default 0.55 check (min_probability between 0.2 and 0.95),
  channels           public.notify_channel[] not null default '{email,in_app}',
  cooldown_hours     integer not null default 24 check (cooldown_hours between 1 and 720),
  is_active          boolean not null default true,
  last_triggered_at  timestamptz,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  unique (user_id, city_id, min_probability),
  check (cardinality(channels) > 0)
);

create index if not exists alert_rules_city_idx on public.alert_rules (city_id) where is_active;

drop trigger if exists trg_alert_rules_updated on public.alert_rules;

create trigger trg_alert_rules_updated before update on public.alert_rules for each row execute function public.set_updated_at();

-- ---------- alert events (one row per alert; fan-out lives in notifications) ----------
create table if not exists public.alert_events (
  id           uuid primary key default gen_random_uuid(),
  kind         public.alert_kind not null,
  city_id      text references public.cities (id) on delete set null,
  snapshot_id  uuid references public.city_snapshots (id) on delete set null,
  probability  numeric(6,5),
  risk_level   text,
  title        text not null,
  message      text not null,
  audience     jsonb not null default '{"type":"rules"}'::jsonb,
  created_by   uuid references public.profiles (id) on delete set null,
  created_at   timestamptz not null default now()
);

create index if not exists alert_events_time_idx on public.alert_events (created_at desc);

-- ---------- notifications (per user, per channel delivery record + in-app inbox) ----------
create table if not exists public.notifications (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null references public.profiles (id) on delete cascade,
  event_id     uuid references public.alert_events (id) on delete cascade,
  rule_id      uuid references public.alert_rules (id) on delete set null,
  channel      public.notify_channel not null,
  status       public.notify_status not null default 'queued',
  title        text not null,
  body         text not null,
  url          text,
  provider_id  text,
  error        text,
  attempts     integer not null default 0,
  sent_at      timestamptz,
  read_at      timestamptz,
  created_at   timestamptz not null default now(),
  unique (event_id, user_id, channel)
);

create index if not exists notifications_queue_idx on public.notifications (created_at) where status = 'queued';

create index if not exists notifications_user_idx on public.notifications (user_id, created_at desc);

-- ---------- push subscriptions (OneSignal external ids or Firebase FCM tokens) ----------
create table if not exists public.push_subscriptions (
  id           uuid primary key default gen_random_uuid(),
  user_id      uuid not null references public.profiles (id) on delete cascade,
  provider     text not null check (provider in ('onesignal', 'fcm')),
  external_id  text not null,
  platform     text,
  user_agent   text,
  created_at   timestamptz not null default now(),
  unique (provider, external_id)
);

create index if not exists push_subscriptions_user_idx on public.push_subscriptions (user_id);

-- ---------- image checks (results only; the file itself can live in Storage) ----------
create table if not exists public.image_checks (
  id            uuid primary key default gen_random_uuid(),
  user_id       uuid not null references public.profiles (id) on delete cascade,
  filename      text,
  verdict       text not null check (verdict in ('flood', 'non_flood', 'uncertain')),
  p_flood       numeric(6,5),
  p_zero_shot   numeric(6,5),
  model         text,
  storage_path  text,
  created_at    timestamptz not null default now()
);

create index if not exists image_checks_user_idx on public.image_checks (user_id, created_at desc);

-- ---------- audit log ----------
create table if not exists public.audit_logs (
  id           bigint generated always as identity primary key,
  actor_id     uuid,
  actor_email  text,
  action       text not null,
  entity       text not null,
  entity_id    text,
  details      jsonb not null default '{}'::jsonb,
  created_at   timestamptz not null default now()
);

create index if not exists audit_logs_time_idx on public.audit_logs (created_at desc);

create index if not exists audit_logs_entity_idx on public.audit_logs (entity, entity_id);

-- ---------- app settings (admin-editable key/value) ----------
create table if not exists public.app_settings (
  key          text primary key,
  value        jsonb not null,
  description  text,
  updated_by   uuid references public.profiles (id) on delete set null,
  updated_at   timestamptz not null default now()
);

-- ---------- bootstrap admins: emails that become admin on first login ----------
create table if not exists public.bootstrap_admins (
  email       text primary key check (email = lower(email)),
  created_at  timestamptz not null default now()
);

create or replace function public.current_app_role() returns public.app_role
language sql stable security definer set search_path = public as $$
  select p.role from public.profiles p where p.id = auth.uid() and p.is_active
$$;

create or replace function public.is_admin() returns boolean
language sql stable security definer set search_path = public as $$
  select coalesce(public.current_app_role() = 'admin', false)
$$;

create or replace function public.is_staff() returns boolean
language sql stable security definer set search_path = public as $$
  select coalesce(public.current_app_role() in ('admin', 'analyst'), false)
$$;

-- true for the service_role key (server-side API routes); used to allow trusted backends
create or replace function public.is_service() returns boolean
language sql stable as $$ select coalesce(auth.role() = 'service_role', false) $$;

-- ---------- new auth user -> profile ----------
create or replace function public.handle_new_user() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  v_role public.app_role := 'user';
begin
  if exists (select 1 from public.bootstrap_admins b where b.email = lower(new.email)) then
    v_role := 'admin';
  end if;
  insert into public.profiles (id, email, full_name, avatar_url, role)
  values (
    new.id,
    new.email,
    coalesce(new.raw_user_meta_data ->> 'full_name', new.raw_user_meta_data ->> 'name', split_part(new.email, '@', 1)),
    coalesce(new.raw_user_meta_data ->> 'avatar_url', new.raw_user_meta_data ->> 'picture'),
    v_role
  )
  on conflict (id) do nothing;
  return new;
end $$;

drop trigger if exists on_auth_user_created on auth.users;

create trigger on_auth_user_created after insert on auth.users for each row execute function public.handle_new_user();

-- ---------- risk helpers ----------
create or replace function public.risk_level_for(p numeric) returns text
language sql immutable as $$
  select case when p < 0.45 then 'Low' when p < 0.55 then 'Moderate' when p < 0.65 then 'High' else 'Severe' end
$$;

-- Linear score identical to the exported Ridge pipeline:
--   p = clamp( intercept + sum(coef_i * score_i) + monsoon_adjustment, 0, 1 )
create or replace function public.predict_risk(p_factors jsonb, p_monsoon text default 'Medium')
returns numeric language plpgsql stable set search_path = public as $$
declare
  c jsonb;
  total numeric;
  k text;
  v numeric;
begin
  select coefficients into c from public.model_versions where kind = 'tabular' and is_active limit 1;
  if c is null then raise exception 'No active tabular model with coefficients'; end if;
  total := (c ->> 'intercept')::numeric + coalesce((c -> 'monsoon' ->> p_monsoon)::numeric, 0);
  for k, v in select key, value::numeric from jsonb_each_text(c -> 'factors') loop
    if not (p_factors ? k) then raise exception 'Missing factor: %', k; end if;
    total := total + v * (p_factors ->> k)::numeric;
  end loop;
  return round(least(1, greatest(0, total)), 5);
end $$;

-- ---------- snapshot validation ----------
create or replace function public.validate_snapshot() returns trigger
language plpgsql set search_path = public as $$
declare k text; v numeric;
begin
  for k in select f.key from public.factors f loop
    if not (new.factors ? k) then raise exception 'Snapshot is missing factor %', k; end if;
    v := (new.factors ->> k)::numeric;
    if v < 0 or v > 16 then raise exception 'Factor % out of range 0-16 (got %)', k, v; end if;
  end loop;
  return new;
end $$;

drop trigger if exists trg_validate_snapshot on public.city_snapshots;

create trigger trg_validate_snapshot before insert or update on public.city_snapshots for each row execute function public.validate_snapshot();

-- ---------- audit trigger ----------
create or replace function public.log_change() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  r jsonb := to_jsonb(coalesce(new, old));
  o jsonb := case when tg_op = 'INSERT' then '{}'::jsonb else to_jsonb(old) end;
  diff jsonb;
  who text;
begin
  select email into who from public.profiles where id = auth.uid();
  if tg_op = 'UPDATE' then
    select coalesce(jsonb_object_agg(e.key, e.value), '{}'::jsonb) into diff
    from jsonb_each(to_jsonb(new)) e where o -> e.key is distinct from e.value and e.key not in ('updated_at');
    if diff = '{}'::jsonb then return new; end if;
  elsif tg_op = 'INSERT' then diff := r; else diff := o; end if;
  insert into public.audit_logs (actor_id, actor_email, action, entity, entity_id, details)
  values (auth.uid(), who, tg_op, tg_table_name, coalesce(r ->> 'id', r ->> 'key'), jsonb_build_object('changes', diff));
  return coalesce(new, old);
end $$;

do $$ declare t text; begin
  foreach t in array array['cities', 'app_settings', 'model_versions', 'alert_events', 'factors'] loop
    execute format('drop trigger if exists trg_audit on public.%I', t);
    execute format('create trigger trg_audit after insert or update or delete on public.%I for each row execute function public.log_change()', t);
  end loop;
end $$;

-- ---------- settings helper ----------
create or replace function public.setting(p_key text, p_default jsonb default null) returns jsonb
language sql stable security definer set search_path = public as $$
  select coalesce((select value from public.app_settings where key = p_key), p_default)
$$;

-- ---------- fan-out: threshold alerts for a new snapshot ----------
create or replace function public.enqueue_threshold_alerts(p_snapshot uuid) returns integer
language plpgsql security definer set search_path = public as $$
declare
  s public.city_snapshots;
  c public.cities;
  ev uuid;
  n integer := 0;
  r record;
  ch public.notify_channel;
  pct text;
  ok boolean;
begin
  if not (public.is_staff() or public.is_service() or current_user = 'postgres') then
    raise exception 'not allowed';
  end if;
  if not coalesce((public.setting('alerts_enabled', 'true'::jsonb))::boolean, true) then return 0; end if;

  select * into s from public.city_snapshots where id = p_snapshot;
  if not found then return 0; end if;
  select * into c from public.cities where id = s.city_id;
  pct := round(s.probability * 100, 1)::text || '%';

  for r in
    select ar.*, p.email_alerts, p.push_alerts, p.in_app_alerts
    from public.alert_rules ar
    join public.profiles p on p.id = ar.user_id and p.is_active
    where ar.city_id = s.city_id and ar.is_active and s.probability >= ar.min_probability
      and (ar.last_triggered_at is null or ar.last_triggered_at <= now() - make_interval(hours => ar.cooldown_hours))
  loop
    if ev is null then
      insert into public.alert_events (kind, city_id, snapshot_id, probability, risk_level, title, message, audience, created_by)
      values ('threshold', s.city_id, s.id, s.probability, s.risk_level,
              s.risk_level || ' flood risk in ' || c.name || ' (' || pct || ')',
              'The predicted flood probability for ' || c.name || ' is ' || pct || ' (' || s.risk_level || '). Open FloodSense to see the drivers and recommended fixes.',
              '{"type":"rules"}'::jsonb, auth.uid())
      returning id into ev;
    end if;
    ok := false;
    foreach ch in array r.channels loop
      if (ch = 'email' and r.email_alerts) or (ch = 'push' and r.push_alerts) or (ch = 'in_app' and r.in_app_alerts) then
        insert into public.notifications (user_id, event_id, rule_id, channel, status, title, body, url)
        select r.user_id, ev, r.id, ch, 'queued', e.title, e.message, '/predict?city=' || s.city_id
        from public.alert_events e where e.id = ev
        on conflict (event_id, user_id, channel) do nothing;
        ok := true; n := n + 1;
      end if;
    end loop;
    if ok then update public.alert_rules set last_triggered_at = now() where id = r.id; end if;
  end loop;
  return n;
end $$;

-- ---------- save a city snapshot (admin/analyst) and fire alerts ----------
create or replace function public.save_city_snapshot(
  p_city text, p_factors jsonb, p_monsoon text default 'Medium', p_note text default null, p_source text default 'admin'
) returns public.city_snapshots
language plpgsql security definer set search_path = public as $$
declare
  p numeric;
  mv uuid;
  s public.city_snapshots;
begin
  if not (public.is_staff() or public.is_service()) then raise exception 'Only staff can save snapshots'; end if;
  p := public.predict_risk(p_factors, p_monsoon);
  select id into mv from public.model_versions where kind = 'tabular' and is_active limit 1;
  insert into public.city_snapshots (city_id, factors, monsoon_level, probability, risk_level, model_version_id, source, note, created_by)
  values (p_city, p_factors, p_monsoon, p, public.risk_level_for(p), mv, p_source, p_note, auth.uid())
  returning * into s;
  perform public.enqueue_threshold_alerts(s.id);
  return s;
end $$;

-- ---------- broadcast (admin) ----------
-- audience: {"type":"all"} | {"type":"role","role":"analyst"} | {"type":"city","city_id":"sukkur"} | {"type":"user","user_id":"<uuid>"}
create or replace function public.enqueue_broadcast(
  p_title text, p_message text, p_audience jsonb, p_channels public.notify_channel[] default '{in_app,email}'
) returns uuid
language plpgsql security definer set search_path = public as $$
declare
  ev uuid;
  ch public.notify_channel;
  aud text := p_audience ->> 'type';
begin
  if not (public.is_admin() or public.is_service()) then raise exception 'Only admins can broadcast'; end if;
  if coalesce(trim(p_title), '') = '' or coalesce(trim(p_message), '') = '' then raise exception 'Title and message are required'; end if;
  if aud not in ('all', 'role', 'city', 'user') then raise exception 'Unknown audience type'; end if;

  insert into public.alert_events (kind, city_id, title, message, audience, created_by)
  values ('broadcast', case when aud = 'city' then p_audience ->> 'city_id' end, p_title, p_message, p_audience, auth.uid())
  returning id into ev;

  foreach ch in array p_channels loop
    insert into public.notifications (user_id, event_id, channel, status, title, body, url)
    select p.id, ev, ch, 'queued', p_title, p_message, case when aud = 'city' then '/predict?city=' || (p_audience ->> 'city_id') else '/alerts' end
    from public.profiles p
    where p.is_active
      and (ch = 'in_app' and p.in_app_alerts or ch = 'email' and p.email_alerts and p.email is not null or ch = 'push' and p.push_alerts)
      and case aud
            when 'all'  then true
            when 'role' then p.role = (p_audience ->> 'role')::public.app_role
            when 'user' then p.id = (p_audience ->> 'user_id')::uuid
            when 'city' then exists (select 1 from public.watchlist w where w.user_id = p.id and w.city_id = p_audience ->> 'city_id')
                          or exists (select 1 from public.alert_rules r where r.user_id = p.id and r.city_id = p_audience ->> 'city_id' and r.is_active)
                          or p.preferred_city_id = p_audience ->> 'city_id'
          end
    on conflict (event_id, user_id, channel) do nothing;
  end loop;
  return ev;
end $$;

-- ---------- admin user management ----------
create or replace function public.admin_set_role(p_user uuid, p_role public.app_role) returns void
language plpgsql security definer set search_path = public as $$
declare old_role public.app_role; who text;
begin
  if not public.is_admin() then raise exception 'Only admins can change roles'; end if;
  select role into old_role from public.profiles where id = p_user;
  if old_role is null then raise exception 'User not found'; end if;
  if p_user = auth.uid() and p_role <> 'admin' then raise exception 'You cannot remove your own admin role'; end if;
  if old_role = 'admin' and p_role <> 'admin' and (select count(*) from public.profiles where role = 'admin' and is_active) <= 1 then
    raise exception 'At least one active admin is required';
  end if;
  update public.profiles set role = p_role where id = p_user;
  select email into who from public.profiles where id = auth.uid();
  insert into public.audit_logs (actor_id, actor_email, action, entity, entity_id, details)
  values (auth.uid(), who, 'SET_ROLE', 'profiles', p_user::text, jsonb_build_object('from', old_role, 'to', p_role));
end $$;

create or replace function public.admin_set_active(p_user uuid, p_active boolean) returns void
language plpgsql security definer set search_path = public as $$
declare who text;
begin
  if not public.is_admin() then raise exception 'Only admins can change account status'; end if;
  if p_user = auth.uid() and not p_active then raise exception 'You cannot deactivate yourself'; end if;
  update public.profiles set is_active = p_active where id = p_user;
  if not found then raise exception 'User not found'; end if;
  select email into who from public.profiles where id = auth.uid();
  insert into public.audit_logs (actor_id, actor_email, action, entity, entity_id, details)
  values (auth.uid(), who, case when p_active then 'ACTIVATE' else 'DEACTIVATE' end, 'profiles', p_user::text, '{}'::jsonb);
end $$;

-- ---------- analytics for the admin dashboard ----------
create or replace function public.admin_overview() returns jsonb
language plpgsql stable security definer set search_path = public as $$
begin
  if not public.is_staff() then raise exception 'Staff only'; end if;
  return jsonb_build_object(
    'users_total',        (select count(*) from public.profiles),
    'users_active',       (select count(*) from public.profiles where is_active),
    'users_new_7d',       (select count(*) from public.profiles where created_at >= now() - interval '7 days'),
    'users_seen_7d',      (select count(*) from public.profiles where last_seen_at >= now() - interval '7 days'),
    'users_by_role',      (select coalesce(jsonb_object_agg(role, n), '{}'::jsonb) from (select role, count(*) n from public.profiles group by role) x),
    'predictions_total',  (select count(*) from public.predictions),
    'predictions_7d',     (select count(*) from public.predictions where created_at >= now() - interval '7 days'),
    'high_risk_7d',       (select count(*) from public.predictions where high_risk and created_at >= now() - interval '7 days'),
    'image_checks_7d',    (select count(*) from public.image_checks where created_at >= now() - interval '7 days'),
    'cities_total',       (select count(*) from public.cities),
    'watchlist_total',    (select count(*) from public.watchlist),
    'rules_active',       (select count(*) from public.alert_rules where is_active),
    'events_total',       (select count(*) from public.alert_events),
    'notifications_by_status', (select coalesce(jsonb_object_agg(status, n), '{}'::jsonb) from (select status, count(*) n from public.notifications group by status) x),
    'notifications_by_channel', (select coalesce(jsonb_object_agg(channel, n), '{}'::jsonb) from (select channel, count(*) n from public.notifications group by channel) x)
  );
end $$;

create or replace function public.admin_daily_predictions(p_days integer default 14)
returns table (day date, total bigint, high_risk bigint)
language plpgsql stable security definer set search_path = public as $$
begin
  if not public.is_staff() then raise exception 'Staff only'; end if;
  return query
  select d::date, count(p.id), count(p.id) filter (where p.high_risk)
  from generate_series(current_date - (greatest(p_days, 1) - 1), current_date, interval '1 day') d
  left join public.predictions p on p.created_at::date = d::date
  group by d order by d;
end $$;

create or replace function public.admin_top_cities(p_days integer default 30, p_limit integer default 8)
returns table (city_id text, city_label text, predictions bigint, avg_probability numeric)
language plpgsql stable security definer set search_path = public as $$
begin
  if not public.is_staff() then raise exception 'Staff only'; end if;
  return query
  select p.city_id, max(p.city_label), count(*), round(avg(p.probability), 4)
  from public.predictions p where p.created_at >= now() - make_interval(days => p_days)
  group by p.city_id order by count(*) desc limit p_limit;
end $$;

-- user heartbeat (cheap way to track last_seen_at)
create or replace function public.touch_last_seen() returns void
language sql security definer set search_path = public as $$
  update public.profiles set last_seen_at = now() where id = auth.uid()
$$;

-- ---------- latest snapshot per city (RLS of the caller applies) ----------
create or replace view public.city_latest with (security_invoker = true) as
select distinct on (s.city_id)
  c.id as city_id, c.name, c.province, c.lat, c.lon, c.is_active, c.population,
  s.id as snapshot_id, s.factors, s.monsoon_level, s.probability, s.risk_level, s.created_at as snapshot_at
from public.cities c
join public.city_snapshots s on s.city_id = c.id
order by s.city_id, s.created_at desc;

-- Private bucket for user-uploaded flood photos. Path convention: <user_id>/<file>
insert into storage.buckets (id, name, public) values ('flood-images', 'flood-images', false) on conflict (id) do nothing;

-- ======================================================================
-- PART B: Sharing: share links and emergency contacts
-- ======================================================================

create table if not exists public.shared_reports (
  id          uuid primary key default gen_random_uuid(),
  token       text not null unique default substr(replace(gen_random_uuid()::text, '-', ''), 1, 14),
  user_id     uuid not null references public.profiles (id) on delete cascade,
  payload     jsonb not null check (pg_column_size(payload) < 30000),
  views       integer not null default 0,
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null default now() + interval '30 days'
);

create index if not exists shared_reports_user_idx on public.shared_reports (user_id, created_at desc);

-- created only through create_shared_report()

-- signed-in users create a link (max 50 active per user)
create or replace function public.create_shared_report(p_payload jsonb, p_days integer default 30) returns text
language plpgsql security definer set search_path = public as $$
declare t text;
begin
  if auth.uid() is null or not exists (select 1 from public.profiles where id = auth.uid() and is_active) then
    raise exception 'Sign in to share reports';
  end if;
  if (select count(*) from public.shared_reports where user_id = auth.uid() and expires_at > now()) >= 50 then
    raise exception 'Too many active shared links (max 50). Delete some first.';
  end if;
  insert into public.shared_reports (user_id, payload, expires_at)
  values (auth.uid(), p_payload, now() + make_interval(days => least(greatest(p_days, 1), 90)))
  returning token into t;
  return t;
end $$;

-- anyone with the link can read it (no login), until it expires
create or replace function public.get_shared_report(p_token text) returns jsonb
language plpgsql security definer set search_path = public as $$
declare r public.shared_reports; nm text;
begin
  select * into r from public.shared_reports where token = p_token and expires_at > now();
  if not found then return null; end if;
  update public.shared_reports set views = views + 1 where id = r.id;
  select split_part(coalesce(full_name, ''), ' ', 1) into nm from public.profiles where id = r.user_id;
  return jsonb_build_object('payload', r.payload, 'created_at', r.created_at, 'shared_by', nullif(nm, ''));
end $$;

-- ======================================================================
-- PART C: Operations: alert drafts and officer approval gate, shelters, Home-Watch, reports, evacuation plans, activity log
-- ======================================================================

create extension if not exists postgis;

-- ---------- role helpers (compare as text so this file also runs in one batch with 20261108000006) ----------
create or replace function public.role_text() returns text
language sql stable security definer set search_path = public as $$
  select p.role::text from public.profiles p where p.id = auth.uid() and p.is_active
$$;

create or replace function public.is_officer() returns boolean
language sql stable security definer set search_path = public as $$ select coalesce(public.role_text() in ('officer','admin'), false) $$;

create or replace function public.is_responder() returns boolean   -- anyone who may see the operations picture
language sql stable security definer set search_path = public as $$ select coalesce(public.role_text() in ('officer','analyst','admin'), false) $$;

create table if not exists public.ops_volunteers (
  user_id uuid primary key references public.profiles(id) on delete cascade,
  verified boolean not null default false, verified_by uuid references public.profiles(id) on delete set null, verified_at timestamptz);

create or replace function public.is_verified_volunteer() returns boolean
language sql stable security definer set search_path = public as $$
  select coalesce(public.role_text() = 'volunteer' and exists (select 1 from public.ops_volunteers v where v.user_id = auth.uid() and v.verified), false)
$$;

-- ---------- activity log: every agent action, approval, rejection, alert ----------
create table if not exists public.ops_activity_log (
  id bigint generated always as identity primary key, actor text, role text, action text not null, entity text, entity_id text,
  details jsonb not null default '{}'::jsonb, created_at timestamptz not null default now());

create index if not exists ops_activity_time_idx on public.ops_activity_log (created_at desc);

create or replace function public.ops_log(p_action text, p_entity text, p_entity_id text, p_details jsonb default '{}') returns void
language sql security definer set search_path = public as $$
  insert into public.ops_activity_log(actor, role, action, entity, entity_id, details)
  values (coalesce((select full_name from public.profiles where id = auth.uid()), 'system'), coalesce(public.role_text(), 'system'), p_action, p_entity, p_entity_id, p_details)
$$;

-- ---------- F2: alert drafts and the approval gate ----------
create table if not exists public.ops_alert_drafts (
  id text primary key, city_id text references public.cities(id) on delete set null, city_name text, severity text check (severity in ('Moderate','High','Severe')),
  probability numeric(6,5), title_en text, title_ur text, body_en text, body_ur text,
  status text not null default 'pending' check (status in ('pending','approved','rejected','sent')),
  wording text, drafted_by text not null default 'agent:warning', edited boolean not null default false,
  reviewed_by uuid references public.profiles(id) on delete set null, reviewed_at timestamptz, reject_reason text,
  approved_at timestamptz, sent_at timestamptz, expires_at timestamptz, agent_trace jsonb, checks jsonb, created_at timestamptz not null default now());

create index if not exists ops_drafts_status_idx on public.ops_alert_drafts (status, created_at desc);

create table if not exists public.ops_deliveries (
  id bigint generated always as identity primary key, draft_id text not null references public.ops_alert_drafts(id) on delete cascade,
  user_id uuid references public.profiles(id) on delete cascade, channel text not null check (channel in ('banner','in_app','email','push')),
  status text not null check (status in ('sent','failed','simulated','queued')), detail text, created_at timestamptz not null default now(), read_at timestamptz);

create index if not exists ops_deliveries_user_idx on public.ops_deliveries (user_id, created_at desc);

create table if not exists public.ops_gate_attempts (
  id bigint generated always as identity primary key, draft_id text, actor uuid, blocked boolean not null, reason text, created_at timestamptz not null default now());

-- GATE 1: nothing can be delivered unless the draft is approved (or already sent). Applies to every role, even the service key.
create or replace function public.ops_gate_delivery() returns trigger language plpgsql as $$
declare st text;
begin
  select status into st from public.ops_alert_drafts where id = new.draft_id;
  if coalesce(st, 'missing') not in ('approved', 'sent') then
    -- (an insert here would be rolled back with the failed statement; the API records blocked attempts in ops_gate_attempts)
    raise exception 'APPROVAL_GATE: draft % is % (an officer must approve first)', new.draft_id, coalesce(st, 'missing') using errcode = 'P0001';
  end if;
  return new;
end $$;

drop trigger if exists trg_ops_gate_delivery on public.ops_deliveries;

create trigger trg_ops_gate_delivery before insert on public.ops_deliveries for each row execute function public.ops_gate_delivery();

-- GATE 2: status transitions. pending -> approved needs an officer/admin; approved -> sent only after approval.
create or replace function public.ops_guard_draft() returns trigger language plpgsql security definer set search_path = public as $$
begin
  if tg_op = 'INSERT' then
    if not public.is_service() and not public.is_responder() then raise exception 'Only responders can create drafts'; end if;
    if new.status <> 'pending' and not public.is_service() then raise exception 'New drafts must start as pending'; end if;
    return new;
  end if;
  if new.status is distinct from old.status then
    if new.status = 'approved' then
      if old.status <> 'pending' then raise exception 'Only pending drafts can be approved'; end if;
      if not public.is_service() and not public.is_officer() then raise exception 'Only an officer or admin can approve alerts'; end if;
      new.approved_at := now(); new.reviewed_at := now();
      if auth.uid() is not null then new.reviewed_by := auth.uid(); end if;
    elsif new.status = 'rejected' then
      if old.status <> 'pending' then raise exception 'Only pending drafts can be rejected'; end if;
      if not public.is_service() and not public.is_officer() then raise exception 'Only an officer or admin can reject alerts'; end if;
      new.reviewed_at := now(); if auth.uid() is not null then new.reviewed_by := auth.uid(); end if;
    elsif new.status = 'sent' then
      if old.status <> 'approved' then raise exception 'APPROVAL_GATE: only approved drafts can be sent'; end if;
      new.sent_at := now();
    else
      raise exception 'Illegal status change % -> %', old.status, new.status;
    end if;
  elsif old.status <> 'pending' and (new.body_en, new.body_ur, new.title_en, new.title_ur) is distinct from (old.body_en, old.body_ur, old.title_en, old.title_ur) then
    raise exception 'Text of a % draft cannot be changed', old.status;
  end if;
  return new;
end $$;

drop trigger if exists trg_ops_guard_draft on public.ops_alert_drafts;

create trigger trg_ops_guard_draft before insert or update on public.ops_alert_drafts for each row execute function public.ops_guard_draft();

-- Approve = status change + fan-out (banner + in-app per user in that city) + log, in one transaction
create or replace function public.ops_approve_draft(p_id text) returns jsonb
language plpgsql security definer set search_path = public as $$
declare d public.ops_alert_drafts; n integer := 0; t0 timestamptz := clock_timestamp();
begin
  if not public.is_officer() then raise exception 'Only an officer or admin can approve alerts'; end if;
  update public.ops_alert_drafts set status = 'approved',
         expires_at = now() + make_interval(hours => coalesce((public.setting('banner_ttl_hours', '24'::jsonb))::text::numeric, 24)::int)
   where id = p_id returning * into d;
  if not found then raise exception 'Draft not found'; end if;
  insert into public.ops_deliveries(draft_id, user_id, channel, status, detail) values (p_id, null, 'banner', 'sent', 'map banner');
  insert into public.ops_deliveries(draft_id, user_id, channel, status, detail)
    select p_id, pr.id, 'in_app', 'sent', case when pr.locale = 'ur' then d.body_ur else d.body_en end
    from public.profiles pr where pr.is_active and pr.in_app_alerts and (pr.preferred_city_id = d.city_id or pr.role::text in ('officer','admin'));
  get diagnostics n = row_count;
  update public.ops_alert_drafts set status = 'sent' where id = p_id;
  perform public.ops_log('alert_approved_and_sent', 'alert_draft', p_id, jsonb_build_object('in_app', n, 'seconds', extract(epoch from clock_timestamp() - t0)));
  return jsonb_build_object('sent', true, 'in_app', n, 'seconds', extract(epoch from clock_timestamp() - t0));
end $$;

create or replace function public.ops_reject_draft(p_id text, p_reason text) returns void
language plpgsql security definer set search_path = public as $$
begin
  if not public.is_officer() then raise exception 'Only an officer or admin can reject alerts'; end if;
  if coalesce(length(trim(p_reason)), 0) < 3 then raise exception 'A reason is required'; end if;
  update public.ops_alert_drafts set status = 'rejected', reject_reason = p_reason where id = p_id;
  perform public.ops_log('alert_rejected', 'alert_draft', p_id, jsonb_build_object('reason', p_reason));
end $$;

-- public map banners (anyone may read approved, non-expired alerts)
create or replace view public.ops_banners with (security_invoker = false) as
  select id, city_id, city_name, severity, probability, title_en, title_ur, body_en, body_ur, approved_at, expires_at
  from public.ops_alert_drafts where status in ('approved', 'sent') and (expires_at is null or expires_at > now());

-- ---------- F4: shelters (PostGIS) ----------
create table if not exists public.ops_shelters (
  id text primary key default ('sh-' || substr(md5(random()::text), 1, 6)), name text not null, lat double precision not null, lon double precision not null,
  geom geography(Point, 4326) generated always as (st_setsrid(st_makepoint(lon, lat), 4326)::geography) stored,
  capacity integer not null check (capacity > 0), occupancy integer not null default 0 check (occupancy >= 0),
  food_ok boolean not null default true, water_ok boolean not null default true, medical boolean not null default false,
  women_children boolean not null default false, accessible boolean not null default false, livestock boolean not null default false,
  condition text not null default 'open' check (condition in ('open','limited','full','closed')),
  verified boolean not null default false, verified_by uuid references public.profiles(id) on delete set null, verified_at timestamptz,
  contact text, token text not null default replace(replace(encode(gen_random_bytes(9), 'base64'), '+', '-'), '/', '_'), note text,
  updated_at timestamptz not null default now(), check (occupancy <= capacity));

create index if not exists ops_shelters_geom_idx on public.ops_shelters using gist (geom);

create table if not exists public.ops_shelter_checkins (
  id bigint generated always as identity primary key, shelter_id text not null references public.ops_shelters(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade, people integer not null check (people between 1 and 40),
  checked_in_at timestamptz not null default now(), checked_out_at timestamptz);

create unique index if not exists ops_one_open_checkin on public.ops_shelter_checkins (shelter_id, user_id) where checked_out_at is null;

create table if not exists public.ops_shelter_reports (
  id bigint generated always as identity primary key, shelter_id text not null references public.ops_shelters(id) on delete cascade,
  user_id uuid not null references public.profiles(id) on delete cascade, kind text not null, note text, created_at timestamptz not null default now());

-- QR check-in with capacity control (security definer: citizens never write ops_shelters directly)
create or replace function public.ops_shelter_checkin(p_token text, p_people integer) returns jsonb
language plpgsql security definer set search_path = public as $$
declare s public.ops_shelters; occ integer;
begin
  if auth.uid() is null then raise exception 'Sign in required'; end if;
  select * into s from public.ops_shelters where token = p_token for update;
  if not found then raise exception 'Unknown shelter code'; end if;
  if s.condition = 'closed' then raise exception 'This shelter is closed'; end if;
  if s.occupancy + p_people > s.capacity then raise exception 'Not enough space: % places left', s.capacity - s.occupancy; end if;
  insert into public.ops_shelter_checkins(shelter_id, user_id, people) values (s.id, auth.uid(), p_people);   -- unique index blocks double check-in
  occ := s.occupancy + p_people;
  update public.ops_shelters set occupancy = occ, updated_at = now(),
         condition = case when occ >= capacity then 'full' when occ >= 0.8 * capacity and condition = 'open' then 'limited' else condition end where id = s.id;
  perform public.ops_log('shelter_checkin', 'shelter', s.id, jsonb_build_object('people', p_people, 'occupancy', occ));
  return jsonb_build_object('shelter', s.name, 'occupancy', occ, 'capacity', s.capacity);
end $$;

create or replace function public.ops_nearby_shelters(p_lat double precision, p_lon double precision, p_radius_m integer default 15000, p_people integer default 1)
returns table (id text, name text, distance_m double precision, free integer, verified boolean, condition text)
language sql stable security definer set search_path = public as $$
  select s.id, s.name, st_distance(s.geom, st_setsrid(st_makepoint(p_lon, p_lat), 4326)::geography), s.capacity - s.occupancy, s.verified, s.condition
  from public.ops_shelters s
  where st_dwithin(s.geom, st_setsrid(st_makepoint(p_lon, p_lat), 4326)::geography, p_radius_m) and s.condition in ('open','limited') and s.capacity - s.occupancy >= p_people
  order by 3
$$;

-- ---------- F4: Home-Watch ----------
create table if not exists public.ops_homes (
  id text primary key default ('h-' || substr(md5(random()::text), 1, 6)), owner_id uuid not null references public.profiles(id) on delete cascade,
  label text not null, area text, lat double precision not null, lon double precision not null,
  geom geography(Point, 4326) generated always as (st_setsrid(st_makepoint(lon, lat), 4326)::geography) stored,
  evacuated boolean not null default false, created_at timestamptz not null default now());

create table if not exists public.ops_patrol_checkins (
  id bigint generated always as identity primary key, home_id text not null references public.ops_homes(id) on delete cascade,
  volunteer_id uuid not null references public.profiles(id) on delete cascade, lat double precision not null, lon double precision not null,
  distance_m double precision not null, geo_ok boolean not null, status text not null check (status in ('ok','issue')), note text,
  created_at timestamptz not null default now());

create index if not exists ops_patrol_home_idx on public.ops_patrol_checkins (home_id, created_at desc);

-- geo-tagged, time-stamped proof: distance is computed by PostGIS on the server, not trusted from the client
create or replace function public.ops_patrol_checkin(p_home text, p_lat double precision, p_lon double precision, p_status text default 'ok', p_note text default null) returns jsonb
language plpgsql security definer set search_path = public as $$
declare h public.ops_homes; dist double precision; maxd numeric := coalesce((public.setting('patrol_max_distance_m', '150'::jsonb))::text::numeric, 150); ok boolean;
begin
  if not (public.is_verified_volunteer() or public.is_officer()) then raise exception 'Only verified volunteers can log patrols'; end if;
  select * into h from public.ops_homes where id = p_home;
  if not found then raise exception 'Home not found'; end if;
  if not h.evacuated then raise exception 'This home is not marked as evacuated'; end if;
  if exists (select 1 from public.ops_patrol_checkins where home_id = p_home and volunteer_id = auth.uid() and geo_ok and created_at > now() - interval '10 minutes') then
    raise exception 'Already logged in the last 10 minutes'; end if;
  dist := st_distance(h.geom, st_setsrid(st_makepoint(p_lon, p_lat), 4326)::geography);
  ok := dist <= maxd;
  insert into public.ops_patrol_checkins(home_id, volunteer_id, lat, lon, distance_m, geo_ok, status, note) values (p_home, auth.uid(), p_lat, p_lon, round(dist::numeric, 1), ok, p_status, p_note);
  perform public.ops_log(case when ok then 'patrol_logged' else 'patrol_rejected_location' end, 'home', p_home, jsonb_build_object('distance_m', round(dist), 'status', p_status));
  return jsonb_build_object('ok', ok, 'distance_m', round(dist), 'max_m', maxd);
end $$;

-- ---------- F5: citizen reports ----------
create table if not exists public.ops_reports (
  id text primary key, user_id uuid references public.profiles(id) on delete set null, lat double precision not null, lon double precision not null,
  geom geography(Point, 4326) generated always as (st_setsrid(st_makepoint(lon, lat), 4326)::geography) stored,
  taken_at timestamptz, description text, image_hash text, storage_path text, cnn_p_flood numeric(6,5), cnn_verdict text, score numeric(5,3),
  verdict text not null default 'uncertain' check (verdict in ('verified','uncertain','rejected')), evidence jsonb, overridden_by uuid references public.profiles(id) on delete set null,
  created_at timestamptz not null default now());

create index if not exists ops_reports_geom_idx on public.ops_reports using gist (geom);

create or replace function public.ops_nearby_reports(p_lat double precision, p_lon double precision, p_hours integer default 12, p_radius_m integer default 3000) returns integer
language sql stable security definer set search_path = public as $$
  select count(*)::int from public.ops_reports where verdict <> 'rejected' and created_at > now() - make_interval(hours => p_hours)
    and st_dwithin(geom, st_setsrid(st_makepoint(p_lon, p_lat), 4326)::geography, p_radius_m)
$$;

create table if not exists public.ops_evac_plans (
  id text primary key, user_id uuid not null references public.profiles(id) on delete cascade, household jsonb not null, plan jsonb not null, created_at timestamptz not null default now());

create table if not exists public.ops_tile_overrides (
  tile_id text primary key, verdict text not null, p_flood numeric(6,5), by_user uuid references public.profiles(id) on delete set null, created_at timestamptz not null default now());

-- the shelter token (QR secret) is only for officers: expose a token-free view to everyone else
create or replace view public.ops_shelters_public with (security_invoker = false) as
  select id, name, lat, lon, capacity, occupancy, food_ok, water_ok, medical, women_children, accessible, livestock, condition, verified, verified_at, contact, note, updated_at from public.ops_shelters;

-- ---------- Storage: private bucket for citizen report photos (path: <user_id>/<file>) ----------
insert into storage.buckets (id, name, public) values ('report-photos', 'report-photos', false) on conflict (id) do nothing;

-- ---------- Realtime: live banners, shelter occupancy and report map ----------
do $$ begin
  if exists (select 1 from pg_publication where pubname = 'supabase_realtime') then
    begin alter publication supabase_realtime add table public.ops_alert_drafts; exception when duplicate_object then null; end;
    begin alter publication supabase_realtime add table public.ops_shelters; exception when duplicate_object then null; end;
    begin alter publication supabase_realtime add table public.ops_reports; exception when duplicate_object then null; end;
    begin alter publication supabase_realtime add table public.ops_deliveries; exception when duplicate_object then null; end;
  end if;
end $$;
