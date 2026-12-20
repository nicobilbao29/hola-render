import gc
import json
import os
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from app import create_app


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # Windows: SQLite puede seguir abierto un instante
        self.app = create_app(dict(TESTING=True, DATA_DIR=self.temp.name, SECRET_KEY='tests'))
        self.client = self.app.test_client()
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("INSERT INTO catalogo_productos(nombre,precio,stock,categoria_id) VALUES ('Poncho',14990,3,1)")
            conn.execute("INSERT INTO catalogo_productos(nombre,precio,stock,categoria_id) VALUES ('Agotado',5000,0,1)")

    def tearDown(self):
        gc.collect()
        self.temp.cleanup()

    def set_phone(self, phone):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("UPDATE catalogo_configuracion SET valor=? WHERE clave='whatsapp'", (phone,))


class CartTest(Base):

    def test_no_cart_without_whatsapp(self):
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertNotIn('data-cart-add', html)
        self.assertNotIn('carrito.js', html)

    def test_cart_only_for_products_in_stock(self):
        self.set_phone('56912345678')
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertIn('data-phone="56912345678"', html)
        self.assertEqual(html.count('data-cart-add'), 1)
        self.assertNotIn('/catalogo/producto/2"', html)  # sin stock no se lista en el catálogo
        product = self.client.get('/catalogo/producto/1').get_data(as_text=True)
        self.assertIn('max="3"', product)


ENV = {'MERCADOPAGO_ACCESS_TOKEN': 'tok', 'MERCADOPAGO_WEBHOOK_SECRET': 'sec', 'MERCADOPAGO_PUBLIC_URL': 'https://yaproductos.cl'}
SHIP = {'cliente_nombre': 'Ana', 'cliente_apellido': 'Rojas', 'envio_direccion': 'Los Aromos 123', 'cliente_comuna': 'Maipú', 'envio_telefono': '+56 9 1234 5678'}


@patch.dict(os.environ, ENV)
class CartCheckoutTest(Base):
    def checkout(self, items, **extra):
        html = self.client.get('/catalogo').get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return self.client.post('/carrito/pagar', data={'csrf_token': token, 'items': json.dumps(items), **SHIP, **extra})

    def mp_response(self):
        response = MagicMock()
        response.json.return_value = {'id': 'pref', 'init_point': 'https://www.mercadopago.cl/checkout'}
        return response

    def test_mercadolibre_button_stays_next_to_cart(self):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("UPDATE catalogo_productos SET enlace_ml='https://articulo.mercadolibre.cl/MLC-1' WHERE id=1")
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertIn('data-cart-add', html)
        self.assertIn('Comprar en Mercado Libre', html)

    def test_cart_total_comes_from_database(self):
        with patch('tienda.pagos.requests.post', return_value=self.mp_response()) as post:
            response = self.checkout([{'id': 1, 'qty': 2, 'precio': 1}])
        self.assertEqual(response.status_code, 303)
        items = post.call_args.kwargs['json']['items']
        # 2 x 14.990 = 29.980 >= 25.000 -> 10% de descuento (2.998).
        self.assertEqual((items[0]['quantity'], items[0]['unit_price']), (1, 26982.0))
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            self.assertEqual(conn.execute('SELECT monto,descuento,cliente_nombre FROM catalogo_pagos').fetchone(), (26982, 2998, 'Ana'))

    def test_no_discount_below_minimum(self):
        with patch('tienda.pagos.requests.post', return_value=self.mp_response()) as post:
            self.checkout([{'id': 1, 'qty': 1}])
        items = post.call_args.kwargs['json']['items']
        self.assertEqual((items[0]['quantity'], items[0]['unit_price']), (1, 14990.0))

    def test_admin_test_payment_charges_100(self):
        with self.client.session_transaction() as session:
            session['admin'] = True
        html = self.client.get('/catalogo').get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        with patch('tienda.pagos.requests.post', return_value=self.mp_response()) as post:
            self.client.post('/carrito/pagar', data={'csrf_token': token, 'items': json.dumps([{'id': 1, 'qty': 2}]), 'prueba': 'si', **SHIP})
        self.assertEqual(post.call_args.kwargs['json']['items'][0]['unit_price'], 100.0)

    def test_customer_cannot_use_test_price(self):
        with patch('tienda.pagos.requests.post', return_value=self.mp_response()) as post:
            html = self.client.get('/catalogo').get_data(as_text=True)
            token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
            self.client.post('/carrito/pagar', data={'csrf_token': token, 'items': json.dumps([{'id': 1, 'qty': 1}]), 'prueba': 'si', **SHIP})
        self.assertEqual(post.call_args.kwargs['json']['items'][0]['unit_price'], 14990.0)

    def test_quantity_over_stock_is_rejected(self):
        with patch('tienda.pagos.requests.post') as post:
            response = self.checkout([{'id': 1, 'qty': 4}])
        post.assert_not_called()
        self.assertEqual(response.status_code, 302)

    def test_seller_notified_once_when_approved(self):
        with patch('tienda.pagos.requests.post', return_value=self.mp_response()):
            self.checkout([{'id': 1, 'qty': 1}])
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            order_id = conn.execute('SELECT id FROM catalogo_pagos').fetchone()[0]
        payment = MagicMock()
        payment.json.return_value = {'external_reference': order_id, 'transaction_amount': 14990, 'currency_id': 'CLP', 'status': 'approved', 'payer': {'email': 'a@b.cl'}}
        with patch('tienda.pagos.requests.get', return_value=payment), patch('tienda.pagos.notify_sale') as notify:
            self.client.get(f'/pago/resultado/{order_id}?payment_id=123')
            self.client.get(f'/pago/resultado/{order_id}?payment_id=123')
        notify.assert_called_once()
        with sqlite3.connect(self.app.config['DATABASE']) as conn:  # el envío no se crea solo: Ecourier cobra cada orden
            self.assertEqual(conn.execute('SELECT envio_estado FROM catalogo_pagos').fetchone()[0], '')
        self.assertIn('1 x Poncho (CAT-0001)', notify.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
