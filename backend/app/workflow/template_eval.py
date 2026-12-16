import ast
import json
import operator
import re
import shlex
from typing import Callable

from app.services.platform import IS_WINDOWS

_TEMPLATE = re.compile(r'{{\s*([\w-]+(?:\.[\w-]+)+)\s*(?:\|\s*default\((.*?)\)\s*)?}}')
_COMPARE = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.In: lambda left, right: left in right,
    ast.NotIn: lambda left, right: left not in right,
}


def render(template: str, values: dict, *, transform: Callable[[str], str] | None = None) -> str:
    def replace(match):
        path, fallback = match.groups()
        value = values
        try:
            for key in path.split('.'):
                value = value[key]
        except (KeyError, TypeError) as exc:
            if fallback is None:
                raise ValueError(f'Workflow value is missing: {path}') from exc
            literal = ast.parse(fallback, mode='eval').body
            if not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
                raise ValueError('Workflow template default must be a string literal')
            value = literal.value
        rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return transform(rendered) if transform is not None else rendered

    return _TEMPLATE.sub(replace, template)


def shell_quote(text: str, *, windows: bool | None = None) -> str:
    """Quote an untrusted string as a single literal token for PowerShell (Windows) or POSIX sh."""
    if '\x00' in text:
        raise ValueError('Null byte is not allowed in script template arguments')
    use_win = IS_WINDOWS if windows is None else windows
    if use_win:
        # PowerShell single-quoted string literal: only single quotes (ASCII and typographic) are special
        escaped = (text.replace("'", "''")
                   .replace('\u2018', '\u2018\u2018')
                   .replace('\u2019', '\u2019\u2019')
                   .replace('\u201a', '\u201a\u201a')
                   .replace('\u201b', '\u201b\u201b'))
        return f"'{escaped}'"
    return shlex.quote(text)


def render_shell_command(template: str, values: dict, *, windows: bool | None = None) -> str:
    """Render a shell command template while escaping every `{{...}}` interpolation as a safe literal token."""
    use_win = IS_WINDOWS if windows is None else windows
    out: list[str] = []
    pos = 0
    for match in _TEMPLATE.finditer(template):
        start, end = match.span()
        before = template[pos:start]
        after_char = template[end:end + 1]
        # Reject `{{...}}` nested inside user-written quotes where shell-quoting would close the outer quote!
        # Require {{...}} to appear outside quotes (or wrap cleanly if adjacent quotes exist, reject ambiguous quoting).
        out.append(before)
        prefix_so_far = ''.join(out)
        if _inside_open_quote(prefix_so_far, windows=use_win):
            raise ValueError(
                'Do not wrap {{...}} in quotes inside script commands; template values are automatically shell-quoted '
                '(or read $env:WORKFLOW_INPUT_TEXT / $WORKFLOW_INPUT_TEXT directly).'
            )
        if after_char in ("'", '"'):
            raise ValueError('Do not place quotes immediately after {{...}} in script commands')
        token_val = render(match.group(0), values, transform=lambda s: shell_quote(s, windows=use_win))
        out.append(token_val)
        pos = end
    out.append(template[pos:])
    return ''.join(out)


def _inside_open_quote(prefix: str, *, windows: bool) -> bool:
    quote: str | None = None
    i = 0
    while i < len(prefix):
        ch = prefix[i]
        if quote is None:
            if not windows and ch == '\\':
                i += 2
                continue
            if windows and ch == '`':
                i += 2
                continue
            if ch in ("'", '"'):
                quote = ch
        elif quote == "'":
            if windows and prefix[i:i + 2] == "''":
                i += 2
                continue
            if ch == "'":
                quote = None
        elif quote == '"':
            esc = '`' if windows else '\\'
            if ch == esc:
                i += 2
                continue
            if ch == '"':
                quote = None
        i += 1
    return quote is not None


def render_prompt(template: str, values: dict, upstream: list[dict], input_data: dict) -> str:
    if _TEMPLATE.search(template):
        return render(template, values)
    context = '\n\n'.join(output['text'] for output in upstream if output.get('text'))
    artifacts = list(dict.fromkeys(artifact for output in upstream for artifact in output.get('artifactIds', ())))
    if artifacts:
        context = '\n\n'.join(part for part in (context, 'Upstream artifact IDs: ' + ', '.join(artifacts)) if part)
    body = context if upstream else str(input_data.get('text', ''))
    return '\n\n'.join(part for part in (template, body) if part)


def evaluate(expression: str, values: dict) -> bool:
    if len(expression) > 4000:
        raise ValueError('Workflow expression is too long')
    root = ast.parse(expression, mode='eval')
    if sum(1 for _ in ast.walk(root)) > 128:
        raise ValueError('Workflow expression is too complex')

    def visit(node, depth=0):
        if depth > 24:
            raise ValueError('Workflow expression nesting is too deep')

        def child(value):
            return visit(value, depth + 1)

        match node:
            case ast.Constant(value=value):
                return value
            case ast.Name(id=name):
                return values[name]
            case ast.Attribute(value=parent, attr=key):
                return child(parent)[key]
            case ast.Subscript(value=parent, slice=key):
                return child(parent)[child(key)]
            case ast.Call(func=ast.Name(id='len'), args=[arg], keywords=[]):
                return len(child(arg))
            case ast.BoolOp(op=ast.And(), values=items):
                return all(child(item) for item in items)
            case ast.BoolOp(op=ast.Or(), values=items):
                return any(child(item) for item in items)
            case ast.UnaryOp(op=ast.Not(), operand=item):
                return not child(item)
            case ast.Compare(left=lhs, ops=ops, comparators=items):
                left = child(lhs)
                for op, item in zip(ops, items):
                    right = child(item)
                    compare = _COMPARE.get(type(op))
                    if compare is None:
                        raise ValueError('Unsupported workflow comparison')
                    if not compare(left, right):
                        return False
                    left = right
                return True
            case _:
                raise ValueError(f'Unsupported workflow expression: {type(node).__name__}')

    return bool(visit(root.body))
