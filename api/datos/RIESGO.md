# `api/datos/RIESGO.md` · puntaje de riesgo: almacenamiento y publicación observada

Uso y contrato de `api/migraciones/005_puntaje_riesgo.sql`,
`api/migraciones/007_publicacion_riesgo.sql`,
`api/migraciones/012_metricas_modelo.sql` y
`api/migraciones/019_riesgo_simulacion.sql`, la rebanada SQL de **T16** y **T25**
(`odd/tasks/backend-equipaje.md`, specs **S7**, **S8** y **S5**) y del puntaje
vivo de la simulación (**S2 · T3** de `odd/tasks/simulacion-svm.md`), con la
norma de `AGENT.md` §5.4, §6.1, §7.1 y §8.

`005` y `007` **no** publican la ruta HTTP, **no** entrenan ni infieren, **no**
cargan puntajes y **no** tocan `api/app`, `datasets/` ni el importador.
Dejan listo el almacén del margen SVM y la **única** lectura acotada que la ruta
`GET /api/v1/rampa/alertas/{id}` podrá consumir. La composición del sobre y el
cableado del router son unidades posteriores.

El lote offline que sí escribe esas tablas es la CLI `api/ml/publicar.py`
(ver §6): reproduce el protocolo del cuaderno con `api/ml/riesgo.py`, inserta un
puntaje por maleta de la partición de prueba y registra la evidencia de
publicación **después** del `COMMIT`, en otra transacción. Su uso y su resumen
están documentados en `api/ml/README.md`.

## 1. Objetos que instalan

| Objeto | Migración | Qué es |
|---|---|---|
| `public.puntaje_riesgo` | `005` | Una fila por par `(equipaje_id, vuelo_id)`: `puntaje` (margen SVM, no probabilidad), `umbral` (fijado por F2 en validación), `modelo`, `version_modelo`, `procedencia`, `particion`, `corte_utc` y `disponible_desde`. Margen y umbral finitos, solo partición `prueba` (held-out). Append-only. |
| `public.puntaje_riesgo.txid_insercion` | `007` | `xid8` de la **transacción de nivel superior** que insertó la fila. Lo fija la base con `pg_current_xact_id()` en un disparador `BEFORE INSERT`; el escritor no lo declara. Nulo en filas anteriores a `007`. |
| `public.publicacion_puntaje_riesgo` | `007` | Evidencia inmutable de que un publicador confiable **observó el puntaje ya confirmado**: una fila por par con `txid_insercion_puntaje` (qué inserción se observó) y `observado_en` (instante real del `INSERT` de la evidencia). Append-only. |
| `public.riesgo_publicado_alerta(text)` | `007` | Única lectura del detalle de puntaje: por identificador de alerta, con las guardas de §4. Devuelve la variante `disponible: true` de §5.4 o `NULL`. |
| `public.candidatos_puntaje_simulacion(integer)` | `019` | Única lectura de candidatos vivos: maletas `GENERADOR` con corte alcanzado, sin puntaje y con escaneo confirmado al corte. Devuelve manifiesto, vuelo y escaneos observados (nunca posteriores), acotado por el límite. Ver §9. |
| `public.publicar_puntaje_simulacion(text,text,double precision,double precision,text)` | `019` | Única escritura del margen vivo: deriva el corte del vuelo, fuerza `SIMULACION_VIVO`/`vivo`, no acepta instantes y es idempotente. Ver §9. |
| `public.confirmar_publicacion_simulacion(text,text)` | `019` | Única evidencia de publicación viva: la base fija `observado_en` con `clock_timestamp()`, una vez por par. Ver §9. |
| `public.publicaciones_puntaje_simulacion_pendientes(integer)` | `019` | Filas vivas sin evidencia de su inserción, para reparar una confirmación interrumpida de forma acotada. Ver §9. |
| `public.metricas_modelo` | `012` | Auditoría de solo anexado del **lote publicado** del modelo: una fila por `(modelo, version_modelo, particion, umbral)` con las filas de las tres particiones, F2 y AP de validación, los conteos observados de puntajes y evidencias y `calculado_en` del servidor. Ver §8. |
| `public.metricas_modelo_ultimas()` | `012` | Única lectura de la auditoría: el último lote publicado, solo para `operador` y `presentador`, con la bandera `puntajes_legibles` y ningún dato por fila. Ver §8. |

Ninguna de las dos tablas concede nada a `api_app`; la función es la única
capacidad. `service_role` (lote offline y publicador confiable, §8) conserva el
`SELECT`/`INSERT` del puntaje que dio `005` y recibe `SELECT`/`INSERT` de la
evidencia, sin `UPDATE` ni `DELETE`.

## 2. Orden de aplicación

```bash
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/005_puntaje_riesgo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/007_publicacion_riesgo.sql
# 012 va después de las migraciones anteriores (orden de DESPLIEGUE.md)
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/012_metricas_modelo.sql
# 019 va después de 004, 005, 007 y 010 (reloj del generador); ver §9 y DESPLIEGUE.md §2
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/019_riesgo_simulacion.sql
```

Cada migración se aplica una sola vez, en su propia transacción. `007` depende
de `005` (tabla del puntaje) y de `003` (tabla de alertas) y **no** de
`004_simulacion.sql` ni de `006_consultas.sql`: no lee ni crea sus objetos. La
prueba arranca la base con `001`, `002`, `003`, `005` y `007` solas para
demostrarlo. `019` sí depende de `004` (`public.sesion_confiable()`), `005`,
`007` y `010` (`public.generador_estado`), y se aplica **después** de ellas. `012` depende solo de `001` y `002`: `alerta` (`003`) y las tablas
del puntaje (`005`/`007`) son opcionales para ella (si faltan,
`puntajes_legibles` es `false`).

## 3. Qué prueba `observado_en` y qué no

`005` registra `disponible_desde` con `clock_timestamp()` y advierte, con
precisión, que ese instante es solo una **cota inferior de publicación**: la fila
no es visible hasta el `COMMIT`, y una transacción revertida igual deja el
instante escrito. Servir `disponible: true` con esa columna sola afirmaría algo
que el almacén no probó.

`007` aporta la prueba que faltaba:

1. Al insertar el puntaje, la base captura el `xid8` de la transacción de nivel
   superior (`pg_current_xact_id()`). Una subtransacción (`savepoint`) **no**
   cambia ese valor.
2. El publicador, en **otra** transacción, inserta la evidencia. El disparador
   lee el puntaje; bajo MVCC esa fila solo es visible si su transacción ya
   confirmó, y el `xid` leído tiene que ser distinto del `xid` del publicador
   (si es el mismo, la evidencia se rechaza con `23514`).
3. `observado_en` se toma con `clock_timestamp()` **después** de esa lectura,
   dentro de la misma ejecución del disparador, así que el instante registrado
   es posterior al `COMMIT` del puntaje.

La lectura del disparador corre como dueño de la migración (`SECURITY DEFINER`),
pero el rol no cambia la instantánea: la lectura sigue ocurriendo en la
instantánea de la transacción del publicador, que es justo lo que hace
probatoria la visibilidad. El `SECURITY DEFINER` solo evita que la validación
dependa de los privilegios o del `search_path` del escritor.

Qué **sí** prueba: que una sesión de base de datos con privilegio de escritura
—el publicador offline confiable— observó la fila del puntaje ya comprometida, y
en qué instante real del servidor lo hizo. El escritor no puede declararlo: el
disparador sobrescribe `observado_en`, `txid_insercion_puntaje` y
`txid_insercion`.

Qué **no** prueba (no se debe leer de más):

- **No** prueba publicación HTTP: no prueba que el API haya servido el puntaje,
  ni que un cliente lo haya visto, ni que el proceso del publicador fuese
  confiable más allá de su `ACL`. La confianza la da el privilegio de escritura;
  el instante solo prueba la observación de la fila comprometida.
- **No** prueba que el puntaje esté bien calculado: eso lo declaran `modelo`,
  `version_modelo`, `particion` y `corte_utc` de `005`, y el umbral lo fija la
  validación del modelo, no esta tabla.
- **No** prueba nada frente a un `superusuario` que desactive disparadores o
  reescriba el reloj del servidor: ese no es el modelo de amenaza de §8. La
  frontera es la `ACL` (ningún rol del API escribe aquí) y los disparadores del
  motor.
- **No** se retrocede el instante: no hay `default` ni valor aceptado del
  escritor, y un `UPDATE` o `DELETE` de la evidencia se rechaza (`23514`). La FK
  al puntaje, además, impide borrar la fila observada.

Capacidad del motor local (Postgres 16): `xid8`, `pg_current_xact_id()` y la
visibilidad MVCC son suficientes para probar el `COMMIT` previo con la
argumentación de arriba, así que **no hace falta debilitar la regla ni cerrar
una brecha de versión**. La única limitación es la semántica ya descrita: prueba
observación, no publicación HTTP.

## 4. El lector acotado

```sql
select public.riesgo_publicado_alerta('ALT-00011');
```

`SECURITY DEFINER`, `search_path = pg_catalog` y objetos calificados: un
`search_path` hostil del llamador no puede redirigir la consulta. Solo `api_app`
tiene `EXECUTE`; `api_app` **no** tiene privilegios de tabla sobre
`puntaje_riesgo` ni sobre la evidencia, y no existe ninguna consulta de puntajes
abierta al API.

Recibe **solo** el identificador de alerta y devuelve la variante
`disponible: true` de §5.4 —`disponible`, `puntaje`, `umbral`, `supera_umbral`,
`modelo`, `corte_utc`— con `corte_utc` en ISO-8601 UTC con `Z` y segundos.
`supera_umbral` es `puntaje >= umbral` (inclusivo): **informa, no decide**; la
revisión la ordena el operador.

Devuelve `NULL` en cualquiera de estos casos, sin distinguir el motivo (no hay
oráculo de existencia ni de alcance):

| Guarda | Regla |
|---|---|
| Identificador | Forma `ALT-\d{5}`; nulo o mal formado ⇒ `NULL`. |
| Rol | Exactamente `operador` desde `app_metadata.rol` (§8). `pasajero`, `presentador`, roles fuera del catálogo, ausencia de claims y un rol solo en `user_metadata` nunca reciben puntaje. |
| Aeropuerto | `app_metadata.aeropuerto` del catálogo (`SCL` o `LIM`) e **igual** al aeropuerto de la alerta. |
| Visibilidad al corte | La alerta existe y `fecha_alerta_utc <= seguridad.corte_utc()`: el mismo corte por transacción que aplican las políticas de `002`/`003`. Una alerta futura o ya fuera del alcance queda en `NULL`. |
| Par exacto | El puntaje coincide en `equipaje_id` **y** `vuelo_id` con la alerta; el de otro equipaje o el de otro vuelo jamás se filtra. |
| Procedencia | `modelo = 'SVM-RBF-C0.1'` y uno de los dos pares cerrados: `(LOTE_OFFLINE, prueba)` del lote histórico o `(SIMULACION_VIVO, vivo)` del puntaje vivo de `019` (ver §9). Un par mezclado se rechaza en la tabla. |
| Prueba de transacción | `txid_insercion is not null` y la evidencia observó **exactamente** esa inserción (`txid_insercion_puntaje = txid_insercion`). |
| Evidencia | Existe la fila de `publicacion_puntaje_riesgo` del par. |
| Corte de las variables | `corte_utc <= fecha_alerta_utc` (§6.1, inclusivo). |
| Observación | `observado_en <= fecha_alerta_utc` (inclusivo). |

La comparación de `corte_utc` es consecuencia de las otras guardas en un reloj
monótono (`disponible_desde >= corte_utc` en `005`, `observado_en >=
disponible_desde` en el disparador y `observado_en <= fecha_alerta_utc`), pero se
mantiene **explícita**: es la regla de §6.1 y no debe depender de una cadena de
inferencias.

## 5. Estado real: tablas vacías y servicio cerrado

Las dos tablas **nacen vacías** y las migraciones no cargan ningún puntaje
medido ni generado: no ejecutan inferencia, no leen `datasets/derivados/` y no
inventan disponibilidad histórica. El importador (§7.2) tampoco escribe
`puntaje_riesgo`. Quien las llena es el lote offline `api/ml/publicar.py` (§6),
siempre de forma explícita y contra un destino declarado por entorno.

Consecuencia deliberada de la guarda de observación: `observado_en` es un
instante real del servidor tomado **al publicar**. Solo una alerta cuya marca
histórica sea igual o posterior a esa observación puede recibir
`disponible: true`. Las alertas históricas del piloto son anteriores, así que
hoy el detalle sigue publicando la variante `disponible: false` con su `motivo`
—la que ya compone `api/app/servicios/riesgo.py`—: **servir el puntaje está
cerrado para esas alertas** hasta que exista un lote offline que publique antes
del corte de la alerta que corresponda. No se relaja la regla para «hacer
aparecer» puntajes; el publicador tampoco la relaja: informa en su resumen
cuántas alertas podrían leer un puntaje hoy, y con la semilla histórica ese
número es `0`.

## 6. El publicador confiable: comando y orden exacto

La escritura no es del API. El lote offline del modelo es
`api/ml/publicar.py` (dependencias y entorno en `api/ml/README.md`):

```bash
# 1) plan sin conexión: calcula el lote y no toca ninguna base
api/ml/.venv/bin/python api/ml/publicar.py --seco

# 2) publicación real: el DSN va SOLO por entorno, nunca por argumentos
export PUNTAJE_RIESGO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
api/ml/.venv/bin/python api/ml/publicar.py

# 3) la misma publicación, con la auditoría de métricas del lote (012)
api/ml/.venv/bin/python api/ml/publicar.py --metricas
```

Reglas del comando:

- El DSN se lee **solo** de `PUNTAJE_RIESGO_DSN`. No hay bandera que lo acepte,
  nunca se imprime y los errores de conexión y de SQL se sanean. La regla es **no
  reutilizar la conexión del API**: se niega cuando el destino tiene el mismo
  host normalizado, puerto, base y usuario que `DATABASE_URL`, y **permite la
  misma base con un rol propio** (el flujo de `api/datos/APLICACION.md` §3.3). Un
  destino que no se puede comparar también se niega, nombrando el motivo, y sin
  `DATABASE_URL` en la terminal la guarda queda inerte. Detalle y mensajes:
  `api/ml/publicar.py`.
- `--seco` calcula el lote y no conecta; los campos de escritura salen en
  `null` y `escrituras` en `0`.
- `--metricas` es **opt-in**: agrega la auditoría del lote en
  `public.metricas_modelo` (§8) después del `COMMIT` de la evidencia. Sin la
  bandera (o con `--sin-metricas`, su escapatoria explícita) el publicador no
  toca la auditoría y una base sin `012` sigue publicando puntajes.
- Códigos de salida: `0` resumen emitido; `2` datos malformados (o uso
  inválido); `3` entorno o base (falta el DSN, falta `psycopg` 3, falta el
  entorno del lote, no se pudo conectar o la publicación falló).
- Con `service_role` (o el rol propietario de la migración si `service_role` no
  existiera en la base local) el publicador necesita `SELECT`/`INSERT` en
  `puntaje_riesgo` y en la evidencia —lo que conceden `005`/`007`— y lectura de
  `alerta` para contar en su resumen las alertas que podrían leer un puntaje.

**Orden exacto, que es un requisito y no una optimización:**

1. **Transacción 1**: `INSERT` de un puntaje por maleta de la partición de
   prueba, con `corte_utc` igual al `fecha_corte_utc` de su fila, `modelo =
   SVM-RBF-C0.1`, `version_modelo` derivada del entorno fijado, `procedencia =
   LOTE_OFFLINE` y `particion = prueba`. La CLI **no** declara
   `disponible_desde` ni `txid_insercion` (los fija la base) y usa `ON CONFLICT
   DO NOTHING`: repetir la corrida no duplica ni reescribe.
2. **`COMMIT` de la transacción 1.** Hasta aquí no hay ninguna evidencia
   registrada.
3. **Transacción 2**, distinta y posterior: `INSERT` de la evidencia en
   `public.publicacion_puntaje_riesgo` con solo el par; el disparador valida la
   observación y fija `observado_en`.
4. **Transacción 3**, solo con `--metricas` y siempre después del `COMMIT`
   anterior: `INSERT` de la fila de auditoría en `public.metricas_modelo` con
   el informe del lote y los conteos **leídos** del almacén. La clave única
   `(modelo, version_modelo, particion, umbral)` con `ON CONFLICT DO NOTHING`
   hace idempotente la repetición, y `calculado_en` lo fija la base.

Nunca las dos primeras escrituras en la misma transacción (ni dentro de una
subtransacción): el disparador de `007` la rechaza con `23514` porque en ese
instante el puntaje no estaba confirmado. La CLI ejecuta cada paso con su propia
transacción de nivel superior, en ese orden, y no emite `UPDATE` ni `DELETE`.

Equivalente SQL de lo que hace la CLI, para revisión:

```sql
-- Transacción 1: el lote inserta el puntaje (disponible_desde y txid_insercion
-- los fija la base; corte_utc, margen, umbral, modelo y partición los declara
-- el lote).
insert into public.puntaje_riesgo (
    equipaje_id, vuelo_id, puntaje, umbral,
    modelo, version_modelo, procedencia, particion, corte_utc)
values ('BAG-000040', 'VUE-0001', -0.4127, -0.2381,
        'SVM-RBF-C0.1', 'sk1.9.1-py3.12.3-c0.1', 'LOTE_OFFLINE', 'prueba',
        '2026-09-02T10:30:00Z')
on conflict (equipaje_id, vuelo_id) do nothing;
-- COMMIT

-- Transacción 2: el publicador confiable observa la fila ya confirmada.
insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id)
values ('BAG-000040', 'VUE-0001')
on conflict (equipaje_id, vuelo_id) do nothing;
-- COMMIT
```

Si las dos sentencias caen en la misma transacción (o en una subtransacción de
ella), la segunda falla con `23514` y no se escribe nada de la evidencia: el
puntaje no estaba confirmado al observarlo. Una fila anterior a `007` carece de
`txid_insercion` y también falla cerrada.

## 7. Pruebas

```bash
python3 -m unittest discover -s api/pruebas/riesgo_publicacion_db -v

# pruebas del lote offline que escribe estas tablas (necesitan psycopg 3)
api/.venv/bin/python -m unittest discover -s api/pruebas/ml -p "test_publicar.py" -v
```

La primera suite usa Postgres 16 desechable en Docker (sin red, sin puertos,
`--rm`), con `001`, `002`, `003`, `005` y `007` y fixtures **sintéticos**: no se
lee `datasets/`, no se ejecuta inferencia ni se carga ningún puntaje real. Cubre
rechazo en la misma transacción y en subtransacciones, publicación válida en dos
transacciones, puntaje heredado sin prueba, evidencia duplicada, evidencia
inexistente, observación posterior a la alerta, alerta futura al corte, par
desparejado, rol y aeropuerto incorrectos, tablas vacías al arrancar, reversión
de la evidencia, inmutabilidad, FK y preservación de `002`, `003` y `005`
(políticas, privilegios, checks y objetos ajenos).

La suite de la auditoría (T25) ejercita la ruta real y la migración `012`:

```bash
api/.venv/bin/python -m unittest discover -s api/pruebas/modelo_http -v
```

Cubre almacén vacío (`404` sin `ETag`), lectura de las métricas tras registrar
el lote, repetición sin duplicar, `operador`/`presentador` con acceso y
`pasajero` con `403` (y `NULL` en la función), ausencia de datos por fila,
`ETag`/`304`, solo anexado, `calculado_en` del servidor, RLS activa con
`api_app` sin privilegios de tabla y la bandera `puntajes_legibles` en sus dos
valores.

La segunda suite ejercita `api/ml/publicar.py` contra el mismo tipo de base
desechable (puerto solo en loopback) sembrada con los CSV históricos en solo
lectura: doble corrida idempotente, evidencia única por puntaje y registrada
solo tras el `COMMIT`, append-only en ambas tablas, nada publicado fuera de la
partición de prueba, la variante `disponible: true` solo para una alerta
sintética con fecha igual o posterior a `observado_en`, y las 30 alertas
históricas de la semilla en `NULL`. La mitad del modelo (lote y `--seco`) se
prueba con `api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v`;
el árbol separa `scikit-learn` (`api/ml/.venv`) de `psycopg` 3 (`api/.venv`), así
que cada corrida omite con motivo explícito la mitad que su intérprete no puede
ejercer.

## 8. Auditoría de las métricas publicadas (`012_metricas_modelo.sql`)

El informe del cuaderno predictivo —con qué datos se entrenó, qué F2 y qué AP
se midieron en validación y cuántos puntajes y evidencias quedaron— no se
guardaba en ninguna parte. `012` agrega **auditoría de solo lectura para el
servicio**:

- `public.metricas_modelo` guarda **una fila por lote publicado**, única por
  `(modelo, version_modelo, particion, umbral)`. `calculado_en` lo fija un
  disparador con `now()` (el escritor no lo declara) y `UPDATE`/`DELETE` se
  rechazan con `23514`. Los conteos `puntajes_publicados` y
  `evidencias_registradas` son observaciones del almacén (la evidencia nunca
  supera los puntajes).
- `public.metricas_modelo_ultimas()` es la **única** lectura: `security definer`
  con `search_path = pg_catalog`, devuelve el último lote (por `calculado_en`
  descendente) o `NULL` cuando no hay claims, el rol no es `operador` ni
  `presentador` (§8) o no se publicó nada. Incluye la bandera
  `puntajes_legibles`, que replica las guardas del lector de §4 (par exacto,
  procedencia held-out, prueba de transacción, corte y observación no
  posteriores a la alerta y alerta visible al corte): es un booleano del
  sistema, no un dato por fila. Si `005`/`007` no están instaladas, la bandera
  es `false` y la migración no falla.
- ACL: `api_app` **no** tiene privilegios de tabla (solo `EXECUTE` sobre la
  función) y RLS queda activa sin políticas, así que el acceso directo falla
  cerrado. `service_role` recibe `SELECT`/`INSERT` de la auditoría, sin
  `UPDATE` ni `DELETE`.

Lo sirve `GET /api/v1/modelo/metricas` (T25): sobre único, Bearer, cubo
compartido de lectura, `ETag`/`304`, `404 NO_ENCONTRADO` mientras no haya lote
publicado y **ningún** dato por fila —ni maletas, ni puntajes individuales, ni
umbrales de equipajes—. `pasajero` recibe `403 SIN_PERMISO` antes de abrir
conexión y la función acotada también le devuelve `NULL`.

### 8.1 Artefacto portable y cargador del despliegue (`T4`)

`012` no carga métricas y el publicador offline no siempre corre con la conexión
del despliegue. Para que un despliegue publique la auditoría **sin** darle al
lote la base viva, `api/ml/publicar.py` emite un artefacto y
`api/ml/cargar_metricas.py` lo aplica —la misma forma que `api/ml/kmeans.py` +
`api/ml/cargar_perfiles.py`—:

```bash
# 1) en el entorno del lote: publica contra SU almacén y emite el artefacto
export PUNTAJE_RIESGO_DSN="host=127.0.0.1 port=5432 dbname=latam_lote user=lote_offline"
api/ml/.venv/bin/python api/ml/publicar.py --metricas --exportar-destino /tmp/metricas_modelo.json

# 2) en el despliegue: plan y carga con su propio DSN
api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json --seco
export METRICAS_MODELO_DSN="$DSN_CONFIABLE"
api/.venv/bin/python api/ml/cargar_metricas.py --datos /tmp/metricas_modelo.json
```

- **Formato del artefacto (JSON, marca `metricas_modelo/1`).** Es una
transferencia tipada, no una tabla de texto: un objeto con las columnas de
`public.metricas_modelo` que el lote puede declarar —`modelo`, `version_modelo`,
`umbral`, `particion`, `filas_entrenamiento`, `filas_validacion`, `filas_prueba`,
`f2_validacion`, `ap_validacion`, `puntajes_publicados` y
`evidencias_registradas`— más la marca del formato. No viaja `calculado_en` (lo
fija el disparador del destino) ni `puntajes_legibles` (lo calcula la función
acotada del destino), y **no viaja ni una fila**: ni `equipaje_id`, ni
`vuelo_id`, ni un puntaje individual. `--exportar-destino` nunca sobrescribe un
archivo existente sin `--forzar` y se niega a escribir dentro de `datasets/`.
- **El cargador no adivina el destino.** Lee el DSN **solo** de
`METRICAS_MODELO_DSN`; nunca de `DATABASE_URL`, que solo se nombra para decir
que no se usa. Sin esa variable sale con código `3` y no escribe.
- **Valida completo antes de conectar.** Marca del formato, claves exactas
(ninguna de más), catálogo `SVM-RBF-C0.1`/`prueba`, formato de la versión,
umbral finito, F2 y AP en `[0, 1]`, filas positivas y `evidencias_registradas <=
puntajes_publicados` (los mismos `CHECK` de `012`). Un artefacto fuera de
contrato sale con código `2` y **no deja ninguna fila**.
- **Una transacción e idempotencia.** Un único `INSERT … ON CONFLICT (modelo,
version_modelo, particion, umbral) DO NOTHING`; repetir la carga informa
`insertados: 0` y no reescribe `calculado_en`. Si el destino no tiene `012`, el
cargador lo dice (`aplique 012_metricas_modelo.sql antes de cargar el artefacto`)
y no escribe: un despliegue incompleto no se convierte en «no hay métricas».
- **Qué es la publicación vigente.** `calculado_en` lo pone el servidor al
insertar y `metricas_modelo_ultimas()` sirve la fila de `calculado_en` más
reciente (`order by calculado_en desc, metrica_id desc`): el **último lote
cargado**, no uno arbitrario. El resumen del cargador publica esa fila en
`vigente` y dice si es la del artefacto cargado (`es_la_publicacion_vigente`),
así que recargar un lote anterior no reordena nada y el resumen lo declara.
- **Los conteos son del almacén del lote**, no del despliegue: el artefacto
describe lo que el publicador observó donde publicó. La bandera
`puntajes_legibles` se calcula en el despliegue con sus propias tablas de
puntaje, así que puede seguir en `false` aunque el lote declare puntajes
publicados. No se inventa disponibilidad al cargar métricas.
- **Antes y después, sin conducta intermedia.** Antes de la carga,
`GET /api/v1/modelo/metricas` responde `404 NO_ENCONTRADO`; después, `200` con
el lote cargado. El cargador escribe una fila de auditoría: no cambia el código
de la ruta ni su contrato.
- Pruebas: `api/pruebas/ml/test_cargar_metricas.py` (ruta `404` → carga →
`200`, idempotencia, vigencia, artefacto fuera de contrato, DSN ausente y
migración ausente, sobre el Postgres 16 desechable del arnés).

## 9. Puntaje vivo de la simulación (`019_riesgo_simulacion.sql` · S2 · T3)

Las maletas que fabrica `public.avanzar_simulacion_generador(...)` no pertenecen
a ninguna partición del CSV histórico: no tienen un lugar honesto en el lote
offline. `019` agrega la pieza que faltaba, **sin reescribir** `005` ni `007` y
sin degradar el comportamiento offline:

| Objeto | Qué hace |
|---|---|
| `public.puntaje_riesgo` | Adopta dos pares cerrados de procedencia: `(LOTE_OFFLINE, prueba)` —el lote histórico, idéntico— y `(SIMULACION_VIVO, vivo)` —el margen en vivo—. Un par mezclado falla con `23514`. `vivo` no es una partición de entrenamiento: `metricas_modelo` (`012`) sigue exigiendo `prueba`/`LOTE_OFFLINE`, así que una predicción viva no puede entrar en la auditoría del modelo. |
| `public.reloj_simulacion_generador()` | Instante **observado** de la operación viva: el mayor `generador_estado.reloj_utc` (`010`). Sin generador devuelve `NULL`; no se sustituye por `now()`. |
| `public.candidatos_puntaje_simulacion(p_limite)` | Única lectura del trabajo periódico. Solo maletas y vuelos `GENERADOR` con corte (`salida_programada_utc − 20 min`) ya alcanzado por el reloj, sin puntaje y con al menos un escaneo `CONFIRMADO` en o antes del corte. Devuelve manifiesto, vuelo y escaneos observados como `jsonb`, **solo** lecturas `<= corte`, y respeta `1…500`. Las maletas sin escaneo al corte (`NO_ELEGIBLE`) no son candidatas: el corte es fijo, un escaneo posterior nunca entra y la exclusión es terminal; no consumen el límite ni bloquean a las elegibles. |
| `public.publicar_puntaje_simulacion(equipaje, vuelo, puntaje, umbral, versión)` | Única escritura del margen vivo. Exige `sesion_confiable()` (dueño de migraciones, superusuario o `service_role`), identificadores y números finitos, versión con formato de `005`, maleta y vuelo del generador. **Deriva el corte del vuelo**, exige que el reloj observado y el reloj real lo hayan alcanzado, fuerza `SIMULACION_VIVO`/`vivo` e inserta con `ON CONFLICT (equipaje_id, vuelo_id) DO NOTHING`. Sin escaneo al corte devuelve `NO_ELEGIBLE` sin escribir; si el par ya es vivo devuelve `YA_PUBLICADO`; si tiene otra procedencia devuelve `AJENO` y no la toca. |
| `public.confirmar_publicacion_simulacion(equipaje, vuelo)` | Única evidencia de publicación viva. Solo admite una fila `SIMULACION_VIVO` e inserta en `publicacion_puntaje_riesgo`; el disparador de `007` fija `observado_en` con `clock_timestamp()` y exige otra transacción de nivel superior. Una sola observación por par. |
| `public.publicaciones_puntaje_simulacion_pendientes(p_limite)` | Lista acotada de filas vivas sin la evidencia de **su** inserción (`txid_insercion`), para que una corrida posterior repare una confirmación interrumpida sin duplicar. |
| `public.puntaje_simulacion_cuarentena` + `public.cuarentenar_puntaje_simulacion(equipaje, vuelo, motivo)` | Cuarentena operativa de una fila cuya proyección falló: motivo cerrado, corte derivado, backoff 15 min…24 h y revisión posterior. No es un puntaje y no marca la fila como puntuada; el publicador borra la cuarentena al publicar. RLS activa y sin políticas; `api_app` y `service_role` no tienen privilegios de tabla. |
| `public.riesgo_publicado_alerta(text)` | Reemplazo del lector de `007`. Conserva **todas** sus guardas (rol `operador`, aeropuerto propio, alerta visible al corte, par exacto, prueba de transacción, `corte_utc <= fecha_alerta_utc` y `observado_en <= fecha_alerta_utc`) y amplía solo el catálogo de procedencia a los dos pares. La forma de §5.4 no cambia. |

Reglas de la rebanada:

- **Sin retroactividad.** `observado_en` es el instante real del `INSERT` de la
  evidencia. Una alerta `ALTA` que el detector emitió antes del corte del modelo
  (o antes de la publicación) sigue en `disponible: false`; una `MEDIA` posterior
  a la observación sí muestra el puntaje. Ni la migración ni el trabajo pueden
  declarar un instante anterior.
- **Sin información futura.** El candidato se arma con el reloj de la
  simulación, no con `now()`, y los escaneos se filtran por `fecha_hora_utc <=
  corte` en la base. El motor de inferencia
  (`api/ml/inferir_simulacion.py`) aplica el mismo corte. Un escaneo posterior
  existe en la base y no cambia el margen.
- **Sin verdad interna.** Ninguna función de `019` abre
  `interno.verdad_simulacion` ni `incidencia_final`: la etiqueta no es un
  predictor.
- **Aislamiento del pasajero.** `api_app` no recibe tablas nuevas ni ejecuta las
  funciones del publicador: su única capacidad sigue siendo el lector, que
  devuelve `NULL` para `pasajero`, `presentador`, roles fuera del catálogo y
  aeropuertos ajenos. Los routers no cambian: el panel ya llama a
  `riesgo_publicado_alerta`.
- **Privilegio mínimo.** El trabajo solo necesita `EXECUTE` sobre las cinco
  funciones (`service_role` o un login que lo herede); no necesita privilegios
  de tabla sobre `equipaje`, `vuelo`, `evento_escaneo`, `generador_estado`,
  `puntaje_riesgo`, la evidencia ni la cuarentena.

### 9.1 El trabajo periódico (`api/ml/publicar_simulacion.py`)

No es un servidor: es una **pasada acotada** que se ejecuta fuera del proceso web
(cron) y también a mano. Primero repara evidencias pendientes; después recorre
hasta `--limite` candidatos, calcula el margen con el modelo real y publica el
puntaje y —en otra transacción— su evidencia. Un segundo disparo no duplica ni
reescribe; una fila con datos defectuosos se cuenta y la corrida continúa
(código `2`).

```bash
# plan sin conexión ni escrituras (no necesita DSN)
api/ml/.venv/bin/python api/ml/publicar_simulacion.py --seco

# una pasada acotada: el DSN va SOLO por entorno
export PUNTAJE_SIMULACION_DSN="host=... dbname=... user=lote_offline"
api/ml/.venv/bin/python api/ml/publicar_simulacion.py --limite 100
```

- El DSN se lee **solo** de `PUNTAJE_SIMULACION_DSN`: no hay bandera que lo
  acepte, nunca se imprime y **no** se usa `DATABASE_URL` como respaldo. La
  conexión del API es de otro rol y la base la rechaza con la guarda de
  identidad (`sesion_confiable()`).
- `--limite` está en `1…500`; cubre los candidatos y la reparación de evidencias.
- Salida: un JSON de agregados por `stdout` (sin puntajes ni identificadores por
  fila). Códigos: `0` corrida completa; `2` uso inválido o fila defectuosa; `3`
  entorno o base.
- Cadencia recomendada en Railway: **cada 5 minutos** (`*/5 * * * *`), la misma
  franja del generador, con `--limite 200`. La corrida es idempotente, así que
  una pasada perdida se recupera en la siguiente; el tope evita que una cola
  grande convierta el trabajo en una consulta sin fin. La configuración vive en
  `api/ml/railway.toml` y en `api/datos/DESPLIEGUE.md` §3.1.
- **Filas defectuosas sin estrellar el avance.** Si la proyección de una fila
  falla, el trabajo la cuarentena en `public.puntaje_simulacion_cuarentena`
  (motivo `PROYECCION_INVALIDA`, revisión 15 min…24 h) y sigue con las demás; el
  selector excluye la cuarentena vigente, así que no vuelve a llenar el límite, y
  ordena las filas **nunca intentadas** antes que las revisadas para que una
  revisita no desplace a una fila nueva.
  La fila **no** se marca como puntuada: no hay fila en `puntaje_riesgo` y el
  publicador borra la cuarentena cuando el puntaje se publica. Una caída de base
  o un fallo de seguridad no se cuarentena: aborta con código `3`.
- **Empaquetado.** `api/ml/Dockerfile` usa `api/ml/Dockerfile.dockerignore`
  (allowlist específica que BuildKit aplica en lugar del `.dockerignore` raíz).
  El `.dockerignore` del API no cambia y la imagen del trabajo solo contiene
  `api/ml/*.py`, `api/ml/requisitos.txt` y `datasets/derivados/ml_features.csv`;
  `--help` y `--seco` funcionan sin red ni base.

Pruebas: `api/pruebas/riesgo_publicacion_db/test_riesgo_simulacion.py` (contrato
de la migración, selector, publicador, lector vivo, ACL y **diferencial** del
comportamiento offline de `007`) y `api/pruebas/ml/test_publicar_simulacion.py`
(fixtures del generador → modelo real → base → operador, sin escaneos
posteriores, sin verdad interna, idempotencia, cota y rol del API).
