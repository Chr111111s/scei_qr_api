"""add IncidenciaCambio (state history)

Revision ID: 0007_incidencia_cambios
Revises: 0006_incidencia_tipo
Create Date: 2026-12-01

"""
from collections.abc import Sequence

from alembic import op

revision: str = "0007_incidencia_cambios"
down_revision: str | None = "0006_incidencia_tipo"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE "IncidenciaCambio" (
            "id" SERIAL NOT NULL,
            "incidenciaId" INTEGER NOT NULL,
            "estadoAnterior" "EstadoIncidencia",
            "estadoNuevo" "EstadoIncidencia" NOT NULL,
            "usuarioId" INTEGER,
            "creadoEn" TIMESTAMP(3) NOT NULL,
            CONSTRAINT "IncidenciaCambio_pkey" PRIMARY KEY ("id"),
            CONSTRAINT "IncidenciaCambio_incidenciaId_fkey" FOREIGN KEY ("incidenciaId")
                REFERENCES "Incidencia"("id") ON DELETE CASCADE ON UPDATE CASCADE,
            CONSTRAINT "IncidenciaCambio_usuarioId_fkey" FOREIGN KEY ("usuarioId")
                REFERENCES "Usuario"("id") ON DELETE SET NULL ON UPDATE CASCADE
        )
        """
    )
    op.execute(
        'CREATE INDEX "IncidenciaCambio_incidenciaId_idx" ON "IncidenciaCambio"("incidenciaId")'
    )
    # De los reportes existentes solo se conoce su creación: los cambios posteriores no se
    # guardaron y no se inventan.
    op.execute(
        """
        INSERT INTO "IncidenciaCambio"
            ("incidenciaId", "estadoAnterior", "estadoNuevo", "usuarioId", "creadoEn")
        SELECT "id", NULL, 'PENDIENTE', "reportadaPorId", "creadaEn"
        FROM "Incidencia" ORDER BY "id"
        """
    )


def downgrade() -> None:
    op.execute('DROP TABLE "IncidenciaCambio"')
