from tienda.propio.db import consultar, uno

PERIODO = "fecha BETWEEN %s AND %s"


def resumen(desde, hasta):
    r = uno(f"""SELECT COALESCE(SUM(cantidad * costo_unitario), 0) AS compras_neto,
                       COALESCE(SUM(cantidad * costo_unitario * iva_pct / 100), 0) AS iva_compras
                FROM movimientos WHERE tipo = 'ENTRADA' AND {PERIODO}""", (desde, hasta))
    r.update(uno(f"""SELECT COUNT(*) AS n_ventas,
                            COALESCE(SUM(venta_bruta), 0) AS venta_bruta,
                            COALESCE(SUM(venta_neta), 0) AS venta_neta,
                            COALESCE(SUM(costo_producto), 0) AS costo_producto,
                            COALESCE(SUM(costos_extra), 0) AS costos_extra,
                            COALESCE(SUM(ganancia), 0) AS ganancia
                     FROM v_ventas WHERE {PERIODO}""", (desde, hasta)))
    r.update(uno("""SELECT COALESCE(SUM(stock * costo_prom), 0) AS valor_stock,
                           COALESCE(SUM(stock), 0) AS unidades_stock,
                           COALESCE(SUM(stock > 0), 0) AS productos_stock
                    FROM v_stock"""))
    r.update(uno(f"""SELECT COALESCE(SUM(ROUND(monto / (1 + iva_pct / 100))), 0) AS gastos_neto,
                            COALESCE(SUM(monto - ROUND(monto / (1 + iva_pct / 100))), 0) AS iva_gastos
                     FROM gastos WHERE {PERIODO}""", (desde, hasta)))
    r["compras_total"] = r["compras_neto"] + r["iva_compras"]
    r["iva_credito"] = r["iva_compras"] + r["iva_gastos"]
    r["iva_debito"] = r["venta_bruta"] - r["venta_neta"]
    r["iva_a_pagar"] = r["iva_debito"] - r["iva_credito"]
    r["ganancia_neta"] = r["ganancia"] - r["gastos_neto"]  # lo que realmente queda
    r["margen"] = r["ganancia_neta"] / r["venta_neta"] * 100 if r["venta_neta"] else 0
    return r


def por_producto(desde, hasta, limite=100000):
    return consultar(f"""SELECT codigo, nombre, SUM(cantidad) AS unidades, SUM(venta_neta) AS venta_neta,
                                SUM(costo_producto) AS costo_producto, SUM(costos_extra) AS costos_extra,
                                SUM(ganancia) AS ganancia
                         FROM v_ventas WHERE {PERIODO}
                         GROUP BY codigo, nombre ORDER BY ganancia DESC LIMIT %s""", (desde, hasta, limite))


def stock_por_bodega():
    return consultar("""SELECT COALESCE(bodega, 'Sin bodega') AS grupo, SUM(stock) AS unidades,
                               SUM(stock * costo_prom) AS valor
                        FROM v_stock GROUP BY grupo ORDER BY valor DESC""")


def stock_bajo(maximo=2):
    return consultar("""SELECT codigo, nombre, talla, COALESCE(bodega || ' / ' || ubicacion, bodega, ubicacion) AS lugar, stock
                        FROM v_stock WHERE stock <= %s ORDER BY stock, nombre LIMIT 100""", (maximo,))
