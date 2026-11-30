\set ON_ERROR_STOP off
\pset format unaligned
\pset tuples_only on
-- run after 01_security_tests.sql (t.try / t.n helpers exist). Users: boss=admin a1, alice=user b1, bob=analyst c1
update profiles set role='analyst' where id='00000000-0000-0000-0000-0000000000c1';
insert into auth.users(id,email) values ('00000000-0000-0000-0000-0000000000e1','farhan@example.com'),('00000000-0000-0000-0000-0000000000e2','bilal@example.com'),('00000000-0000-0000-0000-0000000000e3','sana@example.com');
update profiles set role='officer', full_name='Farhan' where id='00000000-0000-0000-0000-0000000000e1';
update profiles set role='volunteer', full_name='Bilal' where id='00000000-0000-0000-0000-0000000000e2';
update profiles set role='volunteer', full_name='Sana' where id='00000000-0000-0000-0000-0000000000e3';
update profiles set preferred_city_id='sukkur' where id in ('00000000-0000-0000-0000-0000000000b1','00000000-0000-0000-0000-0000000000e1');
insert into ops_volunteers(user_id,verified) values ('00000000-0000-0000-0000-0000000000e2',true),('00000000-0000-0000-0000-0000000000e3',false);
insert into ops_shelters(id,name,lat,lon,capacity,occupancy,token) values ('sh-1','Hall',27.70,68.86,100,10,'TOK1'),('sh-2','Far hall',27.9,69.1,50,0,'TOK2');
insert into ops_homes(id,owner_id,label,lat,lon,evacuated) values ('h-1','00000000-0000-0000-0000-0000000000b1','Alice home',27.7061,68.8602,true);
-- service inserts a pending draft (agents run server-side with the service key)
select set_config('request.jwt.claim.role','service_role',false);
insert into ops_alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur) values ('d-1','sukkur','Sukkur','High',0.63,'t','t','Flood risk in Sukkur is HIGH (63%). Prepare to evacuate.','سیلاب');
select 'O01 service can create pending draft', status from ops_alert_drafts where id='d-1';
select set_config('request.jwt.claim.role','',false);

-- ===== approval gate
select 'G01 raw delivery of pending draft blocked', t.try($$insert into ops_deliveries(draft_id,channel,status) values ('d-1','in_app','sent')$$);
select 'G02 pending->sent directly blocked', t.try($$update ops_alert_drafts set status='sent' where id='d-1'$$);
select 'G03 pending->approved by plain update (no role) blocked', t.try($$update ops_alert_drafts set status='approved' where id='d-1'$$);
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'G10 citizen cannot read drafts', count(*) from ops_alert_drafts;
select 'G11 citizen cannot approve', t.try($$select ops_approve_draft('d-1')$$);
select 'G12 citizen cannot create draft', t.try($$insert into ops_alert_drafts(id,city_name,severity) values ('x','a','High')$$);
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',false);
set role authenticated;
select 'G13 analyst can read drafts', count(*) from ops_alert_drafts;
select 'G14 analyst cannot approve', t.try($$select ops_approve_draft('d-1')$$);
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e2',false);
set role authenticated;
select 'G15 volunteer cannot approve', t.try($$select ops_approve_draft('d-1')$$);
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e1',false);
set role authenticated;
select 'G20 officer approves + sends', ops_approve_draft('d-1')->>'sent';
select 'G21 status is sent, reviewer recorded', status||' / '||(select full_name from profiles where id=reviewed_by) from ops_alert_drafts where id='d-1';
select 'G22 banner + 2 in-app fan-out', (select count(*) from ops_deliveries where channel='banner')||' / '||(select count(*) from ops_deliveries where channel='in_app');
select 'G23 approve again refused', t.try($$select ops_approve_draft('d-1')$$);
select 'G24 text of sent draft locked', t.try($$update ops_alert_drafts set body_en='changed' where id='d-1'$$);
reset role;
select 'G25 activity log has the approval', count(*) from ops_activity_log where action='alert_approved_and_sent';
select set_config('request.jwt.claim.role','service_role',false);
insert into ops_alert_drafts(id,city_id,city_name,severity,probability,title_en,title_ur,body_en,body_ur) values ('d-2','sukkur','Sukkur','Severe',0.7,'t','t','x','y');
select set_config('request.jwt.claim.role','',false);
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e1',false);
set role authenticated;
select 'G30 reject needs a reason', t.try($$select ops_reject_draft('d-2','')$$);
select 'G31 officer rejects', t.try($$select ops_reject_draft('d-2','Duplicate of PMD notice')$$);
select 'G32 rejected cannot be sent', t.try($$update ops_alert_drafts set status='sent' where id='d-2'$$);
reset role;
-- ===== public banners
set role anon;
select 'B01 anon sees live banner', count(*) from ops_banners;
select 'B02 anon cannot read drafts table', t.try('select * from ops_alert_drafts');
select 'B03 anon sees shelters without token', t.try('select token from ops_shelters_public');
select 'B04 anon cannot read shelters table (token)', t.try('select token from ops_shelters');
reset role;
-- ===== inbox privacy
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'I01 alice reads only her deliveries', count(*) from ops_deliveries where user_id is distinct from auth.uid() and user_id is not null;
select 'I02 alice has an in-app alert', count(*) from ops_deliveries where channel='in_app';
-- ===== shelters
select 'S01 alice checks in (3 people)', ops_shelter_checkin('TOK1',3)->>'occupancy';
select 'S02 double check-in refused', t.try($$select ops_shelter_checkin('TOK1',1)$$);
select 'S03 over capacity refused', t.try($$select ops_shelter_checkin('TOK2',99)$$);
select 'S04 direct occupancy edit denied (0 rows)', t.n($$with u as (update ops_shelters set occupancy=0 where id='sh-1' returning 1) select count(*) from u$$);
select 'S05 PostGIS nearby shelters (15 km)', count(*) from ops_nearby_shelters(27.7052,68.8574,15000,1);
select 'S06 nearest first', (select name from ops_nearby_shelters(27.7052,68.8574,15000,1) limit 1);
select 'S07 citizen cannot verify shelter (0 rows)', t.n($$with u as (update ops_shelters set verified=true where id='sh-1' returning 1) select count(*) from u$$);
reset role;
-- ===== volunteers + home-watch
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e3',false);
set role authenticated;
select 'H01 unverified volunteer patrol refused', t.try($$select ops_patrol_checkin('h-1',27.7061,68.8602)$$);
select 'H02 unverified volunteer cannot report shelter', t.try($$insert into ops_shelter_reports(shelter_id,user_id,kind) values ('sh-1',auth.uid(),'water_out')$$);
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e2',false);
set role authenticated;
select 'H10 verified volunteer far patrol flagged (geo_ok=false)', ops_patrol_checkin('h-1',27.72,68.90)->>'ok';
select 'H11 near patrol accepted (PostGIS distance)', ops_patrol_checkin('h-1',27.7062,68.8603,'ok','door locked')->>'ok';
select 'H12 10-minute rate limit', t.try($$select ops_patrol_checkin('h-1',27.7062,68.8603)$$);
select 'H13 verified volunteer reports shelter', t.try($$insert into ops_shelter_reports(shelter_id,user_id,kind) values ('sh-1',auth.uid(),'water_out')$$);
select 'H14 volunteer sees evacuated homes', count(*) from ops_homes;
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'H20 owner sees only geo-ok patrols', count(*) from ops_patrol_checkins;
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000d1',false);
set role authenticated;
select 'H21 stranger sees no homes or patrols', (select count(*) from ops_homes)||'/'||(select count(*) from ops_patrol_checkins);
reset role;
-- ===== reports
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'R01 citizen cannot insert pre-verified report', t.try($$insert into ops_reports(id,user_id,lat,lon,verdict) values ('r-x',auth.uid(),27.7,68.86,'verified')$$);
select 'R02 citizen inserts uncertain report', t.try($$insert into ops_reports(id,user_id,lat,lon,verdict) values ('r-1',auth.uid(),27.7,68.86,'uncertain')$$);
select 'R03 citizen cannot upgrade own report (0 rows)', t.n($$with u as (update ops_reports set verdict='verified' where id='r-1' returning 1) select count(*) from u$$);
reset role;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000e1',false);
set role authenticated;
select 'R04 officer verifies', t.n($$with u as (update ops_reports set verdict='verified', overridden_by=auth.uid() where id='r-1' returning 1) select count(*) from u$$);
select 'R05 nearby reports (PostGIS, 3 km)', ops_nearby_reports(27.7,68.86);
reset role;
set role anon;
select 'R10 anon sees verified reports only', count(*) from ops_reports;
reset role;
select set_config('request.jwt.claim.sub','',false);
select 'X01 storage bucket exists', count(*) from storage.buckets where id='report-photos';
select 'X02 geometry is PostGIS geography', pg_typeof(geom)::text from ops_shelters limit 1;
