"""Reporte del dia con DATOS INVENTADOS, relativos a la fecha de hoy en Argentina."""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
AVISO = "DATOS DE PRUEBA: clientes, empresas e importes inventados."

# (cliente, empresa, vence dentro de N dias, monto en ARS o None si no se cargo)
DEUDAS = [
    ("Cliente Ficticio Uno", "Empresa Inventada A", -45, Decimal("1250000.50")),
    ("Cliente Ficticio Dos", "Empresa Inventada B", -12, Decimal("384999.99")),
    ("Cliente Ficticio Tres", "Empresa Inventada A", -3, None),
    ("Cliente Ficticio Cuatro", "Empresa Inventada B", 0, Decimal("97500.00")),
    ("Cliente Ficticio Cinco", "Empresa Inventada A", 0, Decimal("210300.25")),
    ("Cliente Ficticio Seis", "Empresa Inventada B", 8, Decimal("50000.00")),
]

# (cliente, dias desde la ultima compra, cada cuantos dias suele comprar)
COMPRAS = [
    ("Cliente Ficticio Siete", 62, 15),
    ("Cliente Ficticio Ocho", 41, 30),
    ("Cliente Ficticio Nueve", 5, 7),
]


class Deuda(BaseModel):
    cliente: str
    empresa: str
    vencimiento: str = Field(description="Fecha AAAA-MM-DD")
    dias_vencida: int = Field(description="0 si vence hoy")
    monto_cargado: bool = Field(description="false: la deuda existe pero no tiene monto")
    monto_ars: str | None = Field(description="Pesos argentinos, punto decimal y dos centavos")
    monto_texto: str = Field(description="Monto listo para mostrar")


class GrupoDeudas(BaseModel):
    deudas: list[Deuda]
    cantidad: int
    cantidad_sin_monto: int = Field(description="Deudas que NO estan sumadas en el total")
    total_ars: str = Field(description="Suma de las deudas con monto, ya calculada")
    total_texto: str


class ClienteSinComprar(BaseModel):
    cliente: str
    ultima_compra: str = Field(description="Fecha AAAA-MM-DD")
    dias_sin_comprar: int
    intervalo_habitual_dias: int


class Reporte(BaseModel):
    aviso: str
    generated_at: str = Field(description="Momento exacto en que el servidor genero el reporte")
    fecha: str = Field(description="Dia del reporte en Argentina, AAAA-MM-DD")
    moneda: str
    vencidas: GrupoDeudas
    vencen_hoy: GrupoDeudas
    clientes_sin_comprar: list[ClienteSinComprar]


def formato_ars(monto: Decimal) -> str:
    """1250000.50 -> 'ARS 1.250.000,50'"""
    return "ARS " + f"{monto:,.2f}".translate(str.maketrans(",.", ".,"))


def _agrupar(filas, hoy) -> GrupoDeudas:
    total = sum((monto for *_, monto in filas if monto is not None), Decimal(0))
    return GrupoDeudas(
        deudas=[
            Deuda(
                cliente=cliente,
                empresa=empresa,
                vencimiento=(hoy + timedelta(days=dias)).isoformat(),
                dias_vencida=-dias,
                monto_cargado=monto is not None,
                monto_ars=None if monto is None else f"{monto:.2f}",
                monto_texto="Sin monto cargado" if monto is None else formato_ars(monto),
            )
            for cliente, empresa, dias, monto in filas
        ],
        cantidad=len(filas),
        cantidad_sin_monto=sum(monto is None for *_, monto in filas),
        total_ars=f"{total:.2f}",
        total_texto=formato_ars(total),
    )


def armar_reporte(ahora: datetime) -> Reporte:
    """`ahora` debe tener zona horaria; el dia se decide siempre en hora argentina."""
    if ahora.tzinfo is None:
        raise ValueError("ahora debe tener zona horaria")
    ahora = ahora.astimezone(TZ)
    hoy = ahora.date()
    return Reporte(
        aviso=AVISO,
        generated_at=ahora.isoformat(timespec="seconds"),
        fecha=hoy.isoformat(),
        moneda="ARS",
        vencidas=_agrupar([d for d in DEUDAS if d[2] < 0], hoy),
        vencen_hoy=_agrupar([d for d in DEUDAS if d[2] == 0], hoy),
        clientes_sin_comprar=[
            ClienteSinComprar(
                cliente=cliente,
                ultima_compra=(hoy - timedelta(days=dias)).isoformat(),
                dias_sin_comprar=dias,
                intervalo_habitual_dias=intervalo,
            )
            for cliente, dias, intervalo in COMPRAS
            if dias > intervalo
        ],
    )
