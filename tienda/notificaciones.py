"""Aviso al vendedor por WhatsApp cuando se aprueba un pago (CallMeBot, gratuito)."""
import os
import threading

import requests
from flask import current_app


def configured():
    return bool(os.environ.get('CALLMEBOT_PHONE', '').strip() and os.environ.get('CALLMEBOT_APIKEY', '').strip())


def sale_message(order, items, payer=None):
    test = order['producto_nombre'].startswith('Prueba de pago')
    lines = [f"{'🧪 PRUEBA — ' if test else '🛒 '}Nueva venta pagada: ${order['monto']:,}".replace(',', '.')]
    lines += [f"• {i['cantidad']} x {i['nombre']} (CAT-{i['producto_id']:04d})" for i in items]
    keys = order.keys()
    name = ' '.join(filter(None, [order['cliente_nombre'], order['cliente_apellido'] if 'cliente_apellido' in keys else '']))
    name = name or ' '.join(filter(None, [(payer or {}).get('first_name'), (payer or {}).get('last_name')]))
    if name:
        lines.append(f'Cliente: {name}')
    address = ', '.join(filter(None, [order['envio_direccion'] if 'envio_direccion' in keys else '', order['cliente_comuna']]))
    if address:
        lines.append(f'Envío: {address}')
    if 'envio_telefono' in keys and order['envio_telefono']:
        lines.append(f"Teléfono: {order['envio_telefono']}")
    if (payer or {}).get('email'):
        lines.append(f"Email: {payer['email']}")
    if order['descuento']:
        lines.append(f"Descuento compra directa: -${order['descuento']:,}".replace(',', '.'))
    lines.append(f"Código: {order['id'][:10].upper()}")
    return '\n'.join(lines)


def notify_sale(text):
    """Envía en segundo plano para no demorar la respuesta a Mercado Pago."""
    if not configured():
        return
    logger = current_app.logger
    params = {'phone': os.environ['CALLMEBOT_PHONE'].strip(), 'apikey': os.environ['CALLMEBOT_APIKEY'].strip(), 'text': text}

    def send():
        try:
            requests.get('https://api.callmebot.com/whatsapp.php', params=params, timeout=15).raise_for_status()
        except requests.RequestException:
            logger.warning('No se pudo enviar el aviso de venta por WhatsApp.')

    threading.Thread(target=send, daemon=True).start()
