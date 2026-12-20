"""Panel de pedidos recibidos por la página (Mercado Pago)."""
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for

ESTADOS_PAGO = {'aprobado': 'Pagado', 'pendiente': 'Pago pendiente', 'iniciado': 'Sin pagar', 'rechazado': 'Rechazado',
                'reembolsado': 'Reembolsado', 'error': 'Error al iniciar'}
PREPARACION = {'nuevo': 'Nuevo', 'preparado': 'Preparado', 'entregado': 'Entregado', 'cancelado': 'Cancelado'}


def install(app, db, private):
    with db() as conn:
        columns = {r[1] for r in conn.execute('PRAGMA table_info(catalogo_pagos)')}
        if 'preparacion' not in columns:
            conn.execute("ALTER TABLE catalogo_pagos ADD COLUMN preparacion TEXT NOT NULL DEFAULT 'nuevo'")

    bp = Blueprint('pedidos', __name__)

    @bp.get('/admin/pedidos')
    @private
    def page():
        estado = request.args.get('estado', 'aprobado')
        query = request.args.get('q', '').strip()[:60]
        where, args = [], []
        if estado in ESTADOS_PAGO:
            where.append('estado=?')
            args.append(estado)
        if query:
            where.append("(cliente_nombre||' '||cliente_apellido||' '||producto_nombre LIKE ? OR upper(id) LIKE ?)")
            args += [f'%{query}%', query.upper().removeprefix('YP-') + '%']
        sql = 'SELECT * FROM catalogo_pagos' + (' WHERE ' + ' AND '.join(where) if where else '')
        with db() as conn:
            orders = conn.execute(sql + ' ORDER BY fecha_creacion DESC LIMIT 300', args).fetchall()
            counts = dict(conn.execute('SELECT estado,COUNT(*) FROM catalogo_pagos GROUP BY estado').fetchall())
            month = conn.execute("""SELECT COUNT(*),COALESCE(SUM(monto),0) FROM catalogo_pagos WHERE estado='aprobado'
                AND producto_nombre NOT LIKE 'Prueba de pago%' AND fecha_actualizacion>=date('now','start of month')""").fetchone()
            pending = conn.execute("""SELECT COUNT(*) FROM catalogo_pagos WHERE estado='aprobado'
                AND preparacion IN ('nuevo','preparado')""").fetchone()[0]
        return render_template('pedidos.html', orders=orders, counts=counts, month=month, pending=pending,
                               estado=estado, q=query, estados=ESTADOS_PAGO, preparacion=PREPARACION)

    @bp.get('/admin/pedidos/<order_id>')
    @private
    def detail(order_id):
        with db() as conn:
            order = conn.execute('SELECT * FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()
            if order is None:
                abort(404)
            items = current_app.extensions['pagos']['items'](conn, order)
        subtotal = sum(i['cantidad'] * i['precio'] for i in items)
        return render_template('pedido.html', order=order, items=items, subtotal=subtotal, estados=ESTADOS_PAGO, preparacion=PREPARACION)

    @bp.post('/admin/pedidos/<order_id>/preparacion')
    @private
    def set_stage(order_id):
        stage = request.form.get('preparacion')
        if stage not in PREPARACION:
            abort(400)
        with db() as conn:
            if not conn.execute('UPDATE catalogo_pagos SET preparacion=? WHERE id=?', (stage, order_id)).rowcount:
                abort(404)
        flash(f'Pedido marcado como {PREPARACION[stage].lower()}.', 'success')
        return redirect(url_for('pedidos.detail', order_id=order_id))

    @bp.post('/admin/pedidos/<order_id>/verificar')
    @private
    def verify(order_id):
        if current_app.extensions['pagos']['check'](order_id):
            flash('Estado actualizado desde Mercado Pago.', 'success')
        else:
            flash('Mercado Pago no tiene un pago para este pedido, o no respondió.', 'error')
        return redirect(url_for('pedidos.detail', order_id=order_id))

    app.register_blueprint(bp)
