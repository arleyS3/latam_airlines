-- 014_operador_asignacion.sql · registro de operadores, despacho automático de
-- alertas y su agenda (S8 · T30 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §8 (RLS en todas las tablas de `public`, el API conecta con
-- `api_app` y nunca con `service_role`, los claims salen de `app_metadata`,
-- mínimo privilegio y las mutaciones van por funciones `security definer`),
-- §7.4 (una sola función para el manual y el cron, cerrojo, identidad de sesión
-- confiable, idempotencia), §2 (vocabulario cerrado y fechas UTC) y §5.3 (el
-- operador solo ve las alertas de su aeropuerto).
--
-- Decisión de producto que esta migración implementa: **modelo híbrido** de
-- reparto de alertas — despacho automático con tope por operador más reclamo y
-- liberación manuales. Esta unidad entrega el modelo de datos y el despacho con
-- su agenda; las rutas HTTP del reclamo y la liberación manual son de otra
-- unidad y aquí no se publica ninguna.
--
-- Qué deja instalado, en orden (una única transacción):
--
--   1. `public.operador`: el registro de quién puede recibir alertas, con su
--      aeropuerto (`SCL` o `LIM`), si está activo y su capacidad simultánea
--      (1..20, 5 por defecto). `creado_en` lo fija el servidor.
--   2. `public.alerta.asignada_a` y `public.alerta.asignada_en`: el reparto.
--      Ambas nulas o ambas con valor (nunca media asignación) y ningún índice ni
--      política previa se relaja. Los índices parciales nuevos sirven a la cola
--      del aeropuerto y al conteo de capacidad por operador.
--   3. La política de lectura de `public.alerta` se **amplía**: el `operador`
--      sigue viendo su aeropuerto al corte de la transacción, pero ahora solo ve
--      la cola libre (`asignada_a` nula) y las alertas que tiene asignadas. El
--      `presentador` sigue viendo todo y el `pasajero` sigue sin ver ninguna.
--   4. `public.registrar_operador(...)`: la única escritura del registro, para
--      que `api/datos/usuarios.py` lo aprovisione desde el alta o la corrección
--      de una cuenta de Auth. Idempotente, nunca inserta a un rol que no sea
--      operador y retirar es `activo = false` (no un borrado).
--   5. `public.asignar_alertas(...)`: el despacho automático. Toma solo alertas
--      sin asignar y en `PENDIENTE_REVISION` de aeropuertos con al menos un
--      operador activo, las ordena por prioridad `ALTA` primero, fecha de la
--      alerta ascendente y `alerta_id`, y las reparte en turno rotatorio entre
--      los operadores de **ese** aeropuerto, ordenados de forma determinista por
--      `hashtext(sub)`, sin pasar del tope efectivo de cada uno. Nunca reasigna
--      una alerta ya asignada y nunca toca otro aeropuerto.
--   6. `public.activar_cron_asignacion()`: la activación explícita e idempotente
--      del **segundo** trabajo de `pg_cron`, `latam-asignar-alertas`, que llama a
--      esa misma función. Convive con `latam-avanzar-simulacion` (`008_cron.sql`)
--      sin reescribirlo ni reemplazarlo.
--   7. RLS, ACL explícita y mínimo privilegio sobre todos los objetos nuevos: el
--      API no recibe ningún privilegio sobre `public.operador`, ni sobre las dos
--      columnas nuevas de `alerta`, ni sobre el despacho. El rol confiable
--      (`service_role`, dueño de las migraciones) ejecuta las funciones nuevas.
--
-- Independencia: depende de `001` (esquema, rol `api_app`), `002` (`seguridad`,
-- ACL base) y `003` (`alerta` y su política de lectura), y de `004` por
-- `public.sesion_confiable()` —la misma guarda de identidad que usan el avance y
-- la inicialización—. El trabajo agendado necesita además `008_cron.sql`
-- (por `public.cron_identidad_confiable`) y `pg_cron` habilitado en la base. No
-- modifica el generador (`010`), ni la decisión humana (`011`), ni las métricas
-- (`012`), ni el perfil por vuelo (`013`): los lee solo cuando existen.
--
-- Orden respecto del generador (`010_generador.sql`):
--
--   · Ambas agendas son de cinco minutos y UTC, pero **no** comparten minuto:
--     `latam-avanzar-simulacion` corre con `*/5 * * * *` (minutos 0, 5, 10…) y
--     `latam-asignar-alertas` con `1-59/5 * * * *` (minutos 1, 6, 11…). El
--     desfase de un minuto es deliberado: `pg_cron` lanza los trabajos de un
--     mismo minuto en paralelo y sin orden garantizado, así que un despacho
--     agendado al mismo minuto podría leer la cola **antes** de que el generador
--     confirme la operación de esa franja. Con el desfase, el despacho ve lo que
--     el generador acaba de confirmar.
--   · El despacho **no mueve el reloj ni genera filas**: solo escribe
--     `asignada_a`/`asignada_en` sobre alertas ya existentes. Si una franja del
--     generador se salta (cupo lleno, atraso), no hay nada que asignar y la
--     corrida responde `assigned: 0` sin error.
--   · Nada se pierde si el planificador se retrasa: la cola se vuelve a leer
--     entera en cada corrida, así que una alerta generada después de un despacho
--     queda asignada en la corrida siguiente (cinco minutos como máximo).
--
-- Códigos propios (SQLSTATE):
--   42501  identidad de sesión no confiable (ni el despacho ni el registro ni la
--          activación aceptan el login del API) ·
--   22023  argumento fuera del contrato (tope fuera de 1..20, aeropuerto fuera
--          del catálogo, `sub` ausente) ·
--   LAT06  falta `pg_cron` o falta `public.cron_identidad_confiable` de `008` ·
--   LAT07  la activación no dejó un único trabajo con la agenda, el comando, la
--          base y la identidad esperadas.
--
-- Se aplica **una sola vez** por base, **después de `008_cron.sql`** y con
-- `pg_cron` ya creado, en su propia transacción; como el resto de las
-- migraciones de esquema (`001`, `003`, `011`), no es reaplicable: crea tabla y
-- columnas. Lo que sí es idempotente es la activación de la agenda
-- (`activar_cron_asignacion`), y la migración **no agenda nada** por sí sola.
--
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/014_operador_asignacion.sql
--   psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_asignacion();'
--
-- Uso local (nunca contra una base viva desde este repositorio): ver
-- `api/datos/USUARIOS.md` §5 y §6.

begin;

-- ---------------------------------------------------------------------------
-- 1. Registro de operadores
-- ---------------------------------------------------------------------------
-- `sub` es el `sub` del JWT (§8): la misma identidad que Auth emite para la
-- cuenta. No se guarda el correo ni ningún dato personal (AGENT.md §8, PII): el
-- registro es operativo, no una agenda de contactos.
create table public.operador (
    sub        uuid        not null,
    aeropuerto text        not null,
    activo     boolean     not null default true,
    capacidad  integer     not null default 5,
    creado_en  timestamptz not null default now(),
    constraint operador_pk primary key (sub),
    constraint operador_aeropuerto_catalogo check (aeropuerto in ('SCL', 'LIM')),
    -- El tope por operador vive en el rango del contrato: ni 0 (nunca recibiría
    -- nada) ni un valor sin cota (un solo operador podría quedarse con la cola).
    constraint operador_capacidad_rango check (capacidad between 1 and 20)
);

comment on table public.operador is
    'Registro de operadores que pueden recibir alertas: aeropuerto, si está activo y su tope de alertas asignadas a la vez. Sin datos personales.';
comment on column public.operador.sub is
    'sub del JWT de la cuenta de Auth (AGENT.md §8). No se guarda correo ni nombre.';
comment on column public.operador.aeropuerto is
    'Aeropuerto del operador (SCL o LIM): el despacho solo le entrega alertas de ese aeropuerto.';
comment on column public.operador.activo is
    'Un operador inactivo no recibe alertas nuevas y su espacio no cuenta para la cola. Retirar es activo = false, nunca un borrado.';
comment on column public.operador.capacidad is
    'Máximo de alertas en PENDIENTE_REVISION asignadas a este operador a la vez (1..20, 5 por defecto). `asignar_alertas` puede sustituirlo por parámetro.';
comment on column public.operador.creado_en is
    'Instante del servidor, fijado por el trigger; ninguna sesión puede declararlo ni cambiarlo después.';

-- Cola de operadores de un aeropuerto: el despacho filtra por aeropuerto y
-- `activo`, y ordena por `hashtext(sub)`. El índice resuelve el filtro; el orden
-- es determinista en la función y no necesita índice propio a esta escala.
create index operador_aeropuerto_activo_idx
    on public.operador (aeropuerto, sub)
    where activo;

-- Sello del servidor: `creado_en` lo fija el reloj de la base al insertar y no
-- cambia nunca después, ni siquiera con los privilegios del dueño de la tabla.
create function public.operador_sello_servidor()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if tg_op = 'INSERT' then
        -- `now()` es el inicio de la transacción: el instante del servidor.
        new.creado_en := now();
    else
        -- El alta de una fila no se puede re-fechar por un UPDATE.
        new.creado_en := old.creado_en;
    end if;
    return new;
end;
$$;

comment on function public.operador_sello_servidor() is
    'Fija creado_en con el reloj del servidor al insertar y lo conserva en cada UPDATE.';

create trigger operador_sello_servidor
    before insert or update on public.operador
    for each row execute function public.operador_sello_servidor();

-- ---------------------------------------------------------------------------
-- 2. El reparto sobre `alerta`
-- ---------------------------------------------------------------------------
-- Ambas columnas son **internas**: §5.3 no las publica, así que `api_app` no
-- recibe privilegio sobre ellas (003 ya concede una lista explícita de columnas).
-- La política de lectura sí puede mirarlas: las expresiones de política se
-- evalúan con la fila, no con los privilegios de columna del llamador.
alter table public.alerta
    add column asignada_a  uuid,
    add column asignada_en timestamptz;

-- Media asignación es un estado imposible: o la alerta está en la cola libre
-- (las dos nulas) o está asignada con su instante. Una liberación manual las
-- vuelve a poner nulas juntas.
alter table public.alerta add constraint alerta_asignacion_coherente check (
    (asignada_a is null) = (asignada_en is null)
);

comment on column public.alerta.asignada_a is
    'Operador (sub) al que el despacho automático o el reclamo manual entregaron la alerta; nula si sigue en la cola libre. Interna: §5.3 no la publica.';
comment on column public.alerta.asignada_en is
    'Instante del servidor del reparto; nulo exactamente cuando asignada_a es nula.';

-- No hay FK de `asignada_a` a `public.operador`: el registro se aprovisiona
-- desde Auth y puede rehacerse, mientras que el reparto ya ocurrido es historia
-- operativa que no debe bloquear un alta o una corrección del registro. La
-- invariante se mantiene en el único camino de escritura (`asignar_alertas` solo
-- escribe `sub` de operadores **activos** del aeropuerto de la alerta) y retirar
-- a un operador es `activo = false`, no un borrado.

-- Índice de la cola del aeropuerto: es exactamente la consulta del despacho
-- (`aeropuerto`, sin asignar, `PENDIENTE_REVISION`, prioridad ALTA primero,
-- fecha ascendente y `alerta_id` como desempate estable).
create index alerta_asignacion_cola_idx
    on public.alerta (
        aeropuerto,
        ((prioridad = 'ALTA')) desc,
        fecha_alerta_utc,
        alerta_id
    )
    where asignada_a is null
      and estado_alerta = 'PENDIENTE_REVISION';

-- Índice del cupo: el despacho cuenta, por operador, cuántas alertas asignadas
-- siguen abiertas. Una alerta decidida sale del índice y libera el cupo.
create index alerta_asignacion_operador_idx
    on public.alerta (asignada_a)
    where asignada_a is not null
      and estado_alerta = 'PENDIENTE_REVISION';

-- ---------------------------------------------------------------------------
-- 3. Lectura por rol: el operador ve su cola libre y lo que tiene asignado
-- ---------------------------------------------------------------------------
-- Se **amplía** la política de 003, no se agrega otra: dos políticas permisivas
-- para el mismo mando se combinarían con OR y el operador volvería a ver toda la
-- cola de su aeropuerto, incluidas las alertas de sus compañeros. El corte de la
-- transacción, el catálogo de roles y el cierre sin claims se conservan igual.
drop policy alerta_lectura_por_rol on public.alerta;

create policy alerta_lectura_por_rol on public.alerta
    for select to api_app
    using (
        fecha_alerta_utc <= seguridad.corte_utc()
        and (
            -- El presentador sigue viendo ambos aeropuertos completos.
            seguridad.rol() = 'presentador'
            or (
                seguridad.rol() = 'operador'
                and aeropuerto = seguridad.aeropuerto()
                and (
                    -- Cola libre del aeropuerto: cualquiera de sus operadores
                    -- puede reclamarla.
                    asignada_a is null
                    -- Lo que este operador ya tiene asignado (despacho o reclamo).
                    or asignada_a = seguridad.uid()
                )
            )
        )
    );

-- ---------------------------------------------------------------------------
-- 4. Escritura del registro: la única vía de `public.operador`
-- ---------------------------------------------------------------------------
create function public.registrar_operador(
    p_sub uuid,
    p_aeropuerto text,
    p_activo boolean default true
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_aeropuerto text := nullif(btrim(coalesce(p_aeropuerto, '')), '');
    v_activo     boolean := coalesce(p_activo, true);
    v_actual     public.operador%rowtype;
begin
    -- La misma frontera de `public.sesion_confiable()` (004): el aprovisionamiento
    -- lo hace la persona con el rol confiable desde `api/datos/usuarios.py`,
    -- nunca el proceso web.
    if not public.sesion_confiable() then
        raise exception 'el registro de operadores exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role registran operadores.',
                  hint = 'El API no escribe el registro: lo aprovisiona api/datos/usuarios.py con el DSN confiable.';
    end if;

    if p_sub is null then
        raise exception 'el registro exige el sub del operador'
            using errcode = '22023',
                  hint = 'El sub es el uuid del JWT de la cuenta de Auth.';
    end if;

    perform pg_advisory_xact_lock(hashtext('latam.operador'), hashtext(p_sub::text));

    select * into v_actual from public.operador where sub = p_sub;

    -- Retirar (o sincronizar un rol que no es operador): nunca inserta. Así un
    -- pasajero o un presentador no queda registrado ni por accidente.
    if not v_activo then
        if not found or not v_actual.activo then
            return 'sin_cambios';
        end if;
        update public.operador set activo = false where sub = p_sub;
        return 'desactivado';
    end if;

    if v_aeropuerto is null or v_aeropuerto not in ('SCL', 'LIM') then
        raise exception 'un operador activo exige aeropuerto SCL o LIM'
            using errcode = '22023',
                  hint = 'El aeropuerto sale de app_metadata.aeropuerto (AGENT.md §8).';
    end if;

    if not found then
        insert into public.operador (sub, aeropuerto, activo)
        values (p_sub, v_aeropuerto, true);
        return 'creado';
    end if;

    if v_actual.aeropuerto = v_aeropuerto and v_actual.activo then
        -- Idempotente: repetir el alta no reescribe la fila ni su capacidad.
        return 'sin_cambios';
    end if;

    -- El aeropuerto y el estado se corrigen; la capacidad pactada se conserva.
    update public.operador
       set aeropuerto = v_aeropuerto,
           activo = true
     where sub = p_sub;
    return 'actualizado';
end;
$$;

comment on function public.registrar_operador(uuid, text, boolean) is
    'Única escritura de public.operador: alta o corrección idempotente del aeropuerto y la actividad; con p_activo = false retira sin borrar y nunca inserta.';

-- ---------------------------------------------------------------------------
-- 5. Despacho automático: turno rotatorio con tope por operador
-- ---------------------------------------------------------------------------
-- Es una operación del sistema, no una lectura de rampa: **no** aplica el corte
-- de la transacción (`seguridad.corte_utc()`), porque el corte recorta lo que el
-- operador ve, no lo que la cola del aeropuerto contiene. La alerta asignada
-- sigue apareciendo en el panel solo cuando su fecha entra en el corte.
create function public.asignar_alertas(p_maximo_por_operador integer default null)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_aeropuerto  text;
    v_alerta      text;
    v_elegida     text;
    v_subs        text[];
    v_restantes   integer[];
    v_total       integer;
    v_indice      integer;
    v_pos         integer;
    v_elegido     integer;
    v_turno       integer;
    v_asignadas   integer := 0;
    v_omitidas    integer := 0;
    v_pendientes  integer;
begin
    -- Identidad de sesión confiable, la misma del avance y la inicialización
    -- (004). El despacho es del planificador o del rol de migraciones, nunca del
    -- proceso web: `api_app` no tiene EXECUTE y, aunque lo tuviera, esta guarda
    -- lo rechaza porque su `session_user` es `authenticator`.
    if not public.sesion_confiable() then
        raise exception 'el despacho de alertas exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role despachan alertas.',
                  hint = 'El trabajo del cron y el operador humano usan esa identidad; el API no despacha.';
    end if;

    if p_maximo_por_operador is not null
       and (p_maximo_por_operador < 1 or p_maximo_por_operador > 20) then
        raise exception 'el tope por operador está fuera del rango 1..20'
            using errcode = '22023',
                  hint = 'El tope efectivo sustituye operador.capacidad y vive en el mismo rango del catálogo.';
    end if;

    -- Cerrojo del despacho: dos corridas simultáneas se serializan y la segunda
    -- encuentra la cola ya tomada (el UPDATE además exige asignada_a nula).
    perform pg_advisory_xact_lock(hashtext('latam.asignacion'));

    -- Un aeropuerto por vuelta: los operadores de SCL nunca reciben alertas de
    -- LIM ni al revés, y un aeropuerto sin operadores activos no es candidato
    -- (su cola queda intacta y se informa en `unassigned`).
    for v_aeropuerto in
        select a.aeropuerto
          from public.alerta a
         where a.asignada_a is null
           and a.estado_alerta = 'PENDIENTE_REVISION'
           and exists (
                   select 1
                     from public.operador o
                    where o.aeropuerto = a.aeropuerto
                      and o.activo
               )
         group by a.aeropuerto
         order by a.aeropuerto
    loop
        -- Operadores activos del aeropuerto, en orden determinista por
        -- `hashtext(sub)` (con `sub` como desempate), cada uno con su cupo
        -- restante: tope efectivo menos las alertas abiertas que ya tiene.
        select array_agg(t.sub order by t.orden, t.sub),
               array_agg(t.restante order by t.orden, t.sub)
          into v_subs, v_restantes
          from (
                select o.sub::text as sub,
                       hashtext(o.sub::text) as orden,
                       greatest(
                           coalesce(p_maximo_por_operador, o.capacidad)
                           - (
                               select count(*)
                                 from public.alerta a
                                where a.asignada_a = o.sub
                                  and a.estado_alerta = 'PENDIENTE_REVISION'
                             ),
                           0
                       ) as restante
                  from public.operador o
                 where o.aeropuerto = v_aeropuerto
                   and o.activo
               ) t;

        v_total := coalesce(array_length(v_subs, 1), 0);
        v_turno := 0;

        -- La cola del aeropuerto, en el orden de §5.3: ALTA primero, la más
        -- antigua antes, y `alerta_id` como desempate estable.
        for v_alerta in
            select a.alerta_id
              from public.alerta a
             where a.aeropuerto = v_aeropuerto
               and a.asignada_a is null
               and a.estado_alerta = 'PENDIENTE_REVISION'
             order by (a.prioridad = 'ALTA') desc,
                      a.fecha_alerta_utc,
                      a.alerta_id
        loop
            -- Turno rotatorio: se empieza por el siguiente operador del turno
            -- anterior y se salta a quien ya está en su tope.
            v_elegido := null;
            for v_pos in 1..v_total loop
                v_indice := ((v_turno + v_pos - 1) % v_total) + 1;
                if v_restantes[v_indice] > 0 then
                    v_elegido := v_indice;
                    exit;
                end if;
            end loop;

            if v_elegido is null then
                -- Todos los operadores del aeropuerto están en su tope.
                v_omitidas := v_omitidas + 1;
                continue;
            end if;

            -- Solo se escribe una alerta que sigue libre y abierta: una decisión
            -- concurrente no puede quedar pisada por el despacho.
            update public.alerta
               set asignada_a = v_subs[v_elegido]::uuid,
                   asignada_en = now()
             where alerta_id = v_alerta
               and asignada_a is null
               and estado_alerta = 'PENDIENTE_REVISION'
            returning alerta_id into v_elegida;

            if v_elegida is not null then
                v_restantes[v_elegido] := v_restantes[v_elegido] - 1;
                v_asignadas := v_asignadas + 1;
                v_turno := v_elegido % v_total;
            end if;
            v_elegida := null;
        end loop;
    end loop;

    -- Cola que sigue libre después de la corrida: cuentan también los
    -- aeropuertos sin operadores activos, que no son candidatos.
    select count(*)
      into v_pendientes
      from public.alerta
     where asignada_a is null
       and estado_alerta = 'PENDIENTE_REVISION';

    return jsonb_build_object(
        'assigned', v_asignadas,
        'skipped_by_capacity', v_omitidas,
        'unassigned', v_pendientes
    );
end;
$$;

comment on function public.asignar_alertas(integer) is
    'Despacho automático determinista: reparte en turno rotatorio las alertas libres y PENDIENTE_REVISION de cada aeropuerto con operadores activos, sin pasar su tope efectivo, sin reasignar y sin cruzar aeropuertos.';

-- ---------------------------------------------------------------------------
-- 6. Segundo trabajo de pg_cron: latam-asignar-alertas
-- ---------------------------------------------------------------------------
-- La migración **no agenda nada**: instala la activación explícita, igual que
-- `008_cron.sql`. Así una base sin operadores o sin semilla no arranca un
-- trabajo rojo cada cinco minutos, y aplicar la migración dos veces no duplica
-- agendas.
create function public.activar_cron_asignacion()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_trabajo         constant text := 'latam-asignar-alertas';
    -- Cada cinco minutos y desfasada un minuto del generador (`*/5`): los
    -- trabajos de un mismo minuto corren en paralelo y sin orden garantizado, y
    -- el despacho debe leer la cola **después** de que el generador confirme la
    -- operación de la franja.
    v_agenda_pactada  constant text := '1-59/5 * * * *';
    -- La única sentencia agendada: la misma función del despacho, sin lógica
    -- propia ni argumentos (el tope sale de `operador.capacidad`).
    v_comando_pactado constant text := 'select public.asignar_alertas()';
    v_previos         integer;
    v_jobid           bigint;
    v_total           integer;
    v_usuario         text;
    v_base            text;
    v_agenda_leida    text;
    v_comando_leido   text;
    v_activo          boolean;
begin
    -- 1. Identidad de sesión confiable: la activación es de migraciones, nunca
    --    del proceso web. Se comprueba antes de agendar para que un rechazo no
    --    deje trabajo ni cerrojo.
    if not public.sesion_confiable() then
        raise exception 'la activación de la agenda de asignación exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role agendan el despacho.',
                  hint = 'Nunca ejecutes la activación con el login compartido del API (authenticator/api_app).';
    end if;

    -- 2. El planificador y la guarda de identidad de `008` tienen que existir
    --    aquí; sin ellos no se agenda nada.
    if to_regclass('cron.job') is null then
        raise exception 'pg_cron no está instalado en esta base'
            using errcode = 'LAT06',
                  detail = 'La agenda del despacho necesita el esquema cron de pg_cron en la base actual.',
                  hint = 'Habilita pg_cron en el proyecto y aplica esta migración en la base de cron.database_name.';
    end if;
    if to_regprocedure('public.cron_identidad_confiable(text)') is null then
        raise exception 'falta public.cron_identidad_confiable(text) de 008_cron.sql'
            using errcode = 'LAT06',
                  detail = 'La activación reutiliza la guarda de identidad de la agenda existente; no la duplica.',
                  hint = 'Aplica 008_cron.sql antes de activar latam-asignar-alertas.';
    end if;

    -- 3. Cerrojo de agenda propio: no compite con el del generador y serializa
    --    dos activaciones simultáneas de este trabajo.
    perform pg_advisory_xact_lock(hashtext('latam.cron.asignacion'));

    select count(*) into v_previos from cron.job where jobname = v_trabajo;

    -- 4. Alta idempotente por nombre: repetir actualiza el mismo trabajo y
    --    devuelve el mismo jobid; nunca duplica.
    v_jobid := cron.schedule(v_trabajo, v_agenda_pactada, v_comando_pactado);

    -- 5. Verificación defensiva: un solo trabajo con esa agenda, ese comando,
    --    esa base y una identidad confiable. Cualquier desvío revierte la
    --    activación entera; el otro trabajo no se toca.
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
        raise exception 'el trabajo del despacho quedó con una identidad no confiable: %', v_usuario
            using errcode = 'LAT07',
                  detail = 'pg_cron ejecuta el trabajo con el rol que lo agendó; debe ser el de migraciones o service_role, nunca el del API.',
                  hint = 'Desagenda ese trabajo por jobid con su username o como superusuario (select cron.unschedule(<jobid>)) y actívalo desde una sesión de migraciones.';
    end if;

    if v_base is distinct from current_database() then
        raise exception 'el trabajo quedó en la base % y no en %', v_base, current_database()
            using errcode = 'LAT07',
                  detail = 'pg_cron solo ejecuta los trabajos de la base de cron.database_name.',
                  hint = 'Aplica esta migración y activa en la base de cron.database_name.';
    end if;

    if v_agenda_leida is distinct from v_agenda_pactada
       or v_comando_leido is distinct from v_comando_pactado
       or v_activo is not true then
        raise exception 'el trabajo % no quedó con la agenda y el comando esperados', v_jobid
            using errcode = 'LAT07',
                  detail = 'La agenda del despacho es cada cinco minutos UTC, desfasada un minuto del generador, y el comando llama a public.asignar_alertas().',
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
        'funcion', 'public.asignar_alertas',
        'comando', v_comando_leido
    );
end;
$$;

comment on function public.activar_cron_asignacion() is
    'Activa (o actualiza) el segundo trabajo latam-asignar-alertas con identidad confiable, agenda 1-59/5 * * * * (un minuto después del generador) y el despacho public.asignar_alertas(); no duplica trabajos ni toca latam-avanzar-simulacion.';

-- ---------------------------------------------------------------------------
-- 7. RLS, ACL explícita y mínimo privilegio
-- ---------------------------------------------------------------------------
-- El registro no se sirve por el API: RLS activa y **sin políticas**, así que
-- cualquier lectura o escritura que no venga de una función `security definer`
-- falla cerrada.
alter table public.operador enable row level security;

revoke all on public.operador from public;
revoke all on public.operador from api_app;

revoke all on function public.operador_sello_servidor() from public;
revoke all on function public.operador_sello_servidor() from api_app;

revoke all on function public.registrar_operador(uuid, text, boolean) from public;
revoke all on function public.registrar_operador(uuid, text, boolean) from api_app;

revoke all on function public.asignar_alertas(integer) from public;
revoke all on function public.asignar_alertas(integer) from api_app;

revoke all on function public.activar_cron_asignacion() from public;
revoke all on function public.activar_cron_asignacion() from api_app;

-- Las concesiones por defecto del proyecto Supabase alcanzan a los objetos
-- nuevos de `public`: se retiran sobre estos objetos concretos, sin tocar los
-- default ACL (afectarían objetos ajenos), igual que 002, 003, 008 y 011.
do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.operador from %I', v_rol);
        execute format(
            'revoke all on function public.operador_sello_servidor() from %I', v_rol);
        execute format(
            'revoke all on function public.registrar_operador(uuid, text, boolean) from %I',
            v_rol);
        execute format(
            'revoke all on function public.asignar_alertas(integer) from %I', v_rol);
        execute format(
            'revoke all on function public.activar_cron_asignacion() from %I', v_rol);
    end loop;
end
$$;

-- El rol confiable (importador, migraciones y `api/datos/usuarios.py` con el DSN
-- confiable) ejecuta el registro y el despacho; el cron usa la identidad con la
-- que se activó. `service_role` no necesita privilegio de tabla: las funciones
-- son `security definer`.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.registrar_operador(uuid, text, boolean)
            to service_role;
        grant execute on function public.asignar_alertas(integer) to service_role;
        grant execute on function public.activar_cron_asignacion() to service_role;
    end if;
end
$$;

commit;
