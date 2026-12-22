# Yaproductos — catálogo y tienda (Flask)

Catálogo público con carrito y pago Mercado Pago, sincronizado con Mercado Libre, y panel de administración (inventario, publicaciones, etiquetas, reportes y respaldos).

## Estructura

```
app.py              Entrada: crea la app, rutas del catálogo y del panel (gunicorn app:app)
configurar.py       Script local: genera la contraseña del panel y SECRET_KEY en .env
tienda/             Módulos de la aplicación
  mercadolibre.py     Conexión OAuth, sincronización y notificaciones de ML
  categorias_ml.py    Clasificación automática de categorías
  publicaciones.py    Registro de publicaciones y primeras ventas
  editor_ml.py        Edición de publicaciones en ML
  inventario.py       Inventario y API de stock
  reportes.py         Dashboard, ventas, etiquetas y costos
  desglose_envios.py  Desglose de costos de envío
  preparacion.py      Preparación de pedidos
  excel_reportes.py   Exportación a Excel
  pagos.py            Carrito, Mercado Pago y descuento de compra directa
  notificaciones.py   Aviso de venta por WhatsApp (CallMeBot)
  seo.py              Open Graph, JSON-LD, sitemap.xml y robots.txt
  propio/             Inventario propio (kardex): productos, compras, ventas, gastos y etiquetas.
                      Base aparte DATA_DIR/inventario.db; las ventas web entran solas como salida "Web"
  imagenes.py         Carga y descarga segura de fotos
  respaldos.py        Respaldo y restauración del catálogo
templates/          Páginas (catálogo, producto, panel)
  partials/           Fragmentos reutilizables: carrito y botones de compartir
static/
  css/                style.css (base), tienda.css (tema), pedidos_panel.css
  js/                 app.js (carruseles y panel), carrito.js
  img/                Fotos de portada por defecto
tests/              Pruebas (pytest) y prueba del carrusel (node)
docs/               Guías de configuración e historial de actualizaciones
```

## Correr en local

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python configurar.py      # contraseña del panel
python app.py             # http://127.0.0.1:5000
```

Variables de entorno: ver `.env.example`.

## Pruebas

```powershell
pip install pytest
python -m pytest -q
node tests/carousel.test.cjs
```

## Render

- Start Command: `gunicorn --workers 1 --threads 4 app:app`
- Disco persistente montado en `/var/data` con `DATA_DIR=/var/data`.

## Ajustes rápidos

- Descuento compra directa: `DISCOUNT_MIN` y `DISCOUNT_RATE` al inicio de `tienda/pagos.py`.
- Monto de la compra de prueba: `TEST_CART_AMOUNT` en el mismo archivo.
- Colores: variables `:root` al inicio de `static/css/tienda.css`.

## Guías (docs/)

- `CONECTAR_MERCADO_LIBRE.md` — conectar la cuenta de ML
- `CONFIGURAR_PAGOS_MERCADO_PAGO.md` — activar Mercado Pago
- `LEEME_CATALOGO.md` — primera instalación del catálogo
- Las demás guías (`ACTUALIZAR_GANANCIA`, `EDITAR_PUBLICACIONES`, `ETIQUETAS_MERCADO_LIBRE`, `INTEGRACION_INVENTARIO`, `PREPARAR_PEDIDOS`, `LEEME_VERSION_COMPLETA`) describen actualizaciones anteriores; sus listas de archivos usan las rutas antiguas, antes de `tienda/`.
