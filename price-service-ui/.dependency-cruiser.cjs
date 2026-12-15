/** @type {import('dependency-cruiser').IConfiguration} */
module.exports = {
  forbidden: [
    {
      name: "no-circular",
      severity: "error",
      comment: "Circular imports are never intentional in this app.",
      from: {},
      to: { circular: true },
    },
    {
      // Phase 2 ended up NOT introducing Supabase (self-built FastAPI+JWT
      // auth instead, see docs/adr-0001-server-client-boundary.md's
      // 2026-12-15 correction) -- this rule stays anyway as a general
      // "never a data-layer client directly in the browser" guardrail,
      // enforceable from the first commit that could violate it even
      // before any such dependency exists at all.
      //
      // `to.path` matches the RESOLVED path, not the bare import
      // specifier -- for an installed npm package that's
      // "node_modules/<pkg>/...", not "<pkg>" (confirmed via `depcruise
      // --output-type json`). Matching "^@supabase/" only ever fires
      // before the package is installed; the moment Phase 2 actually adds
      // it to package.json, this rule would go silently inert. If the
      // package genuinely doesn't exist yet, the import fails to resolve
      // at build time anyway (a louder, unmissable failure), so matching
      // the installed/resolved form is the realistic, durable check.
      name: "no-supabase-in-client",
      severity: "error",
      comment:
        "The frontend must never import a Supabase client directly -- " +
        "it only ever talks to the FastAPI REST API (/v1/...). A " +
        "service-role or anon key must never reach client-side code.",
      from: { path: "^src" },
      to: { path: "^node_modules/@supabase/" },
    },
    {
      // Keeps exactly one module responsible for HTTP calls, so the API
      // base path / versioning (see api.js's API_BASE) only ever needs
      // to change in one place. Same resolved-vs-specifier caveat as
      // no-supabase-in-client above.
      name: "http-only-via-api-lib",
      severity: "error",
      comment:
        "Only src/lib/api.js may call axios directly. Test files are " +
        'exempt -- mocking axios there (vi.mock("axios")) intercepts ' +
        "calls for assertions, it doesn't add a second production HTTP " +
        "call site.",
      from: { path: "^src", pathNot: "(^src/lib/api\\.js$|\\.test\\.jsx?$)" },
      to: { path: "^node_modules/axios(/|$)" },
    },
  ],
  options: {
    doNotFollow: { path: "node_modules" },
    tsPreCompilationDeps: false,
  },
};
