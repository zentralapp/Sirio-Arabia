"""Arma el reporte del día a partir de las filas que lee datos.py (sin base ni red)."""

import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

TZ = ZoneInfo("America/Argentina/Buenos_Aires")

# Mismos umbrales (provisionales) que backend/services/reporte_diario/regularidad.py.
MIN_DIAS = 3  # días de compra distintos necesarios para tener un ritmo
MAX_INTERVALOS = 12  # intervalos más recientes que entran en la mediana
FACTOR_TOPE = 3  # más de FACTOR_TOPE ritmos sin comprar: se lo da por perdido
TOPE_DIAS = 365


@dataclass(frozen=True)
class DeudaAbierta:
    pedido_id: int
    cliente: str
    empresa: str
    vencimiento: date | None
    saldo: Decimal | None  # None = sin monto cargado
    pagada_sin_registrar: bool


@dataclass(frozen=True)
class CompraCliente:
    cliente: str
    dias: list[date]  # distintos, ascendentes y hasta hoy


class Deuda(BaseModel):
    cliente: str
    empresa: str
    vencimiento: str = Field(description="Fecha AAAA-MM-DD")
    dias_vencida: int = Field(description="0 si vence hoy")
    monto_cargado: bool = Field(description="false: la deuda existe pero no tiene monto")
    monto_ars: str | None = Field(
        description="Saldo pendiente en pesos argentinos, punto decimal y dos centavos"
    )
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


def limpiar(texto: str | None) -> str:
    """Una sola línea y sin caracteres de control ni invisibles: es texto libre de la base."""
    visible = "".join(
        " " if ch.isspace() else ch
        for ch in texto or ""
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    return " ".join(visible.split())


def nombre_cliente(razon_social: str | None, fantasia: str | None) -> str:
    """Como Client.display_name de la app: "Razón social (Fantasía)"."""
    razon_social, fantasia = limpiar(razon_social), limpiar(fantasia)
    return f"{razon_social} ({fantasia})" if fantasia else razon_social


def nombre_empresa(nombre: str | None, marca: str | None) -> str:
    """Como Company.display_name de la app: ignora la marca vacía o el literal "none"."""
    nombre, marca = limpiar(nombre), limpiar(marca)
    return f"{nombre} ({marca})" if marca and marca.lower() != "none" else nombre


def _agrupar(filas: list[DeudaAbierta], hoy: date) -> GrupoDeudas:
    filas = sorted(filas, key=lambda f: (f.vencimiento, f.cliente.casefold(), f.pedido_id))
    total = sum((f.saldo for f in filas if f.saldo is not None), Decimal(0))
    return GrupoDeudas(
        deudas=[
            Deuda(
                cliente=f.cliente,
                empresa=f.empresa,
                vencimiento=f.vencimiento.isoformat(),
                dias_vencida=(hoy - f.vencimiento).days,
                monto_cargado=f.saldo is not None,
                monto_ars=None if f.saldo is None else f"{f.saldo:.2f}",
                monto_texto="Sin monto cargado" if f.saldo is None else formato_ars(f.saldo),
            )
            for f in filas
        ],
        cantidad=len(filas),
        cantidad_sin_monto=sum(f.saldo is None for f in filas),
        total_ars=f"{total:.2f}",
        total_texto=formato_ars(total),
    )


def ritmo(dias: list[date]) -> int | None:
    """Cada cuántos días compra: mediana (.5 para arriba) de los últimos intervalos."""
    if len(dias) < MIN_DIAS:
        return None
    orden = sorted((b - a).days for a, b in pairwise(dias[-MAX_INTERVALOS - 1 :]))
    medio = len(orden) // 2
    return orden[medio] if len(orden) % 2 else (orden[medio - 1] + orden[medio] + 1) // 2


def _sin_comprar(compras: list[CompraCliente], hoy: date) -> tuple[list[ClienteSinComprar], int]:
    """Clientes pasados de su ritmo, del más atrasado al menos, y cuántos se dan por perdidos."""
    filas, perdidos = [], 0
    for compra in compras:
        intervalo = ritmo(compra.dias)
        if intervalo is None:
            continue
        dias = (hoy - compra.dias[-1]).days
        if dias > min(FACTOR_TOPE * intervalo, TOPE_DIAS):
            perdidos += 1
        elif dias >= intervalo:
            filas.append(
                ClienteSinComprar(
                    cliente=compra.cliente,
                    ultima_compra=compra.dias[-1].isoformat(),
                    dias_sin_comprar=dias,
                    intervalo_habitual_dias=intervalo,
                )
            )
    filas.sort(
        key=lambda f: (
            -Fraction(f.dias_sin_comprar, f.intervalo_habitual_dias),
            -f.dias_sin_comprar,
            f.cliente.casefold(),
        )
    )
    return filas, perdidos


def _aviso(sin_vencimiento: int, pagadas: int, perdidos: int) -> str:
    """Dice qué quedó afuera, para que un reporte corto no parezca completo."""
    partes = ["Datos reales de la app, solo lectura."]
    if sin_vencimiento:
        partes.append(f"Deudas sin fecha de vencimiento, no listadas: {sin_vencimiento}.")
    if pagadas:
        partes.append(f"Pedidos ya pagados sin marcar como cobrados, no listados: {pagadas}.")
    if perdidos:
        partes.append(
            f"Clientes que pasaron {FACTOR_TOPE} veces su ritmo habitual o {TOPE_DIAS} días "
            f"sin comprar, no listados: {perdidos}."
        )
    return " ".join(partes)


def dia_argentino(ahora: datetime) -> date:
    if ahora.tzinfo is None:
        raise ValueError("ahora debe tener zona horaria")
    return ahora.astimezone(TZ).date()


def armar_reporte(
    ahora: datetime, deudas: list[DeudaAbierta], compras: list[CompraCliente]
) -> Reporte:
    """`ahora` debe tener zona horaria; el día se decide siempre en hora argentina."""
    hoy = dia_argentino(ahora)
    abiertas = [d for d in deudas if not d.pagada_sin_registrar]
    con_fecha = [d for d in abiertas if d.vencimiento is not None]
    sin_comprar, perdidos = _sin_comprar(compras, hoy)
    return Reporte(
        aviso=_aviso(len(abiertas) - len(con_fecha), len(deudas) - len(abiertas), perdidos),
        generated_at=ahora.astimezone(TZ).isoformat(timespec="seconds"),
        fecha=hoy.isoformat(),
        moneda="ARS",
        vencidas=_agrupar([d for d in con_fecha if d.vencimiento < hoy], hoy),
        vencen_hoy=_agrupar([d for d in con_fecha if d.vencimiento == hoy], hoy),
        clientes_sin_comprar=sin_comprar,
    )
