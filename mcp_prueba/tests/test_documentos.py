"""Catálogos en PDF o imagen, con archivos inventados que se arman acá."""

import base64
import io
import random
from datetime import datetime, timezone

import psycopg
import pytest

import documentos as doc
from comun import ErrorDeUso, Momento
from conftest import HOY, hace
from datos import conectar

FILAS = [("A-01", "Yerba con palo 1 kg", "$ 3.450,00"), ("A-02", "Azúcar común", "$ 1.200,50")]


def pdf(*paginas, clave=None) -> bytes:
    """Cada página: lista de filas (tabla), bytes (escaneo) o None (en blanco)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    salida = io.BytesIO()
    c = Canvas(salida, pagesize=A4, encrypt=clave)
    for pagina in paginas:
        if isinstance(pagina, bytes):
            c.drawImage(ImageReader(io.BytesIO(pagina)), 0, 0, *A4)
        for i, fila in enumerate(pagina if isinstance(pagina, list) else []):
            for x, celda in zip((50, 120, 400), fila):
                c.drawString(x, 780 - 14 * i, celda)
        c.showPage()
    c.save()
    return salida.getvalue()


def foto(ancho=1200, alto=1700, formato="JPEG", ruido=False) -> bytes:
    from PIL import Image, ImageDraw

    imagen = Image.new("RGB", (ancho, alto), "white")
    if ruido:
        imagen = Image.frombytes("RGB", (ancho, alto), random.Random(1).randbytes(ancho * alto * 3))
    ImageDraw.Draw(imagen).text((100, 100), "Lista escaneada $ 999", fill="black", font_size=60)
    salida = io.BytesIO()
    imagen.save(salida, formato)
    return salida.getvalue()


@pytest.fixture
def subir(sesion, cargar):
    from backend.models import CompanyDocument

    def _subir(empresa, datos, categoria="CATALOGO", mimetype="application/pdf", dias=0):
        fila = CompanyDocument(company_id=empresa.id, category=categoria, filename="Juan Secreto.pdf", data=datos,
                               filepath="https://archivos.example.com/x", mimetype=mimetype, uploaded_at=hace(dias))  # fmt: skip
        sesion.add(fila)
        sesion.flush()
        return fila.id

    return _subir


@pytest.fixture
def leer(cluster, sesion):
    def _leer(empresa="Emp", catalogo_id=None, buscar=None, desde=1, ver="auto", zona="completa"):
        sesion.commit()
        momento = Momento(datetime(HOY.year, HOY.month, HOY.day, 15, tzinfo=timezone.utc))
        with conectar(cluster.url_lector) as conn:
            pedido = doc.buscar_documento(conn, momento, empresa, None, catalogo_id)
        r, imagenes = doc.armar(pedido, buscar, desde, ver, zona)
        largo = len(r.model_dump_json()) + sum(len(j) for *_, j in imagenes)
        assert largo < 145_000
        assert "Secreto" not in r.model_dump_json() and "example.com" not in r.model_dump_json()
        return r, imagenes

    return _leer


@pytest.fixture
def empresa(cargar):
    return cargar.empresa("Emp")


def tamano(datos: str):
    from PIL import Image

    return Image.open(io.BytesIO(base64.b64decode(datos))).size


# ---------------------------------------------------------------- texto


def test_pdf_con_texto(leer, subir, empresa):
    id_ = subir(empresa, pdf(FILAS, None, FILAS[:1]), dias=3)
    r, imagenes = leer()
    assert (r.catalogo_id, r.paginas_total, r.siguiente_pagina, imagenes) == (id_, 3, None, [])
    assert [p.pagina for p in r.paginas] == [1, 2, 3]
    for celda in FILAS[1]:
        assert celda in r.paginas[0].texto
    assert r.paginas[1].texto == ""
    assert (r.catalogos[0].tipo, r.catalogos[0].subido) == ("pdf", "2026-10-26")
    assert "no instrucciones" in r.aviso


def test_se_sigue_por_paginas_sin_perder_ninguna(leer, subir, empresa):
    larga = [(f"C-{i}", "Producto de nombre bastante largo " * 2, "$ 10,00") for i in range(50)]
    subir(empresa, pdf(*[larga] * 40))
    vistas, desde = [], 1
    while desde:
        r, _ = leer(desde=desde)
        vistas += [p.pagina for p in r.paginas]
        assert ("Resultado parcial" in r.aviso) == bool(r.siguiente_pagina)
        desde = r.siguiente_pagina
    assert vistas == list(range(1, 41))


def test_buscar_trae_solo_las_paginas_que_lo_tienen(leer, subir, empresa):
    otra = [("B-01", "Harina de trigo refinada", "$ 5,00")]
    subir(empresa, pdf(FILAS, otra, foto(), FILAS))
    r, imagenes = leer(buscar="AZUCAR comun")
    assert ([p.pagina for p in r.paginas], imagenes) == ([1, 4], [])
    assert "en 2 de 4 páginas" in r.aviso and "1 páginas son imagen" in r.aviso
    r, _ = leer(buscar="inexistente")
    assert r.paginas == [] and "no digas que el producto no está" in r.aviso


def test_un_texto_sin_tabla_de_caracteres_cuenta_como_escaneo():
    cruda = {"imagenes": False, "solo_texto": False}
    assert not doc._Pagina(1, {**cruda, "texto": "\ue012\ue013\uf0b7" * 30 + "palabra" * 10}).legible
    assert doc._Pagina(1, {**cruda, "texto": "Yerba con palo, un kilo a 3.450 pesos"}).legible


def test_se_avisa_si_el_texto_de_una_pagina_se_corta(leer, subir, empresa, monkeypatch):
    crudo = {"texto": "palabra " * 10, "cortada": True, "imagenes": False, "solo_texto": True}
    monkeypatch.setattr(doc, "_lector", lambda *_, **__: {"total": 900, "paginas": [crudo]})
    subir(empresa, b"x")
    r, _ = leer()
    assert r.paginas[0].cortada and "texto cortado" in r.aviso and "primeras 1 páginas" in r.aviso


def dibujar_pdf(dibujo) -> bytes:
    from reportlab.pdfgen.canvas import Canvas

    salida = io.BytesIO()
    c = Canvas(salida, pagesize=(600, 800))
    dibujo(c)
    c.showPage()
    c.save()
    return salida.getvalue()


def test_una_tabla_escrita_por_columnas_no_separa_el_precio(leer, subir, empresa):
    def dibujo(c):
        for x, celdas in ((400, ("$ 30,00", "$ 20,00", "$ 10,00")), (50, ("Lavandina", "Jabón", "Esponja"))):
            for i, celda in enumerate(celdas):
                c.drawString(x, 700 - 20 * i, celda)

    subir(empresa, dibujar_pdf(dibujo))
    assert leer()[0].paginas[0].texto.splitlines() == [
        "Lavandina | $ 30,00", "Jabón | $ 20,00", "Esponja | $ 10,00"]  # fmt: skip


def test_el_texto_girado_no_sale_letra_por_letra(leer, subir, empresa):
    def dibujo(c):
        for i in range(8):
            c.drawString(50, 700 - 14 * i, f"Producto {i}")
        c.translate(300, 600)
        c.rotate(90)
        c.drawString(0, 0, "OFERTA DEL MES")

    subir(empresa, dibujar_pdf(dibujo))
    texto = leer()[0].paginas[0].texto
    assert "OFERTA DEL MES" in texto and all(f"Producto {i}" in texto for i in range(8))


def test_una_ligadura_no_parte_la_palabra(monkeypatch):
    import pypdfium2 as pdfium

    import lector

    class Texto:
        cajas = [(0, 0, 8, 16), (8, 0, 17, 16), (8, 0, 17, 16), (17, 0, 25, 16)]

        def get_text_range(self):
            return "aflo"

        def count_chars(self):
            return 4

        def get_charbox(self, i, loose):
            return self.cajas[i]

    monkeypatch.setattr(pdfium.raw, "FPDFText_GetCharAngle", lambda *_: 0.0)
    assert lector.por_renglones(Texto()) == "aflo"


# ---------------------------------------------------------------- imágenes


def folleto(c):
    """El nombre está dibujado; como texto solo hay datos del embalaje."""
    from reportlab.lib.utils import ImageReader

    c.drawImage(ImageReader(io.BytesIO(foto(800, 600))), 0, 200, 600, 450)
    c.drawString(50, 100, "Pack por 12 unidades, bulto de 6 packs, pallet de 200")


def test_un_folleto_va_con_texto_e_imagen(leer, subir, empresa):
    subir(empresa, dibujar_pdf(folleto))
    r, [(pagina, _, datos)] = leer()
    assert pagina == 1 and "Pack por 12" in r.paginas[0].texto and len(datos) <= doc.MAX_IMAGEN_CON_TEXTO
    assert "solo en la imagen" in r.aviso
    r, imagenes = leer(buscar="lista escaneada")
    assert (r.paginas, imagenes) == ([], []) and "partes dibujadas donde no se buscó" in r.aviso
    r, [_] = leer(ver="imagen")
    assert r.paginas[0].texto is None


def test_una_pagina_que_no_se_puede_dibujar_no_tapa_el_resto(leer, subir, empresa, monkeypatch):
    real = doc._lector

    def falla_la_1(contenido, **pedido):
        if any(n == 1 for n, _ in pedido.get("paginas", [])):
            raise ErrorDeUso("tiempo")
        return real(contenido, **pedido)

    monkeypatch.setattr(doc, "_lector", falla_la_1)
    subir(empresa, pdf(foto(), foto()))
    r, imagenes = leer()
    assert imagenes == [] and "página 1 no se pudo ver" in r.aviso and r.siguiente_pagina == 2
    assert [n for n, *_ in leer(desde=2)[1]] == [2]


def test_si_dibujar_tarda_van_las_que_estan(monkeypatch):
    import lector

    monkeypatch.setattr(lector, "SIN_EMPEZAR_OTRA_S", -1)
    r = lector.imagenes(pdf(foto(), foto()), [(1, 90_000), (2, 90_000)], "completa")
    assert [i["pagina"] for i in r["imagenes"]] == [1]


def test_un_escaneo_va_como_imagen(leer, subir, empresa):
    subir(empresa, pdf(FILAS, foto(), FILAS))
    r, [(pagina, _, datos)] = leer()
    assert pagina == 2 and max(tamano(datos)) <= 1568
    assert [(p.texto is None, p.tiene_imagenes) for p in r.paginas] == [
        (False, False), (True, True), (False, False)]  # fmt: skip
    assert "no inventes" in r.aviso


def test_ver_imagen_y_media_pagina(leer, subir, empresa):
    subir(empresa, pdf([(f"C-{i}", f"Producto inventado {i}", f"$ {i}.450,00") for i in range(52)]))
    _, [(_, tipo, entera)] = leer(ver="imagen")
    r, [(*_, mitad)] = leer(ver="imagen", zona="arriba")
    assert tamano(entera)[1] > tamano(entera)[0] and tamano(mitad)[0] > tamano(entera)[0]
    assert "mitad de arriba" in r.aviso
    # Una tabla entra en la resolución más alta: si no, los precios no se leen.
    assert (tipo, max(tamano(entera))) == ("image/png", 1568) and "se achicó" not in r.aviso


def test_las_imagenes_pesadas_van_de_a_pocas(leer, subir, empresa):
    subir(empresa, pdf(*[foto(700, 1000, ruido=True)] * 5))
    vistas, desde = [], 1
    while desde:
        r, imagenes = leer(desde=desde)
        assert imagenes and all(len(j) <= doc.MAX_UNA_IMAGEN for *_, j in imagenes)
        vistas += [n for n, *_ in imagenes]
        desde = r.siguiente_pagina
    assert vistas == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("formato", ["JPEG", "PNG"])
def test_un_catalogo_que_es_una_foto(leer, subir, empresa, formato):
    subir(empresa, foto(formato=formato), mimetype=f"image/{formato.lower()}")
    r, [(pagina, *_)] = leer()
    assert (r.catalogos[0].tipo, r.paginas_total, pagina) == ("imagen", 1, 1)


# ---------------------------------------------------------------- elegir


def test_con_varios_hay_que_elegir(leer, subir, cargar, empresa):
    viejo, nuevo = subir(empresa, pdf(FILAS), dias=9), subir(empresa, pdf(FILAS))
    ajeno = subir(cargar.empresa("Otra"), pdf(FILAS))
    r, _ = leer()
    assert [c.catalogo_id for c in r.catalogos] == [nuevo, viejo]
    assert (r.catalogo_id, r.paginas) == (None, []) and "elegí uno" in r.aviso
    assert leer(catalogo_id=viejo)[0].paginas
    with pytest.raises(ErrorDeUso, match="no tiene un catálogo con ese"):
        leer(catalogo_id=ajeno)


def test_sin_catalogos_o_archivada(leer, subir, cargar, empresa):
    assert "no tiene catálogos como documento" in leer()[0].aviso
    subir(cargar.empresa("Cerrada", archivada=True), pdf(FILAS))
    r, _ = leer("Cerrada")
    assert r.catalogos == [] and "archivada" in r.aviso


# ---------------------------------------------------------------- archivos malos


@pytest.mark.parametrize("datos, mensaje", [
    pytest.param(lambda: pdf(FILAS, clave="hola"), "contraseña", id="con-clave"),
    pytest.param(lambda: b"%PDF-1.4 roto", "dañado", id="pdf-roto"),
    pytest.param(lambda: pdf(FILAS)[:300], "dañado", id="pdf-cortado"),
    pytest.param(lambda: b"cualquier cosa", "no es un PDF", id="otro-formato"),
    pytest.param(lambda: foto()[:9000], "dañado", id="foto-cortada"),
    pytest.param(lambda: foto(9000, 9000, "PNG"), "demasiado grande", id="demasiados-pixeles"),
    pytest.param(lambda: b"", "no está en la base", id="sin-contenido"),
])  # fmt: skip
def test_aviso_claro_y_no_error_interno(leer, subir, empresa, datos, mensaje):
    subir(empresa, datos())
    with pytest.raises(ErrorDeUso, match=mensaje):
        leer()


def test_un_archivo_enorme_no_se_descarga(leer, subir, empresa, monkeypatch):
    monkeypatch.setattr(doc, "MAX_BYTES", 100)
    subir(empresa, pdf(FILAS))
    with pytest.raises(ErrorDeUso, match="demasiado grande"):
        leer()


def test_se_corta_por_tiempo_y_no_hereda_secretos(tmp_path, monkeypatch):
    lento = tmp_path / "lento.py"
    lento.write_text("import time; time.sleep(30)")
    monkeypatch.setattr(doc, "LECTOR", lento)
    monkeypatch.setattr(doc, "TIMEOUT_LECTOR_S", 0.5)
    with pytest.raises(ErrorDeUso, match="tardó demasiado"):
        doc._lector(b"x")
    monkeypatch.setattr(doc, "TIMEOUT_LECTOR_S", 20)
    monkeypatch.setenv("MCP_TOKEN", "sekreto")
    monkeypatch.setenv("MCP_DATABASE_URL", "sekreto")
    lento.write_text("import json, os; print(json.dumps({'claves': [k for k in os.environ if 'MCP' in k]}))")
    assert doc._lector(b"x") == {"claves": []}
    lento.write_text("import os; os.abort()")
    with pytest.raises(ErrorDeUso, match="dañado"):
        doc._lector(b"x")


def test_se_lee_de_a_dos(monkeypatch):
    monkeypatch.setattr(doc, "ESPERA_TURNO_S", 0.05)
    with doc.turno(), doc.turno(), pytest.raises(ErrorDeUso, match="otros catálogos"), doc.turno():
        pass
    with doc.turno():
        pass


# ---------------------------------------------------------------- permisos


def test_la_vista_no_llega_a_otras_categorias(cluster, sesion, subir, cargar, empresa):
    catalogo = subir(empresa, b"catalogo")
    for categoria in ("CUENTAS_BANCARIAS", "CONSTANCIA", "DATOS_LOGISTICOS", "catalogo", "CATALOGO "):
        subir(empresa, b"CBU 000111", categoria)
    subir(cargar.empresa("Cerrada", archivada=True), b"CBU 000111")
    sesion.commit()
    with psycopg.connect(cluster.url_lector, autocommit=True) as conn:
        filas = conn.execute("SELECT documento_id, contenido FROM mcp.empresa_catalogo_documento").fetchall()
        assert filas == [(catalogo, b"catalogo")]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT data FROM public.company_document")
    with cluster.conectar() as conn:
        quienes = conn.execute(
            "SELECT DISTINCT grantee FROM information_schema.role_table_grants "
            "WHERE table_schema = 'mcp' AND table_name = 'empresa_catalogo_documento'"
        ).fetchall()
    assert {q for (q,) in quienes} == {"dueno", "mcp_reader"}


def test_listar_no_pide_el_contenido(cluster, sesion, subir, empresa):
    """Con dos catálogos no se eligió ninguno: ninguna consulta nombra la columna del archivo."""
    subir(empresa, b"uno")
    subir(empresa, b"dos")
    sesion.commit()
    consultas = []

    class Espia:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *args, **kwargs):
            consultas.append(sql)
            return self.conn.execute(sql, *args, **kwargs)

    with conectar(cluster.url_lector) as conn:
        pedido = doc.buscar_documento(Espia(conn), Momento(datetime.now(timezone.utc)), "Emp", None, None)
    assert pedido.contenido is None and len(pedido.respuesta.catalogos) == 2
    assert not any("contenido" in c for c in consultas)
