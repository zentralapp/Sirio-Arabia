"""El vencimiento que precarga y guarda "Nueva cobranza" es el de la fuente única de models.py.

Entrega (real, o si no la estimada) + plazo (pedido, o empresa, o 30). Se entra por
las rutas reales. Base descartable: ver base_descartable.py.
"""
import json
import re
from datetime import datetime

import pytest

from tests.base_descartable import cliente_logueado, crear_app, vaciar

COMPRA = datetime(2026, 6, 1)
ESTIMADA = datetime(2026, 7, 10)
REAL = datetime(2026, 7, 20)
SIN_PLAZO = object()


@pytest.fixture(scope="module")
def app_y_db():
    return crear_app()


@pytest.fixture
def mundo(app_y_db):
    return Mundo(*app_y_db)


class Mundo:
    def __init__(self, app, db):
        from backend.models import AppUser, Client

        self.app, self.db = app, db
        with app.app_context():
            vaciar(db)
            admin = AppUser(username="JEFE", password_hash="x", is_admin=True)
            cliente = Client(apellido="Ficticio", nombre="Uno")
            db.session.add_all([admin, cliente])
            db.session.commit()
            self.cliente_id = cliente.id
            self.http = cliente_logueado(app, admin.id)

    def pedido(self, plazo=None, plazo_empresa=None, estimada=None, real=None, real_cobranza=None,
               guardado=None, con_cobranza=True):
        from backend.models import Collection, Company, LogisticsStatus, Order

        with self.app.app_context():
            empresa = Company(nombre="Empresa Inventada", plazo_pago_promedio_dias=plazo_empresa)
            self.db.session.add(empresa)
            self.db.session.flush()
            pedido = Order(client_id=self.cliente_id, company_id=empresa.id, precio_final=1000,
                           plazo_pago_dias=plazo, created_at=COMPRA)
            self.db.session.add(pedido)
            self.db.session.flush()
            self.db.session.add(LogisticsStatus(order_id=pedido.id, fecha_compra=COMPRA, precio=1000,
                                                fecha_entrega_estimada=estimada, fecha_entrega_efectiva=real))
            if con_cobranza:
                self.db.session.add(Collection(order_id=pedido.id, monto=1000, fecha_pago_estimada=guardado,
                                               fecha_entrega_efectiva=real_cobranza))
            self.db.session.commit()
            self.empresa_id = empresa.id
            return pedido.id

    def precarga(self, order_id):
        resp = self.http.get("/api/cobranzas/pedidos_pendientes"
                             f"?client_id={self.cliente_id}&company_id={self.empresa_id}")
        assert resp.status_code == 200
        return {r["order_id"]: r["fecha_pago_estimada"] for r in resp.get_json()}[order_id]

    def guardar(self, order_id, vencimiento, **extra):
        """Guarda una cobranza; por defecto, un pago parcial en efectivo sin fecha."""
        datos = {"client_id": self.cliente_id, "company_id": self.empresa_id, "order_id": order_id,
                 "order_fecha_pago_estimada": vencimiento or "", "pm_efectivo_amount": "400", **extra}
        assert self.http.post("/cobranzas/nueva", data=datos).status_code == 302

    def vencimientos(self, order_id):
        """(guardado, efectivo) en formato ISO o None."""
        from backend.models import Collection

        with self.app.app_context():
            c = Collection.query.filter_by(order_id=order_id).one()
            return tuple(d.date().isoformat() if d else None for d in (c.fecha_pago_estimada, c.vencimiento_efectivo))


CASOS = [
    pytest.param(dict(plazo=21, plazo_empresa=25, estimada=ESTIMADA), "2026-07-31", id="plazo-del-pedido"),
    pytest.param(dict(plazo_empresa=25, estimada=ESTIMADA), "2026-08-04", id="plazo-de-la-empresa"),
    pytest.param(dict(estimada=ESTIMADA), "2026-08-09", id="sin-plazo-son-30"),
    pytest.param(dict(plazo=0, plazo_empresa=25, estimada=ESTIMADA), "2026-07-10", id="plazo-cero"),
    pytest.param(dict(plazo_empresa=0, estimada=ESTIMADA), "2026-07-10", id="plazo-cero-de-la-empresa"),
    pytest.param(dict(plazo=21, estimada=ESTIMADA, real=REAL), "2026-08-10", id="entrega-real"),
    pytest.param(dict(plazo=21, estimada=ESTIMADA, real_cobranza=REAL), "2026-08-10", id="entrega-real-en-cobranza"),
    pytest.param(dict(plazo=21, estimada=ESTIMADA, con_cobranza=False), "2026-07-31", id="sin-fila-de-cobranza"),
    pytest.param(dict(plazo=21), None, id="sin-entrega"),
    pytest.param(dict(plazo=21, estimada=ESTIMADA, guardado=datetime(2026, 9, 1)), "2026-09-01", id="guardado-gana"),
]


class TestPrecarga:
    @pytest.mark.parametrize("datos, esperado", CASOS)
    def test_api_de_pedidos_pendientes(self, mundo, datos, esperado):
        assert mundo.precarga(mundo.pedido(**datos)) == esperado

    @pytest.mark.parametrize("datos, esperado", CASOS)
    def test_formulario_abierto_desde_un_pedido(self, mundo, datos, esperado):
        pagina = mundo.http.get(f"/cobranzas/nueva?order_id={mundo.pedido(**datos)}").get_data(as_text=True)
        assert re.search(r'"order_fecha_pago_estimada": ("[^"]*")', pagina), "el form no trae el borrador del pedido"
        valor = json.loads(re.search(r'"order_fecha_pago_estimada": ("[^"]*")', pagina).group(1))
        assert valor == (esperado or "")


class TestGuardar:
    def test_la_precarga_sin_tocar_no_queda_guardada(self, mundo):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA)
        mundo.guardar(pedido, mundo.precarga(pedido))
        assert mundo.vencimientos(pedido) == (None, "2026-07-31")

    def test_sin_fila_de_cobranza_tampoco(self, mundo):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA, con_cobranza=False)
        mundo.guardar(pedido, mundo.precarga(pedido))
        assert mundo.vencimientos(pedido) == (None, "2026-07-31")

    def test_sin_entrega_no_se_inventa_vencimiento(self, mundo):
        pedido = mundo.pedido(plazo=21)
        mundo.guardar(pedido, mundo.precarga(pedido))
        assert mundo.vencimientos(pedido) == (None, None)

    def test_vencimiento_tipeado_se_respeta(self, mundo):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA)
        mundo.guardar(pedido, "15/09/2026")
        assert mundo.vencimientos(pedido) == ("2026-09-15", "2026-09-15")

    def test_vencimiento_ya_guardado_se_conserva(self, mundo):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA, guardado=datetime(2026, 9, 1))
        mundo.guardar(pedido, mundo.precarga(pedido))
        assert mundo.vencimientos(pedido) == ("2026-09-01", "2026-09-01")

    def test_cargar_la_entrega_real_mueve_el_vencimiento_no_tocado(self, mundo):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA)
        mundo.guardar(pedido, mundo.precarga(pedido), order_fecha_entrega_efectiva="2026-07-20")
        assert mundo.vencimientos(pedido) == (None, "2026-08-10")


VENCIDO = datetime(2026, 7, 1)
FUTURO = "2099-03-15"


def fechas_de_pago(mundo, order_id):
    """{payment_id: fecha ISO} de los pagos del pedido, en orden de carga."""
    from backend.models import CollectionPayment

    with mundo.app.app_context():
        pagos = CollectionPayment.query.filter_by(order_id=order_id).order_by(CollectionPayment.id)
        return {p.id: p.due_date.date().isoformat() for p in pagos}


def estado(mundo, order_id):
    from backend.models import Collection

    with mundo.app.app_context():
        return Collection.query.filter_by(order_id=order_id).one().status


def anular(mundo, payment_id):
    resp = mundo.http.post(f"/cobranzas/pagos/{payment_id}/anular", headers={"X-Requested-With": "XMLHttpRequest"})
    assert (resp.status_code, resp.get_json()) == (200, {"ok": True})


class TestUnPagoNoMueveElVencimiento:
    @pytest.mark.parametrize("medio", ["pm_efectivo", "pm_transferencia", "pm_echeq", "pm_cheque_terceros",
                                       "pm_cheque_propio"])
    def test_pago_parcial_a_futuro_sigue_atrasada(self, mundo, medio):
        pedido = mundo.pedido(guardado=VENCIDO)
        mundo.guardar(pedido, "2026-07-01", **{"pm_efectivo_amount": "", f"{medio}_amount": "400",
                                               f"{medio}_date": FUTURO})
        assert mundo.vencimientos(pedido) == ("2026-07-01", "2026-07-01")
        assert estado(mundo, pedido) == "ATRASADO"
        assert list(fechas_de_pago(mundo, pedido).values()) == [FUTURO]

    def test_pago_agregado_en_una_fila_extra(self, mundo):
        pedido = mundo.pedido(guardado=VENCIDO)
        mundo.guardar(pedido, "2026-07-01", pm_efectivo_amount="", row_kind="PAYMENT", row_method="CHEQUE_TERCEROS",
                      row_amount="400", row_due_date=FUTURO)
        assert mundo.vencimientos(pedido) == ("2026-07-01", "2026-07-01")
        assert list(fechas_de_pago(mundo, pedido).values()) == [FUTURO]

    def test_pago_total(self, mundo):
        pedido = mundo.pedido(guardado=VENCIDO)
        mundo.guardar(pedido, "2026-07-01", pm_efectivo_amount="1000", pm_efectivo_date="2026-12-29")
        assert mundo.vencimientos(pedido) == ("2026-07-01", "2026-07-01")
        assert estado(mundo, pedido) == "COBRADO"

    def test_vencimiento_tipeado_junto_con_el_pago(self, mundo):
        pedido = mundo.pedido(guardado=VENCIDO)
        mundo.guardar(pedido, "2026-09-15", pm_efectivo_date="2026-12-29")
        assert mundo.vencimientos(pedido) == ("2026-09-15", "2026-09-15")

    @pytest.mark.parametrize("importe", ["400", "1000"], ids=["parcial", "total"])
    def test_el_calculado_sigue_calculado_al_pagar_y_al_anular(self, mundo, importe):
        pedido = mundo.pedido(plazo=21, estimada=ESTIMADA)
        mundo.guardar(pedido, mundo.precarga(pedido), pm_efectivo_amount=importe, pm_efectivo_date="2026-12-29")
        assert mundo.vencimientos(pedido) == (None, "2026-07-31")
        (pago,) = fechas_de_pago(mundo, pedido)
        anular(mundo, pago)
        assert mundo.vencimientos(pedido) == (None, "2026-07-31")
        assert estado(mundo, pedido) == "ATRASADO"

    def test_anular_un_pago_deja_el_vencimiento_guardado(self, mundo):
        pedido = mundo.pedido(guardado=VENCIDO)
        for importe, fecha in (("100", "2026-12-05"), ("200", "2026-12-20")):
            mundo.guardar(pedido, "2026-07-01", pm_efectivo_amount=importe, pm_efectivo_date=fecha)
        assert list(fechas_de_pago(mundo, pedido).values()) == ["2026-12-05", "2026-12-20"]
        anular(mundo, list(fechas_de_pago(mundo, pedido))[1])
        assert mundo.vencimientos(pedido) == ("2026-07-01", "2026-07-01")
