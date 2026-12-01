"""Motor de descuentos — lógica central (secciones 4.0–4.7).

Disparador neto-objetivo (no nominal), apilamiento aditivo, reselección de lista
por método (gana sobre lista especial), contado condicional a ventana de días
hábiles, BCV-completo, regla de mezcla → Binance y cierre híbrido.

El motor es una función PURA: recibe dataclasses, devuelve una
``BandejaFacturacion``. No conoce Sheets ni Odoo (eso lo cablea el runner).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from ..config import EngineConfig
from ..decimal_utils import q2
from ..models import (
    BandejaFacturacion,
    Condicion,
    DescuentoAplicado,
    DescuentoDiferencialCambiario,
    DescuentoMarcaCategoria,
    DescuentoProducto,
    DescuentoRecompra,
    DescuentoVolumen,
    EstadoBandeja,
    EstadoVinculacion,
    ExclusionRegla,
    Feriado,
    LineaOrden,
    MetodoPago,
    OrdenVenta,
    PromocionPrimeraCompra,
    ReglaRecurrencia,
    TipoBeneficio,
    TipoDescuento,
    Vinculacion,
)
from .business_days import fin_ventana_contado
from .effective_dating import (
    _excluida_por_lista,
    _excluida_por_moneda,
    _excluida_por_producto,
    _match_categoria,
    _match_lista,
    _match_marca,
    _match_producto_codigo,
    _vigente,
    descuento_producto_vigente,
    descuento_vigente,
    regla_recurrencia_vigente,
)
from .equivalents import (
    congelar_en_vinculacion,
    es_ruta_bcv_pura,
    valor_pagado_bcv_usd,
    valor_pagado_binance_usd,
    valor_pagado_usd,
    valor_pagado_ves_bcv,
)
from .price_resolver import PriceResolver

# Epsilon para comparar "alcanzó el neto" sin que el redondeo niegue un cierre.
_EPS = Decimal("0.01")


@dataclass
class EngineInputs:
    orden: OrdenVenta
    lineas: list[LineaOrden]
    # Cada abono: la vinculación (con equivalentes congelados) + su método.
    abonos: list[tuple[Vinculacion, MetodoPago]]
    descuentos: list[DescuentoMarcaCategoria]
    descuentos_volumen: list[DescuentoVolumen]
    reglas_recurrencia: list[ReglaRecurrencia]
    promociones_primera_compra: list[PromocionPrimeraCompra]
    feriados_tabla: list[Feriado]
    price_resolver: PriceResolver
    engine_config: EngineConfig
    fecha_calculo: date
    all_ordenes: list[OrdenVenta] = field(default_factory=list)
    exclusiones: list[ExclusionRegla] = field(default_factory=list)
    descuentos_recompra: list[DescuentoRecompra] = field(default_factory=list)
    descuentos_diferencial: list[DescuentoDiferencialCambiario] = field(default_factory=list)
    descuentos_producto: list[DescuentoProducto] = field(default_factory=list)
    # Volumen "acumulado" (DescuentoVolumen.tipo_evaluacion == "acumulado"):
    # otras órdenes del MISMO cliente (con sus líneas) para sumar litros/
    # cajas dentro de la ventana de la regla (dias_evaluacion), además de
    # esta orden. Vacío = el umbral se evalúa solo con esta orden (lo que
    # ya hacía el motor antes de este cableo).
    historial_cliente_lineas: list[tuple[OrdenVenta, list[LineaOrden]]] = field(
        default_factory=list
    )
    # Tarea 3 (auditoria reglas por lista): listas de precio (ids de Odoo)
    # configuradas en Configuración como VES/USD -- vacías = el matching de
    # "LISTAS_VES"/"LISTAS_USD" en listas_aplicables cae al default
    # hardcodeado de effective_dating._match_lista (comportamiento previo).
    valid_ves: list[str] = field(default_factory=list)
    valid_usd: list[str] = field(default_factory=list)
    # Pareo VES<->USD de listas de precios (decisión del usuario,
    # septiembre 2026). El teórico se compara contra la lista con la que
    # NACIÓ la orden, no contra una lista global: si nació en "Industrial
    # 3% VES", su teórico VES sale de esa lista y el USD de su par,
    # "Industrial 3% USD". Es simétrico -- una orden nacida en la lista
    # USD toma su teórico VES del par VES.
    #
    # Mapa ``id de lista -> id de su par``, en las dos direcciones. Una
    # lista sin par (o una orden sin lista, como las 54 que perdieron su
    # pricelist en Odoo) cae a la lista global configurada, que es el
    # comportamiento anterior -- así una lista nueva en Odoo nunca deja
    # órdenes sin teórico solo por no estar pareada todavía.
    pares_listas: dict[str, str] = field(default_factory=dict)
    # Vigencia de cada lista de precios: {"id": {"moneda", "desde", "hasta"}}.
    # Sirve para responder "¿cuál era la lista VES y cuál la USD el día que
    # nació ESTA orden?" -- ver ``listas_vigentes_en``.
    #
    # Regla del usuario (septiembre 2026): "para todos los periodos hay al
    # menos una lista para pagos en VES y otra lista para pagos en USD
    # [...] calcular los teóricos en función de la fecha en la que se generó
    # la orden (la fecha inicial porque a veces hay órdenes que se tienen
    # que modificar, pero deben mantener su lista original)".
    vigencias_listas: dict[str, dict[str, str]] = field(default_factory=dict)
    # Tarea 2 (Lista Histórica de Auditoría): si la orden cae en la
    # excepción histórica, el precio unitario de cada línea sale de este
    # mapa (codigo producto -> precio usd) en vez de la pricelist normal.
    orden_es_historica: bool = False
    historical_price_map: dict[str, dict[str, object]] = field(default_factory=dict)
    # Recompra (ventana = días de crédito reales de la orden anterior del
    # cliente + dias_gracia de la regla): la orden anterior más reciente
    # (misma cliente_id, fecha < la de esta orden) y SUS vinculaciones, para
    # poder verificar si quedó totalmente pagada. Calculado en
    # ``EngineRunner.build_inputs`` (necesita repo para las vinculaciones de
    # OTRA orden) -- ``discounts.py`` se queda puro, sin tocar el repo.
    orden_anterior_cliente: OrdenVenta | None = None
    orden_anterior_cliente_vincs: list[Vinculacion] = field(default_factory=list)
    # Objetivo de pago de esa orden anterior para el gate de Recompra:
    # su TEÓRICO neto de descuentos y con impuestos, en la referencia con
    # la que nació (decisión del usuario, septiembre 2026 -- "debe estar
    # pagada contra su teórico, que posteriormente debe coincidir con lo
    # facturado en Odoo con sus notas de crédito").
    #
    # Antes se exigía el ``amount_total`` crudo de Odoo, que es el precio
    # de lista SIN los descuentos que el cliente sí se ganó: de 382
    # órdenes anteriores con abono, solo 120 lo alcanzaban, y la mediana de
    # las que no llegaban era 71,8 %. None = sin teórico calculado, y el
    # gate cae al ``monto_total`` como antes.
    orden_anterior_objetivo: Decimal | None = None
    # Diferencial Cambiario, regla "Equiparar" (agosto 2026): True si el
    # CLIENTE de esta orden tiene, en Odoo, algún pago sin aplicar/conciliar
    # contra ninguna factura ("pago huérfano" -- mismo concepto que ya usa
    # el reporte CxC por Cliente), sin importar si ese huérfano pertenece a
    # esta orden u otra del mismo cliente. Bloquea la regla "Equiparar"
    # mientras haya CUALQUIER huérfano abierto (uno ya cerrado manualmente
    # vía ``pagos_huerfanos_cerrados`` no cuenta). Requiere datos EN VIVO de
    # Odoo para calcularse correctamente -- ``discounts.py`` se queda puro,
    # sin tocar Odoo/el repo, así que el default conservador es False (no
    # se otorga el descuento) cuando el llamador no puede determinarlo (ej.
    # ``EngineRunner.build_inputs``, que no tiene la data de conciliación
    # con Odoo que sí tiene ``get_reporte_saldos``).
    cliente_tiene_pagos_huerfanos: bool = False
    # Fraccion (0-1) del IVA que el cliente NO paga en efectivo porque es
    # agente de retencion (``wh_iva_rate`` / 100). 0 para un cliente normal.
    # Sirve para llevar lo PAGADO (que incluye IVA) a la misma base sin IVA
    # que ``precio_base`` en el Diferencial Cambiario -- ver ese bloque.
    retencion_iva_fraccion: Decimal = Decimal("0")
    # La base de los descuentos es el MONTO REAL de la orden: el precio de cada linea menos su
    # propio descuento de linea (decision del usuario, 8-oct-2026). Caso real: S00719 tiene un
    # 3% de descuento en cada linea, la orden vale 1.878,31 y no 1.936,40; la NC correcta fue el
    # 35% de 1.878,31. ``False`` deja el precio de lista bruto: es lo que usa el teorico de
    # Ventas (``ventas_teoricos``), que es el punto de comparacion de «lo que debio facturarse».
    base_con_descuento_de_linea: bool = True
    # Filtros transversales parametrizables de cartera/segmento y empaque Paleta.
    cliente_es_industrial: bool = False
    cliente_nombre: str = ""
    cliente_tiene_mora: bool = False
    ordenes_pagadas_ids: set[str] = field(default_factory=set)
    paletas_por_producto: dict[str, Decimal] = field(default_factory=dict)
    codigos_por_producto: dict[str, str] = field(default_factory=dict)
    exclusiones_reglas_orden: list[tuple[str, str]] = field(default_factory=list)

    @property
    def feriados(self) -> frozenset[date]:
        return frozenset(f.fecha for f in self.feriados_tabla)


@dataclass
class _Componentes:
    precio_base: Decimal
    pct_recompra: Decimal
    contado_proy: Decimal
    diferencial_cambiario: Decimal
    volumen: Decimal
    nc: Decimal
    detalle_recompra: DescuentoAplicado | None = None
    detalle_contado: DescuentoAplicado | None = None
    detalle_diferencial: DescuentoAplicado | None = None
    detalle_volumen: DescuentoAplicado | None = None
    detalle_nc: DescuentoAplicado | None = None
    flags: dict[str, bool] = field(default_factory=dict)
    # Regla de Pronto Pago (CONTADO) que más contribuyó al contado_proy --
    # su "Ventana de pago" decide si el contado se confirma (ver
    # calcular_factura). None si ninguna regla CONTADO matcheó.
    regla_contado_dominante: DescuentoMarcaCategoria | None = None
    producto: Decimal = Decimal("0")
    detalle_producto: DescuentoAplicado | None = None
    # Diferencial cambiario que la orden YA lleva metido en el precio de sus lineas (descuento de
    # linea puesto a mano para llevar el monto VES a la tasa Binance). No se le debe nada mas por
    # ese concepto (``diferencial_cambiario`` es 0), pero el diferencial SI aplica: excluye al
    # contado. Es la parte de la brecha medida contra el precio de lista.
    diferencial_en_precio: Decimal = Decimal("0")


_ReglaT = TypeVar("_ReglaT")


# Nombres canónicos de cada componente de descuento -- son las claves que usa
# ``calcular_factura`` para resolver exclusiones y las mismas que ofrece el
# <select> del panel "Exclusiones Mutuas de Descuentos" en Configuración.
COMPONENTES_DESCUENTO = (
    "primera_compra",
    "recurrencia",
    "contado",
    "contado_ves",
    "volumen",
    "bcv_completo",
    "producto",
)

# Bug real (auditoría agosto 2026, mismo patrón que el obsequio): las filas
# de ``exclusiones`` en producción no venían del panel de Configuración sino
# de un seed anterior, y guardaban un vocabulario distinto al que consume el
# motor -- 'promocion' en vez de 'primera_compra' y 'recompra' en vez de
# 'recurrencia'. ``calcular_factura`` resuelve exclusiones con
# ``if ta in valores and tb in valores``, así que la fila
# 'promocion' <-> 'recompra' NUNCA excluyó nada: quedó silenciosamente
# muerta desde que se creó. La fila 'volumen' <-> 'recompra' sí surtía
# efecto, pero solo de casualidad, por un caso especial hardcodeado con esos
# strings literales dentro de ``_calcular_componentes`` -- no por el camino
# general. Se normalizan los alias en el borde (lectura y guardado) para que
# ambos caminos vean siempre los nombres canónicos.
_ALIAS_COMPONENTES = {
    "promocion": "primera_compra",
    "promociones": "primera_compra",
    "primera": "primera_compra",
    "recompra": "recurrencia",
    "recurrente": "recurrencia",
    "pronto_pago": "contado",
    "diferencial": "bcv_completo",
    "diferencial_cambiario": "bcv_completo",
}


def normalizar_componente_descuento(nombre: str) -> str:
    """Nombre canónico del componente de descuento para ``nombre``.

    Devuelve el valor tal cual (en minúsculas, sin espacios) si ya es
    canónico o si no se reconoce -- no inventa un componente que no exista.
    Ver ``_ALIAS_COMPONENTES`` para el porqué de los alias.
    """
    limpio = (nombre or "").strip().lower()
    return _ALIAS_COMPONENTES.get(limpio, limpio)


def _pares_exclusion(exclusiones: list[ExclusionRegla]) -> set[tuple[str, str]]:
    """Pares (a, b) activos, canonizados y en ambos sentidos."""
    pares: set[tuple[str, str]] = set()
    for ex in exclusiones:
        if not getattr(ex, "activo", True):
            continue
        ta = normalizar_componente_descuento(ex.regla_tipo_a)
        tb = normalizar_componente_descuento(ex.regla_tipo_b)
        pares.add((ta, tb))
        pares.add((tb, ta))
    return pares


def _aplicar_exclusiones(
    valores: dict[str, Decimal], exclusiones: list[ExclusionRegla]
) -> dict[str, Decimal]:
    """Resuelve pares excluyentes según ``modo_resolucion``:
    - ``mayor_monto`` (default): conserva el de mayor valor en USD y anula el menor.
    - ``gana_a``: prevalece siempre ``regla_tipo_a``.
    - ``gana_b``: prevalece siempre ``regla_tipo_b``.
    - ``reevaluar_usd``: reevalúa ruta (ej. ``contado_ves`` <-> ``bcv_completo``), sin anular aquí.
    """
    resultado = dict(valores)
    for ex in exclusiones:
        if not ex.activo:
            continue
        modo = (ex.modo_resolucion or "mayor_monto").strip().lower()
        if modo == "reevaluar_usd":
            continue
        ta = normalizar_componente_descuento(ex.regla_tipo_a)
        tb = normalizar_componente_descuento(ex.regla_tipo_b)
        if ta not in resultado or tb not in resultado:
            continue
        va, vb = resultado[ta], resultado[tb]
        if va > 0 and vb > 0:
            if modo == "gana_a":
                resultado[tb] = Decimal("0")
            elif modo == "gana_b":
                resultado[ta] = Decimal("0")
            elif va >= vb:
                resultado[tb] = Decimal("0")
            else:
                resultado[ta] = Decimal("0")
    return resultado


def _filtrar_por_pago_previo(
    reglas: list[_ReglaT],
    tiene_pago: bool,
    cubre_ves: bool = True,
    cubre_usd: bool = True,
) -> list[_ReglaT]:
    """Tarea 1: excluye reglas con ``requiere_pago_previo=True`` cuando la
    orden/factura aún no tiene ningún abono vinculado (``inp.abonos`` vacío).

    Reglas sin el atributo (compatibilidad hacia atrás) se tratan como
    ``False`` -- no requieren pago previo.

    IMPORTANTE (distinción aclarada por el usuario, agosto 2026): esto es
    "pago previo de la orden ACTUAL" (Pronto Pago/Contado, Diferencial
    Cambiario) -- solo aplica si ESTA orden/factura ya tiene un abono.
    Recompra usa un concepto DISTINTO, no cubierto por este flag ni por
    ``ignorar_pago_previo``: exige que la orden ANTERIOR del cliente esté
    pagada por completo (ver ``orden_anterior_cliente``/``pagada_completo``
    en ``_calcular_componentes``), sin importar el estado de pago de la
    orden actual. Ambos casos comparten el mismo patrón de VISIBILIDAD
    teórica: una vez elegible, el descuento se proyecta mientras su propia
    ventana de pago (``ventana_pago_vigente``/``limite_ventana_pago``) siga
    vigente, y deja de proyectarse si venció -- Contado replica esto para
    el caso teórico sin abonos (ver bloque "Teórico sin abonos todavía" en
    ``_calcular_componentes``).

    ``pago_previo_moneda`` (septiembre 2026, pedido del usuario): además de
    "¿hay al menos un abono?", una regla puede exigir que lo pagado CUBRA
    (>=) el teórico de una moneda específica -- "ves" | "usd" |
    "cualquiera" (default, comportamiento previo: cualquier abono basta).
    ``cubre_ves``/``cubre_usd`` los calcula la llamadora (``_calcular_
    componentes``) una sola vez por invocación -- ver ahí la medición
    (mismo patrón que Diferencial Cambiario: cobertura a tasa BCV/Binance
    contra el precio de la lista VES/USD). En el camino teórico
    (``ignorar_pago_previo=True``) ambas llegan en ``True`` -- se proyecta
    el descuento como si el pago -- cuando llegue -- fuera a cubrir esa
    lista, igual que ya se ignora ``tiene_pago``.
    """
    if not tiene_pago:
        return [r for r in reglas if not getattr(r, "requiere_pago_previo", False)]
    out = []
    for r in reglas:
        if not getattr(r, "requiere_pago_previo", False):
            out.append(r)
            continue
        moneda = getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera"
        if moneda == "ves" and not cubre_ves:
            continue
        if moneda == "usd" and not cubre_usd:
            continue
        out.append(r)
    return out


# "Ventana de pago" (reemplaza "Días de gracia" -- pedido explícito del
# usuario, agosto 2026): en vez de un único número de días de gracia
# siempre relativo a un mismo punto fijo, la regla ahora elige DESDE
# CUÁNDO se cuentan esos días.
VENTANA_PAGO_TIPOS = ("entrega", "emision", "vencimiento", "no_aplica")


def limite_ventana_pago(
    tipo: str,
    dias: int,
    *,
    fecha_emision: date,
    fecha_entrega: date | None,
    dias_credito: int,
    dias_tipo: str = "calendario",
    feriados: frozenset[date] = frozenset(),
) -> date | None:
    """Fecha límite (inclusive) de una "Ventana de pago", o ``None`` si el

    tipo es "no_aplica"/vacío/desconocido (sin restricción por esta ventana).
    Soporta días ``"calendario"`` (default) o ``"habiles"`` (descontando fines
    de semana y feriados registrados).
    """
    if not tipo or tipo == "no_aplica" or tipo not in VENTANA_PAGO_TIPOS:
        return None
    if tipo == "emision":
        ancla = fecha_emision
    elif tipo == "entrega":
        ancla = fecha_entrega or fecha_emision
    else:  # "vencimiento"
        ancla = (fecha_entrega or fecha_emision) + timedelta(days=dias_credito)

    if (dias_tipo or "calendario").strip().lower() == "habiles":
        return fin_ventana_contado(ancla, max(0, int(dias)), feriados)
    return ancla + timedelta(days=dias)


def ventana_pago_vigente(
    tipo: str,
    dias: int,
    fecha_evaluacion: date,
    *,
    fecha_emision: date,
    fecha_entrega: date | None,
    dias_credito: int,
    dias_tipo: str = "calendario",
    feriados: frozenset[date] = frozenset(),
) -> bool:
    """True si, a ``fecha_evaluacion``, el descuento sigue dentro de su

    "Ventana de pago" configurada (en días calendario o hábiles).
    """
    limite = limite_ventana_pago(
        tipo,
        dias,
        fecha_emision=fecha_emision,
        fecha_entrega=fecha_entrega,
        dias_credito=dias_credito,
        dias_tipo=dias_tipo,
        feriados=feriados,
    )
    if limite is None:
        return True
    return fecha_evaluacion <= limite


# Nombres lógicos usados SOLO como fallback cuando EngineInputs no trae
# valid_usd/valid_ves poblados (tests que construyen EngineInputs a mano
# con un DictPriceResolver keyeado por estos strings). En producción real
# el runner SIEMPRE puebla valid_usd/valid_ves desde Configuración
# (valid_pricelists_usd/ves en _Meta) -- causa raíz confirmada del bug de
# orden 771: existían ``ENGINE_LISTA_USD``/``ENGINE_LISTA_BCV`` (env vars)
# como fuente PARALELA e independiente de "cuál es la lista USD/VES
# activa", desincronizada de Configuración -- apuntaban a la pricelist 4
# (inactiva, con los mismos precios que la lista VES id 5 por coincidencia
# histórica) en vez de la 8 (la lista USD real activa). Se eliminaron esas
# variables por completo -- Configuración (``valid_pricelists_usd/ves``)
# es ahora la ÚNICA fuente de verdad de qué pricelist es USD/VES.
logger = logging.getLogger(__name__)

_LISTA_USD_FALLBACK = "USD"
_LISTA_VES_FALLBACK = "BCV"

# Lista USD vigente durante la ventana de la Lista Histórica de Auditoría
# (Odoo pricelist id 7, "Pago USD Marzo" -- archivada hoy, superada por la
# 8, pero con reglas de precio fijo reales para ese período). Aclaratoria
# del usuario (agosto 2026, auditoría S00020): la Lista Histórica de
# Auditoría SOLO sustituye la lista VES en ese período/esas órdenes -- el
# teórico USD (y el precio real si la orden termina pagándose por la ruta
# USD) debe seguir usando la lista USD que correspondía entonces, NO el
# mismo precio de la lista histórica. Bug real corregido: antes
# ``_precio_unitario_linea`` devolvía el precio histórico para AMBAS listas
# (VES y USD) sin distinguir, y ``_lista_usd_activa`` devolvía la lista USD
# de HOY (id 8) en vez de la vigente para esa fecha.
_LISTA_USD_HISTORICA = "7"

# Id del 2 % de primera compra que aplica cuando no hay ninguna promoción
# configurada a la fecha de la orden. No es una regla de la tabla: es el
# respaldo histórico, y tiene nombre propio para que el desglose lo diga en
# vez de mostrarlo como "sin regla".
#
# El id VIEJO decía INDUSTRIAL, y el código aplicaba el 2 % a las líneas
# Industrial. Aclaración del usuario (11-sep-2026): **la regla es de Comercial**,
# solo primera compra, y solo si no se le dio otra promoción de primera compra.
# "Estaba configurada como un fallback de la regla de primera compra, pero
# parece que nunca funcionó bien."
#
# Medido antes de corregirlo, sobre las 119 órdenes que lo recibieron: la base
# Industrial suma 103.055,13 y la Comercial 37.111,82 — un 64 % menos. Y **85 de
# las 119 no tienen NI UNA línea Comercial**, así que no les correspondía nada.
# El id cambia para que el desglose viejo y el nuevo no se confundan.
# El id que llevaba el respaldo cableado, RETIRADO el 11-sep-2026 por decisión del
# usuario ("crea la regla nueva y elimina la vieja"). Se conserva el nombre porque
# las 119 filas de ``descuento_aplicado`` que ya existen lo tienen escrito, y un
# desglose histórico que no lo reconozca diría "sin regla" sobre algo que sí tuvo
# una.
#
# El 2 % ahora es una regla de la tabla: ``PRIMERA_COMPRA_COMERCIAL_2PCT``, que se
# crea con ``scripts/configurar_2pct_primera_compra.py``. Verificado antes de
# retirar el respaldo: las dos vías dan 742,24 USD sobre las 119 órdenes, con cero
# diferencias.
#
# CONSECUENCIA QUE HAY QUE TENER PRESENTE AL DESPLEGAR: sin el respaldo, si la regla
# NO está creada en la base, esas 119 órdenes dejan de recibir el 2 % y su deuda
# sube 742,24 USD. El script tiene que correr con el despliegue, no después.
_REGLA_FALLBACK_PRIMERA_COMPRA = "FALLBACK_PRIMERA_COMPRA_COMERCIAL_2PCT"


# ``categorias_descuento`` que significa "todas". Es el default (vacío) y los
# comodines que la pantalla puede dejar.
_CATEGORIAS_TODAS = frozenset({"", "*", "TODAS", "TODOS", "ALL", "GLOBAL"})


def _lineas_del_descuento(promos: list[Any], regla_id: str, lineas: list[Any]) -> list[Any]:
    """Las líneas sobre las que la regla que puso el porcentaje aplica su descuento."""
    elegida = next((p for p in promos if getattr(p, "regla_id", "") == regla_id), None)
    crudo = str(getattr(elegida, "categorias_descuento", "") or "") if elegida else ""
    pedidas = {c.strip().upper() for c in crudo.split(",") if c.strip()}
    excluidos_prod = str(getattr(elegida, "productos_excluidos", "") or "") if elegida else ""
    base_lineas = [
        ln
        for ln in lineas
        if not _excluida_por_producto(excluidos_prod, getattr(ln, "producto", ""))
    ]
    if not pedidas or pedidas & _CATEGORIAS_TODAS:
        return list(base_lineas)
    return [
        ln
        for ln in base_lineas
        if _match_categoria(
            crudo,
            getattr(ln, "categoria", ""),
            getattr(ln, "presentacion", ""),
            getattr(ln, "subcategoria", ""),
        )
    ]


def _normalizar_token_orden(valor: str) -> str:
    """Normaliza ``S01544``, ``01544``, ``SO1544`` o ``1544`` al mismo identificador."""
    s = str(valor or "").strip().upper().lstrip("#").strip()
    if s.startswith("SO") and s[2:].isdigit():
        return str(int(s[2:]))
    if s.startswith("S") and s[1:].isdigit():
        return str(int(s[1:]))
    if s.isdigit():
        return str(int(s))
    return s


def _cumple_filtros_cliente_y_cartera(regla: Any, inp: EngineInputs) -> bool:
    """Evalúa los filtros transversales de segmento, cliente/orden específica y cartera."""
    ordenes_raw = (getattr(regla, "ordenes_aplicables", "") or "").strip()
    if ordenes_raw and ordenes_raw != "*":
        tokens_ord = [_normalizar_token_orden(x) for x in ordenes_raw.split(",") if x.strip()]
        if (
            tokens_ord
            and "*" not in tokens_ord
            and _normalizar_token_orden(inp.orden.so_id) not in tokens_ord
        ):
            return False

    clientes_raw = (getattr(regla, "clientes_aplicables", "") or "").strip()
    if clientes_raw and clientes_raw != "*":
        tokens_cli = [x.strip().upper() for x in clientes_raw.split(",") if x.strip()]
        if tokens_cli and "*" not in tokens_cli:
            cid_u = str(inp.orden.cliente_id or "").strip().upper()
            cnom_u = str(inp.cliente_nombre or "").strip().upper()
            match_id = cid_u in tokens_cli or (
                cid_u.isdigit() and any(t.isdigit() and int(t) == int(cid_u) for t in tokens_cli)
            )
            match_nom = bool(cnom_u) and any(
                not t.isdigit() and t in cnom_u for t in tokens_cli
            )
            if not (match_id or match_nom):
                return False

    seg = (getattr(regla, "segmento_cliente", "*") or "*").strip().lower()
    if seg == "industrial" and not inp.cliente_es_industrial:
        return False
    if seg == "comercial" and inp.cliente_es_industrial:
        return False
    if getattr(regla, "exige_sin_mora", False) and inp.cliente_tiene_mora:
        return False
    return not (getattr(regla, "exige_sin_huerfanos", False) and inp.cliente_tiene_pagos_huerfanos)


def _cumple_moneda_regla(regla: Any, moneda_pago: str) -> bool:
    excl = getattr(regla, "monedas_excluidas", "") or ""
    if _excluida_por_moneda(excl, moneda_pago):
        return False
    aplicables = getattr(regla, "monedas_aplicables", "*") or "*"
    if aplicables and aplicables != "*":
        validas = [m.strip().upper() for m in str(aplicables).split(",") if m.strip()]
        if validas and "*" not in validas and moneda_pago.upper() not in validas:
            return False
    return True


def _aplicar_tope_regla(regla: Any, monto: Decimal) -> Decimal:
    tope = getattr(regla, "tope_usd", Decimal("0")) or Decimal("0")
    if tope > Decimal("0") and monto > tope:
        return tope
    return monto


def _calcular_aporte_monetario(regla: Any, base: Decimal, porcentaje: Decimal) -> Decimal:
    if base <= Decimal("0"):
        return Decimal("0")
    tipo_b = (getattr(regla, "tipo_beneficio", "descuento") or "descuento").strip().lower()
    if tipo_b == "monto_fijo":
        fijo = getattr(regla, "monto_fijo", Decimal("0")) or Decimal("0")
        bruto = min(base, max(Decimal("0"), fijo))
    else:
        bruto = base * porcentaje
    return _aplicar_tope_regla(regla, bruto)


def _unidades_por_paleta_producto(inp: EngineInputs, producto: str) -> Decimal:
    clave = str(producto or "").strip()
    if not clave:
        return Decimal("0")
    upp = inp.paletas_por_producto.get(clave, Decimal("0"))
    if upp > Decimal("0"):
        return upp
    try:
        return inp.price_resolver.unidades_por_paleta(clave)
    except Exception:
        return Decimal("0")


def _medir_linea_en_unidad(
    inp: EngineInputs,
    ln: LineaOrden,
    unidad: str,
    *,
    cantidad_override: Decimal | None = None,
) -> Decimal:
    """Convierte la cantidad efectiva de una línea a la unidad declarada por la regla:
    UNIDADES/CAJAS/PAILAS/TAMBORES, LITROS, USD (lista USD activa sin IVA) o PALETAS.
    """
    qty = cantidad_override if cantidad_override is not None else _cantidad_efectiva(inp, ln)
    if qty <= Decimal("0"):
        return Decimal("0")
    u = (unidad or "UNIDADES").strip().upper()
    if u in ("LITROS", "L"):
        try:
            vol_u = inp.price_resolver.volumen(ln.producto)
        except Exception:
            vol_u = Decimal("0")
        return qty * vol_u
    if u in ("USD", "DOLARES", "MONTO"):
        bruto_inp = replace(inp, base_con_descuento_de_linea=False)
        try:
            precio_usd = _precio_unitario_linea(bruto_inp, ln, _lista_usd_activa(inp))
        except KeyError:
            precio_usd = ln.precio_unitario
        return qty * precio_usd
    if u in ("PALETAS", "PALETA"):
        upp = _unidades_por_paleta_producto(inp, ln.producto)
        return (qty / upp) if upp > Decimal("0") else Decimal("0")
    return qty


def _lista_pareada(inp: EngineInputs, destino_usd: bool) -> str | None:
    """La lista del par que corresponde a la moneda pedida, o None.

    Parte de la lista de NACIMIENTO de la orden. Si esa lista está en el
    pareo, devuelve la del lado pedido: la propia si ya es de esa moneda,
    o su par si es de la otra. None cuando la orden no tiene lista, su
    lista no está pareada, o el par apunta a una lista que no está
    configurada -- el llamador cae entonces a la lista global.
    """
    nacimiento = str(inp.orden.lista_precios or "").strip()
    if nacimiento not in inp.pares_listas:
        # Solo las listas PAREADAS mandan sobre la global. Es deliberado:
        # las viejas (3, 4, 5, 7, 8, 9) quedaron archivadas y sin parear,
        # y sus ordenes conservan asi el teorico contra la lista global
        # con la que se calcularon en su momento -- 340 de 793. Sin esta
        # guarda, una orden nacida en la 3 pasaria a usar la 3 solo
        # porque la 3 figura entre las listas VES configuradas, y eso
        # reescribiria historia.
        return None
    validas = set(inp.valid_usd if destino_usd else inp.valid_ves)
    if nacimiento in validas:
        return nacimiento
    par = inp.pares_listas[nacimiento]
    return par if par in validas else None


def _lista_vigente_al_nacer(inp: EngineInputs, *, destino_usd: bool) -> str | None:
    """La lista de esa moneda que regía el día que nació la orden.

    ``None`` sin vigencias configuradas o sin fecha en la orden -- ahí manda
    el respaldo del llamador. La guarda de la fecha existe porque varias
    pruebas arman la orden con un objeto mínimo.
    """
    vigencias = getattr(inp, "vigencias_listas", None)
    if not vigencias:
        return None
    fecha = getattr(inp.orden, "fecha", None)
    if not isinstance(fecha, date):
        return None
    ves, usd = listas_vigentes_en(fecha, vigencias, _categoria_de_nacimiento(inp))
    return usd if destino_usd else ves


def _categoria_de_nacimiento(inp: EngineInputs) -> str:
    """"comercial" / "industrial" según la lista con la que nació la orden.

    Vacío si no se sabe -- ahí la búsqueda de vigencia no filtra por grupo.
    """
    vigencias = getattr(inp, "vigencias_listas", None) or {}
    info = vigencias.get(str(getattr(inp.orden, "lista_precios", "") or "").strip())
    return str((info or {}).get("categoria") or "")


def listas_vigentes_en(
    fecha: date, vigencias: dict[str, dict[str, str]], categoria: str = ""
) -> tuple[str | None, str | None]:
    """(lista VES, lista USD) que regían en ``fecha``, según la vigencia
    configurada de cada lista.

    Cada entrada trae ``moneda`` ("ves"/"usd") y el rango ``desde``/``hasta``
    en ISO; un extremo vacío es abierto. Si varias listas de la misma moneda
    cubren la fecha -- los períodos se solapan en los datos reales, porque
    una lista nueva convive un tiempo con la anterior -- gana la que arrancó
    más tarde, que es la vigente.

    ``categoria`` ("comercial" / "industrial") acota la búsqueda al grupo de
    la orden. Sin eso, en agosto de 2026 la lista 9 ("Industrial 3%", que
    arrancó el 11-ago) le ganaba a la 5 ("Precio USD Pago VES") solo por ser
    más nueva -- y no son períodos sucesivos, son grupos distintos que
    conviven.

    Devuelve ``None`` del lado que no tenga ninguna: el llamador decide el
    respaldo en vez de que esta función invente una lista.
    """
    cat = (categoria or "").strip().lower()
    mejor: dict[str, tuple[str, str]] = {}
    for lista_id, info in (vigencias or {}).items():
        # La Lista Histórica de Auditoría figura en el mapeo para que el
        # período quede completo y visible en Configuración, pero NO es una
        # pricelist de Odoo: no se puede resolver un precio contra ella. Su
        # id no es numérico, y por eso se saltea acá. Las órdenes de esa
        # ventana las atiende ``orden_es_historica``, que toma el precio VES
        # de ``precio_bcv_euro`` y el USD de la lista 7 -- ver
        # ``_precio_unitario_linea`` y ``historical_pricing``.
        if not str(lista_id).strip().isdigit():
            continue
        moneda = str(info.get("moneda") or "").lower()
        if moneda not in ("ves", "usd"):
            continue
        if cat and str(info.get("categoria") or "").strip().lower() != cat:
            continue
        desde = str(info.get("desde") or "")
        hasta = str(info.get("hasta") or "")
        # Una lista sin fecha de inicio NO es candidata. Sin esta guarda una
        # lista a medio configurar se lleva toda la historia: con
        # ``desde`` vacío el rango es abierto hacia atrás, así que las
        # listas de septiembre (que aún no tenían órdenes cuando se cargó
        # la vigencia) ganaban fechas de marzo. El respaldo del llamador es
        # mejor que una referencia inventada.
        if not desde:
            continue
        iso = fecha.isoformat()
        if iso < desde:
            continue
        if hasta and iso > hasta:
            continue
        previo = mejor.get(moneda)
        if previo is None or desde > previo[1]:
            mejor[moneda] = (str(lista_id), desde)
    return (
        mejor["ves"][0] if "ves" in mejor else None,
        mejor["usd"][0] if "usd" in mejor else None,
    )


def _lista_usd_activa(inp: EngineInputs) -> str:
    """Id de pricelist USD contra la que se calcula el teórico.

    Primero la lista de nacimiento vía el pareo (ver ``_lista_pareada`` y
    ``EngineInputs.pares_listas``); si no hay par, la primera lista USD
    configurada, que es el comportamiento anterior.

    Para órdenes de la ventana histórica (``orden_es_historica``), la
    lista USD vigente ENTONCES era la 7 ("Pago USD Marzo"), no la lista
    USD configurada hoy -- ver ``_LISTA_USD_HISTORICA``. Esa excepción
    gana sobre el pareo: son órdenes anteriores a que existiera.
    """
    if inp.orden_es_historica:
        return _LISTA_USD_HISTORICA
    pareada = _lista_pareada(inp, destino_usd=True)
    if pareada:
        return pareada
    # Sin par configurado, la referencia es la lista USD que REGÍA el día
    # que nació la orden -- no la primera de la lista de configuradas, que
    # es la de hoy y compara una orden de marzo contra precios de
    # septiembre. Ver ``listas_vigentes_en``.
    usd_vigente = _lista_vigente_al_nacer(inp, destino_usd=True)
    if usd_vigente:
        return usd_vigente
    return inp.valid_usd[0] if inp.valid_usd else _LISTA_USD_FALLBACK


def _lista_ves_activa(inp: EngineInputs) -> str:
    """Id de pricelist VES contra la que se calcula el teórico.

    Misma regla que ``_lista_usd_activa`` del lado VES: la lista de
    nacimiento vía el pareo, y si no hay par, la primera VES configurada.
    """
    pareada = _lista_pareada(inp, destino_usd=False)
    if pareada:
        return pareada
    ves_vigente = _lista_vigente_al_nacer(inp, destino_usd=False)
    if ves_vigente:
        return ves_vigente
    return inp.valid_ves[0] if inp.valid_ves else _LISTA_VES_FALLBACK


def _determinar_lista(inp: EngineInputs, pura_bcv: bool) -> str:
    """Paso 1 (sección 4.2): la base de precio es la PISTA NATIVA de la

    orden -- la familia de lista (VES o USD) en la que nació --, sin
    importar en qué moneda se terminó pagando. Sin abonos aún, se usa la
    lista de nacimiento cruda como techo provisional (sin cambios).

    Bug real (reportado por el usuario, 27-sep-2026, casos reales SJMG
    S00061 vs Comercializadora 1108 S00811): esta función usaba
    ``pura_bcv`` (``es_ruta_bcv_pura``, que mira ``tipo_tasa_abono``) para
    elegir la lista -- pero ``tipo_tasa_abono`` se graba SIEMPRE en BCV al
    crear una Vinculación (ver ``post_vincular``/``_vincular_masivo_sync``
    en web/app.py), sin importar la moneda real del pago. ``pura_bcv`` es
    entonces efectivamente SIEMPRE ``True`` en producción, así que TODA
    orden con al menos un abono se valuaba contra la lista VES, incluso
    una nacida y pagada en una lista USD nativa. S00061 nació en la lista
    #7 (USD) y el motor usaba la #3 (VES pareada, ~40% más cara) para el
    mismo % de descuento -- inflaba el monto. S00811, nacida en lista VES
    y pagada en VES, ya caía bien por coincidencia.

    Se probó primero un arreglo basado en la MONEDA del pago -- pero eso
    rompe el Diferencial Cambiario Y ``total_motor`` para una orden VES
    NATIVA pagada en USD: esa regla exige ``listas_aplicables=LISTAS_VES``
    (compara contra esta misma lista) y su premisa ENTERA es medir la
    brecha entre el precio de lista VES y lo pagado en USD -- si la orden
    pasa a evaluarse en USD, la brecha desaparece por construcción y el
    total facturable (``precio_base``) también se hunde de más, sin que
    ninguna regla lo compense.

    Una orden USD nativa SIEMPRE usa la lista USD -- no hay "camino de
    pago" que la baje a VES, el bug reportado no dejaba otra salida. Una
    orden VES nativa conserva el criterio de siempre (``pura_bcv``): si el
    pago mezcla rutas BCV y Binance (o es puro Binance), migra a la lista
    USD -- la más conservadora -- exactamente como antes de este cambio;
    solo si el camino es 100% BCV se queda en VES. Así el Diferencial
    sigue aplicando para una orden VES nativa pagada en USD puro (mismo
    ``tipo_tasa_abono=BCV`` hardcodeado, mismo comportamiento de siempre),
    y la migración a Binance de una orden VES nativa tampoco se pierde.
    """
    if not inp.abonos:
        return inp.orden.lista_precios
    listas_usd_validas = set(inp.valid_usd) if inp.valid_usd else set()
    es_lista_usd_nativa = str(inp.orden.lista_precios) in listas_usd_validas
    if es_lista_usd_nativa:
        return _lista_usd_activa(inp)
    return _lista_ves_activa(inp) if pura_bcv else _lista_usd_activa(inp)


# Cuanto puede separarse el precio cobrado del de una lista y seguir contando como «el de
# esa lista» (redondeos de Odoo, centavos de conversion).
_TOLERANCIA_PISTA_POR_PRECIO = Decimal("0.02")


def _con_pista_por_precio(inp: EngineInputs) -> EngineInputs:
    """La pista (VES o USD) de la orden la decide el PRECIO QUE SE COBRO, no la etiqueta.

    Caso real S00913 (1-oct-2026): pricelist «Pago USD» pero la linea a 86,21, que es el
    precio de la lista VES (la USD daba 56,03 = 86,21 x 0,65). El motor la trataba como
    USD nativa -- el 35% ya vendria dentro del precio -- y no daba Diferencial Cambiario,
    cuando la factura salio al precio VES y ese 35% hubo que darlo por NC. Resultado: 5,60
    de descuento en vez de ~31,6.

    Si el precio de las lineas coincide con la lista de la OTRA moneda y no con la de la
    etiqueta, la orden se evalua en esa otra pista. Si ambas listas dan lo mismo, si la
    orden es historica (tiene su propia lista) o si falta algun precio, no se toca nada.
    Medido en produccion: 4 de 148 ordenes etiquetadas USD y 18 de 736 etiquetadas VES.
    """
    if inp.orden_es_historica or not inp.lineas:
        return inp
    etiqueta_usd = _lista_es_usd(inp, str(inp.orden.lista_precios))
    ves_name = _lista_ves_activa(inp)
    usd_name = _lista_usd_activa(inp)
    cobrado = Decimal("0")
    en_ves = Decimal("0")
    en_usd = Decimal("0")
    try:
        for ln in inp.lineas:
            if _es_linea_obsequio_aplicada(ln):
                continue  # obsequio (precio $0 o dcto >= 99%): no representa el precio de lista
            cantidad = _cantidad_efectiva(inp, ln)
            cobrado += ln.precio_unitario * cantidad
            bruto = replace(inp, base_con_descuento_de_linea=False)
            en_ves += _precio_unitario_linea(bruto, ln, ves_name) * cantidad
            en_usd += _precio_unitario_linea(bruto, ln, usd_name) * cantidad
    except KeyError:
        return inp  # sin precio en alguna lista: no hay con que comparar

    def cerca(a: Decimal, b: Decimal) -> bool:
        return b > 0 and abs(a - b) <= b * _TOLERANCIA_PISTA_POR_PRECIO

    if cerca(en_ves, en_usd) or cobrado <= 0:
        return inp
    destino: str | None = None
    if etiqueta_usd and cerca(cobrado, en_ves) and not cerca(cobrado, en_usd):
        destino = ves_name
    elif not etiqueta_usd and cerca(cobrado, en_usd) and not cerca(cobrado, en_ves):
        destino = usd_name
    if destino is None:
        return inp
    logger.info(
        "Orden %s: etiqueta de lista %s pero el precio cobrado (%s) es el de la lista %s "
        "(VES %s / USD %s) -- se evalua en esa pista.",
        inp.orden.so_id,
        inp.orden.lista_precios,
        cobrado,
        destino,
        en_ves,
        en_usd,
    )
    return replace(inp, orden=replace(inp.orden, lista_precios=destino))


def _cantidad_efectiva(inp: EngineInputs, linea: LineaOrden) -> Decimal:
    """Cantidad a facturar por línea (sección 4.6 — devoluciones).

    Si la orden está entregada completa y tiene devolución, se usa la cantidad
    realmente entregada (``qty_delivered``, neta de la devolución). Eso resuelve
    la opción B (pedida − devuelta) y, a la vez, evita el doble descuento cuando
    la SO ya fue modificada para ajustar las cantidades: en ese caso
    ``cantidad_entregada`` ya coincide con la cantidad ajustada. En cualquier otro
    caso se usa la cantidad pedida (base provisional; Lubrikca factura antes de
    despachar, donde ``qty_delivered`` aún puede ser 0).

    Corrección (agosto 2026, caso SO 00133 revisado con el usuario): un
    intento anterior de esta función trataba ``linea.subtotal == 0`` como
    señal de que Odoo había "puesto la devolución en precio $0" -- pero
    ``subtotal`` (``price_subtotal``) resultó estar en 0 para el 81% de
    TODAS las líneas del sistema (hueco de backfill del sync, sin relación
    con devoluciones -- ver ``changed_lineas``), y en vivo Odoo mostraba
    ``price_subtotal`` real y ``qty_delivered == product_uom_qty`` (sin
    ningún faltante) para esas mismas líneas de S00133. Ese criterio
    generaba falsos positivos reales (líneas 100% entregadas y cobradas se
    zaneaban a $0) -- se revierte a la lógica original, la única señal
    confiable es ``cantidad_entregada`` (Odoo mismo la neta correctamente
    cuando la devolución sí está aplicada, ver caso real S00146).

    Bug real (reportado por el usuario, septiembre 2026, orden S00952
    "PROYECTOS Y DESARROLLO TOMTOM"): ``cantidad_entregada`` puede venir
    NEGATIVA de Odoo cuando la linea se devolvio entera y ademas la orden
    se edito dejandola en cantidad 0. Esa linea entraba al teorico con
    cantidad -4 y precio 1.421,75, o sea RESTANDO 5.687,00 -- el teorico de
    la orden quedaba en 206,88 en vez de 5.893,88, y con el el descuento
    calculado. Una linea devuelta aporta CERO, nunca un monto en contra:
    la devolucion ya se refleja en que no se factura, no en un credito
    sobre las demas lineas.
    """
    if inp.orden.entregada_completa and inp.orden.tiene_devolucion:
        return max(linea.cantidad_entregada, Decimal("0"))
    return max(linea.cantidad, Decimal("0"))


def _precio_unitario_linea(inp: EngineInputs, linea: LineaOrden, lista: str) -> Decimal:
    """Precio unitario de la línea -- Lista Histórica de Auditoría si la

    orden cae en esa excepción (Tarea 2) Y la lista solicitada es la VES
    (la Lista Histórica solo sustituye esa, no la USD -- ver
    ``_LISTA_USD_HISTORICA``); si no, la pricelist normal (o la 7 para el
    lado USD de una orden histórica, resuelta por ``_lista_usd_activa``).

    Bug real corregido (auditoría agosto 2026): esta rama VES leía
    ``hist_info["usd"]`` (columna ``precio_usd`` de
    ``listas_precios_historicas``) -- pero esa columna resultó ser el MISMO
    precio que ya tenía la línea real (la orden ya nació bajo la lista USD
    vigente entonces), no el precio VES/BCV-Euro histórico. La columna que
    SÍ representa ese precio es ``precio_bcv_euro`` (~25% más alta que la
    USD en los datos reales, consistente con la brecha BCV-Euro conocida de
    ese período) y nunca se leía -- por eso teórico VES y teórico USD
    salían casi idénticos para las órdenes de la ventana histórica."""
    if (
        inp.orden_es_historica
        and inp.historical_price_map
        and str(lista) != _LISTA_USD_HISTORICA
    ):
        code_key = str(linea.producto).strip()
        if code_key.isdigit():
            code_key = str(int(code_key))
        hist_info = inp.historical_price_map.get(code_key)
        if hist_info is not None:
            precio_ves = hist_info["eur"]
            assert isinstance(precio_ves, Decimal)
            if precio_ves > Decimal("0"):
                return precio_ves
    precio = inp.price_resolver.precio(linea.producto, lista, fecha=inp.orden.fecha)
    if inp.price_resolver.fue_fallback(linea.producto, lista):
        precio_orden = _precio_de_la_orden(inp, linea, lista)
        if precio_orden is not None:
            precio = precio_orden
    return precio * _factor_descuento_de_linea(inp, linea)


def _es_linea_obsequio_aplicada(linea: LineaOrden) -> bool:
    """True si la línea ya trae el obsequio aplicado manualmente en la orden:
    descuento >= 99% (99%, 99.9%, 99.99%, 100%) o precio unitario <= $0 con cantidad > 0.
    """
    if linea.descuento >= Decimal("99"):
        return True
    return linea.cantidad > Decimal("0") and linea.precio_unitario <= Decimal("0")


def _factor_descuento_de_linea(inp: EngineInputs, linea: LineaOrden) -> Decimal:
    """``1 - descuento/100`` de la linea, para llevar el precio al monto real de la orden.

    Un obsequio (descuento >= 99%) NO se toca: el motor lo valora a precio completo para
    poder calcular su NC. Tampoco las ordenes historicas, que traen su propia lista.
    """
    if not inp.base_con_descuento_de_linea or inp.orden_es_historica:
        return Decimal("1")
    d = linea.descuento
    if d <= Decimal("0") or d >= Decimal("99"):
        return Decimal("1")
    return Decimal("1") - d / Decimal("100")


# USD = VES x 0.65: la lista USD es la VES con el Diferencial Cambiario del 35% ya
# descontado (mismo porcentaje que ``FallbackFichaConfig.diferencial_fijo_pct`` y que
# la regla ``fijo_35_ves_usd``).
_FACTOR_USD_SOBRE_VES = Decimal("0.65")


def _lista_es_usd(inp: EngineInputs, lista: str) -> bool:
    return str(lista) in set(inp.valid_usd) or str(lista) == _LISTA_USD_FALLBACK


def _precio_de_la_orden(inp: EngineInputs, linea: LineaOrden, lista: str) -> Decimal | None:
    """Precio de la línea según la propia orden, cuando la lista no tiene uno vigente.

    Decisión del usuario (30-sep-2026): si el producto no tiene precio en una lista
    vigente para el período de la orden, el precio que quedó en la orden se toma
    como cierto. La orden nació en una lista VES o USD; si se pide la misma moneda
    se devuelve tal cual, y si se pide la otra se convierte con el 35% de diferencial
    (VES -> USD: x 0.65; USD -> VES: / 0.65).

    ``None`` si la línea no trae precio (obsequios a cero, datos incompletos): ahí
    sigue mandando lo que resolvió el resolvedor.
    """
    precio_orden = linea.precio_unitario
    if precio_orden is None or precio_orden <= Decimal("0"):
        return None
    nativa_usd = _lista_es_usd(inp, str(inp.orden.lista_precios))
    pedida_usd = _lista_es_usd(inp, lista)
    if nativa_usd == pedida_usd:
        return precio_orden
    if pedida_usd:  # la orden nació en VES, se pide el USD
        return precio_orden * _FACTOR_USD_SOBRE_VES
    return precio_orden / _FACTOR_USD_SOBRE_VES  # la orden nació en USD, se pide el VES


def _precio_linea(inp: EngineInputs, linea: LineaOrden, lista: str) -> Decimal:
    return _precio_unitario_linea(inp, linea, lista) * _cantidad_efectiva(inp, linea)


def lineas_con_precio(inp: EngineInputs, lista: str) -> list[dict[str, Any]]:
    """Desglose por línea del precio teórico resuelto para ``lista`` (Fase 5,

    modal de detalle de orden en ``/api/ventas/{so_id}/detalle``). A
    diferencia de ``_calcular_componentes`` (que solo agrega totales), esto
    devuelve una fila por línea con su precio unitario, cantidad efectiva,
    subtotal y litros (unitario y total) para ESA lista específica -- reusa
    ``_precio_unitario_linea`` (misma resolución de precio, incluida la
    excepción de Lista Histórica de Auditoría) y la misma resolución de
    volumen que usa el motor para las reglas de Descuento por Volumen
    (``_calcular_componentes``, sección litros_por_mc) sin duplicar lógica.
    """
    filas: list[dict[str, Any]] = []
    for ln in inp.lineas:
        precio_unit = _precio_unitario_linea(inp, ln, lista)
        cantidad = _cantidad_efectiva(inp, ln)
        try:
            vol_unit = inp.price_resolver.volumen(ln.producto)
        except Exception:
            vol_unit = Decimal("0.0")
        filas.append(
            {
                "producto": ln.producto,
                "marca": ln.resolved_marca,
                "categoria": ln.categoria,
                "cantidad": cantidad,
                "precio_unitario": precio_unit,
                "subtotal": precio_unit * cantidad,
                "litros_unitario": vol_unit,
                "litros_total": vol_unit * cantidad,
            }
        )
    return filas


def _promo_aplica_en_ciclo(promo: PromocionPrimeraCompra, es_primera_compra: bool) -> bool:
    ciclo = (promo.ciclo_cliente or "").strip().lower()
    if ciclo == "solo_primera":
        return es_primera_compra
    if ciclo == "solo_recurrentes":
        return not es_primera_compra
    if ciclo == "todas":
        return True
    if es_primera_compra:
        return True
    return not promo.solo_primera_compra


def _unidades_regalo_promo(promo: PromocionPrimeraCompra, units_califican: Decimal) -> Decimal:
    modo = (promo.modo_escalado or "fijo").strip().lower()
    if modo == "multiplo" and promo.compra_minima > Decimal("0"):
        bloques = int(units_califican // promo.compra_minima)
        cant = promo.valor * Decimal(bloques)
    else:
        cant = promo.valor
    if promo.tope_unidades_regalo > Decimal("0") and cant > promo.tope_unidades_regalo:
        cant = promo.tope_unidades_regalo
    return max(Decimal("0"), cant)


def _evaluar_promociones_producto(
    promos_activas: list[PromocionPrimeraCompra],
    inp: EngineInputs,
    lista: str,
    *,
    fallback_industrial: bool,
) -> tuple[Decimal, DescuentoAplicado | None]:
    """Obsequio de producto (conjunto/solo_uno, fijo o escalado por múltiplo) o,
    si ningún SKU de obsequio está presente en la orden (y no vino ya regalado al
    100%), cae a la rama porcentual / monto fijo (ej. 2% Comercial Primera Compra).
    """
    nc = Decimal("0")
    detalle_nc: DescuentoAplicado | None = None
    ya_regalo_en_orden = False

    prod_promos_califican: list[tuple[PromocionPrimeraCompra, Decimal]] = []
    for p in promos_activas:
        if p.tipo_beneficio == "producto":
            cats = [c.strip() for c in p.categorias_aplica.split(",") if c.strip()]
            units = sum(
                (
                    _medir_linea_en_unidad(inp, ln, p.unidad_medida)
                    for ln in inp.lineas
                    if not _excluida_por_producto(p.productos_excluidos, ln.producto)
                    and (
                        p.categorias_aplica == "*"
                        or ln.categoria in cats
                        or ln.categoria_madre in cats
                        or ln.presentacion in cats
                        or any(
                            _match_categoria(
                                c, ln.categoria, ln.presentacion, getattr(ln, "subcategoria", "")
                            )
                            for c in cats
                        )
                    )
                ),
                Decimal("0"),
            )
            if units >= p.compra_minima:
                prod_promos_califican.append((p, units))

    if prod_promos_califican:
        best_promo, best_units = max(prod_promos_califican, key=lambda item: item[0].compra_minima)
        lista_prod = [x.strip() for x in best_promo.productos.split(",") if x.strip()]
        if best_promo.regalo_tipo == "conjunto":
            cant_regalo = _unidades_regalo_promo(best_promo, best_units)
            ya_regalo_en_orden = any(
                ln.producto in lista_prod and _es_linea_obsequio_aplicada(ln) for ln in inp.lineas
            )
            nc_acum = Decimal("0")
            if not ya_regalo_en_orden and cant_regalo > Decimal("0"):
                for prod in lista_prod:
                    matching_lines = [ln for ln in inp.lineas if ln.producto == prod]
                    if matching_lines:
                        for ln in matching_lines:
                            if not _es_linea_obsequio_aplicada(ln):
                                nc_acum += min(ln.cantidad, cant_regalo) * ln.precio_unitario
            nc = _aplicar_tope_regla(best_promo, nc_acum)
            if nc > 0:
                etq_conj = (best_promo.etiqueta or "").strip()
                desc_conj = (
                    f"{etq_conj} ({', '.join(lista_prod)})"
                    if etq_conj
                    else f"NC obsequio conjunto ({', '.join(lista_prod)})"
                )
                detalle_nc = DescuentoAplicado(
                    origen="primera_compra",
                    descripcion=desc_conj,
                    monto=q2(nc),
                    regla_id=getattr(best_promo, "regla_id", ""),
                )
        else:  # "solo_uno"
            promos_solo_uno = [
                (p, u) for p, u in prod_promos_califican if p.regalo_tipo != "conjunto"
            ]
            productos_por_promo = [
                (p, u, {x.strip() for x in p.productos.split(",") if x.strip()})
                for p, u in promos_solo_uno
            ]
            productos_ya_regalables = set()
            for p in promos_activas:
                if p.tipo_beneficio == "producto" and p.regalo_tipo != "conjunto":
                    productos_ya_regalables |= {
                        x.strip() for x in p.productos.split(",") if x.strip()
                    }
            gifted_in_lines = any(
                _es_linea_obsequio_aplicada(ln)
                for ln in inp.lineas
                if ln.producto in productos_ya_regalables
            )
            ya_regalo_en_orden = gifted_in_lines
            if not gifted_in_lines:
                candidatos = [
                    (ln, promo, _unidades_regalo_promo(promo, u_cal))
                    for promo, u_cal, prods in productos_por_promo
                    for ln in inp.lineas
                    if ln.producto in prods and not _es_linea_obsequio_aplicada(ln)
                ]
                candidatos = [c for c in candidatos if c[2] > Decimal("0")]
                if candidatos:
                    best_line, promo_regalo, cant_reg = max(
                        candidatos,
                        key=lambda c: min(c[0].cantidad, c[2]) * c[0].precio_unitario,
                    )
                    nc_bruto = min(best_line.cantidad, cant_reg) * best_line.precio_unitario
                    nc = _aplicar_tope_regla(promo_regalo, nc_bruto)
                    detalle_nc = DescuentoAplicado(
                        origen="primera_compra",
                        descripcion=f"NC obsequio ({best_line.producto})",
                        monto=q2(nc),
                        regla_id=getattr(promo_regalo, "regla_id", ""),
                    )

    # Si ninguna promo de producto calificó, O si calificó por cajas pero el cliente
    # NO llevó ningún SKU de obsequio en la orden (ni vino regalado al 100%), cae a
    # las promociones porcentuales / monto fijo (ej. 2% Comercial Primera Compra).
    if nc == 0 and not ya_regalo_en_orden and promos_activas:
        promos_fijas = [p for p in promos_activas if p.tipo_beneficio == "monto_fijo"]
        if promos_fijas:
            mejor_fija = max(promos_fijas, key=lambda p: p.valor)
            base_fija = sum(
                (
                    _precio_linea(inp, ln, lista)
                    for ln in _lineas_del_descuento(promos_activas, mejor_fija.regla_id, inp.lineas)
                ),
                Decimal("0"),
            )
            nc = _aplicar_tope_regla(
                mejor_fija, min(base_fija, max(Decimal("0"), mejor_fija.valor))
            )
            if nc > 0:
                desc_fija = (
                    mejor_fija.descripcion or mejor_fija.etiqueta or "Promoción monto fijo"
                ).strip()
                detalle_nc = DescuentoAplicado(
                    origen="primera_compra" if fallback_industrial else "recurrente",
                    descripcion=desc_fija,
                    monto=q2(nc),
                    regla_id=mejor_fija.regla_id,
                )
            return nc, detalle_nc

        pct_general = Decimal("0.0")
        regla_pct_general = ""
        pcts: list[tuple[Decimal, int, str]] = []
        for p in promos_activas:
            if p.tipo_beneficio == "porcentaje":
                cats_p = [c.strip() for c in p.categorias_aplica.split(",") if c.strip()]
                units_p = sum(
                    (
                        _medir_linea_en_unidad(inp, ln, p.unidad_medida)
                        for ln in inp.lineas
                        if not _excluida_por_producto(p.productos_excluidos, ln.producto)
                        and (
                            p.categorias_aplica == "*"
                            or any(
                                _match_categoria(
                                    c,
                                    ln.categoria,
                                    ln.presentacion,
                                    getattr(ln, "subcategoria", ""),
                                )
                                for c in cats_p
                            )
                        )
                    ),
                    Decimal("0"),
                )
                if units_p < p.compra_minima:
                    continue
                valor_p = p.valor
                es_regla_pct = 1
            else:
                valor_p = p.descuento_fallback
                es_regla_pct = 0
            pcts.append((valor_p, es_regla_pct, getattr(p, "regla_id", "")))
        if pcts:
            pct_general, _, regla_pct_general = max(pcts, key=lambda x: (x[0], x[1]))
        if pct_general == 0 and fallback_industrial and not prod_promos_califican:
            pct_general = Decimal("0.02")
            regla_pct_general = next(
                (
                    getattr(p, "regla_id", "")
                    for p in promos_activas
                    if getattr(p, "descuento_fallback", None) == Decimal("0.02")
                ),
                getattr(promos_activas[0], "regla_id", "") if promos_activas else "",
            )

        regla_ganadora = next(
            (p for p in promos_activas if getattr(p, "regla_id", "") == regla_pct_general),
            None,
        )
        nc_bruto = (
            sum(
                _precio_linea(inp, ln, lista)
                for ln in _lineas_del_descuento(promos_activas, regla_pct_general, inp.lineas)
            )
            * pct_general
        )
        nc = _aplicar_tope_regla(regla_ganadora, nc_bruto) if regla_ganadora else nc_bruto
        if nc > 0:
            if fallback_industrial:
                etiqueta = f"Descuento primera compra {pct_general * 100:.2f}%"
            else:
                desc_regla = (
                    str(getattr(regla_ganadora, "descripcion", "") or "").strip()
                    if regla_ganadora is not None
                    else ""
                )
                etiqueta = desc_regla or f"Descuento recurrente {pct_general * 100:.2f}%"
            detalle_nc = DescuentoAplicado(
                origen="primera_compra" if fallback_industrial else "recurrente",
                descripcion=etiqueta,
                monto=q2(nc),
                regla_id=regla_pct_general,
                porcentaje=pct_general,
            )

    return nc, detalle_nc


def _calcular_componentes(
    inp: EngineInputs, lista: str, pura_bcv: bool, ignorar_pago_previo: bool = False
) -> _Componentes:
    fecha_orden = inp.orden.fecha
    precio_base = sum((_precio_linea(inp, ln, lista) for ln in inp.lineas), Decimal("0"))

    # Tarea 1: reglas con requiere_pago_previo=True quedan excluidas si la
    # orden/factura no tiene ningún abono vinculado todavía -- EXCEPTO en el
    # cálculo teórico (``ignorar_pago_previo=True``, ver ``_teoricos_por_lista``
    # y ``conceptos_descuento_teorico``): el teórico debe mostrar TODO
    # descuento que aplicaría, para que el usuario vea en las columnas
    # teóricas/pendiente lo que se "mantiene" a la espera de pago, tal como
    # se describió el flujo aprobado (agosto 2026) -- solo lo que
    # efectivamente materializa en Bandeja/factura real (``calcular_factura``,
    # ``ignorar_pago_previo=False`` por defecto) sigue exigiendo pago previo
    # real. Diferencial Cambiario es la única excepción estructural: su
    # monto se calcula a partir de la moneda/tasa de los abonos reales (más
    # abajo, ``if inp.abonos and pura_bcv...``), así que sin abonos su
    # aporte teórico sigue siendo $0 sin importar esta bandera -- no hay
    # forma de proyectarlo sin saber cómo pagará el cliente.
    tiene_pago = True if ignorar_pago_previo else bool(inp.abonos)
    # ``pago_previo_moneda``: cobertura medida UNA vez por invocación, mismo
    # patrón que ya usa Diferencial Cambiario para "¿el pago cubre el
    # teórico USD?" -- abonos valorados a la tasa que menos favorece al
    # cliente (Binance para USD, BCV para VES) contra el precio de lista de
    # cada moneda. En el camino teórico (``ignorar_pago_previo=True``) no se
    # mide -- se proyecta como si cubriera, igual que ``tiene_pago``.
    if ignorar_pago_previo:
        cubre_ves = True
        cubre_usd = True
    elif not inp.abonos:
        cubre_ves = False
        cubre_usd = False
    else:
        vincs_cobertura = [v for v, _ in inp.abonos]
        for v in vincs_cobertura:
            congelar_en_vinculacion(v)
        try:
            precio_target_ves_cov = sum(
                (_precio_linea(inp, ln, _lista_ves_activa(inp)) for ln in inp.lineas),
                Decimal("0"),
            )
        except KeyError:
            precio_target_ves_cov = None
        try:
            precio_target_usd_cov = sum(
                (_precio_linea(inp, ln, _lista_usd_activa(inp)) for ln in inp.lineas),
                Decimal("0"),
            )
        except KeyError:
            precio_target_usd_cov = None
        cubre_ves = (
            precio_target_ves_cov is not None
            and valor_pagado_ves_bcv(vincs_cobertura) >= precio_target_ves_cov - _EPS
        )
        cubre_usd = (
            precio_target_usd_cov is not None
            and valor_pagado_binance_usd(vincs_cobertura) >= precio_target_usd_cov - _EPS
        )
    descuentos_ok = _filtrar_por_pago_previo(inp.descuentos, tiene_pago, cubre_ves, cubre_usd)
    descuentos_volumen_ok = _filtrar_por_pago_previo(
        inp.descuentos_volumen, tiene_pago, cubre_ves, cubre_usd
    )
    descuentos_recompra_ok = _filtrar_por_pago_previo(
        inp.descuentos_recompra, tiene_pago, cubre_ves, cubre_usd
    )
    promociones_ok = _filtrar_por_pago_previo(
        inp.promociones_primera_compra, tiene_pago, cubre_ves, cubre_usd
    )
    reglas_recurrencia_ok = _filtrar_por_pago_previo(
        inp.reglas_recurrencia, tiene_pago, cubre_ves, cubre_usd
    )
    descuentos_producto_ok = _filtrar_por_pago_previo(
        inp.descuentos_producto, tiene_pago, cubre_ves, cubre_usd
    )
    # NOTA (aplica_a línea/subtotal): PromocionPrimeraCompra y
    # DescuentoDiferencialCambiario también tienen el campo `aplica_a` en
    # esquema (por consistencia), pero NO lo leen aquí -- no son cálculos por
    # línea hoy (primera compra ya opera sobre "todas las líneas"/"solo
    # Industrial" según otra lógica; diferencial cambiario se calcula por
    # abono, no por línea). Es una limitación real de estos 2 tipos de
    # descuento, no un olvido.

    # Moneda efectiva de pago de la orden actual para filtrar reglas no-contado.
    if inp.abonos:
        moneda_pago_orden = "USD"
        if pura_bcv:
            monedas_abono_actual = {
                pago.moneda.value
                for _, pago in inp.abonos
                if hasattr(pago, "moneda") and pago.moneda
            }
            if monedas_abono_actual == {"VES"}:
                moneda_pago_orden = "VES"
    else:
        moneda_pago_orden = "VES" if pura_bcv else "USD"
    fechas_abonos_orden = [v.hora_pago_confirmada.date() for v, _ in inp.abonos]
    fecha_ventana_orden = max(fechas_abonos_orden) if fechas_abonos_orden else inp.fecha_calculo

    # (a) Recurrencia — vigente a la fecha de la orden (sección 4.3a)
    pct_recompra = Decimal("0")
    nc = Decimal("0")
    promo_sin_precio = False
    detalle_recompra: DescuentoAplicado | None = None
    detalle_nc: DescuentoAplicado | None = None
    if inp.orden.es_primera_compra:
        promos_activas = [
            p
            for p in promociones_ok
            if _promo_aplica_en_ciclo(p, True)
            and _vigente(p.vigencia_desde, p.vigencia_hasta, p.activo, fecha_orden)
            and _match_lista(
                getattr(p, "listas_aplicables", "*"),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and not _excluida_por_lista(
                getattr(p, "listas_excluidas", ""),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and _cumple_moneda_regla(p, moneda_pago_orden)
            and _cumple_filtros_cliente_y_cartera(p, inp)
            and ventana_pago_vigente(
                p.ventana_pago_tipo,
                p.ventana_pago_dias,
                fecha_ventana_orden,
                fecha_emision=inp.orden.fecha,
                fecha_entrega=inp.orden.fecha_entrega,
                dias_credito=inp.orden.dias_credito,
                dias_tipo=p.ventana_dias_tipo,
                feriados=inp.feriados,
            )
        ]
        nc, detalle_nc = _evaluar_promociones_producto(
            promos_activas, inp, lista, fallback_industrial=True
        )
        mejor_rec: Any = None
        reglas_recompra_subtotal_sel: dict[str, Any] = {}
        indices_por_regla_rec: dict[str, list[int]] = {}
        reducciones_rec: list[tuple[list[int], Decimal]] = []
    else:
        mejor_rec = None
        reglas_recompra_subtotal_sel = {}
        indices_por_regla_rec = {}
        reducciones_rec = []
        recompras_activas = [
            r
            for r in descuentos_recompra_ok
            if _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha_orden)
            and _match_lista(
                getattr(r, "listas_aplicables", "*"),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and not _excluida_por_lista(
                getattr(r, "listas_excluidas", ""),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and _cumple_moneda_regla(r, moneda_pago_orden)
            and _cumple_filtros_cliente_y_cartera(r, inp)
        ]
        if not recompras_activas and reglas_recurrencia_ok:
            regla = regla_recurrencia_vigente(
                reglas_recurrencia_ok, condicion=Condicion.RECOMPRA, fecha=fecha_orden
            )
            if regla is not None and regla.tipo_beneficio == TipoBeneficio.PORCENTAJE:
                recompras_activas = [
                    DescuentoRecompra(
                        regla_id="REC_LEGACY",
                        marca="*",
                        categoria="*",
                        min_unidades=Decimal("1"),
                        max_unidades=Decimal("9999"),
                        porcentaje=regla.valor,
                        vigencia_desde=regla.vigencia_desde,
                        vigencia_hasta=regla.vigencia_hasta,
                        activo=regla.activo,
                    )
                ]

        if recompras_activas:
            orden_anterior = inp.orden_anterior_cliente
            pagada_completo = False
            if orden_anterior is not None:
                for v in inp.orden_anterior_cliente_vincs:
                    congelar_en_vinculacion(v)
                pagado_anterior = (
                    valor_pagado_usd(inp.orden_anterior_cliente_vincs)
                    if inp.orden_anterior_cliente_vincs
                    else Decimal("0")
                )
                candidatos = [orden_anterior.monto_total]
                if inp.orden_anterior_objetivo is not None:
                    candidatos.append(inp.orden_anterior_objetivo)
                objetivo_anterior = min(candidatos)
                pagada_completo = pagado_anterior >= objetivo_anterior - _EPS

            if orden_anterior is not None and pagada_completo:
                recompra_monto = Decimal("0")
                reglas_recompra_subtotal: dict[str, Any] = {}
                lineas_por_regla: dict[str, list[Any]] = {}
                total_por_regla: dict[str, Decimal] = {}
                reglas_por_id = {rc.regla_id: rc for rc in recompras_activas}
                fechas_pago_ant = [
                    v.hora_pago_confirmada.date() for v in inp.orden_anterior_cliente_vincs
                ]
                fecha_liq_ant = max(fechas_pago_ant) if fechas_pago_ant else None

                for idx_ln, ln in enumerate(inp.lineas):
                    for rc in recompras_activas:
                        if _excluida_por_producto(rc.productos_excluidos, ln.producto):
                            continue
                        marca_ok = _match_marca(rc.marca, ln.resolved_marca)
                        cat_ok = _match_categoria(
                            rc.categoria,
                            ln.categoria,
                            ln.presentacion,
                            getattr(ln, "subcategoria", ""),
                        ) or _match_categoria(rc.categoria, ln.categoria_madre)

                        if rc.dias_max_post_pago > 0:
                            if fecha_liq_ant is None:
                                ventana_ok = False
                            else:
                                entrega_ant = (
                                    orden_anterior.fecha_entrega
                                    if (
                                        orden_anterior.fecha_entrega is not None
                                        and orden_anterior.fecha_entrega >= orden_anterior.fecha
                                    )
                                    else None
                                )
                                pago_a_tiempo = ventana_pago_vigente(
                                    rc.ventana_pago_tipo,
                                    rc.ventana_pago_dias,
                                    fecha_liq_ant,
                                    fecha_emision=orden_anterior.fecha,
                                    fecha_entrega=entrega_ant,
                                    dias_credito=orden_anterior.dias_credito,
                                    dias_tipo=rc.ventana_dias_tipo,
                                    feriados=inp.feriados,
                                )
                                limite_post = limite_ventana_pago(
                                    "emision",
                                    rc.dias_max_post_pago,
                                    fecha_emision=fecha_liq_ant,
                                    fecha_entrega=None,
                                    dias_credito=0,
                                    dias_tipo=rc.ventana_dias_tipo,
                                    feriados=inp.feriados,
                                )
                                recompra_a_tiempo = (
                                    limite_post is None or fecha_orden <= limite_post
                                )
                                ventana_ok = pago_a_tiempo and recompra_a_tiempo
                        else:
                            ventana_ok = ventana_pago_vigente(
                                getattr(rc, "ventana_pago_tipo", "vencimiento"),
                                getattr(rc, "ventana_pago_dias", 3),
                                fecha_orden,
                                fecha_emision=orden_anterior.fecha,
                                fecha_entrega=None,
                                dias_credito=orden_anterior.dias_credito,
                                dias_tipo=rc.ventana_dias_tipo,
                                feriados=inp.feriados,
                            )

                        if marca_ok and cat_ok and ventana_ok:
                            lineas_por_regla.setdefault(rc.regla_id, []).append(ln)
                            indices_por_regla_rec.setdefault(rc.regla_id, []).append(idx_ln)
                            total_por_regla[rc.regla_id] = total_por_regla.get(
                                rc.regla_id, Decimal("0")
                            ) + _medir_linea_en_unidad(inp, ln, rc.unidad_medida)

                mejor = None
                for regla_id, total in total_por_regla.items():
                    rc = reglas_por_id[regla_id]
                    if rc.min_unidades <= total <= rc.max_unidades and (
                        mejor is None
                        or (rc.porcentaje, rc.monto_fijo) > (mejor.porcentaje, mejor.monto_fijo)
                    ):
                        mejor = rc
                mejor_rec = mejor
                componentes_recompra: list[dict[str, Any]] = []
                if mejor is not None:
                    if getattr(mejor, "aplica_a", "linea") == "subtotal":
                        reglas_recompra_subtotal[mejor.regla_id] = mejor
                        reglas_recompra_subtotal_sel[mejor.regla_id] = mejor
                    else:
                        base_rec = sum(
                            (
                                _precio_linea(inp, ln, lista)
                                for ln in lineas_por_regla.get(mejor.regla_id, [])
                            ),
                            Decimal("0"),
                        )
                        aporte_rec = _calcular_aporte_monetario(mejor, base_rec, mejor.porcentaje)
                        recompra_monto += aporte_rec
                        reducciones_rec.append(
                            (indices_por_regla_rec.get(mejor.regla_id, []), q2(aporte_rec))
                        )
                        componentes_recompra.append(
                            {
                                "regla_id": mejor.regla_id,
                                "descripcion": (
                                    mejor.etiqueta or "Recompra sobre subtotal calificable"
                                ).strip(),
                                "monto": str(q2(aporte_rec)),
                                "porcentaje": str(mejor.porcentaje),
                                "base": str(q2(base_rec)),
                                "alcance": "subtotal sin IVA (productos calificables)",
                            }
                        )

                for regla_subtotal in reglas_recompra_subtotal.values():
                    aporte_rs = _calcular_aporte_monetario(
                        regla_subtotal, precio_base, regla_subtotal.porcentaje
                    )
                    recompra_monto += aporte_rs
                    reducciones_rec.append((list(range(len(inp.lineas))), q2(aporte_rs)))
                    componentes_recompra.append(
                        {
                            "regla_id": regla_subtotal.regla_id,
                            "descripcion": (
                                regla_subtotal.etiqueta or "Recompra sobre subtotal"
                            ).strip(),
                            "monto": str(q2(aporte_rs)),
                            "porcentaje": str(regla_subtotal.porcentaje),
                            "base": str(q2(precio_base)),
                            "alcance": "subtotal de la orden",
                        }
                    )

                if recompra_monto > 0:
                    pct_recompra = recompra_monto
                    etq_rec = (mejor.etiqueta if mejor is not None else "").strip()
                    detalle_recompra = DescuentoAplicado(
                        origen="recurrencia",
                        descripcion=etq_rec or "Recompra recurrencia",
                        monto=q2(recompra_monto),
                        componentes=componentes_recompra,
                        regla_id=(
                            str(componentes_recompra[0]["regla_id"])
                            if len(componentes_recompra) == 1
                            else ""
                        ),
                        porcentaje=mejor.porcentaje if mejor is not None else None,
                    )

        promos_recurrentes = [
            p
            for p in promociones_ok
            if _promo_aplica_en_ciclo(p, False)
            and _vigente(p.vigencia_desde, p.vigencia_hasta, p.activo, fecha_orden)
            and _match_lista(
                getattr(p, "listas_aplicables", "*"),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and not _excluida_por_lista(
                getattr(p, "listas_excluidas", ""),
                lista,
                inp.valid_ves or None,
                inp.valid_usd or None,
            )
            and _cumple_moneda_regla(p, moneda_pago_orden)
            and _cumple_filtros_cliente_y_cartera(p, inp)
            and ventana_pago_vigente(
                p.ventana_pago_tipo,
                p.ventana_pago_dias,
                fecha_ventana_orden,
                fecha_emision=inp.orden.fecha,
                fecha_entrega=inp.orden.fecha_entrega,
                dias_credito=inp.orden.dias_credito,
                dias_tipo=p.ventana_dias_tipo,
                feriados=inp.feriados,
            )
        ]
        if promos_recurrentes:
            nc, detalle_nc = _evaluar_promociones_producto(
                promos_recurrentes, inp, lista, fallback_industrial=False
            )

    # (b) Contado por marca×categoría — proyección (sección 4.3b).
    # El método NO determina el contado: lo determina pagar el neto total dentro
    # del plazo (ventana de días hábiles desde la entrega completa). Solo se
    # requiere que haya abonos y un ancla de entrega.
    contado_evaluable = (
        bool(inp.abonos) or ignorar_pago_previo
    ) and inp.orden.fecha_entrega is not None
    def _evaluar_contado(
        como_usd: bool,
        base_por_idx: dict[int, Decimal] | None = None,
    ) -> tuple[Decimal, DescuentoMarcaCategoria | None, str]:
        """Contado proyectado y regla dominante; ``como_usd`` fuerza evaluar el pago como USD."""
        contado_proy = Decimal("0")
        regla_contado_dominante: DescuentoMarcaCategoria | None = None
        # Regla de negocio del usuario (auditoría de septiembre 2026): una
        # orden con abonos en las DOS monedas cuenta como USD, y sus abonos
        # en bolívares se valoran por su equivalente Binance (ver
        # ``valor_pagado_usd``). Antes bastaba un solo abono en VES para
        # volver VES a la orden entera, sin importar la proporción: en
        # producción eso descalificaba 19 órdenes de toda regla marcada
        # solo para dólares -- incluido el diferencial cambiario del 35% --
        # y el caso extremo (S00952) tenía 1.624,41 en dólares contra
        # 175,83 en bolívares. Solo una orden pagada ÍNTEGRAMENTE en
        # bolívares se evalúa como VES.
        # Y lo que decide no es la moneda del BILLETE sino el CAMINO por el
        # que se está evaluando la orden. El usuario lo definió así
        # (septiembre 2026): "siempre hay dos caminos posibles, ambos se
        # fijan en USD. uno es pagando en VES a la tasa del BCV y el otro es
        # pagando en USD en cualquiera de sus formas o en VES a la tasa
        # Binance".
        #
        # ``pura_bcv`` ES ese camino: True cuando se evalúa la lista VES
        # contra la tasa BCV, False cuando se evalúa la lista USD contra
        # Binance. Un pago en bolívares valorado a Binance pertenece al
        # camino USD -- le rinde menos al cliente, que es justamente el
        # resguardo que el usuario pidió desde el principio: una orden no
        # puede salir por el teórico USD sin que el pago haya sido en USD o
        # su equivalente Binance.
        #
        # Antes esto miraba solo la moneda de los abonos, así que una orden
        # pagada íntegramente en bolívares quedaba marcada "VES" en los DOS
        # caminos y no podía matchear ninguna regla con
        # monedas_aplicables=USD, ni siquiera evaluándose contra la lista
        # USD a tasa Binance.
        #
        # Alcance real, medido DESPUÉS de escribir el arreglo: de las 216
        # órdenes pagadas solo en bolívares, las 216 van por ruta BCV y
        # ninguna por Binance, así que hoy esto no mueve un peso -- cierra
        # un hueco latente. (Yo le había reportado al usuario que esas 216
        # perdían el descuento; era falso: en ruta BCV la moneda "VES" es
        # la correcta y las reglas VES sí les aplican -- 14 de ellas tienen
        # contado, 12 por PP_AE86B6D6 al 20 % y 2 por PP_DF33F50E al 15 %.)
        # Sin abonos todavía (proyección teórica de una orden sin pagos,
        # ignorar_pago_previo=True -- con abonos reales ``contado_evaluable``
        # ya exige al menos uno) no hay de dónde leer la moneda real del
        # pago. Hallazgo real (22-sep-2026, orden S01049, 0 abonos): el
        # default era "USD" SIEMPRE, sin importar qué camino se estaba
        # evaluando -- así que la proyección del camino VES/BCV
        # (``pura_bcv=True``) quedaba excluyendo sus propias reglas de
        # contado en VES (PP_AE86B6D6, 20 %) y caía en una regla en USD que
        # ni siquiera debería poder matchear ese camino (PP_GLOBAL_CAJA_08,
        # 8 %) -- un tercio del descuento real de pronto pago en VES.
        # El camino que se está evaluando (``pura_bcv``) es la mejor
        # suposición posible sin abonos: si se proyecta "pagando en VES a
        # BCV", corresponde asumir un pago en VES.
        if inp.abonos:
            moneda_pago = "USD"
            if pura_bcv:
                monedas_usadas = {
                    pago.moneda.value
                    for _, pago in inp.abonos
                    if hasattr(pago, "moneda") and pago.moneda
                }
                if monedas_usadas == {"VES"}:
                    moneda_pago = "VES"
        else:
            moneda_pago = "VES" if pura_bcv else "USD"
        if como_usd:
            moneda_pago = "USD"

        # Escalera por ventana de pago (bug encontrado en la auditoría de
        # reglas, septiembre 2026). Antes se elegía la regla dominante SOLO
        # por porcentaje mayor y recién después se evaluaba la ventana --
        # pero contra la ventana de ESA regla, la más cara.
        #
        # Con la configuración real de VES eso anulaba el escalón:
        # PP_AE86B6D6 (20 %, ventana entrega + 3 días) y PP_DF33F50E (15 %,
        # ventana vencimiento + 3) matchean las dos. Ganaba siempre la de
        # 20 %, y un cliente que pagaba al vencimiento --que califica para
        # el 15 %-- se evaluaba contra la ventana del 20 %, no la cumplía y
        # se quedaba SIN NINGÚN descuento de contado. El 15 % no llegaba a
        # aplicarse nunca.
        #
        # Ahora se descartan primero las reglas cuya ventana ya venció para
        # la fecha que importa, y entre las que siguen vigentes gana la de
        # mayor porcentaje. Así la escalera funciona: pagar temprano da
        # 20 %, pagar al vencimiento da 15 %, pagar tarde no da nada.
        #
        # La fecha que importa es la del último abono (es cuando el cliente
        # efectivamente pagó); sin abonos todavía --el teórico-- es la
        # fecha de cálculo, mismo criterio que ya usaba la proyección.
        fechas_abono_contado = [v.hora_pago_confirmada.date() for v, _ in inp.abonos]
        fecha_ventana = max(fechas_abono_contado) if fechas_abono_contado else inp.fecha_calculo
        # Antes esto decía "if inp.orden.fecha_entrega is None or
        # ventana_pago_vigente(...)", y esa guarda SALTEABA la ventana
        # entera: una orden sin fecha de entrega conservaba el descuento de
        # contado por tarde que pagara. Era redundante además de dañina,
        # porque ``limite_ventana_pago`` ya cae solo a la fecha de emisión
        # (``base = fecha_entrega or fecha_emision``) -- que es exactamente
        # lo que pidió el usuario: "si no tiene fecha de entrega [...] que
        # utilice la fecha de la orden".
        #
        # Medido contra producción: 141 órdenes de 941 (15 %) no tienen
        # fecha de entrega, y ninguna recibe hoy descuento de contado, así
        # que quitar la guarda no mueve un peso -- cierra un hueco latente.
        descuentos_en_ventana = []
        for r in descuentos_ok:
            if not _cumple_filtros_cliente_y_cartera(r, inp):
                continue
            if not ventana_pago_vigente(
                getattr(r, "ventana_pago_tipo", "entrega"),
                getattr(r, "ventana_pago_dias", 3),
                fecha_ventana,
                fecha_emision=inp.orden.fecha,
                fecha_entrega=inp.orden.fecha_entrega,
                dias_credito=inp.orden.dias_credito,
                dias_tipo=r.ventana_dias_tipo,
                feriados=inp.feriados,
            ):
                continue
            if r.min_unidades > Decimal("0") or r.max_unidades < Decimal("999999"):
                medido_pp = sum(
                    (
                        _medir_linea_en_unidad(inp, ln_pp, r.unidad_medida)
                        for ln_pp in inp.lineas
                        if _match_marca(r.marca, ln_pp.resolved_marca)
                        and _match_categoria(
                            r.categoria,
                            ln_pp.categoria,
                            ln_pp.presentacion,
                            getattr(ln_pp, "subcategoria", ""),
                        )
                        and not _excluida_por_producto(r.productos_excluidos, ln_pp.producto)
                    ),
                    Decimal("0"),
                )
                if medido_pp < r.min_unidades or medido_pp > r.max_unidades:
                    continue
            descuentos_en_ventana.append(r)

        reglas_contado_subtotal: dict[str, Any] = {}
        aportes_por_regla_pp: dict[str, Decimal] = {}
        reglas_pp_map: dict[str, DescuentoMarcaCategoria] = {}
        for idx_pp, ln in enumerate(inp.lineas):
            d = descuento_vigente(
                descuentos_en_ventana,
                marca=ln.resolved_marca,
                categoria=ln.categoria,
                tipo=TipoDescuento.CONTADO,
                fecha=fecha_orden,
                lista_precios=lista,
                producto=ln.producto,
                moneda_pago=moneda_pago,
                presentacion=ln.presentacion,
                subcategoria=getattr(ln, "subcategoria", ""),
                valid_ves=inp.valid_ves or None,
                valid_usd=inp.valid_usd or None,
            )
            if d is not None:
                reglas_pp_map[d.regla_id] = d
                if (
                    regla_contado_dominante is None
                    or d.porcentaje > regla_contado_dominante.porcentaje
                ):
                    regla_contado_dominante = d
                if getattr(d, "aplica_a", "linea") == "subtotal":
                    existente = reglas_contado_subtotal.get(d.regla_id)
                    if existente is None or d.porcentaje > existente.porcentaje:
                        reglas_contado_subtotal[d.regla_id] = d
                else:
                    precio_ln_pp = (
                        base_por_idx[idx_pp]
                        if base_por_idx is not None
                        else _precio_linea(inp, ln, lista)
                    )
                    aportes_por_regla_pp[d.regla_id] = (
                        aportes_por_regla_pp.get(d.regla_id, Decimal("0")) + precio_ln_pp
                    )

        for rid_pp, base_pp in aportes_por_regla_pp.items():
            reg_pp = reglas_pp_map[rid_pp]
            contado_proy += q2(_calcular_aporte_monetario(reg_pp, base_pp, reg_pp.porcentaje))

        subtotal_base_pp = (
            sum(base_por_idx.values(), Decimal("0")) if base_por_idx is not None else precio_base
        )
        for regla_subtotal in reglas_contado_subtotal.values():
            contado_proy += q2(
                _calcular_aporte_monetario(
                    regla_subtotal, subtotal_base_pp, regla_subtotal.porcentaje
                )
            )

        if ignorar_pago_previo and not inp.abonos and inp.orden.fecha_entrega is not None:
            fin_ventana_teorico: date | None = None
            if regla_contado_dominante is not None:
                fin_ventana_teorico = limite_ventana_pago(
                    getattr(regla_contado_dominante, "ventana_pago_tipo", "entrega"),
                    getattr(regla_contado_dominante, "ventana_pago_dias", 3),
                    fecha_emision=inp.orden.fecha,
                    fecha_entrega=inp.orden.fecha_entrega,
                    dias_credito=inp.orden.dias_credito,
                    dias_tipo=regla_contado_dominante.ventana_dias_tipo,
                    feriados=inp.feriados,
                )
            if fin_ventana_teorico is None:
                fin_ventana_teorico = fin_ventana_contado(
                    inp.orden.fecha_entrega,
                    inp.engine_config.cash_window_business_days,
                    inp.feriados,
                )
            if inp.fecha_calculo > fin_ventana_teorico:
                contado_proy = Decimal("0")
                regla_contado_dominante = None
        return contado_proy, regla_contado_dominante, moneda_pago

    moneda_contado = ""
    if contado_evaluable:
        contado_proy, regla_contado_dominante, moneda_contado = _evaluar_contado(False)
    else:
        contado_proy = Decimal("0")
        regla_contado_dominante = None

    # (d) Descuento por Volumen (Litros o Unidades/Cajas) -- evaluado POR
    # REGLA, no agrupando primero por (marca, categoría raíz). Hallazgo de
    # auditoría (agosto 2026): el agrupado anterior por categoría raíz
    # significaba que una regla scoped a una subcategoría o presentación
    # específica (ej. "Elite", "1X6") NUNCA podía matchear ninguna línea,
    # porque el total de litros/cajas se calculaba antes de saber qué
    # regla se iba a evaluar. Ahora cada regla suma SOLO las líneas que
    # realmente le hacen match (marca + categoría/subcategoría/
    # presentación/categoría_madre, mismo criterio que Contado/Recompra).
    volumen_desc = Decimal("0.0")
    detalle_volumen: DescuentoAplicado | None = None

    def _match_marca_vol(regla_marca: str, marca_linea: str) -> bool:
        if not regla_marca or regla_marca == "*":
            return True
        if not marca_linea:
            return False
        return (
            regla_marca.upper() in marca_linea.upper()
            or marca_linea.upper() in regla_marca.upper()
        )

    def _match_categoria_vol(regla_categoria: str, ln: LineaOrden) -> bool:
        return _match_categoria(
            regla_categoria,
            ln.categoria,
            ln.presentacion,
            getattr(ln, "subcategoria", ""),
        ) or _match_categoria(regla_categoria, ln.categoria_madre)

    def _especificidad_vol(r: DescuentoVolumen) -> int:
        score = 0
        if r.marca != "*":
            score += 2
        if r.categoria != "*":
            score += 1
            if r.categoria.strip().upper() not in ("COMERCIAL", "INDUSTRIAL"):
                score += 1
        return score

    reglas_vol_vigentes = [
        r
        for r in descuentos_volumen_ok
        if _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha_orden)
        and _match_lista(
            getattr(r, "listas_aplicables", "*"),
            lista,
            inp.valid_ves or None,
            inp.valid_usd or None,
        )
        and not _excluida_por_lista(
            getattr(r, "listas_excluidas", ""),
            lista,
            inp.valid_ves or None,
            inp.valid_usd or None,
        )
        and _cumple_moneda_regla(r, moneda_pago_orden)
        and _cumple_filtros_cliente_y_cartera(r, inp)
        and ventana_pago_vigente(
            r.ventana_pago_tipo,
            r.ventana_pago_dias,
            fecha_ventana_orden,
            fecha_emision=inp.orden.fecha,
            fecha_entrega=inp.orden.fecha_entrega,
            dias_credito=inp.orden.dias_credito,
            dias_tipo=r.ventana_dias_tipo,
            feriados=inp.feriados,
        )
    ]

    candidatas_vol: list[dict[str, Any]] = []
    for r in reglas_vol_vigentes:
        matching_lines = [
            ln
            for ln in inp.lineas
            if _match_marca_vol(r.marca, ln.resolved_marca)
            and _match_categoria_vol(r.categoria, ln)
            and not _excluida_por_producto(r.productos_excluidos, ln.producto)
        ]
        if not matching_lines:
            continue

        unidad, _declarada = unidad_de_volumen(r)
        val_eval = sum(
            (_medir_linea_en_unidad(inp, ln, unidad) for ln in matching_lines),
            Decimal("0"),
        )

        modo_eval = str(getattr(r, "tipo_evaluacion", "orden") or "orden").strip().lower()
        if modo_eval in ("acumulado", "mes_calendario") and inp.historial_cliente_lineas:
            dias = int(getattr(r, "dias_evaluacion", 0) or 0)
            filtro_hist = str(r.filtro_historial or "todas").strip().lower()
            for orden_hist, lineas_hist in inp.historial_cliente_lineas:
                if orden_hist.fecha > fecha_orden:
                    continue
                if modo_eval == "mes_calendario":
                    if (orden_hist.fecha.year, orden_hist.fecha.month) != (
                        fecha_orden.year,
                        fecha_orden.month,
                    ):
                        continue
                elif dias > 0 and (fecha_orden - orden_hist.fecha).days > dias:
                    continue
                if filtro_hist == "facturadas" and not orden_hist.facturada:
                    continue
                if filtro_hist == "pagadas" and orden_hist.so_id not in inp.ordenes_pagadas_ids:
                    continue
                for lh in lineas_hist:
                    if not (
                        _match_marca_vol(r.marca, lh.resolved_marca)
                        and _match_categoria_vol(r.categoria, lh)
                        and not _excluida_por_producto(r.productos_excluidos, lh.producto)
                    ):
                        continue
                    val_eval += _medir_linea_en_unidad(
                        inp, lh, unidad, cantidad_override=max(lh.cantidad, Decimal("0"))
                    )

        if val_eval < r.min_unidades:
            continue
        if r.max_unidades and r.max_unidades < 999999 and val_eval > r.max_unidades:
            continue

        es_fijo_vol = (r.tipo_beneficio or "descuento").strip().lower() == "monto_fijo"
        if not es_fijo_vol and r.porcentaje <= 0:
            continue
        if es_fijo_vol and r.monto_fijo <= 0:
            continue

        cat_desc_vol = (r.categorias_descuento or "").strip()
        if cat_desc_vol and cat_desc_vol.upper() not in _CATEGORIAS_TODAS:
            pares_beneficio = [
                (idx_ln, ln)
                for idx_ln, ln in enumerate(inp.lineas)
                if not _excluida_por_producto(r.productos_excluidos, ln.producto)
                and _match_marca_vol(r.marca, ln.resolved_marca)
                and _match_categoria(
                    cat_desc_vol,
                    ln.categoria,
                    ln.presentacion,
                    getattr(ln, "subcategoria", ""),
                )
            ]
        else:
            pares_beneficio = [
                (idx_ln, ln)
                for idx_ln, ln in enumerate(inp.lineas)
                if _match_marca_vol(r.marca, ln.resolved_marca)
                and _match_categoria_vol(r.categoria, ln)
                and not _excluida_por_producto(r.productos_excluidos, ln.producto)
            ]
        lineas_beneficio = [ln for _, ln in pares_beneficio]
        indices_beneficio = [idx_ln for idx_ln, _ in pares_beneficio]

        if not lineas_beneficio and getattr(r, "aplica_a", "linea") != "subtotal":
            continue

        if unidad == UNIDAD_LITROS:
            unidad_tag = "L"
        elif unidad in ("USD", "DOLARES", "MONTO"):
            unidad_tag = " USD"
        elif unidad in ("PALETAS", "PALETA"):
            unidad_tag = " Paletas"
        elif unidad == "PAILAS":
            unidad_tag = " Pailas"
        else:
            unidad_tag = " Unid"
        min_tag = r.min_unidades
        etq_v = (r.etiqueta or "").strip()
        prefijo_v = f"{etq_v} " if etq_v else ""
        benef_v = f"${r.monto_fijo}" if es_fijo_vol else f"{r.porcentaje * 100}%"
        tag = f"{prefijo_v}{r.marca}/{r.categoria} (>={min_tag}{unidad_tag}): {benef_v}"
        candidatas_vol.append(
            {
                "regla": r,
                "lineas": lineas_beneficio,
                "indices": indices_beneficio,
                "especificidad": _especificidad_vol(r),
                "tag": tag,
            }
        )

    reglas_vol_subtotal: dict[str, tuple[Any, str]] = {}
    candidatas_linea = []
    for c in candidatas_vol:
        r = c["regla"]
        if getattr(r, "aplica_a", "linea") == "subtotal":
            existente = reglas_vol_subtotal.get(r.regla_id)
            if existente is None or r.porcentaje > existente[0].porcentaje:
                reglas_vol_subtotal[r.regla_id] = (r, c["tag"])
        else:
            candidatas_linea.append(c)

    def _sort_key_vol(item: dict[str, Any]) -> tuple[Any, ...]:
        reg_item: DescuentoVolumen = item["regla"]
        modo = (reg_item.modo_desempate or "mayor_pct").strip().lower()
        if modo == "especificidad":
            return (item["especificidad"], reg_item.porcentaje, reg_item.monto_fijo)
        return (reg_item.porcentaje, reg_item.monto_fijo, item["especificidad"])

    candidatas_linea.sort(key=_sort_key_vol, reverse=True)

    def _calcular_volumen_con_bases(
        bases_idx: dict[int, Decimal],
    ) -> tuple[Decimal, DescuentoAplicado | None, list[tuple[list[int], Decimal]]]:
        vol_acc = Decimal("0.0")
        det_tags: list[str] = []
        comps_v: list[dict[str, Any]] = []
        reds_v: list[tuple[list[int], Decimal]] = []
        sub_base_v = sum(bases_idx.values(), Decimal("0"))
        all_idxs_v = list(bases_idx.keys())
        for regla_subtotal, tag in reglas_vol_subtotal.values():
            aporte = q2(
                _calcular_aporte_monetario(regla_subtotal, sub_base_v, regla_subtotal.porcentaje)
            )
            if aporte > Decimal("0"):
                vol_acc += aporte
                det_tags.append(tag)
                reds_v.append((all_idxs_v, aporte))
                comps_v.append(
                    {
                        "regla_id": getattr(regla_subtotal, "regla_id", ""),
                        "descripcion": tag,
                        "monto": str(q2(aporte)),
                        "porcentaje": str(regla_subtotal.porcentaje),
                        "base": str(q2(sub_base_v)),
                        "alcance": "subtotal de la orden",
                    }
                )
        idxs_reclamadas: set[int] = set()
        for c in candidatas_linea:
            idxs_libres = [i for i in c["indices"] if i not in idxs_reclamadas]
            if not idxs_libres:
                continue
            subt_libre = sum((bases_idx[i] for i in idxs_libres), Decimal("0"))
            if subt_libre <= Decimal("0"):
                continue
            aporte_linea = q2(
                _calcular_aporte_monetario(c["regla"], subt_libre, c["regla"].porcentaje)
            )
            if aporte_linea > Decimal("0"):
                vol_acc += aporte_linea
                det_tags.append(c["tag"])
                reds_v.append((idxs_libres, aporte_linea))
                comps_v.append(
                    {
                        "regla_id": getattr(c["regla"], "regla_id", ""),
                        "descripcion": c["tag"],
                        "monto": str(q2(aporte_linea)),
                        "porcentaje": str(c["regla"].porcentaje),
                        "base": str(q2(subt_libre)),
                        "alcance": f"subtotal sin IVA ({len(idxs_libres)} línea(s) calificables)",
                    }
                )
            idxs_reclamadas.update(idxs_libres)
        if vol_acc <= Decimal("0"):
            return Decimal("0"), None, []
        det_obj = DescuentoAplicado(
            origen="volumen",
            descripcion="Dcto volumen " + ", ".join(det_tags),
            monto=q2(vol_acc),
            regla_id=(str(comps_v[0]["regla_id"]) if len(comps_v) == 1 else ""),
            porcentaje=(
                Decimal(str(comps_v[0]["porcentaje"])) if len(comps_v) == 1 else None
            ),
            base=(Decimal(str(comps_v[0]["base"])) if len(comps_v) == 1 else None),
            componentes=comps_v,
        )
        return q2(vol_acc), det_obj, reds_v

    bases_iniciales_orden = {
        idx_i: _precio_linea(inp, ln_i, lista) for idx_i, ln_i in enumerate(inp.lineas)
    }
    volumen_desc, detalle_volumen, reducciones_vol = _calcular_volumen_con_bases(
        bases_iniciales_orden
    )
    if volumen_desc > 0:
        excl_vol_rec = next(
            (
                ex
                for ex in inp.exclusiones
                if ex.activo
                and {
                    normalizar_componente_descuento(ex.regla_tipo_a),
                    normalizar_componente_descuento(ex.regla_tipo_b),
                }
                == {"volumen", "recurrencia"}
            ),
            None,
        )
        if excl_vol_rec is not None:
            modo_vr = (excl_vol_rec.modo_resolucion or "mayor_monto").strip().lower()
            ta_vr = normalizar_componente_descuento(excl_vol_rec.regla_tipo_a)
            gana_rec = (modo_vr == "gana_a" and ta_vr == "recurrencia") or (
                modo_vr == "gana_b" and ta_vr == "volumen"
            )
            if not gana_rec:
                pct_recompra = Decimal("0")
                detalle_recompra = None

    # (e) Descuento por Producto específico (SKU/código) -- independiente de
    # marca/categoría genérica, para promociones puntuales por producto.
    producto_desc = Decimal("0")
    detalle_producto: DescuentoAplicado | None = None
    if descuentos_producto_ok:
        moneda_pago_prod = moneda_pago_orden
        descuentos_producto_filtrados = []
        for rp in descuentos_producto_ok:
            if not _cumple_filtros_cliente_y_cartera(rp, inp):
                continue
            if not ventana_pago_vigente(
                rp.ventana_pago_tipo,
                rp.ventana_pago_dias,
                fecha_ventana_orden,
                fecha_emision=inp.orden.fecha,
                fecha_entrega=inp.orden.fecha_entrega,
                dias_credito=inp.orden.dias_credito,
                dias_tipo=rp.ventana_dias_tipo,
                feriados=inp.feriados,
            ):
                continue
            if rp.min_unidades > Decimal("0") or rp.max_unidades < Decimal("999999"):
                medido_pr = sum(
                    (
                        _medir_linea_en_unidad(inp, ln_pr, rp.unidad_medida)
                        for ln_pr in inp.lineas
                        if _match_producto_codigo(
                            rp.productos,
                            ln_pr.producto,
                            inp.codigos_por_producto.get(str(ln_pr.producto), ""),
                        )
                        and _match_marca(rp.marca, ln_pr.resolved_marca)
                        and _match_categoria(
                            rp.categoria,
                            ln_pr.categoria,
                            ln_pr.presentacion,
                            getattr(ln_pr, "subcategoria", ""),
                        )
                        and not _excluida_por_producto(rp.productos_excluidos, ln_pr.producto)
                        and not (
                            inp.codigos_por_producto.get(str(ln_pr.producto), "")
                            and _excluida_por_producto(
                                rp.productos_excluidos,
                                inp.codigos_por_producto.get(str(ln_pr.producto), ""),
                            )
                        )
                    ),
                    Decimal("0"),
                )
                if medido_pr < rp.min_unidades or medido_pr > rp.max_unidades:
                    continue
            descuentos_producto_filtrados.append(rp)

        reglas_producto_subtotal: dict[str, Any] = {}
        lineas_producto_match: list[tuple[int, LineaOrden, Any]] = []
        for idx_pr, ln in enumerate(inp.lineas):
            d_prod = descuento_producto_vigente(
                descuentos_producto_filtrados,
                marca=ln.resolved_marca,
                categoria=ln.categoria,
                producto=ln.producto,
                fecha=fecha_orden,
                lista_precios=lista,
                moneda_pago=moneda_pago_prod,
                presentacion=ln.presentacion,
                subcategoria=getattr(ln, "subcategoria", ""),
                valid_ves=inp.valid_ves or None,
                valid_usd=inp.valid_usd or None,
                codigo_catalogo=inp.codigos_por_producto.get(str(ln.producto), ""),
            )
            if d_prod is not None:
                if getattr(d_prod, "aplica_a", "linea") == "subtotal":
                    existente = reglas_producto_subtotal.get(d_prod.regla_id)
                    if existente is None or d_prod.porcentaje > existente.porcentaje:
                        reglas_producto_subtotal[d_prod.regla_id] = d_prod
                else:
                    lineas_producto_match.append((idx_pr, ln, d_prod))
    else:
        reglas_producto_subtotal = {}
        lineas_producto_match = []

    def _calcular_producto_con_bases(
        bases_idx: dict[int, Decimal],
    ) -> tuple[Decimal, DescuentoAplicado | None, list[tuple[list[int], Decimal]]]:
        if not lineas_producto_match and not reglas_producto_subtotal:
            return Decimal("0"), None, []
        prod_acc = Decimal("0")
        detalles_prod: list[str] = []
        componentes_prod: list[dict[str, Any]] = []
        reds_pr: list[tuple[list[int], Decimal]] = []
        for idx_pr, ln, d_prod in lineas_producto_match:
            base_ln = bases_idx[idx_pr]
            aporte_ln = q2(_calcular_aporte_monetario(d_prod, base_ln, d_prod.porcentaje))
            if aporte_ln > Decimal("0"):
                prod_acc += aporte_ln
                reds_pr.append(([idx_pr], aporte_ln))
                etq_pr = (d_prod.etiqueta or "").strip()
                lbl_pr = f"{etq_pr} {ln.producto}" if etq_pr else f"{ln.producto}"
                detalles_prod.append(f"{lbl_pr}: {d_prod.porcentaje * 100}%")
                componentes_prod.append(
                    {
                        "regla_id": getattr(d_prod, "regla_id", ""),
                        "descripcion": lbl_pr,
                        "monto": str(q2(aporte_ln)),
                        "porcentaje": str(d_prod.porcentaje),
                        "base": str(q2(base_ln)),
                        "alcance": "subtotal sin IVA (producto calificable)",
                    }
                )
        sub_base_pr = sum(bases_idx.values(), Decimal("0"))
        all_idxs_pr = list(bases_idx.keys())
        for regla_subtotal in reglas_producto_subtotal.values():
            aporte_sub = q2(
                _calcular_aporte_monetario(
                    regla_subtotal, sub_base_pr, regla_subtotal.porcentaje
                )
            )
            if aporte_sub > Decimal("0"):
                prod_acc += aporte_sub
                reds_pr.append((all_idxs_pr, aporte_sub))
                lbl_sub = (regla_subtotal.etiqueta or regla_subtotal.regla_id).strip()
                detalles_prod.append(f"{lbl_sub}: {regla_subtotal.porcentaje * 100}%")
                componentes_prod.append(
                    {
                        "regla_id": regla_subtotal.regla_id,
                        "descripcion": lbl_sub,
                        "monto": str(q2(aporte_sub)),
                        "porcentaje": str(regla_subtotal.porcentaje),
                        "base": str(q2(sub_base_pr)),
                        "alcance": "subtotal de la orden",
                    }
                )
        if prod_acc <= Decimal("0"):
            return Decimal("0"), None, []
        det_pr = DescuentoAplicado(
            origen="producto",
            descripcion="Dcto producto " + ", ".join(detalles_prod),
            monto=q2(prod_acc),
            regla_id=(
                str(componentes_prod[0]["regla_id"]) if len(componentes_prod) == 1 else ""
            ),
            porcentaje=(
                Decimal(str(componentes_prod[0]["porcentaje"]))
                if len(componentes_prod) == 1
                else None
            ),
            componentes=componentes_prod,
        )
        return q2(prod_acc), det_pr, reds_pr

    producto_desc, detalle_producto, reducciones_prod = _calcular_producto_con_bases(
        bases_iniciales_orden
    )

    def _calcular_recompra_con_bases(
        bases_idx: dict[int, Decimal],
    ) -> tuple[Decimal, DescuentoAplicado | None, list[tuple[list[int], Decimal]]]:
        if mejor_rec is None and not reglas_recompra_subtotal_sel:
            return Decimal("0"), None, []
        rec_monto = Decimal("0")
        comps_rec: list[dict[str, Any]] = []
        reds_rc: list[tuple[list[int], Decimal]] = []
        sub_total_rc = sum(bases_idx.values(), Decimal("0"))
        if mejor_rec is not None and getattr(mejor_rec, "aplica_a", "linea") != "subtotal":
            idxs_rec = indices_por_regla_rec.get(mejor_rec.regla_id, [])
            base_rec = sum((bases_idx[i] for i in idxs_rec), Decimal("0"))
            aporte_rec = q2(
                _calcular_aporte_monetario(mejor_rec, base_rec, mejor_rec.porcentaje)
            )
            if aporte_rec > Decimal("0"):
                rec_monto += aporte_rec
                reds_rc.append((idxs_rec, aporte_rec))
                comps_rec.append(
                    {
                        "regla_id": mejor_rec.regla_id,
                        "descripcion": (
                            mejor_rec.etiqueta or "Recompra sobre subtotal calificable"
                        ).strip(),
                        "monto": str(q2(aporte_rec)),
                        "porcentaje": str(mejor_rec.porcentaje),
                        "base": str(q2(base_rec)),
                        "alcance": "subtotal sin IVA (productos calificables)",
                    }
                )
        all_idxs_rc = list(bases_idx.keys())
        for regla_subtotal in reglas_recompra_subtotal_sel.values():
            aporte_rs = q2(
                _calcular_aporte_monetario(
                    regla_subtotal, sub_total_rc, regla_subtotal.porcentaje
                )
            )
            if aporte_rs > Decimal("0"):
                rec_monto += aporte_rs
                reds_rc.append((all_idxs_rc, aporte_rs))
                comps_rec.append(
                    {
                        "regla_id": regla_subtotal.regla_id,
                        "descripcion": (
                            regla_subtotal.etiqueta or "Recompra sobre subtotal"
                        ).strip(),
                        "monto": str(q2(aporte_rs)),
                        "porcentaje": str(regla_subtotal.porcentaje),
                        "base": str(q2(sub_total_rc)),
                        "alcance": "subtotal de la orden",
                    }
                )
        if rec_monto <= Decimal("0"):
            return Decimal("0"), None, []
        etq_rec = (mejor_rec.etiqueta if mejor_rec is not None else "").strip()
        det_rc = DescuentoAplicado(
            origen="recurrencia",
            descripcion=etq_rec or "Recompra recurrencia",
            monto=q2(rec_monto),
            componentes=comps_rec,
            regla_id=(str(comps_rec[0]["regla_id"]) if len(comps_rec) == 1 else ""),
            porcentaje=mejor_rec.porcentaje if mejor_rec is not None else None,
        )
        return q2(rec_monto), det_rc, reds_rc

    # (f) Efecto cascada entre descuentos compatibles (post-exclusión mutua):
    # Orden comercial: primera_compra -> volumen -> recurrencia -> producto -> contado.
    modo_acum = (
        str(getattr(inp.engine_config, "modo_acumulacion", "cascada") or "cascada")
        .strip()
        .lower()
    )
    rem_linea_casc: dict[int, Decimal] = dict(bases_iniciales_orden)
    if modo_acum == "cascada" and rem_linea_casc:
        sobrevivientes_pre = _aplicar_exclusiones(
            {
                "primera_compra": nc,
                "volumen": volumen_desc,
                "recurrencia": pct_recompra,
                "producto": producto_desc,
                "contado": contado_proy,
            },
            inp.exclusiones,
        )

        def _aplicar_reducciones(reds: list[tuple[list[int], Decimal]]) -> None:
            for idxs_sel, desc_sel in reds:
                sub_sel = sum((rem_linea_casc[i] for i in idxs_sel), Decimal("0"))
                if sub_sel > Decimal("0") and desc_sel > Decimal("0"):
                    factor_rem = max(Decimal("0"), sub_sel - desc_sel) / sub_sel
                    for i in idxs_sel:
                        rem_linea_casc[i] = rem_linea_casc[i] * factor_rem

        hubo_etapa_previa = False
        if sobrevivientes_pre["primera_compra"] > Decimal("0"):
            _aplicar_reducciones([(list(rem_linea_casc.keys()), q2(nc))])
            hubo_etapa_previa = True

        if sobrevivientes_pre["volumen"] > Decimal("0"):
            if hubo_etapa_previa:
                volumen_desc, detalle_volumen, reducciones_vol = _calcular_volumen_con_bases(
                    rem_linea_casc
                )
            _aplicar_reducciones(reducciones_vol)
            hubo_etapa_previa = True

        if sobrevivientes_pre["recurrencia"] > Decimal("0"):
            if hubo_etapa_previa:
                pct_recompra, detalle_recompra, reducciones_rec = _calcular_recompra_con_bases(
                    rem_linea_casc
                )
            _aplicar_reducciones(reducciones_rec)
            hubo_etapa_previa = True

        if sobrevivientes_pre["producto"] > Decimal("0"):
            if hubo_etapa_previa:
                producto_desc, detalle_producto, reducciones_prod = _calcular_producto_con_bases(
                    rem_linea_casc
                )
            _aplicar_reducciones(reducciones_prod)
            hubo_etapa_previa = True

        if contado_evaluable and hubo_etapa_previa and contado_proy > Decimal("0"):
            contado_proy, regla_contado_dominante, moneda_contado = _evaluar_contado(
                False, base_por_idx=rem_linea_casc
            )

    lista_usd_name = _lista_usd_activa(inp)
    try:
        precio_target_usd = sum(
            (_precio_linea(inp, ln, lista_usd_name) for ln in inp.lineas), Decimal("0")
        )
    except KeyError:
        precio_target_usd = precio_base

    # (c) Diferencial Cambiario (sección 4.3c) -- explicado por el usuario,
    # agosto 2026. Solo para órdenes NACIDAS en lista VES, y solo se suma al
    # teórico/lista VES (nunca al USD) -- por eso todo el bloque está detrás
    # de ``pura_bcv``, que en TODOS los call sites de ``_calcular_componentes``
    # es exactamente "estamos evaluando la lista VES de esta orden" (ver
    # ``_teoricos_por_lista``/``calcular_factura``: pura_bcv=True siempre
    # acompaña lista=lista_ves, nunca lista_usd).
    #
    # Reemplaza 3 mecanismos legacy (bcv_per_abono/nc_equiparar/bcv_cierre)
    # que no correspondían a ninguna de las 2 reglas reales de negocio:
    #   - Regla 1 (fijo): pago EXCLUSIVAMENTE en USD (moneda_abono=USD en
    #     TODOS los abonos) y orden pagada 100% según el teórico USD ->
    #     descuento fijo (``porcentaje_fijo`` de la regla vigente
    #     tipo_diferencial='fijo_35_ves_usd', ese mismo % es también el
    #     TOPE de la regla 2).
    #   - Regla 2 ("equiparar"): pago mixto (VES+USD) o solo VES valorado a
    #     tasa Binance, orden pagada 100% según el teórico USD, Y el
    #     cliente sin NINGÚN pago huérfano abierto en Odoo (ver
    #     ``EngineInputs.cliente_tiene_pagos_huerfanos``) -> NC variable =
    #     brecha entre el teórico VES y lo pagado a tasa BCV, topada por el
    #     % máximo de la regla 1.
    # Si ambas califican a la vez, se aplica la más favorable al cliente
    # (monto mayor) -- confirmado con el usuario.
    #
    # La "Regla 3" (candidatos a cierre de factura por diferencial del día)
    # NO es un descuento automático del motor -- es un reporte de
    # candidatos aparte (ver endpoint de candidatos de cierre) que gerencia
    # aprueba manualmente vía "Aprobar Descuento de Sistema".
    def _evaluar_diferencial(
        contado_para_brecha: Decimal,
    ) -> tuple[Decimal, Decimal, DescuentoAplicado | None]:
        """Diferencial cobrable, diferencial ya metido en el precio, y su detalle."""
        diferencial_cambiario = Decimal("0")
        diferencial_en_precio = Decimal("0")
        detalle_diferencial: DescuentoAplicado | None = None

        listas_ves_validas = set(inp.valid_ves) if inp.valid_ves else {_lista_ves_activa(inp)}
        es_lista_ves_nativa = str(inp.orden.lista_precios) in listas_ves_validas

        if inp.abonos and pura_bcv and es_lista_ves_nativa:
            vincs = [v for v, _ in inp.abonos]

            diferenciales_ok = _filtrar_por_pago_previo(
                inp.descuentos_diferencial, tiene_pago, cubre_ves, cubre_usd
            )
            reglas_dif_vigentes = [
                r
                for r in diferenciales_ok
                if _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha_orden)
                and _match_lista(
                    getattr(r, "listas_aplicables", "*"),
                    lista,
                    inp.valid_ves or None,
                    inp.valid_usd or None,
                )
            ]
            # UNA sola regla, no dos ramas. El usuario lo pidió tras ver que ya
            # eran la misma cosa (septiembre 2026): "¿cuál es ahora la
            # diferencia entre la regla de equiparar y la regla del 35 %?
            # ¿pueden unificarse?".
            #
            # Lo eran. Las dos preguntaban "¿el pago cubre el teórico USD?" y
            # las dos cerraban la brecha hasta lo pagado, topado al mismo
            # porcentaje. Lo que las separaba era ``todos_usd_puro`` -- si TODOS
            # los abonos estaban registrados con moneda USD -- y ese criterio es
            # frágil: el usuario aclaró que los pagos se registran en VES y que
            # el equivalente a las tres tasas se calcula solo. Que la regla
            # dependa de en qué casilla quedó el billete es justo lo que produjo
            # el caso S00010.
            #
            # Además el sustraendo ya era el mismo en la práctica:
            # ``valor_pagado_usd`` elige el equivalente según
            # ``tipo_tasa_abono``, que en producción vale BCV en el 100 % de las
            # 1.467 vinculaciones, o sea que devolvía siempre ``equiv_usd_bcv``
            # -- exactamente lo que usa ``valor_pagado_bcv_usd``.
            #
            # La regla unificada:
            #   · cobertura medida a BINANCE, el tipo de cambio que menos
            #     favorece al cliente. Para un pago en dólares las dos
            #     valoraciones son el monto nominal, así que la vieja rama fija
            #     entra sin cambiar.
            #   · brecha medida contra el precio REAL de la línea y contra lo que
            #     el pago vale en los términos de la factura (BCV).
            #   · la guarda de pagos huérfanos, que antes solo cubría a la rama
            #     "equiparar", vale ahora para las dos: es control de calidad
            #     del dato, no una distinción de negocio.
            #
            # El TOPE sale de ``porcentaje_fijo`` de la regla, editable desde
            # Configuración -> Diferencial Cambiario. Hoy es 0,35.
            reglas_dif_aplicables = [
                r
                for r in reglas_dif_vigentes
                if r.tipo_diferencial in ("fijo_35_ves_usd", "equiparar_binance")
            ]
            regla_max = max(
                reglas_dif_aplicables, key=lambda r: r.porcentaje_fijo, default=None
            )

            if regla_max is not None and not inp.cliente_tiene_pagos_huerfanos:
                diferencial_maximo = regla_max.porcentaje_fijo
                if diferencial_maximo > 0:
                    # Cobertura PROPORCIONAL, no todo-o-nada (rediseño pedido por
                    # el usuario, 28-sep-2026, caso real Elisa Alejandra Jiménez
                    # Suárez/S00468: pagó $693 de los $780 que exige el teórico
                    # USD -- 88,8% de cobertura -- y el gate binario ("o cubre el
                    # 100% o no le toca nada") le daba $0 de diferencial pese a
                    # haber pagado siempre en divisas. Antes de este cambio, un
                    # pago de $779,99 (99,9%) y uno de $10 (1,3%) daban EXACTAMENTE
                    # lo mismo: cero. Ahora el que pagó más cerca del teórico se
                    # lleva proporcionalmente más -- a cobertura 100% el resultado
                    # es idéntico al de antes (mismo min(techo, brecha)).
                    #
                    # Sin teórico USD (target<=0) no hay contra qué medir
                    # cobertura -- se trata como cobertura completa, igual que el
                    # gate binario anterior dejaba pasar cuando el target era 0.
                    # Los pagos incluyen IVA; ``precio_base``/``precio_target_usd``
                    # y las lineas NO. Comparar los dos tal cual subestimaba la
                    # brecha (caso Elisa S00468: pago $693 con IVA contra base
                    # sin IVA daba $175,71 de diferencial; la NC correcta era
                    # $357,51 sin IVA). Se lleva lo pagado a base sin IVA. Un
                    # agente de retencion no paga la parte retenida del IVA, asi
                    # que su pago solo lleva ``1 - retencion`` del IVA.
                    factor_iva = Decimal("1") + inp.engine_config.iva_rate * (
                        Decimal("1") - inp.retencion_iva_fraccion
                    )
                    # Odoo manda: con la orden YA facturada, solo lo que Odoo concilio cuenta
                    # como pagado. Las PENDIENTES son propuestas del FIFO sobre pagos que Odoo
                    # no repartio a esta factura y, sumadas, pasaban la factura y dejaban el
                    # diferencial en cero (caso S00542: 1.199 conciliados mas 779 pendientes
                    # daban $0; sin las pendientes, $646). Sin factura aun no hay nada que Odoo
                    # pueda conciliar: ahi las propuestas son la unica senal de pago y se
                    # conservan.
                    vincs_pagado = (
                        [v for v in vincs if v.estado == EstadoVinculacion.CONCILIADO]
                        if inp.orden.facturada
                        else vincs
                    )
                    target = precio_target_usd or Decimal("0")
                    hay_otros_desc_usd = (
                        nc + pct_recompra + contado_para_brecha + volumen_desc + producto_desc
                    ) > Decimal("0")
                    if hay_otros_desc_usd and target > Decimal("0"):
                        try:
                            inp_usd_dif = (
                                inp
                                if contado_para_brecha > Decimal("0")
                                else replace(inp, descuentos=[])
                            )
                            comp_usd_dif = _calcular_componentes(
                                inp_usd_dif,
                                lista_usd_name,
                                pura_bcv=False,
                                ignorar_pago_previo=True,
                            )
                            val_usd_dif = _aplicar_exclusiones(
                                {
                                    "primera_compra": comp_usd_dif.nc,
                                    "recurrencia": comp_usd_dif.pct_recompra,
                                    "contado": (
                                        comp_usd_dif.contado_proy
                                        if contado_para_brecha > Decimal("0")
                                        else Decimal("0")
                                    ),
                                    "volumen": comp_usd_dif.volumen,
                                    "producto": comp_usd_dif.producto,
                                },
                                inp.exclusiones,
                            )
                            neto_usd_dif = max(
                                Decimal("0"),
                                comp_usd_dif.precio_base
                                - sum(val_usd_dif.values(), Decimal("0")),
                            )
                            if neto_usd_dif > Decimal("0"):
                                target = neto_usd_dif
                        except KeyError:
                            pass
                    if target <= 0:
                        cobertura = Decimal("1")
                    else:
                        ratio = valor_pagado_binance_usd(vincs_pagado) / factor_iva / target
                        cobertura = min(Decimal("1"), max(Decimal("0"), ratio))
                    techo = precio_base * diferencial_maximo
                    val_pre_dif = _aplicar_exclusiones(
                        {
                            "primera_compra": nc,
                            "recurrencia": pct_recompra,
                            "contado": contado_para_brecha,
                            "volumen": volumen_desc,
                            "producto": producto_desc,
                        },
                        inp.exclusiones,
                    )
                    otros_desc_pre = sum(val_pre_dif.values(), Decimal("0"))
                    pagado_en_factura = valor_pagado_bcv_usd(vincs_pagado) / factor_iva
                    precio_real_neto_orden = sum(
                        (
                            _cantidad_efectiva(inp, ln)
                            * ln.precio_unitario
                            * (
                                Decimal("1")
                                if ln.descuento <= 0 or _es_linea_obsequio_aplicada(ln)
                                else Decimal("1") - ln.descuento / Decimal("100")
                            )
                            for ln in inp.lineas
                        ),
                        Decimal("0"),
                    )
                    # Sin líneas con precio propio no hay con qué medir la brecha:
                    # "no sé" no es "cero", así que manda el precio de lista.
                    if precio_real_neto_orden > Decimal("0"):
                        base_brecha = precio_real_neto_orden
                        descuento_ya_en_orden = max(
                            Decimal("0"), precio_base - precio_real_neto_orden
                        )
                        otros_desc_pendientes_brecha = max(
                            Decimal("0"), otros_desc_pre - descuento_ya_en_orden
                        )
                    else:
                        base_brecha = precio_base
                        otros_desc_pendientes_brecha = otros_desc_pre
                    brecha = max(
                        Decimal("0"),
                        base_brecha - otros_desc_pendientes_brecha - pagado_en_factura,
                    )
                    diferencial_cambiario = _aplicar_tope_regla(
                        regla_max, min(techo, brecha) * cobertura
                    )
                    precio_lista_lineas = sum(
                        (_cantidad_efectiva(inp, ln) * ln.precio_unitario for ln in inp.lineas),
                        Decimal("0"),
                    )
                    if diferencial_cambiario <= 0 and precio_lista_lineas > 0:
                        brecha_lista = max(
                            Decimal("0"), precio_lista_lineas - otros_desc_pre - pagado_en_factura
                        )
                        diferencial_en_precio = _aplicar_tope_regla(
                            regla_max,
                            min(precio_lista_lineas * diferencial_maximo, brecha_lista) * cobertura,
                        )
                    if diferencial_cambiario > 0:
                        pct_str = f"{diferencial_maximo * 100:.1f}%"
                        cobertura_str = (
                            f", cobertura {cobertura * 100:.0f}%" if cobertura < 1 else ""
                        )
                        etq_dif = (regla_max.etiqueta or "Diferencial Cambiario").strip()
                        detalle_diferencial = DescuentoAplicado(
                            origen="bcv_completo",
                            descripcion=(
                                f"{etq_dif} (tope {pct_str}, "
                                f"brecha hasta lo pagado{cobertura_str})"
                            ),
                            monto=q2(diferencial_cambiario),
                            regla_id=getattr(regla_max, "regla_id", "") or "",
                            porcentaje=diferencial_maximo,
                            base=q2(base_brecha),
                        )
        return diferencial_cambiario, diferencial_en_precio, detalle_diferencial

    diferencial_cambiario, diferencial_en_precio, detalle_diferencial = _evaluar_diferencial(
        contado_proy
    )

    # El diferencial cambiario cambia el camino del pago. Un pago en bolívares que se le
    # reconoce al cliente al tipo de cambio Binance es, para efectos del contado, un pago en
    # USD: aplican las reglas de contado en dólares (8 %, 6 %, 3 %) y NO las propias del camino
    # BCV en bolívares (20 %, 15 %). Decisión del usuario (22-oct-2026, S01226: se le dio
    # diferencial y contado del 8 %; el 20 % no aplicaba). Configurable: el par «contado_ves» <->
    # «bcv_completo» en la tabla de exclusiones; sin él, el contado se evalúa como antes.
    if (
        contado_evaluable
        and moneda_contado == "VES"
        and (diferencial_cambiario > 0 or diferencial_en_precio > 0)
        and (
            ("contado_ves", "bcv_completo") in _pares_exclusion(inp.exclusiones)
            or contado_proy == Decimal("0")
        )
    ):
        contado_proy, regla_contado_dominante, _ = _evaluar_contado(
            True,
            base_por_idx=rem_linea_casc if modo_acum == "cascada" else None,
        )
        diferencial_cambiario, diferencial_en_precio, detalle_diferencial = (
            _evaluar_diferencial(contado_proy)
        )

    return _Componentes(
        precio_base=precio_base,
        pct_recompra=pct_recompra,
        contado_proy=contado_proy,
        diferencial_cambiario=diferencial_cambiario,
        volumen=volumen_desc,
        nc=nc,
        detalle_recompra=detalle_recompra,
        detalle_volumen=detalle_volumen,
        detalle_diferencial=detalle_diferencial,
        detalle_nc=detalle_nc,
        regla_contado_dominante=regla_contado_dominante,
        producto=producto_desc,
        detalle_producto=detalle_producto,
        diferencial_en_precio=diferencial_en_precio,
        flags={
            "contado_evaluable": contado_evaluable,
            "promo_sin_precio": promo_sin_precio,
        },
    )


def conceptos_descuento_teorico(
    inp: EngineInputs, lista: str, pura_bcv: bool
) -> list[dict[str, Any]]:
    """Desglose de conceptos que conforman ``descuentos_teorico_ves``/``_usd``

    (Fase 6, modal de detalle en ``/api/ventas/{so_id}/detalle``): qué
    reglas explican el descuento teórico de ESA lista específica. Cubre los
    mismos componentes que suma ``_teoricos_por_lista`` -- obsequio/primera
    compra, recompra, contado, volumen y producto, con las exclusiones
    mutuas ya resueltas -- para que el desglose cuadre con el total que se
    muestra al lado. NO incluye BCV-completo, que se calcula por abono y no
    es proyectable sin saber cómo pagará el cliente.

    Bug real corregido junto con ``_teoricos_por_lista`` (auditoría agosto
    2026): faltaban aquí los conceptos de obsequio y de descuento por
    producto, así que el modal listaba conceptos que sumaban menos que el
    total teórico de la fila.
    """
    try:
        comp = _calcular_componentes(inp, lista, pura_bcv, ignorar_pago_previo=True)
    except KeyError:
        return []
    valores = _aplicar_exclusiones(
        {
            "primera_compra": comp.nc,
            "recurrencia": comp.pct_recompra,
            "contado": comp.contado_proy,
            "volumen": comp.volumen,
            "producto": comp.producto,
        },
        inp.exclusiones,
    )
    conceptos: list[dict[str, Any]] = []
    if comp.detalle_nc is not None and valores["primera_compra"] > 0:
        conceptos.append(
            {
                "concepto": comp.detalle_nc.descripcion,
                "monto": comp.detalle_nc.monto,
                "origen": comp.detalle_nc.origen,
                "regla_id": comp.detalle_nc.regla_id,
                "porcentaje": comp.detalle_nc.porcentaje,
                "componentes": comp.detalle_nc.componentes,
            }
        )
    if comp.detalle_recompra is not None and valores["recurrencia"] > 0:
        conceptos.append(
            {
                "concepto": comp.detalle_recompra.descripcion,
                "monto": comp.detalle_recompra.monto,
                "origen": comp.detalle_recompra.origen,
                "regla_id": comp.detalle_recompra.regla_id,
                "porcentaje": comp.detalle_recompra.porcentaje,
                "componentes": comp.detalle_recompra.componentes,
            }
        )
    if valores["contado"] > 0:
        etq_teorico_pp = (
            (getattr(comp.regla_contado_dominante, "etiqueta", "") or "").strip()
            if comp.regla_contado_dominante is not None
            else ""
        )
        conceptos.append(
            {
                "concepto": etq_teorico_pp or "Contado por marca/categoría",
                "monto": q2(valores["contado"]),
                "origen": "contado",
                "regla_id": (
                    getattr(comp.regla_contado_dominante, "regla_id", "") or ""
                    if comp.regla_contado_dominante is not None
                    else ""
                ),
                "porcentaje": (
                    getattr(comp.regla_contado_dominante, "porcentaje", None)
                    if comp.regla_contado_dominante is not None
                    else None
                ),
                "componentes": None,
            }
        )
    if comp.detalle_volumen is not None and valores["volumen"] > 0:
        conceptos.append(
            {
                "concepto": comp.detalle_volumen.descripcion,
                "monto": comp.detalle_volumen.monto,
                "origen": comp.detalle_volumen.origen,
                "regla_id": comp.detalle_volumen.regla_id,
                "porcentaje": comp.detalle_volumen.porcentaje,
                "componentes": comp.detalle_volumen.componentes,
            }
        )
    if comp.detalle_producto is not None and valores["producto"] > 0:
        conceptos.append(
            {
                "concepto": comp.detalle_producto.descripcion,
                "monto": comp.detalle_producto.monto,
                "origen": comp.detalle_producto.origen,
                "regla_id": comp.detalle_producto.regla_id,
                "porcentaje": comp.detalle_producto.porcentaje,
                "componentes": comp.detalle_producto.componentes,
            }
        )
    return conceptos


def _teoricos_por_lista(
    inp: EngineInputs, pura_bcv: bool, lista_ves_name: str, lista_usd_name: str
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Tarea 3a/3b/4a/4b: teóricos y descuentos correspondientes en cada

    lista vigente (VES y USD), reutilizando ``_calcular_componentes`` -- la
    misma función que calcula el neto real -- para no duplicar la lógica de
    descuentos fuera del motor. Devuelve
    ``(teorico_ves, teorico_usd, equivalente_usd, descuentos_ves, descuentos_usd)``.

    Bug real corregido (auditoría de reglas, agosto 2026): el usuario pidió
    verificar que la regla de obsequio recién arreglada
    (``promocion_primera_compra``) llegara a los teóricos de Ventas además
    del neto. No llegaba. Esta función sumaba solo
    ``pct_recompra + contado_proy + volumen``, dejando fuera ``nc``
    (obsequio/primera compra/promos recurrentes) y ``producto``
    (``descuentos_producto``, Panel 5). El neto real sí los cobra
    -- ``calcular_factura`` resta ``final_nc`` y ``final_producto``, y la
    capa web suma ``ncs_calculadas`` al total mostrado -- así que el
    teórico venía saliendo sistemáticamente MENOR que el descuento
    realmente aplicado, y una orden con obsequio parecía tener descuento
    "no explicado" al compararla contra su teórico. El docstring anterior
    justificaba la omisión diciendo que primera compra no era específica de
    una lista, pero eso solo describe la rama de obsequio por producto
    (valorada al ``precio_unitario`` real de la línea, igual en ambas
    listas): la rama porcentual de ``_evaluar_promociones_producto`` sí usa
    ``_precio_linea(inp, ln, lista)`` y da montos distintos en VES y USD.
    En cualquiera de los dos casos el monto pertenece al teórico de la
    lista, porque es exactamente lo que el neto de esa lista va a descontar.
    ``producto`` no tenía justificación alguna -- Panel 5 se agregó después
    y esta suma nunca se actualizó.

    Las exclusiones mutuas se resuelven aquí con el mismo
    ``_aplicar_exclusiones`` que usa ``calcular_factura``: antes el teórico
    las ignoraba por completo, lo que al incorporar ``nc`` habría hecho que
    teórico y neto discreparan justo en las órdenes donde obsequio y
    recompra compiten. ``bcv_completo`` sigue fuera: se calcula a partir de
    la moneda/tasa de los abonos reales, así que sin abonos no hay nada que
    proyectar (ver nota en ``_calcular_componentes``).
    """
    try:
        comp_ves = _calcular_componentes(
            inp, lista_ves_name, pura_bcv=True, ignorar_pago_previo=True
        )
    except KeyError:
        # Lista VES sin precio para algún producto en el resolver (ej. en
        # tests con catálogos parciales) -- no se puede derivar el teórico.
        comp_ves = _Componentes(
            precio_base=Decimal("0"),
            pct_recompra=Decimal("0"),
            contado_proy=Decimal("0"),
            diferencial_cambiario=Decimal("0"),
            volumen=Decimal("0"),
            nc=Decimal("0"),
        )
    try:
        comp_usd = _calcular_componentes(
            inp, lista_usd_name, pura_bcv=False, ignorar_pago_previo=True
        )
    except KeyError:
        comp_usd = _Componentes(
            precio_base=Decimal("0"),
            pct_recompra=Decimal("0"),
            contado_proy=Decimal("0"),
            diferencial_cambiario=Decimal("0"),
            volumen=Decimal("0"),
            nc=Decimal("0"),
        )
    def _total_descuentos(comp: _Componentes) -> Decimal:
        valores = _aplicar_exclusiones(
            {
                "primera_compra": comp.nc,
                "recurrencia": comp.pct_recompra,
                "contado": comp.contado_proy,
                "volumen": comp.volumen,
                "producto": comp.producto,
            },
            inp.exclusiones,
        )
        return sum(valores.values(), Decimal("0"))

    descuentos_ves = _total_descuentos(comp_ves)
    descuentos_usd = _total_descuentos(comp_usd)
    # 3a: "igual si nació en USD; teórico si nació en VES" -- en ambos casos
    # es el precio resuelto contra la lista USD vigente (mismo cálculo).
    equivalente_usd = comp_usd.precio_base
    return (
        q2(comp_ves.precio_base),
        q2(comp_usd.precio_base),
        q2(equivalente_usd),
        q2(descuentos_ves),
        q2(descuentos_usd),
    )


def calcular_teorico_orden_con_fallback(inp: EngineInputs) -> dict[str, Any]:
    """Teórico VES/USD de una orden + si usó precio de fallback (Fase 10,

    tabla ``ventas_teoricos`` -- punto de comparación FIJO fuera de
    BandejaFacturacion, ver docstring de esa tabla en ``db/schema.py``).

    Reusa ``_teoricos_por_lista`` (misma lógica que ``calcular_factura``,
    sin duplicarla) para los montos, y ``PriceResolver.fue_fallback`` --
    poblado por ``OdooPriceResolver.precio()`` durante ese mismo cálculo --
    para saber si ALGUNA línea de la orden no tenía precio fijo en la lista
    VES/USD específica (se resolvió con otra pricelist de respaldo o el
    precio de venta $ de la ficha). Esa señal (``usa_fallback_ves``/``_usd``)
    es la única razón para re-verificar un teórico ya guardado: si la lista
    se completa después con el precio faltante, el teórico cambiaría.
    """
    # Punto de comparacion FIJO de «lo que debio facturarse»: precio de lista bruto, sin el
    # descuento de linea de la orden (asi se puede alertar cuando se factura por debajo).
    inp = replace(inp, base_con_descuento_de_linea=False)
    # Mismo freeze de equivalentes que calcular_factura -- _calcular_
    # componentes (via BCV-completo) exige v.equiv_usd_bcv ya congelado.
    for v, _ in inp.abonos:
        congelar_en_vinculacion(v)

    lista_ves = _lista_ves_activa(inp)
    lista_usd = _lista_usd_activa(inp)
    (
        teorico_ves,
        teorico_usd,
        _equivalente_usd,
        descuentos_ves,
        descuentos_usd,
    ) = _teoricos_por_lista(inp, pura_bcv=True, lista_ves_name=lista_ves, lista_usd_name=lista_usd)

    resolver = inp.price_resolver
    usa_fallback_ves = any(resolver.fue_fallback(ln.producto, lista_ves) for ln in inp.lineas)
    usa_fallback_usd = any(resolver.fue_fallback(ln.producto, lista_usd) for ln in inp.lineas)

    return {
        "teorico_ves": teorico_ves,
        "teorico_usd": teorico_usd,
        "descuentos_teorico_ves": descuentos_ves,
        "descuentos_teorico_usd": descuentos_usd,
        "lista_ves_id": lista_ves,
        "lista_usd_id": lista_usd,
        "usa_fallback_ves": usa_fallback_ves,
        "usa_fallback_usd": usa_fallback_usd,
    }


def calcular_factura(inp: EngineInputs) -> BandejaFacturacion:
    """Calcula la fila de BandejaFacturacion para una orden (cierre híbrido)."""
    inp_pista = _con_pista_por_precio(inp)
    if inp_pista.base_con_descuento_de_linea and any(
        ln.descuento > Decimal("0") and not _es_linea_obsequio_aplicada(ln)
        for ln in inp_pista.lineas
    ):
        bruto_inp = replace(inp_pista, base_con_descuento_de_linea=False)
        bf_bruto = calcular_factura(bruto_inp)
        desc_no_dif_bruto = bf_bruto.ncs_calculadas + sum(
            (d.monto for d in bf_bruto.descuentos_detalle if d.origen != "bcv_completo"),
            Decimal("0"),
        )
        if desc_no_dif_bruto > Decimal("0"):
            pura_chk = es_ruta_bcv_pura([v for v, _ in inp_pista.abonos])
            lista_chk = _determinar_lista(inp_pista, pura_chk)
            precio_con_pct = sum(
                (_precio_linea(inp_pista, ln, lista_chk) for ln in inp_pista.lineas),
                Decimal("0"),
            )
            rebaja_pct_lista = bf_bruto.precio_base_calculado - precio_con_pct
            if Decimal("0") < rebaja_pct_lista <= desc_no_dif_bruto + Decimal("0.05"):
                return bf_bruto

    inp = inp_pista
    cfg = inp.engine_config
    vincs = [v for v, _ in inp.abonos]
    for v in vincs:
        congelar_en_vinculacion(v)

    pura_bcv = es_ruta_bcv_pura(vincs)
    lista = _determinar_lista(inp, pura_bcv)
    comp = _calcular_componentes(inp, lista, pura_bcv)

    (
        teorico_ves,
        teorico_usd,
        equivalente_usd,
        descuentos_teorico_ves,
        descuentos_teorico_usd,
    ) = _teoricos_por_lista(inp, pura_bcv, _lista_ves_activa(inp), _lista_usd_activa(inp))

    contado_evaluable = comp.flags["contado_evaluable"]
    valor_pagado = valor_pagado_usd(vincs) if vincs else Decimal("0")

    # Ventana de contado (sección 4.6) sobre la fecha de entrega. Si la
    # regla de Pronto Pago que matcheó especifica su propia "Ventana de
    # pago" (ventana_pago_tipo != "no_aplica"), esa ventana por-regla
    # reemplaza la ventana global de días hábiles (cash_window_business_days)
    # -- así el campo configurado en la regla realmente decide si el
    # contado se confirma, en vez de quedar sin efecto.
    fin_ventana: date | None = None
    within_window = False
    if inp.orden.fecha_entrega is not None:
        regla_dominante = comp.regla_contado_dominante
        fin_ventana = None
        if regla_dominante is not None:
            fin_ventana = limite_ventana_pago(
                getattr(regla_dominante, "ventana_pago_tipo", "entrega"),
                getattr(regla_dominante, "ventana_pago_dias", 3),
                fecha_emision=inp.orden.fecha,
                fecha_entrega=inp.orden.fecha_entrega,
                dias_credito=inp.orden.dias_credito,
                dias_tipo=regla_dominante.ventana_dias_tipo,
                feriados=inp.feriados,
            )
        if fin_ventana is None:
            fin_ventana = fin_ventana_contado(
                inp.orden.fecha_entrega, cfg.cash_window_business_days, inp.feriados
            )
        fechas_abono = [v.hora_pago_confirmada.date() for v in vincs]
        if fechas_abono:
            within_window = max(fechas_abono) <= fin_ventana
    window_expired = fin_ventana is not None and inp.fecha_calculo > fin_ventana
    # Exclusiones en optimista
    val_opt = _aplicar_exclusiones(
        {
            "primera_compra": comp.nc,
            "recurrencia": comp.pct_recompra,
            "contado": comp.contado_proy,
            "volumen": comp.volumen,
            "bcv_completo": comp.diferencial_cambiario,
            "producto": comp.producto,
        },
        inp.exclusiones,
    )

    descuentos_optimista = (
        val_opt["recurrencia"]
        + val_opt["contado"]
        + val_opt["bcv_completo"]
        + val_opt["volumen"]
        + val_opt["producto"]
    )
    neto_optimista = comp.precio_base - descuentos_optimista - val_opt["primera_compra"]

    exige_total_neto_iva = (
        comp.regla_contado_dominante is not None
        and (getattr(comp.regla_contado_dominante, "pago_previo_moneda", "cualquiera") or "")
        .strip()
        .lower()
        == "total_neto_iva"
    )
    if exige_total_neto_iva:
        factor_iva_cierre = Decimal("1") + cfg.iva_rate * (
            Decimal("1") - inp.retencion_iva_fraccion
        )
        objetivo_con_iva = max(Decimal("0"), neto_optimista) * factor_iva_cierre
        pagado_ruta = (
            valor_pagado_binance_usd(vincs)
            if _lista_es_usd(inp, lista)
            else valor_pagado_bcv_usd(vincs)
        )
        liquidado_optimista = bool(vincs) and pagado_ruta >= objetivo_con_iva - _EPS
        # Si la orden nació a precio VES (el más alto) y quedó pagado el 100% del neto
        # de la ruta Binance/USD (con sus descuentos de ruta + IVA), aplica igualmente.
        mon_regla_pp = (
            getattr(comp.regla_contado_dominante, "monedas_aplicables", "*") or "*"
        ).strip().upper()
        if (
            not liquidado_optimista
            and bool(vincs)
            and not _lista_es_usd(inp, lista)
            and mon_regla_pp != "VES"
        ):
            try:
                comp_usd_cierre = _calcular_componentes(
                    inp, _lista_usd_activa(inp), pura_bcv=False, ignorar_pago_previo=True
                )
                val_usd_cierre = _aplicar_exclusiones(
                    {
                        "primera_compra": comp_usd_cierre.nc,
                        "recurrencia": comp_usd_cierre.pct_recompra,
                        "contado": comp_usd_cierre.contado_proy,
                        "volumen": comp_usd_cierre.volumen,
                        "producto": comp_usd_cierre.producto,
                    },
                    inp.exclusiones,
                )
                neto_usd_cierre = max(
                    Decimal("0"),
                    comp_usd_cierre.precio_base - sum(val_usd_cierre.values(), Decimal("0")),
                )
                objetivo_usd_con_iva = neto_usd_cierre * factor_iva_cierre
                if (
                    comp_usd_cierre.precio_base > Decimal("0")
                    and valor_pagado_binance_usd(vincs) >= objetivo_usd_con_iva - _EPS
                ):
                    liquidado_optimista = True
            except KeyError:
                pass
    else:
        liquidado_optimista = valor_pagado >= neto_optimista - _EPS

    # Decisión del contado condicional (sección 4.0b).
    # Cuando ``pago_previo_moneda == 'total_neto_iva'`` (regla de negocio de Contado y
    # Pronto Pago acordada con dirección), el descuento en Bandeja real SOLO se otorga
    # cuando el pago cubre el 100% del neto con descuentos + IVA dentro de la ventana;
    # nunca se otorga como "proyectado" con abonos parciales.
    contado_confirmado = False
    contado_denied = False
    if contado_evaluable:
        if liquidado_optimista and within_window:
            contado_confirmado = True
        elif (liquidado_optimista and not within_window) or (
            window_expired and not liquidado_optimista
        ):
            contado_denied = True
    if exige_total_neto_iva:
        contado_incluido = contado_confirmado
    else:
        contado_incluido = contado_evaluable and not contado_denied

    if (
        exige_total_neto_iva
        and not contado_incluido
        and comp.contado_proy > 0
        and comp.diferencial_cambiario > 0
    ):
        # Recalcula sin contado para que la brecha del diferencial no reste un contado no otorgado.
        comp_sin_contado = _calcular_componentes(replace(inp, descuentos=[]), lista, pura_bcv)
        comp = replace(
            comp,
            diferencial_cambiario=comp_sin_contado.diferencial_cambiario,
            diferencial_en_precio=comp_sin_contado.diferencial_en_precio,
            detalle_diferencial=comp_sin_contado.detalle_diferencial,
        )

    # Exclusiones en el cálculo final
    contado_aplicado_base = comp.contado_proy if contado_incluido else Decimal("0")
    valores = _aplicar_exclusiones(
        {
            "primera_compra": comp.nc,
            "recurrencia": comp.pct_recompra,
            "contado": contado_aplicado_base,
            "volumen": comp.volumen,
            "bcv_completo": comp.diferencial_cambiario,
            "producto": comp.producto,
        },
        inp.exclusiones,
    )

    final_nc = valores["primera_compra"]
    final_recompra = valores["recurrencia"]
    final_contado = valores["contado"]
    final_volumen = valores["volumen"]
    final_diferencial = valores["bcv_completo"]
    final_producto = valores["producto"]

    # Apilamiento aditivo final (sección 4.1).
    detalle: list[DescuentoAplicado] = []
    if final_nc > 0 and comp.detalle_nc is not None:
        detalle.append(comp.detalle_nc)
    if final_recompra > 0 and comp.detalle_recompra is not None:
        detalle.append(comp.detalle_recompra)
    if final_contado > 0:
        etq_pp = (
            (getattr(comp.regla_contado_dominante, "etiqueta", "") or "").strip()
            if comp.regla_contado_dominante is not None
            else ""
        )
        base_lbl_pp = etq_pp if etq_pp else "contado por marca/categoría"
        detalle.append(
            DescuentoAplicado(
                regla_id=getattr(comp.regla_contado_dominante, "regla_id", "") or "",
                porcentaje=getattr(comp.regla_contado_dominante, "porcentaje", None),
                origen="contado",
                descripcion=(
                    base_lbl_pp
                    + (" (confirmado)" if contado_confirmado else " (proyectado)")
                ),
                monto=q2(final_contado),
            )
        )
    if final_diferencial > 0:
        if comp.detalle_diferencial is not None:
            detalle.append(comp.detalle_diferencial)
        else:
            detalle.append(
                DescuentoAplicado(
                    origen="bcv_completo",
                    descripcion="Diferencial Cambiario (por abono)",
                    monto=q2(final_diferencial),
                )
            )
    if final_volumen > 0 and comp.detalle_volumen is not None:
        detalle.append(comp.detalle_volumen)
    if final_producto > 0 and comp.detalle_producto is not None:
        detalle.append(comp.detalle_producto)

    # HALLAZGO (revisión de apilamiento, no corregido sin confirmar con
    # negocio primero): no hay piso/tope explícito aquí -- si varias reglas
    # en modo "subtotal" (o incluso "línea") se apilan sin una exclusión
    # configurada entre ellas, total_descuentos podría en teoría superar
    # precio_base y dejar `neto` negativo. Este riesgo ya existía antes de
    # aplica_a="subtotal" (con suficientes reglas "línea" apiladas también
    # se llega ahí); aplica_a solo lo hace más fácil de alcanzar porque cada
    # regla subtotal pesa sobre precio_base completo en vez de un subgrupo.
    # No se agrega un límite nuevo sin instrucción explícita porque
    # cambiaría montos ya validados en producción.
    total_descuentos = (
        final_recompra + final_contado + final_diferencial + final_volumen + final_producto
    )
    neto = comp.precio_base - total_descuentos - final_nc
    candidata = bool(vincs) and valor_pagado >= neto - _EPS

    requiere_revision = (
        any(v.es_tasa_heredada for v in vincs)
        or comp.diferencial_cambiario > 0
        or contado_denied
        or comp.flags["promo_sin_precio"]
        or inp.orden.tiene_devolucion  # devoluciones se revisan a mano
    )

    return BandejaFacturacion(
        so_id=inp.orden.so_id,
        lista_aplicada=lista,
        precio_base_calculado=q2(comp.precio_base),
        descuentos_detalle=detalle,
        total_descuentos=q2(total_descuentos),
        # ``final_nc``, no ``comp.nc``: el valor DESPUÉS de aplicar las
        # exclusiones entre reglas. Bug encontrado en la verificación de
        # escenarios (septiembre 2026): cuando una exclusión anulaba el
        # descuento de primera compra --pasa cuando dispara Recompra, que
        # lo excluye-- el detalle no se emitía (usa ``final_nc``) pero este
        # campo seguía reportando el valor previo. El resultado era una NC
        # que la pantalla no podía justificar con ningún renglón.
        #
        # ``total_motor`` nunca estuvo mal: ``neto`` ya usaba ``final_nc``.
        # Medido en producción: 7 filas de 724, por 28,50 en total, todas
        # con Recompra activa.
        ncs_calculadas=q2(final_nc),
        total_motor=q2(neto),
        requiere_revision=requiere_revision,
        candidata_a_cierre=candidata,
        estado=EstadoBandeja.CALCULADO,
        equivalente_lista_usd=equivalente_usd,
        teorico_lista_ves=teorico_ves,
        teorico_lista_usd=teorico_usd,
        descuentos_teorico_ves=descuentos_teorico_ves,
        descuentos_teorico_usd=descuentos_teorico_usd,
        diferencial_en_precio=q2(comp.diferencial_en_precio),
    )


# --- la unidad en que se cuenta un tramo de volumen --------------------------

UNIDAD_LITROS = "LITROS"
UNIDAD_POR_DEFECTO = "UNIDADES"


def unidad_de_volumen(regla: Any) -> tuple[str, bool]:
    """En que unidad se cuenta el tramo de una regla de volumen, y si estaba declarada.

    Trigesimoprimera pieza de la Fase 2.4. El motor decide el tramo con
    ``unidad == "LITROS"`` y trata cualquier otra cosa como unidades/cajas, pero la
    pantalla de reglas (``get_todas_reglas_descuento``) se quedo con la cascada
    ANTERIOR a la migracion de unificacion de nombres:

        u_med = str(getattr(r, "unidad_medida", "") or "").strip()
        if not u_med or u_med == "None":
            u_med = "LITROS" if (float(r.litros_minimo) > 0 and ...) else "CAJAS"

    ``litros_minimo`` **ya no existe** en ``DescuentoVolumen`` --la migracion lo
    elimino porque era el mismo dato con otro nombre-- asi que esa linea es un
    ``AttributeError`` que el ``except Exception`` del endpoint convierte en **500**.
    Una sola regla de volumen con la unidad vacia deja en blanco la pantalla de reglas
    entera, no solo esa fila. Se actualizo el motor y no la pantalla.

    Que el dato malo sea alcanzable no es una hipotesis: la columna es ``nullable=False``
    con ``server_default="UNIDADES"``, o sea que prohibe NULL pero **admite cadena
    vacia**, y el ``u_med == "None"`` de ese codigo prueba que la cadena "None" llego
    ahi alguna vez.

    **El segundo valor es la mitad del asunto.** Con ``False``, la unidad NO estaba en
    el dato: es la que el motor va a usar de todos modos, y la pantalla tiene que poder
    decir que la infirio. Adivinar en silencio entre litros y cajas decide si "10"
    significa diez litros o diez cajas, y de eso depende si un descuento por volumen se
    otorga o no.
    """
    crudo = str(getattr(regla, "unidad_medida", "") or "").strip().upper()
    if not crudo or crudo == "NONE":
        return UNIDAD_POR_DEFECTO, False
    return crudo, True
