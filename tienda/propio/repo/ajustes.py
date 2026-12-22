from tienda.propio.db import consultar, ejecutar


def obtener():
    return {f["clave"]: f["valor"] for f in consultar("SELECT clave, valor FROM ajustes")}


def guardar(valores):
    for clave, valor in valores.items():
        ejecutar("""INSERT INTO ajustes (clave, valor) VALUES (%s, %s)
                    ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor""", (clave, str(valor).strip()))
