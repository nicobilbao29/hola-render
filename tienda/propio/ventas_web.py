"""Registra en el inventario propio, como salida "Web", lo vendido en la página."""
from tienda.propio.db import uno
from tienda.propio.repo import productos
from tienda.propio.repo.movimientos import salida

CANAL = 'Web'


def buscar(item):
    # El código ML del inventario puede ser el MLC o el SKU de la tienda (CAT-0001); también el código propio.
    for clave in (item.get('item_id'), item['sku']):
        if clave and (p := productos.por_codigo(clave)):
            return p
    return None


def registrar_venta(pedido, fecha, items):
    """items: [{sku, item_id, nombre, cantidad, precio_unitario}]. Devuelve notas legibles por producto."""
    notas = []
    for item in items:
        p = buscar(item)
        if not p:
            notas.append(f"{item['nombre'][:40]}: no está en tu inventario")
            continue
        if uno("SELECT id FROM movimientos WHERE tipo = 'SALIDA' AND canal = %s AND orden_ml = %s AND producto_id = %s",
               (CANAL, pedido, p['id'])):
            continue
        try:
            salida(p['id'], fecha, item['cantidad'], item['precio_unitario'], CANAL, pedido, 'Venta página web')
            notas.append(f"{p['nombre'][:40]}: inventario {int(p['stock']) - item['cantidad']}")
        except ValueError as ex:
            notas.append(f"{p['nombre'][:40]}: inventario sin registrar ({ex})")
    return notas
