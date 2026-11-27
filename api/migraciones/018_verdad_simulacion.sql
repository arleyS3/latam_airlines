-- 018_verdad_simulacion.sql · el generador escribe la verdad de lo que fabrica
-- (S1 · T2 de odd/tasks/huecos-pendientes.md)
--
-- Norma: `AGENT.md` §2 (la ausencia de un escaneo no es una pérdida: solo se
-- afirma «no hay lectura confirmada al corte») y §7.4 (una sola función para el
-- manual y el cron, una transacción por avance, `pg_advisory_xact_lock`).
-- Contrato operativo: `api/datos/GENERADOR.md` §14.
--
-- Problema que resuelve. `interno.verdad_simulacion` existe desde
-- `001_esquema.sql:314` y nunca se llenaba: no hay `verdad_simulacion.csv` en
-- `datasets/`, ningún cargador la escribe y las únicas filas eran el canario de
-- `api/pruebas/generador_db/`. Sin verdad, de las alertas que deriva
-- `public.detectar_alertas()` solo se puede decir que existen, nunca si
-- corresponden a una incidencia simulada real o a un falso positivo.
--
-- Decisión 1 · dónde vive el cambio. Esta migración **reemplaza** la función de
-- generación en vez de editar `015_detector_alertas.sql`, que a su vez reemplazó
-- la de `010_generador.sql`. Las dos son migraciones ya aplicadas en un
-- despliegue vivo (`015` está aplicada en la base del piloto): editarlas en su
-- sitio no las vuelve a ejecutar, así que la base seguiría con un generador que
-- no escribe verdad mientras el archivo afirmaría lo contrario. Una migración
-- nueva se aplica y **sí** corre. La función se reemplaza con la misma firma, de
-- modo que el manual (`api/app/db/simulacion.py`), el cron de `008_cron.sql` y
-- la agenda del detector siguen llamando a la misma entrada: el diff respecto de
-- `015` es **solo** el bloque de la verdad (paso 6e) y el reinicio de
-- `v_incidencia_id`/`v_reporte` por maleta.
--
-- Decisión 2 · qué significa «verdad». La tabla tiene tres columnas
-- (`equipaje_id` como clave, `verdad jsonb` y `generado_en`) y no se toca: la
-- etiqueta es por maleta, que es la unidad que el generador fabrica, y `jsonb`
-- guarda exactamente lo que el generador decidió sin inventar campos con una
-- semántica que el generador no tenga. La forma escrita está documentada en
-- `api/datos/GENERADOR.md` §14: `fuente` (procedencia), `vuelo_id`, `origen`,
-- `destino`, `ciclo` (las seis lecturas del ciclo canónico, en orden, con
-- instante, nodo y aeropuerto) e `incidencia` (`null` o la incidencia fabricada
-- con su identificador, su tipo y su instante de reporte).
--
-- Decisión 3 · qué pasa con lo que ya se fabricó antes de esta migración. La
-- base del piloto generó con `015`, así que al aplicar `018` sus maletas ya
-- existen y nadie las etiquetó: la verdad no puede quedar vacía para ellas, y
-- fallar cerrado dejaría la migración inaplicable en la base viva. Esta
-- migración **rellena** la verdad de las maletas `GENERADOR` que no la tengan, a
-- partir de los hechos guardados (`public.equipaje`, `public.vuelo`,
-- `public.evento_escaneo` y `public.incidencia`), y marca esas filas con
-- `fuente = 'RECONSTRUCCION'` para no confundirlas nunca con las que el
-- generador registró en vivo (`fuente = 'GENERADOR'`). Las dos clases no son
-- equivalentes: el registro vivo es un diario de fabricación escrito en la misma
-- transacción que el hecho; la reconstrucción es una **lectura** de los hechos
-- guardados y solo puede ser tan correcta como esos hechos, y no conoce el
-- instante de fabricación. `api/datos/GENERADOR.md` §14.1 fija el alcance y el
-- coste de esa diferencia.
--
-- La verdad se escribe **dentro de la transacción que fabrica el hecho** y desde
-- las mismas variables con las que el generador inserta el vuelo, el ciclo y la
-- incidencia; no hay un cargador que la re-derive después ni un trigger que la
-- observe. Si la transacción revierte no quedan hechos sin verdad ni verdad sin
-- hecho, y una maleta sin incidencia fabricada declara `incidencia: null` en
-- lugar de heredar la de la maleta anterior. El único camino que puede quedar
-- sin recorrer es el de una maleta insertada **a mano** con la marca
-- `GENERADOR`: no hay clave foránea de la verdad a `public.equipaje`, así que
-- «no hay verdad sin hecho» está garantizado por el camino y no por el esquema.
--
-- Advertencia para el futuro: cualquier migración posterior que reemplace
-- `public.avanzar_simulacion_generador(...)` tiene que conservar el bloque 6e, o
-- la verdad deja de escribirse en silencio. `api/pruebas/generador_db/` lo
-- comprueba (una verdad por maleta fabricada y acuerdo con los hechos).
--
-- Se aplica una sola vez por base, **después de `015_detector_alertas.sql`**, en
-- una única transacción. No crea tablas, columnas ni índices (ni siquiera para el
-- backfill: es un `insert … select`): reaplicarla es seguro, solo reemplaza la
-- función, repite el relleno idempotente y las concesiones. No depende de
-- `016_nombre_zona.sql`, que no toca la generación.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/018_verdad_simulacion.sql

begin;

-- ---------------------------------------------------------------------------
-- 0. Prerrequisitos: la tabla de la verdad y la función que se reemplaza. Se
--    falla cerrado **antes** de crear nada.
-- ---------------------------------------------------------------------------
do $$
begin
    if to_regclass('interno.verdad_simulacion') is null then
        raise exception 'falta interno.verdad_simulacion'
            using errcode = 'LAT06',
                  detail = 'La verdad del simulador se escribe en interno.verdad_simulacion, de 001_esquema.sql.',
                  hint = 'Aplica 001_esquema.sql antes de 018_verdad_simulacion.sql.';
    end if;

    if to_regprocedure(
           'public.avanzar_simulacion_generador(integer, text, text, text, '
           'timestamptz, timestamptz)'
       ) is null
       or to_regprocedure('public.detectar_alertas()') is null then
        raise exception 'falta la entrada de generación de 015_detector_alertas.sql'
            using errcode = 'LAT06',
                  detail = 'Esta migración reemplaza la función que instala 015 (generación sin casos ni alertas); reemplazarla en una base sin 015 devolvería la decisión de alertas al generador.',
                  hint = 'Aplica 010_generador.sql y después 015_detector_alertas.sql antes de esta migración.';
    end if;
end
$$;

-- ---------------------------------------------------------------------------
-- 1. La generación escribe la verdad de cada maleta que fabrica
-- ---------------------------------------------------------------------------
-- Cuerpo de `015_detector_alertas.sql` sin cambios salvo el bloque 6e (la
-- verdad) y el reinicio de la incidencia por maleta. Igual que en `010` y `015`:
-- misma firma, mismo `security definer`, mismo `search_path`, mismo cerrojo,
-- misma autoridad de idempotencia (`public.avanzar_simulacion`), misma ventana,
-- mismos vuelos, maletas, escaneos, incidencias, contadores e identificadores,
-- y ninguna creación de `caso_busqueda` ni `alerta`.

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
                    --     Las dos variables se reinician por maleta: son del
                    --     bloque y una maleta sin incidencia no debe heredar la
                    --     de la anterior en la verdad del paso 6e.
                    v_incidencia_id := null;
                    v_reporte := null;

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

                    -- 6e. Verdad del simulador: lo que esta maleta fabricó, en
                    --     la misma transacción y desde las mismas variables que
                    --     acaban de insertar el vuelo, el ciclo y la incidencia.
                    --     Es una etiqueta por maleta, no una segunda copia de
                    --     los hechos: se escribe una vez, cuando se fabrica, y
                    --     no se re-deriva después. `on conflict do nothing`
                    --     porque una franja no se materializa dos veces y,
                    --     sobre todo, porque la verdad de una fila que ya
                    --     existía (la semilla, un canario) nunca se pisa.
                    --     Los instantes se formatean en UTC para que el jsonb no
                    --     dependa del `TimeZone` de la sesión.
                    insert into interno.verdad_simulacion (equipaje_id, verdad)
                    values (
                        v_equipaje_id,
                        jsonb_build_object(
                            'fuente',   'GENERADOR',
                            'vuelo_id', v_vuelo_id,
                            'origen',   v_origen,
                            'destino',  v_destino,
                            'ciclo', (
                                select jsonb_agg(jsonb_build_object(
                                           'tipo_evento',  v_tipos[i],
                                           'instante_utc', to_char(
                                               v_instantes[i] at time zone 'UTC',
                                               'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                                           'nodo_id',      v_nodos[i],
                                           'aeropuerto',   case when i <= 3
                                                                then v_origen
                                                                else v_destino end)
                                       order by i)
                                  from generate_subscripts(v_tipos, 1) as i
                            ),
                            'incidencia', case
                                when v_incidencia_id is null then 'null'::jsonb
                                else jsonb_build_object(
                                         'incidencia_id', v_incidencia_id,
                                         'tipo_incidencia', 'NO_ENTREGADO_EN_PLAZO',
                                         'fecha_reporte_utc', to_char(
                                             v_reporte at time zone 'UTC',
                                             'YYYY-MM-DD"T"HH24:MI:SS"Z"'))
                            end
                        )
                    )
                    on conflict (equipaje_id) do nothing;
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
    'Única ruta de generación viva: delega el reloj de demostración en public.avanzar_simulacion y materializa como mucho 24 h de franjas de 5 minutos, marcando los huecos. No crea casos ni alertas: los deriva public.detectar_alertas(). Escribe en interno.verdad_simulacion la etiqueta de cada maleta que fabrica (forma en api/datos/GENERADOR.md §14), en la misma transacción que el hecho.';

comment on column interno.verdad_simulacion.verdad is
    'Lo que el generador fabricó para la maleta: fuente (GENERADOR = registro vivo, RECONSTRUCCION = backfill de 018), vuelo_id, origen, destino, ciclo (seis lecturas canónicas con instante, nodo y aeropuerto) e incidencia (null o incidencia simulada). Escribe public.avanzar_simulacion_generador o el backfill de 018; responde si una alerta derivada corresponde a una incidencia simulada o es un falso positivo.';

-- ---------------------------------------------------------------------------
-- 2. Verdad de lo que ya se fabricó antes de esta migración (backfill)
-- ---------------------------------------------------------------------------
-- La base del piloto generó con `015`: al aplicar `018` sus maletas ya existen y
-- nadie las etiquetó. Esta sentencia las rotula leyendo los hechos guardados y
-- **solo** los hechos guardados:
--
--   · `vuelo_id` y los dos aeropuertos, del equipaje y de su vuelo;
--   · `ciclo`, de las filas de `public.evento_escaneo` de la maleta, ordenadas
--     por `(fecha_hora_utc, evento_id)` —el generador fabrica instantes
--     estrictamente crecientes, así que la lectura reproduce el orden canónico;
--     una maleta con menos de seis lecturas reconstruye las que hay—;
--   · `incidencia`, de la fila de `public.incidencia` marcada `GENERADOR`, o
--     `null` cuando no hay ninguna.
--
-- Lo que **no** puede conocer queda fuera, no se inventa: no sabe el instante de
-- fabricación (no hay campo para él y `generado_en` pasa a ser el instante de
-- esta fila, no el del hecho), no distingue «nunca se fabricó una incidencia» de
-- «se borró después» (ambos se leen como `null`) y no distingue el orden de
-- fabricación del orden almacenado. Por eso la fila se marca
-- `fuente = 'RECONSTRUCCION'`: es una lectura de los hechos, no un diario de
-- fabricación, y vale exactamente lo que valgan `evento_escaneo` e `incidencia`.
--
-- Es idempotente y no pisa nada: `on conflict (equipaje_id) do nothing` respeta
-- la verdad que el generador ya escribió en vivo, la de la semilla y el canario
-- de las pruebas. En una base sin operación previa selecciona cero filas.
insert into interno.verdad_simulacion (equipaje_id, verdad)
select e.equipaje_id,
       jsonb_build_object(
           'fuente',   'RECONSTRUCCION',
           'vuelo_id', e.vuelo_id,
           'origen',   v.origen,
           'destino',  v.destino,
           'ciclo', coalesce(
               (select jsonb_agg(jsonb_build_object(
                           'tipo_evento',  ev.tipo_evento,
                           'instante_utc', to_char(
                               ev.fecha_hora_utc at time zone 'UTC',
                               'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                           'nodo_id',      ev.nodo_id,
                           'aeropuerto',   ev.aeropuerto)
                       order by ev.fecha_hora_utc, ev.evento_id)
                  from public.evento_escaneo ev
                 where ev.equipaje_id = e.equipaje_id),
               '[]'::jsonb),
           'incidencia', coalesce(
               (select jsonb_build_object(
                           'incidencia_id',   i.incidencia_id,
                           'tipo_incidencia', i.tipo_incidencia,
                           'fecha_reporte_utc', to_char(
                               i.fecha_reporte_utc at time zone 'UTC',
                               'YYYY-MM-DD"T"HH24:MI:SS"Z"'))
                  from public.incidencia i
                 where i.equipaje_id = e.equipaje_id
                   and i.origen_generacion = 'GENERADOR'
                 order by i.incidencia_id
                 limit 1),
               'null'::jsonb)
       )
  from public.equipaje e
  join public.vuelo v on v.vuelo_id = e.vuelo_id
 where e.origen_generacion = 'GENERADOR'
on conflict (equipaje_id) do nothing;

-- ---------------------------------------------------------------------------
-- 3. ACL explícita y mínimo privilegio (el objeto conserva su identidad al
--    reemplazarse, así que los privilegios se repiten para no depender de ello)
-- ---------------------------------------------------------------------------
-- Igual que 002, 003, 004, 010 y 015: se revoca sobre este objeto concreto, sin
-- tocar los `ALTER DEFAULT PRIVILEGES` (afectarían objetos ajenos). El API puede
-- ejecutar la entrada de generación con contexto de operador y nunca escribir
-- `interno.verdad_simulacion`: el esquema `interno` sigue revocado para
-- `api_app` desde `001_esquema.sql` y esta migración no lo reabre.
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
            'revoke all on function public.avanzar_simulacion_generador('
            'integer, text, text, text, timestamptz, timestamptz) from %I', v_rol);
    end loop;
end
$$;

grant execute on function public.avanzar_simulacion_generador(
    integer, text, text, text, timestamptz, timestamptz) to api_app;

do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        grant execute on function public.avanzar_simulacion_generador(
            integer, text, text, text, timestamptz, timestamptz) to service_role;
    end if;
end
$$;

commit;
