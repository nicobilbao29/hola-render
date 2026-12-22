from tienda.propio.config import IVA
from tienda.propio.db import consultar, uno, ejecutar
from tienda.propio.repo.productos import obtener as obtener_producto


def _validar(cantidad):
    if cantidad <= 0:
        raise ValueError("La cantidad debe ser mayor a 0")


def desglose(costo_pagado, con_factura):
    """Lo pagado por unidad -> (neto, % IVA). Con factura el IVA es crédito fiscal."""
    iva = IVA if con_factura else 0
    return round(costo_pagado / (1 + iva / 100), 2), iva


def entrada(pid, fecha, cantidad, costo_pagado, con_factura, documento="", nota=""):
    """costo_pagado = lo que pagaste por unidad. Con factura se guarda el neto (el IVA lo recuperas)."""
    _validar(cantidad)
    neto, iva = desglose(costo_pagado, con_factura)
    return ejecutar(
        """INSERT INTO movimientos
           (producto_id, tipo, fecha, cantidad, costo_unitario, iva_pct, documento, nota)
           VALUES (%s, 'ENTRADA', %s, %s, %s, %s, %s, %s)""",
        (pid, fecha, cantidad, neto, iva, documento, nota))


def salida(pid, fecha, cantidad, precio, canal, orden_ml="", nota=""):
    """precio = precio unitario cobrado (con IVA). Guarda el costo promedio del momento."""
    _validar(cantidad)
    p = obtener_producto(pid)
    if cantidad > p["stock"]:
        raise ValueError(f"Stock insuficiente: quedan {p['stock']}")
    return ejecutar(
        """INSERT INTO movimientos
           (producto_id, tipo, fecha, cantidad, costo_unitario, precio_unitario, iva_pct, canal, orden_ml, nota)
           VALUES (%s, 'SALIDA', %s, %s, %s, %s, %s, %s, %s, %s)""",
        (pid, fecha, cantidad, p["costo_prom"], precio, IVA, canal, orden_ml, nota))


def obtener(mid):
    return uno("SELECT * FROM movimientos WHERE id = %s", (mid,))


def _stock_sin(pid, mid):
    """Stock del producto sin contar el movimiento mid."""
    return uno("""SELECT COALESCE(SUM(CASE WHEN tipo = 'ENTRADA' THEN cantidad ELSE -cantidad END), 0) AS s
                  FROM movimientos WHERE producto_id = %s AND id <> %s""", (pid, mid))["s"]


def editar_entrada(mid, pid, fecha, cantidad, costo_pagado, con_factura, documento="", nota=""):
    _validar(cantidad)
    viejo = obtener(mid)
    if pid != viejo["producto_id"] and _stock_sin(viejo["producto_id"], mid) < 0:
        raise ValueError("No se puede cambiar el producto: ya vendiste unidades de esta compra")
    if _stock_sin(pid, mid) + cantidad < 0:
        raise ValueError("Esa cantidad deja el stock negativo: ya vendiste más unidades")
    neto, iva = desglose(costo_pagado, con_factura)
    ejecutar("""UPDATE movimientos SET producto_id = %s, fecha = %s, cantidad = %s, costo_unitario = %s,
                iva_pct = %s, documento = %s, nota = %s WHERE id = %s""",
             (pid, fecha, cantidad, neto, iva, documento, nota, mid))


def eliminar_entrada(mid):
    viejo = obtener(mid)
    if _stock_sin(viejo["producto_id"], mid) < 0:
        raise ValueError("No se puede eliminar: ya vendiste unidades de esta compra. Elimina esas ventas primero.")
    ejecutar("DELETE FROM movimientos WHERE id = %s", (mid,))


def editar_salida(mid, pid, fecha, cantidad, precio, canal, orden_ml="", nota=""):
    _validar(cantidad)
    viejo = obtener(mid)
    disponible = _stock_sin(pid, mid)
    if cantidad > disponible:
        raise ValueError(f"Stock insuficiente: hay {disponible}")
    costo = viejo["costo_unitario"] if pid == viejo["producto_id"] else obtener_producto(pid)["costo_prom"]
    ejecutar("""UPDATE movimientos SET producto_id = %s, fecha = %s, cantidad = %s, costo_unitario = %s,
                precio_unitario = %s, canal = %s, orden_ml = %s, nota = %s WHERE id = %s""",
             (pid, fecha, cantidad, costo, precio, canal, orden_ml, nota, mid))


def eliminar_salida(mid):
    ejecutar("DELETE FROM movimientos WHERE id = %s", (mid,))  # sus costos se borran solos (CASCADE)


def ultimas_entradas():
    return consultar(
        """SELECT m.id, m.fecha, p.codigo, p.nombre, m.cantidad, m.documento,
                  m.costo_unitario                                        AS neto_u,
                  m.costo_unitario * m.iva_pct / 100                      AS iva_u,
                  m.costo_unitario * (1 + m.iva_pct / 100)                AS bruto_u,
                  m.cantidad * m.costo_unitario                           AS total_neto,
                  m.cantidad * m.costo_unitario * m.iva_pct / 100         AS total_iva,
                  m.cantidad * m.costo_unitario * (1 + m.iva_pct / 100)   AS total
           FROM movimientos m JOIN productos p ON p.id = m.producto_id
           WHERE m.tipo = 'ENTRADA' ORDER BY m.id DESC""")


def ultimas_ventas():
    return consultar("SELECT * FROM v_ventas ORDER BY id DESC")


def costos(mid):
    return consultar("SELECT id, concepto, monto FROM costos_venta WHERE movimiento_id = %s", (mid,))


def agregar_costo(mid, concepto, monto):
    return ejecutar("INSERT INTO costos_venta (movimiento_id, concepto, monto) VALUES (%s, %s, %s)",
                    (mid, concepto, monto))


def quitar_costo(cid):
    ejecutar("DELETE FROM costos_venta WHERE id = %s", (cid,))


def todos_los_costos():
    return consultar(
        """SELECT m.fecha, m.orden_ml, p.codigo, p.nombre, c.concepto, c.monto
           FROM costos_venta c
           JOIN movimientos m ON m.id = c.movimiento_id
           JOIN productos p ON p.id = m.producto_id
           ORDER BY m.fecha DESC, m.id DESC""")


def guardar_costos(mid, costos):
    """Reemplaza los cargos de una venta. costos: {concepto: monto}"""
    ejecutar("DELETE FROM costos_venta WHERE movimiento_id = %s", (mid,))
    for concepto, monto in costos.items():
        if monto:
            agregar_costo(mid, concepto, monto)
