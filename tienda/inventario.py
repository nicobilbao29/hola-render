"""Panel de stock de publicaciones y API privada para el inventario web existente.
No es un kardex ni presupone que el stock publicado sea el stock físico.
"""
import os
import re
import io
import zipfile
from xml.etree.ElementTree import Element, SubElement, tostring
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from tienda import mercadolibre as meli
from tienda.respaldos import StorageLock


def install(app, db, private):
    bp = Blueprint('inventario', __name__)
    ml = app.extensions['mercadolibre']
    data = Path(app.config['DATA_DIR'])
    app.config.setdefault('INVENTARIO_API_KEY', os.getenv('INVENTARIO_API_KEY', ''))

    def rows(item_id=None, q='', page=1, all_rows=False, status=''):
        seller = ml['get']('seller')
        sql = '''SELECT m.item_id,p.id producto_id,p.nombre,p.stock,p.precio,m.estado,m.actualizado,
                 (SELECT f.url FROM catalogo_ml_fotos f WHERE f.producto_id=p.id ORDER BY f.orden,f.id LIMIT 1) foto
                 FROM catalogo_ml_items m JOIN catalogo_productos p ON p.id=m.producto_id
                 WHERE m.seller_id=?'''
        args = [seller]
        if item_id:
            sql += ' AND m.item_id=?'; args.append(item_id)
        if status in ('active','paused','closed'):
            sql += ' AND m.estado=?'; args.append(status)
        if q:
            sql += " AND (p.nombre LIKE ? OR m.item_id LIKE ? OR printf('CAT-%04d',p.id) LIKE ?)"; args.extend(['%'+q+'%']*3)
        with db() as c:
            sql += ' ORDER BY p.nombre,m.item_id'
            if not all_rows:
                sql += ' LIMIT 101 OFFSET ?'; args.append((page-1)*100)
            return [dict(r) for r in c.execute(sql,args)]

    def update(item_id, expected, quantity, sold=None):
        # sold: unidades vendidas fuera de ML; se restan del stock que ML tenga en ese momento.
        if sold is not None:
            expected = quantity = 0
        if not meli.ITEM.fullmatch(item_id) or type(expected) is not int or type(quantity) is not int or not all(0<=n<=999999 for n in (expected,quantity)) \
                or (sold is not None and (type(sold) is not int or not 1<=sold<=999)):
            return {'error':'ID y cantidades enteras de 0 a 999999 requeridos.'},400
        # Comparte el bloqueo con el worker y el cambio de cuenta. Nunca renueva desde otro servidor.
        try:
            with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=2):
                if not rows(item_id): return {'error':'Publicación no vinculada a la cuenta actual.'},404
                seller=ml['get']('seller')
                token=ml['access_token']()
                path='/items/'+item_id
                def fetch():
                    item=meli.api_request(path,token)
                    if item.get('id')!=item_id or str(item.get('seller_id'))!=seller or item.get('site_id')!='MLC':
                        raise meli.MeliError('La publicación no corresponde a la cuenta conectada.',403)
                    return item
                current=fetch()
                if current.get('variations') or (current.get('shipping') or {}).get('logistic_type')=='fulfillment':
                    return {'error':'Variaciones o Full requieren un flujo de stock específico.'},409
                if sold is not None:
                    expected=current.get('available_quantity')
                    if type(expected) is not int:
                        return {'error':'Mercado Libre no informó el stock actual.'},502
                    quantity=max(0,expected-sold)
                if current.get('available_quantity')!=expected:
                    ml['enqueue']([item_id])
                    return {'error':'El stock cambió en Mercado Libre. Actualiza la pantalla y revisa el conteo.', 'stock':current.get('available_quantity')},409
                # Agenda antes del PUT: incluso un timeout puede ocultar una escritura aceptada.
                ml['enqueue']([item_id])
                if quantity!=expected:
                    # Es una cantidad absoluta físicamente verificada; no reintentar a ciegas.
                    meli.api_request(path,token,json_data={'available_quantity':quantity},method='PUT')
                # El worker refrescará el espejo incluso si falla esta verificación.
                actual=fetch()
                stock=actual.get('available_quantity')
                if type(stock) is not int or not 0<=stock<=999999:
                    return {'error':'No se pudo verificar la cantidad; revisa Mercado Libre antes de reintentar.'},502
                now=datetime.now(timezone.utc).isoformat(timespec='seconds')
                with StorageLock(data/'.catalogo.lock').acquire():
                    with db() as c:
                        c.execute('UPDATE catalogo_productos SET stock=?,activo=? WHERE id IN (SELECT producto_id FROM catalogo_ml_items WHERE item_id=? AND seller_id=?)',(stock,int(actual.get('status')=='active'),item_id,seller))
                        c.execute('UPDATE catalogo_ml_items SET estado=?,actualizado=? WHERE item_id=? AND seller_id=?',(str(actual.get('status',''))[:40],now,item_id,seller))
                return {'item_id':item_id,'stock':stock,'solicitado':quantity,'verificado':stock==quantity,'actualizado':now},200 if stock==quantity else 409
        except meli.MeliError as e:
            return {'error':str(e)+' Verifica el stock real antes de reintentar.'}, e.status if e.status in (400,401,403,404,409,429) else 502
        except (TimeoutError,sqlite3.Error,OSError):
            return {'error':'Operación temporalmente no disponible. Consulta Mercado Libre antes de repetir.'},503

    def discount_order(order_id):
        """Resta del stock (ML y catálogo) lo vendido en una orden pagada de la página. Una sola vez por orden."""
        with db() as c:
            if not c.execute("UPDATE catalogo_pagos SET stock_descontado='en curso' WHERE id=? AND stock_descontado=''",(order_id,)).rowcount:
                return
            items=c.execute('''SELECT i.producto_id,i.nombre,i.cantidad,m.item_id FROM catalogo_pago_items i
                LEFT JOIN catalogo_ml_items m ON m.producto_id=i.producto_id WHERE i.pago_id=?''',(order_id,)).fetchall()
        notas=[]
        for it in items:
            if it['item_id']:
                body,status=update(it['item_id'],None,None,sold=it['cantidad'])
                notas.append(f"{it['nombre'][:40]}: ML {body['stock']}" if status==200 else f"{it['nombre'][:40]}: revisar en ML ({body.get('error','error')})")
            else:
                with db() as c:
                    c.execute('UPDATE catalogo_productos SET stock=MAX(0,stock-?) WHERE id=?',(it['cantidad'],it['producto_id']))
                notas.append(f"{it['nombre'][:40]}: stock local -{it['cantidad']}")
        propio=app.extensions.get('inventario_propio')
        if propio:
            with db() as c:
                order=c.execute('SELECT id,fecha_actualizacion,descuento FROM catalogo_pagos WHERE id=?',(order_id,)).fetchone()
                venta=sale_lines(c,order)
            notas+=propio['registrar_venta'](venta['pedido'],venta['fecha'],venta['items'])
        with db() as c:
            c.execute('UPDATE catalogo_pagos SET stock_descontado=? WHERE id=?',(' · '.join(notas)[:900] or 'sin productos',order_id))

    def sale_lines(c, o):
        """Pedido como venta: precio unitario con el descuento de compra directa repartido."""
        items=c.execute('''SELECT i.producto_id,i.nombre,i.cantidad,i.precio,m.item_id FROM catalogo_pago_items i
            LEFT JOIN catalogo_ml_items m ON m.producto_id=i.producto_id WHERE i.pago_id=?''',(o['id'],)).fetchall()
        subtotal=sum(i['cantidad']*i['precio'] for i in items) or 1
        factor=1-o['descuento']/subtotal
        return {'pedido':'YP-'+o['id'][:10].upper(),'fecha':o['fecha_actualizacion'][:10],
                'items':[{'sku':'CAT-%04d'%i['producto_id'],'item_id':i['item_id'],'nombre':i['nombre'],'cantidad':i['cantidad'],
                          'precio_unitario':round(i['precio']*factor)} for i in items]}

    def publicaciones():
        """Publicaciones de la cuenta conectada, desde la copia local (sin llamar a ML)."""
        with db() as c:
            return [dict(r) for r in c.execute('''SELECT m.item_id,p.nombre,p.stock,m.estado,k.nombre categoria
                FROM catalogo_ml_items m JOIN catalogo_productos p ON p.id=m.producto_id
                LEFT JOIN catalogo_categorias k ON k.id=p.categoria_id
                WHERE m.seller_id=? ORDER BY p.nombre''',(ml['get']('seller'),))]

    def set_stock(item_id, quantity):
        # Compara contra el stock que la página conoce de ML: si ML cambió entre medio, no se pisa.
        actual=rows(item_id)
        if not actual: return {'error':'Publicación no vinculada a la cuenta actual.'},404
        return update(item_id,actual[0]['stock'],quantity)

    app.extensions['inventario']={'discount_order':discount_order,'publicaciones':publicaciones,'set_stock':set_stock}

    @bp.get('/admin/inventario')
    @private
    def dashboard():
        q=request.args.get('q','')[:120]; page=max(1,min(request.args.get('page',1,type=int),10000))
        status=request.args.get('status','')
        if status not in ('active','paused','closed'): status=''
        products=rows(q=q,page=page,status=status)
        from tienda.editor_ml import fingerprint
        seller=ml['get']('seller')
        for product in products:
            product['status_version']=fingerprint(seller,product['item_id'],'status',product['estado'])
        return render_template('inventario.html',products=products[:100],q=q,page=page,status=status,more=len(products)>100,connected=bool(seller))

    @bp.get('/admin/inventario/excel')
    @private
    def export_excel():
        from tienda.excel_reportes import MIME
        if not ml['get']('seller'):
            flash('Conecta Mercado Libre antes de descargar el inventario.','error')
            return redirect(url_for('inventario.dashboard'))
        content=build_inventory_excel(rows(all_rows=True))
        fecha=datetime.now(timezone.utc).strftime('%Y-%m-%d')
        return Response(content,mimetype=MIME,headers={'Content-Disposition':f'attachment; filename="inventario_ml_{fecha}.xlsx"','Cache-Control':'no-store'})

    @bp.post('/admin/inventario/<item_id>/stock')
    @private
    def change(item_id):
        if request.form.get('confirmar')!='si':
            flash('Confirma que verificaste las unidades físicas.','error')
        else:
            result,status=update(item_id,request.form.get('esperado',type=int),request.form.get('cantidad',type=int))
            flash(('Stock verificado: '+str(result['stock'])) if status==200 else result.get('error','El stock cambió durante la operación. Revisa la cantidad.'),'success' if status==200 else 'error')
        return redirect(url_for('inventario.dashboard',q=item_id))

    @bp.route('/api/inventario/stock',methods=['GET','POST'])
    def api_stock():
        denied=api_denied()
        if denied: return denied
        if not ml['get']('seller'): return {'error':'Mercado Libre no conectado.'},503
        if request.method=='POST':
            body=request.get_json(silent=True)
            if not isinstance(body,dict) or not isinstance(body.get('item_id'),str): return {'error':'JSON no válido.'},400
            return update(body['item_id'],body.get('stock_esperado'),body.get('stock_nuevo'))
        item_id=request.args.get('item_id')
        if item_id and not meli.ITEM.fullmatch(item_id): return {'error':'ID no válido.'},400
        page=max(1,min(request.args.get('page',1,type=int),10000))
        result=rows(item_id,q=request.args.get('q','')[:120],page=page)
        if item_id and not result: return {'error':'Publicación no vinculada.'},404
        return {'productos':result[:100],'pagina':page,'hay_mas':len(result)>100,'fuente':'espejo_local_de_mercado_libre'}

    def api_denied():
        key=app.config['INVENTARIO_API_KEY']
        if not key or len(key)<32: return {'error':'API de inventario no habilitada.'},503
        auth=request.headers.get('Authorization','')
        if not secrets.compare_digest(auth.encode(),('Bearer '+key).encode()): return {'error':'No autorizado.'},401
        return None

    @bp.get('/api/ventas-web')
    def api_web_sales():
        """Ventas pagadas en la página, para registrarlas como salidas en el inventario propio."""
        denied=api_denied()
        if denied: return denied
        desde=request.args.get('desde','')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',desde): desde=(datetime.now(timezone.utc)-timedelta(days=30)).date().isoformat()
        with db() as c:
            orders=c.execute('''SELECT id,fecha_actualizacion,descuento,envio_costo FROM catalogo_pagos
                WHERE estado='aprobado' AND producto_nombre NOT LIKE 'Prueba de pago%' AND fecha_actualizacion>=?
                ORDER BY fecha_actualizacion''',(desde,)).fetchall()
            ventas=[{**sale_lines(c,o),'envio_cobrado':o['envio_costo']} for o in orders]
        return {'ventas':ventas,'desde':desde}

    from tienda.editor_ml import install_editor
    install_editor(bp, app, ml, data, rows, private)
    app.register_blueprint(bp)


def build_inventory_excel(products):
    """Exporta el espejo completo, con IDs como texto y cantidades numéricas."""
    from tienda.excel_reportes import NS, REL, STYLES, cell
    root=Element('worksheet',xmlns=NS)
    view=SubElement(SubElement(root,'sheetViews'),'sheetView',workbookViewId='0')
    SubElement(view,'pane',ySplit='4',topLeftCell='A5',activePane='bottomLeft',state='frozen')
    SubElement(root,'sheetFormatPr',defaultRowHeight='20')
    cols=SubElement(root,'cols')
    for i,width in enumerate((18,23,65,15,17,17,32,65),1):
        SubElement(cols,'col',min=str(i),max=str(i),width=str(width),customWidth='1')
    data=SubElement(root,'sheetData')
    cell(SubElement(data,'row',r='1',ht='30',customHeight='1'),'A1','Inventario Mercado Libre',1)
    cell(SubElement(data,'row',r='2',ht='32',customHeight='1'),'A2','Stock publicado según la última sincronización local. No es conteo físico. Precios del catálogo en CLP.',5)
    row=SubElement(data,'row',r='4',ht='28',customHeight='1')
    for i,label in enumerate(('SKU','ID publicación','Producto','Stock ML','Precio catálogo CLP','Estado ML','Última sincronización UTC','URL foto'),0):
        cell(row,chr(65+i)+'4',label,2)
    for i,p in enumerate(products,5):
        row=SubElement(data,'row',r=str(i),ht='32',customHeight='1')
        values=(f"CAT-{p['producto_id']:04d}",p['item_id'],p['nombre'],p['stock'],p['precio'],p['estado'],p['actualizado'],p.get('foto') or '')
        for j,value in enumerate(values):
            cell(row,chr(65+j)+str(i),value,5 if j in (2,7) else 0)
    SubElement(root,'autoFilter',ref=f'A4:H{max(4,len(products)+4)}')
    merge=SubElement(root,'mergeCells',count='2')
    for ref in ('A1:H1','A2:H2'): SubElement(merge,'mergeCell',ref=ref)
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr('_rels/.rels',f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/workbook.xml',f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="Inventario" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels',f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/></Relationships>')
        z.writestr('xl/styles.xml',STYLES)
        z.writestr('xl/worksheets/sheet1.xml',tostring(root,encoding='utf-8',xml_declaration=True))
    return buffer.getvalue()
