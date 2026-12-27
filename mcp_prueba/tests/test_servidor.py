"""Pruebas contra el servidor real, levantado como proceso aparte."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from conftest import puerto_libre

SERVIDOR = Path(__file__).parents[1] / "servidor.py"
TOKEN = secrets.token_urlsafe(32)
CLAVE_FALSA = secrets.token_urlsafe(16)
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def entorno(**extra):
    base = {k: v for k, v in os.environ.items() if not k.startswith("MCP_") and k != "HOST"}
    return {**base, **extra}


@contextmanager
def levantar(carpeta, url_base):
    puerto = puerto_libre()
    log = carpeta / "servidor.log"
    with log.open("w") as salida:
        proceso = subprocess.Popen(
            [sys.executable, str(SERVIDOR)],
            env=entorno(
                MCP_TOKEN=TOKEN,
                MCP_DATABASE_URL=url_base,
                PORT=str(puerto),
                MCP_ALLOWED_HOSTS="mcp.example.com",
            ),
            stdout=salida,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{puerto}"
    try:
        for _ in range(100):
            try:
                httpx2.get(f"{url}/healthz")
                break
            except httpx2.ConnectError:
                assert proceso.poll() is None, log.read_text()
                time.sleep(0.1)
        yield url, log
    finally:
        proceso.terminate()
        proceso.wait(timeout=10)


@pytest.fixture(scope="module")
def servidor(tmp_path_factory, cluster):
    with levantar(tmp_path_factory.mktemp("log"), cluster.url_lector) as datos:
        yield datos


@pytest.fixture(scope="module")
def servidor_sin_base(tmp_path_factory):
    """La base no contesta: nadie escucha en ese puerto."""
    url = f"postgresql://mcp_reader:{CLAVE_FALSA}@127.0.0.1:{puerto_libre()}/nada"
    with levantar(tmp_path_factory.mktemp("log"), url) as datos:
        yield datos


def post(url, headers):
    return httpx2.post(
        f"{url}/mcp",
        json=INIT,
        headers={"Accept": "application/json, text/event-stream", **headers},
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer " + "x" * 43},
        {"Authorization": TOKEN},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer ñ".encode()},
    ],
    ids=["sin_token", "incorrecto", "sin_prefijo", "vacio", "no_ascii"],
)
def test_token_invalido_da_401(servidor, headers):
    respuesta = post(servidor[0], headers)
    assert respuesta.status_code == 401
    assert respuesta.text == "No autorizado"


def test_token_correcto_responde_json_sin_sesion(servidor):
    respuesta = post(servidor[0], {"Authorization": f"Bearer {TOKEN}"})
    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in respuesta.headers


@pytest.mark.parametrize(
    "extra, estado",
    [
        ({"Host": "mcp.example.com"}, 200),
        ({"Host": "otro.example.com"}, 421),
        ({"Origin": "https://otro.example.com"}, 403),
    ],
)
def test_proteccion_host_y_origin(servidor, extra, estado):
    respuesta = post(servidor[0], {"Authorization": f"Bearer {TOKEN}", **extra})
    assert respuesta.status_code == estado


def test_healthz_sin_token(servidor):
    respuesta = httpx2.get(f"{servidor[0]}/healthz")
    assert (respuesta.status_code, respuesta.text) == (200, "ok")


@pytest.mark.parametrize(
    "extra, motivo",
    [
        ({}, "MCP_TOKEN"),
        ({"MCP_TOKEN": "x" * 31}, "MCP_TOKEN"),
        ({"MCP_TOKEN": TOKEN}, "MCP_DATABASE_URL falta"),
        ({"MCP_TOKEN": TOKEN, "DATABASE_URL": "postgresql://a:b@c/d"}, "MCP_DATABASE_URL falta"),
        ({"MCP_TOKEN": TOKEN, "MCP_DATABASE_URL": f"postgresql://app:{CLAVE_FALSA}@h/d"}, "rol"),
        ({"MCP_TOKEN": TOKEN, "MCP_DATABASE_URL": f"{CLAVE_FALSA} mal"}, "no es una URL"),
    ],
    ids=["sin_token", "token_corto", "sin_base", "no_usa_la_de_la_app", "rol_de_la_app", "invalida"],
)
def test_no_arranca_mal_configurado(extra, motivo):
    r = subprocess.run(
        [sys.executable, str(SERVIDOR)],
        env=entorno(**extra),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert r.returncode == 1
    assert "no arranco" in r.stderr and motivo in r.stderr
    for secreto in ("x" * 31, TOKEN, CLAVE_FALSA):
        assert secreto not in r.stderr + r.stdout


def usar(url):
    async def _usar():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            async with Client(streamable_http_client(f"{url}/mcp", http_client=http)) as cliente:
                herramientas = (await cliente.list_tools()).tools
                return herramientas, await cliente.call_tool("reporte_del_dia", {})

    return asyncio.run(_usar())


def test_cliente_mcp_lista_y_llama(servidor, sesion, cluster):
    from backend.models import Client as Cliente
    from backend.models import Collection, Company, Order

    sesion.add_all([Cliente(id=1, apellido="Razón Secreta", nombre=""), Company(id=1, nombre="Emp")])
    sesion.flush()
    sesion.add(Order(id=1, client_id=1, company_id=1, precio_final=Decimal("1234567.80")))
    sesion.flush()
    sesion.add(Collection(order_id=1, fecha_pago_estimada=datetime.now() - timedelta(days=10)))
    sesion.commit()

    url, log = servidor
    [herramienta], resultado = usar(url)
    assert herramienta.name == "reporte_del_dia"
    assert herramienta.annotations.read_only_hint is True
    assert not herramienta.input_schema.get("properties")
    assert "no los recalcules" in herramienta.description
    assert "clientes_perdidos" in herramienta.description

    assert not resultado.is_error
    datos = resultado.structured_content
    # Las dos copias traen lo mismo, y la de texto va sin sangría ni saltos de línea.
    [texto_json] = resultado.content
    assert json.loads(texto_json.text) == datos
    assert texto_json.text == json.dumps(datos, ensure_ascii=False, separators=(",", ":"))
    assert set(herramienta.output_schema["required"]) == set(datos)
    # Las claves de la versión de prueba siguen todas; lo nuevo solo se agrega.
    assert list(datos) == ["aviso", "generated_at", "fecha", "moneda", "vencidas", "vencen_hoy",
                           "clientes_sin_comprar", "clientes_perdidos"]  # fmt: skip
    assert list(datos["vencidas"]) == ["titulo", "deudas", "cantidad", "cantidad_sin_monto", "total_ars",
                                       "total_texto"]  # fmt: skip
    assert list(datos["vencidas"]["deudas"][0]) == ["cliente", "empresa", "vencimiento",
        "dias_vencida", "vence_texto", "monto_cargado", "monto_ars", "monto_texto"]  # fmt: skip
    assert datos["vencidas"]["total_texto"] == "ARS 1.234.567,80"
    assert "PRUEBA" not in str(resultado).upper()
    assert datetime.fromisoformat(datos["generated_at"]).utcoffset() == timedelta(hours=-3)

    texto = log.read_text()
    assert f"{datos['generated_at']} tool=reporte_del_dia" in texto
    for privado in (TOKEN, cluster.clave_lector, "Razón Secreta", "1234567", "1.234.567"):
        assert privado not in texto


def test_llamada_suelta_sin_initialize(servidor):
    """La forma que usa el README para verificar el despliegue con curl."""
    respuesta = httpx2.post(
        f"{servidor[0]}/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "reporte_del_dia", "arguments": {}}},
        headers={"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {TOKEN}"},
    )  # fmt: skip
    assert "cantidad" in respuesta.json()["result"]["structuredContent"]["vencidas"]


def test_sin_base_da_error_y_no_inventa(servidor_sin_base):
    url, log = servidor_sin_base
    _, resultado = usar(url)
    assert resultado.is_error
    assert resultado.structured_content is None
    [contenido] = resultado.content
    assert "No se pudo leer la base de datos" in contenido.text
    texto = log.read_text()
    assert "error=OperationalError" in texto
    for privado in (TOKEN, CLAVE_FALSA, "mcp_reader", "Traceback"):
        assert privado not in texto + contenido.text
