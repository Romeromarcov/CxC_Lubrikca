"""Modelo de datos — tablas de la sección 3.x de la especificación.

Convención:
    - Dinero y tasas: ``Decimal`` (nunca float, para no arrastrar error de redondeo).
    - Fechas: ``date`` / ``datetime``.
    - Enumerados: ``Enum`` de str para que serialicen legible a Sheets.

Las dataclasses son el contrato entre las piezas. Los repositorios
(``cxc.repositories``) las leen/escriben; la lógica de negocio opera sobre ellas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class Moneda(StrEnum):
    USD = "USD"
    VES = "VES"


class TipoTasa(StrEnum):
    BCV = "BCV"
    BINANCE = "Binance"
    N_A = "N_A"


class TipoDescuento(StrEnum):
    CONTADO = "contado"


class Condicion(StrEnum):
    PRIMERA_COMPRA = "primera_compra"
    RECOMPRA = "recompra"


class TipoBeneficio(StrEnum):
    NOTA_CREDITO = "nota_credito"
    PORCENTAJE = "porcentaje"


class TipoFeriado(StrEnum):
    NACIONAL = "nacional"
    REGIONAL = "regional"
    BANCARIO = "bancario"


class EstadoVinculacion(StrEnum):
    PENDIENTE = "pendiente"
    APROBADO = "aprobado"
    FACTURADO = "facturado"
    CONCILIADO = "conciliado"


class EstadoBandeja(StrEnum):
    CALCULADO = "calculado"
    APROBADO = "aprobado"
    FACTURADO = "facturado"


class ResultadoConciliacion(StrEnum):
    VERDE = "verde"
    AMARILLO = "amarillo"
    ROJO = "rojo"


# --- 3.1 Clientes (espejo) ---------------------------------------------------
@dataclass
class Cliente:
    cliente_id: str
    nombre: str
    vendedor_email: str
    wh_iva_agent: bool = False
    wh_iva_rate: float = 75.0


# --- 3.2 OrdenesVenta (espejo) ----------------------------------------------
@dataclass
class OrdenVenta:
    so_id: str
    cliente_id: str
    fecha: date
    # fecha_entrega = fecha de la ENTREGA COMPLETA (despacho). El plazo de contado
    # solo arranca cuando la orden está entregada completa; si no, va None.
    fecha_entrega: date | None
    monto_total: Decimal
    lista_precios: str
    vendedor_email: str
    es_primera_compra: bool
    facturada: bool = False
    factura_id: str | None = None
    monto_facturado: Decimal | None = None
    # Seguimiento de entrega/devoluciones y estado de orden en Odoo.
    estado_orden: str = "sale"  # Odoo state: draft/sent/sale/done/cancel
    estado_entrega: str = ""  # delivery_status de Odoo: pending/partial/full
    entregada_completa: bool = False
    tiene_devolucion: bool = False
    # Días de crédito reales otorgados por Odoo (payment_term_id), en el
    # momento en que la orden nació -- usado por Recompra (ventana de
    # días de crédito + gracia desde la orden anterior) y por la alerta
    # de días de crédito máximo por volumen.
    dias_credito: int = 0
    odoo_order_id: int | None = None


# --- 3.2b Facturas (espejo, agosto 2026 -- Fase 0 del plan de consolidación
# de fuentes) --------------------------------------------------------------
@dataclass
class Factura:
    """Espejo de ``account.move`` (facturas, notas de crédito y notas de

    débito de cliente) -- contenido INMUTABLE una vez publicada ("posted"):
    líneas, montos, fecha, moneda no cambian tras ese punto (a diferencia
    de ``amount_residual``, que varía con cada pago aplicado -- ESO se
    sigue consultando en vivo, es dominio de Cobranza, nunca de este
    espejo). Sincronizada por el mismo sync incremental que ya mirrorea
    Clientes/Órdenes/Líneas/Pagos (``changed_facturas``/``upsert_facturas``).
    """

    factura_id: str  # id de Odoo (account.move), como string
    numero: str  # name, ej. "INV/2026/00123"
    so_id: str | None  # invoice_origin -- name de la SO que la originó
    move_type: str  # "out_invoice" | "out_refund" | "out_debit"
    # Verificado en vivo (agosto 2026, orden S00357 y otras del mismo
    # cliente): las notas de débito reales en Odoo 18 traen
    # move_type == "out_debit" (journal dedicado), NUNCA "out_invoice" --
    # ver _leer_notas_debito_odoo en cxc.web.app para el bug real que
    # motivó esta corrección.
    es_nota_debito: bool
    fecha: date
    moneda: str
    monto_total: Decimal
    monto_sin_impuestos: Decimal
    estado: str  # draft | posted | cancel
    # Para NC/ND: factura original a la que se asocia (reversed_entry_id /
    # debit_origin_id). None para una factura normal (out_invoice sin ND).
    factura_origen_id: str | None = None
    # Equivalente USD a la tasa registrada en la factura (la compañía
    # factura en VES) -- mismo campo que usa _get_ventas_sync/map_factura
    # para el ratio de conversión seguro entre monedas. 0 si Odoo no lo
    # trae (factura muy antigua, moneda ya USD, etc.).
    monto_total_signed_usd: Decimal = Decimal("0")
    monto_sin_impuestos_signed_usd: Decimal = Decimal("0")
    # Fase 3 (plan de arquitectura de pagos, agosto 2026): "¿Ya se ha
    # retenido esta factura con el IVA?" -- account.move.wh_iva en Odoo.
    # Técnicamente mutable (cambia una vez cuando Odoo procesa la
    # retención, casi nunca se revierte) pero se trata como espejo igual
    # que el resto de esta clase -- a diferencia de amount_residual (que
    # cambia con CADA pago aplicado y necesita estar siempre fresco), un
    # atraso de hasta 5 minutos en este campo es aceptable. Reemplaza la
    # consulta en vivo que existía antes (_wh_iva_aplicado_por_orden).
    wh_iva_aplicado: bool = False


# --- 3.2c Entregas (espejo, sync-owned -- Fase 0 del plan de consolidación
# de fuentes, agosto 2026) ----------------------------------------------------
@dataclass
class Entrega:
    """Espejo de ``stock.picking`` (despachos salientes y devoluciones) --

    contenido INMUTABLE una vez "done": líneas/cantidades/fecha no cambian
    tras ese punto. Sincronizada con ``write_date`` PROPIO del picking (no
    del ``sale.order`` padre) -- una devolución procesada días después de
    la entrega original NO necesariamente actualiza el ``write_date`` de la
    orden, así que depender solo del sync de Órdenes puede perderla; este
    espejo la captura directamente por su propio delta.
    """

    entrega_id: str  # id de Odoo (stock.picking), como string
    so_id: str | None  # sale_id -- name de la SO asociada
    tipo: str  # picking_type_code: outgoing | incoming | internal
    fecha: date | None  # date_done -- None si aún no se completó
    estado: str  # state de Odoo: draft/waiting/confirmed/assigned/done/cancel
    es_devolucion: bool  # return_id set (picking de vuelta) o picking_type_code == incoming
    # Para una devolución: id del despacho saliente original que revierte.
    entrega_origen_id: str | None = None


# --- 3.2d Catálogo (espejo, sync-owned -- Fase 0 del plan de consolidación
# de fuentes, agosto 2026) ----------------------------------------------------
@dataclass
class Producto:
    """Espejo de ``product.product`` -- datos de referencia (volumen, peso,

    marca) usados hoy para el cálculo de litros y otras columnas que se
    piden en vivo repetidamente en varias páginas (Ventas, Reporte Diario).
    Cambia con poca frecuencia; se sincroniza igual que el resto por
    ``write_date`` delta, sin necesidad de trato especial.
    """

    producto_id: str
    codigo: str
    nombre: str
    marca: str
    volumen: Decimal
    peso: Decimal
    # Unidades por paleta -- de product.packaging (name="Paleta") en Odoo,
    # NO hardcodeado (pedido explícito del usuario, agosto 2026: ficha
    # descriptiva de presentaciones retroalimentada de Odoo). 0 si el
    # producto no tiene ese tipo de empaque definido.
    unidades_por_paleta: Decimal = Decimal("0")


# --- 3.2e Líneas de Factura (espejo, agosto 2026 -- Fase 4/5 del plan de
# consolidación de fuentes) --------------------------------------------------
@dataclass
class LineaFactura:
    """Espejo de ``account.move.line`` (líneas de producto de facturas/NC

    de cliente) -- contenido INMUTABLE una vez publicada la factura, igual
    criterio que ``Factura``. Cubre la mitad "factura" de la lógica de
    descuentos de línea que ``_leer_descuentos_lineas_odoo`` arma hoy en
    vivo (la mitad "orden" ya la cubre ``LineaOrden.nombre``/``subtotal``,
    agregados en el mismo esfuerzo). Solo líneas de producto
    (``display_type in [product, False]``) -- no líneas de sección/nota,
    que no tienen descuento ni monto.
    """

    linea_id: str  # id de Odoo (account.move.line), como string
    factura_id: str  # move_id -- calza Factura.factura_id
    nombre: str
    cantidad: Decimal
    precio_unitario: Decimal
    descuento: Decimal  # % de línea (campo discount de Odoo)
    subtotal: Decimal  # price_subtotal -- negativo en líneas "Descuento" aparte
    # id del producto vinculado (calza Producto.producto_id en Catálogo) --
    # verificado en vivo (agosto 2026): el patrón de línea "Descuento"
    # separada NO siempre trae la palabra "descuento" en el NOMBRE de la
    # línea (Odoo la auto-genera como "Discount 20.00%", en inglés) -- hay
    # que resolver el nombre del PRODUCTO vinculado (vía Catálogo), no el
    # de la línea, igual que hace la consulta en vivo original
    # (``product_id.name ilike 'descuento'``).
    producto_id: str = ""
    # Orden de origen de ESTA línea (``account.move.line.sale_line_ids`` ->
    # ``sale.order.line.order_id``), no de la factura entera -- una factura
    # puede consolidar líneas de VARIAS órdenes (Odoo lo permite; ``Factura.
    # so_id``/``OrdenVenta.factura_id`` son de un solo valor y no alcanzan
    # para ese caso). None si Odoo no la vinculó a ninguna línea de venta
    # (línea manual, anticipo, etc.) -- no todas las líneas de factura vienen
    # de una orden. Pedido del usuario (27-sep-2026, caso real: factura de
    # Corporacion JJP 2023 consolidando S00718 y S00700) -- con este campo se
    # puede repartir monto/descuento/pago entre las órdenes consolidadas
    # sumando las líneas que le corresponden a cada una, en vez de dejar la
    # factura sin dueño para ambas (que es lo que pasaba antes).
    so_id_linea: str | None = None


# --- 3.2f Líneas de Entrega (espejo, agosto 2026 -- Fase 5 del plan de
# consolidación de fuentes) --------------------------------------------------
@dataclass
class EntregaLinea:
    """Espejo de ``stock.move.line`` (líneas de producto de despachos) --

    contenido INMUTABLE una vez que el picking padre queda "done", igual
    criterio que ``Entrega``. Usado por Auditoría para detectar si se
    despachó un producto distinto o adicional al pedido (Check 5) --
    solo necesita existencia (qué producto salió en qué picking), no
    cantidades ni montos.
    """

    linea_id: str  # id de Odoo (stock.move.line), como string
    entrega_id: str  # picking_id -- calza Entrega.entrega_id
    producto_id: str  # product_id


# Fallback de marca configurable (Configuración > Ajustes generales, clave
# "marca_fallback"): no todos los productos tienen brand_id asignado en Odoo
# (los SINOCO sí, muchos GLOBAL OIL no) -- ``resolved_marca`` usa este valor
# cuando la línea no trae marca. Mutable a propósito: se actualiza una vez
# por request desde el config guardado (ver web/app.py y engine/runner.py),
# sin tener que enhebrar el repo por todo el motor solo para esto.
_MARCA_FALLBACK_DEFAULT = "GLOBAL OIL"


def set_marca_fallback(valor: str) -> None:
    global _MARCA_FALLBACK_DEFAULT
    if not isinstance(valor, str) or not valor.strip():
        return
    _MARCA_FALLBACK_DEFAULT = valor.strip()


def get_marca_fallback() -> str:
    return _MARCA_FALLBACK_DEFAULT


# --- 3.3 LineasOrden (espejo) -----------------------------------------------
@dataclass
class LineaOrden:
    linea_id: str
    so_id: str
    producto: str
    marca: str
    categoria: str
    cantidad: Decimal
    precio_unitario: Decimal
    # Cantidad realmente entregada (neta de devoluciones) — seguimiento visual.
    cantidad_entregada: Decimal = Decimal("0")
    descuento: Decimal = Decimal("0")
    # Subcategoría real de Odoo (2do nivel del path de categ_id, ej.
    # "Comercial/Elite" -> "Elite"). Vacío si el producto no tiene ese nivel.
    # Ver OdooClient._productos.
    subcategoria: str = ""
    # Presentación/envase REAL, parseada del NOMBRE del producto en Odoo (el
    # contenido entre paréntesis al final, ej. "... (1x6)" -> "1X6", "...
    # (Tambor)" -> "TAMBOR"). Vacío si el producto no la trae en el nombre
    # (ítems que no son de venta de lubricante). Ver OdooClient._productos.
    presentacion_odoo: str = ""
    # Nombre/descripción de la línea en Odoo y su subtotal con descuento ya
    # aplicado -- agregados agosto 2026 para el espejo de descuentos de
    # línea (Fase 4/5 del plan de consolidación de fuentes): ambos ya se
    # pedían en vivo por separado (sale.order.line.name/price_subtotal) en
    # _leer_descuentos_lineas_odoo para detectar el patrón de línea de
    # producto "Descuento" con price_subtotal negativo, que "descuento"
    # (el % de línea) solo no captura.
    nombre: str = ""
    subtotal: Decimal = Decimal("0")

    @property
    def resolved_marca(self) -> str:
        """Marca de la línea, o el fallback configurable si viene vacía/'*'."""
        m = str(self.marca or "").strip()
        if m and m != "*":
            return m
        return get_marca_fallback()

    @property
    def presentacion(self) -> str:
        """Presentación/envase de la línea -- prioriza el dato REAL traído

        de Odoo (``presentacion_odoo``); si no está disponible (línea sin
        ese dato, ej. backend Sheets legado), cae al guess binario anterior
        por categoría (Comercial -> "CAJA", Industrial -> "PAILA")."""
        if self.presentacion_odoo:
            return self.presentacion_odoo
        cat_u = str(self.categoria or "").strip().upper()
        if cat_u in ("COMERCIAL", "CAJA") or "CAJA" in cat_u or "COMERCIAL" in cat_u:
            return "CAJA"
        if cat_u == "TAMBOR" or "TAMBOR" in cat_u:
            return "TAMBOR"
        return "PAILA"

    @property
    def categoria_madre(self) -> str:
        """Categoría madre ('Comercial' o 'Industrial') de la línea -- ya es

        el dato real traído de Odoo en ``categoria`` (ver
        OdooClient._productos), esta propiedad solo lo expone con el nombre
        que usa el motor de matching."""
        return self.categoria or "Comercial"


# --- 3.4 Pagos (espejo) ------------------------------------------------------
@dataclass
class Pago:
    pago_id: str
    cliente_id: str
    monto: Decimal
    moneda: Moneda
    metodo_pago: str  # Ref -> MetodosPago.metodo_id
    fecha_pago: datetime
    vendedor_email: str
    numero_odoo: str = ""
    referencia: str = ""


# --- 3.5 MetodosPago (catálogo) ---------------------------------------------
@dataclass
class MetodoPago:
    metodo_id: str
    nombre: str
    moneda: Moneda
    tipo_tasa: TipoTasa
    es_contado: bool


# --- 3.6 SerieTasas (auditoría inmutable, append-only) ----------------------
@dataclass
class SerieTasa:
    timestamp: datetime
    tasa_bcv: Decimal
    tasa_binance: Decimal
    fuente: str
    es_heredada: bool = False
    capturada_ok: bool = True
    tasa_binance_manana: Decimal | None = None
    tasa_binance_tarde: Decimal | None = None
    tasa_binance_diario: Decimal | None = None
    diferencial_bcv_binance_pct: Decimal | None = None
    tasa_bcv_euro: Decimal | None = None


# --- 3.7 DescuentosProntoPago (configurable, pronto pago con días de gracia) ---
@dataclass
class DescuentoProntoPago:
    regla_id: str
    marca: str = "*"
    categoria: str = "*"
    unidad_medida: str = "USD"
    tipo_beneficio: str = "descuento"
    # "Ventana de pago" (reemplaza "Días de gracia"): desde cuándo se
    # cuentan los `ventana_pago_dias` de margen -- ver
    # engine/discounts.py::ventana_pago_vigente. Default "entrega" (no
    # "vencimiento"): el pronto pago premia pagar CERCA de la entrega, no
    # cerca del vencimiento del crédito -- usar "vencimiento" aquí anularía
    # el propósito del descuento por contado.
    ventana_pago_tipo: str = "entrega"
    ventana_pago_dias: int = 3
    porcentaje: Decimal = Decimal("0.05")
    monedas_aplicables: str = "*"  # "USD", "VES", "*"
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""  # "4", "5", "*"
    vigencia_desde: date = date(2026, 1, 1)
    vigencia_hasta: date | None = None
    activo: bool = True
    tipo_descuento: TipoDescuento = TipoDescuento.CONTADO
    # Pronto pago solo tiene sentido si ya existe al menos un abono
    # vinculado a la orden/factura (ver EngineInputs.abonos).
    requiere_pago_previo: bool = True
    # Cuál teórico debe estar CUBIERTO por lo pagado para que la regla
    # aplique -- "ves"/"usd"/"cualquiera" (default, septiembre 2026: la
    # orden tiene al menos un abono, sin importar si cubre uno u otro
    # teórico -- comportamiento previo a este campo). Ver
    # engine/discounts.py::_filtrar_por_pago_previo.
    pago_previo_moneda: str = "cualquiera"
    # "linea" (% solo sobre las líneas que hacen match) o "subtotal" (mismo %
    # sobre el subtotal completo de la orden) -- ver engine/discounts.py.
    aplica_a: str = "linea"
    descripcion: str = ""
    min_unidades: Decimal = Decimal("0")
    max_unidades: Decimal = Decimal("999999")
    monto_fijo: Decimal = Decimal("0")
    etiqueta: str = ""
    ventana_dias_tipo: str = "calendario"
    productos_excluidos: str = ""
    segmento_cliente: str = "*"
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: Decimal = Decimal("0")
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""


# Legacy Alias for backward compatibility
DescuentoMarcaCategoria = DescuentoProntoPago


# --- 3.7_vol DescuentosVolumen (configurable, volume pricing) ----------------
@dataclass
class DescuentoVolumen:
    regla_id: str
    marca: str = "*"
    categoria: str = "*"
    porcentaje: Decimal = Decimal("0.05")
    # El tramo va SIEMPRE en este par, y ``unidad_medida`` dice en qué se
    # cuenta (UNIDADES / LITROS / USD). Antes convivía con
    # ``litros_minimo``, que era el mismo dato con otro nombre: el
    # formulario escribía los dos y el motor los desempataba con una
    # cascada de fallbacks. En producción los 5 registros tenían el mismo
    # valor en ambos, así que el duplicado solo agregaba formas de
    # equivocarse. Ver migración de unificación de nombres.
    min_unidades: Decimal = Decimal("0")
    max_unidades: Decimal = Decimal("999999")
    unidad_medida: str = "UNIDADES"
    tipo_beneficio: str = "descuento"
    tipo_evaluacion: str = "orden"  # "orden", "acumulado" o "mes_calendario"
    dias_evaluacion: int = 30  # días para acumulado (0 = histórico total)
    vigencia_desde: date = date(2026, 1, 1)
    vigencia_hasta: date | None = None
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""
    activo: bool = True
    # Descuento por volumen depende de la cantidad de la orden, no de pagos.
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"
    aplica_a: str = "linea"
    descripcion: str = ""
    monto_fijo: Decimal = Decimal("0")
    etiqueta: str = ""
    ventana_pago_tipo: str = "no_aplica"
    ventana_pago_dias: int = 0
    ventana_dias_tipo: str = "calendario"
    monedas_aplicables: str = "*"
    filtro_historial: str = "todas"
    categorias_descuento: str = ""
    modo_desempate: str = "mayor_pct"
    productos_excluidos: str = ""
    segmento_cliente: str = "*"
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: Decimal = Decimal("0")
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""


# --- 3.7c PromocionPrimeraCompra (configurable, effective dating) -----------
@dataclass
class PromocionPrimeraCompra:
    regla_id: str
    tipo_beneficio: str = "producto"  # "producto", "porcentaje" o "monto_fijo"
    productos: str = ""  # Comma-separated list of product IDs/names
    valor: Decimal = Decimal("1")  # quantity for product, or percentage for porcentaje (e.g. 0.02)
    compra_minima: Decimal = Decimal("3")  # Comercial units threshold
    regalo_tipo: str = "solo_uno"  # "conjunto" o "solo_uno"
    vigencia_desde: date = date(2026, 1, 1)
    vigencia_hasta: date | None = None
    descuento_fallback: Decimal = Decimal("0.02")
    # Qué unidades CALIFICAN para ``compra_minima``. No confundir con
    # ``categorias_descuento``, que es sobre qué líneas se aplica el porcentaje.
    categorias_aplica: str = "Comercial"
    # Sobre qué líneas se aplica el porcentaje. Vacío = todas, que es lo que el
    # motor hacía siempre en la rama de reglas configuradas.
    categorias_descuento: str = ""
    marca: str = "GLOBAL OIL"
    categoria: str = "CAJA"
    unidad_medida: str = "CAJAS"
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""
    solo_primera_compra: bool = (
        False  # False = Recurrente (cada compra >= min), True = Solo 1era compra
    )
    activo: bool = True
    # Promoción de primera compra depende del historial del cliente, no de pagos.
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"
    # No cambia el cálculo (ya opera sobre "todas las líneas" o solo
    # Industrial según otra lógica) -- se guarda por consistencia de esquema.
    aplica_a: str = "linea"
    descripcion: str = ""
    etiqueta: str = ""
    ciclo_cliente: str = ""
    modo_escalado: str = "fijo"
    tope_unidades_regalo: Decimal = Decimal("0")
    ventana_pago_tipo: str = "no_aplica"
    ventana_pago_dias: int = 0
    ventana_dias_tipo: str = "calendario"
    monedas_aplicables: str = "*"
    productos_excluidos: str = ""
    segmento_cliente: str = "*"
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: Decimal = Decimal("0")
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""


# --- 3.7d DescuentoRecompra (configurable, recompra/recurrencia) -----------
@dataclass
class DescuentoRecompra:
    regla_id: str
    marca: str = "GLOBAL OIL"
    categoria: str = "CAJA"
    # Rango en el que aplica la regla, en la unidad de ``unidad_medida``
    # (Unidades / Litros / USD). Reemplaza a min_cajas/max_cajas, que eran
    # enteros y no admitían litros ni dólares con decimales -- ver la
    # migración c9e1f2a3b4d5.
    min_unidades: Decimal = Decimal("2")
    max_unidades: Decimal = Decimal("4")
    unidad_medida: str = "CAJAS"
    tipo_beneficio: str = "descuento"
    porcentaje: Decimal = Decimal("0.03")
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""
    vigencia_desde: date = date(2026, 4, 1)
    vigencia_hasta: date | None = None
    activo: bool = True
    # Recompra depende del historial de compras del cliente, no de pagos.
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"
    aplica_a: str = "linea"
    descripcion: str = ""
    # Ventana de recompra: aplica si la orden anterior del cliente está
    # totalmente pagada y la nueva orden llega dentro de la "Ventana de
    # pago" configurada (por defecto, "vencimiento" -- días de crédito
    # reales de esa orden anterior + ventana_pago_dias de margen). Ver
    # engine/discounts.py::ventana_pago_vigente. Reemplaza "Días de
    # gracia" (dias_gracia); "Días Ventana Recompra (legado)"
    # (dias_ventana) y "Máximo Usos / Mes" (max_usos_mes) se eliminan --
    # ya no aplican con la lógica actual (pedido explícito del usuario).
    ventana_pago_tipo: str = "vencimiento"
    ventana_pago_dias: int = 3
    monto_fijo: Decimal = Decimal("0")
    etiqueta: str = ""
    ventana_dias_tipo: str = "calendario"
    dias_max_post_pago: int = 0
    monedas_aplicables: str = "*"
    productos_excluidos: str = ""
    segmento_cliente: str = "*"
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: Decimal = Decimal("0")
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""


# --- 3.7g Fidelización -------------------------------------------------------
# Hubo aquí un dataclass ``DescuentoFidelizacion`` que estaba MUERTO: sin
# tabla en el esquema, sin método de repositorio y sin una sola lectura en
# el motor. Las reglas de fidelidad reales de producción
# (FID_SINOCO_5000L, FID_GLOBAL_2500L) viven en ``descuentos_volumen`` con
# ``tipo_evaluacion="acumulado"``, que sí está cableado por completo.
# Se eliminó al auditar el cableado de todas las reglas (septiembre 2026,
# a pedido del usuario): un modelo de configuración que nadie lee invita a
# creer que se puede configurar algo que en realidad no hace nada.
# Ver tests/test_cableado_reglas.py.


# --- 3.7e DescuentoProducto (configurable, promoción específica por producto) -
@dataclass
class DescuentoProducto:
    regla_id: str
    productos: str = "*"  # CSV de SKUs/IDs de producto o '*'
    marca: str = "*"
    categoria: str = "*"
    min_unidades: Decimal = Decimal("0")
    max_unidades: Decimal = Decimal("999999")
    unidad_medida: str = "CAJAS"
    tipo_beneficio: str = "descuento"
    porcentaje: Decimal = Decimal("0.05")
    monedas_aplicables: str = "*"
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""
    vigencia_desde: date = date(2026, 1, 1)
    vigencia_hasta: date | None = None
    activo: bool = True
    # Descuento por producto depende del producto/orden, no de pagos.
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"
    aplica_a: str = "linea"
    descripcion: str = ""
    monto_fijo: Decimal = Decimal("0")
    etiqueta: str = ""
    ventana_pago_tipo: str = "no_aplica"
    ventana_pago_dias: int = 0
    ventana_dias_tipo: str = "calendario"
    productos_excluidos: str = ""
    segmento_cliente: str = "*"
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: Decimal = Decimal("0")
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""


# --- 3.7f DescuentoDiferencialCambiario (configurable, diferencial camb) ----
@dataclass
class DescuentoDiferencialCambiario:
    regla_id: str
    # ``nombre`` se fusionó con ``descripcion`` (el campo común a todas las
    # reglas): eran el mismo dato con dos nombres, y solo esta tabla tenía
    # los dos. Al migrar, el nombre viejo pasó a descripcion donde estaba
    # vacía -- DIF_35_VES conservó así "35% Fijo VES a USD".
    tipo_diferencial: str = (
        "fijo_35_ves_usd"  # 'fijo_35_ves_usd' | 'equiparar_binance'
        # 'candidato_cierre_factura' fue el interruptor de la Bandeja 4
        # (candidatos a cierre de factura), retirada el 24-sep-2026: medida
        # contra producción, sus 40 candidatos de ese día resultaron
        # redundantes o directamente mal etiquetados frente a lo que la
        # regla automática (arriba) y Bandeja 2 ya calculan con precisión.
        # El motor ya la ignora (solo lee 'fijo_35_ves_usd'/'equiparar_
        # binance'); una fila vieja con este valor en la base es inerte.
    )
    # DERIVADO de ``tipo_diferencial``, que es el único que el motor lee.
    # Existía como un segundo selector en Configuración para el mismo
    # concepto, así que se podía guardar "fijo" en una regla
    # ``equiparar_binance`` sin que pasara nada. Se quitó del formulario;
    # la columna se conserva por lo histórico y se completa al guardar.
    tipo_calculo: str = "fijo"  # 'fijo' | 'variable' -- derivado
    porcentaje_fijo: Decimal = Decimal("0.35")
    marca: str = "*"
    categoria: str = "*"
    unidad_medida: str = "USD"
    tipo_beneficio: str = "descuento"
    monedas_aplicables: str = "*"
    listas_aplicables: str = "*"
    # Exclusión: "nunca a estas listas". Ver schema.listas_excluidas -- el
    # usuario razona las reglas así, y decir "nunca a USD" protege mejor
    # que enumerar lo permitido, porque una lista nueva no entra sin querer.
    listas_excluidas: str = ""
    monedas_excluidas: str = ""
    vigencia_desde: date = date(2026, 1, 1)
    vigencia_hasta: date | None = None
    activo: bool = True
    # Diferencial cambiario: por definición se calcula sobre un abono ya
    # vinculado (tasa del abono), requiere pago previo.
    requiere_pago_previo: bool = True
    pago_previo_moneda: str = "cualquiera"
    # No cambia el cálculo (se calcula por abono, no por línea) -- se guarda
    # por consistencia de esquema.
    aplica_a: str = "linea"
    descripcion: str = ""
    etiqueta: str = ""
    tope_usd: Decimal = Decimal("0")


# --- 3.8 ReglasRecurrencia (configurable, effective dating) ------------------
@dataclass
class ReglaRecurrencia:
    condicion: Condicion
    tipo_beneficio: TipoBeneficio
    valor: Decimal
    vigencia_desde: date
    vigencia_hasta: date | None = None
    activo: bool = True
    # Legado: recurrencia por historial, no depende de pagos.
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"
    aplica_a: str = "linea"
    descripcion: str = ""


# --- 3.8b Feriados (configurable) -------------------------------------------
@dataclass
class Feriado:
    fecha: date
    descripcion: str
    tipo: TipoFeriado


# --- 3.9 Vinculaciones (trabajo humano; el sync NUNCA la toca, salvo la
# excepción de abajo) --------------------------------------------------------
# Excepción: si el pago de una Vinculacion ya está reconciliado en Odoo
# contra una orden DISTINTA a `so_id` (caso simple, sin ambigüedad -- ver
# `cxc.web.app._resincronizar_vinculaciones_con_odoo`), el ciclo de sync SÍ
# actualiza `so_id` para igualar a Odoo -- Odoo siempre prevalece sobre una
# asignación manual vieja. `monto_aplicado` NO se toca (evita introducir
# discrepancias financieras derivadas; solo corrige a qué orden cuenta el
# pago). Cada corrección deja un rastro en BandejaAuditoria (qué decía
# antes, qué dice ahora).
@dataclass
class Vinculacion:
    vinc_id: str
    pago_id: str
    so_id: str
    monto_aplicado: Decimal
    hora_pago_confirmada: datetime
    tasa_bcv_aplicada: Decimal
    tasa_binance_aplicada: Decimal
    es_tasa_heredada: bool
    # Equivalentes congelados (3.9b) — calculados UNA vez, nunca recalculados.
    equiv_usd_bcv: Decimal | None = None
    equiv_usd_binance: Decimal | None = None
    equiv_ves_bcv: Decimal | None = None
    equiv_ves_binance: Decimal | None = None
    confirmado_por: str = ""
    timestamp_registro: datetime | None = None
    estado: EstadoVinculacion = EstadoVinculacion.PENDIENTE
    # Moneda del abono (derivada del Pago) — necesaria para la regla de mezcla.
    moneda_abono: Moneda = Moneda.VES
    # Ruta real estampada del abono (BCV / Binance / USD) — para mezcla y cierre.
    tipo_tasa_abono: TipoTasa = TipoTasa.N_A
    # Variante de tasa BCV usada (oficial USD vs. cruce EUR) cuando
    # tipo_tasa_abono es BCV — independiente de tipo_tasa_abono (esa distingue
    # BCV vs Binance como FUENTE; esta distingue cuál BCV).
    bcv_variante: str = "USD"


@dataclass(frozen=True)
class AplicacionConciliada:
    """Un pago aplicado a la factura de una orden, tal como lo hizo Odoo.

    Es la unidad real de la reconciliación: no "el pago 513", sino "los
    1.782.044,86 del pago 513 que fueron a la factura de S00214". Un mismo
    pago puede producir varias de estas contra órdenes distintas, y una
    misma orden puede recibir varias de pagos distintos -- los dos
    escenarios existen en producción (109 pagos repartidos entre varias
    facturas; 239 facturas pagadas con varios pagos).

    ``monto`` viene en la moneda del PAGO (``credit_amount_currency`` de
    ``account.partial.reconcile``), no en la de la factura: es lo que el
    cliente entregó realmente, que es la cifra con la que trabajan los
    equivalentes y las reglas de descuento.
    """

    pago_id: str
    so_id: str
    factura_id: str
    monto: Decimal
    moneda: Moneda
    fecha_pago: date


@dataclass(frozen=True)
class AplicacionSinOrden:
    """Un pago aplicado por Odoo a una factura de cliente SIN orden de venta.

    Facturas emitidas directo en Odoo, sin ``invoice_origin`` (fletes,
    servicios, cualquier cargo que no salió de una ``sale.order``). Son
    deuda del cliente igual que las de una orden, y el pago conciliado con
    ellas ya no está disponible para ninguna orden.

    Caso real (noviembre 2026, cliente TERA): los pagos 1814 y 2231 se
    conciliaron en Odoo contra dos facturas de flete, pero el Auto-FIFO los
    había asignado antes a órdenes del cliente y esas vinculaciones nunca se
    retiraban, porque «Odoo manda» solo miraba conciliaciones contra
    facturas de órdenes. Ver ``engine/pendientes_contra_odoo``.

    ``monto`` va en la moneda del PAGO, igual que ``AplicacionConciliada``.
    """

    pago_id: str
    factura_id: str
    monto: Decimal
    moneda: Moneda
    fecha_pago: date


# --- 3.10 BandejaFacturacion (salida del motor + trabajo humano) ------------
@dataclass
class BandejaFacturacion:
    so_id: str
    lista_aplicada: str
    precio_base_calculado: Decimal
    descuentos_detalle: list[DescuentoAplicado] = field(default_factory=list)
    total_descuentos: Decimal = Decimal("0")
    ncs_calculadas: Decimal = Decimal("0")
    total_motor: Decimal = Decimal("0")
    requiere_revision: bool = False
    candidata_a_cierre: bool = False
    aprobado_por: str | None = None
    estado: EstadoBandeja = EstadoBandeja.CALCULADO
    # Diferencial cambiario que la orden ya lleva metido en el precio de sus lineas. NO suma al
    # total de descuentos (la base ya lo trae); la validacion contra Odoo lo reconoce.
    diferencial_en_precio: Decimal = Decimal("0")
    # Tarea 3 (rediseño de Ventas) -- equivalentes/teóricos por lista,
    # calculados una vez por el motor (mismo precio_resolver que
    # precio_base_calculado) para que Ventas/Auditoría los lean sin
    # recalcular. Ver docs/REDISENO_DESCUENTOS_UNIFICADOS.md.
    equivalente_lista_usd: Decimal = Decimal("0")
    teorico_lista_ves: Decimal = Decimal("0")
    teorico_lista_usd: Decimal = Decimal("0")
    descuentos_teorico_ves: Decimal = Decimal("0")
    descuentos_teorico_usd: Decimal = Decimal("0")


@dataclass
class VentasTeorico:
    """Teórico VES/USD de una orden -- Fase 10, módulo Ventas.

    Punto de comparación FIJO (a diferencia de BandejaFacturacion, que se
    recalcula constantemente y salta órdenes ya facturadas): se calcula UNA
    vez por orden y no cambia salvo que ``usa_fallback_ves``/``_usd`` sea
    True (algún producto no tenía precio fijo en esa lista específica y se
    resolvió por fallback -- señal de que hay que re-verificar cuando esa
    lista se complete) O que ``lineas_fingerprint`` ya no coincida con las
    líneas actuales de la orden (alguien editó cantidades/productos en Odoo
    DESPUÉS de que se calculó el teórico -- hallazgo real, agosto 2026:
    orden S00792, el teórico quedó mostrando una línea de producto que ya
    no existía en la orden real, y cantidades viejas, porque nada disparaba
    un recalculo cuando la orden en sí cambiaba, solo cuando faltaba precio
    en una lista).
    """

    so_id: str
    teorico_ves: Decimal = Decimal("0")
    teorico_usd: Decimal = Decimal("0")
    descuentos_teorico_ves: Decimal = Decimal("0")
    descuentos_teorico_usd: Decimal = Decimal("0")
    lista_ves_id: str = ""
    lista_usd_id: str = ""
    usa_fallback_ves: bool = False
    usa_fallback_usd: bool = False
    calculado_en: datetime = field(default_factory=datetime.now)
    # Huella de las líneas de la orden al momento del cálculo (ver
    # ``engine.runner.fingerprint_lineas``) -- "" en filas viejas
    # (calculadas antes de este campo), que se tratan como desactualizadas
    # y se recalculan en el próximo ciclo para poblarla.
    lineas_fingerprint: str = ""


@dataclass
class DescuentoAplicado:
    """Un componente del desglose de descuentos (apilamiento aditivo).

    ``regla_id`` existe porque sin él no se puede auditar el motor. Lo pidió
    el usuario (septiembre 2026) al revisar por qué TERA recibía un
    descuento de volumen que nadie le otorgó: el detalle solo guardaba el
    ``origen`` ("volumen"), y con cinco reglas de volumen activas era
    imposible decir cuál de ellas lo produjo sin recalcular a mano.

    ``componentes`` cubre el caso de un descuento que suma VARIAS reglas
    -- volumen y producto apilan una regla por línea o por subtotal -- y
    lleva, por cada una, su id, su porcentaje y lo que aportó en monto.
    """

    origen: str  # 'recurrencia' | 'contado' | 'bcv_completo'
    descripcion: str
    monto: Decimal
    # La regla que lo produjo. Vacío solo cuando el descuento no nace de
    # una regla configurada (ej. el 2% de primera compra por defecto).
    regla_id: str = ""
    # Porcentaje que aplicó esa regla, como fracción (0.1204 = 12,04 %).
    porcentaje: Decimal | None = None
    # Monto sobre el que se calculó el porcentaje.
    base: Decimal | None = None
    # Desglose cuando intervino más de una regla: cada entrada trae
    # regla_id, descripcion, monto, porcentaje y base.
    componentes: list[dict[str, Any]] = field(default_factory=list)


# --- 3.11 Conciliacion (computada por la pieza 5) ---------------------------
@dataclass
class Conciliacion:
    so_id: str
    total_motor: Decimal
    monto_odoo: Decimal
    ncs_odoo: Decimal
    diferencia: Decimal
    resultado: ResultadoConciliacion
    revisado_por: str | None = None


# --- 3.12 ExclusionRegla (pares de descuentos mutuamente excluyentes) --------
@dataclass
class ExclusionRegla:
    """Par de tipos de descuento/promoción que no pueden aplicarse simultáneamente.

    Cuando ambos tienen valor > 0, se aplica el de mayor valor y el otro
    se anula para el cálculo del total de la bandeja de facturación.

    Valores válidos para regla_tipo_a / regla_tipo_b:
      'primera_compra', 'recurrencia', 'contado', 'volumen', 'bcv_completo'
    """

    regla_tipo_a: str
    regla_tipo_b: str
    activo: bool = True
    modo_resolucion: str = "mayor_monto"
