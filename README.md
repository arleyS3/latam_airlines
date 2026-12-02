# LATAM Equipaje (SCL–LIM)

Piloto **académico** de simulación de equipaje SCL→LIM (jul–sep 2026, semilla de
10 000 equipajes). Los datos son simulados: **no son una exportación de LATAM**,
no hay operación real ni datos personales, y no se atribuyen tasas ni métricas a
la aerolínea. El repositorio contiene el backend, el worker SVM, los notebooks, las pruebas y
el frontend React (`web/`), desplegado desde el [fork de colaboración](https://github.com/Jenss-UNI/latam_airlines).

Servicio FastAPI en `/api/v1` con sobre único: salud en `/api/v1/salud`, contrato
en `/api/v1/openapi.json` y Swagger en `/api/v1/docs`
([OPENAPI.md](api/datos/OPENAPI.md)). Referencia pública del piloto:
<https://api-production-045e7e10.up.railway.app/api/v1/docs> (observada el
2026-11-27, no reverificada aquí; si no responde, usa el runbook local).

## Cómo funciona

```mermaid
flowchart LR
  GEN["Generador<br/>pg_cron · 5 min"] -->|hechos observados| PG[("PostgreSQL")]
  PG -->|candidatos al corte<br/>sin verdad| SVM["SVM en vivo<br/>019 + api/ml"]
  SVM -->|margen + evidencia| PG
  PG --> API["FastAPI<br/>/api/v1"]
  WEB["web/ · React"] -->|JWT| API
  API -->|rol operador| OPE["Detalle de alerta<br/>margen orientativo"]
  API -->|rol pasajero| PAS["Estado y cita<br/>sin puntaje"]
  VERDAD["interno.verdad_simulacion"] -.->|solo evaluación offline| EVAL["Compuerta de evaluación"]
```

El **margen del SVM no es una probabilidad**. El detalle de alerta solo se lo
muestra al rol `operador`, y solo si la evidencia de publicación existía antes de
la alerta (`observado_en <= fecha_alerta_utc`); las alertas históricas anteriores
a cualquier publicación siguen sin puntaje. La verdad del simulador no es
predictora, ningún rol de aplicación puede leerla y no decide en línea: sirve para
evaluar el modelo.

## Arranque y verificación

Sin base ni credenciales, estos comandos solo leen el árbol:

```bash
bash api/datos/aplicar_esquema.sh --seco    # plan de migraciones; no conecta
bash api/datos/aplicar_datos.sh --seco      # datos y agenda de simulación; no conecta
api/.venv/bin/python api/evaluacion/evaluar.py --capa pura
```

La compuerta pura debe salir `0` con `21/21` invariantes y precisión,
exhaustividad y aclaración `1.000`. Para crear o cargar una base real, el runbook
es [APLICACION.md](api/datos/APLICACION.md): dos comandos, dos credenciales
—servicio y rol confiable— y `--seco` antes de escribir.

## Estado: repositorio frente al despliegue

- **018 · verdad del simulador.** Es el paso 18, el último, del plan de
  `aplicar_esquema.sh`: el generador escribe la etiqueta de cada maleta que
  fabrica y la migración rellena la de las ya fabricadas. Esa escritura ya está
  activa en la base consultada del piloto; el repositorio se alinea con ese
  estado y este cambio no escribe nada nuevo allí
  ([GENERADOR.md](api/datos/GENERADOR.md) §14).
- **019 · puntaje vivo.** Se aplica hoy de forma independiente
  ([DESPLIEGUE.md](api/datos/DESPLIEGUE.md) §2.1). El trabajo periódico tiene
  imagen y agenda propias ([railway.toml](api/ml/railway.toml),
  [DESPLIEGUE.md](api/datos/DESPLIEGUE.md) §3.1), y GitHub reporta un despliegue satisfactorio del worker para `d432644`.
  La aplicación efectiva de 019, la ejecución periódica y los puntajes en la
  base aún requieren aceptación operativa.
- **Alcance servido.** Once rutas bajo `/api/v1`: el pasajero recibe estado y
  procedimiento; el operador recibe alertas, decisión y, cuando corresponde, el
  margen. El generador alimenta la operación viva; la inferencia SVM se ejecuta mediante un trabajo programado; el entrenamiento
  y perfilado K-Means siguen siendo procesos offline ([RIESGO.md](api/datos/RIESGO.md),
  [GENERADOR.md](api/datos/GENERADOR.md)).

### Evidencia de despliegue (2026-12-02)

El commit [`d432644`](https://github.com/arleyS3/latam_airlines/commit/d432644d273c9bb26fd41ea41be1e0866aa652b1) estaba sincronizado entre el original y el fork. GitHub registró:

| Componente | Repositorio | Estado reportado |
|---|---|---|
| FastAPI | Original | Railway: success |
| Worker SVM | Original | Railway: success |
| Frontend React | Fork | Vercel: success (dos proyectos) |

Los estados no certifican la aceptación funcional, las migraciones, los cron
ni el dominio público definitivo. Ver [CIERRE.md](api/datos/CIERRE.md).

## Runbooks

| Tema | Documento |
|---|---|
| Orden de migraciones y carga | [APLICACION.md](api/datos/APLICACION.md) |
| Variables, imagen y despliegue | [DESPLIEGUE.md](api/datos/DESPLIEGUE.md) |
| Agenda `pg_cron` | [CRON.md](api/datos/CRON.md) |
| Generador y verdad | [GENERADOR.md](api/datos/GENERADOR.md) |
| Puntaje SVM, panel y lector | [RIESGO.md](api/datos/RIESGO.md) |
| Lotes de ML (SVM y KMeans) | [api/ml/README.md](api/ml/README.md) |
| Compuerta y evidencia | [EVALUACION.md](api/datos/EVALUACION.md) |
| Contrato OpenAPI | [OPENAPI.md](api/datos/OPENAPI.md) |
| Frontend y acceso | [web/README.md](web/README.md) |
| Cierre y aceptación | [CIERRE.md](api/datos/CIERRE.md) |

## Pruebas

No hay runner único; cada suite se descubre por directorio. Usa el intérprete
que corresponde: `api/.venv` para el servicio y `api/ml/.venv` para el lote.

```bash
api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto -v
api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto_http -v
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
```

Los comandos con Postgres desechable se omiten con motivo explícito si falta
Docker; el detalle y la evidencia están en
[EVALUACION.md](api/datos/EVALUACION.md).
