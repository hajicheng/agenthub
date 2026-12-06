import { createInterface } from "node:readline";

const endpoint = process.env.AGENTHUB_MCP_URL;
const token = process.env.AGENTHUB_MCP_TOKEN;
const url = new URL(endpoint);
if (url.protocol !== "http:" || url.hostname !== "127.0.0.1") {
  throw new Error("AgentHub MCP requires a loopback endpoint");
}
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
for await (const line of lines) {
  const frame = JSON.parse(line);
  const response = await fetch(url, {
    method: "POST", redirect: "error",
    headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
    body: JSON.stringify(frame),
  });
  if (!response.ok) throw new Error(`MCP request failed (${response.status})`);
  if (response.status !== 202) process.stdout.write(JSON.stringify(await response.json()) + "\n");
}
