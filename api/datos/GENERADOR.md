# `api/datos/GENERADOR.md` · generador vivo de la simulación

Uso y contrato operativo de `api/migraciones/010_generador.sql`, la extensión de
**T13/T14** (`odd/tasks/backend-equipaje.md`, spec **S8**) sobre la norma de
`AGENT.md` §7.4, §5.5 y §8.

La función que este contrato describe ya no es solo la de `010`:
`015_detector_alertas.sql` le quitó la decisión de la cola (ahora la deriva
`public.detectar_alertas()`, ver `api/datos/DETECTOR.md`) y
`018_verdad_simulacion.sql` le añade la escritura de la verdad del simulador
(§14). Firma, ventana, identificadores, contadores y privilegios no cambian.

`004_simulacion.sql` es un *replay de reloj*: mueve `public.simulacion` y cuenta
lo que la RLS deja ver de la semilla ya cargada. Esta migración añade la otra
mitad: un **generador vivo** que, en cada llamada, sigue insertando operaciones
nuevas —vuelos, maletas, escaneos, incidencias, casos y alertas— en una ventana
anclada al **reloj real desde el despliegue**. Los CSV de `datasets/` quedan como
historia congelada: no se modifican, no se re-datan y no se leen desde `interno`.

## 1. Objetos que instala

| Objeto | Qué es |
|---|---|
| `origen_generacion` (`vuelo`, `equipaje`, `evento_escaneo`, `incidencia`, `caso_busqueda`, `alerta`) | Marca de procedencia: `SEMILLA` (valor por defecto, lo importado) o `GENERADOR`. Es la frontera entre historia congelada y filas nuevas. |
| `public.generador_estado` | Una fila por simulación: `ancla_utc` (despliegue), `reloj_utc` (última franja materializada) y `paso` (índice de franjas desde el ancla, incluidas las omitidas). |
| `public.generador_ventana_omitida` | Franjas de 5 minutos que una llamada no materializó por estar la ventana viva a más de 24 h atrás. El hueco se registra; no se descarta. |
| `public.avanzar_simulacion_generador(...)` | La **única** ruta de generación. Delega el reloj de demostración en `public.avanzar_simulacion` y materializa la ventana viva. |

No se crea ninguna otra función que inserte filas: la generación vive solo en
`avanzar_simulacion_generador`.

## 2. Orden de aplicación

```bash
# Cadena completa: 001–007, 009 y 010. 008 va después de 010 (ver el aviso).
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/001_esquema.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/002_rls.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/003_alerta.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/004_simulacion.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/005_puntaje_riesgo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/006_consultas.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/007_publicacion_riesgo.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/009_consulta_fuente_opcional.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/010_generador.sql

psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/008_cron.sql

# Reemplazos de la misma función, en este orden: 015 le quita la decisión de la
# cola y 018 le añade la verdad del simulador (§14).
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/015_detector_alertas.sql
psql "$DATABASE_URL_LOCAL" -v ON_ERROR_STOP=1 -f api/migraciones/018_verdad_simulacion.sql

python api/datos/importar.py --directorio datasets --incluir-alertas
psql "$DATABASE_URL_LOCAL" -c 'select public.inicializar_simulacion();'
```

`010` va **después de `004`** (delega en su función el reloj de demostración) y
**antes de `008`**, que agenda esta misma entrada. No depende de `005`–`009`: se
aplica igual en una base parcial. Esta migración no agenda nada, no modifica
`004` ni el importador, y no publica rutas HTTP.

> **Aviso de orden: el número no es el orden de despliegue.** `008` depende de
> `010`, aunque su número sea menor: la sentencia agendada es
> `public.avanzar_simulacion_generador(...)`, que instala esta migración, así que
> `010` se aplica **antes** que `008` y la cadena queda `001`–`007`, `009`, `010`
> y por último `008`. El despliegue sigue este orden documentado, **no** el orden
> léxico (alfabético o numérico) de los nombres de archivo: aplicar `008` antes de
> `010` falla cerrada con `LAT06` y no deja objetos.
>
> `015` y `018` van **después** de `010`, en ese orden: cada una reemplaza
> `public.avanzar_simulacion_generador(...)` entera, así que aplicarlas al revés
> devolvería la función a una versión anterior (con alertas decididas por el
> generador, o sin verdad). `018` falla cerrada con `LAT06` si falta `015`. La
> cadena completa de un despliegue —con `011`–`014`, `016` y `017` en medio— vive
> en `api/datos/APLICACION.md` §2 y en `api/datos/aplicar_esquema.sh`, que hoy la
> aplica completa: `018` es el paso **18**, el último, y `--seco` lo imprime. La
> consulta de verificación que imprime el script distingue la `018` aplicada del
> hecho de que `interno.verdad_simulacion` exista desde `001`:
> `generador_escribe_verdad` sale en `true` solo si la función de generación viva
> escribe en la tabla. `019_riesgo_simulacion.sql` **no** forma parte de esa
> cadena: es un paso de despliegue independiente (`api/datos/DESPLIEGUE.md`
> §2.1).

## 3. La llamada

Firma: `avanzar_simulacion_generador(p_pasos, p_clave_idempotencia, p_origen,
p_alcance, p_hasta_utc, p_ahora_utc)`. Los cinco primeros argumentos tienen el
mismo nombre, orden y semántica que `public.avanzar_simulacion` (§7.4, §5.5);
`p_ahora_utc` es el reloj inyectable y es **opcional**.

```sql
-- Manual: la ruta ya autenticada fija los claims del JWT verificado.
begin;
select set_config('request.jwt.claims',
                  '{"sub":"3f0c0e0a-…","app_metadata":{"rol":"operador","aeropuerto":"SCL"}}',
                  true);
select public.avanzar_simulacion_generador(
  p_pasos              => 1,
  p_clave_idempotencia => '0d1f6a3c-2b64-4f08-8e15-93c2f0b6d47a',
  p_origen             => 'MANUAL',
  p_alcance            => '3f0c0e0a-0b7d-4b3e-9d2f-1a2b3c4d5e6f'
);
commit;

-- Cron: la misma función, con identidad de sesión confiable y su propio espacio.
select public.avanzar_simulacion_generador(
  1,
  'cron:' || to_char(now() at time zone 'utc', 'YYYYMMDDHH24MI'),
  'CRON'
);
```

`datos` conserva **exactamente** los ocho campos de §5.5
(`simulacion_id`, `paso`, `reloj_utc`, `estado`, `idempotente`,
`eventos_generados`, `alertas_generadas`, `proximo_paso_utc`). Los dos
contadores cambian de significado respecto de `004`: aquí informan **filas
realmente insertadas** por la llamada (ver §8).

**Identidad.** Las reglas de `004` no se reimplementan: `MANUAL` exige el
contexto de operador que la ruta ya verificó (`app_metadata.rol = operador`,
aeropuerto `SCL`/`LIM`, `sub` igual a `p_alcance`); `CRON` exige
`public.sesion_confiable()` (`session_user` dueño de las migraciones,
superusuario o miembro de `service_role`). Un rechazo es `42501`, ocurre antes
de cualquier escritura y la transacción no deja estado.

**Reloj inyectable.** `p_ahora_utc` permite materializar una franja concreta sin
depender de `now()`. Es una operación de confianza: exige
`public.sesion_confiable()`, así que el login del API no puede adelantar ni
retrasar la ventana viva. La ruta manual y el cron lo omiten.

## 4. Ventana viva

| Regla | Detalle |
|---|---|
| Ancla | La **primera** llamada fija `ancla_utc = reloj_utc =` límite de 5 minutos de `now()` (o de `p_ahora_utc`). No hay backfill: la ventana empieza en el despliegue. |
| Rejilla | Franjas de 5 minutos. `reloj_utc` siempre cae en un límite de 5 minutos UTC. |
| Avance | Cada llamada intenta llevar `reloj_utc` al último límite completo de `now()`. |
| Nunca retrocede | Un `p_ahora_utc` anterior al reloj vivo no genera nada ni mueve el reloj. |
| Tope por llamada | Como mucho **288 franjas (24 h)**. Se materializa la **última** ventana de 24 h. |
| Huecos | Si la ventana viva está más atrás, el tramo no materializado se inserta en `generador_ventana_omitida` con `motivo = 'ATRASO_MAYOR_A_24H'`, `desde_utc`, `hasta_utc` y `pasos`. Ni se itera sin cota ni se descarta en silencio. |
| `paso` | Índice de franjas entre `ancla_utc` y `reloj_utc`, incluidas las omitidas. |

## 5. Qué se genera

Todo se deriva de `hashtext` con la semilla constante `latam-generador-2026` y
la franja o el identificador: **nunca** `random()`. Dos historias idénticas —misma
semilla, mismas franjas— producen las mismas filas, instantes e identificadores.

| Elemento | Regla determinista |
|---|---|
| Vuelo | En cada franja que termina en `:00` o `:30` (uno cada 30 minutos de tiempo vivo). |
| Ruta | Alterna `SCL→LIM` / `LIM→SCL` por paridad del hash de la franja. |
| Retrasos y duración | Se copian de un vuelo **semilla** elegido por hash (`order by vuelo_id offset hash % 200`): duración 220 min en la semilla y retrasos plausibles. |
| Maletas | `8 + hash % 53`, es decir 8–60 por vuelo. |
| Peso | `5.00–31.99 kg`; `tipo_equipaje` `Especial` en el 6,9 % y `Regular` en el resto (mismas categorías que la semilla). |
| Anticipación de check-in | 45–200 min antes de la salida programada. |
| Escaneos | Seis por maleta, en el ciclo canónico y con instantes estrictamente crecientes. |
| Incidente | 3,2 % de las maletas (`hash % 1000 < 32`, calibrado sobre el 3,18 % de la semilla), reportado 30–120 min después de la llegada real. |
| Alerta | 13,9 % de las incidencias (`hash % 1000 < 139`), ≈ 0,15 alertas por vuelo. `ALTA` en el 40 % (`hash % 100 < 40`) y `MEDIA` en el resto. |
| Resolución de la incidencia | 6–18 h después del reporte (360 + `hash % 720` minutos), aplicada por el barrido de cada franja. |

### Ciclo canónico de una maleta

```
CHECKIN → CLASIFICACION_ORIGEN → CARGA_CONFIRMADA      (aeropuerto de origen)
        → DESCARGA_CONFIRMADA → CLASIFICACION_DESTINO → INGRESO_FAJA  (destino)
```

- Los tres primeros escaneos usan nodos del **aeropuerto de origen** del vuelo;
  los tres últimos, del **de destino**. El aeropuerto del evento coincide con el
  del nodo.
- Entre dos etapas del mismo aeropuerto se camina por una arista **`disponible`**
  de `public.conexion`; si el nodo no tiene salida disponible se conserva el
  mismo nodo (no se inventan aristas ni nodos).
- Todos los escaneos son `CONFIRMADO`, con `tecnologia` `QR` o `BLE` por hash.
- Los instantes se derivan del vuelo: `CHECKIN` = salida programada −
  anticipación; `CLASIFICACION_ORIGEN` = check-in + 5–20 min;
  `CARGA_CONFIRMADA` = salida real − 10–30 min (nunca antes de la clasificación);
  `DESCARGA_CONFIRMADA` = llegada real + 0–10 min; `CLASIFICACION_DESTINO` y
  `INGRESO_FAJA`, +5–20 / +5–25 min.

Un vuelo generado se materializa completo en su franja, así que sus instantes se
extienden hacia delante (la llegada es ~220 min después). Las políticas RLS leen
con `seguridad.corte_utc() = min(corte de la petición, now())`: esas filas
**existen** y quedan visibles cuando llega su instante. El panel no se adelanta
ni ve operaciones futuras.

## 6. Identificadores reservados

Las filas generadas usan el prefijo `9` seguido de la franja `YYMMDDHH24MI` y el
ordinal, de modo que no colisionan con ningún identificador de la semilla
(`VUE-0001…0200`, `BAG-000001…010000`, `EVT-0000001…0058545`, `CAS-0001…0030`,
`ALT-00001…00030`, `INC-00001…00318`):

| Tabla | Forma | Ejemplo | CHECK |
|---|---|---|---|
| `vuelo` | `VUE-9` + franja | `VUE-92612010030` | `^VUE-9[0-9]{10}$` |
| `equipaje` | `BAG-9` + franja + ordinal (2) | `BAG-9261201003001` | `^BAG-9[0-9]{12}$` |
| `evento_escaneo` | `EVT-9` + franja + ordinal de maleta + etapa | `EVT-92612010030010` | `^EVT-9[0-9]{13}$` |
| `caso_busqueda` | `CAS-9` + franja + ordinal | `CAS-9261201003001` | — |
| `alerta` | `ALT-9` + franja + ordinal | `ALT-9261201003001` | `^ALT-9[0-9]{12}$` |
| `incidencia` | `INC-9` + franja + ordinal | `INC-9261201003001` | `^INC-9[0-9]{12}$` |

Los `CHECK` de formato del corte (`^VUE-[0-9]{4}$`, `^BAG-[0-9]{6}$`,
`^EVT-[0-9]{7}$`, `^ALT-[0-9]{5}$`, `^INC-[0-9]{5}$`) se **amplían** en `010`
—nunca se restringen— con una segunda rama que solo acepta la forma larga si
`origen_generacion = 'GENERADOR'`. Una fila marcada `SEMILLA` sigue obligada al
formato original: el importador y sus pruebas no cambian. La razón de la
ampliación es de capacidad: con `VUE-[0-9]{4}` el generador agotaría sus
identificadores en 20 días a 48 vuelos diarios; con la franja temporal dentro del
id el espacio es temporal y no se agota.

## 7. Cupos de la cola

Antes de crear el **caso y su alerta** se comprueban dos cupos sobre las alertas
**generadas** abiertas, es decir, aquellas cuya incidencia generada sigue
`EN_INVESTIGACION`:

| Cupo | Máximo |
|---|---|
| Alertas `ALTA` abiertas | **3** |
| Alertas `ALTA` + `MEDIA` abiertas | **6** |

- Los cupos son globales, no por aeropuerto.
- La cola se libera sola: el barrido de cada franja resuelve (`RESUELTA` +
  `fecha_resolucion_utc`) las incidencias generadas cuya antigüedad determinista
  venció. La resolución se calcula con la misma función de hash en la creación y
  en el barrido, así que es reproducible.
- Si el cupo está lleno, **no se crea la alerta ni su caso**; la incidencia
  (que no tiene prioridad y por tanto no consume cupo) ya quedó registrada y se
  resolverá igual. Una ráfaga nunca deja más de 3 `ALTA` ni más de 6
  `ALTA+MEDIA` abiertas en ningún instante.
- Las 30 alertas de la semilla son historia congelada (`SEMILLA`) y **no**
  consumen cupo; `estado_alerta` se mantiene en `PENDIENTE_REVISION`, el único
  valor del catálogo de §2, de modo que el listado de rampa sigue publicando el
  contrato actual.

## 8. Contadores

`eventos_generados` y `alertas_generadas` informan las filas que esta llamada
insertó realmente (`evento_escaneo` y `alerta` con `origen_generacion =
'GENERADOR'`, diferencia antes/después dentro de la transacción). No son los
conteos de visibilidad de la semilla que calcula `004` cuando se la llama
directamente: son dos preguntas distintas y esta función responde la del
generador.

La respuesta guardada en `public.simulacion_ejecucion` se corrige con esos
números, así que repetir la misma `Idempotency-Key` devuelve el `datos`
original —con los mismos contadores— y `idempotente: true`.

Vuelos, maletas, incidencias y casos se consultan en sus tablas: el sobre de
§5.5 no tiene campos para ellos y este cambio no altera el contrato HTTP.

## 9. Idempotencia, concurrencia y estado terminal

| Aspecto | Regla |
|---|---|
| Cerrojo | `pg_advisory_xact_lock(hashtext('latam.simulacion'), hashtext('SIM-PILOTO-2026'))`, el mismo de `004` (reentrante en la misma transacción). Serializa la marca de idempotencia, el reloj de demostración y la materialización. |
| Deduplicación | La autoridad sigue siendo `004`: `(simulación, origen, alcance, clave)` con la huella canónica de `{pasos, hasta_utc}`. Un conflicto es `LAT01`. |
| Repetición | Si la clave ya estaba registrada, se devuelve el `datos` guardado y **no se genera** nada, aunque el reloj real haya avanzado. |
| Misma franja, otra clave | No inserta filas: el reloj vivo ya está en esa franja. Responde con contadores en `0`. |
| `TERMINAL` | Cuando el reloj de demostración llega a `fin_utc`, `004` congela `paso`/`reloj_utc` y sus llamadas son no-ops idempotentes; el generador **sigue** materializando la ventana viva. El replay de la semilla y la generación en vivo son dos líneas de tiempo distintas. |
| Atomicidad | Reloj de demostración, ventana viva, filas generadas y registro de idempotencia se confirman juntos. Un error no deja reloj movido ni media operación. |

## 10. Roles y privilegios

| Rol | Puede | No puede |
|---|---|---|
| `api_app` | `execute` de `avanzar_simulacion_generador` **solo** con contexto de operador y sin `p_ahora_utc` | `CRON`, `inicializar_simulacion`, `select`/`insert`/`update`/`delete` sobre las tablas, incluida la marca `origen_generacion` |
| `service_role` (importador y cron) | `execute` de la función (identidad confiable para `CRON`) | nada de lo que la migración concede |
| dueño de las migraciones | todo: inicializa, genera y ejecuta el cron local | — |
| `anon`, `authenticated`, `PUBLIC` | nada: revoque explícito sobre las dos tablas, su secuencia y la función | ejecutar la función o leer las tablas |

Los revoques son explícitos sobre los objetos de `010`, sin tocar los `ALTER
DEFAULT PRIVILEGES` ni los privilegios de objetos ajenos. RLS queda activa en
`generador_estado` y `generador_ventana_omitida` **sin políticas**: el API solo
entra por la función `security definer`, con `search_path = pg_catalog, public,
interno`.

## 11. Las dos entradas ya apuntan aquí (costura cerrada)

- **HTTP (T13).** `POST /api/v1/simulacion/avanzar` llama a
  `public.avanzar_simulacion_generador` con `p_origen => 'MANUAL'` y el `sub` del
  JWT verificado como `p_alcance`; la capa que lo hace es
  `api/app/db/simulacion.py` desde `api/app/routers/simulacion.py`. La ruta no
  tiene un segundo camino de avance.
- **Cron (T14).** `008_cron.sql` agenda exactamente la sentencia de §3:
  `select public.avanzar_simulacion_generador(1, 'cron:' || to_char(now() at time
  zone 'utc', 'YYYYMMDDHH24MI'), 'CRON')`. Una corrida agendada mueve el reloj de
  demostración **e inserta** la operación de su franja.
- **Esta migración no agenda ni publica rutas.** `010` no crea trabajos de
  `pg_cron` ni toca `app/`: instala la entrada que ambas ya usan. La agenda vive
  en `008_cron.sql` (`api/datos/CRON.md`) y la llamada manual en
  `api/app/db/simulacion.py`.
- **Tablas de la semilla.** No se regeneran CSV ni se re-fecha la semilla: sigue
  siendo la historia del escenario.

## 12. Códigos propios

| SQLSTATE | Significado |
|---|---|
| `LAT01` | Conflicto de idempotencia (misma clave, otra carga) |
| `LAT02` | `hasta_utc` anterior al reloj de la demostración |
| `LAT03` | La simulación no está inicializada |
| `LAT04` | La simulación ya está inicializada |
| `LAT05` | Semilla ausente o vacía para la demostración |
| `LAT06` | Falta la semilla mínima del generador (`nodo`, `conexion` disponibles o `vuelo` semilla) |
| `22023` | Argumento fuera de rango o forma inválida |
| `42501` | Sin contexto de operador (`MANUAL`), sin identidad de sesión confiable (`CRON`) o intento de inyectar `p_ahora_utc` desde una sesión no confiable |

## 13. Pruebas

```bash
python3 -m unittest discover -s api/pruebas/generador_db -v
```

Cubren: determinismo entre dos bases con la misma historia, ciclo canónico y
coherencia de aeropuerto, rangos reservados y marca de procedencia, cupos en
ráfaga de 24 h, calibración de vuelos/maletas/incidencias/alertas, catch-up
acotado con hueco marcado, reloj vivo monótono, idempotencia y repetición,
contadores reales, reloj terminal que no detiene la generación, semilla y verdad
de la semilla intactas (generación **confirmada** en una base propia),
preservación de `004` y del formato de la semilla, privilegios por rol y
serialización por cerrojo.

La verdad del simulador (§14) tiene además su propio bloque: una verdad por
maleta fabricada, la forma exacta del `jsonb` comparada contra los hechos del
mismo acto (ciclo de seis etapas, vuelo y aeropuertos, incidencia declarada),
determinismo entre dos bases, el **control** de que cada alerta derivada por
`public.detectar_alertas()` queda clasificada por la verdad (con o sin incidencia
fabricada, sin resto y sin falsos positivos sin explicar), que el clasificador **ve**
una incidencia declarada (una verdad siempre `null` no puede pasar: se muta la
verdad de una maleta alertada y el ramo `CON_INCIDENCIA_FABRICADA` debe contar
exactamente 1), que un
error después de generar no deja ni hecho ni verdad a medias, que reaplicar `018`
es seguro, que la migración **no contiene DDL** y que `api_app` no puede leer la
tabla.

La verdad retroactiva tiene su propia base (`latam_generador_tardia`): se prepara
**sin** `018`, se fabrica operación real y se derivan alertas, y solo entonces se
aplica `018` sobre ese mismo estado —el de la base del piloto—. El caso exige que
ninguna maleta ni alerta anterior quede sin verdad, que la reconstrucción
reproduzca los hechos guardados y que las tablas ajenas no cambien de huella.

La base es un Postgres 16 desechable en Docker (`--network none`, sin puertos, sin
credenciales); se omite con motivo explícito si no hay Docker o la imagen local, y
nunca escribe en el árbol de trabajo.

## 14. Verdad del simulador (`interno.verdad_simulacion`)

`018_verdad_simulacion.sql` hace que el generador escriba, en la **misma
transacción** que fabrica el hecho, una etiqueta por maleta en
`interno.verdad_simulacion` (`001_esquema.sql:314`), y que el backfill de la misma
migración reconstruya la de lo que ya se había fabricado antes de ella. Es la
única escritura de esa tabla en el repositorio: no hay `verdad_simulacion.csv` en
`datasets/`, no hay cargador, y el API no puede leerla (`interno` está revocado
para `api_app` desde `001_esquema.sql`; `has_schema_privilege('api_app',
'interno', 'USAGE')` y `has_table_privilege(…, 'SELECT')` son ambos `false`, y
una prueba lo fija).

### 14.1 Forma de una fila

| Columna | Contenido |
|---|---|
| `equipaje_id` | Clave primaria: la maleta fabricada (`BAG-9…`). No se reescribe nunca (`on conflict (equipaje_id) do nothing`), así que la verdad de una fila que ya existía —la semilla, un canario— no se pisa. |
| `verdad` | Lo que se sabe de esa maleta: fabricado en vivo o reconstruido de los hechos (§14.1.1). |
| `generado_en` | `now()` de la transacción que **escribió la fila**. Para `fuente = 'GENERADOR'` coincide con la fabricación; para `fuente = 'RECONSTRUCCION'` es el instante del backfill, no el del hecho (§14.1.1). |

`verdad` es un `jsonb` con exactamente seis claves:

```json
{
  "fuente": "GENERADOR",
  "vuelo_id": "VUE-92612010030",
  "origen": "SCL",
  "destino": "LIM",
  "ciclo": [
    {"tipo_evento": "CHECKIN", "instante_utc": "2026-11-30T21:14:00Z",
     "nodo_id": "SCL01", "aeropuerto": "SCL"},
    {"tipo_evento": "CLASIFICACION_ORIGEN", "instante_utc": "…",
     "nodo_id": "…", "aeropuerto": "SCL"},
    {"tipo_evento": "CARGA_CONFIRMADA", "instante_utc": "…",
     "nodo_id": "…", "aeropuerto": "SCL"},
    {"tipo_evento": "DESCARGA_CONFIRMADA", "instante_utc": "…",
     "nodo_id": "…", "aeropuerto": "LIM"},
    {"tipo_evento": "CLASIFICACION_DESTINO", "instante_utc": "…",
     "nodo_id": "…", "aeropuerto": "LIM"},
    {"tipo_evento": "INGRESO_FAJA", "instante_utc": "…",
     "nodo_id": "…", "aeropuerto": "LIM"}
  ],
  "incidencia": null
}
```

- `fuente` dice quién escribió la fila: `GENERADOR` (registro vivo, §14.1.1) o
  `RECONSTRUCCION` (backfill, §14.1.1). Nunca se mezclan sin decirlo.
- `ciclo` son las seis lecturas `CONFIRMADO` del ciclo canónico de §5, **en el
  orden canónico**, con el instante, el nodo y el aeropuerto que el generador
  insertó. Los instantes se escriben en UTC (`YYYY-MM-DDTHH:MM:SSZ`) para que el
  `jsonb` no dependa del `TimeZone` de la sesión: dos historias idénticas producen
  la misma verdad byte a byte.
- `incidencia` vale `null` cuando no hay incidencia fabricada, o
  `{"incidencia_id": "INC-9…", "tipo_incidencia": "NO_ENTREGADO_EN_PLAZO",
  "fecha_reporte_utc": "…"}` cuando la hay (3,2 % de las maletas, §5).

No se escribe nada más: la verdad no repite el vuelo entero, ni las políticas
RLS, ni los cupos, ni el `estado_incidencia` —ese estado lo muta el barrido de
§4, no es lo que se fabricó—.

### 14.1.1 Dos clases de fidelidad, nunca intercambiables

La tabla tiene dos productores y cada fila declara cuál fue (`verdad->>'fuente'`):

| `fuente` | Quién la escribe | Qué es | Cuánto vale |
|---|---|---|---|
| `GENERADOR` | `public.avanzar_simulacion_generador`, en la misma transacción que el hecho | **registro de fabricación**: las mismas variables con las que se insertaron el vuelo, el ciclo y la incidencia | hecho y verdad no pueden divergir: si la transacción revierte no queda ninguno de los dos, y el valor no depende de lo que después se lea |
| `RECONSTRUCCION` | el backfill de `018`, una vez por base | **lectura de los hechos guardados**: `public.equipaje`, `public.vuelo`, `public.evento_escaneo` y `public.incidencia` | tan correcta como esos hechos **tales como estaban al aplicar `018`**, y nada más |

La reconstrucción es una **foto**, no un seguimiento: se toma en el instante en que
`018` se aplica y no se vuelve a mirar. Los cambios posteriores en
`public.evento_escaneo` o en `public.incidencia` **no se rastrean**, y reaplicar
`018` tampoco refresca nada (`on conflict (equipaje_id) do nothing`). Una fila
`RECONSTRUCCION` puede por tanto quedar **desactualizada** respecto de los hechos
—y solo `api/pruebas/generador_db/` lo detecta, comparándola con ellos—; para
medir sobre una fila así hay que volver a leer los hechos o volver a
reconstruirla desde cero, no confiar en la etiqueta vieja.

El backfill existe porque la base del piloto generó con `015`: al aplicar `018`
sus maletas ya estaban fabricadas y nadie las había etiquetado. Fallar cerrado
habría dejado `018` inaplicable justo donde más importa, así que la migración
rellena lo que falta y **declara la procedencia**. Dos reglas de uso:

- El backfill **no pisa** una fila existente (`on conflict (equipaje_id) do
  nothing`): la verdad de la semilla, el canario y todo lo que el generador haya
  escrito en vivo se conserva intacto.
- Ninguna medición de calidad del detector debe mezclar las dos clases sin
  decirlo: una reconstrucción no prueba que el generador decidiera eso, prueba que
  los hechos guardados lo decían al aplicar `018`. El ejemplo de §14.2 devuelve
  `fuente` justamente para que una consulta copiada no las mezcle en silencio.

**Lo que el backfill no puede conocer, y por eso no lo inventa:**

| No conocido | Qué escribe | Qué cuesta |
|---|---|---|
| Si una maleta sin fila en `public.incidencia` no tuvo incidencia fabricada, o la tuvo y se borró después | `incidencia: null` | un borrado posterior se lee como «no hubo incidencia»: el clasificador llamaría falso positivo a una alerta cuya incidencia existió. Vale lo que valga `public.incidencia`. |
| El instante de fabricación de la verdad | nada: no hay campo para él, y `generado_en` queda con el `now()` del backfill | para las filas `RECONSTRUCCION`, `generado_en` ya **no** dice cuándo se fabricó el hecho, solo cuándo se escribió la etiqueta: no sirve para ordenar la operación vieja ni para auditar cuándo se supo cada cosa. |
| El orden en que se fabricaron las lecturas | el orden almacenado, `(fecha_hora_utc, evento_id)` | si una fila de `evento_escaneo` se hubiera re-datado a mano, la reconstrucción lo registra como si se hubiera fabricado así. El generador fabrica instantes estrictamente crecientes, así que en una base sin manos coincide con el ciclo canónico. |
| Si el `ciclo` era de seis etapas | las etapas que existan (puede quedar `[]`) | la reconstrucción describe los hechos, no la intención: una maleta con menos lecturas reconstruye las que hay, y el hueco no se rellena. |

**«No hay verdad sin hecho» está garantizado por el camino, no por el esquema.**
No hay clave foránea de `interno.verdad_simulacion` a `public.equipaje` (añadirla
sería DDL, y la migración no lleva ninguna). Las dos escrituras —el generador y
el backfill— solo seleccionan maletas que existen, así que por los caminos reales
la verdad siempre tiene hecho. Pero una maleta insertada **a mano** con la marca
`GENERADOR` y un `equipaje_id` que colisione con una franja futura hace que la
verdad de esa fila describa otro hecho: el esquema no lo impide.

### 14.2 Qué pregunta responde

**Pregunta:** «de las alertas que `public.detectar_alertas()` deriva, ¿cuáles caen
sobre una maleta que **además** tiene una incidencia simulada fabricada, y cuáles
sobre una maleta sin ella?», para las maletas `GENERADOR`:

```sql
select a.alerta_id, a.equipaje_id, a.tipo_alerta, a.fecha_alerta_utc,
       t.verdad->>'fuente' as fuente,
       case when t.verdad->'incidencia' = 'null'::jsonb
            then 'SIN_INCIDENCIA_FABRICADA'
            else 'CON_INCIDENCIA_FABRICADA' end as clase
  from public.alerta a
  join interno.verdad_simulacion t on t.equipaje_id = a.equipaje_id
 where a.origen_generacion = 'GENERADOR';
```

`fuente` va en el resultado a propósito: así una consulta copiada de aquí muestra
si la etiqueta es un registro vivo o una reconstrucción (§14.1.1), en lugar de
mezclarlas en silencio.

**La etiqueta es una coincidencia, no una causa, y no dice si la alerta era
correcta.** El generador fabrica siempre las seis lecturas del ciclo y decide la
incidencia con un hash **independiente** de ellas: ninguna alerta que el
generador pueda provocar está causada por esa incidencia. `CON_INCIDENCIA_FABRICADA`
significa «esta maleta **también** tiene una incidencia fabricada»; no significa
«esta alerta acertó», ni «la incidencia explica la alerta». Por eso la clase no
se llama «real»: llamarla así sugeriría una causalidad que la verdad no tiene.

Para un falso positivo la verdad dice además **por qué** lo es: la lectura que la
regla echó de menos está fabricada con instante **posterior** al umbral de la
alerta (`fecha_alerta_utc`). El detector afirmó, correctamente al corte, que no
había lectura confirmada; no afirmó que la maleta hubiera perdido nada (§2). El
control de `api/pruebas/generador_db/` exige que ese caso cubra **todos** los
falsos positivos: una alerta que la verdad no explica es un fallo de la prueba,
no una alerta más.

Esa explicación solo puede dispararse con `CARGA_SIN_ESCANEO`: `INGRESO_FAJA` se
fabrica entre 10 y 55 minutos después de la llegada real (0–10 de descarga, 5–20
de clasificación y 5–25 de faja), es decir al menos 45 minutos **antes** del
umbral de 100 minutos de `ENTREGA_NO_CONFIRMADA`. Una maleta `GENERADOR` siempre
tiene su `INGRESO_FAJA` antes de ese umbral, así que la regla de entrega no puede
alertarla y **el ramo de explicación de `ENTREGA_NO_CONFIRMADA` es inalcanzable
para las maletas generadas**: está en el control por completitud, no porque pueda
ocurrir.

Estado observado del escenario congelado (12 h de operación viva, el de la
prueba): el detector evalúa **313** candidatos y deriva **3** alertas —las tres
`CARGA_SIN_ESCANEO`, y las tres atrapadas por el cupo de 3 `ALTA` abiertas en
orden de `fecha_umbral`—, las tres sin incidencia fabricada según la verdad y las
tres explicadas por ella.

La rama `CON_INCIDENCIA_FABRICADA` queda vacía **no** por la tasa de incidencias
del 3,2 %: las incidencias son independientes del orden de los candidatos. Lo que
la vacía es el **cupo**: con 313 candidatos y 3 plazas solo entran los tres
primeros por `(prioridad, fecha_umbral, equipaje_id)`, y esas tres maletas no
tienen incidencia. El diagnóstico del verificador con el cupo sin atar da **54**
alertas, **53** sin incidencia fabricada, **1** con incidencia fabricada y **45**
maletas con incidencia: el cupo es lo que mata la rama, no la calibración. Sin
verdad no se sabría nada de esto; solo que hay 3 alertas.

### 14.3 Qué pregunta **no** responde

- **Si la alerta era correcta.** La etiqueta es una coincidencia con una
  incidencia fabricada, no una causa ni un veredicto (§14.2): una alerta
  `CON_INCIDENCIA_FABRICADA` puede ser tan infundada como cualquier otra, y una
  `SIN_INCIDENCIA_FABRICADA` puede describir un corte real.
- **Nada sobre las maletas `SEMILLA`.** La verdad solo etiqueta lo que el
  generador fabricó; la verdad de la historia importada es la propia semilla
  (`public.incidencia`), que no se re-etiqueta. Una consulta que una la verdad con
  alertas debe excluir o tratar aparte las alertas de la semilla (que el detector
  ni siquiera evalúa).
- **Si el tipo o la prioridad de la alerta son los correctos.** El generador solo
  fabrica incidencias `NO_ENTREGADO_EN_PLAZO`; una `CARGA_SIN_ESCANEO` no se
  explica por una incidencia fabricada, sino por el horizonte del detector.
- **Si una maleta «se perdió».** El generador no fabrica pérdidas y la verdad no
  inventa esa etiqueta (§2: ausencia de escaneo ≠ pérdida).
- **Qué decidió un humano** sobre la alerta: eso vive en
  `public.decision_alerta` (`011_decision_alerta.sql`).
