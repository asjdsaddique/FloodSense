<!--
  EDIT: before you push, search this file for "EDIT:" and fix those spots
  (repo name, release link, screenshots are already in docs/screenshots/).
-->

<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:0A2342,50:0284C7,100:0E7C8B&height=190&section=header&text=FloodSense&fontSize=62&fontColor=FFFFFF&animation=fadeIn&fontAlignY=36&desc=Flood%20Risk%20Prediction%20%C2%B7%20Early%20Warning%20%C2%B7%20Evacuation%20%C2%B7%20Urdu%20%2B%20English&descAlignY=58&descSize=17" width="100%" alt="FloodSense banner" />

<a href="https://github.com/AsjidSiddique/FloodSense">
  <img src="https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=600&size=21&duration=3000&pause=900&color=0284C7&center=true&vCenter=true&width=900&lines=Flood+risk+for+every+area+before+the+water+arrives;Officer-approved+warnings+in+Urdu+and+English;Live+rain%2C+river+and+IoT+sensors+on+one+map;Installable+app+that+works+offline" alt="Typing SVG" />
</a>

<br/>

<!-- EDIT: put your live website link here after deploying to Vercel -->
<a href="https://github.com/AsjidSiddique/FloodSense"><img src="https://img.shields.io/badge/Source-GitHub-181717?style=for-the-badge&logo=github&logoColor=white" alt="Source" /></a>
<a href="https://asjid-siddique-chi.vercel.app"><img src="https://img.shields.io/badge/Built%20by-Asjid%20Siddique-0284C7?style=for-the-badge&labelColor=0A2342" alt="Author" /></a>

<br/>

<img src="https://img.shields.io/badge/Next.js-14-000000?style=flat-square&logo=nextdotjs&logoColor=white" alt="Next.js" />
<img src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript" />
<img src="https://img.shields.io/badge/Tailwind-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" alt="Tailwind" />
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
<img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
<img src="https://img.shields.io/badge/scikit--learn-F7931E?style=flat-square&logo=scikitlearn&logoColor=white" alt="scikit-learn" />
<img src="https://img.shields.io/badge/PyTorch-EE4C2C?style=flat-square&logo=pytorch&logoColor=white" alt="PyTorch" />
<img src="https://img.shields.io/badge/Supabase-3ECF8E?style=flat-square&logo=supabase&logoColor=white" alt="Supabase" />
<img src="https://img.shields.io/badge/PWA-installable-5A0FC8?style=flat-square&logo=pwa&logoColor=white" alt="PWA" />
<br/>
<img src="https://img.shields.io/github/last-commit/AsjidSiddique/FloodSense?style=flat-square&color=0284C7" alt="Last commit" />
<img src="https://img.shields.io/github/repo-size/AsjidSiddique/FloodSense?style=flat-square&color=0284C7" alt="Repo size" />
<img src="https://img.shields.io/github/languages/top/AsjidSiddique/FloodSense?style=flat-square&color=0284C7" alt="Top language" />
<img src="https://img.shields.io/github/stars/AsjidSiddique/FloodSense?style=flat-square&color=0284C7" alt="Stars" />

</div>

---

## 📑 Table of contents

[About](#-about) · [At a glance](#-at-a-glance) · [Screenshots](#-screenshots) · [Features](#-features) · [Architecture](#-architecture) · [Real data sources](#-real-data-sources) · [Models](#-models) · [Tech stack](#-tech-stack) · [Getting started](#-getting-started) · [Configuration](#-configuration) · [Deploy](#-deploy) · [Project structure](#-project-structure) · [Testing](#-testing) · [Links](#-links) · [Author](#-author)

---

## 🧭 About

**FloodSense** is a flood warning and response platform for Pakistan. It predicts flood risk for every area, turns that into **officer-approved warnings in Urdu and English**, plans a personal **evacuation route**, lists **verified shelters**, and shows **live rain, river and sensor data** on one map. It works as an **installable phone app** and keeps working offline.

It was built for the Flood PBL project (Project-Based Learning) at NUST, with a web app, an API, two machine-learning models and an optional cloud database.

> **What it demonstrates:** a full-stack product (Next.js + FastAPI + Supabase), machine learning in production, real open data APIs, role-based security, bilingual UI (RTL Urdu), PWA/offline support and IoT ingestion.

---

## ⚡ At a glance

| | |
|---|---|
| **Type** | Web app + installable PWA + REST API |
| **Frontend** | Next.js 14 (App Router), TypeScript, Tailwind, Leaflet |
| **Backend** | FastAPI (Python 3.11), SQLite for operations data |
| **ML** | Ridge risk model (20 factors) + CLIP flood-image model |
| **Database (optional)** | Supabase PostgreSQL + PostGIS, Row Level Security, 125 SQL tests |
| **Languages** | English and Urdu (right-to-left) |
| **Roles** | citizen · volunteer · officer · analyst · admin |
| **Hosting** | Vercel (website) · Railway (API) · Supabase (database) |

---

## 📸 Screenshots

<div align="center">

| Dashboard | Risk predictor |
|:-:|:-:|
| <img src="docs/screenshots/dashboard.png" width="420" alt="Dashboard" /> | <img src="docs/screenshots/predict.png" width="420" alt="Risk predictor" /> |

| Trusted shelters | Urdu (right-to-left) | Phone |
|:-:|:-:|:-:|
| <img src="docs/screenshots/shelters.png" width="300" alt="Shelters" /> | <img src="docs/screenshots/urdu.png" width="300" alt="Urdu" /> | <img src="docs/screenshots/mobile.png" width="150" alt="Mobile" /> |

<sub>Map tiles load from OpenStreetMap when online.</sub>

</div>

---

## ✨ Features

**For everyone (no account needed)**
- **Dashboard** with a risk map and a ranking of 14 pilot cities
- **Risk predictor**: 20 factor sliders, live gauge, top drivers and fixes, what-if scenarios, city comparison
- **Live map**: risk, shelters, IoT sensors and free automatic weather in one view
- **Shelters** with live capacity, facilities and QR check-in
- **Flood digital twin** and **evacuation planner** with time-to-impact
- **Image check**: upload a flood photo, the CNN/CLIP model says flood / not flood
- **Search any place**, install on the phone, works offline with emergency numbers

**With an account**
- Saved predictions, **saved city** that opens every time, watchlist and alert rules
- **Device notifications** when your city's risk rises to High or Severe
- Editable profile (name, phone, language, city), in-app inbox

**For the response team**
- **Officer approval gate**: the agent drafts a bilingual warning, an officer approves, edits or rejects it
- Citizen reports verified / uncertain / rejected, Home-Watch patrols, shelter updates
- **IoT sensors** (ESP32 or any device) send readings with a hashed device key
- Admin: users and roles, cities, shelters, sensors, broadcasts, audit log, settings

**Quality**
- Instant page changes (progress bar, skeleton, request cache), offline banner
- Security headers, login throttling, hashed passwords and device keys, consent screen

---

## 🏗️ Architecture

```mermaid
flowchart LR
    U([User / phone]) --> W[Next.js website<br/>Vercel]
    W --> A[FastAPI<br/>Railway]
    W --> S[(Supabase<br/>Google login · tables)]
    A --> M[Risk model + image model]
    A --> O[(Operations DB<br/>accounts · shelters · alerts · sensors)]
    A --> X[Open-Meteo<br/>rain · river · geocoding]
    D[IoT sensors] -->|X-Device-Key| A
    A --> N[E-mail · push alerts]
```

---

## 🌦️ Real data sources

| Service | Used for | Key needed |
|---|---|---|
| Open-Meteo Weather | live rain, temperature, 7-day outlook | none |
| Open-Meteo Flood (GloFAS) | river discharge and rise | none |
| Open-Meteo Geocoding | search any place | none |
| OpenStreetMap | map tiles | none |
| Supabase | optional backup, login, tables | URL + keys |
| Resend or SMTP | e-mail alerts | optional |
| Firebase or OneSignal | phone push | optional |
| Anthropic Claude | optional warning-text drafting | optional |

The **About** page in the app shows which of these are on right now (`/api/sources`).

---

## 🤖 Models

| Model | Type | Input | Output |
|---|---|---|---|
| **Risk model** | scikit-learn Pipeline (scaler + one-hot + Ridge) | 20 factor scores + monsoon level | flood probability, level, top drivers |
| **Image model** | CLIP + probe (preferred) or your own CNN | a photo | flood / not flood + confidence |

- `backend/models/risk_model.pkl` is included. It needs **scikit-learn 1.6.1** (pinned).
- The image model (`flood_model.pkl`, about 170 MB) is **not** in Git. Put it in `backend/models/` or set `FLOOD_MODEL_URL`. Your own CNN can go in as `flood_image_model.pkl`.
- Training notebook: `notebooks/Flood_Image.ipynb`.

---

## 🧰 Tech stack

<div align="center">

<img src="https://skillicons.dev/icons?i=nextjs,ts,tailwind,python,fastapi,sklearn,pytorch,supabase,postgres,vercel,docker,git&theme=dark" alt="Tech stack icons" />

</div>

| Layer | Technology |
|---|---|
| Website | Next.js 14, React, TypeScript, Tailwind CSS, Leaflet, Recharts |
| API | FastAPI, Uvicorn, scikit-learn, PyTorch / CLIP (optional) |
| Data | SQLite (operations), Supabase PostgreSQL + PostGIS (optional) |
| Auth | own accounts (PBKDF2, tokens) + optional Google login via Supabase |
| Offline | service worker, request cache, PWA manifest |
| Tests | Playwright (13 browser checks), Python API tests, 125 SQL tests |

---

## 🚀 Getting started

### Prerequisites
- **Python 3.11+** and **Node.js 18+**

### One-click start
- Windows: double-click `start-windows.bat`
- macOS / Linux: `bash start-mac-linux.sh`

### Or by hand (two terminals)

```bash
# 1. API
cd backend
pip install -r requirements.txt
cp .env.example .env          # Windows: copy .env.example .env
python -m uvicorn main:app --reload --port 8000

# 2. Website
cd frontend
cp .env.example .env.local    # Windows: copy .env.example .env.local
npm install
npm run preview               # build + start, the fast version
# npm run dev                 # development mode (slower, compiles each page on first visit)
```

Open **http://localhost:3000**. The API health check is at `http://localhost:8000/api/health`.

**Demo accounts** (local only, password `Flood@123`) are listed on the sign-in page while `DEMO_LOGINS=1`.

---

## ⚙️ Configuration

Everything is set with `.env` files. Real environment variables always win over the file.

| File | Copy from | Main settings |
|---|---|---|
| `backend/.env` | `backend/.env.example` | `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `CORS_ORIGINS`, `OPS_DB_PATH`, `SUPABASE_*`, e-mail and push keys |
| `frontend/.env.local` | `frontend/.env.example` | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_SUPABASE_*`, `CRON_SECRET` |

**Production must have** `DEMO_AUTH=0`, `DEMO_LOGINS=0`, `SEED_DEMO=0`. Never commit `.env` files.

---

## 🌐 Deploy

Full step-by-step guide for **Supabase + Railway + Vercel**: **[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)**

Short version:
1. **Supabase**: run `supabase/1_setup.sql`, then `2_rls.sql`, then `3_seed.sql`.
2. **Railway**: root directory `backend`, add a volume at `/data`, set the variables.
3. **Vercel**: root directory `frontend`, set `NEXT_PUBLIC_API_URL` to the Railway URL.
4. Put the Vercel URL into `CORS_ORIGINS` on Railway.

Database details and the security matrix: [`docs/DATABASE.md`](docs/DATABASE.md).

---

## 🗂️ Project structure

```text
FloodSense/
├── backend/
│   ├── main.py             # API: models, live data, image check
│   ├── accounts.py         # sign-up, login, cities, profile
│   ├── ops.py              # roles, alerts, shelters, reports, admin
│   ├── iot.py              # sensor ingest (hashed device keys)
│   ├── twin.py             # digital twin, evacuation planner
│   ├── agents.py           # warning-draft agent + approval gate
│   ├── models/             # risk_model.pkl (+ your image model)
│   ├── data/               # model reports and metrics
│   ├── tools/              # DEM maker, ESP32 / Python sensor examples
│   └── tests/              # API tests
├── frontend/
│   ├── app/                # pages and API routes
│   ├── components/         # UI pieces (map, gauge, shell)
│   ├── lib/                # cache, i18n (Urdu), auth, helpers
│   ├── public/             # PWA manifest, service worker, icons
│   └── e2e/                # Playwright browser test
├── supabase/               # 1_setup.sql · 2_rls.sql · 3_seed.sql · tests/
├── notebooks/              # image-model training notebook
├── docs/                   # DEPLOYMENT.md, DATABASE.md, screenshots/
└── .github/workflows/      # optional hourly alert check + keep-alive
```

---

## 🧪 Testing

```bash
# API tests
cd backend && python tests/accounts_test.py

# Browser test (13 checks): start the API and `npm run preview`, then
cd frontend && npm i -D playwright && node e2e/e2e.js

# Database: 125 SQL checks on a local PostgreSQL 16 + PostGIS
createdb floodsense_test && bash supabase/tests/run_tests.sh floodsense_test
```

| # | Area | Checked |
|---|---|---|
| 1 | Guest browsing | dashboard and live map open without login |
| 2 | Accounts | register, saved city survives reload, phone saved |
| 3 | Consent and Urdu | consent dialog, translated pages |
| 4 | Admin and IoT | device key shown once, new sensor listed |
| 5 | Mobile | bottom tab bar visible |
| 6 | Security (SQL) | Row Level Security, role limits, approval gate |

---

## 🔗 Links

| | |
|---|---|
| **💻 Source code** | [github.com/AsjidSiddique/FloodSense](https://github.com/AsjidSiddique/FloodSense) |
| **🧑‍💻 Portfolio** | [asjid-siddique-chi.vercel.app](https://asjid-siddique-chi.vercel.app) |
| **💼 LinkedIn** | [linkedin.com/in/asjidsiddique469](https://www.linkedin.com/in/asjidsiddique469/) |
| **🐙 GitHub profile** | [github.com/AsjidSiddique](https://github.com/AsjidSiddique) |

### 🚀 More projects

| Project | What it is | Source |
|---|---|---|
| **Viro.pk** | Live e-commerce platform and PWA | [GitHub](https://github.com/AsjidSiddique/VIRO) |
| **PCBDefect-X** | Deep-learning PCB defect detection | [GitHub](https://github.com/AsjidSiddique/PCBDefect-X) |
| **FraudShield** | Explainable fraud detection | [GitHub](https://github.com/AsjidSiddique/Fraudshield) |
| **TaskFlow** | Java / JavaFX task manager | [GitHub](https://github.com/AsjidSiddique/TaskFlow) |

---

## 👨‍💻 Author

<div align="center">

**Asjid Siddique** — Software Engineering student @ NUST · Full-stack developer · Building toward AI/ML research

<a href="https://asjid-siddique-chi.vercel.app"><img src="https://img.shields.io/badge/Portfolio-0A2342?style=for-the-badge&logo=vercel&logoColor=13A8B8" alt="Portfolio" /></a>
<a href="https://github.com/AsjidSiddique"><img src="https://img.shields.io/badge/GitHub-181717?style=for-the-badge&logo=github&logoColor=white" alt="GitHub" /></a>
<a href="https://www.linkedin.com/in/asjidsiddique469/"><img src="https://img.shields.io/badge/LinkedIn-0A66C2?style=for-the-badge&logo=linkedin&logoColor=white" alt="LinkedIn" /></a>

<br/><br/>

⭐ If this project helped you, consider giving the repo a star.

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:0E7C8B,50:0284C7,100:0A2342&height=110&section=footer" width="100%" alt="footer" />

</div>
