/* Boton "Ver" de /clientes y /empresas: despliega, debajo de la fila, la tabla
 * de cobranzas atrasadas y resuelve sus acciones. Markup y estilos en
 * templates/_cobranzas_atrasadas.html; las filas las arma el backend.
 *
 * Dos reglas:
 *   - Se manda SOLO el campo que el usuario cambio. /cobranzas/<id>/update toca
 *     unicamente lo que recibe, asi que un vencimiento calculado no se persiste
 *     por guardar otra cosa.
 *   - Despues de cada accion se le vuelve a pedir la tabla al servidor y se copia
 *     el resultado sobre la que esta abierta. El filtro, los dias, el estado y el
 *     numero del boton no se calculan aca. Las filas se actualizan en el lugar
 *     para no perder el scroll, el foco ni lo que se este tipeando en otra.
 */
(function(){
  'use strict';

  var cfg = document.currentScript.dataset;
  var KIND = 'COBRANZA_ATRASADA';

  function toast(msg, variante){ window.showToast ? window.showToast(msg, variante) : alert(msg); }

  // ── Red ──────────────────────────────────────────────────────────────────
  // Resuelve con el JSON si salio bien; si no, rechaza con un Error mostrable.
  function pedir(url, datos){
    var opciones = { credentials: 'same-origin', headers: { 'X-Requested-With': 'XMLHttpRequest' } };
    if (datos){
      opciones.method = 'POST';
      opciones.body = new URLSearchParams(datos);
    }
    return fetch(url, opciones).catch(function(){
      throw new Error('Error de conexión. Probá de nuevo.');
    }).then(function(r){
      // Con la sesion vencida el servidor redirige al login y contesta 200.
      if (r.redirected && /\/login/.test(r.url)) throw new Error('Tu sesión venció. Volvé a ingresar.');
      if (r.status === 403) throw new Error('No tenés permiso para esta cobranza.');
      return r.json().catch(function(){ return null; }).then(function(json){
        if (r.ok && json && json.ok) return json;
        if (json && json.error === 'NO_ENTREGADO'){
          throw new Error('No se puede marcar como cobrado sin entrega efectiva. Cargala desde el menú de la fila, en Editar.');
        }
        throw new Error('No se pudo completar la acción (error ' + r.status + ').');
      });
    });
  }

  // ── Panel ────────────────────────────────────────────────────────────────
  function panelDe(boton){ return document.getElementById(boton.dataset.panel); }
  function botonDe(panel){ return document.querySelector('.js-ver-cobranzas[data-panel="' + panel.id + '"]'); }
  function filaDe(orderId){ return document.querySelector('.js-atr-fila[data-order-id="' + orderId + '"]'); }

  function ajustarAncho(panel){
    var marco = panel.parentElement && panel.closest('.table-responsive');
    var caja = panel.querySelector('.cob-atr-panel');
    if (marco && caja) caja.style.width = marco.clientWidth + 'px';
  }
  function ajustarTodos(){ document.querySelectorAll('.cob-atr-fila-panel').forEach(ajustarAncho); }
  // El ancho visible tambien cambia al ocultar el menu lateral, sin resize.
  if (window.ResizeObserver){
    var marco = document.querySelector('#clientes-table, #empresas-table');
    marco = marco && marco.closest('.table-responsive');
    if (marco) new ResizeObserver(ajustarTodos).observe(marco);
  } else {
    window.addEventListener('resize', ajustarTodos);
  }

  function ponerTotal(boton, total){
    var numero = boton.querySelector('.js-ver-total');
    var diferencia = total - (parseInt(numero.textContent, 10) || 0);
    numero.textContent = String(total);
    boton.querySelector('.js-ver-total-wrap').classList.toggle('d-none', total <= 0);
    var fila = boton.closest('tr');
    fila.setAttribute('data-alertas-count', String(total));
    fila.setAttribute('data-has-alertas', total > 0 ? '1' : '0');

    // Todos, porque el encabezado fijo (layout.html) es una copia con los mismos ids.
    document.querySelectorAll('[id="totalAlertasCount"]').forEach(function(general){
      var nuevo = Math.max(0, (parseInt(general.textContent, 10) || 0) + diferencia);
      general.textContent = String(nuevo);
      general.closest('[id="totalAlertasWrap"]').classList.toggle('d-none', nuevo <= 0);
    });
  }

  function cerrar(boton){
    var panel = panelDe(boton);
    if (panel) panel.remove();
    boton.setAttribute('aria-expanded', 'false');
    boton.removeAttribute('aria-controls');
    limpiarCalendarios();
  }

  function abrir(boton){
    if (cfg.acordeon === '1'){
      document.querySelectorAll('.js-ver-cobranzas[aria-expanded="true"]').forEach(cerrar);
    }
    var fila = boton.closest('tr');
    var panel = document.createElement('tr');
    panel.id = boton.dataset.panel;
    panel.className = 'cob-atr-fila-panel';
    // Los ordenadores de columna mueven todas las filas del tbody por estos
    // data-*: con los mismos valores (el sort es estable) el panel viaja pegado
    // a la suya.
    ['razon', 'nombre', 'prov', 'marca'].forEach(function(clave){
      if (fila.hasAttribute('data-' + clave)) panel.setAttribute('data-' + clave, fila.getAttribute('data-' + clave));
    });
    panel.innerHTML = '<td class="cob-atr-celda"><div class="cob-atr-clip"><div class="cob-atr-panel" role="region"></div></div></td>';
    panel.firstChild.colSpan = fila.children.length;
    panel.querySelector('.cob-atr-panel').setAttribute('aria-label', 'Cobranzas atrasadas de ' + boton.dataset.nombre);
    fila.after(panel);
    ajustarAncho(panel);
    boton.setAttribute('aria-expanded', 'true');
    boton.setAttribute('aria-controls', panel.id);
    cargar(boton, panel);
  }

  function cargar(boton, panel){
    var caja = panel.querySelector('.cob-atr-panel');
    caja.innerHTML = '<div class="text-muted p-2" role="status">Cargando…</div>';
    pedir(boton.dataset.url).then(function(json){
      if (!panel.isConnected) return;
      caja.innerHTML = json.html;
      ponerTotal(boton, json.count);
      montarFechas(panel);
    }).catch(function(err){
      if (!panel.isConnected) return;
      caja.innerHTML = '<div class="alert alert-danger d-flex align-items-center gap-2 mb-0" role="alert">' +
        '<span></span><button type="button" class="btn btn-sm btn-outline-danger js-atr-reintentar">Reintentar</button></div>';
      caja.querySelector('span').textContent = err.message;
    });
  }

  // Copia sobre la tabla abierta lo que contesta el servidor. Devuelve una
  // promesa con true si la cobranza `orderId` sigue en la lista.
  function refrescar(panel, orderId){
    var boton = botonDe(panel);
    if (!panel.isConnected || !boton) return Promise.resolve(true);
    var turno = panel._turno = (panel._turno || 0) + 1;
    return pedir(boton.dataset.url).then(function(json){
      var doc = new DOMParser().parseFromString(json.html, 'text/html');
      var nueva = function(id){ return doc.querySelector('.js-atr-fila[data-order-id="' + id + '"]'); };
      var sigue = !!nueva(orderId);
      // Si mientras tanto salio otro pedido, manda ese: este ya es viejo.
      if (turno !== panel._turno || !panel.isConnected) return sigue;

      var vecina = null;
      Array.from(panel.querySelectorAll('.js-atr-fila')).forEach(function(fila){
        var otra = nueva(fila.dataset.orderId);
        if (otra) return actualizarFila(fila, otra);
        vecina = fila.nextElementSibling || fila.previousElementSibling;
        fila.remove();
      });
      // El foco se mueve solo si quedo huerfano: si el usuario ya esta en otra fila
      // no se le saca.
      var foco = document.activeElement;
      var huerfano = !foco || foco === document.body || !!foco.closest('#cobAtrConfirmar, #cobAtrEditar');
      ponerTotal(boton, json.count);
      if (window.refreshNotifCount) window.refreshNotifCount();
      if (json.count === 0){
        cerrar(boton);
        if (huerfano) boton.focus({ preventScroll: true });
      } else if (vecina && vecina.isConnected && huerfano){
        vecina.querySelector('.js-atr-menu').focus({ preventScroll: true });
      }
      limpiarCalendarios();
      return sigue;
    });
  }

  function actualizarFila(fila, nueva){
    ['entrega', 'monto', 'forma'].forEach(function(clave){ fila.dataset[clave] = nueva.dataset[clave]; });
    ['.js-atr-dias', '.js-atr-status'].forEach(function(sel){
      fila.querySelector(sel).innerHTML = nueva.querySelector(sel).innerHTML;
    });
    fila.querySelector('.js-atr-calculado').className = nueva.querySelector('.js-atr-calculado').className;
    nueva.querySelectorAll('.js-atr-fecha').forEach(function(otro){
      var input = campo(fila, otro.name);
      // Si no cambio no se toca (puede haber una fecha a medio tipear), y si queda
      // otro guardado en cola lo actualiza ese cuando termine.
      if (fila._pendientes || input.value === otro.value) return;
      ponerFecha(input, otro.value);
      input.dataset.guardado = otro.value;
    });
  }

  // ── Fechas ───────────────────────────────────────────────────────────────
  // flatpickr deja el input original oculto (con name, en AAAA-MM-DD) y agrega
  // al lado uno visible sin name y con las mismas clases: por eso se busca por name.
  function campo(raiz, nombre){ return raiz.querySelector('input[name="' + nombre + '"]'); }

  function ponerFecha(input, iso){
    if (input._flatpickr) input._flatpickr.setDate(iso || null, false, 'Y-m-d');
    input.value = iso;
  }

  var flatpickrListo = null;
  function cargarFlatpickr(){
    if (window.flatpickr) return Promise.resolve();
    if (!flatpickrListo) flatpickrListo = new Promise(function(ok, falla){
      var css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = cfg.flatpickrCss;
      document.head.appendChild(css);
      var js = document.createElement('script');
      js.src = cfg.flatpickrJs;
      js.onload = ok;
      js.onerror = function(){ flatpickrListo = null; falla(new Error('No se pudo cargar el calendario.')); };
      document.head.appendChild(js);
    });
    return flatpickrListo;
  }

  var calendarios = [];
  function montarFechas(raiz, opciones){
    return cargarFlatpickr().then(function(){
      raiz.querySelectorAll('input.js-atr-fecha[name], input.js-atr-fecha-modal[name]').forEach(function(input){
        if (input._flatpickr || !input.isConnected) return;
        calendarios.push(window.flatpickr(input, Object.assign({
          altInput: true, altFormat: 'd/m/Y', dateFormat: 'Y-m-d', allowInput: true, disableMobile: true,
          onReady: function(_, __, fp){
            var etiqueta = input.getAttribute('aria-label') ||
              (input.id && raiz.querySelector('label[for="' + input.id + '"]').textContent);
            fp.altInput.setAttribute('aria-label', etiqueta);
          },
          // En iOS tocar afuera cierra el calendario pero deja el foco, y despues
          // no vuelve a abrir (mismo arreglo que en cobranzas.html).
          onClose: function(_, __, fp){
            if (document.activeElement === fp.altInput) fp.altInput.blur();
          }
        }, opciones || {})));
      });
    }).catch(function(err){ toast(err.message + ' Podés escribir la fecha como AAAA-MM-DD.', 'warning'); });
  }
  // Los calendarios cuelgan de <body>: se destruyen cuando su fila ya no esta.
  function limpiarCalendarios(){
    calendarios = calendarios.filter(function(fp){
      if (fp.input && fp.input.isConnected) return true;
      try { fp.destroy(); } catch(e) { /* ya destruido */ }
      return false;
    });
  }
  document.addEventListener('DOMContentLoaded', function(){
    // El buscador repinta el tbody entero y se lleva los paneles abiertos.
    if (window.SirioList) window.SirioList.onChange(limpiarCalendarios);
  });

  // ── Acciones ─────────────────────────────────────────────────────────────
  // Una a la vez por fila: dos cambios seguidos llegan al servidor en orden.
  function accion(fila, url, datos, mensajeSigue, mensajeSale){
    var panel = fila.closest('.cob-atr-fila-panel');
    fila._pendientes = (fila._pendientes || 0) + 1;
    fila.setAttribute('aria-busy', 'true');
    var turno = (fila._cola || Promise.resolve()).then(function(){ return pedir(url, datos); });
    fila._cola = turno.catch(function(){}).then(function(){
      if (--fila._pendientes === 0) fila.removeAttribute('aria-busy');
    });
    return turno.then(function(){
      return refrescar(panel, fila.dataset.orderId).then(function(sigue){
        toast(sigue ? mensajeSigue : mensajeSale, 'success');
      }, function(){
        toast('Se guardó, pero no se pudo actualizar la tabla. Recargá la página.', 'warning');
      });
    });
  }
  function urlCobranza(fila, que){ return '/cobranzas/' + fila.dataset.orderId + '/' + que; }

  function guardarFecha(input){
    var fila = input.closest('.js-atr-fila');
    var anterior = input.dataset.guardado;
    var valor = input.value;
    if (!fila || valor === anterior) return;
    input.dataset.guardado = valor;
    var datos = {};
    datos[input.name] = valor;
    var esCobro = input.name === 'fecha_cobro_efectiva';
    accion(fila, urlCobranza(fila, 'update'), datos,
      esCobro ? 'Cobro efectivo actualizado' : 'Vencimiento actualizado',
      esCobro ? 'Marcado como cobrado' : 'Vencimiento actualizado: ya no está atrasada y salió de la lista'
    ).catch(function(err){
      // Se vuelve a lo guardado, salvo que ya haya otro cambio encima.
      if (input.dataset.guardado === valor){
        input.dataset.guardado = anterior;
        ponerFecha(input, anterior);
      }
      toast(err.message, 'danger');
    });
  }

  function modal(id){ return window.bootstrap.Modal.getOrCreateInstance(document.getElementById(id)); }
  // bootstrap ignora hide() mientras dura la animacion de apertura: si todavia no
  // termino, se cierra al terminar.
  var abiertos = {};
  document.addEventListener('shown.bs.modal', function(e){ abiertos[e.target.id] = true; });
  document.addEventListener('hide.bs.modal', function(e){ abiertos[e.target.id] = false; });
  function cerrarModal(id){
    if (abiertos[id]) return modal(id).hide();
    document.getElementById(id).addEventListener('shown.bs.modal', function(){ modal(id).hide(); }, { once: true });
  }
  function abrirModal(id, fila){
    var el = document.getElementById(id);
    el.dataset.orderId = fila.dataset.orderId;
    el.querySelector('.js-atr-quien').textContent = fila.dataset.cliente + ' - ' + fila.dataset.empresa;
    modal(id).show();
    return el;
  }
  // Al cerrar, el foco vuelve a la fila (o queda donde lo puso refrescar()).
  document.addEventListener('hidden.bs.modal', function(e){
    if (!/^cobAtr/.test(e.target.id)) return;
    var fila = filaDe(e.target.dataset.orderId);
    if (fila && document.activeElement === document.body) fila.querySelector('.js-atr-menu').focus({ preventScroll: true });
  });

  function confirmarCobro(){
    var fila = filaDe(document.getElementById('cobAtrConfirmar').dataset.orderId);
    cerrarModal('cobAtrConfirmar');
    if (!fila) return;
    accion(fila, urlCobranza(fila, 'cobrar'), {}, 'Marcado como cobrado', 'Marcado como cobrado')
      .catch(function(err){ toast(err.message, 'danger'); });
  }

  function marcarAlerta(fila, dias){
    var datos = {
      client_id: fila.dataset.clientId, order_id: fila.dataset.orderId, kind: KIND,
      message: 'Cobranza atrasada', severity: 'warning', company: fila.dataset.empresa
    };
    if (dias) datos.days = dias;
    var hecho = dias ? 'Pospuesta ' + dias + (dias === '1' ? ' día' : ' días') : 'Marcada como vista';
    accion(fila, dias ? cfg.urlPosponer : cfg.urlVisto, datos, hecho, hecho)
      .catch(function(err){ toast(err.message, 'danger'); });
  }

  // ── Editar: entrega efectiva, monto y forma de pago ──────────────────────
  function montoVisible(crudo){
    return crudo ? Number(crudo).toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '';
  }
  // "1.250.000,50" o "1250000.50" -> "1250000.50"; '' si esta vacio; null si no
  // es un monto. Un punto seguido de tres digitos es separador de miles.
  function leerMonto(texto){
    var s = texto.replace(/[\s$]/g, '');
    if (!s) return '';
    if (/^\d{1,3}(\.\d{3})+(,\d{1,2})?$/.test(s) || /^\d+(,\d{1,2})?$/.test(s)) s = s.replace(/\./g, '').replace(',', '.');
    else if (!/^\d+\.\d{1,2}$/.test(s)) return null;
    return Number(s).toFixed(2);
  }

  function abrirEditar(fila){
    var el = document.getElementById('cobAtrEditar');
    var form = el.querySelector('form');
    mostrarError('');
    // static: el calendario queda dentro del modal, que retiene el foco.
    montarFechas(form, { static: true }).then(function(){ ponerFecha(form.fecha_entrega_efectiva, fila.dataset.entrega); });
    form.monto.value = montoVisible(fila.dataset.monto);
    form.forma_pago.value = fila.dataset.forma;
    // Si lo guardado no esta entre las opciones queda en "-": comparar contra esto
    // y no contra la fila evita borrarlo sin que el usuario lo haya tocado.
    form.forma_pago.dataset.inicial = form.forma_pago.value;
    abrirModal('cobAtrEditar', fila);
  }
  function mostrarError(msg){
    var caja = document.querySelector('#cobAtrEditar .js-atr-error');
    caja.textContent = msg;
    caja.classList.toggle('d-none', !msg);
  }
  function guardarEdicion(form){
    var fila = filaDe(document.getElementById('cobAtrEditar').dataset.orderId);
    if (!fila) return cerrarModal('cobAtrEditar');
    mostrarError('');
    var monto = leerMonto(form.monto.value);
    if (monto === null){
      mostrarError('El monto no es válido. Escribilo como 1.250.000,50');
      form.monto.focus();
      return;
    }
    var datos = {};
    if (form.fecha_entrega_efectiva.value !== fila.dataset.entrega) datos.fecha_entrega_efectiva = form.fecha_entrega_efectiva.value;
    if (monto !== fila.dataset.monto) datos.monto = monto;
    if (form.forma_pago.value !== form.forma_pago.dataset.inicial) datos.forma_pago = form.forma_pago.value;
    if (!Object.keys(datos).length) return cerrarModal('cobAtrEditar');

    var boton = form.querySelector('[type="submit"]');
    boton.disabled = true;
    accion(fila, urlCobranza(fila, 'update'), datos, 'Cobranza actualizada',
      'Cobranza actualizada: ya no está atrasada y salió de la lista'
    ).then(function(){ cerrarModal('cobAtrEditar'); }, function(err){ mostrarError(err.message); })
      .then(function(){ boton.disabled = false; });
  }

  // ── Eventos (delegados: el listado se repinta por AJAX) ──────────────────
  document.addEventListener('click', function(e){
    var t = e.target.closest('button');
    if (!t) return;
    var es = function(clase){ return t.classList.contains(clase); };
    if (es('js-ver-cobranzas')) return t.getAttribute('aria-expanded') === 'true' ? cerrar(t) : abrir(t);
    if (es('js-atr-confirmar')) return confirmarCobro();
    if (es('js-atr-reintentar')){
      var panel = t.closest('.cob-atr-fila-panel');
      return cargar(botonDe(panel), panel);
    }
    var fila = t.dataset.orderId ? filaDe(t.dataset.orderId) : t.closest('.js-atr-fila');
    if (!fila) return;
    if (es('js-atr-cobrado')) return abrirModal('cobAtrConfirmar', fila);
    if (es('js-atr-editar')) return abrirEditar(fila);
    if (es('js-atr-alerta')) return marcarAlerta(fila, t.dataset.dias);
    if (es('js-atr-copiar-venc')){
      var venc = campo(fila, 'pago_estimado').value;
      if (!venc) return toast('No hay vencimiento para copiar', 'warning');
      var cobro = campo(fila, 'fecha_cobro_efectiva');
      ponerFecha(cobro, venc);
      guardarFecha(cobro);
    }
  });

  document.addEventListener('change', function(e){
    if (e.target.name && e.target.classList.contains('js-atr-fecha')) guardarFecha(e.target);
  });

  document.addEventListener('submit', function(e){
    if (!e.target.closest('#cobAtrEditar')) return;
    e.preventDefault();
    guardarEdicion(e.target);
  });
})();
