from tienda.propio.db import consultar, uno, ejecutar

# tabla -> (tabla que la usa, columna)
TABLAS = {"categorias": ("productos", "categoria_id"), "bodegas": ("productos", "bodega_id"),
          "ubicaciones": ("productos", "ubicacion_id"), "categorias_gasto": ("gastos", "categoria_id")}


def _validar(tabla):
    if tabla not in TABLAS:
        raise ValueError(f"Tabla no permitida: {tabla}")


def listar(tabla):
    _validar(tabla)
    return [f["nombre"] for f in consultar(f"SELECT nombre FROM {tabla} ORDER BY nombre")]


def listar_con_uso(tabla):
    _validar(tabla)
    uso, col = TABLAS[tabla]
    return consultar(
        f"""SELECT t.id, t.nombre, COUNT(u.id) AS en_uso
            FROM {tabla} t LEFT JOIN {uso} u ON u.{col} = t.id
            GROUP BY t.id, t.nombre ORDER BY t.nombre""")


def _existe(tabla, nombre, excepto=0):
    return uno(f"SELECT id FROM {tabla} WHERE nombre = %s AND id <> %s", (nombre, excepto))


def agregar(tabla, nombre):
    _validar(tabla)
    nombre = nombre.strip()
    if not nombre:
        raise ValueError("Escribe un nombre")
    if _existe(tabla, nombre):
        raise ValueError(f"'{nombre}' ya existe")
    return ejecutar(f"INSERT INTO {tabla} (nombre) VALUES (%s)", (nombre,))


def renombrar(tabla, id_, nombre):
    _validar(tabla)
    nombre = nombre.strip()
    if not nombre:
        raise ValueError("Escribe un nombre")
    if _existe(tabla, nombre, id_):
        raise ValueError(f"'{nombre}' ya existe")
    ejecutar(f"UPDATE {tabla} SET nombre = %s WHERE id = %s", (nombre, id_))


def eliminar(tabla, id_):
    _validar(tabla)
    uso, col = TABLAS[tabla]
    usos = uno(f"SELECT COUNT(*) AS n FROM {uso} WHERE {col} = %s", (id_,))["n"]
    if usos:
        raise ValueError(f"No se puede eliminar: está usado en {usos} registro(s) de {uso}. Cámbialos primero.")
    ejecutar(f"DELETE FROM {tabla} WHERE id = %s", (id_,))


def id_de(tabla, nombre):
    """Devuelve el id; si el nombre no existe lo crea."""
    _validar(tabla)
    nombre = (nombre or "").strip()
    if not nombre:
        return None
    fila = uno(f"SELECT id FROM {tabla} WHERE nombre = %s", (nombre,))
    return fila["id"] if fila else ejecutar(f"INSERT INTO {tabla} (nombre) VALUES (%s)", (nombre,))
