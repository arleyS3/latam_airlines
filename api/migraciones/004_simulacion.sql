-- 004_simulacion.sql · avance idempotente de la simulación (S8 · T13 de
-- odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.4 (una sola función para el manual y el cron, una
-- transacción por avance, `pg_advisory_xact_lock`, clave de idempotencia,
-- `TERMINAL` congela, `interno.verdad_simulacion` no se escribe desde aquí),
-- §5.5 (forma de `datos`, repetición de `Idempotency-Key`, `CONFLICTO_IDEMPOTENCIA`
-- y no-op terminal) y §8 (RLS, mínimo privilegio, `api_app` sin escrituras de
-- tabla, `service_role` solo para importador y migraciones).
--
-- Alcance de esta migración: la simulación de demostración **solo mueve su
-- propio reloj**. La línea de tiempo histórica ya está completa en
-- `evento_escaneo`, `alerta`, `incidencia` y `caso_busqueda` (T04–T09); por eso
-- esta función **no inserta ni actualiza** la semilla, ni `interno.verdad_simulacion`.
-- Tampoco publica la ruta HTTP (T13 la implementa con este contrato) ni agenda
-- el cron (T14 llamará a `public.avanzar_simulacion` sin duplicar lógica).
--
-- Qué deja instalado, en orden:
--
--   1. `public.simulacion`: una fila por simulación con el reloj de
--      demostración (`paso`, `reloj_utc`, `estado`) y la ventana fija del
--      escenario (`inicio_utc`, `fin_utc`).
--   2. `public.simulacion_ejecucion`: el registro de idempotencia. Guarda, por
--      `(simulación, origen, alcance, clave)`, la huella y la carga canónica
--      solicitadas y la respuesta completa de `datos`, para que una repetición
--      devuelva lo mismo con `idempotente: true`.
--   3. `public.inicializar_simulacion()`: inicialización **explícita** después
--      de cargar la semilla. Falla con un error claro si falta la carga (no
--      inventa una línea de tiempo) y rechaza una segunda inicialización.
--   4. `public.avanzar_simulacion(...)`: la única función de avance, para la
--      ruta manual y para el cron.
--   5. Revocaciones explícitas sobre estos objetos concretos (tablas, secuencia
--      y funciones), incluidas las que Supabase concede por defecto a `anon` y
--      `authenticated`; los default ACL y los objetos ajenos no se tocan.
--
-- Inicialización del reloj (decisión de esta unidad):
--
--   · `inicio_utc` = límite de 5 minutos (UTC) anterior o igual a la primera
--     lectura confirmada o alerta. Si esa primera fila cae **justo** en el
--     límite, se arranca un paso completo antes: el reloj siempre queda
--     estrictamente antes de la primera fila y su primer intervalo
--     `(inicio, inicio + 5 min]` la incluye. Nunca se inventa actividad.
--   · `fin_utc` = mayor instante del escenario entre escaneos, alertas,
--     reportes de incidencia y resoluciones de incidencia.
--   · Faltan las tablas, están vacías las lecturas o las alertas, o la ventana
--     no tiene pasos ⇒ error explícito (`LAT05`), sin escribir nada.
--
-- Avance (decisiones verificadas por `api/pruebas/simulacion_db/`):
--
--   · Intervalos de 5 minutos. `p_pasos` es el presupuesto de intervalos y el
--     reloj avanza hasta `min(reloj + p_pasos * 5 min, fin_utc, p_hasta_utc)`:
--     `p_hasta_utc` es un **tope**, no un salto (con `p_pasos = 1` se avanza un
--     solo intervalo aunque el tope esté una hora después).
--   · `paso` cuenta los intervalos efectivamente recorridos: si el tope corta a
--     mitad del último intervalo, ese intervalo parcial cuenta y el reloj queda
--     en el tope. Un tope igual al reloj no avanza; uno anterior se rechaza
--     (`LAT02`) mientras la simulación siga `EN_CURSO`.
--   · Los campos heredados de §5.5 son **conteos de visibilidad**, no filas
--     generadas: `eventos_generados` cuenta los escaneos `CONFIRMADO` con
--     `fecha_hora_utc` en `(reloj_anterior, reloj_nuevo]` y `alertas_generadas`
--     las alertas con `fecha_alerta_utc` en ese mismo intervalo. RLS ya aplica
--     `fecha <= corte`, así que lo que el panel gana al mover el reloj es
--     exactamente lo que aquí se cuenta.
--   · `TERMINAL` se alcanza cuando el reloj llega a `fin_utc`: `paso` y
--     `reloj_utc` se congelan, `proximo_paso_utc` es `null` y las llamadas
--     posteriores son no-ops idempotentes (`idempotente: true`) que igual
--     registran su clave para que el conflicto de una carga distinta siga
--     siendo detectable.
--
-- Firma: `avanzar_simulacion(p_pasos, p_clave_idempotencia, p_origen,
-- p_alcance, p_hasta_utc)`. Los tres primeros son los de §7.4 y conservan su
-- orden, así que la llamada posicional del cron (`1, clave, 'CRON'`) sigue
-- valiendo; los dos últimos son opcionales y añaden el alcance del principal y
-- el tope de la llamada, que los tres originales no pueden expresar.
--
-- Idempotencia y concurrencia (una sola autoridad: esta función):
--
--   · `pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(<simulación>))`
--     serializa todas las llamadas de la misma simulación: la relectura de la
--     clave y la escritura del reloj ocurren bajo el cerrojo, en una sola
--     transacción. El cron y la ruta manual compiten por el mismo cerrojo: no
--     hay doble deduplicación en la capa HTTP.
--   · La clave se busca por `(simulación, origen, alcance, clave)`. El alcance
--     lo fija la ruta ya autenticada para `MANUAL` (el `sub` del JWT, UUID) y es
--     un espacio confiable aparte (`cron`) para el planificador: la misma clave
--     de dos principales, o de un principal y el cron, son registros distintos.
--   · Repetir alcance + clave con la misma carga canónica devuelve el `datos`
--     original con `idempotente: true` y no vuelve a escribir. Con otra carga
--     levanta `LAT01` (el futuro router lo publica como
--     `CONFLICTO_IDEMPOTENCIA`, 409) sin tocar el reloj ni el registro previo.
--   · La huella es SHA-256 del texto canónico de `jsonb` de
--     `{pasos, hasta_utc}`: `jsonb` normaliza el orden de claves y el
--     `hasta_utc` se formatea en UTC, así que el mismo cuerpo da la misma
--     huella en cualquier sesión. Se guarda la carga además de la huella para
--     que el diagnóstico no dependa de recalcularla.
--
-- Códigos propios (documentados en `api/datos/SIMULACION.md`):
--   LAT01 conflicto de idempotencia · LAT02 tope anterior al reloj ·
--   LAT03 simulación no inicializada · LAT04 ya inicializada ·
--   LAT05 semilla ausente o vacía. Los argumentos fuera de rango usan 22023 y
--   la falta de identidad o de contexto autorizado usa 42501 (futuro 403).
--
-- Identidad de sesión (frontera de confianza, no `p_origen`):
--
--   `p_origen` lo elige quien llama, así que por sí solo no autoriza nada. El
--   cron exige además una **identidad de sesión confiable**: `service_role`, el
--   rol dueño de estas funciones (migraciones/importador) o un superusuario.
--   La comprobación vive en `public.sesion_confiable()` y compara `session_user`
--   —el rol de login real, que ni `SET ROLE` ni una función `security definer`
--   cambian—, nunca `current_user` (dentro del definer es el dueño, así que
--   compararlo consigo mismo no distingue a nadie) ni los claims (los fija la
--   propia sesión, de modo que un login del API podría fijarlos).
--
--   El avance `MANUAL` es el camino del API y exige el **contexto de operador ya
--   verificado por la ruta** (§8): `app_metadata.rol = operador`, aeropuerto SCL
--   o LIM, `sub` presente y `p_alcance` igual a ese `sub`. Es el mismo límite de
--   confianza que usan las políticas RLS: RLS no autoriza a quien no puede leer,
--   y el avance no autoriza a quien no tiene contexto de operador. Un login
--   miembro de `api_app` puede avanzar manualmente con ese contexto, pero no
--   puede declararse planificador.
--
-- Se aplica una sola vez por base, después de `003_alerta.sql` (la línea de
-- tiempo necesita las alertas), en una única transacción.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/004_simulacion.sql
--   psql "$DATABASE_URL_LOCAL" -c 'select public.inicializar_simulacion();'

begin;

-- ---------------------------------------------------------------------------
-- simulacion: el reloj de demostración y la ventana fija del escenario
-- ---------------------------------------------------------------------------
create table public.simulacion (
    simulacion_id  text        not null,
    paso           integer     not null default 0,
    estado         text        not null default 'EN_CURSO',
    reloj_utc      timestamptz not null,
    inicio_utc     timestamptz not null,
    fin_utc        timestamptz not null,
    actualizado_en timestamptz not null default now(),
    constraint simulacion_pk primary key (simulacion_id),
    constraint simulacion_id_formato check (simulacion_id ~ '^SIM-[A-Z0-9-]+$'),
    constraint simulacion_paso_no_negativo check (paso >= 0),
    constraint simulacion_estado_catalogo check (estado in ('EN_CURSO', 'TERMINAL')),
    constraint simulacion_ventana check (inicio_utc < fin_utc),
    -- El reloj arranca en un límite de 5 minutos UTC y nunca sale de la ventana.
    -- `date_bin` es inmutable (a diferencia de `extract(epoch …)`, que es
    -- STABLE y no se admite en un CHECK).
    constraint simulacion_inicio_en_limite check (
        inicio_utc = date_bin('5 minutes', inicio_utc, '2000-01-01T00:00:00Z'::timestamptz)
    ),
    constraint simulacion_reloj_en_rango check (
        reloj_utc >= inicio_utc and reloj_utc <= fin_utc
    ),
    -- `TERMINAL` es exactamente haber llegado al final: se congela ahí.
    constraint simulacion_terminal_en_el_final check (
        (estado = 'TERMINAL') = (reloj_utc = fin_utc)
    )
);

comment on table public.simulacion is
    'Reloj de demostración por simulación: paso, reloj y ventana fija (inicio/fin) del escenario. Solo lo mueve public.avanzar_simulacion.';
comment on column public.simulacion.paso is
    'Intervalos de 5 minutos efectivamente recorridos desde inicio_utc. No es el número de llamadas.';
comment on column public.simulacion.inicio_utc is
    'Límite de 5 minutos UTC estrictamente anterior a la primera lectura o alerta de la semilla.';
comment on column public.simulacion.fin_utc is
    'Mayor instante del escenario (escaneo, alerta, reporte o resolución de incidencia). Al llegar, la simulación es TERMINAL.';
comment on column public.simulacion.reloj_utc is
    'Reloj de demostración. Arranca en inicio_utc y avanza en intervalos de 5 minutos, recortado por fin_utc y por el tope de la llamada.';

-- ---------------------------------------------------------------------------
-- simulacion_ejecucion: idempotencia por alcance + clave
-- ---------------------------------------------------------------------------
create table public.simulacion_ejecucion (
    ejecucion_id        bigint      generated always as identity,
    simulacion_id       text        not null,
    origen              text        not null,
    alcance             text        not null,
    clave_idempotencia  text        not null,
    huella_carga        text        not null,
    carga               jsonb       not null,
    respuesta           jsonb       not null,
    ejecutado_en        timestamptz not null default now(),
    constraint simulacion_ejecucion_pk primary key (ejecucion_id),
    -- El alcance forma parte de la clave: principal (MANUAL) o el espacio
    -- confiable del planificador (CRON). Nunca se deduplica solo por la clave
    -- que envía el cliente.
    constraint simulacion_ejecucion_clave_unica unique (
        simulacion_id, origen, alcance, clave_idempotencia
    ),
    constraint simulacion_ejecucion_simulacion_fk foreign key (simulacion_id)
        references public.simulacion (simulacion_id),
    constraint simulacion_ejecucion_origen_catalogo check (origen in ('MANUAL', 'CRON')),
    -- El principal se normaliza a minúsculas en la función; el cron usa 'cron'.
    constraint simulacion_ejecucion_alcance_formato check (
        alcance = lower(alcance) and length(alcance) between 1 and 128
    ),
    constraint simulacion_ejecucion_clave_formato check (
        clave_idempotencia = btrim(clave_idempotencia)
        and length(clave_idempotencia) between 1 and 200
    ),
    constraint simulacion_ejecucion_huella_formato check (huella_carga ~ '^[0-9a-f]{64}$'),
    constraint simulacion_ejecucion_carga_forma check (jsonb_typeof(carga) = 'object'),
    -- La respuesta guardada es exactamente el `datos` de §5.5: ocho campos.
    -- Quitar los ocho nombres debe dejar el objeto vacío: así no sobra ninguna
    -- clave (no hay `jsonb_object_length` en el catálogo de Postgres).
    constraint simulacion_ejecucion_respuesta_forma check (
        jsonb_typeof(respuesta) = 'object'
        and respuesta ?& array[
            'simulacion_id', 'paso', 'reloj_utc', 'estado', 'idempotente',
            'eventos_generados', 'alertas_generadas', 'proximo_paso_utc'
        ]
        and respuesta - array[
            'simulacion_id', 'paso', 'reloj_utc', 'estado', 'idempotente',
            'eventos_generados', 'alertas_generadas', 'proximo_paso_utc'
        ] = '{}'::jsonb
    )
);

comment on table public.simulacion_ejecucion is
    'Registro de idempotencia del avance: carga y huella canónicas más el `datos` completo por (simulación, origen, alcance, clave).';
comment on column public.simulacion_ejecucion.alcance is
    'Principal autenticado que fija la ruta (MANUAL, UUID en minúsculas) o el espacio confiable del cron (CRON).';
comment on column public.simulacion_ejecucion.huella_carga is
    'SHA-256 del texto canónico jsonb de {pasos, hasta_utc} solicitados; otra huella con la misma clave es conflicto (LAT01).';
comment on column public.simulacion_ejecucion.respuesta is
    'El `datos` original de ocho campos. La repetición lo devuelve con idempotente: true y no vuelve a escribir el reloj.';

-- RLS activa en todas las tablas de public (§8). Sin políticas y sin
-- privilegios de escritura: el API solo entra por las funciones `security
-- definer`, de modo que ninguna ruta pueda escribir el reloj por SQL directo.
alter table public.simulacion enable row level security;
alter table public.simulacion_ejecucion enable row level security;

-- ---------------------------------------------------------------------------
-- Identidad de sesión confiable (planificador, importador y migraciones)
-- ---------------------------------------------------------------------------
create function public.sesion_confiable()
returns boolean
language sql
stable
set search_path = pg_catalog
as $$
    -- `session_user` es el rol de login real: ningún `SET ROLE` lo cambia y una
    -- función `security definer` tampoco lo sustituye. Se compara contra:
    --
    --   · el dueño de esta función, es decir el rol de migraciones que aplicó
    --     004_simulacion.sql (planificador local, importador y migraciones);
    --   · un superusuario de la base;
    --   · un rol miembro de `service_role`, el rol de servicio del proyecto.
    --
    -- No se usan los claims: los fija la propia sesión. Tampoco `current_user`:
    -- dentro de una función `security definer` es el dueño, no el llamador.
    select exists (
               select 1
                 from pg_proc p
                where p.oid = 'public.sesion_confiable()'::regprocedure
                  and p.proowner = session_user::text::regrole::oid
           )
        or exists (
               select 1
                 from pg_roles r
                where r.rolname = session_user
                  and r.rolsuper
           )
        or (
               to_regrole('service_role') is not null
               and pg_has_role(session_user, 'service_role', 'MEMBER')
           )
$$;

comment on function public.sesion_confiable() is
    'Identidad de sesión confiable para operar el reloj: dueño de las migraciones, superusuario o miembro de service_role, comparando session_user (nunca current_user ni los claims).';

-- ---------------------------------------------------------------------------
-- Inicialización explícita, después de cargar la semilla
-- ---------------------------------------------------------------------------
create function public.inicializar_simulacion()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, interno
as $$
declare
    v_sim_id   constant text := 'SIM-PILOTO-2026';
    v_faltan   text := '';
    v_minimo   timestamptz;
    v_scan_min timestamptz;
    v_alerta_min timestamptz;
    v_inicio   timestamptz;
    v_fin      timestamptz;
begin
    -- La inicialización es del importador y de las migraciones, no del API. La
    -- guarda de identidad es defensa en profundidad: aunque una concesión
    -- equivocada diera EXECUTE al API, esta sesión no inicializa.
    if not public.sesion_confiable() then
        raise exception 'la inicialización exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role inicializan la simulación.',
                  hint = 'El API no inicializa el reloj: lo hace el importador o una migración.';
    end if;

    -- El cerrojo es el mismo del avance: dos inicializaciones simultáneas se
    -- serializan y la segunda choca con la PK, no con una fila a medio escribir.
    perform pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(v_sim_id));

    -- 1. Estructura mínima: sin estas tablas no hay línea de tiempo posible y
    --    se falla cerrado en vez de inventarla.
    if to_regclass('public.evento_escaneo') is null then
        v_faltan := v_faltan || 'evento_escaneo ';
    end if;
    if to_regclass('public.alerta') is null then
        v_faltan := v_faltan || 'alerta ';
    end if;
    if to_regclass('public.incidencia') is null then
        v_faltan := v_faltan || 'incidencia ';
    end if;
    if v_faltan <> '' then
        raise exception 'faltan tablas de la semilla: %(aplica 001_esquema.sql y 003_alerta.sql)', v_faltan
            using errcode = 'LAT05',
                  hint = 'Carga la semilla con api/datos/importar.py antes de inicializar la simulación.';
    end if;

    -- 2. Semilla cargada: escaneos y alertas son obligatorios. Sin ellos no se
    --    puede situar ni el inicio ni el final del reloj.
    select min(fecha_hora_utc) into v_scan_min from public.evento_escaneo;
    select min(fecha_alerta_utc) into v_alerta_min from public.alerta;

    if v_scan_min is null then
        raise exception 'la semilla no tiene escaneos: public.evento_escaneo está vacía'
            using errcode = 'LAT05',
                  hint = 'Importa datasets/base/eventos_escaneo.csv antes de inicializar la simulación.';
    end if;
    if v_alerta_min is null then
        raise exception 'la semilla no tiene alertas: public.alerta está vacía'
            using errcode = 'LAT05',
                  hint = 'Importa datasets/agentes/alertas.csv antes de inicializar la simulación.';
    end if;

    -- 3. Inicio: límite de 5 minutos UTC anterior a la primera fila. Si la fila
    --    cae justo en el límite, un paso completo antes, para que quede
    --    estrictamente después del reloj y su intervalo la cuente.
    v_minimo := least(v_scan_min, v_alerta_min);
    v_inicio := (
        date_trunc('hour', v_minimo at time zone 'UTC')
        + make_interval(
            mins => ((extract(minute from (v_minimo at time zone 'UTC')))::integer / 5) * 5
          )
    ) at time zone 'UTC';
    if v_inicio = v_minimo then
        v_inicio := v_inicio - interval '5 minutes';
    end if;

    -- 4. Final: el mayor instante del escenario. `greatest` ignora los NULL,
    --    así que una incidencia sin resolución o una tabla de incidencias vacía
    --    no impide el cálculo; una ventana sin pasos sí se rechaza.
    select greatest(
        (select max(fecha_hora_utc) from public.evento_escaneo),
        (select max(fecha_alerta_utc) from public.alerta),
        (select max(fecha_reporte_utc) from public.incidencia),
        (select max(fecha_resolucion_utc) from public.incidencia)
    ) into v_fin;

    if v_fin is null or v_fin <= v_inicio then
        raise exception 'la ventana del escenario no tiene pasos: inicio % y fin %',
            v_inicio, v_fin
            using errcode = 'LAT05',
                  hint = 'Revisa la semilla: el final debe ser posterior al inicio del reloj.';
    end if;

    -- 5. Una sola inicialización: reinicializar cambiaría la línea de tiempo ya
    --    observada por los clientes. La semilla es inmutable y no se recalcula.
    if exists (select 1 from public.simulacion where simulacion_id = v_sim_id) then
        raise exception 'la simulación % ya está inicializada', v_sim_id
            using errcode = 'LAT04',
                  hint = 'Borra la simulación solo si vas a recargar la semilla desde cero.';
    end if;

    insert into public.simulacion (
        simulacion_id, paso, estado, reloj_utc, inicio_utc, fin_utc
    ) values (
        v_sim_id, 0, 'EN_CURSO', v_inicio, v_inicio, v_fin
    );

    return jsonb_build_object(
        'simulacion_id', v_sim_id,
        'paso', 0,
        'reloj_utc', to_char(v_inicio at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
        'estado', 'EN_CURSO',
        'inicio_utc', to_char(v_inicio at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
        'fin_utc', to_char(v_fin at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    );
end;
$$;

comment on function public.inicializar_simulacion() is
    'Inicializa el reloj de demostración tras cargar la semilla (falla con LAT05 si falta) y rechaza una segunda inicialización (LAT04).';

-- ---------------------------------------------------------------------------
-- Avance: la única función para el manual y el cron
-- ---------------------------------------------------------------------------
create function public.avanzar_simulacion(
    p_pasos integer default 1,
    p_clave_idempotencia text default null,
    p_origen text default 'MANUAL',
    p_alcance text default null,
    p_hasta_utc timestamptz default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, interno
as $$
declare
    v_sim_id    constant text := 'SIM-PILOTO-2026';
    v_origen    text := p_origen;
    v_alcance   text;
    v_pasos     integer;
    v_clave     text;
    v_carga     jsonb;
    v_huella    text;
    v_previa    public.simulacion_ejecucion;
    v_paso      integer;
    v_estado    text;
    v_reloj     timestamptz;
    v_fin       timestamptz;
    v_objetivo  timestamptz;
    v_avanzados integer;
    v_eventos   integer;
    v_alertas   integer;
    v_datos     jsonb;
begin
    -- 1. Parámetros: catálogo cerrado y alcance según el disparador.
    if v_origen is null or v_origen not in ('MANUAL', 'CRON') then
        raise exception 'origen fuera del catálogo: %', coalesce(v_origen, '(nulo)')
            using errcode = '22023',
                  hint = 'Usa MANUAL (ruta autenticada) o CRON (agenda confiable).';
    end if;

    -- 1a. Forma de los argumentos: no depende de la identidad, así que un
    --     error de forma es determinista para cualquier llamador.
    if v_origen = 'MANUAL' then
        -- El alcance lo entrega la guarda de la ruta ya autenticada (§8): el
        -- `sub` del JWT. La función no deduce identidad de la petición; exige
        -- la forma canónica para que ningún principal pueda ocupar el espacio
        -- del planificador ni un alcance arbitrario.
        if p_alcance is null
           or btrim(p_alcance) !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        then
            raise exception 'el avance manual exige el principal autenticado (UUID) como alcance'
                using errcode = '22023',
                      hint = 'La ruta pasa p_alcance con el sub del JWT ya verificado; nunca un valor de la petición.';
        end if;
        v_alcance := lower(btrim(p_alcance));
    else
        if p_alcance is not null then
            raise exception 'el avance CRON usa el espacio confiable del planificador y no acepta un alcance de principal'
                using errcode = '22023',
                      hint = 'T14 llama a esta función con p_origen => ''CRON'' y sin p_alcance.';
        end if;
        v_alcance := 'cron';
    end if;

    v_pasos := coalesce(p_pasos, 1);
    if v_pasos < 1 or v_pasos > 100000 then
        raise exception 'p_pasos fuera de rango: %', v_pasos
            using errcode = '22023',
                  hint = 'Entre 1 y 100000 intervalos de 5 minutos por llamada.';
    end if;

    v_clave := nullif(btrim(coalesce(p_clave_idempotencia, '')), '');
    if v_clave is not null
       and (length(v_clave) > 200 or v_clave ~ '[[:space:]]')
    then
        raise exception 'clave de idempotencia inválida'
            using errcode = '22023',
                  hint = 'Sin espacios y con 200 caracteres como máximo.';
    end if;

    -- 1b. Identidad y contexto autorizado. Se comprueban antes del cerrojo y
    --     de cualquier lectura o escritura del reloj: un rechazo no deja
    --     estado, ni cerrojo, ni asociación de idempotencia.
    if v_origen = 'MANUAL' then
        -- Contexto de operador ya verificado por la ruta (§8): el mismo límite
        -- de confianza que las políticas RLS. El alcance no puede inventarse ni
        -- desviarse del `sub` de la sesión.
        if seguridad.rol() is distinct from 'operador'
           or seguridad.aeropuerto() is null
           or seguridad.uid() is null
           or v_alcance <> seguridad.uid()::text
        then
            raise exception 'el avance manual exige el contexto de un operador ya verificado por la ruta'
                using errcode = '42501',
                      detail = 'Se requiere app_metadata.rol = operador, aeropuerto SCL o LIM y sub igual al alcance.',
                      hint = 'La ruta fija request.jwt.claims en la transacción con el JWT verificado; la función no deduce identidad de la petición.';
        end if;
    else
        -- `p_origen` lo elige el llamador: el cron exige además una identidad de
        -- sesión confiable. No se apoya en claims, que la propia sesión fija.
        if not public.sesion_confiable() then
            raise exception 'el origen CRON exige una identidad de sesión confiable (planificador)'
                using errcode = '42501',
                      detail = 'Solo service_role, el rol de migraciones (dueño) o un superusuario ejecutan el cron.',
                      hint = 'T14 debe agendar con una identidad de planificador explícita, nunca con el login del API.';
        end if;
    end if;

    -- 2. Cerrojo por simulación: serializa la relectura de la clave, la lectura
    --    del reloj y la escritura. El cron y la ruta manual lo comparten.
    perform pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(v_sim_id));

    -- 3. Carga canónica y huella. `jsonb` normaliza el orden de claves y el
    --    tope se formatea en UTC: mismo cuerpo ⇒ misma huella en toda sesión.
    v_carga := jsonb_build_object(
        'pasos', v_pasos,
        'hasta_utc', case
            when p_hasta_utc is null then null
            else to_char(p_hasta_utc at time zone 'UTC',
                         'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
        end
    );
    v_huella := encode(sha256(convert_to(v_carga::text, 'UTF8')), 'hex');

    -- 4. Repetición o conflicto, antes de tocar el reloj.
    if v_clave is not null then
        select * into v_previa
          from public.simulacion_ejecucion
         where simulacion_id = v_sim_id
           and origen = v_origen
           and alcance = v_alcance
           and clave_idempotencia = v_clave;

        if found then
            if v_previa.huella_carga <> v_huella then
                raise exception 'conflicto de idempotencia: la clave ya se usó con otra carga'
                    using errcode = 'LAT01',
                          detail = 'El alcance ya tiene una ejecución con otra huella de carga.',
                          hint = 'El router publica CONFLICTO_IDEMPOTENCIA (409); la clave no se reutiliza.';
            end if;

            return jsonb_set(v_previa.respuesta, '{idempotente}', 'true'::jsonb);
        end if;
    end if;

    -- 5. Estado actual del reloj, bloqueado para esta transacción.
    select paso, estado, reloj_utc, fin_utc
      into v_paso, v_estado, v_reloj, v_fin
      from public.simulacion
     where simulacion_id = v_sim_id
       for update;

    if not found then
        raise exception 'la simulación % no está inicializada', v_sim_id
            using errcode = 'LAT03',
                  hint = 'Ejecuta select public.inicializar_simulacion(); después de cargar la semilla.';
    end if;

    -- 6. TERMINAL congela: no-op idempotente, pero la clave se registra igual
    --    para que una carga distinta con la misma clave siga siendo conflicto.
    if v_estado = 'TERMINAL' then
        v_datos := jsonb_build_object(
            'simulacion_id', v_sim_id,
            'paso', v_paso,
            'reloj_utc', to_char(v_reloj at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'estado', 'TERMINAL',
            'idempotente', true,
            'eventos_generados', 0,
            'alertas_generadas', 0,
            'proximo_paso_utc', null
        );

        if v_clave is not null then
            insert into public.simulacion_ejecucion (
                simulacion_id, origen, alcance, clave_idempotencia,
                huella_carga, carga, respuesta
            ) values (
                v_sim_id, v_origen, v_alcance, v_clave,
                v_huella, v_carga, v_datos
            );
        end if;

        return v_datos;
    end if;

    -- 7. Tope opcional: no puede estar detrás del reloj; igual significa que no
    --    hay progreso (no es error).
    if p_hasta_utc is not null and p_hasta_utc < v_reloj then
        raise exception 'el tope hasta_utc (%) es anterior al reloj de la simulación (%)',
            to_char(p_hasta_utc at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            to_char(v_reloj at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
            using errcode = 'LAT02',
                  hint = 'El tope solo puede recortar el avance, nunca retroceder el reloj.';
    end if;

    -- 8. Objetivo: presupuesto de intervalos de 5 minutos, recortado por el
    --    final del escenario y por el tope. Es un tope, no un salto.
    v_objetivo := least(
        v_reloj + make_interval(mins => v_pasos * 5),
        v_fin,
        coalesce(p_hasta_utc, v_fin)
    );

    -- 9. Intervalos efectivamente recorridos: el último intervalo parcial
    --    recortado por el tope o por el final también cuenta.
    if v_objetivo > v_reloj then
        v_avanzados := (ceil(extract(epoch from (v_objetivo - v_reloj)) / 300))::integer;
    else
        v_avanzados := 0;
    end if;

    -- 10. Campos heredados de §5.5: lo que pasa a ser visible en
    --     (reloj_anterior, reloj_nuevo]. No se genera ninguna fila.
    select count(*) into v_eventos
      from public.evento_escaneo
     where resultado_lectura = 'CONFIRMADO'
       and fecha_hora_utc > v_reloj
       and fecha_hora_utc <= v_objetivo;

    select count(*) into v_alertas
      from public.alerta
     where fecha_alerta_utc > v_reloj
       and fecha_alerta_utc <= v_objetivo;

    -- 11. Escritura del reloj (solo si hubo progreso) y respuesta completa.
    if v_avanzados > 0 then
        v_paso := v_paso + v_avanzados;
        v_reloj := v_objetivo;
        v_estado := case when v_reloj >= v_fin then 'TERMINAL' else 'EN_CURSO' end;

        update public.simulacion
           set paso = v_paso,
               reloj_utc = v_reloj,
               estado = v_estado,
               actualizado_en = now()
         where simulacion_id = v_sim_id;
    end if;

    v_datos := jsonb_build_object(
        'simulacion_id', v_sim_id,
        'paso', v_paso,
        'reloj_utc', to_char(v_reloj at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
        'estado', v_estado,
        'idempotente', false,
        'eventos_generados', v_eventos,
        'alertas_generadas', v_alertas,
        'proximo_paso_utc', case
            when v_estado = 'TERMINAL' then null
            else to_char(
                least(v_reloj + interval '5 minutes', v_fin) at time zone 'UTC',
                'YYYY-MM-DD"T"HH24:MI:SS"Z"'
            )
        end
    );

    -- 12. Registro de idempotencia y respuesta se confirman juntos: si el
    --     INSERT falla, la transacción revierte también el reloj.
    if v_clave is not null then
        insert into public.simulacion_ejecucion (
            simulacion_id, origen, alcance, clave_idempotencia,
            huella_carga, carga, respuesta
        ) values (
            v_sim_id, v_origen, v_alcance, v_clave,
            v_huella, v_carga, v_datos
        );
    end if;

    return v_datos;
end;
$$;

comment on function public.avanzar_simulacion(integer, text, text, text, timestamptz) is
    'Única función de avance (manual y cron): mueve el reloj en intervalos de 5 minutos con cerrojo por simulación, idempotencia por alcance y clave, y estado terminal congelado. No escribe la semilla ni interno.verdad_simulacion.';

-- ---------------------------------------------------------------------------
-- ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- Las tablas nuevas no tienen privilegios heredados de 001, pero el proyecto
-- Supabase concede por defecto a `anon` y `authenticated` sobre las tablas de
-- `public`, y toda función nace con EXECUTE para PUBLIC. Se retira **solo**
-- sobre estos objetos, sin tocar los default ACL (afectarían objetos ajenos),
-- igual que 002 y 003.
revoke all on public.simulacion, public.simulacion_ejecucion from public;
revoke all on public.simulacion, public.simulacion_ejecucion from api_app;
revoke all on sequence public.simulacion_ejecucion_ejecucion_id_seq from public;
revoke all on sequence public.simulacion_ejecucion_ejecucion_id_seq from api_app;

revoke all on function public.inicializar_simulacion() from public;
revoke all on function public.inicializar_simulacion() from api_app;
revoke all on function public.avanzar_simulacion(integer, text, text, text, timestamptz)
    from public;
revoke all on function public.avanzar_simulacion(integer, text, text, text, timestamptz)
    from api_app;
revoke all on function public.sesion_confiable() from public;
revoke all on function public.sesion_confiable() from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.simulacion, public.simulacion_ejecucion from %I', v_rol);
        execute format(
            'revoke all on sequence public.simulacion_ejecucion_ejecucion_id_seq from %I', v_rol);
        execute format(
            'revoke all on function public.inicializar_simulacion() from %I', v_rol);
        execute format(
            'revoke all on function public.avanzar_simulacion(integer, text, text, text, '
            'timestamptz) from %I', v_rol);
        execute format(
            'revoke all on function public.sesion_confiable() from %I', v_rol);
    end loop;
end
$$;

-- API (§8): solo puede avanzar. No inicializa, no lee ni escribe las tablas y
-- no necesita privilegios sobre ellas: la función `security definer` los aporta.
grant execute on function public.avanzar_simulacion(integer, text, text, text, timestamptz)
    to api_app;

-- El cron (§7.4, T14) ejecuta la misma función con `service_role`, el rol de
-- importador y migraciones; el inicializador queda ahí, no en el API. El
-- privilegio no basta: `avanzar_simulacion` exige además una identidad de sesión
-- confiable para `CRON` y contexto de operador verificado para `MANUAL`.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.inicializar_simulacion() to service_role;
        grant execute on function public.avanzar_simulacion(integer, text, text, text,
                                                            timestamptz) to service_role;
    end if;
end
$$;

commit;
