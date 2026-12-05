---
name: nodejs-esm-cjs-interop
description: 解决 TypeScript/Node.js 混合工程中 CJS 加载纯 ESM 依赖抛出 ERR_REQUIRE_ESM 的配置规范。
type: reference
---

# Node.js ESM / CJS 互操作排障

## 修复方式
- CommonJS 产物 `require()` 纯 ESM 包会直接抛出 `ERR_REQUIRE_ESM`。
- 在 `package.json` 的 `exports` 字段显式声明 `"import"` 与 `"require"` 条件入口，并在 `tsconfig.json` 将 `moduleResolution` 设为 `NodeNext`。
