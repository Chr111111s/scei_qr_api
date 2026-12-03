"""restrict the application role to DML on application tables

Revision ID: 0005_app_role_grants
Revises: 0004_uso_idempotency
Create Date: 2026-12-03

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_app_role_grants"
down_revision: str | None = "0004_uso_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # En desarrollo puede no existir el rol scei_app; en producción lo crea
    # db/init/01-roles.sh antes de ejecutar las migraciones.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scei_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON TABLE "Usuario", "Equipo", "Uso", "Incidencia"
                    TO scei_app;
                GRANT USAGE, SELECT
                    ON ALL SEQUENCES IN SCHEMA public
                    TO scei_app;
                REVOKE ALL ON TABLE alembic_version FROM scei_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scei_app') THEN
                REVOKE ALL
                    ON TABLE "Usuario", "Equipo", "Uso", "Incidencia"
                    FROM scei_app;
                REVOKE ALL
                    ON ALL SEQUENCES IN SCHEMA public
                    FROM scei_app;
            END IF;
        END
        $$;
        """
    )
