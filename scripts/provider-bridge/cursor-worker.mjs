import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { createRequire } from "node:module";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { homedir } from "node:os";

const requireSdk = createRequire(import.meta.url);
const replies = new Map();
const agents = new Map();
let activeRun = null;
let limits = null;
let cachedSdk = null;

const USAGE_LIMIT_CODE = /^(?:resource_exhausted|rate_limited(?:_changeable)?|\w*_usage_limit|\w*_rate_limit(?:_exceeded)?)$/i;

function send(frame) {
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...frame }) + "\n");
}
function notify(method, params) {
  send({ method, params });
}
function request(method, params) {
  const id = randomUUID();
  return new Promise((resolve, reject) => {
    replies.set(id, { resolve, reject });
    send({ id, method, params });
  });
}

function loadCursorSdk() {
  if (!cachedSdk) cachedSdk = requireSdk("@cursor/sdk");
  return cachedSdk;
}

export function isRateLimitError(cause) {
  if (!cause || typeof cause !== "object") return false;
  const code = cause.code;
  return (
    cause.name === "RateLimitError" ||
    cause.status === 429 ||
    (typeof code === "string" && USAGE_LIMIT_CODE.test(code))
  );
}

async function discoverSkills(cwd) {
  const skills = [];
  const roots = [
    { dir: join(cwd, ".cursor", "skills"), source: "workspace" },
    { dir: join(process.env.HOME || process.env.USERPROFILE || homedir(), ".cursor", "skills"), source: "user" },
  ];
  for (const { dir, source } of roots) {
    let entries;
    try {
      entries = await readdir(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      const skillFile = join(dir, entry.name, "SKILL.md");
      try {
        const content = await readFile(skillFile, "utf8");
        const descMatch = /^description:\s*(.+)$/m.exec(content);
        skills.push({ name: entry.name, description: descMatch ? descMatch[1].trim() : undefined, source });
      } catch {
        continue;
      }
    }
  }
  return skills;
}

function makeClient(p) {
  const sdk = loadCursorSdk();
  const opts = {};
  if (process.env.CURSOR_API_KEY) opts.apiKey = process.env.CURSOR_API_KEY;
  if (p.binaryPath) opts.binaryPath = p.binaryPath;
  return new sdk.Cursor(opts);
}

function emitDelta(update) {
  if (!update || typeof update !== "object") return;
  const t = update.type;
  if (t === "text_delta" && update.text) {
    notify("runtime.event", { type: "text_delta", text: update.text });
  } else if (t === "thinking_delta" && update.text) {
    notify("runtime.event", { type: "thinking_delta", text: update.text });
  } else if (t === "tool_call_started") {
    notify("runtime.event", {
      type: "tool_call",
      callId: String(update.callId || update.id || randomUUID()),
      toolName: String(update.toolName || update.tool || "tool"),
      args: update.args && typeof update.args === "object" ? update.args : {},
    });
  } else if (t === "shell_output_delta" && update.output) {
    notify("runtime.event", {
      type: "tool_output",
      callId: String(update.callId || update.id || ""),
      chunk: String(update.output),
    });
  } else if (t === "tool_call_completed") {
    notify("runtime.event", {
      type: "tool_result",
      callId: String(update.callId || update.id || ""),
      result: update.result ?? update.output,
      isError: Boolean(update.isError || update.error),
    });
  } else if (t === "nested_task") {
    notify("runtime.event", {
      type: "subagent",
      subagentId: String(update.taskId || update.id || randomUUID()),
      title: String(update.title || update.description || "Cursor task"),
      status: String(update.status || "running"),
      summary: typeof update.summary === "string" ? update.summary : undefined,
    });
  } else if (t === "token_delta" && update.usage) {
    notify("runtime.event", { type: "usage", usage: update.usage });
  }
}

export async function buildCursorMessage(p) {
  const text = p.instructions
    ? `<system_instructions>\n${p.instructions}\n</system_instructions>\n\n${p.prompt}`
    : p.prompt;
  const images = p.images || [];
  if (images.length === 0) return text;
  const content = [{ type: "text", text }];
  for (const image of images) {
    content.push({
      type: "image",
      data: (await readFile(image.path)).toString("base64"),
      mimeType: image.mimeType,
    });
  }
  return { role: "user", content };
}

let cachedModels = [];
let modelCatalogExpiresAt = 0;

async function modelCatalog(cursor, { refresh = false } = {}) {
  if (!refresh && modelCatalogExpiresAt > Date.now()) return cachedModels;
  try {
    const list = await cursor.listModels?.();
    const models = list?.models ?? list;
    cachedModels = Array.isArray(models) ? models : [];
    modelCatalogExpiresAt = Date.now() + 60_000;
    return cachedModels;
  } catch {
    return [];
  }
}

function effortParameter(model) {
  return model?.parameters?.find(({ id }) =>
    /^(?:reasoning(?:[_-]?effort)?|effort|thinking(?:[_-]?level)?)$/i.test(id));
}

function effortLevels(model) {
  if (Array.isArray(model.effortLevels)) return model.effortLevels;
  return effortParameter(model)?.values?.map((option) => option.value);
}

export async function selectedModel(cursor, p) {
  if (!p.model) return undefined;
  const selection = { id: p.model };
  if (!p.effort) return selection;
  const model = (await modelCatalog(cursor)).find((item) => item.id === p.model || item.aliases?.includes(p.model));
  if (model && effortLevels(model)?.includes(p.effort)) {
    selection.params = [{ id: effortParameter(model)?.id || "reasoningEffort", value: p.effort }];
  }
  return selection;
}

async function runTurn(p) {
  const cursor = makeClient(p);
  const model = await selectedModel(cursor, p);
  let agent = agents.get(p.threadId);
  if (!agent) {
    if (p.resume && typeof cursor.getAgent === "function") {
      try {
        agent = await cursor.getAgent(p.threadId, { local: { cwd: p.cwd } });
      } catch {}
    }
    if (!agent) {
      agent = await cursor.createAgent({
        model,
        local: { cwd: p.cwd, sandboxOptions: { enabled: Boolean(p.sandbox) } },
      });
    }
    agents.set(p.threadId, agent);
  }
  const sendOpts = {
    model,
    mcpServers: p.mcpServers || undefined,
    local: { force: p.approvalMode === "full" && !p.sandbox },
    onDelta: emitDelta,
    onApproval: async (req) => {
      const decision = await request("runtime.approvalRequest", {
        name: req.toolName || req.kind || "Bash",
        args: req.args || { command: req.command, file_path: req.path },
        allow_edits: false,
      });
      return decision?.behavior === "allow";
    },
    onQuestion: async (req) => {
      const res = await request("runtime.userQuestion", { questions: req.questions || [] });
      return res?.answers || {};
    },
  };
  try {
    const message = await buildCursorMessage(p);
    const run = await agent.send(message, sendOpts);
    activeRun = run;
    const result = await run.wait();
    if (result?.usage) {
      notify("runtime.event", { type: "usage", usage: result.usage });
    }
    notify("runtime.event", { type: "result", turnId: run.runId || result?.runId, usage: result?.usage || {} });
  } catch (error) {
    if (isRateLimitError(error)) {
      limits = { rateLimited: true, code: error.code || "RATE_LIMITED", message: error.message };
      notify("runtime.event", { type: "rate_limit", rateLimit: limits });
    }
    notify("runtime.error", { message: `Cursor turn failed: ${error.message || String(error)}` });
  } finally {
    activeRun = null;
  }
}

async function dispatch(method, p) {
  switch (method) {
    case "driver.probe": {
      const cursor = makeClient(p);
      let auth = { authenticated: false, authMethods: [{ id: "cli_login", kind: "cli_login", label: "Cursor login" }] };
      try {
        if (typeof cursor.authStatus === "function") {
          const st = await cursor.authStatus();
          auth = {
            authenticated: Boolean(st?.authenticated || st?.loggedIn || process.env.CURSOR_API_KEY),
            accountLabel: st?.email || st?.user?.email,
            authMethods: [{ id: "cli_login", kind: "cli_login", label: "Cursor login" }],
          };
        } else if (process.env.CURSOR_API_KEY) {
          auth.authenticated = true;
        }
      } catch {
        auth.authenticated = Boolean(process.env.CURSOR_API_KEY);
      }
      const models = (await modelCatalog(cursor, { refresh: true })).map((m) => ({
        id: m.id || m.name,
        name: m.displayName || m.name || m.id,
        isDefault: Boolean(m.isDefault),
        effortLevels: effortLevels(m),
      }));
      const skills = p.cwd ? await discoverSkills(p.cwd) : [];
      return { auth, models, skills };
    }
    case "driver.usage":
      return limits;
    case "thread.ensure": {
      const cursor = makeClient(p);
      const agent = await cursor.createAgent({
        model: await selectedModel(cursor, { model: p.model }),
        local: { cwd: p.cwd, sandboxOptions: { enabled: Boolean(p.sandbox) } },
      });
      const id = String(agent.id || randomUUID());
      agents.set(id, agent);
      return { id };
    }
    case "thread.resume": {
      if (agents.has(p.threadId)) return { id: p.threadId };
      const cursor = makeClient(p);
      if (typeof cursor.getAgent === "function") {
        const agent = await cursor.getAgent(p.threadId, { local: { cwd: p.cwd } });
        if (agent) {
          agents.set(p.threadId, agent);
          return { id: p.threadId };
        }
      }
      throw new Error("Cursor session unavailable");
    }
    case "thread.rollback": {
      let agent = agents.get(p.threadId);
      if (!agent) {
        const cursor = makeClient(p);
        if (typeof cursor.getAgent === "function") {
          agent = await cursor.getAgent(p.threadId, { local: { cwd: p.cwd } });
          if (agent) agents.set(p.threadId, agent);
        }
      }
      if (!agent || typeof agent.rewindAfterRun !== "function") {
        throw new Error("Cursor rollback unavailable for this session");
      }
      await agent.rewindAfterRun(p.targetTurnId);
      return { id: p.threadId };
    }
    case "turn.start":
      if (activeRun) throw new Error("Cursor session already running");
      void runTurn(p).catch((error) => notify("runtime.error", { message: `Cursor turn failed: ${error.message}` }));
      return {};
    case "turn.steer":
      if (!activeRun || typeof activeRun.steer !== "function") throw new Error("No active Cursor turn");
      await activeRun.steer(p.text);
      return {};
    case "turn.interrupt":
      if (activeRun && typeof activeRun.cancel === "function") await activeRun.cancel();
      return {};
    default:
      throw new Error(`Unknown Cursor bridge method: ${method}`);
  }
}

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
lines.on("line", async (line) => {
  if (!line.trim()) return;
  let frame;
  try {
    frame = JSON.parse(line);
    if (!frame.method) {
      const pending = replies.get(frame.id);
      replies.delete(frame.id);
      if (frame.error) pending?.reject(new Error("Runtime request rejected"));
      else pending?.resolve(frame.result);
      return;
    }
    send({ id: frame.id, result: await dispatch(frame.method, frame.params || {}) });
  } catch (error) {
    send({ id: frame?.id, error: { code: -32000, message: `Cursor bridge request failed: ${error.message}` } });
  }
});
lines.on("close", async () => {
  if (activeRun && typeof activeRun.cancel === "function") {
    try { await activeRun.cancel(); } catch {}
  }
  for (const agent of agents.values()) {
    if (typeof agent.close === "function") {
      try { await agent.close(); } catch {}
    }
  }
});
