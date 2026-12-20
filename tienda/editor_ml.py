"""Edición individual de publicaciones existentes; usa OAuth y cola del catálogo."""
import hashlib
import io
import json
import re
import secrets
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from flask import flash, redirect, render_template, request, url_for
from PIL import Image, UnidentifiedImageError
from tienda import mercadolibre as meli
from tienda.respaldos import StorageLock

PHOTO_ID = re.compile(r'[A-Za-z0-9_-]{1,150}')
MAX_PHOTO = 5 * 1024 * 1024


def photo_ids(item):
    ids = [p.get('id') for p in item.get('pictures', [])]
    if any(not isinstance(i, str) or not PHOTO_ID.fullmatch(i) for i in ids) or len(set(ids)) != len(ids):
        raise ValueError('No se pudieron identificar todas las fotos actuales. No se modificaron.')
    return ids


def fingerprint(seller, item, field, value):
    return hashlib.sha256(json.dumps([seller,item,field,value],ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def read_image(file):
    raw=file.stream.read(MAX_PHOTO+1)
    if not raw or len(raw)>MAX_PHOTO:
        raise ValueError('La imagen debe pesar hasta 5 MB.')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            fmt=im.format
            if fmt not in ('JPEG','PNG') or im.width*im.height>24_000_000:
                raise ValueError('Usa JPG o PNG de hasta 24 megapíxeles.')
            im.verify()
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError, SyntaxError):
        raise ValueError('El archivo no contiene una imagen JPG o PNG válida.') from None
    return raw,fmt


def upload_photo(raw, fmt, token):
    boundary=secrets.token_hex(24)
    ext, mime=('jpg','image/jpeg') if fmt=='JPEG' else ('png','image/png')
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="foto.{ext}"\r\nContent-Type: {mime}\r\n\r\n'.encode()+raw+f'\r\n--{boundary}--\r\n'.encode())
    req=Request(meli.API+'/pictures/items/upload',data=body,method='POST',headers={'Authorization':'Bearer '+token,'Content-Type':'multipart/form-data; boundary='+boundary,'Accept':'application/json'})
    try:
        with build_opener(meli.SinRedirecciones()).open(req,timeout=20) as response:
            payload=json.loads(response.read(1024*1024))
        pid=payload.get('id') if isinstance(payload,dict) else None
        if not isinstance(pid,str) or not PHOTO_ID.fullmatch(pid):
            raise meli.MeliError('Mercado Libre no devolvió un ID de foto válido.')
        return pid
    except HTTPError as e:
        raise meli.MeliError('Mercado Libre rechazó la carga de la foto (HTTP '+str(e.code)+').',e.code) from None
    except (URLError,OSError,TimeoutError,ValueError) as e:
        if isinstance(e,meli.MeliError): raise
        raise meli.MeliError('No se pudo cargar la foto. No se modificó la lista de imágenes.') from None


def install_editor(bp, app, ml, data, rows, private):
    def fetch(item_id, token, seller):
        item=meli.api_request('/items/'+item_id,token)
        if item.get('id')!=item_id or str(item.get('seller_id'))!=seller or item.get('site_id')!='MLC':
            raise meli.MeliError('La publicación no corresponde a la cuenta chilena conectada.',403)
        return item

    def description(item_id,token):
        try:
            result=meli.api_request('/items/'+item_id+'/description',token)
            text=result.get('plain_text','')
            if not isinstance(text,str): raise ValueError('Descripción no compatible.')
            return text,True
        except meli.MeliError as e:
            if e.status!=404: raise
            return '',False

    def can_edit(item,field):
        if field=='status':
            return item.get('status') in ('active','paused')
        if item.get('status') not in ('active','paused') or item.get('variations'):
            return False
        if field in ('title','description','pictures') and item.get('catalog_listing'):
            return False
        if field=='title':
            return item.get('sold_quantity')==0 and not item.get('user_product_id')
        return field!='price' or item.get('currency_id')=='CLP'

    def current_value(item,field,item_id,token):
        if field=='description': return description(item_id,token)[0]
        if field=='pictures': return photo_ids(item)
        return item.get(field)

    @bp.get('/admin/inventario/<item_id>/editar')
    @private
    def edit_publication(item_id):
        if not meli.ITEM.fullmatch(item_id):
            return redirect(url_for('inventario.dashboard'))
        try:
            if not rows(item_id): raise ValueError('Publicación no vinculada a la cuenta actual.')
            seller=ml['get']('seller'); token=ml['access_token'](); item=fetch(item_id,token,seller)
            desc,exists=description(item_id,token)
            fields=('price','title','description','pictures','status')
            allowed={f:can_edit(item,f) for f in fields}
            try: ids=photo_ids(item)
            except ValueError: ids=[]; allowed['pictures']=False
            values={'price':item.get('price'),'title':item.get('title'),'description':desc,'pictures':ids,'status':item.get('status')}
            versions={f:fingerprint(seller,item_id,f,v) for f,v in values.items()}
            pictures=[{'id':p.get('id'),'url':meli.photo_url(p.get('secure_url') or p.get('url'))} for p in item.get('pictures',[])]
            return render_template('inventario_editar.html',item=item,desc=desc,allowed=allowed,versions=versions,pictures=pictures)
        except (meli.MeliError,ValueError,sqlite3.Error,OSError,TimeoutError) as e:
            flash(str(e) if isinstance(e,ValueError) else 'No se pudo consultar la publicación.','error')
            return redirect(url_for('inventario.dashboard',q=item_id))

    @bp.post('/admin/inventario/<item_id>/editar')
    @private
    def save_publication(item_id):
        field=request.form.get('field','')
        target=(url_for('inventario.dashboard',q=item_id) if field=='status' and request.form.get('volver')=='inventario' else url_for('inventario.edit_publication',item_id=item_id))
        if not meli.ITEM.fullmatch(item_id) or field not in ('price','title','description','pictures','status'):
            flash('Operación inválida.','error'); return redirect(url_for('inventario.dashboard'))
        if request.form.get('confirmar')!='si':
            flash('Confirma el cambio real en Mercado Libre.','error'); return redirect(target)
        sent=False
        try:
            with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=2):
                if not rows(item_id): raise ValueError('Publicación no vinculada a la cuenta actual.')
                seller=ml['get']('seller'); token=ml['access_token'](); item=fetch(item_id,token,seller)
                if not can_edit(item,field): raise ValueError('Este campo no se puede editar con este módulo para esta publicación.')
                old=current_value(item,field,item_id,token)
                if not secrets.compare_digest(request.form.get('version',''),fingerprint(seller,item_id,field,old)):
                    raise ValueError('El dato cambió desde que abriste la pantalla. Revisa el valor actual antes de guardar.')
                path='/items/'+item_id; method='PUT'
                if field=='status':
                    new=request.form.get('status','')
                    if new not in ('active','paused') or new==old:
                        raise ValueError('Selecciona un cambio válido entre activa y pausada.')
                    if new=='active':
                        stock=item.get('available_quantity')
                        if type(stock) is not int or stock<=0:
                            raise ValueError('No puedes activar sin stock disponible. Verifica el conteo y actualiza las unidades primero.')
                        sub=item.get('sub_status') or []
                        if not isinstance(sub,list) or any(x not in ('paused_by_seller','out_of_stock','without_stock') for x in sub) or 'moderation_penalty' in (item.get('tags') or []):
                            raise ValueError('La publicación tiene restricciones o una moderación pendiente. Revísala en Mercado Libre antes de activar.')
                    payload={'status':new}
                elif field=='price':
                    new=request.form.get('price',type=int)
                    if new is None or not 1<=new<=999999999: raise ValueError('Ingresa un precio entero válido en CLP.')
                    if new!=old:
                        try:
                            auto=meli.api_request('/pricing-automation/items/'+item_id+'/automation',token)
                        except meli.MeliError as e:
                            if e.status!=404: raise meli.MeliError('No se pudo comprobar la automatización de precio. No se envió el cambio.',e.status) from None
                            auto={}
                        if auto and str(auto.get('status','')).upper()!='PAUSED':
                            raise ValueError('Existe automatización de precio activa o no verificable. Revísala en Mercado Libre.')
                    payload={'price':new}
                elif field=='title':
                    new=request.form.get('title','').strip()
                    if not 1<=len(new)<=120: raise ValueError('El título debe tener entre 1 y 120 caracteres; la categoría puede limitarlo más.')
                    payload={'title':new}
                elif field=='description':
                    new=request.form.get('description','').replace('\r\n','\n').replace('\r','\n')
                    if not new.strip() or len(new)>50000: raise ValueError('Ingresa una descripción en texto plano, de hasta 50.000 caracteres.')
                    _,exists=description(item_id,token)
                    method='PUT' if exists else 'POST'
                    path+='/description'+('?api_version=2' if exists else '')
                    payload={'plain_text':new}
                else:
                    positions=[]
                    for idx,pid in enumerate(old):
                        pos=request.form.get('pos_'+str(idx),type=int)
                        if pos is None or not 0<=pos<=50: raise ValueError('Cada posición debe estar entre 0 y 50 (0 = retirar).')
                        if pos: positions.append((pos,pid))
                    if len({p[0] for p in positions})!=len(positions): raise ValueError('No repitas las posiciones de las fotos.')
                    new=[pid for _,pid in sorted(positions)]
                    file=request.files.get('foto')
                    has_file=bool(file and file.filename)
                    if not new and not has_file: raise ValueError('Debes conservar al menos una foto.')
                    if new==old and not has_file:
                        flash('No hay cambios en las fotos.','success'); return redirect(target)
                    category=item.get('category_id','')
                    if not re.fullmatch(r'MLC[0-9]{1,20}',str(category)): raise ValueError('No se pudo verificar la categoría de la publicación.')
                    settings=meli.api_request('/categories/'+category,token).get('settings',{})
                    limit=settings.get('max_pictures_per_item')
                    if type(limit) is not int or limit<1: raise ValueError('No se pudo comprobar el límite de fotos de la categoría.')
                    if len(new)+int(has_file)>min(limit,50): raise ValueError('La categoría admite hasta '+str(min(limit,50))+' fotos.')
                    if has_file:
                        raw,fmt=read_image(file)
                        pid=upload_photo(raw,fmt,token)
                        if pid not in new: new.append(pid)
                    payload={'pictures':[{'id':pid} for pid in new]}
                if old==new:
                    flash('No hay cambios para guardar.','success'); return redirect(target)
                ml['enqueue']([item_id]); sent=True
                meli.api_request(path,token,json_data=payload,method=method)
                actual_item=fetch(item_id,token,seller)
                actual=current_value(actual_item,field,item_id,token)
                if actual==new:
                    flash('Cambio verificado en Mercado Libre. El catálogo se actualizará mediante la cola de sincronización.','success')
                else:
                    flash('Mercado Libre recibió el cambio, pero aún no coincide con el valor solicitado. Revisa antes de repetir.','error')
        except (ValueError,sqlite3.Error,OSError,TimeoutError) as e:
            message=str(e) if isinstance(e,ValueError) else 'Operación temporalmente no disponible.'
            if sent: message+=' Comprueba el valor real antes de volver a intentarlo.'
            flash(message,'error')
        return redirect(target)
