"""Piezas que comparten las herramientas de consulta: fechas, textos, montos, páginas y nombres."""

import difflib
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import TypeVar

from psycopg import Connection
from pydantic import BaseModel, Field

from reporte import TZ, formato_ars, limpiar, nombre_cliente, nombre_empresa

LIMITE_DEFECTO = 25
LIMITE_MAXIMO = 100
# Caracteres por copia del resultado. Viaja dos veces (texto y structuredContent) y Claude documenta
# un máximo de unos 150.000: con las dos copias queda siempre por debajo.
PRESUPUESTO = 55_000
MAX_CANDIDATOS = 15
MAX_NOMBRE = 200


class ErrorDeUso(Exception):
    """Pedido que no se puede cumplir. El mensaje va tal cual a Claude: sin SQL ni datos internos."""


@dataclass(frozen=True)
class Momento:
    """El instante de la llamada: todo lo que depende de "hoy" sale de acá."""

    ahora: datetime

    @property
    def hoy(self) -> date:
        return self.ahora.astimezone(TZ).date()

    @property
    def utc(self) -> datetime:
        """Sin zona, como datetime.utcnow() en LogisticsStatus.status de la app."""
        return self.ahora.astimezone(timezone.utc).replace(tzinfo=None)

    @property
    def params(self) -> dict:
        return {"hoy": self.hoy, "utc": self.utc}


class Respuesta(BaseModel):
    aviso: str = Field(description="Aclaraciones que hay que tener en cuenta al responder")
    generated_at: str = Field(description="Momento en que el servidor leyó la base")
    fecha: str = Field(description="Día de hoy en Argentina, AAAA-MM-DD")


class Paginado(BaseModel):
    total: int = Field(description="Filas que cumplen los filtros, contando las que no vinieron")
    desde_fila: int
    devueltas: int
    hay_mas: bool = Field(description="true: faltan filas; no presentes esta lista como completa")
    siguiente: int | None = Field(description="desde_fila para pedir lo que sigue; null si no hay más")


def cabecera(momento: Momento, *avisos: str | None) -> dict:
    return {
        "aviso": " ".join(["Datos reales de la app, solo lectura.", *(a for a in avisos if a)]),
        "generated_at": momento.ahora.astimezone(TZ).isoformat(timespec="seconds"),
        "fecha": momento.hoy.isoformat(),
    }


# ---------------------------------------------------------------- validación


def validar_pagina(limite: int, desde_fila: int) -> None:
    if not 1 <= limite <= LIMITE_MAXIMO:
        raise ErrorDeUso(f"limite tiene que estar entre 1 y {LIMITE_MAXIMO}.")
    if not 0 <= desde_fila <= 1_000_000:
        raise ErrorDeUso("desde_fila tiene que ser 0 o el valor de 'siguiente' de la respuesta anterior.")


def validar_opcion(parametro: str, valor: str, opciones: tuple[str, ...]) -> str:
    limpio = normalizar(valor).replace(" ", "_")
    if limpio not in opciones:
        raise ErrorDeUso(f"{parametro} no es válido. Opciones: {', '.join(opciones)}.")
    return limpio


def validar_fecha(parametro: str, valor: str | None) -> date | None:
    if valor is None or not valor.strip():
        return None
    try:
        return datetime.strptime(valor.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ErrorDeUso(
            f"{parametro} tiene que ser una fecha real con formato AAAA-MM-DD, por ejemplo 2026-03-31."
        ) from None


def validar_rango(nombre_desde: str, desde: str | None, nombre_hasta: str, hasta: str | None):
    d, h = validar_fecha(nombre_desde, desde), validar_fecha(nombre_hasta, hasta)
    if d and h and d > h:
        raise ErrorDeUso(f"{nombre_desde} no puede ser posterior a {nombre_hasta}.")
    return d, h


# ---------------------------------------------------------------- textos, fechas y montos


def normalizar(texto: str | None) -> str:
    """Minúsculas, sin acentos y con espacios simples: para comparar nombres."""
    plano = unicodedata.normalize("NFKD", limpiar(texto))
    return " ".join("".join(ch for ch in plano if not unicodedata.combining(ch)).casefold().split())


def coincide(buscado: str, *campos: str | None) -> bool:
    """Todas las palabras buscadas aparecen, en cualquier orden."""
    donde = normalizar(" ".join(c or "" for c in campos))
    return all(palabra in donde for palabra in normalizar(buscado).split())


def texto(valor: str | None, largo: int = 500) -> str | None:
    """Texto libre de la base: sin caracteres invisibles, con sus renglones, y cortado con aviso."""
    renglones = [limpiar(r) for r in (valor or "").splitlines()]
    limpio = "\n".join(r for r in renglones if r)
    if len(limpio) > largo:
        limpio = limpio[:largo].rstrip() + "… [texto cortado]"
    return limpio or None


def iso(dia: date | datetime | None) -> str | None:
    if dia is None:
        return None
    return (dia.date() if isinstance(dia, datetime) else dia).isoformat()


def ars(monto: Decimal | None) -> str | None:
    return None if monto is None else f"{monto:.2f}"


def ars_texto(monto: Decimal | None) -> str:
    return "Sin monto cargado" if monto is None else formato_ars(monto)


# ---------------------------------------------------------------- páginas

Fila = TypeVar("Fila", bound=BaseModel)


def _largo(fila) -> int:
    if isinstance(fila, BaseModel):
        return len(fila.model_dump_json()) + 1
    return sum(len(str(celda)) + 6 for celda in fila) + 4


def paginar(filas: list[Fila], total: int, desde_fila: int) -> tuple[list[Fila], Paginado]:
    """Corta la página si pasa el presupuesto; `siguiente` apunta a la primera fila que faltó."""
    usado, entran = 0, []
    for fila in filas:
        usado += _largo(fila)
        if entran and usado > PRESUPUESTO:
            break
        entran.append(fila)
    fin = desde_fila + len(entran)
    hay_mas = bool(entran) and fin < total
    return entran, Paginado(
        total=total,
        desde_fila=desde_fila,
        devueltas=len(entran),
        hay_mas=hay_mas,
        siguiente=fin if hay_mas else None,
    )


# ---------------------------------------------------------------- clientes y empresas por nombre


@dataclass(frozen=True)
class Entidad:
    id: int
    nombre: str
    archivada: bool
    alias: tuple[str, ...]  # nombres normalizados que cuentan como coincidencia exacta


def leer_clientes(conn: Connection) -> list[Entidad]:
    filas = conn.execute(
        "SELECT cliente_id, razon_social, fantasia, archivado FROM mcp.cliente ORDER BY cliente_id"
    )
    return [
        _entidad(f["cliente_id"], nombre_cliente(f["razon_social"], f["fantasia"]), f["archivado"],
                 f["razon_social"], f["fantasia"])
        for f in filas
    ]  # fmt: skip


def leer_empresas(conn: Connection) -> list[Entidad]:
    filas = conn.execute(
        "SELECT empresa_id, empresa, marca, archivada FROM mcp.empresa ORDER BY empresa_id"
    )
    return [
        _entidad(f["empresa_id"], nombre_empresa(f["empresa"], f["marca"]), f["archivada"],
                 f["empresa"], f["marca"])
        for f in filas
    ]  # fmt: skip


def _entidad(id_: int, nombre: str, archivada: bool, *alias: str | None) -> Entidad:
    normales = (normalizar(a) for a in (nombre, *alias))
    return Entidad(id_, nombre, archivada, tuple(a for a in normales if a and a not in ("none", "-")))


def resolver(entidades: list[Entidad], tipo: str, nombre: str | None, id_: int | None) -> Entidad | None:
    """La entidad pedida por id o por nombre; None si no se pidió ninguna.

    Si el nombre es ambiguo no elige: devuelve los candidatos en el error.
    """
    if id_ is not None:
        for e in entidades:
            if e.id == id_:
                return e
        raise ErrorDeUso(f"No existe {tipo} con {tipo}_id {id_}. Buscá por nombre para ver el id correcto.")
    if nombre is None or not nombre.strip():
        return None
    if len(nombre) > MAX_NOMBRE or not normalizar(nombre):
        raise ErrorDeUso(f"El nombre de {tipo} no sirve para buscar: mandá una parte del nombre.")
    buscado = normalizar(nombre)
    hallados = [e for e in entidades if buscado in e.alias]
    if len(hallados) != 1:
        hallados = hallados or [e for e in entidades if coincide(buscado, e.nombre)]
    if len(hallados) == 1:
        return hallados[0]
    if hallados:
        lista = _candidatos(hallados[:MAX_CANDIDATOS])
        resto = len(hallados) - MAX_CANDIDATOS
        raise ErrorDeUso(
            f"Hay {len(hallados)} coincidencias para {tipo}: {lista}"
            f"{f'; y {resto} más' if resto > 0 else ''}. No elijas por tu cuenta: preguntá cuál es y "
            f"volvé a llamar con {tipo}_id."
        )
    por_alias = {a: e for e in entidades for a in e.alias}
    parecidos = [por_alias[a] for a in difflib.get_close_matches(buscado, por_alias, n=5, cutoff=0.6)]
    sugerencia = f" Parecidos: {_candidatos(dict.fromkeys(parecidos))}." if parecidos else ""
    raise ErrorDeUso(f"No encontré {tipo} con ese nombre.{sugerencia}")


def _candidatos(entidades) -> str:
    return "; ".join(
        f"{e.nombre}{' [en archivo]' if e.archivada else ''} (id {e.id})" for e in entidades
    )


def exigir(entidad: Entidad | None, tipo: str) -> Entidad:
    if entidad is None:
        raise ErrorDeUso(f"Falta indicar {tipo} (nombre) o {tipo}_id.")
    return entidad
