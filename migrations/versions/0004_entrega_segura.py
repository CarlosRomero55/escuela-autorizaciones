"""Entrega segura del estudiante: llaves de acceso, solicitudes firmadas, fotos, custodia,
evidencia en portería, reportes de la familia y bitácora encadenada.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ESTADOS_NUEVOS = "estado IN ('por_firmar', 'pendiente', 'validado', 'rechazado')"
ESTADOS_ANTES = "estado IN ('pendiente', 'validado', 'rechazado')"
TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "llaves_acceso",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("familia_id", sa.Integer(), sa.ForeignKey("familias.id"), nullable=False),
        sa.Column("credencial_id", sa.String(400), nullable=False, unique=True),
        sa.Column("llave_publica", sa.Text(), nullable=False),
        sa.Column("contador", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("dispositivo", sa.String(120)),
        sa.Column("registrada_por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("revocada_en", TZ),
        sa.Column("ultimo_uso", TZ),
        sa.Column("creada_en", TZ, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_llaves_acceso_familia_id", "llaves_acceso", ["familia_id"])

    with op.batch_alter_table("adultos_autorizados") as batch:
        batch.drop_constraint("ck_adulto_estado", type_="check")
        batch.create_check_constraint("ck_adulto_estado", ESTADOS_NUEVOS)
        batch.add_column(sa.Column("foto_clave", sa.String(200)))
        batch.add_column(sa.Column("foto_sha256", sa.String(64)))
        batch.add_column(sa.Column("solicitud_hash", sa.String(64)))
        batch.add_column(sa.Column("firmada_en", TZ))
        batch.add_column(sa.Column("firmada_con", sa.Integer()))
        batch.add_column(sa.Column("firma_simulada", sa.Boolean(), server_default=sa.text("false"), nullable=False))
        batch.add_column(sa.Column("motivo_rechazo", sa.String(300)))
        batch.create_foreign_key("fk_adulto_firmada_con", "llaves_acceso", ["firmada_con"], ["id"])

    op.create_table(
        "desafios_llave",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("familia_id", sa.Integer(), sa.ForeignKey("familias.id"), nullable=False),
        sa.Column("proposito", sa.String(20), nullable=False),
        sa.Column("adulto_id", sa.Integer(), sa.ForeignKey("adultos_autorizados.id")),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("expira_en", TZ, nullable=False),
        sa.Column("usado_en", TZ),
    )
    op.create_index("ix_desafios_llave_familia_id", "desafios_llave", ["familia_id"])

    op.create_table(
        "restricciones_custodia",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("alumno_id", sa.Integer(), sa.ForeignKey("alumnos.id"), nullable=False),
        sa.Column("nombre", sa.String(120), nullable=False),
        sa.Column("documento_cifrado", sa.Text()),
        sa.Column("documento_hash", sa.String(64)),
        sa.Column("respaldo", sa.String(300), nullable=False),
        sa.Column("vigente_hasta", sa.Date()),
        sa.Column("registrada_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creada_en", TZ, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_restricciones_custodia_alumno_id", "restricciones_custodia", ["alumno_id"])
    op.create_index("ix_restricciones_custodia_documento_hash", "restricciones_custodia", ["documento_hash"])

    op.create_table(
        "evidencias_entrega",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("recogida_id", sa.Integer(), sa.ForeignKey("recogidas.id"), nullable=False),
        sa.Column("foto_clave", sa.String(200), nullable=False),
        sa.Column("borrar_en", TZ, nullable=False),
        sa.Column("creada_en", TZ, server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_evidencias_entrega_recogida_id", "evidencias_entrega", ["recogida_id"])
    op.create_index("ix_evidencias_entrega_borrar_en", "evidencias_entrega", ["borrar_en"])

    op.create_table(
        "reportes_familia",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("recogida_id", sa.Integer(), sa.ForeignKey("recogidas.id"), nullable=False, unique=True),
        sa.Column("familia_id", sa.Integer(), sa.ForeignKey("familias.id"), nullable=False),
        sa.Column("atendido_por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("atendido_en", TZ),
        sa.Column("nota", sa.String(500)),
        sa.Column("creado_en", TZ, server_default=sa.func.now(), nullable=False),
    )

    # La bitácora es inmutable por trigger (UPDATE/DELETE), pero agregar columnas sí se permite
    op.add_column("bitacora_auditoria", sa.Column("hash_anterior", sa.String(64)))
    op.add_column("bitacora_auditoria", sa.Column("hash", sa.String(64)))


def downgrade() -> None:
    op.drop_column("bitacora_auditoria", "hash")
    op.drop_column("bitacora_auditoria", "hash_anterior")
    op.drop_table("reportes_familia")
    op.drop_table("evidencias_entrega")
    op.drop_table("restricciones_custodia")
    op.drop_table("desafios_llave")
    with op.batch_alter_table("adultos_autorizados") as batch:
        batch.drop_constraint("fk_adulto_firmada_con", type_="foreignkey")
        for col in ("motivo_rechazo", "firma_simulada", "firmada_con", "firmada_en", "solicitud_hash",
                    "foto_sha256", "foto_clave"):
            batch.drop_column(col)
        batch.drop_constraint("ck_adulto_estado", type_="check")
        batch.create_check_constraint("ck_adulto_estado", ESTADOS_ANTES)
    op.drop_table("llaves_acceso")
