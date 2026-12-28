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


    # --- traer publicaciones de ML y mandarles el stock del inventario ---
    def publicacion(self, item_id, nombre, stock):
        with sqlite3.connect(self.app.config['DATABASE']) as c:
            c.execute("INSERT OR IGNORE INTO catalogo_categorias (nombre) VALUES ('Disfraces')")
            cat = c.execute("SELECT id FROM catalogo_categorias WHERE nombre='Disfraces'").fetchone()[0]
            pid = c.execute("INSERT INTO catalogo_productos (nombre,precio,stock,categoria_id) VALUES (?,9990,?,?)", (nombre, stock, cat)).lastrowid
            c.execute("INSERT INTO catalogo_ml_items VALUES (?,?,'123','active','2026-12-22')", (item_id, pid))

    def test_traer_publicaciones_de_ml_sin_duplicar(self):
        self.admin(); self.preparar_ml()
        self.publicacion('MLC111111111', 'Peluca rubia', 4)
        self.publicacion('MLC222222222', 'Disfraz pirata', 0)
        self.producto('CH000027', 'MLC222222222', stock=2)  # ya estaba en mi inventario
        self.post('mercado-libre/importar'); self.post('mercado-libre/importar')
        with sqlite3.connect(self.db) as c:
            filas = c.execute("SELECT p.codigo, p.codigo_ml, c.nombre, COALESCE(SUM(m.cantidad),0) FROM productos p "
                              "JOIN categorias c ON c.id=p.categoria_id LEFT JOIN movimientos m ON m.producto_id=p.id "
                              "GROUP BY p.id ORDER BY p.codigo").fetchall()
        self.assertEqual(filas, [('CH000027', 'MLC222222222', 'Ropa', 2), ('MLC111111111', 'MLC111111111', 'Disfraces', 4)])
        html = self.client.get('/admin/stock-propio/mercado-libre/').get_data(as_text=True)
        self.assertIn('Poner 2 en ML', html)       # pirata: 2 en mi inventario, 0 en ML
        self.assertNotIn('Peluca rubia', html)    # iguales: no aparece en diferencias

    def test_compra_manual_actualiza_ml_y_venta_ml_manual_no(self):
        self.admin(); self.preparar_ml()
        self.publicacion('MLC111111111', 'Peluca rubia', 4)
        enviados = []
        self.app.extensions['inventario']['set_stock'] = lambda item, n: (enviados.append((item, n)) or ({'stock': n}, 200))
        pid = self.producto('PE001', 'MLC111111111', stock=4)
        self.post('entradas/guardar', producto_id=pid, fecha='2026-12-22', cantidad='3', costo='5000', doc_tipo='Boleta')
        self.post('salidas/guardar', producto_id=pid, fecha='2026-12-22', cantidad='1', precio='9990', canal='Local')
        self.post('salidas/guardar', producto_id=pid, fecha='2026-12-22', cantidad='1', precio='9990', canal='Mercado Libre')
        self.assertEqual(enviados, [('MLC111111111', 4), ('MLC111111111', 7), ('MLC111111111', 6)])


    # --- publicar en ML desde el inventario (ML simulado) ---
    def test_publicar_en_ml_desde_el_inventario(self):
        from unittest.mock import patch
        self.admin(); self.preparar_ml()
        pid = self.producto('JU0001', '', stock=3)
        from PIL import Image
        fotos = Path(self.temp.name) / 'inventario_fotos'; fotos.mkdir(exist_ok=True)
        Image.new('RGB', (600, 600), 'red').save(fotos / 'ludo.webp')
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE productos SET nombre='Juego de mesa Ludo', foto='fotos/ludo.webp' WHERE id=?", (pid,))
        llamadas = []

        def ml(path, data=None, method=None):
            llamadas.append((path.split('?')[0], method, data))
            if 'domain_discovery' in path:
                return [{'category_id': 'MLC1161', 'category_name': 'Juegos de Mesa', 'domain_name': 'Juegos de mesa'}]
            if path.endswith('/attributes'):
                return [{'id': 'BRAND', 'name': 'Marca', 'tags': {'required': True}, 'values': [{'id': '9', 'name': 'Abba Games'}]},
                        {'id': 'GENDER', 'name': 'Género', 'tags': {'required': True}, 'values': [{'id': '7', 'name': 'Unisex'}]},
                        {'id': 'MODEL', 'name': 'Modelo', 'tags': {}},
                        {'id': 'CHARACTER', 'name': 'Personaje', 'tags': {'new_required': True}},
                        {'id': 'MATERIAL', 'name': 'Material', 'tags': {}},
                        {'id': 'ITEM_CONDITION', 'name': 'Condición', 'tags': {'required': True}},
                        {'id': 'AGE', 'name': 'Edad', 'tags': {'read_only': True}}]
            if path.startswith('/categories/'):
                return {'path_from_root': [{'name': 'Juegos'}, {'name': 'Juegos de Mesa'}]}
            if path == '/items/validate':
                return {}
            if path == '/items':
                return {'id': 'MLC999000111', 'permalink': 'https://articulo.mercadolibre.cl/x'}
            return {}
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml), \
             patch('tienda.propio.publicar_ml.upload_photo', return_value='FOTO1'), \
             patch('tienda.propio.publicar_ml._token', return_value='t'):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}').get_data(as_text=True)
            self.assertIn('MLC1161', html)
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC1161').get_data(as_text=True)
            self.assertIn('Marca *', html); self.assertNotIn('Condición', html)
            self.assertIn('Personaje *', html)                      # new_required también es obligatorio
            self.assertIn('Más datos del producto (1)', html)       # Material queda en los opcionales
            datos = dict(categoria='MLC1161', titulo='Juego de mesa Ludo', precio='9990', cantidad='3', tipo='gold_special',
                         descripcion='Ludo clásico', alto_cm='5', ancho_cm='30', largo_cm='30,5', peso_g='800', attr_BRAND='Genérica', attr_GENDER='unisex', attr_MODEL='')
            self.post(f'mercado-libre/publicar/{pid}', accion='validar', **datos)
            self.post(f'mercado-libre/publicar/{pid}', accion='publicar', **datos)
        aviso = next(d for p, m, d in llamadas if p == '/items')
        self.assertEqual((aviso['family_name'], aviso['price'], aviso['available_quantity'], aviso['pictures']),
                         ('Juego de mesa Ludo', 9990, 3, [{'id': 'FOTO1'}]))
        self.assertNotIn('title', aviso)
        self.assertIn({'id': 'SELLER_PACKAGE_LENGTH', 'value_name': '31 cm'}, aviso['attributes'])
        self.assertIn({'id': 'SELLER_PACKAGE_WEIGHT', 'value_name': '800 g'}, aviso['attributes'])
        self.assertIn({'id': 'SELLER_SKU', 'value_name': 'JU0001'}, aviso['attributes'])
        self.assertIn({'id': 'BRAND', 'value_name': 'Genérica'}, aviso['attributes'])
        self.assertIn({'id': 'GENDER', 'value_id': '7'}, aviso['attributes'])
        self.assertIn(('/items/MLC999000111/description', 'POST', {'plain_text': 'Ludo clásico'}), llamadas)
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("SELECT codigo_ml, peso_g FROM productos WHERE id=?", (pid,)).fetchone(), ('MLC999000111', 800))


    def test_publicar_ropa_con_guia_de_talles(self):
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        publicar_ml._CACHE.clear()
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0001', '', stock=2, talla='M')
        from PIL import Image
        fotos = Path(self.temp.name) / 'inventario_fotos'; fotos.mkdir(exist_ok=True)
        Image.new('RGB', (600, 600), 'blue').save(fotos / 've.jpg')
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE productos SET foto='fotos/ve.jpg' WHERE id=?", (pid,))
        enviado = {}

        def ml(path, data=None, method=None):
            if path.endswith('/attributes'):
                return [{'id': 'BRAND', 'name': 'Marca', 'tags': {'required': True}},
                        {'id': 'SIZE', 'name': 'Talla', 'tags': {'required': True}},
                        {'id': 'SIZE_GRID_ID', 'name': 'ID de la guía de talles', 'tags': {'required': True}}]
            if path == '/catalog/charts/664737':
                return {'id': '664737', 'main_attribute_id': 'SIZE', 'rows': [
                    {'id': '664737:1', 'attributes': [{'id': 'SIZE', 'values': [{'name': 'S'}]}]},
                    {'id': '664737:2', 'attributes': [{'id': 'SIZE', 'values': [{'name': 'M'}]}]}]}
            if path.startswith('/categories/'):
                return {'path_from_root': [{'name': 'Vestuario'}, {'name': 'Vestidos'}]}
            if path == '/items':
                enviado.update(data); return {'id': 'MLC777', 'permalink': ''}
            return {}
        datos = dict(categoria='MLC1', titulo='Vestido Fiesta Azul Mujer', precio='24990', cantidad='2', tipo='gold_special',
                     alto_cm='5', ancho_cm='30', largo_cm='40', peso_g='300', attr_BRAND='Genérica', attr_SIZE='M', guia='664737')
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml), \
             patch('tienda.propio.publicar_ml.upload_photo', return_value='F1'), \
             patch('tienda.propio.publicar_ml._token', return_value='t'), \
             patch.dict(self.app.extensions['mercadolibre'], {'import_item': lambda i: None}):
            self.post(f'mercado-libre/publicar/{pid}', accion='guia', **datos)           # cargar tallas
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC1').get_data(as_text=True)
            self.assertIn('Guía de talles', html)
            self.assertIn('<option value="664737:2" selected>M</option>', html)          # elige sola la talla del producto
            self.post(f'mercado-libre/publicar/{pid}', accion='publicar', guia_fila='664737:2', **datos)
        self.assertIn({'id': 'SIZE_GRID_ID', 'value_name': '664737'}, enviado['attributes'])
        self.assertIn({'id': 'SIZE_GRID_ROW_ID', 'value_name': '664737:2'}, enviado['attributes'])
        with sqlite3.connect(self.db) as c:  # la guía queda recordada para ese producto (modelo)
            self.assertEqual(c.execute("SELECT valor FROM ajustes WHERE clave=?", (f'guia_p{pid}',)).fetchone()[0], '664737')


    def test_crear_guia_de_talles_en_la_app(self):
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        publicar_ml._CACHE.clear()
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0002', '', stock=1, talla='M')
        creada = {}

        def ml(path, data=None, method=None):
            if path.endswith('/attributes'):
                return [{'id': 'GENDER', 'name': 'Género', 'tags': {'required': True},
                         'values': [{'id': '339665', 'name': 'Mujer'}, {'id': '339666', 'name': 'Hombre'}]},
                        {'id': 'SIZE_GRID_ID', 'name': 'Guía', 'tags': {'required': True}}]
            if 'domain_discovery' in path:
                return [{'category_id': 'MLC1', 'domain_id': 'MLC-DRESSES'}]
            if path.startswith('/domains/DRESSES/technical_specs'):
                assert data['attributes'][0]['values'][0]['id'] == '339665'
                return {'input': {'groups': [{'components': [{'attributes': [
                    {'id': 'SIZE', 'name': 'Talla', 'value_type': 'string', 'tags': ['required', 'main_attribute_candidate']},
                    {'id': 'BRAND', 'name': 'Marca', 'value_type': 'string', 'tags': ['grid_filter']},
                    {'id': 'BODY_CHEST_FROM', 'name': 'Contorno de pecho desde', 'value_type': 'number_unit', 'tags': ['required', 'BODY_MEASURE']},
                    {'id': 'GARMENT_LENGTH', 'name': 'Largo prenda', 'value_type': 'number_unit', 'tags': ['CLOTHING_MEASURE']}]}]}]}}
            if path == '/catalog/charts':
                creada.update(data); return {'id': '900001'}
            return {}
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml):
            url = f'/admin/stock-propio/mercado-libre/guia/{pid}?categoria=MLC1&q=Vestido+fiesta'
            self.assertIn('Mujer', self.client.get(url).get_data(as_text=True))           # primero elige género
            # por defecto: medidas de la prenda, sin valores inventados; la primera fila trae la talla del producto
            html = self.client.get(url + '&genero=339665').get_data(as_text=True)
            self.assertIn('Largo prenda', html); self.assertNotIn('Contorno de pecho', html)
            self.assertIn('name="c_0_SIZE" value="M"', html); self.assertNotIn('value="86"', html)
            # medidas del cuerpo: vienen referencias típicas
            html = self.client.get(url + '&genero=339665&tipo=BODY_MEASURE').get_data(as_text=True)
            self.assertIn('Contorno de pecho desde *', html); self.assertNotIn('Largo prenda', html)
            self.assertIn('value="86"', html)                                               # referencia: pecho talla S mujer
            datos = {'categoria': 'MLC1', 'q': 'Vestido fiesta', 'genero': '339665', 'dominio': 'DRESSES', 'nombre': 'Guía vestidos', 'tipo': 'BODY_MEASURE',
                     'marca': 'Genérica', 'c_0_SIZE': 'S', 'c_0_BODY_CHEST_FROM': '86', 'c_1_SIZE': 'M', 'c_1_BODY_CHEST_FROM': '92'}
            r = self.post(f'mercado-libre/guia/{pid}', **datos)
        self.assertEqual((creada['domain_id'], creada['site_id']), ('DRESSES', 'MLC'))
        self.assertEqual(creada['main_attribute'], {'attributes': [{'site_id': 'MLC', 'id': 'SIZE'}]})
        self.assertIn({'id': 'BRAND', 'values': [{'name': 'Genérica'}]}, creada['attributes'])
        self.assertEqual(creada['rows'], [
            {'attributes': [{'id': 'SIZE', 'values': [{'name': 'S'}]}, {'id': 'BODY_CHEST_FROM', 'values': [{'name': '86 cm'}]}]},
            {'attributes': [{'id': 'SIZE', 'values': [{'name': 'M'}]}, {'id': 'BODY_CHEST_FROM', 'values': [{'name': '92 cm'}]}]}])
        self.assertEqual(creada['measure_type'], 'BODY_MEASURE')
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("SELECT valor FROM ajustes WHERE clave=?", (f'guia_p{pid}',)).fetchone()[0], '900001')
            self.assertIn('Guía vestidos', c.execute("SELECT valor FROM ajustes WHERE clave='guias'").fetchone()[0])


    def test_tabla_de_medidas_se_descarga_y_se_vuelve_a_cargar(self):
        import io
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        publicar_ml._CACHE.clear()
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0003', '', stock=1, talla='L')
        ficha = {'principal': 'SIZE', 'generales': [], 'columnas': [
            {'id': 'SIZE', 'nombre': 'Talla', 'obligatorio': True, 'valores': [], 'medida': False},
            {'id': 'GARMENT_LENGTH', 'nombre': 'Largo de la prenda', 'obligatorio': True, 'valores': [], 'medida': True}]}
        base = {'categoria': 'MLC1', 'q': 'Vestido', 'genero': '339665', 'dominio': 'DRESSES', 'tipo': 'CLOTHING_MEASURE'}
        with patch('tienda.propio.web.mercadolibre._genero', return_value=(('339665', 'Mujer'), [])), \
             patch('tienda.propio.publicar_ml.ficha_guia', return_value=ficha):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/guia/{pid}', query_string=base).get_data(as_text=True)
            self.assertEqual(html.count('class="fila-talla" hidden'), 5)          # una sola talla visible: la del producto
            r = self.post(f'mercado-libre/guia/{pid}', hacer='descargar', nombre_tabla='tabla vestidos',
                          c_0_SIZE='L', c_0_GARMENT_LENGTH='120', **base)
            self.assertIn('tabla vestidos.csv', r.headers['Content-Disposition'])
            csv = r.get_data(as_text=True)
            self.assertEqual(csv.lstrip('\ufeff').splitlines(), ['Talla;Largo de la prenda', 'L;120'])
            r = self.client.post(f'/admin/stock-propio/mercado-libre/guia/{pid}', content_type='multipart/form-data',
                                 data={'csrf_token': 'tok', 'hacer': 'cargar', **base,
                                       'tabla': (io.BytesIO('Talla;Largo de la prenda\nM;115\nL;120\n'.encode()), 'tabla vestidos.csv')})
            html = r.get_data(as_text=True)
        self.assertIn('name="c_0_SIZE" value="M"', html); self.assertIn('name="c_1_GARMENT_LENGTH" value="120"', html)
        self.assertEqual(html.count('class="fila-talla" hidden'), 4)


    def test_guia_sin_medidas_de_ml_igual_deja_poner_la_talla(self):
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0004', '', stock=1, talla='L')
        raro = {'algo': [{'otra_cosa': 1}]}  # respuesta de ML sin atributos reconocibles
        with patch('tienda.propio.web.mercadolibre._genero', return_value=(('339665', 'Mujer'), [])), \
             patch('tienda.propio.publicar_ml.dominio', return_value='DRESSES'), \
             patch('tienda.propio.publicar_ml._ml', return_value=raro):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/guia/{pid}?categoria=MLC1&q=Vestido&genero=339665').get_data(as_text=True)
        self.assertIn('name="c_0_SIZE" value="L"', html)       # la talla siempre se puede escribir
        self.assertIn('no informó qué medidas', html); self.assertIn('otra_cosa', html)
        # y las medidas se reconocen aunque ML no use value_type ni etiquetas de tipo de medida
        spec = {'groups': [{'attributes': [{'id': 'SIZE', 'name': 'Talla', 'tags': ['required']},
                                            {'id': 'GARMENT_LENGTH', 'name': 'Largo', 'tags': ['required']},
                                            {'id': 'BODY_CHEST', 'name': 'Pecho', 'tags': []}]}]}
        with patch('tienda.propio.publicar_ml._ml', return_value=spec):
            ids = [c['id'] for c in publicar_ml.ficha_guia('DRESSES', ('339665', 'Mujer'))['columnas']]
        self.assertEqual(ids, ['SIZE', 'GARMENT_LENGTH'])


    def test_crear_guia_copiando_una_existente_de_ml(self):
        from unittest.mock import patch
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0005', '', stock=1, talla='L')
        fila = lambda n, t, e, pecho, cint: {'id': f'111:{n}', 'attributes': [
            {'id': 'SIZE', 'name': 'Talla de la etiqueta', 'values': [{'name': t}]},
            {'id': 'FILTRABLE_SIZE', 'name': 'Equivalencias', 'values': [{'id': f'9{n}', 'name': e}]},
            {'id': 'CHEST_CIRCUMFERENCE_FROM', 'name': 'Contorno del pecho', 'values': [{'name': f'{pecho} cm'}]},
            {'id': 'WAIST_CIRCUMFERENCE_FROM', 'name': 'Contorno de la cintura', 'values': [{'name': f'{cint} cm'}]}]}
        guia = {'id': '111', 'domain_id': 'DRESSES', 'measure_type': 'BODY_MEASURE', 'main_attribute_id': 'SIZE',
                'attributes': [{'id': 'GENDER', 'name': 'Género', 'values': [{'id': '339665', 'name': 'Mujer'}]}],
                'rows': [fila(1, 'S', 'S', 94, 88), fila(2, 'L', 'L', 102, 94)]}
        creada = {}

        def ml(path, data=None, method=None):
            if path == '/items/MLC555':
                return {'attributes': [{'id': 'SIZE_GRID_ID', 'value_name': '111'}]}
            if path == '/catalog/charts/111':
                return guia
            if path == '/catalog/charts':
                creada.update(data); return {'id': '222'}
            return {}
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/guia/{pid}?categoria=MLC1&base=MLC555').get_data(as_text=True)
            self.assertIn('Contorno del pecho', html); self.assertIn('name="c_1_CHEST_CIRCUMFERENCE_FROM" value="102"', html)
            self.post(f'mercado-libre/guia/{pid}', categoria='MLC1', base='MLC555', nombre='Guía vestido nuevo',
                      c_0_SIZE='L', c_0_FILTRABLE_SIZE='L', c_0_CHEST_CIRCUMFERENCE_FROM='100', c_0_WAIST_CIRCUMFERENCE_FROM='90')
        self.assertEqual((creada['domain_id'], creada['measure_type']), ('DRESSES', 'BODY_MEASURE'))
        self.assertEqual(creada['attributes'], [{'id': 'GENDER', 'values': [{'id': '339665', 'name': 'Mujer'}]}])
        self.assertEqual(creada['rows'], [{'attributes': [
            {'id': 'SIZE', 'values': [{'name': 'L'}]}, {'id': 'FILTRABLE_SIZE', 'values': [{'id': '92', 'name': 'L'}]},
            {'id': 'CHEST_CIRCUMFERENCE_FROM', 'values': [{'name': '100 cm'}]}, {'id': 'WAIST_CIRCUMFERENCE_FROM', 'values': [{'name': '90 cm'}]}]}])


    def test_si_ml_pide_guia_al_publicar_aparece_la_seccion(self):
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        publicar_ml._CACHE.clear()
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0006', '', stock=1, talla='S')
        from PIL import Image
        fotos = Path(self.temp.name) / 'inventario_fotos'; fotos.mkdir(exist_ok=True)
        Image.new('RGB', (600, 600), 'red').save(fotos / 'x.jpg')
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE productos SET foto='fotos/x.jpg' WHERE id=?", (pid,))

        def ml(path, data=None, method=None):
            if path.endswith('/attributes'):
                return [{'id': 'BRAND', 'name': 'Marca', 'tags': {'required': True}}]  # no dice nada de guía
            if path.startswith('/categories/'):
                return {'path_from_root': [{'name': 'Vestidos'}]}
            if path == '/items/validate':
                raise publicar_ml.PublicarError('Attribute [SIZE_GRID_ID] is missing')
            return {}
        datos = dict(categoria='MLC9', titulo='Vestido Fiesta Mujer Azul', precio='9990', cantidad='1', tipo='gold_special',
                     alto_cm='5', ancho_cm='30', largo_cm='40', peso_g='300', attr_BRAND='Genérica')
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml), \
             patch('tienda.propio.publicar_ml.upload_photo', return_value='F'), \
             patch('tienda.propio.publicar_ml._token', return_value='t'):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC9').get_data(as_text=True)
            self.assertNotIn('<h3>Guía de talles *</h3>', html); self.assertIn('+ Agregar guía de talles', html)
            self.post(f'mercado-libre/publicar/{pid}', accion='validar', **datos)
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC9').get_data(as_text=True)
        self.assertIn('<h3>Guía de talles *</h3>', html)
        self.assertIn('necesita guía de talles', html)


    def test_lista_de_mis_guias_de_ml_al_publicar(self):
        from unittest.mock import patch
        from tienda.propio import publicar_ml
        publicar_ml._CACHE.clear()
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0007', '', stock=1, talla='S')
        busqueda = {}

        def ml(path, data=None, method=None):
            if path.endswith('/attributes'):
                return [{'id': 'GENDER', 'name': 'Género', 'tags': {'required': True}, 'values': [{'id': '339665', 'name': 'Mujer'}]},
                        {'id': 'SIZE_GRID_ID', 'name': 'Guía', 'tags': {}}]
            if path.startswith('/categories/'):
                return {'path_from_root': [{'name': 'Vestidos'}]}
            if 'domain_discovery' in path:
                return [{'category_id': 'MLC1', 'domain_id': 'MLC-DRESSES'}]
            if path.startswith('/catalog/charts/search'):
                busqueda.update(data)
                return {'charts': [{'id': '10', 'names': {'MLC': 'Estándar ML'}, 'type': 'STANDARD'},
                                   {'id': '664737', 'names': {'MLC': 'talla'}, 'type': 'SPECIFIC'}]}
            if path == '/catalog/charts/664737':
                return {'main_attribute_id': 'SIZE', 'rows': [{'id': '664737:3', 'attributes': [{'id': 'SIZE', 'values': [{'name': 'S'}]}]}]}
            return {}
        with patch('tienda.propio.publicar_ml._ml', side_effect=ml):
            self.post(f'mercado-libre/publicar/{pid}', accion='guia', categoria='MLC1', titulo='Vestido fiesta', attr_GENDER='Mujer')
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC1').get_data(as_text=True)
            self.assertIn('talla (N° 664737)', html)
            self.assertLess(html.index('talla (N° 664737)'), html.index('Estándar ML'))       # la tuya primero
            self.assertEqual((busqueda['domain_id'], busqueda['seller_id']), ('DRESSES', 123))
            self.post(f'mercado-libre/publicar/{pid}', accion='guia', categoria='MLC1', titulo='Vestido fiesta', attr_GENDER='Mujer', guia='664737')
            html = self.client.get(f'/admin/stock-propio/mercado-libre/publicar/{pid}?categoria=MLC1').get_data(as_text=True)
        self.assertIn('<option value="664737:3" selected>S</option>', html)


    def test_crear_guia_usa_columnas_de_una_guia_tuya_si_ml_no_las_informa(self):
        from unittest.mock import patch
        self.admin(); self.preparar_ml()
        pid = self.producto('VE0008', '', stock=1, talla='M')
        guia = {'id': '664737', 'domain_id': 'DRESSES', 'measure_type': 'BODY_MEASURE', 'main_attribute_id': 'SIZE',
                'names': {'MLC': 'talla'}, 'attributes': [{'id': 'GENDER', 'values': [{'id': '339665', 'name': 'Mujer'}]}],
                'rows': [{'id': '664737:1', 'attributes': [
                    {'id': 'SIZE', 'name': 'Talla de la etiqueta', 'values': [{'name': 'S'}]},
                    {'id': 'FILTRABLE_SIZE', 'name': 'Equivalencias', 'values': [{'id': '1', 'name': 'S'}]},
                    {'id': 'CHEST_CIRCUMFERENCE_FROM', 'name': 'Contorno del pecho', 'values': [{'name': '94 cm'}]},
                    {'id': 'HEIGHT_FROM', 'name': 'Altura de la persona', 'values': [{'name': '159 cm'}]}]}]}
        creada = {}

        def ml(path, data=None, method=None):
            if 'domain_discovery' in path:
                return [{'category_id': 'MLC1', 'domain_id': 'MLC-DRESSES'}]
            if '/technical_specs' in path:
                return {'nada': 1}                                   # ML no informa columnas
            if path.startswith('/catalog/charts/search'):
                return {'charts': [{'id': '664737', 'names': {'MLC': 'talla'}, 'type': 'SPECIFIC'}]}
            if path == '/catalog/charts/664737':
                return guia
            if path == '/catalog/charts':
                creada.update(data); return {'id': '777'}
            return {}
        with patch('tienda.propio.web.mercadolibre._genero', return_value=(('339665', 'Mujer'), [])), \
             patch('tienda.propio.publicar_ml._ml', side_effect=ml):
            html = self.client.get(f'/admin/stock-propio/mercado-libre/guia/{pid}?categoria=MLC1&q=Vestido&genero=339665&tipo=BODY_MEASURE').get_data(as_text=True)
            self.assertIn('Columnas copiadas de tu guía «talla»', html)
            self.assertIn('Contorno del pecho', html); self.assertIn('Altura de la persona', html)
            self.assertIn('name="c_0_SIZE" value="M"', html); self.assertNotIn('value="94"', html)  # medidas vacías: son de otro modelo
            self.post(f'mercado-libre/guia/{pid}', categoria='MLC1', q='Vestido', genero='339665', tipo='BODY_MEASURE', nombre='Guía vestido rojo',
                      c_0_SIZE='M', c_0_FILTRABLE_SIZE='M', c_0_CHEST_CIRCUMFERENCE_FROM='98', c_0_HEIGHT_FROM='160')
        self.assertEqual(creada['rows'][0]['attributes'], [
            {'id': 'SIZE', 'values': [{'name': 'M'}]}, {'id': 'FILTRABLE_SIZE', 'values': [{'name': 'M'}]},
            {'id': 'CHEST_CIRCUMFERENCE_FROM', 'values': [{'name': '98 cm'}]}, {'id': 'HEIGHT_FROM', 'values': [{'name': '160 cm'}]}])


if __name__ == '__main__':
    unittest.main()
