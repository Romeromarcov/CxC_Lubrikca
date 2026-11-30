"""Parametriza Recompra para Clientes Comerciales (incluyendo pailas) y cascada por defecto.

Revision ID: a2b4c6d8e0f1
Revises: f1a3b5c7d9e2
Create Date: 2026-11-30 14:33:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a2b4c6d8e0f1"
down_revision: str | Sequence[str] | None = "f1a3b5c7d9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)

    if insp.has_table("descuentos_recompra"):
        op.execute(
            sa.text(
                """
                UPDATE descuentos_recompra
                SET segmento_cliente = 'comercial',
                    categoria = '*',
                    aplica_a = 'linea',
                    descripcion = CASE
                        WHEN regla_id = 'REC_GLOBAL_TRAMO1'
                            THEN '3% Recompra Clientes Comerciales (2-4 unid., incluye pailas)'
                        WHEN regla_id = 'REC_GLOBAL_TRAMO2'
                            THEN '5% Recompra Clientes Comerciales (5+ unid., incluye pailas)'
                        ELSE descripcion
                    END
                WHERE regla_id IN ('REC_GLOBAL_TRAMO1', 'REC_GLOBAL_TRAMO2')
                """
            )
        )

    if insp.has_table("app_settings"):
        dialect = bind.dialect.name
        if dialect == "postgresql":
            op.execute(
                sa.text(
                    """
                    INSERT INTO app_settings (key, value)
                    VALUES ('modo_acumulacion_descuentos', 'cascada')
                    ON CONFLICT (key) DO UPDATE SET value = 'cascada'
                    """
                )
            )
        else:
            op.execute(
                sa.text(
                    """
                    INSERT OR REPLACE INTO app_settings (key, value)
                    VALUES ('modo_acumulacion_descuentos', 'cascada')
                    """
                )
            )


def downgrade() -> None:
    pass
