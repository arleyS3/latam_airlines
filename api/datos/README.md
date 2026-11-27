# `api/datos/` · importador idempotente de los CSV semilla

Herramienta local de T04 (`odd/tasks/backend-equipaje.md`, spec **S6**): carga los
siete CSV de `datasets/base/` y `datasets/busqueda/` en Postgres con psycopg 3,
en el orden que respeta las claves foráneas:

```
vuelo → equipaje → nodo → conexion → evento_escaneo → incidencia → caso_busqueda
```

Con `--incluir-alertas` (*opt-in* de T07 · S6) añade un octavo archivo,
`datasets/agentes/alertas.csv` → `public.alerta`, **después** de
`caso_busqueda` (su FK compuesta exige el caso ya cargado):

```
… → caso_busqueda → alerta
```

Sin la bandera nada cambia: la corrida sigue publicando los siete archivos y su
salida documentada.

Reglas que garantiza (`AGENT.md` §7.2 y §7.3):

- **Hash canónico** por archivo: UTF-8 sin BOM, LF, sin líneas vacías y filas
  ordenadas. El mismo contenido da el mismo SHA-256 en cualquier máquina.
- **Una transacción por archivo**: las filas entran con `COPY … FROM STDIN` a una
  tabla temporal y un `INSERT … ON CONFLICT (<clave natural>) DO NOTHING`. Nunca
  hay `TRUNCATE` ni borrado. El archivo de alertas reutiliza ese mismo camino, sin
  código de carga propio.
- **Idempotencia**: si el hash ya está en `public.lote_importacion` se informa
  `filas_nuevas=0` y no se escribe nada.
- **Atomicidad**: un fallo de validación revierte ese archivo completo y deja
  `lote_importacion` intacto; los archivos anteriores siguen cargados.
- **Paridad en dos niveles**: `--verificar` compara los totales de `AGENT.md` §7.3
  **y** sus desgloses (estados de incidencia, ruta `SCL → LIM`, lecturas
  confirmadas y aeropuerto de los casos), de modo que un reparto distinto con el
  total intacto también falla. Con `--incluir-alertas` valida además las alertas
  reales por su propio conteo (30) y su reparto 20 `SCL` / 10 `LIM`, contados
  sobre `public.alerta` —no sobre los casos que las originan—.
- `datasets/` es de solo lectura: el importador nunca modifica los CSV.

## Entorno local (psycopg 3)

> **El catálogo del Copiloto usa el mismo entorno y el mismo `DATABASE_URL`.**
> `api/datos/cargar_documentos.py` carga
> `datasets/agentes/base_conocimiento.json` en `public.documento_conocimiento`
> (idempotente, con `--seco` y `--verificar`), y desde
> `api/migraciones/017_documento_conocimiento.sql` el servicio lee el catálogo
> de esa tabla y no del archivo. Su contrato completo está en
> `api/datos/DOCUMENTOS.md`; el orden del despliegue, en `APLICACION.md` §3.2.

El driver se fija en `AGENT.md` §3 (psycopg 3). El entorno es *project-local*,
ignorado por git y sin instalaciones globales:

```bash
python3 -m venv api/datos/.venv
api/datos/.venv/bin/python -m pip install "psycopg[binary]>=3.2"
```

La conexión llega **solo** por la variable de entorno `DATABASE_URL`
(`AGENT.md` §3). No hay bandera que la acepte por argumentos y nunca se imprime:
los mensajes de error se sanean antes de salir (sin host, usuario, clave ni URL).

Defínala en el entorno de la shell con la cadena de conexión de su Postgres
local, por ejemplo `postgresql://postgres@127.0.0.1:5432/<base_local>`.
El literal de la variable no se versiona en el repositorio.

Nunca se usa una base viva ni credenciales de la nube desde este repositorio: el
destino es un Postgres local desechable (el de las pruebas es un contenedor con
`--rm`, auth `trust` y puerto publicado solo en `127.0.0.1`).

## Modos

```bash
# 1. Dry-run: imprime el plan y no abre conexión.
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets --seco

# 2. Solo lectura: transacción READ ONLY con los conteos y desgloses de §7.3.
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets --verificar

# 3. Carga real: una transacción por archivo.
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets

# 4. Cualquiera de los tres modos, añadiendo las alertas reales de la rampa.
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets --incluir-alertas --seco
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets --incluir-alertas
api/datos/.venv/bin/python api/datos/importar.py --directorio datasets --verificar --incluir-alertas
```

Salida estable (` | ` como separador), pensada para pruebas y registros:

```
seco | base/vuelos.csv | tabla=public.vuelo | filas=200 | hash=<sha256>
seco | archivos=7 | filas=69139 | escritura=ninguna

lote | base/vuelos.csv | tabla=public.vuelo | filas=200 | filas_nuevas=200 | estado=nuevo | hash=<sha256>
lote | archivos=7 | filas_nuevas=69139 | estado=completo

verificar | vuelo | csv=200 | db=200 | esperado=200 | estado=ok
verificar | incidencia | csv=318 | db=318 | esperado=318 | estado=ok
verificar | conexion_activa | csv=32 | db=32 | esperado=32 | estado=ok
desglose | incidencia_en_investigacion | csv=110 | db=110 | esperado=110 | estado=ok
desglose | incidencia_resuelta | csv=208 | db=208 | esperado=208 | estado=ok
desglose | vuelo_scl_lim | csv=200 | db=200 | esperado=200 | estado=ok
desglose | evento_confirmado | csv=58545 | db=58545 | esperado=58545 | estado=ok
desglose | caso_busqueda_scl | csv=20 | db=20 | esperado=20 | estado=ok
desglose | caso_busqueda_lim | csv=10 | db=10 | esperado=10 | estado=ok
verificar | controles=7 | desglose=6 | estado=ok
```

Primero van las siete líneas `verificar` de control, luego las seis `desglose` y
el resumen final. Un desglose distinto marca `estado=fallo` en su línea y en el
resumen, y la corrida sale 1 aunque todos los totales coincidan.

Con `--incluir-alertas` la salida crece **al final** de cada bloque, sin alterar
el orden publicado de los siete archivos:

```
seco | agentes/alertas.csv | tabla=public.alerta | filas=30 | hash=<sha256>
seco | archivos=8 | filas=69169 | escritura=ninguna

lote | agentes/alertas.csv | tabla=public.alerta | filas=30 | filas_nuevas=30 | estado=nuevo | hash=<sha256>
lote | archivos=8 | filas_nuevas=30 | estado=completo

verificar | alerta | csv=30 | db=30 | esperado=30 | estado=ok
desglose | alerta_scl | csv=20 | db=20 | esperado=20 | estado=ok
desglose | alerta_lim | csv=10 | db=10 | esperado=10 | estado=ok
verificar | controles=8 | desglose=8 | estado=ok
```

Repetir la importación del mismo contenido informa `filas_nuevas=0` y
`estado=repetido` en cada archivo, también para las alertas; los `hash=` no
cambian entre corridas.

`public.alerta` la crea `api/migraciones/003_alerta.sql` (que a su vez necesita
`002_rls.sql`), así que la bandera exige una base con las migraciones 001, 002 y
003 aplicadas; los siete archivos de siempre siguen funcionando con 001 sola.
Las pruebas que cargan alertas aplican las tres.

## Fallos: preflight, transacción y conexión

Hay tres momentos distintos de fallo y cada uno se informa distinto. Todos
tienen código de salida 1.

| Momento | Qué falla | Salida observada |
|---|---|---|
| Preflight (antes de conectar) | directorio o archivo ausente, archivo no UTF-8, vacío o sin cabecera, cabecera inesperada, número de campos, clave natural vacía o duplicada | `stderr`: una línea `error \| <directorio> \| <detalle>`; `stdout` vacío; **no** hay resumen `lote` ni escritura parcial |
| Transacción del archivo | violación de FK, `CHECK`, formato o cualquier error de Postgres al cargar | `stderr`: `error \| <archivo> \| <detalle saneado>`; `stdout`: los archivos ya completos y el cierre `lote \| archivos=N \| filas_nuevas=M \| estado=detenido`; ese archivo se revierte y no deja fila en `lote_importacion` |
| Conexión | `DATABASE_URL` ausente o Postgres inalcanzable | `stderr`: `error \| <directorio> \| <detalle saneado>`; `stdout`: `lote \| archivos=0 \| filas_nuevas=0 \| estado=detenido` |

Matices observados del preflight, tal como se comporta hoy:

- Recorre los siete archivos en el orden de carga y **valida la forma, no la
  integridad referencial**: una FK rota no se ve aquí, se ve en la transacción
  del archivo (por eso el segundo caso sí llega a cargar cinco archivos).
  Con `--incluir-alertas` el preflight recorre ocho archivos y el octavo es
  `agentes/alertas.csv`.
- El mensaje **no nombra el archivo** en los errores de cabecera, campos o clave
  (solo el directorio); la única excepción es `no existe <ruta>`, que trae la
  ruta completa.
- El número de línea se refiere al **archivo canónico** (filas ordenadas, sin
  BOM), no al orden de las filas en disco: un duplicado de `SCL01` en
  `nodos.csv` se informa como `línea 10` porque la forma canónica ordena `LIM…`
  antes que `SCL…`.
- `--seco` y `--verificar` hacen el mismo preflight antes de decidir si conectan,
  así que un CSV inválido falla igual en los tres modos.

`--verificar` sale 1 si algún control o desglose no coincide con `AGENT.md`
§7.3, y sigue siendo solo lectura: no escribe lotes ni filas.

## Límites de la evidencia de paridad

`--verificar` es evidencia **agregada**, no una prueba de igualdad fila a fila:

- Compara totales y seis desgloses contra §7.3. Un cambio que conserva todos los
  agregados contados pasa inadvertido: por ejemplo editar `fecha_hora_utc`,
  `tecnologia`, `peso_kg`, `x_m`/`y_m`, `distancia_m` o `tiempo_min`, o
  intercambiar valores entre dos filas de la misma categoría. Detectarlo exige
  huella por fila, fuera de esta unidad.
- No compara el `hash_sha256` de los CSV con `lote_importacion`: un conjunto
  importado de un contenido anterior que conserve los mismos agregados se
  informa igualmente `estado=ok`. El hash solo decide idempotencia al importar.
- `csv=` se calcula del CSV canónico y `db=` de la base: coincidir no demuestra
  que las filas de la base provengan de ese CSV, solo que el agregado coincide.
- `evento_confirmado` es hoy una guarda hacia adelante: el `CHECK` del esquema
  (`evento_resultado_catalogo`) solo admite `CONFIRMADO`, así que el desglose
  equivale al total hasta que el catálogo admita otras lecturas.
- La tabla `alerta` solo se importa con `--incluir-alertas`: sin la bandera,
  `--verificar` sigue midiendo el reparto 20/10 sobre `caso_busqueda`, que es el
  origen de las alertas en el corte. Con la bandera se añaden los controles
  propios de la tabla `alerta` (`alerta`, `alerta_scl`, `alerta_lim`), contados
  sobre `public.alerta`: un caso de más no los satisface, y una alerta mal
  clasificada no se compensa con el total de casos.
- Las alertas cargadas tampoco se comparan fila a fila: la paridad del octavo
  archivo es de conteo y reparto de aeropuerto, no de igualdad de cada fila.
- Con `--incluir-alertas`, el preflight exige `agentes/alertas.csv`; sin la
  bandera ese archivo no se lee y su ausencia no afecta a la corrida.

## Pruebas

```bash
python3 -m unittest discover -s api/pruebas/importacion -v
```

Requieren Docker con la imagen local `postgres:16-alpine` (nunca se descarga):
levantan un Postgres desechable por módulo y una base nueva por prueba. Si falta
Docker o el entorno con psycopg, se omiten con motivo explícito. La clase de
alertas aplica además `002_rls.sql` y `003_alerta.sql` en su base desechable; el
resto sigue aplicando solo `001_esquema.sql`.
