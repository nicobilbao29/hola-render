"""Formatos, manejo de errores y Excel compartidos por todas las páginas."""
import functools
import os
import sqlite3
from datetime import date

from flask import flash, redirect, request, send_file, session, url_for

from tienda.propio import excel
from tienda.propio.config import IVA

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def hoy():
    return date.today().isoformat()


def pesos(v):
    v = float(v or 0)
    return ("-" if v < 0 else "") + f"${abs(v):,.0f}".replace(",", ".")


def entero(v):
    return f"{int(v or 0):,}".replace(",", ".")


def numero(texto, tipo=float):
    """Acepta '12.990', '$12.990' o '12990'."""
    limpio = str(texto or "").replace("$", "").replace(".", "").replace(",", ".").strip()
    try:
        return tipo(limpio or 0)
    except ValueError:
        raise ValueError(f"'{texto}' no es un número válido") from None


def con_errores(fn):
    """POST: un error se muestra como aviso, se vuelve a la página y el formulario queda lleno."""
    @functools.wraps(fn)
    def envoltura(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, sqlite3.Error) as ex:
            flash(str(ex), "error")
            session["form"] = request.form.to_dict()
            return redirect(request.referrer or url_for("propio.dashboard.index"))
    return envoltura


def archivo_subido(campo="archivo"):
    a = request.files.get(campo)
    if not a or not a.filename:
        raise ValueError("Elige un archivo Excel para importar")
    return a


def excel_descarga(nombre, hojas):
    """hojas: [(titulo, [(clave, encabezado)], filas, claves_en_pesos)]"""
    from io import BytesIO
    buf = BytesIO()
    excel.guardar(buf, hojas)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"{nombre}_{hoy()}.xlsx", mimetype=XLSX)


def foto_url(ruta):
    """En la base puede estar 'fotos\\abc.jpg' (Windows) o 'fotos/abc.jpg'."""
    return url_for("propio.foto", nombre=os.path.basename(str(ruta).replace("\\", "/")))


def registrar(app):
    app.jinja_env.filters.update(pesos=pesos, entero=entero, foto_url=foto_url)

    @app.context_processor
    def contexto():
        previo = session.pop("form", None)  # datos del formulario que falló

        def v(campo, defecto=""):
            valor = (previo or {}).get(campo, defecto)
            return "" if valor is None else valor
        return {"v": v, "IVA": IVA, "hoy": hoy()}
