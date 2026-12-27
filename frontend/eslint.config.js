import js from "@eslint/js";
import tseslint from "typescript-eslint";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import jsxA11y from "eslint-plugin-jsx-a11y";
import vitest from "@vitest/eslint-plugin";
import testingLibrary from "eslint-plugin-testing-library";
import jestDom from "eslint-plugin-jest-dom";
import globals from "globals";

const TEST_FILES = ["src/**/*.test.{ts,tsx}"];

const BARE_OPACITY_ZERO = /(^|\s)opacity-0(\s|$)/;
const GROUP_HOVER_REVEAL = /\bgroup-hover(?:\/[\w-]+)?:opacity-(?:100|9[05]|80)\b/;

function collectClassStrings(node, out) {
  if (!node) return;
  if (node.type === "Literal" && typeof node.value === "string") {
    out.push({ node, value: node.value });
  } else if (node.type === "TemplateLiteral") {
    const joined = node.quasis.map((q) => q.value.raw).join(" ");
    out.push({ node, value: joined });
    for (const expr of node.expressions) collectClassStrings(expr, out);
  } else if (node.type === "JSXExpressionContainer") {
    collectClassStrings(node.expression, out);
  } else if (node.type === "ConditionalExpression") {
    collectClassStrings(node.consequent, out);
    collectClassStrings(node.alternate, out);
  } else if (node.type === "LogicalExpression") {
    collectClassStrings(node.left, out);
    collectClassStrings(node.right, out);
  } else if (node.type === "CallExpression") {
    for (const arg of node.arguments) collectClassStrings(arg, out);
  } else if (node.type === "ArrayExpression") {
    for (const el of node.elements) collectClassStrings(el, out);
  }
}

const arcreelPlugin = {
  rules: {
    "no-ungated-hover-reveal": {
      meta: {
        type: "problem",
        docs: {
          description: "Require hover-only opacity-0 reveals to be gated behind @media(hover:hover) so touch devices can access controls.",
        },
        schema: [],
      },
      create(context) {
        return {
          JSXAttribute(attr) {
            if (attr.name?.name !== "className" || !attr.value) return;
            const entries = [];
            collectClassStrings(attr.value, entries);
            for (const { node, value } of entries) {
              if (BARE_OPACITY_ZERO.test(value) && GROUP_HOVER_REVEAL.test(value)) {
                context.report({
                  node,
                  message:
                    "Gate hover-only opacity-0 behind [@media(hover:hover)_and_(pointer:fine)]:opacity-0 so touch devices can see and tap this control.",
                });
              }
            }
          },
        };
      },
    },
  },
};

export default tseslint.config(
  {
    ignores: [
      "dist/**",
      "playwright-report/**",
      "test-results/**",
      "coverage/**",
      "node_modules/**",
      "**/*.config.*",
      ".dependency-cruiser.mjs",
    ],
  },

  js.configs.recommended,

  ...tseslint.configs.recommendedTypeChecked,

  {
    ...react.configs.flat.recommended,
    settings: { react: { version: "19" } },
  },
  react.configs.flat["jsx-runtime"],

  {
    plugins: { "react-hooks": reactHooks },
    rules: reactHooks.configs.recommended.rules,
  },

  jsxA11y.flatConfigs.recommended,

  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: {
      globals: { ...globals.browser },
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },

  {
    files: ["e2e/**/*.mjs"],
    ...tseslint.configs.disableTypeChecked,
    languageOptions: { globals: { ...globals.node, ...globals.browser } },
  },

  {
    files: ["e2e/**/*.ts"],
    languageOptions: {
      globals: { ...globals.node, ...globals.browser },
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },

  {
    files: ["**/*.test.{ts,tsx}"],
    ...tseslint.configs.disableTypeChecked,
  },
  {
    files: ["**/*.test.{ts,tsx}"],
    rules: Object.fromEntries(
      Object.keys(jsxA11y.flatConfigs.recommended.rules).map((rule) => [rule, "off"]),
    ),
  },

  {
    files: ["src/**/*.test.{ts,tsx}", "src/test/**/*.{ts,tsx}"],
    rules: {
      "@typescript-eslint/no-explicit-any": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
      "@typescript-eslint/no-unsafe-argument": "off",
      "@typescript-eslint/no-unsafe-call": "off",
      "@typescript-eslint/no-unsafe-return": "off",
    },
  },

  {
    rules: {
      "@typescript-eslint/no-unused-vars": ["error", {
        varsIgnorePattern: "^_",
        argsIgnorePattern: "^_",
        caughtErrorsIgnorePattern: "^_",
        destructuredArrayIgnorePattern: "^_",
      }],
    },
  },

  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: TEST_FILES,
    plugins: { arcreel: arcreelPlugin },
    rules: {
      "arcreel/no-ungated-hover-reveal": "error",
    },
  },

  {
    rules: {
      "react-hooks/exhaustive-deps": "error",
      "react-hooks/incompatible-library": "error",
    },
  },

  {
    files: TEST_FILES,
    plugins: { vitest },
    rules: {
      ...vitest.configs.recommended.rules,
      "vitest/expect-expect": ["error", { assertFunctionNames: ["expect", "expect*"] }],
    },
  },
  {
    files: TEST_FILES,
    ...testingLibrary.configs["flat/react"],
    rules: {
      ...testingLibrary.configs["flat/react"].rules,
      "testing-library/no-node-access": "off",
      "testing-library/prefer-screen-queries": "off",
      "testing-library/no-container": "off",
      "testing-library/render-result-naming-convention": "off",
      "testing-library/no-unnecessary-act": "off",
      "testing-library/no-manual-cleanup": "off",
      "testing-library/prefer-find-by": "off",
      "testing-library/prefer-presence-queries": "off",
      "testing-library/no-wait-for-multiple-assertions": "off",
    },
  },
  {
    files: TEST_FILES,
    ...jestDom.configs["flat/recommended"],
    rules: {
      ...jestDom.configs["flat/recommended"].rules,
      "jest-dom/prefer-to-have-value": "off",
    },
  },
);
