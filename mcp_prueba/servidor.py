"""Servidor MCP remoto de prueba: solo lectura, una herramienta, datos inventados."""

import hmac
import os
import sys
from datetime import datetime

import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse

from reporte import TZ, Reporte, armar_reporte

LARGO_MINIMO_TOKEN = 32

mcp = MCPServer("Reporte de prueba")


@mcp.tool(
    title="Reporte del día (datos de prueba)",
    description=(
        "Devuelve el reporte del día: deudas vencidas, deudas que vencen hoy y clientes que hace "
        "tiempo no compran. Usala cuando pidan el reporte diario, pagos vencidos o clientes "
        "inactivos, y en cada ejecución programada: llamala de nuevo siempre, no reutilices una "
        "respuesta anterior. Los montos están en pesos argentinos (ARS) y los totales ya vienen "
        "calculados: no los recalcules ni los redondees. Si una deuda no tiene monto cargado, "
        "decilo. Mostrá siempre el aviso de datos de prueba y el valor de generated_at."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    ),
)
def reporte_del_dia() -> Reporte:
    reporte = armar_reporte(datetime.now(TZ))
    # Esta linea es la prueba de que una ejecucion programada llego al servidor.
    print(f"{reporte.generated_at} tool=reporte_del_dia", flush=True)
    return reporte


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_request):
    return PlainTextResponse("ok")


class ExigirToken:
    """Pide el bearer token en todas las rutas salvo GET /healthz."""

    def __init__(self, app, token: str):
        self.app = app
        self.esperado = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        libre = scope["type"] == "lifespan" or (
            scope["type"] == "http" and scope["path"] == "/healthz" and scope["method"] == "GET"
        )
        if not libre:
            recibido = Headers(scope=scope).get("authorization", "").encode()
            if not hmac.compare_digest(recibido, self.esperado):
                respuesta = PlainTextResponse(
                    "No autorizado", status_code=401, headers={"WWW-Authenticate": "Bearer"}
                )
                return await respuesta(scope, receive, send)
        await self.app(scope, receive, send)


def lista_env(nombre: str) -> list[str]:
    return [v.strip() for v in os.environ.get(nombre, "").split(",") if v.strip()]


def crear_app(token: str):
    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", *lista_env("MCP_ALLOWED_HOSTS")],
            allowed_origins=lista_env("MCP_ALLOWED_ORIGINS"),
        ),
    )
    return ExigirToken(app, token)


def main():
    token = os.environ.get("MCP_TOKEN", "")
    if len(token) < LARGO_MINIMO_TOKEN:
        sys.exit(f"MCP_TOKEN falta o tiene menos de {LARGO_MINIMO_TOKEN} caracteres: no arranco.")
    uvicorn.run(
        crear_app(token),
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )


if __name__ == "__main__":
    main()
