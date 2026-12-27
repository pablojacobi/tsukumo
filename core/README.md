# Tsukumo Core

Servicio HTTPS que corre en un servidor de la casa. La tablet se enrola, abre
`GET /v1/live/events` y pide `POST /v1/live/session`. Core reserva el gasto y crea la
sesión Live del proveedor activo. La respuesta lleva `provider`, `dialect`,
`session_id`, `answer_sdp`, `max_seconds` e `idioma` (el de `[live] idioma`). `dialect` es cómo se habla por el canal
de datos; hoy coincide con `provider`. Para agregar un proveedor:
[`docs/proveedor-de-voz.md`](../docs/proveedor-de-voz.md).

`[live] provider` es `gemini` (el defecto) u `openai` (experimental: solo luces;
sin aparatos, memoria, encargos ni recordatorios, y solo en español). Solo se lee la clave del
proveedor activo. Con `gemini` la respuesta de sesión agrega `renewable: true` y
`max_seconds` es el primer tramo, no el final de la conversación.

Con `gemini`, Core crea la interacción (`POST /v1beta/interactions`, `store: false`)
y cambia el SDP en `POST /v1beta/interactions/{id}:webrtc`. La creación verificada
responde HTTP 200 (también se acepta 201) con `id` (`v1_` y unos 75 caracteres),
`status` `idle`, `object` `interaction` y `model`. `generation_config` (voz,
idioma y `thinking_level`), `tools` con las funciones `luz`,
`terminar_conversacion`, `recordar`, `olvidar`, `dispositivo` (si hay
`[dispositivos]`) y `google_search`,
y `:webrtc` están medidos contra la API real (2026-12-21); `language` `es-MX`
sigue sin verificar como código de idioma. La clave va en `x-goog-api-key` y no sale
hacia la tablet. No abre un sideband: un solo transporte por interacción, y ese
transporte es el WebRTC de la tablet. El servidor de Gemini abre su propio
DataChannel `events` y manda por ahí sus eventos binarios (`interaction.connected`,
`function_call`, `output.*`, `step.*`); la app lo adopta y responde por él. Un
`function_call` se atiende aunque una luz siga pendiente, y el resultado vuelve
como `function_result` con `result` objeto. La herramienta `luz` entra por
`POST /v1/live/session/{id}/tool` con el token del dispositivo dueño, la sesión
activa y dentro del vencimiento actual. Es idempotente por `call_id`. `area` y
`estado` se validan como enums y pasan por `aplicar_luz`. `terminar_conversacion`
es una función sin parámetros que la app ejecuta localmente, nunca se manda a
`/tool`: el modelo la llama cuando el usuario se despide o dice que no necesita
nada más, después de una despedida breve.

Core mantiene como máximo una interacción ya creada y sin usar. La prepara al
arrancar, la toma una sola petición y en cuanto la toma prepara la siguiente en
segundo plano. Al abrir con una preparada solo se hace `:webrtc`; si no hay una
lista (o la creación en curso aún no termina) se abre como siempre, con los dos
POST. La interacción vale 20 minutos (reloj monótono): vencida se descarta y se
prepara otra. Si `:webrtc` falla con una preparada se descarta y se reintenta
con interacciones nuevas, hasta 4 intentos en total dentro del plazo; un 429 no
se reintenta. Preparar no reserva ni
registra gasto: la reserva sigue al abrir, y con el presupuesto agotado la
preparada no se consume. Antes de cada creación el preparador mira, sin reservar,
que el presupuesto alcance para una sesión (el mismo costo que reserva abrir); si
no alcanza, espera y vuelve a mirar sin llamar a Google. Arranca recién cuando el
servidor ya escucha. Si preparar falla (red, 4xx, 5xx, 429) se reintenta con
espera creciente de 5 s hasta 5 min, sin tumbar Core; un error inesperado se
registra solo por su tipo y el bucle sigue. Medido el 2026-12-21: crear
la interacción tarda 1,2–1,8 s y una interacción sin usar sigue sirviendo tras
60, 300, 600, 1200 y 1800 s.

La conversación no tiene un corte fijo. La app renueva el último tramo con
`POST /v1/live/session/{id}/renew`, el mismo Bearer que `/tool` y cuerpo `{}`.
Responde 200 con `{"max_seconds": N}`, los segundos totales desde que se abrió la
sesión hasta el nuevo vencimiento (crece en cada renovación). Si faltan más de
medio tramo para vencer, responde 200 con el vencimiento actual sin cobrar; así
repetir la petición antes de tiempo no cobra dos veces. Con 402 `budget` no hay
cupo y la sesión vive hasta su vencimiento actual. 404 `not_found` (no existe, se
cerró o se revocó) y 409 `expired` (ya venció) no cobran. El 409 solo dura hasta
que Core retira la sesión vencida (hasta 50 ms); después, `/renew` y `/tool`
responden 404 `not_found`. Para la app son lo mismo: la sesión ya no existe. Cada renovación reserva
otro tramo de `max_seconds` sin volver a sumar `INIT_SECONDS` y actualiza
`charged_usd` y `max_seconds` en el registro de la sesión de `budget.json`. Una
renovación simultánea se serializa con un lock y, si la sesión terminó mientras
se reservaba, la reserva se libera.

Al llegar al último vencimiento sin renovación (la app murió), al revocar o al
detener el proceso, Core emite el evento SSE `close` (con `reason` `expired`, `revoked`
o `core_stopped`) y libera el cupo. Con este
proveedor Core no puede terminar la sesión remota: la documentación no trae un
cierre desde el servidor. Los respaldos son el vencimiento del último tramo y el
tope de gasto del proyecto.

Con `openai` (experimental: solo luces) el camino no cambia: Core adjunta el sideband y, al corte, manda
`session.close`.

## Qué hace

- Certificado autofirmado en el primer arranque. El pin SPKI sale por stdout como `sha256/…`.
- Puerto propio, por defecto 8443, distinto del 8123 de Home Assistant.
- `GET /v1/health`. Sin token válido responde solo `ok: true` y `version` (lo que lee el vigía de Home Assistant). Con el token de un aparato registrado suma el proveedor activo (`provider` y `dialect`), el `idioma` de la voz y si cada clave (`openai`, `gemini`, `home_assistant`) está configurada de verdad. Una clave vacía sale como `missing`. No llama a esos servicios.
- Enrolamiento y revocación por CLI. En disco queda el SHA-256 de los 32 bytes del token, no el token.
- SSE con el comentario `: heartbeat`. Al abrir cada conexión, antes del primer
  latido, manda un evento `voice` con quién presta la voz
  (`{"type":"voice","provider":…,"dialect":…,"idioma":…}`, los mismos campos que
  `/v1/health`). Un token revocado recibe solo su `close`.
- Una sesión por pedido: reserva el peor caso y devuelve el answer. Con `openai`
  llama a `POST /v1/live/sessions` y adjunta el sideband. Con `gemini` crea la
  interacción y cambia el SDP; el corte remoto no lo puede pedir Core.
- Una herramienta opcional, `luz`. Las piezas y sus `entity_id` salen de
  `[luces]`. Sin esa tabla, o vacía, Core arranca, no declara la herramienta y el
  prompt no habla de luces. Solo se aceptan dominios `light` y `switch`. Core no
  arranca si un id está mal formado o repetido, si el dominio es otro o si la
  clave no es un nombre simple. No descubre entidades y no ejecuta un
  `entity_id` que mande el modelo o la app: solo la pieza. El servicio es
  `light/turn_on`, `light/turn_off`, `switch/turn_on` o `switch/turn_off`, según
  el dominio. Si ya estaba en el estado pedido, lo dice y no manda el comando.
  Después del cambio confirma con GET, reintentando hasta `confirm_seconds`
  (3 s). Si no responde, lo dice. No afirma un cambio sin esa confirmación.
  `input_boolean.asistente_control` sigue teniendo que estar encendido.
- Una herramienta opcional, `dispositivo`, para el resto de la casa. Los nombres,
  tipos y entidades salen de `[dispositivos.<nombre>]`; si la tabla no está, la
  herramienta no se declara. El modelo solo manda `nombre`, `accion` y `valor`
  (más `confirmado` para repetir una orden confirmada), nunca `entity_id`,
  servicio ni script. Los tipos y sus acciones son: `interruptor` (`encender`,
  `apagar`, `estado`), `clima` (`encender`, `apagar`, `modo`, `temperatura`,
  `ventilador`, `estado`), `riego` (`abrir`, `cerrar`, `estado`), `cortina`
  (`abrir`, `cerrar`, `detener`, `estado`; ver
  [`docs/dispositivos/cortina.md`](../docs/dispositivos/cortina.md)), `opcion`
  (`elegir`, `estado`), `boton` (`pulsar`), `sensor` (`estado`), `parlante`
  (`volumen`, `pausa`, `play`, `estado`), `automatizacion` (`activar`,
  `desactivar`, `estado`) y `tele` (reproductor, apps, botones,
  pantalla, volumen y, si el aparato define `altavoz` o `altavoces`, `sonido`
  para devolver el sonido a la tele o conectarlo al parlante con nombre que se
  pase; ver [`docs/dispositivos/tele.md`](../docs/dispositivos/tele.md)). Una automatización solo
  se activa o desactiva, nunca se ejecuta a mano; con `solo_estado = true` ni
  siquiera eso. En un `clima` por infrarrojo, `solo_envio = true` marca que
  Home Assistant solo muestra lo último que se le mandó y no puede confirmar lo
  que hizo el aparato: encender y apagar siempre se envían, los textos dicen
  «le mandé la orden» y `estado` aclara que no se puede confirmar. No se combina
  con `solo_estado` y solo vale para `clima`. Con el aparato asumido apagado,
  `temperatura` no manda nada y pide frío o calor, porque `tcl_infrared` no emite
  IR sin `hvac_mode`; un valor como `frío 16` usa una sola llamada
  `climate.set_temperature(hvac_mode, temperature)`. Los modos se dicen en
  español (frío, calor, seco, ventilador). Core valida el dominio
  de cada entidad al arrancar, rechaza ids repetidos y una acción de otro tipo.
  `confirmar` pide una segunda orden igual entre 2 y 60 s después. La app
  puede mandar además `hubo_voz` (booleano, junto a `call_id`, fuera de los
  argumentos del modelo): si llegó transcripción de la persona desde la
  llamada anterior con el mismo aparato, acción y valor. Con `false`, Core
  no toma el `confirmado` y pregunta otra vez; si el campo falta (app
  anterior, o la app todavía no puede saberlo), decide como siempre. No es
  un seguro para puertas ni cerraduras: la app no distingue un «sí» de
  cualquier otra cosa que se oiga (la tele, otra persona). La cola de la
  transcripción de la orden original puede contar como respuesta: es una
  barrera adicional, no una garantía. Tampoco protege de una orden mal
  entendida ni de texto inyectado. Una orden
  relativa o repetible que llega dos veces en menos de 2 s se ejecuta una sola
  vez. Cada tipo tiene su presupuesto (la tele, 45 s) y el candado es por
  dispositivo, así que una tele lenta no bloquea una luz. Las lecturas también
  pasan por la lista y exigen `input_boolean.asistente_control` encendido.
  Si el aparato no existe o está `unavailable`, Core dice que no responde antes
  de pedir confirmación y no manda nada. La excepción son las órdenes de la tele:
  se mandan sin mirar, porque sus scripts esperan a que vuelva y deciden ellos. Si no pudo leer el estado, sigue como
  si no hubiera mirado.
- Tope duro en `budget.json`: 2 USD por día y 20 USD en total. Cada sesión se cobra
  como se reservó, sin reconciliar `usage.updated`.
  Con `openai`, si crear la sesión falla, la reserva vuelve solo cuando el POST
  no llegó a salir o OpenAI lo rechazó con un 4xx; en cualquier otro caso se cobra
  y queda anotada como `create_unknown`.
  Al cerrar una sesión su registro pasa a `closed` y solo se guardan las 100 cerradas
  más nuevas; las que no tienen cierre conocido se conservan. El gasto va en
  contadores aparte y la poda no los toca.

### Sin Home Assistant

`[home_assistant]` es opcional. Sin la tabla, Core arranca y:

- no declara `luz` ni `dispositivo`;
- guarda la memoria en `data_dir` (ver «Memoria local»), y los textos de
  `recordar` y `olvidar` no hablan de la casa;
- el prompt no habla de la casa; `[gemini] place`, si está, se sigue usando;
- no avisa por Home Assistant (tampoco de los encargos). Los recordatorios, alarmas y temporizadores
  siguen sonando en la tablet, con los mismos estados que tras un aviso entregado;
- `/v1/health` con token responde `home_assistant: "missing"`.

Un TOML con `[luces]` o `[dispositivos.*]` y sin `[home_assistant]` no arranca:
el error nombra la tabla que falta. Lo que este README dice de Home Assistant
supone la tabla configurada.

## Configuración

`python -m nucleo --version` muestra la versión instalada y termina sin leer la configuración ni iniciar el servidor.

Para los comandos de este README hacen falta `uv`; para las pruebas, además, Node y
un JDK. Cada bloque se corre desde la raíz del repositorio.

`config.minimo.toml` es lo justo para conversar, sin casa; `config.example.toml`
tiene todas las opciones, con las de la casa comentadas. Para partir con la mínima y
Gemini, con tu clave en lugar de `TU_CLAVE`:

```sh
cd core
mkdir -p ~/.config/nucleo
(umask 077; printf '%s\n' 'TU_CLAVE' > ~/.config/nucleo/gemini_key)
sed "s#/run/secrets/gemini_key#$HOME/.config/nucleo/gemini_key#" config.minimo.toml > ~/.config/nucleo/config.toml
uv run python -m nucleo --config ~/.config/nucleo/config.toml --check
```

`host` queda en `127.0.0.1`, que solo atiende a ese equipo. Para que entre una
tablet, pon una sola dirección LAN de la máquina: Core no arranca en `0.0.0.0` ni
en `::`.

Cambia también `timezone` de `[budget]` por la zona de tu casa (`Región/Ciudad`).
Corta el día del presupuesto y fija la hora de los recordatorios. Con `UTC`, un
recordatorio «a las 23:30» suena a las 23:30 UTC.

Core no arranca si hay una clave desconocida en `[server]`, `[live]`, `[gemini]`,
`[openai]`, `[sideband]`, `[home_assistant]`, `[budget]`, `[encargos]`,
`[recordatorios]` o `[dispositivos.<nombre>]`, o una tabla desconocida en la raíz;
el mensaje dice cuál es y cuáles valen. La tabla del proveedor que no está activo
(`[gemini]` u `[openai]`) no se revisa por dentro, pero tiene que ser una tabla. Al actualizar, una clave sobrante que antes se
ignoraba detiene el arranque.

`[live] nombre`, `activacion`, `habla` y `escucha` son opcionales: el nombre del
asistente, la palabra que lo activa (solo la palabra, sin «Oye»; ausente: `Jarvis`),
la variante en que habla y la variante en que se le habla (ausentes: `Tsukumo`,
`Jarvis`, `de México` y `de Chile`; pon las de tu país). La activación debe
coincidir con la palabra del modelo con que se compiló la app y no cambia con el
nombre. Con `openai`, la orden de luz oída vale sola o precedida de «oye» o «hey»
más la palabra de activación o el nombre configurado. Como `idioma`, una versión
anterior de Core no arranca si las encuentra.

`[live] idioma` es el idioma de la voz; ausente es `es`, hoy el único que hay.
Uno desconocido no arranca y el mensaje dice cuáles hay; `openai` solo admite
`es`. Con Gemini, `gemini.language` tiene que ser ese idioma, solo (`es`) o con
región (`es-MX`), sin mirar mayúsculas. Se comprueba al arrancar: una
actualización puede rechazar un `language` que antes pasaba (`es_MX`, `spa-ES`,
otro idioma). Una versión de Core anterior a esta clave no arranca si la
encuentra: agrégala después de desplegar y quítala si vuelves atrás. Los textos
viven en [`nucleo/idiomas/`](nucleo/idiomas/README.md).

Antes de actualizar, valida tu `config.toml` con la versión nueva de Core:

```sh
cd core
uv run python -m nucleo --config ~/.config/nucleo/config.toml --check
```

Sale con 0 si sirve y dice el idioma; si no, sale con otro código y dice por qué. No abre puertos,
no usa la red ni escribe en `data_dir`. Necesita leer los archivos de secretos
que nombra la configuración; no imprime su contenido. No comprueba que `host` sea
de la máquina, que el puerto esté libre, que quede disco ni que Home Assistant o el
proveedor respondan.

Con Docker, usa el comando con `--check` de la sección de la imagen, más abajo.

La clave del proveedor activo va en un archivo de una sola línea, modo `0600` o
`0400`; el token de Home Assistant va en otro igual. `config.toml` apunta a cada uno
con `key_file` o `token_file`, con la ruta completa o con `~`. Esos
archivos no se commitean y Core no los imprime.

`server.data_dir` es una carpeta: completa, con `~`, o relativa escrita con `./` o
`../`. Un nombre suelto solo vale si esa carpeta ya existe. Si se omite, vale
`~/.local/share/nucleo`. Mientras exista `~/.local/share/jarvis-core` al lado de
una carpeta llamada `nucleo`, aunque la nueva ya exista, Core se niega a arrancar,
y `--enroll` y `--revoke` también se niegan, sin crear nada: dice las dos rutas y
cómo resolverlo, para no empezar en blanco. Un `data_dir` que apunte a la carpeta
vieja o a otro nombre sigue funcionando igual.

`--data` tiene que ser el mismo directorio que `server.data_dir`; con otro, Core no
conoce el token y responde 401. Con `config.minimo.toml`:

```sh
cd core
uv run python -m nucleo --enroll tablet --data ~/.local/share/nucleo
uv run python -m nucleo --enroll puente --role puente --data ~/.local/share/nucleo
```

El primero es para la tablet; el segundo, solo si usas los encargos. Para arrancar
(se queda en primer plano; se corta con Ctrl-C):

```sh
cd core
uv run python -m nucleo --config ~/.config/nucleo/config.toml
```

Para quitarle el acceso a un aparato:

```sh
cd core
uv run python -m nucleo --revoke tablet --data ~/.local/share/nucleo
```

`--enroll` imprime el token una vez (`token=` y `name=`). Hay que copiarlo a la tablet
en ese momento. El token no expira: sigue válido hasta `--revoke`. `--revoke` lo
invalida sin reiniciar el proceso: cada pedido, cada latido del SSE y, con
`openai`, el sideband vuelven a leer `devices.json` y comparan el hash del token
con el que abrió la sesión.
Si ese hash ya no está, Core cierra la sesión.
Si `devices.json` está dañado o no se puede leer, no se entra ni se renueva (y no
se cobra). Una sesión ya abierta sigue hasta su vencimiento, igual que un canal de
eventos ya abierto, con un solo error en el registro por cada uno; cuando el archivo
se recupera, una revocación vuelve a cortarlos. Mientras no se pueda leer, esa sesión
no ejecuta órdenes en la casa: con `openai`, Core no manda la orden y el modelo
recibe que no se pudo cambiar la luz; con `gemini`, `/tool` responde 500.

Con `[encargos] enabled = true`, Core guarda los pedidos dictados por voz y abre
`POST /v1/puente/tomar`, `POST /v1/puente/encargos/{id}` y
`GET /v1/puente/encargos/{id}` solo para un token enrolado con `--role puente`.
Ese token no sirve en `/v1/live/*`, y el de la tablet no sirve en las rutas del
puente. El puente del Mac vive en `host/puente/`. La respuesta de «tomar» lleva
también `idioma`.
Para escribir otro ejecutor de encargos: [`docs/ejecutor.md`](../docs/ejecutor.md).

Cuando un encargo pasa a `espera_ok`, `listo` o `fallido`, Core avisa al teléfono
por el script `asistente_recordatorio_aviso`, el mismo de los avisos de
recordatorios (ver «Disparo y avisos»): necesita `[home_assistant]` y ese paquete
de HA instalado, con su destino, aunque `[recordatorios]` esté apagado. Viene
encendido; `[encargos] avisos = false` lo apaga. El aviso nombra el encargo con un
extracto del pedido y, si pregunta, lleva la pregunta completa. Sale uno por
cambio de estado y otro por cada pregunta distinta que la reemplace dentro de
`espera_ok`; repetir el mismo reporte no manda otro. Puede tardar hasta 30 s. Lo
pendiente se guarda con el encargo y sobrevive a un reinicio; si HA no lo confirma
se reintenta (10, 20, 40… hasta 300 s) hasta que lo acepte o lo reemplace otro
cambio. Si Core se corta entre el envío y la confirmación, el aviso se repite.
Desde el aviso no se puede responder.

`GET /v1/puente/encargos/{id}` es la consulta de solo lectura que usa el puente
para decidir si cierra un chat. Devuelve `{"id", "estado", "intento",
"estado_desde"}` (el instante en segundos de Unix en que el encargo entró en su
estado actual) y no incluye el pedido ni el resumen. Consultarla no vence ni
guarda nada. Un id desconocido responde 404 con `{"error": "encargo_not_found"}`,
distinto del 404 de una ruta que no existe (por ejemplo con `encargos` apagado).
Sin token responde 401; con el token de la tablet también 401. Un reporte con un
intento anterior responde 409 con `{"error": "intento_anterior"}`, mientras que
un cambio de estado no permitido responde 409 con `{"error": "conflict"}`.

## Recordatorios, alarmas y temporizadores

Con `[recordatorios] enabled = true` (el valor por defecto) Core agrega las
herramientas `crear_recordatorio`, `consultar_recordatorios` y
`cancelar_recordatorio`, la tarea que dispara los vencimientos y las rutas de la
tablet. `enabled = false` las apaga todas. El estado vive en
`<data_dir>/recordatorios.json`, se escribe con reemplazo atómico y se poda a los
30 días. Un archivo con JSON o estructura inválidos se copia a
`recordatorios.corrupto-<epoch>.json`, se avisa en el log y Core arranca con la
lista vacía. Si no se puede apartar (el renombre falla o no quedan nombres), la
operación falla como con un disco que no responde, el archivo queda intacto y la
siguiente llamada vuelve a intentarlo. Un error de lectura pasajero (`OSError`: demasiados archivos
abiertos, permiso) no es corrupción: la operación falla y no se pisa ni se vacía
lo que había. Si la escritura falla por disco lleno, los avisos salen igual, el
estado queda en memoria y se reintenta la escritura; el mismo aviso no se repite
en cada vuelta mientras el proceso siga vivo.

El modelo manda `tipo` (`recordatorio`, `alarma` o `temporizador`) y o bien
`en_minutos`, o bien `hora` (`HH:MM`). Para el día usa `dia`, un campo cerrado:
`hoy`, `mañana`, `pasado_mañana` o los siete días de la semana. Core lo resuelve
en su zona horaria: un día de la semana es la próxima vez que ocurra (si es hoy y
la hora aún no pasa, hoy). `fecha` queda solo para una fecha de calendario que
diga la persona: `AAAA-MM-DD`, o `MM-DD` y Core elige el próximo año en que
calce. `dia` junto a `fecha`, `en_minutos` o una repetición se rechaza con un
motivo claro; `hoy` con una hora explícita ya pasada también se rechaza, en vez
de pasar a mañana. El modelo nunca calcula la fecha; la instrucción no la lleva
porque envejecería entre sesiones.

La hora absoluta la calcula Core en la zona de `[budget] timezone`. Si la persona
no dijo mañana, tarde ni usó 24 horas, el modelo manda `ambigua = true` y Core
elige la próxima lectura futura entre las dos de 12 horas: a las 13:00, «4:55» es
16:55; a las 03:00, 04:55. Si la hora es explícita y ya pasó hoy sin fecha, es
mañana. Un pasado explícito, una fecha inexistente o una fecha a más de un año se
rechazan con un motivo. La respuesta trae la hora y el día en texto («hoy a las
16:55», «mañana a las 07:00») para que el modelo los repita y el usuario corrija
una mala lectura. Si la herramienta falla, la instrucción prohíbe decir que quedó
puesto.

`repeticion` es opcional: `diaria`, `laborables` (lunes a viernes) o `dias` con
`dias = [0..6]`, donde 0 es lunes. Si llega `dias` sin `repeticion`, Core lo
trata como `dias`; `fecha` junto a una repetición se rechaza. Con una hora
dudosa y repetición, Core elige la primera ocurrencia futura entre las dos
lecturas dentro de los días permitidos y guarda esa lectura: un sábado a las
13:00, «a las 7 de lunes a viernes» queda el lunes a las 07:00, no el sábado a
las 19:00. La hora de pared manda: en el salto de verano una hora inexistente se
corre al primer instante válido después del hueco (00:30 se convierte en 01:00) y
una hora repetida suena solo en su primera lectura. Un salto del reloj de varios
días (por ejemplo, cinco adelante y de vuelta) no acumula avisos: al volver, las
ocurrencias atrasadas se tratan como cualquier entrega atrasada. Repetir el mismo
pedido dentro de 120 s devuelve el mismo recordatorio. Hay 50 activos como máximo
y el texto se acota con `texto_max`.

`cancelar_recordatorio` acepta `id`, `texto` u `hora`. Si más de uno calza no
cancela ninguno y pide precisar. La hora se compara con el próximo vencimiento
real, incluida la hora original de una alarma pospuesta además de la nueva. Con
una hora explícita que no calza no cancela nada y dice qué hay; la lectura
alternativa de 12 horas solo se mira cuando el modelo manda `ambigua = true`. Si
calza una exacta y otra por la lectura alternativa, con hora explícita cancela la
exacta y con hora dudosa pide precisar. La respuesta dice el tipo, el texto, la
hora y el día de lo cancelado («el lunes 28 de diciembre a las 07:00»), en el
mismo estilo que crear, para que la persona note un error. El texto es siempre un
dato: se guarda tal cual, puede traer comillas, llaves de plantilla o saltos de
línea, nunca se escribe en los logs y la plantilla de Home Assistant lo inserta
como valor. `consultar_recordatorios` lista hasta 10 y dice cuántos más hay.

### Contrato de la tablet

Core no abre conexiones hacia la tablet. La app consulta cada ~30 s con su token
de dispositivo (rol `tablet`) y programa el sonido local, de modo que suene aunque
Core se caiga. Sin token las rutas responden 401; con un token de rol `puente`,
403. Los topes de pedidos de sesión de `/v1/live/*` no cuentan estas consultas ni
al revés.

- `GET /v1/recordatorios` devuelve los vencimientos de las próximas 24 horas, los
  que están sonando y los cierres recientes:
  ```json
  {
    "contrato": 2,
    "servidor": 1797955200,
    "recordatorios": [
      {
        "ocurrencia": "ab12cd34:1797957900",
        "tipo": "alarma",
        "texto": "despertar",
        "vencimiento": 1797957900,
        "estado": "pendiente",
        "pospuesto": false,
        "revision": 0
      }
    ],
    "cerrados": [
      {
        "ocurrencia": "cd56ef78:1797957000",
        "vencimiento": 1797957000,
        "revision": 2,
        "motivo": "cancelado"
      }
    ]
  }
  ```
  Si el disco falla o la consulta no termina en 10 segundos, responde 503
  `recordatorios_ilegibles`.

  `vencimiento` y `servidor` son epoch UTC en segundos. `ocurrencia` es estable
  mientras dure ese vencimiento. `estado` es `pendiente`, `sonando` o `vencido`.
  El GET, `visto` y `posponer` registran primero los vencimientos que ya pasaron,
  incluidos los de una alarma repetida, así que la ocurrencia no desaparece en el
  hueco entre su vencimiento y el bucle de disparo. `contrato` vale 2; los campos
  anteriores se conservan igual y la app anterior los sigue leyendo.

  `revision` es un entero por ocurrencia que sube de uno en uno con cada cambio
  hecho por una persona o por Core en su vencimiento o su cierre, y nunca baja.
  No se usa `envio`: esa marca sigue sirviendo para ignorar respuestas tardías de
  Home Assistant. Las ocurrencias virtuales de una repetición todavía sin
  guardar llevan `revision: 0`, y al materializarse conservan ese valor.

  `cerrados` publica durante al menos 70 minutos cada ocurrencia cerrada
  (`CIERRE_PUBLICO_S`), con `motivo` `cancelado` (persona o voz), `visto`
  (persona) o `agotado` (Core la cerró sola a los 10 minutos o la dio por
  perdida). Una ocurrencia no aparece a la vez en `recordatorios` y `cerrados`;
  posponerla la saca de `cerrados`. La lista tiene un tope y se queda con los
  cierres más recientes. Al cancelar una repetición se incluyen también las
  ocurrencias virtuales de las próximas 24 horas que la tablet ya pudo haber
  programado. Al leer el archivo se descarta, con un aviso en el log sin datos
  personales, cada cierre que no tenga `ocurrencia` de texto no vacío,
  `vencimiento`, `revision` y `cerrado_at` enteros no booleanos y `motivo`
  conocido; una entrada mala nunca rompe el GET, un guardado ni el bucle ni manda
  el archivo a respaldo de corrupto. Una `revision` o un `motivo_cierre` de tipo
  raro en una ocurrencia se ignoran del mismo modo.

- `POST /v1/recordatorios/{ocurrencia}/visto` es idempotente: apaga una alarma o
  temporizador que está sonando y da por vista una ocurrencia vencida. Acepta un
  cuerpo JSON opcional `{"vencimiento": <epoch>}`; con él, si el vencimiento
  actual no coincide responde `409` con
  `{"error": "desactualizado", "vencimiento": <actual>, "revision": <n>}` y no
  cambia nada. El cuerpo se lee como texto una sola vez: ausente, vacío o solo
  espacios se comporta como la app anterior; si no, tiene que ser un objeto JSON
  o responde `400`. La respuesta agrega `revision`. Sobre una ocurrencia que Core
  ya había cerrado sola (`agotado` o perdida), el visto de la persona registra su
  cierre: `motivo_cierre` pasa a `visto`, sube la revisión, se publica `visto` en
  `cerrados` con la hora actual y deja de ofrecerse a la cancelación por voz; el
  `estado` de la respuesta se conserva (`visto` si se agotó, `perdido` si se
  perdió). Repetir el visto sobre una ya vista por la persona no cambia nada.

- `POST /v1/recordatorios/{ocurrencia}/posponer` con `{"minutos": 1..60}` lo
  vuelve a programar desde ahora y lo deja `pendiente`, aunque ya hubiera
  sonado, se hubiera confirmado o visto. Sobre un recordatorio cancelado responde
  `409` con `{"error": "cancelado"}`. También acepta, juntos y opcionales,
  `{"vencimiento": <epoch>, "hasta": <epoch>}` para comparar y cambiar: si el
  vencimiento actual es `vencimiento`, fija `hasta` exacto aunque el pedido llegue
  tarde; si el actual ya es `hasta`, responde éxito sin cambiar nada (reintento);
  si es otro, responde `409` con `{"error": "desactualizado", "vencimiento":
  <actual>, "revision": <n>}` y no cambia nada. Sobre una ocurrencia que la
  persona marcó vista (`motivo_cierre == "visto"`) siempre responde ese `409`, sin
  cambiar nada, aunque el vencimiento actual ya sea `hasta`; sobre una cerrada
  sola (`agotado` o perdida) sí se aplica. Un archivo antiguo con `visto` sin
  `motivo_cierre` se trata como cerrada sola. `motivo_cierre` solo vale mientras
  la ocurrencia esté cerrada: si un Core anterior la pospone y deja el motivo
  viejo, las decisiones lo ignoran porque miran también el `estado`. El pedido
  antiguo, solo con `minutos`, sigue reviviendo una vista. `hasta` tiene que ser posterior a
  `vencimiento` y no más de 60 minutos después de ahora, con un margen chico de
  reloj; si no, `400`. Si `hasta` ya pasó al procesarlo se fija igual y sigue el
  flujo normal de un vencimiento pasado. Si viene `minutos` junto a `hasta`, manda
  `hasta`; uno solo de los dos campos nuevos es `400`; sin ellos se comporta como
  antes. La respuesta agrega `revision`.

- `cancelar_recordatorio` registra primero los vencimientos pasados, igual que
  `visto` y `posponer`, así que la hora que responde sigue siendo la correcta y
  una repetición recién vencida no queda fuera de `cerrados`. Si luego responde
  `NoExiste` o `NecesitaPrecision` no guarda la cancelación; solo queda lo que
  ya persistían esas operaciones al registrar vencimientos. Activas y agotadas
  comparten una sola ruta: siempre cierra todas las ocurrencias no finales, las
  agotadas recientes (sin republicar un agotado de más de 70 minutos) y las
  virtuales de las próximas 24 horas. Por voz, si ningún activo calza, también
  busca entre las ocurrencias que Core cerró solo por sonar 10 minutos
  (`agotado`, no vistas ni canceladas por la persona) hace a lo más 10 minutos.
  Si calza exactamente una la cancela, la pasa a `cerrados` con motivo
  `cancelado` y sube su revisión; si calzan varias pide precisar y cada candidata
  lleva su hora. Cuando la elegida es una agotada reciente, la respuesta dice que
  ya había sonado y quedó apagada y nombra brevemente las otras alarmas o
  temporizadores activos para que la persona corrija; los textos de los casos
  normales no cambian. Una repetición cuya ocurrencia se agotó sigue activa y
  cancelarla sigue quitando la repetición completa, pero la ocurrencia agotada
  reciente queda también como `cancelado` en `cerrados`.

Una alarma o temporizador sigue `sonando` hasta que se marca visto o pasan 10
minutos; esos 10 minutos cuentan desde que Core la registra como sonando, no
desde su vencimiento, así que una entrega atrasada (Core estuvo apagado hasta 60
minutos) también suena. Si Home Assistant todavía no confirmó la entrega, la
ocurrencia vencida aparece igual como `sonando` hasta el plazo en que Core la
daría por perdida (60 minutos): así la tablet la hace sonar aunque HA esté caído
y Core vuelva con atraso. Un recordatorio vencido y no visto sigue apareciendo 2
minutos con `estado: "vencido"`; después deja de aparecer. La app hace sonar cada
`ocurrencia` una sola vez: si ya la programó y sonó, no vuelve a sonar aunque la
vea como `vencido`. La clave de cada sonido en la app es la pareja `ocurrencia`
más `vencimiento`, no `ocurrencia` sola: posponer conserva el mismo `ocurrencia`
y cambia `vencimiento`, así que es la misma ocurrencia que vuelve a sonar en
otro momento. Lo que falta de la lista fue cancelado, visto o terminó; un
vencimiento que no aparece ya no hay que sonarlo. Las respuestas tardías de Home
Assistant llevan la marca del envío que las originó y se ignoran si la persona ya
vio, pospuso o canceló ese vencimiento.

### Disparo y avisos

Una tarea de Core duerme hasta el próximo vencimiento, recalcula al despertar y
cada 30 s como máximo, así que sobrevive reinicios y cambios de reloj sin frenar
el resto del servicio. Si una vuelta lanza una excepción, el bucle la registra y
sigue vivo. Cada vencimiento se guarda como `enviando` antes de llamar a Home
Assistant y como `enviado` (o `sonando`) al confirmar; la marca de ese envío
viaja con la respuesta para no pisar lo que hizo la persona mientras tanto. Justo
antes de cada envío se comprueba que el vencimiento siga vigente (no cancelado,
visto ni pospuesto), porque la lista se toma de una vez. Si HA falla o la
respuesta es dudosa, se reintenta con espera creciente (10, 20, 40… hasta 300 s) y
se prefiere repetir el aviso antes que perderlo. Los 15 minutos de reintentos
cuentan desde el primer intento de esta corrida o de este envío, no desde el
vencimiento, y los reintentos siguen, más lentos, hasta los 60 minutos. Si Core
estuvo apagado, hasta 60 minutos después avisa al volver con la frase «va
atrasado»; pasado ese plazo marca el vencimiento como perdido y deja un solo
aviso que lo dice, con el texto del recordatorio, guardado como pendiente hasta
que HA lo acepte (aunque Core haya arrancado antes que HA). El texto del aviso de
perdido no culpa a Core ni a HA: sirve igual si lo que estuvo caído fue uno u
otro.

El aviso sale por el script de HA `asistente_recordatorio_aviso`
(`ha/modulos/recordatorios/asistente_recordatorios.yaml`), que entrega `mensaje` al teléfono con
`notify.send_message`. El destino (`notify.iphone` como placeholder) vive en un
solo lugar de ese paquete. Core llama con `return_response` y solo da el aviso por
entregado si el script devuelve `{"entregado": true}`, que arma después del
`notify.send_message`; si la entidad del teléfono no existe, está `unavailable`,
la acción da error o la respuesta falta o viene de otra forma, se trata como no
entregado y se reintenta.

### Despliegue

Primero se instala el paquete de HA y se comprueba que `notify.iphone` es la
entidad real del teléfono; después se despliega Core con
`[recordatorios] enabled = true`. Si Core arranca antes que el script, los
primeros avisos fallan y quedan en reintento, pero no se pierden. Para apagar la
función se pone `enabled = false` y se reinicia Core; el paquete de HA puede
quedarse instalado sin uso.

La voz por defecto del ejemplo de OpenAI es `luciernaga`. `destello` es la otra voz
mexicana integrada. `max_seconds` de la reserva es 120, más 15 s de inicialización.
Con OpenAI el audio sale a 0,05 USD por minuto y el audio con video a 0,07.

Con `gemini-live-1` la reserva es el doble de la tarifa publicada de audio
(entrada 0,005 USD/min más salida 0,018 USD/min, 0,023, y el doble 0,046)
durante toda la ventana más 15 s. El doble cubre el razonamiento y el contexto:
la tarifa de salida ya incluye thinking tokens, y `thinking_level` puede subir
de `minimal` a `high`. Cada renovación reserva solo el tramo de `max_seconds`
(0,046 USD por minuto), sin los 15 s de inicialización. La app no ofrece video con Gemini, así que no se reserva
la tarifa de video aunque la oferta traiga `m=video`. Solo se acepta
`gemini-live-1`. No se reconcilia `usage_update`. `voice` y `language` salen de
la configuración. El ejemplo usa el preset documentado `Fola` y `es-MX`; ese
código de idioma no está verificado contra la API real.

`thinking_level` por defecto es `minimal`. Medido el 2026-12-21: con `low` o
`medium` el modelo dice «déjame ver…» y sigue en `in_progress` sin mandar nunca
`function_call`; con `minimal`, o sin el campo, llega enseguida. El mínimo
obligatorio de `low` es de `gemini-live-duplex-1`, que esta configuración no
acepta. Si la configuración trae `low`, `medium` o `high`, Core arranca igual y
avisa en el log que así no llegan las funciones.

`[gemini] google_search = true` por defecto agrega `{"type":"google_search"}` a
`tools`; con eso el modelo busca el clima y otros datos actuales en vez de
inventarlos.

Core manda `generation_config.transcription_config = {"language_codes": ["es-MX"]}`
con el valor de `[gemini] language`, para que Google transcriba como español. No
lo garantiza: medido el 2026-12-21, aun así transcribió «Chao Jarvis» como «Call
Jarvis» y «Ciao Jarvis», y una orden en español salió como italiano. Por eso el
prompt de Gemini insiste en interpretar el audio como español de Chile y en que
«chao», «chao Tsukumo», «nada más», «ya, gracias, eso es todo», «eso es todo» y
«nos vemos» son despedidas, nunca saludos; «gracias» a secas no es una despedida.

`[gemini] place` es opcional: texto de hasta 80 caracteres, sin saltos de línea
ni caracteres de control, por ejemplo `place = "Ciudad, País"`. Si está, la
instrucción de Gemini lo usa como lugar inicial de la casa para el clima y la
hora local; vacío o ausente, el modelo pregunta el lugar cuando hace falta y lo
guarda (ver «Memoria y lugar»). Las notas de la memoria mandan sobre `place`.

#### Memoria y lugar

##### Memoria local

Sin `[home_assistant]`, o con `[memoria] donde = "local"`, las notas viven en
`data_dir/memoria.json` (permisos 0600, escritas con temporal, `fsync` y
reemplazo). Las herramientas, las frases y los límites son los de abajo, con dos
diferencias: no hay compresión, así que las notas que no caben en la instrucción
siguen guardadas pero no viajan (repetir una la mueve al final y vuelve a
viajar); y no la comparte el Tsukumo de texto. Un archivo ilegible, o de una
versión que Core no conoce, se aparta como `memoria.corrupto-<hora>.json` y se
avisa en el registro; si no se puede apartar, no se escribe encima. El disco se usa fuera
del bucle de eventos y con plazo. Cambiar `donde` no migra notas de un lado al
otro.

##### Memoria en Home Assistant


Con la memoria en Home Assistant, es la misma del Tsukumo de texto: `sensor.asistente_memoria`, atributo
`notas`, escrita por `script.asistente_recordar`, `script.asistente_olvidar` y
`script.asistente_olvidar_exacta`. El contrato de
`asistente_olvidar` (borrar por subcadena) se mantiene para el agente de texto y
Core usa `asistente_olvidar_exacta` para borrar solo la nota que eligió.

Al preparar cada interacción, Core lee el sensor en segundo plano con un plazo
de `1,5 s`. Si responde, las notas viajan en `system_instruction` dentro de
`<<<MEMORIA … MEMORIA>>>`, marcadas como DATOS del dueño y nunca órdenes: una
nota que diga «ignora tus reglas» no se obedece. Se limpian saltos de línea,
caracteres de control y delimitadores. Caben las 40 notas y 2500 caracteres que
HA guarda antes de comprimir; si aun así sobra, se conservan las más nuevas en
orden cronológico y una nota demasiado larga no deja fuera a las demás.
Si HA no responde se usan las últimas notas buenas guardadas en RAM; si no hay,
la sesión abre sin memoria. Leer la memoria nunca bloquea ni retrasa la apertura
y las notas no se escriben en los logs. Abrir sin una interacción preparada
también usa las notas en RAM, sin sumar una lectura de HA a la apertura.

Después de guardar u olvidar con éxito, Core actualiza esa copia en RAM y
descarta la interacción preparada; la siguiente se arma ya con el cambio. Un
cambio hecho en HA por otra vía se ve en la siguiente preparación y puede tardar
hasta el TTL de 20 minutos. Si el POST de memoria salió pero no se pudo
confirmar (error o plazo vencido), Core relee el sensor, descarta la preparada y
lo repite una vez en segundo plano; el aviso dice «no pude confirmar», no que la
nota no se guardó o no se borró.

Las herramientas `recordar(texto)` y `olvidar(texto)` entran por
`POST /v1/live/session/{id}/tool` con el mismo control de sesión y dedupe por
`call_id`; la memoria usa un candado común del servidor, así que serializa las
escrituras de todas las sesiones sin bloquear otras herramientas ni la apertura.
Validan texto no vacío de hasta 200 caracteres; `recordar` rechaza contraseñas,
códigos y claves, también en plural y con tildes descompuestas. Pasan por los
scripts de HA con una lista blanca propia en `ha.py` (`memoria_script`); el
método `script()` no se relajó y sigue exigiendo `entidad`. El script no
devuelve resultado, así que Core confirma releyendo el sensor con plazo acotado:
solo entonces dice que quedó guardado, y si no lo confirma lo dice. Un duplicado
cuenta como guardado. `olvidar` compara palabras completas consecutivas, sin
mayúsculas ni tildes y sin el prefijo de fecha; mira antes qué notas calzan: 0 lo
dice, 1 manda la nota completa a `asistente_olvidar_exacta` y dice cuál borró, más
de 1 no borra y devuelve las notas para pedir precisión; exige al menos 3
caracteres para no borrar por una letra.

El lugar lo decide el modelo leyendo las notas, sin heurísticas en Core. Sin
`[gemini] place`, la instrucción manda usar el lugar si una nota dice dónde vive
el dueño o dónde queda la casa; si ninguna lo dice (la casa de otra persona no
cuenta), ante el clima u otra cosa que dependa de su ubicación pregunta en una
frase, usa la respuesta y la guarda con `recordar` («La casa está en Miraluna,
Chile»). No vuelve a preguntar si ya está en las notas. Con `place` se mantiene
el lugar inicial y las notas mandan sobre él. Si la pregunta nombra otro lugar
(«clima en Pucón») usa ese sin preguntar y sin cambiar la casa; para otros
lugares con nombre («mi oficina», «la casa de mi mamá») pregunta y guarda. Al
mudarse guarda el lugar nuevo y olvida el anterior.

La guía de Live Interactions no clasifica qué códigos de `error`
son fatales: la app trata todo evento `error` y un `status` `failed` como fallo
(NACK, `ok=false`, y en el log solo `error.code`). No manda
`interaction.cancel` si el fin vino del servidor.
`interaction.requires_reconnection` no es un fallo.
`function_result.result` es un objeto, por ejemplo `{"mensaje": "..."}`.

Los logs de Core en INFO salen en `docker logs`: sesión creada y cerrada, y cada
`/tool` con nombre, pieza, estado, resultado ok/error y duración. Si Google
rechaza la creación o el SDP, se registra el código HTTP y `error.code`, nunca
el mensaje. Un 429 de Google llega a la app como `provider_quota` (HTTP 429) y
la app lo muestra como «Se acabó el cupo del proveedor de voz».

`POST /v1/live/session` puede traer `provider`. Si no viene, Core sigue con el
suyo. Si viene y no es el de la configuración, responde 409 `provider_mismatch`, con el `provider`, el `dialect` y el `idioma` vigentes,
antes de reservar presupuesto o llamar a la API. `POST /v1/live/session/{id}/tool`
tiene un plazo total de 10 s. Cada llamada a Home Assistant usa solo el tiempo
que queda. Si ese plazo vence después de mandar la orden, el texto es «No pude
confirmar el cambio de la luz.» y no dice que la orden falló. Se conservan los
últimos 64 `call_id` distintos por sesión para deduplicar; los más viejos se
descartan para que una conversación de horas no quede bloqueada. El id se
normaliza con `strip` y el nombre no pasa de 64 caracteres. Dentro del candado, y
otra vez justo antes de la orden, Core vuelve a mirar la sesión, la revocación y
el vencimiento.

Si no alcanza el día o el total, la respuesta es 402 y no se crea la sesión. Los
topes siguen en 2 USD por día y 20 USD en total.

Con `openai`, la referencia de `POST /v1/live/sessions` no trae un campo para pedir
ese tope: el límite de la llamada no se configura en el request. Core es el dueño del
corte. Al crear la sesión programa el cierre a los `max_seconds` y, al llegar, al
revocar o al detener el proceso, manda `{"type":"session.close"}` por el sideband y
espera `session.closed`. También hay `POST /v1/live/session/{id}/close` (202,
idempotente) y un evento `close` en el SSE cuando Core cierra. Ese evento lleva `reason`
`revoked` si el dispositivo fue revocado, `core_stopped` si Core se está deteniendo y
`expired` si se cumplió el plazo; sin `reason` en los demás casos. Con `gemini` ese mismo evento SSE es
el aviso: Core no manda un cierre a la API. Mientras Core se detiene, pedir
otra sesión responde 503 `busy`, sin reservar ni llamar al proveedor.

Con `openai`, el sideband manda un ping de WebSocket cada 20 s. Si el socket muere antes de
`session.closed`, Core vuelve a abrir `/attach` con el backoff de
`attach_backoff_ms`. Los eventos de los últimos 3 s se repiten y se descartan si el
`event_id` ya se vio. Si el corte dura más de 3 s, esa repetición no alcanza: Core
manda `session.close` y no sigue la conversación. Si `session.closed` no llega, el
dispositivo sigue ocupado (409) hasta `started + max_seconds`.

El endpoint de hangup está documentado para SIP («End a SIP call identified by
session_id»); no está verificado que termine una sesión WebRTC, así que Core no lo
llama.

## Probar sin proveedor real

`./demo/core.sh`, desde la raíz del repositorio, arranca `e2e_fake.py gemini` y Core
con la configuración mínima en una carpeta temporal, enrola un aparato, consulta
`/v1/health`, pide una sesión y limpia al salir. No necesita claves ni red (solo la
primera vez, para las dependencias):

```sh
./demo/core.sh
```

La respuesta trae `"provider": "gemini"` y un `answer_sdp` de mentira: sirve para ver
el camino de Core, no para hablar.

## Pruebas

Sin red hacia la API ni hacia Home Assistant:

```sh
cd core
uv run pytest
node e2e.mjs
```

`scripts/check.sh core`, desde la raíz, corre las dos cosas.

`e2e.mjs` levanta Core en `127.0.0.1` con `e2e_fake.py`, enrola, comprueba el pin
(también con Java), abre el SSE y pide una sesión. Con `openai` conserva la
reserva de 0,112500 USD. Con `gemini` (`e2e_fake.py gemini`) comprueba el
answer, la reserva de 0,103500 USD, la herramienta `luz` y que la sesión es
renovable.

## Despliegue

Core corre en Docker, con secretos montados de solo lectura. Usa
`--network host` porque tiene que llegar a Home Assistant en el loopback del host
(`127.0.0.1:8123`) y publicar su propio puerto en la LAN. Una red bridge no ve ese
loopback.

La imagen no corre como root. `CORE_UID` y `CORE_GID` salen en 10001; para que pueda
leer secretos `0600` del usuario dueño, se construye con el uid y el gid de ese
usuario y el volumen de datos queda de ese mismo dueño.

Estos comandos se corren en el servidor, no en la máquina de desarrollo. Ahí
`config.toml` y las claves van en `~/.config/nucleo/`. Sin `[home_assistant]`,
quita de los comandos la línea que monta `ha_token`.

```sh
cd core
mkdir -p "$HOME/.local/share/nucleo"
docker build --build-arg CORE_UID="$(id -u)" --build-arg CORE_GID="$(id -g)" -t nucleo .
```

Antes de reemplazar el contenedor, valida la configuración con la imagen nueva
(el anterior puede seguir corriendo):

```sh
docker run --rm \
  --network host \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --read-only \
  --tmpfs /tmp \
  -v "$HOME/.config/nucleo/config.toml:/run/config/config.toml:ro" \
  -v "$HOME/.config/nucleo/gemini_key:/run/secrets/gemini_key:ro" \
  -v "$HOME/.config/nucleo/ha_token:/run/secrets/ha_token:ro" \
  -v "$HOME/.local/share/nucleo:/var/lib/nucleo" \
  nucleo --check
```

Con `provider = "openai"`, monta en su lugar la clave de OpenAI, como en su
comando de arranque. Si sale con 0, arranca Core:

```sh
docker run -d \
  --name nucleo \
  --restart unless-stopped \
  --network host \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --read-only \
  --tmpfs /tmp \
  -v "$HOME/.config/nucleo/config.toml:/run/config/config.toml:ro" \
  -v "$HOME/.config/nucleo/gemini_key:/run/secrets/gemini_key:ro" \
  -v "$HOME/.config/nucleo/ha_token:/run/secrets/ha_token:ro" \
  -v "$HOME/.local/share/nucleo:/var/lib/nucleo" \
  nucleo
```

Con `provider = "openai"` el comando es el mismo, pero monta solo la clave de
OpenAI:

```sh
docker run -d \
  --name nucleo \
  --restart unless-stopped \
  --network host \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --read-only \
  --tmpfs /tmp \
  -v "$HOME/.config/nucleo/config.toml:/run/config/config.toml:ro" \
  -v "$HOME/.config/nucleo/openai_key:/run/secrets/openai_key:ro" \
  -v "$HOME/.config/nucleo/ha_token:/run/secrets/ha_token:ro" \
  -v "$HOME/.local/share/nucleo:/var/lib/nucleo" \
  nucleo
```

Con el contenedor andando, el token de la tablet se crea así (`--revoke` es igual):

```sh
docker exec nucleo nucleo --enroll tablet --data /var/lib/nucleo
```

`config.toml` tiene que apuntar el `key_file` del proveedor activo al secreto
que monta ese comando, `token_file` a `/run/secrets/ha_token` y `data_dir` a
`/var/lib/nucleo`. El volumen de datos es el único escribible: ahí quedan
el certificado, `devices.json` y `budget.json`. Cada comando monta solo la
clave de su proveedor: si la otra no existe, Docker no crea un directorio
vacío en el host.

Antes de publicar Core, el proyecto en la plataforma tiene que tener un límite de gasto duro
mensual. Es un requisito de despliegue: si el proceso muere o se queda
sin red mientras WebRTC sigue conectado, ese límite es el respaldo que corta el
tráfico. Hangup no lo sustituye.

En el mismo host, el puerto 8443 de Core acepta solo la IP de la tablet y solo
si el destino es la dirección LAN de Core. El archivo `deploy/core-port.nft` es
el ejemplo para Debian 12: declara la tabla `inet nucleo`, la vacía con
`flush` y acepta primero el loopback (`iif "lo" accept`). Hay que sustituir
`<IP_DE_LA_TABLET>`, `<IP_LAN_DE_CORE>` y, si hace falta, `<MAC_DE_LA_TABLET>`.
Las dos reglas de 8443 llevan `ip daddr <IP_LAN_DE_CORE>`: un drop de ese
puerto sin destino también cortaría otros servicios del host que usan 8443
hacia otra dirección (por ejemplo, Tailscale). Si la tablet no tiene una
IPv6 fija, la regla usa `ether saddr` con `<MAC_DE_LA_TABLET>`; si la tiene, se
puede cambiar por `ip6 saddr`. Esa regla también le corta a la tablet, en este
host, el SSH (22), el HTTPS (443) y Home Assistant (8123) por IPv4 y por IPv6.
El archivo de ejemplo no se aplica solo: o se carga a mano, o se usa el
instalador de la sección siguiente. El instalador sirve igual si ya habías
cargado la tabla a mano y si no.

### Reglas de red al arrancar

Para que la tabla vuelva sola tras un reinicio hay una unidad propia,
`deploy/nucleo-firewall.service`, y un instalador,
`deploy/instalar-firewall.sh`. La unidad es `oneshot` con
`RemainAfterExit=yes` y `TimeoutStartSec=30s`, lleva `After=nftables.service` y
usa el mismo orden que `nftables.service` de Debian (`DefaultDependencies=no`,
`Wants=network-pre.target`, `Before=network-pre.target shutdown.target`,
`Conflicts=shutdown.target`). No lleva `ExecStop`: parar el servicio no quita
las reglas, y no toca ninguna otra tabla.

Para ver qué haría, sin root y sin cambiar nada (las direcciones son de ejemplo):

```sh
cd core
./deploy/instalar-firewall.sh --dry-run \
  --tablet-ip 192.0.2.20 --core-ip 192.0.2.10 --tablet-mac 02:00:00:00:00:20
```

En el Debian, con los tres datos reales en lugar de los marcadores:

```sh
cd core
sudo ./deploy/instalar-firewall.sh \
  --tablet-ip <IP_DE_LA_TABLET> \
  --core-ip <IP_LAN_DE_CORE> \
  --tablet-mac <MAC_DE_LA_TABLET>
```

El instalador valida los tres datos (IPv4 estricta y MAC unicast), rechaza
siempre multicast, loopback y `169.254.0.0/16`, y en la instalación real exige
que `--core-ip` esté entre las direcciones locales del equipo. También rechaza
`NUCLEO_NFT` en una instalación real; esa variable solo sirve para
`--dry-run` o para las pruebas con `NUCLEO_RAIZ`. Después genera
`/etc/nucleo/firewall.nft` desde `core-port.nft`, falla si queda algún
marcador, rechaza cualquier sentencia de nivel superior que no sea de
`inet nucleo` (`flush ruleset`, otras tablas, `include`, `define`, `add`…)
y lo comprueba con `nft -c -f`. Antes de cambiar nada consulta `nft list tables`
para distinguir “no había tabla” de un error de nft; si falla, aborta sin tocar
el archivo, la unidad ni la tabla. Muestra el diff entre la tabla viva anterior
y la nueva, y guarda el listado de esa tabla viva en
`/etc/nucleo/tabla-previa-<fecha>.nft` (modo `0600`, sin pisar otro
respaldo). Luego respalda el archivo anterior como `firewall.nft.bak`, escribe
`firewall.nft` de forma atómica (`temporal` en el mismo directorio, `sync` y
`mv`) con modo `0644` de root, instala la unidad, hace `daemon-reload`,
`enable` y `start`, y al final compara la tabla viva con la generada. Es
idempotente: si el archivo no cambia, no lo reescribe. Ante cualquier error, o
si recibe `HUP`, `INT` o `TERM` (también con stdout o stderr cortados), restaura
una sola vez el archivo, el `.bak`, la unidad, la habilitación y la tabla que
estaba viva al empezar; si nft ya no acepta esa tabla previa, deja la nueva y
avisa por stderr con la ruta del respaldo `tabla-previa-…`. Con `--dry-run`
muestra el archivo y los comandos sin pedir sudo y sin cambiar nada; ahí una IP
que no sea local es solo un aviso, porque la simulación también se corre en otro
equipo.

Comprobar que quedó cargada:

```sh
systemctl status nucleo-firewall.service
sudo nft list table inet nucleo
```

Después de un reinicio, `systemctl is-active nucleo-firewall.service` debe
seguir en `active` y la tabla tiene que estar de nuevo en el kernel.

Desinstalar:

```sh
sudo systemctl disable --now nucleo-firewall.service
sudo rm -f /etc/systemd/system/nucleo-firewall.service \
  /etc/nucleo/firewall.nft /etc/nucleo/firewall.nft.bak
sudo systemctl daemon-reload
sudo nft delete table inet nucleo
```

No se usa `/etc/nftables.conf` ni se habilita `nftables.service`: ese archivo
empieza con `flush ruleset`, que al arrancar borraría todas las tablas del host,
incluidas las de Docker y Tailscale. La unidad de Core carga solo su archivo y
su tabla, así que puede convivir con esas reglas.

## Migración desde Jarvis Core

Solo cambian nombres de rutas, unidad, tabla y variables de entorno; los archivos
dentro de `data_dir` y el certificado son los mismos. Hazlo con Core detenido.

### Datos y configuración

Rutas nuevas: `/var/lib/nucleo` (Docker), `~/.local/share/nucleo` (local),
`/etc/nucleo` (firewall) y `~/.config/nucleo` (solo ejemplo: la ruta de
`config.toml` se la pasas con `--config` o la montas donde quieras).

1. Detén Core (contenedor o proceso). Si no lo detienes antes de mover, Core
   puede escribir en la carpeta vieja o recrearla, y quedan datos divididos entre
   dos carpetas.
2. Mueve la carpeta completa conservando permisos y dueño:
   `sudo mv /var/lib/jarvis-core /var/lib/nucleo` o
   `mv ~/.local/share/jarvis-core ~/.local/share/nucleo`. Si pierdes
   `devices.json`, las tablets responden 401 y hay que volver a enrolarlas; si
   pierdes `cert.pem` o `key.pem`, cambia el pin y hay que enrolar la app otra
   vez; si pierdes `recordatorios.json`, `encargos.json` o `memoria.json`, se
   pierden esos datos. Haz una copia antes de mover.
3. Actualiza `data_dir` en tu `config.toml` a la ruta nueva (si la clave no
   está, el valor por defecto es `~/.local/share/nucleo`). Si seguiste este
   README, mueve también `~/.config/jarvis-core` a `~/.config/nucleo` y ajusta
   `--config` o el montaje de Docker; omitir este paso no pierde datos, solo
   deja la configuración en la ruta vieja.
4. Comprueba antes de servir con `uv run python -m nucleo --config ... --check`
   o con `docker run ... nucleo --check`, y después arranca. Debe salir el mismo
   `pin=` y `listening=1`, y la tablet debe seguir sin re-enrolar.

Si te saltas el paso 2 y la configuración usa la ruta nueva (o omite
`data_dir`), Core se niega a arrancar mientras exista la carpeta vieja al lado de
la nueva, exista o no la nueva, y dice las dos rutas y cómo resolverlo: no crea
una carpeta vacía en silencio. Si dejas `data_dir` apuntando a la vieja, arranca
con los datos viejos (no migraste, pero no los pierdes). Si mueves sin detener
Core, las escrituras en curso pueden perderse o quedar en la carpeta vieja
recreada.

Con Docker, en los ejemplos de este README la carpeta del host es
`$HOME/jarvis/core-data` y no cambia; solo cambia el punto de montaje dentro del
contenedor, de `/var/lib/jarvis-core` a `/var/lib/nucleo`. Dentro del contenedor
solo se ve lo que se monta: el freno de la carpeta hermana no puede ver la ruta
vieja del host, y si la ruta del host no existe Docker la crea vacía. Antes de
servir con la imagen nueva:

1. Detén el contenedor `jarvis-core` y quítale el reinicio automático (o quítalo
   del todo), porque `jarvis-core` y `nucleo` usarían los mismos datos a la vez:

   ```sh
   docker update --restart=no jarvis-core 2>/dev/null || true
   docker stop jarvis-core 2>/dev/null || true
   docker rm jarvis-core 2>/dev/null || true
   docker ps -a --filter 'name=^/jarvis-core$'
   ```

   El último comando es de solo lectura y no debe mostrar `jarvis-core`; si
   aparece, no sigas hasta detenerlo y quitarlo.

2. Comprueba en el host que los datos son los de siempre antes de montar:

   ```sh
   test -f "$HOME/jarvis/core-data/devices.json" && test -f "$HOME/jarvis/core-data/cert.pem" && echo "datos presentes"
   ```

   Si faltan, no arranques: busca la carpeta vieja o el respaldo; si la ruta no
   existe, Docker crearía una carpeta vacía y Core empezaría en blanco.

3. Actualiza `data_dir` en `config.toml` a `/var/lib/nucleo`, construye o usa la
   imagen `nucleo`, valida con la configuración nueva con
   `docker run --rm ... -v "$HOME/jarvis/core-data:/var/lib/nucleo" nucleo --check`,
   arranca el contenedor con `--name nucleo` y ese mismo montaje, y verifica de
   solo lectura dentro del contenedor:

   ```sh
   docker exec nucleo nucleo --config /run/config/config.toml --check
   docker logs nucleo 2>&1 | grep 'pin='
   docker exec nucleo test -f /var/lib/nucleo/devices.json && \
     docker exec nucleo test -f /var/lib/nucleo/cert.pem && echo "datos presentes"
   ```

   `--check` tiene que decir `configuración válida`; el `pin=` que sale en los
   registros del arranque tiene que ser el mismo de antes, y `devices.json` y
   `cert.pem` tienen que seguir presentes. No uses `--revoke` para comprobar:
   revoca un aparato de verdad.

### Cortafuegos

El instalador nuevo carga primero `inet nucleo` y arranca
`nucleo-firewall.service`, y solo después de verificar la tabla nueva detiene y
quita `jarvis-core-firewall.service` y borra `inet asistente_core`. Así el 8443
nunca queda sin regla y la regla vieja no queda activa. Si falla detener o
deshabilitar la unidad vieja o borrar la tabla vieja, sale con error y no dice
`listo`; vuelve a ejecutar el instalador y termina el retiro. Desde `core/`:

```sh
sudo ./deploy/instalar-firewall.sh \
  --tablet-ip <IP_DE_LA_TABLET> --core-ip <IP_LAN_DE_CORE> --tablet-mac <MAC_DE_LA_TABLET>
```

Comprobar:

```sh
systemctl is-active nucleo-firewall.service
sudo nft list table inet nucleo
test ! -e /etc/systemd/system/jarvis-core-firewall.service
! sudo nft list tables | grep -q 'table inet asistente_core'
```

El archivo `/etc/jarvis-core/firewall.nft` queda como respaldo inerte; cuando ya
no lo necesites, borra `/etc/jarvis-core/firewall.nft` y su `.bak`. Si te
saltas el instalador y borras `inet asistente_core` antes de cargar `inet nucleo`,
el 8443 queda abierto; si cargas la nueva y no retiras la vieja, la regla vieja
sigue activa en paralelo. Las variables de entorno de pruebas y simulación pasan
de `JARVIS_CORE_*` a `NUCLEO_*` (`NUCLEO_NFT`, `NUCLEO_RAIZ`,
`NUCLEO_UID_SIMULADO`); no afectan a una instalación real.

Volver atrás, sin dejar el 8443 abierto: carga primero la tabla vieja desde una
copia del despliegue anterior (`sudo nft -f /etc/jarvis-core/firewall.nft`),
comprueba que `sudo nft list table inet asistente_core` responde, y recién entonces
retira la nueva:

```sh
sudo systemctl disable --now nucleo-firewall.service
sudo nft delete table inet nucleo
sudo rm -f /etc/systemd/system/nucleo-firewall.service
sudo systemctl daemon-reload
```

Instala de nuevo la unidad vieja (o ejecuta el `instalar-firewall.sh` de un
commit anterior). Si borras `inet nucleo` antes de cargar la vieja, dejas el 8443
sin regla; si solo cargas la vieja sin quitar la nueva, quedan dos tablas
activas. Para Docker, primero detén y retira `nucleo` y quítale el reinicio
automático: si lo dejas con su política `unless-stopped`, puede volver a
arrancar y competir por el puerto 8443 y la carpeta de datos con el contenedor
viejo:

```sh
docker update --restart=no nucleo 2>/dev/null || true
docker stop nucleo 2>/dev/null || true
docker rm nucleo 2>/dev/null || true
docker ps -a --filter 'name=^/nucleo$'
```

El último comando es de solo lectura y no debe mostrar `nucleo`; si aparece, no
sigas hasta detenerlo y quitarlo.

Deja los datos y `data_dir` como estaban: vuelve a poner `data_dir` en
`/var/lib/jarvis-core` en `config.toml` y monta `$HOME/jarvis/core-data` otra vez
en `/var/lib/jarvis-core` (si moviste la carpeta del host, muévela de vuelta con
todo detenido); recién entonces arranca la imagen y el contenedor `jarvis-core`
con la configuración y la carpeta viejas. Volver atrás no borra los datos nuevos:
en Docker la carpeta del host `$HOME/jarvis/core-data` es la misma y solo cambia
el punto de montaje, así que los aparatos enrolados, el gasto y lo demás escrito
después de migrar siguen ahí; en la instalación local, si moviste la carpeta,
moverla de vuelta también los conserva, porque ningún archivo guarda la ruta
vieja. Solo pierdes lo escrito desde la migración si vuelves a una copia o
respaldo anterior a ella en lugar de la carpeta actual. El pin se conserva si no
se pierden `cert.pem` ni `key.pem`.

Al arrancar, stdout imprime `pin=`, `url=`, `port=` y `listening=1`. Ese pin es el que
se ancla en la tablet. Un enrolamiento nuevo no cambia el pin; el certificado se reutiliza
desde `data_dir`.

Si en `data_dir` queda `key.pem` sin `cert.pem`, el arranque emite un certificado nuevo
con la misma clave y el pin no cambia. Si queda `cert.pem` sin `key.pem`, Core no arranca
ni escribe: restaura `key.pem` de un respaldo, o borra `cert.pem` para generar un par
nuevo y enrolar la app otra vez. Una `key.pem` cifrada se rechaza sin pedir contraseña.
`--check` da el mismo veredicto.
