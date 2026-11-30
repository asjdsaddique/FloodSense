-- =====================================================================================================
-- FloodSense database, STEP 2 of 3: ROW LEVEL SECURITY
-- Turns on RLS for every table, creates the policies, column-level grants and storage policies.
-- Run after 1_setup.sql. Safe to run twice (policies are dropped and recreated).
-- Who may do what:  anon (not signed in) reads cities and public data only; user = own rows;
--                   volunteer / officer / analyst / admin = widening rights; service_role = server only.
-- Full matrix: docs/DATABASE.md
-- =====================================================================================================

-- ======================================================================
-- PART A: Core app: users, cities, risk model, watchlist, alert rules, history
-- ======================================================================

alter table public.profiles           enable row level security;

alter table public.cities             enable row level security;

alter table public.factors            enable row level security;

alter table public.model_versions     enable row level security;

alter table public.city_snapshots     enable row level security;

alter table public.predictions        enable row level security;

alter table public.watchlist          enable row level security;

alter table public.alert_rules        enable row level security;

alter table public.alert_events       enable row level security;

alter table public.notifications      enable row level security;

alter table public.push_subscriptions enable row level security;

alter table public.image_checks       enable row level security;

alter table public.audit_logs         enable row level security;

alter table public.app_settings       enable row level security;

alter table public.bootstrap_admins   enable row level security;

-- ---------- profiles ----------
drop policy if exists profiles_select on public.profiles;

create policy profiles_select on public.profiles for select to authenticated
  using (id = auth.uid() or public.is_staff());

drop policy if exists profiles_update_own on public.profiles;

create policy profiles_update_own on public.profiles for update to authenticated
  using (id = auth.uid()) with check (id = auth.uid());

-- role / is_active / email can NOT be changed by clients: only these columns are updatable
revoke update on public.profiles from authenticated, anon;

grant update (full_name, avatar_url, preferred_city_id, phone, locale, timezone, email_alerts, push_alerts, in_app_alerts, last_seen_at)
  on public.profiles to authenticated;

revoke insert, delete on public.profiles from authenticated, anon;

-- ---------- reference data: readable by everyone (guests can browse cities) ----------
drop policy if exists cities_select on public.cities;

create policy cities_select on public.cities for select to anon, authenticated using (is_active or public.is_staff());

drop policy if exists cities_insert on public.cities;

create policy cities_insert on public.cities for insert to authenticated with check (public.is_staff());

drop policy if exists cities_update on public.cities;

create policy cities_update on public.cities for update to authenticated using (public.is_staff()) with check (public.is_staff());

drop policy if exists cities_delete on public.cities;

create policy cities_delete on public.cities for delete to authenticated using (public.is_admin());

drop policy if exists factors_select on public.factors;

create policy factors_select on public.factors for select to anon, authenticated using (true);

drop policy if exists factors_write on public.factors;

create policy factors_write on public.factors for all to authenticated using (public.is_admin()) with check (public.is_admin());

drop policy if exists model_versions_select on public.model_versions;

create policy model_versions_select on public.model_versions for select to anon, authenticated using (true);

drop policy if exists model_versions_write on public.model_versions;

create policy model_versions_write on public.model_versions for all to authenticated using (public.is_admin()) with check (public.is_admin());

drop policy if exists snapshots_select on public.city_snapshots;

create policy snapshots_select on public.city_snapshots for select to anon, authenticated using (true);

drop policy if exists snapshots_insert on public.city_snapshots;

create policy snapshots_insert on public.city_snapshots for insert to authenticated with check (public.is_staff());

drop policy if exists snapshots_delete on public.city_snapshots;

create policy snapshots_delete on public.city_snapshots for delete to authenticated using (public.is_admin());

-- ---------- user-owned data ----------
drop policy if exists predictions_select on public.predictions;

create policy predictions_select on public.predictions for select to authenticated using (user_id = auth.uid() or public.is_staff());

drop policy if exists predictions_insert on public.predictions;

create policy predictions_insert on public.predictions for insert to authenticated with check (user_id = auth.uid());

drop policy if exists predictions_delete on public.predictions;

create policy predictions_delete on public.predictions for delete to authenticated using (user_id = auth.uid() or public.is_admin());

drop policy if exists watchlist_all on public.watchlist;

create policy watchlist_all on public.watchlist for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists watchlist_staff_read on public.watchlist;

create policy watchlist_staff_read on public.watchlist for select to authenticated using (public.is_staff());

drop policy if exists alert_rules_all on public.alert_rules;

create policy alert_rules_all on public.alert_rules for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists alert_rules_staff_read on public.alert_rules;

create policy alert_rules_staff_read on public.alert_rules for select to authenticated using (public.is_staff());

drop policy if exists alert_rules_admin_write on public.alert_rules;

create policy alert_rules_admin_write on public.alert_rules for update to authenticated using (public.is_admin()) with check (public.is_admin());

drop policy if exists push_subs_all on public.push_subscriptions;

create policy push_subs_all on public.push_subscriptions for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists push_subs_admin on public.push_subscriptions;

create policy push_subs_admin on public.push_subscriptions for select to authenticated using (public.is_admin());

drop policy if exists image_checks_select on public.image_checks;

create policy image_checks_select on public.image_checks for select to authenticated using (user_id = auth.uid() or public.is_staff());

drop policy if exists image_checks_insert on public.image_checks;

create policy image_checks_insert on public.image_checks for insert to authenticated with check (user_id = auth.uid());

drop policy if exists image_checks_delete on public.image_checks;

create policy image_checks_delete on public.image_checks for delete to authenticated using (user_id = auth.uid() or public.is_admin());

-- ---------- alerts & notifications ----------
drop policy if exists alert_events_select on public.alert_events;

create policy alert_events_select on public.alert_events for select to authenticated
  using (public.is_staff() or exists (select 1 from public.notifications n where n.event_id = alert_events.id and n.user_id = auth.uid()));

-- events are created only through the SECURITY DEFINER functions / service role (no insert policy)

drop policy if exists notifications_select on public.notifications;

create policy notifications_select on public.notifications for select to authenticated using (user_id = auth.uid() or public.is_staff());

drop policy if exists notifications_update_own on public.notifications;

create policy notifications_update_own on public.notifications for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

revoke update on public.notifications from authenticated, anon;

grant update (read_at) on public.notifications to authenticated;

-- users may only mark as read
drop policy if exists notifications_delete_own on public.notifications;

create policy notifications_delete_own on public.notifications for delete to authenticated using (user_id = auth.uid());

revoke insert on public.notifications from authenticated, anon;

-- ---------- admin-only ----------
drop policy if exists audit_select on public.audit_logs;

create policy audit_select on public.audit_logs for select to authenticated using (public.is_admin());

revoke insert, update, delete on public.audit_logs from authenticated, anon;

drop policy if exists settings_select on public.app_settings;

create policy settings_select on public.app_settings for select to authenticated using (true);

drop policy if exists settings_write on public.app_settings;

create policy settings_write on public.app_settings for all to authenticated using (public.is_admin()) with check (public.is_admin());

drop policy if exists bootstrap_admin_only on public.bootstrap_admins;

create policy bootstrap_admin_only on public.bootstrap_admins for all to authenticated using (public.is_admin()) with check (public.is_admin());

-- ---------- anon (not logged in): read-only reference data, nothing else ----------
revoke all on public.profiles, public.predictions, public.watchlist, public.alert_rules, public.alert_events,
  public.notifications, public.push_subscriptions, public.image_checks, public.audit_logs, public.app_settings,
  public.bootstrap_admins from anon;

revoke insert, update, delete on public.cities, public.factors, public.model_versions, public.city_snapshots from anon;

-- ---------- function privileges ----------
revoke all on function public.save_city_snapshot(text, jsonb, text, text, text) from public, anon;

revoke all on function public.enqueue_threshold_alerts(uuid)                    from public, anon, authenticated;

revoke all on function public.enqueue_broadcast(text, text, jsonb, public.notify_channel[]) from public, anon;

revoke all on function public.admin_set_role(uuid, public.app_role)             from public, anon;

revoke all on function public.admin_set_active(uuid, boolean)                   from public, anon;

revoke all on function public.admin_overview()                                  from public, anon;

revoke all on function public.admin_daily_predictions(integer)                  from public, anon;

revoke all on function public.admin_top_cities(integer, integer)                from public, anon;

revoke all on function public.touch_last_seen()                                 from public, anon;

grant execute on function public.save_city_snapshot(text, jsonb, text, text, text) to authenticated, service_role;

grant execute on function public.enqueue_threshold_alerts(uuid)                    to service_role;

grant execute on function public.enqueue_broadcast(text, text, jsonb, public.notify_channel[]) to authenticated, service_role;

grant execute on function public.admin_set_role(uuid, public.app_role)             to authenticated;

grant execute on function public.admin_set_active(uuid, boolean)                   to authenticated;

grant execute on function public.admin_overview()                                  to authenticated;

grant execute on function public.admin_daily_predictions(integer)                  to authenticated;

grant execute on function public.admin_top_cities(integer, integer)                to authenticated;

grant execute on function public.touch_last_seen()                                 to authenticated;

drop policy if exists "flood images: own upload" on storage.objects;

create policy "flood images: own upload" on storage.objects for insert to authenticated
  with check (bucket_id = 'flood-images' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists "flood images: own read" on storage.objects;

create policy "flood images: own read" on storage.objects for select to authenticated
  using (bucket_id = 'flood-images' and ((storage.foldername(name))[1] = auth.uid()::text or public.is_staff()));

drop policy if exists "flood images: own delete" on storage.objects;

create policy "flood images: own delete" on storage.objects for delete to authenticated
  using (bucket_id = 'flood-images' and ((storage.foldername(name))[1] = auth.uid()::text or public.is_admin()));

-- ======================================================================
-- PART B: Sharing: share links and emergency contacts
-- ======================================================================

alter table public.shared_reports enable row level security;

drop policy if exists shared_reports_select on public.shared_reports;

create policy shared_reports_select on public.shared_reports for select to authenticated using (user_id = auth.uid() or public.is_staff());

drop policy if exists shared_reports_delete on public.shared_reports;

create policy shared_reports_delete on public.shared_reports for delete to authenticated using (user_id = auth.uid() or public.is_admin());

revoke all on public.shared_reports from anon;

revoke insert, update on public.shared_reports from authenticated;

revoke all on function public.create_shared_report(jsonb, integer) from public, anon;

revoke all on function public.get_shared_report(text) from public;

grant execute on function public.create_shared_report(jsonb, integer) to authenticated;

grant execute on function public.get_shared_report(text) to anon, authenticated;

-- ======================================================================
-- PART C: Operations: alert drafts and officer approval gate, shelters, Home-Watch, reports, evacuation plans, activity log
-- ======================================================================

alter table public.ops_volunteers      enable row level security;

alter table public.ops_activity_log    enable row level security;

alter table public.ops_alert_drafts    enable row level security;

alter table public.ops_deliveries      enable row level security;

alter table public.ops_gate_attempts   enable row level security;

alter table public.ops_shelters        enable row level security;

alter table public.ops_shelter_checkins enable row level security;

alter table public.ops_shelter_reports enable row level security;

alter table public.ops_homes           enable row level security;

alter table public.ops_patrol_checkins enable row level security;

alter table public.ops_reports         enable row level security;

alter table public.ops_evac_plans      enable row level security;

alter table public.ops_tile_overrides  enable row level security;

drop policy if exists vol_read on public.ops_volunteers;

create policy vol_read on public.ops_volunteers for select to authenticated using (user_id = auth.uid() or public.is_responder());

drop policy if exists vol_write on public.ops_volunteers;

create policy vol_write on public.ops_volunteers for all to authenticated using (public.is_officer()) with check (public.is_officer());

drop policy if exists act_read on public.ops_activity_log;

create policy act_read on public.ops_activity_log for select to authenticated using (public.is_responder());

drop policy if exists drafts_read on public.ops_alert_drafts;

create policy drafts_read on public.ops_alert_drafts for select to authenticated using (public.is_responder());

drop policy if exists drafts_insert on public.ops_alert_drafts;

create policy drafts_insert on public.ops_alert_drafts for insert to authenticated with check (public.is_responder());

drop policy if exists drafts_update on public.ops_alert_drafts;

create policy drafts_update on public.ops_alert_drafts for update to authenticated using (public.is_officer()) with check (public.is_officer());

drop policy if exists deliveries_read on public.ops_deliveries;

create policy deliveries_read on public.ops_deliveries for select to authenticated using (user_id = auth.uid() or public.is_responder());

drop policy if exists deliveries_mark_read on public.ops_deliveries;

create policy deliveries_mark_read on public.ops_deliveries for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists gate_read on public.ops_gate_attempts;

create policy gate_read on public.ops_gate_attempts for select to authenticated using (public.is_responder());

drop policy if exists shelters_read on public.ops_shelters;

create policy shelters_read on public.ops_shelters for select to anon, authenticated using (true);

drop policy if exists shelters_write on public.ops_shelters;

create policy shelters_write on public.ops_shelters for all to authenticated using (public.is_officer()) with check (public.is_officer());

drop policy if exists sci_read on public.ops_shelter_checkins;

create policy sci_read on public.ops_shelter_checkins for select to authenticated using (user_id = auth.uid() or public.is_responder() or public.is_verified_volunteer());

drop policy if exists sr_read on public.ops_shelter_reports;

create policy sr_read on public.ops_shelter_reports for select to anon, authenticated using (true);

drop policy if exists sr_insert on public.ops_shelter_reports;

create policy sr_insert on public.ops_shelter_reports for insert to authenticated with check (user_id = auth.uid() and (public.is_verified_volunteer() or public.is_officer()));

drop policy if exists homes_owner on public.ops_homes;

create policy homes_owner on public.ops_homes for all to authenticated using (owner_id = auth.uid()) with check (owner_id = auth.uid());

drop policy if exists homes_patrol_read on public.ops_homes;

create policy homes_patrol_read on public.ops_homes for select to authenticated using (public.is_responder() or (evacuated and public.is_verified_volunteer()));

drop policy if exists patrol_read on public.ops_patrol_checkins;

create policy patrol_read on public.ops_patrol_checkins for select to authenticated
  using (public.is_responder() or volunteer_id = auth.uid() or (geo_ok and exists (select 1 from public.ops_homes h where h.id = home_id and h.owner_id = auth.uid())));

drop policy if exists patrol_admin_delete on public.ops_patrol_checkins;

create policy patrol_admin_delete on public.ops_patrol_checkins for delete to authenticated using (public.is_admin());

drop policy if exists reports_read on public.ops_reports;

create policy reports_read on public.ops_reports for select to anon, authenticated using (verdict <> 'rejected' or user_id = auth.uid() or public.is_responder());

drop policy if exists reports_insert on public.ops_reports;

create policy reports_insert on public.ops_reports for insert to authenticated with check (user_id = auth.uid() and verdict <> 'verified');

-- clients cannot self-verify
drop policy if exists reports_officer on public.ops_reports;

create policy reports_officer on public.ops_reports for update to authenticated using (public.is_officer()) with check (public.is_officer());

drop policy if exists reports_admin_delete on public.ops_reports;

create policy reports_admin_delete on public.ops_reports for delete to authenticated using (public.is_admin());

drop policy if exists plans_own on public.ops_evac_plans;

create policy plans_own on public.ops_evac_plans for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

drop policy if exists tiles_read on public.ops_tile_overrides;

create policy tiles_read on public.ops_tile_overrides for select to anon, authenticated using (true);

drop policy if exists tiles_write on public.ops_tile_overrides;

create policy tiles_write on public.ops_tile_overrides for all to authenticated using (public.is_responder()) with check (public.is_responder());

revoke select on public.ops_shelters from anon;

grant select on public.ops_shelters_public, public.ops_banners to anon, authenticated;

grant execute on function public.ops_approve_draft(text), public.ops_reject_draft(text, text), public.ops_shelter_checkin(text, integer),
  public.ops_nearby_shelters(double precision, double precision, integer, integer), public.ops_patrol_checkin(text, double precision, double precision, text, text),
  public.ops_nearby_reports(double precision, double precision, integer, integer) to authenticated;

revoke execute on function public.ops_approve_draft(text), public.ops_reject_draft(text, text), public.ops_shelter_checkin(text, integer), public.ops_patrol_checkin(text, double precision, double precision, text, text) from anon;

drop policy if exists "report photos: own upload" on storage.objects;

create policy "report photos: own upload" on storage.objects for insert to authenticated with check (bucket_id = 'report-photos' and (storage.foldername(name))[1] = auth.uid()::text);

drop policy if exists "report photos: own or responder read" on storage.objects;

create policy "report photos: own or responder read" on storage.objects for select to authenticated using (bucket_id = 'report-photos' and ((storage.foldername(name))[1] = auth.uid()::text or public.is_responder()));
