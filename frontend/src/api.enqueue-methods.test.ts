/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { Linter } from "eslint";
import ts from "typescript";
import tseslint from "typescript-eslint";
import { describe, expect, it } from "vitest";
import eslintConfig, { ENQUEUE_METHODS } from "../eslint.config.js";

function taggedEnqueueMethods(): string[] {
  const apiDir = resolve(process.cwd(), "src/api");
  const names: string[] = [];
  for (const entry of readdirSync(apiDir)) {
    if (!entry.endsWith(".ts") || entry.endsWith(".test.ts")) continue;
    const sf = ts.createSourceFile(entry, readFileSync(resolve(apiDir, entry), "utf8"), ts.ScriptTarget.Latest, true);
    sf.forEachChild(function visit(node) {
      const isMethod =
        ts.isMethodDeclaration(node) || ts.isPropertyDeclaration(node) || ts.isPropertyAssignment(node);
      if (isMethod && ts.getJSDocTags(node).some((t) => t.tagName.text === "enqueue")) {
        names.push(node.name.getText(sf));
      }
      node.forEachChild(visit);
    });
  }
  return names.sort();
}

describe("入队类 API 方法标记", () => {
  it("带 @enqueue 标记的方法与 ENQUEUE_METHODS 完全一致", () => {
    const tagged = taggedEnqueueMethods();
    expect(tagged.length).toBeGreaterThan(0);
    expect(tagged).toEqual([...ENQUEUE_METHODS].sort());
  });

  it("ESLint 拦截对 API 域对象的别名导入和命名空间导入绕过", () => {
    const sourceRuleEntry = eslintConfig.find(
      (cfg) =>
        Array.isArray(cfg.files)
        && cfg.files.includes("src/**/*.{ts,tsx}")
        && cfg.rules?.["no-restricted-syntax"] !== undefined,
    );
    const noRestrictedSyntax = sourceRuleEntry?.rules?.["no-restricted-syntax"];
    expect(noRestrictedSyntax).toBeDefined();

    const linter = new Linter({ configType: "flat" });
    const config: Linter.Config[] = [
      {
        files: ["src/**/*.{ts,tsx}"],
        languageOptions: { parser: tseslint.parser },
        rules: { "no-restricted-syntax": noRestrictedSyntax! },
      },
    ];
    const aliasedMessages = linter.verify(
      'import { generationApi as generation } from "@/api/generation";\nexport const run = () => generation.generateVideo("p", 1, {});\n',
      config,
      { filename: "src/router.tsx" },
    );
    const namespaceMessages = linter.verify(
      'import * as gen from "@/api/generation";\nexport const run = () => gen.generationApi.generateVideo("p", 1, {});\n',
      config,
      { filename: "src/router.tsx" },
    );
    expect(
      aliasedMessages.some(
        (m) => m.ruleId === "no-restricted-syntax" && m.message.includes("重命名导入"),
      ),
    ).toBe(true);
    expect(
      namespaceMessages.some(
        (m) => m.ruleId === "no-restricted-syntax" && m.message.includes("命名空间导入"),
      ),
    ).toBe(true);
  });
});
