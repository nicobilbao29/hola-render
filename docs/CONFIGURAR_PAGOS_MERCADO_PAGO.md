# Activar pagos en línea con Mercado Pago

El catálogo usa Checkout Pro para llevar al cliente a Mercado Pago. El botón aparece en las tarjetas del catálogo y en la ficha del producto cuando hay stock y está configurado el Access Token.

## 1. Variables de entorno

En Render, abre el servicio actual del catálogo → **Environment** y agrega estas variables sin borrar las existentes:

| Variable | Valor |
|---|---|
| `MERCADOPAGO_ACCESS_TOKEN` | Access Token de producción de la aplicación Mercado Pago |
| `MERCADOPAGO_WEBHOOK_SECRET` | Clave secreta generada al configurar Webhooks |
| `MERCADOPAGO_PUBLIC_URL` | URL HTTPS del catálogo, por ejemplo `https://www.yaproductos.cl` |

Si omites `MERCADOPAGO_PUBLIC_URL`, se usa `RENDER_EXTERNAL_URL` de Render cuando esté disponible. El botón aparece al configurar las tres opciones efectivas y cuando el producto tiene precio y stock.

Para ejecutar localmente, ponlas en el `.env` junto a `app.py`. Para probar desde local, la URL pública configurada debe apuntar a un servidor accesible que tenga la misma orden. Para el flujo habitual inicia el pago desde Render, porque Mercado Pago necesita volver a una URL HTTPS pública y enviar allí la notificación. No compartas el Access Token ni lo subas a GitHub.

## 2. Configurar notificaciones de pago

En Mercado Pago Developers → tu aplicación → **Webhooks**, configura la URL HTTPS pública del servicio:

```text
https://TU-DOMINIO/mercadopago/notificaciones
```

Activa el evento **Pagos**, guarda y copia la clave secreta generada a `MERCADOPAGO_WEBHOOK_SECRET` en Render. Aplica el cambio para reiniciar el servicio.

## 3. Qué hace el botón

- Crea el checkout en el servidor usando el precio guardado en el catálogo. El navegador no envía ni controla el monto.
- Al volver de Mercado Pago, el servidor consulta el pago. También recibe notificaciones firmadas y vuelve a verificar referencia, moneda e importe.
- La página muestra el estado que Mercado Pago informó: aprobado, pendiente, rechazado o reembolsado.

## Límites de esta primera integración

- El pago cubre una unidad del producto y no incluye despacho. Coordina por WhatsApp la dirección y el costo de Blue Express.
- El pedido pagado no reserva ni descuenta stock automáticamente, y no actualiza el stock de Mercado Libre. Confirma disponibilidad antes de despachar para evitar vender una unidad ya comprometida en otro canal.
- Render debe guardar `DATA_DIR` en un disco persistente para conservar los estados de pago cuando el servicio se reinicie.

Para probar sin cobrar, usa credenciales de prueba de Mercado Pago. Antes de recibir pagos reales, configura el Access Token de producción y el secreto de Webhooks.
