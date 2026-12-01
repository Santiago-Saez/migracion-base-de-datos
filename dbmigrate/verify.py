"""Verificación posterior: conteos, checksums por columna y muestreo.

Checksums calculados en Python (no dependen del motor) para que el
origen y el destino sean comparables aunque cambie el motor:
  - serialización canónica por valor (NULL, int, float, str, bytes, fecha)
  - sha256 por columna sobre el stream ordenado por PK, en lotes (memoria cte.)
Muestreo: compara fila a fila una muestra determinista (pk % divisor == 0).
"""
from __future__ import annotations
import hashlib
import math
from .backends import quote_ident


def _canon(v) -> bytes:
    if v is None:
        return b"\x00NULL\x00"
    if isinstance(v, bool):
        return b"\x01" + str(int(v)).encode()
    if isinstance(v, int):
        return b"\x01" + str(v).encode()
    if isinstance(v, float):
        if math.isnan(v):
            return b"\x02NaN"
        return b"\x02" + repr(v).encode()
    if isinstance(v, bytes):
        return b"\x03" + v
    s = str(v)
    return b"\x04" + s.encode("utf-8")


def _ph(backend: str) -> str:
    return "%s" if backend in ("mysql", "postgres") else "?"


def table_count(con, backend: str, table: str) -> int:
    cur = con.cursor()
    try:
        cur.execute(f"SELECT COUNT(*) FROM {quote_ident(table, backend)}")
        return int(cur.fetchone()[0])
    finally:
        cur.close()


def column_checksums(con, backend: str, table: str, columns: list[str],
                     pk: str | None, batch_size: int = 5000) -> dict[str, str]:
    """sha256 hex por columna. Stream ordenado por PK, memoria constante."""
    q = lambda n: quote_ident(n, backend)
    cols_sql = ", ".join(q(c) for c in columns)
    order = f" ORDER BY {q(pk)} ASC" if pk else ""
    hashes = {c: hashlib.sha256() for c in columns}
    counts = {c: 0 for c in columns}
    nulls = {c: 0 for c in columns}
    cur = con.cursor()
    try:
        cur.execute(f"SELECT {cols_sql} FROM {q(table)}{order}")
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for row in rows:
                for i, col in enumerate(columns):
                    v = row[i]
                    hashes[col].update(_canon(v))
                    counts[col] += 1
                    if v is None:
                        nulls[col] += 1
    finally:
        cur.close()
    return {c: {"sha256": hashes[c].hexdigest(), "rows": counts[c], "nulls": nulls[c]} for c in columns}


def sample_rows(con, backend: str, table: str, columns: list[str],
                pk: str | None, divisor: int = 100, limit: int = 200) -> dict:
    """Muestra determinista: pk % divisor == 0 (o primeras N filas si no hay PK)."""
    q = lambda n: quote_ident(n, backend)
    cols_sql = ", ".join(q(c) for c in columns)
    cur = con.cursor()
    try:
        if pk and isinstance(divisor, int) and divisor > 1:
            if backend == "sqlite":
                cur.execute(f"SELECT {cols_sql} FROM {q(table)} WHERE ({q(pk)} % {_ph(backend)}) = 0 ORDER BY {q(pk)} LIMIT {int(limit)}", (divisor,))
            elif backend == "mysql":
                cur.execute(f"SELECT {cols_sql} FROM {q(table)} WHERE MOD({q(pk)}, %s) = 0 ORDER BY {q(pk)} LIMIT {int(limit)}", (divisor,))
            else:
                cur.execute(f"SELECT {cols_sql} FROM {q(table)} WHERE MOD({q(pk)}, %s) = 0 ORDER BY {q(pk)} LIMIT {int(limit)}", (divisor,))
        else:
            cur.execute(f"SELECT {cols_sql} FROM {q(table)} ORDER BY {q(pk) if pk else columns[0]} LIMIT {int(limit)}")
        rows = cur.fetchall()
    finally:
        cur.close()
    pk_idx = columns.index(pk) if pk in columns else 0
    return {r[pk_idx]: list(r) for r in rows}


def _norm_cell(v):
    """Normaliza para comparar entre motores (int vs '1', b'...' vs str, fechas)."""
    if v is None:
        return None
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def verify_table(src_con, dst_con, src_backend: str, dst_backend: str,
                 table: str, columns: list[str], pk: str | None,
                 batch_size: int = 5000, sample_divisor: int = 97,
                 sample_limit: int = 200) -> dict:
    report: dict = {"table": table, "ok": True, "checks": {}}
    try:
        n_src = table_count(src_con, src_backend, table)
        n_dst = table_count(dst_con, dst_backend, table)
    except Exception as e:  # tabla inexistente en destino (p.ej. verify sin migrate previo)
        report["ok"] = False
        report["checks"]["counts"] = {"src": None, "dst": None, "ok": False, "error": str(e)}
        return report
    report["checks"]["counts"] = {"src": n_src, "dst": n_dst, "ok": n_src == n_dst}
    if n_src != n_dst:
        report["ok"] = False

    cs_src = column_checksums(src_con, src_backend, table, columns, pk, batch_size)
    cs_dst = column_checksums(dst_con, dst_backend, table, columns, pk, batch_size)
    col_rep = {}
    for c in columns:
        ok = cs_src[c]["sha256"] == cs_dst[c]["sha256"]
        col_rep[c] = {"src": cs_src[c], "dst": cs_dst[c], "ok": ok}
        if not ok:
            report["ok"] = False
    report["checks"]["columns"] = col_rep

    s_src = sample_rows(src_con, src_backend, table, columns, pk, sample_divisor, sample_limit)
    s_dst = sample_rows(dst_con, dst_backend, table, columns, pk, sample_divisor, sample_limit)
    diffs = []
    for k, r in s_src.items():
        if k not in s_dst:
            diffs.append({"pk": k, "kind": "missing_in_dst"})
        elif [_norm_cell(v) for v in r] != [_norm_cell(v) for v in s_dst[k]]:
            diffs.append({"pk": k, "kind": "value_mismatch", "src": r, "dst": s_dst[k]})
    for k in s_dst:
        if k not in s_src:
            diffs.append({"pk": k, "kind": "extra_in_dst"})
    report["checks"]["sample"] = {"compared": len(s_src), "diffs": diffs[:20],
                                  "total_diffs": len(diffs), "ok": not diffs}
    if diffs:
        report["ok"] = False
    return report


def verify_all(src_con, dst_con, src_backend: str, dst_backend: str,
               schemas: list, batch_size: int = 5000) -> dict:
    out = {}
    for sch in schemas:
        cols = [c.name for c in sch.columns]
        out[sch.name] = verify_table(src_con, dst_con, src_backend, dst_backend,
                                     sch.name, cols, sch.single_pk, batch_size)
    return out
