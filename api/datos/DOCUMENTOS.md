# Catálogo de conocimiento del Copiloto

Contrato operativo de `public.documento_conocimiento` (T5 · S1 de
`odd/tasks/huecos-pendientes.md`). El catálogo del Copiloto de `AGENT.md` §6.2
vive en Postgres desde `api/migraciones/017_documento_conocimiento.sql`; el
archivo `datasets/agentes/base_conocimiento.json` sigue siendo **la fuente
versionada del lote**, no la fuente de la petición.

| Pieza | Qué es | Dónde |
|---|---|---|
| Archivo del catálogo | Ocho documentos (v1.1), de solo lectura | `datasets/agentes/base_conocimiento.json` |
| Migración | Tablas, RLS, ACL y la única lectura | `api/migraciones/017_documento_conocimiento.sql` |
| Cargador | Carga idempotente del archivo a la tabla | `api/datos/cargar_documentos.py` |
| Lector | Lee la tabla y construye el índice TF-IDF | `api/app/servicios/documentos.py` |
| Función de lectura | Devuelve el catálogo con la forma del archivo | `public.documentos_conocimiento()` |

## 1. Qué guarda la base

| Tabla | Clave | Contenido |
|---|---|---|
| `public.base_conocimiento` | `base_id` (`COPILOTO`) | `nombre`, `version`, `tipo`, `descripcion` del catálogo y `huella_sha256` de su contenido canónico |
| `public.documento_conocimiento` | `documento_id` (`DOC-\d{3}`) | `categoria`, `pregunta`, `respuesta`, `preguntas_alternativas text[]`, `alias text[]`, `fuente_url` |

`alias` guarda los alias **efectivos** del documento (los curados de §6.2 o los
que el JSON declare), que es el corpus que el lector indexa. `referencia` **no**
se guarda: se deriva de `tipo`, `version` y `categoria`, igual que con el
archivo.

Divergencia registrada frente a `AGENT.md` §7.1: la tabla de §7.1 nombra
`documento_id` y `preguntas_alternativas text[]` y decía «sin migración
todavía». El JSON es el dato de registro y trae además `categoria`, `pregunta`,
`respuesta`, `fuente_url` y `alias` por documento, y `nombre`, `version`, `tipo`
y `descripcion` por catálogo; por eso hay una segunda tabla
(`base_conocimiento`) para los metadatos y el `id` del archivo se guarda como
`documento_id`. Las columnas están justificadas en la cabecera de `017`.

## 2. Cargar

Offline, desde la terminal, con el rol confiable (`AGENT.md` §8: dueño de las
migraciones o miembro de `service_role`; nunca el login del API). El DSN llega
**solo** por `DATABASE_URL`: no hay bandera que lo acepte y nunca se imprime.

```bash
cd <raíz del repositorio>

# Solo en esta terminal.
export DATABASE_URL="$DSN_CONFIABLE"

# Plan sin efectos: valida el catálogo y no conecta.
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets --seco

# Carga real.
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets
```

Salida esperada de la primera carga (código `0`, separador ` | `):

```text
catalogo | agentes/base_conocimiento.json | tabla=public.documento_conocimiento | documentos=8 | filas_nuevas=8 | filas_actualizadas=0 | filas_eliminadas=0 | estado=nuevo | huella=<64 hex>
catalogo | documentos=8 | filas_nuevas=8 | filas_actualizadas=0 | filas_eliminadas=0 | estado=completo
```

Repetir el comando cuando el contenido no cambió **no escribe**: informa
`filas_nuevas=0`, `filas_actualizadas=0`, `filas_eliminadas=0` y
`estado=repetido`. Un documento corregido en el archivo se actualiza en su
lugar (`estado=actualizado`, `filas_actualizadas=1`) y **no** se duplica: la
clave natural es `documento_id`.

**La huella no certifica nada por sí sola.** Toda corrida compara, además del
hash, el conjunto de `documento_id` de la tabla con el del archivo:

| Situación de la tabla frente al archivo | Carga por omisión | `--reparar` |
|---|---|---|
| Igual | `estado=repetido`, sin escribir | igual que la carga por omisión |
| Faltan documentos | los inserta (`estado=nuevo`) | ídem |
| Documentos cambiados | los actualiza (`estado=actualizado`) | ídem |
| Faltan y cambiaron | `estado=mixto` | ídem |
| Solo cambian los metadatos | `estado=metadatos` | ídem |
| **Sobran documentos** (el archivo ya no los tiene) | **`estado=divergente`, código `1`, no escribe nada** y nombra los ids que faltan y los que sobran | los elimina y converge: `estado=reparado`, `filas_eliminadas=N` |

`huella_sha256` solo se escribe cuando la corrida converge: si la tabla tiene
filas que el archivo no tiene, la huella **no** se actualiza, porque no puede
certificar un conjunto que no es el archivo.

Idempotencia sin `lote_importacion`: la huella es el SHA-256 de la forma
canónica del JSON (UTF-8 sin BOM, sin depender de la indentación ni del orden de
claves y con los documentos ordenados por `id`), guardada en
`base_conocimiento.huella_sha256`. Mismo contenido ⇒ misma huella ⇒ ninguna
escritura, siempre que los conjuntos de ids coincidan.

La validación es la de `AGENT.md` §6.2 y es **la misma** que usa el lector
(`app.servicios.documentos.cargar_base_conocimiento_archivo`): IDs con formato
`DOC-\d{3}` y únicos, presencia de `DOC-001`…`DOC-005`, campos de texto no
vacíos y `fuente_url` http(s). Corre **antes** de conectar, así que un catálogo
inválido sale con código `1`, `stderr` con `error | agentes/base_conocimiento.json | <motivo>` y
**no deja ninguna fila ni metadatos escritos**. Un fallo del motor revierte la
transacción completa: nunca queda una carga parcial, tampoco con `--reparar`.

`datasets/` es de solo lectura: el cargador no escribe, mueve ni regenera el
archivo.

### 2.1 Reparar una tabla derivada

Cuando la tabla tiene documentos que el archivo ya no contiene (o alguien
editó o borró filas a mano), la reparación es **una sola corrida opt-in**:

```bash
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets --reparar
```

Converge la tabla al archivo —inserta lo que falta, actualiza lo que cambió y
**elimina** lo que sobra— en **una** transacción: un fallo deja la tabla como
estaba. Es la única vía que borra filas; la carga por omisión no borra nunca y,
ante una fila sobrante, falla cerrada con `estado=divergente` y código `1`
nombrando los ids. Corrida observada sobre una base desechable (deriva
provocada: `DOC-003` borrado y `DOC-999` insertado a mano):

```text
# antes: 8 filas, ids DOC-001…DOC-002,DOC-004…DOC-008,DOC-999
# carga por omisión → código 1, 0 escrituras, 8 filas (igual)
error | agentes/base_conocimiento.json | la tabla y el archivo no tienen los mismos documentos (faltan=DOC-003; sobran=DOC-999); no se escribió nada: vuelve a cargar con --reparar
catalogo | documentos=8 | filas_nuevas=0 | filas_actualizadas=0 | filas_eliminadas=0 | estado=divergente

# --reparar → código 0
catalogo | agentes/base_conocimiento.json | tabla=public.documento_conocimiento | documentos=8 | filas_nuevas=1 | filas_actualizadas=0 | filas_eliminadas=1 | estado=reparado | huella=<64 hex>
catalogo | documentos=8 | filas_nuevas=1 | filas_actualizadas=0 | filas_eliminadas=1 | estado=completo
# después: 8 filas, ids DOC-001…DOC-008
```

## 3. Comprobar que cargó

```bash
api/.venv/bin/python api/datos/cargar_documentos.py --directorio datasets --verificar
```

Salida esperada (código `0`):

```text
verificar | documentos | archivo=8 | db=8 | esperado=8 | estado=ok
verificar | requeridos | archivo=5 | db=5 | esperado=5 | estado=ok
verificar | contenido | archivo=8 | db=8 | esperado=8 | estado=ok
verificar | huella | archivo=<64 hex> | db=<el mismo hex> | estado=ok
verificar | controles=4 | estado=ok
```

`--verificar` solo lee (`READ ONLY`) y compara el archivo con la tabla:
número de documentos, presencia de los cinco requeridos, contenido documento a
documento y huella canónica. Lee las tablas directamente (no ejecuta la función
del API, que es solo para `api_app`). Detecta una carga parcial, una fila
editada a mano y también un documento **retirado del archivo**. Cualquier
diferencia sale como `estado=fallo` con código `1`; la reparación es
`--reparar` (§2.1).

La consulta directa del conteo, con el rol confiable:

```sql
select count(*) from public.documento_conocimiento;   -- 8
```

## 4. Cómo lo lee el servicio

`app.servicios.documentos.cargar_base_conocimiento` **no toma ruta**: la fuente
la decide el entorno y `BaseConocimiento.origen` dice cuál se usó. Orden de
precedencia, sin ambigüedad:

1. `conexion` explícita ⇒ lee la tabla por esa conexión.
2. `DATABASE_URL` configurada ⇒ lee la tabla con una conexión propia de solo
   lectura. **El archivo no se toca**: si la tabla está vacía o es
   inalcanzable, la carga falla y lo dice (fallo de despliegue, no una caída
   silenciosa al archivo).
3. Sin `DATABASE_URL` ⇒ lee el archivo versionado por omisión
   (`documentos.RUTA_CATALOGO_POR_OMISION`, que en la imagen es
   `/app/datasets/agentes/base_conocimiento.json`) y lo declara en
   `BaseConocimiento.origen = "archivo"`. Es el entorno **sin base**: pruebas
   unitarias, la capa pura de `api/evaluacion/evaluar.py` y la validación
   offline del JSON.

Forzar un archivo concreto es cosa de `cargar_base_conocimiento_archivo(ruta)`,
que siempre honra la ruta recibida. Hay una sola forma de pedir el archivo,
para que el argumento no sea nunca un adorno.

La caída al archivo es explícita y estrecha a propósito: existe para los
entornos sin base y se declara en `origen`, no para tapar una carga rota.

La tabla se lee por la única función acotada, `public.documentos_conocimiento()`,
que devuelve el catálogo con la **misma forma que el archivo** (`nombre`,
`version`, `tipo`, `descripcion`, `documentos[]` con `id`, `categoria`,
`pregunta`, `respuesta`, `preguntas_alternativas`, `alias` y `fuente_url` cuando
existe), ordenado por `documento_id`, o `NULL` si el catálogo no está cargado.
El lector revalida lo que llega y construye el índice con el mismo código que
con el archivo, así que una diferencia de comportamiento no puede pasar
inadvertida.

## 5. Permisos y RLS

- RLS **activa** en `base_conocimiento` y `documento_conocimiento`, **sin
  políticas**: el acceso directo falla cerrado (`AGENT.md` §8).
- `api_app` (el rol del API) **no** tiene privilegios de tabla: solo `EXECUTE`
  sobre `public.documentos_conocimiento()`.
- El rol confiable (`service_role` o el dueño de las migraciones) tiene
  `SELECT`, `INSERT` y `UPDATE` sobre las dos tablas, y `DELETE` **solo** sobre
  `documento_conocimiento`: es la única capacidad extra y existe únicamente para
  `cargar_documentos.py --reparar`. No ejecuta la función del API (lee las tablas
  directamente, también en `--verificar`).
- `anon` y `authenticated` no reciben ningún privilegio sobre estos objetos; los
  default ACL del proyecto no se tocan.

La función se ejecuta como el **dueño de las tablas** (`SECURITY DEFINER`) y las
tablas tienen RLS activa pero **sin FORCE**: el dueño no evalúa políticas, así
que la función ve el catálogo completo. Es la suposición que deja anotada la
migración: si se aplicara con un rol que no fuera dueño, la función tendría que
crearse (o cambiarse de dueño) con ese rol.

La función no mira claims a propósito: el catálogo es texto de ayuda al pasajero
(`AGENT.md` §6.2), no un dato personal ni de un aeropuerto, así que no hay fila
que acotar por identidad. Lo que lo acota es el privilegio.

## 6. Cuándo algo falla

| Síntoma | Causa | Qué hacer |
|---|---|---|
| `error \| agentes/base_conocimiento.json \| …` con código `1` | El archivo no valida §6.2 (ID duplicado o mal formado, documento requerido ausente, campo vacío, `fuente_url` no http) | Corregir el archivo; nunca se escribió nada |
| `error \| agentes/base_conocimiento.json \| falta DATABASE_URL …` | El proceso no tiene DSN | Exportar `DATABASE_URL` con el rol confiable (§2) |
| `public.documento_conocimiento: el catálogo no está cargado en la base` | Un servicio desplegado con `DATABASE_URL` y la tabla vacía | Cargar el catálogo (§2); la ruta del Copiloto no cae al archivo |
| `verificar \| … estado=fallo` | Carga parcial, fila editada a mano o documento retirado del archivo | Reparar con `--reparar` (§2.1) y volver a verificar |
| `catalogo \| … estado=divergente` con código `1` | La tabla tiene documentos que el archivo ya no contiene | `--reparar` (§2.1); la corrida por omisión no borra y no escribe nada |
| La migración `017` no aplicada | La cadena no se aplicó completa | `api/datos/aplicar_esquema.sh` (§2 de `APLICACION.md`), paso 17 |

El cargador por omisión nunca usa `TRUNCATE` ni borra filas; `--reparar` es la
única vía que elimina, y lo hace dentro de una transacción. La migración no
tiene «hacia abajo»: como el resto de la cadena, volver atrás significa recrear
la base y aplicar de nuevo (`APLICACION.md` §6).
