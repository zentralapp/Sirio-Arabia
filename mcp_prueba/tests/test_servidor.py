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


TOPE_LISTA = 22_000  # caracteres
CONSULTAS = {
    "buscar_clientes": {"buscar": "razon"},
    "ficha_cliente": {"cliente": "RAZON secreta"},
    "buscar_empresas": {},
    "ficha_empresa": {"empresa_id": 1},
    "catalogo_empresa": {"empresa": "emp"},
    "leer_catalogo": {"empresa": "emp"},
    "listar_pedidos": {"cliente_id": 1, "limite": 5},
    "detalle_pedido": {"pedido_id": 1},
    "listar_deudas": {"situacion": "vencidas"},
    "calendario": {"tipo": "cobranza"},
    "clientes_sin_compras": {"tramo": "nunca"},
}


def usar(url, nombre="reporte_del_dia", argumentos=None):
    async def _usar():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            async with Client(streamable_http_client(f"{url}/mcp", http_client=http)) as cliente:
                herramientas = (await cliente.list_tools()).tools
                return herramientas, await cliente.call_tool(nombre, argumentos or {})

    return asyncio.run(_usar())


@pytest.fixture
def una_deuda(sesion):
    from backend.models import Client as Cliente
    from backend.models import Collection, Company, Order

    sesion.add_all([Cliente(id=1, apellido="Razón Secreta", nombre=""), Company(id=1, nombre="Emp")])
    sesion.flush()
    sesion.add(Order(id=1, client_id=1, company_id=1, precio_final=Decimal("1234567.80")))
    sesion.flush()
    sesion.add(Collection(order_id=1, fecha_pago_estimada=datetime.now() - timedelta(days=10)))
    sesion.commit()


def test_cliente_mcp_lista_y_llama(servidor, una_deuda, cluster):
    url, log = servidor
    herramientas, resultado = usar(url)
    assert {h.name for h in herramientas} == {"reporte_del_dia", *CONSULTAS}
    herramienta = next(h for h in herramientas if h.name == "reporte_del_dia")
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


@pytest.mark.parametrize("nombre", CONSULTAS)
def test_cada_consulta_por_un_cliente_real(servidor, una_deuda, nombre):
    url, log = servidor
    herramientas, resultado = usar(url, nombre, CONSULTAS[nombre])
    herramienta = next(h for h in herramientas if h.name == nombre)
    notas = herramienta.annotations
    assert (notas.read_only_hint, notas.destructive_hint, notas.idempotent_hint) == (True, False, True)
    assert "Solo lectura" in herramienta.description
    assert all(p.get("description") for p in herramienta.input_schema["properties"].values())

    assert not resultado.is_error, resultado.content
    [copia] = resultado.content
    datos = json.loads(copia.text)
    # leer_catalogo puede traer imágenes, que no entran en structuredContent.
    assert resultado.structured_content == (None if nombre == "leer_catalogo" else datos)
    assert herramienta.output_schema is None
    assert datos["aviso"].startswith("Datos reales de la app, solo lectura.")
    texto = log.read_text()
    assert f"{datos['generated_at']} tool={nombre}" in texto
    assert "Razón Secreta" not in texto and "RAZON" not in texto


def test_leer_catalogo_manda_la_imagen(servidor, una_deuda, sesion):
    from backend.models import CompanyDocument
    from test_documentos import foto

    sesion.add(CompanyDocument(company_id=1, category="CATALOGO", filename="secreto.jpg", filepath="",
                               data=foto(), mimetype="image/jpeg"))  # fmt: skip
    sesion.commit()
    url, log = servidor
    _, resultado = usar(url, "leer_catalogo", {"empresa": "emp"})
    texto, titulo, imagen = resultado.content
    assert not resultado.is_error and resultado.structured_content is None
    assert json.loads(texto.text)["paginas_total"] == 1 and titulo.text == "Página 1:"
    assert (imagen.type, imagen.mime_type) == ("image", "image/png") and imagen.data.startswith("iVBOR")
    assert "secreto" not in log.read_text() + texto.text


@pytest.mark.parametrize(
    "nombre, argumentos, mensaje",
    [
        ("listar_deudas", {"client": "x"}, "parámetros que no existen. Los válidos son: situacion, cliente"),
        ("listar_deudas", {"situacion": "impagas"}, "Opciones: abiertas, pendientes"),
        ("listar_deudas", {"limite": "muchas"}, "no corresponde: limite."),
        ("leer_catalogo", {"empresa": "emp", "ver": "todo"}, "Opciones: auto, imagen"),
        ("leer_catalogo", {"empresa": "emp", "desde_pagina": 0}, "no corresponde: desde_pagina."),
        ("detalle_pedido", {}, "no corresponde: pedido_id."),
        ("detalle_pedido", {"pedido_id": 10**12}, "no corresponde: pedido_id."),
        ("ficha_cliente", {"cliente_id": 10**30}, "No existe cliente"),
        ("ficha_cliente", {"cliente": "razon sekreta"}, "Parecidos: Razón Secreta (id 1)"),
    ],
)
def test_error_claro_en_castellano(servidor, una_deuda, nombre, argumentos, mensaje):
    url, log = servidor
    _, resultado = usar(url, nombre, argumentos)
    assert resultado.is_error and resultado.structured_content is None
    [contenido] = resultado.content
    assert mensaje in contenido.text
    for interno in ("Error executing", "validation", "pydantic", "SELECT", "mcp."):
        assert interno not in contenido.text
    # El error puede nombrar clientes: no tiene que quedar en el log.
    assert "Razón Secreta" not in log.read_text() and "sekreta" not in log.read_text()


def test_consulta_sin_base_da_error_y_no_inventa(servidor_sin_base):
    url, log = servidor_sin_base
    _, resultado = usar(url, "listar_deudas")
    assert resultado.is_error and "No significa que no haya datos" in resultado.content[0].text
    texto = log.read_text()
    assert "tool=listar_deudas error=OperationalError" in texto
    assert CLAVE_FALSA not in texto and "Traceback" not in texto


def test_la_lista_de_herramientas_no_engorda(servidor):
    """Claude puede cargarla entera en cada conversación. Si falla, recortar antes de subir el tope."""
    herramientas, _ = usar(servidor[0])
    largos = {h.name: len(h.model_dump_json(by_alias=True, exclude_none=True)) for h in herramientas}
    assert sum(largos.values()) <= TOPE_LISTA, largos
    # Recortar no puede costar las aclaraciones que evitan respuestas equivocadas.
    dice = {h.name: h.description for h in herramientas}
    assert "casi siempre estimadas" in dice["listar_pedidos"]
    assert "No hay número de factura" in dice["listar_deudas"]
    assert all("nunca cero" in dice[nombre] for nombre in CONSULTAS)


def test_acepta_null_en_los_opcionales(servidor, una_deuda):
    """El esquema ya no lo ofrece, pero un cliente puede mandarlo igual."""
    _, resultado = usar(servidor[0], "listar_deudas", {"cliente": None, "vence_desde": None})
    assert not resultado.is_error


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
