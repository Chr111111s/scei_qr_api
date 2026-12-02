"""add IncidenciaNota (notes after closing)

Revision ID: 0008_incidencia_notas
Revises: 0007_incidencia_cambios
Create Date: 2026-12-02

"""
from collections.abc import Sequence

from alembic import op

revision: str = "0008_incidencia_notas"
down_revision: str | None = "0007_incidencia_cambios"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # HU-ST-06: la solución no se edita; lo que se agregue después queda como nota.
    op.execute(
        """
        CREATE TABLE "IncidenciaNota" (
            "id" SERIAL NOT NULL,
            "incidenciaId" INTEGER NOT NULL,
            "autorId" INTEGER,
            "texto" TEXT NOT NULL,
            "idempotencyKey" TEXT,
            "creadaEn" TIMESTAMP(3) NOT NULL,
            CONSTRAINT "IncidenciaNota_pkey" PRIMARY KEY ("id"),
            CONSTRAINT "IncidenciaNota_incidenciaId_fkey" FOREIGN KEY ("incidenciaId")
                REFERENCES "Incidencia"("id") ON DELETE CASCADE ON UPDATE CASCADE,
            CONSTRAINT "IncidenciaNota_autorId_fkey" FOREIGN KEY ("autorId")
                REFERENCES "Usuario"("id") ON DELETE SET NULL ON UPDATE CASCADE
        )
        """
    )
    op.execute('CREATE INDEX "IncidenciaNota_incidenciaId_idx" ON "IncidenciaNota"("incidenciaId")')
    op.execute(
        """
        CREATE UNIQUE INDEX "IncidenciaNota_incidenciaId_autorId_idempotencyKey_key"
        ON "IncidenciaNota"("incidenciaId", "autorId", "idempotencyKey")
        WHERE "idempotencyKey" IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute('DROP TABLE "IncidenciaNota"')
