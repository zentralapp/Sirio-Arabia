"""Pruebas contra el servidor real, levantado como proceso aparte."""

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

SERVIDOR = Path(__file__).parents[1] / "servidor.py"
TOKEN = secrets.token_urlsafe(32)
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


@pytest.fixture(scope="module")
def servidor(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    log = tmp_path_factory.mktemp("log") / "servidor.log"
    with log.open("w") as salida:
        proceso = subprocess.Popen(
            [sys.executable, str(SERVIDOR)],
            env=entorno(MCP_TOKEN=TOKEN, PORT=str(puerto), MCP_ALLOWED_HOSTS="mcp.example.com"),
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


@pytest.mark.parametrize("extra", [{}, {"MCP_TOKEN": ""}, {"MCP_TOKEN": "x" * 31}])
def test_no_arranca_sin_token_valido(extra):
    r = subprocess.run(
        [sys.executable, str(SERVIDOR)],
        env=entorno(**extra),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert r.returncode == 1
    assert "no arranco" in r.stderr
    assert "x" * 31 not in r.stderr + r.stdout


def test_cliente_mcp_lista_y_llama(servidor):
    url, log = servidor

    async def usar():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            async with Client(streamable_http_client(f"{url}/mcp", http_client=http)) as cliente:
                herramientas = (await cliente.list_tools()).tools
                return herramientas, await cliente.call_tool("reporte_del_dia", {})

    [herramienta], resultado = asyncio.run(usar())
    assert herramienta.name == "reporte_del_dia"
    assert herramienta.annotations.read_only_hint is True
    assert not herramienta.input_schema.get("properties")
    assert "no los recalcules" in herramienta.description

    assert not resultado.is_error
    datos = resultado.structured_content
    assert datos["vencidas"]["total_ars"] == "1635000.49"
    assert "DATOS DE PRUEBA" in datos["aviso"]
    assert datetime.fromisoformat(datos["generated_at"]).utcoffset() == timedelta(hours=-3)

    texto = log.read_text()
    assert f"{datos['generated_at']} tool=reporte_del_dia" in texto
    assert TOKEN not in texto
