from flask import Blueprint, flash, redirect, render_template, request, url_for

from tienda.propio import sincro_ml, ventas_auto
from tienda.propio.repo import movimientos
from tienda.propio.web.util import con_errores, excel_descarga, numero

bp = Blueprint("salidas", __name__, url_prefix="/salidas")

CANALES = ["Local", "Mercado Libre", "Web", "Otro", "Merma"]
# (campo, concepto guardado, etiqueta, por_unidad). La comisión acepta $ o % (ej: 13%)
CARGOS = [("comision", "Comisión ML", "Comisión ML por unidad ($ o %)", True),
          ("cargo_fijo", "Cargo fijo ML", "Cargo fijo por unidad", True),
          ("envio", "Envío", "Envío (total de la orden)", False),
          ("otros", "Otros", "Otros cargos (total)", False)]
COLUMNAS = [("fecha", "Fecha"), ("codigo", "Código"), ("nombre", "Producto"), ("canal", "Canal"),
            ("orden_ml", "Orden ML"), ("cantidad", "Cant."), ("venta_bruta", "Cobrado"),
            ("venta_neta", "Venta neta"), ("costo_producto", "Costo"), ("costos_extra", "Cargos ML"),
            ("ganancia", "Ganancia")]
COL_COSTOS = [("fecha", "Fecha"), ("orden_ml", "Orden ML"), ("codigo", "Código"), ("nombre", "Producto"),
              ("concepto", "Concepto"), ("monto", "Monto")]
DINERO = {"venta_bruta", "venta_neta", "costo_producto", "costos_extra", "ganancia"}


def _cargos(form, cantidad, precio):
    """Cargos ya en total de la venta: {concepto: monto}."""
    costos = {}
    for campo, concepto, _, por_unidad in CARGOS:
        texto = form.get(campo, "").strip()
        monto = precio * numero(texto[:-1]) / 100 if texto.endswith("%") else numero(texto)
        costos[concepto] = round(monto * cantidad if por_unidad else monto)
    return costos


def _para_editar(m):
    """Los cargos se guardan en total; los por unidad se muestran divididos."""
    campos = {concepto: campo for campo, concepto, _, _ in CARGOS}
    por_unidad = {concepto for _, concepto, _, pu in CARGOS if pu}
    otros = 0
    for c in movimientos.costos(m["id"]):
        if c["concepto"] in por_unidad:
            m[campos[c["concepto"]]] = round(c["monto"] / m["cantidad"])
        elif c["concepto"] == "Envío":
            m["envio"] = c["monto"]
        else:
            otros += c["monto"]
    m["otros"] = otros or ""
    return m


@bp.get("/")
def index():
    m = movimientos.obtener(int(request.args["id"])) if request.args.get("id") else None
    if m and m["tipo"] != "SALIDA":
        m = None
    return render_template("propio/salidas.html", m=_para_editar(m) if m else {}, canales=CANALES, cargos=CARGOS,
                           pendientes=ventas_auto.pendientes(), inicio_ml=ventas_auto.inicio_ml(),
                           filas=movimientos.ultimas_ventas(), columnas=COLUMNAS, dinero=DINERO)


@bp.post("/guardar")
@con_errores
def guardar():
    f = request.form
    if not f.get("producto_id"):
        raise ValueError("Primero pistolea o busca un producto")
    canal = f.get("canal", CANALES[0])
    cantidad = numero(f["cantidad"], int)
    precio = 0 if canal == "Merma" else numero(f["precio"], int)
    costos = _cargos(f, cantidad, precio)
    datos = (int(f["producto_id"]), f["fecha"], cantidad, precio, canal,
             f.get("orden_ml", "").strip(), f.get("nota", "").strip())
    antes = movimientos.obtener(int(f["id"]))["producto_id"] if f.get("id") else None
    if f.get("id"):
        mid = int(f["id"])
        movimientos.editar_salida(mid, *datos)
    else:
        mid = movimientos.salida(*datos)
    movimientos.guardar_costos(mid, costos)
    flash("Venta guardada", "ok")
    if canal != "Mercado Libre":  # una venta de ML ya bajó el stock allá
        sincro_ml.avisar(datos[0], antes)
    return redirect(url_for(".index"))


@bp.post("/<int:mid>/eliminar")
@con_errores
def eliminar(mid):
    m = movimientos.obtener(mid) or {}
    movimientos.eliminar_salida(mid)
    flash("Venta eliminada: el stock vuelve a bodega", "ok")
    if m.get("canal") != "Mercado Libre":
        sincro_ml.avisar(m.get("producto_id"))
    return redirect(url_for(".index"))


@bp.get("/excel")
def excel():
    return excel_descarga("ventas", [("Ventas", COLUMNAS, movimientos.ultimas_ventas(), DINERO),
                                     ("Cargos por venta", COL_COSTOS, movimientos.todos_los_costos(), {"monto"})])
