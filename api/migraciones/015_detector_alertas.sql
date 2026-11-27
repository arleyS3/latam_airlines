-- 015_detector_alertas.sql · las alertas se derivan del flujo de eventos
-- (S8 · T31 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §2 (ausencia de escaneo ≠ pérdida: solo se afirma "no hay
-- lectura confirmada al corte"; `nodo_objetivo` es destino de verificación, no
-- ubicación de la maleta; fechas UTC), §6.1 (Centinela), §7.4 (una sola entrada
-- para el manual y el cron, `pg_advisory_xact_lock`, identidad de sesión
-- confiable, una transacción por avance) y §8 (RLS, mínimo privilegio, el API
-- nunca agenda). Contrato operativo: `api/datos/DETECTOR.md`.
--
-- Decisión de producto que esta migración implementa: **la cola de alertas se
-- deriva del flujo de eventos con un detector, no se decide de antemano en el
-- generador.** `010_generador.sql` hacía las dos cosas a la vez: materializaba
-- la operación y, con un hash, decidía si esa maleta llevaba alerta. Esta
-- migración separa las dos responsabilidades:
--
--   1. **Generar.** `public.avanzar_simulacion_generador(...)` se reemplaza con
--      la misma firma y el mismo comportamiento, menos la creación de
--      `caso_busqueda` y `alerta`: sigue insertando vuelos, maletas, el ciclo
--      canónico de seis escaneos, incidencias, contadores, identificadores
--      reservados, ancla/catch-up y determinismo. Su respuesta conserva los
--      ocho campos de §5.5; `alertas_generadas` pasa a informar 0 porque ya no
--      inserta alertas (sigue midiendo filas reales, no se reescribe el campo).
--   2. **Detectar.** `public.detectar_alertas()` evalúa el flujo ya escrito y
--      crea el caso y la alerta cuando se cumple una regla, con deduplicación
--      por maleta y regla y con los cupos de la cola.
--   3. **Agendar.** `public.activar_cron_deteccion()` enciende el **tercer**
--      trabajo de `pg_cron`, `latam-detectar-alertas`, con la misma identidad
--      confiable y la misma activación idempotente que `008_cron.sql` (avance)
--      y `014_operador_asignacion.sql` (despacho).
--
-- Horizonte de evaluación: **el mayor de los dos relojes de la simulación**,
-- nunca `now()`:
--
--   greatest(
--     (select reloj_utc from public.simulacion where simulacion_id = 'SIM-PILOTO-2026'),
--     coalesce((select reloj_utc from public.generador_estado
--                where simulacion_id = 'SIM-PILOTO-2026'), '-infinity'::timestamptz)
--   )
--
-- Las dos líneas de tiempo son legítimas y coexisten: el replay de la semilla
-- (`public.simulacion.reloj_utc`, que avanza en pasos de 5 minutos y se congela
-- en `fin_utc`) y la operación viva (`public.generador_estado.reloj_utc`, la
-- última franja de 5 minutos materializada desde el despliegue). El horizonte es
-- el más avanzado de los dos, así el detector funciona antes del primer avance
-- del generador (`-infinity` ⇒ nada que evaluar), durante el replay y con la
-- ventana real. Ninguna regla mira el reloj del sistema: dos bases con el mismo
-- horizonte obtienen las mismas alertas.
--
-- Reglas (detalle y justificación de los umbrales en `api/datos/DETECTOR.md`):
--
--   · `CARGA_SIN_ESCANEO` · prioridad `ALTA` · umbral 20 minutos. Maleta
--     `GENERADOR` de un vuelo del día UTC del horizonte con un `CHECKIN` en `T`,
--     sin ninguna lectura `CARGA_CONFIRMADA` en o antes del horizonte, y horizonte
--     ≥ `T + 20 min`. 20 min queda por debajo del intervalo mínimo
--     check-in→carga de la semilla (33 min), así que la regla no marca un
--     traslado lento: marca la carga que no está confirmada cuando ya debería
--     estarlo.
--   · `ENTREGA_NO_CONFIRMADA` · prioridad `MEDIA` · umbral 100 minutos. La
--     `llegada_real_utc` del vuelo es ≤ horizonte − 100 min y la maleta no tiene
--     ninguna lectura `INGRESO_FAJA` en o antes del horizonte. En la semilla el
--     97 % de las maletas entra en la faja dentro de los 72 min siguientes a la
--     llegada; 100 min deja margen sobre ese percentil y solo alcanza la cola
--     lenta.
--
-- Prioridad: `ALTA` para la carga y `MEDIA` para la entrega. Una carga sin
-- confirmar es una falla de integridad aguas arriba (la maleta puede no haber
-- abordado); una entrega sin confirmar en faja es aguas abajo y ya tiene la
-- maleta en el aeropuerto de destino. No se inventan otros umbrales.
--
-- Nunca se alerta una fila `SEMILLA`: las 30 alertas del escenario son historia
-- congelada (`origen_generacion = 'SEMILLA'`) y no se re-derivan. La detección
-- filtra maleta y vuelo con `origen_generacion = 'GENERADOR'`.
--
-- Deduplicación: **una alerta por maleta y regla**, garantizada por el índice
-- único parcial `alerta_generada_regla_unico (equipaje_id, tipo_alerta) where
-- origen_generacion = 'GENERADOR'`. Una segunda corrida no crea nada; una
-- maleta puede tener a lo sumo una alerta de carga y una de entrega.
--
-- Identificadores: el detector no usa el espacio del generador (`ALT-9` + 12
-- dígitos). Reserva el rango alto del formato publicado por el contrato
-- (`^ALT-[0-9]{5}$`, §5.3) mediante la secuencia
-- `public.detector_caso_alerta_id_seq`: el ordinal `n` (1…9999) produce
-- `ALT-`/`CAS-` + `90000 + n`, es decir `ALT-90001`…`ALT-99999`. Así el `caso`
-- y la `alerta` de una misma detección comparten ordinal, ninguna fila choca con
-- la semilla (`ALT-00001`…`ALT-00030`) ni con las alertas históricas del
-- generador (`ALT-9` + 12 dígitos), el formato publicado no se amplía y la
-- decisión humana de `011_decision_alerta.sql` —que valida `^ALT-[0-9]{5}$`—
-- acepta las alertas derivadas. Agotar el rango falla cerrado con el error de
-- secuencia (`2200H`); no se reciclan etiquetas.
--
-- Cupos (los mismos de la decisión de producto, ahora propiedad del detector):
-- como mucho **3 alertas `ALTA` abiertas** y **6 `ALTA`+`MEDIA` abiertas**,
-- contando solo alertas `GENERADOR` y considerando abierta la que no está
-- cerrada por una decisión (`estado_alerta in ('PENDIENTE_REVISION',
-- 'EN_REVISION')`). Cerrar una alerta (`CONFIRMADA`/`RECHAZADA` en
-- `011_decision_alerta.sql`) libera cupo en la corrida siguiente. El cupo se
-- comprueba antes de crear el caso y su alerta; si está lleno, el candidato se
-- cuenta en `skipped_by_cap` y la operación sigue igual (la incidencia ya
-- registrada por el generador no se toca).
--
-- Orden de los tres trabajos (ver `api/datos/DETECTOR.md` §10): el generador
-- corre en `*/5 * * * *` (minutos 0, 5, 10…), el despacho en
-- `1-59/5 * * * *` (minutos 1, 6, 11…) y el detector en `2-59/5 * * * *`
-- (minutos 2, 7, 12…). `pg_cron` lanza en paralelo los trabajos del mismo
-- minuto y sin orden garantizado, así que el desfase es deliberado: el detector
-- lee lo que el generador acaba de confirmar y el despacho de la vuelta
-- siguiente (como máximo 5 minutos) ve las alertas recién derivadas.
--
-- Se aplica una sola vez por base, **después de `010_generador.sql`** (necesita
-- `public.generador_estado` y la función que reemplaza) y de `011` si existe
-- (para que una decisión pueda cerrar y liberar cupo). No necesita `pg_cron`
-- para aplicarse: la agenda solo se enciende con la activación explícita, que
-- exige `008_cron.sql` y `pg_cron` ya instalados.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/015_detector_alertas.sql
--   psql "$DATABASE_URL_LOCAL" -c 'select public.activar_cron_deteccion();'

begin;

-- ---------------------------------------------------------------------------
-- 0. Prerrequisitos: sin la entrada del generador y sin los relojes no hay
--    detector. Se falla cerrado **antes** de crear cualquier objeto.
-- ---------------------------------------------------------------------------
do $$
begin
    if to_regprocedure('public.sesion_confiable()') is null
       or to_regclass('public.simulacion') is null
       or to_regclass('public.generador_estado') is null then
        raise exception 'faltan los relojes de la simulación'
            using errcode = 'LAT06',
                  detail = 'El detector lee public.simulacion y public.generador_estado, y usa public.sesion_confiable().',
                  hint = 'Aplica 004_simulacion.sql y 010_generador.sql antes de 015_detector_alertas.sql.';
    end if;

    if to_regprocedure(
           'public.avanzar_simulacion_generador(integer, text, text, text, '
           'timestamptz, timestamptz)'
       ) is null
       or to_regclass('public.alerta') is null
       or to_regclass('public.caso_busqueda') is null then
        raise exception 'falta la operación viva o las tablas de la cola'
            using errcode = 'LAT06',
                  detail = 'Esta migración reemplaza public.avanzar_simulacion_generador(...) e inserta en caso_busqueda y alerta.',
                  hint = 'Aplica 003_alerta.sql y 010_generador.sql antes de 015_detector_alertas.sql.';
    end if;
end
$$;

-- ---------------------------------------------------------------------------
-- 1. Deduplicación por maleta y regla: la garantía dura del detector
-- ---------------------------------------------------------------------------
-- El índice es parcial sobre las filas generadas: la semilla conserva sus 30
-- alertas (una por caso, ya únicas por `alerta_caso_unico`) y no se ve afectada.
-- Una maleta puede tener como mucho una alerta de cada `tipo_alerta`; dos
-- corridas del detector chocan aquí, no en la aplicación.
create unique index alerta_generada_regla_unico
    on public.alerta (equipaje_id, tipo_alerta)
    where origen_generacion = 'GENERADOR';

comment on index public.alerta_generada_regla_unico is
    'Una alerta generada por maleta y regla: el detector no duplica CARGA_SIN_ESCANEO ni ENTREGA_NO_CONFIRMADA para la misma maleta.';

-- ---------------------------------------------------------------------------
-- 2. Índices de la detección
-- ---------------------------------------------------------------------------
-- Las dos reglas recorren, por maleta, las lecturas de un tipo concreto
-- (`CHECKIN`, `CARGA_CONFIRMADA`, `INGRESO_FAJA`) acotadas por el horizonte. El
-- índice del corte (`equipaje_id, fecha_hora_utc`) no incluye el tipo, así que
-- el detector filtra por él en cada maleta evaluada.
create index evento_escaneo_equipaje_tipo_idx
    on public.evento_escaneo (equipaje_id, tipo_evento, fecha_hora_utc);

comment on index public.evento_escaneo_equipaje_tipo_idx is
    'Lecturas por maleta y tipo hasta el horizonte: reglas CARGA_SIN_ESCANEO y ENTREGA_NO_CONFIRMADA de public.detectar_alertas().';

-- La regla de carga acota por el día de operación del vuelo y solo mira
-- operación viva; el índice parcial evita recorrer las 200 filas de la semilla
-- y las incidencias ya derivadas no se vuelven a evaluar.
create index equipaje_generado_vuelo_idx
    on public.equipaje (vuelo_id)
    where origen_generacion = 'GENERADOR';

comment on index public.equipaje_generado_vuelo_idx is
    'Maletas generadas por vuelo: barrido diario de la regla CARGA_SIN_ESCANEO.';

-- ---------------------------------------------------------------------------
-- 3. Espacio de identificadores reservado del detector
-- ---------------------------------------------------------------------------
-- Ordinal compartido por el caso y su alerta: `90000 + ordinal`, con cinco
-- dígitos, dentro del formato publicado `^ALT-[0-9]{5}$`. La semilla ocupa
-- 00001…00030 y las alertas históricas del generador usan `ALT-9` + 12 dígitos,
-- así que 90001…99999 queda libre. No se reciclan etiquetas: al agotarse, la
-- secuencia falla (2200H) y la transacción se revierte entera.
create sequence public.detector_caso_alerta_id_seq
    as integer
    start with 1
    increment by 1
    minvalue 1
    maxvalue 9999
    no cycle;

comment on sequence public.detector_caso_alerta_id_seq is
    'Ordinal de los casos y alertas derivados (90001…99999): 90000 + nextval. Agotarlo falla cerrado, no recicla etiquetas.';

-- ---------------------------------------------------------------------------
-- 4. El generador deja de crear casos y alertas
-- ---------------------------------------------------------------------------
-- Misma firma, mismo `security definer`, mismo `search_path`, mismo cerrojo,
-- misma autoridad de idempotencia (`public.avanzar_simulacion`), misma ventana,
-- mismos vuelos, maletas, escaneos, incidencias, contadores e identificadores.
-- Lo único que desaparece es el bloque que decidía la alerta con un hash y
-- creaba `caso_busqueda` + `alerta`, con sus dos cupos: esa decisión ya no es
-- del generador.
create or replace function public.avanzar_simulacion_generador(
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

    -- Incidencia de la maleta (la alerta la deriva public.detectar_alertas)
    v_incidencia_id text;
    v_reporte   timestamptz;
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
    -- que se informa en los dos campos heredados de §5.5. `alertas_generadas`
    -- se conserva en la respuesta aunque esta función ya no cree alertas: mide
    -- filas reales insertadas por la llamada y hoy vale siempre 0.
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
            --     generada se cierra cuando vence su antigüedad determinista.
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

                    -- 6d. Incidencia determinista: 3,2 % de las maletas (32 de
                    --     1000, calibrado sobre el 3,18 % de la semilla). Aquí
                    --     termina la operación que produce el generador: la
                    --     alerta, si corresponde, la deriva
                    --     public.detectar_alertas() del flujo de escaneos.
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
    'Única ruta de generación viva: delega el reloj de demostración en public.avanzar_simulacion y materializa como mucho 24 h de franjas de 5 minutos, marcando los huecos. No crea casos ni alertas: los deriva public.detectar_alertas().';

-- ---------------------------------------------------------------------------
-- 5. El detector: las alertas se derivan del flujo de eventos
-- ---------------------------------------------------------------------------
-- `security definer` con `search_path` fijo y la guarda de identidad de sesión
-- de la agenda (`public.sesion_confiable()`, la de 004): el detector escribe,
-- así que nunca corre con el login del API. `pg_advisory_xact_lock` serializa
-- dos corridas para que los cupos no se cuenten dos veces en paralelo.
create function public.detectar_alertas()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_sim_id         constant text := 'SIM-PILOTO-2026';
    -- Cupos de la cola: 3 ALTA y 6 ALTA+MEDIA abiertas como máximo.
    v_cupo_alta_cap  constant integer := 3;
    v_cupo_total_cap constant integer := 6;
    -- Umbrales de las dos reglas (justificación en api/datos/DETECTOR.md §5).
    v_umbral_carga   constant interval := interval '20 minutes';
    v_umbral_entrega constant interval := interval '100 minutes';

    v_reloj      timestamptz;
    v_dia        date;
    v_cupo_alta  integer;
    v_cupo_total integer;
    v_creados    integer := 0;
    v_omitidos   integer := 0;
    v_evaluados  integer := 0;

    v_candidato  record;
    v_ordinal    integer;
    v_caso_id    text;
    v_alerta_id  text;
    v_objetivo   text;
begin
    -- 1. Identidad de sesión confiable: el dueño de las migraciones, un
    --    superusuario o `service_role`; nunca `api_app`, `authenticator`, `anon`
    --    ni `authenticated` (§8). La guarda es la misma de la agenda.
    if not public.sesion_confiable() then
        raise exception 'el detector de alertas exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role derivan alertas.',
                  hint = 'El trabajo latam-detectar-alertas corre con la identidad confiable de pg_cron; el login del API nunca lo ejecuta.';
    end if;

    -- 2. Horizonte: el mayor de los dos relojes de la simulación, nunca now().
    --    Si no hay ninguno (simulación sin inicializar y sin ventana viva) el
    --    horizonte es -infinito y no se evalúa nada.
    v_reloj := greatest(
        (select reloj_utc from public.simulacion where simulacion_id = v_sim_id),
        coalesce(
            (select reloj_utc from public.generador_estado where simulacion_id = v_sim_id),
            '-infinity'::timestamptz
        )
    );

    if v_reloj is null or v_reloj = '-infinity'::timestamptz then
        return jsonb_build_object(
            'created', 0, 'skipped_by_cap', 0, 'evaluated', 0);
    end if;

    v_dia := (v_reloj at time zone 'UTC')::date;

    -- 3. Cerrojo del detector: dos corridas (cron y una manual) se serializan;
    --    los cupos se cuentan una vez por corrida y ninguna crea de más.
    perform pg_advisory_xact_lock(hashtext('latam.detector.alertas'), hashtext(v_sim_id));

    -- 4. Cupos: solo alertas generadas y abiertas. Una decisión CONFIRMADA o
    --    RECHAZADA cierra la alerta y libera cupo; EN_REVISION sigue abierta.
    select count(*) filter (where prioridad = 'ALTA'), count(*)
      into v_cupo_alta, v_cupo_total
      from public.alerta
     where origen_generacion = 'GENERADOR'
       and estado_alerta in ('PENDIENTE_REVISION', 'EN_REVISION');

    -- 5. Candidatos de las dos reglas, en orden determinista: ALTA primero, y
    --    dentro de cada prioridad por el instante en que la regla se cumplió y
    --    por maleta. Una maleta ya alertada para esa regla no es candidata: la
    --    deduplicación es por maleta y regla, no por maleta.
    for v_candidato in
        select candidato.*
          from (
            -- CARGA_SIN_ESCANEO · ALTA · 20 min.
            -- La maleta es de un vuelo GENERADOR del día UTC del horizonte, su
            -- último CHECKIN es T (≤ horizonte), no hay ninguna lectura
            -- CARGA_CONFIRMADA en o antes del horizonte y el horizonte ya pasó
            -- T + 20 min. El último nodo confirmado es la última lectura del
            -- aeropuerto de origen (el CHECKIN garantiza que existe).
            select 'ALTA'::text as prioridad,
                   'CARGA_SIN_ESCANEO'::text as tipo_alerta,
                   e.equipaje_id,
                   e.vuelo_id,
                   v.origen as aeropuerto,
                   chk.fecha_hora_utc + v_umbral_carga as fecha_umbral,
                   (
                       select ev.nodo_id
                         from public.evento_escaneo ev
                        where ev.equipaje_id = e.equipaje_id
                          and ev.aeropuerto = v.origen
                          and ev.fecha_hora_utc <= v_reloj
                        order by ev.fecha_hora_utc desc, ev.evento_id desc
                        limit 1
                   ) as ultimo_nodo
              from public.equipaje e
              join public.vuelo v on v.vuelo_id = e.vuelo_id
              join lateral (
                  select ev.fecha_hora_utc
                    from public.evento_escaneo ev
                   where ev.equipaje_id = e.equipaje_id
                     and ev.tipo_evento = 'CHECKIN'
                     and ev.fecha_hora_utc <= v_reloj
                   order by ev.fecha_hora_utc desc, ev.evento_id desc
                   limit 1
              ) chk on true
             where e.origen_generacion = 'GENERADOR'
               and v.origen_generacion = 'GENERADOR'
               and v.fecha_operacion = v_dia
               and chk.fecha_hora_utc + v_umbral_carga <= v_reloj
               and not exists (
                   select 1
                     from public.evento_escaneo c
                    where c.equipaje_id = e.equipaje_id
                      and c.tipo_evento = 'CARGA_CONFIRMADA'
                      and c.fecha_hora_utc <= v_reloj
               )
               and not exists (
                   select 1
                     from public.alerta a
                    where a.equipaje_id = e.equipaje_id
                      and a.tipo_alerta = 'CARGA_SIN_ESCANEO'
                      and a.origen_generacion = 'GENERADOR'
               )
            union all
            -- ENTREGA_NO_CONFIRMADA · MEDIA · 100 min.
            -- La llegada real del vuelo es ≤ horizonte − 100 min, la maleta no
            -- tiene ninguna lectura INGRESO_FAJA en o antes del horizonte y sí
            -- tiene al menos una lectura en el aeropuerto de destino: el caso
            -- ancla su último nodo confirmado ahí y nunca inventa una ubicación
            -- (§2: una maleta sin ninguna lectura en destino no se alerta
            -- todavía; ver api/datos/DETECTOR.md §6).
            select 'MEDIA'::text as prioridad,
                   'ENTREGA_NO_CONFIRMADA'::text as tipo_alerta,
                   e.equipaje_id,
                   e.vuelo_id,
                   v.destino as aeropuerto,
                   v.llegada_real_utc + v_umbral_entrega as fecha_umbral,
                   (
                       select ev.nodo_id
                         from public.evento_escaneo ev
                        where ev.equipaje_id = e.equipaje_id
                          and ev.aeropuerto = v.destino
                          and ev.fecha_hora_utc <= v_reloj
                        order by ev.fecha_hora_utc desc, ev.evento_id desc
                        limit 1
                   ) as ultimo_nodo
              from public.equipaje e
              join public.vuelo v on v.vuelo_id = e.vuelo_id
             where e.origen_generacion = 'GENERADOR'
               and v.origen_generacion = 'GENERADOR'
               and v.llegada_real_utc + v_umbral_entrega <= v_reloj
               and not exists (
                   select 1
                     from public.evento_escaneo ing
                    where ing.equipaje_id = e.equipaje_id
                      and ing.tipo_evento = 'INGRESO_FAJA'
                      and ing.fecha_hora_utc <= v_reloj
               )
               and exists (
                   select 1
                     from public.evento_escaneo dest
                    where dest.equipaje_id = e.equipaje_id
                      and dest.aeropuerto = v.destino
                      and dest.fecha_hora_utc <= v_reloj
               )
               and not exists (
                   select 1
                     from public.alerta a
                    where a.equipaje_id = e.equipaje_id
                      and a.tipo_alerta = 'ENTREGA_NO_CONFIRMADA'
                      and a.origen_generacion = 'GENERADOR'
               )
          ) candidato
         order by candidato.prioridad, candidato.fecha_umbral,
                  candidato.equipaje_id, candidato.tipo_alerta
    loop
        v_evaluados := v_evaluados + 1;

        -- 6. Cupos: el de ALTA solo frena a las ALTA; el total frena a las dos.
        if v_cupo_total >= v_cupo_total_cap
           or (v_candidato.prioridad = 'ALTA' and v_cupo_alta >= v_cupo_alta_cap)
        then
            v_omitidos := v_omitidos + 1;
            continue;
        end if;

        -- 7. Destino de verificación (§2): el siguiente nodo del aeropuerto en
        --    orden de `nodo_id`, para no repetir el último nodo confirmado; si
        --    el aeropuerto tiene un solo nodo, se conserva ese. Determinista y
        --    sin hash: el mismo caso obtiene siempre el mismo objetivo.
        select n.nodo_id into v_objetivo
          from public.nodo n
         where n.aeropuerto = v_candidato.aeropuerto
           and n.nodo_id > v_candidato.ultimo_nodo
         order by n.nodo_id
         limit 1;

        if v_objetivo is null then
            select n.nodo_id into v_objetivo
              from public.nodo n
             where n.aeropuerto = v_candidato.aeropuerto
               and n.nodo_id <> v_candidato.ultimo_nodo
             order by n.nodo_id
             limit 1;
        end if;

        if v_objetivo is null then
            v_objetivo := v_candidato.ultimo_nodo;
        end if;

        -- 8. Identificadores reservados: caso y alerta comparten ordinal.
        v_ordinal := nextval('public.detector_caso_alerta_id_seq');
        v_caso_id := 'CAS-' || lpad((90000 + v_ordinal)::text, 5, '0');
        v_alerta_id := 'ALT-' || lpad((90000 + v_ordinal)::text, 5, '0');

        -- 9. Caso y alerta: los siete campos copiados son exactamente los del
        --    caso (FK compuesta de 003). `fecha_alerta_utc` es el instante en que
        --    la regla se cumplió (T + umbral), no el de la corrida: el mismo
        --    hecho produce la misma fecha aunque el cron llegue tarde.
        insert into public.caso_busqueda (
            caso_id, equipaje_id, vuelo_id, fecha_alerta_utc, aeropuerto,
            tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo,
            estado_caso, origen_generacion
        ) values (
            v_caso_id, v_candidato.equipaje_id, v_candidato.vuelo_id,
            v_candidato.fecha_umbral, v_candidato.aeropuerto,
            v_candidato.tipo_alerta, v_candidato.ultimo_nodo, v_objetivo,
            'PENDIENTE_VERIFICACION', 'GENERADOR'
        );

        insert into public.alerta (
            alerta_id, caso_id, equipaje_id, vuelo_id, fecha_alerta_utc,
            aeropuerto, tipo_alerta, ultimo_nodo_confirmado, nodo_objetivo,
            prioridad, estado_alerta, origen_alerta, origen_generacion
        ) values (
            v_alerta_id, v_caso_id, v_candidato.equipaje_id,
            v_candidato.vuelo_id, v_candidato.fecha_umbral,
            v_candidato.aeropuerto, v_candidato.tipo_alerta,
            v_candidato.ultimo_nodo, v_objetivo, v_candidato.prioridad,
            'PENDIENTE_REVISION', 'DETECTOR', 'GENERADOR'
        );

        v_creados := v_creados + 1;
        v_cupo_total := v_cupo_total + 1;
        if v_candidato.prioridad = 'ALTA' then
            v_cupo_alta := v_cupo_alta + 1;
        end if;
    end loop;

    -- `evaluated` = candidatos nuevos considerados; la identidad
    -- `evaluated = created + skipped_by_cap` se cumple siempre.
    return jsonb_build_object(
        'created', v_creados,
        'skipped_by_cap', v_omitidos,
        'evaluated', v_evaluados
    );
end;
$$;

comment on function public.detectar_alertas() is
    'Deriva las alertas del flujo de eventos (CARGA_SIN_ESCANEO ALTA a 20 min del check-in; ENTREGA_NO_CONFIRMADA MEDIA a 100 min de la llegada real), con horizonte en el mayor de los relojes de la simulación, deduplicación por maleta y regla y cupos de 3 ALTA / 6 ALTA+MEDIA abiertas. Exige identidad de sesión confiable.';

-- ---------------------------------------------------------------------------
-- 6. Tercer trabajo de pg_cron: latam-detectar-alertas
-- ---------------------------------------------------------------------------
-- Igual que `008_cron.sql` y `014_operador_asignacion.sql`: la migración **no
-- agenda nada**; instala la activación explícita, idempotente por nombre, con la
-- identidad confiable del planificador. Así una base sin semilla no arranca un
-- trabajo rojo cada cinco minutos y reaplicar la migración no duplica agendas.
create function public.activar_cron_deteccion()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_sim_id          constant text := 'SIM-PILOTO-2026';
    v_trabajo         constant text := 'latam-detectar-alertas';
    -- Cada cinco minutos, desfasado del generador (`*/5`, minutos 0) y del
    -- despacho (`1-59/5`, minutos 1): los trabajos del mismo minuto corren en
    -- paralelo y sin orden garantizado. El detector lee lo que el generador ya
    -- confirmó y deja la cola lista para el despacho siguiente.
    v_agenda_pactada  constant text := '2-59/5 * * * *';
    -- La única sentencia agendada: la misma función del detector, sin lógica
    -- propia ni argumentos.
    v_comando_pactado constant text := 'select public.detectar_alertas()';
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
    --    del proceso web (§8). Se comprueba antes de agendar para que un rechazo
    --    no deje trabajo, cerrojo ni estado.
    if not public.sesion_confiable() then
        raise exception 'la activación de la agenda del detector exige una identidad de sesión confiable'
            using errcode = '42501',
                  detail = 'Solo el rol de migraciones (dueño), un superusuario o service_role agendan el detector.',
                  hint = 'Nunca ejecutes la activación con el login compartido del API (authenticator/api_app).';
    end if;

    -- 2. El planificador, la guarda de identidad de `008` y el detector tienen
    --    que existir aquí; sin ellos no se agenda nada.
    if to_regclass('cron.job') is null then
        raise exception 'pg_cron no está instalado en esta base'
            using errcode = 'LAT06',
                  detail = 'La agenda del detector necesita el esquema cron de pg_cron en la base actual.',
                  hint = 'Habilita pg_cron en el proyecto y aplica esta migración en la base de cron.database_name.';
    end if;
    if to_regprocedure('public.cron_identidad_confiable(text)') is null then
        raise exception 'falta public.cron_identidad_confiable(text) de 008_cron.sql'
            using errcode = 'LAT06',
                  detail = 'La activación reutiliza la guarda de identidad de la agenda existente; no la duplica.',
                  hint = 'Aplica 008_cron.sql antes de activar latam-detectar-alertas.';
    end if;
    if to_regprocedure('public.detectar_alertas()') is null then
        raise exception 'falta public.detectar_alertas() de 015_detector_alertas.sql'
            using errcode = 'LAT06',
                  detail = 'La agenda llama al detector; no tiene lógica propia.',
                  hint = 'Aplica 015_detector_alertas.sql antes de activar el trabajo.';
    end if;

    -- 3. Nada se agenda sin una simulación ya inicializada: el detector no debe
    --    correr sobre una base vacía ni sobre una semilla a medio cargar.
    if not exists (
        select 1 from public.simulacion where simulacion_id = v_sim_id
    ) then
        raise exception 'la simulación % no está inicializada', v_sim_id
            using errcode = 'LAT03',
                  detail = 'La agenda del detector solo se activa después de cargar la semilla e inicializar el reloj.',
                  hint = 'Ejecuta public.inicializar_simulacion() y vuelve a activar.';
    end if;

    -- 4. Cerrojo de agenda propio: no compite con el del generador ni con el
    --    del despacho; serializa dos activaciones simultáneas de este trabajo.
    perform pg_advisory_xact_lock(hashtext('latam.cron.deteccion'));

    select count(*) into v_previos from cron.job where jobname = v_trabajo;

    -- 5. Alta idempotente por nombre: repetir actualiza el mismo trabajo y
    --    devuelve el mismo jobid; nunca duplica. Los otros dos trabajos no se
    --    tocan.
    v_jobid := cron.schedule(v_trabajo, v_agenda_pactada, v_comando_pactado);

    -- 6. Verificación defensiva: un solo trabajo con esa agenda, ese comando,
    --    esa base y una identidad confiable. Cualquier desvío revierte la
    --    activación entera; las agendas ajenas quedan intactas.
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
        raise exception 'el trabajo del detector quedó con una identidad no confiable: %', v_usuario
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
                  detail = 'La agenda del detector es cada cinco minutos UTC, desfasada dos minutos del generador, y el comando llama a public.detectar_alertas().',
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
        'funcion', 'public.detectar_alertas',
        'comando', v_comando_leido
    );
end;
$$;

comment on function public.activar_cron_deteccion() is
    'Activa (o actualiza) el tercer trabajo, latam-detectar-alertas, con identidad confiable, agenda 2-59/5 * * * * y la entrada public.detectar_alertas(); exige la simulación inicializada (LAT03) y no duplica trabajos ni toca las otras dos agendas.';

-- ---------------------------------------------------------------------------
-- 7. ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- Igual que 002, 003, 004, 008, 010 y 014: se revoca sobre estos objetos
-- concretos, sin tocar los `ALTER DEFAULT PRIVILEGES` (afectarían objetos
-- ajenos). `api_app` no detecta ni agenda: solo el planificador confiable.
revoke all on sequence public.detector_caso_alerta_id_seq from public;
revoke all on sequence public.detector_caso_alerta_id_seq from api_app;

revoke all on function public.detectar_alertas() from public;
revoke all on function public.detectar_alertas() from api_app;
revoke all on function public.activar_cron_deteccion() from public;
revoke all on function public.activar_cron_deteccion() from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on sequence public.detector_caso_alerta_id_seq from %I', v_rol);
        execute format(
            'revoke all on function public.detectar_alertas() from %I', v_rol);
        execute format(
            'revoke all on function public.activar_cron_deteccion() from %I', v_rol);
    end loop;
end
$$;

-- Cron (§7.4): el planificador y el importador corren con service_role, que es
-- una identidad de sesión confiable para public.sesion_confiable().
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.detectar_alertas() to service_role;
        grant execute on function public.activar_cron_deteccion() to service_role;
    end if;
end
$$;

commit;
