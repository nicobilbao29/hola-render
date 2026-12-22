from flask import Blueprint, render_template, request

from tienda.propio.repo import productos
from tienda.propio.web.util import excel_descarga

bp = Blueprint("stock", __name__, url_prefix="/stock")

COLUMNAS = [("codigo", "Código"), ("nombre", "Producto"), ("categoria", "Categoría"), ("talla", "Talla"),
            ("color", "Color"), ("bodega", "Bodega"), ("ubicacion", "Ubicación"), ("stock", "Cantidad"),
            ("costo_prom", "Costo prom. neto"), ("valor", "Valor stock")]
DINERO = {"costo_prom", "valor"}


def _filtro():
    q = request.args.get("q", "")
    solo = "solo" in request.args if "f" in request.args else True  # por defecto: solo con stock
    return q, solo


@bp.get("/")
def index():
    q, solo = _filtro()
    filas = productos.stock(q, solo)
    return render_template("propio/stock.html", q=q, solo=solo, filas=filas, columnas=COLUMNAS, dinero=DINERO,
                           unidades=sum(int(f["stock"]) for f in filas),
                           valor=sum(float(f["valor"] or 0) for f in filas))


@bp.get("/excel")
def excel():
    return excel_descarga("stock", [("Stock", COLUMNAS, productos.stock(*_filtro()), DINERO)])
