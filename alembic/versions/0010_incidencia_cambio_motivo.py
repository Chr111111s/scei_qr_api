"""add IncidenciaCambio.motivo and release incidents of inactive technicians

Revision ID: 0010_incidencia_cambio_motivo
Revises: 0009_usuario_sesion_version
Create Date: 2026-12-03

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_incidencia_cambio_motivo"
down_revision: str | None = "0009_usuario_sesion_version"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MOTIVO_EXISTENTES = "Técnico dado de baja"


def upgrade() -> None:
    # HU-AD-03: por qué cambió el estado cuando no lo decidió quien lo atiende.
    op.execute('ALTER TABLE "IncidenciaCambio" ADD COLUMN "motivo" TEXT')
    # Las que ya estaban atoradas: en atención con un técnico inactivo, que ya no es de
    # soporte o sin técnico. Vuelven a Pendiente para que otro las tome.
    op.execute(
        f"""
        WITH liberadas AS (
            UPDATE "Incidencia" AS i
            SET "estado" = 'PENDIENTE',
                "atendidaPorId" = NULL,
                "actualizadaEn" = date_trunc('milliseconds', now() AT TIME ZONE 'utc')
            WHERE i."estado" = 'EN_ATENCION'
              AND NOT EXISTS (
                  SELECT 1 FROM "Usuario" AS u
                  WHERE u."id" = i."atendidaPorId" AND u."activo" AND u."rol" = 'SOPORTE'
              )
            RETURNING i."id", i."actualizadaEn"
        )
        INSERT INTO "IncidenciaCambio"
            ("incidenciaId", "estadoAnterior", "estadoNuevo", "usuarioId", "creadoEn", "motivo")
        SELECT "id", 'EN_ATENCION', 'PENDIENTE', NULL, "actualizadaEn", '{MOTIVO_EXISTENTES}'
        FROM liberadas
        """
    )


def downgrade() -> None:
    # Las incidencias liberadas siguen pendientes: no se sabe a quién se le podrían devolver.
    op.execute('ALTER TABLE "IncidenciaCambio" DROP COLUMN "motivo"')
