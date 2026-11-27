# OpenAPI publicado y tipos TypeScript generados

`AGENT.md` §4.4 es la norma: el OpenAPI que publica el servicio es la **fuente
de verdad** del contrato y los tipos del frontend se **generan**, no se escriben
a mano. Este documento fija cómo se exporta la copia literal y cómo se
regeneran los tipos; las pruebas del contrato lo comprueban en cada ejecución.

## Qué hay y quién lo produce

| Archivo | Papel | Se edita a mano |
|---|---|---|
| `api/pruebas/contrato/snapshot_openapi.json` | Copia literal del documento que publica `crear_app()` en `GET /api/v1/openapi.json`: las seis rutas del corte (salud más las cinco del contrato), el esquema `http`/`bearer` `SupabaseJwt`, los modelos tipados y el `429 LIMITE_EXCEDIDO` | **Nunca**: lo escribe el ayudante |
| `web/src/api/tipos.gen.ts` | Tipos TypeScript generados desde ese snapshot con `openapi-typescript` fijado en `web/package.json` | **Nunca**: lo escribe el generador |
| `api/scripts/exportar_openapi.py` | Ayudante reproducible: captura el snapshot y ejecuta el generador local | Es el único punto de cambio |
| `api/pruebas/contrato/test_openapi_snapshot.py` | El documento **vivo** es igual al snapshot, byte a byte; y el snapshot publica exactamente las seis rutas del corte | — |
| `api/pruebas/contrato/test_tipos_generados.py` | Los tipos commiteados son la generación del snapshot, byte a byte, hecha en un directorio temporal | — |

La copia es **canónica** para que el diff signifique algo: claves ordenadas,
UTF-8 sin BOM, sangría de dos espacios, un único salto de línea final y **sin
marcas de tiempo**. Dos ejecuciones seguidas producen los mismos bytes.

## Comandos exactos

Desde la raíz del repositorio:

```bash
# 1. Dependencia única del generador, fijada exacta en web/package.json.
#    `--no-package-lock` mantiene el árbol sin lockfile: la versión ya es exacta.
npm --prefix web install --no-package-lock

# 2. Snapshot + tipos (lo normal después de tocar el contrato).
api/.venv/bin/python api/scripts/exportar_openapi.py

# 3. Verificación: el contrato publicado y los tipos coinciden con lo commiteado.
api/.venv/bin/python -m unittest discover -s api/pruebas/contrato -v
```

Pasos por separado, cuando solo hace falta uno:

```bash
# Solo el snapshot (no genera tipos; no necesita node).
api/.venv/bin/python api/scripts/exportar_openapi.py --solo-snapshot

# Solo los tipos desde un snapshot ya escrito (no importa la app).
api/.venv/bin/python api/scripts/exportar_openapi.py --solo-tipos

# Generar en otro sitio: es exactamente lo que hacen las pruebas.
api/.venv/bin/python api/scripts/exportar_openapi.py --solo-tipos \
  --entrada api/pruebas/contrato/snapshot_openapi.json \
  --salida-tipos /tmp/tipos.gen.ts
```

No se usa `npx` ni una descarga al vuelo: `npx` resolvería la última versión
publicada y la salida dejaría de ser reproducible. El ayudante ejecuta
`web/node_modules/openapi-typescript/bin/cli.js` y **comprueba** que la versión
instalada es la fijada en `web/package.json`; si no coincide, sale con código
`2` y el comando exacto para reinstalar. `web/node_modules/` está ignorado por
git (`web/.gitignore`), así que no se commitea ningún paquete.

## Cuándo hay que regenerar

- Cambia cualquier campo, tipo, enum, descripción, código de error o respuesta
  del contrato: el snapshot y los tipos van en el **mismo commit** que el
  cambio de código (`AGENT.md` §4.4: si un PR cambia un campo sin regenerar
  tipos, la revisión lo rechaza).
- Se agrega una ruta: el snapshot pasa a publicar la ruta nueva y la prueba
  `test_publica_exactamente_las_seis_rutas_del_corte` deja de valer; actualizar
  esa prueba es parte del mismo cambio de contrato.
- Si el snapshot y `AGENT.md` divergen, ganan el OpenAPI y el snapshot; la
  corrección de `AGENT.md` va en el mismo PR.

## Qué falla y por qué

- `test_el_documento_vivo_es_igual_al_snapshot` falla si el contrato cambió sin
  regenerar el snapshot, y dice el comando exacto para hacerlo.
- `test_los_tipos_commiteados_son_la_generacion_del_snapshot` falla si
  `tipos.gen.ts` no es exactamente la generación del snapshot (edición a mano,
  snapshot nuevo sin regenerar, versión del generador distinta).
- Las pruebas que generan se **omiten con motivo explícito** si no hay `node`
  en el `PATH` o falta `web/node_modules`; nunca fingen un verde. Las
  comprobaciones estructurales del archivo commiteado corren siempre.

Las pruebas no tocan red, ni base de datos, ni credenciales: el documento se
captura del mismo `crear_app()` que sirve el servicio, con `TestClient`, y la
generación se compara en un directorio temporal fuera del árbol de trabajo.
