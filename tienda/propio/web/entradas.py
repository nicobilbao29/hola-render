from flask import Blueprint, flash, redirect, render_template, request, url_for

from tienda.propio import importar, sincro_ml
from tienda.propio.repo import movimientos
from tienda.propio.web.util import archivo_subido, con_errores, excel_descarga, numero

bp = Blueprint("entradas", __name__, url_prefix="/entradas")

COLUMNAS = [("fecha", "Fecha"), ("codigo", "Código"), ("nombre", "Producto"), ("cantidad", "Cant."),
            ("neto_u", "Neto u."), ("iva_u", "IVA u."), ("bruto_u", "Costo u."), ("total_neto", "Total neto"),
            ("total_iva", "Total IVA"), ("total", "Total"), ("documento", "Documento")]
DINERO = {"neto_u", "iva_u", "bruto_u", "total_neto", "total_iva", "total"}
DOCUMENTOS = ["Factura", "Boleta", "Sin documento"]


@bp.get("/")
def index():
    m = movimientos.obtener(int(request.args["id"])) if request.args.get("id") else None
    if m and m["tipo"] != "ENTRADA":
        m = None
    if m:  # en el formulario se muestra lo pagado por unidad (con IVA)
        m["costo"] = round(m["costo_unitario"] * (1 + m["iva_pct"] / 100))
        m["doc_tipo"] = "Factura" if m["iva_pct"] else "Boleta"
    return render_template("propio/entradas.html", m=m or {}, documentos=DOCUMENTOS,
                           filas=movimientos.ultimas_entradas(), columnas=COLUMNAS, dinero=DINERO)


@bp.post("/guardar")
@con_errores
def guardar():
    f = request.form
    if not f.get("producto_id"):
        raise ValueError("Primero pistolea o busca un producto")
    datos = (int(f["producto_id"]), f["fecha"], numero(f["cantidad"], int), numero(f["costo"]),
             f.get("doc_tipo") == "Factura", f.get("documento", "").strip(), f.get("nota", "").strip())
    antes = movimientos.obtener(int(f["id"]))["producto_id"] if f.get("id") else None
    if f.get("id"):
        movimientos.editar_entrada(int(f["id"]), *datos)
    else:
        movimientos.entrada(*datos)
    flash("Compra guardada", "ok")
    sincro_ml.avisar(datos[0], antes)
    return redirect(url_for(".index"))


@bp.post("/<int:mid>/eliminar")
@con_errores
def eliminar(mid):
    pid = (movimientos.obtener(mid) or {}).get("producto_id")
    movimientos.eliminar_entrada(mid)
    flash("Compra eliminada", "ok")
    sincro_ml.avisar(pid)
    return redirect(url_for(".index"))


@bp.get("/excel")
def excel():
    return excel_descarga("compras", [("Compras", COLUMNAS, movimientos.ultimas_entradas(), DINERO)])


@bp.post("/importar")
@con_errores
def importar_excel():
    compras, unidades = importar.importar_entradas(archivo_subido())
    flash(f"Importadas {compras} compras ({unidades} unidades ingresadas al stock)", "ok")
    return redirect(url_for(".index"))


@bp.get("/plantilla")
def plantilla():
    return excel_descarga("plantilla_compras",
                          importar.plantilla(importar.COLS_ENTRADAS, importar.EJEMPLO_ENTRADAS))
