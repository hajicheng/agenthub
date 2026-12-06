from __future__ import annotations

from collections.abc import Awaitable, Callable

COMPANIONS = {"droid-acp": "_other", "omp-acp": "__other", "opencode-acp": "_custom"}


async def answer_form(vendor: str, params: dict, ask: Callable[[list[dict]], Awaitable[dict[str, str]]]) -> dict:
    fields = (params.get("requestedSchema") or {}).get("properties") or {}
    if params.get("mode", "form") != "form" or not isinstance(fields, dict):
        return {"action": "decline"}
    suffix = COMPANIONS.get(vendor)
    questions = []
    assignments = []
    for key, field in fields.items():
        if not isinstance(field, dict):
            return {"action": "decline"}
        if suffix and key.endswith(suffix) and key.removesuffix(suffix) in fields:
            continue
        title = str(field.get("title") or key)
        body = str(field.get("description") or params.get("message") or title)
        prompt = f"{body} ({key})"
        choices = {}
        if isinstance(field.get("oneOf"), list):
            for choice in field["oneOf"]:
                if isinstance(choice, dict) and "const" in choice and choice["const"] != "other":
                    choices[str(choice.get("title") or choice["const"])] = choice["const"]
        elif isinstance(field.get("enum"), list):
            choices = {str(val): val for val in field["enum"]}
        elif field.get("type") == "boolean":
            choices = {"是": True, "否": False}
        labels = list(choices)[:3]
        if len(labels) < 2:
            labels.append("其他")
        if len(labels) < 2:
            labels.append("取消")
        questions.append({"header": title, "question": prompt, "options": [{"label": label} for label in labels]})
        assignments.append((key, prompt, field, choices))
    if not questions:
        prompt = str(params.get("message") or "Allow this ACP request?")
        value = await ask([{"header": "ACP", "question": prompt,
                            "options": [{"label": "批准"}, {"label": "拒绝"}]}])
        return {"action": "accept", "content": {}} if value.get(prompt) == "批准" else {"action": "decline"}
    answers = {}
    for start in range(0, len(questions), 4):
        answers.update(await ask(questions[start:start + 4]))
    content = {}
    for key, prompt, field, choices in assignments:
        answer = answers.get(prompt, "").removeprefix("其他, ").strip()
        if not answer or answer == "取消":
            return {"action": "cancel"}
        if answer in choices:
            content[key] = choices[answer]
        elif suffix and key + suffix in fields:
            if vendor == "droid-acp":
                content[key] = "other"
            content[key + suffix] = answer
        elif choices or field.get("type") not in ("string", "integer", "number"):
            return {"action": "decline"}
        elif field.get("type") in ("integer", "number"):
            try:
                content[key] = int(answer) if field["type"] == "integer" else float(answer)
            except ValueError:
                return {"action": "decline"}
        else:
            content[key] = answer
    return {"action": "accept", "content": content}
