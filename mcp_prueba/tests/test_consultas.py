"""Herramientas de consulta: contra la base descartable y comparadas con el código de la app."""

import io
import random
import subprocess
import threading
import time
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest

import fichas
import movimientos as mov
from comun import PRESUPUESTO, ErrorDeUso, Momento, normalizar
from conftest import CARPETA, HOY, D, dt, hace
from datos import conectar
from test_base import VENCIDA, reporte, sembrar_al_azar

VERSION_ANTERIOR = "3cfbb81"


@pytest.fixture
def consultar(cluster, sesion):
    """Corre una consulta como lo hace el servidor: rol mcp_reader, "hoy" fijo al mediodía."""

    def _consultar(funcion, *args, hoy=HOY, **kwargs):
        sesion.commit()
        momento = Momento(datetime(hoy.year, hoy.month, hoy.day, 15, tzinfo=timezone.utc))
        with conectar(cluster.url_lector) as conn:
            return funcion(conn, momento, *args, **kwargs)

    return _consultar


@pytest.fixture
def pedidos(consultar):
    base = dict(cliente=None, cliente_id=None, empresa=None, empresa_id=None, desde=None, hasta=None,
                estado_entrega="todos", limite=100, desde_fila=0)  # fmt: skip
    return lambda hoy=HOY, **k: consultar(mov.listar_pedidos, hoy=hoy, **{**base, **k})


@pytest.fixture
def deudas(consultar):
    base = dict(situacion="abiertas", cliente=None, cliente_id=None, empresa=None, empresa_id=None,
                vence_desde=None, vence_hasta=None, cobro_desde=None, cobro_hasta=None, limite=100,
                desde_fila=0)  # fmt: skip
    return lambda hoy=HOY, **k: consultar(mov.listar_deudas, hoy=hoy, **{**base, **k})


@pytest.fixture
def agenda(consultar):
    base = dict(desde=None, hasta=None, tipo="todos", cliente=None, cliente_id=None, empresa=None,
                empresa_id=None, limite=100, desde_fila=0)  # fmt: skip
    return lambda hoy=HOY, **k: consultar(mov.calendario, hoy=hoy, **{**base, **k})


@pytest.fixture
def inactivos(consultar):
    base = dict(tramo="todos", agrupar_por="cliente", empresa=None, empresa_id=None, limite=100,
                desde_fila=0)  # fmt: skip
    return lambda hoy=HOY, **k: consultar(mov.clientes_sin_compras, hoy=hoy, **{**base, **k})


def todas(funcion, lista, limite=100, **kwargs):
    """Recorre las páginas siguiendo `siguiente`, como tiene que hacer Claude."""
    filas, desde = [], 0
    while desde is not None:
        r = funcion(limite=limite, desde_fila=desde, **kwargs)
        filas += getattr(r, lista)
        desde = r.paginado.siguiente
    assert len(filas) == r.paginado.total
    return filas


# ---------------------------------------------------------------- clientes y empresas


@pytest.fixture
def cartera(sesion, cargar):
    from backend.models import (
        ClientBirthday, ClientBranch, ClientCompanyLink, ClientDeliveryPlace, ClientDocument,
        CompanyDocument, RelationStatus,
    )  # fmt: skip

    class Cartera:
        norte = cargar.empresa("Ñandú Sociedad Anónima", "Norte", plazo=25)
        sur = cargar.empresa("Aceites del Sur", plazo=30)
        perez = cargar.cliente("Pérez Hermanos", "El Trébol")
        gomez = cargar.cliente("Gómez", "Trebolar")
        viejo = cargar.cliente("Viejo", archivado=True)

    c = Cartera()
    c.norte.demora_despacho_promedio_dias = 12
    c.norte.cuenta_bancaria_notas = "CBU 000111222"
    c.perez.forma_pago_habitual, c.perez.provincia = "E-CHEQ", "Córdoba"
    sesion.add_all([
        ClientCompanyLink(client_id=c.perez.id, company_id=c.norte.id, plazo_pago_dias=21,
                          descuento=D("7.50"), comprobante_tipo="REMITO"),
        ClientCompanyLink(client_id=c.perez.id, company_id=c.sur.id, status=RelationStatus.TRABAJABA),
        ClientCompanyLink(client_id=c.gomez.id, company_id=c.norte.id),
        ClientBranch(client_id=c.perez.id, nombre="Centro"),
        ClientDeliveryPlace(client_id=c.perez.id, nombre="Depósito", horario="8 a 12"),
        ClientBirthday(client_id=c.perez.id, nombre="Ana", puesto="Compras", fecha=date(1980, 11, 3),
                       notas="privado"),
        ClientDocument(client_id=c.perez.id, category="CONSTANCIA", filename="secreto.pdf",
                       filepath="https://archivos.example.com/secreto.pdf"),
        CompanyDocument(company_id=c.norte.id, category="CATALOGO", filename="secreto.pdf",
                        filepath="https://archivos.example.com/secreto.pdf"),
    ])  # fmt: skip
    sesion.flush()
    return c


def test_buscar_clientes_sin_acentos_y_sin_archivados(consultar, cartera):
    def buscar(texto=None, provincia=None, archivados=False):
        r = consultar(fichas.buscar_clientes, texto, provincia, archivados, 25, 0)
        return [c.cliente for c in r.clientes]

    assert buscar() == ["Gómez (Trebolar)", "Pérez Hermanos (El Trébol)"]
    assert buscar("HERMANOS perez") == ["Pérez Hermanos (El Trébol)"]
    assert buscar(provincia="cordoba") == ["Pérez Hermanos (El Trébol)"]
    assert buscar("viejo") == []
    assert buscar("viejo", archivados=True) == ["Viejo"]


def test_buscar_clientes_trae_empresas_y_pagina(consultar, cargar, cartera):
    cargar.pedido(cartera.perez, cartera.norte, log={"fecha_compra": hace(5)})
    r = consultar(fichas.buscar_clientes, None, None, False, 1, 1)
    assert [c.model_dump() for c in r.clientes] == [
        {"cliente_id": cartera.perez.id, "cliente": "Pérez Hermanos (El Trébol)", "archivado": False,
         "provincia": "Córdoba", "forma_pago_habitual": "E-CHEQ",
         "empresas": ["Ñandú Sociedad Anónima (Norte)"], "trabajaba": ["Aceites del Sur"], "a_incorporar": [],
         "ultima_compra": "2026-10-24"}
    ]  # fmt: skip
    assert (r.paginado.total, r.paginado.hay_mas, r.paginado.siguiente) == (2, False, None)
    primera = consultar(fichas.buscar_clientes, None, None, False, 1, 0).paginado
    assert (primera.devueltas, primera.hay_mas, primera.siguiente) == (1, True, 1)


def test_buscar_clientes_separa_las_empresas_por_estado(consultar, sesion, cargar, cartera):
    from backend.models import ClientCompanyLink, RelationStatus

    nueva, archivada = cargar.empresa("Nueva"), cargar.empresa("Cerrada", archivada=True)
    sesion.add_all([
        ClientCompanyLink(client_id=cartera.gomez.id, company_id=nueva.id, status=RelationStatus.A_INCORPORAR),
        ClientCompanyLink(client_id=cartera.gomez.id, company_id=archivada.id, status=RelationStatus.TRABAJABA),
    ])
    gomez, perez = consultar(fichas.buscar_clientes, None, None, False, 25, 0).clientes
    assert (gomez.empresas, gomez.trabajaba, gomez.a_incorporar) == (
        ["Ñandú Sociedad Anónima (Norte)"], [], ["Nueva"])  # fmt: skip
    assert (perez.trabajaba, perez.a_incorporar) == (["Aceites del Sur"], [])


def test_ficha_cliente(consultar, cargar, cartera):
    cargar.pedido(cartera.perez, cartera.norte, coll=VENCIDA)
    cargar.pedido(cartera.perez, cartera.norte, coll=VENCIDA, precio_final=D("500"))
    cargar.pedido(cartera.perez, cartera.norte, coll=VENCIDA, precio_final=D("9"), deleted_at=hace(1))
    f = consultar(fichas.ficha_cliente, "el trebol", None)
    assert (f.cliente_id, f.forma_pago_habitual, f.sucursales) == (cartera.perez.id, "E-CHEQ", ["Centro"])
    assert [(e.empresa, e.relacion, e.plazo_pago_dias, e.plazo_de_la_empresa_dias, e.descuento, e.comprobante)
            for e in f.empresas] == [
        ("Ñandú Sociedad Anónima (Norte)", "TRABAJA", 21, 25, "7.50", "REMITO"),
        ("Aceites del Sur", "TRABAJABA", None, 30, None, "FACTURA"),
    ]  # fmt: skip
    assert f.lugares_entrega[0].horario == "8 a 12"
    assert (f.contactos[0].nombre, f.contactos[0].cumpleanos) == ("Ana", "03/11")
    assert (f.documentos[0].categoria, f.documentos[0].cantidad) == ("CONSTANCIA", 1)
    d = f.deudas
    assert (d.abiertas, d.vencidas, d.abiertas_sin_monto, d.saldo_ars) == (2, 2, 1, "500.00")
    for privado in ("secreto", "example.com", "1980", "privado"):
        assert privado not in f.model_dump_json()


def test_buscar_y_ficha_empresa(consultar, cargar, cartera):
    cargar.pedido(cartera.viejo, cartera.norte, log={"fecha_compra": hace(3)})
    cargar.pedido(cartera.perez, cartera.norte, log={"fecha_compra": hace(9)})
    [e] = consultar(fichas.buscar_empresas, "nandu", False, 25, 0).empresas
    assert (e.demora_estimada_dias, e.plazo_pago_dias, e.clientes_que_trabajan, e.tiene_catalogo) == (
        12, 25, 2, True)  # fmt: skip
    f = consultar(fichas.ficha_empresa, "norte", None, 25, 0)
    assert (f.empresa_id, f.demora_estimada_dias, f.tiene_cuenta_bancaria) == (cartera.norte.id, 12, True)
    assert [(c.cliente, c.relacion, c.plazo_pago_dias, c.pedidos) for c in f.clientes] == [
        ("Viejo", None, None, 1),
        ("Pérez Hermanos (El Trébol)", "TRABAJA", 21, 1),
        ("Gómez (Trebolar)", "TRABAJA", None, 0),
    ]
    assert "000111222" not in f.model_dump_json() and "secreto" not in f.model_dump_json()


def test_nombre_ambiguo_devuelve_candidatos_y_no_elige(consultar, cartera):
    with pytest.raises(ErrorDeUso) as e:
        consultar(fichas.ficha_cliente, "trébol", None)
    assert f"Pérez Hermanos (El Trébol) (id {cartera.perez.id})" in str(e.value)
    assert f"Gómez (Trebolar) (id {cartera.gomez.id})" in str(e.value)
    # Un nombre exacto gana aunque también sea parte de otro.
    assert consultar(fichas.ficha_cliente, "GOMEZ", None).cliente_id == cartera.gomez.id


@pytest.mark.parametrize(
    "nombre, id_, mensaje",
    [
        ("Peres Hermanos", None, "Parecidos: Pérez Hermanos"),
        ("zzzz", None, "No encontré cliente"),
        (None, 999, "No existe cliente con cliente_id 999"),
        (None, None, "Falta indicar cliente"),
        ("%", None, "No encontré"),
        ("'; DROP TABLE client; --", None, "No encontré"),
        ("x" * 201, None, "no sirve para buscar"),
    ],
)
def test_nombre_que_no_se_puede_resolver(consultar, cartera, nombre, id_, mensaje):
    with pytest.raises(ErrorDeUso, match=mensaje):
        consultar(fichas.ficha_cliente, nombre, id_)


# ---------------------------------------------------------------- catálogo


def excel(filas) -> bytes:
    from openpyxl import Workbook

    libro = Workbook()
    for fila in filas:
        libro.active.append(fila)
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


PLANILLA = [["Código", "Producto", "Precio", "Precio"], ["007", "Aceite de oliva", 1500.5, 1800],
            ["008", "Aceituna", 900, None], ["009", "Aceite girasol", 700.0, 1]]  # fmt: skip


@pytest.fixture
def subir(sesion):
    from backend.models import CompanyProductSheet

    def _subir(empresa, archivo, contenido, dias=0, url=None):
        sesion.add(CompanyProductSheet(company_id=empresa.id, filename=archivo, data=contenido,
                                       filepath=url, uploaded_at=hace(dias)))  # fmt: skip
        sesion.flush()

    return _subir


@pytest.mark.parametrize("tipo", ["xlsx", "csv"])
def test_catalogo_da_lo_mismo_que_la_app(consultar, cartera, subir, tipo):
    from backend.utils.company_products import parse_dynamic_table, read_dataframe_from_bytes

    if tipo == "xlsx":
        contenido = excel(PLANILLA)
    else:
        contenido = "\n".join(",".join("" if c is None else str(c) for c in f) for f in PLANILLA).encode()
    archivo = f"lista.{tipo}"
    subir(cartera.norte, "vieja.csv", b"a,b\n1,2", dias=9)
    subir(cartera.norte, archivo, contenido, dias=2, url="https://archivos.example.com/x")
    real = parse_dynamic_table(read_dataframe_from_bytes(archivo, contenido))
    r = consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert (r.archivo, r.subida, r.paginado.total) == (archivo, "2026-10-27", real.total_rows)
    # pandas numera los títulos repetidos con ".1" antes de que la app los vea; acá, "Precio (2)".
    assert r.columnas == ["Código", "Producto", "Precio", "Precio (2)"]
    assert real.columns == ["Código", "Producto", "Precio", "Precio.1"]
    assert r.filas == [list(fila.values()) for fila in real.rows]
    assert "example.com" not in r.model_dump_json()


def test_catalogo_filtra_y_pagina(consultar, cartera, subir):
    subir(cartera.norte, "l.xlsx", excel(PLANILLA))
    r = consultar(fichas.catalogo_empresa, None, cartera.norte.id, "ACEITE", 1, 0)
    assert ([f[0] for f in r.filas], r.paginado.total, r.paginado.siguiente) == (["007"], 2, 1)
    r = consultar(fichas.catalogo_empresa, None, cartera.norte.id, "ACEITE", 1, 1)
    assert ([f[0] for f in r.filas], r.paginado.hay_mas) == (["009"], False)


def test_csv_de_excel_en_windows(consultar, cartera, subir):
    subir(cartera.norte, "l.csv", "Artículo;Precio\nAzúcar;1.200,50\n".encode("cp1252"))
    r = consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert (r.columnas, r.filas) == (["Artículo", "Precio"], [["Azúcar", "1.200,50"]])


def test_catalogo_que_falta_o_solo_tiene_direccion(consultar, cartera, subir):
    r = consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert (r.hay_planilla, r.filas) == (False, []) and "no tiene planilla" in r.aviso
    subir(cartera.norte, "l.xlsx", None, url="https://archivos.example.com/x")
    r = consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert (r.hay_planilla, r.filas) == (True, []) and "no está en la base" in r.aviso
    assert "example.com" not in r.model_dump_json()


@pytest.mark.parametrize("archivo, contenido, mensaje", [
    ("l.xls", b"x", "volver a subirla"), ("l.xlsx", b"no es un excel", "no se pudo leer")])  # fmt: skip
def test_catalogo_ilegible(consultar, cartera, subir, archivo, contenido, mensaje):
    subir(cartera.norte, archivo, contenido)
    with pytest.raises(ErrorDeUso, match=mensaje):
        consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)


def documento(sesion, empresa, categoria="CATALOGO"):
    from backend.models import CompanyDocument

    sesion.add(CompanyDocument(company_id=empresa.id, category=categoria, filename="secreto.pdf", data=b"contenido",
                               filepath="https://archivos.example.com/secreto.pdf"))  # fmt: skip


@pytest.mark.parametrize("planilla, documentos, estado, tiene, dice", [
    pytest.param(None, 0, "no_hay", False, "ni catálogo", id="nada"),
    pytest.param(None, 2, "no_hay", True, "2 catálogos como documento", id="solo-documentos"),
    pytest.param(("l.csv", b"a,b\n1,2"), 0, "legible", True, "Las columnas son", id="planilla"),
    pytest.param(("l.csv", b"a,b\n1,2"), 1, "legible", True, "1 catálogo como documento", id="las-dos"),
    pytest.param(("l.csv", None), 0, "no_legible", True, "no está en la base", id="planilla-sin-contenido"),
    pytest.param(("l.csv", None), 1, "no_legible", True, "1 catálogo como documento", id="sin-contenido-y-documento"),
])  # fmt: skip
def test_que_catalogo_tiene_cada_empresa(consultar, sesion, cartera, subir, planilla, documentos, estado, tiene, dice):
    documento(sesion, cartera.sur, "CONSTANCIA")  # no cuenta
    for _ in range(documentos):
        documento(sesion, cartera.sur)
    if planilla:
        subir(cartera.sur, *planilla)
    [e] = consultar(fichas.buscar_empresas, "sur", False, 25, 0).empresas
    f = consultar(fichas.ficha_empresa, "sur", None, 25, 0)
    c = consultar(fichas.catalogo_empresa, "sur", None, None, 25, 0)
    for r in (e, f, c):
        assert (r.planilla, r.catalogos_en_documentos) == (estado, documentos)
        assert "secreto" not in r.model_dump_json() and "example.com" not in r.model_dump_json()
    assert (e.tiene_catalogo, f.tiene_catalogo) == (tiene, tiene)
    assert dice in c.aviso and ("como documento" in c.aviso) == bool(documentos)


@pytest.mark.parametrize("archivo", ["l.xls", "l.xlsx"])
def test_planilla_ilegible_con_catalogo_en_documentos(consultar, cartera, subir, archivo):
    subir(cartera.norte, archivo, b"no es un excel")
    with pytest.raises(ErrorDeUso, match="1 catálogo como documento") as e:
        consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert "secreto" not in str(e.value)
    # Sin abrirla solo se sabe por el formato y el tamaño.
    [resumen] = consultar(fichas.buscar_empresas, "norte", False, 25, 0).empresas
    assert resumen.planilla == ("no_legible" if archivo == "l.xls" else "legible")


def test_catalogo_enorme_no_se_descarga(consultar, cartera, subir, monkeypatch):
    monkeypatch.setattr(fichas, "MAX_BYTES", 10)
    subir(cartera.norte, "l.xlsx", excel(PLANILLA))
    r = consultar(fichas.catalogo_empresa, "norte", None, None, 25, 0)
    assert "demasiado grande" in r.aviso and r.planilla == "no_legible"


# ---------------------------------------------------------------- pedidos


def test_pedidos_filtros_orden_y_totales(pedidos, cargar, cartera):
    def comprar(cliente, empresa, dias, **k):
        return cargar.pedido(cliente, empresa, log={"fecha_compra": hace(dias)}, **k).id

    a = comprar(cartera.perez, cartera.norte, 30, precio_final=D("100"))
    b = comprar(cartera.perez, cartera.sur, 10)
    c = comprar(cartera.gomez, cartera.norte, 20, precio_final=D("50.25"))
    comprar(cartera.gomez, cartera.norte, 1, precio_final=D("999"), deleted_at=hace(0))

    def ids(**k):
        return [p.pedido_id for p in pedidos(**k).pedidos]

    assert ids() == [b, c, a]
    assert ids(cliente="perez hermanos") == [b, a]
    assert ids(empresa_id=cartera.norte.id) == [c, a]
    assert ids(cliente_id=cartera.perez.id, empresa="norte") == [a]
    assert ids(desde="2026-10-09", hasta="2026-10-19") == [b, c]
    assert todas(pedidos, "pedidos", limite=1) == pedidos().pedidos
    r = pedidos(limite=1)
    # Los totales son de todo el filtro, no de la página, y el que no tiene monto no vale cero.
    assert (r.totales.cantidad, r.totales.cantidad_sin_monto, r.totales.importe_ars) == (3, 1, "150.25")
    assert (r.pedidos[0].importe_ars, r.pedidos[0].importe_texto) == (None, "Sin monto cargado")
    assert "Sin monto cargado: 1." in r.aviso


def test_pedido_productos_y_entregas(pedidos, consultar, cargar, cartera):
    igual = cargar.pedido(
        cartera.perez, cartera.norte, descripcion="10 cajas\r\n\r\n5 bidones " + "x" * 400,
        log={"fecha_entrega_estimada": hace(3), "fecha_entrega_efectiva": hace(3)},
    )  # fmt: skip
    atrasado = cargar.pedido(cartera.perez, cartera.norte, log={"fecha_entrega_estimada": hace(3)})
    viaja = cargar.pedido(cartera.perez, cartera.norte, log={"fecha_entrega_estimada": hace(-3)})
    filas = {p.pedido_id: p for p in pedidos().pedidos}
    assert [filas[p.id].estado_entrega for p in (igual, atrasado, viaja)] == [
        "ENTREGADO", "ATRASADO", "EN_CAMINO"]  # fmt: skip
    p = filas[igual.id]
    assert (p.entrega_estimada, p.entrega_real, p.entrega_real_igual_a_estimada) == (
        "2026-10-26", "2026-10-26", True)  # fmt: skip
    assert not filas[atrasado.id].entrega_real_igual_a_estimada
    assert p.productos.startswith("10 cajas\n5 bidones") and "texto cortado" in p.productos
    assert "x" * 400 in consultar(mov.detalle_pedido, igual.id).pedido.productos
    assert filas[viaja.id].productos is None
    assert [p.pedido_id for p in pedidos(estado_entrega="en_camino").pedidos] == [viaja.id]


def test_detalle_pedido(consultar, sesion, cargar, cartera):
    from backend.models import CollectionPayment, OrderAttachment

    o = cargar.pedido(
        cartera.perez, cartera.norte, precio_final=D("1000"), plazo_pago_dias=10, tipo_comprobante="FACTURA",
        coll={"fecha_entrega_efectiva": hace(4)}, log={"fecha_entrega_estimada": hace(2)},
        pagos=[("PAYMENT", "1", True), ("DRAFT", "2", False), ("CREDIT_NOTE", "-100", False)],
    )  # fmt: skip
    sesion.add_all([
        CollectionPayment(order_id=o.id, kind="PAYMENT", method="E-CHEQ", amount=D("300"), due_date=hace(1),
                          attachment_url="https://archivos.example.com/x", notes="cheque 1",
                          created_at=datetime(2026, 10, 28, 1)),
        OrderAttachment(order_id=o.id, url="https://archivos.example.com/y"),
    ])  # fmt: skip
    r = consultar(mov.detalle_pedido, o.id)
    assert (r.plazo_origen, r.vencimiento_origen, r.pedido.vencimiento) == ("pedido", "calculado", "2026-11-04")
    assert (r.entrega_usada_para_vencimiento, r.entrega_usada_origen) == ("2026-10-25", "cobranza")
    assert (r.pagado_ars, r.saldo_ars, r.tiene_adjuntos, r.cantidad_pagos) == ("400.00", "600.00", True, 2)
    pago = next(p for p in r.pagos if p.tipo == "pago")
    # Cargado a la 01:00 UTC del 28: en Argentina todavía era el 27.
    assert (pago.fecha, pago.cargado, pago.forma, pago.monto_ars, pago.tiene_adjunto, pago.nota) == (
        "2026-10-28", "2026-10-27", "E-CHEQ", "300.00", True, "cheque 1")  # fmt: skip
    assert "example.com" not in r.model_dump_json()


def test_detalle_de_pedido_eliminado_o_inexistente(consultar, cargar, cartera):
    o = cargar.pedido(cartera.perez, cartera.norte, deleted_at=hace(1))
    for id_ in (o.id, 999):
        with pytest.raises(ErrorDeUso, match="No existe el pedido"):
            consultar(mov.detalle_pedido, id_)


# ---------------------------------------------------------------- deudas


def test_deudas_por_situacion(deudas, cargar, cartera):
    def deber(coll, **k):
        return cargar.pedido(cartera.perez, cartera.norte, coll=coll, **k).id

    vencida = deber(VENCIDA)
    hoy_vence = deber({"fecha_pago_estimada": hace(0)}, precio_final=D("80"))
    sin_fecha = deber({}, precio_final=D("5"))
    sin_marcar = deber(VENCIDA, precio_final=D("10"), pagos=[("PAYMENT", "10", False)])
    cobrada = deber({**VENCIDA, "fecha_cobro_efectiva": hace(1), "forma_pago_detalle": "TRANSFERENCIA"},
                    precio_final=D("70"), pagos=[("PAYMENT", "40", False)])  # fmt: skip
    deber(VENCIDA, deleted_at=hace(1))

    def ids(situacion, **k):
        return [d.pedido_id for d in deudas(situacion=situacion, **k).deudas]

    assert ids("abiertas") == [vencida, hoy_vence, sin_fecha]
    assert ids("vencidas") == [vencida]
    assert ids("pendientes") == [hoy_vence, sin_fecha]
    assert ids("pagadas_sin_marcar") == [sin_marcar]
    assert ids("cobradas") == ids("cobradas", cobro_desde="2026-10-28", cobro_hasta="2026-10-28") == [cobrada]
    assert ids("cobradas", cobro_hasta="2026-10-27") == []
    assert ids("abiertas", vence_desde="2026-10-20") == [hoy_vence]

    r = deudas()
    assert (r.totales.cantidad, r.totales.cantidad_sin_monto, r.totales.saldo_ars) == (3, 1, "85.00")
    assert "no listadas: 1 (situacion=pagadas_sin_marcar)" in r.aviso
    assert "Sin fecha de vencimiento, porque no hay entrega cargada: 1." in r.aviso
    d = r.deudas[0]
    assert (d.monto_cargado, d.monto_ars, d.saldo_ars, d.saldo_texto, d.dias_vencida) == (
        False, None, None, "Sin monto cargado", 10)  # fmt: skip
    [c] = deudas(situacion="cobradas").deudas
    assert (c.estado, c.saldo_ars, c.pagado_ars, c.fecha_cobro, c.forma_cobro, c.dias_vencida) == (
        "COBRADO", "0.00", "40.00", "2026-10-28", "TRANSFERENCIA", 0)  # fmt: skip


@pytest.mark.parametrize("semilla", [1, 2])
def test_estados_vencimientos_y_saldos_iguales_a_los_de_la_app(cluster, sesion, cargar, deudas, semilla):
    from backend.models import Collection, vencimiento_efectivo_de
    from backend.models import estado_cobranza_de as estado_app

    sembrar_al_azar(cargar, semilla)
    for hoy in (HOY, HOY + timedelta(days=9)):
        mias = {
            d.pedido_id: d
            for s in ("abiertas", "pagadas_sin_marcar", "cobradas")
            for d in todas(deudas, "deudas", situacion=s, hoy=hoy)
        }
        app = [c for c in sesion.query(Collection) if c.order.deleted_at is None]
        estados = set()
        for c in app:
            v = vencimiento_efectivo_de(c)
            mia = mias[c.order_id]
            assert (mia.estado, mia.vencimiento) == (estado_app(c, hoy), v and v.date().isoformat())
            estados.add(mia.estado)
        assert estados == {"COBRADO", "ATRASADO", "A_COBRAR", "EN_CAMINO"}
        # Las vencidas y su total coinciden con reporte_del_dia.
        r, v = reporte(cluster, sesion, hoy).vencidas, deudas(situacion="vencidas", hoy=hoy).totales
        assert (v.cantidad, v.cantidad_sin_monto, v.saldo_ars) == (r.cantidad, r.cantidad_sin_monto, r.total_ars)
        assert r.cantidad > 0


# ---------------------------------------------------------------- calendario


@pytest.mark.parametrize("semilla", [1, 2])
def test_calendario_igual_al_de_la_app(sesion, app, cargar, agenda, monkeypatch, semilla):
    from backend.models import Client, ClientBirthday
    from backend.views import main

    sembrar_al_azar(cargar, semilla)
    azar = random.Random(semilla)
    for c in sesion.query(Client).limit(30):
        sesion.add(ClientBirthday(client_id=c.id, nombre=f"Persona {c.id}",
                                  fecha=date(1980, 1, 1) + timedelta(days=azar.randrange(366))))  # fmt: skip
    sesion.commit()
    monkeypatch.setattr(main, "_has_global_access", lambda: True)
    monkeypatch.setattr(main, "hoy_negocio", lambda: HOY)

    desde, hasta = date(2026, 10, 1), date(2027, 2, 28)
    fin = hasta + timedelta(days=1)  # la app no incluye el último día del rango
    with app.test_request_context(f"/api/calendario/events?start={desde}&end={fin}"):
        real = main.api_calendario_events().get_json()
    mios = todas(agenda, "eventos", desde=desde.isoformat(), hasta=hasta.isoformat())
    esperado = sorted(
        (e["start"], e["extendedProps"]["tipo"], e["extendedProps"]["estado"] or "",
         e["extendedProps"]["diasAtraso"], int(e["id"].split("-")[1]) if e["id"][0] != "B" else 0)
        for e in real
    )  # fmt: skip
    assert sorted((e.fecha, e.tipo, e.estado_cobranza or "", e.dias_atraso, e.pedido_id or 0)
                  for e in mios) == esperado  # fmt: skip
    assert {e.tipo for e in mios} == {"entrega", "cobranza", "cumpleanos"}


def test_calendario_periodo_filtros_y_29_de_febrero(agenda, sesion, cargar, cartera):
    from backend.models import ClientBirthday

    sesion.add(ClientBirthday(client_id=cartera.gomez.id, nombre="Bis", fecha=date(1984, 2, 29)))
    cargar.pedido(cartera.perez, cartera.sur, coll={"fecha_pago_estimada": hace(-30)})
    cargar.pedido(cartera.perez, cartera.sur, coll={"fecha_pago_estimada": hace(-31)})
    r = agenda()
    assert (r.desde, r.hasta) == ("2026-10-29", "2026-11-28")
    assert r.cantidad_por_tipo == {"entrega": 0, "cobranza": 1, "cumpleanos": 1}
    assert [e.fecha for e in r.eventos] == ["2026-11-03", "2026-11-28"]
    assert r.eventos[0].titulo == "Cumpleaños: Ana (Compras) - Pérez Hermanos (El Trébol)"
    assert [e.tipo for e in agenda(tipo="cobranza").eventos] == ["cobranza"]
    assert agenda(cliente="gomez").eventos == []
    assert [e.tipo for e in agenda(empresa="norte").eventos] == ["cumpleanos"]
    assert agenda(cliente="gomez", desde="2027-02-01", hasta="2027-03-31").eventos == []
    assert len(agenda(cliente="gomez", desde="2028-02-01", hasta="2028-03-31").eventos) == 1


# ---------------------------------------------------------------- clientes sin compras


@pytest.mark.parametrize(
    "hoy, ultima, tramo",
    [
        (date(2026, 10, 29), date(2026, 9, 30), None),
        (date(2026, 10, 29), date(2026, 9, 29), "1_a_2_meses"),
        (date(2026, 10, 29), date(2026, 8, 30), "1_a_2_meses"),
        (date(2026, 10, 29), date(2026, 8, 29), "2_a_3_meses"),
        (date(2026, 10, 29), date(2026, 7, 30), "2_a_3_meses"),
        (date(2026, 10, 29), date(2026, 7, 29), "3_meses_o_mas"),
        (date(2026, 3, 31), date(2026, 3, 1), None),
        (date(2026, 3, 31), date(2026, 2, 28), "1_a_2_meses"),
        (date(2026, 1, 15), date(2025, 12, 15), "1_a_2_meses"),
        (date(2026, 10, 29), date(2026, 11, 5), None),
    ],
)
def test_bordes_de_los_tramos(hoy, ultima, tramo):
    assert mov.tramo_de(ultima, hoy) == tramo


def test_clientes_sin_compras(inactivos, cargar, cartera):
    def comprar(cliente, empresa, dias, **k):
        cargar.pedido(cliente, empresa, log={"fecha_compra": hace(dias)}, **k)

    cerrada = cargar.empresa("Cerrada", archivada=True)
    reciente = cargar.cliente("Reciente")
    solo_cerrada = cargar.cliente("Solo cerrada")
    comprar(cartera.perez, cartera.norte, 100)
    comprar(cartera.perez, cartera.sur, 40)
    comprar(cartera.perez, cartera.sur, 5, deleted_at=hace(1))
    comprar(cartera.viejo, cartera.sur, 200)
    comprar(reciente, cartera.norte, 200)
    comprar(reciente, cerrada, 3)
    comprar(solo_cerrada, cerrada, 70)

    r = inactivos()
    assert [(f.cliente, f.tramo, f.dias_sin_comprar, f.empresas) for f in r.sin_comprar] == [
        ("Pérez Hermanos (El Trébol)", "1_a_2_meses", 40, ["Aceites del Sur"]),
        ("Solo cerrada", "2_a_3_meses", 70, ["Cerrada"]),
    ]
    assert r.cantidad_por_tramo == {"1_a_2_meses": 1, "2_a_3_meses": 1, "3_meses_o_mas": 0, "nunca": 1}
    assert (r.nunca_compraron, r.paginado.total) == ([], 2)
    r = inactivos(tramo="nunca")
    assert ([n.cliente for n in r.nunca_compraron], r.sin_comprar) == (["Gómez (Trebolar)"], [])
    assert inactivos(tramo="3_meses_o_mas").sin_comprar == []

    # Por empresa: cada par por separado, sin empresas archivadas.
    r = inactivos(agrupar_por="cliente_y_empresa")
    assert [(f.cliente, f.dias_sin_comprar, f.empresas) for f in r.sin_comprar] == [
        ("Pérez Hermanos (El Trébol)", 40, ["Aceites del Sur"]),
        ("Pérez Hermanos (El Trébol)", 100, ["Ñandú Sociedad Anónima (Norte)"]),
        ("Reciente", 200, ["Ñandú Sociedad Anónima (Norte)"]),
    ]
    assert r.cantidad_por_tramo["nunca"] == 1
    r = inactivos(empresa="norte", tramo="nunca")
    assert [n.cliente for n in r.nunca_compraron] == ["Gómez (Trebolar)"]


# ---------------------------------------------------------------- parámetros y tamaño


@pytest.mark.parametrize(
    "extra, mensaje",
    [
        ({"limite": 0}, "limite tiene que estar entre 1 y 100"),
        ({"limite": 101}, "limite tiene que estar"),
        ({"desde_fila": -1}, "desde_fila"),
        ({"situacion": "todas"}, "Opciones: abiertas"),
        ({"vence_desde": "31/12/2026"}, "AAAA-MM-DD"),
        ({"vence_hasta": "2026-02-30"}, "fecha real"),
        ({"vence_desde": "2026-02-02", "vence_hasta": "2026-02-01"}, "no puede ser posterior"),
        ({"cobro_desde": "2026-02-02"}, "solo sirven con situacion=cobradas"),
    ],
)
def test_parametros_invalidos(deudas, extra, mensaje):
    with pytest.raises(ErrorDeUso, match=mensaje):
        deudas(**extra)


def test_calendario_de_mas_de_un_anio(agenda):
    with pytest.raises(ErrorDeUso, match="no puede pasar de 366"):
        agenda(desde="2026-01-01", hasta="2027-01-02")


def test_pedir_mas_alla_del_final(deudas, cargar, cartera):
    cargar.pedido(cartera.perez, cartera.norte, coll=VENCIDA)
    p = deudas(desde_fila=50).paginado
    assert (p.total, p.devueltas, p.hay_mas, p.siguiente) == (1, 0, False, None)


def test_una_pagina_larga_se_corta_y_se_puede_seguir(pedidos, cargar, cartera):
    ids = [cargar.pedido(cartera.perez, cartera.norte, descripcion="ñ" * 5000, nota="n" * 5000).id
           for _ in range(90)]  # fmt: skip
    r = pedidos()
    assert r.paginado.devueltas < 90 and r.paginado.hay_mas
    assert len(r.model_dump_json()) < PRESUPUESTO + 5_000
    assert sorted(p.pedido_id for p in todas(pedidos, "pedidos")) == ids


def test_normalizar():
    assert normalizar("  ÑANDÚ   Güemes\u202e ") == "nandu guemes"


# ---------------------------------------------------------------- permisos e instalación

COLUMNAS = {
    "cliente": "cliente_id razon_social fantasia archivado cuit telefono mail provincia "
    "direccion_principal forma_pago_habitual fecha_incorporacion transporte_recomendado "
    "transporte_contacto entrega_horario entrega_contacto entrega_telefono",
    "cliente_contacto": "contacto_id cliente_id nombre puesto cumple_mes cumple_dia",
    "cliente_documento": "cliente_id categoria subido",
    "cliente_empresa": "cliente_id empresa_id relacion comprobante descuento plazo_pago_dias",
    "cliente_lugar_entrega": "cliente_id nombre provincia nota horario contacto telefono",
    "cliente_sucursal": "cliente_id nombre",
    "deuda_abierta": "pedido_id razon_social fantasia empresa marca vencimiento saldo pagada_sin_registrar",
    "dia_compra": "cliente_id empresa_id razon_social fantasia empresa marca dia",
    "empresa": "empresa_id empresa marca archivada cuit mail_pedido mail_pago demora_estimada_dias "
    "plazo_pago_dias plazo_usual forma_pago pedido_estandar_recomendado nota_pedido notas "
    "tiene_cuenta_bancaria",
    "empresa_catalogo": "empresa_id archivo subido bytes contenido",
    "empresa_catalogo_documento": "documento_id empresa_id tipo subido bytes contenido",
    "empresa_documento": "empresa_id categoria subido",
    "pago": "pago_id pedido_id es_nota_credito forma monto fecha cargado nota tiene_adjunto",
    "pedido": "pedido_id cliente_id razon_social fantasia cliente_archivado empresa_id empresa marca "
    "empresa_archivada sucursal fecha_pedido entrega_estimada entrega_real entrega_para_vencimiento "
    "entrega_origen demora_estimada_dias plazo_pago_dias plazo_origen vencimiento vencimiento_cargado "
    "tiene_cobranza fecha_cobro forma_cobro forma_pago comprobante descripcion nota adjuntos importe "
    "pagado saldo pagada_sin_registrar",
}


def test_las_vistas_solo_exponen_lo_necesario(cluster):
    with psycopg.connect(cluster.url_lector) as conn:
        filas = conn.execute(
            "SELECT table_name, string_agg(column_name, ' ' ORDER BY ordinal_position) "
            "FROM information_schema.columns "
            "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') GROUP BY 1"
        ).fetchall()
    assert dict(filas) == COLUMNAS


def test_mcp_reader_no_lee_tablas_ni_escribe_en_ninguna_vista(cluster):
    with psycopg.connect(cluster.url_lector, autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = off")
        tablas = [t for (t,) in conn.execute("SELECT relname FROM pg_class WHERE relkind = 'r' "
                                             "AND relnamespace = 'public'::regnamespace")]  # fmt: skip
        assert {"app_user", "client", "company_product_sheet", "order_attachment"} <= set(tablas)
        for tabla in tablas:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f'SELECT 1 FROM public."{tabla}"')
        for vista in COLUMNAS:
            conn.execute(f"SELECT * FROM mcp.{vista} LIMIT 1")
            with pytest.raises((psycopg.errors.InsufficientPrivilege,
                                psycopg.errors.ObjectNotInPrerequisiteState)):  # fmt: skip
                conn.execute(f"DELETE FROM mcp.{vista}")


def test_la_conexion_es_de_solo_lectura_y_con_limite_de_tiempo(cluster, monkeypatch):
    import datos

    monkeypatch.setattr(datos, "TIMEOUT_CONSULTA_MS", 100)
    with conectar(cluster.url_lector) as conn:
        assert conn.execute("SHOW transaction_read_only").fetchone() == {"transaction_read_only": "on"}
        with pytest.raises(psycopg.errors.QueryCanceled):
            conn.execute("SELECT pg_sleep(5)")
        conn.rollback()


def test_llamadas_simultaneas_no_agotan_las_conexiones_del_rol(cluster):
    fallas = []

    def usar():
        try:
            with conectar(cluster.url_lector) as conn:
                conn.execute("SELECT 1")
                time.sleep(0.1)
        except psycopg.Error as e:
            fallas.append(e)

    hilos = [threading.Thread(target=usar) for _ in range(12)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert fallas == []


def _vistas(cluster):
    with cluster.conectar() as conn:
        return {v for (v,) in conn.execute("SELECT viewname FROM pg_views WHERE schemaname = 'mcp'")}


def _sirve_la_clave(cluster):
    with psycopg.connect(cluster.url_lector) as conn:
        return conn.execute("SELECT count(*) FROM mcp.deuda_abierta").fetchone()[0] >= 0


def _instalar_anterior(cluster, carpeta):
    r = subprocess.run(["git", "-C", CARPETA.parent, "show", f"{VERSION_ANTERIOR}:mcp_prueba/sql/01_mcp_reader.sql"],
                       capture_output=True, text=True)  # fmt: skip
    if r.returncode:
        pytest.skip(f"no está el commit {VERSION_ANTERIOR}")
    archivo = carpeta / "anterior.sql"
    archivo.write_text(r.stdout)
    r = cluster.correr_sql(archivo)
    assert r.returncode == 0, r.stderr


def test_actualizar_desde_la_version_anterior_conserva_la_clave(cluster, tmp_path):
    """Lo que va a pasar en producción: rol con contraseña y dos vistas, y de ahí a la versión nueva."""
    try:
        assert cluster.correr_sql("99_rollback.sql").returncode == 0
        _instalar_anterior(cluster, tmp_path)
        with cluster.conectar() as conn:
            conn.execute(f"ALTER ROLE mcp_reader PASSWORD '{cluster.clave_lector}'")
        assert _vistas(cluster) == {"deuda_abierta", "dia_compra"}
        for _ in range(2):  # idempotente
            r = cluster.correr_sql("01_mcp_reader.sql")
            assert r.returncode == 0, r.stderr
            assert _vistas(cluster) == set(COLUMNAS)
            assert _sirve_la_clave(cluster)
        # Vuelta atrás parcial: queda como la versión anterior, con la misma contraseña.
        for _ in range(2):
            r = cluster.correr_sql("98_volver_a_reporte.sql")
            assert r.returncode == 0, r.stderr
            assert _vistas(cluster) == {"deuda_abierta", "dia_compra"}
            assert _sirve_la_clave(cluster)
        _instalar_anterior(cluster, tmp_path)
    finally:
        cluster.instalar()


def test_si_falta_una_vista_el_error_no_dice_nada_interno(cluster, sesion, monkeypatch):
    import herramientas
    from mcp.server.mcpserver.exceptions import ToolError

    monkeypatch.setenv(herramientas.VARIABLE_BASE, cluster.url_lector)
    try:
        assert cluster.correr_sql("98_volver_a_reporte.sql").returncode == 0
        with pytest.raises(ToolError) as e:
            herramientas.responder("ficha_cliente", fichas.ficha_cliente, "x", None)
        assert str(e.value) == herramientas.ERROR_CONSULTA
    finally:
        cluster.instalar()
