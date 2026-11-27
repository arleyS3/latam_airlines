# `api/datos/CONSULTAS.md` · almacenamiento de consultas del Copiloto (SQL, sin HTTP)

Uso y contrato de `api/migraciones/006_consultas.sql` y de su reemplazo aditivo
`api/migraciones/009_consulta_fuente_opcional.sql`, la rebanada SQL de
**T12** (`odd/tasks/backend-equipaje.md`, specs **S3**, **S5** y **S8**) y la
norma de `AGENT.md` §4.2, §5.2, §6.2, §7.1 y §8.

Esta unidad **no publica la ruta HTTP**. Prepara el almacén de las consultas del
Copiloto y la idempotencia de transacción que la ruta consumirá: la tabla
histórica con las ocho columnas de `consultas.csv`, el registro de reclamo por
alcance y **una sola** función `security definer` que reclama la clave y escribe
la consulta en la misma transacción. Tampoco carga el CSV (sigue siendo del
importador, T04) ni abre lecturas históricas a los roles de aplicación.

Ese almacén son dos archivos: `006_consultas.sql` y el reemplazo aditivo
`009_consulta_fuente_opcional.sql`, que sustituye **solo** el validador de la
instantánea para admitir `segmentos[].fuente: null` donde §6.2 ordena publicar
sin cita (ver §4 de este documento).

## 1. Objetos que instala

| Objeto | Qué es |
|---|---|
| `public.consulta` | Las ocho columnas de `consultas.csv`, en su orden y con sus claves: `consulta_id` (PK), `equipaje_id`, `fecha_hora_utc`, `tipo_consulta`, `canal`, `alerta_id`, `estado_atencion`, `requiere_humano`. |
| `public.consulta_idempotencia` | Reclamo por `(principal_id, recurso, clave_idempotencia)`: huella SHA-256 del cuerpo normalizado e instantánea segura del `datos` de §5.2. |
| `public.consulta_numero_seq` | Bloque reservado `CON-90001…` para las consultas en línea. |
| `public.consulta_snapshot_seguro(jsonb)` | Validador de **forma** del `datos` de §5.2: listas blancas exactas, enums, tipos, formatos y cotas. Desde `009`, `segmentos[].fuente` admite `null` en el segmento `ACLARACION` y en el `ESTADO` «Actualización pendiente»; el resto exige fuente estructurada. No prueba que el contenido esté libre de datos personales. |
| `public.consulta_texto_seguro(jsonb, integer)` | Ayudante del validador: cadena no vacía y acotada. |
| `public.registrar_consulta(...)` | **Única** vía de escritura en línea: identidad verificada, corte efectivo, alcance de fila del equipaje, reclamo idempotente y consulta nueva, todo en la transacción del llamador. |
| `public.alerta` | Solo recibe la clave `alerta_clave_consulta_unico (alerta_id, equipaje_id)`, destino de la FK compuesta de `consulta`. No cambia ninguna fila. |

`009_consulta_fuente_opcional.sql` no crea objetos: reemplaza el cuerpo de
`public.consulta_snapshot_seguro(jsonb)` con `create or replace`, repite las
revocaciones de ese único objeto y deja el resto del almacén como está. No
toca `registrar_consulta`, ni las tablas, ni la secuencia, ni
`consulta_texto_seguro`.

## 2. Orden de aplicación

```bash
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/006_consultas.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 \
  -f api/migraciones/009_consulta_fuente_opcional.sql
```

Cada migración se aplica una sola vez, en su propia transacción. `006` va
después de `001`–`003` y **no** depende de `004_simulacion.sql` ni de
`005_puntaje_riesgo.sql`: no lee ni crea sus objetos, y la prueba lo comprueba
(`to_regclass('public.simulacion')` y `to_regclass('public.puntaje_riesgo')`
siguen nulos). Igual `009`: se aplica después de `006` y tampoco depende de
`004`, `005`, `007_publicacion_riesgo.sql` ni `008_cron.sql` —la prueba
comprueba que `public.publicacion_puntaje_riesgo` no existe y que
`cron_identidad_confiable`/`activar_cron_simulacion` no están definidas—.
`009` es **aditiva y repetible**: `create or replace function` conserva dueño y
ACL del objeto existente, el `comment on` es idempotente y las revocaciones se
repiten sobre ese único objeto, así que aplicarla dos veces deja el mismo
estado.

## 3. Forma histórica y nulabilidad

Comprobado en solo lectura sobre `datasets/agentes/consultas.csv` (200 filas):

| Campo | Nulabilidad | Dominio |
|---|---|---|
| `consulta_id` | no nulo | `^CON-\d{5}$`; `CON-00001`…`CON-00200` en el CSV |
| `equipaje_id` | no nulo | FK a `equipaje` |
| `fecha_hora_utc` | no nulo | UTC |
| `tipo_consulta` | no nulo | `CONSULTA_ESTADO`, `SEGUIMIENTO_ALERTA` (§2) |
| `canal` | no nulo | `APP`, `WEB` (§2) |
| `alerta_id` | **opcional** | FK a `alerta`; vacía en las 100 `CONSULTA_ESTADO`, presente en las 100 `SEGUIMIENTO_ALERTA` |
| `estado_atencion` | no nulo | en el CSV solo `PENDIENTE`; **no** es vocabulario de §2, no se cierra el catálogo |
| `requiere_humano` | no nulo | booleano (167 `False`, 33 `True` en el CSV) |

Dos consecuencias, ambas deliberadas:

- `tipo_consulta` y `alerta_id` son mutuamente coherentes en las 200 filas, así
  que esa correspondencia es un `CHECK`
  (`consulta_alerta_coherente`): la consulta de estado no arrastra una alerta y
  el seguimiento siempre la informa.
- `requiere_humano` **no** se acopla al tipo ni a la alerta. En el CSV
  correlaciona con `SEGUIMIENTO_ALERTA` solo por cómo se generó la semilla,
  mientras §5.2 lo define por la intención de la respuesta (deriva a persona).

Además, la alerta del seguimiento tiene que ser del **mismo equipaje**
(`consulta_alerta_equipaje_fk` sobre `(alerta_id, equipaje_id)`), y con
`alerta_id` nulo la FK no se comprueba (MATCH SIMPLE), que es lo que necesita una
`CONSULTA_ESTADO`. La clave destino de esa FK se añade en `public.alerta`; no
restringe filas legítimas porque incluye `alerta_id`, que ya es PK.

## 4. Idempotencia de transacción (S3)

```sql
-- Una transacción por petición: el adaptador fija identidad y corte, y llama.
select set_config('request.jwt.claims', :claims_json, true);
select set_config('request.corte_utc', :corte_utc, true);
select public.registrar_consulta(
  p_clave_idempotencia => :idempotency_key,          -- UUID v4 de §4.2
  p_huella_sha256      => :sha256_del_cuerpo,       -- lo calcula la ruta
  p_equipaje_id        => :equipaje_id,
  p_tipo_consulta      => :tipo_consulta,
  p_canal              => :canal,
  p_respuesta          => :datos_sin_consulta_id,   -- §5.2 menos consulta_id/idempotente
  p_alerta_id          => :alerta_id,               -- null salvo SEGUIMIENTO_ALERTA
  p_fecha_hora_utc     => :fecha_hora_utc           -- null ⇒ reloj del servidor
);
```

La función devuelve `{consulta_id, idempotente, datos}`:

| Regla | Detalle |
|---|---|
| Alcance | `(principal verificado, recurso, clave)`. El **principal** sale de `seguridad.uid()` (el `sub` de `app_metadata`, fijado por el router con `set_config(…, true)`); el **recurso** es la constante `copiloto.consultas`. Ninguno es un parámetro: una cabecera sin verificar no identifica a nadie. |
| Clave | Se recortan espacios y tabuladores y se pasa a minúsculas; las formas que §4.2 no publica (sin guiones, `{…}`, `urn:uuid:…`) se rechazan, no se normalizan en silencio. |
| Huella | SHA-256 del cuerpo **normalizado**. La calcula la ruta (`app/contrato/idempotencia.py`) porque el cuerpo contiene la pregunta y la pregunta no se almacena; la base solo valida su forma. |
| Primera vez | `idempotente: false`; reclamo y fila de `consulta` se escriben en la misma transacción y la clave queda ocupada. |
| Repetición | Misma clave + misma huella ⇒ devuelve la **instantánea guardada** con `idempotente: true` en la respuesta y en `datos`; no escribe nada. La instantánea con `fuente: null` de `009` se repite tal cual, sin recomponerla. |
| Conflicto | Misma clave + otra huella ⇒ `LAT01` (el router publica `CONFLICTO_IDEMPOTENCIA`, 409). El registro previo y la consulta no cambian. |
| Atomicidad | La FK del reclamo a la consulta es `deferrable initially deferred`: la comprobación ocurre al confirmar. Si la escritura de la consulta falla, la sentencia se revierte y la clave queda **libre** (el fallo no se cachea). Una transacción que reclame sin escribir la consulta no puede confirmarse. |
| Secuencia | La función busca primero el reclamo aceptado: una repetición o un conflicto **no** piden número nuevo a `consulta_numero_seq` ni escriben. Solo la primera escritura de una clave toma `nextval`; la petición que pierde una carrera deja su número como hueco (los ids son opacos y no se reutilizan). Una negativa de autorización tampoco reclama ni numera. |
| Concurrencia | Sin cerrojo explícito: `insert … on conflict do nothing` bloquea a la petición simultánea hasta que la primera confirma; la que pierde no escribe consulta y relee la instantánea confirmada. |
| Identificador | `CON-` + secuencia reservada desde `90001`: una importación histórica posterior (o fuera de orden) nunca colisiona con una consulta en línea. §4.2 solo exige `CON-\d{5}`. |

### Autorización de fila y corte efectivo (S5 · §8)

| Regla | Detalle |
|---|---|
| Alcance | Antes de reclamar la clave —y **también** en la repetición— la función exige `seguridad.equipaje_visible(p_equipaje_id)`, la misma guarda que evalúan las políticas de `002_rls.sql`: `pasajero` sobre su propio equipaje y `operador` sobre el que tiene escaneo o caso en su aeropuerto. `presentador` no llega aquí (se rechaza por rol). |
| Negativa uniforme | Equipaje ajeno, equipaje inexistente y operador de otro aeropuerto producen **el mismo** `42501`, con el mismo mensaje. No hay sonda de existencia privilegiada ni distinción observable: `equipaje_visible` solo devuelve un booleano. La clave no queda reclamada y no se escribe ninguna fila. |
| Corte | El adaptador fija `request.corte_utc` en la transacción. La función exige que esté presente, que no sea futuro, que coincida con `seguridad.corte_utc()` (que recorta al reloj de la base) y que `datos.corte_utc` declare **ese mismo** instante con la forma `…Z` de §4.2, publicada con precisión de segundos (el adaptador trunca al declararla). Sin ese requisito, una respuesta que representa un corte anterior podría autorizarse con el `now()` por defecto, más permisivo. |
| Instante de registro | `fecha_hora_utc` es el reloj del servidor si se omite `p_fecha_hora_utc`; un valor aportado por el adaptador debe ser del pasado (nunca futuro). La carga histórica de `consultas.csv` no pasa por la función: el importador conserva las fechas del CSV. |

### Forma de la instantánea (S8 · §8)

`p_respuesta` es el `datos` de §5.2 **sin** `consulta_id` ni `idempotente` (los
fija la función). `consulta_snapshot_seguro` valida su forma con listas blancas
exactas en los tres niveles:

| Nivel | Reglas |
|---|---|
| `datos` | Exactamente `intencion`, `corte_utc`, `requiere_humano`, `segmentos` y `modo` (ninguna clave de más ni de menos). `intencion` ∈ catálogo de §5.2; `modo` ∈ catálogo de §5.2; `requiere_humano` booleano; `corte_utc` con la forma `YYYY-MM-DDTHH:MM:SSZ`; `segmentos` lista de 1 a 4 elementos. |
| `segmentos[]` | Exactamente `tipo`, `titulo`, `mensaje` y `fuente`. `tipo` ∈ `ESTADO`, `PROCEDIMIENTO`, `ACLARACION`, `ATENCION_HUMANA`; `titulo` texto no vacío ≤ 200 caracteres; `mensaje` texto no vacío ≤ 1200. |
| `segmentos[].fuente` | Exactamente `tipo`, `id`, `referencia` y `url`. `tipo` ∈ `ESCANEO`, `DOCUMENTO`; `id` correspondiente al tipo y a §4.2 (`EVT-#######` o `DOC-###`); `referencia` texto no vacío ≤ 200; `url` es la **única** clave que admite `null`, y si trae valor debe ser `http(s)://…` de ≤ 500 caracteres. **Desde `009`** la fuente puede ser `null` (ver «Fuente nula»). |

Ese valor llena la columna `requiere_humano` de la consulta: una sola fuente de
verdad para las dos tablas.

### Fuente nula: los segmentos que §6.2 publica sin cita (`009`)

`009_consulta_fuente_opcional.sql` reemplaza el validador y admite
`fuente: null` **solo** en estos dos casos:

| Caso | Regla exacta |
|---|---|
| Segmento `ACLARACION` | Cubre las guardas de canal (`FUERA_DE_ALCANCE` con mensaje de pasajeros, §6.2) y las respuestas «un equipaje por consulta» y «más detalle». No hay documento ni escaneo que citar. |
| `ESTADO` con título «Actualización pendiente» | Estado **sin lecturas al corte** (§6.2): no hay registro que citar y el mensaje no afirma pérdida. El título se compara **exacto** (`=`, sensible a mayúsculas, tildes y espacios): `actualización pendiente`, `Actualizacion pendiente`, `Actualización pendiente ` o `Actualización pendiente de lectura` **no** coinciden y se rechazan. |

Todo lo demás queda como en `006`: `ESTADO` con lectura confirmada,
`PROCEDIMIENTO` y `ATENCION_HUMANA` siguen exigiendo fuente estructurada con
`tipo` en `ESCANEO`/`DOCUMENTO` y `id` con la forma de su tipo; la clave
`fuente` sigue siendo **obligatoria** (`null` es un valor admitido donde §6.2
no cita, no una clave que se pueda omitir); las listas blancas de los tres
niveles siguen siendo exactas (ninguna clave de más ni de menos); y se
conservan las cotas: 1 a 4 segmentos, `titulo` ≤ 200, `mensaje` ≤ 1200,
`referencia` ≤ 200 y `url` ≤ 500.

Consecuencia para la ruta: **ninguna** respuesta que la composición commiteada
produce queda ya fuera del almacén, así que `consulta_id` siempre se publica
(§4.4 y §5.2 lo exigen) y el respaldo del adaptador —publicar sin
`consulta_id` cuando el almacén rechazaba la forma— deja de activarse.

**Qué valida y qué no.** La validación es de **forma**: demuestra que la
instantánea tiene los campos, tipos, enums y cotas del contrato, no que el texto
libre esté libre de datos personales. `titulo`, `mensaje` y `referencia` son
texto libre: el adaptador debe generarlos con plantillas y citas del servidor
(documentos y escaneos) y **nunca volcar la pregunta del pasajero** en ellos. Lo
que sí garantiza el almacén es que no existe columna para la pregunta y que la
instantánea solo puede tener las claves enumeradas, así que un campo nuevo con
la pregunta no puede guardarse sin cambiar esta migración.

Ningún mensaje de error repite el contenido recibido (los `raise` viajan al log
del servidor y al cliente), y el almacenamiento no escribe logs propios.

## 5. Roles y privilegios (S5 · §8)

| Rol | Puede | No puede |
|---|---|---|
| `api_app` (API, §8) | `execute` de `registrar_consulta` | `select`/`insert`/`update`/`delete`/`truncate` sobre las dos tablas, `nextval` de la secuencia, `execute` de los validadores |
| `service_role` (importador y migraciones) | lo que ya concede Supabase según el default ACL: cargar `consulta` con `ON CONFLICT (consulta_id) DO NOTHING` | es el rol del importador, nunca el del proceso web |
| `anon`, `authenticated`, `PUBLIC` | nada: se revoca explícitamente sobre estos objetos, incluidas las concesiones por defecto del proyecto para objetos nuevos | ejecutar las funciones o leer las tablas |

RLS queda activa en las dos tablas nuevas y **sin políticas**: el API solo entra
por la función, y ninguna lectura histórica se abre a los roles de aplicación.
Las revocaciones son explícitas por objeto, sin tocar los `ALTER DEFAULT
PRIVILEGES` ni los privilegios de objetos ajenos al piloto. `registrar_consulta`
es `security definer` del rol de migraciones con `search_path = pg_catalog`: un
`search_path` ajeno no cambia a qué objetos apunta y el llamador no necesita
privilegios de tabla. Los dos validadores son funciones puras (`immutable`, sin
privilegios concedidos) que solo usa la función.

## 6. Códigos propios

| SQLSTATE | Significado | Qué hace el futuro router |
|---|---|---|
| `28000` | La transacción no tiene identidad verificable | `NO_AUTENTICADO` (401) |
| `42501` | Rol fuera de la matriz de §8 (`presentador`, rol desconocido) **o** equipaje fuera del alcance de fila | `SIN_PERMISO` (403) |
| `22023` | Carga inválida: clave, huella, tipo, canal, alerta, forma de la instantánea, corte ausente/futuro/desigual o fecha de registro futura | `PETICION_INVALIDA` (400) |
| `LAT01` | La clave ya se usó con otra huella | `CONFLICTO_IDEMPOTENCIA` (409) |
| `23503` / `23514` | FK o `CHECK` al insertar (equipaje o alerta inexistente, alerta de otro equipaje, …) | `PETICION_INVALIDA` (400) |
| `40001` | El reclamo desapareció entre el `insert` y la relectura | reintento del cliente o `ERROR_INTERNO` |

El adaptador traduce **todos** estos fallos al catálogo de §4.3 y **nunca
reenvía el texto del motor** (`error.detalle` no lleva mensajes de PostgreSQL,
nombres de tabla ni SQL). Los `23503`/`23514` de las FK y los `CHECK` también se
traducen: son cargas inválidas, no errores internos.

## 7. Costuras futuras (no implementadas aquí)

**Ruta `POST /api/v1/copiloto/consultas` (T12).** Valida la petición de §5.2,
autentica, compone la respuesta mixta con plantillas y citas del servidor
(`app/servicios/copiloto_estado.py`), calcula la huella del cuerpo normalizado
con `app/contrato/idempotencia.py`, fija **identidad y corte** con
`set_config('request.jwt.claims', …, true)` y `set_config('request.corte_utc',
…, true)`, llama a `registrar_consulta` en la misma transacción, traduce los
SQLSTATE de la sección 6 al catálogo de §4.3 y envuelve el resultado en el sobre
único: `datos` = la instantánea devuelta (ya trae `consulta_id` e
`idempotente`), `meta.recurso = copiloto.consultas`. La autorización de fila del
equipaje ya la aplica la función con la misma guarda que la RLS; la ruta
conserva la suya como primera barrera y para decidir el mensaje de canal.

**Importación histórica (T04 · T1).** `agentes/consultas.csv` se carga con
`insert … on conflict (consulta_id) do nothing`, por archivo y en una
transacción, igual que el resto de la semilla: `python api/datos/importar.py
--directorio datasets --incluir-alertas`. La bandera es la de los archivos de
`agentes/` porque la FK compuesta `(alerta_id, equipaje_id)` exige
`public.alerta` ya cargada, así que la carga va **después** de
`agentes/alertas.csv`; sin la bandera la corrida publica los siete archivos de
`base/` y `busqueda/` y no toca esta tabla. Las ocho columnas del CSV entran tal
cual: no se recorta ninguna, `alerta_id` vacía se carga como `NULL` y las
fechas UTC y el booleano `requiere_humano` se conservan, de modo que los
agregados aguas abajo se calculan sobre historia real y no sobre una proyección.

La idempotencia de la carga es la del importador, no la de la ruta: el hash
canónico del archivo queda en `public.lote_importacion` y una segunda corrida
informa `filas_nuevas=0` sin escribir ninguna fila. Con la misma bandera,
`--verificar` compara 200 filas y el reparto 100 `CONSULTA_ESTADO` / 100
`SEGUIMIENTO_ALERTA` contra el CSV, contados sobre `public.consulta`, de modo
que una carga parcial falla.

La historia **no** escribe en `consulta_idempotencia`: ese registro reclama una
clave de una petición reintentable y guarda principal verificado, huella del
cuerpo normalizado e instantánea de la respuesta, ninguno de los cuales existe
en el CSV (y su `unique (consulta_id)` admitiría una sola fila por consulta).
Una fila histórica no se reintenta: el bloque reservado `CON-90001…` ya evita
la colisión con las consultas en línea, sin importar el orden respecto del
primer `POST`.

**Lectura histórica.** Ninguna ruta la necesita en esta rebanada. Abrirla
—por ejemplo un listado de consultas por equipaje— exige su propia migración con
política RLS por rol; no se concede aquí para no exponer historial de terceros.

## 8. Pruebas

```bash
api/datos/.venv/bin/python -m unittest discover -s api/pruebas/consultas_db -v
```

59 pruebas de comportamiento sobre un Postgres 16 desechable en Docker con el
puerto publicado solo en loopback: forma histórica y dominio, ACL (con la escala
de privilegios por defecto del proyecto y objetos ajenos simulados), registro e
idempotencia (repetición, conflicto, alcance por principal, fallo sin reclamo,
concurrencia entre dos sesiones), autorización de fila (autorizado y denegado,
incluida la repetición, con filas y reclamo sin cambios), contrato del adaptador
(corte obligatorio, futuro y desigual, fecha de registro, secuencia), forma
anidada de la instantánea, **fuente nula de `009`** (válida por segmento:
`ACLARACION` con intención `ACLARACION` y `FUERA_DE_ALCANCE`, `ESTADO`
«Actualización pendiente», mixta con nulo y cita y en cualquier orden; inválida:
`ESTADO` con lectura, `PROCEDIMIENTO` y `ATENCION_HUMANA` sin fuente, título
pendiente no exacto, clave `fuente` ausente, fuente malformada o con claves de
más, cota de segmentos, intención fuera de catálogo; y repetición idempotente de
una respuesta sin cita sin escribir), repetibilidad de `009` y su independencia
de `004`/`005`/`007`/`008`, y preservación de `001`–`003`. El escenario es
sintético (no se carga ningún CSV); si Docker o la imagen local no están
disponibles, se omiten con motivo explícito y no se descarga nada.
