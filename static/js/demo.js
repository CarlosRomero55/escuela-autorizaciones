// Solo en modo demo: barra con llamado a la acción y un recorrido corto en la pantalla de acceso.
import { iniciarKit } from './demo-kit.js';

const enAcceso = Boolean(document.querySelector('form[action="/ingresar"]'));
const enFamilia = document.body.classList.contains('familia');
const final = {
  selector: '.kit-barra__cta',
  titulo: '¿Tu institución necesita algo así?',
  texto: 'Portales por rol, autorizaciones digitales y control de salida de alumnos. Escríbeme y vemos qué necesita tu escuela.',
  boton: 'Seguir explorando',
};

iniciarKit({
  id: enFamilia ? 'escuela-familia' : 'escuela',
  contacto: 'https://carlosromeroportafolio.vercel.app/es/contacto?desde=demo-escuela',
  venta: '¿Quieres uno así? Hablemos',
  nota: 'la escuela y las personas son inventadas',
  recorrido: enAcceso
    ? [
        { titulo: 'Sistema escolar de demostración', texto: 'Una escuela ficticia con portales para administración, docentes, portería, familias y más. Todos los datos son inventados.' },
        { selector: '.demo-roles', titulo: 'Entra con un toque', texto: 'Elige un rol: administración, rector, docente, portería… Cada uno ve un portal distinto y solo los datos que le corresponden.' },
        { selector: '.demo-rol--familia', titulo: 'La vista de una familia', texto: 'Las familias entran con un enlace personal: firman autorizaciones, deciden quién retira a su hijo y reciben el aviso cuando sale.' },
        { selector: '.demo-roles form:nth-child(4) .demo-rol', titulo: 'Portería con la cámara', texto: 'El guardia escanea el QR que muestra quien viene a retirar al alumno: en verde puede salir, en rojo no. Funciona incluso sin internet.' },
        final,
      ]
    : enFamilia
      ? [
          { titulo: 'La vista de una familia', texto: 'Así ve su página una familia: entra con un enlace personal, sin usuario ni contraseña.' },
          { selector: '.tarjeta h3', titulo: 'Autorizaciones por alumno', texto: 'Cada salida, vacuna o evento llega aquí. La familia lee el texto completo y responde; queda una constancia con fecha y huella del texto.' },
          { selector: '.tarjeta .lista + h3, .tarjeta h3:nth-of-type(2)', titulo: 'Quién puede retirar al alumno', texto: 'La familia registra a las personas autorizadas y la escuela las valida antes de que puedan retirar al alumno.' },
          final,
        ]
      : [],
});
