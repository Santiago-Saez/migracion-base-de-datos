# dbmigrate — migración reanudable entre bases SQL

Cero dependencias (solo stdlib de Python ≥3.11). SQLite funciona tal cual;
MySQL/Postgres generan introspección y DDL, y solo piden su driver al conectar
(`pip install pymysql` / `pip install "psycopg[binary]"`).

```
proyecto/
  dbmigrate/            # herramienta
    backends.py         # conexión + introspección (information_schema / PRAGMA)
    typemap.py          # mapeo de tipos explícito (TOML, regex ordenadas)
    ddl.py              # generación del CREATE TABLE destino
    copy.py             # copia por lotes, memoria constante, reanudable
    verify.py           # conteos + checksums por columna + muestreo
    state.py            # estado JSON atómico (última clave por tabla)
    cli.py              # schema | migrate | verify
  config/typemap.ejemplo.toml
  demo/make_src.py      # genera demo_src.db con las trampas clásicas
  tests/test_migrate.py # ciclo corte→reanudación→verificación (unittest, stdlib)
```

## Uso

```bash
# 1. Ver qué DDL se generaría en destino (no toca nada)
python3 -m dbmigrate --src sqlite:///demo_src.db --dst sqlite:///demo_dst.db schema
python3 -m dbmigrate --src mysql://u:p@host/db --dst postgresql://u:p@host/db schema --output ddl.sql

# 2. Migrar todo (crea tablas + copia por lotes de 5000, guarda migrate_state.json)
python3 -m dbmigrate --src sqlite:///demo_src.db --dst sqlite:///demo_dst.db migrate

# 3. Verificar (conteos, sha256 por columna, muestreo fila a fila)
python3 -m dbmigrate --src sqlite:///demo_src.db --dst sqlite:///demo_dst.db verify

# URLs: sqlite:///relativa.db | sqlite:////absoluta.db | mysql://... | postgresql://...
# OJO: absoluta lleva CUATRO barras (sqlite:////tmp/x.db), como en SQLAlchemy.
```

## Copia por lotes en memoria constante (50 M de filas)

Keyset pagination sobre la PK, nunca `fetchall()`:

```sql
SELECT ... FROM t ORDER BY id ASC LIMIT 5000;            -- primer lote
SELECT ... FROM t WHERE id > :last ORDER BY id ASC LIMIT 5000;  -- siguientes
```

Solo un lote vive en RAM (`fetchmany` + `executemany`, commit por lote).
`--batch` ajusta el equilibrio memoria/velocidad (1000–10000 habitual).
Sin PK monocolumna no hay keyset: se usa `LIMIT/OFFSET` con aviso
(es O(n²) y **no** es reanudable por clave — ver trampas).

## Reanudable por tabla

- Estado en `migrate_state.json`: `{"tables": {"usuarios": {"last_key": 200, "rows_done": 200}}}`.
  Escritura atómica (tmp + `os.replace`), actualizado **tras cada lote confirmado**.
- Si se corta (Ctrl-C, caída, `--max-batches` en pruebas), repetir el mismo comando
  continúa desde `last_key`. `--only tabla` reintenta una sola tabla.
- `--from-keys '{"usuarios": 200}'` fuerza el punto de arranque (ignora el state).
- Idempotencia: SQLite usa `INSERT OR REPLACE`, Postgres `ON CONFLICT DO NOTHING`;
  en MySQL sin PK/UNIQUE un reintento **puede duplicar** — migra primero el esquema
  con su PK y verifica conteos después.

```bash
# simular un corte tras 1 lote y continuar:
python3 -m dbmigrate --src ... --dst ... --only usuarios migrate --max-batches 1
python3 -m dbmigrate --src ... --dst ... --only usuarios migrate   # sigue en last_key
```

## Mapeo de tipos explícito

`--typemap config/typemap.ejemplo.toml`. Secciones `["origen.destino"]`
(`sqlite|mysql|postgres`), reglas regex en orden, primera que casa gana,
`KEEP` conserva el tipo. Ejemplo:

```toml
["mysql.postgres"]
"^TINYINT\\(1\\)$" = "BOOLEAN"
"^BIGINT.*UNSIGNED.*$" = "NUMERIC(20)"
"^ENUM.*|SET.*$" = "TEXT"
```

Sin fichero se usa la matriz interna (`typemap.py::DEFAULT_TOML`).
La herramienta **encontró ella misma** un error de mapeo durante el desarrollo:
`TINYINT` caía al fallback `TEXT`, la verificación lo marcó
(`columna edad: src=4b4b… dst=f3b6…`) y se corrigió la regla — ese es el flujo previsto:
mapeo explícito + verificación que muerde.

## Verificación

1. **Conteos** `COUNT(*)` origen vs destino.
2. **Checksum por columna**: `sha256` sobre serialización canónica
   (`NULL→∅`, int/float/text/bytes/blob/fecha normalizados), stream ordenado por PK
   en lotes — comparable **entre motores distintos**, memoria constante.
3. **Muestreo determinista** (`pk % 97 == 0`, 200 filas): comparación celda a celda
   con diffs impresos. Determinista a propósito: un `TABLESAMPLE` aleatorio no es
   reproducible entre dos ejecuciones.

Salida: `[OK]/[FAIL]` por tabla y columna, más `VERIFICACIÓN GLOBAL: OK/FALLOS`
(exit code 1 si falla). `--output informe.json` guarda el detalle.

## Trampas documentadas (las que muerden de verdad)

Probadas con `demo/make_src.py` (`edad=255`, fecha `'0000-00-00'`, `'2024-02-30 25:61:61'`,
`'ana'` vs `'ANA'` con `COLLATE NOCASE`, emoji, `NULL` vs `''`, tabla sin PK).

1. **Fechas cero e inválidas** (`'0000-00-00'`, `'2024-02-30 25:61:61'`). MySQL las
   permite según `sql_mode`; Postgres las rechaza y Python `datetime` no las representa.
   Esta herramienta las migra **como TEXT sin validar** (nunca `strptime` en el camino)
   y deja la limpieza al destino. Si tu columna es `TIMESTAMP`, decide antes:
   `NULLIF(col,'0000-00-00…')` en origen o `TEXT` + saneo posterior. El checksum las
   compara como cadenas, así que cualquier "arreglo silencioso" del driver salta en verify.
2. **Enteros sin signo**. `BIGINT UNSIGNED` (hasta 2⁶⁴−1) no cabe en `BIGINT` de Postgres
   (hasta 2⁶³−1): el mapeo usa `NUMERIC(20)`. `TINYINT(1)` suele ser booleano encubierto
   (ORMs), pero `TINYINT(1) UNSIGNED` guarda 0..255 — mapearlo a `BOOLEAN` destruye datos;
   ordena la regla `UNSIGNED` antes que la del `(1)`. Revisa siempre `INT UNSIGNED` →
   `BIGINT`, no `INTEGER`.
3. **Colaciones**. `VARCHAR COLLATE utf8mb4_unicode_ci` (MySQL, case-insensitive) vs
   Postgres (case-sensitive por defecto): `'ana'` y `'ANA'` son iguales en origen y
   distintas en destino → UNIQUE violations al migrar o joins que cambian de resultado.
   Decide: `CITEXT`, `COLLATE "und-x-icu"` / columna normalizada lowercase, o aceptar
   duplicados. En SQLite la demo usa `COLLATE NOCASE` para reproducirlo.
4. **`utf8` ≠ `utf8mb4`**. El `utf8` de MySQL son 3 bytes: el emoji `🎉` se corrompe
   (`Incorrect string value`). Origen debe leerse en `utf8mb4` y destino en `UTF8`;
   la herramienta fija `charset=utf8mb4` en MySQL. El checksum por columna detecta
   mojibake (`4b4b… ≠ f3b6…`).
5. **`NULL` vs `''`**. Oracle trata `''` como `NULL`; Postgres/MySQL no. Un `NOT NULL
   DEFAULT ''` migrado con defaults saneados puede convertir `NULL→''` o viceversa.
   Compara `nulls src/dst` en el informe: si difieren sin explicación, el mapeo de
   defaults mintió.
6. **Tablas sin PK**. Sin clave monocolumna no hay keyset: fallback `LIMIT/OFFSET`
   (cada lote re-escanea desde el inicio: O(n²), y si el origen cambia a la vez,
   filas saltadas/duplicadas). Estrategia: migrar con `--batch` grande en ventana
   quieta, o añadir PK/`ROWID` temporal en origen. Nunca es reanudable por clave.
7. **PK compuestas / no numéricas**. El keyset `WHERE pk > ?` solo vale para PK
   monocolumna ordenable; con compuestas la herramienta degrada a OFFSET con el mismo
   aviso. Para 50 M de filas con PK compuesta, migra por rangos del primer componente.
8. **AUTO_INCREMENT vs IDENTITY/SEQUENCE**. `INT AUTO_INCREMENT` → Postgres
   `INTEGER GENERATED BY DEFAULT AS IDENTITY` (no `SERIAL`, obsoleto) y hay que
   avanzar la secuencia tras la carga (`setval(max(id))`) o el primer INSERT falla
   con duplicate key. SQLite `AUTOINCREMENT` se conserva tal cual.
9. **`ENUM`/`SET`**. No existen fuera de MySQL: se migran a `TEXT` y el CHECK
   hay que recrearlo a mano en destino. Valores fuera del ENUM (insertados con
   `sql_mode` laxo) llegan igual como texto — el muestreo los muestra.
10. **Defaults con sintaxis propietaria**. `'abc'::text`, `now()`, `b'1'`, `CURRENT_TIMESTAMP
    ON UPDATE CURRENT_TIMESTAMP` no compilan en destino. `ddl.py` los sanea
    (`'x'::text→'x'`, `now()→CURRENT_TIMESTAMP`) y lo que no entiende lo deja pasar
    a propósito para que falle **en voz alta** en el CREATE, nunca silencioso.
11. **BLOB vs TEXT y finales de línea**. `BLOB`→`BYTEA`/`LONGBLOB`, jamás a `TEXT`
    (las collations y `\r\n` vs `\n` reescribirían bytes). El checksum distingue
    `b"\x00\x01"` de `"\\x00\\x01"`.
12. **NaN / ±Infinity en floats**. Válidos en Postgres y Python, inválidos en MySQL:
    llegan como error o como `NULL` según driver. El checksum los canoniza (`NaN`
    explícito) para que el cambio cante en vez de pasar de puntillas.

## Límites conocidos

- Sin PK monocolumna: copia con OFFSET (lenta, no reanudable por clave).
- PK compuesta: se detecta y se usa OFFSET con aviso.
- MySQL sin UNIQUE: el reintento puede duplicar (documentado arriba).
- Tipos exóticos (`GEOMETRY`, `INTERVAL`, ` cited`) caen al fallback `TEXT`:
  revísalos en `schema --output` antes de migrar.
