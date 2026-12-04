"""add Usuario.sesionVersion (revoke tokens on logout)

Revision ID: 0009_usuario_sesion_version
Revises: 0008_incidencia_notas
Create Date: 2026-12-03

"""
from collections.abc import Sequence

from alembic import op

revision: str = "0009_usuario_sesion_version"
down_revision: str | None = "0008_incidencia_notas"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # HU-GEN-02: cerrar sesión incrementa la versión e invalida los tokens anteriores.
    op.execute(
        'ALTER TABLE "Usuario" ADD COLUMN "sesionVersion" INTEGER NOT NULL DEFAULT 0'
    )


def downgrade() -> None:
    op.execute('ALTER TABLE "Usuario" DROP COLUMN "sesionVersion"')
