"""Cliente Odoo XML-RPC — solo lectura, delta por ``write_date`` (sección 2).

El ``ODOO_URL`` de ``.env`` (``lixie-dev-lubrika.odoo.com``) es PRODUCCIÓN, aunque el
nombre diga "dev": este cliente solo lee. Hoy no hay Odoo de prueba (ver docs/BANCOS.md).

Mapeo calibrado contra el duplicado de QA de Lubrikca (``qa1``, Odoo 18, ya no existe;
ver docs/ODOO_MAPEO.md):
  - SO identificada por ``name`` (S00553), no por id numérico.
  - ``vendedor_email`` = ``user_id.login`` (resuelto con 2ª consulta a res.users).
  - ``fecha_entrega`` = ``stock.picking.date_done`` del despacho saliente.
  - marca/categoría salen del PRODUCTO (``brand_id`` / raíz de ``categ_id``).
  - ``metodo_pago`` = ``journal_id`` (el diario lleva la identidad real).
  - ``es_primera_compra`` se calcula (primera SO del partner).

Diseño para testabilidad sin red:
  - ``map_*`` son PURAS: convierten un dict ya enriquecido en una dataclass.
  - ``OdooXmlRpcReader`` recibe un ``execute`` inyectable y hace el enriquecimiento
    (resolución de relaciones) con consultas batch. En tests se prueba con un
    ``execute`` falso que despacha por modelo.
"""

from __future__ import annotations

import json
import logging
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from ..config import OdooConfig
from ..decimal_utils import to_decimal
from ..models import (
    AplicacionConciliada,
    AplicacionSinOrden,
    Cliente,
    Entrega,
    EntregaLinea,
    Factura,
    LineaFactura,
    LineaOrden,
    Moneda,
    OrdenVenta,
    Pago,
    Producto,
)

logger = logging.getLogger("cxc.odoo")

ODOO_DATETIME_FMT = "%Y-%m-%d %H:%M:%S"
ODOO_DATE_FMT = "%Y-%m-%d"

# account.payment no tiene estado "posted" (ese existe en account.move). Sus
# estados validos son draft/in_process/paid/canceled/rejected; un pago
# confirmado/procesado queda en in_process o paid (ver docs/ODOO_MAPEO.md).
PAGO_ESTADOS_CONFIRMADOS = ["in_process", "paid"]


def so_ids_de_invoice_origin(invoice_origin: str) -> list[str]:
    """``invoice_origin`` puede nombrar MÁS de una orden.

    Bug real de producción (17-sep-2026): una factura que Odoo arma
    consolidando varias órdenes de venta guarda ``invoice_origin`` como los
    nombres separados por ``", "`` -- por ejemplo ``"S00718, S00700"``. Cada
    sitio que leía ese campo como si fuera un ``so_id`` único (la sync de
    aplicaciones conciliadas, la lectura de pagos conciliados en vivo) lo
    escribía tal cual en ``Vinculacion.so_id``, que SÍ tiene clave foránea
    contra ``ordenes_venta`` -- ninguna orden se llama "S00718, S00700", así
    que el INSERT violaba la restricción. Y como esas dos escrituras van en
    lote, la fila mala tumbaba a las demás del mismo ciclo: el demonio dejó
    de poder escribir Vinculaciones nuevas cada vez que ese pago entraba en
    el lote, cada cinco minutos, hasta que se corrigió esto.

    Devuelve la lista de nombres (uno solo en el caso normal). Repartir el
    monto de una factura consolidada entre las órdenes que la componen es
    una decisión de negocio que este helper NO toma -- ver el llamador.
    """
    return [s.strip() for s in (invoice_origin or "").split(",") if s.strip()]


def _m2o_id(value: Any) -> str:
    """Odoo devuelve many2one como ``[id, "nombre"]`` o ``False``."""
    if isinstance(value, list | tuple) and value:
        return str(value[0])
    if value in (False, None):
        return ""
    return str(value)


def _m2o_name(value: Any) -> str:
    if isinstance(value, list | tuple) and len(value) > 1:
        return str(value[1])
    if value in (False, None):
        return ""
    return str(value)


def _to_date(value: Any) -> Any:
    if value in (False, None, ""):
        return None
    return datetime.strptime(str(value)[:10], ODOO_DATE_FMT).date()


def _to_datetime(value: Any) -> datetime:
    """Tolera fecha pura (``YYYY-MM-DD``) o datetime de Odoo."""
    s = str(value)
    if len(s) <= 10:
        return datetime.strptime(s[:10], ODOO_DATE_FMT)
    return datetime.strptime(s[:19], ODOO_DATETIME_FMT)


def _dec(value: Any) -> Decimal:
    if value in (False, None, ""):
        return Decimal("0")
    return to_decimal(str(value))


def _ids_of(recs: list[dict[str, Any]], field: str) -> set[int]:
    """Conjunto de ids (int) de un campo many2one a lo largo de varios registros."""
    out: set[int] = set()
    for r in recs:
        raw = _m2o_id(r.get(field))
        if raw:
            out.add(int(raw))
    return out


def montos_reembolsados_en_pagos(
    execute: Callable[..., Any], move_ids: list[int]
) -> dict[int, Decimal]:
    """``move_id`` -> monto reembolsado, para pagos donde una devolución de

    sobrepago quedó registrada como una línea EXTRA dentro del MISMO
    asiento del pago (caso real, agosto 2026, cliente Inversiones Sai
    2006 -- el cliente pagó de más y la diferencia se le devolvió por
    banco, todo en un solo asiento manual en vez del flujo normal de
    Odoo "Registrar Pago" + conciliar).

    Detección genérica (no depende de nombres de cuenta, que pueden
    variar): CUALQUIER línea de CRÉDITO en el asiento cuya cuenta sea
    de tipo ``asset_cash`` (banco/efectivo real) es una devolución --
    un pago de cliente normal SIEMPRE debita ese tipo de cuenta (o la
    cuenta puente de "recibos pendientes", que es ``asset_current``,
    nunca ``asset_cash``), jamás la acredita. La cuenta por cobrar
    (``asset_receivable``) se excluye aparte porque ESA sí se acredita
    siempre, por la porción que de verdad se aplicó -- no es un
    reembolso.

    Multi-moneda: se suma ``amount_currency`` (la moneda PROPIA de la
    línea -- la del pago, no la de la compañía), nunca ``credit``
    directo -- ``credit``/``debit`` en ``account.move.line`` SIEMPRE
    están en moneda de la compañía (VES), así que para un pago en USD
    restar ``credit`` (VES) de ``amount`` (USD) mezclaría unidades sin
    convertir. ``amount_currency`` ya viene en la moneda de la línea
    (negativo en el lado crédito), lo mismo que ``Pago.monto``/
    ``account.payment.amount`` -- misma unidad, resta directa correcta.

    Función a nivel de módulo (antes método de ``OdooXmlRpcReader``, que
    delega acá) para que ``engine/balance.py`` pueda reusarla sin
    depender de la clase entera -- ver el hallazgo del 19-sep-2026: el
    balance comparaba el monto NETO de nuestro espejo contra el monto
    BRUTO de Odoo para pagos con un reembolso embebido, y eso salía como
    "tasa mal cargada" o "plata que falta" sin serlo.
    """
    if not move_ids:
        return {}
    lines = execute(
        "account.move.line",
        "search_read",
        [[["move_id", "in", move_ids], ["credit", ">", 0]]],
        {"fields": ["move_id", "account_id", "amount_currency"]},
    )
    if not lines:
        return {}
    account_ids = list(_ids_of(lines, "account_id"))
    tipos = {
        a["id"]: a.get("account_type")
        for a in execute(
            "account.account", "read", [account_ids], {"fields": ["id", "account_type"]}
        )
    }
    reembolsos: dict[int, Decimal] = {}
    for ln in lines:
        acc_id = _m2o_id(ln.get("account_id"))
        if not acc_id or tipos.get(int(acc_id)) != "asset_cash":
            continue
        move_id = int(_m2o_id(ln.get("move_id")))
        monto_linea = abs(_dec(ln.get("amount_currency")))
        reembolsos[move_id] = reembolsos.get(move_id, Decimal("0")) + monto_linea
    return reembolsos


def map_cliente(rec: dict[str, Any]) -> Cliente:
    """``name`` sale ``False`` (booleano de Odoo, NUNCA como ``str(False)`` --

    bug real detectado en S00768: el partner de la orden es un subcontacto
    -- ej. una dirección de entrega, ``type != "contact"`` -- sin nombre
    propio) para contactos hijos/direcciones sin nombre propio. En esos
    casos se usa ``commercial_partner_id`` (campo nativo de Odoo que
    resuelve SIEMPRE a la entidad comercial raíz -- la empresa/contacto
    principal, o el mismo partner si ya es la raíz), igual que hace Odoo en
    contabilidad para agrupar subcontactos bajo su empresa.
    """
    nombre = str(rec.get("name") or "").strip()
    if not nombre:
        nombre = _m2o_name(rec.get("commercial_partner_id"))
    return Cliente(
        cliente_id=str(rec["id"]),
        nombre=nombre,
        vendedor_email=str(rec.get("vendedor_email", "") or ""),
        wh_iva_agent=bool(rec.get("wh_iva_agent")),
        wh_iva_rate=float(rec.get("wh_iva_rate") or 75.0)
        if rec.get("wh_iva_rate") is not None
        else 75.0,
    )


_FECHAS_HISTORICAS_DATA: dict[str, str] = {}
try:
    _json_path = os.path.join(
        os.path.dirname(__file__), "..", "data", "fechas_historicas_ordenes.json"
    )
    if os.path.exists(_json_path):
        with open(_json_path, encoding="utf-8") as _f:
            _d = json.load(_f)
            _FECHAS_HISTORICAS_DATA = _d.get("fechas_por_numero", {})
except Exception:
    pass


def _resolve_fecha_orden(so_name: str, odoo_date_val: Any) -> date:
    """Retorna la fecha histórica del CSV si existe para la orden; si no, la fecha de Odoo."""
    if so_name and _FECHAS_HISTORICAS_DATA:
        digits = re.sub(r"[^\d]", "", str(so_name).strip())
        if digits:
            norm_key = str(int(digits))
            if norm_key in _FECHAS_HISTORICAS_DATA:
                try:
                    return date.fromisoformat(_FECHAS_HISTORICAS_DATA[norm_key])
                except Exception:
                    pass
    return _to_datetime(odoo_date_val).date()


def parse_payment_term_days(t_name: str) -> int:
    """Días de crédito otorgados según el nombre del payment term de Odoo.

    Usado para poblar ``OrdenVenta.dias_credito`` (Recompra -- ventana de
    días de crédito + gracia -- y la alerta de días de crédito máximo por
    volumen). Misma heurística de regex que ``web/app.py`` usa para el
    reporte de CxC (nombre suele ser "30 días"/"Contado"/"Immediate
    Payment")."""
    if not t_name:
        return 0
    t_low = t_name.lower().strip()
    if "immediate" in t_low or "contado" in t_low:
        return 0
    m = re.search(r"(\d+)\s*(dias|días|days|day|día)", t_low)
    return int(m.group(1)) if m else 0


def map_orden(rec: dict[str, Any]) -> OrdenVenta:
    estado_entrega = str(rec.get("delivery_status", "") or "")
    entregada_completa = estado_entrega == "full"
    # El plazo de contado solo arranca con la entrega completa.
    fecha_entrega = _to_date(rec.get("fecha_entrega")) if entregada_completa else None

    so_name = str(rec.get("name", ""))
    fecha_orden = _resolve_fecha_orden(so_name, rec.get("date_order"))

    return OrdenVenta(
        so_id=so_name,
        cliente_id=_m2o_id(rec.get("partner_id")),
        fecha=fecha_orden,
        fecha_entrega=fecha_entrega,
        monto_total=_dec(rec.get("amount_total")),
        lista_precios=_m2o_id(rec.get("pricelist_id")),
        vendedor_email=str(rec.get("vendedor_email", "") or ""),
        es_primera_compra=bool(rec.get("es_primera_compra", False)),
        # Bug real (agosto 2026, orden S00817/Michele Carfora Vigliotti):
        # ``invoice_status`` de Odoo puede volver a "to invoice" aunque YA
        # exista una factura real posteada (número de factura y de control
        # asignados) -- pasa cuando se corrige un descuento posterior a
        # facturar vía una Nota de Crédito creada con el asistente
        # "revertir" (``reversed_entry_id``), que Odoo usa como mecanismo
        # de corrección pero que dispara el mismo ``qty_invoiced``/
        # ``invoice_status`` que una reversión completa -- sin importar
        # que la factura original siga posted y con pago aplicado.
        # ``factura_id`` (resuelto aparte, por relación real de factura)
        # es la señal más confiable de que existe una factura real -- se
        # trata como suficiente además del criterio de Odoo, nunca en su
        # lugar (una orden puede seguir sin ninguna de las dos).
        facturada=str(rec.get("invoice_status", "")) == "invoiced" or bool(rec.get("factura_id")),
        factura_id=str(rec["factura_id"]) if rec.get("factura_id") else None,
        monto_facturado=None,  # lo computa la conciliación (USD vía tasa de factura)
        estado_orden=str(rec.get("state", "sale") or ""),
        estado_entrega=estado_entrega,
        entregada_completa=entregada_completa,
        tiene_devolucion=bool(rec.get("tiene_devolucion", False)),
        dias_credito=int(rec.get("dias_credito") or 0),
        odoo_order_id=int(rec["id"]) if rec.get("id") else None,
    )


_NUMERO_DE_FACTURA = re.compile(r"(?<!\d)(\d{8})(?!\d)")


def numeros_de_factura_en_referencia(ref: Any, propio: str = "") -> list[str]:
    """Numeros de factura de 8 digitos que aparecen en el campo ``ref`` de una NC manual.

    Las NC creadas a mano (sin «Revertir» en Odoo) no traen ``reversed_entry_id`` y quedaban sin
    orden: 7 NC por $2.567,62 el 8-oct-2026. En su referencia, la persona que la emite anota
    la factura a la que aplica (p. ej. ``00000535 |  Origen: S00571 CAP: ...``). Se excluye el
    numero de la propia NC.
    """
    if not ref:
        return []
    vistos: list[str] = []
    for n in _NUMERO_DE_FACTURA.findall(str(ref)):
        if n != propio and n not in vistos:
            vistos.append(n)
    return vistos


def map_factura_espejo(rec: dict[str, Any]) -> Factura:
    move_type = str(rec.get("move_type", "") or "out_invoice")
    debit_origin_id = _m2o_id(rec.get("debit_origin_id"))
    reversed_entry_id = _m2o_id(rec.get("reversed_entry_id"))
    # Verificado en vivo (ver _leer_notas_debito_odoo en cxc.web.app): las
    # notas de débito reales en Odoo 18 traen move_type == "out_debit"
    # (journal dedicado), NUNCA "out_invoice" -- debit_origin_id sigue
    # apuntando a la factura original en ambos casos.
    es_nota_debito = move_type == "out_debit"
    factura_origen_id = debit_origin_id or reversed_entry_id or None
    currency = rec.get("currency_id")
    moneda = currency[1] if isinstance(currency, list | tuple) and len(currency) > 1 else "USD"
    fecha_raw = rec.get("invoice_date") or rec.get("date")
    # fecha NOT NULL en el espejo -- invoice_date/date casi siempre vienen
    # seteados (Odoo los defaultea a hoy), pero un draft recién creado
    # podría no tenerlos todavía; hoy como fallback conservador en vez de
    # violar la restricción NOT NULL de la tabla.
    fecha = _to_date(fecha_raw) or date.today()
    return Factura(
        factura_id=str(rec["id"]),
        numero=str(rec.get("name", "") or ""),
        so_id=str(rec["invoice_origin"]) if rec.get("invoice_origin") else None,
        move_type=move_type,
        es_nota_debito=es_nota_debito,
        fecha=fecha,
        moneda=str(moneda),
        monto_total=_dec(rec.get("amount_total")),
        monto_sin_impuestos=_dec(rec.get("amount_untaxed")),
        estado=str(rec.get("state", "") or "draft"),
        factura_origen_id=factura_origen_id or None,
        monto_total_signed_usd=_dec(rec.get("amount_total_signed_usd")),
        monto_sin_impuestos_signed_usd=_dec(rec.get("amount_untaxed_signed_usd")),
        wh_iva_aplicado=bool(rec.get("wh_iva")),
    )


def map_entrega_espejo(rec: dict[str, Any]) -> Entrega:
    tipo = str(rec.get("picking_type_code", "") or "outgoing")
    return_id = _m2o_id(rec.get("return_id"))
    es_devolucion = bool(return_id) or tipo == "incoming"
    return Entrega(
        entrega_id=str(rec["id"]),
        so_id=str(_m2o_name(rec.get("sale_id"))) or None,
        tipo=tipo,
        fecha=_to_date(rec.get("date_done")),
        estado=str(rec.get("state", "") or "draft"),
        es_devolucion=es_devolucion,
        entrega_origen_id=return_id or None,
    )


def map_producto_espejo(
    rec: dict[str, Any], unidades_por_paleta: Decimal | None = None
) -> Producto:
    # "product_volume" (custom, litros de producto), NO "volume" (genérico
    # de logística/empaque de Odoo) -- verificado en vivo (agosto 2026,
    # producto 1034: volume=6.0 vs product_volume=5.67, campos genuinamente
    # distintos) que _get_ventas_sync/motor de descuentos usan
    # product_volume, no volume, para el cálculo de litros.
    volumen = _dec(rec.get("product_volume"))
    peso = _dec(rec.get("weight"))
    marca_info = rec.get("brand_id")
    marca = marca_info[1] if isinstance(marca_info, list | tuple) and len(marca_info) > 1 else ""
    return Producto(
        producto_id=str(rec["id"]),
        codigo=str(rec.get("default_code", "") or ""),
        nombre=str(rec.get("name", "") or ""),
        marca=str(marca),
        volumen=volumen,
        peso=peso,
        unidades_por_paleta=(
            unidades_por_paleta if unidades_por_paleta is not None else Decimal("0")
        ),
    )


def map_linea_factura(rec: dict[str, Any], so_id_linea: str | None = None) -> LineaFactura:
    move_raw = rec.get("move_id")
    factura_id = str(move_raw[0]) if isinstance(move_raw, list | tuple) else str(move_raw or "")
    return LineaFactura(
        linea_id=str(rec["id"]),
        factura_id=factura_id,
        nombre=str(rec.get("name", "") or ""),
        cantidad=_dec(rec.get("quantity")),
        precio_unitario=_dec(rec.get("price_unit")),
        descuento=_dec(rec.get("discount")),
        subtotal=_dec(rec.get("price_subtotal")),
        producto_id=_m2o_id(rec.get("product_id")),
        so_id_linea=so_id_linea,
    )


def map_entrega_linea(rec: dict[str, Any]) -> EntregaLinea:
    picking_raw = rec.get("picking_id")
    entrega_id = (
        str(picking_raw[0]) if isinstance(picking_raw, list | tuple) else str(picking_raw or "")
    )
    return EntregaLinea(
        linea_id=str(rec["id"]),
        entrega_id=entrega_id,
        producto_id=_m2o_id(rec.get("product_id")),
    )


def map_linea(rec: dict[str, Any]) -> LineaOrden:
    return LineaOrden(
        linea_id=str(rec["id"]),
        so_id=_m2o_name(rec.get("order_id")),  # nombre de la SO (calza OrdenesVenta.so_id)
        producto=_m2o_id(rec.get("product_id")),
        marca=str(rec.get("marca", "") or ""),
        categoria=str(rec.get("categoria", "") or ""),
        cantidad=_dec(rec.get("product_uom_qty")),
        precio_unitario=_dec(rec.get("price_unit")),
        cantidad_entregada=_dec(rec.get("qty_delivered")),
        descuento=_dec(rec.get("discount")),
        subcategoria=str(rec.get("subcategoria", "") or ""),
        presentacion_odoo=str(rec.get("presentacion_odoo", "") or ""),
        nombre=str(rec.get("name", "") or ""),
        subtotal=_dec(rec.get("price_subtotal")),
    )


def map_pago(rec: dict[str, Any]) -> Pago:
    moneda = Moneda.USD if _m2o_name(rec.get("currency_id")) == "USD" else Moneda.VES
    numero = str(rec.get("name") or _m2o_name(rec.get("move_id")) or "").strip()
    ref = str(rec.get("memo") or rec.get("payment_reference") or rec.get("ref") or "").strip()
    return Pago(
        pago_id=str(rec["id"]),
        cliente_id=_m2o_id(rec.get("partner_id")),
        monto=_dec(rec.get("amount")),
        moneda=moneda,
        metodo_pago=_m2o_id(rec.get("journal_id")),
        fecha_pago=_to_datetime(rec.get("date") or rec["fecha_pago"]),
        vendedor_email=str(rec.get("vendedor_email", "") or ""),
        numero_odoo=numero,
        referencia=ref,
    )


def map_factura(rec: dict[str, Any]) -> tuple[str, Decimal, Decimal]:
    """Mapea una factura/NC de Odoo a (so_id, monto_usd, ncs_usd).

    Usa ``amount_total_signed_usd`` (equivalente USD a la tasa registrada en la
    factura — la compañía factura en VES). ``out_refund`` (NC) suma a NCs.

    NO confundir con ``map_factura_espejo`` (más abajo): esta función es un
    helper de reconciliación puntual (usado por ``OdooFacturasReader``),
    aquella mapea el espejo inmutable completo de ``account.move`` para el
    sync incremental (``Factura`` de ``cxc.models``).
    """
    so_id = str(rec.get("invoice_origin", "") or "")
    usd = abs(_dec(rec.get("amount_total_signed_usd")))
    if str(rec.get("move_type", "")) == "out_refund":
        return so_id, Decimal("0"), usd
    return so_id, usd, Decimal("0")


ExecuteFn = Callable[[str, str, list[Any], dict[str, Any]], Any]


class OdooReader(ABC):
    """Interfaz de lectura delta. Implementaciones: XML-RPC o fakes de test."""

    @abstractmethod
    def changed_clientes(self, since: datetime | None) -> list[Cliente]: ...

    @abstractmethod
    def changed_ordenes(self, since: datetime | None) -> list[OrdenVenta]: ...

    @abstractmethod
    def changed_lineas(self, since: datetime | None) -> list[LineaOrden]: ...

    @abstractmethod
    def changed_pagos(self, since: datetime | None) -> list[Pago]: ...

    @abstractmethod
    def lineas_vigentes_por_orden(self, so_ids: list[str]) -> dict[str, set[str]]: ...

    # Facturas (Fase 0 del plan de consolidación de fuentes, agosto 2026):
    # NO @abstractmethod -- default "sin cambios" en vez de forzar a cada
    # fake/implementación de test a soportarlo. Solo OdooXmlRpcReader lo
    # sobrescribe con la lectura real.
    def changed_facturas(self, since: datetime | None) -> list[Factura]:
        return []

    # Entregas (Fase 0 del plan de consolidación de fuentes, agosto 2026):
    # mismo criterio que changed_facturas -- default "sin cambios".
    def changed_entregas(self, since: datetime | None) -> list[Entrega]:
        return []

    # Catálogo (Fase 0, agosto 2026): mismo criterio, default "sin cambios".
    def changed_catalogo(self, since: datetime | None) -> list[Producto]:
        return []

    # Líneas de Factura (Fase 4/5, agosto 2026): mismo criterio, default
    # "sin cambios".
    def changed_lineas_factura(self, since: datetime | None) -> list[LineaFactura]:
        return []

    # Líneas de Entrega (Fase 5, agosto 2026): mismo criterio, default
    # "sin cambios".
    def changed_entregas_lineas(self, since: datetime | None) -> list[EntregaLinea]:
        return []

    def changed_pagos_proveedores(self, since: datetime | None) -> list[dict[str, Any]]:
        return []

    def changed_compras_gastos(self, since: datetime | None) -> list[dict[str, Any]]:
        return []

    # Barrido de borrados: ids que Odoo TODAVÍA tiene de una tabla-espejo.
    # ``None`` = este lector no sabe contestarlo (fakes de test): el barrido
    # omite la tabla en vez de asumir que Odoo la tiene vacía.
    def ids_vigentes(self, tabla: str) -> set[str] | None:
        return None


class OdooXmlRpcReader(OdooReader):
    MODEL_PARTNER = "res.partner"
    MODEL_USERS = "res.users"
    MODEL_ORDEN = "sale.order"
    MODEL_LINEA = "sale.order.line"
    MODEL_PAGO = "account.payment"
    MODEL_PICKING = "stock.picking"
    MODEL_PRODUCT = "product.product"
    MODEL_MOVE = "account.move"
    MODEL_MOVE_LINE = "account.move.line"
    MODEL_STOCK_MOVE_LINE = "stock.move.line"

    def __init__(self, config: OdooConfig, execute: ExecuteFn | None = None) -> None:
        self._config = config
        self._execute = execute or _connect(config)

    @staticmethod
    def _delta(since: datetime | None) -> list[Any]:
        if since is None:
            return []
        from datetime import timedelta

        effective_since = since - timedelta(hours=48)
        return [["write_date", ">", effective_since.strftime(ODOO_DATETIME_FMT)]]

    def _search_read(
        self, model: str, domain: list[Any], fields: list[str]
    ) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = self._execute(
            model, "search_read", [domain], {"fields": fields}
        )
        return result

    def _read(self, model: str, ids: list[int], fields: list[str]) -> list[dict[str, Any]]:
        if not ids:
            return []
        result: list[dict[str, Any]] = self._execute(model, "read", [ids], {"fields": fields})
        return result

    # --- resolución de relaciones -------------------------------------------
    def _user_logins(self, user_ids: set[int]) -> dict[int, str]:
        recs = self._read(self.MODEL_USERS, sorted(user_ids), ["id", "name", "login"])
        return {int(r["id"]): str(r.get("name") or r.get("login") or "") for r in recs}

    # --- Clientes ------------------------------------------------------------
    def changed_clientes(self, since: datetime | None) -> list[Cliente]:
        # active_test=False: un contacto archivado en Odoo puede seguir
        # siendo referenciado por órdenes históricas (sale.order.partner_id
        # no se limpia al archivar el contacto) -- sin esto, un sync
        # completo (since=None) puede traer una orden cuyo cliente nunca
        # se sincroniza, violando la FK ordenes_venta.cliente_id.
        recs = self._execute(
            self.MODEL_PARTNER,
            "search_read",
            [self._delta(since)],
            {
                "fields": [
                    "id",
                    "name",
                    "user_id",
                    "wh_iva_agent",
                    "wh_iva_rate",
                    "commercial_partner_id",
                ],
                "context": {"active_test": False},
            },
        )
        uids = {int(_m2o_id(r.get("user_id"))) for r in recs if _m2o_id(r.get("user_id"))}
        logins = self._user_logins(uids)
        for r in recs:
            uid = _m2o_id(r.get("user_id"))
            r["vendedor_email"] = logins.get(int(uid), "") if uid else ""
        return [map_cliente(r) for r in recs]

    # --- OrdenesVenta --------------------------------------------------------
    def changed_ordenes(self, since: datetime | None) -> list[OrdenVenta]:
        recs = self._search_read(
            self.MODEL_ORDEN,
            self._delta(since),
            [
                "id",
                "name",
                "partner_id",
                "date_order",
                "amount_total",
                "pricelist_id",
                "user_id",
                "invoice_status",
                "delivery_status",
                "state",
                "payment_term_id",
            ],
        )
        if not recs:
            return []
        so_ids = [int(r["id"]) for r in recs]
        so_names = [str(r["name"]) for r in recs]
        partner_ids = _ids_of(recs, "partner_id")
        uids = _ids_of(recs, "user_id")

        logins = self._user_logins(uids)
        entregas = self._fechas_entrega(so_ids)
        primeras = self._primeras_compras(partner_ids)
        facturas = self._facturas_por_origen(so_names)
        con_devolucion = self._ordenes_con_devolucion(so_ids)

        for r in recs:
            uid = _m2o_id(r.get("user_id"))
            r["vendedor_email"] = logins.get(int(uid), "") if uid else ""
            r["fecha_entrega"] = entregas.get(int(r["id"]))
            partner = _m2o_id(r.get("partner_id"))
            r["es_primera_compra"] = bool(partner) and primeras.get(int(partner)) == str(r["name"])
            r["factura_id"] = facturas.get(str(r["name"]))
            r["tiene_devolucion"] = int(r["id"]) in con_devolucion
            r["dias_credito"] = parse_payment_term_days(_m2o_name(r.get("payment_term_id")))
        return [map_orden(r) for r in recs]

    def _ordenes_con_devolucion(self, so_ids: list[int]) -> set[int]:
        """Ids de SO con al menos un picking de devolución procesado (state == 'done')."""
        if not so_ids:
            return set()
        pickings = self._search_read(
            self.MODEL_PICKING,
            [
                ["state", "=", "done"],
                "|",
                ["return_id", "!=", False],
                ["picking_type_code", "=", "incoming"],
            ],
            ["id", "sale_id", "return_id", "origin"],
        )
        p_by_id = {p["id"]: p for p in pickings}
        res = set()
        for p in pickings:
            sid = _m2o_id(p.get("sale_id"))
            if sid and int(sid) in so_ids:
                res.add(int(sid))
            elif p.get("return_id"):
                ret_parent_id = (
                    p["return_id"][0] if isinstance(p["return_id"], list | tuple) else None
                )
                if ret_parent_id and ret_parent_id in p_by_id:
                    parent_p = p_by_id[ret_parent_id]
                    parent_sid = _m2o_id(parent_p.get("sale_id"))
                    if parent_sid and int(parent_sid) in so_ids:
                        res.add(int(parent_sid))
        return res

    def _fechas_entrega(self, so_ids: list[int]) -> dict[int, str]:
        """Mapa id de SO → fecha de entrega (date_done del despacho saliente)."""
        if not so_ids:
            return {}
        pickings = self._search_read(
            self.MODEL_PICKING,
            [["sale_id", "in", so_ids], ["picking_type_code", "=", "outgoing"]],
            ["sale_id", "date_done", "scheduled_date", "state"],
        )
        out: dict[int, str] = {}
        for p in pickings:
            sid = _m2o_id(p.get("sale_id"))
            if not sid:
                continue
            fecha = p.get("date_done") or p.get("scheduled_date")
            if not fecha:
                continue
            fecha_s = str(fecha)[:10]
            prev = out.get(int(sid))
            # Quedarse con la entrega más reciente si hay varias.
            if prev is None or fecha_s > prev:
                out[int(sid)] = fecha_s
        return out

    def _primeras_compras(self, partner_ids: set[int]) -> dict[int, str]:
        """Mapa partner → nombre de su SO más antigua (para es_primera_compra)."""
        if not partner_ids:
            return {}
        recs = self._search_read(
            self.MODEL_ORDEN,
            [["partner_id", "in", sorted(partner_ids)]],
            ["name", "partner_id", "date_order"],
        )
        primeras: dict[int, tuple[str, str]] = {}
        for r in recs:
            pid = _m2o_id(r.get("partner_id"))
            if not pid:
                continue
            fecha = str(r.get("date_order", ""))
            actual = primeras.get(int(pid))
            if actual is None or fecha < actual[1]:
                primeras[int(pid)] = (str(r["name"]), fecha)
        return {k: v[0] for k, v in primeras.items()}

    def _facturas_por_origen(self, so_names: list[str]) -> dict[str, str]:
        """Factura VIGENTE de cada orden.

        Bug real (auditoría de agosto 2026, casos Michele Carfora S00817 y
        Talleres Leo S00886): una orden puede tener varias facturas cuando
        se anula la primera con una Nota de Crédito por el total y se
        vuelve a facturar. Esta función pedía solo ``state = posted`` -- y
        una factura anulada SIGUE posteada, lo que cambia es su
        ``payment_state`` a ``reversed`` -- y después colapsaba todas las
        coincidencias en un dict, quedándose con una arbitraria.

        Resultado medido: 16 de 718 órdenes apuntaban a una factura
        anulada, entre ellas S00573 (1.362.751), S00479 (1.113.126) y
        S00294 (1.605.846). El sistema comparaba saldos y descuentos contra
        un documento que ya no existe comercialmente. Verificado que no era
        dato viejo: una llamada fresca devolvía igual la factura anulada.

        Ahora se descartan las anuladas y, si quedan varias, gana la más
        reciente. Una NC PARCIAL no anula: deja la factura en ``not_paid``
        o ``partial``, así que esa sigue siendo la vigente y no se pierde.

        Bug real (reportado por el usuario, 27-sep-2026, caso Corporacion
        JJP 2023 C.A): ``invoice_origin in so_names`` es una IGUALDAD --
        una factura que consolida varias órdenes trae
        ``invoice_origin = "S00718, S00700"``, que no calza con NINGÚN
        nombre exacto, así que esas órdenes quedaban con
        ``factura_id = None`` aunque sí tenían factura. Se agrega un
        ``OR`` con ``like ","`` (cualquier invoice_origin con coma, en
        todo el sistema -- consolidar es raro, el costo extra es bajo) y
        se resuelve cada nombre con ``so_ids_de_invoice_origin`` en vez de
        comparar el string crudo, así una orden consolidada SÍ encuentra
        su factura -- las dos (o más) que comparte con sus hermanas.
        """
        if not so_names:
            return {}
        recs = self._search_read(
            self.MODEL_MOVE,
            [
                "|",
                ["invoice_origin", "in", so_names],
                ["invoice_origin", "like", ","],
                ["move_type", "=", "out_invoice"],
                ["state", "=", "posted"],
            ],
            ["id", "invoice_origin", "payment_state"],
        )
        so_names_set = set(so_names)
        vigentes: dict[str, int] = {}
        for r in recs:
            origen = str(r.get("invoice_origin") or "")
            if not origen:
                continue
            if str(r.get("payment_state") or "") == "reversed":
                continue  # anulada por NC total
            fid = int(r["id"])
            for so_id in so_ids_de_invoice_origin(origen):
                if so_id not in so_names_set:
                    continue
                if fid > vigentes.get(so_id, 0):
                    vigentes[so_id] = fid
        return {so_id: str(fid) for so_id, fid in vigentes.items()}

    # --- Facturas (espejo inmutable, Fase 0 del plan de consolidación de
    # fuentes) -----------------------------------------------------------------
    def changed_facturas(self, since: datetime | None) -> list[Factura]:
        """Facturas/NC/ND de cliente (``account.move``, ``move_type`` de

        salida) cambiadas desde ``since``. Solo contenido inmutable --
        ``amount_residual`` NUNCA se lee aquí a propósito (varía con cada
        pago aplicado; eso sigue siendo dominio de Cobranza, en vivo). Se
        incluyen ``draft`` para que el espejo refleje una factura tan pronto
        se crea, no solo cuando se publica -- ``estado`` queda expuesto para
        que el consumidor decida si la usa o no.
        """
        recs = self._search_read(
            self.MODEL_MOVE,
            self._delta(since)
            # "out_debit" incluido -- ver map_factura_espejo: las notas de
            # débito reales de Odoo 18 usan ese move_type, no "out_invoice"
            # (bug real detectado y corregido en agosto 2026).
            + [["move_type", "in", ["out_invoice", "out_refund", "out_debit"]]],
            [
                "id",
                "name",
                "invoice_origin",
                "move_type",
                "invoice_date",
                "date",
                "currency_id",
                "amount_total",
                "amount_untaxed",
                "amount_total_signed_usd",
                "amount_untaxed_signed_usd",
                "state",
                "reversed_entry_id",
                "debit_origin_id",
                "wh_iva",
                "ref",
            ],
        )
        facturas = [map_factura_espejo(r) for r in recs]
        self._atribuir_nc_manuales(recs, facturas)
        return facturas

    def _atribuir_nc_manuales(self, recs: list[dict[str, Any]], facturas: list[Factura]) -> None:
        """Da factura origen a las NC manuales (sin ``reversed_entry_id``).

        Dos senales, de la mas fuerte a la mas debil:

        1. **La conciliacion contable**: la linea por cobrar de la NC esta conciliada
           (``account.partial.reconcile``) contra la factura a la que aplica. Es lo que Odoo
           mismo usa para saldar la factura, asi que no depende de lo que alguien escribio.
        2. **El numero de factura anotado en el ``ref``** de la NC.

        Solo se atribuye si la senal identifica UNA factura de cliente publicada: con duda, la NC
        queda sin atribuir (mejor sin orden que con la orden equivocada).
        """
        pendientes = [
            (r, f)
            for r, f in zip(recs, facturas, strict=True)
            if f.move_type == "out_refund" and not f.factura_origen_id
        ]
        if not pendientes:
            return
        por_conciliacion = self._facturas_conciliadas_con(
            [int(f.factura_id) for _, f in pendientes]
        )
        sin_resolver: list[tuple[dict[str, Any], Factura]] = []
        for r, f in pendientes:
            ids = por_conciliacion.get(int(f.factura_id), set())
            if len(ids) == 1:
                f.factura_origen_id = str(next(iter(ids)))
            else:
                sin_resolver.append((r, f))
        self._atribuir_por_referencia(sin_resolver)

    def _facturas_conciliadas_con(self, nc_ids: list[int]) -> dict[int, set[int]]:
        """``id de NC`` -> facturas de cliente publicadas contra las que esta conciliada."""
        try:
            lineas = self._search_read(
                self.MODEL_MOVE_LINE,
                [["move_id", "in", nc_ids], ["account_type", "=", "asset_receivable"]],
                ["id", "move_id", "matched_debit_ids", "matched_credit_ids"],
            )
            nc_por_linea = {int(ln["id"]): int(ln["move_id"][0]) for ln in lineas}
            parciales_ids = sorted(
                {
                    int(p)
                    for ln in lineas
                    for p in [*ln["matched_debit_ids"], *ln["matched_credit_ids"]]
                }
            )
            if not parciales_ids:
                return {}
            parciales = self._read(
                "account.partial.reconcile", parciales_ids, ["debit_move_id", "credit_move_id"]
            )
            pares: list[tuple[int, int]] = []  # (nc_id, id de la linea contraparte)
            for p in parciales:
                d, c = int(p["debit_move_id"][0]), int(p["credit_move_id"][0])
                if c in nc_por_linea:
                    pares.append((nc_por_linea[c], d))
                if d in nc_por_linea:
                    pares.append((nc_por_linea[d], c))
            if not pares:
                return {}
            contra = self._read(
                self.MODEL_MOVE_LINE, sorted({ln for _, ln in pares}), ["id", "move_id"]
            )
            move_de_linea = {int(ln["id"]): int(ln["move_id"][0]) for ln in contra}
            moves = self._read(
                self.MODEL_MOVE,
                sorted(set(move_de_linea.values())),
                ["id", "move_type", "state"],
            )
            validas = {
                int(m["id"])
                for m in moves
                if m["move_type"] == "out_invoice" and m["state"] == "posted"
            }
        except Exception as e:  # noqa: BLE001 -- sin la atribucion el sync sigue valiendo
            logger.warning("No se pudo leer la conciliacion de NC manuales: %s", e)
            return {}
        resultado: dict[int, set[int]] = {}
        for nc_id, linea in pares:
            mv = move_de_linea.get(linea)
            if mv in validas:
                resultado.setdefault(nc_id, set()).add(mv)
        return resultado

    def _atribuir_por_referencia(self, pendientes: list[tuple[dict[str, Any], Factura]]) -> None:
        pendientes_ref = [
            (f, numeros_de_factura_en_referencia(r.get("ref"), f.numero)) for r, f in pendientes
        ]
        numeros = sorted({n for _, ns in pendientes_ref for n in ns})
        if not numeros:
            return
        try:
            candidatas = self._search_read(
                self.MODEL_MOVE,
                [
                    ["name", "in", numeros],
                    ["move_type", "=", "out_invoice"],
                    ["state", "=", "posted"],
                ],
                ["id", "name"],
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("No se pudo resolver la factura origen de NC manuales: %s", e)
            return
        por_numero: dict[str, list[str]] = {}
        for c in candidatas:
            por_numero.setdefault(str(c["name"]), []).append(str(c["id"]))
        for f, ns in pendientes_ref:
            ids = {i for n in ns for i in por_numero.get(n, [])}
            if len(ids) == 1:
                f.factura_origen_id = next(iter(ids))

    # --- Entregas (espejo inmutable, Fase 0 del plan de consolidación de
    # fuentes) -----------------------------------------------------------------
    def changed_entregas(self, since: datetime | None) -> list[Entrega]:
        """Despachos/devoluciones (``stock.picking``) cambiados desde

        ``since``, por ``write_date`` PROPIO del picking (ver docstring de
        ``Entrega``) -- captura devoluciones procesadas después de la
        entrega original aunque la SO padre no se haya vuelto a tocar.
        """
        recs = self._search_read(
            self.MODEL_PICKING,
            self._delta(since) + [["picking_type_code", "in", ["outgoing", "incoming"]]],
            [
                "id",
                "sale_id",
                "picking_type_code",
                "date_done",
                "state",
                "return_id",
            ],
        )
        return [map_entrega_espejo(r) for r in recs]

    # --- Catálogo (espejo, Fase 0 del plan de consolidación de fuentes) -------
    def changed_catalogo(self, since: datetime | None) -> list[Producto]:
        """Productos (``product.product``) cambiados desde ``since`` --

        volumen/peso/marca, referencia de baja frecuencia de cambio usada
        hoy para litros y otras columnas que varias páginas piden en vivo
        por separado (Ventas, Reporte Diario). ``product_volume`` (NO
        ``volume``, ver ``map_producto_espejo``) es el campo real que usa
        ese cálculo.

        ``["active", "in", [True, False]]`` -- verificado en vivo (agosto
        2026): ``search_read`` excluye productos archivados por defecto,
        a diferencia del ``read`` por id explícito que usa la consulta en
        vivo de litros (``_get_ventas_sync``) -- sin este filtro, un
        producto descontinuado referenciado en una orden histórica
        desaparece silenciosamente del espejo y su litraje queda en 0.

        ``sale_ok`` (pedido explícito del usuario, agosto 2026): Odoo
        distingue productos de VENTA de los de compra/gasto con este
        campo -- sin filtrarlo, el catálogo/inventario mezclaba productos
        que Lubrikca nunca vende. Se mantiene el mismo filtro
        ``active in [True, False]`` de arriba (un producto de venta
        archivado sigue siendo relevante para órdenes históricas).

        ``product.packaging`` (mismo hallazgo, agosto 2026): "unidades por
        paleta" no vive en ``product.product`` -- es un modelo aparte,
        ``product.packaging`` con ``name="Paleta"``. Se consulta en un
        segundo ``search_read`` acotado a los productos de este batch
        (confirmado en vivo: coincide exacto con la ficha de referencia
        del usuario, ej. producto 1085/"0725": qty=150.0).
        """
        recs = self._search_read(
            self.MODEL_PRODUCT,
            self._delta(since) + [["active", "in", [True, False]], ["sale_ok", "=", True]],
            [
                "id",
                "default_code",
                "name",
                "product_volume",
                "weight",
                "brand_id",
                "list_price_usd",
            ],
        )
        if not recs:
            return []

        prod_ids = [r["id"] for r in recs]
        paleta_qty: dict[int, Decimal] = {}
        try:
            paletas = self._search_read(
                "product.packaging",
                [["product_id", "in", prod_ids], ["name", "=", "Paleta"]],
                ["product_id", "qty"],
            )
            for p in paletas:
                pid_info = p.get("product_id")
                pid = pid_info[0] if isinstance(pid_info, list | tuple) else pid_info
                if pid:
                    paleta_qty[int(pid)] = _dec(p.get("qty"))
        except Exception as e:
            logger.warning("No se pudo leer product.packaging (unidades por paleta): %s", e)

        return [map_producto_espejo(r, paleta_qty.get(r["id"])) for r in recs]

    # --- LineasFactura (espejo, Fase 4/5 del plan de consolidación de
    # fuentes) -- mitad "factura" de la lógica de descuentos de línea que
    # _leer_descuentos_lineas_odoo arma hoy en vivo. Solo líneas de
    # producto (display_type in [product, False]) -- secciones/notas no
    # tienen descuento ni monto.
    #
    # ``move_id.move_type`` -- mismo filtro que ``changed_facturas``, y por
    # el mismo motivo que ``changed_entregas_lineas`` filtra por
    # picking_type (ver su comentario). Medido en el Odoo de prueba
    # (septiembre 2026, Fase 1.3 del plan de blindaje): sin el filtro este
    # espejo traía 17.167 filas de las cuales 15.380 -- el 89,6% -- eran
    # líneas de facturas de PROVEEDOR, asientos de diario y movimientos de
    # pago, sin ninguna relación con la cuenta por cobrar. El único
    # consumidor de hoy se salvaba porque cruza contra ``invoice_ids`` y
    # descartaba el resto, así que ningún monto estaba mal; lo que se
    # arregla es el costo (sincronizar y cargar en memoria diez veces lo
    # necesario) y la trampa que quedaba armada para el próximo consumidor
    # que agregara sin ese cruce. ------------------------------------------
    def changed_lineas_factura(self, since: datetime | None) -> list[LineaFactura]:
        recs = self._search_read(
            self.MODEL_MOVE_LINE,
            self._delta(since)
            + [
                ["display_type", "in", ["product", False]],
                ["move_id.move_type", "in", ["out_invoice", "out_refund", "out_debit"]],
            ],
            [
                "id",
                "move_id",
                "name",
                "quantity",
                "price_unit",
                "discount",
                "price_subtotal",
                "product_id",
                "sale_line_ids",
            ],
        )
        # ``sale_line_ids`` (many2many, casi siempre 0 o 1 elemento por línea
        # de producto) apunta a la línea de venta de origen -- de ahí se saca
        # la ORDEN de origen de esa línea puntual, distinta de
        # ``move_id.invoice_origin`` (que nombra TODAS las órdenes de la
        # factura si Odoo consolidó varias, sin decir cuál línea es de cuál).
        # Pedido del usuario (27-sep-2026, caso real Corporacion JJP 2023,
        # factura consolidando S00718 y S00700): con esto se puede repartir
        # monto/descuento/pago por orden en vez de dejar la factura sin
        # dueño para ninguna de las dos.
        todos_los_ids_linea_venta = sorted(
            {int(sl_id) for r in recs for sl_id in (r.get("sale_line_ids") or [])}
        )
        so_por_linea_venta: dict[int, str] = {}
        if todos_los_ids_linea_venta:
            lineas_venta = self._read(
                "sale.order.line", todos_los_ids_linea_venta, ["id", "order_id"]
            )
            so_por_linea_venta = {
                int(lv["id"]): so for lv in lineas_venta if (so := _m2o_name(lv.get("order_id")))
            }
        return [
            map_linea_factura(
                r,
                so_id_linea=next(
                    (
                        so_por_linea_venta[int(sl_id)]
                        for sl_id in (r.get("sale_line_ids") or [])
                        if int(sl_id) in so_por_linea_venta
                    ),
                    None,
                ),
            )
            for r in recs
        ]

    # --- LineasEntrega (espejo, Fase 5 del plan de consolidación de
    # fuentes) -- usado por Auditoría (Check 5) para detectar si se
    # despachó un producto distinto o adicional al pedido. Filtrado a
    # picking_type "outgoing" -- verificado en vivo (agosto 2026): sin
    # este filtro, stock.move.line trae 6124 filas (traslados internos,
    # compras, manufactura); solo 1729 son despachos salientes, lo único
    # que este check necesita. Sin filtro de estado del picking padre --
    # el consumidor filtra por picking "done" contra el espejo Entrega,
    # mismo criterio que changed_entregas. ---------------------------------
    def changed_entregas_lineas(self, since: datetime | None) -> list[EntregaLinea]:
        recs = self._search_read(
            self.MODEL_STOCK_MOVE_LINE,
            self._delta(since) + [["picking_id.picking_type_id.code", "=", "outgoing"]],
            ["id", "picking_id", "product_id"],
        )
        return [map_entrega_linea(r) for r in recs]

    @staticmethod
    def _corte_borradores() -> datetime:
        from datetime import timedelta

        return datetime.utcnow() - timedelta(hours=48)

    # --- Barrido de borrados -------------------------------------------------
    # Pagos y líneas de factura usan el MISMO universo que su ``changed_*`` (un cobro
    # que dejó de estar confirmado, o una línea que ya no es de una factura de
    # cliente, no cuenta en el espejo); facturas y líneas de entrega usan un dominio
    # AMPLIO: solo se borra lo que Odoo ya no tiene bajo ningún concepto.
    def ids_vigentes(self, tabla: str) -> set[str] | None:
        dominios: dict[str, tuple[str, list[Any]]] = {
            # Un pago en BORRADOR solo cuenta como existente si se tocó hace poco: al
            # editar la fecha o la tasa de un pago ya conciliado, Odoo lo pasa a borrador
            # unos minutos (caso real S00913, 1-oct-2026, 14:22 a 14:23) y el barrido no
            # debe tratarlo como borrado. Pero los vendedores dejan borradores abandonados
            # y crean otro pago nuevo (decision del usuario, 7-oct-2026): un borrador sin
            # tocar hace mas de 48 h ya no cuenta y sale del espejo.
            "pagos": (
                self.MODEL_PAGO,
                [
                    "&",
                    ["payment_type", "=", "inbound"],
                    "|",
                    ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
                    "&",
                    ["state", "=", "draft"],
                    ["write_date", ">", self._corte_borradores().strftime(ODOO_DATETIME_FMT)],
                ],
            ),
            "facturas": (
                self.MODEL_MOVE,
                [["move_type", "in", ["out_invoice", "out_refund", "out_debit"]]],
            ),
            # Mismo universo que ``changed_lineas_factura`` (el espejo ya se limpio de
            # las lineas de proveedores y asientos de diario, 30-sep-2026).
            "lineas_factura": (
                self.MODEL_MOVE_LINE,
                [
                    ["display_type", "in", ["product", False]],
                    ["move_id.move_type", "in", ["out_invoice", "out_refund", "out_debit"]],
                ],
            ),
            "lineas_entrega": (self.MODEL_STOCK_MOVE_LINE, []),
        }
        if tabla not in dominios:
            return None
        modelo, dominio = dominios[tabla]
        return {str(r["id"]) for r in self._search_read(modelo, dominio, ["id"])}

    # --- LineasOrden ---------------------------------------------------------
    def changed_lineas(self, since: datetime | None) -> list[LineaOrden]:
        domain = self._delta(since) + [["display_type", "=", False]]
        recs = self._search_read(
            self.MODEL_LINEA,
            domain,
            [
                "id",
                "order_id",
                "product_id",
                "product_uom_qty",
                "price_unit",
                "qty_delivered",
                "discount",
                "name",
                "price_subtotal",
            ],
        )
        prod_ids = _ids_of(recs, "product_id")
        productos = self._productos(prod_ids)
        for r in recs:
            pid = _m2o_id(r.get("product_id"))
            marca, categoria, subcategoria, presentacion = (
                productos.get(int(pid), ("", "", "", "")) if pid else ("", "", "", "")
            )
            r["marca"] = marca
            r["categoria"] = categoria
            r["subcategoria"] = subcategoria
            r["presentacion_odoo"] = presentacion
        return [map_linea(r) for r in recs]

    def lineas_vigentes_por_orden(self, so_ids: list[str]) -> dict[str, set[str]]:
        """Ids de línea ACTUALMENTE activas en Odoo para cada SO dada.

        A diferencia de ``changed_lineas`` (delta por ``write_date``), esta
        consulta no tiene filtro de fecha -- una línea BORRADA en Odoo nunca
        aparece en un delta (no hay ``write_date`` de un registro que ya no
        existe), así que el espejo local nunca se enteraba de la eliminación
        y la línea quedaba fantasma para siempre (hallazgo real orden
        S00792, agosto 2026: producto sacado de la orden seguía apareciendo
        en el teórico). El caller usa el resultado para borrar del espejo
        local cualquier línea que ya no esté en este set.
        """
        if not so_ids:
            return {}
        recs = self._search_read(
            self.MODEL_LINEA,
            [["order_id.name", "in", so_ids], ["display_type", "=", False]],
            ["id", "order_id"],
        )
        vigentes: dict[str, set[str]] = {so_id: set() for so_id in so_ids}
        for r in recs:
            so_name = _m2o_name(r.get("order_id"))
            if so_name:
                vigentes.setdefault(so_name, set()).add(str(r["id"]))
        return vigentes

    def _productos(self, prod_ids: set[int]) -> dict[int, tuple[str, str, str, str]]:
        """Mapa producto → (marca, categoría raíz, subcategoría, presentación).

        categoría raíz = Comercial / Industrial (1er nivel del path de
        ``categ_id``). subcategoría = 2do nivel (ej. "Comercial/Elite" →
        "Elite"). presentación = contenido entre paréntesis al final del
        NOMBRE del producto (ej. "ELITE API SP SAE 0W-20 (1x6)" → "1X6";
        "... (Tambor)" → "TAMBOR") -- es la presentación/envase real que
        usa el negocio, vacía si el producto no la trae en el nombre (ej.
        ítems que no son de venta de lubricante: fletes, filtros, etc.).
        Todas usadas para afinar el match de reglas de descuento por debajo
        de Comercial/Industrial (ver engine/discounts.py).
        """
        recs = self._read(
            self.MODEL_PRODUCT, sorted(prod_ids), ["id", "name", "brand_id", "categ_id"]
        )
        out: dict[int, tuple[str, str, str, str]] = {}
        for r in recs:
            marca = _m2o_name(r.get("brand_id"))
            categoria_full = _m2o_name(r.get("categ_id"))
            categoria = ""
            subcategoria = ""
            if categoria_full:
                parts = [p.strip() for p in categoria_full.split("/")]
                if "Comercial" in parts:
                    categoria = "Comercial"
                elif "Industrial" in parts:
                    categoria = "Industrial"
                else:
                    # Fallback to first non-All part
                    non_all = [p for p in parts if p != "All"]
                    categoria = non_all[0] if non_all else parts[0]
                if categoria in parts:
                    idx = parts.index(categoria)
                    if idx + 1 < len(parts):
                        subcategoria = parts[idx + 1]
            presentacion = ""
            m = re.search(r"\(([^)]*)\)\s*$", str(r.get("name") or "").strip())
            if m:
                presentacion = m.group(1).strip().upper()
            out[int(r["id"])] = (marca, categoria, subcategoria, presentacion)
        return out

    # --- Pagos ---------------------------------------------------------------
    def _campo_ref_pago(self) -> str | None:
        try:
            disp = set(
                self._execute(self.MODEL_PAGO, "fields_get", [], {"attributes": ["string"]}) or {}
            )
        except Exception:
            return None
        return next((c for c in ("memo", "payment_reference", "ref") if c in disp), None)

    def _montos_reembolsados_en_pagos(self, move_ids: list[int]) -> dict[int, Decimal]:
        """``move_id`` -> monto reembolsado. Ver ``montos_reembolsados_en_pagos``

        (función de módulo): esta es la delegación de instancia, para no
        romper a los llamadores existentes que pasan ``self._execute``
        implícito.
        """
        return montos_reembolsados_en_pagos(self._execute, move_ids)

    def changed_pagos(self, since: datetime | None) -> list[Pago]:
        # Sin filtro por ``is_reconciled``. Estuvo en ``False`` mucho
        # tiempo y era la causa raíz de que el motor viera menos de un
        # tercio de la cobranza: en cuanto Odoo terminaba de reconciliar
        # un pago, el espejo dejaba de traerlo. Medido en producción
        # (septiembre 2026): 886 pagos conciliados invisibles, 95.939,80
        # USD y 69.341.862,59 VES sobre 461 órdenes. El efecto no era
        # dejar de cobrar -- Odoo cobraba igual -- sino que las reglas de
        # descuento evaluaban esas órdenes como si estuvieran a medio
        # pagar, y el cliente perdía descuentos que sí se ganó.
        #
        # Traerlos no infla el reparto FIFO: ``residual_disponible_por_
        # pago`` ya consulta ``amount_residual_currency`` en Odoo, y un
        # pago totalmente reconciliado reporta 0 disponible.
        domain = self._delta(since) + [
            ["payment_type", "=", "inbound"],
            ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
        ]
        campos_pago = [
            "id",
            "name",
            "partner_id",
            "amount",
            "currency_id",
            "journal_id",
            "date",
            "is_reconciled",
            "move_id",
        ]
        campo_ref = self._campo_ref_pago()
        if campo_ref:
            campos_pago.append(campo_ref)
        recs = self._search_read(self.MODEL_PAGO, domain, campos_pago)
        partner_ids = _ids_of(recs, "partner_id")
        vendedores = self._vendedor_por_partner(partner_ids)
        move_ids = [int(_m2o_id(r["move_id"])) for r in recs if r.get("move_id")]
        try:
            reembolsos = self._montos_reembolsados_en_pagos(move_ids)
        except Exception as e_reembolso:
            logger.warning("Error detectando reembolsos embebidos en pagos: %s", e_reembolso)
            reembolsos = {}
        pagos_validos: list[dict[str, Any]] = []
        for r in recs:
            pid = _m2o_id(r.get("partner_id"))
            if not pid:
                logger.warning(
                    "Pago %s (%s) sin partner_id en Odoo -- omitido del espejo CxC.",
                    r.get("id"),
                    r.get("name"),
                )
                continue
            r["vendedor_email"] = vendedores.get(int(pid), "")
            move_id_r = int(_m2o_id(r["move_id"])) if r.get("move_id") else None
            reembolso = reembolsos.get(move_id_r, Decimal("0")) if move_id_r else Decimal("0")
            if reembolso > 0:
                monto_neto = max(Decimal("0"), _dec(r.get("amount")) - reembolso)
                logger.warning(
                    "Pago %s: monto bruto %s, reembolso embebido %s en el mismo "
                    "asiento -- monto neto usado para FIFO/saldos: %s",
                    r.get("id"),
                    r.get("amount"),
                    reembolso,
                    monto_neto,
                )
                r["amount"] = monto_neto
            pagos_validos.append(r)
        return [map_pago(r) for r in pagos_validos]

    def pagos_por_id(self, pago_ids: list[str]) -> list[Pago]:
        """Los pagos indicados, sin pasar por la ventana delta.

        ``changed_pagos`` filtra por ``write_date`` de las últimas 48 h --
        correcto para el sync incremental, inútil para rescatar un pago
        que Odoo reconcilió hace meses y nunca entró al espejo. Y hace
        falta rescatarlo: ``vinculaciones.pago_id`` es una clave foránea
        contra ``pagos``, así que una Vinculación sobre un pago ausente ni
        siquiera se puede escribir.
        """
        ids = [int(p) for p in pago_ids if str(p).isdigit()]
        if not ids:
            return []
        campos_pago = [
            "id",
            "name",
            "partner_id",
            "amount",
            "currency_id",
            "journal_id",
            "date",
            "move_id",
        ]
        campo_ref = self._campo_ref_pago()
        if campo_ref:
            campos_pago.append(campo_ref)
        recs = self._read(
            self.MODEL_PAGO,
            sorted(set(ids)),
            campos_pago,
        )
        vendedores = self._vendedor_por_partner(_ids_of(recs, "partner_id"))
        pagos_validos: list[dict[str, Any]] = []
        for r in recs:
            pid = _m2o_id(r.get("partner_id"))
            if not pid:
                logger.warning(
                    "Pago %s (%s) sin partner_id en Odoo -- omitido del espejo CxC.",
                    r.get("id"),
                    r.get("name"),
                )
                continue
            r["vendedor_email"] = vendedores.get(int(pid), "")
            pagos_validos.append(r)
        return [map_pago(r) for r in pagos_validos]

    def changed_pagos_proveedores(self, since: datetime | None) -> list[dict[str, Any]]:
        """Pagos salientes a proveedores (``account.payment`` ``outbound`` confirmados)."""
        domain = self._delta(since) + [
            ["payment_type", "=", "outbound"],
            ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
        ]
        campos_base = [
            "id",
            "name",
            "partner_id",
            "amount",
            "currency_id",
            "journal_id",
            "date",
            "is_reconciled",
            "state",
            "move_id",
        ]
        campo_ref = self._campo_ref_pago()
        if campo_ref:
            campos_base.append(campo_ref)

        recs = self._search_read(self.MODEL_PAGO, domain, campos_base)
        partner_ids = sorted(_ids_of(recs, "partner_id"))
        vats: dict[int, str] = {}
        if partner_ids:
            partners = self._read(self.MODEL_PARTNER, partner_ids, ["id", "vat"])
            vats = {int(p["id"]): str(p.get("vat") or "") for p in partners}

        ahora = datetime.now()
        out: list[dict[str, Any]] = []
        for r in recs:
            pid_str = _m2o_id(r.get("partner_id"))
            pid_int = int(pid_str) if pid_str.isdigit() else None
            jid_str = _m2o_id(r.get("journal_id"))
            jid_int = int(jid_str) if jid_str.isdigit() else None
            mid_str = _m2o_id(r.get("move_id"))
            mid_int = int(mid_str) if mid_str.isdigit() else None
            moneda = "USD" if _m2o_name(r.get("currency_id")).upper() == "USD" else "VES"
            fecha_val = _to_date(r.get("date")) or ahora.date()
            out.append(
                {
                    "pago_id": str(r["id"]),
                    "numero_odoo": str(r.get("name") or f"PAGO-{r['id']}"),
                    "partner_odoo_id": pid_int,
                    "proveedor_nombre": _m2o_name(r.get("partner_id")),
                    "rif": vats.get(pid_int, "") if pid_int else "",
                    "monto": abs(_dec(r.get("amount"))),
                    "moneda": moneda,
                    "diario_id": jid_int,
                    "diario_nombre": _m2o_name(r.get("journal_id")),
                    "referencia": str(r.get(campo_ref) or "") if campo_ref else "",
                    "fecha_pago": fecha_val,
                    "estado_odoo": str(r.get("state") or "posted"),
                    "reconciliado": bool(r.get("is_reconciled")),
                    "move_id": mid_int,
                    "actualizado_en": ahora,
                }
            )
        return out

    def changed_compras_gastos(self, since: datetime | None) -> list[dict[str, Any]]:
        """Facturas de proveedor (``in_invoice``/``in_refund``) y asientos de gastos."""
        delta = self._delta(since)
        campos = [
            "id",
            "name",
            "move_type",
            "partner_id",
            "amount_total",
            "currency_id",
            "journal_id",
            "ref",
            "invoice_date",
            "invoice_date_due",
            "date",
            "state",
            "payment_state",
        ]
        recs_inv = self._search_read(
            self.MODEL_MOVE,
            delta
            + [
                ["move_type", "in", ["in_invoice", "in_refund"]],
                ["state", "in", ["draft", "posted"]],
            ],
            campos,
        )
        recs_ent = self._search_read(
            self.MODEL_MOVE,
            delta
            + [
                ["move_type", "=", "entry"],
                ["state", "in", ["draft", "posted"]],
                ["ref", "ilike", "S/N-GAS-"],
            ],
            campos,
        )
        por_id: dict[int, dict[str, Any]] = {}
        for r in [*recs_inv, *recs_ent]:
            mid = int(r["id"])
            por_id[mid] = r
        recs = list(por_id.values())
        partner_ids = sorted(_ids_of(recs, "partner_id"))
        vats: dict[int, str] = {}
        if partner_ids:
            partners = self._read(self.MODEL_PARTNER, partner_ids, ["id", "vat"])
            vats = {int(p["id"]): str(p.get("vat") or "") for p in partners}

        ahora = datetime.now()
        out: list[dict[str, Any]] = []
        for r in recs:
            pid_str = _m2o_id(r.get("partner_id"))
            pid_int = int(pid_str) if pid_str.isdigit() else None
            jid_str = _m2o_id(r.get("journal_id"))
            jid_int = int(jid_str) if jid_str.isdigit() else None
            mtype = str(r.get("move_type") or "in_invoice")
            ref_val = str(r.get("ref") or "")
            es_gasto = mtype == "entry" or ref_val.upper().startswith("S/N-GAS-")
            moneda = "USD" if _m2o_name(r.get("currency_id")).upper() == "USD" else "VES"
            fecha_val = _to_date(r.get("invoice_date")) or _to_date(r.get("date")) or ahora.date()
            fecha_venc = _to_date(r.get("invoice_date_due"))
            out.append(
                {
                    "move_id": str(r["id"]),
                    "numero_odoo": str(r.get("name") or f"MOVE-{r['id']}"),
                    "move_type": mtype,
                    "tipo_cxc": "gasto" if es_gasto else "factura_proveedor",
                    "partner_odoo_id": pid_int,
                    "proveedor_nombre": _m2o_name(r.get("partner_id")),
                    "rif": vats.get(pid_int, "") if pid_int else "",
                    "monto_total": abs(_dec(r.get("amount_total"))),
                    "moneda": moneda,
                    "diario_id": jid_int,
                    "diario_nombre": _m2o_name(r.get("journal_id")),
                    "referencia": ref_val,
                    "fecha_documento": fecha_val,
                    "fecha_vencimiento": fecha_venc,
                    "estado_odoo": str(r.get("state") or "posted"),
                    "estado_pago": str(r.get("payment_state") or ""),
                    "actualizado_en": ahora,
                }
            )
        return out

    def aplicaciones_conciliadas(
        self, so_names: list[str] | None = None
    ) -> list[AplicacionConciliada]:
        """Lo aplicado a facturas de órdenes. Ver ``aplicaciones_con_y_sin_orden``."""
        return self.aplicaciones_con_y_sin_orden(so_names)[0]

    def aplicaciones_con_y_sin_orden(
        self, so_names: list[str] | None = None
    ) -> tuple[list[AplicacionConciliada], list[AplicacionSinOrden]]:
        """Cómo repartió Odoo cada pago entre las facturas, con el monto real.

        Devuelve dos listas de la misma pasada (sin consultas extra): lo
        aplicado a facturas de órdenes y lo aplicado a facturas de cliente
        SIN orden (``invoice_origin`` vacío: fletes, servicios, cualquier
        cargo directo). Ver ``AplicacionSinOrden``.

        Fuente: ``account.partial.reconcile``, que es donde Odoo guarda la
        reconciliación pieza por pieza. Se recorre la cadena

            account.payment → su asiento → su línea por cobrar
              → partial.reconcile (lado crédito)
              → línea por cobrar de la factura (lado débito)
              → account.move → invoice_origin → sale.order

        y de cada partial se toma ``credit_amount_currency``: lo aplicado
        EN LA MONEDA DEL PAGO.

        Por qué no sirve ``reconciled_invoice_ids`` (lo que usaba
        ``pagos_conciliados_por_orden``): da la lista de facturas pero no
        cuánto fue a cada una, así que un pago repartido entre dos órdenes
        se contaba COMPLETO en las dos. Con ``partial.reconcile`` el
        reparto cuadra exacto -- verificado contra las 4 órdenes que
        salían por la regla 5 del árbol de CxC (S00584, S00638, S00105,
        S00428): los parciales suman 100,0 % del total de cada factura.

        Los asientos de diferencial cambiario también generan partials,
        pero no tienen ``account.payment`` detrás y quedan fuera por
        construcción: solo se parte de líneas de pagos reales.
        """
        pagos = self._search_read(
            self.MODEL_PAGO,
            [
                ["payment_type", "=", "inbound"],
                ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
            ],
            ["id", "move_id", "currency_id", "date"],
        )
        por_move: dict[int, dict[str, Any]] = {}
        for p in pagos:
            mid = _m2o_id(p.get("move_id"))
            if mid:
                por_move[int(mid)] = p
        if not por_move:
            return [], []

        lineas_pago = self._search_read(
            self.MODEL_MOVE_LINE,
            [
                ["move_id", "in", sorted(por_move)],
                ["account_type", "=", "asset_receivable"],
            ],
            ["id", "move_id"],
        )
        linea_a_pago: dict[int, dict[str, Any]] = {}
        for ln in lineas_pago:
            mid = _m2o_id(ln.get("move_id"))
            if mid and int(mid) in por_move:
                linea_a_pago[int(ln["id"])] = por_move[int(mid)]
        if not linea_a_pago:
            return [], []

        partials = self._search_read(
            "account.partial.reconcile",
            [["credit_move_id", "in", sorted(linea_a_pago)]],
            ["credit_move_id", "debit_move_id", "credit_amount_currency"],
        )
        if not partials:
            return [], []

        deb_ids = sorted({int(_m2o_id(pr["debit_move_id"])) for pr in partials})
        lineas_fact = self._read(self.MODEL_MOVE_LINE, deb_ids, ["id", "move_id"])
        linea_a_factura = {
            int(ln["id"]): int(_m2o_id(ln["move_id"]))
            for ln in lineas_fact
            if _m2o_id(ln.get("move_id"))
        }

        facturas = self._read(
            self.MODEL_MOVE,
            sorted(set(linea_a_factura.values())),
            ["id", "invoice_origin", "move_type", "state"],
        )
        # Una factura "posted" out_invoice normalmente nombra UNA orden. Cuando
        # Odoo consolida varias órdenes en una sola factura, invoice_origin las
        # nombra a todas separadas por ", " -- ver so_ids_de_invoice_origin.
        # Antes esas facturas se excluían por completo (repartir el pago entre
        # las órdenes era una decisión de negocio sin dato para tomarla). Ahora
        # se reparte por PESO DE LÍNEA (ver ``_pesos_por_so_de_facturas``):
        # cada línea de la factura sabe de qué orden vino (``sale_line_ids``),
        # así que se puede saber cuánto de la factura es de cada una. Pedido
        # del usuario (27-sep-2026, caso real Corporacion JJP 2023, factura
        # consolidando S00718 y S00700).
        facturas_multi_so: dict[int, list[str]] = {}
        factura_a_so: dict[int, str] = {}
        facturas_sin_orden: set[int] = set()
        for f in facturas:
            if not (f.get("state") == "posted" and f.get("move_type") == "out_invoice"):
                continue
            if not f.get("invoice_origin"):
                facturas_sin_orden.add(int(f["id"]))
                continue
            so_ids_f = so_ids_de_invoice_origin(str(f.get("invoice_origin") or ""))
            if len(so_ids_f) == 1:
                factura_a_so[int(f["id"])] = so_ids_f[0]
            elif len(so_ids_f) > 1:
                facturas_multi_so[int(f["id"])] = so_ids_f

        pesos_multi_so: dict[int, dict[str, Decimal]] = {}
        if facturas_multi_so:
            pesos_multi_so = self._pesos_por_so_de_facturas(facturas_multi_so)

        filtro = set(so_names) if so_names is not None else None
        salida: list[AplicacionConciliada] = []
        sin_orden: list[AplicacionSinOrden] = []
        for pr in partials:
            pago = linea_a_pago.get(int(_m2o_id(pr["credit_move_id"])))
            if not pago:
                continue
            factura_id = linea_a_factura.get(int(_m2o_id(pr["debit_move_id"])))
            if not factura_id:
                continue
            monto = _dec(pr.get("credit_amount_currency"))
            if monto <= 0:
                continue
            moneda = Moneda.USD if _m2o_name(pago.get("currency_id")) == "USD" else Moneda.VES
            fecha_pago = _to_datetime(pago.get("date")).date()

            if factura_id in facturas_sin_orden:
                sin_orden.append(
                    AplicacionSinOrden(
                        pago_id=str(pago["id"]),
                        factura_id=str(factura_id),
                        monto=monto,
                        moneda=moneda,
                        fecha_pago=fecha_pago,
                    )
                )
                continue

            so_id = factura_a_so.get(factura_id)
            if so_id:
                if filtro is not None and so_id not in filtro:
                    continue
                salida.append(
                    AplicacionConciliada(
                        pago_id=str(pago["id"]),
                        so_id=so_id,
                        factura_id=str(factura_id),
                        monto=monto,
                        moneda=moneda,
                        fecha_pago=fecha_pago,
                    )
                )
                continue

            pesos = pesos_multi_so.get(factura_id)
            if not pesos:
                continue
            for so_id_parte, peso in pesos.items():
                if filtro is not None and so_id_parte not in filtro:
                    continue
                monto_parte = (monto * peso).quantize(Decimal("0.000001"))
                if monto_parte <= 0:
                    continue
                salida.append(
                    AplicacionConciliada(
                        pago_id=str(pago["id"]),
                        so_id=so_id_parte,
                        factura_id=str(factura_id),
                        monto=monto_parte,
                        moneda=moneda,
                        fecha_pago=fecha_pago,
                    )
                )
        return salida, sin_orden

    def _pesos_por_so_de_facturas(
        self, facturas_multi_so: dict[int, list[str]]
    ) -> dict[int, dict[str, Decimal]]:
        """Qué fracción de cada factura (que consolida varias órdenes) le

        corresponde a cada una, según el peso de sus propias líneas
        (``price_subtotal``, sin impuestos -- la tasa de impuesto es la misma
        para todas las líneas de una factura de venta normal, así que la
        proporción no cambia si se mide con o sin impuestos).

        Si una factura no tiene NINGUNA línea resoluble a una de sus órdenes
        nombradas (dato faltante en Odoo, caso raro), se reparte en partes
        iguales entre las órdenes que ``invoice_origin`` nombra -- mejor un
        reparto aproximado y visible que dejar la factura entera sin dueño.
        """
        ids = sorted(facturas_multi_so)
        lineas = self._search_read(
            self.MODEL_MOVE_LINE,
            [
                ["move_id", "in", ids],
                ["display_type", "in", ["product", False]],
            ],
            ["move_id", "price_subtotal", "sale_line_ids"],
        )
        ids_linea_venta = sorted(
            {int(sl_id) for ln in lineas for sl_id in (ln.get("sale_line_ids") or [])}
        )
        so_por_linea_venta: dict[int, str] = {}
        if ids_linea_venta:
            lineas_venta = self._read("sale.order.line", ids_linea_venta, ["id", "order_id"])
            so_por_linea_venta = {
                int(lv["id"]): so for lv in lineas_venta if (so := _m2o_name(lv.get("order_id")))
            }

        subtotal_por_factura_so: dict[int, dict[str, Decimal]] = {}
        for ln in lineas:
            factura_id = int(_m2o_id(ln.get("move_id")))
            if factura_id not in facturas_multi_so:
                continue
            so_id = next(
                (
                    so_por_linea_venta[int(sl_id)]
                    for sl_id in (ln.get("sale_line_ids") or [])
                    if int(sl_id) in so_por_linea_venta
                ),
                None,
            )
            if not so_id or so_id not in facturas_multi_so[factura_id]:
                continue
            bucket = subtotal_por_factura_so.setdefault(factura_id, {})
            bucket[so_id] = bucket.get(so_id, Decimal("0")) + _dec(ln.get("price_subtotal"))

        pesos: dict[int, dict[str, Decimal]] = {}
        for factura_id, so_ids_f in facturas_multi_so.items():
            subtotales = subtotal_por_factura_so.get(factura_id, {})
            total = sum(subtotales.values(), Decimal("0"))
            if total > 0:
                pesos[factura_id] = {so: sub / total for so, sub in subtotales.items()}
            else:
                # Sin líneas resolubles -- reparto igualitario como último
                # recurso, y se deja aviso para que se revise.
                logger.warning(
                    "aplicaciones_conciliadas: factura %s consolida %s sin líneas "
                    "resolubles a ninguna -- reparto igualitario como aproximación.",
                    factura_id,
                    so_ids_f,
                )
                peso_igual = Decimal("1") / len(so_ids_f)
                pesos[factura_id] = {so: peso_igual for so in so_ids_f}
        return pesos

    def _vendedor_por_partner(self, partner_ids: set[int]) -> dict[int, str]:
        if not partner_ids:
            return {}
        partners = self._read(self.MODEL_PARTNER, sorted(partner_ids), ["id", "user_id"])
        uids = {int(_m2o_id(p.get("user_id"))) for p in partners if _m2o_id(p.get("user_id"))}
        logins = self._user_logins(uids)
        out: dict[int, str] = {}
        for p in partners:
            uid = _m2o_id(p.get("user_id"))
            out[int(p["id"])] = logins.get(int(uid), "") if uid else ""
        return out


def _connect(config: OdooConfig) -> ExecuteFn:  # pragma: no cover - red externa
    import xmlrpc.client

    class _TimeoutTransport(xmlrpc.client.Transport):
        def __init__(self, timeout: int = 30, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._timeout = timeout

        def make_connection(self, host: Any) -> Any:
            conn = super().make_connection(host)
            conn.timeout = self._timeout
            return conn

    class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
        def __init__(self, timeout: int = 30, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._timeout = timeout

        def make_connection(self, host: Any) -> Any:
            conn = super().make_connection(host)
            conn.timeout = self._timeout
            return conn

    es_https = str(config.url or "").strip().lower().startswith("https://")
    transport: xmlrpc.client.Transport = (
        _TimeoutSafeTransport(timeout=30) if es_https else _TimeoutTransport(timeout=30)
    )
    common = xmlrpc.client.ServerProxy(f"{config.url}/xmlrpc/2/common", transport=transport)
    uid = common.authenticate(config.db, config.username, config.password, {})
    if not uid:
        raise PermissionError("Autenticación Odoo fallida")
    models = xmlrpc.client.ServerProxy(f"{config.url}/xmlrpc/2/object", transport=transport)

    def execute(model: str, method: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        return models.execute_kw(config.db, uid, config.password, model, method, args, kwargs)

    return execute
