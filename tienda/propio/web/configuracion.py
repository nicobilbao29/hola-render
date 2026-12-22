from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for

from tienda.propio import etiquetas
from tienda.propio.repo import catalogos, ajustes
from tienda.propio.web.util import con_errores, excel_descarga, numero

bp = Blueprint("configuracion", __name__, url_prefix="/configuracion")

SECCIONES = [("categorias", "Categorías"), ("bodegas", "Bodegas"),
             ("ubicaciones", "Ubicaciones (cajas, colgadores…)"), ("categorias_gasto", "Tipos de gasto")]
CAMPOS_ETIQUETA = [("marca", "Marca"), ("telefono", "Teléfono"),
                   ("etiqueta_ancho_mm", "Ancho etiqueta (mm)"), ("etiqueta_alto_mm", "Alto etiqueta (mm)")]
MUESTRA = {"codigo": "YP000001", "nombre": "Traje huaso niño", "talla": "8", "color": "Café",
           "bodega": "Nico", "ubicacion": "Caja 1"}


def _tabla(tabla):
    if tabla not in dict(SECCIONES):
        abort(404)
    return tabla


def _valores_etiqueta(datos):
    v = {k: (datos.get(k) or "").strip() for k, _ in CAMPOS_ETIQUETA}
    v["dpi"] = datos.get("dpi") if datos.get("dpi") in ("203", "300") else "203"
    for k in ("etiqueta_ancho_mm", "etiqueta_alto_mm"):
        mm = numero(v[k].replace(".", ","))  # acepta 60.5 o 60,5
        if not 20 <= mm <= 150:
            raise ValueError("El ancho y alto deben estar entre 20 y 150 mm")
        v[k] = f"{mm:g}"
    return v


@bp.get("/")
def index():
    return render_template("propio/configuracion.html", secciones=SECCIONES, campos=CAMPOS_ETIQUETA,
                           catalogos={t: catalogos.listar_con_uso(t) for t, _ in SECCIONES},
                           ajustes=ajustes.obtener())


@bp.post("/<tabla>/agregar")
@con_errores
def agregar(tabla):
    catalogos.agregar(_tabla(tabla), request.form.get("nombre", ""))
    return redirect(url_for(".index"))


@bp.post("/<tabla>/<int:id_>/renombrar")
@con_errores
def renombrar(tabla, id_):
    catalogos.renombrar(_tabla(tabla), id_, request.form.get("nombre", ""))
    return redirect(url_for(".index"))


@bp.post("/<tabla>/<int:id_>/eliminar")
@con_errores
def eliminar(tabla, id_):
    catalogos.eliminar(_tabla(tabla), id_)
    return redirect(url_for(".index"))


@bp.post("/etiqueta")
@con_errores
def guardar_etiqueta():
    ajustes.guardar(_valores_etiqueta(request.form))
    flash("Guardado. Las próximas etiquetas saldrán así.", "ok")
    return redirect(url_for(".index"))


@bp.get("/etiqueta/muestra.png")
def muestra():
    """Vista previa en vivo con los valores que se están escribiendo."""
    try:
        fmt = etiquetas.formato({**ajustes.obtener(), **_valores_etiqueta(request.args)})
    except ValueError:
        abort(400)
    return send_file(etiquetas.png(etiquetas.imagen(MUESTRA, fmt)), mimetype="image/png")


@bp.get("/excel")
def excel():
    cols = [("nombre", "Nombre"), ("en_uso", "En uso")]
    return excel_descarga("configuracion", [(titulo, cols, catalogos.listar_con_uso(t), ())
                                            for t, titulo in SECCIONES])
