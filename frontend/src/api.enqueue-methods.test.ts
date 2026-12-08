/// <reference types="node" />
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { Linter } from "eslint";
import ts from "typescript";
import tseslint from "typescript-eslint";
import { describe, expect, it } from "vitest";
import { API } from "@/api";
import { agentApi } from "@/api/agent";
import { assetsApi } from "@/api/assets";
import { episodesApi } from "@/api/episodes";
import { generationApi } from "@/api/generation";
import { projectsApi } from "@/api/projects";
import { providersApi } from "@/api/providers";
import { systemApi } from "@/api/system";
import eslintConfig, { ENQUEUE_METHODS } from "../eslint.config.js";

const DOMAIN_APIS: Record<string, Record<string, unknown>> = {
  projectsApi,
  episodesApi,
  assetsApi,
  generationApi,
  providersApi,
  agentApi,
  systemApi,
};

const ENQUEUE_PAYLOAD_FIELDS = new Set(["task_id", "task_ids", "batch_id", "batch"]);
// 返回体虽含 task_id 但属于只读查询或试跑诊断（不向任务队列入队）的显式白名单。
const NON_ENQUEUE_TASK_METHODS = new Set(["getTask", "getUsageRecord", "checkEndpointResponse"]);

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

function enqueueShapedDomainApiMethods(): string[] {
  const cwd = process.cwd();
  const apiDir = resolve(cwd, "src/api");
  const cfg = ts.readConfigFile(resolve(cwd, "tsconfig.json"), (p) => ts.sys.readFile(p)).config as unknown;
  const parsed = ts.parseJsonConfigFileContent(cfg, ts.sys, cwd);
  const apiRootFiles = readdirSync(apiDir)
    .filter((entry) => entry.endsWith(".ts") && !entry.endsWith(".test.ts"))
    .map((entry) => resolve(apiDir, entry));
  const program = ts.createProgram(apiRootFiles, parsed.options);
  const checker = program.getTypeChecker();

  const matches: string[] = [];
  for (const entry of readdirSync(apiDir)) {
    if (
      !entry.endsWith(".ts")
      || entry.endsWith(".test.ts")
      || entry === "index.ts"
      || entry === "transport.ts"
      || entry === "errors.ts"
      || entry === "types.ts"
    ) {
      continue;
    }
    const sf = program.getSourceFile(resolve(apiDir, entry));
    if (!sf) continue;
    sf.forEachChild(function visit(node) {
      if (
        ts.isVariableDeclaration(node)
        && node.name.getText(sf).endsWith("Api")
        && node.initializer
        && ts.isObjectLiteralExpression(node.initializer)
      ) {
        for (const prop of node.initializer.properties) {
          if (!ts.isMethodDeclaration(prop) && !ts.isPropertyAssignment(prop)) continue;
          const fnDecl = ts.isMethodDeclaration(prop)
            ? prop
            : ts.isFunctionLike(prop.initializer)
              ? prop.initializer
              : null;
          if (!fnDecl) continue;
          const sig = checker.getSignatureFromDeclaration(fnDecl);
          if (!sig) continue;
          const ret = checker.getReturnTypeOfSignature(sig);
          const awaited = checker.getAwaitedType(ret) ?? ret;
          const props = awaited.getProperties().map((p) => p.getName());
          if (props.some((p) => ENQUEUE_PAYLOAD_FIELDS.has(p))) {
            matches.push(prop.name.getText(sf));
          }
        }
      }
      node.forEachChild(visit);
    });
  }
  return matches.sort();
}

describe("入队类 API 方法标记", () => {
  it("带 @enqueue 标记的方法与 ENQUEUE_METHODS 完全一致", () => {
    const tagged = taggedEnqueueMethods();
    expect(tagged.length).toBeGreaterThan(0);
    expect(tagged).toEqual([...ENQUEUE_METHODS].sort());
  });

  it("ENQUEUE_METHODS 中每一项都真实存在于 API 聚合对象与域 API 对象上", () => {
    const apiRecord = API as Record<string, unknown>;
    const domainMethods = new Set(
      Object.values(DOMAIN_APIS).flatMap((domain) =>
        Object.entries(domain)
          .filter(([, value]) => typeof value === "function")
          .map(([key]) => key),
      ),
    );
    for (const method of ENQUEUE_METHODS) {
      expect(typeof apiRecord[method], `API.${method} 必须是可调用函数`).toBe("function");
      expect(domainMethods.has(method), `${method} 必须存在于某个域 API 对象上`).toBe(true);
    }
  });

  it("所有返回入队载荷（task_id / task_ids / batch_id / batch）的域 API 方法都必须标 @enqueue", () => {
    const detected = enqueueShapedDomainApiMethods();
    const missing = detected.filter(
      (name) => !NON_ENQUEUE_TASK_METHODS.has(name) && !ENQUEUE_METHODS.includes(name),
    );
    expect(missing).toEqual([]);
    // 反向确认白名单里没有过时条目
    for (const exempt of NON_ENQUEUE_TASK_METHODS) {
      expect(detected).toContain(exempt);
    }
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
