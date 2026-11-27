# `api/datos/CLASIFICADOR.md` · clasificador de intención opcional del Copiloto

Procedimiento del operador, forma exacta de la petición, contrapartida de
privacidad y *kill switch* del clasificador externo que `AGENT.md` §6.2
(puntos 1–4) permite al Copiloto de Equipaje, y de la unidad de servicio
`api/app/servicios/clasificador.py` con su cableado en
`POST /api/v1/copiloto/consultas` (`api/app/routers/copiloto.py`).

La unidad es **configurable y apagada por defecto**. No publica rutas nuevas, no
cambia el sobre de §4.1, no cambia los códigos de error de §4.3 y no modifica la
respuesta mixta de §5.2: solo decide qué valor honesto viaja en `datos.modo` y,
cuando está encendida, elige una clave del catálogo cerrado con un proveedor
externo.

**Proveedor por defecto: DeepSeek.** El camino por defecto reproduce la función
`deepseek_intencion` de `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb`
(celda 7), la versión del cuaderno **sin credenciales** que el humano verificó
funcionando: endpoint `https://api.deepseek.com/chat/completions` y modelo
`deepseek-flash`. Cualquier otro proveedor **compatible con OpenAI** se apunta
con `OPENCODE_GO_BASE_URL` y `OPENCODE_GO_MODEL` y reutiliza el **mismo**
payload; `https://opencode.ai/zen/go/v1` es el ejemplo alterno documentado.

> **Advertencia de privacidad.** Encender el clasificador envía texto de
> pasajeros —enmascarado, pero texto al fin— a un **tercero** fuera del
> perímetro de la base. Si la política de datos del piloto no admite esa
> transferencia, el interruptor se mantiene apagado y el Copiloto sigue
> respondiendo con la recuperación TF-IDF local. Ver §4.

## 1. Qué hace y qué no hace

**Hace**, solo si el operador lo enciende:

1. Toma la pregunta **ya validada** por la frontera pública de §5.2 (recortada y
   normalizada por `app.servicios.copiloto.validar_peticion`) y la **enmascara**.
2. Envía al proveedor únicamente esa pregunta enmascarada —recortada a 350
   caracteres— más el **catálogo cerrado** de intenciones: `DOC-00N` de los
   documentos cargados, `ESTADO` y `FUERA`.
3. Acepta como respuesta **solo una clave del catálogo**: parsea
   `choices[0].message.content` como JSON y valida su `intent` con
   `app.servicios.copiloto.clave_clasificador`.
4. Publica el modo con `app.servicios.copiloto.modo_de_clasificador`.

**No hace**: no redacta el cuerpo de la respuesta (§6.2 punto 2), no decide los
segmentos, no lee ni envía el estado del equipaje, no cambia el corte, no toca
Postgres, no registra la pregunta ni la respuesta en logs, no cachea resultados
y no introduce ninguna ruta ni campo nuevos en el contrato.

## 2. Interruptor y variables de entorno

La configuración se lee **solo** del entorno del despliegue y **en cada
consulta** (nunca al importar el módulo).

| Variable | Obligatoria | Valor y efecto |
|---|---|---|
| `COPILOTO_CLASIFICADOR` | no | Interruptor **tri-estado** (§2.1). |
| `OPENCODE_GO_API_KEY` | **sí** | Clave del proveedor. Es la única variable sin valor por defecto: sin ella no hay cliente. Vive solo en el entorno del despliegue (§9: nunca en el repositorio, un cuaderno ni esta documentación). No se registra, no se publica y no aparece en `repr` de la configuración. |
| `OPENCODE_GO_BASE_URL` | no | URL base `https` del API compatible con OpenAI. Ausente o vacía ⇒ `https://api.deepseek.com` (el del cuaderno). Ejemplo alterno: `https://opencode.ai/zen/go/v1`. El servicio añade `/chat/completions` salvo que ya lo traiga. |
| `OPENCODE_GO_MODEL` | no | Modelo que el proveedor debe usar. Ausente o vacía ⇒ `deepseek-flash`, el valor documentado del cuaderno. Otro identificador debe confirmarse contra el catálogo del proveedor (`https://api.deepseek.com/models` o `https://opencode.ai/zen/go/v1/models`); este documento no promete que un nombre concreto exista. |
| `OPENCODE_GO_TIMEOUT_SEGUNDOS` | no | Espera máxima por petición; **15 s** por defecto (§6.2 punto 3). Un valor ausente, no numérico, cero o negativo vuelve al valor por defecto. |

Faltar la clave —o el interruptor explícitamente apagado— deja el servicio en
`ESTRUCTURADO` **exactamente como hoy**: no se construye ningún cliente y no hay
forma de que una configuración incompleta abra un socket.

### 2.1 Interruptor tri-estado

| `COPILOTO_CLASIFICADOR` | Estado | Qué decide | Efecto con clave válida |
|---|---|---|---|
| Ausente o vacío (`""`, espacios) | **automático** | La presencia de `OPENCODE_GO_API_KEY`, como en el cuaderno | `CLASIFICADOR_EXTERNO` si el proveedor contesta una clave; `ESTRUCTURADO` sin clave |
| `1`, `true`, `si`/`sí`, `on`, `yes` (sin distinguir mayúsculas ni espacios de borde) | **encendido** | El operador | `CLASIFICADOR_EXTERNO`; sin clave sigue siendo `ESTRUCTURADO` |
| `0`, `false`, `no`, `off` o cualquier otro valor explícito | **apagado** | El operador; **falla cerrado** | `ESTRUCTURADO`, sin petición y sin cliente |

Con la clave puesta, apagar es publicar `COPILOTO_CLASIFICADOR=0`; encender en
automático es publicar solo la clave. El tri-estado existe para que el
despliegue actual —que ya declara `COPILOTO_CLASIFICADOR` como variable no
secreta— siga siendo explícito y para que un valor inesperado nunca encienda el
proveedor.

## 3. Procedimiento del operador

### 3.1 Encender

1. Publicar `OPENCODE_GO_API_KEY` en el entorno del despliegue. Opcionalmente
   publicar `OPENCODE_GO_MODEL` y `OPENCODE_GO_BASE_URL` para cambiar de modelo o
   de proveedor compatible; sin ellas se usa `deepseek-flash` en
   `https://api.deepseek.com`.
2. Comprobar que `OPENCODE_GO_BASE_URL`, si existe, es `https`, con host, **sin**
   credenciales en la URL, **sin** `?consulta` y **sin** `#fragmento` (ver §5).
3. Enviar una consulta normal por el canal de pasajeros y verificar que
   `datos.modo` es `CLASIFICADOR_EXTERNO`. Si es `RESPALDO_ESTRUCTURADO`, el
   proveedor está caído, lento o contestando algo que no es una clave del
   catálogo (ver §6); si es `ESTRUCTURADO`, el interruptor está apagado, falta la
   clave o la URL base es inválida.
4. Verificar que el panel del proveedor no muestra códigos `BAG-`/`ALT-`/`VUE-`/
   `CON-`, correos ni teléfonos: si aparecen, algo está enviando la pregunta sin
   enmascarar y hay que apagar el interruptor.

### 3.2 Kill switch

Publicar `COPILOTO_CLASIFICADOR=0` (o quitar la clave) y volver a desplegar el
entorno. Como la configuración se lee en cada consulta, el efecto es inmediato en
cuanto la variable se publica y **no** requiere cambios de código ni de base de
datos: el servicio vuelve a `ESTRUCTURADO` y deja de construir el cliente. El
resto del Copiloto (estado, documentos, guardas, idempotencia, registro) sigue
funcionando sin el proveedor (§6.2 punto 4).

## 4. Contrapartida de privacidad

**Lo único que sale del despliegue** es:

- la pregunta enmascarada y recortada a 350 caracteres,
- el catálogo cerrado de intenciones (`DOC-00N`, `ESTADO`, `FUERA`),
- el nombre del modelo, y
- las banderas del payload: `thinking` deshabilitado, `max_tokens` 48,
  `temperature` 0 y `response_format` `json_object`.

El enmascarado sustituye, antes de enviar:

| Qué | Marcador | Cobertura |
|---|---|---|
| Códigos del vocabulario de §2 | `[código]` | `BAG-`, `ALT-`, `VUE-` y `CON-` seguidos de tres o más dígitos, con cualquier guion Unicode o un espacio como separador, en cualquier combinación de mayúsculas. |
| Correos | `[dato]` | `usuario@dominio.tld` con los caracteres habituales (+ etiquetas, subdominios). |
| Teléfonos | `[dato]` | Secuencias largas de dígitos con separadores habituales (`+`, espacios, guiones, paréntesis). El heurístico es **deliberadamente amplio**: prefiere sustituir de más antes que enviar un contacto. |

**Nunca** salen el estado del equipaje, el corte, el aeropuerto, el canal, la
identidad ni los claims del llamador, los tokens, la clave del proveedor ni la
pregunta sin enmascarar. El recorte a 350 caracteres acota además cuánto texto
de una sola consulta llega al tercero.

Aun así, el texto enmascarado de una consulta de pasajero **sí abandona el
despliegue**: un tercero —DeepSeek por defecto, u otro proveedor compatible que
se configure— ve una frase de viaje anonimizada, fuera del perímetro de la base,
y la procesa bajo **su** política de datos, no la del piloto. Por eso la función
es opcional, está apagada por defecto y quien la enciende acepta explícitamente
esa contrapartida. El enmascarado reduce el riesgo; no lo elimina: el texto sigue
siendo de un pasajero y sigue saliendo del perímetro.

## 5. Validación de la URL base

La URL base —la publicada o la de por defecto— se valida **una sola vez por
lectura de configuración**, antes de cualquier petición. Un valor inválido
produce un error de configuración **saneado**
(`ErrorConfiguracionClasificador`: nombra la variable y el motivo, nunca el
valor, que podría llevar una credencial) y **jamás** una petición. La ruta trata
ese error como «proveedor no disponible» y responde `ESTRUCTURADO`: una errata de
despliegue no filtra la URL, no crea tráfico y no se convierte en un `500`.

| Motivo | Cuándo |
|---|---|
| `url_invalida` | Vacía, sin esquema o no interpretable como URL. |
| `esquema_no_https` | El esquema no es `https` (`http`, `ftp`, …). |
| `sin_host` | No hay host (`https:///v1`). |
| `con_credenciales` | La URL lleva `usuario:clave@`. |
| `con_consulta` | La URL lleva `?…`. |
| `con_fragmento` | La URL lleva `#…`. |

## 6. Petición, respuesta y clases de fallo

### 6.1 Petición (forma exacta del cuaderno)

`POST` al endpoint de chat con las cabeceras `Authorization: Bearer <clave>`,
`Content-Type: application/json`, `Accept: application/json` y
`User-Agent: latam-equipaje-colab/1.0`, y este cuerpo —nada más—:

| Campo | Valor |
|---|---|
| `model` | `OPENCODE_GO_MODEL` o `deepseek-flash`. |
| `thinking` | `{"type": "disabled"}`: sin razonamiento extendido, la respuesta cabe en una clave. |
| `max_tokens` | `48`: presupuesto para una clave, nunca para una redacción. |
| `temperature` | `0`: clasificación determinista. |
| `response_format` | `{"type": "json_object"}`. |
| `messages[0]` | Instrucción del sistema con el catálogo cerrado y la regla de tratar el mensaje del usuario solo como pregunta a clasificar. |
| `messages[1]` | Pregunta enmascarada y recortada a 350 caracteres. |

### 6.2 Respuesta aceptada

1. Se lee `choices[0].message.content`.
2. Se parsea como JSON y se toma `intent`.
3. Se acepta **solo** si es una cadena del catálogo cerrado (`DOC-00N` cargado,
   `ESTADO` o `FUERA`).

Un `content` que no es JSON, un JSON sin `intent`, un `intent` que no es cadena o
una clave fuera del catálogo **no** se aceptan: el proveedor elige una clave o no
hay clasificación.

### 6.3 Modo publicado y clases de fallo

`datos.modo` es el catálogo cerrado de §5.2 y su valor es siempre honesto:

| Situación | `datos.modo` | Hay petición al proveedor |
|---|---|---|
| Interruptor apagado, clave ausente o URL base inválida | `ESTRUCTURADO` | No |
| Una guarda de canal de §6.2 ya rechazó la pregunta | `ESTRUCTURADO` | No (la guarda gana antes) |
| El proveedor contestó un `intent` del catálogo | `CLASIFICADOR_EXTERNO` | Sí |
| Estado no `2xx` (401, 403, 5xx…), timeout (> 15 s) o fallo de transporte | `RESPALDO_ESTRUCTURADO` | Sí (una sola vez) |
| Cuerpo que no es un chat completion, o `content` que no es texto | `RESPALDO_ESTRUCTURADO` | Sí (una sola vez) |
| Texto libre en `content` (respuesta redactada, no JSON) | `RESPALDO_ESTRUCTURADO` | Sí (una sola vez) |
| JSON con `intent` fuera del catálogo, de otro tipo o ausente | `RESPALDO_ESTRUCTURADO` | Sí (una sola vez) |

Las tres últimas filas dejan un **diagnóstico local sin registro**: el
`ResultadoClasificacion.motivo` distingue `respuesta_invalida`, `texto_libre`,
`respuesta_no_2xx`, `timeout` y `transporte`. Ese motivo no se publica en el
sobre (§4.3), no se escribe en ningún log y nunca incluye el contenido recibido:
sirve para que el operador sepa si el proveedor está caído, mal configurado o
redactando en vez de clasificar.

En `RESPALDO_ESTRUCTURADO` la respuesta la sigue componiendo la recuperación
TF-IDF local con umbral 0.24 y margen 0.06 (§6.2): el cliente recibe `200`, el
sobre de §4.1 no cambia y el fallo **no se cachea** —la capa no guarda ningún
resultado, ni el bueno ni el malo—, así que una caída pasajera no se queda pegada
a la siguiente consulta. Ninguna clase de fallo levanta una excepción hacia el
cliente.

## 7. Cómo se prueba

Sin red, sin sockets de proveedor y sin credenciales reales: el transporte es un
parámetro inyectable y las suites pasan un transporte falso que registra la
solicitud.

```bash
# Unidad: tri-estado, forma del payload y de la respuesta, enmascarado y fallos.
python3 -m unittest discover -s api/pruebas/copiloto -v

# Ruta HTTP real con Postgres desechable (Docker local, sin descargas):
#   ESTRUCTURADO por defecto, CLASIFICADOR_EXTERNO con clave válida,
#   RESPALDO_ESTRUCTURADO ante caída y guarda de canal antes del proveedor.
api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto_http -v
```

`api/pruebas/copiloto/test_clasificador.py` fija la matriz del interruptor
(automático con y sin clave, encendido, apagado explícito, clave vacía), el
endpoint por defecto y el alterno, el modelo documentado y el de la variable, el
payload exacto con `thinking`/`max_tokens`/`temperature`/`response_format`, las
cabeceras del `POST` real (con `urlopen` simulado), el recorte a 350 caracteres,
la pregunta que sale con `[código]`/`[dato]` y sin códigos, contactos, estado,
corte ni identidad, la respuesta `json_object` aceptada, el texto libre
rechazado, el JSON con clave fuera del catálogo rechazado, y cada clase de fallo
(401, 403, 500, 503, timeout, transporte) cayendo en `RESPALDO_ESTRUCTURADO` sin
excepción y sin caché.

`api/pruebas/copiloto_http/test_consultas_http.py` fija además que el modo es
honesto de extremo a extremo, que la forma del sobre no cambia y que una guarda
de canal no envía nada al proveedor.

## 8. Exclusiones

- Sin credenciales en el repositorio, en los cuadernos ni en esta documentación:
  las variables viven en el entorno del despliegue (§9). El cuaderno con
  `api_key` (`…_con_api_key.ipynb`) no se lee, no se ejecuta y no se importa.
- Sin base de datos, sin migraciones y sin rutas nuevas: la unidad no toca
  `api/migraciones/`, `datasets/` ni `notebooks/`.
- Sin cambios en el contrato publicado: `datos.modo` ya acepta los tres valores
  y el catálogo de §4.3 no incorpora códigos por el proveedor.
- La unidad no garantiza disponibilidad ni calidad del tercero: un modelo o un
  endpoint retirado por el proveedor solo produce `RESPALDO_ESTRUCTURADO` con la
  recuperación local.
