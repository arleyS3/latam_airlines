# Imagen del servicio `/api/v1` del piloto LATAM Equipaje (T27 · Railway).
#
# Contrato de la imagen, en una frase: arranca con `uvicorn app.main:app` como
# usuario no privilegiado, escucha en `$PORT`, trae **solo** las dependencias
# de ejecución del `pyproject.toml` commiteado y contiene el único archivo que
# el servicio lee en tiempo de ejecución fuera de Postgres: la base documental
# del Copiloto en `datasets/agentes/base_conocimiento.json`.
#
# Contexto de build = la raíz del repositorio (`AGENT.md` §3), porque el código
# vive en `api/` y el JSON en `datasets/`:
#
#     docker build -f api/Dockerfile -t latam-equipaje-api .
#
# La ruta del JSON no se elige aquí: el lector la resuelve en
# `api/app/servicios/documentos.py` como constante propia
# (`RUTA_CATALOGO_POR_OMISION` = `Path(__file__).resolve().parents[3] /
# "datasets" / "agentes" / "base_conocimiento.json"`), y
# `api/app/routers/copiloto.py` solo la republica como alias
# (`RUTA_BASE_CONOCIMIENTO`). Con la app en `/app/api/app`, `parents[3]` es
# `/app`, así que el archivo tiene que quedar en
# `/app/datasets/agentes/base_conocimiento.json` — exactamente lo que copia la
# etapa `servicio` más abajo. Mover o renombrar esa copia rompe el Copiloto en
# cualquier proceso sin `DATABASE_URL` (pruebas unitarias y capa pura del
# evaluador) con un fallo de carga en la primera consulta, no al arrancar; con
# almacén configurado el catálogo se lee de `public.documento_conocimiento` y
# este archivo no se abre.

# ---------------------------------------------------------------------------
# Etapa 1 · constructor: resuelve e instala las dependencias de ejecución.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS constructor

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

# `pyproject.toml` se copia antes que el código: es la única entrada de esta
# capa y así el build reutiliza la instalación mientras no cambien las
# dependencias.
COPY api/pyproject.toml /tmp/api-pyproject.toml

# Las dependencias salen de `[project].dependencies`, la única lista
# commiteada. No se instalan extras opcionales (`pruebas` → `httpx`) ni el
# proyecto como paquete: `api/pyproject.toml` no declara backend de build y el
# servicio se sirve desde el árbol de trabajo, no desde `site-packages`.
# La guarda falla el build si el `pyproject` llegara a pedir dependencias de
# entrenamiento o de prueba: el servicio no entrena ni infiere (`AGENT.md`
# §6.1), así que ni `scikit-learn` ni `pandas` tienen lugar en esta imagen.
RUN python -c "\
import pathlib, sys, tomllib; \
deps = tomllib.loads(pathlib.Path('/tmp/api-pyproject.toml').read_text(encoding='utf-8'))['project']['dependencies']; \
prohibidas = ('scikit-learn', 'sklearn', 'pandas', 'httpx', 'pytest', 'notebook'); \
sobran = [d for d in deps if any(p in d.lower() for p in prohibidas)]; \
sys.exit(f'dependencia no permitida en la imagen: {sobran}') if sobran else None; \
pathlib.Path('/tmp/requirements-runtime.txt').write_text('\n'.join(deps) + '\n', encoding='utf-8'); \
print('dependencias de ejecución:', ', '.join(deps))" \
 && python -m pip install --prefix=/instalado --requirement /tmp/requirements-runtime.txt

# ---------------------------------------------------------------------------
# Etapa 2 · servicio: imagen final sin herramientas de build ni cachés de pip.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS servicio

# `PYTHONPATH` fija el paquete `app`: el arranque no depende del directorio de
# trabajo ni de cómo uvicorn inserte `sys.path`.
# `PYTHONDONTWRITEBYTECODE`: el usuario del servicio no escribe en la imagen.
# `PORT=8000` es el valor por defecto documentado en `env.example`; Railway
# inyecta el suyo y el comando de arranque lo expande.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/api \
    PORT=8000

# Usuario sin privilegios (sin shell de login) y sin acceso de escritura al
# código: el servicio solo lee. UID/GID fijos para que el runtime sea estable.
RUN groupadd --gid 10001 servicio \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin servicio

# Dependencias instaladas en la etapa anterior, en la ruta que ya está en
# `sys.path` de la imagen base.
COPY --from=constructor /instalado /usr/local

# Layout del servicio: <raíz>/api/app y <raíz>/datasets/agentes/…, la misma
# relación de la que depende `RUTA_CATALOGO_POR_OMISION` del lector
# (`app.servicios.documentos`; el router la republica como
# `RUTA_BASE_CONOCIMIENTO`, ver cabecera).
WORKDIR /app/api
COPY api/app /app/api/app
COPY datasets/agentes/base_conocimiento.json /app/datasets/agentes/base_conocimiento.json

# Solo lectura para el proceso: nada que el servicio escriba en disco.
RUN chmod --recursive a-w /app

USER 10001:10001

# Puerto del servicio; Railway enruta el `PORT` que inyecta, no este valor.
EXPOSE 8000

# Un solo worker a propósito: el estado del proceso (pool perezoso de psycopg,
# verificador JWT/JWKS y limitador de cubos de `app.state`) vive en memoria y
# está dimensionado para un proceso (§3, §8). El escalado es horizontal por
# réplicas, no por workers. `exec` deja a uvicorn como PID 1 para que reciba
# `SIGTERM` en el apagado. Healthcheck público: `GET /api/v1/salud`.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1"]
