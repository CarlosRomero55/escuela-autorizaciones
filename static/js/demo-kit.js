// Kit de demo (compartido entre las demos de Carlos Romero).
// Agrega: barra de demo con llamado a la acción, recorrido guiado, restablecer datos,
// simulación "en vivo" y enlaces directos a escenarios (?escenario=...).
// Sin dependencias, sin innerHTML y compatible con una CSP estricta (solo estilos por CSSOM).

const $ = (sel) => document.querySelector(sel);
const esperar = (ms) => new Promise((r) => setTimeout(r, ms));
const reducirMovimiento = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

function el(tag, props = {}, ...hijos) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : String(v));
  }
  for (const h of hijos.flat()) if (h != null && h !== false) n.append(h instanceof Node ? h : document.createTextNode(String(h)));
  return n;
}

function leer(k) { try { return localStorage.getItem(k); } catch { return null; } }
function escribir(k, v) { try { localStorage.setItem(k, v); } catch { /* sin almacenamiento */ } }

/** Espera a que exista un elemento (las vistas se dibujan después de cambiar el hash). */
export async function esperarElemento(selector, ms = 3000) {
  const fin = Date.now() + ms;
  while (Date.now() < fin) {
    const n = $(selector);
    if (n && n.getClientRects().length) return n;
    await esperar(60);
  }
  return null;
}

// ---------------------------------------------------------------- Recorrido

let recorridoActivo = null;

function cerrarRecorrido() {
  if (!recorridoActivo) return;
  recorridoActivo.limpiar();
  recorridoActivo = null;
}

async function recorrer(pasos, { alTerminar } = {}) {
  cerrarRecorrido();
  const foco = el('div', { class: 'kit-foco', 'aria-hidden': 'true' });
  const titulo = el('h2', { id: 'kit-paso-titulo', class: 'kit-paso__titulo', tabindex: '-1' });
  const texto = el('p', { class: 'kit-paso__texto' });
  const contador = el('span', { class: 'kit-paso__contador' });
  const atras = el('button', { type: 'button', class: 'kit-btn kit-btn--sec', text: 'Atrás' });
  const sig = el('button', { type: 'button', class: 'kit-btn', text: 'Siguiente' });
  const saltar = el('button', { type: 'button', class: 'kit-paso__cerrar', 'aria-label': 'Cerrar recorrido', text: '×' });
  const tarjeta = el('div', { class: 'kit-paso', role: 'dialog', 'aria-labelledby': 'kit-paso-titulo', 'aria-live': 'polite' },
    saltar, contador, titulo, texto, el('div', { class: 'kit-paso__acciones' }, atras, sig));
  document.body.append(foco, tarjeta);

  let i = 0;
  let objetivo = null;
  let cancelado = false;

  const ubicar = () => {
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    if (!objetivo || !objetivo.isConnected) {
      foco.classList.add('kit-foco--sin-objetivo');
      tarjeta.style.left = `${Math.max(12, (vw - tarjeta.offsetWidth) / 2)}px`;
      tarjeta.style.top = `${Math.max(12, (vh - tarjeta.offsetHeight) / 2)}px`;
      return;
    }
    foco.classList.remove('kit-foco--sin-objetivo');
    const r = objetivo.getBoundingClientRect();
    const m = 6;
    Object.assign(foco.style, { left: `${r.left - m}px`, top: `${r.top - m}px`, width: `${r.width + m * 2}px`, height: `${r.height + m * 2}px` });
    const tw = tarjeta.offsetWidth;
    const th = tarjeta.offsetHeight;
    // Elementos muy altos (una agenda, una tabla larga): la tarjeta va abajo, sin tapar el inicio.
    if (r.height > vh * 0.55) {
      tarjeta.style.left = `${Math.max(12, vw - tw - 16)}px`;
      tarjeta.style.top = `${vh - th - 16}px`;
      return;
    }
    let top = r.bottom + 14;
    if (top + th > vh - 12) top = r.top - th - 14;
    if (top < 12) top = Math.min(vh - th - 12, Math.max(12, r.top + 12));
    const left = Math.min(vw - tw - 12, Math.max(12, r.left));
    tarjeta.style.left = `${left}px`;
    tarjeta.style.top = `${top}px`;
  };

  const mostrar = async (n) => {
    i = n;
    const p = pasos[i];
    tarjeta.classList.add('kit-paso--cargando');
    if (p.preparar) await p.preparar();
    if (cancelado) return;
    objetivo = p.selector ? await esperarElemento(p.selector) : null;
    if (cancelado) return;
    objetivo?.scrollIntoView({ block: 'center', behavior: reducirMovimiento() ? 'auto' : 'smooth' });
    titulo.textContent = p.titulo;
    texto.textContent = p.texto;
    contador.textContent = `Paso ${i + 1} de ${pasos.length}`;
    atras.disabled = i === 0;
    sig.textContent = i === pasos.length - 1 ? (p.boton || 'Terminar') : 'Siguiente';
    tarjeta.classList.remove('kit-paso--cargando');
    await esperar(reducirMovimiento() ? 0 : 250);
    ubicar();
    titulo.focus({ preventScroll: true });
  };

  const terminar = (completo) => {
    cancelado = true;
    cerrarRecorrido();
    alTerminar?.(completo);
  };

  const teclas = (e) => {
    if (e.key === 'Escape') terminar(false);
    if (e.key === 'ArrowRight') sig.click();
    if (e.key === 'ArrowLeft' && !atras.disabled) atras.click();
  };
  const reubicar = () => ubicar();
  window.addEventListener('resize', reubicar);
  window.addEventListener('scroll', reubicar, true);
  document.addEventListener('keydown', teclas);
  atras.addEventListener('click', () => mostrar(i - 1));
  sig.addEventListener('click', () => (i === pasos.length - 1 ? terminar(true) : mostrar(i + 1)));
  saltar.addEventListener('click', () => terminar(false));

  recorridoActivo = {
    limpiar() {
      cancelado = true;
      window.removeEventListener('resize', reubicar);
      window.removeEventListener('scroll', reubicar, true);
      document.removeEventListener('keydown', teclas);
      foco.remove();
      tarjeta.remove();
    },
  };
  await mostrar(0);
}

// ---------------------------------------------------------------- Aviso flotante (simulación)

function avisoVivo(mensaje, { tipo = 'ok', accion } = {}) {
  let zona = $('.kit-avisos');
  if (!zona) {
    zona = el('div', { class: 'kit-avisos', role: 'status', 'aria-live': 'polite' });
    document.body.append(zona);
  }
  const btn = accion ? el('button', { type: 'button', class: 'kit-aviso__accion', text: accion.texto, onclick: () => { accion.ir(); n.remove(); } }) : null;
  const n = el('div', { class: `kit-aviso kit-aviso--${tipo}` }, el('span', { class: 'kit-aviso__punto', 'aria-hidden': 'true' }), el('span', {}, mensaje), btn);
  zona.append(n);
  while (zona.children.length > 3) zona.firstChild.remove();
  setTimeout(() => n.remove(), 6500);
}

// ---------------------------------------------------------------- Kit

/**
 * @param {object} o
 * @param {string} o.id            prefijo para guardar preferencias (p. ej. 'pos')
 * @param {string} o.contacto      URL de contacto del portafolio
 * @param {string} o.venta         texto del llamado a la acción
 * @param {string} [o.titulo]      texto fuerte de la barra (por defecto: 'Demo con datos ficticios')
 * @param {string} [o.nota]        aclaración junto al título
 * @param {Array}  o.recorrido     pasos del recorrido general
 * @param {object} o.escenarios    { nombre: { preparar, pasos } } para ?escenario=nombre
 * @param {Function} o.restablecer borra y vuelve a cargar los datos de ejemplo
 * @param {object} [o.simulacion]  { cadaMs: [min, max], tick: () => {mensaje, tipo, accion} | null }
 */
export function iniciarKit(o) {
  const claveVisto = `kit:${o.id}:recorrido-visto`;
  const claveVivo = `kit:${o.id}:en-vivo`;
  let enVivo = leer(claveVivo) !== 'no';
  let temporizador = null;

  // Barra superior: reemplaza el aviso de "datos ficticios" que ya tenía la demo.
  const btnRecorrido = el('button', { type: 'button', class: 'kit-barra__btn', onclick: () => recorrer(o.recorrido, { alTerminar: () => escribir(claveVisto, '1') }) },
    el('span', { 'aria-hidden': 'true', text: '▶' }), el('span', { class: 'kit-txt', text: 'Recorrido' }));
  const btnVivo = el('button', { type: 'button', class: 'kit-barra__btn kit-vivo', 'aria-pressed': String(enVivo), title: 'Simula clientes reales usando el sistema' },
    el('span', { class: 'kit-vivo__punto', 'aria-hidden': 'true' }), el('span', { class: 'kit-txt', text: 'En vivo' }));
  const btnReset = el('button', { type: 'button', class: 'kit-barra__btn', title: 'Vuelve a los datos de ejemplo' },
    el('span', { 'aria-hidden': 'true', text: '↺' }), el('span', { class: 'kit-txt', text: 'Restablecer' }));
  const barra = el('div', { class: 'kit-barra', role: 'region', 'aria-label': 'Acerca de esta demo' },
    el('p', { class: 'kit-barra__nota' }, el('strong', { text: o.titulo || 'Demo con datos ficticios' }), el('span', { class: 'kit-txt', text: ` · ${o.nota || 'se guarda solo en tu navegador'}` })),
    el('div', { class: 'kit-barra__acciones' }, btnRecorrido, btnVivo, btnReset,
      el('a', { class: 'kit-barra__cta', href: o.contacto, target: '_blank', rel: 'noopener' }, o.venta)));
  // Va fuera del contenedor de la app (que se redibuja); el aviso original se oculta por CSS.
  document.body.prepend(barra);
  document.body.classList.add('con-kit');

  btnReset.addEventListener('click', () => {
    if (!o.restablecer) return;
    if (!window.confirm('¿Volver a los datos de ejemplo? Se borrará lo que hayas hecho en esta demo.')) return;
    cerrarRecorrido();
    o.restablecer();
    avisoVivo('Listo: la demo volvió a los datos de ejemplo.');
  });

  // Simulación: solo con la pestaña visible y si la persona no la pausó.
  const programar = () => {
    clearTimeout(temporizador);
    if (!enVivo || !o.simulacion || document.hidden) return;
    const [min, max] = o.simulacion.cadaMs;
    temporizador = setTimeout(() => {
      if (!recorridoActivo) {
        try {
          const r = o.simulacion.tick();
          if (r) avisoVivo(r.mensaje, r);
        } catch (e) { console.warn('Simulación:', e); }
      }
      programar();
    }, min + Math.random() * (max - min));
  };
  btnVivo.addEventListener('click', () => {
    enVivo = !enVivo;
    btnVivo.setAttribute('aria-pressed', String(enVivo));
    escribir(claveVivo, enVivo ? 'si' : 'no');
    avisoVivo(enVivo ? 'Simulación en vivo activada: verás llegar movimientos de otros usuarios.' : 'Simulación en vivo pausada.', { tipo: 'info' });
    programar();
  });
  if (!o.simulacion) btnVivo.hidden = true;
  if (!o.restablecer) btnReset.hidden = true;
  const hayRecorrido = Boolean(o.recorrido?.length);
  if (!hayRecorrido) btnRecorrido.hidden = true;
  document.addEventListener('visibilitychange', programar);
  programar();

  // Enlace directo: ?escenario=nombre abre la demo en el momento que importa.
  const nombre = new URLSearchParams(location.search).get('escenario');
  const esc = nombre && o.escenarios?.[nombre];
  if (esc) {
    history.replaceState(null, '', location.pathname + location.hash);
    (async () => {
      await esc.preparar?.();
      if (esc.pasos?.length) await recorrer(esc.pasos, { alTerminar: () => escribir(claveVisto, '1') });
    })();
  } else if (hayRecorrido && !leer(claveVisto)) {
    // Primera visita: el recorrido arranca solo (se puede cerrar y no vuelve a aparecer).
    setTimeout(() => recorrer(o.recorrido, { alTerminar: () => escribir(claveVisto, '1') }), 700);
  }

  return { avisar: avisoVivo, recorrer: (p) => recorrer(p) };
}
