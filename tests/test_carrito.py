import sqlite3
import tempfile
import unittest

from app import create_app


class CartTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(dict(TESTING=True, DATA_DIR=self.temp.name, SECRET_KEY='tests'))
        self.client = self.app.test_client()
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("INSERT INTO catalogo_productos(nombre,precio,stock,categoria_id) VALUES ('Poncho',14990,3,1)")
            conn.execute("INSERT INTO catalogo_productos(nombre,precio,stock,categoria_id) VALUES ('Agotado',5000,0,1)")

    def tearDown(self):
        self.temp.cleanup()

    def set_phone(self, phone):
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("UPDATE catalogo_configuracion SET valor=? WHERE clave='whatsapp'", (phone,))

    def test_no_cart_without_whatsapp(self):
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertNotIn('data-cart-add', html)
        self.assertNotIn('carrito.js', html)

    def test_cart_only_for_products_in_stock(self):
        self.set_phone('56912345678')
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertIn('data-phone="56912345678"', html)
        self.assertEqual(html.count('data-cart-add'), 1)
        self.assertIn('Avísame cuando llegue', html)
        product = self.client.get('/catalogo/producto/1').get_data(as_text=True)
        self.assertIn('max="3"', product)


if __name__ == '__main__':
    unittest.main()
