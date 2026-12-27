"""Importes en cada pantalla, con la app y static/js/montos.js reales.

Lo que se prueba en todas: guardar sin tocar no cambia nada, guardar otro campo tampoco,
y lo que se escribe o se pega es lo que queda en la base.
Se saltea sin SIRIO_TEST_DATABASE_URL o sin Playwright.
"""
import os
import re
import threading

import pytest
from werkzeug.serving import make_server

from .base_ver_tabla import CLAVE, crear_app, sembrar
from .test_montos import dejar_precios, precios

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

VALORES = ["0", "0.50", "99.90", "999", "1000", "3040", "1250000.50", None]
ESCRITOS = [("0", 0), ("0,50", 0.5), ("99,90", 99.9), ("999", 999), ("1000", 1000), ("3040", 3040), ("3.040", 3040),
            ("12500,50", 12500.5), ("1.250.000,50", 1250000.5), ("1250000.50", 1250000.5), ("1234.56", 1234.56)]


@pytest.fixture(scope="module")
def app_db():
    return crear_app()


@pytest.fixture(scope="module")
def servidor(app_db):
    srv = make_server("127.0.0.1", 0, app_db[0], threaded=True)
    hilo = threading.Thread(target=srv.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    hilo.join()
    srv.server_close()


@pytest.fixture(scope="module")
def navegador():
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def ids(app_db):
    app, db = app_db
    with app.app_context():
        return sembrar(db)


@pytest.fixture
def pagina(request, servidor, navegador, ids):
    ancho = getattr(request, "param", 1280)
    ctx = navegador.new_context(viewport={"width": ancho, "height": 900}, base_url=servidor, locale="es-AR")
    page = ctx.new_page()
    errores = []
    page.on("pageerror", lambda e: errores.append(str(e)))
    page.goto("/login")
    page.fill('input[name="username"], input[name="email"]', "JEFA")
    page.fill('input[name="password"]', CLAVE)
    page.keyboard.press("Enter")
    page.wait_for_url(lambda u: "/login" not in u)
    page.ancho = ancho
    yield page
    ctx.close()
    assert errores == []


class Historial:
    def __init__(self, page, ids):
        self.page, self.oid = page, ids.guardada

    def abrir(self):
        self.page.goto("/historial?all=1")
        self.form = self.page.locator(f"#histForm{self.oid}")
        self.page.evaluate("id => bootstrap.Modal.getOrCreateInstance(document.getElementById(id).closest('.modal')).show()",
                           f"histForm{self.oid}")
        self.campo = self.form.locator('input[data-hidden^="montoHid"]')
        expect(self.campo).to_be_visible()
        self.page.wait_for_timeout(350)

    def guardar(self):
        with self.page.expect_navigation():
            self.form.locator('button[type="submit"]').first.click()

    def enter(self):
        with self.page.expect_navigation():
            self.campo.press("Enter")

    def otro(self):
        self.form.locator('input[name="fecha_entrega_efectiva"]').fill("2026-11-20")
        self.guardar()


class Grilla:
    """/deudas y /status: cada fila se guarda sola por AJAX."""

    def esperar(self, accion):
        with self.page.expect_response(lambda r: r.url.endswith("/update")) as r:
            accion()
        assert r.value.status == 200
        self.page.wait_for_load_state("networkidle")

    def guardar(self):
        self.esperar(lambda: self.page.evaluate("id => document.getElementById(id).requestSubmit()", f"upd{self.oid}"))

    def enter(self):
        self.esperar(lambda: self.campo.press("Enter"))

    def abrir(self):
        self.page.goto(self.url)
        self.campo = self.page.locator(self.selector).first
        expect(self.campo).to_be_visible()


class Deudas(Grilla):
    url = "/deudas?per_page=100"

    def __init__(self, page, ids):
        self.page, self.oid, self.selector = page, ids.guardada, f"#montoDisp{ids.guardada}"

    def otro(self):
        self.esperar(lambda: self.page.locator(f'select[name="forma_pago"][form="upd{self.oid}"]').select_option(index=1))


class Status(Grilla):
    url = "/status?per_page=200"

    def __init__(self, page, ids):
        self.page, self.oid, self.selector = page, ids.sin_entrega, f"#priceDisp{ids.sin_entrega}"

    def otro(self):
        self.esperar(lambda: self.page.evaluate("""id => {
            const e = document.querySelector(`input.js-compra[form="${id}"]`);
            e._flatpickr ? e._flatpickr.setDate('2026-11-02', true, 'Y-m-d') : e.value = '2026-11-02';
            if (!e._flatpickr) e.dispatchEvent(new Event('change', {bubbles: true}));
        }""", f"upd{self.oid}"))


class PedidoEditado:
    def __init__(self, page, ids):
        self.page, self.oid = page, ids.guardada

    @staticmethod
    def guardado(valor):
        """Editar un pedido nunca actualizo el monto de su cobranza: queda el que tenia."""
        return (float(valor), float(valor), 777)

    def abrir(self):
        self.page.goto(f"/pedidos?order_id={self.oid}")
        self.campo = self.page.locator("#pedido_precio")
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(300)

    def enviar(self, accion):
        with self.page.expect_request(lambda r: r.method == "POST" and "/api/" not in r.url) as r:
            accion()
        assert r.value.response().status < 400
        self.page.wait_for_load_state("networkidle")

    def guardar(self):
        self.enviar(lambda: self.page.locator('#pedido-form button[type="submit"]').first.click())

    def enter(self):
        self.enviar(lambda: self.campo.press("Enter"))

    def otro(self):
        self.page.locator("#pedido_nota").fill("otra nota")
        self.guardar()


class CobranzaNueva:
    def __init__(self, page, ids):
        self.page, self.oid, self.ids = page, ids.guardada, ids

    def abrir(self):
        self.page.goto("/cobranzas/nueva")
        for sel, valor in (("clientSelect", self.ids.uno), ("companySelect", self.ids.emp_a), ("orderSelect", self.oid)):
            self.page.wait_for_function("([s, v]) => [...document.getElementById(s).options].some(o => o.value === v)",
                                        arg=[sel, str(valor)])
            self.page.evaluate("""([s, v]) => { const e = document.getElementById(s); e.value = v;
                e.dispatchEvent(new Event('change', {bubbles: true})); }""", [sel, str(valor)])
        self.page.wait_for_function("document.getElementById('orderMonto').dataset.basePedido !== undefined")
        self.campo = self.page.locator("#orderMonto")
        self.pagar("Efectivo", "pm_efectivo", "0,01")

    def pagar(self, casilla, prefijo, importe):
        self.page.locator(f"#pm{casilla}").check()
        self.page.evaluate("""p => { const d = document.querySelector(`[name="${p}_date"]`);
            d._flatpickr ? d._flatpickr.setDate('2026-12-01', true, 'Y-m-d') : d.value = '2026-12-01'; }""", prefijo)
        campo = self.page.locator(f'[name="{prefijo}_amount"]')
        campo.click()
        campo.press("ControlOrMeta+a")
        campo.press_sequentially(importe)

    def enviar(self, accion):
        """Pasa por el aviso de saldo a favor si aparece."""
        def hacer():
            accion()
            self.page.wait_for_timeout(500)
            boton = self.page.locator("#overpayModalConfirmBtn")
            if boton.count() and boton.is_visible():
                boton.click()
        with self.page.expect_request(lambda r: r.method == "POST" and "XMLHttpRequest" != r.headers.get("x-requested-with")) as r:
            hacer()
        assert r.value.response().status < 400
        self.page.wait_for_load_state("networkidle")

    def guardar(self):
        self.enviar(lambda: self.page.locator('#cobForm button[type="submit"]').click())

    def enter(self):
        self.enviar(lambda: self.campo.press("Enter"))

    otro = guardar


PANTALLAS = [Historial, Deudas, Status, PedidoEditado, CobranzaNueva]


@pytest.fixture(params=PANTALLAS, ids=lambda c: c.__name__)
def pantalla(request, pagina, ids):
    return request.param(pagina, ids)


def escribir(p, texto):
    p.campo.click()
    p.campo.press("ControlOrMeta+a")
    p.campo.press("Delete")
    p.campo.press_sequentially(texto)


def pegar(p, texto):
    p.campo.click()
    p.campo.press("ControlOrMeta+a")
    p.campo.evaluate("""(e, t) => { const d = new DataTransfer(); d.setData('text/plain', t);
        e.dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true})); }""", texto)


def guardado(pantalla, valor):
    return getattr(pantalla, "guardado", tres)(valor)


def tres(valor):
    return (None if valor is None else float(valor),) * 3


@pytest.mark.parametrize("valor", VALORES)
def test_guardar_sin_tocar_no_cambia_el_monto(pantalla, app_db, valor):
    dejar_precios(app_db, pantalla.oid, valor, valor, valor)
    for _ in range(2):
        pantalla.abrir()
        pantalla.guardar()
        assert precios(app_db, pantalla.oid) == tres(valor)


def test_guardar_otro_campo_no_toca_montos_distintos(pantalla, app_db):
    """Los tres precios difieren: si la pantalla mandara el que muestra, los igualaria."""
    antes = (384999.99, 12500.5, 1250000.5)
    dejar_precios(app_db, pantalla.oid, *antes)
    pantalla.abrir()
    pantalla.otro()
    assert precios(app_db, pantalla.oid) == antes


@pytest.mark.parametrize("texto,valor", ESCRITOS)
def test_escribir_y_enter(pantalla, app_db, texto, valor):
    dejar_precios(app_db, pantalla.oid, 777, 777, 777)
    pantalla.abrir()
    escribir(pantalla, texto)
    pantalla.enter()
    assert precios(app_db, pantalla.oid) == guardado(pantalla, valor)
    if not isinstance(pantalla, CobranzaNueva):  # el pedido puede quedar saldado y salir de la lista
        pantalla.abrir()
        pantalla.guardar()
        assert precios(app_db, pantalla.oid) == guardado(pantalla, valor)


@pytest.mark.parametrize("texto,valor", [
    ("1234.56", 1234.56), ("1.250.000,50", 1250000.5), ("$ 12.500", 12500), ("1,234.56", 1234.56), ("3.040", 3040)])
def test_pegar(pantalla, app_db, texto, valor):
    dejar_precios(app_db, pantalla.oid, 777, 777, 777)
    pantalla.abrir()
    pegar(pantalla, texto)
    pantalla.enter()
    assert precios(app_db, pantalla.oid) == guardado(pantalla, valor)


@pytest.mark.parametrize("texto", ["1,234", "-500", "hola"])
def test_pegar_algo_ambiguo_avisa_y_no_cambia_el_campo(pantalla, app_db, texto):
    dejar_precios(app_db, pantalla.oid, 777, 777, 777)
    pantalla.abrir()
    antes = pantalla.campo.input_value()
    pegar(pantalla, texto)
    expect(pantalla.page.get_by_text("no se puede usar como monto")).to_be_visible()
    assert pantalla.campo.input_value() == antes
    pantalla.guardar()
    assert precios(app_db, pantalla.oid) == (777,) * 3


def test_un_monto_que_no_se_entiende_no_se_envia(pantalla, app_db):
    dejar_precios(app_db, pantalla.oid, 777, 777, 777)
    pantalla.abrir()
    posts = []
    pantalla.page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/api/" not in r.url
                     and r.headers.get("x-requested-with") != "XMLHttpRequest" else None)
    pantalla.campo.fill("12,345")
    pantalla.campo.press("Enter")
    expect(pantalla.page.get_by_text("no se puede usar como monto").first).to_be_visible()
    assert posts == []
    assert precios(app_db, pantalla.oid) == (777,) * 3


@pytest.mark.parametrize("pantalla", [Deudas, Status], indirect=True, ids=lambda c: c.__name__)
class TestGrillas:
    def test_borrar_a_proposito(self, pantalla, app_db):
        dejar_precios(app_db, pantalla.oid, 777, 777, 777)
        pantalla.abrir()
        pantalla.campo.click()
        pantalla.campo.press("ControlOrMeta+a")
        pantalla.campo.press("Delete")
        pantalla.esperar(lambda: pantalla.campo.press("Tab"))
        assert precios(app_db, pantalla.oid) == (None,) * 3

    def test_pegar_y_salir_guarda(self, pantalla, app_db):
        dejar_precios(app_db, pantalla.oid, 777, 777, 777)
        pantalla.abrir()
        pegar(pantalla, "1234.56")
        pantalla.esperar(lambda: pantalla.campo.press("Tab"))
        assert precios(app_db, pantalla.oid) == (1234.56,) * 3

    def test_dos_guardados_seguidos_y_volver_al_original(self, pantalla, app_db):
        dejar_precios(app_db, pantalla.oid, 777, 777, 777)
        pantalla.abrir()
        for texto, valor in (("12500,50", 12500.5), ("99,90", 99.9), ("777", 777)):
            escribir(pantalla, texto)
            pantalla.esperar(lambda: pantalla.campo.press("Tab"))
            assert precios(app_db, pantalla.oid) == (valor,) * 3
        # Lo ya guardado deja de viajar
        dejar_precios(app_db, pantalla.oid, 1, 2, 3)
        pantalla.guardar()
        assert precios(app_db, pantalla.oid) == (1, 2, 3)


@pytest.mark.parametrize("pagina", [390], indirect=True)
def test_tarjeta_del_celular_en_status(pagina, app_db, ids):
    """La tarjeta es una copia de la fila: mostrar, guardar y no dejar la fila con el valor viejo."""
    p = Status(pagina, ids)
    dejar_precios(app_db, p.oid, *["384999.99"] * 3)
    p.selector = f"#priceDisp{p.oid}:visible"
    p.abrir()
    expect(p.campo).to_have_value("384.999,99")
    escribir(p, "12500,50")
    p.esperar(lambda: p.campo.press("Tab"))
    assert precios(app_db, p.oid) == (12500.5,) * 3
    p.guardar()
    assert precios(app_db, p.oid) == (12500.5,) * 3


def test_edicion_en_el_medio(pagina, app_db, ids):
    """Borrar de un importe formateado no convierte sus puntos en decimales, y el cursor no salta."""
    p = Deudas(pagina, ids)
    dejar_precios(app_db, p.oid, 1500, 1500, 1500)
    p.abrir()
    p.campo.click()
    p.campo.press("End")
    p.campo.press("Backspace")
    expect(p.campo).to_have_value("150")
    escribir(p, "1234567")
    expect(p.campo).to_have_value("1.234.567")
    for _ in range(3):
        p.campo.press("ArrowLeft")
    p.campo.press_sequentially("89")
    expect(p.campo).to_have_value("123.489.567")
    escribir(p, "1234567")
    for _ in range(2):
        p.campo.press("ArrowLeft")
    p.campo.press_sequentially(",")
    expect(p.campo).to_have_value("12.345,67")


def test_pedido_nuevo(pagina, app_db, ids):
    from backend.models import ClientCompanyLink, Order
    app, db = app_db
    with app.app_context():
        db.session.add(ClientCompanyLink(client_id=ids.dos, company_id=ids.emp_b))
        db.session.commit()
        db.session.remove()
    pagina.goto("/pedidos")
    pagina.wait_for_load_state("networkidle")
    for sel, valor in (("pedido_cliente", ids.dos), ("pedido_empresa", ids.emp_b)):
        pagina.wait_for_function("([s, v]) => [...document.getElementById(s).options].some(o => o.value === v)",
                                 arg=[sel, str(valor)])
        pagina.evaluate("""([s, v]) => { const e = document.getElementById(s); e.value = v;
            e.dispatchEvent(new Event('change', {bubbles: true})); window.__onSelChange && window.__onSelChange(); }""",
                        [sel, str(valor)])
    pagina.wait_for_timeout(500)
    pagina.locator("#btn_tipo_factura").click()
    p = PedidoEditado(pagina, ids)
    p.campo = pagina.locator("#pedido_precio")
    escribir(p, "12500,50")
    expect(p.campo).to_have_value("12.500,50")
    p.guardar()
    with app.app_context():
        assert float(Order.query.filter_by(client_id=ids.dos).order_by(Order.id.desc()).first().precio_final) == 12500.5
        db.session.remove()


def test_pagos_y_borrador_de_cobranza(pagina, app_db, ids):
    """Efectivo, cheque, NC y retencion: por borrador, recarga y guardado final."""
    from backend.models import CollectionPayment
    app, db = app_db
    p = CobranzaNueva(pagina, ids)
    p.abrir()
    p.pagar("Efectivo", "pm_efectivo", "3040")
    p.pagar("Transf", "pm_transferencia", "1234.56")
    for nombre, texto in (("nc_amount", "1.250,50"), ("ret_amount", "99,90")):
        campo = pagina.locator(f'[name="{nombre}"]').first
        campo.click()
        campo.press_sequentially(texto)
    with pagina.expect_navigation():
        pagina.locator("#btnSaveDraft").click()
    with app.app_context():
        from backend.models import CollectionDraft
        borrador = CollectionDraft.query.order_by(CollectionDraft.id.desc()).first().id
        db.session.remove()
    pagina.goto(f"/cobranzas/nueva?draft_id={borrador}")
    expect(pagina.locator('[name="pm_transferencia_amount"]')).to_have_value("1.234,56", timeout=15000)
    expect(pagina.locator('[name="pm_efectivo_amount"]')).to_have_value("3.040,00")
    pagina.wait_for_timeout(500)
    p.guardar()
    with app.app_context():
        pagos = sorted(float(x.amount) for x in CollectionPayment.query.filter_by(order_id=ids.guardada, voided_at=None))
        db.session.remove()
    assert pagos == [99.9, 1234.56, 1250.5, 3040]
    assert precios(app_db, ids.guardada) == (1250000.5,) * 3


@pytest.mark.parametrize("pagina", [1280, 390], indirect=True)
def test_los_montos_largos_entran(pagina, app_db, ids):
    for p in (Deudas(pagina, ids), Status(pagina, ids)):
        dejar_precios(app_db, p.oid, *["1250000.50"] * 3)
        p.selector += ":visible"
        p.abrir()
        p.campo.scroll_into_view_if_needed()
        if os.environ.get("CAPTURAS"):
            nombre = re.sub(r"\W", "", type(p).__name__)
            pagina.screenshot(path=os.path.join(os.environ["CAPTURAS"], f"montos-{nombre}-{pagina.ancho}.png"))
        assert p.campo.evaluate("e => e.scrollWidth <= e.clientWidth"), type(p).__name__
