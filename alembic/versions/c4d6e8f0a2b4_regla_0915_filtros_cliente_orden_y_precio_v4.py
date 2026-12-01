"""Filtros de cliente/orden específica, regla volumen SKU 0915 y exclusión volumen-producto.

Revision ID: c4d6e8f0a2b4
Revises: a2b4c6d8e0f1
Create Date: 2026-12-01 13:25:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4d6e8f0a2b4"
down_revision: str | Sequence[str] | None = "a2b4c6d8e0f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _add_col_if_missing(
    inspector: sa.Inspector,
    tabla: str,
    nombre: str,
    tipo: sa.types.TypeEngine,
    default_sql: str,
) -> None:
    if not inspector.has_table(tabla):
        return
    existentes = {c["name"] for c in inspector.get_columns(tabla)}
    if nombre not in existentes:
        op.add_column(
            tabla,
            sa.Column(nombre, tipo, nullable=False, server_default=sa.text(default_sql)),
        )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    tablas_reglas = (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "promocion_primera_compra",
        "descuentos_recompra",
        "descuentos_producto",
    )
    for tbl in tablas_reglas:
        _add_col_if_missing(inspector, tbl, "clientes_aplicables", sa.String(), "''")
        _add_col_if_missing(inspector, tbl, "ordenes_aplicables", sa.String(), "''")

    if inspector.has_table("descuentos_producto"):
        existe_0915 = bind.execute(
            sa.text(
                "SELECT 1 FROM descuentos_producto WHERE regla_id = 'PROD_0915_250C_20PCT'"
            )
        ).fetchone()
        if existe_0915 is None:
            bind.execute(
                sa.text(
                    """
                    INSERT INTO descuentos_producto (
                        regla_id, productos, marca, categoria,
                        min_unidades, max_unidades, unidad_medida,
                        tipo_beneficio, porcentaje,
                        monedas_aplicables, listas_aplicables,
                        listas_excluidas, monedas_excluidas,
                        vigencia_desde, vigencia_hasta, activo,
                        requiere_pago_previo, pago_previo_moneda, aplica_a,
                        descripcion, monto_fijo, etiqueta,
                        ventana_pago_tipo, ventana_pago_dias, ventana_dias_tipo,
                        productos_excluidos, segmento_cliente,
                        exige_sin_mora, exige_sin_huerfanos, tope_usd,
                        clientes_aplicables, ordenes_aplicables
                    ) VALUES (
                        'PROD_0915_250C_20PCT', '1067,0915', '*', '*',
                        250, 999999, 'CAJAS',
                        'descuento', 0.20,
                        '*', '*',
                        '', '',
                        '2026-01-01', NULL, true,
                        false, 'cualquiera', 'linea',
                        '20% Volumen Especial por compra de 250+ cajas de SKU 0915 (SINOCO SAE 50)',
                        0, 'Volumen Especial SKU 0915',
                        'no_aplica', 0, 'calendario',
                        '', '*',
                        false, false, 0,
                        '', ''
                    )
                    """
                )
            )

    if inspector.has_table("exclusiones"):
        existe_excl = bind.execute(
            sa.text(
                """
                SELECT 1 FROM exclusiones
                WHERE (regla_tipo_a = 'volumen' AND regla_tipo_b = 'producto')
                   OR (regla_tipo_a = 'producto' AND regla_tipo_b = 'volumen')
                """
            )
        ).fetchone()
        if existe_excl is None:
            bind.execute(
                sa.text(
                    """
                    INSERT INTO exclusiones (regla_tipo_a, regla_tipo_b, activo, modo_resolucion)
                    VALUES ('volumen', 'producto', true, 'mayor_monto')
                    """
                )
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("descuentos_producto"):
        bind.execute(
            sa.text("DELETE FROM descuentos_producto WHERE regla_id = 'PROD_0915_250C_20PCT'")
        )

    if inspector.has_table("exclusiones"):
        bind.execute(
            sa.text(
                """
                DELETE FROM exclusiones
                WHERE (regla_tipo_a = 'volumen' AND regla_tipo_b = 'producto')
                   OR (regla_tipo_a = 'producto' AND regla_tipo_b = 'volumen')
                """
            )
        )

    for tbl in (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "promocion_primera_compra",
        "descuentos_recompra",
        "descuentos_producto",
    ):
        if not inspector.has_table(tbl):
            continue
        cols = {c["name"] for c in inspector.get_columns(tbl)}
        for col in ("ordenes_aplicables", "clientes_aplicables"):
            if col in cols:
                op.drop_column(tbl, col)
