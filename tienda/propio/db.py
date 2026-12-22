import sqlite3
from contextlib import closing
from pathlib import Path

from tienda.propio import config

SCHEMA = Path(__file__).with_name("schema.sql")


def conectar():
    cn = sqlite3.connect(config.RUTA_DB, timeout=10)
    cn.row_factory = sqlite3.Row
    cn.execute("PRAGMA foreign_keys = ON")  # para ON DELETE CASCADE
    return cn


def _sql(sql):
    """Los repos usan %s (estilo MySQL); SQLite usa ?."""
    return sql.replace("%s", "?")


def inicializar():
    """Crea tablas, datos base y vistas (ejecuta schema.sql)."""
    with closing(conectar()) as cn:
        cn.executescript(SCHEMA.read_text(encoding="utf-8"))


def consultar(sql, params=()):
    with closing(conectar()) as cn:
        return [dict(f) for f in cn.execute(_sql(sql), params).fetchall()]


def uno(sql, params=()):
    filas = consultar(sql, params)
    return filas[0] if filas else None


def ejecutar(sql, params=()):
    with closing(conectar()) as cn:
        cur = cn.execute(_sql(sql), params)
        cn.commit()
        return cur.lastrowid
