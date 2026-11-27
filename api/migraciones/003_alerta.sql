-- 003_alerta.sql · alertas de rampa: tabla, integridad y lectura por rol
-- (S7 · T07 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.1 (tabla `alerta`, PK `alerta_id` y único `caso_id`,
-- origen `datasets/agentes/alertas.csv`), §7.3 (30 alertas: 20 `SCL` y 10
-- `LIM`), §2 (vocabulario controlado y fechas UTC) y §8 (RLS en todas las
-- tablas de `public`, rol `api_app`, mínimo privilegio, `pasajero` sin acceso
-- a `rampa/alertas`). §5.3 fija el orden estable del listado.
--
-- Alcance de esta migración: la tabla `alerta`, sus invariantes y su
-- autorización, más la clave única `caso_busqueda_clave_alerta_unico` que la FK
-- compuesta necesita. Esa clave **añade una restricción de unicidad a
-- `caso_busqueda`** (no crea ni modifica filas y no restringe casos legítimos,
-- porque incluye `caso_id`, que ya es PK). No se toca el importador (T04), ni
-- las rutas (T07), ni el cron: el avance de simulación llegará en una migración
-- posterior.
--
-- Origen de datos: `datasets/agentes/alertas.csv` repite los campos del caso
-- (equipaje, vuelo, fecha, aeropuerto, tipo y nodos) junto a los propios de la
-- alerta (prioridad, estado, origen). Se conservan los identificadores en
-- español y **todas** las columnas del CSV, en su orden, porque el contrato de
-- §5.3 publica esos nombres.
--
-- Coherencia con el caso, en una sola pieza declarativa:
--
--   1. `caso_busqueda` recibe la clave entrante explícita
--      `(caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
--       tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo)`. Incluye
--      `caso_id`, que ya es PK, así que no restringe casos legítimos: dos
--      casos distintos pueden compartir los siete campos copiados.
--   2. `alerta` referencia esa misma clave compuesta. Los siete campos
--      copiados deben ser, en todo momento, los del caso enlazado; no hace
--      falta repetir aquí las FK de equipaje y nodo porque `caso_busqueda` ya
--      garantiza equipaje→vuelo, los nodos de su aeropuerto y los extremos de
--      las conexiones (§7.1): una sola fuente de verdad.
--   3. La FK es `NO ACTION` (por defecto) en `UPDATE` y `DELETE`: mientras una
--      alerta referencie el caso, actualizar un campo copiado o borrar el caso
--      se **rechaza** (SQLSTATE 23503). Se elige rechazar, no propagar: un
--      `ON UPDATE CASCADE` movería el aeropuerto o la fecha de una alerta ya
--      emitida a espaldas del panel, y §5.4 usa `fecha_alerta_utc` como corte
--      del detalle.
--   4. Preferir la FK a un trigger evita la ventana TOCTOU entre validar y
--      escribir: la comprobación referencial toma un bloqueo de fila sobre el
--      caso (`FOR KEY SHARE` al insertar la alerta, bloqueo de la clave al
--      actualizarla), así que una actualización del caso y un INSERT de alerta
--      concurrentes se serializan y uno de los dos falla, en cualquier orden.
--      Un trigger que consultara el caso antes de insertar no tendría esa
--      garantía frente a una transacción simultánea.
--
-- Se aplica una sola vez por base, después de 002_rls.sql, en una única
-- transacción: si algo falla, no queda la tabla a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql

begin;

-- ---------------------------------------------------------------------------
-- Clave entrante del caso: los campos que la alerta copia del CSV
-- ---------------------------------------------------------------------------
-- `caso_id` ya es único por PK, así que esta clave no añade unicidad de
-- negocio: existe para que la alerta pueda declarar una FK compuesta contra los
-- campos copiados y una actualización incompatible del caso sea imposible.
alter table public.caso_busqueda
    add constraint caso_busqueda_clave_alerta_unico unique (
        caso_id,
        equipaje_id,
        vuelo_id,
        fecha_alerta_utc,
        aeropuerto,
        tipo_alerta,
        ultimo_nodo_confirmado,
        nodo_objetivo
    );

comment on constraint caso_busqueda_clave_alerta_unico on public.caso_busqueda is
    'Clave entrante de alerta: permite la FK compuesta que impide desincronizar los campos copiados del caso.';

-- ---------------------------------------------------------------------------
-- alerta (datasets/agentes/alertas.csv)
-- ---------------------------------------------------------------------------
create table public.alerta (
    alerta_id              text        not null,
    caso_id                text        not null,
    equipaje_id            text        not null,
    vuelo_id               text        not null,
    fecha_alerta_utc       timestamptz not null,
    aeropuerto             text        not null,
    tipo_alerta            text        not null,
    ultimo_nodo_confirmado text        not null,
    nodo_objetivo          text        not null,
    prioridad              text        not null,
    estado_alerta          text        not null,
    origen_alerta          text        not null,
    constraint alerta_pk primary key (alerta_id),
    -- §7.1: una sola alerta por caso.
    constraint alerta_caso_unico unique (caso_id),
    -- Los siete campos copiados, más `caso_id`, deben existir exactamente así en
    -- `caso_busqueda`. `NO ACTION` rechaza el borrado del caso y la
    -- actualización de cualquier campo copiado mientras la alerta exista.
    constraint alerta_caso_fk foreign key (
        caso_id,
        equipaje_id,
        vuelo_id,
        fecha_alerta_utc,
        aeropuerto,
        tipo_alerta,
        ultimo_nodo_confirmado,
        nodo_objetivo
    ) references public.caso_busqueda (
        caso_id,
        equipaje_id,
        vuelo_id,
        fecha_alerta_utc,
        aeropuerto,
        tipo_alerta,
        ultimo_nodo_confirmado,
        nodo_objetivo
    ),
    constraint alerta_id_formato check (alerta_id ~ '^ALT-[0-9]{5}$'),
    constraint alerta_aeropuerto_catalogo check (aeropuerto in ('SCL', 'LIM')),
    constraint alerta_tipo_catalogo check (tipo_alerta in (
        'CARGA_SIN_ESCANEO',
        'ENTREGA_NO_CONFIRMADA'
    )),
    constraint alerta_prioridad_catalogo check (prioridad in ('ALTA', 'MEDIA')),
    -- §2: el escenario actual solo tiene alertas pendientes de revisión.
    constraint alerta_estado_catalogo check (estado_alerta in ('PENDIENTE_REVISION'))
);

comment on table public.alerta is
    'Alertas de rampa (30 filas: 20 SCL y 10 LIM). Una por caso; sus campos copiados siguen al caso por FK compuesta.';
comment on column public.alerta.caso_id is
    'Caso de origen (único). La FK compuesta ata los siete campos copiados al caso.';
comment on column public.alerta.prioridad is
    'ALTA o MEDIA. El listado de §5.3 ordena ALTA primero.';
comment on column public.alerta.origen_alerta is
    'Regla que generó la alerta. No es vocabulario controlado de §2: se conserva tal cual llega del CSV.';

-- Listado de rampa (§5.3): la política filtra por aeropuerto y el contrato
-- ordena con ALTA primero, fecha descendente y `alerta_id` ascendente. El
-- índice reproduce esa forma exacta; no se añaden otros porque
-- `alerta_caso_unico` ya cubre la única clave de acceso directo del corte.
create index alerta_rampa_listado_idx
    on public.alerta (
        aeropuerto,
        ((prioridad = 'ALTA')) desc,
        fecha_alerta_utc desc,
        alerta_id
    );

-- ---------------------------------------------------------------------------
-- RLS y lectura por rol (§8): operador en su aeropuerto, presentador global,
-- pasajero sin acceso. Sin políticas de escritura: las mutaciones van por
-- funciones `security definer` (§7.4), nunca por SQL del API.
-- ---------------------------------------------------------------------------
alter table public.alerta enable row level security;

create policy alerta_lectura_por_rol on public.alerta
    for select to api_app
    using (
        -- Mismo corte por transacción que `caso_busqueda` en 002: sin claims,
        -- o con un rol fuera del catálogo, la política falla cerrada.
        fecha_alerta_utc <= seguridad.corte_utc()
        and (
            seguridad.rol() = 'presentador'
            or (
                seguridad.rol() = 'operador'
                and aeropuerto = seguridad.aeropuerto()
            )
        )
    );

-- ---------------------------------------------------------------------------
-- ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- `alerta` no tiene privilegios amplios heredados de 001 (la tabla se crea
-- aquí), pero el proyecto Supabase concede por defecto a `anon` y
-- `authenticated` sobre las tablas nuevas de `public`. Se retiran solo sobre
-- esta tabla, sin tocar los default ACL (afectarían objetos ajenos), igual que
-- 002 y como pide su nota de mantenimiento.
revoke all on public.alerta from public;
revoke all on public.alerta from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.alerta from %I', v_rol);
    end loop;
end
$$;

-- API: solo lectura de las columnas que publica §5.3. `caso_id` (enlace
-- interno al caso) y `origen_alerta` (traza de la regla) quedan fuera del
-- contrato y, por tanto, fuera del privilegio; una ruta futura que los
-- necesite debe ampliarlos con su propia migración.
grant select (
    alerta_id,
    equipaje_id,
    vuelo_id,
    fecha_alerta_utc,
    aeropuerto,
    tipo_alerta,
    ultimo_nodo_confirmado,
    nodo_objetivo,
    prioridad,
    estado_alerta
) on public.alerta to api_app;

commit;
