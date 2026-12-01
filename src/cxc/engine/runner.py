"""Runner del motor — cablea ``Repository`` + ``PriceResolver`` con el cálculo puro.

Arma los ``EngineInputs`` de cada orden a partir del repositorio (órdenes,
líneas, vinculaciones, métodos, tablas de descuento, feriados), corre
``calcular_factura`` y persiste la fila en BandejaFacturacion. También estampa
los equivalentes congelados de cada abono (una sola vez).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
from datetime import date
from decimal import Decimal
from typing import Any

from ..models import (
    BandejaFacturacion,
    Entrega,
    EstadoVinculacion,
    LineaOrden,
    MetodoPago,
    Moneda,
    OrdenVenta,
    TipoTasa,
    VentasTeorico,
    Vinculacion,
    set_marca_fallback,
)
from ..repositories import Repository
from .discounts import EngineInputs, calcular_factura, calcular_teorico_orden_con_fallback
from .price_resolver import PriceResolver

logger = logging.getLogger("cxc.engine")


# Versión del DESGLOSE que produce el motor. Entra en la huella para que
# un cambio en la FORMA del resultado dispare el recálculo de las órdenes
# ya guardadas, aunque sus líneas y su lista no hayan cambiado.
#
# Sin esto, agregar un campo nuevo al detalle lo deja vacío para siempre
# en todo lo histórico: la huella solo miraba líneas y lista, así que nada
# invalidaba lo ya calculado. Pasó al agregar ``regla_id`` (septiembre
# 2026, pedido del usuario para poder auditar de qué regla viene cada
# descuento): las 387 filas de descuento en producción quedaron con la
# columna vacía hasta forzar el recálculo por acá.
#
# Súbela cuando cambie QUÉ se guarda del cálculo, no cuando cambie el
# monto -- eso ya lo cubren las líneas y la lista.
VERSION_DESGLOSE_MOTOR = "11"


def _huella_de_abonos(vinculaciones: list[Vinculacion], orden: OrdenVenta) -> str:
    """Lo que de los pagos mueve el teorico: cuales son, cuanto, cuando y en que estado.

    Incluye ademas ``facturada`` y la fecha de entrega, porque cambian que pagos cuentan (con
    la orden facturada solo cuenta lo que Odoo concilio) y si el pago cae en la ventana del
    contado. No incluye los equivalentes congelados ni las tasas: se estampan despues de la
    primera vez que se calcula y moverian la huella sin que nada de fondo haya cambiado.
    """
    if not vinculaciones:
        return ""
    partes = sorted(
        f"{v.vinc_id}|{v.monto_aplicado}|{v.estado.value}|{v.hora_pago_confirmada:%Y-%m-%d}"
        for v in vinculaciones
    )
    partes.append(f"facturada={bool(orden.facturada)}|entrega={orden.fecha_entrega}")
    return hashlib.sha256("\n".join(partes).encode("utf-8")).hexdigest()[:12]


def fingerprint_lineas(
    lineas: list[LineaOrden], lista_precios: str = "", abonos: str = ""
) -> str:
    """Huella determinista de las líneas de una orden (agosto 2026, hallazgo

    real orden S00792: el teórico quedó mostrando una línea de producto que
    ya no existía y cantidades viejas porque nada disparaba un recálculo
    cuando la orden en sí cambiaba en Odoo, solo cuando faltaba precio en
    una lista -- ver ``VentasTeorico.lineas_fingerprint``). Cambia si Odoo
    edita cantidades, precios o el set de productos de la orden.

    ``lista_precios`` entra en la huella desde septiembre de 2026, cuando
    el teorico paso a calcularse contra la lista de NACIMIENTO de la
    orden (ver ``EngineInputs.pares_listas``). Antes de ese cambio la
    lista de la orden no influia en el teorico y dejarla fuera era
    inofensivo -- se verifico contra produccion y quedo documentado. Con
    el pareo si influye: una orden que cambia de lista en Odoo, sin tocar
    sus lineas, tiene que recalcular su teorico, y sin esto la huella no
    se moveria.

    ``abonos`` (octubre 2026, S01226) es la huella de lo pagado -- ver ``_huella_de_abonos``. El
    teorico incluye el diferencial cambiario y el contado, que dependen de los pagos: uno
    calculado ANTES de que el pago se vinculara mostraba cero descuento para siempre, porque
    nada lo volvia a calcular. Vacia (sin pagos) no altera la huella, asi que las ordenes sin
    pagos conservan la que ya tenian.
    """
    partes = sorted(
        f"{ln.linea_id}|{ln.producto}|{ln.cantidad}|{ln.precio_unitario}|{ln.descuento}"
        for ln in lineas
    )
    partes.append(f"__lista__|{str(lista_precios or '').strip()}")
    partes.append(f"__motor__|{VERSION_DESGLOSE_MOTOR}")
    if abonos:
        partes.append(f"__abonos__|{abonos}")
    return hashlib.sha256("\n".join(partes).encode("utf-8")).hexdigest()[:16]


# IVA venezolano, misma constante que usa /api/ventas para el teorico.
_IVA_TEORICO = Decimal("0.16")


def _objetivo_teorico(
    repo: Any, orden: OrdenVenta | None, valid_usd: list[str]
) -> Decimal | None:
    """Cuanto tenia que pagar esa orden segun su TEORICO, con impuestos.

    Es el objetivo del gate de Recompra desde septiembre de 2026 (decision
    del usuario): la orden anterior cuenta como pagada cuando cubrio su
    teorico, no el `amount_total` crudo de Odoo -- ese es el precio de
    lista SIN los descuentos que el cliente si se gano.

    Se toma el teorico de la referencia con la que NACIO la orden (USD si
    su lista es USD, VES si no), neto de sus descuentos y con impuestos,
    para compararlo contra `valor_pagado_usd`, que ya viene en dolares.

    None si la orden no tiene teorico calculado todavia: el llamador cae
    entonces al `monto_total`, que es el comportamiento anterior.
    """
    if orden is None:
        return None
    try:
        fila = next(
            (t for t in repo.all_ventas_teoricos() if t.so_id == orden.so_id), None
        )
    except Exception:
        return None
    if fila is None:
        return None
    es_usd = str(orden.lista_precios or "").strip() in set(valid_usd)
    bruto = fila.teorico_usd if es_usd else fila.teorico_ves
    desc = fila.descuentos_teorico_usd if es_usd else fila.descuentos_teorico_ves
    neto = bruto - desc
    if neto <= 0:
        return None
    return Decimal(neto) * (Decimal("1") + _IVA_TEORICO)


class EngineRunner:
    def __init__(
        self,
        repo: Repository,
        price_resolver: PriceResolver,
        engine_config: object,
    ) -> None:
        self._repo = repo
        self._resolver = price_resolver
        self._cfg = engine_config
        # Las vinculaciones que el último ``run_all`` NO pudo escribir porque
        # violaban una invariante de dinero, con su motivo. Quedan en la base
        # como estaban; quien corre el motor decide cómo avisar.
        self.vinculaciones_rechazadas: list[tuple[Vinculacion, Any]] = []

    def _abonos(self, vincs: list[Vinculacion]) -> list[tuple[Vinculacion, MetodoPago]]:
        """Abonos que el motor trata como dinero real.

        Cuentan tanto ``CONCILIADO`` (Odoo ya reconcilió el pago) como
        ``PENDIENTE`` -- el estado que la UI muestra como "en proceso de
        pago". Decisión de negocio del usuario (auditoría de producción,
        agosto 2026), que revierte la política "solo CONCILIADO" de la
        Fase 0: "en proceso de pago" se implementó justamente para que un
        pago ya vinculado se asuma como conciliado y se pueda facturar CON
        el descuento; la reconciliación posterior en Odoo lo confirma.

        Sin esto había un bloqueo real: Contado y Diferencial Cambiario
        exigen abono, pero una Vinculación solo llega a ``CONCILIADO``
        cuando Odoo reconcilia el pago contra una FACTURA -- o sea, cuando
        la orden YA se facturó. El descuento nunca alcanzaba a aplicarse
        en la factura; a lo sumo quedaba como Nota de Crédito posterior.

        Riesgo asumido explícitamente al tomar la decisión: una sugerencia
        FIFO automática equivocada (``confirmado_por='Auto-FIFO (daemon)'``)
        otorga descuento antes de que Odoo confirme nada. Se mitiga solo
        parcialmente: si Odoo termina reconciliando ese pago contra OTRA
        orden, ``_resincronizar_vinculaciones_con_odoo`` (``app.py``)
        re-apunta la Vinculación y el recálculo siguiente le quita el
        descuento a la orden equivocada. Un pago que nunca se reconcilia
        se queda otorgando descuento indefinidamente.

        La ventana de pago (Contado) se evalúa siempre contra la fecha REAL
        del abono (``Vinculacion.hora_pago_confirmada``, que viene de
        ``Pago.fecha_pago``), nunca la fecha en que se confirmó, así que el
        resultado no cambia cuando el estado se promueve a ``CONCILIADO``.
        """
        abonos: list[tuple[Vinculacion, MetodoPago]] = []
        for v in vincs:
            pago = self._repo.get_pago(v.pago_id)
            if pago is None:
                logger.warning("Vinculación %s sin pago %s; se omite", v.vinc_id, v.pago_id)
                continue
            metodo = self._repo.get_metodo_pago(pago.metodo_pago)
            if metodo is None:
                # Bug real corregido (agosto 2026, orden S00817/Michele
                # Carfora Vigliotti): ``metodos_pago`` -- tabla de
                # referencia sin panel propio en Configuración, nunca
                # sembrada -- estaba COMPLETAMENTE VACÍA en producción, así
                # que ESTE lookup fallaba para TODO pago, sin excepción, y
                # la Vinculación (ya CONCILIADO, confirmada por Odoo) se
                # descartaba entera de ``inp.abonos``. Eso apagaba, para
                # TODA orden del sistema, cualquier regla con
                # ``requiere_pago_previo=True`` (Contado/Pronto Pago,
                # Diferencial Cambiario) -- nunca había abonos que
                # evaluar. Ninguno de los campos de ``MetodoPago``
                # (moneda/tipo_tasa/es_contado) se lee en ningún otro
                # punto del motor (``Vinculacion.moneda_abono`` ya cubre
                # la moneda real del abono, con datos siempre presentes) --
                # el lookup solo servía, sin querer, como un gate que
                # excluía el pago cuando fallaba. Se construye un
                # MetodoPago de reserva a partir de la propia Vinculación
                # en vez de descartar el abono.
                logger.warning(
                    "Pago %s con método %s sin fila en metodos_pago; "
                    "se usa un MetodoPago de reserva (no se descarta el abono)",
                    pago.pago_id,
                    pago.metodo_pago,
                )
                metodo = MetodoPago(
                    metodo_id=str(pago.metodo_pago),
                    nombre="",
                    moneda=v.moneda_abono or Moneda.USD,
                    tipo_tasa=v.tipo_tasa_abono or TipoTasa.N_A,
                    es_contado=True,
                )
            abonos.append((v, metodo))
        return abonos

    def build_inputs(
        self,
        so_id: str,
        fecha_calculo: date,
        *,
        lineas_index: dict[str, list[LineaOrden]] | None = None,
    ) -> EngineInputs | None:
        """Arma ``EngineInputs`` para una orden, SIN correr ``calcular_factura``.

        Extraído de ``_calcular`` para que llamadores que solo necesitan los
        inputs (ej. ``/api/ventas/{so_id}/detalle`` -- Fase 5, desglose por
        línea vía ``discounts.lineas_con_precio``) no dupliquen esta lógica
        de cableo repo -> EngineInputs.

        ``lineas_index`` (opcional, ``{so_id: [LineaOrden]}`` ya cargado en
        memoria por el llamador): evita volver a golpear la DB por cada
        orden -- ``run_all()`` lo arma UNA vez (``self._repo.all_lineas()``)
        y lo pasa aquí. Bug real de rendimiento (agosto 2026): sin esto, el
        historial "acumulado" de Volumen (ver más abajo) hacía una query
        ``lineas_de_orden`` POR CADA orden anterior del mismo cliente, POR
        CADA orden que ``run_all()`` procesaba -- para un cliente con N
        órdenes eso es O(N²) queries en vez de O(N), y con cientos de
        órdenes reales en producción el recálculo pasó de minutos a
        20-35+ minutos por ciclo, monopolizando el único worker/pool de
        conexiones y causando 502 "upstream error" en requests normales
        como ``/reporte`` mientras el ciclo corría.
        """
        orden = self._repo.get_orden(so_id)
        if orden is None:
            logger.warning("Orden %s inexistente", so_id)
            return None
        lineas = (
            lineas_index.get(so_id, [])
            if lineas_index is not None
            else self._repo.lineas_de_orden(so_id)
        )
        vincs = self._repo.vinculaciones_de_orden(so_id)
        abonos = self._abonos(vincs)

        from ..config import EngineConfig  # local para evitar ciclo de tipos

        assert isinstance(self._cfg, EngineConfig)

        # Override cash_window_business_days / modo_acumulacion with values from _Meta
        try:
            valor = self._repo.get_config("cash_window_business_days")
            if valor:
                self._cfg = dataclasses.replace(
                    self._cfg, cash_window_business_days=int(valor)
                )
            modo_acum_cfg = (
                self._repo.get_config("modo_acumulacion_descuentos") or ""
            ).strip().lower()
            if modo_acum_cfg in ("cascada", "aditivo"):
                self._cfg = dataclasses.replace(self._cfg, modo_acumulacion=modo_acum_cfg)
        except Exception as e:
            logger.warning("Error al leer cash_window_business_days de _Meta: %s", e)

        # Fallback de marca configurable (no todos los productos traen
        # brand_id de Odoo) -- ver LineaOrden.resolved_marca.
        try:
            marca_fallback = self._repo.get_config("marca_fallback")
            if marca_fallback:
                set_marca_fallback(marca_fallback)
        except Exception as e:
            logger.warning("Error al leer marca_fallback de _Meta: %s", e)

        # Tarea 3 (auditoria reglas por lista): listas de precio configuradas
        # en Configuración -- sin esto, el matching de "LISTAS_VES"/
        # "LISTAS_USD" en listas_aplicables usa el default hardcodeado de
        # effective_dating._match_lista en vez de lo que el usuario tildó.
        valid_ves: list[str] = []
        valid_usd: list[str] = []
        try:
            ves_str = self._repo.get_config("valid_pricelists_ves")
            usd_str = self._repo.get_config("valid_pricelists_usd")
            valid_ves = [x.strip() for x in (ves_str or "").split(",") if x.strip()]
            valid_usd = [x.strip() for x in (usd_str or "").split(",") if x.strip()]
        except Exception as e:
            logger.warning("Error al leer listas de precio validas de _Meta: %s", e)

        # Pareo VES<->USD (septiembre 2026): el teorico se compara contra la
        # lista con la que NACIO la orden y su par de la otra moneda -- ver
        # EngineInputs.pares_listas. Se guarda como {"id ves": "id usd"} y
        # aca se expande a las dos direcciones, porque el pareo es simetrico:
        # una orden nacida en la lista USD toma su teorico VES del par VES.
        pares_listas: dict[str, str] = {}
        try:
            crudo = self._repo.get_config("pricelist_pares")
            if crudo:
                for ves_id, usd_id in json.loads(crudo).items():
                    pares_listas[str(ves_id)] = str(usd_id)
                    pares_listas[str(usd_id)] = str(ves_id)
        except Exception as e:
            logger.warning("Error al leer el pareo de listas de precio: %s", e)

        # Vigencia de cada lista: {"id": {"moneda", "desde", "hasta"}}. Con
        # esto el teórico de una orden se compara contra las listas que
        # regían EL DÍA QUE NACIÓ, no contra las de hoy -- ver
        # ``listas_vigentes_en``.
        vigencias_listas: dict[str, dict[str, str]] = {}
        try:
            crudo_map = self._repo.get_config("pricelist_mapeo_unificado")
            if crudo_map:
                for lista_id, info in json.loads(crudo_map).items():
                    if not isinstance(info, dict):
                        continue
                    vigencias_listas[str(lista_id)] = {
                        "moneda": str(info.get("moneda") or ""),
                        "categoria": str(info.get("categoria") or ""),
                        "desde": str(info.get("desde") or ""),
                        "hasta": str(info.get("hasta") or ""),
                    }
        except Exception as e:
            logger.warning("Error al leer la vigencia de las listas de precio: %s", e)

        # Tarea 2 (Lista Histórica de Auditoría) originalmente leía el selector
        # de Configuración acá -- necesario entonces porque BandejaFacturacion
        # (lo que alimenta /api/ventas, y de ahí ``calcular_factura``, el
        # camino de montos reales) no sabía de la excepción histórica.
        #
        # 12-sep-2026, decisión 5 del quiz: «esa lista es solo para auditoría,
        # no debe modificar los montos reales». `web/app.py` aplicó eso
        # fijando `is_historical_pricelist_enabled` en `False` siempre para
        # todo camino de monto real -- pero ese cableo vive en `build_inputs`,
        # que `app.py` no toca, y seguía leyendo el selector en vivo
        # (default `True` si nadie lo había puesto en "false"). Hallazgo real
        # (17-sep-2026, verificado contra la copia de QA): con el selector en
        # `None`, 94 órdenes de la ventana histórica seguían valorándose --
        # vía ``calcular_factura``, no solo el teórico -- con el precio Euro
        # de la Lista Histórica, exactamente lo que la decisión 5 dijo que no
        # debía pasar. Ahora `orden_es_historica` es `False` siempre acá
        # también, y `historical_price_map` (solo se consulta si
        # `orden_es_historica` es `True`, ver ``discounts._precio_unitario_
        # linea``) no tiene ya nada que poblar.
        orden_es_historica = False
        historical_price_map: dict[str, dict[str, object]] = {}

        # Recompra (ventana = días de crédito reales de la orden anterior +
        # dias_gracia): la orden anterior del cliente es la de fecha más
        # reciente ANTES de esta (mismo cliente_id), con desempate por
        # so_id para fechas iguales (mismo criterio que usaba el gate
        # "primera del mes" que esta ventana reemplaza).
        todas_ordenes = self._repo.all_ordenes()
        orden_anterior_cliente = None
        for o in todas_ordenes:
            if o.cliente_id != orden.cliente_id or o.so_id == orden.so_id:
                continue
            es_anterior = o.fecha < orden.fecha or (
                o.fecha == orden.fecha and o.so_id < orden.so_id
            )
            if es_anterior and (
                orden_anterior_cliente is None
                or o.fecha > orden_anterior_cliente.fecha
                or (
                    o.fecha == orden_anterior_cliente.fecha
                    and o.so_id > orden_anterior_cliente.so_id
                )
            ):
                orden_anterior_cliente = o
        # Fase 0 (mismo criterio que ``_abonos``): "orden anterior pagada
        # completo" -- el gate de Recompra -- tampoco debe contar
        # Vinculaciones sin confirmar por Odoo.
        orden_anterior_cliente_vincs = (
            [
                v
                for v in self._repo.vinculaciones_de_orden(orden_anterior_cliente.so_id)
                if v.estado == EstadoVinculacion.CONCILIADO
            ]
            if orden_anterior_cliente is not None
            else []
        )

        # Volumen "acumulado" / "mes_calendario": líneas de las DEMÁS órdenes
        # del mismo cliente, más estado de cartera/segmento y empaque Paleta.
        historial_cliente_lineas: list[tuple[OrdenVenta, list[LineaOrden]]] = []
        ordenes_pagadas_ids: set[str] = set()
        cliente_tiene_mora = False
        try:
            from datetime import timedelta

            from .equivalents import congelar_en_vinculacion, valor_pagado_usd

            for o in todas_ordenes:
                if o.cliente_id != orden.cliente_id or o.so_id == orden.so_id:
                    continue
                o_lineas = (
                    lineas_index.get(o.so_id, [])
                    if lineas_index is not None
                    else self._repo.lineas_de_orden(o.so_id)
                )
                historial_cliente_lineas.append((o, o_lineas))
                vincs_o = [
                    v
                    for v in self._repo.vinculaciones_de_orden(o.so_id)
                    if v.estado == EstadoVinculacion.CONCILIADO
                ]
                for vo in vincs_o:
                    congelar_en_vinculacion(vo)
                pagado_o = valor_pagado_usd(vincs_o) if vincs_o else Decimal("0")
                obj_t = _objetivo_teorico(self._repo, o, valid_usd)
                obj_o = min(o.monto_total, obj_t) if obj_t is not None else o.monto_total
                esta_pagada = obj_o <= Decimal("0") or pagado_o >= obj_o - Decimal("0.01")
                if esta_pagada:
                    ordenes_pagadas_ids.add(o.so_id)
                else:
                    ancla_v = o.fecha_entrega or o.fecha
                    venc_o = ancla_v + timedelta(days=int(o.dias_credito or 0))
                    if venc_o < fecha_calculo and str(o.estado_orden or "").lower() != "cancel":
                        cliente_tiene_mora = True
        except Exception as e:
            logger.warning("Error al leer historial de volumen del cliente: %s", e)

        cliente_es_industrial = False
        cliente_nombre = ""
        paletas_por_producto: dict[str, Decimal] = {}
        codigos_por_producto: dict[str, str] = {}
        volumen_por_producto_clasif: dict[str, float] = {}
        try:
            cli_obj = self._repo.get_cliente(str(orden.cliente_id))
            if cli_obj is not None and cli_obj.nombre:
                cliente_nombre = str(cli_obj.nombre)
        except Exception:
            pass
        try:
            for p_cat in self._repo.all_catalogo():
                if p_cat.codigo:
                    codigos_por_producto[str(p_cat.producto_id)] = str(p_cat.codigo)
                if p_cat.unidades_por_paleta > Decimal("0"):
                    paletas_por_producto[str(p_cat.producto_id)] = p_cat.unidades_por_paleta
                    if p_cat.codigo:
                        paletas_por_producto[str(p_cat.codigo)] = p_cat.unidades_por_paleta
                if p_cat.volumen and p_cat.volumen > Decimal("0"):
                    volumen_por_producto_clasif[str(p_cat.producto_id)] = float(p_cat.volumen)
                    if p_cat.codigo:
                        volumen_por_producto_clasif[str(p_cat.codigo)] = float(p_cat.volumen)
        except Exception:
            pass

        try:
            from .clasificacion import (
                INDUSTRIAL,
                clasificar_comercial_industrial,
                leer_parametros_clasificacion_industrial,
                litros_de_lineas_industriales,
            )

            params_ind = leer_parametros_clasificacion_industrial(self._repo)
            es_cli_ind = any(
                str(cl_row.get("cliente_id", "")) == str(orden.cliente_id)
                and str(cl_row.get("es_industrial", "false")).strip().lower()
                in ("true", "1", "yes")
                for cl_row in self._repo.all_clasificaciones_clientes()
            )
            es_vend_ind = False
            if orden.vendedor_email:
                vend_lc = orden.vendedor_email.strip().lower()
                es_vend_ind = any(
                    str(v_row.get("vendedor_email", "")).strip().lower() == vend_lc
                    and str(v_row.get("es_industrial", "false")).strip().lower()
                    in ("true", "1", "yes")
                    for v_row in self._repo.all_vendedores()
                )
            info_lista = vigencias_listas.get(str(orden.lista_precios or ""), {})
            es_lista_ind = str(info_lista.get("categoria") or "").strip().lower() == "industrial"
            litros_ind = litros_de_lineas_industriales(lineas, volumen_por_producto_clasif)
            res_clasif = clasificar_comercial_industrial(
                vendedor_industrial=es_vend_ind,
                cliente_industrial=es_cli_ind,
                lista_industrial=es_lista_ind,
                litros_industriales=litros_ind,
                umbral_litros=params_ind["umbral_litros"],
                criterios_minimos=params_ind["criterios_minimos"],
                usar_vendedor=params_ind["usar_vendedor"],
                usar_cliente=params_ind["usar_cliente"],
                usar_lista=params_ind["usar_lista"],
                usar_volumen=params_ind["usar_volumen"],
            )
            cliente_es_industrial = res_clasif.clasificacion == INDUSTRIAL
        except Exception:
            pass

        inputs = EngineInputs(
            orden=orden,
            lineas=lineas,
            abonos=abonos,
            descuentos=self._repo.descuentos_marca_categoria(),
            descuentos_volumen=self._repo.descuentos_volumen(),
            reglas_recurrencia=self._repo.reglas_recurrencia(),
            promociones_primera_compra=self._repo.promociones_primera_compra(),
            feriados_tabla=self._repo.feriados(),
            price_resolver=self._resolver,
            engine_config=self._cfg,
            fecha_calculo=fecha_calculo,
            all_ordenes=todas_ordenes,
            exclusiones=self._repo.exclusiones(),
            descuentos_recompra=self._repo.descuentos_recompra(),
            descuentos_diferencial=self._repo.descuentos_diferencial_cambiario(),
            descuentos_producto=self._repo.descuentos_producto(),
            valid_ves=valid_ves,
            vigencias_listas=vigencias_listas,
            valid_usd=valid_usd,
            pares_listas=pares_listas,
            orden_es_historica=orden_es_historica,
            historical_price_map=historical_price_map,
            orden_anterior_cliente=orden_anterior_cliente,
            orden_anterior_objetivo=_objetivo_teorico(
                self._repo, orden_anterior_cliente, valid_usd
            ),
            orden_anterior_cliente_vincs=orden_anterior_cliente_vincs,
            historial_cliente_lineas=historial_cliente_lineas,
            retencion_iva_fraccion=self._retencion_iva_fraccion(orden.cliente_id),
            cliente_es_industrial=cliente_es_industrial,
            cliente_nombre=cliente_nombre,
            cliente_tiene_mora=cliente_tiene_mora,
            ordenes_pagadas_ids=ordenes_pagadas_ids,
            paletas_por_producto=paletas_por_producto,
            codigos_por_producto=codigos_por_producto,
        )
        return inputs

    def _retencion_iva_fraccion(self, cliente_id: str) -> Decimal:
        """Fraccion del IVA que el cliente retiene (0 si no es agente)."""
        try:
            cliente = self._repo.get_cliente(str(cliente_id))
            if cliente is None or cliente.wh_iva_agent is not True:
                return Decimal("0")
            fraccion = Decimal(str(cliente.wh_iva_rate)) / Decimal("100")
        except Exception as e:
            logger.warning("Cliente %s ilegible para la retencion de IVA: %s", cliente_id, e)
            return Decimal("0")
        return min(Decimal("1"), max(Decimal("0"), fraccion))

    def _calcular(
        self,
        so_id: str,
        fecha_calculo: date,
        *,
        lineas_index: dict[str, list[LineaOrden]] | None = None,
    ) -> tuple[BandejaFacturacion, list[Vinculacion]] | None:
        """Calcula la bandeja de una orden SIN persistir (para batchear en run_all)."""
        inputs = self.build_inputs(so_id, fecha_calculo, lineas_index=lineas_index)
        if inputs is None:
            return None
        bandeja = calcular_factura(inputs)
        # Equivalentes congelados estampados durante el cálculo -- se
        # devuelven junto a la bandeja para que el llamador decida cómo
        # persistirlos (uno por uno o en lote).
        return bandeja, [v for v, _ in inputs.abonos]

    def run_orden(self, so_id: str, fecha_calculo: date) -> BandejaFacturacion | None:
        resultado = self._calcular(so_id, fecha_calculo)
        if resultado is None:
            return None
        bandeja, vincs_actualizadas = resultado
        self._repo.upsert_bandeja(bandeja)
        for v in vincs_actualizadas:
            self._repo.update_vinculacion(v)
        return bandeja

    def run_all(self, fecha_calculo: date) -> list[BandejaFacturacion]:
        """Calcula la bandeja de las órdenes activas.

        Persiste en LOTE (una sola escritura por tabla) en vez de una
        escritura por orden -- con cientos de órdenes, escribir de a una
        agota la cuota de la API de Sheets casi de inmediato.

        Bug real corregido (auditoría de producción, agosto 2026): esta
        función saltaba TODA orden con ``facturada=True``, pero Contado y
        Diferencial Cambiario exigen un abono CONCILIADO, y una
        Vinculación solo llega a CONCILIADO cuando Odoo reconcilia el pago
        contra una FACTURA -- o sea, cuando la orden ya está facturada. El
        descuento se ganaba justo en el instante en que la orden se volvía
        invisible para el motor: la fila de bandeja nunca se creaba, y la
        Bandeja 2 (que lee ``b.ncs_calculadas``/``b.descuentos_detalle``
        para decir cuánto emitir en Nota de Crédito) mostraba 0% en TODAS
        las facturadas. Medido en producción: 48 de 66 órdenes con abono
        CONCILIADO tenían descuento real invisible ($17.181,72 en
        descuentos + $2.042,55 en NCs).

        Ahora una orden facturada SÍ se calcula, pero solo si tiene al
        menos un abono (ver ``_abonos``: cuentan CONCILIADO y PENDIENTE) --
        ese es exactamente el disparador de negocio ("ya pagó, se ganó el
        descuento, hay que emitir la NC") y acota el trabajo extra a las
        órdenes que lo necesitan en vez de recalcular las ~780 activas en
        cada ciclo del daemon (que corre cada 5 min, ver
        ``run_sync_in_background``). Medido en producción: 214 órdenes por
        ciclo en vez de 782. Una facturada sin ningún abono no puede haber
        ganado nada retroactivo, así que se sigue saltando igual que antes.
        """
        resultados: list[BandejaFacturacion] = []
        todas_vincs: list[Vinculacion] = []
        ordenes = self._repo.all_ordenes()
        # Órdenes con algún abono -- única vía por la que una orden ya
        # facturada puede tener descuento pendiente de Nota de Crédito.
        so_con_abono = {v.so_id for v in self._repo.all_vinculaciones()}
        # Órdenes que YA tienen fila de bandeja. Hay que recalcularlas
        # aunque hoy no califiquen, o la fila vieja queda mintiendo.
        #
        # Bug real (auditoría de agosto 2026): si Odoo reconcilia un pago
        # contra una orden DISTINTA a la que el FIFO había asignado,
        # ``_resincronizar_vinculaciones_con_odoo`` re-apunta la
        # Vinculación -- pero la orden que perdió el abono quedaba fuera
        # del filtro de abajo, así que su fila de bandeja sobrevivía con
        # el descuento que ya no le corresponde. El descuento terminaba
        # contado DOS veces: en la orden vieja y en la nueva.
        so_con_bandeja = {b.so_id for b in self._repo.all_bandeja()}
        # Prefetch UNA sola vez -- ver docstring de build_inputs (bug de
        # rendimiento real, agosto 2026): sin esto, el historial "acumulado"
        # de Volumen hace una query lineas_de_orden por cada orden anterior
        # del cliente, POR CADA orden de este loop (O(N²)).
        lineas_index: dict[str, list[LineaOrden]] = {}
        for ln in self._repo.all_lineas():
            if ln.so_id:
                lineas_index.setdefault(ln.so_id, []).append(ln)
        for o in ordenes:
            st = str(getattr(o, "estado_orden", "sale") or "").strip().lower()
            if st in ("cancel", "cancelled", "draft", "sent"):
                continue
            if o.facturada and o.so_id not in so_con_abono and o.so_id not in so_con_bandeja:
                continue
            resultado = self._calcular(o.so_id, fecha_calculo, lineas_index=lineas_index)
            if resultado is None:
                continue
            bandeja, vincs_actualizadas = resultado
            resultados.append(bandeja)
            todas_vincs.extend(vincs_actualizadas)

        self._repo.upsert_bandejas(resultados)
        # Un solo lote con todas las vinculaciones del ciclo. Con la escritura
        # estricta, UNA fila que violara la novena invariante (pago
        # sobreaplicado) dejaba sin escribir las demás -- lo encontró el banco
        # de escenarios el 12-sep-2026 con los diez pagos ya sobreaplicados en
        # Odoo. Se omiten esas y se escriben las otras.
        self.vinculaciones_rechazadas = self._repo.update_vinculaciones_omitiendo_invalidas(
            todas_vincs
        )
        for v, f in self.vinculaciones_rechazadas:
            logger.warning("Vinculación %s NO escrita: %s", v.vinc_id, f)
        return resultados

    def run_teoricos_pendientes(self, fecha_calculo: date, limite: int | None = None) -> int:
        """Calcula ``ventas_teoricos`` (Fase 10) para órdenes que AÚN no lo

        tienen, que sí lo tienen pero quedaron marcadas
        ``usa_fallback_ves``/``_usd`` (su precio no estaba en la lista
        específica -- se re-verifica por si esa lista ya se completó), o
        cuyas líneas cambiaron desde el último cálculo (``lineas_
        fingerprint`` ya no coincide -- alguien editó cantidades/productos
        de la orden en Odoo DESPUÉS de calcular su teórico; ver hallazgo
        real orden S00792 y docstring de ``VentasTeorico``).

        A diferencia de ``run_all``, procesa órdenes SIN importar si ya
        están facturadas -- el teórico es precisamente el punto de
        comparación que más se necesita para órdenes ya facturadas (ver
        docstring de la tabla en ``db/schema.py``). Órdenes canceladas/
        borrador se saltan igual que ``run_all`` (no tiene sentido un
        teórico para una orden que nunca se concretó) -- EXCEPTO
        (corrección del usuario, artefacto de verificación, agosto 2026)
        si la mercancía YA fue entregada (``Entrega`` outgoing "done") y
        NO hay ninguna devolución registrada: cancelar la orden en Odoo
        después de despachada no revierte la venta real, así que se sigue
        tratando como una venta real y se recalcula igual que cualquier
        otra orden.

        ``limite``: tope de órdenes a procesar en esta corrida (cada una
        implica varias llamadas a Odoo vía el price resolver) -- None
        procesa todas las pendientes.
        """
        existentes = {v.so_id: v for v in self._repo.all_ventas_teoricos()}
        # Prefetch UNA sola vez (mismo patrón que run_all, ver su
        # docstring) -- necesitamos las líneas de CADA orden para calcular
        # su huella, incluso las que terminan sin recalcularse.
        lineas_index: dict[str, list[LineaOrden]] = {}
        for ln in self._repo.all_lineas():
            if ln.so_id:
                lineas_index.setdefault(ln.so_id, []).append(ln)
        entregas_index: dict[str, list[Entrega]] = {}
        for e in self._repo.all_entregas():
            if e.so_id:
                entregas_index.setdefault(e.so_id, []).append(e)
        vincs_index: dict[str, list[Vinculacion]] = {}
        for v in self._repo.all_vinculaciones():
            vincs_index.setdefault(v.so_id, []).append(v)
        procesadas = 0
        for o in self._repo.all_ordenes():
            if limite is not None and procesadas >= limite:
                break
            st = str(getattr(o, "estado_orden", "sale") or "").strip().lower()
            if st in ("cancel", "cancelled", "draft"):
                entregada_sin_devolver = (
                    not o.tiene_devolucion
                    and any(
                        e.tipo == "outgoing" and e.estado == "done"
                        for e in entregas_index.get(o.so_id, [])
                    )
                )
                if not entregada_sin_devolver:
                    continue
            existente = existentes.get(o.so_id)
            fingerprint_actual = fingerprint_lineas(
                lineas_index.get(o.so_id, []),
                str(o.lista_precios or ""),
                _huella_de_abonos(vincs_index.get(o.so_id, []), o),
            )
            if (
                existente is not None
                and not (existente.usa_fallback_ves or existente.usa_fallback_usd)
                and existente.lineas_fingerprint == fingerprint_actual
                and existente.lineas_fingerprint != ""
            ):
                continue  # ya calculado, sin fallback, y las líneas no cambiaron

            inputs = self.build_inputs(o.so_id, fecha_calculo, lineas_index=lineas_index)
            if inputs is None:
                continue
            resultado = calcular_teorico_orden_con_fallback(inputs)
            self._repo.upsert_ventas_teorico(
                VentasTeorico(
                    so_id=o.so_id,
                    teorico_ves=resultado["teorico_ves"],
                    teorico_usd=resultado["teorico_usd"],
                    descuentos_teorico_ves=resultado["descuentos_teorico_ves"],
                    descuentos_teorico_usd=resultado["descuentos_teorico_usd"],
                    lista_ves_id=resultado["lista_ves_id"],
                    lista_usd_id=resultado["lista_usd_id"],
                    usa_fallback_ves=resultado["usa_fallback_ves"],
                    usa_fallback_usd=resultado["usa_fallback_usd"],
                    lineas_fingerprint=fingerprint_actual,
                )
            )
            procesadas += 1
        return procesadas
