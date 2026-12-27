/* Montos -- UNICO parser y formateador de importes del frontend.
 *
 * TRES FORMAS
 *   canonica  "1250000.50"     lo que viaja al servidor: sin miles, punto, dos decimales.
 *   visible   "1.250.000,50"   lo que se ve; sin ",00" cuando no hay centavos.
 *   servidor  "1250000.50"     str(Decimal) o un float, en data-raw o JSON. Tambien se
 *                              aceptan borradores viejos guardados como visible.
 *
 * QUE SE ENTIENDE (el servidor usa la misma regla en utils/montos.py)
 *   1.250.000,50 | 12500,50 | 1.250.000    argentino
 *   1250000.50   | 1234.56  | 1234.5       punto con 1 o 2 cifras detras: decimal
 *   3.040        | 1.234                   punto con 3 cifras detras: MILES (3040, 1234).
 *       Aca no hay duda porque el campo muestra enseguida lo que entendio; por eso al
 *       servidor va "3040.00" y nunca "3.040", que el servidor rechaza.
 *   Pegado, ademas: "$", espacios, 1,234.56 y 1,234,567 (EE.UU.). Mas de dos decimales se
 *       cortan. "1,234" (¿1234 o 1,23?), negativos y texto se RECHAZAN con un aviso.
 *
 * NO TOCADO = NO ENVIADO
 *   enlazar() deja el hidden deshabilitado mientras el importe sea el que vino del
 *   servidor, asi guardar otro campo no lo manda ni lo cambia. Borrarlo a proposito
 *   si se manda (vacio). Despues de un guardado por AJAX hay que llamar a guardado().
 */
(function (global) {
  'use strict';

  function digitos(v) { return String(v == null ? '' : v).replace(/\D+/g, ''); }
  function sinCeros(d) { return d.replace(/^0+(?!$)/, ''); }
  function conMiles(d) { return sinCeros(d).replace(/\B(?=(\d{3})+(?!\d))/g, '.'); }
  function canonico(entero, dec) { return (sinCeros(digitos(entero)) || '0') + '.' + (digitos(dec) + '00').slice(0, 2); }

  /* Texto -> canonico; '' si esta vacio; null si no es un importe. */
  function leer(texto) {
    var s = String(texto == null ? '' : texto).replace(/[\s$]/g, '').replace(/[.,]$/, '');
    if (!s) return '';
    var m = s.match(/^(\d+|\d{1,3}(?:\.\d{3})+)(?:,(\d{1,2}))?$/)      // argentino
         || s.match(/^(\d+|\d{1,3}(?:\.\d{3})+)\.(\d{1,2})$/);        // punto decimal
    return m ? canonico(m[1], m[2]) : null;
  }

  /* Texto pegado -> canonico, o null si no es un importe positivo e inequivoco. */
  function leerPegado(texto) {
    var s = String(texto == null ? '' : texto).replace(/ARS|U\$S|US\$|\$/gi, '').replace(/\s+/g, '');
    var c = leer(s);
    if (c !== null) return c;
    var m = s.match(/^(\d{1,3}(?:,\d{3})+)\.(\d+)$/)                  // 1,234.56
         || s.match(/^(\d{1,3}(?:\.\d{3})+),(\d+)$/)                  // 1.234,5678
         || s.match(/^(\d{1,3}(?:,\d{3}){2,})$/);                     // 1,234,567
    if (m) return canonico(m[1], m[2]);
    if (/^[1-9]\d{0,2},\d{3}$/.test(s)) return null;                  // 1,234: ambiguo
    m = s.match(/^(\d+)[.,](\d+)$/);                                  // 1234.5678
    return m ? canonico(m[1], m[2]) : null;
  }

  /* Canonico -> visible. */
  function visible(c) {
    if (!c) return '';
    var p = c.split('.');
    return conMiles(p[0]) + (p[1] && p[1] !== '00' ? ',' + p[1] : '');
  }

  /* Valor del servidor (numero o texto) -> canonico. */
  function deServidor(v) {
    return leer(typeof v === 'number' ? v.toFixed(2) : v) || '';
  }

  /* Para cuentas en pantalla: numero, texto de un campo o String(numero) con ruido
     binario ("0.30000000000000004", "-12.5"). 0 si no se entiende. */
  function aNumero(v) {
    if (typeof v === 'number') return isNaN(v) ? 0 : v;
    var s = String(v == null ? '' : v).trim();
    var signo = s.charAt(0) === '-' ? -1 : 1;
    var c = leer(s.replace(/^-/, ''));
    var n = c === null ? Number(s.replace(/^-/, '')) : Number(c || 0);
    return isNaN(n) ? 0 : signo * n;
  }

  // ── Mientras se escribe ──────────────────────────────────────────────────
  // Los puntos los pone el formateador, salvo el que acaba de escribir el usuario:
  // ese puede ser de miles ("1.500") o decimal ("1234.56", el punto del teclado
  // numerico). Queda en espera hasta que haya tres cifras detras (miles) o termine.
  function cola(s) { var i = s.lastIndexOf('.'); return i < 0 ? null : s.slice(i + 1); }
  function puntos(s) { return s.split('.').length - 1; }

  function formatear(el) {
    var antes = el.__montoAntes == null ? '' : el.__montoAntes;
    var crudo = el.value;
    var sel = typeof el.selectionStart === 'number' ? el.selectionStart : crudo.length;
    var s = crudo.replace(/[^\d.,]/g, '');
    var coma = s.indexOf(',');
    var punto = false;
    if (coma < 0 && puntos(s)) {
      var agregado = digitos(antes) === digitos(s) && puntos(s) === puntos(antes) + 1;
      punto = agregado || el.__montoTecla === '.' || !!(el.__montoPunto &&
        (digitos(antes) !== digitos(s) || cola(antes) === cola(s)));
    }
    var nuevo;
    if (coma >= 0) {
      nuevo = (conMiles(digitos(s.slice(0, coma))) || '0') + ',' + digitos(s.slice(coma)).slice(0, 2);
    } else if (punto && agregado && sel > 0 && crudo.charAt(sel - 1) === '.' && sel < crudo.length) {
      // Punto escrito en el medio: decide lo que quedo detras del cursor.
      var detras = digitos(crudo.slice(sel));
      punto = detras.length < 3;
      nuevo = punto ? (conMiles(digitos(crudo.slice(0, sel))) || '0') + '.' + detras : conMiles(digitos(s));
    } else if (punto && cola(s).length < 3) {
      nuevo = (conMiles(digitos(s.slice(0, s.lastIndexOf('.')))) || '0') + '.' + cola(s);
    } else {
      punto = false;
      nuevo = digitos(s) ? conMiles(digitos(s)) : '';
    }
    el.__montoPunto = punto;
    el.__montoTecla = null;
    el.__montoAntes = nuevo;
    if (nuevo === crudo) return;
    var separador = /[.,]/.test(crudo.charAt(sel - 1)) && (punto || coma >= 0);
    var n = digitos(crudo.slice(0, sel)).length;
    el.value = nuevo;
    if (el !== document.activeElement) return;
    var pos = nuevo.length;
    if (sel < crudo.length) {
      pos = 0;
      for (var vistos = 0; pos < nuevo.length && vistos < n; pos++) if (/\d/.test(nuevo.charAt(pos))) vistos++;
      if (separador && /[.,]/.test(nuevo.charAt(pos))) pos++;
    }
    try { el.setSelectionRange(pos, pos); } catch (e) { /* sin seleccion */ }
  }

  function poner(el, texto) {
    el.value = texto;
    el.__montoAntes = texto;
    el.__montoPunto = false;
  }

  function avisar(el, texto) {
    if (global.showToast) global.showToast('«' + String(texto).trim().slice(0, 40) + '» no se puede usar como monto. Escribilo como 1.250.000,50', 'danger');
    el.classList.add('is-invalid');
  }

  /* false (y avisa) si algun importe del form no se entiende. form.submit() no dispara
     `submit`: quien lo use tiene que llamarla antes. */
  function comprobar(form) {
    var malo = Array.prototype.filter.call(form.elements, function (el) {
      return el.matches(CAMPO) && !el.disabled && leer(el.value) === null;
    })[0];
    if (!malo) return true;
    malo.focus();
    avisar(malo, malo.value);
    return false;
  }

  // ── Eventos: delegados y en captura, corren antes que los de cada pantalla ─
  var CAMPO = 'input.js-monto';
  function campo(e) { return e.target && e.target.matches && e.target.matches(CAMPO) ? e.target : null; }

  function instalar(doc) {
    doc.addEventListener('beforeinput', function (e) {
      var el = campo(e);
      if (!el) return;
      el.__montoAntes = el.value;
      el.__montoTecla = e.data;
    }, true);
    doc.addEventListener('input', function (e) {
      var el = campo(e);
      if (!el) return;
      if (e.isComposing) { sincronizar(el); return; }
      el.classList.remove('is-invalid');
      var entero = e.data && e.data.length > 1 && el.value === e.data;
      if (entero || e.inputType === 'insertFromDrop' || (!e.inputType && !e.montoListo)) {
        // Llego un texto entero (arrastrado o autocompletado): vale la regla de pegar.
        var c = leerPegado(el.value);
        // Si no se entiende queda escrito y marcado: asi nadie guarda otra cosa sin verlo.
        if (c === null) avisar(el, el.value);
        else poner(el, visible(c));
      } else if (!e.montoListo) formatear(el);
      sincronizar(el);
    }, true);
    // Teclados que escriben por composicion (algunos Android): se formatea al terminar.
    doc.addEventListener('compositionend', function (e) {
      var el = campo(e);
      if (el) { formatear(el); sincronizar(el); }
    }, true);
    doc.addEventListener('paste', function (e) {
      var el = campo(e);
      if (!el || el.readOnly || el.disabled || !e.clipboardData) return;
      e.preventDefault();
      var texto = e.clipboardData.getData('text');
      var ini = el.selectionStart, fin = el.selectionEnd;
      var resto = el.value.slice(0, ini) + el.value.slice(fin);
      // Solo digitos en el medio de un importe: se insertan. Si no, reemplaza todo.
      var c = resto && /^\s*\d+\s*$/.test(texto)
        ? leer((el.value.slice(0, ini) + digitos(texto) + el.value.slice(fin)).replace(/\./g, ''))
        : leerPegado(texto);
      if (!c) { avisar(el, texto); return; }
      poner(el, visible(c));
      var ev = new Event('input', { bubbles: true });
      ev.montoListo = true;
      el.dispatchEvent(ev);
      // Un cambio por codigo no dispara change al salir: las grillas guardan con change.
      el.__montoPegado = true;
    }, true);
    doc.addEventListener('blur', function (e) {
      var el = campo(e);
      if (!el) return;
      var c = leer(el.value);
      if (c !== null) poner(el, visible(c));
      if (el.__montoPegado) {
        el.__montoPegado = false;
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }, true);
    doc.addEventListener('submit', function (e) {
      if (e.target.dataset.montoPropio !== undefined) return;   // el form muestra su propio error
      if (comprobar(e.target)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
    }, true);
    // Mientras un envio esta en curso no se sabe que hay guardado: volver al valor
    // original tambien se manda, hasta que guardado() confirme.
    doc.addEventListener('formdata', function (e) {
      Array.prototype.forEach.call(e.target.elements, function (el) {
        if (el.__montoHidden && !el.__montoHidden.disabled) el.__montoEnviado = true;
      });
    }, true);
    doc.addEventListener('change', function (e) {
      var el = campo(e);
      if (el) el.__montoPegado = false;
    }, true);
  }

  // ── Campo visible + hidden ───────────────────────────────────────────────
  function sincronizar(el) {
    var hidden = el.__montoHidden;
    if (!hidden) return;
    var c = leer(el.value);
    // Lo que no se entiende viaja tal cual, para que el servidor lo rechace con un mensaje.
    hidden.value = c === null ? el.value : c;
    hidden.disabled = c === el.__montoInicial && !el.__montoEnviado;
  }

  function enlazar(el) {
    if (el.__montoHidden) return;
    // El hidden de al lado antes que el id: las tarjetas del celular copian la celda con ids repetidos.
    var hidden = el.parentNode.querySelector('input[type="hidden"]') || document.getElementById(el.dataset.hidden);
    if (!hidden) return;
    el.__montoHidden = hidden;
    el.__montoInicial = deServidor(el.dataset.raw);
    poner(el, visible(el.__montoInicial));
    sincronizar(el);
  }

  function enlazarTodo(raiz) {
    (raiz || document).querySelectorAll('input.js-monto[data-hidden]').forEach(enlazar);
  }

  /* El servidor acepto `datos` (el FormData enviado): lo enviado pasa a ser lo guardado,
     tambien en la copia del campo que hacen las tarjetas del celular. */
  function guardado(form, datos) {
    Array.prototype.forEach.call(form.elements, function (el) {
      var hidden = el.__montoHidden;
      if (!hidden || !datos.has(hidden.name)) return;
      var tocado = !hidden.disabled;
      el.__montoInicial = datos.get(hidden.name);
      el.__montoEnviado = false;
      el.setAttribute('data-raw', el.__montoInicial);
      if (!tocado) poner(el, visible(el.__montoInicial));
      sincronizar(el);
    });
  }

  global.Montos = {
    leer: leer, leerPegado: leerPegado, visible: visible, deServidor: deServidor, aNumero: aNumero,
    poner: poner, enlazarTodo: enlazarTodo, guardado: guardado, comprobar: comprobar
  };
  if (typeof document !== 'undefined') instalar(document);
  if (typeof module !== 'undefined' && module.exports) module.exports = global.Montos;
})(typeof window !== 'undefined' ? window : globalThis);
