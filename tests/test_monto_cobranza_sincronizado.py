"""Editar el monto de un pedido llega a la cobranza, sin cambiar en silencio si esta cobrada.

Se entra por las rutas reales. Base descartable: ver base_descartable.py.
"""
from datetime import datetime

import pytest

from .base_descartable import crear_app
from .base_pedidos import XHR, Mundo

COBRO = datetime(2026, 6, 1)


@pytest.fixture(scope="module")
def app_y_db():
    return crear_app()


@pytest.fixture
def mundo(app_y_db):
    return Mundo(*app_y_db)


def precios(mundo, oid):
    """(pedido, logistica, cobranza)"""
    def consulta(m):
        o = mundo.db.session.get(m.Order, oid)
        return tuple(None if v is None else float(v) for v in (o.precio_final, o.logistics.precio, o.collection.monto))
    return mundo.leer(consulta)


def cobro(mundo, oid):
    return mundo.leer(lambda m: m.Collection.query.filter_by(order_id=oid).one().fecha_cobro_efectiva)


def con_pagos(mundo, *pagos, **cobranza):
    oid = mundo.pedido_guardado(monto=1000, cobranza=cobranza)
    for kind, importe, anulado in pagos:
        mundo.alta("CollectionPayment", order_id=oid, kind=kind, amount=importe, voided_at=anulado)
    return oid


class TestEditarPedido:
    def test_cambiar_el_monto_llega_a_los_tres(self, mundo):
        oid = con_pagos(mundo)
        mundo.cargar(order_id=oid, precio_final="1200,10")
        assert precios(mundo, oid) == (1200.1,) * 3

    def test_sin_el_campo_no_toca_nada(self, mundo):
        oid = con_pagos(mundo, monto=900)
        mundo.cargar(order_id=oid, nota="x")
        assert precios(mundo, oid) == (1000, 1000, 900)

    @pytest.mark.parametrize("guardado, enviado", [(1000, "1000"), ("0.10", "0,10"), (None, "")])
    def test_el_mismo_monto_no_es_un_cambio(self, mundo, guardado, enviado):
        oid = mundo.pedido_guardado(monto=guardado, cobranza={"monto": 900})
        mundo.cargar(order_id=oid, precio_final=enviado)
        assert precios(mundo, oid)[2] == 900

    def test_se_compara_con_el_monto_que_mostraba_el_formulario(self, mundo):
        # El form muestra el de logistica; el del pedido solo si ese falta.
        oid = mundo.pedido_guardado(monto=1000, logistica={"precio": 800}, cobranza={"monto": 900})
        mundo.cargar(order_id=oid, precio_final="800")
        assert precios(mundo, oid)[2] == 900
        mundo.cargar(order_id=oid, precio_final="1000")
        assert precios(mundo, oid)[2] == 1000

    def test_borrarlo_a_proposito_lo_borra(self, mundo):
        oid = con_pagos(mundo)
        mundo.cargar(order_id=oid, precio_final="")
        assert precios(mundo, oid) == (None, None, None)

    def test_un_pago_parcial_no_impide_corregirlo(self, mundo):
        oid = con_pagos(mundo, ("PAYMENT", 400, None))
        mundo.cargar(order_id=oid, precio_final="1200")
        assert (precios(mundo, oid)[2], cobro(mundo, oid)) == (1200, None)

    @pytest.mark.parametrize("pagos, cobranza, nuevo", [
        pytest.param([], {"fecha_cobro_efectiva": COBRO}, "1200", id="cobrada"),
        pytest.param([("PAYMENT", 1000, None)], {}, "1200", id="pagada-sin-marcar"),
        pytest.param([("PAYMENT", 400, None)], {}, "400", id="quedaria-saldada"),
        pytest.param([("PAYMENT", 300, None), ("CREDIT_NOTE", 200, None)], {}, "450", id="saldada-con-nota-de-credito"),
        pytest.param([("PAYMENT", 400, None)], {}, "", id="parcial-sin-monto"),
    ])
    def test_si_cambia_lo_cobrado_la_cobranza_queda_como_estaba(self, mundo, pagos, cobranza, nuevo):
        oid = con_pagos(mundo, *pagos, **cobranza)
        antes = cobro(mundo, oid)
        mundo.cargar(order_id=oid, precio_final=nuevo)
        esperado = float(nuevo) if nuevo else None
        assert precios(mundo, oid) == (esperado, esperado, 1000)
        assert cobro(mundo, oid) == antes

    def test_un_pago_anulado_o_en_borrador_no_cuenta(self, mundo):
        oid = con_pagos(mundo, ("PAYMENT", 1000, COBRO), ("DRAFT", 1000, None))
        mundo.cargar(order_id=oid, precio_final="1200")
        assert precios(mundo, oid)[2] == 1200


class TestEntregar:
    def entregar(self, mundo, oid):
        assert mundo.http.post(f"/status/{oid}/entregar", headers=XHR).json["ok"]
        return precios(mundo, oid)[2]

    @pytest.mark.parametrize("logistica, cobranza, queda", [
        (None, 900, 900), (0, 900, 900), (1000, 900, 1000), (1000, None, 1000), (1000, 0, 1000), (None, None, None),
        (None, 0, 0)])
    def test_no_borra_el_monto(self, mundo, logistica, cobranza, queda):
        oid = mundo.pedido_guardado(logistica={"precio": logistica}, cobranza={"monto": cobranza})
        assert self.entregar(mundo, oid) == queda

    def test_no_deshace_lo_que_se_protegio_al_editar(self, mundo):
        oid = con_pagos(mundo, ("PAYMENT", 400, None))
        mundo.cargar(order_id=oid, precio_final="400")
        assert self.entregar(mundo, oid) == 1000
