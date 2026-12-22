-- La app ejecuta este archivo sola al iniciar (python app.py)
-- Ojo: montos con decimales en REAL para que 19 / 100 no dé 0 (división entera de SQLite)
CREATE TABLE IF NOT EXISTS categorias  (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS bodegas     (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS ubicaciones (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE);

INSERT OR IGNORE INTO categorias  (nombre) VALUES ('Ropa'), ('Vestuario'), ('Disfraces');
INSERT OR IGNORE INTO bodegas     (nombre) VALUES ('Nico'), ('Gonza'), ('Katy');
INSERT OR IGNORE INTO ubicaciones (nombre) VALUES ('Caja 1'), ('Caja 2'), ('Caja 3'), ('Colgador');

CREATE TABLE IF NOT EXISTS productos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo        TEXT UNIQUE,                     -- código de barra propio o pistoleado
    nombre        TEXT NOT NULL,
    categoria_id  INTEGER NOT NULL REFERENCES categorias(id),
    talla         TEXT,
    color         TEXT,
    alto_cm       REAL,                            -- medidas del paquete (como Mercado Libre)
    ancho_cm      REAL,
    largo_cm      REAL,
    peso_g        INTEGER,
    bodega_id     INTEGER REFERENCES bodegas(id),
    ubicacion_id  INTEGER REFERENCES ubicaciones(id),
    codigo_ml     TEXT,                            -- código / SKU de Mercado Libre
    foto          TEXT,
    creado        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_productos_ml ON productos (codigo_ml);

-- Entradas y salidas en una sola tabla: el stock es la suma
CREATE TABLE IF NOT EXISTS movimientos (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    producto_id     INTEGER NOT NULL REFERENCES productos(id),
    tipo            TEXT NOT NULL CHECK (tipo IN ('ENTRADA', 'SALIDA')),
    fecha           TEXT NOT NULL,                     -- AAAA-MM-DD
    cantidad        INTEGER NOT NULL,
    costo_unitario  REAL NOT NULL DEFAULT 0,           -- neto. En SALIDA = costo promedio al vender
    precio_unitario INTEGER NOT NULL DEFAULT 0,        -- venta, con IVA
    iva_pct         REAL NOT NULL DEFAULT 0,
    canal           TEXT,
    orden_ml        TEXT,
    documento       TEXT,
    nota            TEXT
);
CREATE INDEX IF NOT EXISTS ix_mov_producto ON movimientos (producto_id, tipo);
CREATE INDEX IF NOT EXISTS ix_mov_fecha ON movimientos (fecha);

-- Varios costos por venta (comisión ML, cargo fijo, envío...)
CREATE TABLE IF NOT EXISTS costos_venta (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    movimiento_id INTEGER NOT NULL REFERENCES movimientos(id) ON DELETE CASCADE,
    concepto      TEXT NOT NULL,
    monto         INTEGER NOT NULL
);

-- Gastos del negocio (sueldos, luz, agua, bencina...)
CREATE TABLE IF NOT EXISTS categorias_gasto (id INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE);
INSERT OR IGNORE INTO categorias_gasto (nombre) VALUES
    ('Sueldos'), ('Luz'), ('Agua'), ('Bencina'), ('Arriendo'), ('Internet y teléfono'), ('Embalaje'), ('Otros');

CREATE TABLE IF NOT EXISTS gastos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha         TEXT NOT NULL,
    categoria_id  INTEGER NOT NULL REFERENCES categorias_gasto(id),
    descripcion   TEXT,
    monto         INTEGER NOT NULL,                    -- total pagado (con IVA si tiene factura)
    iva_pct       REAL NOT NULL DEFAULT 0,             -- 19 con factura, 0 sin factura
    documento     TEXT
);
CREATE INDEX IF NOT EXISTS ix_gastos_fecha ON gastos (fecha);

-- Ajustes que el usuario cambia desde la app (Configuración)
CREATE TABLE IF NOT EXISTS ajustes (clave TEXT PRIMARY KEY, valor TEXT NOT NULL);
INSERT OR IGNORE INTO ajustes (clave, valor) VALUES
    ('marca', 'Yaproductos Spa'), ('telefono', '+56 9 7945 5061'),
    ('etiqueta_ancho_mm', '60'), ('etiqueta_alto_mm', '40'), ('dpi', '203');

DROP VIEW IF EXISTS v_stock;
CREATE VIEW v_stock AS
SELECT p.id, p.codigo, p.nombre, c.nombre AS categoria, p.talla, p.color,
       p.alto_cm, p.ancho_cm, p.largo_cm, p.peso_g,
       b.nombre AS bodega, u.nombre AS ubicacion, p.codigo_ml, p.foto,
       COALESCE(s.stock, 0)      AS stock,
       COALESCE(s.costo_prom, 0) AS costo_prom
FROM productos p
JOIN categorias c       ON c.id = p.categoria_id
LEFT JOIN bodegas b     ON b.id = p.bodega_id
LEFT JOIN ubicaciones u ON u.id = p.ubicacion_id
LEFT JOIN (
    SELECT producto_id,
           SUM(CASE WHEN tipo = 'ENTRADA' THEN cantidad ELSE -cantidad END) AS stock,
           SUM(CASE WHEN tipo = 'ENTRADA' THEN cantidad * costo_unitario ELSE 0 END)
             / NULLIF(SUM(CASE WHEN tipo = 'ENTRADA' THEN cantidad ELSE 0 END), 0) AS costo_prom
    FROM movimientos GROUP BY producto_id
) s ON s.producto_id = p.id;

DROP VIEW IF EXISTS v_ventas;
CREATE VIEW v_ventas AS
SELECT m.id, m.fecha, p.codigo, p.nombre, m.canal, m.orden_ml, m.cantidad,
       m.cantidad * m.precio_unitario                                AS venta_bruta,
       ROUND(m.cantidad * m.precio_unitario / (1 + m.iva_pct / 100)) AS venta_neta,
       ROUND(m.cantidad * m.costo_unitario)                          AS costo_producto,
       COALESCE(c.total, 0)                                          AS costos_extra,
       ROUND(m.cantidad * m.precio_unitario / (1 + m.iva_pct / 100))
         - ROUND(m.cantidad * m.costo_unitario) - COALESCE(c.total, 0) AS ganancia
FROM movimientos m
JOIN productos p ON p.id = m.producto_id
LEFT JOIN (SELECT movimiento_id, SUM(monto) AS total FROM costos_venta GROUP BY movimiento_id) c
       ON c.movimiento_id = m.id
WHERE m.tipo = 'SALIDA';

-- Ventas automáticas (web o Mercado Libre) que no se pudieron registrar solas
CREATE TABLE IF NOT EXISTS ventas_pendientes (
    canal    TEXT NOT NULL,
    pedido   TEXT NOT NULL,
    item     TEXT NOT NULL,
    nombre   TEXT NOT NULL,
    cantidad INTEGER NOT NULL,
    fecha    TEXT NOT NULL,
    motivo   TEXT NOT NULL,
    PRIMARY KEY (pedido, item)
);
