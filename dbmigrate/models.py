"""Modelos de esquema introspectado."""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class Column:
    name: str
    src_type: str            # tipo declarado en origen, ej. "INT UNSIGNED", "VARCHAR(255)", "DATETIME"
    nullable: bool = True
    default: str | None = None   # default SQL crudo (o None)
    pk: bool = False
    autoincrement: bool = False
    charset: str | None = None
    collation: str | None = None
    unsigned: bool = False
    zerofill: bool = False


@dataclass
class TableSchema:
    name: str
    columns: list[Column] = field(default_factory=list)
    pk_columns: list[str] = field(default_factory=list)  # ordenadas
    create_sql_src: str = ""  # DDL original (auditoría)

    @property
    def single_pk(self) -> str | None:
        return self.pk_columns[0] if len(self.pk_columns) == 1 else None
