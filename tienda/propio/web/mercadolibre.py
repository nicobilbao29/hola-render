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

from tienda.propio import publicar_ml, tabla_csv  # noqa: E402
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
            aj = ajustes.obtener()
            # ML a veces no avisa en la categoría que pide guía: también se muestra si ya la pidió al publicar,
            # si el producto ya tiene una, o si la agregas a mano
            if (publicar_ml.pide_guia(cat) or f.get("pide_guia") or request.args.get("guia_si")
                    or aj.get(f"guia_p{pid}")):
                guia = f.get("guia") or aj.get(f"guia_p{pid}", "")  # cada producto (modelo) tiene su guía
                ctx.update(pide_guia=True, guia=guia, filas=[], guias=publicar_ml.guias_guardadas(aj, cat), mis_guias=[])
                genero, _ = _genero(cat, f.get("attr_GENDER", ""))
                if genero:  # lista de tus guías en ML, como el selector de Mercado Libre
                    try:
                        ctx["mis_guias"] = publicar_ml.buscar_guias(cat, f.get("titulo") or titulo, genero[0])
                    except ValueError as ex:
                        flash(f"No pude traer tus guías de ML: {ex}", "error")
                if guia:
                    guia = publicar_ml.resolver_guia(guia)  # acepta el MLC de una publicación que ya la usa
                    ctx.update(guia=guia, filas=publicar_ml.filas_guia(guia))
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
    abrir = guia_pedida = False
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
                ajustes.guardar({f"guia_p{pid}": publicar_ml.resolver_guia(f["guia"])})  # la próxima vez ya viene puesta para este producto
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
        if "SIZE_GRID" in str(ex).upper():  # ML pide guía de talles aunque la categoría no lo dijera
            flash("Esta prenda necesita guía de talles: elígela o créala abajo, en «Guía de talles».", "error")
            guia_pedida = True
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
    if guia_pedida:
        session["form_pub"]["pide_guia"] = "1"
    return redirect(url_for(".publicar", pid=pid, categoria=f.get("categoria", "")))


# --- crear guía de talles sin salir de la app ---
def _genero(cid, texto):
    """((id, nombre) del género elegido o None, opciones de GENDER de la categoría)."""
    for a in publicar_ml.atributos(cid):
        if a["id"] == "GENDER":
            elegido = next(((v, n) for v, n in a["valores"] if texto and (texto == v or texto.lower() == n.lower())), None)
            return elegido, a["valores"]
    return None, []


@bp.route("/guia/<int:pid>", methods=["GET", "POST"])
def guia(pid):
    p = productos.obtener(pid)
    cid = request.values.get("categoria", "")
    titulo = request.values.get("q") or p["nombre"]
    base = request.values.get("base", "").strip()  # guía existente (N° o MLC) que sirve de modelo
    genero, opciones = (None, []) if base else _genero(cid, request.values.get("genero", ""))
    tipo = publicar_ml.CUERPO if request.values.get("tipo") == publicar_ml.CUERPO else publicar_ml.PRENDA
    ctx = dict(p=p, cid=cid, titulo=titulo, opciones=opciones if not genero else [], genero=genero, ficha=None,
               tallas=publicar_ml.TALLAS, f=request.form, ref=publicar_ml.referencia, tipo=tipo, base=base,
               iniciales={}, n_filas=len(publicar_ml.TALLAS), PRENDA=publicar_ml.PRENDA, CUERPO=publicar_ml.CUERPO)
    try:
        if base:
            ficha, iniciales, datos = publicar_ml.plantilla(base)
            ficha["generales_listos"] = datos["generales"]
            ctx.update(ficha=ficha, iniciales=iniciales, dominio=datos["dominio"], tipo=datos["tipo"],
                       genero=("", ""), n_filas=max(len(publicar_ml.TALLAS), datos["filas"] + 2))
            dom = datos["dominio"]
        elif genero:
            dom = request.values.get("dominio") or publicar_ml.dominio(cid, titulo)
            ctx.update(dominio=dom, ficha=publicar_ml.ficha_guia(dom, genero, tipo))
            if len(ctx["ficha"]["columnas"]) <= 1:
                # ML no dijo qué medidas lleva: se copian las columnas de una guía tuya del mismo tipo y género
                try:
                    propia = next(iter(publicar_ml.buscar_guias(cid, titulo, genero[0])), None)
                except ValueError:
                    propia = None
                if propia:
                    ficha, _, datos = publicar_ml.plantilla(propia[0])
                    if datos["tipo"] == tipo or len(ficha["columnas"]) > 1:
                        ficha["generales_listos"] = datos["generales"]
                        ctx.update(ficha=ficha, tipo=datos["tipo"], dominio=datos["dominio"] or dom,
                                   iniciales={f"c_0_{ficha['principal']}": p["talla"] or ""}, copia_de=propia[1])
                        dom = ctx["dominio"]
        if ctx["ficha"]:
            columnas, n = ctx["ficha"]["columnas"], ctx["n_filas"]
            accion = request.form.get("hacer", "crear")
            if request.method == "POST" and accion == "descargar":
                return tabla_csv.descargar(columnas, request.form, n, request.form.get("nombre_tabla") or "tabla")
            if request.method == "POST" and accion == "cargar":
                try:
                    ctx["f"] = {**request.form.to_dict(), **tabla_csv.leer(request.files.get("tabla"), columnas, n)}
                    flash("Tabla cargada: revísala y crea la guía.", "ok")
                except ValueError as ex:
                    flash(str(ex), "error")
                return render_template("propio/guia.html", **ctx)
            if request.method == "POST":
                filas = [{c["id"]: request.form.get(f"c_{i}_{c['id']}", "") for c in columnas} for i in range(n)]
                nombre = request.form.get("nombre") or titulo
                gid = publicar_ml.crear_guia(dom, ctx["genero"], nombre, ctx["ficha"], filas,
                                             request.form.get("marca", ""), ctx["tipo"])
                ajustes.guardar({f"guia_p{pid}": gid, "guias": publicar_ml.recordar_guia(ajustes.obtener(), gid, nombre, cid)})
                flash(f"Guía de talles creada: N° {gid}. Quedó puesta para este producto.", "ok")
                return redirect(url_for(".publicar", pid=pid, categoria=cid))
    except ValueError as ex:
        flash("Mercado Libre no lo aceptó:\n" + str(ex), "error")
    return render_template("propio/guia.html", **ctx)
