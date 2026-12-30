"""Un pedido nuevo deja el vinculo cliente-empresa en TRABAJA, este como este.

Se entra por las rutas reales. Base descartable: ver base_descartable.py.
"""
import pytest

from .base_descartable import crear_app
from .base_pedidos import Mundo


@pytest.fixture(scope="module")
def app_y_db():
    return crear_app()


@pytest.fixture
def mundo(app_y_db):
    return Mundo(*app_y_db)


def vincular(mundo, estado):
    mundo.alta("ClientCompanyLink", client_id=mundo.cliente_id, company_id=mundo.empresa_id, status=estado,
               plazo_pago_dias=45)


def vinculos(mundo):
    return mundo.leer(lambda m: [(v.status.value, v.plazo_pago_dias) for v in m.ClientCompanyLink.query.all()])


def correr_proceso(mundo):
    """El pase automatico de los 90 dias, que corre antes de un request cualquiera."""
    mundo.app.config.pop("_LAST_LINK_REFRESH_AT", None)
    assert mundo.http.get("/api/notificaciones/count").status_code == 200


def nueva_cobranza(mundo, **extra):
    r = mundo.http.post("/cobranzas/nueva", data={
        "client_id": mundo.cliente_id, "company_id": mundo.empresa_id, "order_monto": "1000",
        "pm_efectivo_amount": "400", **extra})
    assert r.status_code == 302


class TestPedidoNuevo:
    @pytest.mark.parametrize("estado", [None, "TRABAJA", "TRABAJABA", "A_INCORPORAR"])
    def test_queda_en_trabaja(self, mundo, estado):
        if estado:
            vincular(mundo, estado)
        mundo.cargar(plazo_pago_dias="20")
        assert vinculos(mundo) == [("TRABAJA", 20)]

    def test_el_proceso_de_90_dias_no_lo_deshace(self, mundo):
        vincular(mundo, "TRABAJA")
        mundo.pedido_guardado(dias=120)
        correr_proceso(mundo)
        assert vinculos(mundo)[0][0] == "TRABAJABA"
        mundo.cargar()
        correr_proceso(mundo)
        assert vinculos(mundo)[0][0] == "TRABAJA"

    def test_con_fecha_de_compra_vieja_tampoco(self, mundo):
        vincular(mundo, "TRABAJABA")
        mundo.cargar(fecha_compra="2026-01-10")
        correr_proceso(mundo)
        assert vinculos(mundo)[0][0] == "TRABAJA"


class TestEditarPedido:
    @pytest.mark.parametrize("antes, despues", [("TRABAJABA", "TRABAJABA"), ("A_INCORPORAR", "TRABAJA")])
    def test_no_es_un_pedido_nuevo(self, mundo, antes, despues):
        vincular(mundo, antes)
        mundo.cargar(order_id=mundo.pedido_guardado(dias=120))
        assert vinculos(mundo)[0][0] == despues


class TestNuevaCobranza:
    @pytest.mark.parametrize("estado", [None, "TRABAJABA", "A_INCORPORAR"])
    def test_si_crea_el_pedido_queda_en_trabaja(self, mundo, estado):
        if estado:
            vincular(mundo, estado)
        nueva_cobranza(mundo)
        # El plazo pactado no viene en este form: no se toca.
        assert vinculos(mundo) == [("TRABAJA", 45 if estado else None)]

    def test_sobre_un_pedido_que_ya_estaba_no_reactiva(self, mundo):
        vincular(mundo, "TRABAJABA")
        nueva_cobranza(mundo, order_id=mundo.pedido_guardado(dias=120))
        assert vinculos(mundo)[0][0] == "TRABAJABA"

    def test_un_borrador_no_reactiva(self, mundo):
        vincular(mundo, "TRABAJABA")
        nueva_cobranza(mundo, draft="1")
        assert vinculos(mundo)[0][0] == "TRABAJABA"
