# `api/datos/DESPLIEGUE.md` · variables y migraciones del despliegue

Contrato operativo de la unidad **T23** (`S3`·`S5` de
`odd/tasks/backend-equipaje.md`): qué variables de entorno necesita el servicio
para arrancar en Railway, en qué orden se definen, qué migraciones se aplican y
en qué orden, y cómo comprobar que el despliegue quedó sano.

La §3 añade el contrato de la **imagen** que Railway construye desde
`api/Dockerfile` (**T27**): comandos de build y de arranque, ruta del
healthcheck y la regla de que la imagen no lleva credenciales.

La fuente normativa sigue siendo `AGENT.md` (§3, §4, §8). Este documento **no**
cambia rutas, contratos ni modelos: describe cómo se configura lo que ya está
commiteado.

**Los valores viven en Railway/Vercel, nunca en el repositorio.** No se versionan
`.env`, credenciales, `DATABASE_URL`, claves de Supabase ni `OPENCODE_GO_API_KEY`;
tampoco se copian a capturas, cuadernos o este archivo.

## Plantilla versionable: `env.example`

En la raíz del repositorio está `env.example`: la plantilla versionable de esta
lista. Contiene **solo nombres** de variables, agrupados por componente (servicio,
base de datos, autenticación, HTTP, clasificador opcional, cargas offline y
frontend), con una línea de comentario por variable que dice qué es, si es
obligatoria y quién la lee. No lleva valores reales ni secretos: los únicos
valores presentes son los que ya son públicos por ser el valor por defecto.

Los **valores reales viven solo en Railway** (servicio web y lotes) **y en
Vercel** (`VITE_API_BASE_URL`), y nunca en el repositorio. El repositorio ignora
`.env` y `.env.*`, así que la plantilla se versiona como `env.example` y se copia
a un archivo local no versionado con prefijo `.env`, que jamás se confirma.

---

## 1. Variables de entorno, en orden

El servicio lee la configuración **solo** del entorno. Las cinco primeras son
obligatorias en cualquier despliegue funcional; las tres siguientes endurecen la
superficie del navegador; las del clasificador (8 a 12) son opcionales y se dejan
sin definir si no se usan; la 13 es del front y no la lee el servicio; y **las
cuatro últimas (14 a 17) tampoco las lee el servicio**: son de las herramientas
que ejecuta una persona (la aplicación del esquema y el aprovisionamiento de
identidades) y viven en su terminal, nunca en Railway.

| # | Variable | Obligatoria | Valor por defecto | Efecto y validación |
|---|---|---|---|---|
| 1 | `PORT` | Railway la inyecta | — | Puerto que `uvicorn` escucha (`--port $PORT`). El proceso no la lee; la usa el comando de arranque. |
| 2 | `ENTORNO` | Sí | `local` | `local`, `demo` o `produccion` (se compara en minúsculas y sin espacios). En `produccion` publica `/api/v1/docs` en **modo de solo consulta** (la Swagger UI no ejecuta peticiones, no manda el contrato al validador remoto y no recuerda credenciales), deshabilita `/api/v1/redoc` y **publica HSTS**; fuera de `produccion` la documentación es interactiva, ReDoc está disponible y no hay `Strict-Transport-Security`. |
| 3 | `DATABASE_URL` | Sí para las rutas de datos | — | DSN del pooler de Supabase. El login debe ser **no privilegiado** y disfrutar de los privilegios de `api_app` (§8): nunca `service_role` ni el propietario de las tablas. Sin ella, `/salud` responde y las rutas de datos fallan cerradas con `503 DEPENDENCIA_NO_DISPONIBLE`. |
| 4 | `SUPABASE_URL` | Sí | — | Origen `https` del proyecto Supabase, sin ruta, credenciales, consulta ni fragmento. De ella se derivan el emisor (`/auth/v1`) y el JWKS; un token nunca elige su URL de claves (§8). |
| 5 | `SUPABASE_JWT_AUD` | No | `authenticated` | Audiencia esperada del JWT. Un token con otra `aud` es `401 NO_AUTENTICADO`. |
| 6 | `LATAM_ORIGENES_PERMITIDOS` | Sí para el front | cadena vacía | Lista separada por comas de **orígenes `https`** que pueden llamar desde el navegador, por ejemplo `https://piloto.vercel.app,https://admin.example.com`. Se normaliza el host y se ignora un `/` final. Los elementos que no sean origen `https` —incluido `*`— se descartan. **Lista vacía (o ausente) = sin CORS**: el servicio no responde preflight ni publica cabeceras `Access-Control-Allow-*`. Nunca se publica comodín. |
| 7 | `LATAM_CUERPO_MAXIMO_BYTES` | No | `65536` (64 KiB) | Tope del cuerpo de una petición. Un cuerpo mayor se rechaza con el sobre único, `400 PETICION_INVALIDA` y `detalle {campo: "cuerpo", motivo: "demasiado_grande"}` antes de ejecutar la ruta y antes de abrir el pool. Un valor no entero o `<= 0` vuelve al valor por defecto. |
| 8 | `COPILOTO_CLASIFICADOR` | No | automático | Interruptor **tri-estado** del clasificador externo del Copiloto (§6.2). Ausente o vacío = **automático**: la presencia de `OPENCODE_GO_API_KEY` decide, como en el cuaderno. `1`, `true`, `si`/`sí`, `on` o `yes` (sin distinguir mayúsculas ni espacios de borde) lo **encienden**; `0`, `false`, `no`, `off` o cualquier otro valor explícito lo **apagan** (falla cerrado). Con el interruptor apagado, sin clave o con configuración inválida el servicio responde `modo: "ESTRUCTURADO"` sin construir cliente. **Advertencia de privacidad:** encenderlo **saca del despliegue** la pregunta enmascarada de un pasajero (`[código]`/`[dato]`) hacia un tercero; si la política de datos del piloto no admite esa transferencia, se deja sin `COPILOTO_CLASIFICADOR` y sin clave, o directamente con `0`. |
| 9 | `OPENCODE_GO_API_KEY` | Sí para encender | — | Clave del proveedor del clasificador. Es un secreto de Railway: nunca en el repositorio ni en el front. |
| 10 | `OPENCODE_GO_BASE_URL` | No | `https://api.deepseek.com` | URL base `https` del API compatible con OpenAI, sin credenciales, consulta ni fragmento; el servicio añade `/chat/completions` salvo que ya lo traiga. `https://opencode.ai/zen/go/v1` es el ejemplo alterno documentado. Una URL inválida deja el clasificador apagado (`modo: "ESTRUCTURADO"`). |
| 11 | `OPENCODE_GO_MODEL` | No | `deepseek-flash` | Modelo que el proveedor debe usar; el del cuaderno es el valor por defecto y otro identificador configurable debe confirmarse contra el catálogo del proveedor. |
| 12 | `OPENCODE_GO_TIMEOUT_SEGUNDOS` | No | `15` (segundos) | Espera máxima por petición al proveedor. Un valor ausente, no numérico, cero o negativo vuelve al valor por defecto; un *timeout* cae a `RESPALDO_ESTRUCTURADO` y sigue la recuperación local. |
| 13 | `VITE_API_BASE_URL` | Solo en Vercel | — | URL pública del API en Railway, usada por el build del front (`web/`) y por la generación de tipos desde `/api/v1/openapi.json`. Es pública, no un secreto; no la lee el servicio. |
| 14 | `SUPABASE_SERVICE_KEY` | Solo para el aprovisionamiento | — | Clave de **servicio** del proyecto Supabase (panel → Authentication → API Keys). La leen **solo** `api/datos/usuarios.py` y `api/datos/titulares.py`; el servicio web no la lee ni la necesita. Es un secreto de la terminal de quien opera: nunca en el repositorio, en una captura ni en un `.env` versionado, y las dos herramientas se niegan a correr si parece la clave pública (`sb_publishable_…` o un JWT con `role: "anon"`). |
| 15 | `LATAM_CLAVE_DEMO` | Solo para el aprovisionamiento | — | Contraseña compartida de las cinco cuentas de demostración, mínimo 8 caracteres. `usuarios.py` la lee del **nombre de variable** que recibe `--contrasena-env` (no hay bandera que acepte la contraseña), así que el nombre lo elige quien opera; el convenio del piloto es `LATAM_CLAVE_DEMO`. Es obligatoria para `--sembrar` y para `crear`, y es un secreto que nunca va al repositorio. |
| 16 | `TITULAR_DSN` | Solo para el aprovisionamiento | — | DSN del **rol confiable** para el registro de operadores (`public.registrar_operador(...)`) y para asignar el titular de unas pocas maletas. Lo leen **solo** `api/datos/usuarios.py` y `api/datos/titulares.py`; nunca el login del API (`api_app`). Sin él, `usuarios.py` funciona para Auth pero avisa que el registro de `public.operador` no se actualizó, y `titulares.py` se detiene con `falta TITULAR_DSN`: es su única fuente de conexión. Es un secreto que nunca se versiona. |
| 17 | `APLICAR_DSN` | Solo para aplicar el esquema | — | DSN del **rol confiable** (dueño de las migraciones o miembro de `service_role`) que aplican las migraciones. Lo lee **solo** `api/datos/aplicar_esquema.sh`, nunca por argumentos y nunca se imprime; sin él el script falla cerrado antes de conectar. Es un secreto de la terminal y jamás va al repositorio. |

El pool de Postgres fija además, en el código y no por entorno, un
`statement_timeout` de **5000 ms** por sentencia/transacción
(`app/db/pool.py::TIEMPO_MAXIMO_SENTENCIA_MS`). Es deliberado que no exista una
variable para desactivarlo: una consulta lenta se cancela y la ruta publica el
error del catálogo en lugar de dejar la petición colgada.

---

## 2. Bases de datos: migraciones en orden

Las migraciones viven en `api/migraciones/` y se aplican como propietario o
miembro de `service_role`, **nunca** con el login del API (`api_app`). Cada
archivo se aplica **una vez**, en el orden de esta lista: el número del nombre no
siempre coincide con el orden de dependencia.

| Orden | Archivo | Qué instala |
|---|---|---|
| 1 | `001_esquema.sql` | Esquema del corte: `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`, `caso_busqueda`, `lote_importacion` y el esquema `interno`. |
| 2 | `002_rls.sql` | RLS en todas las tablas de `public`, roles y políticas por rol (§8). |
| 3 | `003_alerta.sql` | Tabla `alerta` y sus políticas por aeropuerto. |
| 4 | `004_simulacion.sql` | Estado y replay de reloj de la simulación (§7.4). |
| 5 | `005_puntaje_riesgo.sql` | Puntaje de riesgo opcional al corte. |
| 6 | `006_consultas.sql` | Registro de consultas del Copiloto y sus funciones. |
| 7 | `007_publicacion_riesgo.sql` | Publicación del riesgo y decisiones de visibilidad asociadas. |
| 8 | `009_consulta_fuente_opcional.sql` | Reemplazo aditivo de `006`: permite `fuente: null` en los segmentos sin cita. **Va después de `006`** porque reemplaza su función de registro. |
| 9 | `010_generador.sql` | Generador vivo de operaciones y la función única de avance (`avanzar_simulacion_generador`). |
| 10 | `008_cron.sql` | Agenda `pg_cron`. **Va después de `010`**: requiere que exista `public.avanzar_simulacion_generador(...)`, `pg_cron` instalado y esta base como `cron.database_name`; si falta algo, falla cerrada y no deja objetos. |
| 11 | `011_decision_alerta.sql` | Decisión humana de una alerta: catálogo de estado ampliado y auditoría de solo anexado. Va después de `003` y del estado publicado por las anteriores. |
| 12 | `012_metricas_modelo.sql` | Auditoría de las métricas publicadas del modelo predictivo (`public.metricas_modelo`) y su única lectura acotada (`public.metricas_modelo_ultimas()`). Va **después de `011`**; depende solo de `001` y `002`, y consulta `003`/`005`/`007` únicamente si existen para informar la bandera `puntajes_legibles`. |
| 13 | `013_perfil_vuelo.sql` | Perfil retrospectivo por vuelo del lote K-Means (`interno.perfil_vuelo`, clave `vuelo_id`, FK a `public.vuelo`, append-only) y su única lectura acotada (`public.perfil_vuelo_de(text)`). Va **después de `012`**; depende solo de `001` (esquema `interno` y `public.vuelo`) y no usa `seguridad.*` ni ninguna otra unidad. |
| 14 | `014_operador_asignacion.sql` | Registro de operadores (`public.operador`), las columnas del reparto (`alerta.asignada_a`/`asignada_en`), el alta `public.registrar_operador(uuid, text, boolean)`, el despacho `public.asignar_alertas(integer)` y su activación `public.activar_cron_asignacion()`. Va **después de `008`** porque reutiliza `public.cron_identidad_confiable(text)`; **no agenda nada** al aplicarse. |
| 15 | `015_detector_alertas.sql` | Detector derivado del flujo de eventos: reemplaza la entrada de generación de `010` (que deja de crear casos y alertas), instala `public.detectar_alertas()` con sus reglas, cupos 3/6 y deduplicación, más su activación `public.activar_cron_deteccion()`. Va **después de `010`** y de `011`; **no agenda nada** al aplicarse. |
| 16 | `016_nombre_zona.sql` | `seguridad.nombre_zona(text, text)` (`security definer`: una fila por consulta, nunca el catálogo) para que el canal de pasajeros nombre la zona de su última lectura, con `EXECUTE` para `api_app` y revocada a `public`. Va **después de `002`** y, por posición en la cadena, **después de `015`**: se apoya en `seguridad.equipaje_visible(text)` y `seguridad.corte_utc()` de `002` y no usa objetos de `015`. |
| 17 | `017_documento_conocimiento.sql` | Muda el catálogo del Copiloto a `public.documento_conocimiento` y su lectura acotada. |
| 18 | `018_verdad_simulacion.sql` | Verdad del simulador: reemplaza `public.avanzar_simulacion_generador(...)` —la de `015`— para que escriba en `interno.verdad_simulacion` la etiqueta de cada maleta que fabrica, en la misma transacción que el hecho, y rellena con `fuente = 'RECONSTRUCCION'` la de las maletas ya fabricadas. **Va después de `015`** (falla cerrada con `LAT06` sin ella) y, por posición, al final: es el paso 18 del plan de `api/datos/aplicar_esquema.sh`. Reaplicarla es seguro. Ver `api/datos/GENERADOR.md` §14. |
| 19 | `019_riesgo_simulacion.sql` | Puntaje vivo de la simulación (S2 · T3): procedencia `SIMULACION_VIVO`/`vivo`, candidatos acotados, publicador sin tiempos del llamador y lector del panel con la rama viva. Va **después de `004`, `005`, `007` y `010`** (reloj del generador) y, por posición, después de `018`. **No está en el plan del instalador**: se aplica como paso independiente (§2.1). Reaplicarla es seguro. Ver `api/datos/RIESGO.md` §9. |

### 2.1 Aplicar `019` mientras el instalador no la incluye

`api/datos/aplicar_esquema.sh` enumera las migraciones hasta
`018_verdad_simulacion.sql` (paso 18) y **no** incluye
`019_riesgo_simulacion.sql`: su integración en el instalador no está aprobada y
sigue pendiente. Mientras tanto, el orden de despliegue es:

```bash
# una sola sesión de psql, con el mismo rol confiable del plan (APLICAR_DSN);
# nunca con el login del API.
# Cargar APLICAR_DSN previamente desde el entorno seguro de la terminal.
: "${APLICAR_DSN:?Falta el DSN del rol confiable}"
psql "$APLICAR_DSN" -v ON_ERROR_STOP=1 -f api/migraciones/019_riesgo_simulacion.sql
```

- Se aplica **después** de la cadena vigente (que ya incluye `004`, `005`,
  `007` y `010`) y **antes** de arrancar el trabajo de `api/ml` (§3.1): sin la
  migración, las funciones del publicador no existen y el trabajo falla cerrado.
- La migración es idempotente: reaplicarla solo reemplaza funciones, recrea las
  dos restricciones de procedencia y repite concesiones; no crea tablas ni
  reescribe filas.
- **Delta de integración pendiente (no aplicado aquí).** El cambio sería una
  entrada más en `ORDEN_MIGRACIONES` (`019_riesgo_simulacion`, después de
  `018_verdad_simulacion`), su actualización de `TOTAL_MIGRACIONES`/ayuda y la
  fila de este documento. `018` ya está cableada y verificada: es el paso 18 del
  plan que imprime `--seco`.

Comprobaciones antes de aplicar:

- El rol de conexión del API (`api_app`) no debe poder aplicar migraciones; se
  usa el propietario o `service_role` desde fuera del proceso web (§8).
- `008_cron.sql` exige la extensión `pg_cron` disponible en la base; si el
  proveedor no la tiene, se omite **esa** migración y el avance manual sigue
  funcionando con la misma función de `010`.
- Después de las migraciones se ejecuta el importador idempotente
  (`api/datos/importar.py`), que no es una migración y nunca escribe en
  `datasets/`.
- `012_metricas_modelo.sql` no carga métricas: la tabla nace vacía. **Publicar
  la auditoría es un paso de despliegue explícito**, después de importar la
  semilla y de publicar el puntaje de riesgo:

  ```bash
  # El DSN va SOLO por entorno (no hay bandera que lo acepte) y nunca se imprime.
  # Es el rol confiable: puede ser la MISMA base del API con otro rol, nunca su
  # misma conexión. Exporte además el del servicio para que la guarda compare.
  export PUNTAJE_RIESGO_DSN="$DSN_CONFIABLE"
  export DATABASE_URL="postgresql://api_login:...@<host>:5432/<base>"   # el del servicio
  api/ml/.venv/bin/python api/ml/publicar.py --metricas
  ```

  - `--metricas` registra la auditoría en `public.metricas_modelo` **después**
    del `COMMIT` de la evidencia, en su propia transacción. Es idempotente
    (`ON CONFLICT (modelo, version_modelo, particion, umbral) DO NOTHING`):
    repetir la corrida no duplica ni reescribe la fila, y el resumen informa
    `metricas_registradas: false`. Sin la bandera (o con `--sin-metricas`, su
    escapatoria explícita) el publicador no toca la auditoría.
  - **La guarda: no se reutiliza la conexión del API.** Compara la **conexión**
    —host normalizado, puerto, base y usuario—, no el texto ni el rol. Se niega
    cuando los cuatro coinciden, que es el accidente de
    `export PUNTAJE_RIESGO_DSN="$DATABASE_URL"` o copiar la cadena del servicio:
    código `3`, el mensaje `el destino de PUNTAJE_RIESGO_DSN es la conexión del
    API (DATABASE_URL: mismo host, puerto, base y usuario): la publicación exige
    una conexión propia y no se escribió nada` y cero escrituras. El rechazo
    ocurre **antes de conectar**: no se abre ningún socket. La **misma base con
    otro rol sí se permite** —es lo que este paso hace, porque la separación de
    privilegios es por rol (`APLICACION.md` §0.2) y porque el lector del API lee
    `public.metricas_modelo` de esa misma base, no de otra—. `localhost`,
    `127.0.0.1` y `::1` cuentan como el mismo host, y el esquema y el nombre de
    la base se comparan sin distinguir mayúsculas.
  - **Un destino que no se puede comparar se rechaza.** `service=<alias>`, un
    host con varios destinos (`host=a,b`), o un DSN sin host, sin base o sin
    usuario (libpq los resolvería con `PGHOST`/`PGDATABASE`/`PGUSER`) salen con
    código `3` y el mensaje `no se puede comprobar que el destino de
    PUNTAJE_RIESGO_DSN no sea la conexión del API (DATABASE_URL): declare host,
    base y usuario explícitos, sin service= ni host múltiple; no se escribió
    nada`. Un destino ilegible no es un permiso.
  - **La guarda es inerte sin `DATABASE_URL`.** Si esa variable no está en la
    terminal, no hay conexión del API con la que comparar y el paso no protege
    nada; por eso el bloque de arriba la exporta junto con el DSN del lote. La
    guarda no resuelve nombres ni abre sockets para comparar: compara cadenas.
  - **Qué cambia para el llamador.** Antes de esa corrida,
    `GET /api/v1/modelo/metricas` responde `404 NO_ENCONTRADO` con el sobre de
    error de §4.3: la tabla está vacía y el servicio no inventa ceros. Después,
    responde `200` con el último lote publicado —`version_modelo`, `umbral`,
    `filas_*`, `f2_validacion`, `ap_validacion`, los conteos observados,
    `calculado_en` y la bandera `puntajes_legibles`— y su `ETag`. Si la
    migración falta (o la lectura falla), la ruta responde
    `503 DEPENDENCIA_NO_DISPONIBLE`: un fallo de despliegue, nunca un `404`.
  - Dependencias y entorno del publicador: `api/ml/README.md`. Comando y orden
    completos del publicador, con la publicación del puntaje y su evidencia:
    `api/datos/RIESGO.md` §6. Pasos del pipeline offline en conjunto:
    `README.md` §9. `api/datos/GENERADOR.md` **no** es el lugar de estos
    trabajos: describe el generador **vivo** de la simulación, no los lotes
    offline.
- `012_metricas_modelo.sql` tampoco obliga a que el lote offline abra la base
  del API: **la auditoría se puede publicar como artefacto portable** y aplicarla
  después con un comando propio del despliegue. Es el camino que usa un
  despliegue en el que el lote se corre aparte (un portátil, CI, un Postgres
  desechable) y **nadie** quiere que el publicador tenga la conexión de la base
  viva:

  ```bash
  # 1) en el entorno del lote: publica contra SU almacén y emite el artefacto
  export PUNTAJE_RIESGO_DSN="host=127.0.0.1 port=5432 dbname=latam_lote user=lote_offline"
  api/ml/.venv/bin/python api/ml/publicar.py --metricas \
      --exportar-destino /tmp/metricas_modelo.json

  # 2) en el despliegue: el artefacto se aplica con su propio DSN
  export METRICAS_MODELO_DSN="$DSN_CONFIABLE"   # el rol confiable del despliegue
  api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json --seco
  api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json
  ```

  - **El artefacto** (JSON, marca `metricas_modelo/1`) lleva solo los agregados
    del lote: modelo, versión, umbral, partición, filas de las tres particiones,
    F2 y AP de validación y los conteos **observados** de puntajes y evidencias.
    No lleva ni un `equipaje_id`/`vuelo_id`, ni el instante del servidor
    (`calculado_en` lo fija el servidor de destino) ni la bandera
    `puntajes_legibles` (la calcula el lector del despliegue).
  - **El DSN de la carga se declara**, no se adivina: se lee **solo** de
    `METRICAS_MODELO_DSN`, nunca de `DATABASE_URL`, no hay bandera que lo acepte
    y nunca se imprime. Sin esa variable el cargador sale con código `3` y **no**
    escribe: no hay destino implícito.
  - **Idempotente por la clave del lote.** `ON CONFLICT (modelo,
    version_modelo, particion, umbral) DO NOTHING`: repetir la carga informa
    `insertados: 0`, no reescribe `calculado_en` y deja el mismo estado. El
    artefacto se valida completo **antes** de conectar; un archivo fuera de
    contrato sale con código `2` y no deja fila ni carga parcial.
  - **Cuál es la publicación vigente.** `calculado_en` lo fija el servidor al
    insertar, así que la fila más reciente es el último lote **cargado**, y es la
    que sirve `public.metricas_modelo_ultimas()` (ordena por `calculado_en desc,
    metrica_id desc`). El resumen del cargador lo publica en `vigente` y en
    `es_la_publicacion_vigente`: volver a cargar un lote anterior no lo vuelve a
    fechar —no escribe nada— y el resumen lo dice. Este cargador no escribe
    puntajes, no calcula métricas y no relaja la guarda del publicador.
  - **Qué cambia para el llamador.** Nada cambia en la ruta: el cargador escribe
    **una fila de auditoría**, no código ni configuración del servicio. Antes de
    la carga, `GET /api/v1/modelo/metricas` responde `404 NO_ENCONTRADO` con el
    sobre de error de §4.3; después responde `200` con el mismo `datos` de la
    lista de arriba —incluido `calculado_en` del lote cargado y su `ETag`—. Entre
    las dos respuestas no hay ningún comportamiento intermedio: el `404` antes,
    las métricas después. Si la migración falta, la ruta sigue respondiendo
    `503 DEPENDENCIA_NO_DISPONIBLE` y el cargador falla cerrado nombrando
    `012_metricas_modelo.sql`; nunca convierte un despliegue incompleto en un
    «no hay métricas».
  - Contrato del artefacto y del cargador: `api/datos/RIESGO.md` §8 y
    `api/ml/README.md`. Los conteos del artefacto son los que el lote observó en
    **su** almacén: la bandera `puntajes_legibles` del despliegue se calcula allí
    y puede seguir en `false` aunque el lote declare puntajes publicados.
- `013_perfil_vuelo.sql` no carga perfiles: `interno.perfil_vuelo` nace vacía y
  la llena el cargador offline desde el CSV que exporta `api/ml/kmeans.py
  --exportar-destino`:

  ```bash
  # plan sin conexión: valida el archivo completo y no escribe nada
  api/.venv/bin/python api/ml/cargar_perfiles.py --datos /tmp/perfil_vuelo.csv --seco

  # carga real contra un Postgres desechable (nunca la base viva)
  export PERFIL_VUELO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
  api/.venv/bin/python api/ml/cargar_perfiles.py --datos /tmp/perfil_vuelo.csv
  ```

  El DSN se toma **solo** de `PERFIL_VUELO_DSN` (no hay bandera que lo acepte),
  `datasets/` es de solo lectura y la carga es idempotente
  (`ON CONFLICT (vuelo_id) DO NOTHING`): repetir el archivo informa
  `insertados: 0`. Un vuelo fuera del catálogo falla el archivo completo, sin
  carga parcial. Mientras un vuelo no tenga perfil, `GET
  /api/v1/vuelos/{vuelo_id}/perfil` responde `404 NO_ENCONTRADO` —el mismo que
  para un vuelo inexistente—; si la migración falta, responde
  `503 DEPENDENCIA_NO_DISPONIBLE`. El perfil es **retrospectivo**: no es un
  puntaje de riesgo ni un insumo del Centinela (§6.1 de `AGENT.md`).

---

## 3. Imagen del contenedor: build, arranque y healthcheck (T27)

Railway construye y ejecuta el servicio **desde este repositorio**: la imagen
sale de `api/Dockerfile` con la raíz del repositorio como contexto, y el
contexto lo recorta `.dockerignore`. No hay pasos manuales de build: la
plataforma usa el `CMD` de la imagen como comando de arranque.

```bash
# build, desde la raíz del repositorio
docker build -f api/Dockerfile -t latam-equipaje-api .

# arranque local: PORT falso y sin DATABASE_URL (la salud no necesita base)
docker run --rm -e PORT=8765 -e ENTORNO=demo -p 127.0.0.1:8765:8765 latam-equipaje-api
```

Contrato de arranque de la imagen:

| Pieza | Valor | Nota |
|---|---|---|
| Comando | `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1` | `PORT` es el que inyecta la plataforma; sin ella vale `8000` (`env.example`). **Un solo worker**: el estado del proceso (pool perezoso, verificador JWT y cubos de §8) es en memoria; se escala por réplicas, no por workers. |
| Usuario | `10001:10001` (`servicio`), sin shell | El código y los datos quedan en solo lectura; el proceso no necesita escribir en disco. |
| Directorio de trabajo | `/app/api` | `PYTHONPATH=/app/api` fija el paquete `app`; el arranque no depende del `cwd`. |
| Healthcheck | **`/api/v1/salud`** (`GET`, sin token, sin base) | Responde `200` con el sobre de cinco claves (`ok`, `datos`, `error`, `meta`, `avisos`); es la ruta que debe configurarse como *healthcheck path* en Railway. Las rutas de datos fallan cerradas con `503 DEPENDENCIA_NO_DISPONIBLE` si falta la base, así que **no** sirven de sonda. |
| Dependencias | solo `[project].dependencies` de `api/pyproject.toml` | Se resuelven e instalan en una etapa de build; nunca los extras de prueba (`pruebas` → `httpx`) ni `scikit-learn`/`pandas` (el servicio no entrena ni infiere, `AGENT.md` §6.1). El build falla si el `pyproject` llegara a pedirlos. |

**Qué entra y qué no.** La imagen contiene el paquete `api/app/` y un único
archivo de datos: `datasets/agentes/base_conocimiento.json`. Los CSV semilla,
derivados, cuadernos, `web/`, `odd/`, `api/pruebas/`, `api/evaluacion/`,
`api/ml/`, `api/migraciones/` y los entornos virtuales quedan fuera del contexto
(`.dockerignore`).

**La fuente del catálogo en la petición es la base, no la imagen.** Desde
`api/migraciones/017_documento_conocimiento.sql` el catálogo de `AGENT.md` §6.2
vive en `public.documento_conocimiento` y el servicio lo lee con la función
acotada `public.documentos_conocimiento()` (`api/datos/DOCUMENTOS.md`). El JSON
sigue viajando en la imagen porque es **la fuente versionada del lote** y porque
sin `DATABASE_URL` el lector lo usa como camino explícito (pruebas unitarias y
capa pura del evaluador); con `DATABASE_URL` **no se abre**. Consecuencias para
este despliegue:

- **El catálogo es un prerrequisito de datos, como la semilla.** Un servicio
desplegado con la base aplicada y el catálogo sin cargar responde el fallo de
carga documental en la primera consulta al Copiloto; no hay caída silenciosa al
archivo. Se carga con `api/datos/cargar_documentos.py --directorio datasets`
(`APLICACION.md` §3.2), que es idempotente.
- La ruta del archivo por omisión no cambia, pero la resuelve el lector:
`api/app/servicios/documentos.py::RUTA_CATALOGO_POR_OMISION` (`parents[3]` desde
`/app/api/app` ⇒ `/app/datasets/agentes/base_conocimiento.json`). El router la
vuelve a publicar como alias en
`api/app/routers/copiloto.py::RUTA_BASE_CONOCIMIENTO`, así que la relación de
directorios entre servicio, pruebas e imagen no cambia.
- El chequeo directo sobre la imagen construida, **sin** base. La firma vigente
no toma ruta: `cargar_base_conocimiento()` lee el almacén cuando el proceso tiene
`DATABASE_URL` y cae al archivo versionado por omisión cuando no lo tiene. Forzar
un archivo concreto es cosa de `cargar_base_conocimiento_archivo(ruta)`:

```bash
docker run --rm --entrypoint python latam-equipaje-api -c "
from app.routers.copiloto import RUTA_BASE_CONOCIMIENTO as R
from app.servicios.documentos import (
    cargar_base_conocimiento as c,
    cargar_base_conocimiento_archivo as a,
)
b = c(); print(R, b.origen, len(b.documentos))
print(a(R).origen)"
# /app/datasets/agentes/base_conocimiento.json archivo 8
# archivo
```

Con `DATABASE_URL` en el entorno del contenedor, `c()` devuelve `origen`
`almacen` y **no** toca el archivo: es el camino del despliegue real.

**La imagen no lleva credenciales.** No hay `ARG`, `ENV` ni `COPY` con
`DATABASE_URL`, claves de Supabase, `OPENCODE_GO_API_KEY` ni tokens: todas
llegan por variables de entorno de Railway en tiempo de ejecución (§1).
`.dockerignore` excluye `.env`, `.env.*`, `*.pem`, `*.key`, `*.keystore`,
`.pi/` (incluido `.pi/mcp.json`) y los cuadernos, así que un archivo local con
secretos no puede colarse en la imagen ni por accidente. Publicar la imagen en
un registro no la convierte en almacén de secretos: la configuración viaja
aparte.

Comprobación local esperada (la que se ejecutó para esta unidad):

```bash
curl -sS -i http://127.0.0.1:8765/api/v1/salud    # 200 + sobre de cinco claves
curl -sS -o /dev/null -w '%{http_code}\n' \
  http://127.0.0.1:8765/api/v1/equipajes/BAG-000040/estado    # 401 NO_AUTENTICADO
```

Sin token, la ruta protegida responde `401 NO_AUTENTICADO` antes de abrir el
pool, igual que sin `DATABASE_URL`: el rechazo de autenticación no depende de la
base (§8).

---

### 3.1 Trabajo periódico del puntaje vivo (segundo servicio Railway)

El puntaje de la simulación no se calcula en una petición: es un **trabajo
one-shot** que se ejecuta por cron y escribe con el rol confiable. Tiene su
propia imagen y su propio servicio; no comparte la imagen del API (que prohíbe
`scikit-learn`).

| Pieza | Valor |
|---|---|
| Imagen | `api/ml/Dockerfile`, contexto = raíz del repositorio |
| Allowlist | `api/ml/Dockerfile.dockerignore`: BuildKit lo aplica **en lugar** del `.dockerignore` raíz; solo entran `api/ml/*.py`, `api/ml/requisitos.txt` y `datasets/derivados/ml_features.csv` |
| Comando | `python /app/api/ml/publicar_simulacion.py --limite 200` |
| Cadencia | `*/5 * * * *` (cada 5 minutos, `api/ml/railway.toml`), alineada con la franja del generador |
| DSN | **solo** `PUNTAJE_SIMULACION_DSN`, con un login miembro de `service_role`; nunca `DATABASE_URL` |
| Sin base | el proceso falla cerrado con código `3`; no arranca el API ni sirve HTTP |

```bash
# build local desde la raíz del repositorio
docker build -f api/ml/Dockerfile -t latam-riesgo-vivo .

# una pasada de prueba contra un Postgres desechable (one-shot)
docker run --rm -e PUNTAJE_SIMULACION_DSN="host=... dbname=... user=lote_offline" \
  latam-riesgo-vivo python /app/api/ml/publicar_simulacion.py --limite 20

# verificación sin red ni base: ayuda y plan (el segundo entrena sobre el CSV
# que viaja en la imagen y no abre conexión)
docker run --rm --network none latam-riesgo-vivo python /app/api/ml/publicar_simulacion.py --help
docker run --rm --network none latam-riesgo-vivo python /app/api/ml/publicar_simulacion.py --seco
```

Reglas del despliegue:

- **Idempotente y acotado.** Cada pasada repara evidencias pendientes y publica
  como mucho `--limite` candidatos; repetirla no duplica ni reescribe. Una
  pasada perdida se recupera en la siguiente, sin barrer la cola entera.
- **Sin retroactividad.** La base fija `observado_en`; el trabajo no puede
  declarar instantes. Una alerta anterior a la publicación sigue en
  `disponible: false` en el panel.
- **Nada de secretos en la imagen.** El DSN se inyecta como variable del
  servicio; no hay archivo `.env`, ni valor por omisión, ni lectura de
  `DATABASE_URL`. Los errores se sanean antes de imprimirse.
- **Empaquetado sin tocar el `.dockerignore` del API.** El archivo específico
  `api/ml/Dockerfile.dockerignore` es una **allowlist** que BuildKit aplica en
  lugar del `.dockerignore` raíz cuando se construye con `-f api/ml/Dockerfile`.
  Así el contexto de esta imagen recibe solo los módulos del lote y el CSV
  histórico, mientras el build del servicio del API conserva sus exclusiones
  (`api/ml`, `datasets/`, pruebas, secretos). Verificado localmente: build
  correcto desde la raíz; la imagen contiene solo `api/ml/*.py`,
  `api/ml/requisitos.txt` y `datasets/derivados/ml_features.csv`; `--help` y
  `--seco` corren con `--network none` y sin base; sin
  `PUNTAJE_SIMULACION_DSN` el proceso sale con código `3` sin abrir conexión.
  Sin el archivo específico, el build falla en el `COPY` (control negativo
  reproducido); no se editó el `.dockerignore` raíz.
- **Orden.** Primero la migración `019` (§2.1); después el servicio. Si el
  servicio arranca antes, el primer ciclo falla cerrado con código `3` sin
  escribir nada.
- **Prueba de la cadencia.** El trabajo escribe en el mismo Postgres del API; el
  panel de operadores solo muestra puntajes de alertas posteriores a la
  observación. No hay endpoint nuevo ni cambio de contrato en el API.


### 3.2 Frontend desde el fork de colaboración

En Vercel, conectar [Jenss-UNI/latam_airlines](https://github.com/Jenss-UNI/latam_airlines),
usar directorio raíz `web/`, compilación `npm run build` y salida `dist/`.
Definir `VITE_API_BASE_URL` con el origen HTTPS de Railway (sin `/api/v1`),
`VITE_SUPABASE_URL` y `VITE_SUPABASE_ANON_KEY` con valores públicos de Auth.
Agregar el origen HTTPS exacto del frontend a `LATAM_ORIGENES_PERMITIDOS`.
No configurar `VITE_DEMO_PASSWORD` en Vercel: Vite puede incorporar su valor
al JavaScript público. Mantener DSN y claves privilegiadas fuera del frontend.

GitHub registró despliegues satisfactorios de la API, el worker y dos proyectos
Vercel del fork para `d432644` (2026-12-02). Quedan por comprobar el dominio
definitivo, configuración efectiva y aceptación funcional.

## 4. Comprobaciones después de desplegar

Con `$API` como URL pública del servicio:

```bash
# 1. Salud: responde sin token y sin base.
curl -sS "$API/api/v1/salud"

# 2. Preflight del front declarado en LATAM_ORIGENES_PERMITIDOS.
curl -sS -i -X OPTIONS "$API/api/v1/copiloto/consultas" \
  -H "Origin: $ORIGEN_DEL_FRONT" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: authorization, idempotency-key, content-type"

# 3. Un origen no listado no debe recibir Access-Control-Allow-Origin.
curl -sS -i "$API/api/v1/salud" -H "Origin: https://origen-no-listado.example"

# 4. Cabeceras de endurecimiento en éxito y en error.
curl -sS -I "$API/api/v1/salud"
curl -sS -i "$API/api/v1/no-existe"

# 5. Rutas de datos sin token: el contrato responde 401 antes de abrir el pool.
curl -sS -i "$API/api/v1/rampa/ruta?origen=LIM01&destino=LIM06"

# 6. Documentación pública: la UI de producción llega en modo de solo consulta.
curl -sS "$API/api/v1/docs" | grep -E 'supportedSubmitMethods|validatorUrl|persistAuthorization'
```

Resultados esperados:

- `/salud` responde `200` con el sobre de cinco claves;
- el preflight del origen listado responde `200` con
  `Access-Control-Allow-Origin` **igual al origen**, los métodos
  `GET, POST, OPTIONS`, las cabeceras `Authorization, Idempotency-Key,
  If-None-Match, Content-Type` y `Access-Control-Max-Age: 600`;
- un origen no listado no recibe ninguna cabecera `Access-Control-Allow-*`;
- toda respuesta lleva `X-Content-Type-Options: nosniff` y
  `Referrer-Policy: no-referrer`; con `ENTORNO=produccion`, además,
  `Strict-Transport-Security: max-age=31536000; includeSubDomains`;
- con `ENTORNO=produccion`, `/api/v1/docs` responde `200` con la Swagger UI de
  **solo consulta** —`supportedSubmitMethods: []`, `validatorUrl: null` y
  `persistAuthorization: false`—, `/api/v1/redoc` responde `404` y
  `/api/v1/openapi.json` sigue disponible; fuera de `produccion` la misma UI es
  interactiva y no lleva esos tres parámetros;
- la documentación es pública y no cambia los permisos: un token es igual de
  obligatorio en `produccion` que en `local`, y sin él las rutas de datos
  responden `401 NO_AUTENTICADO` antes de abrir el pool;
- el what-if de rampa (`GET /api/v1/rampa/ruta`, `S12`) sin token responde
  `401 NO_AUTENTICADO` con el sobre de cinco claves, no `503`: la
  autenticación precede al almacén y la ruta nunca inventa una ruta A*.

Un `503 DEPENDENCIA_NO_DISPONIBLE` en las rutas de datos indica despliegue
(`DATABASE_URL` ausente, inalcanzable o con un login privilegiado), no un
recurso inexistente: el mensaje está saneado a propósito y no describe la
conexión.
