import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      globals: globals.browser,
    },
    rules: {
      // Aurelio's own components predate the React Compiler rule set, and the
      // product decision is to keep those components as they are rather than
      // rewrite them for a linter. The two rules that catch real defects —
      // rules-of-hooks and exhaustive-deps — stay on.
      'react-hooks/set-state-in-effect': 'off',
      'react-hooks/immutability': 'off',
      // A module may export its components AND the constant they are driven
      // by (DividendQuestions' BANNER_FORMATS); that is the repo's idiom.
      'react-refresh/only-export-components': [
        'error',
        { allowConstantExport: true },
      ],
      // The repo's idiom for an intentionally unused binding is the `_`
      // prefix (`node: _n` drops react-markdown's AST node from the props
      // spread). The rule honors the idiom rather than forcing a rename.
      '@typescript-eslint/no-unused-vars': [
        'error',
        {
          argsIgnorePattern: '^_',
          varsIgnorePattern: '^_',
          ignoreRestSiblings: true,
        },
      ],
    },
  },
  {
    // ui.tsx is the shared kit: the primitives AND the formatting helpers the
    // whole app calls (money, locale, apiError). Splitting it to satisfy a
    // dev-server HMR rule would scatter one module's contract across four
    // files for no product gain, so the rule yields for this file only.
    files: ['src/components/ui.tsx'],
    rules: {
      'react-refresh/only-export-components': 'off',
    },
  },
])
