// Formulario "Autorizar a alguien": muestra el día solo para retiros de un día y una vista previa de la foto.
(function () {
  'use strict';
  const form = document.getElementById('form-autorizar');
  if (!form) return;
  const campoFecha = document.getElementById('campo-fecha');
  const fecha = campoFecha.querySelector('input');
  function alCambiarTipo() {
    const unDia = form.querySelector('input[name="tipo"]:checked')?.value === 'un_dia';
    campoFecha.hidden = !unDia;
    fecha.required = unDia;
  }
  for (const r of form.querySelectorAll('input[name="tipo"]')) r.addEventListener('change', alCambiarTipo);
  alCambiarTipo();

  const archivo = form.querySelector('input[name="foto"]');
  const vista = document.getElementById('foto-vista');
  const texto = document.getElementById('foto-texto');
  archivo.addEventListener('change', () => {
    const f = archivo.files[0];
    if (!f) return;
    // FileReader (data:) y no URL.createObjectURL (blob:), que la política de contenido no permite
    const lector = new FileReader();
    lector.onload = () => { vista.src = lector.result; vista.hidden = false; texto.textContent = 'Cambiar foto'; };
    lector.readAsDataURL(f);
  });
})();
