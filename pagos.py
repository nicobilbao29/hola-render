"""Checkout Pro para ventas directas del catálogo con confirmación del servidor."""
import hashlib
import hmac
import os
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import requests
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for


def public_base_url():
    """Usa una URL pública configurada, nunca el Host enviado por el navegador."""
    raw = (os.environ.get('MERCADOPAGO_PUBLIC_URL') or os.environ.get('RENDER_EXTERNAL_URL') or '').strip().rstrip('/')
    try:
        url = urlsplit(raw)
        if (url.scheme != 'https' or not url.hostname or url.username or url.password
                or url.path or url.query or url.fragment or url.hostname in ('localhost', '127.0.0.1', '::1')):
            return ''
        _ = url.port
    except ValueError:
        return ''
    return raw


def payment_checks():
    # Solo se exponen indicadores booleanos al administrador.
    return {
        'token': bool(os.environ.get('MERCADOPAGO_ACCESS_TOKEN', '').strip()),
        'webhook': bool(os.environ.get('MERCADOPAGO_WEBHOOK_SECRET', '').strip()),
        'url': bool(public_base_url()),
    }


def payments_ready():
    return all(payment_checks().values())


def install(app, db, limiter):
    bp = Blueprint('payments', __name__)
    with db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS catalogo_pagos (
            id TEXT PRIMARY KEY,
            producto_id INTEGER NOT NULL,
            producto_nombre TEXT NOT NULL,
            cantidad INTEGER NOT NULL CHECK(cantidad > 0),
            monto INTEGER NOT NULL CHECK(monto > 0),
            estado TEXT NOT NULL DEFAULT 'iniciado',
            mp_preferencia_id TEXT NOT NULL DEFAULT '',
            mp_pago_id TEXT NOT NULL DEFAULT '',
            fecha_creacion TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            fecha_actualizacion TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')

    def verify_notification(payment_id):
        secret = os.environ.get('MERCADOPAGO_WEBHOOK_SECRET', '').strip()
        signature = request.headers.get('x-signature', '')
        request_id = request.headers.get('x-request-id', '')
        ts = re.search(r'(?:^|,)\s*ts=([^,]+)', signature)
        v1 = re.search(r'(?:^|,)\s*v1=([^,]+)', signature)
        if not secret or not payment_id or not request_id or not ts or not v1:
            return False
        manifest = f'id:{str(payment_id).lower()};request-id:{request_id};ts:{ts.group(1)};'
        digest = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(digest, v1.group(1))

    def sync_payment(payment_id):
        token = os.environ.get('MERCADOPAGO_ACCESS_TOKEN', '').strip()
        if not token or not str(payment_id).isdigit():
            return False
        try:
            response = requests.get(
                f'https://api.mercadopago.com/v1/payments/{payment_id}',
                headers={'Authorization': f'Bearer {token}'}, timeout=15)
            response.raise_for_status()
            payment = response.json()
        except (requests.RequestException, ValueError):
            current_app.logger.warning('No se pudo consultar el estado del pago en Mercado Pago.')
            return False

        order_id = str(payment.get('external_reference', ''))
        with db() as conn:
            order = conn.execute('SELECT * FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
            if order is None:
                return False
            try:
                amount = Decimal(str(payment.get('transaction_amount', '')))
                if not amount.is_finite():
                    return False
            except (InvalidOperation, TypeError, ValueError):
                return False
            if payment.get('currency_id') != 'CLP' or amount != Decimal(order['monto']):
                current_app.logger.warning('Notificación de Mercado Pago con importe o moneda distinta a la orden.')
                return False
            status = {
                'approved': 'aprobado', 'pending': 'pendiente', 'in_process': 'pendiente',
                'rejected': 'rechazado', 'cancelled': 'rechazado',
                'refunded': 'reembolsado', 'charged_back': 'reembolsado',
            }.get(payment.get('status'))
            if not status:
                return False
            conn.execute('''UPDATE catalogo_pagos SET estado=?,mp_pago_id=?,
                fecha_actualizacion=CURRENT_TIMESTAMP WHERE id=?''',
                (status, str(payment_id), order_id))
        return True

    @bp.post('/catalogo/producto/<int:product_id>/pagar')
    @limiter.limit('10 per minute')
    def pay(product_id):
        token = os.environ.get('MERCADOPAGO_ACCESS_TOKEN', '').strip()
        if not payments_ready():
            flash('El pago en línea aún no está configurado. Escríbenos por WhatsApp para coordinar.', 'error')
            return redirect(url_for('product', product_id=product_id))
        base = public_base_url()
        with db() as conn:
            product = conn.execute('SELECT * FROM catalogo_productos WHERE id=? AND activo=1', (product_id,)).fetchone()
        if product is None:
            abort(404)
        if product['stock'] < 1 or product['precio'] < 1:
            flash('Este producto no está disponible para pago en línea. Consulta disponibilidad por WhatsApp.', 'error')
            return redirect(url_for('product', product_id=product_id))

        order_id = os.urandom(16).hex()
        total = int(product['precio'])
        with db() as conn:
            # Se vuelve a validar el stock mientras se crea la orden.
            current = conn.execute('SELECT stock,precio,nombre,activo FROM catalogo_productos WHERE id=?', (product_id,)).fetchone()
            if current is None or not current['activo'] or current['stock'] < 1 or current['precio'] != total:
                flash('La disponibilidad o el precio cambió. Actualiza la página antes de pagar.', 'error')
                return redirect(url_for('product', product_id=product_id))
            conn.execute('''INSERT INTO catalogo_pagos
                (id,producto_id,producto_nombre,cantidad,monto) VALUES (?,?,?,?,?)''',
                (order_id, product_id, current['nombre'], 1, total))

        payload = {
            'items': [{'id': str(product_id), 'title': product['nombre'][:250],
                       'quantity': 1, 'currency_id': 'CLP', 'unit_price': float(total)}],
            'external_reference': order_id,
            'notification_url': base + url_for('payments.webhook'),
            'back_urls': {
                'success': base + url_for('payments.result', order_id=order_id),
                'pending': base + url_for('payments.result', order_id=order_id),
                'failure': base + url_for('payments.result', order_id=order_id),
            },
            'auto_return': 'approved',
            'statement_descriptor': 'YA PRODUCTOS',
        }
        try:
            response = requests.post(
                'https://api.mercadopago.com/checkout/preferences', json=payload,
                headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}, timeout=20)
            result = response.json()
            response.raise_for_status()
            checkout_url = result.get('init_point')
            if not checkout_url or not checkout_url.startswith('https://'):
                raise ValueError('Mercado Pago no entregó un enlace de pago válido.')
            with db() as conn:
                conn.execute('UPDATE catalogo_pagos SET mp_preferencia_id=? WHERE id=?',
                             (str(result.get('id', '')), order_id))
            return redirect(checkout_url, code=303)
        except (requests.RequestException, ValueError, TypeError):
            with db() as conn:
                conn.execute("UPDATE catalogo_pagos SET estado='error' WHERE id=?", (order_id,))
            current_app.logger.warning('No se pudo iniciar un checkout de Mercado Pago.')
            flash('No pudimos iniciar el pago. Inténtalo nuevamente o escríbenos por WhatsApp.', 'error')
            return redirect(url_for('product', product_id=product_id))

    @bp.post('/mercadopago/notificaciones')
    def webhook():
        body = request.get_json(silent=True) or {}
        payment_id = request.args.get('data.id') or (body.get('data') or {}).get('id')
        if not verify_notification(str(payment_id or '')):
            return {'ok': False}, 401
        if not sync_payment(payment_id):
            # Mercado Pago reintentará ante un error de consulta o de conciliación.
            return {'ok': False}, 503
        return {'ok': True}, 200

    @bp.get('/pago/resultado/<order_id>')
    def result(order_id):
        if not re.fullmatch(r'[a-f0-9]{32}', order_id):
            abort(404)
        payment_id = request.args.get('payment_id') or request.args.get('collection_id')
        if payment_id:
            sync_payment(payment_id)
        with db() as conn:
            order = conn.execute('SELECT * FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
        if order is None:
            abort(404)
        return render_template('payment_result.html', order=order)

    app.register_blueprint(bp)
