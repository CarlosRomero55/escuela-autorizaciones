"""Bitácora de auditoría: inmutable (trigger en PostgreSQL) y encadenada con huellas SHA-256.

Cada registro guarda la huella del anterior y la suya propia, calculada sobre sus campos.
Si alguien con acceso directo a la base cambia o borra un registro, la cadena deja de
cuadrar desde ese punto y `verificar_cadena` lo señala.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import BitacoraAuditoria
from app.tiempo import a_utc, ahora

# Número fijo para el candado de PostgreSQL que ordena las escrituras de la cadena
_CANDADO_CADENA = 734_0001


def _huella(anterior: str | None, b: BitacoraAuditoria) -> str:
    campos = [anterior, b.usuario_id, b.rol, b.accion, b.entidad, b.entidad_id, b.cambio, b.motivo, b.ip,
              a_utc(b.creada_en).isoformat(timespec="microseconds")]
    return hashlib.sha256(json.dumps(campos, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def registrar(
    db: Session,
    *,
    usuario_id: int | None,
    accion: str,
    entidad: str,
    entidad_id: int | None = None,
    cambio: dict[str, Any] | None = None,
    ip: str | None = None,
    rol: str | None = None,
    motivo: str | None = None,
) -> None:
    """Agrega una entrada a la bitácora dentro de la misma transacción de la acción auditada.

    Así, si la acción falla, tampoco queda registrada como realizada. Nunca se guardan
    documentos, teléfonos ni correos en `cambio`.
    """
    if db.get_bind().dialect.name == "postgresql":
        # Dos transacciones a la vez no pueden tomar el mismo "anterior": se ordenan con este candado,
        # que se libera solo al terminar la transacción.
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CANDADO_CADENA})
    anterior = db.scalar(select(BitacoraAuditoria.hash).where(BitacoraAuditoria.hash.is_not(None))
                         .order_by(BitacoraAuditoria.id.desc()).limit(1))
    entrada = BitacoraAuditoria(
        usuario_id=usuario_id,
        rol=rol,
        accion=accion,
        entidad=entidad,
        entidad_id=entidad_id,
        cambio=json.dumps(cambio, ensure_ascii=False, default=str) if cambio is not None else None,
        motivo=motivo,
        ip=ip,
        creada_en=ahora(),
    )
    entrada.hash_anterior = anterior
    entrada.hash = _huella(anterior, entrada)
    db.add(entrada)
    # Se escribe ya, para que la siguiente entrada de esta misma transacción la encuentre como "anterior"
    db.flush()


@dataclass
class ResultadoCadena:
    integra: bool
    revisados: int
    primer_error_id: int | None = None


def verificar_cadena(db: Session) -> ResultadoCadena:
    """Recorre la bitácora en orden y recalcula cada huella. Los registros anteriores al
    encadenado (sin huella) se omiten."""
    anterior: str | None = None
    revisados = 0
    for b in db.scalars(select(BitacoraAuditoria).where(BitacoraAuditoria.hash.is_not(None))
                        .order_by(BitacoraAuditoria.id)).yield_per(500):
        if revisados and b.hash_anterior != anterior:
            return ResultadoCadena(False, revisados, b.id)  # falta o sobra un registro antes de este
        if _huella(b.hash_anterior, b) != b.hash:
            return ResultadoCadena(False, revisados, b.id)  # este registro fue modificado
        anterior = b.hash
        revisados += 1
    return ResultadoCadena(True, revisados)
