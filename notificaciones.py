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
    name = order['cliente_nombre'] or ' '.join(filter(None, [(payer or {}).get('first_name'), (payer or {}).get('last_name')]))
    if name:
        lines.append(f'Cliente: {name}')
    if order['cliente_comuna']:
        lines.append(f"Comuna: {order['cliente_comuna']}")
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
