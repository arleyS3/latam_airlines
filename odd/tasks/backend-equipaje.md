# ODD · Construcción del backend local (LATAM Equipaje · SCL–LIM)

| Campo | Valor |
|---|---|
| Documento | ODD de seguimiento de la construcción del backend local |
| Ruta | `odd/tasks/backend-equipaje.md` |
| Estado | **ABIERTO** · solo seguimiento · `T01`–`T06` y `T09` cerradas; `T07`, `T10` y `T12` en curso; resto pendientes |
| Norma vigente | `AGENT.md` (este documento **no** la sustituye ni la modifica; ante divergencia gana `AGENT.md`) |
| Primera rebanada | `datasets/busqueda/` · `nodos.csv` (14), `conexiones.csv` (32 activas), `casos_busqueda.csv` (30) |
| Referencia metodológica | Notebooks de `notebooks/` (solo lectura, versión sin credenciales) |
| Alcance de este cambio | Actualizar el seguimiento con la evidencia verificada de `T01`–`T09` y las unidades en curso (`L2`). Sin despliegues, sin DB viva, sin git, sin credenciales, sin edición de fuentes ni de `datasets/` |
| Verificación de este documento | Excepción de TDD de documentación pasiva (`AGENT.md` §12): verificación estructural, no ejecutable |

## Nota sobre las citas

Existen **dos turnos de usuario** en este hilo y ambos se transcriben **exactos** (con sus erratas, sin corregirlas): el primero en `S1` y en `L1`, y el segundo en `L3`. Las demás specs citan **textualmente** `AGENT.md`, que es la fuente normativa; cada cita indica su sección. Las specs no inventan requisitos: toda regla verificable proviene de una de esas dos fuentes.

Estado del punto de partida (comprobado en el árbol de trabajo, no en git): al abrirse el ODD no había repositorio Git inicializado (`git status` respondía *no es un repositorio git*) y no existía aún `api/`. Por eso en `L1` **todos los commits de `## Tasks` estaban pendientes**: allí se registra el título convencional que corresponderá a cada unidad (`AGENT.md` §10), no ejecuciones. El avance y los commits ya verificados se registran desde `L2`.

---

## Specs

### S1 · Delegación de la construcción del backend, ya con las referencias de los cuadernos

**Cita del usuario (texto exacto, sin corregir erratas):**

> «Bien si ya tenemos todo listo ahora si comienza a delegar el proyecrto para que se construya ya tienes las referencias del codigo python de los google colabs»

Reglas verificables:

- El trabajo se organiza por **unidades delegables** (una rama revisable por unidad, `AGENT.md` §11), no por un único entregable monolítico.
- Cada unidad declara: ID, spec que satisface, ruta de ejecución y título de commit pendiente.
- Las referencias de los cuadernos son **metodológicas**: se leen para reproducir algoritmos y umbrales, nunca se ejecutan con credenciales ni se importan como dependencia del servicio.
- Este documento es de seguimiento: no despliega, no crea servicios, no toca base de datos viva y no ejecuta git.

### S2 · Fuente normativa y contrato único

**Cita normativa (`AGENT.md` §1, tabla de detalles):**

> **Nada de esto está implementado todavía**: no hay repo Git, ni servicios, ni credenciales. §3–§9 son propuesta.

**Cita normativa (`AGENT.md` §4.4):**

> - El sobre se define **una vez** en `app/contrato/sobre.py` como `Sobre[T]` genérico y cada ruta declara solo su `datos`.

Reglas verificables:

- Ninguna unidad redefine el sobre, los nombres de campo ni los códigos de error: el contrato es uno solo y lo publica el OpenAPI del servicio.
- La estructura de archivos sigue la propuesta de `AGENT.md` §3 (`api/app/{routers,servicios,db,contrato}`, `api/migraciones/NNN_*.sql`, `api/datos/importar.py`, `api/pruebas/{contrato,paridad,permisos}`).
- Si el código llega a contradecir `AGENT.md`, se corrigen OpenAPI y `AGENT.md` en el mismo PR; este ODD no autoriza otra cosa.

### S3 · Sobre único de respuesta y error único

**Cita normativa (`AGENT.md` §4.1):**

> Toda respuesta —éxito o error, de cualquier endpoint, incluida la lista de alertas— tiene **exactamente estas cinco claves**, en este orden: `ok`, `datos`, `error`, `meta`, `avisos`. `ok` es el discriminante: si es `true`, `datos` no es `null`; si es `false`, `error` no es `null`.

Reglas verificables:

- Toda ruta devuelve exactamente `ok`, `datos`, `error`, `meta`, `avisos`; `meta` contiene exactamente `traza_id`, `api`, `recurso`, `generado_en`, `corte_utc`, `origen`, `version_datos`.
- Las colecciones usan `datos.items` + `siguiente_cursor`; nunca un array en la raíz.
- Los errores usan solo el catálogo de `AGENT.md` §4.3 y jamás exponen trazas, SQL ni nombres de tabla en `error.detalle`.
- Rutas con prefijo `/api/v1`; `meta.recurso` en la forma `<dominio>.<accion>`.

### S4 · Esquema local con `caso_busqueda` incluida (primera rebanada)

**Cita normativa (`AGENT.md` §7.1, filas exactas de la tabla):**

> | `public` | `caso_busqueda` | `caso_id` | `casos_busqueda.csv` |
> | `public` | `nodo` | `nodo_id` | `nodos.csv` |
> | `public` | `conexion` | `conexion_id`; único `(nodo_origen, nodo_destino)` | `conexiones.csv` |

**Cita normativa (`AGENT.md` §2, regla de vocabulario y dominio):**

> `nodo_objetivo` es **destino de verificación**, no ubicación de la maleta.

Reglas verificables:

- `api/migraciones/001_esquema.sql` crea, como mínimo del corte: `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`, `caso_busqueda`, más `lote_importacion`.
- `caso_busqueda` existe con PK `caso_id` y las columnas que ya trae el CSV de referencia (`caso_id`, `equipaje_id`, `vuelo_id`, `fecha_alerta_utc`, `aeropuerto`, `tipo_alerta`, `ultimo_nodo_confirmado`, `nodo_objetivo`, `estado_caso`); no se renombran campos.
- `conexion` es única por `(nodo_origen, nodo_destino)`; el esquema `interno` queda separado y sin acceso del API.
- Integridad heredada del diccionario: equipaje→vuelo existente, `vuelo_id` del evento igual al del equipaje, aeropuerto del nodo igual al del evento, ambos extremos de una conexión en el mismo aeropuerto con `tiempo_min > 0` (`AGENT.md` §7.1).
- Los `CHECK`/FK cubren lo posible; lo demás se valida en la importación, no se relaja.

### S5 · RLS y roles

**Cita normativa (`AGENT.md` §8, fila `RLS`):**

> | RLS | Activada en todas las tablas de `public`. El API conecta con el rol `api_app` (sin `service_role`) y fija `set_config('request.jwt.claims', …, true)` por transacción; las políticas leen `auth.uid()` y el claim de rol. |

Reglas verificables:

- `api/migraciones/002_rls.sql` activa RLS en **todas** las tablas de `public` y define políticas por rol (`pasajero`, `operador`, `presentador`) según la matriz de `AGENT.md` §8.
- El proceso web usa el rol `api_app`; `service_role` queda reservado para importador y migraciones.
- Los claims de autorización salen de `app_metadata` (`rol`, `aeropuerto`), nunca de `user_metadata`.
- Pruebas por rol × ruta en `api/pruebas/permisos/`, con los 401/403 esperados.
- `interno.verdad_simulacion` no es legible por `api_app`; hay prueba que lo verifica.

### S6 · Importador idempotente y paridad histórica

**Cita normativa (`AGENT.md` §7.2, paso 3):**

> 3. Se calcula `hash_sha256` del archivo canónico (UTF-8 sin BOM, LF, orden de filas estable). Si el hash ya está en `lote_importacion`: se informa `filas_nuevas: 0` y se termina sin escribir.

**Cita normativa (`AGENT.md` §7.3, tabla de control):**

> | Casos de búsqueda | 30 |
> | Alertas | 30 (20 `SCL`, 10 `LIM`) |
> | Nodos / conexiones activas | 14 / 32 |

Reglas verificables:

- `python api/datos/importar.py --directorio datasets --seco` imprime el plan y no escribe; `--verificar` solo calcula paridad.
- Cada fila usa su clave natural con `ON CONFLICT (<pk>) DO NOTHING`; nunca `TRUNCATE` ni borrado; una transacción por archivo; orden de carga respeta FKs (`vuelo → equipaje → nodo → conexion → evento_escaneo → incidencia → caso_busqueda → alerta → consulta → documento_conocimiento`).
- Repetir la importación del mismo archivo informa `filas_nuevas: 0` y no escribe; un fallo de validación revierte el archivo completo y deja `lote_importacion` intacto.
- El canonizador elimina el BOM UTF-8 (los CSV de `datasets/` lo traen) y normaliza a LF; sin eso el hash no es estable entre máquinas.
- `--verificar` reproduce los conteos de `AGENT.md` §7.3, incluidos 30 casos de búsqueda y 14/32 nodos/conexiones.
- `datasets/` es de solo lectura: el importador no escribe ni regenera CSV.

### S7 · Centinela A* determinista y valores de paridad

**Cita normativa (`AGENT.md` §6.1):**

> | Heurística | `h(n) = minutos_por_metro_min * distancia_euclidiana(n, objetivo)`, con `minutos_por_metro_min` = mínimo de `tiempo_min / distancia_m` entre arcos activos con distancia > 0. Consistente por desigualdad triangular. |

**Cita normativa (`AGENT.md` §6.1, tabla de paridad):**

> | `SCL02` → `SCL06` | 6.526 | 4 (SCL02, SCL03, SCL05, SCL06) |
> | `LIM03` → `LIM06` | 4.286 | 3 (LIM03, LIM04, LIM06) |
> | `LIM01` → `LIM06` | 8.62 | 5 |
> | `SCL02` → `LIM06` | — | `null`: cruce de aeropuerto |

Reglas verificables:

- El grafo se construye solo con arcos `disponible = true` de `conexiones.csv`; el costo es `tiempo_min` como `g(n)`.
- Desempate por contador monótono de inserción + `nodo_id`: la misma ruta en cada ejecución, sin depender del orden de iteración de un diccionario.
- Origen y destino deben compartir aeropuerto; si no, `ruta: null` con aviso `SIN_RUTA_INTERNA`.
- Validación de arranque: extremos del mismo aeropuerto y `tiempo_min > 0`; un CSV que lo viole falla con error explícito, no se ignora en silencio.
- Las cuatro filas de paridad se fijan como prueba; Dijkstra queda como referencia de optimalidad en pruebas y no se expone en el API.
- El salto de `A*` se redondea a 3 decimales en la salida (`6.526` / `4.286` / `8.62`).

### S8 · Unidades backend posteriores y referencias seguras a cuadernos

**Cita normativa (`AGENT.md` §7.4, invariantes):**

> Invariantes: el manual (`POST /simulacion/avanzar`) y el cron llaman a la **misma** función; una transacción por avance; `pg_advisory_xact_lock` serializa; la clave de idempotencia evita duplicados incluso si Railway reintenta; el estado `TERMINAL` congela la simulación; `interno.verdad_simulacion` no se escribe desde aquí.

Reglas verificables:

- Después de la rebanada de búsqueda, las unidades son: sobre/error único, estado de equipaje, Copiloto, alertas y detalle, avance de simulación + cron, snapshot OpenAPI, riesgo SVM opcional.
- Cada unidad es una rama revisable que deja el servicio arrancable y las pruebas de paridad en verde; ninguna unidad posterior reescribe la anterior.
- El avance de simulación tiene **una sola** función SQL para manual y cron.
- Referencias a cuadernos permitidas (solo lectura, versión sin credenciales):

| Cuaderno | Uso permitido | Unidad |
|---|---|---|
| `notebooks/LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` | Reproducir BFS/DFS/Dijkstra/A* y la heurística | T06, T16 |
| `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb` | Segmentos de respuesta, TF-IDF documental, guardas de canal | T12 |
| `notebooks/LATAM_Equipaje_Modelo_Predictivo.ipynb` | Partición temporal, SVM RBF `C=0.1`, umbral por F2 | T16 |
| `notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb` | Solo contexto retrospectivo; **no** es insumo de estas unidades | — |
| `notebooks/00_generar_datasets` | Entender semilla y generación; no se re-ejecuta en el servicio | T04 |

### S9 · Exclusiones y límites de este ODD

**Cita normativa (`AGENT.md` §1.3):**

> - `notebooks/LATAM_Equipaje_Sistema_Multiagente_con_api_key.ipynb`: contiene credenciales de trabajo. Se usa `…Sistema_Multiagente.ipynb`.

**Cita normativa (`AGENT.md` §2):**

> `verdad_simulacion.csv` nunca se consulta desde el API ni se usa como predictor.

Reglas verificables:

- Prohibido leer, ejecutar, importar o commitear el cuaderno con `api_key`, `.pi/mcp.json`, `.env`, secretos, tokens o keystores; en este ODD esos archivos solo se nombran como rutas excluidas.
- `notebooks/verdad_simulacion.csv` y `datasets/derivados/` no son insumo de API: las etiquetas viven en `interno`.
- Este ODD no autoriza despliegues, migraciones contra una base viva, credenciales, git ni edición de `datasets/`, `notebooks/` o `AGENT.md`.
- Toda credencial futura vive en Railway/Vercel, nunca en el repo, en un cuaderno ni en este archivo.

### S10 · Operación viva: generador con ventana real, cupos de alerta y semilla intacta

**Cita normativa (`AGENT.md` §7.4, generador vivo):**

> **Generador vivo (`010_generador.sql`).** `public.avanzar_simulacion_generador(...)` es la única ruta de generación: delega el reloj en `public.avanzar_simulacion` (cerrojo, idempotencia, `TERMINAL`) y materializa operaciones nuevas en una ventana anclada al reloj real desde el despliegue, sin backfill de la semilla congelada. Antes de crear un caso y su alerta comprueba dos cupos sobre las alertas **generadas** abiertas: como mucho 3 `ALTA` y 6 `ALTA+MEDIA`; las alertas de la semilla no consumen cupo. Las filas generadas se marcan `origen_generacion = GENERADOR` y usan identificadores reservados que llevan la franja temporal (`VUE-9…`, `BAG-9…`, `EVT-9…`, `INC-9…`, `CAS-9…`, `ALT-9…`), sin cruzarse con los rangos de la semilla. Una llamada materializa como mucho 24 h (288 franjas de 5 minutos): si la ventana viva quedó más atrás, avanza el reloj hasta el límite real y registra el tramo en `public.generador_ventana_omitida` (`motivo = 'ATRASO_MAYOR_A_24H'`), sin iterar sin cota ni descartar el hueco en silencio. El manual y el cron llaman a esta misma función, y `api/datos/GENERADOR.md` es su contrato operativo.

**Cita de la decisión de producto registrada (`L3`):**

> ventana real desde el despliegue; tope de 3 alertas `ALTA` y 6 en total; ritmo calibrado con la semilla

**Cita de la unidad que la implementa (`api/datos/GENERADOR.md` §4 y §7, texto exacto):**

> | Ancla | La **primera** llamada fija `ancla_utc = reloj_utc =` límite de 5 minutos de `now()` (o de `p_ahora_utc`). No hay backfill: la ventana empieza en el despliegue. |

> | Cupo | Máximo |
> |---|---|
> | Alertas `ALTA` abiertas | **3** |
> | Alertas `ALTA` + `MEDIA` abiertas | **6** |

Reglas verificables:

- La generación vive en **una sola** función, `public.avanzar_simulacion_generador`; el avance manual y el cron la usan y delegan el reloj de demostración en `public.avanzar_simulacion`. Ninguna otra función inserta filas.
- La ventana viva se ancla al **reloj real desde el despliegue** (`ancla_utc` en la primera llamada), no a la semilla ni a `verdad_simulacion`; no hay backfill, la rejilla es de 5 minutos y el tope por llamada es de 288 franjas (24 h), con el tramo omitido registrado en `generador_ventana_omitida`.
- Los cupos son **globales**: nunca más de 3 alertas `ALTA` abiertas ni más de 6 `ALTA`+`MEDIA` abiertas en ningún instante; con el cupo lleno no se crea la alerta ni su caso, y la incidencia ya registrada se resuelve igual en el barrido.
- Todo se deriva de `hashtext` con la semilla constante `latam-generador-2026`, **nunca** `random()`: mismas franjas, mismas filas. Tasas calibradas sobre la semilla: incidente 3,2 % (semilla 3,18 %), alerta 13,9 % de las incidencias y `ALTA` en el 40 %.
- Las 30 alertas de la semilla son historia congelada (`origen_generacion = 'SEMILLA'`): no consumen cupo, no se re-datan y no se regeneran; `datasets/` sigue siendo de solo lectura.
- Los identificadores generados usan el prefijo `9`; los `CHECK` de formato se **amplían** solo para `origen_generacion = 'GENERADOR'` y nunca se restringen los de `SEMILLA`.
- `AGENT.md` §7.4 documenta la unidad: el reloj, el cerrojo, la idempotencia y `TERMINAL` siguen siendo los de `avanzar_simulacion`, que no inserta filas.

### S11 · Evaluación por capas con compuerta de invariantes

**Cita normativa (`AGENT.md` §12, controles que la compuerta agrega):**

> | Permisos | Prueba por rol × ruta con JWT de prueba (401/403 esperados). |
> | Idempotencia | Dos `POST` con la misma `Idempotency-Key` ⇒ mismo `datos`, `idempotente: true`, sin filas nuevas. |
> | Cron = manual | Dos llamadas a `avanzar_simulacion` con distinto `p_origen` producen el mismo efecto; terminal es no-op. |

**Cita normativa (`AGENT.md` §6.2, guarda que la compuerta fija como invariante duro):**

> | Términos internos (`puntaje`, `riesgo`, `predicción`, `rampa`, `ruta operativa`) | `FUERA_DE_ALCANCE` con mensaje de canal de pasajeros, sin cita |

**Cita de la unidad que la implementa (`api/datos/EVALUACION.md` §1):**

> Las pruebas unitarias fijan cada regla por separado; el arnés responde otra pregunta: *¿el servicio, tal como está hoy, sigue cumpliendo los invariantes duros y la calidad declarada sobre un conjunto de casos?*

Reglas verificables:

- Dos capas: `pura` (servicios puros ya commiteados sobre los CSV de `datasets/`, sin base de datos, red ni dependencias del servicio) y `http` (la app real de FastAPI, el JWT sintético de las claves efímeras y un Postgres 16 desechable en Docker local, sin descargas).
- Los conjuntos son declarativos y versionados: `api/evaluacion/casos.csv` (dorado) y `api/evaluacion/ataques.csv` (adversarial, todos invariantes duros). Un caso omitido nunca cuenta como verde.
- La compuerta distingue tres desenlaces y no confunde «se desvió» con «no pudo mirar»: `0` invariantes al 100 % y calidad en umbral; `1` algún invariante o umbral falló, con caso, campo, esperado y observado; `2` la evaluación no se pudo hacer (falta Docker, imagen, dependencia, dato de solo lectura o esquema), con mensaje saneado y **sin marcador**.
- La capa `http` **reutiliza** el soporte ya commiteado de `api/pruebas/` en lugar de copiarlo, abre cada contenedor `--rm` con el puerto solo en loopback, lo detiene al terminar y no escribe el árbol de trabajo.
- Las guardas de canal se prueban con evasiones reales (homóglifos, espacios de ancho cero, mayúsculas, sinónimos) y se aplican antes del proveedor externo.

### S12 · Decisión humana auditada: el punto final de una ruta lo confirma una persona

**Cita normativa (`AGENT.md` §2, reglas de dominio):**

> | El punto final de una ruta A* lo confirma una persona. | Responsabilidad operativa. |

**Cita normativa (`AGENT.md` §5.4, aviso del detalle de alerta):**

> "mensaje": "El último paso es un destino de verificación; la confirmación corresponde al personal de rampa."

**Cita normativa (`AGENT.md` §5.6, decisión humana):**

> Decisión humana de la alerta (`011_decision_alerta.sql`): el `POST` la registra y el `GET` lee su auditoría. Ambos publican `meta.recurso = rampa.decision` y `meta.corte_utc: null`: el instante que informa el registro es `datos.decidido_en`, fijado por el servidor.

> | Estado de la alerta | `CONFIRMADA → CONFIRMADA`, `RECHAZADA → RECHAZADA` y `ESCALADA → EN_REVISION`. La fila de auditoría manda sobre el estado: una alerta ya decidida no admite otra decisión. |
> | Auditoría | `public.decision_alerta` es **solo anexado** (sin `UPDATE` ni `DELETE`, `unique (alerta_id)`) y guarda lo que el operador vio al decidir: minutos y pasos de la ruta A*, si se mostró `riesgo` y su puntaje, el motivo y `decidido_en` del servidor. |

Reglas verificables:

- `POST /api/v1/rampa/alertas/{alerta_id}/decision` registra la decisión del operador: `CONFIRMADA` y `RECHAZADA` cierran la alerta y `ESCALADA` la deja en `EN_REVISION`.
- Solo `operador` con aeropuerto muta; el pasajero y el presentador no. La mutación exige `Idempotency-Key` con UUID v4, y una alerta de otro aeropuerto y una inexistente responden el mismo 404.
- La auditoría guarda el snapshot de la **ruta y el riesgo que el operador vio**, no un recálculo posterior; repetir la clave con el mismo cuerpo devuelve el mismo registro con `idempotente: true` sin volver a escribir, y con otra carga —o con la alerta ya decidida— responde `CONFLICTO_IDEMPOTENCIA`.
- La lectura de la decisión no expone el `sub` del actor ni los datos internos de idempotencia, y el sistema **nunca** confirma una ruta por su cuenta.
- El cierre de tramo (`api/app/servicios/cierre.py`) es un what-if puro sobre el grafo del Centinela: compara la ruta vigente con la que queda al cerrar arcos, reutiliza `buscar_ruta` sin reimplementarla y no persiste decisión, no escribe y no toca el grafo commiteado.

### S13 · Clasificador externo apagado por defecto

**Cita normativa (`AGENT.md` §6.2, puntos 1 y 4):**

> **Clasificador de intención opcional (OpenCode Go).** Se activa solo si `OPENCODE_GO_API_KEY` existe y el cliente lo pide.

> 4. Sin clave configurada ⇒ `modo: "ESTRUCTURADO"`. El sistema nunca falla por falta del proveedor.

**Cita normativa (`AGENT.md` §8, interruptor del clasificador):**

> | Interruptor del clasificador | `COPILOTO_CLASIFICADOR` (solo `1`, `true`, `si`/`sí`, `on` o `yes`) enciende el clasificador opcional del Copiloto (§6.2); está apagado por defecto y se lee del entorno **en cada consulta**, así el *kill switch* surte efecto sin redesplegar. Con el interruptor apagado o configuración incompleta el modo es `ESTRUCTURADO` y no se construye ningún cliente. |

**Cita de la unidad que la implementa (`api/datos/CLASIFICADOR.md` §1):**

> La unidad es **configurable y apagada por defecto**. No publica rutas nuevas, no cambia el sobre de §4.1, no cambia los códigos de error de §4.3 y no modifica la respuesta mixta de §5.2: solo decide qué valor honesto viaja en `datos.modo` y, cuando está encendida, elige una clave del catálogo cerrado con un proveedor externo.

Reglas verificables:

- Apagado por defecto: solo un valor afirmativo explícito (`1`, `true`, `si`/`sí`, `on`, `yes`) en `COPILOTO_CLASIFICADOR` lo enciende; la ausencia o cualquier otro valor lo dejan apagado.
- Faltar el interruptor, la clave, la URL base **o el modelo** deja el servicio en `ESTRUCTURADO` exactamente como hoy: no se construye cliente y no hay forma de que una configuración incompleta abra un socket.
- La configuración se lee del entorno **en cada consulta**, nunca al importar el módulo, y la clave no se registra ni aparece en `repr`.
- Solo viaja la pregunta enmascarada (`BAG-`/`ALT-`/`VUE-`/`CON-` y datos de contacto ocultos) más el catálogo cerrado (`DOC-00N`, `ESTADO`, `FUERA`); la salida del proveedor solo **elige una clave** y nunca redacta el cuerpo.
- Respuesta inválida, timeout (> 15 s por defecto) o error ⇒ `RESPALDO_ESTRUCTURADO` con TF-IDF: no cambia el sobre, ni el catálogo de errores, ni la respuesta mixta, y las guardas de canal corren **antes** del proveedor.
- La clave del proveedor vive solo en el entorno del despliegue; nunca en el repositorio, un cuaderno o la documentación.

### S14 · CORS, tope de cuerpo y `statement_timeout`

**Cita normativa (`AGENT.md` §8, filas de blindaje del servicio):**

> | CORS | Lista de orígenes permitidos en `LATAM_ORIGENES_PERMITIDOS` (separados por coma): solo orígenes `https` reciben permiso y cualquier otro valor —incluido `*`— se descarta; la lista vacía deja el servicio **sin CORS**. Cabeceras permitidas: `Authorization`, `Idempotency-Key`, `If-None-Match` y `Content-Type`; expuestas: `ETag` y `X-Traza-Id`. |
> | Tope de cuerpo | `LATAM_CUERPO_MAXIMO_BYTES` (64 KiB por defecto): un cuerpo mayor se rechaza antes de ejecutar la ruta con `PETICION_INVALIDA` (400) y `detalle {campo: cuerpo, motivo: demasiado_grande}`. |
> | `statement_timeout` | Cada conexión del pool nace con `statement_timeout` de 5 s (parámetro libpq `options`): una consulta que lo exceda se cancela en el motor y la ruta responde con el error del catálogo en vez de quedar colgada. |

**Cita operativa de la unidad (`api/datos/DESPLIEGUE.md` §1, filas exactas):**

> | 6 | `LATAM_ORIGENES_PERMITIDOS` | Sí para el front | cadena vacía | Lista separada por comas de **orígenes `https`** que pueden llamar desde el navegador (…). Los elementos que no sean origen `https` —incluido `*`— se descartan. **Lista vacía (o ausente) = sin CORS**: el servicio no responde preflight ni publica cabeceras `Access-Control-Allow-*`. Nunca se publica comodín. |

> | 7 | `LATAM_CUERPO_MAXIMO_BYTES` | No | `65536` (64 KiB) | Tope del cuerpo de una petición. Un cuerpo mayor se rechaza con el sobre único, `400 PETICION_INVALIDA` y `detalle {campo: "cuerpo", motivo: "demasiado_grande"}` antes de ejecutar la ruta y antes de abrir el pool. Un valor no entero o `<= 0` vuelve al valor por defecto. |

> El pool de Postgres fija además, en el código y no por entorno, un `statement_timeout` de **5000 ms** por sentencia/transacción (`app/db/pool.py::TIEMPO_MAXIMO_SENTENCIA_MS`). Es deliberado que no exista una variable para desactivarlo: una consulta lenta se cancela y la ruta publica el error del catálogo en lugar de dejar la petición colgada.

Reglas verificables:

- Sin orígenes permitidos no hay CORS: no se responde preflight ni se publican cabeceras `Access-Control-Allow-*`. Nunca se publica comodín y solo se aceptan orígenes `https` (host normalizado, `/` final ignorado).
- El cuerpo se rechaza **antes** de ejecutar la ruta y antes de abrir el pool, con el sobre único, `400 PETICION_INVALIDA` y `detalle {campo: "cuerpo", motivo: "demasiado_grande"}`; el valor por defecto es 64 KiB y un valor inválido vuelve al valor por defecto.
- `statement_timeout` es de 5000 ms por conexión del pool (parámetro libpq `options`, `TIEMPO_MAXIMO_SENTENCIA_MS`), vive en el código y no tiene variable para desactivarlo.
- En `produccion` se publica HSTS; `/api/v1/docs` sigue siendo pública y sin token, pero en **modo de solo consulta** (decisión humana del 2026-11-27: el contrato se consulta, la UI no ejecuta peticiones, no manda el documento a un validador remoto y no persiste credenciales) y `/api/v1/redoc` queda deshabilitada. Fuera de `produccion` la UI es interactiva, ReDoc está disponible y no hay `Strict-Transport-Security`. Las cabeceras de endurecimiento se publican tanto en éxito como en error.
- Ningún secreto, DSN ni clave del proveedor se versiona: viven solo en Railway/Vercel.

### S15 · K-Means y métricas: paridad con los cuadernos, sin puntajes por fila

**Cita normativa (`AGENT.md` §6.1):**

> **K-Means queda separado.** Es análisis retrospectivo por vuelo, no un insumo de esta ruta. El lote lo materializa en `interno.perfil_vuelo` (`013_perfil_vuelo.sql`: una fila por `vuelo_id`, solo anexado) y se sirve de solo lectura en `GET /api/v1/vuelos/{vuelo_id}/perfil` (§5.8), con el mismo sobre y un endpoint propio; nunca se calcula en el detalle de alerta ni alimenta su `riesgo`.

**Cita normativa (`AGENT.md` §5.7 y §5.8, métricas y perfil):**

> Auditoría del **último lote publicado** del modelo predictivo (`012_metricas_modelo.sql`), no una vista recalculada: el servicio no entrena ni infiere.

> | Sin datos por fila | No publica maletas, puntajes individuales, umbrales por equipaje ni marcas internas: solo agregados del lote. `puntajes_legibles` informa si hoy existe algún puntaje legible por el detalle de alerta, sin publicar ninguno. |

> Perfil **retrospectivo** del vuelo materializado por el lote K-Means en `interno.perfil_vuelo` (`013_perfil_vuelo.sql`), servido de solo lectura. Describe una operación ya terminada: **no es un puntaje de riesgo**, no predice nada y no alimenta la variante `riesgo` del detalle de alerta (§6.1).

**Cita normativa (`AGENT.md` §13, no-objetivos):**

> **No-objetivos:** operación real de LATAM, sustituir canales oficiales, autenticación de pasajeros reales con PII, tiempo real por WebSockets, exponer K-Means en línea, cambios de infraestructura, credenciales o despliegues en este cambio. Este es un piloto académico con datos simulados: no se atribuyen tasas ni métricas a la aerolínea.

**Cita de la unidad que la implementa (`api/ml/README.md`, límites de interpretación):**

> - El análisis es **retrospectivo** y **por vuelo**: describe la operación ya terminada de los vuelos simulados del piloto. No hay horizonte futuro.
> - **No es un predictor**: no clasifica equipajes ni vuelos futuros, no usa etiquetas de incidencia y no se valida contra ellas.
> - **Nunca se sirve como puntaje de riesgo**: no alimenta `riesgo`, no entra en `GET /api/v1/rampa/alertas/{id}` y no ordena la revisión del operador.

Reglas verificables:

- El lote reproduce **solo** el protocolo del cuaderno sin credenciales `notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb`, leído como JSON; nunca se ejecuta una celda ni se importa como dependencia del servicio.
- Paridad de protocolo: `StandardScaler` sobre los 200 vuelos, `KMeans(init="k-means++", n_init=50, random_state=42)`, `k_max = min(8, n - 1, filas distintas)`, `k` por silueta máxima y, en empate, el **menor** `k`; siete variables operacionales y cuatro metadatos que nunca entran al modelo.
- Salida determinista por `stdout`, una fila por vuelo; el CSV de exportación es entrada de un cargador posterior y el lote **nunca** escribe dentro de `datasets/`, no crea directorios y no sobrescribe sin `--forzar`.
- **No hay puntajes por fila.** El perfil describe un vuelo ya operado (grupo, etiqueta del centroide, silueta y protocolo): no es un predictor, no clasifica equipajes ni vuelos futuros y no alimenta `riesgo`.
- Si el perfil se sirve, es en el endpoint propio `GET /api/v1/vuelos/{vuelo_id}/perfil` con el mismo sobre y solo lectura del lote publicado (`AGENT.md` §5.8); nunca se calcula en el detalle de alerta ni alimenta su `riesgo`.
- Las métricas (`GET /api/v1/modelo/metricas`) son del **último lote publicado** del SVM: modelo, versión, umbral, partición temporal, filas de entrenamiento/validación/prueba, F2 y AP de validación, puntajes publicados, evidencias observadas y si los puntajes son legibles. Son agregados del lote, **no** puntajes individuales por fila.
- El SVM sigue siendo interno y orientativo: `riesgo` es una variante discriminada, el catálogo de pasajeros no lo expone y no se atribuyen tasas ni métricas a la aerolínea.

---

## Tasks

Rutas de ejecución delegables (`route`) y título de commit convencional (`AGENT.md` §10). La tabla conserva el título planificado de `S1` y añade, por unidad, su estado y la evidencia verificada; una unidad abierta mantiene el título pendiente y no se cierra hasta su revisión independiente.

| ID | S# | Unidad | Ruta de ejecución | Commit planificado (`AGENT.md` §10) | Estado y evidencia verificada |
|---|---|---|---|---|---|
| T01 | S2 | Esqueleto del servicio: `app/main.py`, `pyproject`, `.gitignore`, estructura §3, `GET /api/v1/salud` | `backend-scaffold` | `build(api): inicializa el servicio local de la api` | **Cerrada** · `e8ffe7f` `feat(api): publica el contrato tipado de salud y errores` |
| T02 | S4 | `api/migraciones/001_esquema.sql` con `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`, **`caso_busqueda`**, `lote_importacion`, `interno` | `backend-db` | `feat(db): agrega el esquema local con caso_busqueda` | **Cerrada** · `075bf98` `feat(db): agrega el esquema del piloto y protege sus conexiones`; `001_esquema.sql` crea las ocho tablas del corte con `caso_busqueda` y su índice por aeropuerto/fecha (`S4`) |
| T03 | S5 | `api/migraciones/002_rls.sql` + políticas por rol + pruebas de permisos | `backend-db` | `feat(db): activa rls por rol sobre las tablas de public` | **Cerrada (capa SQL)** · `2adfa2c` `feat(db): limita el acceso a la actividad local al corte`; `002_rls.sql` + `api/pruebas/permisos/`, 64/64 y rechequeo independiente; las expectativas 401/403 por ruta quedan en `T07`/`T08`/`T11` |
| T04 | S6 | Importador idempotente `api/datos/importar.py` (`--seco`, `--verificar`, `lote_importacion`, hash canónico sin BOM) para `base/` y `busqueda/` | `backend-datos` | `feat(datos): agrega importador idempotente de los csv semilla` | **Cerrada** · `9f764d0` `feat(datos): importa los siete archivos sin duplicar filas` |
| T05 | S6 | Pruebas de paridad: 200 / 10 000 / 58 545 / 318 / 14 / 32 / 30, con `--verificar` | `backend-datos` | `test(paridad): compara los conteos importados con los csv semilla` | **Cerrada** · `6ccd9b5` `test(datos): verifica la distribución histórica de la semilla`; 14/14 y pase independiente |
| T06 | S7 | Centinela A* sobre `nodos.csv` + `conexiones.csv` (heurística, desempate, validación de aristas, `SIN_RUTA_INTERNA`) | `backend-centinela` | `feat(centinela): calcula rutas a estrella sobre el grafo de busqueda` | **Cerrada** · `c155e05` `feat(centinela): calcula rutas a estrella sobre el grafo de búsqueda` |
| T07 | S7 | `GET /api/v1/rampa/alertas?airport=` sobre `caso_busqueda`/`alerta`, orden estable, sobre único | `backend-api` | `feat(rampa): agrega listado de alertas por aeropuerto` | **En curso** · primer corte `003_alerta.sql`, aún sin commit y ausente de este árbol de trabajo; aquí quedan las expectativas 401/403 de la ruta |
| T08 | S7 | `GET /api/v1/rampa/alertas/{id}` con `ruta` A* y `riesgo` en variante `disponible: false` (motivo) | `backend-api` | `feat(rampa): agrega el detalle de alerta con la ruta a estrella` | **Pendiente** · sin commit |
| T09 | S6·S7 | Fixtures de paridad por ruta en `api/pruebas/paridad/fixtures.json` + `BAG-000040` al corte `2026-07-01T17:36:00Z` | `backend-datos` | `test(paridad): fija las respuestas esperadas por ruta en fixtures` | **Cerrada** · `6482145` `test(paridad): fija el estado histórico del equipaje al corte`; `fixtures.json` fija `BAG-000040` en `2026-07-01T17:36:00Z` |
| T10 | S3 | `app/contrato/{sobre,errores,modelos}.py`: `Sobre[T]`, catálogo §4.3, `traza_id`, `ETag`/`304`, `Idempotency-Key` | `backend-contrato` | `feat(api): agrega el sobre unico de respuesta y el error unico` | **En curso (no cerrada)** · parcial `d621057` `feat(api): revalida respuestas privadas sin reenviar el historial` (`api/app/contrato/cache.py`, `ETag`/`304`); `sobre.py`, `errores.py` y `modelos.py` ya están en el árbol desde `e8ffe7f` |
| T11 | S3 | `GET /api/v1/equipajes/{codigo}/estado` con corte `min(corte_solicitado, now())`, solo `CONFIRMADO`, historial ≤ 20 | `backend-api` | `feat(api): agrega estado de equipaje por código` | **Pendiente** · sin commit |
| T12 | S8 | `POST /api/v1/copiloto/consultas`: respuesta mixta por segmentos, TF-IDF `char_wb (3,5)` umbral 0.24/margen 0.06, guardas de canal | `backend-copiloto` | `feat(copiloto): agrega respuesta mixta con citas documentales` | **En curso (no cerrada)** · parcial `4a21090` `feat(copiloto): recupera procedimientos con cita documental` (`api/app/servicios/documentos.py`); la respuesta mixta por segmentos y las guardas de canal siguen en esta unidad |
| T13 | S8 | `public.avanzar_simulacion(...)` + `POST /api/v1/simulacion/avanzar` (advisory lock, idempotencia, terminal) | `backend-simulacion` | `feat(simulacion): agrega el avance idempotente de la simulacion` | **Pendiente** · sin commit |
| T14 | S8 | `api/migraciones/NNN_cron.sql`: `pg_cron` llamando a la **misma** función, sin lógica duplicada | `backend-simulacion` | `feat(cron): agenda el avance de simulacion con la misma funcion` | **Pendiente** · el número de la migración seguirá a sus prerrequisitos (`T07` inicia `003_alerta.sql`); no se promete `003` para el cron |
| T15 | S2·S3 | Snapshot de `/api/v1/openapi.json` contra las cinco rutas y los tipos derivados | `backend-contrato` | `test(contrato): fija el snapshot de openapi de la api v1` | **Pendiente** · sin commit |
| T16 | S7 | `puntaje_riesgo` + variante `disponible: true` con regla de disponibilidad al corte (SVM RBF `C=0.1`, umbral por F2) | `backend-centinela` | `feat(centinela): agrega el puntaje de riesgo opcional al corte` | **Pendiente** · sin commit |
| T17 | S8·S11 | Barrido global de las suites del backend antes de la rebanada 3 (paridad, contrato, permisos, simulación/cron, guardas de canal) | `backend-verificacion` | — (verificación: sin commit) | **Cerrada** · sin commit · no deja artefacto ni cambia código o contrato; la evidencia se registra en `L3` |
| T18 | S10 | `api/migraciones/010_generador.sql` (operación viva, ventana real, cupos 3/6, semilla intacta) y su cableado en el avance manual y en el cron | `backend-generador` | `feat(db): genera operación viva con topes y semilla intacta` | **Cerrada** · `3d4aed9` `feat(db): genera operación viva con topes y semilla intacta`; `f0bed0b` `feat(simulacion): conecta el generador al avance y al cron` · el manual y el cron llaman a `avanzar_simulacion_generador`, que delega el reloj en `004` y no toca la semilla |
| T19 | S11 | Arnés de evaluación por capas con compuerta (`api/evaluacion/`, `casos.csv`, `ataques.csv`) y guardas de canal resistentes a evasiones | `backend-evaluacion` | `test(agentes): agrega el arnés de evaluación con compuerta` | **Cerrada** · `e2e1940` `test(agentes): agrega el arnés de evaluación con compuerta`; `04c9954` `fix(copiloto): resiste evasiones en las guardas de canal` · compuerta con `exit 0/1/2` y capas `pura`/`http` |
| T20 | S12 | `POST`/`GET /api/v1/rampa/alertas/{alerta_id}/decision` con auditoría de la ruta y el riesgo mostrados | `backend-rampa` | `feat(rampa): registra la decisión humana de cada alerta` | **Cerrada** · `bb06b8a` `feat(rampa): registra la decisión humana de cada alerta` · `011_decision_alerta.sql`, idempotencia por UUID v4 y snapshot de lo mostrado |
| T21 | S12 | `api/app/servicios/cierre.py`: what-if del cierre de un tramo sobre el grafo del Centinela, sin decidir ni persistir | `backend-centinela` | `feat(centinela): simula el cierre de un tramo sin decidir` | **Cerrada** · `7b25013` `feat(centinela): simula el cierre de un tramo sin decidir` · reutiliza `buscar_ruta` del Centinela, no reimplementa la heurística y no escribe |
| T22 | S13 | Clasificador externo del Copiloto cableado y apagado por defecto (`api/app/servicios/clasificador.py`) | `backend-copiloto` | `feat(copiloto): integra el clasificador externo apagado por defecto` | **Cerrada** · `04a8e11` `feat(copiloto): integra el clasificador externo apagado por defecto` · sin variables el servicio queda en `ESTRUCTURADO` y no construye cliente |
| T23 | S14 | CORS, tope de cuerpo y `statement_timeout` (`api/app/http_config.py`, `api/app/db/pool.py`) + `api/datos/DESPLIEGUE.md` | `backend-api` | `feat(api): habilita cors y blinda el servicio por defecto` | **Cerrada** · `ea23da5` `feat(api): habilita cors y blinda el servicio por defecto` · sin orígenes no hay CORS, cuerpo > 64 KiB rechazado antes del pool y sentencia cortada a 5000 ms |
| T24 | S15 | Lote K-Means retrospectivo por vuelo (`api/ml/kmeans.py`) con el protocolo del cuaderno | `backend-ml` | `feat(ml): perfila vuelos con k-medias elegido por silueta` | **Cerrada** · `08afe9e` `feat(ml): perfila vuelos con k-medias elegido por silueta` · informe determinista (`k = 2`, silueta `0.260758`) y exportación opcional fuera de la base |
| T25 | S15 | `GET /api/v1/modelo/metricas` sobre el último lote publicado (`012_metricas_modelo.sql`) | `backend-modelo` | `feat(modelo): expone las métricas del último lote publicado` | **Cerrada** · `15a65ec` `feat(modelo): expone las métricas del último lote publicado` · métricas agregadas del lote (F2/AP, filas y conteos), no puntajes por fila |
| T26 | S15 | `GET /api/v1/vuelos/{vuelo_id}/perfil` + `013_perfil_vuelo.sql` + `api/ml/cargar_perfiles.py`: perfil retrospectivo del lote | `backend-vuelos` | `feat(vuelos): publica el perfil retrospectivo de cada vuelo` | **Cerrada** · `13399cf` `feat(vuelos): publica el perfil retrospectivo de cada vuelo` · endpoint propio con el mismo sobre (§5.8), sin tocar las cinco rutas del corte |
| T27 | S9·S14 | Preparación del despliegue y arranque de la infraestructura: `env.example`, la sección de despliegue de `api/datos/DESPLIEGUE.md`, la imagen determinista con `.dockerignore`, el runbook de Supabase y el proyecto en Railway | `backend-despliegue` | `docs(api): agrega la plantilla de variables de entorno`; `build(api): prepara la imagen determinista para railway`; `docs(datos): agrega el runbook de aplicación en supabase` | **En curso (no cerrada)** · `1b15c5f` `docs(api): agrega la plantilla de variables de entorno` (`env.example` y la sección de despliegue de `api/datos/DESPLIEGUE.md`); `a021550` `build(api): prepara la imagen determinista para railway` (`api/Dockerfile` determinista, `.dockerignore` y `DESPLIEGUE.md`); `39694ff` `docs(datos): agrega el runbook de aplicación en supabase` (`api/datos/APLICACION.md`) · infraestructura: proyecto `latam-equipaje-api` con un servicio `api` que construye desde `api/Dockerfile` y declara healthcheck en `/api/v1/salud`, con cuatro variables **no secretas** (`ENTORNO`, `SUPABASE_JWT_AUD`, `LATAM_CUERPO_MAXIMO_BYTES`, `COPILOTO_CLASIFICADOR`); primer despliegue **en curso** · `DATABASE_URL`, `SUPABASE_URL` y `LATAM_ORIGENES_PERMITIDOS` siguen pendientes del humano · no se declara el despliegue exitoso ni se declaran migraciones aplicadas |
| T28 | S8 | Aprovisionamiento de las identidades de la demostración: `api/datos/usuarios.py`, `api/datos/titulares.py`, `api/datos/USUARIOS.md`, `api/pruebas/usuarios/` y `api/pruebas/asignacion_db/test_usuarios_registro.py` (rol y aeropuerto solo en `app_metadata`, contraseña leída del entorno, `--sembrar` idempotente) | `backend-datos` | `feat(datos): administra las cuentas simuladas del piloto` | **En curso (no cerrada)** · `e6bcf24` `feat(datos): administra las cuentas simuladas del piloto` (`usuarios.py`, `titulares.py`, `USUARIOS.md` y `test_usuarios.py`; habla con el Auth Admin API y nunca escribe `user_metadata`); `83a6f88` `chore(datos): usa correos plausibles en las cuentas demo` (los mismos archivos, sin cambiar el contrato) · el alcance real suma `api/pruebas/asignacion_db/test_usuarios_registro.py`, que entrega `1713bea` desde `T30`; el cierre queda para su revisión independiente |
| T30 | S8 | Registro de operadores y reparto de alertas: `api/migraciones/014_operador_asignacion.sql` (`public.operador`, `alerta.asignada_a`/`asignada_en`, `registrar_operador(uuid, text, boolean)`, `asignar_alertas(integer)`, `activar_cron_asignacion()`) y las pruebas de `api/pruebas/asignacion_db/` | `backend-rampa` | `feat(rampa): reparte las alertas entre los operarios del aeropuerto` | **En curso (no cerrada)** · `1713bea` `feat(rampa): reparte las alertas entre los operarios del aeropuerto` (`014_operador_asignacion.sql`, `api/pruebas/asignacion_db/{pg_local,test_asignacion,test_usuarios_registro}.py`, más el registro de operadores en `usuarios.py` y `USUARIOS.md`) · `014` reutiliza `public.cron_identidad_confiable(text)` de `008` y no agenda nada al aplicarse; el cierre queda para su revisión independiente |
| T31 | S8 | Detector de alertas derivado del flujo de eventos: `api/migraciones/015_detector_alertas.sql` (reemplaza la decisión del generador por `detectar_alertas()` con cupos 3/6 y deduplicación) y su contrato operativo en `api/datos/DETECTOR.md` | `backend-rampa` | `feat(rampa): deriva las alertas del flujo de eventos` | **En curso (no cerrada)** · `eea379e` `feat(rampa): deriva las alertas del flujo de eventos` (`015_detector_alertas.sql`, `api/datos/DETECTOR.md`, `api/pruebas/detector_db/` y el ajuste de `aplicar_esquema.sh`, `APLICACION.md` y `CRON.md`) · una alerta pasa a ser una afirmación sobre el flujo de eventos y `010_generador.sql` deja de decidirla; el cierre queda para su revisión independiente |
| T32 | S3 | `motivo` y `antiguedad_min` del detalle de alerta: `api/app/db/rampa.py`, `api/app/servicios/rampa.py` y `api/app/contrato/rampa.py`, derivados del registro en la misma sentencia del detalle | `backend-rampa` | `feat(rampa): explica el motivo y la antigüedad de cada alerta` | **En curso (no cerrada)** · `55a5bf9` `feat(rampa): explica el motivo y la antigüedad de cada alerta` (`db/rampa.py`, `servicios/rampa.py`, `contrato/rampa.py`, `api/pruebas/rampa_http/`, `rampa/test_detalle.py` y el snapshot de OpenAPI) · el listado **no** gana consultas ni columnas por esta unidad; el cierre queda para su revisión independiente |
| T33 | S7·S3 | Panel agregado de decisión y vigilancia del modelo: `api/app/servicios/panel.py` y sus pruebas de comportamiento en `api/pruebas/panel/` | `backend-panel` | `feat(panel): calcula decisión y vigilancia del modelo` | **En curso (no cerrada)** · `6ce37f5` `feat(panel): calcula decisión y vigilancia del modelo` (`api/app/servicios/panel.py` y `api/pruebas/panel/test_panel.py`) · agregados sobre la decisión humana y la publicación del modelo, sin puntajes por fila; el cierre queda para su revisión independiente |
| T35 | S6.2 | El canal de pasajeros nombra la zona de su última lectura: `api/migraciones/016_nombre_zona.sql` (`seguridad.nombre_zona(text,text)`, `security definer`) cableada en `api/app/db/copiloto.py` y `api/app/servicios/copiloto_estado.py` | `backend-copiloto` | `feat(copiloto): habla en lenguaje llano y nombra la zona` | **En curso (no cerrada)** · `09ea821` `feat(copiloto): habla en lenguaje llano y nombra la zona`: el **mismo** commit agrega `016_nombre_zona.sql` y cablea `seguridad.nombre_zona` en `api/app/db/copiloto.py` (con `copiloto_estado.py`, sus pruebas y `AGENT.md` §5.2/§8) · `016` **ya está aplicada** en la base del piloto (MCP `supabase_latam`, proyecto `imzycpoeuxbzpshjxgqm`, 2026-11-27, script completo en una sola transacción): `seguridad.nombre_zona(text,text)` existe con `security definer`, owner `postgres` y ACL `{postgres=X/postgres,api_app=X/postgres}` (`public` revocado), `api_app` con `EXECUTE` y `USAGE` sobre `seguridad`; con claims `app_metadata.rol=presentador` el par real (`BAG-000001`, `SCL01`) devuelve `Recepción` (= `public.nodo.nombre_zona`) y `LIM02` —fuera de las lecturas confirmadas del equipaje— devuelve `NULL`, igual que nodo o equipaje inexistente y sesión sin claims; el cierre queda para su revisión independiente |
| T36 | S6.2 | Orquestador explícito de los cinco pasos del Copiloto: `api/app/servicios/orquestador.py` cableado en `api/app/routers/copiloto.py` y su contrato en `api/datos/ORQUESTACION.md` | `backend-copiloto` | `feat(copiloto): explicita el orquestador de cinco pasos` | **En curso (no cerrada)** · `3535eb6` `feat(copiloto): explicita el orquestador de cinco pasos` (`api/app/servicios/orquestador.py`, `api/app/routers/copiloto.py`, `api/datos/ORQUESTACION.md` y `api/pruebas/copiloto/test_orquestador.py`) · los pasos de §5.2/§6.2 quedan en una sola ruta y el router deja de encadenarlos; el cierre queda para su revisión independiente |
| T37 | S6.2·S9·S14 | Alinear la cadena de migraciones con `016`: `api/datos/APLICACION.md` (§2 tabla de archivos, §2.1 comandos, §2.2 consulta de verificación y §7 de «15» a «16»), `api/datos/aplicar_esquema.sh` (arreglo del orden y bloque de verificación) y `api/datos/DESPLIEGUE.md` §2 (agregar `014`, `015` y `016`) | `backend-despliegue` | `docs(datos): alinea la cadena de migraciones con la 016` | **Cerrada** · `782520c` `docs(datos): alinea el runbook con las 16 migraciones y las cuentas del piloto` · `api/datos/aplicar_esquema.sh` arma el orden con `016_nombre_zona` **incondicional al final** (ya no depende de que el archivo exista, como `015`) y su bloque de verificación comprueba la existencia de `seguridad.nombre_zona(text,text)` y su ACL: `EXECUTE` de `api_app` y revocado a `public`; `api/datos/APLICACION.md` lleva las **16** en §2 (tabla de archivos y prerrequisitos de `016`), §2.1 (comandos de `psql`), §2.2 (consulta de verificación) y §7 («los 16»); `api/datos/DESPLIEGUE.md` §2 suma `014`, `015` y `016` |
| T38 | S8 | Runbook de identidades del piloto: `api/datos/APLICACION.md` (§5.0 sin receta manual de panel, paso de aprovisionamiento con `usuarios.py --sembrar` y `titulares.py`, checklist de §5.8 y puntero de reversión en §6), `api/datos/USUARIOS.md` (`python` → `api/.venv/bin/python`) y el contrato de variables en `env.example` + `api/datos/DESPLIEGUE.md` §1 | `backend-despliegue` | `docs(datos): documenta el runbook de identidades del piloto` | **Cerrada** · `782520c` `docs(datos): alinea el runbook con las 16 migraciones y las cuentas del piloto` · `api/datos/APLICACION.md` §5.0 deja de recetar el alta a mano en el panel, §3.5 es el paso de aprovisionamiento con `usuarios.py --sembrar` y `titulares.py`, §5.8 suma el checklist 12–14 (cuentas sembradas, titular asignado y un token por cuenta) y §6 apunta la reversión de identidades a `USUARIOS.md` §5; `api/datos/USUARIOS.md` invoca `api/.venv/bin/python`; `env.example` y `api/datos/DESPLIEGUE.md` §1 declaran sin valores `APLICAR_DSN`, `SUPABASE_SERVICE_KEY`, `LATAM_CLAVE_DEMO` y `TITULAR_DSN` · la base del piloto sigue con `auth.users` vacío (0 cuentas) y 0 de 10.112 filas de `public.equipaje` con `pasajero_id`, así que el canal pasajero (§5.2) todavía no es ejercitable allí; eso último espera decisión humana y no lo entrega esta unidad |

Orden de delegación: rebanada 1 = `T01…T09` (esquema con `caso_busqueda`, RLS, importador/paridad, A*, alertas); rebanada 2 = `T10…T16` (contrato, estado, Copiloto, simulación/cron, riesgo); rebanada 3 = `T17…T26` (generador vivo, arnés de evaluación, decisión humana, blindaje del servicio y paridad con los cuadernos). Cada tarea se delega con superficie de edición exacta y su comando de verificación; ninguna incluye despliegue, base viva ni git.

Definición de terminado por tarea (aplicable a todas):

- Prueba de comportamiento en rojo antes de implementar, verde después, y una prueba que conserva el comportamiento previo del código tocado.
- `AGENT.md` §12/§14 satisfechos en lo que aplique a la unidad; sin secretos, sin cuaderno con credenciales, sin `verdad_simulacion` en el API.

---

## Log

### L1 · 2026-11-26 · Apertura del ODD (seguimiento, sin ejecución)

Apertura del ODD de construcción del backend local con `AGENT.md` como norma y `datasets/busqueda/` como primera rebanada. Verificado en el árbol de trabajo: no hay repositorio Git (`git status` → *no es un repositorio git*), no existe `api/`, y `datasets/busqueda/` contiene 14 nodos, 32 conexiones (todas `disponible = True`) y 30 casos (20 `SCL` / 10 `LIM`), coherente con `AGENT.md` §1.1 y §7.3. Se documentaron `S1…S9` y `T01…T16` sin ejecutar tareas: no hubo despliegues, ni conexión a base viva, ni operaciones git, ni edición de fuentes, `datasets/` o `notebooks/`. Los tres cuadernos con credenciales y el resto de exclusiones de `AGENT.md` §1.3 se citan solo como rutas y no se leyeron. Turno del usuario que abre el ciclo:

> «Bien si ya tenemos todo listo ahora si comienza a delegar el proyecrto para que se construya ya tienes las referencias del codigo python de los google colabs»

### L2 · 2026-11-26 · Evidencia de commits verificados de la rebanada 1

Se registra en el seguimiento la evidencia de las unidades ya ejecutadas de `T01…T09`, sin cerrar las que siguen en curso ni adelantar las pendientes. Comprobación de esta unidad de seguimiento: cada SHA y su asunto se verificaron en el historial del repositorio del árbol de trabajo, y se comprobó el contenido de `001_esquema.sql`, `002_rls.sql`, `api/pruebas/paridad/fixtures.json` y `api/pruebas/importacion/`; los conteos de pruebas provienen de la revisión independiente y no se re-ejecutaron aquí (arrancan Postgres local).

Commits verificados:

- `e8ffe7f` · `feat(api): publica el contrato tipado de salud y errores` · `T01` (`S2`): esqueleto del servicio, `api/app/main.py`, `api/app/routers/salud.py` (`GET /api/v1/salud`), `pyproject`, `.gitignore` y la norma `AGENT.md`; incluye además la base del contrato (`sobre.py`, `errores.py`, `modelos.py`) que `T10` conserva en curso.
- `075bf98` · `feat(db): agrega el esquema del piloto y protege sus conexiones` · `T02` (`S4`): `001_esquema.sql` crea `vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `nodo`, `conexion`, `caso_busqueda`, `lote_importacion` y el esquema `interno`, con el índice `caso_busqueda (aeropuerto, fecha_alerta_utc desc)`.
- `2adfa2c` · `feat(db): limita el acceso a la actividad local al corte` · `T03` (`S5`, capa SQL): `002_rls.sql` sobre las tablas de `public` + `api/pruebas/permisos/`; 64/64 y rechequeo independiente. La verificación 401/403 por ruta permanece en las unidades de ruta.
- `9f764d0` · `feat(datos): importa los siete archivos sin duplicar filas` · `T04` (`S6`): `api/datos/importar.py` con `--seco`/`--verificar`, `lote_importacion` y hash canónico sin BOM.
- `6ccd9b5` · `test(datos): verifica la distribución histórica de la semilla` · `T05` (`S6`): 14/14 y pase independiente.
- `c155e05` · `feat(centinela): calcula rutas a estrella sobre el grafo de búsqueda` · `T06` (`S7`): `api/app/servicios/centinela.py` y `api/pruebas/centinela/`.
- `6482145` · `test(paridad): fija el estado histórico del equipaje al corte` · `T09` (`S6·S7`): `api/pruebas/paridad/fixtures.json` con `BAG-000040` al corte `2026-07-01T17:36:00Z`.

Unidades en curso, sin cerrar:

- `T07` inició su primer corte con `003_alerta.sql`, todavía sin commit y ausente de este árbol de trabajo; por eso el número de la migración de `T14` seguirá a sus prerrequisitos y no se promete `003` para el cron.
- `T10` parcial: `d621057` · `feat(api): revalida respuestas privadas sin reenviar el historial` (`api/app/contrato/cache.py`, `ETag`/`304`).
- `T12` parcial: `4a21090` · `feat(copiloto): recupera procedimientos con cita documental` (`api/app/servicios/documentos.py`).
- En el árbol hay trabajo en curso sin commit asociado a estas unidades (por ejemplo `api/app/contrato/idempotencia.py`, `api/app/seguridad/` y `api/pruebas/autenticacion/`); no se registra como evidencia cerrada.

Decisión registrada (texto verbatim), asociada a `S5` (RLS y roles: qué ve cada rol al corte):

> «Ve un equipaje si tiene escaneo o caso en su aeropuerto al corte. Ve solo incidencias cuyo último nodo confirmado sea local.»

Cierre de la unidad: solo se editó este documento de seguimiento. Verificación estructural de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): encabezado con `Estado` actualizado, `## Specs` con `S1…S9` sin cambios en su texto, `## Tasks` con las 16 filas (`T01…T16`) y su nueva columna de estado, y `## Log` con `L1` intacta más este `L2`. No hubo operaciones git, ni despliegues, ni base de datos viva, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L3 · 2026-11-26 · Rebanada 3: evidencia de `T17`–`T26`, decisiones de producto y semilla congelada

Turno del usuario que abre esta rebanada:

> «veamos algo el cron para que se usa yo quiero algo como no tenemos el sistema de LATAM airlines o su BD es que el cron vallan generadon esos datos como hace los notebools bajo criterios como solo 3 incidentes al mismo tiempo y asi y otros criterios pero que la data se mueva para simular que es un sistema o la BD esta recibiendo data»

Se registra la rebanada 3 sin reescribir `S1…S9`, `T01…T16`, `L1` ni `L2`: las specs nuevas (`S10…S15`) se añaden al final de `## Specs`, las filas nuevas al final de la tabla de `## Tasks` y el orden de delegación suma su tercera rebanada. Comprobación de esta unidad: cada SHA y su asunto se verificaron en el historial del árbol de trabajo (`git log --format='%h %ad %s'`); se inspeccionó el contenido que cada commit entrega (`api/migraciones/{010_generador,011_decision_alerta,012_metricas_modelo,013_perfil_vuelo}.sql`, `api/app/{http_config.py,db/pool.py,db/decision.py,servicios/cierre.py,servicios/clasificador.py}`, `api/ml/{kmeans.py,README.md,cargar_perfiles.py}`, `api/evaluacion/` y `api/datos/{GENERADOR,EVALUACION,CLASIFICADOR,DESPLIEGUE}.md`) y las rutas publicadas (`/api/v1/modelo/metricas`, `/api/v1/vuelos/{vuelo_id}/perfil`, `/api/v1/rampa/alertas/{alerta_id}/decision`). Las suites **no** se re-ejecutaron en esta unidad: las capas `http` arrancan un Postgres desechable y el arnés de `T19` exige Docker; lo que cada fila afirma sobre pruebas proviene de la documentación de su unidad y de la revisión independiente, no de una corrida de este registro.

Commits verificados:

- `3d4aed9` · `feat(db): genera operación viva con topes y semilla intacta` · `T18` (`S10`): `010_generador.sql`, `api/datos/GENERADOR.md` y `api/pruebas/generador_db/`; una sola función de generación que delega el reloj de demostración en `004`.
- `f0bed0b` · `feat(simulacion): conecta el generador al avance y al cron` · `T18` (`S10`): `008_cron.sql`, `api/app/db/simulacion.py`, `api/app/routers/simulacion.py` y las pruebas de cron y de avance; el manual y el cron pasan por la entrada de generación.
- `e2e1940` · `test(agentes): agrega el arnés de evaluación con compuerta` · `T19` (`S11`): `api/evaluacion/{evaluar.py,casos.csv,ataques.csv}`, sus pruebas y `EVALUACION.md`; dos capas y `exit 0/1/2` sin marcador cuando la evaluación no se pudo hacer.
- `04c9954` · `fix(copiloto): resiste evasiones en las guardas de canal` · `T19` (`S11`): guardas y respuesta mixta en `api/app/servicios/copiloto.py` con sus pruebas de canal.
- `bb06b8a` · `feat(rampa): registra la decisión humana de cada alerta` · `T20` (`S12`): `011_decision_alerta.sql`, `api/app/db/decision.py` y las rutas `POST`/`GET …/decision` con auditoría de la ruta y el riesgo mostrados.
- `7b25013` · `feat(centinela): simula el cierre de un tramo sin decidir` · `T21` (`S12`): `api/app/servicios/cierre.py` y `api/pruebas/cierre/`; what-if puro que reutiliza `buscar_ruta` y no persiste nada.
- `04a8e11` · `feat(copiloto): integra el clasificador externo apagado por defecto` · `T22` (`S13`): `api/app/servicios/clasificador.py`, su cableado en el router del Copiloto y `api/datos/CLASIFICADOR.md`.
- `ea23da5` · `feat(api): habilita cors y blinda el servicio por defecto` · `T23` (`S14`): `api/app/http_config.py`, `api/app/db/pool.py` y `api/datos/DESPLIEGUE.md`; sin orígenes no hay CORS, cuerpo > 64 KiB rechazado antes del pool y `statement_timeout` de 5000 ms.
- `08afe9e` · `feat(ml): perfila vuelos con k-medias elegido por silueta` · `T24` (`S15`): `api/ml/kmeans.py`, `api/ml/README.md` y `api/pruebas/ml/test_kmeans.py`; informe determinista (`k = 2`, silueta `0.260758`).
- `15a65ec` · `feat(modelo): expone las métricas del último lote publicado` · `T25` (`S15`): `012_metricas_modelo.sql`, `api/app/routers/modelo.py`, `api/app/contrato/modelo.py` y sus pruebas HTTP.
- `13399cf` · `feat(vuelos): publica el perfil retrospectivo de cada vuelo` · `T26` (`S15`): `013_perfil_vuelo.sql`, `api/app/routers/vuelos.py`, `api/ml/cargar_perfiles.py` y las pruebas `perfiles_http`.

Sin commit: `T17` (barrido global de las suites) no deja artefacto ni cambia código o contrato.

Decisiones de producto registradas, en el orden en que se fijaron:

1. **La ventana viva empieza en el despliegue.** El generador se ancla al reloj real de la primera llamada, sin backfill, sin re-fechar la semilla y sin leer `interno.verdad_simulacion` (`api/datos/GENERADOR.md` §4; `S10`).
2. **Tope de 3 alertas `ALTA` y 6 en total.** Los cupos son globales sobre las alertas generadas abiertas y se comprueban antes de crear el caso y su alerta; con el cupo lleno la incidencia queda registrada y se resuelve igual en el barrido (`api/datos/GENERADOR.md` §7; `S10`).
3. **Ritmo calibrado con la semilla.** Las tasas se calibran sobre la semilla y se derivan de `hashtext` con semilla constante, nunca de `random()`: incidente 3,2 % sobre el 3,18 % de la semilla, alerta 13,9 % de las incidencias y `ALTA` en el 40 % (`api/datos/GENERADOR.md` §5; `S10`).

**Decisión registrada: el clasificador externo se despacha apagado por defecto** (`S13`). Sin `COPILOTO_CLASIFICADOR` con un valor afirmativo explícito no se construye cliente alguno y el servicio responde `modo: "ESTRUCTURADO"`; faltar la clave, la URL base o el modelo deja el servicio exactamente como hoy (`AGENT.md` §6.2 punto 4; `api/datos/CLASIFICADOR.md`; `T22`).

**Commit de la semilla.** `e23f811` · `chore(datos): incorpora los datasets y cuadernos del piloto` (`S9`): incorpora `datasets/` (base, búsqueda, agentes y derivados), el diccionario `datos_diccionario_LATAM_Equipaje.xlsm` y los cuatro cuadernos de referencia sin credenciales (Algoritmos de búsqueda, Modelo predictivo, Patrones K-Means y Sistema multiagente). No se ejecutó ningún cuaderno y `datasets/` sigue siendo de solo lectura.

Divergencias y filas no reescritas:

- La norma se actualizó **durante** esta unidad: `46a457a` · `docs(agent): documenta las nueve rutas del contrato` y `546b5a4` · `docs(agent): alinea el parámetro de las rutas de rampa` añaden a `AGENT.md` el generador vivo (§7.4), el blindaje del servicio y el interruptor del clasificador (§8), la decisión humana (§5.6), las métricas (§5.7) y el perfil por vuelo (§5.8). `S10`–`S15` citan el texto de `AGENT.md` posterior a esos dos commits; este ODD no edita la norma.
- Las filas `T13`–`T16` conservan su texto registrado («Pendiente») aunque en el historial existan los commits cuyos asuntos corresponden a sus títulos planificados (`f7194e7` avance manual idempotente, `68a7111` agenda del cron, `bc40051` snapshot de OpenAPI, `8c114e3` riesgo con evidencia previa): esta unidad no las reescribe. Por la misma razón, el campo `Estado` del encabezado conserva su texto.

Cierre de la unidad: solo se editó este documento de seguimiento. Verificación estructural de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): `## Specs` con `S1…S15` (15 encabezados, `S1…S9` con su texto intacto), `## Tasks` con las 26 filas `T01…T26` (las 16 previas intactas y las 10 nuevas con sus siete columnas), la cita verbatim de `L1` presente dos veces (`S1` y `L1`) y `L1`/`L2` idénticas byte a byte a su versión registrada (4 744 bytes). No hubo operaciones git, ni despliegues, ni base de datos viva, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L4 · 2026-11-26 · Despliegue: preparación, decisiones humanas y arranque de la infraestructura

Se registra la rebanada de despliegue sin reescribir `S1…S15`, `T01…T26`, `L1`, `L2` ni `L3`: la única fila nueva es `T27` al final de `## Tasks` y esta entrada al final de `## Log`. Comprobación de esta unidad: los tres asuntos y sus SHA se verificaron en el historial del árbol de trabajo (`git log --format='%h %ad %s'`) y se inspeccionó lo que entrega cada commit (`env.example`, `api/Dockerfile`, `.dockerignore`, `api/datos/DESPLIEGUE.md`, `api/datos/APLICACION.md`).

Commits verificados:

- `1b15c5f` · `docs(api): agrega la plantilla de variables de entorno` · `T27`: `env.example` con las variables del servicio (sin valores secretos) y la sección de despliegue de `api/datos/DESPLIEGUE.md`.
- `a021550` · `build(api): prepara la imagen determinista para railway` · `T27`: `api/Dockerfile` determinista (usuario sin privilegios, puerto `8000`, healthcheck en `GET /api/v1/salud`), `.dockerignore` y la ampliación de `DESPLIEGUE.md`.
- `39694ff` · `docs(datos): agrega el runbook de aplicación en supabase` · `T27`: `api/datos/APLICACION.md`, el runbook de aplicación del esquema y las migraciones en Supabase.

Decisiones humanas de esta rebanada, en el orden en que se fijaron:

1. **El runbook lo ejecuta la persona, no el agente.** Aplicar las migraciones contra Supabase exige credenciales que el agente no debe manejar: `api/datos/APLICACION.md` se entrega como procedimiento de ejecución humana y el agente no abre conexión ni aplica SQL contra la base viva.
2. **El agente crea el proyecto y el servicio; la persona pega las variables sensibles.** El proyecto `latam-equipaje-api` y su servicio `api` los crea el agente, y los valores sensibles los carga la persona en el panel del proveedor, donde viven y no se versionan.

Esta unidad no recibió la transcripción del turno humano de la rebanada, así que las dos decisiones se registran como resumen del acuerdo y **no** como cita entrecomillada: no se inventa texto verbatim que no se haya recibido.

Estado factual de la infraestructura al escribir esta entrada:

- Proyecto `latam-equipaje-api` en Railway con **un** servicio, `api`, configurado para construir desde `api/Dockerfile` y con healthcheck en `/api/v1/salud`.
- Cuatro variables **no secretas** cargadas en el servicio: `ENTORNO`, `SUPABASE_JWT_AUD`, `LATAM_CUERPO_MAXIMO_BYTES` y `COPILOTO_CLASIFICADOR`.
- El primer despliegue está **en curso**.
- Pendientes de la persona: `DATABASE_URL`, `SUPABASE_URL` y `LATAM_ORIGENES_PERMITIDOS`.
- Esta entrada **no** afirma que el despliegue haya terminado bien ni que las migraciones estén aplicadas: el runbook de Supabase no se ejecutó y `T27` sigue abierta.

Cierre de la unidad: solo se editó este documento de seguimiento. Verificación estructural de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): `## Specs` con `S1…S15` (15 encabezados, sin cambios), `## Tasks` con las 27 filas `T01…T27` (las 26 previas intactas y `T27` con sus siete columnas), el nuevo `L4` presente al final de `## Log`, y `L1`/`L2` idénticas byte a byte a `HEAD` (985 y 3 760 bytes). Esta unidad de seguimiento no ejecutó despliegues, ni se conectó a base de datos viva, ni usó credenciales, ni leyó secretos, ni editó fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L5 · 2026-11-27 · Turno del humano que cierra lo que estaba en vuelo

Turno del usuario, transcrito **exacto** (con sus erratas, sin corregirlas):

> «Con esto queda cerrado todo lo que estaba en vuelo. La sesión está agotada: para seguir, abrí una nueva y pedí el traspaso; lo pendiente es la migración 016 en Supabase, aplicarla, y el frontend., de esto avanza la mitgracion y vemos que falta algo mas para hacer lo del los usuarios algo de documentacion»

### L6 · 2026-11-27 · Reconciliación del tablero: filas que el código ya reclamaba, `016` aplicada y hueco de identidades

Se reconcilia este tablero con lo que el árbol ya afirma y con lo que hoy se sabe de la base del piloto, sin reescribir `S1…S15`, `T01…T27` ni `L1…L4`: las nueve filas nuevas van al final de `## Tasks` y esta entrada al final de `## Log`. La numeración la fija el **reclamo del código**, no la conveniencia del tablero: cada ID de `T28…T36` aparece citado en los archivos que se listan, y las dos unidades nuevas (`T37`, `T38`) toman los IDs que siguen. No se renumera ni se duplica ninguna unidad ya registrada, y no se inventan filas para los números que ningún archivo reclama.

Comprobación de esta unidad: los IDs se localizaron con una búsqueda acotada al árbol de fuentes (`grep -rn` sobre `api/` con `--include` de código y documentación, `.venv` excluido); cada SHA y su asunto se verificaron con `git log --oneline` y `git show --stat`, y el contenido que cada commit entrega se inspeccionó en los archivos citados. Las suites **no** se reejecutaron aquí: lo que cada fila afirma sobre pruebas proviene de la documentación de su unidad, no de una corrida de este registro, y por eso las filas con código commiteado quedan «En curso (no cerrada)» hasta su revisión independiente. `96c51c3` · `feat(datos): agrega los scripts de aplicación del piloto` **no** es evidencia de `T28`: agrega `api/datos/APLICACION.md`, `api/datos/aplicar_datos.sh` y `api/datos/aplicar_esquema.sh`, y por eso se registra como el commit que creó la **superficie del runbook**, es decir el punto de partida de `T37` y `T38`.

Filas agregadas y su evidencia:

- `T28` (`S8`) · `e6bcf24` `feat(datos): administra las cuentas simuladas del piloto` (`usuarios.py`, `titulares.py`, `USUARIOS.md`, `test_usuarios.py`) y `83a6f88` `chore(datos): usa correos plausibles en las cuentas demo`.
- `T30` (`S8`) · `1713bea` `feat(rampa): reparte las alertas entre los operarios del aeropuerto`, commit que **agrega** `014_operador_asignacion.sql` (`git log --diff-filter=A`).
- `T31` (`S8`) · `eea379e` `feat(rampa): deriva las alertas del flujo de eventos`, commit que **agrega** `015_detector_alertas.sql` y `api/datos/DETECTOR.md`.
- `T32` (`S3`) · `55a5bf9` `feat(rampa): explica el motivo y la antigüedad de cada alerta`.
- `T33` (`S7·S3`) · `6ce37f5` `feat(panel): calcula decisión y vigilancia del modelo`.
- `T35` (`S6.2`) · `09ea821` `feat(copiloto): habla en lenguaje llano y nombra la zona`, commit que **agrega** `016_nombre_zona.sql` y, en el mismo cambio, cablea `seguridad.nombre_zona` en `api/app/db/copiloto.py` (`git show 09ea821 -- api/app/db/copiloto.py`).
- `T36` (`S6.2`) · `3535eb6` `feat(copiloto): explicita el orquestador de cinco pasos` (`api/app/servicios/orquestador.py`), el ID que el propio código cita.
- `T37` (`S6.2·S9·S14`) y `T38` (`S8`) · pendientes, sin commit: la deriva que las motiva se comprobó en el árbol y se detalla en su columna, no se ejecutó ninguna corrección.

Estado de la base del piloto (MCP `supabase_latam`, proyecto `imzycpoeuxbzpshjxgqm`):

1. **`016` quedó aplicada** el 2026-11-27, con el script completo en una sola transacción. Chequeos observados: `seguridad.nombre_zona(text,text)` existe, es `security definer`, con owner `postgres` y ACL `{postgres=X/postgres,api_app=X/postgres}` (privilegios de `public` revocados); `api_app` tiene `EXECUTE` y `USAGE` sobre `seguridad`; con claims `app_metadata.rol=presentador` el par real (`BAG-000001`, `SCL01`) devuelve `Recepción`, igual que `public.nodo.nombre_zona`, y `LIM02` —un nodo fuera de las lecturas confirmadas del equipaje— devuelve `NULL`, igual que nodo o equipaje inexistente y sesión sin claims. El turno de `L5` pedía aplicarla: queda hecha, y con ello el canal de pasajeros puede nombrar la zona sin abrirle el catálogo de nodos.
2. **Hueco de identidades.** En esa misma base `auth.users` está vacío (0 cuentas) y **0 de 10.112** filas de `public.equipaje` tienen `pasajero_id` no nulo: el canal pasajero de §5.2 todavía **no** es ejercitable contra la base del piloto. Ese hueco es lo que motiva `T38`, y el turno de `L5` lo señala al final («vemos que falta algo mas para hacer lo del los usuarios algo de documentacion»).

Queda **fuera** de esta unidad, por no estar pedido, sin cambiar de estado y sin fila propia: el paso de cuentas dentro de `api/datos/aplicar_datos.sh`, las pruebas de comportamiento de `listar`/`eliminar` de `usuarios.py` y la guarda que detecte la deriva entre la documentación y la CLI de `usuarios.py`. Registrarlas aquí no las convierte en trabajo de esta unidad ni de `T37`/`T38`.

Cierre de la unidad: solo se editó este documento de seguimiento. Verificación estructural de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): `## Specs` con `S1…S15` (15 encabezados, sin cambios), `## Tasks` con las **36** filas `T01…T38` (las 27 previas intactas y las 9 nuevas —`T28`, `T30`, `T31`, `T32`, `T33`, `T35`, `T36`, `T37`, `T38`— con sus siete columnas, contadas contra el encabezado), `## Log` con `L1…L4` intactas byte a byte más `L5` y `L6`, y la cita verbatim de `L1` dos veces (`S1` y `L1`). No hubo operaciones git, ni despliegues, ni conexión a base de datos viva desde esta unidad, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L7 · 2026-11-27 · Cierre de `T37` y `T38`: la cadena de migraciones y el runbook de identidades

Se cierran las dos unidades documentales que `L6` dejó pendientes, sin reescribir `S1…S15`, `T01…T36` ni `L1…L6`: solo cambia la columna de estado de `T37` y `T38` y se añade esta entrada al final de `## Log`. Comprobación de esta unidad: los dos SHA y sus asuntos se verificaron en el historial del árbol de trabajo (`git log --format='%h %ad %s' --date=iso`), y el contenido que cada uno entrega se inspeccionó en los archivos citados.

Rebanadas entregadas:

- `5578bb1` · `docs(tasks): reconcilia el tablero con las unidades ya construidas` · es la rebanada de `L6`: agrega las filas `T28…T38` y las entradas `L5`/`L6` que sitúan el punto de partida de `T37` y `T38`.
- `782520c` · `docs(datos): alinea el runbook con las 16 migraciones y las cuentas del piloto` · cinco archivos, 236 inserciones y 68 borrados (`git show --stat`), que entregan `T37` y `T38`: `api/datos/aplicar_esquema.sh` (016 incondicional al final del arreglo de orden, verificación de existencia y de la ACL con `EXECUTE` de `api_app` y revocado a `public` sobre `seguridad.nombre_zona(text,text)`), `api/datos/APLICACION.md` (el atajo y §2 con las 16, incluida la fila y los prerrequisitos de `016`, §2.1 comandos de `psql`, §2.2 consulta de verificación, §7 con «los 16» enumerados, §3.5 de aprovisionamiento, §5.0 sin receta de panel, §5.8 checklist 12–14, §6 con el puntero de reversión a `USUARIOS.md` §5, cabecera con las secciones reales de `USUARIOS.md`), `api/datos/DESPLIEGUE.md` (§1 y §2 con `014`, `015` y `016`), `api/datos/USUARIOS.md` (`api/.venv/bin/python`) y `env.example` (`APLICAR_DSN`, `SUPABASE_SERVICE_KEY`, `LATAM_CLAVE_DEMO`, `TITULAR_DSN`, sin valores).

Verificación observada de `782520c`:

- `bash -n api/datos/aplicar_esquema.sh` → código 0.
- `bash api/datos/aplicar_esquema.sh --seco` → código 0, con «16 migraciones» en el plan y `016_nombre_zona.sql` incluida.
- Conteos de `016`: 7 en `api/datos/APLICACION.md`, 1 en `api/datos/DESPLIEGUE.md` y 9 en `api/datos/aplicar_esquema.sh` (`grep -c`).
- §7 de `APLICACION.md` dice «los 16» y enumera los 16 nombres.

Queda **fuera** de estas dos unidades, por no estar pedido, y sigue sin fila propia: el paso de cuentas dentro de `api/datos/aplicar_datos.sh`, las pruebas de comportamiento de `listar`/`eliminar` de `usuarios.py` y la guarda que detecte la deriva entre la documentación y la CLI de `usuarios.py`. Registrarlas aquí no las convierte en trabajo entregado.

Sigue esperando decisión del humano, sin que este cierre lo resuelva: sembrar las cuentas en la base del piloto y vincular equipajes a pasajeros. Hoy esa base tiene `auth.users` vacío (0 cuentas) y **0 de 10.112** filas de `public.equipaje` con `pasajero_id`, así que el canal pasajero de §5.2 no es ejercitable allí; el runbook ya dice cómo hacerlo, la ejecución es de la persona.

Cierre de la unidad: solo se editó este documento de seguimiento. Verificación estructural de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): `## Tasks` con las **36** filas `T01…T38` (34 previas intactas —las 27 anteriores a `T28` idénticas a `HEAD`— y `T37`/`T38` cerradas, ninguna de las dos con «Pendiente · sin commit»), `## Log` con `L1…L7` (`L1…L6` idénticas a `HEAD`) y `## Specs` sin cambios. No hubo operaciones git, ni despliegues, ni conexión a base de datos viva desde esta unidad, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L8 · 2026-11-27 · Siembra verificada de las cinco cuentas y hueco de `014`/`015` en la base del piloto

Se registra la siembra real de las identidades del piloto y lo que falta en su base, sin reescribir `S1…S15`, las 36 filas de `T01…T38` ni `L1…L7`: la única entrada nueva es esta, al final de `## Log`, y el resto de la unidad son dos documentos de datos (`api/datos/USUARIOS.md` y `api/datos/APLICACION.md`) y este archivo. Comprobación de esta unidad: los hechos de la base provienen de la verificación del orquestador contra `supabase_latam` (`imzycpoeuxbzpshjxgqm`) el 2026-11-27 —lecturas en Auth y en Postgres, y cinco `POST /auth/v1/token?grant_type=password` reales—, y cada afirmación documental se ancló en el archivo y la línea que la sostienen (`api/migraciones/002_rls.sql` y la matriz de roles de `AGENT.md` §8). La contraseña de las cuentas **no** se transcribe: se nombra solo como la variable `LATAM_CLAVE_DEMO` (`AGENT.md` §8 y §9: los secretos no van al repositorio).

Cuentas sembradas. Las cinco de `CUENTAS_DEMO` existen en el Auth de esa base con `app_metadata` = `{rol}` —más `{rol, aeropuerto}` en los dos operadores—, correo confirmado y una identidad `email` cada una: `ana.torres@gmail.com` (`pasajero`), `luis.mendoza@gmail.com` (`pasajero`), `c.ramos@latamairlines.test` (`operador` `SCL`), `j.quispe@latamairlines.test` (`operador` `LIM`) y `presentacion@latamairlines.test` (`presentador`).

Login verificado de verdad, no inferido: `POST /auth/v1/token?grant_type=password` contra el proyecto con la clave **pública** devolvió `access_token` a las cinco y los claims `app_metadata` correctos. Es el mismo procedimiento que `api/datos/APLICACION.md` §5.0.

Titular de las tres maletas. `public.equipaje.pasajero_id` quedó a nombre de `ana.torres` en `BAG-000040`, `BAG-000317` y `BAG-000742`, las tres de `EQUIPAJES_POR_OMISION` de `api/datos/titulares.py`. Son **3 de las 10.112** filas de `public.equipaje` con titular; el resto sigue con `pasajero_id` nulo, como corresponde a la semilla.

Alcance observado por rol, con los claims reales de cada cuenta: con los de `ana` (`rol=pasajero`), `seguridad.equipaje_visible('BAG-000040')` → `true` y `seguridad.nombre_zona('BAG-000040','SCL01')` → `Recepción`, mientras `BAG-000001` → `false`; con los de `luis`, todo `false`/`NULL`. El canal pasajero de `APLICACION.md` §5.2 deja de estar vacío y respeta el alcance que ya fijaba `002_rls.sql`.

Hueco que esta entrada declara: en esa base **`014` y `015` no están aplicadas**. No existen `public.operador`, `public.registrar_operador`, `public.asignar_alertas` ni `public.activar_cron_asignacion` (`014`), ni las columnas `alerta.asignada_a`/`asignada_en`, `public.detectar_alertas` ni `public.activar_cron_deteccion` (`015`); `013` sí existe y `016` sí quedó aplicada hoy (verificación de `L6`). La consecuencia es concreta: `api/datos/usuarios.py --sembrar` **fallaría** contra esa base porque, después de escribir las cinco identidades en Auth, sincroniza el registro de operadores con `public.registrar_operador(...)` y termina con código `1` en la primera línea `registro`. Por eso las cuentas se crearon con el **equivalente SQL** —mismas columnas de `auth.users`/`auth.identities`, la contraseña de `LATAM_CLAVE_DEMO` y su `app_metadata`— y el registro de operadores sigue **vacío**: sin `014` no hay filas en `public.operador` y las alertas todavía no se reparten entre operadores.

Documentación que entrega la unidad:

- `api/datos/USUARIOS.md`: la advertencia de que `014` es prerrequisito de `--sembrar` y el equivalente cuando falta (§1), y una sección nueva (§9) con la tabla por rol de qué tablas y filas ve, qué rutas puede usar y qué no ve nunca, cada afirmación anclada en `002_rls.sql` o en `AGENT.md` §8 (`archivo:línea`), más el estado real del piloto (§9.2) sin la contraseña.
- `api/datos/APLICACION.md`: `014` como prerrequisito de `--sembrar` por el registro de operadores y el estado de la base del piloto (`016` aplicada, `014`/`015` pendientes) en §3.5 y §5.0, sin secciones nuevas.

Cierre de la unidad: solo se editaron esos tres archivos. Verificación de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): una búsqueda recursiva del literal de la contraseña demo en el árbol, con `node_modules` y `.venv` excluidos, → **0 coincidencias** (el literal no se escribe aquí ni en ningún archivo del repositorio); `grep -c "014" api/datos/USUARIOS.md api/datos/APLICACION.md` → la advertencia quedó en ambos; `grep -c '^### L' odd/tasks/backend-equipaje.md` → **8** entradas (`L1…L8`); y `git diff --numstat` sobre los tres archivos, solo con líneas agregadas (`L1…L7`, `## Specs` y las filas de `## Tasks` sin cambios). No hubo operaciones git, ni despliegues, ni conexión a base de datos viva desde esta unidad, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.

### L9 · 2026-11-27 · `014` y `015` aplicadas, registro y ACLs verificados, y el frente que queda abierto

Se registra el cambio de estado de la base del piloto y se corrigen las tres afirmaciones que la dejaban atrás, sin reescribir `S1…S15`, las 36 filas de `T01…T38` ni `L1…L8`: la única entrada nueva es esta, al final de `## Log`, y el resto de la unidad son dos documentos de datos (`api/datos/USUARIOS.md` y `api/datos/APLICACION.md`) y este archivo. Comprobación de esta unidad: los hechos de la base provienen de la verificación del orquestador contra `supabase_latam` (`imzycpoeuxbzpshjxgqm`) el 2026-11-27 —catálogos de Postgres, `cron.job` y las columnas del reparto—, y cada afirmación documental se ancló en la migración que instala el objeto o en la sección que ya describía la regla. La contraseña de las cuentas **no** se transcribe: se nombra solo como la variable `LATAM_CLAVE_DEMO` (`AGENT.md` §8 y §9).

Aplicado y verificado:

- **`014_operador_asignacion.sql`**: existe `public.operador` (`sub uuid`, `aeropuerto text`, `activo bool`, `capacidad int`, `creado_en timestamptz`), las columnas `alerta.asignada_a`/`asignada_en` y las funciones `registrar_operador(uuid,text,boolean)`, `asignar_alertas(integer)`, `activar_cron_asignacion()` y `operador_sello_servidor()`.
- **`015_detector_alertas.sql`**: existe `public.detectar_alertas()`, `public.activar_cron_deteccion()`, la secuencia `public.detector_caso_alerta_id_seq` y los índices `alerta_generada_regla_unico`, `evento_escaneo_equipaje_tipo_idx` y `equipaje_generado_vuelo_idx`.
- **ACL de las cinco funciones nuevas** (`registrar_operador`, `asignar_alertas`, `activar_cron_asignacion`, `detectar_alertas`, `activar_cron_deteccion`): `{postgres=X,service_role=X}`. `api_app` **no** las ejecuta, que es lo que cada migración declara con `revoke … from api_app`; la escritura del registro y la agenda quedan del lado del rol confiable.
- **Registro sincronizado**: `public.operador` tiene dos filas activas, `c.ramos` en `SCL` y `j.quispe` en `LIM`, ambas con `capacidad = 5`. Es el registro que `L8` declaraba vacío.
- **`016` sigue aplicada** (verificación de `L6`) y las cinco cuentas y el titular de las tres maletas de `L8` no cambian.

Incidente real del camino HTTP, y lo que se aprendió: aplicar estos archivos por un cliente SQL vía HTTP **no** funciona con cuerpos grandes o multilínea, porque el cliente los corta y Postgres responde `unterminated dollar-quoted string`. El error apunta al `$$` de una función, así que al principio se leyó como un archivo desbalanceado y se buscó el problema en el SQL; el archivo estaba bien y lo que faltaba era el final del cuerpo. El camino del runbook es el que ya documentaba §2.1 de `api/datos/APLICACION.md`: `psql` con el archivo completo, que además abre y cierra su propia transacción. Queda como una línea operativa en §2.1, sin dramatizar.

Lo que queda abierto, sin fila propia porque no lo pidió esta unidad:

- **Activar las dos agendas.** `cron.job` tiene un solo trabajo, `latam-avanzar-simulacion`. `activar_cron_asignacion()` y `activar_cron_deteccion()` **no** se invocaron: no hay reparto ni detección automáticos hasta ejecutar §4.1 b) y c) de `api/datos/APLICACION.md`.
- **Las 31 alertas siguen sin asignar.** `alerta.asignada_a` es nulo en todas; con las dos filas de `public.operador` activas, el primer `public.asignar_alertas()` las repartirá con el tope de `capacidad = 5` por operador (§8 de `USUARIOS.md`).

Documentación corregida:

- `api/datos/USUARIOS.md`: §1 mantiene la regla de que `014` es prerrequisito de `--sembrar` y ahora aclara que en la base del piloto ya está aplicada, de modo que allí lo que falta para sembrar es la clave de servicio en el entorno; §9.2 («estado real del piloto») reemplaza el «hueco declarado» por el estado observado —`014`, `015` y `016` aplicadas, las ACL de las cinco funciones, el registro con los dos operadores activos, las 31 alertas sin asignar y la agenda sin activar—.
- `api/datos/APLICACION.md`: §3.5 reescribe el «Estado de la base del piloto (2026-11-27)» con ese mismo estado y §2.1 suma la nota de `psql` con el archivo completo frente al cliente SQL por HTTP.

Cierre de la unidad: solo se editaron esos tres archivos. Verificación de la documentación pasiva (`AGENT.md` §12: excepción de TDD, no ejecutable): una búsqueda recursiva del literal de la contraseña demo en el árbol, con `node_modules`, `.venv` y `.git` excluidos, → **0 coincidencias** (el literal no se escribe aquí ni en ningún archivo del repositorio); `grep -c '^### L' odd/tasks/backend-equipaje.md` → **9** entradas (`L1…L9`); y `git diff --numstat` sobre los tres archivos, con líneas agregadas y borradas solo en los tres párrafos corregidos (`L1…L8`, `## Specs` y las filas de `## Tasks` sin cambios). No hubo operaciones git, ni despliegues, ni conexión a base de datos viva desde esta unidad, ni credenciales, ni lectura de secretos, ni edición de fuentes, `datasets/`, `notebooks/` o `AGENT.md`.
