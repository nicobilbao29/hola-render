# Edición de publicaciones desde Inventario ML

Actualización sobre la versión con fotos y exportación Excel. Copiar los seis archivos conservando sus rutas en el repositorio `hola-render-subida` (rama `prueba-conexion-ml`). No copiar bases de datos ni cambiar OAuth o variables de Render.

Desde Inventario ML, buscar una publicación y pulsar **Editar publicación**. Se consulta el valor real de Mercado Libre. Guardar cada sección por separado; se exige confirmación. Para fotografías, posición 0 retira, 1 es portada (orden ascendente), y una nueva foto JPG/PNG se agrega al final. Máximo 5 MB por foto. Los cambios se verifican y se encolan para actualizar el catálogo. El stock no se modifica desde el editor; conserva su formulario original.

Restricciones: el editor no opera sobre variaciones; no edita títulos de productos de usuario, de catálogo ni con ventas; tampoco modifica contenido descriptivo/fotos de publicaciones de catálogo. No desactiva precios automáticos. Si el endpoint de automatización no permite confirmar el estado (salvo 404), bloquea el cambio de precio. No crea publicaciones ni modifica atributos de categoría. Los datos compartidos por User Product pueden propagarse a otros ítems. Mercado Libre puede imponer otras restricciones. El catálogo local conserva sus límites previos de nombre y descripción.

Prueba local (con dependencias instaladas): `python -m unittest discover -s tests -p "test_editor_ml.py"`. Los tests simulan la API, no realizan cambios reales. Para probar en Render, respalda primero, despliega y verifica una sola publicación con cambios intencionales. No guardar fotos ni precios de prueba que no correspondan a tu venta real.

PowerShell (dentro de hola-render-subida):

```
git add app.py inventario.py editor_ml.py templates/inventario.html templates/inventario_editar.html tests/test_editor_ml.py EDITAR_PUBLICACIONES.md
git status
git commit -m "Agregar editor de publicaciones Mercado Libre"
git push origin prueba-conexion-ml
```
