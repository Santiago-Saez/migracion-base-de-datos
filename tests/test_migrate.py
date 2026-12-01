"""Test de extremo a extremo con stdlib unittest (sqlite -> sqlite)."""
import json
import os
import sqlite3
import tempfile
import unittest

from dbmigrate.backends import connect, list_tables, get_table_schema
from dbmigrate.typemap import load_typemap
from dbmigrate.ddl import generate_create_table
from dbmigrate.copy import migrate_all
from dbmigrate.verify import verify_all


def make_src(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, v BLOB, f REAL, n TEXT)")
    data = [(i, f"n{i}", f"v{i}".encode(), i * 0.5, None if i % 2 else "x") for i in range(1, 501)]
    con.executemany("INSERT INTO t VALUES (?,?,?,?,?)", data)
    # tabla sin pk
    con.execute("CREATE TABLE s (dato TEXT)")
    con.executemany("INSERT INTO s VALUES (?)", [("a",), ("b",)])
    con.commit()
    con.close()


class TestMigrate(unittest.TestCase):
    def test_full_cycle_con_corte_y_reanudacion(self):
        with tempfile.TemporaryDirectory() as d:
            src_p = os.path.join(d, "src.db")
            dst_p = os.path.join(d, "dst.db")
            state = os.path.join(d, "state.json")
            make_src(src_p)
            src, dst = connect(f"sqlite:///{src_p}"), connect(f"sqlite:///{dst_p}")
            mapper = load_typemap(None)
            tables = list_tables(src, "sqlite")
            schemas = [get_table_schema(src, "sqlite", t) for t in tables]
            for sch in schemas:
                dst.execute(generate_create_table(sch, mapper, "sqlite", "sqlite"))
            dst.commit()
            # 1) migro solo 2 lotes de t (batch 100) -> corte simulado
            r1 = migrate_all(src, dst, "sqlite", "sqlite", schemas, batch_size=100,
                             state_path=state, only=["t"], max_batches_per_table=2)
            self.assertEqual(r1["t"]["rows"], 200)
            mid = json.load(open(state))["tables"]["t"]["last_key"]
            self.assertEqual(mid, 200)
            # 2) reanudo sin from_keys: debe continuar desde 200 y llegar a 500
            r2 = migrate_all(src, dst, "sqlite", "sqlite", schemas, batch_size=100,
                             state_path=state, only=["t"])
            n = dst.execute("SELECT COUNT(*) FROM t").fetchone()[0]
            self.assertEqual(n, 500)
            # 3) migro tabla sin pk (fallback offset)
            migrate_all(src, dst, "sqlite", "sqlite", schemas, batch_size=100,
                        state_path=state, only=["s"])
            # 4) verificación global OK
            rep = verify_all(src, dst, "sqlite", "sqlite", schemas)
            self.assertTrue(all(v["ok"] for v in rep.values()), rep)
            src.close()
            dst.close()


if __name__ == "__main__":
    unittest.main()
