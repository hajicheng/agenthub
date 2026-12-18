import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { PassThrough } from "node:stream";
import { forkSession, getSessionInfo, query } from "@anthropic-ai/claude-agent-sdk";
import { createApprovalGate } from "./approvals.mjs";

const replies = new Map();
let current;
let inputs;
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
function userMessage(content) {
  return { type: "user", parent_tool_use_id: null, message: { role: "user", content } };
}
function baseOptions(p) {
  const flags = {};
  const argv = p.launchArgs || [];
  for (let i = 0; i < argv.length; i++) {
    const match = /^--([\w-]+)(?:=(.*))?$/.exec(argv[i]);
    if (!match) throw new Error("Invalid Claude CLI launch argument");
    flags[match[1]] = match[2] ?? (argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : null);
  }
  return { cwd: p.cwd, env: process.env, settingSources: [], strictMcpConfig: true,
    stderr: data => process.stderr.write(data),
    extraArgs: flags,
    ...(p.binaryPath ? { pathToClaudeCodeExecutable: p.binaryPath } : {}) };
}
async function runTurn(p) {
  const source = new PassThrough({ objectMode: true });
  inputs = source;
  const sandboxedShell = p.sandbox && process.platform !== "win32";
  const tools = ["Read", "Write", "Edit", "Glob", "Grep", "AskUserQuestion", "Agent"];
  if (!p.sandbox || sandboxedShell) tools.push("Bash");
  const approve = createApprovalGate(request);
  const options = {
    ...baseOptions(p), model: p.model || undefined, systemPrompt: p.instructions,
    ...(p.resume ? { resume: p.threadId } : { sessionId: p.threadId }),
    permissionMode: p.approvalMode === "full" && !p.sandbox ? "bypassPermissions" :
      p.approvalMode === "auto" ? "acceptEdits" : "default",
    allowDangerouslySkipPermissions: p.approvalMode === "full" && !p.sandbox,
    includePartialMessages: true, mcpServers: p.mcpServers,
    effort: p.effort ?? undefined, settings: { permissions: {
      blockReadsOutsideWorkingDirectories: true, blockWritesOutsideWorkingDirectories: true,
      blockFileToolReadsOutsideWorkingDirectories: true,
    } }, sandbox: sandboxedShell ? { enabled: true, allowUnsandboxedCommands: false } : undefined,
    tools,
    disallowedTools: p.sandbox && !sandboxedShell ? ["Bash", "PowerShell"] : ["PowerShell"],
    hooks: { PreToolUse: [{ hooks: [async (input) => {
      const decision = await approve(input.tool_use_id, input.tool_name, input.tool_input);
      return { hookSpecificOutput: { hookEventName: "PreToolUse", permissionDecision: decision.behavior,
        permissionDecisionReason: decision.message, updatedInput: decision.updatedInput } };
    }] }] },
    canUseTool: async (name, args, { toolUseID }) => approve(toolUseID, name, args),
  };
  const q = query({ prompt: source, options });
  current = q;
  try {
    const content = [{ type: "text", text: p.prompt }];
    for (const image of p.images || []) {
      content.push({ type: "image", source: { type: "base64", media_type: image.mimeType,
        data: image.data } });
    }
    source.write(userMessage(content));
    for await (const msg of q) {
      if (msg.type === "rate_limit_event") limits = msg.rate_limit_info;
      notify("runtime.event", msg);
      if (msg.type === "result") break;
    }
  } catch (error) {
    notify("runtime.error", { message: `Claude CLI turn failed: ${error.message}` });
  } finally {
    q.close();
    source.destroy();
    current = inputs = undefined;
  }
}
async function dispatch(method, p) {
  switch (method) {
    case "driver.probe": {
      const source = new PassThrough({ objectMode: true });
      const q = query({ prompt: source, options: baseOptions(p) });
      try {
        const [account, models, commands] = await Promise.all([q.accountInfo(), q.supportedModels(), q.supportedCommands()]);
        return { auth: { authenticated: [account.email, account.apiKeySource, account.tokenSource].some(v => v && v !== "none"),
          accountLabel: account.email, authMethods: [{ id: "cli", kind: "cli_login", label: "Claude login" }] },
          models: models.map((m) => {
            const supportsEffort = m.supportsEffort ?? m.supportsAdaptiveThinking;
            const effortLevels = m.supportedEffortLevels ??
              (supportsEffort ? ["low", "medium", "high", "max"] : undefined);
            return { id: m.value, name: m.displayName, supportsReasoning: Boolean(supportsEffort || effortLevels?.length),
              effortLevels };
          }), slashCommands: commands };
      } finally { q.close(); source.destroy(); }
    }
    case "driver.usage": return limits;
    case "thread.ensure": return { id: randomUUID() };
    case "thread.resume":
      if (!await getSessionInfo(p.threadId, { dir: p.cwd })) throw new Error("Claude session unavailable");
      return { id: p.threadId };
    case "thread.fork": return forkSession(p.threadId, { dir: p.cwd, upToMessageId: p.targetTurnId });
    case "thread.compact": {
      const q = query({ prompt: "/compact", options: { ...baseOptions(p), resume: p.threadId, tools: [] } });
      try {
        for await (const msg of q) {
          if (msg.type === "result" && msg.is_error) throw new Error("Compaction failed");
        }
        return {};
      } finally { q.close(); }
    }
    case "turn.start":
      if (current) throw new Error("Claude session already running");
      void runTurn(p).catch(error => notify("runtime.error", { message: `Claude CLI initialization failed: ${error.message}` }));
      return {};
    case "turn.steer":
      if (!inputs) throw new Error("No active Claude turn");
      inputs.write(userMessage([{ type: "text", text: p.text }, ...(p.images || []).map(image => ({
        type: "image", source: { type: "base64", media_type: image.mimeType, data: image.data },
      }))]));
      return {};
    case "turn.interrupt":
      await current?.interrupt();
      return {};
    default: throw new Error("Unknown provider bridge method");
  }
}
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
lines.on("line", async line => {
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
    send({ id: frame?.id, error: { code: -32000, message: `Claude bridge request failed: ${error.message}` } });
  }
});
lines.on("close", () => { current?.close(); inputs?.destroy(); });
