# tbd-cot-service

CFTC Commitments of Traders ingestion, positioning, sentiment and COT scores for TradedByDesign.
Extracted from the monolith's `app/services/cot_service.py` plus the COT slices of `currency.py`, `admin.py`
and `scheduler_service.py`. File and function names follow the monolith so every piece is traceable.

**Owns:** table `cot_data` (nothing else reads or writes it).
**Publishes:** `cot.positioning.updated` ([schema](contracts/events/cot.positioning.updated.v1.schema.json)), Kafka via Dapr, partition key = currency.
**Consumes:** nothing. **Calls:** `www.cftc.gov` only.

## Layout (monolith naming kept)
```
app/
  main.py                       FastAPI entrypoint (monolith: backend/main.py)
  core/{config,database,auth}.py   service-specific settings / SQLAlchemy / Keycloak JWT (+ logging_config.py)
  models/currency.py            COTData API schema      models/cot_data.py   table definition
  services/cot_service.py       the monolith's COT functions       services/event_service.py   event contract + Dapr publisher
  api/routes/currency.py        /currency/cot-positioning, /currency/cot-scores/{currency}
  api/routes/admin.py           /admin/update-cot
  scheduler/cot_job.py          run_cot_update + CronJob entrypoint (monolith: scheduler_service.py)
migrations/                     Alembic (the schema is owned here, not by a dashboard)
contracts/events/               versioned event schemas
tests/                          142 tests; fixtures are trimmed REAL CFTC files
```
Deployment manifests are **not** in this repo: they live in `tbd-platform-infrastructure/apps/cot-service`.
CI builds the image and writes its digest there; Argo CD deploys it.

## Monolith → service mapping
| Monolith | Here | Change |
|---|---|---|
| `cot_service.calculate_cot_score` | `services/cot_service.py` | identical (oracle-tested against a copy of the original) |
| `cot_service.calculate_gold_cot_score` | same | identical output, shares one implementation |
| `cot_service.download_cftc_zip(url)` | same, `(url, client, …)` | host allowlist, size cap, 404 → `None` instead of 3 failed retries |
| `cot_service.read_cftc_file_from_zip` | same, returns `RawReport` | streams the CSV, keeps only tracked contracts |
| `cot_service.fetch_cot_data()` | same, `(sessions, downloader, …)` | SQLAlchemy instead of Supabase; no rescoring |
| `scheduler_service.run_cot_update` | `scheduler/cot_job.run_cot_update` | ingests + announces; **rescoring moves to tbd-scoring-service** (reacts to the event) |
| `currency.get_cot_positioning`, `get_cot_score` | `api/routes/currency.py` | same paths and response shapes |
| `admin.trigger_cot_update` | `api/routes/admin.py` | admin JWT instead of `x-admin-key`; returns 202 |
| `models/currency.COTData` | `models/currency.py` | table model split into `models/cot_data.py` |
| `core/auth.get_current_user / require_not_free / require_admin` | `core/auth.py` | same names, local JWKS verification |

## Differences from the monolith (read these)
1. **USD bug fixed.** The monolith finds USD with `str.contains("DOLLAR")`, but the contract is named `USD INDEX - ICE FUTURES U.S.`, so it
   stores whichever *other* dollar contract comes first. On your `FinFutYY.txt` (2026-08-04) that is the Canadian dollar:
   stored as USD `net = -101,748`, real USD index `net = +3,849`. The USD COT score feeds USD, every USD pair and gold.
   Tests pin this (`test_real_usd_uses_the_usd_index_not_a_dollar_lookalike`). **Fix the monolith too:**
   `latest_fin_df[latest_fin_df[name_col] == USD_CONTRACT_NAME]`.
2. **pandas replaced by the stdlib `csv`** (smaller image, smaller CVE surface). Parity is tested against the monolith's pandas results on
   real CFTC data (`tests/fixtures/golden_monolith.json`, regenerate with `scripts/generate_golden.py`). If you prefer to keep pandas
   during extraction, it is a contained change inside `read_cftc_file_from_zip`.
3. Events are emitted only for new or revised rows; `fetched_at` still advances on every run (“last checked”). Delivery is at-least-once:
   a row stays `published_at IS NULL` until the broker accepts it, and the next run retries. Consumers dedupe on `event_id`.
4. CFTC schema drift (missing column) fails loudly; contracts missing from the latest report make the job exit non-zero.
5. First report of a new year borrows last week's numbers from last year's file (the monolith reported `net_change = 0`).
6. `/currency/cot-scores/XAU` works (the monolith always answered 400). `/cot-positioning` is a windowed SQL query, not a full-table read.

## Configuration (all via environment; ConfigMap/Secret are in the infra repo)
| Variable | Source | Default | Purpose |
|---|---|---|---|
| `DATABASE_URL` | **Secret** `cot-service-db` | required | `postgresql://…` (async driver added automatically) |
| `APP_ENV` | ConfigMap | `development` | anything else forces auth on |
| `AUTH_ENABLED`, `OIDC_ISSUER`, `OIDC_JWKS_URL`, `OIDC_AUDIENCE` | ConfigMap | on / – | Keycloak JWT verification; the pod **refuses to start** if auth is off or unconfigured outside development |
| `EVENTS_BACKEND` | ConfigMap | `dapr` | `dapr` or `log` (local) |
| `PUBSUB_NAME`, `TOPIC_COT_POSITIONING_UPDATED` | ConfigMap | `kafka-pubsub`, `cot.positioning.updated` | Dapr component and topic |
| `DAPR_HTTP_PORT`, `DAPR_HOST` | injected by Dapr | `3500`, `127.0.0.1` | sidecar address |
| `CFTC_LEGACY_URL`, `CFTC_TFF_URL`, `CFTC_*` limits | ConfigMap | CFTC defaults | source URLs (host must end in `cftc.gov`), size caps, timeouts |
| `LOG_LEVEL` | ConfigMap | `INFO` | JSON logs to stdout |

Removed vs the monolith: `SUPABASE_*`, `SECRET_KEY` (the `x-admin-key` backdoor), and every key this service doesn't use.

## Run locally
```bash
docker compose up --build            # postgres + migrations + API on :8000 (auth off, events logged)
docker compose run --rm cot-job      # one ingestion run against the real CFTC site
pip install --require-hashes -r requirements-dev.txt && pytest -q          # unit tests
TEST_DATABASE_URL=postgresql://cot:cot@localhost:5432/cot pytest -q        # + real-PostgreSQL integration
```

## What the platform must provide
Secret `cot-service-db` (key `DATABASE_URL`, role owning database `cot`) · Dapr component `kafka-pubsub` in namespace `tbd` ·
Kafka topic `cot.positioning.updated` · egress to `www.cftc.gov:443` · Keycloak realm reachable from the pod.

## CI/CD (`.github/workflows/ci.yml`)
test (ruff, pytest + PostgreSQL 16 service) → security (Gitleaks, Semgrep, Trivy fs) → build (scan **before** push, SBOM, push, cosign keyless
signature) → gitops (`kustomize edit set image` in `tbd-platform-infrastructure`, Argo CD syncs). Actions are pinned to commit SHAs
(Dependabot keeps them current). Repository secrets: `GITOPS_REPO_TOKEN` (fine-grained PAT, contents:write on the infra repo only);
optional `DEFECTDOJO_URL`/`DEFECTDOJO_TOKEN` (DefectDojo must be reachable from GitHub-hosted runners, otherwise use a self-hosted runner).

## Verified vs not verified
Verified in development: 142 tests incl. migration up/down and the full flow on PostgreSQL 16; Python lint (ruff incl. bandit rules); the infra
manifests build with kustomize 5.4.3 and pass kubeconform against Kubernetes 1.30; the CI digest-pin step against a copy of the overlay.
**Not run yet:** the Docker build, the workflow on GitHub, publishing through a real Dapr sidecar, and the CronJob inside the cluster.
