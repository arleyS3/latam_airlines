# LATAM Equipaje (SCL–LIM)

Piloto **académico** de simulación de equipaje SCL→LIM (jul–sep 2026, semilla de
10 000 equipajes). Los datos son simulados: **no son una exportación de LATAM**,
no hay operación real ni datos personales, y no se atribuyen tasas ni métricas a
la aerolínea. El repositorio implementa el backend y su evaluación; el frontend
(`web/`) no se verifica en este documento y las referencias al despliegue son
observaciones fechadas.

Servicio FastAPI en `/api/v1` con sobre único: salud en `/api/v1/salud`, contrato
en `/api/v1/openapi.json` y Swagger en `/api/v1/docs`
([OPENAPI.md](api/datos/OPENAPI.md)). Referencia pública del piloto:
<https://api-production-045e7e10.up.railway.app/api/v1/docs> (observada el
2026-11-27, no reverificada aquí; si no responde, usa el runbook local).

## Cómo funciona

```mermaid
flowchart LR
  WEB["Web · React"]

  subgraph SUPABASE["Supabase"]
    AUTH["Auth<br/>emite JWT"]
    PG[("PostgreSQL<br/>RLS por rol")]
    VERDAD["interno.verdad_simulacion"]

    subgraph CRON_PG["pg_cron · cada 5 min"]
      SIM["Avanza simulación"]
      DET["Detecta alertas"]
      ASIG["Asigna operadores"]
    end
  end

  subgraph FASTAPI["FastAPI · /api/v1"]
    JWT["Verifica JWT<br/>JWKS en caché y rol"]
    ORQ["Copiloto de Pasajeros<br/>validar · canal · intención<br/>TF-IDF · segmentos"]
    CEN["Centinela de Rampa<br/>A* y riesgo de lectura<br/>decide una persona"]
  end

  subgraph RAILWAY["Railway · cada 5 min"]
    SVM["SVM en vivo · Python<br/>margen y evidencia"]
  end

  IA["IA externa · DeepSeek<br/>opcional"]
  EVAL["Evaluación offline"]

  WEB -->|Inicia sesión| AUTH
  AUTH -->|Emite JWT| WEB
  WEB -->|Envía Bearer| JWT
  JWT -->|Autoriza rol| ORQ
  JWT -->|Autoriza operador| CEN
  ORQ -.->|Clasifica intención| IA
  IA -.->|Devuelve clave| ORQ
  ORQ -->|Lee escaneos y documentos| PG
  CEN -->|Lee alertas y grafo| PG
  SIM --> PG
  DET --> PG
  ASIG --> PG
  SVM -->|Lee corte y escribe margen| PG
  VERDAD -.->|Solo evaluación| EVAL
```

*La IA externa es opcional: solo clasifica la intención y no toca la base; si
está apagada o falla, el Copiloto recupera con TF-IDF local.*

El **margen del SVM no es una probabilidad**. El detalle de alerta solo se lo
muestra al rol `operador`, y solo si la evidencia de publicación existía antes de
la alerta (`observado_en <= fecha_alerta_utc`); las alertas históricas anteriores
a cualquier publicación siguen sin puntaje. La verdad del simulador no es
predictora, ningún rol de aplicación puede leerla y no decide en línea: sirve para
evaluar el modelo. El diagrama sigue la regla de oro de
[ORQUESTACION.md](api/datos/ORQUESTACION.md) §6: el API sirve, el cron genera, la
persona decide.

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
- **019 · puntaje vivo.** Se aplica aparte: el plan de `aplicar_esquema.sh`
  cierra en 018 y la migración ya está aplicada en la base del piloto
  ([DESPLIEGUE.md](api/datos/DESPLIEGUE.md) §2.1). El publicador es un cron
  one-shot de Railway configurado cada 5 minutos
  ([railway.toml](api/ml/railway.toml), [DESPLIEGUE.md](api/datos/DESPLIEGUE.md)
  §3.1). En la demo del 2026-11-28 el API y el trabajo reportaron `SUCCESS` y se
  observaron 800 puntajes vivos acumulados hasta la última publicación, a las
  19:10 UTC: es una verificación de ese día, no una promesa de disponibilidad ni
  de agenda.
- **Alcance servido.** Once rutas bajo `/api/v1`: el pasajero recibe estado y
  procedimiento; el operador recibe alertas, decisión y, cuando corresponde, el
  margen. El generador alimenta la operación viva; los lotes históricos y el
  perfilado K-Means siguen siendo offline, mientras el SVM se ajusta desde el CSV
  histórico fijo y puntúa en vivo equipajes generados con entradas observadas de
  PostgreSQL al corte ([RIESGO.md](api/datos/RIESGO.md),
  [api/ml/README.md](api/ml/README.md)).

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
