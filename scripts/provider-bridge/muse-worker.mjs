import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { spawnMspConnection } from "@muse-code/sdk";

const replies = new Map();
let host = null;
let sessionId = null;
let activeTurnId = null;
let limits = null;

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

function museServeArgs({ readOnly, approvalMode, sandbox }) {
  const args = ["serve"];
  if (readOnly) {
    args.push("--disable-shell", "--disable-write", "--no-session-log");
  } else {
    args.push("--trust-workspace");
    if (approvalMode === "full" && !sandbox) args.push("--disable-sandbox");
  }
  return args;
}

async function openHost(p, { readOnly = false } = {}) {
  const env = { ...process.env, MUSE_NO_AUTO_UPDATE: "1" };
  delete env.META_API_KEY;
  const handshake = spawnMspConnection({
    command: p.binaryPath || "muse",
    args: [...(p.launchArgs || []), ...museServeArgs({ readOnly, approvalMode: p.approvalMode, sandbox: p.sandbox })],
    cwd: p.cwd || process.cwd(),
    env,
    shutdownTimeoutMs: 5000,
  });
  const connected = await handshake.initialize({
    clientInfo: { name: "agenthub", title: "AgentHub", version: "1.0" },
    capabilities: { requestedCapabilities: readOnly ? [] : ["sessionMcp"] },
  });
  return {
    connection: connected.connection,
    initializeResult: connected.initializeResult,
    close: () => handshake.close(),
  };
}

function bindConnectionHandlers(connection) {
  connection.onServerRequest(async (method, params) => {
    if (method === "approval/request") {
      const subject = params?.subject || {};
      const mappedName =
        subject.kind === "shell" || subject.kind === "command"
          ? "Bash"
          : subject.kind === "fileWrite" || subject.access === "write"
            ? "Write"
            : subject.kind === "fileEdit"
              ? "Edit"
              : params?.toolName || "Bash";
      const decision = await request("runtime.approvalRequest", {
        name: mappedName,
        args: { command: subject.command, file_path: subject.path, rawArgs: params?.rawArgs },
        allow_edits: false,
      });
      const allow = decision?.behavior === "allow";
      const choices = params?.availableChoices || [];
      const chosen =
        choices.find((c) => (allow ? c.decision === "approved" : c.decision === "denied" || c.decision === "abort")) ||
        choices[0];
      return {
        approvalId: params?.approvalId,
        requirementId: params?.currentRequirementId,
        choiceId: chosen?.choiceId,
        decision: allow ? "approved" : "denied",
      };
    }
    if (method === "userInput/request") {
      const questions = (params?.questions || []).map((q) => ({
        header: q.header || "Muse",
        question: q.question,
        options: (q.options || []).map((o) => ({ label: o.label, description: o.description })),
      }));
      const res = await request("runtime.userQuestion", { questions });
      const answers = res?.answers || {};
      return {
        userInputId: params?.userInputId,
        answers: Object.fromEntries(
          (params?.questions || []).map((q) => [q.id, [String(answers[q.question] || "")]]),
        ),
      };
    }
    throw new Error(`Unsupported Muse server request: ${method}`);
  });

  connection.onNotification((method, params) => {
    if (!params || typeof params !== "object") return;
    if (method === "item/delta") {
      const isThinking = params.field === "reasoning" || params.field === "summary";
      notify("runtime.event", {
        type: isThinking ? "thinking_delta" : "text_delta",
        itemId: params.itemId,
        text: String(params.delta || ""),
      });
    } else if (method === "item/started" || method === "item/updated" || method === "item/completed") {
      const item = params.item || params;
      if (item.kind === "subagent") {
        notify("runtime.event", {
          type: "subagent",
          subagentId: String(item.subagentId || item.itemId),
          title: String(item.objective || item.role || "Muse subagent"),
          status: item.status === "completed" || item.controlStatus === "resultReady" ? "completed" : item.status || "running",
          summary: item.result?.summary || item.finalSummary,
        });
      } else if (item.kind === "tool" || item.kind === "command" || item.tool || item.commandText) {
        const callId = String(item.itemId);
        if (method === "item/started") {
          notify("runtime.event", {
            type: "tool_call",
            callId,
            toolName: String(item.tool || (item.commandText ? "shell" : item.kind)),
            args: item.commandText ? { command: item.commandText } : item.args ? { raw: item.args } : {},
          });
        } else if (method === "item/updated" && item.visibleOutput) {
          notify("runtime.event", { type: "tool_output", callId, chunk: String(item.visibleOutput) });
        } else if (method === "item/completed") {
          notify("runtime.event", {
            type: "tool_result",
            callId,
            result: item.result?.text || item.result?.summary || item.visibleOutput || item.failureReason,
            isError: item.status === "failed" || Boolean(item.failureReason),
          });
        }
      }
    } else if (method === "todo/updated") {
      const items = params.items || [];
      notify("runtime.event", {
        type: "plan",
        steps: items.map((it, i) => ({ id: String(i), title: String(it.text || ""), status: String(it.status || "pending") })),
      });
    } else if (method === "tokenUsage/updated" && params.usage) {
      notify("runtime.event", { type: "usage", usage: params.usage });
    } else if (method === "subscriptionUsage/updated") {
      limits = params;
      notify("runtime.event", { type: "rate_limit", rateLimit: params });
    } else if (method === "turn/completed") {
      activeTurnId = null;
      if (params.terminal === "failed" || params.error) {
        notify("runtime.error", { message: `Muse turn failed: ${params.error?.message || params.reason || params.terminal}` });
      } else {
        notify("runtime.event", { type: "result", turnId: params.turnId, usage: params.usage || {} });
      }
    }
  });
}

async function ensureHost(p) {
  if (!host) {
    host = await openHost(p, { readOnly: false });
    bindConnectionHandlers(host.connection);
  }
  return host;
}

export function evaluateMuseAuth(account, models, env = process.env) {
  if (account && typeof account.authenticated === "boolean") return account.authenticated;
  if (account && (account.email || account.loggedIn)) return true;
  if (Array.isArray(models) && models.length > 0) return true;
  return Boolean(env.MUSE_API_KEY);
}

export async function buildMuseTurnPayload(p) {
  const prompt = p.instructions
    ? `<system_instructions>\n${p.instructions}\n</system_instructions>\n\n${p.prompt}`
    : p.prompt;
  const payload = {
    sessionId: p.threadId,
    prompt,
    modelId: p.model || undefined,
    reasoningEffort: p.effort || undefined,
  };
  const images = p.images || [];
  if (images.length > 0) {
    payload.images = [];
    for (const img of images) {
      payload.images.push({
        data: (await readFile(img.path)).toString("base64"),
        mimeType: img.mimeType,
      });
    }
  }
  return payload;
}

async function dispatch(method, p) {
  switch (method) {
    case "driver.probe": {
      const probeHost = await openHost(p, { readOnly: true });
      try {
        let account = null;
        try {
          account = await probeHost.connection.request("account/status", {});
        } catch {
          account = null;
        }
        let models = [];
        try {
          const res = await probeHost.connection.request("models/list", {});
          models = (res?.models || []).map((m) => ({
            id: m.id,
            name: m.displayName || m.name || m.id,
            supportsReasoning: Boolean(m.supportsReasoning || m.effortLevels?.length),
            effortLevels: Array.isArray(m.effortLevels) ? m.effortLevels :
              (m.supportsReasoning ? ["low", "medium", "high"] : undefined),
          }));
        } catch {
          models = [];
        }
        return {
          auth: {
            authenticated: evaluateMuseAuth(account, models),
            accountLabel: account?.email,
            authMethods: [{ id: "cli_login", kind: "cli_login", label: "Muse login" }],
          },
          models,
        };
      } finally {
        await probeHost.close();
      }
    }
    case "driver.usage":
      return limits;
    case "thread.ensure": {
      const h = await ensureHost(p);
      const approvalMode = p.approvalMode === "full" && !p.sandbox ? "allowAll" : "promptUnmatched";
      const permissionProfile = p.approvalMode === "full" && !p.sandbox ? ":unrestricted" : ":ask-me";
      const res = await h.connection.request("session/start", {
        workspaceRoot: p.cwd,
        modelId: p.model || undefined,
        approvalMode,
        permissionProfile,
        mcpServers: p.mcpServers || undefined,
      });
      sessionId = String(res?.session?.sessionId || res?.sessionId || randomUUID());
      return { id: sessionId };
    }
    case "thread.resume": {
      const h = await ensureHost(p);
      const res = await h.connection.request("session/resume", {
        sessionId: p.threadId,
        workspaceRoot: p.cwd,
      });
      sessionId = String(res?.session?.sessionId || p.threadId);
      return { id: sessionId };
    }
    case "thread.compact": {
      const h = await ensureHost(p);
      await h.connection.request("session/compact", { sessionId: p.threadId });
      return { id: p.threadId };
    }
    case "turn.start": {
      const h = await ensureHost(p);
      const res = await h.connection.request("turn/start", await buildMuseTurnPayload(p));
      activeTurnId = res?.turnId || null;
      return { turnId: activeTurnId };
    }
    case "turn.steer": {
      if (!host || !sessionId) throw new Error("No active Muse session");
      await host.connection.request("turn/steer", { sessionId, turnId: activeTurnId, prompt: p.text });
      return {};
    }
    case "turn.interrupt": {
      if (host && sessionId) {
        await host.connection.request("turn/interrupt", { sessionId, turnId: activeTurnId });
      }
      return {};
    }
    default:
      throw new Error(`Unknown Muse bridge method: ${method}`);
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
    send({ id: frame?.id, error: { code: -32000, message: `Muse bridge request failed: ${error.message}` } });
  }
});
lines.on("close", async () => {
  if (host) {
    try { await host.close(); } catch {}
  }
});
