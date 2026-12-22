"""Buscador del catálogo: sin importar tildes ni mayúsculas, palabra por palabra, en nombre, descripción y categoría.

"polera nina" encuentra "Polera Niña"; "puzzles arbol" encuentra "Puzzle Árboles"; el orden de las palabras no importa.
"""
import re
import unicodedata

CAMPOS = "normalizar(p.nombre || ' ' || p.descripcion || ' ' || c.nombre)"


def normalizar(texto):
    t = unicodedata.normalize('NFKD', str(texto or '').casefold())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def raiz(palabra):
    """Quita el plural para que "poleras" y "polera", o "arboles" y "arbol", se encuentren igual."""
    for fin in ('es', 's'):
        if palabra.endswith(fin) and len(palabra) - len(fin) >= 3:
            return palabra[:-len(fin)]
    return palabra


def condicion(q):
    """Devuelve (sql, parámetros): todas las palabras deben aparecer."""
    palabras = [raiz(w) for w in re.findall(r'\w+', normalizar(q))][:8]
    if not palabras:
        return '1=1', []
    return ' AND '.join([f'{CAMPOS} LIKE ?'] * len(palabras)), [f'%{w}%' for w in palabras]
