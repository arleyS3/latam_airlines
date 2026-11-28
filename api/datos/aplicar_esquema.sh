#!/usr/bin/env bash
#
# api/datos/aplicar_esquema.sh — aplica las migraciones del piloto contra el
# proyecto Supabase, en el orden documentado en `api/datos/APLICACION.md` §2.
#
# LO EJECUTA UNA PERSONA, con sus propias credenciales. Este script no pide, no
# imprime y no guarda secretos: el DSN se lee SOLO de la variable de entorno
# APLICAR_DSN (rol confiable: dueño de las migraciones o miembro de
# service_role, nunca el login del API), ninguna bandera lo acepta y el valor
# jamás aparece en la salida, ni siquiera cuando un paso falla.
#
# Cada archivo se aplica en su propia sesión de `psql`, con ON_ERROR_STOP=1 y
# sin transacción externa: cada migración abre y cierra la suya, así que un
# fallo revierte ese archivo completo y la secuencia se detiene ahí.
#
# Uso:
#   APLICAR_DSN='<dsn del rol confiable>' api/datos/aplicar_esquema.sh
#   api/datos/aplicar_esquema.sh --seco     # imprime el plan y no cambia nada
#   api/datos/aplicar_esquema.sh --ayuda

set -euo pipefail

readonly NOMBRE_SCRIPT="aplicar_esquema.sh"
readonly VARIABLE_DSN="APLICAR_DSN"

DIRECTORIO_SCRIPT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)
readonly DIRECTORIO_SCRIPT
DIRECTORIO_MIGRACIONES=$(cd -- "${DIRECTORIO_SCRIPT}/../migraciones" >/dev/null 2>&1 && pwd)
readonly DIRECTORIO_MIGRACIONES

# Orden de dependencia, no orden numérico: `008_cron.sql` agenda una sentencia
# que llama a `public.avanzar_simulacion_generador(...)`, y esa función la
# instala `010_generador.sql`; por eso `010` va antes que `008`. `014`, `015` y
# `016` cierran la cadena porque amplían lo anterior: `014` reutiliza
# `public.cron_identidad_confiable(text)` de `008`, `015` reemplaza la función
# de generación de `010` y lee las alertas y decisiones de `011`, y `016`
# publica `seguridad.nombre_zona(text,text)` sobre las funciones de `002`
# (`api/datos/APLICACION.md` §2).
declare -a ORDEN_MIGRACIONES=(
    001_esquema
    002_rls
    003_alerta
    004_simulacion
    005_puntaje_riesgo
    006_consultas
    007_publicacion_riesgo
    009_consulta_fuente_opcional
    010_generador
    008_cron
    011_decision_alerta
    012_metricas_modelo
    013_perfil_vuelo
    014_operador_asignacion
)

# `015_detector_alertas.sql` entra en el plan solo cuando el archivo existe: el
# plan se arma con los archivos reales de `api/migraciones/`, así que este script
# sigue siendo aplicable en un árbol que todavía no la trae.
if [ -f "${DIRECTORIO_MIGRACIONES}/015_detector_alertas.sql" ]; then
    ORDEN_MIGRACIONES+=(015_detector_alertas)
fi

# `016_nombre_zona.sql` entra **siempre** y al final del bloque anterior: el
# archivo ya existe en este árbol, y su función (`seguridad.nombre_zona`) es la
# única lectura con la que el canal de pasajeros nombra la zona de su última
# lectura.
ORDEN_MIGRACIONES+=(016_nombre_zona)

# `017_documento_conocimiento.sql` entra **siempre** y al final de la cadena: el
# catálogo del Copiloto pasa del archivo a la tabla y su migración no usa
# objetos de `002`…`016`, así que va después de todas por posición y no por
# dependencia (la cadena es aditiva y no se reordena).
ORDEN_MIGRACIONES+=(017_documento_conocimiento)

# `018_verdad_simulacion.sql` entra **siempre** y cierra la cadena: reemplaza
# `public.avanzar_simulacion_generador(...)` entera —la misma entrada que
# instalaron `010` y `015`— para que la generación escriba en
# `interno.verdad_simulacion` la etiqueta de cada maleta que fabrica, en la
# misma transacción que el hecho (`api/datos/GENERADOR.md` §14). Aplicarla antes
# de `015` falla cerrada con LAT06; después de todas, por posición, porque la
# cadena es aditiva y no se reordena.
ORDEN_MIGRACIONES+=(018_verdad_simulacion)

readonly ORDEN_MIGRACIONES
readonly TOTAL_MIGRACIONES="${#ORDEN_MIGRACIONES[@]}"

uso() {
    printf 'aplicar_esquema.sh — aplica las %d migraciones del piloto en Supabase.\n\n' \
        "$TOTAL_MIGRACIONES"
    cat <<'TXT'
LO EJECUTA UNA PERSONA, con sus propias credenciales. El script nunca pide,
imprime ni guarda el DSN.

Uso:
  APLICAR_DSN='<dsn>' api/datos/aplicar_esquema.sh [--seco]

Opciones:
  --seco        Imprime el plan (archivo por archivo, en el orden real de
                aplicación), comprueba que exista cada archivo del plan y
                termina. No conecta, no aplica y no escribe nada: no necesita
                DSN ni psql.
  -h, --ayuda   Muestra esta ayuda y termina.

Variable de entorno (la única entrada de credenciales):
  APLICAR_DSN   DSN del rol confiable: el dueño de las migraciones o un miembro
                de service_role. Nunca el login del API (`api_app`). Se lee solo
                del entorno; no hay bandera que lo acepte y nunca se imprime.

Qué hace, en orden:
  1. Exige APLICAR_DSN y `psql` en el PATH; si falta algo, falla cerrado sin
     conectar.
  2. Aplica cada archivo del plan con una sesión de `psql` por archivo y
     ON_ERROR_STOP=1: 001, 002, 003, 004, 005, 006, 007, 009, 010, 008, 011,
     012, 013, 014, 015 (cuando existe), 016, 017 y 018. El orden no es el
     numérico: 010 va antes que 008 porque la agenda llama a
     `public.avanzar_simulacion_generador(...)`; 014 va después de 008 porque
     reutiliza `public.cron_identidad_confiable(text)`, 015 va después de 010
     porque reemplaza su función de generación, 016 va después de 002 porque
     publica la función de la zona sobre las suyas, 017 muda el catálogo del
     Copiloto del archivo a la tabla y 018 cierra la cadena porque reemplaza
     otra vez esa misma función de generación y le añade la escritura de la
     verdad del simulador (aplicarla sin 015 falla cerrada con LAT06).
  3. Se detiene en el primer fallo, nombrando el archivo que falló. La
     transacción de ese archivo se revierte al cerrar la sesión: no queda estado
     a medias y no hace falta repetir los anteriores.
  4. Al terminar, imprime una consulta de verificación (tablas de `public`,
     tablas de `interno`, funciones clave y si el generador instalado escribe la
     verdad de 018, no solo si la tabla existe) para comprobar la cadena
     aplicada.

Fuera del plan: `019_riesgo_simulacion.sql` no forma parte de esta cadena; se
aplica como paso independiente (api/datos/DESPLIEGUE.md §2.1).

Requisitos previos que este script no hace (ver APLICACION.md §1):
  habilitar `pg_cron` en el proyecto (con `cron.database_name` igual a la base
  del API y `cron.timezone` en UTC) y crear el login no privilegiado miembro de
  `api_app`. `008_cron.sql` falla cerrada con LAT06 si falta `pg_cron` o la
  función de 010.

Códigos de salida:
  0  la cadena quedó aplicada (o el plan se imprimió completo con --seco)
  1  un archivo falló: la secuencia se detuvo en él
  2  uso inválido, falta APLICAR_DSN, falta `psql` o falta algún archivo
TXT
}

listar_plan() {
    local indice numero archivo nombre
    local faltantes=0

    printf 'Plan de aplicación: %d migraciones, en este orden.\n\n' "$TOTAL_MIGRACIONES"
    for indice in "${!ORDEN_MIGRACIONES[@]}"; do
        numero=$((indice + 1))
        nombre="${ORDEN_MIGRACIONES[$indice]}"
        archivo="${DIRECTORIO_MIGRACIONES}/${nombre}.sql"
        if [ -f "$archivo" ]; then
            printf '  %2d. api/migraciones/%s.sql\n' "$numero" "$nombre"
        else
            printf '  %2d. api/migraciones/%s.sql   FALTA\n' "$numero" "$nombre"
            faltantes=$((faltantes + 1))
        fi
    done
    printf '\n'
    printf 'Nota de orden: 010_generador.sql va antes que 008_cron.sql porque la\n'
    printf 'agenda de 008 llama a public.avanzar_simulacion_generador(...), que\n'
    printf 'instala 010. Aplicar 008 antes de 010 falla cerrada con LAT06.\n'
    printf 'Al final van 014 (despacho de alertas: reutiliza la guarda de identidad\n'
    printf 'de 008), 015 (detector: reemplaza la función de 010 y usa las alertas\n'
    printf 'de 011; entra cuando el archivo existe), 016 (nombre de la zona: se\n'
    printf 'apoya en las funciones de 002 y va siempre, al final), 017 (catálogo\n'
    printf 'del Copiloto: la tabla que reemplaza al archivo en la petición, sin\n'
    printf 'dependencias de las anteriores) y 018 (verdad del simulador: reemplaza\n'
    printf 'la función que instala 015 y solo 015, así que va después de esa y, por\n'
    printf 'posición, al final; falla cerrada con LAT06 sin 015).\n'
    printf 'Fuera del plan queda 019_riesgo_simulacion.sql: se aplica como paso\n'
    printf 'independiente (api/datos/DESPLIEGUE.md §2.1).\n'

    [ "$faltantes" -eq 0 ]
}

imprimir_consulta_verificacion() {
    cat <<'SQL'

Consulta de verificación de la cadena aplicada (solo lectura; ejecútala con
el mismo rol confiable):

  select
    -- tablas del corte en public
    to_regclass('public.vuelo')                      as vuelo,
    to_regclass('public.equipaje')                   as equipaje,
    to_regclass('public.evento_escaneo')             as evento_escaneo,
    to_regclass('public.incidencia')                 as incidencia,
    to_regclass('public.nodo')                       as nodo,
    to_regclass('public.conexion')                   as conexion,
    to_regclass('public.caso_busqueda')              as caso_busqueda,
    to_regclass('public.lote_importacion')           as lote_importacion,
    -- unidades posteriores
    to_regclass('public.alerta')                     as alerta,
    to_regclass('public.simulacion')                 as simulacion,
    to_regclass('public.simulacion_ejecucion')       as simulacion_ejecucion,
    to_regclass('public.puntaje_riesgo')             as puntaje_riesgo,
    to_regclass('public.publicacion_puntaje_riesgo') as publicacion_puntaje,
    to_regclass('public.consulta')                   as consulta,
    to_regclass('public.consulta_idempotencia')      as consulta_idempotencia,
    to_regclass('public.generador_estado')           as generador_estado,
    to_regclass('public.generador_ventana_omitida')  as generador_omitida,
    to_regclass('public.decision_alerta')            as decision_alerta,
    to_regclass('public.metricas_modelo')            as metricas_modelo,
    to_regclass('public.operador')                   as operador,
    -- catálogo del Copiloto (017): las dos tablas y su única lectura
    to_regclass('public.base_conocimiento')          as base_conocimiento,
    to_regclass('public.documento_conocimiento')     as documento_conocimiento,
    -- columnas del reparto (014): siempre ambas o ninguna
    (select count(*)
       from pg_attribute
      where attrelid = to_regclass('public.alerta')
        and attname in ('asignada_a', 'asignada_en')
        and not attisdropped)                        as alerta_asignacion,
    -- tablas del esquema interno (nunca legibles por api_app)
    to_regclass('interno.perfil_vuelo')              as perfil_vuelo,
    to_regclass('interno.verdad_simulacion')         as verdad_simulacion,
    -- verdad del simulador (018): la tabla existe desde 001, así que su sola
    -- presencia no dice nada. Lo que dice que 018 está aplicada es que la
    -- función de generación viva escribe en ella; sin 018 devuelve false.
    -- `pg_get_functiondef` es de solo lectura.
    position('interno.verdad_simulacion' in coalesce(
        pg_get_functiondef(to_regprocedure(
          'public.avanzar_simulacion_generador(integer,text,text,text,timestamptz,timestamptz)')
    ), '')) > 0                                     as generador_escribe_verdad,
    -- funciones clave
    to_regprocedure('public.inicializar_simulacion()')          as fn_inicializar,
    to_regprocedure('public.avanzar_simulacion(integer,text,text,text,timestamptz)')
                                                     as fn_avanzar,
    to_regprocedure(
      'public.avanzar_simulacion_generador(integer,text,text,text,timestamptz,timestamptz)'
    )                                                as fn_generador,
    to_regprocedure('public.activar_cron_simulacion()')         as fn_activacion,
    to_regprocedure('public.cron_identidad_confiable(text)')    as fn_cron_identidad,
    to_regprocedure('public.sesion_confiable()')                as fn_sesion,
    to_regprocedure('public.riesgo_publicado_alerta(text)')     as fn_riesgo,
    to_regprocedure('public.metricas_modelo_ultimas()')         as fn_metricas,
    to_regprocedure('public.perfil_vuelo_de(text)')             as fn_perfil,
    to_regprocedure(
      'public.registrar_operador(uuid,text,boolean)'
    )                                                as fn_registrar_operador,
    to_regprocedure('public.asignar_alertas(integer)')          as fn_asignar,
    to_regprocedure('public.activar_cron_asignacion()')         as fn_activacion_asignacion,
    to_regprocedure('public.detectar_alertas()')                as fn_detector,
    to_regprocedure('public.activar_cron_deteccion()')          as fn_activacion_deteccion,
    -- nombre de la zona (016): la función existe, api_app la ejecuta y `public`
    -- no la tiene (el NULL de la primera columna delata que falta el archivo)
    to_regprocedure('seguridad.nombre_zona(text,text)')         as fn_nombre_zona,
    exists (
        select 1
          from pg_proc p,
               aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
         where p.oid = to_regprocedure('seguridad.nombre_zona(text,text)')
           and acl.grantee = (select r.oid from pg_roles r where r.rolname = 'api_app')
           and acl.privilege_type = 'EXECUTE'
    )                                                           as zona_api_app,
    not exists (
        select 1
          from pg_proc p,
               aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
         where p.oid = to_regprocedure('seguridad.nombre_zona(text,text)')
           and acl.grantee = 0
           and acl.privilege_type = 'EXECUTE'
    )                                                           as zona_public_cerrada,
    -- catálogo del Copiloto (017): la función de lectura y la única capacidad
    -- del API sobre ella (EXECUTE para api_app)
    to_regprocedure('public.documentos_conocimiento()')          as fn_documentos,
    exists (
        select 1
          from pg_proc p,
               aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) as acl
         where p.oid = to_regprocedure('public.documentos_conocimiento()')
           and acl.grantee = (select r.oid from pg_roles r where r.rolname = 'api_app')
           and acl.privilege_type = 'EXECUTE'
    )                                                           as documentos_api_app;

Esperado: ninguna columna en NULL, `alerta_asignacion` en 2 y
`zona_api_app`, `zona_public_cerrada`, `documentos_api_app` y
`generador_escribe_verdad` en true. Un NULL dice qué archivo falta (vuelo → 001,
alerta → 003, simulacion → 004, puntaje_riesgo → 005, consulta → 006,
publicacion → 007, generador → 010, activacion → 008, decision → 011,
metricas → 012, perfil_vuelo → 013, operador / alerta_asignacion /
fn_registrar_operador / fn_asignar / fn_activacion_asignacion → 014,
fn_detector / fn_activacion_deteccion → 015, fn_nombre_zona → 016,
base_conocimiento / documento_conocimiento / fn_documentos → 017); con 016
ausente, `zona_api_app` queda en false y `zona_public_cerrada` en true, porque no
hay objeto sobre el que conceder ni cerrar nada. Con 017 ausente, `fn_documentos`
es NULL y `documentos_api_app` queda en false. `generador_escribe_verdad` es la
columna que no se puede falsear con la presencia de otra migración:
`interno.verdad_simulacion` existe desde `001`, y sin `018` la función de
generación vigente no menciona la tabla y la columna sale en false (no NULL: la
función existe desde `010`).
SQL
}

# --- Opciones ---------------------------------------------------------------

SECO=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --seco)
            SECO=1
            ;;
        -h | --ayuda | --help)
            uso
            exit 0
            ;;
        --*)
            printf 'error: opción no reconocida: %s\n\n' "$1" >&2
            uso >&2
            exit 2
            ;;
        *)
            printf 'error: no se aceptan argumentos posicionales; el DSN se lee solo de la variable de entorno %s y nunca por argv.\n\n' "$VARIABLE_DSN" >&2
            uso >&2
            exit 2
            ;;
    esac
    shift
done

# --- Modo seco: solo el plan -------------------------------------------------

if [ "$SECO" -eq 1 ]; then
    printf '%s · modo seco: no conecta, no aplica y no escribe nada.\n\n' "$NOMBRE_SCRIPT"
    if ! listar_plan; then
        printf '\nerror: falta algún archivo de api/migraciones/; el plan no es aplicable.\n' >&2
        exit 2
    fi
    imprimir_consulta_verificacion
    exit 0
fi

# --- Precondiciones de la aplicación real -----------------------------------

dsn="${APLICAR_DSN-}"
if [ -z "${dsn//[[:space:]]/}" ]; then
    printf 'error: falta la variable de entorno %s.\n' "$VARIABLE_DSN" >&2
    printf '       Exporta el DSN del rol confiable en esta terminal y vuelve a ejecutar:\n' >&2
    printf '         export %s='"'"'<dsn del rol confiable>'"'"'\n' "$VARIABLE_DSN" >&2
    printf '       El DSN no se acepta por argumentos y nunca se imprime.\n' >&2
    printf '       Para ver el plan sin credenciales: %s --seco\n' "$NOMBRE_SCRIPT" >&2
    exit 2
fi

if ! command -v psql >/dev/null 2>&1; then
    printf 'error: no se encontró psql en el PATH.\n' >&2
    printf '       Instala el cliente de PostgreSQL (paquete postgresql-client) y reintenta.\n' >&2
    exit 2
fi

printf '%s · DSN leído de %s (no se imprime).\n\n' "$NOMBRE_SCRIPT" "$VARIABLE_DSN"
if ! listar_plan; then
    printf '\nerror: falta algún archivo de api/migraciones/; no se aplicó nada.\n' >&2
    exit 2
fi

# --- Aplicación: una sesión de psql por archivo ------------------------------

total="$TOTAL_MIGRACIONES"
for indice in "${!ORDEN_MIGRACIONES[@]}"; do
    numero=$((indice + 1))
    nombre="${ORDEN_MIGRACIONES[$indice]}"
    archivo="${DIRECTORIO_MIGRACIONES}/${nombre}.sql"

    printf '\n[%d/%d] api/migraciones/%s.sql\n' "$numero" "$total" "$nombre"
    printf '        $ psql <DSN oculto> -v ON_ERROR_STOP=1 -f api/migraciones/%s.sql\n' "$nombre"

    estado=0
    psql "$dsn" -v ON_ERROR_STOP=1 -f "$archivo" || estado=$?
    if [ "$estado" -ne 0 ]; then
        printf '\nerror: falló api/migraciones/%s.sql (paso %d de %d); la secuencia se detuvo ahí.\n' \
            "$nombre" "$numero" "$total" >&2
        printf '       La transacción de ese archivo se revierte al cerrar la sesión: no queda estado a medias.\n' >&2
        printf '       Corrige la causa y vuelve a aplicar ESE archivo; no repitas los anteriores.\n' >&2
        printf '       Código de psql: %d. El DSN no se imprime.\n' "$estado" >&2
        exit 1
    fi
done

printf '\n%s · las %d migraciones quedaron aplicadas en el orden documentado.\n' \
    "$NOMBRE_SCRIPT" "$total"
imprimir_consulta_verificacion
exit 0
