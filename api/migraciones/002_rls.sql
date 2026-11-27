-- 002_rls.sql · RLS por rol, corte de transacción, mínimo privilegio y
-- confidencialidad de fila y columna (S5 · T03 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §8 (RLS activa en todas las tablas de public, API con el rol
-- `api_app` y sin `service_role`, `set_config('request.jwt.claims', …, true)`
-- por transacción, claims de autorización solo desde `app_metadata`, matriz de
-- permisos) y §2 (un equipaje por consulta de pasajero, solo `CONFIRMADO`,
-- `presentador` sin datos personales).
--
-- Decisión del humano sobre el alcance de S5:
--   · `operador` ve un equipaje si tiene escaneo o caso **en su aeropuerto** con
--     fecha <= corte; ve solo incidencias cuyo `ultimo_nodo_confirmado` sea de
--     su aeropuerto y cuyo reporte exista al corte. Las alertas siguen locales.
--   · `pasajero` ve solo los vuelos de su propio equipaje, además de su
--     equipaje, escaneos e incidencia al corte.
--
-- CORTE Y ROUTER (nota de uso para las unidades de API):
--   El router abre **una transacción por petición** y, antes de consultar, fija
--   en ella la identidad y el corte:
--
--       select set_config('request.jwt.claims', <claims json>, true);
--       select set_config('request.corte_utc', <ISO-8601 con Z>, true);
--
--   `request.corte_utc` es el corte efectivo de la petición: `min(corte, now())`
--   ya lo aplica `seguridad.corte_utc()`, así que un corte futuro nunca amplía
--   el alcance de una política. Sin el ajuste se usa `now()` (inicio de la
--   transacción), nunca una fecha futura. Un valor mal formado falla cerrado
--   (22P02) en lugar de ignorarse. El API debe aplicar además su propio corte en
--   el payload (`historial` y `ultimo_escaneo` <= corte): RLS es defensa en
--   profundidad, no el único filtro.
--
-- Qué hace esta migración, en orden:
--
--   1. Sustituye los privilegios amplios que 001_esquema.sql concedió a
--      `api_app` por el mínimo: solo lectura y solo en las columnas que el API
--      publica. `incidencia` y `lote_importacion` dejan de ser legibles y
--      ninguna tabla acepta escrituras del proceso web: las mutaciones irán por
--      funciones `security definer` (§7.4), no por SQL del API.
--   2. Crea el esquema `seguridad` con los accesores de la sesión (claims y
--      corte). Leen solo `app_metadata`; `user_metadata` nunca se consulta.
--   3. Define una política RLS de SELECT por rol para cada tabla de `public`
--      que el API lee (matriz de §8) con el corte aplicado. `lote_importacion`
--      queda sin política: solo el importador y las migraciones la usan.
--   4. Publica `public.incidencia_visible` como única vía de lectura del
--      detalle de incidencia: cero filas para `presentador`, reporte <= corte y
--      último nodo local para `operador`, equipaje propio para `pasajero`.
--   5. Retira los privilegios por defecto de `anon`, `authenticated` y `PUBLIC`
--      sobre **los objetos explícitos del piloto** (tablas, vista, secuencia del
--      importador, funciones y esquemas propios), conservando `service_role`
--      para el importador. Los default ACL del proyecto no se tocan: afectarían
--      objetos ajenos. Cada migración futura del piloto debe repetir el revoke
--      explícito de sus tablas, vistas, secuencias y funciones nuevas.
--      `interno` queda además cerrado con RLS.
--   6. `public.incidencia_visible` no expone la fecha de resolución y deriva
--      `estado_incidencia` al corte (regla T09): `EN_INVESTIGACION` mientras la
--      resolución sea posterior al corte y `RESUELTA` desde ese instante,
--      borde inclusivo. Una incidencia resuelta no se adelanta.
--
-- Sin recursión de políticas: ninguna política consulta otra tabla con RLS
-- como el llamador. Todo acceso cruzado pasa por funciones `security definer`
-- (que no reevalúan políticas porque las tablas no usan FORCE ROW LEVEL
-- SECURITY) o por la vista definer `incidencia_visible`.
--
-- Se aplica una sola vez por base, después de 001_esquema.sql, en una única
-- transacción: si algo falla, no queda un estado de permisos intermedio.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Mínimo privilegio: sin escrituras y sin tablas que el API no publica.
--    Solo objetos del piloto: los privilegios del resto del proyecto en
--    `public` no se tocan.
-- ---------------------------------------------------------------------------
revoke all on public.vuelo, public.equipaje, public.nodo, public.conexion,
               public.evento_escaneo, public.incidencia, public.caso_busqueda,
               public.lote_importacion
    from api_app;
revoke all on sequence public.lote_importacion_lote_id_seq from api_app;

-- ---------------------------------------------------------------------------
-- 2. Esquema seguridad: identidad y corte de la transacción
-- ---------------------------------------------------------------------------
create schema if not exists seguridad;

comment on schema seguridad is
    'Accesores de la sesión RLS (claims y corte). Leen app_metadata y request.corte_utc; no son accesibles al público.';

revoke all on schema seguridad from public;

create function seguridad.claims()
returns jsonb
language sql
stable
set search_path = pg_catalog
as $$
    -- Mismo GUC que fija el API con set_config(..., true) por transacción (§8).
    -- Sin claims, o con la cadena vacía, la sesión no tiene identidad.
    select coalesce(nullif(current_setting('request.jwt.claims', true), ''), '{}')::jsonb
$$;

comment on function seguridad.claims() is
    'Claims de la transacción (request.jwt.claims). Equivale a auth.jwt() de Supabase.';

create function seguridad.uid()
returns uuid
language sql
stable
set search_path = pg_catalog
as $$
    select nullif(seguridad.claims() ->> 'sub', '')::uuid
$$;

comment on function seguridad.uid() is
    'Titular de la sesión (claim sub). Equivale a auth.uid() de Supabase.';

create function seguridad.rol()
returns text
language sql
stable
set search_path = pg_catalog
as $$
    -- Solo el catálogo de §2: cualquier otro valor deja la sesión sin rol y
    -- todas las políticas fallan cerradas.
    select case
        when seguridad.claims() -> 'app_metadata' ->> 'rol'
             in ('pasajero', 'operador', 'presentador')
        then seguridad.claims() -> 'app_metadata' ->> 'rol'
    end
$$;

comment on function seguridad.rol() is
    'Rol de autorización desde app_metadata.rol (nunca user_metadata). Fuera del catálogo devuelve NULL.';

create function seguridad.aeropuerto()
returns text
language sql
stable
set search_path = pg_catalog
as $$
    select case
        when seguridad.claims() -> 'app_metadata' ->> 'aeropuerto' in ('SCL', 'LIM')
        then seguridad.claims() -> 'app_metadata' ->> 'aeropuerto'
    end
$$;

comment on function seguridad.aeropuerto() is
    'Alcance territorial desde app_metadata.aeropuerto (SCL o LIM). Fuera del catálogo devuelve NULL.';

create function seguridad.corte_utc()
returns timestamptz
language sql
stable
set search_path = pg_catalog
as $$
    -- Corte efectivo de la transacción. El router lo fija con
    -- set_config('request.corte_utc', …, true) en la misma transacción de la
    -- consulta. Sin valor se usa now() y un valor posterior al reloj de la base
    -- se recorta: una actividad futura no puede ampliar el alcance de una
    -- política.
    select least(
        coalesce(
            nullif(current_setting('request.corte_utc', true), '')::timestamptz,
            now()
        ),
        now()
    )
$$;

comment on function seguridad.corte_utc() is
    'Corte de la transacción para las políticas. Por defecto now(); nunca devuelve un instante futuro.';

create function seguridad.equipaje_visible(p_equipaje_id text)
returns boolean
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- SECURITY DEFINER porque el alcance del pasajero depende de
    -- equipaje.pasajero_id (columna PII que api_app no puede leer) y porque el
    -- alcance del operador necesita mirar evento_escaneo y caso_busqueda, que
    -- tienen sus propias políticas: evaluarlas aquí recursaría. La función solo
    -- responde sí/no sobre el equipaje consultado.
    select exists (
        select 1
          from public.equipaje e
         where e.equipaje_id = p_equipaje_id
           and e.fecha_checkin_utc <= seguridad.corte_utc()
           and case seguridad.rol()
                   when 'pasajero' then e.pasajero_id = seguridad.uid()
                   when 'operador' then
                       exists (
                           select 1
                             from public.evento_escaneo ev
                            where ev.equipaje_id = e.equipaje_id
                              and ev.aeropuerto = seguridad.aeropuerto()
                              and ev.fecha_hora_utc <= seguridad.corte_utc()
                       )
                       or exists (
                           select 1
                             from public.caso_busqueda c
                            where c.equipaje_id = e.equipaje_id
                              and c.aeropuerto = seguridad.aeropuerto()
                              and c.fecha_alerta_utc <= seguridad.corte_utc()
                       )
                   when 'presentador' then true
                   else false
               end
    )
$$;

comment on function seguridad.equipaje_visible(text) is
    'Alcance de fila del equipaje al corte: pasajero el propio; operador el que tiene escaneo o caso en su aeropuerto; presentador todos.';

create function seguridad.vuelo_visible(p_vuelo_id text)
returns boolean
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- El pasajero solo ve los vuelos de su propio equipaje (PII: pasajero_id).
    select case seguridad.rol()
        when 'pasajero' then exists (
            select 1
              from public.equipaje e
             where e.vuelo_id = p_vuelo_id
               and e.pasajero_id = seguridad.uid()
               and e.fecha_checkin_utc <= seguridad.corte_utc()
        )
        when 'operador' then true
        when 'presentador' then true
        else false
    end
$$;

comment on function seguridad.vuelo_visible(text) is
    'Alcance de fila del vuelo: pasajero solo el de su equipaje; operador y presentador lo ven completo.';

create function seguridad.nodo_local(p_nodo_id text)
returns boolean
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- Un nodo es local para el operador si pertenece a su aeropuerto.
    select exists (
        select 1
          from public.nodo n
         where n.nodo_id = p_nodo_id
           and n.aeropuerto = seguridad.aeropuerto()
    )
$$;

comment on function seguridad.nodo_local(text) is
    'Alcance local de un nodo para el operador (aeropuerto del claim).';

create function seguridad.conexion_visible(p_nodo_origen text)
returns boolean
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- El arco pertenece al aeropuerto de su nodo de origen: un operador solo
    -- ve el grafo de su aeropuerto y el presentador lo ve completo.
    select exists (
        select 1
          from public.nodo n
         where n.nodo_id = p_nodo_origen
           and n.aeropuerto = seguridad.aeropuerto()
    )
$$;

comment on function seguridad.conexion_visible(text) is
    'Alcance de fila de una conexión por el aeropuerto de su nodo de origen.';

revoke all on function seguridad.claims(), seguridad.uid(), seguridad.rol(),
                      seguridad.aeropuerto(), seguridad.corte_utc(),
                      seguridad.equipaje_visible(text), seguridad.vuelo_visible(text),
                      seguridad.nodo_local(text), seguridad.conexion_visible(text)
    from public;
grant usage on schema seguridad to api_app;
grant execute on function seguridad.claims(), seguridad.uid(), seguridad.rol(),
                          seguridad.aeropuerto(), seguridad.corte_utc(),
                          seguridad.equipaje_visible(text), seguridad.vuelo_visible(text),
                          seguridad.nodo_local(text), seguridad.conexion_visible(text)
    to api_app;

-- ---------------------------------------------------------------------------
-- 3. Políticas de lectura por rol con el corte de la transacción (§8)
-- ---------------------------------------------------------------------------
-- Toda tabla de `public` conserva RLS activa (001) y sin política de INSERT,
-- UPDATE o DELETE: el proceso web no escribe ninguna tabla.

create policy vuelo_lectura_por_rol on public.vuelo
    for select to api_app
    using (seguridad.vuelo_visible(vuelo_id));

create policy equipaje_lectura_por_rol on public.equipaje
    for select to api_app
    using (seguridad.equipaje_visible(equipaje_id));

create policy nodo_lectura_por_rol on public.nodo
    for select to api_app
    using (
        seguridad.rol() = 'presentador'
        or (
            seguridad.rol() = 'operador'
            and aeropuerto = seguridad.aeropuerto()
        )
    );

create policy conexion_lectura_por_rol on public.conexion
    for select to api_app
    using (
        seguridad.rol() = 'presentador'
        or (
            seguridad.rol() = 'operador'
            and seguridad.conexion_visible(nodo_origen)
        )
    );

create policy evento_lectura_por_rol on public.evento_escaneo
    for select to api_app
    using (
        fecha_hora_utc <= seguridad.corte_utc()
        and seguridad.equipaje_visible(equipaje_id)
    );

create policy incidencia_lectura_por_rol on public.incidencia
    for select to api_app
    using (
        fecha_reporte_utc <= seguridad.corte_utc()
        and (
            (
                seguridad.rol() = 'pasajero'
                and seguridad.equipaje_visible(equipaje_id)
            )
            or (
                seguridad.rol() = 'operador'
                and seguridad.nodo_local(ultimo_nodo_confirmado)
            )
        )
    );

create policy caso_busqueda_lectura_por_rol on public.caso_busqueda
    for select to api_app
    using (
        fecha_alerta_utc <= seguridad.corte_utc()
        and (
            seguridad.rol() = 'presentador'
            or (
                seguridad.rol() = 'operador'
                and aeropuerto = seguridad.aeropuerto()
            )
        )
    );

-- `lote_importacion` no recibe política: sin privilegios y sin política, el
-- proceso web no puede leerla ni escribirla (fallo cerrado).

-- ---------------------------------------------------------------------------
-- 4. Única vía de lectura del detalle de incidencia (confidencialidad de fila
--    y de columna: presentador no lo recibe)
-- ---------------------------------------------------------------------------
create view public.incidencia_visible
with (security_barrier = true) as
select i.incidencia_id,
       i.equipaje_id,
       i.vuelo_id,
       i.fecha_reporte_utc,
       i.tipo_incidencia,
       i.ultimo_nodo_confirmado,
       -- Regla T09 aplicada al corte: el estado se deriva y nunca se adelanta.
       -- Sin resolución, o con resolución posterior al corte, la incidencia
       -- sigue en investigación; desde el instante de resolución (inclusive)
       -- se informa RESUELTA. La fecha de resolución no se publica.
       case
           when i.fecha_resolucion_utc is not null
                and i.fecha_resolucion_utc <= seguridad.corte_utc()
           then 'RESUELTA'
           else 'EN_INVESTIGACION'
       end as estado_incidencia
  from public.incidencia i
 where i.fecha_reporte_utc <= seguridad.corte_utc()
   and (
        (
            seguridad.rol() = 'pasajero'
            and seguridad.equipaje_visible(i.equipaje_id)
        )
        or (
            seguridad.rol() = 'operador'
            and seguridad.nodo_local(i.ultimo_nodo_confirmado)
        )
   );

comment on view public.incidencia_visible is
    'Detalle de incidencia al corte, sin datos personales ni fecha de resolución y sin rol presentador. api_app no tiene acceso a public.incidencia.';

-- ---------------------------------------------------------------------------
-- 5. Privilegios finales de api_app: solo lectura de lo publicado
-- ---------------------------------------------------------------------------
grant select on public.vuelo to api_app;
grant select on public.nodo to api_app;
grant select on public.conexion to api_app;
grant select on public.caso_busqueda to api_app;
grant select on public.evento_escaneo to api_app;

-- PII y columnas que el contrato no publica quedan fuera del alcance del API.
grant select (
    equipaje_id,
    vuelo_id,
    fecha_checkin_utc,
    anticipacion_checkin_min,
    tipo_equipaje
) on public.equipaje to api_app;

grant select on public.incidencia_visible to api_app;

-- ---------------------------------------------------------------------------
-- 6. Privilegios por defecto de Supabase: solo objetos explícitos del piloto
-- ---------------------------------------------------------------------------
-- El proyecto concede por defecto a `anon` y `authenticated` privilegios sobre
-- las tablas de `public` (incluidas las vistas, y `TRUNCATE`, que no pasa por
-- RLS). Este servicio no usa PostgREST: solo `api_app` (API) y `service_role`
-- (importador y migraciones) necesitan acceso. Se retiran aquí **sobre los
-- objetos del piloto enumerados**, no sobre el esquema completo, y los default
-- ACL del proyecto quedan intactos: cambiar los defaults afectaría a objetos
-- ajenos. Por eso cada migración futura del piloto debe repetir este revoke
-- explícito para sus tablas, vistas, secuencias y funciones nuevas.
revoke all on public.vuelo, public.equipaje, public.nodo, public.conexion,
               public.evento_escaneo, public.incidencia, public.caso_busqueda,
               public.lote_importacion, public.incidencia_visible
    from public;
revoke all on sequence public.lote_importacion_lote_id_seq from public;
revoke all on function public.proteger_aeropuerto_nodo(),
                      public.validar_conexion_mismo_aeropuerto()
    from public;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.vuelo, public.equipaje, public.nodo, '
            'public.conexion, public.evento_escaneo, public.incidencia, '
            'public.caso_busqueda, public.lote_importacion, '
            'public.incidencia_visible from %I', v_rol);
        execute format(
            'revoke all on sequence public.lote_importacion_lote_id_seq from %I', v_rol);
        execute format(
            'revoke all on function public.proteger_aeropuerto_nodo(), '
            'public.validar_conexion_mismo_aeropuerto() from %I', v_rol);
        execute format('revoke all on schema seguridad from %I', v_rol);
        execute format(
            'revoke all on function seguridad.claims(), seguridad.uid(), '
            'seguridad.rol(), seguridad.aeropuerto(), seguridad.corte_utc(), '
            'seguridad.equipaje_visible(text), seguridad.vuelo_visible(text), '
            'seguridad.nodo_local(text), seguridad.conexion_visible(text) from %I', v_rol);
        execute format('revoke all on schema interno from %I', v_rol);
        execute format('revoke all on interno.verdad_simulacion from %I', v_rol);
    end loop;
end
$$;

-- ---------------------------------------------------------------------------
-- 7. `interno` fuera del alcance del API, con RLS además de sin privilegios
-- ---------------------------------------------------------------------------
alter table interno.verdad_simulacion enable row level security;

revoke all on schema interno from public;
revoke all on schema interno from api_app;
revoke all on interno.verdad_simulacion from public;
revoke all on interno.verdad_simulacion from api_app;

comment on table interno.verdad_simulacion is
    'Etiquetas del generador por equipaje. Sin acceso de api_app ni por privilegios ni por RLS (§2).';

commit;
