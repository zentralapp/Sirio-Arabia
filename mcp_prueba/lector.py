"""Abre un PDF o una imagen en un proceso aparte. Lo lanza documentos.py; no se importa.

El archivo lo subió un tercero y pdfium y Pillow son código nativo: si uno está mal hecho, se cae o se
corta este proceso y no el servidor. Recibe el archivo por stdin y el pedido (JSON) como argumento, y
devuelve un JSON. No recibe contraseñas ni la URL de la base.
"""

import base64
import io
import json
import resource
import sys
import time

MAX_PAGINAS = 400
MAX_TEXTO_PAGINA = 40_000
MAX_TEXTO_TOTAL = 3_000_000
MAX_PIXELES = 60_000_000
MAX_MEMORIA = 1_000_000_000
MAX_CPU_S = 40
SIN_EMPEZAR_OTRA_S = 8  # pasado esto no se dibuja otra página: van las que ya están
# Más resolución primero: para leer un precio importa más que la calidad del JPEG.
LADOS = (1568, 1400, 1200, 1000, 800, 600, 450)
CALIDADES = (75, 55, 40, 30)
SOLAPE = 0.55  # cada mitad se pasa un poco del medio, para no partir un renglón


class Ilegible(Exception):
    """El argumento es un código que documentos.py traduce."""


def abrir_pdf(datos: bytes):
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(datos)
        if not len(pdf):
            raise Ilegible("danado")
        return pdf
    except pdfium.PdfiumError as e:
        raise Ilegible("clave" if e.err_code == pdfium.raw.FPDF_ERR_PASSWORD else "danado") from None


def abrir_imagen(datos: bytes):
    from PIL import Image, ImageOps

    try:
        imagen = Image.open(io.BytesIO(datos), formats=("JPEG", "PNG", "WEBP", "GIF", "TIFF", "BMP"))
    except Exception:
        raise Ilegible("formato") from None
    if imagen.width * imagen.height > MAX_PIXELES:
        raise Ilegible("grande")
    try:
        imagen.draft("RGB", (3200, 3200))  # un JPEG enorme se achica mientras se lee
        return ImageOps.exif_transpose(imagen).convert("RGB")
    except Exception:
        raise Ilegible("danado") from None


def textos(datos: bytes) -> dict:
    if not datos.startswith(b"%PDF") and b"%PDF-" not in datos[:1024]:
        abrir_imagen(datos)
        return {"total": 1, "paginas": [{"texto": "", "imagenes": True, "solo_texto": False}]}
    import pypdfium2 as pdfium

    pdf = abrir_pdf(datos)
    paginas, usado = [], 0
    for i in range(min(len(pdf), MAX_PAGINAS)):
        try:
            pagina = pdf[i]
            texto = por_renglones(pagina.get_textpage())
            tipos = {o.type for o in pagina.get_objects(max_depth=3)}
        except pdfium.PdfiumError:
            texto, tipos = "", {pdfium.raw.FPDF_PAGEOBJ_IMAGE}
        paginas.append({
            "texto": texto[:MAX_TEXTO_PAGINA],
            "cortada": len(texto) > MAX_TEXTO_PAGINA,
            "imagenes": pdfium.raw.FPDF_PAGEOBJ_IMAGE in tipos,
            "solo_texto": tipos <= {pdfium.raw.FPDF_PAGEOBJ_TEXT},
        })  # fmt: skip
        usado += len(texto)
        if usado > MAX_TEXTO_TOTAL:
            break
    return {"total": len(pdf), "paginas": paginas}


def por_renglones(tp) -> str:
    """El texto como se ve: los pedazos de un mismo renglón juntos y de izquierda a derecha.

    pdfium lo da en el orden en que el programa que armó el PDF lo escribió, y hay tablas escritas por
    columnas: ahí el código o el precio sale lejos de su producto. " | " marca un hueco grande.
    """
    import pypdfium2 as pdfium

    crudo = tp.get_text_range()
    if tp.count_chars() != len(crudo):  # sin una posición por letra no se puede ordenar
        return crudo
    pedazos, actual, caja = [], None, None  # [texto, izquierda, abajo, derecha, arriba]
    for i, letra in enumerate(crudo):
        if letra in "\r\n":
            actual = None
            continue
        if letra.isspace():
            if actual:
                actual[0] += " "
            continue
        anterior, caja = caja, tp.get_charbox(i, loose=True)
        izq, abajo, der, arriba = caja
        girada = 0.1 < pdfium.raw.FPDFText_GetCharAngle(tp, i) < 6.18  # texto vertical o en curva: se deja como viene
        if actual and (girada or caja == anterior):  # las letras de una ligadura ("fl") comparten la caja
            actual[0] += letra
        elif actual and -(arriba - abajo) / 2 < izq - actual[3] < arriba - abajo:
            actual[0] += letra
            actual[1:] = [min(actual[1], izq), min(actual[2], abajo), max(actual[3], der), max(actual[4], arriba)]
        else:
            actual = [letra, izq, abajo, der, arriba]
            pedazos.append(actual)
    renglones = []  # (centro, alto, pedazos)
    for p in sorted(pedazos, key=lambda p: -(p[2] + p[4])):
        centro, alto = (p[2] + p[4]) / 2, p[4] - p[2]
        if renglones and renglones[-1][0] - centro < 0.4 * min(alto, renglones[-1][1]):
            renglones[-1][2].append(p)
        else:
            renglones.append((centro, alto, [p]))
    return "\n".join(" | ".join(p[0].strip() for p in sorted(r[2], key=lambda p: p[1])) for r in renglones)


def imagenes(datos: bytes, pedidas: list[tuple[int, int]], zona: str) -> dict:
    """`pedidas`: (página, máximo de caracteres en base64)."""
    es_pdf = b"%PDF-" in datos[:1024]
    original = abrir_pdf(datos) if es_pdf else abrir_imagen(datos)
    salida, inicio = [], time.monotonic()
    for numero, maximo in pedidas:
        if salida and time.monotonic() - inicio > SIN_EMPEZAR_OTRA_S:
            break
        # Se dibuja una sola vez, en grande: una página con fotos pesadas tarda varios segundos.
        grande = dibujar(original[numero - 1] if es_pdf else original, zona, LADOS[0], es_pdf)
        for lado in LADOS:
            imagen = grande.copy()
            imagen.thumbnail((lado, lado))
            if entra := comprimir(imagen, maximo):
                break
        else:
            raise Ilegible("grande")
        salida.append({"pagina": numero, "tipo": entra[0], "datos": entra[1], "reducida": lado < 1000})
    return {"imagenes": salida}


def comprimir(imagen, maximo: int) -> tuple[str, str] | None:
    """(tipo, base64) de la primera versión que entra en `maximo`, o None.

    Una tabla limpia pesa 5 a 8 veces menos en PNG de 8 grises que en JPEG, y así entra en la
    resolución más alta; una foto o un escaneo con ruido, al revés.
    """
    versiones = [("PNG", {})] + [("JPEG", {"quality": c}) for c in CALIDADES]
    for formato, opciones in versiones:
        buffer = io.BytesIO()
        version = imagen.convert("L").quantize(8) if formato == "PNG" else imagen
        version.save(buffer, formato, optimize=True, **opciones)
        if buffer.tell() * 4 / 3 + 4 <= maximo:
            return f"image/{formato.lower()}", base64.b64encode(buffer.getvalue()).decode()
    return None


def dibujar(original, zona: str, lado: int, es_pdf: bool):
    ancho, alto = original.get_size() if es_pdf else original.size
    if ancho <= 0 or alto <= 0 or max(ancho, alto) > 100 * min(ancho, alto):
        raise Ilegible("danado")
    escala = lado / max(ancho, alto * (1 if zona == "completa" else SOLAPE))
    if es_pdf:
        imagen = original.render(scale=escala).to_pil().convert("RGB")
    elif escala < 1:
        imagen = original.resize((max(1, round(ancho * escala)), max(1, round(alto * escala))))
    else:
        imagen = original
    if zona == "completa":
        return imagen
    corte = round(imagen.height * SOLAPE)
    desde = 0 if zona == "arriba" else imagen.height - corte
    return imagen.crop((0, desde, imagen.width, desde + corte))


def main() -> None:
    for limite, valor in ((resource.RLIMIT_AS, MAX_MEMORIA), (resource.RLIMIT_CPU, MAX_CPU_S),
                          (resource.RLIMIT_CORE, 0)):  # fmt: skip
        try:
            resource.setrlimit(limite, (valor, valor))
        except (ValueError, OSError):
            pass  # macOS no deja limitar la memoria; en Linux, donde corre, sí
    pedido = json.loads(sys.argv[1])
    datos = sys.stdin.buffer.read()
    try:
        r = textos(datos) if pedido["accion"] == "textos" else imagenes(
            datos, pedido["paginas"], pedido["zona"])  # fmt: skip
    except Ilegible as e:
        r = {"error": e.args[0]}
    except MemoryError:
        r = {"error": "grande"}
    json.dump(r, sys.stdout)


if __name__ == "__main__":
    main()
