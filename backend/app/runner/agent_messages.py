import json
from uuid import uuid4

from app.db.client import db_tx
from app.runner.delegated_tasks import NEXT, _owner, check_checkout_available, child_result, latest_run
from app.runner.run_queue import insert_queue_item, now_ms, publish_queue
from app.services.agent_output_service import wait_agent_run
from app.services.schema_validation import check_schema
from app.tools.types import ToolContext


def _permissions(db, run):
    from app.services.hitl_approval import workflow_approval_mode

    row = db.execute("""SELECT c.approval_mode,w.mode,n.input_snapshot_json,n.worktree_path
        FROM conversations c JOIN workspaces w ON w.conversation_id=c.id
        LEFT JOIN workflow_node_runs n ON n.agent_run_id=? WHERE c.id=?""",
        (run["id"], run["conversation_id"])).fetchone()
    if not row:
        raise ValueError("Workspace not found")
    mode = json.loads(row["input_snapshot_json"] or "{}").get("approvalMode") or row["approval_mode"]
    mode = workflow_approval_mode(mode, row["mode"], bool(row["worktree_path"] or run["worktree_path"]))
    return ("ask", "auto", "full").index(mode), ("sandbox", "local").index(row["mode"])


def start_delivery(runner, db, target, content, key, delivery):
    task = db.execute("SELECT * FROM delegated_tasks WHERE child_run_id=?", (target["id"],)).fetchone()
    path = target["worktree_path"] or (task and task["worktree_path"])
    check_checkout_available(path)
    scope = target["delegate_scope"] or (f"delegate:{target['id']}" if target["parent_run_id"] else None)
    parent = delivery.get("parent")
    row = runner._insert_run(db, target["agent_id"], target["conversation_id"], target["trigger_message_id"],
                             parent, content, key, target["id"])
    schema = delivery.get("outputSchema")
    row = db.execute(
        "UPDATE agent_runs SET worktree_path=?,delegate_scope=?,output_schema_json=? WHERE id=? RETURNING *",
        (path, scope, json.dumps(schema) if schema is not None else None, row["id"]),
    ).fetchone()
    if parent:
        root = db.execute("SELECT isolation,worktree_base_commit FROM delegated_tasks WHERE id=?",
                          (delivery["root"],)).fetchone()
        db.execute("""INSERT INTO delegated_tasks(id,conversation_id,parent_run_id,child_run_id,target_agent_id,
            task_prompt,mode,created_at,root_task_id,worktree_path,worktree_branch,isolation,worktree_base_commit)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (delivery["taskId"], target["conversation_id"], parent, row["id"], target["agent_id"], content,
             delivery["mode"], now_ms(), delivery["root"], path, delivery["branch"],
             root["isolation"], root["worktree_base_commit"]))
    return row


async def send_to_agent(args: dict, ctx: ToolContext) -> dict:
    from app.runner.agent_runner import agent_runner

    if ("taskId" in args) == ("runId" in args) or not args["message"].strip():
        raise ValueError("Provide a message and exactly one of taskId or runId")
    if "runId" in args and "deliveryMode" in args:
        raise ValueError("deliveryMode requires taskId")
    if "outputSchema" in args:
        check_schema(args["outputSchema"])
    steer = args.get("mode") == "steer"
    key = f"agent-send:{ctx.run_id}:{ctx.step_id or ctx.call_id or uuid4().hex}"
    with db_tx() as db:
        sender = db.execute("""SELECT r.*,a.name FROM agent_runs r JOIN agents a ON a.id=r.agent_id
            WHERE r.id=? AND r.conversation_id=? AND r.agent_id=?""",
            (ctx.run_id, ctx.conversation_id, ctx.agent_id)).fetchone()
        if not sender:
            raise ValueError("Sender run not found")
        task = None
        if "taskId" in args:
            task = db.execute("SELECT * FROM delegated_tasks WHERE id=?", (args["taskId"],)).fetchone()
            if not task or not _owner(db, task, ctx):
                raise ValueError("Task not found for this parent run")
        target_id = task["child_run_id"] if task else args["runId"]
        target = db.execute("SELECT * FROM agent_runs WHERE id=?", (target_id,)).fetchone()
        if not target or (target["conversation_id"] != ctx.conversation_id and not db.execute(
                "SELECT 1 FROM app_settings WHERE id='singleton' AND allow_cross_conversation_write=1").fetchone()):
            raise ValueError("Target run unavailable in this conversation")
        if target_id == ctx.run_id:
            raise ValueError("Cannot send to the current run")
        conv = target["conversation_id"]
        existing = db.execute("SELECT id,agent_id FROM agent_runs WHERE conversation_id=? AND request_id=?",
                              (conv, key)).fetchone()
        if existing:
            saved = db.execute("SELECT id FROM delegated_tasks WHERE child_run_id=?", (existing["id"],)).fetchone()
            return {"targetRunId": existing["id"], "targetAgentId": existing["agent_id"], "action": "started",
                    "status": "running", **({"taskId": saved[0]} if saved else {})}
        prior = db.execute("""SELECT run_id,mode,agent_delivery_json FROM run_message_queue
                              WHERE conversation_id=? AND request_id=? AND agent_delivery_json IS NOT NULL""",
                           (conv, key)).fetchone()
        if prior:
            saved = json.loads(prior["agent_delivery_json"])
            steering = prior["mode"] == "steer"
            return {"targetRunId": prior["run_id"], "targetAgentId": target["agent_id"],
                    "action": "steered" if steering else "queued", "status": "running" if steering else "queued",
                    **({"taskId": saved["taskId"], "next": NEXT} if "taskId" in saved else {})}
        target = latest_run(db, target_id)
        if target["id"] == ctx.run_id:
            raise ValueError("Cannot send to the current run")
        if any(a < b for a, b in zip(_permissions(db, sender), _permissions(db, target))):
            raise ValueError("Cannot send to a higher-privilege run")
        if task and target["id"] != target_id:
            successor = db.execute("SELECT * FROM delegated_tasks WHERE child_run_id=?", (target["id"],)).fetchone()
            if successor:
                if not _owner(db, successor, ctx):
                    raise ValueError("Task continuation belongs to another run")
                task = successor
        active = target["state"] in ("running", "waiting_signal", "sleeping", "paused")
        if steer and (target["state"] != "running" or "outputSchema" in args):
            raise ValueError("Steering requires a running target and cannot change its output schema")
        if target["state"] == "stopping" or ((target["request_id"] or "").startswith("workflow:") and not steer):
            raise ValueError("Target does not accept a new turn")
        name = json.dumps(sender["name"], ensure_ascii=False)
        content = (f"[AgentHub: this message was sent by agent {name} (run {ctx.run_id}), not by the user.]\n"
                   + args["message"])
        refs = args.get("artifactIds", [])
        for ref in refs:
            if not db.execute("SELECT 1 FROM artifacts WHERE id=? AND conversation_id=?", (ref, conv)).fetchone():
                raise ValueError("Artifact unavailable in target conversation")
        if refs:
            content += "\n\nUse read_artifact for these references: " + ", ".join(refs)
        result = {"targetRunId": target["id"], "targetAgentId": target["agent_id"]}
        delivery = {"outputSchema": args.get("outputSchema")}
        if task and not steer:
            delivery.update(parent=ctx.run_id, taskId=uuid4().hex, root=task["root_task_id"] or task["id"],
                            branch=task["worktree_branch"], mode="async" if active else args.get("deliveryMode", "async"))
            result.update(taskId=delivery["taskId"], next=NEXT)
        if active:
            item = insert_queue_item(db, conv, target["id"], "steer" if steer else "follow_up", content, [], key)
            db.execute("UPDATE run_message_queue SET agent_delivery_json=? WHERE id=?",
                       (json.dumps(delivery), item["id"]))
        else:
            row = start_delivery(agent_runner, db, target, content, key, delivery)
    if active:
        publish_queue(conv, target["id"])
        return dict(result, action="steered" if steer else "queued", status="running" if steer else "queued")
    agent_runner._schedule(row)
    result.update(targetRunId=row["id"], action="started", status="running")
    if delivery.get("mode") == "sync":
        await wait_agent_run({"runId": row["id"], "timeoutMs": args.get("timeoutMs", 30000)}, ctx)
        with db_tx() as db:
            changed = db.execute("UPDATE delegated_tasks SET mode='async' WHERE id=? AND status='running'",
                                 (delivery["taskId"],)).rowcount
            if not changed:
                db.execute("UPDATE delegated_tasks SET delivery_status='acknowledged' WHERE id=?", (delivery["taskId"],))
                result.update(child_result(row["id"], db))
                result.pop("next")
        if changed:
            from app.runner.delegated_question_reactor import DelegatedQuestionReactor
            DelegatedQuestionReactor.enqueue_pending(conv, row["id"])
    return result
