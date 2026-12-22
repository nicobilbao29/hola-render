"""Une el inventario propio con las publicaciones de Mercado Libre.

- importar(): crea en el inventario las publicaciones que faltan (código = MLC) con su stock actual.
- comparar(): mi stock vs el de ML, publicación por publicación.
- enviar(): deja en ML el stock que tengo en mi inventario.
"""
import re
from datetime import date

from flask import current_app, flash

from tienda.propio.db import consultar
from tienda.propio.repo import productos
from tienda.propio.repo.movimientos import entrada

MLC = re.compile(r'MLC\d{6,20}')
NOTA_INICIAL = 'Traído de Mercado Libre: edita esta compra y pon cuánto te costó'


def _ext():
    return current_app.extensions.get('inventario') or {}


def conectado():
    return 'publicaciones' in _ext() and bool(current_app.extensions['mercadolibre']['get']('seller'))


def _mios():
    """{item_id: [productos]} de mi inventario que tienen código ML."""
    grupos = {}
    for p in consultar("SELECT * FROM v_stock WHERE codigo_ml LIKE 'MLC%'"):
        grupos.setdefault(p['codigo_ml'], []).append(p)
    return grupos


def importar():
    mios, creados, unidades = _mios(), 0, 0
    for it in _ext()['publicaciones']():
        if it['item_id'] in mios or productos.por_codigo(it['item_id']):
            continue
        pid = productos.guardar({'codigo': it['item_id'], 'nombre': it['nombre'][:200],
                                 'categoria': it['categoria'] or 'Mercado Libre', 'codigo_ml': it['item_id']})
        if it['stock'] > 0:
            entrada(pid, date.today().isoformat(), it['stock'], 0, False, 'Stock inicial ML', NOTA_INICIAL)
            unidades += it['stock']
        creados += 1
    return creados, unidades


def comparar():
    mios, filas = _mios(), []
    for it in _ext()['publicaciones']():
        prods = mios.get(it['item_id'], [])
        fila = {'item_id': it['item_id'], 'nombre': it['nombre'], 'estado': it['estado'], 'ml': it['stock'],
                'mio': sum(int(p['stock']) for p in prods), 'productos': len(prods)}
        fila['igual'] = fila['mio'] == fila['ml'] if prods else None
        filas.append(fila)
    return filas


def enviar(item_id):
    """Pone en ML el stock de mi inventario. Devuelve (ok, mensaje)."""
    prods = _mios().get(item_id, [])
    if len(prods) != 1:
        return False, ('No está en tu inventario' if not prods else
                       'Tiene varias tallas en tu inventario: el stock por talla se cambia en Mercado Libre')
    stock = max(0, int(prods[0]['stock']))
    cuerpo, estado = _ext()['set_stock'](item_id, stock)
    if estado == 200:
        return True, f"{prods[0]['nombre'][:40]}: Mercado Libre quedó en {cuerpo['stock']}"
    return False, f"{prods[0]['nombre'][:40]}: {cuerpo.get('error', 'no se pudo actualizar')}"


def tras_cambio(pid):
    """Después de una compra o venta anotada a mano: lleva el nuevo stock a ML si el producto está publicado."""
    p = productos.obtener(pid)
    if not p or not p['codigo_ml'] or not MLC.fullmatch(p['codigo_ml']) or not conectado():
        return None
    return enviar(p['codigo_ml'])


def avisar(*pids):
    """Llama a tras_cambio y muestra el resultado. Un fallo con ML nunca deshace lo guardado aquí."""
    for pid in dict.fromkeys(p for p in pids if p):
        try:
            r = tras_cambio(pid)
        except Exception:  # sin conexión o token vencido: el inventario ya quedó guardado
            current_app.logger.exception('No se pudo enviar el stock a Mercado Libre')
            r = (False, 'No se pudo actualizar Mercado Libre; revísalo en Inventario propio → Mercado Libre')
        if r:
            flash(r[1], 'ok' if r[0] else 'error')
