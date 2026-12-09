import base64
import binascii
from datetime import UTC, datetime, time, timedelta

import segno
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from markupsafe import Markup
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import crypto, fotos, security, services
from app.archivos import ArchivoRechazado
from app.audit import registrar
from app.db import get_db
from app.deps import require_roles
from app.models import (
    AdultoAutorizado,
    Alumno,
    AnioLectivo,
    CodigoRecogida,
    EvidenciaEntrega,
    Incidente,
    Recogida,
    RestriccionCustodia,
    Salon,
    Usuario,
)
from app.routers.admin import _flush, _guardar
from app.routers.familias import (
    ENLACE_NO_VALIDO,
    _ahora,
    _alumno_de_familia,
    _aware,
    _error,
    _familia_del_enlace,
    _ip,
    _local,
    templates,
)
from app.tiempo import TZ_ESCUELA

# Quienes atienden la portería
PORTERIA = ("administrador", "coordinacion", "porteria")
# Quienes gestionan autorizaciones temporales
GESTION = ("administrador", "coordinacion")

PASOS_NO_AUTORIZADO = [
    "No entregue al alumno. Manténgalo en un lugar supervisado, cerca de personal de la escuela.",
    "Pida a la persona su documento de identidad y anote su nombre completo.",
    "Comuníquese de inmediato con la coordinación o con dirección, usando el número de contacto de la escuela.",
    "Si la persona insiste, se pone agresiva o hay riesgo para el alumno, llame a emergencias.",
    "Registre el incidente en esta pantalla con los hechos observados, sin juzgar a la persona.",
]

api = APIRouter(prefix="/api", tags=["portería"])
publico_codigos = APIRouter(prefix="/f", include_in_schema=False)


class VerificarCodigoIn(BaseModel):
    alumno_id: int
    codigo: str = Field(pattern=r"^\d{6}$")


# Foto de evidencia tomada en portería: data URL JPEG/PNG/WebP, máximo ~1 MB
FotoEvidencia = Field(default=None, max_length=1_500_000)
# Últimos 4 caracteres de la cédula que muestra la persona en la puerta
Ultimos4 = Field(default=None, pattern=r"^[0-9A-Za-z]{4}$")


class ValidarCodigoIn(BaseModel):
    alumno_id: int
    codigo: str = Field(pattern=r"^\d{6}$")
    sync_id: str | None = Field(default=None, max_length=64)
    documento_ultimos4: str | None = Ultimos4
    foto: str | None = FotoEvidencia


class RecogidaManualIn(BaseModel):
    alumno_id: int
    adulto_id: int
    sync_id: str | None = Field(default=None, max_length=64)
    documento_ultimos4: str | None = Ultimos4
    foto: str | None = FotoEvidencia
    # Hora del evento según el teléfono, y si el envío se demoró por falta de red
    ocurrida_en: datetime | None = None
    diferido: bool = False


class IncidenteIn(BaseModel):
    alumno_id: int
    descripcion: str = Field(min_length=10, max_length=2000)
    personas_involucradas: str | None = Field(default=None, max_length=1000)
    acciones_tomadas: str | None = Field(default=None, max_length=2000)
    sync_id: str | None = Field(default=None, max_length=64)
    ocurrida_en: datetime | None = None
    diferido: bool = False


class TemporalIn(BaseModel):
    nombre: str = Field(min_length=3, max_length=120)
    parentesco: str = Field(min_length=2, max_length=40)
    telefono: str | None = Field(default=None, max_length=20)
    vigente_desde: datetime
    vigente_hasta: datetime
    canal: str = Field(min_length=3, max_length=40)
    evidencia: str = Field(min_length=5, max_length=2000)
    autorizado_por: str = Field(min_length=3, max_length=120)


def _vigente(adulto: AdultoAutorizado, ahora: datetime) -> bool:
    if adulto.estado != "validado":
        return False
    if _aware(adulto.vigente_desde) > ahora:
        return False
    return adulto.vigente_hasta is None or _aware(adulto.vigente_hasta) > ahora


def _alumno_activo(db: Session, alumno_id: int) -> Alumno:
    alumno = db.get(Alumno, alumno_id)
    if alumno is None or not alumno.activo:
        raise HTTPException(status_code=404, detail="Alumno no encontrado.")
    return alumno


def _recogida_out(recogida: Recogida, alerta: str | None = None) -> dict:
    return {
        "id": recogida.id,
        "alumno_id": recogida.alumno_id,
        "adulto_id": recogida.adulto_id,
        "no_autorizado": recogida.no_autorizado,
        "ocurrida_en": _aware(recogida.ocurrida_en).isoformat(),
        "sin_conexion": recogida.sin_conexion,
        "alerta": alerta,
    }


def _momento_del_evento(ocurrida_en: datetime | None, diferido: bool, request: Request) -> tuple[datetime, bool]:
    """Hora del evento y si llegó tarde desde la cola sin conexión. Se rechazan horas imposibles."""
    ahora = _ahora()
    if ocurrida_en is None:
        return ahora, False
    settings = request.app.state.settings
    momento = _aware(ocurrida_en).astimezone(UTC)
    if momento > ahora + timedelta(minutes=5):
        raise HTTPException(status_code=422, detail="La hora del registro está en el futuro. Revise la hora del teléfono.")
    if momento < ahora - timedelta(hours=settings.porteria_desfase_maximo_horas):
        raise HTTPException(status_code=422, detail=(
            f"El registro tiene más de {settings.porteria_desfase_maximo_horas} horas. "
            "Repórtelo a coordinación para registrarlo manualmente."))
    return min(momento, ahora), diferido


def _inicio_del_dia() -> datetime:
    hoy = _ahora().astimezone(TZ_ESCUELA).date()
    return datetime.combine(hoy, time.min, tzinfo=TZ_ESCUELA).astimezone(UTC)


# ---------- Verificación de identidad en la puerta ----------

def _ultimos4(adulto: AdultoAutorizado | RestriccionCustodia, settings) -> str | None:
    if not adulto.documento_cifrado:
        return None
    return crypto.descifrar(adulto.documento_cifrado, settings.encryption_key)[-4:].upper()


def _foto_url(adulto: AdultoAutorizado) -> str | None:
    return f"/api/porteria/adultos/{adulto.id}/foto" if adulto.foto_clave else None


def _purgar_evidencias(db: Session, almacen) -> None:
    """Las fotos de la puerta se borran solas al cumplir su plazo (retención mínima)."""
    for e in db.scalars(select(EvidenciaEntrega).where(EvidenciaEntrega.borrar_en <= _ahora()).limit(200)).all():
        try:
            almacen.borrar(e.foto_clave)
        except Exception:  # noqa: BLE001 — si el archivo ya no está, igual se borra el registro
            pass
        db.delete(e)


def _guardar_evidencia(db: Session, request: Request, recogida: Recogida, foto: str | None) -> None:
    if not foto:
        return
    try:
        crudo = base64.b64decode(foto.split(",", 1)[-1], validate=True)
        lista = fotos.preparar(crudo)
    except (binascii.Error, ValueError, ArchivoRechazado):
        raise HTTPException(status_code=422, detail="La foto de la entrega no es válida.") from None
    settings = request.app.state.settings
    db.add(EvidenciaEntrega(recogida_id=recogida.id,
                            foto_clave=fotos.guardar(request.app.state.almacen, lista, settings.encryption_key),
                            borrar_en=_ahora() + timedelta(days=settings.evidencia_dias)))


def _bloquear_por_custodia(db: Session, request: Request, usuario: Usuario, alumno: Alumno,
                           restriccion: RestriccionCustodia, momento: datetime, sync_id: str | None = None) -> None:
    """La persona tiene una restricción de custodia: no se entrega, queda el intento y el incidente
    (la familia recibe el aviso de intento no autorizado) y se responde con el bloqueo."""
    recogida = Recogida(alumno_id=alumno.id, adulto_id=None, no_autorizado=True, registrada_por=usuario.id,
                        verificada_por=usuario.id, ocurrida_en=momento, sync_id=sync_id)
    db.add(recogida)
    _flush(db)
    db.add(Incidente(recogida_id=recogida.id, registrado_por=usuario.id, descripcion=(
        f"Intento de retiro por {restriccion.nombre}, que tiene una restricción de custodia "
        f"({restriccion.respaldo}). No se entregó al alumno.")))
    registrar(db, usuario_id=usuario.id, accion="bloqueo_custodia", entidad="recogida", entidad_id=recogida.id,
              cambio={"alumno_id": alumno.id, "restriccion_id": restriccion.id}, ip=_ip(request))
    _guardar(db)
    raise HTTPException(status_code=409, detail=(
        f"Restricción de custodia: {restriccion.nombre} no puede retirar a este alumno. No lo entregue y avise "
        "a coordinación."))


def _codigo_que_coincide(db: Session, request: Request, usuario: Usuario, alumno: Alumno,
                         codigo_texto: str) -> CodigoRecogida:
    """Busca el código vigente que coincide. Si ninguno coincide, cuenta el intento y responde 422."""
    settings = request.app.state.settings
    ahora = _ahora()
    codigos = db.scalars(select(CodigoRecogida).where(
        CodigoRecogida.alumno_id == alumno.id, CodigoRecogida.usado_en.is_(None))).all()
    if not codigos:
        raise HTTPException(status_code=404, detail="No hay un código vigente para este alumno.")
    usables = [c for c in codigos if security.is_pickup_code_usable(
        expires_at=_aware(c.expira_en), used_at=None, attempts=c.intentos, now=ahora,
        max_attempts=settings.pickup_code_max_attempts)]
    if not usables:
        raise HTTPException(status_code=409, detail="El código expiró o agotó sus intentos. Pida a la familia uno nuevo.")
    for codigo in usables:
        if security.secrets_match(codigo.codigo_hash, codigo_texto, settings.token_hmac_key):
            return codigo
    # Ningún código coincidió: cada intento cuenta contra los códigos vigentes del alumno
    for codigo in usables:
        codigo.intentos += 1
    registrar(db, usuario_id=usuario.id, accion="codigo_incorrecto", entidad="alumno", entidad_id=alumno.id,
              ip=_ip(request))
    _guardar(db)
    raise HTTPException(status_code=422, detail="Código incorrecto.")


def _adulto_del_codigo(db: Session, codigo: CodigoRecogida, ahora: datetime) -> AdultoAutorizado:
    adulto = db.get(AdultoAutorizado, codigo.adulto_id)
    if adulto is None or not _vigente(adulto, ahora):
        raise HTTPException(status_code=409, detail="Esta persona ya no está autorizada para recoger al alumno.")
    return adulto


# ---------- Búsqueda y consulta ----------

@api.get("/porteria/alumnos")
def buscar_alumnos(
    q: str | None = None,
    salon_id: int | None = None,
    db: Session = Depends(get_db),
    _: Usuario = Depends(require_roles(*PORTERIA, "docente")),
):
    consulta = select(Alumno, Salon.nombre).join(Salon, Salon.id == Alumno.salon_id).where(Alumno.activo.is_(True))
    if q and q.strip():
        consulta = consulta.where(Alumno.nombre.ilike(f"%{q.strip()[:60]}%"))
    if salon_id is not None:
        consulta = consulta.where(Alumno.salon_id == salon_id)
    filas = db.execute(consulta.order_by(Alumno.nombre).limit(50)).all()
    return [{"id": a.id, "nombre": a.nombre, "salon": salon} for a, salon in filas]


@api.get("/porteria/alumnos/{alumno_id}/adultos")
def adultos_autorizados(
    alumno_id: int,
    db: Session = Depends(get_db),
    _: Usuario = Depends(require_roles(*PORTERIA, "docente")),
):
    """Solo personas validadas y vigentes. No se devuelven teléfonos ni documentos."""
    alumno = _alumno_activo(db, alumno_id)
    ahora = _ahora()
    adultos = db.scalars(select(AdultoAutorizado).where(AdultoAutorizado.alumno_id == alumno.id)).all()
    return [
        {"id": a.id, "nombre": a.nombre, "parentesco": a.parentesco, "temporal": a.temporal}
        for a in adultos
        if _vigente(a, ahora)
    ]


@api.get("/porteria/padron")
def padron(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*PORTERIA)),
):
    """Lo mínimo para consultar sin conexión: alumnos activos, su salón, las personas autorizadas
    vigentes (o que lo serán antes de que el padrón venza) y las restricciones de custodia. Sin teléfonos
    ni documentos completos: solo los últimos 4 de la cédula. Las fotos se piden aparte, con conexión."""
    settings = request.app.state.settings
    ahora = _ahora()
    vence = ahora + timedelta(hours=settings.porteria_padron_horas)
    anio = db.scalar(select(AnioLectivo).where(AnioLectivo.activo.is_(True)))
    salones = db.scalars(select(Salon).where(Salon.anio_lectivo_id == (anio.id if anio else -1))
                         .order_by(Salon.nombre)).all()
    alumnos = db.scalars(select(Alumno).where(Alumno.activo.is_(True),
                                              Alumno.salon_id.in_([s.id for s in salones]))
                         .order_by(Alumno.nombre)).all()
    adultos: dict[int, list[dict]] = {}
    for a in db.scalars(select(AdultoAutorizado).where(
            AdultoAutorizado.estado == "validado", AdultoAutorizado.alumno_id.in_([x.id for x in alumnos]))):
        if _aware(a.vigente_desde) >= vence or (a.vigente_hasta is not None and _aware(a.vigente_hasta) <= ahora):
            continue
        adultos.setdefault(a.alumno_id, []).append({
            "id": a.id, "nombre": a.nombre, "parentesco": a.parentesco, "temporal": a.temporal,
            # Solo los últimos 4 de la cédula, para compararlos con el documento físico aun sin conexión
            "ultimos4": _ultimos4(a, settings), "foto": _foto_url(a),
            "desde": _aware(a.vigente_desde).isoformat(),
            "hasta": _aware(a.vigente_hasta).isoformat() if a.vigente_hasta else None,
        })
    salidas = {r.alumno_id: _aware(r.ocurrida_en).isoformat() for r in db.scalars(
        select(Recogida).where(Recogida.ocurrida_en >= _inicio_del_dia(), Recogida.no_autorizado.is_(False))
        .order_by(Recogida.ocurrida_en))}
    hoy = ahora.astimezone(TZ_ESCUELA).date()
    restricciones: dict[int, list[dict]] = {}
    for r in db.scalars(select(RestriccionCustodia).where(RestriccionCustodia.alumno_id.in_([x.id for x in alumnos]))):
        if r.vigente_hasta is None or r.vigente_hasta >= hoy:
            restricciones.setdefault(r.alumno_id, []).append({"nombre": r.nombre, "ultimos4": _ultimos4(r, settings)})
    _purgar_evidencias(db, request.app.state.almacen)
    nombres_salon = {s.id: s.nombre for s in salones}
    registrar(db, usuario_id=usuario.id, accion="descargar_padron", entidad="porteria",
              cambio={"alumnos": len(alumnos)}, ip=_ip(request))
    db.commit()
    return {
        "generado_en": ahora.isoformat(),
        "vence_en": vence.isoformat(),
        "salones": [{"id": s.id, "nombre": s.nombre} for s in salones],
        "alumnos": [{
            "id": a.id, "nombre": a.nombre, "codigo": a.codigo_interno, "salon_id": a.salon_id,
            "salon": nombres_salon.get(a.salon_id, ""), "adultos": adultos.get(a.id, []),
            "restricciones": restricciones.get(a.id, []),
            "salida": salidas.get(a.id),
        } for a in alumnos],
    }


@api.get("/porteria/salidas-hoy")
def salidas_hoy(
    db: Session = Depends(get_db),
    _: Usuario = Depends(require_roles(*PORTERIA)),
):
    filas = db.execute(
        select(Recogida, Alumno, Salon.nombre, AdultoAutorizado.nombre, AdultoAutorizado.parentesco)
        .join(Alumno, Alumno.id == Recogida.alumno_id)
        .join(Salon, Salon.id == Alumno.salon_id, isouter=True)
        .join(AdultoAutorizado, AdultoAutorizado.id == Recogida.adulto_id, isouter=True)
        .where(Recogida.ocurrida_en >= _inicio_del_dia())
        .order_by(Recogida.ocurrida_en.desc()).limit(200)
    ).all()
    return [{
        "id": r.id, "hora": _aware(r.ocurrida_en).isoformat(), "alumno": a.nombre, "salon": salon or "",
        "adulto": adulto, "parentesco": parentesco, "no_autorizado": r.no_autorizado, "sin_conexion": r.sin_conexion,
    } for r, a, salon, adulto, parentesco in filas]


# ---------- Registro de recogidas ----------

@api.post("/porteria/recogidas/verificar-codigo")
def verificar_codigo(
    body: VerificarCodigoIn,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*PORTERIA)),
):
    """Paso 1 en la puerta: el código es correcto y dice quién viene. No lo gasta; muestra la foto
    registrada para comparar con la cara de la persona y si hay que pedirle la cédula."""
    alumno = _alumno_activo(db, body.alumno_id)
    codigo = _codigo_que_coincide(db, request, usuario, alumno, body.codigo)
    adulto = _adulto_del_codigo(db, codigo, _ahora())
    restriccion = services.restriccion_para(db, alumno.id, adulto.documento_hash)
    if restriccion is not None:
        _bloquear_por_custodia(db, request, usuario, alumno, restriccion, _ahora())
    return {"adulto_id": adulto.id, "nombre": adulto.nombre, "parentesco": adulto.parentesco,
            "temporal": adulto.temporal, "foto": _foto_url(adulto),
            "pide_cedula": adulto.documento_cifrado is not None}


@api.post("/porteria/recogidas/validar-codigo", status_code=201)
def validar_codigo(
    body: ValidarCodigoIn,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*PORTERIA)),
):
    """Paso 2: con la cédula a la vista y la foto de la entrega, se gasta el código y se registra la salida.
    Todo se vuelve a comprobar aquí; el paso 1 no deja nada aprobado de antemano."""
    if body.sync_id:
        # Reintento de sincronización offline: devolver el registro existente, no duplicarlo
        existente = db.scalar(select(Recogida).where(Recogida.sync_id == body.sync_id))
        if existente is not None:
            return _recogida_out(existente)

    alumno = _alumno_activo(db, body.alumno_id)
    settings = request.app.state.settings
    ahora = _ahora()
    codigo = _codigo_que_coincide(db, request, usuario, alumno, body.codigo)
    adulto = _adulto_del_codigo(db, codigo, ahora)
    restriccion = services.restriccion_para(db, alumno.id, adulto.documento_hash)
    if restriccion is not None:
        _bloquear_por_custodia(db, request, usuario, alumno, restriccion, ahora, body.sync_id)
    esperado = _ultimos4(adulto, settings)
    if esperado is not None:
        if not body.documento_ultimos4:
            raise HTTPException(status_code=422, detail="Pida la cédula e ingrese sus últimos 4 dígitos.")
        if body.documento_ultimos4.upper() != esperado:
            codigo.intentos += 1  # la cédula equivocada también gasta intentos del código
            registrar(db, usuario_id=usuario.id, accion="cedula_no_coincide", entidad="alumno",
                      entidad_id=alumno.id, cambio={"adulto_id": adulto.id}, ip=_ip(request))
            _guardar(db)
            raise HTTPException(status_code=409, detail=(
                "La cédula no coincide con la de la persona autorizada. No entregue al alumno."))

    codigo.usado_en = ahora
    recogida = Recogida(alumno_id=alumno.id, adulto_id=adulto.id, no_autorizado=False, registrada_por=usuario.id,
                        verificada_por=usuario.id, ocurrida_en=ahora, sync_id=body.sync_id)
    db.add(recogida)
    _flush(db)
    _guardar_evidencia(db, request, recogida, body.foto)
    registrar(db, usuario_id=usuario.id, accion="recogida_por_codigo", entidad="recogida",
              entidad_id=recogida.id, cambio={"alumno_id": alumno.id, "adulto_id": adulto.id,
                                              "cedula_verificada": esperado is not None, "foto": bool(body.foto)},
              ip=_ip(request))
    _guardar(db)
    return _recogida_out(recogida)


@api.get("/porteria/adultos/{adulto_id}/foto")
def foto_autorizado(adulto_id: int, request: Request, db: Session = Depends(get_db),
                    _: Usuario = Depends(require_roles(*PORTERIA))):
    """Foto registrada de una persona aprobada, para compararla con la cara de quien llega."""
    adulto = db.get(AdultoAutorizado, adulto_id)
    if adulto is None or adulto.estado != "validado" or not adulto.foto_clave:
        raise HTTPException(status_code=404, detail="Sin foto.")
    datos = fotos.leer(request.app.state.almacen, adulto.foto_clave, request.app.state.settings.encryption_key)
    if datos is None:
        raise HTTPException(status_code=404, detail="Sin foto.")
    return Response(datos, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@api.post("/porteria/recogidas", status_code=201)
def registrar_recogida_manual(
    body: RecogidaManualIn,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*PORTERIA)),
):
    """Recogida de una persona autorizada y vigente, verificada por personal de portería sin código."""
    if body.sync_id:
        existente = db.scalar(select(Recogida).where(Recogida.sync_id == body.sync_id))
        if existente is not None:
            return _recogida_out(existente)

    alumno = _alumno_activo(db, body.alumno_id)
    adulto = db.get(AdultoAutorizado, body.adulto_id)
    momento, sin_conexion = _momento_del_evento(body.ocurrida_en, body.diferido, request)
    if adulto is None or adulto.alumno_id != alumno.id:
        raise HTTPException(status_code=409, detail="Esta persona no está autorizada para recoger al alumno.")
    vigente = _vigente(adulto, momento)
    if not vigente and not sin_conexion:
        raise HTTPException(status_code=409, detail="Esta persona no está autorizada para recoger al alumno.")
    restriccion = services.restriccion_para(db, alumno.id, adulto.documento_hash)
    if restriccion is not None and not sin_conexion:
        _bloquear_por_custodia(db, request, usuario, alumno, restriccion, momento, body.sync_id)
    esperado = _ultimos4(adulto, request.app.state.settings)
    if esperado is not None and body.documento_ultimos4 and body.documento_ultimos4.upper() != esperado \
            and not sin_conexion:
        registrar(db, usuario_id=usuario.id, accion="cedula_no_coincide", entidad="alumno", entidad_id=alumno.id,
                  cambio={"adulto_id": adulto.id}, ip=_ip(request))
        _guardar(db)
        raise HTTPException(status_code=409, detail="La cédula no coincide con la de la persona autorizada. No entregue al alumno.")

    recogida = Recogida(
        alumno_id=alumno.id, adulto_id=adulto.id, no_autorizado=False, registrada_por=usuario.id,
        verificada_por=usuario.id, ocurrida_en=momento, sync_id=body.sync_id, sin_conexion=sin_conexion,
    )
    db.add(recogida)
    _flush(db)
    _guardar_evidencia(db, request, recogida, body.foto)
    alerta = None
    if restriccion is not None:
        # Solo puede llegar aquí desde la cola sin conexión: la entrega ya ocurrió. Se registra el hecho
        # y se alerta a coordinación de inmediato.
        alerta = (f"ALERTA: {restriccion.nombre} tiene una restricción de custodia para este alumno. "
                  "Avise a coordinación ahora.")
        db.add(Incidente(recogida_id=recogida.id, registrado_por=usuario.id, descripcion=(
            f"Entrega registrada sin conexión a {restriccion.nombre}, con restricción de custodia "
            f"({restriccion.respaldo}). Atender de inmediato.")))
    elif not vigente:
        # La entrega ya ocurrió con el padrón guardado en el teléfono, pero la autorización cambió
        # mientras no había red. Se registra igual (es un hecho) y queda un incidente para coordinación.
        alerta = ("La autorización de esta persona cambió mientras el teléfono estaba sin conexión. "
                  "Se registró un incidente para que coordinación lo revise.")
        db.add(Incidente(recogida_id=recogida.id, registrado_por=usuario.id, descripcion=(
            "Recogida registrada sin conexión con una persona cuya autorización no estaba vigente "
            "al sincronizar. Revisar con la familia.")))
    registrar(db, usuario_id=usuario.id, accion="recogida_manual", entidad="recogida", entidad_id=recogida.id,
              cambio={"alumno_id": alumno.id, "adulto_id": adulto.id, "sin_conexion": sin_conexion,
                      "vigente": vigente, "cedula_verificada": bool(esperado and body.documento_ultimos4),
                      "foto": bool(body.foto)}, ip=_ip(request))
    _guardar(db)
    return _recogida_out(recogida, alerta)


# ---------- Persona no autorizada ----------

@api.post("/porteria/recogidas/no-autorizada", status_code=201)
def registrar_no_autorizado(
    body: IncidenteIn,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*PORTERIA)),
):
    """Registra el intento y el incidente en una sola transacción, y devuelve el protocolo a seguir."""
    if body.sync_id:
        existente = db.scalar(select(Recogida).where(Recogida.sync_id == body.sync_id))
        if existente is not None:
            return {"recogida_id": existente.id, "pasos": PASOS_NO_AUTORIZADO}

    alumno = _alumno_activo(db, body.alumno_id)
    momento, sin_conexion = _momento_del_evento(body.ocurrida_en, body.diferido, request)
    recogida = Recogida(
        alumno_id=alumno.id, adulto_id=None, no_autorizado=True, registrada_por=usuario.id,
        verificada_por=usuario.id, ocurrida_en=momento, sync_id=body.sync_id, sin_conexion=sin_conexion,
    )
    db.add(recogida)
    _flush(db)
    incidente = Incidente(
        recogida_id=recogida.id,
        descripcion=body.descripcion.strip(),
        personas_involucradas=body.personas_involucradas,
        acciones_tomadas=body.acciones_tomadas,
        registrado_por=usuario.id,
    )
    db.add(incidente)
    _flush(db)
    registrar(db, usuario_id=usuario.id, accion="incidente_no_autorizado", entidad="incidente",
              entidad_id=incidente.id, cambio={"alumno_id": alumno.id, "recogida_id": recogida.id},
              ip=_ip(request))
    _guardar(db)
    return {"recogida_id": recogida.id, "incidente_id": incidente.id, "pasos": PASOS_NO_AUTORIZADO}


# ---------- Autorizaciones temporales ----------

@api.post("/alumnos/{alumno_id}/temporales", status_code=201)
def autorizar_temporal(
    alumno_id: int,
    body: TemporalIn,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(require_roles(*GESTION)),
):
    alumno = _alumno_activo(db, alumno_id)
    # Se guarda todo en UTC para que la comparación de vigencia sea correcta en cualquier base
    desde = _aware(body.vigente_desde).astimezone(UTC)
    hasta = _aware(body.vigente_hasta).astimezone(UTC)
    if hasta <= desde:
        raise HTTPException(status_code=422, detail="La vigencia final debe ser posterior a la inicial.")

    adulto = AdultoAutorizado(
        alumno_id=alumno.id,
        nombre=body.nombre,
        parentesco=body.parentesco,
        telefono=body.telefono,
        estado="validado",
        temporal=True,
        vigente_desde=desde,
        vigente_hasta=hasta,
        evidencia=f"Canal: {body.canal}. Evidencia: {body.evidencia}. Autorizado por: {body.autorizado_por}.",
        validado_por=usuario.id,
    )
    db.add(adulto)
    _flush(db)
    registrar(db, usuario_id=usuario.id, accion="autorizar_temporal", entidad="adulto_autorizado",
              entidad_id=adulto.id, cambio={"alumno_id": alumno.id, "canal": body.canal,
                                           "vigente_hasta": body.vigente_hasta.isoformat()},
              ip=_ip(request))
    _guardar(db)
    return {"id": adulto.id, "vigente_hasta": body.vigente_hasta.isoformat()}


# ---------- Código de recogida generado por la familia ----------

@publico_codigos.post("/{token}/codigos", response_class=HTMLResponse)
def generar_codigo(
    token: str,
    request: Request,
    alumno_id: int = Form(...),
    adulto_id: int = Form(...),
    db: Session = Depends(get_db),
):
    familia = _familia_del_enlace(request, db, token)
    if familia is None:
        return _error(request, ENLACE_NO_VALIDO, 404)
    alumno = _alumno_de_familia(db, familia, alumno_id)
    adulto = db.get(AdultoAutorizado, adulto_id)
    ahora = _ahora()
    if alumno is None or adulto is None or adulto.alumno_id != alumno.id or not _vigente(adulto, ahora):
        return _error(request, "Esta persona no está autorizada para recoger a este alumno.", 409)

    settings = request.app.state.settings
    # Un solo código vigente por persona y alumno: el nuevo invalida los anteriores
    db.execute(update(CodigoRecogida).where(
        CodigoRecogida.adulto_id == adulto.id,
        CodigoRecogida.alumno_id == alumno.id,
        CodigoRecogida.usado_en.is_(None),
    ).values(usado_en=ahora))

    codigo = security.generate_pickup_code()
    expira = security.pickup_code_expiry(ahora, settings.pickup_code_ttl_minutes)
    db.add(CodigoRecogida(
        adulto_id=adulto.id,
        alumno_id=alumno.id,
        codigo_hash=security.hash_secret(codigo, settings.token_hmac_key),
        expira_en=expira,
    ))
    registrar(db, usuario_id=None, accion="generar_codigo", entidad="adulto_autorizado", entidad_id=adulto.id,
              cambio={"alumno_id": alumno.id}, ip=_ip(request))
    db.commit()
    # QR con el alumno y el código: portería lo escanea y valida sin escribir nada
    qr = Markup(segno.make(f"RECOGIDA:{alumno.codigo_interno}:{codigo}", error="m")
                .svg_inline(scale=6, border=2, omitsize=True, title="Código QR de recogida"))
    return templates.TemplateResponse(request, "familia/codigo.html", {
        "qr": qr,
        "codigo": codigo,
        "adulto": adulto,
        "alumno": alumno,
        "expira": _local(expira),
        "minutos": settings.pickup_code_ttl_minutes,
    })
