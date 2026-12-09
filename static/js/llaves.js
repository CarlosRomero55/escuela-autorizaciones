// Llaves de acceso (WebAuthn): registrar el celular y firmar una solicitud con huella, cara o PIN.
// El servidor arma las opciones y verifica la respuesta; aquí solo se habla con el navegador.
(function () {
  'use strict';
  const caja = document.getElementById('firma');
  if (!caja) return;
  const estado = document.getElementById('estado-firma');
  const pasoRegistrar = document.getElementById('paso-registrar');
  const pasoFirmar = document.getElementById('paso-firmar');

  const b64u = {
    aBytes(s) {
      const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4));
      return Uint8Array.from(b, (c) => c.charCodeAt(0)).buffer;
    },
    deBytes(buf) {
      let s = '';
      for (const x of new Uint8Array(buf)) s += String.fromCharCode(x);
      return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    },
  };

  function opcionesCreacion(o) {
    if (PublicKeyCredential.parseCreationOptionsFromJSON) return PublicKeyCredential.parseCreationOptionsFromJSON(o);
    return { ...o, challenge: b64u.aBytes(o.challenge), user: { ...o.user, id: b64u.aBytes(o.user.id) },
      excludeCredentials: (o.excludeCredentials || []).map((c) => ({ ...c, id: b64u.aBytes(c.id) })) };
  }
  function opcionesPedido(o) {
    if (PublicKeyCredential.parseRequestOptionsFromJSON) return PublicKeyCredential.parseRequestOptionsFromJSON(o);
    return { ...o, challenge: b64u.aBytes(o.challenge),
      allowCredentials: (o.allowCredentials || []).map((c) => ({ ...c, id: b64u.aBytes(c.id) })) };
  }
  function aJSON(cred) {
    if (cred.toJSON) return cred.toJSON();
    const r = cred.response;
    const resp = { clientDataJSON: b64u.deBytes(r.clientDataJSON) };
    if (r.attestationObject) resp.attestationObject = b64u.deBytes(r.attestationObject);
    if (r.authenticatorData) resp.authenticatorData = b64u.deBytes(r.authenticatorData);
    if (r.signature) resp.signature = b64u.deBytes(r.signature);
    if (r.userHandle) resp.userHandle = b64u.deBytes(r.userHandle);
    return { id: cred.id, rawId: b64u.deBytes(cred.rawId), type: cred.type, response: resp,
      clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {} };
  }

  async function post(url, cuerpo) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: cuerpo ? JSON.stringify(cuerpo) : '{}', credentials: 'same-origin' });
    const datos = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(datos.detail || 'No se pudo completar.');
    return datos;
  }
  function decir(texto, tipo) {
    estado.textContent = texto;
    estado.className = 'estado-firma' + (tipo ? ' ' + tipo : '');
  }
  function errorAmable(e) {
    if (e && e.name === 'NotAllowedError') return 'Se canceló o se agotó el tiempo. Puede intentarlo de nuevo.';
    if (e && e.name === 'InvalidStateError') return 'Este celular ya tiene una llave registrada.';
    return (e && e.message) || 'No se pudo completar.';
  }

  if (!window.PublicKeyCredential) {
    decir('Este navegador no admite llaves de acceso. Use el navegador de su celular actualizado.', 'error');
    for (const b of caja.querySelectorAll('#btn-registrar, #btn-firmar')) b.disabled = true;
    return;
  }

  document.getElementById('btn-registrar')?.addEventListener('click', async (ev) => {
    const boton = ev.currentTarget;  // después de un await, ev.currentTarget ya es null
    boton.disabled = true;
    decir('Siga las indicaciones de su celular…');
    try {
      const o = await post(caja.dataset.llaveOpciones);
      const cred = await navigator.credentials.create({ publicKey: opcionesCreacion(o) });
      await post(caja.dataset.llave, aJSON(cred));
      decir('Listo: este celular ya tiene su llave.', 'ok');
      pasoRegistrar.hidden = true;
      pasoFirmar.hidden = false;
      document.getElementById('btn-firmar').focus();
    } catch (e) {
      decir(errorAmable(e), 'error');
    } finally {
      boton.disabled = false;
    }
  });

  document.getElementById('btn-firmar')?.addEventListener('click', async (ev) => {
    const boton = ev.currentTarget;
    boton.disabled = true;
    decir('Ponga su huella o mire a la cámara…');
    try {
      const o = await post(caja.dataset.opciones);
      const cred = await navigator.credentials.get({ publicKey: opcionesPedido(o) });
      const r = await post(caja.dataset.firmar, aJSON(cred));
      decir('Firmada. La escuela ya puede revisarla.', 'ok');
      caja.classList.add('firmada');
      setTimeout(() => { location.href = r.volver; }, 1400);
    } catch (e) {
      decir(errorAmable(e), 'error');
      boton.disabled = false;
    }
  });
})();
