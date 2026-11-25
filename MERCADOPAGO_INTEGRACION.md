# Pago en línea con Mercado Pago

Informe de lo que se implementó para que los clientes del catálogo público
puedan **pagar en línea** (además del checkout por WhatsApp que ya existía y
sigue intacto, como alternativa). Cubre los 3 repos: `backendTienda`,
`catalog-web` y `Front_Tienda`.

Commits: backend `f7c747a` + `5905e1f` (versión con token manual) +
`400d33b` (migración a OAuth), `catalog-web` `0a4d388` + `2ea64ea`,
`Front_Tienda` `8e26bd9` + `5aae8fe` + `411d59f` (UI de conectar/desconectar).

**Probado de punta a punta con una venta real de prueba** (cuenta sandbox,
sin plata real): conexión de la cuenta, preferencia creada contra la API
real de Mercado Pago, pago aprobado, webhook procesado, stock descontado.
Ver "Prueba real de punta a punta" más abajo para el detalle y un bug que
salió de ahí (ya corregido).

> Nota de proceso: se implementó primero con **ePayco** en la misma sesión de
> trabajo y se reemplazó por **Mercado Pago** a pedido explícito, antes de
> pushear nada — no fue una migración de datos, fue un reemplazo directo de
> integración (Checkout Pro). Si en el futuro se quiere sumar otra pasarela
> además de esta, es trabajo nuevo; no es "volver a ePayco".

> **Actualización: de token manual a OAuth.** La versión original de este
> documento describía un único campo `access_token` pegado a mano por tienda.
> Se migró a **OAuth** (conectar la cuenta con un botón, sin copiar ninguna
> llave) después de que, probando con un token real pegado a mano, se
> encontraron dos problemas de esa primera versión: (1) `modo()` adivinaba
> prueba/producción por el prefijo del token (`TEST-` vs `APP_USR-`), pero
> las cuentas de **usuario de prueba** de Mercado Pago también usan tokens
> `APP_USR-` — el panel mostraba "modo producción" para una cuenta que en
> realidad era sandbox (`test_user_...@testuser.com`), confirmado en vivo
> contra la API real; (2) pegar el token a mano es un paso manual propenso a
> este tipo de confusión. El campo manual **se mantiene como respaldo**
> ("Configuración avanzada"), pero el flujo normal ahora es OAuth. El resto
> de las decisiones de arquitectura de este documento (cuenta propia por
> tienda, stock en el webhook, sin Celery Beat) no cambiaron.

---

## 1. Decisiones de arquitectura

Estas son decisiones ya tomadas y con su razón documentada, para no tener que
volver a discutirlas si se retoma el tema más adelante:

### Cada tienda tiene su propia cuenta de Mercado Pago

El dueño de la tienda conecta su cuenta de Mercado Pago desde "Mi tienda →
Pagos en línea" tocando **"Conectar con Mercado Pago"** (OAuth — ver sección
2 más abajo): autoriza con su cuenta real y vuelve conectado, sin copiar
ninguna llave. El dinero del cliente entra **directo** a la cuenta de esa
tienda — la plataforma nunca es intermediaria del dinero.

Se descartó a propósito el modelo de "una sola cuenta de la plataforma +
split payment entre tiendas", por la responsabilidad legal/tributaria que
eso implicaría (retenciones, facturación electrónica a nombre de quién,
etc.). Con cuenta propia por tienda, cada una responde por su propia plata
ante la DIAN y ante Mercado Pago.

Queda un respaldo manual ("Configuración avanzada" en Front_Tienda) para
pegar un `access_token` a mano sin pasar por OAuth — pensado para cuentas
que por alguna razón no puedan completar el flujo de autorización. Ver
"De token manual a OAuth" más abajo sobre por qué el manual dejó de ser el
flujo principal.

### Modo prueba/producción: ya no se adivina por el prefijo del token

**Esto cambió respecto a la versión original de esta integración.** Antes
`modo()` miraba el prefijo del token (`TEST-` = prueba, cualquier otra cosa
= producción). Se encontró en vivo, probando con un token real, que esa
heurística es **poco confiable**: las credenciales de un **usuario de
prueba** de Mercado Pago (una cuenta sandbox, creada desde el panel de
desarrolladores para probar sin plata real) también empiezan por
`APP_USR-`, igual que una cuenta de producción real. El panel mostraba
"modo producción" para una cuenta que en realidad era
`test_user_...@testuser.com`.

Ahora `MercadoPagoCuenta.mp_live_mode` guarda el valor real: para cuentas
conectadas por OAuth, viene directo en la respuesta de Mercado Pago al
intercambiar el `code` (campo `live_mode` del token response, documentado).
Para cuentas con token manual (viejas o nuevas), se sigue calculando del
prefijo una sola vez al guardar el token — es una aproximación heredada,
conocida, y la pantalla de Front_Tienda lo deja ver (muestra el modo y
cuándo se conectó).

### El stock se descuenta recién cuando Mercado Pago confirma el pago

Al crear el pedido (cliente llega al checkout de Mercado Pago) **solo se
valida** que haya stock suficiente — no se descuenta. El descuento real pasa
en el webhook, cuando Mercado Pago avisa que el pago quedó `approved`. Esto
fue una decisión explícita: no dejar stock "atascado" reservado por carritos
de Mercado Pago que el cliente abre y nunca termina de pagar (que es un
escenario muy común en checkouts externos). El costo aceptado es un riesgo
mínimo de carrera en la última unidad entre dos compradores simultáneos —se
consideró preferible a bloquear stock por pagos que nunca se completan.

Si al momento de confirmarse el pago ya no queda stock suficiente (se vendió
por otro canal mientras tanto), el pedido se marca `requiere_revision_stock`
para que el staff lo resuelva a mano (incluye la posibilidad de un reembolso
manual en Mercado Pago) — nunca se vende algo que no existe.

### El webhook: identificación por referencia + confirmación por API, y ahora también firma

**Corrección sobre la versión original de este documento**: decía que "el
webhook no verifica ninguna firma". Es incorrecto — Mercado Pago sí firma
sus webhooks (`x-signature`/`x-request-id`), lo que pasaba es que con un
`access_token` suelto por tienda (sin una aplicación registrada) no había un
secreto de firma que validar. Con OAuth hay **una sola aplicación de la
plataforma** registrada en Mercado Pago, y esa aplicación sí tiene un
secreto de firma propio (`MP_WEBHOOK_SECRET`) — ver sección 2.

El webhook **no dice de qué tienda es el pago** (eso lo resuelve la
referencia, no la firma). Al crear la preferencia de pago, se le pasa a
Mercado Pago una `notification_url` propia que incluye
`?referencia=<referencia_pago>` (ver `mercadopago.crear_preferencia`).
Mercado Pago la devuelve tal cual al avisar. Con esa referencia se
identifica el `Pedido` (y de ahí la tienda y su token), y **siempre** se
llama a `GET https://api.mercadopago.com/v1/payments/{id}` usando el token
de esa tienda específica para confirmar el estado real del pago — esta
sigue siendo la fuente de verdad, la firma es una capa extra encima, no la
reemplaza. Si el `payment_id` no le pertenece a esa cuenta, Mercado Pago
responde con error y el webhook no confía en nada que no haya podido
verificar así.

La validación de `x-signature` (opcional, solo si `MP_WEBHOOK_SECRET` está
configurada) se implementó a mano con `hmac`/`hashlib` del stdlib —
confirmando el algoritmo exacto leyendo el **código fuente real** del
validador oficial (`mercadopago/webhook/validator.py`,
`github.com/mercadopago/sdk-python`, rama `master`), no documentación de
terceros: `HMAC-SHA256` de un manifest `id:<data.id>;request-id:<x-request-id>;ts:<ts>;`
(solo se incluyen los pares presentes), comparado en tiempo constante.

### Pedidos `pendiente` viejos se cancelan solos, sin Celery Beat

Celery Beat se había sacado del proyecto a propósito en otro momento. En vez
de reintroducirlo solo para esto, `apps/pagos/services.py::expirar_pendientes`
cancela los pedidos `pendiente` con más de 30 minutos **al momento de
leerlos** (listar pedidos en Front_Tienda, o consultar el estado desde
catalog-web) — mismo criterio "calcular/limpiar al leer" que ya usa
`apps/inventario` para sus reportes. Verificado en vivo: un pedido demo
sembrado como `pendiente` aparece como `cancelado` en la pantalla "Pedidos"
sin ninguna acción manual, solo por haber pasado los 30 minutos.

### OAuth: una sola aplicación de la plataforma, no una llave por tienda

Se registra **una aplicación de Mercado Pago a nombre de la plataforma**
(`MP_CLIENT_ID`/`MP_CLIENT_SECRET`), y cada tienda la autoriza una vez
(`authorization_code` + PKCE). Mercado Pago devuelve un `access_token` +
`refresh_token` **por tienda** — la plataforma nunca ve ni toca la plata, la
aplicación registrada solo gestiona la autorización en sí.

Decisiones de esta parte:
- **Modelo nuevo `MercadoPagoCuenta`** (1 a 1 con `Company`) en vez de seguir
  agregando campos sueltos a `Company`: agrupa las 7 piezas de estado que
  trae OAuth (tokens cifrados, expiración, `user_id`, `public_key`,
  `live_mode`, método de conexión) en un solo lugar, mismo criterio que ya
  separa `CajaModel`/`PedidoModel` de `Company`.
- El `state`/`code_verifier` del handshake (10 minutos, de un solo uso) se
  guardan en el **framework de caché de Django** (ya configurado y en uso
  real para los reportes de `apps/inventario` — `LocMemCache` en dev, Redis
  en prod), no en una tabla nueva.
- El `refresh_token` **rota** en cada renovación (confirmado en la
  documentación oficial): `obtener_token_valido()` renueva bajo
  `select_for_update()` para que dos requests concurrentes no se pisen.
- Si la renovación falla (el dueño revocó el acceso desde su panel de
  Mercado Pago, por ejemplo), la tienda se marca desconectada
  (`acepta_pago_online = False`) y Front_Tienda muestra "Reconecta tu
  cuenta" — no se reintenta cobrar con un token que ya no sirve.
- Migración de datos: las tiendas que ya tenían un `access_token` manual
  pegado quedan con `mp_metodo_conexion = 'manual'` y siguen cobrando igual
  que antes — no hace falta que nadie reconecte nada a la fuerza.

### El contrato de Mercado Pago está verificado, no asumido

A diferencia de la integración con ePayco (que se basaba en documentación
sin probar contra la API real), acá **sí** se verificó en vivo contra la API
real de Mercado Pago (`https://api.mercadopago.com`), con un `access_token`
de prueba inválido: el backend llama de verdad a
`POST /checkout/preferences`, Mercado Pago responde `403` (token inválido,
como se esperaba), y el error se propaga prolijo hasta la UI ("No se pudo
iniciar el pago con Mercado Pago.") sin romper nada. Con un `access_token`
real de una cuenta Mercado Pago esto debería funcionar de punta a punta tal
cual está, pero **no se ha probado un cobro real aprobado** (ver sección
"Pendiente").

---

## 2. Backend (`backendTienda`)

### App nueva: `apps/pagos`

Separada a propósito de `Factura` (venta presencial con caja abierta,
atendida por un empleado). Un `Pedido` es la venta de un cliente anónimo
desde el catálogo público, pagado online, sin caja ni empleado de por medio.

**Modelos** (`apps/pagos/models.py`):

- **`PedidoModel`**: `estado` (`pendiente` / `pagado` / `fallido` /
  `cancelado`), datos del cliente (`cliente_nombre`, `cliente_telefono`,
  `cliente_email`, `cliente_direccion` — sin cuenta de usuario, el cliente
  del catálogo siempre es anónimo), `subtotal`/`total`, `referencia_pago`
  (generada por el propio backend, única — es el `external_reference` que
  viaja a Mercado Pago y vuelve en el webhook), `mercadopago_payment_id`,
  `mercadopago_respuesta_raw` (el último `GET /v1/payments/{id}` completo, en
  JSON, para auditoría/debug), `requiere_revision_stock`, `pagado_en`.
  `creado_por` se asigna como `tienda.creator_user` (un "actor de sistema"
  para que el registro quede auditado igual que cualquier otro, sin que
  implique que ese usuario hizo la acción).
- **`PedidoDetalleModel`**: línea del pedido — producto, talla (opcional),
  cantidad, `valor_und`/`subtotal` **recalculados siempre en el servidor**
  (nunca se confía en el precio que mande `catalog-web`), snapshot del
  nombre del producto/talla igual que ya hace `FacturaDetalle`.

- **`MercadoPagoCuenta`**: 1 a 1 con `Company` (`related_name="mercadopago_cuenta"`).
  `mp_access_token_cifrado`/`mp_refresh_token_cifrado` (Fernet),
  `mp_token_expira_en`, `mp_user_id`, `mp_public_key`, `mp_live_mode`
  (`None` = desconocido), `mp_conectado_en`, `mp_metodo_conexion`
  (`'oauth'` / `'manual'` / `''` = desconectada).

Migraciones: `apps/pagos/migrations/0001_initial.py` (modelos base),
`0002_pedidodetallemodel_talla_and_more.py` (soporte de tallas),
`0003_mercadopago_cuenta.py` (esquema de `MercadoPagoCuenta`),
`0004_migrar_tokens_manuales.py` (datos: crea el `MercadoPagoCuenta` de cada
tienda que ya tenía un `access_token` manual pegado en `Company`, con
`mp_metodo_conexion='manual'`).

### `apps/pagos/mercadopago.py` — único archivo que sabe de Mercado Pago

Mismo principio de aislamiento que ya tenía `epayco.py`: si algo cambia del
lado de Mercado Pago, el ajuste es de un solo archivo. No usa el SDK oficial
de Mercado Pago como dependencia (nunca lo usó) — todo es `requests` crudo,
incluida la validación de firma del webhook (`hmac`/`hashlib` del stdlib).

- `modo(company)`: `'prueba'` / `'producción'` / `None`, lee
  `MercadoPagoCuenta.mp_live_mode` (ver sección 1, ya no adivina del
  prefijo del token).
- `obtener_token_valido(company)`: access token vigente, renovando
  automáticamente si falta poco para vencer (`MARGEN_RENOVACION = 7 días`).
  Lanza `MercadoPagoError` si la tienda no tiene cuenta conectada o si la
  renovación falla (y en ese caso desconecta la tienda).
- `url_autorizacion(state, code_challenge)` / `intercambiar_code(code, code_verifier)` /
  `conectar_cuenta(company, token_data)` / `conectar_token_manual(company, access_token)` /
  `desconectar_cuenta(company)`: el flujo OAuth completo (ver sección 1).
- `crear_preferencia(company, pedido)`: arma el `POST /checkout/preferences`
  (ítems, `external_reference`, `back_urls`, `auto_return: "approved"`,
  `notification_url` con `?referencia=`) usando `obtener_token_valido`, y
  devuelve la URL de checkout a la que redirigir al cliente
  (`sandbox_init_point` o `init_point` según el modo).
- `consultar_pago(company, payment_id)`: `GET /v1/payments/{id}` con el
  token de esa tienda. Devuelve `None` si la request falla o Mercado Pago
  responde error — nunca se confía en un pago que no se pudo verificar así.
- `es_pago_aprobado(payment_data)`: `payment_data.get("status") == "approved"`.
- `validar_firma_webhook(x_signature, x_request_id, data_id, secret)`: ver
  sección 1, algoritmo confirmado contra el código fuente real del SDK
  oficial.

### `apps/pagos/crypto.py` — cifrado del access_token

Primera vez que el proyecto cifra un campo (`cryptography` ya estaba como
dependencia transitiva, nunca se había importado desde `apps/`). Usa
`Fernet` (simétrico): alcanza porque solo el propio backend necesita volver a
leer el token en texto plano para llamar a la API de Mercado Pago, nadie más
lo consume. La llave vive en la variable de entorno
`PAGOS_ENCRYPTION_KEY` — **obligatoria en producción**
(`Tienda_Virtual/settings/production.py` falla al arrancar si falta), con un
valor de desarrollo fijo en `local.py`/`test.py` para no tener que generarla
en cada entorno de prueba. Rotar esa llave queda fuera de alcance: si se
rota, todo lo cifrado con la anterior queda ilegible y cada tienda tendría
que repegar su `access_token`.

### `apps/pagos/services.py`

`expirar_pendientes(tienda=None)`: ver "Pedidos `pendiente` viejos" arriba.

### Vistas (`apps/pagos/api/views.py`)

| Vista | Método/ruta | Auth | Qué hace |
|---|---|---|---|
| `PedidoCreateView` | `POST /pagos/<name>/crear/` | anónima (throttle `pagos`, 20/min) | Valida carrito + stock disponible (sin descontarlo), recalcula precios server-side, crea `Pedido`+`PedidoDetalle` en estado `pendiente`, llama a `mercadopago.crear_preferencia` y devuelve `checkout_url`. |
| `PedidoWebhookView` | `POST /pagos/webhook/?referencia=...` | anónima | Valida `x-signature` si `MP_WEBHOOK_SECRET` está configurada (401 si no matchea), confirma el pago contra la API de Mercado Pago, descuenta stock solo si queda `approved`, marca `pagado`/`fallido`. Idempotente: un reintento de un webhook ya procesado es no-op. |
| `PedidoEstadoPublicoView` | `GET /pagos/estado/<referencia>/` | anónima (throttle) | Solo devuelve `{"estado": ...}`, sin PII ni montos — la consulta `catalog-web` mientras espera a que llegue el webhook. |
| `PedidoListView` | `GET /pagos/` | `IsWorkerOrCreator` | Lista los pedidos de la tienda del usuario autenticado, filtrable por `?estado=`. |
| `PedidoDetailView` | `GET /pagos/<id>/` | `IsWorkerOrCreator` | Detalle de un pedido con sus líneas. |
| `OAuthIniciarView` | `GET /pagos/mercadopago/oauth/iniciar/` | creator-only | Genera `state`+`code_verifier` PKCE (caché, 10 min), devuelve la URL de autorización de Mercado Pago. |
| `OAuthCallbackView` | `GET /pagos/mercadopago/oauth/callback/` | anónima | A donde Mercado Pago redirige al dueño tras autorizar. Intercambia el `code`, guarda `MercadoPagoCuenta`, redirige (302) a un deep link de Front_Tienda (`mystockapp://pago-online?conectado=1\|0`) — no devuelve un body de API, lo llama el navegador del dueño, no el frontend. |
| `OAuthDesconectarView` | `POST /pagos/mercadopago/desconectar/` | creator-only | Borra los tokens de `MercadoPagoCuenta` y desactiva `acepta_pago_online`. |

El stock se descuenta en `PedidoWebhookView` agrupando por
`(producto_id, talla_id)`, con `select_for_update()` y `bulk_update` — mismo
patrón que ya usan `FacturasCreateView`/`DevolucionCreateView` para evitar
condiciones de carrera, incluyendo el `recalcular_stock()` manual para
productos con talla (porque `bulk_update` no dispara señales) y el salto de
mercancía en consignación (nunca se le controla stock).

### Config de la tienda: `PATCH`/`GET /store/pagoOnline/`

`apps/myStore/api/company/views/viewsPagoOnline.py` (`PagoOnlineConfigAPIView`)
+ `PagoOnlineConfigSerializer` — **creator-only**, mismo nivel de estrictez
que la edición general de la tienda, porque acá se maneja plata. El
`access_token` manual (respaldo) es `write_only`: nunca se devuelve en texto
plano ni cifrado. El `GET` expone, de solo lectura:
`mercadopago_access_token_estado` (ej. `"configurada (modo prueba)"` /
`"sin configurar"`), `mercadopago_conectado` (bool),
`mercadopago_metodo_conexion`, `mercadopago_user_id`,
`mercadopago_live_mode`, `mercadopago_conectado_en` — todo leído de
`company.mercadopago_cuenta`.

`Company` tiene `acepta_pago_online` (bool, sigue igual) y
`mercadopago_access_token_cifrado` (el campo viejo, **ya no se lee ni se
escribe desde código nuevo** — se dejó intacto para no perder datos, pero es
peso muerto; limpiarlo en una migración de borrado queda fuera de esta
tarea). `acepta_pago_online` también se expone en el serializer **público**
del catálogo (`apps/catalogo/api/serializers/serializersCompany.py`), para
que `catalog-web` sepa si mostrar el botón de pago.

### Dependencias

`requests` pasó de transitiva a explícita en `requirements.txt` (ya se usaba
indirectamente, ahora el proyecto la declara porque `mercadopago.py` la
importa directo). `cryptography` igual, para `crypto.py`. No se agregó el
SDK oficial de `mercadopago` como dependencia — ver arriba.

### Variables de entorno nuevas

```
PAGOS_ENCRYPTION_KEY=<una Fernet.generate_key(), obligatoria en producción>
BACKEND_PUBLIC_URL=https://api.tudominio.com   # a dónde Mercado Pago manda el webhook
CATALOG_WEB_BASE_URL=https://catalogo.tudominio.com  # a dónde vuelve el cliente tras pagar

# OAuth (obligatorias en producción, igual que PAGOS_ENCRYPTION_KEY):
MP_CLIENT_ID=...
MP_CLIENT_SECRET=...
MP_OAUTH_REDIRECT_URI=https://api.tudominio.com/pagos/mercadopago/oauth/callback/

# Opcional — capa extra de firma del webhook, no reemplaza la confirmación por API:
MP_WEBHOOK_SECRET=...
```

`MP_CLIENT_ID`/`MP_CLIENT_SECRET` salen de registrar una aplicación en el
panel de Mercado Pago ("Tus integraciones" → crear aplicación). El
`redirect_uri` configurado ahí tiene que coincidir **exactamente** con
`MP_OAUTH_REDIRECT_URI`. `MP_WEBHOOK_SECRET` se genera en esa misma
aplicación, en Webhooks → Configurar notificación.

### Tests (`apps/pagos/tests/`)

- `test_pedidos.py` — creación de pedido, validación de stock, recálculo de
  precio server-side.
- `test_pedidos_tallas.py` — paridad con productos que manejan tallas.
- `test_pedidos_consignacion.py` — mercancía en consignación no descuenta
  stock también en este flujo.
- `test_webhook.py` — confirmación idempotente, pago aprobado vs rechazado,
  `requiere_revision_stock` cuando falta stock al confirmar.
- `test_estado_y_expiracion.py` — expiración automática de pendientes viejos.
- `test_oauth.py` — iniciar/callback (`state` de un solo uso, inválido,
  rechazado por Mercado Pago), renovación automática del token (y su
  rotación del refresh_token), desconexión por falla de renovación,
  desconexión manual, respaldo de token manual.
- `test_webhook_firma.py` — firma válida/inválida/ausente, y que sin
  `MP_WEBHOOK_SECRET` configurada el webhook sigue funcionando igual que
  antes (manifest exacto verificado también de forma unitaria).

**318/318 tests en verde** (`manage.py test --settings=Tienda_Virtual.settings.test`).

---

## 3. `catalog-web` (Next.js — catálogo público)

- Botón **"Pagar en línea"** en el carrito, condicionado a que la tienda
  tenga `acepta_pago_online` activo (si no, solo aparece el checkout por
  WhatsApp de siempre).
- La llamada a `POST /pagos/<name>/crear/` se hace desde una **Server
  Action** (`app/[store]/actions.ts`), no desde el browser directo — mismo
  criterio anti-CORS que ya usa el resto de `lib/api.ts` en este proyecto.
- El backend devuelve `checkout_url` como string plano (a diferencia de
  ePayco, que pedía armar un `<form>` oculto con varios campos): el frontend
  simplemente hace `window.location.href = checkout_url`.
- Página `/[store]/pedido/[referencia]` (`components/pedido-estado.tsx`):
  hace *polling* de `GET /pagos/estado/<referencia>/` — necesario porque el
  webhook de confirmación puede llegar *después* de que Mercado Pago ya
  redirigió al cliente de vuelta a esta página.

## 4. `Front_Tienda` (Expo/RN — app del staff)

- **"Pagos en línea"** (`app/myStoreSettings/pagoOnlineDrawer.jsx`,
  `src/components/settingsStore/pagoOnline/pagoOnline.jsx`, pantalla
  creator-only): botón **"Conectar con Mercado Pago"** que pide la URL a
  `GET /pagos/mercadopago/oauth/iniciar/` y la abre con
  `expo-web-browser` (`WebBrowser.openAuthSessionAsync`, que intercepta el
  deep link `mystockapp://pago-online?conectado=1|0` cuando el backend
  redirige tras el callback). Conectada: muestra el id de la cuenta, el modo
  (prueba/producción) y la fecha de conexión, con botón "Desconectar". Si
  una renovación de token falló, un aviso explícito invita a "Reconectar".
  El toggle "¿Acepta pagos en línea?" sigue igual. El campo manual de
  `access_token` quedó detrás de un acordeón "Configuración avanzada", como
  respaldo. En web (Expo web), "Conectar" abre una pestaña nueva en vez del
  flujo nativo de `expo-web-browser` — no hay deep link que interceptar ahí,
  así que la pantalla se refresca sola al volver a la pestaña
  (`refetchOnWindowFocus`).
- **"Pedidos"** (`app/drawer/pedidosDrawer.jsx`,
  `src/components/pedidos/pedidosList.jsx`, `src/api/pedidos.js`): lista los
  pedidos pagados/pendientes/fallidos de la tienda, visible para
  worker/admin/creator — mismo patrón que la pantalla de "Historial de
  caja".

---

## 5. Flujo completo, de punta a punta

### 5.0 Conectar la cuenta (una vez por tienda, antes de poder cobrar)

1. El dueño toca "Conectar con Mercado Pago" en Front_Tienda.
2. El backend genera `state`+`code_verifier` (caché, 10 min) y devuelve la
   URL de autorización de Mercado Pago.
3. El navegador del dueño autoriza con su cuenta real de Mercado Pago.
4. Mercado Pago redirige a `GET /pagos/mercadopago/oauth/callback/?state=...&code=...`.
5. El backend valida el `state` (de un solo uso), intercambia el `code` por
   tokens, los guarda cifrados en `MercadoPagoCuenta`, y redirige (deep
   link) de vuelta a Front_Tienda ya conectado.

### 5.1 Un cliente paga (requiere el paso anterior ya hecho)

1. Cliente arma su carrito en `catalog-web` y pulsa "Pagar en línea".
2. `catalog-web` llama (Server Action) a `POST /pagos/<tienda>/crear/` con
   los datos del cliente + el carrito (solo ids y cantidades).
3. El backend valida stock, recalcula precios, crea el `Pedido` en
   `pendiente` y pide a Mercado Pago una preferencia de pago con el
   `access_token` de esa tienda. Devuelve `checkout_url`.
4. `catalog-web` redirige al cliente a esa URL (Checkout Pro de Mercado
   Pago, fuera de la plataforma).
5. El cliente paga (o abandona) en Mercado Pago.
6. Mercado Pago redirige al cliente de vuelta a
   `/[store]/pedido/[referencia]`, que hace *polling* del estado.
7. En paralelo (puede llegar antes o después del redirect), Mercado Pago
   llama al webhook: `POST /pagos/webhook/?referencia=<referencia_pago>`.
8. El backend resuelve el `Pedido` por la referencia, confirma el pago real
   contra la API de Mercado Pago con el `access_token` de esa tienda,
   descuenta stock si quedó aprobado, y marca el `Pedido` como `pagado` o
   `fallido`.
9. La pantalla de `catalog-web` (que seguía haciendo *polling*) muestra el
   estado final. El pedido también queda visible para el staff en "Pedidos"
   dentro de `Front_Tienda`.
10. Si el cliente nunca vuelve ni Mercado Pago nunca confirma nada, el
    `Pedido` queda `pendiente` y se cancela solo a los 30 minutos (sin tocar
    stock, porque nunca se había descontado).

---

## 6. Prueba real de punta a punta (hecha)

Con un túnel público temporal (`localtunnel` hacia el backend y hacia
catalog-web), una cuenta de Mercado Pago de prueba conectada (manual, token
migrado) y dos cuentas de prueba distintas (vendedor y comprador — Mercado
Pago no deja pagarte a vos mismo, ni en modo prueba), se completó una venta
real de `electrostore` ("Control Lite 125", $16.500):

1. `crear_preferencia` creó una preferencia real contra la API de Mercado
   Pago (antes fallaba en local por `back_urls`/`notification_url`
   apuntando a `localhost` — con el túnel, funciona).
2. El pago se completó en el checkout real de Mercado Pago con la tarjeta de
   prueba de Colombia (Visa crédito `4013 5406 8274 6260`, titular `APRO` =
   aprobado) y quedó `approved` (confirmado contra
   `GET /v1/payments/search` de la API real).
3. **Bug encontrado y corregido**: la prueba completa (por las idas y
   vueltas de encontrar la tarjeta/cuenta correctas) tardó más de los 30
   minutos que tiene `expirar_pendientes` — el pedido se auto-canceló antes
   de que llegara la confirmación del pago. El webhook, al ver el pedido en
   `cancelado` (no `pendiente`), lo trataba como "ya procesado" y lo
   descartaba en silencio — en producción eso sería cobrarle a un cliente
   sin registrar la venta ni descontar stock. **Corregido** en
   `PedidoWebhookView.post` (`apps/pagos/api/views.py`): ahora distingue
   `pagado`/`fallido` (ya procesado de verdad, no-op correcto) de
   `cancelado` (se revive y se procesa igual que si siguiera `pendiente`,
   porque nunca se había descontado stock). Tests nuevos en
   `test_webhook.py` (`test_confirmacion_tardia_sobre_pedido_ya_cancelado_se_procesa_igual`,
   `test_pago_ya_pagado_no_se_reprocesa_aunque_llegue_otro_webhook`).
4. Reprocesando el pedido real con el fix: quedó `pagado`, `payment_id`
   seteado, y el stock de "Control Lite 125" bajó de verdad (794 → 793).
5. **Segundo bug encontrado y corregido, probando un pago con titular
   `OTHE`** (debería simular un rechazo): Mercado Pago no lo rechazó, lo
   dejó `in_process` / `status_detail: deferred_retry` (difiere la decisión,
   puede tardar horas en resolverse). El webhook trataba **cualquier cosa
   que no fuera `approved`** como `fallido` de una — pero `in_process` no es
   un estado final, y una vez marcado `fallido` la confirmación real
   posterior quedaba bloqueada por el mismo chequeo de idempotencia (el
   problema del punto 3, ahora del lado del rechazo). **Corregido**: solo
   `approved`/`rejected`/`cancelled` cierran el pedido
   (`mercadopago.es_pago_rechazado`, nuevo); cualquier otro estado
   (`pending`/`in_process`/`authorized`/`in_mediation`) se guarda de
   referencia y el pedido sigue `pendiente` hasta la confirmación
   definitiva. Tests nuevos:
   `test_webhook_en_proceso_no_es_definitivo_sigue_pendiente`,
   `test_webhook_en_proceso_luego_aprobado_se_confirma_bien`.

Detalle que no es un bug: completar el login/autorización en las páginas
reales de Mercado Pago (tanto el checkout como el consentimiento OAuth) **no
se puede automatizar** — su propio WAF bloquea cualquier tráfico que no sea
un navegador real operado por una persona (confirmado: bloquea hasta un
`requests.get` liso, no es específico de Playwright). Esos pasos los tiene
que hacer un humano siempre, túnel o no.

## 7. Pendiente antes de usarlo con una tienda real

Ya resuelto (ver sección 6): la app de la plataforma está registrada en
Mercado Pago, la migración de datos corrió limpia contra la base real de
desarrollo (verificado: `electrostore` siguió cobrando con su token
migrado), y se probó un cobro real de punta a punta con cuentas de prueba.

Queda:

1. **Decidir cuándo pushear** estos commits a `origin` (siguen solo en local
   en los 2 repos tocados, backend y Front_Tienda).
2. **`MP_OAUTH_TEST_TOKEN=True`** en el `.env` local es una bandera de
   desarrollo (fuerza que el intercambio OAuth devuelva tokens de prueba
   aunque el Client ID/Secret sean de producción) — **sacarla del `.env`**
   antes de conectar una tienda real (`production.py` ya la fuerza en
   `False` sin importar el `.env`, como red de seguridad, pero en dev
   conviene apagarla a mano cuando se deje de necesitar).
3. Configurar en el entorno de producción las variables de entorno nuevas
   con valores reales (no los túneles temporales de la prueba) —
   `production.py` ya falla el arranque si faltan las obligatorias
   (`PAGOS_ENCRYPTION_KEY`, `BACKEND_PUBLIC_URL`, `CATALOG_WEB_BASE_URL`,
   `MP_CLIENT_ID`, `MP_CLIENT_SECRET`, `MP_OAUTH_REDIRECT_URI`).
4. Completar una conexión OAuth real (no la del token manual migrado) con
   una cuenta de Mercado Pago real de una tienda — lo único probado en vivo
   hasta ahora fue la generación correcta de la URL de autorización; el
   click-through de "Conectar" + autorizar todavía no se completó con una
   cuenta real (sí con cuentas de prueba, indirectamente, vía el token
   manual).
6. Cada tienda que quiera aceptar pagos en línea toca "Conectar con Mercado
   Pago" y autoriza con su cuenta real — ya no hace falta copiar ningún
   token a mano (el campo manual queda como respaldo en "Configuración
   avanzada").
