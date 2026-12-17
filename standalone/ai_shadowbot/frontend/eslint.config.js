import { globalIgnores } from 'eslint/config'
import pluginVue from 'eslint-plugin-vue'
import vueTsEslintConfig from '@vue/eslint-config-typescript'
import skipFormatting from '@vue/eslint-config-prettier/skip-formatting'

export default [
  {
    name: 'app/global-ignores',
    ignores: ['dist', 'node_modules', 'coverage', 'src/__tests__/*.node-test.ts'],
  },
  ...pluginVue.configs['flat/essential'],
  ...vueTsEslintConfig({
    tsconfigPath: './tsconfig.json',
  }),
  skipFormatting,
  {
    name: 'app/rules',
    rules: {
      // 存量代码大量使用 any 与 Vue Flow 交互，规范引入阶段先不强制消除
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-empty-object-type': 'off',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
    },
  },
]
