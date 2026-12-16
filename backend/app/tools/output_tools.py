import asyncio
import time
from inspect import isawaitable

from jsonschema import Draft202012Validator

from app.runner.delegated_tasks import acknowledge_summary, cleanup_task, task_status
from app.services import agent_output_service as outputs
from app.services.schema_validation import submit_output
from app.tools.types import ToolContext, ToolDefinition, ToolResult

ID = {"type": "string", "minLength": 1}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}


def _tool(name, description, properties, handler, required=()):
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    validator = Draft202012Validator(schema)

    async def execute(args: dict, ctx: ToolContext) -> ToolResult:
        if error := next(validator.iter_errors(args), None):
            return ToolResult(False, error=f"{error.json_path}: {error.message}"[:2000])
        start = time.monotonic()
        value = handler(args, ctx)
        if isawaitable(value):
            value = await value
        if name == "read_agent_output" and "runId" in args and args.get("view", "summary") == "summary":
            if not args.get("textOffset") and not value.get("structuredOutputText"):
                acknowledge_summary(value, ctx)
        if ctx.observation:
            metadata = ctx.observation.extra_metadata
            metadata.update(target_run_id=value.get("runId") or value.get("childRunId") or args.get("runId"),
                            view=args.get("view", "summary" if name == "read_agent_output" else name),
                            returned_bytes=outputs.byte_size(value),
                            truncated=bool(value.get("note") or value.get("nextCursor") or value.get("textTruncated") or
                                           value.get("structuredOutputTruncated") or value.get("artifactsTruncated")))
            if name == "wait_agent_run":
                metadata.update(wait_duration_ms=int((time.monotonic() - start) * 1000), timed_out=value["timedOut"])
        return ToolResult(True, value=value)

    return ToolDefinition(name, description, schema, execute, replay_policy="safe")


async def _read_output(args, ctx):
    if args.get("view") == "diff":
        return await asyncio.to_thread(outputs.read_output, args, ctx)
    return outputs.read_output(args, ctx)


def output_tools() -> list[ToolDefinition]:
    return [
        _tool("list_agent_runs", "Discover runs in the current or specified local conversation. Use nextCursor to page.",
              {"conversationId": ID, "parentRunId": ID, "agentId": ID, "limit": LIMIT, "cursor": ID,
               "states": {"type": "array", "items": {"type": "string", "enum": [
                   "running", "waiting_signal", "paused", "complete", "failed", "aborted", "interrupted"]}}},
              outputs.list_runs),
        _tool("read_agent_output", "Read by runId or conversationId. Start with summary. For messages/activity "
              "use beforeCursor=nextCursor or afterCursor=start then afterCursor=nextCursor. Continue with the same "
              "view, messageId and textOffset. For worktree diff use runId and textOffset. For large JSON use structuredOutputMessageId as messageId.",
              {"runId": ID, "conversationId": ID,
               "view": {"type": "string", "enum": ["summary", "messages", "activity", "diff"], "default": "summary"},
               "limit": LIMIT, "beforeCursor": ID, "afterCursor": ID, "messageId": ID,
               "textOffset": {"type": "integer", "minimum": 0, "default": 0},
               "maxCharsPerItem": {"type": "integer", "minimum": 100, "maximum": 20000, "default": 500}},
              _read_output),
        _tool("wait_agent_run", "Wait for another run to finish or submit output without polling.",
              {"runId": ID, "timeoutMs": {"type": "integer", "minimum": 1000, "maximum": 45000, "default": 30000},
               "untilOutput": {"type": "boolean", "default": False}}, outputs.wait_agent_run, ["runId"]),
        _tool("task_status", "Inspect a delegated task after notification and acknowledge its result.",
              {"taskId": ID}, task_status, ["taskId"]),
        _tool("worktree_cleanup", "Remove a settled delegated checkout and keep its branch.",
              {"taskId": ID}, cleanup_task, ["taskId"]),
        _tool("task_cancel", "Cancel a task delegated by this parent and dispose of pending notifications.",
              {"taskId": ID}, lambda args, ctx: task_status(args, ctx, cancel=True), ["taskId"]),
        _tool("submit_output", "Submit JSON matching this run's outputSchema (up to 200 KB). Correct any reported errors.",
              {"output": {}}, submit_output, ["output"]),
    ]
