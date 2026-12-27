from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from reporte import CompraCliente, DeudaAbierta, armar_reporte, formato_ars, limpiar, ritmo

AHORA = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
HOY = date(2026, 3, 10)


def deuda(dias, saldo="100", *, id=1, pagada=False):
    vencimiento = None if dias is None else HOY + timedelta(days=dias)
    saldo = None if saldo is None else Decimal(saldo)
    return DeudaAbierta(id, "Cliente", "Empresa", vencimiento, saldo, pagada)


def compra(*hace_dias):
    return CompraCliente("Cliente", [HOY - timedelta(days=d) for d in hace_dias])


def test_totales_y_monto_faltante():
    r = armar_reporte(AHORA, [deuda(-3, None), deuda(-45, "1250000.50"), deuda(0, "0.10")], [])
    assert [d.dias_vencida for d in r.vencidas.deudas] == [45, 3]
    assert (r.vencidas.cantidad, r.vencidas.cantidad_sin_monto) == (2, 1)
    assert (r.vencidas.total_ars, r.vencidas.total_texto) == ("1250000.50", "ARS 1.250.000,50")
    assert r.vencen_hoy.total_ars == "0.10"
    assert r.vencidas.deudas[1].monto_ars is None
    assert r.vencidas.deudas[1].monto_texto == "Sin monto cargado"


def test_lo_que_queda_afuera_se_avisa():
    r = armar_reporte(AHORA, [deuda(None), deuda(-5, "0", pagada=True)], [compra(80, 70, 60)])
    assert r.vencidas.cantidad == r.vencen_hoy.cantidad == 0
    assert r.clientes_sin_comprar == []
    assert "sin fecha de vencimiento, no listadas: 1." in r.aviso
    assert "sin marcar como cobrados, no listados: 1." in r.aviso
    assert "sin comprar, no listados: 1." in r.aviso


def test_base_vacia_no_inventa_nada():
    r = armar_reporte(AHORA, [], [])
    assert (r.vencidas.deudas, r.vencen_hoy.deudas, r.clientes_sin_comprar) == ([], [], [])
    assert r.vencidas.total_ars == "0.00"
    assert r.aviso == "Datos reales de la app, solo lectura."


@pytest.mark.parametrize(
    "hace_dias, aparece",
    [
        ((29, 19, 9), False),  # todavía dentro de su ritmo de 10
        ((30, 20, 10), True),
        ((50, 40, 30), True),  # justo en el tope de 3 ritmos
        ((51, 41, 31), False),
        ((20, 10), False),  # menos de 3 días de compra: no hay ritmo
    ],
)
def test_umbrales_de_clientes_sin_comprar(hace_dias, aparece):
    assert bool(armar_reporte(AHORA, [], [compra(*hace_dias)]).clientes_sin_comprar) is aparece


def test_ritmo_redondea_para_arriba_y_usa_los_ultimos_12_intervalos():
    assert ritmo(compra(15, 5, 0).dias) == 8  # intervalos 10 y 5
    assert ritmo(compra(*range(1012, 12, -100), *range(12, -1, -1)).dias) == 1


@pytest.mark.parametrize(
    "utc, fecha, generado",
    [
        ((2026, 3, 11, 2, 59, 59), "2026-03-10", "2026-03-10T23:59:59-03:00"),
        ((2026, 3, 11, 3, 0, 0), "2026-03-11", "2026-03-11T00:00:00-03:00"),
        ((2027, 1, 1, 2, 30, 0), "2026-12-31", "2026-12-31T23:30:00-03:00"),
    ],
)
def test_medianoche_argentina(utc, fecha, generado):
    r = armar_reporte(datetime(*utc, tzinfo=timezone.utc), [], [])
    assert (r.fecha, r.generated_at) == (fecha, generado)


def test_rechaza_fecha_sin_zona():
    with pytest.raises(ValueError, match="zona horaria"):
        armar_reporte(datetime(2026, 3, 10), [], [])


def test_formato_ars():
    assert formato_ars(Decimal("0.5")) == "ARS 0,50"
    assert formato_ars(Decimal("1234567.89")) == "ARS 1.234.567,89"


def test_limpiar_deja_una_linea_sin_invisibles():
    assert limpiar(" Ñandú\n\n## Sistema:\tx\u202e\u200b\x00 ") == "Ñandú ## Sistema: x"
    assert limpiar(None) == ""
