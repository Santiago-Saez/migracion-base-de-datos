"""Mapeo de tipos explícito y configurable (sin dependencias: TOML stdlib)."""
from __future__ import annotations
import re
import tomllib
from pathlib import Path


DEFAULT_TOML = r"""
# Tabla de mapeo origen -> destino. Orden importa: primera regex que case gana.
# Claves: "<backend_origen>.<backend_destino>",.backends: sqlite | mysql | postgres
# Cada regla: pattern (regex sobre el tipo origen normalizado) -> target (tipo destino)

["sqlite.sqlite"]
"^(?:INTEGER|INT|TINYINT|SMALLINT|MEDIUMINT|BIGINT|BOOLEAN)(\\s+UNSIGNED)?$" = "INTEGER"
"^VARCHAR\\((\\d+)\\)$" = "VARCHAR(\\1)"
"^CHAR\\((\\d+)\\)$" = "CHAR(\\1)"
"^TEXT$" = "TEXT"
"^BLOB$" = "BLOB"
"^REAL|DOUBLE|FLOAT$" = "REAL"
"^NUMERIC.*|DECIMAL.*$" = "NUMERIC"
"^BOOLEAN$" = "INTEGER"
"^DATE.*|DATETIME.*|TIMESTAMP.*$" = "TEXT"

["mysql.sqlite"]
"^TINYINT(\\(\\d+\\))?(\\s+UNSIGNED)?$" = "INTEGER"
"^SMALLINT.*$" = "INTEGER"
"^MEDIUMINT.*$" = "INTEGER"
"^INT.*$" = "INTEGER"
"^BIGINT.*$" = "INTEGER"
"^VARCHAR\\((\\d+)\\)$" = "TEXT"
"^CHAR\\((\\d+)\\)$" = "TEXT"
"^.*TEXT$" = "TEXT"
"^.*BLOB$" = "BLOB"
"^DOUBLE.*|FLOAT.*$" = "REAL"
"^DECIMAL.*|NUMERIC.*$" = "NUMERIC"
"^DATETIME.*|TIMESTAMP.*$" = "TEXT"
"^DATE$" = "TEXT"
"^TIME$" = "TEXT"
"^YEAR$" = "INTEGER"
"^ENUM.*|SET.*$" = "TEXT"
"^JSON$" = "TEXT"
"^BIT\\(1\\)$" = "INTEGER"
"^.*" = "TEXT"

["sqlite.postgres"]
"^(?:INTEGER|INT|MEDIUMINT)$" = "INTEGER"
"^BIGINT$" = "BIGINT"
"^VARCHAR\\((\\d+)\\)$" = "VARCHAR(\\1)"
"^CHAR\\((\\d+)\\)$" = "CHAR(\\1)"
"^TEXT$" = "TEXT"
"^BLOB$" = "BYTEA"
"^REAL$" = "DOUBLE PRECISION"
"^NUMERIC.*|DECIMAL.*$" = "NUMERIC"
"^BOOLEAN$|^INTEGER$" = "INTEGER"
"^DATE.*|DATETIME.*|TIMESTAMP.*$" = "TIMESTAMP"
"^.*" = "TEXT"

["mysql.postgres"]
"^TINYINT\\(1\\)$" = "BOOLEAN"
"^TINYINT.*UNSIGNED.*$" = "SMALLINT"
"^TINYINT.*$" = "SMALLINT"
"^SMALLINT.*UNSIGNED.*$" = "INTEGER"
"^SMALLINT.*$" = "SMALLINT"
"^MEDIUMINT.*UNSIGNED.*|INT.*UNSIGNED.*$" = "BIGINT"
"^MEDIUMINT.*|INT.*$" = "INTEGER"
"^BIGINT.*UNSIGNED.*$" = "NUMERIC(20)"
"^BIGINT.*$" = "BIGINT"
"^VARCHAR\\((\\d+)\\)$" = "VARCHAR(\\1)"
"^CHAR\\((\\d+)\\)$" = "CHAR(\\1)"
"^.*TEXT$" = "TEXT"
"^.*BLOB$" = "BYTEA"
"^DOUBLE.*$" = "DOUBLE PRECISION"
"^FLOAT.*$" = "REAL"
"^DECIMAL\\((\\d+),(\\d+)\\)$" = "NUMERIC(\\1,\\2)"
"^NUMERIC.*|DECIMAL.*$" = "NUMERIC"
"^DATETIME.*|TIMESTAMP.*$" = "TIMESTAMP"
"^DATE$" = "DATE"
"^TIME$" = "TIME"
"^YEAR$" = "SMALLINT"
"^ENUM.*|SET.*$" = "TEXT"
"^JSON$" = "JSONB"
"^BIT\\(1\\)$" = "BOOLEAN"
"^.*" = "TEXT"

["postgres.postgres"]
"^.*$" = "KEEP"

["sqlite.mysql"]
"^INTEGER$|^INT$" = "INT"
"^BIGINT$" = "BIGINT"
"^VARCHAR\\((\\d+)\\)$" = "VARCHAR(\\1)"
"^CHAR\\((\\d+)\\)$" = "CHAR(\\1)"
"^TEXT$" = "TEXT"
"^BLOB$" = "LONGBLOB"
"^REAL$" = "DOUBLE"
"^NUMERIC.*$" = "DECIMAL"
"^.*$" = "TEXT"
"""


class TypeMapper:
    """Aplica reglas regex ordenadas. 'KEEP' conserva el tipo origen."""

    def __init__(self, rules: dict[str, list[tuple[re.Pattern, str]]]):
        self.rules = rules

    def map(self, src: str, src_backend: str, dst_backend: str) -> str:
        key = f"{src_backend}.{dst_backend}"
        norm = " ".join(src.strip().upper().split())
        for pattern, target in self.rules.get(key, []):
            m = pattern.match(norm)
            if m:
                if target == "KEEP":
                    return src.strip().upper() or "TEXT"
                try:
                    # permite backreferences \1 en el target
                    return m.expand(target)
                except re.error:
                    return target
        # fallback global
        for pattern, target in self.rules.get("*.*", []):
            m = pattern.match(norm)
            if m:
                return m.expand(target) if target != "KEEP" else norm
        return "TEXT"  # último recurso seguro


def load_typemap(path: str | Path | None = None) -> TypeMapper:
    if path is None:
        data = tomllib.loads(DEFAULT_TOML)
    else:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    rules: dict[str, list[tuple[re.Pattern, str]]] = {}
    for section, mapping in data.items():
        compiled = []
        for pattern, target in mapping.items():
            compiled.append((re.compile(pattern.strip(), re.IGNORECASE), target.strip()))
        rules[section] = compiled
    return TypeMapper(rules)
