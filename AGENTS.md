# BioModStack Service Guide

## Purpose

BioModStack is operated as a managed service. Keep the repository limited to code, configuration, schemas, tests, reproducible runtime definitions, and approved release assets. Do not commit generated output, caches, credentials, local databases, logs, temporary scripts, historical copies, or unused/deprecated implementation code.

## Branch model

- `test` is the sole development and integration branch.
- `main` is the production/default branch.
- Develop, test, and integrate on `test`; create a reviewed `test → main` promotion only when the release owner authorizes it.
- Before any push, fetch the remote branch, rebase or otherwise reconcile with its current tip, run focused validation, and verify the remote SHA after the push.
- Never force-push, reset shared branches, or bulk-merge historical experimental branches. Port only current, tested behavior.

## Standard service operation

1. Install dependencies from the repository’s locked manifests. Do not substitute package managers or rewrite lockfiles unless dependency work is intentional.
2. Configure service settings through the supported environment/config files; never hard-code host-specific paths, addresses, credentials, or port numbers into source.
3. Start the managed API, frontend, worker/workflow services, and optional desktop shell through the repository’s supported service/launcher commands.
4. Confirm service ownership using the actual process, listener, health/readiness, source revision, and database identity before treating a service as live.
5. Stop or restart services only through their supported management path. Snapshot or preserve meaningful state before migration, restore, or destructive maintenance.

## Model integration hard rule

- Every scientific model used by BMS shall expose every relevant scientific and inference setting through a closed, versioned global parameter schema.
- The browser shall provide an appropriate typed control for every relevant setting. Use checkboxes, selectors, sliders with synchronized numeric values, bounded inputs, and typed chain, residue, region, file, or dataset selectors as appropriate.
- AI agents shall have complete parity through the same typed API schema. Agent-only hidden scientific settings and UI-only scientific settings are prohibited.
- Defaults, saved values, cloned jobs, retries, and execution receipts shall preserve the complete effective parameter set. Silent fallback, loss, renaming, or dropping of a supported setting is a release blocker.
- A raw JSON editor does not satisfy the operator-control requirement.
- Runtime paths, credentials, storage roots, security policy, command construction, container digests, and scheduler-owned physical resource assignment remain system-owned. Record applicable runtime identity in receipts.
- Model-native results may stay distinct. Reuse global BMS mechanisms for typed persistence, provenance, statistics, visualization, capture, export, comparison, and result viewing wherever the data permits.
- A workflow may add context and actions. It shall not fork global model settings, numerical authority, analysis semantics, or result-workbench behavior.
- A model integration is incomplete until the parameter inventory, UI, agent API, execution mapping, persistence, analysis, visualization, and live acceptance all reach 100%.
- The controlling policy is `docs/Model_Configuration_Operator_Control_and_Agent_Parity.md`. Read it before planning, implementing, reviewing, or accepting any model integration.

## Development versus production

The Development frontend uses React's non-profiling production runtime while
keeping Vite's `development` mode, Development API/state and UI features. Both
`pnpm dev` and the managed frontend launcher set `NODE_ENV=production`; do not
remove it to identify the environment. React's development performance tracks
retain render diagnostics in long-open polling pages even without DevTools.
Vite still serves source modules and reloads edits, but React Fast Refresh and
development-only instrumentation are intentionally disabled. Use Vite's mode,
not `import.meta.env.DEV`, for Development-specific UI defaults.

- **Development:** use `test`, development configuration, isolated development state, and local/managed development services. Validate behavior here first.
- **Production:** use `main`, production configuration, managed persistent state, and the approved deployment path. Do not make direct source edits or ad-hoc service substitutions in production.
- **Development sync interval is intentionally 60 seconds.** `biomodstack-dev-sync.timer` checks `origin/test` once every 60 seconds; that expected delay is not a fault.
- Canonical Development is deployment-owned and must never be edited directly. Create a worktree from current `origin/test`, reconcile again immediately before integration, rerun affected tests, and push only a fast-forward update to `test`.
- A service is not deployed merely because code was pushed. Prove the deployed revision and runtime ownership separately.

## Tailnet / Tailscale Serve

- Use Tailscale Serve only as the supported private ingress layer in front of an already healthy managed service.
- Bind the application service according to its own configuration; configure Serve to forward to that supported local listener rather than adding a second application server or proxy implementation.
- Keep the ingress configuration declarative and reviewable. Confirm the configured target, HTTPS/Tailnet origin, service health, and access policy after changes.
- Do not expose administrative, maintenance, recovery, motion, or secret-bearing endpoints merely by publishing an ingress route. Preserve the application’s existing authorization and admission controls.

## Orchestration and validation

- Use the API/workflow registry and supported launch paths. Do not invoke detached scripts or retired Nextflow workflows as production orchestration.
- Run focused tests from the owning subsystem. For the Python API, run from `platform/api`:
  ```bash
  uv run --frozen --group dev python -m pytest <focused tests>
  ```
- Run `git diff --check` before every commit. Do not stage virtual environments, dependency directories, build output, results, model weights, databases, or logs.
- Treat a successful command as insufficient when subordinate readiness, cleanup, authorization, or artifact checks report failure or ambiguity.

### Native samtools dependency for construct-verification tests

`uv` supplies the locked Python environment, not a host `samtools` executable.
`platform/api/tests/test_construct_verification_phase2.py` resolves samtools when
BAM-backed tests actually need it. An explicitly set `BMS_TEST_SAMTOOLS` (executable
path or command name) takes precedence over `samtools` on `PATH`. It is passed as
one executable, never as a shell command or a string containing flags.

Without an override and without samtools on `PATH`, only BAM-backed tests skip,
with an explicit dependency reason; the pure-Python tests still run. Use `-rs`
to display skips. A set but empty, missing, or non-executable override is a clear
test failure, not a skip or silent fallback. Skipped native tests are **not run**,
not evidence that the native checks passed.

For a real-tool Development run, from `platform/api`, select an existing approved
samtools installation explicitly when it is outside `PATH`:

```bash
export BMS_TEST_SAMTOOLS="/absolute/path/to/samtools"
uv run --frozen --group dev python -m pytest \
  tests/test_construct_verification_phase2.py -q -rs --capture=no
```

A CI lane claiming native-tool coverage must provision samtools and set this
variable to its actual executable (or ensure the tool is on `PATH`), then inspect
the skip counts. With no native tool provisioned, a passing exit code with skips
is a partial test run, not native verification. Do not export a host-specific path
as a universal service default or change the verifier's scientific checks to
compensate for a missing test dependency.

## Code-retirement rule

Deprecated source must be removed from `test` once an audit proves it is not required by current runtime entrypoints, dependency manifests, schemas, tests, supported workflows, or explicit migration/recovery needs. Do not retain dead code for archaeology; Git history is the archive. Remove associated stale tests, docs, package metadata, and UI references in the same change, then validate the surviving supported path.

## Frontend UI and component standards

- Build new and updated UI surfaces on the shared primitives in `platform/frontend/src/components/ui/` (`Button`, `Card`, `Badge`, `Tabs`, `Dialog`, `Popover`, `DropdownMenu`, `Input`, `Select`, `Checkbox`, `Slider`, `Table`, `EmptyState`, `SectionHeader`) and icons from `lucide-react`. Do not hand-roll `fixed inset-0` modals, duplicate tab bars, or ad-hoc inline SVG icons.
- Style with semantic Tailwind v4 `@theme` tokens (`bg-surface`, `bg-surface-secondary`, `bg-surface-tertiary`, `text-content-primary`, `text-content-muted`, `border-border-primary`, `bg-accent`, etc.) instead of hardcoded `bg-slate-*`/`text-slate-*` classes or arbitrary `bg-[var(--...)]` utilities. Keep theme palettes in `src/styles/themes.css` and avoid adding per-feature CSS files outside specialized canvas/SVG/3D viewers.
- Organize new frontend domains under `src/features/<domain>/` with focused modules under 500 lines (enforced by `eslint.config.js`; shrink `LEGACY_LARGE_FILES` as existing megafiles are split, never grow it).
- Write minimal, high-signal behavioral tests under `platform/frontend/tests/vitest/` via Vitest + jsdom. Do not add `fs.readFileSync` source-text scraping tests or one-off Vitest config files.
