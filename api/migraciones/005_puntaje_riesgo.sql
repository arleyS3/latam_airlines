-- 005_puntaje_riesgo.sql · almacenamiento local opcional del puntaje de riesgo
-- (T16 · S7-S8 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §6.1 (variante `riesgo` del Centinela: SVM RBF `C=0.1`,
-- umbral fijado por F2 en validación, margen —no probabilidad—, disponibilidad
-- al corte y «fuera de la partición de prueba» degrada a `disponible: false`),
-- §7.1 (tabla `public.puntaje_riesgo`, único `(equipaje_id, vuelo_id)`;
-- `disponible_desde`; `modelo`) y §8 (RLS activa, API con `api_app` y sin
-- `service_role`, mínimo privilegio, PII y alcance por rol).
--
-- Alcance de esta migración: **solo el almacenamiento local opcional**. Crea
-- `public.puntaje_riesgo` con sus invariantes, su ACL explícita y su RLS
-- conservadora. No sirve ninguna ruta, no crea lector, no entrena ni infiere,
-- no toca `api/ml`, no carga el resultado del modelo, no agenda cron y no
-- modifica `001`–`003`. La migración `004_simulacion.sql` es de otra unidad
-- (simulador) y **no** es prerrequisito: esta tabla se apoya solo en `001`–`003`
-- comprometidas. El cron de §7.4 llega en su propia unidad.
--
-- La tabla **nace vacía**. No se cargan puntajes medidos ni se inventa
-- disponibilidad histórica: mientras no exista un lote offline con evidencia,
-- la variante `disponible: true` de §6.1 no tiene filas que ofrecer y toda
-- consulta degrada a la variante no disponible, que ya implementa la capa pura
-- `api/app/servicios/riesgo.py`. Cargar `datasets/derivados/ml_features.csv` o
-- cualquier salida del modelo es una unidad posterior, no esta.
--
-- Decisiones que sostienen la evidencia del puntaje:
--
--   1. **Par exacto.** La identidad es `(equipaje_id, vuelo_id)`, única por PK.
--      La FK es **compuesta** contra la clave `equipaje (equipaje_id, vuelo_id)`
--      que `001` ya publica (`equipaje_id_vuelo_unico`): un par que mezcle una
--      maleta con el vuelo de otra no entra (SQLSTATE 23503). Sin `ON DELETE
--      CASCADE`: borrar el equipaje de un puntaje se rechaza, porque el puntaje
--      es evidencia y no debe desaparecer en silencio.
--   2. **Margen y umbral finitos.** `NaN`, `Infinity` y `-Infinity` no son
--      evidencia de un margen SVM y se rechazan (23514). No se impone
--      `puntaje >= umbral`: `supera_umbral` informa, no decide (§6.1).
--   3. **Modelo, versión, procedencia y partición.** Cada fila declara el
--      modelo exacto de §6.1 (`SVM-RBF-C0.1`), una versión con formato, la
--      procedencia del lote (`LOTE_OFFLINE`) y la partición `prueba`: solo se
--      persisten registros de la partición reservada (held-out), que es la
--      única comparable con el umbral publicado. Un catálogo nuevo exige una
--      migración explícita, no un valor libre.
--   4. **Corte obligatorio y disponibilidad evidenciada.** `corte_utc` es
--      `NOT NULL` (el corte de las predictivas que generaron el margen) y
--      `disponible_desde >= corte_utc` (23514): un puntaje no puede estar
--      disponible antes del corte que lo evidencia. La comparación
--      `disponible_desde <= fecha_alerta_utc` y `corte_utc <= fecha_alerta_utc`
--      depende de la alerta y queda para el lector acotado (punto 6), no para
--      un `CHECK` de esta tabla.
--   5. **Disponibilidad registrada por la base, inmutable.** `disponible_desde`
--      no se acepta del escritor ni tiene `default`: un trigger `BEFORE INSERT`
--      la fija con `clock_timestamp()`, el instante real del INSERT. No se usa
--      `now()` porque en Postgres es el **inicio de la transacción**, así que
--      una transacción larga registraría una disponibilidad anterior a la
--      inserción real (retroactiva por duración de la transacción). La fila es
--      **append-only**: un trigger rechaza `UPDATE` y `DELETE` (23514) y el
--      `service_role` solo recibe `SELECT` e `INSERT`. Una corrección exige una
--      migración explícita, no una reescritura silenciosa de la evidencia.
--
--      Precisión del dato: `disponible_desde` es el instante del INSERT, una
--      **cota inferior de la publicación**, no prueba de que la fila fuera
--      visible. La fila solo es visible tras el `COMMIT`; si la transacción
--      tarda o se revierte, el instante registrado sigue siendo el del INSERT.
--      Por eso no se declara disponible el puntaje a partir de esta columna
--      sola: el lector futuro (punto 6) deberá exigir evidencia **independiente
--      de publicación** (commit/outbox con su propio instante) en o después de
--      `disponible_desde`, además de las dos comparaciones de corte.
--   6. **Sin lector todavía.** `api_app` no recibe ningún privilegio y la tabla
--      no tiene políticas: RLS queda activa y falla cerrada. Las rutas
--      `rampa/alertas*` no pueden leer puntajes sin una unidad posterior que
--      cree un lector **acotado y emparejado con la alerta**, con alcance
--      `operador` + aeropuerto propio, las dos comparaciones de corte del
--      punto 4 y evidencia **independiente de publicación** (commit/outbox) en
--      o después de `disponible_desde`. `pasajero` y `presentador` nunca
--      reciben puntaje (§8); por eso no se concede ni una lectura «sin
--      filtrar» que luego hubiera que retirar.
--
-- Ruta de escritura confiable (explícita): un lote **offline** que corre con
-- `service_role` (importador/migraciones de §8, nunca el proceso web) inserta
-- una fila por `(equipaje_id, vuelo_id)` en el momento en que el puntaje queda
-- disponible. La base pone `disponible_desde` (instante del INSERT); el lote
-- aporta `corte_utc`, margen, umbral, modelo, versión, procedencia y partición.
-- Si `service_role` no existiera en la base local, escribe el rol propietario de
-- la migración. La publicación efectiva (después del `COMMIT`) no la prueba
-- esta tabla: queda para la evidencia que aporte el lector futuro.
--
-- Se aplica una sola vez por base, después de `003_alerta.sql`, en una única
-- transacción: si algo falla, no queda la tabla a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/005_puntaje_riesgo.sql

begin;

-- ---------------------------------------------------------------------------
-- puntaje_riesgo · una fila de evidencia por par (equipaje, vuelo)
-- ---------------------------------------------------------------------------
create table public.puntaje_riesgo (
    equipaje_id      text             not null,
    vuelo_id         text             not null,
    -- Margen del SVM (`decision_function`), no una probabilidad (§6.1).
    puntaje          double precision not null,
    -- Umbral fijado por F2 en validación (§6.1); informa, no decide.
    umbral           double precision not null,
    modelo           text             not null,
    version_modelo   text             not null,
    procedencia      text             not null,
    particion        text             not null,
    -- Corte de las predictivas que generaron el margen (§6.1).
    corte_utc        timestamptz      not null,
    -- Instante real del INSERT. Lo fija el trigger; sin `default` (ver abajo).
    disponible_desde timestamptz      not null,

    -- Identidad exacta del par: único (equipaje_id, vuelo_id) de §7.1.
    constraint puntaje_riesgo_pk primary key (equipaje_id, vuelo_id),
    -- FK compuesta exacta contra la clave que ya publica 001. Sin cascada.
    constraint puntaje_riesgo_equipaje_vuelo_fk foreign key (equipaje_id, vuelo_id)
        references public.equipaje (equipaje_id, vuelo_id),
    -- Un margen o un umbral no finito no es evidencia. `NaN` se compara igual a
    -- sí mismo en Postgres, así que la desigualdad lo rechaza; las dos
    -- infinitudes se rechazan igual.
    constraint puntaje_riesgo_margen_finito check (
        puntaje <> 'NaN'::double precision
        and puntaje <> 'Infinity'::double precision
        and puntaje <> '-Infinity'::double precision
    ),
    constraint puntaje_riesgo_umbral_finito check (
        umbral <> 'NaN'::double precision
        and umbral <> 'Infinity'::double precision
        and umbral <> '-Infinity'::double precision
    ),
    -- El corte también debe ser finito: `-infinity` haría pasar cualquier
    -- comparación de disponibilidad y `infinity` la haría imposible.
    constraint puntaje_riesgo_corte_finito check (
        corte_utc > '-infinity'::timestamptz
        and corte_utc < 'infinity'::timestamptz
    ),
    -- Procedencia verificable del modelo elegido en validación (§6.1).
    constraint puntaje_riesgo_modelo_catalogo check (modelo in ('SVM-RBF-C0.1')),
    constraint puntaje_riesgo_version_formato check (
        version_modelo ~ '^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$'
    ),
    constraint puntaje_riesgo_procedencia_catalogo check (procedencia in ('LOTE_OFFLINE')),
    -- Solo la partición reservada (held-out) es comparable con el umbral.
    constraint puntaje_riesgo_particion_prueba check (particion = 'prueba'),
    -- La disponibilidad no puede preceder al corte que la evidencia (§6.1).
    constraint puntaje_riesgo_disponibilidad_evidenciada check (disponible_desde >= corte_utc)
);

comment on table public.puntaje_riesgo is
    'Evidencia opcional del margen SVM por (equipaje_id, vuelo_id), solo partición de prueba. Nace vacía; la escribe un lote offline con service_role y api_app no tiene acceso.';
comment on column public.puntaje_riesgo.puntaje is
    'Margen del SVM (no probabilidad). Finito; supera_umbral informa, no decide.';
comment on column public.puntaje_riesgo.umbral is
    'Umbral fijado por F2 en validación. Finito.';
comment on column public.puntaje_riesgo.modelo is
    'Modelo de procedencia; hoy el único admitido es SVM-RBF-C0.1 (§6.1).';
comment on column public.puntaje_riesgo.version_modelo is
    'Versión del artefacto que produjo el margen.';
comment on column public.puntaje_riesgo.procedencia is
    'Ruta de escritura que produjo la fila; hoy solo LOTE_OFFLINE (service_role).';
comment on column public.puntaje_riesgo.particion is
    'Partición del modelo; solo prueba (held-out), la única comparable con el umbral.';
comment on column public.puntaje_riesgo.corte_utc is
    'Corte de las predictivas que generaron el margen. Obligatorio y finito.';
comment on column public.puntaje_riesgo.disponible_desde is
    'Instante real del INSERT, fijado por la base con clock_timestamp() y sin default. Cota inferior de publicación, no prueba de visibilidad: la fila solo se ve tras el COMMIT.';

-- ---------------------------------------------------------------------------
-- Disponibilidad registrada por la base: no se acepta del escritor
-- ---------------------------------------------------------------------------
create function public.registrar_disponibilidad_puntaje()
returns trigger
language plpgsql
as $$
begin
    -- `clock_timestamp()` es el instante real del INSERT, no el inicio de la
    -- transacción como `now()`. Así una transacción larga no registra una
    -- disponibilidad anterior a la escritura, y el escritor no puede declarar
    -- una fecha retroactiva. Sigue siendo una cota inferior: la publicación
    -- efectiva ocurre en el COMMIT y la prueba de visibilidad es del lector.
    new.disponible_desde := clock_timestamp();

    return new;
end;
$$;

comment on function public.registrar_disponibilidad_puntaje() is
    'Fija disponible_desde en el instante real del INSERT (clock_timestamp); ignora cualquier valor declarado por el escritor. Cota inferior de publicación, no prueba de visibilidad pre-COMMIT.';

revoke all on function public.registrar_disponibilidad_puntaje() from public;
revoke all on function public.registrar_disponibilidad_puntaje() from api_app;

create trigger puntaje_riesgo_disponibilidad_registrada
    before insert on public.puntaje_riesgo
    for each row execute function public.registrar_disponibilidad_puntaje();

-- ---------------------------------------------------------------------------
-- Append-only: la evidencia no se reescribe ni se borra
-- ---------------------------------------------------------------------------
create function public.proteger_puntaje_riesgo()
returns trigger
language plpgsql
as $$
begin
    raise exception 'public.puntaje_riesgo es append-only: % no se permite', tg_op
        using errcode = 'check_violation';
end;
$$;

comment on function public.proteger_puntaje_riesgo() is
    'Rechaza UPDATE y DELETE: el puntaje registrado y su disponible_desde son evidencia inmutable.';

revoke all on function public.proteger_puntaje_riesgo() from public;
revoke all on function public.proteger_puntaje_riesgo() from api_app;

create trigger puntaje_riesgo_append_only
    before update or delete on public.puntaje_riesgo
    for each row execute function public.proteger_puntaje_riesgo();

-- ---------------------------------------------------------------------------
-- RLS conservadora: activa, sin políticas y sin acceso del API
-- ---------------------------------------------------------------------------
-- Sin lector no hay política: cualquier acceso de `api_app` falla cerrada (y,
-- además, no tiene privilegios). El lector posterior deberá ser una unidad
-- acotada que empareje el puntaje con la alerta: operador + aeropuerto propio +
-- `disponible_desde <= fecha_alerta_utc` + `corte_utc <= fecha_alerta_utc`, y
-- además exigir evidencia independiente de publicación en o después de
-- `disponible_desde` (la fila no es visible hasta el COMMIT).
alter table public.puntaje_riesgo enable row level security;

-- ---------------------------------------------------------------------------
-- ACL explícita: mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- El proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` sobre las tablas y funciones nuevas de `public`. Se revoca
-- solo sobre estos objetos, sin tocar los default ACL (afectarían objetos
-- ajenos), igual que 002 y 003.
revoke all on public.puntaje_riesgo from public;
revoke all on public.puntaje_riesgo from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.puntaje_riesgo from %I', v_rol);
        execute format(
            'revoke all on function public.registrar_disponibilidad_puntaje(), '
            'public.proteger_puntaje_riesgo() from %I', v_rol);
    end loop;
end
$$;

-- Escritura confiable (lote offline) y lectura de auditoría del mismo lote:
-- solo SELECT e INSERT. El proceso web (`api_app`) no recibe nada.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on public.puntaje_riesgo from service_role';
        execute 'grant select, insert on public.puntaje_riesgo to service_role';
    end if;
end
$$;

commit;
