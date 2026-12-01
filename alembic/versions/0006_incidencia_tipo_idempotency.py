"""add tipo and idempotencyKey to Incidencia

Revision ID: 0006_incidencia_tipo
Revises: 0005_uso_activo_unico
Create Date: 2026-11-30

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_incidencia_tipo"
down_revision: str | None = "0005_uso_activo_unico"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE TYPE \"TipoIncidencia\" AS ENUM "
        "('HARDWARE', 'SOFTWARE', 'RED', 'PERIFERICOS', 'OTRO')"
    )
    # Los reportes existentes no tenían tipo: quedan como OTRO.
    op.execute(
        'ALTER TABLE "Incidencia" '
        "ADD COLUMN \"tipo\" \"TipoIncidencia\" NOT NULL DEFAULT 'OTRO'"
    )
    op.add_column("Incidencia", sa.Column("idempotencyKey", sa.Text(), nullable=True))
    op.execute(
        'CREATE UNIQUE INDEX "Incidencia_reportadaPorId_idempotencyKey_key" '
        'ON "Incidencia"("reportadaPorId", "idempotencyKey") '
        'WHERE "idempotencyKey" IS NOT NULL'
    )


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS "Incidencia_reportadaPorId_idempotencyKey_key"')
    op.drop_column("Incidencia", "idempotencyKey")
    op.drop_column("Incidencia", "tipo")
    op.execute('DROP TYPE "TipoIncidencia"')
