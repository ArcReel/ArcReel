/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { ESLint } from "eslint";
import ts from "typescript";
import { describe, expect, it } from "vitest";
import { ENQUEUE_METHODS } from "../eslint.config.js";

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

  it("ESLint 拦截对 API 域对象的别名导入和命名空间导入绕过", async () => {
    const eslint = new ESLint({ cwd: process.cwd() });
    const filePath = resolve(process.cwd(), "src/router.tsx");
    const [aliasedResult] = await eslint.lintText(
      'import { generationApi as generation } from "@/api/generation";\nexport const run = () => generation.generateVideo("p", 1, {});\n',
      { filePath },
    );
    const [namespaceResult] = await eslint.lintText(
      'import * as gen from "@/api/generation";\nexport const run = () => gen.generationApi.generateVideo("p", 1, {});\n',
      { filePath },
    );
    expect(
      aliasedResult.messages.some(
        (m) => m.ruleId === "no-restricted-syntax" && m.message.includes("重命名导入"),
      ),
    ).toBe(true);
    expect(
      namespaceResult.messages.some(
        (m) => m.ruleId === "no-restricted-syntax" && m.message.includes("命名空间导入"),
      ),
    ).toBe(true);
  });
});
