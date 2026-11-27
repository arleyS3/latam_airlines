# LATAM Equipaje (SCL–LIM) · arquitectura del sistema

Punto de entrada técnico: qué corre hoy, qué decide cada pieza y qué parte de la
documentación no describe el código. Cada afirmación lleva un `path:line` o una sección de
`api/datos/*.md`; cuando el documento y el código discrepan, manda el código y la
discrepancia queda en §11.

**Instantánea del 2026-11-27 (UTC), sobre `feat/backend-equipaje`.** El backend está terminado
en su alcance servido: **11 rutas** bajo `/api/v1`, **3 trabajos** de `pg_cron`, **2 lotes**
offline y la compuerta de evaluación en verde sobre la capa pura. El servicio de producción
`api` (proyecto `latam-equipaje-api`) respondió `GET /api/v1/salud` con **200** (`estado: ok`,
`version: 1.0.0`); la agenda está **activa y al día**, con tres trabajos desfasados cuyas
últimas corridas fueron 19:15, 19:16 y 19:17 UTC; y la simulación acumula **392 maletas
generadas** en **72 ejecuciones `CRON`** (§12.1, §13). Lo que el sistema **no** hace, y este
documento no lo disimula: el cron no alimenta al ML (§8.1), solo una de las cuatro familias del
cuaderno predictivo se sirve (§2.1) y `018_verdad_simulacion.sql` existe pero no está en el
plan automático de migraciones (§9, §11); peor aún, **la base desplegada no tiene aplicada esa
migración**: `interno.verdad_simulacion` está vacía y la función desplegada no escribe la
verdad (§9.1, §14.1). Una instantánea no es una garantía: describe ese instante, no el
comportamiento continuo del sistema (§14.3).

## 1. Qué es y para quién

Un servicio FastAPI (`api/app/`) sobre Postgres que sirve dos canales con la misma API y el
mismo sobre de respuesta, separados por el rol del JWT. El canal de **pasajero** es el
Copiloto: `POST /api/v1/copiloto/consultas` (`api/app/routers/copiloto.py:226`) recibe pregunta,
`equipaje_id` y corte, y devuelve segmentos `ESTADO` (última lectura confirmada al corte) y
`PROCEDIMIENTO` (documento citado), junto a `GET /api/v1/equipajes/{codigo}/estado`
(`api/app/routers/equipajes.py:211`). No recibe puntajes, riesgo, rampa ni ruta operativa: las
guardas de canal las rechazan antes de cualquier búsqueda
(`api/app/servicios/copiloto.py:478`; catálogo de guardas en `:134`).

El canal de **operador de aeropuerto** es el Centinela: lista y detalle de alertas de su
aeropuerto, decisión humana, what-if de cierre de tramo, avance de la simulación, métricas
publicadas, panel agregado de decisiones y perfil retrospectivo del vuelo
(`api/app/routers/rampa.py:137-141`, `api/app/routers/simulacion.py:93`,
`api/app/routers/modelo.py:79`, `api/app/routers/panel.py:83`,
`api/app/routers/vuelos.py:79`). **Once rutas** bajo `/api/v1`: el contrato de `meta.recurso`
las enumera una a una (`api/app/main.py:74-86`) y `main` monta ocho routers
(`api/app/main.py:139-146`); el cliente del repositorio es una SPA React que hace polling cada
15 s, 10 s con el panel activo (`web/src/api/usePolling.ts:29`, `:31`).

## 2. Arquitectura en una vista

```mermaid
flowchart LR
  subgraph CLIENTES["Clientes"]
    PAS["Pasajero<br/>rol pasajero"]
    OPE["Operador<br/>rol operador"]
  end
  API["FastAPI /api/v1<br/>11 rutas · sobre único"]
  subgraph ORQ["Orquestador del Copiloto"]
    S1["1 validar_peticion"]
    S2["2 resolver_canal"]
    S3["3 clasificar_intencion"]
    S4["4 recuperar_documento"]
    S5["5 componer_segmentos"]
  end
  LLM["LLM externo opcional<br/>egress único"]
  RET["Motor documental<br/>TF-IDF y coseno"]
  AST["Motor de rutas<br/>A*"]
  RSG["Lector de riesgo<br/>solo lectura"]
  PNL["Panel de decisiones<br/>solo agregados"]
  subgraph PGDB["Postgres"]
    PUB[("public.*")]
    INT[("interno.*")]
  end
  subgraph CRON["pg_cron · rejilla de 5 min"]
    C1["latam-avanzar-simulacion<br/>*/5"]
    C2["latam-asignar-alertas<br/>1-59/5"]
    C3["latam-detectar-alertas<br/>2-59/5"]
  end
  subgraph ART["Artefactos versionados<br/>datasets/ · salida de cuadernos"]
    CSV["CSV semilla y derivados<br/>+ base_conocimiento.json"]
    NB["Cuadernos<br/>generador y 4 .ipynb"]
  end
  subgraph OFFLINE["Lotes offline"]
    SVC["SVC riesgo<br/>api/ml"]
    KM["KMeans perfiles<br/>api/ml"]
    CAR["Cargadores<br/>documentos · verdad · métricas"]
  end
  PAS --> API
  OPE --> API
  API --> S1
  S1 --> S2 --> S3 --> S4 --> S5
  S4 --> RET
  S3 -.->|si está encendido| LLM
  S2 -.->|guarda de canal| S5
  S5 --> PUB
  API --> AST --> PUB
  API --> RSG --> PUB
  API --> PNL --> PUB
  C1 -->|genera operación| PUB
  C1 -.->|018: verdad| INT
  C2 -->|reparte alertas| PUB
  C3 -->|deriva casos y alertas| PUB
  NB -->|produce| CSV
  CSV -->|importador| PUB
  CSV -->|entrena| SVC
  CSV -->|agrupa| KM
  SVC -.->|publica puntaje| PUB
  KM -.->|carga perfiles| INT
  CAR -.->|carga| PUB
  PUB --- INT
```

Etiquetas cortas a propósito; el detalle está abajo. Cinco lecturas del dibujo, en orden de
importancia:

1. **Los pasos 1–4 no tienen arista a la base** (§4): el `400` y la guarda de canal ocurren
   antes de abrir el pool.
2. **La búsqueda lee la base, no los CSV**: el A* y el what-if arman el grafo con
   `public.nodo` y `public.conexion` en cada petición (`api/app/db/rampa.py:279-308`), así que
   lo que el cron genera es lo que el operador ve.
3. **Los cuadernos no se ejecutan en el servicio**: dejan artefactos versionados en
   `datasets/`, y los cargadores los insertan (§2.1, §9).
4. **El cron no alimenta al ML**: el lote `SVC`/`KMeans` entrena con `datasets/derivados/*.csv`
   (§8.1).
5. **Los lotes offline escriben filas que el servicio solo lee** (§6); el orquestador es uno
   solo para los dos pipelines (§11).

### 2.1 De los cuadernos al código

Los seis cuadernos de `notebooks/` no se ejecutan en el servicio. Cinco dejan **artefactos
versionados** en `datasets/` y uno (el de la API key) está ignorado por git. Esta es la
trazabilidad completa, cuaderno por cuaderno:

| Cuaderno | Qué produce o decide | Dónde vive hoy | Estado |
|---|---|---|---|
| `00_generar_datasets` (script de Colab) | `datasets/base/*.csv`, `busqueda/*.csv`, `agentes/*.csv`, `derivados/*.csv`, `agentes/base_conocimiento.json` y `notebooks/verdad_simulacion.csv` (ignorado) | Los CSV y el JSON están commiteados; la verdad se importa con `api/datos/cargar_verdad.py` (`api/datos/APLICACION.md` §3.7) | **Artefactos presentes y consumidos**; el generador no se re-ejecuta en el repositorio |
| `LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` | Cuatro algoritmos (BFS, DFS, Dijkstra, A*) y el cierre de un tramo | Solo **A\*** se sirve: `api/app/servicios/centinela.py:330`; el what-if de cierre en `api/app/servicios/cierre.py:342`. Dijkstra existe **solo como referencia de prueba** (`api/pruebas/paridad/test_referencias.py`), BFS y DFS no se implementan | **Parcial por diseño** (`api/app/servicios/centinela.py:24-26`) |
| `LATAM_Equipaje_Modelo_Predictivo.ipynb` | Cuatro familias (SVM, KNN, árbol, boosting), umbral F2 en validación y etiqueta `incidencia_final` | `api/ml/riesgo.py` reproduce **solo el SVM** (`:246`) con el mismo protocolo; la evidencia es `api/pruebas/ml/test_riesgo.py` | **Parcial: 1 de 4 familias** (§11) |
| `LATAM_Equipaje_Patrones_KMeans.ipynb` | Perfiles de vuelo con `k` por silueta y `k-means++` | `api/ml/kmeans.py:234-259`, exportación a CSV, `api/ml/cargar_perfiles.py` e `interno.perfil_vuelo` | **Reproducido y servido** en `GET /api/v1/vuelos/{vuelo_id}/perfil` |
| `LATAM_Equipaje_Sistema_Multiagente.ipynb` | Dos "agentes" y nueve escenarios de demo | Un orquestador determinista de cinco pasos (§4) sobre los dos canales, más los servicios puros de `centinela` y `copiloto_estado`; los escenarios se fijan en `api/evaluacion/casos.csv` y `ataques.csv` | **Reimplementado como servicio**, no como agentes (§11) |
| `LATAM_Equipaje_Sistema_Multiagente_con_api_key.ipynb` | El mismo prototipo con proveedor externo | El proveedor se reimplementó como **único** egress: `api/app/servicios/clasificador.py` (interruptor tri-estado, respaldo local) | **No versionado** (`.gitignore:25`); su comportamiento está cubierto por el clasificador y el arnés |

Lo que esto significa en una frase: **los cuadernos son la especificación y el origen de los
datos, no una pieza en ejecución**. El servicio reproduce lo que puede reproducir de forma
determinista y lo declara; lo que no reproduce (KNN, árbol, boosting, BFS, DFS, bucle de
agente) está en §11, no escondido.

## 3. Componentes por capa

| Capa | Módulo | Responsabilidad | ¿Toca la base? |
|---|---|---|---|
| `routers/` | `api/app/main.py` | Construye la app, monta routers, manejadores de error, límites y superficie HTTP | No |
| `routers/` | `equipajes`, `copiloto`, `rampa`, `simulacion`, `modelo`, `panel`, `vuelos` | Autentican, validan la entrada y delegan | Sí, vía `db/` (`api/app/routers/copiloto.py:284`) |
| `servicios/` | `orquestador.py` | Los cinco pasos del Copiloto y su traza (`api/app/servicios/orquestador.py:356`) | **No** en los pasos 1–4 |
| `servicios/` | `documentos.py` | Recuperación documental: normalización, n-gramas, TF-IDF, coseno | Sí, `EXECUTE` sobre `public.documentos_conocimiento()`; sin `DATABASE_URL` lee `base_conocimiento.json` |
| `servicios/` | `centinela.py`, `cierre.py` | A* y what-if de cierre sobre un `Grafo` recibido (`api/app/servicios/centinela.py:330`, `api/app/servicios/cierre.py:342`) | No |
| `servicios/` | `panel.py` | Agrega decisiones humanas ya autorizadas; no recalcula ni publica filas (`api/app/servicios/panel.py`; la ruta en `api/app/routers/panel.py`) | No |
| `servicios/` | `copiloto.py`, `copiloto_estado.py` | Guardas de canal y composición de segmentos | No |
| `servicios/` | `rampa.py`, `riesgo.py`, `estado.py`, `paginacion_rampa.py` | Composición pura del detalle, variante `riesgo` y estado al corte con solo lecturas `CONFIRMADO` | No |
| `servicios/` | `clasificador.py` | Único cliente de red del proceso; apagado por defecto | No |
| `db/` | `pool.py` + `copiloto`, `rampa`, `estado`, `decision`, `simulacion`, `vuelos`, `modelo`, `panel` | Repositorios con SQL explícito; única capa que abre conexión | **Sí** |
| `contrato/` | `sobre`, `errores`, `modelos`, `idempotencia`, `cache`, `rampa`, `copiloto`, `simulacion`, `vuelos`, `modelo`, `panel` | Sobre de cinco claves, catálogo de error, tipos Pydantic, `ETag` y huella | No |
| `seguridad/` | `jwt.py`, `jwks.py`, `dependencia.py`, `limites*.py`, `configuracion.py` | Token, claims de `app_metadata`, límite por principal | No |

`db/` es la frontera: el pool nace en la primera petición que lo necesita
(`api/app/db/pool.py:135-160`) y cada conexión lleva `statement_timeout` de 5 s
(`api/app/db/pool.py:121-131`).

## 4. El orquestador

Un módulo, cinco pasos nombrados y un catálogo cerrado de resultados (`ejecutado`, `omitido`,
`negado`, `respaldo`), en **dos llamadas**: `orquestar_consulta` hace 1–4
(`api/app/servicios/orquestador.py:356`) y `componer_respuesta` el 5 con el estado ya autorizado
(`api/app/servicios/orquestador.py:465`).

| # | Paso | Qué decide | ¿Puede omitirse? |
|---|---|---|---|
| 1 | `validar_peticion` | Pregunta vacía o > 450 caracteres, dos códigos `BAG-` distintos, corte futuro o sin zona, formato del `equipaje_id` (`api/app/servicios/orquestador.py:384-393`) | No |
| 2 | `resolver_canal` | Si una guarda de canal niega la pregunta: términos internos, temas ajenos, varios equipajes (`api/app/servicios/orquestador.py:396-415`) | No |
| 3 | `clasificar_intencion` | Si un proveedor externo elige una clave del catálogo cerrado (`api/app/servicios/orquestador.py:417-418`) | Sí: `omitido` con el proveedor apagado o sin configuración |
| 4 | `recuperar_documento` | Si hay cita defendible: similitud ≥ 0.24 y margen ≥ 0.06 (`api/app/servicios/orquestador.py:421-428`) | No; puede resultar `negado` |
| 5 | `componer_segmentos` | Qué `datos` se publican y en qué orden (`api/app/servicios/orquestador.py:480-497`) | Sí: con guarda activa la negativa ya viene redactada |

**Los pasos 1–4 corren antes de abrir el almacén.** La ruta llama a `orquestar_consulta` y
solo después crea el repositorio (`api/app/routers/copiloto.py:275`, `:284`): un `400` no toca
el pool y el proveedor externo nunca se consulta con una transacción abierta. El paso 5 sí
necesita la base, porque compone con el estado **proyectado al corte y autorizado**, y lo
hace dentro de la transacción del paso que registra la consulta.

Los dos cortes de secuencia son:

1. **Rechazo de la frontera pública** (`PeticionInvalida`): 400 antes de cualquier otra cosa, sin
   leer la base documental y **sin traza**, porque el registro vive en
   `api/app/servicios/orquestador.py:501`; la ruta traduce la excepción en
   `api/app/routers/copiloto.py:297`.
2. **Guarda de canal**: `orquestar_consulta` devuelve antes de tiempo
   (`api/app/servicios/orquestador.py:398-414`), los pasos 3 y 4 quedan `omitido` con el motivo
   de la guarda y el 5 también, porque no hay nada que componer
   (`api/app/servicios/orquestador.py:480-481`).

No son cortes: el proveedor caído deja el paso 3 en `respaldo` y la recuperación local sigue; la
falta de cita deja el paso 4 en `negado` y la respuesta queda solo con `ESTADO`.

## 5. El recuperador documental

| Pieza | Qué hace | Evidencia |
|---|---|---|
| Normalización | Minúsculas, sin acentos ni signos; el mismo texto para índice y consulta | `api/app/servicios/documentos.py:149` |
| Vectorizador | `char_wb` con `ngram_range=(3, 5)` sobre texto normalizado | `api/app/servicios/documentos.py:158` |
| Índice | TF-IDF con `smooth_idf` y normalización L2, construido una vez sobre el corpus | `api/app/servicios/documentos.py:363-394` |
| Puntuación | Coseno; la similitud de la consulta contra un documento es el máximo contra sus frases | `api/app/servicios/documentos.py:613-636` |
| Aceptación | Similitud ≥ **0.24** y margen ≥ **0.06** sobre el segundo documento; si no, no hay cita | `api/app/servicios/documentos.py:77-78`, `:637` |
| Catálogo | Cerrado: solo se cita un `DOC-00N` del catálogo aprobado; admite documentos nuevos y `preguntas_alternativas` sin cambiar código | `api/datos/ORQUESTACION.md` §3 |
| Carga | Perezosa y **una sola vez por app**, en `app.state`, con cerrojo de doble comprobación; el catálogo se lee de `public.documento_conocimiento` | `api/app/routers/copiloto.py:141-142`, `:162`; `api/app/servicios/documentos.py:568` |

La carga **no ocurre al arrancar**: `ciclo_de_vida` no abre nada (`api/app/main.py:105-117`), así
que la app responde `/api/v1/salud` sin base y sin haber leído el catálogo. Con `DATABASE_URL`
el catálogo sale de `public.documento_conocimiento` (`api/datos/cargar_documentos.py` lo carga;
`api/datos/DOCUMENTOS.md`); sin `DATABASE_URL` —pruebas unitarias y capa pura del evaluador—
se lee el archivo, y `BaseConocimiento.origen` dice cuál fue. En la imagen el archivo sigue
viajando en `/app/datasets/agentes/base_conocimiento.json` como lote versionado, pero un `COPY`
mal recortado **ya no** afecta a la petición: lo que la rompe es una tabla sin cargar, y lo hace
en la **primera consulta**, no en el arranque (`api/datos/DESPLIEGUE.md` §3). El vectorizador es
una reimplementación con biblioteca estándar, no `sklearn` (§11).

## 6. Los modelos

### 6.1 Riesgo: SVC, extremo a extremo

| Etapa | Decisión | Evidencia |
|---|---|---|
| Entrada | `datasets/derivados/ml_features.csv`, el artefacto del cuaderno; el lote **no** lee la base viva | `api/ml/riesgo.py:111-112` |
| Predictoras | 6 numéricas (anticipación, peso, equipajes del vuelo, escaneos confirmados, clasificación en origen, minutos desde el último escaneo) y 4 categóricas (tipo, hora programada, día, mes) | `api/ml/riesgo.py:70-84` |
| Etiqueta | `incidencia_final`, solo para ajustar y fijar el umbral | `api/ml/riesgo.py:68` |
| Preprocesamiento | Mediana + `StandardScaler` en numéricas; moda + `OneHotEncoder(handle_unknown="ignore")` en categóricas | `api/ml/riesgo.py:208-235` |
| Modelo | `SVC(kernel="rbf", C=0.1, class_weight="balanced", cache_size=256)` | `api/ml/riesgo.py:246` |
| Partición | El `Pipeline` se ajusta **solo** con `entrenamiento`; cada vuelo vive en una sola partición y los periodos no se solapan | `api/ml/riesgo.py:125-192`, `:252` |
| Umbral | F2 máxima **en validación**; en empate, el umbral más alto | `api/ml/riesgo.py:268-285` |
| Puntuación | Margen de `decision_function`, **no** una probabilidad; solo se infiere en `prueba` | `api/ml/riesgo.py:292-311` |
| Publicación | `public.puntaje_riesgo` en una transacción, `COMMIT`, y la evidencia en `public.publicacion_puntaje_riesgo` en otra posterior | `api/ml/publicar.py:170`, `:180` |
| Auditoría | `public.metricas_modelo`, solo con `--metricas`, tras el `COMMIT` de la evidencia | `api/ml/publicar.py:238-246` |

No se persiste ningún artefacto de modelo: lo que queda son filas. Las lee
`public.riesgo_publicado_alerta(text)` (`api/migraciones/007_publicacion_riesgo.sql:340`) desde
`GET /api/v1/rampa/alertas/{alerta_id}`, para el rol `operador` y solo tras autorizar RLS la
alerta (`api/app/db/rampa.py:774-794`), y `public.metricas_modelo_ultimas()` desde
`GET /api/v1/modelo/metricas` (`api/migraciones/012_metricas_modelo.sql:229`,
`api/app/db/modelo.py:108`).

**El pipeline servido no entrena ni infiere en tiempo de petición.** Lee filas publicadas; si
no hay fila que la función acotada devuelva, compone la variante `disponible: false` con su
`motivo` (`api/app/db/rampa.py:691`).

### 6.2 Perfiles: KMeans, aparte

Lote independiente del puntaje: 200 vuelos, siete variables operacionales, `StandardScaler` sobre
los mismos 200 vuelos y `k` por silueta con `KMeans(init="k-means++", n_init=50, random_state=42)`
(`api/ml/kmeans.py:234-259`). Es **retrospectivo y por vuelo**: no clasifica equipajes ni alimenta
`riesgo` (`api/ml/README.md`). El resultado se exporta a CSV y un cargador lo inserta en
`interno.perfil_vuelo` (`api/migraciones/013_perfil_vuelo.sql:82`), servido de solo lectura en
`GET /api/v1/vuelos/{vuelo_id}/perfil`.

## 7. La base de datos

| Origen de las filas | Tablas | Evidencia |
|---|---|---|
| Semilla del piloto (importador) | `vuelo`, `equipaje`, `nodo`, `conexion`, `evento_escaneo`, `incidencia`, `caso_busqueda`, `lote_importacion` | `api/migraciones/001_esquema.sql:43-296` |
| Semilla del piloto (opt-in `--incluir-alertas`) | `alerta` y las 200 `consulta` históricas | `api/migraciones/003_alerta.sql:82`; `api/datos/importar.py:198-239` |
| Simulación viva (manual y cron) | `simulacion`, `simulacion_ejecucion`, `generador_estado`, `generador_ventana_omitida` | `api/migraciones/004_simulacion.sql:134`, `api/migraciones/010_generador.sql:211-244` |
| Escrito por el API | `consulta`, `consulta_idempotencia`, `decision_alerta` | `api/migraciones/006_consultas.sql:168`, `api/migraciones/011_decision_alerta.sql:84` |
| Escrito por el lote offline | `puntaje_riesgo`, `publicacion_puntaje_riesgo`, `metricas_modelo`, `interno.perfil_vuelo` | `api/migraciones/005_puntaje_riesgo.sql:98`, `api/migraciones/007_publicacion_riesgo.sql:200`, `api/migraciones/012_metricas_modelo.sql:89`, `api/migraciones/013_perfil_vuelo.sql:82` |
| Escrito por el generador vivo | `interno.verdad_simulacion` (`verdad->>'fuente'` = `GENERADOR` en vivo, `RECONSTRUCCION` en el relleno de la propia migración) | `api/migraciones/018_verdad_simulacion.sql:506`, `:615`; `api/datos/GENERADOR.md` §14 |
| Escrito por un cargador offline, una sola vez | `interno.verdad_simulacion` (`fuente` = `CUADERNO`, desde `notebooks/verdad_simulacion.csv`) | `api/datos/cargar_verdad.py`; `api/datos/APLICACION.md` §3.7 |

El esquema `seguridad` (`api/migraciones/002_rls.sql:86`) no contiene tablas ni vistas: es la
capa de funciones `security definer` (`claims`, `uid`, `rol`, `aeropuerto`, `corte_utc`,
`equipaje_visible`, `vuelo_visible`, `nodo_local`, `conexion_visible`, `nombre_zona`) que las
políticas de RLS usan para acotar filas, y su `grant execute` a `api_app` es lo único que el
proceso web recibe (`api/migraciones/002_rls.sql:288`). La **única vista** del esquema público
es `public.incidencia_visible`, con `security_barrier` y la regla de confidencialidad por
columna (`api/migraciones/002_rls.sql:371-399`). RLS está activa en todas las tablas de
`public`.

`interno.verdad_simulacion` **sí se puebla en el árbol** desde `018_verdad_simulacion.sql`, pero
en la **base del piloto está vacía**: la función desplegada no contiene el bloque que inserta la
verdad, es decir, `018` no está aplicada allí (§9.1, §13). Además, **nadie la lee en el
servicio**: `interno` está revocado para todos los roles de aplicación
(`api/migraciones/002_rls.sql:469-484`), ninguna ruta la consulta y su valor es medir offline,
no decidir en línea (`api/datos/APLICACION.md` §3.7). Poblada y sin consumidor no es lo mismo
que inexistente; lo que hoy hay, en el piloto, es una tabla **vacía y sin consumidor**, y ese es
un hueco de despliegue, no de diseño (§14.1).

## 8. El cron

Tres trabajos de `pg_cron`, en la rejilla de cinco minutos y desfasados porque `pg_cron` lanza
en paralelo sin orden garantizado (`api/datos/DETECTOR.md` §2). **Aplicar las migraciones no
agenda nada**: cada trabajo se crea con una llamada explícita a su función de activación.

| Trabajo | Agenda | Activación | Comando agendado |
|---|---|---|---|
| `latam-avanzar-simulacion` | `*/5 * * * *` (0, 5, 10…) | `public.activar_cron_simulacion()` — `api/migraciones/008_cron.sql:209` | `avanzar_simulacion_generador(1, 'cron:'\|\|…, 'CRON')` (`api/migraciones/008_cron.sql:221`) |
| `latam-asignar-alertas` | `1-59/5 * * * *` (1, 6, 11…) | `public.activar_cron_asignacion()` — `api/migraciones/014_operador_asignacion.sql:490` | `public.asignar_alertas()` (`api/migraciones/014_operador_asignacion.sql:505`) |
| `latam-detectar-alertas` | `2-59/5 * * * *` (2, 7, 12…) | `public.activar_cron_deteccion()` — `api/migraciones/015_detector_alertas.sql:915` | `public.detectar_alertas()` (`api/migraciones/015_detector_alertas.sql:931`) |

Guardas comunes: identidad de sesión confiable (`public.sesion_confiable()` de
`api/migraciones/004_simulacion.sql:240`) más rechazo explícito de los logins del API, simulación
inicializada (`LAT03`), `pg_cron` y la función de generación presentes (`LAT06`) y verificación de
**un solo** trabajo con nombre, agenda, base e identidad correctas (`LAT07`), con reversión si algo
no cuadra (`api/datos/CRON.md` §5). El manual y el cron entran por la **misma** función.

| Trabajo detenido | Qué se congela |
|---|---|
| `latam-avanzar-simulacion` | El reloj de la operación viva deja de avanzar y no se materializan franjas nuevas; el panel se queda en la última franja escrita (`api/datos/CRON.md` §4) |
| `latam-detectar-alertas` | La cola deja de derivarse del flujo de eventos; el generador ya no crea casos ni alertas (`api/datos/DETECTOR.md` §3, §13) |
| `latam-asignar-alertas` | La cola deja de repartirse: las alertas nuevas quedan con `asignada_a` nula (`api/migraciones/014_operador_asignacion.sql:173-174`) |

### 8.1 Qué produce el cron y quién lo consume

El cron es la fuente de la **operación viva**: cada franja de cinco minutos se materializa en la
base y el servicio la lee en la petición siguiente. La cadena completa, con su corte exacto:

| Trabajo | Escribe | Lo lee | **No** lo lee |
|---|---|---|---|
| `latam-avanzar-simulacion` → `avanzar_simulacion_generador(1, …, 'CRON')` | `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `simulacion`, `generador_estado`; la verdad por maleta **no se escribe en el piloto**, porque la función desplegada no incluye el bloque de `018` (§9.1, §13) | `GET /equipajes/{codigo}/estado`, detalle de alerta, `GET /panel/decisiones`, avance manual (`api/app/db/estado.py`, `api/app/db/rampa.py`) | El ML: entrena con `datasets/derivados/*.csv` (`api/ml/riesgo.py:111-112`) |
| `latam-detectar-alertas` → `detectar_alertas()` | `caso_busqueda` y `alerta` derivados del flujo de eventos (`api/migraciones/015_detector_alertas.sql:865`, `:876`) | Lista y detalle de alertas del operador, `GET /panel/decisiones`, decisión humana | El generador: ya no crea casos ni alertas (`api/datos/DETECTOR.md` §3) |
| `latam-asignar-alertas` → `asignar_alertas()` | `alerta.asignada_a` / `asignada_en` | Lista de alertas del operador (filtro por asignación) | Ninguna otra ruta |

**La cadena «cron → búsqueda → ML → orquestación» se corta en dos puntos, y conviene saberlo:**

- **Búsqueda:** sí está encadenada. El A* del detalle arma el grafo con las filas de
  `public.nodo` y `public.conexion` que ya existen en la base (`api/app/db/rampa.py:279-308`),
  así que una operación nueva es visible en la petición siguiente.
- **ML:** no está encadenado. `api/ml/riesgo.py` y `api/ml/kmeans.py` leen CSV de
  `datasets/derivados/` producidos por los cuadernos, no filas del cron; publican en
  `public.puntaje_riesgo` / `interno.perfil_vuelo` cuando alguien corre el lote a mano (§9).
- **Orquestación:** es un orquestador de cinco pasos por consulta, no una malla de subagentes
  que el cron despierte (§4, §11).

## 9. El pipeline offline

| # | Paso | Comando o artefacto |
|---|---|---|
| 1 | Aplicar el esquema | `APLICAR_DSN=… api/datos/aplicar_esquema.sh` (`api/datos/APLICACION.md` §2). Aplica `001`–`017`; **`018` se aplica a mano** (§9.1) |
| 2 | Cargar la semilla | `api/datos/importar.py --directorio datasets --incluir-alertas` — 9 archivos con la bandera, 7 sin ella (`api/datos/importar.py:198-239`) |
| 3 | Cargar el catálogo del Copiloto | `api/datos/cargar_documentos.py --directorio datasets` (`api/datos/DOCUMENTOS.md`); si la tabla deriva del archivo, `--reparar` la converge |
| 4 | Importar la verdad del cuaderno (una sola vez) | `api/datos/cargar_verdad.py` con `--seco`, `--verificar` (`api/datos/APLICACION.md` §3.7); no es un trabajo periódico y no tiene cron |
| 5 | Publicar el puntaje y su evidencia | `api/ml/publicar.py` y, opcional, `--metricas`; el artefacto portable (`--exportar-destino`) se aplica al despliegue con `api/ml/cargar_metricas.py` (`api/ml/README.md` §«Artefacto portable») |
| 6 | Exportar y cargar los perfiles | `api/ml/kmeans.py --exportar-destino` → `api/ml/cargar_perfiles.py --datos` |
| 7 | Inicializar el reloj | `select public.inicializar_simulacion();` |
| 8 | Activar las tres agendas | `activar_cron_simulacion()`, `activar_cron_asignacion()`, `activar_cron_deteccion()` |

**Paso 5: la publicación es un paso del despliegue, no un efecto secundario.** El lote offline
se escribe con el rol confiable, que puede ser **la misma base del API con otro rol** —nunca su
misma conexión—:

```bash
# DSN del destino SOLO por entorno; rol confiable (puede ser la misma base, distinto rol).
export PUNTAJE_RIESGO_DSN="$DSN_CONFIABLE"
# El DSN del servicio, para que la guarda compare; sin él la guarda queda inerte.
export DATABASE_URL="postgresql://api_login:...@<host>:5432/<base>"
api/ml/.venv/bin/python api/ml/publicar.py --metricas
```

`--metricas` agrega la auditoría del lote en `public.metricas_modelo` después de confirmar el
puntaje y su evidencia, y es idempotente: repetir informa `metricas_registradas: false`. La guarda
del destino (`api/ml/publicar.py`, `exigir_destino_separado`) compara la **conexión** —host
normalizado, puerto, base y usuario— y se niega con código `3` cuando los cuatro coinciden, que es
el accidente de `export PUNTAJE_RIESGO_DSN="$DATABASE_URL"`:

> error | el destino de PUNTAJE_RIESGO_DSN es la conexión del API (DATABASE_URL: mismo host,
> puerto, base y usuario): la publicación exige una conexión propia y no se escribió nada

Un destino que no se puede comparar (`service=<alias>`, host múltiple, sin host/base/usuario) se
rechaza con `no se puede comprobar que el destino de PUNTAJE_RIESGO_DSN no sea la conexión del API
…`. `localhost`, `127.0.0.1` y `::1` son el mismo host; el esquema y el nombre de la base se
comparan sin distinguir mayúsculas; el rechazo ocurre antes de abrir ningún socket. Sin
`DATABASE_URL` la guarda es **inerte**: no hay conexión del API con la que comparar. Para el
llamador, `GET /api/v1/modelo/metricas` responde `404 NO_ENCONTRADO` mientras no haya lote
publicado (el contrato del estado vacío, no un olvido) y `200` con el último lote después de esta
corrida. El paso completo de despliegue está en `api/datos/DESPLIEGUE.md` §2 y
`api/datos/APLICACION.md` §3.3; `api/datos/GENERADOR.md` describe el generador **vivo** de la
simulación, no estos lotes offline.

**Aviso de orden: el número del archivo no es el orden de despliegue.** `008_cron.sql` agenda
una sentencia que llama a `public.avanzar_simulacion_generador(...)`, que instala
`010_generador.sql`, así que `010` va **antes** que `008`; `014` reutiliza la guarda de identidad
de `008` y `015` reemplaza la función de `010`. El orden real está en
`api/datos/aplicar_esquema.sh:39-74` y en `api/datos/DESPLIEGUE.md` §2: aplicar `008` antes de
`010` falla cerrada con `LAT06` y no deja objetos.

Cada paso es idempotente: hash canónico y `ON CONFLICT DO NOTHING` en el importador, ninguna columna
que fije la base en el publicador e `insertados: 0` al repetir el cargador de perfiles.

### 9.1 La migración que el script todavía no aplica

`api/migraciones/018_verdad_simulacion.sql` existe, tiene su propia suite en
`api/pruebas/generador_db/` y documenta que el generador escriba la verdad de lo que fabrica. **No está en el plan de
`api/datos/aplicar_esquema.sh`**, cuya lista termina en `017` (`:39-74`), ni en la tabla de 17
archivos de `api/datos/APLICACION.md` §2. El propio contrato lo declara: «la cadena todavía no
lista `018`» hasta que lo haga la tarea `T8` (`api/datos/GENERADOR.md:76`).

Consecuencia práctica: en un despliegue hecho **solo** con los dos scripts, la verdad del
generador no se escribe y el backfill no corre. Aplicarla a mano es un paso más, y va
**después** de `015`:

```bash
psql "$DSN_CONFIABLE" -v ON_ERROR_STOP=1 -f api/migraciones/018_verdad_simulacion.sql
```

Reaplicarla es seguro: reemplaza la función y repite el relleno idempotente
(`api/migraciones/018_verdad_simulacion.sql:68-72`).

Lo anterior dejó de ser una precaución teórica. En la base del piloto, el 2026-11-27 (UTC), la
tabla `interno.verdad_simulacion` **existe y está vacía**, y la función
`public.avanzar_simulacion_generador` desplegada **no contiene** la escritura en esa tabla que
introduce la migración. La agenda sí funciona —72 ejecuciones `CRON` y 392 maletas generadas—,
así que la ausencia de filas **no** es falta de actividad: falta la migración. El procedimiento
recomendado para cerrarlo, sin improvisar en producción, está en §14.1.

## 10. Seguridad

| Tema | Regla | Evidencia |
|---|---|---|
| Claims | Rol y aeropuerto salen **solo** de `app_metadata`; `user_metadata` se ignora | `api/app/seguridad/jwt.py:12-13`, `:114-125` |
| JWKS | Firma, `aud`, `exp` con tolerancia y `sub` obligatorio; claves cacheadas 10 min | `api/app/seguridad/jwks.py:4`, `:96` |
| RLS | Activa en todo `public`; el API entra con `api_app`, fija `request.jwt.claims` por transacción y nunca usa `service_role` | `api/migraciones/002_rls.sql:86-288` |
| Límites | 60 req/min en `copiloto` y un cubo compartido de 240 req/min de lectura, por principal y ventana deslizante de 60 s | `api/app/seguridad/limites.py:106-110` |
| Alcance del límite | **Por proceso**: una instancia en `app.state`; con varios workers o réplicas el límite efectivo se multiplica y **no es un límite distribuido** | `api/app/seguridad/limites.py:68-80` |
| Egress | El clasificador es la **única** salida a un tercero, con interruptor tri-estado leído en cada consulta y respaldo local ante cualquier fallo | `api/app/servicios/clasificador.py:116`, `:351-366` |
| Documentación | `/api/v1/docs` es pública y sin token (se publica el contrato, no se ejecuta la operación). En `produccion` la Swagger UI va en **modo de solo consulta**: `supportedSubmitMethods: []` (ningún método ejecutable), `validatorUrl: null` (el OpenAPI no viaja al validador remoto) y `persistAuthorization: false` (nada queda en el almacenamiento del navegador); ReDoc sigue deshabilitada. Fuera de `produccion` la UI es interactiva | `api/app/main.py:88-102`, `:133-135` |

Sin `COPILOTO_CLASIFICADOR` ni clave no se construye ningún cliente: el modo publicado es
`ESTRUCTURADO` y no hay socket (`api/datos/CLASIFICADOR.md` §2). Encendido, lo que sale es la
pregunta enmascarada y el catálogo de intenciones, nunca el estado, el corte ni los claims (§4).

## 11. Lo que la documentación promete y el código no hace

| Afirmación documentada | Estado real | Evidencia |
|---|---|---|
| El cuaderno compara SVM, KNN, árbol y boosting | Ningún k-NN ni ensemble en `api/`: `grep -rniI 'knn\|KNeighbors\|RandomForest\|GradientBoosting\|ensemble\|ExtraTrees\|DecisionTree' api/app api/evaluacion api/ml/*.py` no devuelve nada. El único modelo de riesgo es un `SVC` | `api/ml/riesgo.py:246`; `AGENT.md:39` atribuye esas variantes al cuaderno |
| El vectorizador es `TfidfVectorizer` de sklearn | Es una reimplementación con biblioteca estándar que **imita** su comportamiento; `api/app/` no importa `sklearn` en ningún módulo | `api/app/servicios/documentos.py:34-40`, `:158` |
| "Sistema multiagente" | Dos pipelines, Copiloto y Centinela, sobre **un** orquestador. No hay bucle de agente, ni planificador, ni registro de herramientas, ni mensajes entre agentes, ni memoria por agente. `rampa` es un router y `detector`/`asignador` son funciones SQL | `api/app/servicios/orquestador.py:356`; `api/migraciones/015_detector_alertas.sql`; `api/migraciones/014_operador_asignacion.sql:329` |
| `panel.py` no presta servicio (versión anterior de este README) | **Matizado**: el agregado ya se **publica** en `GET /panel/decisiones` con contrato, repositorio y pruebas; lo que sigue sin consumidor es la **pantalla** —la SPA solo tiene el tipo generado, ninguna página lo llama | `api/app/routers/panel.py:83`; `api/app/main.py:145`; `web/src/api/tipos.gen.ts:67` |
| `interno.verdad_simulacion` nunca se puebla (versión anterior de este README) | **Falso hoy**: la escribe el generador (`018`) y el cargador del cuaderno. Lo que sigue cierto es que **nadie la lee** en línea: `interno` está revocado para los roles de aplicación | `api/migraciones/018_verdad_simulacion.sql:506`, `:615`; `api/datos/APLICACION.md` §3.7 |
| `consultas.csv` no se importa (versión anterior de este README) | **Falso hoy**: con `--incluir-alertas` el importador carga `agentes/consultas.csv` como **noveno** archivo (200 filas, 100/100 por tipo) | `api/datos/importar.py:218-239`, `:275` |
| `018_verdad_simulacion.sql` forma parte del despliegue | **No**: el plan de `aplicar_esquema.sh` y la tabla de `APLICACION.md` §2 terminan en `017`; aplicarla es un paso manual hasta que lo haga `T8` | `api/datos/aplicar_esquema.sh:39-74`; `api/datos/GENERADOR.md:76` |
| `web/README.md`: «consume las nueve rutas publicadas» | Hoy son **once**; la frase quedó vieja. Además, `/panel/decisiones` tiene tipo generado pero ninguna pantalla que lo llame | `web/README.md:3`; `api/app/main.py:74-86` |
| El cuaderno de búsqueda compara cuatro algoritmos y los cuatro están servidos | Solo A\* está en el servicio; BFS, DFS y Dijkstra no existen en `api/app` (Dijkstra solo como referencia en `api/pruebas/paridad`) | `api/app/servicios/centinela.py:24-26` |
| El cron alimenta al ML | No lo hace: los lotes leen `datasets/derivados/*.csv`; el cron escribe operación viva que el servicio lee en línea | `api/ml/riesgo.py:111-112`; §8.1 |
| Existe `public.documento_conocimiento` | Cierto desde `api/migraciones/017_documento_conocimiento.sql`: el catálogo del Copiloto vive en la base y el servicio lo lee con `public.documentos_conocimiento()`; `base_conocimiento.json` es la fuente versionada del lote, no la de la petición | `api/migraciones/017_documento_conocimiento.sql`; `api/app/servicios/documentos.py`; `api/datos/DOCUMENTOS.md` |
| `GET /modelo/metricas` devuelve métricas | En un despliegue recién hecho responde `404 NO_ENCONTRADO`: la tabla nace vacía y solo la llena el publicador offline, que por contrato no apunta a la base viva | `api/app/routers/modelo.py:32-34`; `api/datos/DESPLIEGUE.md` §2 |
| `riesgo.disponible: true` se ve en el piloto | Inalcanzable sin una publicación manual anterior a la marca de la alerta: las 30 alertas de la semilla son anteriores a cualquier `observado_en`, así que el detalle publica `disponible: false` | `api/migraciones/007_publicacion_riesgo.sql:340-420`; `api/datos/RIESGO.md` §5 |
| `api/ml/README.md`: K-Means "no hay router, no hay migración y no hay nada servido" | Falso hoy: existen `013_perfil_vuelo.sql`, `cargar_perfiles.py` y `GET /vuelos/{vuelo_id}/perfil` | `api/migraciones/013_perfil_vuelo.sql:82`; `api/app/routers/vuelos.py:79` |
| `app/servicios/riesgo.py`: la variante disponible "queda fuera de esta unidad" | Falso hoy: la ruta lee la función acotada y publica la variante disponible cuando la función devuelve fila | `api/app/db/rampa.py:774-794`; `api/app/routers/rampa.py:64` |
| `api/datos/GENERADOR.md` describe la creación de alertas y sus cupos | El generador ya no crea casos ni alertas; eso es del detector y `alertas_generadas` vale siempre `0` | `api/datos/DETECTOR.md` §3, §13 |

## 12. Cómo correr y verificar

**TDD.** Entregable de solo documentación: no hay comportamiento ejecutable que poner en rojo, así
que la verificación es de integridad de citas —cada `path:line` de este documento se comprobó
contra el árbol— más la corrida de las suites puramente offline que sí se pueden ejecutar
(§12.1) y la nueva corrida de los `grep` de las afirmaciones negativas de §11.

No hay runner único: cada suite se descubre por directorio con `unittest` (sin `pytest`, sin
`__init__.py` en `api/pruebas/`). Los lotes de ML viven en un intérprete aparte, porque el árbol
separa `scikit-learn` (`api/ml/.venv`) de `psycopg` 3 (`api/.venv`).

```bash
# Sin base: servicios puros, contrato, autenticación, límites
python3 -m unittest discover -s api/pruebas/copiloto -v
python3 -m unittest discover -s api/pruebas/centinela -v
# Con Postgres desechable en Docker (se omiten con motivo explícito si falta)
python3 -m unittest discover -s api/pruebas/riesgo_publicacion_db -v
python3 -m unittest discover -s api/pruebas/cron_db -v
# Rutas HTTP reales con la app de FastAPI
api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto_http -v
# Lote del modelo y publicación real (intérpretes distintos)
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_publicar.py" -v
# El escritor de la auditoría probado de punta a punta: la ruta pasa de 404 a 200
api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_metricas*.py" -v
# Compuerta de evaluación, capa pura y completa
api/.venv/bin/python api/evaluacion/evaluar.py --capa pura
api/.venv/bin/python api/evaluacion/evaluar.py
```

Códigos de salida de la compuerta (`api/datos/EVALUACION.md` §2):

| Código | Significado |
|---|---|
| `0` | Invariantes al 100 % y calidad sobre sus umbrales (`precision_citas`, `recall_citas`, `tasa_aclaracion` ≥ 0.90) |
| `1` | Algún invariante falló o la calidad quedó bajo el umbral; cada fallo se lista con caso, campo, esperado y observado |
| `2` | La evaluación no se pudo hacer (falta Docker, la imagen, una dependencia o un dato); no se escribe marcador |

Punto de entrada del pipeline offline: `api/datos/aplicar_esquema.sh` →
`api/datos/aplicar_datos.sh`, con la salvedad del orden de §9, de `018` fuera del plan (§9.1) y
de que quedan a mano la inicialización del reloj y el aprovisionamiento de identidades
(`api/datos/APLICACION.md`).

### 12.1 Evidencia de esta corrida (2026-11-27)

Todo lo de esta tabla se ejecutó en local, sin red, sin credenciales y sin escribir en el
árbol; los comandos con base de datos no se corrieron y por eso no aparecen.

| Comprobación | Comando | Resultado observado |
|---|---|---|
| Salud pública, preflight y sobre | `TestClient` sobre `app.main:crear_app()` con `DATABASE_URL` sin definir | `200`; `datos = {estado: ok, version: 1.0.0}`; `meta.origen = servicio`; `meta.corte_utc = null`; `X-Traza-Id` presente |
| Salud en producción | `GET https://api-production-045e7e10.up.railway.app/api/v1/salud` — Railway, proyecto `latam-equipaje-api`, servicio `api`, último despliegue `SUCCESS` | `200`; `datos.estado = ok`; `version = 1.0.0`; observado el `2026-11-27T19:13:17Z` |
| Agenda de `pg_cron` | Lectura de solo lectura de `cron.job` y de las últimas corridas | **3 trabajos activos**, cada cinco minutos y desfasados: `avanzar` 19:15, `asignar` 19:16, `detectar` 19:17 **UTC**, los tres con la última corrida en `succeeded` |
| Actividad de la simulación | Conteos de solo lectura sobre la base del piloto | **392 maletas** con origen `GENERADOR` y **72 ejecuciones** con origen `CRON` |
| Verdad del simulador | Lectura de `interno.verdad_simulacion` y de la definición de la función desplegada | Tabla **vacía**; la función desplegada **sin** el bloque de escritura que instala `018` |
| Contrato de la salud | `api/.venv/bin/python -m unittest discover -s api/pruebas/salud -v` | 10 pruebas, **OK** |
| Paridad de rutas y de la semilla (incluye el Dijkstra de referencia) | `python3 -m unittest discover -s api/pruebas/paridad -v` | 33 pruebas, **OK** |
| Compuerta pura del Copiloto y del Centinela | `api/.venv/bin/python api/evaluacion/evaluar.py --capa pura` | código **0**; invariantes **21/21 (100 %)**; precisión, exhaustividad y aclaración **1.000** |
| Reproducción del cuaderno predictivo | `api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_riesgo.py" -v` | 23 pruebas, **OK** |
| Reproducción del cuaderno K-Means | `api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_kmeans.py" -v` | 33 pruebas, **OK** |
| Afirmaciones negativas de §11 | los dos `grep` de §11 sobre `api/app`, `api/evaluacion` y `api/ml/*.py` | sin coincidencias (`rc=1`): no hay `sklearn` importado ni k-NN/ensembles |

Lo que **no** se observó y no se afirma: ninguna prueba con Postgres desechable, ningún
`docker build`, ninguna ruta de datos del API ejercitada contra producción, nada del front en
Vercel y ninguna comparación entre la revisión desplegada y este árbol más allá de la ausencia
de `018`. Las lecturas contra la base del piloto fueron **de solo lectura**: no se escribió,
ni se migró, ni se desplegó nada (§13, §14).

## 13. Despliegue: qué está configurado y qué se observó

El despliegue previsto es **API en Railway** (imagen de `api/Dockerfile`) y **front en Vercel**
(`VITE_API_BASE_URL`), con Postgres en Supabase y `pg_cron` habilitado allí. La lista completa
de variables y su validación está en `env.example` y `api/datos/DESPLIEGUE.md` §1; aquí solo se
separa lo que el repositorio **configura** de lo que esta corrida **pudo observar**.

En Railway, el proyecto es `latam-equipaje-api`, el servicio de producción se llama `api` y su
último despliegue figura en **`SUCCESS`**; ese despliegue respondió la salud pública con `200`.
En Supabase, la agenda está activa y al día y la simulación avanza (§12.1). Todo lo que sigue
proviene de lecturas **de solo lectura**: no se escribió, ni se migró, ni se desplegó nada. Es
una **instantánea** de un momento, no un compromiso de disponibilidad (§14.3).

| Pieza | Configurado en el repositorio | Observado en esta corrida |
|---|---|---|
| Imagen del servicio | `api/Dockerfile`: build desde la raíz, `uvicorn app.main:app`, **un** worker, usuario `10001`, escucha `$PORT`, solo dependencias de ejecución, sin credenciales en la imagen | **En parte**: el servicio `api` está desplegado y su último despliegue figura `SUCCESS`; **no** se ejecutó `docker build` ni se inspeccionó la imagen |
| Healthcheck | La ruta pública es `GET /api/v1/salud` (`api/app/routers/salud.py`), sin token y sin base; la imagen la menciona como healthcheck, pero **no hay directiva `HEALTHCHECK`** en el `Dockerfile` | **Sí**: `200` desde internet (`api-production-045e7e10.up.railway.app`) y `200` en local (tabla de §12.1) |
| Variables | 13 de servicio/front (`PORT`, `ENTORNO`, `DATABASE_URL`, `SUPABASE_URL`, JWT, CORS, clasificador, `VITE_API_BASE_URL`) y 4 de terminal (`env.example`) | **No**: no se leyeron las variables del proyecto; solo se comprobó que el proceso arranca y responde |
| Base de datos | `DATABASE_URL` es obligatoria para las rutas de datos; sin ella responden `503 DEPENDENCIA_NO_DISPONIBLE` | **Sí, en parte**: conteos y agenda leídos con permisos de solo lectura; **ninguna** ruta de datos del API se ejercitó contra producción |
| Revisión desplegada | No hay marcador de revisión en el repositorio; la única versión publicada es `VERSION_API = "1.0.0"` (`api/app/contrato/__init__.py:22`) | **Diferencia comprobada**: la función desplegada no escribe la verdad de `018` y la tabla está vacía; el resto de la revisión no se puede comparar |
| CORS del navegador | `LATAM_ORIGENES_PERMITIDOS`, solo orígenes `https`; lista vacía = sin CORS (`api/app/http_config.py`) | **No**: no se probó contra un origen real |
| Front | `web/`, Vite + React, `web/env.example`, proxy de desarrollo a `localhost:8000` (`web/README.md`) | **No**: no se construyó ni se sirvió, y la URL pública del front **no se conoce**; el `https://piloto.vercel.app` de `env.example` y `DESPLIEGUE.md` §1 es un **ejemplo**, no un destino verificado |
| Agenda de datos | `pg_cron` en Supabase + las tres activaciones de §8 | **Sí**: tres trabajos activos, cada cinco minutos y desfasados, última corrida `succeeded` a las 19:15, 19:16 y 19:17 UTC |
| Manifiesto de plataforma | **No existe**: ni `railway.json`, ni `vercel.json`, ni `fly.toml` en el repositorio | El despliegue se define en el panel de Railway/Vercel; el proyecto y el servicio observados están nombrados arriba, pero su configuración no es reproducible desde el árbol |

**Checklist de cierre del backend**, en el orden en que conviene comprobarlo:

- [x] Las 11 rutas están montadas, con sobre único y contrato de error.
- [x] `GET /api/v1/salud` responde sin base y sin token en local: `200` (§12.1).
- [x] La compuerta de evaluación pasa en la capa pura (observado `0`).
- [x] Los cuadernos tienen trazabilidad explícita a código o a artefacto (§2.1).
- [x] Las tres agendas de `pg_cron` están activas, desfasadas y al día (observado: 3 trabajos, 72 corridas `CRON`).
- [x] La base del piloto tiene operación viva (392 maletas generadas).
- [ ] `018_verdad_simulacion.sql` entra en el plan de migraciones y **se aplica** en el despliegue (§9.1, §14.1).
- [ ] La verdad del simulador deja de estar vacía: hoy la función desplegada no la escribe (§12.1).
- [ ] El cron alimenta al ML, o se declara oficialmente que no (§8.1).
- [ ] Una pantalla consume `GET /panel/decisiones` (§11).
- [x] El servicio de producción responde `GET /api/v1/salud` con `200` (§12.1, §13).
- [ ] La revisión desplegada coincide con este árbol: la salud devuelve la misma constante de versión, así que no lo distingue (§13).
- [ ] El front de producción se verifica y su URL pública se publica; hoy se desconoce (§13).

## 14. Recomendaciones

Ordenadas por riesgo operativo, no por esfuerzo. Ninguna exige cambiar el contrato del servicio;
las de §14.1 tocan la base y deben tratarse como un despliegue, no como una consulta.

### 14.1 Prioridad alta · cerrar el hueco de la verdad del simulador

La situación, con evidencia (§9.1, §12.1): la migración `018_verdad_simulacion.sql` está en el
árbol y **no** en la base desplegada; la tabla `interno.verdad_simulacion` existe y está vacía,
y la función desplegada no contiene la escritura. La agenda sí funciona y genera operación, así
que cada franja que pasa produce hechos **sin** su etiqueta de verdad. El hueco no se cierra
solo y la salud del servicio no lo detecta.

1. **Integrar la migración a la secuencia versionada.** Añadir `018` al plan de
   `api/datos/aplicar_esquema.sh` —después de `015`— y a la tabla de orden de
   `api/datos/APLICACION.md` §2, con su comprobación en §2.2 de ese documento. Mientras el paso
   viva solo en un documento aparte, cada despliegue nuevo repetirá el mismo olvido.
2. **Ensayar en staging sobre una copia.** Restaurar un volcado reciente o crear una rama de
   Supabase, aplicar la migración y verificar tres cosas: que la tabla quede poblada, que el
   relleno sea idempotente al reaplicar y que la función instalada contenga el bloque de
   escritura de la verdad. Sin ese ensayo no se distingue un fallo de migración de un fallo del
   generador.
3. **Desplegar de forma controlada.** Aplicar en producción en una ventana acordada, en una
   sola transacción y con el rol confiable de migraciones —nunca con el login del API—. La
   migración no crea tablas ni columnas: reemplaza la función y rellena la verdad de las maletas
   ya generadas (`api/datos/GENERADOR.md` §14.1).
4. **Verificar después del siguiente ciclo de cinco minutos.** Con lecturas de solo lectura, una
   verdad nueva por cada maleta fabricada después de la migración, `fuente = 'GENERADOR'` en esas
   filas y `fuente = 'RECONSTRUCCION'` en las anteriores. Si el conteo de maletas `GENERADOR`
   sin verdad no es cero, la migración no quedó aplicada aunque el comando haya terminado sin
   error.

```sql
-- Verificación posterior: solo lectura, sin escrituras.
select count(*) as maletas_generador
  from public.equipaje where origen_generacion = 'GENERADOR';
select count(*) as verdades,
       count(*) filter (where verdad->>'fuente' = 'GENERADOR')      as en_vivo,
       count(*) filter (where verdad->>'fuente' = 'RECONSTRUCCION') as relleno
  from interno.verdad_simulacion;
```

**Criterio de aceptación:** el número de verdades iguala al de maletas `GENERADOR` y, una franja
después, las filas nuevas siguen entrando con `fuente = 'GENERADOR'`. **Criterio de parada:** si
el relleno no cuadra, detener el despliegue y no volver a aplicarlo a ciegas: reaplicar es
seguro, pero no corrige una función que no se reemplazó por otra causa.

### 14.2 Prioridad media · cerrar brechas de producto y de documentación

| Brecha | Por qué conviene | Acción sugerida |
|---|---|---|
| El cron no alimenta al ML (§8.1) | El puntaje describe el cuaderno, no la operación viva, y nada lo advierte al leer una alerta | Declararlo en la vista del operador o abrir la unidad que conecte ambos flujos |
| `GET /panel/decisiones` sin pantalla (§11) | El agregado se publica y se prueba, pero ningún rol lo ve | Añadir la vista del operador y del presentador |
| `web/README.md` dice «nueve rutas» (§11) | Desactualiza a quien integra el front | Corregirlo a once al tocar el front |
| Sin manifiesto de plataforma (§13) | El despliegue no es reproducible desde el árbol | Versionar `railway.json` y `vercel.json`, o documentar la configuración del panel |
| URL del front desconocida (§13) | No se puede comprobar CORS ni el flujo del pasajero | Publicarla cuando exista; no usar `piloto.vercel.app`, que es un ejemplo |

### 14.3 Disciplina de verificación · instantánea frente a garantía

Los números de §12.1 y §13 son una **instantánea**: valen para el 2026-11-27 UTC y describen lo
que se leyó en ese momento. No son un compromiso de disponibilidad ni una prueba de que el
sistema siga así mañana. Tres reglas para no confundirlos:

- **Repetir la lectura antes de citarla.** Un `SUCCESS` de despliegue y un `succeeded` de
  `pg_cron` son eventos, no estados permanentes.
- **Convertir la comprobación de la verdad en una verificación recurrente.** La consulta de
  §14.1 cabe en una alerta: si el conteo de verdades deja de crecer mientras las maletas
  generadas crecen, el generador perdió la etiqueta.
- **No deducir la revisión desplegada de la versión publicada.** `GET /api/v1/salud` devuelve la
  constante `1.0.0` del árbol: sirve para saber que el servicio responde, no qué código corre.

Cada afirmación de este documento debería poder rehacerse con una lectura y una fecha. Cuando
alguna deje de cumplirse, el lugar para corregirla es §11, no la memoria de quien la escribió.
