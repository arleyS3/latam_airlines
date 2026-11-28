-- 019_riesgo_simulacion.sql · el puntaje vivo de la simulación, distinguido de
-- la procedencia offline y visible al operador (S2 · T3 de
-- odd/tasks/simulacion-svm.md)
--
-- Norma: `AGENT.md` §6.1 (variante `riesgo` con las seis claves y corte en
-- ISO-8601 UTC; `supera_umbral` informa, no decide), §7.1 (tabla
-- `puntaje_riesgo` por par exacto) y §8 (RLS activa, API con `api_app`, mínimo
-- privilegio, alcance por rol y aeropuerto).
--
-- Problema que resuelve. `005`/`007` modelan **solo** el lote offline: la
-- procedencia permitida es `LOTE_OFFLINE`, la partición es `prueba` (held-out) y
-- el lector acotado exige exactamente ese par. Las maletas que fabrica el
-- generador no pertenecen a ninguna partición del CSV histórico, así que no
-- tienen un lugar honesto donde persistir su margen ni forma de mostrarlo en el
-- panel. Esta migración **no reescribe** `005` ni `007`: los reemplaza donde
-- hace falta y deja el contrato offline intacto.
--
-- 1. Procedencia explícita, dos pares cerrados
--
--    `public.puntaje_riesgo` conserva sus columnas y sus restricciones y ahora
--    distingue dos identidades de fila, sin admitir mezclas (23514):
--
--      · `(LOTE_OFFLINE, prueba)`   · lote offline de `005`, sin cambios;
--      · `(SIMULACION_VIVO, vivo)`  · margen calculado en vivo para una maleta
--        del generador.
--
--    `particion = 'vivo'` **no** es una partición de entrenamiento ni de
--    prueba: es la marca de que la fila no pertenece al lote histórico. Por eso
--    queda fuera de `public.metricas_modelo` (`012` exige `prueba` y
--    `LOTE_OFFLINE` para auditar) y no se puede confundir con una medición
--    held-out. `supera_umbral` sigue siendo informativo: esta migración no
--    ordena ni decide alertas.
--
-- 2. Reloj observado de la simulación
--
--    `public.reloj_simulacion_generador()` devuelve el mayor `reloj_utc` de
--    `public.generador_estado` (`010`), es decir, la última franja que el
--    generador materializó. Es el instante **observado** de la simulación: no
--    se usa `now()` para decidir elegibilidad porque las filas de una franja ya
--    existen en la base antes de que su instante histórico sea observable.
--    Mientras no haya ningún generador inicializado devuelve `NULL` y no hay
--    candidatos.
--
-- 3. Única lectura de candidatos: `public.candidatos_puntaje_simulacion`
--
--    Es la **única** forma en que el trabajo periódico ve maletas. Devuelve,
--    como mucho `p_limite` (1…500), las maletas `GENERADOR` de vuelos
--    `GENERADOR` cuyo corte (`salida_programada_utc − 20 min`, el mismo del
--    modelo de `api/ml/inferir_simulacion.py`) ya fue alcanzado por el reloj de
--    la simulación, que todavía no tienen puntaje y que tienen al menos un
--    escaneo `CONFIRMADO` en o antes del corte. El manifiesto y los escaneos
--    viajan como `jsonb`: solo los campos observados que el modelo consume, y
--    **solo** las lecturas con `fecha_hora_utc <= corte`. Una lectura posterior
--    al corte no se devuelve, así que no puede colarse en la proyección.
--
--    Las maletas sin escaneo al corte (`NO_ELEGIBLE` del contrato de
--    inferencia) no son candidatas: el contrato de características exige al
--    menos un escaneo confirmado y no se imputa. Como el corte es fijo y un
--    escaneo posterior nunca entra, esa exclusión es **terminal** y no se
--    reintenta: no consume el límite ni puede dejar sin avance a las elegibles.
--    El orden es determinista (`salida_programada_utc`, `equipaje_id`) y una
--    maleta ya puntuada deja de aparecer, de modo que cada corrida acotada
--    avanza.
--
--    Un defecto **de fila** (la base la considera elegible pero la proyección
--    del modelo no puede construir sus características) sí podría llenar el
--    límite en cada corrida y estrellar el avance. Por eso el trabajo la
--    **cuarentena** en `public.puntaje_simulacion_cuarentena` con un motivo de
--    catálogo cerrado y una fecha de revisión; el selector excluye las
--    cuarentenas vigentes y vuelve a ofrecer la fila cuando vence la espera
--    (15 min, 30 min, 1 h… con tope de 24 h). La cuarentena no es un puntaje:
--    la fila sigue sin fila en `puntaje_riesgo` y el publicador borra la
--    cuarentena si el puntaje llega a publicarse. Una caída de base o un fallo
--    de seguridad **no** se cuarentenan: abortan la corrida con código `3`.
--
-- 4. Única escritura del puntaje vivo: `public.publicar_puntaje_simulacion`
--
--    Acepta **solo** el par, el margen, el umbral y la versión del modelo; no
--    hay parámetro de instante, de procedencia ni de partición. La base:
--
--      · exige identidad de sesión confiable (`public.sesion_confiable()` de
--        `004`: dueño de las migraciones, superusuario o `service_role`; un
--        `session_user` del API falla con `42501`);
--      · valida identificadores, margen y umbral finitos y el formato de
--        versión de `005` (`22023`), sin escribir nada si algo falla;
--      · exige que la maleta y el vuelo sean `GENERADOR` (`23503`) y deriva
--        `corte_utc` del vuelo: el llamador no lo elige;
--      · exige que el reloj de la simulación y el reloj real hayan alcanzado el
--        corte (`23514`), de modo que `disponible_desde >= corte_utc` (005) se
--        cumpla sin fabricar disponibilidad;
--      · si no hay escaneo confirmado al corte devuelve `NO_ELEGIBLE` sin
--        escribir; si el par ya tiene una fila viva devuelve `YA_PUBLICADO` y
--        si tiene una fila de otra procedencia devuelve `AJENO` (no la toca);
--      · inserta con `SIMULACION_VIVO`/`vivo`, `modelo` del catálogo y
--        `ON CONFLICT (equipaje_id, vuelo_id) DO NOTHING`: repetir la corrida o
--        competir con otra réplica no duplica ni reescribe (append-only de 005).
--
--    `disponible_desde` y `txid_insercion` siguen fijándose por los disparadores
--    de `005` y `007`; el publicador no los declara.
--
-- 5. Única evidencia de publicación viva: `public.confirmar_publicacion_simulacion`
--
--    Registrar el puntaje no es publicarlo. La evidencia de `007` exige una
--    fila observada desde **otra** transacción de nivel superior y fija
--    `observado_en` con `clock_timestamp()`. Esta función recibe solo el par,
--    exige que la fila sea viva (`SIMULACION_VIVO`) y registra la evidencia con
--    `ON CONFLICT DO NOTHING`: un instante real, del servidor, una sola vez por
--    par. `public.publicaciones_puntaje_simulacion_pendientes(p_limite)` lista
--    las filas vivas a las que les falta evidencia, para que una corrida
--    posterior repare una confirmación interrumpida sin duplicar nada.
--
-- 6. Lectura del panel: `public.riesgo_publicado_alerta` (reemplazo)
--
--    La función que ya usa `api/app/db/rampa.py` conserva **todas** sus guardas
--    offline y agrega la rama viva con las mismas condiciones:
--
--      · rol exactamente `operador` y aeropuerto propio del catálogo;
--      · alerta existente, del aeropuerto del operador y visible al corte de la
--        transacción (`seguridad.corte_utc()`);
--      · par exacto `(equipaje_id, vuelo_id)` entre alerta y puntaje;
--      · `corte_utc <= fecha_alerta_utc` y `observado_en <= fecha_alerta_utc`,
--        inclusivos;
--      · prueba de transacción y evidencia de la **misma** inserción.
--
--    La única diferencia es el catálogo de procedencia: `(LOTE_OFFLINE,
--    prueba)` o `(SIMULACION_VIVO, vivo)`. La forma devuelta es la misma
--    variante de seis claves de §5.4. Para las alertas anteriores a la
--    publicación —incluidas las `ALTA` que el detector emite antes del corte del
--    modelo— la condición `observado_en <= fecha_alerta_utc` no se cumple y el
--    panel sigue en `disponible: false`: **no se retrofecha** ningún resultado.
--    `pasajero`, `presentador`, roles fuera del catálogo, `user_metadata` y
--    aeropuertos inválidos siguen recibiendo `NULL`: no hay oráculo de
--    existencia ni canal nuevo.
--
-- 7. ACL y terceros
--
--    Las cinco funciones que se conceden y el reemplazo del lector son `SECURITY
--    DEFINER` con `search_path = pg_catalog`: el trabajo periódico solo necesita
--    `EXECUTE`, no privilegios de tabla sobre `equipaje`, `vuelo`,
--    `evento_escaneo`, `generador_estado`, `puntaje_riesgo`, la evidencia ni la
--    cuarentena. `api_app` no recibe nada nuevo (ni tabla ni función) y conserva
--    solo su `EXECUTE` del lector. `anon` y `authenticated` no reciben nada.
--    `service_role` recibe `EXECUTE` sobre las cinco funciones de publicación y
--    ningún privilegio de tabla sobre la cuarentena; conserva la
--    lectura/escritura de las tablas que le dieron `005`/`007`. La cuarentena,
--    además, tiene RLS activa y sin políticas: cualquier acceso de tabla de un
--    rol no dueño falla cerrado. Las revocaciones son explícitas sobre estos
--    objetos: los default ACL y los grants ajenos quedan intactos.
--
-- Esta migración **no** lee ni escribe `interno.verdad_simulacion`: la etiqueta
-- de la simulación no es un predictor. Tampoco toca `metricas_modelo` (`012`),
-- los routers, el panel web ni la ruta de pasajeros: el aislamiento es por
-- procedencia (catálogo cerrado) y por las guardas del lector.
--
-- Se aplica una sola vez por base, después de `003`, `004`, `005`, `007` y
-- `010` (reloj del generador), en una única transacción. Reaplicarla es seguro:
-- usa `create or replace`, `drop constraint if exists` y las concesiones son
-- idempotentes. Orden de despliegue mientras `aplicar_esquema.sh` no incluya
-- esta migración (T1 está pendiente): después de `017_documento_conocimiento`,
-- con el mismo rol confiable (`APLICAR_DSN`), y luego arranque del trabajo de
-- `api/ml`; ver `api/datos/DESPLIEGUE.md`.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/019_riesgo_simulacion.sql

begin;

-- ---------------------------------------------------------------------------
-- 0. Prerrequisitos: se falla cerrado antes de cambiar nada.
-- ---------------------------------------------------------------------------
do $$
begin
    if to_regclass('public.puntaje_riesgo') is null
       or to_regclass('public.publicacion_puntaje_riesgo') is null then
        raise exception 'faltan las tablas del puntaje y su evidencia'
            using errcode = 'LAT06',
                  detail = 'Esta migración amplía la procedencia de public.puntaje_riesgo (005) y usa la evidencia de 007.',
                  hint = 'Aplica 005_puntaje_riesgo.sql y 007_publicacion_riesgo.sql antes de 019_riesgo_simulacion.sql.';
    end if;

    if to_regprocedure('public.riesgo_publicado_alerta(text)') is null
       or to_regprocedure('public.sesion_confiable()') is null then
        raise exception 'faltan el lector acotado o la identidad de sesión confiable'
            using errcode = 'LAT06',
                  detail = 'El lector de 007 y public.sesion_confiable() de 004 son la base del publicador vivo.',
                  hint = 'Aplica 004_simulacion.sql y 007_publicacion_riesgo.sql antes de 019_riesgo_simulacion.sql.';
    end if;

    if to_regclass('public.equipaje') is null
       or to_regclass('public.evento_escaneo') is null
       or to_regclass('public.generador_estado') is null then
        raise exception 'falta la operación viva del generador'
            using errcode = 'LAT06',
                  detail = 'El candidato se lee de equipaje y evento_escaneo, con el reloj de public.generador_estado (010).',
                  hint = 'Aplica 001_esquema.sql, 003_alerta.sql, 004_simulacion.sql y 010_generador.sql antes de 019_riesgo_simulacion.sql.';
    end if;
end
$$;

-- ---------------------------------------------------------------------------
-- 1. Procedencia explícita: dos pares cerrados, sin mezclas
-- ---------------------------------------------------------------------------
alter table public.puntaje_riesgo
    drop constraint if exists puntaje_riesgo_procedencia_catalogo;
alter table public.puntaje_riesgo
    add constraint puntaje_riesgo_procedencia_catalogo check (
        procedencia in ('LOTE_OFFLINE', 'SIMULACION_VIVO')
    );

-- La partición de prueba era la única admitida por 005. Ahora el par completo
-- identifica la procedencia: una fila offline sigue siendo `prueba` y una viva
-- es `vivo`, que no es una partición del lote histórico.
alter table public.puntaje_riesgo
    drop constraint if exists puntaje_riesgo_particion_prueba;
alter table public.puntaje_riesgo
    drop constraint if exists puntaje_riesgo_procedencia_particion;
alter table public.puntaje_riesgo
    add constraint puntaje_riesgo_procedencia_particion check (
        (procedencia = 'LOTE_OFFLINE' and particion = 'prueba')
        or (procedencia = 'SIMULACION_VIVO' and particion = 'vivo')
    );

comment on column public.puntaje_riesgo.procedencia is
    'Ruta que produjo la fila: LOTE_OFFLINE (lote histórico, 005) o SIMULACION_VIVO (margen en vivo de una maleta del generador, 019).';
comment on column public.puntaje_riesgo.particion is
    'prueba (held-out del lote offline, comparable con el umbral publicado) o vivo (predicción de la simulación; nunca entra en metricas_modelo).';
comment on table public.puntaje_riesgo is
    'Evidencia del margen SVM por (equipaje_id, vuelo_id): lote offline (prueba) o predicción viva de la simulación (vivo). Append-only; api_app no tiene acceso.';

-- ---------------------------------------------------------------------------
-- 2. Reloj observado de la simulación
-- ---------------------------------------------------------------------------
create or replace function public.reloj_simulacion_generador()
returns timestamptz
language sql
stable
security definer
set search_path = pg_catalog
as $$
    -- El mayor reloj materializado es el instante observado de la operación
    -- viva. `NULL` sin generador: no hay candidatos, no se inventa un reloj.
    select max(g.reloj_utc) from public.generador_estado g
$$;

comment on function public.reloj_simulacion_generador() is
    'Instante observado de la simulación (mayor generador_estado.reloj_utc). NULL si no hay generador inicializado.';

revoke all on function public.reloj_simulacion_generador() from public;
revoke all on function public.reloj_simulacion_generador() from api_app;

-- ---------------------------------------------------------------------------
-- 3. Cuarentena acotada de filas con datos defectuosos
-- ---------------------------------------------------------------------------
-- Una fila que la base considera candidata pero cuya proyección falla no puede
-- ocupar el límite en **todas** las corridas: eso estrellaría el avance de las
-- demás (con un límite lleno de defectos, ninguna fila buena se alcanzaría
-- nunca). La cuarentena es estado **operativo**, no evidencia y no un puntaje:
-- guarda el par, el corte derivado, un motivo de catálogo cerrado, el número de
-- intentos y la próxima revisión. El selector excluye las cuarentenas vigentes
-- (`reintentar_desde > now()`) y vuelve a ofrecer la fila cuando vence la
-- espera; un fallo repetido extiende la espera con un tope de 24 h. Nunca se
-- marca una fila como puntuada: mientras no haya fila en `puntaje_riesgo`, la
-- maleta sigue sin puntaje, y si el puntaje se publica el publicador borra su
-- cuarentena.
create table if not exists public.puntaje_simulacion_cuarentena (
    equipaje_id       text        not null,
    vuelo_id          text        not null,
    -- Corte derivado del vuelo por la función, nunca declarado por el llamador.
    corte_utc         timestamptz not null,
    -- Motivo de catálogo cerrado: no se guarda el texto del error (podría
    -- arrastrar valores de la fila). El detalle saneado queda en el log.
    motivo            text        not null,
    intentos          integer     not null,
    ultimo_intento_en timestamptz not null,
    reintentar_desde  timestamptz not null,

    constraint puntaje_simulacion_cuarentena_pk primary key (equipaje_id, vuelo_id),
    constraint puntaje_simulacion_cuarentena_fk foreign key (equipaje_id, vuelo_id)
        references public.equipaje (equipaje_id, vuelo_id),
    constraint puntaje_simulacion_cuarentena_motivo check (
        motivo in ('PROYECCION_INVALIDA')
    ),
    constraint puntaje_simulacion_cuarentena_intentos check (
        intentos >= 1 and intentos <= 1000
    ),
    constraint puntaje_simulacion_cuarentena_ventana check (
        reintentar_desde > ultimo_intento_en
    )
);

comment on table public.puntaje_simulacion_cuarentena is
    'Cuarentena operativa de candidatos cuya proyección falla: los excluye del barrido hasta reintentar_desde (tope 24 h) y nunca sustituye una fila de puntaje. Sin acceso de api_app.';
comment on column public.puntaje_simulacion_cuarentena.motivo is
    'Motivo de catálogo cerrado (PROYECCION_INVALIDA); nunca el texto crudo del error.';
comment on column public.puntaje_simulacion_cuarentena.reintentar_desde is
    'Próxima revisión del candidato. Un fallo repetido extiende la espera con backoff exponencial acotado a 24 h.';

revoke all on public.puntaje_simulacion_cuarentena from public;
revoke all on public.puntaje_simulacion_cuarentena from api_app;

-- RLS activa y sin políticas: aunque un rol futuro recibiera un privilegio de
-- tabla, toda lectura o escritura directa fallaría cerrada. Las funciones
-- `security definer` de esta migración corren como dueñas de la tabla y siguen
-- operando; `api_app` no tiene ni privilegio ni política. Es la misma defensa
-- en profundidad de `005`/`007`.
alter table public.puntaje_simulacion_cuarentena enable row level security;

-- ---------------------------------------------------------------------------
-- 4. Candidatos: solo lo observado al corte y con avance estable
-- ---------------------------------------------------------------------------
create or replace function public.candidatos_puntaje_simulacion(
    p_limite integer default 100
)
returns table (
    equipaje_id text,
    vuelo_id    text,
    corte_utc   timestamptz,
    reloj_utc   timestamptz,
    equipaje    jsonb,
    vuelo       jsonb,
    escaneos    jsonb
)
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
begin
    if not public.sesion_confiable() then
        raise exception 'el barrido de candidatos exige una identidad de sesión confiable'
            using errcode = 'insufficient_privilege',
                  detail = 'Solo el dueño de las migraciones, un superusuario o service_role publican el puntaje vivo.';
    end if;

    if p_limite is null or p_limite < 1 or p_limite > 500 then
        raise exception 'el límite del barrido debe estar entre 1 y 500'
            using errcode = 'invalid_parameter_value';
    end if;

    return query
    with reloj as (
        select public.reloj_simulacion_generador() as ahora
    )
    select
        e.equipaje_id,
        e.vuelo_id,
        v.salida_programada_utc - interval '20 minutes' as corte_utc,
        reloj.ahora,
        jsonb_build_object(
            'equipaje_id', e.equipaje_id,
            'vuelo_id', e.vuelo_id,
            'fecha_checkin_utc', to_jsonb(e.fecha_checkin_utc),
            'peso_kg', to_jsonb(e.peso_kg),
            'tipo_equipaje', e.tipo_equipaje
        ) as equipaje,
        jsonb_build_object(
            'vuelo_id', v.vuelo_id,
            'salida_programada_utc', to_jsonb(v.salida_programada_utc),
            'fecha_operacion', to_jsonb(v.fecha_operacion),
            'cantidad_equipajes', v.cantidad_equipajes
        ) as vuelo,
        (
            select coalesce(
                jsonb_agg(
                    jsonb_build_object(
                        'tipo_evento', ev.tipo_evento,
                        'resultado_lectura', ev.resultado_lectura,
                        'fecha_hora_utc', to_jsonb(ev.fecha_hora_utc)
                    )
                    order by ev.fecha_hora_utc, ev.evento_id
                ),
                '[]'::jsonb
            )
              from public.evento_escaneo ev
             where ev.equipaje_id = e.equipaje_id
               and ev.vuelo_id = e.vuelo_id
               and ev.resultado_lectura = 'CONFIRMADO'
               -- Ninguna lectura posterior al corte entra en la proyección.
               and ev.fecha_hora_utc <= v.salida_programada_utc - interval '20 minutes'
        ) as escaneos
      from public.equipaje e
      join public.vuelo v
        on v.vuelo_id = e.vuelo_id
      -- La cuarentena se lee también para ordenar: una fila que ya falló y
      -- vuelve a estar disponible no debe desplazar a una que nunca se intentó.
      left join public.puntaje_simulacion_cuarentena q
        on q.equipaje_id = e.equipaje_id
       and q.vuelo_id = e.vuelo_id
      cross join reloj
     where e.origen_generacion = 'GENERADOR'
       and v.origen_generacion = 'GENERADOR'
       and reloj.ahora is not null
       -- El corte ya fue observado por la simulación (nunca se lee el futuro).
       and v.salida_programada_utc - interval '20 minutes' <= reloj.ahora
       and not exists (
           select 1
             from public.puntaje_riesgo p
            where p.equipaje_id = e.equipaje_id
              and p.vuelo_id = e.vuelo_id
       )
       and exists (
           select 1
             from public.evento_escaneo ev
            where ev.equipaje_id = e.equipaje_id
              and ev.vuelo_id = e.vuelo_id
              and ev.resultado_lectura = 'CONFIRMADO'
              and ev.fecha_hora_utc <= v.salida_programada_utc - interval '20 minutes'
       )
       -- Una cuarentena vigente libera el límite: la fila se reintenta cuando
       -- vence la espera, no en cada corrida. No hay estado de puntaje aquí.
       and (q.reintentar_desde is null or q.reintentar_desde <= now())
     order by (q.equipaje_id is null) desc, v.salida_programada_utc, e.equipaje_id
     limit p_limite;
end;
$$;

comment on function public.candidatos_puntaje_simulacion(integer) is
    'Única lectura de candidatos del puntaje vivo: maletas GENERADOR con corte alcanzado, sin puntaje, con escaneo CONFIRMADO al corte y sin cuarentena vigente. Devuelve manifiesto y escaneos observados (nunca posteriores), acotado por p_limite.';

revoke all on function public.candidatos_puntaje_simulacion(integer) from public;
revoke all on function public.candidatos_puntaje_simulacion(integer) from api_app;

-- ---------------------------------------------------------------------------
-- 5. Publicación del puntaje vivo (sin tiempos ni procedencia del llamador)
-- ---------------------------------------------------------------------------
create or replace function public.publicar_puntaje_simulacion(
    p_equipaje_id text,
    p_vuelo_id text,
    p_puntaje double precision,
    p_umbral double precision,
    p_version_modelo text
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    -- Catálogo cerrado de 005: un modelo nuevo exige una migración explícita.
    c_modelo      constant text := 'SVM-RBF-C0.1';
    c_procedencia constant text := 'SIMULACION_VIVO';
    c_particion   constant text := 'vivo';
    v_corte       timestamptz;
    v_reloj       timestamptz;
    v_procedencia text;
    v_filas       integer;
begin
    if not public.sesion_confiable() then
        raise exception 'la publicación viva exige una identidad de sesión confiable'
            using errcode = 'insufficient_privilege',
                  detail = 'Solo el dueño de las migraciones, un superusuario o service_role publican el puntaje vivo.';
    end if;

    if p_equipaje_id is null or not (
        p_equipaje_id ~ '^BAG-[0-9]{6}$' or p_equipaje_id ~ '^BAG-9[0-9]{12}$'
    ) then
        raise exception 'identificador de equipaje fuera de formato'
            using errcode = 'invalid_parameter_value';
    end if;

    if p_vuelo_id is null or not (
        p_vuelo_id ~ '^VUE-[0-9]{4}$' or p_vuelo_id ~ '^VUE-9[0-9]{10}$'
    ) then
        raise exception 'identificador de vuelo fuera de formato'
            using errcode = 'invalid_parameter_value';
    end if;

    if p_puntaje is null
       or p_puntaje = 'NaN'::double precision
       or p_puntaje = 'Infinity'::double precision
       or p_puntaje = '-Infinity'::double precision then
        raise exception 'el margen del modelo debe ser un número finito'
            using errcode = 'invalid_parameter_value';
    end if;

    if p_umbral is null
       or p_umbral = 'NaN'::double precision
       or p_umbral = 'Infinity'::double precision
       or p_umbral = '-Infinity'::double precision then
        raise exception 'el umbral del modelo debe ser un número finito'
            using errcode = 'invalid_parameter_value';
    end if;

    if p_version_modelo is null
       or p_version_modelo !~ '^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$' then
        raise exception 'la versión del modelo no cumple el formato de 005'
            using errcode = 'invalid_parameter_value';
    end if;

    -- Corte derivado por la base: el llamador no elige el instante.
    select v.salida_programada_utc - interval '20 minutes'
      into v_corte
      from public.equipaje e
      join public.vuelo v on v.vuelo_id = e.vuelo_id
     where e.equipaje_id = p_equipaje_id
       and e.vuelo_id = p_vuelo_id
       and e.origen_generacion = 'GENERADOR'
       and v.origen_generacion = 'GENERADOR';

    if not found then
        raise exception 'no hay una maleta y un vuelo del generador para el par publicado'
            using errcode = 'foreign_key_violation',
                  detail = 'El puntaje vivo solo se publica para la operación que fabrica public.avanzar_simulacion_generador.';
    end if;

    v_reloj := public.reloj_simulacion_generador();

    if v_reloj is null or v_reloj < v_corte then
        raise exception 'la simulación no alcanzó el corte del modelo'
            using errcode = 'check_violation',
                  detail = 'El puntaje vivo se publica en o después de salida_programada_utc - 20 min, según el reloj observado del generador.';
    end if;

    -- El reloj real (005: disponible_desde >= corte_utc) también debe haber
    -- llegado al corte; con el reloj del generador por detrás de now() esto ya
    -- se cumple, pero se declara explícito y falla cerrado si no.
    if clock_timestamp() < v_corte then
        raise exception 'la publicación precede al corte del modelo'
            using errcode = 'check_violation';
    end if;

    -- Sin escaneo confirmado al corte no se imputa: estado terminal, sin fila.
    if not exists (
        select 1
          from public.evento_escaneo ev
         where ev.equipaje_id = p_equipaje_id
           and ev.vuelo_id = p_vuelo_id
           and ev.resultado_lectura = 'CONFIRMADO'
           and ev.fecha_hora_utc <= v_corte
    ) then
        return jsonb_build_object(
            'estado', 'NO_ELEGIBLE',
            'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'motivo', 'sin escaneo confirmado al corte del modelo'
        );
    end if;

    -- Una fila existente no se corrige ni se reescribe (append-only de 005).
    select p.procedencia
      into v_procedencia
      from public.puntaje_riesgo p
     where p.equipaje_id = p_equipaje_id
       and p.vuelo_id = p_vuelo_id
       for update;

    if found then
        if v_procedencia = c_procedencia then
            -- La fila ya tiene puntaje: su cuarentena, si existía, es obsoleta.
            delete from public.puntaje_simulacion_cuarentena q
             where q.equipaje_id = p_equipaje_id
               and q.vuelo_id = p_vuelo_id;
            return jsonb_build_object('estado', 'YA_PUBLICADO',
                'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'));
        end if;
        return jsonb_build_object('estado', 'AJENO',
            'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'));
    end if;

    insert into public.puntaje_riesgo (
        equipaje_id, vuelo_id, puntaje, umbral, modelo, version_modelo,
        procedencia, particion, corte_utc
    ) values (
        p_equipaje_id, p_vuelo_id, p_puntaje, p_umbral, c_modelo,
        p_version_modelo, c_procedencia, c_particion, v_corte
    )
    on conflict (equipaje_id, vuelo_id) do nothing;

    get diagnostics v_filas = row_count;

    -- Carrera con otra réplica: la fila ganadora no se toca.
    if v_filas = 0 then
        select p.procedencia
          into v_procedencia
          from public.puntaje_riesgo p
         where p.equipaje_id = p_equipaje_id
           and p.vuelo_id = p_vuelo_id;
        if v_procedencia = c_procedencia then
            delete from public.puntaje_simulacion_cuarentena q
             where q.equipaje_id = p_equipaje_id
               and q.vuelo_id = p_vuelo_id;
            return jsonb_build_object('estado', 'YA_PUBLICADO',
                'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'));
        end if;
        return jsonb_build_object('estado', 'AJENO',
            'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'));
    end if;

    -- Puntaje nuevo: la fila deja de estar en cuarentena (si estaba).
    delete from public.puntaje_simulacion_cuarentena q
     where q.equipaje_id = p_equipaje_id
       and q.vuelo_id = p_vuelo_id;

    return jsonb_build_object(
        'estado', 'PUBLICADO',
        'corte_utc', to_char(v_corte at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    );
end;
$$;

comment on function public.publicar_puntaje_simulacion(text,text,double precision,double precision,text) is
    'Única escritura del margen vivo: deriva el corte del vuelo, fuerza SIMULACION_VIVO/vivo, exige reloj alcanzado y escaneo al corte, e inserta una vez por par (idempotente).';

revoke all on function public.publicar_puntaje_simulacion(text,text,double precision,double precision,text) from public;
revoke all on function public.publicar_puntaje_simulacion(text,text,double precision,double precision,text) from api_app;

-- ---------------------------------------------------------------------------
-- 5 bis. Cuarentena operativa: no confundir un defecto de fila con un puntaje
-- ---------------------------------------------------------------------------
create or replace function public.cuarentenar_puntaje_simulacion(
    p_equipaje_id text,
    p_vuelo_id text,
    p_motivo text
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    v_corte         timestamptz;
    v_ahora         timestamptz := clock_timestamp();
    v_intentos      integer;
    v_reintentar    timestamptz;
begin
    if not public.sesion_confiable() then
        raise exception 'la cuarentena exige una identidad de sesión confiable'
            using errcode = 'insufficient_privilege';
    end if;

    if p_equipaje_id is null or p_vuelo_id is null or p_motivo is null
       or p_motivo <> 'PROYECCION_INVALIDA' then
        raise exception 'la cuarentena exige el par y un motivo del catálogo'
            using errcode = 'invalid_parameter_value',
                  detail = 'El único motivo admitido hoy es PROYECCION_INVALIDA.';
    end if;

    -- Corte derivado del vuelo, igual que el publicador: el llamador no elige
    -- el instante ni la procedencia.
    select v.salida_programada_utc - interval '20 minutes'
      into v_corte
      from public.equipaje e
      join public.vuelo v on v.vuelo_id = e.vuelo_id
     where e.equipaje_id = p_equipaje_id
       and e.vuelo_id = p_vuelo_id
       and e.origen_generacion = 'GENERADOR'
       and v.origen_generacion = 'GENERADOR';

    if not found then
        raise exception 'no hay una maleta y un vuelo del generador para cuarentenar'
            using errcode = 'foreign_key_violation';
    end if;

    -- Si ya hay puntaje, la fila no está defectuosa para el barrido: se limpia
    -- cualquier cuarentena obsoleta y no se escribe una nueva.
    if exists (
        select 1
          from public.puntaje_riesgo p
         where p.equipaje_id = p_equipaje_id
           and p.vuelo_id = p_vuelo_id
    ) then
        delete from public.puntaje_simulacion_cuarentena q
         where q.equipaje_id = p_equipaje_id
           and q.vuelo_id = p_vuelo_id;
        return jsonb_build_object('estado', 'YA_PUNTUADO');
    end if;

    insert into public.puntaje_simulacion_cuarentena (
        equipaje_id, vuelo_id, corte_utc, motivo, intentos,
        ultimo_intento_en, reintentar_desde
    ) values (
        p_equipaje_id, p_vuelo_id, v_corte, p_motivo, 1,
        v_ahora, v_ahora + interval '15 minutes'
    )
    on conflict (equipaje_id, vuelo_id) do update
       set corte_utc = excluded.corte_utc,
           motivo = excluded.motivo,
           intentos = least(
               public.puntaje_simulacion_cuarentena.intentos + 1, 1000),
           ultimo_intento_en = excluded.ultimo_intento_en,
           -- Backoff 15 min, 30 min, 1 h, 2 h… con tope de 24 h. El
           -- exponente usa el intento **nuevo** (pre + 1): el primero ya se
           -- insertó con 15 min, así que el segundo debe esperar 30 min.
           reintentar_desde = excluded.ultimo_intento_en + least(
               interval '15 minutes'
                   * power(2, least(
                       public.puntaje_simulacion_cuarentena.intentos + 1, 10) - 1),
               interval '24 hours'
           )
    returning intentos, reintentar_desde
         into v_intentos, v_reintentar;

    return jsonb_build_object(
        'estado', 'CUARENTENADO',
        'intentos', v_intentos,
        'reintentar_desde', to_char(
            v_reintentar at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    );
end;
$$;

comment on function public.cuarentenar_puntaje_simulacion(text,text,text) is
    'Cuarentena operativa de una fila cuya proyección falló: motivo cerrado, corte derivado, backoff 15 min…24 h y sin marcar la fila como puntuada.';

revoke all on function public.cuarentenar_puntaje_simulacion(text,text,text) from public;
revoke all on function public.cuarentenar_puntaje_simulacion(text,text,text) from api_app;

-- ---------------------------------------------------------------------------
-- 6. Evidencia de publicación viva y su reparación acotada
-- ---------------------------------------------------------------------------
create or replace function public.confirmar_publicacion_simulacion(
    p_equipaje_id text,
    p_vuelo_id text
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    c_procedencia constant text := 'SIMULACION_VIVO';
    v_procedencia text;
    v_filas       integer;
begin
    if not public.sesion_confiable() then
        raise exception 'la evidencia viva exige una identidad de sesión confiable'
            using errcode = 'insufficient_privilege';
    end if;

    if p_equipaje_id is null or p_vuelo_id is null then
        raise exception 'la evidencia exige el par (equipaje, vuelo)'
            using errcode = 'invalid_parameter_value';
    end if;

    select p.procedencia
      into v_procedencia
      from public.puntaje_riesgo p
     where p.equipaje_id = p_equipaje_id
       and p.vuelo_id = p_vuelo_id
       for share;

    if not found then
        raise exception 'no hay puntaje vivo para el par confirmado'
            using errcode = 'foreign_key_violation';
    end if;

    if v_procedencia <> c_procedencia then
        raise exception 'la evidencia viva no se registra sobre una fila de otra procedencia'
            using errcode = 'check_violation';
    end if;

    -- El disparador de 007 fija `observado_en` con clock_timestamp() y exige que
    -- esta transacción sea distinta de la que insertó el puntaje. `ON CONFLICT`
    -- conserva la primera evidencia: un instante por par.
    insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id)
    values (p_equipaje_id, p_vuelo_id)
    on conflict (equipaje_id, vuelo_id) do nothing;

    get diagnostics v_filas = row_count;

    return jsonb_build_object(
        'estado', case when v_filas = 1 then 'EVIDENCIADA' else 'YA_EVIDENCIADA' end
    );
end;
$$;

comment on function public.confirmar_publicacion_simulacion(text,text) is
    'Única evidencia de publicación viva: exige una fila SIMULACION_VIVO y registra la observación del servidor una sola vez por par.';

revoke all on function public.confirmar_publicacion_simulacion(text,text) from public;
revoke all on function public.confirmar_publicacion_simulacion(text,text) from api_app;

create or replace function public.publicaciones_puntaje_simulacion_pendientes(
    p_limite integer default 100
)
returns table (
    equipaje_id text,
    vuelo_id    text,
    corte_utc   timestamptz
)
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
begin
    if not public.sesion_confiable() then
        raise exception 'la lista de evidencias pendientes exige una identidad de sesión confiable'
            using errcode = 'insufficient_privilege';
    end if;

    if p_limite is null or p_limite < 1 or p_limite > 500 then
        raise exception 'el límite de evidencias pendientes debe estar entre 1 y 500'
            using errcode = 'invalid_parameter_value';
    end if;

    -- Reparación acotada: una fila viva sin la evidencia de la **misma**
    -- inserción (txid). El orden es estable y no toca filas offline.
    return query
    select p.equipaje_id, p.vuelo_id, p.corte_utc
      from public.puntaje_riesgo p
     where p.procedencia = 'SIMULACION_VIVO'
       and p.particion = 'vivo'
       and not exists (
           select 1
             from public.publicacion_puntaje_riesgo pb
            where pb.equipaje_id = p.equipaje_id
              and pb.vuelo_id = p.vuelo_id
              and pb.txid_insercion_puntaje = p.txid_insercion
       )
     order by p.disponible_desde, p.equipaje_id
     limit p_limite;
end;
$$;

comment on function public.publicaciones_puntaje_simulacion_pendientes(integer) is
    'Filas vivas a las que les falta la evidencia observada de su inserción, para reparar una confirmación interrumpida sin duplicar.';

revoke all on function public.publicaciones_puntaje_simulacion_pendientes(integer) from public;
revoke all on function public.publicaciones_puntaje_simulacion_pendientes(integer) from api_app;

-- ---------------------------------------------------------------------------
-- 7. Lector del panel: mismas guardas, dos procedencias
-- ---------------------------------------------------------------------------
create or replace function public.riesgo_publicado_alerta(p_alerta_id text)
returns jsonb
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
declare
    -- Catálogo cerrado de la procedencia (§6.1). Un modelo nuevo exige una
    -- migración explícita, no un valor libre.
    c_modelo      constant text := 'SVM-RBF-C0.1';
    c_offline     constant text := 'LOTE_OFFLINE';
    c_prueba      constant text := 'prueba';
    c_viva        constant text := 'SIMULACION_VIVO';
    c_vivo        constant text := 'vivo';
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

    -- Par exacto, procedencia del catálogo (offline de 007 o viva de 019),
    -- prueba de transacción, corte de las variables y observación ya confirmada
    -- antes de la marca de la alerta. Las guardas no cambian entre ramas.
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
       and (
           (p.procedencia = c_offline and p.particion = c_prueba)
           or (p.procedencia = c_viva and p.particion = c_vivo)
       )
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
    'Única lectura del detalle de puntaje: por alerta autorizada, solo operador con aeropuerto propio y alerta visible al corte; exige par exacto, procedencia (offline o viva), prueba de transacción, corte y observación no posteriores a la alerta. Devuelve NULL en cualquier otro caso.';

revoke all on function public.riesgo_publicado_alerta(text) from public;
revoke all on function public.riesgo_publicado_alerta(text) from api_app;

-- ---------------------------------------------------------------------------
-- 8. ACL explícita: funciones para el publicador, nada nuevo para el API
-- ---------------------------------------------------------------------------
do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.puntaje_simulacion_cuarentena from %I', v_rol);
        execute format(
            'revoke all on function public.reloj_simulacion_generador(), '
            'public.candidatos_puntaje_simulacion(integer), '
            'public.publicar_puntaje_simulacion(text,text,double precision,double precision,text), '
            'public.confirmar_publicacion_simulacion(text,text), '
            'public.publicaciones_puntaje_simulacion_pendientes(integer), '
            'public.cuarentenar_puntaje_simulacion(text,text,text), '
            'public.riesgo_publicado_alerta(text) from %I', v_rol);
    end loop;
end
$$;

-- Publicador confiable (§8): ejecuta las cinco funciones de publicación. Sigue
-- sin ejecutar el lector, que es del API, y sin privilegios nuevos de tabla.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on function public.reloj_simulacion_generador() '
            'from service_role';
        -- La cuarentena no concede tabla: se entra por la función acotada.
        execute 'revoke all on public.puntaje_simulacion_cuarentena from service_role';
        execute 'grant execute on function '
            'public.candidatos_puntaje_simulacion(integer), '
            'public.publicar_puntaje_simulacion(text,text,double precision,double precision,text), '
            'public.confirmar_publicacion_simulacion(text,text), '
            'public.publicaciones_puntaje_simulacion_pendientes(integer), '
            'public.cuarentenar_puntaje_simulacion(text,text,text) '
            'to service_role';
        execute 'revoke all on function public.riesgo_publicado_alerta(text) from service_role';
    end if;
end
$$;

-- API (§8): la única capacidad se mantiene: ejecutar el lector acotado. No hay
-- privilegios de tabla ni consulta directa del puntaje para `api_app`.
grant execute on function public.riesgo_publicado_alerta(text) to api_app;

commit;
