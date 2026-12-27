"""Orden de /deudas y borrador de /pedidos en un Chromium real (headless).

Necesita `pip install playwright` + `playwright install chromium` y la base
descartable de tests/base_descartable.py; si falta algo, se saltea. No sale a
internet: cualquier pedido fuera del server local se aborta.
"""
import threading
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.serving import make_server

from tests.base_descartable import cliente_logueado, crear_app, vaciar

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def sitio():
    """Server local con datos de prueba. Devuelve (url, cookie de sesión, ids)."""
    app, db = crear_app()
    from backend.models import (AppUser, Client, ClientCompanyLink, Collection, Company, LogisticsStatus, Order)

    ayer = datetime.now() - timedelta(days=1)
    with app.app_context():
        vaciar(db)
        jefe = AppUser(username="JEFE", password_hash="x", is_admin=True)
        cliente = Client(apellido="Cliente SA", nombre="Fantasía")
        marca = Company(nombre="Razón Uno SRL", marca="MarcaUno")
        sin_marca = Company(nombre="Razón Dos SRL")
        db.session.add_all([jefe, cliente, marca, sin_marca])
        db.session.flush()
        db.session.add_all([ClientCompanyLink(client=cliente, company=c) for c in (marca, sin_marca)])
        for i in range(25):
            pedido = Order(client=cliente, company=marca if i % 2 else sin_marca, tipo_comprobante="FACTURA",
                           descripcion="10 cajas")
            db.session.add_all([pedido, LogisticsStatus(order=pedido, fecha_entrega_efectiva=ayer),
                                Collection(order=pedido, monto=(i * 7 % 25 + 1) * 100)])
        # Filas de sobra para que las otras pantallas con encabezado flotante scrolleen
        for i in range(25):
            db.session.add_all([Client(apellido=f"Otro cliente {i:02}", nombre="Fantasía"),
                                Company(nombre=f"Otra empresa {i:02}"),
                                Order(client=cliente, company=marca, deleted_at=ayer)])
        db.session.commit()
        editado = Order.query.filter_by(company_id=marca.id, deleted_at=None).first()
        ids = {"jefe": jefe.id, "cliente": cliente.id, "marca": marca.id, "sin_marca": sin_marca.id,
               "pedido": editado.id}

    http = cliente_logueado(app, ids["jefe"])
    cookie = http.get_cookie("session").value
    server = make_server("127.0.0.1", 0, app, threaded=True)
    hilo = threading.Thread(target=server.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{server.server_port}", cookie, ids
    server.shutdown()
    hilo.join()
    server.server_close()
    with app.app_context():
        vaciar(db)
        db.session.remove()
        db.engine.dispose()


@pytest.fixture(scope="module")
def navegador():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except pw.Error as exc:
            pytest.skip(f"sin chromium: {exc.message.splitlines()[0]}")
        yield b
        b.close()


@pytest.fixture
def pagina(sitio, navegador):
    url, cookie, _ = sitio
    ctx = navegador.new_context(viewport={"width": 1440, "height": 900}, base_url=url)
    ctx.add_cookies([{"name": "session", "value": cookie, "url": url}])
    ctx.route(lambda u: not u.startswith(url), lambda r: r.abort())
    # Nunca abrir Gmail: guardar la URL. Y registrar lo que se copia.
    ctx.add_init_script("""
        window.__abiertas = []; window.__copiado = [];
        window.open = (u) => { window.__abiertas.push(u); return null; };
        document.addEventListener('copy', () => {
          const a = document.activeElement; window.__copiado.push(a && a.value);
        });
        Object.defineProperty(navigator, 'clipboard', { value: {
          writeText: async (t) => { window.__copiado.push(t); } } });
    """)
    p = ctx.new_page()
    errores = []
    p.on("pageerror", lambda e: errores.append(str(e)))
    yield p
    ctx.close()
    assert errores == []


def montos(p):
    return p.eval_on_selector_all("#cob-tbody .js-cob-monto", "els => els.map(e => +e.dataset.raw)")


def ordenar(p, clave, tecla=None):
    link = p.locator(f'#cobTable a.cob-sort-link[data-sort-key="{clave}"]')
    with p.expect_response(lambda r: "/deudas?" in r.url):
        link.press(tecla) if tecla else link.click()


def espera_aria(p, clave, valor):
    pw.expect(p.locator(f'#cobTable th:has(a[data-sort-key="{clave}"])')).to_have_attribute("aria-sort", valor)


CIEN = [n * 100 for n in range(1, 26)]


class TestDeudas:
    def test_click_antes_y_despues_de_un_filtro_ajax(self, pagina):
        pagina.goto("/deudas")
        ordenar(pagina, "monto")
        espera_aria(pagina, "monto", "ascending")
        assert montos(pagina) == CIEN[:20]

        with pagina.expect_response(lambda r: "client_q=cliente" in r.url):
            pagina.fill("#cobClientQ", "cliente")
        espera_aria(pagina, "monto", "ascending")  # el orden sobrevive al filtro

        ordenar(pagina, "monto")
        espera_aria(pagina, "monto", "descending")
        assert montos(pagina) == CIEN[::-1][:20]
        qs = parse_qs(urlsplit(pagina.url).query)
        assert (qs["client_q"], qs["sort"], qs["direction"], qs["page"]) == (["cliente"], ["monto"], ["desc"], ["1"])

        pagina.click("#cobPagination a:has-text('Siguiente')")
        pagina.wait_for_url("**page=2**")
        assert montos(pagina) == CIEN[::-1][20:]
        ordenar(pagina, "cliente")
        espera_aria(pagina, "cliente", "ascending")
        assert len(montos(pagina)) == 20  # volvió a la página 1

    def test_teclado_y_foco(self, pagina):
        pagina.goto("/deudas")
        ordenar(pagina, "dias", "Enter")
        espera_aria(pagina, "dias", "ascending")
        assert pagina.evaluate("document.activeElement.dataset.sortKey") == "dias"
        with pagina.expect_response(lambda r: "direction=desc" in r.url):
            pagina.keyboard.press("Enter")
        espera_aria(pagina, "dias", "descending")

    def test_conserva_el_scroll_horizontal(self, pagina):
        pagina.goto("/deudas")
        ordenar(pagina, "status")  # queda fuera de pantalla: el click scrollea la tabla
        espera_aria(pagina, "status", "ascending")
        assert pagina.evaluate("document.querySelector('#cobResults .table-responsive').scrollLeft") > 0

    def test_orden_guardado_y_limpiar_filtros(self, pagina):
        pagina.goto("/deudas")
        ordenar(pagina, "monto")
        espera_aria(pagina, "monto", "ascending")
        pagina.goto("/pedidos")
        pagina.goto("/deudas")  # sin querystring: se restaura la de localStorage
        pagina.wait_for_url("**sort=monto**")
        espera_aria(pagina, "monto", "ascending")
        assert montos(pagina) == CIEN[:20]

        with pagina.expect_response(lambda r: "/deudas?" in r.url):
            pagina.click("#cobBtnClearAll")
        espera_aria(pagina, "monto", "none")


class TestEncabezadoFlotante:
    """El encabezado flotante es un clon del <thead> (layout.html, .sticky-thead-wrap)."""

    CLON = ".sticky-thead-wrap"

    def flechas(self, p, raiz):
        return p.eval_on_selector_all(
            f"{raiz} .cob-sort-arrow", "els => els.map(e => e.textContent.trim())")

    def comprobar(self, p, clave, valor):
        """Un solo clon, a la vista, alineado y con las mismas flechas que la tabla."""
        espera_aria(p, clave, valor)
        clon = p.locator(self.CLON)
        pw.expect(clon).to_have_count(1)
        pw.expect(clon).to_be_visible()
        assert self.flechas(p, self.CLON) == self.flechas(p, "#cobTable")
        assert self.alineado(p) == 11

    def alineado(self, p):
        """Cada título clonado sobre su columna y el clon dentro del contenedor. Devuelve las columnas visibles."""
        m = p.evaluate("""() => {
          const caja = e => e.getBoundingClientRect();
          const tabla = document.querySelector('table.table-sticky');
          const clon = document.querySelector('.sticky-thead-wrap');
          const clonados = [...clon.querySelectorAll('th')];
          const c = caja(tabla.closest('.table-responsive')), w = caja(clon);
          return {
            visible: getComputedStyle(clon).display !== 'none',
            columnas: [...tabla.tHead.querySelectorAll('th')].map((th, i) => {
              const r = caja(th), k = caja(clonados[i]);
              return [r.width, r.left, k.width, k.left]; }),
            contenedor: [c.left, c.right], clon: [w.left, w.right],
          };
        }""")
        assert m["visible"]
        assert m["clon"] == pytest.approx(m["contenedor"], abs=1)
        for ancho, izq, ancho_clon, izq_clon in m["columnas"]:
            assert (ancho > 0) == (ancho_clon > 0)
            if ancho:
                assert izq_clon == pytest.approx(izq, abs=3)
        return sum(1 for ancho, *_ in m["columnas"] if ancho)

    def scrollear(self, p, fraccion):
        p.evaluate("""f => { const r = document.querySelector('table.table-sticky').closest('.table-responsive');
                              r.scrollLeft = f * (r.scrollWidth - r.clientWidth); }""", fraccion)
        # El evento scroll se despacha en el próximo cuadro
        p.evaluate("() => new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(ok)))")

    def mostrar(self, p):
        """Baja la página hasta que aparece el encabezado flotante."""
        p.evaluate("""() => { const t = document.querySelector('table.table-sticky');
                             window.scrollTo(0, t.getBoundingClientRect().top + window.scrollY + 150); }""")
        pw.expect(p.locator(self.CLON)).to_be_visible()

    def ordenar_desde_el_clon(self, p, clave):
        with p.expect_response(lambda r: "/deudas?" in r.url):
            p.click(f'{self.CLON} a[data-sort-key="{clave}"]')

    def test_sobrevive_a_un_refresco_ajax(self, pagina):
        pagina.goto("/deudas")
        pagina.mouse.wheel(0, 500)
        pw.expect(pagina.locator(self.CLON)).to_be_visible()
        y = pagina.evaluate("window.scrollY")
        # Ordenar sin mover la pantalla, como con el teclado
        with pagina.expect_response(lambda r: "/deudas?" in r.url):
            pagina.evaluate("document.querySelector('#cobTable a[data-sort-key=monto]').click()")
        self.comprobar(pagina, "monto", "ascending")
        pagina.mouse.wheel(0, -40)  # el clon viejo se apagaba en el primer scroll
        pagina.wait_for_function("y => window.scrollY < y", arg=y)
        self.comprobar(pagina, "monto", "ascending")

    def test_ordena_con_el_mouse_sin_acumular_clones(self, pagina):
        pagina.goto("/deudas")
        pagina.evaluate("window.__sinRecargar = true")
        pagina.mouse.wheel(0, 500)
        for valor in ("ascending", "descending", "ascending", "descending"):
            self.ordenar_desde_el_clon(pagina, "monto")
            self.comprobar(pagina, "monto", valor)
        assert montos(pagina) == CIEN[::-1][:20]
        assert pagina.evaluate("window.__sinRecargar") is True
        pagina.evaluate("window.scrollTo(0, 0)")
        pw.expect(pagina.locator(self.CLON)).to_be_hidden()

    def test_conserva_el_scroll_horizontal(self, pagina):
        posicion = f"document.querySelector('{self.CLON} th').getBoundingClientRect().left"
        pagina.goto("/deudas")
        pagina.evaluate("document.querySelector('#cobResults .table-responsive').scrollLeft = 200")
        pagina.mouse.wheel(0, 500)
        pw.expect(pagina.locator(self.CLON)).to_be_visible()
        antes = pagina.evaluate(posicion)
        self.ordenar_desde_el_clon(pagina, "dias")
        espera_aria(pagina, "dias", "ascending")
        assert pagina.evaluate("document.querySelector('#cobResults .table-responsive').scrollLeft") == 200
        assert pagina.evaluate(posicion) == antes

    def test_no_agrega_paradas_de_teclado_ni_ids(self, pagina):
        pagina.goto("/deudas")
        pagina.mouse.wheel(0, 500)
        self.ordenar_desde_el_clon(pagina, "monto")
        self.comprobar(pagina, "monto", "ascending")
        assert pagina.eval_on_selector_all(
            f"{self.CLON} :is(a, button, input, select, [tabindex])", "els => els.filter(e => e.tabIndex >= 0).length") == 0
        assert pagina.locator(f"{self.CLON} [id]").count() == 0
        # El foco queda en el encabezado real, no en el clon que se descartó
        assert pagina.evaluate("document.activeElement.closest('#cobTable') !== null")

    @pytest.mark.parametrize("ancho", [1440, 1280, 390])
    @pytest.mark.parametrize("ruta", ["/deudas", "/status?status=ENTREGADO", "/historial?per_page=50",
                                      "/historial/eliminados", "/clientes", "/empresas"])
    def test_alineado_en_todas_las_pantallas(self, pagina, ruta, ancho):
        pagina.set_viewport_size({"width": ancho, "height": 600})
        pagina.goto(ruta)
        assert pagina.locator(self.CLON).count() == pagina.locator("table.table-sticky").count() == 1
        self.mostrar(pagina)
        for fraccion in (0, 0.5, 1):
            self.scrollear(pagina, fraccion)
            assert self.alineado(pagina) >= 5
            if ancho > 992:  # con menú lateral: el clon no lo tapa
                assert pagina.evaluate("""() => {
                    const m = document.querySelector('#appSidebar').getBoundingClientRect();
                    const y = document.querySelector('.sticky-thead-wrap').getBoundingClientRect().top + 10;
                    return [m.left + 5, m.right - 5].every(
                      x => !document.elementFromPoint(x, y)?.closest('.sticky-thead-wrap')); }""")

    @pytest.mark.parametrize("clave", ["dias", "status"])
    def test_click_con_la_tabla_corrida_ordena_esa_columna(self, pagina, clave):
        pagina.goto("/deudas")
        self.mostrar(pagina)
        self.scrollear(pagina, 1)
        # Click por coordenadas, sobre la columna REAL: tiene que caer en su título
        x = pagina.evaluate("""c => { const r = document.querySelector(`#cobTable a[data-sort-key=${c}] span`)
                                     .getBoundingClientRect(); return r.left + r.width / 2; }""", clave)
        y = pagina.evaluate(f"document.querySelector('{self.CLON}').getBoundingClientRect().top + 30")
        with pagina.expect_response(lambda r: f"sort={clave}" in r.url):
            pagina.mouse.click(x, y)
        self.comprobar(pagina, clave, "ascending")

    def test_alineado_despues_de_cambiar_el_tamano(self, pagina):
        pagina.goto("/deudas")
        self.mostrar(pagina)
        self.scrollear(pagina, 1)
        for ancho in (1280, 1024, 1440):
            pagina.set_viewport_size({"width": ancho, "height": 900})
            self.mostrar(pagina)
            self.scrollear(pagina, 0.5)
            self.alineado(pagina)


class TestBorradorSinMarca:
    def elegir(self, p, cliente, empresa):
        """Elige por código: Tom Select tapa los <select> nativos."""
        p.evaluate("""v => { const s = document.getElementById('pedido_cliente');
                             s.value = v; s.dispatchEvent(new Event('change', {bubbles: true})); }""", str(cliente))
        p.wait_for_function("document.querySelectorAll('#pedido_empresa option').length === 3")
        p.evaluate("""v => { const s = document.getElementById('pedido_empresa');
                             s.value = v; s.dispatchEvent(new Event('change', {bubbles: true})); }""", str(empresa))

    def test_vista_previa_copia_y_mail(self, pagina, sitio):
        ids = sitio[2]
        pagina.goto("/pedidos")
        self.elegir(pagina, ids["cliente"], ids["marca"])
        assert pagina.evaluate("document.getElementById('pedido_empresa').selectedOptions[0].text") \
            == "Razón Uno SRL (MarcaUno)"
        pagina.fill("#pedido_nota", "Urgente")
        texto = "Pedido Cliente SA - Razón Uno SRL\n\nUrgente"
        pw.expect(pagina.locator("#pedido_preview")).to_have_value(texto)

        pagina.click("#copy-preview-btn")
        assert pagina.evaluate("window.__copiado") == [texto]

        pagina.click("#gmail-draft-btn")
        assert pagina.evaluate("window.__copiado.at(-1)") == texto
        qs = parse_qs(urlsplit(pagina.evaluate("window.__abiertas[0]")).query)
        assert qs["su"] == ["Pedido Cliente SA - Razón Uno SRL"]
        assert qs["body"][0].replace("\r\n", "\n") == texto

    def test_empresa_sin_marca(self, pagina, sitio):
        ids = sitio[2]
        pagina.goto("/pedidos")
        self.elegir(pagina, ids["cliente"], ids["sin_marca"])
        pw.expect(pagina.locator("#pedido_preview")).to_have_value("Pedido Cliente SA - Razón Dos SRL")

    def test_editar_pedido(self, pagina, sitio):
        pagina.goto(f"/pedidos?order_id={sitio[2]['pedido']}")
        pw.expect(pagina.locator("#pedido_preview")).to_have_value(
            "Pedido Cliente SA - Razón Uno SRL\n\n10 cajas")

    def test_cargar_borrador_pendiente(self, pagina, sitio):
        ids = sitio[2]
        r = pagina.request.post("/api/pedidos/drafts", form={
            "client_id": ids["cliente"], "company_id": ids["marca"], "nota": "Guardado"})
        assert r.ok
        pagina.goto("/pedidos")
        pagina.click("#pending-open-btn")
        # La lista de Pendientes sigue mostrando la marca
        fila = pagina.locator("#drafts-tbody tr", has_text="Razón Uno SRL (MarcaUno)")
        fila.locator("button:has-text('Cargar')").click()
        pw.expect(pagina.locator("#pedido_preview")).to_have_value(
            "Pedido Cliente SA - Razón Uno SRL\n\nGuardado")
