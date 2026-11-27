-- 011_decision_alerta.sql · decisión humana de una alerta de rampa: auditoría
-- de solo anexado, catálogo de estado ampliado y escritura atómica (S3·S5·S7 ·
-- T20 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.1 (tabla `alerta`, PK `alerta_id`), §8 (RLS en todas las
-- tablas de `public`, API con el rol `api_app` y sin `service_role`, claims
-- desde `app_metadata`, matriz de permisos, mínimo privilegio), §2 (vocabulario
-- controlado y fechas UTC), §4.2 (identificadores, fechas `Z` de segundos y
-- mutaciones con `Idempotency-Key`) y §7.4 (las mutaciones van por funciones
-- `security definer`, nunca por SQL del API).
--
-- Qué hace esta migración, en orden (una única transacción):
--
--   1. Amplía el catálogo cerrado de `alerta.estado_alerta` al flujo documentado
--      `PENDIENTE_REVISION` -> `EN_REVISION` -> `CONFIRMADA` | `RECHAZADA`,
--      conservando `PENDIENTE_REVISION` como valor inicial. No modifica ninguna
--      fila: el nuevo `CHECK` solo valida las existentes (todas pendientes) y
--      los índices y políticas de 003 quedan intactos.
--   2. Crea `public.decision_alerta`, la auditoría de la decisión humana. Es
--      **solo anexado**: una fila por alerta (`unique (alerta_id)`), sin
--      `UPDATE` ni `DELETE` posibles (trigger), con `decidido_en` fijado por el
--      servidor y con el snapshot de lo que el operador vio: minutos y pasos de
--      la ruta del Centinela (§6.1), la variante de `riesgo` mostrada y el
--      puntaje publicado cuando existía (§5.4), y el par
--      `idempotencia_alcance` + `clave_idempotencia` + `huella_peticion` del
--      reclamo (§4.2, §7.4).
--   3. Publica `public.decidir_alerta(...)`, la **única** escritura de la
--      decisión: valida el contexto de operador verificado (§8), resuelve la
--      repetición y el conflicto de idempotencia, rechaza una segunda decisión
--      sin sobrescribir el historial, registra la auditoría y mueve el estado de
--      la alerta en la misma transacción. `CONFIRMADA` -> `CONFIRMADA`,
--      `RECHAZADA` -> `RECHAZADA` y `ESCALADA` -> `EN_REVISION` (la alerta sigue
--      en revisión, pero ya no admite otra decisión: la fila de auditoría es la
--      que manda sobre el historial).
--   4. RLS, ACL explícita y mínimo privilegio sobre los objetos nuevos: el API
--      solo lee las columnas publicadas de la decisión y solo ejecuta la función
--      de escritura; no tiene `INSERT`, `UPDATE`, `DELETE` ni acceso a las
--      columnas internas (`actor_sub`, alcance, clave y huella).
--
-- Independencia: depende de 001 (esquema), 002 (`seguridad`, ACL base) y 003
-- (`alerta`), y de nada más. No toca 004 (simulación), 006 (consultas), 005/007
-- (riesgo) ni 010 (generador); si 007 está instalada, el repositorio del API lee
-- el puntaje publicado con su lector acotado ya commiteado y esta migración no
-- lo consulta.
--
-- Códigos de error de la función (SQLSTATE propio, documentado en el router):
--   LTD01  conflicto de idempotencia: la clave ya se usó con otra carga (409)
--   LTD02  la alerta ya tiene una decisión registrada (409, sin sobrescribir)
--   LTD03  alerta inexistente o de otro aeropuerto (404 indistinguible)
--  42501  contexto de operador ausente o alcance de idempotencia incoherente (403)
--  22023  argumento fuera del contrato (400)
--
-- Se aplica una sola vez por base, después de 003_alerta.sql, en una única
-- transacción: si algo falla, no queda la tabla a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/011_decision_alerta.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Catálogo de `alerta.estado_alerta` (§2, flujo documentado)
-- ---------------------------------------------------------------------------
-- `001`/`003` solo admitían el valor inicial. El flujo documentado agrega los
-- dos estados intermedios y los dos terminales; las filas existentes siguen
-- siendo `PENDIENTE_REVISION` y el valor por defecto de la columna no cambia.
alter table public.alerta drop constraint alerta_estado_catalogo;

alter table public.alerta add constraint alerta_estado_catalogo check (
    estado_alerta in (
        'PENDIENTE_REVISION',
        'EN_REVISION',
        'CONFIRMADA',
        'RECHAZADA'
    )
);

comment on constraint alerta_estado_catalogo on public.alerta is
    'Flujo documentado: PENDIENTE_REVISION -> EN_REVISION -> CONFIRMADA | RECHAZADA. PENDIENTE_REVISION sigue siendo el valor inicial.';

-- ---------------------------------------------------------------------------
-- 2. Auditoría de la decisión (solo anexado)
-- ---------------------------------------------------------------------------
create table public.decision_alerta (
    decision_id          uuid        not null default gen_random_uuid(),
    alerta_id            text        not null,
    decision             text        not null,
    actor_sub            text        not null,
    aeropuerto           text        not null,
    decidido_en          timestamptz not null default now(),
    ruta_minutos         double precision,
    ruta_pasos           jsonb       not null default '[]'::jsonb,
    riesgo_mostrado      boolean     not null,
    riesgo_puntaje       double precision,
    idempotencia_alcance text        not null,
    clave_idempotencia   text        not null,
    huella_peticion      text        not null,
    motivo               text,
    constraint decision_alerta_pk primary key (decision_id),
    -- Una sola decisión por alerta: el historial no se reescribe ni se duplica.
    constraint decision_alerta_alerta_unico unique (alerta_id),
    -- El reclamo de §4.2 es por alcance (principal + recurso) y clave.
    constraint decision_alerta_idempotencia_unico unique (
        idempotencia_alcance,
        clave_idempotencia
    ),
    constraint decision_alerta_alerta_fk foreign key (alerta_id)
        references public.alerta (alerta_id),
    constraint decision_alerta_decision_catalogo check (
        decision in ('CONFIRMADA', 'RECHAZADA', 'ESCALADA')
    ),
    constraint decision_alerta_aeropuerto_catalogo check (
        aeropuerto in ('SCL', 'LIM')
    ),
    constraint decision_alerta_alerta_formato check (
        alerta_id ~ '^ALT-[0-9]{5}$'
    ),
    constraint decision_alerta_actor_formato check (
        actor_sub ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    ),
    constraint decision_alerta_clave_formato check (
        clave_idempotencia ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    ),
    constraint decision_alerta_alcance_formato check (
        btrim(idempotencia_alcance) <> ''
        and length(idempotencia_alcance) <= 500
    ),
    constraint decision_alerta_huella_formato check (
        huella_peticion ~ '^[0-9a-f]{64}$'
    ),
    -- El snapshot de la ruta es una lista de pasos; los minutos son finitos
    -- (``NaN`` se ordena por encima de ``Infinity`` y queda fuera del rango).
    constraint decision_alerta_ruta_pasos_forma check (
        jsonb_typeof(ruta_pasos) = 'array'
    ),
    constraint decision_alerta_ruta_minutos_forma check (
        ruta_minutos is null
        or (ruta_minutos >= 0 and ruta_minutos < 'Infinity'::double precision)
    ),
    -- `riesgo_mostrado` informa lo que el operador vio: si se mostró, hubo
    -- puntaje publicado; si no, no se inventa ninguno (§5.4).
    constraint decision_alerta_riesgo_coherente check (
        (riesgo_mostrado and riesgo_puntaje is not null)
        or (not riesgo_mostrado and riesgo_puntaje is null)
    ),
    constraint decision_alerta_puntaje_forma check (
        riesgo_puntaje is null
        or (riesgo_puntaje > '-Infinity'::double precision
            and riesgo_puntaje < 'Infinity'::double precision)
    ),
    -- Motivo acotado y opcional: cuando viaja, no es vacío ni supera 500.
    constraint decision_alerta_motivo_rango check (
        motivo is null
        or (btrim(motivo) <> '' and length(motivo) <= 500)
    )
);

comment on table public.decision_alerta is
    'Auditoría de solo anexado de la decisión humana de una alerta de rampa: una fila por alerta, con el snapshot de lo que el operador vio.';
comment on column public.decision_alerta.decidido_en is
    'Instante del servidor, fijado por el trigger; ninguna sesión puede declararlo.';
comment on column public.decision_alerta.ruta_minutos is
    'Snapshot de la ruta A* (minutos redondeados a 3 decimales); null si no había ruta interna.';
comment on column public.decision_alerta.ruta_pasos is
    'Snapshot de los pasos de la ruta A* ([{nodo_id, nombre_zona}]); [] si no había ruta.';
comment on column public.decision_alerta.riesgo_mostrado is
    'true si el operador vio la variante disponible de riesgo; entonces riesgo_puntaje lleva el puntaje publicado.';
comment on column public.decision_alerta.idempotencia_alcance is
    'Alcance de idempotencia de §4.2 (principal + recurso + clave), tal como lo arma app.contrato.idempotencia.';
comment on column public.decision_alerta.huella_peticion is
    'SHA-256 canónico del cuerpo de la decisión más su alerta: misma clave con otra huella es conflicto.';
comment on column public.decision_alerta.motivo is
    'Motivo libre del operador, opcional y acotado a 500 caracteres.';

-- Índice de la lectura publicada: la decisión se busca por alerta (la clave
-- única de `decision_alerta_alerta_unico` ya sirve); el alcance de idempotencia
-- tiene la suya. No se agregan índices sin consulta que los respalde.

-- ---------------------------------------------------------------------------
-- 3. Solo anexado y marca del servidor
-- ---------------------------------------------------------------------------
-- El trigger cierra las dos garantías que una ACL no puede dar: `decidido_en`
-- lo fija el servidor (aunque el INSERT llegue con otro valor) y una fila
-- registrada no se reescribe ni se borra nunca, ni siquiera con los privilegios
-- del dueño de la tabla (una migración futura puede desactivarlo a propósito).
create function public.decision_alerta_solo_anexa()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if tg_op = 'UPDATE' or tg_op = 'DELETE' then
        raise exception 'la auditoría de decisiones es de solo anexado'
            using errcode = '42501',
                  detail = 'Una decisión registrada no se actualiza ni se borra.';
    end if;

    -- `now()` es el inicio de la transacción: el instante del servidor, no el
    -- del cliente.
    new.decidido_en := now();
    return new;
end;
$$;

comment on function public.decision_alerta_solo_anexa() is
    'Solo anexado: fija decidido_en con el reloj del servidor y rechaza UPDATE y DELETE.';

create trigger decision_alerta_solo_anexa
    before insert or update or delete on public.decision_alerta
    for each row execute function public.decision_alerta_solo_anexa();

-- ---------------------------------------------------------------------------
-- 4. RLS y lectura por rol (§8): operador en su aeropuerto, presentador global,
--    pasajero sin acceso. Sin políticas de escritura: la única escritura es la
--    función `security definer` de esta migración.
-- ---------------------------------------------------------------------------
alter table public.decision_alerta enable row level security;

create policy decision_alerta_lectura_por_rol on public.decision_alerta
    for select to api_app
    using (
        -- Mismo criterio de claims que 003: sin claims, o con un rol fuera del
        -- catálogo, la política falla cerrada.
        seguridad.rol() = 'presentador'
        or (
            seguridad.rol() = 'operador'
            and aeropuerto = seguridad.aeropuerto()
        )
    );

-- ---------------------------------------------------------------------------
-- 5. Escritura atómica: la única decisión posible (§4.2, §7.4, §8)
-- ---------------------------------------------------------------------------
create function public.decidir_alerta(
    p_alerta_id text,
    p_decision text,
    p_motivo text default null,
    p_clave_idempotencia text default null,
    p_alcance text default null,
    p_huella text default null,
    p_ruta_minutos double precision default null,
    p_ruta_pasos jsonb default null,
    p_riesgo_mostrado boolean default null,
    p_riesgo_puntaje double precision default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, seguridad
as $$
declare
    v_rol        text := seguridad.rol();
    v_aeropuerto text := seguridad.aeropuerto();
    v_sub        text := seguridad.uid()::text;
    v_alerta     public.alerta%rowtype;
    v_registro   public.decision_alerta%rowtype;
    v_previa     public.decision_alerta%rowtype;
    v_decision   text;
    v_motivo     text;
    v_clave      text;
    v_alcance    text;
    v_idempotente boolean := false;
begin
    -- 1. Forma de los argumentos: determinista, antes de cualquier lectura y
    --    de cualquier cerrojo. Un rechazo de forma no deja rastro.
    v_decision := btrim(coalesce(p_decision, ''));
    if v_decision not in ('CONFIRMADA', 'RECHAZADA', 'ESCALADA') then
        raise exception 'decisión fuera del catálogo'
            using errcode = '22023',
                  hint = 'Usa CONFIRMADA, RECHAZADA o ESCALADA.';
    end if;

    if p_alerta_id is null or p_alerta_id !~ '^ALT-[0-9]{5}$' then
        raise exception 'identificador de alerta fuera del formato'
            using errcode = '22023',
                  hint = 'El contrato publica ^ALT-[0-9]{5}$.';
    end if;

    v_motivo := nullif(btrim(coalesce(p_motivo, '')), '');
    if v_motivo is not null and length(v_motivo) > 500 then
        raise exception 'el motivo supera el máximo del contrato'
            using errcode = '22023',
                  hint = 'El motivo es opcional y admite 500 caracteres como máximo.';
    end if;

    v_clave := lower(btrim(coalesce(p_clave_idempotencia, '')));
    if v_clave !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' then
        raise exception 'clave de idempotencia inválida'
            using errcode = '22023',
                  hint = 'La cabecera Idempotency-Key de §4.2 es un UUID canónico.';
    end if;

    v_alcance := nullif(btrim(coalesce(p_alcance, '')), '');
    if v_alcance is null or length(v_alcance) > 500 then
        raise exception 'alcance de idempotencia inválido'
            using errcode = '22023',
                  hint = 'La ruta pasa el alcance que arma app.contrato.idempotencia; nunca un valor de la petición.';
    end if;

    if p_huella is null or p_huella !~ '^[0-9a-f]{64}$' then
        raise exception 'huella de petición inválida'
            using errcode = '22023',
                  hint = 'La huella es el SHA-256 canónico del cuerpo, en hexadecimal minúsculas.';
    end if;

    -- 2. Contexto de operador ya verificado por la ruta (§8): el mismo límite
    --    de confianza que las políticas RLS. El alcance no puede desviarse del
    --    `sub` de la sesión ni del recurso de esta función.
    if v_rol is distinct from 'operador'
       or v_aeropuerto is null
       or v_sub is null
    then
        raise exception 'la decisión exige el contexto de un operador ya verificado por la ruta'
            using errcode = '42501',
                  detail = 'Se requiere app_metadata.rol = operador y aeropuerto SCL o LIM.',
                  hint = 'La ruta fija request.jwt.claims en la transacción con el JWT verificado; la función no deduce identidad de la petición.';
    end if;

    if v_alcance <> v_sub || ':rampa.decision:' || v_clave then
        raise exception 'el alcance de idempotencia no corresponde al principal verificado'
            using errcode = '42501',
                  hint = 'El alcance se arma con el sub del JWT verificado, el recurso rampa.decision y la clave.';
    end if;

    -- 3. Cerrojos, siempre en el mismo orden (clave y después alerta) para que
    --    dos peticiones concurrentes no puedan interbloquearse: la misma clave
    --    se serializa con su cerrojo y la misma alerta con el suyo.
    perform pg_advisory_xact_lock(
        hashtext('latam.decision_alerta.clave'), hashtext(v_alcance)
    );
    perform pg_advisory_xact_lock(
        hashtext('latam.decision_alerta.alerta'), hashtext(p_alerta_id)
    );

    -- 4. Repetición o conflicto de la clave, antes de mirar la alerta: una
    --    repetición no depende del estado actual de la alerta y no vuelve a
    --    escribir nada.
    select * into v_previa
      from public.decision_alerta
     where idempotencia_alcance = v_alcance
       and clave_idempotencia = v_clave;

    if found then
        if v_previa.huella_peticion <> p_huella then
            raise exception 'conflicto de idempotencia: la clave ya se usó con otra carga'
                using errcode = 'LTD01',
                      detail = 'El alcance ya tiene una decisión con otra huella de petición.',
                      hint = 'El router publica CONFLICTO_IDEMPOTENCIA (409); la clave no se reutiliza.';
        end if;

        v_registro := v_previa;
        v_idempotente := true;
    else
        -- 5. La alerta debe existir y estar en el aeropuerto del operador. La
        --    función es `security definer` y el dueño no reevalúa RLS, así que
        --    el filtro territorial es explícito: otra alerta y una inexistente
        --    producen el **mismo** rechazo (LTD03), sin sonda de existencia.
        select * into v_alerta
          from public.alerta
         where alerta_id = p_alerta_id
           and aeropuerto = v_aeropuerto
           for update;

        if not found then
            raise exception 'la alerta no existe o no es visible para esta identidad'
                using errcode = 'LTD03',
                      hint = 'El router publica NO_ENCONTRADO (404) sin distinguir ambos casos.';
        end if;

        -- 6. Nunca se sobrescribe el historial: una decisión por alerta.
        select * into v_previa
          from public.decision_alerta
         where alerta_id = p_alerta_id;

        if found then
            raise exception 'la alerta ya tiene una decisión registrada'
                using errcode = 'LTD02',
                      detail = 'La auditoría es de solo anexado: una segunda decisión no reemplaza la primera.',
                      hint = 'El router publica CONFLICTO_IDEMPOTENCIA (409) con el motivo de la alerta ya decidida.';
        end if;

        if v_alerta.estado_alerta not in ('PENDIENTE_REVISION', 'EN_REVISION') then
            raise exception 'la alerta ya está cerrada'
                using errcode = 'LTD02',
                      detail = 'Solo se decide una alerta pendiente o en revisión.',
                      hint = 'El router publica CONFLICTO_IDEMPOTENCIA (409) con el motivo de la alerta ya decidida.';
        end if;

        -- 7. El alta exige el snapshot de lo que el operador vio: sin él no se
        --    puede afirmar qué ruta ni qué riesgo se mostraron.
        if p_ruta_pasos is null
           or jsonb_typeof(p_ruta_pasos) <> 'array'
           or p_riesgo_mostrado is null
        then
            raise exception 'la decisión exige el snapshot de la alerta'
                using errcode = '22023',
                      hint = 'La ruta pasa los minutos y los pasos de la ruta y si mostró riesgo; nulos solo en la repetición.';
        end if;

        -- 8. Auditoría y estado de la alerta en la misma transacción: o quedan
        --    los dos, o no queda ninguno.
        insert into public.decision_alerta (
            alerta_id,
            decision,
            actor_sub,
            aeropuerto,
            ruta_minutos,
            ruta_pasos,
            riesgo_mostrado,
            riesgo_puntaje,
            idempotencia_alcance,
            clave_idempotencia,
            huella_peticion,
            motivo
        )
        values (
            p_alerta_id,
            v_decision,
            v_sub,
            v_aeropuerto,
            p_ruta_minutos,
            p_ruta_pasos,
            p_riesgo_mostrado,
            p_riesgo_puntaje,
            v_alcance,
            v_clave,
            p_huella,
            v_motivo
        )
        returning * into v_registro;

        update public.alerta
           set estado_alerta = case v_decision
                   when 'CONFIRMADA' then 'CONFIRMADA'
                   when 'RECHAZADA' then 'RECHAZADA'
                   else 'EN_REVISION'
               end
         where alerta_id = p_alerta_id
           and estado_alerta in ('PENDIENTE_REVISION', 'EN_REVISION');
    end if;

    -- 9. Respuesta: la forma publicada, con la misma huella en la repetición.
    return jsonb_build_object(
        'decision_id', v_registro.decision_id::text,
        'alerta_id', v_registro.alerta_id,
        'decision', v_registro.decision,
        'aeropuerto', v_registro.aeropuerto,
        'decidido_en', to_char(
            v_registro.decidido_en at time zone 'UTC',
            'YYYY-MM-DD"T"HH24:MI:SS"Z"'
        ),
        'motivo', v_registro.motivo,
        'ruta_minutos', v_registro.ruta_minutos,
        'ruta_pasos', v_registro.ruta_pasos,
        'riesgo_mostrado', v_registro.riesgo_mostrado,
        'riesgo_puntaje', v_registro.riesgo_puntaje,
        'idempotente', v_idempotente
    );
end;
$$;

comment on function public.decidir_alerta(
    text, text, text, text, text, text, double precision, jsonb, boolean, double precision
) is
    'Única escritura de la decisión: valida el operador y su aeropuerto, resuelve repetición y conflicto de idempotencia, rechaza una segunda decisión sin sobrescribir el historial y registra auditoría y estado en una sola transacción.';

-- ---------------------------------------------------------------------------
-- 6. ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- La tabla se crea aquí, así que no hereda privilegios de 001; el proyecto
-- Supabase concede por defecto a `anon` y `authenticated` sobre las tablas
-- nuevas de `public`. Se retira solo sobre estos objetos, sin tocar los default
-- ACL (afectarían objetos ajenos), igual que 002 y 003.
revoke all on public.decision_alerta from public;
revoke all on public.decision_alerta from api_app;

revoke all on function public.decision_alerta_solo_anexa() from public;
revoke all on function public.decision_alerta_solo_anexa() from api_app;

revoke all on function public.decidir_alerta(
    text, text, text, text, text, text, double precision, jsonb, boolean, double precision
) from public;
revoke all on function public.decidir_alerta(
    text, text, text, text, text, text, double precision, jsonb, boolean, double precision
) from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.decision_alerta from %I', v_rol);
        execute format(
            'revoke all on function public.decision_alerta_solo_anexa() from %I', v_rol
        );
        execute format(
            'revoke all on function public.decidir_alerta(text, text, text, text, '
            'text, text, double precision, jsonb, boolean, double precision) from %I',
            v_rol
        );
    end loop;
end
$$;

-- API: solo lectura de las columnas publicadas. `actor_sub` (sujeto de Auth),
-- el alcance, la clave y la huella de idempotencia son internos y no viajan al
-- cliente; el operador no necesita privilegio de escritura porque la función
-- `security definer` los aporta.
grant select (
    decision_id,
    alerta_id,
    decision,
    aeropuerto,
    decidido_en,
    motivo,
    ruta_minutos,
    ruta_pasos,
    riesgo_mostrado,
    riesgo_puntaje
) on public.decision_alerta to api_app;

grant execute on function public.decidir_alerta(
    text, text, text, text, text, text, double precision, jsonb, boolean, double precision
) to api_app;

commit;
