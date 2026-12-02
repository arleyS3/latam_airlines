# web · frontend de prueba (React + TypeScript)

Aplicación **de prueba** del piloto LATAM Equipaje: consume las rutas de `/api/v1` con **polling** (sin WebSockets ni SSE) y muestra el
sobre único de §4 con sus cinco estados de UI (`cargando`, `datos`,
`datos + avisos[]`, `error` con `traza_id` copiable y `sin datos` explícito).
La especificación vinculante es `AGENT.md` §9; la fuente de verdad de los datos
es el OpenAPI del servicio (§4.4).

## Requisitos

- Node.js 20+ (probado con Node 24) y npm.
- La API del repositorio escuchando en local (paso 1).

## 1. Arrancar la API

Desde la raíz del repositorio:

```bash
cd api
python3 -m venv .venv
.venv/bin/pip install -e .
```

Configura las variables de `env.example` (raíz del repositorio) en el entorno
del proceso o en un archivo local no versionado. Para el healthcheck y las rutas
que no leen el almacén basta con `ENTORNO=local`; las rutas de datos necesitan
`DATABASE_URL` y `SUPABASE_URL`. Después:

```bash
cd api
.venv/bin/uvicorn app.main:app --port 8000
```

Comprobaciones rápidas:

- `http://localhost:8000/api/v1/salud` responde el sobre con
  `datos.estado = "ok"` (no exige token).
- `http://localhost:8000/api/v1/docs` muestra la documentación interactiva
  (modo de solo consulta con `ENTORNO=produccion`).
- `http://localhost:8000/api/v1/openapi.json` publica el contrato usado para
  generar los tipos.

## 2. Configurar el frontend

El frontend lee `VITE_API_BASE_URL` (sin barra final) y admite **dos modos**.
Copia la plantilla versionada `web/env.example` a un `.env` local en `web/` (el
`.env` está ignorado por git):

```bash
cd web
cp env.example .env   # .env está ignorado por git
```

| `VITE_API_BASE_URL` | Cómo viaja la petición | Cuándo usarlo |
|---|---|---|
| vacía o sin definir | relativa: `/api/v1/…` en el origen de la página, reenviada por el proxy de Vite a `http://localhost:8000` | desarrollo con `npm run dev` (valor de `web/env.example`) |
| URL absoluta, p. ej. `https://api.ejemplo.test` | directa a ese origen, sin proxy | producción y corridas de integración directas; exige un origen `https` autorizado por la API |

En Vercel se configura el origen `https` del servicio en las variables de
entorno del proyecto.

### Por qué el proxy de desarrollo existe

`AGENT.md:825` es vinculante:

> | CORS | Lista de orígenes permitidos en `LATAM_ORIGENES_PERMITIDOS` (separados por coma): solo orígenes `https` reciben permiso y cualquier otro valor —incluido `*`— se descarta; la lista vacía deja el servicio **sin CORS**. Cabeceras permitidas: `Authorization`, `Idempotency-Key`, `If-None-Match` y `Content-Type`; expuestas: `ETag` y `X-Traza-Id`. |

De ahí se sigue que `http://localhost:5173` —el origen del servidor de
desarrollo de Vite— **se descarta**: cualquier petición del navegador a
`http://localhost:8000` queda bloqueada por CORS. Por eso el desarrollo no
apunta el navegador a la API: `web/vite.config.ts` publica un proxy

```ts
proxy: {
  "/api/v1": {
    target: "http://localhost:8000",
    changeOrigin: true,
  },
},
```

y el cliente pide `/api/v1/…` a su propio origen (`http://localhost:5173`), que
Vite reenvía a la API local. La página nunca cruza de origen, así que CORS no
interviene.

**No lo «simplifiques»**: sustituir el proxy por `LATAM_ORIGENES_PERMITIDOS=*` o
por `VITE_API_BASE_URL=http://localhost:8000` no funciona —la API descarta
todo lo que no sea `https`, `*` incluido— y contradice la especificación. Si la
API local no escucha en `8000`, cambia el `target` del proxy, no el modo del
cliente.

El acceso utiliza correo y contraseña mediante Supabase Auth. Configura
`VITE_SUPABASE_URL` y `VITE_SUPABASE_ANON_KEY` con valores públicos. El SDK
administra persistencia y renovación de sesión; el cliente HTTP envía el token
con `Authorization: Bearer`. Ya no se pega un JWT manualmente.

## 3. Arrancar el frontend

```bash
cd web
npm install
npm run dev        # http://localhost:5173
```

Otros comandos:

| Comando | Qué hace |
|---|---|
| `npm run typecheck` | `tsc --noEmit` estricto para la app y para `vite.config.ts`. |
| `npm test` | Vitest + Testing Library; `fetch` y los timers se sustituyen, sin red. |
| `npm run build` | Typecheck y compilado de producción en `dist/`. |

`@testing-library/dom` se declara como devDependency directa aunque el código no
lo importe: `@testing-library/react@16` lo exige como *peer* y npm no lo instala
solo. No lo quites como «dependencia sin usar».

## 4. Iniciar sesión con Supabase Auth

Introduce correo y contraseña de una cuenta aprovisionada según [USUARIOS.md](../api/datos/USUARIOS.md).
`src/api/sesion.ts` usa `signInWithPassword`, persistencia y renovación de sesión,
y elimina el token residual del flujo anterior. Rol y aeropuerto se leen de
`app_metadata`; el backend verifica JWT y permisos.

| Rol | Navegación |
|---|---|
| Pasajero | Mi equipaje y Copiloto |
| Operador | Alertas, simulación, métricas y perfil de vuelo |
| Presentador | Alertas y equipaje con restricciones del servidor |

El ingreso rápido rellena cuentas demo. **Dejar `VITE_DEMO_PASSWORD` vacío
en Vercel y cualquier build distribuido**: el valor puede quedar en el
JavaScript público aunque el campo oculte la contraseña. Introducirla
manualmente y utilizar cuentas aisladas de demostración.

El frontend se despliega desde el [fork](https://github.com/Jenss-UNI/latam_airlines).
Configurar raíz `web/`, build `npm run build`, salida `dist/`, variables públicas
de Supabase y origen HTTPS de Railway; autorizar el origen exacto del frontend
en el backend. Ver [DESPLIEGUE.md](../api/datos/DESPLIEGUE.md).

## 5. Qué cubre la aplicación

| Panel | Pantalla | Ruta del contrato |
|---|---|---|
| Pasajero | Estado del equipaje | `GET /api/v1/equipajes/{codigo}/estado` |
| Pasajero | Copiloto de Equipaje | `POST /api/v1/copiloto/consultas` |
| Operador | Alertas de rampa | `GET /api/v1/rampa/alertas?airport=…` |
| Operador | Detalle de la alerta | `GET /api/v1/rampa/alertas/{alerta_id}` |
| Operador | Decisión (POST) y auditoría (GET) | `…/rampa/alertas/{alerta_id}/decision` |
| Operador | Simulación | `POST /api/v1/simulacion/avanzar` |
| Operador | Métricas del modelo | `GET /api/v1/modelo/metricas` |
| Operador | Perfil retrospectivo | `GET /api/v1/vuelos/{vuelo_id}/perfil` |
| Alertas | Simulador de cierre | `GET /api/v1/rampa/ruta` |
| Alertas | Resumen de decisiones | `GET /api/v1/panel/decisiones` |
| Servicio | Healthcheck sin token | `GET /api/v1/salud` |

Contrato de polling implementado en `src/api/usePolling.ts` (§9): 15 s de
reposo y 10 s con el panel activo (`aria-busy` o foco), jitter de ±20 %,
backoff 1/2/4/8/15 s ante `5xx`/red que se reinicia al primer éxito, pausa con
`document.visibilityState !== "visible"` y refresco inmediato al volver,
`If-None-Match` con el último `ETag` (un `304` no re-renderiza) y un
`AbortController` por ciclo, abortado al desmontar. El estado se reemplaza
íntegro con `datos`, nunca se fusionan parches.

Las mutaciones piden `Idempotency-Key` UUID v4 desde la pantalla y permiten
repetir la misma clave con el mismo cuerpo (el servicio responde
`idempotente: true`) o reusarla con otra carga para ver el
`409 CONFLICTO_IDEMPOTENCIA` con su `traza_id`.

## 6. Tipos generados: no se editan a mano

`src/api/tipos.gen.ts` es **generado**. Nunca se edita a mano: si un PR cambia un
campo del contrato sin regenerar los tipos, la revisión lo rechaza (§4.4, §9).

Regeneración reproducible del repositorio (recomendada; actualiza el snapshot y
los tipos):

```bash
api/.venv/bin/python api/scripts/exportar_openapi.py
```

Regeneración contra un servicio vivo, con el comando de §4.4 (si
`VITE_API_BASE_URL` está vacía, usa el origen absoluto de la API porque este
comando no pasa por el proxy):

```bash
npx openapi-typescript "$VITE_API_BASE_URL/api/v1/openapi.json" -o web/src/api/tipos.gen.ts
```

Los nombres públicos de §9 (incluidos los genéricos `SobreRespuesta<T>` y
`Lista<T>`) viven en `src/api/esquema.ts`, una capa fina de reexportación sobre
`components["schemas"]`; ese archivo sí es código del frontend y explica las
divergencias entre §9 y el OpenAPI publicado.

## 7. Estructura

```text
web/
├── env.example             # variables públicas de API y Supabase
├── index.html
├── vite.config.ts          # Vite + React + Vitest (jsdom)
├── tsconfig*.json          # estricto, sin emit
└── src/
    ├── api/
    │   ├── tipos.gen.ts    # GENERADO · no editar
    │   ├── esquema.ts      # nombres y formas de §9
    │   ├── cliente.ts      # pedir<T>, único punto de parseo
    │   └── usePolling.ts   # contrato de polling de §9
    ├── componentes/        # Acceso, Sobre (5 estados), Panel, idempotencia
    ├── pantallas/          # pasajero y operador, por ruta publicada
    ├── pruebas/            # Vitest + Testing Library
    ├── App.tsx
    ├── main.tsx
    └── estilos.css         # tokens de marca y foco visible
```
