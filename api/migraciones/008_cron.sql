-- 008_cron.sql · agenda el avance de simulación con la misma función (S8 · T14 de
-- odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.4 (el manual y el cron llaman a la **misma** función, una
-- transacción por avance, `pg_advisory_xact_lock`, clave de idempotencia,
-- `TERMINAL` congela) y §8 (RLS, mínimo privilegio, el proceso web usa `api_app`
-- y nunca `service_role`; el login compartido de PostgREST es `authenticator`).
--
-- Alcance de esta migración: **agendar**, no simular. No redefine nada del
-- avance y no escribe ningún reloj: el trabajo agendado es una sola sentencia que
-- llama a `public.avanzar_simulacion_generador(...)` de `010_generador.sql`, la
-- **única** entrada de generación, que es también la que usa el avance manual
-- (`POST /api/v1/simulacion/avanzar` es de T13). Tampoco publica la ruta HTTP.
--
-- Qué deja instalado, en orden:
--
--   1. La guarda de disponibilidad: `pg_cron` debe estar instalado en esta base
--      (y, por la regla del propio pg_cron, esta base debe ser la de
--      `cron.database_name`) y `public.avanzar_simulacion_generador(...)` debe
--      existir. Sin eso la migración falla cerrada con `LAT06` y no deja ningún
--      objeto.
--   2. `public.cron_identidad_confiable(p_rol text)`: evalúa una **identidad de
--      trabajo** con la misma frontera de `public.sesion_confiable()`
--      (superusuario, dueño de las migraciones o miembro de `service_role`) y
--      además rechaza el login del API.
--   3. `public.activar_cron_simulacion()`: la **activación explícita** del
--      trabajo, idempotente por nombre. Es la única vía que agenda algo.
--   4. Revocaciones explícitas sobre estos dos objetos, incluidas las
--      concesiones por defecto del proyecto a `anon` y `authenticated`. Los
--      objetos ajenos y los `ALTER DEFAULT PRIVILEGES` no se tocan.
--
-- Por qué la activación es explícita y no parte de la migración:
--
--   · El trabajo mueve un reloj que solo existe después de cargar la semilla y
--     ejecutar `public.inicializar_simulacion()` (T13). Si la migración agendara
--     por sí sola, el planificador empezaría a correr sobre una base vacía y
--     cada corrida fallaría con `LAT03`: un trabajo rojo cada cinco minutos y
--     ninguna evidencia de que el despliegue quedó bien.
--   · `activar_cron_simulacion()` exige una **identidad de sesión confiable**
--     (`public.sesion_confiable()`, la de 004: `session_user`, nunca
--     `current_user` ni los claims) y una simulación **ya inicializada**. Si la
--     simulación no existe, levanta `LAT03` y no agenda nada: la migración y la
--     activación se confirman o se revierten juntas.
--   · Repetir la activación **actualiza** el mismo trabajo: `cron.schedule`
--     hace *upsert* por `(jobname, username)`, así que un despliegue repetido, un
--     reintento de Railway o una segunda aplicación de esta migración no crean
--     trabajos duplicados. Tras agendar se verifica que quede **un solo**
--     trabajo con ese nombre, con la agenda, el comando, la base y una identidad
--     confiable (`LAT07`); cualquier otra cosa revierte la activación entera.
--
-- Identidad del trabajo (frontera de confianza, no un parámetro):
--
--   `pg_cron` ejecuta cada trabajo con el rol que lo agendó (`cron.job.username`)
--   y `public.avanzar_simulacion_generador(..., 'CRON')` exige además una
--   identidad de sesión confiable: delega en `public.avanzar_simulacion`, que
--   aplica esa guarda antes de mover el reloj. Como la activación es `security
--   definer` del rol de migraciones, `current_user` al agendar es ese dueño: el
--   trabajo queda a nombre del rol de migraciones (o de `service_role` si es
--   quien activa), que es confiable y **distinto de `api_app`**, del login
--   compartido `authenticator`, `anon` y `authenticated`. Nunca se agenda con el
--   login del API: además de la guarda, `api_app` no tiene `EXECUTE` sobre la
--   activación.
--   Un trabajo previo con el mismo nombre pero **otra** identidad no se adopta
--   ni se reescribe. `cron.job` es único por `(jobname, username)` (índice
--   `jobname_username_uniq` de pg_cron 1.6.4), así que `cron.schedule` agrega
--   una **segunda** fila con la identidad del dueño; la verificación de unicidad
--   cuenta dos y la activación falla cerrada con `LAT07`, que aborta la
--   sentencia y revierte la fila propia. El trabajo ajeno queda **intacto**: ni
--   reescrito ni borrado, y no queda trabajo nuevo a medias.
--
--   Recuperación de ese caso: desagendar el trabajo ajeno **por `jobid`** como su
--   `username` o como superusuario (`select cron.unschedule(<jobid>)`) y volver a
--   activar desde una sesión de migraciones. `cron.unschedule('<nombre>')` no
--   sirve aquí: con dos filas del mismo `jobname` solo alcanza la de la
--   identidad que lo ejecuta, y un rol sin privilegios ni siquiera ve el `jobid`
--   ajeno, porque `cron.job` tiene RLS `username = current_user`. El rol de
--   migraciones del proyecto (`postgres` en la imagen de Supabase) tiene
--   `BYPASSRLS`: por eso cuenta el trabajo ajeno y falla cerrada en vez de
--   dejarlo invisible.
--
-- Agenda, UTC y clave:
--
--   · `*/5 * * * *`: un intervalo por paso del simulador (el reloj avanza en
--     intervalos de 5 minutos). `pg_cron` interpreta la agenda en `cron.timezone`
--     (por defecto `GMT`, equivalente a UTC); el despliegue fija `UTC` (ver
--     `api/datos/CRON.md`). Un desfase de zona no cambia el período de 5 minutos.
--   · Clave: `'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI')`,
--     calculada **en UTC explícitamente**, de modo que la clave no depende del
--     `TimeZone` de la sesión del planificador. La misma llamada dentro del mismo
--     minuto es un no-op idempotente del generador: un reintento del
--     planificador no mueve el reloj dos veces ni repite la generación.
--   · El avance usa el espacio de idempotencia `cron` de 004 (alcance `cron`,
--     origen `CRON`), separado del espacio de cada operador; el manual y el cron
--     se serializan con el mismo `pg_advisory_xact_lock`.
--
-- Códigos propios (documentados en `api/datos/CRON.md`):
--   LAT03 la simulación no está inicializada (no se agenda nada) ·
--   LAT06 `pg_cron` no está disponible en esta base, o falta la entrada de
--   generación de 010 ·
--   LAT07 la activación no dejó un único trabajo con la agenda, la base y la
--   identidad esperadas · 42501 identidad de sesión no confiable.
--
-- Orden de aplicación: **después** de `004_simulacion.sql` **y de
-- `010_generador.sql`**, que instala la entrada agendada, y con `pg_cron` ya
-- habilitado en el proyecto. Se aplica una sola vez por base, en su propia
-- transacción; reaplicarla es seguro (no agenda nada) y el trabajo se enciende
-- con la activación explícita:
--
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql
--   psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_simulacion();'
--
-- Uso local (nunca contra una base viva desde este repositorio): ver
-- `api/datos/CRON.md` §2 y §9.

begin;

-- ---------------------------------------------------------------------------
-- Guarda de disponibilidad: sin pg_cron y sin el generador de 010 no hay agenda
-- ---------------------------------------------------------------------------
-- La migración falla **antes** de crear nada: `LAT06` con el motivo y el paso
-- que falta. El propio pg_cron solo permite crear su extensión en la base de
-- `cron.database_name`, así que comprobar `cron.job` en esta base comprueba
-- también que se está agendando desde la base correcta.
do $$
begin
    if to_regclass('cron.job') is null then
        raise exception 'pg_cron no está instalado en esta base'
            using errcode = 'LAT06',
                  detail = 'Falta la extensión pg_cron (esquema cron) en la base actual: sin ella no se puede agendar el avance.',
                  hint = 'Habilita pg_cron en el proyecto (Supabase ya la trae) y aplica 008_cron.sql en la base de cron.database_name.';
    end if;

    if to_regprocedure(
           'public.avanzar_simulacion_generador(integer, text, text, text, '
           'timestamptz, timestamptz)'
       ) is null
       or to_regclass('public.simulacion') is null then
        raise exception 'falta la entrada de generación de 010_generador.sql'
            using errcode = 'LAT06',
                  detail = 'La agenda llama a public.avanzar_simulacion_generador(...) —la misma entrada del avance manual— y exige public.simulacion.',
                  hint = 'Aplica 004_simulacion.sql y 010_generador.sql antes de 008_cron.sql.';
    end if;
end
$$;

-- ---------------------------------------------------------------------------
-- Identidad de trabajo confiable: la misma frontera que sesion_confiable()
-- ---------------------------------------------------------------------------
-- Se evalúa el rol **con el que pg_cron ejecutará el trabajo** (cron.job.username),
-- no la sesión que activa. La frontera es la de 004 (`session_user` contra el
-- dueño de las migraciones, un superusuario o `service_role`), más el rechazo
-- explícito de los logins compartidos del API: `api_app`, `authenticator`,
-- `anon` y `authenticated`. No se exige "no ser miembro de api_app": en el
-- proyecto Supabase el rol de migraciones es miembro de muchos roles (incluido
-- `api_app`) y esa membresía no lo convierte en el login del proceso web.
create or replace function public.cron_identidad_confiable(p_rol text)
returns boolean
language plpgsql
stable
set search_path = pg_catalog
as $$
declare
    v_rol   oid;
    v_dueno oid;
begin
    if p_rol is null then
        return false;
    end if;

    v_rol := to_regrole(p_rol);
    if v_rol is null then
        return false;
    end if;

    -- El proceso web (§8) nunca agenda: ni el login compartido de PostgREST ni
    -- el rol del API ni los roles de los usuarios finales.
    if p_rol in ('api_app', 'authenticator', 'anon', 'authenticated') then
        return false;
    end if;

    -- Misma frontera que public.sesion_confiable(): superusuario, dueño de las
    -- migraciones (dueño de sesion_confiable) o miembro de service_role.
    if exists (select 1 from pg_roles r where r.oid = v_rol and r.rolsuper) then
        return true;
    end if;

    select proowner into v_dueno
      from pg_proc
     where oid = 'public.sesion_confiable()'::regprocedure;
    if v_dueno is not null and v_dueno = v_rol then
        return true;
    end if;

    if to_regrole('service_role') is not null
       and pg_has_role(v_rol, to_regrole('service_role'), 'MEMBER') then
        return true;
    end if;

    return false;
end;
$$;

comment on function public.cron_identidad_confiable(text) is
    'Identidad de trabajo confiable para cron.job.username: superusuario, dueño de las migraciones o miembro de service_role, nunca api_app, authenticator, anon ni authenticated.';

-- ---------------------------------------------------------------------------
-- Activación explícita: idempotente por nombre, sólo tras la inicialización
-- ---------------------------------------------------------------------------
create or replace function public.activar_cron_simulacion()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_sim_id          constant text := 'SIM-PILOTO-2026';
    v_trabajo         constant text := 'latam-avanzar-simulacion';
    v_agenda_pactada  constant text := '*/5 * * * *';
    -- La única sentencia agendada: la misma función del avance manual (§7.4).
    -- Sin argumentos nombrados ni alcance de principal: `CRON` usa su espacio.
    v_comando_pactado constant text := $avance$select public.avanzar_simulacion_generador(1, 'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')$avance$;
    v_previos         integer;
    v_jobid           bigint;
    v_total           integer;
    v_usuario         text;
    v_base            text;
    v_agenda_leida    text;
    v_comando_leido   text;
    v_activo          boolean;
begin
    -- 1. Identidad de sesión confiable: la activación es de migraciones o del
    --    importador, nunca del proceso web (§8). Se comprueba antes de agendar
    --    para que un rechazo no deje trabajo, cerrojo ni estado.
    if not public.sesion_confiable() then
        raise exception 'la activación del cron exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role agendan el avance.',
                  hint = 'Nunca ejecutes la activación con el login compartido del API (authenticator/api_app).';
    end if;

    -- 2. El planificador y la entrada de generación tienen que existir aquí.
    if to_regclass('cron.job') is null then
        raise exception 'pg_cron no está instalado en esta base'
            using errcode = 'LAT06',
                  detail = 'La agenda necesita el esquema cron de pg_cron en la base actual.',
                  hint = 'Habilita pg_cron en el proyecto y aplica 008_cron.sql en la base de cron.database_name.';
    end if;
    if to_regprocedure(
           'public.avanzar_simulacion_generador(integer, text, text, text, '
           'timestamptz, timestamptz)'
       ) is null then
        raise exception 'falta public.avanzar_simulacion_generador(...) de 010_generador.sql'
            using errcode = 'LAT06',
                  detail = 'La agenda llama a la entrada de generación del avance manual; no tiene lógica propia.',
                  hint = 'Aplica 010_generador.sql antes de activar el cron.';
    end if;

    -- 3. Nada se agenda sin una simulación ya inicializada: así el trabajo no
    --    puede quedarse corriendo sobre una base vacía (cada corrida fallaría
    --    con LAT03) ni sobre una semilla a medio cargar.
    if not exists (
        select 1 from public.simulacion where simulacion_id = v_sim_id
    ) then
        raise exception 'la simulación % no está inicializada', v_sim_id
            using errcode = 'LAT03',
                  detail = 'La agenda solo se activa después de cargar la semilla e inicializar el reloj.',
                  hint = 'Ejecuta public.inicializar_simulacion() (T13) y vuelve a activar el cron.';
    end if;

    -- 4. Cerrojo de agenda: dos activaciones simultáneas se serializan; la
    --    unicidad del nombre la garantiza además pg_cron.
    perform pg_advisory_xact_lock(hashtext('latam.cron.simulacion'));

    select count(*) into v_previos from cron.job where jobname = v_trabajo;

    -- 5. Alta idempotente por nombre: repetir actualiza el mismo trabajo y
    --    devuelve el mismo jobid; nunca duplica.
    v_jobid := cron.schedule(v_trabajo, v_agenda_pactada, v_comando_pactado);

    -- 6. Verificación defensiva: un solo trabajo, con la agenda, el comando, la
    --    base y una identidad confiable. Cualquier desvío revierte la activación
    --    completa, así que no queda un trabajo a medias ni con identidad ajena.
    select count(*) into v_total from cron.job where jobname = v_trabajo;
    if v_total <> 1 then
        raise exception 'la agenda debía dejar un único trabajo % y dejó %', v_trabajo, v_total
            using errcode = 'LAT07',
                  detail = 'La unicidad de cron.job es por (jobname, username): un trabajo previo con otra identidad no se reescribe y la activación se revierte entera.',
                  hint = 'Revisa cron.job: si el nombre ya lo tenía un trabajo de otra identidad, desagéndalo por jobid como su username o como superusuario y vuelve a activar.';
    end if;

    select username, database, schedule, command, active
      into v_usuario, v_base, v_agenda_leida, v_comando_leido, v_activo
      from cron.job
     where jobid = v_jobid and jobname = v_trabajo;

    if not found then
        raise exception 'la agenda no encontró el trabajo % que acaba de crear', v_jobid
            using errcode = 'LAT07',
                  hint = 'Revisa cron.job; la activación se revirtió y no quedó agenda.';
    end if;

    if not public.cron_identidad_confiable(v_usuario) then
        raise exception 'el trabajo del cron quedó con una identidad no confiable: %', v_usuario
            using errcode = 'LAT07',
                  detail = 'pg_cron ejecuta el trabajo con el rol que lo agendó; debe ser el de migraciones o service_role, nunca el del API.',
                  hint = 'Desagenda ese trabajo por jobid con su username o como superusuario (select cron.unschedule(<jobid>)) y actívalo desde una sesión de migraciones.';
    end if;

    if v_base is distinct from current_database() then
        raise exception 'el trabajo quedó en la base % y no en %', v_base, current_database()
            using errcode = 'LAT07',
                  detail = 'pg_cron solo ejecuta los trabajos de la base de cron.database_name.',
                  hint = 'Aplica 008_cron.sql y activa en la base de cron.database_name.';
    end if;

    if v_agenda_leida is distinct from v_agenda_pactada
       or v_comando_leido is distinct from v_comando_pactado
       or v_activo is not true then
        raise exception 'el trabajo % no quedó con la agenda y el comando esperados', v_jobid
            using errcode = 'LAT07',
                  detail = 'La agenda es de cinco minutos UTC y el comando llama a public.avanzar_simulacion_generador(1, clave UTC, CRON).',
                  hint = 'Desagenda el trabajo y vuelve a activarlo desde esta migración.';
    end if;

    return jsonb_build_object(
        'trabajo', v_trabajo,
        'jobid', v_jobid,
        'agenda', v_agenda_leida,
        'base', v_base,
        'usuario', v_usuario,
        'activo', v_activo,
        'creado', v_previos = 0,
        'funcion', 'public.avanzar_simulacion_generador',
        'comando', v_comando_leido
    );
end;
$$;

comment on function public.activar_cron_simulacion() is
    'Activa (o actualiza) el trabajo latam-avanzar-simulacion con identidad confiable, agenda */5 * * * * y la entrada del generador vivo que también usa el avance manual; exige la simulación inicializada (LAT03) y no duplica trabajos.';

-- ---------------------------------------------------------------------------
-- ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- Igual que 002, 003 y 004: se revoca sobre estos objetos concretos, sin tocar
-- los default ACL (afectarían objetos ajenos). `api_app` no activa la agenda:
-- además de no tener el privilegio, la guarda de identidad lo rechazaría.
revoke all on function public.activar_cron_simulacion() from public;
revoke all on function public.activar_cron_simulacion() from api_app;
revoke all on function public.cron_identidad_confiable(text) from public;
revoke all on function public.cron_identidad_confiable(text) from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on function public.activar_cron_simulacion() from %I', v_rol);
        execute format(
            'revoke all on function public.cron_identidad_confiable(text) from %I', v_rol);
    end loop;
end
$$;

-- La activación la corre el rol de migraciones (dueño) o el importador con
-- service_role (§8); el proceso web queda fuera.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.activar_cron_simulacion() to service_role;
    end if;
end
$$;

commit;
