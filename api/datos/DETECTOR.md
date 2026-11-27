# `api/datos/DETECTOR.md` · detector de alertas derivado del flujo de eventos

Uso y contrato operativo de `api/migraciones/015_detector_alertas.sql`, la
unidad **T31** (`odd/tasks/backend-equipaje.md`, spec **S8**) sobre la norma de
`AGENT.md` §2, §6.1, §7.4 y §8.

`010_generador.sql` hacía dos cosas a la vez: materializaba la operación viva y,
con un hash, **decidía de antemano** si esa maleta llevaba alerta. Esta migración
separa las dos responsabilidades: el generador produce el flujo de eventos y el
detector **deriva** la cola de alertas de lo que ya está escrito. La decisión de
producto que la origina es que una alerta es una afirmación sobre el flujo de
eventos —«no hay lectura confirmada al corte» (§2)—, no un número sorteado.

## 1. Objetos que instala

| Objeto | Qué es |
|---|---|
| `public.avanzar_simulacion_generador(...)` | **Reemplazada** (misma firma): idéntica a la de `010` menos la creación de `caso_busqueda` y `alerta`, con sus dos cupos. Sigue generando vuelos, maletas, el ciclo de seis escaneos, incidencias, contadores, ancla/catch-up y los identificadores reservados. |
| `public.detectar_alertas()` | El detector: evalúa el flujo y crea el caso y la alerta cuando se cumple una regla. `security definer`, `search_path = pg_catalog, public`, guarda de identidad de sesión confiable. Devuelve `{created, skipped_by_cap, evaluated}`. |
| `public.activar_cron_deteccion()` | Activación explícita e idempotente del **tercer** trabajo, `latam-detectar-alertas`. |
| `public.alerta_generada_regla_unico` | Índice único parcial `(equipaje_id, tipo_alerta) where origen_generacion = 'GENERADOR'`: la garantía dura de «una alerta por maleta y regla». |
| `public.detector_caso_alerta_id_seq` | Ordinal reservado de los identificadores del detector (`90001`…`99999`). |
| `evento_escaneo_equipaje_tipo_idx`, `equipaje_generado_vuelo_idx` | Índices de las dos reglas. |

No publica rutas HTTP, no cambia el sobre de §4.1 ni el catálogo de errores de
§4.3, y no toca `api/app/`.

## 2. Orden de aplicación y orden de los tres trabajos

```bash
# Cadena: 001–007, 009, 010, 011, 008, 014 y 015 (ver api/datos/GENERADOR.md §2).
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/010_generador.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/011_decision_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/014_operador_asignacion.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/015_detector_alertas.sql

psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_simulacion();'
psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_asignacion();'
psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_deteccion();'
```

`015` **no** necesita `pg_cron` para aplicarse: la agenda solo se enciende con la
activación explícita, que exige `008_cron.sql` y `pg_cron` ya instalados
(`LAT06`). Depende de `010` (reemplaza su función y lee `generador_estado`), de
`011` para que una decisión cierre alertas y libere cupo, y convive con `014`,
que no modifica.

Los tres trabajos comparten la rejilla de cinco minutos y **no** comparten
minuto, porque `pg_cron` lanza en paralelo y sin orden garantizado los trabajos
del mismo minuto:

| Minuto | Trabajo | Comando | Qué hace |
|---|---|---|---|
| `*/5 * * * *` (0, 5, 10…) | `latam-avanzar-simulacion` (`008`) | `public.avanzar_simulacion_generador(1, 'cron:' || …utc, 'CRON')` | Mueve el reloj y materializa la franja: vuelos, maletas, escaneos e incidencias. |
| `1-59/5 * * * *` (1, 6, 11…) | `latam-asignar-alertas` (`014`) | `public.asignar_alertas()` | Reparte las alertas libres entre los operadores. |
| `2-59/5 * * * *` (2, 7, 12…) | `latam-detectar-alertas` (`015`) | `public.detectar_alertas()` | Deriva la cola de la operación que el generador acaba de confirmar. |

Orden efectivo dentro de cada ventana de cinco minutos: **generador (0) →
despacho (1) → detector (2)**. El detector lee lo que el generador confirmó en el
minuto 0 y deja las alertas nuevas para el despacho de la ventana siguiente, así
que una alerta derivada queda asignada como máximo en cuatro minutos. Ninguno de
los tres reescribe ni desagenda a los otros: cada activación verifica su propio
trabajo y revierte solo el suyo si algo no cuadra (`LAT07`).

## 3. Qué deja de hacer el generador

| Antes (`010`) | Ahora (`015`) |
|---|---|
| Vuelos, maletas, ciclo de seis escaneos, incidencias, contadores, ancla y catch-up | **Igual** |
| Decidía con `hashtext` si la maleta llevaba alerta (13,9 % de las incidencias, `ALTA` en el 40 %) | **Ya no decide nada de la cola** |
| Comprobaba los cupos de 3 `ALTA` y 6 `ALTA+MEDIA` antes de crear caso y alerta | Los comprueba el detector |
| Insertaba `caso_busqueda` y `alerta` | Las inserta el detector |

La respuesta conserva **exactamente** los ocho campos de §5.5.
`alertas_generadas` sigue midiendo filas realmente insertadas por la llamada y hoy
vale siempre `0`: el campo no se reescribe para no romper el contrato publicado.

## 4. Horizonte de evaluación: el mayor de los dos relojes

El detector evalúa solo filas con fecha **en o antes** de este horizonte, y nunca
mira el reloj del sistema:

```sql
greatest(
  (select reloj_utc from public.simulacion where simulacion_id = 'SIM-PILOTO-2026'),
  coalesce((select reloj_utc from public.generador_estado
             where simulacion_id = 'SIM-PILOTO-2026'), '-infinity'::timestamptz)
)
```

Por qué el máximo y no uno solo:

- **Las dos líneas de tiempo son legítimas y coexisten.** `public.simulacion`
  guarda el reloj del *replay* de la semilla: arranca en la primera fila de los
  CSV, avanza en pasos de cinco minutos y se congela en `fin_utc` (`004`).
  `public.generador_estado` guarda el reloj de la *operación viva*: la última
  franja anclada al despliegue (`010`, §4). `api/datos/GENERADOR.md` §9 ya lo
  dice: «el replay de la semilla y la generación en vivo son dos líneas de tiempo
  distintas».
- **El más avanzado cubre las dos.** Con el máximo, el detector funciona antes
  del primer avance del generador (`generador_estado` vacío ⇒ `-infinity` ⇒ manda
  el replay o, si tampoco hay simulación, no se evalúa nada y la corrida devuelve
  ceros), durante el replay, y con la ventana real en cuanto el generador
  materializa su primera franja. Un solo reloj dejaría fuera una de las dos.
- **Nunca `now()`.** El horizonte solo se mueve cuando la simulación se mueve. Dos
  bases con el mismo estado obtienen las mismas alertas, y una corrida que llega
  tarde no adelanta fechas: `fecha_alerta_utc` es el instante en que la regla se
  cumplió, no el de la corrida.

## 5. Reglas y umbrales

| Regla | Prioridad | Condición | Umbral |
|---|---|---|---|
| `CARGA_SIN_ESCANEO` | `ALTA` | Maleta `GENERADOR` de un vuelo `GENERADOR` del día UTC del horizonte (`fecha_operacion`), con un `CHECKIN` en `T` (≤ horizonte) y **ninguna** lectura `CARGA_CONFIRMADA` en o antes del horizonte | horizonte ≥ `T + 20 min` |
| `ENTREGA_NO_CONFIRMADA` | `MEDIA` | La `llegada_real_utc` del vuelo es ≤ horizonte − 100 min y la maleta no tiene **ninguna** lectura `INGRESO_FAJA` en o antes del horizonte | 100 min tras la llegada real |

Justificación de los umbrales, medida sobre la semilla del piloto (solo lectura):

- **20 minutos de carga.** En los 9 786 pares `CHECKIN → CARGA_CONFIRMADA` de
  `datasets/base/eventos_escaneo.csv`, el intervalo mínimo es **33 min** (mediana
  119, máximo 254). Un umbral de 20 min queda por debajo del traslado legítimo
  más rápido de la semilla: la regla no marca una carga *lenta*, marca la carga
  que a esa altura ya no puede explicarse por la operación normal. Cuanto más
  alto el umbral, más falsos positivos de maletas que aún están en la cinta de
  check-in.
- **100 minutos de entrega.** En los 9 736 pares `llegada_real → INGRESO_FAJA` de
  la semilla, el percentil 97 es **72 min**, el 99 es **230 min** y solo el
  **2,1 %** (204 de 9 736) supera los 100 min. El umbral deja 28 min de margen
  sobre el p97 y alcanza únicamente la cola lenta: el objetivo de la regla es la
  maleta que no llegó a la faja, no la que llegó tarde.
- **Prioridad.** `ALTA` para la carga: una carga sin confirmar es una falla de
  integridad aguas **arriba** (la maleta puede no haber abordado). `MEDIA` para
  la entrega: es aguas **abajo** y la maleta ya está en el aeropuerto de destino.
  No se inventan otros umbrales ni se recalibran con la operación viva.

## 6. Caso y alerta derivados

| Campo | Origen |
|---|---|
| `equipaje_id`, `vuelo_id` | La maleta y su vuelo (`GENERADOR`) |
| `tipo_alerta` | La regla que se cumplió |
| `prioridad` | `ALTA` / `MEDIA` de la tabla anterior |
| `aeropuerto` | Origen del vuelo (carga) o destino del vuelo (entrega) |
| `ultimo_nodo_confirmado` | La **última lectura confirmada** de la maleta en ese aeropuerto con `fecha_hora_utc <= horizonte`. No se inventa una ubicación (§2) |
| `nodo_objetivo` | El siguiente nodo del aeropuerto en orden de `nodo_id` (destino de **verificación**, no ubicación). Si el último nodo es el mayor, el primero; con un solo nodo, ese |
| `fecha_alerta_utc` | `T + 20 min` o `llegada_real + 100 min`: el instante en que la regla se cumplió |
| `estado_caso` / `estado_alerta` | `PENDIENTE_VERIFICACION` / `PENDIENTE_REVISION` |
| `origen_alerta` | `DETECTOR` (traza de la regla; no es vocabulario de §2) |
| `origen_generacion` | `GENERADOR` en el caso y en la alerta |

Los siete campos copiados coinciden exactamente con el caso: la FK compuesta de
`003` sigue impidiendo que se desincronicen.

**Ancla del caso en la entrega.** La regla de entrega exige al menos una lectura
confirmada en el aeropuerto de destino. Una maleta sin ninguna lectura en destino
no se alerta todavía: `caso_busqueda` exige un `ultimo_nodo_confirmado` de ese
aeropuerto y §2 prohíbe inventar una ubicación no confirmada.

## 7. Deduplicación e identificadores

- **Una alerta por maleta y regla.** El índice único parcial lo garantiza en el
  motor; la corrida además excluye del barrido las maletas ya alertadas para esa
  regla, de modo que una repetición no reescribe nada. Una maleta puede tener a
  lo sumo una alerta de carga y una de entrega.
- **Identificadores reservados.** El detector no usa el espacio del generador
  (`ALT-9` + 12 dígitos). Toma el ordinal `n` de
  `public.detector_caso_alerta_id_seq` (1…9999) y forma `ALT-`/`CAS-` +
  `90000 + n`, es decir `ALT-90001`…`ALT-99999`, dentro del formato publicado
  `^ALT-[0-9]{5}$` (§5.3). El caso y la alerta de una misma detección comparten
  ordinal. No colisiona con la semilla (`ALT-00001`…`ALT-00030`) ni con las
  alertas históricas del generador, y la decisión humana de `011` acepta las
  alertas derivadas sin ampliar su contrato.
- Agotar el rango **falla cerrado** con el error de secuencia (`2200H`): no se
  reciclan etiquetas y la transacción se revierte entera.

## 8. Cupos de la cola

| Cupo | Máximo |
|---|---|
| Alertas `ALTA` abiertas | **3** |
| Alertas `ALTA` + `MEDIA` abiertas | **6** |

- Cuentan solo las alertas `origen_generacion = 'GENERADOR'` (ni la semilla ni
  ningún otro origen consumen cupo).
- Abierta = la que no cerró una decisión:
  `estado_alerta in ('PENDIENTE_REVISION', 'EN_REVISION')`. Una decisión
  `CONFIRMADA` o `RECHAZADA` de `011_decision_alerta.sql` la cierra y **libera
  cupo en la corrida siguiente**; `ESCALADA` la deja en `EN_REVISION` y sigue
  consumiéndolo.
- El cupo se comprueba **antes** de crear el caso y su alerta. Si está lleno, el
  candidato suma a `skipped_by_cap` y el barrido continúa: la incidencia que
  hubiera registrado el generador no se toca.
- Los cupos son globales, no por aeropuerto.
- Una corrida toma `pg_advisory_xact_lock(hashtext('latam.detector.alertas'),
  hashtext('SIM-PILOTO-2026'))`: dos corridas no cuentan el cupo dos veces en
  paralelo.

## 9. Qué evalúa y qué no

`public.detectar_alertas()` devuelve:

| Campo | Significado |
|---|---|
| `created` | Alertas creadas por esta corrida |
| `skipped_by_cap` | Candidatos nuevos que no se crearon por cupo lleno |
| `evaluated` | Candidatos nuevos considerados (los que ya tenían alerta para esa regla no se cuentan) |

Se cumple siempre `evaluated = created + skipped_by_cap`. La corrida no escribe
nada más: no mueve el reloj, no actualiza incidencias y no toca la semilla.

Límites explícitos:

- **Solo `GENERADOR`.** Ni la maleta ni el vuelo pueden ser `SEMILLA`: las 30
  alertas del escenario son historia congelada y no se re-derivan. Importa: en la
  semilla hay 214 maletas sin `CARGA_CONFIRMADA` y 264 sin `INGRESO_FAJA` que,
  sin ese filtro, cumplirían las dos reglas.
- **Regla de carga acotada al día en operación.** Solo evalúa maletas de vuelos
  cuya `fecha_operacion` es el día UTC del horizonte: acota el barrido a la
  operación del día y no convierte una maleta de hace una semana en una alerta
  nueva.
- **Regla de entrega sin esa cota.** Su umbral puede cruzar la medianoche (la
  llegada real más 100 minutos), así que se acota por el horizonte y por la
  deduplicación, no por el día.
- **Consecuencia del ciclo de seis escaneos.** El generador sigue materializando
  las seis lecturas de cada maleta, incluidas las futuras. Por eso, en la
  operación viva la regla de carga se cumple en la ventana entre `T + 20 min` y
  la hora de `CARGA_CONFIRMADA` (que ocurre 10–30 min antes de la salida real), y
  la de entrega no llega a cumplirse porque `INGRESO_FAJA` siempre está más de
  100 minutos antes del horizonte. No es un defecto del detector: es el flujo de
  eventos que hoy produce el generador (§3 mantiene el ciclo intacto). Si el
  generador empieza a omitir lecturas, la regla de entrega se enciende sin tocar
  el detector.
- **Sin simulación ni ventana viva** (ambos relojes ausentes) el horizonte es
  `-infinity`, la corrida devuelve ceros y no escribe. La activación de la agenda
  impide llegar ahí: exige `public.simulacion` inicializada (`LAT03`).

## 10. Roles y privilegios

| Rol | Puede | No puede |
|---|---|---|
| `service_role` (cron e importador) | `execute` de `detectar_alertas` y de `activar_cron_deteccion` (identidad de sesión confiable) | leer ni escribir las tablas directamente |
| dueño de las migraciones | todo: detectar, activar y revisar | — |
| `api_app` | nada: sin `EXECUTE`, sin privilegios sobre la secuencia ni sobre los objetos nuevos | detectar, activar, escribir la cola |
| `anon`, `authenticated`, `PUBLIC` | nada: revoque explícito | — |

La guarda no se queda en el privilegio: `detectar_alertas()` es
`security definer` y exige `public.sesion_confiable()` (`session_user` dueño de
las migraciones, superusuario o miembro de `service_role`, nunca los claims ni
`current_user`). Aun concediendo `EXECUTE` al login del API, la función lo
rechaza con `42501` antes de escribir nada.

## 11. Códigos propios

| SQLSTATE | Significado |
|---|---|
| `42501` | Identidad de sesión no confiable al detectar o al activar la agenda |
| `LAT03` | La activación exige la simulación inicializada; no agenda nada |
| `LAT06` | Falta la entrada del generador, los relojes, `pg_cron` o la guarda de identidad de `008` |
| `LAT07` | La activación no dejó un único trabajo con la agenda, el comando, la base y la identidad esperadas |
| `2200H` | Se agotó el rango reservado de identificadores (`ALT-99999`); la corrida se revierte |

## 12. Pruebas

```bash
python3 -m unittest discover -s api/pruebas/detector_db -v
python3 -m unittest discover -s api/pruebas/generador_db -v
```

`api/pruebas/detector_db/` (Postgres 17 desechable con `pg_cron` real, sin red y
sin puertos) cubre: no alertar antes del umbral y alertar al cumplirlo para las
dos reglas, campos copiados del caso, último nodo confirmado y destino de
verificación, una alerta por maleta y regla, reejecución sin duplicados, semilla
nunca alertada, cupo de 3 `ALTA` y de 6 totales, liberación del cupo al cerrar
una alerta con la decisión humana de `011`, horizonte en el futuro (prueba de que
no se usa `now()`), filas posteriores al horizonte fuera del barrido, el mayor de
los dos relojes, derivación sobre la operación real del generador, guardas de
identidad y privilegios, y la convivencia idempotente de los tres trabajos.

`api/pruebas/generador_db/` conserva lo suyo y ahora afirma lo contrario sobre la
cola: la generación no crea casos ni alertas, `alertas_generadas` vale `0`, y las
incidencias se siguen creando y resolviendo.

## 13. Límites y costuras

- **`api/datos/GENERADOR.md` queda desactualizado** en lo que describe la
  creación de alertas y sus cupos (§5, §7, §8, §11 y §13). Su corrección
  corresponde a la unidad que posea ese archivo; aquí solo se documenta el
  contrato nuevo.
- **Sin rutas nuevas.** La lista y el detalle de alertas ya publicados leen la
  misma tabla: una alerta derivada aparece por el mismo contrato de §5.3/§5.4.
- **Sin cambios en `api/app/`.** El manual (`POST /api/v1/simulacion/avanzar`)
  sigue llamando a `avanzar_simulacion_generador` y su respuesta mantiene los
  ocho campos de §5.5; `alertas_generadas` informa `0`.
- **La agenda no se enciende sola.** Aplicar `015` no crea trabajos: sin
  `activar_cron_deteccion()` no hay detector programado y la cola solo crece por
  el generador (que ya no la toca).
