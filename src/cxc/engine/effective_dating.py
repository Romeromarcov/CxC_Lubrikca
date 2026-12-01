"""Effective dating — selección de la fila vigente a una fecha (sección 8.4).

Sin esto, cambiar un descuento rompería la conciliación de órdenes anteriores
con falsos rojos: una orden de hace dos semanas debe auditarse con el % que
regía entonces, no con el de hoy.
"""

from __future__ import annotations

from datetime import date

from ..models import (
    Condicion,
    DescuentoMarcaCategoria,
    DescuentoProducto,
    ReglaRecurrencia,
    TipoDescuento,
)


def _vigente(
    vigencia_desde: date,
    vigencia_hasta: date | None,
    activo: bool,
    fecha: date,
) -> bool:
    if not activo:
        return False
    if fecha < vigencia_desde:
        return False
    return not (vigencia_hasta is not None and fecha > vigencia_hasta)


def _especificidad(regla: DescuentoMarcaCategoria) -> int:
    """Prioridad de comodines: marca exacta pesa más que categoría exacta.

    Además, una presentación/subcategoría concreta (ej. PAILA o TAMBOR) pesa
    más que la categoría madre genérica (INDUSTRIAL o COMERCIAL).
    """
    score = 0
    if regla.marca != "*":
        score += 3
    if regla.categoria != "*":
        score += 1
        if regla.categoria.strip().upper() not in ("COMERCIAL", "INDUSTRIAL"):
            score += 1
    return score


_PRESENTACIONES_INDUSTRIALES = frozenset({"PAILA", "TAMBOR"})


def _match_una_categoria(rc: str, tc: str, pres: str, subcat: str) -> bool:
    if rc == "*":
        return True
    if rc == "PAILA":
        if "TAMBOR" in tc or "TAMBOR" in pres or "TAMBOR" in subcat:
            return False
        if "CAJA" in tc or "CAJA" in pres or "COMERCIAL" in tc:
            return False
        return (
            tc == "PAILA"
            or "PAILA" in tc
            or pres == "PAILA"
            or "PAILA" in pres
            or subcat == "PAILA"
            or "PAILA" in subcat
            or (tc == "INDUSTRIAL" and not pres and not subcat)
        )
    if rc == "TAMBOR":
        if "PAILA" in tc or "PAILA" in pres or "PAILA" in subcat:
            return False
        if "CAJA" in tc or "CAJA" in pres or "COMERCIAL" in tc:
            return False
        return (
            tc == "TAMBOR"
            or "TAMBOR" in tc
            or pres == "TAMBOR"
            or "TAMBOR" in pres
            or subcat == "TAMBOR"
            or "TAMBOR" in subcat
            or (tc == "INDUSTRIAL" and not pres and not subcat)
        )
    if rc == "CAJA":
        if tc == "CAJA" or "CAJA" in tc or pres == "CAJA" or "CAJA" in pres:
            return True
        return (tc == "COMERCIAL" or "COMERCIAL" in tc) and pres not in _PRESENTACIONES_INDUSTRIALES
    if rc == "COMERCIAL":
        return (
            tc in ("CAJA", "COMERCIAL")
            or "COMERCIAL" in tc
            or "CAJA" in tc
            or (pres == "CAJA" and "INDUSTRIAL" not in tc)
        )
    if rc == "INDUSTRIAL":
        return (
            tc in ("PAILA", "TAMBOR", "INDUSTRIAL")
            or "INDUSTRIAL" in tc
            or "PAILA" in tc
            or "TAMBOR" in tc
            or pres in _PRESENTACIONES_INDUSTRIALES
        )
    return bool(
        (tc and (rc == tc or rc in tc or tc in rc))
        or (pres and (rc == pres or rc in pres))
        or (subcat and (rc == subcat or rc in subcat or subcat in rc))
    )


def _match_categoria(
    regla_cat: str, target_cat: str, presentacion: str = "", subcategoria: str = ""
) -> bool:
    if not regla_cat or regla_cat == "*":
        return True
    rcs = [x.strip().upper() for x in regla_cat.split(",") if x.strip()]
    tc = (target_cat or "").strip().upper()
    pres = (presentacion or "").strip().upper()
    subcat = (subcategoria or "").strip().upper()
    return any(_match_una_categoria(rc, tc, pres, subcat) for rc in rcs)


def _match_marca(regla_marca: str, target_marca: str) -> bool:
    if not regla_marca or regla_marca == "*":
        return True
    if not target_marca:
        return False
    valid_marcas = [m.strip().upper() for m in str(regla_marca).split(",") if m.strip()]
    target_u = str(target_marca).strip().upper()
    return (
        "*" in valid_marcas
        or target_u in valid_marcas
        or any(vm in target_u or target_u in vm for vm in valid_marcas)
    )


def _excluida_por_lista(
    regla_excluidas: str,
    target_lista: str,
    valid_ves: list[str] | None = None,
    valid_usd: list[str] | None = None,
) -> bool:
    """True si esta regla NO debe aplicar a la lista de nacimiento dada.

    Criterio del usuario (septiembre 2026): "cuando dice que aplica a las
    listas VES, quiere decir que nunca debe aplicar a orden nacida con
    lista USD, porque aplicaría dos veces el 35%, pero no que aplique a
    todas las órdenes en lista VES, para eso el motor debe evaluar cada
    caso concreto".

    O sea: la configuración fija la PROHIBICIÓN, no el permiso. Lo que sí
    corresponde a cada orden concreta lo sigue decidiendo el motor.

    Acepta ids ("3,4") o los tokens LISTAS_USD / LISTAS_VES.
    """
    if not regla_excluidas or not str(target_lista or "").strip():
        return False
    excluidas = [x.strip().upper() for x in str(regla_excluidas).split(",") if x.strip()]
    if not excluidas:
        return False
    target = str(target_lista).strip()
    if target.upper() in excluidas:
        return True
    if "LISTAS_USD" in excluidas and target in [str(u) for u in (valid_usd or [])]:
        return True
    return "LISTAS_VES" in excluidas and target in [str(v) for v in (valid_ves or [])]


def _excluida_por_moneda(regla_excluidas: str, moneda_pago: str) -> bool:
    """True si la regla NO debe aplicar con esa moneda de pago."""
    if not regla_excluidas or not moneda_pago:
        return False
    excluidas = [m.strip().upper() for m in str(regla_excluidas).split(",") if m.strip()]
    return moneda_pago.upper() in excluidas


def _excluida_por_producto(regla_productos_excluidos: str, producto: str) -> bool:
    """True si el producto de la línea está en ``productos_excluidos`` de la regla."""
    if not regla_productos_excluidos or not producto:
        return False
    excluidos = [p.strip().upper() for p in str(regla_productos_excluidos).split(",") if p.strip()]
    if not excluidos:
        return False
    prod_u = str(producto).strip().upper()
    return prod_u in excluidos or any(ex == prod_u for ex in excluidos)


def _match_lista(
    regla_listas: str,
    target_lista: str,
    valid_ves: list[str] | None = None,
    valid_usd: list[str] | None = None,
) -> bool:
    if not regla_listas or regla_listas == "*":
        return True
    if not target_lista:
        return True
    valid_listas = [ln.strip() for ln in str(regla_listas).split(",") if ln.strip()]
    if "*" in valid_listas:
        return True
    target_str = str(target_lista).strip()
    if target_str in valid_listas:
        return True
    if "LISTAS_VES" in valid_listas:
        ves_lists = [str(v) for v in (valid_ves or ["5", "3"])]
        if target_str in ves_lists:
            return True
    if "LISTAS_USD" in valid_listas:
        usd_lists = [str(u) for u in (valid_usd or ["4", "7", "8", "USD"])]
        if target_str in usd_lists:
            return True
    return False


def _match_producto_especial(
    regla: DescuentoMarcaCategoria, producto_nombre: str, categoria: str
) -> bool:
    regla_id = (regla.regla_id or "").upper()
    rc = (regla.categoria or "").upper()

    # If the rule specifically targets ELITE or SS
    if "ELITE" in regla_id or "SS" in regla_id or "ELITE" in rc or "SS" in rc:
        p_upper = (producto_nombre or "").upper()
        c_upper = (categoria or "").upper()
        keywords = ["ELITE", "SS", "EXTRA PROTECCION", "EXTRA PROTECCIÓN"]
        if not any(k in p_upper or k in c_upper for k in keywords):
            return False
    return True


def descuento_vigente(
    reglas: list[DescuentoMarcaCategoria],
    *,
    marca: str,
    categoria: str,
    tipo: TipoDescuento,
    fecha: date,
    lista_precios: str = "*",
    producto: str = "",
    moneda_pago: str = "USD",
    presentacion: str = "",
    subcategoria: str = "",
    valid_ves: list[str] | None = None,
    valid_usd: list[str] | None = None,
) -> DescuentoMarcaCategoria | None:
    """Fila de DescuentosMarcaCategoria vigente para (marca, categoría) a ``fecha``, lista y
    moneda."""
    candidatas = []
    for r in reglas:
        if r.tipo_descuento != tipo:
            continue
        if not _match_marca(r.marca, marca):
            continue
        if not _match_categoria(r.categoria, categoria, presentacion, subcategoria):
            continue
        if not _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha):
            continue
        if not _match_lista(r.listas_aplicables, lista_precios, valid_ves, valid_usd):
            continue
        # La exclusión gana sobre cualquier permiso: es la prohibición
        # explícita que el usuario configura ("nunca a lista USD").
        if _excluida_por_lista(
            getattr(r, "listas_excluidas", ""), lista_precios, valid_ves, valid_usd
        ):
            continue
        if _excluida_por_moneda(getattr(r, "monedas_excluidas", ""), moneda_pago):
            continue
        if _excluida_por_producto(getattr(r, "productos_excluidos", ""), producto):
            continue
        if r.monedas_aplicables and r.monedas_aplicables != "*":
            valid_monedas = [
                m.strip().upper() for m in r.monedas_aplicables.split(",") if m.strip()
            ]
            if moneda_pago.upper() not in valid_monedas:
                continue
        if not _match_producto_especial(r, producto, categoria):
            continue
        candidatas.append(r)

    if not candidatas:
        return None
    return min(
        candidatas,
        key=lambda r: (-_especificidad(r), -r.porcentaje, r.regla_id),
    )


def regla_recurrencia_vigente(
    reglas: list[ReglaRecurrencia],
    *,
    condicion: Condicion,
    fecha: date,
) -> ReglaRecurrencia | None:
    """Regla de recurrencia vigente para la condición dada a ``fecha``.

    Empate: gana la de ``vigencia_desde`` más reciente (la regla más nueva
    aplicable), luego menor ``valor`` por conservadurismo.
    """
    candidatas = [
        r
        for r in reglas
        if r.condicion == condicion
        and _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha)
    ]
    if not candidatas:
        return None
    return max(
        candidatas,
        key=lambda r: (r.vigencia_desde, -r.valor),
    )


def _match_producto_codigo(
    regla_productos: str, producto: str, codigo_catalogo: str = ""
) -> bool:
    if not regla_productos or regla_productos == "*":
        return True
    if not producto and not codigo_catalogo:
        return False
    codigos = [p.strip().upper() for p in str(regla_productos).split(",") if p.strip()]
    if "*" in codigos:
        return True
    candidatos = [
        str(x).strip().upper()
        for x in (producto, codigo_catalogo)
        if str(x or "").strip()
    ]
    return any(cand in codigos or any(c in cand for c in codigos) for cand in candidatos)


def descuento_producto_vigente(
    reglas: list[DescuentoProducto],
    *,
    marca: str,
    categoria: str,
    producto: str,
    fecha: date,
    lista_precios: str = "*",
    moneda_pago: str = "USD",
    presentacion: str = "",
    subcategoria: str = "",
    valid_ves: list[str] | None = None,
    valid_usd: list[str] | None = None,
    codigo_catalogo: str = "",
) -> DescuentoProducto | None:
    """Regla de descuento por producto específico (SKU/código) vigente.

    Empate: gana la más específica (código de producto exacto sobre '*',
    luego marca/categoría exacta), luego el mayor porcentaje.
    """
    candidatas = []
    for r in reglas:
        if not _match_producto_codigo(r.productos, producto, codigo_catalogo):
            continue
        if _excluida_por_producto(getattr(r, "productos_excluidos", ""), producto):
            continue
        if codigo_catalogo and _excluida_por_producto(
            getattr(r, "productos_excluidos", ""), codigo_catalogo
        ):
            continue
        if not _match_marca(r.marca, marca):
            continue
        if not _match_categoria(r.categoria, categoria, presentacion, subcategoria):
            continue
        if not _vigente(r.vigencia_desde, r.vigencia_hasta, r.activo, fecha):
            continue
        if not _match_lista(r.listas_aplicables, lista_precios, valid_ves, valid_usd):
            continue
        if _excluida_por_lista(
            getattr(r, "listas_excluidas", ""), lista_precios, valid_ves, valid_usd
        ):
            continue
        if _excluida_por_moneda(getattr(r, "monedas_excluidas", ""), moneda_pago):
            continue
        if r.monedas_aplicables and r.monedas_aplicables != "*":
            valid_monedas = [
                m.strip().upper() for m in r.monedas_aplicables.split(",") if m.strip()
            ]
            if moneda_pago.upper() not in valid_monedas:
                continue
        candidatas.append(r)

    if not candidatas:
        return None

    def specificity(r: DescuentoProducto) -> int:
        score = 0
        if r.productos and r.productos != "*":
            score += 4
        if r.marca != "*":
            score += 2
        if r.categoria != "*":
            score += 1
        return score

    return max(
        candidatas,
        key=lambda r: (specificity(r), r.porcentaje, r.regla_id),
    )
