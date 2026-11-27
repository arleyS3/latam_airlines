# `api/datos/USUARIOS.md` · identidades de la demostración

Las cinco cuentas con las que se prueba el piloto, y las dos herramientas que
las aprovisionan: `api/datos/usuarios.py` (alta, actualización, listado y
borrado) y `api/datos/titulares.py` (a qué pasajero pertenecen unas pocas
maletas). **Las ejecuta una persona**, con sus propias credenciales y contra el
proyecto Supabase de la demostración; el servicio web nunca las ejecuta, no las
importa y no necesita ninguna de estas claves.

`usuarios.py` además mantiene el **registro de operadores** de la base
(`public.operador`) y esa base alimenta el **despacho automático** de alertas de
la rampa (`public.asignar_alertas`, §7 y §8 de esta página).

Reglas que no cambian con el tiempo:

- El rol y el aeropuerto de autorización viven **solo** en `app_metadata`
  (`AGENT.md` §8). Un rol escrito en `user_metadata` no concede nada y estas
  herramientas nunca escriben `user_metadata`.
- `SUPABASE_SERVICE_KEY` es la clave de **servicio**: vive en el entorno de la
  terminal de quien opera, jamás en un archivo del repositorio, en un cuaderno,
  en una captura o en esta página. `usuarios.py` se niega a correr si la clave
  parece la clave **pública** (`sb_publishable_…` o un JWT con `role: "anon"`).
- Las contraseñas también se leen solo del entorno, de la variable que nombra
  `--contrasena-env`. No hay bandera que acepte la contraseña, la URL ni la
  clave. Ni la contraseña, ni la clave, ni el cuerpo completo de una respuesta
  de Auth aparecen en la salida ni en los errores.
- El DSN de `titulares.py` se lee solo de `TITULAR_DSN` y debe ser el **rol
  confiable** (dueño de las migraciones o miembro de `service_role`): el login
  del API (`api_app`) no puede escribir `equipaje.pasajero_id`
  (`api/datos/APLICACION.md` §0.2).
- `--seco` imprime el plan y no cambia nada: no escribe, no abre conexión y no
  pide claves. Úselo siempre antes de la corrida real.

## 1. Las cinco cuentas

| Correo | `app_metadata` | Para qué |
|---|---|---|
| `ana.torres@gmail.com` | `{"rol": "pasajero"}` | Pasajera con equipaje asignado (§4); ve solo lo suyo |
| `luis.mendoza@gmail.com` | `{"rol": "pasajero"}` | Segundo pasajero, para probar un `403` de equipaje ajeno |
| `c.ramos@latamairlines.test` | `{"rol": "operador", "aeropuerto": "SCL"}` | Panel de rampa de Santiago |
| `j.quispe@latamairlines.test` | `{"rol": "operador", "aeropuerto": "LIM"}` | Panel de rampa de Lima |
| `presentacion@latamairlines.test` | `{"rol": "presentador"}` | Lectura de demostración sin datos personales ni mutaciones |

`api/datos/usuarios.py --sembrar` crea o corrige exactamente estas cinco, de
forma **idempotente**: al repetirlo informa `sin_cambios` y no duplica cuentas
ni reescribe contraseñas. Si una cuenta existe con metadatos divergentes, los
corrige (en `app_metadata`, nunca en `user_metadata`).

**`014` es prerrequisito de `--sembrar`.** El comando no solo escribe
identidades: después de cada alta o corrección sincroniza el registro de
operadores con `public.registrar_operador(...)` (§7). Contra una base **sin** la
migración `014` —con `TITULAR_DSN` exportada, que es el caso de esta página— esa
función no existe y el comando **falla** en la sincronización del registro: las cinco identidades ya quedaron creadas o
corregidas en Auth, no se imprime el `resumen` y la corrida termina con código
`1` y el mensaje saneado `el registro de operadores rechazó la escritura; revise
que las migraciones estén aplicadas …`. No hay bandera que saltee ese paso:
`--seco` no conecta, y `TITULAR_DSN` ausente solo convierte el registro en un
aviso de la salida de error (§7). En ese caso el equivalente es crear las
identidades en Auth con las mismas columnas de `auth.users`/`auth.identities`,
su `app_metadata` y la contraseña de `LATAM_CLAVE_DEMO`, y **dejar el registro
pendiente** hasta aplicar `014`; mientras falte, no hay filas en
`public.operador` y el despacho de §8 no tiene a quién repartir. En la base del
piloto esa migración **ya está aplicada** (§9.2): la regla sigue valiendo para
cualquier base sin `014`, y allí el requisito que queda para `--sembrar` es la
clave de servicio en el entorno (`SUPABASE_SERVICE_KEY`, §3).

## 2. Por qué cada rol usa el dominio que usa (y por qué no el de la aerolínea)

Los **pasajeros** usan un buzón personal de `gmail.com`: es lo que un pasajero
tendría de verdad. Pero son direcciones **plausibles**, así que pueden
pertenecer a **personas reales**. Por eso, mientras existan estas cuentas, el
**envío de correo de Supabase Auth debe quedar desactivado** —recuperación de
contraseña y *magic links* incluidos—: ningún correo del piloto debe salir
hacia un buzón ajeno, y las cuentas se usan **con contraseña**, no con enlace
mágico.

Los roles de la aerolínea (`operador` y `presentador`) usan
`latamairlines.test`: la TLD `.test` está reservada por RFC 2606/6761 para
pruebas y **nadie puede registrarla**, así que no hay a quién entregar un correo
y la cuenta se usa igualmente con contraseña.

El **dominio real de la aerolínea no se usa a propósito**: registrar cuentas
`@latam.com` para un piloto académico es **suplantación** —aparenta ser personal
real de la aerolínea y sirve de munición para un `phishing`—. `latamairlines.test`
deja claro que la identidad es simulada y no puede existir fuera de este
proyecto.

No se cargan nombres, pasaportes, teléfonos ni correos de personas reales
(`AGENT.md` §8, PII): las cuentas son del escenario, no de clientes.

## 3. Variables y comandos exactos

Solo nombres de variables; los valores se exportan en la terminal y no se
pegan en el repositorio:

```bash
export SUPABASE_URL='https://<ref>.supabase.co'      # origen https del proyecto
export SUPABASE_SERVICE_KEY='<clave de servicio>'    # Authentication → API Keys
export LATAM_CLAVE_DEMO='<clave de la demo>'         # mínimo 8 caracteres
export TITULAR_DSN='<dsn del rol confiable>'         # registro de operadores (§7)
```

El intérprete de los comandos siguientes es el del proyecto,
`api/.venv/bin/python`: las corridas reales leen `TITULAR_DSN` y necesitan
`psycopg` 3, que vive en ese entorno y no en el `python` del sistema.

```bash
# 1) Plan sin efectos: no escribe, no conecta y no exige claves.
api/.venv/bin/python api/datos/usuarios.py --sembrar --seco --contrasena-env LATAM_CLAVE_DEMO

# 2) Alta o corrección de las cinco cuentas.
api/.venv/bin/python api/datos/usuarios.py --sembrar --contrasena-env LATAM_CLAVE_DEMO

# 3) Una cuenta suelta (pasajero sin aeropuerto; operador con SCL o LIM).
api/.venv/bin/python api/datos/usuarios.py --contrasena-env LATAM_CLAVE_DEMO crear \
    --correo ana.torres@gmail.com --rol pasajero
api/.venv/bin/python api/datos/usuarios.py --contrasena-env LATAM_CLAVE_DEMO crear \
    --correo c.ramos@latamairlines.test --rol operador --aeropuerto SCL

# 4) Cambiar solo app_metadata de una cuenta existente (no crea ni cambia clave).
api/.venv/bin/python api/datos/usuarios.py actualizar \
    --correo j.quispe@latamairlines.test --rol operador --aeropuerto LIM

# 5) Ver qué quedó (correo, rol y aeropuerto de app_metadata).
api/.venv/bin/python api/datos/usuarios.py listar
```

`crear` falla si el correo ya existe y sugiere `actualizar`; `actualizar` falla
si la cuenta no existe y **nunca** la crea. Los códigos de salida son `0`
(hecho), `1` (fallo de entorno, de red o de Auth, con mensaje saneado) y `2`
(argumento inválido, por ejemplo `--rol` fuera del catálogo o un `operador` sin
`--aeropuerto`). Las banderas `--seco` y `--contrasena-env` se aceptan antes o
después del subcomando.

Para obtener un token de prueba de cada cuenta, siga `api/datos/APLICACION.md`
§5.0 con el endpoint estándar de Auth y la clave **pública** del proyecto: esa
clave es la del navegador y no sirve para administrar usuarios.

## 4. Alcance del pasajero: asignar el titular de unas pocas maletas

Los CSV de la semilla no traen correo ni titular, así que **todas las maletas
se importan con `pasajero_id` nulo, a propósito** (ver el comentario de
`001_esquema.sql`). El alcance del pasajero se fija después, asignando el
titular de una lista corta y explícita; sin esa asignación `ana.torres` y
`luis.mendoza` no ven ningún equipaje, porque la política compara
`equipaje.pasajero_id` con el `sub` del JWT (`002_rls.sql`, `AGENT.md` §8).

```bash
export TITULAR_DSN='<dsn del rol confiable>'   # no el login del API

# Plan: no escribe, no conecta y no exige claves.
api/.venv/bin/python api/datos/titulares.py --correo ana.torres@gmail.com --seco

# Asigna las tres maletas por omisión a Ana y muestra qué cambió.
api/.venv/bin/python api/datos/titulares.py --correo ana.torres@gmail.com

# Otras maletas, explícitas (máximo diez por corrida).
api/.venv/bin/python api/datos/titulares.py --correo luis.mendoza@gmail.com \
    --equipaje BAG-000001 --equipaje BAG-000002

# También se acepta el sub del JWT en lugar del correo.
api/.venv/bin/python api/datos/titulares.py --sub <uuid-del-usuario>
```

Reglas de `titulares.py`: toca **solo** `equipaje.pasajero_id`; es idempotente
(lo ya asignado se informa `sin_cambios`); aborta antes de escribir si alguna
maleta no existe o si el `sub` no es un usuario real del Auth Admin; se niega a
tocar más de diez maletas por corrida; **nunca crea usuarios** ni modifica
correos, contraseñas o metadatos. La lista por omisión es `BAG-000040`,
`BAG-000317` y `BAG-000742`.

## 5. Borrar las cuentas antes de una demo pública

Una demo pública no debe dejar identidades con contraseña compartida. Elimine
las cinco cuentas (repita `--correo`; un correo ya inexistente se informa como
`no_existe` y no es un error), compruebe el plan y confirme que Auth quedó sin
ellas:

```bash
api/.venv/bin/python api/datos/usuarios.py --seco eliminar \
    --correo ana.torres@gmail.com \
    --correo luis.mendoza@gmail.com \
    --correo c.ramos@latamairlines.test \
    --correo j.quispe@latamairlines.test \
    --correo presentacion@latamairlines.test

api/.venv/bin/python api/datos/usuarios.py eliminar \
    --correo ana.torres@gmail.com \
    --correo luis.mendoza@gmail.com \
    --correo c.ramos@latamairlines.test \
    --correo j.quispe@latamairlines.test \
    --correo presentacion@latamairlines.test

api/.venv/bin/python api/datos/usuarios.py listar   # ya no aparecen
```

Las asignaciones de `equipaje.pasajero_id` que se hayan hecho con
`titulares.py` siguen en la base: son datos del escenario, no cuentas. Si la
demo siguiente usa los mismos correos, vuelva a sembrar las cuentas y repita la
asignación de §4. Después de la demo, cierre la terminal y no deje
`SUPABASE_SERVICE_KEY` ni `TITULAR_DSN` exportados en una sesión compartida.

## 6. Verificación de esta página

Al redactarla se comprobó, contra el árbol de trabajo, que los comandos
describen los subcomandos y banderas reales y que la lista por omisión de
maletas existe en `datasets/base/equipajes.csv`:

```bash
api/.venv/bin/python api/datos/usuarios.py --help
api/.venv/bin/python api/datos/usuarios.py --sembrar --seco --contrasena-env LATAM_CLAVE_DEMO
api/.venv/bin/python api/datos/titulares.py --correo ana.torres@gmail.com --seco
grep -c '^BAG-000040,\|^BAG-000317,\|^BAG-000742,' datasets/base/equipajes.csv
```

Resultado observado: ambos `--seco` imprimen el plan sin pedir claves y sin
tocar la red, y las tres maletas por omisión aparecen exactamente una vez en el
CSV. Las pruebas de comportamiento de ambas herramientas, con el transporte del
Auth Admin falso y sin red, viven en
`api/pruebas/usuarios/test_usuarios.py`:

```bash
python3 -m unittest discover -s api/pruebas/usuarios -v
```

## 7. Registro de operadores (`public.operador`)

Quién puede recibir alertas no se deduce del correo ni de `user_metadata`: vive
en `public.operador`, una tabla del piloto que se aprovisiona **desde la cuenta
de Auth**. Cada fila es `sub` (el `sub` del JWT, sin nombre ni correo), su
`aeropuerto` (`SCL` o `LIM`), si está `activo`, su `capacidad` de alertas
simultáneas (1 a 20, **5 por defecto**) y un `creado_en` que fija el servidor y
nunca se reescribe.

La única vía de escritura es la función `public.registrar_operador(sub,
aeropuerto, activo)` de `api/migraciones/014_operador_asignacion.sql`, y
`usuarios.py` la llama después de cada alta, corrección o borrado:

| Cuenta aprovisionada | Efecto en `public.operador` |
|---|---|
| `operador` con `--aeropuerto` | alta o corrección: `aeropuerto` nuevo y `activo = true`; la `capacidad` pactada se conserva |
| `pasajero` o `presentador` | **nunca** se inserta: si el `sub` tenía fila, se retira con `activo = false` |
| cuenta eliminada | se retira con `activo = false`; la fila y el historial no se borran |

Reglas que la función garantiza y que `usuarios.py` no reimplementa:

- **Idempotente.** Repetir el alta informa `sin_cambios` y no reescribe la fila
  ni su `creado_en`; `actualizar` solo cambia lo que divergía.
- **Retirar no es borrar.** `activo = false` saca al operador del reparto sin
  perder sus alertas ya asignadas ni su cupo histórico; un `pasajero` o un
  `presentador` no puede quedar registrado ni por accidente.
- **Identidad confiable.** La función exige la misma frontera que las
  migraciones (dueño de las migraciones, superusuario o miembro de
  `service_role`), así que el login del API (`api_app`) no escribe el registro.
  Además, la tabla tiene RLS activa **sin políticas** y ningún privilegio para
  `api_app`, `anon` ni `authenticated`: la única vía es la función.
- **DSN.** La conexión se lee solo de `TITULAR_DSN` (el mismo DSN confiable de
  §4: dueño de las migraciones o miembro de `service_role`), nunca de un
  argumento y nunca se imprime. Sin `TITULAR_DSN` la corrida de Auth funciona
  igual, pero `usuarios.py` **avisa** por la salida de error que el registro no
  se actualizó: un operador sin fila no recibiría alertas.
- **`--seco`.** El plan no conecta ni escribe y declara la intención en cada
  línea: `registro=activo` para un operador y `registro=retirado` para los demás
  roles. En la corrida real, cada cuenta imprime además su línea `registro`.

Orden de aplicación: el registro necesita `001`, `002`, `003` y `004`
(`public.sesion_confiable()`), y su agenda necesita `008_cron.sql` y `pg_cron`
ya habilitado. Aplicar
`api/migraciones/014_operador_asignacion.sql` **no agenda nada**: el trabajo se
enciende con la activación explícita de §8 (y, como el resto de las migraciones
de esquema, se aplica una sola vez por base).

```bash
# Tras sembrar las cuentas (§3), compruebe el registro resultante.
psql "$TITULAR_DSN" -c 'select sub, aeropuerto, activo, capacidad from public.operador;'
```

## 8. Despacho automático de alertas

El reparto es **híbrido**: un despacho automático con tope por operador más el
reclamo y la liberación manuales. Esta unidad entrega el modelo de datos, el
despacho y su agenda; las rutas HTTP del reclamo manual son de otra unidad.

`public.asignar_alertas(p_maximo_por_operador integer default null)` es
`security definer`, exige identidad de sesión confiable y devuelve un `jsonb` con
tres conteos: `assigned` (asignadas en esta corrida), `skipped_by_capacity`
(quedaron sin asignar porque todos los operadores de su aeropuerto estaban en su
tope) y `unassigned` (cola que sigue libre y en `PENDIENTE_REVISION` al terminar,
incluidos los aeropuertos sin operadores activos).

Reglas del reparto:

- **Solo la cola abierta y libre.** Toma alertas `PENDIENTE_REVISION` con
  `asignada_a` nula y solo de aeropuertos con al menos un operador activo: si un
  aeropuerto no tiene operadores, su cola queda intacta.
- **Sin cruzar aeropuertos.** Un operador recibe únicamente alertas de su propio
  aeropuerto (`SCL` o `LIM`).
- **Orden estable.** Prioridad `ALTA` primero, después la alerta más antigua
  (`fecha_alerta_utc` ascendente) y `alerta_id` como desempate. Es el orden del
  listado de rampa, así que el reparto no cambia lo que el operador ve primero.
- **Turno rotatorio y determinista.** Los operadores activos del aeropuerto se
  ordenan por `hashtext(sub)` (con `sub` como desempate) y las alertas se reparten
  en turno rotatorio: misma entrada, mismo reparto, sin `random()`.
- **Tope por operador.** El tope efectivo es `capacidad` o, si se pasa
  `p_maximo_por_operador`, ese valor (entre 1 y 20; fuera del rango se rechaza).
  El cupo se cuenta sobre las alertas asignadas que siguen en
  `PENDIENTE_REVISION`: cuando la decisión humana mueve una alerta fuera de ese
  estado, el cupo se libera solo.
- **Nunca reasigna.** Una alerta ya asignada no se toca: repetir la corrida
  devuelve `assigned: 0` y no mueve nada.

En la API, el operador ve de su aeropuerto la cola libre (`asignada_a` nula) más
las alertas que tiene asignadas; el presentador sigue viendo ambos aeropuertos y
el pasajero ninguna. Las dos columnas del reparto (`asignada_a`, `asignada_en`)
son internas: no se publican ni `api_app` tiene privilegio sobre ellas.

### Las agendas

Hoy el proyecto tiene **un** trabajo agendado, `latam-avanzar-simulacion`, que
instala y activa `008` (`api/datos/APLICACION.md` §4.1 a). Los otros dos **no
existen hasta invocar su activación** explícita, idempotente y con identidad
confiable: `activar_cron_asignacion()` agenda el despacho de esta sección y
`activar_cron_deteccion()` agenda el detector de `015` (`api/datos/APLICACION.md`
§4.1 b y c). Ninguna migración agenda nada al aplicarse.

| Trabajo | Agenda (UTC) | Qué llama | Lo agenda |
|---|---|---|---|
| `latam-avanzar-simulacion` | `*/5 * * * *` | `public.avanzar_simulacion_generador(1, 'cron:<UTC>', 'CRON')` | `008` → `public.activar_cron_simulacion()`, ya agendado |
| `latam-detectar-alertas` | `2-59/5 * * * *` | `public.detectar_alertas()` | `015` → `public.activar_cron_deteccion()`, sin agendar |
| `latam-asignar-alertas` | `1-59/5 * * * *` | `public.asignar_alertas()` | `014` → `public.activar_cron_asignacion()`, sin agendar |

```bash
# Activar (o actualizar) el despacho; repetirlo no duplica el trabajo.
psql "$TITULAR_DSN" -c 'select public.activar_cron_asignacion();'
```

**Orden respecto del generador.** El generador corre en los minutos 0, 5, 10… y
el despacho en los minutos 1, 6, 11…: sigue siendo cada cinco minutos, pero
**desfasado un minuto** a propósito. `pg_cron` lanza los trabajos de un mismo
minuto en paralelo y sin orden garantizado, así que un despacho agendado al mismo
minuto podría leer la cola antes de que el generador confirme la operación de esa
franja. Con el desfase, el despacho ve lo que el generador acaba de crear.

El despacho **no** mueve el reloj de la simulación ni inserta filas: solo escribe
el reparto sobre alertas existentes. Si el planificador se retrasa o una franja
no generó nada, la corrida responde `assigned: 0` sin error y la alerta que
llegue después se asigna en la corrida siguiente (cinco minutos como máximo).

Las pruebas de comportamiento de todo esto, sobre un Postgres desechable con
`pg_cron` real, viven en `api/pruebas/asignacion_db/`:

```bash
python3 -m unittest discover -s api/pruebas/asignacion_db -v
```

## 9. Qué ve y qué puede hacer cada rol (y qué no ve nunca)

Esta sección no concede capacidades nuevas: **cada afirmación se sostiene en una
política de `api/migraciones/002_rls.sql` o en la matriz de roles de `AGENT.md`
§8**, y se cita por `archivo:línea`. Lo que no está en esas dos fuentes no se
afirma aquí.

Dos fronteras valen para los tres roles. La primera: el rol sale **solo** de
`app_metadata.rol` y el aeropuerto de `app_metadata.aeropuerto`; fuera de los
catálogos `pasajero`/`operador`/`presentador` y `SCL`/`LIM` no hay rol ni
aeropuerto, y las políticas fallan cerradas (`002_rls.sql:119-147`,
`AGENT.md:818`). La segunda: el API conecta con `api_app`, que **no escribe**
ninguna tabla; las siete políticas de lectura son de `SELECT` (`002_rls.sql:300`,
`:304`, `:308`, `:318`, `:328`, `:335`, `:351`). Las rutas van con el prefijo
`/api/v1` (`AGENT.md:288`).

### 9.1 Tabla por rol

| Rol | Qué tablas y filas ve | Qué rutas puede usar | Qué no ve nunca |
|---|---|---|---|
| `pasajero` | `equipaje`: solo las filas cuyo `pasajero_id` es su `sub`, con check-in al corte (`002_rls.sql:193`, política `:304`) · `vuelo`: solo el de ese equipaje (`002_rls.sql:227`, `:300`) · `evento_escaneo`: de su equipaje y al corte (`002_rls.sql:328`) · `incidencia_visible`: la de su equipaje, con el estado derivado al corte (`002_rls.sql:371`) | `GET /equipajes/{codigo}/estado`, solo si es suyo (`AGENT.md:295`) · `POST /copiloto/consultas` (`AGENT.md:296`) | el catálogo interno: ni una fila de `public.nodo` ni de `public.conexion`, porque sus políticas no tienen rama `pasajero` (`002_rls.sql:308`, `:318`) · `public.caso_busqueda` (`002_rls.sql:351`) · `public.incidencia` directa: revocada para `api_app`, solo la vista (`002_rls.sql:77-79`, `:423`) · equipaje ajeno: `403` (`AGENT.md:836`) · `rampa/alertas`, su detalle, la decisión y `simulacion/avanzar` (`AGENT.md:838-840`) · `modelo/metricas` y `vuelos/{vuelo_id}/perfil` (`AGENT.md:301-302`) · `equipaje.pasajero_id`, que no está entre sus columnas (`002_rls.sql:415-421`) · `lote_importacion` (`002_rls.sql:364`) e `interno.verdad_simulacion` (`002_rls.sql:479-482`) |
| `operador` | `equipaje`: solo el que tiene un escaneo o un caso **en su aeropuerto** al corte (`002_rls.sql:194`, política `:304`) · `vuelo`: todos (`002_rls.sql:234`, `:300`) · `nodo` y `conexion`: solo los de su aeropuerto (`002_rls.sql:308`, `:318`, con `nodo_local` y `conexion_visible` en `:243` y `:262`) · `caso_busqueda`: su aeropuerto al corte (`002_rls.sql:351`) · `evento_escaneo`: de equipaje visible al corte (`002_rls.sql:328`) · `incidencia_visible`: solo si el último nodo confirmado es de su aeropuerto (`002_rls.sql:335`) | `estado` de su aeropuerto (`AGENT.md:295`) · `copiloto` (`AGENT.md:296`) · `rampa/alertas` (`AGENT.md:297`) · detalle con `riesgo` (`AGENT.md:298`) · `POST`/`GET` de decisión (`AGENT.md:299`) · `simulacion/avanzar` (`AGENT.md:300`) · `modelo/metricas` (`AGENT.md:301`) · `vuelos/{vuelo_id}/perfil` (`AGENT.md:302`) | las filas de `public.nodo` y de `public.conexion` **de otro aeropuerto** (`002_rls.sql:308`, `:318`) · `caso_busqueda` e `incidencia` de otro aeropuerto (`002_rls.sql:351`, `:335`) · `equipaje.pasajero_id` (`002_rls.sql:415-421`; `AGENT.md:823`) · `lote_importacion` (`002_rls.sql:364`) · `interno.verdad_simulacion` (`002_rls.sql:479-482`) |
| `presentador` | `equipaje`: todos los del corte (`002_rls.sql:209`, política `:304`) · `vuelo`: todos (`002_rls.sql:235`) · `nodo` y `conexion`: el catálogo completo (`002_rls.sql:308`, `:318`) · `caso_busqueda`: todos al corte (`002_rls.sql:351`) · `evento_escaneo`: de todo equipaje visible al corte (`002_rls.sql:328`) · **ninguna** fila de `incidencia_visible`: la vista no tiene rama `presentador` (`002_rls.sql:371-403`) | `estado` de cualquiera, sin incidencia (`AGENT.md:295`, `:835`) · `rampa/alertas` (`AGENT.md:838`) · detalle **sin** `riesgo` (`AGENT.md:839`) · `GET …/decision` lee (`AGENT.md:299`) · `modelo/metricas` (`AGENT.md:301`) · `vuelos/{vuelo_id}/perfil` (`AGENT.md:302`) | `copiloto`: `403` (`AGENT.md:837`) · `POST …/decision` (`AGENT.md:299`) y `simulacion/avanzar` (`AGENT.md:840`) · la incidencia detallada (`002_rls.sql:403`, `AGENT.md:823`) · `equipaje.pasajero_id` (`002_rls.sql:415-421`) · `lote_importacion` (`002_rls.sql:364`) · `interno.verdad_simulacion` (`002_rls.sql:479-482`) |

Fuera de esas lecturas, el API no escribe nada: `api_app` no tiene privilegios
de escritura (`002_rls.sql:73-79`) y ninguna tabla de `public` recibe política de
`INSERT`, `UPDATE` o `DELETE` (`002_rls.sql:297`). La asignación de titular de §4
la hace la persona con el rol confiable, no el servicio.

### 9.2 Estado real del piloto (2026-11-27)

No es política: es lo que hay hoy en la base del piloto (`supabase_latam`,
proyecto `imzycpoeuxbzpshjxgqm`), comprobado contra Auth y contra Postgres. Se
registra **sin la contraseña**: la de las cinco cuentas es única y sale de
`LATAM_CLAVE_DEMO` (§3).

- **Cuentas creadas con su rol en `app_metadata`**: las cinco de §1 —
  `ana.torres@gmail.com` y `luis.mendoza@gmail.com` como `pasajero`;
  `c.ramos@latamairlines.test` como `operador` con `SCL` y
  `j.quispe@latamairlines.test` como `operador` con `LIM`;
  `presentacion@latamairlines.test` como `presentador`—, cada una con el correo
  confirmado y una identidad `email`.
- **Login verificado**: `POST /auth/v1/token?grant_type=password` contra el
  proyecto, con la clave **pública**, devolvió `access_token` a las cinco y los
  claims `app_metadata` correctos en cada token. Es el mismo endpoint de
  `api/datos/APLICACION.md` §5.0.
- **Titular asignado**: `public.equipaje.pasajero_id` quedó a nombre de
  `ana.torres` en `BAG-000040`, `BAG-000317` y `BAG-000742`, las tres de la
  lista por omisión de `titulares.py` (§4). Son **3 de las 10.112** filas de
  `public.equipaje` con titular; el resto sigue sin `pasajero_id`, a propósito
  (§4).
- **Alcance observado con los claims reales de cada cuenta**: con los de `ana`
  (`rol=pasajero`), `seguridad.equipaje_visible('BAG-000040')` → `true` y
  `seguridad.nombre_zona('BAG-000040','SCL01')` → `Recepción`, mientras
  `BAG-000001` → `false`; con los de `luis`, todo `false`/`NULL`. Es exactamente
  lo que la tabla de §9.1 dice del pasajero: ve lo suyo y nada más.
- **Migraciones aplicadas**: `014`, `015` y `016`. `014` dejó
  `public.operador` (`sub` uuid, `aeropuerto`, `activo`, `capacidad`,
  `creado_en`), las columnas `alerta.asignada_a`/`asignada_en` y las funciones
  `registrar_operador(uuid, text, boolean)`, `asignar_alertas(integer)`,
  `activar_cron_asignacion()` y `operador_sello_servidor()`; `015` dejó
  `public.detectar_alertas()`, `public.activar_cron_deteccion()`, la secuencia
  `public.detector_caso_alerta_id_seq` y los índices
  `alerta_generada_regla_unico`, `evento_escaneo_equipaje_tipo_idx` y
  `equipaje_generado_vuelo_idx`. `016` ya estaba aplicada y publica
  `seguridad.nombre_zona(text, text)`.
- **Privilegios de las cinco funciones nuevas**: `registrar_operador`,
  `asignar_alertas`, `activar_cron_asignacion`, `detectar_alertas` y
  `activar_cron_deteccion` tienen ACL `{postgres=X, service_role=X}`: `api_app`
  **no** las ejecuta, tal como declara el `revoke … from api_app` de cada
  migración. El registro y la agenda se escriben con el rol confiable de
  `TITULAR_DSN` (§7).
- **Registro sincronizado**: `public.operador` tiene **dos filas activas**,
  `c.ramos` en `SCL` y `j.quispe` en `LIM`, ambas con `capacidad = 5` (§7): los
  dos operadores de §1, y ningún pasajero ni el presentador con fila.
- **Alertas sin repartir**: hay **31 alertas** y ninguna asignada todavía;
  `alerta.asignada_a` es nulo en todas (§8).
- **Agenda sin activar**: `cron.job` tiene un solo trabajo,
  `latam-avanzar-simulacion`. `activar_cron_asignacion()` y
  `activar_cron_deteccion()` **no** se invocaron, así que no hay reparto ni
  detección automáticos y la cola de §8 sigue libre hasta que se activen
  (`api/datos/APLICACION.md` §4.1).
- **`--sembrar` en esa base**: la advertencia de §1 ya no describe a la base del
  piloto, porque `014` está aplicada; el requisito que queda para sembrar allí es
  la clave de servicio en el entorno (`SUPABASE_SERVICE_KEY`, §3). Las cinco
  cuentas, el login verificado y el alcance observado no cambian.

