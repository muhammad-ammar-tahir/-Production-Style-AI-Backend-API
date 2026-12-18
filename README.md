# Orbit Docs AI API — Module 8

**PSEB AI Engineering Bootcamp · Production-Style AI Backend API**  
**Student:** Muhammad Ammar Tahir  
**TRN-ID:** TRN-2026-003614

A versioned FastAPI backend for searching company documents, asking grounded questions, storing question history, and generating asynchronous reports. Built by completing and hardening the supplied Module 8 Orbit Docs starter. All original instructor tests are preserved byte-for-byte; additional tests are in a separate file.

## 1. Quick start (Python 3.12)

Download/extract the submission, open a terminal in the `module8_project` folder (the folder containing this README), then run:

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m pytest
python -m uvicorn aiapi.main:app --host 127.0.0.1 --port 8000
```

If PowerShell blocks activation, use `.\.venv\Scripts\python.exe` directly instead of activating.

**Linux / macOS**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
python -m pytest
python -m uvicorn aiapi.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000/docs** for Swagger UI (assets are bundled, so it works without a CDN). Also available: [/health](http://127.0.0.1:8000/health), [/ready](http://127.0.0.1:8000/ready), and [/openapi.json](http://127.0.0.1:8000/openapi.json).

The default mode is an offline, deterministic extractive provider; it does not require a GPU, paid API, cloud account or internet connection after dependencies are installed.

## 2. Authenticate and try the API

These are deliberately public **classroom-only test fixtures** from the starter, not real credentials. Never expose a development instance to the internet.

| Role | Demo API key | Permissions |
|---|---|---|
| Reader | `demo-key-123` | Ask/stream; read own question history, shared documents and shared report jobs |
| Editor | `demo-key-456` | Reader rights + upload documents and start reports |
| Admin | `demo-key-789` | Editor rights + read all question records, delete question records, clean up finished jobs |

In Swagger, click **Authorize**, enter the demo API key under **ApiKey**, and close the dialog. Alternatively, call `POST /v1/auth/token` with an API key, copy the returned access token, and enter it into **BearerAuth** (without typing the `Bearer` prefix in the Swagger dialog). JWTs are HS256-signed, expire after 30 minutes by default, validate required claims, and check current configured roles. Token issuance requires an API key; the resulting bearer token cannot issue new tokens.

Example terminal flow (`curl` on macOS/Linux or `curl.exe` in Windows; use Swagger if shell quoting differs):

```bash
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/ready
curl -X POST http://127.0.0.1:8000/v1/auth/token -H "X-API-Key: demo-key-123"
curl -X POST http://127.0.0.1:8000/v1/questions -H "X-API-Key: demo-key-123" -H "Content-Type: application/json" -d '{"text":"How many days of annual leave?","top_k":3}'
curl http://127.0.0.1:8000/v1/questions -H "X-API-Key: demo-key-123"
curl -X POST http://127.0.0.1:8000/v1/documents -H "X-API-Key: demo-key-456" -F "file=@data/docs/leave_policy.md"
curl -X POST http://127.0.0.1:8000/v1/reports -H "X-API-Key: demo-key-456" -H "Idempotency-Key: leave-report-001" -H "Content-Type: application/json" -d '{"topic":"leave policy"}'
curl http://127.0.0.1:8000/v1/jobs/1 -H "X-API-Key: demo-key-123"
curl -N -X POST http://127.0.0.1:8000/v1/ask/stream -H "X-API-Key: demo-key-123" -H "Content-Type: application/json" -d '{"text":"What is the leave policy?"}'
```

Use the returned job ID instead of `1` when polling. Repeating a report request with the same caller, key and topic returns the same job ID without scheduling new work. Reusing a key with a different topic yields 409; different callers have separate key scopes. Idempotency lasts until the job is cleaned up.

## 3. Endpoint reference

| Method | Endpoint | Access | Success |
|---|---|---|---|
| GET | `/health` | Public | 200 |
| GET | `/ready` | Public | 200 (503 if DB unavailable) |
| POST | `/v1/auth/token` | API key | 200 |
| POST | `/v1/questions` | All roles | 201 |
| GET | `/v1/questions` | All roles (own history; admin all) | 200 |
| GET | `/v1/questions/{question_id}` | Owner or admin | 200 |
| DELETE | `/v1/questions/{question_id}` | Admin | 204 |
| POST | `/v1/documents` | Editor/admin | 201 |
| GET | `/v1/documents` | All roles | 200 |
| POST | `/v1/reports` | Editor/admin | 202 |
| GET | `/v1/jobs/{job_id}` | All roles | 200 |
| POST | `/v1/admin/cleanup` | Admin | 200 |
| POST | `/v1/ask/stream` | All roles | 200 SSE |

The stream sends chunks of a completed provider answer followed by `data: [DONE]`. It is a demonstration of server-sent events, not native token-by-token model generation.

## 4. Architecture

```text
Client / Swagger UI
      |
ASGI request-size limit + request ID + access logging
      |
Versioned FastAPI routers + Pydantic schemas
      |
Authentication -> rate limit -> role authorization
      |
Service layer -> retrieval -> provider (local extractive / Azure)
      |
Repository -> SQLModel -> SQLite
      |
Report jobs: queued -> running -> complete | failed
```

```text
module8_project/
  aiapi/
    main.py         # app factory, lifespan, bounded requests, offline Swagger
    config.py       # typed environment config and production guardrails
    db.py           # SQLModel engine and session dependency
    models.py       # persistent Question, Document and Job tables
    schemas.py      # typed request and response contracts
    security.py     # API keys, JWT, RBAC, sliding-window limiter
    providers.py    # provider contract, offline and Azure adapters
    retrieval.py    # paragraph-based keyword retrieval
    services.py     # use cases, provider retries, safe uploads, jobs
    repo.py         # parameterized DB access
    errors.py       # standardized errors
    logging_setup.py
    routers/        # health, auth, questions, documents, jobs, dependencies
    static/swagger/ # licensed Swagger UI distribution
  data/docs/        # supplied sample Orbit documents
  tests/            # original 30 tests; 20 additional hardening tests
  screenshots/      # live Swagger UI and captured Pytest output
  test-results/     # text results, JUnit XML, smoke test
  .github/workflows/ci.yml
  .env.example
  .gitignore
  Dockerfile
  requirements.txt
  smoke_test.py
  README.md
```

Questions, upload metadata and jobs persist in `data/app.db`. Uploaded files are stored in `data/uploads/` with generated names. Both are created at runtime and excluded from Git and the submission. Tests use temporary directories and isolated databases, including a file-backed persistence/restart scenario.

### Mandatory rubric mapping

| Component | Implementation and proof |
|---|---|
| FastAPI architecture (10) | App factory, dependency injection, router groups, services, schemas, versioned endpoints |
| Database (10) | SQLModel/SQLite, question create/list/get/delete, durable uploaded metadata and job states |
| Authentication (10) | Constant-time API-key comparison, signed JWTs with expiry, issuer, audience and required claims |
| Authorization (10) | Reader/editor/admin dependencies; private question history; admin maintenance |
| Rate limiting (5) | Locked per-caller sliding window, monotonic clock, 429 and Retry-After |
| AI integration (10) | Relevant paragraphs ranked by weighted keyword overlap, document citations, interchangeable providers |
| Reliability (10) | Per-attempt timeout, bounded worker pool, timeout retries with backoff, safe 502/503/504 |
| Document upload (5) | Extension/size/UTF-8 checks, traversal-safe names, exclusive random storage, bounded request body |
| Jobs (10) | BackgroundTasks, durable state, restart recovery, unique caller-scoped idempotency keys |
| Errors (5) | Standardized JSON errors, correct status codes, correlation ID and no sensitive internals |
| Tests (10) | Original suite unchanged; dependency overrides, mocks, expiry, persistence, abuse and failure paths |
| Documentation (5) | Quick start, live Swagger screenshots, endpoint/role guide, actual pytest results |
| Bonus | Dockerfile and GitHub Actions CI configuration (Docker build and remote CI not executed here) |

## 5. Configuration and a real AI provider

Copy `.env.example` to `.env`; settings are parsed from environment variables or that file. The default `LLM_PROVIDER=local` uses the extractive mock and is appropriate for reproducing the offline tests. To use a real generative model, configure an Azure OpenAI chat-completions deployment:

```dotenv
LLM_PROVIDER=azure
AZURE_OPENAI_ENDPOINT=https://YOUR-RESOURCE.openai.azure.com/openai/v1
AZURE_OPENAI_API_KEY=<your-real-key-in-your-private-env-only>
AZURE_OPENAI_DEPLOYMENT=<deployment-name>
PROVIDER_TIMEOUT_SECONDS=10
PROVIDER_RETRIES=2
```

Restart the app after changing settings. The adapter sends selected source-labelled passages to Azure's chat-completions endpoint; the system prompt treats document text as untrusted evidence and requests answers grounded in that evidence. It abstains when no passages match. The Azure request/response contract is tested offline with HTTPX mock transport; no live Azure credentials were provided, so a live generative model call has not been verified.

For a non-demo installation, generate a unique secret and a separate API key per role:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Run this four times. Put the outputs into your **private** `.env` (do not use the placeholder strings below):

```dotenv
APP_ENV=production
JWT_SECRET=<generated-signing-secret>
API_KEYS={"reader":"<generated-reader-key>","editor":"<generated-editor-key>","admin":"<generated-admin-key>"}
API_ROLES={"reader":"reader","editor":"editor","admin":"admin"}
JWT_MINUTES=30
RATE_LIMIT_PER_MINUTE=30
```

Production mode refuses the default demo credentials and too-short keys. Use HTTPS via a trusted reverse proxy, keep keys out of logs/Git, and configure backups and filesystem access controls. Uploaded documents and report jobs form a shared company workspace by design (matching the course tests). Do not upload confidential personal data to an unapproved model provider.

### Reliability and error contract

Example standardized error:

```json
{"error":{"code":"BAD_API_KEY","message":"Invalid API key","request_id":"abcd1234"}}
```

| HTTP | Meaning |
|---|---|
| 400 | Malformed request |
| 401 | Missing/bad credentials, invalid or expired token |
| 403 | Role not permitted |
| 404 | Missing or inaccessible question/job |
| 409 | Idempotency key reused for a different topic |
| 413 | Request body or uploaded file exceeds limit |
| 415 | Unsupported upload extension |
| 422 | Invalid input, filename, empty file or non-text data |
| 429 | Per-caller quota exceeded (Retry-After header) |
| 500 | Unexpected internal failure (generic response) |
| 502 | Provider error (generic response) |
| 503 | Readiness failure or provider worker pool saturated |
| 504 | Provider timeout after configured attempts |

The request ID also appears in `X-Request-ID` and structured logs. Health checks are intentionally lightweight; readiness checks database connectivity and reports provider configuration, without making an expensive live model call. Rate limiting applies to authenticated calls including token issuance. Timeout retries use brief increasing delays; non-timeout provider exceptions fail immediately rather than exposing exception details. Timed-out Python worker threads cannot be forcibly cancelled, so concurrency is bounded and the real HTTP adapter also sets its own network timeout.

## 6. Automated testing

```bash
python -m pytest
python -m pytest -o addopts="" -v
python -m pytest -o addopts="" --junitxml=test-results/junit.xml
```

Run the live-server smoke test in a **second terminal** while Uvicorn is running:

```bash
python smoke_test.py
```

See `test-results/pytest-results.txt`, `test-results/junit.xml`, `test-results/smoke-results.txt`, and `screenshots/` for actual execution evidence. Tests are offline and need no credentials beyond the course fixtures. Two non-failing deprecation warnings were emitted by the installed Pytest/Starlette dependencies; the result is **50 passed, 0 failed**.

## 7. Docker (optional)

```bash
docker build -t orbit-docs-ai .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env orbit-docs-ai
```

The image is non-root and uses a single Uvicorn process. For persistent storage across container replacements, mount a writable volume for the database and uploads and set `DATABASE_URL` and `UPLOAD_DIR` accordingly. Docker configuration is provided but the image was not built in this execution environment.

## 8. GitHub submission instructions

A repository has **not** been published; the student elected to upload it manually.

1. Sign in at [github.com](https://github.com/) and choose **New repository**.
2. Name it `module8-orbit-docs-ai`. Choose your instructor's required visibility; for a private repo, grant the grader access. Create it empty (no generated README or .gitignore).
3. Open PowerShell or a terminal in the extracted `module8_project` folder and run:

```bash
git init
git add .
git status
git commit -m "Complete Module 8 Orbit Docs AI API"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/module8-orbit-docs-ai.git
git push -u origin main
```

Before committing, check `git status` to ensure that `.env`, virtual environments, databases, uploads and sensitive files are absent. If Git asks for identity, configure your own name and email locally; authenticate with GitHub's supported sign-in method. A CI workflow runs the tests on pushes and pull requests. Copy your **actual** repository URL into this README or `GITHUB_LINK.txt`, update the ZIP if the instructor requires that link inside it, and submit both the ZIP and URL. The template URL is not a verified repository link.

## 9. Scope and production considerations

This is a production-*style* single-process educational backend, not a fully audited public production deployment. The in-memory rate limiter resets on a process restart. FastAPI BackgroundTasks are in-process rather than a durable queue; interrupted jobs are marked failed at startup. SQLite and simple keyword retrieval are sufficient for the module; a scaled deployment would need shared rate limiting, a job queue, database migrations, authentication lifecycle management, ingress limits and operational monitoring. No true secrets, virtual environment or generated application data are bundled.
