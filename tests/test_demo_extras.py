"""Funciones pensadas para la demo pública: entrar con un toque, aviso en vivo a la familia,
código de recogida con QR y familia de demo con una autorización pendiente."""
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.seed import poblar
from tests.conftest import PASSWORD, SETTINGS, csrf_de


def _app(session_factory, tmp_path, demo: bool):
    from app.main import create_app

    return create_app(session_factory=session_factory, settings=SETTINGS.model_copy(
        update={"demo_mode": demo, "archivos_dir": str(tmp_path)}))


@pytest.fixture
def escuela(session_factory, tmp_path):
    with session_factory() as db:
        return poblar(db, settings=SETTINGS.model_copy(update={"archivos_dir": str(tmp_path)}), password=PASSWORD)


# ---------- Entrar con un toque ----------

@pytest.mark.parametrize(("usuario", "destino"), [("rector", "/portal"), ("porteria", "/porteria/")])
def test_entrar_con_un_toque_en_la_demo(escuela, session_factory, tmp_path, usuario, destino):
    c = TestClient(_app(session_factory, tmp_path, True))
    r = c.post("/demo/entrar", data={"usuario": usuario, "csrf": csrf_de(c, "/ingresar")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == destino
    assert c.get(destino).status_code == 200


def test_entrar_con_un_toque_no_existe_fuera_de_la_demo(escuela, session_factory, tmp_path):
    c = TestClient(_app(session_factory, tmp_path, False))
    r = c.post("/demo/entrar", data={"usuario": "admin", "csrf": csrf_de(c, "/ingresar")}, follow_redirects=False)
    assert r.status_code == 404
    assert "Entra con un toque" not in c.get("/ingresar").text


def test_entrar_con_un_toque_solo_acepta_usuarios_de_prueba(escuela, session_factory, tmp_path):
    c = TestClient(_app(session_factory, tmp_path, True))
    r = c.post("/demo/entrar", data={"usuario": "cualquiera", "csrf": csrf_de(c, "/ingresar")}, follow_redirects=False)
    assert r.status_code == 404


def test_entrar_con_un_toque_exige_csrf(escuela, session_factory, tmp_path):
    c = TestClient(_app(session_factory, tmp_path, True))
    c.get("/ingresar")
    r = c.post("/demo/entrar", data={"usuario": "admin"}, follow_redirects=False)
    assert r.status_code in (400, 403)


def test_la_pantalla_de_ingreso_de_la_demo_muestra_los_roles(escuela, session_factory, tmp_path):
    html = TestClient(_app(session_factory, tmp_path, True)).get("/ingresar").text
    assert "Entra con un toque" in html and 'action="/demo/entrar"' in html


# ---------- Familia de demo, aviso en vivo y código con QR ----------

def _familia_demo(session_factory, tmp_path) -> tuple[TestClient, str]:
    c = TestClient(_app(session_factory, tmp_path, True))
    r = c.post("/demo/familia", data={"csrf": csrf_de(c, "/ingresar")}, follow_redirects=False)
    assert r.status_code == 303
    return c, r.headers["location"]


def test_la_familia_de_demo_tiene_una_autorizacion_por_firmar(escuela, session_factory, tmp_path):
    for _ in range(5):
        c, url = _familia_demo(session_factory, tmp_path)
        assert "Revisar y responder" in c.get(url).text


def test_si_ya_no_queda_nada_por_firmar_la_demo_abre_otra_autorizacion(escuela, session_factory, tmp_path):
    """Las autorizaciones del seed vencen a los 7 días y los visitantes las van firmando."""
    from sqlalchemy import func, select, update

    from app.models import Campana
    from app.tiempo import ahora

    with session_factory() as db:
        db.execute(update(Campana).values(fecha_limite=ahora() - timedelta(days=1)))
        db.commit()
        antes = db.scalar(select(func.count()).select_from(Campana))
    c, url = _familia_demo(session_factory, tmp_path)
    assert "Revisar y responder" in c.get(url).text
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(Campana)) == antes + 1


def test_avisos_de_salida_en_json(escuela, session_factory, tmp_path):
    c, url = _familia_demo(session_factory, tmp_path)
    r = c.get(f"{url}/salidas")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert isinstance(r.json()["salidas"], list)
    assert c.get("/f/enlace-que-no-existe/salidas").status_code == 404


def test_codigo_de_recogida_trae_qr(escuela, session_factory, tmp_path):
    # La familia de demo es al azar y algunas aún no tienen a nadie aprobado: se busca una que sí
    for _ in range(25):
        c, url = _familia_demo(session_factory, tmp_path)
        form = re.search(r'<form method="post" action="(/f/[^"]+/codigos)".*?</form>', c.get(url).text, re.S)
        if form:
            break
    assert form, "alguna familia de demo debería poder generar un código"
    campos = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form.group(0)))
    r = c.post(form.group(1), data=campos)
    assert r.status_code == 200
    assert "<svg" in r.text
    codigo = re.search(r"\b(\d{6})\b", r.text)
    assert codigo
