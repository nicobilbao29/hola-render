"""Productos de las ventas y fotografías para preparar despachos."""
import hashlib
import io
import json
import re
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, build_opener

from PIL import Image, ImageOps
from tienda.imagenes import SinRedirecciones
from tienda.mercadolibre import api_request, photo_url
from tienda.respaldos import safe_photo


def cache_path(data, url):
    return Path(data) / 'preparacion_fotos' / (hashlib.sha256(url.encode()).hexdigest() + '.png')


def thumbnail(stream):
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(stream) as image:
            if image.format not in ('JPEG', 'PNG', 'WEBP') or image.width * image.height > 20000000:
                raise ValueError('Imagen no compatible.')
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((96, 96))
            out = io.BytesIO()
            image.save(out, 'PNG')
            return out.getvalue()


def download_thumbnail(data, url):
    url = photo_url(url)
    if not url:
        raise ValueError('Foto de Mercado Libre no válida.')
    path = cache_path(data, url)
    if path.exists():
        return
    req = Request(url, headers={'User-Agent': 'YAProductosCatalogo/2.0', 'Accept': 'image/*'})
    try:
        with build_opener(SinRedirecciones()).open(req, timeout=8) as response:
            content = response.read(6 * 1024 * 1024 + 1)
        if len(content) > 6 * 1024 * 1024:
            raise ValueError('La foto supera el tamaño permitido.')
        image = thumbnail(io.BytesIO(content))
    except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError('No se pudo guardar la miniatura de Mercado Libre.') from error
    path.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(image)
        temporary = Path(tmp.name)
    temporary.replace(path)


def read_ficha(c, seller, item):
    row = c.execute('SELECT valor FROM estado WHERE clave=?', (f'pedido_ficha:{seller}:{item}',)).fetchone()
    if row:
        try:
            value = json.loads(row['valor'])
            if isinstance(value, dict):
                return value
        except (ValueError, TypeError):
            pass
    return {}


def refresh_item(item, seller, token, state_db, queue, db):
    if not re.fullmatch(r'MLC[0-9]{6,20}', item):
        raise ValueError('Publicación no válida.')
    info = api_request('/items/' + item, token())
    if info.get('id') != item or str(info.get('seller_id')) != seller:
        raise ValueError('La publicación no pertenece al vendedor conectado.')
    pictures = {str(p.get('id')): photo_url(p.get('secure_url') or p.get('url'))
                for p in (info.get('pictures') or []) if isinstance(p, dict) and p.get('id')}
    first = next((url for url in pictures.values() if url), None)
    def sku(record):
        attributes = record.get('attributes') or []
        value = next((a.get('value_name') for a in attributes if isinstance(a, dict) and a.get('id') == 'SELLER_SKU'), '')
        return str(record.get('seller_custom_field') or value or '')[:100]
    variants = {'': {'foto': first, 'detalle': '', 'sku': sku(info)}}
    for variant in info.get('variations') or []:
        if not isinstance(variant, dict):
            continue
        vid = str(variant.get('id') or '')
        if not re.fullmatch(r'[0-9]{1,25}', vid):
            continue
        attrs = [str(a.get('name') or a.get('id') or '') + ': ' + str(a.get('value_name') or '')
                 for a in variant.get('attribute_combinations') or [] if isinstance(a, dict) and a.get('value_name')]
        photo = next((pictures.get(str(pid)) for pid in variant.get('picture_ids') or [] if pictures.get(str(pid))), None)
        variants[vid] = {'foto': photo, 'detalle': ' · '.join(attrs)[:250],
                         'sku': sku(variant)}
    with state_db() as c:
        c.execute('INSERT OR REPLACE INTO estado VALUES (?,?)',
                  (f'pedido_ficha:{seller}:{item}', json.dumps(variants, ensure_ascii=False)))
    with db() as c:
        sold = c.execute('''SELECT DISTINCT l.variante FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id
          WHERE v.seller_id=? AND v.estado='paid' AND l.item_id=?''', (seller, item)).fetchall()
    for row in sold:
        queue('foto_pedido', item + '|' + row['variante'])


def refresh_photo(resource, seller, state_db, data):
    parts = resource.split('|')
    if len(parts) != 2 or not re.fullmatch(r'MLC[0-9]{6,20}', parts[0]) or (parts[1] and not re.fullmatch(r'[0-9]{1,25}', parts[1])):
        raise ValueError('Referencia de foto no válida.')
    with state_db() as c:
        ficha = read_ficha(c, seller, parts[0])
    selected = ficha.get(parts[1]) or {}
    url = selected.get('foto') or (ficha.get('') or {}).get('foto')
    if url:
        download_thumbnail(data, url)


def order_lines(db, state_db, data, seller, start, end, shipments=None):
    params = [seller, start, end]
    where = ''
    if shipments is not None:
        if not shipments:
            return []
        where = ' AND v.envio_id IN (' + ','.join('?' for _ in shipments) + ')'
        params.extend(shipments)
    with db() as c:
        rows = c.execute('''SELECT l.*,v.fecha,v.envio_id,
          (SELECT f.url FROM catalogo_ml_fotos f WHERE f.producto_id=i.producto_id ORDER BY f.orden,f.id LIMIT 1) foto_remota,
          (SELECT f.archivo FROM catalogo_fotos f WHERE f.producto_id=i.producto_id ORDER BY f.orden,f.id LIMIT 1) foto_local
          FROM negocio_lineas l JOIN negocio_ventas v ON v.id=l.venta_id
          LEFT JOIN catalogo_ml_items i ON i.item_id=l.item_id AND i.seller_id=v.seller_id
          WHERE v.seller_id=? AND v.fecha BETWEEN ? AND ? AND v.estado='paid' ''' + where +
          ' ORDER BY v.fecha DESC,v.id DESC,l.numero', params).fetchall()
    result = []
    fichas = {}
    with state_db() as c:
        for raw in rows:
            row = dict(raw)
            item, variant = row['item_id'], row['variante']
            if item not in fichas:
                fichas[item] = read_ficha(c, seller, item)
            ficha = fichas[item]
            selected = ficha.get(variant) or {}
            base = ficha.get('') or {}
            remote = photo_url(selected.get('foto') or base.get('foto') or row['foto_remota'])
            local = row['foto_local'] if not remote and safe_photo(row['foto_local']) else None
            row.update(foto_url=remote, foto_local=local, detalle=selected.get('detalle') or '',
                       sku=selected.get('sku') or base.get('sku') or '',
                       foto_referencia=bool(variant and not selected.get('foto')))
            result.append(row)
    return result


def preparation_excel(lines, data, statuses):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as ExcelImage
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    ws = book.active
    ws.title = 'Preparar pedidos'
    headers = ['Foto', 'Venta', 'Envío', 'Fecha', 'Producto', 'Publicación', 'Variante', 'SKU', 'Cantidad', 'Etiqueta', 'Preparado', 'Referencia de foto']
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='26362C')
    for index, line in enumerate(lines, 2):
        status = statuses.get(line['envio_id'], 'Sin consultar')
        values = ['', line['venta_id'], line['envio_id'], line['fecha'], line['nombre'], line['item_id'],
                  line['detalle'] or line['variante'], line['sku'], line['cantidad'], status, '',
                  'Foto general de referencia' if line['foto_referencia'] else '']
        for col, value in enumerate(values, 1):
            cell = ws.cell(index, col, value)
            if isinstance(value, str):
                cell.data_type = 's'
            cell.alignment = Alignment(vertical='center', wrap_text=True)
        content = None
        if line['foto_url']:
            path = cache_path(data, line['foto_url'])
            if path.is_file():
                content = path.read_bytes()
            else:
                ws.cell(index, 1, 'Ver foto').hyperlink = line['foto_url']
        elif line['foto_local']:
            path = Path(data) / 'uploads' / line['foto_local']
            if path.is_file():
                try:
                    content = thumbnail(path)
                except (ValueError, OSError, Image.DecompressionBombError):
                    pass
        if content:
            image = ExcelImage(io.BytesIO(content))
            ws.add_image(image, f'A{index}')
        ws.row_dimensions[index].height = 76 if content else 32
    for i, width in enumerate([16, 25, 20, 14, 54, 20, 28, 20, 12, 23, 16, 28], 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = 'E2'
    ws.auto_filter.ref = f'A1:L{max(1, len(lines)+1)}'
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()
