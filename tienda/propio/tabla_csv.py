"""Tablas de medidas como archivo CSV (se abre en Excel): descargar con un nombre y volver a cargar."""
import csv
import io
import re
import unicodedata

from flask import Response


def _norm(t):
    t = unicodedata.normalize('NFKD', str(t or '').casefold())
    return re.sub(r'[^a-z0-9]', '', ''.join(c for c in t if not unicodedata.combining(c)))


def descargar(columnas, form, filas, nombre):
    """CSV con las filas que tienen datos. Separador ';' para que Excel en español lo abra en columnas."""
    b = io.StringIO()
    w = csv.writer(b, delimiter=';')
    w.writerow([c['nombre'] for c in columnas])
    for i in range(filas):
        fila = [form.get(f"c_{i}_{c['id']}", '').strip() for c in columnas]
        if any(fila):
            w.writerow(fila)
    archivo = re.sub(r'[^\w\- ]', '', nombre).strip()[:60] or 'tabla'
    return Response('\ufeff' + b.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{archivo}.csv"'})


def leer(archivo, columnas, filas):
    """Lee un CSV descargado antes (o hecho en Excel) y devuelve los campos del formulario c_{fila}_{columna}."""
    if not archivo or not archivo.filename:
        raise ValueError('Elige el archivo de la tabla (.csv)')
    texto = archivo.read(200_000).decode('utf-8-sig', errors='replace')
    separador = ';' if texto.count(';') >= texto.count(',') else ','
    renglones = [r for r in csv.reader(io.StringIO(texto), delimiter=separador) if any(x.strip() for x in r)]
    if len(renglones) < 2:
        raise ValueError('La tabla está vacía')
    por_nombre = {_norm(c['nombre']): c['id'] for c in columnas} | {_norm(c['id']): c['id'] for c in columnas}
    ids = [por_nombre.get(_norm(h)) for h in renglones[0]]
    if not any(ids):
        raise ValueError('Las columnas del archivo no calzan con las de esta guía (¿es de otro tipo de prenda?)')
    campos = {f"c_{i}_{c['id']}": '' for i in range(filas) for c in columnas}  # limpia lo que había
    for i, r in enumerate(renglones[1:filas + 1]):
        for cid, valor in zip(ids, r):
            if cid:
                campos[f'c_{i}_{cid}'] = valor.strip()
    return campos
