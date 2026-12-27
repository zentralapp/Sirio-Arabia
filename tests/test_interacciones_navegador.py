"""Cruces entre la tabla del boton Ver, el encabezado flotante, /deudas y los pagos anulados.

Se saltea sin SIRIO_TEST_DATABASE_URL o sin Playwright. Con CAPTURAS=<carpeta>
guarda una captura de cada paso.
"""
import os
import threading
from datetime import datetime

import pytest
from werkzeug.serving import make_server

from .base_ver_tabla import CLAVE, crear_app, sembrar

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

ANCHOS = [1280, 390]
CLON = ".sticky-thead-wrap"
PANTALLAS = {"clientes": ("cobAtr-cliente-{uno}", 7), "empresas": ("cobAtr-empresa-{emp_a}", 6)}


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
    """Los datos de siempre, mas relleno para que las tablas scrolleen y un pago de 1000 vivo."""
    from backend.models import Client, CollectionPayment, Company

    app, db = app_db
    with app.app_context():
        ids = sembrar(db)
        db.session.add_all([Client(apellido=f"ZZ relleno {i:02}", nombre="Relleno") for i in range(25)])
        db.session.add_all([Company(nombre=f"ZZ relleno {i:02}") for i in range(25)])
        pago = CollectionPayment.query.filter_by(amount=1000, voided_at=None).one()
        # Con fecha de hoy, para que entre en el mes que muestra /comisiones
        pago.method, pago.due_date, pago.created_at = "TRANSFERENCIA", datetime.now(), datetime.now()
        ids.pagada, ids.pago = pago.order_id, pago.id
        db.session.commit()
        db.session.remove()
        return ids


@pytest.fixture(params=ANCHOS)
def pagina(request, servidor, navegador, ids):
    ancho = request.param
    ctx = navegador.new_context(viewport={"width": ancho, "height": 800}, has_touch=ancho < 800, base_url=servidor,
                                locale="es-AR", timezone_id="America/Argentina/Buenos_Aires")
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


def captura(page, nombre):
    if os.environ.get("CAPTURAS"):
        page.wait_for_timeout(400)
        page.screenshot(path=os.path.join(os.environ["CAPTURAS"], f"{nombre}-{page.ancho}.png"))


def abrir_ver(page, pantalla, ids):
    panel_id = PANTALLAS[pantalla][0].format(**vars(ids))
    page.goto(f"/{pantalla}")
    boton = page.locator(f'.js-ver-cobranzas[data-panel="{panel_id}"]')
    boton.click()
    panel = page.locator(f"#{panel_id}")
    expect(panel.locator(".js-atr-fila").first).to_be_visible()
    return boton, panel


def dos_cuadros(page):
    page.evaluate("() => new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)))")


def comprobar_clon(page):
    """El clon esta a la vista, dentro del contenedor, y cada titulo cae sobre su columna."""
    expect(page.locator(CLON)).to_have_count(1)
    expect(page.locator(CLON)).to_be_visible()
    m = page.evaluate("""() => {
      const caja = e => e.getBoundingClientRect();
      const tabla = document.querySelector('table.table-sticky'), clon = document.querySelector('.sticky-thead-wrap');
      const c = caja(tabla.closest('.table-responsive')), w = caja(clon), k = [...clon.querySelectorAll('th')];
      const ths = [...tabla.tHead.querySelectorAll('th')];
      return {n: [ths.length, k.length], bordes: [c.left - w.left, c.right - w.right],
              corridos: ths.map((th, i) => caja(th).width ? Math.abs(caja(th).left - caja(k[i]).left) : 0)};
    }""")
    assert m["n"][0] == m["n"][1]
    assert max(map(abs, m["bordes"])) <= 1
    assert max(m["corridos"]) <= 3


@pytest.mark.parametrize("pantalla", PANTALLAS)
def test_ver_con_encabezado_flotante(pagina, ids, pantalla):
    boton, panel = abrir_ver(pagina, pantalla, ids)
    expect(panel.locator(".js-atr-fila")).to_have_count(PANTALLAS[pantalla][1])
    captura(pagina, f"{pantalla}-1-ver-abierto")

    # Bajar hasta que el panel quede justo debajo del encabezado flotante.
    panel.evaluate("""p => {
        const thead = document.querySelector('table.table-sticky').tHead;
        window.scrollTo(0, p.getBoundingClientRect().top + scrollY - thead.getBoundingClientRect().height);
    }""")
    dos_cuadros(pagina)
    comprobar_clon(pagina)
    captura(pagina, f"{pantalla}-2-encabezado-flotante")

    # Scroll horizontal de la tabla de afuera y de la de adentro, con el panel abierto.
    for fraccion in (0.5, 1, 0):
        pagina.evaluate("""f => document.querySelectorAll('table.table-sticky, .cob-atr-table').forEach(t => {
            const r = t.closest('.table-responsive, .cob-atr-scroll');
            r.scrollLeft = f * (r.scrollWidth - r.clientWidth); })""", fraccion)
        dos_cuadros(pagina)
        comprobar_clon(pagina)
        caja = panel.locator(".cob-atr-panel").bounding_box()
        assert caja["x"] >= 0 and caja["x"] + caja["width"] <= pagina.ancho + 1
        if fraccion == 1:
            captura(pagina, f"{pantalla}-3-scroll-horizontal")
    assert pagina.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0

    # El menu de una fila se puede usar con el encabezado flotante a la vista.
    panel.locator(".js-atr-menu").nth(1).click()
    opcion = pagina.locator(".dropdown-menu.show").get_by_text("Editar")
    expect(opcion).to_be_visible()
    assert opcion.evaluate("""el => { const r = el.getBoundingClientRect();
        return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el; }""")
    captura(pagina, f"{pantalla}-4-menu")
    pagina.keyboard.press("Escape")

    # Cerrar: el clon sigue bien y no queda el panel.
    boton.click()
    expect(panel).to_have_count(0)
    expect(pagina.locator(CLON)).to_have_count(1)


@pytest.mark.parametrize("pantalla", PANTALLAS)
def test_cobrado_desde_ver_y_despues_deudas(pagina, ids, pantalla):
    order_id = ids.guardada
    monto = lambda: pagina.locator(f"#montoDisp{order_id}")  # noqa: E731
    _, panel = abrir_ver(pagina, pantalla, ids)
    fila = panel.locator(f'.js-atr-fila[data-order-id="{order_id}"]')
    fila.locator(".js-atr-cobrado").click()
    pagina.locator("#cobAtrConfirmar.show").get_by_role("button", name="Confirmar").click()
    expect(fila).to_have_count(0)
    expect(pagina.locator(".modal-backdrop")).to_have_count(0)

    # Ordenado por status descendente, lo cobrado va primero.
    pagina.goto("/deudas?sort=status&direction=desc")
    tr = pagina.locator(f'#cob-tbody tr:has(#upd{order_id})')
    expect(tr).to_contain_text("COBRADO")
    expect(monto()).to_have_attribute("data-raw", "1250000.50")
    badges = pagina.locator("#cob-tbody tr").evaluate_all("trs => trs.map(t => /COBRADO/.test(t.textContent))")
    assert badges == sorted(badges, reverse=True) and any(badges) and not all(badges)
    captura(pagina, f"deudas-despues-de-cobrar-en-{pantalla}")


def test_anular_un_pago_se_ve_en_todas_las_pantallas(pagina, ids):
    fila = f'.js-atr-fila[data-order-id="{ids.pagada}"]'
    pendientes = f"/api/cobranzas/pedidos_pendientes?client_id={ids.uno}&company_id={ids.emp_a}"

    def resta():
        return {r["order_id"]: r["remaining"] for r in pagina.request.get(pendientes).json()}.get(ids.pagada)

    _, panel = abrir_ver(pagina, "clientes", ids)
    antes = panel.locator(".js-atr-fila").count()
    expect(panel.locator(fila)).to_have_count(0)
    assert resta() is None
    pagina.goto("/comisiones")
    expect(pagina.locator(f'[data-payment-id="{ids.pago}"]').first).to_be_attached()
    captura(pagina, "comisiones-1-antes-de-anular")

    r = pagina.request.post(f"/cobranzas/pagos/{ids.pago}/anular", headers={"X-Requested-With": "XMLHttpRequest"})
    assert r.json() == {"ok": True}

    pagina.goto("/comisiones")
    expect(pagina.locator(f'[data-payment-id="{ids.pago}"]')).to_have_count(0)
    captura(pagina, "comisiones-2-despues-de-anular")
    assert resta() == 1000
    _, panel = abrir_ver(pagina, "clientes", ids)
    expect(panel.locator(fila)).to_have_count(1)
    expect(panel.locator(".js-atr-fila")).to_have_count(antes + 1)
    panel.locator(fila).scroll_into_view_if_needed()
    captura(pagina, "ver-despues-de-anular")

    # Y se puede cobrar de nuevo desde ahi.
    panel.locator(f"{fila} .js-atr-cobrado").click()
    pagina.locator("#cobAtrConfirmar.show").get_by_role("button", name="Confirmar").click()
    expect(panel.locator(fila)).to_have_count(0)
