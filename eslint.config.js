// Shared ESLint flat config for every TypeScript package (spec section 4: strict, no `any`).
import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "**/dist/**",
      "**/node_modules/**",
      "**/coverage/**",
      "**/routeTree.gen.ts",
      "web/packages/api-client/src/quill.ts",
      "web/packages/api-client/src/triage.ts",
      "**/*.config.js",
    ],
  },
  js.configs.recommended,
  ...tseslint.configs.strictTypeChecked,
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      globals: globals.browser,
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "react-refresh/only-export-components": ["warn", { allowConstantExport: true }],
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/restrict-template-expressions": ["error", { allowNumber: true }],
    },
  },
  {
    // TanStack route files export `Route` next to their component (code-split by the router plugin),
    // and the UI library exports variant helpers next to components; fast-refresh hints do not apply.
    files: [
      "web/quill/src/routes/**/*.tsx",
      "web/triage/src/routes/**/*.tsx",
      "web/packages/ui/src/**/*.tsx",
    ],
    rules: { "react-refresh/only-export-components": "off" },
  },
);
