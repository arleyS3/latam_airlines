-- 013_perfil_vuelo.sql · perfiles retrospectivos por vuelo (K-Means) con una
-- única lectura acotada (T26 · S7 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §6.1 («K-Means queda separado. Es análisis retrospectivo por
-- vuelo, no un insumo de esta ruta [el Centinela]. Se materializa en lote
-- (`interno.perfil_vuelo`) y no se sirve en `/api/v1` en esta fase; si se
-- expone luego, será con el mismo sobre y un endpoint nuevo, nunca dentro de
-- las cinco rutas actuales»), §7.1 (`interno.perfil_vuelo`, clave/unicidad
-- `vuelo_id`, origen K-Means en lote), §2 (vocabulario controlado, fechas UTC)
-- y §8 (RLS, `api_app` sin `service_role`, mínimo privilegio).
--
-- Qué materializa este corte. El lote `api/ml/kmeans.py` (T24) ya calcula el
-- perfil de cada vuelo y exporta un CSV plano; `api/ml/cargar_perfiles.py`
-- (T26) lo carga aquí. Esta migración define el destino y la **única** lectura
-- que el API puede hacer de él.
--
-- Independencia: depende de `001` (esquema `interno` y `public.vuelo`) y de
-- nada más. No usa `seguridad.*` (002), ni `alerta` (003), ni el puntaje de
-- riesgo (005/007), ni ninguna otra unidad: se aplica sola sobre `001` y
-- funciona igual con o sin ellas. Es deliberado que el lector lea los claims de
-- la transacción (`request.jwt.claims`) en vez de apoyarse en el esquema
-- `seguridad` de 002, para que esta unidad no arrastre prerrequisitos.
--
-- 1. `interno.perfil_vuelo`: un perfil retrospectivo por vuelo
--
--    · `vuelo_id` es la clave (§7.1: `interno.perfil_vuelo` | `vuelo_id`) y la
--      FK a `public.vuelo` impide un perfil de un vuelo que no existe.
--    · `perfil` es el número de grupo del lote (`1…k`, §6.1) y `etiqueta` la
--      frase corta derivada de los dos rasgos dominantes del centroide; se
--      acota en longitud y sin espacios en los extremos porque viaja en el
--      sobre de respuesta.
--    · `silueta` es la silueta del `k` elegido en el lote: un número **finito**
--      en `[-1, 1]`. `numeric` admite `NaN`, así que se excluye explícitamente
--      (`NaN` no cumple ninguna comparación y pasaría un `between` suelto).
--    · `version_modelo` y `lote` identifican la corrida que produjo la fila:
--      el `protocolo` del lote (`kmeans++/semilla42/n_init50/sklearn…`) y un
--      identificador estable del contenido del archivo cargado.
--    · `calculado_en` lo fija el servidor con `now()` en un disparador
--      `BEFORE INSERT`; el escritor no lo declara. La tabla es **append-only**:
--      `UPDATE` y `DELETE` se rechazan con `23514`, igual que `005`, `007`,
--      `011` y `012`. Como la clave es `vuelo_id`, un lote nuevo **no**
--      reescribe el perfil ya guardado: la primera carga gana y el cargador
--      informa `insertados: 0`. Cambiar un perfil exige una migración
--      explícita, no un `UPDATE` silencioso.
--
-- 2. `public.perfil_vuelo_de(text)`: la única lectura
--
--    `SECURITY DEFINER` con `search_path = pg_catalog` y objetos calificados.
--    Devuelve el perfil de **un** vuelo (`jsonb`) o `NULL`, y no distingue
--    motivos: sin claims, con `pasajero`, con un rol fuera del catálogo, con un
--    identificador fuera de formato, con un vuelo inexistente o con un vuelo
--    existente pero sin perfil, el resultado es el mismo `NULL`. Así la ruta no
--    es un oráculo de existencia y responde `404 NO_ENCONTRADO` en todos esos
--    casos. Nunca devuelve filas de otros vuelos ni agregados del lote.
--
--    El perfil es **retrospectivo**: describe un vuelo ya operado. No es un
--    puntaje de riesgo, no se calcula aquí, no se recalcula por petición y no
--    alimenta al Centinela (§6.1).
--
-- 3. RLS y ACL explícita
--
--    `interno.perfil_vuelo` queda fuera del alcance del API: RLS activa y sin
--    políticas (falla cerrado) y **ningún** privilegio de tabla para `api_app`;
--    el esquema `interno` ya está sin `USAGE` desde `001`. `service_role`
--    (cargador y migraciones, §8) recibe `SELECT` e `INSERT`, sin `UPDATE` ni
--    `DELETE`. El API solo recibe `EXECUTE` sobre el lector. Las revocaciones
--    son explícitas sobre **estos** objetos: los default ACL y los grants de
--    objetos ajenos quedan intactos, igual que en `002`, `005`, `007`, `011` y
--    `012`.
--
-- Se aplica una sola vez por base, después de `012_metricas_modelo.sql`, en una
-- única transacción: si algo falla, no queda la tabla a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/013_perfil_vuelo.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Un perfil retrospectivo por vuelo (§7.1)
-- ---------------------------------------------------------------------------
create table interno.perfil_vuelo (
    vuelo_id       text          not null,
    -- Grupo del lote (1…k) y su etiqueta corta, la del CSV exportado por T24.
    perfil         integer       not null,
    etiqueta       text          not null,
    -- Silueta del k elegido en el lote; finita y en [-1, 1].
    silueta        numeric(9, 6) not null,
    -- Procedencia del lote: protocolo reproducible e identidad del archivo.
    version_modelo text          not null,
    lote           text          not null,
    -- Instante del servidor. Lo fija el disparador; sin valor aceptado del
    -- escritor y sin `default` que el escritor pueda sustituir.
    calculado_en   timestamptz   not null,

    constraint perfil_vuelo_pk primary key (vuelo_id),
    constraint perfil_vuelo_vuelo_fk foreign key (vuelo_id)
        references public.vuelo (vuelo_id),
    -- El lote numera sus grupos desde 1; un perfil 0 no existe en el CSV.
    constraint perfil_vuelo_perfil_positivo check (perfil >= 1),
    -- La etiqueta es una frase corta y publicable: no vacía, sin extremos en
    -- blanco y acotada (viaja tal cual en `datos.etiqueta`).
    constraint perfil_vuelo_etiqueta_formato check (
        etiqueta = btrim(etiqueta)
        and char_length(etiqueta) between 1 and 160
    ),
    -- `numeric` admite `NaN`/`Infinity`: se excluyen antes de comparar rangos.
    constraint perfil_vuelo_silueta_finita check (silueta <> 'NaN'::numeric),
    constraint perfil_vuelo_silueta_acotada check (silueta between -1 and 1),
    -- Formato del protocolo del lote (`kmeans++/‹semilla›/…` admite `+`) y del
    -- identificador de la carga.
    constraint perfil_vuelo_version_formato check (
        version_modelo ~ '^[0-9A-Za-z][0-9A-Za-z._+/-]{0,63}$'
    ),
    constraint perfil_vuelo_lote_formato check (
        lote ~ '^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$'
    ),
    constraint perfil_vuelo_instante_finito check (
        calculado_en > '-infinity'::timestamptz
        and calculado_en < 'infinity'::timestamptz
    )
);

comment on table interno.perfil_vuelo is
    'Perfil retrospectivo por vuelo del lote K-Means (T24/T26): un grupo y su silueta, con la versión y el lote que los produjeron. Append-only y fuera del alcance del API: solo se lee con public.perfil_vuelo_de(text).';
comment on column interno.perfil_vuelo.vuelo_id is
    'Clave del perfil y FK a public.vuelo (§7.1): no hay perfil de un vuelo inexistente.';
comment on column interno.perfil_vuelo.perfil is
    'Número de grupo del lote (1…k), en el orden retrospectivo del cuaderno.';
comment on column interno.perfil_vuelo.etiqueta is
    'Frase corta derivada de los dos rasgos dominantes del centroide; no inventa significado de negocio.';
comment on column interno.perfil_vuelo.silueta is
    'Silueta del k elegido en el lote; finita y en [-1, 1]. No es una probabilidad ni un riesgo.';
comment on column interno.perfil_vuelo.version_modelo is
    'Protocolo reproducible del lote (k-means++, semilla, n_init y versión de scikit-learn).';
comment on column interno.perfil_vuelo.lote is
    'Identificador estable del archivo cargado; dos cargas del mismo contenido comparten lote.';
comment on column interno.perfil_vuelo.calculado_en is
    'Instante del servidor (now() del disparador); el escritor no puede declararlo.';

-- ---------------------------------------------------------------------------
-- 2. Solo anexado e instante del servidor
-- ---------------------------------------------------------------------------
create function interno.perfil_vuelo_solo_anexa()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if tg_op = 'UPDATE' or tg_op = 'DELETE' then
        raise exception 'interno.perfil_vuelo es append-only: % no se permite', tg_op
            using errcode = 'check_violation';
    end if;

    -- `now()` es el inicio de la transacción: el instante del servidor, nunca
    -- el del cliente. Un valor declarado por el escritor se descarta.
    new.calculado_en := now();

    return new;
end;
$$;

comment on function interno.perfil_vuelo_solo_anexa() is
    'Solo anexado: fija calculado_en con el reloj del servidor y rechaza UPDATE y DELETE.';

revoke all on function interno.perfil_vuelo_solo_anexa() from public;
revoke all on function interno.perfil_vuelo_solo_anexa() from api_app;

create trigger perfil_vuelo_solo_anexa
    before insert or update or delete on interno.perfil_vuelo
    for each row execute function interno.perfil_vuelo_solo_anexa();

-- ---------------------------------------------------------------------------
-- 3. RLS activa: sin políticas, el acceso directo falla cerrado
-- ---------------------------------------------------------------------------
alter table interno.perfil_vuelo enable row level security;

-- ---------------------------------------------------------------------------
-- 4. Lectura acotada: el perfil de un vuelo (única capacidad nueva)
-- ---------------------------------------------------------------------------
create function public.perfil_vuelo_de(p_vuelo_id text)
returns jsonb
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
declare
    -- Catálogo de lectura de esta auditoría retrospectiva (§8): `pasajero` no
    -- la lee.
    c_roles_lectura constant text[] := array['operador', 'presentador'];
    -- Formato de `vuelo_id` (§4.2); una entrada fuera de formato no busca nada.
    c_patron_vuelo constant text := '^VUE-[0-9]{4}$';
    v_claims jsonb := '{}'::jsonb;
    v_rol    text;
    v_fila   interno.perfil_vuelo%rowtype;
begin
    -- Claims de la transacción, sin depender del esquema `seguridad` de 002:
    -- esta unidad se aplica sola sobre 001. Un valor que no es JSON falla
    -- cerrado como «sin identidad», no como error del motor.
    begin
        v_claims := coalesce(
            nullif(current_setting('request.jwt.claims', true), ''), '{}'
        )::jsonb;
    exception
        when others then
            return null;
    end;

    -- Solo `app_metadata` (§8); `user_metadata` nunca se consulta.
    v_rol := v_claims -> 'app_metadata' ->> 'rol';
    if v_rol is null or not (v_rol = any (c_roles_lectura)) then
        return null;
    end if;

    if p_vuelo_id is null or p_vuelo_id !~ c_patron_vuelo then
        return null;
    end if;

    select *
      into v_fila
      from interno.perfil_vuelo p
     where p.vuelo_id = p_vuelo_id;

    if not found then
        -- Mismo `NULL` para «no existe» y «existe pero no tiene perfil»: la
        -- ruta responde un único 404 y no revela existencia.
        return null;
    end if;

    -- Solo las columnas del contrato, con `calculado_en` en ISO-8601 UTC con
    -- `Z` y precisión de segundos (§4.2). Nada de otros vuelos ni del lote.
    return jsonb_build_object(
        'vuelo_id', v_fila.vuelo_id,
        'perfil', v_fila.perfil,
        'etiqueta', v_fila.etiqueta,
        'silueta', v_fila.silueta,
        'version_modelo', v_fila.version_modelo,
        'lote', v_fila.lote,
        'calculado_en', to_char(
            v_fila.calculado_en at time zone 'UTC',
            'YYYY-MM-DD"T"HH24:MI:SS"Z"'
        )
    );
end;
$$;

comment on function public.perfil_vuelo_de(text) is
    'Única lectura de interno.perfil_vuelo: el perfil retrospectivo de un vuelo, solo para operador y presentador; NULL sin claims, para pasajero, con un vuelo inexistente o sin perfil. No es un puntaje de riesgo.';

revoke all on function public.perfil_vuelo_de(text) from public;
revoke all on function public.perfil_vuelo_de(text) from api_app;

-- ---------------------------------------------------------------------------
-- 5. ACL explícita: mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- El proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` privilegios sobre las tablas y funciones nuevas. Se revoca
-- solo sobre estos objetos, sin tocar los default ACL (afectarían objetos
-- ajenos), igual que 002, 005, 007, 011 y 012.
revoke all on interno.perfil_vuelo from public;
revoke all on interno.perfil_vuelo from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on interno.perfil_vuelo from %I', v_rol);
        execute format(
            'revoke all on function public.perfil_vuelo_de(text), '
            'interno.perfil_vuelo_solo_anexa() from %I', v_rol);
    end loop;
end
$$;

-- Cargador confiable (§8): escribe el lote y lo inspecciona; no corrige ni
-- borra filas ya cargadas y no ejecuta el lector del API.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on interno.perfil_vuelo from service_role';
        execute 'grant select, insert on interno.perfil_vuelo to service_role';
        execute 'revoke all on function public.perfil_vuelo_de(text) from service_role';
    end if;
end
$$;

-- API (§8): la única capacidad es ejecutar el lector acotado. `api_app` no
-- tiene ningún privilegio de tabla ni `USAGE` sobre `interno`.
grant execute on function public.perfil_vuelo_de(text) to api_app;

commit;
