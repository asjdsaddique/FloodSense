\set ON_ERROR_STOP off
\pset format unaligned
\pset tuples_only on
create schema if not exists t;
grant usage on schema t to anon, authenticated, service_role;
create or replace function t.try(q text) returns text language plpgsql as $$ begin execute q; return 'OK'; exception when others then return 'ERR: '||left(sqlerrm,70); end $$;
create or replace function t.n(q text) returns text language plpgsql as $$ declare x text; begin execute q into x; return x; exception when others then return 'ERR: '||left(sqlerrm,70); end $$;
grant execute on function t.try(text), t.n(text) to anon, authenticated, service_role;

insert into bootstrap_admins(email) values ('boss@example.com');
insert into auth.users(id,email,raw_user_meta_data) values
 ('00000000-0000-0000-0000-0000000000a1','boss@example.com','{"full_name":"Boss","picture":"http://x/p.png"}'),
 ('00000000-0000-0000-0000-0000000000b1','alice@example.com','{"name":"Alice"}'),
 ('00000000-0000-0000-0000-0000000000c1','bob@example.com','{}'),
 ('00000000-0000-0000-0000-0000000000d1','ana@example.com','{}');
select 'T01 bootstrap admin role', role||' / '||coalesce(full_name,'') from profiles where email='boss@example.com';
select 'T02 normal user role', role from profiles where email='alice@example.com';
select 'T03 name fallback', full_name from profiles where email='bob@example.com';
select 'T04 predict_risk(sukkur)=0.63', public.predict_risk((select factors from city_snapshots where city_id='sukkur' limit 1),'High');

-- ===== anon
set role anon;
select 'T10 anon sees cities', count(*) from cities;
select 'T11 anon profiles', t.try('select * from profiles');
select 'T12 anon predictions', t.try('select * from predictions');
select 'T13 anon insert city', t.try($$insert into cities(id,name,province,lat,lon) values ('x','X','Y',1,1)$$);
reset role;

-- ===== alice (user)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'T20 alice sees only self', count(*) from profiles;
select 'T21 alice update own name', t.try($$update profiles set full_name='Alice A' where id=auth.uid()$$);
select 'T22 alice cannot set role', t.try($$update profiles set role='admin' where id=auth.uid()$$);
select 'T23 alice cannot set is_active', t.try($$update profiles set is_active=false where id=auth.uid()$$);
select 'T24 alice cannot edit bob', t.n($$with u as (update profiles set full_name='hack' where id='00000000-0000-0000-0000-0000000000c1' returning 1) select count(*) from u$$);
select 'T25 alice insert own prediction', t.try($$insert into predictions(user_id,city_id,city_label,factors,monsoon_level,probability,risk_level,high_risk) values (auth.uid(),'sukkur','Sukkur','{}','High',0.63,'High',true)$$);
select 'T26 alice insert prediction as bob', t.try($$insert into predictions(user_id,city_label,factors,monsoon_level,probability,risk_level,high_risk) values ('00000000-0000-0000-0000-0000000000c1','x','{}','High',0.6,'High',true)$$);
select 'T27 audit denied', t.n('select count(*) from audit_logs');
select 'T28 admin_overview denied', t.try('select admin_overview()');
select 'T29 set_role denied', t.try($$select admin_set_role('00000000-0000-0000-0000-0000000000b1','admin')$$);
select 'T30 save_snapshot denied', t.try($$select save_city_snapshot('sukkur',(select factors from city_snapshots limit 1),'High')$$);
select 'T31 delete city denied (0 rows)', t.n($$with d as (delete from cities where id='lahore' returning 1) select count(*) from d$$);
select 'T32 bootstrap_admins hidden', t.n('select count(*) from bootstrap_admins');
select 'T33 alice watch sukkur', t.try($$insert into watchlist(user_id,city_id) values (auth.uid(),'sukkur')$$);
select 'T34 alice rule sukkur>=0.55', t.try($$insert into alert_rules(user_id,city_id,min_probability,channels) values (auth.uid(),'sukkur',0.55,'{email,in_app}')$$);
select 'T35 enqueue directly denied', t.try($$select enqueue_threshold_alerts(gen_random_uuid())$$);
select 'T36 broadcast denied', t.try($$select enqueue_broadcast('t','m','{"type":"all"}')$$);
reset role;

-- ===== bob: cannot see alice data
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',false);
set role authenticated;
select 'T40 bob sees 0 predictions', count(*) from predictions;
select 'T41 bob sees 0 rules', count(*) from alert_rules;
reset role;

-- ===== boss (admin)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000a1',false);
set role authenticated;
select 'T50 admin sees all profiles', count(*) from profiles;
select 'T51 admin overview users_total', (admin_overview()->>'users_total');
select 'T52 admin make bob analyst', t.try($$select admin_set_role('00000000-0000-0000-0000-0000000000c1','analyst')$$);
select 'T53 admin cannot demote self', t.try($$select admin_set_role('00000000-0000-0000-0000-0000000000a1','user')$$);
select 'T54 admin deactivate ana', t.try($$select admin_set_active('00000000-0000-0000-0000-0000000000d1',false)$$);
select 'T55 admin deactivate self denied', t.try($$select admin_set_active('00000000-0000-0000-0000-0000000000a1',false)$$);
select 'T56 admin reads audit rows>0', (select count(*)>0 from audit_logs);
select 'T57 daily predictions rows', (select count(*) from admin_daily_predictions(7));
select 'T58 settings update', t.try($$update app_settings set value='false'::jsonb where key='live_rain_adjustment'$$);
reset role;
select 'T59 bob now analyst', role from profiles where email='bob@example.com';

-- ===== bob (analyst)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',false);
set role authenticated;
select 'T60 analyst overview ok', (admin_overview()->>'predictions_total');
select 'T61 analyst sees alice prediction', count(*) from predictions;
select 'T62 analyst set_role denied', t.try($$select admin_set_role('00000000-0000-0000-0000-0000000000b1','admin')$$);
select 'T63 analyst update city', t.try($$update cities set population=1000000 where id='sukkur'$$);
select 'T64 analyst delete city denied', t.n($$with d as (delete from cities where id='lahore' returning 1) select count(*) from d$$);
select 'T65 analyst audit denied', t.n('select count(*) from audit_logs');
-- high-risk snapshot for sukkur -> alerts for alice
select 'T66 snapshot saved prob', (save_city_snapshot('sukkur',(select factors from city_snapshots where city_id='sukkur' order by created_at desc limit 1),'High','test')).probability;
select 'T67 snapshot out-of-range rejected', t.try($$select save_city_snapshot('sukkur', (select jsonb_set(factors,'{Siltation}','99') from city_snapshots limit 1),'High')$$);
select 'T68 snapshot missing factor rejected', t.try($$select save_city_snapshot('sukkur','{"Siltation":5}','High')$$);
reset role;
select 'T70 alice queued notifications (email+in_app)', count(*) from notifications where user_id='00000000-0000-0000-0000-0000000000b1' and status='queued';
select 'T71 alert events', count(*) from alert_events where kind='threshold';

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',false);
set role authenticated;
select 'T72 second snapshot -> cooldown (no new)', (select count(*) from (select save_city_snapshot('sukkur',(select factors from city_snapshots where city_id='sukkur' order by created_at desc limit 1),'High','again')) x);
reset role;
select 'T73 still 2 notifications', count(*) from notifications where user_id='00000000-0000-0000-0000-0000000000b1';

-- ===== boss broadcast
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000a1',false);
set role authenticated;
select 'T80 broadcast to all (event id)', (enqueue_broadcast('Heavy rain','Stay alert','{"type":"all"}','{in_app,email}') is not null);
select 'T81 broadcast city sukkur', (enqueue_broadcast('Sukkur update','River rising','{"type":"city","city_id":"sukkur"}','{in_app}') is not null);
select 'T82 broadcast empty title denied', t.try($$select enqueue_broadcast('','m','{"type":"all"}')$$);
reset role;
select 'T83 in_app notif for all active users', count(*) from notifications n join alert_events e on e.id=n.event_id where e.title='Heavy rain' and n.channel='in_app';
select 'T84 inactive ana excluded', count(*) from notifications where user_id='00000000-0000-0000-0000-0000000000d1';

-- ===== alice notifications
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'T90 alice sees only own notifications', count(*) filter (where user_id<>auth.uid()) from notifications;
select 'T91 alice mark read ok', t.try($$update notifications set read_at=now() where id=(select id from notifications where user_id=auth.uid() limit 1)$$);
select 'T92 alice cannot change status', t.try($$update notifications set status='sent' where user_id=auth.uid()$$);
select 'T93 alice reads own alert events only', count(*) from alert_events;
reset role;

-- ===== service role dispatch
set role service_role;
select 'T95 service updates notif status', t.try($$update notifications set status='sent', sent_at=now() where status='queued' and channel='in_app'$$);
select 'T96 service enqueue ok', t.try($$select enqueue_threshold_alerts((select id from city_snapshots order by created_at desc limit 1))$$);
reset role;

-- ===== storage
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'T97 storage own folder', t.try($$insert into storage.objects(bucket_id,name) values ('flood-images', auth.uid()::text || '/a.jpg')$$);
select 'T98 storage other folder denied', t.try($$insert into storage.objects(bucket_id,name) values ('flood-images', '00000000-0000-0000-0000-0000000000c1/a.jpg')$$);
reset role;
