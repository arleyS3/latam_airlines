# Puntaje de riesgo SVM · primer corte local (T16 · S7-S8)

Piezas del mismo corte, con responsabilidades separadas:

| Archivo | Qué hace | Escribe |
|---|---|---|
| `api/ml/riesgo.py` | Reproduce el modelo y emite **solo** un informe JSON de agregados por `stdout`. Su informe no materializa nada y no expone puntajes por fila. | Nada |
| `api/ml/publicar.py` | Lote **offline** que convierte ese protocolo en filas de `public.puntaje_riesgo` y en su evidencia de publicación, en dos transacciones, e imprime un resumen agregado. Con `--exportar-destino` emite además el artefacto portable de la auditoría. | Sí, solo con DSN explícito |
| `api/ml/cargar_metricas.py` | Aplica al despliegue el artefacto portable que exporta `publicar.py --exportar-destino`: valida el archivo completo y lo inserta en `public.metricas_modelo` en una transacción e idempotente. | Sí, solo con `METRICAS_MODELO_DSN` |
| `api/ml/inferir_simulacion.py` | Unidad **reutilizable** de puntaje en vivo: proyecta las predictoras del lote en el corte del modelo (salida programada - 20 min) desde el manifiesto observado y los escaneos confirmados, y devuelve margen, umbral y identidad del modelo. Sin base de datos. | Nada |
| `api/ml/publicar_simulacion.py` | Trabajo **one-shot** del puntaje vivo: lee candidatos acotados, infiere con el modelo real y publica el puntaje y su evidencia en dos transacciones. Cuarentena las filas con datos defectuosos para no estrellar el avance. | Sí, solo con `PUNTAJE_SIMULACION_DSN` |

Estas piezas cubren `S7` (variante `riesgo` del detalle de alerta) y el límite
de `S8` para `T16`, y el puntaje vivo de `S2 · T3`. La ruta que consumirá el
puntaje sigue en su propia unidad; el
detalle de alerta solo pasa a `disponible: true` cuando existen puntaje, corte
anterior a la alerta y evidencia de publicación observada antes de la alerta
(§6 de `api/datos/RIESGO.md`). Las alertas históricas del piloto son anteriores
a cualquier publicación, así que **siguen** en `disponible: false`: la regla no
se relaja para hacer aparecer puntajes.

## Qué reproduce, y de dónde sale

El protocolo proviene **solo del JSON del cuaderno sin credenciales**
`notebooks/LATAM_Equipaje_Modelo_Predictivo.ipynb` (celdas de los pasos 2 a 5).
Ese archivo se lee como JSON y nunca se ejecuta una celda.

| Elemento | Valor reproducido |
|---|---|
| Predictoras | `NUMERICAS + CATEGORICAS` del cuaderno (las mismas listas y el mismo orden) |
| Etiqueta | `incidencia_final`, usada solo para ajustar y fijar el umbral |
| Metadatos reservados | `equipaje_id`, `vuelo_id`, `fecha_corte_utc`, `particion` |
| Preprocesamiento | mediana + `StandardScaler` en numéricas; moda + `OneHotEncoder(handle_unknown="ignore", sparse_output=False)` en categóricas |
| Modelo | `SVC(kernel="rbf", C=0.1, class_weight="balanced", cache_size=256)` |
| Umbral | F2 máxima **en validación**; en empate, el umbral **más alto** (`atol=1e-12`) |
| Puntuación | margen del SVM (`decision_function`), no una probabilidad |

Aislamiento de datos, en este orden:

1. `validar` comprueba columnas, fechas ISO-8601, metadatos completos y únicos,
   etiqueta binaria, las tres particiones, **cada vuelo en una sola partición**,
   ambas clases por partición y periodos cronológicos `entrenamiento →
   validación → prueba` sin solapamiento. Un fallo detiene el lote.
2. El `Pipeline` se ajusta **solo** con `entrenamiento`, así que el
   preprocesamiento (medianas, escalas, categorías one-hot) tampoco ve
   validación ni prueba.
3. El umbral F2 se calcula **solo** con los márgenes y etiquetas de
   `validacion`.
4. Los márgenes se infieren **solo** en `prueba`; el informe publica únicamente
   su agregado (cantidad, mínimo y máximo). No se emiten etiquetas ni puntajes
   por fila, ni márgenes de entrenamiento o validación.

## Entorno local reproducible

Dependencias del lote (`scikit-learn`, `pandas`, `numpy`, `scipy`) fijadas en
`api/ml/requisitos.txt`. El entorno vive en `api/ml/.venv/`, ya cubierto por la
regla `.venv/` de `.gitignore`, y **nunca** se instala globalmente.

```bash
python3.12 -m venv api/ml/.venv
api/ml/.venv/bin/pip install --index-url https://pypi.org/simple -r api/ml/requisitos.txt
```

Solo índice público de PyPI, sin credenciales, sin archivos de entorno y sin
dependencias fuera del árbol del proyecto. Versiones observadas al declarar este
entorno: Python 3.12.3 con `scikit-learn 1.9.1`, `pandas 3.1.1`,
`numpy 2.5.5` y `scipy 1.18.1`. El lote no necesita `DATABASE_URL` ni red en
tiempo de ejecución.

## Uso

```bash
# datos del repositorio (por defecto)
api/ml/.venv/bin/python api/ml/riesgo.py

# otra copia local del mismo CSV
api/ml/.venv/bin/python api/ml/riesgo.py --datos /ruta/a/ml_features.csv
```

Códigos de salida:

- `0`: informe JSON emitido por `stdout`.
- `2`: datos malformados; mensaje explícito por `stderr` y **sin** salida
  parcial por `stdout`.

El informe tiene esta forma (agregados, sin datos personales ni etiquetas):

```json
{
  "modelo": {"algoritmo": "svm", "kernel": "rbf", "C": 0.1, "class_weight": "balanced", "cache_size": 256, "puntuacion": "margen (decision_function)", "predictoras": ["..."]},
  "particiones": [{"particion": "entrenamiento", "vuelos": 140, "maletas": 6982, "primer_corte": "...", "ultimo_corte": "..."}],
  "validacion": {"regla_umbral": "F2 máxima en validación; en empate se elige el umbral más alto", "umbral": 0.0, "f2": 0.0, "ap": 0.0},
  "prueba": {"maletas": 1508, "margen_min": 0.0, "margen_max": 0.0},
  "servicio": {"materializacion": "diferida", "disponible_desde": "no evidenciado", "publicador": "api/ml/publicar.py (lote offline, dos transacciones)", "motivo": "..."},
  "salida": {"detalle": "solo agregados; sin etiquetas ni puntajes por fila", "archivos_escritos": 0}
}
```

## Guardas de este corte

- No escribe archivos salvo el **artefacto portable** que se pide de forma
  explícita con `--exportar-destino` (ver «Artefacto portable y cargador del
  despliegue»): un JSON con los agregados del lote, nunca puntajes por fila.
  Sin esa bandera no se escribe ningún archivo y todo el estado del lote vive en
  memoria.
- No lee `notebooks/verdad_simulacion.csv` ni ninguna otra fuente de etiquetas
  que no sea `ml_features.csv`.
- No ejecuta celdas del cuaderno, no importa el cuaderno y no toca red, base de
  datos viva, rutas ni despliegues.
- No se inventa el corte `disponible_desde`: el informe de `riesgo.py` lo
  declara como **no evidenciado** y su materialización sigue **diferida**; la
  única escritura del corte es el lote offline explícito de `publicar.py`, con
  DSN por entorno, `ON CONFLICT DO NOTHING` y evidencia en otra transacción.
- `datasets/` es de solo lectura.

## Publicador offline (`api/ml/publicar.py`)

Convierte el lote del modelo en evidencia publicable, sin inventar
disponibilidad. El DSN del destino se toma **solo** de la variable de entorno
`PUNTAJE_RIESGO_DSN`: no existe bandera que lo acepte, nunca se imprime y los
errores se sanean.

La regla es **no reutilizar la conexión del API**: la CLI se niega cuando el
destino tiene el mismo host normalizado, puerto, base y usuario que
`DATABASE_URL` (el accidente de `export PUNTAJE_RIESGO_DSN="$DATABASE_URL"`), y
**permite la misma base con un rol propio** —es el flujo de
`api/datos/APLICACION.md` §3.3, porque la separación de privilegios es por rol y
`public.metricas_modelo` se lee de la base del servicio—. Un destino que no se
puede comparar también se niega, nombrando el motivo: `service=` o
`PGSERVICE`/`PGSERVICEFILE` en el entorno, `host` y `hostaddr` que no son el
mismo servidor, un campo con varios valores, un host que parece numérico y no es
una IPv4 válida, o un campo omitido que libpq completaría con
`PGHOST`/`PGPORT`/`PGDATABASE`/`PGUSER`. Sin `DATABASE_URL` en la terminal la
guarda queda **inerte**. El comando y el orden de las transacciones están en
`api/datos/DESPLIEGUE.md` §2.

```bash
# 1) plan sin conexión: calcula el lote y no escribe nada
api/ml/.venv/bin/python api/ml/publicar.py --seco

# 2) publicación real contra un Postgres local desechable
export PUNTAJE_RIESGO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
api/ml/.venv/bin/python api/ml/publicar.py
```

### Qué escribe, y en qué orden (requisito exacto)

1. Calcula el lote con el mismo protocolo de `riesgo.py`
   (`validar → entrenar → evaluar`): ajuste solo con `entrenamiento`, umbral por
   F2 solo con `validacion` y márgenes por fila solo en `prueba`. Los márgenes
   por fila existen únicamente en memoria, dentro del publicador.
2. **Transacción 1** — inserta un puntaje por maleta de la partición de prueba
   en `public.puntaje_riesgo` con `corte_utc` = el `fecha_corte_utc` de su fila,
   `modelo = SVM-RBF-C0.1`, `version_modelo` derivada del entorno fijado
   (`sk<scikit-learn>-py<python>-c<C>`), `procedencia = LOTE_OFFLINE` y
   `particion = prueba`. No declara `disponible_desde` (lo fija la base) y no
   actualiza nunca una fila: `ON CONFLICT DO NOTHING`.
3. **`COMMIT` de la transacción 1.**
4. **Transacción 2**, distinta y posterior — registra la evidencia en
   `public.publicacion_puntaje_riesgo` (solo el par; la base valida la
   observación y fija `observado_en`). **Registrar la evidencia en la misma
   transacción del puntaje falla con `23514`**: en ese instante el puntaje no
   estaba confirmado. Este orden es un requisito, no una optimización; no lo
   invierta ni lo fusione.
5. Imprime un resumen JSON por `stdout`, sin puntajes por fila:

```json
{
  "modo": "publicacion",
  "modelo": "SVM-RBF-C0.1",
  "version_modelo": "sk1.9.1-py3.12.3-c0.1",
  "umbral": 0.474968,
  "particion": "prueba",
  "puntajes_lote": 1508,
  "puntajes_insertados": 1508,
  "puntajes_existentes": 0,
  "evidencias_registradas": 1508,
  "evidencias_existentes": 0,
  "alertas_con_lectura": 0,
  "escrituras": 2,
  "metricas": null,
  "metricas_registradas": null,
  "artefacto": null
}
```

`metricas`, `metricas_registradas` y `artefacto` quedan en `null` cuando no se
pidieron `--metricas` ni `--exportar-destino`; `escrituras` cuenta **solo**
escrituras en la base (el artefacto es un archivo, no una escritura).

`alertas_con_lectura` cuenta las alertas que hoy podrían recibir la variante
`disponible: true` con las guardas de datos del lector acotado (par exacto,
procedencia held-out, prueba de transacción, `corte_utc` y `observado_en` no
posteriores a la fecha de la alerta, alerta visible al corte); rol y aeropuerto
son por petición. Repetir la corrida es idempotente: `puntajes_insertados` y
`evidencias_registradas` pasan a `0` sin duplicar ni reescribir nada.

Códigos de salida: `0` resumen emitido; `2` datos malformados (o uso inválido,
que argparse informa con el mismo código); `3` entorno o base: falta el DSN,
falta `psycopg` 3, falta el entorno del lote, no se pudo conectar o la
publicación falló. En modo `--seco` la CLI no conecta: los campos de escritura
van en `null` y `escrituras` en `0`.

### Entornos separados en este árbol

`api/ml/.venv` tiene `scikit-learn`, `pandas` y `numpy`; `api/.venv` tiene
`psycopg` 3. **Ningún intérprete existente tiene las dos cosas**, y esta unidad
no instala dependencias nuevas: la publicación real necesita un intérprete con
ambas (el entorno del lote más `psycopg` 3). Por eso las pruebas se reparten:

```bash
# lote del modelo, CLI en seco y errores de entorno (sin base)
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v

# publicación real contra el Postgres 16 desechable (Docker local)
api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_publicar.py" -v
```

Cada corrida omite con motivo explícito la mitad que su intérprete no puede
ejercer. La primera cubre configuración y predictoras contra el JSON del
cuaderno, partición temporal y vuelos disjuntos, aislamiento de
entrenamiento/validación/prueba, regla de desempate del umbral con una
referencia independiente por fuerza bruta, datos malformados que detienen el
lote, que la CLI no escribe archivos ni emite puntajes por fila, y que el
informe de `riesgo.py` sigue sin exponer márgenes. La segunda arranca un
Postgres 16 desechable con `001`, `002`, `003`, `005` y `007`, siembra los CSV
históricos en solo lectura y verifica: doble corrida idempotente, evidencia
única por puntaje y registrada solo tras el `COMMIT`, append-only de ambas
tablas, nada publicado fuera de la partición de prueba, la variante
`disponible: true` solo para una alerta sintética con fecha igual o posterior a
`observado_en`, y que las 30 alertas históricas de la semilla siguen en `NULL`.

### Artefacto portable y cargador del despliegue (`api/ml/cargar_metricas.py`, T4)

El publicador no reutiliza la conexión del API (§ guardas) y el despliegue
necesita publicar la auditoría del modelo en `public.metricas_modelo`. Para que
el lote pueda quedarse en su entorno —un portátil, CI, un Postgres desechable— y
el despliegue recibir solo el resultado, el corte se parte en dos, igual que
`kmeans.py --exportar-destino` + `cargar_perfiles.py`:

```bash
# 1) en el entorno del lote: publica contra su almacén y emite el artefacto
api/ml/.venv/bin/python api/ml/publicar.py --metricas \
    --exportar-destino /tmp/metricas_modelo.json

# 2) en el despliegue: el cargador solo necesita la biblioteca estándar y psycopg 3
api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json --seco
export METRICAS_MODELO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json
```

**Contrato del artefacto** (JSON, marca `metricas_modelo/1`): las columnas de
`012_metricas_modelo.sql` que el lote puede declarar —`modelo`,
`version_modelo`, `umbral`, `particion`, `filas_entrenamiento`,
`filas_validacion`, `filas_prueba`, `f2_validacion`, `ap_validacion`,
`puntajes_publicados`, `evidencias_registradas`— y nada más. No lleva
`calculado_en` (lo fija el servidor de destino), ni `puntajes_legibles` (lo
calcula su lector), ni un solo `equipaje_id`/`vuelo_id`: solo agregados.
`--exportar-destino` se niega a escribir dentro de `datasets/` y no sobrescribe
un archivo existente sin `--forzar`; con `--seco` el publicador rechaza la
bandera en vez de inventar los conteos que no observó.

**Reglas del cargador:** el DSN se lee **solo** de `METRICAS_MODELO_DSN` —nunca
de `DATABASE_URL`, no hay bandera que lo acepte y nunca se imprime—; el
artefacto se valida **completo** antes de conectar (claves exactas, catálogos,
versión, umbral finito, F2/AP en `[0, 1]`, filas positivas, evidencias ≤
puntajes) y una sola comprobación fallida lo detiene con código `2` sin escribir;
la carga es **una** transacción con `ON CONFLICT (modelo, version_modelo,
particion, umbral) DO NOTHING`, así que repetirla informa `insertados: 0` y no
reescribe `calculado_en`; el resumen publica la publicación **vigente**
(`vigente`, `es_la_publicacion_vigente`), que es la que sirve
`public.metricas_modelo_ultimas()`. Si el destino no tiene `012`, sale con
código `3` nombrando la migración. El cargador no calcula métricas, no lee
puntajes y no fabrica disponibilidad.

Códigos de salida del cargador: `0` resumen emitido; `2` artefacto malformado o
uso inválido (incluye un archivo dentro de `datasets/`); `3` entorno o base.

Pruebas (necesitan `psycopg` 3 y el Postgres 16 desechable del arnés):

```bash
api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_cargar_metricas.py" -v
```

## Diferido (fuera de este corte)

- Cablear el puntaje en `GET /api/v1/rampa/alertas/{id}` y en su contrato
  OpenAPI.
- Cualquier comparación de métricas en prueba: la partición de reserva se usa
  solo para inferir márgenes.
- Publicar antes del corte de las alertas históricas: exigiría un lote con
  evidencia anterior a esas fechas, que este escenario no tiene.
- La inferencia en vivo (`inferir_simulacion.py`) calcula; **conectarla** al
  generador, decidir elegibilidad en base, persistir el puntaje y publicarlo en
  el panel es de `T3`.

## Inferencia en vivo sobre la simulación (`api/ml/inferir_simulacion.py`, T2 · S2)

Unidad de **cálculo reutilizable**, sin base de datos, sin agenda, sin
persistencia y sin panel: `T3` la llama, guarda el resultado y lo expone. No
repite el contrato del modelo ni lo reentrena por fila.

| Elemento | Dueño |
|---|---|
| Predictoras, preprocesamiento, `SVC(rbf, C=0.1, class_weight="balanced")`, umbral F2 en validación y margen | `api/ml/riesgo.py` (`cargar`, `validar`, `entrenar`, `evaluar`, `puntuacion`) |
| Identidad persistida `SVM-RBF-C0.1` y `version_modelo` (`sk…-py…-c0.1`) | `api/ml/publicar.py` (`MODELO`, `version_modelo`) |
| Proyección al corte, estados y margen por equipaje | `inferir_simulacion.py` |

El contexto (pipeline + umbral) se ajusta **una sola vez por proceso** desde
`datasets/derivados/ml_features.csv` y se guarda en memoria: no hay `pickle`,
ni `joblib`, ni artefacto en disco, y ninguna fila dispara un reajuste.

### Frontera para T3

```python
import inferir_simulacion as inferencia  # api/ml en sys.path (lo agrega el módulo)

resultado = inferencia.puntuar_equipaje(
    {
        "equipaje_id": "BAG-000001", "vuelo_id": "VUE-0001",
        "fecha_checkin_utc": ..., "peso_kg": 10.2, "tipo_equipaje": "Regular",
    },
    {
        "vuelo_id": "VUE-0001", "fecha_operacion": date(2026, 7, 1),
        "salida_programada_utc": ..., "cantidad_equipajes": 47,
    },
    [{"tipo_evento": "CHECKIN", "resultado_lectura": "CONFIRMADO", "fecha_hora_utc": ...}],
    ahora_utc=reloj_de_la_simulacion,
)
resultado.estado, resultado.como_dict()
```

`como_dict()` publica `estado`, `motivo`, `corte_utc` (ISO-8601 UTC con `Z`),
`modelo`, `version_modelo`, `umbral`, `puntaje` y `supera_umbral` (inclusivo,
`>=`, como el lector de la base). `puntuar_equipaje(..., contexto=...)` acepta un
contexto ya preparado (`preparar_contexto`) para calentar la caché al arrancar.

| Estado | Cuándo | Qué trae |
|---|---|---|
| `PUNTAJE` | El corte ya se alcanzó y hay al menos un `CONFIRMADO` al corte | `puntaje`, `supera_umbral`, `caracteristicas` |
| `RETENIDO` | El corte (salida programada - 20 min) aún no se alcanza: no se leen escaneos futuros | `motivo`, `corte_utc`; el mismo insumo se puntúa después |
| `NO_ELEGIBLE` | El corte pasó y no hay escaneo confirmado: el contrato del lote exige uno | `motivo`, `corte_utc`; no se imputa |

### Proyección al corte del modelo

`corte = salida_programada_utc - 20 min`; solo cuentan los escaneos
`resultado_lectura = CONFIRMADO` con `fecha_hora_utc <= corte`. El manifiesto
aporta `peso_kg`, `tipo_equipaje` y `cantidad_equipajes` del vuelo (nunca el
conteo de filas vivas, que a media simulación está incompleto). Fórmulas y
zonas, verificadas por paridad exacta con las 10 000 filas de
`ml_features.csv`:

| Característica | Fórmula |
|---|---|
| `anticipacion_checkin_min` | `salida_programada_utc - fecha_checkin_utc` |
| `hora_salida_programada_scl` | hora de la salida en `America/Santiago` (no UTC) |
| `dia_semana`, `mes` | `vuelo.fecha_operacion` (`weekday()`: lunes = 0) |
| `escaneos_confirmados` | conteo de `CONFIRMADO` con `fecha <= corte` |
| `clasificacion_origen_confirmada` | 1 si hay `CLASIFICACION_ORIGEN` confirmado al corte |
| `minutos_desde_ultimo_escaneo` | `corte - último CONFIRMADO`, redondeado a 2 decimales |

Nunca se consulta `interno.verdad_simulacion` ni `incidencia_final`: las claves
extra del mapeo se ignoran y la etiqueta no es una entrada. La deriva
categórica (un `tipo_equipaje` nuevo) la absorbe el
`OneHotEncoder(handle_unknown="ignore")` del pipeline existente, sin reajustar.

### Límites de esta unidad

- Necesita `scikit-learn` (entorno del lote). La imagen del API no lo incluye,
  así que `T3` debe puntuar fuera de ese proceso; este módulo no importa
  `psycopg` ni abre conexiones.
- La caché es por proceso: varios workers ajustan una vez cada uno. Conviene
  calentarla al arrancar con `preparar_contexto()`.
- Es cálculo, no disponibilidad: `PUNTAJE` no habilita `riesgo.disponible: true`
  en el detalle de alerta; eso exige el puntaje persistido y su evidencia de
  publicación (§6 de `api/datos/RIESGO.md`).

### Pruebas

```bash
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml \
    -p 'test_inferir_simulacion.py' -v
```

Cubren: paridad de las 10 000 filas con `ml_features.csv` (incluida la hora
local, `dia_semana`, `mes` y el redondeo de minutos), exclusión de escaneos
posteriores al corte, estados `RETENIDO`/`NO_ELEGIBLE`, entrada sin zona,
rechazo de un vuelo que no corresponde al equipaje, deriva categórica sin
reajuste, ajuste único del contexto, coincidencia exacta del margen y del umbral
con `riesgo.evaluar`/`riesgo.puntuacion`, y ausencia de `pickle` o de archivos
escritos.

## Publicador vivo y su imagen (`api/ml/publicar_simulacion.py`, T3 · S2)

Cierra la frontera de `inferir_simulacion.py`: es el proceso **one-shot** que
corre fuera del API (cron de Railway), no un servidor. Primero repara evidencias
pendientes; después recorre hasta `--limite` candidatos del generador, calcula el
margen y publica el puntaje y —en otra transacción— su evidencia. Repetir la
corrida no duplica nada.

```bash
# plan sin conexión ni escrituras (no necesita DSN)
api/ml/.venv/bin/python api/ml/publicar_simulacion.py --seco

# una pasada acotada contra un Postgres desechable (el DSN va SOLO por entorno)
export PUNTAJE_SIMULACION_DSN="host=... dbname=... user=lote_offline"
api/ml/.venv/bin/python api/ml/publicar_simulacion.py --limite 100
```

- El DSN se lee **solo** de `PUNTAJE_SIMULACION_DSN`; no hay bandera, nunca se
  imprime y no se usa `DATABASE_URL` como respaldo. La conexión del API es de
  otro rol y la base la rechaza (`sesion_confiable()`).
- Una fila cuya proyección falla se **cuarentena** con motivo
  `PROYECCION_INVALIDA` y revisión 15 min…24 h: no vuelve a llenar el límite en
  cada corrida, no se marca como puntuada y el publicador borra la cuarentena si
  el puntaje llega a publicarse. Una caída de base o un fallo de seguridad **no**
  se cuarentena: aborta con código `3`.
- Salida: un JSON de agregados por `stdout`. Códigos: `0` completa; `2` uso
  inválido o fila defectuosa; `3` entorno o base.

### Imagen y contexto

```bash
# build desde la raíz del repositorio (solo lee la allowlist específica)
docker build -f api/ml/Dockerfile -t latam-riesgo-vivo .

# verificación sin red ni base
docker run --rm --network none latam-riesgo-vivo python /app/api/ml/publicar_simulacion.py --help
docker run --rm --network none latam-riesgo-vivo python /app/api/ml/publicar_simulacion.py --seco
```

`api/ml/Dockerfile.dockerignore` es la **allowlist** del contexto que BuildKit
aplica en lugar del `.dockerignore` raíz para esta imagen: entran solo
`api/ml/*.py`, `api/ml/requisitos.txt` y `datasets/derivados/ml_features.csv`.
El `.dockerignore` del servicio del API queda intacto; la imagen no arrastra
`.venv/`, pruebas, secretos ni el resto del repositorio. La cadencia del cron y
las variables del servicio están en `api/ml/railway.toml` y
`api/datos/DESPLIEGUE.md` §3.1.

### Pruebas

```bash
# contrato de la migración y su diferencial offline (Postgres desechable)
python3 -m unittest discover -s api/pruebas/riesgo_publicacion_db \
    -p 'test_riesgo_simulacion.py' -v

# integración generador -> modelo real -> base -> panel (entorno del lote)
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml \
    -p 'test_publicar_simulacion.py' -v
```

Cubren el flujo real con `SVM-RBF-C0.1`, la exclusión de escaneos posteriores al
corte, la ausencia de verdad interna, la lectura del operador sin
retroactividad, la idempotencia, la cota y el avance con filas defectuosas
(cuarentena y revisita), además de las guardas de rol y DSN.

## Perfiles retrospectivos por vuelo con K-Means (`api/ml/kmeans.py`, T24 · S7)

Lote **offline** que agrupa vuelos, separado del Centinela por `AGENT.md` §6.1.
No hay router, no hay migración y no hay nada servido: este corte entrega solo
el lote y su informe. Si algún día se expone, será un endpoint nuevo con el
mismo sobre, nunca dentro de las cinco rutas actuales.

El protocolo se reproduce **solo** desde el JSON del cuaderno sin credenciales
`notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb` (pasos 1 a 3). Ese archivo se
lee como JSON y nunca se ejecuta una celda. Datos: `datasets/derivados/kmeans_features.csv`
(200 filas, una por vuelo), de solo lectura.

| Elemento | Valor reproducido |
|---|---|
| Variables | `cantidad_equipajes`, `retraso_salida_min`, `retraso_llegada_min`, `tasa_sin_clasificacion_pct`, `tasa_sin_carga_pct`, `tasa_sin_faja_pct`, `tiempo_medio_faja_min` (las siete operacionales del cuaderno) |
| Metadatos | `vuelo_id`, `fecha_operacion`, `mes`, `franja_horaria`: describen el resultado y **nunca** entran al modelo |
| Escalado | `StandardScaler` ajustado sobre los mismos 200 vuelos (no hay partición de entrenamiento) |
| Búsqueda de k | `k_max = min(8, n - 1, filas distintas)`; un `KMeans` por `k = 1…k_max` |
| Modelo | `KMeans(init="k-means++", n_init=50, random_state=42)` |
| Selección de k | silueta máxima; en empate, el **menor** `k` (la silueta de `k = 1` no existe y no compite) |
| Perfiles | centroide en unidades originales, tamaño, proporción y etiqueta de rasgos dominantes; orden de menor a mayor retraso medio de llegada, con las descripciones del cuaderno (`Menor retraso medio`, `Perfil intermedio`, `Mayor retraso medio`) |
| Etiqueta | se deriva de los **dos** rasgos de mayor `\|z\|` del centroide estandarizado y solo declara la dirección (`… por encima/debajo de la media`); no inventa significado de negocio |

Salida: informe JSON **determinista** por `stdout` con `modelo`, `seleccion` (k
`k_max`, `k`, `silueta` y la tabla de candidatos con inercia), `perfiles`,
`asignacion` (un vuelo por fila, en el orden del CSV) y `exportacion`.
Resultado observado en este corte: `k = 2` con silueta `0.260758` y grupos de
161 y 39 vuelos.

### Comando operativo

```bash
# informe JSON por stdout; no escribe ningún archivo
api/ml/.venv/bin/python api/ml/kmeans.py

# sobre otra copia local del mismo CSV
api/ml/.venv/bin/python api/ml/kmeans.py --datos /ruta/a/kmeans_features.csv

# plan de exportación: calcula el informe, valida el destino y NO escribe
api/ml/.venv/bin/python api/ml/kmeans.py --seco --exportar-destino /tmp/perfil_vuelo.csv

# exportación real del CSV para un cargador posterior (fuera de la base)
api/ml/.venv/bin/python api/ml/kmeans.py --exportar-destino /tmp/perfil_vuelo.csv

# permitir sobrescribir un CSV de exportación existente
api/ml/.venv/bin/python api/ml/kmeans.py --exportar-destino /tmp/perfil_vuelo.csv --forzar
```

Códigos de salida:

- `0`: informe emitido (con o sin CSV exportado).
- `2`: datos malformados o uso inválido (destino dentro de `datasets/`, destino
  existente sin `--forzar`, destino que es un directorio, directorio padre
  inexistente); mensaje explícito por `stderr` y **sin** salida parcial por
  `stdout`.
- `3`: no se pudo escribir el CSV (error de entrada/salida).

`--seco` calcula el mismo informe y aplica las mismas guardas de destino, pero
no escribe: `exportacion.escrituras` y `salida.archivos_escritos` quedan en `0`
y el destino se informa solo como plan.

### Contrato de columnas del CSV exportado

`--exportar-destino` escribe un único archivo plano UTF-8 **sin BOM**, con
saltos de línea LF, cabecera en este orden exacto y una fila por vuelo (200).
Es la entrada de un cargador posterior para `interno.perfil_vuelo` (tabla
**sin** migración en este corte): el lote no abre conexiones ni escribe en
Postgres.

| Columna | Tipo | Contenido |
|---|---|---|
| `vuelo_id` | texto | Clave natural del vuelo tal como aparece en el CSV de origen; es la llave de unión, no una variable del modelo |
| `perfil` | entero | Perfil `1…k` ordenado por retraso medio de llegada ascendente |
| `cluster` | entero | Etiqueta cruda de K-Means (`0…k-1`) para trazabilidad |
| `etiqueta` | texto | Etiqueta corta de rasgos dominantes del perfil (la misma del informe) |
| `k` | entero | Número de grupos elegido por silueta |
| `silueta` | decimal | Silueta del `k` elegido, con 6 decimales |
| `protocolo` | texto | Firma del protocolo (`kmeans++/semilla42/n_init50/sklearn…`) |

La guarda de escritura es explícita: el lote **nunca** escribe dentro de
`datasets/` (tampoco a través de `..`), no crea directorios y no sobrescribe un
archivo existente salvo `--forzar`.

### Límites de interpretación (no negociables)

- El análisis es **retrospectivo** y **por vuelo**: describe la operación ya
  terminada de los vuelos simulados del piloto. No hay horizonte futuro.
- **No es un predictor**: no clasifica equipajes ni vuelos futuros, no usa
  etiquetas de incidencia y no se valida contra ellas.
- **Nunca se sirve como puntaje de riesgo**: no alimenta `riesgo`, no entra en
  `GET /api/v1/rampa/alertas/{id}` y no ordena la revisión del operador.
- La silueta se lee con los promedios y el tamaño de cada grupo; un valor
  cercano a cero indica solapamiento entre perfiles, y los grupos pueden
  solaparse aunque estén separados en la escala estandarizada.
- Las etiquetas describen rasgos del centroide; no son diagnósticos ni
  atribuyen causas, pérdidas ni tasas a la aerolínea.
- Repetir la corrida produce el mismo informe: semilla fija, `n_init` fijo y
  ninguna fuente de azar fuera del entorno declarado en `api/ml/requisitos.txt`.

Pruebas (mismo entorno del lote):

```bash
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_kmeans.py" -v
```
