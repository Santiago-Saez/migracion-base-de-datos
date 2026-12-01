"""Conexiones y backends de introspección. Solo stdlib.

Soporta de verdad: sqlite (sqlite3).
MySQL/Postgres: introspección + DDL generados vía information_schema;
la conexión se importa de forma perezosa (pymysql/psycopg) solo si el usuario
usa esas URLs, para mantener la herramienta con cero dependencias base.
"""
from __future__ import annotations
import re
import sqlite3
import urllib.parse
from .models import Column, TableSchema


def parse_url(url: str) -> tuple[str, str]:
    """Devuelve (backend, path_or_dsn). backend en {sqlite, mysql, postgres}."""
    if url.startswith("sqlite:///"):
        return "sqlite", url[len("sqlite:///"):]
    if url.startswith("sqlite:///:memory:"):
        return "sqlite", ":memory:"
    scheme = urllib.parse.urlparse(url).scheme
    if scheme in ("mysql", "mysql+pymysql"):
        return "mysql", url
    if scheme in ("postgres", "postgresql", "postgresql+psycopg"):
        return "postgres", url
    raise ValueError(f"URL no soportada: {url!r}. Usa sqlite:///ruta.db, mysql://..., postgresql://...")


def connect(url: str):
    backend, target = parse_url(url)
    if backend == "sqlite":
        con = sqlite3.connect(target)
        con.execute("PRAGMA busy_timeout=5000")
        return con
    if backend == "mysql":
        try:
            import pymysql  # type: ignore
        except ImportError as e:
            raise RuntimeError("Para MySQL instala: pip install pymysql") from e
        p = urllib.parse.urlparse(target)
        return pymysql.connect(
            host=p.hostname or "localhost", port=p.port or 3306,
            user=urllib.parse.unquote(p.username or ""),
            password=urllib.parse.unquote(p.password or ""),
            database=p.path.lstrip("/"), charset="utf8mb4",
            autocommit=False,
        )
    if backend == "postgres":
        try:
            import psycopg  # type: ignore
        except ImportError as e:
            raise RuntimeError("Para Postgres instala: pip install psycopg[binary]") from e
        return psycopg.connect(target, autocommit=False)
    raise ValueError(backend)


# ---------------- introspección ----------------

def list_tables(con, backend: str) -> list[str]:
    cur = con.cursor()
    try:
        if backend == "sqlite":
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
            return [r[0] for r in cur.fetchall()]
        if backend == "mysql":
            cur.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME")
            return [r[0] for r in cur.fetchall()]
        if backend == "postgres":
            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
            return [r[0] for r in cur.fetchall()]
    finally:
        cur.close()
    raise ValueError(backend)


def get_table_schema(con, backend: str, table: str) -> TableSchema:
    cur = con.cursor()
    try:
        if backend == "sqlite":
            return _sqlite_schema(cur, table)
        if backend == "mysql":
            return _mysql_schema(cur, table)
        if backend == "postgres":
            return _postgres_schema(cur, table)
    finally:
        cur.close()
    raise ValueError(backend)


def _sqlite_schema(cur, table: str) -> TableSchema:
    cur.execute(f"PRAGMA table_info({quote_ident(table)})")
    cols: list[Column] = []
    pks: list[tuple[int, str]] = []
    for cid, name, ctype, notnull, dflt, pkpos in cur.fetchall():
        c = Column(
            name=name,
            src_type=(ctype or "TEXT").strip() or "TEXT",
            nullable=(notnull == 0 and pkpos == 0),
            default=dflt,
            pk=pkpos > 0,
            autoincrement=False,
        )
        cols.append(c)
        if pkpos > 0:
            pks.append((pkpos, name))
    pk_cols = [n for _, n in sorted(pks)]
    # detectar AUTOINCREMENT de sqlite
    try:
        cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))
        row = cur.fetchone()
        create_sql = row[0] if row and row[0] else ""
    except Exception:
        create_sql = ""
    if len(pk_cols) == 1 and re.search(r"AUTOINCREMENT", create_sql, re.IGNORECASE):
        for c in cols:
            if c.name == pk_cols[0]:
                c.autoincrement = True
    return TableSchema(name=table, columns=cols, pk_columns=pk_cols, create_sql_src=create_sql)


def _mysql_schema(cur, table: str) -> TableSchema:
    cur.execute(
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, COLUMN_KEY, EXTRA, "
        "CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION",
        (table,),
    )
    cols: list[Column] = []
    pks: list[str] = []
    for name, coltype, nullable, dflt, key, extra, charset, coll in cur.fetchall():
        ct = (coltype or "").upper()
        cols.append(Column(
            name=name, src_type=coltype or "TEXT",
            nullable=(nullable == "YES"),
            default=None if dflt is None else str(dflt),
            pk=(key == "PRI"),
            autoincrement=("auto_increment" in (extra or "").lower()),
            charset=charset, collation=coll,
            unsigned=("unsigned" in ct.lower()),
            zerofill=("zerofill" in ct.lower()),
        ))
        if key == "PRI":
            pks.append(name)
    # orden real de la PK compuesta
    cur.execute(
        "SELECT COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() "
        "AND TABLE_NAME=%s AND INDEX_NAME='PRIMARY' ORDER BY SEQ_IN_INDEX", (table,))
    rows = cur.fetchall()
    if rows:
        pks = [r[0] for r in rows]
    for c in cols:
        c.pk = c.name in pks
    return TableSchema(name=table, columns=cols, pk_columns=pks)


def _postgres_schema(cur, table: str) -> TableSchema:
    cur.execute(
        "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, "
        "pg_get_expr(d.adbin, d.adrelid) "
        "FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
        "WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum",
        (table,),
    )
    cols = [Column(name=n, src_type=t.upper(), nullable=not nn, default=d) for n, t, nn, d in cur.fetchall()]
    cur.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey) "
        "WHERE i.indrelid=%s::regclass AND i.indisprimary ORDER BY array_position(i.indkey, a.attnum)",
        (table,),
    )
    pks = [r[0] for r in cur.fetchall()]
    for c in cols:
        c.pk = c.name in pks
    return TableSchema(name=table, columns=cols, pk_columns=pks)


def quote_ident(name: str, backend: str = "sqlite") -> str:
    if backend == "mysql":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'
