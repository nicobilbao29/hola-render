"""Catálogo Flask. Mantiene practica.db y la tabla personas del proyecto original."""
import os
import re
import secrets
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from dotenv import load_dotenv
from flask import Flask, abort, flash, g, redirect, render_template, request, send_file, send_from_directory, session, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash
from tienda import buscador
from tienda.imagenes import descargar_foto, guardar_foto
from tienda.respaldos import (MAX_ZIP, StorageLock, apply_review, discard_stage, load_review, make_backup, previous_backups, review_backup)

load_dotenv(Path(__file__).with_name('.env'))


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get('SECRET_KEY') or secrets.token_hex(32),
        ADMIN_PASSWORD_HASH=os.environ.get('ADMIN_PASSWORD_HASH', ''),
        DATA_DIR=os.environ.get('DATA_DIR', str(Path(__file__).parent / 'data')),
        MAX_CONTENT_LENGTH=50 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', '1' if os.environ.get('RENDER') else '0') == '1',
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    )
    if test_config:
        app.config.update(test_config)
    data = Path(app.config['DATA_DIR'])
    uploads = data / 'uploads'
    uploads.mkdir(parents=True, exist_ok=True)
    app.config['DATABASE'] = str(data / 'practica.db')
    if os.environ.get('TRUST_RENDER_PROXY') == '1':
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    limiter = Limiter(get_remote_address, app=app, storage_uri='memory://')

    @contextmanager
    def db():
        conn = sqlite3.connect(app.config['DATABASE'], timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.create_function('normalizar', 1, buscador.normalizar, deterministic=True)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    with db() as conn:
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS catalogo_categorias (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL COLLATE NOCASE UNIQUE);
            CREATE TABLE IF NOT EXISTS catalogo_productos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT NOT NULL, descripcion TEXT NOT NULL DEFAULT '',
                precio INTEGER NOT NULL CHECK(precio >= 0),
                stock INTEGER NOT NULL CHECK(stock >= 0),
                categoria_id INTEGER NOT NULL REFERENCES catalogo_categorias(id),
                enlace_ml TEXT NOT NULL DEFAULT '',
                activo INTEGER NOT NULL DEFAULT 1,
                destacado INTEGER NOT NULL DEFAULT 0,
                fecha_creacion TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS catalogo_fotos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                producto_id INTEGER NOT NULL REFERENCES catalogo_productos(id) ON DELETE CASCADE,
                archivo TEXT NOT NULL UNIQUE, orden INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS catalogo_portadas (
                id INTEGER PRIMARY KEY AUTOINCREMENT, archivo TEXT NOT NULL UNIQUE,
                titulo TEXT NOT NULL DEFAULT '', orden INTEGER NOT NULL DEFAULT 0,
                activo INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS catalogo_configuracion (
                clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
        ''')
        if conn.execute('SELECT COUNT(*) FROM catalogo_categorias').fetchone()[0] == 0:
            for category in ('Vestuario', 'Accesorios', 'Disfraces'):
                conn.execute('INSERT INTO catalogo_categorias(nombre) VALUES (?)', (category,))
        for key, value in {'nombre': 'Catálogo', 'whatsapp': '', 'descripcion': 'Prendas, accesorios y detalles para encontrar tu próximo favorito.'}.items():
            conn.execute('INSERT OR IGNORE INTO catalogo_configuracion VALUES (?,?)', (key, value))

    def settings():
        with db() as conn:
            return dict(conn.execute('SELECT clave, valor FROM catalogo_configuracion').fetchall())

    def csrf():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_hex(32)
        return session['csrf']

    @app.before_request
    def csrf_check():
        if request.endpoint == 'inventario.api_stock':
            request.max_content_length = 4096
            return  # Autenticación independiente por API key; no usa sesión.
        if request.endpoint == 'meli.notifications':
            request.max_content_length = 16 * 1024
            return  # JSON público: valida cuenta/recurso y solo agenda consultas autenticadas.
        if request.endpoint == 'payments.webhook':
            request.max_content_length = 16 * 1024
            return  # Notificación pública autenticada con la firma de Mercado Pago.
        if request.method == 'POST' and request.path.startswith('/admin/restaurar'):
            request.max_content_length = MAX_ZIP + 1024 * 1024
        if request.method == 'POST':
            if request.endpoint != 'payments.webhook':
                expected = session.get('csrf', '')
                actual = request.form.get('csrf_token', '')
                if not expected or not secrets.compare_digest(actual, expected):
                    abort(400, 'La sesión venció. Recarga la página y vuelve a intentarlo.')
        if (request.method == 'POST' and request.endpoint not in ('meli.disconnect','reportes.sync','reportes.labels_refresh','reportes.labels_print','inventario.change','inventario.save_publication','payments.pay','payments.pay_cart','despachos.create','despachos.refresh','pedidos.verify')) or request.endpoint == 'backup':
            try:
                g.storage_lock = StorageLock(data / '.catalogo.lock').acquire()
            except TimeoutError:
                abort(503, 'Hay otra operación en curso. Espera unos segundos y vuelve a intentar.')

    @app.teardown_request
    def release_storage_lock(error):
        lock = g.pop('storage_lock', None)
        if lock:
            lock.release()


    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        if request.path.startswith('/admin') or request.path == '/mercadolibre/callback' or request.path.startswith('/api/inventario') or request.path.startswith('/pago/resultado/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.template_filter('clp')
    def clp(value):
        return '$' + f'{int(value):,}'.replace(',', '.')

    def wa_link(product=None):
        phone = settings()['whatsapp']
        if not phone:
            return None
        message = 'Hola, quiero hacer una consulta sobre el catálogo.'
        if product is not None:
            message = f"Hola, me interesa {product['nombre']} (CAT-{product['id']:04d}), precio {clp(product['precio'])}. ¿Está disponible? " + url_for('product', product_id=product['id'], _external=True)
        return f'https://wa.me/{phone}?' + urlencode({'text': message})

    @app.context_processor
    def context():
        from tienda.pagos import payments_ready, payment_checks
        return {'config': settings(), 'csrf_token': csrf, 'wa_link': wa_link, 'is_admin': bool(session.get('admin')), 'photo_src': photo_src,
                'payments_enabled': payments_ready(),
                'payment_checks': payment_checks() if session.get('admin') else {}}

    def photo_src(name):
        from tienda.mercadolibre import photo_url
        return photo_url(name) or url_for('photo', name=name)

    def private(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not session.get('admin'):
                return redirect(url_for('login'))
            return fn(*args, **kwargs)
        return wrapped

    def categories(public=False):
        with db() as conn:
            if public:
                return conn.execute('SELECT c.* FROM catalogo_categorias c WHERE EXISTS (SELECT 1 FROM catalogo_productos p WHERE p.categoria_id=c.id AND p.activo=1 AND p.stock>0) ORDER BY c.nombre').fetchall()
            return conn.execute('SELECT * FROM catalogo_categorias ORDER BY nombre').fetchall()

    def find_product(product_id, public=False):
        with db() as conn:
            item = conn.execute('''SELECT p.*, c.nombre categoria FROM catalogo_productos p
                JOIN catalogo_categorias c ON c.id=p.categoria_id WHERE p.id=?''', (product_id,)).fetchone()
            photos = conn.execute('SELECT * FROM catalogo_fotos WHERE producto_id=? ORDER BY orden,id', (product_id,)).fetchall()
            if public:
                photos = list(photos) + conn.execute('SELECT id,url archivo,orden FROM catalogo_ml_fotos WHERE producto_id=? ORDER BY orden,id', (product_id,)).fetchall()
        if item is None or (public and not item['activo']):
            abort(404)
        return item, photos

    @app.get('/')
    def home():
        return redirect(url_for('catalog'))

    @app.get('/catalogo')
    def catalog():
        q = request.args.get('q', '').strip()[:100]
        category = request.args.get('categoria', '', type=str)
        sort = request.args.get('orden', 'novedades')
        order = 'p.stock>0 DESC,' + {'menor': 'p.precio ASC,p.id DESC', 'mayor': 'p.precio DESC,p.id DESC', 'novedades': 'p.destacado DESC,p.id DESC'}.get(sort, 'p.destacado DESC,p.id DESC')
        def buscar(texto, cat):
            filtro, args = buscador.condicion(texto)
            with db() as conn:
                return conn.execute(f'''SELECT p.*, c.nombre categoria,
                COALESCE((SELECT archivo FROM catalogo_fotos f WHERE f.producto_id=p.id ORDER BY orden,id LIMIT 1),(SELECT url FROM catalogo_ml_fotos f WHERE f.producto_id=p.id ORDER BY orden,id LIMIT 1)) foto,
                ((SELECT COUNT(*) FROM catalogo_fotos f WHERE f.producto_id=p.id)+(SELECT COUNT(*) FROM catalogo_ml_fotos f WHERE f.producto_id=p.id)) fotos
                FROM catalogo_productos p JOIN catalogo_categorias c ON c.id=p.categoria_id
                WHERE p.activo=1 AND p.stock>0 AND {filtro}
                AND (?='' OR CAST(p.categoria_id AS TEXT)=?) ORDER BY {order}''', (*args, cat, cat)).fetchall()

        products = buscar(q, category)
        aviso = ''
        if q and not products and category:  # no está en la categoría elegida: se busca en todo el catálogo
            products, category, aviso = buscar(q, ''), '', 'No había en esa categoría; te mostramos todo el catálogo.'
        if q and not products:  # palabra mal escrita: se busca la más parecida ("chla" -> "chal")
            with db() as conn:
                textos = [r[0] for r in conn.execute("SELECT p.nombre || ' ' || c.nombre FROM catalogo_productos p JOIN catalogo_categorias c ON c.id=p.categoria_id WHERE p.activo=1 AND p.stock>0")]
            parecida = buscador.sugerir(q, textos)
            if parecida:
                products, aviso = buscar(parecida, ''), f'No encontramos «{q}». Te mostramos resultados para «{parecida}».'
        with db() as conn:
            covers = conn.execute('SELECT * FROM catalogo_portadas WHERE activo=1 ORDER BY orden,id').fetchall()
        slides = [{'src': url_for('photo', name=c['archivo']), 'titulo': c['titulo']} for c in covers]
        if not slides:
            slides = [{'src': url_for('static', filename='img/'+name+'.webp'), 'titulo': title} for name, title in [('chal','Detalles para una ocasión especial'),('blazer','Encaje que acompaña tu estilo'),('poncho','Un toque de color para destacar')]]
        return render_template('catalog.html', slides=slides, products=products, categories=categories(public=True), query=q, category=category, sort=sort, aviso=aviso)

    @app.get('/catalogo/producto/<int:product_id>')
    def product(product_id):
        item, photos = find_product(product_id, public=True)
        with db() as conn:
            related = conn.execute('''SELECT p.id,p.nombre,p.precio,p.stock,
                COALESCE((SELECT archivo FROM catalogo_fotos f WHERE f.producto_id=p.id ORDER BY orden,id LIMIT 1),(SELECT url FROM catalogo_ml_fotos f WHERE f.producto_id=p.id ORDER BY orden,id LIMIT 1)) foto
                FROM catalogo_productos p WHERE p.activo=1 AND p.stock>0 AND p.categoria_id=? AND p.id<>?
                ORDER BY p.stock>0 DESC,p.destacado DESC,p.id DESC LIMIT 4''', (item['categoria_id'], product_id)).fetchall()
        return render_template('product.html', product=item, photos=photos, related=related)

    @app.get('/fotos/<name>')
    def photo(name):
        with db() as conn:
            exists = conn.execute('''SELECT 1 FROM catalogo_fotos f JOIN catalogo_productos p
                ON p.id=f.producto_id WHERE f.archivo=? AND (p.activo=1 OR ?=1)''', (name, int(bool(session.get('admin'))))).fetchone()
            if not exists:
                exists = conn.execute('SELECT 1 FROM catalogo_portadas WHERE archivo=? AND (activo=1 OR ?=1)', (name, int(bool(session.get('admin'))))).fetchone()
        if not exists:
            abort(404)
        return send_from_directory(uploads, name, max_age=86400)

    @app.route('/admin/login', methods=['GET', 'POST'])
    @limiter.limit('5 per minute', methods=['POST'])
    def login():
        configured = bool(app.config['ADMIN_PASSWORD_HASH'])
        if request.method == 'POST':
            if configured and check_password_hash(app.config['ADMIN_PASSWORD_HASH'], request.form.get('password', '')):
                session.clear()
                session['admin'] = True
                session.permanent = True
                return redirect(url_for('admin'))
            flash('No se pudo ingresar. Revisa la contraseña o la configuración de acceso.', 'error')
        return render_template('login.html', configured=configured)

    @app.post('/admin/salir')
    @private
    def logout():
        session.clear()
        return redirect(url_for('catalog'))

    @app.get('/admin')
    @private
    def admin():
        with db() as conn:
            products = conn.execute('''SELECT p.*, c.nombre categoria,
                COALESCE((SELECT archivo FROM catalogo_fotos f WHERE producto_id=p.id ORDER BY orden,id LIMIT 1),(SELECT url FROM catalogo_ml_fotos f WHERE producto_id=p.id ORDER BY orden,id LIMIT 1)) foto
                FROM catalogo_productos p JOIN catalogo_categorias c ON c.id=p.categoria_id ORDER BY p.id DESC''').fetchall()
        return render_template('admin.html', products=products)

    @app.route('/admin/categorias', methods=['GET', 'POST'])
    @private
    def admin_categories():
        if request.method == 'POST':
            name = request.form.get('nombre', '').strip()
            category_id = request.form.get('id', type=int)
            if not 1 <= len(name) <= 80:
                flash('Escribe una categoría de hasta 80 caracteres.', 'error')
            else:
                try:
                    with db() as conn:
                        if category_id:
                            conn.execute('UPDATE catalogo_categorias SET nombre=? WHERE id=?', (name, category_id))
                            conn.execute("UPDATE catalogo_ml_clasificacion SET manual=1,origen='manual' WHERE auto_categoria_id=?",(category_id,))
                        else:
                            conn.execute('INSERT INTO catalogo_categorias(nombre) VALUES (?)', (name,))
                    flash('Categoría guardada.', 'success')
                except sqlite3.IntegrityError:
                    flash('Ya existe una categoría con ese nombre.', 'error')
            return redirect(url_for('admin_categories'))
        return render_template('categories.html', categories=categories())

    @app.route('/admin/portadas', methods=['GET', 'POST'])
    @private
    def covers():
        staged = []
        if request.method == 'POST':
            try:
                title = request.form.get('titulo', '').strip()
                if len(title) > 100:
                    raise ValueError('El texto de la portada admite hasta 100 caracteres.')
                files = [f for f in request.files.getlist('fotos') if f.filename]
                source_key = request.form.get('foto_producto', '')
                remote_source = source_key.startswith('ml:')
                source_id = int(source_key[3:] if remote_source else source_key) if source_key else None
                with db() as conn:
                    count = conn.execute('SELECT COUNT(*) FROM catalogo_portadas').fetchone()[0]
                    source = conn.execute('SELECT url archivo FROM catalogo_ml_fotos WHERE id=?' if remote_source else 'SELECT archivo FROM catalogo_fotos WHERE id=?', (source_id,)).fetchone() if source_id else None
                if source_id and not source:
                    raise ValueError('La foto seleccionada ya no existe.')
                if not files and not source:
                    raise ValueError('Sube una foto o elige una foto de un producto.')
                if count + len(files) + bool(source) > 10:
                    raise ValueError('Puedes guardar hasta 10 fotos de portada. Quita alguna antes de agregar más.')
                for upload in files:
                    if len(upload.stream.read(6 * 1024 * 1024 + 1)) > 6 * 1024 * 1024:
                        raise ValueError('Cada foto puede pesar hasta 6 MB.')
                    upload.stream.seek(0)
                    staged.append(guardar_foto(upload.stream, uploads))
                if source:
                    if remote_source:
                        with descargar_foto(source['archivo']) as stream:
                            staged.append(guardar_foto(stream, uploads))
                    else:
                        with (uploads / source['archivo']).open('rb') as stream:
                            staged.append(guardar_foto(stream, uploads))
                with db() as conn:
                    maximum = conn.execute('SELECT COALESCE(MAX(orden),-1) FROM catalogo_portadas').fetchone()[0]
                    for offset, filename in enumerate(staged, 1):
                        conn.execute('INSERT INTO catalogo_portadas(archivo,titulo,orden) VALUES (?,?,?)', (filename, title, maximum + offset))
                flash('Fotos agregadas a la portada.', 'success')
            except (ValueError, sqlite3.Error, OSError) as error:
                for filename in staged:
                    (uploads / filename).unlink(missing_ok=True)
                flash(str(error) if isinstance(error, ValueError) else 'No se pudieron guardar las fotos. Vuelve a intentarlo.', 'error')
            return redirect(url_for('covers'))
        with db() as conn:
            items = conn.execute('SELECT * FROM catalogo_portadas ORDER BY orden,id').fetchall()
            product_photos = conn.execute("SELECT CAST(f.id AS TEXT) id,f.archivo,p.nombre FROM catalogo_fotos f JOIN catalogo_productos p ON p.id=f.producto_id UNION ALL SELECT 'ml:' || f.id id,f.url archivo,p.nombre FROM catalogo_ml_fotos f JOIN catalogo_productos p ON p.id=f.producto_id ORDER BY nombre,id").fetchall()
        return render_template('covers.html', covers=items, product_photos=product_photos)

    @app.post('/admin/portada/<int:cover_id>/<action>')
    @private
    def manage_cover(cover_id, action):
        if action not in {'guardar','subir','bajar','quitar'}:
            abort(404)
        with db() as conn:
            items = conn.execute('SELECT * FROM catalogo_portadas ORDER BY orden,id').fetchall()
            index = next((i for i,c in enumerate(items) if c['id'] == cover_id), None)
            if index is None:
                abort(404)
            item = items[index]
            if action == 'quitar':
                conn.execute('DELETE FROM catalogo_portadas WHERE id=?', (cover_id,))
            elif action == 'guardar':
                title = request.form.get('titulo','').strip()
                if len(title) > 100:
                    flash('El texto admite hasta 100 caracteres.', 'error')
                    return redirect(url_for('covers'))
                conn.execute('UPDATE catalogo_portadas SET titulo=?,activo=? WHERE id=?', (title, int('activo' in request.form), cover_id))
            else:
                ordered = [c['id'] for c in items]
                other = index + (-1 if action == 'subir' else 1)
                if 0 <= other < len(ordered):
                    ordered[index], ordered[other] = ordered[other], ordered[index]
                    conn.executemany('UPDATE catalogo_portadas SET orden=? WHERE id=?', enumerate(ordered))
        if action == 'quitar':
            (uploads / item['archivo']).unlink(missing_ok=True)
        flash('Portada actualizada.', 'success')
        return redirect(url_for('covers'))

    @app.route('/admin/configuracion', methods=['GET', 'POST'])
    @private
    def configuration():
        if request.method == 'POST':
            name = request.form.get('nombre', '').strip()
            description = request.form.get('descripcion', '').strip()
            phone = re.sub(r'[\s+()-]', '', request.form.get('whatsapp', ''))
            if not 1 <= len(name) <= 60 or len(description) > 220 or (phone and not re.fullmatch(r'[1-9][0-9]{7,14}', phone)):
                flash('Revisa el nombre y el teléfono con código de país (ej.: 56912345678).', 'error')
                return render_template('configuration.html', values=request.form), 400
            with db() as conn:
                for key, value in {'nombre': name, 'descripcion': description, 'whatsapp': phone}.items():
                    conn.execute('UPDATE catalogo_configuracion SET valor=? WHERE clave=?', (value, key))
            flash('Configuración guardada.', 'success')
            return redirect(url_for('configuration'))
        return render_template('configuration.html', values=settings())

    @app.route('/admin/producto/nuevo', defaults={'product_id': None}, methods=['GET', 'POST'])
    @app.route('/admin/producto/<int:product_id>', methods=['GET', 'POST'])
    @private
    def edit(product_id):
        item, photos = find_product(product_id) if product_id else (None, [])
        with db() as conn:
            linked = conn.execute('SELECT item_id FROM catalogo_ml_items WHERE producto_id=?', (product_id,)).fetchone() if product_id else None
        if linked:
            flash('Vinculado a Mercado Libre: la sincronización reemplaza nombre, descripción, precio, stock, enlace y estado. Aquí puedes organizar su categoría y destacado. Las fotos importadas se administran en Mercado Libre.', 'success')
        if request.method == 'GET':
            return render_template('edit.html', product=item, values=dict(item) if item else {'activo': 1}, photos=photos, categories=categories())
        values = request.form.to_dict()
        values.update(activo=int('activo' in values), destacado=int('destacado' in values))
        staged = []
        try:
            name = values.get('nombre', '').strip()
            description = values.get('descripcion', '').strip()
            price, stock = int(values.get('precio', '')), int(values.get('stock', ''))
            new_category = values.get('nueva_categoria', '').strip()
            category_id = int(values.get('categoria_id', '') or 0) if not new_category else None
            if not 1 <= len(name) <= 120 or len(description) > 4000 or not 0 <= price <= 999999999 or not 0 <= stock <= 999999:
                raise ValueError('Revisa nombre, descripción, precio y stock. Usa números enteros sin puntos.')
            if new_category and len(new_category) > 80:
                raise ValueError('La nueva categoría puede tener hasta 80 caracteres.')
            if not new_category and category_id not in {c['id'] for c in categories()}:
                raise ValueError('Selecciona una categoría o escribe una nueva.')
            ml = values.get('enlace_ml', '').strip()
            if ml:
                parts = urlsplit(ml)
                if len(ml) > 2000 or parts.scheme != 'https' or parts.username or parts.password or parts.port not in (None, 443) or not (parts.hostname in {'mercadolibre.cl','mercadolibre.com'} or (parts.hostname or '').endswith('.mercadolibre.cl')):
                    raise ValueError('El enlace de Mercado Libre debe ser HTTPS y pertenecer a mercadolibre.cl o mercadolibre.com.')
            files = [f for f in request.files.getlist('fotos') if f.filename]
            urls = [line.strip() for line in values.get('foto_urls', '').splitlines() if line.strip()]
            if len(files) + len(urls) + len(photos) > 8:
                raise ValueError('Cada producto admite hasta 8 fotos. Quita alguna foto antes de agregar más.')
            for upload in files:
                if len(upload.stream.read(6 * 1024 * 1024 + 1)) > 6 * 1024 * 1024:
                    raise ValueError('Cada foto puede pesar hasta 6 MB.')
                upload.stream.seek(0)
                staged.append(guardar_foto(upload.stream, uploads))
            for url in urls:
                with descargar_foto(url) as stream:
                    staged.append(guardar_foto(stream, uploads))
            with db() as conn:
                if new_category:
                    conn.execute('INSERT OR IGNORE INTO catalogo_categorias(nombre) VALUES (?)', (new_category,))
                    category_id = conn.execute('SELECT id FROM catalogo_categorias WHERE nombre=? COLLATE NOCASE', (new_category,)).fetchone()['id']
                fields = (name, description, price, stock, category_id, ml, values['activo'], values['destacado'])
                if product_id:
                    category_changed=item['categoria_id']!=category_id
                    conn.execute('''UPDATE catalogo_productos SET nombre=?,descripcion=?,precio=?,stock=?,categoria_id=?,enlace_ml=?,activo=?,destacado=? WHERE id=?''', (*fields, product_id))
                    if linked and category_changed:
                        app.extensions['clasificacion']['mark_manual'](conn,product_id)
                else:
                    cursor = conn.execute('''INSERT INTO catalogo_productos(nombre,descripcion,precio,stock,categoria_id,enlace_ml,activo,destacado) VALUES (?,?,?,?,?,?,?,?)''', fields)
                    product_id = cursor.lastrowid
                maximum = conn.execute('SELECT COALESCE(MAX(orden),-1) FROM catalogo_fotos WHERE producto_id=?', (product_id,)).fetchone()[0]
                for offset, filename in enumerate(staged, 1):
                    conn.execute('INSERT INTO catalogo_fotos(producto_id,archivo,orden) VALUES (?,?,?)', (product_id, filename, maximum + offset))
            flash('Producto guardado.', 'success')
            return redirect(url_for('admin'))
        except (ValueError, sqlite3.Error) as error:
            for filename in staged:
                (uploads / filename).unlink(missing_ok=True)
            flash(str(error) if isinstance(error, ValueError) else 'No se pudo guardar. Inténtalo nuevamente.', 'error')
            return render_template('edit.html', product=item, values=values, photos=photos, categories=categories()), 400

    @app.post('/admin/foto/<int:photo_id>/<action>')
    @private
    def manage_photo(photo_id, action):
        if action not in {'portada', 'quitar'}:
            abort(404)
        with db() as conn:
            photo = conn.execute('SELECT * FROM catalogo_fotos WHERE id=?', (photo_id,)).fetchone()
            if photo is None:
                abort(404)
            if action == 'quitar':
                conn.execute('DELETE FROM catalogo_fotos WHERE id=?', (photo_id,))
            else:
                minimum = conn.execute('SELECT MIN(orden) FROM catalogo_fotos WHERE producto_id=?', (photo['producto_id'],)).fetchone()[0]
                conn.execute('UPDATE catalogo_fotos SET orden=? WHERE id=?', (minimum - 1, photo_id))
        if action == 'quitar':
            (uploads / photo['archivo']).unlink(missing_ok=True)
        flash('Foto actualizada.', 'success')
        return redirect(url_for('edit', product_id=photo['producto_id']))

    @app.get('/admin/respaldo')
    @private
    def backup():
        # Snapshot consistente de SQLite, incluidas las tablas de la práctica anterior.
        temporary = tempfile.TemporaryDirectory()
        try:
            archive_path = Path(temporary.name) / 'respaldo_catalogo.zip'
            make_backup(app.config['DATABASE'], uploads, archive_path)
            response = send_file(archive_path, as_attachment=True, download_name='respaldo_catalogo.zip', mimetype='application/zip')
            response.direct_passthrough = False
            response.call_on_close(temporary.cleanup)
            return response
        except Exception:
            temporary.cleanup()
            raise

    @app.get('/admin/restaurar')
    @private
    def restore():
        review = None
        token = session.get('restore_token')
        if token:
            try:
                review = load_review(data, token)['summary']
            except ValueError as error:
                session.pop('restore_token', None)
                discard_stage(data, token)
                flash(str(error), 'error')
        return render_template('restore.html', review=review, backups=previous_backups(data))

    @app.post('/admin/restaurar/revisar')
    @private
    def review_restore():
        discard_stage(data, session.pop('restore_token', None))
        upload = request.files.get('respaldo')
        try:
            if not upload or not upload.filename.lower().endswith('.zip'):
                raise ValueError('Selecciona el ZIP generado con Descargar respaldo. No se admiten archivos RAR.')
            upload.stream.seek(0, 2)
            if upload.stream.tell() > MAX_ZIP:
                raise ValueError('El archivo ZIP supera el límite de 100 MB.')
            upload.stream.seek(0)
            token, summary = review_backup(upload.stream, data)
            session['restore_token'] = token
            return redirect(url_for('restore'))
        except ValueError as error:
            flash(str(error), 'error')
            return render_template('restore.html', review=None, backups=previous_backups(data)), 400

    @app.post('/admin/restaurar/confirmar')
    @private
    def confirm_restore():
        token = session.get('restore_token')
        try:
            if request.form.get('confirmar') != 'si':
                raise ValueError('Marca la confirmación para reemplazar el catálogo actual.')
            name, summary = apply_review(app.config['DATABASE'], data, token)
            session.pop('restore_token', None)
            flash(f"Restauración completada: {summary['productos']} productos y {summary['fotos']} fotos. La copia anterior está en Restaurar respaldo.", 'success')
            return redirect(url_for('admin'))
        except ValueError as error:
            flash(str(error), 'error')
            return redirect(url_for('restore'))
        except (sqlite3.Error, OSError):
            app.logger.warning('No se completó la restauración del catálogo.', exc_info=True)
            flash('No se pudo restaurar. Los datos actuales se conservaron. Revisa el ZIP o vuelve a subirlo.', 'error')
            return redirect(url_for('restore'))

    @app.post('/admin/restaurar/cancelar')
    @private
    def cancel_restore():
        discard_stage(data, session.pop('restore_token', None))
        flash('Revisión cancelada. No se modificaron los productos.', 'success')
        return redirect(url_for('restore'))

    @app.get('/admin/respaldos/<name>')
    @private
    def previous_backup(name):
        if not re.fullmatch(r'antes_\d{8}T\d{6}_[a-f0-9]{8}\.zip', name):
            abort(404)
        return send_from_directory(data / 'respaldos_automaticos', name, as_attachment=True)

    @app.get('/health')
    def health():
        with db() as conn:
            conn.execute('SELECT 1').fetchone()
        return {'status': 'ok'}

    @app.errorhandler(413)
    def large(error):
        return render_template('error.html', message='La carga supera el límite: 100 MB por respaldo ZIP o 50 MB para fotos de un producto.'), 413

    @app.errorhandler(429)
    def limited(error):
        return render_template('error.html', message='Demasiados intentos. Espera un minuto y vuelve a intentar.'), 429

    @app.errorhandler(404)
    def missing(error):
        return render_template('error.html', message='No encontramos esa página o el producto ya no está publicado.'), 404

    from tienda.mercadolibre import install
    install(app, db, private)
    from tienda.reportes import install as install_reportes
    install_reportes(app, db, private, wa_link, limiter)
    from tienda.categorias_ml import install as install_categorias
    install_categorias(app, db, private)
    from tienda.inventario import install as install_inventory
    install_inventory(app, db, private)
    from tienda.pagos import install as install_payments
    install_payments(app, db, limiter)
    from tienda.seo import install as install_seo
    install_seo(app, db)
    from tienda.despachos import install as install_despachos
    install_despachos(app, db, private)
    from tienda.pedidos import install as install_pedidos
    install_pedidos(app, db, private)
    from tienda.propio import install as install_propio
    install_propio(app)
    return app


app = create_app()

if __name__ == '__main__':
    app.run()
