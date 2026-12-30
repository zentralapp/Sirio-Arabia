"""Lee la planilla de productos que el usuario subió para una empresa (CSV o Excel).

Mismo criterio que backend/utils/company_products.py: primera hoja, la primera fila son los títulos y
todo se trata como texto. Las columnas son las del archivo: no se interpreta cuál es el precio.
"""

import csv
import io
import zipfile
from pathlib import PurePath

from openpyxl import load_workbook

from comun import ErrorDeUso
from reporte import limpiar

MAX_BYTES = 15_000_000
MAX_BYTES_DESCOMPRIMIDO = 150_000_000
MAX_FILAS = 50_000
MAX_COLUMNAS = 40
MAX_CELDA = 200

EXTENSIONES = (".csv", ".xlsx")

ILEGIBLE = "La planilla de productos está cargada, pero no se pudo leer: puede estar dañada."


def _extension(archivo: str | None) -> str:
    return PurePath((archivo or "").strip()).suffix.lower()


def formato_legible(archivo: str | None) -> bool:
    return _extension(archivo) in EXTENSIONES


def leer_planilla(archivo: str, contenido: bytes) -> tuple[list[str], list[list[str]], bool]:
    """(columnas, filas, recortada). `recortada`: tenía más filas o columnas que el máximo."""
    extension = _extension(archivo)
    if extension not in EXTENSIONES:
        raise ErrorDeUso(
            f"La planilla está en un formato que no se puede leer ({limpiar(extension) or 'sin extensión'}). "
            "Hay que volver a subirla en la app como .xlsx o .csv."
        )
    try:
        crudas = _csv(contenido) if extension == ".csv" else _xlsx(contenido)
        filas, recortada = [], False
        for cruda in crudas:
            celdas = [_celda(c) for c in cruda]
            if not any(celdas):
                continue
            if len(filas) > MAX_FILAS:
                recortada = True
                break
            filas.append(celdas)
    except ErrorDeUso:
        raise
    except Exception:
        # Cualquier archivo roto: el detalle puede traer contenido, así que no se propaga.
        raise ErrorDeUso(ILEGIBLE) from None
    if not filas:
        return [], [], False
    ancho = max(max(i for i, c in enumerate(f) if c) + 1 for f in filas)
    recortada = recortada or ancho > MAX_COLUMNAS
    ancho = min(ancho, MAX_COLUMNAS)
    filas = [(f + [""] * ancho)[:ancho] for f in filas]
    return _titulos(filas[0]), filas[1:], recortada


def _csv(contenido: bytes):
    try:
        plano = contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        plano = contenido.decode("cp1252", errors="replace")  # lo que exporta Excel en Windows
    primera = next((r for r in plano.splitlines() if r.strip()), "")
    separador = max(",;\t", key=primera.count)
    return csv.reader(io.StringIO(plano, newline=""), delimiter=separador)


def _xlsx(contenido: bytes):
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_BYTES_DESCOMPRIMIDO:
            raise ErrorDeUso("La planilla de productos es demasiado grande para leerla desde acá.")
    libro = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    hoja = libro.worksheets[0]
    hoja.reset_dimensions()  # algunos programas guardan mal el tamaño y se perderían filas
    return hoja.iter_rows(values_only=True)


def _celda(valor) -> str:
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    limpia = limpiar(str(valor))
    return limpia if len(limpia) <= MAX_CELDA else limpia[:MAX_CELDA].rstrip() + "…"


def _titulos(fila: list[str]) -> list[str]:
    vistos: dict[str, int] = {}
    titulos = []
    for celda in fila:
        base = celda or "(sin nombre)"
        vistos[base] = vistos.get(base, 0) + 1
        titulos.append(base if vistos[base] == 1 else f"{base} ({vistos[base]})")
    return titulos
