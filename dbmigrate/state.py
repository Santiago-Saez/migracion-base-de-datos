"""Estado de reanudación: última clave copiada por tabla (JSON atómico)."""
from __future__ import annotations
import json
import os
import tempfile
from pathlib import Path


def load_state(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {"tables": {}}
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("tables", {})
    return data


def save_state(path: str | Path, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_last_key(state: dict, table: str):
    return state.get("tables", {}).get(table, {}).get("last_key")


def set_last_key(state: dict, table: str, last_key, rows_done: int = 0):
    t = state.setdefault("tables", {}).setdefault(table, {})
    t["last_key"] = last_key
    t["rows_done"] = t.get("rows_done", 0) + rows_done
