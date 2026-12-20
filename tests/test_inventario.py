import io
import zipfile
from xml.etree import ElementTree as ET
import sqlite3
import unittest
from unittest.mock import patch
import test_mercadolibre as original

class InventoryTest(unittest.TestCase):
    setUp=original.MeliTest.setUp
    tearDown=original.MeliTest.tearDown
    login=original.MeliTest.login
    token=original.MeliTest.token
    setup_meli=original.MeliTest.setup_meli
    item=original.MeliTest.item
    fake_api=original.MeliTest.fake_api
    def test_inventory_api_and_update(self):
        self.setup_meli()
        self.app.config['INVENTARIO_API_KEY']='x'*40
        headers={'Authorization':'Bearer '+'x'*40}
        with patch('tienda.mercadolibre.api_request',side_effect=self.fake_api):
            self.ml['import_item']('MLC123456789')
        url='/api/inventario/stock'
        self.assertEqual(self.client.get(url).status_code,401)
        self.assertEqual(self.client.get('/admin/inventario').status_code,302)
        self.login()
        self.assertIn('MLC123456789',self.client.get('/admin/inventario').get_data(as_text=True))
        self.assertEqual(self.client.get(url,headers=headers).json['productos'][0]['stock'],4)
        current=[4]
        def api(path,token=None,**kwargs):
            if kwargs.get('method')=='PUT':
                current[0]=kwargs['json_data']['available_quantity']
            return self.item(available_quantity=current[0])
        with patch('tienda.mercadolibre.api_request',side_effect=api) as mock:
            body={'item_id':'MLC123456789','stock_esperado':3,'stock_nuevo':2}
            self.assertEqual(self.client.post(url,json=body,headers=headers).status_code,409)
            self.assertFalse(any(c.kwargs.get('method')=='PUT' for c in mock.call_args_list))
            body['stock_esperado']=4
            response=self.client.post(url,json=body,headers=headers)
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json['verificado'])
        self.assertEqual(self.client.get(url,headers=headers).json['productos'][0]['stock'],2)
        with sqlite3.connect(self.data/'practica.db') as c:
            self.assertEqual(c.execute('SELECT stock FROM catalogo_productos').fetchone()[0],2)

    def test_inventory_photos_and_excel(self):
        self.setup_meli()
        with patch('tienda.mercadolibre.api_request',side_effect=self.fake_api):
            self.ml['import_item']('MLC123456789')
        self.assertEqual(self.client.get('/admin/inventario/excel').status_code,302)
        self.login()
        html=self.client.get('/admin/inventario?q=MLC123456789').get_data(as_text=True)
        self.assertIn(original.PHOTO,html)
        self.assertIn('Descargar inventario completo en Excel',html)
        response=self.client.get('/admin/inventario/excel')
        self.assertEqual(response.status_code,200)
        self.assertIn('.xlsx',response.headers['Content-Disposition'])
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            sheet=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        self.assertEqual(sheet.find('.//s:c[@r="D5"]/s:v',ns).text,'4')
        self.assertEqual(sheet.find('.//s:c[@r="H5"]/s:is/s:t',ns).text,original.PHOTO)
