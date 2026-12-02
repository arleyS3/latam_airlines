# ODD · Frontend de prueba (LATAM Equipaje · SCL–LIM)

> **Actualización 2026-12-02 (`d432644`):** T5, T6 y T8 tienen implementación versionada (acceso por contraseña, sesión Supabase, navegación por rol y experiencia visual). El acceso por contraseña reemplaza el magic link como flujo principal. T9 y T10 conservan aceptación pendiente: integración autenticada y revisión de seguridad del build. El fork `Jenss-UNI/latam_airlines` estaba sincronizado y registraba dos despliegues Vercel satisfactorios; esto no demuestra aceptación funcional. Se conserva el historial anterior. Ver [CIERRE.md](../../api/datos/CIERRE.md).

Frontend de prueba del piloto: paneles de pasajero y operador sobre las nueve rutas de `/api/v1`, con polling y sin WebSockets.
Vive en `web/` (React + TypeScript + Vite, `AGENT.md` §9) y su fuente de diseño en `design/` (sistema y tableros 01–05).

## Specs

### S1 · Petición original: frontend rápido para pruebas

**Cita del usuario (texto exacto, sin corregir erratas):**

> «Bien ahora para hacer rapido el frontEnd para hacer preubas que me recomiendas que stack y que sea rapido de hacer pruebas»

Reglas verificables:

- El entregable es un frontend **de prueba**: existe para ejercitar el contrato, no para operar la aerolínea.
- La elección de stack y su velocidad de puesta en marcha forman parte del pedido, no son un detalle de implementación.

### S2 · Fuente del diseño de pantallas

**Cita del usuario (texto exacto, sin corregir erratas):**

> «Es verdad lo del diseño de las pantallas puedes sacarlo del notebooks de multiagente o hacemos un gentle design con el system design de latam»

Reglas verificables:

- El diseño de pantallas sale de una de dos fuentes: el prototipo de los cuadernos multiagente o un *gentle design* sobre el sistema de diseño de LATAM.
- No hay una tercera fuente: no se diseña desde cero ni se importa una biblioteca de componentes ajena a esas dos.

### S3 · Decisión de diseño: gentle design sobre los cuadernos y el sistema de LATAM

Decisión registrada del usuario (`L4`): *gentle design* basado en los cuadernos y en el sistema de diseño de LATAM Airlines.

Reglas verificables:

- `design/` parte del lenguaje visual del prototipo de los cuadernos y lo ordena con los tokens del sistema de LATAM.
- Cada token de `design/` cita su fuente y declara su precedencia (`design/system.md`); un token de extensión nunca sobrescribe un token de contrato.
- Los cuadernos se leen como documento; no se ejecutan celdas ni se importan como dependencia.

### S4 · Dirección actual: más moderno, minimalista, responsivo y con login

**Cita del usuario (texto exacto, sin corregir erratas, «usaurio» incluido):**

> «Dale una mejora que sea más moderno y minimalista en lo que se muestra no hay que tanto asustar al usaurio y que sea responsibe y ademas un login deberia ser no?»

Reglas verificables:

- La interfaz se reduce a lo que se muestra: más moderna y minimalista, sin abrumar a quien la usa.
- Todas las pantallas son responsivas.
- Hay pantalla de acceso: el usuario entra autenticado, no pegando un token a mano.

### S5 · Emisor de identidad

**Cita normativa (`AGENT.md:816`):**

> | Emisor | Supabase Auth (email magic link en demo). |

Reglas verificables:

- La identidad la emite Supabase Auth; el frontend no firma, no mintea ni inventa tokens.
- En la demostración el acceso es *email magic link*.

### S6 · Claims de autorización

**Cita normativa (`AGENT.md:818`):**

> | Claims de autorización | `app_metadata.rol` y `app_metadata.aeropuerto`. **Nunca** `user_metadata` (editable por el usuario). |

Reglas verificables:

- El rol y el aeropuerto se leen de `app_metadata`; `user_metadata` no se consulta para autorizar.
- El frontend no deduce permisos de lo que la persona escribió ni de un campo editable por ella.

### S7 · Alcance por rol

**Cita normativa (`AGENT.md:819`):**

> | Alcance | `pasajero`: solo equipajes con `pasajero_id = sub`. `operador`: alertas y simulación de su `aeropuerto`. `presentador`: lectura de alertas y estado sin datos personales, sin mutaciones. |

Reglas verificables:

- `pasajero` ve solo su equipaje; `operador`, solo su aeropuerto; `presentador`, solo lectura y sin datos personales.
- El alcance se aplica en la pantalla y en la petición: ocultar un botón no sustituye el 403 del servicio.

### S8 · Matriz de permisos

**Cita normativa (`AGENT.md:833-840`):**

> | Recurso | `pasajero` | `operador` | `presentador` |
> |---|---|---|---|
> | `estado` de equipaje propio | ✅ | ✅ (su aeropuerto) | ✅ (sin incidencia) |
> | `estado` de equipaje ajeno | ❌ 403 | ✅ | ✅ sin PII |
> | `copiloto` | ✅ | ✅ | ❌ 403 |
> | `rampa/alertas` | ❌ | ✅ (su aeropuerto) | ✅ |
> | `rampa/alertas/{alerta_id}` (con `riesgo`) | ❌ | ✅ | ✅ sin `riesgo` |
> | `simulacion/avanzar` | ❌ | ✅ | ❌ |

Reglas verificables:

- La navegación y el gating del frontend se derivan de esta matriz, fila por fila, sin agregar recursos ni roles.
- Un recurso marcado ❌ no se ofrece en la interfaz; si se alcanza, la respuesta esperada es `403 SIN_PERMISO`.

### S9 · CORS: solo `https` y desarrollo a través del proxy de Vite

**Cita normativa (`AGENT.md:825`):**

> | CORS | Lista de orígenes permitidos en `LATAM_ORIGENES_PERMITIDOS` (separados por coma): solo orígenes `https` reciben permiso y cualquier otro valor —incluido `*`— se descarta; la lista vacía deja el servicio **sin CORS**. Cabeceras permitidas: `Authorization`, `Idempotency-Key`, `If-None-Match` y `Content-Type`; expuestas: `ETag` y `X-Traza-Id`. |

Reglas verificables:

- Solo se aceptan orígenes `https`; todo lo demás, `*` incluido, se descarta.
- Una lista vacía deja el servicio **sin CORS**: no hay preflight ni cabeceras `Access-Control-Allow-*`.
- Un origen local `http://localhost` se descarta, así que el desarrollo no cruza de origen: el navegador habla con Vite y Vite con la API (`T7`).

### S10 · Estados de UI, corte y marca

**Cita normativa (`AGENT.md:1081`):**

> **Estados de UI (idénticos en ambos paneles):** `cargando` (esqueleto), `datos` (render), `datos + avisos[]` (banda informativa), `error` (mensaje de `error.mensaje` + `error.traza_id` copiable), `sin datos` (mensaje explícito, nunca vacío silencioso).

**Cita normativa (`AGENT.md:1083`):**

> **Marca.** Índigo `#1B0088`, coral `#ED1650`, profundo `#0F004F`, gris `#4D4D4D`, grilla `#DCD7EF`, fondo suave `#F5F3FB` (los mismos tokens usados en los cuadernos). Tipografía sans del sistema; contraste AA; foco visible.

**Cita normativa (`AGENT.md:225`):**

> | `meta.corte_utc` | Corte efectivo aplicado; `null` cuando el recurso no depende de un corte temporal (listados de alertas, decisión de alerta, avance de simulación, métricas del modelo, perfil de vuelo, `/salud` y respuestas de error). |

Reglas verificables:

- Los cinco estados son los mismos en ambos paneles; `sin datos` nunca es un panel vacío en silencio.
- La frescura que la pantalla declara es la de `meta.corte_utc`; cuando viene `null`, la pantalla no afirma un corte que el sobre no trae.
- Los seis tokens de marca son vinculantes; contraste AA y foco visible.

### S11 · Contrato de polling

**Cita normativa (`AGENT.md:846-856`):**

> **Contrato de polling.** Sin WebSockets ni SSE.
>
> | Aspecto | Regla |
> |---|---|
> | Intervalo | 15 s en `/rampa/alertas*` y estado; 10 s mientras hay `aria-busy` o foco en el panel. |
> | Jitter | ±20 % aleatorio para evitar sincronización de clientes. |
> | Backoff | 1 s, 2 s, 4 s, 8 s, 15 s máximo ante `5xx`/red; se reinicia al primer éxito. |
> | Pausa | `document.visibilityState !== "visible"` detiene el ciclo; al volver, refresco inmediato. |
> | Caché | `If-None-Match` con el último `ETag`; `304` no re-renderiza. |
> | Cancelación | `AbortController` por ciclo y al desmontar. |
> | Datos | Se reemplaza el estado completo con `datos`; nunca se fusionan parches. |

Reglas verificables:

- Sin WebSockets ni SSE: el refresco es polling con las siete reglas de la tabla.
- El `304` no produce re-render y el estado se reemplaza íntegro, nunca por parches.

### S12 · Tipos generados como fuente de verdad

**Cita normativa (`AGENT.md:280` y `AGENT.md:283`):**

> - Los tipos del frontend se generan; si un PR cambia un campo sin regenerar tipos, la revisión lo rechaza.

> npx openapi-typescript "$VITE_API_BASE_URL/api/v1/openapi.json" -o web/src/api/tipos.gen.ts

Reglas verificables:

- `web/src/api/tipos.gen.ts` es generado: se regenera, nunca se edita a mano.
- Un cambio de contrato y sus tipos van en el mismo cambio; en este repositorio la regeneración reproducible es `api/scripts/exportar_openapi.py`.

### S13 · Sin puntaje de riesgo por equipaje

**Cita normativa (`AGENT.md:587`):**

> | Sin datos por fila | No publica maletas, puntajes individuales, umbrales por equipaje ni marcas internas: solo agregados del lote. `puntajes_legibles` informa si hoy existe algún puntaje legible por el detalle de alerta, sin publicar ninguno. |

**Cita normativa (`AGENT.md:839`):**

> | `rampa/alertas/{alerta_id}` (con `riesgo`) | ❌ | ✅ | ✅ sin `riesgo` |

Reglas verificables:

- `GET /api/v1/modelo/metricas` publica agregados del lote; el frontend no deriva puntajes por equipaje a partir de ellos.
- La lista de alertas no lleva `riesgo`.
- Al `presentador` se le muestra el detalle **sin** `riesgo`.

### S14 · El JWT nunca se registra

**Cita normativa (`AGENT.md:829`):**

> | Logs | `traza_id`, ruta, rol, código de error. Nunca el JWT completo ni la pregunta cruda del pasajero. |

Reglas verificables:

- El JWT completo no aparece en logs, consola, mensajes de error, URL ni archivo alguno.
- Lo que se registra es `traza_id`, ruta, rol y código de error.

## Tasks

| ID | Specs | Ruta | Estado | Commit |
|---|---|---|---|---|
| T1 | S1·S12 | `web/` | **hecho** · andamiaje del frontend de §9: 36 pruebas en `web/src/pruebas/` (11 archivos; 22 en verde y 14 en rojo, en acceso, sesión, navegación, gating e invariantes del token pegado, es decir, en el trabajo de `T5` y `T6`, aún pendiente), `typecheck` limpio y `web/src/api/tipos.gen.ts` byte a byte igual a su regeneración | `bc40051` (solo el contrato generado, commit **ajeno a esta sesión**) · resto sin commit |
| T2 | S3·S10 | `design/` | **hecho** · `design/system.md`, `design/system.html` y los cinco tableros en `design/latam-equipaje/`: `01-consola-operador.html`, `02-panel-pasajero.html`, `03-densidad-operativa.html`, `04-minimalista.html` y `05-acceso.html`; `design/latam-equipaje/design.json` los lista en ese orden y no declara `feature` | — (sin commit) |
| T3 | S3·S4 | `design/` | **hecho** · dirección minimalista y responsiva, `design/latam-equipaje/04-minimalista.html` | — (sin commit) |
| T4 | S4·S5 | `design/` | **hecho** · pantalla de acceso, `design/latam-equipaje/05-acceso.html` | — (sin commit) |
| T5 | S5·S6·S7·S14 | `web/` | **pendiente** · Supabase Auth con magic link: reemplaza el campo de token pegado (`web/src/componentes/CampoToken.tsx`), suma `@supabase/supabase-js` y URL pública y anon key del proyecto por entorno, lee el rol de `app_metadata` y refresca el token de sesión en vez de guardar uno vencido | — |
| T6 | S7·S8 | `web/` | **pendiente** · navegación por rol y gating de permisos según la matriz de `S8` | — |
| T7 | S9 | `web/vite.config.ts` | **hecho** · proxy de desarrollo de Vite para que el navegador nunca cruce de origen: `web/vite.config.ts` reenvía `/api/v1` a `http://localhost:8000` con `changeOrigin: true`; `web/src/api/cliente.ts` trata `VITE_API_BASE_URL` vacía o ausente como modo mismo-origen; `web/env.example` documenta el modo mismo-origen y el absoluto, que exige un origen `https` en `LATAM_ORIGENES_PERMITIDOS`; `web/src/pruebas/clienteOrigen.test.ts` fija la ruta relativa. Ninguna prueba automática arranca un servidor de desarrollo, así que el proxy en sí no se ejerce: lo cubierto es la construcción de la URL del cliente | — (sin commit) |
| T8 | S4·S10 | `web/` | **pendiente** · implementación de la dirección minimalista elegida sobre `web/src/` | — |
| T9 | S8·S11 | `web/` | **pendiente** · corrida de integración contra la API real con token real, nueve rutas | — |
| T10 | S5·S6·S14 | `web/` | **pendiente** · verificación independiente del cambio de autenticación (elemento de seguridad de riesgo alto) | — |

Esta sesión no commiteó nada: el trabajo de frontend y de diseño de esta unidad sigue **sin commit**. Los commits que aparecieron mientras se trabajaba —`bc40051`, `4e39ddd`, `d0831aa`, `b976ca3` y los demás hasta `beb8608`, el `HEAD` actual— los hizo el autor con su propia identidad de git, desde fuera de esta sesión; ninguno es atribuible a esta unidad ni a quien la ejecutó.

## Log

### L1 · 2026-11-27 · Petición original

Abre el ciclo: el usuario pide un frontend rápido de construir para pruebas y pregunta por el stack. De aquí sale `S1`; el resto del documento se ordena alrededor de ese pedido.

> «Bien ahora para hacer rapido el frontEnd para hacer preubas que me recomiendas que stack y que sea rapido de hacer pruebas»

### L2 · 2026-11-27 · Visto bueno para construir

El usuario aprueba el stack recomendado y el trabajo del frontend arranca (`T1`).

> «Si adelante»

### L3 · 2026-11-27 · De dónde sale el diseño de las pantallas

El usuario pone en duda el diseño de pantallas y ofrece dos caminos: sacarlo del prototipo de los cuadernos multiagente o hacer un *gentle design* con el sistema de diseño de LATAM. Abre `S2`.

> «Es verdad lo del diseño de las pantallas puedes sacarlo del notebooks de multiagente o hacemos un gentle design con el system design de latam»

### L4 · 2026-11-27 · Se elige el gentle design

Decisión registrada del usuario: *gentle design* apoyado en los cuadernos y en el sistema de diseño de LATAM Airlines. Fija `S3` y abre `T2`.

> «gentle design basado en el notebooks y el desygn system de latam airlines»

### L5 · 2026-11-27 · Corrección de rumbo: minimalista, responsivo y con login

El usuario corrige la dirección: más moderno y minimalista, sin asustar a quien lo usa, responsivo, y con login. Ajusta `S4` y abre `T3`, `T4`, `T5` y `T8`.

> «Dale una mejora que sea más moderno y minimalista en lo que se muestra no hay que tanto asustar al usaurio y que sea responsibe y ademas un login deberia ser no?»

### L6 · 2026-11-27 · El prototipo de pantallas ya existía en los cuadernos

`notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb` → celda 10 define `PANEL_HTML` (14 448 caracteres con un `<style>` y su propia paleta): es un prototipo HTML completo, no una captura. El cuaderno tiene 11 celdas (0–10), así que la celda 12 citada en `design/system.md` corresponde al cuaderno con `api_key`, que `AGENT.md` §1.3 excluye y que esta unidad **no** leyó: el dato se toma de `design/system.md`, no del cuaderno.

### L7 · 2026-11-27 · Los neutros del prototipo no son los del contrato

`AGENT.md:1083` y la celda 10 coinciden en índigo `#1B0088`, coral `#ED1650` y fondo `#F5F3FB`, pero divergen en los neutros: el prototipo declara `--deep:#140a45`, `--muted:#595473` y `--edge:#e1dbee` frente a profundo `#0F004F`, gris `#4D4D4D` y grilla `#DCD7EF`. `design/system.md` los registra como nivel `extensión`, aditivo y subordinado al contrato.

### L8 · 2026-11-27 · La trampa del `.gitignore` con el contrato generado

`web/.gitignore` · la trampa era **real**. El archivo llevaba un patrón suelto `tipos.gen.ts` en la línea 15 que casaba con el contrato generado `web/src/api/tipos.gen.ts`, justo debajo de un comentario que afirmaba que la salida generada **sí** se versiona: el comentario y el patrón decían lo contrario el uno del otro.

Prueba anterior a la corrección, con la forma independiente del índice:

```
git check-ignore --no-index -v web/src/api/tipos.gen.ts
web/.gitignore:15:tipos.gen.ts	web/src/api/tipos.gen.ts
```

La forma simple, `git check-ignore -v web/src/api/tipos.gen.ts`, salta en silencio los archivos rastreados y el contrato lo está (`git ls-files web` → `.gitignore`, `package.json` y `src/api/tipos.gen.ts`), así que no muestra nada; ejecutarla sola fue lo que produjo antes la conclusión equivocada de que la trampa «no se reproducía».

El daño era latente, no nulo: el patrón era inocuo solo mientras el archivo siguiera rastreado, y un `git rm --cached`, una regeneración después de borrarlo o un worktree nuevo habrían sacado el contrato del control de versiones en silencio, que es exactamente lo que `AGENT.md` §4.4 prohíbe.

Corrección: se quitó el patrón suelto y se reescribió el comentario para decir por qué el archivo se versiona y cómo se regenera (`api/.venv/bin/python api/scripts/exportar_openapi.py`, sin edición a mano). Verificación posterior: `git check-ignore --no-index -v web/src/api/tipos.gen.ts` → salida 1, ningún patrón; la versión de trabajo del `.gitignore` amplía con `dist/` y `.env*` y deja por escrito que ningún patrón excluye `tipos.gen.ts`.

Que la trampa no rompiera ninguna prueba es cierto y vale conservarlo: `api/pruebas/contrato/test_tipos_generados.py` compara **contenido** leyendo el archivo del árbol de trabajo (`RUTA_TIPOS.read_text`), no su seguimiento en git, así que la suite queda en verde aunque el contrato salga del índice; solo `git ls-files` delata el seguimiento. Eso explica por qué el defecto pasó desapercibido, no que fuera irreal.

### L9 · 2026-11-27 · El tope del backoff no es la cadencia activa

`web/src/api/usePolling.ts` separa `INTERVALO_ACTIVO_MS = 10_000` de `RECUPERACION_MAXIMA_MS = 15_000` y documenta que el tope de la escalera no depende de `intervaloMs` ni de `activo`; `web/src/pruebas/retrasos.test.ts` fija la misma escalera 1/2/4/8/15/15 en reposo y con el panel activo. Confundir ambas reglas habría recortado el backoff a 10 s justo cuando el panel está en foco.

### L10 · 2026-11-27 · Una prueba de jitter que probaba su ausencia

`web/src/pruebas/retrasos.test.ts` declara que **no** mockea `Math.random` y que una implementación sin jitter devuelve 2 000 muestras idénticas; la prueba lo detecta con `new Set(muestras).size > 1` además de la envolvente ±20 %. La prueba prohíbe explícitamente mockear `Math.random`: con la fuente fija, la envolvente se cumple siempre y lo que se verifica es que **no** haya jitter.

### L11 · 2026-11-27 · Hallazgo de §8: el navegador local no puede cruzar de origen

`AGENT.md:825` y `api/app/http_config.py:110` rechazan todo esquema distinto de `https`; un origen `http://localhost:5173` se descarta y una lista vacía deja el servicio sin CORS. Por eso el desarrollo no apunta el navegador a la API: `T7` interpone el proxy de Vite.

### L12 · 2026-11-27 · Violación de la lista de exclusiones y su remediación

`AGENT.md:55-58` (`### 1.3 Exclusiones explícitas (no leer, no ejecutar, no commitear)`) prohíbe leer `notebooks/LATAM_Equipaje_Sistema_Multiagente_con_api_key.ipynb`, que describe como un cuaderno con credenciales de trabajo, y manda usar `…Sistema_Multiagente.ipynb` en su lugar.

La unidad padre leyó ese archivo excluido y además instruyó a un trabajador de diseño a extraer una celda de él. Fue una violación de la propia lista de exclusiones del proyecto, no una excepción de trabajo.

Remediación efectuada: se borró el volcado temporal de esa celda del cuaderno, que se había escrito en el directorio temporal del sistema operativo; el archivo no está rastreado en git —`git ls-files notebooks/` lista solo los cuatro cuadernos permitidos más `notebooks/00_generar_datasets`—, así que nada de él llegó nunca a un commit.

`design/system.md`, `design/system.html` y `design/latam-equipaje/02-panel-pasajero.html` citan el archivo excluido como fuente y están en remediación: las citas deben apuntar a `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb` donde ese cuaderno contenga realmente el valor, y todo token que no tenga fuente permitida se elimina en vez de recitarse en falso.

Regla vigente para esta unidad: la única fuente permitida de cuaderno es `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb`.

### L13 · 2026-11-27 · Dos valores de diseño sin procedencia y una pantalla que afirmaba lo que no podía saber

`design/latam-equipaje/01-consola-operador.html` declaraba `--selected-tab-bg: #EEEAFB` sin fuente permitida. Se eliminó: la pestaña activa pinta el token documentado `--fondo` (`design/system.md:60`, que lo cita a `AGENT.md:1083` y `web/src/estilos.css:14`) y su distinción queda en el texto índigo frente a `--muted-ui` de la pestaña inactiva, más un subrayado coral de 3 px; la pestaña inactiva reserva los mismos 3 px transparentes (`border-bottom: 3px solid transparent`, `.tab` en `:159`), así que al cambiar de pestaña nada se desplaza. `design/system.md:306` deja constancia del valor retirado y de su reemplazo.

`design/latam-equipaje/05-acceso.html` afirmaba que el enlace mágico vence en una hora. Esa duración la fija la configuración del proyecto de Supabase Auth y el tablero estático no puede conocerla: la copia ahora dice que el enlace vence y sirve una sola vez sin nombrar duración (`:285`, `:362`), y el único dato de tiempo es el marcador visible `{{vigencia_enlace}}`, que la aplicación rellena desde la configuración (`:348`, `:451`). `design/system.md:352` describía el enfoque anterior y se corrigió para coincidir.

### L14 · 2026-11-27 · El navegador no alcanzaba la API en desarrollo, y la causa era la especificación

`AGENT.md:825` solo concede CORS a orígenes `https` y descarta cualquier otro valor, `*` incluido, así que `http://localhost:5173` se descarta y la lista vacía deja el servicio **sin CORS**. Se implementó un proxy de desarrollo de mismo origen: `web/vite.config.ts` reenvía `/api/v1` a `http://localhost:8000` con `changeOrigin: true`; `web/src/api/cliente.ts` trata `VITE_API_BASE_URL` vacía o ausente como modo mismo-origen —la base es `""` y cada petición sale relativa a la página— en vez de tratarla como error de configuración; `web/env.example` documenta los dos modos y advierte que el modo absoluto exige un origen `https` autorizado en `LATAM_ORIGENES_PERMITIDOS`. Queda fijado por `web/src/pruebas/clienteOrigen.test.ts` (3 pruebas: base vacía, base ausente y base absoluta), que sustituye `fetch` por un doble y no toca la red.

El proxy en sí no lo ejerce ninguna prueba automática, porque ninguna arranca un servidor de desarrollo: lo cubierto es la construcción de la URL del cliente.

### L15 · 2026-11-27 · Dos elementos abiertos: uno no se reproduce y el otro sigue abierto

Primero, el rol `presentador` no debe recibir `riesgo`. Verificado contra `api/`, el ítem **no se reproduce**: la ruta del detalle omite la clave para cualquier rol distinto de `operador` (`api/app/routers/rampa.py:482-493`), el repositorio no ejecuta siquiera la lectura acotada sin ese rol (`api/app/db/rampa.py:774-785`) y la puerta es `puede_ver_puntaje`, que solo devuelve `True` para `operador` (`api/app/servicios/riesgo.py:74-80`, `:199-205`, `:295-296`). El frontend no oculta nada que reciba: `web/src/pantallas/Alertas.tsx:259` solo muestra el aviso de que el detalle no incluye riesgo cuando la clave no llega. Queda registrado como cerrado en el servidor, no como pendiente del frontend.

Segundo, la pantalla de acceso diseña un estado de «sesión válida sin rol reconocido» (`design/latam-equipaje/05-acceso.html:400-406`), pero ningún endpoint lo distingue de un `403 SIN_PERMISO` genérico: un `app_metadata.rol` ausente o fuera del vocabulario se rechaza en `api/app/seguridad/jwt.py:118-120` y `api/app/seguridad/dependencia.py:124` lo traduce al mismo `403 SIN_PERMISO` que cualquier otro alcance denegado. El elemento sigue abierto: la aplicación necesita una señal explícita del servidor en vez de inferir el caso desde un error genérico, y queda registrado aquí para que no se redescubra.

