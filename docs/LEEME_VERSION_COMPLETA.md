# YA Productos — catálogo completo con Inventario ML y editor

Este paquete reúne el proyecto `hola-render-inventario-integrado` y las dos actualizaciones posteriores (fotos/Excel y editor). Contiene todo el código del catálogo, incluidas sus dependencias internas `desglose_envios.py`, `excel_reportes.py` y `publicaciones.py`. No contiene el código de la aplicación web de inventario independiente, datos, ni credenciales.

## Nueva rama (PowerShell)
Desde el repositorio `hola-render-subida` existente, con el árbol limpio:

```powershell
git switch prueba-conexion-ml
git pull --ff-only origin prueba-conexion-ml
git switch -c prueba-editor-ml
Expand-Archive -Path "$HOME\Downloads\hola-render-editor-completo.zip" -DestinationPath . -Force
git status
git diff --stat
```

El ZIP se extrae directamente en la raíz, sin carpeta adicional. Antes de confirmar, compara los cambios con tu rama actual: el paquete es una combinación de los tres ZIP disponibles, no una lectura de tu repositorio remoto. Si hay cambios posteriores propios, consérvalos. No subas archivos `.env`, datos ni credenciales.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests
```

Si las pruebas pasan y los cambios son los esperados:

```powershell
git add -- '*.py' '*.md' templates/ static/ tests/ requirements.txt .gitignore
git diff --cached --stat
git commit -m "Integrar editor completo de publicaciones Mercado Libre"
git push -u origin prueba-editor-ml
```

La nueva rama no cambia `main` ni `prueba-conexion-ml`. Para probar en Render, primero respalda el servicio. No conectes dos instancias independientes a la misma copia de las credenciales OAuth ni cambies el callback sin planificarlo. Cambiar la rama de despliegue del servicio existente sí puede afectar la página en producción. Las pruebas locales simuladas no requieren credenciales reales. Los cambios de precio, descripción, fotos y stock contra Mercado Libre son reales. Las restricciones del editor están en EDITAR_PUBLICACIONES.md. Las instrucciones de ramas de los documentos anteriores corresponden a sus respectivas actualizaciones parciales.

Verificación del paquete: sintaxis de Python y plantillas Jinja correcta. No se pudieron ejecutar las pruebas Flask por dependencias no instaladas en el entorno de preparación. No se probó la edición real en Mercado Libre ni se desplegó el paquete.

## Publicaciones pausadas y activación

- Desde el panel Mercado Libre pulsa Importar y actualizar productos. La búsqueda general se complementa con una búsqueda explícita de pausadas, sin duplicar IDs.
- Inventario ML: filtra Todas, Activas, Pausadas o Cerradas. Excel sigue exportando todas las publicaciones vinculadas.
- Pulsa Activar o Pausar tras confirmar. La API vuelve a consultar el estado y la cantidad real antes de escribir, verifica la respuesta y encola la actualización del catálogo.
- La activación exige stock positivo; si hay moderaciones o subestados no reconocidos, revisa el caso en Mercado Libre. No se reactivan publicaciones cerradas. Mercado Libre puede activar automáticamente al reponer stock de publicaciones pausadas por falta de stock.
- No se modifican credenciales ni callbacks. Conserva DATA_DIR y su disco persistente.
- Documentación: https://developers.mercadolibre.cl/producto-sincroniza-modifica-publicaciones y https://developers.mercadolibre.cl/items-y-busquedas
