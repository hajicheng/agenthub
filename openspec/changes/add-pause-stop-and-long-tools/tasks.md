# Tasks

- [x] 1. Add migrations, command scopes, bounded streaming logs and background task lifecycle, tools and routes.
- [x] 2. Implement stop barriers, tail flush, pause/resume and child coordination, local titles and rollback snapshots.
- [x] 3. Inherit bounded, repaired checkpoint tool context into the next turn.
- [x] 4. Complete isolated control, tool and background tracing with privacy tests.
- [x] 5. Implement shared contracts, snapshot/SSE reducers, pause/rollback controls, live terminals and background drawer.
- [x] 6. Synchronize detailed specs and add backend, store and E2E coverage; run typecheck, lint, pytest and Playwright.


Validation: `pnpm typecheck`, `pnpm lint`, `pnpm test` (64 tests), full backend pytest (88 tests), focused Bash/stop/background regressions including the additional high-output stress test (5 tests), Playwright (16 tests, installed Chrome), and strict OpenSpec validation passed. SQLite bootstrap migrations were exercised against isolated test databases. The final Bash checks verified bounded 5MB logs, bounded output buffering, sub-0.5s cancellation, and process reaping under sustained output.
