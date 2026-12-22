"""JSON para el buscador de productos (pistola o nombre)."""
from flask import Blueprint, jsonify, request

from tienda.propio.repo import productos

bp = Blueprint("api", __name__, url_prefix="/api/productos")

CAMPOS = ("id", "codigo", "nombre", "talla", "color", "bodega", "ubicacion", "stock", "costo_prom")


def _json(p):
    return {k: p[k] for k in CAMPOS}


@bp.get("/")
def buscar():
    q = request.args.get("q", "").strip()
    return jsonify([_json(p) for p in productos.buscar(q)[:40]] if len(q) >= 2 else [])


@bp.get("/codigo/<path:codigo>")
def por_codigo(codigo):
    p = productos.por_codigo(codigo.strip())
    return jsonify(_json(p)) if p else (jsonify(error="No encontrado"), 404)


@bp.get("/<int:pid>")
def obtener(pid):
    p = productos.obtener(pid)
    return jsonify(_json(p)) if p else (jsonify(error="No encontrado"), 404)
