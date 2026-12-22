from flask import Blueprint, flash, redirect, render_template, request, url_for

from tienda.propio import sincro_ml
from tienda.propio.web.util import con_errores

bp = Blueprint("mercadolibre", __name__, url_prefix="/mercado-libre")


@bp.get("/")
def index():
    if not sincro_ml.conectado():
        return render_template("propio/mercadolibre.html", conectado=False, filas=[])
    filas = sincro_ml.comparar()
    if request.args.get("ver") != "todas":
        filas = [f for f in filas if f["igual"] is not True]
    return render_template("propio/mercadolibre.html", conectado=True, filas=filas, ver=request.args.get("ver", ""))


@bp.post("/importar")
@con_errores
def importar():
    creados, unidades = sincro_ml.importar()
    flash(f"Agregué {creados} publicaciones a tu inventario ({unidades} unidades). "
          "Completa cuánto te costó cada una en Compras." if creados else "Todas tus publicaciones ya estaban en el inventario.", "ok")
    return redirect(url_for(".index"))


@bp.post("/enviar")
def enviar():
    ids = request.form.getlist("item_id")[:50]
    for item_id in ids:
        ok, msg = sincro_ml.enviar(item_id)
        flash(msg, "ok" if ok else "error")
    return redirect(url_for(".index"))
