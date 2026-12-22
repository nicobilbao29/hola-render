"""Registra solas, como salidas, las ventas de la página (canal Web) y de Mercado Libre.

Lo que no se puede registrar (producto sin código, sin stock, varias tallas con el mismo código ML)
queda en ventas_pendientes y se muestra en Ventas para hacerlo a mano.
"""
from datetime import date

from tienda.propio.db import consultar, ejecutar, uno
from tienda.propio.repo import ajustes
from tienda.propio.repo.movimientos import eliminar_salida, guardar_costos, salida

WEB, ML = 'Web', 'Mercado Libre'
NOTA = {WEB: 'Venta página web', ML: 'Venta Mercado Libre (automática)'}
INICIO_ML = 'ml_auto_desde'


def activar_ml():
    """Solo cuentan las ventas ML desde hoy: las anteriores ya están reflejadas en tu stock."""
    if INICIO_ML not in ajustes.obtener():
        ajustes.guardar({INICIO_ML: date.today().isoformat()})


def inicio_ml():
    return ajustes.obtener().get(INICIO_ML, '')


def buscar(item):
    """Devuelve (producto, motivo). Primero el SKU (distingue tallas); luego el código ML si es único."""
    sku = item.get('sku')
    if sku and (p := uno("SELECT * FROM v_stock WHERE codigo = %s OR codigo_ml = %s", (sku, sku))):
        return p, ''
    hallados = consultar("SELECT * FROM v_stock WHERE codigo_ml = %s OR codigo = %s", (item['item_id'], item['item_id']))
    if len(hallados) == 1:
        return hallados[0], ''
    if hallados:
        return None, 'varios productos tienen este código ML; pon el SKU de la variante como código'
    return None, 'no está en tu inventario (falta el código ML en el producto)'


def _pendiente(canal, pedido, fecha, item, motivo):
    ejecutar("""INSERT OR REPLACE INTO ventas_pendientes (canal, pedido, item, nombre, cantidad, fecha, motivo)
                VALUES (%s, %s, %s, %s, %s, %s, %s)""",
             (canal, pedido, item['item_id'] or item.get('sku') or '', item['nombre'][:120], item['cantidad'], fecha, motivo))


def registrar(canal, pedido, fecha, items):
    """items: [{item_id, sku, nombre, cantidad, precio_unitario, cargos?}]. Devuelve notas legibles."""
    notas = []
    for item in items:
        p, motivo = buscar(item)
        if not p:
            _pendiente(canal, pedido, fecha, item, motivo)
            notas.append(f"{item['nombre'][:40]}: {motivo}")
            continue
        # Una venta (pedido + producto) se registra una sola vez, aunque ya la hayas anotado a mano.
        if uno("SELECT id FROM movimientos WHERE tipo = 'SALIDA' AND orden_ml = %s AND producto_id = %s", (pedido, p['id'])):
            continue
        try:
            mid = salida(p['id'], fecha, item['cantidad'], item['precio_unitario'], canal, pedido, NOTA[canal])
            guardar_costos(mid, item.get('cargos') or {})
            ejecutar("DELETE FROM ventas_pendientes WHERE pedido = %s AND item IN (%s, %s)",
                     (pedido, item['item_id'] or '', item.get('sku') or ''))
            notas.append(f"{p['nombre'][:40]}: inventario {int(p['stock']) - item['cantidad']}")
        except ValueError as ex:
            _pendiente(canal, pedido, fecha, item, str(ex))
            notas.append(f"{p['nombre'][:40]}: inventario sin registrar ({ex})")
    return notas


def registrar_venta(pedido, fecha, items):
    """Venta pagada en la página (Mercado Pago)."""
    return registrar(WEB, pedido, fecha, items)


def orden_ml(order, fecha):
    """Recibe cada orden que llega de Mercado Libre (nueva o actualizada)."""
    pedido = str(order['id'])
    if order.get('status') == 'cancelled':
        # Solo se deshace lo que se registró solo; lo anotado a mano no se toca.
        for m in consultar("SELECT id FROM movimientos WHERE tipo = 'SALIDA' AND orden_ml = %s AND nota = %s",
                           (pedido, NOTA[ML])):
            eliminar_salida(m['id'])
        ejecutar("DELETE FROM ventas_pendientes WHERE pedido = %s", (pedido,))
        return
    if order.get('status') != 'paid' or not inicio_ml() or fecha < inicio_ml():
        return
    items = []
    for linea in order.get('order_items') or []:
        it = linea.get('item') or {}
        cantidad = int(linea.get('quantity') or 0)
        comision = round(float(linea.get('sale_fee') or 0) * cantidad)
        items.append({'item_id': str(it.get('id') or ''), 'sku': str(it.get('seller_sku') or ''),
                      'nombre': str(it.get('title') or it.get('id') or 'Producto ML'), 'cantidad': cantidad,
                      'precio_unitario': round(float(linea.get('unit_price') or 0)),
                      'cargos': {'Comisión ML': comision} if comision else {}})
    registrar(ML, pedido, fecha, items)


def pendientes():
    return consultar("SELECT * FROM ventas_pendientes ORDER BY fecha DESC, pedido")


def quitar_pendiente(pedido, item):
    ejecutar("DELETE FROM ventas_pendientes WHERE pedido = %s AND item = %s", (pedido, item))
