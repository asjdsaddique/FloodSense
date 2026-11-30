\set ON_ERROR_STOP off
\pset format unaligned
\pset tuples_only on
-- run after 01_security_tests.sql (uses its users)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',false);
set role authenticated;
select 'S01 alice creates link', length(create_shared_report('{"city":"Sukkur","probability":0.63}'::jsonb));
select 'S02 oversize payload rejected', t.try($$select create_shared_report(jsonb_build_object('x', repeat('a', 40000)))$$);
select 'S03 direct insert denied', t.try($$insert into shared_reports(user_id,payload) values (auth.uid(),'{}')$$);
select 'S04 alice sees own link', count(*) from shared_reports;
reset role;
select set_config('request.jwt.claim.sub','',false);
update shared_reports set expires_at = now() + interval '30 days';
select token as tok from shared_reports limit 1 \gset
set role anon;
select 'S10 anon reads by token', get_shared_report(:'tok')->'payload'->>'city';
select 'S11 anon cannot list table', t.try('select * from shared_reports');
select 'S12 anon cannot create', t.try($$select create_shared_report('{}')$$);
select 'S13 unknown token -> null', coalesce(get_shared_report('nope')::text,'null');
reset role;
select 'S14 views incremented', views from shared_reports where token = :'tok';
select 'S15 shared_by first name only', (select get_shared_report(token)->>'shared_by' from shared_reports limit 1);
update shared_reports set expires_at = now() - interval '1 day';
set role anon;
reset role;
select 'S17 expired by real token -> null', coalesce(get_shared_report(:'tok')::text,'null');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',false);
set role authenticated;
select 'S20 bob (analyst) can read all links', count(*) from shared_reports;
reset role;
select 'S30 emergency_contacts seeded', jsonb_array_length(value) from app_settings where key='emergency_contacts';
