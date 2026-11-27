#!/usr/bin/env bash
#
# api/datos/aplicar_datos.sh — carga la semilla, carga el catálogo del Copiloto,
# publica el riesgo, carga los perfiles retrospectivos y activa la agenda del
# piloto, en el orden documentado en `api/datos/APLICACION.md` §3 y §4.
#
# LO EJECUTA UNA PERSONA, con sus propias credenciales. Este script no pide, no
# imprime y no guarda secretos: los DSN se leen SOLO de las variables de
# entorno PUNTAJE_RIESGO_DSN y PERFIL_VUELO_DSN (rol confiable: dueño de las
# migraciones o miembro de service_role, nunca el login del API), ninguna
# bandera los acepta y sus valores jamás aparecen en la salida, ni siquiera
# cuando un paso falla.
#
# Uso:
#   export PUNTAJE_RIESGO_DSN='<dsn del rol confiable>'
#   export PERFIL_VUELO_DSN='<dsn del rol confiable>'
#   api/datos/aplicar_datos.sh
#   api/datos/aplicar_datos.sh --seco      # imprime el plan y no cambia nada
#   api/datos/aplicar_datos.sh --ayuda

set -euo pipefail

readonly NOMBRE_SCRIPT="aplicar_datos.sh"
readonly VARIABLE_DSN_RIESGO="PUNTAJE_RIESGO_DSN"
readonly VARIABLE_DSN_PERFILES="PERFIL_VUELO_DSN"

DIRECTORIO_SCRIPT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)
readonly DIRECTORIO_SCRIPT
DIRECTORIO_RAIZ=$(cd -- "${DIRECTORIO_SCRIPT}/../.." >/dev/null 2>&1 && pwd)
readonly DIRECTORIO_RAIZ

# Los cargadores viven en `api/` y en `api/ml/`, y esperan la raíz del
# repositorio como directorio de trabajo (APLICACION.md §3). Los intérpretes
# son los que documenta el runbook; se pueden cambiar sin editar el script.
PYTHON_API="${PYTHON_API:-api/.venv/bin/python}"
readonly PYTHON_API
PYTHON_ML="${PYTHON_ML:-api/ml/.venv/bin/python}"
readonly PYTHON_ML

uso() {
    cat <<'TXT'
aplicar_datos.sh — carga la semilla y deja la operación viva del piloto lista.

LO EJECUTA UNA PERSONA, con sus propias credenciales. El script nunca pide,
imprime ni guarda los DSN.

Uso:
  PUNTAJE_RIESGO_DSN='<dsn>' PERFIL_VUELO_DSN='<dsn>' api/datos/aplicar_datos.sh
  api/datos/aplicar_datos.sh --seco
  api/datos/aplicar_datos.sh --ayuda

Opciones (cada paso se puede omitir; se ejecutan siempre en este orden):
  --sin-importacion   Omite la carga de la semilla (importar.py --incluir-alertas).
  --sin-paridad       Omite la comprobación de paridad (importar.py --verificar).
  --sin-documentos    Omite la carga del catálogo del Copiloto
                      (cargar_documentos.py --directorio datasets).
  --sin-riesgo        Omite la publicación del puntaje de riesgo (publicar.py --metricas).
  --sin-perfiles      Omite la exportación K-Means y la carga de perfiles por vuelo.
  --sin-cron          Omite la activación de la agenda (activar_cron_simulacion()).
  --seco              Imprime el plan de los pasos habilitados y termina. No pide
                      DSN, no conecta, no escribe archivos ni toca la base.
  -h, --ayuda         Muestra esta ayuda y termina.

Variables de entorno:
  PUNTAJE_RIESGO_DSN  DSN del rol confiable. Se usa para la publicación del
                      puntaje, para la semilla (importar.py lee DATABASE_URL y el
                      script se la pasa con este valor) y para activar la agenda.
  PERFIL_VUELO_DSN    DSN del rol confiable, solo para el cargador de perfiles
                      por vuelo.
  PYTHON_API          Intérprete de api/datos/importar.py y de
                      api/ml/cargar_perfiles.py (por defecto api/.venv/bin/python).
  PYTHON_ML           Intérprete de api/ml/publicar.py y de api/ml/kmeans.py, que
                      necesitan el entorno de lote (por defecto
                      api/ml/.venv/bin/python).
  Ningún DSN se acepta por argumentos y ninguno se imprime.

Pasos, en orden:
  1. Semilla:        importar.py --directorio datasets --incluir-alertas
  2. Paridad:        importar.py --directorio datasets --incluir-alertas --verificar
  3. Catálogo:       cargar_documentos.py --directorio datasets
  4. Riesgo:         publicar.py --metricas
  5. Perfiles (a):   kmeans.py --exportar-destino <temporal>/perfil_vuelo.csv
  6. Perfiles (b):   cargar_perfiles.py --datos <temporal>/perfil_vuelo.csv
  7. Agenda:         psql -c 'select public.activar_cron_simulacion();'

Se detiene en el primer fallo e imprime el comando que falló, sin secretos.
Repetir la corrida es seguro: cada paso es idempotente (filas nuevas 0, mismo
lote, perfiles existentes y agenda ya creada quedan igual).

Requisito previo que este script no hace (APLICACION.md §3.4): inicializar el
reloj de la demostración con `select public.inicializar_simulacion();`. Sin
eso, el paso 6 responde LAT03 y no agenda nada.

Códigos de salida:
  0  todos los pasos habilitados terminaron bien (o el plan se imprimió con --seco)
  N  un paso falló: se devuelve su código y la secuencia se detiene ahí
  2  uso inválido, falta un DSN necesario o falta un intérprete o `psql`
TXT
}

# --- Opciones ---------------------------------------------------------------

SIN_IMPORTACION=0
SIN_PARIDAD=0
SIN_DOCUMENTOS=0
SIN_RIESGO=0
SIN_PERFILES=0
SIN_CRON=0
SECO=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --sin-importacion) SIN_IMPORTACION=1 ;;
        --sin-paridad) SIN_PARIDAD=1 ;;
        --sin-documentos) SIN_DOCUMENTOS=1 ;;
        --sin-riesgo) SIN_RIESGO=1 ;;
        --sin-perfiles) SIN_PERFILES=1 ;;
        --sin-cron) SIN_CRON=1 ;;
        --seco) SECO=1 ;;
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
            printf 'error: no se aceptan argumentos posicionales; los DSN se leen solo de %s y %s, nunca por argv.\n\n' \
                "$VARIABLE_DSN_RIESGO" "$VARIABLE_DSN_PERFILES" >&2
            uso >&2
            exit 2
            ;;
    esac
    shift
done

# --- Plan y numeración de los pasos habilitados ------------------------------

total_pasos=0
if [ "$SIN_IMPORTACION" -eq 0 ]; then total_pasos=$((total_pasos + 1)); fi
if [ "$SIN_PARIDAD" -eq 0 ]; then total_pasos=$((total_pasos + 1)); fi
if [ "$SIN_DOCUMENTOS" -eq 0 ]; then total_pasos=$((total_pasos + 1)); fi
if [ "$SIN_RIESGO" -eq 0 ]; then total_pasos=$((total_pasos + 1)); fi
if [ "$SIN_PERFILES" -eq 0 ]; then total_pasos=$((total_pasos + 2)); fi
if [ "$SIN_CRON" -eq 0 ]; then total_pasos=$((total_pasos + 1)); fi

# Directorio temporal propio: fuera del árbol de trabajo y limpiado al salir.
DIRECTORIO_TEMPORAL=""
limpiar_temporal() {
    if [ -n "$DIRECTORIO_TEMPORAL" ] && [ -d "$DIRECTORIO_TEMPORAL" ]; then
        rm -rf -- "$DIRECTORIO_TEMPORAL"
    fi
}
trap limpiar_temporal EXIT

imprimir_plan() {
    local numero=0

    printf 'Plan de carga: %d pasos habilitados de 7, en este orden.\n\n' "$total_pasos"
    if [ "$SIN_IMPORTACION" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. semilla    %s api/datos/importar.py --directorio datasets --incluir-alertas\n' \
            "$numero" "$PYTHON_API"
        printf '                 (DATABASE_URL del proceso hijo = %s oculto)\n' "$VARIABLE_DSN_RIESGO"
    fi
    if [ "$SIN_PARIDAD" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. paridad    %s api/datos/importar.py --directorio datasets --incluir-alertas --verificar\n' \
            "$numero" "$PYTHON_API"
        printf '                 (DATABASE_URL del proceso hijo = %s oculto)\n' "$VARIABLE_DSN_RIESGO"
    fi
    if [ "$SIN_DOCUMENTOS" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. catálogo   %s api/datos/cargar_documentos.py --directorio datasets\n' \
            "$numero" "$PYTHON_API"
        printf '                 (DATABASE_URL del proceso hijo = %s oculto)\n' "$VARIABLE_DSN_RIESGO"
    fi
    if [ "$SIN_RIESGO" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. riesgo     %s api/ml/publicar.py --metricas\n' "$numero" "$PYTHON_ML"
    fi
    if [ "$SIN_PERFILES" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. perfiles   %s api/ml/kmeans.py --exportar-destino <temporal>/perfil_vuelo.csv\n' \
            "$numero" "$PYTHON_ML"
        numero=$((numero + 1))
        printf '  %d. perfiles   %s api/ml/cargar_perfiles.py --datos <temporal>/perfil_vuelo.csv\n' \
            "$numero" "$PYTHON_API"
    fi
    if [ "$SIN_CRON" -eq 0 ]; then
        numero=$((numero + 1))
        printf '  %d. agenda     psql <DSN oculto> -v ON_ERROR_STOP=1 -c '"'"'select public.activar_cron_simulacion();'"'"'\n' \
            "$numero"
    fi

    if [ "$SIN_IMPORTACION" -eq 1 ]; then
        printf '\nOmitido: semilla (--sin-importacion).\n'
    fi
    if [ "$SIN_PARIDAD" -eq 1 ]; then
        printf 'Omitido: paridad (--sin-paridad).\n'
    fi
    if [ "$SIN_DOCUMENTOS" -eq 1 ]; then
        printf 'Omitido: catálogo del Copiloto (--sin-documentos).\n'
    fi
    if [ "$SIN_RIESGO" -eq 1 ]; then
        printf 'Omitido: riesgo (--sin-riesgo).\n'
    fi
    if [ "$SIN_PERFILES" -eq 1 ]; then
        printf 'Omitido: perfiles por vuelo, exportación y carga (--sin-perfiles).\n'
    fi
    if [ "$SIN_CRON" -eq 1 ]; then
        printf 'Omitido: agenda (--sin-cron).\n'
    fi
}

if [ "$SECO" -eq 1 ]; then
    printf '%s · modo seco: no pide DSN, no conecta, no escribe archivos y no toca la base.\n\n' \
        "$NOMBRE_SCRIPT"
    imprimir_plan
    printf '\nPaso previo que no ejecuta este script: select public.inicializar_simulacion();\n'
    printf 'sin él, el paso de la agenda responde LAT03 y no agenda nada.\n'
    exit 0
fi

# --- Precondiciones ---------------------------------------------------------

dsn_vacio() {
    local valor="${1-}"
    [ -z "${valor//[[:space:]]/}" ]
}

if [ "$SIN_IMPORTACION" -eq 0 ] || [ "$SIN_PARIDAD" -eq 0 ] || [ "$SIN_DOCUMENTOS" -eq 0 ] \
    || [ "$SIN_RIESGO" -eq 0 ] \
    || [ "$SIN_CRON" -eq 0 ]; then
    if dsn_vacio "${PUNTAJE_RIESGO_DSN-}"; then
        printf 'error: falta la variable de entorno %s.\n' "$VARIABLE_DSN_RIESGO" >&2
        printf '       Exporta el DSN del rol confiable en esta terminal y vuelve a ejecutar:\n' >&2
        printf '         export %s='"'"'<dsn del rol confiable>'"'"'\n' "$VARIABLE_DSN_RIESGO" >&2
        printf '       El DSN no se acepta por argumentos y nunca se imprime.\n' >&2
        printf '       Para ver el plan sin credenciales: %s --seco\n' "$NOMBRE_SCRIPT" >&2
        exit 2
    fi
fi

if [ "$SIN_PERFILES" -eq 0 ]; then
    if dsn_vacio "${PERFIL_VUELO_DSN-}"; then
        printf 'error: falta la variable de entorno %s.\n' "$VARIABLE_DSN_PERFILES" >&2
        printf '       Exporta el DSN del rol confiable en esta terminal y vuelve a ejecutar:\n' >&2
        printf '         export %s='"'"'<dsn del rol confiable>'"'"'\n' "$VARIABLE_DSN_PERFILES" >&2
        printf '       El DSN no se acepta por argumentos y nunca se imprime.\n' >&2
        printf '       Para ver el plan sin credenciales: %s --seco\n' "$NOMBRE_SCRIPT" >&2
        exit 2
    fi
fi

if [ "$SIN_IMPORTACION" -eq 0 ] || [ "$SIN_PARIDAD" -eq 0 ] || [ "$SIN_DOCUMENTOS" -eq 0 ] \
    || [ "$SIN_PERFILES" -eq 0 ]; then
    if [ ! -x "$PYTHON_API" ]; then
        printf 'error: no existe el intérprete %s (o no es ejecutable).\n' "$PYTHON_API" >&2
        printf '       Crea el entorno de api/ (APLICACION.md §0) o define PYTHON_API con su ruta.\n' >&2
        exit 2
    fi
fi

if [ "$SIN_RIESGO" -eq 0 ] || [ "$SIN_PERFILES" -eq 0 ]; then
    if [ ! -x "$PYTHON_ML" ]; then
        printf 'error: no existe el intérprete %s (o no es ejecutable).\n' "$PYTHON_ML" >&2
        printf '       Crea el entorno de lote de api/ml/ o define PYTHON_ML con su ruta.\n' >&2
        exit 2
    fi
fi

if [ "$SIN_CRON" -eq 0 ] && ! command -v psql >/dev/null 2>&1; then
    printf 'error: no se encontró psql en el PATH.\n' >&2
    printf '       Instala el cliente de PostgreSQL (paquete postgresql-client) y reintenta.\n' >&2
    exit 2
fi

if [ "$total_pasos" -eq 0 ]; then
    printf '%s · todos los pasos están omitidos por banderas: no hay nada que hacer.\n' "$NOMBRE_SCRIPT"
    exit 0
fi

DIRECTORIO_TEMPORAL=$(mktemp -d "${TMPDIR:-/tmp}/aplicar_datos.XXXXXX")
readonly CSV_PERFILES="${DIRECTORIO_TEMPORAL}/perfil_vuelo.csv"

cd -- "$DIRECTORIO_RAIZ"

printf '%s · DSN leídos de %s y %s (no se imprimen).\n' \
    "$NOMBRE_SCRIPT" "$VARIABLE_DSN_RIESGO" "$VARIABLE_DSN_PERFILES"
imprimir_plan

# --- Ejecución de los pasos -------------------------------------------------
#
# Cada paso se anuncia con su comando real (sin secretos) y su salida se deja
# tal cual en la terminal: los cargadores ya sanean sus propios mensajes. Ante
# un fallo se imprime el comando que falló, su código y se detiene la secuencia.

ejecutar_paso() {
    local numero="$1"
    local titulo="$2"
    local visible="$3"
    local estado=0

    shift 3
    printf '\n[%s/%s] %s\n' "$numero" "$total_pasos" "$titulo"
    printf '        $ %s\n' "$visible"
    "$@" || estado=$?
    if [ "$estado" -ne 0 ]; then
        printf '\nerror: falló el paso %s de %s (%s); la secuencia se detuvo.\n' \
            "$numero" "$total_pasos" "$titulo" >&2
        printf '       comando: %s\n' "$visible" >&2
        printf '       código de salida: %d\n' "$estado" >&2
        printf '       Los DSN no se imprimen. Corrige la causa y repite la corrida:\n' >&2
        printf '       los pasos anteriores son idempotentes y no duplican filas.\n' >&2
        exit "$estado"
    fi
}

paso=0

if [ "$SIN_IMPORTACION" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'semilla' \
        "${PYTHON_API} api/datos/importar.py --directorio datasets --incluir-alertas" \
        env DATABASE_URL="$PUNTAJE_RIESGO_DSN" \
        "$PYTHON_API" api/datos/importar.py --directorio datasets --incluir-alertas
fi

if [ "$SIN_PARIDAD" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'paridad' \
        "${PYTHON_API} api/datos/importar.py --directorio datasets --incluir-alertas --verificar" \
        env DATABASE_URL="$PUNTAJE_RIESGO_DSN" \
        "$PYTHON_API" api/datos/importar.py --directorio datasets --incluir-alertas --verificar
fi

if [ "$SIN_DOCUMENTOS" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'catálogo' \
        "${PYTHON_API} api/datos/cargar_documentos.py --directorio datasets" \
        env DATABASE_URL="$PUNTAJE_RIESGO_DSN" \
        "$PYTHON_API" api/datos/cargar_documentos.py --directorio datasets
fi

if [ "$SIN_RIESGO" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'riesgo' \
        "${PYTHON_ML} api/ml/publicar.py --metricas" \
        "$PYTHON_ML" api/ml/publicar.py --metricas
fi

if [ "$SIN_PERFILES" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'perfiles (exportación)' \
        "${PYTHON_ML} api/ml/kmeans.py --exportar-destino ${CSV_PERFILES}" \
        "$PYTHON_ML" api/ml/kmeans.py --exportar-destino "$CSV_PERFILES"

    paso=$((paso + 1))
    ejecutar_paso "$paso" 'perfiles (carga)' \
        "${PYTHON_API} api/ml/cargar_perfiles.py --datos ${CSV_PERFILES}" \
        "$PYTHON_API" api/ml/cargar_perfiles.py --datos "$CSV_PERFILES"
fi

if [ "$SIN_CRON" -eq 0 ]; then
    paso=$((paso + 1))
    ejecutar_paso "$paso" 'agenda' \
        "psql <DSN oculto> -v ON_ERROR_STOP=1 -c 'select public.activar_cron_simulacion();'" \
        psql "$PUNTAJE_RIESGO_DSN" -v ON_ERROR_STOP=1 \
        -c 'select public.activar_cron_simulacion();'
fi

printf '\n%s · %d pasos completados. Repetir la corrida no duplica filas ni agenda.\n' \
    "$NOMBRE_SCRIPT" "$total_pasos"
printf 'Comprobación siguiente: APLICACION.md §4.2 (cron.job y cron.job_run_details).\n'
exit 0
