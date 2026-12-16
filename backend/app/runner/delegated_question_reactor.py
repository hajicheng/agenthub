import asyncio
import json
import logging
from contextlib import suppress

from app.db.client import db_read, db_tx
from app.runner.delegated_tasks import _owner, latest_run
from app.runner.run_queue import insert_queue_item, publish_queue
from app.services.event_bus import event_bus
from app.services.pending_stores import pending_questions
from app.tools.types import ToolContext


def list_pending_requests(args: dict, ctx: ToolContext) -> dict:
    requests = []
    with db_read() as db:
        tasks = {t["child_run_id"]: t for t in db.execute(
            """SELECT * FROM delegated_tasks WHERE conversation_id=? AND status='running'
               AND (? IS NULL OR id=?) AND (? IS NULL OR child_run_id=?)""",
            (ctx.conversation_id, args.get("taskId"), args.get("taskId"), args.get("runId"), args.get("runId")))
            if _owner(db, t, ctx)}
        items = [(r["id"], r["run_id"], r["kind"], r["created_at"], json.loads(r["payload_json"]))
                 for r in db.execute("""SELECT s.* FROM run_signals s JOIN delegated_tasks t ON t.child_run_id=s.run_id
                     WHERE t.conversation_id=? AND s.status='pending' AND s.kind IN ('ask_user','tool_approval')
                     ORDER BY s.created_at""", (ctx.conversation_id,))]
    items.extend((q["id"], q["runId"], "ask_user", q["createdAt"], q)
                 for q in pending_questions.list_by_conversation(ctx.conversation_id))
    for qid, run, kind, created, payload in items:
        if task := tasks.get(run):
            question = kind == "ask_user"
            requests.append({"requestId": qid, "kind": "question" if question else kind, "canRespond": question,
                             "taskId": task["id"], "runId": run, "agentId": task["target_agent_id"],
                             "createdAt": created, **({"questions": payload["questions"]} if question else
                                                     {"toolName": payload.get("toolName")})})
    return {"requests": requests}


def respond_pending_request(args: dict, ctx: ToolContext) -> dict:
    from app.runner.agent_runner import agent_runner
    from app.services.hitl_approval import answer_question

    qid = args["requestId"]
    with db_read() as db:
        signal = db.execute("SELECT kind FROM run_signals WHERE id=?", (qid,)).fetchone()
    if (signal and signal[0] != "ask_user") or (not signal and not pending_questions.get(qid)):
        raise ValueError("Agents cannot approve permission requests; only the user can.")
    item = next((r for r in list_pending_requests({}, ctx)["requests"] if r["requestId"] == qid), None)
    if not item or not item["canRespond"]:
        raise ValueError("No pending question for this parent run")
    answers = {}
    if set(args["answers"]) != {q["question"] for q in item["questions"]}:
        raise ValueError("An answer is required for every question")
    for q in item["questions"]:
        value = args["answers"][q["question"]]
        choices = {o["label"] for o in q["options"]}
        note = args.get("note", "")
        if isinstance(value, str) and value.strip():
            labels = [value] if value in choices else []
            if not labels:
                note = (value + "\n" + note).strip()
        elif (isinstance(value, list) and value and q.get("multiSelect")
              and all(isinstance(v, str) and v in choices for v in value)):
            labels = list(dict.fromkeys(value))
        else:
            raise ValueError("Invalid answer for question")
        if len(note) > 4000:
            raise ValueError("Answer exceeds 4000 characters")
        answers[q["question"]] = {"selectedLabels": labels, "freeformNote": note or None}
    if signal:
        run = answer_question(ctx.conversation_id, qid, answers, answered_by_run_id=ctx.run_id)
        agent_runner.resume_signal(run)
    elif not pending_questions.answer(qid, answers, answered_by_run_id=ctx.run_id):
        raise ValueError("Question is no longer pending")
    return {"requestId": qid, "runId": item["runId"], "answered": True}


class DelegatedQuestionReactor:
    @staticmethod
    def enqueue_pending(conv, run):
        from app.services.hitl_approval import pending_signals

        for question in pending_signals(conv, "ask_user") + pending_questions.list_by_conversation(conv):
            if question["runId"] == run:
                DelegatedQuestionReactor.enqueue(question)

    def start(self):
        queue, self.unsubscribe = event_bus.subscribe()
        self.task = asyncio.create_task(self.listen(queue))
        with db_tx() as db:
            db.execute("""UPDATE run_message_queue SET status='cancelled' WHERE mode='queue'
                AND request_id LIKE 'child-question:%' AND status IN ('queued','paused')
                AND NOT EXISTS (SELECT 1 FROM run_signals s JOIN delegated_tasks t ON t.child_run_id=s.run_id
                WHERE 'child-question:'||s.id=run_message_queue.request_id AND s.kind='ask_user'
                AND s.status='pending' AND t.status='running' AND t.mode='async')""")
            pending = db.execute("SELECT payload_json FROM run_signals WHERE kind='ask_user' AND status='pending'").fetchall()
        for row in pending:
            self.enqueue(json.loads(row[0]))

    async def stop(self):
        self.unsubscribe()
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task

    async def listen(self, queue):
        while True:
            event = (await queue.get()).event
            try:
                if event["type"] == "ask_user.pending":
                    self.enqueue(event["pendingQuestion"])
                elif event["type"] == "ask_user.resolved":
                    self.withdraw(event["conversationId"], qid=event["pendingId"])
                elif event["type"] == "run.end" or (event["type"] == "run.state" and
                        event["state"] in ("complete", "failed", "aborted", "stopping", "cancelled")):
                    self.withdraw(event["conversationId"], run=event["runId"])
            except Exception:
                logging.exception("Failed to process delegated question event %s", event["type"])

    @staticmethod
    def enqueue(question):
        from app.runner.agent_runner import agent_runner

        run, qid, conv = question["runId"], question["id"], question["conversationId"]
        key = f"child-question:{qid}"
        with db_tx() as db:
            task = db.execute("""SELECT * FROM delegated_tasks WHERE child_run_id=? AND conversation_id=?
                                 AND mode='async' AND status='running'""", (run, conv)).fetchone()
            if not task or db.execute("SELECT 1 FROM run_message_queue WHERE request_id=?", (key,)).fetchone():
                return
            if not pending_questions.get(qid) and not db.execute(
                    "SELECT 1 FROM run_signals WHERE id=? AND run_id=? AND kind='ask_user' AND status='pending'",
                    (qid, run)).fetchone():
                return
            parent = latest_run(db, task["parent_run_id"])
            if parent["state"] not in ("running", "waiting_signal", "sleeping", "complete", "paused"):
                return
            content = (f"Child task {task['id']} (run {run}) asked a question (requestId: {qid}). "
                       "Call list_pending_requests to inspect it. Answer with respond_pending_request "
                       "if you know the answer from context, otherwise ask the user.")
            insert_queue_item(db, conv, parent["id"], "queue", content, [], key)
        publish_queue(conv, parent["id"])
        agent_runner._schedule_wake(conv, parent["id"])

    @staticmethod
    def withdraw(conv, *, run=None, qid=None):
        with db_tx() as db:
            rows = db.execute("""UPDATE run_message_queue SET status='cancelled'
                WHERE conversation_id=? AND status IN ('queued','paused') AND mode='queue'
                AND (request_id='child-question:'||? OR request_id IN
                     (SELECT 'child-question:'||id FROM run_signals WHERE run_id=? AND kind='ask_user'))
                RETURNING run_id""", (conv, qid, run)).fetchall()
        for parent in {r[0] for r in rows}:
            publish_queue(conv, parent)
        if run:
            for q in pending_questions.list_by_conversation(conv):
                if q["runId"] == run:
                    DelegatedQuestionReactor.withdraw(conv, qid=q["id"])
