from datetime import date, timedelta

from flask import Blueprint, render_template, request

from tienda.propio.repo import reportes, productos
from tienda.propio.web.util import con_errores, excel_descarga, hoy

bp = Blueprint("dashboard", __name__)

COL_INV = [("codigo", "Código"), ("nombre", "Producto"), ("talla", "Talla"), ("bodega", "Bodega"),
           ("ubicacion", "Ubicación"), ("stock", "Cantidad"), ("costo_prom", "Me costó c/u"),
           ("valor", "Invertido")]
COL_BODEGA = [("grupo", "Bodega"), ("unidades", "Unidades"), ("valor", "Invertido")]
COL_VENTAS = [("nombre", "Producto"), ("unidades", "Vendidas"), ("venta_neta", "Vendí (sin IVA)"),
              ("costo_producto", "Me costaron"), ("costos_extra", "Comisiones/envíos"), ("ganancia", "Gané")]
DINERO = {"costo_prom", "valor", "venta_neta", "costo_producto", "costos_extra", "ganancia"}

# (titulo, color, [(clave, signo, texto)], (clave_resultado, texto))
CUENTAS = [
    ("¿CUÁNTO GANÉ?", "verde", [("venta_neta", "", "Vendí (sin IVA)"),
                                ("costo_producto", "−", "Lo que me costaron esos productos"),
                                ("costos_extra", "−", "Comisiones Mercado Libre, envíos y otros"),
                                ("gastos_neto", "−", "Gastos del negocio (sueldos, luz, bencina…)")],
     ("ganancia_neta", "Gané")),
    ("IVA DEL PERÍODO", "rojo", [("iva_debito", "", "IVA débito fiscal (de mis ventas)"),
                                 ("iva_credito", "−", "IVA crédito fiscal (compras y gastos)")],
     ("iva_a_pagar", "Total a pagar")),
    ("LO QUE COMPRÉ", "pizarra", [("compras_neto", "", "Compras sin IVA"),
                                  ("iva_compras", "+", "IVA de las compras")],
     ("compras_total", "Total pagado")),
]


def _periodo():
    return request.args.get("desde") or date.today().replace(day=1).isoformat(), request.args.get("hasta") or hoy()


def _rangos():
    h = date.today()
    return [("Este mes", h.replace(day=1)), ("Últimos 90 días", h - timedelta(days=90)),
            ("Este año", h.replace(month=1, day=1)), ("Todo", date(2000, 1, 1))]


@bp.get("/")
def index():
    d, h = _periodo()
    return render_template("propio/dashboard.html", desde=d, hasta=h, r=reportes.resumen(d, h), rangos=_rangos(),
                           cuentas=CUENTAS, dinero=DINERO,
                           col_inv=COL_INV, inventario=productos.stock(solo_con_stock=True),
                           col_bodega=COL_BODEGA, bodegas=reportes.stock_por_bodega(),
                           col_ventas=COL_VENTAS, ventas=reportes.por_producto(d, h))


@bp.get("/dashboard/excel")
@con_errores
def excel():
    d, h = _periodo()
    r = reportes.resumen(d, h)
    resumen = [("Período", f"{d} a {h}"), ("Tengo invertido en bodega", r["valor_stock"]),
               ("Vendí (sin IVA)", r["venta_neta"]), ("Lo que me costaron esos productos", r["costo_producto"]),
               ("Comisiones, envíos y otros", r["costos_extra"]), ("Gastos del negocio", r["gastos_neto"]),
               ("GANÉ", r["ganancia_neta"]), ("IVA débito fiscal", r["iva_debito"]),
               ("IVA crédito fiscal", r["iva_credito"]), ("IVA a pagar", r["iva_a_pagar"]),
               ("Compras sin IVA", r["compras_neto"]), ("Total pagado en compras", r["compras_total"])]
    return excel_descarga("dashboard", [
        ("Resumen", [("concepto", "Concepto"), ("monto", "Monto")],
         [{"concepto": c, "monto": m} for c, m in resumen], {"monto"}),
        ("Inventario", COL_INV, productos.stock(solo_con_stock=True), DINERO),
        ("Ventas por producto", COL_VENTAS, reportes.por_producto(d, h), DINERO)])
