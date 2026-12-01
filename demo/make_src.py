"""Crea una BD origen sqlite con las trampas clásicas para probar la migración."""
import sqlite3, pathlib

DST = pathlib.Path(__file__).parent.parent / "demo_src.db"

DDL = """
CREATE TABLE usuarios (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  nombre VARCHAR(100) NOT NULL,
  email VARCHAR(255),
  edad TINYINT,                 -- simula TINYINT UNSIGNED de MySQL (0..255)
  saldo DECIMAL(10,2),
  creado DATETIME,              -- incluye '0000-00-00 00:00:00' (fecha cero MySQL)
  activo BOOLEAN,
  avatar BLOB,
  nota TEXT COLLATE NOCASE      -- colación case-insensitive
);
CREATE TABLE sin_pk (dato TEXT);  -- tabla sin PK: usa fallback OFFSET
"""

con = sqlite3.connect(DST)
con.executescript("DROP TABLE IF EXISTS usuarios; DROP TABLE IF EXISTS sin_pk;" + DDL)
rows = [
    (1, "Ana", "ana@x.com", 255, "100.50", "2024-01-01 10:00:00", 1, b"\x00\x01", "Hola"),
    (2, "ana", "ANA@x.com", 0, "0.00", "0000-00-00 00:00:00", 1, None, None),  # fecha cero + NULL vs ''
    (3, "Zoë 🎉", "zoe@x.com", 200, "99999999.99", "2024-02-30 25:61:61", 0, b"\xff\xfe", ""),  # utf8 + fecha inválida
    (4, "Pepe", None, None, None, None, None, None, "  espacios  "),
]
con.executemany("INSERT INTO usuarios VALUES (?,?,?,?,?,?,?,?,?)", rows)
con.executemany("INSERT INTO sin_pk VALUES (?)", [("a",), ("b",), ("c",)])
con.commit()
print(f"origen demo: {DST} ({con.execute('SELECT COUNT(*) FROM usuarios').fetchone()[0]} usuarios)")
con.close()
