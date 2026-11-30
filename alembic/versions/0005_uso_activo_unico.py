"""one ACTIVO Uso per alumno and per equipo

Revision ID: 0005_uso_activo_unico
Revises: 0004_uso_idempotency
Create Date: 2026-11-29

"""
from collections.abc import Sequence

from alembic import op

revision: str = "0005_uso_activo_unico"
down_revision: str | None = "0004_uso_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _finalizar_duplicados(columna: str) -> None:
    """Conserva el uso ACTIVO más antiguo y finaliza los demás (no borra registros)."""
    op.execute(
        f"""
        UPDATE "Uso" SET "estado" = 'FINALIZADO', "fin" = timezone('utc', now())
        WHERE "id" IN (
            SELECT "id" FROM (
                SELECT "id", row_number() OVER (
                    PARTITION BY "{columna}" ORDER BY "inicio", "id"
                ) AS posicion
                FROM "Uso" WHERE "estado" = 'ACTIVO'
            ) AS activos
            WHERE posicion > 1
        )
        """
    )


def upgrade() -> None:
    _finalizar_duplicados("alumnoId")
    _finalizar_duplicados("equipoId")
    op.execute(
        'CREATE UNIQUE INDEX "Uso_alumnoId_activo_key" '
        "ON \"Uso\"(\"alumnoId\") WHERE \"estado\" = 'ACTIVO'"
    )
    op.execute(
        'CREATE UNIQUE INDEX "Uso_equipoId_activo_key" '
        "ON \"Uso\"(\"equipoId\") WHERE \"estado\" = 'ACTIVO'"
    )


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS "Uso_equipoId_activo_key"')
    op.execute('DROP INDEX IF EXISTS "Uso_alumnoId_activo_key"')
