import json
import re
import sqlite3
import tempfile
import unittest

from app import create_app


class SeoTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app(dict(TESTING=True, DATA_DIR=self.temp.name, SECRET_KEY='tests'))
        self.client = self.app.test_client()
        with sqlite3.connect(self.app.config['DATABASE']) as conn:
            conn.execute("INSERT INTO catalogo_productos(nombre,descripcion,precio,stock,categoria_id) VALUES ('Poncho </script>','Tejido a mano',14990,2,1)")
            conn.execute("INSERT INTO catalogo_productos(nombre,precio,stock,categoria_id,activo) VALUES ('Oculto',1000,1,1,0)")

    def tearDown(self):
        self.temp.cleanup()

    def test_product_has_meta_and_valid_json_ld(self):
        html = self.client.get('/catalogo/producto/1').get_data(as_text=True)
        self.assertIn('<meta name="description" content="Tejido a mano">', html)
        self.assertIn('og:type" content="product"', html)
        raw = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S).group(1)
        data = json.loads(raw)
        self.assertEqual(data['offers']['price'], 14990)
        self.assertEqual(data['offers']['availability'], 'https://schema.org/InStock')
        self.assertEqual(data['name'], 'Poncho </script>')

    def test_sitemap_lists_only_active_products(self):
        xml = self.client.get('/sitemap.xml').get_data(as_text=True)
        self.assertIn('/catalogo/producto/1</loc>', xml)
        self.assertNotIn('/catalogo/producto/2</loc>', xml)

    def test_robots_blocks_admin_and_points_to_sitemap(self):
        text = self.client.get('/robots.txt').get_data(as_text=True)
        self.assertIn('Disallow: /admin', text)
        self.assertIn('/sitemap.xml', text)

    def test_header_has_login_link(self):
        html = self.client.get('/catalogo').get_data(as_text=True)
        self.assertIn('class="admin-link" href="/admin">Ingresar', html)

    def test_admin_sees_share_links_customers_do_not(self):
        for path in ('/catalogo', '/catalogo/producto/1'):
            self.assertNotIn('data-share-root', self.client.get(path).get_data(as_text=True))
        with self.client.session_transaction() as session:
            session['admin'] = True
        catalog = self.client.get('/catalogo').get_data(as_text=True)
        self.assertIn('data-share-root', catalog)
        html = self.client.get('/admin').get_data(as_text=True)
        self.assertIn('https://wa.me/?text=', html)
        self.assertIn('facebook.com/sharer/sharer.php?u=http', html)
        self.assertIn('%2Fcatalogo%2Fproducto%2F1', html)
        self.assertIn('Publícalo para compartir', html)


if __name__ == '__main__':
    unittest.main()
