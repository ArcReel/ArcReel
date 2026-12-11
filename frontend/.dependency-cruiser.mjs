/** @type {import('dependency-cruiser').IConfiguration} */
export default {
  forbidden: [
    {
      name: 'no-circular',
      severity: 'error',
      comment: '禁止模块循环依赖',
      from: {
        path: '^src/',
        pathNot: ['\\.(test|spec)\\.[tj]sx?$', '^src/test/', '^src/__mocks__/'],
      },
      to: {
        circular: true,
      },
    },
    {
      name: 'api-no-upward-imports',
      severity: 'error',
      comment: '底层 api 不可反向依赖 hooks、stores、components 或路由层',
      from: {
        path: '^src/api/',
        pathNot: '\\.(test|spec)\\.[tj]sx?$',
      },
      to: {
        path: '^src/(hooks|stores|components|actions|onboarding|router)',
        pathNot: '^src/onboarding/demo-(project|placeholder)\\.ts$',
        reachable: true,
      },
    },
    {
      name: 'utils-no-upward-imports',
      severity: 'error',
      comment: '底层 utils 不可反向依赖 hooks、stores、components 或路由层',
      from: {
        path: '^src/utils/',
        pathNot: '\\.(test|spec)\\.[tj]sx?$',
      },
      to: {
        path: '^src/(hooks|stores|components|actions|onboarding|router)',
        pathNot: '^src/onboarding/demo-(project|placeholder)\\.ts$',
        reachable: true,
      },
    },
    {
      name: 'hooks-stores-no-components',
      severity: 'error',
      comment: 'hooks 与 stores 不可反向依赖 components 或路由层',
      from: {
        path: '^src/(hooks|stores)/',
        pathNot: '\\.(test|spec)\\.[tj]sx?$',
      },
      to: {
        path: '^src/(components|onboarding|router)',
        pathNot: '^src/onboarding/demo-(project|placeholder)\\.ts$',
        reachable: true,
      },
    },
    {
      name: 'ui-primitives-no-feature-or-state',
      severity: 'error',
      comment: '基础 UI 原语（components/ui）不可依赖业务页面/画布组件、stores 或 api',
      from: {
        path: '^src/components/ui/',
        pathNot: '\\.(test|spec)\\.[tj]sx?$',
      },
      to: {
        path: '^src/(components/(pages|canvas|layout|workflow|copilot|assets|usage|agent-memory|agent-settings)|stores|api|actions|onboarding|router)',
        pathNot: '^src/onboarding/demo-(project|placeholder)\\.ts$',
        reachable: true,
      },
    },
    {
      name: 'shared-components-no-feature-pages',
      severity: 'error',
      comment: '共享组件（components/shared）不可依赖业务页面或画布组件',
      from: {
        path: '^src/components/shared/',
        pathNot: '\\.(test|spec)\\.[tj]sx?$',
      },
      to: {
        path: '^src/(components/(pages|canvas|layout|workflow|copilot|assets|usage|agent-memory|agent-settings)|router)',
        reachable: true,
      },
    },
  ],
  options: {
    baseline: {
      staleEntriesSeverity: 'error',
    },
    doNotFollow: {
      path: ['node_modules'],
    },
    exclude: {
      path: ['\\.(test|spec)\\.[tj]sx?$', '^src/test/', '^src/__mocks__/'],
    },
    tsPreCompilationDeps: true,
    tsConfig: {
      fileName: 'tsconfig.json',
    },
    enhancedResolveOptions: {
      exportsFields: ['exports'],
      conditionNames: ['import', 'require', 'node', 'default', 'types'],
      mainFields: ['module', 'main', 'types', 'typings'],
    },
  },
};
