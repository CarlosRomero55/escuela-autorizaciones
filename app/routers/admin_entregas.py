"""Entrega segura del estudiante, lado de la escuela: revisar solicitudes (foto, firma, custodia),
restricciones de custodia, alertas "Yo no autoricé esto" y la integridad de la bitácora."""

from datetime import date

from fastapi import APIRouter, Depends, Form
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, select

from app import crypto, fotos, llaves, security, services
from app.audit import registrar, verificar_cadena
from app.models import (
    AdultoAutorizado,
    Alumno,
    EvidenciaEntrega,
    Familia,
    LlaveAcceso,
    Recogida,
    ReporteFamilia,
    RestriccionCustodia,
    Salon,
)
from app.tiempo import ahora, local
from app.web import Web, avisar, render, requiere, verificar_csrf, volver

router = APIRouter(prefix="/admin", include_in_schema=False)

GESTION = "autorizaciones.gestionar"
ESTADOS = {"pendiente": "Por revisar", "validado": "Aprobadas", "rechazado": "Rechazadas", "por_firmar": "Sin firmar"}


def _autor(w: Web) -> services.Autor:
    return services.Autor(usuario_id=w.actor.id, rol=w.actor.rol, ip=w.ip)


def ultimos4(adulto_o_restriccion, clave: str) -> str | None:
    """Solo los últimos 4 dígitos: suficientes para comparar con la cédula física, sin exponerla entera."""
    if not adulto_o_restriccion.documento_cifrado:
        return None
    return crypto.descifrar(adulto_o_restriccion.documento_cifrado, clave)[-4:]


# ---------- Solicitudes de personas autorizadas ----------

@router.get("/adultos", response_class=HTMLResponse)
def adultos(estado: str = "pendiente", w: Web = Depends(requiere(GESTION))):
    if estado not in ESTADOS:
        estado = "pendiente"
    filas = w.db.execute(
        select(AdultoAutorizado, Alumno.nombre, Salon.nombre, Familia.nombre_familia)
        .join(Alumno, Alumno.id == AdultoAutorizado.alumno_id).outerjoin(Salon, Salon.id == Alumno.salon_id)
        .outerjoin(Familia, Familia.id == AdultoAutorizado.familia_id)
        .where(AdultoAutorizado.estado == estado)
        .order_by(AdultoAutorizado.temporal.desc(), AdultoAutorizado.vigente_desde, AdultoAutorizado.nombre).limit(300)
    ).all()
    tarjetas = []
    for adulto, alumno, salon, familia in filas:
        llave = w.db.get(LlaveAcceso, adulto.firmada_con) if adulto.firmada_con else None
        if adulto.familia_id is None:
            firma = ("escuela", "Registrada en persona por la escuela")
        elif adulto.estado == "por_firmar":
            firma = ("falta", "El representante todavía no la firma")
        elif not adulto.solicitud_hash:
            firma = ("escuela", "Registro anterior a la firma digital")
        elif not llaves.firma_vigente(adulto):
            firma = ("alterada", "Los datos cambiaron después de la firma")
        elif adulto.firma_simulada:
            firma = ("simulada", "Firma simulada (solo en la demo)")
        else:
            firma = ("ok", f"Firmada con la llave de acceso del representante · {local(adulto.firmada_en)}"
                     + (f" · {llave.dispositivo}" if llave and llave.dispositivo else ""))
        restriccion = services.restriccion_para(w.db, adulto.alumno_id, adulto.documento_hash)
        tarjetas.append({"a": adulto, "alumno": alumno, "salon": salon, "familia": familia, "firma": firma,
                         "restriccion": restriccion, "ultimos4": ultimos4(adulto, w.settings.encryption_key)})
    conteos = dict(w.db.execute(select(AdultoAutorizado.estado, func.count()).group_by(AdultoAutorizado.estado)).all())
    return render(w, "admin/adultos.html", {"tarjetas": tarjetas, "estado": estado, "estados": ESTADOS,
                                             "conteos": conteos}, seccion="adultos")


@router.post("/adultos/{adulto_id}/estado", dependencies=[Depends(verificar_csrf)])
def decidir(adulto_id: int, estado: str = Form(""), motivo: str = Form("", max_length=300),
            volver_a: str = Form("pendiente"), w: Web = Depends(requiere(GESTION))):
    try:
        adulto = services.decidir_adulto(w.db, _autor(w), adulto_id, estado, motivo)
        avisar(w, f"{adulto.nombre}: {'aprobada' if adulto.estado == 'validado' else 'rechazada'}.")
    except services.ErrorNegocio as e:
        avisar(w, e.mensaje, "danger")
    return volver(f"/admin/adultos?estado={volver_a if volver_a in ESTADOS else 'pendiente'}")


@router.get("/adultos/{adulto_id}/foto")
def foto_adulto(adulto_id: int, w: Web = Depends(requiere(GESTION))):
    adulto = w.db.get(AdultoAutorizado, adulto_id)
    datos = fotos.leer(w.request.app.state.almacen, adulto.foto_clave, w.settings.encryption_key) \
        if adulto and adulto.foto_clave else None
    if datos is None:
        return Response(status_code=404)
    return Response(datos, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


# ---------- Restricciones de custodia ----------

@router.get("/custodia", response_class=HTMLResponse)
def custodia(w: Web = Depends(requiere(GESTION))):
    filas = w.db.execute(
        select(RestriccionCustodia, Alumno.nombre, Salon.nombre)
        .join(Alumno, Alumno.id == RestriccionCustodia.alumno_id).outerjoin(Salon, Salon.id == Alumno.salon_id)
        .order_by(Alumno.nombre)).all()
    alumnos = w.db.execute(select(Alumno.id, Alumno.nombre, Salon.nombre).outerjoin(Salon, Salon.id == Alumno.salon_id)
                           .order_by(Salon.nombre, Alumno.nombre)).all()
    hoy = ahora().date()
    lista = [{"r": r, "alumno": a, "salon": s, "ultimos4": ultimos4(r, w.settings.encryption_key),
              "vigente": r.vigente_hasta is None or r.vigente_hasta >= hoy} for r, a, s in filas]
    return render(w, "admin/custodia.html", {"lista": lista, "alumnos": alumnos}, seccion="custodia")


@router.post("/custodia", dependencies=[Depends(verificar_csrf)])
def nueva_custodia(alumno_id: int = Form(...), nombre: str = Form(..., min_length=3, max_length=120),
                   documento: str = Form("", max_length=20), respaldo: str = Form(..., min_length=5, max_length=300),
                   vigente_hasta: str = Form(""), w: Web = Depends(requiere(GESTION))):
    if w.db.get(Alumno, alumno_id) is None:
        avisar(w, "Alumno no encontrado.", "danger")
        return volver("/admin/custodia")
    doc = documento.strip().upper()
    r = RestriccionCustodia(
        alumno_id=alumno_id, nombre=nombre.strip(), respaldo=respaldo.strip(), registrada_por=w.actor.id,
        documento_cifrado=crypto.cifrar(doc, w.settings.encryption_key) if doc else None,
        documento_hash=security.hash_secret(doc, w.settings.token_hmac_key) if doc else None,
        vigente_hasta=date.fromisoformat(vigente_hasta) if vigente_hasta else None)
    w.db.add(r)
    w.db.flush()
    # Las personas ya autorizadas con esa cédula dejan de estar autorizadas para ese alumno
    afectadas = w.db.scalars(select(AdultoAutorizado).where(
        AdultoAutorizado.alumno_id == alumno_id, AdultoAutorizado.documento_hash == r.documento_hash,
        AdultoAutorizado.estado.in_(("pendiente", "validado", "por_firmar")))).all() if r.documento_hash else []
    for a in afectadas:
        a.estado, a.motivo_rechazo = "rechazado", "Restricción de custodia"
    registrar(w.db, usuario_id=w.actor.id, rol=w.actor.rol, accion="registrar_restriccion_custodia",
              entidad="alumno", entidad_id=alumno_id, cambio={"restriccion_id": r.id, "desautorizadas": len(afectadas)},
              ip=w.ip)
    w.db.commit()
    avisar(w, "Restricción registrada. Portería la verá al buscar al alumno."
           + (f" Se retiró la autorización de {len(afectadas)} persona(s) con esa cédula." if afectadas else ""))
    return volver("/admin/custodia")


# ---------- Alertas "Yo no autoricé esto" ----------

@router.get("/alertas", response_class=HTMLResponse)
def alertas(w: Web = Depends(requiere(GESTION))):
    filas = w.db.execute(
        select(ReporteFamilia, Recogida, Alumno.nombre, AdultoAutorizado.nombre, AdultoAutorizado.parentesco,
               Familia.nombre_familia, Familia.telefono)
        .join(Recogida, Recogida.id == ReporteFamilia.recogida_id).join(Alumno, Alumno.id == Recogida.alumno_id)
        .outerjoin(AdultoAutorizado, AdultoAutorizado.id == Recogida.adulto_id)
        .join(Familia, Familia.id == ReporteFamilia.familia_id)
        .order_by(ReporteFamilia.atendido_en.is_not(None), ReporteFamilia.creado_en.desc()).limit(100)).all()
    evidencias = {e.recogida_id: e for e in w.db.scalars(select(EvidenciaEntrega).where(
        EvidenciaEntrega.recogida_id.in_([f[1].id for f in filas]))).all()} if filas else {}
    return render(w, "admin/alertas.html", {"filas": filas, "evidencias": evidencias}, seccion="alertas")


@router.post("/alertas/{reporte_id}/atendida", dependencies=[Depends(verificar_csrf)])
def atender(reporte_id: int, nota: str = Form("", max_length=500), w: Web = Depends(requiere(GESTION))):
    r = w.db.get(ReporteFamilia, reporte_id)
    if r and r.atendido_en is None:
        r.atendido_en, r.atendido_por, r.nota = ahora(), w.actor.id, nota.strip() or None
        registrar(w.db, usuario_id=w.actor.id, rol=w.actor.rol, accion="atender_reporte_familia",
                  entidad="recogida", entidad_id=r.recogida_id, ip=w.ip)
        w.db.commit()
        avisar(w, "Alerta marcada como atendida.")
    return volver("/admin/alertas")


@router.get("/evidencias/{evidencia_id}")
def evidencia(evidencia_id: int, w: Web = Depends(requiere(GESTION))):
    e = w.db.get(EvidenciaEntrega, evidencia_id)
    datos = fotos.leer(w.request.app.state.almacen, e.foto_clave, w.settings.encryption_key) if e else None
    if datos is None:
        return Response(status_code=404)
    registrar(w.db, usuario_id=w.actor.id, rol=w.actor.rol, accion="ver_evidencia_entrega", entidad="recogida",
              entidad_id=e.recogida_id, ip=w.ip)
    w.db.commit()
    return Response(datos, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


def alertas_abiertas(db) -> int:
    return db.scalar(select(func.count()).select_from(ReporteFamilia).where(ReporteFamilia.atendido_en.is_(None))) or 0


def integridad_bitacora(db):
    return verificar_cadena(db)
