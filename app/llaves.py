"""Llaves de acceso (passkeys, WebAuthn) de las familias y firma de solicitudes.

Firma de la transacción: el desafío que firma el celular no es un número al azar sin más,
sino SHA-256(nonce || huella de la solicitud). La huella resume los datos exactos de la
solicitud (quién, qué alumno, qué días, qué foto). Al verificar, la huella se vuelve a
calcular con lo que hay en la base: si algo cambió, el desafío ya no coincide y la firma
se rechaza. Lo mismo hace la escuela antes de aprobar.

Se exige verificación del usuario (huella, cara o PIN del celular): no basta con tener
el celular en la mano.
"""

import hashlib
import json
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.models import AdultoAutorizado, DesafioLlave, Familia, LlaveAcceso
from app.sesiones import describir_navegador
from app.tiempo import a_utc, ahora, aware

NOMBRE_RP = "Escuela demo"
VIGENCIA_DESAFIO = timedelta(minutes=5)


class FirmaInvalida(Exception):
    pass


def origen_y_rp(request: Request, url_publica: str) -> tuple[str, str]:
    """Origen esperado y dominio de la llave. En producción vienen de la configuración, no de la
    petición, para no confiar en encabezados que el cliente puede cambiar."""
    base = url_publica or str(request.base_url)
    partes = urlsplit(base)
    return f"{partes.scheme}://{partes.netloc}", partes.hostname or "localhost"


def huella_solicitud(adulto: AdultoAutorizado) -> str:
    """Resumen de los datos que el representante aprueba. Cualquier cambio da otra huella."""
    def fecha(dt):
        return a_utc(dt).isoformat(timespec="seconds") if dt else None

    datos = {
        "id": adulto.id, "alumno": adulto.alumno_id, "familia": adulto.familia_id,
        "nombre": adulto.nombre, "parentesco": adulto.parentesco, "telefono": adulto.telefono,
        "documento": adulto.documento_hash, "foto": adulto.foto_sha256, "temporal": adulto.temporal,
        "desde": fecha(adulto.vigente_desde), "hasta": fecha(adulto.vigente_hasta),
    }
    return hashlib.sha256(json.dumps(datos, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _desafio_firma(nonce: str, huella: str) -> bytes:
    return hashlib.sha256(base64url_to_bytes(nonce) + bytes.fromhex(huella)).digest()


def _id_usuario(familia: Familia, clave_hmac: str) -> bytes:
    # Identificador opaco: no revela el id interno de la familia
    return hashlib.sha256(f"{clave_hmac}:familia:{familia.id}".encode()).digest()[:16]


def llaves_de(db: Session, familia_id: int) -> list[LlaveAcceso]:
    return list(db.scalars(select(LlaveAcceso).where(
        LlaveAcceso.familia_id == familia_id, LlaveAcceso.revocada_en.is_(None))).all())


def _nuevo_desafio(db: Session, familia_id: int, proposito: str, adulto_id: int | None = None) -> DesafioLlave:
    d = DesafioLlave(familia_id=familia_id, proposito=proposito, adulto_id=adulto_id,
                     nonce=bytes_to_base64url(secrets.token_bytes(32)), expira_en=ahora() + VIGENCIA_DESAFIO)
    db.add(d)
    db.flush()
    return d


def _tomar_desafio(db: Session, familia_id: int, proposito: str, adulto_id: int | None = None) -> DesafioLlave:
    d = db.scalar(select(DesafioLlave).where(
        DesafioLlave.familia_id == familia_id, DesafioLlave.proposito == proposito,
        DesafioLlave.adulto_id == adulto_id if adulto_id is not None else DesafioLlave.adulto_id.is_(None),
        DesafioLlave.usado_en.is_(None)).order_by(DesafioLlave.id.desc()).limit(1))
    if d is None or aware(d.expira_en) <= ahora():
        raise FirmaInvalida("La solicitud de la llave venció. Inténtelo de nuevo.")
    d.usado_en = ahora()  # un solo uso, salga bien o mal
    return d


# ---------- Registrar la llave del celular ----------

def opciones_registro(db: Session, familia: Familia, rp_id: str, clave_hmac: str) -> str:
    d = _nuevo_desafio(db, familia.id, "registrar")
    opciones = generate_registration_options(
        rp_id=rp_id, rp_name=NOMBRE_RP, user_id=_id_usuario(familia, clave_hmac),
        user_name=familia.nombre_familia, user_display_name=familia.nombre_familia,
        challenge=base64url_to_bytes(d.nonce),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k.credencial_id))
                             for k in llaves_de(db, familia.id)],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED),
    )
    return options_to_json(opciones)


def registrar(db: Session, familia: Familia, credencial: dict, origen: str, rp_id: str,
              dispositivo: str | None) -> LlaveAcceso:
    d = _tomar_desafio(db, familia.id, "registrar")
    try:
        v = verify_registration_response(
            credential=credencial, expected_challenge=base64url_to_bytes(d.nonce), expected_origin=origen,
            expected_rp_id=rp_id, require_user_verification=True)
    except Exception as e:  # la librería lanza varios tipos según el error
        raise FirmaInvalida("El celular no pudo registrar la llave.") from e
    llave = LlaveAcceso(familia_id=familia.id, credencial_id=bytes_to_base64url(v.credential_id),
                        llave_publica=bytes_to_base64url(v.credential_public_key), contador=v.sign_count,
                        dispositivo=describir_navegador(dispositivo)[:120] if dispositivo else None)
    db.add(llave)
    db.flush()
    return llave


# ---------- Firmar una solicitud concreta ----------

def opciones_firma(db: Session, familia: Familia, adulto: AdultoAutorizado, rp_id: str) -> str:
    llaves = llaves_de(db, familia.id)
    if not llaves:
        raise FirmaInvalida("Primero registre la llave de acceso de este celular.")
    d = _nuevo_desafio(db, familia.id, "firmar", adulto.id)
    opciones = generate_authentication_options(
        rp_id=rp_id, challenge=_desafio_firma(d.nonce, huella_solicitud(adulto)),
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(k.credencial_id)) for k in llaves],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return options_to_json(opciones)


def firmar(db: Session, familia: Familia, adulto: AdultoAutorizado, credencial: dict, origen: str,
           rp_id: str) -> LlaveAcceso:
    d = _tomar_desafio(db, familia.id, "firmar", adulto.id)
    llave = db.scalar(select(LlaveAcceso).where(
        LlaveAcceso.credencial_id == credencial.get("rawId", credencial.get("id")),
        LlaveAcceso.familia_id == familia.id, LlaveAcceso.revocada_en.is_(None)))
    if llave is None:
        raise FirmaInvalida("Esta llave no pertenece a su familia.")
    huella = huella_solicitud(adulto)  # recalculada con lo que hay hoy en la base
    try:
        v = verify_authentication_response(
            credential=credencial, expected_challenge=_desafio_firma(d.nonce, huella), expected_rp_id=rp_id,
            expected_origin=origen, credential_public_key=base64url_to_bytes(llave.llave_publica),
            credential_current_sign_count=llave.contador, require_user_verification=True)
    except Exception as e:
        raise FirmaInvalida("La firma no es válida o la solicitud cambió.") from e
    llave.contador = v.new_sign_count
    llave.ultimo_uso = ahora()
    adulto.solicitud_hash = huella
    adulto.firmada_en = ahora()
    adulto.firmada_con = llave.id
    adulto.estado = "pendiente"
    return llave


def firma_vigente(adulto: AdultoAutorizado) -> bool:
    """La escuela solo aprueba si los datos siguen siendo exactamente los firmados."""
    return bool(adulto.solicitud_hash) and adulto.solicitud_hash == huella_solicitud(adulto)
