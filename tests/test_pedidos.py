import os
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from test_carrito import ENV, Base


@patch.dict(os.environ, ENV)
class PedidosTest(Base):
    def setUp(self):
        super().setUp()
        with self.client.session_transaction() as session:
            session['admin'] = True

    def order(self, order_id, estado, nombre='Ana'):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("""INSERT INTO catalogo_pagos (id,producto_id,producto_nombre,cantidad,monto,estado,cliente_nombre)
                VALUES (?,1,'Poncho',1,14990,?,?)""", (order_id, estado, nombre))
        return order_id

    def test_list_shows_paid_orders_by_default(self):
        self.order('a' * 32, 'aprobado', 'Ana')
        self.order('b' * 32, 'iniciado', 'Luis')
        html = self.client.get('/admin/pedidos').get_data(as_text=True)
        self.assertIn('Ana', html)
        self.assertNotIn('Luis', html)
        self.assertIn('Luis', self.client.get('/admin/pedidos?estado=todos').get_data(as_text=True))
        self.assertIn('Ana', self.client.get('/admin/pedidos?estado=todos&q=YP-AAAA').get_data(as_text=True))

    def test_customers_cannot_see_orders(self):
        with self.client.session_transaction() as session:
            session.clear()
        self.assertNotEqual(self.client.get('/admin/pedidos').status_code, 200)

    def test_mark_order_delivered(self):
        order_id = self.order('c' * 32, 'aprobado')
        html = self.client.get(f'/admin/pedidos/{order_id}').get_data(as_text=True)
        token = html.split('name="csrf_token" value="')[1].split('"')[0]
        self.client.post(f'/admin/pedidos/{order_id}/preparacion', data={'csrf_token': token, 'preparacion': 'entregado'})
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            self.assertEqual(conn.execute('SELECT preparacion FROM catalogo_pagos').fetchone()[0], 'entregado')

    def test_verify_finds_payment_without_id(self):
        order_id = self.order('d' * 32, 'iniciado')
        search, payment = MagicMock(), MagicMock()
        search.json.return_value = {'results': [{'id': 777}]}
        payment.json.return_value = {'external_reference': order_id, 'transaction_amount': 14990, 'currency_id': 'CLP', 'status': 'approved'}
        html = self.client.get(f'/admin/pedidos/{order_id}').get_data(as_text=True)
        token = html.split('name="csrf_token" value="')[1].split('"')[0]
        with patch('tienda.pagos.requests.get', side_effect=[search, payment]), patch('tienda.pagos.notify_sale'):
            self.client.post(f'/admin/pedidos/{order_id}/verificar', data={'csrf_token': token})
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            self.assertEqual(conn.execute('SELECT estado,mp_pago_id FROM catalogo_pagos').fetchone(), ('aprobado', '777'))


if __name__ == '__main__':
    unittest.main()
