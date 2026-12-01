"""Copia por lotes con memoria constante (keyset pagination + fetchmany).

Contrato de memoria: solo se retiene un lote en RAM (batch_size filas).
Nunca fetchall(). El cursor origen es forward-only; el destino usa
executemany por lote dentro de una transacción por lote.
"""
from __future__ import annotations
import time
from .backends import quote_ident
from .state import load_state, save_state, get_last_key, set_last_key


def _ph(backend: str) -> str:
    return "%s" if backend in ("mysql", "postgres") else "?"


def _select_batch_sql(table: str, columns: list[str], pk: str | None,
                      backend: str, batch: int, has_where: bool) -> str:
    q = lambda n: quote_ident(n, backend)
    cols = ", ".join(q(c) for c in columns)
    sql = f"SELECT {cols} FROM {q(table)}"
    if pk and has_where:
        sql += f" WHERE {q(pk)} > {_ph(backend)} ORDER BY {q(pk)} ASC LIMIT {batch}"
    elif pk:
        sql += f" ORDER BY {q(pk)} ASC LIMIT {batch}"
    else:
        sql += f" LIMIT {batch} OFFSET {_ph(backend)}"  # fallback sin PK (ver trampas)
    return sql


def _insert_sql(table: str, columns: list[str], backend: str) -> str:
    q = lambda n: quote_ident(n, backend)
    cols = ", ".join(q(c) for c in columns)
    vals = ", ".join([_ph(backend)] * len(columns))
    verb = "INSERT OR REPLACE" if backend == "sqlite" else "INSERT"
    if backend == "postgres":
        return f"{verb} INTO {q(table)} ({cols}) VALUES ({vals}) ON CONFLICT DO NOTHING"
    return f"{verb} INTO {q(table)} ({cols}) VALUES ({vals})"


def migrate_table(src_con, dst_con, src_backend: str, dst_backend: str,
                  table: str, columns: list[str], pk: str | None,
                  batch_size: int = 5000, state_path: str | None = None,
                  state: dict | None = None, from_key=None,
                  max_batches: int | None = None) -> dict:
    """Copia una tabla. Devuelve {'rows': n, 'batches': b, 'last_key': k}.

    - Reanudable: parte de from_key o del state[table].last_key.
    - Idempotente en destinos que soporten OR REPLACE / ON CONFLICT DO NOTHING;
      en MySQL sin PK única puede duplicar si se reintenta (documentado).
    """
    if state_path and state is None:
        state = load_state(state_path)
    last_key = from_key if from_key is not None else (get_last_key(state, table) if state is not None else None)
    if pk is None and last_key is not None:
        raise ValueError(f"tabla {table!r} sin PK: no se puede reanudar por clave; usa migración completa")

    offset = 0
    if pk is None and state is not None:
        offset = int(state.get("tables", {}).get(table, {}).get("rows_done", 0))

    src_cur = src_con.cursor()
    dst_cur = dst_con.cursor()
    insert_sql = _insert_sql(table, columns, dst_backend)
    pk_idx = columns.index(pk) if pk else None

    rows_total = 0
    batches = 0
    t0 = time.time()
    try:
        while True:
            if pk:
                sql = _select_batch_sql(table, columns, pk, src_backend, batch_size, has_where=last_key is not None)
                params = (last_key,) if last_key is not None else ()
                src_cur.execute(sql, params)
                # fetchmany en bucle para no retener más de un lote
                batch_rows: list = []
                while len(batch_rows) < batch_size:
                    chunk = src_cur.fetchmany(batch_size - len(batch_rows))
                    if not chunk:
                        break
                    batch_rows.extend(chunk)
            else:
                sql = _select_batch_sql(table, columns, None, src_backend, batch_size, has_where=False)
                src_cur.execute(sql, (offset,))
                batch_rows = src_cur.fetchmany(batch_size)

            if not batch_rows:
                break
            dst_cur.executemany(insert_sql, batch_rows)
            dst_con.commit()

            rows_total += len(batch_rows)
            batches += 1
            if pk_idx is not None:
                last_key = batch_rows[-1][pk_idx]
            else:
                offset += len(batch_rows)
            if state is not None:
                if pk:
                    set_last_key(state, table, last_key, len(batch_rows))
                else:
                    st = state.setdefault("tables", {}).setdefault(table, {})
                    st["rows_done"] = offset
                    st["last_key"] = None
                if state_path:
                    save_state(state_path, state)
            print(f"  [{table}] lote {batches}: {len(batch_rows)} filas (total {rows_total}, last_key={last_key})", flush=True)
            if max_batches is not None and batches >= max_batches:
                break  # útil para simular interrupciones en tests
            if len(batch_rows) < batch_size:
                break
    finally:
        src_cur.close()
        dst_cur.close()
    dt = time.time() - t0
    print(f"  [{table}] OK: {rows_total} filas en {batches} lotes ({dt:.1f}s, ~{rows_total/max(dt,1e-6):.0f} filas/s)")
    return {"rows": rows_total, "batches": batches, "last_key": last_key}


def migrate_all(src_con, dst_con, src_backend: str, dst_backend: str,
                schemas: list, batch_size: int = 5000,
                state_path: str | None = None, only: list[str] | None = None,
                from_keys: dict | None = None, max_batches_per_table: int | None = None) -> dict:
    from .backends import get_table_schema
    state = load_state(state_path) if state_path else {"tables": {}}
    result: dict = {}
    tables = [s.name if hasattr(s, "name") else s for s in schemas]
    if only:
        tables = [t for t in tables if t in set(only)]
    for table in tables:
        sch = next((s for s in schemas if getattr(s, "name", s) == table), None)
        if sch is None:
            sch = get_table_schema(src_con, src_backend, table)
        cols = [c.name for c in sch.columns]
        fk = (from_keys or {}).get(table)
        r = migrate_table(src_con, dst_con, src_backend, dst_backend, table, cols,
                          sch.single_pk, batch_size, state_path, state, fk,
                          max_batches_per_table)
        result[table] = r
    return result
