-- 006_consultas.sql · almacenamiento de consultas del Copiloto con idempotencia
-- de transacción (T12 · S3·S5·S8 de odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §7.1 (tabla `consulta`, PK `consulta_id`, origen
-- `datasets/agentes/consultas.csv`), §7.3 (200 consultas: 100
-- `CONSULTA_ESTADO` y 100 `SEGUIMIENTO_ALERTA`), §2 (vocabulario controlado,
-- fechas UTC, un equipaje por consulta de pasajero), §4.2 (`Idempotency-Key`
-- obligatorio en `POST`, repetir devuelve el mismo `datos` con
-- `idempotente: true`), §5.2 (`datos` de la respuesta mixta), §8 (RLS activa en
-- todas las tablas de `public`, API con `api_app`, claims de `app_metadata`,
-- la pregunta cruda nunca se registra) y §7.4 (el patrón de idempotencia por
-- alcance + clave que ya usa la simulación).
--
-- Alcance de esta migración: la tabla histórica `consulta`, el registro de
-- idempotencia de las consultas **en línea** y una única función `security
-- definer` que autoriza, reclama la clave y escribe la consulta en la
-- **misma** transacción. No hay router, ni adaptador `app/`, ni importador: la
-- carga histórica de `consultas.csv` sigue siendo del importador (T04) y la
-- ruta `POST /api/v1/copiloto/consultas` es la costura que consume este
-- contrato.
--
-- Por qué `006`: la rebanada se aplica **después** de las migraciones
-- commiteadas `001_esquema.sql`, `002_rls.sql` y `003_alerta.sql`.
-- `004_simulacion.sql` y `005_puntaje_riesgo.sql` son unidades separadas y no
-- son prerrequisito de esta: aquí no se leen ni se crean sus objetos.
--
-- Forma histórica exacta. `consultas.csv` trae estas ocho columnas, en este
-- orden, y aquí se conservan tal cual (§4.2: los nombres son los del CSV y el
-- contrato):
--
--   consulta_id · equipaje_id · fecha_hora_utc · tipo_consulta · canal ·
--   alerta_id · estado_atencion · requiere_humano
--
-- Nulabilidad observada en el CSV (comprobada en solo lectura, 200 filas):
--
--   · `alerta_id` es la **única** columna opcional: vacía en las 100
--     `CONSULTA_ESTADO` y presente en las 100 `SEGUIMIENTO_ALERTA`, siempre con
--     el equipaje de la alerta (0 discrepancias).
--   · `tipo_consulta` y `alerta_id` son mutuamente coherentes en las 200
--     filas, así que esa correspondencia se fija como `CHECK`: una consulta de
--     estado no arrastra una alerta y un seguimiento siempre la informa.
--   · `requiere_humano` es booleano no nulo y `estado_atencion` texto no nulo.
--     En el CSV `estado_atencion` solo vale `PENDIENTE`, pero **no** es
--     vocabulario controlado de §2: no se cierra el catálogo (la atención
--     posterior cambiará ese valor) y no se acopla a `requiere_humano`, que en
--     el CSV correlaciona con el tipo solo por cómo se generó la semilla.
--
-- Idempotencia en línea: el alcance es `(principal verificado, recurso, clave)`.
--
--   · El **principal** no llega por parámetro: sale de `seguridad.uid()`, es
--     decir, del `sub` de los claims que el router fija por transacción (§8).
--     Una cabecera sin verificar no identifica a nadie, así que la función no
--     la acepta ni la deduce.
--   · El **recurso** es una constante de la función (`copiloto.consultas`):
--     el llamador no puede reutilizar la misma clave en otro recurso por
--     error, y la tabla rechaza cualquier otro valor.
--   · La **clave** se normaliza como en `app/contrato/idempotencia.py`:
--     se recortan espacios y tabuladores y se pasa a minúsculas; las formas
--     que el contrato no publica (sin guiones, `{…}`, `urn:uuid:…`) se
--     rechazan en vez de normalizarse en silencio.
--   · La **huella** es el SHA-256 hexadecimal del cuerpo normalizado de la
--     petición; la calcula la ruta (`idempotencia.py`) porque el cuerpo
--     contiene la pregunta y la pregunta **no se almacena**. Aquí solo se
--     valida su forma; el almacén nunca recibe el cuerpo.
--   · La **instantánea** es el `datos` de §5.2 sin `consulta_id` ni
--     `idempotente` —los fija esta función—: un objeto con exactamente
--     `intencion`, `corte_utc`, `requiere_humano`, `segmentos` y `modo`. Se
--     valida su **forma**: listas blancas exactas en los tres niveles
--     (`datos` → `segmentos[]` → `segmentos[].fuente`), enums de §5.2, tipos,
--     combinaciones de nulo (`url` es la única opcional), identificadores de
--     §4.2 (`EVT-#######`, `DOC-###`) y cotas de longitud y de cantidad.
--     Esa validación **no demuestra** que el texto libre esté libre de datos
--     personales: los títulos, mensajes y referencias los genera el adaptador
--     con plantillas y citas del servidor, y nunca vuelca la pregunta cruda.
--
-- Autorización de fila (§8): antes de reclamar la clave —y también en la
-- repetición— la función exige `seguridad.equipaje_visible(p_equipaje_id)`, la
-- misma guarda que evalúan las políticas de `002_rls.sql`: pasajero sobre su
-- equipaje y operador sobre el que tiene escaneo o caso en su aeropuerto. La
-- negativa es **uniforme** (`42501`, un solo mensaje) para "no existe" y "no es
-- tuyo", y no hay ninguna consulta de existencia privilegiada: la guarda
-- devuelve solo un booleano.
--
-- Corte efectivo: la autorización y la instantánea comparten **un** instante.
-- El adaptador fija `request.corte_utc` por transacción; la función exige que
-- esté presente, que no sea futuro, que coincida con el valor que recorta
-- `seguridad.corte_utc()` y que `datos.corte_utc` declare ese mismo instante.
-- Así una respuesta que representa un corte anterior nunca se autoriza con el
-- `now()` más permisivo por defecto. El instante de registro
-- (`fecha_hora_utc`) es el reloj del servidor salvo que el adaptador aporte uno
-- del pasado; uno futuro se rechaza. La carga histórica de `consultas.csv` no
-- pasa por esta función, así que conserva sus fechas.
--
-- Atomicidad: el reclamo de la clave y la fila de `consulta` se escriben en la
-- transacción del llamador y se confirman juntos. La FK del reclamo a la
-- consulta es `deferrable initially deferred` para que el reclamo pueda
-- insertarse antes de la fila y la comprobación ocurra al confirmar. Si la
-- escritura de la consulta falla, la sentencia se revierte y la clave queda
-- libre: el fallo **no se cachea**. Si la transacción se confirma sin la
-- consulta, la FK diferida rechaza el commit.
--
-- Serialización y secuencia: no hace falta un cerrojo explícito. La función
-- busca primero el reclamo aceptado, así que una repetición o un conflicto
-- **no piden un número nuevo** a `consulta_numero_seq` ni escriben. Solo la
-- primera escritura de una clave toma `nextval` y usa
-- `insert … on conflict do nothing`, que bloquea a la petición simultánea
-- hasta que la primera confirma; la que pierde relee la instantánea ya
-- confirmada y deja su número como hueco (los identificadores son opacos y no
-- se reutilizan).
--
-- Códigos propios (el router los traduce al catálogo de §4.3 y **nunca**
-- reenvía el texto del motor al cliente):
--
--   28000 sin identidad verificable en la transacción (NO_AUTENTICADO)
--   42501 rol fuera de la matriz de §8 o equipaje fuera de su alcance de fila
--         (SIN_PERMISO)
--   22023 carga inválida: clave, huella, tipo, canal, alerta, forma de la
--         instantánea, corte ausente/futuro/desigual o fecha de registro
--         futura (PETICION_INVALIDA)
--   LAT01 misma clave con otra huella (CONFLICTO_IDEMPOTENCIA, 409)
--   40001 la carrera de idempotencia no encontró el reclamo (reintento)
--         23503/23514 de las FK y CHECK al insertar (PETICION_INVALIDA)
--
-- Ningún mensaje de error repite el contenido recibido: un `raise` viaja al
-- log del servidor y al cliente.
--
-- Se aplica una sola vez por base, en una única transacción.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/006_consultas.sql

begin;

-- ---------------------------------------------------------------------------
-- Clave entrante de la alerta: los campos que la consulta copia de ella
-- ---------------------------------------------------------------------------
-- `alerta_id` ya es único por PK, así que esta clave no añade unicidad de
-- negocio: existe para que `consulta` pueda declarar una FK compuesta contra
-- `(alerta_id, equipaje_id)` y una consulta no pueda seguir la alerta de otro
-- equipaje. Es el mismo patrón de `003_alerta.sql` con `caso_busqueda`.
alter table public.alerta
    add constraint alerta_clave_consulta_unico unique (alerta_id, equipaje_id);

comment on constraint alerta_clave_consulta_unico on public.alerta is
    'Clave entrante de consulta: permite la FK compuesta que ata el seguimiento al equipaje de su alerta.';

-- ---------------------------------------------------------------------------
-- Secuencia de las consultas en línea
-- ---------------------------------------------------------------------------
-- Las 200 consultas históricas de `consultas.csv` ocupan `CON-00001`…
-- `CON-00200`. Las consultas en línea toman su identificador de este bloque
-- reservado (`90001`…), de modo que una importación histórica posterior —o
-- fuera de orden— nunca colisiona con una consulta ya registrada: §4.2 solo
-- exige la forma `CON-\d{5}`, no un rango concreto.
create sequence public.consulta_numero_seq
    as integer
    start with 90001
    minvalue 90001
    maxvalue 99999
    no cycle;

comment on sequence public.consulta_numero_seq is
    'Bloque reservado (CON-90001…) para las consultas en línea; no colisiona con las 200 históricas. Solo la usa public.registrar_consulta.';

-- ---------------------------------------------------------------------------
-- consulta (datasets/agentes/consultas.csv)
-- ---------------------------------------------------------------------------
create table public.consulta (
    consulta_id     text        not null,
    equipaje_id     text        not null,
    fecha_hora_utc  timestamptz not null,
    tipo_consulta   text        not null,
    canal           text        not null,
    alerta_id       text,
    estado_atencion text        not null,
    requiere_humano boolean     not null,
    constraint consulta_pk primary key (consulta_id),
    constraint consulta_id_formato check (consulta_id ~ '^CON-[0-9]{5}$'),
    constraint consulta_equipaje_fk foreign key (equipaje_id)
        references public.equipaje (equipaje_id),
    -- El seguimiento de una alerta pertenece al equipaje de esa alerta. Con
    -- `alerta_id` nulo la FK no se comprueba (MATCH SIMPLE), que es justo lo
    -- que necesita una `CONSULTA_ESTADO`.
    constraint consulta_alerta_equipaje_fk foreign key (alerta_id, equipaje_id)
        references public.alerta (alerta_id, equipaje_id),
    -- §2: vocabulario controlado de `tipo_consulta` y `canal`.
    constraint consulta_tipo_catalogo check (tipo_consulta in (
        'CONSULTA_ESTADO',
        'SEGUIMIENTO_ALERTA'
    )),
    constraint consulta_canal_catalogo check (canal in ('APP', 'WEB')),
    -- Correspondencia observada y verificable en las 200 filas del CSV: la
    -- consulta de estado no informa alerta y el seguimiento siempre la informa.
    constraint consulta_alerta_coherente check (
        (tipo_consulta = 'SEGUIMIENTO_ALERTA') = (alerta_id is not null)
    ),
    constraint consulta_estado_atencion_no_vacio check (estado_atencion <> '')
);

comment on table public.consulta is
    'Consultas del Copiloto (200 históricas). Ocho columnas del CSV; alerta_id solo en SEGUIMIENTO_ALERTA. Sin pregunta ni datos personales.';
comment on column public.consulta.consulta_id is
    'CON-00001…CON-00200 históricas; CON-90001… para las consultas en línea.';
comment on column public.consulta.alerta_id is
    'Alerta seguida (obligatoria en SEGUIMIENTO_ALERTA, nula en CONSULTA_ESTADO) y del mismo equipaje.';
comment on column public.consulta.estado_atencion is
    'Estado de la atención. No es vocabulario controlado de §2: en el CSV solo vale PENDIENTE, pero la atención posterior lo cambia.';
comment on column public.consulta.requiere_humano is
    'Deriva de la intención de la respuesta (§5.2); no se acopla al tipo de consulta.';

-- Consultas por equipaje, más recientes primero (lectura histórica futura).
create index consulta_equipaje_fecha_idx
    on public.consulta (equipaje_id, fecha_hora_utc desc);

-- ---------------------------------------------------------------------------
-- consulta_idempotencia: reclamo de la clave y respuesta segura
-- ---------------------------------------------------------------------------
create table public.consulta_idempotencia (
    principal_id       uuid        not null,
    recurso            text        not null,
    clave_idempotencia text        not null,
    huella_sha256      text        not null,
    consulta_id        text        not null,
    respuesta          jsonb       not null,
    creado_en          timestamptz not null default now(),
    -- El alcance completo es la clave: la misma clave de dos principales, o de
    -- dos recursos, son registros distintos.
    constraint consulta_idempotencia_pk primary key (
        principal_id, recurso, clave_idempotencia
    ),
    constraint consulta_idempotencia_consulta_unico unique (consulta_id),
    -- Diferida: el reclamo se inserta antes que su consulta, en la misma
    -- transacción, y la comprobación ocurre al confirmar. Así una transacción
    -- que reclama y no escribe la consulta no puede confirmarse.
    constraint consulta_idempotencia_consulta_fk foreign key (consulta_id)
        references public.consulta (consulta_id)
        deferrable initially deferred,
    -- El recurso es el del endpoint, fijo: un adaptador no puede reutilizar la
    -- clave en otro recurso por error.
    constraint consulta_idempotencia_recurso_catalogo check (
        recurso = 'copiloto.consultas'
    ),
    -- Clave ya normalizada (minúsculas, UUID canónico) y huella SHA-256.
    constraint consulta_idempotencia_clave_formato check (
        clave_idempotencia ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    ),
    constraint consulta_idempotencia_huella_formato check (
        huella_sha256 ~ '^[0-9a-f]{64}$'
    ),
    -- La instantánea es exactamente el `datos` de §5.2: seis claves, y su
    -- `consulta_id` es el de la fila. Nada más se guarda de la petición.
    constraint consulta_idempotencia_respuesta_forma check (
        jsonb_typeof(respuesta) = 'object'
        and respuesta ?& array[
            'consulta_id', 'intencion', 'corte_utc', 'requiere_humano',
            'segmentos', 'modo'
        ]
        and respuesta - array[
            'consulta_id', 'intencion', 'corte_utc', 'requiere_humano',
            'segmentos', 'modo'
        ] = '{}'::jsonb
        and respuesta ->> 'consulta_id' = consulta_id
    )
);

comment on table public.consulta_idempotencia is
    'Reclamo idempotente por (principal verificado, recurso, clave): huella del cuerpo normalizado e instantánea segura del datos de §5.2.';
comment on column public.consulta_idempotencia.principal_id is
    'sub del JWT verificado (app_metadata), fijado por la función desde seguridad.uid(); nunca lo envía el cliente.';
comment on column public.consulta_idempotencia.huella_sha256 is
    'SHA-256 del cuerpo normalizado de la petición. La calcula la ruta: el cuerpo con la pregunta no se almacena.';
comment on column public.consulta_idempotencia.respuesta is
    'Instantánea del datos de §5.2 (sin idempotente): la repetición la devuelve tal cual.';

-- ---------------------------------------------------------------------------
-- RLS en las dos tablas nuevas (§8). Sin políticas: fallo cerrado incluso si
-- un privilegio se concediera por error.
-- ---------------------------------------------------------------------------
alter table public.consulta enable row level security;
alter table public.consulta_idempotencia enable row level security;

-- ---------------------------------------------------------------------------
-- Validador de forma de la instantánea (no de su contenido)
-- ---------------------------------------------------------------------------
-- Comprueba **forma**, no inocuidad: listas blancas exactas de claves en los
-- tres niveles que publica §5.2, los enums soportados, los tipos y las
-- combinaciones de nulo admitidas, los formatos de identificador de §4.2 y
-- cotas de longitud y de cantidad. Que la forma sea válida no demuestra que el
-- texto libre esté libre de datos personales: los títulos, mensajes y
-- referencias los genera el servidor a partir de plantillas y citas, y el
-- adaptador nunca vuelca la pregunta del pasajero en ellos.
create function public.consulta_texto_seguro(p_valor jsonb, p_maximo integer)
returns boolean
language sql
immutable
set search_path = pg_catalog
as $$
    -- Texto no vacío (tras recortar) y acotado por arriba.
    select jsonb_typeof(p_valor) = 'string'
       and length(btrim(p_valor #>> '{}')) between 1 and p_maximo
$$;

comment on function public.consulta_texto_seguro(jsonb, integer) is
    'Verdadero si el valor es una cadena no vacía y de longitud acotada (títulos, mensajes y referencias de §5.2).';

create function public.consulta_snapshot_seguro(p_snapshot jsonb)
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
    v_segmento jsonb;
    v_fuente   jsonb;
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
        -- Nivel 2: exactamente tipo, titulo, mensaje y fuente.
        if jsonb_typeof(v_segmento) <> 'object'
           or not (v_segmento ?& c_segmento)
           or (v_segmento - c_segmento) <> '{}'::jsonb
        then
            return false;
        end if;

        if jsonb_typeof(v_segmento -> 'tipo') <> 'string'
           or (v_segmento ->> 'tipo') not in (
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
    'Valida la forma del datos de §5.2 (listas blancas, enums, tipos, formatos y cotas). No demuestra que el texto libre esté libre de datos personales.';

-- ---------------------------------------------------------------------------
-- registrar_consulta: reclamo de la clave y consulta nueva en una transacción
-- ---------------------------------------------------------------------------
create function public.registrar_consulta(
    p_clave_idempotencia text,
    p_huella_sha256      text,
    p_equipaje_id        text,
    p_tipo_consulta      text,
    p_canal              text,
    p_respuesta          jsonb,
    p_alerta_id          text default null,
    p_fecha_hora_utc     timestamptz default null
) returns jsonb
language plpgsql
security definer
set search_path = pg_catalog
as $$
declare
    -- El recurso es el endpoint: no es un parámetro del llamador.
    c_recurso        constant text   := 'copiloto.consultas';
    -- Una consulta en línea nace pendiente de atención; el flujo de atención
    -- (fuera de esta unidad) es quien la mueve.
    c_estado_inicial constant text   := 'PENDIENTE';
    v_principal      uuid := seguridad.uid();
    v_rol            text := seguridad.rol();
    v_clave          text;
    v_corte_texto    text;
    v_corte          timestamptz;
    v_fecha          timestamptz;
    v_consulta_id    text;
    v_instantanea    jsonb;
    v_requiere       boolean;
    v_insertadas     integer := 0;
    v_previa         public.consulta_idempotencia%rowtype;
begin
    -- 1. Identidad y rol desde los claims verificados de la transacción (§8).
    --    Ninguno de los dos llega por parámetro.
    if v_principal is null then
        raise exception 'sin principal autenticado: la transacción no tiene identidad verificable'
            using errcode = '28000',
                  hint = 'El router fija request.jwt.claims con set_config(..., true) antes de llamar.';
    end if;

    if v_rol is null or v_rol not in ('pasajero', 'operador') then
        raise exception 'el rol de la sesión no puede registrar consultas del copiloto'
            using errcode = '42501',
                  hint = 'La matriz de §8 admite pasajero y operador; presentador recibe SIN_PERMISO.';
    end if;

    -- 2. Clave canónica: se recortan espacios y tabuladores y se pasa a
    --    minúsculas; el resto de formas se rechaza en vez de normalizarse.
    v_clave := lower(btrim(p_clave_idempotencia, E' \t'));

    if v_clave is null or v_clave !~
        '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    then
        raise exception 'la clave de idempotencia no es un UUID canónico'
            using errcode = '22023',
                  hint = 'Acepta la forma 8-4-4-4-12 con guiones, sin llaves ni prefijo urn:uuid:.';
    end if;

    -- 3. Huella del cuerpo normalizado. Solo su forma: el cuerpo no se guarda.
    if p_huella_sha256 is null or p_huella_sha256 !~ '^[0-9a-f]{64}$' then
        raise exception 'la huella de la petición no es un SHA-256 hexadecimal en minúsculas'
            using errcode = '22023',
                  hint = 'La ruta calcula el SHA-256 del cuerpo normalizado (§4.2) y nunca envía el cuerpo.';
    end if;

    -- 4. Carga de la consulta: catálogo del CSV y coherencia entre tipo y
    --    alerta. La tabla repite las reglas como CHECK; aquí el llamador recibe
    --    un motivo. Todo esto ocurre antes de tocar el reclamo.
    if p_equipaje_id is null then
        raise exception 'la consulta exige equipaje_id (§2: un equipaje por consulta)'
            using errcode = '22023';
    end if;

    if p_tipo_consulta is null
       or p_tipo_consulta not in ('CONSULTA_ESTADO', 'SEGUIMIENTO_ALERTA')
    then
        raise exception 'el tipo de consulta está fuera del catálogo de §2'
            using errcode = '22023';
    end if;

    if p_canal is null or p_canal not in ('APP', 'WEB') then
        raise exception 'el canal de la consulta está fuera del catálogo de §2'
            using errcode = '22023';
    end if;

    if (p_tipo_consulta = 'SEGUIMIENTO_ALERTA') <> (p_alerta_id is not null) then
        raise exception 'el seguimiento de alerta exige alerta_id y la consulta de estado no lo admite'
            using errcode = '22023',
                  hint = 'Las 200 filas históricas de consultas.csv siguen esa correspondencia.';
    end if;

    -- 5. Forma de la instantánea: exactamente el `datos` de §5.2 sin los dos
    --    campos que fija esta función.
    if not public.consulta_snapshot_seguro(p_respuesta) then
        raise exception 'la instantánea de respuesta no tiene la forma del datos de §5.2'
            using errcode = '22023',
                  hint = 'Cinco campos exactos, segmentos y fuentes con sus claves, enums y formatos, y texto acotado; consulta_id e idempotente los fija la función.';
    end if;

    v_requiere := (p_respuesta ->> 'requiere_humano')::boolean;

    -- 6. Corte efectivo: lo fija el adaptador por transacción y la instantánea
    --    declara el mismo instante. Sin corte no hay autorización: el valor por
    --    defecto de seguridad.corte_utc() (now()) sería más permisivo que el
    --    corte que representa la respuesta.
    v_corte_texto := nullif(current_setting('request.corte_utc', true), '');
    if v_corte_texto is null then
        raise exception 'la transacción no fijó el corte efectivo de la consulta'
            using errcode = '22023',
                  hint = 'El adaptador ejecuta set_config(''request.corte_utc'', …, true) con el corte de la petición antes de llamar.';
    end if;

    begin
        v_corte := v_corte_texto::timestamptz;
    exception
        when invalid_datetime_format or datetime_field_overflow then
            raise exception 'el corte de la transacción no es una fecha válida'
                using errcode = '22023';
    end;

    if v_corte > now() then
        raise exception 'el corte de la consulta no puede ser futuro'
            using errcode = '22023',
                  hint = 'El corte efectivo es min(corte solicitado, now()).';
    end if;

    -- `seguridad.corte_utc()` es el mismo valor que leen las políticas: si no
    -- coincide, la autorización estaría mirando otro instante que la respuesta.
    if v_corte <> seguridad.corte_utc() then
        raise exception 'el corte efectivo de la transacción no coincide con el de la consulta'
            using errcode = '22023',
                  hint = 'seguridad.corte_utc() recorta al reloj de la base: usa un corte alcanzable.';
    end if;

    if (p_respuesta ->> 'corte_utc')::timestamptz <> v_corte then
        raise exception 'la instantánea declara un corte distinto del efectivo'
            using errcode = '22023',
                  hint = 'datos.corte_utc y request.corte_utc son el mismo instante, publicado con precisión de segundos (§4.2): el adaptador trunca el corte al declararlo.';
    end if;

    -- 7. Alcance de fila del equipaje (§8), con la misma guarda que usan las
    --    políticas de 002 y por tanto con el mismo corte efectivo. La negativa
    --    es única para "no existe" y "no es tuyo": no hay sonda de existencia
    --    privilegiada ni mensaje que distinga los dos casos. Se evalúa antes de
    --    reclamar la clave, también en la repetición.
    if not seguridad.equipaje_visible(p_equipaje_id) then
        raise exception 'el rol de la sesión no puede consultar ese equipaje'
            using errcode = '42501',
                  hint = 'La matriz de §8 limita el Copiloto al equipaje propio (pasajero) o al de su aeropuerto (operador).';
    end if;

    -- 8. Instante de registro: el reloj del servidor, o uno del pasado que el
    --    adaptador aporte. Nunca futuro. La carga histórica de consultas.csv no
    --    pasa por aquí: el importador inserta con sus propias fechas.
    v_fecha := coalesce(p_fecha_hora_utc, now());
    if v_fecha > now() then
        raise exception 'la fecha de registro de la consulta no puede ser futura'
            using errcode = '22023',
                  hint = 'Omitir p_fecha_hora_utc deja el reloj del servidor.';
    end if;

    -- 9. Reclamo del alcance. Primero se busca el registro ya aceptado: una
    --    repetición o un conflicto no piden un número nuevo a la secuencia, y
    --    tampoco escriben.
    select * into v_previa
      from public.consulta_idempotencia
     where principal_id = v_principal
       and recurso = c_recurso
       and clave_idempotencia = v_clave;

    if not found then
        v_consulta_id := 'CON-' || lpad(nextval('public.consulta_numero_seq')::text, 5, '0');
        v_instantanea := jsonb_set(p_respuesta, '{consulta_id}', to_jsonb(v_consulta_id));

        insert into public.consulta_idempotencia (
            principal_id, recurso, clave_idempotencia, huella_sha256,
            consulta_id, respuesta
        ) values (
            v_principal, c_recurso, v_clave, p_huella_sha256,
            v_consulta_id, v_instantanea
        )
        on conflict (principal_id, recurso, clave_idempotencia) do nothing;

        get diagnostics v_insertadas = row_count;

        if v_insertadas = 1 then
            insert into public.consulta (
                consulta_id, equipaje_id, fecha_hora_utc, tipo_consulta, canal,
                alerta_id, estado_atencion, requiere_humano
            ) values (
                v_consulta_id, p_equipaje_id, v_fecha,
                p_tipo_consulta, p_canal, p_alerta_id, c_estado_inicial, v_requiere
            );

            return jsonb_build_object(
                'consulta_id', v_consulta_id,
                'idempotente', false,
                'datos', v_instantanea || jsonb_build_object('idempotente', false)
            );
        end if;

        -- Otra transacción ganó la carrera entre la búsqueda y el reclamo: su
        -- fila ya está confirmada (el `insert` esperó su confirmación) y el
        -- número recién pedido queda como hueco, nunca como identificador
        -- reutilizado.
        select * into v_previa
          from public.consulta_idempotencia
         where principal_id = v_principal
           and recurso = c_recurso
           and clave_idempotencia = v_clave;

        if not found then
            raise exception 'el reclamo de idempotencia desapareció durante la transacción'
                using errcode = '40001',
                      hint = 'Reintenta la petición: la clave se liberó.';
        end if;
    end if;

    -- 10. Repetición o conflicto: la anterior está confirmada y no se escribe.
    if v_previa.huella_sha256 <> p_huella_sha256 then
        raise exception 'conflicto de idempotencia: la clave ya se usó con otra carga'
            using errcode = 'LAT01',
                  detail = 'El alcance ya tiene una consulta registrada con otra huella de petición.',
                  hint = 'El router publica CONFLICTO_IDEMPOTENCIA (409); la clave no se reutiliza.';
    end if;

    return jsonb_build_object(
        'consulta_id', v_previa.consulta_id,
        'idempotente', true,
        'datos', v_previa.respuesta || jsonb_build_object('idempotente', true)
    );
end;
$$;

comment on function public.registrar_consulta(text, text, text, text, text, jsonb, text, timestamptz) is
    'Única vía de escritura de consultas en línea: principal y recurso verificados, corte efectivo y alcance de fila del equipaje, reclamo idempotente y consulta nueva en la misma transacción. No acepta ni guarda la pregunta.';

-- ---------------------------------------------------------------------------
-- ACL explícita y mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- Las tablas nuevas heredan del proyecto Supabase privilegios por defecto para
-- `anon`, `authenticated` y `service_role`, y toda función nace con EXECUTE
-- para PUBLIC. Se retira **solo** sobre estos objetos, sin tocar los default
-- ACL (afectarían objetos ajenos), igual que 002, 003 y 004. `service_role`
-- conserva su concesión por defecto: es el rol del importador, que cargará
-- `consultas.csv` con `ON CONFLICT (consulta_id) DO NOTHING`.
revoke all on public.consulta, public.consulta_idempotencia from public;
revoke all on public.consulta, public.consulta_idempotencia from api_app;
revoke all on sequence public.consulta_numero_seq from public;
revoke all on sequence public.consulta_numero_seq from api_app;

revoke all on function public.consulta_texto_seguro(jsonb, integer) from public;
revoke all on function public.consulta_texto_seguro(jsonb, integer) from api_app;
revoke all on function public.consulta_snapshot_seguro(jsonb) from public;
revoke all on function public.consulta_snapshot_seguro(jsonb) from api_app;
revoke all on function public.registrar_consulta(
    text, text, text, text, text, jsonb, text, timestamptz
) from public;
revoke all on function public.registrar_consulta(
    text, text, text, text, text, jsonb, text, timestamptz
) from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format(
            'revoke all on public.consulta, public.consulta_idempotencia from %I',
            v_rol);
        execute format(
            'revoke all on sequence public.consulta_numero_seq from %I', v_rol);
        execute format(
            'revoke all on function public.consulta_texto_seguro(jsonb, integer) '
            'from %I', v_rol);
        execute format(
            'revoke all on function public.consulta_snapshot_seguro(jsonb) from %I',
            v_rol);
        execute format(
            'revoke all on function public.registrar_consulta('
            'text, text, text, text, text, jsonb, text, timestamptz) from %I',
            v_rol);
    end loop;
end
$$;

-- API (§8): la única capacidad nueva es ejecutar la función de registro. No
-- lee ni escribe las tablas, no usa la secuencia y no puede llamar al
-- validador: los privilegios los aporta la función `security definer`.
grant execute on function public.registrar_consulta(
    text, text, text, text, text, jsonb, text, timestamptz
) to api_app;

commit;
