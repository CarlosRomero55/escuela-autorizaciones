"""Entrega segura del estudiante, lado de la familia (enlace personal /f/<token>).

Flujo para autorizar a alguien a retirar al alumno:
1. La familia llena la solicitud (permanente o de un día) con la cédula y una foto de la persona.
   Queda "por firmar"; la escuela todavía no la ve.
2. El representante la firma con la llave de acceso de su celular (huella, cara o PIN).
   La firma queda atada a esos datos exactos (ver app/llaves.py). Pasa a "pendiente".
3. La escuela compara la foto, revisa restricciones de custodia y aprueba o rechaza.
"""

import json
from datetime import datetime, time, timedelta

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import crypto, fotos, llaves, security
from app.archivos import ArchivoRechazado
from app.audit import registrar
from app.db import get_db
from app.models import AdultoAutorizado, Alumno, Familia, FamiliaAlumno, Recogida, ReporteFamilia
from app.routers.familias import (
    ENLACE_NO_VALIDO,
    MAX_ADULTOS_POR_ALUMNO,
    _alumno_de_familia,
    _error,
    _familia_del_enlace,
    _ip,
)
from app.tiempo import TZ_ESCUELA, a_utc, ahora, aware
from app.web import templates

router = APIRouter(prefix="/f", tags=["entrega (familia)"], include_in_schema=False)

# Días hacia adelante para pedir un retiro de un solo día
DIAS_MAXIMOS_UN_DIA = 30
PATRON_DOCUMENTO = r"^[0-9A-Za-z]{6,20}$"


def _sin_enlace(request: Request) -> HTMLResponse:
    return _error(request, ENLACE_NO_VALIDO, 404)


def _json_error(mensaje: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"detail": mensaje}, status_code=status)


def _adulto_de_familia(db: Session, familia: Familia, adulto_id: int) -> AdultoAutorizado | None:
    adulto = db.get(AdultoAutorizado, adulto_id)
    if adulto is None or db.get(FamiliaAlumno, (familia.id, adulto.alumno_id)) is None:
        return None
    return adulto


def _hoy():
    return ahora().astimezone(TZ_ESCUELA).date()


# ---------- Nueva autorización ----------

@router.get("/{token}/autorizar", response_class=HTMLResponse)
def formulario(token: str, request: Request, alumno_id: int, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _sin_enlace(request)
    alumno = _alumno_de_familia(db, familia, alumno_id)
    if alumno is None:
        return _error(request, "Este alumno no está vinculado a su familia.", 404)
    hoy = _hoy()
    return templates.TemplateResponse(request, "familia/autorizar.html", {
        "token": token, "alumno": alumno, "hoy": hoy.isoformat(),
        "max_fecha": (hoy + timedelta(days=DIAS_MAXIMOS_UN_DIA)).isoformat(),
        "puede_permanente": _permanentes(db, alumno.id) < MAX_ADULTOS_POR_ALUMNO,
        "max_adultos": MAX_ADULTOS_POR_ALUMNO,
    })


def _permanentes(db: Session, alumno_id: int) -> int:
    return db.scalar(select(func.count()).select_from(AdultoAutorizado).where(
        AdultoAutorizado.alumno_id == alumno_id, AdultoAutorizado.estado != "rechazado",
        AdultoAutorizado.temporal.is_(False))) or 0


@router.post("/{token}/adultos")
async def registrar_adulto(
    token: str,
    request: Request,
    alumno_id: int = Form(...),
    tipo: str = Form("permanente"),
    fecha: str = Form(""),
    nombre: str = Form(..., min_length=3, max_length=120),
    parentesco: str = Form(..., min_length=2, max_length=40),
    telefono: str = Form("", max_length=20),
    documento: str = Form(..., pattern=PATRON_DOCUMENTO),
    foto: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _sin_enlace(request)
    alumno = _alumno_de_familia(db, familia, alumno_id)
    if alumno is None:
        return _error(request, "Este alumno no está vinculado a su familia.", 404)

    if tipo == "un_dia":
        try:
            dia = datetime.strptime(fecha, "%Y-%m-%d").date()
        except ValueError:
            return _error(request, "Elija el día del retiro.", 400)
        if not (_hoy() <= dia <= _hoy() + timedelta(days=DIAS_MAXIMOS_UN_DIA)):
            return _error(request, f"El día debe ser desde hoy y hasta {DIAS_MAXIMOS_UN_DIA} días adelante.", 400)
        # Todo se guarda en UTC (ver app/tiempo.py)
        desde = a_utc(datetime.combine(dia, time(0, 0), TZ_ESCUELA))
        hasta = a_utc(datetime.combine(dia, time(23, 59), TZ_ESCUELA))
    elif tipo == "permanente":
        if _permanentes(db, alumno.id) >= MAX_ADULTOS_POR_ALUMNO:
            return _error(request, f"Ya hay {MAX_ADULTOS_POR_ALUMNO} personas permanentes para este alumno.", 409)
        desde, hasta = ahora(), None
    else:
        return _error(request, "Tipo de autorización no válido.", 400)

    settings = request.app.state.settings
    try:
        lista = fotos.preparar(await foto.read(fotos.TAMANO_MAXIMO + 1))
    except ArchivoRechazado as e:
        return _error(request, e.mensaje, 400)

    documento = documento.strip().upper()
    adulto = AdultoAutorizado(
        alumno_id=alumno.id, familia_id=familia.id, nombre=nombre.strip(), parentesco=parentesco.strip(),
        telefono=telefono.strip() or None,
        # La cédula se cifra; el HMAC permite buscarla (p. ej., contra restricciones) sin descifrarla
        documento_cifrado=crypto.cifrar(documento, settings.encryption_key),
        documento_hash=security.hash_secret(documento, settings.token_hmac_key),
        estado="por_firmar", temporal=tipo == "un_dia", vigente_desde=desde, vigente_hasta=hasta,
        foto_clave=fotos.guardar(request.app.state.almacen, lista, settings.encryption_key),
        foto_sha256=lista.sha256,
    )
    db.add(adulto)
    db.flush()
    # La bitácora no guarda la cédula ni la foto, solo el hecho
    registrar(db, usuario_id=None, accion="solicitar_autorizado", entidad="adulto_autorizado", entidad_id=adulto.id,
              cambio={"alumno_id": alumno.id, "parentesco": adulto.parentesco, "tipo": tipo}, ip=_ip(request))
    db.commit()
    return RedirectResponse(f"/f/{token}/autorizaciones/{adulto.id}/firmar", status_code=303)


# ---------- Firma con la llave de acceso ----------

@router.get("/{token}/autorizaciones/{adulto_id}/firmar", response_class=HTMLResponse)
def pagina_firma(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _sin_enlace(request)
    adulto = _adulto_de_familia(db, familia, adulto_id)
    if adulto is None:
        return _error(request, "No se encontró la solicitud.", 404)
    if adulto.estado != "por_firmar":
        return RedirectResponse(f"/f/{token}#alumno-{adulto.alumno_id}", status_code=303)
    return templates.TemplateResponse(request, "familia/firmar.html", {
        "token": token, "adulto": adulto, "alumno": db.get(Alumno, adulto.alumno_id),
        "tiene_llave": bool(llaves.llaves_de(db, familia.id)),
        "demo": request.app.state.settings.demo_mode,
        "dia": aware(adulto.vigente_desde).astimezone(TZ_ESCUELA) if adulto.temporal else None,
        "huella": llaves.huella_solicitud(adulto),
    })


def _rp(request: Request):
    return llaves.origen_y_rp(request, request.app.state.settings.url_publica)


@router.post("/{token}/llave/opciones")
def opciones_registro(token: str, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _json_error(ENLACE_NO_VALIDO, 404)
    _, rp_id = _rp(request)
    opciones = llaves.opciones_registro(db, familia, rp_id, request.app.state.settings.token_hmac_key)
    db.commit()
    return Response(opciones, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/{token}/llave")
async def registrar_llave(token: str, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _json_error(ENLACE_NO_VALIDO, 404)
    origen, rp_id = _rp(request)
    try:
        llave = llaves.registrar(db, familia, await request.json(), origen, rp_id,
                                 request.headers.get("user-agent"))
    except (llaves.FirmaInvalida, json.JSONDecodeError) as e:
        db.commit()  # el desafío queda gastado
        return _json_error(str(e) or "Datos no válidos.")
    registrar(db, usuario_id=None, accion="registrar_llave", entidad="familia", entidad_id=familia.id,
              cambio={"llave_id": llave.id}, ip=_ip(request))
    db.commit()
    return {"ok": True}


@router.post("/{token}/autorizaciones/{adulto_id}/firmar/opciones")
def opciones_firma(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _json_error(ENLACE_NO_VALIDO, 404)
    adulto = _adulto_de_familia(db, familia, adulto_id)
    if adulto is None or adulto.estado != "por_firmar":
        return _json_error("Esta solicitud no está esperando firma.", 409)
    _, rp_id = _rp(request)
    try:
        opciones = llaves.opciones_firma(db, familia, adulto, rp_id)
    except llaves.FirmaInvalida as e:
        return _json_error(str(e), 409)
    db.commit()
    return Response(opciones, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/{token}/autorizaciones/{adulto_id}/firmar")
async def firmar(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _json_error(ENLACE_NO_VALIDO, 404)
    adulto = _adulto_de_familia(db, familia, adulto_id)
    if adulto is None or adulto.estado != "por_firmar":
        return _json_error("Esta solicitud no está esperando firma.", 409)
    origen, rp_id = _rp(request)
    try:
        llave = llaves.firmar(db, familia, adulto, await request.json(), origen, rp_id)
    except (llaves.FirmaInvalida, json.JSONDecodeError) as e:
        db.commit()
        return _json_error(str(e) or "Datos no válidos.")
    registrar(db, usuario_id=None, accion="firmar_solicitud", entidad="adulto_autorizado", entidad_id=adulto.id,
              cambio={"llave_id": llave.id, "huella": adulto.solicitud_hash}, ip=_ip(request))
    db.commit()
    return {"ok": True, "volver": f"/f/{token}#alumno-{adulto.alumno_id}"}


@router.post("/{token}/autorizaciones/{adulto_id}/firmar/simulada")
def firmar_simulada(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    """Solo en la demo, para visitantes cuyo navegador no tiene llaves de acceso. Queda marcada como
    simulada y la escuela lo ve así."""
    if not request.app.state.settings.demo_mode:
        return _json_error("No disponible.", 404)
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _sin_enlace(request)
    adulto = _adulto_de_familia(db, familia, adulto_id)
    if adulto is None or adulto.estado != "por_firmar":
        return _error(request, "Esta solicitud no está esperando firma.", 409)
    adulto.solicitud_hash = llaves.huella_solicitud(adulto)
    adulto.firmada_en = ahora()
    adulto.firma_simulada = True
    adulto.estado = "pendiente"
    registrar(db, usuario_id=None, accion="firmar_solicitud_simulada", entidad="adulto_autorizado",
              entidad_id=adulto.id, cambio={"huella": adulto.solicitud_hash}, ip=_ip(request))
    db.commit()
    return RedirectResponse(f"/f/{token}#alumno-{adulto.alumno_id}", status_code=303)


@router.post("/{token}/autorizaciones/{adulto_id}/cancelar")
def cancelar(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _sin_enlace(request)
    adulto = _adulto_de_familia(db, familia, adulto_id)
    if adulto is None or adulto.estado not in ("por_firmar", "pendiente", "validado"):
        return _error(request, "No se encontró la autorización.", 404)
    adulto.estado = "rechazado"
    adulto.motivo_rechazo = "Retirada por la familia"
    registrar(db, usuario_id=None, accion="retirar_autorizado", entidad="adulto_autorizado", entidad_id=adulto.id,
              ip=_ip(request))
    db.commit()
    return RedirectResponse(f"/f/{token}#alumno-{adulto.alumno_id}", status_code=303)


# ---------- Fotos ----------

@router.get("/{token}/fotos/{adulto_id}")
def foto(token: str, adulto_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    adulto = _adulto_de_familia(db, familia, adulto_id) if familia else None
    if adulto is None or not adulto.foto_clave:
        return Response(status_code=404)
    datos = fotos.leer(request.app.state.almacen, adulto.foto_clave, request.app.state.settings.encryption_key)
    if datos is None:
        return Response(status_code=404)
    return Response(datos, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


# ---------- "Yo no autoricé esto" ----------

@router.post("/{token}/salidas/{recogida_id}/reporte")
def reportar(token: str, recogida_id: int, request: Request, db: Session = Depends(get_db)):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _json_error(ENLACE_NO_VALIDO, 404)
    recogida = db.get(Recogida, recogida_id)
    if recogida is None or db.get(FamiliaAlumno, (familia.id, recogida.alumno_id)) is None:
        return _json_error("No se encontró esa salida.", 404)
    if db.scalar(select(ReporteFamilia).where(ReporteFamilia.recogida_id == recogida.id)) is None:
        reporte = ReporteFamilia(recogida_id=recogida.id, familia_id=familia.id)
        db.add(reporte)
        db.flush()
        registrar(db, usuario_id=None, accion="reporte_no_autorizado", entidad="recogida", entidad_id=recogida.id,
                  cambio={"reporte_id": reporte.id}, ip=_ip(request))
        db.commit()
    return {"ok": True, "mensaje": "La escuela ya recibió la alerta y se comunicará con usted de inmediato."}
