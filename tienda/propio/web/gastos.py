from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for

from tienda.propio.repo import gastos, catalogos
from tienda.propio.web.util import con_errores, excel_descarga, hoy, numero

bp = Blueprint("gastos", __name__, url_prefix="/gastos")

COLUMNAS = [("fecha", "Fecha"), ("tipo", "Tipo"), ("descripcion", "Descripción"), ("documento", "Documento"),
            ("neto", "Neto"), ("iva", "IVA"), ("monto", "Total")]
COL_TIPO = [("tipo", "Tipo"), ("cantidad", "N°"), ("total", "Total")]
DINERO = {"neto", "iva", "monto", "total"}
DOCUMENTOS = ["Sin documento", "Boleta", "Factura"]


def _filtro():
    a = request.args
    return a.get("desde") or date.today().replace(day=1).isoformat(), a.get("hasta") or hoy(), a.get("q", "")


@bp.get("/")
def index():
    d, h, q = _filtro()
    g = gastos.obtener(int(request.args["id"])) if request.args.get("id") else None
    if g:
        g["doc_tipo"] = "Factura" if g["iva_pct"] else "Boleta"
    por_tipo = gastos.por_tipo(d, h)
    return render_template("propio/gastos.html", desde=d, hasta=h, q=q, g=g or {}, documentos=DOCUMENTOS,
                           tipos=catalogos.listar("categorias_gasto"),
                           filas=gastos.listar(d, h, q), columnas=COLUMNAS, dinero=DINERO,
                           por_tipo=por_tipo, col_tipo=COL_TIPO, total=sum(f["total"] for f in por_tipo))


@bp.post("/guardar")
@con_errores
def guardar():
    f = request.form
    gastos.guardar(f["fecha"], f.get("tipo", ""), f.get("descripcion", "").strip(), numero(f["monto"], int),
                   f.get("doc_tipo") == "Factura", f.get("documento", "").strip(),
                   int(f["id"]) if f.get("id") else None)
    flash("Gasto guardado", "ok")
    return redirect(url_for(".index", desde=f.get("desde"), hasta=f.get("hasta")))


@bp.post("/<int:gid>/eliminar")
@con_errores
def eliminar(gid):
    gastos.eliminar(gid)
    flash("Gasto eliminado", "ok")
    return redirect(url_for(".index"))


@bp.get("/excel")
def excel():
    d, h, q = _filtro()
    return excel_descarga("gastos", [("Gastos", COLUMNAS, gastos.listar(d, h, q), DINERO),
                                     ("Por tipo", COL_TIPO, gastos.por_tipo(d, h), DINERO)])
