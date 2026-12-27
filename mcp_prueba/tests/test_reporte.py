from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from reporte import ComprasPar, DeudaAbierta, armar_reporte, formato_ars, limpiar, ritmo

AHORA = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
HOY = date(2026, 3, 10)


def deuda(dias, saldo="100", *, id=1, pagada=False):
    vencimiento = None if dias is None else HOY + timedelta(days=dias)
    saldo = None if saldo is None else Decimal(saldo)
    return DeudaAbierta(id, "Cliente", "Empresa", vencimiento, saldo, pagada)


def compra(*hace_dias, id=1, empresa="Empresa"):
    return ComprasPar(id, "Cliente", empresa, [HOY - timedelta(days=d) for d in hace_dias])


def test_totales_y_monto_faltante():
    r = armar_reporte(AHORA, [deuda(-3, None), deuda(-45, "1250000.50"), deuda(0, "0.10")], [])
    assert [d.dias_vencida for d in r.vencidas.deudas] == [45, 3]
    assert (r.vencidas.cantidad, r.vencidas.cantidad_sin_monto) == (2, 1)
    assert (r.vencidas.total_ars, r.vencidas.total_texto) == ("1250000.50", "ARS 1.250.000,50")
    assert r.vencen_hoy.total_ars == "0.10"
    assert r.vencidas.deudas[1].monto_ars is None
    assert r.vencidas.deudas[1].monto_texto == "Sin monto cargado"


def test_lo_que_queda_afuera_se_avisa():
    r = armar_reporte(AHORA, [deuda(None), deuda(-5, "0", pagada=True)], [compra(20, 10)])
    assert r.vencidas.cantidad == r.vencen_hoy.cantidad == 0
    assert r.clientes_sin_comprar == r.clientes_perdidos == []
    assert "sin fecha de vencimiento, no listadas: 1." in r.aviso
    assert "sin marcar como cobrados, no listados: 1." in r.aviso
    assert "menos de 3 días de compra, sin ritmo calculable, no listados: 1." in r.aviso


def test_base_vacia_no_inventa_nada():
    r = armar_reporte(AHORA, [], [])
    assert (r.vencidas.deudas, r.vencen_hoy.deudas, r.clientes_sin_comprar) == ([], [], [])
    assert r.vencidas.total_ars == "0.00"
    assert r.aviso == "Datos reales de la app, solo lectura."


def compra_cada(intervalo, hace):
    return compra(hace + 2 * intervalo, hace + intervalo, hace)


@pytest.mark.parametrize(
    "intervalo, hace, lista, veces",
    [
        (10, 0, None, None),
        (10, 9, None, None),
        (10, 10, "sin_comprar", 1.0),
        (10, 11, "sin_comprar", 1.1),
        (10, 29, "sin_comprar", 2.9),
        (10, 30, "sin_comprar", 3.0),
        (10, 31, "perdidos", 3.1),
        (200, 199, None, None),
        (200, 200, "sin_comprar", 1.0),
        (200, 365, "sin_comprar", 1.82),
        (200, 366, "perdidos", 1.83),
        (400, 365, None, None),
        (400, 366, "perdidos", 0.92),  # pasó los 365 días aunque compre cada 400
    ],
)
def test_limites_de_sin_comprar_y_perdidos(intervalo, hace, lista, veces):
    r = armar_reporte(AHORA, [], [compra_cada(intervalo, hace)])
    obtenido = {
        nombre: [(c.dias_sin_comprar, c.intervalo_habitual_dias, c.veces_su_ritmo) for c in filas]
        for nombre, filas in [("sin_comprar", r.clientes_sin_comprar), ("perdidos", r.clientes_perdidos)]
        if filas
    }
    assert obtenido == ({lista: [(hace, intervalo, veces)]} if lista else {})
    assert ("Sin comprar: 1" in r.aviso) is (lista == "sin_comprar")
    assert ("Perdidos: 1" in r.aviso) is (lista == "perdidos")


def test_las_listas_van_del_mas_atrasado_al_menos_segun_su_ritmo():
    compras = [compra_cada(*c) for c in [(100, 110), (10, 25), (20, 30), (10, 40), (5, 50)]]
    r = armar_reporte(AHORA, [], compras)
    assert [c.veces_su_ritmo for c in r.clientes_sin_comprar] == [2.5, 1.5, 1.1]
    assert [c.veces_su_ritmo for c in r.clientes_perdidos] == [10.0, 4.0]


def test_un_cliente_puede_estar_una_vez_por_empresa():
    compras = [
        compra(40, 30, 20, empresa="Alerta"),
        compra(60, 50, 40, empresa="Perdida"),
        compra(12, 7, 2, empresa="Al día"),
        compra(8, empresa="Sin ritmo"),
        compra(40, 30, 20, id=2, empresa="Única"),
    ]
    r = armar_reporte(AHORA, [], compras)
    assert [(c.empresa, c.ultima_compra_otra_empresa) for c in r.clientes_sin_comprar] == [
        ("Alerta", "2026-03-08"),
        ("Única", None),
    ]
    assert [(c.empresa, c.ultima_compra_otra_empresa) for c in r.clientes_perdidos] == [
        ("Perdida", "2026-03-08")
    ]
    assert "dejaron de comprarle a esa empresa, no necesariamente a todas" in r.aviso
    assert "Pares cliente-empresa con menos de 3 días de compra" in r.aviso


def test_listas_largas_van_completas():
    r = armar_reporte(AHORA, [], [compra_cada(10, 20)] * 700 + [compra_cada(10, 90)] * 800)
    assert (len(r.clientes_sin_comprar), len(r.clientes_perdidos)) == (700, 800)


# 13/03/2026 es viernes.
@pytest.mark.parametrize(
    "hoy, dias_incluidos, titulo",
    [
        (12, [12], "Vencen hoy, jueves 12/03/2026"),
        (13, [13, 14, 15], "Vencen entre hoy, viernes 13/03/2026, y el domingo 15/03/2026"),
        (14, [14, 15], "Vencen entre hoy, sábado 14/03/2026, y el domingo 15/03/2026"),
        (15, [15], "Vencen hoy, domingo 15/03/2026"),
        (16, [16], "Vencen hoy, lunes 16/03/2026"),
    ],
    ids=["jueves", "viernes", "sabado", "domingo", "lunes"],
)
def test_vencen_hoy_llega_al_domingo_desde_el_viernes(hoy, dias_incluidos, titulo):
    deudas = [
        DeudaAbierta(d, "Cliente", "Empresa", date(2026, 3, d), Decimal(1), False)
        for d in range(9, 21)
    ]
    r = armar_reporte(datetime(2026, 3, hoy, 15, tzinfo=timezone.utc), deudas, [])
    assert r.vencen_hoy.titulo == titulo
    assert [d.vencimiento for d in r.vencen_hoy.deudas] == [f"2026-03-{d}" for d in dias_incluidos]
    assert [d.dias_vencida for d in r.vencen_hoy.deudas] == [hoy - d for d in dias_incluidos]
    assert [d.vence_texto == "Vence hoy" for d in r.vencen_hoy.deudas] == [
        d == hoy for d in dias_incluidos
    ]
    assert ("hasta el domingo" in r.aviso) is (len(dias_incluidos) > 1)
    assert [int(d.vencimiento[-2:]) for d in r.vencidas.deudas] == list(range(9, hoy))


def test_texto_de_vencimiento():
    viernes = datetime(2026, 3, 13, 15, tzinfo=timezone.utc)
    deudas = [
        DeudaAbierta(d, "C", "E", date(2026, 3, d), Decimal(1), False) for d in (11, 12, 13, 14)
    ]
    r = armar_reporte(viernes, deudas, [])
    assert [d.vence_texto for d in r.vencidas.deudas + r.vencen_hoy.deudas] == [
        "Venció el miércoles 11/03/2026, hace 2 días",
        "Venció el jueves 12/03/2026, hace 1 día",
        "Vence hoy",
        "Vence el sábado 14/03/2026",
    ]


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
