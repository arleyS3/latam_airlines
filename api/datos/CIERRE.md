# Cierre del prototipo académico

Revisión del commit `d432644` (2026-12-02). Datos simulados; no representan una operación real de LATAM.

## Repositorios y evidencia

- [Original](https://github.com/arleyS3/latam_airlines): API y worker SVM con estados Railway success.
- [Fork de colaboración](https://github.com/Jenss-UNI/latam_airlines): mismo commit en main y dos estados Vercel success.

No se verificaron logs, dominios definitivos, sesiones autenticadas ni datos de Supabase. Los estados de despliegue no acreditan la aceptación funcional.

## Lista de aceptación pendiente

| Área | Comprobación | Evidencia esperada |
|---|---|---|
| Infraestructura | Salud, OpenAPI y CORS | Salud HTTP 200; origen HTTPS autorizado |
| Seguridad | Login y separación de roles | Rechazo de accesos ajenos según contrato; sin riesgo para roles no autorizados |
| Seguridad web | Build Vercel | VITE_DEMO_PASSWORD ausente; sin secretos privilegiados en el bundle |
| Simulación | Generador, detector y asignador | Eventos nuevos, alertas deduplicadas, asignaciones |
| SVM vivo | 019 y cron del worker | Pasada exitosa y margen publicado para candidato elegible |
| SVM y Centinela | Alerta posterior a publicación | Riesgo disponible al operador autorizado; sin retroactividad, margen no es probabilidad |
| A* | Detalle de alerta y cierre hipotético | Ruta y costo válidos; alternativa cuando exista |
| Copiloto | Estado, orientación, negativa y respaldo | Escaneo confirmado y cita cuando corresponda; sin afirmar pérdidas |
| Métricas | Publicación offline | GET /api/v1/modelo/metricas devuelve agregados; 404 si falta el lote |
| K-Means | Perfil histórico | GET /api/v1/vuelos/{vuelo_id}/perfil muestra grupo retrospectivo |
| Decisiones | Confirmar, rechazar o escalar alerta de prueba | Registro auditable e idempotente |
| Entrega | Suites finales y demo por rol | Salidas de pruebas, scorecard JSON, capturas sin datos sensibles |

## Pruebas reproducibles

Desde la raíz, con entornos y dependencias de [APLICACION.md](APLICACION.md):

```bash
bash api/datos/aplicar_esquema.sh --seco
bash api/datos/aplicar_datos.sh --seco
api/.venv/bin/python -m unittest discover -s api/pruebas/centinela -v
api/.venv/bin/python -m unittest discover -s api/pruebas/cierre -v
api/.venv/bin/python -m unittest discover -s api/pruebas/copiloto -v
api/ml/.venv/bin/python -m unittest discover -s api/pruebas/ml -v
api/.venv/bin/python api/evaluacion/evaluar.py --salida /tmp/scorecard-final.json
(cd web && npm ci && npm test && npm run build)
```

La capa HTTP de la compuerta requiere Docker local. Un fallo de entorno no equivale a aprobación. Ver [EVALUACION.md](EVALUACION.md).
Para publicar métricas, seguir la sección del artefacto portable de [api/ml/README.md](../ml/README.md); el instalador de datos aún no automatiza el cargador.

## Alcance recomendado

No se requiere añadir modelos, RAG generativo, vigilancia continua del modelo ni microservicios para el piloto. El clasificador externo es opcional y su clave no determina la cita final. No marcar verificaciones como aprobadas sin evidencia ni ejecutar migraciones en un entorno compartido sin coordinación.
