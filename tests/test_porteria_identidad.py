"""Portería: verificación de identidad en la puerta (foto, últimos 4 de la cédula, foto de evidencia),
restricciones de custodia y borrado automático de las fotos de evidencia."""

import base64
import hashlib
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import crypto, security
from app.fotos import ilustracion
from app.models import (
    AdultoAutorizado,
    CodigoRecogida,
    EvidenciaEntrega,
    Incidente,
    Recogida,
    RestriccionCustodia,
)
from app.tiempo import ahora
from tests.conftest import CSRF, SETTINGS, sesion_admin
from tests.test_porteria import _escuela, _generar_codigo, _portero

CEDULA = "0912345678"
FOTO_PUERTA = "data:image/jpeg;base64," + base64.b64encode(ilustracion(42, 200)).decode()


def _con_identidad(sf, adulto_id: int, cedula: str = CEDULA) -> None:
    with sf() as db:
        a = db.get(AdultoAutorizado, adulto_id)
        a.documento_cifrado = crypto.cifrar(cedula, SETTINGS.encryption_key)
        a.documento_hash = security.hash_secret(cedula, SETTINGS.token_hmac_key)
        a.foto_clave = "ilustracion:9"
        a.foto_sha256 = hashlib.sha256(ilustracion(9)).hexdigest()
        db.commit()


def _preparar(app, sf):
    admin = sesion_admin(TestClient(app), sf)
    alumno, adulto, url = _escuela(admin, sf)
    _con_identidad(sf, adulto["id"])
    return admin, alumno, adulto, url, _portero(app, sf)


def test_verificar_muestra_foto_y_pide_cedula_sin_gastar_el_codigo(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    r = portero.post("/api/porteria/recogidas/verificar-codigo", json={"alumno_id": alumno["id"], "codigo": codigo}, headers=CSRF)
    assert r.status_code == 200
    datos = r.json()
    assert datos["nombre"] == "Adulta Ficticia" and datos["pide_cedula"] is True
    foto = portero.get(datos["foto"])
    assert foto.status_code == 200 and foto.headers["content-type"] == "image/jpeg"
    assert CEDULA not in r.text  # nunca la cédula completa
    with session_factory() as db:
        assert db.scalar(select(CodigoRecogida)).usado_en is None


def test_sin_los_4_digitos_no_se_entrega(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    r = portero.post("/api/porteria/recogidas/validar-codigo", json={"alumno_id": alumno["id"], "codigo": codigo}, headers=CSRF)
    assert r.status_code == 422 and "4" in r.json()["detail"]


def test_cedula_equivocada_bloquea_y_gasta_intentos(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    r = portero.post("/api/porteria/recogidas/validar-codigo",
                     json={"alumno_id": alumno["id"], "codigo": codigo, "documento_ultimos4": "0000"}, headers=CSRF)
    assert r.status_code == 409 and "no coincide" in r.json()["detail"]
    with session_factory() as db:
        assert db.scalar(select(CodigoRecogida)).intentos == 1
        assert db.scalar(select(Recogida)) is None


def test_cedula_correcta_y_foto_registran_la_entrega_con_evidencia(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    r = portero.post("/api/porteria/recogidas/validar-codigo", json={
        "alumno_id": alumno["id"], "codigo": codigo, "documento_ultimos4": CEDULA[-4:], "foto": FOTO_PUERTA}, headers=CSRF)
    assert r.status_code == 201, r.text
    with session_factory() as db:
        ev = db.scalar(select(EvidenciaEntrega))
        assert ev and ev.recogida_id == r.json()["id"]
        dias = (ev.borrar_en.replace(tzinfo=None) - ahora().replace(tzinfo=None)).days
        assert 89 <= dias <= 90
    assert not app.state.almacen.leer(ev.foto_clave).startswith(b"\xff\xd8")  # cifrada


def test_foto_de_evidencia_invalida_se_rechaza(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    r = portero.post("/api/porteria/recogidas/validar-codigo", json={
        "alumno_id": alumno["id"], "codigo": codigo, "documento_ultimos4": CEDULA[-4:],
        "foto": "data:image/jpeg;base64," + base64.b64encode(b"esto no es una imagen").decode()}, headers=CSRF)
    assert r.status_code == 422
    with session_factory() as db:
        assert db.scalar(select(Recogida)) is None  # nada a medias


def test_restriccion_de_custodia_bloquea_en_la_puerta_y_avisa(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    with session_factory() as db:  # la restricción llega después de aprobada la persona
        db.add(RestriccionCustodia(alumno_id=alumno["id"], nombre="Adulta Ficticia", registrada_por=1,
                                   documento_hash=security.hash_secret(CEDULA, SETTINGS.token_hmac_key),
                                   respaldo="Medida de protección (ficticia)"))
        db.commit()
    r = portero.post("/api/porteria/recogidas/verificar-codigo", json={"alumno_id": alumno["id"], "codigo": codigo}, headers=CSRF)
    assert r.status_code == 409 and "custodia" in r.json()["detail"].lower()
    with session_factory() as db:
        intento = db.scalar(select(Recogida))
        assert intento.no_autorizado  # la familia recibe el aviso de intento no autorizado
        assert db.scalar(select(Incidente)).recogida_id == intento.id
    # La entrega manual (desde la lista) también se bloquea
    r = portero.post("/api/porteria/recogidas", json={"alumno_id": alumno["id"], "adulto_id": adulto["id"]}, headers=CSRF)
    assert r.status_code == 409


def test_padron_lleva_restricciones_y_ultimos_4(app, session_factory):
    _, alumno, adulto, _, portero = _preparar(app, session_factory)
    with session_factory() as db:
        db.add(RestriccionCustodia(alumno_id=alumno["id"], nombre="Persona Restringida", registrada_por=1,
                                   documento_cifrado=crypto.cifrar("0999990000", SETTINGS.encryption_key),
                                   respaldo="Ficticio"))
        db.commit()
    [fila] = portero.get("/api/porteria/padron").json()["alumnos"]
    assert fila["restricciones"] == [{"nombre": "Persona Restringida", "ultimos4": "0000"}]
    assert fila["adultos"][0]["ultimos4"] == CEDULA[-4:]


def test_entrega_manual_compara_los_4_digitos(app, session_factory):
    _, alumno, adulto, _, portero = _preparar(app, session_factory)
    r = portero.post("/api/porteria/recogidas", json={"alumno_id": alumno["id"], "adulto_id": adulto["id"],
                                                      "documento_ultimos4": "1111"}, headers=CSRF)
    assert r.status_code == 409
    r = portero.post("/api/porteria/recogidas", json={"alumno_id": alumno["id"], "adulto_id": adulto["id"],
                                                      "documento_ultimos4": CEDULA[-4:], "foto": FOTO_PUERTA}, headers=CSRF)
    assert r.status_code == 201


def test_fotos_de_evidencia_vencidas_se_borran_solas(app, session_factory):
    _, alumno, adulto, url, portero = _preparar(app, session_factory)
    codigo = _generar_codigo(app, url, alumno["id"], adulto["id"])
    portero.post("/api/porteria/recogidas/validar-codigo", json={
        "alumno_id": alumno["id"], "codigo": codigo, "documento_ultimos4": CEDULA[-4:], "foto": FOTO_PUERTA}, headers=CSRF)
    with session_factory() as db:
        ev = db.scalar(select(EvidenciaEntrega))
        clave = ev.foto_clave
        ev.borrar_en = ahora() - timedelta(minutes=1)
        db.commit()
    portero.get("/api/porteria/padron")
    with session_factory() as db:
        assert db.scalar(select(EvidenciaEntrega)) is None
    try:
        app.state.almacen.leer(clave)
        raise AssertionError("el archivo debía borrarse")
    except FileNotFoundError:
        pass


def test_foto_registrada_solo_para_portería_y_solo_de_personas_aprobadas(app, session_factory):
    _, alumno, adulto, _, portero = _preparar(app, session_factory)
    assert portero.get(f"/api/porteria/adultos/{adulto['id']}/foto").status_code == 200
    with session_factory() as db:
        db.get(AdultoAutorizado, adulto["id"]).estado = "pendiente"
        db.commit()
    assert portero.get(f"/api/porteria/adultos/{adulto['id']}/foto").status_code == 404
    docente = _portero(app, session_factory, rol="docente")
    assert docente.get(f"/api/porteria/adultos/{adulto['id']}/foto").status_code == 403
