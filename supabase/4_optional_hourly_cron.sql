-- =====================================================================================================
-- FloodSense database, OPTIONAL step 4: run the alert check every hour from inside Supabase (free).
-- Only if you want hourly checks. Run after steps 1 to 3.
-- =====================================================================================================

-- OPTIONAL: run the alert job every hour for free from inside Supabase (Vercel Hobby only allows 1 cron run per day).
-- 1) Dashboard > Database > Extensions: enable  pg_cron  and  pg_net
-- 2) Replace YOUR-APP and YOUR_CRON_SECRET, then run:
select cron.schedule(
  'floodsense-evaluate',
  '0 * * * *',
  $$ select net.http_get(
       url     := 'https://YOUR-APP.vercel.app/api/cron/evaluate',
       headers := '{"Authorization": "Bearer YOUR_CRON_SECRET"}'::jsonb
     ) $$
);
-- To remove:  select cron.unschedule('floodsense-evaluate');
