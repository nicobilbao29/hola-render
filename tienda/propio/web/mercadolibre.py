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


# --- publicar un producto del inventario en ML ---
from flask import current_app, session  # noqa: E402

from tienda.propio import publicar_ml  # noqa: E402
from tienda.propio.repo import ajustes, productos  # noqa: E402
from tienda.propio.repo.productos import guardar as guardar_producto  # noqa: E402

SEP = ";"


def _fotos(p):
    return [x for x in (p.get("foto") or "").split(SEP) if x]


@bp.get("/publicar/<int:pid>")
def publicar(pid):
    p = productos.obtener(pid)
    if not p:
        flash("Ese producto no existe", "error")
        return redirect(url_for("propio.productos.index"))
    f = session.pop("form_pub", None) or {}
    titulo = request.args.get("q") or f.get("titulo") or p["nombre"]
    cat = request.args.get("categoria") or f.get("categoria")
    ctx = dict(p=p, f=f, titulo=titulo, fotos=_fotos(p), tipos=publicar_ml.TIPOS, sugerencias=[], cat=None, attrs=[])
    try:
        if not sincro_ml.conectado():
            raise publicar_ml.PublicarError("Primero conecta tu cuenta de Mercado Libre en el panel de la tienda")
        if cat:
            ctx.update(cat={"id": cat, "nombre": publicar_ml.nombre_categoria(cat)}, attrs=publicar_ml.atributos(cat))
            if publicar_ml.pide_guia(cat):  # ropa: ML exige guía de talles
                guia = f.get("guia") or ajustes.obtener().get("guia_" + cat, "")
                ctx.update(pide_guia=True, guia=guia, filas=[])
                if guia:
                    ctx["filas"] = publicar_ml.filas_guia(guia)
        else:
            ctx["sugerencias"] = publicar_ml.sugerir_categorias(titulo)
    except ValueError as ex:
        flash(str(ex), "error")
    except Exception as ex:  # nunca una pantalla en blanco: se muestra el motivo y queda en el log
        current_app.logger.exception("Error al preparar la publicación en ML")
        flash(f"Error inesperado ({type(ex).__name__}): {ex}", "error")
    return render_template("propio/publicar.html", **ctx)


@bp.post("/publicar/<int:pid>")
def publicar_enviar(pid):
    p = productos.obtener(pid)
    f = request.form
    abrir = False
    try:
        if f.get("accion") == "guia":  # solo cargar las tallas de la guía escrita
            session["form_pub"] = {k: v[:500] for k, v in f.to_dict().items() if v}
            return redirect(url_for(".publicar", pid=pid, categoria=f.get("categoria", "")))
        aviso = publicar_ml.armar(p, f, publicar_ml.atributos(f["categoria"]))
        if f.get("accion") == "validar":
            publicar_ml.validar(aviso, _fotos(p))
            flash("Mercado Libre revisó el aviso y está OK. Ya puedes publicarlo.", "ok")
        else:
            item = publicar_ml.publicar(aviso, _fotos(p), f.get("descripcion", ""))
            if f.get("guia"):
                ajustes.guardar({"guia_" + f["categoria"]: f["guia"].strip()})  # la próxima vez ya viene puesta
            medidas = {c: publicar_ml.medida(f.get(c) or p.get(c)) for _, c, _ in publicar_ml.PAQUETE}  # quedan en la ficha
            medidas["peso_g"] = round(medidas["peso_g"])
            guardar_producto({**p, **medidas, "codigo_ml": item["id"]}, pid)
            flash(f"¡Publicado! {item['id']} · {item.get('permalink', '')}", "ok")
            ml = current_app.extensions["mercadolibre"]
            try:  # se trae al catálogo al tiro; si falla, el sincronizador lo reintenta solo
                ml["import_item"](item["id"])
                flash("Ya está en el catálogo web (si ML lo dejó activo).", "ok")
            except Exception as ex:
                ml["enqueue"]([item["id"]])
                flash(f"Aún no entra al catálogo: {ex}. Se reintenta solo en unos minutos.", "error")
            return redirect(url_for("propio.productos.index", id=pid))
    except ValueError as ex:
        flash("Mercado Libre no lo aceptó:\n" + str(ex), "error")
        if "caracter" in str(ex).lower():  # aviso "genérico": abre los datos extra para completarlos
            flash("Completa más datos en «Más datos del producto» (personaje, género, edad, modelo...).", "error")
            abrir = True
    except OSError as ex:
        flash(f"No pude leer la foto del producto ({ex}). Vuelve a subirla en Productos.", "error")
    except Exception as ex:
        current_app.logger.exception("Error al publicar en ML")
        flash(f"Error inesperado ({type(ex).__name__}): {ex}", "error")
    session["form_pub"] = {k: v[:500] for k, v in f.to_dict().items() if v}  # la sesión vive en una cookie
    if abrir:
        session["form_pub"]["abrir_extra"] = "1"
    return redirect(url_for(".publicar", pid=pid, categoria=f.get("categoria", "")))
