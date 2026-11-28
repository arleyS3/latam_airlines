#!/usr/bin/env python3
"""Trabajo periódico del puntaje vivo de la simulación (S2 · T3).

Norma: ``AGENT.md`` §6.1 (margen SVM, umbral por F2 en validación, corte en
``salida programada − 20 min``, ``supera_umbral`` informa y no decide) y §8 (la
escritura confiable corre fuera del proceso web, con ``service_role``; el API y
el pasajero no reciben puntajes).

Qué hace, en orden, en **una sola corrida acotada**:

1. **Repara evidencias pendientes.** Pregunta por las filas vivas a las que les
   falta la evidencia observada de su inserción (una confirmación interrumpida)
   y las confirma. Es idempotente: la base no duplica ni reescribe.
2. **Lee candidatos acotados.** ``public.candidatos_puntaje_simulacion``
   devuelve hasta ``--limite`` maletas del generador con corte alcanzado, sin
   puntaje y con al menos un escaneo confirmado en o antes del corte. Incluye
   solo el manifiesto y los escaneos observados: nunca lecturas posteriores al
   corte, nunca la verdad interna y nunca el reloj real como sustituto del reloj
   observado de la simulación.
3. **Calcula el margen real.** ``api/ml/inferir_simulacion.py`` ajusta su
   contexto una sola vez por proceso y devuelve el margen, el umbral y la
   identidad del modelo. Esta CLI no reimplementa la proyección ni imputa
   características. Una maleta que la inferencia declara ``NO_ELEGIBLE`` se
   omite (es terminal y la base ya no la vuelve a ofrecer). Un error **de datos
   de fila** se cuenta, se **cuarentena** en la base con un motivo de catálogo
   cerrado y una revisión futura (así no vuelve a llenar el límite en cada
   corrida) y la corrida continúa con las demás; termina con código ``2``. Una
   caída de base o un fallo de seguridad **no** se cuarentena: aborta la corrida
   con código ``3``.
4. **Publica en dos transacciones.** Primero el puntaje con
   ``public.publicar_puntaje_simulacion`` (la base deriva el corte, fuerza
   ``SIMULACION_VIVO``/``vivo`` y no acepta instantes ni procedencia del
   llamador); después, en otra transacción de nivel superior, la evidencia con
   ``public.confirmar_publicacion_simulacion`` (la base fija ``observado_en``
   con ``clock_timestamp()``). Repetir la corrida no duplica nada.

Frontera con el resto del sistema:

- **No es un servidor.** Es un proceso de una sola pasada; en Railway corre como
  *cron job* (ver ``api/ml/railway.toml`` y ``api/datos/DESPLIEGUE.md``) y en
  local se ejecuta a mano. El despliegue no lo arranca el API.
- **DSN propio.** Se lee **solo** de ``PUNTAJE_SIMULACION_DSN``: no hay bandera
  que lo acepte, nunca se imprime y **no** se usa ``DATABASE_URL`` como respaldo
  (la conexión del API es de otro rol y la base la rechaza con la guarda de
  ``sesion_confiable()``). El mensaje de error se sanea con ``publicar.ocultar``.
- **Sin credenciales ni red.** No lee secretos, no descarga modelos y no
  escribe archivos. El contexto del modelo vive en memoria del proceso.
- **Sin verdad interna.** No abre ``interno.verdad_simulacion`` ni la etiqueta
  ``incidencia_final``: la fila solo viaja con hechos observados.
- **Sin retroactividad.** El panel sigue exigiendo
  ``observado_en <= fecha_alerta_utc`` en la base; este trabajo no puede
  publicar antes de que el corte sea observable ni inventar un instante.

Uso local (entorno con ``scikit-learn``, ``pandas`` y ``psycopg``)::

    # 1) plan sin conexión ni escrituras
    api/ml/.venv/bin/python api/ml/publicar_simulacion.py --seco

    # 2) una pasada acotada contra un Postgres local desechable
    export PUNTAJE_SIMULACION_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
    api/ml/.venv/bin/python api/ml/publicar_simulacion.py --limite 100

Códigos de salida: ``0`` corrida completa; ``2`` uso inválido o una fila con
datos defectuosos (la corrida continúa con las demás); ``3`` entorno o base.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, replace
from pathlib import Path

_DIRECTORIO = Path(__file__).resolve().parent
if str(_DIRECTORIO) not in sys.path:
    sys.path.insert(0, str(_DIRECTORIO))

import inferir_simulacion as inferencia  # noqa: E402  (proyección y modelo)
import publicar  # noqa: E402  (conexión, saneado y errores del lote offline)

#: Única variable de entorno del destino. No se lee ``DATABASE_URL``.
VARIABLE_DSN = "PUNTAJE_SIMULACION_DSN"
#: Cotas del barrido: el trabajo no puede pedir una lista sin límite.
LIMITE_POR_OMISION = 100
LIMITE_MINIMO = 1
LIMITE_MAXIMO = 500

SQL_PENDIENTES = (
    "select equipaje_id, vuelo_id from "
    "public.publicaciones_puntaje_simulacion_pendientes(%s)"
)
SQL_CONFIRMAR = (
    "select public.confirmar_publicacion_simulacion(%s, %s)"
)
SQL_CANDIDATOS = (
    "select equipaje_id, vuelo_id, corte_utc, reloj_utc, equipaje, vuelo, "
    "escaneos from public.candidatos_puntaje_simulacion(%s)"
)
SQL_CUARENTENAR = (
    "select public.cuarentenar_puntaje_simulacion(%s, %s, %s)"
)
SQL_PUBLICAR = (
    "select public.publicar_puntaje_simulacion(%s, %s, %s, %s, %s)"
)

#: Único motivo de cuarentena admitido hoy por `019`. No se guarda el texto del
#: error: podría arrastrar valores de la fila.
MOTIVO_PROYECCION_INVALIDA = "PROYECCION_INVALIDA"

MENSAJE_SIN_DSN = (
    f"falta {VARIABLE_DSN}: el destino del publicador vivo se lee solo de esa "
    "variable de entorno (no hay bandera y no se usa la conexión del API)"
)


class ErrorEntorno(RuntimeError):
    """Falta el DSN, ``psycopg`` o la conexión: no se escribe nada."""


class ErrorDatos(RuntimeError):
    """Una fila no cumple el contrato de la proyección; se cuenta y se sigue."""


@dataclass(frozen=True)
class Resumen:
    """Agregados de la corrida: nunca puntajes, identificadores ni filas."""

    modo: str
    limite: int
    modelo: str
    version_modelo: str
    umbral: float
    candidatos: int = 0
    puntajes_publicados: int = 0
    puntajes_existentes: int = 0
    ajenos: int = 0
    no_elegibles: int = 0
    evidencias_registradas: int = 0
    evidencias_existentes: int = 0
    evidencias_pendientes: int = 0
    cuarentenados: int = 0
    errores: int = 0

    def como_dict(self) -> dict[str, object]:
        return {
            "modo": self.modo,
            "limite": self.limite,
            "modelo": self.modelo,
            "version_modelo": self.version_modelo,
            "umbral": round(self.umbral, 6),
            "candidatos": self.candidatos,
            "puntajes_publicados": self.puntajes_publicados,
            "puntajes_existentes": self.puntajes_existentes,
            "ajenos": self.ajenos,
            "no_elegibles": self.no_elegibles,
            "evidencias_registradas": self.evidencias_registradas,
            "evidencias_existentes": self.evidencias_existentes,
            "evidencias_pendientes": self.evidencias_pendientes,
            "cuarentenados": self.cuarentenados,
            "errores": self.errores,
        }


def dsn_desde_entorno() -> str:
    """Lee solo :data:`VARIABLE_DSN`; vacío es ausencia, no respaldo."""
    dsn = os.environ.get(VARIABLE_DSN, "").strip()
    if not dsn:
        raise ErrorEntorno(MENSAJE_SIN_DSN)
    return dsn


def _psycopg():
    try:
        import psycopg  # noqa: F401  (solo se comprueba/usa para errores)
    except ImportError:
        raise ErrorEntorno(
            "falta psycopg 3: use el intérprete que tenga el entorno del lote"
        ) from None
    return psycopg


def conectar(dsn: str):
    try:
        return publicar.conectar(dsn)
    except publicar.ErrorPublicacion as error:
        raise ErrorEntorno(publicar.ocultar(str(error), dsn)) from None


def _confirmar(conexion, equipaje_id: str, vuelo_id: str) -> str:
    with conexion.transaction():
        with conexion.cursor() as cursor:
            cursor.execute(SQL_CONFIRMAR, (equipaje_id, vuelo_id))
            estado = cursor.fetchone()[0]["estado"]
    return estado


def _publicar(conexion, resultado, equipaje_id: str, vuelo_id: str) -> str:
    with conexion.transaction():
        with conexion.cursor() as cursor:
            cursor.execute(
                SQL_PUBLICAR,
                (
                    equipaje_id,
                    vuelo_id,
                    resultado.puntaje,
                    resultado.umbral,
                    resultado.version_modelo,
                ),
            )
            return cursor.fetchone()[0]["estado"]


def _cuarentenar(conexion, equipaje_id: str, vuelo_id: str) -> str:
    """Registra el defecto de fila con revisión futura; nunca un puntaje."""
    with conexion.transaction():
        with conexion.cursor() as cursor:
            cursor.execute(
                SQL_CUARENTENAR,
                (equipaje_id, vuelo_id, MOTIVO_PROYECCION_INVALIDA),
            )
            return cursor.fetchone()[0]["estado"]


def _reparar_evidencias(conexion, limite: int) -> tuple[int, int]:
    """Confirma las filas vivas sin evidencia; devuelve (reparadas, ya había)."""
    with conexion.transaction():
        with conexion.cursor() as cursor:
            cursor.execute(SQL_PENDIENTES, (limite,))
            pendientes = cursor.fetchall()
    reparadas = existentes = 0
    for equipaje_id, vuelo_id in pendientes:
        estado = _confirmar(conexion, equipaje_id, vuelo_id)
        if estado == "EVIDENCIADA":
            reparadas += 1
        else:
            existentes += 1
    return reparadas, existentes


def ejecutar(conexion, limite: int, contexto) -> Resumen:
    """Una pasada acotada; devuelve los agregados de lo que quedó publicado."""
    resumen = Resumen(
        modo="publicacion_simulacion",
        limite=limite,
        modelo=contexto.modelo,
        version_modelo=contexto.version_modelo,
        umbral=float(contexto.umbral),
    )

    reparadas, ya_estaban = _reparar_evidencias(conexion, limite)
    resumen = _reemplazar(
        resumen,
        evidencias_pendientes=reparadas,
        evidencias_existentes=ya_estaban,
    )

    with conexion.transaction():
        with conexion.cursor() as cursor:
            cursor.execute(SQL_CANDIDATOS, (limite,))
            candidatos = cursor.fetchall()

    for (
        equipaje_id,
        vuelo_id,
        corte_utc,
        reloj_utc,
        equipaje,
        vuelo,
        escaneos,
    ) in candidatos:
        resumen = _reemplazar(resumen, candidatos=resumen.candidatos + 1)
        try:
            resultado = inferencia.puntuar_equipaje(
                equipaje,
                vuelo,
                escaneos,
                ahora_utc=reloj_utc,
                contexto=contexto,
            )
        except (inferencia.ErrorProyeccion, TypeError, ValueError) as error:
            # Una fila defectuosa no detiene a las demás; la corrida termina en
            # código 2 para que el defecto se vea.
            resumen = _reemplazar(resumen, errores=resumen.errores + 1)
            print(
                f"error{publicar.SEPARADOR}proyección de {equipaje_id}: "
                f"{publicar.ocultar(str(error))}",
                file=sys.stderr,
            )
            # Cuarentena operativa: la fila no se reofrece hasta la revisión y
            # no se marca como puntuada. Un fallo de esta escritura (base) se
            # propaga y la corrida termina en código 3, no se absorbe.
            if _cuarentenar(conexion, equipaje_id, vuelo_id) == "CUARENTENADO":
                resumen = _reemplazar(
                    resumen, cuarentenados=resumen.cuarentenados + 1
                )
            continue

        if resultado.estado == inferencia.ESTADO_NO_ELEGIBLE:
            resumen = _reemplazar(
                resumen, no_elegibles=resumen.no_elegibles + 1
            )
            continue
        if resultado.estado != inferencia.ESTADO_PUNTAJE:
            # La base solo ofrece cortes alcanzados; si llegara un RETENIDO es
            # un defecto de la lista, no un puntaje: se cuenta y se sigue.
            resumen = _reemplazar(resumen, errores=resumen.errores + 1)
            continue

        estado = _publicar(conexion, resultado, equipaje_id, vuelo_id)
        if estado == "PUBLICADO":
            resumen = _reemplazar(
                resumen, puntajes_publicados=resumen.puntajes_publicados + 1
            )
        elif estado == "YA_PUBLICADO":
            resumen = _reemplazar(
                resumen, puntajes_existentes=resumen.puntajes_existentes + 1
            )
        elif estado == "AJENO":
            # El par ya tiene una fila offline: no se toca ni se le fabrica
            # evidencia desde esta ruta.
            resumen = _reemplazar(resumen, ajenos=resumen.ajenos + 1)
            continue
        elif estado == "NO_ELEGIBLE":
            resumen = _reemplazar(
                resumen, no_elegibles=resumen.no_elegibles + 1
            )
            continue

        evidencia = _confirmar(conexion, equipaje_id, vuelo_id)
        if evidencia == "EVIDENCIADA":
            resumen = _reemplazar(
                resumen,
                evidencias_registradas=resumen.evidencias_registradas + 1,
            )
        else:
            resumen = _reemplazar(
                resumen,
                evidencias_existentes=resumen.evidencias_existentes + 1,
            )

    return resumen


def _reemplazar(resumen: Resumen, **cambios) -> Resumen:
    return replace(resumen, **cambios)


def resumen_seco(limite: int, contexto) -> dict[str, object]:
    return {
        "modo": "seco",
        "limite": limite,
        "modelo": contexto.modelo,
        "version_modelo": contexto.version_modelo,
        "umbral": round(float(contexto.umbral), 6),
        "conexion": "no intentada",
        "escrituras": 0,
    }


class _ParserSaneado(argparse.ArgumentParser):
    """No repite en el error un posible DSN recibido por ``argv``."""

    def error(self, message: str):  # noqa: D401 - mensaje de argparse
        super().error(publicar.ocultar(message))


def _limite(texto: str) -> int:
    try:
        valor = int(texto)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"el límite debe ser un entero entre {LIMITE_MINIMO} y {LIMITE_MAXIMO}"
        ) from None
    if valor < LIMITE_MINIMO or valor > LIMITE_MAXIMO:
        raise argparse.ArgumentTypeError(
            f"el límite debe estar entre {LIMITE_MINIMO} y {LIMITE_MAXIMO}"
        )
    return valor


def construir_parser() -> argparse.ArgumentParser:
    parser = _ParserSaneado(
        prog="publicar_simulacion.py",
        description=(
            "Publica el margen SVM de las maletas que fabrica el generador "
            "cuando su corte (salida programada - 20 min) ya fue observado, y "
            "registra la evidencia de publicación en otra transacción (S2 · T3). "
            "No es un servidor: es una pasada acotada para el cron."
        ),
        epilog=(
            f"El DSN se toma solo de {VARIABLE_DSN}: no hay bandera que lo "
            "acepte, nunca se imprime y no se usa DATABASE_URL como respaldo. "
            "--seco calcula el contexto del modelo y no conecta ni escribe. "
            "Salida: resumen JSON por stdout, sin puntajes por fila. Códigos: "
            "0 corrida completa; 2 uso inválido o fila con datos defectuosos; "
            "3 entorno o base."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--limite",
        type=_limite,
        default=LIMITE_POR_OMISION,
        metavar="N",
        help=(
            f"máximo de candidatos y de evidencias a reparar por corrida "
            f"({LIMITE_MINIMO}..{LIMITE_MAXIMO}; por omisión {LIMITE_POR_OMISION})"
        ),
    )
    parser.add_argument(
        "--seco",
        action="store_true",
        help="plan sin conexión ni escrituras: prepara el modelo y no toca la base",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    try:
        if argumentos.seco:
            contexto = inferencia.contexto_actual()
            print(json.dumps(resumen_seco(argumentos.limite, contexto), ensure_ascii=False, indent=2))
            return 0

        # El DSN se exige antes de entrenar y de conectar; falta o vacío falla
        # cerrado y sin consumir el ajuste del modelo.
        dsn = dsn_desde_entorno()
        contexto = inferencia.contexto_actual()
        conexion = conectar(dsn)
        try:
            resumen = ejecutar(conexion, argumentos.limite, contexto)
        finally:
            conexion.close()
        print(json.dumps(resumen.como_dict(), ensure_ascii=False, indent=2))
        return 0 if resumen.errores == 0 else 2
    except ErrorEntorno as error:
        print(
            f"error{publicar.SEPARADOR}"
            f"{publicar.ocultar(str(error), os.environ.get(VARIABLE_DSN, ''))}",
            file=sys.stderr,
        )
        return 3
    except Exception as error:  # error del motor o de la conexión
        psycopg = _psycopg()
        if isinstance(error, psycopg.Error):
            print(
                f"error{publicar.SEPARADOR}"
                f"{publicar.ocultar(str(error), os.environ.get(VARIABLE_DSN, ''))}",
                file=sys.stderr,
            )
            return 3
        raise


if __name__ == "__main__":
    raise SystemExit(main())
