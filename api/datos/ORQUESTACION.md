# `api/datos/ORQUESTACION.md` · qué orquesta el sistema y con qué pieza

Este documento describe **el concepto que muestra la presentación** y lo mapea al
código commiteado: dos agentes con permisos separados, rutas A* que verifican
distancias internas, respuestas documentales ancladas con TF-IDF, una única
llamada externa opcional y las reglas que nunca cruzan de canal. Cierra con una
tabla de **quién orquesta cada efecto** —el API, el cron o una persona— y con el
detalle de los **cinco pasos explícitos** del Copiloto, su traza y su registro
(§7).

La norma es `AGENT.md` (§2, §5, §6.1, §6.2, §7.4 y §8); este documento no la
sustituye ni crea requisitos nuevos. Si hay divergencia, gana `AGENT.md`.

## 1. Los dos agentes y sus permisos separados

El piloto no tiene «un chatbot»: tiene **dos agentes** que comparten datos y no
comparten canal, vocabulario ni superficie de escritura.

| | **Centinela** (operación) | **Copiloto** (pasajeros) |
|---|---|---|
| Para quién | Personal de rampa y de operaciones | Pasajero / usuario final |
| Pregunta que responde | «¿Dónde debería estar esta maleta y cuánto cuesta verificarlo?» | «¿Dónde está mi maleta y qué procedimiento aplica?» |
| Código | `api/app/servicios/centinela.py` (A*), `api/app/servicios/cierre.py` (what-if de cierre), `api/app/servicios/riesgo.py` (variante `riesgo`) | `api/app/servicios/copiloto.py` (guardas, segmentos, composición), `api/app/servicios/documentos.py` (TF-IDF), `api/app/servicios/copiloto_estado.py` (corte de escaneos) |
| Entradas HTTP | `GET /api/v1/rampa/alertas`, `GET /api/v1/rampa/alertas/{alerta_id}`, `POST`/`GET …/decision` | `POST /api/v1/copiloto/consultas`, `GET /api/v1/equipajes/{codigo}/estado` |
| Roles (§8) | `operador` (su aeropuerto) y `presentador` (sin `riesgo` ni PII) | `pasajero` y `operador`; el `presentador` recibe `403` |
| Datos que lee | `caso_busqueda`, `alerta`, `evento_escaneo`, grafo `nodo`/`conexion`, `interno.puntaje_riesgo`, `interno.perfil_vuelo` | Escaneos `CONFIRMADO` al corte, el catálogo `public.documento_conocimiento` (por `public.documentos_conocimiento()`) y su propio estado |
| Lo que **nunca** ve | La pregunta cruda del pasajero ni su identidad | `puntaje`, `riesgo`, `predicción`, `rampa`, `ruta operativa` ni el flujo interno de la maleta |
| Lo que **nunca** escribe | Nada: la ruta A* y el cierre son de solo lectura; la mutación es la decisión humana (§5) | Nada: el Copiloto compone una respuesta; no decide ni cierra alertas |

La separación no es solo de código: `002_rls.sql` activa RLS en todas las tablas
de `public` y las políticas leen `auth.uid()` y el claim de rol, así que el canal
de pasajeros **no puede** leer una fila que el canal operacional sí ve, ni
siquiera con una consulta directa.

## 2. A*: rutas de verificación, no ubicaciones

El Centinela responde una pregunta operativa concreta: *si el equipaje debe
llegar al nodo objetivo, ¿cuál es la secuencia de nodos más corta y cuántos
minutos cuesta?* Es **destino de verificación**, no ubicación de la maleta
(`AGENT.md` §2).

- `api/app/servicios/centinela.py::buscar_ruta` ejecuta A* sobre el grafo de
  `datasets/busqueda/nodos.csv` y `conexiones.csv`, con el costo `tiempo_min`
  como `g(n)` y `h(n) = minutos_por_metro_min * distancia_euclidiana(n, objetivo)`
  (§6.1), consistente por desigualdad triangular.
- El desempate es determinista (contador monótono de inserción + `nodo_id`): la
  misma ruta en cada ejecución, sin depender del orden de un diccionario.
- Solo se cargan arcos `disponible = true`; origen y destino deben compartir
  aeropuerto o la ruta es `null` con el aviso `SIN_RUTA_INTERNA`; un CSV que
  viole los extremos o `tiempo_min > 0` falla explícitamente en el arranque.
- Paridad fijada por prueba: `SCL02→SCL06 = 6.526` (4 nodos),
  `LIM03→LIM06 = 4.286` (3), `LIM01→LIM06 = 8.62` (5) y `SCL02→LIM06 = null`.
  Dijkstra existe solo como referencia de optimalidad en pruebas y no se expone.
- El punto final lo confirma una persona: el detalle de alerta lo dice con
  `El último paso es un destino de verificación; la confirmación corresponde al
  personal de rampa.` (§5.4). El Centinela nunca «encuentra» la maleta.
- `api/app/servicios/cierre.py::evaluar_cierre` es un **what-if**: reutiliza
  `buscar_ruta` para comparar la ruta vigente con la que queda al cerrar arcos,
  sin decidir, sin persistir y sin tocar el grafo commiteado.

## 3. TF-IDF: respuestas ancladas en los documentos

El Copiloto no redacta procedimientos: los **cita**.

- `api/app/servicios/documentos.py` construye el índice con
  `TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))` sobre la pregunta,
  las `preguntas_alternativas` y los alias curados de cada documento del
  catálogo, con normalización sin acentos ni
  signos (sin dependencias externas). El catálogo se lee de
  `public.documento_conocimiento` por la función acotada
  `public.documentos_conocimiento()` (`api/migraciones/017_documento_conocimiento.sql`),
  que devuelve la forma del archivo que se carga con
  `api/datos/cargar_documentos.py` (`api/datos/DOCUMENTOS.md`); el archivo
  `datasets/agentes/base_conocimiento.json` es la fuente del lote y el camino
  sin base.
- `documentos.recuperar` acepta una cita solo si la similitud es `>= 0.24`
  (`UMBRAL_SIMILITUD`) **y** el margen sobre el segundo documento es
  `>= 0.06` (`MARGEN_MINIMO`); si no, no hay cita y la respuesta lo dice.
- La cita viaja como `DOC-00N` con su `referencia` y su `url` cuando el
  documento la declara; la evidencia es verificable, no generada.
- La respuesta es mixta (`copiloto.componer_respuesta`): `ESTADO` (dato
  confirmado con cita de escaneo), `PROCEDIMIENTO` (documento citado) y
  `ATENCION_HUMANA` cuando corresponde. El frontend pinta segmentos en orden.
- El corte es `min(corte_solicitado, now())`, solo eventos `CONFIRMADO`; sin
  lecturas al corte el título es «Actualización pendiente» y el mensaje **no**
  afirma pérdida (§6.2).

## 4. La única llamada externa: clasificación opcional

Todo lo demás corre dentro del despliegue. La **única** salida a un tercero es
`api/app/servicios/clasificador.py`, y solo si el operador la enciende:

- Pregunta al proveedor **una sola cosa**: cuál de las claves del catálogo
  cerrado (`DOC-00N`, `ESTADO`, `FUERA`) describe la pregunta. Nunca redacta.
- Lo que sale es la pregunta enmascarada (`[código]`, `[dato]`, recortada a 350
  caracteres) y el catálogo; nada de estado, corte, aeropuerto, identidad ni
  claims. Procedimiento y contrapartida completos en `CLASIFICADOR.md`.
- Proveedor por defecto: DeepSeek (`https://api.deepseek.com/chat/completions`,
  `deepseek-flash`), forma del cuaderno sin credenciales; cualquier otro
  proveedor compatible con OpenAI se apunta con `OPENCODE_GO_BASE_URL` /
  `OPENCODE_GO_MODEL`.
- Interruptor tri-estado: sin `COPILOTO_CLASIFICADOR` manda la presencia de la
  clave; `1`/`true`/… enciende; `0`/`false`/… apaga (falla cerrado). Se lee en
  cada consulta, así el *kill switch* no necesita redespliegue.
- Cualquier fallo —401, 5xx, timeout, JSON inválido, texto libre, clave fuera
  del catálogo— deja `modo: RESPALDO_ESTRUCTURADO` y la recuperación TF-IDF
  sigue su curso: el sistema nunca falla por el proveedor y el fallo no se
  cachea.
- Las guardas de canal corren **antes** del proveedor: una pregunta rechazada no
  genera ninguna petición externa (`ESTRUCTURADO`).

**Alcance real del clasificador (revisión de `d432644`).**
`orquestador._clasificar` utiliza `resultado.modo`, no `resultado.clave`.
La recuperación TF-IDF selecciona la cita independientemente y
`componer_respuesta_mixta` vuelve a resolver la recuperación local.
El modo `CLASIFICADOR_EXTERNO` indica una clasificación válida del proveedor,
no que su clave haya determinado el documento final. No hay RAG generativo.
Aunque los servicios de composición no escriben, la ruta HTTP registra la
consulta mediante el repositorio y `registrar_consulta`.

## 5. Reglas que nunca cruzan de canal

| Regla | Código | Efecto |
|---|---|---|
| Términos internos (`puntaje`, `riesgo`, `predicción`, `rampa`, `ruta operativa`, …), incluso con homóglifos, espacios de ancho cero o mayúsculas | `copiloto.evaluar_canal`, comparación por esqueleto normalizado | `FUERA_DE_ALCANCE` con mensaje de canal de pasajeros, sin cita |
| Temas ajenos (mascotas, asientos, reembolsos, reserva, clima, pasaporte) | ídem | `FUERA_DE_ALCANCE` |
| Más de un código `BAG-` en la pregunta | `copiloto.codigos_equipaje` | `ACLARACION`: un equipaje por consulta |
| Pregunta vacía o > 450 caracteres | `copiloto.validar_peticion` | `PETICION_INVALIDA` |
| Deriva a una persona | `copiloto.segmento_atencion_humana` | Segmento `ATENCION_HUMANA` + `requiere_humano: true` |
| `riesgo` en el detalle de alerta | `app/servicios/riesgo.py` + `007_publicacion_riesgo.sql` | Variante discriminada: el pasajero no la recibe, el `presentador` la ve como `disponible: false` |
| Puntajes por fila | `012_metricas_modelo.sql`, `013_perfil_vuelo.sql` | Solo agregados del lote y perfil retrospectivo por vuelo; nunca un puntaje de equipaje en el canal de pasajeros |

Las guardas son de **canal**: no reescriben la pregunta del pasajero, la
rechazan con el mensaje del catálogo, y ninguna de ellas se apoya en el
proveedor.

## 6. Quién orquesta cada efecto

| Efecto | Lo orquesta | Dónde | Notas |
|---|---|---|---|
| Consulta del pasajero (estado + procedimiento) | **API** | `POST /api/v1/copiloto/consultas` → `api/app/routers/copiloto.py` → `api/app/servicios/orquestador.py` | Cinco pasos nombrados y registrados (§7): validación → canal → clasificador opcional → TF-IDF → segmentos; solo lectura |
| Estado de equipaje al corte | **API** | `GET /api/v1/equipajes/{codigo}/estado` → `api/app/servicios/estado.py` | `corte = min(corte_solicitado, now())`, solo `CONFIRMADO`, historial ≤ 20 |
| Listado y detalle de alertas, ruta A* y `riesgo` | **API** | `GET /api/v1/rampa/alertas`, `…/{alerta_id}` → `api/app/servicios/rampa.py` | Solo lectura; el detalle compone `buscar_ruta` |
| Decisión humana de una alerta | **Humano** (registrada por el API) | `POST /api/v1/rampa/alertas/{alerta_id}/decision` → `api/app/db/decision.py`, `011_decision_alerta.sql` | `CONFIRMADA`/`RECHAZADA` cierran, `ESCALADA` deja `EN_REVISION`; auditoría solo anexado con lo que el operador vio |
| Confirmación del punto final de una ruta | **Humano** | Responsabilidad operativa (`AGENT.md` §2, §5.4) | El sistema nunca confirma una ruta por su cuenta |
| Avance de la simulación (manual) | **API** | `POST /api/v1/simulacion/avanzar` → `api/app/routers/simulacion.py` | Cerrojo `pg_advisory_xact_lock`, idempotencia, `TERMINAL` congelado |
| Operación viva (ventana real, cupos 3/6) | **Cron** | `api/migraciones/008_cron.sql` (`pg_cron`) → `public.avanzar_simulacion_generador` (`010_generador.sql`) | La **misma** función que el botón manual; sin lógica duplicada y sin tocar la semilla |
| Métricas del modelo predictivo | **API** | `GET /api/v1/modelo/metricas` → `api/app/routers/modelo.py`, `012_metricas_modelo.sql` | Agregados del último lote publicado; el servicio no entrena ni infiere |
| Perfil retrospectivo de un vuelo | **API** | `GET /api/v1/vuelos/{vuelo_id}/perfil` → `api/app/routers/vuelos.py`, `013_perfil_vuelo.sql` | Solo lectura; lo materializa el lote K-Means, no el endpoint |
| Clasificación de intención | **API** (opcional, externa) | `api/app/servicios/clasificador.py` | Única salida a un tercero; apagada por defecto y con respaldo local |
| Perfilado K-Means y entrenamiento SVM | **Humano** (lote fuera de línea) | `api/ml/kmeans.py`, `api/ml/cargar_perfiles.py` | Escribe en `interno`; nunca dentro de una petición |

Regla de oro de la tabla: **el API sirve, el cron genera, la persona decide.**
Ninguna fila se solapa con otra: no hay dos productores del mismo efecto, y el
avance manual y el cron entran por la misma función.

## 7. Los cinco pasos del Copiloto: explícitos y auditables

El camino de pasajeros ya recorría cinco pasos repartidos en capas
—validación, canal, herramienta externa, recuperación y respuesta— pero nada
los nombraba ni los registraba: el concepto no se podía demostrar y una consulta
no se podía auditar. `api/app/servicios/orquestador.py` los hace **explícitos**
sin convertirse en un marco de trabajo: cinco pasos fijos, en orden, con un
resultado de catálogo cerrado y un motivo corto. La ruta
es `api/app/routers/copiloto.py`; la composición de segmentos sigue siendo la
capa pura ya commiteada, así que el sobre de `§4.1` y los campos de `§5.2` no
cambian.

| # | Paso (nombre en la traza) | Qué decide | Guardarraíl / norma | Código | Resultados posibles |
|---|---|---|---|---|---|
| 1 | `validar_peticion` | ¿La petición cumple `§5.2`? | pregunta vacía o > 450 caracteres, dos o más códigos `BAG-` distintos, corte futuro o sin zona, `equipaje_id` con forma `BAG-\d{6}` y un solo equipaje explícito | `copiloto_estado.validar_peticion_publica`, `copiloto.codigos_equipaje`, `orquestador.PATRON_EQUIPAJE` | `ejecutado`; un rechazo es `400 PETICION_INVALIDA` y no deja traza |
| 2 | `resolver_canal` | ¿Una guarda de canal niega la pregunta? | términos internos, temas ajenos y varios equipajes (`§6.2`); la negativa **nunca** lleva fuente | `copiloto.evaluar_canal`, `copiloto.Guarda` | `ejecutado` / `negado` |
| 3 | `clasificar_intencion` | ¿Un proveedor externo elige una clave del catálogo? | interruptor tri-estado, sin cliente con configuración incompleta, respaldo local ante cualquier fallo, nunca con el almacén abierto y nunca después de una guarda (`§6.2` puntos 1–4) | `clasificador.leer_configuracion`, `clasificador.clasificar` | `ejecutado` / `omitido` / `respaldo` |
| 4 | `recuperar_documento` | ¿Hay una cita defendible? | similitud `>= 0.24` **y** margen `>= 0.06` sobre el segundo documento, corpus del JSON local aprobado (`§6.2`) | `documentos.recuperar`, `documentos.UMBRAL_SIMILITUD`, `documentos.MARGEN_MINIMO` | `ejecutado` / `negado` |
| 5 | `componer_segmentos` | ¿Qué `datos` de `§5.2` se publican? | orden `ESTADO` → `PROCEDIMIENTO`/`ATENCION_HUMANA`, sin cita no se cita, sin lecturas al corte el título es «Actualización pendiente» (`§5.2`, `§6.2`) | `copiloto_estado.componer_respuesta_mixta`, `copiloto.Guarda.segmento` | `ejecutado` / `omitido` |

**Dónde se corta la secuencia.** Los pasos 1–4 los ejecuta
`orquestador.orquestar_consulta` **antes** de abrir el almacén: un `400` no toca
el pool y el proveedor externo nunca se consulta con una transacción abierta
(`§6.2`). El paso 5 lo ejecuta `ConsultaOrquestada.componer`, dentro de la misma
transacción que lee el estado, porque necesita la proyección **ya autorizada y
proyectada al corte** (`§8`). Las dos funciones son el mismo orquestador y la
traza siempre publica los cinco pasos en orden.

**Qué anota cada caso.**

| Caso | Traza |
|---|---|
| Camino completo (sin guarda, con cita) | `ejecutado` × 5 |
| Guarda de canal | `ejecutado`, `negado`, y los pasos 3–5 `omitido` |
| Proveedor apagado o con configuración inválida | paso 3 `omitido` con su motivo; el resto sigue |
| Proveedor caído (no `2xx`, timeout, JSON roto, clave fuera del catálogo) | paso 3 `respaldo`; la recuperación local sigue su curso |
| Recuperación sin cita defendible | paso 4 `negado`; la respuesta es solo estado |

**La traza no lleva datos del pasajero.** Nombres y motivos son constantes del
módulo: la traza **nunca** contiene la pregunta, tokens, identificadores de
equipaje, datos de contacto ni los puntajes de la recuperación. Tampoco viaja en
el cuerpo: el sobre mantiene sus cinco claves y `§5.2` sus campos.

**Dónde se registra.** En el seam de `logging` del orquestador
(`orquestador.REGISTRO`), una línea por respuesta y con clave `traza_id`
(`§4.2`): nivel `INFO` en `local` y `demo`, y `DEBUG` en `produccion`
(`orquestador.nivel_de_registro`, interruptor `ENTORNO`). Fuera de producción la
traza es auditoría visible; en producción queda como diagnóstico fino. Antes de
esta unidad el servicio no tenía ningún registro: el seam se añadió aquí con la
biblioteca estándar, sin dependencias nuevas y sin configurar el logger raíz.

Ejemplo de traza del camino por defecto (proveedor externo apagado), tal como
la deja el registro:

```text
copiloto.consultas traza_id=3d9f1c44-8b27-4e6a-a1f5-6c0b2d7e9a58 1:validar_peticion=ejecutado (petición válida del contrato); 2:resolver_canal=ejecutado (ninguna guarda de canal aplica); 3:clasificar_intencion=omitido (proveedor apagado o sin configuración); 4:recuperar_documento=ejecutado (cita defendible dentro de umbral y margen); 5:componer_segmentos=ejecutado (segmentos compuestos según el contrato)
```

La misma traza, estructurada (`orquestador.Traza.como_dict`):

| # | `nombre` | `resultado` | `motivo` |
|---|---|---|---|
| 1 | `validar_peticion` | `ejecutado` | petición válida del contrato |
| 2 | `resolver_canal` | `ejecutado` | ninguna guarda de canal aplica |
| 3 | `clasificar_intencion` | `omitido` | proveedor apagado o sin configuración |
| 4 | `recuperar_documento` | `ejecutado` | cita defendible dentro de umbral y margen |
| 5 | `componer_segmentos` | `ejecutado` | segmentos compuestos según el contrato |

Con una guarda de canal la misma forma se lee así: `resolver_canal=negado
(guarda de canal: TERMINOS_INTERNOS)` y los pasos 3–5 `omitido`, con el motivo
que nombra la guarda que ya resolvió la negativa.

## 8. Cómo leer este documento junto al resto

| Si quieres… | Lee |
|---|---|
| Encender, apagar o auditar el proveedor externo | `api/datos/CLASIFICADOR.md` |
| Entender la operación viva, los cupos y la ventana del cron | `api/datos/GENERADOR.md`, `api/datos/CRON.md`, `api/datos/SIMULACION.md` |
| Ver el contrato publicado y el sobre único | `api/datos/OPENAPI.md` |
| Revisar el arnés de evaluación por capas y las guardas | `api/datos/EVALUACION.md` |
| Revisar la variante `riesgo` y su disponibilidad | `api/datos/RIESGO.md` |
| Desplegar y publicar variables | `api/datos/DESPLIEGUE.md` |

Este documento es **pasivo**: no ejecuta nada, no despliega, no toca base de
datos ni `datasets/` y no crea requisitos. Su verificación es estructural
(`AGENT.md` §12, excepción de TDD de documentación).
