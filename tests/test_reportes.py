import io
import sqlite3
import time
import unittest
import zipfile
from xml.etree import ElementTree as ET
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from app import create_app
from tienda.reportes import money,local_day
from tienda.respaldos import make_backup,review_backup,apply_review,read_catalog
import test_catalogo as original

class ReportesTest(unittest.TestCase):
    setUp=original.CatalogTest.setUp
    tearDown=original.CatalogTest.tearDown
    token=original.CatalogTest.token
    login=original.CatalogTest.login
    values=original.CatalogTest.values

    def setup_sales(self):
        self.ml=self.app.extensions['mercadolibre']; self.r=self.app.extensions['reportes']
        self.app.config.update(ML_CLIENT_ID='12345',ML_CLIENT_SECRET='test',ML_REDIRECT_URI='https://example.com/mercadolibre/callback')
        for k,v in {'seller':'123','access':'test','refresh':'test-r','expires':time.time()+3600}.items(): self.ml['put'](k,v)

    def order(self,**changes):
        o={'id':1001,'seller':{'id':123},'date_created':'2026-11-01T15:00:00Z','date_closed':'2026-11-01T15:01:00Z','status':'paid','currency_id':'CLP','total_amount':19980,'shipping':{'id':700},'order_items':[{'item':{'id':'MLC123456789','title':'Chal','variation_id':99},'quantity':2,'unit_price':9990,'sale_fee':1000.75}]}
        o.update(changes);return o

    def import_one(self,order=None):
        with patch('tienda.reportes.api_request',return_value=order or self.order()): self.r['import_order'](str((order or self.order())['id']))

    def result(self): return self.r['report']('2026-11-01','2026-11-30')

    def shipping(self):
        with patch('tienda.reportes.api_request',side_effect=[{'id':700,'sender_id':123,'logistic_type':'drop_off'},{'gross_amount':7000,'senders':[{'user_id':123,'cost':2500}],'receiver':{'cost':4500}}]): self.r['import_shipping']('700')

    def test_money_and_chilean_date(self):
        self.assertEqual(money('1000.755'),100076)
        self.assertEqual(local_day('2026-11-01T01:00:00Z'),'2026-10-31')
        for bad in ('NaN','Infinity','-1','1.000.000'):
            with self.assertRaises(ValueError):money(bad)

    def test_general_cost_updates_missing_variant_sales_and_dashboard_and_excel(self):
        self.setup_sales();self.import_one();self.shipping();token=self.login()
        response=self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|','costo':'1500','aplicar':'si','desde':'2026-11-01','hasta':'2026-11-30'})
        self.assertEqual(response.status_code,302)
        r=self.result();self.assertEqual(r['costs'],300000);self.assertEqual(r['missing_cost'],0)
        self.assertEqual(r['profit'],1998000-200150-250000-300000)
        html=self.client.get(response.location).get_data(as_text=True)
        self.assertIn('Se actualizaron 1 líneas',html);self.assertIn('value="1500"',html)
        self.assertIn('desde=2026-11-01',html)
        with zipfile.ZipFile(io.BytesIO(self.client.get('/admin/reportes/excel?desde=2026-11-01&hasta=2026-11-30').data)) as z:
            ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            cells={c.attrib['r']:c for c in ET.fromstring(z.read('xl/worksheets/sheet2.xml')).findall('.//s:c',ns)}
            self.assertEqual(cells['I7'].find('s:v',ns).text,'3000')

    def test_general_cost_future_fallback_and_specific_variant_priority(self):
        self.setup_sales();self.import_one();token=self.login()
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|','costo':'500','aplicar':'no'})
        with sqlite3.connect(self.data/'practica.db') as c:
            self.assertIsNone(c.execute("SELECT costo FROM negocio_lineas WHERE venta_id='1001'").fetchone()[0])
        self.import_one();self.assertEqual(self.result()['missing_cost'],2)
        self.import_one(self.order(id=1004))
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'900','aplicar':'no'})
        self.import_one(self.order(id=1002))
        changed=self.order(id=1003);changed['order_items'][0]['item']['variation_id']=88
        self.import_one(changed)
        with sqlite3.connect(self.data/'practica.db') as c:
            self.assertEqual(dict(c.execute('SELECT venta_id,costo FROM negocio_lineas')),{'1001':None,'1004':50000,'1002':90000,'1003':50000})

    def test_correction_recalculates_only_selected_period_variant_and_seller(self):
        self.setup_sales();self.import_one();self.import_one(self.order(id=1002,date_closed='2026-12-01T15:00:00Z'));token=self.login()
        with sqlite3.connect(self.data/'practica.db') as c:
            c.execute('UPDATE negocio_lineas SET costo=0')
            c.execute("INSERT INTO negocio_ventas VALUES ('9000','999','2026-11-01','paid','CLP',1000,100,'','now')")
            c.execute("INSERT INTO negocio_lineas VALUES ('9000',0,'MLC123456789','99','Otra cuenta',1,1000,0)")
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'1200','aplicar':'si'})
        self.assertEqual(self.result()['costs'],0)
        response=self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'1500','aplicar':'periodo','desde':'2026-11-01','hasta':'2026-11-30'})
        self.assertEqual(response.status_code,302)
        with sqlite3.connect(self.data/'practica.db') as c:
            self.assertEqual(dict(c.execute('SELECT venta_id,costo FROM negocio_lineas')),{'1001':150000,'1002':0,'9000':0})
        self.import_one();self.assertEqual(self.result()['costs'],300000)
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'9000','aplicar':'periodo','desde':'2026-12-01','hasta':'2026-11-01'})
        self.assertEqual(self.result()['costs'],300000)

    def test_excel_download_preserves_ids_numbers_formula_and_seller_period(self):
        self.setup_sales();token=self.login()
        self.import_one(self.order(id=2000016109792123,shipping={'id':48553923514}))
        self.import_one(self.order(id=1002,date_closed='2026-12-01T15:00:00Z'))
        with sqlite3.connect(self.data/'practica.db') as c:
            c.execute("INSERT INTO negocio_ventas VALUES ('9999','999','2026-11-01','paid','CLP',10000,1000,'','now')")
            c.execute('UPDATE negocio_lineas SET costo=100000 WHERE venta_id=?',('2000016109792123',))
            c.execute("INSERT OR REPLACE INTO negocio_envios VALUES ('123','48553923514',250000,'now')")
            c.execute("INSERT INTO negocio_envio_detalle VALUES ('123','48553923514','mercado_envios',450000,700000,NULL,NULL,'now')")
        url='/admin/reportes/excel?desde=2026-11-01&hasta=2026-11-30'
        response=self.client.get(url)
        self.assertEqual(response.status_code,200);self.assertIn('.xlsx',response.headers['Content-Disposition'])
        self.assertIn('no-store',response.headers['Cache-Control'])
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            self.assertIsNone(z.testzip())
            ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            cells={c.attrib['r']:c for c in ET.fromstring(z.read('xl/worksheets/sheet2.xml')).findall('.//s:c',ns)}
            self.assertEqual(cells['A7'].attrib['t'],'inlineStr')
            self.assertEqual(cells['A7'].find('s:is/s:t',ns).text,'2000016109792123')
            self.assertEqual(cells['B7'].find('s:is/s:t',ns).text,'48553923514')
            self.assertNotIn('A8',cells)
            self.assertEqual(cells['F7'].find('s:v',ns).text,'19980')
            self.assertEqual(cells['J7'].find('s:v',ns).text,'13478.5')
            self.assertIn('F7-G7-H7-I7',cells['J7'].find('s:f',ns).text)
            self.assertEqual(cells['C7'].attrib['s'],'4')
            summary={c.attrib['r']:c for c in ET.fromstring(z.read('xl/worksheets/sheet1.xml')).findall('.//s:c',ns)}
            self.assertEqual(summary['B11'].find('s:v',ns).text,'13478.5')
        self.assertEqual(self.app.test_client().get(url).status_code,302)
        self.assertEqual(self.client.get('/admin/reportes/excel?desde=bad').status_code,400)

    def test_excel_pending_is_blank_not_free_and_product_text_is_not_formula(self):
        self.setup_sales();self.login()
        order=self.order();order['order_items'][0]['item']['title']='=HYPERLINK("https://example.test")\x00'
        self.import_one(order)
        response=self.client.get('/admin/reportes/excel?desde=2026-11-01&hasta=2026-11-30')
        ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            cells={c.attrib['r']:c for c in ET.fromstring(z.read('xl/worksheets/sheet2.xml')).findall('.//s:c',ns)}
            self.assertEqual(cells['E7'].attrib['t'],'inlineStr');self.assertIsNone(cells['E7'].find('s:f',ns))
            self.assertIsNone(cells['H7'].find('s:v',ns));self.assertIsNone(cells['I7'].find('s:v',ns))
            self.assertEqual(cells['J7'].find('s:v',ns).text,'Pendiente')
            self.assertIn('Costo mercadería',cells['K7'].find('s:is/s:t',ns).text)
        empty=self.client.get('/admin/reportes/excel?desde=2025-01-01&hasta=2025-01-31')
        self.assertEqual(empty.status_code,200)
        with zipfile.ZipFile(io.BytesIO(empty.data)) as z:ET.fromstring(z.read('xl/worksheets/sheet2.xml'))

    def test_excel_includes_more_than_200_orders(self):
        self.setup_sales();self.login();self.import_one()
        with sqlite3.connect(self.data/'practica.db') as c:
            c.executemany('INSERT INTO negocio_ventas VALUES (?,?,?,?,?,?,?,?,?)',[(str(1002+i),'123','2026-11-01','paid','CLP',10000,1000,'','now') for i in range(205)])
        response=self.client.get('/admin/reportes/excel?desde=2026-11-01&hasta=2026-11-30')
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            rows=ET.fromstring(z.read('xl/worksheets/sheet2.xml')).findall('s:sheetData/s:row',ns)
            self.assertEqual(sum(int(r.attrib['r'])>=7 for r in rows),206)

    def test_new_shipping_format_reads_origin_and_keeps_decimal_charge(self):
        self.setup_sales();self.import_one()
        with patch('tienda.reportes.api_request',side_effect=[{'id':700,'origin':{'sender_id':123},'logistic':{'type':'drop_off'}},
            {'senders':[{'user_id':999,'cost':9000},{'user_id':123,'cost':'1039.50'}],'receiver':{'cost':4900}}]):
            self.r['import_shipping']('700')
        self.assertEqual(self.result()['shipping'],103950)
        for shipment in ({'id':700,'origin':{'sender_id':999}}, {'id':700,'sender_id':123,'origin':{'sender_id':999}}):
            with patch('tienda.reportes.api_request',return_value=shipment):
                with self.assertRaises(ValueError):self.r['import_shipping']('700')
        self.assertEqual(self.result()['shipping'],103950)

    def test_five_card_profit_matches_sale_less_fees_dispatch_and_cost(self):
        self.setup_sales();self.import_one();token=self.login()
        self.assertIsNone(self.result()['profit'])
        self.shipping()
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'1000','aplicar':'si'})
        expected=1998000-200150-250000-200000
        r=self.result();self.assertEqual(r['profit'],expected)
        self.assertEqual(r['sale_details'][0]['ganancia_venta'],expected)
        self.client.post('/admin/gastos',data={'csrf_token':token,'fecha':'2026-11-01','categoria':'Otros','descripcion':'Servidor','monto':'500'})
        r=self.result();self.assertEqual(r['profit'],expected);self.assertEqual(r['result'],expected-50000)
        html=self.client.get('/admin/reportes?desde=2026-11-01&hasta=2026-11-30').get_data(as_text=True)
        for label in ('Venta total','Comisión Mercado Libre','Cargo por despacho','Costo de mercadería','Ganancia de las ventas'):
            self.assertIn(label,html)

    def test_shipping_retry_is_private_scoped_and_does_not_call_api_in_request(self):
        self.setup_sales();self.import_one();token=self.login()
        with sqlite3.connect(self.data/'practica.db') as c:
            c.execute("INSERT INTO negocio_ventas VALUES ('2002','999','2026-11-01','paid','CLP',10000,1000,'999','now')")
        with self.ml['state_db']() as c:
            c.execute("UPDATE reportes_pendientes SET error='El envío no pertenece al vendedor conectado.',proximo=9999999999")
        self.assertEqual(self.client.post('/admin/reportes/envios/actualizar').status_code,400)
        with patch('tienda.reportes.api_request') as api:
            response=self.client.post('/admin/reportes/envios/actualizar',data={'csrf_token':token,'desde':'2026-11-01','hasta':'2026-11-30'})
            self.assertEqual(response.status_code,302);api.assert_not_called()
        with self.ml['state_db']() as c:
            jobs=c.execute("SELECT * FROM reportes_pendientes WHERE tipo='envio'").fetchall()
            self.assertEqual([r['recurso'] for r in jobs],['700']);self.assertEqual(jobs[0]['error'],'');self.assertEqual(jobs[0]['proximo'],0)
        self.assertEqual(self.app.test_client().get('/admin/reportes/venta/1001').status_code,302)

    def test_flex_simple_profit_excludes_bonuses_and_requires_carrier(self):
        self.prepare_flex()
        r=self.result();self.assertIsNotNone(r['profit']);self.assertIsNone(r['result'])
        self.billing_page([self.flex_movement()]);self.billing_page([],doc='CREDIT_NOTE')
        after=self.result();self.assertEqual(after['profit'],r['profit'])
        self.assertEqual(after['result'],after['profit']+300000)

    def test_unknown_cost_not_zero_idempotence_and_historic_cost(self):
        self.setup_sales();self.import_one();self.import_one()
        r=self.result();self.assertEqual(len(r['sales']),1);self.assertEqual(r['units'],2);self.assertEqual(r['fees'],200150);self.assertIsNone(r['result']);self.assertEqual(r['missing_cost'],2)
        token=self.login()
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'1000','aplicar':'si'})
        self.shipping()
        self.client.post('/admin/gastos',data={'csrf_token':token,'fecha':'2026-11-01','categoria':'Embalaje','descripcion':'Bolsa','monto':'7.50'})
        r=self.result();self.assertEqual(r['result'],1347100)
        self.client.post('/admin/costos',data={'csrf_token':token,'producto':'MLC123456789|99','costo':'2000','aplicar':'si'})
        self.import_one();self.assertEqual(self.result()['costs'],200000)
        self.assertIsNotNone(create_app(self.config).extensions['reportes']['report']('2026-11-01','2026-11-30')['result'])

    def test_cancelled_order_and_shared_shipping_once(self):
        self.setup_sales();self.import_one();self.import_one(self.order(id=1002));self.shipping()
        self.assertEqual(self.result()['shipping'],250000)
        self.assertEqual(self.result()['gross'],3996000)
        self.import_one(self.order(status='cancelled'))
        self.assertEqual(self.result()['gross'],1998000)
        self.assertEqual(self.result()['units'],2)
        self.assertEqual(len(self.result()['sales']),2)

    def test_shared_shipping_across_periods_is_not_duplicated(self):
        self.setup_sales();self.import_one();self.import_one(self.order(id=1002,date_created='2026-12-01T15:00:00Z',date_closed='2026-12-01T15:01:00Z'));self.shipping()
        november=self.r['report']('2026-11-01','2026-11-30')['shipping']
        december=self.r['report']('2026-12-01','2026-12-31')['shipping']
        self.assertEqual(november,125000);self.assertEqual(december,125000)
        self.assertEqual(november+december,self.r['report']('2026-11-01','2026-12-31')['shipping'])

    def test_wrong_seller_currency_and_missing_shipping(self):
        self.setup_sales()
        with self.assertRaises(ValueError):self.import_one(self.order(seller={'id':999}))
        with self.assertRaises(ValueError):self.import_one(self.order(currency_id='USD'))
        self.import_one()
        with patch('tienda.reportes.api_request',return_value={'senders':[{'user_id':999,'cost':0}]}):
            with self.assertRaises(ValueError):self.r['import_shipping']('700')
        self.assertEqual(self.result()['missing_ship'],1)
        self.ml['put']('seller','999');self.assertEqual(self.result()['gross'],0)

    def test_paging_date_windows_and_retry(self):
        self.setup_sales();self.r['start_scan']('2026-11-01','2026-11-02')
        calls=[]
        def search(path,*args,**kwargs):
            calls.append(parse_qs(urlsplit(path).query))
            return {'results':[{'id':1001}],'paging':{'total':1}}
        with patch('tienda.reportes.api_request',side_effect=search):self.r['tick']()
        self.assertEqual(self.ml['get']('ventas_dia'),'2026-11-02')
        self.assertIn('order.date_created.from',calls[0])
        with patch('tienda.reportes.api_request',side_effect=ValueError('Falta permiso')):self.r['tick']()
        with self.ml['state_db']() as c:
            r=c.execute("SELECT * FROM reportes_pendientes WHERE clave='venta:1001'").fetchone()
            self.assertEqual(r['intentos'],1);self.assertEqual(r['error'],'Falta permiso')
        with patch('tienda.reportes.api_request',return_value={'results':[],'paging':{'total':0}}):self.r['tick']()
        self.assertEqual(self.ml['get']('ventas_scan'),'0')

    def test_sales_notifications_validation_and_disconnect(self):
        self.setup_sales(); token=self.login()
        base={'application_id':12345,'user_id':123,'topic':'orders_v2','resource':'/orders/1001'}
        with patch('tienda.reportes.api_request') as api:
            self.assertEqual(self.client.post('/mercadolibre/notificaciones',json=base).status_code,200);api.assert_not_called()
        for key,value,code in [('user_id',999,403),('application_id',99,403),('resource','https://evil.com/orders/1',400)]:
            self.assertEqual(self.client.post('/mercadolibre/notificaciones',json={**base,key:value}).status_code,code)
        self.client.post('/admin/mercadolibre/desconectar',data={'csrf_token':token,'confirmar':'si'})
        with self.ml['state_db']() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM reportes_pendientes').fetchone()[0],0)

    def test_private_pages_csrf_csv_and_expense_validation(self):
        self.setup_sales()
        for path in ('/admin/reportes','/admin/costos','/admin/gastos','/admin/reportes/descargar/ventas'):
            self.assertEqual(self.client.get(path).status_code,302)
        self.assertEqual(self.client.post('/admin/gastos',data={}).status_code,400)
        token=self.login();self.import_one()
        for path in ('/admin/reportes?desde=2026-11-01&hasta=2026-11-30','/admin/costos','/admin/gastos'):
            response=self.client.get(path);self.assertEqual(response.status_code,200);self.assertIn('no-store',response.headers['Cache-Control'])
        self.client.post('/admin/gastos',data={'csrf_token':token,'fecha':'2026-11-02','categoria':'Otros','descripcion':'=HYPERLINK("evil")','monto':'15.25'})
        response=self.client.get('/admin/reportes/descargar/gastos?desde=2026-11-01&hasta=2026-11-30')
        self.assertIn("'=HYPERLINK",response.get_data(as_text=True));self.assertIn('attachment',response.headers['Content-Disposition'])
        for kind in ('ventas','productos','resumen'):
            self.assertEqual(self.client.get('/admin/reportes/descargar/'+kind+'?desde=2026-11-01&hasta=2026-11-30').status_code,200)
        self.assertEqual(self.client.get('/admin/reportes?desde=bad').status_code,400)
        self.client.post('/admin/gastos',data={'csrf_token':token,'fecha':'2026-11-02','categoria':'Otros','descripcion':'No guardar','monto':'-1'})
        self.assertEqual(self.result()['expense'],1525)

    def test_catalog_metrics_outbound_and_admin_exclusion(self):
        token=self.login()
        self.client.post('/admin/producto/nuevo',data=self.values(token,enlace_ml='https://www.mercadolibre.cl/test'))
        self.client.get('/catalogo/producto/1');self.client.get('/ir/1/ml')
        self.client.post('/admin/salir',data={'csrf_token':token})
        self.client.get('/catalogo/producto/1',headers={'User-Agent':'Cliente real'})
        self.client.get('/catalogo/producto/1',headers={'User-Agent':'Cliente real'})
        response=self.client.get('/ir/1/ml',headers={'User-Agent':'Cliente real'})
        self.assertEqual(response.location,'https://www.mercadolibre.cl/test')
        self.client.get('/catalogo?q=Chal',headers={'User-Agent':'Cliente real'})
        self.client.get('/catalogo?q=NoBot',headers={'User-Agent':'Googlebot'})
        with sqlite3.connect(self.data/'practica.db') as c:
            metrics=dict(c.execute('SELECT tipo,SUM(cantidad) FROM catalogo_metricas GROUP BY tipo'))
        self.assertEqual(metrics,{'busqueda':1,'ml':1,'visita':1})
        self.assertEqual(self.client.get('/ir/999/ml').status_code,404)

    def prepare_flex(self):
        self.setup_sales();self.import_one()
        with patch('tienda.reportes.api_request',side_effect=[{'id':700,'sender_id':123,'logistic_type':'self_service'}, {'gross_amount':5000,'receiver':{'cost':3000,'discounts':[]},'senders':[{'user_id':123,'cost':0}]}]):
            self.r['import_shipping']('700')
        with sqlite3.connect(self.data/'practica.db') as c:
            c.execute('UPDATE negocio_lineas SET costo=100000')
            c.execute("UPDATE negocio_envio_detalle SET repartidor=350000 WHERE id='700'")

    def flex_movement(self,typ='BONUS',amount=3000,did=1):
        return {'charge_info':{'detail_id':did,'detail_type':typ,'detail_amount':amount,'legal_document_status':'PROCESSED','transaction_detail':'Movimiento Flex'},'shipping_info':{'shipping_id':700}}

    def billing_page(self,rows,doc='BILL'):
        with patch('tienda.reportes.api_request',return_value={'results':rows,'total':len(rows),'errors':[]}):
            self.r['import_billing']('2026-11-01|'+doc+'|0')

    def test_flex_separates_buyer_bonus_and_real_carrier(self):
        self.prepare_flex()
        self.assertIsNone(self.result()['result']);self.assertEqual(self.result()['missing_flex'],1)
        # El dinero del comprador no se transforma por inferencia en un abono Flex.
        self.billing_page([self.flex_movement()])
        self.assertIsNone(self.result()['result']) # falta revisar notas de crédito
        self.billing_page([],doc='CREDIT_NOTE')
        r=self.result();self.assertEqual(r['flex_credit'],300000);self.assertEqual(r['carrier'],350000)
        self.assertEqual(r['regular_shipping'],0)
        self.assertEqual(r['result'],1998000-200150-200000+300000-350000)
        self.billing_page([self.flex_movement()]) # idempotente
        self.assertEqual(self.result()['flex_credit'],300000)
        self.billing_page([self.flex_movement('CHARGE',500,2)],doc='CREDIT_NOTE')
        self.assertEqual(self.result()['flex_credit'],250000)
        token=self.login()
        html=self.client.get('/admin/reportes/venta/1001').get_data(as_text=True)
        self.assertIn('Tu venta, explicada',html);self.assertIn('Flex',html);self.assertIn('$3.000,00',html)
        self.client.post('/admin/reportes/flex/700/repartidor',data={'csrf_token':token,'venta':'1001','costo':'4000'})
        self.assertEqual(self.result()['carrier'],400000)
        self.assertEqual(self.client.post('/admin/reportes/flex/700/repartidor',data={'csrf_token':token,'venta':'1001','costo':'-1'}).status_code,400)
        self.ml['put']('seller','999');self.assertEqual(self.client.get('/admin/reportes/venta/1001').status_code,404)

    def test_regular_shipping_receipt_and_percent(self):
        self.setup_sales();self.import_one();self.shipping();self.login()
        r=self.result();v=r['sale_details'][0]
        self.assertEqual(v['envio_cliente'],450000);self.assertEqual(v['envio_vendedor'],250000)
        self.assertEqual(v['neto_estimado'],1998000-200150-250000)
        self.assertAlmostEqual(float(v['comision_pct']),10.0175175,places=5)
        html=self.client.get('/admin/reportes/venta/1001').get_data(as_text=True)
        self.assertIn('Red de Mercado Envíos',html);self.assertIn('10.02%',html)
        self.assertEqual(self.client.get('/admin/reportes/venta/xyz').status_code,404)

    def test_flex_billing_permission_retry_and_pagination(self):
        self.prepare_flex();token=self.login()
        response=self.client.post('/admin/reportes/flex/facturacion',data={'csrf_token':token,'mes':'2026-11'})
        self.assertEqual(response.status_code,302)
        with self.ml['state_db']() as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM reportes_pendientes WHERE tipo='facturacion'").fetchone()[0],2)
        from tienda.mercadolibre import MeliError
        with patch('tienda.reportes.api_request',side_effect=MeliError('Sin permiso de facturación',403)):self.r['tick']()
        with self.ml['state_db']() as c:self.assertIn('Sin permiso',c.execute("SELECT error FROM reportes_pendientes WHERE error!='' LIMIT 1").fetchone()[0])
        rows=[self.flex_movement(did=n) for n in range(1,151)]
        with patch('tienda.reportes.api_request',return_value={'results':rows,'total':200,'last_id':150,'errors':[]}):self.r['import_billing']('2026-11-01|BILL|0')
        with self.ml['state_db']() as c:self.assertIsNotNone(c.execute("SELECT 1 FROM reportes_pendientes WHERE recurso='2026-11-01|BILL|150'").fetchone())
        self.assertIsNone(self.result()['result'])

    def test_flex_backup_roundtrip_includes_detail(self):
        self.prepare_flex();self.billing_page([self.flex_movement()]);self.billing_page([],doc='CREDIT_NOTE')
        backup=self.data/'flex.zip';make_backup(self.data/'practica.db',self.data/'uploads',backup)
        with backup.open('rb') as stream:token,summary=review_backup(stream,self.data)
        with sqlite3.connect(self.data/'practica.db') as c:
            c.execute('DELETE FROM negocio_flex_cargos');c.execute('UPDATE negocio_envio_detalle SET repartidor=NULL')
        apply_review(self.data/'practica.db',self.data,token)
        self.assertEqual(self.result()['flex_credit'],300000);self.assertEqual(self.result()['carrier'],350000)

    def test_backup_restore_finances_without_tokens_and_legacy_preserves(self):
        self.setup_sales();self.import_one();self.shipping()
        token=self.login()
        self.client.post('/admin/gastos',data={'csrf_token':token,'fecha':'2026-11-01','categoria':'Otros','descripcion':'Gasto original','monto':'10'})
        backup=self.data/'copy.zip';make_backup(self.data/'practica.db',self.data/'uploads',backup)
        with backup.open('rb') as stream:t,summary=review_backup(stream,self.data)
        self.assertTrue(summary['incluye_reportes']);self.assertEqual(summary['ventas'],1)
        with sqlite3.connect(self.data/'practica.db') as c:c.execute('DELETE FROM negocio_gastos')
        apply_review(self.data/'practica.db',self.data,t)
        self.assertEqual(self.result()['expense'],1000);self.assertEqual(self.ml['get']('refresh'),'test-r')
        with sqlite3.connect(self.data/'practica.db') as c:
            before=c.execute('SELECT COUNT(*) FROM negocio_lineas').fetchone()[0]
            c.execute('PRAGMA foreign_keys=OFF')
            for table in ('negocio_lineas','negocio_ventas','negocio_envios','negocio_costos','negocio_gastos','catalogo_metricas'):
                c.execute('DROP TABLE '+table)
        legacy=self.data/'legacy.zip';make_backup(self.data/'practica.db',self.data/'uploads',legacy)
        self.app=create_app(self.config);self.r=self.app.extensions['reportes'];self.ml=self.app.extensions['mercadolibre'];self.import_one()
        with legacy.open('rb') as stream:t,summary=review_backup(stream,self.data)
        self.assertFalse(summary['incluye_reportes']);apply_review(self.data/'practica.db',self.data,t)
        self.assertEqual(len(self.result()['sales']),1)
