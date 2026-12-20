import os
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from test_carrito import ENV, Base

TT = {'TRACKING_EMAIL': 'a@b.cl', 'TRACKING_PASSWORD': 'x', 'TRACKING_CUSTOMER_ID': '1375'}


def response(json_body=None, status=200, content=b''):
    r = MagicMock(ok=status < 400, status_code=status, content=content)
    r.json.return_value = json_body or {}
    return r


@patch.dict(os.environ, {**ENV, **TT})
class DespachosTest(Base):
    def order(self, **values):
        data = {'id': 'a' * 32, 'producto_id': 1, 'producto_nombre': 'Poncho', 'cantidad': 1, 'monto': 14990, 'estado': 'aprobado',
                'cliente_nombre': 'Ana', 'cliente_apellido': 'Rojas', 'envio_direccion': 'Los Aromos 123', 'cliente_comuna': 'Maipú',
                'envio_telefono': '912345678', **values}
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute(f"INSERT INTO catalogo_pagos ({','.join(data)}) VALUES ({','.join('?' * len(data))})", tuple(data.values()))
        return data['id']

    def state(self, order_id):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            return conn.execute('SELECT envio_estado FROM catalogo_pagos WHERE id=?', (order_id,)).fetchone()[0]

    def test_checkout_requires_shipping_data(self):
        html = self.client.get('/catalogo').get_data(as_text=True)
        import re, json
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        with patch('tienda.pagos.requests.post') as post:
            self.client.post('/carrito/pagar', data={'csrf_token': token, 'items': json.dumps([{'id': 1, 'qty': 1}]), 'cliente_nombre': 'Ana'})
        post.assert_not_called()

    def test_shipment_created_once_with_customer_data(self):
        order_id = self.order()
        create = self.app.extensions['despachos']['create']
        with patch('tienda.despachos.requests.request', side_effect=[response({'token': 't'}), response({'ok': True})]) as req, self.app.app_context():
            self.assertTrue(create(order_id))
            self.assertFalse(create(order_id))
        package = req.call_args_list[1].kwargs['json']['packages'][0]
        self.assertEqual((package['address'], package['commune'], package['seller_code']), ('Los Aromos 123', 'Maipú', 'YP-AAAAAAAAAA'))
        self.assertEqual(self.state(order_id), 'creado')

    def test_no_shipment_without_address(self):
        order_id = self.order(envio_direccion='')
        with patch('tienda.despachos.requests.request') as req, self.app.app_context():
            self.assertFalse(self.app.extensions['despachos']['create'](order_id))
        req.assert_not_called()

    def test_failed_import_is_marked_error(self):
        order_id = self.order()
        with patch('tienda.despachos.requests.request', side_effect=[response({'token': 't'}), response({'message': 'Comuna no válida'}, 422)]), self.app.app_context():
            self.assertFalse(self.app.extensions['despachos']['create'](order_id))
        self.assertEqual(self.state(order_id), 'error')

    def test_admin_downloads_label(self):
        order_id = self.order(envio_estado='creado')
        with self.client.session_transaction() as session:
            session['admin'] = True
        with patch('tienda.despachos.requests.request', side_effect=[response({'token': 't'}), response(content=b'%PDF-1.4 x')]):
            result = self.client.get(f'/admin/despachos/{order_id}/etiqueta?tipo=termica')
        self.assertEqual(result.mimetype, 'application/pdf')
        self.assertIn('Despachos', self.client.get('/admin/despachos').get_data(as_text=True))

    def set_rules(self, **values):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.executemany('INSERT OR REPLACE INTO catalogo_configuracion VALUES (?,?)', values.items())

    def pay(self, qty=1, comuna='Maipú'):
        import re, json
        from test_carrito import SHIP
        html = self.client.get('/catalogo').get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        mp = MagicMock()
        mp.json.return_value = {'id': 'p', 'init_point': 'https://www.mercadopago.cl/x'}
        with patch('tienda.pagos.requests.post', return_value=mp) as post:
            self.client.post('/carrito/pagar', data={'csrf_token': token, 'items': json.dumps([{'id': 1, 'qty': qty}]), **SHIP, 'cliente_comuna': comuna})
        return post

    def test_comuna_without_coverage_cannot_pay(self):
        self.set_rules(envio_comunas='Maipú\nÑuñoa')
        self.pay(comuna='Valparaíso').assert_not_called()
        self.pay(comuna='Ñuñoa').assert_called_once()

    def test_shipping_fee_added_and_free_over_threshold(self):
        self.set_rules(envio_tarifa='3000', envio_gratis_desde='25000')
        items = self.pay(qty=1).call_args.kwargs['json']['items']
        self.assertEqual([(i['id'], i['unit_price']) for i in items], [('1', 14990.0), ('envio', 3000.0)])
        items = self.pay(qty=2).call_args.kwargs['json']['items']  # 29.980 - 10% = 26.982 >= 25.000 -> envío gratis
        self.assertEqual(items[0]['unit_price'], 26982.0)


if __name__ == '__main__':
    unittest.main()
