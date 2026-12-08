// Solo en modo demo: barra con llamado a la acción y un recorrido corto en la pantalla de acceso.
import { iniciarKit } from './demo-kit.js';

const enAcceso = Boolean(document.querySelector('form[action="/ingresar"]'));
const final = {
  selector: '.kit-barra__cta',
  titulo: '¿Tu institución necesita algo así?',
  texto: 'Portales por rol, autorizaciones digitales y control de salida de alumnos. Escríbeme y vemos qué necesita tu escuela.',
  boton: 'Seguir explorando',
};

iniciarKit({
  id: 'escuela',
  contacto: 'https://carlosromeroportafolio.vercel.app/es/contacto?desde=demo-escuela',
  venta: '¿Quieres uno así? Hablemos',
  nota: 'la escuela y las personas son inventadas',
  recorrido: enAcceso
    ? [
        { titulo: 'Sistema escolar de demostración', texto: 'Una escuela ficticia con portales para administración, docentes, portería, familias y más. Todos los datos son inventados.' },
        { selector: '.acceso-caja .card.mt-3 ul', titulo: 'Entra con cualquier rol', texto: 'Cada usuario ve un portal distinto y solo los datos que le corresponden. La contraseña de prueba está arriba; el código de dos pasos aparece en pantalla.' },
        { selector: 'form[action="/demo/familia"] button', titulo: 'La vista de una familia', texto: 'Las familias entran con un enlace personal: firman autorizaciones y generan el código de un solo uso para recoger a su hijo.' },
        final,
      ]
    : [],
});
