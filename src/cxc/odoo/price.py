"""Resolución de precio por pricelist contra Odoo (sección 4.2).

El motor lee el precio REAL del producto en la pricelist que aplica (no
multiplica por un factor). En producción esto consulta Odoo; el mapeo de nombre
lógico de lista (USD/BCV) → id de pricelist en Odoo es parametrizable y se
se administra desde Configuración (``/api/config/pricelist-mapeo``) y SETUP.md.

Excepción, agregada agosto 2026 (pedido explícito del usuario, ver
``FallbackFichaConfig``): SOLO cuando la pricelist pedida no tiene ninguna
regla de precio fijo para el producto, el fallback a la ficha del producto
sí aplica un factor -- reglas configurables por moneda/categoría de la
lista, nunca al precio real de una pricelist con regla propia.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from ..decimal_utils import to_decimal
from ..engine.price_resolver import PriceResolver

logger = logging.getLogger(__name__)

ExecuteFn = Callable[[str, str, list[Any], dict[str, Any]], Any]


@dataclass(frozen=True)
class FallbackFichaConfig:
    """Reglas de fallback a la ficha del producto cuando una pricelist no

    tiene precio fijo propio (pedido explícito del usuario, agosto 2026 --
    caso real orden S00868/producto 1655: la Lista #5 VES no tenía precio
    para ese producto, y el resolver caía silenciosamente al precio de la
    Lista #8 USD, dando Teórico VES == Teórico USD por coincidencia).

    A diferencia del fallback anterior (probar OTRAS pricelists
    configuradas), este va DIRECTO a ``list_price_usd`` de la ficha, con un
    ajuste que depende de la moneda/categoría de la lista que pidió el
    precio (no de qué producto sea):

    - VES comercial: ficha tal cual.
    - USD comercial: ficha × (1 − ``diferencial_fijo_pct``) -- mismo
      porcentaje que la regla de Diferencial Cambiario vigente
      ``fijo_35_ves_usd`` (hoy 35%), NO un valor separado -- si esa regla
      cambia, este fallback cambia con ella automáticamente.
    - Industrial (VES o USD): el resultado de la regla anterior, dividido
      entre ``(1 - ajuste_industrial_pct)`` -- el valor configurado
      (``ajuste_industrial_pct``) es el % de AUMENTO deseado (ej. 0.04 para
      +4%), no el divisor -- el divisor (0.96) se deriva de él.
    """

    moneda_por_lista: dict[int, str] = field(default_factory=dict)
    categoria_por_lista: dict[int, str] = field(default_factory=dict)
    diferencial_fijo_pct: Decimal = Decimal("0.35")
    ajuste_industrial_pct: Decimal = Decimal("0.04")

    def precio_fallback(self, pricelist_id: int, precio_ficha: Decimal) -> Decimal:
        moneda = self.moneda_por_lista.get(pricelist_id, "")
        categoria = self.categoria_por_lista.get(pricelist_id, "")
        base = (
            precio_ficha * (Decimal("1") - self.diferencial_fijo_pct)
            if moneda == "usd"
            else precio_ficha
        )
        if categoria == "industrial":
            divisor = Decimal("1") - self.ajuste_industrial_pct
            if divisor > Decimal("0"):
                base = base / divisor
        return base

# Caché COMPARTIDA a nivel de módulo (agosto 2026, Fase 2 del plan de
# rendimiento del usuario -- hallazgo real: el caché anterior era un dict
# por INSTANCIA, y ``recalculate_all_orders`` crea una instancia nueva de
# ``OdooPriceResolver`` en CADA ciclo (~cada 5 min) -- el caché moría con
# la instancia, así que cada ciclo repetía la consulta de precio a Odoo
# para CADA producto x lista, aunque las reglas de pricelist casi nunca
# cambian. TTL largo (horas, no minutos) porque no hay ninguna razón de
# negocio para que un precio fijo de pricelist cambie más seguido que eso.
_SHARED_PRICE_CACHE: dict[tuple[str, ...], tuple[Decimal, float]] = {}
_SHARED_VOLUMEN_CACHE: dict[str, tuple[Decimal, float]] = {}
_SHARED_CACHE_TTL_SECONDS = 6 * 3600.0


@dataclass(frozen=True)
class PrecioDeReglaVencida:
    """Un precio que se devolvió aunque su regla no cubría la fecha pedida.

    Es la mina 9 del inventario 1.1, y la más difícil de cazar de las nueve: el
    clasificador AST busca ``except`` vacíos y ceros por defecto, y esto no es
    ninguno de los dos. Devuelve un **dato real**, verdadero para otra fecha.

    ``desde`` y ``hasta`` son la vigencia de la regla que se usó, en texto y tal
    como Odoo las trae -- vacío cuando la regla no declara ese extremo. Sirven
    para ver de cuánto se pasó: una regla que venció ayer no es lo mismo que una
    que venció en abril.
    """

    producto: str
    lista: int
    fecha_pedida: str
    desde: str
    hasta: str
    reglas_disponibles: int


class OdooPriceResolver(PriceResolver):  # pragma: no cover - red externa (Odoo)
    """Lee el precio de un producto en una pricelist vía XML-RPC, con caché.

    ``pricelist_ids`` mapea el nombre lógico de lista del motor (p. ej. "USD",
    "BCV") al id de la ``product.pricelist`` correspondiente en Odoo.

    En Odoo 18 ``price_get`` no existe y los métodos privados de la pricelist no
    son invocables por XML-RPC, así que el precio se obtiene leyendo las reglas de
    ``product.pricelist.item`` de la lista (ver ``_precio_fijo_en_lista``). Si la
    lista no tiene regla para el producto se aplica el fallback a la ficha.
    """

    def __init__(
        self,
        execute: ExecuteFn,
        pricelist_ids: dict[str, int],
        fallback_pricelist_ids: list[int] | None = None,
        fallback_ficha: FallbackFichaConfig | None = None,
        paletas_por_producto: dict[str, Decimal] | None = None,
    ) -> None:
        self._execute = execute
        self._pricelist_ids = pricelist_ids
        self._paletas_por_producto = dict(paletas_por_producto or {})
        # Pedido explícito del usuario (agosto 2026): si se provee, el
        # fallback va DIRECTO a la ficha del producto con las reglas de
        # FallbackFichaConfig -- reemplaza el paso de "probar otras
        # pricelists" de abajo. None (default) preserva el comportamiento
        # anterior para quien no la pase todavía.
        self._fallback_ficha = fallback_ficha
        # Tarea 4 (auditoria saldos teoricos): ambas listas (USD y VES/BCV)
        # están fijadas en USD por definición de negocio -- si la lista
        # asignada a la orden no tiene una regla de precio fijo para el
        # producto (item nunca creado en esa pricelist puntual), se prueba
        # con las demás pricelists configuradas en Configuración antes de
        # rendirse a `list_price_usd` (que en la práctica suele estar en 0
        # para productos que Odoo nunca vendió por esa lista -- ver caso real
        # S00754/producto 1655: sin regla en pricelist 5, con regla en 8,
        # list_price_usd=0.0). Root cause del bug de "teórico = 0".
        self._fallback_pricelist_ids = list(fallback_pricelist_ids or [])
        # Claves de forma variable: (producto, lista, fecha) en precio(),
        # (producto, "volumen") en volumen().
        self._cache: dict[tuple[str, ...], Decimal] = {}
        # (producto, lista) -> True si el último precio() resuelto para ese
        # par NO vino de una regla fija en `lista` -- ver fue_fallback().
        self._fallback_flags: dict[tuple[str, str], bool] = {}
        # Precios que salieron de una regla de precio VENCIDA. Ver
        # ``precios_de_regla_vencida`` y la mina 9 del inventario 1.1: la señal
        # de "este teórico no es confiable" se enciende solo cuando NO hay
        # precio, y una lista con todas las reglas vencidas entrega precios
        # viejos con la misma cara que una al día. Esto los cuenta.
        self._reglas_vencidas: list[PrecioDeReglaVencida] = []

    def precios_de_regla_vencida(self) -> list[PrecioDeReglaVencida]:
        """Los precios que salieron de una regla que no cubria la fecha pedida.

        Se devuelve la lista y no un conteo a proposito: para decidir que hacer
        con la mina 9 hace falta saber **de cuanto se paso** cada uno. Una regla
        que vencio ayer no es lo mismo que una que vencio en abril, y el conteo
        solo no distingue.
        """
        return list(self._reglas_vencidas)

    def resumen_de_reglas_vencidas(self) -> str:
        """Una linea para el log o la pantalla, con el denominador."""
        if not self._reglas_vencidas:
            return "Ningun precio salio de una regla vencida."
        listas = sorted({r.lista for r in self._reglas_vencidas})
        productos = len({r.producto for r in self._reglas_vencidas})
        ej = self._reglas_vencidas[0]
        return (
            f"{len(self._reglas_vencidas)} precio(s) de regla VENCIDA, sobre "
            f"{productos} producto(s) y las listas {listas}. Ejemplo: producto "
            f"{ej.producto} en la lista {ej.lista}, fecha pedida {ej.fecha_pedida or 'sin fecha'}, "
            f"regla vigente {ej.desde or 'sin inicio'} a {ej.hasta or 'sin fin'}."
        )

    def _precio_fijo_en_lista(
        self, pricelist_id: int, prod_id: int, fecha: date | None
    ) -> Decimal | None:
        """Precio de la regla ``compute_price=fixed`` vigente a ``fecha`` en
        ``pricelist_id`` para ``prod_id``, o ``None`` si no hay ninguna."""
        try:
            rules = self._execute(
                "product.pricelist.item",
                "search_read",
                [
                    [
                        ["pricelist_id", "=", pricelist_id],
                        ["product_tmpl_id", "=", prod_id],
                        ["compute_price", "=", "fixed"],
                    ]
                ],
                {"fields": ["fixed_price", "date_start", "date_end"]},
            )
        except Exception:
            rules = []

        if not rules:
            return None

        matched = []
        from datetime import datetime

        for r in rules:
            d_start_str = r.get("date_start")
            d_end_str = r.get("date_end")
            d_start = (
                datetime.strptime(d_start_str[:10], "%Y-%m-%d").date() if d_start_str else None
            )
            d_end = datetime.strptime(d_end_str[:10], "%Y-%m-%d").date() if d_end_str else None

            if fecha:
                if d_start and fecha < d_start:
                    continue
                if d_end and fecha > d_end:
                    continue
            p_val = to_decimal(str(r.get("fixed_price") or "0"))
            matched.append((d_start or date.min, p_val))

        if matched:
            matched.sort(key=lambda x: x[0], reverse=True)
            return matched[0][1]

        # Ninguna regla cubre la fecha pedida y se devuelve la primera igual.
        #
        # El valor NO cambia: devolver ``None`` acá dejaría la pantalla sin
        # precio en vez de con un precio viejo, y eso mueve montos -- es una
        # decisión del usuario, no un efecto colateral. Lo que cambia es que
        # deja de pasar en silencio.
        primera = rules[0]
        self._reglas_vencidas.append(
            PrecioDeReglaVencida(
                producto=str(prod_id),
                lista=pricelist_id,
                fecha_pedida=fecha.isoformat() if fecha else "",
                desde=str(primera.get("date_start") or "")[:10],
                hasta=str(primera.get("date_end") or "")[:10],
                reglas_disponibles=len(rules),
            )
        )
        logger.warning(
            "Precio de regla VENCIDA: producto %s, lista %s, fecha pedida %s, "
            "regla usada vigente %s a %s (de %d reglas, ninguna cubre la fecha).",
            prod_id,
            pricelist_id,
            fecha.isoformat() if fecha else "sin fecha",
            primera.get("date_start") or "sin inicio",
            primera.get("date_end") or "sin fin",
            len(rules),
        )
        return to_decimal(str(primera["fixed_price"]))

    def precio(self, producto: str, lista: str, fecha: date | None = None) -> Decimal:
        clave = (producto, lista, fecha.isoformat() if fecha else "sin_fecha")
        if clave in self._cache:
            return self._cache[clave]
        cached_compartido = _SHARED_PRICE_CACHE.get(clave)
        if cached_compartido is not None:
            precio_cached, ts = cached_compartido
            if time.time() - ts < _SHARED_CACHE_TTL_SECONDS:
                self._cache[clave] = precio_cached
                return precio_cached

        pricelist_id: int | None
        if lista.isdigit():
            pricelist_id = int(lista)
        else:
            pricelist_id = self._pricelist_ids.get(lista)
            if not pricelist_id:
                try:
                    pricelist_id = int(lista)
                except Exception:
                    pricelist_id = self._pricelist_ids.get("USD", 4)

        try:
            prod_id = int(producto)
        except (ValueError, TypeError):
            prod_id = None

        precio: Decimal | None = None
        es_fallback = False
        if prod_id:
            n_vencidas = len(self._reglas_vencidas)
            precio = self._precio_fijo_en_lista(pricelist_id, prod_id, fecha)
            if len(self._reglas_vencidas) > n_vencidas:
                # El precio salio de una regla que NO cubre la fecha de la orden:
                # para el motor es lo mismo que no tener precio en una lista
                # vigente (``fue_fallback``) -- decision del usuario, 30-sep-2026:
                # en ese caso manda el precio que quedo en la propia orden.
                es_fallback = True
            if precio is None and self._fallback_ficha is None:
                # Comportamiento anterior (sin FallbackFichaConfig): probar
                # otras pricelists configuradas antes de rendirse a la
                # ficha -- se preserva solo para llamadores que todavía no
                # pasan la config nueva.
                es_fallback = True
                for fallback_id in self._fallback_pricelist_ids:
                    if fallback_id == pricelist_id:
                        continue
                    precio = self._precio_fijo_en_lista(fallback_id, prod_id, fecha)
                    if precio is not None:
                        break

        if precio is None:
            # Sin regla de precio fijo en la lista pedida (ni, en el modo
            # viejo, en ninguna de respaldo) -- usar el campo "Precio de
            # venta $" (list_price_usd) de la ficha del producto, NUNCA
            # "list_price" (esa está en VES, la moneda de la compañía en
            # Odoo -- tratarla como USD infla el precio ~800x). Verificado
            # en vivo: S00700/S00718, producto "GLOBAL MOTORGAS W SAE 40
            # (Tambor)" sin regla en la lista de la orden -- list_price
            # devuelve 1,457,052.51 (VES) vs list_price_usd 1,961.54 (USD).
            es_fallback = True
            precio_ficha = Decimal("0.0")
            if prod_id:
                try:
                    # Bug real en producción (agosto 2026, hallazgo al
                    # verificar el fallback en vivo para S00868): este
                    # campo (custom, no estándar de Odoo) solo existe con
                    # valor real en product.template -- leerlo desde
                    # product.product (variante) devuelve 0.0 SIEMPRE,
                    # aunque el id numérico coincida por casualidad con el
                    # template (caso de un solo variante por producto).
                    # Verificado en vivo: producto 1655,
                    # product.product.list_price_usd=0.0 vs
                    # product.template.list_price_usd=86.21. `prod_id` ya
                    # se usa como product_tmpl_id en
                    # ``_precio_fijo_en_lista`` (línea ~144), así que es
                    # consistente leerlo aquí también como template.
                    prod = self._execute(
                        "product.template", "read", [[prod_id]], {"fields": ["list_price_usd"]}
                    )
                    if prod and isinstance(prod, list) and len(prod) > 0:
                        precio_ficha = to_decimal(str(prod[0].get("list_price_usd") or "0.0"))
                except Exception:
                    precio_ficha = Decimal("0.0")
            # Pedido explícito del usuario: caso real S00868/producto 1655
            # (Sinoco Hidráulico 68 Paila) -- Lista #5 VES sin precio propio
            # caía silenciosamente al precio de la Lista #8 USD, dando
            # Teórico VES == Teórico USD por coincidencia. Con
            # FallbackFichaConfig, el fallback va directo a la ficha con el
            # ajuste que corresponde a la moneda/categoría de LA LISTA
            # PEDIDA (nunca a otra pricelist) -- ver docstring de esa clase.
            precio = (
                self._fallback_ficha.precio_fallback(pricelist_id, precio_ficha)
                if self._fallback_ficha is not None and pricelist_id is not None
                else precio_ficha
            )

        self._cache[clave] = precio
        # No cachear compartido un resultado de fallback ($0 por producto sin
        # regla de precio en ninguna lista candidata): ese "no hay regla" es
        # justo la señal que se re-verifica cuando alguien completa la
        # pricelist en Odoo (ver ``usa_fallback_ves``/``_usd`` en Ventas) --
        # cachearlo por horas ocultaría esa corrección hasta que expire.
        if not es_fallback:
            _SHARED_PRICE_CACHE[clave] = (precio, time.time())
        self._fallback_flags[(producto, lista)] = es_fallback
        return precio

    def fue_fallback(self, producto: str, lista: str) -> bool:
        return self._fallback_flags.get((producto, lista), False)

    def volumen(self, producto: str) -> Decimal:
        clave = (producto, "volumen")
        if clave in self._cache:
            return self._cache[clave]
        cached_compartido = _SHARED_VOLUMEN_CACHE.get(producto)
        if cached_compartido is not None:
            vol_cached, ts = cached_compartido
            if time.time() - ts < _SHARED_CACHE_TTL_SECONDS:
                self._cache[clave] = vol_cached
                return vol_cached

        vol = Decimal("0.0")
        try:
            prod_id = int(producto)
            prod = self._execute(
                "product.template", "read", [[prod_id]], {"fields": ["product_volume"]}
            )
            if prod and isinstance(prod, list) and len(prod) > 0:
                vol = to_decimal(str(prod[0].get("product_volume") or "0.0"))
        except Exception:
            vol = Decimal("0.0")

        self._cache[clave] = vol
        _SHARED_VOLUMEN_CACHE[producto] = (vol, time.time())
        return vol

    def unidades_por_paleta(self, producto: str) -> Decimal:
        return self._paletas_por_producto.get(str(producto).strip(), Decimal("0"))
