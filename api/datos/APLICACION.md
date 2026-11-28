# `api/datos/APLICACION.md` · runbook de aplicación en el proyecto Supabase

## Atajo: dos comandos, los ejecuta la persona

Los pasos de §2 (esquema) y de §3–§4 (datos y agenda) están envueltos en dos
scripts. **Los ejecuta una persona con sus propias credenciales**: el agente no
abre conexión ni maneja ningún DSN.

```bash
# 1) Las 18 migraciones, en el orden de §2 (una sesión de psql por archivo).
APLICAR_DSN='<dsn del rol confiable>' api/datos/aplicar_esquema.sh

# 2) Semilla, riesgo, perfiles por vuelo y agenda, en el orden de §3 y §4.
export PUNTAJE_RIESGO_DSN='<dsn del rol confiable>'
export PERFIL_VUELO_DSN='<dsn del rol confiable>'
api/datos/aplicar_datos.sh
```

Ambos leen los DSN **solo** del entorno (nunca por argumentos), no los imprimen
ni en la salida ni en los errores, se detienen en el primer fallo nombrando el
archivo o el comando que falló, y admiten `--seco` (imprime el plan y no cambia
nada) y `--ayuda`. Repetirlos es seguro: cada paso es idempotente. Quedan a mano
dos pasos que estos scripts no encadenan: aprovisionar las identidades de la
demostración (§3.6, `usuarios.py --sembrar` y `titulares.py`) e inicializar el
reloj de la demostración (§3.5,
`select public.inicializar_simulacion();`), sin el cual la agenda responde
`LAT03` y no se crea. Este documento sigue siendo la referencia de cada paso y
de lo que hay que comprobar.

Procedimiento operativo para dejar el backend del piloto **funcionando en un
proyecto Supabase real**, paso por paso y sin leer código. Lo ejecuta una
persona con acceso al panel del proyecto y a una terminal con `psql`; los
archivos de este repositorio se aplican tal cual están commiteados.

Este documento no cambia rutas, contratos, migraciones ni código: ordena en una
secuencia ejecutable lo que ya fijan `api/datos/DESPLIEGUE.md` (§1, §2 y §3),
`api/datos/CRON.md` (§2 a §5 y §7), `api/datos/GENERADOR.md` (§2, §4 y §9),
`api/datos/RIESGO.md` (§2 y §6), `api/datos/CONSULTAS.md` (§2),
`api/datos/USUARIOS.md` (§1, §3 a §5 y §7) y las cabeceras de
`api/migraciones/*.sql`.

Reglas de esta página:

- **Ningún secreto se escribe aquí.** Los DSN, contraseñas, JWT y claves de
  proveedor viven en el panel del proyecto y en el entorno de la terminal; en
  este archivo solo aparecen **nombres de variables**.
- **Dos credenciales distintas, siempre.** El servicio web conecta con un login
  **no privilegiado** que hereda `api_app`; las migraciones y los cargadores
  offline conectan con el **rol confiable** (dueño de las migraciones o
  miembro de `service_role`). Mezclarlas es el error que más veces rompe un
  despliegue (§0.2).
- Cada comando se ejecuta **en el orden en que aparece**. Si un paso falla, se
  detiene la secuencia y se corrigen las precondiciones antes de seguir: ninguna
  migración deja estado a medias, pero la cadena tampoco continúa sola.

---

## 0. Antes de empezar: variables de la sesión

### 0.1 Los dos DSN

| Variable | Qué credencial lleva | Dónde se define |
|---|---|---|
| `DSN_CONFIABLE` | **rol confiable**: el dueño de las migraciones (el rol con el que el panel aplica DDL) o un miembro de `service_role` | solo en la terminal del operador |
| `DATABASE_URL` | **login no privilegiado** miembro de `api_app` | panel de Railway (servicio web) |
| `DATABASE_URL` (en la terminal del operador, pasos 3.1 y 3.3) | el mismo `DSN_CONFIABLE` en 3.1; en 3.3, el **login no privilegiado del servicio**, para que la guarda del publicador pueda comparar destinos | se exporta y se cierra la terminal al terminar |
| `PUNTAJE_RIESGO_DSN` | rol confiable | terminal, solo para el paso 3.2 |
| `PERFIL_VUELO_DSN` | rol confiable | terminal, solo para el paso 3.3 |
| `API` | URL pública del servicio (`https://…`) | terminal |
| `SUPABASE_ANON_KEY` | clave **pública** del proyecto (la del navegador, no un secreto de servicio) | terminal |
| `SUPABASE_URL` | origen `https` del proyecto (el mismo que usa el servicio) | terminal |

```bash
export DSN_CONFIABLE='...'          # rol confiable
export API='https://<servicio>'     # URL pública del servicio
export SUPABASE_URL='https://<ref>.supabase.co'
export SUPABASE_ANON_KEY='...'      # clave pública del proyecto
```

### 0.2 Por qué el servicio y los cargadores no comparten credencial

- El pool del servicio (`app/db/pool.py`) abre cada conexión con una **guarda de
  privilegio** que exige, en la misma sentencia: `pg_has_role(current_user,
  'api_app', 'USAGE')`; que ni `current_user` ni `session_user` sean
  superusuario o `BYPASSRLS`; que no haya membresía en `service_role`,
  `pg_read_all_data` ni `pg_write_all_data`; `row_security = on`; RLS activa en
  `equipaje`, `evento_escaneo` e `incidencia`; y que el login no sea dueño de
  esas tablas. Si el DSN no cumple, la ruta responde `503
  DEPENDENCIA_NO_DISPONIBLE` **a propósito**: es un fallo cerrado, no un bug.
- Por eso el `DATABASE_URL` del servicio **jamás** puede ser el rol confiable,
  y el `DSN_CONFIABLE` **jamás** se publica en Railway.
- Los cargadores offline sí necesitan el rol confiable: escriben tablas que
  `api_app` no puede tocar (`puntaje_riesgo`, `metricas_modelo`,
  `interno.perfil_vuelo`, `lote_importacion` y `operador`, que aprovisiona
  `api/datos/usuarios.py`).

### 0.3 Conexión para aplicar DDL

Aplica las migraciones con la **conexión directa o de sesión** del proyecto, no
con el pooler en modo transacción: `CREATE ROLE`, `CREATE SCHEMA` y los `DO`
anidados necesitan una sesión real, y el pooler de transacción reutiliza
sesiones entre clientes. El servicio sí puede usar el pooler.

Verificación de que la sesión es la correcta:

```sql
select current_user, session_user, current_database();
```

Esperado: el rol del panel (dueño del proyecto) y la base del API. Si el rol es
`authenticator`, `api_app`, `anon` o `authenticated`, **detente**: esa sesión no
puede aplicar la cadena.

---

## 1. Precondiciones en el proyecto Supabase

### 1.1 Habilitar `pg_cron` desde Integrations

1. Panel del proyecto → **Integrations** (`Database` → *Cron*) → **Enable**.
2. Vuelve a la terminal y comprueba, en la base del API:

```sql
-- a) La extensión existe en ESTA base.
select extname, extversion from pg_extension where extname = 'pg_cron';

-- b) La base y la zona del planificador son las del API.
select name, setting from pg_settings where name like 'cron.%';
select current_database();
```

Resultados esperados:

| Comprobación | Esperado | Si no coincide |
|---|---|---|
| `pg_extension` | una fila `pg_cron` (1.6.x) | la habilitación no se aplicó a esta base: repetir el paso 1 en el proyecto correcto |
| `cron.database_name` | **igual** a `current_database()` | `008_cron.sql` fallará cerrada con `LAT06` y, aunque no fallara, el trabajo correría en otra base: **detente y corrige la configuración del proyecto** |
| `cron.timezone` | `UTC` (o su equivalente por defecto `GMT`) | la agenda `*/5 * * * *` se interpretaría en otra zona; corrígela en la configuración del proyecto antes de seguir |
| `pg_settings` sin filas `cron.*` | la extensión no registró sus parámetros: verifica la configuración en el panel | no apliques `008` a ciegas |

`cron.database_name` y `cron.timezone` son parámetros de configuración del
servidor: **no se cambian con `SET` desde `psql`** ni quedan guardados por una
migración. Se fijan en el proyecto.

La clave de idempotencia del cron se calcula siempre en UTC explícito
(`now() at time zone 'utc'`), así que `cron.timezone` no altera esa clave; solo
decide **cuándo** se dispara la agenda.

### 1.2 Crear el login no privilegiado que hereda `api_app`

`api_app` es el rol de privilegios del API: `001_esquema.sql` lo crea como
`nologin` y el resto de las migraciones le conceden o le revocan capacidades
sobre él. El servicio **no** conecta como `api_app`: conecta con un login
propio que es **miembro** de `api_app`.

```sql
-- Ejecutar con el rol confiable (el mismo que aplicará las migraciones).
-- Si `api_app` aún no existe, este bloque lo crea idéntico a 001_esquema.sql.
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'api_app') then
        execute 'create role api_app nologin';
    end if;
end
$$;

-- Un login por entorno/servicio. Sin privilegios, solo miembro de api_app.
create role latam_api login in role api_app;

-- La contraseña se fija de forma interactiva: no queda en el historial ni en
-- este documento.
\password latam_api
```

Comprobación (los cinco atributos importan):

```sql
select r.rolname,
       r.rolcanlogin,
       r.rolinherit,
       r.rolsuper,
       r.rolbypassrls,
       pg_has_role('latam_api', 'api_app', 'MEMBER') as miembro_api_app,
       pg_has_role('latam_api', 'api_app', 'USAGE')  as usa_privilegios
  from pg_roles r
 where r.rolname in ('api_app', 'latam_api')
 order by 1;
```

Esperado:

| `rolname` | `rolcanlogin` | `rolinherit` | `rolsuper` | `rolbypassrls` | `miembro_api_app` | `usa_privilegios` |
|---|---|---|---|---|---|---|
| `api_app` | `false` | `true` | `false` | `false` | `false` | `false` |
| `latam_api` | `true` | `true` | `false` | `false` | `true` | `true` |

`USAGE` (y no `MEMBER`) es la comprobación que hace la guarda del pool: una
membresía `NOINHERIT` no habilita nada sin `SET ROLE`, y esa conexión no puede
leer con las políticas del API.

Lo que **no** se hace, y por qué:

| No hagas | Efecto |
|---|---|
| crear `latam_api` con `superuser`, `bypassrls`, `noinherit` | la guarda del pool falla cerrada y todas las rutas de datos responden `503` |
| añadir el login a `service_role`, `pg_read_all_data` o `pg_write_all_data` | idem: son membresías administrativas que se saltan los controles |
| usar `api_app` como login (`alter role api_app login password …`) | rompe la frontera de confianza y la rotación de credenciales (§1.3) |
| reutilizar el rol del panel como `DATABASE_URL` | idem, además de que ese rol es el propietario de las tablas |

### 1.3 Por qué `api_app` debe seguir siendo `nologin`

1. **Es un ancla de privilegios, no una identidad.** `api_app` acumula los
   `GRANT`/`REVOKE` de todas las migraciones y es el rol al que apuntan las
   políticas. Que no pueda iniciar sesión obliga a que cada acceso pase por una
   membresía **explícita** (`create role … in role api_app`), que es el único
   punto que hay que auditar cuando se pregunta «¿quién puede usar el API?».
2. **Rotación sin tocar permisos.** Rotar o revocar una credencial es
   `\password`/`alter role latam_api nopassword` sobre el login. Si `api_app`
   fuera el login, cada rotación obligaría a re-emitir concesiones y cada
   revocación por entorno dejaría el mismo rol compartido para todos.
3. **La confianza de la base se decide por `session_user`, y `api_app` está
   excluido a propósito.** `public.sesion_confiable()` (usada por
   `inicializar_simulacion`, `avanzar_simulacion` y `activar_cron_simulacion`)
   solo confía en el dueño de las migraciones, un superusuario o un miembro de
   `service_role`; `public.cron_identidad_confiable(text)` rechaza de forma
   explícita `api_app`, `authenticator`, `anon` y `authenticated`. Que `api_app`
   no pueda iniciar sesión impide el atajo «entro como api_app, que ya es el rol
   del API» y mantiene la credencial web estructuralmente fuera de la banda de
   confianza.
4. **Un login, un entorno.** Con un login por despliegue se puede cortar el
   acceso de un entorno concreto (paso 6.3) sin tocar políticas, concesiones ni
   datos.

---

## 2. Orden exacto de las migraciones

**Aviso: el orden no es el del número del archivo.** `008_cron.sql` agenda una
sentencia que llama a `public.avanzar_simulacion_generador(...)`, y esa función
la instala `010_generador.sql`. Por eso `010` va **antes** que `008`. Aplicar
`008` antes de `010` falla cerrada con `LAT06` y no deja objetos; aplicar la
cadena en orden alfabético o numérico deja la agenda apuntando a una función
inexistente o directamente rompe el despliegue.

Las últimas incorporaciones van **al final**, después de `013`, y su posición
la fija la dependencia, no el número: `014_operador_asignacion.sql`
reutiliza `public.cron_identidad_confiable(text)` de `008`,
`015_detector_alertas.sql` reemplaza la función de generación de `010` y necesita
las alertas y decisiones de `011` para que una decisión libere cupo,
`016_nombre_zona.sql` cierra el bloque de funciones con la que se apoya en
`seguridad.equipaje_visible(text)` y `seguridad.corte_utc()` de `002`, y
`017_documento_conocimiento.sql` muda el catálogo del Copiloto del archivo a la
tabla y **no** usa objetos de `002`…`016`, y `018_verdad_simulacion.sql`
**cierra la cadena**: reemplaza otra vez la función de generación de `015` para
que escriba la verdad del simulador y rellena la de lo ya fabricado
(`GENERADOR.md` §14). Aplicar `014` antes de `008`, `015` antes de `010` o `018`
antes de `015` falla cerrada con `LAT06`. `019_riesgo_simulacion.sql` **no**
entra en esta cadena: es un paso de despliegue independiente
(`DESPLIEGUE.md` §2.1).

Orden de aplicación (18 archivos, cada uno **una sola vez**):

| # | Archivo | Para qué sirve (una línea) | Depende de |
|---|---|---|---|
| 1 | `001_esquema.sql` | Esquema del corte: `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`, `caso_busqueda`, `lote_importacion`, esquema `interno`, RLS activa sin políticas y rol `api_app` (`nologin`). | — |
| 2 | `002_rls.sql` | RLS por rol (`pasajero`, `operador`, `presentador`), corte por transacción, privilegios mínimos de `api_app` y ocultación de columnas personales. | 001 |
| 3 | `003_alerta.sql` | Tabla `alerta` con sus invariantes y su lectura por aeropuerto, más la clave única que la FK de consultas necesita. | 001, 002 |
| 4 | `004_simulacion.sql` | Reloj de la demostración: `simulacion`, `simulacion_ejecucion`, `sesion_confiable()`, `inicializar_simulacion()` y `avanzar_simulacion(...)` con cerrojo, idempotencia y `TERMINAL`. | 001, 002 |
| 5 | `005_puntaje_riesgo.sql` | Almacén opcional del margen SVM por maleta (`puntaje_riesgo`, solo anexado). | 001, 002, 003 |
| 6 | `006_consultas.sql` | Histórico de consultas del Copiloto, su registro de idempotencia, el validador de la instantánea y `registrar_consulta(...)`. | 001, 002, 003 |
| 7 | `007_publicacion_riesgo.sql` | Evidencia de publicación del puntaje (`publicacion_puntaje_riesgo`) y el único lector acotado `riesgo_publicado_alerta(text)`. | 003, 005 |
| 8 | `009_consulta_fuente_opcional.sql` | Reemplazo aditivo de la función validadora de `006`: admite `segmentos[].fuente: null` donde el contrato publica sin cita. | 006 (y solo 006) |
| 9 | `010_generador.sql` | Generador vivo: marca `origen_generacion`, `generador_estado`, `generador_ventana_omitida` y la **única** entrada de generación `avanzar_simulacion_generador(...)`. | 001–004 |
| 10 | `008_cron.sql` | Agenda `pg_cron`: `cron_identidad_confiable(text)` y `activar_cron_simulacion()`. **No agenda nada al aplicarse.** | **010** (y 004), `pg_cron` habilitado |
| 11 | `011_decision_alerta.sql` | Decisión humana: amplía el catálogo de `alerta.estado_alerta` y crea la auditoría de solo anexado `decision_alerta`. | 001–003 |
| 12 | `012_metricas_modelo.sql` | Auditoría del último lote publicado del modelo (`metricas_modelo`) y su única lectura `metricas_modelo_ultimas()`. | 001, 002 (y 011 para el orden) |
| 13 | `013_perfil_vuelo.sql` | Perfil retrospectivo por vuelo (`interno.perfil_vuelo`, solo anexado) y su única lectura `perfil_vuelo_de(text)`. | 001 (y 012 para el orden) |
| 14 | `014_operador_asignacion.sql` | Registro de operadores (`public.operador`), las columnas del reparto `alerta.asignada_a`/`asignada_en`, la escritura `registrar_operador(uuid, text, boolean)`, el despacho `asignar_alertas(integer)` y su activación `activar_cron_asignacion()`. **No agenda nada al aplicarse.** | 001–003, 004 (`sesion_confiable()`) y **008** (`cron_identidad_confiable`), con `pg_cron` habilitado |
| 15 | `015_detector_alertas.sql` | Detector: reemplaza la entrada de generación de `010` (que deja de crear casos y alertas), instala `detectar_alertas()` con sus reglas, cupos 3/6 y deduplicación, y su activación `activar_cron_deteccion()`. **No agenda nada al aplicarse.** | **010**, 011 y **008**, con `pg_cron` habilitado |
| 16 | `016_nombre_zona.sql` | Nombre de la zona de una lectura confirmada para el canal de pasajeros: `seguridad.nombre_zona(text, text)` (`security definer`, una fila y nunca el catálogo), con `EXECUTE` para `api_app` y revocada a `public`. | **002** (`seguridad.equipaje_visible` y `seguridad.corte_utc`), `public.nodo`, `public.evento_escaneo` y el rol `api_app`; se aplica después de `002` y, por posición en la cadena, después de `015`, sin usar objetos de `015` |
| 17 | `017_documento_conocimiento.sql` | Catálogo del Copiloto en la base: `public.base_conocimiento` (metadatos y huella) y `public.documento_conocimiento` (una fila por documento, `preguntas_alternativas text[]`), RLS activa sin políticas, `DELETE` solo para el rol confiable (reparación opt-in) y la única lectura `public.documentos_conocimiento()` con `EXECUTE` para `api_app`. | **001** (rol `api_app`); no usa objetos de `002`…`016`, se aplica al final por posición |
| 18 | `018_verdad_simulacion.sql` | Verdad del simulador: reemplaza `public.avanzar_simulacion_generador(...)` para escribir en `interno.verdad_simulacion` la etiqueta de cada maleta que fabrica, en la misma transacción que el hecho, y rellena con `fuente = 'RECONSTRUCCION'` la de las maletas ya fabricadas. No crea tablas, columnas ni índices; es repetible. | **015** (reemplaza su función; sin ella falla cerrada con `LAT06`), `001` (la tabla `interno.verdad_simulacion`) y, por posición, todo lo anterior; no usa objetos de `016`/`017` |

### 2.1 Cómo aplicar cada archivo

Un archivo, una invocación de `psql`, una sesión:

```bash
cd <raíz del repositorio>

psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/004_simulacion.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/005_puntaje_riesgo.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/006_consultas.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/007_publicacion_riesgo.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/009_consulta_fuente_opcional.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/010_generador.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/011_decision_alerta.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/012_metricas_modelo.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/013_perfil_vuelo.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/014_operador_asignacion.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/015_detector_alertas.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/016_nombre_zona.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/017_documento_conocimiento.sql
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/018_verdad_simulacion.sql
```

Reglas de ejecución:

- **`-v ON_ERROR_STOP=1` es obligatorio.** Sin él, `psql` sigue con la siguiente
  sentencia después de un error y podría confirmar un archivo a medio aplicar.
- **No añadas `-1`/`--single-transaction`.** Cada archivo abre y cierra su
  propia transacción (`begin; … commit;`), así que el archivo completo se
  confirma o se revierte de una vez; superponer otra transacción solo produce
  avisos y un `COMMIT` prematuro.
- **No concatenes archivos** ni uses un bucle que los pegue: la sesión por
  archivo es parte del procedimiento.
- Si un archivo falla, `psql` termina con código distinto de `0`, la transacción
  abierta se revierte al desconectar y **no queda estado a medias**. Corrige la
  causa y vuelve a aplicar **ese** archivo; no hace falta repetir los anteriores.
- `008` imprime sus guardas: si falta `pg_cron` o la función de `010`, falla con
  `LAT06` y no crea nada (ver §1.1 y §4.1).
- `009` y `008` son **repetibles** (`create or replace` + revocaciones): volver a
  aplicarlas deja el mismo estado. `017` también lo es (`if not exists`, `create
  or replace` y revocaciones explícitas) y `018` también (reemplaza la función,
  repite el relleno idempotente y las concesiones). Las demás son de una sola
  aplicación: `014` crea la tabla del registro y dos columnas, `015` crea índices
  y una secuencia, y `016` publica la función del nombre de la zona.
- `014` y `015` **no agendan nada** al aplicarse: instalan sus activaciones
  (`activar_cron_asignacion()` y `activar_cron_deteccion()`) y agendar es una
  decisión operativa explícita (§4.1).
- **El camino es `psql` con el archivo completo.** Un cliente SQL por HTTP que
  corte el cuerpo de un archivo grande o multilínea lo envía incompleto y
  Postgres responde `unterminated dollar-quoted string`.

### 2.2 Comprobación de que la cadena quedó aplicada

```sql
select to_regclass('public.vuelo')                                       as vuelo,
       to_regclass('public.alerta')                                      as alerta,
       to_regclass('public.simulacion')                                  as simulacion,
       to_regclass('public.puntaje_riesgo')                              as puntaje_riesgo,
       to_regclass('public.consulta')                                    as consulta,
       to_regclass('public.publicacion_puntaje_riesgo')                  as publicacion,
       to_regprocedure(
         'public.avanzar_simulacion_generador(integer,text,text,text,timestamptz,timestamptz)'
       )                                                                 as generador,
       to_regprocedure('public.activar_cron_simulacion()')                as activacion,
       to_regclass('public.decision_alerta')                             as decision,
       to_regclass('public.metricas_modelo')                             as metricas,
       to_regclass('interno.perfil_vuelo')                               as perfil_vuelo,
       to_regclass('interno.verdad_simulacion')                          as verdad_simulacion,
       -- verdad del simulador (018): la tabla existe desde 001, así que su sola
       -- presencia no dice nada; lo que dice que 018 está aplicada es que la
       -- función de generación viva escribe en ella (solo lectura).
       position('interno.verdad_simulacion' in coalesce(
         pg_get_functiondef(to_regprocedure(
           'public.avanzar_simulacion_generador(integer,text,text,text,timestamptz,timestamptz)'))
       ), '')) > 0                                                       as generador_escribe_verdad,
       to_regclass('public.operador')                                    as operador,
       (select count(*)
          from pg_attribute
         where attrelid = to_regclass('public.alerta')
           and attname in ('asignada_a', 'asignada_en')
           and not attisdropped)                                        as alerta_asignacion,
       to_regprocedure('public.asignar_alertas(integer)')                as despacho,
       to_regprocedure('public.activar_cron_asignacion()')               as activacion_despacho,
       to_regprocedure('public.detectar_alertas()')                      as detector,
       to_regprocedure('public.activar_cron_deteccion()')                as activacion_detector,
       to_regprocedure('seguridad.nombre_zona(text,text)')                as fn_nombre_zona,
       exists (
         select 1
           from pg_proc p,
                aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
          where p.oid = to_regprocedure('seguridad.nombre_zona(text,text)')
            and acl.grantee = (select r.oid from pg_roles r where r.rolname = 'api_app')
            and acl.privilege_type = 'EXECUTE')                         as zona_api_app,
       not exists (
         select 1
           from pg_proc p,
                aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
          where p.oid = to_regprocedure('seguridad.nombre_zona(text,text)')
            and acl.grantee = 0
            and acl.privilege_type = 'EXECUTE')                         as zona_public_cerrada,
       to_regclass('public.base_conocimiento')                           as base_conocimiento,
       to_regclass('public.documento_conocimiento')                      as documento_conocimiento,
       to_regprocedure('public.documentos_conocimiento()')                as fn_documentos,
       exists (
         select 1
           from pg_proc p,
                aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
          where p.oid = to_regprocedure('public.documentos_conocimiento()')
            and acl.grantee = (select r.oid from pg_roles r where r.rolname = 'api_app')
            and acl.privilege_type = 'EXECUTE')                         as documentos_api_app;
```

Esperado: **ninguna columna en `NULL`**, `alerta_asignacion = 2` y
`zona_api_app`, `zona_public_cerrada`, `documentos_api_app` y
`generador_escribe_verdad` en `true`. Un `NULL`
(o un `alerta_asignacion` que no
llegue a `2`) indica qué archivo falta
(vuelo → `001`, alerta → `003`, simulacion → `004`, puntaje_riesgo → `005`,
consulta → `006`, publicacion → `007`, generador → `010`, activacion → `008`,
decision → `011`, metricas → `012`, perfil_vuelo → `013`, operador /
alerta_asignacion / despacho / activacion_despacho → `014`, detector /
activacion_detector → `015`, fn_nombre_zona → `016`, base_conocimiento /
documento_conocimiento / fn_documentos → `017`). Con `016` ausente las dos
columnas de la zona salen `false`/`true`: no hay objeto sobre el que conceder ni
cerrar nada, y el `NULL` de `fn_nombre_zona` es el que delata el archivo que
falta. Con `017` ausente, `fn_documentos` es `NULL` y `documentos_api_app` queda
en `false`. `generador_escribe_verdad` es la columna que no se puede falsear con
la presencia de otra migración: `interno.verdad_simulacion` existe desde `001` y,
con `018` ausente, la función de generación vigente (la de `015`) no la menciona
y la columna sale en `false`; si el generador no existe, sale en `false` también
en lugar de `NULL`, porque la función es de `010`.

---

## 3. Carga de datos

Los cargadores son **offline**: se ejecutan desde la terminal, conectan con el
rol confiable y no son rutas del servicio. El servicio debe estar
arrancado con su **propio** `DATABASE_URL` no privilegiado (§0.2); no lo
reutilices aquí. El catálogo del Copiloto (§3.2) es el único cuyo contenido lee
el servicio en la petición: sin él, la ruta del Copiloto falla cerrada.

### 3.1 Semilla con el importador

```bash
cd <raíz del repositorio>

# Solo en esta terminal: importar.py lee el DSN de DATABASE_URL.
export DATABASE_URL="$DSN_CONFIABLE"

# Carga real (los ocho archivos, incluidas las 30 alertas de rampa).
api/.venv/bin/python api/datos/importar.py --directorio datasets --incluir-alertas
```

Salida esperada (una línea por archivo, separador ` | `, en este orden):

```text
lote | base/vuelos.csv | tabla=public.vuelo | filas=200 | filas_nuevas=200 | estado=nuevo | hash=<64 hex>
lote | base/equipajes.csv | tabla=public.equipaje | filas=10000 | filas_nuevas=10000 | estado=nuevo | hash=<64 hex>
lote | busqueda/nodos.csv | tabla=public.nodo | filas=14 | filas_nuevas=14 | estado=nuevo | hash=<64 hex>
lote | busqueda/conexiones.csv | tabla=public.conexion | filas=32 | filas_nuevas=32 | estado=nuevo | hash=<64 hex>
lote | base/eventos_escaneo.csv | tabla=public.evento_escaneo | filas=58545 | filas_nuevas=58545 | estado=nuevo | hash=<64 hex>
lote | base/incidencias.csv | tabla=public.incidencia | filas=318 | filas_nuevas=318 | estado=nuevo | hash=<64 hex>
lote | busqueda/casos_busqueda.csv | tabla=public.caso_busqueda | filas=30 | filas_nuevas=30 | estado=nuevo | hash=<64 hex>
lote | agentes/alertas.csv | tabla=public.alerta | filas=30 | filas_nuevas=30 | estado=nuevo | hash=<64 hex>
lote | archivos=8 | filas_nuevas=69169 | estado=completo
```

Código de salida `0`. Repetir el comando es seguro y **no escribe**: cada línea
informa `filas_nuevas=0` y `estado=repetido`, y el cierre queda en
`filas_nuevas=0 | estado=completo`. Un fallo de validación revierte el archivo
completo e imprime `error | <archivo> | <motivo>` con código `1`.

Paridad de la semilla (§7.3 de `AGENT.md`):

```bash
api/.venv/bin/python api/datos/importar.py --directorio datasets --incluir-alertas --verificar
```

Salida esperada (código de salida `0`):

```text
verificar | vuelo | csv=200 | db=200 | esperado=200 | estado=ok
verificar | equipaje | csv=10000 | db=10000 | esperado=10000 | estado=ok
verificar | evento_escaneo | csv=58545 | db=58545 | esperado=58545 | estado=ok
verificar | incidencia | csv=318 | db=318 | esperado=318 | estado=ok
verificar | nodo | csv=14 | db=14 | esperado=14 | estado=ok
verificar | conexion_activa | csv=32 | db=32 | esperado=32 | estado=ok
verificar | caso_busqueda | csv=30 | db=30 | esperado=30 | estado=ok
verificar | alerta | csv=30 | db=30 | esperado=30 | estado=ok
desglose | incidencia_en_investigacion | csv=110 | db=110 | esperado=110 | estado=ok
desglose | incidencia_resuelta | csv=208 | db=208 | esperado=208 | estado=ok
desglose | vuelo_scl_lim | csv=200 | db=200 | esperado=200 | estado=ok
desglose | evento_confirmado | csv=58545 | db=58545 | esperado=58545 | estado=ok
desglose | caso_busqueda_scl | csv=20 | db=20 | esperado=20 | estado=ok
desglose | caso_busqueda_lim | csv=10 | db=10 | esperado=10 | estado=ok
desglose | alerta_scl | csv=20 | db=20 | esperado=20 | estado=ok
desglose | alerta_lim | csv=10 | db=10 | esperado=10 | estado=ok
verificar | controles=8 | desglose=8 | estado=ok
```

> **Ejecútalo ahora y no después del paso 4.** `--verificar` compara el total de
> cada tabla con el CSV, así que cualquier fila insertada por el generador vivo
> hace que informe `estado=fallo` con `db>` lo esperado. No es una regresión: es
> la comprobación de la semilla, y la semilla no vuelve a ser el total en cuanto
> el cron genera. Después de generar, la comprobación equivalente es por
> `origen_generacion` (§5.6).

`datasets/` es de solo lectura: el importador nunca escribe ni regenera CSV.

### 3.2 Catálogo del Copiloto

El catálogo de §6.2 se carga **una vez** en `public.documento_conocimiento` y
desde ahí lo lee el servicio: el archivo `datasets/agentes/base_conocimiento.json`
sigue siendo la fuente versionada del lote, no la fuente de la petición
(`api/datos/DOCUMENTOS.md`).

```bash
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets
```

Salida esperada (código `0`):

```text
catalogo | agentes/base_conocimiento.json | tabla=public.documento_conocimiento | documentos=8 | filas_nuevas=8 | filas_actualizadas=0 | filas_eliminadas=0 | estado=nuevo | huella=<64 hex>
catalogo | documentos=8 | filas_nuevas=8 | filas_actualizadas=0 | filas_eliminadas=0 | estado=completo
```

Repetirlo es idempotente: con el mismo contenido informa `filas_nuevas=0`,
`filas_actualizadas=0`, `filas_eliminadas=0` y `estado=repetido` y **no
escribe**. Un documento corregido se actualiza en su lugar
(`estado=actualizado`) y no se duplica; la carga por omisión **nunca borra**.
Un catálogo inválido (`id` duplicado, `DOC-001`…`DOC-005`
incompletos, campo malformado) se rechaza **antes** de conectar: código `1`,
`error | agentes/base_conocimiento.json | <motivo>` en `stderr` y ninguna fila
escrita.

**La huella no certifica sola.** Cada corrida compara también el conjunto de
`documento_id` de la tabla con el del archivo: si la tabla tiene documentos que
el archivo ya no contiene, la carga por omisión **no escribe nada**, informa
`estado=divergente`, sale con código `1` nombrando los ids que faltan y los que
sobran, y deja `huella_sha256` sin tocar. La reparación es explícita:

```bash
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets --reparar
```

`--reparar` converge la tabla al archivo en **una** transacción (inserta lo que
falta, actualiza lo que cambió y elimina lo que sobra); un fallo la deja como
estaba. Informa `estado=reparado` y `filas_eliminadas=N`. El detalle, con la
corrida observada, está en `api/datos/DOCUMENTOS.md` §2.1.

Comprobación de que cargó:

```bash
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets --verificar
```

Esperado: `verificar | documentos | archivo=8 | db=8 | esperado=8 | estado=ok`,
lo mismo para `requeridos` y `contenido`, la línea `huella` con el mismo hash en
`archivo` y `db`, y el cierre `verificar | controles=4 | estado=ok`.

> **El servicio ya no cae al archivo cuando hay `DATABASE_URL`.** Un despliegue
> con la base aplicada y el catálogo **sin cargar** hace que
> `POST /api/v1/copiloto/consultas` falle en la carga documental. Este paso es
> prerrequisito del Copiloto, igual que la semilla para el resto de las rutas.

### 3.3 Publicación offline del puntaje de riesgo (con `--metricas`)

Requiere un intérprete con `psycopg` 3 **y** el entorno del lote (`pandas`,
`scikit-learn`); si falta alguno, la CLI termina con código `3` y un mensaje
saneado, sin imprimir el DSN.

```bash
export PUNTAJE_RIESGO_DSN="$DSN_CONFIABLE"
# La guarda compara el destino con esta variable: sin ella queda inerte y el
# paso no protege la conexión del servicio.
export DATABASE_URL="postgresql://api_login:...@<host>:5432/<base>"
api/ml/.venv/bin/python api/ml/publicar.py --metricas
```

**La regla de la guarda: no se reutiliza la conexión del API.** La publicación
necesita un **rol** propio (el confiable), no una base propia: la separación de
privilegios de §0.2 es por rol, y `public.metricas_modelo` —lo que sirve
`GET /api/v1/modelo/metricas`— se lee de la misma base del servicio. Por eso
`PUNTAJE_RIESGO_DSN="$DSN_CONFIABLE"` sobre esa base es correcto y la guarda lo
permite: host, puerto y base coinciden, el usuario no.

La CLI se niega (código `3`, sin abrir conexión y sin escribir nada) en dos
casos: cuando el destino **es la misma conexión** del servicio (mismo host
normalizado, puerto, base y usuario), que es el accidente de
`export PUNTAJE_RIESGO_DSN="$DATABASE_URL"`; y cuando el destino no se puede
comparar (`service=<alias>`, host múltiple, o falta de host, base o usuario, que
libpq resolvería con `PGHOST`/`PGDATABASE`/`PGUSER`). `localhost`, `127.0.0.1` y
`::1` son el mismo host. Los mensajes exactos y el detalle están en
`api/datos/DESPLIEGUE.md` §2.

Salida esperada (JSON por `stdout`, código `0`, **ningún puntaje por fila**).
Los valores marcados `<…>` los fija el lote y el almacén, no esta página: lo
que se comprueba es la **forma** y las igualdades que se indican después.

```json
{
  "modo": "carga",
  "modelo": "SVM-RBF-C0.1",
  "version_modelo": "<sk<versión>-py<versión>-c0.1>",
  "umbral": <umbral fijado por F2>,
  "particion": "prueba",
  "puntajes_lote": <filas de la partición de prueba>,
  "puntajes_insertados": <n>,
  "puntajes_existentes": <m>,
  "evidencias_registradas": <n>,
  "evidencias_existentes": <m>,
  "alertas_con_lectura": 0,
  "escrituras": 3,
  "metricas": {
    "modelo": "SVM-RBF-C0.1",
    "version_modelo": "<la misma de arriba>",
    "umbral": <el mismo de arriba>,
    "particion": "prueba",
    "filas_entrenamiento": <n>,
    "filas_validacion": <n>,
    "filas_prueba": <n>,
    "f2_validacion": <n>,
    "ap_validacion": <n>,
    "puntajes_publicados": <n>,
    "evidencias_registradas": <n>
  },
  "metricas_registradas": true
}
```

Qué mirar y no interpretar de más:

- `escrituras` es `3` con `--metricas` (puntaje, evidencia y auditoría, en tres
  transacciones separadas y en ese orden) y `2` sin la bandera.
- Los conteos `puntajes_*`, `evidencias_*` y `metricas.puntajes_publicados` son
  los que el publicador **observa** en el almacén; no se fabrican.
- `alertas_con_lectura` es **`0` con la semilla histórica** y es correcto: las
  30 alertas del piloto son anteriores a cualquier publicación, así que el
  detalle sigue sirviendo la variante `disponible: false` con su motivo. La
  publicación no crea disponibilidad retroactiva.
- `metricas_registradas: true` confirma que la auditoría de `012` quedó
  registrada. Repetir el comando es idempotente: `puntajes_insertados: 0`,
  `puntajes_existentes` igual a `puntajes_lote`, `evidencias_registradas: 0` y
  `metricas_registradas: false`.
- Sin `--metricas` (o con `--sin-metricas`) el paso de auditoría se omite y
  `metricas` sale `null`: es la escapatoria para una base sin `012`.
- El rechazo de la guarda sale con código `3`, `stdout` vacío y un `stderr` de
  una línea (`error | …`) que no nombra host, puerto, base, usuario ni
  contraseña; repetir la corrida con un destino admitido no cambia ningún conteo.

### 3.4 Carga de los perfiles retrospectivos por vuelo

Dos pasos: el lote exporta un CSV **fuera** de `datasets/`, y el cargador lo
sube. `datasets/` es de solo lectura también aquí.

```bash
# 1) Exportación del lote K-Means (no escribe la base)
api/ml/.venv/bin/python api/ml/kmeans.py --exportar-destino /tmp/perfil_vuelo.csv

# 2) Carga en interno.perfil_vuelo
export PERFIL_VUELO_DSN="$DSN_CONFIABLE"
api/.venv/bin/python api/ml/cargar_perfiles.py --datos /tmp/perfil_vuelo.csv
```

Salida esperada del cargador (JSON por `stdout`, código `0`):

```json
{
  "modo": "carga",
  "archivo": "/tmp/perfil_vuelo.csv",
  "lote": "<prefijo + 16 hex del contenido>",
  "version_modelo": "kmeans++/semilla42/n_init50/<sklearn>",
  "k": 2,
  "silueta": 0.260758,
  "perfiles": 2,
  "filas_leidas": 200,
  "filas_validas": 200,
  "insertados": 200,
  "existentes": 0,
  "escrituras": 1,
  "destino": "interno.perfil_vuelo",
  "alcance": "retrospectivo por vuelo: describe la operación ya terminada; no es un puntaje de riesgo ni un predictor"
}
```

`perfiles` es el número de grupos distintos del lote (aquí `k = 2`), no el
número de filas; las filas son `filas_leidas`/`filas_validas` y coinciden con
los 200 vuelos del catálogo.

Repetir la carga informa `insertados: 0` y `existentes: 200` sin escribir. Un
solo vuelo fuera del catálogo detiene el archivo entero (código `2`, sin carga
parcial). El perfil es **retrospectivo**: no alimenta `riesgo` ni el Centinela.

### 3.5 Inicializar el reloj de la demostración

Es el último prerrequisito de la agenda: sin esto, `activar_cron_simulacion()`
responde `LAT03` y **no agenda** (un trabajo rojo cada cinco minutos sobre una
base sin estado no es evidencia de un despliegue sano).

```bash
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -c 'select public.inicializar_simulacion();'
```

Esperado: un `jsonb` con la simulación creada (`SIM-PILOTO-2026`), su `paso` y
su `reloj_utc`. Repetirlo responde `LAT04` (ya inicializada) y no cambia nada;
si responde `LAT05`, falta la semilla y hay que volver a §3.1.

### 3.6 Aprovisionar las identidades de la demostración

Ninguna migración crea cuentas. Las cinco identidades con las que se prueba el
servicio, su rol en `app_metadata` y el titular de una lista corta de maletas se
aprovisionan con dos herramientas **offline** que ejecuta una persona
(`api/datos/USUARIOS.md` §1, §3 y §4). Necesitan `014` aplicada (§2)
—`usuarios.py` escribe el registro de operadores por
`public.registrar_operador(...)`—, la semilla cargada (§3.1) y, en el entorno de
esa terminal, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `LATAM_CLAVE_DEMO` y
`TITULAR_DSN` (§0.1 de esta página y §3 de `USUARIOS.md`).

`014` es **prerrequisito de `--sembrar`**, no un detalle de la puesta a punto: el
comando sincroniza el registro de operadores con `public.registrar_operador(...)`
(`USUARIOS.md` §1 y §7), y contra una base sin esa migración —con `TITULAR_DSN`
exportada, como en este runbook— la corrida aborta en la sincronización del
registro, después de haber creado las cinco identidades en Auth: código de salida
`1`, mensaje saneado `el registro de operadores rechazó la escritura; revise que
las migraciones estén aplicadas …` y sin línea `resumen`.
El paso 4 tampoco puede correr, porque no existe `public.operador`. En ese caso
el equivalente es crear las identidades en Auth con las mismas columnas de
`auth.users`/`auth.identities`, su `app_metadata` y su contraseña, y **dejar el
registro pendiente** hasta aplicar `014`.

**Estado de la base del piloto (2026-11-27).** Tiene `014`, `015` y `016`
aplicadas: `public.operador` existe con sus **dos operadores activos** (`c.ramos`
en `SCL` y `j.quispe` en `LIM`, ambos con `capacidad = 5`), `alerta` tiene
`asignada_a`/`asignada_en`, y están instalados `public.registrar_operador`,
`public.asignar_alertas`, `public.detectar_alertas` y sus dos activaciones, con
ACL de `postgres` y `service_role` —`api_app` no las ejecuta—. Las cinco cuentas
de §5.0 existen y `public.equipaje.pasajero_id` está a nombre de `ana.torres` en
las tres maletas por omisión de `api/datos/USUARIOS.md` §4. Falta la agenda:
`cron.job` solo tiene `latam-avanzar-simulacion`, así que ni
`latam-detectar-alertas` (§4.1 b) ni `latam-asignar-alertas` (§4.1 c) están
creados, y las **31 alertas** siguen sin asignar (`alerta.asignada_a` nula en
todas). Como `014` está aplicada, la advertencia de arriba vale para una base sin
ella y no para esta: lo que queda allí para `--sembrar` es la clave de servicio
en el entorno.

```bash
export SUPABASE_URL='https://<ref>.supabase.co'     # origen https del proyecto
export SUPABASE_SERVICE_KEY='<clave de servicio>'   # panel → Authentication → API Keys
export LATAM_CLAVE_DEMO='<clave de la demo>'        # mínimo 8 caracteres
export TITULAR_DSN='<dsn del rol confiable>'        # registro de operadores y titular

# 1) Plan sin efectos: no escribe, no conecta y no pide claves.
api/.venv/bin/python api/datos/usuarios.py --sembrar --seco --contrasena-env LATAM_CLAVE_DEMO

# 2) Alta o corrección de las cinco cuentas (y de su fila en public.operador).
api/.venv/bin/python api/datos/usuarios.py --sembrar --contrasena-env LATAM_CLAVE_DEMO

# 3) Alcance del pasajero: las tres maletas por omisión quedan a nombre de Ana.
api/.venv/bin/python api/datos/titulares.py --correo ana.torres@gmail.com

# 4) Comprobar el registro de operadores (rol confiable).
psql "$TITULAR_DSN" -c 'select sub, aeropuerto, activo, capacidad from public.operador;'
```

Salida esperada: el paso 1 imprime seis líneas (`plan | sembrar | cuentas=5 |
estado=seco` y una por cuenta, con `registro=activo` solo en los dos operadores);
el paso 2 imprime una línea por cuenta (`creado`, `actualizado` o `sin_cambios`,
con su `sub`), la línea `registro` de cada una cuando `TITULAR_DSN` está
exportada, y el cierre `resumen | sembrar | creados=… | actualizados=… |
sin_cambios=… | estado=ok`; el paso 3 imprime `resuelto | correo=… | sub=…`,
una línea por maleta (`asignado` o `sin_cambios` con su `pasajero_id`) y
`resumen | equipajes=3 | asignados=… | sin_cambios=… | estado=ok`; y el paso 4
devuelve **una fila por operador activo**, `c.ramos` en `SCL` y `j.quispe` en
`LIM`, ambas con `activo = t` y su `capacidad` (5 por defecto). Un `pasajero` o un
`presentador` **no** deja fila: si el `sub` tenía una, se retira con
`activo = false` (`USUARIOS.md` §7).

Repetirlo es seguro: `--sembrar` informa `sin_cambios`, `titulares.py` informa
lo ya asignado como `sin_cambios` y el registro no reescribe `creado_en`. Sin
`TITULAR_DSN`, `usuarios.py` sigue aprovisionando identidades en Auth pero
**avisa** por la salida de error que el registro de operadores no se actualizó
(un operador sin fila no recibe alertas: §4.2 y §5.8, comprobación 9), y
`titulares.py` se detiene con `falta TITULAR_DSN`, porque es su única fuente de
conexión.

### 3.7 Verdad del simulador (importación única)

`interno.verdad_simulacion` guarda una etiqueta por maleta
(`api/migraciones/001_esquema.sql:314-321`) y **hoy no la lee nadie**: `interno`
está revocado para todos los roles de aplicación (`002_rls.sql:469-482`),
ninguna ruta del servicio la consulta, y el generador escribe su propia verdad en
vivo desde `018_verdad_simulacion.sql` (`GENERADOR.md` §14). Este paso importa,
**una sola vez y a mano**, las etiquetas que produce el cuaderno
`notebooks/00_generar_datasets` en `notebooks/verdad_simulacion.csv` (10 000
filas, ignorado por git en `.gitignore:26`). No hay cron, no hay agenda y no la
hay aunque el archivo se regenere: es una importación offline de un artefacto
estático.

```bash
export DATABASE_URL="$DSN_CONFIABLE"                     # solo en esta terminal

api/.venv/bin/python api/datos/cargar_verdad.py --seco   # plan: no conecta
api/.venv/bin/python api/datos/cargar_verdad.py          # carga real
api/.venv/bin/python api/datos/cargar_verdad.py --verificar
```

Salida esperada con el archivo del cuaderno (código `0`):

```text
verdad | notebooks/verdad_simulacion.csv | tabla=interno.verdad_simulacion | filas=10000 | filas_nuevas=10000 | filas_omitidas=0 | estado=nuevo
verdad | filas=10000 | filas_nuevas=10000 | filas_omitidas=0 | estado=completo
```

**Clave de idempotencia:** `equipaje_id`, que es la clave primaria de la tabla y
la primera columna del CSV. La inserción usa
`ON CONFLICT (equipaje_id) DO NOTHING`, así que una maleta tiene una sola verdad
y **nada se sobrescribe**: repetir la corrida informa `filas_nuevas=0`,
`estado=repetido` y no escribe. Si una maleta del CSV ya tenía una verdad
**distinta** —del generador, o de otra versión del archivo— la corrida no la
pisa: informa `filas_omitidas=N`, `estado=conflicto`, código `1` y nombra las
maletas en `stderr`. Cuál de las dos verdades vale es una decisión humana.

Cada fila se marca con `verdad->>'fuente' = 'CUADERNO'`, distinta de
`'GENERADOR'` y `'RECONSTRUCCION'` de `018_verdad_simulacion.sql`. El `jsonb`
lleva las cinco columnas del CSV que no son la clave, **con su mismo nombre**
(`vuelo_id`, `resultado_simulado`, `incidencia_final` como número,
`tipo_incidencia`, `ingreso_faja_real_utc` en UTC `YYYY-MM-DDTHH:MM:SSZ`, o
`null` cuando la maleta no se embarcó y el CSV deja la celda vacía). No repite
`origen`, `destino` ni `ciclo`: el CSV no los trae y el cargador no los inventa.
`generado_en` es el instante de la **carga**, no el de la fabricación de la
maleta.

Comprobación (solo lectura, código `1` si algo diverge):

```text
verificar | filas | csv=10000 | db=10000 | esperado=10000 | otras_fuentes=0 | estado=ok
verificar | contenido | csv=10000 | db=10000 | esperado=10000 | estado=ok
verificar | faltantes | db=0 | esperado=0 | estado=ok
verificar | sobrantes | db=0 | esperado=0 | estado=ok
verificar | controles=4 | estado=ok
```

`otras_fuentes` cuenta las filas de los otros dos productores y **no** entra en
el veredicto: la comparación es solo contra `fuente = 'CUADERNO'`. Así
`--verificar` detecta una carga parcial, una fila retirada del archivo y un
`jsonb` editado a mano, sin confundirse con lo que el generador escribió.

Un archivo malformado —cabecera, número de campos, `equipaje_id` vacío, con
formato distinto de `BAG-NNNNNN` o duplicado, `vuelo_id` distinto de `VUE-NNNN`,
`resultado_simulado` fuera de `NORMAL`/`NO_EMBARCADO`/`ENTREGA_TARDIA`,
`incidencia_final` fuera de `0`/`1` o incoherente con `tipo_incidencia`, instante
sin zona— se rechaza **antes** de conectar: código `1`, mensaje
`error | <archivo> | línea N: <motivo>` en `stderr` y ninguna fila escrita (la
carga entera va en una transacción).

> **No lo ejecutes contra la base viva desde este repositorio.** Igual que la
> publicación del puntaje (§3.3), es una corrida offline que decide la persona
> que opera el despliegue. Las pruebas de esta unidad
> (`api/pruebas/verdad_db/`, 20 casos) usan un Postgres desechable y un fixture
> de cinco filas, nunca el CSV real ni la base del piloto.

---

## 4. Activación de la agenda

### 4.1 Activar

Ninguna migración agenda nada al aplicarse: `008_cron.sql`,
`014_operador_asignacion.sql` y `015_detector_alertas.sql` **instalan la
activación**, y agendar es una decisión operativa explícita. El proyecto tiene
tres trabajos y cada uno se activa con su propia función:

| Trabajo | Agenda (UTC) | Qué llama | Lo instala y lo activa |
|---|---|---|---|
| `latam-avanzar-simulacion` | `*/5 * * * *` (minutos 0, 5, 10…) | `public.avanzar_simulacion_generador(1, 'cron:<UTC>', 'CRON')` | `008` → `public.activar_cron_simulacion()` |
| `latam-detectar-alertas` | `2-59/5 * * * *` (minutos 2, 7, 12…) | `public.detectar_alertas()` | `015` → `public.activar_cron_deteccion()` |
| `latam-asignar-alertas` | `1-59/5 * * * *` (minutos 1, 6, 11…) | `public.asignar_alertas()` | `014` → `public.activar_cron_asignacion()` |

Los tres son de cinco minutos y **no comparten minuto**: `pg_cron` lanza los
trabajos de un mismo minuto en paralelo y sin orden garantizado, así que el
desfase es deliberado. El generador corre primero y confirma la operación de la
franja; el detector lee lo que el generador acaba de escribir y deriva las
alertas; el despacho reparte esas alertas en la corrida siguiente (como máximo
cinco minutos después). El detector **se suma** a los otros dos: no reescribe
`latam-avanzar-simulacion` ni `latam-asignar-alertas`, y lo que cambia es la
entrada de generación, que desde `015` ya no decide alertas por su cuenta.

**a) Avance y generación**

```bash
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -c 'select public.activar_cron_simulacion();'
```

Esperado (`jsonb`; `creado` es `true` solo la primera vez, `jobid` no cambia
después):

```json
{
  "trabajo": "latam-avanzar-simulacion",
  "jobid": 1,
  "agenda": "*/5 * * * *",
  "base": "<base del API>",
  "usuario": "<rol confiable que activó>",
  "activo": true,
  "creado": true,
  "funcion": "public.avanzar_simulacion_generador",
  "comando": "select public.avanzar_simulacion_generador(1, 'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')"
}
```

**b) Detección de alertas**

```bash
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -c 'select public.activar_cron_deteccion();'
```

Esperado (`jsonb` con las mismas claves; `funcion` y `comando` son los del
detector):

```json
{
  "trabajo": "latam-detectar-alertas",
  "jobid": "<n>",
  "agenda": "2-59/5 * * * *",
  "base": "<base del API>",
  "usuario": "<rol confiable que activó>",
  "activo": true,
  "creado": true,
  "funcion": "public.detectar_alertas",
  "comando": "select public.detectar_alertas()"
}
```

**c) Despacho de alertas a los operadores**

```bash
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -c 'select public.activar_cron_asignacion();'
```

Esperado (`jsonb` con las mismas claves; `funcion` y `comando` son los del
despacho):

```json
{
  "trabajo": "latam-asignar-alertas",
  "jobid": "<n>",
  "agenda": "1-59/5 * * * *",
  "base": "<base del API>",
  "usuario": "<rol confiable que activó>",
  "activo": true,
  "creado": true,
  "funcion": "public.asignar_alertas",
  "comando": "select public.asignar_alertas()"
}
```

Cada activación es idempotente por nombre: repetirla actualiza el mismo `jobid`
y no duplica el trabajo ni toca los otros dos. El despacho **no** mueve el reloj
ni inserta filas: solo escribe `asignada_a`/`asignada_en` sobre alertas
existentes, y sin operadores activos en un aeropuerto su cola queda intacta.

Si falla, el código dice qué hacer:

| Código | Significado | Qué haces |
|---|---|---|
| `LAT03` | la simulación no está inicializada | ejecuta §3.5 y vuelve a activar |
| `LAT06` | falta `pg_cron` en **esta** base, o falta la guarda de identidad de `008`, la entrada de `010` o el detector de `015` | revisa §1.1 y aplica en el orden de §2 (`008` después de `010`, `014` después de `008`, `015` después de `010`) |
| `LAT07` | no quedó un único trabajo con la agenda, la base y la identidad esperadas, o el nombre ya lo tenía un trabajo de **otra** identidad (no se reescribe) | §4.3: desagenda por `jobid` y vuelve a activar |
| `42501` | la sesión que activa no es confiable | activa con el rol confiable, nunca con el login del API |

### 4.2 Verificar la agenda y sus corridas

```sql
-- a) Identidad, agenda, base y comando del trabajo.
select jobid, jobname, schedule, database, username, active, command from cron.job;

-- b) Últimas corridas reales del planificador (éxito o fallo).
select jobid, runid, status, return_message, start_time, end_time
  from cron.job_run_details
 order by runid desc
 limit 20;

-- c) Espacio de idempotencia del planificador.
select origen, alcance, clave_idempotencia, ejecutado_en
  from public.simulacion_ejecucion
 where origen = 'CRON'
 order by ejecucion_id desc
 limit 5;

-- d) Ventana viva del generador.
select ancla_utc, reloj_utc, paso from public.generador_estado;

-- e) Registro de operadores que reciben el despacho (014).
select aeropuerto, activo, count(*) as operadores, sum(capacidad) as capacidad
  from public.operador
 group by aeropuerto, activo
 order by aeropuerto, activo;

-- f) Reparto sobre la cola (014): ninguna alerta a medio asignar.
select aeropuerto,
       count(*) filter (where asignada_a is null)     as libres,
       count(*) filter (where asignada_a is not null) as asignadas,
       count(*) filter (
         where (asignada_a is null) <> (asignada_en is null)
       )                                              as medio_asignadas
  from public.alerta
 group by aeropuerto
 order by aeropuerto;
```

Qué debe verse:

- **tres** filas en `cron.job`, una por trabajo activado
  (`latam-avanzar-simulacion` con `*/5 * * * *`, `latam-detectar-alertas` con
  `2-59/5 * * * *` y `latam-asignar-alertas` con `1-59/5 * * * *`); en las tres,
  `database` igual a la base del API, `active = true` y `username` igual al rol
  confiable que activó (nunca `api_app`, `authenticator`, `anon` ni
  `authenticated`). Si falta una, su activación no se ejecutó (§4.1);
- en `cron.job_run_details`, corridas con `status = 'succeeded'` cada cinco
  minutos (la primera de cada trabajo aparece en su propio minuto). Un
  `status = 'failed'` con `return_message` que mencione `42501` significa que el
  trabajo quedó agendado con una identidad no confiable: §4.3;
- filas nuevas en `public.simulacion_ejecucion` con `origen = 'CRON'` y
  `clave_idempotencia` con forma `cron:YYYYMMDDHH24MI` (UTC); el detector y el
  despacho no escriben ahí;
- `generador_estado.reloj_utc` avanzando en pasos de cinco minutos desde
  `ancla_utc`, con `paso` creciendo;
- en `public.operador`, **una fila por operador** activo con su aeropuerto
  (`SCL` o `LIM`) y su `capacidad`; sin filas, el despacho no tiene a quién
  repartir y responde `assigned: 0`;
- en `public.alerta`, `medio_asignadas` en **`0`** en ambos aeropuertos, y
  `asignadas` creciendo mientras haya operadores activos con cupo libre. Los
  cupos se liberan solos: una alerta que la decisión humana saca de
  `PENDIENTE_REVISION` deja de contar para el operador.

### 4.3 Desagendar con seguridad

Un trabajo agendado por la identidad equivocada **no** se adopta: la activación
falla cerrada con `LAT07` y lo deja intacto. La recuperación es desagendar por
`jobid`:

```sql
-- 1) Localizar los trabajos de las tres agendas en esta base.
select jobid, jobname, username, schedule
  from cron.job
 where jobname in ('latam-avanzar-simulacion', 'latam-detectar-alertas', 'latam-asignar-alertas');

-- 2) Desagendar por jobid (como su username o como superusuario).
select cron.unschedule(<jobid>);
```

Por qué **por `jobid`** y no por nombre:

- `cron.job` es único por `(jobname, username)`: puede haber dos filas con el
  mismo `jobname` y distinta identidad.
- `cron.unschedule('<nombre>')` solo alcanza la fila de la identidad que lo
  ejecuta.
- `cron.job` tiene RLS `username = current_user`: un rol sin privilegios ni
  siquiera ve el `jobid` ajeno. El rol confiable del proyecto sí, porque tiene
  `BYPASSRLS`; por eso la recuperación se hace desde una sesión de migraciones.

Después de desagendar, vuelve a activar (§4.1) desde la sesión del rol
confiable.

Para **pausar sin perder el trabajo** (mantenimiento corto) en lugar de
eliminarlo:

```sql
select cron.alter_job(<jobid>, active => false);   -- pausa
select cron.alter_job(<jobid>, active => true);    -- reanuda
```

`alter_job` con los demás argumentos en `NULL` conserva agenda, comando, base e
identidad. Ninguna de estas dos operaciones toca datos: la pausa detiene esa
agenda, no revierte lo ya generado.

---

## 5. Verificación después del despliegue

Se ejecuta con el servicio ya desplegado (Railway) y la base aplicada hasta
§4. El servicio debe estar arrancado con las variables de
`api/datos/DESPLIEGUE.md` §1, y en particular con un `DATABASE_URL` que sea el
login **no privilegiado** miembro de `api_app` (§0.2 y §1.2). Cada bloque indica
el comando, el resultado esperado y qué significa que no coincida.

### 5.0 Tokens de prueba

Los tres roles se prueban con las **cinco cuentas ya sembradas** (§3.6), porque
el rol y el aeropuerto salen **solo** de `app_metadata` del JWT (`AGENT.md` §8).
`usuarios.py --sembrar` las crea con ese `app_metadata` y con la misma
contraseña para todas, la de `LATAM_CLAVE_DEMO` (§3.6): no hace falta crear
usuarios a mano en el panel. Una cuenta añadida allí sin pasar por `--sembrar`
se queda sin fila en `public.operador` y no recibe alertas, y un rol escrito en
*user metadata* **no** concede nada (`api/datos/USUARIOS.md` §1 y §7).

**En la base del piloto (2026-11-27) las cinco cuentas existen, pero no las sembró
`--sembrar`**: cuando se crearon, esa base todavía no tenía `014` (§3.6). Hoy
`014`, `015` y `016` están aplicadas y `public.operador` tiene sus dos operadores
activos, así que el registro ya existe; lo que falta para sembrar allí es la
clave de servicio en el entorno. Las identidades se crearon con el equivalente
SQL, con el mismo `app_metadata` y la misma contraseña de `LATAM_CLAVE_DEMO`, así
que los tokens de esta sección sirven igual.

| Cuenta | `app_metadata` | Variable del token | Para qué |
|---|---|---|---|
| `ana.torres@gmail.com` | `{"rol":"pasajero"}` | `TOKEN_PASAJERO` | pasajera con las tres maletas de §3.6: ve solo lo suyo |
| `luis.mendoza@gmail.com` | `{"rol":"pasajero"}` | `TOKEN_PASAJERO_AJENO` | segundo pasajero, para comprobar que no ve el equipaje ajeno |
| `c.ramos@latamairlines.test` | `{"rol":"operador","aeropuerto":"SCL"}` | `TOKEN_OPERADOR_SCL` | panel de rampa de Santiago (§5.4) |
| `j.quispe@latamairlines.test` | `{"rol":"operador","aeropuerto":"LIM"}` | `TOKEN_OPERADOR_LIM` | panel de rampa de Lima (§5.5) |
| `presentacion@latamairlines.test` | `{"rol":"presentador"}` | `TOKEN_PRESENTADOR` | lectura de demostración, sin datos personales ni mutaciones |

Obtén el `access_token` de cada una con el endpoint estándar de Auth del
proyecto, usando la clave **pública** del proyecto (no la de servicio) y la
contraseña compartida de la demo:

```bash
token() {
  curl -sS -X POST "$SUPABASE_URL/auth/v1/token?grant_type=password" \
    -H "apikey: $SUPABASE_ANON_KEY" -H "Content-Type: application/json" \
    -d "{\"email\":\"$1\",\"password\":\"$LATAM_CLAVE_DEMO\"}" \
    | jq -r .access_token
}

TOKEN_PASAJERO=$(token ana.torres@gmail.com)
TOKEN_PASAJERO_AJENO=$(token luis.mendoza@gmail.com)
TOKEN_OPERADOR_SCL=$(token c.ramos@latamairlines.test)
TOKEN_OPERADOR_LIM=$(token j.quispe@latamairlines.test)
TOKEN_PRESENTADOR=$(token presentacion@latamairlines.test)
```

Esos tokens caducan: si una comprobación devuelve `401 NO_AUTENTICADO`, vuelve a
obtener el token antes de sospechar del servicio.

### 5.1 Salud

```bash
curl -sS "$API/api/v1/salud"
```

Esperado: `200` con las cinco claves del sobre en este orden y `error: null`:

```json
{"ok":true,"datos":{"estado":"ok","version":"1.0.0"},"error":null,
 "meta":{"traza_id":"…","api":"…","recurso":"salud.estado","generado_en":"…",
         "corte_utc":null,"origen":"servicio","version_datos":"no_aplica"},
 "avisos":[]}
```

No pide token y no abre base: si falla, el problema es el proceso, no el
almacén.

### 5.2 Sin token: `401`

```bash
curl -sS -i "$API/api/v1/rampa/alertas?airport=SCL"
```

Esperado: `401`, `error.codigo = "NO_AUTENTICADO"`, `error.mensaje = "Falta el
token de acceso o no es válido."`, `error.detalle = {}` y `X-Traza-Id` igual a
`error.traza_id` y a `meta.traza_id`.

### 5.3 Rol equivocado: `403`

Con un token de un usuario cuyo `app_metadata.rol` es `pasajero`:

```bash
curl -sS -i "$API/api/v1/rampa/alertas?airport=SCL" \
  -H "Authorization: Bearer $TOKEN_PASAJERO"
```

Esperado: `403`, `error.codigo = "SIN_PERMISO"`, `error.mensaje = "Tu rol no
permite esta operación sobre este recurso."`. El rol y el aeropuerto salen
**solo** de `app_metadata`; un rol puesto en `user_metadata` no concede nada.

### 5.4 Lectura real: `200` con `ETag` y `304`

Con un token de un usuario cuyo `app_metadata` sea
`{"rol":"operador","aeropuerto":"SCL"}`:

```bash
# 1) Primera lectura: 200 + validador
curl -sS -D /tmp/cabeceras.txt -o /dev/null \
  "$API/api/v1/rampa/alertas?airport=SCL" \
  -H "Authorization: Bearer $TOKEN_OPERADOR_SCL"
grep -i '^etag:' /tmp/cabeceras.txt

# 2) Revalidación con el validador recibido: 304 sin cuerpo, mismo ETag
curl -sS -i "$API/api/v1/rampa/alertas?airport=SCL" \
  -H "Authorization: Bearer $TOKEN_OPERADOR_SCL" \
  -H "If-None-Match: <valor exacto del ETag del paso 1>"
```

Esperado:

- paso 1: `200`, `ETag: W/"<64 hex>"`, cuerpo con `ok: true`,
  `datos.items` (array) y `datos.siguiente_cursor` (nunca un array en la raíz);
- paso 2: `304`, **sin cuerpo**, con el mismo `ETag` y `Cache-Control`.

Un `503 DEPENDENCIA_NO_DISPONIBLE` aquí (y no en `/salud`) indica que el
servicio no pudo usar el almacén: o el DSN es inalcanzable, o la guarda de
privilegio del pool lo rechazó porque el login no hereda `api_app`, o es
superusuario/`BYPASSRLS`, o pertenece a `service_role` (§1.2). El mensaje está
saneado a propósito y no dice cuál de las dos cosas fue.

### 5.5 `404` indistinguible

Con el token de un operador de `LIM` (que no puede ver las alertas de `SCL`):

```bash
# a) Una alerta REAL de otro aeropuerto (ALT-00001 es SCL)
curl -sS -i "$API/api/v1/rampa/alertas/ALT-00001" \
  -H "Authorization: Bearer $TOKEN_OPERADOR_LIM"

# b) Una alerta INEXISTENTE
curl -sS -i "$API/api/v1/rampa/alertas/ALT-99999" \
  -H "Authorization: Bearer $TOKEN_OPERADOR_LIM"
```

Esperado: los dos devuelven `404` con `error.codigo = "NO_ENCONTRADO"` y
`error.mensaje = "No existe el recurso solicitado."`, y **el mismo cuerpo**
salvo `traza_id`. La ruta no distingue «no existe» de «no es de tu aeropuerto»:
si difieren en algo más que la traza, hay una fuga de existencia.

Referencia cruzada útil: `ALT-00011` es de `LIM` (el mismo operador `LIM` sí
recibe su `200` con `ETag`).

### 5.6 Paridad de la semilla

Antes de activar (§4) es el comando de §3.1:

```bash
export DATABASE_URL="$DSN_CONFIABLE"
api/.venv/bin/python api/datos/importar.py --directorio datasets --incluir-alertas --verificar
# esperado: verificar | controles=8 | desglose=8 | estado=ok   (código 0)
```

Después de que el generador haya insertado filas, la comprobación honesta es
por procedencia y **con el rol confiable**: el login del API no sirve para
contar la semilla, porque varias de estas tablas le están revocadas
(`incidencia`) o filtradas por RLS y por el corte temporal.

```sql
select
  (select count(*) from public.vuelo          where origen_generacion = 'SEMILLA') as vuelo,
  (select count(*) from public.equipaje       where origen_generacion = 'SEMILLA') as equipaje,
  (select count(*) from public.evento_escaneo where origen_generacion = 'SEMILLA') as evento_escaneo,
  (select count(*) from public.incidencia     where origen_generacion = 'SEMILLA') as incidencia,
  (select count(*) from public.nodo)                                              as nodo,
  (select count(*) from public.conexion       where disponible)                    as conexion_activa,
  (select count(*) from public.caso_busqueda  where origen_generacion = 'SEMILLA') as caso_busqueda,
  (select count(*) from public.alerta         where origen_generacion = 'SEMILLA') as alerta;
```

Esperado, siempre, aunque el generador lleve horas corriendo:

```text
vuelo | equipaje | evento_escaneo | incidencia | nodo | conexion_activa | caso_busqueda | alerta
  200  |  10000   |     58545      |    318     |  14  |       32        |      30       |   30
```

Si estos números crecen, alguien está escribiendo sobre la semilla: es un fallo,
no una mejora.

### 5.7 El generador inserta filas tras un avance manual

Primero, el estado antes (rol confiable):

```sql
select
  (select count(*) from public.equipaje where origen_generacion = 'GENERADOR') as equipaje_generado,
  (select count(*) from public.alerta   where origen_generacion = 'GENERADOR') as alerta_generada,
  (select reloj_utc from public.generador_estado)                              as reloj_vivo;
```

Después, un avance manual como operador (`{}` equivale a `pasos: 1`; la clave
debe ser un UUID **v4** nuevo):

```bash
curl -sS -i -X POST "$API/api/v1/simulacion/avanzar" \
  -H "Authorization: Bearer $TOKEN_OPERADOR_SCL" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{}'
```

Esperado: `200` con `datos` de ocho campos y `meta.recurso = "simulacion.avanzar"`.

**Cómo interpretar los dos contadores** (esto es lo que suele confundirse):

- El generador trabaja en **franjas de cinco minutos** y solo materializa las
  franjas **completas** posteriores a `reloj_vivo`. Dentro de la misma franja,
  otra clave **no inserta nada**: responde `eventos_generados: 0` y
  `alertas_generadas: 0`, y es correcto.
- Los **vuelos** se generan solo en franjas que terminan en `:00` o `:30`, y un
  vuelo trae sus maletas, escaneos y (quizá) una incidencia. Sin un vuelo nuevo
  no hay eventos que insertar.
- Desde `015_detector_alertas.sql` el generador **no** crea casos ni alertas:
  `alertas_generadas` informa siempre `0` y no es un fallo. Las alertas las
  deriva `latam-detectar-alertas` (§4.1) del flujo ya escrito, y el despacho las
  reparte en la corrida siguiente.

Así que para observar inserción en **un** avance manual: espera a pasar un
múltiplo de 30 minutos (`:00` o `:30`) desde `reloj_vivo` y ejecuta el `POST`
justo después. Entonces:

- la respuesta trae `eventos_generados > 0` (y `alertas_generadas >= 0`);
- y la comprobación SQL lo confirma:

```sql
select
  (select count(*) from public.equipaje where origen_generacion = 'GENERADOR') as equipaje_generado,
  (select count(*) from public.alerta   where origen_generacion = 'GENERADOR') as alerta_generada,
  (select reloj_utc from public.generador_estado)                               as reloj_vivo,
  (select count(*) from public.equipaje where equipaje_id like 'BAG-9%')        as ids_reservados;
```

Esperado: `equipaje_generado` e `ids_reservados` **mayores que cero** y
`reloj_vivo` posterior al valor previo. `alerta_generada` sigue en `0` y es
correcto: el generador ya no inserta alertas; cuéntalas después de una corrida
del detector (§4.1). Los identificadores generados llevan el prefijo `9`
(`BAG-9…`, `VUE-9…`): no colisionan con la semilla.

Dos comprobaciones de cierre, ambas de solo lectura:

```sql
-- El avance manual quedó en su propio espacio de idempotencia.
select origen, alcance, clave_idempotencia, ejecutado_en
  from public.simulacion_ejecucion
 where origen = 'MANUAL'
 order by ejecucion_id desc
 limit 5;

-- Ninguna ventana quedó sin registrar por atraso.
select desde_utc, hasta_utc, pasos, motivo from public.generador_ventana_omitida;
```

Esperado: al menos una fila `MANUAL` con la clave enviada; y en
`generador_ventana_omitida`, **ninguna fila** en régimen normal (una fila
`ATRASO_MAYOR_A_24H` significa que la ventana viva estuvo más de 24 h parada:
el hueco quedó registrado, no perdido, y basta con volver a avanzar).

### 5.8 Checklist resumen

| # | Comprobación | Esperado |
|---|---|---|
| 1 | `GET /api/v1/salud` | `200`, `ok: true`, `datos.estado = "ok"` |
| 2 | `GET /api/v1/rampa/alertas?airport=SCL` sin token | `401 NO_AUTENTICADO` |
| 3 | la misma ruta con token de `pasajero` | `403 SIN_PERMISO` |
| 4 | la misma ruta con token de `operador` | `200` + `ETag: W/"…"`; con `If-None-Match` → `304` sin cuerpo |
| 5 | `GET /api/v1/rampa/alertas/ALT-00001` (operador `LIM`) vs `ALT-99999` | dos `404 NO_ENCONTRADO` indistinguibles |
| 6 | `importar.py … --verificar` antes de generar | `estado=ok`, 8 controles y 8 desgloses |
| 7 | `POST /api/v1/simulacion/avanzar` tras un `:00`/`:30` | `200` con `eventos_generados > 0` y filas `BAG-9…` en la base |
| 8 | `cron.job` / `cron.job_run_details` | tres trabajos `active` (`*/5`, `1-59/5` y `2-59/5`), corridas `succeeded` cada 5 min |
| 9 | registro de operadores | `public.operador` tiene una fila por operador de Auth, `activo = true`, aeropuerto `SCL` o `LIM` y `capacidad` entre 1 y 20 |
| 10 | columnas del reparto | `alerta.asignada_a` y `alerta.asignada_en` existen y nunca quedan a medio asignar; con operadores activos, la cola **libre** de su aeropuerto deja de crecer |
| 11 | activaciones de las tres agendas | `activar_cron_simulacion()`, `activar_cron_deteccion()` y `activar_cron_asignacion()` responden `creado: false` al repetirlas y no duplican trabajos |
| 12 | cinco cuentas sembradas (§3.6) | `usuarios.py --sembrar` informa las cinco cuentas y cierra con `estado=ok`, y `usuarios.py listar` cierra con `usuarios=5` y muestra cada cuenta con su `rol` y su `aeropuerto` |
| 13 | titular asignado (§3.6) | `titulares.py --correo ana.torres@gmail.com` deja `BAG-000040`, `BAG-000317` y `BAG-000742` con `equipaje.pasajero_id` del `sub` de Ana, y al repetirlo informa `sin_cambios` |
| 14 | un token por cada una de las cinco cuentas (§5.0) | los cinco `curl` devuelven un `access_token` no vacío y ninguna ruta responde `401 NO_AUTENTICADO` con el token recién obtenido |
| 15 | catálogo del Copiloto cargado (§3.2) | `cargar_documentos.py --verificar` cierra con `verificar \| controles=4 \| estado=ok` y `select count(*) from public.documento_conocimiento` devuelve `8`; una consulta al Copiloto cita `DOC-00N` |

---

## 6. Reversión y recuperación

### 6.1 Qué **sí** se puede revertir (sin tocar datos)

| Operación | Cómo | Efecto |
|---|---|---|
| Pausar la generación | `select cron.alter_job(<jobid>, active => false);` | el planificador deja de correr; el trabajo y su historial quedan |
| Quitar la agenda | `select cron.unschedule(<jobid>);` | desaparece el trabajo; se vuelve con la activación de **ese** trabajo (§4.1: `activar_cron_simulacion()`, `activar_cron_deteccion()` o `activar_cron_asignacion()`) |
| Cerrar el servicio | retirar `DATABASE_URL` (o desplegar sin ella) | `/salud` sigue respondiendo `200`; las rutas de datos fallan cerradas con `503 DEPENDENCIA_NO_DISPONIBLE` |
| Cortar el acceso web | `alter role latam_api nopassword;` (para reanudar, `\password latam_api`) | el servicio pierde el acceso sin tocar un solo `GRANT`, política ni fila |
| Reaplicar `008` y `009` | los comandos de §2.1 | idempotentes: dejan el mismo estado y **no** agendan nada |
| Cambiar configuración del servicio | variables de Railway (§1 de `DESPLIEGUE.md`) | sin efecto sobre la base |

Ninguna de estas operaciones borra ni reescribe datos: pausar el cron detiene la
generación, no la deshace.

Las **identidades** de la demostración se retiran aparte, y ese teardown está
documentado en `api/datos/USUARIOS.md` §5: `usuarios.py eliminar --correo …` una
vez por cada una de las cinco cuentas (un correo ya inexistente se informa
`no_existe` y no es un error), con `listar` al final para confirmar que Auth
quedó sin ellas. Es lo que corresponde antes de una demo pública, porque esas
cuentas comparten la misma contraseña (`LATAM_CLAVE_DEMO`); las asignaciones de
`titulares.py` sobre `equipaje.pasajero_id` **siguen** en la base, porque son
datos del escenario y no cuentas.

### 6.2 Qué **no** se puede revertir (por diseño)

- **Nada que toque la semilla.** El importador carga con `ON CONFLICT DO
  NOTHING`, no tiene bandera de borrado y ningún componente del repositorio
  ejecuta `TRUNCATE` ni `DELETE` sobre las tablas del corte. Una carga errónea
  de la semilla **no se deshace desde las herramientas**: se deshace recreando la
  base (o el proyecto) y repitiendo la cadena desde §2.
- **Las tablas de solo anexado rechazan `UPDATE` y `DELETE` desde la base**, con
  `23514` y un mensaje explícito. Son:
  `public.puntaje_riesgo`, `public.publicacion_puntaje_riesgo`,
  `public.decision_alerta`, `public.metricas_modelo` e
  `interno.perfil_vuelo`. Una publicación equivocada del modelo o una decisión
  de alerta registrada **no se corrigen reescribiendo**: se corrigen publicado
  un lote nuevo (con otra `version_modelo`) o recreando la base.
- **No hay migraciones «hacia abajo».** La cadena de §2 no tiene `down`. Volver
  a un esquema anterior significa crear una base nueva y volver a aplicar lo que
  corresponda; no existe un `drop` documentado ni soportado.
- **Los datos generados no se re-datan.** El generador avanza una ventana
  anclada al despliegue y nunca retrocede el reloj (`ancla_utc` queda fija). Si
  el cron estuvo parado más de 24 h, el tramo no materializado queda registrado
  en `generador_ventana_omitida` con `motivo = 'ATRASO_MAYOR_A_24H'`: el hueco
  es visible y no se rellena hacia atrás.

### 6.3 Procedimiento de pausa total (mantenimiento)

1. `select cron.alter_job(<jobid>, active => false);` — detiene la generación;
   con los `jobid` del generador, del detector y del despacho (§4.2), detiene la
   agenda completa.
2. `alter role latam_api nopassword;` — corta el acceso del servicio web (§0.2).
3. Opcional: retirar `DATABASE_URL` en Railway para que el servicio publique
   `503` en las rutas de datos en lugar de intentar conectar.
4. Para reanudar: `\password latam_api`, restaurar `DATABASE_URL` y
   `select cron.alter_job(<jobid>, active => true);` (o
   `select public.activar_cron_simulacion();`).
5. Comprobar con §4.2 y §5.1–§5.4 que la agenda y el servicio volvieron.

### 6.4 Reconstrucción desde cero (única vuelta atrás real)

1. Crear un proyecto/base nuevos y aplicar §1 (precondiciones) y §2 (cadena de
   migraciones) en ese orden.
2. Ejecutar §3 completo (semilla, publicación, perfiles, inicialización).
3. Volver a desplegar el servicio con un `DATABASE_URL` que sea miembro del
   `api_app` **nuevo** (el login viejo no sirve en la base nueva: se crea por
   base).
4. Activar la agenda (§4) y repetir la verificación (§5).

El proyecto viejo se deja intacto hasta que la verificación del nuevo esté
completa: no hay migración de datos entre ambos, y no la hay por diseño
(las tablas de solo anexado y la semilla congelada no se copian ni se editan).

---

## 7. Verificación de este documento

Al redactar esta página se comprobó, contra el árbol de trabajo, que la lista de
migraciones del §2 coincide con los archivos reales de `api/migraciones/` y con
el plan que aplica el script:

```bash
ORDEN="001_esquema 002_rls 003_alerta 004_simulacion 005_puntaje_riesgo \
006_consultas 007_publicacion_riesgo 009_consulta_fuente_opcional 010_generador \
008_cron 011_decision_alerta 012_metricas_modelo 013_perfil_vuelo \
014_operador_asignacion 015_detector_alertas 016_nombre_zona \
017_documento_conocimiento 018_verdad_simulacion"
for n in $ORDEN; do test -f "api/migraciones/$n.sql" && echo "ok   $n" || echo "FALTA $n"; done

# El plan que imprime el script es exactamente este orden.
bash api/datos/aplicar_esquema.sh --seco \
  | sed -n 's|^ *[0-9][0-9]*\. api/migraciones/\(.*\)\.sql$|\1|p' > /tmp/plan.txt
echo $ORDEN | tr ' ' '\n' | diff /tmp/plan.txt - && echo "el plan del script coincide con §2"

# Cada nombre del orden aparece documentado en esta página.
for n in $ORDEN; do grep -q "api/migraciones/$n.sql" api/datos/APLICACION.md \
  || echo "NO DOCUMENTADO $n"; done

# Lo que queda fuera de la cadena es solo lo que el plan no aplica.
ls api/migraciones/*.sql | sed 's|.*/||; s|\.sql$||' | grep -vxF -f /tmp/plan.txt
```

Resultado observado: los **18** nombres existen (`ok` en los 18), ningún `FALTA`,
el plan de `aplicar_esquema.sh --seco` imprime ese mismo orden sin diferencias y
ningún nombre sale como `NO DOCUMENTADO`. El último comando devuelve un solo
archivo, `019_riesgo_simulacion.sql`: es el único que está en el directorio y **no**
pertenece a esta cadena, porque se aplica como paso de despliegue independiente
(`DESPLIEGUE.md` §2.1).

El orden no es el numérico en un solo punto: la pareja `008`/`010`, explicada en
la cabecera de §2 (la agenda de `008` llama a la función que instala `010`).
`014` y `015` cierran el plan porque dependen de `008` y de `010`
respectivamente, `016` lo sigue por su posición en la cadena (usa las funciones
de `002` y no usa objetos de `015`), `017` va después porque muda el catálogo del
Copiloto y no usa objetos de las anteriores, y `018` cierra la cadena porque
reemplaza la función de generación de `015`: la cadena es aditiva y no se
reordena.
