"""Entrega segura del estudiante: solicitud con foto, firma con llave de acceso atada a los datos,
aprobación de la escuela, restricciones de custodia, fotos cifradas, reporte de la familia y
bitácora encadenada."""

import io

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text

from app import llaves, security
from app.audit import verificar_cadena
from app.fotos import ilustracion
from app.models import (
    AdultoAutorizado,
    BitacoraAuditoria,
    LlaveAcceso,
    Recogida,
    ReporteFamilia,
    RestriccionCustodia,
)
from tests.autenticador import Autenticador
from tests.conftest import CSRF, SETTINGS, crear_alumno, crear_salon, sesion_admin

FOTO = {"foto": ("foto.jpg", ilustracion(3), "image/jpeg")}


def _familia(admin, sf, nombre="Familia Prueba"):
    salon = crear_salon(sf, "5.º B" if nombre.endswith("B") else "5.º A")
    alumno = crear_alumno(sf, salon, "Alumno", nombre)
    familia = admin.post("/api/familias", json={"nombre_familia": nombre}, headers=CSRF).json()
    admin.post(f"/api/familias/{familia['id']}/alumnos", json={"alumno_id": alumno}, headers=CSRF)
    url = admin.post(f"/api/familias/{familia['id']}/enlace", headers=CSRF).json()["url"]
    return alumno, url


def _solicitar(c: TestClient, url: str, alumno: int, nombre="Tío Ficticio", documento="0911111111") -> int:
    r = c.post(f"{url}/adultos", data={"alumno_id": str(alumno), "tipo": "permanente", "nombre": nombre,
                                       "parentesco": "tío", "documento": documento}, files=FOTO, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].split("/autorizaciones/")[1].split("/")[0])


def _registrar_llave(c: TestClient, url: str, aut: Autenticador):
    opciones = c.post(f"{url}/llave/opciones").json()
    assert opciones["authenticatorSelection"]["userVerification"] == "required"
    r = c.post(f"{url}/llave", json=aut.crear(opciones))
    assert r.status_code == 200, r.text


def _firmar(c: TestClient, url: str, adulto_id: int, aut: Autenticador):
    opciones = c.post(f"{url}/autorizaciones/{adulto_id}/firmar/opciones").json()
    return c.post(f"{url}/autorizaciones/{adulto_id}/firmar", json=aut.firmar(opciones))


def test_solicitud_firmada_con_llave_pasa_a_revision_de_la_escuela(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c, aut = TestClient(app), Autenticador()
    adulto_id = _solicitar(c, url, alumno)
    # Sin firma, la escuela no puede aprobar
    r = admin.patch(f"/api/adultos/{adulto_id}/estado", json={"estado": "validado"}, headers=CSRF)
    assert r.status_code == 400 and "firma" in r.json()["detail"]

    _registrar_llave(c, url, aut)
    assert _firmar(c, url, adulto_id, aut).status_code == 200
    with session_factory() as db:
        a = db.get(AdultoAutorizado, adulto_id)
        assert a.estado == "pendiente" and a.firmada_con and not a.firma_simulada
        assert a.solicitud_hash == llaves.huella_solicitud(a)
        assert db.get(LlaveAcceso, a.firmada_con).contador == 1
    assert admin.patch(f"/api/adultos/{adulto_id}/estado", json={"estado": "validado"}, headers=CSRF).status_code == 200


def test_la_firma_exige_huella_o_cara_no_basta_tener_el_celular(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c = TestClient(app)
    _solicitar(c, url, alumno)
    _registrar_llave(c, url, Autenticador())
    sin_verificar = Autenticador(verifica_usuario=False)
    sin_verificar.llave, sin_verificar.cred_id = Autenticador().llave, b"x" * 32
    r = c.post(f"{url}/llave", json=sin_verificar.crear(c.post(f"{url}/llave/opciones").json()))
    assert r.status_code == 400


def test_si_la_solicitud_cambia_antes_de_firmar_la_firma_no_vale(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c, aut = TestClient(app), Autenticador()
    adulto_id = _solicitar(c, url, alumno)
    _registrar_llave(c, url, aut)
    opciones = c.post(f"{url}/autorizaciones/{adulto_id}/firmar/opciones").json()
    with session_factory() as db:  # alguien cambia el nombre mientras el papá firma
        db.get(AdultoAutorizado, adulto_id).nombre = "Otra Persona"
        db.commit()
    r = c.post(f"{url}/autorizaciones/{adulto_id}/firmar", json=aut.firmar(opciones))
    assert r.status_code == 400
    with session_factory() as db:
        assert db.get(AdultoAutorizado, adulto_id).estado == "por_firmar"


def test_si_la_solicitud_cambia_despues_de_firmar_la_escuela_no_puede_aprobarla(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c, aut = TestClient(app), Autenticador()
    adulto_id = _solicitar(c, url, alumno)
    _registrar_llave(c, url, aut)
    assert _firmar(c, url, adulto_id, aut).status_code == 200
    with session_factory() as db:
        db.get(AdultoAutorizado, adulto_id).vigente_hasta = None
        db.get(AdultoAutorizado, adulto_id).nombre = "Persona Cambiada"
        db.commit()
    r = admin.patch(f"/api/adultos/{adulto_id}/estado", json={"estado": "validado"}, headers=CSRF)
    assert r.status_code == 400 and "cambió" in r.json()["detail"]


def test_la_llave_de_otra_familia_no_sirve(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno_a, url_a = _familia(admin, session_factory, "Familia A")
    _, url_b = _familia(admin, session_factory, "Familia B")
    c, aut_a, aut_b = TestClient(app), Autenticador(), Autenticador()
    _registrar_llave(c, url_a, aut_a)
    _registrar_llave(c, url_b, aut_b)
    adulto_id = _solicitar(c, url_a, alumno_a)
    opciones = c.post(f"{url_a}/autorizaciones/{adulto_id}/firmar/opciones").json()
    assert c.post(f"{url_a}/autorizaciones/{adulto_id}/firmar", json=aut_b.firmar(opciones)).status_code == 400


def test_cada_desafio_sirve_una_sola_vez(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c, aut = TestClient(app), Autenticador()
    _registrar_llave(c, url, aut)
    adulto_id = _solicitar(c, url, alumno)
    opciones = c.post(f"{url}/autorizaciones/{adulto_id}/firmar/opciones").json()
    firma = aut.firmar(opciones)
    assert c.post(f"{url}/autorizaciones/{adulto_id}/firmar", json=firma).status_code == 200
    with session_factory() as db:
        db.get(AdultoAutorizado, adulto_id).estado = "por_firmar"
        db.commit()
    assert c.post(f"{url}/autorizaciones/{adulto_id}/firmar", json=firma).status_code == 400


def test_firma_simulada_solo_existe_en_la_demo(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c = TestClient(app)
    adulto_id = _solicitar(c, url, alumno)
    r = c.post(f"{url}/autorizaciones/{adulto_id}/firmar/simulada", follow_redirects=False)
    assert r.status_code == 404
    app.state.settings = app.state.settings.model_copy(update={"demo_mode": True})
    assert c.post(f"{url}/autorizaciones/{adulto_id}/firmar/simulada", follow_redirects=False).status_code == 303
    with session_factory() as db:
        a = db.get(AdultoAutorizado, adulto_id)
        assert a.estado == "pendiente" and a.firma_simulada and a.firmada_con is None


def test_restriccion_de_custodia_impide_aprobar(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    with session_factory() as db:
        db.add(RestriccionCustodia(alumno_id=alumno, nombre="Persona Restringida", registrada_por=1,
                                   documento_hash=security.hash_secret("0922222222", SETTINGS.token_hmac_key),
                                   respaldo="Medida de protección (ficticia)"))
        db.commit()
    c, aut = TestClient(app), Autenticador()
    _registrar_llave(c, url, aut)
    adulto_id = _solicitar(c, url, alumno, nombre="Persona Restringida", documento="0922222222")
    assert _firmar(c, url, adulto_id, aut).status_code == 200
    r = admin.patch(f"/api/adultos/{adulto_id}/estado", json={"estado": "validado"}, headers=CSRF)
    assert r.status_code == 400 and "custodia" in r.json()["detail"]


def test_fotos_se_guardan_cifradas_sin_gps_y_solo_las_ve_su_familia(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno_a, url_a = _familia(admin, session_factory, "Familia A")
    _, url_b = _familia(admin, session_factory, "Familia B")
    # Foto con datos EXIF de ubicación, como las de un celular
    img = Image.open(io.BytesIO(ilustracion(5)))
    exif = Image.Exif()
    exif[0x8825] = {2: (2, 10, 0), 1: "S"}  # GPSInfo
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    assert b"Exif" in buf.getvalue()
    c = TestClient(app)
    r = c.post(f"{url_a}/adultos", data={"alumno_id": str(alumno_a), "tipo": "permanente", "nombre": "Tía Ficticia",
                                         "parentesco": "tía", "documento": "0933333333"},
               files={"foto": ("f.jpg", buf.getvalue(), "image/jpeg")}, follow_redirects=False)
    adulto_id = int(r.headers["location"].split("/autorizaciones/")[1].split("/")[0])
    foto = c.get(f"{url_a}/fotos/{adulto_id}")
    assert foto.status_code == 200 and foto.headers["content-type"] == "image/jpeg"
    assert b"Exif" not in foto.content
    assert c.get(f"{url_b}/fotos/{adulto_id}").status_code == 404
    with session_factory() as db:
        clave = db.get(AdultoAutorizado, adulto_id).foto_clave
    guardado = app.state.almacen.leer(clave)
    assert not guardado.startswith(b"\xff\xd8")  # en disco no es un JPEG legible


def test_la_familia_puede_reportar_una_salida_que_no_autorizo(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    alumno_a, url_a = _familia(admin, session_factory, "Familia A")
    _, url_b = _familia(admin, session_factory, "Familia B")
    with session_factory() as db:
        from app.tiempo import ahora
        r = Recogida(alumno_id=alumno_a, no_autorizado=True, registrada_por=1, ocurrida_en=ahora())
        db.add(r)
        db.commit()
        recogida_id = r.id
    c = TestClient(app)
    assert c.post(f"{url_b}/salidas/{recogida_id}/reporte").status_code == 404
    assert c.post(f"{url_a}/salidas/{recogida_id}/reporte").status_code == 200
    assert c.post(f"{url_a}/salidas/{recogida_id}/reporte").status_code == 200  # repetir no duplica
    with session_factory() as db:
        assert len(db.scalars(select(ReporteFamilia)).all()) == 1
        assert db.scalar(select(BitacoraAuditoria).where(BitacoraAuditoria.accion == "reporte_no_autorizado"))


def test_bitacora_encadenada_detecta_un_registro_alterado(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    _familia(admin, session_factory)
    with session_factory() as db:
        resultado = verificar_cadena(db)
        assert resultado.integra and resultado.revisados >= 3
        victima = db.scalars(select(BitacoraAuditoria).order_by(BitacoraAuditoria.id)).all()[1]
        # En PostgreSQL un trigger lo impide; aquí (SQLite) se simula a alguien que lo logra
        db.execute(text("UPDATE bitacora_auditoria SET accion = 'otra_cosa' WHERE id = :i"), {"i": victima.id})
        db.commit()
    with session_factory() as db:
        resultado = verificar_cadena(db)
        assert not resultado.integra and resultado.primer_error_id == victima.id


def test_bitacora_encadenada_detecta_un_registro_borrado(app, session_factory):
    admin = sesion_admin(TestClient(app), session_factory)
    _familia(admin, session_factory)
    with session_factory() as db:
        ids = db.scalars(select(BitacoraAuditoria.id).order_by(BitacoraAuditoria.id)).all()
        db.execute(text("DELETE FROM bitacora_auditoria WHERE id = :i"), {"i": ids[1]})
        db.commit()
    with session_factory() as db:
        resultado = verificar_cadena(db)
        assert not resultado.integra and resultado.primer_error_id == ids[2]


def test_retiro_de_un_dia_firmado_se_aprueba_y_vale_solo_ese_dia(app, session_factory):
    """Regresión: las fechas del retiro de un día se guardan en UTC; si no, la huella no coincide al releerlas."""
    from app.tiempo import TZ_ESCUELA, ahora, aware
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    c, aut = TestClient(app), Autenticador()
    _registrar_llave(c, url, aut)
    hoy = ahora().astimezone(TZ_ESCUELA).date()
    r = c.post(f"{url}/adultos", data={"alumno_id": str(alumno), "tipo": "un_dia", "fecha": hoy.isoformat(),
                                       "nombre": "Tío Ficticio", "parentesco": "tío", "documento": "0944444444"},
               files=FOTO, follow_redirects=False)
    adulto_id = int(r.headers["location"].split("/autorizaciones/")[1].split("/")[0])
    assert _firmar(c, url, adulto_id, aut).status_code == 200
    assert admin.patch(f"/api/adultos/{adulto_id}/estado", json={"estado": "validado"}, headers=CSRF).status_code == 200
    with session_factory() as db:
        a = db.get(AdultoAutorizado, adulto_id)
        assert a.temporal and aware(a.vigente_desde).astimezone(TZ_ESCUELA).date() == hoy
        assert aware(a.vigente_hasta).astimezone(TZ_ESCUELA).date() == hoy


def test_no_se_puede_pedir_un_retiro_para_un_dia_pasado(app, session_factory):
    from datetime import timedelta

    from app.tiempo import TZ_ESCUELA, ahora
    admin = sesion_admin(TestClient(app), session_factory)
    alumno, url = _familia(admin, session_factory)
    ayer = (ahora().astimezone(TZ_ESCUELA).date() - timedelta(days=1)).isoformat()
    r = TestClient(app).post(f"{url}/adultos", data={"alumno_id": str(alumno), "tipo": "un_dia", "fecha": ayer,
                                                     "nombre": "Tío Ficticio", "parentesco": "tío",
                                                     "documento": "0944444444"}, files=FOTO, follow_redirects=False)
    assert r.status_code == 400
