"""Despachos Flex con TrackingTech: crea el envío al aprobarse el pago, etiqueta y estado."""
import os
import threading

import requests
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for
from io import BytesIO

URL_BASE = 'https://api-app.trackingtech.cl/api/external'
ESTADOS = {
    'created': 'Creado', 'validated': 'Validado', 'assigned': 'Asignado', 'in_warehouse': 'En bodega',
    'in_route': 'En ruta', 'on_way_to_destination': 'Camino al destino', 'delivered': 'Entregado',
    'nobody_at_home': 'Nadie en domicilio', 'returned_to_seller': 'Devuelto al vendedor', 'cancelled': 'Cancelado',
}
# Datos que el cliente ingresa al pagar: (campo, etiqueta, largo máximo, obligatorio).
CAMPOS_ENVIO = (
    ('cliente_nombre', 'Nombre', 60, True), ('cliente_apellido', 'Apellido', 60, True),
    ('envio_direccion', 'Dirección', 160, True), ('cliente_comuna', 'Comuna', 60, True),
    ('envio_telefono', 'Teléfono', 20, True), ('envio_email', 'Email', 120, False),
    ('envio_indicaciones', 'Indicaciones', 200, False),
)


COMUNAS_RM = (
    'Alhué', 'Buin', 'Calera de Tango', 'Cerrillos', 'Cerro Navia', 'Colina', 'Conchalí', 'Curacaví', 'El Bosque',
    'El Monte', 'Estación Central', 'Huechuraba', 'Independencia', 'Isla de Maipo', 'La Cisterna', 'La Florida',
    'La Granja', 'La Pintana', 'La Reina', 'Lampa', 'Las Condes', 'Lo Barnechea', 'Lo Espejo', 'Lo Prado', 'Macul',
    'Maipú', 'María Pinto', 'Melipilla', 'Ñuñoa', 'Padre Hurtado', 'Paine', 'Pedro Aguirre Cerda', 'Peñaflor',
    'Peñalolén', 'Pirque', 'Providencia', 'Pudahuel', 'Puente Alto', 'Quilicura', 'Quinta Normal', 'Recoleta',
    'Renca', 'San Bernardo', 'San Joaquín', 'San José de Maipo', 'San Miguel', 'San Pedro', 'San Ramón', 'Santiago',
    'Talagante', 'Tiltil', 'Vitacura',
)
# Reglas por defecto; se editan en Panel → Despachos y se guardan en catalogo_configuracion.
REGLAS_DEFECTO = {'envio_comunas': '\n'.join(COMUNAS_RM), 'envio_tarifa': '0', 'envio_gratis_desde': '0', 'envio_hora_corte': '13:00'}


def shipping_rules(conn):
    stored = dict(conn.execute("SELECT clave,valor FROM catalogo_configuracion WHERE clave LIKE 'envio_%'").fetchall())
    rules = {**REGLAS_DEFECTO, **stored}
    return {'comunas': [c for c in rules['envio_comunas'].split('\n') if c], 'tarifa': int(rules['envio_tarifa']),
            'gratis_desde': int(rules['envio_gratis_desde']), 'hora_corte': rules['envio_hora_corte']}


def shipping_cost(rules, amount):
    free = rules['gratis_desde'] and amount >= rules['gratis_desde']
    return 0 if free else rules['tarifa']


class TrackingError(Exception):
    pass


def configured():
    return all(env(k) for k in ('TRACKING_EMAIL', 'TRACKING_PASSWORD', 'TRACKING_CUSTOMER_ID'))


def customer_id():
    return int(env('TRACKING_CUSTOMER_ID'))


def seller_code(order):
    return 'YP-' + order['id'][:10].upper()


def shipping_data(form):
    """Valida los datos de envío del formulario. Devuelve dict o lanza ValueError."""
    data = {}
    for field, label, size, required in CAMPOS_ENVIO:
        value = ' '.join(form.get(field, '').split())[:size]
        if required and not value:
            raise ValueError(f'Completa {label.lower()} para poder despachar tu pedido.')
        data[field] = value
    if sum(c.isdigit() for c in data['envio_telefono']) < 8:
        raise ValueError('Escribe un teléfono válido para coordinar la entrega.')
    return data


def api(method, path, token=None, **kwargs):
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        return requests.request(method, URL_BASE + path, headers=headers, timeout=30, allow_redirects=False, **kwargs)
    except requests.RequestException:
        raise TrackingError('No hubo conexión con TrackingTech.') from None


def env(name):
    # Tolera comillas o espacios pegados por error en Render.
    return os.environ.get(name, '').strip().strip('"\'').strip()


def login():
    response = api('POST', '/login', json={'email': env('TRACKING_EMAIL'), 'password': env('TRACKING_PASSWORD')})
    try:
        token = response.json().get('token') if response.ok else None
    except (ValueError, AttributeError):
        token = None
    if not token:
        detail = 'credenciales incorrectas' if response.status_code in (401, 422) else error_message(response)
        raise TrackingError(f'TrackingTech rechazó el inicio de sesión ({response.status_code}: {detail}). '
                            'Revisa TRACKING_EMAIL y TRACKING_PASSWORD en Render, sin comillas.')
    return token


def error_message(response):
    try:
        body = response.json()
        return str(body.get('message') or body.get('Message') or body)[:300]
    except ValueError:
        return f'HTTP {response.status_code}'


def import_package(order):
    package = {
        'name': order['cliente_nombre'], 'last_name': order['cliente_apellido'],
        'address': order['envio_direccion'], 'commune': order['cliente_comuna'],
        'phone': order['envio_telefono'] or None, 'email': order['envio_email'] or None,
        'indications': order['envio_indicaciones'] or None,
        'seller_code': seller_code(order), 'package_description': order['producto_nombre'][:200], 'boxes_quantity': 1,
    }
    response = api('POST', '/packagesImport', login(), json={'customerId': customer_id(), 'packages': [package]})
    if not response.ok:
        raise TrackingError('TrackingTech no aceptó el envío: ' + error_message(response))


def package_status(order):
    response = api('GET', '/packageStatus', login(), params={'customerId': customer_id(), 'sellerCode': seller_code(order)})
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not response.ok or not isinstance(body, dict) or not body.get('status'):
        raise TrackingError('No se pudo consultar el estado: ' + error_message(response))
    return body


def label_pdf(order, kind):
    response = api('GET', '/packagesLabel', login(), params=[('customerId', customer_id()), ('seller_codes[]', seller_code(order)), ('type', kind)])
    if not (response.ok and response.content.startswith(b'%PDF-')):
        raise TrackingError('La etiqueta aún no está disponible (la dirección puede estar en validación): ' + error_message(response))
    return response.content


def install(app, db, private):
    with db() as conn:
        columns = {r[1] for r in conn.execute('PRAGMA table_info(catalogo_pagos)')}
        for column in ('cliente_apellido', 'envio_direccion', 'envio_telefono', 'envio_email', 'envio_indicaciones',
                       'envio_estado', 'envio_error', 'envio_tracking'):
            if column not in columns:
                conn.execute(f"ALTER TABLE catalogo_pagos ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        if 'envio_costo' not in columns:
            conn.execute('ALTER TABLE catalogo_pagos ADD COLUMN envio_costo INTEGER NOT NULL DEFAULT 0')

    def find(order_id):
        with db() as conn:
            order = conn.execute('SELECT * FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
        if order is None:
            abort(404)
        return order

    def save(order_id, **fields):
        with db() as conn:
            conn.execute('UPDATE catalogo_pagos SET ' + ','.join(f'{k}=?' for k in fields) + ' WHERE id=?', (*fields.values(), order_id))

    def create_shipment(order_id):
        """Crea el envío una sola vez. Sin datos de envío o sin configuración, no envía nada."""
        with db() as conn:
            claimed = conn.execute("""UPDATE catalogo_pagos SET envio_estado='enviando' WHERE id=? AND estado='aprobado'
                AND envio_direccion<>'' AND envio_estado IN ('','error')""", (order_id,)).rowcount
        if not claimed:
            return False
        if not configured():
            save(order_id, envio_estado='error', envio_error='Faltan TRACKING_EMAIL, TRACKING_PASSWORD o TRACKING_CUSTOMER_ID.')
            return False
        try:
            import_package(find(order_id))
            save(order_id, envio_estado='creado', envio_error='')
            return True
        except TrackingError as error:
            # Ante un corte, el envío pudo crearse igual: "Actualizar estado" lo confirma antes de reintentar.
            save(order_id, envio_estado='error', envio_error=str(error))
            current_app.logger.warning('No se pudo crear el despacho %s.', order_id[:10])
            return False

    def on_paid(order):
        # Las compras de prueba del administrador no generan despachos reales.
        if order['producto_nombre'].startswith('Prueba de pago'):
            return
        def run():
            with app.app_context():
                create_shipment(order['id'])
        threading.Thread(target=run, daemon=True).start()

    bp = Blueprint('despachos', __name__)

    @app.context_processor
    def shipping_context():
        with db() as conn:
            return {'shipping': shipping_rules(conn)}

    @bp.post('/admin/despachos/reglas')
    @private
    def rules():
        comunas = [c for c in request.form.getlist('comunas') if c in COMUNAS_RM]
        hora = request.form.get('hora_corte', '').strip()
        try:
            tarifa, gratis = int(request.form.get('tarifa') or 0), int(request.form.get('gratis_desde') or 0)
            if not comunas or not 0 <= tarifa <= 100000 or not 0 <= gratis <= 10000000 or len(hora) != 5 or hora[2] != ':':
                raise ValueError
        except ValueError:
            flash('Revisa las reglas: al menos una comuna, montos en pesos sin puntos y hora como 13:00.', 'error')
            return redirect(url_for('despachos.page'))
        values = {'envio_comunas': '\n'.join(comunas), 'envio_tarifa': str(tarifa), 'envio_gratis_desde': str(gratis), 'envio_hora_corte': hora}
        with db() as conn:
            conn.executemany('INSERT OR REPLACE INTO catalogo_configuracion VALUES (?,?)', values.items())
        flash('Reglas de envío guardadas.', 'success')
        return redirect(url_for('despachos.page'))

    @bp.get('/admin/despachos')
    @private
    def page():
        with db() as conn:
            orders = conn.execute("""SELECT * FROM catalogo_pagos WHERE estado='aprobado'
                ORDER BY fecha_actualizacion DESC LIMIT 200""").fetchall()
        return render_template('despachos.html', orders=orders, ready=configured(), estados=ESTADOS, seller_code=seller_code, comunas_rm=COMUNAS_RM)

    @bp.post('/admin/despachos/<order_id>/crear')
    @private
    def create(order_id):
        order = find(order_id)
        if not order['envio_direccion']:
            flash('Este pedido no tiene datos de envío: no se puede despachar.', 'error')
        elif create_shipment(order_id):
            flash('Envío creado en TrackingTech.', 'success')
        else:
            flash(find(order_id)['envio_error'] or 'El envío ya estaba creado.', 'error')
        return redirect(url_for('despachos.page'))

    @bp.post('/admin/despachos/<order_id>/estado')
    @private
    def refresh(order_id):
        order = find(order_id)
        try:
            body = package_status(order)
            status = body['status']
            save(order_id, envio_estado=status, envio_tracking=str(body.get('tracking_id') or ''), envio_error='')
            flash(f"Estado: {ESTADOS.get(status, status)}", 'success')
        except TrackingError as error:
            flash(str(error), 'error')
        return redirect(url_for('despachos.page'))

    @bp.get('/admin/despachos/<order_id>/etiqueta')
    @private
    def label(order_id):
        order = find(order_id)
        kind = 1 if request.args.get('tipo') == 'termica' else 2
        try:
            pdf = label_pdf(order, kind)
        except TrackingError as error:
            flash(str(error), 'error')
            return redirect(url_for('despachos.page'))
        return send_file(BytesIO(pdf), mimetype='application/pdf', as_attachment=True,
                         download_name=f'etiqueta_{seller_code(order)}.pdf')

    app.register_blueprint(bp)
    app.extensions['despachos'] = {'on_paid': on_paid, 'create': create_shipment}
