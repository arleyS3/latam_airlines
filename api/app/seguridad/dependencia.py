"""Dependencia FastAPI que exige un JWT de Supabase Auth válido (§8).

Uso previsto en las rutas protegidas de §5::

    @router.get(RUTA)
    def estado(identidad: Annotated[Identidad, Depends(identidad_actual)]) -> ...:
        ...

El rechazo no redacta mensajes nuevos: levanta ``HTTPException`` con el estado
del catálogo de §4.3 y ``app/contrato/errores.py`` lo convierte en el sobre de
error único (``401 NO_AUTENTICADO``, ``403 SIN_PERMISO`` o
``503 DEPENDENCIA_NO_DISPONIBLE``). ``detail`` lleva solo el código, nunca el
token ni los claims.

El esquema ``Bearer`` se **declara** en OpenAPI con un
``HTTPBearer(auto_error=False)`` como subdependencia de ``identidad_actual``:
así los clientes (``docs``, generadores) saben qué credencial enviar y toda
ruta que use esta dependencia lo hereda. La declaración no toca el parseo: con
``auto_error=False`` la subdependencia nunca rechaza —devuelve ``None`` cuando
falta la cabecera o el esquema— y el rechazo sigue saliendo de
``token_de_la_cabecera`` con el sobre de §4.3 y los estados 401/403/503 de
siempre. Un ``HTTPBearer`` con ``auto_error=True`` no se usa aquí: devolvería
un 403 sin sobre.

El verificador se toma de ``app.state`` (``ATRIBUTO_VERIFICADOR``); si no está,
se construye una vez desde las variables de §3. Las pruebas inyectan su propio
verificador en ``app.state``, así que no hay red ni Supabase en la suite; el
servicio, en cambio, falla cerrado (503) si no está configurado.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.contrato.modelos import CodigoError
from app.seguridad.configuracion import configuracion_desde_entorno
from app.seguridad.errores import (
    ErrorConfiguracion,
    ErrorJwks,
    ErrorRol,
    ErrorSeguridad,
    ErrorToken,
)
from app.seguridad.jwt import Identidad, VerificadorJwt

#: Atributo de ``app.state`` donde vive el verificador ya construido.
ATRIBUTO_VERIFICADOR = "verificador_jwt"
#: Esquema de autenticación de la cabecera ``Authorization`` (§5).
ESQUEMA = "bearer"
#: Nombre del esquema de seguridad en ``components.securitySchemes`` (§5).
#: Es parte del contrato publicado: renombrarlo cambia el OpenAPI.
NOMBRE_ESQUEMA = "SupabaseJwt"

#: Declaración OpenAPI del esquema Bearer, sin validar (``auto_error=False``).
#: Se usa solo para publicar ``securitySchemes`` y el requisito de la
#: operación; el token lo verifica ``identidad_actual``.
esquema_bearer = HTTPBearer(
    scheme_name=NOMBRE_ESQUEMA,
    bearerFormat="JWT",
    description=(
        "JWT de Supabase Auth en la cabecera `Authorization: Bearer <jwt>`. "
        "El rol y el aeropuerto salen solo de `app_metadata`."
    ),
    auto_error=False,
)


def verificador_de(app: object) -> VerificadorJwt:
    """Verificador de la app: el inyectado en ``app.state`` o el del entorno."""

    estado = getattr(app, "state")
    verificador = getattr(estado, ATRIBUTO_VERIFICADOR, None)
    if verificador is None:
        verificador = VerificadorJwt(configuracion_desde_entorno())
        setattr(estado, ATRIBUTO_VERIFICADOR, verificador)
    return verificador


def token_de_la_cabecera(cabecera: str | None) -> str:
    """Extrae el token de ``Authorization: Bearer <jwt>`` (esquema sin distinguir mayúsculas)."""

    if not cabecera or not cabecera.strip():
        raise ErrorToken("falta la cabecera Authorization")
    partes = cabecera.split(None, 1)
    if len(partes) != 2 or partes[0].lower() != ESQUEMA:
        raise ErrorToken("la cabecera Authorization no usa el esquema Bearer")
    token = partes[1].strip()
    if not token:
        raise ErrorToken("la cabecera Authorization no trae token")
    return token


def _rechazo(
    estado: int, codigo: CodigoError, error: ErrorSeguridad
) -> HTTPException:
    """Excepción con el estado del catálogo; ``detail`` nunca lleva el token."""

    return HTTPException(status_code=estado, detail=codigo.value)


def identidad_actual(
    request: Request,
    _declaracion: Annotated[
        HTTPAuthorizationCredentials | None, Depends(esquema_bearer)
    ],
) -> Identidad:
    """Identidad verificada de la petición o el error del catálogo de §4.3.

    ``_declaracion`` no se lee: existe para que OpenAPI publique el esquema
    Bearer y el requisito de seguridad de la operación. Con ``auto_error=False``
    nunca rechaza, así que el parseo y los estados siguen siendo los de
    ``token_de_la_cabecera`` y el verificador.
    """

    try:
        token = token_de_la_cabecera(request.headers.get("authorization"))
        return verificador_de(request.app).verificar(token)
    except ErrorToken as error:
        raise _rechazo(401, CodigoError.NO_AUTENTICADO, error) from None
    except ErrorRol as error:
        raise _rechazo(403, CodigoError.SIN_PERMISO, error) from None
    except (ErrorJwks, ErrorConfiguracion) as error:
        raise _rechazo(503, CodigoError.DEPENDENCIA_NO_DISPONIBLE, error) from None


#: Anotación lista para las firmas de las rutas protegidas.
IdentidadVerificada = Annotated[Identidad, Depends(identidad_actual)]
