import json

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from app.db.client import db_tx
from app.runner.run_queue import publish
from app.tools.types import ToolContext

MAX_OUTPUT_BYTES = 200_000


def check_schema(schema: dict) -> None:
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid outputSchema: {exc.message}"[:2000]) from exc


def validation_error(schema: dict, value: object) -> str | None:
    # Model-supplied references must not cause network or filesystem access.
    validator = Draft202012Validator(schema, registry=Registry())
    try:
        first = next(validator.iter_errors(value), None)
    except (ValueError, RecursionError) as exc:
        return f"Invalid schema reference: {exc}"[:2000]
    if first:
        where = "/".join(str(p) for p in first.absolute_path) or "(root)"
        return f"{where}: {first.message}"[:2000]
    return None


def submit_output(args: dict, ctx: ToolContext) -> dict:
    value = args["output"]
    serialized = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(serialized.encode()) > MAX_OUTPUT_BYTES:
        raise ValueError("Structured output exceeds 200 KB")
    with db_tx() as db:
        row = db.execute("""SELECT output_schema_json,structured_output_json FROM agent_runs
            WHERE id=? AND conversation_id=? AND agent_id=? AND state='running'""",
                         (ctx.run_id, ctx.conversation_id, ctx.agent_id)).fetchone()
        if not row or row[0] is None:
            raise ValueError("Current run does not request structured output")
        if error := validation_error(json.loads(row[0]), value):
            raise ValueError(error)
        if row[1] == serialized:
            return {"submitted": True}
        db.execute("UPDATE agent_runs SET structured_output_json=? WHERE id=?", (serialized, ctx.run_id))
    publish(ctx.conversation_id, "run.output_submitted", runId=ctx.run_id)
    return {"submitted": True}
