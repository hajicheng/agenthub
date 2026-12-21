import asyncio
import json

import pytest

from app.db.client import close_db, db_read, db_tx, init_db
from app.services import context_compaction_service as memory
from app.services.conversation_context import build_history_for
from app.tools.registry import tool_registry
from app.tools.types import ToolContext


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setattr("app.services.settings_service.sync_companion_runtime", lambda _: None)
    monkeypatch.setattr(memory, "get_effective_api_key", lambda _: None)
    monkeypatch.setenv("AGENTHUB_SUMMARY_PROVIDER", "local")
    close_db()
    init_db(":memory:")
    with db_tx() as db:
        for cid in ("c", "other"):
            db.execute("INSERT INTO conversations(id,title,mode,agent_ids,created_at,updated_at) VALUES (?,'Chat','group','[]',1,1)", (cid,))
        db.execute("UPDATE agents SET name='Same' WHERE id IN ('ag_pm','ag_reviewer')")
        db.execute("INSERT INTO agent_runs(id,conversation_id,agent_id,status,state,started_at) VALUES ('r','c','ag_pm','running','running',1)")
    yield ToolContext("c", ".", "ag_pm", "r", asyncio.Event())
    close_db()


def add(mid, text, agent=None, cid="c", status="complete", run=None):
    parts = [{"type": "text", "content": text}, {"type": "thinking", "content": "私密 hidden"},
             {"type": "tool_result", "result": "hidden"}]
    with db_tx() as db:
        db.execute("""INSERT INTO messages(id,conversation_id,role,agent_id,parts,status,run_id,created_at)
                      VALUES(?,?,?,?,?,?,?,100)""", (mid, cid, "agent" if agent else "user", agent, json.dumps(parts), status, run))


def seed():
    add("m1", "数据库如何选？")
    add("m2", "建议 PostgreSQL", "ag_pm")
    add("m3", "建议 SQLite", "ag_reviewer")
    add("m4", "我决定使用 SQLite")
    add("m5", "已收到", "ag_pm")
    add("m6", "下一步")
    add("m7", "最近原话", "ag_reviewer")


async def test_shared_summary_attribution_and_incremental_boundary(chat):
    seed()
    result = await memory.compact_conversation("c")
    assert result["message"]["role"] == "system"
    summary = result["summary"]
    assert summary["coveredUntilMessageId"] == "m5"
    assert summary["sourceMessageCount"] == 5
    assert all(s in summary["summary"] for s in ("m2", "m3", "ag_pm", "ag_reviewer", "Same", "SQLite", "user"))
    assert "hidden" not in summary["summary"] and "最近原话" not in summary["summary"]
    history = build_history_for(conversation_id="c", current_agent_id="ag_pm", after_created_at=100,
                                after_message_id="m5")
    assert [m["content"] for m in history] == ["下一步", "[Same (ag_reviewer)]: 最近原话"]
    add("m8", "改用 MySQL")
    add("m9", "收到", "ag_pm")
    second = (await memory.compact_conversation("c"))["summary"]
    assert second["sourceMessageCount"] == 7
    assert second["summary"].count("m2") == 1 and "最近原话" in second["summary"]
    with db_read() as db:
        assert db.execute("SELECT count(*) FROM messages WHERE role!='system'").fetchone()[0] == 9


async def test_history_search_and_neighbors(chat):
    seed()
    add("private", "SQLite", cid="other")
    add("partial", "SQLite", status="streaming")
    with db_tx() as db:
        db.execute("""INSERT INTO agent_runs(id,conversation_id,agent_id,status,state,started_at,parent_run_id)
                      VALUES ('child','c','ag_pm','complete','complete',1,'r')""")
    add("child_msg", "SQLite", "ag_pm", run="child")
    await memory.compact_conversation("c")

    async def search(**args):
        result = await tool_registry.execute("search_chat_history", args, chat)
        assert result.ok, result.error
        assert "hidden" not in str(result.value)
        return [m["messageId"] for m in result.value["hits"]]

    assert await search(keywords=["SQLite"], order="newest") == ["m4", "m3"]
    assert await search(keywords=["SQLite"], role="user") == ["m4"]
    assert await search(keywords=["建议"], agentId="ag_pm") == ["m2"]
    assert await search(keywords=["私密"]) == []
    assert await search(messageId="m3", before=1, after=1) == ["m2", "m3", "m4"]
    assert not (await tool_registry.execute("search_chat_history", {"keywords":["test"], "conversationId":"other"}, chat)).ok


async def test_auto_prefix_retains_recent_turn_and_coalesces(chat, monkeypatch):
    monkeypatch.setenv("AGENTHUB_HISTORY_TOKENS", "1024")
    add("q", "请用 SQLite " + "x" * 1600)
    add("a", "建议 " + "a" * 1700, "ag_pm")
    add("q2", "最新提问")
    add("a2", "最新回答", "ag_reviewer")
    add("q3", "继续")
    results = await asyncio.gather(*(memory.compact_conversation("c", trigger="q3") for _ in range(2)))
    assert sum(bool(result) for result in results) == 1
    summary = memory.get_latest_context_summary("c")
    assert summary["coveredUntilMessageId"] == "a"
    assert "最新回答" not in summary["summary"]
    assert "SQLite" in summary["summary"]
    assert len(summary["summary"]) <= 12000


async def test_remote_citations_and_safe_degradation(chat, monkeypatch):
    from types import SimpleNamespace
    seed()
    monkeypatch.setenv("AGENTHUB_SUMMARY_PROVIDER", "openai")
    monkeypatch.setattr(memory, "get_effective_api_key", lambda _: "fixture")
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            payload = json.loads(kwargs["messages"][1]["content"])
            calls.append(payload)
            items = [{"messageId": "m2", "kind": "decision", "quote": "建议 PostgreSQL"},
                     {"messageId": "m4", "kind": "decision", "quote": "我决定使用 SQLite"}]
            if len(calls) > 1:
                items = [{"messageId": "m6", "kind": "decision", "quote": "invented quote"}]
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(
                content=json.dumps({"items":items})))])

    monkeypatch.setattr(memory, "AsyncOpenAI", Client)
    summary = (await memory.compact_conversation("c"))["summary"]
    assert summary["modelProvider"] == "openai"
    by_id = {item["messageId"]: item for item in json.loads(summary["summary"])}
    assert by_id["m2"]["kind"] == "suggestion" and by_id["m2"]["agentId"] == "ag_pm"
    assert by_id["m4"]["kind"] == "decision" and "agentId" not in by_id["m4"]
    assert "hidden" not in str(calls)
    add("m8", "继续")
    second = (await memory.compact_conversation("c"))["summary"]
    assert [item["messageId"] for item in calls[-1]["new"]] == ["m6", "m7"]
    assert calls[-1]["previous"] and second["modelProvider"] is None
    assert "invented quote" not in second["summary"] and "最近原话" in second["summary"]


async def test_mcp_lookup_and_short_search_exclude_private_parts(chat):
    from app.services.provider_mcp import AgentHubLocalMcpServer
    from app.services.search_service import search_messages
    seed()
    assert not search_messages(query="私密", fallback="like")["hits"]
    assert "hidden" not in str(search_messages(query="建议", fallback="like"))
    server = AgentHubLocalMcpServer(chat, None, lambda *a, **k: None, allow_chat_history=True)
    result = await server.call("search_chat_history", {"keywords":["SQLite", "建议"], "match":"all"})
    assert not result["isError"]
    assert [hit["messageId"] for hit in json.loads(result["content"][0]["text"])["hits"]] == ["m3"]
    assert "search_chat_history" not in AgentHubLocalMcpServer(
        chat, None, lambda *a, **k: None, allow_chat_history=False).tools


async def test_old_prefix_changes_abort_write(chat, monkeypatch):
    seed()
    original = memory._summarize

    async def change(*args):
        with db_tx() as db:
            db.execute("DELETE FROM messages WHERE id='m2'")
        return await original(*args)

    monkeypatch.setattr(memory, "_summarize", change)
    with pytest.raises(ValueError, match="changed"):
        await memory.compact_conversation("c")
    assert memory.get_latest_context_summary("c") is None


async def test_pins_mentions_and_provider_scope(chat):
    from app.services.conversation_context import get_pinned_messages_block
    seed()
    with db_tx() as db:
        db.execute("""UPDATE messages SET mentioned_agent_ids='["ag_reviewer"]',parent_message_id='m2'
                      WHERE id='m4'""")
        db.execute("""UPDATE conversations SET pinned_message_ids='["m2"]' WHERE id='c'""")
        db.execute("""INSERT INTO provider_instances(id,driver_kind,display_name,created_at,updated_at)
                      VALUES ('test','codex','test',1,1)""")
        for scope in ("conversation", "delegate:child"):
            db.execute("""INSERT INTO provider_sessions(id,conversation_id,agent_id,provider_instance_id,
                driver_kind,continuation_key,native_thread_id,workspace_cwd,created_at,updated_at,session_scope_key)
                VALUES (?,'c','ag_pm','test','codex','key','thread','.',1,1,?)""", (scope, scope))
    result = await memory.compact_conversation("c")
    entry = next(e for e in json.loads(result["summary"]["summary"]) if e["messageId"] == "m4")
    assert entry["role"] == "user" and "agentId" not in entry
    assert entry["mentionedAgentIds"] == ["ag_reviewer"] and entry["replyToMessageId"] == "m2"
    pin = get_pinned_messages_block("c")
    assert "Same (ag_pm) m2" in pin and "PostgreSQL" in pin
    with db_read() as db:
        assert [r[0] for r in db.execute("SELECT session_scope_key FROM provider_sessions")] == ["delegate:child"]


async def test_long_quote_can_be_paged_by_source(chat):
    add("long", "x" * 1600 + "最后一句", "ag_reviewer")
    first = await tool_registry.execute("search_chat_history", {"messageId": "long"}, chat)
    hit = first.value["hits"][0]
    assert hit["truncated"] and hit["nextTextOffset"] == 1600
    second = await tool_registry.execute("search_chat_history",
                                         {"messageId": "long", "textOffset": hit["nextTextOffset"]}, chat)
    last = second.value["hits"][0]
    assert last["snippet"] == "最后一句" and last["nextTextOffset"] is None
    with db_tx() as db:
        db.execute("UPDATE messages SET parts=json_insert(parts,'$[#]',json(?)) WHERE id='long'",
                   (json.dumps({"type": "code", "language": "py", "content": "print(123)"}),))
    code = await tool_registry.execute("search_chat_history", {"messageId": "long", "textOffset": 1600}, chat)
    assert "print(123)" in code.value["hits"][0]["snippet"] and "hidden" not in str(code.value)


def configure_compaction(**settings):
    from app.services.settings_service import update_app_settings
    update_app_settings({"guardrailsConfig": {"compaction": settings}})


@pytest.mark.parametrize("provider", ["deepseek", "openai", "anthropic", "volcano-ark"])
async def test_configured_model_for_both_paths(chat, monkeypatch, provider):
    from types import SimpleNamespace

    monkeypatch.setenv("AGENTHUB_HISTORY_TOKENS", "1024")
    monkeypatch.setenv("AGENTHUB_SUMMARY_MODEL", "ignored-environment-model")
    monkeypatch.setattr(memory, "get_effective_api_key", lambda p: "test" if p == provider else None)
    calls = []

    class Model:
        def __init__(self, **kwargs):
            self.messages = self
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append(kwargs)
            source = json.loads(kwargs["messages"][-1]["content"])["new"][-1]
            content = json.dumps({"items": [{"messageId": source["messageId"], "kind": "result",
                                             "quote": source["text"][:10]}]})
            if provider == "anthropic":
                return SimpleNamespace(usage=None, content=[SimpleNamespace(type="text", text=content)])
            return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    monkeypatch.setattr(memory, "AsyncAnthropic" if provider == "anthropic" else "AsyncOpenAI", Model)
    add("a", "question")
    add("b", "a" * 1510, "ag_pm")
    add("c", "second question")
    add("d", "second answer", "ag_reviewer")
    add("e", "continue")
    configure_compaction(provider=provider, model="selected", maxTokens=500, fallbackLocal=False)
    assert await memory.compact_conversation("c", trigger="e") is None
    assert not calls
    configure_compaction(provider=provider, model="selected", maxTokens=500, thresholdPercent=45, fallbackLocal=False)
    first = await memory.compact_conversation("c", trigger="e")
    second = await memory.compact_conversation("c")
    assert len(calls) == 2
    for call, result in zip(calls, [first, second]):
        assert call["model"] == "selected" and call["max_tokens"] == 500
        assert result["summary"]["modelProvider"] == provider
        assert result["summary"]["tokenEstimate"] <= 500


async def test_disabled_fallback_keeps_old_summary_and_retryable_input(chat, monkeypatch):
    seed()
    original = (await memory.compact_conversation("c"))["summary"]
    monkeypatch.setenv("AGENTHUB_HISTORY_TOKENS", "1024")
    for i in range(12):
        add(f"long-{i}", "y" * 410, "ag_pm")
    add("next", "next")
    add("trigger", "continue")
    configure_compaction(provider="openai", model="unavailable", maxTokens=500, fallbackLocal=False)
    assert await memory.compact_conversation("c", trigger="trigger") is None
    with pytest.raises(ValueError, match="摘要模型"):
        await memory.compact_conversation("c")
    assert memory.get_latest_context_summary("c") == original
    configure_compaction(provider="openai", model="unavailable", maxTokens=500, fallbackLocal=True)
    retried = await memory.compact_conversation("c", trigger="trigger")
    assert retried["summary"]["modelProvider"] is None
    assert retried["summary"]["coveredUntilMessageId"] == "long-11"
    assert len(retried["summary"]["summary"]) <= 1500


@pytest.mark.parametrize("saved_tools", [[], ["search_chat_history", "fs_list"]])
def test_custom_agent_search_is_built_in_for_ordinary_chat_only(chat, saved_tools):
    from app.runner.agent_runner import agent_runner

    def build(isolated):
        return agent_runner._build_adapter_input(
            run_id="r", conversation_id="c", trigger_message_id="q", prompt="question",
            agent={"id": "ag_pm", "adapterName": "custom", "isBuiltin": False, "systemPrompt": "test"},
            workspace={"mode": "local", "rootPath": "."}, attachments=[], tool_names=saved_tools,
            isolated=isolated,
        )

    ordinary, isolated = build(False), build(True)
    assert ordinary.tool_names.count("search_chat_history") == 1
    assert "search_chat_history" in ordinary.system_prompt
    assert "search_chat_history" not in isolated.tool_names
    assert "search_chat_history" not in isolated.system_prompt
    assert set(ordinary.tool_names) - {"search_chat_history"} == set(isolated.tool_names)
