"""Publica en Mercado Libre un producto del inventario (sin tallas/variaciones).

Pasos: sugerir categoría -> pedir sus atributos obligatorios -> validar (sin publicar) o publicar.
"""
import io
import json
import math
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
        causas = [c.get('message') for c in err.get('cause') or [] if isinstance(c, dict) and c.get('message')]
        raise PublicarError('\n'.join(causas) or err.get('message') or f'Mercado Libre respondió HTTP {e.code}') from None
    except (URLError, OSError, TimeoutError, ValueError):
        raise PublicarError('No se pudo conectar con Mercado Libre. Reintenta en unos minutos.') from None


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


def filas_guia(gid):
    """Tallas de una guía de talles: [(id_fila, 'S · 36'), ...]."""
    if not str(gid).isdigit():
        raise PublicarError('El N° de guía de talles son solo números (ej. 664737)')
    g = _ml('/catalog/charts/' + str(gid))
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
        attrs += [{'id': 'SIZE_GRID_ID', 'value_name': f['guia'].strip()}, {'id': 'SIZE_GRID_ROW_ID', 'value_name': f['guia_fila']}]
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
