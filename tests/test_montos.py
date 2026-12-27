"""Importes que llegan al servidor: el parser unico y lo que cada endpoint hace con el vacio.

Los tests con base se saltean sin SIRIO_TEST_DATABASE_URL.
"""
import io

import pytest

from .base_ver_tabla import crear_app, sembrar
from .base_descartable import cliente_logueado

XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.mark.parametrize("crudo,valor", [
    ("0", 0), ("0.50", 0.5), ("0,50", 0.5), ("99.90", 99.9), ("99,9", 99.9), ("999", 999), ("1000", 1000),
    ("3040", 3040), ("3040.00", 3040), ("3.040,00", 3040), ("12500,50", 12500.5), ("1250000.50", 1250000.5),
    ("1.250.000,50", 1250000.5), ("1.250.000", 1250000), ("$ 1.250.000,50", 1250000.5), ("9999999999.99", 9999999999.99),
    ("", None), ("   ", None), (None, None),
])
def test_parse_monto(crudo, valor):
    from backend.utils.montos import parse_monto
    assert parse_monto(crudo) == valor


@pytest.mark.parametrize("crudo", [
    "3.040", "1.234", "1,234", "1,234.56", "1.23.456", "12.5000", "1234.567", "-5", "abc", "12abc", "nan", "inf", "1e5",
    ".5", "5.", ",", "10000000000", "٣",
])
def test_parse_monto_rechaza(crudo):
    from backend.utils.montos import MontoInvalido, parse_monto
    with pytest.raises(MontoInvalido, match="no es válido"):
        parse_monto(crudo)


def test_parse_monto_con_signo():
    from backend.utils.montos import MontoInvalido, parse_monto
    assert parse_monto("-1.250,50", con_signo=True) == -1250.5
    with pytest.raises(MontoInvalido):
        parse_monto("--5", con_signo=True)


@pytest.fixture(scope="module")
def app_db():
    return crear_app()


@pytest.fixture
def ids(app_db):
    app, db = app_db
    with app.app_context():
        return sembrar(db)


@pytest.fixture
def http(app_db, ids):
    return cliente_logueado(app_db[0], ids.admin)


def precios(app_db, oid):
    """(pedido, logistica, cobranza)"""
    from backend.models import Order
    app, db = app_db
    with app.app_context():
        o = db.session.get(Order, oid)
        r = tuple(None if v is None else float(v) for v in (o.precio_final, o.logistics.precio, o.collection.monto))
        db.session.remove()
        return r


def dejar_precios(app_db, oid, pedido, logistica, cobranza):
    from backend.models import Order
    app, db = app_db
    with app.app_context():
        o = db.session.get(Order, oid)
        o.precio_final, o.logistics.precio, o.collection.monto = pedido, logistica, cobranza
        db.session.commit()
        db.session.remove()


ENDPOINTS = [("/historial/{}/update", "monto"), ("/cobranzas/{}/update", "monto"), ("/status/{}/update", "precio"),
             ("/pedidos/{}/edit", "precio_final")]


@pytest.mark.parametrize("url,campo", ENDPOINTS)
class TestEndpoints:
    @pytest.mark.parametrize("crudo", ["3.040", "abc", "-5"])
    def test_invalido_no_guarda_y_avisa(self, app_db, http, ids, url, campo, crudo):
        antes = precios(app_db, ids.guardada)
        r = http.post(url.format(ids.guardada), data={campo: crudo}, headers=XHR)
        assert (r.status_code, r.json["ok"]) == (400, False)
        assert "no es válido" in r.json["error"]
        pagina = http.post(url.format(ids.guardada), data={campo: crudo})
        assert pagina.status_code == 400 and "no es válido" in pagina.get_data(as_text=True)
        assert precios(app_db, ids.guardada) == antes

    def test_ausente_no_toca(self, app_db, http, ids, url, campo):
        dejar_precios(app_db, ids.guardada, 10.5, 20.5, 30.5)
        assert http.post(url.format(ids.guardada), data={"nota": "x"}, headers=XHR).status_code < 400
        assert precios(app_db, ids.guardada) == (10.5, 20.5, 30.5)

    def test_guarda_en_los_tres(self, app_db, http, ids, url, campo):
        assert http.post(url.format(ids.guardada), data={campo: "12500,50"}, headers=XHR).status_code < 400
        assert precios(app_db, ids.guardada) == (12500.5,) * 3


@pytest.mark.parametrize("url,campo,antes", [
    ("/cobranzas/{}/update", "monto", (500.25, 500.25, None)), ("/status/{}/update", "precio", (500.25, None, 500.25))])
def test_vacio_sobre_vacio_no_borra_los_otros_precios(app_db, http, ids, url, campo, antes):
    dejar_precios(app_db, ids.parcial, *antes)
    assert http.post(url.format(ids.parcial), data={campo: ""}, headers=XHR).json["ok"]
    assert precios(app_db, ids.parcial) == antes


@pytest.mark.parametrize("url,campo", ENDPOINTS[1:3])
def test_borrar_a_proposito_sigue_funcionando(app_db, http, ids, url, campo):
    assert http.post(url.format(ids.guardada), data={campo: ""}, headers=XHR).json["ok"]
    assert precios(app_db, ids.guardada) == (None, None, None)


def test_borrador_de_pedido(app_db, http, ids):
    base = {"client_id": ids.uno, "company_id": ids.emp_a}
    json = {"Accept": "application/json"}
    assert http.post("/api/pedidos/drafts", data={**base, "precio_final": "12500.50"}, headers=json).status_code == 200
    r = http.post("/api/pedidos/drafts", data={**base, "precio_final": "3.040"}, headers=json)
    assert r.status_code == 400 and "no es válido" in r.json["error"]
    assert [float(d["precio_final"]) for d in http.get("/api/pedidos/drafts", headers=json).json] == [12500.5]


CAMPOS_COBRANZA = ["order_monto", "nc_amount", "ret_amount", "row_amount", "pm_efectivo_amount", "pm_cheque_terceros_amount"]


@pytest.mark.parametrize("campo", CAMPOS_COBRANZA)
@pytest.mark.parametrize("extra", [{}, {"draft": "1"}])
def test_cobranza_nueva_con_un_importe_invalido_no_guarda_nada(app_db, http, ids, campo, extra):
    from backend.models import CollectionPayment
    app, db = app_db
    antes = precios(app_db, ids.guardada)
    r = http.post("/cobranzas/nueva", data={
        "client_id": ids.uno, "company_id": ids.emp_a, "order_id": ids.guardada, "pm_transferencia_amount": "100.00",
        "pm_transferencia_date": "2026-12-01", campo: "3.040", **extra}, headers=XHR)
    assert r.status_code == 400 and "no es válido" in r.json["error"]
    with app.app_context():
        assert CollectionPayment.query.filter_by(order_id=ids.guardada).count() == 0
        db.session.remove()
    assert precios(app_db, ids.guardada) == antes
