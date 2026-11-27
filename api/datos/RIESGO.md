# `api/datos/RIESGO.md` · puntaje de riesgo: almacenamiento y publicación observada

Uso y contrato de `api/migraciones/005_puntaje_riesgo.sql`,
`api/migraciones/007_publicacion_riesgo.sql` y
`api/migraciones/012_metricas_modelo.sql`, la rebanada SQL de **T16** y **T25**
(`odd/tasks/backend-equipaje.md`, specs **S7**, **S8** y **S5**) y la norma de
`AGENT.md` §5.4, §6.1, §7.1 y §8.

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
```

Cada migración se aplica una sola vez, en su propia transacción. `007` depende
de `005` (tabla del puntaje) y de `003` (tabla de alertas) y **no** de
`004_simulacion.sql` ni de `006_consultas.sql`: no lee ni crea sus objetos. La
prueba arranca la base con `001`, `002`, `003`, `005` y `007` solas para
demostrarlo. `012` depende solo de `001` y `002`: `alerta` (`003`) y las tablas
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
| Procedencia held-out | `modelo = 'SVM-RBF-C0.1'`, `particion = 'prueba'`, `procedencia = 'LOTE_OFFLINE'`. |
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
  nunca se imprime y los errores de conexión y de SQL se sanean. Apunte a un
  Postgres **local desechable**: nunca a la base viva del API.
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
