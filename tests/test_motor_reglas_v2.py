"""Pruebas integrales de las reglas v2 del motor de descuentos, formulario parametrizable,
exclusión individual por vendedor y migración Alembic e1f4a6b8c0d2.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient

from cxc.ajustes_descuentos.servicio import aplicar_ajustes_a_descuentos_orden
from cxc.config import EngineConfig
from cxc.db.schema import metadata
from cxc.engine.discounts import calcular_factura
from cxc.models import (
    DescuentoAplicado,
    DescuentoProntoPago,
    DescuentoRecompra,
    DescuentoVolumen,
    MetodoPago,
    Moneda,
    PromocionPrimeraCompra,
    TipoDescuento,
    TipoTasa,
    Vinculacion,
)
from cxc.web.app import app

from . import builders as b
from .reglas_helpers import LISTA_USD, inputs, precios_ambas_listas, resolver

CFG_IVA = EngineConfig(cash_window_business_days=3, iva_rate=Decimal("0.16"))


def _abono_usd(
    so_id: str,
    monto: str,
    fecha: datetime = datetime(2026, 9, 6, 12, 0),
    pago_id: str = "PG1",
    vinc_id: str = "V1",
) -> tuple[Vinculacion, MetodoPago]:
    vinc = b.vinculacion(
        vinc_id=vinc_id,
        pago_id=pago_id,
        so_id=so_id,
        monto_aplicado=monto,
        hora=fecha,
        moneda_abono=Moneda.USD,
        tipo_tasa_abono=TipoTasa.N_A,
    )
    met = b.metodo("M_USD", moneda=Moneda.USD, tipo_tasa=TipoTasa.N_A)
    return vinc, met


def test_contado_exige_100_por_ciento_neto_mas_iva_y_no_proyecta_parcial() -> None:
    """Regla Contado 8% USD con pago_previo_moneda='total_neto_iva':
    - Pago parcial ($500 sobre base $1,000) -> $0 real, pero proyecta $80 en teórico.
    - Pago total neto + IVA ($920 * 1.16 = $1,067.20) en entrega+3d -> confirma $80 (8%).
    - Con retención IVA 75% (factor 1.04 -> $920 * 1.04 = $956.80) -> confirma $80 (8%).
    """
    orden = b.orden(
        "SO_CONT_1",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        monto_total="1000",
    )
    linea = b.linea(
        "L1",
        so_id="SO_CONT_1",
        producto="1060",
        marca="GLOBAL OIL",
        categoria="CAJA",
        presentacion_odoo="CAJA",
        cantidad="10",
        precio="100",
    )
    pr = resolver(precios_ambas_listas("1060", ves="130", usd="100"))
    regla_contado = DescuentoProntoPago(
        regla_id="PP_GLOBAL_CAJA_08",
        marca="GLOBAL OIL",
        categoria="CAJA",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.08"),
        vigencia_desde=date(2026, 1, 1),
        etiqueta="Contado",
        requiere_pago_previo=True,
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
        monedas_aplicables="USD",
    )

    # 1) Pago parcial: NO otorga contado real, sí proyecta en teórico mientras ventana sigue abierta
    inp_parcial = inputs(
        orden=orden,
        lineas=[linea],
        abonos=[_abono_usd("SO_CONT_1", "500", datetime(2026, 9, 6, 10, 0))],
        descuentos=[regla_contado],
        price_resolver=pr,
        engine_config=CFG_IVA,
        fecha_calculo=date(2026, 9, 6),
    )
    bf_parcial = calcular_factura(inp_parcial)
    assert bf_parcial.total_descuentos == Decimal("0.00")
    assert not any(d.origen == "contado" for d in bf_parcial.descuentos_detalle)
    assert bf_parcial.descuentos_teorico_usd == Decimal("80.00")

    # 2) Pago 100% neto + IVA ($920 * 1.16 = $1,067.20) dentro de entrega + 3d: confirma Contado
    inp_total = inputs(
        orden=orden,
        lineas=[linea],
        abonos=[_abono_usd("SO_CONT_1", "1067.20", datetime(2026, 9, 7, 15, 0))],
        descuentos=[regla_contado],
        price_resolver=pr,
        engine_config=CFG_IVA,
        fecha_calculo=date(2026, 9, 7),
    )
    bf_total = calcular_factura(inp_total)
    assert bf_total.total_descuentos == Decimal("80.00")
    assert any("Contado (confirmado)" in d.descripcion for d in bf_total.descuentos_detalle)

    # 3) Con retención IVA del 75% (factor_iva = 1 + 0.16 * 0.25 = 1.04 -> $920 * 1.04 = $956.80)
    inp_ret = replace(
        inputs(
            orden=orden,
            lineas=[linea],
            abonos=[_abono_usd("SO_CONT_1", "956.80", datetime(2026, 9, 7, 15, 0))],
            descuentos=[regla_contado],
            price_resolver=pr,
            engine_config=CFG_IVA,
            fecha_calculo=date(2026, 9, 7),
        ),
        retencion_iva_fraccion=Decimal("0.75"),
    )
    bf_ret = calcular_factura(inp_ret)
    assert bf_ret.total_descuentos == Decimal("80.00")


def test_paila_y_tambor_no_se_cruzan_en_matching_de_categoria() -> None:
    """PP_GLOBAL_PAILA_06 solo aplica a Pailas y PP_GLOBAL_TAMBOR_06 solo aplica a Tambores."""
    orden = b.orden(
        "SO_TAMB",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        monto_total="1000",
    )
    ln_tambor = b.linea(
        "LT1",
        so_id="SO_TAMB",
        producto="T200",
        marca="GLOBAL OIL",
        categoria="INDUSTRIAL",
        presentacion_odoo="TAMBOR",
        cantidad="2",
        precio="500",
    )
    pr = resolver(precios_ambas_listas("T200", ves="650", usd="500"))
    r_paila = DescuentoProntoPago(
        regla_id="PP_GLOBAL_PAILA_06",
        marca="GLOBAL OIL",
        categoria="PAILA",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.06"),
        vigencia_desde=date(2026, 1, 1),
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
    )
    r_tambor = DescuentoProntoPago(
        regla_id="PP_GLOBAL_TAMBOR_06",
        marca="GLOBAL OIL",
        categoria="TAMBOR",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.06"),
        vigencia_desde=date(2026, 1, 1),
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
    )
    # Neto = $940; con IVA 16% = $1,090.40
    inp = inputs(
        orden=orden,
        lineas=[ln_tambor],
        abonos=[_abono_usd("SO_TAMB", "1090.40", datetime(2026, 9, 6, 10, 0))],
        descuentos=[r_paila, r_tambor],
        price_resolver=pr,
        engine_config=CFG_IVA,
        fecha_calculo=date(2026, 9, 6),
    )
    bf = calcular_factura(inp)
    assert bf.total_descuentos == Decimal("60.00")
    assert [d.regla_id for d in bf.descuentos_detalle] == ["PP_GLOBAL_TAMBOR_06"]


def test_volumen_por_orden_litros_y_desempate_mayor_porcentaje() -> None:
    """Verifica:
    1) Global Oil Comercial >= 500 L por orden -> 5%.
    2) Sinoco >= 2,000 L por orden (12%) vs Pailas Sinoco:
       - En 15 pailas + cajas completando >= 2,000 L: 12% gana sobre 4.52% (tramo 10-19 pailas).
       - En 120 pailas (2,280 L): 19.28% (tramo 100+ pailas) gana sobre 12%.
    """
    r_glob_500 = DescuentoVolumen(
        regla_id="FID_GLOBAL_2500L",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        min_unidades=Decimal("500"),
        max_unidades=Decimal("999999"),
        unidad_medida="LITROS",
        porcentaje=Decimal("0.05"),
        vigencia_desde=date(2026, 1, 1),
        tipo_evaluacion="orden",
        modo_desempate="mayor_pct",
    )
    r_sin_2000 = DescuentoVolumen(
        regla_id="FID_SINOCO_5000L",
        marca="SINOCO",
        categoria="*",
        min_unidades=Decimal("2000"),
        max_unidades=Decimal("999999"),
        unidad_medida="LITROS",
        porcentaje=Decimal("0.12"),
        vigencia_desde=date(2026, 1, 1),
        tipo_evaluacion="orden",
        modo_desempate="mayor_pct",
    )
    r_paila_1 = DescuentoVolumen(
        regla_id="VOL_SINOCO_PAILA_1",
        marca="SINOCO",
        categoria="PAILA",
        min_unidades=Decimal("10"),
        max_unidades=Decimal("19"),
        unidad_medida="PAILAS",
        porcentaje=Decimal("0.0452"),
        vigencia_desde=date(2026, 1, 1),
        tipo_evaluacion="orden",
        modo_desempate="mayor_pct",
    )
    r_paila_3 = DescuentoVolumen(
        regla_id="VOL_SINOCO_PAILA_3",
        marca="SINOCO",
        categoria="PAILA",
        min_unidades=Decimal("100"),
        max_unidades=Decimal("999999"),
        unidad_medida="PAILAS",
        porcentaje=Decimal("0.1928"),
        vigencia_desde=date(2026, 1, 1),
        tipo_evaluacion="orden",
        modo_desempate="mayor_pct",
    )

    precios = {
        **precios_ambas_listas("SP19", ves="130", usd="100"),
        **precios_ambas_listas("SC12", ves="26", usd="20"),
        **precios_ambas_listas("GC12", ves="26", usd="20"),
    }
    pr = resolver(precios, {"SP19": "19", "SC12": "12", "GC12": "12"})

    # Caso A: 15 pailas Sinoco (285L, $1,500) + 150 cajas Sinoco (1,800L, $3,000) = 2,085L ($4,500)
    # 12% gana sobre 4.52% en las 15 pailas -> 12% de $4,500 = $540.00
    orden_a = b.orden("SO_VOL_A", fecha=date(2026, 9, 5), lista=LISTA_USD, monto_total="4500")
    ln_pailas_15 = b.linea(
        "LP15",
        so_id="SO_VOL_A",
        producto="SP19",
        marca="SINOCO",
        categoria="INDUSTRIAL",
        presentacion_odoo="PAILA",
        cantidad="15",
        precio="100",
    )
    ln_cajas_sin = b.linea(
        "LCS",
        so_id="SO_VOL_A",
        producto="SC12",
        marca="SINOCO",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="150",
        precio="20",
    )
    bf_a = calcular_factura(
        inputs(
            orden=orden_a,
            lineas=[ln_pailas_15, ln_cajas_sin],
            descuentos_volumen=[r_sin_2000, r_paila_1, r_paila_3],
            price_resolver=pr,
        )
    )
    assert bf_a.total_descuentos == Decimal("540.00")

    # Caso B: 120 pailas Sinoco (2,280 L, $12,000) -> 19.28% gana sobre 12% -> $2,313.60
    orden_b = b.orden("SO_VOL_B", fecha=date(2026, 9, 5), lista=LISTA_USD, monto_total="12000")
    ln_pailas_120 = b.linea(
        "LP120",
        so_id="SO_VOL_B",
        producto="SP19",
        marca="SINOCO",
        categoria="INDUSTRIAL",
        presentacion_odoo="PAILA",
        cantidad="120",
        precio="100",
    )
    bf_b = calcular_factura(
        inputs(
            orden=orden_b,
            lineas=[ln_pailas_120],
            descuentos_volumen=[r_sin_2000, r_paila_1, r_paila_3],
            price_resolver=pr,
        )
    )
    assert bf_b.total_descuentos == Decimal("2313.60")

    # Caso C: Global Oil Comercial 50 cajas * 12L = 600L >= 500L ($1,000) -> 5% = $50.00
    orden_c = b.orden("SO_VOL_C", fecha=date(2026, 9, 5), lista=LISTA_USD, monto_total="1000")
    ln_glob = b.linea(
        "LG50",
        so_id="SO_VOL_C",
        producto="GC12",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="50",
        precio="20",
    )
    bf_c = calcular_factura(
        inputs(
            orden=orden_c,
            lineas=[ln_glob],
            descuentos_volumen=[r_glob_500],
            price_resolver=pr,
        )
    )
    assert bf_c.total_descuentos == Decimal("50.00")


def test_tramos_en_usd_y_paletas_funcionan_en_motor() -> None:
    """Verifica medición de tramos en USD (lista USD sin IVA) y en PALETAS."""
    orden = b.orden("SO_PAL_USD", fecha=date(2026, 9, 5), lista=LISTA_USD, monto_total="3000")
    ln = b.linea(
        "LPAL",
        so_id="SO_PAL_USD",
        producto="P_CAJA",
        marca="GLOBAL OIL",
        categoria="CAJA",
        presentacion_odoo="CAJA",
        cantidad="60",
        precio="50",
    )
    pr = resolver(precios_ambas_listas("P_CAJA", ves="65", usd="50"))

    r_usd = DescuentoVolumen(
        regla_id="VOL_USD_2500",
        marca="GLOBAL OIL",
        categoria="CAJA",
        min_unidades=Decimal("2500"),
        max_unidades=Decimal("5000"),
        unidad_medida="USD",
        porcentaje=Decimal("0.04"),
        vigencia_desde=date(2026, 1, 1),
    )
    bf_usd = calcular_factura(
        inputs(orden=orden, lineas=[ln], descuentos_volumen=[r_usd], price_resolver=pr)
    )
    assert bf_usd.total_descuentos == Decimal("120.00")

    r_pal = DescuentoVolumen(
        regla_id="VOL_PAL_2",
        marca="GLOBAL OIL",
        categoria="CAJA",
        min_unidades=Decimal("2"),
        max_unidades=Decimal("10"),
        unidad_medida="PALETAS",
        porcentaje=Decimal("0.07"),
        vigencia_desde=date(2026, 1, 1),
    )
    inp_pal = replace(
        inputs(orden=orden, lineas=[ln], descuentos_volumen=[r_pal], price_resolver=pr),
        paletas_por_producto={"P_CAJA": Decimal("30")},
    )
    bf_pal = calcular_factura(inp_pal)
    assert bf_pal.total_descuentos == Decimal("210.00")


def test_primera_compra_fallback_2pct_sin_sku_obsequio_y_escalado_multiplo() -> None:
    """1) Primera compra >= 3 cajas Comercial sin SKU 1033/1022 cae al 2% Comercial.
    2) Con solo_primera_compra=True, NO aplica en órdenes recurrentes.
    3) Con modo_escalado='multiplo' y tope=2, 36 cajas en promo 12+1 otorgan 2 unidades.
    """
    precios = {
        **precios_ambas_listas("9999", ves="130", usd="100"),
        **precios_ambas_listas("1033", ves="39", usd="30"),
        **precios_ambas_listas("1060", ves="39", usd="30"),
    }
    pr = resolver(precios)

    promo_3 = PromocionPrimeraCompra(
        regla_id="PROMO_NUEVO_GLOBAL",
        tipo_beneficio="producto",
        productos="1033,1022",
        valor=Decimal("1"),
        compra_minima=Decimal("3"),
        regalo_tipo="solo_uno",
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        solo_primera_compra=True,
        ciclo_cliente="solo_primera",
    )
    promo_2pct = PromocionPrimeraCompra(
        regla_id="PRIMERA_COMPRA_COMERCIAL_2PCT",
        tipo_beneficio="porcentaje",
        productos="",
        valor=Decimal("0.02"),
        compra_minima=Decimal("0"),
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        categorias_descuento="COMERCIAL",
        solo_primera_compra=True,
        ciclo_cliente="solo_primera",
    )

    # Caso 1: Primera compra de 5 cajas Comercial ($500) sin SKU 1033/1022 -> 2% ($10.00)
    ord_1ra = b.orden(
        "SO_1RA", fecha=date(2026, 9, 5), lista=LISTA_USD, primera=True, monto_total="500"
    )
    ln_com = b.linea(
        "LC1",
        so_id="SO_1RA",
        producto="9999",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="5",
        precio="100",
    )
    bf_1ra = calcular_factura(
        inputs(
            orden=ord_1ra,
            lineas=[ln_com],
            promociones=[promo_3, promo_2pct],
            price_resolver=pr,
        )
    )
    assert bf_1ra.ncs_calculadas == Decimal("10.00")
    assert any(d.regla_id == "PRIMERA_COMPRA_COMERCIAL_2PCT" for d in bf_1ra.descuentos_detalle)

    # Caso 2: Orden recurrente (primera=False) con SKU 1033 -> $0 por solo_primera_compra=True
    ord_rec = b.orden(
        "SO_REC", fecha=date(2026, 9, 5), lista=LISTA_USD, primera=False, monto_total="530"
    )
    ln_reg = b.linea(
        "LR1",
        so_id="SO_REC",
        producto="1033",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="1",
        precio="30",
    )
    bf_rec = calcular_factura(
        inputs(
            orden=ord_rec,
            lineas=[ln_com, ln_reg],
            promociones=[promo_3, promo_2pct],
            price_resolver=pr,
        )
    )
    assert bf_rec.ncs_calculadas == Decimal("0.00")

    # Caso 3: modo_escalado='multiplo' con tope=2 en 36 cajas -> 2 unidades * $30 = $60.00
    promo_mult = PromocionPrimeraCompra(
        regla_id="PROMO_12_MULT",
        tipo_beneficio="producto",
        productos="1060",
        valor=Decimal("1"),
        compra_minima=Decimal("12"),
        regalo_tipo="solo_uno",
        modo_escalado="multiplo",
        tope_unidades_regalo=Decimal("2"),
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        solo_primera_compra=True,
    )
    ord_m = b.orden(
        "SO_MULT", fecha=date(2026, 9, 5), lista=LISTA_USD, primera=True, monto_total="3720"
    )
    ln_36 = b.linea(
        "LM1",
        so_id="SO_MULT",
        producto="9999",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="36",
        precio="100",
    )
    ln_obs = b.linea(
        "LM2",
        so_id="SO_MULT",
        producto="1060",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="4",
        precio="30",
    )
    bf_m = calcular_factura(
        inputs(
            orden=ord_m,
            lineas=[ln_36, ln_obs],
            promociones=[promo_mult],
            price_resolver=pr,
        )
    )
    assert bf_m.ncs_calculadas == Decimal("60.00")


def test_recompra_doble_ventana_pago_puntual_y_3_dias_post_liquidacion() -> None:
    """Recompra exige:
    1) Orden anterior pagada 100% a más tardar en vencimiento + 3d.
    2) Orden nueva montada a más tardar 3 días después de la liquidación de la anterior.
    3) No requiere pago previo en la orden nueva (requiere_pago_previo=False).
    """
    pr = resolver(precios_ambas_listas("P1", ves="130", usd="100"))
    regla_rec = DescuentoRecompra(
        regla_id="REC_GLOBAL_TRAMO2",
        marca="*",
        categoria="CAJA",
        min_unidades=5,
        max_unidades=999999,
        porcentaje=Decimal("0.05"),
        vigencia_desde=date(2026, 1, 1),
        requiere_pago_previo=False,
        ventana_pago_tipo="vencimiento",
        ventana_pago_dias=3,
        dias_max_post_pago=3,
    )

    # Orden anterior entregada 2026-09-01 con 7d crédito -> vence 09-08 (+3d gracia = 09-11).
    # Se liquida el 2026-09-10 (puntual).
    ord_ant = b.orden(
        "SO_ANT",
        fecha=date(2026, 9, 1),
        fecha_entrega=date(2026, 9, 1),
        lista=LISTA_USD,
        monto_total="500",
        dias_credito=7,
    )
    vinc_ant = b.vinculacion(
        vinc_id="V_ANT",
        pago_id="PG_ANT",
        so_id="SO_ANT",
        monto_aplicado="500",
        hora=datetime(2026, 9, 10, 14, 0),
        moneda_abono=Moneda.USD,
        tipo_tasa_abono=TipoTasa.N_A,
    )

    # 1) Nueva orden el 2026-09-12 (2 días tras liquidación <= 3d), sin abonos -> 5% ($30)
    ord_ok = b.orden(
        "SO_NUEVA_OK",
        fecha=date(2026, 9, 12),
        fecha_entrega=date(2026, 9, 12),
        lista=LISTA_USD,
        primera=False,
        monto_total="600",
    )
    ln_ok = b.linea(
        "L_OK",
        so_id="SO_NUEVA_OK",
        producto="P1",
        marca="GLOBAL OIL",
        categoria="CAJA",
        presentacion_odoo="CAJA",
        cantidad="6",
        precio="100",
    )
    bf_ok = calcular_factura(
        inputs(
            orden=ord_ok,
            lineas=[ln_ok],
            descuentos_recompra=[regla_rec],
            orden_anterior=ord_ant,
            orden_anterior_vincs=[vinc_ant],
            price_resolver=pr,
        )
    )
    assert bf_ok.total_descuentos == Decimal("30.00")

    # 2) Nueva orden el 2026-09-15 (5 días tras liquidación > 3d) -> $0
    ord_tarde = b.orden(
        "SO_NUEVA_TARDE",
        fecha=date(2026, 9, 15),
        fecha_entrega=date(2026, 9, 15),
        lista=LISTA_USD,
        primera=False,
        monto_total="600",
    )
    bf_tarde = calcular_factura(
        inputs(
            orden=ord_tarde,
            lineas=[ln_ok],
            descuentos_recompra=[regla_rec],
            orden_anterior=ord_ant,
            orden_anterior_vincs=[vinc_ant],
            price_resolver=pr,
        )
    )
    assert bf_tarde.total_descuentos == Decimal("0.00")


def test_exclusion_individual_por_componente_y_permisos_vendedor() -> None:
    """1) Si una fila del motor agrupa 2 reglas en JSON `componentes`, excluir solo una
    conserva la otra intacta.
    2) El rol `ventas` puede excluir descuentos del motor pero NO agregar especiales (403).
    """
    comp_json = json.dumps(
        [
            {
                "regla_id": "VOL_SINOCO_PAILA_2",
                "descripcion": "Volumen Sinoco 12.66%",
                "monto": "269.86",
            },
            {
                "regla_id": "FID_GLOBAL_2500L",
                "descripcion": "Volumen Global 5%",
                "monto": "834.91",
            },
        ]
    )
    fila_motor = DescuentoAplicado(
        origen="volumen",
        descripcion="Volumen combinado",
        monto=Decimal("1104.77"),
        regla_id="",
        componentes=comp_json,
    )
    ajustes = [
        {
            "ajuste_id": 1,
            "so_id": "S00584",
            "accion": "EXCLUIR_MOTOR",
            "descuento_origen": "volumen",
            "regla_id": "VOL_SINOCO_PAILA_2",
            "motivo": "No otorgado por vendedor en Sinoco",
            "activo": True,
        }
    ]
    res = aplicar_ajustes_a_descuentos_orden([fila_motor], Decimal("10000"), ajustes)
    assert len(res["motor_items"]) == 2
    assert res["total_motor_vigente"] == 834.91
    assert res["total_excluido"] == 269.86

    # Verificar RBAC en endpoints de ajustes_descuentos_api
    from sqlalchemy.pool import StaticPool

    eng = sa.create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO ordenes_venta (so_id, cliente_id, fecha, monto_total, "
                "lista_precios, vendedor_email, es_primera_compra, facturada, "
                "estado_orden, dias_credito) VALUES "
                "('SO_RBAC', 'C1', '2026-09-05', 1000, 'USD', 'v@lubrikca.com', "
                "0, 0, 'sale', 0)"
            )
        )

    from cxc.models import BandejaFacturacion

    class _FakeRepo:
        _engine = eng

        def get_orden(self, so_id: str):
            return b.orden(so_id, monto_total="1000")

        def get_bandeja(self, so_id: str):
            return BandejaFacturacion(
                so_id=so_id,
                lista_aplicada=LISTA_USD,
                precio_base_calculado=Decimal("1000"),
                descuentos_detalle=[
                    DescuentoAplicado(
                        origen="contado",
                        descripcion="Contado (confirmado)",
                        monto=Decimal("80.00"),
                        regla_id="PP_GLOBAL_CAJA_08",
                    )
                ],
                total_descuentos=Decimal("80.00"),
                total_motor=Decimal("920.00"),
            )

        def all_bandeja(self):
            return [self.get_bandeja("SO_RBAC")]

    client = TestClient(app)
    fake_ventas_user = {
        "id": 7,
        "email": "v@lubrikca.com",
        "rol": "ventas",
        "permisos": ["ventas"],
    }
    with (
        patch("cxc.web.app.get_repo", return_value=_FakeRepo()),
        patch("cxc.web.app.get_current_user_from_cookie", return_value=fake_ventas_user),
    ):
        r_excl = client.post(
            "/api/ordenes/SO_RBAC/ajustes-descuentos/excluir-motor",
            json={
                "descuento_origen": "contado",
                "regla_id": "PP_GLOBAL_CAJA_08",
                "motivo": "El vendedor acordó precio neto sin descuento contado",
            },
        )
        assert r_excl.status_code == 201, r_excl.text
        assert r_excl.json()["resumen"]["total_motor_vigente"] == 0.0

        r_esp = client.post(
            "/api/ordenes/SO_RBAC/ajustes-descuentos/especial",
            json={
                "tipo_valor": "porcentaje",
                "porcentaje": 5,
                "motivo": "Intento descuento especial sin permiso",
            },
        )
        assert r_esp.status_code == 403


def test_migracion_e1f4a6b8c0d2_actualiza_esquema_y_reglas_objetivo() -> None:
    """Ejecuta upgrade() de e1f4a6b8c0d2 sobre una BD sembrada con las reglas previas."""
    import importlib.util
    from pathlib import Path

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f1a3b5c7d9e2_ajustes_descuento_y_motor_parametrizable_v2.py"
    )
    spec = importlib.util.spec_from_file_location("mig_v2", mig_path)
    assert spec and spec.loader
    mig_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig_mod)

    eng = sa.create_engine("sqlite:///:memory:")
    metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO descuentos_pronto_pago (regla_id, marca, categoria, "
                "tipo_descuento, porcentaje, vigencia_desde, activo, "
                "requiere_pago_previo, pago_previo_moneda, ventana_pago_tipo, "
                "ventana_pago_dias) VALUES "
                "('PP_GLOBAL_CAJA_08', 'GLOBAL OIL', 'CAJA', 'CONTADO', 0.08, "
                "'2026-01-01', 1, 1, 'cualquiera', 'entrega', 3), "
                "('PP_DF33F50E', '*', '*', 'CONTADO', 0.15, '2026-01-01', 1, 1, "
                "'VES', 'vencimiento', 3)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO descuentos_volumen (regla_id, marca, categoria, "
                "min_unidades, max_unidades, unidad_medida, porcentaje, "
                "vigencia_desde, activo, tipo_evaluacion) VALUES "
                "('VOL_SINOCO_PAILA_1', 'SINOCO', 'PAILA', 10, 19, 'CAJAS', "
                "0.0452, '2026-01-01', 1, 'orden'), "
                "('FID_GLOBAL_2500L', 'GLOBAL OIL', '*', 2500, 999999, 'LITROS', "
                "0.05, '2026-01-01', 1, 'acumulado'), "
                "('FID_SINOCO_5000L', 'SINOCO', '*', 5000, 999999, 'LITROS', "
                "0.12, '2026-01-01', 1, 'acumulado')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO promocion_primera_compra (regla_id, tipo_beneficio, "
                "productos, valor, compra_minima, regalo_tipo, vigencia_desde, "
                "activo, solo_primera_compra) VALUES "
                "('PROMO_NUEVO_GLOBAL', 'producto', '1033,1022', 1, 3, "
                "'solo_uno', '2026-01-01', 1, 0), "
                "('PROMO_12_MAS_1', 'producto', '1060', 1, 12, 'solo_uno', "
                "'2026-01-01', 1, 0)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO descuentos_recompra (regla_id, marca, categoria, "
                "min_unidades, max_unidades, porcentaje, vigencia_desde, activo, "
                "requiere_pago_previo, aplica_a, ventana_pago_tipo, ventana_pago_dias) VALUES "
                "('REC_GLOBAL_TRAMO1', '*', '*', 2, 4, 0.03, '2026-01-01', "
                "1, 1, 'subtotal', 'vencimiento', 3)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO reglas_recurrencia (id, condicion, tipo_beneficio, "
                "valor, vigencia_desde, activo) VALUES "
                "(5, 'RECOMPRA', 'PORCENTAJE', 0.03, '2026-01-01', 1)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO descuentos_diferencial_cambiario (regla_id, "
                "tipo_diferencial, vigencia_desde, activo) VALUES "
                "('DIF_55198D0A', 'candidato_cierre_factura', '2026-01-01', 1)"
            )
        )

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig_mod.upgrade()

        q_pp1 = (
            "SELECT etiqueta, pago_previo_moneda FROM descuentos_pronto_pago "
            "WHERE regla_id='PP_GLOBAL_CAJA_08'"
        )
        pp_caja = conn.execute(sa.text(q_pp1)).mappings().one()
        assert pp_caja["etiqueta"] == "Contado"
        assert pp_caja["pago_previo_moneda"] == "total_neto_iva"

        q_pp2 = (
            "SELECT etiqueta, pago_previo_moneda FROM descuentos_pronto_pago "
            "WHERE regla_id='PP_DF33F50E'"
        )
        pp_15 = conn.execute(sa.text(q_pp2)).mappings().one()
        assert pp_15["etiqueta"] == "Pronto Pago"
        assert pp_15["pago_previo_moneda"] == "total_neto_iva"

        q_fg = (
            "SELECT categoria, min_unidades, tipo_evaluacion "
            "FROM descuentos_volumen WHERE regla_id='FID_GLOBAL_2500L'"
        )
        fid_glob = conn.execute(sa.text(q_fg)).mappings().one()
        assert fid_glob["categoria"] == "COMERCIAL"
        assert float(fid_glob["min_unidades"]) == 500.0
        assert fid_glob["tipo_evaluacion"] == "orden"

        q_fs = (
            "SELECT min_unidades, tipo_evaluacion FROM descuentos_volumen "
            "WHERE regla_id='FID_SINOCO_5000L'"
        )
        fid_sin = conn.execute(sa.text(q_fs)).mappings().one()
        assert float(fid_sin["min_unidades"]) == 2000.0
        assert fid_sin["tipo_evaluacion"] == "orden"

        q_vp = (
            "SELECT unidad_medida FROM descuentos_volumen "
            "WHERE regla_id='VOL_SINOCO_PAILA_1'"
        )
        vol_p1 = conn.execute(sa.text(q_vp)).mappings().one()
        assert vol_p1["unidad_medida"] == "PAILAS"

        q_pr = (
            "SELECT solo_primera_compra, ciclo_cliente "
            "FROM promocion_primera_compra WHERE regla_id='PROMO_NUEVO_GLOBAL'"
        )
        promo_ng = conn.execute(sa.text(q_pr)).mappings().one()
        assert bool(promo_ng["solo_primera_compra"]) is True
        assert promo_ng["ciclo_cliente"] == "solo_primera"

        q_rc = (
            "SELECT requiere_pago_previo, dias_max_post_pago, categoria, aplica_a "
            "FROM descuentos_recompra WHERE regla_id='REC_GLOBAL_TRAMO1'"
        )
        rec_t1 = conn.execute(sa.text(q_rc)).mappings().one()
        assert bool(rec_t1["requiere_pago_previo"]) is False
        assert int(rec_t1["dias_max_post_pago"]) == 3
        assert rec_t1["categoria"] == "COMERCIAL"
        assert rec_t1["aplica_a"] == "linea"

        rec_leg = conn.execute(
            sa.text("SELECT activo FROM reglas_recurrencia WHERE id=5")
        ).scalar_one()
        assert bool(rec_leg) is False

        q_dif = (
            "SELECT activo FROM descuentos_diferencial_cambiario "
            "WHERE regla_id='DIF_55198D0A'"
        )
        dif_cand = conn.execute(sa.text(q_dif)).scalar_one()
        assert bool(dif_cand) is False


def test_base_subtotal_sin_iva_calificable_y_apilamiento_aditivo_sin_cascada() -> None:
    """Verifica las 3 reglas universales de base sobre Subtotal sin IVA:
    1) Orden mixta ($1,000 Cajas 8% + $1,000 Pailas 6% = $2,000 sin IVA): cada regla aplica
       sobre el subtotal sin IVA de sus productos calificables ($80 + $60 = $140).
    2) Apilamiento aditivo sin cascada ($1,000 sin IVA con Volumen 5% + Contado 8%, IVA 16%):
       ambos calculan sobre el subtotal inicial sin IVA ($50 + $80 = $130, no $126 ni sobre IVA).
    3) Recompra (5%) y Primera Compra (2%) en pedido mixto ($500 Cajas + $500 Tambor = $1,000):
       aplican únicamente sobre el subtotal sin IVA de Cajas / Comercial ($25 y $10).
    """
    pr = resolver(
        {
            **precios_ambas_listas("CAJA_G", ves="130", usd="100"),
            **precios_ambas_listas("PAILA_G", ves="260", usd="200"),
            **precios_ambas_listas("TAMB_G", ves="650", usd="500"),
        },
        {"CAJA_G": "50", "PAILA_G": "19", "TAMB_G": "200"},
    )
    r_caja_8 = DescuentoProntoPago(
        regla_id="PP_GLOBAL_CAJA_08",
        marca="GLOBAL OIL",
        categoria="CAJA",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.08"),
        vigencia_desde=date(2026, 1, 1),
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
        aplica_a="linea",
    )
    r_paila_6 = DescuentoProntoPago(
        regla_id="PP_GLOBAL_PAILA_06",
        marca="GLOBAL OIL",
        categoria="PAILA",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.06"),
        vigencia_desde=date(2026, 1, 1),
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
        aplica_a="linea",
    )

    # 1) Orden mixta: $1,000 Cajas (8% = $80) + $1,000 Pailas (6% = $60) -> dcto = $140
    # Neto sin IVA = $1,860; con IVA 16% = $2,157.60
    ord_mix = b.orden(
        "SO_MIX_PP",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        monto_total="2000",
    )
    ln_c10 = b.linea(
        "LC10",
        so_id="SO_MIX_PP",
        producto="CAJA_G",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="10",
        precio="100",
    )
    ln_p5 = b.linea(
        "LP5",
        so_id="SO_MIX_PP",
        producto="PAILA_G",
        marca="GLOBAL OIL",
        categoria="INDUSTRIAL",
        presentacion_odoo="PAILA",
        cantidad="5",
        precio="200",
    )
    bf_mix = calcular_factura(
        inputs(
            orden=ord_mix,
            lineas=[ln_c10, ln_p5],
            abonos=[_abono_usd("SO_MIX_PP", "2157.60", datetime(2026, 9, 6, 10, 0))],
            descuentos=[r_caja_8, r_paila_6],
            price_resolver=pr,
            engine_config=CFG_IVA,
            fecha_calculo=date(2026, 9, 6),
        )
    )
    assert bf_mix.total_descuentos == Decimal("140.00")

    # 2) Efecto cascada: $1,000 Cajas (10 * 50L = 500L)
    # Volumen 5% ($50) -> resto $950 -> Contado 8% ($76) = $126.00 -> Neto $874; c/IVA $1,013.84
    r_vol_5 = DescuentoVolumen(
        regla_id="FID_GLOBAL_2500L",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        min_unidades=Decimal("500"),
        max_unidades=Decimal("999999"),
        unidad_medida="LITROS",
        porcentaje=Decimal("0.05"),
        vigencia_desde=date(2026, 1, 1),
        tipo_evaluacion="orden",
        aplica_a="linea",
    )
    ord_add = b.orden(
        "SO_ADD",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        monto_total="1000",
    )
    bf_add = calcular_factura(
        inputs(
            orden=ord_add,
            lineas=[ln_c10],
            abonos=[_abono_usd("SO_ADD", "1013.84", datetime(2026, 9, 6, 10, 0))],
            descuentos=[r_caja_8],
            descuentos_volumen=[r_vol_5],
            price_resolver=pr,
            engine_config=CFG_IVA,
            fecha_calculo=date(2026, 9, 6),
        )
    )
    assert bf_add.total_descuentos == Decimal("126.00")
    assert bf_add.descuentos_teorico_usd == Decimal("126.00")

    # 3) Recompra 5% y Primera Compra 2% en pedido mixto ($500 Cajas + $500 Tambor = $1,000)
    ln_c5 = b.linea(
        "LC5",
        so_id="SO_MIX_CI",
        producto="CAJA_G",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="5",
        precio="100",
    )
    ln_t1 = b.linea(
        "LT1",
        so_id="SO_MIX_CI",
        producto="TAMB_G",
        marca="GLOBAL OIL",
        categoria="INDUSTRIAL",
        presentacion_odoo="TAMBOR",
        cantidad="1",
        precio="500",
    )
    ord_ant = b.orden(
        "SO_ANT_CI",
        fecha=date(2026, 9, 1),
        fecha_entrega=date(2026, 9, 1),
        lista=LISTA_USD,
        monto_total="400",
        dias_credito=7,
    )
    vinc_ant = b.vinculacion(
        vinc_id="V_ANT_CI",
        pago_id="PG_ANT_CI",
        so_id="SO_ANT_CI",
        monto_aplicado="400",
        hora=datetime(2026, 9, 4, 12, 0),
        moneda_abono=Moneda.USD,
        tipo_tasa_abono=TipoTasa.N_A,
    )
    r_rec_5 = DescuentoRecompra(
        regla_id="REC_GLOBAL_TRAMO2",
        marca="*",
        categoria="COMERCIAL",
        min_unidades=5,
        max_unidades=999999,
        porcentaje=Decimal("0.05"),
        vigencia_desde=date(2026, 1, 1),
        requiere_pago_previo=False,
        aplica_a="linea",
        ventana_pago_tipo="vencimiento",
        ventana_pago_dias=3,
        dias_max_post_pago=3,
    )
    ord_rec_ci = b.orden(
        "SO_MIX_CI",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        primera=False,
        monto_total="1000",
    )
    bf_rec_ci = calcular_factura(
        inputs(
            orden=ord_rec_ci,
            lineas=[ln_c5, ln_t1],
            descuentos_recompra=[r_rec_5],
            orden_anterior=ord_ant,
            orden_anterior_vincs=[vinc_ant],
            price_resolver=pr,
            engine_config=CFG_IVA,
        )
    )
    assert bf_rec_ci.total_descuentos == Decimal("25.00")

    promo_2 = PromocionPrimeraCompra(
        regla_id="PRIMERA_COMPRA_COMERCIAL_2PCT",
        tipo_beneficio="porcentaje",
        productos="",
        valor=Decimal("0.02"),
        compra_minima=Decimal("0"),
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        categorias_descuento="COMERCIAL",
        solo_primera_compra=True,
        ciclo_cliente="solo_primera",
        aplica_a="linea",
    )
    ord_1ra_ci = b.orden(
        "SO_1RA_CI",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        primera=True,
        monto_total="1000",
    )
    bf_1ra_ci = calcular_factura(
        inputs(
            orden=ord_1ra_ci,
            lineas=[ln_c5, ln_t1],
            promociones=[promo_2],
            price_resolver=pr,
            engine_config=CFG_IVA,
        )
    )
    assert bf_1ra_ci.ncs_calculadas == Decimal("10.00")


def test_primera_compra_tres_vias_obsequio_y_exclusion_individual() -> None:
    """Valida las reglas de Primera Compra acordadas:
    - Si existe >=1 unidad del SKU promocional con precio $0, dcto 99% o dcto 99.99%, el obsequio
      ya está aplicado: NO sugiere nueva N/C ni cae al respaldo del 2%.
    - Si el SKU viene a precio completo sin dcto, sugiere emitir N/C sobre el SKU.
    - Si se marca como 'No aplica' vía sincronizar-exclusiones, el descuento vigente pasa a $0.
    """
    from cxc.ajustes_descuentos import (
        ServicioAjustesDescuentos,
        aplicar_ajustes_a_descuentos_orden,
        items_motor_de_bandeja,
    )

    pr = resolver(
        {
            **precios_ambas_listas("9999", ves="130", usd="100"),
            **precios_ambas_listas("1033", ves="39", usd="30"),
        }
    )
    promo_3 = PromocionPrimeraCompra(
        regla_id="PROMO_NUEVO_GLOBAL",
        tipo_beneficio="producto",
        productos="1033,1022",
        valor=Decimal("1"),
        compra_minima=Decimal("3"),
        regalo_tipo="solo_uno",
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        solo_primera_compra=True,
        ciclo_cliente="solo_primera",
    )
    promo_2pct = PromocionPrimeraCompra(
        regla_id="PRIMERA_COMPRA_COMERCIAL_2PCT",
        tipo_beneficio="porcentaje",
        productos="",
        valor=Decimal("0.02"),
        compra_minima=Decimal("0"),
        vigencia_desde=date(2026, 1, 1),
        categorias_aplica="COMERCIAL",
        categorias_descuento="COMERCIAL",
        solo_primera_compra=True,
        ciclo_cliente="solo_primera",
    )
    ord_base = b.orden("SO_GIFT", fecha=date(2026, 9, 5), lista=LISTA_USD, primera=True)
    ln_cajas = b.linea(
        "LC_G",
        so_id="SO_GIFT",
        producto="9999",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="4",
        precio="100",
    )

    # Vía 1: Precio $0 manual -> ya otorgado, ncs_calculadas == 0 y NO cae al 2%
    ln_cero = b.linea(
        "LG_0",
        so_id="SO_GIFT",
        producto="1033",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="1",
        precio="0",
    )
    bf_cero = calcular_factura(
        inputs(
            orden=ord_base,
            lineas=[ln_cajas, ln_cero],
            promociones=[promo_3, promo_2pct],
            price_resolver=pr,
        )
    )
    assert bf_cero.ncs_calculadas == Decimal("0.00")
    assert bf_cero.total_descuentos == Decimal("0.00")

    # Vía 2: Descuento manual 99% o 99.99% -> ya otorgado, ncs_calculadas == 0 y NO cae al 2%
    for dcto_str in ("99", "99.99"):
        ln_99 = b.linea(
            "LG_99",
            so_id="SO_GIFT",
            producto="1033",
            marca="GLOBAL OIL",
            categoria="COMERCIAL",
            presentacion_odoo="CAJA",
            cantidad="1",
            precio="30",
            descuento=dcto_str,
        )
        bf_99 = calcular_factura(
            inputs(
                orden=ord_base,
                lineas=[ln_cajas, ln_99],
                promociones=[promo_3, promo_2pct],
                price_resolver=pr,
            )
        )
        assert bf_99.ncs_calculadas == Decimal("0.00")
        assert bf_99.total_descuentos == Decimal("0.00")

    # Sin las 3 vías (precio completo $30) -> sugiere N/C de $30.00
    ln_full = b.linea(
        "LG_FULL",
        so_id="SO_GIFT",
        producto="1033",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="1",
        precio="30",
        descuento="0",
    )
    bf_full = calcular_factura(
        inputs(
            orden=ord_base,
            lineas=[ln_cajas, ln_full],
            promociones=[promo_3, promo_2pct],
            price_resolver=pr,
        )
    )
    assert bf_full.ncs_calculadas == Decimal("30.00")

    # Si se marca como 'No aplica' individualmente, queda en $0
    from sqlalchemy.pool import StaticPool

    eng = sa.create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO ordenes_venta (so_id, cliente_id, fecha, monto_total, "
                "lista_precios, vendedor_email, es_primera_compra, facturada, "
                "estado_orden, dias_credito) VALUES "
                "('SO_GIFT', 'C1', '2026-09-05', 430, 'USD', 'v@lubrikca.com', "
                "1, 0, 'sale', 0)"
            )
        )
    srv = ServicioAjustesDescuentos(eng)
    res_sync = srv.sincronizar_exclusiones_motor(
        so_id="SO_GIFT",
        excluidos=[{"descuento_origen": "primera_compra", "regla_id": "PROMO_NUEVO_GLOBAL"}],
        motivo="Obsequio no acordado en negociación",
        actor="admin@lubrikca.com",
    )
    assert len(res_sync) == 1
    ajustes_act = srv.listar_por_so("SO_GIFT", solo_activos=True)
    calc_aj = aplicar_ajustes_a_descuentos_orden(
        items_motor_de_bandeja(bf_full),
        Decimal("430"),
        ajustes_act,
    )
    assert calc_aj["total_descuento_ajustado"] == 0.0
    assert calc_aj["count_excluidos"] == 1


def test_recompra_clientes_comerciales_incluye_pailas_y_excluye_clientes_industriales() -> None:
    """1) Migración v3 deja REC_GLOBAL_TRAMO1/2 con segmento_cliente='comercial' y categoria='*'.
    2) Un cliente Comercial que compra 3 pailas (solo 1 señal industrial < 2) SÍ recibe Recompra.
    3) Un cliente Industrial (>=2 señales industriales) queda excluido de Recompra.
    4) GET/POST /api/config/clasificacion-industrial-parametros lee y persiste parámetros.
    """
    import importlib.util
    from pathlib import Path
    from unittest.mock import patch

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from fastapi.testclient import TestClient

    from cxc.engine.clasificacion import (
        INDUSTRIAL,
        clasificar_comercial_industrial,
    )
    from cxc.permisos import efectivos
    from cxc.repositories import InMemoryRepository
    from cxc.web.app import app

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "a2b4c6d8e0f1_recompra_cliente_comercial_cascada_v3.py"
    )
    spec = importlib.util.spec_from_file_location("mig_v3", mig_path)
    assert spec is not None and spec.loader is not None
    mig_v3 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig_v3)

    eng = sa.create_engine("sqlite:///:memory:")
    metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO descuentos_recompra (regla_id, marca, categoria, "
                "min_unidades, max_unidades, porcentaje, vigencia_desde, activo, "
                "requiere_pago_previo, aplica_a, ventana_pago_tipo, ventana_pago_dias, "
                "dias_max_post_pago, segmento_cliente) VALUES "
                "('REC_GLOBAL_TRAMO1', '*', 'COMERCIAL', 2, 4, 0.03, '2026-01-01', "
                "1, 0, 'linea', 'vencimiento', 3, 3, '*'), "
                "('REC_GLOBAL_TRAMO2', '*', 'COMERCIAL', 5, 999999, 0.05, '2026-01-01', "
                "1, 0, 'linea', 'vencimiento', 3, 3, '*')"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig_v3.upgrade()
        r1 = (
            conn.execute(
                sa.text(
                    "SELECT categoria, segmento_cliente FROM descuentos_recompra "
                    "WHERE regla_id='REC_GLOBAL_TRAMO1'"
                )
            )
            .mappings()
            .one()
        )
        assert r1["segmento_cliente"] == "comercial"
        assert r1["categoria"] == "*"

    pr = resolver(precios_ambas_listas("PAILA_IND", ves="260", usd="200"), {"PAILA_IND": "19"})
    r_rec_paila = DescuentoRecompra(
        regla_id="REC_GLOBAL_TRAMO1",
        marca="*",
        categoria="*",
        min_unidades=Decimal("2"),
        max_unidades=Decimal("4"),
        porcentaje=Decimal("0.03"),
        vigencia_desde=date(2026, 1, 1),
        aplica_a="linea",
        ventana_pago_tipo="vencimiento",
        ventana_pago_dias=3,
        dias_max_post_pago=3,
        segmento_cliente="comercial",
    )
    ord_ant = b.orden(
        "SO_ANT_P",
        fecha=date(2026, 9, 1),
        fecha_entrega=date(2026, 9, 1),
        lista=LISTA_USD,
        monto_total="400",
        dias_credito=7,
    )
    vinc_ant = b.vinculacion(
        vinc_id="V_ANT_P",
        pago_id="PG_ANT_P",
        so_id="SO_ANT_P",
        monto_aplicado="400",
        hora=datetime(2026, 9, 4, 12, 0),
        moneda_abono=Moneda.USD,
        tipo_tasa_abono=TipoTasa.N_A,
    )
    ln_3_pailas = b.linea(
        "LP3",
        so_id="SO_PAILA_COM",
        producto="PAILA_IND",
        marca="GLOBAL OIL",
        categoria="INDUSTRIAL",
        presentacion_odoo="PAILA",
        cantidad="3",
        precio="200",
    )
    ord_paila = b.orden(
        "SO_PAILA_COM",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista=LISTA_USD,
        primera=False,
        monto_total="600",
    )

    # Cliente Comercial comprando 3 pailas (57L >= 18.92L -> solo 1 señal < 2 -> Comercial)
    cl_com = clasificar_comercial_industrial(
        vendedor_industrial=False,
        cliente_industrial=False,
        lista_industrial=False,
        litros_industriales=Decimal("57"),
    )
    assert cl_com.clasificacion != INDUSTRIAL
    bf_com = calcular_factura(
        replace(
            inputs(
                orden=ord_paila,
                lineas=[ln_3_pailas],
                descuentos_recompra=[r_rec_paila],
                orden_anterior=ord_ant,
                orden_anterior_vincs=[vinc_ant],
                price_resolver=pr,
            ),
            cliente_es_industrial=(cl_com.clasificacion == INDUSTRIAL),
        )
    )
    assert bf_com.total_descuentos == Decimal("18.00")  # 3% de $600 en pailas

    # Cliente Industrial (cliente marcado + 3 pailas = 2 señales >= 2 -> Industrial) -> $0
    cl_ind = clasificar_comercial_industrial(
        vendedor_industrial=False,
        cliente_industrial=True,
        lista_industrial=False,
        litros_industriales=Decimal("57"),
    )
    assert cl_ind.clasificacion == INDUSTRIAL
    bf_ind = calcular_factura(
        replace(
            inputs(
                orden=ord_paila,
                lineas=[ln_3_pailas],
                descuentos_recompra=[r_rec_paila],
                orden_anterior=ord_ant,
                orden_anterior_vincs=[vinc_ant],
                price_resolver=pr,
            ),
            cliente_es_industrial=(cl_ind.clasificacion == INDUSTRIAL),
        )
    )
    assert bf_ind.total_descuentos == Decimal("0.00")

    # Endpoint de configuración de parámetros industriales
    repo_mem = InMemoryRepository()
    admin = {
        "email": "admin@lubrikca.com",
        "nombre": "Admin",
        "rol": "admin",
        "permisos": efectivos("admin"),
    }
    tc = TestClient(app)
    with (
        patch("cxc.web.app.get_current_user_from_cookie", return_value=admin),
        patch("cxc.web.app.get_repo", return_value=repo_mem),
    ):
        r_post = tc.post(
            "/api/config/clasificacion-industrial-parametros",
            json={
                "criterios_minimos": 3,
                "umbral_litros": 37.84,
                "usar_cliente": True,
                "usar_vendedor": True,
                "usar_lista": False,
                "usar_volumen": True,
            },
        )
        assert r_post.status_code == 200
        r_get = tc.get("/api/config/clasificacion-industrial-parametros")
        assert r_get.status_code == 200
        body = r_get.json()
        assert body["criterios_minimos"] == 3
        assert body["umbral_litros"] == 37.84
        assert body["usar_lista"] is False


def test_contado_total_neto_iva_aplica_si_orden_ves_se_paga_por_neto_ruta_binance() -> None:
    """Si una orden nació a precio VES (el más alto, ej. $1,000 VES vs $600 USD en ruta Binance)
    y el cliente paga dentro de ventana el 100% del neto de la ruta Binance ($600 - 8% = $552 +
    IVA 16% = $640.32), el descuento de Contado aplica igualmente aunque el precio VES sea mayor.
    """
    from cxc.models import DescuentoDiferencialCambiario

    pr = resolver(precios_ambas_listas("CAJA_VES", ves="100", usd="60"))
    r_pp_8 = DescuentoProntoPago(
        regla_id="PP_GLOBAL_CAJA_08",
        marca="GLOBAL OIL",
        categoria="CAJA",
        tipo_descuento=TipoDescuento.CONTADO,
        porcentaje=Decimal("0.08"),
        vigencia_desde=date(2026, 1, 1),
        monedas_aplicables="USD",
        pago_previo_moneda="total_neto_iva",
        ventana_pago_tipo="entrega",
        ventana_pago_dias=3,
        aplica_a="linea",
    )
    r_dif = DescuentoDiferencialCambiario(
        regla_id="DIF_35",
        tipo_diferencial="fijo_35_ves_usd",
        porcentaje_fijo=Decimal("0.35"),
        listas_aplicables="LISTAS_VES",
        vigencia_desde=date(2026, 1, 1),
        activo=True,
    )
    ord_ves = b.orden(
        "SO_VES_BIN",
        fecha=date(2026, 9, 5),
        fecha_entrega=date(2026, 9, 5),
        lista="5",  # Lista VES
        monto_total="1000",
    )
    ln = b.linea(
        "L_VB",
        so_id="SO_VES_BIN",
        producto="CAJA_VES",
        marca="GLOBAL OIL",
        categoria="COMERCIAL",
        presentacion_odoo="CAJA",
        cantidad="10",
        precio="100",
    )
    # Neto ruta Binance: $600 - 8% ($48) = $552 sin IVA -> con IVA 16% = $640.32 USD
    vinc_bin = b.vinculacion(
        vinc_id="V_VB",
        pago_id="P_VB",
        so_id="SO_VES_BIN",
        monto_aplicado="640.32",
        hora=datetime(2026, 9, 6, 11, 0),
        moneda_abono=Moneda.USD,
        tipo_tasa_abono=TipoTasa.BCV,
    )
    bf = calcular_factura(
        inputs(
            orden=ord_ves,
            lineas=[ln],
            abonos=[(vinc_bin, b.metodo(moneda=Moneda.USD, es_contado=True))],
            descuentos=[r_pp_8],
            descuentos_diferencial=[r_dif],
            price_resolver=pr,
            engine_config=CFG_IVA,
            fecha_calculo=date(2026, 9, 6),
        )
    )
    origenes = {d.origen for d in bf.descuentos_detalle}
    assert "contado" in origenes
    assert any(
        "confirmado" in d.descripcion for d in bf.descuentos_detalle if d.origen == "contado"
    )
