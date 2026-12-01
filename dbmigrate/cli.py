"""CLI: schema | migrate | verify | all . Solo stdlib (argparse)."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

from .backends import connect, parse_url, list_tables, get_table_schema
from .typemap import load_typemap
from .ddl import generate_create_table
from .copy import migrate_all
from .verify import verify_all


def cmd_schema(a) -> int:
    src = connect(a.src)
    src_backend, _ = parse_url(a.src)
    _, dst_dsn = parse_url(a.dst) if a.dst else (None, None)
    from .backends import quote_ident as _q  # noqa
    dst_backend = parse_url(a.dst)[0] if a.dst else src_backend
    mapper = load_typemap(a.typemap)
    tables = [a.only] if a.only else list_tables(src, src_backend)
    ddls = []
    for t in tables:
        sch = get_table_schema(src, src_backend, t)
        ddl = generate_create_table(sch, mapper, src_backend, dst_backend)
        ddls.append(ddl)
        if not a.output:
            print(f"-- {t} (origen: {src_backend}, pk={sch.pk_columns or 'SIN-PK'})")
            print(ddl + "\n")
    if a.output:
        Path(a.output).write_text("\n\n".join(ddls) + "\n", encoding="utf-8")
        print(f"DDL de {len(ddls)} tablas -> {a.output}")
    src.close()
    return 0


def _ensure_dest_tables(src_con, dst_con, src_backend, dst_backend, tables, mapper, apply: bool):
    schemas = [get_table_schema(src_con, src_backend, t) for t in tables]
    for sch in schemas:
        ddl = generate_create_table(sch, mapper, src_backend, dst_backend)
        print(f"-- {sch.name}:\n{ddl}")
        if apply:
            dst_con.execute(ddl)
    if apply:
        dst_con.commit()
    return schemas


def cmd_migrate(a) -> int:
    src = connect(a.src)
    dst = connect(a.dst)
    src_backend, _ = parse_url(a.src)
    dst_backend, _ = parse_url(a.dst)
    mapper = load_typemap(a.typemap)
    tables = [a.only] if a.only else list_tables(src, src_backend)
    schemas = _ensure_dest_tables(src, dst, src_backend, dst_backend, tables, mapper, apply=not a.no_create)
    from_keys = json.loads(a.from_keys) if a.from_keys else None
    res = migrate_all(src, dst, src_backend, dst_backend, schemas, a.batch,
                      a.state, [a.only] if a.only else None, from_keys, a.max_batches)
    print(json.dumps(res, indent=2, default=str))
    src.close()
    dst.close()
    return 0


def cmd_verify(a) -> int:
    src = connect(a.src)
    dst = connect(a.dst)
    src_backend, _ = parse_url(a.src)
    dst_backend, _ = parse_url(a.dst)
    tables = [a.only] if a.only else list_tables(src, src_backend)
    schemas = [get_table_schema(src, src_backend, t) for t in tables]
    report = verify_all(src, dst, src_backend, dst_backend, schemas, a.batch)
    ok_all = all(r["ok"] for r in report.values())
    if a.output:
        Path(a.output).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    for t, r in report.items():
        c = r["checks"]["counts"]
        flag = "OK " if r["ok"] else "FAIL"
        print(f"[{flag}] {t}: src={c['src']} dst={c['dst']}")
        for col, cr in r["checks"]["columns"].items():
            if not cr["ok"]:
                print(f"       columna {col}: src={cr['src']['sha256'][:12]} dst={cr['dst']['sha256'][:12]} "
                      f"(nulls {cr['src']['nulls']}/{cr['dst']['nulls']})")
        s = r["checks"]["sample"]
        if not s["ok"]:
            print(f"       muestreo: {s['total_diffs']} diffs (comparadas {s['compared']})")
            for d in s["diffs"][:5]:
                print(f"         {d}")
    print("VERIFICACIÓN GLOBAL:", "OK" if ok_all else "FALLOS")
    return 0 if ok_all else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dbmigrate", description="Migración SQL reanudable, por lotes, con verificación")
    p.add_argument("--src", required=True, help="URL origen: sqlite:///orig.db | mysql://... | postgresql://...")
    p.add_argument("--dst", help="URL destino (requerida salvo en algunos usos de schema)")
    p.add_argument("--typemap", default=None, help="TOML de mapeo de tipos (por defecto, matriz interna)")
    p.add_argument("--batch", type=int, default=5000, help="tamaño de lote (def. 5000)")
    p.add_argument("--state", default="migrate_state.json", help="fichero de reanudación")
    p.add_argument("--only", default=None, help="una sola tabla (reanudable por tabla)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("schema", help="introspección + DDL destino")
    s.add_argument("--output", default=None)
    s.set_defaults(fn=cmd_schema)

    m = sub.add_parser("migrate", help="crear tablas + copiar por lotes (reanudable)")
    m.add_argument("--no-create", action="store_true", help="no ejecutar CREATE TABLE, solo copiar")
    m.add_argument("--from-keys", default=None, help='JSON {"tabla": ultima_clave} para continuar desde clave')
    m.add_argument("--max-batches", type=int, default=None, help="límite de lotes (simular corte)")
    m.set_defaults(fn=cmd_migrate)

    v = sub.add_parser("verify", help="conteos + checksums por columna + muestreo")
    v.add_argument("--output", default=None)
    v.set_defaults(fn=cmd_verify)
    return p


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd in ("migrate", "verify") and not a.dst:
        print("error: --dst es obligatorio para migrate/verify", file=sys.stderr)
        return 2
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
