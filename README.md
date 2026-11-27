# LATAM Equipaje (SCL–LIM) · arquitectura del sistema

Punto de entrada técnico: qué corre hoy, qué decide cada pieza y qué parte de la
documentación no describe el código. Cada afirmación lleva un `path:line` o una sección de
`api/datos/*.md`; cuando el documento y el código discrepan, manda el código y la
discrepancia queda en §11.

## 1. Qué es y para quién

Un servicio FastAPI (`api/app/`) sobre Postgres que sirve dos canales con la misma API y el
mismo sobre de respuesta, separados por el rol del JWT. El canal de **pasajero** es el
Copiloto: `POST /api/v1/copiloto/consultas` (`api/app/routers/copiloto.py:132`) recibe pregunta,
`equipaje_id` y corte, y devuelve segmentos `ESTADO` (última lectura confirmada al corte) y
`PROCEDIMIENTO` (documento citado), junto a `GET /api/v1/equipajes/{codigo}/estado`
(`api/app/routers/equipajes.py:76`). No recibe puntajes, riesgo, rampa ni ruta operativa: las
guardas de canal las rechazan antes de cualquier búsqueda
(`api/app/servicios/copiloto.py:264-278`).

El canal de **operador de aeropuerto** es el Centinela: lista y detalle de alertas de su
aeropuerto, decisión humana, what-if de cierre de tramo, avance de la simulación, métricas
publicadas y perfil retrospectivo del vuelo (`api/app/routers/rampa.py:137-141`,
`api/app/routers/simulacion.py:93`, `api/app/routers/modelo.py:79`,
`api/app/routers/vuelos.py:79`). Diez rutas bajo `/api/v1` (`api/app/main.py:64-73`), montadas en
`api/app/main.py:106-112`; el cliente del repositorio es una SPA React que hace polling cada 15 s
(`web/src/api/usePolling.ts:29`).

## 2. Arquitectura en una vista

```mermaid
flowchart LR
  subgraph CLIENTES["Clientes"]
    PAS["Pasajero<br/>rol pasajero"]
    OPE["Operador<br/>rol operador"]
  end
  subgraph SERVICIO["FastAPI /api/v1"]
    API["Routers<br/>sobre único"]
    subgraph ORQ["Orquestador del Copiloto"]
      S1["1 validar_peticion"]
      S2["2 resolver_canal"]
      S3["3 clasificar_intencion"]
      S4["4 recuperar_documento"]
      S5["5 componer_segmentos"]
    end
    RET["Motor documental<br/>TF-IDF y coseno"]
    AST["Motor de rutas<br/>A*"]
    RSG["Lector de riesgo<br/>solo lectura"]
  end
  LLM["LLM externo opcional<br/>egress único"]
  subgraph PGDB["Postgres"]
    PUB[("public.*")]
    INT[("interno.*")]
  end
  subgraph CRON["pg_cron"]
    C1["latam-avanzar-simulacion<br/>*/5"]
    C2["latam-asignar-alertas<br/>1-59/5"]
    C3["latam-detectar-alertas<br/>2-59/5"]
  end
  subgraph OFFLINE["Lotes offline"]
    SVC["SVC riesgo<br/>api/ml"]
    KM["KMeans perfiles<br/>api/ml"]
  end
  NB["Notebooks<br/>referencia"]
  PAS --> API
  OPE --> API
  API --> S1
  S1 --> S2 --> S3 --> S4
  S4 --> RET
  S3 -.->|si está encendido| LLM
  S2 -.->|negativa| S5
  S5 --> PUB
  API --> AST --> PUB
  API --> RSG --> PUB
  API --> PUB
  C1 --> PUB
  C2 --> PUB
  C3 --> PUB
  SVC -.->|publica| PUB
  KM -.->|carga| INT
  PUB --- INT
```

Etiquetas cortas a propósito; el detalle está abajo. Tres lecturas del dibujo: los pasos 1–4 no
tienen arista a la base (§4), el orquestador es uno solo para los dos pipelines (§11) y los
lotes de `api/ml/` escriben filas que el servicio solo lee (§6).

## 3. Componentes por capa

| Capa | Módulo | Responsabilidad | ¿Toca la base? |
|---|---|---|---|
| `routers/` | `api/app/main.py` | Construye la app, monta routers, manejadores de error, límites y superficie HTTP | No |
| `routers/` | `equipajes`, `copiloto`, `rampa`, `simulacion`, `modelo`, `vuelos` | Autentican, validan la entrada y delegan | Sí, vía `db/` (`api/app/routers/copiloto.py:271`) |
| `servicios/` | `orquestador.py` | Los cinco pasos del Copiloto y su traza (`api/app/servicios/orquestador.py:356`) | **No** en los pasos 1–4 |
| `servicios/` | `documentos.py` | Recuperación documental: normalización, n-gramas, TF-IDF, coseno | Sí, `EXECUTE` sobre `public.documentos_conocimiento()`; sin `DATABASE_URL` lee `base_conocimiento.json` |
| `servicios/` | `centinela.py`, `cierre.py` | A* y what-if de cierre sobre un `Grafo` recibido (`api/app/servicios/centinela.py:330`, `api/app/servicios/cierre.py:342`) | No |
| `servicios/` | `copiloto.py`, `copiloto_estado.py` | Guardas de canal y composición de segmentos | No |
| `servicios/` | `rampa.py`, `riesgo.py`, `estado.py`, `paginacion_rampa.py` | Composición pura del detalle, variante `riesgo` y estado al corte con solo lecturas `CONFIRMADO` | No |
| `servicios/` | `clasificador.py` | Único cliente de red del proceso; apagado por defecto | No |
| `db/` | `pool.py` + `copiloto`, `rampa`, `estado`, `decision`, `simulacion`, `vuelos`, `modelo` | Repositorios con SQL explícito; única capa que abre conexión | **Sí** |
| `contrato/` | `sobre`, `errores`, `modelos`, `idempotencia`, `cache`, `rampa`, `copiloto`, `simulacion`, `vuelos`, `modelo` | Sobre de cinco claves, catálogo de error, tipos Pydantic, `ETag` y huella | No |
| `seguridad/` | `jwt.py`, `jwks.py`, `dependencia.py`, `limites*.py`, `configuracion.py` | Token, claims de `app_metadata`, límite por principal | No |

`db/` es la frontera: el pool nace en la primera petición que lo necesita
(`api/app/db/pool.py:122-141`) y cada conexión lleva `statement_timeout` de 5 s
(`api/app/db/pool.py:61`, `:117-118`).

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
solo después crea el repositorio (`api/app/routers/copiloto.py:262-271`): un `400` no toca el
pool y el proveedor externo nunca se consulta con una transacción abierta. El paso 5 sí
necesita la base, porque compone con el estado **proyectado al corte y autorizado**, y lo
hace dentro de la transacción del paso que registra la consulta.

Los dos cortes de secuencia son:

1. **Rechazo de la frontera pública** (`PeticionInvalida`): 400 antes de cualquier otra cosa, sin
   leer la base documental y **sin traza**, porque el registro vive en
   `api/app/servicios/orquestador.py:501`; la ruta traduce la excepción en
   `api/app/routers/copiloto.py:284`.
2. **Guarda de canal**: `orquestar_consulta` devuelve antes de tiempo
   (`api/app/servicios/orquestador.py:398-414`), los pasos 3 y 4 quedan `omitido` con el motivo
   de la guarda y el 5 también, porque no hay nada que componer
   (`api/app/servicios/orquestador.py:480-481`).

No son cortes: el proveedor caído deja el paso 3 en `respaldo` y la recuperación local sigue; la
falta de cita deja el paso 4 en `negado` y la respuesta queda solo con `ESTADO`.

## 5. El recuperador documental

| Pieza | Qué hace | Evidencia |
|---|---|---|
| Vectorizador | `char_wb` con `ngram_range=(3, 5)` sobre texto normalizado sin acentos ni signos | `api/app/servicios/documentos.py:50-52`, `:111-118`, `:120` |
| Índice | TF-IDF con `smooth_idf` y normalización L2, construido una vez sobre el corpus | `api/app/servicios/documentos.py:323` |
| Puntuación | Coseno; la similitud de la consulta contra un documento es el máximo contra sus frases | `api/app/servicios/documentos.py:434` |
| Aceptación | Similitud ≥ **0.24** y margen ≥ **0.06** sobre el segundo documento; si no, no hay cita | `api/app/servicios/documentos.py:53-54`, `:458` |
| Catálogo | Cerrado: solo se cita un `DOC-00N` del catálogo aprobado; admite documentos nuevos y `preguntas_alternativas` sin cambiar código | `api/datos/ORQUESTACION.md` §3 |
| Carga | Perezosa y **una sola vez por app**, en `app.state`, en la primera consulta que la pide; el catálogo se lee de `public.documento_conocimiento` | `api/app/routers/copiloto.py:163-176`; `api/app/servicios/documentos.py` |

La carga **no ocurre al arrancar**: `ciclo_de_vida` no abre nada (`api/app/main.py:79-90`), así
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
| Predictoras | 6 numéricas (anticipación, peso, equipajes del vuelo, escaneos confirmados, clasificación en origen, minutos desde el último escaneo) y 4 categóricas (tipo, hora programada, día, mes) | `api/ml/riesgo.py:70-83` |
| Etiqueta | `incidencia_final`, solo para ajustar y fijar el umbral | `api/ml/riesgo.py:68` |
| Preprocesamiento | Mediana + `StandardScaler` en numéricas; moda + `OneHotEncoder(handle_unknown="ignore")` en categóricas | `api/ml/riesgo.py:208-235` |
| Modelo | `SVC(kernel="rbf", C=0.1, class_weight="balanced", cache_size=256)` | `api/ml/riesgo.py:246` |
| Partición | El `Pipeline` se ajusta **solo** con `entrenamiento`; cada vuelo vive en una sola partición y los periodos no se solapan | `api/ml/riesgo.py:125-192`, `:252` |
| Umbral | F2 máxima **en validación**; en empate, el umbral más alto | `api/ml/riesgo.py:268-285` |
| Puntuación | Margen de `decision_function`, **no** una probabilidad; solo se infiere en `prueba` | `api/ml/riesgo.py:292-311` |
| Publicación | `public.puntaje_riesgo` en una transacción, `COMMIT`, y la evidencia en `public.publicacion_puntaje_riesgo` en otra posterior | `api/ml/publicar.py:117`, `:127` |
| Auditoría | `public.metricas_modelo`, solo con `--metricas`, tras el `COMMIT` de la evidencia | `api/ml/publicar.py:185` |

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
| Semilla del piloto (opt-in `--incluir-alertas`) | `alerta` | `api/migraciones/003_alerta.sql:82` |
| Simulación viva (manual y cron) | `simulacion`, `simulacion_ejecucion`, `generador_estado`, `generador_ventana_omitida` | `api/migraciones/004_simulacion.sql:134`, `api/migraciones/010_generador.sql:211-244` |
| Escrito por el API | `consulta`, `consulta_idempotencia`, `decision_alerta` | `api/migraciones/006_consultas.sql:168`, `api/migraciones/011_decision_alerta.sql:84` |
| Escrito por el lote offline | `puntaje_riesgo`, `publicacion_puntaje_riesgo`, `metricas_modelo`, `interno.perfil_vuelo` | `api/migraciones/005_puntaje_riesgo.sql:98`, `api/migraciones/007_publicacion_riesgo.sql:200`, `api/migraciones/012_metricas_modelo.sql:89`, `api/migraciones/013_perfil_vuelo.sql:82` |
| Creado, nunca poblado | `interno.verdad_simulacion` | `api/migraciones/001_esquema.sql:314` |

El esquema `seguridad` (`api/migraciones/002_rls.sql:86`) no contiene tablas ni vistas: es la
capa de funciones `security definer` (`claims`, `uid`, `rol`, `aeropuerto`, `corte_utc`,
`equipaje_visible`, `vuelo_visible`, `nodo_local`, `conexion_visible`, `nombre_zona`) que las
políticas de RLS usan para acotar filas, y su `grant execute` a `api_app` es lo único que el
proceso web recibe (`api/migraciones/002_rls.sql:288`). La **única vista** del esquema público
es `public.incidencia_visible`, con `security_barrier` y la regla de confidencialidad por
columna (`api/migraciones/002_rls.sql:371-399`). RLS está activa en todas las tablas de
`public`.

## 8. El cron

Tres trabajos de `pg_cron`, en la rejilla de cinco minutos y desfasados porque `pg_cron` lanza
en paralelo sin orden garantizado (`api/datos/DETECTOR.md` §2). **Aplicar las migraciones no
agenda nada**: cada trabajo se crea con una llamada explícita a su función de activación.

| Trabajo | Agenda | Activación | Comando agendado |
|---|---|---|---|
| `latam-avanzar-simulacion` | `*/5 * * * *` (0, 5, 10…) | `public.activar_cron_simulacion()` — `api/migraciones/008_cron.sql:209` | `avanzar_simulacion_generador(1, 'cron:'||…, 'CRON')` (`api/migraciones/008_cron.sql:221`) |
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

## 9. El pipeline offline

| # | Paso | Comando o artefacto |
|---|---|---|
| 1 | Aplicar el esquema | `APLICAR_DSN=… api/datos/aplicar_esquema.sh` (`api/datos/APLICACION.md` §2) |
| 2 | Cargar la semilla | `api/datos/importar.py --directorio datasets --incluir-alertas` (`api/datos/importar.py:208`) |
| 3 | Cargar el catálogo del Copiloto | `api/datos/cargar_documentos.py --directorio datasets` (`api/datos/DOCUMENTOS.md`) |
| 4 | Publicar el puntaje y su evidencia | `api/ml/publicar.py` y, opcional, `--metricas` (`api/ml/README.md`) |
| 5 | Exportar y cargar los perfiles | `api/ml/kmeans.py --exportar-destino` → `api/ml/cargar_perfiles.py --datos` |
| 6 | Inicializar el reloj | `select public.inicializar_simulacion();` |
| 7 | Activar las tres agendas | `activar_cron_simulacion()`, `activar_cron_asignacion()`, `activar_cron_deteccion()` |

**Aviso de orden: el número del archivo no es el orden de despliegue.** `008_cron.sql` agenda
una sentencia que llama a `public.avanzar_simulacion_generador(...)`, que instala
`010_generador.sql`, así que `010` va **antes** que `008`; `014` reutiliza la guarda de identidad
de `008` y `015` reemplaza la función de `010`. El orden real está en
`api/datos/aplicar_esquema.sh:40-66` y en `api/datos/DESPLIEGUE.md` §2: aplicar `008` antes de
`010` falla cerrada con `LAT06` y no deja objetos.

Cada paso es idempotente: hash canónico y `ON CONFLICT DO NOTHING` en el importador, ninguna columna
que fije la base en el publicador e `insertados: 0` al repetir el cargador de perfiles.

## 10. Seguridad

| Tema | Regla | Evidencia |
|---|---|---|
| Claims | Rol y aeropuerto salen **solo** de `app_metadata`; `user_metadata` se ignora | `api/app/seguridad/jwt.py:12-13`, `:114-125` |
| JWKS | Firma, `aud`, `exp` con tolerancia y `sub` obligatorio; claves cacheadas 10 min | `api/app/seguridad/jwks.py:4`, `:96` |
| RLS | Activa en todo `public`; el API entra con `api_app`, fija `request.jwt.claims` por transacción y nunca usa `service_role` | `api/migraciones/002_rls.sql:86-288` |
| Límites | 60 req/min en `copiloto` y un cubo compartido de 240 req/min de lectura, por principal y ventana deslizante de 60 s | `api/app/seguridad/limites.py:106-110` |
| Alcance del límite | **Por proceso**: una instancia en `app.state`; con varios workers o réplicas el límite efectivo se multiplica y **no es un límite distribuido** | `api/app/seguridad/limites.py:68-80` |
| Egress | El clasificador es la **única** salida a un tercero, con interruptor tri-estado leído en cada consulta y respaldo local ante cualquier fallo | `api/app/servicios/clasificador.py:116`, `:351-366` |

Sin `COPILOTO_CLASIFICADOR` ni clave no se construye ningún cliente: el modo publicado es
`ESTRUCTURADO` y no hay socket (`api/datos/CLASIFICADOR.md` §2). Encendido, lo que sale es la
pregunta enmascarada y el catálogo de intenciones, nunca el estado, el corte ni los claims (§4).

## 11. Lo que la documentación promete y el código no hace

| Afirmación documentada | Estado real | Evidencia |
|---|---|---|
| El cuaderno compara SVM, KNN, árbol y boosting | Ningún k-NN ni ensemble en `api/`: `grep -rniI 'knn\|KNeighbors\|RandomForest\|GradientBoosting\|ensemble\|ExtraTrees\|DecisionTree' api/app api/evaluacion api/ml/*.py` no devuelve nada. El único modelo de riesgo es un `SVC` | `api/ml/riesgo.py:246`; `AGENT.md:39` atribuye esas variantes al cuaderno |
| El vectorizador es `TfidfVectorizer` de sklearn | Es una reimplementación con biblioteca estándar que **imita** su comportamiento; `api/app/` no importa `sklearn` en ningún módulo | `api/app/servicios/documentos.py:18-24`, `:323` |
| "Sistema multiagente" | Dos pipelines, Copiloto y Centinela, sobre **un** orquestador. No hay bucle de agente, ni planificador, ni registro de herramientas, ni mensajes entre agentes, ni memoria por agente. `rampa` es un router y `detector`/`asignador` son funciones SQL | `api/app/servicios/orquestador.py:356`; `api/migraciones/015_detector_alertas.sql`; `api/migraciones/014_operador_asignacion.sql:329` |
| `panel.py` presta servicio | No tiene consumidor: solo lo importa su propia prueba | `api/pruebas/panel/test_panel.py:47` |
| `interno.verdad_simulacion` alimenta algo | Se crea y se revoca; ninguna migración ni función inserta en ella (solo las pruebas, como fixture) | `api/migraciones/001_esquema.sql:314`; `api/migraciones/002_rls.sql:469-484` |
| `consultas.csv` se importa | El importador carga siete archivos (ocho con alertas) y ninguno es `consultas.csv`: `public.consulta` no tiene filas históricas | `api/datos/importar.py:208-209`; `api/datos/CONSULTAS.md` §7 lo deja como costura futura |
| Existe `public.documento_conocimiento` | Cierto desde `api/migraciones/017_documento_conocimiento.sql`: el catálogo del Copiloto vive en la base y el servicio lo lee con `public.documentos_conocimiento()`; `base_conocimiento.json` es la fuente versionada del lote, no la de la petición | `api/migraciones/017_documento_conocimiento.sql`; `api/app/servicios/documentos.py`; `api/datos/DOCUMENTOS.md` |
| `GET /modelo/metricas` devuelve métricas | En un despliegue recién hecho responde `404 NO_ENCONTRADO`: la tabla nace vacía y solo la llena el publicador offline, que por contrato no apunta a la base viva | `api/app/routers/modelo.py:32-34`; `api/datos/DESPLIEGUE.md` §2 |
| `riesgo.disponible: true` se ve en el piloto | Inalcanzable sin una publicación manual anterior a la marca de la alerta: las 30 alertas de la semilla son anteriores a cualquier `observado_en`, así que el detalle publica `disponible: false` | `api/migraciones/007_publicacion_riesgo.sql:340-420`; `api/datos/RIESGO.md` §5 |
| `api/ml/README.md`: K-Means "no hay router, no hay migración y no hay nada servido" | Falso hoy: existen `013_perfil_vuelo.sql`, `cargar_perfiles.py` y `GET /vuelos/{vuelo_id}/perfil` | `api/migraciones/013_perfil_vuelo.sql:82`; `api/app/routers/vuelos.py:79` |
| `app/servicios/riesgo.py`: la variante disponible "queda fuera de esta unidad" | Falso hoy: la ruta lee la función acotada y publica la variante disponible cuando la función devuelve fila | `api/app/db/rampa.py:774-794`; `api/app/routers/rampa.py:64` |
| `api/datos/GENERADOR.md` describe la creación de alertas y sus cupos | El generador ya no crea casos ni alertas; eso es del detector y `alertas_generadas` vale siempre `0` | `api/datos/DETECTOR.md` §3, §13 |

## 12. Cómo correr y verificar

**TDD.** Entregable de solo documentación: no hay comportamiento ejecutable que poner en rojo, así
que la verificación es de integridad de citas —cada `path:line` de este documento se comprobó
contra el árbol— y de nueva corrida de los `grep` de las afirmaciones negativas de §11.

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
`api/datos/aplicar_datos.sh`, con la salvedad del orden de §9 y de que quedan a mano la
inicialización del reloj y el aprovisionamiento de identidades (`api/datos/APLICACION.md`).
