// Página de la familia: consulta cada pocos segundos si portería registró una salida y muestra el aviso
// como un mensaje de WhatsApp (simulado), con vibración y un aviso visible arriba.
(function () {
  const seccion = document.getElementById('avisos');
  if (!seccion) return;
  const lista = document.getElementById('burbujas');
  const vacio = document.getElementById('sin-avisos');
  const vistos = new Set([...lista.querySelectorAll('[data-id]')].map((li) => li.dataset.id));

  function burbuja(s) {
    const li = document.createElement('li');
    li.className = 'burbuja nueva' + (s.alerta ? ' alerta' : '');
    li.dataset.id = String(s.id);
    const p = document.createElement('p'); p.textContent = s.texto;
    const t = document.createElement('time'); t.textContent = s.hora;
    li.append(p, accionReporte(s), t);
    return li;
  }

  // "Yo no autoricé esto": dos toques (el primero pide confirmar), sin cuadros de diálogo
  function accionReporte(s) {
    if (s.alerta) return document.createTextNode('');
    if (s.reportada) {
      const span = document.createElement('span'); span.className = 'reportada'; span.textContent = 'Alerta enviada a la escuela';
      return span;
    }
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'no-autorice'; b.dataset.id = String(s.id); b.textContent = 'Yo no autoricé esto';
    return b;
  }
  lista.addEventListener('click', async (ev) => {
    const b = ev.target.closest('.no-autorice');
    if (!b) return;
    if (!b.dataset.confirmar) {
      b.dataset.confirmar = '1';
      b.textContent = '¿Seguro? Toque de nuevo para alertar a la escuela';
      return;
    }
    b.disabled = true;
    try {
      const url = seccion.dataset.url.replace(/\/salidas$/, `/salidas/${b.dataset.id}/reporte`);
      const r = await fetch(url, { method: 'POST' });
      const datos = await r.json();
      if (!r.ok) throw new Error(datos.detail);
      const span = document.createElement('span'); span.className = 'reportada'; span.textContent = 'Alerta enviada a la escuela';
      b.replaceWith(span);
      avisoArriba(datos.mensaje, true);
    } catch (e) {
      b.disabled = false;
      b.textContent = 'No se pudo enviar. Llame a la escuela.';
    }
  });

  function avisoArriba(texto, alerta) {
    const d = document.createElement('div');
    d.className = 'aviso-flotante' + (alerta ? ' alerta' : '');
    d.setAttribute('role', 'status');
    d.textContent = texto;
    document.body.append(d);
    setTimeout(() => d.remove(), 7000);
  }

  async function revisar() {
    if (document.hidden) return;
    try {
      const r = await fetch(seccion.dataset.url, { headers: { Accept: 'application/json' }, cache: 'no-store' });
      if (!r.ok) return;
      const { salidas } = await r.json();
      for (const s of salidas.slice().reverse()) {
        if (vistos.has(String(s.id))) continue;
        vistos.add(String(s.id));
        lista.prepend(burbuja(s));
        vacio.hidden = true;
        avisoArriba(s.texto, s.alerta);
        if (navigator.vibrate && navigator.userActivation?.hasBeenActive) navigator.vibrate([80, 60, 80]);
      }
    } catch (e) { /* sin conexión: se intenta en la siguiente vuelta */ }
  }
  setInterval(revisar, 5000);
  document.addEventListener('visibilitychange', revisar);
})();
