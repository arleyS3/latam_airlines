# `api/datos/SIMULACION.md` · avance de la simulación (SQL, sin HTTP ni cron)

Uso y contrato de `api/migraciones/004_simulacion.sql`, la rebanada SQL de
**T13** (`odd/tasks/backend-equipaje.md`, spec **S8**) y la norma de
`AGENT.md` §7.4 y §5.5.

Esta unidad **solo mueve un reloj de demostración**. La línea de tiempo
histórica ya está completa en `evento_escaneo`, `alerta`, `incidencia` y
`caso_busqueda` (T04–T09): el avance **no inserta ni actualiza** esas tablas ni
`interno.verdad_simulacion`. La ruta HTTP y el cron ya están publicados, pero
llaman a la **entrada de generación** de `010_generador.sql`
(`public.avanzar_simulacion_generador`, ver `api/datos/GENERADOR.md`), que delega
el reloj de demostración en `public.avanzar_simulacion` y añade la ventana viva:
un manual y una corrida del cron llaman a la **misma** función, sin lógica
duplicada.

## 1. Objetos que instala

| Objeto | Qué es |
|---|---|
| `public.simulacion` | Una fila por simulación: `paso`, `reloj_utc`, `estado` y la ventana fija del escenario (`inicio_utc`, `fin_utc`). Solo la mueve `public.avanzar_simulacion`. |
| `public.simulacion_ejecucion` | Registro de idempotencia por `(simulación, origen, alcance, clave)`: huella y carga canónicas más el `datos` completo de ocho campos. |
| `public.inicializar_simulacion()` | Inicialización **explícita** después de cargar la semilla. Devuelve `simulacion_id`, `paso`, `reloj_utc`, `estado`, `inicio_utc` y `fin_utc`. |
| `public.avanzar_simulacion(...)` | La función del **reloj de demostración**, para el manual y para el cron. Desde `010` no se llama directamente en producción: la entrada de ambos es `public.avanzar_simulacion_generador`, que delega aquí el reloj. |

## 2. Orden de aplicación

```bash
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/004_simulacion.sql
```

Cada migración se aplica una sola vez, en su propia transacción. `004` va
**después** de `003_alerta.sql`: la línea de tiempo necesita las alertas.

El camino vivo va **después** de esta migración: `010_generador.sql` (la entrada
de generación que comparten la ruta y el cron) y, por último, `008_cron.sql`, que
agenda esa entrada y por eso exige que `010` ya esté aplicada (`LAT06` si falta).

## 3. Inicialización: explícita, después de la semilla

```bash
python api/datos/importar.py --directorio datasets --incluir-alertas
psql "$DATABASE_URL_LOCAL" -c 'select public.inicializar_simulacion();'
```

La inicialización corre con una identidad confiable —el importador, el rol de
migraciones o `service_role`—, nunca con el login del API: una sesión no
confiable recibe `42501` y no escribe nada.

El reloj **no** se inicializa solo ni se deduce del reloj del sistema:

| Regla | Detalle |
|---|---|
| `inicio_utc` | Límite de 5 minutos UTC anterior o igual a la primera lectura confirmada o alerta. Si esa primera fila cae **justo** en el límite, se arranca un paso completo (5 min) antes: así el reloj queda estrictamente antes de la primera fila y su primer intervalo la incluye. |
| `fin_utc` | Mayor instante del escenario entre escaneos, alertas, reportes de incidencia y resoluciones de incidencia. |
| `paso` inicial | `0`; `reloj_utc = inicio_utc`; `estado = EN_CURSO`. |
| Sin semilla | Si faltan `evento_escaneo`, `alerta` o `incidencia`, si las lecturas o las alertas están vacías, o si la ventana no tiene pasos, falla con `LAT05` y un mensaje explícito. Nunca inventa una línea de tiempo. |
| Segunda inicialización | Se rechaza con `LAT04`: reinicializar movería un reloj que los clientes ya observaron. |

Con la semilla del repositorio, el reloj arranca en
`2026-07-01T15:55:00Z` (la primera lectura es `15:57`) y el escenario termina en
`2026-10-01T05:11:00Z`: `26 368` intervalos de 5 minutos.

## 4. El avance

```sql
-- Manual, desde la ruta ya autenticada (§8). La ruta fija los claims del JWT
-- verificado en la misma transacción y pasa el `sub` como alcance:
begin;
select set_config('request.jwt.claims',
                  '{"sub":"3f0c0e0a-…","app_metadata":{"rol":"operador","aeropuerto":"SCL"}}',
                  true);
select public.avanzar_simulacion(
  p_pasos               => 1,
  p_clave_idempotencia  => '0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a',
  p_origen              => 'MANUAL',
  p_alcance             => '3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f',
  p_hasta_utc           => null
);
commit;
```

`datos` tiene **exactamente** los ocho campos de `AGENT.md` §5.5:
`simulacion_id`, `paso`, `reloj_utc`, `estado`, `idempotente`,
`eventos_generados`, `alertas_generadas` y `proximo_paso_utc`. La ruta lo envuelve
en el sobre único; esta función no publica `meta` ni `avisos`.

La firma es `avanzar_simulacion(p_pasos, p_clave_idempotencia, p_origen,
p_alcance, p_hasta_utc)`. Los tres primeros son los de §7.4, en el mismo orden,
así que la llamada posicional del cron sigue siendo válida (sección 8); los dos
últimos son opcionales y existen porque el tope de la llamada y el alcance del
principal no se pueden expresar con los tres originales.

| Regla | Detalle |
|---|---|
| Intervalos de 5 minutos | El reloj avanza hasta `min(reloj + p_pasos × 5 min, fin_utc, hasta_utc)`. |
| Tope, no salto | `p_hasta_utc` solo recorta: con `p_pasos => 1` se avanza un intervalo aunque el tope esté una hora después. |
| Intervalo parcial | Si el tope (o el final) corta a mitad del último intervalo, ese intervalo **cuenta** en `paso` y el reloj queda en el tope. |
| Tope igual al reloj | No hay progreso: se responde el estado actual, con `idempotente: false` y la clave registrada. |
| Tope anterior al reloj | Se rechaza con `LAT02` mientras la simulación siga `EN_CURSO` (el router lo publica como `PETICION_INVALIDA`). |
| `p_pasos` | Entre 1 y 100 000 (≈ 347 días de reloj por llamada); fuera de rango, `22023`. |
| `proximo_paso_utc` | Instante al que llegará el próximo avance, recortado por `fin_utc`; `null` en `TERMINAL`. |
| `TERMINAL` | Al llegar a `fin_utc` se congela: `paso` y `reloj_utc` no cambian, `proximo_paso_utc` es `null` y toda llamada nueva es un no-op idempotente (`idempotente: true`). |

## 5. `eventos_generados` y `alertas_generadas` (campos heredados)

Los dos nombres vienen del contrato de §5.5 y pueden confundir: en **esta**
función **no son filas generadas por el simulador**.

- `eventos_generados` = escaneos `CONFIRMADO` con `fecha_hora_utc` en
  `(reloj_anterior, reloj_nuevo]`.
- `alertas_generadas` = alertas con `fecha_alerta_utc` en ese mismo intervalo.

Son **agregados globales** del intervalo: cuentan filas de toda la tabla, sin
mirar rol ni aeropuerto. No equivalen a la visibilidad de un principal concreto,
porque RLS recorta por rol y por aeropuerto (`operador` ve solo su aeropuerto,
`presentador` no recibe incidencias, `pasajero` solo lo suyo). Al mover el reloj
de `reloj_anterior` a `reloj_nuevo`, lo que gana un operador de `SCL` es el
subconjunto de esas filas que cumplen su política, siempre ≤ el total global: los
dos números responden a preguntas distintas y no deben presentarse como
equivalentes. La función no crea ni modifica filas de la semilla: dos llamadas
con el mismo intervalo darían el mismo total porque el histórico ya estaba
cargado. Una repetición de la misma clave devuelve el `datos` original —con sus
conteos originales— y no recalcula nada.

**En la entrada publicada (ruta y cron) los dos contadores cambian de
significado.** `public.avanzar_simulacion_generador` los reemplaza por las filas
que **esa llamada insertó** (`evento_escaneo` y `alerta` con
`origen_generacion = 'GENERADOR'`, diferencia antes/después en la misma
transacción) y guarda esa respuesta corregida para que la repetición devuelva los
mismos números. Son dos preguntas distintas: los conteos de visibilidad del
intervalo describen el histórico ya cargado; los contadores del generador
describen la operación nueva de la llamada. `api/datos/GENERADOR.md` §8 fija la
definición vigente para la ruta HTTP y el cron.

## 6. Idempotencia, conflicto y concurrencia

| Aspecto | Regla |
|---|---|
| Cerrojo | `pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(simulacion_id))`: una sola transacción mueve el reloj de una simulación. La ruta manual y el cron compiten por el mismo cerrojo. |
| Alcance | `MANUAL` exige el principal autenticado que fija la guarda de la ruta (UUID canónico, minúsculas). `CRON` usa un espacio confiable aparte (`cron`) y **no** acepta un alcance de principal. La misma clave de dos principales, o de un principal y el cron, son registros distintos: la **única** autoridad de deduplicación es esta función (la capa HTTP no deduplica aparte). |
| Repetición | Mismo alcance + misma clave + misma carga ⇒ devuelve el `datos` guardado con `idempotente: true`, sin volver a escribir el reloj. |
| Conflicto | Mismo alcance + clave con **otra** carga ⇒ `LAT01`, determinista; el reloj y el registro previo no cambian. El router lo publica como `CONFLICTO_IDEMPOTENCIA` (409). |
| Carga canónica | `{pasos, hasta_utc}` como `jsonb` normalizado (`hasta_utc` en UTC). La huella es su SHA-256; se guardan la huella y la carga. |
| Terminal | El no-op terminal **también** registra su clave: así una carga distinta con la misma clave sigue siendo conflicto. |
| Atomicidad | Reloj, registro de idempotencia y respuesta se confirman en la misma transacción. Si algo falla, no queda reloj movido ni clave ocupada. |

## 7. Roles y privilegios

| Rol | Puede | No puede |
|---|---|---|
| `api_app` (API, §8) | `execute` de `avanzar_simulacion_generador` **solo** con contexto de operador verificado (ver abajo) | `CRON`, `inicializar_simulacion`, `select`/`insert`/`update`/`delete` sobre las dos tablas |
| `service_role` (importador y cron) | `execute` de ambas funciones (los privilegios de tabla del proyecto siguen ahí, pero RLS sin políticas no devuelve filas) | nada de lo que la migración concede |
| dueño de las migraciones | todo: inicializa y ejecuta el cron local | — |
| `anon`, `authenticated`, `PUBLIC` | nada: se revoca explícitamente sobre estos objetos, incluidas las concesiones por defecto del proyecto para objetos nuevos | ejecutar las funciones o leer las tablas |

### Identidad de sesión y contexto autorizado

`p_origen` lo elige quien llama, así que **no autoriza nada por sí solo**. La
función separa dos fronteras:

- **`CRON` exige una identidad de sesión confiable.** La comprobación está en
  `public.sesion_confiable()` y usa `session_user` —el rol de login real, que ni
  `SET ROLE` ni una función `security definer` cambian— comparado con el dueño de
  las migraciones, un superusuario o un miembro de `service_role`. **No** usa
  `current_user` (dentro del definer es el dueño, así que compararlo consigo
  mismo no distingue a nadie) ni los claims (los fija la propia sesión, de modo
  que un login del API podría escribirlos). Un login miembro de `api_app` es
  rechazado con `42501` aunque llame con `p_origen => 'CRON'` y con claims de
  operador impecables.
- **`MANUAL` exige el contexto de operador ya verificado por la ruta**, el mismo
  límite de confianza que usan las políticas RLS: `app_metadata.rol = operador`,
  `app_metadata.aeropuerto` en `SCL`/`LIM`, `sub` presente y `p_alcance` igual a
  ese `sub`. Sin eso, `42501`. El API no puede declararse planificador, pero sí
  avanzar manualmente en nombre del operador autenticado.

Ambas comprobaciones corren **antes** del cerrojo y de cualquier lectura o
escritura del reloj: un rechazo no mueve el reloj, no crea asociación de
idempotencia y no consume la clave (la misma clave vuelve a ejecutar cuando el
contexto sí es válido). La guarda del inicializador es además defensa en
profundidad: aunque una concesión equivocada diera `EXECUTE` al API, la sesión no
inicializa.

Ambas funciones son `security definer` del rol de migraciones con
`search_path = pg_catalog, public, interno` fijo: el llamador no necesita
privilegios de tabla y un `search_path` ajeno no cambia a qué objetos apuntan.
RLS queda activa en las dos tablas nuevas y **sin políticas**: el API solo entra
por la función, nunca por SQL directo. Las revocaciones se hacen sobre estos
objetos concretos, sin tocar los `ALTER DEFAULT PRIVILEGES` ni los privilegios de
objetos ajenos al piloto.

## 8. HTTP y cron (implementados sobre la entrada de generación)

**HTTP (T13).** La ruta `POST /api/v1/simulacion/avanzar` valida el `Idempotency-Key`
(UUID v4, §4.2), resuelve el principal en la guarda de privilegio y llama a la
**entrada de generación** con el mismo contrato de parámetros:

```sql
select public.avanzar_simulacion_generador(
  p_pasos              => :pasos,
  p_clave_idempotencia => :idempotency_key,
  p_origen             => 'MANUAL',
  p_alcance            => :sub_del_jwt,
  p_hasta_utc          => :hasta_utc
);
```

Antes de llamar, la ruta fija `request.jwt.claims` con el JWT ya verificado (§8);
sin eso la función responde `42501`, igual que las políticas RLS. Traduce
`LAT01` → `CONFLICTO_IDEMPOTENCIA` (409), `LAT02` y `22023` →
`PETICION_INVALIDA` (400), `42501` → `SIN_PERMISO` (403), y
`LAT03`/`LAT04`/`LAT05`/`LAT06` → error de servidor (la simulación debe estar
inicializada y con semilla antes de atender).

**Cron (T14).** `008_cron.sql` agenda **esa misma entrada** con su espacio de
idempotencia (`CRON`, alcance `cron`), clave UTC de minuto e identidad de
planificador confiable (el rol que agenda `pg_cron`, el dueño de las migraciones
o un miembro de `service_role`), nunca el login compartido del API. La agenda se
aplica **después** de `010_generador.sql`, que instala la función agendada;
sin ella `008` falla cerrada con `LAT06`. Un trabajo agendado con el login del
API falla con `42501` y no mueve el reloj:

```sql
select public.avanzar_simulacion_generador(
  1,
  'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'),
  'CRON'
);
```

`004` no agenda nada: no hay `pg_cron`, ni job, ni disparador en esta migración.
La agenda vive completa en `008_cron.sql` (`api/datos/CRON.md`) y la generación
viva en `010_generador.sql` (`api/datos/GENERADOR.md`).

## 9. Códigos propios

| SQLSTATE | Significado | Qué hace el futuro router |
|---|---|---|
| `LAT01` | Conflicto de idempotencia: la clave ya se usó con otra carga | `CONFLICTO_IDEMPOTENCIA` (409) |
| `LAT02` | `hasta_utc` anterior al reloj de una simulación `EN_CURSO` | `PETICION_INVALIDA` (400) |
| `LAT03` | La simulación no está inicializada | error de servidor: falta `inicializar_simulacion()` |
| `LAT04` | La simulación ya está inicializada | error de servidor / operación rechazada |
| `LAT05` | Semilla ausente o vacía, o ventana sin pasos | error de servidor: falta cargar la semilla |
| `LAT06` | Falta la semilla mínima del generador vivo (`nodo`, `conexion` disponibles o `vuelo` semilla) | error de servidor: falta cargar `datasets/busqueda` y la semilla de vuelos |
| `22023` | Argumento fuera de rango (origen, alcance, `p_pasos`, clave) | `PETICION_INVALIDA` (400) |
| `42501` | Sin identidad de planificador para `CRON`, sin contexto de operador verificado para `MANUAL`, o inicialización desde una sesión no confiable | `SIN_PERMISO` (403) |

## 10. Pruebas

```bash
python3 -m unittest discover -s api/pruebas/simulacion_db -v
python3 -m unittest discover -s api/pruebas/simulacion_http -v
python3 -m unittest discover -s api/pruebas/cron_db -v
```

`simulacion_http` prueba la ruta publicada de punta a punta: un avance manual
inserta filas nuevas, sus contadores igualan las filas insertadas y la semilla no
cambia; `cron_db` prueba que la corrida del planificador (la misma entrada)
también crece la operación. La semilla y los contadores del generador se fijan
en `api/pruebas/generador_db`.

Levantan un Postgres 16 desechable en Docker (`--network none`, sin puertos, sin
credenciales) con dos bases: la del escenario completo (`001`–`004`, semilla
real) y una de referencia sin `004`, para el diferencial de regresión. Se omiten
con motivo explícito si no hay Docker o la imagen local, y nunca escriben en el
árbol de trabajo.
