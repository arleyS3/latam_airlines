-- 012_metricas_modelo.sql · auditoría de las métricas publicadas del modelo
-- predictivo, con una única lectura acotada (T25 · S7·S8 de
-- odd/tasks/backend-equipaje.md)
--
-- Norma: AGENT.md §6.1 (el cuaderno predictivo elige SVM RBF `C=0.1` y fija el
-- umbral por F2 **en validación**; el margen no es una probabilidad), §2
-- (vocabulario controlado y fechas UTC), §4.2 (identificadores y fechas
-- ISO-8601 con `Z` de segundos) y §8 (RLS activa en todas las tablas de
-- `public`, API con `api_app` y sin `service_role`, claims de `app_metadata`,
-- mínimo privilegio y matriz de permisos).
--
-- Por qué existe esta migración. `api/ml/publicar.py` (T16) publica el margen
-- por maleta, pero el **informe** del modelo —con qué datos se entrenó, qué F2
-- y qué AP se midieron en validación, y cuántos puntajes y evidencias quedaron
-- en el almacén— no se guardaba en ninguna parte. Sin esa auditoría el servicio
-- solo podría repetir números calculados en otro proceso, sin fecha ni versión.
-- Esta unidad guarda **una fila por lote publicado** y la sirve con una única
-- función acotada.
--
-- Independencia: depende de `001` (esquema) y `002` (`seguridad`, ACL base), y
-- de nada más. `004`, `006`, `010` y `011` son otras unidades y no son
-- prerrequisito. La bandera `puntajes_legibles` consulta `alerta` (`003`) y
-- `puntaje_riesgo`/`publicacion_puntaje_riesgo` (`005`/`007`) **solo si
-- existen** (`to_regclass`), así que esta migración se aplica igual en una base
-- sin esas unidades y en ese caso la bandera es `false`; nunca falla por una
-- tabla ausente ni carga puntajes.
--
-- 1. `public.metricas_modelo`: una fila de auditoría por lote publicado
--
--    · `(modelo, version_modelo, particion, umbral)` es **único**: repetir la
--      publicación del mismo lote no duplica la evidencia (`ON CONFLICT DO
--      NOTHING`). Una versión nueva —otra versión de `scikit-learn`, otro `C` o
--      otro umbral— es otra fila, y una corrección exige una migración
--      explícita, no una reescritura.
--    · `modelo` y `particion` tienen catálogo cerrado: `SVM-RBF-C0.1` y
--      `prueba`, las mismas reglas de `005` (solo la partición reservada es
--      comparable con el umbral fijado en validación).
--    · `filas_entrenamiento`, `filas_validacion` y `filas_prueba` declaran con
--      qué datos se produjo el lote; sin ellos el F2 y el AP publicados no
--      serían interpretables. `f2_validacion` y `ap_validacion` están en
--      `[0, 1]` y son finitos, como toda métrica de validación.
--    · `puntajes_publicados` y `evidencias_registradas` son los conteos
--      **observados en el almacén** al cerrar la publicación, no una promesa
--      del lote: la evidencia nunca supera los puntajes publicados.
--    · `calculado_en` lo fija el servidor con `now()` en un disparador
--      `BEFORE INSERT`; el escritor no lo declara. La tabla es **append-only**:
--      `UPDATE` y `DELETE` se rechazan con `23514`, igual que `005` y `007`.
--
-- 2. `public.metricas_modelo_ultimas()`: la única lectura
--
--    `SECURITY DEFINER` con `search_path = pg_catalog` y objetos calificados.
--    Devuelve el **último lote publicado** (por `calculado_en` descendente) con
--    las métricas del contrato y la bandera `puntajes_legibles`, o `NULL`.
--    Devuelve `NULL` —sin distinguir motivos— cuando no hay claims, cuando el
--    rol no es `operador` ni `presentador` (§8: `pasajero` no lee esta
--    auditoría) o cuando todavía no se publicó ningún lote. No devuelve filas
--    por maleta, ni puntajes individuales, ni umbrales de equipajes: solo
--    agregados del lote.
--
--    `puntajes_legibles` responde «¿hay hoy algún puntaje legible por la ruta
--    del detalle?» con la **misma** cadena de guardas de
--    `public.riesgo_publicado_alerta(text)` de `007`: par exacto
--    `(equipaje_id, vuelo_id)`, procedencia held-out (`SVM-RBF-C0.1`,
--    `prueba`, `LOTE_OFFLINE`), prueba de transacción, `corte_utc <=
--    fecha_alerta_utc`, `observado_en <= fecha_alerta_utc` y alerta visible al
--    corte de la transacción. Es un booleano del sistema, no un dato por fila.
--
-- 3. RLS y ACL explícita
--
--    RLS queda activa en `metricas_modelo` y **sin políticas**: cualquier
--    acceso directo falla cerrado, y `api_app` no recibe ningún privilegio de
--    tabla (solo `EXECUTE` sobre la función). `service_role` (publicador y
--    migraciones, §8) recibe `SELECT` e `INSERT`, sin `UPDATE` ni `DELETE`. Las
--    revocaciones son explícitas sobre **estos** objetos: los default ACL y los
--    grants de objetos ajenos quedan intactos, igual que en `002`, `005`, `007`
--    y `011`.
--
-- Se aplica una sola vez por base, después de `011_decision_alerta.sql`, en una
-- única transacción: si algo falla, no queda la tabla a medio autorizar.
--
-- Uso local (nunca contra una base viva desde este repositorio):
--   psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/012_metricas_modelo.sql

begin;

-- ---------------------------------------------------------------------------
-- 1. Auditoría del lote publicado
-- ---------------------------------------------------------------------------
create table public.metricas_modelo (
    metrica_id            uuid             not null default gen_random_uuid(),
    -- Modelo y partición del lote publicado: catálogo cerrado de §6.1/005.
    modelo                text             not null,
    version_modelo        text             not null,
    -- Umbral fijado por F2 en validación (§6.1); identifica el lote junto con
    -- el modelo, la versión y la partición.
    umbral                double precision not null,
    particion             text             not null,
    -- Tamaño de cada partición con la que se produjo el lote.
    filas_entrenamiento   integer          not null,
    filas_validacion      integer          not null,
    filas_prueba          integer          not null,
    -- Métricas del informe del cuaderno predictivo, medidas en validación.
    f2_validacion         double precision not null,
    ap_validacion         double precision not null,
    -- Conteos observados en el almacén al cerrar la publicación.
    puntajes_publicados   integer          not null,
    evidencias_registradas integer         not null,
    -- Instante del servidor. Lo fija el disparador; sin valor aceptado del
    -- escritor y sin `default` que el escritor pueda sustituir.
    calculado_en          timestamptz      not null,

    constraint metricas_modelo_pk primary key (metrica_id),
    -- Un lote publicado se audita una sola vez: repetir no duplica.
    constraint metricas_modelo_lote_unico unique (
        modelo,
        version_modelo,
        particion,
        umbral
    ),
    constraint metricas_modelo_modelo_catalogo check (modelo in ('SVM-RBF-C0.1')),
    constraint metricas_modelo_version_formato check (
        version_modelo ~ '^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$'
    ),
    -- Solo la partición reservada (held-out) es comparable con el umbral.
    constraint metricas_modelo_particion_prueba check (particion = 'prueba'),
    -- Un umbral no finito no identifica ningún lote (mismo criterio que 005).
    constraint metricas_modelo_umbral_finito check (
        umbral <> 'NaN'::double precision
        and umbral <> 'Infinity'::double precision
        and umbral <> '-Infinity'::double precision
    ),
    -- Un lote que se publica tiene filas en las tres particiones.
    constraint metricas_modelo_filas_positivas check (
        filas_entrenamiento > 0
        and filas_validacion > 0
        and filas_prueba > 0
    ),
    -- F2 y AP son métricas de validación acotadas y finitas.
    constraint metricas_modelo_f2_acotado check (
        f2_validacion >= 0 and f2_validacion <= 1
    ),
    constraint metricas_modelo_ap_acotado check (
        ap_validacion >= 0 and ap_validacion <= 1
    ),
    -- Los conteos son observaciones, no estimaciones: no negativos y con la
    -- evidencia acotada por los puntajes que la respaldan.
    constraint metricas_modelo_puntajes_no_negativos check (
        puntajes_publicados >= 0
    ),
    constraint metricas_modelo_evidencias_acotadas check (
        evidencias_registradas >= 0
        and evidencias_registradas <= puntajes_publicados
    ),
    constraint metricas_modelo_instante_finito check (
        calculado_en > '-infinity'::timestamptz
        and calculado_en < 'infinity'::timestamptz
    )
);

comment on table public.metricas_modelo is
    'Auditoría de solo anexado del lote publicado del modelo predictivo: una fila por (modelo, version_modelo, particion, umbral). Nace vacía; la escribe el publicador offline con service_role y api_app solo la lee por su función acotada.';
comment on column public.metricas_modelo.modelo is
    'Modelo de procedencia; hoy el único admitido es SVM-RBF-C0.1 (§6.1).';
comment on column public.metricas_modelo.version_modelo is
    'Versión del artefacto publicado; una versión nueva no reutiliza el nombre de otra.';
comment on column public.metricas_modelo.umbral is
    'Umbral fijado por F2 en validación (§6.1). Finito y parte de la identidad del lote.';
comment on column public.metricas_modelo.particion is
    'Partición publicada; solo prueba (held-out), la única comparable con el umbral.';
comment on column public.metricas_modelo.filas_entrenamiento is
    'Filas de la partición de entrenamiento con las que se ajustó el modelo.';
comment on column public.metricas_modelo.filas_validacion is
    'Filas de la partición de validación con las que se fijó el umbral.';
comment on column public.metricas_modelo.filas_prueba is
    'Filas de la partición de prueba publicada.';
comment on column public.metricas_modelo.f2_validacion is
    'F2 máxima medida en validación (en [0, 1]); es la regla del umbral, no una promesa de producción.';
comment on column public.metricas_modelo.ap_validacion is
    'Precisión promedio medida en validación (en [0, 1]).';
comment on column public.metricas_modelo.puntajes_publicados is
    'Puntajes del lote observados en public.puntaje_riesgo al cerrar la publicación.';
comment on column public.metricas_modelo.evidencias_registradas is
    'Evidencias de publicación observadas para esos puntajes; nunca supera puntajes_publicados.';
comment on column public.metricas_modelo.calculado_en is
    'Instante del servidor (now() del disparador); el escritor no puede declararlo.';

-- ---------------------------------------------------------------------------
-- 2. Solo anexado e instante del servidor
-- ---------------------------------------------------------------------------
create function public.metricas_modelo_solo_anexa()
returns trigger
language plpgsql
set search_path = pg_catalog
as $$
begin
    if tg_op = 'UPDATE' or tg_op = 'DELETE' then
        raise exception 'public.metricas_modelo es append-only: % no se permite', tg_op
            using errcode = 'check_violation';
    end if;

    -- `now()` es el inicio de la transacción: el instante del servidor, nunca
    -- el del cliente. Un valor declarado por el escritor se descarta.
    new.calculado_en := now();

    return new;
end;
$$;

comment on function public.metricas_modelo_solo_anexa() is
    'Solo anexado: fija calculado_en con el reloj del servidor y rechaza UPDATE y DELETE.';

revoke all on function public.metricas_modelo_solo_anexa() from public;
revoke all on function public.metricas_modelo_solo_anexa() from api_app;

create trigger metricas_modelo_solo_anexa
    before insert or update or delete on public.metricas_modelo
    for each row execute function public.metricas_modelo_solo_anexa();

-- ---------------------------------------------------------------------------
-- 3. RLS activa: sin políticas, el acceso directo falla cerrado
-- ---------------------------------------------------------------------------
-- La lectura del API no pasa por RLS ni por privilegios de tabla: pasa por la
-- función `security definer` del punto 4, que decide con los claims de §8.
alter table public.metricas_modelo enable row level security;

-- ---------------------------------------------------------------------------
-- 4. Lectura acotada: el último lote publicado (única capacidad nueva)
-- ---------------------------------------------------------------------------
create function public.metricas_modelo_ultimas()
returns jsonb
language plpgsql
stable
security definer
set search_path = pg_catalog
as $$
declare
    -- Catálogo cerrado de la procedencia held-out (§6.1/005).
    c_procedencia constant text := 'LOTE_OFFLINE';
    v_rol         text := seguridad.rol();
    v_fila        public.metricas_modelo%rowtype;
    v_legibles    boolean := false;
begin
    -- Canal (§8): esta auditoría la leen `operador` y `presentador`. Sin
    -- claims, con `pasajero` o con un rol fuera del catálogo, falla cerrado.
    if v_rol is null or v_rol not in ('operador', 'presentador') then
        return null;
    end if;

    select *
      into v_fila
      from public.metricas_modelo m
     order by m.calculado_en desc, m.metrica_id desc
     limit 1;

    if not found then
        return null;
    end if;

    -- ¿Hay hoy algún puntaje legible por la ruta del detalle? Se replica la
    -- cadena de guardas de `public.riesgo_publicado_alerta(text)` (007), que es
    -- la que autoriza un puntaje; aquí solo se responde un booleano. Las tablas
    -- implicadas son de 003 y 005/007: si no están instaladas, no hay puntaje
    -- legible y esta migración no falla por ello (fallo cerrado).
    if to_regclass('public.alerta') is not null
       and to_regclass('public.puntaje_riesgo') is not null
       and to_regclass('public.publicacion_puntaje_riesgo') is not null
    then
        select exists (
            select 1
              from public.alerta a
              join public.puntaje_riesgo p
                on p.equipaje_id = a.equipaje_id
               and p.vuelo_id = a.vuelo_id
              join public.publicacion_puntaje_riesgo pb
                on pb.equipaje_id = p.equipaje_id
               and pb.vuelo_id = p.vuelo_id
               and pb.txid_insercion_puntaje = p.txid_insercion
             where p.txid_insercion is not null
               and p.modelo = v_fila.modelo
               and p.particion = v_fila.particion
               and p.procedencia = c_procedencia
               and p.corte_utc <= a.fecha_alerta_utc
               and pb.observado_en <= a.fecha_alerta_utc
               and a.fecha_alerta_utc <= seguridad.corte_utc()
        )
        into v_legibles;
    end if;

    -- Métricas del lote publicado, con `calculado_en` en ISO-8601 UTC con `Z`
    -- y precisión de segundos (§4.2). Ningún dato por fila viaja aquí.
    return jsonb_build_object(
        'modelo', v_fila.modelo,
        'version_modelo', v_fila.version_modelo,
        'umbral', v_fila.umbral,
        'particion', v_fila.particion,
        'filas_entrenamiento', v_fila.filas_entrenamiento,
        'filas_validacion', v_fila.filas_validacion,
        'filas_prueba', v_fila.filas_prueba,
        'f2_validacion', v_fila.f2_validacion,
        'ap_validacion', v_fila.ap_validacion,
        'puntajes_publicados', v_fila.puntajes_publicados,
        'evidencias_registradas', v_fila.evidencias_registradas,
        'calculado_en', to_char(
            v_fila.calculado_en at time zone 'UTC',
            'YYYY-MM-DD"T"HH24:MI:SS"Z"'
        ),
        'puntajes_legibles', coalesce(v_legibles, false)
    );
end;
$$;

comment on function public.metricas_modelo_ultimas() is
    'Única lectura de la auditoría: el último lote publicado, solo para operador y presentador; NULL sin claims, para pasajero o cuando no hay publicaciones. Incluye la bandera puntajes_legibles con las guardas de 007 y ningún dato por fila.';

revoke all on function public.metricas_modelo_ultimas() from public;
revoke all on function public.metricas_modelo_ultimas() from api_app;

-- ---------------------------------------------------------------------------
-- 5. ACL explícita: mínimo privilegio sobre los objetos nuevos
-- ---------------------------------------------------------------------------
-- El proyecto Supabase concede por defecto a `anon`, `authenticated` y
-- `service_role` privilegios sobre las tablas y funciones nuevas de `public`.
-- Se revoca solo sobre estos objetos, sin tocar los default ACL (afectarían
-- objetos ajenos), igual que 002, 005, 007 y 011.
revoke all on public.metricas_modelo from public;
revoke all on public.metricas_modelo from api_app;

do $$
declare
    v_rol text;
begin
    for v_rol in
        select rolname from pg_roles where rolname in ('anon', 'authenticated')
    loop
        execute format('revoke all on public.metricas_modelo from %I', v_rol);
        execute format(
            'revoke all on function public.metricas_modelo_solo_anexa(), '
            'public.metricas_modelo_ultimas() from %I', v_rol);
    end loop;
end
$$;

-- Publicador confiable (§8): registra la auditoría y la lee para revisión; no
-- la corrige ni la borra, y no ejecuta el lector del API.
do $$
begin
    if exists (select 1 from pg_roles where rolname = 'service_role') then
        execute 'revoke all on public.metricas_modelo from service_role';
        execute 'grant select, insert on public.metricas_modelo to service_role';
        execute 'revoke all on function public.metricas_modelo_ultimas() from service_role';
    end if;
end
$$;

-- API (§8): la única capacidad es ejecutar el lector acotado. `api_app` no
-- tiene ningún privilegio de tabla sobre la auditoría.
grant execute on function public.metricas_modelo_ultimas() to api_app;

commit;
