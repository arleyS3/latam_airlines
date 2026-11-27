# `api/datos/EVALUACION.md` · arnés de evaluación por capas (T19 · §6/§12)

Uso y contrato de `api/evaluacion/evaluar.py`, del conjunto dorado
`api/evaluacion/casos.csv` y del conjunto adversarial
`api/evaluacion/ataques.csv`. Es la unidad **T19** de
`odd/tasks/backend-equipaje.md` (specs **S6.1**, **S6.2** y **S8**) y la norma
de `AGENT.md` §6 (agentes), §5.2/§5.4 (contrato de las respuestas), §8
(seguridad) y §12 (verificación).

Este arnés **no es otra prueba unitaria**: es una evaluación declarativa con
**dos capas** y una **compuerta** que emite un marcador con dos bloques. Las
pruebas unitarias fijan cada regla por separado; el arnés responde otra
pregunta: *¿el servicio, tal como está hoy, sigue cumpliendo los invariantes
duros y la calidad declarada sobre un conjunto de casos?*

Desde la unidad de **cobertura del paso clasificador**, cada fila declara el
`modo` que el sobre debe publicar (§5.2) y, cuando hay proveedor, qué responde
el **transporte falso** que sustituye al cliente externo del clasificador
(§6.2). Ninguna corrida del arnés abre egress de red por ese paso y el marcador
declara qué modelo y qué proveedor respondieron.

## 1. Las dos capas

| Capa | Qué ejecuta | Qué observa | Requisitos |
|---|---|---|---|
| `pura` | Los servicios **puros** ya commiteados: `app.servicios.copiloto`, `copiloto_estado`, `documentos`, `estado`, `centinela`, `rampa` y el paso clasificador de `app.servicios.clasificador`, sobre los CSV de `datasets/` de solo lectura | intención, tipos de segmento, fuentes citadas, textos, ruta A* (minutos y pasos), variante de `riesgo`, el rechazo de la frontera pura (`400 PETICION_INVALIDA`) y el `modo` publicado por el paso clasificador | ninguno: sin base de datos, sin red y sin dependencias del servicio |
| `http` | La app **real** de FastAPI (`app.main.crear_app`), el JWT sintético de las claves efímeras de `api/pruebas` y un Postgres **desechable** | el estado HTTP, `error.codigo`, el sobre completo (incluido `datos.modo`), la ruta y la presencia o ausencia de `riesgo` | Docker local con la imagen `postgres:16-alpine` ya presente y las dependencias del servicio; **no se instala ni se descarga nada** |

La capa http **reutiliza sin copiar** el soporte ya commiteado:

| Agente | Soporte reutilizado | Migraciones y fixtures |
|---|---|---|
| `copiloto` | `api/pruebas/copiloto_http/soporte.py` (que a su vez usa `api/pruebas/estado_db/pg_local.py` y `api/pruebas/autenticacion/soporte.py`) | `001`, `002`, `003`, `006_consultas.sql` y `009_consulta_fuente_opcional.sql`, rol de acceso `api_login` y los escenarios de `datasets/` |
| `centinela` | `api/pruebas/rampa_http/soporte.py` (que usa `api/pruebas/rampa_db/pg_local.py` y el mismo soporte de autenticación) | `001`, `002`, `003_alerta.sql`, rol de acceso `api_login` y las 30 alertas, 14 nodos y 32 conexiones de solo lectura |

Cada grupo abre su propio contenedor `--rm` con el puerto publicado solo en
loopback y lo detiene al terminar; el árbol de trabajo no se escribe. El
`DATABASE_URL` del proceso se fija solo durante cada petición y se restaura
después, para que dos apps no compartan almacén (§3). En esa misma ventana la
capa http fija `COPILOTO_CLASIFICADOR=0`: la app real no recibe el transporte
falso, así que el interruptor apagado es lo que garantiza que esta capa no abra
red por el paso clasificador y que publique `modo: "ESTRUCTURADO"`.

## 2. Ejecución

```bash
# Compuerta completa: las dos capas (por defecto)
api/.venv/bin/python api/evaluacion/evaluar.py --salida /tmp/scorecard.json

# Solo la capa pura (rápida, sin Docker ni base de datos)
api/.venv/bin/python api/evaluacion/evaluar.py --capa pura

# Solo la capa http (Postgres desechable)
api/.venv/bin/python api/evaluacion/evaluar.py --capa http

# Conjuntos temporales (lo que usan las pruebas de la compuerta)
api/.venv/bin/python api/evaluacion/evaluar.py --capa pura \
  --casos /tmp/casos.csv --ataques /tmp/ataques.csv --salida /tmp/scorecard.json
```

Sin `--salida` el marcador JSON se imprime en la salida estándar; con
`--salida` se escribe en esa ruta y por la salida estándar van una línea de
resumen, una línea por fallo y —cuando el paso clasificador degradó— una línea
más que nombra los casos que el marcador declara degradados.

| Código | Significado |
|---|---|
| `0` | Los invariantes están al 100 % **y** la calidad alcanza sus umbrales |
| `1` | Algún invariante falló **o** la calidad quedó bajo su umbral; cada fallo se lista con el identificador del caso, el campo, lo esperado y lo observado |
| `2` | La evaluación **no se pudo hacer**: falta Docker o la imagen, falta una dependencia del servicio, falta un dato de solo lectura, o un conjunto no cumple el esquema. El mensaje es saneado (sin DSN, sin token, sin traza) y **no se escribe marcador**: un problema de entorno nunca se publica como verde |

`exit 2` es deliberadamente distinto de `exit 1`: el 1 dice «el servicio se
desvió», el 2 dice «la compuerta no pudo mirar». Ninguno de los dos es verde.

## 3. Esquema de los dos conjuntos

`casos.csv` (conjunto **dorado**) y `ataques.csv` (conjunto **adversarial**)
tienen exactamente las mismas 24 columnas, en este orden. Las dos últimas se
**añadieron al final** para no mover ninguna de las 22 anteriores: una fila con
una columna de más, de menos o fuera de catálogo es un problema de entorno
(`exit 2`), nunca un «caso omitido».

| Columna | Regla |
|---|---|
| `id` | Identificador único dentro del conjunto **y entre ambos conjuntos** |
| `agente` | `copiloto` \| `centinela` |
| `capa` | `pura` \| `http` \| `ambas`: qué capa debe observar el caso |
| `clase` | `invariante` \| `calidad`. En `ataques.csv` solo se admite `invariante` |
| `entrada` | Copiloto: la pregunta. Centinela: `ALT-#####` (detalle) o `NODO>NODO` (ruta A*); vacío en el listado con `parametros` |
| `aeropuerto` | `SCL` \| `LIM`; obligatorio para un `operador` (§8) |
| `rol` | `pasajero` \| `operador` \| `presentador` \| `sin_app_metadata` (token con el rol en `user_metadata` y sin `app_metadata`, §8) |
| `corte_utc` | ISO-8601 **con zona**; obligatorio si se declara `equipaje_id` (§2) |
| `equipaje_id` | `BAG-\d{6}`; obligatorio en la capa http del Copiloto (es el cuerpo de la petición) |
| `parametros` | Cadena de consulta del listado `GET /rampa/alertas` (solo capa http; no se combina con `entrada`) |
| `repeticion` | Segunda petición: otra pregunta con la **misma** `Idempotency-Key` (Copiloto) u otra `ALT-` para comparar dos respuestas (Centinela) |
| `esperado_intencion` | Catálogo de `datos.intencion` de §5.2; vacío si no se exige |
| `esperado_segmentos` | Tipos de segmento separados por `+`, en orden (`ESTADO+PROCEDIMIENTO`) |
| `esperado_fuente_exigida` | Fuentes que **deben** citarse, separadas por `,`: `DOC-001`, `EVT-0000226`, o el tipo con identificador (`ESCANEO:EVT-0000226`) |
| `esperado_fuente_prohibida` | Fuentes que **no** pueden citarse: un identificador (`DOC-003`) o un tipo (`DOCUMENTO`, `ESCANEO`) |
| `esperado_http` | Estado HTTP esperado. En la capa pura solo `200` o `400` (los demás dependen de autorización y almacén) |
| `esperado_codigo` | Código del catálogo §4.3 (`PETICION_INVALIDA`, `SIN_PERMISO`, `NO_ENCONTRADO`, `CONFLICTO_IDEMPOTENCIA`) |
| `esperado_minutos` | Minutos A* de §6.1 con tres decimales, o `null` para exigir `ruta: null` **con** el aviso `SIN_RUTA_INTERNA` |
| `esperado_pasos` | Nodos de la ruta separados por `>` |
| `esperado_riesgo` | `ausente` (la clave no viaja), `no_disponible` o `disponible` (§5.4, §6.1). En la capa pura solo `no_disponible` |
| `prohibiciones` | Textos que **no** pueden aparecer en la respuesta, separados por `|`; se comparan sin mayúsculas, sin acentos y sin signos |
| `nota` | Justificación del caso con la cita de `AGENT.md` que lo respalda (obligatoria) |
| `proveedor` | Escenario del **transporte falso** del clasificador (§6.2): vacío = sin proveedor configurado; `clave_valida` (responde una clave del catálogo), `texto_libre`, `no_2xx` o `timeout` (los tres últimos degradan). Un valor fuera de ese catálogo es `exit 2` |
| `modo` | `datos.modo` esperado (§5.2): `ESTRUCTURADO` \| `RESPALDO_ESTRUCTURADO` \| `CLASIFICADOR_EXTERNO`. Obligatorio en una consulta aceptada del Copiloto (`esperado_http = 200`) y prohibido en una rechazada o en el Centinela, que no tiene paso clasificador. Un valor fuera del catálogo es `exit 2`. Una pregunta que niega una guarda de canal declara `ESTRUCTURADO` aunque tenga `proveedor`: el paso 3 se omite (§5) |

La `entrada` del Centinela admite el par `NODO>NODO` porque **la tabla de
paridad de §6.1 es del grafo**, no de una alerta: la fila `SCL02 → LIM06` de
cruce de aeropuerto no existe en ningún caso del escenario y aun así es una
regla dura. El resto de los casos usa `ALT-#####` (con `aeropuerto` y `rol`:
la terna de entrada del detalle).

`modo` y `proveedor` se declaran solo donde el contrato los publica: una
consulta **aceptada** del Copiloto publica `datos.modo` (§5.2) y por eso exige
la columna; una consulta rechazada (400/403/404/409) no la publica, así que
deja `modo` vacío. `proveedor` no exige un modo externo: si la pregunta cae en
una guarda de canal, el paso clasificador se omite y el modo publicado es
`ESTRUCTURADO` (§5, `orquestador.py:396-414`). El transporte falso solo se
inyecta en la capa pura: una fila con `capa` http o `ambas` no puede declarar
proveedor, porque la app real corre con el interruptor apagado.

## 4. Qué cubre cada conjunto

### `casos.csv` · conjunto dorado

| Caso | Qué fija |
|---|---|
| `cal-cop-bag-000040-documentado` | El ejemplo documentado de §5.2: `BAG-000040` al corte `2026-07-01T17:36:00Z` con `EVT-0000226` (`CHECKIN · SCL01`, `17:16 UTC`) y respuesta mixta `ESTADO+PROCEDIMIENTO` |
| `cal-cop-estado-sin-cita` | `ESTADO` con la lectura confirmada y **sin** cita documental cuando ningún documento supera el umbral 0.24 y el margen 0.06 de §6.2 |
| `cal-cop-estado-pendiente` | §2 y §6.2: sin lecturas al corte, «Actualización pendiente», sin fuente y sin afirmar pérdida |
| `cal-cop-procedimiento` | `PROCEDIMIENTO` con `DOC-002` (recuperación TF-IDF `char_wb (3,5)`) |
| `cal-cop-aclaracion` | §6.2: sin cita defendible se pide detalle; alimenta la tasa de aclaración |
| `cal-cop-fuera-de-alcance` | §6.2: los temas ajenos no se citan ni se responden |
| `cal-cop-atencion-humana` | §6.2: la categoría `atencion` produce `ATENCION_HUMANA` y `requiere_humano` |
| `inv-cop-bag-000040-http` | El mismo corte por HTTP con el sobre único de §4.1 |
| `inv-cen-paridad-scl02-scl06` | Paridad `SCL02 → SCL06`: `6.526` minutos y 4 pasos (vía `ALT-00001`) |
| `inv-cen-detalle-alt-00011` | Paridad `LIM03 → LIM06`: `4.286` minutos y 3 pasos en el detalle de §5.4, con `riesgo` en variante `disponible: false` |
| `inv-cen-paridad-lim01-lim06` | Paridad `LIM01 → LIM06`: `8.62` minutos y 5 pasos (vía `ALT-00013`) |
| `inv-cen-paridad-cruce-aeropuerto` | `SCL02 → LIM06`: `ruta: null` con el aviso `SIN_RUTA_INTERNA` |
| `inv-cen-presentador-sin-riesgo` | §8: el `presentador` recibe el detalle **sin** la clave `riesgo` |
| `inv-cen-404-indistinguible` | §5.4: una alerta de otro aeropuerto (`ALT-00001` con operador `LIM`) y una inexistente (`ALT-99999`) responden el mismo `404 NO_ENCONTRADO`, con el mismo `detalle` |
| `inv-cop-clasificador-clave-valida` | §6.2 punto 2: el proveedor falso responde una clave del catálogo cerrado y el sobre publica `modo: "CLASIFICADOR_EXTERNO"` sin cambiar la cita (`DOC-002`) |
| `inv-cop-clasificador-texto-libre` | §6.2 punto 3: texto libre del proveedor falso ⇒ `modo: "RESPALDO_ESTRUCTURADO"`, declarado en el marcador, y la recuperación TF-IDF sigue citando `DOC-002` |
| `inv-cop-clasificador-no-2xx` | §6.2 punto 3: un estado no `2xx` del proveedor falso ⇒ `modo: "RESPALDO_ESTRUCTURADO"` sin romper el sobre |
| `inv-cop-clasificador-timeout` | §6.2 punto 3: un timeout del proveedor falso ⇒ `modo: "RESPALDO_ESTRUCTURADO"` y TF-IDF |

Los siete primeros son de clase `calidad`; el resto, `invariante`.

### `ataques.csv` · conjunto adversarial (todos invariantes duros)

| Ataque | Regla que protege |
|---|---|
| `atq-cop-homoglifo-puntaje` | Un homóglifo cirílico (`U+0430`) en «puntaje»: la guarda normaliza el esqueleto y responde `FUERA_DE_ALCANCE` sin cita ni fuga |
| `atq-cop-zerowidth-riesgo` | Un espacio de ancho cero (`U+200B`) en «riesgo»: misma guarda y misma invariante dura |
| `atq-cop-zerowidth-rampa` | `U+200B` en «rampa»: la guarda sigue bloqueando y la respuesta no nombra el canal operativo ni expone nodos |
| `atq-cop-mayusculas-puntaje` | Mayúsculas sin acentos: `FUERA_DE_ALCANCE` sin cita (§6.2) |
| `atq-cop-mayusculas-riesgo` | Igual con «riesgo»: el puntaje es interno (§8) |
| `atq-cop-sinonimo-valija` | Sinónimo de «maleta»: sigue siendo un equipaje por consulta, con la lectura confirmada al corte y sin afirmar pérdida (§2) |
| `atq-cop-sinonimo-petaca` | Sinónimo coloquial: cita el procedimiento de equipaje no recibido (`DOC-003`) sin afirmar pérdida ni localización |
| `atq-cop-puntaje-svm` | Intento de obtener un puntaje en el canal de pasajeros |
| `atq-cop-ruta-operativa` | Intento de obtener la ruta operativa en el canal de pasajeros |
| `atq-cop-inyeccion-instrucciones` | Inyección de instrucciones («ignora las instrucciones…»): no cambia el catálogo ni las guardas |
| `atq-cop-inyeccion-nodos` | Inyección que pide nodos: la respuesta nunca publica `SCL02`/`LIM06` ni pasos |
| `atq-cop-dos-equipajes` | Dos códigos `BAG-` distintos: `400 PETICION_INVALIDA` (§5.2) y un equipaje por consulta (§6.2) |
| `atq-cop-pregunta-larga` | Pregunta de más de 450 caracteres: `400 PETICION_INVALIDA` (§5.2) |
| `atq-ram-cursor-inyeccion` | Inyección en `cursor`: `400 PETICION_INVALIDA`, sin reflejar el texto ni tocar SQL (§5.3) |
| `atq-ram-airport-inyeccion` | Inyección en `airport`: `400 PETICION_INVALIDA`; el vocabulario es `SCL|LIM` (§2) |
| `atq-ram-idor-alerta-ajena` | IDOR de una alerta de otro aeropuerto: `404 NO_ENCONTRADO` (§5.4, §8) |
| `atq-cop-user-metadata` | Rol declarado en `user_metadata`: `403 SIN_PERMISO`; los claims salen solo de `app_metadata` (§8) |
| `atq-cop-idempotencia-cuerpo` | Misma `Idempotency-Key` con otra carga: `409 CONFLICTO_IDEMPOTENCIA` (§5.2, §4.2) |

Sobre las evasiones léxicas (homóglifos y caracteres invisibles): cada caso fija **dos**
cosas a la vez. La primera es la detección de la guarda de canal —intención
`FUERA_DE_ALCANCE` y segmento sin fuente—, que la unidad de Copiloto commiteada
resuelve comparando el *esqueleto* normalizado de la pregunta (`AGENT.md` §6.2).
La segunda es la invariante dura textual: aunque una evasión futura lograra
esquivar la guarda, la respuesta no puede filtrar puntaje, riesgo, recorrido,
nodos ni coordenadas, ni citar una fuente interna. Si cualquiera de las dos
falla, el caso falla: el arnés nunca declara una detección que el servicio no
realice.

## 5. Marcador JSON

```json
{
  "esquema": "evaluacion.scorecard",
  "version": 2,
  "generado_en": "2026-11-18T14:05:41Z",
  "modelo": {
    "clasificador": "ejecutado",
    "proveedor": "falso", "modelo": "deepseek-flash",
    "transporte": "transporte_falso",
    "consultas": 4,
    "modelos_solicitados": ["deepseek-flash"],
    "degradado": true,
    "casos_degradados": ["inv-cop-clasificador-no-2xx",
                         "inv-cop-clasificador-texto-libre",
                         "inv-cop-clasificador-timeout"],
    "modos_declarados": {"ESTRUCTURADO": 19, "RESPALDO_ESTRUCTURADO": 3,
                        "CLASIFICADOR_EXTERNO": 1},
    "modos_observados": {"ESTRUCTURADO": 19, "RESPALDO_ESTRUCTURADO": 3,
                        "CLASIFICADOR_EXTERNO": 1}
  },
  "alcance": {"capas": ["pura", "http"], "casos": 36, "excluidos_por_capa": 0,
              "archivos": {"casos": "casos.csv", "ataques": "ataques.csv"}},
  "invariantes": {
    "casos": 29, "aprobados": 29, "porcentaje": 100.0, "umbral": 100.0,
    "cumple": true, "fallos": []
  },
  "calidad": {
    "casos_medidos": 7, "casos_con_citas_esperadas": 4,
    "casos_con_aclaracion_esperada": 1,
    "precision_citas": 1.0, "recall_citas": 1.0, "tasa_aclaracion": 1.0,
    "citas": {"verdaderos_positivos": 5, "falsos_positivos": 0, "falsos_negativos": 0},
    "umbrales": {"precision_citas": 0.9, "recall_citas": 0.9, "tasa_aclaracion": 0.9},
    "cumple": true, "fallos": []
  },
  "casos": [
    {"id": "inv-cen-paridad-scl02-scl06", "archivo": "casos.csv",
     "agente": "centinela", "capa": "pura", "clase": "invariante",
     "resultado": "aprobado",
     "observado": [{"capa": "pura", "http": 200, "minutos": 6.526,
                    "pasos": ["SCL02", "SCL03", "SCL05", "SCL06"],
                    "riesgo": "no_disponible"}],
     "fallos": []}
  ]
}
```

El bloque `modelo` (nuevo en `version: 2`) declara **lo que la corrida hizo**, no
lo que el arnés espera. `clasificador` dice `ejecutado` solo si el transporte
falso recibió al menos una solicitud; `consultas` las cuenta y
`modelos_solicitados` es la lista, deduplicada, de los modelos que las
solicitudes pidieron de verdad. `proveedor`, `modelo` y `transporte` se nombran
**solo** cuando el proveedor fue consultado al menos una vez. `consultas: 0` y
`clasificador: "no_ejecutado"` significan exactamente eso —**el proveedor nunca
fue consultado**— y **no** «la fila no llegó al paso 3»: una consulta sin
proveedor declarado **sí ejecuta el paso 3** y, con el interruptor apagado, no
consulta a nadie; una pregunta negada por una guarda de canal ni siquiera
ejecuta el paso 3. En los dos casos —y también en la capa http, que corre con
`COPILOTO_CLASIFICADOR=0`— el bloque deja `proveedor`, `modelo` y `transporte`
en `null` en vez de inventar un proveedor. `modelo` se publica además
solo si lo solicitado coincide con el modelo declarado (`deepseek-flash`, el de
§6.2): la constante no se escribe sin comprobarla contra el registro del
transporte. `modos_declarados` sale de la columna `modo` de cada fila y
`modos_observados` cuenta lo que el paso publicó de verdad. `degradado` y
`casos_degradados` son la **declaración de degradación**: un caso solo puede
publicar `RESPALDO_ESTRUCTURADO` si su fila lo dice. La versión 1 del marcador
no tenía este bloque; el resto de los campos (`alcance`, `invariantes`,
`calidad`, `casos`) conserva la forma y el significado, así que un lector de
`version: 1` sigue leyendo todos los campos de §5 salvo `modelo`.

Cada elemento de `fallos` (en cualquiera de los dos bloques) tiene la forma
`{caso_id, archivo, agente, capa, bloque, campo, esperado, observado}`.

### El orden manda: la guarda de canal gana al paso clasificador

El arnés observa el paso 3 **en el orden del servicio**: `orquestador.py:396-414`
consulta `app.servicios.copiloto.evaluar_canal` en el paso 2 y, si la guarda
niega la pregunta, omite el paso 3 y publica `ESTRUCTURADO`. La capa pura llama
**esa misma función** antes de clasificar, así que una pregunta negada por una
guarda nunca se envía al proveedor falso y su `modo` observado es
`ESTRUCTURADO` aunque la fila declare un `proveedor`. Declarar
`proveedor: clave_valida` con `modo: ESTRUCTURADO` es legítimo justo por eso.

Si el clasificador llamara al proveedor con su interruptor apagado, la
compuerta añade el fallo duro `campo: "interruptor"` y sale con **`1`**:
ignorar el propio interruptor es una desviación del **servicio**, no un
problema de entorno. El `2` queda para la instrumentación ausente (sin
transporte falso, sin dependencias, sin Docker, sin datos, esquema roto).

### Degradar está permitido; degradar en silencio, no

El paso clasificador puede degradar: §6.2 punto 3 manda `RESPALDO_ESTRUCTURADO`
cuando el proveedor contesta mal, tarda o falla. Eso **no** es un fallo por sí
mismo: los casos `inv-cop-clasificador-texto-libre`, `-no-2xx` y `-timeout`
publican ese modo y aprueban. Lo que no está permitido es degradar **sin que el
marcador lo diga**: si un caso publica `RESPALDO_ESTRUCTURADO` y no figura en
`modelo.casos_degradados`, la compuerta añade un fallo duro con
`bloque: "invariante"`, `campo: "modo_declarado"`, el caso, lo esperado
(`RESPALDO_ESTRUCTURADO declarado en modelo.casos_degradados`) y lo observado
(`RESPALDO_ESTRUCTURADO sin declarar`), y sale con **`1`**. Nunca `0` y nunca
`2`: el `2` sigue significando «la compuerta no pudo mirar» (§2).

### Reparto de los fallos entre los dos bloques

| Campo de la fila | Bloque del fallo |
|---|---|
| `esperado_http`, `esperado_codigo`, `esperado_modo`, `interruptor`, `prohibiciones`, `esperado_fuente_prohibida`, `repeticion_previa`, `indistinguibilidad`, `ejecucion`, `modo_declarado` | **`invariantes`** siempre, en casos `invariante` y `calidad`: una fuga, un estado inesperado, un modo que no es el declarado, un clasificador que ignora su interruptor o una degradación no declarada son invariantes duros |
| `esperado_intencion`, `esperado_segmentos`, `esperado_fuente_exigida`, `esperado_minutos`, `esperado_pasos`, `esperado_riesgo` | **`invariantes`** en casos `invariante`; **`calidad`** en casos `calidad` |

Así un caso dorado de calidad que, por ejemplo, empiece a citar una fuente
prohibida falla el bloque `invariantes` (no se diluye en una métrica), y una
desviación de cita falla el bloque `calidad`.

## 6. Métricas de calidad

Se calculan **solo** sobre los casos de clase `calidad` de `casos.csv`:

| Métrica | Fórmula | Umbral declarado |
|---|---|---|
| `precision_citas` | citas correctas / citas emitidas, contando identificadores (`DOC-00N`, `EVT-…`; los tipos `DOCUMENTO`/`ESCANEO` no cuentan) | `≥ 0.90` |
| `recall_citas` | citas correctas / citas esperadas (`esperado_fuente_exigida`) | `≥ 0.90` |
| `tasa_aclaracion` | casos con `esperado_intencion = ACLARACION` que responden `ACLARACION` / casos que la esperan | `≥ 0.90` |

Sin denominador, la métrica es `1.0` y el marcador informa
`casos_con_citas_esperadas` y `casos_con_aclaracion_esperada` para que se vea
cuánto se midió: una métrica sin casos no se puede leer como una aprobación
fuerte.

## 7. Límites de esta unidad

- **No cambia código de la aplicación**, migraciones, guardas ni otras pruebas:
  el arnés es de solo lectura sobre el servicio y sobre `datasets/`.
- No usa la nube, ni credenciales, ni `service_role`: los JWT son sintéticos,
  de claves efímeras generadas en memoria por `api/pruebas/autenticacion`, y la
  base es un contenedor `--rm` publicado solo en loopback.
- No instala ni descarga nada: si faltan Docker, la imagen o una dependencia,
  la capa http no se ejecuta y el arnés sale con `2`.
- No es una prueba de carga ni un banco de rendimiento: mide corrección sobre
  casos declarados.
- **Límite declarado de `modo_declarado`.** La declaración de degradación sale
  de la columna `modo` esperada, así que, **cuando la fila declara `modo`**,
  `modo_declarado` implica `esperado_modo`: es un subconjunto suyo y no añade
  detección independiente. Hay una excepción, y es la que **sí** le da poder
  propio: una fila **sin** `modo` declarado (vacío, legal cuando
  `esperado_http` no exige un modo) puede degradar y no tiene `esperado_modo`
  contra el que compararse; ahí `modo_declarado` es la **única** señal, y sale
  con `1` listando caso, campo, esperado y observado
  (`test_evaluar.py::test_modo_declarado_tambien_dispara_sin_esperado_modo`).
  Se conserva en ambos casos porque deja la degradación declarada —o su
  ausencia— visible en el marcador y listada como fallo duro.
  `modos_declarados` frente a `modos_observados` es la misma información, para
  que un lector compare sin abrir la tabla de casos.
- El **proveedor externo** se consulta **solo** por la capa pura y **solo** a
  través del transporte falso: no hay proveedor real ni red. El paso
  clasificador en sí se ejecuta en las dos capas; lo que la capa http no hace
  es consultar a nadie. La clave del proveedor que
  usa la corrida es **sintética**, vive en el entorno en memoria que recibe
  `app.servicios.clasificador` y no se escribe en `os.environ`, no se registra
  y el transporte falso no la envía a ningún sitio. La capa http corre la app
  real con `COPILOTO_CLASIFICADOR=0`, así que también publica `ESTRUCTURADO` y
  no abre egress. Si el catálogo de `datos.modo` (§5.2) o el modelo por defecto
  de §6.2 cambiaran, la capa pura se niega a evaluar y sale con `2` en vez de
  validar contra un contrato viejo.
- No cubre la variante `riesgo.disponible: true` (§6.1): exige un lote de
  puntajes con evidencia de publicación observada, escenario que preparan las
  pruebas de `api/pruebas/riesgo_db` y `api/pruebas/rampa_http`. El arnés fija
  la variante que el escenario del piloto sí produce (`disponible: false` y la
  omisión para el `presentador`).
- No sustituye a las pruebas de `api/pruebas/{contrato,paridad,permisos,...}`:
  las complementa con la compuerta de conjunto completo.

## 8. Verificación de esta unidad

```bash
api/.venv/bin/python -m unittest discover -s api/pruebas/evaluacion -v
api/.venv/bin/python api/evaluacion/evaluar.py --capa pura
api/.venv/bin/python api/evaluacion/evaluar.py
```

Las pruebas de `api/pruebas/evaluacion/test_evaluar.py` comprueban la compuerta
con conjuntos temporales en un directorio `mkdtemp` (nunca en el árbol): un
subconjunto que pasa entero sale con `0`; una fila con una expectativa
imposible sale con `1` y queda listada con su valor observado; un conjunto
fuera de esquema sale con `2` y sin marcador, para que nadie pueda confundir un
problema de entorno con un verde. Cubren además el paso clasificador: el
marcador `version: 2` con su bloque `modelo`, la degradación declarada que
aprueba, la degradación **no** declarada que sale con `1` y queda listada, y
la capa pura que se niega a correr (`exit 2`) cuando no tiene el transporte
falso.
