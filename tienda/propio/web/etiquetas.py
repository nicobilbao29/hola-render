"""Etiquetas: vista previa, PDF (el navegador lo imprime) e impresión directa en Windows."""
from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, session, url_for

from tienda.propio import etiquetas
from tienda.propio.repo import productos
from tienda.propio.web.util import con_errores, numero

bp = Blueprint("etiquetas", __name__, url_prefix="/etiquetas")

COL_COLA = [("codigo", "Código"), ("nombre", "Producto"), ("talla", "Talla"), ("copias", "Copias")]


def _cola():
    """La cola vive en la sesión del navegador: {pid: copias}."""
    return session.setdefault("cola", {})


def _items(cola):
    items = [(productos.obtener(int(pid)), n) for pid, n in cola.items()]
    return [(p, n) for p, n in items if p]


def _copias(texto):
    n = numero(texto, int)
    if n < 1:
        raise ValueError("Copias debe ser al menos 1")
    return n


def _producto(pid):
    p = productos.obtener(int(pid)) if pid else None
    if not p:
        raise ValueError("Primero busca un producto (código o nombre)")
    return p


@bp.get("/")
def index():
    filas = [{**p, "copias": n} for p, n in _items(_cola())]
    return render_template("propio/etiquetas.html", cola=filas, columnas=COL_COLA)


@bp.get("/<int:pid>.png")
def vista(pid):
    p = productos.obtener(pid) or abort(404)
    return send_file(etiquetas.png(etiquetas.imagen(p)), mimetype="image/png")


@bp.post("/imprimir")
@con_errores
def imprimir():
    """Botón 'PDF' o 'Directo': de un producto o de toda la cola."""
    f = request.form
    if f.get("origen") == "cola":
        items = _items(_cola())
        if not items:
            raise ValueError("La cola está vacía")
    else:
        items = [(_producto(f.get("producto_id")), _copias(f.get("copias")))]
    if f.get("modo") == "directo":
        try:
            impresora = etiquetas.imprimir(items)
        except ImportError:
            raise ValueError("La impresión directa solo funciona en Windows (pip install pywin32)") from None
        flash(f"Enviado a {impresora}", "ok")
        return redirect(url_for(".index"))
    return send_file(etiquetas.pdf(items), mimetype="application/pdf", download_name="etiquetas.pdf")


@bp.post("/cola/agregar")
@con_errores
def agregar():
    p = _producto(request.form.get("producto_id"))
    cola = _cola()
    cola[str(p["id"])] = cola.get(str(p["id"]), 0) + _copias(request.form.get("copias"))
    session.modified = True
    return redirect(url_for(".index"))


@bp.post("/cola/<int:pid>/quitar")
def quitar(pid):
    _cola().pop(str(pid), None)
    session.modified = True
    return redirect(url_for(".index"))


@bp.post("/cola/vaciar")
def vaciar():
    session.pop("cola", None)
    return redirect(url_for(".index"))
