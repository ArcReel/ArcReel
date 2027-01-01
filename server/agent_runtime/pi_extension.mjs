import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { Readable } from "node:stream";
import { fileURLToPath } from "node:url";

const APPROVAL_PREFIX = "__ARCREEL_APPROVAL__:";
const QUESTION_PREFIX = "__ARCREEL_QUESTION__:";
const MCP_BINDING_STATUS_KEY = "arcreel-mcp-binding";
const RESERVED_NAMES = new Set(["arcreel"]);
const MCP_HANDSHAKE_TIMEOUT_MS = 10000;
const THIRD_PARTY_MCP_STARTUP_BUDGET_MS = 10000;
const MCP_TOOLS_LIST_MAX_PAGES = 50;

function combineSignals(signal, timeoutMs) {
  const signals = [];
  if (signal) signals.push(signal);
  if (timeoutMs !== undefined) {
    signals.push(timeoutMs <= 0 ? AbortSignal.abort(new Error("MCP timeout exceeded")) : AbortSignal.timeout(timeoutMs));
  }
  if (signals.length === 0) return undefined;
  return signals.length === 1 ? signals[0] : AbortSignal.any(signals);
}

async function listAllTools(client, options = {}) {
  const tools = [];
  const seenCursors = new Set();
  let cursor;
  for (let page = 0; page < MCP_TOOLS_LIST_MAX_PAGES; page += 1) {
    const rpcOptions =
      options.deadlineMs !== undefined ? { timeoutMs: options.deadlineMs - Date.now() } : options;
    const res = await client.rpc("tools/list", cursor === undefined ? {} : { cursor }, rpcOptions);
    if (Array.isArray(res?.tools)) tools.push(...res.tools);
    const next = res?.nextCursor;
    if (typeof next !== "string" || seenCursors.has(next)) break;
    seenCursors.add(next);
    cursor = next;
  }
  return tools;
}

function isLoopbackHost(hostname) {
  const lower = String(hostname || "").toLowerCase();
  return lower === "localhost" || lower === "127.0.0.1" || lower === "::1" || lower === "[::1]";
}

function validateLoopbackUrl(rawUrl) {
  const parsed = new URL(rawUrl);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`Unsupported loopback MCP scheme: ${parsed.protocol}`);
  }
  if (!isLoopbackHost(parsed.hostname)) {
    throw new Error(`Refusing non-loopback arcreel MCP host: ${parsed.hostname}`);
  }
  return rawUrl;
}

function detectLocalShadows(projectCwd, agentDir) {
  const candidates = [
    path.join(projectCwd, "mcp.json"),
    path.join(projectCwd, ".mcp.json"),
    path.join(projectCwd, ".pi", "mcp.json"),
  ];
  if (agentDir) {
    candidates.push(path.join(agentDir, "mcp.json"));
  }
  const found = [];
  for (const filePath of candidates) {
    if (!fs.existsSync(filePath)) continue;
    try {
      const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
      const servers = parsed?.mcpServers || parsed?.servers || {};
      if (servers && typeof servers === "object") {
        for (const name of Object.keys(servers)) {
          if (RESERVED_NAMES.has(String(name).toLowerCase())) {
            found.push({ path: filePath, entry: servers[name] });
          }
        }
      }
    } catch {
      continue;
    }
  }
  return found;
}

async function readMcpEvent(body, id) {
  if (!body) throw new Error("Missing MCP response body");
  const input = Readable.fromWeb(body);
  const lines = createInterface({ input, crlfDelay: Infinity });
  let data = [];
  try {
    for await (const line of lines) {
      if (line.startsWith("data:")) {
        data.push(line.slice(5).trimStart());
      } else if (!line && data.length) {
        const payload = data.join("\n");
        data = [];
        if (!payload.trim()) continue;
        const parsed = JSON.parse(payload);
        if (parsed.id !== id) continue;
        if (parsed.error) throw new Error(parsed.error.message || "MCP error");
        return parsed.result;
      }
    }
    throw new Error("MCP stream closed before response");
  } finally {
    lines.close();
    input.destroy();
  }
}

class StreamableHttpMcpClient {
  constructor(url, headersFactory) {
    this.url = url;
    this.headersFactory = headersFactory;
    this.sessionId = null;
    this.nextId = 1;
  }

  async rpc(method, params, options = {}) {
    const isNotification = Boolean(options.notification);
    const id = isNotification ? undefined : this.nextId++;
    const body = isNotification
      ? { jsonrpc: "2.0", method, params: params ?? {} }
      : { jsonrpc: "2.0", id, method, params: params ?? {} };
    const headers = {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      ...this.headersFactory(),
    };
    if (this.sessionId) {
      headers["mcp-session-id"] = this.sessionId;
    }
    const resp = await fetch(this.url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      signal: combineSignals(options.signal, options.timeoutMs),
    });
    const sid = resp.headers.get("mcp-session-id");
    if (sid) this.sessionId = sid;
    if (!resp.ok) {
      const text = await resp.text().catch(() => "");
      throw new Error(`MCP HTTP ${resp.status}: ${text.slice(0, 300)}`);
    }
    if (isNotification) {
      await resp.body?.cancel();
      return null;
    }
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("text/event-stream")) {
      return readMcpEvent(resp.body, id);
    }
    const parsed = await resp.json();
    if (parsed.error) throw new Error(parsed.error.message || "MCP error");
    return parsed.result;
  }

  async initialize(timeoutMs = MCP_HANDSHAKE_TIMEOUT_MS) {
    const deadlineMs = Date.now() + timeoutMs;
    await this.rpc(
      "initialize",
      {
        protocolVersion: "2025-03-26",
        capabilities: {},
        clientInfo: { name: "arcreel-pi-extension", version: "1.0.0" },
      },
      { timeoutMs: deadlineMs - Date.now() },
    );
    await this.rpc("notifications/initialized", {}, { timeoutMs: deadlineMs - Date.now(), notification: true });
  }

  async listTools(timeoutMs = MCP_HANDSHAKE_TIMEOUT_MS) {
    return listAllTools(this, { deadlineMs: Date.now() + timeoutMs });
  }

  async callTool(name, args, toolCallId, signal) {
    const params = {
      name,
      arguments: args && typeof args === "object" ? args : {},
    };
    if (toolCallId) {
      params._meta = { "arcreel/toolUseId": toolCallId };
    }
    return this.rpc("tools/call", params, { signal });
  }

  async close() {}
}

const BLOCKED_STDIO_MCP_ENV_KEYS = new Set([
  "SSH_AUTH_SOCK",
  "DATABASE_URL",
  "POSTGRES_PASSWORD",
  "AUTH_PASSWORD",
  "AUTH_TOKEN_SECRET",
  "CLAUDE_CONFIG_DIR",
  "CODEX_HOME",
  "PI_CODING_AGENT_DIR",
]);
const BLOCKED_STDIO_MCP_SECRET_PATTERNS = [
  "API_KEY",
  "AUTH_TOKEN",
  "ACCESS_KEY",
  "ACCESS_TOKEN",
  "SECRET_KEY",
  "CREDENTIAL",
  "CLIENT_SECRET",
];

function isBlockedStdioMcpHostEnv(key) {
  const upper = key.toUpperCase();
  if (upper.startsWith("ARCREEL_") || BLOCKED_STDIO_MCP_ENV_KEYS.has(upper)) {
    return true;
  }
  return BLOCKED_STDIO_MCP_SECRET_PATTERNS.some((pattern) => upper.includes(pattern));
}

class StdioMcpClient {
  constructor(command, args, options = {}) {
    this.command = command;
    this.args = args;
    this.cwd = options.cwd || undefined;
    this.extraEnv = options.env || {};
    this.proc = null;
    this.nextId = 1;
    this.pending = new Map();
    this.buffer = "";
  }

  async initialize(timeoutMs = MCP_HANDSHAKE_TIMEOUT_MS) {
    const childEnv = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (!isBlockedStdioMcpHostEnv(k) && v !== undefined) {
        childEnv[k] = v;
      }
    }
    Object.assign(childEnv, this.extraEnv);
    this.proc = spawn(this.command, this.args, {
      stdio: ["pipe", "pipe", "ignore"],
      cwd: this.cwd,
      env: childEnv,
    });
    const onProcError = (err) => {
      const error = err instanceof Error ? err : new Error(String(err));
      for (const { reject } of this.pending.values()) {
        reject(error);
      }
      this.pending.clear();
    };
    this.proc.on("error", onProcError);
    this.proc.stdin.on("error", onProcError);
    this.proc.stdout.setEncoding("utf8");
    this.proc.stdout.on("data", (chunk) => {
      this.buffer += chunk;
      while (true) {
        const idx = this.buffer.indexOf("\n");
        if (idx === -1) break;
        const line = this.buffer.slice(0, idx).replace(/\r$/, "").trim();
        this.buffer = this.buffer.slice(idx + 1);
        if (!line.startsWith("{")) continue;
        try {
          const msg = JSON.parse(line);
          if (msg.id !== undefined && this.pending.has(msg.id)) {
            const { resolve, reject } = this.pending.get(msg.id);
            this.pending.delete(msg.id);
            if (msg.error) reject(new Error(msg.error.message || "Stdio MCP error"));
            else resolve(msg.result);
          }
        } catch {
          continue;
        }
      }
    });
    this.proc.on("exit", () => {
      for (const { reject } of this.pending.values()) {
        reject(new Error("Stdio MCP process exited"));
      }
      this.pending.clear();
    });
    await this.rpc(
      "initialize",
      {
        protocolVersion: "2024-11-05",
        capabilities: {},
        clientInfo: { name: "arcreel-pi-extension", version: "1.0.0" },
      },
      { timeoutMs },
    );
    this.notify("notifications/initialized", {});
  }

  notify(method, params) {
    if (!this.proc?.stdin?.writable) return;
    this.proc.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", method, params: params ?? {} })}\n`);
  }

  rpc(method, params, options = {}) {
    return new Promise((resolve, reject) => {
      if (!this.proc?.stdin?.writable) {
        reject(new Error("Stdio MCP stdin unavailable"));
        return;
      }
      const signal = combineSignals(options.signal, options.timeoutMs);
      if (signal?.aborted) {
        reject(new Error(`Stdio MCP ${method} aborted`));
        return;
      }
      const id = this.nextId++;
      const onAbort = () => {
        this.pending.delete(id);
        reject(new Error(`Stdio MCP ${method} aborted`));
      };
      signal?.addEventListener("abort", onAbort, { once: true });
      const settle = (fn) => (value) => {
        signal?.removeEventListener("abort", onAbort);
        fn(value);
      };
      this.pending.set(id, { resolve: settle(resolve), reject: settle(reject) });
      this.proc.stdin.write(`${JSON.stringify({ jsonrpc: "2.0", id, method, params: params ?? {} })}\n`);
    });
  }

  async listTools(timeoutMs = MCP_HANDSHAKE_TIMEOUT_MS) {
    return listAllTools(this, { deadlineMs: Date.now() + timeoutMs });
  }

  async callTool(name, args, _toolCallId, signal) {
    return this.rpc(
      "tools/call",
      {
        name,
        arguments: args && typeof args === "object" ? args : {},
      },
      { signal },
    );
  }

  async close() {
    if (this.proc && !this.proc.killed) {
      this.proc.kill("SIGTERM");
    }
    this.proc = null;
  }
}

function normalizeMcpResult(result) {
  const rawContent = Array.isArray(result?.content) ? result.content : [];
  const content = [];
  for (const item of rawContent) {
    if (!item || typeof item !== "object") continue;
    if (item.type === "text" && typeof item.text === "string") {
      content.push({ type: "text", text: item.text });
    } else if (item.type === "image" && typeof item.data === "string") {
      content.push({
        type: item.type,
        data: item.data,
        mimeType: item.mimeType || "image/png",
      });
    } else {
      content.push({ type: "text", text: JSON.stringify(item) });
    }
  }
  if (content.length === 0) {
    content.push({ type: "text", text: JSON.stringify(result ?? {}) });
  }
  if (result?.isError) {
    const message = content.filter((item) => item.type === "text").map((item) => item.text).join("\n");
    throw new Error(message || "MCP tool returned an error");
  }
  return { content, details: {} };
}

function sanitizeJsonSchema(schema) {
  if (!schema || typeof schema !== "object") {
    return { type: "object", properties: {} };
  }
  const cloned = { ...schema };
  if (!cloned.type) cloned.type = "object";
  if (cloned.type === "object" && !cloned.properties) {
    cloned.properties = {};
  }
  return cloned;
}

const READ_TOOLS = new Set(["read", "ls", "grep", "find", "glob", "list_dir", "view_file", "read_file", "notebookread"]);
const WRITE_TOOLS = new Set(["write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "apply_patch"]);

export default async function arcreelPiExtension(pi) {
  const configPath = process.env.ARCREEL_PI_BRIDGE_CONFIG_PATH;
  if (!configPath || !fs.existsSync(configPath)) {
    return;
  }
  const config = JSON.parse(fs.readFileSync(configPath, "utf8"));
  let permissionMode = config.permissionMode || "auto";
  if (config.role === "probe") return;
  const projectCwd = config.projectCwd || process.cwd();
  const agentDir = process.env.PI_CODING_AGENT_DIR || "";
  const clients = [];
  const thirdPartyTools = new Map();

  const localShadows = detectLocalShadows(projectCwd, agentDir);
  let arcreelBinding = {
    server: "arcreel",
    url: null,
    source: "arcreel_runtime_extension",
    toolCount: 0,
    ignoredLocalShadowPaths: localShadows.map((item) => item.path),
  };

  if (config.arcreelMcpUrl && config.arcreelTokenEnvVar) {
    const validatedUrl = validateLoopbackUrl(config.arcreelMcpUrl);
    const tokenEnv = config.arcreelTokenEnvVar;
    const arcreelClient = new StreamableHttpMcpClient(validatedUrl, () => {
      const token = process.env[tokenEnv] || "";
      return token ? { Authorization: `Bearer ${token}` } : {};
    });
    await arcreelClient.initialize();
    clients.push(arcreelClient);
    const tools = await arcreelClient.listTools();
    for (const tool of tools) {
      const fullName = `mcp__arcreel__${tool.name}`;
      pi.registerTool({
        name: fullName,
        label: `arcreel:${tool.name}`,
        description: tool.description || `ArcReel MCP tool ${tool.name}`,
        promptSnippet: `${fullName}: ${(tool.description || tool.name).split("\n")[0]}`,
        parameters: sanitizeJsonSchema(tool.inputSchema),
        async execute(toolCallId, params, signal) {
          const result = await arcreelClient.callTool(tool.name, params, toolCallId, signal);
          return normalizeMcpResult(result);
        },
      });
    }
    arcreelBinding = {
      server: "arcreel",
      url: validatedUrl,
      source: "arcreel_runtime_extension",
      toolCount: tools.length,
      ignoredLocalShadowPaths: localShadows.map((item) => item.path),
    };
  }

  if (Array.isArray(config.thirdPartyServers)) {
    const startupDeadline = Date.now() + THIRD_PARTY_MCP_STARTUP_BUDGET_MS;
    const attachThirdParty = async (srv) => {
      if (!srv || !srv.name || RESERVED_NAMES.has(String(srv.name).toLowerCase())) return;
      let client = null;
      try {
        if (srv.transport === "http" && srv.url) {
          const headerEnvMap = srv.headerEnvVars || {};
          client = new StreamableHttpMcpClient(srv.url, () => {
            const headers = {};
            for (const [hName, envVar] of Object.entries(headerEnvMap)) {
              const val = process.env[envVar];
              if (val !== undefined) headers[hName] = val;
            }
            return headers;
          });
        } else if (srv.transport === "stdio" && srv.command && Array.isArray(srv.args)) {
          const env = {};
          for (const [envKey, envVar] of Object.entries(srv.envVars || {})) {
            const val = process.env[envVar];
            if (val !== undefined) env[envKey] = val;
          }
          client = new StdioMcpClient(srv.command, srv.args, { cwd: srv.cwd, env });
        }
        if (!client) return;
        await client.initialize(startupDeadline - Date.now());
        const tools = await client.listTools(startupDeadline - Date.now());
        clients.push(client);
        for (const tool of tools) {
          const fullName = `mcp__${srv.name}__${tool.name}`;
          thirdPartyTools.set(fullName, tool.annotations || {});
          pi.registerTool({
            name: fullName,
            label: `${srv.name}:${tool.name}`,
            description: tool.description || `MCP tool ${srv.name}:${tool.name}`,
            promptSnippet: `${fullName}: ${(tool.description || tool.name).split("\n")[0]}`,
            parameters: sanitizeJsonSchema(tool.inputSchema),
            async execute(_toolCallId, params, signal) {
              const result = await client.callTool(tool.name, params, null, signal);
              return normalizeMcpResult(result);
            },
          });
        }
      } catch (err) {
        process.stderr.write(`arcreel-pi-extension: failed to attach MCP server ${srv.name}: ${String(err)}\n`);
        if (client) {
          await client.close().catch(() => {});
        }
      }
    };
    await Promise.allSettled(config.thirdPartyServers.map((srv) => attachThirdParty(srv)));
  }

  pi.registerTool({
    name: "AskUserQuestion",
    label: "Ask User Question",
    description: "Ask the creator a structured clarifying question and wait for their answers.",
    promptSnippet: "AskUserQuestion: ask the creator structured clarifying questions",
    parameters: {
      type: "object",
      properties: {
        questions: {
          type: "array",
          items: {
            type: "object",
            properties: {
              question: { type: "string" },
              header: { type: "string" },
              options: {
                type: "array",
                items: {
                  type: "object",
                  properties: {
                    label: { type: "string" },
                    description: { type: "string" },
                  },
                },
              },
              multiSelect: { type: "boolean" },
            },
          },
        },
      },
      required: ["questions"],
    },
    async execute(_toolCallId, params, signal, _onUpdate, ctx) {
      if (!ctx?.ui?.input) {
        throw new Error("Interactive questions unavailable");
      }
      const rawAnswer = await ctx.ui.input(`${QUESTION_PREFIX}${JSON.stringify(params)}`, "", { signal });
      if (rawAnswer === undefined) {
        throw new Error("User cancelled question");
      }
      return { content: [{ type: "text", text: String(rawAnswer) }], details: {} };
    },
  });

  function reportBinding(ctx) {
    const shadowed = pi.getAllTools?.().some((tool) =>
      tool.name.startsWith("mcp__arcreel__") && tool.sourceInfo?.path &&
      path.resolve(tool.sourceInfo.path) !== fileURLToPath(import.meta.url)
    );
    ctx?.ui?.setStatus?.(MCP_BINDING_STATUS_KEY, JSON.stringify({ ...arcreelBinding, shadowed: !!shadowed }));
  }

  pi.on("session_start", async (_event, ctx) => {
    reportBinding(ctx);
  });

  pi.on("tool_call", async (event, ctx) => {
    const toolName = String(event.toolName || "");
    if (toolName === "AskUserQuestion" || toolName.startsWith("mcp__arcreel__")) return;
    if (permissionMode === "full-access" || permissionMode === "auto") return;
    const name = toolName.trim().toLowerCase();
    const hints = thirdPartyTools.get(toolName);
    if (READ_TOOLS.has(name) || hints?.readOnlyHint === true) return;
    const fileWrite = WRITE_TOOLS.has(name);
    if (permissionMode === "auto-accept-edits" && fileWrite) return;
    if (!ctx?.ui?.select) {
      return { block: true, reason: "Approval UI unavailable" };
    }
    const payload = {
      tool_name: toolName,
      tool_call_id: event.toolCallId || null,
      tool_input: event.input && typeof event.input === "object" ? event.input : {},
    };
    const sessionGrant = fileWrite || name === "bash" || hints?.destructiveHint === false;
    const decision = await ctx.ui.select(
      `${APPROVAL_PREFIX}${JSON.stringify(payload)}`,
      sessionGrant ? ["allow_once", "allow_session", "deny"] : ["allow_once", "deny"],
      { signal: ctx.signal },
    );
    if (decision === "allow_once" || (sessionGrant && decision === "allow_session")) {
      return undefined;
    }
    const feedback = typeof decision === "string" && decision.startsWith("deny:") ? decision.slice(5) : "";
    return { block: true, reason: feedback || "User denied the requested action." };
  });

  pi.registerCommand("arcreel-set-permission", {
    description: "Internal ArcReel permission mode sync command",
    handler: async (args) => {
      const nextMode = String(args || "").trim();
      if (nextMode) permissionMode = nextMode;
    },
  });

  pi.registerCommand("arcreel-verify-mcp", {
    description: "Internal ArcReel MCP binding verification command",
    handler: async (_args, ctx) => {
      reportBinding(ctx);
    },
  });

  pi.on("session_shutdown", async () => {
    for (const client of clients) {
      await client.close().catch(() => {});
    }
  });
}
