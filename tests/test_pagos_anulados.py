"""Un pago anulado no cuenta en /comisiones, /mail_pagos ni en los pedidos pendientes.

Se anula por la ruta real (POST /cobranzas/pagos/<id>/anular) y se mira lo que
devuelve cada pantalla, no la consulta. Base descartable: ver base_descartable.py.
"""
import html
import re
import smtplib
from datetime import datetime

import pytest

from tests.base_descartable import cliente_logueado, crear_app, vaciar

EMPRESA = "Empresa Inventada"
RANGO = "from=2026-12-01&to=2026-12-31"


@pytest.fixture(scope="module")
def app_y_db():
    # Sin AUTO_MIGRATE, si la base ya tiene usuarios create_app() se bloquea a sí
    # misma: la sesión del seed queda abierta y el ALTER siguiente la espera. Con
    # lock_timeout ese ALTER (redundante después de create_all) falla y sigue.
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("PGOPTIONS", "-c lock_timeout=2s")
        return crear_app()


@pytest.fixture
def mundo(app_y_db, monkeypatch):
    app, db = app_y_db

    def smtp_prohibido(*_args, **_kwargs):
        raise AssertionError("un test intentó abrir una conexión SMTP")

    monkeypatch.setattr(smtplib, "SMTP", smtp_prohibido)
    monkeypatch.setattr(smtplib, "SMTP_SSL", smtp_prohibido)
    return Mundo(app, db)


class Mundo:
    """Un cliente, una empresa y un admin; los pedidos los carga cada test."""

    def __init__(self, app, db):
        from backend.models import AppUser, Client, Company

        self.app, self.db = app, db
        with app.app_context():
            vaciar(db)
            admin = AppUser(username="JEFE", password_hash="x", is_admin=True)
            cliente = Client(apellido="Ficticio", nombre="Uno")
            empresa = Company(nombre=EMPRESA)
            db.session.add_all([admin, cliente, empresa])
            db.session.flush()
            self.admin_id, self.cliente_id, self.empresa_id = admin.id, cliente.id, empresa.id
            db.session.commit()
        self.http = cliente_logueado(app, self.admin_id)

    def pedido(self, monto, pagos, cobrado=False):
        """`pagos`: [(kind, importe, día de diciembre)]. Devuelve (order_id, [payment_id])."""
        from backend.models import Collection, CollectionPayment, Order

        with self.app.app_context():
            pedido = Order(client_id=self.cliente_id, company_id=self.empresa_id,
                           owner_user_id=self.admin_id, precio_final=monto)
            self.db.session.add(pedido)
            self.db.session.flush()
            self.db.session.add(Collection(order_id=pedido.id, monto=monto,
                                           fecha_cobro_efectiva=datetime(2026, 12, 10) if cobrado else None))
            filas = [CollectionPayment(order_id=pedido.id, kind=kind, method="TRANSFERENCIA", amount=importe,
                                       due_date=datetime(2026, 12, dia), created_at=datetime(2026, 12, dia))
                     for kind, importe, dia in pagos]
            self.db.session.add_all(filas)
            self.db.session.commit()
            return pedido.id, [f.id for f in filas]

    def anular(self, payment_id):
        from backend.models import CollectionPayment

        resp = self.http.post(f"/cobranzas/pagos/{payment_id}/anular",
                              headers={"X-Requested-With": "XMLHttpRequest"})
        assert (resp.status_code, resp.get_json()) == (200, {"ok": True})
        with self.app.app_context():
            assert self.db.session.get(CollectionPayment, payment_id).voided_at is not None

    def _html(self, ruta):
        resp = self.http.get(f"{ruta}?company_id={self.empresa_id}&{RANGO}")
        assert resp.status_code == 200
        return resp.get_data(as_text=True)

    def comisiones(self):
        """(total, total del mes, {payment_id: etiqueta de parte}); (None, None, {}) si no hay filas."""
        pagina = self._html("/comisiones")
        filas = {}
        for tr in re.findall(r"<tr data-id=.*?</tr>", pagina, re.S):
            etiqueta = re.search(r'badge bg-secondary">([^<]+)<', tr)
            pid = int(re.search(r'data-payment-id="(\d+)"', tr).group(1))
            filas[pid] = etiqueta.group(1) if etiqueta else None
        total = re.search(r'data-total="([^"]+)"', pagina)
        mes = re.search(r"Mes: \$ ([\d.,]+)", pagina)
        return (float(total.group(1)) if total else None, mes.group(1) if mes else None, filas)

    def mail(self):
        """(total de la empresa, [(order_id, renglón)]) del texto del mail; (None, []) si no hay mail."""
        cuerpo = re.search(r'class="js-mp-body-text" value="([^"]*)"', self._html("/mail_pagos"))
        if cuerpo is None:
            return None, []
        texto = html.unescape(cuerpo.group(1))
        renglones = [(int(m.group(1)), m.group(0)) for m in re.finditer(r"- .*?\| Pedido (\d+) \|.*", texto)]
        return re.search(rf"TOTAL {EMPRESA}: \$ (-?[\d.,]+)", texto).group(1), renglones

    def pendientes(self):
        """{order_id: (pagado, notas de crédito, resta)}."""
        resp = self.http.get("/api/cobranzas/pedidos_pendientes"
                             f"?client_id={self.cliente_id}&company_id={self.empresa_id}")
        assert resp.status_code == 200
        return {r["order_id"]: (r["total_paid"], r["total_credit"], r["remaining"]) for r in resp.get_json()}


@pytest.fixture
def parcial_con_anulado(mundo):
    """Pedido de 5000 con un pago válido de 1000 y uno de 700 ya anulado."""
    pedido, (valido, malo) = mundo.pedido(5000, [("PAYMENT", 1000, 5), ("PAYMENT", 700, 10)])
    mundo.anular(malo)
    return mundo, pedido, valido


@pytest.fixture
def unico_pago_anulado(mundo):
    """Pedido de 300 cobrado con un solo pago, ya anulado."""
    pedido, (unico,) = mundo.pedido(300, [("PAYMENT", 300, 10)], cobrado=True)
    assert mundo.pendientes() == {}
    mundo.anular(unico)
    return mundo, pedido


class TestPedidoParcialConUnPagoAnulado:
    def test_comisiones(self, parcial_con_anulado):
        mundo, _, valido = parcial_con_anulado
        # Queda un solo pago: sin etiqueta de parte (antes decía 1/2).
        assert mundo.comisiones() == (1000.0, "1.000,00", {valido: None})

    def test_mail_pagos(self, parcial_con_anulado):
        mundo, pedido, _ = parcial_con_anulado
        total, renglones = mundo.mail()
        assert float(total.replace(".", "").replace(",", ".")) == 1000
        assert [r[0] for r in renglones] == [pedido]

    def test_pedidos_pendientes(self, parcial_con_anulado):
        mundo, pedido, _ = parcial_con_anulado
        assert mundo.pendientes() == {pedido: (1000.0, 0.0, 4000.0)}


class TestPedidoConSuUnicoPagoAnulado:
    def test_comisiones(self, unico_pago_anulado):
        mundo, _ = unico_pago_anulado
        assert mundo.comisiones() == (None, None, {})

    def test_mail_pagos(self, unico_pago_anulado):
        mundo, _ = unico_pago_anulado
        assert mundo.mail() == (None, [])

    def test_vuelve_a_pendientes_con_toda_la_deuda(self, unico_pago_anulado):
        mundo, pedido = unico_pago_anulado
        assert mundo.pendientes() == {pedido: (0.0, 0.0, 300.0)}


def test_las_partes_se_numeran_sin_el_anulado(mundo):
    _, (primero, malo, ultimo) = mundo.pedido(
        5000, [("PAYMENT", 1000, 5), ("PAYMENT", 700, 10), ("PAYMENT", 500, 15)])
    assert mundo.comisiones()[2] == {primero: "1/3", malo: "2/3", ultimo: "3/3"}
    mundo.anular(malo)
    assert mundo.comisiones() == (1500.0, "1.500,00", {primero: "1/2", ultimo: "2/2"})


def test_sin_anulados_nada_cambia(mundo):
    pedido, (uno, dos, _nc) = mundo.pedido(
        5000, [("PAYMENT", 1000, 5), ("PAYMENT", 700, 10), ("CREDIT_NOTE", 50, 12)])
    assert mundo.comisiones() == (1700.0, "1.700,00", {uno: "1/2", dos: "2/2"})
    total, renglones = mundo.mail()
    assert float(total.replace(".", "").replace(",", ".")) == 1650
    assert [r[0] for r in renglones] == [pedido] * 3
    assert mundo.pendientes() == {pedido: (1700.0, 50.0, 3250.0)}
