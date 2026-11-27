-- 009_consulta_fuente_opcional.sql · fuente nula en los segmentos sin cita
-- (T12 · S3·S8 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §5.2 (porción `segmentos[]` de la respuesta mixta y sus
-- catálogos), §6.2 (respuesta mixta y guardas de canal: «sin cita» en las
-- guardas y en «Actualización pendiente»), §4.2 (identificadores y fechas) y
-- §4.4, donde `Segmento.fuente` es `{ … } | null` y `ConsultaCopiloto.consulta_id`
-- es **obligatorio**.
--
-- Problema que corrige. `006_consultas.sql` exige que **cada** segmento de la
-- instantánea traiga una fuente `ESCANEO` o `DOCUMENTO`. §6.2 ordena publicar
-- **sin cita** tres respuestas legítimas:
--
--   · las guardas de canal (`FUERA_DE_ALCANCE` con mensaje de pasajeros),
--   · la respuesta «un equipaje por consulta» y la que pide más detalle
--     (`ACLARACION`),
--   · el estado sin lecturas al corte, cuyo título es «Actualización pendiente»
--     y cuyo mensaje no afirma pérdida.
--
-- La composición commiteada (`app/servicios/copiloto_estado.py` y
-- `app/servicios/copiloto.py`) ya las produce con `fuente: null`, así que el
-- registro en línea las rechazaba con `22023` y la ruta las publicaba con
-- `consulta_id: null`, en contra de §4.4/§5.2.
--
-- Alcance exacto de este reemplazo. **Solo** cambia la condición de
-- nulabilidad de `segmentos[].fuente`; todo lo demás del validador queda
-- idéntico a `006`:
--
--   · `fuente: null` se admite **únicamente** cuando el segmento es
--     `ACLARACION` o cuando es `ESTADO` con el título **exacto**
--     «Actualización pendiente» (la constante que publica
--     `app/servicios/copiloto_estado.py`). Cualquier otra variante —otra
--     capitalización, sin tilde, con espacios de borde o con texto añadido— no
--     coincide y se rechaza: no hay coincidencia difusa ni `ilike`.
--   · `ESTADO` con lectura confirmada, `PROCEDIMIENTO` y `ATENCION_HUMANA`
--     siguen exigiendo fuente **estructurada**: objeto con exactamente `tipo`,
--     `id`, `referencia` y `url`, `tipo` en `ESCANEO`/`DOCUMENTO` y `id` con la
--     forma de su tipo (§4.2: `EVT-#######` o `DOC-###`).
--   · La clave `fuente` sigue siendo obligatoria: `null` es un valor admitido
--     donde §6.2 lo pide, **no** una clave que se pueda omitir. Las tres listas
--     blancas (datos, segmento y fuente) siguen siendo exactas: ninguna clave
--     de más ni de menos.
--   · Se conservan las cotas de `006`: 1 a 4 segmentos, `titulo` ≤ 200,
--     `mensaje` ≤ 1200, `referencia` ≤ 200 y `url` ≤ 500 con esquema
--     `http(s)`; `url` sigue siendo la única clave opcional de la fuente.
--   · No se toca `registrar_consulta`, ni las tablas, ni la secuencia, ni
--     `consulta_texto_seguro`: la autorización, la identidad desde los claims,
--     el corte efectivo, el alcance de fila del equipaje, la atomicidad y la
--     idempotencia de `006` quedan intactas.
--
-- Por qué `009`: la rebanada se aplica **después** de las migraciones
-- commiteadas `001_esquema.sql`, `002_rls.sql`, `003_alerta.sql` y
-- `006_consultas.sql`. No lee ni crea objetos de `004_simulacion.sql`,
-- `005_puntaje_riesgo.sql`, `007_publicacion_riesgo.sql` ni `008_cron.sql`: es
-- independiente de esas unidades y la prueba lo comprueba.
--
-- Migración aditiva y repetible. `create or replace function` conserva el
-- dueño y el ACL del objeto existente y solo cambia su cuerpo; el
-- `comment on` y las revocaciones explícitas son idempotentes, así que aplicar
-- el archivo dos veces deja el mismo estado. Las revocaciones se repiten aquí
-- —sobre este único objeto— para que el archivo no dependa de que `006` las
-- haya ejecutado antes: una función nueva nace con `EXECUTE` para `PUBLIC`, y
-- eso no se puede heredar de una migración que, por lo que sea, no está.
--
-- La carga histórica de `consultas.csv` no pasa por este validador (la hace el
-- importador, T04) y no cambia: la instantánea solo se escribe en el registro
-- en línea de `consulta_idempotencia`.
--
-- Se aplica una sola vez por base, en una única transacción.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 \
--     -f api/migraciones/009_consulta_fuente_opcional.sql

begin;

-- ---------------------------------------------------------------------------
-- Validador de forma de la instantánea, con la fuente nula de §6.2
-- ---------------------------------------------------------------------------
-- Comprueba **forma**, no inocuidad: listas blancas exactas de claves en los
-- tres niveles que publica §5.2, los enums soportados, los tipos y las
-- combinaciones de nulo admitidas, los formatos de identificador de §4.2 y
-- cotas de longitud y de cantidad. Que la forma sea válida no demuestra que el
-- texto libre esté libre de datos personales: los títulos, mensajes y
-- referencias los genera el servidor a partir de plantillas y citas, y el
-- adaptador nunca vuelca la pregunta del pasajero en ellos.
create or replace function public.consulta_snapshot_seguro(p_snapshot jsonb)
returns boolean
language plpgsql
immutable
set search_path = pg_catalog
as $$
declare
    -- `datos` de §5.2 sin los dos campos que fija `registrar_consulta`.
    c_datos    constant text[] := array[
        'intencion', 'corte_utc', 'requiere_humano', 'segmentos', 'modo'
    ];
    c_segmento constant text[] := array['tipo', 'titulo', 'mensaje', 'fuente'];
    c_fuente   constant text[] := array['tipo', 'id', 'referencia', 'url'];
    -- Título **exacto** del `ESTADO` sin lecturas al corte (§6.2). Es la
    -- constante `TITULO_ACTUALIZACION_PENDIENTE` de
    -- `app/servicios/copiloto_estado.py`; la comparación es sensible a
    -- mayúsculas, tildes y espacios, nunca difusa.
    c_pendiente constant text := 'Actualización pendiente';
    v_segmento  jsonb;
    v_tipo      text;
    v_fuente    jsonb;
begin
    if p_snapshot is null or jsonb_typeof(p_snapshot) <> 'object' then
        return false;
    end if;

    -- Nivel 1: exactamente los cinco campos de §5.2.
    if not (p_snapshot ?& c_datos)
       or (p_snapshot - c_datos) <> '{}'::jsonb
    then
        return false;
    end if;

    if jsonb_typeof(p_snapshot -> 'intencion') <> 'string'
       or (p_snapshot ->> 'intencion') not in (
           'ESTADO', 'PROCEDIMIENTO', 'MIXTA', 'ACLARACION', 'FUERA_DE_ALCANCE'
       )
    then
        return false;
    end if;

    if jsonb_typeof(p_snapshot -> 'modo') <> 'string'
       or (p_snapshot ->> 'modo') not in (
           'ESTRUCTURADO', 'RESPALDO_ESTRUCTURADO', 'CLASIFICADOR_EXTERNO'
       )
    then
        return false;
    end if;

    if jsonb_typeof(p_snapshot -> 'requiere_humano') <> 'boolean' then
        return false;
    end if;

    -- §4.2: fecha ISO-8601 UTC con sufijo `Z` y precisión de segundos.
    if jsonb_typeof(p_snapshot -> 'corte_utc') <> 'string'
       or (p_snapshot ->> 'corte_utc') !~
          '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
    then
        return false;
    end if;

    if jsonb_typeof(p_snapshot -> 'segmentos') <> 'array' then
        return false;
    end if;

    -- Una respuesta mixta combina estado, procedimiento y una atención humana;
    -- cuatro es el techo que cubre el contrato sin abrir un campo ilimitado.
    if jsonb_array_length(p_snapshot -> 'segmentos') not between 1 and 4 then
        return false;
    end if;

    for v_segmento in
        select valor
          from jsonb_array_elements(p_snapshot -> 'segmentos') as valor
    loop
        -- Nivel 2: exactamente tipo, titulo, mensaje y fuente. `fuente` sigue
        -- siendo obligatoria como clave: donde §6.2 no cita, su valor es
        -- `null` (abajo), no una clave ausente.
        if jsonb_typeof(v_segmento) <> 'object'
           or not (v_segmento ?& c_segmento)
           or (v_segmento - c_segmento) <> '{}'::jsonb
        then
            return false;
        end if;

        v_tipo := v_segmento ->> 'tipo';

        if jsonb_typeof(v_segmento -> 'tipo') <> 'string'
           or v_tipo not in (
               'ESTADO', 'PROCEDIMIENTO', 'ACLARACION', 'ATENCION_HUMANA'
           )
        then
            return false;
        end if;

        if not public.consulta_texto_seguro(v_segmento -> 'titulo', 200)
           or not public.consulta_texto_seguro(v_segmento -> 'mensaje', 1200)
        then
            return false;
        end if;

        v_fuente := v_segmento -> 'fuente';

        -- La lista blanca de arriba ya exige la clave: aquí `v_fuente` nunca es
        -- SQL `null`, solo JSON `null` o un valor. La guarda es defensiva.
        if v_fuente is null then
            return false;
        end if;

        -- `fuente: null` (§6.2): solo donde la respuesta viaja **sin cita**.
        if jsonb_typeof(v_fuente) = 'null' then
            if v_tipo = 'ACLARACION' then
                -- Guardas de canal (`FUERA_DE_ALCANCE` con mensaje de
                -- pasajeros), «un equipaje por consulta» y «más detalle».
                continue;
            end if;

            if v_tipo = 'ESTADO'
               and (v_segmento ->> 'titulo') = c_pendiente
            then
                -- Estado sin lecturas al corte: no hay registro que citar y el
                -- mensaje no afirma pérdida.
                continue;
            end if;

            -- `PROCEDIMIENTO`, `ATENCION_HUMANA` y el `ESTADO` con lectura
            -- confirmada conservan su fuente estructurada.
            return false;
        end if;

        -- Nivel 3: exactamente tipo, id, referencia y url; `url` es la única
        -- clave que admite `null`.
        if jsonb_typeof(v_fuente) <> 'object'
           or not (v_fuente ?& c_fuente)
           or (v_fuente - c_fuente) <> '{}'::jsonb
        then
            return false;
        end if;

        -- El identificador debe corresponder a su tipo (§4.2): un escaneo cita
        -- EVT-####### y un documento cita DOC-###.
        case v_fuente ->> 'tipo'
            when 'ESCANEO' then
                if v_fuente ->> 'id' is null
                   or (v_fuente ->> 'id') !~ '^EVT-[0-9]{7}$'
                then
                    return false;
                end if;
            when 'DOCUMENTO' then
                if v_fuente ->> 'id' is null
                   or (v_fuente ->> 'id') !~ '^DOC-[0-9]{3}$'
                then
                    return false;
                end if;
            else
                return false;
        end case;

        if not public.consulta_texto_seguro(v_fuente -> 'referencia', 200) then
            return false;
        end if;

        if jsonb_typeof(v_fuente -> 'url') <> 'null' then
            if jsonb_typeof(v_fuente -> 'url') <> 'string'
               or (v_fuente ->> 'url') !~ '^https?://'
               or length(v_fuente ->> 'url') > 500
            then
                return false;
            end if;
        end if;
    end loop;

    return true;
end;
$$;

comment on function public.consulta_snapshot_seguro(jsonb) is
    'Valida la forma del datos de §5.2 (listas blancas, enums, tipos, formatos y cotas). Desde 009, segmentos[].fuente admite null solo en ACLARACION y en el ESTADO «Actualización pendiente» de §6.2; el resto exige fuente estructurada. No demuestra que el texto libre esté libre de datos personales.';

-- ---------------------------------------------------------------------------
-- ACL explícita del objeto reemplazado
-- ---------------------------------------------------------------------------
-- `create or replace` conserva el ACL de una función existente, pero una
-- función nueva nace con `EXECUTE` para `PUBLIC`. Se repiten las revocaciones
-- —solo sobre este objeto— para que el archivo sea autosuficiente y repetible
-- sin depender de que `006` ya las haya aplicado. No se tocan los default ACL
-- ni ningún objeto de otra unidad.
revoke all on function public.consulta_snapshot_seguro(jsonb) from public;
revoke all on function public.consulta_snapshot_seguro(jsonb) from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on function public.consulta_snapshot_seguro(jsonb) from %I',
            v_rol);
    end loop;
end
$$;

commit;
