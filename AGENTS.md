# Pongdang

- Production has used a real-data static archive since 2026-11-02. Read
  `docs/archive-recovery.md` before operating the server. Ordinary Git pushes
  must preserve archive mode; only an explicit service-resumption request
  authorizes `sudo /usr/local/sbin/pongdang-mode resume`. The archived DB volume
  was intentionally removed after backup. Code in Git is not the private backup
  or the environment/SSO configuration required to rebuild a new host.

- Pongdang is the independent competition project. Multtara is archived legacy:
  never import its modules, require its repository, connect to its database,
  attach its Docker networks or reuse its credentials in this application.
- The standalone Compose stack is frontend, backend and PostgreSQL 18. Both
  container names and their project prefix are explicit: production uses
  `pongdang-frontend`, `pongdang-backend`, `pongdang-db`, `pongdang-collector`
  plus the one-shot `pongdang-initialize`, without numeric suffixes.
  Use `COMPOSE_PROJECT_NAME` interpolation so isolated CI projects do not collide.
  Keep the existing `postgres_data` volume and service DNS names unchanged.
  `pongdang_data` is the real collection schema. The user retired synthetic
  examples; `app.schema --remove-demo` removes only `pongdang_demo`. Keep real
  collection migrations additive and explicit via `app.schema`.
- `/api/data` reads real Pongdang collection records only. Retired `/api/demo`
  and `/api/collector` return 404. Never substitute synthetic data for missing reads.
  The user-requested `POST /api/data/livecams/preview` is a bounded on-demand
  Windy lookup for the `#livecam` list (`#livecam-test` remains an alias).
  On entry, the water catalog combines only the first 25-camera page of each
  beach/coast/port/lake/river category, with no further provider pagination.
  Filters, reshuffling and 25-row UI pages share the ten-minute cache. The
  catalog uses a bounded uint32 shuffle_seed and provider camera identity for
  stable random ordering across cache refreshes, without current-location or
  collected-place matching and without DB reads. Explicit spot_id lookup and the
  read-only places endpoint remain compatible. It returns normalized real provider data with a temporary
  cache and performs no DB writes or seeding.
- `app.ingestion` owns normalized evidence and atomic idempotent storage.
  `models.SourceBatch` is the live adapter contract; `worker` runs separately
  from FastAPI, with per-job DB locks, persisted due times, backoff and heartbeat.
  Approved official HTTPS endpoints and server-only credentials are required.
  New provider revisions preserve prior evidence as `superseded`; missing values
  and unknown provider issue times remain explicit. Never expose raw responses,
  arbitrary SQL, import endpoints or authenticated upstream URLs.
- Provider record IDs, timezones, fetch/observation/expiry times, units and missing
  values must be preserved. Conflicting evidence must not overwrite a batch;
  failed fetches must not create success records or extend existing validity.
- Synthetic examples and their generation modules are retired at the user's
  request. Never seed on startup or HTTP requests. Scores and safety must remain
  unknown unless separately implemented and validated; collection is not scoring.
- Keep the UI plain and table-first, with data browsing and data information.
  All routes use real `/api/data`, all allowed columns, and bounded 100-row pages.
  Old demo/collector URL selections normalize to the real collection view.
- Frontend: React + Vite + TypeScript, Node.js 24. Backend: Python 3.14 + FastAPI.
  Commit dependency lockfiles with dependency changes.
- Only `main` (production) and `dev` (development) are active branches. All agents implement and run local apps on the actual `dev` checkout. Fetch the latest `origin/main` before changing code and integrate it into `dev` without overwriting local work. CI validates both branches; production publishing/deployment remains restricted to reviewed `main` history. Tool/feature branches are retired. Preserve their unique commits and dirty/untracked/ignored files before cleanup; archived worktrees must not run local services. Never force-push or discard uncommitted work.
  The server timer dispatches missing CI only for latest main commits; the deployment watcher also remains main-only. Installed host copies are updated separately.
- Never commit secrets or `.env` files. Keep production DB/API ports private.
  The old db.bonifacio.work:15432 gateway still belongs to the legacy DB and is
  not managed by Pongdang. Changing that gateway requires a separate decision.
- Production URL is `/pongdang/`; preserve Vite base and FastAPI root path.
  Keep the existing Bonifacio SSO gate and `access-pongdang` grant independent
  of legacy Multtara. No new user/account system is introduced by this separation.
- Keep the original repository in its current iCloud location. Do not move it or
  alter iCloud settings. Avoid whole-tree copies and all-worktree audits for routine edits.
- Local verification follows `docs/ci.md`: changed-file lint, short unit/related
  tests and incremental typecheck when needed; use `ops/verify_local.py` with explicit
  files. Check affected UI only. Do not default to full local build/backend/browser/
  Docker suites or rerun passing checks without a relevant change or failure.
  Database tests must use an explicitly disposable `pongdang_test`, never production.
  GitHub Actions validates the main/dev execution contract and builds the backend and frontend Docker images in
  parallel; it does not run lint, unit, backend, browser, database or Compose runtime
  checks and it never opens an inbound deployment connection. Pull requests build
  without deploying. For main, the host watcher requires the latest exact SHA's newest
  completed `ci.yml` run and both image jobs to succeed before it requests deployment.
  The frontend image's TypeScript check and Vite bundle are part of that image build,
  not a separate test job. The local production gate rechecks latest main, serializes
  deployments, verifies health/readiness and restores the previous application images
  on failure. A failed gate attempt is not retried automatically for the same run attempt.
- `ops/` contains installation templates; application deployment does not self-update
  the CI watcher, deploy watcher, local wrapper or deployment gate. Install reviewed
  host files separately.
- `backend/app/data_catalog.json` is the table/column/query allowlist. Existing
  table identifiers and optional provider-specific columns are retained for demo
  history, not as dependencies on a legacy service or a safety scoring engine.
- SQL reads remain bounded and read-only. Do not expose credentials, user/session
  tables, unfiltered provider payloads or arbitrary SQL. A stale heartbeat is not
  a running collector, and missing/unknown data never implies safe conditions.
