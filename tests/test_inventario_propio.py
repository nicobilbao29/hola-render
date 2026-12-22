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


    # --- ventas de Mercado Libre: llegan por la importación de órdenes y se registran solas ---
    def preparar_ml(self):
        import time as t
        ml = self.app.extensions['mercadolibre']
        self.app.config.update(ML_CLIENT_ID='12345', ML_CLIENT_SECRET='test', ML_REDIRECT_URI='https://example.com/mercadolibre/callback')
        for k, v in {'seller': '123', 'access': 'test', 'refresh': 'test-r', 'expires': t.time() + 3600}.items():
            ml['put'](k, v)
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE ajustes SET valor='2026-12-01' WHERE clave='ml_auto_desde'")

    def producto(self, codigo, codigo_ml, stock=5, talla=''):
        self.post('productos/guardar', codigo=codigo, nombre='Chal ' + talla, categoria='Ropa', talla=talla, codigo_ml=codigo_ml)
        with sqlite3.connect(self.db) as c:
            pid = c.execute("SELECT id FROM productos WHERE codigo=?", (codigo,)).fetchone()[0]
        self.post('entradas/guardar', producto_id=pid, fecha='2026-12-01', cantidad=str(stock), costo='6000', doc_tipo='Boleta')
        return pid

    def importar(self, status='paid', fecha='2026-12-21T15:00:00Z', sku=None, oid=2001):
        from unittest.mock import patch
        item = {'id': 'MLC123456789', 'title': 'Chal dorado', 'variation_id': None}
        if sku:
            item['seller_sku'] = sku
        orden = {'id': oid, 'seller': {'id': 123}, 'date_created': fecha, 'date_closed': fecha, 'status': status,
                 'currency_id': 'CLP', 'total_amount': 49980, 'shipping': {},
                 'order_items': [{'item': item, 'quantity': 2, 'unit_price': 24990, 'sale_fee': 3500}]}
        with patch('tienda.reportes.api_request', return_value=orden):
            self.app.extensions['reportes']['import_order'](str(oid))

    def ventas(self):
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT m.canal, m.orden_ml, m.cantidad, m.precio_unitario, COALESCE(SUM(k.monto),0) "
                             "FROM movimientos m LEFT JOIN costos_venta k ON k.movimiento_id=m.id "
                             "WHERE m.tipo='SALIDA' GROUP BY m.id").fetchall()

    def test_venta_ml_se_registra_sola_una_vez_y_se_anula(self):
        self.admin(); self.preparar_ml()
        self.producto('CH000027', 'MLC123456789')
        self.importar(); self.importar()  # ML avisa varias veces por la misma orden
        self.assertEqual(self.ventas(), [('Mercado Libre', '2001', 2, 24990, 7000)])
        self.importar(status='cancelled')
        self.assertEqual(self.ventas(), [])

    def test_venta_ml_anterior_al_inicio_no_descuenta(self):
        self.admin(); self.preparar_ml()
        self.producto('CH000027', 'MLC123456789')
        self.importar(fecha='2026-11-20T15:00:00Z')
        self.assertEqual(self.ventas(), [])

    def test_tallas_con_mismo_codigo_ml_usan_sku_o_quedan_pendientes(self):
        self.admin(); self.preparar_ml()
        self.producto('CH-S', 'MLC123456789', talla='S')
        self.producto('CH-M', 'MLC123456789', talla='M')
        self.importar(oid=2001)
        self.assertEqual(self.ventas(), [])
        self.assertIn('no pude registrar solas', self.client.get('/admin/stock-propio/salidas/').get_data(as_text=True))
        self.importar(oid=2002, sku='CH-M')
        with sqlite3.connect(self.db) as c:
            vendido = c.execute("SELECT p.codigo FROM movimientos m JOIN productos p ON p.id=m.producto_id WHERE m.tipo='SALIDA'").fetchall()
        self.assertEqual(vendido, [('CH-M',)])
        self.post('pendientes/quitar', pedido='2001', item='MLC123456789')
        self.assertNotIn('no pude registrar solas', self.client.get('/admin/stock-propio/salidas/').get_data(as_text=True))

    def test_sin_stock_queda_pendiente(self):
        self.admin(); self.preparar_ml()
        self.producto('CH000027', 'MLC123456789', stock=1)
        self.importar()
        self.assertEqual(self.ventas(), [])
        self.assertIn('Stock insuficiente', self.client.get('/admin/stock-propio/salidas/').get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
