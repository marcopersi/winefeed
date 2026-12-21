# CI quality gates

Inventory of what PR #200 ("Phase 1 foundation") introduced as soft-fail
(`continue-on-error: true`) gates, what was found when they were actually
triaged against a real run, and what this follow-up changed. Reference:
anlageheld (`/Users/marcopersi/development/anlageheld`, sibling project, not
part of this repo) uses the same tool set (Husky, tsc, Semgrep,
dependency-cruiser) with a fast-pre-commit/fuller-pre-push split; this repo's
setup below is adapted to its own stack (plain .jsx frontend, Python API, no
monorepo build tool), not copied verbatim.

## Gates already in `.github/workflows/ci.yml` before this PR

| Gate | State before | Finding | State after |
|---|---|---|---|
| gitleaks (secret scan) | soft-fail | "no leaks found" | blocking |
| pip-audit (`api/requirements.txt`) | soft-fail | "No known vulnerabilities found" | blocking |
| npm audit (`price-service-ui`, `--omit=dev --audit-level=high`) | soft-fail | "found 0 vulnerabilities" | blocking |
| dependency-cruiser (`price-service-ui`) | soft-fail | **never actually ran**: CI's Node 20 is below dependency-cruiser's `^22\|\|^24\|\|>=26` engine requirement, so the step crashed before cruising anything, masked by `continue-on-error` | blocking (CI bumped to Node 22; 0 violations confirmed locally and in CI) |
| Semgrep (`p/owasp-top-ten`, `p/python`, `p/javascript`, `p/react`) | soft-fail | **also never meaningfully gated anything**: plain `semgrep scan` (no `--error`) always exits 0 regardless of findings, so `continue-on-error` was never exercised. The 25 findings in the last run were one real issue repeated: every `uses:` in `ci.yml`/`ingest.yml`/`process.yml` referenced a mutable version tag (`@v7` etc.) instead of a pinned commit SHA (supply-chain hardening, `yaml.github-actions.security.github-actions-mutable-action-tag`), plus a missing Dependabot cooldown period. No SQL-injection false positive ever showed up (the original soft-fail comment's worry). | blocking (`--error` added; all 24 `uses:` lines pinned to commit SHA + version comment; `.github/dependabot.yml` got a 7-day `cooldown` -- the Semgrep rule
  (`package_managers.dependabot.dependabot-missing-cooldown`) specifically
  requires `default-days: 7`; an initial 5 still failed the gate) |

## New gates added by this PR

- **tsc (JS via JSDoc)** -- `price-service-ui/tsconfig.json` (`allowJs`,
  `checkJs`, `noEmit`, no real TypeScript rewrite) + `npm run typecheck`,
  wired into the `test-ui` CI job. The first real run found 8 errors, all
  fixed in this same PR (small enough not to warrant a soft-fail period):
  - Missing `@types/react`/`@types/react-dom` meant JSX `children` (7
    components) and the `key` prop weren't recognized at all -- installing
    them fixed 7 of the 8 errors in one shot.
  - `ChartTooltip`/`ForecastTooltip` (recharts `<Tooltip content={<X/>}>`
    pattern) are called by recharts with injected `active`/`payload` props,
    which a literal `<X/>` with no JSX attributes doesn't statically supply;
    given the two destructured params default values (`{ active = false,
    payload = [] } = {}`), matching their actual optional, recharts-injected
    nature.
  - `TermsOfService.jsx`'s `useState({ status: "loading" })` was annotated
    with an explicit JSDoc type so the later `.content` access type-checks.
  - `TopWinesPanel.jsx`'s inline CSS custom property (`"--row-delay"`) got a
    `/** @type {import("react").CSSProperties} */` cast, since
    `CSSProperties` doesn't know about custom properties by default.
  - Gate is blocking from the start (0 errors after the fixes above).
- **Husky** -- root `package.json` (`"prepare": "husky"`) + `.husky/pre-commit`
  and `.husky/pre-push`. There was no root `package.json` before this PR (only
  `price-service-ui/package.json`); husky's own install script requires its
  cwd to contain `.git`, which only the repo root does, hence the root
  `package.json` rather than adding `"prepare"` to `price-service-ui/package.json`.
  - `pre-commit`: lint + typecheck, only when `price-service-ui/src/**` is
    staged. Both run in ~2s on this codebase, so no need for a
    staged-files-only tool like lint-staged.
  - `pre-push`: lint + typecheck + dependency-cruiser + `npm test` when
    `price-service-ui/src/**` changed since the upstream branch (falls back
    to `origin/master` with no upstream yet); the `api/` unittest suite when
    `api/**` changed, skipped with a warning if its dependencies aren't
    importable locally (no project convention for a local venv here, unlike
    anlageheld's `apps/api/backend/.venv`).
  - **Activation**: hooks are inert until someone runs `npm install` once at
    the repo root (not inside `price-service-ui/`) to let husky set
    `core.hooksPath`. Deliberately not run as part of this PR: it writes to
    `.git/config`, shared by every worktree and agent session on this
    machine.
  - **Docker build note**: `deploy/Dockerfile.web` runs `npm ci` with no
    `.git` in its build context at all; husky's bin detects the missing
    `.git` and skips cleanly (exit 0, stderr-only warning) rather than
    failing the image build -- confirmed by running `npx husky` outside a
    git repo.

## Not changed by this PR

- `dependency-cruiser` rules themselves (`price-service-ui/.dependency-cruiser.cjs`):
  already covered the architecturally relevant boundaries (no circular
  imports, no direct Supabase client, HTTP calls only via `src/lib/api.js`)
  before this PR; only the Node version that let the check actually run
  changed.
- The CodeQL / PMD / dependency-check alerts under `VinoGUI/` (GWT-generated
  build output) and the Java subprojects are pre-existing, out of scope here
  (this PR's charter is the CI gates PR #200 introduced for the Python/React
  webapp), and not something a Semgrep/dependency-cruiser change touches.
