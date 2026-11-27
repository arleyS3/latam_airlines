# AGENT.md · LATAM Equipaje (SCL–LIM)

Guía normativa del proyecto para agentes de IA y personas: qué existe hoy, qué se propone, cómo se despliega, cuál es el contrato HTTP único y cómo se nombran los commits (en español).

**Regla de oro:** el contrato de la API es **uno solo**. Todas las consultas comparten el mismo sobre de respuesta, los mismos códigos de error y los mismos nombres de campo; el frontend nunca escribe un parser distinto por endpoint. La **fuente de verdad es el OpenAPI** publicado por el servicio; si este documento y el OpenAPI difieren, gana el OpenAPI y este archivo se corrige en el mismo PR.

## Ruta rápida

1. Lee §1 (estado real) y §4 (contrato único). Con eso ya puedes integrarte.
2. Genera los tipos TypeScript desde el OpenAPI y no escribas interfaces a mano (§9).
3. Verifica tu copia con los controles de §12 antes de abrir un PR.

## Detalles

| Tema | Decisión vigente |
|---|---|
| Datos | Simulación académica SCL→LIM (jul–sep 2026), 10 000 equipajes. No es exportación de LATAM. |
| Backend | FastAPI + psycopg 3 sobre Postgres de Supabase, desplegado en Railway. |
| Frontend | React + TypeScript (Figma Make) en Vercel, **polling**, sin WebSockets. |
| Identidad | Supabase Auth emite JWT; el API verifica firma, `aud`, `exp` y claims de rol. |
| Automatización | `pg_cron` ejecuta **la misma función SQL** que el avance manual. |
| API | `/api/v1`, sobre de respuesta único, OpenAPI como fuente de verdad. |
| Estado | **Nada de esto está implementado todavía**: no hay repo Git, ni servicios, ni credenciales. §3–§9 son propuesta. |

---

## 1. Qué existe hoy y qué se propone

### 1.1 Existe (verificado en el repositorio)

| Ruta | Contenido | Evidencia |
|---|---|---|
| `datasets/base/` | `vuelos.csv`, `equipajes.csv`, `eventos_escaneo.csv`, `incidencias.csv` | 200 / 10 000 / 58 545 / 318 registros |
| `datasets/busqueda/` | `nodos.csv`, `conexiones.csv`, `casos_busqueda.csv` | 14 nodos, 32 conexiones activas, 30 casos |
| `datasets/agentes/` | `alertas.csv`, `consultas.csv`, `base_conocimiento.json` | 30 alertas, 200 consultas, 8 documentos (v1.1) |
| `datasets/derivados/` | `ml_features.csv`, `kmeans_features.csv` | 10 000 filas (corte −20 min) / 200 filas (retrospectivo) |
| `datasets/diccionario_datos_LATAM_Equipaje.xlsm` | Diccionario de datos, relaciones y guía de uso | Hojas Resumen, Inventario, Campos, Relaciones, Guía de uso |
| `notebooks/LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` | Compara BFS, DFS, Dijkstra y A*; mide nodos procesados y simula cierre de tramo en LIM | Resultado: **A\*** empata con Dijkstra y procesa menos nodos |
| `notebooks/LATAM_Equipaje_Modelo_Predictivo.ipynb` | SVM, KNN, Árbol y Boosting con partición temporal `entrenamiento → validación → prueba` | Umbral fijado por F2 en validación |
| `notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb` | K-Means++ sobre vuelos, `StandardScaler`, k elegido por silueta | Análisis **retrospectivo**, sin etiquetas |
| `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb` | Centinela de Rampa + Copiloto, 9 escenarios de prueba, panel HTML | A* en vivo, TF-IDF documental, SVM opcional al corte |
| `notebooks/00_generar_datasets` | Generador del escenario (notebook con salidas) | Fija semilla; produce `verdad_simulacion.csv` |

### 1.2 Se propone (no existe)

| Elemento | Propósito |
|---|---|
| `api/` (FastAPI) | Servicio `/api/v1` en Railway: estado, copiloto, rampa, simulación. |
| `web/` (React + TS) | Interfaz Vercel generada con Figma Make, consumo por polling. |
| Esquema Postgres en Supabase | Tablas espejo de los CSV + `interno.verdad_simulacion` aislada. |
| `pg_cron` | Avance periódico de la simulación con la misma función SQL del avance manual. |
| Importador idempotente | Carga repetible de CSV con paridad histórica verificada. |
| Este documento | Contrato y convenciones para agentes. |

### 1.3 Exclusiones explícitas (no leer, no ejecutar, no commitear)

- `notebooks/LATAM_Equipaje_Sistema_Multiagente_con_api_key.ipynb`: contiene credenciales de trabajo. Se usa `…Sistema_Multiagente.ipynb`.
- `.pi/mcp.json` y cualquier `.env`, `secrets`, token o keystore.
- `notebooks/verdad_simulacion.csv` como insumo de API o modelo: solo etiquetas del generador (`interno` en Postgres).
- Los CSV de `datasets/` son **referencia de solo lectura**: se regeneran desde el generador, no se editan a mano.

---

## 2. Dominio y reglas que un agente no puede romper

| Regla | Por qué |
|---|---|
| **Ausencia de escaneo ≠ pérdida.** Solo se afirma “no hay lectura confirmada al corte”. | El dataset registra lecturas observadas, no trayectorias completas. |
| `nodo_objetivo` es **destino de verificación**, no ubicación de la maleta. | Evita afirmar localización no confirmada. |
| Solo eventos con `resultado_lectura = CONFIRMADO` son visibles al pasajero. | El panel operativo puede ver más; el canal de pasajeros no. |
| Toda fecha se almacena y transporta en **UTC ISO-8601 con `Z`**. La conversión local es de presentación. | Ordenar cadenas locales produce errores de secuencia. |
| `verdad_simulacion.csv` nunca se consulta desde el API ni se usa como predictor. | Fuga de información y resultados no defendibles. |
| El punto final de una ruta A* lo confirma una persona. | Responsabilidad operativa. |
| Un puntaje SVM es **interno** y orientativo: no se expone en el canal de pasajeros. | Riesgo de interpretación errónea. |
| Un equipaje por consulta de pasajero. | Evita mezclar titulares y datos de terceros. |

**Vocabulario controlado**

| Campo | Valores |
|---|---|
| `aeropuerto` | `SCL`, `LIM` |
| `tipo_evento` | `CHECKIN`, `CLASIFICACION_ORIGEN`, `CARGA_CONFIRMADA`, `DESCARGA_CONFIRMADA`, `CLASIFICACION_DESTINO`, `INGRESO_FAJA` |
| `tecnologia` | `QR`, `BLE` |
| `resultado_lectura` | `CONFIRMADO` (único en el escenario actual) |
| `tipo_incidencia` | `NO_ENTREGADO_EN_PLAZO` |
| `estado_incidencia` | `EN_INVESTIGACION`, `RESUELTA` |
| `tipo_alerta` | `CARGA_SIN_ESCANEO` (20), `ENTREGA_NO_CONFIRMADA` (10) |
| `prioridad` | `ALTA`, `MEDIA` |
| `estado_alerta` | `PENDIENTE_REVISION` |
| `tipo_consulta` | `CONSULTA_ESTADO`, `SEGUIMIENTO_ALERTA` |
| `canal` | `APP`, `WEB` |
| `rol` | `pasajero`, `operador`, `presentador` |

---

## 3. Arquitectura propuesta

```text
Navegador (Vercel)
  React 19 + TypeScript · Figma Make UI · polling cada 15 s
        │  HTTPS, JSON, JWT Bearer
        ▼
FastAPI (Railway)  ─ /api/v1 · OpenAPI /api/v1/openapi.json
  routers/   equipajes · copiloto · rampa · simulacion · salud
  servicios/ estado · copiloto · centinela(A*) · riesgo(SVM opcional) · simulacion
  db/        pool psycopg3 · repositorios SQL explícitos
        │  psycopg (pooler Supabase, puerto 6543)
        ▼
Supabase Postgres
  public.*  espejo de CSV, vistas de lectura
  interno.* verdad_simulacion, artefactos de modelo
  pg_cron   avance de simulación
        ▲
Supabase Auth ── JWT (JWKS) ──► verificación en FastAPI
```

| Decisión | Elección | Motivo |
|---|---|---|
| Framework API | FastAPI + Pydantic v2 | OpenAPI nativo = contrato único y tipos TS derivados. |
| Driver DB | psycopg 3 (`AsyncConnectionPool`) | SQL explícito y transacciones claras para idempotencia. |
| Pooler | Puerto 6543 (transaction mode) con `prepare_threshold=None` | El pooler en modo transacción no soporta sentencias preparadas con nombre. |
| Hosting API | Railway, un servicio, `uvicorn app.main:app --host 0.0.0.0 --port $PORT` | Puerto dinámico vía `$PORT`; healthcheck `/api/v1/salud`. |
| Hosting web | Vercel (build estático + `VITE_API_BASE_URL`) | SPA TS sin SSR; el API ya resuelve autorización. |
| Tiempo real | Polling con `ETag`/`304` | 30 alertas y 10 000 equipajes no justifican WebSockets. |
| Migraciones | SQL versionado en `api/migraciones/NNN_*.sql` | Revisable en PR; sin ORM que oculte invariantes. |
| Autorización | Guardas en FastAPI **y** RLS en Postgres | Defensa en profundidad; el API nunca usa `service_role` para lecturas. |

**Estructura de repositorio propuesta**

```text
latam_airlines/
├── AGENT.md
├── datasets/                     # existente, solo lectura
├── notebooks/                    # existente, referencia metodológica
├── api/
│   ├── app/main.py               # app, lifespan, CORS, manejador de errores
│   ├── app/routers/{equipajes,copiloto,rampa,simulacion,salud}.py
│   ├── app/servicios/{estado,copiloto,centinela,riesgo,simulacion}.py
│   ├── app/db/{pool,repositorios}.py
│   ├── app/contrato/{sobre,errores,modelos}.py   # sobre único §4
│   ├── migraciones/001_esquema.sql, 002_rls.sql, 003_cron.sql
│   ├── datos/importar.py         # importador idempotente §7.2
│   └── pruebas/{contrato,paridad,permisos}/
└── web/
    ├── src/api/tipos.gen.ts      # generado desde OpenAPI, no editar
    ├── src/api/cliente.ts        # único punto de parseo del sobre
    └── src/hooks/usePolling.ts
```

**Variables de entorno (solo nombres; los valores viven en Railway/Vercel, nunca en el repo)**

| Nombre | Uso |
|---|---|
| `DATABASE_URL` | Cadena de conexión al pooler de Supabase. |
| `SUPABASE_URL` | Base para derivar el JWKS. |
| `SUPABASE_JWT_AUD` | Audiencia esperada (por defecto `authenticated`). |
| `OPENCODE_GO_API_KEY` | Clasificador de intención opcional del Copiloto (§6.2). |
| `ENTORNO` | `local`, `demo`, `produccion` (controla `/docs` y trazas). |
| `VITE_API_BASE_URL` | Solo en Vercel: URL pública de Railway. |

---

## 4. Contrato HTTP único

### 4.1 Sobre de respuesta

Toda respuesta —éxito o error, de cualquier endpoint, incluida la lista de alertas— tiene **exactamente estas cinco claves**, en este orden: `ok`, `datos`, `error`, `meta`, `avisos`. `ok` es el discriminante: si es `true`, `datos` no es `null`; si es `false`, `error` no es `null`.

```json
{
  "ok": true,
  "datos": {
    "equipaje_id": "BAG-000040",
    "vuelo_id": "VUE-0001",
    "corte_utc": "2026-07-01T17:36:00Z",
    "ultimo_escaneo": {
      "evento_id": "EVT-0000226",
      "tipo_evento": "CHECKIN",
      "nodo_id": "SCL01",
      "aeropuerto": "SCL",
      "fecha_hora_utc": "2026-07-01T17:16:00Z",
      "tecnologia": "QR"
    },
    "historial": [
      {
        "evento_id": "EVT-0000226",
        "tipo_evento": "CHECKIN",
        "nodo_id": "SCL01",
        "aeropuerto": "SCL",
        "fecha_hora_utc": "2026-07-01T17:16:00Z",
        "tecnologia": "QR"
      }
    ],
    "incidencia": null
  },
  "error": null,
  "meta": {
    "traza_id": "7c1e5b8a-3f2d-4b0a-9d11-2a1f0c6e8b41",
    "api": "v1",
    "recurso": "equipajes.estado",
    "generado_en": "2026-07-01T17:36:02Z",
    "corte_utc": "2026-07-01T17:36:00Z",
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": [
    {
      "codigo": "SOLO_ESCANEOS_CONFIRMADOS",
      "nivel": "info",
      "mensaje": "Se muestran únicamente lecturas confirmadas hasta el corte."
    }
  ]
}
```

Ejemplo real y reproducible: `BAG-000040` es la primera consulta registrada (`CON-00001`) con corte `2026-07-01T17:36:00Z`; al corte solo existe el `CHECKIN` de las 17:16. Los `.csv` del repositorio son la referencia de esos valores; donde un ejemplo ilustre un registro inexistente se indica en `avisos` con `EJEMPLO_ILUSTRATIVO`.

### 4.2 Reglas del sobre

| Regla | Detalle |
|---|---|
| Listas | `datos` de toda colección es `{ "items": [...], "siguiente_cursor": "..." \| null }`. Nunca un array en la raíz. |
| Paginación | Parámetros idénticos en todos los endpoints: `limite` (1–200, por defecto 50) y `cursor` (opaco). |
| `meta.recurso` | `<dominio>.<accion>`: `equipajes.estado`, `copiloto.consultas`, `rampa.alertas`, `rampa.alerta`, `rampa.decision`, `simulacion.avanzar`, `modelo.metricas`, `vuelos.perfil`, `salud.estado` (healthcheck) y `api.error` (respuesta de error de una ruta que no direcciona ningún recurso). |
| `meta.corte_utc` | Corte efectivo aplicado; `null` cuando el recurso no depende de un corte temporal (listados de alertas, decisión de alerta, avance de simulación, métricas del modelo, perfil de vuelo, `/salud` y respuestas de error). |
| `meta.origen` / `meta.version_datos` | `postgres` o `semilla` cuando la respuesta sale de datos, con la versión de la semilla importada. `servicio` y `no_aplica` en `/salud` y en las respuestas de error: no leen el almacén, así que no hay origen de datos ni versión que informar. |
| `meta.traza_id` | UUID v4 por petición; viaja también en el header `X-Traza-Id` y en logs. |
| `avisos` | Siempre presente, `[]` cuando no hay nada que declarar. `nivel`: `info` o `atencion`. |
| Nombres | `snake_case`, en español, idénticos al nombre del campo en la base y en los CSV. |
| Fechas | ISO-8601 UTC con sufijo `Z`, precisión de segundos. |
| Identificadores | `BAG-\d{6}`, `VUE-\d{4}`, `ALT-\d{5}`, `EVT-\d{7}`, `INC-\d{5}`, `CON-\d{5}`, `DOC-\d{3}`. |
| Mutaciones | `POST` exige header `Idempotency-Key` (UUID). Repetir la clave devuelve el mismo `datos` con `datos.idempotente = true`; `meta` no cambia de forma. |
| Caché | `GET` devuelve `ETag`; `If-None-Match` igual ⇒ `304` sin cuerpo. |

### 4.3 Error único

```json
{
  "ok": false,
  "datos": null,
  "error": {
    "codigo": "NO_ENCONTRADO",
    "mensaje": "No existe el equipaje con el código indicado.",
    "detalle": {
      "campo": "codigo",
      "valor": "BAG-999999"
    },
    "traza_id": "0b7d9c22-5a41-4d33-8f60-77c9de1a2b03"
  },
  "meta": {
    "traza_id": "0b7d9c22-5a41-4d33-8f60-77c9de1a2b03",
    "api": "v1",
    "recurso": "equipajes.estado",
    "generado_en": "2026-11-18T14:02:11Z",
    "corte_utc": null,
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": []
}
```

| `error.codigo` | HTTP | `error.mensaje` (exacto) |
|---|---|---|
| `PETICION_INVALIDA` | 400 | `La petición no cumple el contrato: revisa los campos indicados en detalle.` |
| `NO_AUTENTICADO` | 401 | `Falta el token de acceso o no es válido.` |
| `SIN_PERMISO` | 403 | `Tu rol no permite esta operación sobre este recurso.` |
| `NO_ENCONTRADO` | 404 | `No existe el recurso solicitado.` |
| `CONFLICTO_IDEMPOTENCIA` | 409 | `La clave de idempotencia ya se usó con otra carga.` |
| `LIMITE_EXCEDIDO` | 429 | `Se superó el límite de consultas. Reintenta más tarde.` |
| `DEPENDENCIA_NO_DISPONIBLE` | 503 | `El almacén de datos no responde. Reintenta en unos segundos.` |
| `ERROR_INTERNO` | 500 | `Ocurrió un error no esperado. Informa el identificador de traza.` |

Nunca se devuelven trazas de Python, SQL ni nombres de tablas en `error.detalle`.

### 4.4 OpenAPI como fuente de verdad

- Servicio: `GET /api/v1/openapi.json`. Documentación interactiva en `/api/v1/docs`, pública y sin token en todos los entornos; con `ENTORNO = produccion` se publica en **modo de solo consulta** (`supportedSubmitMethods` vacío, `validatorUrl` nulo y `persistAuthorization` falso: no ejecuta peticiones, no manda el documento a un validador remoto y no guarda credenciales) y `/api/v1/redoc` queda deshabilitada. El contrato publicado y los permisos de las rutas no cambian con el entorno.
- El sobre se define **una vez** en `app/contrato/sobre.py` como `Sobre[T]` genérico y cada ruta declara solo su `datos`.
- Los tipos del frontend se generan; si un PR cambia un campo sin regenerar tipos, la revisión lo rechaza.

```bash
npx openapi-typescript "$VITE_API_BASE_URL/api/v1/openapi.json" -o web/src/api/tipos.gen.ts
```

---

## 5. Rutas publicadas (`/api/v1`)

Resumen. Todas comparten el sobre de §4 y los errores de §4.3; todas exigen `Authorization: Bearer <jwt>` salvo `/salud`, que es el healthcheck.

| Método | Ruta | Rol mínimo | Parámetros | `datos` |
|---|---|---|---|---|
| `GET` | `/salud` | ninguno (healthcheck sin token) | — | `EstadoSalud` (`estado`, `version`) |
| `GET` | `/equipajes/{codigo}/estado` | `pasajero` (propio) · `operador` y `presentador` (cualquiera en alcance) | path `codigo`; query `corte` | `EstadoEquipaje` |
| `POST` | `/copiloto/consultas` | `pasajero` (propio) · `operador` (su aeropuerto); `presentador` 403 | cuerpo de §5.2 + `Idempotency-Key` | `ConsultaCopiloto` |
| `GET` | `/rampa/alertas?airport=LIM` | `operador` (su aeropuerto) · `presentador`; `pasajero` 403 | query `airport`, `estado`, `prioridad`, `limite`, `cursor` | `Lista<AlertaResumen>` |
| `GET` | `/rampa/alertas/{alerta_id}` | `operador` (su aeropuerto, con `riesgo`) · `presentador` (sin `riesgo`); `pasajero` 403 | path `alerta_id` | `AlertaDetalle` |
| `POST` · `GET` | `/rampa/alertas/{alerta_id}/decision` | `operador` (su aeropuerto); en el `POST` también `presentador` y `pasajero` 403 · en el `GET` `presentador` lee y `pasajero` 403 | path `alerta_id`; en el `POST`, cuerpo `{decision, motivo?}` + `Idempotency-Key` | `DecisionEjecutada` (`POST`) · `DecisionRegistrada` (`GET`) |
| `POST` | `/simulacion/avanzar` | `operador` (con aeropuerto) | cuerpo de §5.5 + `Idempotency-Key` | `AvanceSimulacion` |
| `GET` | `/modelo/metricas` | `operador`, `presentador`; `pasajero` 403 | — | `MetricasModelo` |
| `GET` | `/vuelos/{vuelo_id}/perfil` | `operador`, `presentador`; `pasajero` 403 | path `vuelo_id` | `PerfilVuelo` |

### 5.1 `GET /api/v1/equipajes/{codigo}/estado`

| Parámetro | Ubicación | Obligatorio | Regla |
|---|---|---|---|
| `codigo` | path | sí | `^BAG-\d{6}$` |
| `corte` | query | no | ISO-8601 UTC; por defecto `now()`; nunca futuro |

Errores propios: `NO_ENCONTRADO` (código inexistente), `SIN_PERMISO` (pasajero sobre equipaje ajeno — mismo 403, sin revelar existencia), `PETICION_INVALIDA` (formato o corte futuro).

Respuesta: ver §4.1. Reglas: solo `CONFIRMADO`; `ultimo_escaneo` es el máximo `fecha_hora_utc <= corte`; `historial` ordenado ascendente y acotado a 20 eventos; `incidencia` se informa solo si `fecha_reporte_utc <= corte`.

### 5.2 `POST /api/v1/copiloto/consultas`

```json
{
  "pregunta": "¿Dónde está mi maleta BAG-000040?",
  "equipaje_id": "BAG-000040",
  "corte_utc": "2026-07-01T17:36:00Z",
  "canal": "APP"
}
```

Respuesta con **respuesta mixta** (estado + procedimiento en un solo sobre):

```json
{
  "ok": true,
  "datos": {
    "consulta_id": "CON-00001",
    "intencion": "MIXTA",
    "corte_utc": "2026-07-01T17:36:00Z",
    "requiere_humano": false,
    "segmentos": [
      {
        "tipo": "ESTADO",
        "titulo": "Equipaje recibido",
        "mensaje": "Última lectura confirmada: check-in en Recepción, Santiago, 01/07/2026 17:16 UTC.",
        "fuente": {
          "tipo": "ESCANEO",
          "id": "EVT-0000226",
          "referencia": "Check-in · Recepción",
          "url": null
        }
      },
      {
        "tipo": "PROCEDIMIENTO",
        "titulo": "¿Qué significa un escaneo faltante?",
        "mensaje": "Falta una lectura confirmada en un punto en el que se esperaba un registro. Revisa cuál fue el último escaneo disponible y a qué hora ocurrió.",
        "fuente": {
          "tipo": "DOCUMENTO",
          "id": "DOC-002",
          "referencia": "Base demostrativa v1.1 · escaneo",
          "url": null
        }
      }
    ],
    "modo": "ESTRUCTURADO"
  },
  "error": null,
  "meta": {
    "traza_id": "3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58",
    "api": "v1",
    "recurso": "copiloto.consultas",
    "generado_en": "2026-07-01T17:36:03Z",
    "corte_utc": "2026-07-01T17:36:00Z",
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": [
    {
      "codigo": "RESPUESTA_MIXTA",
      "nivel": "info",
      "mensaje": "La respuesta combina estado confirmado y procedimiento documental."
    }
  ]
}
```

| Campo | Valores |
|---|---|
| `intencion` | `ESTADO`, `PROCEDIMIENTO`, `MIXTA`, `ACLARACION`, `FUERA_DE_ALCANCE` |
| `segmentos[].tipo` | `ESTADO`, `PROCEDIMIENTO`, `ACLARACION`, `ATENCION_HUMANA` |
| `segmentos[].fuente.tipo` | `ESCANEO`, `DOCUMENTO` |
| `modo` | `ESTRUCTURADO`, `RESPALDO_ESTRUCTURADO`, `CLASIFICADOR_EXTERNO` |

`requiere_humano = true` cuando la intención es `ATENCION_HUMANA` o el tema excede el catálogo. Errores propios: `PETICION_INVALIDA` (pregunta vacía, >450 caracteres, más de un código `BAG-`, corte futuro).

### 5.3 `GET /api/v1/rampa/alertas?airport=LIM`

| Parámetro | Ubicación | Obligatorio | Regla |
|---|---|---|---|
| `airport` | query | no | `SCL` \| `LIM`; ausente = alcance del rol |
| `estado` | query | no | `PENDIENTE_REVISION` (inicial), `EN_REVISION` (escalada), `CONFIRMADA` o `RECHAZADA` |
| `prioridad` | query | no | `ALTA` \| `MEDIA` |
| `limite`, `cursor` | query | no | §4.2 |

```json
{
  "ok": true,
  "datos": {
    "items": [
      {
        "alerta_id": "ALT-00011",
        "aeropuerto": "LIM",
        "tipo_alerta": "ENTREGA_NO_CONFIRMADA",
        "prioridad": "ALTA",
        "estado_alerta": "PENDIENTE_REVISION",
        "fecha_alerta_utc": "2026-09-10T04:00:00Z",
        "equipaje_id": "BAG-007547",
        "vuelo_id": "VUE-0152",
        "ultimo_nodo_confirmado": "LIM03",
        "nodo_objetivo": "LIM06"
      }
    ],
    "siguiente_cursor": null
  },
  "error": null,
  "meta": {
    "traza_id": "c4a0b6e2-1d58-4c3b-9a77-4e2f8b1d0c93",
    "api": "v1",
    "recurso": "rampa.alertas",
    "generado_en": "2026-11-18T14:05:40Z",
    "corte_utc": null,
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": []
}
```

Orden estable: `prioridad` (ALTA primero), `fecha_alerta_utc` descendente, `alerta_id` ascendente. Errores propios: `SIN_PERMISO` (aeropuerto fuera del alcance del operador), `PETICION_INVALIDA` (valor de `airport` no permitido).

### 5.4 `GET /api/v1/rampa/alertas/{alerta_id}`

```json
{
  "ok": true,
  "datos": {
    "alerta_id": "ALT-00011",
    "aeropuerto": "LIM",
    "tipo_alerta": "ENTREGA_NO_CONFIRMADA",
    "prioridad": "ALTA",
    "estado_alerta": "PENDIENTE_REVISION",
    "fecha_alerta_utc": "2026-09-10T04:00:00Z",
    "equipaje_id": "BAG-007547",
    "vuelo_id": "VUE-0152",
    "ultimo_nodo_confirmado": "LIM03",
    "nodo_objetivo": "LIM06",
    "ruta": {
      "algoritmo": "A*",
      "minutos": 4.286,
      "pasos": [
        { "nodo_id": "LIM03", "nombre_zona": "Clasificación llegada" },
        { "nodo_id": "LIM04", "nombre_zona": "Inspección secundaria" },
        { "nodo_id": "LIM06", "nombre_zona": "Faja de entrega" }
      ]
    },
    "riesgo": {
      "disponible": false,
      "motivo": "La predicción no estaba disponible al corte de la alerta."
    },
    "confirmacion_requerida": true
  },
  "error": null,
  "meta": {
    "traza_id": "8e12f7b0-6c94-4a2d-b3f1-59d0c7a41e66",
    "api": "v1",
    "recurso": "rampa.alerta",
    "generado_en": "2026-11-18T14:05:41Z",
    "corte_utc": "2026-09-10T04:00:00Z",
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": [
    {
      "codigo": "DESTINO_DE_VERIFICACION",
      "nivel": "atencion",
      "mensaje": "El último paso es un destino de verificación; la confirmación corresponde al personal de rampa."
    }
  ]
}
```

Cuando existe puntaje válido, `riesgo` cambia de variante sin cambiar el sobre:

```json
{
  "disponible": true,
  "puntaje": -0.4127,
  "umbral": -0.2381,
  "supera_umbral": false,
  "modelo": "SVM-RBF-C0.1",
  "corte_utc": "2026-09-02T10:30:00Z"
}
```

`estado_alerta` publica el estado almacenado, que tras una decisión (§5.6) es `EN_REVISION`, `CONFIRMADA` o `RECHAZADA`, y `confirmacion_requerida` vale `false` cuando la alerta ya tiene una decisión registrada: la confirmación dejó de estar pendiente. El campo existe siempre con el mismo nombre y el detalle no agrega claves por la decisión; solo cambia el valor.

Errores propios: `NO_ENCONTRADO` (`ALT-` inexistente **o de otro aeropuerto**: la ruta no distingue ambos casos, para no revelar existencia), `SIN_PERMISO` (rol sin acceso al detalle u `operador` sin aeropuerto), `PETICION_INVALIDA` (`alerta_id` fuera de `ALT-\d{5}`).

### 5.5 `POST /api/v1/simulacion/avanzar`

Avance manual; **idéntica función SQL** que la ejecución de `pg_cron` (§7.4).

```json
{
  "pasos": 1,
  "hasta_utc": null
}
```

Cabeceras: `Idempotency-Key: 0d1f6a3c-...` (UUID v4 obligatorio).

```json
{
  "ok": true,
  "datos": {
    "simulacion_id": "SIM-PILOTO-2026",
    "paso": 12,
    "reloj_utc": "2026-07-02T00:40:00Z",
    "estado": "EN_CURSO",
    "idempotente": false,
    "eventos_generados": 47,
    "alertas_generadas": 0,
    "proximo_paso_utc": "2026-07-02T00:45:00Z"
  },
  "error": null,
  "meta": {
    "traza_id": "a7c3e9d1-2b64-4f08-8e15-93c2f0b6d47a",
    "api": "v1",
    "recurso": "simulacion.avanzar",
    "generado_en": "2026-11-18T14:10:00Z",
    "corte_utc": null,
    "origen": "postgres",
    "version_datos": "semilla-2026-11-18"
  },
  "avisos": [
    {
      "codigo": "EJEMPLO_ILUSTRATIVO",
      "nivel": "info",
      "mensaje": "Cifras del escenario de demostración; no provienen de una ejecución productiva del simulador."
    }
  ]
}
```

| Regla | Detalle |
|---|---|
| Cuerpo | `pasos` entero entre 1 y 100000 (1 por defecto) y `hasta_utc` ISO-8601 **con zona**, normalizado a UTC; no admite claves extra. |
| Tope `hasta_utc` | Solo recorta el avance: no es un salto y nunca retrocede el reloj. Igual al reloj ⇒ no avanza; anterior ⇒ `PETICION_INVALIDA` (400). |
| `Idempotency-Key` | UUID v4 canónico; ausente o de otra versión ⇒ `PETICION_INVALIDA` (400). |
| Repetición de `Idempotency-Key` | Devuelve el mismo `datos` con `idempotente: true`; no vuelve a escribir. |
| Clave con cuerpo distinto | `CONFLICTO_IDEMPOTENCIA` (409). |
| Estado terminal | `estado: "TERMINAL"`, `paso` sin cambios, `proximo_paso_utc: null`; nuevas llamadas son no-ops idempotentes que igual registran su clave. |
| Concurrencia | `pg_advisory_xact_lock` por simulación: una sola transacción avanza el reloj. |

### 5.6 `POST` · `GET /api/v1/rampa/alertas/{alerta_id}/decision`

Decisión humana de la alerta (`011_decision_alerta.sql`): el `POST` la registra y el `GET` lee su auditoría. Ambos publican `meta.recurso = rampa.decision` y `meta.corte_utc: null`: el instante que informa el registro es `datos.decidido_en`, fijado por el servidor.

| Aspecto | Regla |
|---|---|
| Cuerpo del `POST` | `{"decision": "CONFIRMADA" \| "RECHAZADA" \| "ESCALADA", "motivo": "…" \| null}`; `motivo` es opcional, se recorta, no puede quedar vacío y admite hasta 500 caracteres; una clave extra es `PETICION_INVALIDA` (400). |
| Identidad | La aporta la ruta autenticada (rol, aeropuerto y `sub`), nunca el cuerpo: `presentador`, `pasajero` y un `operador` sin aeropuerto reciben `SIN_PERMISO` (403). |
| `Idempotency-Key` | UUID v4 obligatorio (§4.2). Repetir la clave **con el mismo cuerpo** devuelve el mismo registro con `idempotente: true` y no vuelve a escribir. |
| Clave con otra carga | `CONFLICTO_IDEMPOTENCIA` (409) con `detalle` `{"campo": "Idempotency-Key", "motivo": "cuerpo_distinto"}`. |
| Segunda decisión | La misma `CONFLICTO_IDEMPOTENCIA` (409) con `detalle` `{"campo": "decision", "motivo": "ya_decidida"}`, aunque cambie la clave: el historial no se sobrescribe. |
| Estado de la alerta | `CONFIRMADA → CONFIRMADA`, `RECHAZADA → RECHAZADA` y `ESCALADA → EN_REVISION`. La fila de auditoría manda sobre el estado: una alerta ya decidida no admite otra decisión. |
| Auditoría | `public.decision_alerta` es **solo anexado** (sin `UPDATE` ni `DELETE`, `unique (alerta_id)`) y guarda lo que el operador vio al decidir: minutos y pasos de la ruta A*, si se mostró `riesgo` y su puntaje, el motivo y `decidido_en` del servidor. |
| Invisible es inexistente | Una alerta de otro aeropuerto y una inexistente responden el mismo `NO_ENCONTRADO` (404), sin sonda privilegiada de existencia. |
| `GET` | Una alerta sin decisión, ajena o inexistente responde el mismo `404`; el cuerpo no incluye el `sub` del actor ni los datos internos de idempotencia, y la lectura publica `ETag`/`304`. |
| `POST` | No publica validador de caché; agrega `datos.idempotente` y `X-Traza-Id`. |

### 5.7 `GET /api/v1/modelo/metricas`

Auditoría del **último lote publicado** del modelo predictivo (`012_metricas_modelo.sql`), no una vista recalculada: el servicio no entrena ni infiere.

| Aspecto | Regla |
|---|---|
| Rol | `operador` y `presentador`; `pasajero` recibe `SIN_PERMISO` (403). |
| Parámetros | Ninguno: no hay filtros ni paginación. |
| `datos` | `MetricasModelo`: `modelo` (`SVM-RBF-C0.1`), `version_modelo`, `umbral`, `particion` (`prueba`), filas de entrenamiento, validación y prueba, `f2_validacion`, `ap_validacion`, `puntajes_publicados`, `evidencias_registradas`, `calculado_en` y `puntajes_legibles`. |
| Sin publicación | Sin ningún lote publicado responde `NO_ENCONTRADO` (404); un fallo del almacén es `DEPENDENCIA_NO_DISPONIBLE` (503), nunca un 404. |
| Sin datos por fila | No publica maletas, puntajes individuales, umbrales por equipaje ni marcas internas: solo agregados del lote. `puntajes_legibles` informa si hoy existe algún puntaje legible por el detalle de alerta, sin publicar ninguno. |
| `meta` | `corte_utc: null` (el instante del lote viaja en `datos.calculado_en`), `origen: postgres` y `ETag`/`304`. |

### 5.8 `GET /api/v1/vuelos/{vuelo_id}/perfil`

Perfil **retrospectivo** del vuelo materializado por el lote K-Means en `interno.perfil_vuelo` (`013_perfil_vuelo.sql`), servido de solo lectura. Describe una operación ya terminada: **no es un puntaje de riesgo**, no predice nada y no alimenta la variante `riesgo` del detalle de alerta (§6.1).

| Aspecto | Regla |
|---|---|
| Rol | `operador` y `presentador`; `pasajero` recibe `SIN_PERMISO` (403). |
| Parámetros | `vuelo_id` en el path, `^VUE-\d{4}$`; sin filtros ni paginación. |
| `datos` | `PerfilVuelo`: `vuelo_id`, `perfil` (grupo `1…k`), `etiqueta` (≤ 160), `silueta` (en `[-1, 1]`), `version_modelo` (protocolo del lote), `lote` y `calculado_en`. |
| Invisible es inexistente | Un vuelo inexistente y un vuelo sin perfil cargado responden el mismo `NO_ENCONTRADO` (404), sin revelar existencia. |
| Aviso | `avisos` incluye `PERFIL_RETROSPECTIVO` (`info`): el perfil describe un vuelo ya operado. |
| `meta` | `corte_utc: null`, `origen: postgres` y `ETag`/`304`. |

---

## 6. Agentes

### 6.1 Centinela de Rampa

A\* sobre el grafo dirigido de `nodos.csv` + `conexiones.csv` (solo `disponible = true`), tal como en el cuaderno de búsqueda.

| Aspecto | Regla |
|---|---|
| Costo | `tiempo_min` de cada tramo; suma acumulada como `g(n)`. |
| Heurística | `h(n) = minutos_por_metro_min * distancia_euclidiana(n, objetivo)`, con `minutos_por_metro_min` = mínimo de `tiempo_min / distancia_m` entre arcos activos con distancia > 0. Consistente por desigualdad triangular. |
| Desempate | Contador monótono de inserción + `nodo_id`; misma ruta en cada ejecución. |
| Alcance | Origen y destino deben compartir aeropuerto; si no, `ruta: null` y aviso `SIN_RUTA_INTERNA`. |
| Validación de aristas | Ambos extremos del mismo aeropuerto y `tiempo_min > 0`; si un CSV lo viola, el arranque falla con error explícito. |
| Salida | `{algoritmo, minutos, pasos[]}` redondeado a 3 decimales. |
| Comparación | Dijkstra se conserva como referencia de optimalidad en pruebas, no se expone en el API. |

Valores de paridad verificados (reproducibles con los CSV del repositorio):

| Origen → destino | Minutos | Pasos |
|---|---|---|
| `SCL02` → `SCL06` | 6.526 | 4 (SCL02, SCL03, SCL05, SCL06) |
| `LIM03` → `LIM06` | 4.286 | 3 (LIM03, LIM04, LIM06) |
| `LIM01` → `LIM06` | 8.62 | 5 |
| `SCL02` → `LIM06` | — | `null`: cruce de aeropuerto |

**SVM opcional (aplicable, no obligatorio).** `riesgo` es una variante discriminada:

- `disponible: true` solo si existe puntaje persistido para el par exacto `(equipaje_id, vuelo_id)` de la alerta, con procedencia held-out (`modelo = SVM-RBF-C0.1`, `particion = 'prueba'`, `procedencia = 'LOTE_OFFLINE'`), `corte_utc <= fecha_alerta_utc` **y** evidencia de publicación **observada**.
- La evidencia de publicación es una fila de `public.publicacion_puntaje_riesgo` que copia el `txid_insercion` del puntaje, se insertó desde **otra** transacción de nivel superior (prueba de que el `COMMIT` del puntaje ocurrió antes de observarlo) y cumple `observado_en <= fecha_alerta_utc`.
- `disponible_desde` (instante del `INSERT` del puntaje) es solo una **cota inferior** de publicación: registrar el puntaje no es evidencia y por sí solo nunca habilita la variante disponible.
- `disponible: false` con `motivo` en cualquier otro caso (maleta o vuelo sin puntaje, corte fuera de la partición de prueba, o alerta sin evidencia observada al corte).
- Consecuencia deliberada: las alertas históricas del piloto son anteriores a cualquier publicación, así que **siguen** en `disponible: false` hasta que un lote offline publique antes del corte de la alerta correspondiente. La regla no se relaja para hacer aparecer puntajes.
- Se reproduce el modelo elegido en validación (SVM RBF, `C=0.1`, `class_weight="balanced"`) y el umbral fijado por F2 en validación; el puntaje es un margen, no una probabilidad.
- `supera_umbral` informa, no decide: la revisión la ordena el operador.

**K-Means queda separado.** Es análisis retrospectivo por vuelo, no un insumo de esta ruta. El lote lo materializa en `interno.perfil_vuelo` (`013_perfil_vuelo.sql`: una fila por `vuelo_id`, solo anexado) y se sirve de solo lectura en `GET /api/v1/vuelos/{vuelo_id}/perfil` (§5.8), con el mismo sobre y un endpoint propio; nunca se calcula en el detalle de alerta ni alimenta su `riesgo`.

### 6.2 Copiloto de Equipaje

**Corte y escaneos.** Toda respuesta de estado se calcula con `corte = min(corte_solicitado, now())` sobre eventos `CONFIRMADO` con `fecha_hora_utc <= corte`. Sin lecturas al corte ⇒ título “Actualización pendiente” y mensaje que **no** afirma pérdida. Con lectura, el segmento `ESTADO` se entiende a la primera y no publica códigos internos: nombra la zona por su `nombre_zona` —nunca el `nodo_id`—, dice el `tipo_evento` en español (“check-in”, “clasificación en origen”, “carga en el avión”, “descarga”, “clasificación en destino”, “entrega en faja”) y no incluye el código del equipaje, que la propia consulta ya identifica; los instantes van en UTC con formato legible.

**Recuperación documental (TF-IDF sobre el JSON).**

| Parámetro | Valor |
|---|---|
| Vectorizador | Reimplementación propia con la biblioteca estándar en `api/app/servicios/documentos.py` (`ngramas_char_wb`): n-gramas de carácter `char_wb` de 3 a 5 sobre el texto normalizado sin acentos ni signos, con `tf-idf` propio y normalización L2. No hay `sklearn` en el camino: el build de la imagen falla si `scikit-learn` entra en las dependencias (`api/Dockerfile`), así que nombrar una clase de `scikit-learn` en esta fila describiría una dependencia que el despliegue rechaza. |
| Corpus | `pregunta` + `preguntas_alternativas` + alias curados por documento de `base_conocimiento.json` |
| Umbral | similitud ≥ 0.24 **y** margen ≥ 0.06 sobre el segundo documento; si no, no hay cita |
| Salida | `DOC-00N` con `referencia` y `url` cuando el JSON la declara (`fuente_url`) |
| Extensión | Se aceptan documentos nuevos y el campo opcional `preguntas_alternativas` sin cambiar código |
| Validación de importación | IDs únicos y presencia de `DOC-001`…`DOC-005`; documentos extra son válidos (v1.1 trae 8) |

**Clasificador de intención opcional (OpenCode Go).** Se activa solo si `OPENCODE_GO_API_KEY` existe y el cliente lo pide.

1. Se envía únicamente `pregunta` normalizada y el catálogo de intenciones (`DOC-00N`, `ESTADO`, `FUERA`); los códigos `BAG-`/`ALT-`/`VUE-`/`CON-` y los datos de contacto se enmascaran antes de salir.
2. La salida del proveedor solo **elige una clave del catálogo**; nunca redacta el cuerpo.
3. Respuesta inválida, timeout (>15 s) o error ⇒ `modo: "RESPALDO_ESTRUCTURADO"` y se usa TF-IDF.
4. Sin clave configurada ⇒ `modo: "ESTRUCTURADO"`. El sistema nunca falla por falta del proveedor.

**Respuesta mixta.** Un solo sobre con varios `segmentos`: `ESTADO` (dato confirmado con cita de escaneo) + `PROCEDIMIENTO` (documento citado) + `ATENCION_HUMANA` cuando corresponde. El frontend pinta segmentos en orden, no “tipos de respuesta” distintos.

**Guardas de canal.**

| Guarda | Comportamiento |
|---|---|
| Términos internos (`puntaje`, `riesgo`, `predicción`, `rampa`, `ruta operativa`) | `FUERA_DE_ALCANCE` con mensaje de canal de pasajeros, sin cita |
| Temas ajenos (mascotas, asientos, reembolsos, reserva, clima, pasaporte) | `FUERA_DE_ALCANCE` |
| Más de un código `BAG-` en la pregunta | `ACLARACION`: un equipaje por consulta |
| Pregunta vacía o > 450 caracteres | `PETICION_INVALIDA` |
| Deriva a persona | segmento `ATENCION_HUMANA` + `requiere_humano: true` |

---

## 7. Datos en Postgres: esquema, import idempotente y paridad

### 7.1 Esquema

| Esquema | Tabla | Clave / unicidad | Origen |
|---|---|---|---|
| `public` | `vuelo` | `vuelo_id` | `vuelos.csv` |
| `public` | `equipaje` | `equipaje_id`; `pasajero_id` (uuid, nullable para el piloto) | `equipajes.csv` |
| `public` | `evento_escaneo` | `evento_id`; índice `(equipaje_id, fecha_hora_utc)` | `eventos_escaneo.csv` |
| `public` | `incidencia` | `incidencia_id`; `equipaje_id` | `incidencias.csv` |
| `public` | `nodo` | `nodo_id` | `nodos.csv` |
| `public` | `conexion` | `conexion_id`; único `(nodo_origen, nodo_destino)` | `conexiones.csv` |
| `public` | `caso_busqueda` | `caso_id` | `casos_busqueda.csv` |
| `public` | `alerta` | `alerta_id`; único `caso_id`; FK compuesta a los campos copiados de `caso_busqueda` | `alertas.csv` (opt-in del importador) |
| `public` | `consulta` | `consulta_id` (`CON-\d{5}`); FK compuesta `(alerta_id, equipaje_id)` | `consultas.csv` |
| `public` | `consulta_idempotencia` | PK `(principal_id, recurso, clave_idempotencia)`; único `consulta_id`; `huella_sha256`, `respuesta jsonb` | consultas en línea |
| `public` | `consulta_numero_seq` | **secuencia** reservada `90001`–`99999` (`CON-90001…`, no colisiona con las 200 históricas) | consultas en línea |
| `public` | `documento_conocimiento` | `documento_id`; `preguntas_alternativas text[]` | `base_conocimiento.json` vía `api/datos/cargar_documentos.py` (`017_documento_conocimiento.sql`, paso 17 del plan de `api/datos/aplicar_esquema.sh`) |
| `public` | `puntaje_riesgo` | PK `(equipaje_id, vuelo_id)`; `puntaje`, `umbral`, `modelo`, `version_modelo`, `procedencia`, `particion`, `corte_utc`, `disponible_desde`, `txid_insercion` | SVM (lote offline) |
| `public` | `publicacion_puntaje_riesgo` | PK `(equipaje_id, vuelo_id)`; `txid_insercion_puntaje`, `observado_en`; append-only | evidencia de publicación observada |
| `public` | `decision_alerta` | `decision_id`; único `alerta_id`; solo anexado | `011_decision_alerta.sql` (decisión humana) |
| `public` | `metricas_modelo` | `metrica_id`; único `(modelo, version_modelo, particion, umbral)`; solo anexado | `012_metricas_modelo.sql` (auditoría del lote) |
| `public` | `simulacion` | `simulacion_id`; `paso`, `reloj_utc`, `estado`, `inicio_utc`, `fin_utc` | simulador |
| `public` | `simulacion_ejecucion` | único `(simulacion_id, origen, alcance, clave_idempotencia)`; `huella_carga`, `carga`, `respuesta jsonb` | manual + cron |
| `public` | `lote_importacion` | único `hash_sha256`; `archivo`, `filas`, `ejecutado_en` | importador |
| `interno` | `verdad_simulacion` | `equipaje_id` | `verdad_simulacion.csv` — **sin acceso del API** |
| `interno` | `perfil_vuelo` | `vuelo_id` (FK a `public.vuelo`); solo anexado | K-Means (lote, `013_perfil_vuelo.sql`) |

**El catálogo del Copiloto ya tiene esquema.** `api/migraciones/017_documento_conocimiento.sql` crea `public.base_conocimiento` (una fila con los metadatos del lote: `nombre`, `version`, `tipo` y `descripcion`) y `public.documento_conocimiento`; activa **RLS en las dos y no define ninguna política**, así que ningún rol de aplicación las lee ni las escribe directamente, y publica un único lector `SECURITY DEFINER`, `public.documentos_conocimiento()`, con `execute` concedido a `api_app` (§8). El cargador idempotente es `api/datos/cargar_documentos.py --directorio datasets`; tabla, función y cargador se documentan en `api/datos/DOCUMENTOS.md`. Con `DATABASE_URL` el servicio lee el catálogo por esa función; el JSON sigue siendo la fuente versionada del lote.

Reglas de integridad heredadas del diccionario: cada equipaje pertenece a un vuelo existente; el `vuelo_id` del evento coincide con el del equipaje; el aeropuerto del `nodo_id` coincide con el del evento; ambos extremos de una conexión están en el mismo aeropuerto con `tiempo_min > 0`. Se implementan como `CHECK`/FK donde es posible y como validación de importación donde no.

### 7.2 Importación idempotente

1. Por archivo, una transacción; orden de carga que respeta FKs (`vuelo → equipaje → nodo → conexion → evento_escaneo → incidencia → caso_busqueda`, siete archivos de `datasets/base/` y `datasets/busqueda/`). `alerta` es **opt-in**: con `--incluir-alertas` se añade `datasets/agentes/alertas.csv` como octavo archivo, **después** de `caso_busqueda`, porque su FK compuesta exige el caso ya cargado; sin la bandera, la corrida y su salida quedan igual.
2. Cada fila usa su clave natural con `ON CONFLICT (<pk>) DO NOTHING`; nunca `TRUNCATE` ni borrado.
3. Se calcula `hash_sha256` del archivo canónico (UTF-8 sin BOM, LF, sin líneas vacías y con las filas de datos ordenadas). Si el hash ya está en `lote_importacion`: se informa `filas_nuevas: 0` y se termina sin escribir.
4. `--seco` imprime el plan y no escribe; `--verificar` solo lee (`READ ONLY`) y compara los controles de §7.3, y con `--incluir-alertas` valida además las 30 alertas sobre `public.alerta` con su reparto 20 `SCL` / 10 `LIM`.
5. Un fallo de validación revierte la transacción completa del archivo y deja `lote_importacion` intacto.

```bash
python api/datos/importar.py --directorio datasets --seco
python api/datos/importar.py --directorio datasets --verificar
python api/datos/importar.py --directorio datasets --incluir-alertas
```

### 7.3 Paridad histórica

Tras cada importación, `--verificar` compara contra los CSV e históricos del proyecto:

| Control | Referencia |
|---|---|
| Vuelos | 200 (`SCL → LIM`) |
| Equipajes | 10 000 |
| Eventos confirmados | 58 545 |
| Incidencias | 318 (110 `EN_INVESTIGACION`, 208 `RESUELTA`) |
| Nodos / conexiones activas | 14 / 32 |
| Casos de búsqueda | 30 |
| Alertas | 30 (20 `SCL`, 10 `LIM`) |
| Consultas | 200 (100 `CONSULTA_ESTADO`, 100 `SEGUIMIENTO_ALERTA`) |
| Documentos | ≥ 5, con `DOC-001`…`DOC-005` (semilla actual: 8, v1.1) |
| A* `SCL02 → SCL06` | 6.526 min, 4 pasos |
| A* `LIM03 → LIM06` | 4.286 min, 3 pasos |
| A* `SCL02 → LIM06` | sin ruta |
| `BAG-000040` al corte `2026-07-01T17:36:00Z` | 1 evento visible: `EVT-0000226` (`CHECKIN`, `SCL01`, `17:16`) |

Se conserva además una copia de la respuesta esperada por ruta en `api/pruebas/paridad/fixtures.json`, capturada del CSV, para detectar cambios de contrato o de datos.

### 7.4 Avance de simulación: una sola función, dos disparadores

```sql
-- Firma real de `api/migraciones/004_simulacion.sql` (el cuerpo no se reproduce).
create function public.avanzar_simulacion(
  p_pasos integer default 1,
  p_clave_idempotencia text default null,
  p_origen text default 'MANUAL',
  p_alcance text default null,
  p_hasta_utc timestamptz default null
) returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, interno
as $$
declare
  v_alcance text;  -- `sub` del operador (MANUAL) o el espacio `cron`
begin
  -- 1. Forma: `p_pasos` entre 1 y 100000; `MANUAL` exige `p_alcance` = `sub`
  --    en forma UUID; `CRON` no admite alcance de principal.
  -- 2. Identidad: `MANUAL` exige el contexto de operador que la ruta ya
  --    verificó (rol, aeropuerto y `sub` = alcance); `CRON` exige
  --    `public.sesion_confiable()`. Un rechazo no deja estado ni cerrojo.
  -- 3. Cerrojo por simulación: una sola transacción avanza el reloj.
  perform pg_advisory_xact_lock(
    hashtext('latam.simulacion'), hashtext('SIM-PILOTO-2026'));
  -- 4. Idempotencia por (simulación, origen, alcance, clave) y el resto del
  --    avance (reloj, conteos de visibilidad, TERMINAL) que implementa 004.
end;
$$;

-- `008_cron.sql` no agenda al aplicarse: `public.activar_cron_simulacion()`
-- agenda con `*/5 * * * *` exactamente esta llamada, sin lógica propia.
select public.avanzar_simulacion(
  1,
  'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'),
  'CRON');
```

Invariantes: el manual (`POST /simulacion/avanzar`) y el cron llaman a la **misma** función; una transacción por avance; `pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext(<simulación>))` serializa; la clave de idempotencia evita duplicados incluso si Railway reintenta; el estado `TERMINAL` congela la simulación; `interno.verdad_simulacion` no se escribe desde aquí.

**Firma e identidad.**

- Los tres primeros argumentos conservan su orden, así que la llamada posicional del cron (`1, clave, 'CRON'`) sigue valiendo; `p_alcance` y `p_hasta_utc` son opcionales.
- `p_origen` lo elige quien llama y por sí solo no autoriza nada: `MANUAL` exige además el contexto de operador ya verificado por la ruta (`app_metadata.rol = operador`, aeropuerto `SCL`/`LIM`, `sub` presente e igual a `p_alcance`); `CRON` exige `public.sesion_confiable()`, que compara `session_user` (dueño de las migraciones, superusuario o miembro de `service_role`) y **nunca** `current_user` ni los claims.
- Un rechazo de identidad es `42501` y la ruta lo publica como `SIN_PERMISO` (403); ocurre antes del cerrojo y de toda lectura o escritura del reloj.
- `search_path = pg_catalog, public, interno` con objetos calificados: un `search_path` hostil del llamador no redirige la consulta.
- La clave se busca por `(simulación, origen, alcance, clave)`: el alcance lo fija la ruta (`sub` del token) y el cron usa su espacio `cron`, así que dos principales —o un principal y el cron— con la misma clave son registros distintos. La huella es SHA-256 del texto canónico de `{pasos, hasta_utc}`.

**Semántica del reloj.**

- La función **no inserta filas**: el histórico ya está cargado y solo mueve `public.simulacion`; lo que el panel gana es lo que la RLS deja ver con `fecha <= corte`.
- `paso` cuenta intervalos de 5 minutos efectivamente recorridos; el objetivo es `min(reloj + p_pasos * 5 min, fin_utc, p_hasta_utc)`. El último intervalo parcial cuenta y el reloj queda en el tope.
- `hasta_utc` es un **tope**, no un salto: igual al reloj ⇒ no avanza (no es error); anterior al reloj ⇒ `LAT02`, que la ruta publica como `PETICION_INVALIDA` (400).
- `eventos_generados` y `alertas_generadas` son **conteos de visibilidad**, no filas generadas: escaneos `CONFIRMADO` y alertas con marca en `(reloj_anterior, reloj_nuevo]`.
- `TERMINAL` se alcanza exactamente cuando el reloj llega a `fin_utc` (lo impone un `CHECK` de `simulacion`): `paso` y `reloj_utc` se congelan, `proximo_paso_utc` es `null` y las llamadas posteriores son no-ops idempotentes que **igual registran su clave**, de modo que el conflicto de una carga distinta sigue siendo detectable.
- La inicialización es explícita y posterior a la semilla: `public.inicializar_simulacion()` arranca en el límite de 5 minutos UTC estrictamente anterior a la primera lectura o alerta, fija `fin_utc` en el mayor instante del escenario y falla con `LAT05` si falta la semilla (nunca inventa una línea de tiempo) o `LAT04` si ya estaba inicializada.

**Agenda (`pg_cron`).**

- `008_cron.sql` solo instala `public.activar_cron_simulacion()` y `public.cron_identidad_confiable(text)`; al aplicarse **no agenda nada**. La activación es idempotente por nombre, exige identidad de sesión confiable y una simulación ya inicializada (`LAT03`), y verifica que quede **un solo** trabajo con su agenda, base e identidad (`LAT07`).
- Identidad del trabajo: `pg_cron` ejecuta con el rol que agendó (`cron.job.username`), que debe ser el de migraciones o `service_role`; nunca `api_app`, `authenticator`, `anon` ni `authenticated`.
- Clave en UTC: el despliegue fija `cron.timezone = 'UTC'` y la clave `cron:YYYYMMDDHH24MI` se calcula con `now() at time zone 'utc'`, así que dos corridas del mismo minuto son un no-op idempotente.

**Generador vivo (`010_generador.sql`).** `public.avanzar_simulacion_generador(...)` es la única ruta de generación: delega el reloj en `public.avanzar_simulacion` (cerrojo, idempotencia, `TERMINAL`) y materializa operaciones nuevas en una ventana anclada al reloj real desde el despliegue, sin backfill de la semilla congelada. Antes de crear un caso y su alerta comprueba dos cupos sobre las alertas **generadas** abiertas: como mucho 3 `ALTA` y 6 `ALTA+MEDIA`; las alertas de la semilla no consumen cupo. Las filas generadas se marcan `origen_generacion = GENERADOR` y usan identificadores reservados que llevan la franja temporal (`VUE-9…`, `BAG-9…`, `EVT-9…`, `INC-9…`, `CAS-9…`, `ALT-9…`), sin cruzarse con los rangos de la semilla. Una llamada materializa como mucho 24 h (288 franjas de 5 minutos): si la ventana viva quedó más atrás, avanza el reloj hasta el límite real y registra el tramo en `public.generador_ventana_omitida` (`motivo = 'ATRASO_MAYOR_A_24H'`), sin iterar sin cota ni descartar el hueco en silencio. El manual y el cron llaman a esta misma función, y `api/datos/GENERADOR.md` es su contrato operativo.

---

## 8. Seguridad y permisos

| Aspecto | Regla |
|---|---|
| Emisor | Supabase Auth (email magic link en demo). |
| Verificación | JWKS `https://<proyecto>.supabase.co/auth/v1/.well-known/jwks.json`, firma, `aud` = `SUPABASE_JWT_AUD`, `exp` con 30 s de tolerancia, `sub` presente. Caché de JWKS 10 min. |
| Claims de autorización | `app_metadata.rol` y `app_metadata.aeropuerto`. **Nunca** `user_metadata` (editable por el usuario). |
| Alcance | `pasajero`: solo equipajes con `pasajero_id = sub`. `operador`: alertas y simulación de su `aeropuerto`. `presentador`: lectura de alertas y estado sin datos personales, sin mutaciones. |
| RLS | Activada en todas las tablas de `public`. El API conecta con el rol `api_app` (sin `service_role`) y fija `set_config('request.jwt.claims', …, true)` por transacción; las políticas leen `auth.uid()` y el claim de rol. |
| `service_role` | Solo el importador y las migraciones; jamás en el proceso web. |
| Secretos | Solo en Railway/Vercel. Prohibido `.env` versionado, claves en notebooks, capturas o este archivo. |
| PII | El piloto usa IDs simulados; no se cargan nombres, pasaportes, correos ni teléfonos. `presentador` no recibe `incidencia` detallada. |
| Límites | Por principal autenticado (el `sub` ya verificado) y ventana deslizante de 60 s: 60 req/min en `copiloto` y un cubo compartido de 240 req/min para todas las rutas de lectura. Al agotarse: `LIMITE_EXCEDIDO` (429) con el sobre de §4.1 y `Retry-After` entero; solo los permisos concedidos consumen cupo. El estado vive **por proceso** (una instancia en `app.state`): con varios workers o réplicas el límite efectivo se multiplica, así que no es un límite distribuido. |
| CORS | Lista de orígenes permitidos en `LATAM_ORIGENES_PERMITIDOS` (separados por coma): solo orígenes `https` reciben permiso y cualquier otro valor —incluido `*`— se descarta; la lista vacía deja el servicio **sin CORS**. Cabeceras permitidas: `Authorization`, `Idempotency-Key`, `If-None-Match` y `Content-Type`; expuestas: `ETag` y `X-Traza-Id`. |
| Tope de cuerpo | `LATAM_CUERPO_MAXIMO_BYTES` (64 KiB por defecto): un cuerpo mayor se rechaza antes de ejecutar la ruta con `PETICION_INVALIDA` (400) y `detalle {campo: cuerpo, motivo: demasiado_grande}`. |
| `statement_timeout` | Cada conexión del pool nace con `statement_timeout` de 5 s (parámetro libpq `options`): una consulta que lo exceda se cancela en el motor y la ruta responde con el error del catálogo en vez de quedar colgada. |
| Interruptor del clasificador | `COPILOTO_CLASIFICADOR` (solo `1`, `true`, `si`/`sí`, `on` o `yes`) enciende el clasificador opcional del Copiloto (§6.2); está apagado por defecto y se lee del entorno **en cada consulta**, así el *kill switch* surte efecto sin redesplegar. Con el interruptor apagado o configuración incompleta el modo es `ESTRUCTURADO` y no se construye ningún cliente. |
| Logs | `traza_id`, ruta, rol, código de error. Nunca el JWT completo ni la pregunta cruda del pasajero. |

Matriz de permisos:

| Recurso | `pasajero` | `operador` | `presentador` |
|---|---|---|---|
| `estado` de equipaje propio | ✅ | ✅ (su aeropuerto) | ✅ (sin incidencia) |
| `estado` de equipaje ajeno | ❌ 403 | ✅ | ✅ sin PII |
| `copiloto` | ✅ | ✅ | ❌ 403 |
| `rampa/alertas` | ❌ | ✅ (su aeropuerto) | ✅ |
| `rampa/alertas/{alerta_id}` (con `riesgo`) | ❌ | ✅ | ✅ sin `riesgo` |
| `simulacion/avanzar` | ❌ | ✅ | ❌ |

---

## 9. Frontend Vercel · React + TypeScript (Figma Make)

**Contrato de polling.** Sin WebSockets ni SSE.

| Aspecto | Regla |
|---|---|
| Intervalo | 15 s en `/rampa/alertas*` y estado; 10 s mientras hay `aria-busy` o foco en el panel. |
| Jitter | ±20 % aleatorio para evitar sincronización de clientes. |
| Backoff | 1 s, 2 s, 4 s, 8 s, 15 s máximo ante `5xx`/red; se reinicia al primer éxito. |
| Pausa | `document.visibilityState !== "visible"` detiene el ciclo; al volver, refresco inmediato. |
| Caché | `If-None-Match` con el último `ETag`; `304` no re-renderiza. |
| Cancelación | `AbortController` por ciclo y al desmontar. |
| Datos | Se reemplaza el estado completo con `datos`; nunca se fusionan parches. |

**Tipos (generados y reexportados; no se editan a mano).**

```ts
export interface Meta {
  traza_id: string;
  api: "v1";
  recurso:
    | "equipajes.estado"
    | "copiloto.consultas"
    | "rampa.alertas"
    | "rampa.alerta"
    | "rampa.decision"
    | "simulacion.avanzar"
    | "modelo.metricas"
    | "vuelos.perfil"
    | "salud.estado"
    | "api.error";
  generado_en: string;
  corte_utc: string | null;
  origen: "postgres" | "semilla" | "servicio";
  version_datos: string;
}

export interface Aviso { codigo: string; nivel: "info" | "atencion"; mensaje: string }

export type CodigoError =
  | "PETICION_INVALIDA" | "NO_AUTENTICADO" | "SIN_PERMISO" | "NO_ENCONTRADO"
  | "CONFLICTO_IDEMPOTENCIA" | "LIMITE_EXCEDIDO" | "DEPENDENCIA_NO_DISPONIBLE" | "ERROR_INTERNO";

export interface ErrorApi { codigo: CodigoError; mensaje: string; detalle: Record<string, unknown>; traza_id: string }

export type SobreRespuesta<T> =
  | { ok: true; datos: T; error: null; meta: Meta; avisos: Aviso[] }
  | { ok: false; datos: null; error: ErrorApi; meta: Meta; avisos: Aviso[] };

export interface Lista<T> { items: T[]; siguiente_cursor: string | null }

export interface Escaneo {
  evento_id: string;
  tipo_evento: "CHECKIN" | "CLASIFICACION_ORIGEN" | "CARGA_CONFIRMADA" | "DESCARGA_CONFIRMADA" | "CLASIFICACION_DESTINO" | "INGRESO_FAJA";
  nodo_id: string;
  aeropuerto: "SCL" | "LIM";
  fecha_hora_utc: string;
  tecnologia: "QR" | "BLE";
}

export interface EstadoEquipaje {
  equipaje_id: string;
  vuelo_id: string;
  corte_utc: string;
  ultimo_escaneo: Escaneo | null;
  historial: Escaneo[];
  incidencia: { incidencia_id: string; tipo_incidencia: string; estado_incidencia: string; fecha_reporte_utc: string } | null;
}

export interface Segmento {
  tipo: "ESTADO" | "PROCEDIMIENTO" | "ACLARACION" | "ATENCION_HUMANA";
  titulo: string;
  mensaje: string;
  fuente: { tipo: "ESCANEO" | "DOCUMENTO"; id: string; referencia: string; url: string | null } | null;
}

export interface ConsultaCopiloto {
  consulta_id: string;
  intencion: "ESTADO" | "PROCEDIMIENTO" | "MIXTA" | "ACLARACION" | "FUERA_DE_ALCANCE";
  corte_utc: string;
  requiere_humano: boolean;
  segmentos: Segmento[];
  modo: "ESTRUCTURADO" | "RESPALDO_ESTRUCTURADO" | "CLASIFICADOR_EXTERNO";
}

export interface AlertaResumen {
  alerta_id: string;
  aeropuerto: "SCL" | "LIM";
  tipo_alerta: "CARGA_SIN_ESCANEO" | "ENTREGA_NO_CONFIRMADA";
  prioridad: "ALTA" | "MEDIA";
  estado_alerta: "PENDIENTE_REVISION";
  fecha_alerta_utc: string;
  equipaje_id: string;
  vuelo_id: string;
  ultimo_nodo_confirmado: string;
  nodo_objetivo: string;
}

export type Riesgo =
  | { disponible: true; puntaje: number; umbral: number; supera_umbral: boolean; modelo: string; corte_utc: string }
  | { disponible: false; motivo: string };

export interface AlertaDetalle extends AlertaResumen {
  ruta: { algoritmo: "A*"; minutos: number; pasos: { nodo_id: string; nombre_zona: string }[] } | null;
  riesgo: Riesgo;
  confirmacion_requerida: true;
}

export interface AvanceSimulacion {
  simulacion_id: string;
  paso: number;
  reloj_utc: string;
  estado: "EN_CURSO" | "TERMINAL";
  idempotente: boolean;
  eventos_generados: number;
  alertas_generadas: number;
  proximo_paso_utc: string | null;
}

export interface PerfilVuelo {
  vuelo_id: string;
  perfil: number;
  etiqueta: string;
  silueta: number;
  version_modelo: string;
  lote: string;
  calculado_en: string;
}
```

`ConsultaCopiloto.modo` publica el catálogo del clasificador (§6.2): `ESTRUCTURADO` con el proveedor apagado o sin configuración válida, `CLASIFICADOR_EXTERNO` cuando el proveedor contestó una clave del catálogo cerrado y `RESPALDO_ESTRUCTURADO` en cualquier fallo del proveedor (timeout, error o respuesta fuera de catálogo) con fallback TF-IDF local.

**Cliente único.** Un solo punto de parseo para las nueve rutas publicadas:

```ts
import type { SobreRespuesta, ErrorApi } from "./tipos.gen";

const BASE = import.meta.env.VITE_API_BASE_URL;

export class ErrorApiRespuesta extends Error {
  constructor(readonly sobre: ErrorApi, readonly http: number) { super(sobre.mensaje); }
}

type Resultado<T> =
  | { tipo: "datos"; sobre: SobreRespuesta<T>; etag: string | null }
  | { tipo: "sin_cambios"; etag: string | null };

export async function pedir<T>(
  ruta: string,
  opciones: {
    token: string;
    metodo?: "GET" | "POST";
    cuerpo?: unknown;
    etag?: string;
    idempotencyKey?: string;
    senal?: AbortSignal;
  },
): Promise<Resultado<T>> {
  const respuesta = await fetch(`${BASE}${ruta}`, {
    method: opciones.metodo ?? "GET",
    signal: opciones.senal,
    headers: {
      Authorization: `Bearer ${opciones.token}`,
      Accept: "application/json",
      ...(opciones.cuerpo !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(opciones.etag ? { "If-None-Match": opciones.etag } : {}),
      ...(opciones.idempotencyKey ? { "Idempotency-Key": opciones.idempotencyKey } : {}),
    },
    body: opciones.cuerpo !== undefined ? JSON.stringify(opciones.cuerpo) : undefined,
  });

  if (respuesta.status === 304) {
    return { tipo: "sin_cambios", etag: opciones.etag ?? null };
  }

  const sobre = (await respuesta.json()) as SobreRespuesta<T>;
  if (!sobre.ok) throw new ErrorApiRespuesta(sobre.error, respuesta.status);
  return { tipo: "datos", sobre, etag: respuesta.headers.get("ETag") };
}
```

**Hook de polling con las reglas de arriba:**

```ts
import { useEffect, useRef, useState } from "react";
import { pedir, ErrorApiRespuesta } from "../api/cliente";
import type { SobreRespuesta } from "../api/tipos.gen";

export function usePolling<T>(ruta: string, token: string, intervaloMs = 15_000) {
  const [sobre, setSobre] = useState<SobreRespuesta<T> | null>(null);
  const [error, setError] = useState<ErrorApiRespuesta | null>(null);
  const [cargando, setCargando] = useState(true);
  const etag = useRef<string | null>(null);
  const fallos = useRef(0);

  useEffect(() => {
    let cancelado = false;
    let temporizador: number | undefined;
    const control = new AbortController();

    const ciclo = async () => {
      if (document.visibilityState !== "visible" || cancelado) return;
      setCargando(true);
      try {
        const r = await pedir<T>(ruta, { token, etag: etag.current ?? undefined, senal: control.signal });
        if (r.tipo === "sin_cambios") return;
        etag.current = r.etag;
        setSobre(r.sobre);
        setError(null);
        fallos.current = 0;
      } catch (e) {
        if (!cancelado) { setError(e as ErrorApiRespuesta); fallos.current += 1; }
      } finally {
        if (!cancelado) {
          setCargando(false);
          const base = Math.min(intervaloMs, 1000 * 2 ** Math.max(0, fallos.current - 1));
          const conJitter = base * (0.8 + Math.random() * 0.4);
          temporizador = window.setTimeout(ciclo, conJitter);
        }
      }
    };

    const alVolver = () => { if (document.visibilityState === "visible") ciclo(); };
    document.addEventListener("visibilitychange", alVolver);
    ciclo();
    return () => {
      cancelado = true;
      control.abort();
      window.clearTimeout(temporizador);
      document.removeEventListener("visibilitychange", alVolver);
    };
  }, [ruta, token, intervaloMs]);

  return { sobre, error, cargando };
}
```

**Estados de UI (idénticos en ambos paneles):** `cargando` (esqueleto), `datos` (render), `datos + avisos[]` (banda informativa), `error` (mensaje de `error.mensaje` + `error.traza_id` copiable), `sin datos` (mensaje explícito, nunca vacío silencioso).

**Marca.** Índigo `#1B0088`, coral `#ED1650`, profundo `#0F004F`, gris `#4D4D4D`, grilla `#DCD7EF`, fondo suave `#F5F3FB` (los mismos tokens usados en los cuadernos). Tipografía sans del sistema; contraste AA; foco visible.

---

## 10. Convención de commits (títulos en español)

**Formato**

```text
<tipo>(<alcance>): <descripción en español, imperativo, minúscula, sin punto final>

<cuerpo opcional: qué y por qué, no cómo>

<footer opcional: Refs: #12 · BREAKING CHANGE: ...>
```

Reglas: ≤ 72 caracteres en la primera línea; una idea por commit; el tipo nunca se traduce (`feat`, `fix`, …) y la descripción siempre va en español; `!` antes de `:` marca ruptura de contrato y se acompaña de `BREAKING CHANGE:` en español.

**Tipos**

| Tipo | Cuándo | Ejemplo de título |
|---|---|---|
| `feat` | Nueva capacidad o campo visible en el contrato | `feat(api): agrega estado de equipaje por código` |
| `fix` | Corrige un comportamiento incorrecto | `fix(copiloto): evita respuestas sin escaneo confirmado al corte` |
| `refactor` | Reorganiza sin cambiar el contrato ni el comportamiento | `refactor(rampa): unifica la respuesta de alertas con el sobre común` |
| `docs` | Solo documentación (incluye este archivo) | `docs(agent): documenta el contrato de la API v1` |
| `test` | Agrega o corrige pruebas | `test(paridad): compara los conteos importados con los csv semilla` |
| `perf` | Mejora rendimiento medible | `perf(rampa): reutiliza el grafo a* entre alertas del mismo aeropuerto` |
| `style` | Formato sin cambio lógico | `style(web): ordena los tipos generados de la api` |
| `build` | Dependencias, empaquetado, imagen | `build(api): fija psycopg a la versión del servicio` |
| `ci` | Pipelines y despliegue | `ci(railway): agrega verificación de salud al desplegar` |
| `chore` | Mantenimiento sin efecto en producto | `chore(datasets): actualiza la fecha de inventario del diccionario` |
| `revert` | Revierte un commit previo citándolo | `revert: revierte "feat(api): agrega estado de equipaje por código"` |

**Alcances permitidos:** `api`, `web`, `db`, `cron`, `copiloto`, `rampa`, `centinela`, `simulacion`, `datos`, `agent`, `ci`.

**Cómo convertir un mensaje cualquiera**

| Mensaje informal | Commit convencional |
|---|---|
| “arreglé lo del estado que mostraba escaneos posteriores” | `fix(api): limita el estado al corte solicitado` |
| “metí el endpoint de alertas por aeropuerto” | `feat(rampa): agrega listado de alertas por aeropuerto` |
| “moví el parseo del sobre a un solo archivo” | `refactor(web): centraliza el parseo del sobre de respuesta` |
| “cambié todos los nombres de campos a snake_case” | `refactor(api)!: renombra campos de la respuesta a snake_case` + `BREAKING CHANGE: los clientes deben regenerar los tipos.` |

**Nunca en un commit:** credenciales, `DATABASE_URL`, `OPENCODE_GO_API_KEY`, notebooks con clave, capturas con datos personales.

---

## 11. Flujo de trabajo

| Paso | Regla |
|---|---|
| Rama | `feat/<slug>`, `fix/<slug>`, `docs/<slug>`; una unidad revisable por rama. |
| Antes del PR | OpenAPI válido, tipos TS regenerados, paridad en verde, `AGENT.md` actualizado si cambió el contrato. |
| Orden de revisión | 1) contrato (§4), 2) permisos (§8), 3) SQL de simulación e importación (§7), 4) UI (§9). |
| Fuera de alcance en PRs de este piloto | Infraestructura real, credenciales, datos personales, cambios en `datasets/`. |
| Divergencias | Si el código contradice este documento, gana el código **solo** tras actualizar OpenAPI y este archivo en el mismo PR. |

---

## 12. Verificación y pruebas

**Excepción de TDD (documentación).** Este archivo es un cambio pasivo de documentación: no hay runner ni comportamiento ejecutable que probar en rojo. La verificación es estructural y de consistencia: JSON de ejemplo parseable, sobre con las cinco claves en todos los ejemplos, rutas con prefijo `/api/v1`, ausencia de secretos y de valores contradictorios con los CSV.

Controles que debe cumplir cualquier cambio futuro:

| Control | Comando o criterio |
|---|---|
| JSON de ejemplo válido | Los bloques ```` ```json ```` parsean con `json.loads`. |
| Sobre uniforme | Todo bloque con `ok` contiene exactamente `ok`, `datos`, `error`, `meta`, `avisos`. |
| Un error por sobre | `ok: false` ⇒ `datos: null` y `error.codigo` del catálogo §4.3. |
| Rutas | Las nueve rutas publicadas aparecen con prefijo `/api/v1` y una sola forma de `datos` por recurso. |
| Paridad | `python api/datos/importar.py --verificar` reproduce la tabla de §7.3. |
| A* | Fixtures de §6.1 exactos (6.526 / 4.286 / 8.62 / sin ruta). |
| Contrato | Prueba que compara `/api/v1/openapi.json` con un snapshot; regenera `tipos.gen.ts`. |
| Permisos | Prueba por rol × ruta con JWT de prueba (401/403 esperados). |
| Idempotencia | Dos `POST` con la misma `Idempotency-Key` ⇒ mismo `datos`, `idempotente: true`, sin filas nuevas. |
| Cron = manual | Dos llamadas a `avanzar_simulacion` con distinto `p_origen` producen el mismo efecto; terminal es no-op. |
| Secretos | `git grep -nE "api[_-]?key|secret|password|DATABASE_URL=" -- ':!AGENT.md'` sin hallazgos reales. |

**Verificación rápida de este documento** (sin dependencias externas):

```bash
python3 - <<'PY'
import json, re, pathlib
texto = pathlib.Path("AGENT.md").read_text(encoding="utf-8")
bloques = re.findall(r"```json\n(.*?)```", texto, re.S)
sobres = [json.loads(b) for b in bloques]
sobres = [s for s in sobres if isinstance(s, dict) and "ok" in s]
assert len(bloques) == 9, len(bloques)
assert len(sobres) == 6, len(sobres)
for sobre in sobres:
    assert set(sobre) == {"ok", "datos", "error", "meta", "avisos"}, set(sobre)
    assert set(sobre["meta"]) == {"traza_id", "api", "recurso", "generado_en", "corte_utc", "origen", "version_datos"}
    if sobre["ok"]:
        assert sobre["datos"] is not None and sobre["error"] is None
    else:
        assert sobre["datos"] is None and sobre["error"]["codigo"] in {
            "PETICION_INVALIDA", "NO_AUTENTICADO", "SIN_PERMISO", "NO_ENCONTRADO",
            "CONFLICTO_IDEMPOTENCIA", "LIMITE_EXCEDIDO", "DEPENDENCIA_NO_DISPONIBLE", "ERROR_INTERNO"}
rutas = ["/salud", "/equipajes/{codigo}/estado", "/copiloto/consultas",
         "/rampa/alertas?airport=LIM", "/rampa/alertas/{alerta_id}",
         "/rampa/alertas/{alerta_id}/decision", "/simulacion/avanzar",
         "/modelo/metricas", "/vuelos/{vuelo_id}/perfil"]
for ruta in rutas:
    assert f"/api/v1{ruta}" in texto, ruta
assert texto.count("/api/v1/") >= len(rutas)
print(f"ok · {len(bloques)} bloques json · {len(sobres)} sobres válidos · {len(rutas)} rutas")
PY
```

---

## 13. Riesgos y no-objetivos

| Riesgo | Mitigación |
|---|---|
| El diccionario declara 5 documentos y la semilla v1.1 tiene 8 | La importación valida presencia de `DOC-001`…`DOC-005`, no igualdad; el diccionario se actualiza en un PR de datos. |
| El diccionario menciona Hill Climbing en casos de búsqueda; el cuaderno implementa BFS/DFS/Dijkstra/A* | La búsqueda del API es A*; Hill Climbing queda como referencia histórica, no como contrato. |
| Polling agresivo con muchos operadores | Límites de §8, `ETag`/`304`, pausa por visibilidad y jitter. |
| `pg_cron` y manual compitiendo | `pg_advisory_xact_lock` + clave de idempotencia + estado terminal. |
| Fuga de `verdad_simulacion` | Esquema `interno`, sin permisos para `api_app`, prueba de contrato que prohíbe su lectura. |
| Proveedor externo de intención caído | Fallback TF-IDF dentro del mismo sobre (`RESPALDO_ESTRUCTURADO`). |
| Riesgo de sobre-interpretación operativa | Avisos fijos: destino de verificación, sin pérdida confirmada, SVM orientativo. |
| Notebook y `.pi/mcp.json` con credenciales | Excluidos de ejecución, import y commit; `.gitignore` los cubre al inicializar el repo. |

**No-objetivos:** operación real de LATAM, sustituir canales oficiales, autenticación de pasajeros reales con PII, tiempo real por WebSockets, exponer K-Means en línea, cambios de infraestructura, credenciales o despliegues en este cambio. Este es un piloto académico con datos simulados: no se atribuyen tasas ni métricas a la aerolínea.

---

## 14. Checklist de aceptación

- [ ] Las nueve rutas publicadas responden con exactamente `ok`, `datos`, `error`, `meta`, `avisos`.
- [ ] Los listados usan `datos.items` + `siguiente_cursor`; ningún array en la raíz.
- [ ] Los errores usan solo el catálogo de §4.3 y no filtran trazas ni SQL.
- [ ] `/api/v1/openapi.json` describe el mismo sobre y los tipos TS se regeneran desde él.
- [ ] A* reproduce 6.526 / 4.286 / 8.62 / sin ruta con desempate determinista.
- [ ] `riesgo` es opcional y respeta la regla de disponibilidad al corte.
- [ ] El Copiloto solo muestra escaneos `CONFIRMADO` al corte y responde de forma mixta en un único sobre.
- [ ] El canal de pasajeros bloquea puntajes, rutas y temas ajenos.
- [ ] Manual y `pg_cron` invocan la misma función y repetir clave no duplica datos.
- [ ] La importación es idempotente y `--verificar` reproduce §7.3.
- [ ] RLS activa y matriz de permisos probada por rol.
- [ ] El frontend usa un solo cliente, un solo parser y polling con `304`/backoff.
- [ ] Los commits siguen §10 con títulos en español.
- [ ] Ningún secreto, notebook con clave ni `verdad_simulacion.csv` en el API.

---

## 15. Glosario

| Término | Significado |
|---|---|
| **Corte** | Instante UTC hasta el cual se consideran datos; nunca futuro. |
| **Escaneo confirmado** | Fila de `eventos_escaneo.csv` con `resultado_lectura = CONFIRMADO`. |
| **Sobre** | Envoltura única de respuesta (§4.1). |
| **Respuesta mixta** | Un solo sobre con segmentos de estado y de procedimiento. |
| **Centinela** | Agente operativo que filtra alertas, calcula la ruta A* e informa riesgo opcional. |
| **Copiloto** | Agente de pasajeros: último escaneo al corte + procedimientos citados. |
| **Presentador** | Rol de solo lectura para demostraciones, sin datos personales ni mutaciones. |
| **Paridad histórica** | Igualdad entre datos importados y los CSV/valores de referencia del proyecto. |
| **Estado terminal** | Simulación detenida: avanzar no cambia nada y es idempotente. |
