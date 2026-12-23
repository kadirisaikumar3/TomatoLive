# AI usage log

## December 23, 2026 - Phase 1

The developer provided scope, technology choices, deadlines, isolation constraints and a follow-up requiring port and syntax checks. OpenAI Codex inspected the initial repository (only an untracked .gitignore), wrote the application, configuration validation, session dependency, tests, Docker files, documentation and ignore rules. Codex used pip to resolve and freeze dependencies, ran Alembic init and adapted its environment to share the application engine.

Codex chose one Uvicorn worker with synchronous route handlers and a small connection pool for the available memory. Separate health and readiness routes distinguish process availability from database connectivity. A local address allowlist guards against accidental use of the occupied host port. Empty domain packages defer business assumptions until review of the official brief.

Validation performed by Codex in the local workspace:

- Checked Windows listeners before startup, verified Git ignores .env, generated private local settings, validated Compose quietly and started only the TomatoLive project.
- pip check passed. The initial ten tests passed with a Starlette test client deprecation warning. Codex replaced that adapter with HTTPX ASGITransport and reran pytest on Python 3.13.3. All ten passed in 1.95 seconds without warnings. The database failure case uses a simulated error.
- Both Compose services reported healthy. The API used Python 3.13.18 and UID 10001. No .env files were found under /srv. Root, health, readiness, Swagger, ReDoc and OpenAPI returned HTTP 200. Readiness used real PostgreSQL.
- Alembic upgrade head ran inside Compose and host alembic check detected no pending changes. There are no domain revisions to exercise yet.

No competition brief was supplied. No Gemini integration, paid API call, Railway deployment, Git commit or push was performed. Human review is pending.

## Phase 1 pre-commit review

Codex reused the existing virtual environment, reran pytest and reviewed the proposed Git files. Codex removed a machine-specific path from the PowerShell setup, extended secret exclusions and narrowed the Docker migration file selection. The initial build results above precede these ignore rule changes.
