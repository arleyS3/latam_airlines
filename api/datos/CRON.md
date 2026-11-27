# `api/datos/CRON.md` · agenda del avance de simulación con `pg_cron`

Uso y contrato de `api/migraciones/008_cron.sql`, la rebanada **T14** de
`odd/tasks/backend-equipaje.md` (spec **S8**) y la norma de `AGENT.md` §7.4 y §8.

Esta unidad **solo agenda**. No simula, no redefine el avance y no publica
ninguna ruta: el trabajo de `pg_cron` ejecuta la **misma** entrada que el avance
manual (`T13`, `POST /api/v1/simulacion/avanzar`),
`public.avanzar_simulacion_generador(...)` de `api/migraciones/010_generador.sql`,
que delega el reloj de demostración en `public.avanzar_simulacion(...)` de
`004_simulacion.sql` y materializa la ventana viva. Cada corrida agendada, por
tanto, **inserta** operaciones nuevas además de mover el reloj. Tampoco escribe
la semilla ni `interno.verdad_simulacion`.

## 1. Objetos que instala

| Objeto | Qué es |
|---|---|
| `public.activar_cron_simulacion()` | **Activación explícita** del trabajo. Exige identidad confiable y simulación inicializada; es idempotente por nombre y devuelve el trabajo resultante. |
| `public.cron_identidad_confiable(p_rol text)` | Evalúa una **identidad de trabajo** (`cron.job.username`) con la frontera de `public.sesion_confiable()` y además rechaza el login del API. Solo la usa la activación. |
| Trabajo `latam-avanzar-simulacion` | Fila de `cron.job` que crea la activación: agenda `*/5 * * * *`, base de `cron.database_name`, identidad del rol de migraciones. No existe hasta que se activa. |

`008` **no agenda nada al aplicarse**: crear el trabajo es una decisión
operativa explícita (`activar_cron_simulacion()`), no un efecto de migrar.

## 2. Orden de aplicación

```bash
# 1. Cadena completa: 001–007 y 009 van antes que 010 (la entrada de generación).
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/004_simulacion.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/005_puntaje_riesgo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/006_consultas.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/007_publicacion_riesgo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/009_consulta_fuente_opcional.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/010_generador.sql

# 2. La agenda, después de 010: llama a la entrada que instala 010.
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql

# 3. Resto de la cadena, después de 008: 014 reutiliza la guarda de identidad de
#    008 y 015 reemplaza la función de generación de 010.
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/011_decision_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/012_metricas_modelo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/013_perfil_vuelo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/014_operador_asignacion.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/015_detector_alertas.sql

# 4. Semilla e inicialización del reloj (T13), antes de activar.
python api/datos/importar.py --directorio datasets --incluir-alertas
psql "$DATABASE_URL_LOCAL" -c 'select public.inicializar_simulacion();'

# 5. Activación explícita de las tres agendas (cada una con su función).
psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_simulacion();'
psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_deteccion();'
psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_asignacion();'
```

Cada migración se aplica una sola vez, en su propia transacción. Reaplicar
`008_cron.sql` es seguro: reemplaza sus dos funciones y **no** agenda nada, así
que no duplica trabajos. La activación es la que agenda.

> **Aviso de orden: el número no es el orden de despliegue.** `008` depende de
> `010`, aunque su número sea menor: la sentencia agendada llama a
> `public.avanzar_simulacion_generador(...)`, que instala `010_generador.sql`. Por
> eso la cadena se aplica `001`–`007`, `009`, `010`, **después** `008` y al final
> `011`–`015`. Aplicar `008` antes de `010` falla cerrada con `LAT06` y no deja
> objetos; `014` necesita la guarda de identidad de `008` y `015` reemplaza la
> función de `010`, así que tampoco pueden adelantarse. El despliegue sigue este
> orden documentado, **no** el orden léxico (alfabético o numérico) de los
> nombres de archivo.

> **Esta página cubre la agenda del avance.** El proyecto tiene **tres** trabajos
> de cinco minutos UTC, desfasados a propósito: `latam-avanzar-simulacion`
> (`008`, `*/5 * * * *`, minutos 0, 5, 10…), `latam-detectar-alertas` (`015`,
> `2-59/5 * * * *`, minutos 2, 7, 12…) y `latam-asignar-alertas` (`014`,
> `1-59/5 * * * *`, minutos 1, 6, 11…). Cada uno se activa con su propia función
> (`activar_cron_simulacion`, `activar_cron_deteccion`,
> `activar_cron_asignacion`) y ninguna reescribe a las otras dos; el runbook
> `api/datos/APLICACION.md` §4 documenta las tres activaciones y su verificación.

## 3. Requisitos de despliegue (Railway + Supabase)

| Requisito | Detalle |
|---|---|
| `pg_cron` habilitado | La extensión debe existir en la base del proyecto (Supabase la trae preinstalada; se habilita desde el panel). Sin ella, `008_cron.sql` falla cerrada con `LAT06` y no deja objetos. |
| Entrada de generación aplicada | La agenda llama a `public.avanzar_simulacion_generador(...)`, que instala `010_generador.sql`. Aplica `010` **antes** de `008`: sin esa función la migración falla cerrada con `LAT06` y no deja objetos (§2). |
| `cron.database_name` | `pg_cron` solo ejecuta los trabajos de la base configurada en `cron.database_name` (por defecto `postgres`), y el propio pg_cron impide crear la extensión en otra base. Aplica `008` y activa **en esa base**. |
| `cron.timezone` | La agenda `*/5 * * * *` se interpreta en `cron.timezone`; el despliegue fija `UTC` (`cron.timezone = 'UTC'`, equivalente a su valor por defecto `GMT`). La **clave** de idempotencia se calcula siempre en UTC explícito, así que no depende de esta zona. |
| Identidad de la activación | Solo el rol de migraciones (dueño de las funciones), un superusuario o `service_role`. El proceso web **nunca** activa: usa `api_app` detrás del login compartido `authenticator`, y ambos quedan rechazados (privilegio revocado y guarda de identidad). |
| Identidad del trabajo | `pg_cron` ejecuta el trabajo con el rol que lo agendó. Al agendar desde la función `security definer`, el trabajo queda a nombre del rol de migraciones (o de `service_role` si es quien activa): **nunca** `authenticator`, `api_app`, `anon` ni `authenticated`. |
| Trabajo previo con **otra** identidad | `cron.job` es único por `(jobname, username)` (índice `jobname_username_uniq` de pg_cron 1.6.4): un trabajo con el nombre pactado agendado a mano con otra identidad **no** se adopta ni se reescribe. `cron.schedule` agrega una segunda fila con la identidad del dueño, la verificación de unicidad cuenta dos y la activación falla cerrada con `LAT07`, que revierte la fila propia y deja el trabajo ajeno intacto. Recuperación: `select cron.unschedule(<jobid>);` **por `jobid`**, ejecutado por su `username` o por un superusuario, y volver a activar (ver §7). |
| Privilegios sobre `cron` | El rol de migraciones necesita los privilegios que Supabase concede por defecto sobre el esquema `cron` (`usage`, `execute` de `cron.schedule`/`cron.alter_job`/`cron.unschedule`, `select` de `cron.job`). No hace falta ningún `grant` adicional desde el repositorio. |
| Semilla e inicialización | Sin `public.inicializar_simulacion()` la activación responde `LAT03` y **no** agenda: el trabajo no puede quedar corriendo sobre una base vacía. |
| Reintentos | `pg_cron` no reintenta por sí mismo; una corrida fallida queda en `cron.job_run_details` con su `status`. La siguiente corrida usa otra clave de minuto y vuelve a intentar el avance. |

## 4. El trabajo agendado

La única sentencia agendada es:

```sql
select public.avanzar_simulacion_generador(1, 'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')
```

| Regla | Detalle |
|---|---|
| Misma entrada | Es la de `010_generador.sql`: `1` paso, origen `CRON`. La función delega el reloj de demostración en `public.avanzar_simulacion` de `004` y materializa la ventana viva; es la **misma** entrada que usa el avance manual con origen `MANUAL`. No hay lógica duplicada en SQL ni en el planificador. |
| Crecimiento | Una corrida agendada **inserta** operación: la franja viva de 5 minutos añade vuelos, maletas, escaneos, incidencias, casos y alertas con `origen_generacion = 'GENERADOR'` (ver `api/datos/GENERADOR.md` §5 y §8). No es un no-op de solo lectura: el panel también crece por el cron. |
| Espacio de idempotencia | `004` sigue siendo la autoridad de la clave por `(simulación, origen, alcance, clave)`; el cron usa `alcance = 'cron'`, separado del de cada operador. El manual y el cron se serializan con el mismo `pg_advisory_xact_lock`. |
| Clave UTC | `cron:YYYYMMDDHH24MI` con `now() at time zone 'utc'`: la misma llamada dentro del mismo minuto es un no-op idempotente —no mueve el reloj ni genera filas—, así que un reintento del planificador no avanza dos veces. |
| Intervalo | Un avance de 5 minutos por corrida: con una clave de minuto nueva se materializa la franja correspondiente y se inserta su operación. `TERMINAL` congela el reloj de demostración y la generación viva **sigue**; repetir la misma clave no genera nada. |
| Nombre | `latam-avanzar-simulacion`. `cron.schedule` hace *upsert* por `(jobname, username)`: repetir la activación actualiza el mismo `jobid`. Un trabajo previo del mismo nombre con **otra** identidad no se reescribe: la activación falla cerrada con `LAT07` (§3). |

## 5. Activación, idempotencia y verificación

```sql
select public.activar_cron_simulacion();
```

Devuelve, cuando todo quedó bien:

```json
{
  "trabajo": "latam-avanzar-simulacion",
  "jobid": 1,
  "agenda": "*/5 * * * *",
  "base": "postgres",
  "usuario": "postgres",
  "activo": true,
  "creado": true,
  "funcion": "public.avanzar_simulacion_generador",
  "comando": "select public.avanzar_simulacion_generador(1, 'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')"
}
```

`creado` es `true` solo la primera vez; en las siguientes es `false` y el
`jobid` no cambia. La activación, en orden:

1. exige una **identidad de sesión confiable** (`42501` si no);
2. exige `pg_cron` y la entrada de generación de `010` (`LAT06` si falta
   alguna de las dos);
3. exige la **simulación inicializada** (`LAT03` si no) — antes de agendar;
4. toma un cerrojo de agenda y hace *upsert* del trabajo por
   `(jobname, username)`;
5. verifica que quedó **un solo** trabajo con ese nombre, con la agenda, el
   comando, la base actual y una identidad confiable (`LAT07` si algo no cuadra)
   y revierte todo si no: no queda un trabajo nuevo a medias. Si el nombre ya lo
   tenía un trabajo de **otra** identidad, la activación **no** lo reescribe: se
   revierte con `LAT07` y ese trabajo ajeno sigue como estaba (§3 y §7).

Verificación operativa (solo lectura):

```sql
-- Identidad, agenda, base y comando del trabajo.
select jobid, jobname, schedule, database, username, active, command from cron.job;

-- Últimas corridas reales del planificador (éxito o fallo).
select jobid, runid, status, return_message, start_time, end_time
  from cron.job_run_details
 order by runid desc
 limit 20;

-- Efecto del cron en el espacio de idempotencia del planificador.
select origen, alcance, clave_idempotencia, ejecutado_en, respuesta
  from public.simulacion_ejecucion
 where origen = 'CRON'
 order by ejecucion_id desc
 limit 20;
```

Para desactivar la agenda (operación manual, base desechable o mantenimiento):

```sql
select cron.unschedule('latam-avanzar-simulacion');
```

`unschedule('<nombre>')` solo alcanza la fila de la identidad que lo ejecuta. Si
el trabajo lo agendó **otra** identidad, hay que desagendarlo por `jobid`:

```sql
select jobid, jobname, username from cron.job where jobname = 'latam-avanzar-simulacion';
select cron.unschedule(<jobid>);  -- como su username o como superusuario
```

Un rol sin privilegios ni siquiera ve el `jobid` ajeno (`cron.job` tiene RLS
`username = current_user`); el rol de migraciones del proyecto sí, porque tiene
`BYPASSRLS`. Por eso la activación cuenta el trabajo ajeno y falla cerrada en
lugar de dejarlo invisible.

## 6. Roles y privilegios

| Rol | Puede | No puede |
|---|---|---|
| rol de migraciones / `service_role` | `execute` de `activar_cron_simulacion()`, agendar y desagendar | — |
| `api_app` (proceso web) | nada sobre la agenda; su avance es el `MANUAL` de 004 | `execute` de la activación, agendar, cambiar el trabajo |
| `authenticator` (login compartido de PostgREST) | nada: no agenda | activar, agendar; un trabajo suyo fallaría con `42501` |
| `anon`, `authenticated`, `PUBLIC` | nada: `revoke` explícito sobre los objetos nuevos | ejecutar la activación o el helper de identidad |

`cron_identidad_confiable(p_rol)` acepta superusuarios, el dueño de las
migraciones y miembros de `service_role`, y rechaza los logins compartidos del
API: `api_app`, `authenticator`, `anon` y `authenticated`. No exige "no ser
miembro de `api_app`": en Supabase el rol de migraciones pertenece a muchos
roles (incluido `api_app`) y esa membresía no lo convierte en el login del
proceso web. La activación usa este helper para comprobar la identidad con la
que `pg_cron` ejecutará el trabajo.

## 7. Códigos propios

| SQLSTATE | Significado | Qué hace el operador |
|---|---|---|
| `LAT03` | La simulación no está inicializada: no se agenda nada | Cargar la semilla e `inicializar_simulacion()`; volver a activar |
| `LAT06` | `pg_cron` no está disponible en esta base, o falta la entrada de generación de `010` | Habilitar `pg_cron` en la base de `cron.database_name`, aplicar `010` después de `004` y **antes** de `008`, y volver a aplicar `008` |
| `LAT07` | La activación no dejó un único trabajo con la agenda, la base y la identidad esperadas, o el nombre ya lo tenía un trabajo de **otra** identidad (no se reescribe: falla cerrada) | Revisar `cron.job`; si el trabajo lo agendó otra identidad, `select cron.unschedule(<jobid>)` **por `jobid`** como su `username` o como superusuario (`unschedule('<nombre>')` solo alcanza la fila propia) y reactivar desde una sesión de migraciones |
| `42501` | La sesión que activa no es confiable | Activar con el rol de migraciones o `service_role`, nunca con el login del API |

## 8. Separación del API y del manual

- El proceso web (`api_app` detrás de `authenticator`) **no** toca `pg_cron`:
  no tiene privilegios sobre la agenda y la guarda de identidad lo rechazaría.
- El avance manual (`POST /api/v1/simulacion/avanzar`, T13) y el cron entran por
  la **misma** entrada de generación (`public.avanzar_simulacion_generador`,
  `010`), con `p_origen` distinto (`MANUAL` / `CRON`) y espacios de idempotencia
  distintos. No hay un segundo camino de avance ni una segunda función que
  inserte operación.
- Un trabajo agendado por error con el login del API no avanza el reloj: la
  función responde `42501` (identidad de sesión no confiable) y la corrida queda
  registrada como fallo en `cron.job_run_details`.

## 9. Pruebas

```bash
python3 -m unittest discover -s api/pruebas/cron_db -v
```

Qué cubre:

- **Contrato estático** (siempre corre): nombre del trabajo, agenda
  `*/5 * * * *`, comando exacto con clave UTC y origen `CRON` que nombra la
  entrada de generación de `010`, ausencia de una segunda definición del avance,
  activación explícita con guardas y `revoke` sobre `api_app`, desenlace
  documentado del trabajo de **otra** identidad (fallo cerrado con `LAT07` y
  recuperación por `jobid`, no un reagendamiento con la identidad del dueño) y la
  documentación de esta página.
- **Planificador real** (se omite con motivo explícito si no hay Docker o la
  imagen local): levanta la imagen local de Supabase para Postgres 17
  (`public.ecr.aws/supabase/postgres:17.11.0.006`, con `pg_cron` 1.6.4
  preinstalado) en un contenedor `--network none --rm`, sin descargas, y
  comprueba: la migración no agenda nada; la activación exige la inicialización
  (`LAT03`) y la identidad confiable (`42501`); repetirla no duplica el trabajo;
  la identidad de `cron.job.username` es confiable y no es el login compartido
  del API; un trabajo previo del mismo nombre con otra identidad hace fallar la
  activación (`LAT07`) y queda intacto como única fila; la clave de idempotencia
  no depende del `TimeZone` de la sesión (UTC explícito); el API no tiene
  privilegio de activación; la migración falla cerrada sin `pg_cron` (`LAT06`,
  sin dejar objetos); el manual y el cron comparten la misma entrada; y,
  acercando **solo en la base desechable** la agenda del mismo `jobid` a un
  minuto, se observa una **corrida real del planificador** que mueve el reloj un
  intervalo, **inserta** operación generada (escaneos y maletas nuevas, con la
  semilla intacta), escribe la clave del minuto UTC y deja la agenda restaurada
  en `*/5 * * * *`.

La prueba no escribe en el árbol de trabajo. Si Docker o la imagen local no
estuvieran disponibles, el comando anterior **no falla: se omiten** las 13
comprobaciones del planificador con motivo explícito (y el contrato estático de
8 sigue corriendo), así que las comprobaciones del planificador quedan como
deuda verificable: este repositorio no sustituye una corrida real por una
simulada.

## 10. Costuras futuras (no implementadas aquí)

- Un panel operativo de la agenda (estado del trabajo y últimas corridas) no
  forma parte de esta unidad: `cron.job` y `cron.job_run_details` no se exponen
  por el API.
- Si el proyecto cambia de base (`cron.database_name`), hay que desagendar en la
  base anterior y reactivar en la nueva; la activación falla cerrada (`LAT07`) si
  el trabajo queda en otra base.
