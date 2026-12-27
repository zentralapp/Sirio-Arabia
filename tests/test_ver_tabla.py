"""Tabla de cobranzas atrasadas del boton "Ver" de /clientes y /empresas."""
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

from .base_ver_tabla import XSS, crear_app, sembrar


@pytest.fixture(scope="module")
def app_db():
    return crear_app()


@pytest.fixture
def ids(app_db):
    app, db = app_db
    with app.app_context():
        return sembrar(db)


@pytest.fixture
def entrar(app_db):
    app, _ = app_db

    def _entrar(user_id):
        http = app.test_client()
        with http.session_transaction() as sesion:
            sesion.update(_user_id=str(user_id), _fresh=True)
        return http
    return _entrar


@pytest.fixture
def cobranza(app_db):
    """Lee la cobranza de un pedido en una sesion nueva."""
    app, db = app_db

    def _leer(order_id):
        from backend.models import Collection
        with app.app_context():
            c = Collection.query.filter_by(order_id=order_id).one()
            db.session.expunge(c)
            db.session.remove()
            return c
    return _leer


def tabla(http, tipo, id_):
    r = http.get(f"/{tipo}/{id_}/cobranzas_atrasadas")
    assert r.status_code == 200
    return r.json


def pedidos(json):
    return [int(x) for x in re.findall(r'<tr class="js-atr-fila"\s+data-order-id="(\d+)"', json["html"])]


def fila(json, order_id):
    return re.search(rf'<tr class="js-atr-fila"\s+data-order-id="{order_id}".*?</tr>', json["html"], re.S).group(0)


def total_boton(http, pantalla, panel):
    html = http.get(f"/{pantalla}").text
    return int(re.search(rf'data-panel="{panel}".*?js-ver-total">(\d+)<', html, re.S).group(1))


def test_mismos_items_que_el_panel_anterior_y_que_el_boton(ids, entrar):
    http = entrar(ids.ana)
    json = tabla(http, "clientes", ids.uno)
    assert pedidos(json) == ids.visibles  # de la mas atrasada a la menos
    assert json["count"] == total_boton(http, "clientes", f"cobAtr-cliente-{ids.uno}") == 6


@pytest.mark.parametrize("quien, en_a, en_b", [("ana", 4, 3), ("beto", 2, 0), ("admin", 6, 3)])
def test_empresas_muestra_solo_lo_del_vendedor(ids, entrar, quien, en_a, en_b):
    http = entrar(getattr(ids, quien))
    for empresa, esperado in ((ids.emp_a, en_a), (ids.emp_b, en_b)):
        json = tabla(http, "empresas", empresa)
        assert json["count"] == len(pedidos(json)) == esperado
        assert total_boton(http, "empresas", f"cobAtr-empresa-{empresa}") == esperado


def test_otro_vendedor_no_accede(ids, entrar):
    beto = entrar(ids.beto)
    assert beto.get(f"/clientes/{ids.uno}/cobranzas_atrasadas").status_code == 403
    for accion in ("update", "cobrar"):
        assert beto.post(f"/cobranzas/{ids.guardada}/{accion}", data={}).status_code == 403
    assert ids.de_beto_en_uno not in pedidos(tabla(entrar(ids.ana), "clientes", ids.uno))
    assert ids.de_beto_en_uno in pedidos(tabla(entrar(ids.admin), "clientes", ids.uno))


def test_pide_login_permiso_y_que_exista(ids, entrar, app_db):
    from backend.views.main import _endpoint_to_module

    urls = (f"/clientes/{ids.uno}/cobranzas_atrasadas", f"/empresas/{ids.emp_a}/cobranzas_atrasadas")
    for url in urls:
        assert "/login" in app_db[0].test_client().get(url).location
        assert entrar(ids.sin_permiso).get(url).status_code == 403
    assert entrar(ids.admin).get("/clientes/9999/cobranzas_atrasadas").status_code == 404
    assert entrar(ids.admin).get("/empresas/9999/cobranzas_atrasadas").status_code == 404
    assert _endpoint_to_module("main.clientes_cobranzas_atrasadas") == "clientes"
    assert _endpoint_to_module("main.empresas_cobranzas_atrasadas") == "empresas"


def test_columnas_badges_y_escape(ids, entrar):
    http = entrar(ids.ana)
    json = tabla(http, "clientes", ids.uno)
    assert re.findall(r"<th [^>]*>(.*?)</th>", json["html"]) == [
        "Cliente", "Empresa", "Vencimiento", "Días", "Cobro efectivo", "Status", "Acciones"]
    assert "Atraso 45 día(s)" in fila(json, ids.guardada)
    assert "Atraso 10 día(s)" in fila(json, ids.calculada)
    assert [oid for oid in pedidos(json) if "PARCIAL" in fila(json, oid)] == [ids.parcial]
    raro = tabla(http, "clientes", ids.raro)["html"]
    assert XSS not in raro and "&lt;img" in raro
    assert XSS not in http.get("/clientes").text


def test_vencimiento_calculado_se_muestra_pero_no_se_persiste(ids, entrar, cobranza):
    from backend.models import hoy_negocio

    http = entrar(ids.ana)
    calculado = (hoy_negocio() - timedelta(days=10)).isoformat()
    html = fila(tabla(http, "clientes", ids.uno), ids.calculada)
    assert f'value="{calculado}" data-guardado="{calculado}"' in html
    assert "js-atr-calculado d-none" not in " ".join(html.split())

    r = http.post(f"/cobranzas/{ids.calculada}/update", data={"monto": "500.25", "forma_pago": "E-CHEQ"},
                  headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.json["ok"]
    c = cobranza(ids.calculada)
    assert (float(c.monto), c.forma_pago_detalle, c.fecha_pago_estimada) == (500.25, "E-CHEQ", None)


def test_cambiar_vencimiento_a_futuro_la_saca_de_la_lista(ids, entrar, cobranza):
    http = entrar(ids.ana)
    r = http.post(f"/cobranzas/{ids.guardada}/update", data={"pago_estimado": "2099-01-15"})
    assert r.status_code == 302
    c = cobranza(ids.guardada)
    assert c.fecha_pago_estimada == datetime(2099, 1, 15)
    assert float(c.monto) == 1250000.50  # lo que no se manda no se toca
    assert ids.guardada not in pedidos(tabla(http, "clientes", ids.uno))


def test_cobrado(ids, entrar, cobranza):
    http = entrar(ids.ana)
    xhr = {"X-Requested-With": "XMLHttpRequest"}
    r = http.post(f"/cobranzas/{ids.sin_entrega}/cobrar", headers=xhr)
    assert (r.status_code, r.json["error"]) == (400, "NO_ENTREGADO")
    assert http.post(f"/cobranzas/{ids.guardada}/cobrar", headers=xhr).json["ok"]
    assert cobranza(ids.guardada).fecha_cobro_efectiva
    json = tabla(http, "clientes", ids.uno)
    assert ids.guardada not in pedidos(json) and json["count"] == 5


@pytest.mark.parametrize("url, extra", [("/clientes/alertas/visto", {}), ("/clientes/alertas/snooze", {"days": 7})])
def test_visto_y_posponer(ids, entrar, url, extra):
    http = entrar(ids.ana)
    datos = {"client_id": ids.uno, "order_id": ids.guardada, "kind": "COBRANZA_ATRASADA", **extra}
    assert http.post(url, data=datos).json["ok"]
    assert ids.guardada not in pedidos(tabla(http, "clientes", ids.uno))
    assert total_boton(http, "clientes", f"cobAtr-cliente-{ids.uno}") == 5


def test_la_tabla_no_suma_consultas_por_fila(ids, entrar, app_db):
    """Lo que agrega la tabla sobre el calculo de alertas es fijo: cobranzas + parciales."""
    app, db = app_db
    vistas = []
    with app.app_context():
        motor = db.engine

    def anotar(conn, cur, sql, *_):
        vistas.append(sql)
    event.listen(motor, "before_cursor_execute", anotar)
    try:
        tabla(entrar(ids.ana), "clientes", ids.uno)
    finally:
        event.remove(motor, "before_cursor_execute", anotar)
    # La segunda consulta de cobranzas es la de la tabla; despues solo queda una.
    ultima = max(i for i, sql in enumerate(vistas) if "FROM collection JOIN" in sql or "FROM collection LEFT" in sql)
    assert len(vistas) - ultima - 1 <= 1, vistas[ultima + 1:]
