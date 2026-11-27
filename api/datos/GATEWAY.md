# `api/datos/GATEWAY.md` · decisión: ¿un gateway de IA con failover de proveedor?

Registro de decisión (*ADR*) sobre una pregunta concreta: **¿este proyecto debe
construir un gateway de IA —un intermediario que cambie de proveedor cuando uno
falla— o eso se queda en el terreno conceptual?**

La norma es `AGENT.md` (§6.2 puntos 1–4, §8 y §9); este documento no la
sustituye, no crea requisitos nuevos y **no cambia código, configuración,
variables de entorno, pruebas ni contratos**. Si hay divergencia, gana
`AGENT.md`.

**Estado: decisión registrada, sin implementación.** El resultado es un diseño
con su presupuesto, su compuerta de calidad y sus límites; qué se construiría
—si alguna vez se construye— está en §8, y lo que el humano todavía debe
decidir está en §10. Nada de lo que sigue describe código existente salvo que
cite `path:line`.

Lectura previa recomendada: `CLASIFICADOR.md` (procedimiento del operador,
contrapartida de privacidad e interruptor), `EVALUACION.md` (el arnés que mide
calidad) y `ORQUESTACION.md` §4 (la única llamada externa del sistema).

**Qué no decide este documento**: no elige proveedor, no fija precios, SLA,
latencias ni umbrales de calidad; no autoriza encender el clasificador; no
propone una ruta, un campo ni un código de error nuevos.

## 1. Contexto: qué se pregunta y qué hay ya

«Gateway de IA» describe, en la práctica, **poner algo entre el servicio y los
proveedores de modelos**: una pieza que recibe la petición del servicio, elige a
quién se la manda y devuelve una respuesta con la misma forma. El caso que
motiva la pregunta es el más estrecho de todos: *si el proveedor A falla, usar
B.*

Este repositorio **ya tiene la mitad barata de esa pieza** y no tiene la otra
mitad. Lo que tiene no es un gateway: es **un adaptador único con un contrato
estrecho**.

### 1.1 Lo que ya existe

| Pieza | Dónde | Qué es |
|---|---|---|
| Un solo adaptador al proveedor | `api/app/servicios/clasificador.py` | El **único** módulo que abre un socket a un tercero; importa solo biblioteca estándar y servicios puros, ningún almacén (`api/app/servicios/clasificador.py:94-113`) |
| Un contrato estrecho de una sola pregunta | `api/app/servicios/clasificador.py:3-10`, `:182-189` | El proveedor **elige una clave** de un catálogo cerrado (`DOC-00N`, `ESTADO`, `FUERA`); nunca redacta el cuerpo (`api/app/servicios/clasificador.py:455-479`) |
| Formato de cable compatible con OpenAI | `api/app/servicios/clasificador.py:135`, `:406-426`, `:487-518` | `POST` a la URL base + `/chat/completions` con `model`, `thinking: disabled`, `max_tokens` 48, `temperature` 0, `response_format: json_object` y `Authorization: Bearer` |
| Un interruptor con *kill switch* | `api/app/servicios/clasificador.py:116`, `:351-375` | Configuración leída del entorno **en cada consulta**; apagado por defecto y con falla cerrada |
| Una degradación explícita | `api/app/servicios/clasificador.py:549-589` | Cualquier fallo devuelve respaldo local; `clasificar` **nunca levanta** (`:541`) |
| Enmascarado de PII en el borde de salida | `api/app/servicios/clasificador.py:169-179`, `:395-397` | Códigos `BAG-`/`ALT-`/`VUE-`/`CON-`, correos y teléfonos se sustituyen antes de enviar; recorte a 350 caracteres (`:146`) |
| Un punto de llamada único | `api/app/routers/copiloto.py:262`, `api/app/servicios/orquestador.py:340-341` | La consulta del Copiloto encarga la clasificación al orquestador, y el orquestador llama al clasificador una sola vez |

### 1.2 Lo que no existe

| Trabajo de gateway | Estado hoy |
|---|---|
| Un segundo proveedor | No existe. El despliegue apunta **una** URL base y **un** modelo: `OPENCODE_GO_BASE_URL` y `OPENCODE_GO_MODEL` son valores únicos (`api/app/servicios/clasificador.py:120-122`, `api/datos/DESPLIEGUE.md:54-55`) y su ausencia cae a un único proveedor documentado (`api/app/servicios/clasificador.py:129-133`) |
| Reintento, *backoff* o cortacircuito | No existe: **un** intento por consulta y de ahí al respaldo (`api/app/servicios/clasificador.py:566-572`). Las cuotas de `api/app/seguridad/limites*.py` son del API hacia sus clientes, no del API hacia el proveedor |
| Normalización de varias interfaces | No existe: el mismo payload se reutiliza para cualquier proveedor «compatible con OpenAI» (`api/app/servicios/clasificador.py:406-426`); un proveedor que no acepte esa forma no está contemplado |
| Enrutamiento por coste, latencia o calidad | No existe |
| Observabilidad y coste por proveedor | No existe: de todo el resultado solo se publica una etiqueta de tres valores (`api/app/servicios/copiloto.py:120-127`, `api/app/contrato/copiloto.py:130`) |
| Gobernanza por proveedor (secreto y cuota propios) | No existe: **una** clave (`api/app/servicios/clasificador.py:118`) y **un** interruptor |

### 1.3 El hecho que ordena toda la decisión

El clasificador externo **no produce la respuesta**: produce una etiqueta. La
intención y los segmentos de `datos` salen de las guardas de canal, de la
recuperación TF-IDF y del estado del equipaje
(`api/app/servicios/copiloto_estado.py:393-464`), y el orquestador usa del
resultado **solo** `resultado.modo`
(`api/app/servicios/orquestador.py:340-352`). La clave que eligió el proveedor
se descarta.

Consecuencia: si el proveedor se cae, **la respuesta del pasajero no cambia**;
cambia la etiqueta `datos.modo` de `CLASIFICADOR_EXTERNO` a
`RESPALDO_ESTRUCTURADO` (`api/app/servicios/copiloto.py:635-637`). Un gateway
que reconecte a otro proveedor compra, hoy, **disponibilidad de una etiqueta**.
Eso no la vuelve inútil —la etiqueta es contrato publicado y es la traza de que
un tercero participó— pero cambia por completo el tamaño del problema.

## 2. Los cinco trabajos que la palabra «gateway» agrupa

«Si el proveedor A falla, usa B» es **el primero** de cinco trabajos. Un
gateway real los hace todos, y cada uno tiene su coste propio.

| # | Trabajo | Qué resuelve | Coste real en este repositorio |
|---|---|---|---|
| 1 | **Failover y salud** | Que una consulta no dependa de un proveedor concreto | Formato de configuración con una lista ordenada (hoy los valores son únicos: `api/datos/DESPLIEGUE.md:52-56`), política por clase de error (§3), presupuesto total (§4), pruebas por clase |
| 2 | **Normalización de interfaz** | Que dos proveedores acepten el mismo payload y devuelvan la misma forma | Hoy se asume el cable de OpenAI (`api/app/servicios/clasificador.py:406-426`). Un proveedor que ignore `response_format`, `thinking` o el tope de 48 tokens exige un adaptador por proveedor y una prueba por adaptador |
| 3 | **Enrutamiento** | Elegir proveedor por coste, latencia o calidad | Exige una señal de calidad que **no existe** (§5) y precios, latencias y cuotas que **no están en el repositorio** |
| 4 | **Observabilidad y coste** | Saber quién contestó, cuánto tardó, por qué, y cuánto costó | Hoy no se persiste nada de eso (§6): una etiqueta de tres valores y una línea de traza sin latencia ni proveedor (`api/app/servicios/orquestador.py:169-175`) |
| 5 | **Gobernanza** | Secretos, cuotas y PII por proveedor | Un secreto por proveedor (`api/datos/DESPLIEGUE.md:53`, `AGENT.md:1128`), una cuota por proveedor, y **una revisión de política de datos por proveedor**: cada proveedor nuevo es otro tercero que recibe texto enmascarado de un pasajero (`api/datos/CLASIFICADOR.md:107`, `api/app/servicios/clasificador.py:395-397`) |

Dos consecuencias que conviene tener presentes:

- Los trabajos 1–2 son **código**; el 4 es **almacén**; el 5 es **política de
  datos**, y ningún diseño de software lo resuelve. Encender un segundo
  proveedor sin la revisión del 5 es una decisión de cumplimiento, no de
  ingeniería.
- El trabajo 5 es el único cuyo coste **no baja** por tener más proveedores: el
  enmascarado actual (`api/app/servicios/clasificador.py:169-179`) se reutiliza,
  pero la contrapartida de privacidad no se hereda entre terceros
  (`api/datos/CLASIFICADOR.md:107-136`).

## 3. Qué cuenta como fallo

Esta tabla es el contenido central del registro: no es una lista genérica de
códigos HTTP, es el **mapa de la taxonomía de errores que el clasificador ya
tiene** (`api/app/servicios/clasificador.py:191-207`) contra la política que un
failover necesitaría. La columna «Hoy» es comportamiento verificado; la columna
«Política» es la recomendación, no código existente.

| # | Situación real | `motivo` | Hoy | Política recomendada | Por qué |
|---|---|---|---|---|---|
| 1 | Interruptor apagado o sin clave | `sin_configuracion` (`:201`, `:366-367`, `:555-557`) | `ESTRUCTURADO`, sin petición | **No reintentar, no failover** | No es un fallo: es la configuración por defecto y el *kill switch* del operador (`api/datos/CLASIFICADOR.md:98`). Fallar aquí «abriría» el proveedor que alguien apagó a propósito |
| 2 | URL base inválida | `configuracion_invalida` (`:202`, `:325-348`, `:549-553`) | `ESTRUCTURADO`, sin petición | **No reintentar, no failover**; avisar del despliegue | Es una errata de despliegue, no del proveedor. Falla cerrada y no emite petición; un segundo proveedor no arregla una URL mal escrita y reintentar escondería la errata |
| 3 | Una guarda de canal rechazó la pregunta | (no hay petición) | `ESTRUCTURADO` | **Ninguna** | La negativa es la respuesta correcta; no hay nada que clasificar. La llamada ocurre después de las guardas y nunca con el almacén abierto (`api/app/routers/copiloto.py:66-74`, `api/app/servicios/orquestador.py:24`) |
| 4 | *Timeout* (> 15 s) | `timeout` (`:206`, `:569-570`) | `RESPALDO_ESTRUCTURADO` | **Failover al siguiente** | La operación es de solo lectura y no escribe nada (`api/app/servicios/clasificador.py:94-113`: no importa almacén; `api/app/routers/copiloto.py:72`: la llamada ocurre antes de abrir la transacción), así que repetirla en otro proveedor no duplica efectos. Un *timeout* no dice si el proveedor contestó: el presupuesto total (§4) acota el daño |
| 5 | Fallo de transporte (DNS, TLS, conexión, excepción) | `transporte` (`:207`, `:571-572`) | `RESPALDO_ESTRUCTURADO` | **Failover** | La petición no produjo respuesta. Otro proveedor es otra ruta de red: aquí el failover vale más que en cualquier otra fila |
| 6 | `5xx` | `respuesta_no_2xx` (`:203`, `:574-576`) | `RESPALDO_ESTRUCTURADO` | **Failover, una vez por proveedor** | Un 5xx es del proveedor, no del payload: es exactamente el caso que «si A falla, usa B» tiene en mente |
| 7 | `429` | `respuesta_no_2xx` (`:203`) | `RESPALDO_ESTRUCTURADO` | **Failover, dentro del mismo presupuesto** | Cuota o límite de tasa del proveedor: la petición es válida y volverá a fallar contra el mismo; otro con su propia cuota sí puede contestar. Un `429` también es información de **coste** (trabajo 4, §2), no solo de disponibilidad |
| 8 | `4xx` distinto de `429` (`400`, `401`, `403`, `404`) | `respuesta_no_2xx` (`:203`) | `RESPALDO_ESTRUCTURADO` | **No reintentar y no hacer failover**: alertar | Es un defecto **local**: un payload que el proveedor no acepta, una clave revocada, un modelo retirado o una URL equivocada. El payload se compone una sola vez con un solo modelo (`:406-426`, `:369-371`). Reintentar en otro proveedor lo esconde y el operador nunca se entera |
| 9 | `200` con un cuerpo que no es un chat completion | `respuesta_invalida` (`:204`, `:578-583`) | `RESPALDO_ESTRUCTURADO` | **Failover, y contarlo** | El cuerpo no es del contrato: fallo del proveedor o de un intermediario que devuelve su propia página con estado 200. El payload ya funcionó antes contra el mismo contrato |
| 10 | `200` con texto libre (redactó en vez de clasificar) | `texto_libre` (`:205`, `:468-474`) | `RESPALDO_ESTRUCTURADO` | **No reintentar contra el mismo proveedor; failover permitido** | Con `temperature` 0 (`:141`, `:420`) la misma petición reproduce la misma redacción: reintentar no aporta evidencia nueva, solo latencia |
| 11 | `200` con JSON fuera del catálogo | `respuesta_invalida` (`:204`, `:478`) | `RESPALDO_ESTRUCTURADO` | **Igual que 10** | El proveedor no respetó el catálogo cerrado (`:455-479`): es un incumplimiento de contrato, no un problema de red |
| 12 | `200` con clave **del catálogo** pero semánticamente equivocada | — (invisible) | `CLASIFICADOR_EXTERNO` (`:587-589`) | **Ninguna política de gateway puede verlo** | El gateway ve «respuesta válida». La verdad solo la da el conjunto de evaluación (§5) |

Tres lecturas de la tabla:

- **La política exige partir un motivo, no un proveedor.** Hoy `respuesta_no_2xx`
  agrupa `401`, `429` y `503` en una sola rama (`api/app/servicios/clasificador.py:574-576`).
  Sin dividirla en al menos `respuesta_4xx`, `respuesta_429` y `respuesta_5xx`,
  las filas 6, 7 y 8 son indistinguibles y el failover no se puede implementar
  sin adivinar. Esa división es un cambio de taxonomía, con sus pruebas.
- **Las filas 1, 2 y 8 son las que más importan** y son justo las que un
  failover ingenuo esconde: reintentar un error local convierte una errata en
  una caída intermitente que nadie puede diagnosticar.
- **La fila 12 es la que ningún gateway resuelve**, y es la única que afecta a
  la calidad. Está desarrollada en §5.

## 4. Presupuesto de tiempo: el failover multiplica la espera

Un failover **suma latencias por construcción**: no puede hacer más rápida una
espera, solo acotarla. En este código, la espera por intento es un valor con
nombre propio, `TIMEOUT_POR_DEFECTO = 15.0` segundos
(`api/app/servicios/clasificador.py:127`), aplicado al socket real
(`:509`) y reiniciado a 15 si la variable trae algo inutilizable
(`:300-308`, `api/datos/DESPLIEGUE.md:56`).

Con **un intento por proveedor** (§8), el peor caso antes de que el operador vea
algo es:

| Proveedores en la cadena | Espera máxima al proveedor |
|---|---|
| 1 (lo de hoy) | 15 s |
| 2 | 30 s |
| 3 | 45 s |

Esa espera **se suma a todo lo demás**, no lo sustituye: la llamada al proveedor
ocurre antes de abrir la transacción (`api/app/routers/copiloto.py:72`), y el
tope de 5 s que existe en el almacén es **por sentencia**
(`api/app/db/pool.py:61`, `api/datos/DESPLIEGUE.md:60`), no un presupuesto de la
petición. Hoy **no existe** ningún tope del total: lo único que acota la espera
es el *timeout* por intento (`api/app/servicios/clasificador.py:127`,
`:300-308`); el arranque no declara un tope de tiempo total
(`api/datos/DESPLIEGUE.md:149`).

Por eso, si alguna vez hay cadena, hay dos piezas que **no son adornos**:

1. **Presupuesto total de la cadena.** Un tope en segundos para la suma: cuando
   se agota, no se inicia otro intento y se responde con el respaldo local. El
   valor del tope no está en el repositorio y es una decisión humana (§10);
   sin él, el peor caso crece linealmente con el número de proveedores que
   alguien añada mañana.
2. **Cortacircuito.** Sin él, cada consulta paga el presupuesto completo contra
   un proveedor que ya se sabe caído —incluido el caso normal de que el
   proveedor muerto sea el primero de la cadena—. Con él, tras un número de
   fallos consecutivos ese proveedor se salta durante una ventana, y la consulta
   vuelve a costar lo que cuesta el proveedor que sí responde.

Y una observación incómoda que conviene dejar escrita: **mantener la espera
actual con dos proveedores obliga a bajar el *timeout* por intento**. Dos
intentos de 15 s no dan 15 s. Bajarlo aumenta la probabilidad de que **todos**
los proveedores agoten su turno en una consulta legítimamente lenta. El
*trade-off* entre espera del operador y probabilidad de falso *timeout* es una
decisión de producto, no un detalle de implementación.

## 5. Compuerta de calidad por proveedor

**Un segundo proveedor no queda aprobado por existir.** El contrato del
clasificador valida dos cosas: que la respuesta sea un chat completion y que la
clave esté en el catálogo cerrado (`api/app/servicios/clasificador.py:455-479`).
Nada más. Una respuesta **válida por esquema y semánticamente equivocada** pasa
las dos validaciones y publica `CLASIFICADOR_EXTERNO` (`:587-589`).

Un gateway **no puede** ver esa diferencia: normaliza estados y formas, no
significados. Por eso, sin una compuerta por proveedor, el failover cambiaría el
instrumento de clasificación **en silencio**: la misma consulta, dos proveedores
distintos, y ningún registro que permita decir cuándo empezó a responder el otro
(§6).

Además, en el cableado actual la equivocación semántica es **invisible por
completo**: la clave elegida se descarta (§1.3) y lo único observable es la
etiqueta `modo` (`api/app/servicios/copiloto.py:120-127`,
`api/app/contrato/copiloto.py:130`, `api/app/servicios/copiloto_estado.py:441-464`).
Es decir: hoy no hay ni siquiera una superficie donde una clave equivocada se
note.

### 5.1 Lo que el arnés ya mide, y lo que no

`api/evaluacion/evaluar.py` es declarativo y tiene dos capas
(`api/datos/EVALUACION.md:20`). Lo que importa aquí:

- La capa `pura` corre **servicios puros** y declara «sin base de datos, sin red
  y sin dependencias del servicio» (`api/datos/EVALUACION.md:20`), y **ninguna
  capa declara ni observa** el resultado del clasificador: la compuerta no lo
  ejercita.
- Los dos conjuntos tienen exactamente 22 columnas (`api/datos/EVALUACION.md:68`)
  y **ninguna** declara ni observa `datos.modo` ni el proveedor. La columna más
  cercana, `esperado_intencion` (`api/datos/EVALUACION.md:85`), mira la
  intención **final** de la respuesta, que no la decide el proveedor (§1.3).
- Las métricas de calidad son de citas y de aclaración, con umbrales declarados
  (`api/datos/EVALUACION.md:212-214`): no hay ninguna métrica de clasificación.

### 5.2 Lo que haría falta para aprobar un proveedor

1. **Un observable de la clave elegida por proveedor.** Hoy no existe: el
   orquestador solo usa `resultado.modo`
   (`api/app/servicios/orquestador.py:340-352`) y el resultado lleva la clave en
   un campo que no se publica (`api/app/servicios/clasificador.py:270-276`).
   Sin esto, ninguna métrica de clasificación es calculable.
2. **Una columna nueva en los conjuntos** (un esquema de 23 columnas) para
   declarar el modo o el proveedor esperado en cada caso; hoy el esquema es de
   22 (`api/datos/EVALUACION.md:68`) y una fila fuera de esquema es un problema
   de entorno, no un «caso omitido» (`exit 2`, `api/datos/EVALUACION.md:60`).
3. **Una métrica de clasificación** —aciertos de la clave elegida contra la
   clave esperada— con su propio umbral. Las métricas de hoy miden citas y
   aclaración, no clasificación (`api/datos/EVALUACION.md:212-214`), y **este
   documento no fija ese umbral**: es una decisión humana (§10).
4. **Una pasada por proveedor con sus credenciales**, con el mismo instrumento y
   el mismo marcador (`api/datos/EVALUACION.md:161-190`), para poder comparar dos
   proveedores sin cambiar de regla a mitad de la comparación.
5. **La regla de promoción**: qué se exige para que el proveedor B entre en la
   cadena, y qué lo saca. Sin esa regla escrita, «B está aprobado» significa
   «alguien puso su clave».

## 6. Procedencia: quién contestó, cuánto tardó y por qué

Un fallback silencioso es indistinguible de un fallback que nunca ocurrió. Lo
que un gateway debe dejar registrado por decisión es mínimo y concreto: **qué
proveedor contestó, cuántos milisegundos tardó y con qué motivo** (éxito,
*timeout*, transporte, 5xx, 429, 4xx, respuesta inválida).

### 6.1 Qué hay hoy, sin exagerar

| Dato | ¿Se guarda? | Evidencia |
|---|---|---|
| `datos.modo` (tres valores) | Sí: viaja en la respuesta y queda dentro de la instantánea de idempotencia | `api/app/contrato/copiloto.py:130`; `api/migraciones/006_consultas.sql:224`; `api/app/db/copiloto.py:553` |
| Proveedor, modelo, URL | **No** | `public.consulta` tiene ocho columnas y ninguna es de procedencia del clasificador (`api/migraciones/006_consultas.sql:168-176`) |
| Latencia | **No** | No hay campo, columna ni línea de traza con tiempo por intento |
| `motivo` del fallo | **No se publica ni se registra**: es diagnóstico local | `api/app/servicios/clasificador.py:200-207`, `:76-80` |
| Resultado del paso de clasificación | Sí, como línea de traza: nombre, resultado (`ejecutado`/`respaldo`/`omitido`) y motivo corto, con `traza_id`, en `INFO`/`DEBUG` según el entorno | `api/app/servicios/orquestador.py:103`, `:136-141`, `:169-175`; `api/app/routers/copiloto.py:57-59` |

Lo que la traza **sí** dice: que el paso de clasificación se ejecutó, cayó a
respaldo o se omitió, y un motivo corto. Lo que **no** dice: qué proveedor, qué
modelo, cuánto tardó ni qué clave eligió. Y la traza **nunca viaja en el
cuerpo** de la respuesta (`api/app/routers/copiloto.py:57-59`).

Dos restricciones que un diseño de procedencia debe respetar:

- **`modo` no es el lugar.** Su catálogo es cerrado de tres valores
  (`api/app/servicios/copiloto.py:120-127`) y un valor fuera de él levanta
  `ErrorModo` (`api/app/servicios/copiloto_estado.py:413-414`). Añadir
  `CLASIFICADOR_EXTERNO_B` rompería el contrato publicado; la procedencia
  necesita **su** canal, no un valor nuevo.
- **No puede llevar contenido del pasajero.** El `motivo` ya se define como
  diagnóstico sin contenido recibido (`api/app/servicios/clasificador.py:76-80`),
  y la pregunta cruda nunca se publica ni se almacena
  (`api/app/routers/copiloto.py:45-46`).

### 6.2 Por qué aquí es evidencia del panel del modelo, no telemetría de operación

En este repositorio, «evidencia» tiene un significado concreto y medido:
`api/app/servicios/panel.py` agrega decisiones humanas
(`resumen_decisiones`, `api/app/servicios/panel.py:233`) y vigila el modelo
contra el desenlace observado (`vigilancia_modelo`,
`api/app/servicios/panel.py:388`), y cada una de esas funciones declara **qué
prueba y qué no** (`api/app/servicios/panel.py:32`, `:66`). La auditoría del
modelo lleva la etiqueta de procedencia en un campo propio
(`modelo = "SVM-RBF-C0.1"`, `api/app/db/modelo.py:75`) porque sin ella una
métrica no se puede atribuir.

Aplicado al clasificador:

- **Con** un registro por decisión se puede responder «¿B se comporta como A en
  este conjunto de consultas?» y «¿desde cuándo la etiqueta la produce un
  tercero distinto?». Eso es exactamente la pregunta del panel: comparar la
  marca con el desenlace, por lote y con un instrumento estable.
- **Sin** ese registro, la respuesta del panel cambia de instrumento a mitad de
  serie y **nada lo delata**: `modo` no distingue A de B y la latencia no se
  guarda.

Y una razón práctica: el cortacircuito de §4 necesita valores (`k` fallos
consecutivos, `T` segundos de ventana) que **solo** se pueden fijar con datos
observados de esta procedencia. Por eso su decisión se aplaza (§8) y no se
inventa aquí.

## 7. Failover es disponibilidad, no resiliencia

La tentación es llamar «resiliencia» a tener dos proveedores. No lo es: dos
proveedores son **una dependencia con dos puertas**, y las dos puertas están
fuera del despliegue. El respaldo real de «no hay clasificador» ya existe y es
**determinista**: guardas de canal, recuperación TF-IDF con umbral y margen, y
el estado confirmado del equipaje (`api/app/servicios/copiloto_estado.py:393-464`;
parámetros en `AGENT.md:642-656`). Ese peldaño no depende de ningún tercero.

### 7.1 La escalera de degradación

| Peldaño | Qué es | Dónde vive | ¿Depende de un tercero? | ¿Existe hoy? |
|---|---|---|---|---|
| 0 | Guarda determinista y recuperación local (TF-IDF, umbral 0.24 y margen 0.06) | Capa pura, `api/app/servicios/copiloto_estado.py:393-464`, `AGENT.md:652` | No | Sí |
| 1 | Proveedor A | `api/app/servicios/clasificador.py:532-589` (`deepseek-flash` por defecto, `:129-133`) | Sí | Sí, opcional |
| 2 | Proveedor B | No existe | Sí | No |
| 3 | Decide el operador | `ATENCION_HUMANA` con `requiere_humano: true` (`api/app/servicios/copiloto.py:33`; guardas de `AGENT.md:674`) | No | Sí |

Dónde pertenece cada peldaño:

- **0 y 3 son código y personas, no infraestructura.** El peldaño 0 vive en la
  capa pura y no puede depender de configuración; el 3 es una derivación de
  canal, no un *fallback* técnico.
- **1 y 2 son configuración.** Su diferencia debería ser **una lista ordenada**
  en el entorno, no código nuevo: si la cadena se puede expresar como
  configuración, el «gateway» se reduce a un bucle acotado dentro del módulo
  que ya existe.
- **Sin el peldaño 0, la cadena no es una escalera**: sería proveedor A →
  proveedor B → nada. Y como el peldaño 0 ya existe y ya es la respuesta del
  pasajero (§1.3), el failover no añade un peldaño a la escalera: añade una
  puerta más al mismo peldaño.

## 8. Opciones consideradas y decisión

### 8.1 Opciones, con su coste honesto

| Opción | Qué es | Coste | Riesgo | Veredicto |
|---|---|---|---|---|
| **A. Conceptual (hoy)** | Nada nuevo: un proveedor, respaldo local, etiqueta honesta | Cero | Una caída del proveedor degrada la **etiqueta**, no la respuesta (`api/app/servicios/clasificador.py:549-589`) | Válida mientras la etiqueta no cambie la respuesta |
| **B. Gateway completo** | Los cinco trabajos de §2, con servicio, enrutamiento, métricas y consola | Alto: un componente nuevo, secretos y política de datos por proveedor, métricas, interfaz de administración | Se construye infraestructura para **una** llamada de 48 tokens por consulta (`:139`), de solo lectura | Rechazada por proporción |
| **C. Cadena ordenada + procedencia** | La rebanada mínima de §8.2 | Medio: formato de configuración, división de la taxonomía (§3), presupuesto, registro por decisión, compuerta de calidad por proveedor | Cambia un contrato de configuración que consumen los despliegues y añade un tercero | **Recomendada, si alguna vez se construye** |
| **D. Reintento contra el mismo proveedor** | Repetir la petición a A | Bajo | Con `temperature` 0 (`:141`, `:420`) repite la misma respuesta; duplica la espera sin información nueva | Rechazada |
| **E. Dos proveedores sin escalera ni presupuesto** | B y A sin peldaño 0 ni tope | Bajo en código, alto en operación | Dos dependencias, peor espera, y una caída se convierte en 15 s × N sin techo (§4) | Rechazada |

### 8.2 Decisión

1. **Se registra el diseño y no se implementa ahora.** La pregunta que un
   gateway responde —«que el clasificador no desaparezca»— no está abierta en
   este sistema: el clasificador no produce la respuesta, produce una etiqueta
   (§1.3). Construir failover para una etiqueta es legítimo, pero no urgente, y
   hoy no hay evidencia de que la etiqueta se haya degradado nunca: **no se
   afirma ninguna cifra de disponibilidad porque no existe en el repositorio**
   (§10).
2. **Si alguna vez se construye una rebanada, es esta y nada más**:

   - **cadena ordenada desde configuración** (una lista de proveedores, no una
     cadena de código);
   - **un intento por proveedor**, en orden, sin reintento interno;
   - **failover solo en transporte, *timeout*, `5xx` y `429`** (§3, filas 4–7);
     en `4xx` distinto de `429` y en configuración inválida **no** se hace
     failover: se alerta (§3, filas 2 y 8);
   - **presupuesto total acotado** para la cadena (§4), con el valor que fije
     el humano;
   - **procedencia registrada por decisión**: proveedor, latencia y motivo (§6),
     sin contenido del pasajero;
   - **compuerta de calidad por proveedor** antes de conectarlo (§5): un
     proveedor que no pase el arnés no entra en la cadena.
3. **Se aplazan explícitamente, cada uno a su propio registro de decisión**, con
   su razón:

   | Aplazado | Razón |
   |---|---|
   | **Cortacircuito** | Sus valores (`k` fallos, `T` ventana) necesitan datos de procedencia que hoy no existen (§6.2); el presupuesto total ya acota el daño mientras tanto (§4) |
   | **Métricas por proveedor** | Requieren primero el registro por decisión (§6); sin él, cualquier métrica se calcula sobre `modo`, que no distingue proveedores (`api/app/servicios/copiloto.py:120-127`) |
   | **Enrutamiento por coste** | Requiere precios y cuotas que el repositorio no tiene, y un volumen que una llamada de 48 tokens por consulta no justifica (§2, trabajo 3) |
   | **Consola de administración** | El operador ya tiene un interruptor tri-estado y una clave (`api/datos/CLASIFICADOR.md:48-77`); una consola solo tiene sentido cuando haya más de una cosa que administrar |
4. **La forma del contrato no cambia.** No hay un cuarto valor de `modo`, no
   hay campo nuevo en el sobre y no hay ruta nueva: el contrato del clasificador
   sigue siendo **una respuesta tri-estado** y eso es lo que mantiene acotado
   cualquier cambio futuro (§9).

## 9. Consecuencias, y qué cambiaría si se implementara

**No es un cambio de bajo riesgo.** Concretamente:

1. **Cambia el formato de configuración, que es un contrato que ya consumen los
   despliegues.** Hoy son cuatro variables con valor único
   (`api/datos/DESPLIEGUE.md:52-56`, `api/app/servicios/clasificador.py:116-124`):
   un operador publica una URL base, un modelo y una clave. Una cadena ordenada
   exige una lista, y una lista no cabe en una variable de valor único. Hay dos
   formas de hacerlo y ninguna es gratis: reemplazar el formato (ruptura para
   todo despliegue existente) o añadir una variable nueva con la cadena y dejar
   las actuales como cadena de un elemento (compatible, pero con dos fuentes de
   verdad que hay que ordenar). Cuál de las dos, lo decide el humano (§10).
2. **Añade una dependencia de tercero por proveedor**, y con ella una revisión
   de política de datos por proveedor: el enmascarado se reutiliza
   (`api/app/servicios/clasificador.py:169-179`, `:395-397`), pero el texto
   enmascarado de un pasajero **sale del despliegue** y cada tercero lo procesa
   bajo su propia política (`api/datos/CLASIFICADOR.md:107-136`). Un secreto
   nuevo por proveedor (`AGENT.md:1128`, `api/datos/DESPLIEGUE.md:53`).
3. **Parte la taxonomía de errores.** `respuesta_no_2xx` deja de ser un motivo y
   pasa a ser al menos tres (`api/app/servicios/clasificador.py:203`, `:574-576`),
   con prueba por clase; el transporte es un parámetro inyectable y ya permite
   simular cualquier estado (`:559-572`), así que la prueba es barata; lo que no
   es barato es que el catálogo de motivos hoy forma parte del diagnóstico del
   operador (`api/datos/CLASIFICADOR.md:186-213`).
4. **Añade un registro por decisión**, que es almacén: una tabla nueva o un
   destino de traza con estructura, más su lectura. Hoy la procedencia no existe
   (§6.1), así que esto no es «exponer lo que ya está»: es persistir algo nuevo.
5. **Exige una compuerta de calidad que el arnés no puede ejecutar todavía**
   (§5.2): sin la columna y la métrica nuevas, aprobar un proveedor B sería una
   afirmación sin instrumento.

**Y qué se mantiene acotado**, que es la otra mitad del registro:

- El contrato del clasificador **sigue siendo una sola respuesta tri-estado**
  (`ESTRUCTURADO`, `RESPALDO_ESTRUCTURADO`, `CLASIFICADOR_EXTERNO`:
  `api/app/servicios/copiloto.py:120-127`, `api/app/contrato/copiloto.py:130`).
  Un gateway puede cambiar **quién** contesta; no cambia **qué forma** tiene la
  respuesta.
- `clasificar` no levanta nunca (`api/app/servicios/clasificador.py:532-556`):
  un fallo del proveedor no se convierte en un `500` ni en una excepción hacia
  el cliente. Cualquier cadena futura debe conservar esa propiedad.
- La petición es de solo lectura y ocurre **antes** de la transacción
  (`api/app/routers/copiloto.py:72`, `api/app/servicios/orquestador.py:24`), así
  que reintentar no duplica escrituras: eso es lo que hace el failover
  *seguro*, y no una casualidad.
- El sobre de respuesta de `AGENT.md` §4.1 y los campos de §5.2 no cambian; la traza no viaja en el
  cuerpo (`api/app/routers/copiloto.py:57-59`).

## 10. Preguntas abiertas (las decide el humano)

Ninguna de estas tiene respuesta en el repositorio y este documento **no la
inventa**:

1. **¿Vale la pena comprar disponibilidad de una etiqueta?** Si la clave del
   proveedor nunca cambia la respuesta (§1.3), ¿el failover se justifica por el
   contrato publicado, o basta con que `RESPALDO_ESTRUCTURADO` sea honesto?
2. **¿Cuál es el presupuesto total aceptable** para una consulta del Copiloto, y
   cuánto de ese presupuesto puede gastar el proveedor antes de que el operador
   (o el pasajero) espere demasiado? No hay cifra en el repositorio (§4).
3. **¿Qué segundo proveedor**, y su política de datos admite recibir texto
   enmascarado de pasajeros? La contrapartida no se hereda entre terceros
   (`api/datos/CLASIFICADOR.md:107-136`).
4. **¿Cómo se versiona la configuración**: reemplazar el formato actual o añadir
   una variable de cadena compatible (§9)?
5. **¿Qué umbral de calidad debe pasar el proveedor B** y con qué métrica de
   clasificación (§5.2)? Hoy el arnés no tiene ninguna (`api/datos/EVALUACION.md:212-214`).
6. **¿Dónde vive la procedencia**: tabla nueva de solo anexado, o una línea de
   traza estructurada? La traza actual no está pensada como registro
   (`api/app/servicios/orquestador.py:169-175`).
7. **¿Quién apaga un proveedor** en producción y con qué evidencia? Hoy el único
   mecanismo es el interruptor tri-estado (`api/datos/CLASIFICADOR.md:65-77`).
8. **¿Se acepta que un `4xx` de configuración nunca haga failover** (§3, fila 8),
   incluso si eso significa que una consulta falla mientras el proveedor B
   estaba disponible?

## 11. Citas usadas en este documento

Cada afirmación sobre el comportamiento actual se apoya en una línea leída. Las
citas, por archivo:

| Archivo | Líneas | Qué sostienen |
|---|---|---|
| `api/app/servicios/clasificador.py` | `3-10`, `76-80`, `94-113`, `116-124`, `127`, `129-133`, `135`, `137`, `139-146`, `169-179`, `182-189`, `191-207`, `210`, `226`, `242`, `270-276`, `300-308`, `325-348`, `351-375`, `395-397`, `406-426`, `455-479`, `487-518`, `532-589`, `574-576` | Adaptador único, contrato estrecho, cable OpenAI, configuración, enmascarado, taxonomía de motivos, intento único, respaldo sin excepción |
| `api/app/servicios/copiloto.py` | `33`, `120-127`, `635-637` | `ATENCION_HUMANA`, catálogo cerrado de `modo`, etiqueta desde la clave |
| `api/app/servicios/copiloto_estado.py` | `393-464`, `413-414`, `441-464` | `ErrorModo`, intención derivada de guardas/recuperación/estado |
| `api/app/servicios/orquestador.py` | `24`, `103`, `136-141`, `169-175`, `340-352` | Llamada sin almacén abierto, paso y motivos de la traza, solo `modo` se usa |
| `api/app/routers/copiloto.py` | `45-46`, `57-59`, `66-74`, `262` | Pregunta cruda no almacenada, traza fuera del cuerpo, proveedor antes de la transacción, punto de llamada |
| `api/app/contrato/copiloto.py` | `130` | `modo` en el contrato |
| `api/app/db/copiloto.py` | `553` | La instantánea guardada incluye `modo` |
| `api/app/db/pool.py` | `61` | Tope de 5 s por sentencia |
| `api/app/db/modelo.py` | `75` | Etiqueta de procedencia del modelo |
| `api/app/servicios/panel.py` | `32`, `66`, `233`, `388` | Qué prueba el panel, decisiones y vigilancia |
| `api/migraciones/006_consultas.sql` | `168-176`, `224` | Ocho columnas de `consulta`; instantánea en `consulta_idempotencia` |
| `api/datos/DESPLIEGUE.md` | `52-56`, `60`, `149` | Contrato de variables del clasificador; `statement_timeout` |
| `api/datos/CLASIFICADOR.md` | `48-77`, `107-136`, `186-213` | Interruptor, contrapartida de privacidad, clases de fallo |
| `api/datos/EVALUACION.md` | `20`, `60`, `68`, `85`, `161-190`, `212-214` | Capas sin red, 22 columnas, expectativas de intención, marcador, métricas |
| `AGENT.md` | `642-656`, `652`, `657-662`, `673`, `1128` | Recuperación documental, regla del clasificador, deriva a persona, secretos |
