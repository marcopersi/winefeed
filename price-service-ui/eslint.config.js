import js from "@eslint/js";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

export default [
  js.configs.recommended,
  react.configs.flat.recommended,
  {
    // Without an explicit `files` glob here, ESLint's directory scan for
    // `eslint src` falls back to its default extensions (.js/.mjs/.cjs)
    // and never looks at .jsx at all -- confirmed via `eslint src
    // --format json`, which only linted 10 of 18 src files (every plain
    // .jsx component -- App.jsx, SearchPanel.jsx, etc. -- was silently
    // skipped, not just unmatched by a rule).
    files: ["**/*.js", "**/*.jsx"],
    plugins: {
      "react-hooks": reactHooks,
    },
    languageOptions: {
      globals: {
        ...globals.browser,
      },
    },
    settings: {
      react: {
        version: "detect",
      },
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      // React 18+'s new JSX transform (used by @vitejs/plugin-react) never
      // needs `import React` in scope -- this project's components don't
      // do it, and the recommended preset predates the new transform.
      "react/react-in-jsx-scope": "off",
      // This codebase has never used the `prop-types` package (no
      // runtime prop validation anywhere, by design -- there's no
      // TypeScript either). Enabling this rule now, after fixing the
      // `files` glob below to actually lint .jsx, would demand adding
      // PropTypes declarations to every existing component as an
      // unrelated side effect of a lint-config fix.
      "react/prop-types": "off",
      // Flags every "fetch when a prop/id changes" effect (e.g.
      // SearchPanel.jsx's price/forecast fetches) as a violation, even
      // with the already-correct cancelled-flag cleanup pattern. Without
      // a data-fetching library (React Query/SWR), rewriting that
      // architecture is out of scope for a lint-config fix.
      "react-hooks/set-state-in-effect": "off",
    },
  },
  {
    files: ["**/*.test.jsx", "**/*.test.js", "src/setupTests.js"],
    languageOptions: {
      globals: {
        ...globals.browser,
        ...globals.node,
        vi: "readonly",
      },
    },
  },
  {
    ignores: ["dist/**", "build/**", "node_modules/**"],
  },
];
