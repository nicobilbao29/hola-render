"""Clasificación local de publicaciones. No modifica categorías en Mercado Libre."""
import re
import sqlite3
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from flask import Blueprint, flash, redirect, render_template, request, url_for
from tienda.mercadolibre import MeliError, api_request

COLUMNS=('item_id','seller_id','auto_categoria_id','manual','categoria_ml','ruta_ml','origen','actualizado')
SCHEMA='''CREATE TABLE IF NOT EXISTS catalogo_ml_clasificacion (
 item_id TEXT PRIMARY KEY,seller_id TEXT NOT NULL,auto_categoria_id INTEGER NOT NULL,
 manual INTEGER NOT NULL DEFAULT 0,categoria_ml TEXT NOT NULL DEFAULT '',ruta_ml TEXT NOT NULL DEFAULT '',
 origen TEXT NOT NULL,actualizado TEXT NOT NULL);'''
GENERIC={'mercado libre','por clasificar'}


# Reglas de siempre: en este orden, la primera que calza gana (así "Chaqueta tipo bolero" sigue en Boleros).
# (palabras del título, palabras que además debe tener, categoría)
REGLAS=[
 (r'capas?',r'medieval\w*|miedeval\w*|viking\w*|caballer\w*|templari\w*','Capas medievales'),
 (r'trajes?|conjuntos?|disfraces?|disfraz|vestidos?',r'huas[oa]s?|haus[oa]s?','Trajes de huaso y huasa'),
 (r'disfraz|disfraces|difraces',None,'Disfraces'),
 (r'vestidos?',r'nina|ninas|infantil\w*|bebe\w*','Vestidos de niña'),
 (r'conjuntos?',r'nino|ninos|infantil\w*|bebe\w*','Conjuntos de niño'),
 (r'sombreros?|gorros?',r'texan\w*|vaquer\w*|cowboy','Sombreros texanos'),
 (r'poleron(?:es)?',r'unisex','Polerones unisex'),
 (r'poleron(?:es)?',None,'Polerones'),
 (r'poleras?',r'mangas?\s+largas?','Poleras manga larga'),
 (r'poleras?|camisetas?',r'unisex','Poleras unisex'),
 (r'boleros?|boloeros?',None,'Boleros elegantes'),
 (r'blazers?',None,'Blazers'),
 (r'chal|chales|estolas?',None,'Chales de fiesta'),
 (r'ponchos?',None,'Ponchos'),
 (r'blusas?',None,'Blusas'),
 (r'vestidos?',None,'Vestidos'),
 (r'gorros?',None,'Gorros'),
 (r'sombreros?',None,'Sombreros'),
 (r'poleras?|camisetas?',None,'Poleras'),
 (r'rompecabezas|rompecanbezas|puzzles?',None,'Rompecabezas'),
 (r'juegos?|pjuego',None,'Juegos'),
]
# Para lo que antes quedaba "Por clasificar". Si calzan varias, gana la palabra que aparece primero
# en el título ("Peluche calienta manos y manta" es un peluche).
NUEVAS=[
 (r'set|corralera|espuelas?|mantas?',r'huas[oa]s?|corralera|espuelas?','Trajes de huaso y huasa'),
 (r'corsaria|play ?boy|conejita',None,'Disfraces'),
 (r'navide\w*|navidad',None,'Navidad'),
 (r'buzos?',r'nino|ninos','Conjuntos de niño'),
 (r'conjuntos?',None,'Conjuntos'),
 (r'peluches?|autos?|camionetas?|control remoto|carrusel|carpa|pizarra|didactic\w*|ordenador|bisuteria|arco de futbol|saco de dormir|juguetes?',None,'Juguetes'),
 (r'capas?|ruanas?|tunicas?',None,'Capas y ruanas'),
 (r'cardigan\w*|cardinan\w*|sweaters?|chalecos?',None,'Sweaters, cárdigans y chalecos'),
 (r'chaquetas?|abrigos?|tapados?|parkas?|echarpes?',None,'Chaquetas y abrigos'),
 (r'bluson(?:es)?',None,'Blusas'),
 (r'camisas?',None,'Camisas'),
 (r'pantalon(?:es)?|faldas?|shorts?|pareos?',None,'Pantalones y faldas'),
 (r'corset\w*|tops?|body|enteritos?|mallas? elegantes?',None,'Tops, corsets y enteritos'),
 (r'pelucas?|extensi\w*|cortina cabello|cabello|mono',None,'Pelucas y cabello'),
 (r'jockey|orejeras?',None,'Gorros'),
 (r'cintillos?|cinturon(?:es)?|medias|alas|kits?|guantes|varita|mascaras?',None,'Accesorios'),
 (r'cartas|oraculo|tarot',None,'Juegos'),
 (r'mantas?|cubrecamas?|fundas?|caminos? de mesa|espejos?|vitrinas?|cortinas?|incienso',None,'Hogar'),
 (r'aceites?|exfoliante|exofoliante|masajeador\w*|capsulas',None,'Belleza y bienestar'),
 (r'parlantes?|celular\w*|amplificador\w*',None,'Tecnología'),
]


def normalize(value):
    return ' '.join(''.join(ch for ch in unicodedata.normalize('NFKD',str(value or '').casefold()) if not unicodedata.combining(ch)).split())


def _calza(texto,palabras,ademas):
    m=re.search(rf'\b(?:{palabras})\b',texto)
    return m if m and (not ademas or re.search(rf'\b(?:{ademas})\b',texto)) else None


def classify(title,path=''):
    """Por el título; si no calza, por la ruta de categorías de ML; si tampoco, la última categoría de ML."""
    for texto in (normalize(title),normalize(path)):
        if not texto:continue
        for palabras,ademas,etiqueta in REGLAS:
            if _calza(texto,palabras,ademas):return etiqueta
        candidatos=[]
        for orden,(palabras,ademas,etiqueta) in enumerate(NUEVAS):
            if m:=_calza(texto,palabras,ademas):
                if ademas:return etiqueta
                candidatos.append((m.start(),orden,etiqueta))
        if candidatos:return min(candidatos)[2]
    hoja=str(path or '').split('>')[-1].strip()
    return hoja[:60] if hoja else 'Por clasificar'


GENERICAS={'otros','otras','otro','otra','otros tipos'}


def etiqueta_ml(ruta):
    """La categoría de Mercado Libre: su último nivel ("Ropa > Blusas" -> "Blusas"); si es "Otros", el anterior."""
    partes=[p.strip() for p in str(ruta or '').split('>') if p.strip()]
    while len(partes)>1 and normalize(partes[-1]) in GENERICAS:partes.pop()
    return partes[-1][:60] if partes else ''


def install(app,db,private):
    ml=app.extensions['mercadolibre']
    with db() as c:c.executescript(SCHEMA)
    with ml['state_db']() as c:c.execute('CREATE TABLE IF NOT EXISTS categorias_cache(id TEXT PRIMARY KEY,ruta TEXT NOT NULL,actualizado REAL NOT NULL)')

    def ruta_de(category_id,token):
        """Ruta de la categoría en ML ("Ropa > Blusas"), guardada 7 días para no repetir llamadas."""
        if not re.fullmatch(r'MLC[0-9]{1,20}',category_id or ''):return ''
        with ml['state_db']() as c:cached=c.execute('SELECT * FROM categorias_cache WHERE id=?',(category_id,)).fetchone()
        if cached and cached['actualizado']>time.time()-7*86400:return cached['ruta']
        try:
            value=api_request('/categories/'+category_id,token)
        except (MeliError,sqlite3.Error,TimeoutError):
            return cached['ruta'] if cached else ''  # sin conexión: se usa la última conocida o el título
        if value.get('id')!=category_id:return ''
        names=[r.get('name','') for r in value.get('path_from_root',[]) if isinstance(r,dict)]
        ruta=(' > '.join(n for n in names if isinstance(n,str)) or str(value.get('name','')))[:1000]
        with ml['state_db']() as c:c.execute('INSERT OR REPLACE INTO categorias_cache VALUES (?,?,?)',(category_id,ruta,time.time()))
        return ruta

    def prepare(item,token):
        # Las categorías del catálogo son las mismas de Mercado Libre; el título solo sirve si ML no responde.
        category_id=str(item.get('category_id',''))
        if not re.fullmatch(r'MLC[0-9]{1,20}',category_id):category_id=''
        ruta=ruta_de(category_id,token) if category_id else ''
        label=etiqueta_ml(ruta)
        origin='mercadolibre' if label else 'titulo'
        if not label:label=classify(str(item.get('title','')))
        if label=='Por clasificar':origin='pendiente'
        return {'label':label,'categoria_ml':category_id,'ruta_ml':ruta,'origen':origin}

    def eligible(c,item_id,current_name,current_id):
        state=c.execute('SELECT * FROM catalogo_ml_clasificacion WHERE item_id=?',(item_id,)).fetchone()
        if state:
            return not state['manual'] and state['auto_categoria_id']==current_id
        return normalize(current_name) in GENERIC

    def apply(c,product_id,item_id,seller,proposal):
        current=c.execute('SELECT p.categoria_id,c.nombre FROM catalogo_productos p JOIN catalogo_categorias c ON c.id=p.categoria_id WHERE p.id=?',(product_id,)).fetchone()
        if not current or not eligible(c,item_id,current['nombre'],current['categoria_id']):return False
        # Si un administrador renombró la categoría automática se respeta su nombre.
        state=c.execute('SELECT * FROM catalogo_ml_clasificacion WHERE item_id=?',(item_id,)).fetchone()
        if state and state['origen']=='manual':return False
        label=proposal['label']
        c.execute('INSERT OR IGNORE INTO catalogo_categorias(nombre) VALUES (?)',(label,))
        cat=c.execute('SELECT id FROM catalogo_categorias WHERE nombre=? COLLATE NOCASE',(label,)).fetchone()[0]
        changed=cat!=current['categoria_id']
        c.execute('UPDATE catalogo_productos SET categoria_id=? WHERE id=?',(cat,product_id))
        c.execute('''INSERT INTO catalogo_ml_clasificacion VALUES (?,?,?,0,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET
          seller_id=excluded.seller_id,auto_categoria_id=excluded.auto_categoria_id,manual=0,categoria_ml=excluded.categoria_ml,
          ruta_ml=excluded.ruta_ml,origen=excluded.origen,actualizado=excluded.actualizado''',
          (item_id,seller,cat,proposal['categoria_ml'],proposal['ruta_ml'],proposal['origen'],datetime.now(timezone.utc).isoformat(timespec='seconds')))
        return changed

    def mark_manual(c,product_id):
        r=c.execute('SELECT i.item_id,i.seller_id,p.categoria_id FROM catalogo_ml_items i JOIN catalogo_productos p ON p.id=i.producto_id WHERE p.id=?',(product_id,)).fetchone()
        if r:c.execute('''INSERT INTO catalogo_ml_clasificacion VALUES (?,?,?,1,'','','manual',?) ON CONFLICT(item_id) DO UPDATE SET manual=1,origen='manual',actualizado=excluded.actualizado''',(r['item_id'],r['seller_id'],r['categoria_id'],datetime.now(timezone.utc).isoformat(timespec='seconds')))

    def plan(c):
        rows=c.execute('''SELECT i.item_id,i.seller_id,p.id,p.nombre,p.categoria_id,c.nombre actual,COALESCE(a.ruta_ml,'') ruta_ml,COALESCE(a.categoria_ml,'') categoria_ml
          FROM catalogo_ml_items i JOIN catalogo_productos p ON p.id=i.producto_id JOIN catalogo_categorias c ON c.id=p.categoria_id
          LEFT JOIN catalogo_ml_clasificacion a ON a.item_id=i.item_id WHERE i.seller_id=? ORDER BY p.id''',(ml['get']('seller'),)).fetchall()
        result=[];manual=0;token=None;consultas=40  # máximo de categorías nuevas a preguntar a ML por carga
        for r in rows:
            if not eligible(c,r['item_id'],r['actual'],r['categoria_id']):manual+=1;continue
            ruta=r['ruta_ml']
            if not ruta and r['categoria_ml']:
                with ml['state_db']() as cc:en_cache=cc.execute('SELECT 1 FROM categorias_cache WHERE id=?',(r['categoria_ml'],)).fetchone()
                if en_cache or consultas>0:
                    consultas-=0 if en_cache else 1
                    try:token=token or ml['access_token']()
                    except MeliError:token=''
                    ruta=ruta_de(r['categoria_ml'],token) if token else ''
            label=etiqueta_ml(ruta)
            origen='mercadolibre' if label else 'titulo'
            if not label:label=classify(r['nombre'])
            result.append({**dict(r),'ruta_ml':ruta,'label':label,'origen':origen if label!='Por clasificar' else 'pendiente'})
        return result,manual

    bp=Blueprint('clasificacion',__name__)
    @bp.route('/admin/categorias/automaticas',methods=['GET','POST'])
    @private
    def automatic():
        with db() as c:
            plans,manual=plan(c)
            if request.method=='POST':
                changed=0
                for r in plans:changed+=apply(c,r['id'],r['item_id'],r['seller_id'],r)
        if request.method=='POST':
            flash(f'Clasificación terminada: {changed} productos cambiaron de categoría. Se conservaron {manual} categorías manuales. Revisa los productos Por clasificar.','success')
            return redirect(url_for('clasificacion.automatic'))
        counts=Counter(r['label'] for r in plans)
        esperando=sum(1 for r in plans if r['categoria_ml'] and not r['ruta_ml'])
        return render_template('clasificacion.html',plans=plans[:100],total=len(plans),counts=sorted(counts.items()),manual=manual,esperando=esperando)

    app.register_blueprint(bp)
    app.extensions['clasificacion']={'prepare':prepare,'apply':apply,'mark_manual':mark_manual}
