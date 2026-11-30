# Database design

PostgreSQL on Supabase. Everything is in the `public` schema; users live in Supabase's `auth.users`.
**Security is enforced in the database** (Row Level Security + column grants), not only in the web app.

## Entity relationship diagram
```mermaid
erDiagram
  auth_users ||--|| profiles : "1 profile per user"
  profiles ||--o{ predictions : makes
  profiles ||--o{ watchlist : follows
  profiles ||--o{ alert_rules : owns
  profiles ||--o{ notifications : receives
  profiles ||--o{ push_subscriptions : has
  profiles ||--o{ image_checks : runs
  cities ||--o{ city_snapshots : "factor history"
  cities ||--o{ watchlist : ""
  cities ||--o{ alert_rules : ""
  cities ||--o{ predictions : ""
  city_snapshots ||--o{ alert_events : "can trigger"
  alert_events ||--o{ notifications : "fan-out"
  alert_rules ||--o{ notifications : "caused by"
  model_versions ||--o{ city_snapshots : "scored with"
  factors }o--|| city_snapshots : "20 keys inside jsonb"
```

## Tables
| Table | Purpose | Key columns |
|---|---|---|
| `profiles` | One row per user, created automatically on first login | `role` (user / analyst / admin), `is_active`, `email_alerts`, `push_alerts`, `in_app_alerts`, `preferred_city_id`, `last_seen_at` |
| `cities` | Areas on the map | `id` (slug), `name`, `province`, `lat`, `lon`, `is_active` |
| `factors` | The 20 model inputs (label, group, hint) | `key`, `group_name`, `sort_order` |
| `model_versions` | Model registry; the active tabular model holds its linear coefficients so SQL can score risk | `kind`, `version`, `coefficients`, `metrics`, `is_active` |
| `city_snapshots` | History of factor values and computed risk per city (admin edits, cron, imports) | `factors` jsonb, `probability`, `risk_level`, `source`, `note` |
| `predictions` | A user's saved predictions | `user_id`, `city_id`, `factors`, `probability`, `risk_level`, `high_risk` |
| `watchlist` | Cities a user follows | PK (`user_id`, `city_id`) |
| `alert_rules` | "Tell me when city X reaches Y%" | `min_probability`, `channels[]`, `cooldown_hours`, `last_triggered_at` |
| `alert_events` | One row per alert (automatic or broadcast) | `kind`, `title`, `message`, `audience` |
| `notifications` | One row per user and channel: delivery record and in-app inbox | `channel`, `status` (queued / sent / failed / skipped), `read_at`, `error` |
| `push_subscriptions` | Push identities (OneSignal external id or FCM token) | `provider`, `external_id` |
| `image_checks` | Result of each image check (not the image) | `verdict`, `p_flood`, `model` |
| `audit_logs` | Who changed what (written by triggers and admin functions) | `actor_email`, `action`, `entity`, `details` |
| `app_settings` | Admin-editable switches | `key`, `value` |
| `bootstrap_admins` | E-mails that become admin on first login | `email` |
| `shared_reports` | Public read-only report links (created and read only through `create_shared_report` / `get_shared_report`; expire after 30 days by default) | `token`, `payload`, `views`, `expires_at` |

## Roles
| Role | Can do |
|---|---|
| **guest** (not signed in) | Read cities, factors, models and snapshots. Nothing else. |
| **user** | Own profile (name, preferences), predictions, watchlist, alert rules, notifications, image checks. |
| **analyst** | Everything a user can, plus read all analytics and users' predictions, and edit city data / save snapshots. |
| **admin** | Everything: users and roles, broadcasts, settings, audit log, delete cities. |
| **service_role** (server key) | Bypasses RLS. Used only by the Next.js API routes (send e-mail/push, cron). Never in the browser. |

## Security rules worth knowing
* `profiles.role`, `is_active` and `email` **cannot be updated from the client**; users may only update the listed preference columns. Roles change only through `admin_set_role()` (admin only, audited, cannot remove the last admin or yourself).
* `notifications`: users may only set `read_at`. Inserts happen through database functions or the service key.
* Alerts are created **in the database** (`save_city_snapshot` calls `enqueue_threshold_alerts`), so rules cannot be bypassed from the web app.
* Audit triggers cover `cities`, `factors`, `model_versions`, `app_settings`, `alert_events`; role and status changes are logged by their functions.

## How alerts flow
1. Admin/analyst saves a city (or the cron job creates a rain-adjusted snapshot) -> `save_city_snapshot()`.
2. The database scores the risk with `predict_risk()` (the exported Ridge coefficients) and stores a snapshot.
3. `enqueue_threshold_alerts()` finds active rules for that city with `min_probability <= risk` and outside their cooldown, creates one `alert_event`, and queues one `notification` per user and channel (respecting each user's switches).
4. `/api/notify/dispatch` (called by the cron job, the admin button, or right after a broadcast) sends queued rows: **Resend** for e-mail, **OneSignal** for push, in-app rows are simply marked sent.
5. Failures are retried up to 3 times and shown to admins under Alerts and broadcast.

## Verified
`tests/01_security_tests.sql` was run on PostgreSQL 16 with a Supabase stub: 60+ checks covering roles, RLS, column locks, last-admin protection, alert fan-out with cooldown, broadcasts to all / city followers, disabled users, snapshot validation and storage folder rules. It does not replace testing on your real project.
