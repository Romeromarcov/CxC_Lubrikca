"""Clasificación Comercial/Industrial de una orden (ítem 6, septiembre 2026).

Pedido del usuario: además de los flags reales de Odoo (categoría de
producto por línea), faltaba una forma de decidir si la ORDEN completa es
"Comercial" o "Industrial" combinando varias señales, ninguna de las
cuales por sí sola es suficiente:

- El vendedor que la tomó puede ser un vendedor "industrial".
- El cliente puede estar marcado como cliente "industrial" (dato que no
  existe en Odoo -- lo llena este sistema, ver ``clasificacion_clientes``).
- La lista de precios con la que nació la orden puede estar marcada como
  "industrial" (reusa el campo ``categoria`` que ya existe en el mapeo
  unificado de listas -- no hace falta una config nueva para esto).
- El volumen de las LÍNEAS cuyo producto es de categoría "Industrial" (dato
  real de Odoo, ``LineaOrden.categoria_madre``) puede superar un umbral en
  litros (por defecto 18,92 L -- el tamaño real de una paila en el
  catálogo).

Ninguna señal manda sola: la orden es "industrial" si CUALQUIERA DOS de
las cuatro se cumplen (decisión explícita del usuario), y "comercial" en
caso contrario -- incluyendo cuando falta información para evaluar alguna
señal (una señal ausente cuenta como "no cumplida", nunca como "sí").
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

COMERCIAL = "comercial"
INDUSTRIAL = "industrial"

UMBRAL_LITROS_INDUSTRIAL_DEFAULT = Decimal("18.92")
CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT = 2
CONFIG_KEY_PARAMETROS_INDUSTRIAL = "clasificacion_industrial_parametros"
CONFIG_KEY_UMBRAL_LITROS_INDUSTRIAL = "umbral_litros_clasificacion_industrial"


@dataclass(frozen=True)
class ClasificacionComercialIndustrial:
    clasificacion: str  # "comercial" | "industrial"
    criterios_cumplidos: int
    vendedor_industrial: bool
    cliente_industrial: bool
    lista_industrial: bool
    volumen_industrial: bool
    litros_industriales: Decimal
    umbral_litros: Decimal
    criterios_minimos: int = CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT


def clasificar_comercial_industrial(
    *,
    vendedor_industrial: bool,
    cliente_industrial: bool,
    lista_industrial: bool,
    litros_industriales: Decimal,
    umbral_litros: Decimal = UMBRAL_LITROS_INDUSTRIAL_DEFAULT,
    criterios_minimos: int = CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT,
    usar_vendedor: bool = True,
    usar_cliente: bool = True,
    usar_lista: bool = True,
    usar_volumen: bool = True,
) -> ClasificacionComercialIndustrial:
    """Aplica la regla configurable (por defecto "≥2 de 4") sobre las señales activas.

    Pura a propósito: quien llama resuelve cada señal (leer la tabla de
    vendedores, la de clasificación de clientes, el mapeo de listas, sumar
    litros de las líneas industriales) y le pasa el resultado ya
    calculado -- así esta función se prueba sin mockear repositorios ni
    Odoo, y se puede reusar donde haga falta (Ventas y Motor de Descuentos).
    """
    volumen_industrial = litros_industriales >= umbral_litros
    senales_evaluadas = (
        bool(vendedor_industrial) and bool(usar_vendedor),
        bool(cliente_industrial) and bool(usar_cliente),
        bool(lista_industrial) and bool(usar_lista),
        bool(volumen_industrial) and bool(usar_volumen),
    )
    criterios_cumplidos = sum(1 for s in senales_evaluadas if s)
    min_req = max(1, min(4, int(criterios_minimos or CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT)))
    clasificacion = INDUSTRIAL if criterios_cumplidos >= min_req else COMERCIAL
    return ClasificacionComercialIndustrial(
        clasificacion=clasificacion,
        criterios_cumplidos=criterios_cumplidos,
        vendedor_industrial=bool(vendedor_industrial) and bool(usar_vendedor),
        cliente_industrial=bool(cliente_industrial) and bool(usar_cliente),
        lista_industrial=bool(lista_industrial) and bool(usar_lista),
        volumen_industrial=bool(volumen_industrial) and bool(usar_volumen),
        litros_industriales=litros_industriales,
        umbral_litros=umbral_litros,
        criterios_minimos=min_req,
    )


def leer_parametros_clasificacion_industrial(repo: Any) -> dict[str, Any]:
    """Lee y normaliza los parámetros editables de clasificación Comercial vs Industrial."""
    umbral = UMBRAL_LITROS_INDUSTRIAL_DEFAULT
    criterios_minimos = CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT
    usar_cliente = True
    usar_vendedor = True
    usar_lista = True
    usar_volumen = True

    if repo is not None:
        try:
            raw_u = repo.get_config(CONFIG_KEY_UMBRAL_LITROS_INDUSTRIAL)
            if raw_u is not None and str(raw_u).strip() != "":
                u_dec = Decimal(str(raw_u).strip())
                if u_dec >= Decimal("0"):
                    umbral = u_dec
        except (InvalidOperation, ValueError, TypeError, AttributeError):
            pass

        try:
            raw_json = repo.get_config(CONFIG_KEY_PARAMETROS_INDUSTRIAL)
            if raw_json and isinstance(raw_json, str):
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    if "umbral_litros" in parsed and parsed["umbral_litros"] is not None:
                        u_p = Decimal(str(parsed["umbral_litros"]).strip())
                        if u_p >= Decimal("0"):
                            umbral = u_p
                    if "criterios_minimos" in parsed and parsed["criterios_minimos"] is not None:
                        criterios_minimos = max(1, min(4, int(parsed["criterios_minimos"])))
                    if "usar_cliente" in parsed:
                        usar_cliente = bool(parsed["usar_cliente"])
                    if "usar_vendedor" in parsed:
                        usar_vendedor = bool(parsed["usar_vendedor"])
                    if "usar_lista" in parsed:
                        usar_lista = bool(parsed["usar_lista"])
                    if "usar_volumen" in parsed:
                        usar_volumen = bool(parsed["usar_volumen"])
        except Exception:
            pass

    return {
        "umbral_litros": umbral,
        "criterios_minimos": criterios_minimos,
        "usar_cliente": usar_cliente,
        "usar_vendedor": usar_vendedor,
        "usar_lista": usar_lista,
        "usar_volumen": usar_volumen,
    }


def guardar_parametros_clasificacion_industrial(
    repo: Any,
    *,
    umbral_litros: Decimal,
    criterios_minimos: int = CRITERIOS_MINIMOS_INDUSTRIAL_DEFAULT,
    usar_cliente: bool = True,
    usar_vendedor: bool = True,
    usar_lista: bool = True,
    usar_volumen: bool = True,
) -> dict[str, Any]:
    """Persiste los parámetros de clasificación Industrial en ``app_settings``."""
    u_clean = max(Decimal("0"), Decimal(str(umbral_litros)))
    c_clean = max(1, min(4, int(criterios_minimos)))
    payload = {
        "umbral_litros": str(u_clean),
        "criterios_minimos": c_clean,
        "usar_cliente": bool(usar_cliente),
        "usar_vendedor": bool(usar_vendedor),
        "usar_lista": bool(usar_lista),
        "usar_volumen": bool(usar_volumen),
    }
    repo.set_config(CONFIG_KEY_UMBRAL_LITROS_INDUSTRIAL, str(u_clean))
    repo.set_config(CONFIG_KEY_PARAMETROS_INDUSTRIAL, json.dumps(payload))
    return {
        "umbral_litros": u_clean,
        "criterios_minimos": c_clean,
        "usar_cliente": bool(usar_cliente),
        "usar_vendedor": bool(usar_vendedor),
        "usar_lista": bool(usar_lista),
        "usar_volumen": bool(usar_volumen),
    }


def litros_de_lineas_industriales(
    lineas: list[Any], volumen_por_producto: dict[str, float]
) -> Decimal:
    """Suma de litros de las líneas cuya categoría de producto (dato real de

    Odoo, ``LineaOrden.categoria_madre``) es "Industrial". ``volumen_por_
    producto`` es ``{producto_id: litros por unidad}`` -- normalmente
    ``{p.producto_id: float(p.volumen) for p in repo.all_catalogo()}``, el
    mismo espejo que ya usa ``_litros_por_so_desde_espejo``.

    Un producto sin volumen en el catálogo aporta 0 -- "no sé cuánto mide"
    no puede sumar a favor de la clasificación industrial.
    """
    total = Decimal("0")
    for ln in lineas:
        if str(getattr(ln, "categoria_madre", "")).strip().lower() != "industrial":
            continue
        vol_unit = volumen_por_producto.get(str(ln.producto), 0.0)
        if not vol_unit:
            continue
        total += Decimal(str(ln.cantidad)) * Decimal(str(vol_unit))
    return total
