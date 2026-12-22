"""Importa productos y compras desde Excel.

Se valida el archivo completo antes de guardar: si una fila tiene error no se importa nada,
así se puede corregir y volver a subir sin duplicar.
"""
import csv
import io
import unicodedata
from datetime import date, datetime, timedelta

from openpyxl import load_workbook

from tienda.propio.repo import movimientos, productos
from tienda.propio.web.util import numero

# campo -> encabezados aceptados (sin tildes, minúsculas). El primero va en la plantilla.
COLS_PRODUCTOS = {
    "codigo": ["Código", "codigo de barra", "codigo barra", "sku", "cod", "codigo producto"],
    "nombre": ["Nombre", "producto", "descripcion", "nombre producto", "titulo"],
    "categoria": ["Categoría", "categorias", "familia", "tipo"], "talla": ["Talla"], "color": ["Color"], "bodega": ["Bodega"],
    "ubicacion": ["Ubicación"], "codigo_ml": ["Código ML", "codigo mercado libre", "sku ml", "mlc", "id publicacion"],
    "alto_cm": ["Alto", "alto cm", "alto (cm)"], "ancho_cm": ["Ancho", "ancho cm", "ancho (cm)"],
    "largo_cm": ["Largo", "largo cm", "largo (cm)"], "peso_g": ["Peso g", "peso", "peso (g)"],
}
OBLIG_PRODUCTOS = ("codigo", "nombre")
SIN_CATEGORIA = "Sin categoría"

COLS_ENTRADAS = {
    "fecha": ["Fecha"], "codigo": ["Código", "codigo ml", "sku"], "cantidad": ["Cantidad", "cant"],
    "costo": ["Costo unitario (c/IVA)", "costo unitario", "costo", "costo u"],
    "doc_tipo": ["Tipo documento", "tipo doc", "documento tipo"],
    "documento": ["N° documento", "documento", "n documento", "factura"], "nota": ["Nota"],
}
OBLIG_ENTRADAS = ("fecha", "codigo", "cantidad", "costo")
DOCUMENTOS = {"factura": True, "boleta": False, "sin documento": False, "": False}

EJEMPLO_PRODUCTOS = ["YP000001", "Traje huaso niño", "Disfraces", "8", "Café", "Nico", "Caja 1", "",
                     30, 25, 5, 400]
EJEMPLO_ENTRADAS = [date.today(), "YP000001", 10, 11900, "Factura", "12345", ""]


def _norm(texto):
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(t.lower().replace(".", " ").replace("°", " ").split())


def _texto(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():  # códigos numéricos: 7801234 y no 7801234.0
        v = int(v)
    return str(v).strip()


def _num(v, tipo=float):
    if v in (None, ""):
        return None
    return tipo(v) if isinstance(v, (int, float)) else numero(v, tipo)


def _fecha(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # fecha de Excel guardada como número (.xls)
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()
    t = _texto(v)
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%m-%y", "%d/%m/%y"):
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"fecha '{t}' no válida (usa DD-MM-AAAA)")


def _hojas(archivo):
    """Filas de cada hoja del archivo (.xlsx, .xls o .csv)."""
    nombre = (archivo.filename or "").lower()
    if nombre.endswith(".csv"):
        crudo = archivo.read()
        try:
            texto = crudo.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = crudo.decode("latin-1")  # CSV guardado por Excel en Windows
        sep = ";" if texto.split("\n", 1)[0].count(";") >= texto.split("\n", 1)[0].count(",") else ","
        return [list(csv.reader(io.StringIO(texto), delimiter=sep))]
    if nombre.endswith(".xls"):
        try:
            import xlrd
        except ImportError:
            raise ValueError("Archivo .xls antiguo: ábrelo en Excel y guárdalo como .xlsx (o instala xlrd)") from None
        libro = xlrd.open_workbook(file_contents=archivo.read())
        return [[h.row_values(i) for i in range(h.nrows)] for h in libro.sheets()]
    try:
        libro = load_workbook(archivo, read_only=True, data_only=True)
    except Exception as ex:
        raise ValueError(f"No pude leer el archivo ({ex}). Guárdalo como .xlsx o .csv") from None
    return [list(h.iter_rows(values_only=True)) for h in libro.worksheets]


def _leer(archivo, columnas, obligatorias):
    """-> [(n_fila, {campo: valor})]. Busca el encabezado en cualquier hoja, dentro de las primeras 15 filas."""
    alias = {_norm(a): campo for campo, nombres in columnas.items() for a in nombres}
    mejor = None  # (columnas encontradas, hoja, fila del encabezado, indices)
    for filas in _hojas(archivo):
        for n, fila in enumerate(filas[:15]):
            indices = {}
            for i, h in enumerate(fila):
                campo = alias.get(_norm(h))
                if campo and campo not in indices:
                    indices[campo] = i
            if not mejor or len(indices) > mejor[0]:
                mejor = (len(indices), filas, n, indices)
    if not mejor or not mejor[0]:
        raise ValueError("No encontré los encabezados (Código, Nombre…). Descarga la plantilla para ver el formato.")
    _, filas, inicio, indices = mejor
    faltan = [columnas[c][0] for c in obligatorias if c not in indices]
    if faltan:
        raise ValueError("Faltan columnas: " + ", ".join(faltan) + ". Columnas encontradas: "
                         + ", ".join(columnas[c][0] for c in indices) + ". Descarga la plantilla.")
    datos = []
    for n, fila in enumerate(filas[inicio + 1:], start=inicio + 2):
        if not any(v not in (None, "") for v in fila):
            continue  # fila vacía
        datos.append((n, {c: fila[i] if i < len(fila) else None for c, i in indices.items()}))
    if not datos:
        raise ValueError("El Excel no tiene filas con datos bajo los encabezados")
    return datos


def _revisar(datos, preparar):
    """Aplica preparar a cada fila; junta todos los errores en vez de parar en el primero."""
    listas, errores = [], []
    for n, fila in datos:
        try:
            listas.append(preparar(fila))
        except (ValueError, TypeError) as ex:
            errores.append(f"Fila {n}: {ex}")
    if errores:
        extra = f"\n… y {len(errores) - 15} más" if len(errores) > 15 else ""
        raise ValueError("No se importó nada. Corrige y vuelve a subir:\n" + "\n".join(errores[:15]) + extra)
    return listas


# ---------- productos ----------
def importar_productos(archivo):
    """Crea los productos nuevos y actualiza los que ya existen (por código). Devuelve (nuevos, actualizados)."""
    vistos = set()

    def preparar(fila):
        d = {c: _texto(fila.get(c)) for c in COLS_PRODUCTOS if c not in ("alto_cm", "ancho_cm", "largo_cm", "peso_g")}
        d["categoria"] = d.get("categoria") or SIN_CATEGORIA
        for c in OBLIG_PRODUCTOS:
            if not d[c]:
                raise ValueError(f"falta {COLS_PRODUCTOS[c][0]}")
        if not d["codigo"].isascii() or " " in d["codigo"]:
            raise ValueError(f"código '{d['codigo']}' con tildes o espacios")
        if d["codigo"] in vistos:
            raise ValueError(f"código {d['codigo']} repetido en el archivo")
        vistos.add(d["codigo"])
        for c, tipo in (("alto_cm", float), ("ancho_cm", float), ("largo_cm", float), ("peso_g", int)):
            try:
                d[c] = _num(fila.get(c), tipo)
            except ValueError:
                raise ValueError(f"{COLS_PRODUCTOS[c][0]} debe ser un número") from None
        existente = productos.por_codigo(d["codigo"])
        if existente and existente["codigo"] != d["codigo"]:  # coincidió con un código ML
            existente = None
        d["foto"] = existente["foto"] if existente else None  # no se pierden las fotos
        return d, existente["id"] if existente else None

    filas = _revisar(_leer(archivo, COLS_PRODUCTOS, OBLIG_PRODUCTOS), preparar)
    for d, pid in filas:
        productos.guardar(d, pid)
    actualizados = sum(1 for _, pid in filas if pid)
    return len(filas) - actualizados, actualizados


# ---------- entradas / compras ----------
def importar_entradas(archivo):
    """Registra una compra por fila. El producto se busca por código propio o de Mercado Libre."""
    def preparar(fila):
        codigo = _texto(fila.get("codigo"))
        p = productos.por_codigo(codigo) if codigo else None
        if not p:
            raise ValueError(f"no existe el producto '{codigo}' (créalo o impórtalo primero)")
        try:
            cantidad = _num(fila.get("cantidad"), int)
            costo = _num(fila.get("costo"))
        except ValueError:
            raise ValueError("cantidad y costo deben ser números") from None
        if not cantidad or cantidad <= 0:
            raise ValueError("la cantidad debe ser mayor a 0")
        if costo is None or costo < 0:
            raise ValueError("falta el costo unitario")
        tipo = _norm(fila.get("doc_tipo"))
        if tipo not in DOCUMENTOS:
            raise ValueError(f"tipo documento '{fila.get('doc_tipo')}': usa Factura, Boleta o Sin documento")
        return (p["id"], _fecha(fila.get("fecha")), cantidad, costo, DOCUMENTOS[tipo],
                _texto(fila.get("documento")), _texto(fila.get("nota")))

    filas = _revisar(_leer(archivo, COLS_ENTRADAS, OBLIG_ENTRADAS), preparar)
    for datos in filas:
        movimientos.entrada(*datos)
    return len(filas), sum(f[2] for f in filas)


def plantilla(columnas, ejemplo):
    """Hoja de ejemplo con los encabezados que entiende el importador."""
    cols = [(c, nombres[0]) for c, nombres in columnas.items()]
    return [("Plantilla", cols, [dict(zip(columnas, ejemplo))], ())]
