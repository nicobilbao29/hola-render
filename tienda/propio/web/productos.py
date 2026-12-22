import os
import uuid

from flask import Blueprint, flash, redirect, render_template, request, url_for

from tienda.propio import importar
from tienda.propio import config
from tienda.propio.config import CARPETA_FOTOS
from tienda.propio.repo import productos, catalogos
from tienda.propio.web.util import archivo_subido, con_errores, excel_descarga

bp = Blueprint("productos", __name__, url_prefix="/productos")

SEP = ";"  # las fotos se guardan juntas en el campo foto: "a.jpg;b.jpg" (la primera es la principal)
EXTENSIONES = {".jpg", ".jpeg", ".png", ".webp"}

COLUMNAS = [("codigo", "Código"), ("nombre", "Nombre"), ("categoria", "Categoría"), ("talla", "Talla"),
            ("color", "Color"), ("bodega", "Bodega"), ("ubicacion", "Ubicación"), ("codigo_ml", "Código ML"),
            ("alto_cm", "Alto"), ("ancho_cm", "Ancho"), ("largo_cm", "Largo"), ("peso_g", "Peso g")]
# (clave, etiqueta, tabla de catálogo si tiene lista)
DATOS = [("codigo", "Código (pistolear) *", None), ("nombre", "Nombre *", None),
         ("categoria", "Categoría *", "categorias"), ("talla", "Talla", None), ("color", "Color", None),
         ("bodega", "Bodega", "bodegas"), ("ubicacion", "Ubicación", "ubicaciones"),
         ("codigo_ml", "Código Mercado Libre", None)]
MEDIDAS = [("alto_cm", "Alto (cm)", float), ("ancho_cm", "Ancho (cm)", float),
           ("largo_cm", "Largo (cm)", float), ("peso_g", "Peso (g)", int)]


def _fotos(p):
    return [f for f in ((p or {}).get("foto") or "").split(SEP) if f]


@bp.get("/")
def index():
    q = request.args.get("q", "")
    p = productos.obtener(int(request.args["id"])) if request.args.get("id") else None
    if not p and request.args.get("codigo"):  # pistoleado en el buscador
        p = productos.por_codigo(request.args["codigo"].strip())
    return render_template("propio/productos.html", q=q, p=p or {}, fotos=_fotos(p), filas=productos.buscar(q),
                           columnas=COLUMNAS, datos=DATOS, medidas=MEDIDAS,
                           listas={cat: catalogos.listar(cat) for _, _, cat in DATOS if cat})


def _medidas(form):
    d = {}
    for k, texto, tipo in MEDIDAS:
        valor = form.get(k, "").strip().replace(",", ".")
        try:
            d[k] = tipo(float(valor)) if valor else None
        except ValueError:
            raise ValueError(f"{texto}: debe ser un número") from None
    return d


def _subir(archivos):
    """Guarda las fotos subidas (archivo o cámara) y devuelve sus rutas."""
    config.RUTA_FOTOS.mkdir(parents=True, exist_ok=True)
    rutas = []
    for a in archivos:
        ext = os.path.splitext(a.filename or "")[1].lower()
        if not a.filename:
            continue
        if ext not in EXTENSIONES:
            raise ValueError(f"{a.filename}: solo fotos jpg, png o webp")
        nombre = uuid.uuid4().hex[:12] + ext
        a.save(config.RUTA_FOTOS / nombre)
        rutas.append(f"{CARPETA_FOTOS}/{nombre}")
    return rutas


@bp.post("/guardar")
@con_errores
def guardar():
    f = request.form
    pid = int(f["id"]) if f.get("id") else None
    d = {k: f.get(k, "").strip() for k, _, _ in DATOS}
    if not d["codigo"] or not d["nombre"] or not d["categoria"]:
        raise ValueError("Código, nombre y categoría son obligatorios")
    d.update(_medidas(f))
    fotos = _fotos(productos.obtener(pid)) if pid else []
    nuevas = [a for a in request.files.getlist("fotos") if a.filename]
    if len(fotos) + len(nuevas) > 10:
        raise ValueError("Demasiadas fotos: máximo 10 por producto")
    d["foto"] = SEP.join(fotos + _subir(nuevas))
    pid = productos.guardar(d, pid)
    flash("Producto guardado", "ok")
    return redirect(url_for(".index", id=pid))


@bp.post("/<int:pid>/fotos/<int:i>/quitar")
@con_errores
def quitar_foto(pid, i):
    p = productos.obtener(pid)
    fotos = _fotos(p)
    if 0 <= i < len(fotos):
        fotos.pop(i)
        productos.guardar({**p, "foto": SEP.join(fotos)}, pid)
    return redirect(url_for(".index", id=pid))


@bp.post("/<int:pid>/fotos/<int:i>/principal")
@con_errores
def foto_principal(pid, i):
    p = productos.obtener(pid)
    fotos = _fotos(p)
    if 0 <= i < len(fotos):
        fotos.insert(0, fotos.pop(i))
        productos.guardar({**p, "foto": SEP.join(fotos)}, pid)
    return redirect(url_for(".index", id=pid))


@bp.post("/<int:pid>/eliminar")
@con_errores
def eliminar(pid):
    productos.eliminar(pid)
    flash("Producto eliminado", "ok")
    return redirect(url_for(".index"))


@bp.get("/excel")
def excel():
    return excel_descarga("productos", [("Productos", COLUMNAS, productos.buscar(request.args.get("q", "")), ())])


@bp.post("/importar")
@con_errores
def importar_excel():
    nuevos, actualizados = importar.importar_productos(archivo_subido())
    flash(f"Importados: {nuevos} productos nuevos y {actualizados} actualizados", "ok")
    return redirect(url_for(".index"))


@bp.get("/plantilla")
def plantilla():
    return excel_descarga("plantilla_productos",
                          importar.plantilla(importar.COLS_PRODUCTOS, importar.EJEMPLO_PRODUCTOS))
