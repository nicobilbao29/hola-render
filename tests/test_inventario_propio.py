import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import create_app

PAGINAS = ['', 'productos/', 'stock/', 'etiquetas/', 'entradas/', 'salidas/', 'gastos/', 'configuracion/']


class InventarioPropioTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app = create_app(dict(TESTING=True, DATA_DIR=self.temp.name, SECRET_KEY='tests'))
        self.client = self.app.test_client()
        self.db = Path(self.temp.name) / 'inventario.db'

    def tearDown(self):
        self.temp.cleanup()

    def admin(self):
        with self.client.session_transaction() as s:
            s['admin'] = True
            s['csrf'] = 'tok'

    def post(self, url, **data):
        return self.client.post('/admin/stock-propio/' + url, data={'csrf_token': 'tok', **data})

    def test_solo_admin(self):
        self.assertEqual(self.client.get('/admin/stock-propio/stock/').status_code, 302)
        self.assertEqual(self.client.get('/admin/stock-propio/api/productos/?q=po').status_code, 401)

    def test_paginas_cargan_y_se_registra_compra(self):
        self.admin()
        for p in PAGINAS:
            r = self.client.get('/admin/stock-propio/' + p)
            self.assertEqual(r.status_code, 200, p)
        html = self.client.get('/admin/stock-propio/productos/').get_data(as_text=True)
        self.assertIn('data-base="/admin/stock-propio"', html)
        self.post('productos/guardar', codigo='PO000011', nombre='Poncho', categoria='Vestuario', codigo_ml='CAT-0001')
        with sqlite3.connect(self.db) as c:
            pid = c.execute("SELECT id FROM productos WHERE codigo='PO000011'").fetchone()[0]
        self.post('entradas/guardar', producto_id=pid, fecha='2026-12-01', cantidad='5', costo='6000', doc_tipo='Boleta')
        api = self.client.get('/admin/stock-propio/api/productos/codigo/CAT-0001').json
        self.assertEqual((api['codigo'], api['stock']), ('PO000011', 5))

    def test_venta_web_queda_como_salida(self):
        self.admin()
        self.post('productos/guardar', codigo='PO000011', nombre='Poncho', categoria='Vestuario', codigo_ml='CAT-0001')
        with sqlite3.connect(self.db) as c:
            pid = c.execute("SELECT id FROM productos").fetchone()[0]
        self.post('entradas/guardar', producto_id=pid, fecha='2026-12-01', cantidad='5', costo='6000', doc_tipo='Boleta')
        with sqlite3.connect(self.app.config['DATABASE']) as c:
            cid = c.execute("INSERT INTO catalogo_productos (nombre,precio,stock,categoria_id) VALUES ('Poncho',14990,5,1)").lastrowid
            self.assertEqual(cid, 1)
            c.execute("INSERT INTO catalogo_pagos (id,producto_id,producto_nombre,cantidad,monto,estado) VALUES (?,1,'Poncho',2,29980,'aprobado')", ('a' * 32,))
            c.execute("INSERT INTO catalogo_pago_items VALUES (?,1,'Poncho',2,14990)", ('a' * 32,))
        with self.app.app_context():
            self.app.extensions['inventario']['discount_order']('a' * 32)
        with sqlite3.connect(self.db) as c:
            fila = c.execute("SELECT canal,orden_ml,cantidad,precio_unitario FROM movimientos WHERE tipo='SALIDA'").fetchone()
        self.assertEqual(fila, ('Web', 'YP-AAAAAAAAAA', 2, 14990))
        html = self.client.get('/admin/stock-propio/stock/').get_data(as_text=True)
        self.assertRegex(html, r'PO000011[\s\S]*?>3<')

    def test_subir_base_valida_y_respalda(self):
        import io
        self.admin()
        r = self.client.post('/admin/stock-propio/base/subir', data={'csrf_token': 'tok', 'base': (io.BytesIO(b'hola'), 'x.db')},
                             content_type='multipart/form-data')
        self.assertEqual(r.status_code, 302)
        nueva = Path(self.temp.name) / 'otra.db'
        with sqlite3.connect(nueva) as c:
            c.executescript("CREATE TABLE productos(id INTEGER PRIMARY KEY, codigo TEXT, nombre TEXT, categoria_id INTEGER); CREATE TABLE movimientos(id INTEGER PRIMARY KEY);")
            c.execute("INSERT INTO productos VALUES (1,'MIGRADO','De MySQL',1)")
        r = self.client.post('/admin/stock-propio/base/subir', data={'csrf_token': 'tok', 'base': (open(nueva, 'rb'), 'inventario.db')},
                             content_type='multipart/form-data')
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("SELECT codigo FROM productos").fetchone()[0], 'MIGRADO')
        self.assertTrue(list(Path(self.temp.name).glob('inventario_antes_*.db')))


if __name__ == '__main__':
    unittest.main()
