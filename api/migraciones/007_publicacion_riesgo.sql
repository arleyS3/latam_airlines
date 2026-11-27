-- 007_publicacion_riesgo.sql · publicación observada del puntaje de riesgo y
-- lectura acotada del detalle por alerta (T16 · S7·S8 de
-- odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §6.1 (variante `riesgo`: `disponible: true` solo si existe
-- puntaje persistido, `disponible_desde <= fecha_alerta_utc` y
-- `corte_utc <= fecha_alerta_utc`; el «fuera de la partición de prueba»
-- degrada a `disponible: false`), §5.4 (`riesgo` con sus seis claves y
-- `corte_utc` en ISO-8601 UTC con `Z`), §7.1 (tabla `puntaje_riesgo`, único
-- `(equipaje_id, vuelo_id)`) y §8 (RLS activa, API con `api_app`, sin
-- `service_role`, claims de `app_metadata`, matriz de permisos: solo el
-- `operador` recibe el detalle de puntaje).
--
-- Por qué esta migración existe. `005_puntaje_riesgo.sql` registra
-- `disponible_desde` con `clock_timestamp()` y advierte con precisión que ese
-- instante es una **cota inferior de publicación**: la fila no es visible
-- hasta el `COMMIT`. Servir `disponible: true` con esa sola columna afirmaría
-- que el puntaje «estaba disponible» incluso si su transacción se revirtió o
-- si el `INSERT` y la consulta ocurrieron en la misma transacción. Esta
-- unidad añade la evidencia que faltaba y la única lectura acotada.
--
-- Alcance: la prueba de transacción del puntaje, la tabla de evidencia de
-- publicación observada, su inmutabilidad y **una** función de lectura. No
-- hay router, ni adaptador `app/`, ni entrenamiento, ni inferencia, ni carga
-- de puntajes: la tabla real sigue **vacía**. `004_simulacion.sql` y
-- `006_consultas.sql` son otras unidades y **no** son prerrequisito; esta
-- migración se apoya solo en las comprometidas `001`–`003` y `005`.
--
-- 1. Prueba de la transacción que insertó el puntaje
--
--    `public.puntaje_riesgo.txid_insercion` (`xid8`) guarda el identificador
--    de la **transacción de nivel superior** que insertó la fila. Lo fija un
--    disparador `BEFORE INSERT` con `pg_current_xact_id()`: lo decide la base,
--    no el escritor, y `pg_current_xact_id()` devuelve siempre el `xid` de
--    nivel superior, así que una subtransacción (`savepoint`) no puede
--    disfrazarse de transacción distinta.
--
--    La columna es **nula** en las filas anteriores a esta migración y no se
--    reescribe ni se rellena: esas filas **no son publicables** y toda
--    observación de ellas falla cerrada (más abajo). Así la migración no deja
--    filas a medio probar ni inventa un dato que no se puede reconstruir.
--
-- 2. Evidencia de publicación observada
--
--    `public.publicacion_puntaje_riesgo` guarda **una** fila por par
--    `(equipaje_id, vuelo_id)` con tres datos que fija la base:
--
--      · `txid_insercion_puntaje`: copia del `xid` del puntaje observado, para
--        que la evidencia identifique **exactamente** la inserción que vio (y
--        no cualquier fila que ocupara ese par después);
--      · `observado_en`: el instante real (`clock_timestamp()`) del `INSERT` de
--        la evidencia, tomado por el disparador **después** de leer el puntaje
--        en la misma ejecución;
--      · la clave del par, única, y la FK al puntaje.
--
--    El disparador `BEFORE INSERT` valida, en este orden, y falla cerrado:
--
--      a) el puntaje del par existe (si no, `23503`);
--      b) el puntaje trae prueba de transacción no nula (si no, `23514`):
--         una fila anterior a `007` no es publicable;
--      c) la transacción de nivel superior del publicador **no** es la que
--         insertó el puntaje (si lo es, `23514`): la observación tiene que
--         ocurrir en otra transacción;
--      d) `observado_en` no precede a `disponible_desde` (`23514`), por si el
--         reloj del servidor retrocede.
--
--    Qué prueba (c) y qué no. Bajo MVCC, una fila insertada por otra
--    transacción solo es visible si esa transacción ya confirmó, así que
--    encontrar la fila con un `xid` distinto al del publicador prueba que el
--    `COMMIT` del puntaje ocurrió **antes** de la lectura del disparador.
--    `observado_en` se toma después de esa lectura dentro de la misma
--    ejecución, de modo que el instante registrado es posterior al `COMMIT`
--    del puntaje: es una **observación** de una fila ya comprometida, no una
--    promesa. Vale igual con `READ COMMITTED` (la instantánea es por
--    sentencia) y con `REPEATABLE READ` (la instantánea visible es anterior al
--    instante medido).
--
--    Precisión honesta (lo que este instante **no** prueba):
--      · **no** prueba publicación HTTP ni que el API haya servido el puntaje:
--        prueba que una sesión de base de datos con privilegio de escritura
--        (el publicador offline confiable) observó la fila comprometida;
--      · **no** prueba confiabilidad del proceso más allá de su ACL: la
--        confianza la da el privilegio (`service_role` o el dueño de la
--        migración) y el hecho de que ningún rol del API puede escribir aquí;
--      · **no** prueba que el puntaje se calculó bien: eso lo declaran
--        `modelo`, `version_modelo`, `particion` y `corte_utc` de `005`.
--
--    La tabla es **append-only** (`UPDATE` y `DELETE` rechazados, `23514`) y la
--    FK al puntaje impide borrar la fila observada. No se puede retroceder el
--    instante: el escritor no lo declara y el disparador lo sobreescribe.
--
-- 3. Lectura acotada: `public.riesgo_publicado_alerta(p_alerta_id)`
--
--    Es la **única** capacidad nueva y no entrega tablas. `SECURITY DEFINER`
--    con `search_path = pg_catalog` y todos los objetos calificados, para que
--    un `search_path` hostil del llamador no pueda redirigir la consulta.
--    Recibe **solo** el identificador de alerta de la ruta §5.4 y devuelve la
--    variante `disponible: true` de §5.4 (seis claves, `corte_utc` en ISO-8601
--    UTC con `Z` y segundos) o `NULL`. Nunca lanza por datos del almacén.
--
--    Devuelve `NULL` —sin distinguir motivos, para no ofrecer un oráculo de
--    existencia ni de alcance— cuando se cumple cualquiera de estas guardas:
--
--      · no hay claims o el rol no es exactamente `operador` (§8; `pasajero`,
--        `presentador` y roles fuera del catálogo nunca reciben puntaje);
--      · el aeropuerto del claim no es del catálogo (`SCL` o `LIM`);
--      · el identificador no tiene la forma `ALT-\d{5}`;
--      · la alerta no existe, **no es visible al corte de la transacción**
--        (`fecha_alerta_utc <= seguridad.corte_utc()`, el mismo corte que las
--        políticas de `002`/`003`) o su aeropuerto no es el del operador;
--      · no hay puntaje para el **par exacto** `(equipaje_id, vuelo_id)` de
--        esa alerta —coincidencia explícita de los dos valores, no solo del
--        equipaje—;
--      · el puntaje no declara la procedencia held-out (`SVM-RBF-C0.1`,
--        `particion = 'prueba'`, `procedencia = 'LOTE_OFFLINE'`);
--      · el puntaje no tiene prueba de transacción (`txid_insercion is not
--        null`) o la evidencia no observó exactamente esa inserción;
--      · no hay evidencia de publicación observada;
--      · el corte de las variables del puntaje es posterior a la alerta
--        (`corte_utc <= fecha_alerta_utc`, inclusivo);
--      · la observación es posterior a la fecha histórica de la alerta
--        (`observado_en <= fecha_alerta_utc`, inclusivo).
--
--    Consecuencia deliberada y documentada: como `observado_en` es un instante
--    real del servidor tomado al publicar, solo una alerta cuya marca histórica
--    sea **igual o posterior** a esa observación puede recibir
--    `disponible: true`. Para las alertas históricas del piloto (anteriores a
--    la publicación) la condición no se cumple y el detalle sigue degradando a
--    `disponible: false` con su `motivo`: **servir queda cerrado** hasta que
--    exista un lote offline que publique antes del corte de la alerta que
--    corresponda. No se relaja la regla para «hacer aparecer» puntajes.
--
--    Nota técnica: `corte_utc <= fecha_alerta_utc` es consecuencia de las otras
--    guardas (`disponible_desde >= corte_utc` de `005`, `observado_en >=
--    disponible_desde` del disparador y `observado_en <= fecha_alerta_utc`) en
--    condiciones de reloj monótono. Se mantiene **explícita** porque es la
--    regla de §6.1 y no debe depender de una cadena de inferencias ni del reloj.
--
-- 4. ACL y terceros
--
--    `api_app` no recibe ningún privilegio de tabla sobre `puntaje_riesgo` ni
--    sobre la evidencia, y ninguna consulta de puntajes: solo `EXECUTE` sobre
--    la función de lectura, que decide con sus guardas. Las funciones de
--    disparador no son ejecutables por el API. `service_role` (lote offline y
--    publicador confiable, §8) conserva la lectura y la escritura del puntaje
--    que le dio `005` y recibe `SELECT` e `INSERT` sobre la evidencia, sin
--    `UPDATE` ni `DELETE`. Las revocaciones son explícitas sobre **estos**
--    objetos: los default ACL y los grants de objetos ajenos quedan intactos,
--    igual que en `002`, `003` y `005`.
--
-- Se aplica una sola vez por base, después de `005_puntaje_riesgo.sql`, en una
-- única transacción: si algo falla, no queda la evidencia a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/007_publicacion_riesgo.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Prueba de la transacción de nivel superior que insertó el puntaje
-- ---------------------------------------------------------------------------
alter table public.puntaje_riesgo
    add column txid_insercion xid8;

comment on column public.puntaje_riesgo.txid_insercion is
    'XID8 de la transacción de nivel superior que insertó la fila, fijado por la base con pg_current_xact_id(). NULL en filas anteriores a 007: esas filas no son publicables.';

-- La base captura el `xid`; el escritor no lo declara. `SECURITY DEFINER` con
-- `search_path` fijo para que la captura no dependa de los privilegios ni del
-- `search_path` del escritor del puntaje.
create function public.registrar_transaccion_puntaje()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
begin
    -- `pg_current_xact_id()` asigna (si hacía falta) y devuelve el `xid` de la
    -- transacción de nivel superior: una subtransacción nunca cambia el valor.
    -- Se ignora cualquier valor declarado por el escritor.
    new.txid_insercion := pg_current_xact_id();

    return new;
end;
$$;

comment on function public.registrar_transaccion_puntaje() is
    'Fija puntaje_riesgo.txid_insercion con el XID8 de la transacción de nivel superior; ignora el valor del escritor.';

revoke all on function public.registrar_transaccion_puntaje() from public;
revoke all on function public.registrar_transaccion_puntaje() from api_app;

create trigger puntaje_riesgo_transaccion_registrada
    before insert on public.puntaje_riesgo
    for each row execute function public.registrar_transaccion_puntaje();

-- ---------------------------------------------------------------------------
-- 2. Evidencia de publicación observada
-- ---------------------------------------------------------------------------
create table public.publicacion_puntaje_riesgo (
    equipaje_id            text        not null,
    vuelo_id               text        not null,
    -- Copia del `xid` del puntaje observado: identifica la inserción exacta.
    txid_insercion_puntaje xid8        not null,
    -- Instante real del INSERT de la evidencia, posterior a la observación.
    observado_en           timestamptz not null,

    -- Una sola observación por par: la evidencia no se duplica ni se apila.
    constraint publicacion_puntaje_riesgo_pk primary key (equipaje_id, vuelo_id),
    -- El par observado tiene que existir como puntaje. Sin cascada: borrar el
    -- puntaje observado se rechaza (la evidencia es prueba, no caché).
    constraint publicacion_puntaje_riesgo_fk foreign key (equipaje_id, vuelo_id)
        references public.puntaje_riesgo (equipaje_id, vuelo_id),
    -- El instante no puede ser infinito: haría imposible la comparación o la
    -- volvería trivial.
    constraint publicacion_puntaje_riesgo_observado_finito check (
        observado_en > '-infinity'::timestamptz
        and observado_en < 'infinity'::timestamptz
    )
);

comment on table public.publicacion_puntaje_riesgo is
    'Evidencia inmutable de que un publicador confiable observó el puntaje ya confirmado de un par (equipaje, vuelo). Una fila por par; nace vacía; solo la escribe service_role o el dueño de la migración.';
comment on column public.publicacion_puntaje_riesgo.txid_insercion_puntaje is
    'XID8 de la transacción que insertó el puntaje observado. Copia tomada de puntaje_riesgo al observar; ata la evidencia a esa inserción exacta.';
comment on column public.publicacion_puntaje_riesgo.observado_en is
    'Instante real (clock_timestamp) del INSERT de la evidencia, tomado después de leer el puntaje en la misma ejecución. Prueba observación de una fila comprometida, no publicación HTTP.';

-- Observación: valida y completa la fila. `SECURITY DEFINER` con `search_path`
-- fijo: la lectura del puntaje se hace como dueño de la migración, así que no
-- depende de que el publicador tenga privilegios de lectura ni de RLS, y el
-- escritor no puede sustituir la validación. El rol no cambia la instantánea:
-- la lectura sigue ocurriendo en la instantánea de la transacción del
-- publicador, que es justo lo que hace probatoria la visibilidad.
create function public.registrar_publicacion_puntaje()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    v_txid_puntaje     xid8;
    v_disponible_desde timestamptz;
    v_observado_en     timestamptz;
begin
    -- a) El par tiene que existir como puntaje. El bloqueo de fila (`for
    --    share`) impide que una actualización o borrado concurrente del
    --    puntaje se cuele entre la comprobación y la escritura de la evidencia.
    select p.txid_insercion, p.disponible_desde
      into v_txid_puntaje, v_disponible_desde
      from public.puntaje_riesgo p
     where p.equipaje_id = new.equipaje_id
       and p.vuelo_id = new.vuelo_id
       for share;

    if not found then
        raise exception 'no hay puntaje registrado para el par observado'
            using errcode = 'foreign_key_violation',
                  detail = 'La evidencia de publicación solo puede referirse a un puntaje existente.';
    end if;

    -- b) Filas anteriores a 007: sin prueba de transacción no hay publicación.
    if v_txid_puntaje is null then
        raise exception 'el puntaje no tiene prueba de su transacción de inserción'
            using errcode = 'check_violation',
                  detail = 'Las filas anteriores a 007 no son publicables (fallo cerrado).';
    end if;

    -- c) La observación tiene que ocurrir en otra transacción de nivel
    --    superior: en la misma, el puntaje no estaba confirmado al observarlo
    --    (y en una subtransacción el `xid` de nivel superior es el mismo).
    if v_txid_puntaje = pg_current_xact_id() then
        raise exception 'la publicación ocurre en la misma transacción que el INSERT del puntaje'
            using errcode = 'check_violation',
                  detail = 'La observación exige que el puntaje ya esté confirmado en otra transacción de nivel superior.';
    end if;

    -- d) El instante se toma después de la lectura anterior: una fila visible
    --    con otro `xid` ya confirmó, así que este instante es posterior a ese
    --    COMMIT. Se comprueba además que el reloj no haya retrocedido respecto
    --    de la disponibilidad registrada por 005.
    v_observado_en := clock_timestamp();

    if v_observado_en < v_disponible_desde then
        raise exception 'la observación precede a la disponibilidad registrada del puntaje'
            using errcode = 'check_violation',
                  detail = 'El reloj del servidor retrocedió respecto de puntaje_riesgo.disponible_desde.';
    end if;

    new.txid_insercion_puntaje := v_txid_puntaje;
    new.observado_en := v_observado_en;

    return new;
end;
$$;

comment on function public.registrar_publicacion_puntaje() is
    'Valida y completa la evidencia de publicación: exige puntaje existente, con prueba de transacción, observado desde otra transacción de nivel superior; fija observado_en con clock_timestamp.';

revoke all on function public.registrar_publicacion_puntaje() from public;
revoke all on function public.registrar_publicacion_puntaje() from api_app;

create trigger publicacion_puntaje_riesgo_registrada
    before insert on public.publicacion_puntaje_riesgo
    for each row execute function public.registrar_publicacion_puntaje();

-- Append-only: la evidencia no se corrige ni se borra.
create function public.proteger_publicacion_puntaje()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    raise exception 'public.publicacion_puntaje_riesgo es append-only: % no se permite', tg_op
        using errcode = 'check_violation';
end;
$$;

comment on function public.proteger_publicacion_puntaje() is
    'Rechaza UPDATE y DELETE: el instante observado es evidencia inmutable.';

revoke all on function public.proteger_publicacion_puntaje() from public;
revoke all on function public.proteger_publicacion_puntaje() from api_app;

create trigger publicacion_puntaje_riesgo_append_only
    before update or delete on public.publicacion_puntaje_riesgo
    for each row execute function public.proteger_publicacion_puntaje();

-- ---------------------------------------------------------------------------
-- 3. RLS activa y sin políticas: fallo cerrado en ambas tablas
-- ---------------------------------------------------------------------------
-- La lectura del API no pasa por RLS ni por privilegios de tabla: pasa por la
-- función `security definer` del punto 4. `service_role` (publicador) entra
-- por su `bypassrls` de Supabase, como ya ocurre con el lote del puntaje.
alter table public.publicacion_puntaje_riesgo enable row level security;

-- ---------------------------------------------------------------------------
-- 4. Lectura acotada por alerta autorizada (única capacidad nueva)
-- ---------------------------------------------------------------------------
create function public.riesgo_publicado_alerta(p_alerta_id text)
returns jsonb
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
declare
    -- Catálogo cerrado de la procedencia held-out (§6.1). Un modelo nuevo
    -- exige una migración explícita, no un valor libre.
    c_modelo      constant text := 'SVM-RBF-C0.1';
    c_particion   constant text := 'prueba';
    c_procedencia constant text := 'LOTE_OFFLINE';
    v_rol         text := seguridad.rol();
    v_aeropuerto  text := seguridad.aeropuerto();
    v_alerta      public.alerta%rowtype;
    v_puntaje     double precision;
    v_umbral      double precision;
    v_modelo      text;
    v_corte_utc   timestamptz;
begin
    -- Sin identificador con la forma del contrato no hay nada que resolver.
    if p_alerta_id is null or p_alerta_id !~ '^ALT-[0-9]{5}$' then
        return null;
    end if;

    -- Canal (§8): solo `operador` con un aeropuerto válido del catálogo.
    if v_rol is distinct from 'operador' or v_aeropuerto is null then
        return null;
    end if;

    -- Alerta local y vigente al corte de la transacción: el mismo corte que
    -- aplican las políticas de 002/003, sin exposición de filas ajenas.
    select *
      into v_alerta
      from public.alerta a
     where a.alerta_id = p_alerta_id
       and a.aeropuerto = v_aeropuerto
       and a.fecha_alerta_utc <= seguridad.corte_utc();

    if not found then
        return null;
    end if;

    -- Par exacto, procedencia held-out, prueba de transacción y la regla de
    -- §6.1 sobre el corte de las variables, más la evidencia observada de que
    -- ese mismo puntaje ya estaba confirmado antes de la marca de la alerta.
    select p.puntaje, p.umbral, p.modelo, p.corte_utc
      into v_puntaje, v_umbral, v_modelo, v_corte_utc
      from public.puntaje_riesgo p
      join public.publicacion_puntaje_riesgo pb
        on pb.equipaje_id = p.equipaje_id
       and pb.vuelo_id = p.vuelo_id
       and pb.txid_insercion_puntaje = p.txid_insercion
     where p.equipaje_id = v_alerta.equipaje_id
       and p.vuelo_id = v_alerta.vuelo_id
       and p.modelo = c_modelo
       and p.particion = c_particion
       and p.procedencia = c_procedencia
       and p.txid_insercion is not null
       and p.corte_utc <= v_alerta.fecha_alerta_utc
       and pb.observado_en <= v_alerta.fecha_alerta_utc;

    if not found then
        return null;
    end if;

    -- Variante `disponible: true` de §5.4: seis claves, margen y umbral como
    -- números, `supera_umbral` inclusivo (informa, no decide) y `corte_utc` en
    -- ISO-8601 UTC con `Z` y precisión de segundos (§4.2).
    return jsonb_build_object(
        'disponible', true,
        'puntaje', v_puntaje,
        'umbral', v_umbral,
        'supera_umbral', v_puntaje >= v_umbral,
        'modelo', v_modelo,
        'corte_utc', to_char(
            v_corte_utc at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'
        )
    );
end;
$$;

comment on function public.riesgo_publicado_alerta(text) is
    'Única lectura del detalle de puntaje: por alerta autorizada, solo operador con aeropuerto propio y alerta visible al corte; exige par exacto, procedencia held-out, prueba de transacción, corte y observación no posteriores a la alerta. Devuelve NULL en cualquier otro caso.';

revoke all on function public.riesgo_publicado_alerta(text) from public;
revoke all on function public.riesgo_publicado_alerta(text) from api_app;

-- ---------------------------------------------------------------------------
-- 5. ACL explícita: mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- El proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` privilegios sobre las tablas y funciones nuevas de `public`.
-- Se revoca solo sobre estos objetos, sin tocar los default ACL (afectarían
-- objetos ajenos), igual que 002, 003 y 005.
revoke all on public.publicacion_puntaje_riesgo from public;
revoke all on public.publicacion_puntaje_riesgo from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.publicacion_puntaje_riesgo from %I', v_rol);
        execute format(
            'revoke all on function public.registrar_transaccion_puntaje(), '
            'public.registrar_publicacion_puntaje(), '
            'public.proteger_publicacion_puntaje(), '
            'public.riesgo_publicado_alerta(text) from %I', v_rol);
    end loop;
end
$$;

-- Publicador confiable (§8): escribe la evidencia y lee el puntaje; no la
-- corrige ni la borra. No ejecuta el lector, que es del API.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on public.publicacion_puntaje_riesgo from service_role';
        execute 'grant select, insert on public.publicacion_puntaje_riesgo to service_role';
        execute 'revoke all on function public.riesgo_publicado_alerta(text) from service_role';
    end if;
end
$$;

-- API (§8): la única capacidad nueva es ejecutar el lector acotado. No hay
-- privilegios de tabla ni consulta directa del puntaje para `api_app`.
grant execute on function public.riesgo_publicado_alerta(text) to api_app;

commit;
