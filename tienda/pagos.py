"""Checkout Pro para ventas directas del catálogo con confirmación del servidor."""
import hashlib
import hmac
import json
import os
import re
import threading
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import requests
from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   render_template_string, request, session, url_for)
from tienda.notificaciones import notify_sale, sale_message
from tienda.despachos import shipping_cost, shipping_data, shipping_rules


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


TEST_CART_AMOUNT = 100  # Cobro total de una compra de prueba hecha por el administrador.
DISCOUNT_MIN = 25000     # Compra directa desde este monto...
DISCOUNT_RATE = 10       # ...recibe este % de descuento.


def cart_discount(subtotal):
    return subtotal * DISCOUNT_RATE // 100 if subtotal >= DISCOUNT_MIN else 0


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
        conn.execute('''CREATE TABLE IF NOT EXISTS catalogo_pago_items (
            pago_id TEXT NOT NULL REFERENCES catalogo_pagos(id) ON DELETE CASCADE,
            producto_id INTEGER NOT NULL, nombre TEXT NOT NULL,
            cantidad INTEGER NOT NULL CHECK(cantidad > 0), precio INTEGER NOT NULL CHECK(precio > 0))''')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(catalogo_pagos)')}
        for column, kind in (('cliente_nombre', "TEXT NOT NULL DEFAULT ''"), ('cliente_comuna', "TEXT NOT NULL DEFAULT ''"), ('notificado', 'INTEGER NOT NULL DEFAULT 0'), ('descuento', 'INTEGER NOT NULL DEFAULT 0'), ('stock_descontado', "TEXT NOT NULL DEFAULT ''")):
            if column not in columns:
                conn.execute(f'ALTER TABLE catalogo_pagos ADD COLUMN {column} {kind}')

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
            # Un solo aviso por orden, aunque lleguen webhook y retorno a la vez.
            first = status == 'aprobado' and conn.execute(
                'UPDATE catalogo_pagos SET notificado=1 WHERE id=? AND notificado=0', (order_id,)).rowcount
            if first:
                order = conn.execute('SELECT * FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
                items = order_items(conn, order)
        if first:
            notify_sale(sale_message(order, items, payment.get('payer')))
            discount_stock(order)
        return True

    def check_order(order_id):
        """Vuelve a consultar en Mercado Pago el último pago de una orden (por si no llegó la notificación)."""
        with db() as conn:
            order = conn.execute('SELECT mp_pago_id FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
        if order is None:
            return False
        payment_id = order['mp_pago_id']
        if not payment_id:
            token = os.environ.get('MERCADOPAGO_ACCESS_TOKEN', '').strip()
            try:
                response = requests.get('https://api.mercadopago.com/v1/payments/search',
                                        params={'external_reference': order_id, 'sort': 'date_created', 'criteria': 'desc'},
                                        headers={'Authorization': f'Bearer {token}'}, timeout=20)
                response.raise_for_status()
                results = response.json().get('results') or []
            except (requests.RequestException, ValueError, AttributeError):
                return False
            if not results:
                return False
            payment_id = str(results[0].get('id', ''))
        return bool(payment_id) and sync_payment(payment_id)

    def discount_stock(order):
        # Resta lo vendido en ML y en el catálogo, en segundo plano para responder rápido a Mercado Pago.
        inventory = current_app.extensions.get('inventario')
        if not inventory or order['producto_nombre'].startswith('Prueba de pago'):
            return
        app_obj = current_app._get_current_object()
        def run():
            with app_obj.app_context():
                try:
                    inventory['discount_order'](order['id'])
                except Exception:  # nunca botar el hilo: el pedido queda marcado para revisar
                    app_obj.logger.exception('No se pudo descontar stock del pedido %s.', order['id'][:10])
        threading.Thread(target=run, daemon=True).start()

    def order_items(conn, order):
        rows = conn.execute('SELECT * FROM catalogo_pago_items WHERE pago_id=?', (order['id'],)).fetchall()
        return rows or [{'producto_id': order['producto_id'], 'nombre': order['producto_nombre'],
                         'cantidad': order['cantidad'], 'precio': order['monto']}]

    @bp.post('/catalogo/producto/<int:product_id>/pagar')
    @limiter.limit('10 per minute')
    def pay(product_id):
        return create_checkout(product_id)

    @bp.route('/admin/pagos/prueba', methods=['GET', 'POST'])
    @limiter.limit('10 per minute')
    def test_checkout():
        # app.py valida CSRF en todas las solicitudes POST.
        if not session.get('admin'):
            return redirect(url_for('login'))
        if request.method == 'POST':
            product_id = request.form.get('producto_id', type=int)
            if not product_id or request.form.get('confirmar') != 'si':
                abort(400)
            return create_checkout(product_id, test_amount=1000)
        with db() as conn:
            products = conn.execute(
                'SELECT id,nombre,precio FROM catalogo_productos '
                'WHERE activo=1 AND stock>0 AND precio>0 ORDER BY nombre'
            ).fetchall()
        return render_template_string("""
        {% extends 'base.html' %}
        {% block content %}
        <div class="wrap admin-wrap">
          <h1>Prueba de pago real</h1>
          <p>El cobro será de $1.000 CLP. El precio del catálogo y de Mercado Libre se mantienen.</p>
          <form method="post">
            <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
            <label for="producto">Producto existente</label>
            <select id="producto" name="producto_id" required>
              <option value="">Selecciona un producto</option>
              {% for p in products %}
              <option value="{{ p['id'] }}">{{ p['nombre'] }} · ${{ p['precio'] }}</option>
              {% endfor %}
            </select>
            <p><label><input type="checkbox" name="confirmar" value="si" required>
            Entiendo que es un cobro real de $1.000.</label></p>
            <button class="button" type="submit">Ir a Mercado Pago</button>
          </form>
          <p><a href="{{ url_for('admin') }}">Volver a administración</a></p>
        </div>
        {% endblock %}
        """, products=products)

    def create_checkout(product_id, test_amount=None):
        if not payments_ready():
            flash('El pago en línea aún no está configurado. Escríbenos por WhatsApp para coordinar.', 'error')
            return redirect(url_for('product', product_id=product_id))
        with db() as conn:
            product = conn.execute('SELECT * FROM catalogo_productos WHERE id=? AND activo=1', (product_id,)).fetchone()
        if product is None:
            abort(404)
        if product['stock'] < 1 or product['precio'] < 1:
            flash('Este producto no está disponible para pago en línea. Consulta disponibilidad por WhatsApp.', 'error')
            return redirect(url_for('product', product_id=product_id))

        order_id = os.urandom(16).hex()
        catalog_price = int(product['precio'])
        total = test_amount if test_amount is not None else catalog_price
        title = ('Prueba de pago: ' if test_amount is not None else '') + product['nombre']
        with db() as conn:
            # Se vuelve a validar el stock mientras se crea la orden.
            current = conn.execute('SELECT stock,precio,nombre,activo FROM catalogo_productos WHERE id=?', (product_id,)).fetchone()
            if current is None or not current['activo'] or current['stock'] < 1 or current['precio'] != catalog_price:
                flash('La disponibilidad o el precio cambió. Actualiza la página antes de pagar.', 'error')
                return redirect(url_for('product', product_id=product_id))
            conn.execute('''INSERT INTO catalogo_pagos
                (id,producto_id,producto_nombre,cantidad,monto) VALUES (?,?,?,?,?)''',
                (order_id, product_id, title, 1, total))

        mp_items = [{'id': str(product_id), 'title': title[:250], 'quantity': 1, 'currency_id': 'CLP', 'unit_price': float(total)}]
        return send_preference(order_id, mp_items, url_for('product', product_id=product_id))

    def send_preference(order_id, mp_items, fail_url):
        token = os.environ.get('MERCADOPAGO_ACCESS_TOKEN', '').strip()
        base = public_base_url()
        result_url = base + url_for('payments.result', order_id=order_id)
        payload = {
            'items': mp_items,
            'external_reference': order_id,
            'notification_url': base + url_for('payments.webhook'),
            'back_urls': {'success': result_url, 'pending': result_url, 'failure': result_url},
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
            return redirect(fail_url)

    def parse_cart(raw):
        """Solo se aceptan id y cantidad del navegador; precios y nombres salen de la base."""
        try:
            wanted = {}
            for entry in json.loads(raw or '[]')[:30]:
                pid, qty = int(entry['id']), int(entry['qty'])
                if not 1 <= qty <= 99:
                    raise ValueError
                wanted[pid] = wanted.get(pid, 0) + qty
        except (ValueError, TypeError, KeyError):
            raise ValueError('No pudimos leer tu carrito. Vuelve a agregar los productos.')
        if not wanted:
            raise ValueError('Tu carrito está vacío.')
        return wanted

    @bp.post('/carrito/pagar')
    @limiter.limit('10 per minute')
    def pay_cart():
        back = url_for('catalog') + '#coleccion'
        if not payments_ready():
            flash('El pago en línea aún no está configurado. Escríbenos por WhatsApp para coordinar.', 'error')
            return redirect(back)
        try:
            wanted = parse_cart(request.form.get('items'))
            envio = shipping_data(request.form)
            order_id = os.urandom(16).hex()
            with db() as conn:
                marks = ','.join('?' * len(wanted))
                products = {p['id']: p for p in conn.execute(
                    f'SELECT id,nombre,precio,stock FROM catalogo_productos WHERE activo=1 AND id IN ({marks})', list(wanted))}
                lines = []
                for pid, qty in wanted.items():
                    p = products.get(pid)
                    if p is None or p['precio'] < 1 or p['stock'] < qty:
                        raise ValueError(f"{p['nombre'] if p else 'Un producto'} ya no tiene stock suficiente. Revisa tu carrito.")
                    lines.append((pid, p['nombre'], qty, p['precio']))
                rules = shipping_rules(conn)
                if envio['cliente_comuna'] not in rules['comunas']:
                    raise ValueError(f"Por ahora no despachamos a {envio['cliente_comuna']}. Elige una comuna de la lista.")
                subtotal = sum(q * price for _, _, q, price in lines)
                discount = cart_discount(subtotal)
                shipping = shipping_cost(rules, subtotal - discount)
                total = subtotal - discount + shipping
                count = sum(q for _, _, q, _ in lines)
                title = lines[0][1] if len(lines) == 1 else f'Carrito: {count} productos'
                if discount:
                    title += f' ({DISCOUNT_RATE}% dcto. compra directa)'
                if shipping:
                    title += ' + envío'
                test = bool(session.get('admin')) and request.form.get('prueba') == 'si'
                if test:
                    total, title = TEST_CART_AMOUNT, 'Prueba de pago: ' + title
                fields = {'id': order_id, 'producto_id': lines[0][0], 'producto_nombre': title, 'cantidad': count,
                          'monto': total, 'descuento': discount, 'envio_costo': shipping, **envio}
                conn.execute(f"INSERT INTO catalogo_pagos ({','.join(fields)}) VALUES ({','.join('?' * len(fields))})", tuple(fields.values()))
                conn.executemany('INSERT INTO catalogo_pago_items VALUES (?,?,?,?,?)',
                                 [(order_id, pid, nombre, qty, price) for pid, nombre, qty, price in lines])
        except ValueError as error:
            flash(str(error), 'error')
            return redirect(back)
        mp_items = [{'id': str(pid), 'title': nombre[:250], 'quantity': qty, 'currency_id': 'CLP', 'unit_price': float(price)}
                    for pid, nombre, qty, price in lines]
        if shipping:
            mp_items.append({'id': 'envio', 'title': f"Envío a {envio['cliente_comuna']}", 'quantity': 1, 'currency_id': 'CLP', 'unit_price': float(shipping)})
        if test or discount:
            # Mercado Pago no admite líneas negativas: el descuento va como un único ítem por el total.
            mp_items = [{'id': 'prueba' if test else 'carrito', 'title': title[:250], 'quantity': 1, 'currency_id': 'CLP', 'unit_price': float(total)}]
        return send_preference(order_id, mp_items, back)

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
            items = order_items(conn, order) if order else []
        if order is None:
            abort(404)
        return render_template('payment_result.html', order=order, items=items)

    app.extensions['pagos'] = {'check': check_order, 'items': order_items}

    @app.context_processor
    def discount_context():
        return {'discount': {'min': DISCOUNT_MIN, 'rate': DISCOUNT_RATE}}

    app.register_blueprint(bp)
