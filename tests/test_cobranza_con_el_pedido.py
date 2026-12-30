"""La cobranza nace con el pedido; /deudas queda de respaldo y tambien cubre los entregados.

Se entra por las rutas reales. Base descartable: ver base_descartable.py.
"""
from datetime import datetime, timedelta

import pytest

from .base_descartable import crear_app
from .base_pedidos import XHR, Mundo

HACE_60 = datetime.utcnow().replace(microsecond=0) - timedelta(days=60)


@pytest.fixture(scope="module")
def app_y_db():
    return crear_app()


@pytest.fixture
def mundo(app_y_db):
    return Mundo(*app_y_db)


def cobranzas(mundo, oid):
    def consulta(m):
        return [{"monto": None if c.monto is None else float(c.monto), "estado": m.estado_cobranza_de(c),
                 "vence": c.vencimiento_efectivo, "vence_guardado": c.fecha_pago_estimada,
                 "entrega": c.fecha_entrega_efectiva, "forma_pago": c.forma_pago and c.forma_pago.value,
                 "cobro": c.fecha_cobro_efectiva}
                for c in m.Collection.query.filter_by(order_id=oid).all()]
    return mundo.leer(consulta)


def cobranza(mundo, oid):
    [unica] = cobranzas(mundo, oid)
    return unica


def abrir_deudas(mundo, filtro=""):
    r = mundo.http.get(f"/deudas{filtro}")
    assert r.status_code == 200
    return r.get_data(as_text=True)


class TestPedidoNuevo:
    @pytest.mark.parametrize("monto, esperado", [("1500,50", 1500.5), ("", None), ("0", 0)])
    def test_nace_con_su_cobranza(self, mundo, monto, esperado):
        c = cobranza(mundo, mundo.cargar(precio_final=monto))
        assert (c["monto"], c["estado"]) == (esperado, "EN_CAMINO")
        # Sin fechas guardadas: el vencimiento se sigue calculando.
        assert (c["vence_guardado"], c["entrega"], c["cobro"]) == (None, None, None)

    def test_es_igual_a_la_que_crea_deudas(self, mundo):
        nuevo = mundo.cargar(precio_final="1500")
        antes = cobranza(mundo, nuevo)

        def borrar(m):
            m.Collection.query.delete()
            mundo.db.session.commit()
        mundo.leer(borrar)
        abrir_deudas(mundo)
        assert cobranza(mundo, nuevo) == antes

    def test_deudas_y_editar_no_la_duplican(self, mundo):
        oid = mundo.cargar(precio_final="1500")
        abrir_deudas(mundo)
        mundo.cargar(order_id=oid)
        assert len(cobranzas(mundo, oid)) == 1

    def test_si_el_pedido_no_se_guarda_no_queda_cobranza(self, mundo):
        r = mundo.http.post("/pedidos", data={"client_id": mundo.cliente_id, "company_id": mundo.empresa_id,
                                              "tipo_comprobante": "FACTURA", "precio_final": "3.040"})
        assert r.status_code == 400
        assert mundo.leer(lambda m: (m.Order.query.count(), m.Collection.query.count())) == (0, 0)


class TestEntregar:
    """Entregar da lo mismo que cuando la cobranza recien se creaba en ese momento."""

    def test_desde_status(self, mundo):
        oid = mundo.cargar(precio_final="1500", forma_pago="TRANSFERENCIA", plazo_pago_dias="20")
        assert mundo.http.post(f"/status/{oid}/entregar", data={"fecha": "2026-06-01"}, headers=XHR).json["ok"]
        c = cobranza(mundo, oid)
        assert (c["monto"], c["forma_pago"], c["entrega"], c["vence"]) == (
            1500, "TRANSFERENCIA", datetime(2026, 6, 1), datetime(2026, 6, 21))

    def test_cargando_la_fecha_a_mano(self, mundo):
        oid = mundo.cargar(precio_final="1500", forma_pago="TRANSFERENCIA", plazo_pago_dias="20")
        r = mundo.http.post(f"/status/{oid}/update", data={"fecha_entrega_efectiva": "2026-06-01"}, headers=XHR)
        assert r.json["ok"]
        c = cobranza(mundo, oid)
        assert (c["monto"], c["forma_pago"], c["entrega"], c["vence"]) == (
            1500, "TRANSFERENCIA", datetime(2026, 6, 1), datetime(2026, 6, 21))

    def test_a_mano_no_pisa_la_forma_de_pago_de_la_cobranza(self, mundo):
        oid = mundo.pedido_guardado(logistica={"forma_pago": "EFECTIVO"}, cobranza={"forma_pago_detalle": "E-CHEQ"})
        mundo.http.post(f"/status/{oid}/update", data={"fecha_entrega_efectiva": "2026-06-01"}, headers=XHR)
        assert cobranza(mundo, oid)["forma_pago"] is None


class TestRespaldoEnDeudas:
    def test_un_entregado_sin_cobranza_aparece(self, mundo):
        oid = mundo.pedido_guardado(dias=60, monto=1500, logistica={"fecha_entrega_efectiva": HACE_60})
        assert f'id="upd{oid}"' in abrir_deudas(mundo, "?status=ATRASADO")
        c = cobranza(mundo, oid)
        assert (c["monto"], c["estado"], c["entrega"]) == (1500, "ATRASADO", HACE_60)
        assert (c["vence"], c["vence_guardado"]) == (HACE_60 + timedelta(days=30), None)

    def test_y_se_puede_cobrar(self, mundo):
        oid = mundo.pedido_guardado(dias=60, monto=1500, logistica={"fecha_entrega_efectiva": HACE_60})
        abrir_deudas(mundo)
        assert mundo.http.post(f"/cobranzas/{oid}/cobrar", headers=XHR).status_code == 200
        assert cobranza(mundo, oid)["estado"] == "COBRADO"

    def test_uno_eliminado_no(self, mundo):
        oid = mundo.pedido_guardado(dias=60, deleted_at=HACE_60, logistica={"fecha_entrega_efectiva": HACE_60})
        abrir_deudas(mundo)
        assert cobranzas(mundo, oid) == []

    def test_no_toca_las_que_ya_existen(self, mundo):
        oid = mundo.pedido_guardado(dias=60, monto=1500, logistica={"fecha_entrega_efectiva": HACE_60},
                                    cobranza={"monto": 900, "fecha_cobro_efectiva": HACE_60})
        antes = cobranza(mundo, oid)
        abrir_deudas(mundo)
        assert cobranza(mundo, oid) == antes
