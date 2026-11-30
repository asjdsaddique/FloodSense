# FloodSense database (Supabase / PostgreSQL)

No migrations to track. Run **three files, in this order**, in **Supabase > SQL Editor > New query** (paste, Run):

| Step | File | What it does |
|---|---|---|
| 1 | `1_setup.sql` | Extensions (PostGIS, pgcrypto), enums, tables, indexes, functions, triggers, views, storage buckets, realtime |
| 2 | `2_rls.sql` | Row Level Security on every table, policies, column-level grants, storage policies |
| 3 | `3_seed.sql` | The 20 factors, Ridge coefficients, 14 pilot cities with a first risk snapshot, default settings, emergency numbers |
| optional | `4_optional_hourly_cron.sql` | Hourly alert check from inside Supabase (needs `pg_cron` and `pg_net`) |

Every file is safe to run twice. Use a **new** project, or any project that already has the older scripts: nothing breaks.

**Before you first sign in**, open `3_seed.sql`, edit the one line near the top (your Google e-mail), remove the two dashes and run it. That account becomes admin. Already signed in? `update public.profiles set role='admin' where email='you@gmail.com';`

Folders
- `tests/` : 125 SQL checks. `bash supabase/tests/run_tests.sh floodsense_test` on a local PostgreSQL 16 + PostGIS (uses a small stub of Supabase's auth and storage; never run the stub on a real project).
- `tools/export_seed.py` : rebuilds `3_seed.sql` from your own `backend/models/risk_model.pkl`.

Guide: `../docs/DEPLOYMENT.md`. Table reference and security matrix: `../docs/DATABASE.md`.
