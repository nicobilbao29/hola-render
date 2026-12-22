"""Inventario propio (kardex: productos, compras, ventas, gastos y etiquetas) dentro del panel.

Usa su propia base SQLite (DATA_DIR/inventario.db) y solo lo ve el administrador.
"""
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from flask import Blueprint, flash, redirect, request, send_file, send_from_directory, session, url_for

PREFIJO = '/admin/stock-propio'


def install(app):
    from tienda.propio import config, db, ventas_auto
    from tienda.propio.web import (api, configuracion, dashboard, entradas, etiquetas, gastos, mercadolibre, productos, salidas,
                                   stock, util)

    data = Path(app.config['DATA_DIR'])
    config.RUTA_DB = data / 'inventario.db'
    config.RUTA_FOTOS = data / 'inventario_fotos'
    db.inicializar()

    propio = Blueprint('propio', __name__, url_prefix=PREFIJO, template_folder='templates',
                       static_folder='static', static_url_path='/static')

    @propio.before_request
    def solo_admin():
        if not session.get('admin'):
            return ({'error': 'No autorizado.'}, 401) if '/api/' in request.path else redirect(url_for('login'))

    @propio.get('/fotos/<nombre>')
    def foto(nombre):
        return send_from_directory(config.RUTA_FOTOS, nombre)

    @propio.get('/base/descargar')
    def descargar_base():
        return send_file(config.RUTA_DB, as_attachment=True, download_name=f'inventario_{datetime.now():%Y-%m-%d}.db')

    @propio.post('/base/subir')
    def subir_base():
        """Reemplaza la base por un inventario.db (p. ej. el que genera migrar_mysql.py). Guarda copia de la actual."""
        archivo = request.files.get('base')
        with tempfile.NamedTemporaryFile(dir=data, suffix='.db', delete=False) as tmp:
            nuevo = Path(tmp.name)
        try:
            if not archivo or not archivo.filename.endswith('.db'):
                raise ValueError('Elige el archivo inventario.db')
            archivo.save(nuevo)
            with open(nuevo, 'rb') as f:
                if f.read(16) != b'SQLite format 3\x00':
                    raise ValueError('El archivo no es una base SQLite')
            with sqlite3.connect(nuevo) as cn:
                tablas = {r[0] for r in cn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'productos', 'movimientos'} <= tablas or cn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise ValueError('La base no es un inventario válido (faltan productos o movimientos)')
            shutil.copy2(config.RUTA_DB, data / f'inventario_antes_{datetime.now():%Y%m%d_%H%M%S}.db')
            nuevo.replace(config.RUTA_DB)
            db.inicializar()  # agrega tablas o vistas que falten
            flash('Base de inventario cargada. La anterior quedó respaldada en el servidor.', 'ok')
        except (ValueError, sqlite3.Error) as ex:
            flash(str(ex), 'error')
        finally:
            nuevo.unlink(missing_ok=True)
        return redirect(url_for('propio.configuracion.index'))

    @propio.post('/pendientes/quitar')
    def quitar_pendiente():
        ventas_auto.quitar_pendiente(request.form.get('pedido', ''), request.form.get('item', ''))
        return redirect(url_for('propio.salidas.index'))

    for modulo in (dashboard, productos, stock, etiquetas, entradas, salidas, gastos, mercadolibre, configuracion, api):
        propio.register_blueprint(modulo.bp)
    app.register_blueprint(propio)
    util.registrar(app)

    @app.context_processor
    def base_propio():
        return {'propio_base': PREFIJO}

    ventas_auto.activar_ml()

    app.extensions['inventario_propio'] = {'registrar_venta': ventas_auto.registrar_venta,
                                           'orden_ml': ventas_auto.orden_ml}
