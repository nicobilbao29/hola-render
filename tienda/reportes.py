from contextlib import closing
"""Estadísticas propias y gestión económica. Nunca escribe en Mercado Libre."""
import csv
import hashlib
import io
import json
import re
import sqlite3
import time
import threading
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, send_file, session, url_for
from tienda.mercadolibre import MeliError, api_request, download_shipment_labels
from tienda.respaldos import StorageLock
from tienda import preparacion

ZONE = ZoneInfo('America/Santiago')
# Importes monetarios en centésimas de CLP para no perder decimales de comisiones.
TABLES = {
 'negocio_ventas': ('id','seller_id','fecha','estado','moneda','total','comision','envio_id','actualizado'),
 'negocio_lineas': ('venta_id','numero','item_id','variante','nombre','cantidad','precio','costo'),
 'negocio_envios': ('seller_id','id','costo','actualizado'),
 'negocio_costos': ('seller_id','item_id','variante','costo'),
 'negocio_gastos': ('id','fecha','categoria','descripcion','monto'),
 'catalogo_metricas': ('clave','fecha','tipo','producto_id','detalle','cantidad'),
}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS negocio_ventas (
 id TEXT PRIMARY KEY, seller_id TEXT NOT NULL, fecha TEXT NOT NULL, estado TEXT NOT NULL,
 moneda TEXT NOT NULL, total INTEGER NOT NULL CHECK(total>=0), comision INTEGER,
 envio_id TEXT NOT NULL, actualizado TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS negocio_lineas (
 venta_id TEXT NOT NULL REFERENCES negocio_ventas(id) ON DELETE CASCADE, numero INTEGER NOT NULL,
 item_id TEXT NOT NULL, variante TEXT NOT NULL, nombre TEXT NOT NULL, cantidad INTEGER NOT NULL CHECK(cantidad>0),
 precio INTEGER NOT NULL CHECK(precio>=0), costo INTEGER CHECK(costo>=0), PRIMARY KEY(venta_id,numero));
CREATE TABLE IF NOT EXISTS negocio_envios (
 seller_id TEXT NOT NULL, id TEXT NOT NULL, costo INTEGER CHECK(costo>=0), actualizado TEXT NOT NULL,
 PRIMARY KEY(seller_id,id));
CREATE TABLE IF NOT EXISTS negocio_costos (
 seller_id TEXT NOT NULL, item_id TEXT NOT NULL, variante TEXT NOT NULL, costo INTEGER NOT NULL CHECK(costo>=0),
 PRIMARY KEY(seller_id,item_id,variante));
CREATE TABLE IF NOT EXISTS negocio_gastos (
 id INTEGER PRIMARY KEY AUTOINCREMENT, fecha TEXT NOT NULL, categoria TEXT NOT NULL,
 descripcion TEXT NOT NULL, monto INTEGER NOT NULL CHECK(monto>0));
CREATE TABLE IF NOT EXISTS catalogo_metricas (
 clave TEXT PRIMARY KEY, fecha TEXT NOT NULL, tipo TEXT NOT NULL, producto_id INTEGER NOT NULL DEFAULT 0,
 detalle TEXT NOT NULL, cantidad INTEGER NOT NULL CHECK(cantidad>=0));
'''
GASTOS = ('Página web y dominio','Personal','Publicidad','Embalaje','Envíos adicionales','Devoluciones y ajustes','Otros')
from tienda.desglose_envios import TABLES as SHIPPING_TABLES, SCHEMA as SHIPPING_SCHEMA, validate as validate_shipping
TABLES.update(SHIPPING_TABLES)
SCHEMA+=SHIPPING_SCHEMA
from tienda.publicaciones import TABLES as PUBLICATION_TABLES, SCHEMA as PUBLICATION_SCHEMA, validate as validate_publications
TABLES.update(PUBLICATION_TABLES)
SCHEMA+=PUBLICATION_SCHEMA


def money(value):
    try:
        d=Decimal(str(value))
        if not d.is_finite() or d<0 or d>Decimal('1000000000000'):
            raise ValueError()
        return int((d*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError('Ingresa un monto válido, sin puntos de miles y con punto para decimales.') from None


def day(value):
    return date.fromisoformat(value).isoformat()


def local_sale_time(value):
    result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if result.tzinfo is None:
        raise ValueError('La fecha de la venta no incluye zona horaria.')
    return result.astimezone(ZONE)


def local_day(value):
    return local_sale_time(value).date().isoformat()


def validate_backup(rows):
    """Validar datos de tablas conocidas, sin ejecutar estructuras SQL del archivo."""
    validate_shipping(rows)
    sales={r['id'] for r in rows.get('negocio_ventas',[])}
    def ident(v): return isinstance(v,str) and re.fullmatch(r'[0-9]{1,25}',v)
    def amount(v,nullable=False): return (nullable and v is None) or (type(v) is int and 0<=v<=10**16)
    for table in TABLES:
        for r in rows.get(table,[]):
            if set(r)!=set(TABLES[table]): raise ValueError('Columnas de reportes incompatibles.')
            if any(isinstance(v,str) and len(v)>(2000 if table=='negocio_publicacion_fotos' and key=='url' else 300) for key,v in r.items()): raise ValueError('Dato de reporte demasiado largo.')
            if 'fecha' in r: day(r['fecha'])
            if 'seller_id' in r and not ident(r['seller_id']): raise ValueError('Vendedor no válido en reporte.')
            for key in ('costo','comision','total','precio','monto'):
                if key in r and not amount(r[key],key in ('costo','comision')): raise ValueError('Monto de reporte inválido.')
            if table=='negocio_ventas' and (not ident(r['id']) or r['moneda']!='CLP' or (r['envio_id'] and not ident(r['envio_id']))): raise ValueError('Venta inválida en respaldo.')
            if table=='negocio_lineas' and (r['venta_id'] not in sales or not re.fullmatch(r'MLC[0-9]{6,20}',r['item_id']) or (r['variante'] and not ident(r['variante'])) or type(r['numero']) is not int or not 0<=r['numero']<1000 or type(r['cantidad']) is not int or not 1<=r['cantidad']<=999999): raise ValueError('Detalle de venta inválido.')
            if table=='negocio_costos' and (not re.fullmatch(r'MLC[0-9]{6,20}',r['item_id']) or (r['variante'] and not ident(r['variante'])) or r['costo'] is None): raise ValueError('Costo inválido.')
            if table=='negocio_envios' and not ident(r['id']): raise ValueError('Envío inválido.')
            if table=='negocio_gastos' and (type(r['id']) is not int or r['id']<1 or r['categoria'] not in GASTOS or r['monto']<=0): raise ValueError('Gasto inválido.')
            if table=='catalogo_metricas' and (r['tipo'] not in ('visita','busqueda','ml','wa') or type(r['cantidad']) is not int or r['cantidad']<0 or type(r['producto_id']) is not int or r['producto_id']<0): raise ValueError('Estadística inválida.')
    validate_publications(rows)


def install(app,db,private,wa_link,limiter):
    ml=app.extensions['mercadolibre']
    data=Path(app.config['DATA_DIR'])
    with db() as c: c.executescript(SCHEMA)
    with ml['state_db']() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS reportes_pendientes (
          clave TEXT PRIMARY KEY,tipo TEXT NOT NULL,recurso TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,
          intentos INTEGER NOT NULL DEFAULT 0,proximo REAL NOT NULL DEFAULT 0,error TEXT NOT NULL DEFAULT '')''')
    bp=Blueprint('reportes',__name__)
    recent=OrderedDict()
    recent_guard=threading.Lock()

    def queue(kind,resource,c=None):
        resource=str(resource)
        key=kind+':'+resource
        def put(conn):
            if conn.execute('SELECT COUNT(*) FROM reportes_pendientes').fetchone()[0]>=20000 and not conn.execute('SELECT 1 FROM reportes_pendientes WHERE clave=?',(key,)).fetchone():
                raise ValueError('La cola de ventas está llena. Reintenta más tarde.')
            conn.execute('''INSERT INTO reportes_pendientes(clave,tipo,recurso) VALUES (?,?,?)
              ON CONFLICT(clave) DO UPDATE SET version=version+1,intentos=0,proximo=0,error='' ''',(key,kind,resource))
        if c is not None: put(c)
        else:
            with ml['state_db']() as conn: put(conn)

    def save_order_details(oid,order,seller):
        stamp=local_sale_time(order.get('date_closed') or order.get('date_created'))
        buyer=order.get('buyer') or {}
        if not isinstance(buyer,dict):buyer={}
        name=' '.join(str(buyer.get(k) or '').strip() for k in ('first_name','last_name')).strip()[:160]
        with ml['state_db']() as c:
            c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',
              (f'venta_hora:{seller}:{oid}',stamp.isoformat(timespec='seconds')))
            c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(f'comprador_orden:{seller}:{oid}',name))

    def refresh_order_details(oid):
        if not re.fullmatch(r'[0-9]{1,25}',oid):raise ValueError('Venta no válida.')
        seller=ml['get']('seller')
        order=api_request('/orders/'+oid,ml['access_token']())
        if str(order.get('id'))!=oid or str((order.get('seller') or {}).get('id'))!=seller:
            raise ValueError('La venta no pertenece al vendedor conectado.')
        save_order_details(oid,order,seller)

    def import_order(oid):
        order=api_request('/orders/'+oid,ml['access_token']())
        seller=ml['get']('seller')
        if str(order.get('id'))!=oid or str((order.get('seller') or {}).get('id'))!=seller:
            raise ValueError('La venta no pertenece al vendedor conectado.')
        if order.get('currency_id')!='CLP': raise ValueError('Esta versión admite ventas en CLP.')
        sale_time=local_sale_time(order.get('date_closed') or order.get('date_created'))
        fecha=sale_time.date().isoformat()
        lines=order.get('order_items')
        if not isinstance(lines,list) or not 1<=len(lines)<=999: raise ValueError('Detalle de venta no compatible.')
        parsed=[]; fees=0; complete=True
        for i,line in enumerate(lines):
            item=line.get('item') or {}; item_id=str(item.get('id','')); variant=str(item.get('variation_id') or '')
            if not re.fullmatch(r'MLC[0-9]{6,20}',item_id) or (variant and not variant.isdigit()): raise ValueError('Producto de venta no compatible.')
            qty=line.get('quantity')
            if type(qty) is not int or not 1<=qty<=999999: raise ValueError('Cantidad de venta no compatible.')
            price=money(line.get('unit_price'))
            if line.get('sale_fee') is None: complete=False
            else: fees+=money(line['sale_fee'])*qty
            title=str(item.get('title') or item_id)[:250]
            parsed.append((i,item_id,variant,title,qty,price))
        ship=str((order.get('shipping') or {}).get('id') or '')
        if ship and not re.fullmatch(r'[0-9]{1,25}',ship): raise ValueError('Identificador de envío inválido.')
        now=datetime.now(timezone.utc).isoformat(timespec='seconds')
        with StorageLock(data/'.catalogo.lock').acquire():
            with db() as c:
                previous={r['numero']:dict(r) for r in c.execute('SELECT * FROM negocio_lineas WHERE venta_id=?',(oid,))}
                c.execute('''INSERT INTO negocio_ventas VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                  fecha=excluded.fecha,estado=excluded.estado,total=excluded.total,comision=excluded.comision,
                  envio_id=CASE WHEN excluded.envio_id='' AND excluded.estado='paid' THEN negocio_ventas.envio_id ELSE excluded.envio_id END,
                  actualizado=excluded.actualizado''',
                  (oid,seller,fecha,str(order.get('status',''))[:40],'CLP',money(order.get('total_amount')),fees if complete else None,ship,now))
                c.execute('DELETE FROM negocio_lineas WHERE venta_id=?',(oid,))
                for i,item_id,variant,title,qty,price in parsed:
                    old=previous.get(i)
                    same_line=old and old['item_id']==item_id and old['variante']==variant
                    cost=old['costo'] if same_line else None
                    if not same_line:
                        saved=c.execute('SELECT costo FROM negocio_costos WHERE seller_id=? AND item_id=? AND variante=?',(seller,item_id,variant)).fetchone()
                        if saved is None and variant:
                            saved=c.execute("SELECT costo FROM negocio_costos WHERE seller_id=? AND item_id=? AND variante=''",(seller,item_id)).fetchone()
                        cost=saved[0] if saved else None
                    c.execute('INSERT INTO negocio_lineas VALUES (?,?,?,?,?,?,?,?)',(oid,i,item_id,variant,title,qty,price,cost))
                if app.extensions.get('publicaciones'):app.extensions['publicaciones']['record_order'](c,order)
                if ship:
                    c.execute('INSERT OR IGNORE INTO negocio_envios VALUES (?,?,NULL,?)',(seller,ship,now))
        save_order_details(oid,order,seller)
        propio=app.extensions.get('inventario_propio')
        if propio:
            try: propio['orden_ml'](order,fecha)
            except Exception: app.logger.exception('No se pudo registrar la venta ML %s en el inventario propio.',oid)
        # La venta dispara una lectura del stock vigente, no un segundo descuento.
        ml['enqueue'](sorted({line[1] for line in parsed} | {line['item_id'] for line in previous.values()}))
        if ship:
            queue('envio',ship)
            if order.get('status')=='paid':
                queue('etiqueta',ship)
                queue('destinatario',ship)
        elif order.get('status')=='paid': queue('vincular_envio',oid)
        if order.get('status')=='paid':
            with ml['state_db']() as c:
                for item,variant in {(line[1],line[2]) for line in parsed}:
                    ficha=preparacion.read_ficha(c,seller,item)
                    if variant not in ficha:queue('ficha_pedido',item,c)
                    else:queue('foto_pedido',item+'|'+variant,c)

    def link_order_shipment(oid):
        if not re.fullmatch(r'[0-9]{1,25}',oid):raise ValueError('Venta no válida.')
        seller=ml['get']('seller')
        with db() as c:
            order=c.execute("SELECT envio_id FROM negocio_ventas WHERE id=? AND seller_id=? AND estado='paid'",(oid,seller)).fetchone()
        if not order:return
        shipments=api_request('/orders/'+oid+'/shipments?hosted=true',ml['access_token'](),
          extra_headers={'X-New-Domain':'true'},allow_list=True)
        if isinstance(shipments,dict):shipments=[shipments]
        forward={str(s.get('id','')) for s in shipments if isinstance(s,dict) and s.get('type','forward')=='forward'}
        if not forward:return  # Puede estar en propagación o ser una venta sin envío de Mercado Libre.
        if len(forward)!=1 or not re.fullmatch(r'[0-9]{1,25}',next(iter(forward))):
            raise ValueError('La venta tiene una relación de envíos que requiere revisión.')
        ship=next(iter(forward));now=datetime.now(timezone.utc).isoformat(timespec='seconds')
        with StorageLock(data/'.catalogo.lock').acquire():
            with db() as c:
                changed=c.execute("UPDATE negocio_ventas SET envio_id=? WHERE id=? AND seller_id=? AND estado='paid'",(ship,oid,seller)).rowcount
                if not changed:return
                c.execute('INSERT OR IGNORE INTO negocio_envios VALUES (?,?,NULL,?)',(seller,ship,now))
        queue('envio',ship)
        queue('etiqueta',ship)
        queue('destinatario',ship)

    def import_recipient(ship):
        if not re.fullmatch(r'[0-9]{1,25}',ship):raise ValueError('Envío no válido.')
        seller=ml['get']('seller')
        shipment=api_request('/shipments/'+ship+'?views=destination',ml['access_token'](),
          extra_headers={'x-format-new':'true','X-Api-Version':'2'})
        origin=shipment.get('origin') or {}
        sender_ids=[str(v) for v in (shipment.get('sender_id'),origin.get('sender_id') if isinstance(origin,dict) else None) if v is not None]
        if str(shipment.get('id'))!=ship or not sender_ids or any(v!=seller for v in sender_ids):
            raise ValueError('El envío no pertenece al vendedor conectado.')
        destination=shipment.get('destination') or {}
        if not isinstance(destination,dict):destination={}
        address=destination.get('shipping_address') or shipment.get('receiver_address') or {}
        if not isinstance(address,dict):address={}
        state=address.get('state') or {}
        region=state.get('name') if isinstance(state,dict) else state
        name=destination.get('receiver_name') or address.get('receiver_name') or ''
        # Solo se conservan nombre y región, sin domicilio ni teléfono.
        details={'nombre':str(name)[:160].strip(),'region':str(region or '')[:120].strip()}
        with ml['state_db']() as c:
            c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',
              (f'destinatario:{seller}:{ship}',json.dumps(details,ensure_ascii=False)))

    def start_scan(start,end):
        with ml['state_db']() as c:
            for k,v in {'ventas_desde':start,'ventas_hasta':end,'ventas_dia':start,'ventas_offset':0,'ventas_scan':1,'ventas_retry':0,'ventas_error':'','ventas_enabled':1}.items():
                c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(k,str(v)))

    def scan_page():
        current=day(ml['get']('ventas_dia')); end=day(ml['get']('ventas_hasta')); offset=int(ml['get']('ventas_offset','0'))
        d=date.fromisoformat(current)
        start_dt=datetime.combine(d,datetime.min.time(),ZONE)
        end_dt=datetime.combine(d+timedelta(days=1),datetime.min.time(),ZONE)-timedelta(milliseconds=1)
        params={'seller':ml['get']('seller'),'order.date_created.from':start_dt.isoformat(timespec='milliseconds'),
         'order.date_created.to':end_dt.isoformat(timespec='milliseconds'),'sort':'date_desc','limit':50,'offset':offset}
        result=api_request('/orders/search?'+urlencode(params),ml['access_token']())
        orders=result.get('results'); total=(result.get('paging') or {}).get('total')
        if not isinstance(orders,list) or type(total) is not int or total<0: raise ValueError('Respuesta de ventas no compatible.')
        if total>10000: raise ValueError('Más de 10.000 ventas en un día: requiere importación con intervalos menores.')
        ids=[str(o.get('id','')) for o in orders]
        if any(not re.fullmatch(r'[0-9]{1,25}',oid) for oid in ids): raise ValueError('Identificador de venta inválido.')
        if not ids and offset<total: raise ValueError('Mercado Libre no devolvió la siguiente página de ventas.')
        with ml['state_db']() as c:
            for oid in ids: queue('venta',oid,c)
            if offset+len(ids)<total:
                c.execute("INSERT OR REPLACE INTO estado VALUES ('ventas_offset',?)",(str(offset+len(ids)),))
            elif current<end:
                c.execute("INSERT OR REPLACE INTO estado VALUES ('ventas_dia',?)",((d+timedelta(days=1)).isoformat(),))
                c.execute("INSERT OR REPLACE INTO estado VALUES ('ventas_offset','0')")
            else:
                for k,v in {'ventas_scan':'0','ventas_ultima':datetime.now(timezone.utc).isoformat(timespec='seconds'),'ventas_auto':time.time()}.items():
                    c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(k,str(v)))

    def tick():
        if not ml['get']('refresh'): return False
        with ml['state_db']() as c:
            job=c.execute('SELECT * FROM reportes_pendientes WHERE proximo<=? ORDER BY proximo,clave LIMIT 1',(time.time(),)).fetchone()
        if job:
            try:
                handler={'venta':import_order,'envio':import_shipping,'facturacion':shipping_features['import_billing'],'primera_venta':publication_features['first_sale'],'etiqueta':refresh_label_status,'vincular_envio':link_order_shipment,'destinatario':import_recipient,'datos_venta':refresh_order_details,
                  'ficha_pedido':lambda item:preparacion.refresh_item(item,ml['get']('seller'),ml['access_token'],ml['state_db'],queue,db),
                  'foto_pedido':lambda resource:preparacion.refresh_photo(resource,ml['get']('seller'),ml['state_db'],data)}.get(job['tipo'])
                if not handler:raise ValueError('Tarea no compatible.')
                handler(job['recurso'])
                with ml['state_db']() as c: c.execute('DELETE FROM reportes_pendientes WHERE clave=? AND version=?',(job['clave'],job['version']))
            except (MeliError,ValueError,sqlite3.Error,TimeoutError,OSError) as e:
                message=str(e) if isinstance(e,(MeliError,ValueError)) else 'No se pudo guardar la venta o el envío.'
                with ml['state_db']() as c:
                    c.execute('UPDATE reportes_pendientes SET intentos=intentos+1,proximo=?,error=? WHERE clave=? AND version=?',
                     (time.time()+min(3600,30*2**min(job['intentos'],7)),message[:280],job['clave'],job['version']))
            return True
        if ml['get']('ventas_scan')=='1' and float(ml['get']('ventas_retry','0'))<=time.time():
            try: scan_page(); ml['put']('ventas_error','')
            except (MeliError,ValueError,sqlite3.Error,TimeoutError,OSError) as e:
                ml['put']('ventas_error',str(e)[:280] if isinstance(e,(MeliError,ValueError)) else 'Error temporal al importar ventas.')
                ml['put']('ventas_retry',time.time()+300)
                return False
            return True
        if ml['get']('ventas_enabled')=='1' and ml['get']('ventas_scan')!='1' and time.time()-float(ml['get']('ventas_auto','0'))>1800:
            today=datetime.now(ZONE).date()
            start_scan((today-timedelta(days=29)).isoformat(),today.isoformat())
        return False

    def notification(body):
        topic=body.get('topic'); resource=body.get('resource','')
        kind='venta' if topic in ('orders','orders_v2') else 'envio'
        match=re.fullmatch(r'/orders/([0-9]{1,25})' if kind=='venta' else r'/shipments/([0-9]{1,25})',resource) if isinstance(resource,str) else None
        if not match: return {'error':'recurso no válido'},400
        try:
            with ml['state_db'](timeout=0.1) as c:
                c.execute('BEGIN IMMEDIATE')
                seller=c.execute("SELECT valor FROM estado WHERE clave='seller'").fetchone()
                if not seller: return {'error':'cuenta aún no conectada'},503
                if str(body.get('user_id'))!=seller[0]: return {'error':'cuenta no autorizada'},403
                queue(kind,match[1],c)
                if kind=='envio':queue('etiqueta',match[1],c)
        except (sqlite3.Error,ValueError): return {'error':'reintentar'},503
        return {'estado':'recibido'}

    @app.template_filter('dinero')
    def currency(cents):
        if cents is None: return 'Pendiente'
        n=Decimal(str(cents))/100
        return '$'+format(n,',.2f').replace(',','X').replace('.',',').replace('X','.')

    @app.template_filter('fecha_etiqueta')
    def label_date(value):
        if not value:return 'Sin informar'
        try:
            dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
            if dt.tzinfo is None:return 'Sin informar'
            return dt.astimezone(ZONE).strftime('%d/%m/%Y %H:%M')
        except (TypeError,ValueError):return 'Sin informar'

    def period():
        today=datetime.now(ZONE).date()
        try:
            start=day(request.args.get('desde',today.replace(day=1).isoformat()))
            end=day(request.args.get('hasta',today.isoformat()))
            if start>end: raise ValueError()
            return start,end
        except ValueError: abort(400,'Revisa las fechas del período.')

    def attach_sale_details(sales,seller):
        # Datos de ML guardados durante la sincronización.
        with ml['state_db']() as c:
            def values(prefix):
                return {r['clave'][len(prefix):]:r['valor'] for r in c.execute(
                  'SELECT clave,valor FROM estado WHERE substr(clave,1,?)=?',(len(prefix),prefix))}
            times=values(f'venta_hora:{seller}:')
            buyers=values(f'comprador_orden:{seller}:')
            recipients={}
            for ship,raw in values(f'destinatario:{seller}:').items():
                try:
                    value=json.loads(raw)
                    if isinstance(value,dict):recipients[ship]=value
                except (ValueError,TypeError):pass
        for sale in sales:
            recipient=recipients.get(sale['envio_id'],{})
            sale['comprador_nombre']=buyers.get(sale['id']) or recipient.get('nombre') or ''
            sale['comprador_region']=recipient.get('region') or ''
            stamp=times.get(sale['id'],'')
            sale['hora_chile']=stamp[11:16] if len(stamp)>=16 and stamp[:10]==sale['fecha'] else ''

    def report(start,end):
        seller=ml['get']('seller')
        with db() as c:
            sales=[dict(r) for r in c.execute('SELECT * FROM negocio_ventas WHERE seller_id=? AND fecha BETWEEN ? AND ? ORDER BY fecha DESC,id DESC',(seller,start,end))]
            paid=[r for r in sales if r['estado']=='paid']
            lines=[dict(r) for r in c.execute('''SELECT l.*,v.fecha,v.total total_orden FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id
              WHERE v.seller_id=? AND v.fecha BETWEEN ? AND ? AND v.estado='paid' ''',(seller,start,end))]
            shipments=[dict(r) for r in c.execute('''SELECT DISTINCT e.* FROM negocio_envios e JOIN negocio_ventas v ON v.envio_id=e.id AND v.seller_id=e.seller_id
              WHERE v.seller_id=? AND v.fecha BETWEEN ? AND ? AND v.estado='paid' ''',(seller,start,end))]
            all_paid=[dict(r) for r in c.execute("SELECT id,total,envio_id FROM negocio_ventas WHERE seller_id=? AND estado='paid'",(seller,))]
            expenses=[dict(r) for r in c.execute('SELECT * FROM negocio_gastos WHERE fecha BETWEEN ? AND ? ORDER BY fecha DESC,id DESC',(start,end))]
            metrics=[dict(r) for r in c.execute('SELECT * FROM catalogo_metricas WHERE fecha BETWEEN ? AND ?',(start,end))]
            financial=shipping_features['economic_details'](c,seller,sales,all_paid)
        attach_sale_details(sales,seller)
        sales.sort(key=lambda sale:(sale['fecha'],sale['hora_chile'],sale['id']),reverse=True)
        gross=sum(r['total'] for r in paid); fees=sum(r['comision'] or 0 for r in paid)
        costs=sum(r['cantidad']*r['costo'] for r in lines if r['costo'] is not None)
        shipping=financial['regular']+financial['carrier']; credit=financial['credit']; expense=sum(r['monto'] for r in expenses)
        missing_cost=sum(r['cantidad'] for r in lines if r['costo'] is None)
        missing_fees=sum(r['comision'] is None for r in paid); missing_ship=financial['missing_ship']; missing_flex=financial['missing_flex']
        incomplete=bool(missing_cost or missing_fees or missing_ship or missing_flex)
        missing_dispatch=missing_ship+financial['missing_carrier']
        sales_profit=None if (missing_cost or missing_fees or missing_dispatch or financial['missing_mode']) else gross-fees-shipping-costs
        top={}; daily={}; categories={}
        for r in lines:
            key=(r['item_id'],r['variante'])
            item=top.setdefault(key,{'nombre':r['nombre'],'item_id':key[0],'variante':key[1],'unidades':0,'importe':0})
            item['unidades']+=r['cantidad']; item['importe']+=r['cantidad']*r['precio']
        for r in paid: daily[r['fecha']]=daily.get(r['fecha'],0)+r['total']
        for r in expenses: categories[r['categoria']]=categories.get(r['categoria'],0)+r['monto']
        rankings={kind:[] for kind in ('visita','busqueda','ml','wa')}
        for kind in rankings:
            group={}
            for r in metrics:
                if r['tipo']==kind:
                    key=(r['producto_id'],r['detalle']); group[key]=group.get(key,0)+r['cantidad']
            rankings[kind]=[{'detalle':key[1],'cantidad':value} for key,value in sorted(group.items(),key=lambda p:p[1],reverse=True)[:15]]
        return dict(sales=sales,paid=paid,expenses=expenses,gross=gross,fees=fees,costs=costs,shipping=shipping,expense=expense,
         result=None if incomplete else gross-fees-costs-shipping+credit-expense,profit=sales_profit,missing_dispatch=missing_dispatch,missing_cost=missing_cost,missing_fees=missing_fees,missing_ship=missing_ship,missing_flex=missing_flex,flex_credit=credit,carrier=financial['carrier'],regular_shipping=financial['regular'],sale_details=financial['rows'],
         top=sorted(top.values(),key=lambda r:r['unidades'],reverse=True)[:20],daily=sorted(daily.items()),expense_categories=categories,
         rankings=rankings,units=sum(r['cantidad'] for r in lines),metric_totals={k:sum(r['cantidad'] for r in metrics if r['tipo']==k) for k in rankings})

    @bp.get('/admin/reportes')
    @private
    def dashboard():
        start,end=period()
        with ml['state_db']() as c:
            pending=c.execute('SELECT COUNT(*) FROM reportes_pendientes').fetchone()[0]
            errors=c.execute("SELECT recurso,error FROM reportes_pendientes WHERE error!='' LIMIT 8").fetchall()
        return render_template('reportes.html',desde=start,hasta=end,today=datetime.now(ZONE).date().isoformat(),r=report(start,end),
          seller=ml['get']('seller'),pending=pending,errors=errors,scanning=ml['get']('ventas_scan')=='1',scan_day=ml['get']('ventas_dia'),
          scan_error=ml['get']('ventas_error'),last_scan=ml['get']('ventas_ultima'))

    def label_page_number(value):
        try:return max(1,min(100000,int(value)))
        except (TypeError,ValueError):return 1

    def label_shipments(start,end,page):
        seller=ml['get']('seller')
        if not seller:return [],0,0,0
        with db() as c:
            total=c.execute("SELECT COUNT(DISTINCT envio_id) FROM negocio_ventas WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? AND envio_id!=''",(seller,start,end)).fetchone()[0]
            missing=c.execute("SELECT COUNT(*) FROM negocio_ventas WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? AND envio_id=''",(seller,start,end)).fetchone()[0]
            rows=c.execute('''SELECT envio_id,MAX(fecha) fecha,COUNT(*) ventas,GROUP_CONCAT(id) ordenes
              FROM negocio_ventas WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? AND envio_id!=''
              GROUP BY envio_id ORDER BY fecha DESC,envio_id DESC LIMIT 50 OFFSET ?''',(seller,start,end,(page-1)*50)).fetchall()
        with ml['state_db']() as c:
            shipments=[]
            for row in rows:
                cached=c.execute('SELECT valor FROM estado WHERE clave=?',(f"etiqueta:{seller}:{row['envio_id']}",)).fetchone()
                status=None
                if cached:
                    try:status=json.loads(cached['valor'])
                    except (TypeError,ValueError):status=None
                if not isinstance(status,dict):status=None
                fresh=False
                if status:
                    try:fresh=0<=(datetime.now(timezone.utc)-datetime.fromisoformat(status.get('updated',''))).total_seconds()<=900
                    except (ValueError,TypeError):pass
                failure=c.execute("SELECT error FROM reportes_pendientes WHERE clave=? AND error!=''",('etiqueta:'+row['envio_id'],)).fetchone()
                ship=row['envio_id']
                marked=c.execute('SELECT 1 FROM estado WHERE clave=?',(f'etiqueta_confirmada:{seller}:{ship}',)).fetchone()
                generated=c.execute('SELECT 1 FROM estado WHERE clave=?',(f'etiqueta_pdf:{seller}:{ship}',)).fetchone()
                printed=bool(marked or (status and (status.get('substatus')=='printed' or status.get('date_first_printed'))))
                shipments.append({**dict(row),'status':status,'fresh':fresh,'error':failure['error'] if failure else '',
                  'printed':printed,'confirmed':bool(marked),'generated':bool(generated)})
            pending=c.execute("SELECT COUNT(*) FROM reportes_pendientes WHERE tipo IN ('etiqueta','vincular_envio','ficha_pedido','foto_pedido','destinatario','datos_venta')").fetchone()[0]
        return shipments,pending,total,missing

    @bp.get('/admin/reportes/etiquetas')
    @private
    def labels_page():
        start,end=period()
        first, pending, total, missing=label_shipments(start,end,1)
        shipments=list(first)
        for number in range(2,(total+49)//50+1):
            rows,_,_,_=label_shipments(start,end,number)
            shipments.extend(rows)

        counts={'pendientes':0,'confirmar':0,'impresas':0,'finalizadas':0}
        for s in shipments:
            status=s.get('status') or {}
            if s['printed']:
                group='impresas'
            elif status.get('status') in ('shipped','delivered','cancelled','not_delivered'):
                group='finalizadas'
            elif s['generated']:
                group='confirmar'
            else:
                group='pendientes'
            s['grupo']=group
            counts[group]+=1

        counts['todas']=len(shipments)
        view=request.args.get('vista','pendientes')
        if view not in counts:view='pendientes'
        selected=[s for s in shipments if view=='todas' or s['grupo']==view]
        pages=max(1,(len(selected)+99)//100)
        page=min(label_page_number(request.args.get('pagina')),pages)
        selected=selected[(page-1)*100:page*100]

        lines=preparacion.order_lines(db,ml['state_db'],data,
          ml['get']('seller'),start,end,[s['envio_id'] for s in selected])
        by_ship={}
        for line in lines:
            by_ship.setdefault(line['envio_id'],[]).append(line)
        # Un envío puede agrupar varias órdenes del mismo comprador.
        details=[]
        for shipment in selected:
            ids=(shipment.get('ordenes') or '').split(',')
            for oid in ids:
                if oid:details.append({'id':oid,'envio_id':shipment['envio_id'],'fecha':shipment['fecha']})
        attach_sale_details(details,ml['get']('seller'))
        by_order={d['id']:d for d in details}
        for s in selected:
            orders=[by_order[oid] for oid in (s.get('ordenes') or '').split(',') if oid in by_order]
            names=list(dict.fromkeys(d['comprador_nombre'] for d in orders if d['comprador_nombre']))
            regions=list(dict.fromkeys(d['comprador_region'] for d in orders if d['comprador_region']))
            hours=[d['hora_chile'] for d in orders if d['hora_chile']]
            s['comprador_nombre']=', '.join(names)
            s['comprador_region']=', '.join(regions)
            s['hora_chile']=max(hours) if hours else ''
            s['lineas']=by_ship.get(s['envio_id'],[])

        return render_template('etiquetas.html',desde=start,hasta=end,
          today=datetime.now(ZONE).date().isoformat(),shipments=selected,
          pending=pending,total=total,missing=missing,page=page,pages=pages,
          counts=counts,vista=view,connected=bool(ml['get']('seller')))

    @bp.post('/admin/reportes/etiquetas/actualizar-todas')
    @private
    def labels_panel_refresh():
        start=request.form.get('desde','')
        end=request.form.get('hasta','')
        try:
            start=day(start)
            end=day(end)
            if start>end:raise ValueError('Revisa las fechas.')
            seller=ml['get']('seller')
            if not seller or not ml['get']('refresh'):
                raise ValueError('Conecta Mercado Libre primero.')
            with db() as c:
                ships=c.execute("""SELECT DISTINCT envio_id FROM negocio_ventas
                  WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ?
                  AND envio_id!='' LIMIT 5001""",(seller,start,end)).fetchall()
                missing=c.execute("""SELECT id FROM negocio_ventas
                  WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ?
                  AND envio_id='' LIMIT 50""",(seller,start,end)).fetchall()
            if len(ships)>5000:
                raise ValueError('Selecciona un período más pequeño.')
            with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=2):
                with ml['state_db']() as c:
                    for row in ships:
                        queue('etiqueta',row['envio_id'],c)
                        queue('destinatario',row['envio_id'],c)
                    with db() as sales_db:
                        orders=sales_db.execute('''SELECT id FROM negocio_ventas WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? LIMIT 5001''',(seller,start,end)).fetchall()
                    if len(orders)>5000:raise ValueError('Selecciona un período más pequeño.')
                    for order in orders:queue('datos_venta',order['id'],c)
                    for row in missing:queue('vincular_envio',row['id'],c)
            flash('Consulta solicitada. Recarga cuando termine la cola.','success')
        except (ValueError,TimeoutError) as e:
            flash(str(e),'error')
        return redirect(url_for('reportes.labels_page',desde=start,hasta=end))

    @bp.post('/admin/reportes/etiquetas/preparar-fotos')
    @private
    def labels_prepare():
        try:
            start=day(request.form.get('desde',''));end=day(request.form.get('hasta',''))
            if start>end:raise ValueError('Revisa las fechas del período.')
            seller=ml['get']('seller')
            if not seller or not ml['get']('refresh'):raise ValueError('Conecta primero tu cuenta de Mercado Libre.')
            with db() as c:
                items=c.execute('''SELECT DISTINCT l.item_id FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id
                  WHERE v.seller_id=? AND v.estado='paid' AND v.fecha BETWEEN ? AND ? LIMIT 5001''',(seller,start,end)).fetchall()
            if len(items)>5000:raise ValueError('Reduce el período a un máximo de 5.000 publicaciones.')
            with ml['state_db']() as c:
                for item in items:queue('ficha_pedido',item['item_id'],c)
            flash(f'Se agendó actualizar fotos y variantes de {len(items)} publicaciones. Recarga cuando termine la cola.','success')
        except ValueError as e:flash(str(e),'error')
        return redirect(url_for('reportes.labels_page',desde=request.form.get('desde',''),hasta=request.form.get('hasta','')))

    @bp.get('/admin/reportes/etiquetas/excel')
    @private
    def labels_excel():
        start,end=period()
        seller=ml['get']('seller')
        if not seller:abort(400,'Conecta primero tu cuenta de Mercado Libre.')
        lines=preparacion.order_lines(db,ml['state_db'],data,seller,start,end)
        if len(lines)>10000:abort(400,'Reduce el período a un máximo de 10.000 líneas de productos.')
        statuses={}
        with ml['state_db']() as c:
            for ship in {line['envio_id'] for line in lines if line['envio_id']}:
                marked=c.execute('SELECT 1 FROM estado WHERE clave=?',(f'etiqueta_confirmada:{seller}:{ship}',)).fetchone()
                generated=c.execute('SELECT 1 FROM estado WHERE clave=?',(f'etiqueta_pdf:{seller}:{ship}',)).fetchone()
                row=c.execute('SELECT valor FROM estado WHERE clave=?',(f'etiqueta:{seller}:{ship}',)).fetchone()
                try:status=json.loads(row['valor']) if row else {}
                except (ValueError,TypeError):status={}
                if not isinstance(status,dict):status={}
                statuses[ship]=('Impresa' if marked or status.get('substatus')=='printed' or status.get('date_first_printed') else
                  'PDF generado' if generated else 'Lista para imprimir' if status.get('can_print') else 'Pendiente o no disponible')
        content=preparacion.preparation_excel(lines,data,statuses)
        from tienda.excel_reportes import MIME
        return Response(content,mimetype=MIME,headers={'Content-Disposition':f'attachment; filename="preparar_pedidos_{start}_{end}.xlsx"','Cache-Control':'no-store'})

    @bp.post('/admin/reportes/etiquetas/confirmar')
    @private
    def labels_confirm():
        ship=request.form.get('shipment_id','')
        seller=ml['get']('seller')
        if not seller or not re.fullmatch(r'[0-9]{1,25}',ship):abort(400)
        with db() as c:
            owned=c.execute("SELECT 1 FROM negocio_ventas WHERE seller_id=? AND envio_id=? AND estado='paid'",(seller,ship)).fetchone()
        if not owned:abort(404)
        with ml['state_db']() as c:
            if request.form.get('confirmada')=='1':
                generated=c.execute('SELECT 1 FROM estado WHERE clave=?',(f'etiqueta_pdf:{seller}:{ship}',)).fetchone()
                if not generated:abort(400,'Abre primero el PDF de esta etiqueta.')
                c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(f'etiqueta_confirmada:{seller}:{ship}','1'))
            else:
                c.execute('DELETE FROM estado WHERE clave=?',(f'etiqueta_confirmada:{seller}:{ship}',))
                c.execute('DELETE FROM estado WHERE clave=?',(f'etiqueta_pdf:{seller}:{ship}',))
        flash('Estado local de impresión actualizado.','success')
        return redirect(url_for('reportes.labels_page',desde=request.form.get('desde',''),hasta=request.form.get('hasta',''),pagina=label_page_number(request.form.get('pagina'))))

    @bp.post('/admin/reportes/etiquetas/actualizar')
    @private
    def labels_refresh():
        try:
            start=day(request.form.get('desde',''));end=day(request.form.get('hasta',''))
            if start>end:raise ValueError('Revisa las fechas del período.')
            if not ml['get']('refresh'):raise ValueError('Conecta primero tu cuenta de Mercado Libre.')
            page=label_page_number(request.form.get('pagina'))
            with db() as c:
                rows=c.execute('''SELECT envio_id,MAX(fecha) fecha FROM negocio_ventas WHERE seller_id=? AND estado='paid'
                  AND fecha BETWEEN ? AND ? AND envio_id!='' GROUP BY envio_id ORDER BY fecha DESC,envio_id DESC LIMIT 50 OFFSET ?''',
                  (ml['get']('seller'),start,end,(page-1)*50)).fetchall()
                unlinked=c.execute('''SELECT id FROM negocio_ventas WHERE seller_id=? AND estado='paid'
                  AND fecha BETWEEN ? AND ? AND envio_id='' ORDER BY fecha DESC,id DESC LIMIT 50 OFFSET ?''',
                  (ml['get']('seller'),start,end,(page-1)*50)).fetchall()
            if not rows and not unlinked:raise ValueError('No hay ventas pagadas con envío en esta página.')
            with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=0):
                with ml['state_db']() as c:
                    for row in rows:queue('etiqueta',row['envio_id'],c)
                    for row in unlinked:queue('vincular_envio',row['id'],c)
            flash(f'Agendé revisar {len(rows)} envíos y buscar el envío de {len(unlinked)} ventas. Actualiza la vista en unos segundos.','success')
        except TimeoutError:
            flash('Hay una sincronización de Mercado Libre en curso. Espera y vuelve a intentarlo.','error')
        except ValueError as e:
            flash(str(e) or 'Revisa las fechas.','error')
        return redirect(url_for('reportes.labels_page',desde=request.form.get('desde',''),hasta=request.form.get('hasta',''),pagina=label_page_number(request.form.get('pagina'))))

    @bp.post('/admin/reportes/etiquetas/imprimir')
    @private
    def labels_print():
        try:
            start=day(request.form.get('desde',''));end=day(request.form.get('hasta',''))
            selected=list(dict.fromkeys(request.form.getlist('shipment_ids')))
            if start>end:raise ValueError('Revisa las fechas del período.')
            if not 1<=len(selected)<=50 or any(not re.fullmatch(r'[0-9]{1,25}',ship) for ship in selected):
                raise ValueError('Selecciona entre 1 y 50 etiquetas válidas.')
            seller=ml['get']('seller')
            if not seller or not ml['get']('refresh'):raise ValueError('Conecta primero tu cuenta de Mercado Libre.')
            marks=','.join('?' for _ in selected)
            with db() as c:
                owned={r['envio_id'] for r in c.execute(f'''SELECT DISTINCT envio_id FROM negocio_ventas
                  WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? AND envio_id IN ({marks})''',
                  (seller,start,end,*selected))}
            if owned!=set(selected):raise ValueError('Uno de los envíos no pertenece a las ventas pagadas de este período.')
            with ml['state_db']() as c:
                cached={}
                for ship in selected:
                    row=c.execute('SELECT valor FROM estado WHERE clave=?',(f'etiqueta:{seller}:{ship}',)).fetchone()
                    if row:
                        try:cached[ship]=json.loads(row['valor'])
                        except (TypeError,ValueError):pass
            stale=[];not_ready=[]
            for ship in selected:
                info=cached.get(ship)
                if not isinstance(info,dict):
                    stale.append(ship);continue
                try:age=(datetime.now(timezone.utc)-datetime.fromisoformat(info.get('updated',''))).total_seconds()
                except (ValueError,TypeError):age=901
                if not 0<=age<=900:
                    stale.append(ship)
                elif not info.get('can_print'):
                    not_ready.append(f"{ship} ({info.get('reason','estado no disponible')})")
            if stale:raise ValueError('Actualiza primero el estado de estas etiquetas: '+', '.join(stale[:8])+'.')
            if not_ready:raise ValueError('No se imprimieron porque aún no están listas: '+'; '.join(not_ready[:5])+'.')
            pdf=download_shipment_labels(selected,ml['access_token']())
            with ml['state_db']() as c:
                for ship in selected:
                    c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(f'etiqueta_pdf:{seller}:{ship}',datetime.now(timezone.utc).isoformat()))
                    try:queue('etiqueta',ship,c)
                    except ValueError:pass  # El PDF sigue disponible si la cola está llena.
            filename='etiquetas_mercado_libre_'+datetime.now(ZONE).strftime('%Y%m%d_%H%M')+'.pdf'
            return send_file(io.BytesIO(pdf),mimetype='application/pdf',as_attachment=False,download_name=filename,max_age=0)
        except (ValueError,MeliError) as e:
            flash(str(e) or 'No se pudo generar el PDF de etiquetas.','error')
            return redirect(url_for('reportes.labels_page',desde=request.form.get('desde',''),hasta=request.form.get('hasta','')))

    @bp.post('/admin/reportes/importar')
    @private
    def sync():
        try:
            start=day(request.form.get('desde','')); end=day(request.form.get('hasta',''))
            if start>end or (date.fromisoformat(end)-date.fromisoformat(start)).days>366: raise ValueError('Importa un máximo de 366 días por vez.')
            if not ml['get']('refresh'): raise ValueError('Conecta tu cuenta de Mercado Libre primero.')
            # La petición web solo agenda. La API se consulta fuera de esta respuesta.
            try:
                with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=0):
                    start_scan(start,end)
                    with ml['state_db']() as c: c.execute("UPDATE reportes_pendientes SET proximo=0,intentos=0,error='' ")
            except TimeoutError:
                raise ValueError('Hay una sincronización en curso. Espera unos segundos y vuelve a solicitar la importación.')
            flash('Importación de ventas solicitada. Se procesa en segundo plano.','success')
        except ValueError as e: flash(str(e) or 'Revisa las fechas.','error')
        return redirect(url_for('reportes.dashboard'))

    @bp.post('/admin/reportes/envios/actualizar')
    @private
    def shipping_sync():
        try:
            start=day(request.form.get('desde',''));end=day(request.form.get('hasta',''))
            if start>end:raise ValueError('Revisa las fechas del período.')
            if not ml['get']('refresh'):raise ValueError('Conecta primero tu cuenta de Mercado Libre.')
            try:
                with StorageLock(data/'.mercadolibre_operation.lock').acquire(timeout=0):
                    with db() as c:
                        shipments=c.execute("SELECT DISTINCT envio_id FROM negocio_ventas WHERE seller_id=? AND estado='paid' AND fecha BETWEEN ? AND ? AND envio_id!=''",(ml['get']('seller'),start,end)).fetchall()
                    with ml['state_db']() as c:
                        for row in shipments:queue('envio',row['envio_id'],c)
            except TimeoutError:
                raise ValueError('Hay una sincronización en curso. Espera unos segundos y reintenta.')
            flash(f'Actualización solicitada para {len(shipments)} envíos del período. Se consultarán sus cargos en Mercado Libre.','success')
        except ValueError as e:
            flash(str(e),'error');return redirect(url_for('reportes.dashboard'))
        return redirect(url_for('reportes.dashboard',desde=start,hasta=end))

    @bp.route('/admin/costos',methods=['GET','POST'])
    @private
    def costs_page():
        seller=ml['get']('seller')
        start,end=period()
        selection=request.args.get('producto','')
        if request.method=='POST':
            try:
                selection=request.form.get('producto','')
                if '|' not in selection: raise ValueError('Selecciona un producto válido.')
                item,variant=selection.split('|',1)
                value=money(request.form.get('costo',''))
                mode=request.form.get('aplicar','no')
                if mode not in ('si','no','periodo'):raise ValueError('Selecciona cómo aplicar el costo.')
                start=day(request.form.get('desde') or start);end=day(request.form.get('hasta') or end)
                if start>end:raise ValueError('La fecha inicial debe ser anterior o igual a la final.')
                if not seller or not re.fullmatch(r'MLC[0-9]{6,20}',item) or (variant and not re.fullmatch(r'[0-9]{1,25}',variant)): raise ValueError('Selecciona un producto válido.')
                with db() as c:
                    known=c.execute('SELECT 1 FROM catalogo_ml_items WHERE seller_id=? AND item_id=? UNION SELECT 1 FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id WHERE v.seller_id=? AND l.item_id=? LIMIT 1',(seller,item,seller,item)).fetchone()
                    if not known: raise ValueError('Producto no encontrado en esta cuenta.')
                    c.execute('INSERT OR REPLACE INTO negocio_costos VALUES (?,?,?,?)',(seller,item,variant,value))
                    updated=0
                    if mode!='no':
                        condition='item_id=?';params=[value,item]
                        if variant:condition+=' AND variante=?';params.append(variant)
                        if mode=='si':condition+=' AND costo IS NULL'
                        condition+=' AND venta_id IN (SELECT id FROM negocio_ventas WHERE seller_id=?';params.append(seller)
                        if mode=='periodo':condition+=' AND fecha BETWEEN ? AND ?';params.extend((start,end))
                        condition+=')'
                        updated=c.execute('UPDATE negocio_lineas SET costo=? WHERE '+condition,params).rowcount
                flash(f'Costo guardado. Se actualizaron {updated} líneas de ventas importadas. El dashboard y el Excel se recalculan al abrirlos.','success')
                if mode=='si' and not updated:
                    flash('No había ventas sin costo para esa selección. Para corregir un costo ya asignado, elige Corregir ventas del período.','success')
            except ValueError as e:
                flash(str(e),'error');start,end=period()
            return redirect(url_for('reportes.costs_page',producto=selection,desde=start,hasta=end))
        with db() as c:
            options=c.execute('''WITH source AS (
              SELECT l.item_id,l.variante,l.nombre FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id WHERE v.seller_id=?
              UNION ALL SELECT i.item_id,'' variante,p.nombre FROM catalogo_ml_items i JOIN catalogo_productos p ON p.id=i.producto_id WHERE i.seller_id=?)
              SELECT item_id,variante,MAX(nombre) nombre FROM (SELECT * FROM source UNION ALL SELECT item_id,'' variante,nombre FROM source)
              GROUP BY item_id,variante ORDER BY nombre,item_id,variante''',(seller,seller)).fetchall()
            costs=c.execute('SELECT * FROM negocio_costos WHERE seller_id=? ORDER BY item_id,variante',(seller,)).fetchall()
            valid={r['item_id']+'|'+r['variante'] for r in options}
            if selection not in valid:selection=options[0]['item_id']+'|'+options[0]['variante'] if options else ''
            saved=next((r for r in costs if r['item_id']+'|'+r['variante']==selection),None)
            cost_value=format(Decimal(saved['costo'])/100,'f') if saved else ''
            cost_values={r['item_id']+'|'+r['variante']:format(Decimal(r['costo'])/100,'f') for r in costs}
        return render_template('costos.html',options=options,costs=costs,selection=selection,cost_value=cost_value,cost_values=cost_values,desde=start,hasta=end)

    @bp.route('/admin/gastos',methods=['GET','POST'])
    @private
    def expenses_page():
        if request.method=='POST':
            try:
                fecha=day(request.form.get('fecha','')); category=request.form.get('categoria',''); description=request.form.get('descripcion','').strip()[:250]
                amount=money(request.form.get('monto',''))
                if category not in GASTOS or amount<=0 or not description: raise ValueError('Completa fecha, categoría, descripción y monto positivo.')
                with db() as c: c.execute('INSERT INTO negocio_gastos(fecha,categoria,descripcion,monto) VALUES (?,?,?,?)',(fecha,category,description,amount))
                flash('Gasto registrado.','success')
            except ValueError as e: flash(str(e) or 'Fecha no válida.','error')
            return redirect(url_for('reportes.expenses_page'))
        start,end=period()
        return render_template('gastos.html',desde=start,hasta=end,today=datetime.now(ZONE).date().isoformat(),categories=GASTOS,r=report(start,end))

    @bp.post('/admin/gastos/<int:expense_id>/eliminar')
    @private
    def remove_expense(expense_id):
        with db() as c: c.execute('DELETE FROM negocio_gastos WHERE id=?',(expense_id,))
        flash('Gasto eliminado.','success')
        return redirect(url_for('reportes.expenses_page'))

    def safe_csv(value):
        if isinstance(value,(int,Decimal)):
            return str(value)
        text=str(value if value is not None else '')
        return "'"+text if text.lstrip().startswith(('=','+','-','@')) else text

    @bp.get('/admin/reportes/descargar/<kind>')
    @private
    def export(kind):
        start,end=period(); r=report(start,end)
        if kind=='ventas':
            header=('Venta','Fecha Chile','Estado','Moneda','Venta CLP','Comisión CLP','Comisión efectiva %','Modalidad','Envío ID','Cliente pagó envío completo CLP','Tu cargo de envío asignado CLP','Bonificación Flex asignada CLP','Repartidor asignado CLP','Neto operativo estimado CLP','Costo producto CLP','Resultado con bonificaciones Flex CLP','Despacho total CLP','Ganancia venta menos comisión despacho y mercadería CLP')
            def pesos(value):return '' if value is None else Decimal(value)/100
            rows=[(s['id'],s['fecha'],s['estado'],'CLP',pesos(s['total']),pesos(s['comision']),s['comision_pct'],s['tipo'],s['envio_id'],pesos(s['envio_cliente']),pesos(s['envio_vendedor']),pesos(s['flex_credit']),pesos(s['repartidor']),pesos(s['neto_estimado']),pesos(s['costo_producto']) if not s['unidades_sin_costo'] else '',pesos(s['ganancia']),pesos(s['despacho']),pesos(s['ganancia_venta'])) for s in r['sale_details']]
        elif kind=='gastos':
            header=('Fecha','Categoría','Descripción','Monto CLP'); rows=[(s['fecha'],s['categoria'],s['descripcion'],Decimal(s['monto'])/100) for s in r['expenses']]
        elif kind=='productos':
            header=('Publicación','Variante','Producto','Unidades pagadas','Importe líneas CLP'); rows=[(s['item_id'],s['variante'],s['nombre'],s['unidades'],Decimal(s['importe'])/100) for s in r['top']]
            # Exportar todas las líneas agrupadas, sin el límite visual de 20 productos.
            with db() as c:
                rows=[(s[0],s[1],s[2],s[3],Decimal(s[4])/100) for s in c.execute('''SELECT l.item_id,l.variante,MAX(l.nombre),SUM(l.cantidad),SUM(l.cantidad*l.precio)
                  FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id WHERE v.seller_id=? AND v.fecha BETWEEN ? AND ? AND v.estado='paid'
                  GROUP BY l.item_id,l.variante ORDER BY SUM(l.cantidad) DESC''',(ml['get']('seller'),start,end))]
        elif kind=='resumen':
            header=('Concepto','Valor CLP o cantidad'); rows=[('Ventas pagadas',Decimal(r['gross'])/100),('Comisiones conocidas',Decimal(r['fees'])/100),('Mercadería con costo asignado',Decimal(r['costs'])/100),('Envíos ML conocidos',Decimal(r['regular_shipping'])/100),('Repartidor Flex conocido',Decimal(r['carrier'])/100),('Bonificación Flex neta registrada',Decimal(r['flex_credit'])/100),('Gastos',Decimal(r['expense'])/100),('Resultado estimado','INCOMPLETO' if r['result'] is None else Decimal(r['result'])/100),('Unidades sin costo',r['missing_cost']),('Ventas sin comisión',r['missing_fees']),('Envíos sin costo',r['missing_ship']),('Flex incompletos',r['missing_flex'])]
            rows.extend([('Despacho total conocido',Decimal(r['shipping'])/100),('Ganancia de las ventas antes de bonificaciones y gastos','PENDIENTE' if r['profit'] is None else Decimal(r['profit'])/100)])
        else: abort(404)
        stream=io.StringIO(newline=''); writer=csv.writer(stream,delimiter=';'); writer.writerow(header)
        writer.writerows([[safe_csv(v) for v in row] for row in rows])
        return Response('\ufeff'+stream.getvalue(),mimetype='text/csv',headers={'Content-Disposition':f'attachment; filename="{kind}_{start}_{end}.csv"'})

    @bp.get('/admin/reportes/excel')
    @private
    def export_excel():
        from tienda.excel_reportes import build_excel, MIME
        start,end=period()
        content=build_excel(report(start,end),start,end,ml['get']('seller'))
        return Response(content,mimetype=MIME,headers={'Content-Disposition':f'attachment; filename="ventas_{start}_{end}.xlsx"'})

    def record(kind,product_id,detail):
        if session.get('admin') or request.method!='GET': return
        ua=request.headers.get('User-Agent','').lower()
        if any(x in ua for x in ('bot','spider','crawler','headless','preview','facebookexternalhit')): return
        now=time.monotonic(); detail=detail[:250]
        fingerprint=hashlib.sha256((request.remote_addr or '').encode()+ua.encode()).hexdigest()
        key=(fingerprint,kind,product_id,detail)
        # Conteos aproximados. No persistimos IPs, cookies de seguimiento ni identificadores personales.
        with recent_guard:
            if now-recent.get(key,float('-inf'))< (10 if kind in ('ml','wa') else 60): return
            recent[key]=now; recent.move_to_end(key)
            while len(recent)>5000: recent.popitem(last=False)
        today=datetime.now(ZONE).date().isoformat(); metric_key=hashlib.sha256(f'{today}|{kind}|{product_id}|{detail}'.encode()).hexdigest()
        try:
            with StorageLock(data/'.catalogo.lock').acquire(timeout=0.05):
                with closing(sqlite3.connect(app.config['DATABASE'],timeout=0.1)) as c, c:
                    c.execute('''INSERT INTO catalogo_metricas VALUES (?,?,?,?,?,1) ON CONFLICT(clave) DO UPDATE SET cantidad=cantidad+1''',(metric_key,today,kind,product_id,detail))
        except (OSError,sqlite3.Error,TimeoutError): pass  # La navegación nunca depende de las métricas.

    @app.after_request
    def measure(response):
        if response.status_code!=200: return response
        if request.endpoint=='product':
            pid=request.view_args['product_id']
            with db() as c: p=c.execute('SELECT nombre FROM catalogo_productos WHERE id=?',(pid,)).fetchone()
            if p: record('visita',pid,p[0])
        elif request.endpoint=='catalog':
            term=' '.join(request.args.get('q','').strip().casefold().split())[:100]
            if term: record('busqueda',0,term)
        return response

    @bp.get('/ir/<int:product_id>/<channel>')
    @limiter.limit('120 per minute')
    def outbound(product_id,channel):
        with db() as c: p=c.execute('SELECT * FROM catalogo_productos WHERE id=? AND activo=1',(product_id,)).fetchone()
        if not p or channel not in ('ml','wa'): abort(404)
        target=p['enlace_ml'] if channel=='ml' else wa_link(p)
        if not target: abort(404)
        parts=urlsplit(target)
        allowed=(parts.scheme=='https' and not parts.username and not parts.password and parts.port in (None,443) and
          ((channel=='wa' and parts.hostname=='wa.me') or (channel=='ml' and (parts.hostname in ('mercadolibre.cl','mercadolibre.com') or (parts.hostname or '').endswith('.mercadolibre.cl')))))
        if not allowed: abort(400)
        record(channel,product_id,p['nombre'])
        response=redirect(target); response.headers['Cache-Control']='no-store'
        return response

    from tienda.desglose_envios import install as install_shipping
    shipping_features=install_shipping(app,db,ml,queue,money,bp,private,period,lambda *a,**kw:api_request(*a,**kw))
    import_shipping=shipping_features['import_shipping']

    def save_label_status(seller,ship,shipment):
        origin=shipment.get('origin') or {}
        sender_ids=[str(value) for value in (shipment.get('sender_id'),origin.get('sender_id') if isinstance(origin,dict) else None) if value is not None]
        if str(shipment.get('id'))!=ship or not sender_ids or any(value!=seller for value in sender_ids):
            raise ValueError('El envío no pertenece al vendedor conectado.')
        logistics=shipment.get('logistic') or {}
        mode=str(shipment.get('mode') or (logistics.get('mode') if isinstance(logistics,dict) else '') or '')
        logistic_type=str(shipment.get('logistic_type') or (logistics.get('type') if isinstance(logistics,dict) else '') or '')
        status=str(shipment.get('status') or '')
        substatus=str(shipment.get('substatus') or '')
        allowed_types={'drop_off','xd_drop_off','cross_docking','self_service'}
        can_print=(mode=='me2' and logistic_type in allowed_types and status=='ready_to_ship' and substatus in ('ready_to_print','printed'))
        if logistic_type=='fulfillment': reason='Full: Mercado Libre prepara la etiqueta.'
        elif mode!='me2' or logistic_type not in allowed_types: reason='Esta modalidad no admite imprimir la etiqueta desde el catálogo.'
        elif status!='ready_to_ship': reason='El envío todavía no está listo para despachar.'
        elif substatus not in ('ready_to_print','printed'): reason='Mercado Libre todavía no liberó la etiqueta.'
        elif substatus=='printed': reason='Etiqueta ya impresa; se puede reimprimir.'
        else: reason='Lista para imprimir.'
        lead=shipment.get('lead_time') or shipment.get('shipping_option') or {}
        if not isinstance(lead,dict):lead={}
        buffering=shipment.get('buffering') or lead.get('buffering') or {}
        handling=lead.get('estimated_handling_limit') or {}
        details={'date_first_printed':shipment.get('date_first_printed'),'id':ship,'mode':mode,'logistic_type':logistic_type,'status':status,'substatus':substatus,
          'can_print':can_print,'reason':reason,'buffering_date':buffering.get('date') if isinstance(buffering,dict) else None,
          'handling_limit':handling.get('date') if isinstance(handling,dict) else None,
          'updated':datetime.now(timezone.utc).isoformat(timespec='seconds')}
        with ml['state_db']() as c:
            c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',(f'etiqueta:{seller}:{ship}',json.dumps(details,ensure_ascii=False)))
        return details

    def inspect_label(ship):
        seller=ml['get']('seller');token=ml['access_token']()
        shipment=api_request('/shipments/'+ship,token,extra_headers={'x-format-new':'true'})
        return save_label_status(seller,ship,shipment)

    def refresh_label_status(ship):
        if not re.fullmatch(r'[0-9]{1,25}',ship): raise ValueError('Identificador de envío no válido.')
        inspect_label(ship)

    from tienda.publicaciones import install as install_publications
    publication_features=install_publications(app,db,ml,queue,bp,private,period,lambda *a,**kw:api_request(*a,**kw))
    app.register_blueprint(bp)
    app.extensions['reportes']={'tick':tick,'notification':notification,'import_order':import_order,'import_shipping':import_shipping,'import_billing':shipping_features['import_billing'],'start_scan':start_scan,'report':report,'queue':queue}
