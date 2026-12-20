import io
import re
import unittest
from unittest.mock import patch
from PIL import Image
import test_mercadolibre as original
from tienda.editor_ml import fingerprint, read_image
from tienda.mercadolibre import MeliError

ITEM='MLC123456789'
URL='/admin/inventario/'+ITEM+'/editar'
PID='123456-MLC999999_112026'

class EditorTest(unittest.TestCase):
    setUp=original.MeliTest.setUp
    tearDown=original.MeliTest.tearDown
    login=original.MeliTest.login
    token=original.MeliTest.token
    setup_meli=original.MeliTest.setup_meli
    item=original.MeliTest.item

    def prepare(self):
        self.setup_meli()
        self.state=self.item(sold_quantity=0,category_id='MLC1234',pictures=[{'id':PID,'secure_url':original.PHOTO}])
        self.desc='Descripción anterior'; self.writes=[]; self.automation=False
        with patch('tienda.mercadolibre.api_request',side_effect=self.api): self.ml['import_item'](ITEM)
        return self.login()

    def api(self,path,token=None,**kwargs):
        method=kwargs.get('method')
        if method in ('POST','PUT'):
            self.writes.append((path,kwargs['json_data']))
            if '/description' in path: self.desc=kwargs['json_data']['plain_text']
            elif 'pictures' in kwargs['json_data']:
                self.state['pictures']=[{'id':p['id'],'secure_url':original.PHOTO} for p in kwargs['json_data']['pictures']]
            else: self.state.update(kwargs['json_data'])
        if path.startswith('/pricing-automation/'): return {'status':'ACTIVE'} if self.automation else {}
        if path.startswith('/categories/'): return {'settings':{'max_pictures_per_item':10}}
        if '/description' in path: return {'plain_text':self.desc}
        return self.state.copy()

    def form(self,csrf,field,old,**data):
        return dict(csrf_token=csrf,field=field,version=fingerprint('123',ITEM,field,old),confirmar='si',**data)

    def test_edit_price_desc_and_photo(self):
        csrf=self.prepare()
        with patch('tienda.mercadolibre.api_request',side_effect=self.api),patch('tienda.editor_ml.upload_photo',return_value='123456-MLC999998_112026'):
            html=self.client.get(URL).get_data(as_text=True)
            self.assertIn('Guardar precio',html); self.assertIn('Descripción anterior',html)
            self.assertEqual(self.client.post(URL,data=self.form(csrf,'price',9990,price=10990)).status_code,302)
            self.assertEqual(self.state['price'],10990)
            self.assertEqual(self.client.post(URL,data=self.form(csrf,'description',self.desc,description='Nuevo texto')).status_code,302)
            self.assertEqual(self.desc,'Nuevo texto')
            raw=io.BytesIO(); Image.new('RGB',(500,500)).save(raw,'PNG');raw.seek(0)
            self.assertEqual(self.client.post(URL,data=self.form(csrf,'pictures',[PID],pos_0=1,foto=(raw,'foto.png'))).status_code,302)
            self.assertEqual([p['id'] for p in self.state['pictures']],[PID,'123456-MLC999998_112026'])
            self.assertEqual(self.state['available_quantity'],4)
        self.assertEqual(self.writes[0],('/items/'+ITEM,{'price':10990}))
        self.assertEqual(self.writes[1],('/items/'+ITEM+'/description?api_version=2',{'plain_text':'Nuevo texto'}))
        with self.ml['state_db']() as c: self.assertIsNotNone(c.execute('SELECT 1 FROM pendientes WHERE item_id=?',(ITEM,)).fetchone())

    def test_blocks_stale_automated_and_sold(self):
        csrf=self.prepare()
        with patch('tienda.mercadolibre.api_request',side_effect=self.api):
            self.client.post(URL,data=self.form(csrf,'price',8000,price=10990))
            self.automation=True
            self.client.post(URL,data=self.form(csrf,'price',9990,price=10990))
            self.state['sold_quantity']=1
            self.client.post(URL,data=self.form(csrf,'title',self.state['title'],title='Otro'))
            self.client.post(URL,data=self.form(csrf,'pictures',[PID],pos_0=0))
            self.assertEqual(self.writes,[])
            self.assertEqual(self.client.post(URL,data={'field':'price'}).status_code,400)


    def test_pause_activate_and_no_stock(self):
        csrf=self.prepare()
        with patch('tienda.mercadolibre.api_request',side_effect=self.api):
            self.assertEqual(self.client.post(URL,data=self.form(csrf,'status','active',status='paused')).status_code,302)
            self.assertEqual(self.state['status'],'paused')
            self.state['available_quantity']=0
            writes=len(self.writes)
            self.client.post(URL,data=self.form(csrf,'status','paused',status='active'))
            self.assertEqual(len(self.writes),writes)
            self.state['available_quantity']=2
            self.state['sub_status']=['paused_by_seller']
            self.client.post(URL,data=self.form(csrf,'status','paused',status='active'))
            self.assertEqual(self.state['status'],'active')

    def test_paused_filter_and_moderation(self):
        csrf=self.prepare()
        self.state['status']='paused'
        self.state['tags']=['moderation_penalty']
        with patch('tienda.mercadolibre.api_request',side_effect=self.api):
            self.ml['import_item'](ITEM)
            paused=self.client.get('/admin/inventario?status=paused').get_data(as_text=True)
            active=self.client.get('/admin/inventario?status=active').get_data(as_text=True)
            self.assertIn(ITEM,paused)
            self.assertNotIn(ITEM,active)
            self.client.post(URL,data=self.form(csrf,'status','paused',status='active'))
            self.assertEqual(self.writes,[])

if __name__=='__main__': unittest.main()
