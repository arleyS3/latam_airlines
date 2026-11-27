-- 001_esquema.sql · esquema local mínimo del corte (S4 · T02 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.1 (tablas, claves e integridad heredada), §2 (vocabulario
-- controlado y fechas UTC) y §8 (RLS activa, API con el rol api_app, `interno`
-- sin acceso del API).
--
-- Alcance de esta migración: las ocho tablas planificadas de la primera rebanada
-- (`vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`,
-- `caso_busqueda`, `lote_importacion`) y el esquema `interno` separado.
-- Las políticas de RLS por rol llegan en `002_rls.sql` (T03); aquí solo se
-- activa RLS, de modo que sin políticas toda lectura o escritura de `api_app`
-- falla cerrada.
--
-- Se aplica una sola vez por base, en una única transacción: si algo falla,
-- no queda esquema a medio crear.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql

begin;

-- ---------------------------------------------------------------------------
-- Esquema interno: etiquetas del simulador, fuera del alcance del API (§7.1).
-- ---------------------------------------------------------------------------
create schema if not exists interno;

comment on schema interno is
    'Datos internos del simulador (etiquetas y artefactos). Sin acceso del API: api_app no tiene USAGE.';

-- Rol del proceso web (§8). Sin LOGIN ni contraseña: los privilegios y las
-- políticas se otorgan aquí y en 002_rls.sql; nunca se usa service_role en el API.
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'api_app') then
        execute 'create role api_app nologin';
    end if;
end
$$;

-- ---------------------------------------------------------------------------
-- vuelo (datasets/base/vuelos.csv)
-- ---------------------------------------------------------------------------
create table public.vuelo (
    vuelo_id               text          not null,
    fecha_operacion        date          not null,
    origen                 text          not null,
    destino                text          not null,
    salida_programada_utc  timestamptz   not null,
    salida_real_utc        timestamptz   not null,
    llegada_programada_utc timestamptz   not null,
    llegada_real_utc       timestamptz   not null,
    retraso_salida_min     integer       not null,
    retraso_llegada_min    integer       not null,
    cantidad_equipajes     integer       not null,
    constraint vuelo_pk primary key (vuelo_id),
    constraint vuelo_id_formato check (vuelo_id ~ '^VUE-[0-9]{4}$'),
    constraint vuelo_origen_catalogo check (origen in ('SCL', 'LIM')),
    constraint vuelo_destino_catalogo check (destino in ('SCL', 'LIM')),
    constraint vuelo_ruta_distinta check (origen <> destino),
    constraint vuelo_cantidad_no_negativa check (cantidad_equipajes >= 0),
    constraint vuelo_ventana_programada check (salida_programada_utc <= llegada_programada_utc)
);

comment on table public.vuelo is
    'Vuelos del escenario SCL–LIM (200 filas), espejo de vuelos.csv.';

-- ---------------------------------------------------------------------------
-- equipaje (datasets/base/equipajes.csv)
-- ---------------------------------------------------------------------------
create table public.equipaje (
    equipaje_id              text           not null,
    vuelo_id                 text           not null,
    pasajero_id              uuid,
    fecha_checkin_utc        timestamptz    not null,
    anticipacion_checkin_min integer        not null,
    peso_kg                  numeric(6, 2)  not null,
    tipo_equipaje            text           not null,
    constraint equipaje_pk primary key (equipaje_id),
    constraint equipaje_id_formato check (equipaje_id ~ '^BAG-[0-9]{6}$'),
    constraint equipaje_vuelo_fk foreign key (vuelo_id)
        references public.vuelo (vuelo_id),
    constraint equipaje_peso_positivo check (peso_kg > 0),
    constraint equipaje_anticipacion_no_negativa check (anticipacion_checkin_min >= 0),
    -- Destino de las claves foráneas compuestas que atan vuelo y equipaje.
    constraint equipaje_id_vuelo_unico unique (equipaje_id, vuelo_id)
);

comment on table public.equipaje is
    'Equipajes del escenario (10 000 filas). pasajero_id (uuid, nullable) llega con Supabase Auth en T11.';
comment on column public.equipaje.pasajero_id is
    'Titular del equipaje (sub del JWT). Nulo en el piloto: el alcance del pasajero se fija en la API.';

-- ---------------------------------------------------------------------------
-- nodo (datasets/busqueda/nodos.csv)
-- ---------------------------------------------------------------------------
create table public.nodo (
    nodo_id     text          not null,
    aeropuerto  text          not null,
    nombre_zona text          not null,
    x_m         numeric(8, 2) not null,
    y_m         numeric(8, 2) not null,
    constraint nodo_pk primary key (nodo_id),
    constraint nodo_aeropuerto_catalogo check (aeropuerto in ('SCL', 'LIM')),
    -- Destino de las claves foráneas compuestas (nodo_id, aeropuerto).
    constraint nodo_id_aeropuerto_unico unique (nodo_id, aeropuerto)
);

comment on table public.nodo is
    'Nodos del grafo de rampa (14 filas). aeropuerto fija el alcance de cada nodo.';

-- El aeropuerto de un nodo es inmutable: si pudiera cambiar, una conexión ya
-- validada quedaría cruzando aeropuertos (nodo_origen y nodo_destino con
-- aeropuertos distintos) sin que el trigger de `conexion` se entere. Hacerlo
-- inmutable cierra el invariante sin carreras entre una actualización de `nodo`
-- y una inserción de `conexion`: el CSV no edita el aeropuerto de un nodo y el
-- importador solo inserta con ON CONFLICT DO NOTHING, así que no hay impacto.
create function public.proteger_aeropuerto_nodo()
returns trigger
language plpgsql
as $$
begin
    if new.aeropuerto is distinct from old.aeropuerto then
        raise exception 'el aeropuerto del nodo % es inmutable: % -> %',
            old.nodo_id, old.aeropuerto, new.aeropuerto
            using errcode = 'check_violation';
    end if;

    return new;
end;
$$;

revoke all on function public.proteger_aeropuerto_nodo() from public;

create trigger nodo_aeropuerto_inmutable
    before update of aeropuerto on public.nodo
    for each row execute function public.proteger_aeropuerto_nodo();

-- ---------------------------------------------------------------------------
-- conexion (datasets/busqueda/conexiones.csv)
-- ---------------------------------------------------------------------------
create table public.conexion (
    conexion_id  text          not null,
    nodo_origen  text          not null,
    nodo_destino text          not null,
    distancia_m  numeric(8, 2) not null,
    tiempo_min   numeric(8, 3) not null,
    disponible   boolean       not null default true,
    constraint conexion_pk primary key (conexion_id),
    constraint conexion_origen_fk foreign key (nodo_origen)
        references public.nodo (nodo_id),
    constraint conexion_destino_fk foreign key (nodo_destino)
        references public.nodo (nodo_id),
    constraint conexion_par_unico unique (nodo_origen, nodo_destino),
    constraint conexion_no_autolazo check (nodo_origen <> nodo_destino),
    constraint conexion_tiempo_positivo check (tiempo_min > 0),
    constraint conexion_distancia_no_negativa check (distancia_m >= 0)
);

comment on table public.conexion is
    'Arcos dirigidos del grafo (32 activos). Único por (nodo_origen, nodo_destino); tiempo_min > 0.';

-- Ambos extremos de una conexión deben estar en el mismo aeropuerto (§7.1). No
-- se puede expresar como CHECK (necesita leer `nodo`) ni como FK compuesta sin
-- duplicar el aeropuerto en la tabla, así que se garantiza con un trigger que
-- rechaza la fila con SQLSTATE 23514, igual que un CHECK.
create function public.validar_conexion_mismo_aeropuerto()
returns trigger
language plpgsql
as $$
declare
    v_origen  text;
    v_destino text;
begin
    select aeropuerto into v_origen from public.nodo where nodo_id = new.nodo_origen;
    select aeropuerto into v_destino from public.nodo where nodo_id = new.nodo_destino;

    if v_origen is distinct from v_destino then
        raise exception 'conexion entre aeropuertos distintos: % (%) y % (%)',
            new.nodo_origen, v_origen, new.nodo_destino, v_destino
            using errcode = 'check_violation';
    end if;

    return new;
end;
$$;

revoke all on function public.validar_conexion_mismo_aeropuerto() from public;

create trigger conexion_mismo_aeropuerto
    before insert or update of nodo_origen, nodo_destino on public.conexion
    for each row execute function public.validar_conexion_mismo_aeropuerto();

-- ---------------------------------------------------------------------------
-- evento_escaneo (datasets/base/eventos_escaneo.csv)
-- ---------------------------------------------------------------------------
create table public.evento_escaneo (
    evento_id         text        not null,
    equipaje_id       text        not null,
    vuelo_id          text        not null,
    nodo_id           text        not null,
    aeropuerto        text        not null,
    tipo_evento       text        not null,
    fecha_hora_utc    timestamptz not null,
    tecnologia        text        not null,
    resultado_lectura text        not null,
    constraint evento_pk primary key (evento_id),
    constraint evento_id_formato check (evento_id ~ '^EVT-[0-9]{7}$'),
    constraint evento_tipo_catalogo check (tipo_evento in (
        'CHECKIN',
        'CLASIFICACION_ORIGEN',
        'CARGA_CONFIRMADA',
        'DESCARGA_CONFIRMADA',
        'CLASIFICACION_DESTINO',
        'INGRESO_FAJA'
    )),
    constraint evento_tecnologia_catalogo check (tecnologia in ('QR', 'BLE')),
    -- §2: en el escenario actual la única lectura observada es CONFIRMADO.
    constraint evento_resultado_catalogo check (resultado_lectura in ('CONFIRMADO')),
    -- §7.1: el vuelo del evento coincide con el del equipaje.
    constraint evento_equipaje_vuelo_fk foreign key (equipaje_id, vuelo_id)
        references public.equipaje (equipaje_id, vuelo_id),
    -- §7.1: el aeropuerto del nodo coincide con el del evento.
    constraint evento_nodo_aeropuerto_fk foreign key (nodo_id, aeropuerto)
        references public.nodo (nodo_id, aeropuerto)
);

comment on table public.evento_escaneo is
    'Lecturas observadas (58 545 confirmadas). Ausencia de escaneo no afirma pérdida (§2).';

-- ---------------------------------------------------------------------------
-- incidencia (datasets/base/incidencias.csv)
-- ---------------------------------------------------------------------------
create table public.incidencia (
    incidencia_id          text        not null,
    equipaje_id            text        not null,
    vuelo_id               text        not null,
    fecha_reporte_utc      timestamptz not null,
    tipo_incidencia        text        not null,
    ultimo_nodo_confirmado text        not null,
    estado_incidencia      text        not null,
    fecha_resolucion_utc   timestamptz,
    constraint incidencia_pk primary key (incidencia_id),
    constraint incidencia_id_formato check (incidencia_id ~ '^INC-[0-9]{5}$'),
    constraint incidencia_tipo_catalogo check (tipo_incidencia in ('NO_ENTREGADO_EN_PLAZO')),
    constraint incidencia_estado_catalogo check (estado_incidencia in ('EN_INVESTIGACION', 'RESUELTA')),
    constraint incidencia_equipaje_vuelo_fk foreign key (equipaje_id, vuelo_id)
        references public.equipaje (equipaje_id, vuelo_id),
    constraint incidencia_ultimo_nodo_fk foreign key (ultimo_nodo_confirmado)
        references public.nodo (nodo_id),
    -- Una incidencia RESUELTA informa su fecha de resolución y viceversa.
    constraint incidencia_resolucion_coherente check (
        (estado_incidencia = 'RESUELTA') = (fecha_resolucion_utc is not null)
    ),
    constraint incidencia_resolucion_posterior check (
        fecha_resolucion_utc is null or fecha_resolucion_utc >= fecha_reporte_utc
    )
);

comment on table public.incidencia is
    'Incidencias de entrega (318 filas: 110 en investigación, 208 resueltas).';

-- ---------------------------------------------------------------------------
-- caso_busqueda (datasets/busqueda/casos_busqueda.csv) — corte de la rebanada
-- ---------------------------------------------------------------------------
create table public.caso_busqueda (
    caso_id                text        not null,
    equipaje_id            text        not null,
    vuelo_id               text        not null,
    fecha_alerta_utc       timestamptz not null,
    aeropuerto             text        not null,
    tipo_alerta            text        not null,
    ultimo_nodo_confirmado text        not null,
    nodo_objetivo          text        not null,
    estado_caso            text        not null,
    constraint caso_busqueda_pk primary key (caso_id),
    constraint caso_busqueda_aeropuerto_catalogo check (aeropuerto in ('SCL', 'LIM')),
    constraint caso_busqueda_tipo_alerta_catalogo check (tipo_alerta in (
        'CARGA_SIN_ESCANEO',
        'ENTREGA_NO_CONFIRMADA'
    )),
    constraint caso_equipaje_vuelo_fk foreign key (equipaje_id, vuelo_id)
        references public.equipaje (equipaje_id, vuelo_id),
    -- Ambos nodos pertenecen al aeropuerto del caso.
    constraint caso_ultimo_nodo_fk foreign key (ultimo_nodo_confirmado, aeropuerto)
        references public.nodo (nodo_id, aeropuerto),
    constraint caso_nodo_objetivo_fk foreign key (nodo_objetivo, aeropuerto)
        references public.nodo (nodo_id, aeropuerto)
);

comment on table public.caso_busqueda is
    'Casos de búsqueda del corte (30 filas). nodo_objetivo es destino de verificación, no ubicación (§2).';

-- ---------------------------------------------------------------------------
-- lote_importacion (control del importador idempotente, §7.2)
-- ---------------------------------------------------------------------------
create table public.lote_importacion (
    lote_id      bigint      generated always as identity,
    hash_sha256  text        not null,
    archivo      text        not null,
    filas        integer     not null,
    ejecutado_en timestamptz not null default now(),
    constraint lote_importacion_pk primary key (lote_id),
    constraint lote_importacion_hash_unico unique (hash_sha256),
    constraint lote_importacion_hash_formato check (hash_sha256 ~ '^[0-9a-f]{64}$'),
    constraint lote_importacion_filas_no_negativas check (filas >= 0)
);

comment on table public.lote_importacion is
    'Archivos ya importados por hash canónico (UTF-8 sin BOM, LF). Repetir hash no escribe.';

-- ---------------------------------------------------------------------------
-- interno (fuera del API)
-- ---------------------------------------------------------------------------
create table interno.verdad_simulacion (
    equipaje_id text        primary key,
    verdad      jsonb       not null,
    generado_en timestamptz not null default now()
);

comment on table interno.verdad_simulacion is
    'Etiquetas del generador por equipaje. Nunca se leen desde el API ni se usan como predictor (§2).';

-- ---------------------------------------------------------------------------
-- Índices de carga (§7.1 y §5)
-- ---------------------------------------------------------------------------
create index equipaje_vuelo_idx
    on public.equipaje (vuelo_id);

create index nodo_aeropuerto_idx
    on public.nodo (aeropuerto);

-- Grafo A*: arcos salientes activos por nodo de origen.
create index conexion_origen_activa_idx
    on public.conexion (nodo_origen)
    where disponible;

-- Estado de equipaje al corte: último escaneo confirmado por equipaje.
create index evento_escaneo_equipaje_fecha_idx
    on public.evento_escaneo (equipaje_id, fecha_hora_utc);

create index incidencia_equipaje_idx
    on public.incidencia (equipaje_id);

-- Listado de rampa: casos por aeropuerto, más recientes primero.
create index caso_busqueda_aeropuerto_fecha_idx
    on public.caso_busqueda (aeropuerto, fecha_alerta_utc desc);

-- ---------------------------------------------------------------------------
-- RLS en todas las tablas de public (§8). Sin políticas todavía: fallo cerrado.
-- ---------------------------------------------------------------------------
alter table public.vuelo             enable row level security;
alter table public.equipaje          enable row level security;
alter table public.nodo              enable row level security;
alter table public.conexion          enable row level security;
alter table public.evento_escaneo    enable row level security;
alter table public.incidencia        enable row level security;
alter table public.caso_busqueda     enable row level security;
alter table public.lote_importacion  enable row level security;

-- El API usa api_app (nunca service_role): se le dan privilegios de tabla y RLS
-- decide fila por fila. Sin políticas en 002_rls.sql, RLS no devuelve filas ni
-- acepta escrituras. service_role (importador y migraciones) queda fuera de aquí.
grant usage on schema public to api_app;
grant select, insert, update, delete on all tables in schema public to api_app;

-- `interno` queda separado y sin acceso del API.
revoke all on schema interno from public;
revoke all on schema interno from api_app;
revoke all on all tables in schema interno from public;
revoke all on all tables in schema interno from api_app;

commit;
