from pathlib import Path
import json
from uuid import uuid4

from app.services.workspace_utils import is_path_within
from app.services.provider_mcp import AgentHubLocalMcpServer
from app.tools.types import ToolResult


class RuntimeRequests:
    def __init__(
        self,
        mcp: AgentHubLocalMcpServer,
        file_changes: dict[str, list[dict]],
        *,
        default_allow_edits: bool = True,
    ) -> None:
        self.mcp = mcp
        self.file_changes = file_changes
        self.default_allow_edits = default_allow_edits

    async def check(self, name: str, args: dict, *, allow_edits: bool = True) -> dict | ToolResult:
        return await self.mcp.authorize(name, args, uuid4().hex, allow_edits=allow_edits)

    async def questions(self, questions: list[dict]) -> dict[str, str]:
        result = await self.check("ask_user", {"questions": questions})
        if not isinstance(result, ToolResult) or not result.ok:
            raise ValueError("Question cancelled")
        return {k: ", ".join([*v.get("selectedLabels", []), *([v["freeformNote"]] if v.get("freeformNote") else [])])
                for k, v in result.value["answers"].items()}

    async def __call__(self, method: str, params: dict) -> dict:
        if method == "item/tool/requestUserInput":
            questions = [{**q, "header": q.get("header") or "Provider",
                          "options": q.get("options") or [{"label": "其他"}, {"label": "Skip"}]}
                         for q in params["questions"]]
            answers = await self.questions(questions)
            return {"answers": {q["id"]: {"answers": [answers[q["question"]]]} for q in params["questions"]}}
        if method == "mcpServer/elicitation/request":
            schema = params.get("requestedSchema") or {}
            fields = schema.get("properties") or {}
            if fields:
                questions = []
                for key, field in fields.items():
                    choices = field.get("enum") or (["true", "false"] if field.get("type") == "boolean" else ["其他", "Cancel"])
                    options = [{"label": str(choice)} for choice in choices]
                    question = f"{params.get('message', 'Provider request')} — {field.get('title', key)} ({key})"
                    questions.append({"header": key, "question": question, "options": options})
                answers = await self.questions(questions)
                content = {}
                for q in questions:
                    value = answers[q["question"]]
                    key = q["header"]
                    if value == "Cancel":
                        return {"action": "decline", "content": None}
                    if fields[key].get("type") in ("boolean", "integer", "number"):
                        value = json.loads(value)
                    content[key] = value
                return {"action": "accept", "content": content}
            options = [{"label": "Allow"}, {"label": "Decline"}]
            question = params.get("message", "Allow this provider request?")
            answers = await self.questions([{"header": "Provider", "question": question, "options": options}])
            return {"action": "accept" if answers.get(question) == "Allow" else "decline", "content": {}}
        if method == "item/commandExecution/requestApproval":
            if params.get("cwd") and not is_path_within(str(Path(params["cwd"]).resolve()), self.mcp.ctx.workspace_path):
                return {"decision": "decline"}
            args = {"command": params.get("command")}
            result = await self.check("bash", args, allow_edits=False)
            return {"decision": "accept" if isinstance(result, dict) else "decline"}
        if method == "item/fileChange/requestApproval":
            changes = self.file_changes.get(params["itemId"], [])
            if not changes:
                return {"decision": "decline"}
            cwd = Path(self.mcp.ctx.workspace_path).resolve()
            for change in changes:
                path = change.get("path")
                if not isinstance(path, str) or not path or not is_path_within(str((cwd / path).resolve()), str(cwd)):
                    return {"decision": "decline"}
                args = {"path": path, "diff": change.get("diff")}
                if not isinstance(await self.check("fs_edit", args, allow_edits=False), dict):
                    return {"decision": "decline"}
            return {"decision": "accept"}
        if method == "runtime.userQuestion":
            questions = params.get("questions") or []
            return {"answers": await self.questions(questions)}
        if method != "runtime.approvalRequest":
            raise ValueError("Unknown runtime request")

        name, args = str(params["name"]), params.get("args") or {}
        lower = name.lower()
        deny = {"behavior": "deny", "message": "Operation rejected by AgentHub"}
        if name == "AskUserQuestion":
            return {"behavior": "allow", "updatedInput": {**args, "answers": await self.questions(args["questions"])}}
        if lower in ("bash", "shell", "command", "exec"):
            if not self.mcp.allow_shell:
                return deny
            mapped, values = "bash", {"command": args.get("command")}
        elif lower in ("write", "edit", "filewrite", "fileedit"):
            mapped = "fs_write" if lower in ("write", "filewrite") else "fs_edit"
            values = {"path": args.get("file_path") or args.get("path")}
            if mapped == "fs_write":
                values["content"] = args.get("content")
            else:
                values.update(old_string=args.get("old_string"), new_string=args.get("new_string"))
        elif lower in ("read", "glob", "grep", "ls", "find"):
            cwd = Path(self.mcp.ctx.workspace_path)
            target = (cwd / (args.get("file_path") or args.get("path") or ".")).resolve()
            if not is_path_within(str(target), str(cwd.resolve())):
                return deny
            return {"behavior": "allow", "updatedInput": args}
        elif name.startswith("mcp__agenthub__") and name.removeprefix("mcp__agenthub__") in self.mcp.tools:
            return {"behavior": "allow", "updatedInput": args}
        elif name == "Agent":
            return {"behavior": "allow", "updatedInput": args}
        else:
            return deny
        allow_edits = bool(params.get("allow_edits", self.default_allow_edits))
        checked = await self.check(mapped, values, allow_edits=allow_edits)
        if not isinstance(checked, dict):
            return deny
        updated = dict(args)
        for key, value in checked.items():
            updated["file_path" if key == "path" else key] = value
        return {"behavior": "allow", "updatedInput": updated}
