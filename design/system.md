# Sistema de diseño · LATAM Equipaje

Este documento **captura** el lenguaje visual que ya existe en el repositorio; no inventa uno
nuevo. Sus fuentes son tres, en orden de precedencia:

1. **Contrato** — `AGENT.md` §9 (marca, tokens y estados de UI) y la cáscara ya desplegada
   `web/src/estilos.css`.
2. **Prototipo** — el panel HTML+CSS de `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb`,
   celda 10 (la que define `PANEL_HTML` y el componente `#latam-app`), que es el diseño de
   referencia de la aplicación.
3. **Gráficos** — la paleta de las celdas de matplotlib de los cuadernos de análisis.

**Regla de precedencia:** un token de extensión **nunca** sobrescribe un token de contrato; solo
cubre roles que el contrato no define. Los seis tokens de marca de `AGENT.md:1083` son
**vinculantes**: índigo, coral, profundo, gris, grilla y fondo.

**Cuaderno excluido.** `AGENT.md:55-58` (§1.3) excluye de lectura, ejecución y commit el cuaderno
del panel que contiene credenciales de trabajo. Este documento **no lo cita ni extrae valores de
él**: el único prototipo citado es `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb`. Cuando un
rol visual no aparece en ese cuaderno, se compone con tokens ya declarados y se documenta como
**derivado**, nunca como citado.

**Convención de citas.** Cada fila cita su origen. En los `.ipynb` la cita es `archivo → celda N`,
no `archivo:línea`, porque el cuaderno es JSON de una sola línea y los números de línea no son
estables ni legibles. Para reproducir cualquier valor de cuaderno:

```bash
python3 -c "
import json
nb = json.load(open('notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb'))
print(''.join(nb['cells'][10]['source']))
"
```

Este trabajo es **untracked**: no tiene documento ODD asociado, por eso `design/latam-equipaje/design.json`
omite el campo `feature`.

---

## Niveles de token

| Nivel | Qué cubre | Precedencia | Dónde vive |
| --- | --- | --- | --- |
| `contrato` | Marca, superficie, tipografía base, radio y sombra de la cáscara | Vinculante | `AGENT.md:1083`, `web/src/estilos.css:9-21` |
| `extensión` | Neutros suaves y roles de estado del prototipo de cuaderno | Aditiva | Cuadernos, celdas de interfaz |
| `cromo` | Marco de teléfono y cabecera móvil del panel de pasajero | Aditiva, solo panel de pasajero | **Derivada** de `contrato` + `extensión`, sin cuaderno de origen |
| `gráficos` | Escala categórica y celdas de tabla de los cuadernos de análisis | Aditiva, solo informes y tablas | Celdas de matplotlib |

---

## Colores · nivel contrato (vinculantes)

| Token | Valor | Origen | Uso |
| --- | --- | --- | --- |
| `--indigo` | `#1B0088` | `AGENT.md:1083` · `web/src/estilos.css:9` | Acción primaria, cabecera `hero`, filete de foco de sección, cifras destacadas |
| `--coral` | `#ED1650` | `AGENT.md:1083` · `web/src/estilos.css:10` | Acento: regla del `hero`, subrayado de pestaña activa, banda de error, anillo de foco. **Nunca texto pequeño sobre blanco** (4,35:1) |
| `--profundo` | `#0F004F` | `AGENT.md:1083` · `web/src/estilos.css:11` | Texto principal, encabezados, hover de la acción primaria |
| `--gris` | `#4D4D4D` | `AGENT.md:1083` · `web/src/estilos.css:12` | Texto secundario, metadatos, bordes de campo en la cáscara |
| `--grilla` | `#DCD7EF` | `AGENT.md:1083` · `web/src/estilos.css:13` | Bordes, separadores, esqueleto de carga, deshabilitado |
| `--fondo` | `#F5F3FB` | `AGENT.md:1083` · `web/src/estilos.css:14` | Fondo de página y de superficies hundidas |
| `--superficie` | `#FFFFFF` | `web/src/estilos.css:15` | Tarjetas, paneles, campos |
| `--coral-tenue` | `#FDE8EE` | `web/src/estilos.css:16` | Relleno de la banda de error |
| `--indigo-tenue` | `#ECE7FB` | `web/src/estilos.css:17` | Relleno de avisos `info`, `code`, acción secundaria en hover |

Los nueve últimos no aparecen en `AGENT.md:1083`; provienen de la cáscara que ya se está
escribiendo, así que también son vinculantes para los paneles.

## Colores · nivel extensión (prototipo de cuaderno)

Todos existen en `notebooks/LATAM_Equipaje_Sistema_Multiagente.ipynb` → celda 10, salvo donde se
indica. Son **aditivos**: cubren neutros que el contrato no define.

| Token | Valor | Origen | Uso |
| --- | --- | --- | --- |
| `--deep-ui` | `#140A45` | `..._Sistema_Multiagente.ipynb` → celda 10 (`--deep`) | Texto de cuerpo del prototipo; en los tableros, texto sobre superficies claras cálidas |
| `--muted-ui` | `#595473` | `..._Sistema_Multiagente.ipynb` → celda 10 (`--muted`) | Metadatos, ayudas, texto secundario del prototipo (7,14:1 sobre blanco) |
| `--edge-ui` | `#E1DBEE` | `..._Sistema_Multiagente.ipynb` → celda 10 (`--edge`) | Borde de tarjeta, pestaña, chip y campo del prototipo |
| `--shell` | `#F9F8FD` | `..._Sistema_Multiagente.ipynb` → celda 10 | Fondo de la cáscara del panel (más claro que `--fondo`) |
| `--badge-bg` | `#EEE8FF` | `..._Sistema_Multiagente.ipynb` → celda 10 (`.badge`) | Fondo de insignia informativa |
| `--alert-badge-bg` | `#FFE7EF` | `..._Sistema_Multiagente.ipynb` → celda 10 (`.badge.alerta`) | Fondo de insignia de alerta |
| `--alert-badge-text` | `#9B0735` | `..._Sistema_Multiagente.ipynb` → celda 10 (`.badge.alerta`) | Texto de insignia de alerta (7,24:1 sobre su fondo) |
| `--input-border` | `#BCB2D5` | `..._Sistema_Multiagente.ipynb` → celda 10 (`select`, `textarea`) | Borde de campo del prototipo, más suave que `--gris` |
| `--primary-hover` | `#3212AC` | `..._Sistema_Multiagente.ipynb` → celda 10 (`.primary:hover`) | Hover de la acción primaria (11,55:1 con texto blanco) |
| `--hero-microcopy` | `#E1D7FF` | `..._Sistema_Multiagente.ipynb` → celda 10 (`.hero small`) | Antetítulo del `hero` sobre índigo (10,96:1) |
| `--focus-ring` | `#B20F3B` | `..._Sistema_Multiagente.ipynb` → celda 10 (`:focus-visible`) | Anillo de foco del prototipo. Los tableros usan `--coral` (cáscara) para no partir el foco en dos; el valor queda documentado para textos sobre relleno claro |
| `--trend-cell` | `#FDEAF0` | `notebooks/LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` → celda 2 (`td.mejor-metrica`) | Celda de mejor métrica en tablas de cuaderno; nunca en listas operativas |
| `--zebra-row` | `#F5F3FC` | `notebooks/LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` → celda 2 (`tr:nth-child(even)`) | Fila alterna de tablas de cuaderno. Es **1 unidad** distinta de `--fondo` (`#F5F3FB`); no son el mismo token |

La pestaña activa **no** tiene token propio: en la celda 10 la regla `.tab[aria-selected="true"]`
usa `var(--soft)`, que es exactamente `--fondo`. Los tableros pintan ese estado con `--fondo`.

## Colores · nivel cromo derivado

El panel de pasajero dibuja un marco de teléfono y una cabecera móvil. Ese cromo **no existe como
color propio en la celda 10**, así que no se cita: se compone con tokens ya declarados arriba y
cada rol queda documentado como derivación.

| Rol derivado | Token permitido | Derivación |
| --- | --- | --- |
| Marco del teléfono | `--profundo` | El neutro más oscuro del contrato; `--gris` no alcanza el contraste de un marco |
| Sombra del teléfono | `--sombra` | Es la única elevación declarada; el marco no inventa una segunda |
| Indicador de inicio | `--muted-ui` | Neutro medio del prototipo (celda 10), visible sobre `--profundo` como elemento decorativo |
| Regla de la cabecera | `--coral` | El coral de contrato ya es la regla del `hero` en la celda 10 |
| Cabecera en degradado | `--indigo` → `--profundo` | Degradado de dos tokens de contrato; no hay un tercer color |
| Antetítulo de la cabecera | `--hero-microcopy` | Mismo rol que `.hero small` en la celda 10 (10,96:1 sobre índigo) |
| Bloque de dato móvil | `--fondo` | Superficie hundida ya declarada; `--shell` queda para la cáscara |
| Rótulo de sección (`eyebrow`) | `--muted-ui` | Reusa el rol de `.label` con el neutro del prototipo (7,14:1 sobre blanco) |
| Fondo del estudio de la demo | `--fondo` | Fondo de página del contrato |

## Colores · nivel gráficos (escala categórica)

| Token | Valor | Origen |
| --- | --- | --- |
| `--chart-1` | `#1B0088` | `notebooks/LATAM_Equipaje_Patrones_KMeans.ipynb` → celda 9 (`paleta[0]` = `INDIGO`) |
| `--chart-2` | `#715BA8` | `Patrones_KMeans.ipynb` → celda 9 |
| `--chart-3` | `#655477` | `Patrones_KMeans.ipynb` → celda 9 |
| `--chart-4` | `#0F004F` | `Patrones_KMeans.ipynb` → celda 9 |
| `--chart-5` | `#4D4D4D` | `Patrones_KMeans.ipynb` → celda 9 |
| `--chart-6` | `#5E56A1` | `Patrones_KMeans.ipynb` → celda 9 |
| `--chart-7` | `#8433AF` | `Patrones_KMeans.ipynb` → celda 9 |

Los cinco primeros coinciden con los tokens de contrato; la escala es un despliegue categórico de
la misma familia cromática. Las celdas vecinas usan además `#E4DFF4` (serie “omitidas”,
`notebooks/LATAM_Equipaje_Modelo_Predictivo.ipynb` → celda 11) y `#8176A7`, `#8F859F`, `#A49BBB`
(`Algoritmos_de_Busqueda.ipynb` → celda 9): **no** se promueven a token porque son series
puntuales de un solo gráfico.

## Contraste verificado

Calculado con la fórmula de WCAG 2.1 sobre los valores hexadecimales de arriba (sRGB).

| Par | Ratio | Veredicto |
| --- | --- | --- |
| `--profundo` sobre `--fondo` | 16,85:1 | AA y AAA texto normal |
| `--profundo` sobre `--superficie` | 18,53:1 | AA y AAA |
| `--gris` sobre `--superficie` | 8,45:1 | AA y AAA |
| `--muted-ui` sobre `--superficie` | 7,14:1 | AA y AAA |
| `--alert-badge-text` sobre `--alert-badge-bg` | 7,24:1 | AA y AAA |
| `--indigo` sobre `--badge-bg` | 12,57:1 | AA y AAA |
| `--hero-microcopy` sobre `--indigo` | 10,96:1 | AA y AAA |
| Blanco sobre `--indigo` | 14,98:1 | AA y AAA |
| Blanco sobre `--primary-hover` | 11,55:1 | AA y AAA |
| `--muted-ui` sobre `--fondo` | 6,49:1 | AA y AAA |
| `--muted-ui` sobre `--shell` | 6,76:1 | AA y AAA |
| `--gris` sobre `--shell` | 8,00:1 | AA y AAA |
| `--alert-badge-text` sobre `--superficie` | 8,48:1 | AA y AAA (texto de error de campo) |
| `--alert-badge-text` sobre `--coral-tenue` | 7,25:1 | AA y AAA |
| `--profundo` sobre `--coral-tenue` | 15,84:1 | AA y AAA |
| `--gris` sobre `--grilla` | 6,04:1 | AA (botón deshabilitado legible) |
| `--focus-ring` sobre `--superficie` | 6,94:1 | AA; supera 3:1 de información visual |
| `--coral` sobre `--superficie` | 4,35:1 | **No** AA para texto normal; sí para texto grande (≥ 18,66 px bold / 24 px) y para bordes, reglas y foco (3:1) |

Regla derivada, ya escrita en `web/src/estilos.css:4-6`: el coral nunca es color de texto pequeño
sobre blanco. Para texto de alerta se usa `--alert-badge-text` o `--profundo`.

---

## Tipografía

Stacks del sistema, sin fuentes remotas.

| Token | Valor | Origen |
| --- | --- | --- |
| `--fuente` | `system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif` | `web/src/estilos.css:18` |
| `--mono` | `ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace` | `web/src/estilos.css:19` |

**LATAM Sans** es la tipografía de marca real. Es propietaria y solo se licencia comercialmente
(https://www.blackletra.com/custom/latam-sans), así que **no se carga ni se referencia por URL**:
`AGENT.md:1083` exige sans del sistema y las reglas del tablero prohíben fuentes remotas. Las
métricas del sistema son la aproximación aceptada.

Dos roles, uno por panel. Sin escalas intermedias inventadas.

| Rol | Token de tamaño / interlínea | Valor | Origen |
| --- | --- | --- | --- |
| Panel de operador · base | `--text-ops-base` / `--leading-ops` | `14px` / `1.4` | Derivado de `#latam-app{font:15px/1.5}` (celda 10) y `body{font-size:16px;line-height:1.55}` (`web/src/estilos.css:37-38`); el panel denso baja a 14/1,4 |
| Panel de operador · dato | `--text-ops-data` / `--leading-ops-data` | `13px` / `1.3` | Prototipo: `.metric span`, `.route small` y `.muted` en `12-13px` (celda 10) |
| Panel de pasajero · base | `--text-pax-base` / `--leading-pax` | `16px` / `1.5` | `web/src/estilos.css:37-38` |
| Panel de pasajero · dato | `--text-pax-data` / `--leading-pax-data` | `15px` / `1.35` | Tamaño: `#latam-app{font:15px/1.5}` (celda 10). Interlínea: **derivada**, `1.5 × 0,9 = 1,35`, para bloques de dato |

Escala de títulos tomada del prototipo, no inventada.

| Rol | Token | Valor | Origen |
| --- | --- | --- | --- |
| Título de `hero` | `--text-hero` | `34px` / `1.15`, `letter-spacing:-0.035em` | celda 10: `.hero h2{font-size:clamp(24px,4vw,34px);line-height:1.15}` |
| Título de tarjeta | `--text-title` | `19px` / `1.25`, `letter-spacing:-0.02em` | celda 10: `.card h3{font-size:19px}` |
| Título de pantalla móvil | `--text-mobile-title` | `calc(var(--text-hero) * 0.85)` = `28,9px` / `1.15`, `letter-spacing:-0.04em` | **Derivado** de `--text-hero` (celda 10, `clamp(24px,4vw,34px)`): el cuaderno permitido no define un título móvil |
| Rótulo (`label`, `eyebrow`) | `--text-label` | `13px` / `1.3`, peso 700 | celda 10: `.label{font-size:13px;font-weight:700}` |
| Micro (`muted`, fuente, pie) | `--text-micro` | `12px` / `1.3` | celda 10: `.metric span{font-size:12px}` |
| Dato tabular | — | `font-variant-numeric: tabular-nums` en toda cifra, código y hora | Requisito del tablero de densidad; el prototipo no lo declara |

---

## Espaciado

Paso de 4 px. Ocho valores, sin pasos intermedios.

| Token | Valor |
| --- | --- |
| `--space-1` | `4px` |
| `--space-2` | `8px` |
| `--space-3` | `12px` |
| `--space-4` | `16px` |
| `--space-5` | `24px` |
| `--space-6` | `32px` |
| `--space-7` | `48px` |
| `--space-8` | `64px` |

`--space-8` es **derivado** (`--space-7` + `--space-4`, mismo paso de 4 px) y separa secciones
completas en la dirección minimalista. La medida de lectura `--measure: 68ch` también es derivada
de la guía de composición de `gentle-ui-design` (`references/composition-and-feedback.md`); la
celda 10 no fija medida.

El prototipo usa `gap:8px` y `gap:15px` en `.layout` (celda 10) y `padding:14px`/`19px` en
`.card`. Los tableros los normalizan a `--space-4` (16 px) y `--space-5` (24 px) para respetar el
paso de 4 px; esa normalización es una decisión de este documento, no un valor del prototipo.

| Medida de densidad | Token | Valor | Origen |
| --- | --- | --- | --- |
| Alto de fila de escritorio | `--row-height` | `36px` (rango aceptado 36-40 px) | Decisión del tablero de densidad; el prototipo no fija alto de fila |
| Objetivo táctil móvil | `--tap-target` | `44px` mínimo | Guía de interfaces adaptativas de `gentle-ui-design` (`references/adaptive-interfaces.md`: objetivo de ~44 × 44 px); la celda 10 no fija alto de control |

---

## Radios

| Token | Valor | Origen |
| --- | --- | --- |
| `--radius-shell` | `10px` | `web/src/estilos.css:20` (`--radio:10px`) |
| `--radius-card` | `14px` | celda 10: `.card{border-radius:14px}` |
| `--radius-control` | `9px` | celda 10: `.primary`, `select`, `textarea` |
| `--radius-pill` | `100px` | celda 10: `.badge{border-radius:100px}` |
| `--radius-panel` | `20px` | celda 10: `#latam-app{border-radius:20px}` · marco de teléfono y cáscaras de demostración |

Valores del prototipo **no** promovidos, por ser puntuales: `8px` (`.tab`, `.chip`, `.route li`),
`5px` (`.route li` de escritorio) y `11px` (`.message`), todos de la celda 10. Los tableros usan
los seis tokens de arriba.

## Sombras

| Token | Valor | Origen |
| --- | --- | --- |
| `--sombra` | `0 1px 2px rgb(15 0 79 / 8%), 0 6px 18px rgb(15 0 79 / 6%)` | `web/src/estilos.css:21` |

Una sola elevación para tarjetas, paneles y el marco de teléfono. No hay tarjetas elevadas dentro
de tarjetas: la agrupación se resuelve con proximidad, alineación y bordes (`--edge-ui`,
`--grilla`).

---

## Reglas de componentes

Extraídas del prototipo (heredadas tal cual) y, donde se indica, fijadas por este documento.

| Componente | Regla | Origen |
| --- | --- | --- |
| `.hero` | Fondo `--indigo`, texto blanco, antetítulo `--hero-microcopy`, regla inferior de 5 px `--coral`, alto contenido (34 px) | celda 10 |
| `.badge` | Píldora `--badge-bg` con texto `--indigo`, 12 px peso 700. **Siempre con texto**; nunca solo color | celda 10 |
| `.badge.alerta` | Fondo `--alert-badge-bg`, texto `--alert-badge-text`. Se usa para prioridad `ALTA` y para `requiere_humano` | celda 10 |
| `.tabs` / `.tab` | Pestaña inactiva `--muted-ui` sobre blanco; activa `--fondo`, texto `--indigo` y subrayado `--coral` de 3 px. Estado solo por `aria-selected` | celda 10 |
| `.panel` | Superficie blanca con relleno `--space-5`, sin borde redondeado propio cuando vive dentro de `.layout` | celda 10 |
| `.layout` | Rejilla de dos columnas: sidecar `minmax(220px,.85fr)` + contenido `minmax(0,2fr)`. Bajo 650 px colapsa a una columna | celda 10 |
| `.card` | Fondo blanco, borde 1 px `--edge-ui`, radio `--radius-card`, relleno 19 px (normalizado a `--space-5`) | celda 10 |
| `.label` | 13 px, peso 700, `margin:12px 0 5px`; asociado con `for` | celda 10 |
| `select` / `textarea` | Borde 1 px `--input-border`, radio `--radius-control`, relleno 9 px, ancho 100 %. La cáscara usa `--gris` como borde: ver “Divergencias” | celda 10 · `web/src/estilos.css:286` |
| `.primary` | Fondo `--indigo`, texto blanco, radio `--radius-control`, peso 700; hover `--primary-hover`; deshabilitado con `--grilla` y texto `--gris` más motivo visible | celda 10 |
| `.pills` / `.chip` | Chip en `--fondo` con borde `--edge-ui` y texto `--indigo`; se usa para filtros y preguntas sugeridas. Un chip se distingue de una insignia: el chip es un control (`button`), la insignia no | celda 10 |
| `.summary` / `.metric` | Rejilla de 3 celdas iguales en `--fondo`; rótulo `--muted-ui` 12 px arriba, valor en negrita debajo. Máximo una banda por vista: no es un tablero de KPI decorativo | celda 10 |
| `.route` | Lista ordenada; cada paso con filete izquierdo `--coral` de 3 px, número en `--indigo`, zona en negrita y `nodo_id` en 12 px. El paso final es destino de verificación, no una acción del sistema | celda 10 |
| `.notice` / `.muted` | Banda o texto secundario separado por borde superior `--edge-ui`; el aviso de riesgo explica el motivo cuando no hay puntaje | celda 10 |
| `.eyebrow` | Rótulo de sección en mayúsculas, 12 px peso 700, color `--muted-ui` (7,14:1 sobre blanco) | **Derivado**: la celda 10 no define `eyebrow`; se reusa el rol de `.label` con el neutro del prototipo |
| `.phone`, `.handle`, `.mobile-head`, `.mobile-card` | Marco `--profundo` con radio `--radius-panel` y `--sombra`; `handle` 76x5 px `--muted-ui`; cabecera con degradado `--indigo` → `--profundo` y regla `--coral`; bloque de dato `--fondo`. Solo en el panel de pasajero | **Derivado** de tokens permitidos: la celda 10 no dibuja teléfono |
| Banda de avisos | Fondo `--indigo-tenue`, filete izquierdo `--indigo` de 4 px; el nivel `atencion` añade filete `--coral` y no cambia el color del texto | `web/src/estilos.css:414-436` · `AGENT.md:1081` |
| Error | Fondo `--coral-tenue`, borde `--coral`, mensaje `--profundo` en negrita, `error.mensaje` textual de `AGENT.md:265-273` y `traza_id` copiable | `web/src/estilos.css:438-460` · `AGENT.md:1081` |
| Esqueleto de carga | Líneas de 12-14 px con `--grilla` y animación `brillo`; se desactiva con `prefers-reduced-motion: reduce` | `web/src/estilos.css:383-412` |
| Vacío / sin datos | Banda con borde punteado `--grilla` en `--fondo` y una frase explícita. “Sin datos al corte” nunca dice “perdido” | `web/src/estilos.css:369-376` · `AGENT.md:1081` |
| Frescura | Toda vista declara `corte_utc` o `generado_en` y `version_datos` en el pie, en `--gris` 12 px | `AGENT.md:1081` · celda 10 (`.muted`) |
| Riesgo | El puntaje `riesgo` **nunca** aparece en la lista de alertas: solo en el detalle, y siempre con `umbral`, `modelo` y `corte_utc` | `AGENT.md:417-427`, `AGENT.md:938-953` |
| Estado visible | Prioridad, estado de alerta y estado de equipaje siempre con etiqueta escrita; el color acompaña, no informa solo | Requisito de accesibilidad de los tableros |
| Foco | `outline: 3px solid var(--coral); outline-offset: 2px` en `:focus-visible`; nunca se elimina | `web/src/estilos.css:43-46` || Movimiento | Transiciones de 120-160 ms solo para cambio de estado; `prefers-reduced-motion: reduce` las anula | `web/src/estilos.css:408-412` |

## Divergencias y notas de origen

Se documentan tal cual, sin corregir el código fuente de otros dueños.

1. **“Los mismos tokens usados en los cuadernos”** (`AGENT.md:1083`). Es exacto para la paleta de
   gráficos: `#1B0088`, `#ED1650`, `#0F004F`, `#4D4D4D` y `#DCD7EF` aparecen literalmente en las
   celdas de matplotlib (`LATAM_Equipaje_Algoritmos_de_Busqueda.ipynb` → celda 2,
   `LATAM_Equipaje_Modelo_Predictivo.ipynb` → celda 2, `LATAM_Equipaje_Patrones_KMeans.ipynb` →
   celda 2). **No** es exacto para los neutros de la interfaz del prototipo: `#140A45`, `#595473`,
   `#E1DBEE`, `#F9F8FD`, `#EEE8FF`, `#FFE7EF`, `#9B0735`, `#BCB2D5`, `#3212AC` y `#E1D7FF` no
   provienen de la paleta de marca ni figuran en `AGENT.md`. Por eso este documento los separa en
   un nivel de extensión en lugar de presentarlos como tokens de marca. El cromo de teléfono de los
   tableros es una derivación de tokens permitidos, no un color de cuaderno.
2. **`--soft` del prototipo vs `--fondo` del contrato.** El prototipo define `--soft:#f5f3fb`
   (celda 10), idéntico a `--fondo` del contrato. La fila alterna de las tablas de cuaderno usa
   `#F5F3FC` (celda 2 de `Algoritmos_de_Busqueda`), **1 unidad** distinta. Son dos roles con casi
   el mismo color; no se deben intercambiar.
3. **Borde de campo.** El prototipo usa `#BCB2D5` (celda 10); la cáscara usa `var(--gris)`
   (`web/src/estilos.css:286`). Los tableros renderizan `--input-border`, el valor del prototipo, y
   dejan constancia para que el dueño de `web/` decida la reconciliación.
4. **Anillo de foco.** Prototipo: `2px solid #B20F3B` (celda 10). Cáscara: `3px solid var(--coral)`
   (`web/src/estilos.css:43-46`). Los tableros usan la cáscara; `--focus-ring` queda documentado.
5. **Valores retirados por falta de fuente permitida.** El cuaderno del panel con credenciales de
   trabajo está excluido (`AGENT.md:55-58`), así que ningún token puede citarse desde ahí y
   re-citarlo al cuaderno permitido sería falso. Se eliminaron `#EEEAFB` (pestaña activa, ahora
   `--fondo`), `#211B38`, `#29203E26`, `#25203A`, `#EB1750`, `#29166A`, `#EBE5FF`, `#F3F0FA`,
   `#695789`, `#EFEDF6`, `32px` (radio de teléfono, ahora `--radius-panel: 20px` de la celda 10) y
   `29px` (título móvil, ahora derivado de `--text-hero`).
6. **Coral de marca.** `worldvectorlogo.com` (logotipo LATAM) publica `#ED1650`; `brandfetch.com`
   (LATAM Airlines) publica `#ED1550`. Difieren solo en el canal verde y son visualmente
   indistinguibles. Se adopta `#ED1650` porque es el valor de `AGENT.md:1083` y de la cáscara.
7. **Radios y relleno del prototipo.** La celda 10 mezcla radios de 20, 14, 11, 9, 8 y 5 px y
   rellenos de 14/19 px. Este documento promueve seis radios y el paso de 4 px; el resto quedó como
   valor puntual, no como token.
8. **Sin token de riesgo.** No existe ni debe existir un token de color para el puntaje: `riesgo`
   es un dato con `umbral`, `modelo` y `corte_utc`, y su banda usa `--fondo`, `--edge-ui` y texto
   `--profundo`. Pintar el puntaje de rojo o verde inventaría una semántica que el contrato no
   define (`AGENT.md:645-651`).

---

## Dirección 04 · minimalista y responsive

Nació de un pedido literal del usuario («más moderno y minimalista en lo que se muestra, no hay que
tanto asustar al usuario y que sea responsive»). Vive en
`design/latam-equipaje/04-minimalista.html` y **no agrega colores**: usa solo los de arriba. Extiende
dos medidas (`--space-8`, `--measure`) para el aire y la medida de lectura de la dirección.

Reglas vinculantes para cualquier panel que siga esta dirección:

| Regla | Detalle |
| --- | --- |
| Una tarea por pantalla | Un título de tarea, tres alertas como máximo y una sola acción primaria; el resto se abre con `details` |
| Coral contenido | El coral aparece **una vez** por vista —filete de la alerta que requiere acción hoy— más el anillo de foco. Nunca es fondo ni relleno de tarjeta |
| Sin jerga en la copia primaria | El titular dice qué pasó en lenguaje llano; `ALT-…`, `BAG-…`, `traza_id` y los códigos de estado viven en tipografía secundaria de 12 px |
| Próximo paso explícito | Toda vista responde «qué hago ahora» con una acción y su consecuencia |
| Responsive por contenedor | Las reglas usan `@container`, no `@media`: el mismo marcado responde al ancho de su contenedor. Cortes: `< 560` apilado, `560-1023` intermedio, `≥ 1024` con riel. Bajo el corte, el riel se reemplaza por un menú etiquetado (`details > summary`), no por un riel comprimido |
| Objetivos táctiles | Todo control mide al menos `--tap-target` (44 px) y ninguna acción depende de `hover` |

## Superficie 05 · acceso con enlace por correo

`design/latam-equipaje/05-acceso.html` implementa el requisito de `AGENT.md:812-847` (§8) que el
frontend no tenía: una pantalla de acceso con **enlace mágico** por correo, sin contraseña.

| Regla | Detalle |
| --- | --- |
| Emisor | Supabase Auth emite el enlace; la app no pide ni guarda contraseñas |
| Sin secretos en pantalla | Nunca se muestran el identificador de la sesión, el token ni los metadatos editables por el usuario |
| Permisos en el servidor | Rol y aeropuerto se resuelven al verificar la sesión; la pantalla no decide el alcance ni lo pone en la URL |
| Estados | Siete variantes visibles: validando, enviando, enviado, enlace vencido o inválido, error del proveedor o de red, ya autenticado y sin permisos asignados |
| Vigencia del enlace | La copia dice que el enlace vence y sirve una sola vez, sin afirmar ninguna duración: la caducidad la fija la configuración del proyecto de Supabase Auth y el artboard estático no puede conocerla. El único dato de tiempo es el marcador `{{vigencia_enlace}}`, dibujado como píldora punteada, que la app reemplaza con el valor configurado; sin configuración disponible el marcador se queda visible en lugar de rellenarse con un valor adivinado, y si la configuración cambia cambia el valor, nunca el texto (`design/latam-equipaje/05-acceso.html:285`, `:348`, `:451`) |
| Accesibilidad | Un solo campo etiquetado, `autocomplete="email"`, `inputmode="email"`, foco visible, error con `role="alert"` y `aria-describedby` sobre el campo, y contraste AA en toda la pantalla |
