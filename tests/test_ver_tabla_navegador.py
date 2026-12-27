"""La tabla del boton "Ver" en un navegador real (Chromium headless).

Se saltea sin SIRIO_TEST_DATABASE_URL o sin Playwright. Con CAPTURAS=<carpeta>
guarda una captura de cada paso.
"""
import os
import re
import threading
from datetime import date, timedelta

import pytest
from werkzeug.serving import make_server

from .base_ver_tabla import CLAVE, crear_app, sembrar

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

PANTALLAS = {
    "clientes": dict(panel="cobAtr-cliente-{uno}", total=6, general=7),
    "empresas": dict(panel="cobAtr-empresa-{emp_a}", total=4, general=7),
}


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
def abrir(servidor, navegador, ids):
    """abrir(pantalla, ancho) -> pagina de Ana, con errores de JS y POST anotados."""
    contextos = []

    def _abrir(pantalla, ancho=1280):
        ctx = navegador.new_context(viewport={"width": ancho, "height": 844}, has_touch=ancho < 800,
                                    locale="es-AR", timezone_id="America/Argentina/Buenos_Aires")
        contextos.append(ctx)
        page = ctx.new_page()
        page.errores, page.posts = [], []
        page.on("pageerror", lambda e: page.errores.append(str(e)))
        page.on("request", lambda r: r.method == "POST" and page.posts.append(
            (r.url.replace(servidor, ""), r.post_data or "")))
        page.goto(f"{servidor}/login?next=/{pantalla}")
        page.fill('input[name="username"], input[name="email"]', "ANA")
        page.fill('input[name="password"]', CLAVE)
        page.keyboard.press("Enter")
        page.wait_for_url(f"{servidor}/{pantalla}")
        page.posts.clear()
        return page
    yield _abrir
    for ctx in contextos:
        errores = [e for p in ctx.pages for e in p.errores]
        ctx.close()
        assert errores == []


def captura(page, nombre):
    if os.environ.get("CAPTURAS"):
        page.wait_for_timeout(350)
        page.screenshot(path=os.path.join(os.environ["CAPTURAS"], f"{nombre}.png"))


def ver(page, pantalla, ids):
    panel_id = PANTALLAS[pantalla]["panel"].format(**vars(ids))
    boton = page.locator(f'.js-ver-cobranzas[data-panel="{panel_id}"]')
    return boton, page.locator(f"#{panel_id}")


def fila(page, order_id):
    return page.locator(f'.js-atr-fila[data-order-id="{order_id}"]')


def elegir_fecha(page, input_visible, fecha):
    input_visible.click()
    input_visible.fill(fecha.strftime("%d/%m/%Y"))
    page.keyboard.press("Enter")


def totales(page, boton):
    texto = boton.locator(".js-ver-total").text_content(), page.locator("#totalAlertasCount").first.text_content()
    return tuple(int(t) for t in texto)


def dato(app_db, order_id, campo):
    from backend.models import Collection
    app, db = app_db
    with app.app_context():
        valor = getattr(Collection.query.filter_by(order_id=order_id).one(), campo)
        db.session.remove()
        return valor


@pytest.mark.parametrize("ancho", [1280, 390])
@pytest.mark.parametrize("pantalla", PANTALLAS)
def test_recorrido(abrir, ids, app_db, pantalla, ancho):
    from backend.models import hoy_negocio

    page = abrir(pantalla, ancho)
    cfg = PANTALLAS[pantalla]
    boton, panel = ver(page, pantalla, ids)
    menu = boton.locator("xpath=ancestor::tr[1]").locator(".col-actions .dropdown-toggle")
    pref = f"{pantalla}-{ancho}"
    captura(page, f"{pref}-1-cerrado")

    # Abrir no mueve ni Ver ni "...": siguen en la fila, arriba de la tabla.
    expect(boton).to_have_attribute("aria-expanded", "false")
    boton.focus()  # en 390 px tambien lo trae a la vista
    antes = boton.bounding_box(), menu.bounding_box()
    page.keyboard.press("Enter")
    expect(panel.locator(".js-atr-fila")).to_have_count(cfg["total"])
    expect(boton).to_have_attribute("aria-expanded", "true")
    expect(boton).to_have_attribute("aria-controls", panel.get_attribute("id"))
    page.wait_for_function("window.flatpickr && document.querySelectorAll('.js-atr-fecha.input').length > 0")
    captura(page, f"{pref}-2-abierto")
    despues = boton.bounding_box(), menu.bounding_box()
    for a, d in zip(antes, despues):
        assert abs(a["x"] - d["x"]) < 1 and abs(a["y"] - d["y"]) < 1
    caja = panel.locator(".cob-atr-panel").bounding_box()
    assert caja["y"] >= antes[0]["y"] + antes[0]["height"]
    marco = page.locator(f"#{pantalla}-table").locator("xpath=..").bounding_box()
    assert abs(caja["width"] - marco["width"]) < 3
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0

    # Editar el vencimiento en la fila: solo viaja ese campo.
    f = fila(page, ids.guardada)
    nueva = hoy_negocio() - timedelta(days=3)
    elegir_fecha(page, f.locator(".cob-atr-venc input.input"), nueva)
    expect(f.locator(".js-atr-dias")).to_have_text("Atraso 3 día(s)")
    assert page.posts == [(f"/cobranzas/{ids.guardada}/update", f"pago_estimado={nueva.isoformat()}")]
    assert dato(app_db, ids.guardada, "fecha_pago_estimada").date() == nueva
    assert totales(page, boton) == (cfg["total"], cfg["general"])
    captura(page, f"{pref}-3-vencimiento-editado")

    # El menu y el calendario se ven enteros, sin que los corte la tabla.
    f.locator(".js-atr-menu").click()
    menu_abierto = page.locator(".dropdown-menu.show")
    expect(menu_abierto).to_be_visible()
    m = menu_abierto.bounding_box()
    assert m["x"] >= 0 and m["x"] + m["width"] <= ancho
    assert menu_abierto.get_by_text("Posponer 30 días").evaluate(
        "el => { const r = el.getBoundingClientRect();"
        " return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el; }")
    captura(page, f"{pref}-4-menu")

    # Posponer
    menu_abierto.get_by_text("Posponer 7 días").click()
    expect(f).to_have_count(0)
    assert totales(page, boton) == (cfg["total"] - 1, cfg["general"] - 1)

    # Cobrado sin entrega: avisa y no cambia nada.
    sin = fila(page, ids.sin_entrega)
    sin.locator(".js-atr-cobrado").click()
    page.locator("#cobAtrConfirmar.show").get_by_role("button", name="Confirmar").click()
    expect(page.locator("#appToastBody")).to_contain_text("sin entrega efectiva")
    expect(sin).to_have_count(1)
    expect(page.locator("#cobAtrConfirmar")).to_be_hidden()

    # Cobrado
    ok = fila(page, ids.pago_anulado)
    ok.locator(".js-atr-cobrado").click()
    expect(page.locator("#cobAtrConfirmar .js-atr-quien")).to_have_text("Cliente Ficticio Uno - Empresa Inventada A")
    captura(page, f"{pref}-5-confirmar-cobro")
    page.locator("#cobAtrConfirmar.show").get_by_role("button", name="Confirmar").click()
    expect(ok).to_have_count(0)
    assert dato(app_db, ids.pago_anulado, "fecha_cobro_efectiva")
    assert totales(page, boton) == (cfg["total"] - 2, cfg["general"] - 2)
    expect(page.locator(".modal-backdrop")).to_have_count(0)
    captura(page, f"{pref}-6-despues-de-cobrar")

    # Recargar da el mismo numero que quedo en pantalla.
    page.reload()
    assert totales(page, boton) == (cfg["total"] - 2, cfg["general"] - 2)
    boton.click()
    expect(panel.locator(".js-atr-fila")).to_have_count(cfg["total"] - 2)
    boton.click()
    expect(panel).to_have_count(0)
    expect(boton).to_have_attribute("aria-expanded", "false")


@pytest.mark.parametrize("ancho", [1280, 390])
def test_calendario_no_se_corta(abrir, ids, ancho):
    page = abrir("clientes", ancho)
    boton, _ = ver(page, "clientes", ids)
    boton.click()
    fila(page, ids.guardada).locator(".cob-atr-venc input.input").click()
    cal = page.locator(".flatpickr-calendar.open")
    expect(cal).to_have_count(1)
    captura(page, f"calendario-{ancho}")
    c = cal.bounding_box()
    assert c["x"] >= 0 and c["x"] + c["width"] <= ancho + 1
    cal.locator(".flatpickr-day:not(.prevMonthDay)").first.click()
    expect(page.locator("#appToastBody")).to_contain_text("Vencimiento actualizado")
    assert len(page.posts) == 1


def test_editar_no_persiste_el_vencimiento_calculado(abrir, ids, app_db):
    page = abrir("clientes")
    ver(page, "clientes", ids)[0].click()
    f = fila(page, ids.calculada)
    expect(f.locator(".js-atr-calculado")).to_be_visible()
    f.locator(".js-atr-menu").click()
    page.locator(".dropdown-menu.show").get_by_text("Editar").click()
    modal = page.locator("#cobAtrEditar.show")
    expect(modal.locator("#cobAtrMonto")).to_have_value("384.999,99")
    captura(page, "editar-1280")

    modal.locator("#cobAtrMonto").fill("12,345")
    modal.get_by_role("button", name="Guardar").click()
    expect(modal.locator(".js-atr-error")).to_contain_text("monto no es válido")
    assert page.posts == []

    modal.locator("#cobAtrMonto").fill("1.250.000,50")
    modal.locator("#cobAtrForma").select_option("E-CHEQ")
    modal.get_by_role("button", name="Guardar").click()
    expect(page.locator("#cobAtrEditar")).to_be_hidden()
    assert page.posts == [(f"/cobranzas/{ids.calculada}/update", "monto=1250000.50&forma_pago=E-CHEQ")]
    assert float(dato(app_db, ids.calculada, "monto")) == 1250000.50
    assert dato(app_db, ids.calculada, "fecha_pago_estimada") is None
    expect(f.locator(".js-atr-calculado")).to_be_visible()


def test_editar_entrega_y_despues_cobrar(abrir, ids, app_db):
    from backend.models import hoy_negocio

    page = abrir("empresas", 390)
    boton, _ = ver(page, "empresas", ids)
    boton.click()
    f = fila(page, ids.sin_entrega)
    f.locator(".js-atr-menu").click()
    page.locator(".dropdown-menu.show").get_by_text("Editar").click()
    entrega = hoy_negocio() - timedelta(days=50)
    elegir_fecha(page, page.locator("#cobAtrEditar.show input.input").first, entrega)
    captura(page, "editar-390")
    page.locator("#cobAtrEditar").get_by_role("button", name="Guardar").click()
    expect(f.locator(".js-atr-dias")).to_have_text("Atraso 20 día(s)")
    assert dato(app_db, ids.sin_entrega, "fecha_entrega_efectiva").date() == entrega
    f.locator(".js-atr-copiar-venc").click()  # copia el vencimiento a cobro efectivo
    expect(f).to_have_count(0)
    assert dato(app_db, ids.sin_entrega, "fecha_cobro_efectiva").date() == hoy_negocio() - timedelta(days=20)


def test_borrar_vencimiento_vuelve_al_calculado(abrir, ids, app_db):
    page = abrir("clientes")
    ver(page, "clientes", ids)[0].click()
    f = fila(page, ids.pago_anulado)
    entrada = f.locator(".cob-atr-venc input.input")
    expect(f.locator(".js-atr-calculado")).to_be_hidden()
    entrada.fill("")
    page.keyboard.press("Tab")
    expect(f.locator(".js-atr-calculado")).to_be_visible()
    expect(entrada).not_to_have_value("")
    assert dato(app_db, ids.pago_anulado, "fecha_pago_estimada") is None


def test_errores_se_ven_y_el_campo_vuelve(abrir, ids):
    page = abrir("clientes")
    boton, panel = ver(page, "clientes", ids)
    page.route("**/cobranzas_atrasadas", lambda r: r.fulfill(status=500, body="x"))
    boton.click()
    expect(panel.get_by_role("alert")).to_contain_text("error 500")
    page.unroute("**/cobranzas_atrasadas")
    panel.get_by_text("Reintentar").click()
    entrada = fila(page, ids.guardada).locator(".cob-atr-venc input.input")
    original = entrada.input_value()
    page.route("**/update", lambda r: r.abort())
    elegir_fecha(page, entrada, date(2026, 1, 5))
    expect(page.locator("#appToastBody")).to_contain_text("Error de conexión")
    expect(entrada).to_have_value(original)
    page.context.clear_cookies()
    page.unroute("**/update")
    fila(page, ids.guardada).locator(".js-atr-menu").click()
    page.locator(".dropdown-menu.show").get_by_text("Marcar como visto").click()
    expect(page.locator("#appToastBody")).to_contain_text("sesión venció")
    expect(fila(page, ids.guardada)).to_have_count(1)


def test_no_pisa_lo_que_se_tipea_en_otra_fila(abrir, ids):
    page = abrir("clientes")
    ver(page, "clientes", ids)[0].click()
    fila(page, ids.calculada).locator(".js-atr-menu").click()
    page.route("**/snooze", lambda r: (page.wait_for_timeout(300), r.continue_()))
    page.locator(".dropdown-menu.show").get_by_text("Posponer 1 día").click()
    otra = fila(page, ids.guardada).locator(".cob-atr-cobro input.input")
    otra.click()
    otra.press_sequentially("1501")
    expect(fila(page, ids.calculada)).to_have_count(0)
    expect(otra).to_have_value(re.compile(r"^15/01"))
    expect(otra).to_be_focused()


def test_ordenar_columnas_lleva_el_panel_con_su_fila(abrir, ids):
    page = abrir("clientes")
    boton, panel = ver(page, "clientes", ids)
    boton.click()
    expect(panel.locator(".js-atr-fila")).to_have_count(6)
    for _ in range(2):
        page.locator('#clientes-table thead [data-sort-key="nombre"]').first.click()
        assert boton.evaluate("b => b.closest('tr').nextElementSibling.id") == panel.get_attribute("id")


def test_ultima_cobranza_cierra_el_panel(abrir, ids):
    page = abrir("clientes")
    boton = page.locator(f'.js-ver-cobranzas[data-panel="cobAtr-cliente-{ids.raro}"]')
    boton.click()
    fila(page, ids.rara).locator(".js-atr-menu").click()
    page.locator(".dropdown-menu.show").get_by_text("Marcar como visto").click()
    expect(page.locator(".cob-atr-fila-panel")).to_have_count(0)
    expect(boton).to_be_focused()
    expect(boton.locator(".js-ver-total-wrap")).to_be_hidden()
    assert page.evaluate("window.__xss") is None
