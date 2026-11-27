# `api/datos/PANEL.md` · panel de decisiones de alerta (agregado de solo lectura)

Contrato de `GET /api/v1/panel/decisiones`, la ruta que publica el agregado que
`api/app/servicios/panel.py` calculaba sin consumidor (**T3**, spec **S1** de
`odd/tasks/huecos-pendientes.md`), leído de `public.decision_alerta`
(`api/migraciones/011_decision_alerta.sql`) y agregado con las reglas de
`AGENT.md` §5.6 y §8.

Esta unidad **no** crea tablas, no escribe, no migra, no entrena y no toca el
puntaje de riesgo. Solo convierte en superficie HTTP un módulo puro que ya
existía, y **no** publica `public.consulta`: ninguna consulta de pasajero entra
en este agregado ni puede entrar en su respuesta (§6).

## 1. Qué agrega el panel

`api/app/servicios/panel.py` tiene dos funciones puras. Solo **una** es servible
desde el API:

| Agregado | Fuente | ¿Se publica? |
|---|---|---|
| `resumen_decisiones` (`panel.py:233`) | `public.decision_alerta` × `public.alerta` | **Sí**: `GET /api/v1/panel/decisiones` |
| `vigilancia_modelo` (`panel.py:388`) | pares `(puntaje, umbral, incidencia_final, disponible)` | **No**; ver §7 (`T9`) |

El agregado de decisiones responde cuatro preguntas de operación: cuántas
alertas se cierran, cuántas se rechazan, cuántas quedan colgadas y cuánto tarda
la revisión. No mide acierto de la alerta (la decisión no tiene verdad de
referencia), no atribuye la demora a una persona ni a un turno y no demuestra
causalidad entre la regla y el resultado.

## 2. La ruta

| Campo | Valor |
|---|---|
| Método y ruta | `GET /api/v1/panel/decisiones` |
| `meta.recurso` | `panel.decisiones` |
| `meta.origen` | `postgres` |
| `meta.corte_utc` | `null` (el agregado no se acota a un corte consultable) |
| `meta.version_datos` | `semilla-2026-11-18` (la misma de las demás lecturas) |
| Roles | `operador` (su aeropuerto) y `presentador` (ambos); `pasajero` **403** |
| Límite | cubo compartido de lectura, 240/min por usuario (§8) |
| Validador | `ETag` débil + `304`; `Cache-Control: private, no-cache`; `Vary: Authorization` |
| Errores del catálogo (§4.3) | `401`, `403`, `429`, `503`, `500` — **sin** `404` |

Orden de la petición: identidad, cupo y rol **antes** de cualquier consulta. Un
llamador sin token recibe `401` sin consumir cupo; un `pasajero` y un `operador`
sin `app_metadata.aeropuerto` reciben `403` **sin abrir conexión**; nadie
rechazado recibe `ETag` ni `304`.

`503 DEPENDENCIA_NO_DISPONIBLE` es un fallo de despliegue (sin `DATABASE_URL`,
pool que no abre o error del motor) y su `detalle` solo repite la ruta pedida:
nunca el DSN, el rol ni nombres de tabla.

## 3. Forma exacta de `datos`

Nueve claves, en este orden, con `extra="forbid"` en
`app/contrato/panel.py` (`PanelDecisiones`). Ejemplo real de un `operador` de
`SCL` con tres decisiones registradas:

```json
{
  "total": 3,
  "por_decision": {
    "CONFIRMADA": 1,
    "RECHAZADA": 1,
    "ESCALADA": 1
  },
  "por_regla": {
    "CARGA_SIN_ESCANEO": 2,
    "ENTREGA_NO_CONFIRMADA": 1
  },
  "tasa_confirmacion": 0.5,
  "minutos_promedio": 24.0,
  "minutos_p90": 40.0,
  "pendientes": 1,
  "aeropuerto": "SCL",
  "desde_utc": null
}
```

| Clave | Tipo | Regla |
|---|---|---|
| `total` | entero ≥ 0 | Filas incluidas después de aplicar el alcance por rol. |
| `por_decision` | objeto, **tres** claves | `CONFIRMADA`, `RECHAZADA` y `ESCALADA`, siempre presentes y en ese orden, con cero si no hay casos. |
| `por_regla` | objeto | Claves de `public.alerta.tipo_alerta` (`CARGA_SIN_ESCANEO`, `ENTREGA_NO_CONFIRMADA`), en orden alfabético. Una regla sin casos **no** se inventa; sin decisiones es `{}`. |
| `tasa_confirmacion` | número en `[0, 1]` o `null` | `CONFIRMADA / (CONFIRMADA + RECHAZADA)`. `ESCALADA` queda fuera del denominador porque todavía no es un cierre; sin denominador es `null`, nunca `0` ni `1`. |
| `minutos_promedio` | número ≥ 0 o `null` | Espera media (`decidido_en − fecha_alerta_utc`) de **todas** las filas incluidas, también las escaladas, que sí consumieron tiempo de operador. |
| `minutos_p90` | número ≥ 0 o `null` | Percentil 90 por rango más cercano sobre las esperas ordenadas. |
| `pendientes` | entero ≥ 0 | Alertas que siguen esperando resolución: las `ESCALADA` (la alerta queda en `EN_REVISION`, §5.6). Coincide con `por_decision.ESCALADA`. |
| `aeropuerto` | `SCL`, `LIM` o `null` | Alcance **aplicado**: el aeropuerto del `operador`; `null` para el `presentador`, cuya lectura no está acotada a uno. |
| `desde_utc` | instante UTC con `Z` o `null` | Filtro temporal aplicado. Esta unidad no expone un filtro por fecha, así que hoy es siempre `null`; existe en el agregado y en el contrato para que la clave no cambie de forma el día que se agregue. |

Un `presentador` sobre el mismo escenario ve las cuatro decisiones (tres `SCL` y
una `LIM`) y `aeropuerto: null`:

```json
{
  "total": 4,
  "por_decision": {
    "CONFIRMADA": 2,
    "RECHAZADA": 1,
    "ESCALADA": 1
  },
  "por_regla": {
    "CARGA_SIN_ESCANEO": 2,
    "ENTREGA_NO_CONFIRMADA": 2
  },
  "tasa_confirmacion": 0.6666666666666666,
  "minutos_promedio": 19.25,
  "minutos_p90": 40.0,
  "pendientes": 1,
  "aeropuerto": null,
  "desde_utc": null
}
```

## 4. Alcance por rol (§8)

El alcance **no** se reimplementa en la ruta: la identidad ya verificada aporta
`sub`, `rol` y `aeropuerto`; el repositorio fija solo esos tres datos en
`request.jwt.claims` con `set_config(..., true)` (las mismas funciones de
`app.db.rampa` que usan las rutas de alertas) y las políticas de `011` y de
`003` filtran el resultado:

- `operador`: decisiones de **su** aeropuerto, nunca de otro. La ruta además usa
  su aeropuerto como filtro del agregado y lo publica en `datos.aeropuerto`, así
  que el alcance aplicado es visible en el cuerpo.
- `presentador`: las de ambos aeropuertos, con `datos.aeropuerto: null`.
- `pasajero`: `403 SIN_PERMISO` antes de abrir la conexión.
- `operador` sin aeropuerto en `app_metadata`: `403` antes de abrir conexión (no
  hay consulta que hacer sin alcance territorial).

Una alerta de otro aeropuerto no se distingue de una inexistente: simplemente no
entra en el agregado.

## 5. Lo que **no** publica

El panel agrega; no publica filas. Ni el `datos` ni el sobre llevan
`alerta_id`, `equipaje_id`, `vuelo_id`, `decision_id`, `actor_sub`, el puntaje
ni el umbral de ningún caso, ni el `motivo` libre que escribió el operador.

`por_regla` agrega por `alerta.tipo_alerta`, la única columna de regla que el
esquema restringe a un catálogo cerrado. **Nunca** agrega
`alerta.origen_alerta`: `003_alerta.sql` lo documenta como «la regla que generó
la alerta… no es vocabulario controlado de §2: se conserva tal cual llega del
CSV», así que sus valores podrían ser texto libre. El contrato cierra
`por_regla` a las dos reglas del catálogo; un valor fuera de él rompe la
validación y la ruta responde `500 ERROR_INTERNO` saneado en vez de publicar la
categoría.

`public.consulta` **no** entra en este agregado. El panel no lee la pregunta del
pasajero, ni su identificador, ni nada que permita reconstruirla: no hay ninguna
columna de consulta en las filas que lee (decisiones y alertas), y las claves
publicadas son conteos, una tasa, dos estadísticos de minutos y dos catálogos.

## 6. Estado vacío: tabla vacía o migración ausente

Sin decisiones el panel **no** es un `404`: es un `200` con conteos en cero y
estadísticos `null`. Es el mismo cuerpo el primer día que el día ciento.

```json
{
  "ok": true,
  "datos": {
    "total": 0,
    "por_decision": {
      "CONFIRMADA": 0,
      "RECHAZADA": 0,
      "ESCALADA": 0
    },
    "por_regla": {},
    "tasa_confirmacion": null,
    "minutos_promedio": null,
    "minutos_p90": null,
    "pendientes": 0,
    "aeropuerto": "SCL",
    "desde_utc": null
  },
  "error": null,
  "meta": {
    "traza_id": "b1fdc57b-d973-4dea-85d6-2c5bed0bef6c",
    "api": "v1",
    "recurso": "panel.decisiones",
    "generado_en": "2026-11-27T18:12:33Z",
    "corte_utc": null,
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": []
}
```

Dos caminos llegan al mismo cuerpo:

1. **`011_decision_alerta.sql` instalada y sin filas.** La tabla existe y la
   lectura devuelve cero filas.
2. **`011_decision_alerta.sql` no instalada.** Una instalación anterior a esa
   migración conserva el contrato: el repositorio detecta la ausencia con
   `to_regclass('public.decision_alerta')` y devuelve cero filas en lugar de
   fallar. NO es un fallo de despliegue: el panel puede afirmar «no hay
   decisiones» sin la tabla, y por eso no responde `503` por esta causa.

Lo único que produce `503` es que **no se pueda hablar con el almacén**.

## 7. Esperas imposibles y el reloj del simulador

`minutos_promedio`, `minutos_p90` y la espera de cada fila son
`decidido_en − fecha_alerta_utc`, y `decidido_en` lo fija el disparador de `011`
con `now()`. Una espera **negativa** (decisión anterior a su alerta) es la firma
de una alerta con marca futura, que el simulador puede fabricar.

Ese caso no llega al agregado: la política de `003_alerta.sql` exige
`fecha_alerta_utc <= seguridad.corte_utc()`, y `corte_utc()` nunca devuelve un
instante posterior al reloj de la base («una actividad futura no puede ampliar
el alcance de una política»). Una alerta futura es invisible para cualquier
identidad, así que la fila no entra al `join`, el panel no promedia un tiempo
imposible y responde `200` sin ella.

Como defensa en profundidad, `app.db.panel` traduce cada espera a minutos y
`app.servicios.panel.RegistroDecision` rechaza los negativos con su error
tipado; si alguna vez una política expusiera esa fila (por ejemplo con un corte
fijado hacia atrás), la ruta respondería `500 ERROR_INTERNO` saneado en lugar de
publicar el agregado. Hoy ese camino es inalcanzable por la garantía de §4, y
está probado en dos niveles: la prueba HTTP afirma que la fila futura queda
fuera, y `api/pruebas/panel` afirma que el servicio rechaza una espera negativa.

## 8. Pruebas

```bash
# contrato HTTP de la ruta con Postgres 16 desechable (Docker)
api/.venv/bin/python -m unittest discover -s api/pruebas/panel_http -v

# el agregado puro, sin base ni Docker (26 pruebas)
api/.venv/bin/python -m unittest discover -s api/pruebas/panel -v

# contrato publicado: OpenAPI, snapshot y tipos generados
api/.venv/bin/python -m unittest discover -s api/pruebas/contrato -v

# las rutas publicadas y el cubo compartido de lectura
api/.venv/bin/python -m unittest discover -s api/pruebas/limites -v
```

`api/pruebas/panel_http` cubre: la ruta publicada con Bearer y `429`; `401` sin
token; `403` del `pasajero` y del operador sin aeropuerto **sin base**; `503`
saneado sin almacén; el agregado exacto del `operador` y del `presentador`; el
`ETag`/`304`; la tabla vacía y la migración ausente en `200` con ceros; la
alerta futura fuera del agregado; y que ni un `alerta_id` ni el `motivo` del
operador aparezcan en el cuerpo.

Si Docker o la imagen `postgres:16-alpine` no están, las pruebas de base se
omiten con motivo explícito; no se instala nada y no se finge un verde.

## 9. Fuera de esta unidad

- **`vigilancia_modelo` (`T9`).** Servir «puntaje contra desenlace» necesita el
  desenlace por caso, que solo existe en `interno.verdad_simulacion` (revocada
  para `api_app`, §8) y en el CSV ignorado del cuaderno. Publicarlo exige una
  migración con un lector acotado y su concesión: es materia de esquema
  (riesgo ítem 1) y de una unidad propia, registrada como `T9` en
  `odd/tasks/huecos-pendientes.md`.
- **Filtro por ventana de tiempo.** `app.servicios.panel.resumen_decisiones` ya
  acepta `desde_utc`; esta unidad no lo expone como parámetro, así que
  `datos.desde_utc` es siempre `null` hasta que se decida el formato del filtro.
- **Escritura.** El panel no decide ni registra nada: la decisión humana sigue
  siendo `POST /api/v1/rampa/alertas/{alerta_id}/decision`.
