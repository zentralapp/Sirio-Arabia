import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from reporte import armar_reporte, formato_ars

AHORA = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)


def test_totales_y_monto_faltante():
    r = armar_reporte(AHORA)
    assert (r.vencidas.cantidad, r.vencidas.cantidad_sin_monto) == (3, 1)
    assert r.vencidas.total_ars == "1635000.49"
    assert r.vencidas.total_texto == "ARS 1.635.000,49"
    assert r.vencen_hoy.total_ars == "307800.25"
    [sin_monto] = [d for d in r.vencidas.deudas if not d.monto_cargado]
    assert sin_monto.monto_ars is None
    assert sin_monto.monto_texto == "Sin monto cargado"


def test_fechas_relativas_y_filtros():
    r = armar_reporte(AHORA)
    assert [(d.vencimiento, d.dias_vencida) for d in r.vencidas.deudas] == [
        ("2026-01-24", 45),
        ("2026-02-26", 12),
        ("2026-03-07", 3),
    ]
    assert {d.vencimiento for d in r.vencen_hoy.deudas} == {"2026-03-10"}
    # Quedan afuera la deuda futura y el cliente que compra a su ritmo normal.
    assert [c.dias_sin_comprar for c in r.clientes_sin_comprar] == [62, 41]
    assert "DATOS DE PRUEBA" in r.aviso


@pytest.mark.parametrize(
    "utc, fecha, generado",
    [
        ((2026, 3, 11, 2, 59, 59), "2026-03-10", "2026-03-10T23:59:59-03:00"),
        ((2026, 3, 11, 3, 0, 0), "2026-03-11", "2026-03-11T00:00:00-03:00"),
        ((2027, 1, 1, 2, 30, 0), "2026-12-31", "2026-12-31T23:30:00-03:00"),
    ],
)
def test_medianoche_argentina(utc, fecha, generado):
    r = armar_reporte(datetime(*utc, tzinfo=timezone.utc))
    assert (r.fecha, r.generated_at) == (fecha, generado)
    assert r.vencen_hoy.deudas[0].vencimiento == fecha


def test_rechaza_fecha_sin_zona():
    with pytest.raises(ValueError, match="zona horaria"):
        armar_reporte(datetime(2026, 3, 10))


def test_formato_ars():
    assert formato_ars(Decimal("0.5")) == "ARS 0,50"
    assert formato_ars(Decimal("1234567.89")) == "ARS 1.234.567,89"
