from tienda.propio.config import IVA
from tienda.propio.db import consultar, uno, ejecutar
from tienda.propio.repo.catalogos import id_de

NETO = "ROUND(g.monto / (1 + g.iva_pct / 100))"


def listar(desde, hasta, texto=""):
    t = f"%{texto.strip()}%"
    return consultar(
        f"""SELECT g.id, g.fecha, c.nombre AS tipo, g.descripcion, g.documento,
                   {NETO} AS neto, g.monto - {NETO} AS iva, g.monto
            FROM gastos g JOIN categorias_gasto c ON c.id = g.categoria_id
            WHERE g.fecha BETWEEN %s AND %s AND (c.nombre LIKE %s OR g.descripcion LIKE %s)
            ORDER BY g.fecha DESC, g.id DESC""", (desde, hasta, t, t))


def por_tipo(desde, hasta):
    return consultar(
        """SELECT c.nombre AS tipo, COUNT(*) AS cantidad, SUM(g.monto) AS total
           FROM gastos g JOIN categorias_gasto c ON c.id = g.categoria_id
           WHERE g.fecha BETWEEN %s AND %s GROUP BY c.nombre ORDER BY total DESC""", (desde, hasta))


def obtener(gid):
    return uno("""SELECT g.*, c.nombre AS tipo FROM gastos g
                  JOIN categorias_gasto c ON c.id = g.categoria_id WHERE g.id = %s""", (gid,))


def guardar(fecha, tipo, descripcion, monto, con_factura, documento="", gid=None):
    if not tipo.strip():
        raise ValueError("Indica el tipo de gasto")
    if monto <= 0:
        raise ValueError("El monto debe ser mayor a 0")
    valores = (fecha, id_de("categorias_gasto", tipo), descripcion, monto, IVA if con_factura else 0, documento)
    if gid:
        ejecutar("""UPDATE gastos SET fecha = %s, categoria_id = %s, descripcion = %s, monto = %s,
                    iva_pct = %s, documento = %s WHERE id = %s""", (*valores, gid))
        return gid
    return ejecutar("""INSERT INTO gastos (fecha, categoria_id, descripcion, monto, iva_pct, documento)
                       VALUES (%s, %s, %s, %s, %s, %s)""", valores)


def eliminar(gid):
    ejecutar("DELETE FROM gastos WHERE id = %s", (gid,))
