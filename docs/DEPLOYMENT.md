# FloodSense: full deploy guide (Supabase + Railway + Vercel)

**What runs where**

| Part | Host | Job |
|---|---|---|
| Database + Google login + file storage | **Supabase** | tables, security rules, `profiles`, backups |
| Python API (`backend/`) | **Railway** | risk model, image model, accounts, shelters, alerts, sensors |
| Website (`frontend/`) | **Vercel** | pages, PWA app, daily alert cron |

**Order (do not skip around):** 0 GitHub > 1 Supabase > 2 Google login > 3 Railway > 4 Vercel > 5 connect all three > 6 test.
Time: about 45 minutes. Keep a notepad open: you will copy several URLs and keys between sites.

---

## 0. GitHub (once)
1. Delete these from the copy you push (keep your own copy locally): `backend/models/flood_model.pkl` (171 MB, over GitHub's 100 MB limit), `node_modules`, `.next`, any `.env` / `.env.local`.
   `risk_model.pkl` (4 KB) **must** be pushed.
2. In the project folder:
   ```
   git init
   git add .
   git commit -m "FloodSense"
   git branch -M main
   git remote add origin https://github.com/YOU/floodsense.git
   git push -u origin main
   ```
   (Create the empty repo on github.com first. Private is fine.)

---

## 1. Supabase (database)
1. supabase.com > **New project**: name `floodsense`, region near Pakistan users (Singapore or Mumbai), set a database password and save it.
2. **SQL Editor > New query.** Paste and **Run**, one file at a time, in this order:
   1. `supabase/1_setup.sql`
   2. `supabase/2_rls.sql`
   3. `supabase/3_seed.sql`  (first put your Gmail in its marked line at the top, remove the two dashes)
   Each says "Success". They are safe to run again.
3. **Make yourself admin before your first login**, new query:
   ```sql
   insert into public.bootstrap_admins (email) values ('your-gmail@gmail.com') on conflict do nothing;
   ```
   Already logged in once? Use instead:
   ```sql
   update public.profiles set role='admin' where email='your-gmail@gmail.com';
   ```
4. **Project Settings > API.** Write down:
   - **Project URL** (`https://xxxx.supabase.co`)
   - **anon key** (safe for the browser)
   - **service_role key** (SECRET. Server only. Never in Git, never in a `NEXT_PUBLIC_` variable)
5. Check: **Table Editor** shows tables such as `profiles`, `cities`, `factors`, and **Storage** shows `flood-images`, `report-photos`.
6. Optional hourly alerts from inside Supabase: run `supabase/4_optional_hourly_cron.sql` **after step 5 below** (it needs your live site URL).

Free plan: 500 MB database, 1 GB files. **A free project pauses after about 7 days with no activity**; the daily Vercel cron keeps it awake. If paused, press Restore in the dashboard.

---

## 2. Google login
1. console.cloud.google.com > create a project > **APIs & Services > OAuth consent screen**: External, app name, your e-mail, add yourself as a **test user**.
2. **Credentials > Create credentials > OAuth client ID > Web application**
   - Authorized JavaScript origins: `http://localhost:3000` (add the Vercel URL later, step 5)
   - Authorized redirect URI: `https://YOUR-REF.supabase.co/auth/v1/callback`
3. Copy **Client ID** and **Client secret**.
4. Supabase > **Authentication > Providers > Google** > enable > paste both > Save.
5. Supabase > **Authentication > URL Configuration** is finished in step 5 (after Vercel gives you a URL).

---

## 3. Railway (Python API)
1. railway.app > **New Project > Deploy from GitHub repo** > pick your repo.
2. Service > **Settings**:
   - **Root Directory:** `backend`
   - It builds from `backend/Dockerfile` automatically.
   - **Networking > Generate Domain** > copy it (`https://xxx.up.railway.app`).
3. **Volume** (keeps accounts, shelters, alerts after redeploys): service > **Volumes > New Volume** > mount path `/data`.
4. **Variables** > add:

| Variable | Value |
|---|---|
| `OPS_DB_PATH` | `/data/ops.db` |
| `ADMIN_EMAIL` | your e-mail |
| `ADMIN_PASSWORD` | your own, 8+ characters |
| `ADMIN_NAME` | `Administrator` |
| `SEED_DEMO` | `0` |
| `DEMO_AUTH` | `0` |
| `DEMO_LOGINS` | `0` |
| `CORS_ORIGINS` | `*` for now (locked in step 5) |
| `SUPABASE_URL` | Project URL from step 1.4 |
| `SUPABASE_SERVICE_ROLE_KEY` | service_role key from step 1.4 |

   Do **not** set `PORT`. With the two Supabase variables the API also copies `ops.db` into a private Storage bucket `ops-backup` (extra safety net). Set `OPS_BACKUP=0` to turn that off.
5. Wait for the green "Active" deploy. Open `https://YOUR-API.up.railway.app/api/health`: JSON means it works.

**Optional e-mail and push** (add only what you use): `RESEND_API_KEY` + `RESEND_FROM`, or free `SMTP_HOST` / `SMTP_PORT=587` / `SMTP_USER` / `SMTP_PASS` / `SMTP_FROM` (Brevo or Gmail app password); `FIREBASE_PROJECT_ID` + `FIREBASE_SERVICE_ACCOUNT_JSON` for push.

### Image model (your `flood_model.pkl`)
The default image has no PyTorch, so the image check says "not ready". Everything else works. To enable it: upload `flood_model.pkl` somewhere with a **direct download link**, set `FLOOD_MODEL_URL` to it, and in Railway Settings set **Dockerfile Path** to `Dockerfile.image`. That needs about 2 GB RAM (paid plan). Then `/api/health` shows `flood_model.pkl (CLIP)`.

---

## 4. Vercel (website)
1. vercel.com > **Add New > Project** > import the repo.
2. **Root Directory:** `frontend`. Framework: Next.js (auto).
3. **Environment Variables:**

| Variable | Value |
|---|---|
| `NEXT_PUBLIC_API_URL` | Railway URL, no slash at the end |
| `NEXT_PUBLIC_SITE_URL` | `https://your-name.vercel.app` (you may change it after step 5) |
| `NEXT_PUBLIC_SUPABASE_URL` | Project URL |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | anon key |
| `SUPABASE_SERVICE_ROLE_KEY` | service_role key (leave "Sensitive" ticked) |
| `CRON_SECRET` | any long random text. Save it, step 6 and the optional cron use it |

   Optional: `RESEND_API_KEY`, `RESEND_FROM`, OneSignal or Firebase values (see `frontend/.env.example`).
4. **Deploy.** Note the final URL.
5. `frontend/vercel.json` runs `/api/cron/evaluate` daily at 03:00 UTC (08:00 Pakistan). Free Hobby plan allows once a day.

---

## 5. Connect all three
1. **Railway** > Variables > `CORS_ORIGINS` = your exact Vercel URL (no slash, e.g. `https://floodsense.vercel.app`). Saves and redeploys.
2. **Vercel** > check `NEXT_PUBLIC_SITE_URL` equals that URL. After any `NEXT_PUBLIC_*` change press **Redeploy**.
3. **Google Cloud** > your OAuth client > add the Vercel URL to **Authorized JavaScript origins**.
4. **Supabase** > Authentication > **URL Configuration**:
   - Site URL = `https://your-name.vercel.app`
   - Redirect URLs: `http://localhost:3000/**` and `https://your-name.vercel.app/**`
5. Optional hourly cron: open `supabase/4_optional_hourly_cron.sql`, put your Vercel URL and `CRON_SECRET` where it says, run it in the SQL Editor.

---

## 6. Real APIs: what is already built in, and what you add

**Already working, no key and nothing to add** (the app shows this list under **About > Real data services**, live from `/api/sources`):

| Service | Used for |
|---|---|
| Open-Meteo Weather | live rain, temperature, 7-day rain outlook |
| Open-Meteo Flood (GloFAS) | river flow and rise |
| Open-Meteo Geocoding | search any place in the world |
| OpenStreetMap tiles | every map |

**Optional: add only the ones you want.**

| Feature | Variables | Where to add them |
|---|---|---|
| Database backup (survives redeploy) | `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | **Railway** |
| E-mail alerts (own domain) | `RESEND_API_KEY`, `RESEND_FROM` | **Railway** and **Vercel** |
| E-mail alerts (free, no domain) | `SMTP_HOST`, `SMTP_PORT=587`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | **Railway** |
| Phone push (Firebase) | `FIREBASE_PROJECT_ID`, `FIREBASE_SERVICE_ACCOUNT_JSON` | **Railway** |
| Phone push in the browser | `NEXT_PUBLIC_FIREBASE_API_KEY`, `..._AUTH_DOMAIN`, `..._PROJECT_ID`, `..._MESSAGING_SENDER_ID`, `..._APP_ID`, `..._VAPID_KEY` | **Vercel** |
| Phone push (OneSignal) instead | `NEXT_PUBLIC_ONESIGNAL_APP_ID`, `ONESIGNAL_APP_ID`, `ONESIGNAL_REST_API_KEY` | **Vercel** |
| AI-written warning drafts | `ANTHROPIC_API_KEY` | **Railway** |
| Google login + Supabase tables | `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY` | **Vercel** |

After adding variables: Railway redeploys by itself; on Vercel press **Redeploy** (needed for every `NEXT_PUBLIC_*`). Choose Firebase **or** OneSignal, not both.
Open **About** on your site: a green tick means that service is on, a grey one tells you which variable is missing.

### Speed tips (already built in)
- The API pre-loads weather and rankings at start and refreshes them every 8 minutes, so the first visitor is not slow.
- If Open-Meteo is slow or down, the last good answer (up to 6 hours old) is shown.
- The website caches repeat reads, shows a progress bar and skeleton on every click.
- Railway free/trial can put the API to sleep; the first click after a quiet time then takes a few seconds. A paid plan, or a free uptime pinger (UptimeRobot) calling `https://YOUR-API/api/health` every 5 minutes, keeps it awake.
- Locally use `npm run preview` (not `npm run dev`) to feel the real speed.

## 7. Test checklist
- [ ] Railway `/api/health` returns JSON.
- [ ] Website opens, a city shows a risk percentage.
- [ ] **Sign in with Google** works, and a row appears in Supabase > Table Editor > `profiles`.
- [ ] Your Gmail has `role = admin` there; the Admin pages open.
- [ ] Register a normal account on the site, refresh, still signed in.
- [ ] Admin > add a shelter > it appears on the map.
- [ ] Redeploy Railway; the shelter is still there (volume works).
- [ ] About page > Real data services shows green ticks for Open-Meteo.
- [ ] Phone: open the site > "Add to Home screen".
- [ ] Alert cron works (replace both values):
  `curl -H "Authorization: Bearer CRON_SECRET" https://your-name.vercel.app/api/cron/evaluate`

---

## 8. Problems and fixes
| Problem | Fix |
|---|---|
| Website loads, no data / "failed to fetch" | `NEXT_PUBLIC_API_URL` wrong, or `CORS_ORIGINS` is not exactly the Vercel URL. Redeploy Vercel after changing `NEXT_PUBLIC_*`. |
| Google error `redirect_uri_mismatch` | Redirect URI must be exactly `https://<ref>.supabase.co/auth/v1/callback`. |
| After Google you land back on /login | Add the site URL to Supabase **Redirect URLs** (step 5.4). |
| No `profiles` row after login | Re-run `1_setup.sql` (it creates the signup trigger). |
| You are not admin | Run the SQL in step 1.3. |
| `permission denied for table ...` | Re-run `2_rls.sql`. |
| Accounts disappear after Railway redeploy | Volume missing, or `OPS_DB_PATH` is not `/data/ops.db`. |
| Cannot sign in as admin on the API | `ADMIN_EMAIL` / `ADMIN_PASSWORD` missing on Railway (re-applied at every start). |
| Image check "No image model found" | Expected on the light image; see the image-model section. |
| Railway build runs out of memory | You are on `Dockerfile.image`. Use the default `Dockerfile` or a bigger plan. |
| Notifications show `skipped` | E-mail / push variables missing on the server. |
| Supabase paused | Restore it in the dashboard. |

## 9. Security reminders
- `service_role` key and `CRON_SECRET`: server variables only.
- Production must have `DEMO_AUTH=0`, `DEMO_LOGINS=0`, `SEED_DEMO=0`.
- Never commit `.env` files.
- Change `ADMIN_PASSWORD` if it was ever shared.

## 10. Cost
Supabase free, Vercel Hobby free, Railway: small usage charge after the trial credit (light API about 200 MB RAM). Image model on Railway needs a paid plan.
