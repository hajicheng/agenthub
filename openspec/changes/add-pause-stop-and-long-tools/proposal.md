# Pause, stop and long tools

Implement the complete approved detailed contract in `docs/architecture/19-pause-stop-and-long-tools.md` on top of Spec 18. Deliver safe stop barriers, durable pause/resume, edit/regenerate rollback, checkpoint tool inheritance, streaming bounded command logs, background command ownership and isolated Langfuse tracing.

Affected capabilities: runtime-guardrails, tools, stream-events, frontend, conversation-context, persistence, llm-observability. No new dependencies or changes to workspace/command approval policy.
