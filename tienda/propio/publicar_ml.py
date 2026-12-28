"""Publica en Mercado Libre un producto del inventario (sin tallas/variaciones).

Pasos: sugerir categoría -> pedir sus atributos obligatorios -> validar (sin publicar) o publicar.
"""
import io
import json
import math
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener

from flask import current_app
from PIL import Image

from tienda import mercadolibre as meli
from tienda.editor_ml import upload_photo
from tienda.propio import config

TIPOS = [('gold_special', 'Clásica'), ('gold_pro', 'Premium')]
# Medidas del paquete: salen de la ficha del producto (alto/ancho/largo en cm, peso en g).
PAQUETE = [('SELLER_PACKAGE_HEIGHT', 'alto_cm', 'cm'), ('SELLER_PACKAGE_WIDTH', 'ancho_cm', 'cm'),
           ('SELLER_PACKAGE_LENGTH', 'largo_cm', 'cm'), ('SELLER_PACKAGE_WEIGHT', 'peso_g', 'g')]
GUIA = {'SIZE_GRID_ID', 'SIZE_GRID_ROW_ID'}  # guía de talles: ropa
PROPIOS = {'ITEM_CONDITION', 'SELLER_SKU'} | {a for a, _, _ in PAQUETE} | GUIA  # los llena la app
SIEMPRE = {'BRAND', 'MODEL', 'GTIN', 'EMPTY_GTIN_REASON'}  # se muestran aunque no sean obligatorios


class PublicarError(ValueError):
    pass


def _token():
    return current_app.extensions['mercadolibre']['access_token']()


def _ml(path, data=None, method=None):
    """Como api_request, pero si ML rechaza devuelve sus motivos (no contienen datos sensibles)."""
    headers = {'Accept': 'application/json', 'Authorization': 'Bearer ' + _token()}
    body = None
    if data is not None:
        body, headers['Content-Type'] = json.dumps(data).encode(), 'application/json'
    try:
        with build_opener(meli.SinRedirecciones()).open(Request(meli.API + path, data=body, headers=headers, method=method), timeout=20) as r:
            contenido = r.read(4 * 1024 * 1024)
            return json.loads(contenido) if contenido else {}
    except HTTPError as e:
        try:
            err = json.loads(e.read(200_000))
        except (ValueError, OSError):
            err = {}
        raise PublicarError(_mensajes(err) or f'Mercado Libre respondió HTTP {e.code}') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise PublicarError('No se pudo conectar con Mercado Libre. Reintenta en unos minutos.') from None


def _mensajes(err):
    """Todos los motivos que da ML, estén donde estén (cause, causes, errors...), sin repetir el mensaje general."""
    vistos = []

    def recorrer(x):
        if isinstance(x, dict):
            m = x.get('message')
            if isinstance(m, str) and m and m not in vistos:
                vistos.append(m)
            for k, v in x.items():
                if k != 'message':
                    recorrer(v)
        elif isinstance(x, list):
            for v in x:
                recorrer(v)
    recorrer(err)
    detalle = vistos[1:] if len(vistos) > 1 else vistos  # el primero suele ser "Chart validation errors found"
    return '\n'.join(detalle[:8])


def sugerir_categorias(titulo):
    res = _ml('/sites/MLC/domain_discovery/search?limit=4&q=' + quote(titulo[:120]))
    return [{'id': r['category_id'], 'nombre': r.get('category_name') or r['category_id'],
             'dominio': r.get('domain_name', '')} for r in res if isinstance(r, dict) and r.get('category_id')]


def nombre_categoria(cid):
    c = _ml('/categories/' + quote(cid))
    return ' › '.join(p['name'] for p in c.get('path_from_root') or []) or c.get('name', cid)


_CACHE = {}


def _atributos_ml(cid):
    """Atributos de la categoría según ML (se guardan 10 minutos: el formulario los pide varias veces)."""
    hit = _CACHE.get(cid)
    if not hit or hit[0] < time.time() - 600:
        hit = _CACHE[cid] = (time.time(), _ml('/categories/' + quote(cid) + '/attributes'))
    return hit[1]


def pide_guia(cid):
    return any(a.get('id') == 'SIZE_GRID_ID' for a in _atributos_ml(cid))


def resolver_guia(texto):
    """Acepta el N° de la guía o el código MLC de una publicación que ya la usa."""
    t = str(texto or '').strip().upper().replace('-', '')
    if t.startswith('MLC'):
        item = _ml(f'/items/{quote(t)}')
        gid = next((a.get('value_name') or a.get('value_id') for a in item.get('attributes') or []
                    if a.get('id') == 'SIZE_GRID_ID'), None)
        if not gid:
            raise PublicarError(f'La publicación {t} no tiene guía de talles')
        return str(gid)
    if not t.isdigit():
        raise PublicarError('Escribe el N° de la guía o el código MLC de una publicación tuya que la use')
    return t


def filas_guia(gid):
    """Tallas de una guía de talles: [(id_fila, 'S · 36'), ...]."""
    gid = resolver_guia(gid)
    g = _ml('/catalog/charts/' + gid)
    principal = g.get('main_attribute_id') or 'SIZE'
    filas = []
    for r in g.get('rows') or []:
        valores = {a.get('id'): ', '.join(v.get('name', '') for v in a.get('values') or []) for a in r.get('attributes') or []}
        nombre = valores.get(principal) or valores.get('SIZE') or r.get('id')
        extra = next((v for k, v in valores.items() if 'FILTRABLE' in str(k) and v and v != nombre), '')
        filas.append((str(r.get('id')), f'{nombre} · {extra}' if extra else str(nombre)))
    if not filas:
        raise PublicarError(f'La guía {gid} no tiene tallas o no es tuya')
    return filas


def atributos(cid):
    """Todos los atributos que el vendedor puede llenar en la categoría.

    'obligatorio': ML los exige (también los new_required, que pide al crear). 'principal': se muestran arriba
    (obligatorios, condicionales y marca/modelo/GTIN). Los demás son opcionales y van plegados en «Más datos».
    """
    salida = []
    for a in _atributos_ml(cid):
        tags = a.get('tags') or {}
        if a.get('id') in PROPIOS or tags.get('read_only') or tags.get('hidden') or tags.get('fixed'):
            continue
        obligatorio = bool(tags.get('required') or tags.get('catalog_required') or tags.get('new_required'))
        principal = obligatorio or bool(tags.get('conditional_required')) or a.get('id') in SIEMPRE  # el resto va a «Más datos»
        salida.append({'id': a['id'], 'nombre': a.get('name', a['id']), 'obligatorio': obligatorio, 'principal': principal,
                       'valores': [(v['id'], v['name']) for v in a.get('values') or [] if v.get('id')][:300],
                       'ayuda': (a.get('hint') or a.get('tooltip') or '')[:160],
                       'unidad': a.get('default_unit') or ''})
    return sorted(salida, key=lambda a: (not a['obligatorio'], not a['principal']))[:60]


def _foto_jpeg(ruta):
    # En la base va "fotos/abc.jpg" (o "fotos\\abc.jpg" si vino de Windows); el archivo está en RUTA_FOTOS/abc.jpg
    nombre = ruta.replace('\\', '/').rsplit('/', 1)[-1]
    with Image.open(config.RUTA_FOTOS / nombre) as im:
        b = io.BytesIO()
        im.convert('RGB').save(b, 'JPEG', quality=90)
        return b.getvalue()


def medida(v):
    try:
        n = float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def armar(p, f, cats):
    """Cuerpo del aviso desde el producto y el formulario. cats: atributos de la categoría."""
    precio = int(f.get('precio') or 0)
    cantidad = int(f.get('cantidad') or 0)
    if precio <= 0 or cantidad <= 0:
        raise PublicarError('Pon precio y cantidad mayores a 0')
    attrs = [{'id': 'SELLER_SKU', 'value_name': p['codigo']}]
    for attr, campo, unidad in PAQUETE:
        valor = medida(f.get(campo) or p.get(campo))
        if not valor:
            raise PublicarError('Mercado Libre pide las medidas del paquete: alto, ancho y largo (cm) y peso (g)')
        if unidad == 'g' and valor != int(valor):
            raise PublicarError(f'El peso va en gramos enteros (pusiste {valor:g}). Ej: medio kilo = 500')
        attrs.append({'id': attr, 'value_name': f'{math.ceil(valor)} {unidad}'})  # ML solo acepta enteros
    for a in cats:
        v = (f.get('attr_' + a['id']) or '').strip()
        if not v:
            continue
        # Si coincide con un valor de la lista de ML va su id; si no, el texto (ej. una marca que no está).
        vid = {n.lower(): i for i, n in a['valores']}.get(v.lower()) or (v if v in dict(a['valores']) else None)
        attrs.append({'id': a['id'], 'value_id': vid} if vid else {'id': a['id'], 'value_name': v})
    # Modelo "User Products" de ML: se manda family_name (nombre genérico) y ML arma el título solo.
    if f.get('guia'):
        if not f.get('guia_fila'):
            raise PublicarError('Elige la talla de la guía de talles')
        attrs += [{'id': 'SIZE_GRID_ID', 'value_name': resolver_guia(f['guia'])}, {'id': 'SIZE_GRID_ROW_ID', 'value_name': f['guia_fila']}]
    return {'family_name': f['titulo'].strip()[:60], 'category_id': f['categoria'], 'price': precio, 'currency_id': 'CLP',
            'available_quantity': cantidad, 'buying_mode': 'buy_it_now', 'condition': 'new',
            'listing_type_id': f.get('tipo') if f.get('tipo') in dict(TIPOS) else 'gold_special', 'attributes': attrs}


def _subir(fotos, maximo=10):
    if not fotos:
        raise PublicarError('Mercado Libre pide al menos una foto: agrégala en Productos')
    token = _token()
    return [{'id': upload_photo(_foto_jpeg(n), 'JPEG', token)} for n in fotos[:maximo]]


def validar(aviso, fotos):
    """ML revisa el aviso completo sin crearlo (solo sube la foto principal)."""
    _ml('/items/validate', {**aviso, 'pictures': _subir(fotos, 1)}, 'POST')


def publicar(aviso, fotos, descripcion):
    item = _ml('/items', {**aviso, 'pictures': _subir(fotos)}, 'POST')
    if descripcion.strip():
        try:
            _ml(f"/items/{item['id']}/description", {'plain_text': descripcion.strip()[:50000]}, 'POST')
        except PublicarError:
            pass  # la publicación ya existe; la descripción se puede agregar después en ML
    return item


# --- Crear una guía de talles (en Chile solo existen las personalizadas, SPECIFIC) ---
# Medidas del cuerpo de referencia (cm) para partir; el vendedor las ajusta antes de crear la guía.
TALLAS = ['XS', 'S', 'M', 'L', 'XL', 'XXL']
REFERENCIA = {
    'mujer': {'pecho': [80, 86, 92, 98, 104, 112], 'cintura': [62, 68, 74, 80, 86, 94], 'cadera': [88, 94, 100, 106, 112, 120]},
    'hombre': {'pecho': [86, 92, 98, 104, 110, 118], 'cintura': [70, 76, 82, 88, 94, 102], 'cadera': [86, 92, 98, 104, 110, 118]},
}


def dominio(cid, titulo):
    """Tipo de producto de ML para la categoría (ej. MLC-DRESSES -> DRESSES)."""
    for r in _ml('/sites/MLC/domain_discovery/search?limit=8&q=' + quote(titulo[:120])):
        if isinstance(r, dict) and r.get('category_id') == cid and r.get('domain_id'):
            return str(r['domain_id']).split('-', 1)[-1]
    raise PublicarError('No pude saber qué tipo de prenda es: escribe un nombre más claro (ej. "Vestido de fiesta mujer")')


def _atributos_en(x):
    """Busca atributos en cualquier parte de la respuesta de ML (su forma cambia según el endpoint)."""
    if isinstance(x, dict):
        if isinstance(x.get('id'), str) and re.fullmatch(r'[A-Z][A-Z0-9_]+', x['id']) and ('name' in x or 'tags' in x):
            yield x
        for v in x.values():
            yield from _atributos_en(v)
    elif isinstance(x, list):
        for v in x:
            yield from _atributos_en(v)


def _tags(a):
    t = a.get('tags') or []
    return {str(x) for x in t} if isinstance(t, list) else {k for k, v in t.items() if v}


PRENDA, CUERPO = 'CLOTHING_MEASURE', 'BODY_MEASURE'


def _clase(a):
    """PRENDA, CUERPO o '' (no es medida) para un atributo de la guía."""
    t, i = _tags(a), a['id']
    if PRENDA in t or i.startswith('GARMENT_'):
        return PRENDA
    if CUERPO in t or i.startswith('BODY_'):
        return CUERPO
    if a.get('value_type') == 'number_unit' and 'FOOT' not in i:
        return CUERPO  # medidas sin marca: ML las trata como del cuerpo
    return ''


def ficha_guia(dom, genero, tipo=PRENDA):
    """Columnas de la guía para ese tipo de prenda y género. tipo: medidas de la PRENDA (cada modelo las suyas) o del CUERPO."""
    spec = _ml(f'/domains/{quote(dom)}/technical_specs?section=grids',
               {'attributes': [{'id': 'GENDER', 'values': [{'id': genero[0], 'name': genero[1]}]}]}, 'POST')
    attrs = {}
    for a in _atributos_en(spec):
        attrs.setdefault(a['id'], a)
    candidatos = [i for i, a in attrs.items() if 'main_attribute_candidate' in _tags(a)]
    principal = 'SIZE' if 'SIZE' in candidatos or not candidatos else candidatos[0]
    generales = [i for i, a in attrs.items() if 'grid_filter' in _tags(a) and i not in ('GENDER', principal)]
    columnas = [{'id': principal, 'nombre': (attrs.get(principal) or {}).get('name') or 'Talla', 'obligatorio': True,
                 'valores': [], 'medida': False}]  # la talla va siempre, aunque ML no la nombre
    for i, a in attrs.items():
        t, clase = _tags(a), _clase(a)
        if i in generales or i in ('GENDER', principal, 'SIZE_GRID_ID', 'SIZE_GRID_ROW_ID') or (clase and clase != tipo):
            continue
        if 'required' in t or clase == tipo or 'FILTRABLE' in i:
            columnas.append({'id': i, 'nombre': a.get('name', i), 'obligatorio': 'required' in t,
                             'valores': [(v['id'], v['name']) for v in a.get('values') or [] if isinstance(v, dict) and v.get('id')],
                             'medida': clase == tipo})
    columnas = [columnas[0]] + sorted(columnas[1:], key=lambda c: not c['obligatorio'])[:12]
    crudo = '' if len(columnas) > 1 else json.dumps(spec, ensure_ascii=False)[:4000]  # para revisar qué mandó ML
    return {'principal': principal, 'generales': generales, 'columnas': columnas, 'crudo': crudo}


def referencia(columna, genero_nombre, fila, talla='', tipo=PRENDA):
    """Valor de partida de una celda. Prenda: solo la talla del producto en la primera fila (las medidas
    son de cada modelo y las pones tú). Cuerpo: tallas XS-XXL con medidas típicas de pecho/cintura/cadera."""
    es_talla = columna['id'] == 'SIZE' or 'TALL' in columna['nombre'].upper()
    if tipo == PRENDA:
        return talla if es_talla and fila == 0 else ''
    if es_talla:
        return TALLAS[fila]
    if not columna['medida']:
        return ''
    ref = REFERENCIA.get(normalizar_txt(genero_nombre), {})
    nombre = normalizar_txt(columna['nombre'])
    for parte, valores in ref.items():
        if parte in nombre or (parte == 'pecho' and 'busto' in nombre):
            return str(valores[fila] + (6 if 'hasta' in nombre else 0))
    return ''


def normalizar_txt(t):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD', str(t).casefold()) if not unicodedata.combining(c))


def crear_guia(dom, genero, nombre, ficha, filas, marca, tipo=PRENDA):
    """filas: [{id_columna: texto}]. Devuelve el N° de la guía creada."""
    cols = {c['id']: c for c in ficha['columnas']}

    def valor(c, texto):
        if c['valores']:
            vid = {n.lower(): i for i, n in c['valores']}.get(texto.lower())
            if not vid:
                raise PublicarError(f'«{texto}» no es válido en {c["nombre"]}: elige uno de la lista')
            return {'id': vid, 'name': texto}
        return {'name': f'{texto} cm' if c['medida'] and texto.replace(',', '.').replace('.', '', 1).isdigit() else texto}

    rows = []
    for fila in filas:
        if not (fila.get(ficha['principal']) or '').strip():
            continue  # fila vacía: esa talla no va
        attrs = []
        for cid, texto in fila.items():
            texto = (texto or '').strip()
            if cid in cols and texto:
                attrs.append({'id': cid, 'values': [valor(cols[cid], texto)]})
            elif cid in cols and cols[cid]['obligatorio']:
                raise PublicarError(f'Falta {cols[cid]["nombre"]} en la talla {fila[ficha["principal"]]}')
        rows.append({'attributes': attrs})
    if not rows:
        raise PublicarError('Agrega al menos una talla')
    if ficha.get('generales_listos'):  # copiada de otra guía: mismos atributos generales
        generales = ficha['generales_listos']
    else:
        generales = [{'id': 'GENDER', 'values': [{'id': genero[0], 'name': genero[1]}]}]
        if 'BRAND' in ficha['generales'] and marca:
            generales.append({'id': 'BRAND', 'values': [{'name': marca}]})
    g = _ml('/catalog/charts', {'names': {'MLC': nombre[:100]}, 'domain_id': dom, 'site_id': 'MLC',
                                'measure_type': tipo, 'attributes': generales,
                                'main_attribute': {'attributes': [{'site_id': 'MLC', 'id': ficha['principal']}]},
                                'rows': rows}, 'POST')
    if not g.get('id'):
        raise PublicarError('Mercado Libre no devolvió el número de la guía')
    return str(g['id'])


def guias_guardadas(ajustes_dict, cid):
    """Guías creadas antes en esta categoría: [(id, nombre)], para reusarlas en el mismo modelo."""
    try:
        todas = json.loads(ajustes_dict.get('guias') or '[]')
    except ValueError:
        todas = []
    return [(g['id'], g['nombre']) for g in todas if g.get('cat') == cid]


def recordar_guia(ajustes_dict, gid, nombre, cid):
    try:
        todas = json.loads(ajustes_dict.get('guias') or '[]')
    except ValueError:
        todas = []
    if not any(g.get('id') == gid for g in todas):
        todas.append({'id': gid, 'nombre': nombre[:80], 'cat': cid})
    return json.dumps(todas[-200:], ensure_ascii=False)


def plantilla(texto):
    """Usa una guía que ya existe (creada en ML) como base: mismas columnas, tipo de prenda y género.

    Devuelve (ficha, valores_iniciales, datos) donde datos = domain_id, measure_type y atributos generales.
    """
    gid = resolver_guia(texto)
    g = _ml('/catalog/charts/' + gid)
    principal = g.get('main_attribute_id') or 'SIZE'
    columnas, iniciales = {}, {}
    for i, r in enumerate(g.get('rows') or []):
        for a in r.get('attributes') or []:
            vals = [v for v in a.get('values') or [] if isinstance(v, dict)]
            c = columnas.setdefault(a['id'], {'id': a['id'], 'nombre': a.get('name') or a['id'], 'obligatorio': a['id'] == principal,
                                              'valores': [], 'medida': False})
            if vals:
                nombre = str(vals[0].get('name', ''))
                if re.fullmatch(r'[\d.,]+ ?cm', nombre):
                    c['medida'] = True
                    nombre = nombre.replace('cm', '').strip()
                elif vals[0].get('id') and (vals[0]['id'], nombre) not in c['valores']:
                    c['valores'].append((vals[0]['id'], nombre))
                iniciales[f"c_{i}_{a['id']}"] = nombre
    if principal not in columnas:
        raise PublicarError(f'La guía {gid} no tiene tallas')
    for c in columnas.values():
        if c['medida']:
            c['valores'] = []
    orden = [columnas.pop(principal)] + list(columnas.values())
    generales = [{'id': a['id'], 'values': [{k: v[k] for k in ('id', 'name') if v.get(k)} for v in a.get('values') or []]}
                 for a in g.get('attributes') or [] if a.get('id')]
    datos = {'dominio': g.get('domain_id', ''), 'tipo': g.get('measure_type') or CUERPO, 'generales': generales,
             'filas': len(g.get('rows') or []), 'nombre': (g.get('names') or {}).get('MLC', '')}
    return {'principal': principal, 'generales': [], 'columnas': orden[:14], 'crudo': ''}, iniciales, datos


def buscar_guias(cid, titulo, genero_id):
    """Guías de talles de tu cuenta para este tipo de prenda y género: [(id, nombre)], las tuyas primero."""
    dom = dominio(cid, titulo)
    seller = current_app.extensions['mercadolibre']['get']('seller')
    res = _ml('/catalog/charts/search?limit=100', {
        'domain_id': dom, 'site_id': 'MLC', 'seller_id': int(seller) if str(seller).isdigit() else seller,
        'attributes': [{'id': 'GENDER', 'values': [{'id': genero_id}]}]}, 'POST')
    guias = [g for g in (res.get('charts') or []) if isinstance(g, dict) and g.get('id')]
    guias.sort(key=lambda g: g.get('type') != 'SPECIFIC')  # primero las que creaste tú
    return [(str(g['id']), (g.get('names') or {}).get('MLC') or f"Guía {g['id']}") for g in guias]
