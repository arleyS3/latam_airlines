# Imagen del trabajo periódico del puntaje vivo de la simulación (S2 · T3).
#
# Contrato, en una frase: arranca un proceso **one-shot** que ejecuta
# `api/ml/publicar_simulacion.py` con el modelo SVM real, escribe en Postgres con
# un login confiable y termina; no sirve HTTP, no arranca el API y no contiene la
# imagen del servicio.
#
# Contexto de build = la raíz del repositorio, igual que `api/Dockerfile`:
#
#     docker build -f api/ml/Dockerfile -t latam-riesgo-vivo .
#
# (El archivo `api/ml/Dockerfile.dockerignore` es la allowlist del contexto.)
#
# Contexto y allowlist: este Dockerfile tiene su propio
# `api/ml/Dockerfile.dockerignore`, que BuildKit aplica **en lugar** del
# `.dockerignore` de la raíz cuando se construye con `-f api/ml/Dockerfile`. El
# archivo específico excluye todo y re-incluye únicamente `api/ml/*.py`,
# `api/ml/requisitos.txt` y `datasets/derivados/ml_features.csv` (el CSV con el
# que `api/ml/riesgo.py` ajusta su contexto). El `.dockerignore` del servicio del
# API queda intacto: no se relaja para esta imagen y esta imagen no arrastra
# `.venv/`, pruebas, secretos ni el resto del repositorio. La prueba del
# empaquetado está en `api/datos/DESPLIEGUE.md` §3.1.
#
# Dependencias: las del lote (`api/ml/requisitos.txt`, fijadas) más `psycopg` 3
# con su rueda binaria; el trabajo no entrena ni descarga nada en ejecución, solo
# ajusta el mismo protocolo local sobre el CSV fijado.

# ---------------------------------------------------------------------------
# Etapa 1 · constructor: resuelve las dependencias de ejecución.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS constructor

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

COPY api/ml/requisitos.txt /tmp/requisitos.txt
RUN python -m pip install --prefix=/instalado \
        --index-url https://pypi.org/simple \
        --requirement /tmp/requisitos.txt \
 && python -m pip install --prefix=/instalado \
        --index-url https://pypi.org/simple \
        "psycopg[binary]==3.3.9"

# ---------------------------------------------------------------------------
# Etapa 2 · trabajo: imagen final sin herramientas de build ni cachés.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS trabajo

# Sin `.pyc` (el usuario no escribe en la imagen) y sin buffer de salida: el
# resumen JSON y los errores saneados llegan completos al log del cron.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/api/ml

# Usuario sin privilegios y sin acceso de escritura al código.
RUN groupadd --gid 10001 trabajo \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin trabajo

COPY --from=constructor /instalado /usr/local

WORKDIR /app
COPY api/ml /app/api/ml
COPY datasets/derivados/ml_features.csv /app/datasets/derivados/ml_features.csv

# Solo lectura para el proceso: todo el estado de la corrida vive en memoria y en
# la base; el trabajo no escribe archivos.
RUN chmod --recursive a-w /app

USER 10001:10001

# Un disparo por arranque: el cron de Railway invoca este comando y el proceso
# termina. `--limite` acota la pasada; `railway.toml` fija el mismo valor.
CMD ["python", "/app/api/ml/publicar_simulacion.py", "--limite", "200"]
