-- 010_generador.sql · generador vivo de operaciones sobre la simulación
-- (extensión de T13/T14 · S8 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.4 (una sola función para el manual y el cron, una
-- transacción por avance, `pg_advisory_xact_lock`, idempotencia por clave,
-- `TERMINAL` congela, `interno.verdad_simulacion` no se escribe desde aquí),
-- §5.5 (forma de `datos` y repetición de `Idempotency-Key`) y §8 (RLS, mínimo
-- privilegio, `api_app` sin escrituras de tabla, `service_role` solo para
-- importador y migraciones). Contrato operativo: `api/datos/GENERADOR.md`.
--
-- Qué cambia respecto de `004_simulacion.sql`, que **no se reescribe**:
--
--   `004` es un replay de reloj: mueve `public.simulacion` y cuenta lo que la
--   RLS deja ver del histórico ya cargado. Esta migración añade la otra mitad:
--   un **generador vivo** que, en cada llamada, sigue insertando operaciones
--   nuevas (vuelos, maletas, escaneos, incidencias, casos y alertas) en una
--   ventana anclada al **reloj real desde el despliegue**. La semilla de
--   `datasets/` queda como historia congelada: no se modifica, no se re-data y
--   no se lee desde `interno`.
--
-- Qué deja instalado, en orden:
--
--   1. La marca `origen_generacion` (`SEMILLA` | `GENERADOR`) en las seis tablas
--      que el generador escribe, con valor por defecto `SEMILLA`: las filas del
--      importador no cambian y las nuevas se distinguen sin ambigüedad.
--   2. Los formatos de identificador ampliados **solo** para filas
--      `GENERADOR`, con el prefijo reservado `9` y la franja temporal dentro del
--      id. La rama `SEMILLA` conserva exactamente el formato del CSV, así que el
--      importador y sus pruebas siguen iguales.
--   3. `public.generador_estado`: el ancla y el reloj vivo de la ventana de
--      generación, con su índice de paso.
--   4. `public.generador_ventana_omitida`: registro explícito de las franjas de
--      5 minutos que una llamada no alcanzó a materializar por estar más de 24 h
--      atrás. Nunca se descartan en silencio.
--   5. `public.avanzar_simulacion_generador(...)`: la **única** ruta de
--      generación. Delega el reloj de demostración en la función commiteada
--      `public.avanzar_simulacion` (cerrojo, idempotencia, `TERMINAL`) y añade
--      la materialización de la ventana viva. El manual y el cron llaman a esta
--      misma función: `008_cron.sql` puede agendarla sin cambiar la agenda.
--   6. Revoques explícitos sobre los objetos nuevos y `EXECUTE` para `api_app`
--      (manual) y `service_role` (cron).
--
-- Decisiones verificadas por `api/pruebas/generador_db/`:
--
--   · **Ancla real, semilla congelada.** La primera llamada fija
--     `ancla_utc = reloj_utc =` límite de 5 minutos de `now()` (o del reloj
--     inyectado). No hay backfill anterior al despliegue: la ventana viva empieza
--     ahí y la historia de los CSV nunca se re-fecha.
--   · **Determinismo por franja.** Ninguna decisión usa `random()`: todas salen
--     de `hashtext(<semilla> || ':' || <propósito> || ':' || <franja o id>)`, con
--     la semilla constante `latam-generador-2026`. Dos historias idénticas
--     producen las mismas filas, los mismos instantes y los mismos identificadores.
--   · **Identificadores reservados.** `VUE-9`, `BAG-9`, `EVT-9`, `CAS-9`,
--     `ALT-9`, `INC-9` seguidos de la franja `YYMMDDHH24MI` y el ordinal de la
--     fila. La semilla usa `VUE-0001…0200`, `BAG-000001…010000`,
--     `EVT-0000001…0058545`, `CAS-0001…0030`, `ALT-00001…00030` e
--     `INC-00001…00318`, así que ningún rango se cruza. La ampliación del
--     formato solo admite la forma generada para filas marcadas `GENERADOR`.
--   · **Ciclo canónico.** Cada maleta de un vuelo generado produce sus seis
--     escaneos `CONFIRMADO` en el orden `CHECKIN`, `CLASIFICACION_ORIGEN`,
--     `CARGA_CONFIRMADA`, `DESCARGA_CONFIRMADA`, `CLASIFICACION_DESTINO`,
--     `INGRESO_FAJA`, con instantes estrictamente crecientes. Los tres primeros
--     son del aeropuerto de origen del vuelo y los tres últimos del de destino;
--     dentro de un mismo aeropuerto se camina por aristas `disponible` de
--     `public.conexion` y, cuando el nodo no tiene salida, se conserva el nodo
--     (no se inventan aristas ni nodos).
--   · **Cupos de la cola.** Antes de crear el caso y su alerta se comprueban dos
--     cupos sobre las alertas **generadas** abiertas (aquellas cuya incidencia
--     generada sigue `EN_INVESTIGACION`): como mucho 3 `ALTA` y como mucho 6
--     `ALTA+MEDIA`. La cola se libera sola: el generador resuelve las
--     incidencias generadas cuando su antigüedad determinista (6–18 h, derivada
--     de `hashtext`) vence. Las alertas de la semilla son historia congelada y no
--     consumen cupo.
--   · **Contadores reales.** `eventos_generados` y `alertas_generadas` informan
--     las filas realmente insertadas por la llamada (no la visibilidad de la
--     semilla, que `004` sigue contando cuando se la llama directamente). La
--     respuesta guardada en `simulacion_ejecucion` se corrige para que una
--     repetición devuelva los mismos números.
--   · **Catch-up acotado.** Una llamada materializa como mucho 24 h (288
--     franjas de 5 minutos). Si la ventana viva está más atrás, avanza el reloj
--     hasta el límite real y registra el tramo saltado en
--     `generador_ventana_omitida` con `motivo = 'ATRASO_MAYOR_A_24H'`; nunca
--     itera sin cota ni descarta el hueco en silencio.
--   · **Repetición.** Una clave ya registrada devuelve el `datos` guardado y
--     **no** genera filas nuevas, aunque el reloj real haya avanzado: la ventana
--     viva se materializa en llamadas nuevas, no en repeticiones.
--   · **Vuelos y maletas.** Un vuelo cada 30 minutos de tiempo vivo (franjas que
--     terminan en `:00` y `:30`), con 8–60 maletas; la ruta alterna `SCL→LIM` /
--     `LIM→SCL` y los retrasos y la duración (220 min en la semilla) se derivan
--     de un vuelo semilla elegido por hash, de modo que son plausibles.
--   · **Semilla y verdad intactas.** El generador solo inserta filas propias:
--     no actualiza ni borra filas de la semilla y no toca
--     `interno.verdad_simulacion`.
--
-- Reloj inyectable. `p_ahora_utc` permite materializar una franja concreta sin
-- depender de `now()` (pruebas y backfill reproducible). Es una operación de
-- confianza: exige `public.sesion_confiable()`, nunca el login del API, y queda
-- fuera de la huella de idempotencia de `004`, que solo cubre `{pasos,
-- hasta_utc}`.
--
-- Códigos propios: además de los de `004` (`LAT01`–`LAT05`), esta migración usa
-- `LAT06` cuando falta la semilla mínima del generador (vuelos, nodos o
-- aristas) y `42501` cuando se intenta adelantar el reloj real sin identidad de
-- sesión confiable.
--
-- Se aplica una sola vez por base, después de `004_simulacion.sql`, en una
-- única transacción. No depende de `005`–`009` y no modifica `004`.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/010_generador.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Marca de procedencia: semilla importada o fila generada en vivo
-- ---------------------------------------------------------------------------
-- Un solo nombre en las seis tablas que el generador escribe. El valor por
-- defecto conserva el significado de todo lo ya importado (`SEMILLA`) sin
-- reescribir filas ni tocar el importador, que no envía la columna.
alter table public.vuelo
    add column origen_generacion text not null default 'SEMILLA';
alter table public.equipaje
    add column origen_generacion text not null default 'SEMILLA';
alter table public.evento_escaneo
    add column origen_generacion text not null default 'SEMILLA';
alter table public.incidencia
    add column origen_generacion text not null default 'SEMILLA';
alter table public.caso_busqueda
    add column origen_generacion text not null default 'SEMILLA';
alter table public.alerta
    add column origen_generacion text not null default 'SEMILLA';

do $$
declare
    v_tabla text;
begin
    foreach v_tabla in array array[
        'vuelo', 'equipaje', 'evento_escaneo', 'incidencia', 'caso_busqueda', 'alerta'
    ]
    loop
        execute format(
            'alter table public.%I add constraint %I check '
            '(origen_generacion in (''SEMILLA'', ''GENERADOR''))',
            v_tabla, v_tabla || '_origen_generacion_catalogo');
        execute format(
            'comment on column public.%I.origen_generacion is %L',
            v_tabla,
            'Procedencia de la fila: SEMILLA (CSV importado, historia congelada) o '
            'GENERADOR (insertada por public.avanzar_simulacion_generador).');
    end loop;
end
$$;

-- ---------------------------------------------------------------------------
-- 2. Formato de identificador: la semilla conserva el suyo, el generador usa
--    el rango reservado del prefijo `9`
-- ---------------------------------------------------------------------------
-- Los CSV no crecen: 200 vuelos, 10 000 maletas, 58 545 escaneos, 318
-- incidencias, 30 casos y 30 alertas. Los formatos del corte se diseñaron para
-- ese volumen (4 dígitos de vuelo, 5 de incidencia), demasiado estrechos para un
-- generador que añade ~48 vuelos y ~1 600 maletas por día. Por eso cada CHECK se
-- sustituye por uno que **amplía** —nunca restringe— y que solo admite la forma
-- larga en filas marcadas `GENERADOR`:
--
--     VUE-9 + YYMMDDHH24MI                      (franja del vuelo)
--     BAG-9 + franja + ordinal de maleta (2)    (01…60)
--     EVT-9 + franja + ordinal de maleta + etapa (0…5)
--     CAS-9 + franja + ordinal de caso (2)
--     ALT-9 + franja + ordinal de caso (2)
--     INC-9 + franja + ordinal de caso (2)
--
-- La rama `SEMILLA` es la definición original, así que una fila marcada
-- `SEMILLA` no puede usar la forma generada y el importador sigue validando
-- exactamente lo mismo que antes.
alter table public.vuelo drop constraint vuelo_id_formato;
alter table public.vuelo add constraint vuelo_id_formato check (
    vuelo_id ~ '^VUE-[0-9]{4}$'
    or (origen_generacion = 'GENERADOR' and vuelo_id ~ '^VUE-9[0-9]{10}$')
);

alter table public.equipaje drop constraint equipaje_id_formato;
alter table public.equipaje add constraint equipaje_id_formato check (
    equipaje_id ~ '^BAG-[0-9]{6}$'
    or (origen_generacion = 'GENERADOR' and equipaje_id ~ '^BAG-9[0-9]{12}$')
);

alter table public.evento_escaneo drop constraint evento_id_formato;
alter table public.evento_escaneo add constraint evento_id_formato check (
    evento_id ~ '^EVT-[0-9]{7}$'
    or (origen_generacion = 'GENERADOR' and evento_id ~ '^EVT-9[0-9]{13}$')
);

alter table public.incidencia drop constraint incidencia_id_formato;
alter table public.incidencia add constraint incidencia_id_formato check (
    incidencia_id ~ '^INC-[0-9]{5}$'
    or (origen_generacion = 'GENERADOR' and incidencia_id ~ '^INC-9[0-9]{12}$')
);

alter table public.alerta drop constraint alerta_id_formato;
alter table public.alerta add constraint alerta_id_formato check (
    alerta_id ~ '^ALT-[0-9]{5}$'
    or (origen_generacion = 'GENERADOR' and alerta_id ~ '^ALT-9[0-9]{12}$')
);

comment on constraint vuelo_id_formato on public.vuelo is
    'Semilla: VUE-0001…VUE-9999. Generador: VUE-9 + YYMMDDHH24MI (rango reservado, sin colisión con la semilla).';

-- ---------------------------------------------------------------------------
-- 3. generador_estado: ancla real y reloj de la ventana viva
-- ---------------------------------------------------------------------------
create table public.generador_estado (
    simulacion_id  text        not null,
    ancla_utc      timestamptz not null,
    reloj_utc      timestamptz not null,
    paso           integer     not null default 0,
    actualizado_en timestamptz not null default now(),
    constraint generador_estado_pk primary key (simulacion_id),
    constraint generador_estado_simulacion_fk foreign key (simulacion_id)
        references public.simulacion (simulacion_id),
    -- La ventana viva se ancla al despliegue y avanza en franjas de 5 minutos:
    -- ambos extremos caen en un límite de 5 minutos UTC.
    constraint generador_estado_ancla_en_limite check (
        ancla_utc = date_bin('5 minutes', ancla_utc, '2000-01-01T00:00:00Z'::timestamptz)
    ),
    constraint generador_estado_reloj_en_limite check (
        reloj_utc = date_bin('5 minutes', reloj_utc, '2000-01-01T00:00:00Z'::timestamptz)
    ),
    constraint generador_estado_orden check (ancla_utc <= reloj_utc),
    constraint generador_estado_paso_no_negativo check (paso >= 0)
);

comment on table public.generador_estado is
    'Ancla y reloj de la ventana viva del generador: una fila por simulación. Solo la escribe public.avanzar_simulacion_generador.';
comment on column public.generador_estado.ancla_utc is
    'Instante de despliegue (primer avance) en un límite de 5 minutos UTC. La semilla nunca se re-fecha.';
comment on column public.generador_estado.reloj_utc is
    'Última franja de 5 minutos materializada. Nunca retrocede.';
comment on column public.generador_estado.paso is
    'Índice de franjas de 5 minutos entre ancla_utc y reloj_utc, incluidas las omitidas por el tope de 24 h.';

-- ---------------------------------------------------------------------------
-- 4. generador_ventana_omitida: huecos marcados, nunca silenciosos
-- ---------------------------------------------------------------------------
create table public.generador_ventana_omitida (
    omision_id     bigint      generated always as identity,
    simulacion_id  text        not null,
    desde_utc      timestamptz not null,
    hasta_utc      timestamptz not null,
    pasos          integer     not null,
    motivo         text        not null,
    registrado_en  timestamptz not null default now(),
    constraint generador_ventana_omitida_pk primary key (omision_id),
    constraint generador_ventana_omitida_simulacion_fk foreign key (simulacion_id)
        references public.simulacion (simulacion_id),
    constraint generador_ventana_omitida_orden check (desde_utc < hasta_utc),
    constraint generador_ventana_omitida_pasos check (pasos > 0),
    constraint generador_ventana_omitida_motivo_catalogo check (
        motivo in ('ATRASO_MAYOR_A_24H')
    )
);

comment on table public.generador_ventana_omitida is
    'Franjas de 5 minutos que una llamada no materializó por estar la ventana viva a más de 24 h: el hueco queda registrado, no descartado.';
comment on column public.generador_ventana_omitida.pasos is
    'Franjas de 5 minutos omitidas: (hasta_utc - desde_utc) / 5 min.';

create index generador_ventana_omitida_simulacion_idx
    on public.generador_ventana_omitida (simulacion_id, desde_utc);

-- RLS activa en todas las tablas de public (§8): sin políticas, el API solo
-- entra por la función `security definer`, nunca por SQL directo.
alter table public.generador_estado enable row level security;
alter table public.generador_ventana_omitida enable row level security;

-- ---------------------------------------------------------------------------
-- 5. La única ruta de generación
-- ---------------------------------------------------------------------------
create function public.avanzar_simulacion_generador(
    p_pasos integer default 1,
    p_clave_idempotencia text default null,
    p_origen text default 'MANUAL',
    p_alcance text default null,
    p_hasta_utc timestamptz default null,
    p_ahora_utc timestamptz default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, interno
as $$
declare
    v_sim_id    constant text := 'SIM-PILOTO-2026';
    v_semilla   constant text := 'latam-generador-2026';
    -- Un vuelo cada 30 minutos de tiempo vivo: las franjas que terminan en
    -- :00 y :30. El resto de las franjas solo resuelve la cola.
    v_slots     constant integer[] := array[0, 30];
    -- El ciclo canónico de una maleta, en orden (§7.1).
    v_tipos     constant text[] := array[
        'CHECKIN', 'CLASIFICACION_ORIGEN', 'CARGA_CONFIRMADA',
        'DESCARGA_CONFIRMADA', 'CLASIFICACION_DESTINO', 'INGRESO_FAJA'
    ];
    -- Cupos de la cola viva: 3 ALTA y 6 ALTA+MEDIA abiertas como máximo.
    v_cupo_alta_cap  constant integer := 3;
    v_cupo_total_cap constant integer := 6;
    -- Tope duro de materialización por llamada: 24 h de franjas de 5 minutos.
    v_tope_pasos constant integer := 288;

    v_ahora     timestamptz;
    v_objetivo  timestamptz;
    v_marca     bigint;
    v_datos     jsonb;
    v_ancla     timestamptz;
    v_reloj     timestamptz;
    v_pendientes integer;
    v_desde     timestamptz;
    v_ventana   timestamptz;
    v_paso_live integer;
    v_eventos_antes bigint;
    v_alertas_antes bigint;
    v_eventos   integer;
    v_alertas   integer;

    -- Vuelo de la franja
    v_slot_key  text;
    v_h         bigint;
    v_plantillas integer;
    v_plantilla public.vuelo%rowtype;
    v_duracion  integer;
    v_origen    text;
    v_destino   text;
    v_vuelo_id  text;
    v_salida_programada timestamptz;
    v_salida_real timestamptz;
    v_llegada_programada timestamptz;
    v_llegada_real timestamptz;
    v_bags      integer;

    -- Maleta de la franja
    v_n         integer;
    v_equipaje_id text;
    v_anticipacion integer;
    v_checkin   timestamptz;
    v_peso      numeric(6, 2);
    v_tipo_equipaje text;

    -- Escaneos del ciclo
    v_i         integer;
    v_nodos     text[];
    v_instantes timestamptz[];
    v_nodo      text;
    v_nodos_origen integer;
    v_nodos_destino integer;
    v_aristas   integer;

    -- Incidencia, caso y alerta de la maleta
    v_incidencia_id text;
    v_caso_id   text;
    v_alerta_id text;
    v_reporte   timestamptz;
    v_alerta_candidata boolean;
    v_prioridad text;
    v_tipo_alerta text;
    v_aeropuerto_alerta text;
    v_ultimo_nodo text;
    v_nodo_objetivo text;
    v_fecha_alerta timestamptz;
    v_cupo_alta integer;
    v_cupo_total integer;
begin
    -- 1. Reloj real inyectable: solo una sesión confiable puede fijarlo. El
    --    manual y el cron lo omiten y usan `now()`.
    if p_ahora_utc is not null and not public.sesion_confiable() then
        raise exception 'adelantar el reloj real exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role inyectan p_ahora_utc.',
                  hint = 'La ruta manual y el cron no envían p_ahora_utc: usan now().';
    end if;

    v_ahora := coalesce(p_ahora_utc, now());
    -- Límite de 5 minutos: la franja que termina en ese instante es la última
    -- completa. El ancla y el reloj vivo viven en esta rejilla.
    v_objetivo := date_bin('5 minutes', v_ahora, '2000-01-01T00:00:00Z'::timestamptz);

    -- 2. Cerrojo por simulación: el mismo de 004, reentrante en esta
    --    transacción. Serializa la lectura de la marca de idempotencia, el
    --    avance del reloj de demostración y la materialización de la ventana.
    perform pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(v_sim_id));
    v_marca := coalesce(
        (select max(ejecucion_id) from public.simulacion_ejecucion), 0);

    -- 3. Reloj de demostración: 004 sigue siendo la única autoridad de su
    --    cerrojo, forma, identidad, idempotencia y estado terminal.
    v_datos := public.avanzar_simulacion(
        p_pasos, p_clave_idempotencia, p_origen, p_alcance, p_hasta_utc);

    -- 4. Repetición exacta de una clave: no materializa. La autoridad de la
    --    deduplicación es 004 (compara la carga canónica {pasos, hasta_utc});
    --    aquí solo se comprueba que esta llamada no registró una ejecución
    --    nueva, de modo que una repetición nunca inserta filas aunque el reloj
    --    real haya avanzado, y el no-op terminal sí las inserta.
    if p_clave_idempotencia is not null
       and coalesce((select max(ejecucion_id) from public.simulacion_ejecucion), 0)
           = v_marca
    then
        return v_datos;
    end if;

    -- 5. Semilla mínima del generador: sin nodos, aristas o vuelos de plantilla
    --    no hay operación posible. Se falla cerrado en vez de inventarla.
    if to_regclass('public.generador_estado') is null
       or (select count(*) from public.nodo) = 0
       or (select count(*) from public.conexion where disponible) = 0
       or (select count(*) from public.vuelo where origen_generacion = 'SEMILLA') = 0
    then
        raise exception 'el generador necesita la semilla de nodos, conexiones y vuelos'
            using errcode = 'LAT06',
                  hint = 'Importa datasets/base y datasets/busqueda antes de generar en vivo.';
    end if;

    -- 6. Ancla al despliegue: la primera llamada fija la ventana viva en el
    --    límite actual. No hay backfill: la semilla es historia congelada.
    insert into public.generador_estado (simulacion_id, ancla_utc, reloj_utc, paso)
    values (v_sim_id, v_objetivo, v_objetivo, 0)
    on conflict (simulacion_id) do nothing;

    select ancla_utc, reloj_utc
      into v_ancla, v_reloj
      from public.generador_estado
     where simulacion_id = v_sim_id
       for update;

    -- Contadores reales: la diferencia de filas generadas antes/después es lo
    -- que se informa en los dos campos heredados de §5.5.
    select count(*) into v_eventos_antes
      from public.evento_escaneo where origen_generacion = 'GENERADOR';
    select count(*) into v_alertas_antes
      from public.alerta where origen_generacion = 'GENERADOR';

    if v_objetivo > v_reloj then
        -- Cota aritmética: una inyección de reloj muy lejana no desborda el
        -- contador de franjas; el tope de 24 h se aplica igual.
        v_pendientes := least(
            (extract(epoch from (v_objetivo - v_reloj))::bigint / 300), 2147483647)::integer;

        -- Catch-up acotado: se materializa como mucho la última ventana de 24 h
        -- y el tramo anterior se registra como hueco explícito.
        if v_pendientes > v_tope_pasos then
            v_desde := v_objetivo - make_interval(mins => v_tope_pasos * 5);
            insert into public.generador_ventana_omitida (
                simulacion_id, desde_utc, hasta_utc, pasos, motivo
            ) values (
                v_sim_id, v_reloj, v_desde, v_pendientes - v_tope_pasos,
                'ATRASO_MAYOR_A_24H'
            );
        else
            v_desde := v_reloj;
        end if;

        for v_ventana in
            select generate_series(
                v_desde + interval '5 minutes', v_objetivo, interval '5 minutes')
        loop
            -- 6a. La cola se resuelve al ritmo de la franja: una incidencia
            --     generada se cierra cuando vence su antigüedad determinista, y
            --     esa resolución libera cupo antes de decidir alertas nuevas.
            update public.incidencia
               set estado_incidencia = 'RESUELTA',
                   fecha_resolucion_utc = fecha_reporte_utc + make_interval(
                       mins => (360 + (abs(hashtext(
                           v_semilla || ':resolucion:' || equipaje_id)::bigint) % 720))::integer)
             where origen_generacion = 'GENERADOR'
               and estado_incidencia = 'EN_INVESTIGACION'
               and fecha_reporte_utc + make_interval(
                       mins => (360 + (abs(hashtext(
                           v_semilla || ':resolucion:' || equipaje_id)::bigint) % 720))::integer)
                   <= v_ventana;

            -- 6b. Un vuelo cada 30 minutos de tiempo vivo.
            if (extract(minute from (v_ventana at time zone 'UTC'))::integer)
                   = any (v_slots)
            then
                v_slot_key := to_char(v_ventana at time zone 'UTC', 'YYMMDDHH24MI');
                v_vuelo_id := 'VUE-9' || v_slot_key;
                v_h := abs(hashtext(v_semilla || ':vuelo:' || v_slot_key)::bigint);

                -- Plantilla semilla para retrasos y duración plausibles.
                select count(*) into v_plantillas
                  from public.vuelo where origen_generacion = 'SEMILLA';
                select * into v_plantilla
                  from public.vuelo
                 where origen_generacion = 'SEMILLA'
                 order by vuelo_id
                 offset (v_h % v_plantillas) limit 1;

                v_duracion := (extract(epoch from
                    (v_plantilla.llegada_programada_utc - v_plantilla.salida_programada_utc)
                ) / 60)::integer;

                if v_h % 2 = 0 then
                    v_origen := 'SCL';
                    v_destino := 'LIM';
                else
                    v_origen := 'LIM';
                    v_destino := 'SCL';
                end if;

                v_salida_programada := v_ventana;
                v_salida_real := v_salida_programada
                    + make_interval(mins => v_plantilla.retraso_salida_min);
                v_llegada_programada := v_salida_programada
                    + make_interval(mins => v_duracion);
                v_llegada_real := v_llegada_programada
                    + make_interval(mins => v_plantilla.retraso_llegada_min);
                v_bags := 8 + (abs(hashtext(
                    v_semilla || ':maletas:' || v_slot_key)::bigint) % 53)::integer;

                insert into public.vuelo (
                    vuelo_id, fecha_operacion, origen, destino,
                    salida_programada_utc, salida_real_utc,
                    llegada_programada_utc, llegada_real_utc,
                    retraso_salida_min, retraso_llegada_min, cantidad_equipajes,
                    origen_generacion
                ) values (
                    v_vuelo_id, (v_ventana at time zone 'UTC')::date, v_origen, v_destino,
                    v_salida_programada, v_salida_real,
                    v_llegada_programada, v_llegada_real,
                    v_plantilla.retraso_salida_min, v_plantilla.retraso_llegada_min,
                    v_bags, 'GENERADOR'
                )
                on conflict (vuelo_id) do nothing;

                select count(*) into v_nodos_origen
                  from public.nodo where aeropuerto = v_origen;
                select count(*) into v_nodos_destino
                  from public.nodo where aeropuerto = v_destino;

                for v_n in 1..v_bags loop
                    v_equipaje_id := 'BAG-9' || v_slot_key || lpad(v_n::text, 2, '0');
                    v_h := abs(hashtext(
                        v_semilla || ':equipaje:' || v_equipaje_id)::bigint);
                    v_anticipacion := (45 + (v_h % 156))::integer;
                    v_checkin := v_salida_programada
                        - make_interval(mins => v_anticipacion);
                    v_peso := ((500 + (v_h % 2700))::numeric / 100)::numeric(6, 2);
                    v_tipo_equipaje := case
                        when v_h % 1000 < 69 then 'Especial' else 'Regular' end;

                    insert into public.equipaje (
                        equipaje_id, vuelo_id, pasajero_id, fecha_checkin_utc,
                        anticipacion_checkin_min, peso_kg, tipo_equipaje,
                        origen_generacion
                    ) values (
                        v_equipaje_id, v_vuelo_id, null, v_checkin,
                        v_anticipacion, v_peso, v_tipo_equipaje, 'GENERADOR'
                    )
                    on conflict (equipaje_id) do nothing;

                    -- 6c. Ciclo canónico: seis escaneos, en orden, con instantes
                    --     crecientes y nodos del aeropuerto de cada mitad.
                    v_h := abs(hashtext(
                        v_semilla || ':nodo:' || v_equipaje_id || ':1')::bigint);
                    select nodo_id into v_nodo
                      from public.nodo
                     where aeropuerto = v_origen
                     order by nodo_id
                     offset (v_h % v_nodos_origen) limit 1;

                    v_nodos := array[v_nodo];
                    v_instantes := array[v_checkin];

                    for v_i in 2..6 loop
                        if v_i = 4 then
                            -- Cambio de aeropuerto: la descarga ocurre en un nodo
                            -- del destino, sin arista entre aeropuertos.
                            v_h := abs(hashtext(
                                v_semilla || ':nodo:' || v_equipaje_id || ':4')::bigint);
                            select nodo_id into v_nodo
                              from public.nodo
                             where aeropuerto = v_destino
                             order by nodo_id
                             offset (v_h % v_nodos_destino) limit 1;
                        else
                            -- Dentro del aeropuerto se camina por una arista
                            -- disponible; sin salida se conserva el nodo.
                            select count(*) into v_aristas
                              from public.conexion
                             where nodo_origen = v_nodo and disponible;
                            if v_aristas > 0 then
                                v_h := abs(hashtext(
                                    v_semilla || ':arista:' || v_equipaje_id || ':' ||
                                    v_i::text)::bigint);
                                select nodo_destino into v_nodo
                                  from public.conexion
                                 where nodo_origen = v_nodo and disponible
                                 order by nodo_destino
                                 offset (v_h % v_aristas) limit 1;
                            end if;
                        end if;

                        v_nodos := v_nodos || v_nodo;
                        v_instantes := v_instantes || case v_i
                            when 2 then v_checkin + make_interval(mins => (
                                5 + (abs(hashtext(v_semilla || ':t2:' ||
                                    v_equipaje_id)::bigint) % 16))::integer)
                            when 3 then greatest(
                                v_salida_real - make_interval(mins => (
                                    10 + (abs(hashtext(v_semilla || ':t3:' ||
                                        v_equipaje_id)::bigint) % 21))::integer),
                                (v_instantes[2] + interval '1 minute'))
                            when 4 then v_llegada_real + make_interval(mins => (
                                (abs(hashtext(v_semilla || ':t4:' ||
                                    v_equipaje_id)::bigint) % 11)::integer))
                            when 5 then (v_instantes[4] + make_interval(mins => (
                                5 + (abs(hashtext(v_semilla || ':t5:' ||
                                    v_equipaje_id)::bigint) % 16))::integer))
                            else (v_instantes[5] + make_interval(mins => (
                                5 + (abs(hashtext(v_semilla || ':t6:' ||
                                    v_equipaje_id)::bigint) % 21))::integer))
                        end;
                    end loop;

                    insert into public.evento_escaneo (
                        evento_id, equipaje_id, vuelo_id, nodo_id, aeropuerto,
                        tipo_evento, fecha_hora_utc, tecnologia,
                        resultado_lectura, origen_generacion
                    )
                    select 'EVT-9' || v_slot_key || lpad(v_n::text, 2, '0') ||
                               (i - 1)::text,
                           v_equipaje_id, v_vuelo_id, v_nodos[i],
                           case when i <= 3 then v_origen else v_destino end,
                           v_tipos[i], v_instantes[i],
                           case when abs(hashtext(v_semilla || ':tecnologia:' ||
                                       v_equipaje_id || ':' || i::text)::bigint) % 2 = 0
                                then 'QR' else 'BLE' end,
                           'CONFIRMADO', 'GENERADOR'
                      from generate_subscripts(v_tipos, 1) as i
                    on conflict (evento_id) do nothing;

                    -- 6d. Incidencia determinista: 3,2 % de las maletas (32 de 1000,
                    --     calibrado sobre el 3,18 % de la semilla).
                    if (abs(hashtext(v_semilla || ':incidencia:' ||
                            v_equipaje_id)::bigint) % 1000) < 32
                    then
                        v_reporte := v_llegada_real + make_interval(mins => (
                            30 + (abs(hashtext(v_semilla || ':reporte:' ||
                                v_equipaje_id)::bigint) % 91))::integer);
                        v_incidencia_id := 'INC-9' || v_slot_key || lpad(v_n::text, 2, '0');

                        insert into public.incidencia (
                            incidencia_id, equipaje_id, vuelo_id, fecha_reporte_utc,
                            tipo_incidencia, ultimo_nodo_confirmado,
                            estado_incidencia, fecha_resolucion_utc,
                            origen_generacion
                        ) values (
                            v_incidencia_id, v_equipaje_id, v_vuelo_id, v_reporte,
                            'NO_ENTREGADO_EN_PLAZO', v_nodos[6],
                            'EN_INVESTIGACION', null, 'GENERADOR'
                        )
                        on conflict (incidencia_id) do nothing;

                        -- Solo un 13,9 % de las incidencias levanta caso y
                        -- alerta: ~0,15 alertas por vuelo con la tasa anterior.
                        v_alerta_candidata :=
                            (abs(hashtext(v_semilla || ':alerta:' ||
                                v_equipaje_id)::bigint) % 1000) < 139;

                        if v_alerta_candidata then
                            v_prioridad := case
                                when (abs(hashtext(v_semilla || ':prioridad:' ||
                                        v_equipaje_id)::bigint) % 100) < 40
                                then 'ALTA' else 'MEDIA' end;

                            -- Cupos de la cola viva, sobre alertas **generadas**
                            -- abiertas (su incidencia generada sigue en
                            -- investigación): 3 ALTA y 6 ALTA+MEDIA como máximo.
                            select count(*) into v_cupo_alta
                              from public.alerta a
                              join public.incidencia i
                                on i.equipaje_id = a.equipaje_id
                             where a.origen_generacion = 'GENERADOR'
                               and a.prioridad = 'ALTA'
                               and i.origen_generacion = 'GENERADOR'
                               and i.estado_incidencia = 'EN_INVESTIGACION';
                            select count(*) into v_cupo_total
                              from public.alerta a
                              join public.incidencia i
                                on i.equipaje_id = a.equipaje_id
                             where a.origen_generacion = 'GENERADOR'
                               and i.origen_generacion = 'GENERADOR'
                               and i.estado_incidencia = 'EN_INVESTIGACION';

                            -- El cupo se comprueba antes de crear el caso y su
                            -- alerta; si está lleno no se emite la alerta (la
                            -- incidencia, que no tiene prioridad, se conserva).
                            if v_cupo_total < v_cupo_total_cap
                               and (v_prioridad <> 'ALTA' or v_cupo_alta < v_cupo_alta_cap)
                            then
                                if (abs(hashtext(v_semilla || ':tipoalerta:' ||
                                        v_equipaje_id)::bigint) % 2) = 0
                                then
                                    v_tipo_alerta := 'CARGA_SIN_ESCANEO';
                                    v_aeropuerto_alerta := v_origen;
                                    v_ultimo_nodo := v_nodos[3];
                                else
                                    v_tipo_alerta := 'ENTREGA_NO_CONFIRMADA';
                                    v_aeropuerto_alerta := v_destino;
                                    v_ultimo_nodo := v_nodos[6];
                                end if;

                                v_h := abs(hashtext(v_semilla || ':objetivo:' ||
                                    v_equipaje_id)::bigint);
                                if v_aeropuerto_alerta = v_origen then
                                    select nodo_id into v_nodo_objetivo
                                      from public.nodo
                                     where aeropuerto = v_origen
                                     order by nodo_id
                                     offset (v_h % v_nodos_origen) limit 1;
                                else
                                    select nodo_id into v_nodo_objetivo
                                      from public.nodo
                                     where aeropuerto = v_destino
                                     order by nodo_id
                                     offset (v_h % v_nodos_destino) limit 1;
                                end if;

                                v_fecha_alerta := v_reporte + make_interval(mins => (
                                    (abs(hashtext(v_semilla || ':alertats:' ||
                                        v_equipaje_id)::bigint) % 11)::integer));
                                v_caso_id := 'CAS-9' || v_slot_key ||
                                    lpad(v_n::text, 2, '0');
                                v_alerta_id := 'ALT-9' || v_slot_key ||
                                    lpad(v_n::text, 2, '0');

                                insert into public.caso_busqueda (
                                    caso_id, equipaje_id, vuelo_id, fecha_alerta_utc,
                                    aeropuerto, tipo_alerta, ultimo_nodo_confirmado,
                                    nodo_objetivo, estado_caso, origen_generacion
                                ) values (
                                    v_caso_id, v_equipaje_id, v_vuelo_id,
                                    v_fecha_alerta, v_aeropuerto_alerta,
                                    v_tipo_alerta, v_ultimo_nodo, v_nodo_objetivo,
                                    'PENDIENTE_VERIFICACION', 'GENERADOR'
                                )
                                on conflict (caso_id) do nothing;

                                insert into public.alerta (
                                    alerta_id, caso_id, equipaje_id, vuelo_id,
                                    fecha_alerta_utc, aeropuerto, tipo_alerta,
                                    ultimo_nodo_confirmado, nodo_objetivo,
                                    prioridad, estado_alerta, origen_alerta,
                                    origen_generacion
                                ) values (
                                    v_alerta_id, v_caso_id, v_equipaje_id,
                                    v_vuelo_id, v_fecha_alerta,
                                    v_aeropuerto_alerta, v_tipo_alerta,
                                    v_ultimo_nodo, v_nodo_objetivo, v_prioridad,
                                    'PENDIENTE_REVISION', 'REGLA_SIMULADA',
                                    'GENERADOR'
                                )
                                on conflict (alerta_id) do nothing;
                            end if;
                        end if;
                    end if;
                end loop;
            end if;
        end loop;

        -- 7. La ventana viva llega al límite real: el paso cuenta las franjas
        --    recorridas, incluidas las que el tope de 24 h omitió.
        v_paso_live := least(
            (extract(epoch from (v_objetivo - v_ancla))::bigint / 300)::integer,
            2000000000);
        update public.generador_estado
           set reloj_utc = v_objetivo,
               paso = v_paso_live,
               actualizado_en = now()
         where simulacion_id = v_sim_id;
    end if;

    -- 8. Contadores reales y respuesta guardada coherente con la repetición.
    select count(*) into v_eventos
      from public.evento_escaneo where origen_generacion = 'GENERADOR';
    select count(*) into v_alertas
      from public.alerta where origen_generacion = 'GENERADOR';
    v_eventos := (v_eventos - v_eventos_antes)::integer;
    v_alertas := (v_alertas - v_alertas_antes)::integer;

    v_datos := jsonb_set(
        jsonb_set(v_datos, '{eventos_generados}', to_jsonb(v_eventos)),
        '{alertas_generadas}', to_jsonb(v_alertas));

    if p_clave_idempotencia is not null then
        -- Bajo el cerrojo, la fila más reciente es la que registró esta
        -- llamada: se corrige su respuesta para que la repetición devuelva los
        -- contadores reales, no los de visibilidad que calculó 004.
        update public.simulacion_ejecucion
           set respuesta = v_datos
         where ejecucion_id = (
                   select max(ejecucion_id) from public.simulacion_ejecucion)
           and clave_idempotencia = p_clave_idempotencia;
    end if;

    return v_datos;
end;
$$;

comment on function public.avanzar_simulacion_generador(
    integer, text, text, text, timestamptz, timestamptz) is
    'Única ruta de generación viva: delega el reloj de demostración en public.avanzar_simulacion y materializa como mucho 24 h de franjas de 5 minutos, marcando los huecos. Contadores = filas realmente insertadas.';

-- ---------------------------------------------------------------------------
-- 6. ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- Las dos tablas nuevas no tienen privilegios heredados de 001, pero el
-- proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` sobre los objetos nuevos de `public`, y toda función nace con
-- EXECUTE para PUBLIC. Se retira **solo** sobre estos objetos, sin tocar los
-- default ACL (afectarían objetos ajenos), igual que 002, 003 y 004.
revoke all on public.generador_estado, public.generador_ventana_omitida from public;
revoke all on public.generador_estado, public.generador_ventana_omitida from api_app;
revoke all on sequence public.generador_ventana_omitida_omision_id_seq from public;
revoke all on sequence public.generador_ventana_omitida_omision_id_seq from api_app;

revoke all on function public.avanzar_simulacion_generador(
    integer, text, text, text, timestamptz, timestamptz) from public;
revoke all on function public.avanzar_simulacion_generador(
    integer, text, text, text, timestamptz, timestamptz) from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.generador_estado, '
            'public.generador_ventana_omitida from %I', v_rol);
        execute format(
            'revoke all on sequence '
            'public.generador_ventana_omitida_omision_id_seq from %I', v_rol);
        execute format(
            'revoke all on function public.avanzar_simulacion_generador('
            'integer, text, text, text, timestamptz, timestamptz) from %I', v_rol);
    end loop;
end
$$;

-- API (§8): solo puede ejecutar la ruta de generación con contexto de operador
-- verificado. No inicializa, no lee ni escribe las tablas y no necesita
-- privilegios sobre ellas: la función `security definer` los aporta.
grant execute on function public.avanzar_simulacion_generador(
    integer, text, text, text, timestamptz, timestamptz) to api_app;

-- Cron (§7.4, T14): `008_cron.sql` puede agendar exactamente esta llamada con
-- `service_role`, el rol de importador y migraciones. El privilegio no basta:
-- la función exige identidad de sesión confiable para `CRON` y contexto de
-- operador verificado para `MANUAL`.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.avanzar_simulacion_generador(
            integer, text, text, text, timestamptz, timestamptz) to service_role;
    end if;
end
$$;

commit;
