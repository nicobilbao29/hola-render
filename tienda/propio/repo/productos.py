from tienda.propio.db import consultar, uno, ejecutar
from tienda.propio.repo.catalogos import id_de

CAMPOS = ("codigo", "nombre", "talla", "color", "alto_cm", "ancho_cm", "largo_cm", "peso_g",
          "codigo_ml", "foto")


def buscar(texto=""):
    t = f"%{texto.strip()}%"
    return consultar(
        """SELECT * FROM v_stock
           WHERE codigo LIKE %s OR nombre LIKE %s OR codigo_ml LIKE %s
              OR bodega LIKE %s OR ubicacion LIKE %s
           ORDER BY nombre""", (t,) * 5)


def stock(texto="", solo_con_stock=False):
    t = f"%{texto.strip()}%"
    filtro = "AND stock > 0" if solo_con_stock else ""
    return consultar(
        f"""SELECT *, stock * costo_prom AS valor FROM v_stock
            WHERE (codigo LIKE %s OR nombre LIKE %s OR bodega LIKE %s OR ubicacion LIKE %s) {filtro}
            ORDER BY nombre""", (t,) * 4)


def por_codigo(codigo):
    """Busca por código propio o de Mercado Libre (lo que lee la pistola)."""
    return uno("SELECT * FROM v_stock WHERE codigo = %s OR codigo_ml = %s", (codigo, codigo))


def obtener(pid):
    return uno("SELECT * FROM v_stock WHERE id = %s", (pid,))


def guardar(d, pid=None):
    codigo = (d.get("codigo") or "").strip()
    if not codigo:
        raise ValueError("El código es obligatorio: pistoléalo o escríbelo")
    if not codigo.isascii() or " " in codigo:
        raise ValueError("El código solo puede tener letras sin tilde, números y guiones (sin espacios)")
    if not codigo_disponible(codigo, pid):
        raise ValueError(f"El código {codigo} ya lo tiene otro producto")
    cols = CAMPOS + ("categoria_id", "bodega_id", "ubicacion_id")
    valores = [None if d.get(c) in (None, "") else d[c] for c in CAMPOS] + [
        id_de("categorias", d.get("categoria")),
        id_de("bodegas", d.get("bodega")),
        id_de("ubicaciones", d.get("ubicacion")),
    ]
    if pid:
        sets = ", ".join(f"{c} = %s" for c in cols)
        ejecutar(f"UPDATE productos SET {sets} WHERE id = %s", (*valores, pid))
    else:
        marcas = ", ".join(["%s"] * len(cols))
        pid = ejecutar(f"INSERT INTO productos ({', '.join(cols)}) VALUES ({marcas})", valores)
    return pid


def eliminar(pid):
    n = uno("SELECT COUNT(*) AS n FROM movimientos WHERE producto_id = %s", (pid,))["n"]
    if n:
        raise ValueError(f"No se puede eliminar: tiene {n} entrada(s)/salida(s). Elimínalas primero.")
    ejecutar("DELETE FROM productos WHERE id = %s", (pid,))


def codigo_disponible(codigo, pid=None):
    return not uno("SELECT id FROM productos WHERE codigo = %s AND id <> %s", (codigo, pid or 0))

