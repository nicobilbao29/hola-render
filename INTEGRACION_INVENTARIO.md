# Integración de inventario Mercado Libre

Este ZIP es una actualización del catálogo adjunto hola-render-pruebas-dashboard, no de la aplicación de inventario independiente (su código no fue adjuntado). Conserva las tablas existentes y reutiliza el OAuth del catálogo. No incluye tokens ni datos reales.

## Desplegar
1. Descarga un respaldo del catálogo actual y protege el disco persistente DATA_DIR. No borres practica.db ni mercadolibre_privado.sqlite.
2. Compara con tu rama actual de GitHub: el ZIP adjunto es una instantánea y podría ser anterior a tu producción. Integra los archivos modificados sin reemplazar otros cambios más nuevos: app.py, mercadolibre.py, reportes.py, respaldos.py, templates/admin_base.html. Agrega inventario.py, templates/inventario.html y tests/test_inventario.py.
3. Ejecuta `pip install -r requirements.txt` y `python -m unittest discover -s tests` en tu entorno. No se pudieron ejecutar aquí las pruebas Flask porque sus dependencias no estaban disponibles; sí se verificó la sintaxis.
4. Despliega en Render con la configuración y disco existentes. No agregues ML_ACCESS_TOKEN ni cambies el callback OAuth.
5. Ingresa al admin y abre Inventario ML (`/admin/inventario`). Busca una publicación simple y verifica su cantidad antes de cualquier cambio real.

## Recepción de ventas
En Mercado Libre Developers conserva la URL OAuth existente y verifica que la URL de notificaciones sea `https://hola-render-ln8g.onrender.com/mercadolibre/notificaciones` (si ese sigue siendo tu servicio). Activa los tópicos `items` y `orders_v2`; no elimines otros que utilices, como shipments. La app ya valida application_id y user_id, encola notificaciones y consulta órdenes con OAuth. Ahora, después de importar una orden, agenda también los ítems de esa orden y consulta la disponibilidad vigente; no resta manualmente las unidades. El catálogo es un espejo de la cantidad publicada, no un kardex. La pantalla se actualiza al recargar, después de que se procese la cola. El tiempo depende del worker y de Mercado Libre; la cola de reportes existente puede retrasar las consultas. La sincronización de ventas de respaldo existente depende de que esté habilitada en el panel de reportes.

## Conectar la aplicación de inventario web existente
Opcional: genera una clave propia con `python -c "import secrets; print(secrets.token_urlsafe(48))"` y guárdala como INVENTARIO_API_KEY en Render del catálogo y en el backend de la otra aplicación. No exponerla al navegador ni a GitHub. No es un token de Mercado Libre. Sin ella, la API externa está deshabilitada; el panel admin funciona igualmente.

GET `/api/inventario/stock?item_id=MLC975885084` con cabecera `Authorization: Bearer <clave>` devuelve la cantidad sincronizada, ID, nombre, estado y fecha. Sin item_id devuelve hasta 100 registros; usa `page=2` etc. El backend de inventario puede consultar periódicamente esta API; aún hay que integrar esa lectura a sus tablas existentes. No confundir disponibilidad con cantidad física.

POST `/api/inventario/stock` con la misma autorización y JSON `{"item_id":"MLC975885084","stock_esperado":2,"stock_nuevo":1}` cambia la cantidad real en Mercado Libre. Solo debe ejecutarse con cantidades físicamente verificadas. Si el stock actual no coincide con el esperado, devuelve 409 sin hacer PUT. No repetir automáticamente un PUT con error o timeout; consultar nuevamente. El GET y PUT no son atómicos frente a una venta externa. La implementación bloquea variantes y Full; multiorigen y publicaciones con stock compartido requieren su propio flujo y no deben editarse mediante esta prueba.

## Prueba sin ventas ficticias
- Anota stock de una publicación sin variaciones en Mercado Libre, catálogo e inventario.
- Desde Inventario ML, establece la cantidad física correcta. Verifica en Mercado Libre y recarga el catálogo.
- En la siguiente venta real, revisa el pedido en el dashboard, espera a que se procese la cola y recarga Inventario ML. Debe mostrar la cantidad publicada vigente sin restarla dos veces.
- Para que se refleje en el inventario web independiente, falta conectarlo mediante la API anterior o una integración directa en su backend. No se ha desplegado ni validado ninguna venta real.
