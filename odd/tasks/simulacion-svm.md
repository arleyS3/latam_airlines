# Simulación SVM — migración de verdad, puntaje automático y README corto

Objetivo: cerrar la brecha entre la simulación de equipajes y el modelo SVM (migración 018, inferencia al corte operativo, panel de operadores) y dejar el README en versión corta. Rama `feat/simulacion-svm`, base `0f4c1d6`. Política ask-on-risk: se pide confirmación antes de cualquier riesgo; publicar no está solicitado. Verificación focalizada con `python -m unittest` (pruebas de verdad migrada y de SVM offline); el cambio superará con alta probabilidad las 400 líneas modificadas. Revisión por rebanadas según tarea y frontera de entrega.

## Specs

### S1 — Completar la migración 018

> 1. Completar la migración 018

> Prioridad altaExiste 018_verdad_simulacion.sql, pero confirmé que no está incluida en aplicar_esquema.sh. Según el README, tampoco está aplicada en producción.

> Esto impide registrar correctamente las etiquetas de verdad de los equipajes generados, necesarias para futuras evaluaciones del modelo.

Contexto original, no un hecho de producción desactualizado: la verificación de solo lectura contra Supabase confirmó que el comportamiento de 018 ya está activo, por lo que no se autoriza ni se requiere ninguna mutación en producción. El objetivo es alinear el repositorio (script de aplicación de esquema y documentación) con ese estado ya vigente.

### S2 — Conectar la simulación con Machine Learning

> 2. Conectar la simulación con Machine Learning

> Prioridad alta para demostrar IA predictivaActualmente, SVM trabaja con datos históricos. Los nuevos equipajes generados por la simulación no reciben automáticamente una estimación de riesgo.

Restricciones de dominio vigentes: sin información futura después del corte operativo; `interno.verdad_simulacion` no es predictor; la estimación se muestra al operador, nunca al pasajero; estado actual confirmado: 0 equipajes generados con puntaje y el panel público solo acepta puntajes de prueba offline. La propuesta previa aceptada en S3 fija el alcance:

> La integración tiene que cubrir ambos pasos: calcular el puntaje al corte operativo y verificar que el panel de operadores pueda mostrarlo sin usar datos posteriores a la alerta.

### S3 — README corto con diagramas

> Bien hazlo y actualiza el README a una versión más corta mucho texto solo lo esencia y si es mejor usa diagramas

## Tasks

- [x] T1 (S1, writer, completada y verificada en local): el usuario aprobó con `si hazlo` el hunk exacto `incluir-018`, y 018 quedó integrada en `aplicar_esquema.sh` y verificada con el dry-run exacto más una migración sobre base desechable; commit `05ab57c` desde `017af20` con 675 líneas de autoría modificadas, y la rebanada y forma de revisión se deciden solo al publicar. RED previo retenido: `bash aplicar_esquema.sh --seco` sale con código 0, stderr vacío y 17 pasos, y la prueba de `api/pruebas/esquema/test_aplicar_esquema.py` falla únicamente porque falta 018; GREEN observado en 18 pasos con 018 al final y 019 fuera. La aprobación cubre solo ese hunk: no autoriza producción, despliegue ni instalar la 019 de forma independiente.
- [x] T2 (S2, writer, completada y verificada): inferencia calculada al corte de la simulación desde la entrada observada con el modelo entrenado existente y reutilizable, preservando el corte operativo y el flujo offline sin usar datos de verdad; independiente de T1, commit propio `b9e8b94` desde `0f4c1d6` con 1104 líneas modificadas (por encima de las 400 de la guía), entrega con ask-on-risk diferida y sin publicar.
- [x] T3 (S2, writer, completada y verificada en local, no desplegada): inferencia automática conectada al generar equipajes, puntaje persistido y expuesto en el panel de operadores con prueba de integración; commit `a691d72` desde `b9e8b94` con 4531 líneas modificadas, por encima del presupuesto de guía, así que las rebanadas de entrega se evalúan solo al publicar y no ahora.
- [x] T4 (S3, writer, completada): README en español, corto, con un solo diagrama Mermaid, enlaces a los runbooks existentes y sin flujo obsoleto; commit `017af20` desde `a691d72` con 684 líneas modificadas.

Los cuatro commits de unidad de trabajo existen (`b9e8b94`, `a691d72`, `017af20`, `05ab57c`); ninguno se ha empujado ni desplegado.

## Log

- L1 (última solicitud del usuario, textual): `Bien hazlo y actualiza el README a una versión más corta mucho texto solo lo esencia y si es mejor usa diagramas`
- L2 (evidencia base previa): 14 pruebas de verdad migrada y 23 pruebas de SVM offline en verde; Supabase en solo lectura: 1806 equipajes etiquetados y 0 con puntaje; el dry-run enumera 17 migraciones hasta 017. Sin requisitos nuevos del usuario.
- L3 (evidencia de planificación, sin requisitos nuevos): el puntaje se predice a la salida programada menos 20 minutos sobre características observadas; las alertas ALTA pueden ser anteriores al corte del modelo, así que no se retrofecha ni se sirve puntaje a alertas previas a la publicación real en base de datos, mientras que las alertas MEDIA elegibles sí pueden mostrarlo.
- L4 (evidencia observada de T2, commit `b9e8b94`): 21 pruebas focalizadas aprobadas de forma independiente, incluida la paridad sobre 10.000 filas históricas; la suite ML completa del writer terminó con 118 pruebas OK y 8 omitidas; el diferencial offline devolvió stdout y stderr iguales. La evaluación nativa ASSESS reporta riesgo alto por `shell_process` en el rango comprometido, pero `gentle-ai review mode status` (autoritativo) muestra el modo desactivado a nivel global y sin ejecución START. Sin requisitos nuevos del usuario.
- L5 (evidencia observada de T3, verificaciones independientes aún en curso): el worker reporta 78 pruebas de base de datos y 12 de integración ML, más una construcción Docker real y un dry run con red deshabilitada; el verificador independiente y el spot check no han terminado, por lo que T3 no se marca completada ni se declara entrega. Sin requisitos nuevos del usuario.
- L6 (evidencia observada de T4, commit pendiente): el README pasó de 632 a 96 líneas con un solo diagrama Mermaid y destinos de enlace locales válidos; dos planes en seco pasan y el spot check independiente del gate puro devuelve exit 0 con 21/21 invariantes. El worker reporta 225 y 30 pruebas de copiloto OK, y 130 de ML OK con 8 omitidas; además, las 12 pruebas de T3 del padre pasaron y la verificación independiente de T3 sigue en ejecución. Sin requisitos nuevos del usuario.
- L7 (evidencia observada de T3 y T4, commits `a691d72` y `017af20`): el verificador confirmó S2 en base aislada con 78 pruebas DB y 12 de integración, más un diferencial exacto 13/13 sobre 007 y sondas de rol, tiempo y concurrencia, y recomendó RLS, backoff y documentación; el writer corrigió observando dos RED y el GREEN posterior, con 80 pruebas DB y 12 de integración tras la corrección y 2/2 focalizadas vistas por el padre; 11 comprobaciones HTTP pasan con una deprecación de Starlette preexistente; la construcción Docker real y el dry run sin red pasan. Brechas conocidas y específicas: 019 es autónoma y el worker programado es solo local y de configuración, sin despliegue a producción; 018 está activa en el Supabase consultado pero ausente del instalador y la regresión sigue en RED, pendiente de decisión humana. El interruptor de RDD se confirma apagado a nivel global, sin ejecución START. Sin requisitos nuevos del usuario.
- L8 (mensaje humano nuevo, textual): `si hazlo`. Aprueba el hunk exacto `incluir-018` del instalador y desbloquea T1; no aprueba producción, despliegue ni instalar 019 de forma independiente. Sin otros requisitos nuevos.
- L9 (evidencia observada de T1, commit `05ab57c`): RED previo en 17 pasos; GREEN en 18 con 018 al final y 019 fuera, confirmado 5/5 de forma independiente con el instalador real en base aislada; el writer reporta 37 pruebas de esquema y 38 del generador OK. La verificación distinguió de forma independiente la tabla existente con valor falso hasta que se instaló la función real del writer y entonces verdadero; el backfill de 018 preserva las etiquetas previas; el CLI de RDD está apagado. Único paso operativo real fuera de esta solicitud local: aplicar 019 y programar el job por separado; sin cambios en producción. Aviso del verificador independiente: el tracker antiguo `odd/tasks/huecos-pendientes.md` quedó deliberadamente fuera de alcance y esta especificación actual reemplaza la nota de línea base anterior. Sin requisitos nuevos del usuario.
