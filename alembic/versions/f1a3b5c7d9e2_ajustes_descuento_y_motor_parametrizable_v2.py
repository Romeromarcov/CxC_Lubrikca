"""Ajustes de descuento por orden y motor de descuentos parametrizable v2.

Revision ID: f1a3b5c7d9e2
Revises: b2d4f6a8c0e2
Create Date: 2026-11-30 11:25:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1a3b5c7d9e2"
down_revision: str | None = "b2d4f6a8c0e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(18, 4)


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

    # 0. Tabla de ajustes / exclusión de descuentos por orden (idempotente)
    if not inspector.has_table("orden_descuentos_ajustes"):
        op.create_table(
            "orden_descuentos_ajustes",
            sa.Column("ajuste_id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("so_id", sa.String, nullable=False, index=True),
            sa.Column("accion", sa.String, nullable=False, index=True),
            sa.Column("descuento_origen", sa.String, nullable=False, server_default=""),
            sa.Column("regla_id", sa.String, nullable=False, server_default=""),
            sa.Column("tipo_valor", sa.String, nullable=False, server_default="porcentaje"),
            sa.Column("porcentaje", sa.Numeric(8, 4), nullable=True),
            sa.Column("monto_usd", MONEY, nullable=True),
            sa.Column("descripcion", sa.Text, nullable=False, server_default=""),
            sa.Column("motivo", sa.Text, nullable=False, server_default=""),
            sa.Column("activo", sa.Boolean, nullable=False, server_default="true", index=True),
            sa.Column("creado_por", sa.String, nullable=False, server_default=""),
            sa.Column("creado_en", sa.DateTime(timezone=False), nullable=False),
            sa.Column("anulado_por", sa.String, nullable=False, server_default=""),
            sa.Column("anulado_en", sa.DateTime(timezone=False), nullable=True),
        )

    # 1. Columnas comunes y específicas de reglas parametrizables
    tablas_reglas_base = (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "promocion_primera_compra",
        "descuentos_recompra",
        "descuentos_producto",
    )
    for tbl in tablas_reglas_base:
        _add_col_if_missing(inspector, tbl, "etiqueta", sa.String(), "''")
        _add_col_if_missing(inspector, tbl, "ventana_dias_tipo", sa.String(), "'calendario'")
        _add_col_if_missing(inspector, tbl, "productos_excluidos", sa.String(), "''")
        _add_col_if_missing(inspector, tbl, "segmento_cliente", sa.String(), "'*'")
        _add_col_if_missing(inspector, tbl, "exige_sin_mora", sa.Boolean(), "false")
        _add_col_if_missing(inspector, tbl, "exige_sin_huerfanos", sa.Boolean(), "false")
        _add_col_if_missing(inspector, tbl, "tope_usd", MONEY, "0")

    for tbl in (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "descuentos_recompra",
        "descuentos_producto",
    ):
        _add_col_if_missing(inspector, tbl, "monto_fijo", MONEY, "0")

    _add_col_if_missing(inspector, "descuentos_pronto_pago", "min_unidades", MONEY, "0")
    _add_col_if_missing(inspector, "descuentos_pronto_pago", "max_unidades", MONEY, "999999")

    _add_col_if_missing(
        inspector, "descuentos_volumen", "ventana_pago_tipo", sa.String(), "'no_aplica'"
    )
    _add_col_if_missing(inspector, "descuentos_volumen", "ventana_pago_dias", sa.Integer(), "0")
    _add_col_if_missing(inspector, "descuentos_volumen", "monedas_aplicables", sa.String(), "'*'")
    _add_col_if_missing(inspector, "descuentos_volumen", "filtro_historial", sa.String(), "'todas'")
    _add_col_if_missing(inspector, "descuentos_volumen", "categorias_descuento", sa.String(), "''")
    _add_col_if_missing(
        inspector, "descuentos_volumen", "modo_desempate", sa.String(), "'mayor_pct'"
    )

    _add_col_if_missing(inspector, "promocion_primera_compra", "ciclo_cliente", sa.String(), "''")
    _add_col_if_missing(
        inspector, "promocion_primera_compra", "modo_escalado", sa.String(), "'fijo'"
    )
    _add_col_if_missing(inspector, "promocion_primera_compra", "tope_unidades_regalo", MONEY, "0")
    _add_col_if_missing(
        inspector, "promocion_primera_compra", "ventana_pago_tipo", sa.String(), "'no_aplica'"
    )
    _add_col_if_missing(
        inspector, "promocion_primera_compra", "ventana_pago_dias", sa.Integer(), "0"
    )
    _add_col_if_missing(
        inspector, "promocion_primera_compra", "monedas_aplicables", sa.String(), "'*'"
    )

    _add_col_if_missing(inspector, "descuentos_recompra", "dias_max_post_pago", sa.Integer(), "0")
    _add_col_if_missing(inspector, "descuentos_recompra", "monedas_aplicables", sa.String(), "'*'")

    _add_col_if_missing(
        inspector, "descuentos_producto", "ventana_pago_tipo", sa.String(), "'no_aplica'"
    )
    _add_col_if_missing(inspector, "descuentos_producto", "ventana_pago_dias", sa.Integer(), "0")

    _add_col_if_missing(
        inspector, "descuentos_diferencial_cambiario", "etiqueta", sa.String(), "''"
    )
    _add_col_if_missing(inspector, "descuentos_diferencial_cambiario", "tope_usd", MONEY, "0")

    _add_col_if_missing(inspector, "exclusiones", "modo_resolucion", sa.String(), "'mayor_monto'")

    # 2. Migración de datos de reglas de negocio acordadas (Subtotal sin IVA calificable)
    if inspector.has_table("descuentos_pronto_pago"):
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET etiqueta = 'Contado',
                    pago_previo_moneda = 'total_neto_iva',
                    ventana_dias_tipo = 'calendario',
                    aplica_a = 'linea'
                WHERE regla_id IN (
                    'PP_GLOBAL_CAJA_08',
                    'PP_GLOBAL_PAILA_06',
                    'PP_GLOBAL_TAMBOR_06',
                    'PP_SINOCO_03',
                    'PP_AE86B6D6'
                )
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET descripcion = '8% Contado USD Global Oil Caja (entrega + 3 días)'
                WHERE regla_id = 'PP_GLOBAL_CAJA_08' AND (descripcion = '' OR descripcion IS NULL)
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET descripcion = '6% Contado USD Global Oil Paila (entrega + 3 días)'
                WHERE regla_id = 'PP_GLOBAL_PAILA_06' AND (descripcion = '' OR descripcion IS NULL)
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET descripcion = '6% Contado USD Global Oil Tambor (entrega + 3 días)'
                WHERE regla_id = 'PP_GLOBAL_TAMBOR_06' AND (descripcion = '' OR descripcion IS NULL)
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET descripcion = '3% Contado USD Sinoco (entrega + 3 días)'
                WHERE regla_id = 'PP_SINOCO_03' AND (descripcion = '' OR descripcion IS NULL)
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET descripcion = '20% Contado VES BCV (entrega + 3 días)'
                WHERE regla_id = 'PP_AE86B6D6'
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_pronto_pago
                SET etiqueta = 'Pronto Pago',
                    pago_previo_moneda = 'total_neto_iva',
                    ventana_dias_tipo = 'calendario',
                    aplica_a = 'linea',
                    descripcion = '15% Pronto Pago VES BCV (vencimiento + 3 días)'
                WHERE regla_id = 'PP_DF33F50E'
                """
            )
        )

    if inspector.has_table("descuentos_volumen"):
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_volumen
                SET unidad_medida = 'PAILAS',
                    etiqueta = 'Volumen por Orden',
                    modo_desempate = 'mayor_pct',
                    aplica_a = 'linea'
                WHERE regla_id IN ('VOL_SINOCO_PAILA_1', 'VOL_SINOCO_PAILA_2', 'VOL_SINOCO_PAILA_3')
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_volumen
                SET min_unidades = 500,
                    max_unidades = 999999,
                    porcentaje = 0.05,
                    categoria = 'COMERCIAL',
                    unidad_medida = 'LITROS',
                    tipo_evaluacion = 'orden',
                    modo_desempate = 'mayor_pct',
                    aplica_a = 'linea',
                    etiqueta = 'Volumen por Litros',
                    descripcion = '5% Volumen Global Oil Comercial (>= 500 L por orden)'
                WHERE regla_id = 'FID_GLOBAL_2500L'
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_volumen
                SET min_unidades = 2000,
                    max_unidades = 999999,
                    porcentaje = 0.12,
                    categoria = '*',
                    unidad_medida = 'LITROS',
                    tipo_evaluacion = 'orden',
                    modo_desempate = 'mayor_pct',
                    aplica_a = 'linea',
                    etiqueta = 'Volumen por Litros',
                    descripcion = '12% Volumen Sinoco Comercial e Industrial (>= 2,000 L por orden)'
                WHERE regla_id = 'FID_SINOCO_5000L'
                """
            )
        )

    if inspector.has_table("promocion_primera_compra"):
        bind.execute(
            sa.text(
                """
                UPDATE promocion_primera_compra
                SET solo_primera_compra = true,
                    ciclo_cliente = 'solo_primera',
                    etiqueta = 'Obsequio Primera Compra'
                WHERE regla_id IN ('PROMO_NUEVO_GLOBAL', 'PROMO_12_MAS_1')
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE promocion_primera_compra
                SET solo_primera_compra = true,
                    ciclo_cliente = 'solo_primera',
                    categorias_aplica = 'COMERCIAL',
                    categorias_descuento = 'COMERCIAL',
                    aplica_a = 'linea',
                    etiqueta = 'Primera Compra Comercial'
                WHERE regla_id = 'PRIMERA_COMPRA_COMERCIAL_2PCT'
                """
            )
        )

    if inspector.has_table("descuentos_recompra"):
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_recompra
                SET requiere_pago_previo = false,
                    categoria = 'COMERCIAL',
                    aplica_a = 'linea',
                    ventana_pago_tipo = 'vencimiento',
                    ventana_pago_dias = 3,
                    ventana_dias_tipo = 'calendario',
                    dias_max_post_pago = 3,
                    etiqueta = 'Recompra'
                WHERE regla_id IN ('REC_GLOBAL_TRAMO1', 'REC_GLOBAL_TRAMO2')
                """
            )
        )
    if inspector.has_table("reglas_recurrencia"):
        bind.execute(sa.text("UPDATE reglas_recurrencia SET activo = false"))

    if inspector.has_table("descuentos_diferencial_cambiario"):
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_diferencial_cambiario
                SET activo = false
                WHERE regla_id = 'DIF_55198D0A'
                   OR tipo_diferencial = 'candidato_cierre_factura'
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE descuentos_diferencial_cambiario
                SET etiqueta = 'Diferencial Cambiario'
                WHERE activo = true AND (etiqueta = '' OR etiqueta IS NULL)
                """
            )
        )

    if inspector.has_table("exclusiones"):
        bind.execute(
            sa.text(
                """
                UPDATE exclusiones
                SET modo_resolucion = CASE
                    WHEN regla_tipo_a IN ('volumen') AND regla_tipo_b IN ('recompra', 'recurrencia')
                        THEN 'gana_a'
                    WHEN regla_tipo_a IN ('recompra', 'recurrencia') AND regla_tipo_b IN ('volumen')
                        THEN 'gana_b'
                    ELSE 'mayor_monto'
                END
                WHERE (regla_tipo_a IN ('volumen') AND regla_tipo_b IN ('recompra', 'recurrencia'))
                   OR (regla_tipo_a IN ('recompra', 'recurrencia') AND regla_tipo_b IN ('volumen'))
                """
            )
        )
        bind.execute(
            sa.text(
                """
                UPDATE exclusiones
                SET modo_resolucion = 'reevaluar_usd'
                WHERE (
                    regla_tipo_a = 'contado_ves'
                    AND regla_tipo_b IN ('bcv_completo', 'diferencial', 'diferencial_cambiario')
                ) OR (
                    regla_tipo_b = 'contado_ves'
                    AND regla_tipo_a IN ('bcv_completo', 'diferencial', 'diferencial_cambiario')
                )
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    def _drop_if_exists(tabla: str, col: str) -> None:
        if not inspector.has_table(tabla):
            return
        cols = {c["name"] for c in inspector.get_columns(tabla)}
        if col in cols:
            op.drop_column(tabla, col)

    _drop_if_exists("exclusiones", "modo_resolucion")
    _drop_if_exists("descuentos_diferencial_cambiario", "tope_usd")
    _drop_if_exists("descuentos_diferencial_cambiario", "etiqueta")
    for col in ("ventana_pago_tipo", "ventana_pago_dias"):
        _drop_if_exists("descuentos_producto", col)
    for col in ("dias_max_post_pago", "monedas_aplicables"):
        _drop_if_exists("descuentos_recompra", col)
    for col in (
        "ciclo_cliente",
        "modo_escalado",
        "tope_unidades_regalo",
        "ventana_pago_tipo",
        "ventana_pago_dias",
        "monedas_aplicables",
    ):
        _drop_if_exists("promocion_primera_compra", col)
    for col in (
        "ventana_pago_tipo",
        "ventana_pago_dias",
        "monedas_aplicables",
        "filtro_historial",
        "categorias_descuento",
        "modo_desempate",
    ):
        _drop_if_exists("descuentos_volumen", col)
    for col in ("min_unidades", "max_unidades"):
        _drop_if_exists("descuentos_pronto_pago", col)
    for tbl in (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "descuentos_recompra",
        "descuentos_producto",
    ):
        _drop_if_exists(tbl, "monto_fijo")
    for tbl in (
        "descuentos_pronto_pago",
        "descuentos_volumen",
        "promocion_primera_compra",
        "descuentos_recompra",
        "descuentos_producto",
    ):
        for col in (
            "etiqueta",
            "ventana_dias_tipo",
            "productos_excluidos",
            "segmento_cliente",
            "exige_sin_mora",
            "exige_sin_huerfanos",
            "tope_usd",
        ):
            _drop_if_exists(tbl, col)
