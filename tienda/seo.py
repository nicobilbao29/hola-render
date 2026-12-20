"""SEO público: URLs absolutas, sitemap.xml y robots.txt."""
from flask import Response, render_template, request, url_for
from markupsafe import Markup
import json

from tienda.mercadolibre import photo_url
from tienda.pagos import public_base_url


def install(app, db):
    def absolute(path):
        # Preferir la URL pública configurada; el Host del navegador es solo respaldo local.
        base = public_base_url() or request.url_root.rstrip('/')
        return base + path

    def photo_abs(name):
        return photo_url(name) or absolute(url_for('photo', name=name))

    def json_ld(data):
        # Evita cerrar el <script> desde datos del producto.
        return Markup(json.dumps(data, ensure_ascii=False).replace('</', '<\\/'))

    @app.context_processor
    def seo_context():
        return {'absolute': absolute, 'photo_abs': photo_abs, 'json_ld': json_ld}

    @app.get('/robots.txt')
    def robots():
        body = 'User-agent: *\nDisallow: /admin\nDisallow: /api/\nDisallow: /pago/\nDisallow: /mercadolibre/\n'
        body += f"Sitemap: {absolute(url_for('sitemap'))}\n"
        return Response(body, mimetype='text/plain')

    @app.get('/sitemap.xml')
    def sitemap():
        with db() as conn:
            products = conn.execute('SELECT id FROM catalogo_productos WHERE activo=1 ORDER BY id').fetchall()
        urls = [absolute(url_for('catalog'))] + [absolute(url_for('product', product_id=p['id'])) for p in products]
        response = Response(render_template('sitemap.xml', urls=urls), mimetype='application/xml')
        response.headers['Cache-Control'] = 'public, max-age=3600'
        return response
