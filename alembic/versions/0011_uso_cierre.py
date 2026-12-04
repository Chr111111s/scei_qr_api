"""record how each Uso ended and close the ones left open

Revision ID: 0011_uso_cierre
Revises: 0010_incidencia_cambio_motivo
Create Date: 2026-12-04

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_uso_cierre"
down_revision: str | None = "0010_incidencia_cambio_motivo"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Igual que USO_MAX_HORAS por defecto: los usos ya olvidados se cierran con esa duración.
HORAS_MAXIMAS = 4


def upgrade() -> None:
    # HU-AL-04: quién terminó el uso; nulo mientras sigue activo.
    op.execute(
        """
        ALTER TABLE "Uso"
            ADD COLUMN "cierre" TEXT,
            ADD COLUMN "cerradoPorId" INTEGER,
            ADD CONSTRAINT "Uso_cierre_check"
                CHECK ("cierre" IN ('ALUMNO', 'ADMIN', 'AUTOMATICO')),
            ADD CONSTRAINT "Uso_cerradoPorId_fkey" FOREIGN KEY ("cerradoPorId")
                REFERENCES "Usuario"("id") ON DELETE SET NULL ON UPDATE CASCADE
        """
    )
    # Hasta ahora solo el alumno podía finalizar.
    op.execute(
        """
        UPDATE "Uso" SET "cierre" = 'ALUMNO', "cerradoPorId" = "alumnoId"
        WHERE "estado" = 'FINALIZADO'
        """
    )
    # Los que quedaron abiertos de más: terminan al cumplir el máximo, no hoy.
    op.execute(
        f"""
        UPDATE "Uso"
        SET "estado" = 'FINALIZADO',
            "fin" = "inicio" + interval '{HORAS_MAXIMAS} hours',
            "cierre" = 'AUTOMATICO'
        WHERE "estado" = 'ACTIVO'
          AND "inicio" <= (now() AT TIME ZONE 'utc') - interval '{HORAS_MAXIMAS} hours'
        """
    )


def downgrade() -> None:
    # Los usos cerrados siguen finalizados: no se sabe si el alumno seguía en el equipo.
    op.execute(
        """
        ALTER TABLE "Uso"
            DROP CONSTRAINT "Uso_cerradoPorId_fkey",
            DROP CONSTRAINT "Uso_cierre_check",
            DROP COLUMN "cerradoPorId",
            DROP COLUMN "cierre"
        """
    )
