-- 017_documento_conocimiento.sql · el catálogo del Copiloto vive en Postgres,
-- con una única lectura acotada (T5 · S1 de odd/tasks/huecos-pendientes.md)
--
-- Norma: AGENT.md §7.1 (tabla `public.documento_conocimiento` con
-- `documento_id` y `preguntas_alternativas text[]`), §6.2 (catálogo del
-- Copiloto: corpus, umbral y validación de importación), §2 (fechas UTC) y §8
-- (RLS activa en todas las tablas de `public`, API con `api_app` y sin
-- `service_role`, mínimo privilegio y matriz de permisos).
--
-- Por qué existe esta migración. `AGENT.md:695` documentaba la tabla como
-- «sin migración todavía» y el catálogo se leía del archivo
-- (`api/app/servicios/documentos.py`, `cargar_base_conocimiento`) en cada
-- arranque del proceso. El archivo sigue siendo la fuente versionada del
-- **lote** (lo carga `api/datos/cargar_documentos.py`), pero deja de ser la
-- fuente de la **petición**: el lector pasa a leer esta tabla.
--
-- Divergencia registrada frente a `AGENT.md:695`, resuelta a favor del JSON
-- como dato de registro (§7.1 enumera la clave y un campo; el archivo trae
-- más):
--
--   · `AGENT.md:695` nombra `documento_id` y `preguntas_alternativas text[]`.
--     `datasets/agentes/base_conocimiento.json` trae, por documento, `id`,
--     `categoria`, `pregunta`, `respuesta`, `preguntas_alternativas`
--     (opcional), `alias` (opcional, si no se usan los curados de §6.2) y
--     `fuente_url` (opcional): todos existen como columnas y `id` se guarda
--     como `documento_id`.
--   · El JSON trae además metadatos de la **base**, no del documento
--     (`nombre`, `version`, `tipo`, `descripcion`), que el lector usa para
--     construir la `referencia` de la cita («Base demostrativa v1.1 ·
--     categoria», §5.2). No son columnas de un documento: van a
--     `public.base_conocimiento`, una fila por catálogo, en vez de repetirse
--     ocho veces y permitir que se contradigan. Esta tabla es la única que
--     `AGENT.md` §7.1 no enumera y queda documentada aquí.
--   · `referencia` **no** se guarda: se deriva de `tipo`, `version` y
--     `categoria`, que es exactamente lo que hace el lector con el archivo.
--     Guardarla permitiría que la cadena citada y sus componentes divergieran.
--
-- 1. `public.base_conocimiento`: los metadatos del lote cargado
--
--    · `base_id` es la clave natural del catálogo (una fila: `COPILOTO`). El
--      cargador la fija; una segunda lectura del mismo catálogo se resuelve por
--      ella y no crea otra fila.
--    · `huella_sha256` es el hash canónico del **contenido** del archivo
--      (forma canónica de §7.2 aplicada al JSON: UTF-8 sin BOM, sin depender de
--      la indentación ni del orden de claves). Es lo que permite que repetir la
--      carga informe `filas_nuevas=0` sin escribir, igual que
--      `public.lote_importacion` para los CSV.
--    · `actualizado_en` lo fija el servidor con `now()` en un disparador
--      `BEFORE INSERT OR UPDATE`; el cargador no lo declara.
--
-- 2. `public.documento_conocimiento`: un documento del catálogo
--
--    · La clave primaria es el identificador natural del documento
--      (`documento_id`, con el formato `DOC-\d{3}` de §6.2). El cargador hace
--      `INSERT … ON CONFLICT (documento_id) DO UPDATE`: volver a cargar el
--      catálogo **no duplica** y un documento corregido se actualiza en su
--      lugar.
--    · `alias` guarda los alias **efectivos** del documento (los curados de
--      §6.2 o los que declare el JSON), que es el corpus que el lector ya usa;
--      así el índice TF-IDF se construye igual desde la tabla que desde el
--      archivo.
--    · `preguntas_alternativas` y `alias` son `text[]` no nulos (vacío cuando
--      no hay) porque el corpus de §6.2 se recorre sin ramas por nulos.
--    · Las filas no se borran solas: el cargador **no** elimina nada por
--      omisión. `cargar_documentos.py --reparar` es la única vía que retira las
--      filas que el archivo ya no contiene, es explícita y opt-in, y ocurre en
--      una sola transacción. Por eso el rol confiable recibe `DELETE` sobre
--      esta tabla y `api_app` no (punto 5).
--
-- 3. `public.documentos_conocimiento()`: la única lectura
--
--    `SECURITY DEFINER` con `search_path = pg_catalog` y objetos calificados,
--    igual que `metricas_modelo_ultimas()` (012), `perfil_vuelo_de(text)` (013)
--    y `seguridad.nombre_zona(text, text)` (016). Ejecuta como el **dueño de
--    las tablas** (el rol que aplica este archivo), y las tablas tienen RLS
--    activa pero **sin FORCE**: el dueño no evalúa políticas, así que la
--    función ve el catálogo completo. Si esta migración se aplicara con un rol
--    que no fuera dueño de las tablas, la función debería crearse (o cambiarse
--    de dueño) con ese rol; de lo contrario dependería de privilegios ajenos.
--    Devuelve el catálogo con la
--    **misma forma que el archivo** (`nombre`, `version`, `tipo`,
--    `descripcion` y `documentos[]` con `id`, `categoria`, `pregunta`,
--    `respuesta`, `preguntas_alternativas`, `alias`, `fuente_url`), ordenado por
--    `documento_id`, o `NULL` cuando el catálogo no está cargado. Que la forma
--    sea la del archivo es deliberado: el lector valida y construye el índice
--    con el mismo código por los dos caminos, así que una diferencia de
--    comportamiento no puede pasar inadvertida.
--
--    No mira claims a propósito: el catálogo es texto de ayuda al pasajero
--    (§6.2), no un dato personal ni de un aeropuerto, así que no hay fila que
--    acotar por identidad. Lo que lo acota es el privilegio: solo `api_app`
--    (el rol del API) y el rol confiable pueden ejecutarla.
--
-- 4. RLS y ACL explícita
--
--    RLS queda activa en las dos tablas y **sin políticas**: cualquier acceso
--    directo falla cerrado, y `api_app` no recibe ningún privilegio de tabla
--    (solo `EXECUTE` sobre la función). El rol confiable (§8: migraciones y
--    cargador, `service_role`) recibe `SELECT`, `INSERT` y `UPDATE`, sin
--    `DELETE`. Las revocaciones son explícitas sobre **estos** objetos: los
--    default ACL y los grants de objetos ajenos quedan intactos, igual que en
--    002, 006, 012 y 016.
--
-- Independencia: depende de `001_esquema.sql` (rol `api_app` y esquema
-- `public`) y de nada más; no usa objetos de `002`…`016`, así que se aplica
-- igual en una base que todavía no los tenga. Va al final de la cadena por
-- posición, no por dependencia, porque la cadena es aditiva y no se reordena.
--
-- Se aplica una sola vez por base, en una única transacción: si algo falla, no
-- queda la tabla a medio autorizar. Volver a aplicarla crea los mismos objetos
-- (`if not exists`) y deja las mismas ACL, así que es seguro repetirla.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/017_documento_conocimiento.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Metadatos del catálogo cargado
-- ---------------------------------------------------------------------------
create table if not exists public.base_conocimiento (
    -- Clave natural del catálogo; hoy una sola fila, `COPILOTO`.
    base_id        text        not null,
    -- Metadatos de la raíz del archivo (§6.2). No son datos de un documento.
    nombre         text        not null default '',
    version        text        not null,
    tipo           text        not null,
    descripcion    text        not null default '',
    -- Hash canónico del contenido cargado (forma canónica de §7.2 sobre el
    -- JSON): repetir la carga del mismo contenido no escribe.
    huella_sha256  text        not null,
    -- Instante del servidor. Lo fija el disparador; sin valor del cargador.
    actualizado_en timestamptz not null default now(),

    constraint base_conocimiento_pk primary key (base_id),
    constraint base_conocimiento_version_no_vacia check (length(btrim(version)) > 0),
    constraint base_conocimiento_tipo_no_vacio check (length(btrim(tipo)) > 0),
    constraint base_conocimiento_huella_formato check (
        huella_sha256 ~ '^[0-9a-f]{64}$'
    )
);

comment on table public.base_conocimiento is
    'Metadatos del catálogo de conocimiento cargado (nombre, versión, tipo y descripción) y huella canónica de su contenido. No la lee el API: la sirve public.documentos_conocimiento().';
comment on column public.base_conocimiento.huella_sha256 is
    'SHA-256 del JSON canónico cargado: la misma huella significa el mismo contenido y una recarga no escribe.';

-- ---------------------------------------------------------------------------
-- 2. Documentos del catálogo
-- ---------------------------------------------------------------------------
create table if not exists public.documento_conocimiento (
    -- Identificador natural del documento (§6.2: DOC-\d{3}).
    documento_id           text        not null,
    base_id                text        not null,
    categoria              text        not null,
    pregunta               text        not null,
    respuesta              text        not null,
    -- Corpus adicional del documento: alternativas del archivo y alias
    -- efectivos (curados de §6.2 o declarados por el documento).
    preguntas_alternativas text[]      not null default '{}'::text[],
    alias                  text[]      not null default '{}'::text[],
    -- Referencia externa opcional de la cita (solo http/https).
    fuente_url             text,
    actualizado_en         timestamptz not null default now(),

    constraint documento_conocimiento_pk primary key (documento_id),
    constraint documento_conocimiento_base_fk foreign key (base_id)
        references public.base_conocimiento (base_id),
    constraint documento_conocimiento_id_formato check (
        documento_id ~ '^DOC-[0-9]{3}$'
    ),
    constraint documento_conocimiento_categoria_no_vacia check (
        length(btrim(categoria)) > 0
    ),
    constraint documento_conocimiento_pregunta_no_vacia check (
        length(btrim(pregunta)) > 0
    ),
    constraint documento_conocimiento_respuesta_no_vacia check (
        length(btrim(respuesta)) > 0
    ),
    constraint documento_conocimiento_fuente_url_http check (
        fuente_url is null or fuente_url ~ '^https?://'
    )
);

comment on table public.documento_conocimiento is
    'Catálogo documental del Copiloto (§6.2): una fila por documento, con la clave natural documento_id. Lo carga api/datos/cargar_documentos.py de forma idempotente y lo sirve, ya armado, public.documentos_conocimiento().';
comment on column public.documento_conocimiento.alias is
    'Alias efectivos del documento (curados de §6.2 o los que declare el JSON), parte del corpus que indexa el lector.';

-- `actualizado_en` lo fija siempre el servidor: ni al insertar ni al
-- actualizar se acepta un valor del cargador.
create or replace function public.catalogo_actualizado_en()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    new.actualizado_en := now();
    return new;
end;
$$;

comment on function public.catalogo_actualizado_en() is
    'Fija actualizado_en con el reloj del servidor en el catálogo de conocimiento.';

drop trigger if exists base_conocimiento_actualizado_en on public.base_conocimiento;
create trigger base_conocimiento_actualizado_en
    before insert or update on public.base_conocimiento
    for each row execute function public.catalogo_actualizado_en();

drop trigger if exists documento_conocimiento_actualizado_en
    on public.documento_conocimiento;
create trigger documento_conocimiento_actualizado_en
    before insert or update on public.documento_conocimiento
    for each row execute function public.catalogo_actualizado_en();

-- ---------------------------------------------------------------------------
-- 3. RLS activa: sin políticas, el acceso directo falla cerrado
-- ---------------------------------------------------------------------------
-- La lectura del API no pasa por RLS ni por privilegios de tabla: pasa por la
-- función `security definer` del punto 4, acotada al rol `api_app`.
alter table public.base_conocimiento enable row level security;
alter table public.documento_conocimiento enable row level security;

-- ---------------------------------------------------------------------------
-- 4. Lectura acotada: el catálogo con la forma del archivo
-- ---------------------------------------------------------------------------
create or replace function public.documentos_conocimiento()
returns jsonb
language sql
stable
security definer
set search_path = pg_catalog
as $$
    select jsonb_build_object(
        'nombre', b.nombre,
        'version', b.version,
        'tipo', b.tipo,
        'descripcion', b.descripcion,
        'documentos', coalesce(
            (
                select jsonb_agg(
                           -- Sin `fuente_url`, la clave **no** viaja: la forma es la
                           -- del archivo, donde el campo opcional está ausente y no
                           -- presente con `null`.
                           jsonb_strip_nulls(
                               jsonb_build_object(
                                   'id', d.documento_id,
                                   'categoria', d.categoria,
                                   'pregunta', d.pregunta,
                                   'respuesta', d.respuesta,
                                   'preguntas_alternativas',
                                       to_jsonb(d.preguntas_alternativas),
                                   'alias', to_jsonb(d.alias),
                                   'fuente_url', d.fuente_url
                               )
                           )
                           order by d.documento_id
                       )
                  from public.documento_conocimiento d
                 where d.base_id = b.base_id
            ),
            '[]'::jsonb
        )
    )
      from public.base_conocimiento b
     where b.base_id = 'COPILOTO'
$$;

comment on function public.documentos_conocimiento() is
    'Única lectura del catálogo: devuelve la forma del archivo de §6.2 (nombre, version, tipo, descripcion y documentos ordenados por documento_id) o NULL si el catálogo no está cargado. No mira claims: el catálogo no es dato personal y el privilegio lo acota a api_app.';

revoke all on function public.documentos_conocimiento() from public;
revoke all on function public.documentos_conocimiento() from api_app;
revoke all on function public.catalogo_actualizado_en() from public;
revoke all on function public.catalogo_actualizado_en() from api_app;

-- ---------------------------------------------------------------------------
-- 5. ACL explícita: mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- El proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` privilegios sobre las tablas y funciones nuevas de `public`.
-- Se revoca solo sobre estos objetos, sin tocar los default ACL (afectarían
-- objetos ajenos), igual que 002, 006, 012 y 016.
revoke all on public.base_conocimiento from public;
revoke all on public.documento_conocimiento from public;
revoke all on public.base_conocimiento from api_app;
revoke all on public.documento_conocimiento from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.base_conocimiento from %I', v_rol);
        execute format(
            'revoke all on public.documento_conocimiento from %I', v_rol);
        execute format(
            'revoke all on function public.documentos_conocimiento() from %I', v_rol);
        execute format(
            'revoke all on function public.catalogo_actualizado_en() from %I', v_rol);
    end loop;
end
$$;

-- Cargador confiable (§8: migraciones e importadores). Escribe y actualiza el
-- catálogo, y con `--reparar` retira las filas que el archivo ya no contiene:
-- por eso recibe `DELETE` sobre `documento_conocimiento` y solo sobre ella. No
-- ejecuta la función del API (lee las tablas directamente, también en
-- `--verificar`), así que no tiene `EXECUTE` sobre el lector.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on public.base_conocimiento from service_role';
        execute 'revoke all on public.documento_conocimiento from service_role';
        execute 'grant select, insert, update on public.base_conocimiento '
                'to service_role';
        -- `DELETE` habilitado a propósito: es la única capacidad adicional y
        -- existe solo para `cargar_documentos.py --reparar`. `api_app`, `anon` y
        -- `authenticated` no la reciben.
        execute 'grant select, insert, update, delete on '
                'public.documento_conocimiento to service_role';
        execute 'revoke all on function public.documentos_conocimiento() '
                'from service_role';
    end if;
end
$$;

-- API (§8): la única capacidad nueva es ejecutar el lector acotado. `api_app`
-- no tiene ningún privilegio de tabla sobre el catálogo.
grant execute on function public.documentos_conocimiento() to api_app;

commit;
