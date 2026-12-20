# Etiquetas de envío

## Uso diario

1. En el administrador abre **Dashboard y estadísticas → Ver e imprimir etiquetas**.
2. Elige las fechas de las ventas. Si faltan ventas, vuelve al dashboard e importa o actualiza el período.
3. Pulsa **Consultar estados en Mercado Libre**. El servidor consulta en segundo plano hasta 50 envíos de la página y busca hasta 50 ventas sin envío vinculado. Pulsa **Recargar resultados** para ver los cambios. Revisa las páginas siguientes si corresponde.
4. Selecciona las etiquetas disponibles y pulsa **Abrir PDF seleccionado**. Usa Imprimir en el visor de PDF. Puedes seleccionar todas las disponibles en la página con la casilla del encabezado.
5. Revisa la fecha estimada de despacho y entrega físicamente los paquetes según las instrucciones de Mercado Libre. Abrir el PDF puede marcar la etiqueta como impresa en Mercado Libre; eso no confirma la entrega del paquete.

Mercado Libre determina cuándo se libera cada etiqueta. Si aparece `buffered`, la interfaz muestra la fecha de disponibilidad cuando la API la informa. Las ventas Full no tienen etiqueta de despacho imprimible por el vendedor. Las ventas sin envío de Mercado Libre pueden quedar sin vincular.

## Instalación

Descarga un respaldo desde el catálogo en producción. Conserva tu carpeta `data`, `.env`, `.venv` y `.git`. Compara el contenido de esta versión con tu proyecto antes de copiar: si tienes cambios propios posteriores, intégralos también. Copia el contenido de la carpeta del proyecto del ZIP sobre tu proyecto existente. Los archivos nuevos principales son `templates/etiquetas.html` y esta guía; también cambian `reportes.py`, `mercadolibre.py`, `templates/reportes.html`, `static/app.js` y `app.py`.

En Visual Studio Code, desde la carpeta del repositorio, revisa `git status` y `git diff` antes de confirmar y subir tus cambios a la rama que despliega Render. Mantén el disco persistente y las variables actuales. No agregues credenciales ni bases de datos a Git.

La aplicación necesita la cuenta de Mercado Libre conectada y el permiso **Venta y envíos**. Si cambias los permisos en Developers, guarda y vuelve a autorizar la cuenta desde el panel Mercado Libre. Conserva las notificaciones `orders`/`orders_v2` y `shipments` para recibir cambios. No necesitas una aplicación nueva para este módulo.

Documentación oficial: https://developers.mercadolibre.cl/es_cl/mercadoenvios-modo-2 y https://developers.mercadolibre.cl/es_ar/gestiona-ventas
