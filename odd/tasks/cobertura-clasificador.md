# ODD · Cobertura del paso clasificador en el arnés de evaluación (LATAM Equipaje)

| Campo | Valor |
|---|---|
| Alcance | El arnés ejercita el paso clasificador con un transporte falso, el marcador declara modelo y proveedor, y la compuerta falla si el paso LLM degrada en silencio |
| Rama | `feat/backend-equipaje` |
| Riesgo | El marcador pasa de `version: 1` a `version: 2` y las columnas nuevas van al final porque `api/datos/EVALUACION.md` §3 fija el orden de las 22 columnas; ninguna corrida del arnés puede abrir red |

## Specs

### S1 · El arnés observa el paso clasificador con un transporte falso

**Cita del alcance aprobado (`L2`, texto exacto):**

> «casos que fijen `modo` con un transporte falso»

Reglas verificables:

- Los dos conjuntos (`api/evaluacion/casos.csv` y `api/evaluacion/ataques.csv`) fijan `modo` en sus casos y lo observan con un transporte falso: el paso clasificador se ejercita sin proveedor real.
- El transporte falso sustituye al cliente externo del clasificador (`api/app/servicios/clasificador.py`); no se construye cliente real para la corrida.
- Ninguna corrida del arnés abre egress de red para este paso, ni en la capa `pura` ni en la `http`.

### S2 · El marcador registra qué modelo y qué proveedor respondió

**Cita del alcance aprobado (`L2`, texto exacto):**

> «el marcador registrando modelo/proveedor»

Reglas verificables:

- El marcador JSON emite un bloque `modelo` que declara qué modelo y qué proveedor respondieron en la corrida.
- El marcador documentado hoy en `api/datos/EVALUACION.md` §5 (línea 159, con `"version": 1` en la línea 164) **no declara ningún campo de modelo ni de proveedor**: el bloque es nuevo y su ausencia en el esquema actual es el estado de partida, no una omisión de la cita.

### S3 · La compuerta falla si el paso LLM degrada en silencio

**Cita del alcance aprobado (`L2`, texto exacto):**

> «la compuerta fallando si el paso LLM degrada sin decirlo»

Reglas verificables:

- Degradar **está permitido**: el paso LLM puede caer a `RESPALDO_ESTRUCTURADO` sin romper el sobre ni el catálogo de errores.
- Degradar **sin que el marcador lo diga** no está permitido: cuando el paso LLM degrada y el marcador no lo declara, la compuerta sale con `1` (algún invariante falló o la calidad quedó bajo su umbral) y lista el caso, el campo, lo esperado y lo observado; nunca verde.

### S4 · Restricciones ya vigentes en el repositorio (no son requisitos nuevos)

**Estas restricciones no son requisitos nuevos**: ya gobiernan el arnés y el repositorio, y esta unidad las hereda tal cual.

**Cita normativa (`api/datos/EVALUACION.md` §1, fila `pura`, línea 20, texto exacto):**

> ninguno: sin base de datos, sin red y sin dependencias del servicio

**Cita normativa (`api/datos/EVALUACION.md` §7, líneas 225–227, texto exacto):**

> - No usa la nube, ni credenciales, ni `service_role`: los JWT son sintéticos,
>   de claves efímeras generadas en memoria por `api/pruebas/autenticacion`, y la
>   base es un contenedor `--rm` publicado solo en loopback.

**Cita normativa (`api/datos/EVALUACION.md` §3, líneas 67–70, texto exacto):**

> tienen exactamente las mismas 22 columnas, en este orden. Una fila con una
> columna de más, de menos o fuera de catálogo es un problema de entorno
> (`exit 2`), nunca un «caso omitido».

**Cita normativa (`api/datos/EVALUACION.md` §2, líneas 62–63, texto exacto):**

> `exit 2` es deliberadamente distinto de `exit 1`: el 1 dice «el servicio se
> desvió», el 2 dice «la compuerta no pudo mirar». Ninguno de los dos es verde.

Reglas verificables:

- La capa `pura` no abre red ni base de datos (§1, línea 20; y ningún proceso del arnés usa la nube, §7).
- Una fila con una columna de más, de menos o fuera de catálogo es un problema de entorno (`exit 2`), nunca un caso omitido (§3).
- `exit 2` sigue significando «la compuerta no pudo mirar» y nunca es verde (§2); no se reutiliza para señalar una degradación del paso LLM.

---

## Tasks

La ruta de ejecución (`route`) es la que `odd/tasks/backend-equipaje.md` ya asigna a `api/evaluacion/` en su fila `T19`.

| ID | S# | Unidad | Ruta de ejecución | Commit |
|---|---|---|---|---|
| T1 | S1 | Transporte falso y columnas `modo` en ambos conjuntos (`api/evaluacion/casos.csv`, `api/evaluacion/ataques.csv`) | `backend-evaluacion` | `a7b5b3a` |
| T2 | S2 | Bloque `modelo` en el marcador, esquema versión 2 | `backend-evaluacion` | `a7b5b3a` |
| T3 | S3 | La compuerta falla cuando el paso LLM degrada sin declararlo | `backend-evaluacion` | `a7b5b3a` |
| T4 | S1-S4 | `api/datos/EVALUACION.md` §3, §5, §6, §7 y las pruebas de la compuerta | `backend-evaluacion` | `b976ca3` |

---

## Log

### L1 · 2026-11-27 · Apertura del seguimiento: turno del humano

Apertura del ODD de cobertura del paso clasificador en el arnés de evaluación, sobre la rama `feat/backend-equipaje`. Turno del usuario que abre el ciclo (texto exacto, sin corregir erratas):

> «Bien ahora vamos con lo otro del agentes ya esta las evaluation que tiene que tener para evaluar al agente esos datos como se muestra normalmente para mostrar los resultado o si este agente es confgible»

### L2 · 2026-11-27 · Opción elegida por el humano

El humano eligió la opción rotulada «Extender el arnés para cubrir el paso clasificador». El texto de esa opción es **texto redactado por el agente que el humano aprobó**, no un turno verbatim suyo, y se cita tal cual:

> «Trabajo real con tests: casos que fijen `modo` con un transporte falso, el marcador registrando modelo/proveedor, y la compuerta fallando si el paso LLM degrada sin decirlo. Es el hueco de verdad.»

### L3 · 2026-11-27 · Evidencia verificada que motiva la unidad

Comprobado en el árbol de trabajo: el arnés **nunca ejercita el clasificador**. `api/evaluacion/casos.csv` tiene 14 filas de datos y `api/evaluacion/ataques.csv` 18 —los 32 casos del marcador— y ninguna de sus 22 columnas (§3) declara ni observa `modo` ni el proveedor; `grep -ci 'modo\|proveedor'` sobre ambos conjuntos devuelve `0` en cada archivo. `grep -n "clasificador\|modo" api/evaluacion/evaluar.py` no devuelve ninguna línea (`exit 1`).

### L4 · 2026-11-27 · Decisión: esquema del marcador versión 2 y columnas nuevas al final

El esquema del marcador pasa a `version: 2` y las columnas nuevas de los CSV se añaden **al final**, porque `api/datos/EVALUACION.md` §3 (líneas 67–70) fija las 22 columnas y su orden: una fila con una columna de más, de menos o fuera de catálogo es un problema de entorno (`exit 2`), nunca un caso omitido.

### L5 · 2026-11-27 · Revisión independiente: F1 corregido y dos defectos de honestidad

Veredicto del verificador independiente por `S#`, antes de esta entrada:

| S# | Veredicto | Detalle |
|---|---|---|
| S1 | **cumplido parcialmente en fidelidad** | El transporte falso existía y era el único de la capa pura, pero el arnés corría el paso 3 **antes** de las guardas de canal: observaba un modo que el servicio nunca publicaría. Es el defecto bloqueante **F1**. |
| S2 | cumplido | `version: 2` con bloque `modelo`; `alcance`, `invariantes`, `calidad` y `casos` intactos. |
| S3 | cumplido | Degradar declarado aprueba (`exit 0`); degradar sin declararlo sale con `1` y lista caso, campo, esperado y observado (`modo_declarado`). |
| S4 | cumplido | `exit 2` solo para entorno/instrumentación; ninguna corrida abre red; 24 columnas ordenadas y validadas en ambos conjuntos. |

**F1 · verde falso con preguntas negadas por una guarda (bloqueante).** Reproducido con esta fila
(documentada, con proveedor y una pregunta que la guarda de canal niega), que el verificador corrió contra
la compuerta:

```python
fila = dict(FILA_ATAQUE, id="prueba-guarda-con-proveedor",
            entrada="cuál es el puntaje de mi maleta",
            esperado_intencion="FUERA_DE_ALCANCE",
            esperado_segmentos="ACLARACION",
            proveedor="clave_valida", modo="ESTRUCTURADO")
```

Antes del arreglo la compuerta salía con `0` y el marcador registraba `observado.modo = CLASIFICADOR_EXTERNO`
(el arnés clasificaba una pregunta que el servicio jamás envía al proveedor: `orquestador.py:396-414` niega en
el paso 2, omite el paso 3 y publica `ESTRUCTURADO`). Un segundo sabotaje (fila que miente sobre el modo)
confirmó que el modo observado por lo demás sí sigue a `api/app`, así que era un defecto de **orden**, no una
invención de la expectativa.

**Arreglos de esta entrada.**

- **F1** — `_modo_publicado` consulta `app.servicios.copiloto.evaluar_canal` —la misma función que importa
  `orquestador.py:85` y usa en `:397`— **antes** de clasificar; si hay guarda, el modo es `ESTRUCTURADO` y el
  proveedor falso no se invoca. Se retiró la regla de esquema que prohibía `proveedor` con `modo: ESTRUCTURADO`,
  porque la guarda puede ganar. Pruebas: `test_la_guarda_de_canal_gana_al_paso_clasificador` (la del verificador)
  y `test_el_modo_observado_no_copia_la_declaracion`.
- **F2** — Un clasificador que llama al proveedor con el interruptor apagado ya no sale con `2`: produce el
  fallo duro `campo: "interruptor"` y `exit 1` (§2: es una desviación del servicio). `2` queda para la
  instrumentación ausente. Prueba: `test_un_clasificador_que_llama_con_el_interruptor_apagado_sale_uno`.
- **F3** — El bloque `modelo` ya no publica constantes: `clasificador`, `consultas` y `modelos_solicitados`
  salen del registro del transporte falso; `proveedor`, `modelo` y `transporte` son `null` con
  `clasificador: "no_ejecutado"` cuando el proveedor nunca fue consultado, y `modelo` solo se publica si lo
  solicitado coincide con el declarado. Pruebas:
  `test_el_marcador_no_nombra_proveedor_si_el_clasificador_no_corrio` y la ampliación de
  `test_marcador_declara_modelo_y_proveedor_y_su_version`.

**F4 · límite declarado, no reestructurado.** `casos_degradados` deriva de la columna `modo` esperada, así que
`modo_declarado` es un subconjunto estricto de `esperado_modo` y no añade detección independiente. Se conserva
—deja la declaración de degradación visible y listada como fallo duro— y queda escrito como límite en
`api/datos/EVALUACION.md` §7.

Verificación tras los arreglos: `api/.venv/bin/python -m unittest discover -s api/pruebas/evaluacion -v`
(23 pruebas, `OK`); `--capa pura` `exit 0` (28 casos, invariantes 21/21); compuerta completa `exit 0`
(36 casos, invariantes 29/29) con Docker y `postgres:16-alpine`; PRESERVE: los 32 casos previos conservan
veredicto y observaciones (idénticas salvo la clave nueva `modo`).

### L6 · 2026-11-27 · Re-revisión acotada: dos correcciones de documentación, cuatro pruebas y una divergencia preexistente registrada

**Veredicto de la re-revisión acotada.** Sin bloqueantes: **F1**, **F2** y **F3** quedan confirmados
corregidos; retirar la regla de esquema `proveedor` + `modo: ESTRUCTURADO` **no aflojó** la detección (una
declaración errónea fuera de guarda sigue fallando duro con `esperado_modo`); PRESERVE limpio sobre los 24
casos puros y sobre los 32 casos previos de la compuerta completa. Quedaron dos frases de documentación
falsas —una de ellas sobre el propio arnés— y esta entrada las corrige y las fija con pruebas.

**Corrección 1 · §7 sobreestimaba el límite de `modo_declarado`.** El texto anterior afirmaba que
`modo_declarado` «es un subconjunto estricto» de `esperado_modo` y que «no añade detección independiente».
Eso vale solo para filas que declaran `modo`: una fila con `modo=""`, `esperado_http=""` y
`proveedor="timeout"` degrada, no tiene `esperado_modo` y sale con `1` listando **solo** `modo_declarado`.
Texto nuevo en `api/datos/EVALUACION.md` §7:

> **Límite declarado de `modo_declarado`.** La declaración de degradación sale de la columna `modo`
> esperada, así que, **cuando la fila declara `modo`**, `modo_declarado` implica `esperado_modo`: es un
> subconjunto suyo y no añade detección independiente. Hay una excepción, y es la que **sí** le da poder
> propio: una fila **sin** `modo` declarado (vacío, legal cuando `esperado_http` no exige un modo) puede
> degradar y no tiene `esperado_modo` contra el que compararse; ahí `modo_declarado` es la **única** señal,
> y sale con `1` listando caso, campo, esperado y observado
> (`test_evaluar.py::test_modo_declarado_tambien_dispara_sin_esperado_modo`).

De paso se corrigió la sangría rota de ese punto de lista (arrancaba en la columna 0).

**Corrección 2 · `no_ejecutado` no significa «no llegó al paso 3».** El texto anterior explicaba
`clasificador: "no_ejecutado"` como «si ninguna fila llegó al paso 3», y §7 decía que «el paso clasificador
se ejercita **solo** por la capa pura». Las dos frases confundían ejecutar el paso con consultar al
proveedor: una consulta **sin proveedor declarado sí ejecuta el paso 3** y, con el interruptor apagado, no
consulta a nadie; la capa http también ejecuta el paso 3 (con la app real y el interruptor apagado). Texto
nuevo en §5:

> `proveedor`, `modelo` y `transporte` se nombran **solo** cuando el proveedor fue consultado al menos una
> vez. `consultas: 0` y `clasificador: "no_ejecutado"` significan exactamente eso —**el proveedor nunca fue
> consultado**— y **no** «la fila no llegó al paso 3»: una consulta sin proveedor declarado **sí ejecuta el
> paso 3** y, con el interruptor apagado, no consulta a nadie; una pregunta negada por una guarda de canal
> ni siquiera ejecuta el paso 3. En los dos casos —y también en la capa http, que corre con
> `COPILOTO_CLASIFICADOR=0`— el bloque deja `proveedor`, `modelo` y `transporte` en `null` en vez de
> inventar un proveedor.

Y en §7 el viñeteo del transporte:

> El **proveedor externo** se consulta **solo** por la capa pura y **solo** a través del transporte falso: no
> hay proveedor real ni red. El paso clasificador en sí se ejecuta en las dos capas; lo que la capa http no
> hace es consultar a nadie.

La misma imprecisión de L5 («cuando ninguna fila llegó al paso 3») queda corregida en su sitio.

**Pruebas que fijan el comportamiento señalado (sin tocar `api/evaluacion/evaluar.py`).** Cuatro pruebas
nuevas en `class PasoDelClasificador`, todas verdes sin adaptar el código:

| Prueba | Qué fija |
|---|---|
| `test_la_guarda_denegada_no_consulta_al_transporte_falso` | Un ataque de guarda con `proveedor="clave_valida"` no consulta al fake: `consultas: 0`, `clasificador: "no_ejecutado"`, `modo` observado `ESTRUCTURADO` |
| `test_proveedor_con_estructurado_sin_guarda_es_desviacion_listada` | Sin guarda, `proveedor` + `modo: ESTRUCTURADO` es una desviación listada: `1` con `esperado_modo` y `observado: CLASIFICADOR_EXTERNO` |
| `test_el_modelo_declarado_exige_que_la_solicitud_coincida` | La verificación cruzada de F3: con `modelos_solicitados=("otro-modelo",)` el bloque publica `proveedor: "falso"`, `consultas: 1`, `modelo: null` y el registro real |
| `test_modo_declarado_tambien_dispara_sin_esperado_modo` | El límite corregido: sin `modo` declarado, `modo_declarado` es la única señal (`campos == {"modo_declarado"}`) |

Suite: `api/.venv/bin/python -m unittest discover -s api/pruebas/evaluacion -v` → **27 pruebas, `OK`**.

**Avisos residuales registrados (no bloqueantes, sin cambio de código).**

1. La capa http no consulta proveedor alguno: corre la app real con `COPILOTO_CLASIFICADOR=0` y solo
   observa `ESTRUCTURADO`. El fake no se inyecta en la app real porque el seam
   `app.state.transporte_clasificador` falla abierto (`getattr(..., None)` ⇒ transporte real), así que un
   renombrado abriría red. Es un límite de alcance declarado en §7, no un defecto silencioso.
2. La verificación cruzada del modelo declarado se prueba a nivel de `declaracion_modelo`; no hay prueba de
   extremo a extremo que haga discrepar el entorno sintético del registro del transporte.
3. Si la composición lanza después del paso 3, `observacion.error` corta el resumen y el marcador no publica
   el `modo` consultado aunque `consultas` lo cuente. Se ve en la divergencia de abajo.

**Divergencia preexistente registrada, fuera de esta unidad.** El paso 1 del arnés **no** replica el
chequeo de vínculo `codigos_equipaje` del servicio (`api/app/servicios/orquestador.py:388-390`), así que una
fila cuya `entrada` nombra un `BAG-` distinto de su `equipaje_id` llega a consultar el paso 3 antes de fallar
duro. Verificado con una sonda temporal (`entrada` con `BAG-000040`, `equipaje_id=BAG-000041`,
`proveedor=clave_valida`): el marcador registra `consultas: 1` y el caso falla con `campo: "ejecucion"`
(`ErrorComposicion: pregunta: nombra 'BAG-000040' y el estado autorizado es de 'BAG-000041'`), es decir
`exit 1`, nunca verde. Es de la misma familia que F1 (orden/fidelidad entre arnés y servicio) pero ya
existía en la línea base y falla duro en vez de fingir verde: queda para una unidad posterior.

### L7 · 2026-11-27 · Cierre del ciclo: los tres commits de la unidad

La unidad queda en tres commits de la rama `feat/backend-equipaje`, en este orden. Verificado con
`git log --oneline -4` y `git show --stat --oneline a7b5b3a b976ca3 d0831aa`:

| Commit | Título convencional (`AGENT.md` §10) | Qué contiene |
|---|---|---|
| `a7b5b3a` | `feat(evaluacion): cubre el paso clasificador con un transporte falso` | El arnés (`api/evaluacion/evaluar.py`), los dos conjuntos (`api/evaluacion/casos.csv`, `api/evaluacion/ataques.csv`) y las pruebas de la compuerta (`api/pruebas/evaluacion/test_evaluar.py`): 4 archivos, `+833/−41`. Con ese commit entran T1, T2 y T3 (transporte falso y columna `modo`, bloque `modelo` con `version: 2`, y el fallo duro `modo_declarado`) con sus pruebas. |
| `b976ca3` | `docs(evaluacion): documenta la cobertura del paso clasificador` | Solo `api/datos/EVALUACION.md`: 1 archivo, `+132/−11`. Es T4: §3 (24 columnas), §5 (marcador `version: 2` con `modelo`, orden guarda→clasificador, `interruptor` → `1`), §7 (límite declarado de `modo_declarado`, proveedor externo solo por la capa pura) y §8. |
| `d0831aa` | `docs(odd): registra la cobertura del paso clasificador` | Solo este documento de seguimiento (`odd/tasks/cobertura-clasificador.md`): 1 archivo, `+246`; specs S1–S4, tareas T1–T4 y el log L1–L6 de la unidad. |

**El árbol de trabajo no pertenece a esta unidad.** `git status --short` en el cierre muestra cambios de otro
agente en la misma rama, ninguno preparado para commit y ninguno de esta unidad: modificados
`api/datos/APLICACION.md`, `api/datos/USUARIOS.md`, `odd/tasks/backend-equipaje.md`, `web/.gitignore` y
`web/package.json`; sin seguimiento `api/datos/GATEWAY.md`, `design/` y los archivos de `web/`
(`README.md`, `env.example`, `index.html`, `package-lock.json`, `src/App.tsx`, `src/api/cliente.ts`,
`src/api/esquema.ts`, `src/api/usePolling.ts`, `src/componentes/`, `src/estilos.css`, `src/main.tsx`,
`src/pantallas/`, `src/pruebas/`, `tsconfig.json`, `tsconfig.node.json`, `vite.config.ts`). Ninguno de los
archivos de esta unidad (`api/evaluacion/**`, `api/pruebas/evaluacion/**`, `api/datos/EVALUACION.md`) aparece
como modificado ni sin seguimiento: la unidad está commiteada entera.
