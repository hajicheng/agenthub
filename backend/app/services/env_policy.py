import os
import re
from collections.abc import Mapping
from fnmatch import fnmatchcase

SECRET_NAME_PATTERNS = ("*KEY*", "*SECRET*", "*TOKEN*", "*PASS*", "*CREDENTIAL*", "*DSN*")
BLOCKED_EXACT_NAMES = frozenset({
    "DATABASE_URL", "DATABASE_URI", "REDIS_URL", "MONGODB_URI", "MONGO_URL", "AMQP_URL",
    "RABBITMQ_URL", "POSTGRES_URL", "POSTGRESQL_URL", "MYSQL_URL", "CLICKHOUSE_URL",
    "CONNECTION_STRING", "CONN_STR", "GH_PAT", "GITHUB_PAT", "MYSQL_PWD", "REDISCLI_AUTH",
    "REDIS_AUTH", "PGSERVICEFILE", "SSH_AUTH_SOCK",
})


def is_blocked_env_name(name: str) -> bool:
    key = name.upper()
    return key in BLOCKED_EXACT_NAMES or any(fnmatchcase(key, pat) for pat in SECRET_NAME_PATTERNS)


def build_sandbox_env(base_env: Mapping[str, str] | None = None,
                      injected: Mapping[str, str] | None = None) -> dict[str, str]:
    inherited = os.environ if base_env is None else base_env
    env = {k: v for k, v in inherited.items() if not is_blocked_env_name(k)}
    for key, value in (injected or {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid injected environment variable name: {key!r}")
        env[key] = value
    return env
