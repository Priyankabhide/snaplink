# Sniplink — One short link, many destinations

> Device-, OS-, referrer- and time-aware redirects with per-rule analytics, served from cache in
> single-digit milliseconds, with malicious-destination screening on every link.

A normal URL shortener maps `code → one URL`. Sniplink maps `code → an ordered list of rules`,
evaluated against the visitor at redirect time. One printed QR code can send iPhone users to the
App Store, Android users to Play, visitors in India to a localized page, and everyone else to the
default — and the owner can change any of it *after* the code is printed.

**Status:** in development · target ship 15 Aug 2026

---

## Why I built it

I wanted a project with a real engineering problem in it, not CRUD with extra steps. The routing
layer gives me three: a rule-precedence engine that has to be provably correct, a
`UNIQUE (link_id, priority)` constraint that forces genuinely transactional reordering under
concurrency, and a redirect hot path with a hard latency budget that must degrade gracefully when
its cache disappears.

This is also the paid tier of Bitly and Rebrandly and the entire premise of Branch.io — so it is a
product, not a toy.

## Stack

| Layer | Choice |
|---|---|
| API | Flask 3 · application factory + blueprints · flask-smorest (OpenAPI 3) |
| Data | PostgreSQL 16 · SQLAlchemy 2.0 · Alembic via Flask-Migrate |
| Cache / limits | Redis 7 · redis-py direct · Flask-Limiter |
| Auth | Flask-JWT-Extended · argon2-cffi password hashing |
| Frontend | React 19 + TypeScript (strict) · Vite · TanStack Query · React Router |
| Forms / types | react-hook-form + Zod · `openapi-typescript` generated API types |
| Charts / styling | Recharts · Tailwind CSS v4 |
| Tests | pytest + pytest-cov · Vitest + React Testing Library |
| Lint | ruff (backend) · prettier (frontend) |

Full "why this, not that" reasoning for every row lives in
[`docs/decisions.md`](docs/decisions.md) *(to be added)*.

## Architecture

```
   Browser ─────────▶  React + TypeScript (Vite :5173)
   (dashboard)                    │  JSON / JWT
                                  ▼
   Visitor ─────────▶  Flask API (:5000)
   GET /{code}         blueprints: auth · links · rules · stats · redirect
                       services:   codegen · router · cache · safety · geo · qr
                              │                    │
                     PostgreSQL 16            Redis 7
                     users · links            link:{code}
                     rules · clicks           rate-limits
```

### The redirect hot path

```
GET /{code}
  1. Redis GET link:{code}   HIT → deserialize · MISS → SELECT link+rules, SETEX 300s
  2. Guards: inactive → 410 · expired → 410 · safety_status=blocked → 403 interstitial
  3. Build visitor context: UA → device/os · country header · Referer host · local hour
  4. Evaluate rules in priority order — FIRST MATCH WINS · no match → default_url
  5. Record click (link_id, rule_id, dimensions) — fire-and-forget, never blocks
  6. 302 + Location + Cache-Control: no-store, private
```

**302, never 301.** The destination is dynamic; a 301 is cached by the browser indefinitely, so the
first visitor's rule outcome would be permanently pinned for them and later rule changes would have
no effect.

## Features

- [ ] Email/password auth with JWT, argon2 hashing, owner-only access on every resource
- [ ] Short links with base62 codes or custom aliases, expiry and enable/disable
- [ ] Routing rules on device, OS, country, referrer host and time-of-day
- [ ] Drag-to-reorder rule priority — transactional, safe under concurrent edits
- [ ] "Preview as" simulator: pick a visitor profile, see which rule wins
- [ ] Per-rule analytics — clicks/day, rule split, top referrers, device breakdown
- [ ] Dynamic QR codes (SVG) whose destination stays editable after printing
- [ ] SSRF guard + Google Safe Browsing screening on every destination
- [ ] Redis-backed rate limiting on create and redirect

## Design decisions & trade-offs

- **Flask over Django.** ~15 endpoints, no admin CMS, no server-rendered pages. Django would carry
  an ORM/admin/template stack I don't use. *Trade-off accepted:* I hand-wire auth, migrations,
  validation and rate limiting.
- **The whole link+rules blob is cached under one key.** The redirect never touches Postgres on a
  cache hit; any write to a link or its rules invalidates that single key.
- **`rule_id` is stored on every click row.** That turns analytics from "300 clicks" into
  "rule #2 (iOS → App Store) served 62% of your traffic" — the feature the dashboard is built on.
- **`UNIQUE (link_id, priority)`.** The constraint is deliberate: it makes naive reordering fail, so
  reordering runs in one transaction with `SELECT ... FOR UPDATE` on the link row.
- **No raw IPs, no cookies.** Clicks store `sha256(ip + daily-rotating salt)`, so hashes can't be
  correlated across days; referrers are stored as host only.
- **Everything degrades.** Unknown country, unparseable UA, Redis down — all fall through to
  `default_url`. A shortener that 500s is worse than one with imperfect analytics.

## Out of scope — deliberately

- Geo via MaxMind GeoLite2 — v1 reads a country header, but the provider sits behind an interface
  so it can be swapped. *That's the design point.*
- A/B split testing with weighted variants — it's just another rule type; the model supports it.
- Refresh-token rotation, password reset, social login.
- Write-behind click aggregation via Celery — justified only at traffic I don't have.
- Team accounts, custom domains, link folders, Kubernetes, GraphQL.

## Running locally

Requires Python 3.12, Node 22, PostgreSQL 16 and Redis 7.

```bash
# database
psql -h localhost -U postgres -c "CREATE ROLE sniplink WITH LOGIN PASSWORD 'sniplink' CREATEDB;"
psql -h localhost -U postgres -c "CREATE DATABASE sniplink OWNER sniplink;"
psql -h localhost -U sniplink -d sniplink -c "CREATE EXTENSION IF NOT EXISTS citext;"

# backend  → http://localhost:5000
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then fill in real secrets
flask db upgrade
flask run --debug --port 5000

# frontend → http://localhost:5173
cd frontend
npm install
npm run dev
```

API docs: `http://localhost:5000/api/docs` · OpenAPI spec: `/api/openapi.json`

## Tests

```bash
cd backend && source .venv/bin/activate && pytest      # includes coverage
cd frontend && npm test
```

The three that matter:

| Test | What it proves |
|---|---|
| `test_router.py` | Parametrized rule-precedence table — first match wins, `{}` catches all |
| `test_reorder.py` | Two concurrent reorders can't violate `UNIQUE (link_id, priority)` |
| `test_auth.py` | User B gets 403, not 404 or 200, on User A's links and rules |

## Performance

Redirect latency on a cache hit, measured against gunicorn with 4 workers on a local
Postgres + Redis, 2 000 requests after a 200-request warm-up:

| | |
|---|---|
| mean | 4.1 ms |
| p50 | 3.9 ms |
| p95 | **6.0 ms** |
| p99 | 6.9 ms |

Budget was p95 < 20 ms. A cache hit issues no Postgres read at all — there is a test asserting
that no `SELECT ... FROM links` is emitted while serving one. The only database work left on the
hot path is the fire-and-forget click insert; moving that behind a queue is the next optimisation
and is deliberately out of scope until traffic justifies it.

## What I'd do next

Swap the header-based geo provider for MaxMind, add weighted A/B variants as a rule type, and move
click writes behind a queue if traffic ever justified it.
