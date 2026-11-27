#!/usr/bin/env python3
"""Publicador offline del puntaje de riesgo SVM (T16 · S7-S8).

Norma: ``AGENT.md`` §6.1 (variante ``riesgo``: ``disponible: true`` solo con
puntaje persistido, procedencia held-out y evidencia de publicación
**observada**; las alertas históricas siguen en ``disponible: false``), §5.4
(forma de la variante), §7.1 (tabla ``puntaje_riesgo``, único por
``(equipaje_id, vuelo_id)``) y §8 (el lote offline escribe con el rol de
migraciones/``service_role``, nunca el proceso web).

Qué hace, en este orden:

1. **Calcula el lote con el protocolo ya validado** de ``api/ml/riesgo.py``:
   preprocesamiento y ajuste solo con ``entrenamiento``, umbral por F2 solo con
   ``validacion`` y márgenes por fila solo en la partición ``prueba``. Los
   márgenes por fila se quedan **dentro** de este publicador: el informe de
   ``riesgo.py`` no los expone y esta CLI tampoco los imprime.
2. **Inserta un puntaje por maleta de la partición de prueba** en
   ``public.puntaje_riesgo`` con ``corte_utc`` igual al ``fecha_corte_utc`` de su
   fila, ``modelo = SVM-RBF-C0.1``, una ``version_modelo`` derivada del entorno
   fijado, ``procedencia = LOTE_OFFLINE`` y ``particion = prueba``. No declara
   ``disponible_desde`` (lo fija la base, ``005``), nunca actualiza una fila y
   usa ``ON CONFLICT DO NOTHING``: repetir la corrida no duplica nada.
3. **Confirma** esa transacción. Solo después, en una **transacción distinta de
   nivel superior**, registra la evidencia de publicación en
   ``public.publicacion_puntaje_riesgo``. La regla es dura y la impone la base
   (``007``): registrar la evidencia en la misma transacción del puntaje falla
   con ``23514``, porque en ese instante el puntaje no estaba confirmado.
   Consecuencia deliberada: las alertas históricas del piloto son anteriores a
   cualquier publicación, así que siguen sin puntaje; esta herramienta no
   fabrica disponibilidad retroactiva.
4. **Registra la auditoría del lote** en ``public.metricas_modelo``
   (``012_metricas_modelo.sql``) cuando se pide con ``--metricas``: **después**
   del ``COMMIT`` de la evidencia, en otra transacción más. La fila guarda las
   métricas del informe que el cuaderno predictivo reporta en validación (F2 y
   precisión promedio), el tamaño de las tres particiones y los conteos
   **observados en el almacén** de puntajes y evidencias de esa versión. Es
   idempotente: ``ON CONFLICT (modelo, version_modelo, particion, umbral) DO
   NOTHING`` hace que repetir la publicación no duplique la auditoría. La
   bandera ``--sin-metricas`` es la escapatoria explícita: deja ese paso fuera
   (también es el comportamiento por omisión, así que una base sin ``012``
   sigue pudiendo publicar puntajes).
5. **Exporta el artefacto portable** cuando se pide con ``--exportar-destino``:
   un JSON con **solo** los agregados del lote (los mismos de la auditoría, con
   los conteos observados en el almacén) para que un cargador explícito los
   aplique al despliegue (``api/ml/cargar_metricas.py``). El artefacto no lleva
   puntajes por fila, ni el instante del servidor, ni la bandera del sistema.
   Como en ``api/ml/kmeans.py``, nunca sobrescribe un archivo existente sin
   ``--forzar`` y se niega a escribir dentro de ``datasets/``.
6. **Imprime un resumen** (puntajes insertados y ya existentes, evidencia
   registrada, cuántas alertas podrían leer un puntaje hoy, si la auditoría
   quedó registrada y dónde quedó el artefacto) sin volcar puntajes por fila.

El DSN del destino se toma **solo** de la variable :data:`VARIABLE_DSN`: no hay
bandera que lo acepte, nunca se imprime y los errores se sanean. Apunte a un
Postgres local desechable o a la misma base del API con un rol confiable, pero
**nunca** reutilice la conexión del API: cuando :data:`VARIABLE_DSN_API`
(``DATABASE_URL``) está declarada y el destino resuelve a la misma conexión
—host normalizado, puerto, base y usuario, el accidente de
``export PUNTAJE_RIESGO_DSN="$DATABASE_URL"``—, la CLI se niega con código ``3``
antes de conectar y no escribe nada (:func:`exigir_destino_separado`). La misma
base con **otro rol sí** se permite (``api/datos/APLICACION.md`` §3.3): la
separación de privilegios es por rol, y el lector del API lee
``public.metricas_modelo`` de esa misma base. Un destino que no se puede
identificar con esos cuatro campos se rechaza en vez de servir de permiso
—``service=`` o ``PGSERVICE``/``PGSERVICEFILE``, ``host`` y ``hostaddr``
distintos, un campo con varios valores, un host que parece numérico y no es una
IPv4 válida, o un campo que libpq completaría desde ``PG*``—, y sin
``DATABASE_URL`` declarada la guarda queda inerte.

Este árbol separa los entornos: ``api/ml/.venv`` tiene ``scikit-learn`` y
``pandas``; ``api/.venv`` tiene ``psycopg`` 3. Ejecutar la publicación real
requiere un intérprete con las dos cosas; ``--seco`` funciona con el entorno del
lote. Si falta ``psycopg`` o el entorno del lote, la CLI lo dice con un error
saneado en lugar de fallar por dentro.

Uso local::

    # 1) plan sin conexión (no escribe nada)
    api/ml/.venv/bin/python api/ml/publicar.py --seco

    # 2) publicación real contra un Postgres local desechable
    export PUNTAJE_RIESGO_DSN="host=127.0.0.1 port=5432 dbname=latam_local user=lote_offline"
    api/ml/.venv/bin/python api/ml/publicar.py

    # 3) la misma publicación, con la auditoría de métricas del lote (012)
    api/ml/.venv/bin/python api/ml/publicar.py --metricas

    # 4) la misma publicación, con el artefacto portable para el despliegue
    api/ml/.venv/bin/python api/ml/publicar.py --metricas --exportar-destino /tmp/metricas_modelo.json

Códigos de salida: ``0`` resumen emitido; ``2`` datos malformados (o uso
inválido, que argparse informa con el mismo código, incluido un destino de
exportación no permitido); ``3`` entorno o base: falta el DSN, falta
``psycopg``, falta el entorno del lote, no se pudo conectar, la publicación
falló o no se pudo escribir el artefacto.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

RAIZ_REPO = Path(__file__).resolve().parents[2]
RUTA_DATOS = RAIZ_REPO / "datasets" / "derivados" / "ml_features.csv"
#: ``datasets/`` es de solo lectura (§7.2): el artefacto portable vive fuera.
DIRECTORIO_DATOS = RAIZ_REPO / "datasets"

#: Catálogo cerrado de ``005_puntaje_riesgo.sql``.
MODELO = "SVM-RBF-C0.1"
PROCEDENCIA = "LOTE_OFFLINE"
PARTICION = "prueba"

#: Variable del DSN del destino. Nunca se acepta por ``argv``.
VARIABLE_DSN = "PUNTAJE_RIESGO_DSN"

#: Variable del DSN de la base del API (§3). Si el destino **reutiliza** esa
#: conexión, la publicación se niega: el lote se escribe con su propio rol.
VARIABLE_DSN_API = "DATABASE_URL"

#: Hosts que designan la misma máquina: se comparan como un único destino.
HOSTS_LOCALES = frozenset({"localhost", "127.0.0.1", "::1"})
#: Valor comparable de cualquiera de :data:`HOSTS_LOCALES`.
HOST_LOCAL = "loopback"
#: Puerto que libpq usa cuando la cadena no lo declara ni el entorno lo aporta.
PUERTO_POR_OMISION = "5432"

#: Variables del entorno que libpq consulta para un campo que la cadena omite.
#: ``PGSERVICE``/``PGSERVICEFILE`` pueden aportar **cualquiera** de los cuatro
#: (y también ``hostaddr``, que la cadena no muestra), así que su sola presencia
#: vuelve indeterminado el destino.
VARIABLES_ENTORNO = {
    "host": ("PGHOST",),
    "port": ("PGPORT",),
    "dbname": ("PGDATABASE",),
    "user": ("PGUSER",),
}
VARIABLES_SERVICIO = ("PGSERVICE", "PGSERVICEFILE")
#: Campos que forman la identidad de una conexión, en el orden del mensaje.
CAMPOS_CONEXION = ("host", "port", "dbname", "user")

#: Mensaje único y saneado del rechazo por reutilizar la conexión del API.
MENSAJE_MISMA_CONEXION = (
    f"el destino de {VARIABLE_DSN} es la conexión del API "
    f"({VARIABLE_DSN_API}: mismo host, puerto, base y usuario): la publicación "
    "exige una conexión propia y no se escribió nada"
)

#: Prefijo único y saneado del rechazo cuando no se puede comparar.
MENSAJE_DESTINO_INDETERMINADO = (
    f"no se puede comprobar que el destino de {VARIABLE_DSN} no sea la conexión "
    f"del API ({VARIABLE_DSN_API})"
)

#: Marca del artefacto portable que emite ``--exportar-destino``. El cargador
#: (``api/ml/cargar_metricas.py``) la exige: un artefacto de otra forma no se
#: adivina.
FORMATO_ARTEFACTO = "metricas_modelo/1"

SEPARADOR = " | "
URL_CONEXION = re.compile(r"\bpostgres(?:ql)?://\S+", re.IGNORECASE)
CLAVE_VALOR = re.compile(
    r"(?i)\b(password|passfile|user|host|hostaddr|dbname|port)\s*=\s*\S+"
)
CARACTERES_VERSION = re.compile(r"[^0-9A-Za-z._-]")
LARGO_VERSION = 32

SQL_PARES = {
    "puntaje": (
        "select equipaje_id, vuelo_id from public.puntaje_riesgo"
    ),
    "publicacion": (
        "select equipaje_id, vuelo_id from public.publicacion_puntaje_riesgo"
    ),
}

#: Transacción 1: el lote inserta el margen. ``disponible_desde`` y
#: ``txid_insercion`` los fija la base; aquí no se declaran. Sin ``UPDATE``.
SQL_INSERTAR_PUNTAJE = """
insert into public.puntaje_riesgo (
    equipaje_id, vuelo_id, puntaje, umbral, modelo, version_modelo,
    procedencia, particion, corte_utc
) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
on conflict (equipaje_id, vuelo_id) do nothing
"""

#: Transacción 2 (posterior al ``COMMIT`` anterior): la base valida la
#: observación y fija ``observado_en``. Una fila por par, sin ``UPDATE``.
SQL_INSERTAR_PUBLICACION = """
insert into public.publicacion_puntaje_riesgo (equipaje_id, vuelo_id)
values (%s, %s)
on conflict (equipaje_id, vuelo_id) do nothing
"""

#: Resumen honesto: replica las guardas de datos del lector acotado
#: ``public.riesgo_publicado_alerta(text)`` de ``007`` (par exacto, procedencia
#: held-out, prueba de transacción, corte y observación no posteriores a la
#: alerta, alerta visible al corte). Rol y aeropuerto son por petición, así que
#: la cuenta es «alertas que un operador de su propio aeropuerto podría leer».
SQL_ALERTAS_LEGIBLES = """
select count(*)
  from public.alerta a
  join public.puntaje_riesgo p
    on p.equipaje_id = a.equipaje_id
   and p.vuelo_id = a.vuelo_id
  join public.publicacion_puntaje_riesgo pb
    on pb.equipaje_id = p.equipaje_id
   and pb.vuelo_id = p.vuelo_id
   and pb.txid_insercion_puntaje = p.txid_insercion
 where p.modelo = %s
   and p.particion = %s
   and p.procedencia = %s
   and p.txid_insercion is not null
   and p.corte_utc <= a.fecha_alerta_utc
   and pb.observado_en <= a.fecha_alerta_utc
   and a.fecha_alerta_utc <= now()
"""

#: Conteos que la auditoría observa en el almacén para el lote publicado: los
#: puntajes de esa versión y las evidencias que los respaldan. No se declaran
#: desde el lote: se leen, porque son la evidencia de lo que quedó publicado.
SQL_CONTAR_PUNTAJES = """
select count(*)
  from public.puntaje_riesgo p
 where p.modelo = %s
   and p.version_modelo = %s
   and p.particion = %s
"""

SQL_CONTAR_EVIDENCIAS = """
select count(*)
  from public.puntaje_riesgo p
  join public.publicacion_puntaje_riesgo pb
    on pb.equipaje_id = p.equipaje_id
   and pb.vuelo_id = p.vuelo_id
   and pb.txid_insercion_puntaje = p.txid_insercion
 where p.modelo = %s
   and p.version_modelo = %s
   and p.particion = %s
   and p.txid_insercion is not null
"""

#: Transacción 3 (posterior al ``COMMIT`` de la evidencia): la auditoría del
#: lote en ``012_metricas_modelo.sql``. La base fija ``calculado_en``; la clave
#: única es la identidad del lote, así que repetir la corrida no duplica ni
#: reescribe la evidencia.
SQL_INSERTAR_METRICAS = """
insert into public.metricas_modelo (
    modelo, version_modelo, umbral, particion,
    filas_entrenamiento, filas_validacion, filas_prueba,
    f2_validacion, ap_validacion,
    puntajes_publicados, evidencias_registradas
) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
on conflict (modelo, version_modelo, particion, umbral) do nothing
"""


class ErrorPublicacion(RuntimeError):
    """Falla de entorno o de base; la CLI la reporta saneada."""


class ErrorDatos(ErrorPublicacion):
    """``ml_features.csv`` no cumple el contrato del lote: no se publica nada."""


class ErrorArtefacto(ErrorDatos):
    """El destino del artefacto portable no cumple las guardas del lote.

    Es un error de datos/uso (código ``2``) y se levanta **antes** de conectar,
    así que un destino no permitido no deja ninguna publicación a medias.
    """


# ---------------------------------------------------------------------------
# Contrato en memoria del lote (lo único que transporta un margen es este)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Puntaje:
    """Un margen por maleta y el corte de las predictivas que lo originaron."""

    equipaje_id: str
    vuelo_id: str
    corte_utc: datetime
    puntaje: float
    particion: str


@dataclass(frozen=True)
class Lote:
    """Puntajes de la partición de prueba y el informe del lote.

    ``filas_*``, ``f2_validacion`` y ``ap_validacion`` son opcionales para que
    un lote sintético de prueba pueda construir solo la parte que publica
    puntajes; la auditoría de ``--metricas`` los exige y falla cerrada si
    faltan (``calcular_lote`` siempre los aporta).
    """

    modelo: str
    version_modelo: str
    umbral: float
    puntajes: tuple[Puntaje, ...]
    filas_entrenamiento: int | None = None
    filas_validacion: int | None = None
    filas_prueba: int | None = None
    f2_validacion: float | None = None
    ap_validacion: float | None = None


@dataclass(frozen=True)
class Resumen:
    """Lo que la CLI publica por ``stdout``: agregados, nunca filas."""

    modo: str
    modelo: str
    version_modelo: str
    umbral: float
    particion: str
    puntajes_lote: int
    puntajes_insertados: int | None
    puntajes_existentes: int | None
    evidencias_registradas: int | None
    evidencias_existentes: int | None
    alertas_con_lectura: int | None
    escrituras: int
    #: Auditoría del lote registrada en ``metricas_modelo`` (solo con
    #: ``--metricas``); ``None`` cuando el paso se omitió.
    metricas: dict[str, object] | None = None
    metricas_registradas: bool | None = None
    #: Ruta del artefacto portable escrito (solo con ``--exportar-destino``);
    #: ``None`` cuando el paso se omitió. No es una escritura en base.
    artefacto: str | None = None

    def como_dict(self) -> dict[str, object]:
        return {
            "modo": self.modo,
            "modelo": self.modelo,
            "version_modelo": self.version_modelo,
            "umbral": self.umbral,
            "particion": self.particion,
            "puntajes_lote": self.puntajes_lote,
            "puntajes_insertados": self.puntajes_insertados,
            "puntajes_existentes": self.puntajes_existentes,
            "evidencias_registradas": self.evidencias_registradas,
            "evidencias_existentes": self.evidencias_existentes,
            "alertas_con_lectura": self.alertas_con_lectura,
            "escrituras": self.escrituras,
            "metricas": self.metricas,
            "metricas_registradas": self.metricas_registradas,
            "artefacto": self.artefacto,
        }


@dataclass(frozen=True)
class Metricas:
    """Auditoría del lote publicado (``public.metricas_modelo``, ``012``).

    Es el informe que el cuaderno predictivo reporta —particiones, umbral por
    F2, F2 y precisión promedio de validación— más los conteos que el publicador
    **observó** en el almacén. No transporta ningún puntaje por fila.
    """

    modelo: str
    version_modelo: str
    umbral: float
    particion: str
    filas_entrenamiento: int
    filas_validacion: int
    filas_prueba: int
    f2_validacion: float
    ap_validacion: float
    puntajes_publicados: int
    evidencias_registradas: int

    def como_dict(self) -> dict[str, object]:
        return {
            "modelo": self.modelo,
            "version_modelo": self.version_modelo,
            "umbral": round(self.umbral, 6),
            "particion": self.particion,
            "filas_entrenamiento": self.filas_entrenamiento,
            "filas_validacion": self.filas_validacion,
            "filas_prueba": self.filas_prueba,
            "f2_validacion": round(self.f2_validacion, 6),
            "ap_validacion": round(self.ap_validacion, 6),
            "puntajes_publicados": self.puntajes_publicados,
            "evidencias_registradas": self.evidencias_registradas,
        }

    def como_artefacto(self) -> dict[str, object]:
        """Artefacto portable: las columnas de la auditoría, sin redondear.

        Es la transferencia exacta hacia ``public.metricas_modelo`` del
        despliegue: ``calculado_en`` lo fija el servidor de destino y
        ``puntajes_legibles`` lo calcula su lector, así que ninguno de los dos
        viaja aquí. Tampoco viaja ningún dato por fila.
        """

        return {
            "formato": FORMATO_ARTEFACTO,
            "modelo": self.modelo,
            "version_modelo": self.version_modelo,
            "umbral": self.umbral,
            "particion": self.particion,
            "filas_entrenamiento": self.filas_entrenamiento,
            "filas_validacion": self.filas_validacion,
            "filas_prueba": self.filas_prueba,
            "f2_validacion": self.f2_validacion,
            "ap_validacion": self.ap_validacion,
            "puntajes_publicados": self.puntajes_publicados,
            "evidencias_registradas": self.evidencias_registradas,
        }


# ---------------------------------------------------------------------------
# Lote: protocolo validado de riesgo.py, márgenes solo en memoria
# ---------------------------------------------------------------------------
def version_modelo(c: float) -> str:
    """Versión derivada del **entorno fijado** y de la configuración del modelo.

    Incluye la versión de ``scikit-learn``, la de Python y ``C``; no incluye
    commit porque este publicador nunca ejecuta git (la revisión se apoya en el
    registro del repositorio, no en una llamada desde la herramienta). El
    resultado cumple el formato de ``005`` (``^[0-9A-Za-z][0-9A-Za-z._-]{0,31}$``)
    y una versión nueva no puede reutilizar el nombre de una anterior.
    """
    import platform

    import sklearn

    texto = CARACTERES_VERSION.sub(
        ".", f"sk{sklearn.__version__}-py{platform.python_version()}-c{c}"
    )[:LARGO_VERSION]
    if not texto[:1].isalnum():
        texto = "v" + texto
    return texto


def calcular_lote(ruta_datos: Path | str = RUTA_DATOS) -> Lote:
    """Entrena, fija el umbral en validación y devuelve los márgenes de prueba.

    Los márgenes por fila viajan en el :class:`Lote` que consume
    :func:`publicar`; no se imprimen ni se escriben fuera de este proceso.
    """
    try:
        import riesgo
    except ImportError:
        raise ErrorPublicacion(
            "faltan las dependencias del lote (pandas y scikit-learn): ejecute "
            "este paso con el entorno api/ml/.venv (ver api/ml/README.md)"
        ) from None

    try:
        datos = riesgo.cargar(ruta_datos)
    except riesgo.ErrorDatosRiesgo as error:
        raise ErrorDatos(str(error)) from None

    partes = riesgo.validar(datos)
    modelo = riesgo.entrenar(partes)
    evaluacion = riesgo.evaluar(modelo, partes)

    prueba = partes[PARTICION]
    cortes = [
        marca.to_pydatetime().astimezone(timezone.utc)
        for marca in prueba["fecha_corte_utc"]
    ]
    puntajes = tuple(
        Puntaje(
            equipaje_id=str(equipaje_id),
            vuelo_id=str(vuelo_id),
            corte_utc=corte,
            puntaje=float(margen),
            particion=str(particion),
        )
        for equipaje_id, vuelo_id, corte, margen, particion in zip(
            prueba["equipaje_id"].tolist(),
            prueba["vuelo_id"].tolist(),
            cortes,
            evaluacion.margenes_prueba.tolist(),
            prueba["particion"].tolist(),
        )
    )
    return Lote(
        modelo=MODELO,
        version_modelo=version_modelo(riesgo.C),
        umbral=float(evaluacion.umbral),
        puntajes=puntajes,
        filas_entrenamiento=len(partes["entrenamiento"]),
        filas_validacion=len(partes["validacion"]),
        filas_prueba=len(prueba),
        f2_validacion=float(evaluacion.f2),
        ap_validacion=float(evaluacion.ap),
    )


def resumen_seco(lote: Lote) -> Resumen:
    """Resumen del modo ``--seco``: el plan, sin conexión ni escrituras."""
    return Resumen(
        modo="seco",
        modelo=lote.modelo,
        version_modelo=lote.version_modelo,
        umbral=round(lote.umbral, 6),
        particion=PARTICION,
        puntajes_lote=len(_publicables(lote)),
        puntajes_insertados=None,
        puntajes_existentes=None,
        evidencias_registradas=None,
        evidencias_existentes=None,
        alertas_con_lectura=None,
        escrituras=0,
    )


# ---------------------------------------------------------------------------
# Base: DSN solo por entorno y errores saneados
# ---------------------------------------------------------------------------
def _psycopg():
    try:
        import psycopg
    except ImportError:
        raise ErrorPublicacion(
            "falta el controlador psycopg 3: la publicación necesita un "
            "intérprete con psycopg 3 y con el entorno del lote "
            "(ver api/ml/README.md)"
        ) from None
    return psycopg


def dsn_desde_entorno() -> str:
    dsn = os.environ.get(VARIABLE_DSN, "").strip()
    if not dsn:
        raise ErrorPublicacion(
            f"falta {VARIABLE_DSN}: exporte el DSN de un Postgres local "
            "desechable; nunca se acepta por argumentos, nunca se imprime y "
            "nunca debe reutilizar la conexión del API"
        )
    return dsn


def _minusculas_de_esquema(dsn: str) -> str:
    """Baja el esquema de una URL: libpq solo reconoce ``postgresql://`` en minúsculas."""

    texto = dsn.strip()
    if "://" not in texto:
        return texto
    esquema, resto = texto.split("://", 1)
    return f"{esquema.lower()}://{resto}"


def _host_normalizado(valor: str) -> str | None:
    """Host comparable, o ``None`` si parece numérico y no es una IPv4 estricta.

    Sin resolver nombres (la comparación es pura y no abre sockets), cierra lo
    que es mecánicamente decidible:

    - el punto final del dominio raíz (``localhost.`` es ``localhost``);
    - ``localhost``, ``127.0.0.1`` y ``::1`` (con o sin corchetes) son el mismo
      destino local;
    - un host de solo dígitos y puntos se interpreta como IPv4 de cuatro octetos
      en decimal **sin ceros a la izquierda** (en libc un cero a la izquierda es
      octal: ``127.000.000.001`` no se adivina) y, si cae en ``127.0.0.0/8``, es
      el destino local.

    Un host con sólo dígitos y puntos que no cumple eso devuelve ``None``: es
    indeterminado, no un permiso. Nombres reales (``db.local``) e IPv4 reales
    (``10.0.0.7``) se devuelven tal cual, así que siguen siendo destinos distintos.
    """

    host = valor.strip().lower()
    if host.endswith("."):
        host = host[:-1]
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host:
        return None
    if host in HOSTS_LOCALES:
        return HOST_LOCAL
    if all(caracter.isdigit() or caracter == "." for caracter in host):
        octetos = host.split(".")
        if len(octetos) != 4:
            return None
        for octeto in octetos:
            if not octeto.isdigit() or len(octeto) > 3:
                return None
            if len(octeto) > 1 and octeto.startswith("0"):
                return None
            if int(octeto) > 255:
                return None
        canonico = ".".join(str(int(octeto)) for octeto in octetos)
        return HOST_LOCAL if canonico.startswith("127.") else canonico
    return host


def _variable_presente(entorno: Mapping[str, str], nombres: tuple[str, ...]) -> str:
    """Primera variable del entorno con valor, o cadena vacía."""

    for nombre in nombres:
        if (entorno.get(nombre) or "").strip():
            return nombre
    return ""


def _identificar(
    dsn: str, entorno: Mapping[str, str], sujeto: str
) -> tuple[tuple[str, str, str, str] | None, str]:
    """Identidad comparable y, si no la hay, el motivo (vacío cuando la hay)."""

    try:
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:
        return None, f"{sujeto} no se puede interpretar sin psycopg 3"
    try:
        datos = conninfo_to_dict(_minusculas_de_esquema(dsn))
    except Exception:  # conninfo inválida: no hay destino identificable
        return None, f"{sujeto} no se puede interpretar"
    if datos.get("service"):
        return None, f"{sujeto} usa service= (alias de pg_service.conf)"
    servicio = _variable_presente(entorno, VARIABLES_SERVICIO)
    if servicio:
        return (
            None,
            f"{sujeto} depende de {servicio} en el entorno, que puede aportar "
            "host, hostaddr, port, dbname o user",
        )

    declarados = {
        campo: str(datos.get(campo) or "").strip() for campo in CAMPOS_CONEXION
    }
    addr = str(datos.get("hostaddr") or "").strip()
    for campo, valor in (*declarados.items(), ("hostaddr", addr)):
        if valor and "," in valor:
            return None, f"{sujeto} declara varios valores en {campo}"

    hosts: set[str] = set()
    for campo, valor in (("host", declarados["host"]), ("hostaddr", addr)):
        if not valor:
            continue
        normal = _host_normalizado(valor)
        if normal is None:
            return (
                None,
                f"{sujeto} declara en {campo} un valor numérico que no es una "
                "IPv4 válida",
            )
        hosts.add(normal)
    if len(hosts) > 1:
        return None, f"{sujeto} declara host y hostaddr que no son el mismo servidor"
    if not hosts:
        aportado = _variable_presente(entorno, VARIABLES_ENTORNO["host"])
        motivo = f"{sujeto} omite host"
        return None, (
            f"{motivo} y {aportado} podría aportarlo" if aportado else motivo
        )
    host = hosts.pop()

    # El puerto se compara en su forma canónica: ``06543`` y ``6543`` son el
    # mismo puerto para libpq. Un puerto que no es un número válido es
    # indeterminado (libpq fallaría al conectar, y no se adivina).
    puerto = declarados["port"]
    if puerto and (not puerto.isdigit() or not 0 < int(puerto) < 65536):
        return None, f"{sujeto} declara un port que no es un número válido"
    if puerto:
        puerto = str(int(puerto))

    for campo in ("port", "dbname", "user"):
        if campo == "port" and puerto:
            continue
        if campo != "port" and declarados[campo]:
            continue
        aportado = _variable_presente(entorno, VARIABLES_ENTORNO[campo])
        motivo = f"{sujeto} omite {campo}"
        if aportado:
            return None, f"{motivo} y {aportado} podría aportarlo"
        if campo == "port":
            puerto = PUERTO_POR_OMISION
            continue
        return None, motivo

    return (
        host,
        puerto,
        declarados["dbname"].lower(),
        declarados["user"],
    ), ""


def identidad_destino(
    dsn: str, entorno: Mapping[str, str] | None = None
) -> tuple[str, str, str, str] | None:
    """``(host, puerto, base, usuario)`` comparables, o ``None`` si es indeterminado.

    Normaliza lo que libpq también normaliza: el esquema de la URL (sin distinguir
    mayúsculas), el host (ver :func:`_host_normalizado`: punto final del dominio,
    ``localhost``/``127.0.0.1``/``::1`` y IPv4 de loopback) y el nombre de la base
    (sin distinguir mayúsculas). ``host`` y ``hostaddr`` se exigen coherentes:
    libpq conecta por ``hostaddr``, así que declarar uno y otro distintos es
    indeterminado. El puerto ausente vale :data:`PUERTO_POR_OMISION` **solo** si
    ``PGPORT`` no puede aportarlo.

    Devuelve ``None`` —destino **indeterminado**— cuando la cadena no se puede
    interpretar, cuando trae ``service=`` o el entorno declara
    ``PGSERVICE``/``PGSERVICEFILE``, cuando algún campo trae varios valores
    (``port=a,b``, ``host=a,b``), cuando un host con sólo dígitos y puntos no es
    una IPv4 estricta, o cuando falta un campo y libpq lo resolvería con
    ``PGHOST``/``PGPORT``/``PGDATABASE``/``PGUSER``. No resuelve nombres ni abre
    sockets: es una función pura. ``entorno`` se recibe como parámetro (por
    omisión ``os.environ``) para poder probarla sin tocar el proceso.
    """

    variables = os.environ if entorno is None else entorno
    return _identificar(dsn, variables, "el destino")[0]


def exigir_destino_separado(
    dsn: str, entorno: Mapping[str, str] | None = None
) -> None:
    """Rechaza reutilizar la conexión del API como destino del lote (§3, §8).

    Regla: el lote offline escribe con el **rol confiable** y no reutiliza la
    conexión del proceso web. La comparación es de la conexión, no del texto:
    host normalizado, puerto, base y usuario. La **misma base con otro rol sí se
    permite** —es el procedimiento de ``api/datos/APLICACION.md`` §3.3, porque la
    separación de privilegios es por rol y el lector del API lee
    ``public.metricas_modelo`` de esa misma base—.

    Se rechaza cuando los cuatro campos coinciden (:data:`MENSAJE_MISMA_CONEXION`):
    el accidente real es ``export PUNTAJE_RIESGO_DSN="$DATABASE_URL"`` o copiar
    la cadena del servicio. Se rechaza también cuando el destino —o la conexión
    del API— no se puede identificar con esos cuatro campos
    (:data:`MENSAJE_DESTINO_INDETERMINADO`, que nombra el motivo concreto):
    ``service=`` o ``PGSERVICE``/``PGSERVICEFILE`` en el entorno, ``host`` y
    ``hostaddr`` que no son el mismo servidor, un campo con varios valores
    (``port=a,b``), un host que parece numérico y no es una IPv4 estricta, o un
    campo omitido que libpq podría completar con ``PGHOST``/``PGPORT``/
    ``PGDATABASE``/``PGUSER``. Un destino ilegible no es un permiso.

    **Sin** :data:`VARIABLE_DSN_API` declarada la comprobación queda inerte: no hay
    conexión del API con la que comparar, así que **no puede afirmar nada**. Por
    eso el paso de despliegue exporta ``DATABASE_URL`` en la misma terminal
    (``api/datos/DESPLIEGUE.md`` §2).

    Se llama **antes** de conectar: un rechazo no abre ningún socket y no deja
    ninguna escritura. Ninguno de los dos mensajes nombra host, puerto, base,
    usuario ni contraseña.
    """

    variables = os.environ if entorno is None else entorno
    api = (variables.get(VARIABLE_DSN_API) or "").strip()
    if not api:
        return
    destino, motivo = _identificar(dsn, variables, "el destino")
    vivo, motivo_api = _identificar(api, variables, "la conexión del API")
    if destino is None or vivo is None:
        raise ErrorPublicacion(
            f"{MENSAJE_DESTINO_INDETERMINADO}: {motivo or motivo_api}; declare "
            "host, port, dbname y usuario explícitos, sin service= ni valores "
            "múltiples, y no se escribió nada"
        )
    if destino == vivo:
        raise ErrorPublicacion(MENSAJE_MISMA_CONEXION)


def ocultar(texto: str, dsn: str = "") -> str:
    """Quita del mensaje cualquier dato de la cadena de conexión."""
    limpio = texto
    try:
        from psycopg.conninfo import conninfo_to_dict
    except ImportError:  # sin psycopg solo se sanea por patrón
        datos: dict[str, str] = {}
    else:
        try:
            datos = conninfo_to_dict(dsn) if dsn else {}
        except Exception:  # conninfo inválida: se sanea igual por patrón
            datos = {}
    for clave in ("password", "host", "hostaddr", "user", "dbname", "port"):
        valor = datos.get(clave)
        if isinstance(valor, str) and len(valor) >= 3:
            limpio = limpio.replace(valor, f"[{clave} oculto]")
    limpio = URL_CONEXION.sub("[conexión oculta]", limpio)
    limpio = CLAVE_VALOR.sub(
        lambda coincidencia: f"{coincidencia.group(1)}=[oculto]", limpio
    )
    return " ".join(limpio.split())[:400]


def conectar(dsn: str):
    psycopg = _psycopg()
    try:
        return psycopg.connect(dsn, connect_timeout=10)
    except psycopg.Error as error:
        raise ErrorPublicacion(
            f"no se pudo conectar: {ocultar(str(error), dsn)}"
        ) from None


# ---------------------------------------------------------------------------
# Publicación: dos transacciones de nivel superior, en este orden
# ---------------------------------------------------------------------------
def _publicables(lote: Lote) -> tuple[Puntaje, ...]:
    """Solo la partición reservada; el resto se descarta sin escribir."""
    return tuple(puntaje for puntaje in lote.puntajes if puntaje.particion == PARTICION)


def _pares_presentes(conexion, cual: str, pares: tuple[tuple[str, str], ...]) -> set:
    if not pares:
        return set()
    with conexion.cursor() as cursor:
        cursor.execute(SQL_PARES[cual])
        presentes = {(fila[0], fila[1]) for fila in cursor.fetchall()}
    return presentes & set(pares)


def _insertar_puntajes(conexion, objetivos: tuple[Puntaje, ...], lote: Lote) -> int:
    if not objetivos:
        return 0
    filas = [
        (
            puntaje.equipaje_id,
            puntaje.vuelo_id,
            puntaje.puntaje,
            lote.umbral,
            lote.modelo,
            lote.version_modelo,
            PROCEDENCIA,
            PARTICION,
            puntaje.corte_utc,
        )
        for puntaje in objetivos
    ]
    with conexion.cursor() as cursor:
        cursor.executemany(SQL_INSERTAR_PUNTAJE, filas)
        return cursor.rowcount


def _insertar_evidencia(conexion, objetivos: tuple[Puntaje, ...]) -> int:
    if not objetivos:
        return 0
    pares = [(puntaje.equipaje_id, puntaje.vuelo_id) for puntaje in objetivos]
    with conexion.cursor() as cursor:
        cursor.executemany(SQL_INSERTAR_PUBLICACION, pares)
        return cursor.rowcount


def _contar_alertas_legibles(conexion, lote: Lote) -> int:
    with conexion.cursor() as cursor:
        cursor.execute(SQL_ALERTAS_LEGIBLES, (lote.modelo, PARTICION, PROCEDENCIA))
        return int(cursor.fetchone()[0])


def publicar(conexion, lote: Lote, dsn: str = "") -> Resumen:
    """Publica el lote en dos transacciones y devuelve el resumen agregado.

    El orden es el contrato: primero se **confirma** el puntaje, después se
    registra su evidencia de publicación en otra transacción de nivel superior.
    ``conexion`` debe llegar sin transacción abierta (``autocommit = False``);
    cada ``conexion.transaction()`` es una transacción independiente que termina
    en ``COMMIT``, nunca un ``SAVEPOINT`` de una transacción mayor.

    ``dsn`` es opcional y solo se usa para **sanear** el error de un fallo del
    motor: con él, :func:`ocultar` retira el host, el puerto, la base y la
    contraseña literales que el mensaje del motor pueda traer.
    """
    psycopg = _psycopg()
    objetivos = _publicables(lote)
    pares = tuple((puntaje.equipaje_id, puntaje.vuelo_id) for puntaje in objetivos)

    try:
        with conexion.transaction():
            existentes = _pares_presentes(conexion, "puntaje", pares)
        with conexion.transaction():
            insertados = _insertar_puntajes(conexion, objetivos, lote)
        with conexion.transaction():
            evidencia_existente = _pares_presentes(conexion, "publicacion", pares)
            registradas = _insertar_evidencia(conexion, objetivos)
        with conexion.transaction():
            legibles = _contar_alertas_legibles(conexion, lote)
    except psycopg.Error as error:
        raise ErrorPublicacion(
            "la publicación falló "
            f"({error.sqlstate or 'sin código'}: {ocultar(str(error), dsn)})"
        ) from None

    return Resumen(
        modo="publicacion",
        modelo=lote.modelo,
        version_modelo=lote.version_modelo,
        umbral=round(lote.umbral, 6),
        particion=PARTICION,
        puntajes_lote=len(objetivos),
        puntajes_insertados=insertados,
        puntajes_existentes=len(existentes),
        evidencias_registradas=registradas,
        evidencias_existentes=len(evidencia_existente),
        alertas_con_lectura=legibles,
        escrituras=2,
    )


# ---------------------------------------------------------------------------
# Auditoría del lote publicado: opt-in, después del COMMIT de la evidencia
# ---------------------------------------------------------------------------
def _conteos_del_lote(conexion, lote: Lote, dsn: str = "") -> tuple[int, int]:
    """Puntajes y evidencias de esta versión, **leídos** del almacén."""

    psycopg = _psycopg()
    parametros = (lote.modelo, lote.version_modelo, PARTICION)
    try:
        with conexion.transaction():
            with conexion.cursor() as cursor:
                cursor.execute(SQL_CONTAR_PUNTAJES, parametros)
                publicados = int(cursor.fetchone()[0])
                cursor.execute(SQL_CONTAR_EVIDENCIAS, parametros)
                evidencias = int(cursor.fetchone()[0])
    except psycopg.Error as error:
        raise ErrorPublicacion(
            "no se pudieron leer los conteos del lote "
            f"({error.sqlstate or 'sin código'}: {ocultar(str(error), dsn)})"
        ) from None
    return publicados, evidencias


def metricas_del_lote(conexion, lote: Lote, dsn: str = "") -> Metricas:
    """Arma la auditoría del lote con su informe y los conteos observados.

    Exige el informe de ``calcular_lote`` (particiones, F2 y AP): la auditoría
    no inventa métricas. Los conteos de puntajes y evidencias **no** se toman
    del resumen de la corrida, sino del almacén, para que la fila describa lo
    publicado y no lo intentado.
    """

    faltantes = [
        campo
        for campo in (
            "filas_entrenamiento",
            "filas_validacion",
            "filas_prueba",
            "f2_validacion",
            "ap_validacion",
        )
        if getattr(lote, campo) is None
    ]
    if faltantes:
        raise ErrorDatos(
            "el lote no trae el informe del modelo que la auditoría exige: "
            "faltan " + ", ".join(faltantes)
        )

    publicados, evidencias = _conteos_del_lote(conexion, lote, dsn)
    return Metricas(
        modelo=lote.modelo,
        version_modelo=lote.version_modelo,
        umbral=lote.umbral,
        particion=PARTICION,
        filas_entrenamiento=int(lote.filas_entrenamiento or 0),
        filas_validacion=int(lote.filas_validacion or 0),
        filas_prueba=int(lote.filas_prueba or 0),
        f2_validacion=float(lote.f2_validacion or 0.0),
        ap_validacion=float(lote.ap_validacion or 0.0),
        puntajes_publicados=publicados,
        evidencias_registradas=evidencias,
    )


def registrar_metricas(conexion, metricas: Metricas, dsn: str = "") -> bool:
    """Registra la auditoría en **su propia** transacción de nivel superior.

    Devuelve ``True`` si insertó la fila del lote y ``False`` si ya existía:
    ``ON CONFLICT (modelo, version_modelo, particion, umbral) DO NOTHING` es la
    idempotencia, y ``calculado_en`` lo fija la base (``012``). Se llama
    **después** del ``COMMIT`` de la evidencia: la auditoría describe lo que ya
    quedó publicado, nunca lo que se intentó.
    """

    psycopg = _psycopg()
    fila = (
        metricas.modelo,
        metricas.version_modelo,
        metricas.umbral,
        metricas.particion,
        metricas.filas_entrenamiento,
        metricas.filas_validacion,
        metricas.filas_prueba,
        metricas.f2_validacion,
        metricas.ap_validacion,
        metricas.puntajes_publicados,
        metricas.evidencias_registradas,
    )
    try:
        with conexion.transaction():
            with conexion.cursor() as cursor:
                cursor.execute(SQL_INSERTAR_METRICAS, fila)
                return cursor.rowcount == 1
    except psycopg.Error as error:
        raise ErrorPublicacion(
            "no se pudo registrar la auditoría de métricas; ¿está aplicada "
            "012_metricas_modelo.sql? "
            f"({error.sqlstate or 'sin código'}: {ocultar(str(error), dsn)})"
        ) from None


# ---------------------------------------------------------------------------
# Artefacto portable: lo que el despliegue carga con un comando explícito
# ---------------------------------------------------------------------------
def validar_destino_artefacto(
    destino: Path | str,
    *,
    forzar: bool = False,
    directorio_datos: Path | str = DIRECTORIO_DATOS,
) -> Path:
    """Ruta resuelta del artefacto, o falla con las guardas del lote.

    Se niega a escribir dentro de ``datasets/`` (solo lectura, también a través
    de ``..``), sobre un directorio, sobre un archivo existente sin ``--forzar``
    y cuando el directorio padre no existe (el lote no crea directorios). Mismo
    criterio que ``api/ml/kmeans.py``: el artefacto es un archivo explícito, no
    una salida implícita.
    """

    ruta = Path(destino).expanduser()
    if not ruta.is_absolute():
        ruta = Path.cwd() / ruta
    ruta = ruta.resolve()
    datos = Path(directorio_datos).expanduser().resolve()
    if ruta == datos or datos in ruta.parents:
        raise ErrorArtefacto(
            f"el destino {ruta} está dentro de datasets/ ({datos}), que es de "
            "solo lectura para este lote."
        )
    if ruta.is_dir():
        raise ErrorArtefacto(f"el destino {ruta} es un directorio, no un archivo.")
    if ruta.exists() and not forzar:
        raise ErrorArtefacto(
            f"el destino {ruta} ya existe; use --forzar para sobrescribirlo."
        )
    if not ruta.parent.is_dir():
        raise ErrorArtefacto(
            f"el directorio de destino no existe: {ruta.parent}. "
            "El lote no crea directorios."
        )
    return ruta


def exportar_artefacto(
    metricas: Metricas, destino: Path | str, *, forzar: bool = False
) -> Path:
    """Escribe el artefacto portable de la auditoría y devuelve su ruta.

    Es la única escritura en disco de este publicador y es **opt-in**: sin
    ``--exportar-destino`` no se escribe ningún archivo. El artefacto no lleva
    puntajes por fila ni se escribe en ninguna base desde aquí: el despliegue lo
    aplica con ``api/ml/cargar_metricas.py``, que exige su propio DSN y no lo
    toma de :data:`VARIABLE_DSN_API`.
    """

    ruta = validar_destino_artefacto(destino, forzar=forzar)
    contenido = json.dumps(metricas.como_artefacto(), ensure_ascii=False, indent=2)
    try:
        ruta.write_text(contenido + "\n", encoding="utf-8")
    except OSError as error:
        raise ErrorPublicacion(
            f"no se pudo escribir el artefacto {ruta}: {error.strerror or error}"
        ) from None
    return ruta


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
class _ParserSaneado(argparse.ArgumentParser):
    """No repite en el error un posible DSN recibido por ``argv``."""

    def error(self, message: str):  # noqa: D401 - mensaje de argparse
        super().error(ocultar(message))


def construir_parser() -> argparse.ArgumentParser:
    parser = _ParserSaneado(
        prog="publicar.py",
        description=(
            "Publica el margen SVM del Centinela (SVM-RBF-C0.1, umbral por F2 en "
            "validación) para la partición de prueba en public.puntaje_riesgo y, "
            "en una transacción posterior, su evidencia de publicación (T16 · "
            "S7-S8). No fabrica disponibilidad: las alertas anteriores a la "
            "observación siguen sin puntaje."
        ),
        epilog=(
            "El DSN del destino se toma solo de la variable de entorno "
            f"{VARIABLE_DSN}: no hay bandera que lo acepte y nunca se imprime. "
            "Apunte a un Postgres local desechable o a la misma base del API con "
            "un rol confiable, pero nunca reutilice su conexión: si el destino "
            f"tiene el mismo host, puerto, base y usuario que {VARIABLE_DSN_API}, "
            "la corrida se niega sin escribir nada, y un destino que no se puede "
            "comparar también. "
            "--seco calcula el lote y no conecta ni escribe; --metricas agrega "
            "la auditoría del lote (opt-in), --sin-metricas la deja fuera y "
            "--exportar-destino escribe el artefacto portable que "
            "api/ml/cargar_metricas.py aplica al despliegue. "
            "Salida: resumen JSON por stdout, sin puntajes por fila. Códigos: "
            "0 resumen emitido; 2 datos malformados o uso inválido; 3 entorno "
            "o base."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--datos",
        type=Path,
        default=RUTA_DATOS,
        help="CSV de entrada (por defecto datasets/derivados/ml_features.csv).",
    )
    parser.add_argument(
        "--seco",
        action="store_true",
        help="plan sin conexión ni escrituras: calcula el lote y no toca la base",
    )
    auditoria = parser.add_mutually_exclusive_group()
    auditoria.add_argument(
        "--metricas",
        dest="metricas",
        action="store_true",
        help=(
            "registra la auditoría del lote publicado en public.metricas_modelo "
            "(012_metricas_modelo.sql) después de confirmar la evidencia; "
            "repetir la corrida no duplica la fila. Sin efecto con --seco: el "
            "plan no tiene evidencia confirmada que auditar"
        ),
    )
    auditoria.add_argument(
        "--sin-metricas",
        dest="metricas",
        action="store_false",
        help=(
            "deja fuera el paso de auditoría de métricas (comportamiento por "
            "omisión); una base sin 012 sigue publicando puntajes"
        ),
    )
    parser.set_defaults(metricas=False)
    parser.add_argument(
        "--exportar-destino",
        type=Path,
        default=None,
        metavar="RUTA",
        help=(
            "escribe el artefacto portable de la auditoría (solo agregados del "
            "lote) para que api/ml/cargar_metricas.py lo aplique al "
            "despliegue; fuera de datasets/ y fuera de la base. Nunca "
            "sobrescribe un archivo existente sin --forzar. Rechazado con "
            "--seco: el plan no tiene los conteos observados que el artefacto "
            "declara"
        ),
    )
    parser.add_argument(
        "--forzar",
        action="store_true",
        help="permite sobrescribir un artefacto de exportación existente",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    argumentos = construir_parser().parse_args(argv)
    try:
        # El destino del artefacto se valida **antes** de conectar: un destino no
        # permitido no deja ninguna publicación a medias. El plan en seco no
        # tiene los conteos observados que el artefacto declara, así que la
        # combinación se rechaza en vez de inventarlos.
        destino: Path | None = None
        if argumentos.exportar_destino is not None:
            if argumentos.seco:
                raise ErrorArtefacto(
                    "--exportar-destino exige una publicación real: el plan "
                    "--seco no tiene los conteos observados que el artefacto "
                    "declara"
                )
            destino = validar_destino_artefacto(
                argumentos.exportar_destino, forzar=argumentos.forzar
            )

        if argumentos.seco:
            lote = calcular_lote(argumentos.datos)
            print(json.dumps(resumen_seco(lote).como_dict(), ensure_ascii=False, indent=2))
            return 0

        # El DSN se exige antes de entrenar: si el destino no está declarado, la
        # corrida falla sin consumir el ajuste del modelo. La guarda del destino
        # corre también aquí: reutilizar la conexión del API (o un destino que no
        # se puede comparar) se rechaza antes de conectar, sin abrir socket y sin
        # escribir nada.
        dsn = dsn_desde_entorno()
        exigir_destino_separado(dsn)
        conexion = conectar(dsn)
        try:
            lote = calcular_lote(argumentos.datos)
            resumen = publicar(conexion, lote, dsn=dsn)
            auditoria: Metricas | None = None
            if argumentos.metricas or destino is not None:
                # Tercera transacción, posterior al COMMIT de la evidencia.
                auditoria = metricas_del_lote(conexion, lote, dsn=dsn)
            if argumentos.metricas and auditoria is not None:
                registrada = registrar_metricas(conexion, auditoria, dsn=dsn)
                resumen = replace(
                    resumen,
                    metricas=auditoria.como_dict(),
                    metricas_registradas=registrada,
                    escrituras=resumen.escrituras + 1,
                )
            if destino is not None and auditoria is not None:
                # El artefacto describe lo que quedó publicado; se escribe fuera
                # de la base y no cuenta como escritura en ella.
                ruta = exportar_artefacto(auditoria, destino, forzar=argumentos.forzar)
                resumen = replace(resumen, artefacto=str(ruta))
        finally:
            conexion.close()
        print(json.dumps(resumen.como_dict(), ensure_ascii=False, indent=2))
        return 0
    except ErrorDatos as error:
        print(f"error{SEPARADOR}{ocultar(str(error))}", file=sys.stderr)
        return 2
    except ErrorPublicacion as error:
        print(
            f"error{SEPARADOR}{ocultar(str(error), os.environ.get(VARIABLE_DSN, ''))}",
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
