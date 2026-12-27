"""Arma el reporte del día a partir de las filas que lee datos.py (sin base ni red)."""

import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

TZ = ZoneInfo("America/Argentina/Buenos_Aires")

# Mismos umbrales (provisionales) que backend/services/reporte_diario/regularidad.py.
MIN_DIAS = 3  # días de compra distintos necesarios para tener un ritmo
MAX_INTERVALOS = 12  # intervalos más recientes que entran en la mediana
FACTOR_TOPE = 3  # más de FACTOR_TOPE ritmos sin comprar: va a la lista de perdidos
TOPE_DIAS = 365  # o más de estos días, sea cual sea su ritmo

DIAS_SEMANA = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


@dataclass(frozen=True)
class DeudaAbierta:
    pedido_id: int
    cliente: str
    empresa: str
    vencimiento: date | None
    saldo: Decimal | None  # None = sin monto cargado
    pagada_sin_registrar: bool


@dataclass(frozen=True)
class ComprasPar:
    """Compras de un cliente a una empresa."""

    cliente_id: int
    cliente: str
    empresa: str
    dias: list[date]  # distintos, ascendentes y hasta hoy


class Deuda(BaseModel):
    cliente: str
    empresa: str
    vencimiento: str = Field(description="Fecha AAAA-MM-DD")
    dias_vencida: int = Field(description="0 si vence hoy; negativo si todavía faltan días")
    vence_texto: str = Field(description="Cuándo vence, listo para mostrar")
    monto_cargado: bool = Field(description="false: la deuda existe pero no tiene monto")
    monto_ars: str | None = Field(
        description="Saldo pendiente en pesos argentinos, punto decimal y dos centavos"
    )
    monto_texto: str = Field(description="Monto listo para mostrar")


class GrupoDeudas(BaseModel):
    titulo: str = Field(description="Título de la sección, con el período exacto que cubre")
    deudas: list[Deuda]
    cantidad: int
    cantidad_sin_monto: int = Field(description="Deudas que NO estan sumadas en el total")
    total_ars: str = Field(description="Suma de las deudas con monto, ya calculada")
    total_texto: str


class ClienteSinComprar(BaseModel):
    """Un cliente que dejó de comprarle a UNA empresa; puede aparecer una vez por empresa."""

    cliente: str
    empresa: str = Field(description="Empresa a la que no le compra; los demás datos son de ella")
    ultima_compra: str = Field(description="Última compra a esta empresa, AAAA-MM-DD")
    dias_sin_comprar: int = Field(description="Días sin comprarle a esta empresa")
    intervalo_habitual_dias: int = Field(description="Cada cuántos días le compra a esta empresa")
    veces_su_ritmo: float = Field(
        description="dias_sin_comprar / intervalo_habitual_dias, con dos decimales"
    )
    ultima_compra_otra_empresa: str | None = Field(
        description="Última compra a cualquier otra empresa, AAAA-MM-DD; null si no hay ninguna"
    )


class Reporte(BaseModel):
    aviso: str
    generated_at: str = Field(description="Momento exacto en que el servidor genero el reporte")
    fecha: str = Field(description="Dia del reporte en Argentina, AAAA-MM-DD")
    moneda: str
    vencidas: GrupoDeudas
    vencen_hoy: GrupoDeudas
    clientes_sin_comprar: list[ClienteSinComprar] = Field(
        description="Alerta por cliente y empresa: ya llegaron a su ritmo habitual con esa empresa "
        "(1 a 3 veces). Del más atrasado al menos"
    )
    clientes_perdidos: list[ClienteSinComprar] = Field(
        description=f"Pasaron {FACTOR_TOPE} veces su ritmo o {TOPE_DIAS} días. Por cliente y empresa; "
        "ningún par está en las dos listas"
    )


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


def fin_de_hoy(hoy: date) -> date:
    """Como en la app: de viernes a domingo, "hoy" llega hasta el domingo."""
    return hoy + timedelta(days=6 - hoy.weekday()) if hoy.weekday() >= 4 else hoy


def _dia(fecha: date) -> str:
    return f"{DIAS_SEMANA[fecha.weekday()]} {fecha:%d/%m/%Y}"


def _vence_texto(vencimiento: date, hoy: date) -> str:
    dias = (hoy - vencimiento).days
    if dias == 0:
        return "Vence hoy"
    if dias < 0:
        return f"Vence el {_dia(vencimiento)}"
    return f"Venció el {_dia(vencimiento)}, hace {dias} día{'s' if dias > 1 else ''}"


def _titulo_vencen(hoy: date) -> str:
    fin = fin_de_hoy(hoy)
    if fin == hoy:
        return f"Vencen hoy, {_dia(hoy)}"
    return f"Vencen entre hoy, {_dia(hoy)}, y el {_dia(fin)}"


def _agrupar(titulo: str, filas: list[DeudaAbierta], hoy: date) -> GrupoDeudas:
    filas = sorted(filas, key=lambda f: (f.vencimiento, f.cliente.casefold(), f.pedido_id))
    total = sum((f.saldo for f in filas if f.saldo is not None), Decimal(0))
    return GrupoDeudas(
        titulo=titulo,
        deudas=[
            Deuda(
                cliente=f.cliente,
                empresa=f.empresa,
                vencimiento=f.vencimiento.isoformat(),
                dias_vencida=(hoy - f.vencimiento).days,
                vence_texto=_vence_texto(f.vencimiento, hoy),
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


def _clientes(
    compras: list[ComprasPar], hoy: date
) -> tuple[list[ClienteSinComprar], list[ClienteSinComprar], int]:
    """(sin comprar, perdidos, cuántos pares no tienen compras suficientes para tener ritmo)."""
    ultimas: dict[int, list[date]] = {}
    for compra in compras:
        ultimas.setdefault(compra.cliente_id, []).append(compra.dias[-1])

    alerta, perdidos, sin_ritmo = [], [], 0
    for compra in compras:
        intervalo = ritmo(compra.dias)
        if intervalo is None:
            sin_ritmo += 1
            continue
        dias = (hoy - compra.dias[-1]).days
        otras = ultimas[compra.cliente_id].copy()
        otras.remove(compra.dias[-1])
        fila = ClienteSinComprar(
            cliente=compra.cliente,
            empresa=compra.empresa,
            ultima_compra=compra.dias[-1].isoformat(),
            dias_sin_comprar=dias,
            intervalo_habitual_dias=intervalo,
            veces_su_ritmo=round(dias / intervalo, 2),
            ultima_compra_otra_empresa=max(otras).isoformat() if otras else None,
        )
        if dias > min(FACTOR_TOPE * intervalo, TOPE_DIAS):
            perdidos.append(fila)
        elif dias >= intervalo:
            alerta.append(fila)
    return sorted(alerta, key=_mas_atrasado), sorted(perdidos, key=_mas_atrasado), sin_ritmo


def _mas_atrasado(f: ClienteSinComprar):
    ratio = Fraction(f.dias_sin_comprar, f.intervalo_habitual_dias)
    return (-ratio, -f.dias_sin_comprar, f.cliente.casefold(), f.empresa.casefold())


def _aviso(
    hoy: date, sin_vencimiento: int, pagadas: int, alerta: int, perdidos: int, sin_ritmo: int
) -> str:
    """Explica los grupos y dice qué quedó afuera, para que un reporte corto no parezca completo."""
    partes = ["Datos reales de la app, solo lectura."]
    if fin_de_hoy(hoy) != hoy:
        partes.append(
            "vencen_hoy incluye lo que vence hasta el domingo: mirar la fecha de cada deuda."
        )
    if alerta or perdidos:
        partes.append(
            "Los clientes sin comprar y perdidos se cuentan por empresa: dejaron de comprarle a "
            "esa empresa, no necesariamente a todas."
        )
    if alerta:
        partes.append(
            f"Sin comprar: {alerta}, ya llegaron a su ritmo habitual con esa empresa; conviene "
            "contactarlos."
        )
    if perdidos:
        partes.append(
            f"Perdidos: {perdidos}, pasaron {FACTOR_TOPE} veces su ritmo o {TOPE_DIAS} días sin "
            "comprar; van aparte."
        )
    if sin_ritmo:
        partes.append(
            f"Pares cliente-empresa con menos de {MIN_DIAS} días de compra, sin ritmo calculable, "
            f"no listados: {sin_ritmo}."
        )
    if sin_vencimiento:
        partes.append(f"Deudas sin fecha de vencimiento, no listadas: {sin_vencimiento}.")
    if pagadas:
        partes.append(f"Pedidos ya pagados sin marcar como cobrados, no listados: {pagadas}.")
    return " ".join(partes)


def dia_argentino(ahora: datetime) -> date:
    if ahora.tzinfo is None:
        raise ValueError("ahora debe tener zona horaria")
    return ahora.astimezone(TZ).date()


def armar_reporte(
    ahora: datetime, deudas: list[DeudaAbierta], compras: list[ComprasPar]
) -> Reporte:
    """`ahora` debe tener zona horaria; el día se decide siempre en hora argentina."""
    hoy = dia_argentino(ahora)
    abiertas = [d for d in deudas if not d.pagada_sin_registrar]
    con_fecha = [d for d in abiertas if d.vencimiento is not None]
    alerta, perdidos, sin_ritmo = _clientes(compras, hoy)
    fin = fin_de_hoy(hoy)
    return Reporte(
        aviso=_aviso(
            hoy,
            sin_vencimiento=len(abiertas) - len(con_fecha),
            pagadas=len(deudas) - len(abiertas),
            alerta=len(alerta),
            perdidos=len(perdidos),
            sin_ritmo=sin_ritmo,
        ),
        generated_at=ahora.astimezone(TZ).isoformat(timespec="seconds"),
        fecha=hoy.isoformat(),
        moneda="ARS",
        vencidas=_agrupar("Vencidas", [d for d in con_fecha if d.vencimiento < hoy], hoy),
        vencen_hoy=_agrupar(
            _titulo_vencen(hoy), [d for d in con_fecha if hoy <= d.vencimiento <= fin], hoy
        ),
        clientes_sin_comprar=alerta,
        clientes_perdidos=perdidos,
    )
