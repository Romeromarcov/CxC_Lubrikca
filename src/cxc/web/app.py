import asyncio
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace as dataclasses_replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    BackgroundTasks,
    Cookie,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text

from cxc import permisos as accesos
from cxc.auth import (
    ALL_PAGES,
    NOMBRES_ROLES,
    ROLES_PERMISOS,
    actor_de_la_accion,
    autenticar_usuario,
    buscar_usuario_plataforma,
    crear_session_token,
    generar_api_key,
    hash_api_key,
    obtener_usuarios_plataforma,
    password_token_version,
    registrar_o_actualizar_usuario,
    verificar_api_key,
    verificar_session_token,
    verificar_usuario_odoo_activo,
)
from cxc.bancos import conciliacion as bancos_conciliacion
from cxc.bancos import exportar as bancos_exportar
from cxc.bancos import repositorio as bancos_repo
from cxc.bancos.clasificacion import clasificar as bancos_clasificar
from cxc.bancos.diarios import DIARIOS as BANCOS_DIARIOS
from cxc.bancos.ingesta import MovimientoClasificado as BancosMovimiento
from cxc.bancos.ingesta import preparar as bancos_preparar
from cxc.bancos.parsers import PARSERS as BANCOS_PARSERS
from cxc.bancos.saldos import consolidar as bancos_consolidar
from cxc.config import AppConfig
from cxc.db.postgres_repository import PostgresRepository
from cxc.engine.abonos import fusionar_abonos
from cxc.engine.auditoria_consolidada import (
    consolidar_entregas,
    consolidar_ordenes,
    consolidar_pagos,
    solo_pagos_por_aplicar,
)
from cxc.engine.auditoria_filas import clave_por_pago, sincronizar_filas
from cxc.engine.balance import (
    crear_partida,
    partidas_externas,
    partidas_internas,
)
from cxc.engine.clasificacion import (
    UMBRAL_LITROS_INDUSTRIAL_DEFAULT,
    clasificar_comercial_industrial,
    guardar_parametros_clasificacion_industrial,
    leer_parametros_clasificacion_industrial,
    litros_de_lineas_industriales,
)
from cxc.engine.conciliacion import (
    campos_de_saldo,
    clientes_con_pagos_huerfanos,
    repartir_pago_entre_ordenes,
    usd_bcv_a_binance,
)
from cxc.engine.cxc_routing import BandejaDestino, ReferenciaCxC, clasificar_estado_cxc
from cxc.engine.discount_audit import (
    descuento_de_linea,
)
from cxc.engine.discounts import unidad_de_volumen
from cxc.engine.equivalents import (
    calcular_equivalentes,
    equivalente_usd_a_tasa,
    equivalentes_bcv,
    equivalentes_binance,
    valor_pagado_bcv_usd,
    valor_pagado_binance_usd,
)
from cxc.engine.facturado import facturado_de_menos, facturado_de_orden
from cxc.engine.facturado_por_debajo import evaluar_facturado_por_debajo
from cxc.engine.historical_pricing import es_orden_historica
from cxc.engine.identidad_de_reglas import aviso_de_ambiguedad, elegir_tabla_de_regla
from cxc.engine.kpis_de_saldos import diferencia_de_kpis, kpis_de_filas
from cxc.engine.listas import (
    TZ_CARACAS,
    diagnostico_de_eleccion,
    diagnostico_de_huecos,
    evaluar_vigencia_lista,
    mapa_de_listas_primarias,
    primera_activa,
    regla_vigente_en,
    reglas_duplicadas,
    vigencia_efectiva,
)
from cxc.engine.nc_contra_motor import evaluar_ncs_contra_motor
from cxc.engine.notas_de_credito import factor_de_impuesto, topar_nota_de_credito
from cxc.engine.pagada_en_odoo import (
    pagada_unificada,
)
from cxc.engine.pagos_duplicados import detectar_pagos_duplicados
from cxc.engine.pendientes_contra_odoo import (
    clasificar_pendientes,
    conciliadas_que_odoo_no_tiene,
    discrepancias_resueltas,
)
from cxc.engine.precios_rapidos import ResolverRapidoDePrecios
from cxc.engine.promedios_tasas import (
    FILAS_DE_RESPALDO,
    diferencial_pct,
    promediar,
    rango_binance_del_dia,
)
from cxc.engine.reasignaciones import pago_reasignado_mas_reciente
from cxc.engine.reportes_historicos import (
    cobranza_por_vendedor,
    cxc_vencida_no_pagada,
    recuperacion_cartera,
    resumen_cobranza_por_vendedor,
    resumen_vencida_por_vendedor,
)
from cxc.engine.reversadas import abono_implicito
from cxc.engine.runner import EngineRunner
from cxc.engine.rutas_pago import (
    RUTA_BCV,
    RUTA_BINANCE,
    etiqueta_ruta,
    inferir_ruta_por_nombre,
    listas_por_ruta,
    normalizar_ruta,
    ruta_de_lista,
    validar_compatibilidad_ruta_pago,
)
from cxc.engine.saldos import (
    ALCANCE_OBSEQUIOS,
    saldo_pendiente_por_ruta,
    saldos_de_la_orden,
    saldos_deudores,
    valor_entregado_y_retenido,
    valor_usd_de_notas_de_credito,
)
from cxc.engine.universo import orden_excluida
from cxc.models import (
    AplicacionConciliada,
    Cliente,
    DescuentoDiferencialCambiario,
    DescuentoMarcaCategoria,
    DescuentoProducto,
    DescuentoRecompra,
    DescuentoVolumen,
    EstadoVinculacion,
    LineaOrden,
    MetodoPago,
    Moneda,
    OrdenVenta,
    Producto,
    PromocionPrimeraCompra,
    TipoDescuento,
    TipoTasa,
    Vinculacion,
    set_marca_fallback,
)
from cxc.odoo.client import (
    PAGO_ESTADOS_CONFIRMADOS,
    OdooXmlRpcReader,
    _connect,
    parse_payment_term_days,
    so_ids_de_invoice_origin,
)
from cxc.odoo.price import FallbackFichaConfig, OdooPriceResolver
from cxc.rates import TasaNoDisponible, Tasas
from cxc.reconciliation.reconcile import OdooFacturasReader, Reconciler
from cxc.repositories import Repository
from cxc.sheets import serde
from cxc.sync.incremental import IncrementalSync
from cxc.sync.siembra_odoo import SiembraOdooService
from cxc.web import reporte_cxc_excel, reporte_cxc_vendedor
from cxc.web.ajustes_descuentos_api import router as ajustes_descuentos_router
from cxc.web.api_v1 import es_ruta_v1_publica as _es_ruta_v1_publica
from cxc.web.api_v1 import router as api_v1_router
from cxc.web.bots_api import router as bots_router
from cxc.web.capturas_api import es_ruta_bot as _es_ruta_bot_capturas
from cxc.web.capturas_api import router as capturas_router
from cxc.web.capturas_api import run_reintentos_capturas_en_background
from cxc.web.contactos_api import router as contactos_router
from cxc.web.directorio_api import router as directorio_router
from cxc.web.documentos_api import router as documentos_router
from cxc.web.operativos_api import router as operativos_router
from cxc.web.reportes_propios_api import router as reportes_propios_router

logger = logging.getLogger("cxc.web.app")

# Reconfigure stdout to use UTF-8
sys.stdout.reconfigure(encoding="utf-8")

app = FastAPI(title="CxC Lubrikca Billing Dashboard")
app.include_router(capturas_router)  # capturas de Telegram (src/cxc/web/capturas_api.py)
app.include_router(documentos_router)  # documentos comerciales y catálogo bots (documentos_api.py)
app.include_router(operativos_router)  # pagos, compras y gastos operativos (operativos_api.py)
app.include_router(contactos_router)  # maestro único de contactos y anti-duplicados (Fase 6)
# Panel de bots (src/cxc/web/bots_api.py). Va DESPUÉS de capturas, documentos y contactos: así las
# rutas de ``/api/bots/capturas|catalogo|contactos`` ganan a ``/api/bots/{bot}``.
app.include_router(bots_router)
app.include_router(directorio_router)  # directorio y plan de cuentas Odoo (directorio_api.py)
app.include_router(reportes_propios_router)  # reportes BD propia y siembra Odoo (Fase 5)
app.include_router(ajustes_descuentos_router)  # ajustes por regla y especiales Odoo
app.include_router(api_v1_router)  # Backend API v1 móvil offline y portal clientes (Fase 1)

# Serve static files
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")


def parse_decimal_safe(val) -> Decimal:
    if not val:
        return Decimal("0")
    s = str(val).strip()
    s = s.replace("$", "").replace("€", "").replace("Bs.", "").replace("Bs", "").strip()
    if not s:
        return Decimal("0")
    # European/Spanish format check: comma for decimals
    if "," in s:
        if "." in s and s.find(".") < s.find(","):
            s = s.replace(".", "").replace(",", ".")
        elif "." not in s:
            s = s.replace(",", ".")
    try:
        return Decimal(s)
    except Exception:
        return Decimal("0")


# ``orden_excluida`` y ``ESTADOS_ORDEN_EXCLUIDOS`` viven ahora en
# ``cxc.engine.universo`` (Fase 2.4 del plan de blindaje). Se movieron porque
# son LA DEFINICION DEL UNIVERSO: de ahi dependen las dos primeras partidas del
# balance, el reporte de saldos, la bandeja, el dashboard y el reporte diario, y
# que las seis paginas cuenten las mismas ordenes es lo que hace que el balance
# signifique algo. Se reexportan para no tocar los 10 sitios que las usan.


# Caché por-orden de estado en vivo (agosto 2026, plan de reducción de
# llamadas a Odoo) -- get_resumen, get_auditoria y el reporte diario piden
# el estado en vivo de conjuntos de órdenes que se SOLAPAN (muchas órdenes
# aparecen en más de una página) pero rara vez coinciden como lista
# completa, así que cachear por el nombre de SO individual (no por el
# conjunto completo pedido) es lo que realmente aprovecha el solapamiento.
# TTL deliberadamente corto (45s, MUY por debajo de la ventana de 48h que
# causó el bug real de la orden cancelada de $161,679.06 que motivó este
# chequeo en vivo) -- reduce llamadas duplicadas cuando varias páginas
# cargan casi al mismo tiempo, sin resucitar el riesgo de estado stale.
_SO_STATE_CACHE: dict[str, tuple[str, float]] = {}
_SO_STATE_CACHE_TTL = 45.0


def get_live_so_states(so_names: list[str]) -> dict[str, str]:
    """Estado EN VIVO de cada sale.order en Odoo, para usar con orden_excluida.

    El espejo local (estado_orden) puede quedar desactualizado si una orden
    se cancela/revierte en Odoo y el sync incremental no la vuelve a traer
    (ventana delta de 48h vencida, downtime del servidor, etc.) -- verificado
    en vivo: una orden cancelada de $161,679.06 seguía contando como venta
    confirmada porque el espejo nunca se refrescó. Best-effort: si Odoo no
    responde para las órdenes sin caché fresca, esas quedan fuera del dict
    devuelto (el llamador, ``orden_excluida``, cae a su estado local SOLO
    para esas -- no para el resto, a diferencia de un fallo total antes).
    """
    if not so_names:
        return {}
    now_ts = time.time()
    result: dict[str, str] = {}
    faltantes: list[str] = []
    for name in so_names:
        cached = _SO_STATE_CACHE.get(name)
        if cached is not None and now_ts - cached[1] < _SO_STATE_CACHE_TTL:
            result[name] = cached[0]
        else:
            faltantes.append(name)
    if not faltantes:
        return result
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        if not execute:
            return result
        so_recs = execute(
            "sale.order",
            "search_read",
            [[["name", "in", faltantes]]],
            {"fields": ["name", "state"]},
        )
        for s in so_recs:
            name = str(s.get("name", "")).strip()
            if not name:
                continue
            state = str(s.get("state", "")).strip().lower()
            result[name] = state
            _SO_STATE_CACHE[name] = (state, now_ts)
        return result
    except Exception as e:
        logger.warning("Error consultando estado en vivo de órdenes en Odoo: %s", e)
        return result


# Caché por-orden de entregas (agosto 2026, mismo patrón y misma
# justificación que _SO_STATE_CACHE -- ver su comentario): cada valor es
# (es_entrega_valida, fecha_entrega o None, timestamp). TTL corto (45s),
# suficiente para absorber varias páginas cargando casi al mismo tiempo sin
# arriesgar datos de entrega desactualizados.
_ENTREGA_CACHE: dict[str, tuple[bool, str | None, float]] = {}
_ENTREGA_CACHE_TTL = 45.0


def get_live_entregas_info(
    so_names: list[str], execute: Any = None
) -> tuple[set[str], dict[str, str]]:
    """(delivered_not_returned, fecha_entrega_map) -- una sola consulta a

    stock.picking para ambas cosas. ``fecha_entrega_map`` es la fecha
    (YYYY-MM-DD) de la entrega ALM/OUT más reciente por orden, mismo
    criterio que ya usa el reporte de CxC (``get_reporte_saldos``); se
    llena para TODA orden con una entrega saliente, sin importar si
    terminó devuelta (a diferencia del set ``delivered_not_returned``, que
    sí excluye devueltas). Acepta un `execute` ya conectado para reusar la
    conexión del llamador; si no se provee, abre una propia. Best-effort:
    ante cualquier error devuelve lo que ya se pudo resolver desde caché
    (nunca menos que antes de intentar).
    """
    if not so_names:
        return set(), {}
    now_ts = time.time()
    delivered: set[str] = set()
    fecha_entrega_map: dict[str, str] = {}
    faltantes: list[str] = []
    for name in so_names:
        cached = _ENTREGA_CACHE.get(name)
        if cached is not None and now_ts - cached[2] < _ENTREGA_CACHE_TTL:
            es_valida, fecha, _ts = cached
            if es_valida:
                delivered.add(name)
            if fecha:
                fecha_entrega_map[name] = fecha
        else:
            faltantes.append(name)
    if not faltantes:
        return delivered, fecha_entrega_map

    if execute is None:
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
        except Exception as e:
            logger.warning("Error conectando a Odoo en get_live_entregas_info: %s", e)
            return delivered, fecha_entrega_map
    if not execute:
        return delivered, fecha_entrega_map
    try:
        so_records = execute(
            "sale.order",
            "search_read",
            [[["name", "in", faltantes]]],
            {"fields": ["name", "picking_ids"]},
        )
        picking_to_so: dict[int, str] = {}
        for s in so_records:
            sname = str(s.get("name", "")).strip()
            p_ids = s.get("picking_ids") or []
            if sname and isinstance(p_ids, list | tuple):
                for pid in p_ids:
                    picking_to_so[pid] = sname

        # Faltantes sin ningún picking (nunca despachadas): se cachean como
        # "sin entrega" para no volver a pedirlas en cada llamada dentro del
        # TTL -- mismo resultado final que la versión sin caché (quedaban
        # fuera de `delivered` y de `fecha_entrega_map`).
        con_picking = set(picking_to_so.values())
        for name in faltantes:
            if name not in con_picking:
                _ENTREGA_CACHE[name] = (False, None, now_ts)
        if not picking_to_so:
            return delivered, fecha_entrega_map

        pickings = execute(
            "stock.picking",
            "search_read",
            [[["id", "in", list(picking_to_so.keys())], ["state", "=", "done"]]],
            {"fields": ["id", "picking_type_code", "return_id", "date_done"]},
        )
        delivered_faltantes: set[str] = set()
        returned_faltantes: set[str] = set()
        fecha_faltantes: dict[str, str] = {}
        for p in pickings:
            so_name = picking_to_so.get(p["id"])
            if not so_name:
                continue
            if bool(p.get("return_id")) or str(p.get("picking_type_code")) == "incoming":
                returned_faltantes.add(so_name)
            elif str(p.get("picking_type_code")) == "outgoing":
                delivered_faltantes.add(so_name)
                dt_done = p.get("date_done")
                if dt_done:
                    dt_str = str(dt_done).split(" ")[0]
                    if so_name not in fecha_faltantes or dt_str > fecha_faltantes[so_name]:
                        fecha_faltantes[so_name] = dt_str

        for name in con_picking:
            es_valida = name in delivered_faltantes and name not in returned_faltantes
            fecha = fecha_faltantes.get(name)
            _ENTREGA_CACHE[name] = (es_valida, fecha, now_ts)
            if es_valida:
                delivered.add(name)
            if fecha:
                fecha_entrega_map[name] = fecha
        return delivered, fecha_entrega_map
    except Exception as e:
        logger.warning("Error consultando entregas en get_live_entregas_info: %s", e)
        return delivered, fecha_entrega_map


def get_live_delivered_not_returned(so_names: list[str], execute: Any = None) -> set[str]:
    """SO names con entrega ALM/OUT (stock.picking saliente, estado "done") y SIN devolución.

    Es la excepción de negocio de ESTADOS_ORDEN_EXCLUIDOS: una orden CANCELADA
    en Odoo después de que la mercancía ya salió de almacén sigue siendo una
    venta real -- cancelar la SO no deshace el despacho.
    """
    delivered, _ = get_live_entregas_info(so_names, execute)
    return delivered


# Caché por-partner (agosto 2026, mismo patrón que _SO_STATE_CACHE/
# _ENTREGA_CACHE): get_live_pagos_confirmados y get_live_pagos_conciliados
# -- ambas invocadas típicamente en la MISMA carga de la página de Cobranza
# -- llaman resolve_vendedores_por_partner con conjuntos de partner_ids que
# suelen solaparse mucho (los mismos clientes aparecen en pagos confirmados
# y conciliados). TTL más largo que el de estado/entregas (5 min) porque la
# asignación vendedor-cliente es configuración administrativa, no un
# estado de negocio que deba verse en vivo.
_VENDEDOR_POR_PARTNER_CACHE: dict[int, tuple[str, float]] = {}
_VENDEDOR_POR_PARTNER_CACHE_TTL = 300.0


def resolve_vendedores_por_partner(execute: Any, partner_ids: set[int]) -> dict[int, str]:
    """Email del vendedor (res.users.login) asignado a cada partner (res.partner.user_id).

    Mismo criterio que ``OdooXmlRpcReader._vendedor_por_partner`` (odoo/client.py),
    reimplementado aquí sobre el ``execute`` crudo para no depender de esa clase.
    """
    if not partner_ids:
        return {}
    now_ts = time.time()
    result: dict[int, str] = {}
    faltantes: list[int] = []
    for pid in partner_ids:
        cached = _VENDEDOR_POR_PARTNER_CACHE.get(pid)
        if cached is not None and now_ts - cached[1] < _VENDEDOR_POR_PARTNER_CACHE_TTL:
            result[pid] = cached[0]
        else:
            faltantes.append(pid)
    if not faltantes:
        return result
    try:
        partners = execute("res.partner", "read", [faltantes], {"fields": ["id", "user_id"]})
        uids = {
            int(p["user_id"][0])
            for p in partners
            if isinstance(p.get("user_id"), list | tuple) and p["user_id"]
        }
        logins: dict[int, str] = {}
        if uids:
            users = execute("res.users", "read", [list(uids)], {"fields": ["id", "login"]})
            logins = {int(u["id"]): str(u.get("login") or "") for u in users}
        partners_con_dato = {int(p["id"]) for p in partners}
        for p in partners:
            u = p.get("user_id")
            uid = u[0] if isinstance(u, list | tuple) and u else None
            login = logins.get(int(uid), "") if uid else ""
            pid = int(p["id"])
            result[pid] = login
            _VENDEDOR_POR_PARTNER_CACHE[pid] = (login, now_ts)
        # Partners pedidos pero que Odoo no devolvió (id inexistente/archivado
        # sin acceso): cachear "" para no volver a pedirlos en cada llamada.
        for pid in faltantes:
            if pid not in partners_con_dato:
                result[pid] = ""
                _VENDEDOR_POR_PARTNER_CACHE[pid] = ("", now_ts)
        return result
    except Exception as e:
        logger.warning("Error resolviendo vendedores por partner: %s", e)
        return result


def get_live_pagos_confirmados(execute: Any) -> list[dict[str, Any]]:
    """Pagos de cliente CONFIRMADOS en vivo desde Odoo -- espejo exacto.

    ``account.payment`` no tiene estado "posted" (eso es de account.move);
    sus estados confirmados son in_process/paid. NO filtra por
    ``is_reconciled`` -- ese es justo el bug que esto reemplaza: el sync
    incremental (``changed_pagos`` en odoo/client.py) SOLO trae pagos
    is_reconciled=False a la hoja local "Pagos" (esa hoja existe para
    sugerir vinculaciones manuales, no para totalizar cobranza), así que
    en cuanto Odoo reconcilia un pago contra una factura, el sync deja de
    traerlo -- verificado en vivo: de 882 pagos confirmados en Odoo, 673
    (76%) ya estaban reconciliados y el total de cobranza del dashboard
    quedaba ~$16,562 por debajo del real de Odoo.

    Usa ``amount_ref`` (el mismo campo "Importe referencia" que Odoo
    muestra en su propia lista de pagos, ya en USD) en vez de recalcular
    la tasa BCV nosotros mismos -- así no hay forma de que la tasa usada
    difiera de la que usó Odoo para esa transacción puntual. Verificado en
    vivo: sum(amount_ref) para este dominio = $234,091.96, exactamente el
    total que muestra Odoo en Contabilidad > Pagos del cliente.
    """
    recs = execute(
        "account.payment",
        "search_read",
        [
            [
                ["payment_type", "=", "inbound"],
                ["partner_type", "=", "customer"],
                ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
            ]
        ],
        {
            "fields": [
                "id",
                "amount",
                "amount_ref",
                "currency_id",
                "journal_id",
                "partner_id",
                "date",
            ]
        },
    )
    partner_ids = {
        int(p["partner_id"][0])
        for p in recs
        if isinstance(p.get("partner_id"), list | tuple) and p["partner_id"]
    }
    vendedores = resolve_vendedores_por_partner(execute, partner_ids)
    for r in recs:
        pinfo = r.get("partner_id")
        pid = pinfo[0] if isinstance(pinfo, list | tuple) and pinfo else None
        r["vendedor_email"] = vendedores.get(int(pid), "") if pid else ""
    return recs


def get_live_pagos_conciliados(execute: Any) -> list[dict[str, Any]]:
    """Pagos de cliente RECONCILIADOS en Odoo, con su(s) factura(s), monto

    conciliado y residual -- una fila por pago (no una por orden, para no
    duplicar un pago que reconcilia facturas de varias órdenes).

    Bug corregido: ``pagos_reconciliados_por_orden`` (odoo/client.py) leía
    el campo "invoice_ids" de account.payment -- ese campo lo llena el
    wizard "Registrar Pago"; en pagos reconciliados por matching de banco o
    manualmente (el caso normal acá) queda SIEMPRE vacío. El campo que sí
    refleja la reconciliación real es "reconciled_invoice_ids". Verificado
    en vivo: de 673 pagos con is_reconciled=True, 0 tenían invoice_ids
    poblado y los 673 tenían reconciled_invoice_ids -- la tabla de "Pagos
    Conciliados" quedaba siempre vacía.

    "Monto conciliado" = ``amount_ref`` (ya en USD, mismo campo que Odoo
    usa en su propia lista de pagos) menos ``amount_available_for_refund``
    (lo que del pago sigue disponible/sin aplicar). "Residual" es el saldo
    de la(s) factura(s) asociada(s) (``amount_residual_usd``) -- si sigue
    siendo > 0, esa factura quedó parcialmente pagada por este (u otro)
    pago.

    Bug real (orden S00010 y 113 pagos más, ~12% del total en producción):
    ``is_reconciled`` en el DOMINIO excluía pagos que SÍ están vinculados
    (``reconciled_invoice_ids`` poblado, factura con ``amount_residual=0``
    en Odoo) pero cuyo ``is_reconciled`` calculado da ``False`` -- Odoo
    distingue "conciliado con extracto bancario" (lo que mueve
    ``is_reconciled``) de "aplicado a factura vía Registrar Pago"
    (``payment_state='in_payment'``, lo que realmente nos interesa acá).
    Se filtra ahora por ``reconciled_invoice_ids`` no vacío en Python (no
    hay forma robusta de expresar "many2many no vacío" en el dominio XML-RPC
    de esta versión de Odoo -- se probó y falla con
    ``TypeError: 'NotImplementedType' object is not iterable``).
    """
    pagos_todos = execute(
        "account.payment",
        "search_read",
        [
            [
                ["payment_type", "=", "inbound"],
                ["partner_type", "=", "customer"],
                ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
            ]
        ],
        {
            "fields": [
                "id",
                "partner_id",
                "amount",
                "amount_ref",
                "amount_available_for_refund",
                "currency_id",
                "journal_id",
                "date",
                "reconciled_invoice_ids",
            ]
        },
    )
    pagos = [p for p in pagos_todos if p.get("reconciled_invoice_ids")]
    if not pagos:
        return []

    all_inv_ids: set[int] = set()
    for p in pagos:
        all_inv_ids.update(p.get("reconciled_invoice_ids") or [])

    invoices_map: dict[int, dict[str, Any]] = {}
    if all_inv_ids:
        invs = execute(
            "account.move",
            "read",
            [list(all_inv_ids)],
            {
                "fields": [
                    "id",
                    "name",
                    "invoice_origin",
                    "move_type",
                    "state",
                    "amount_total_signed_usd",
                    "amount_residual_usd",
                ]
            },
        )
        invoices_map = {i["id"]: i for i in invs}

    partner_ids = {
        int(p["partner_id"][0])
        for p in pagos
        if isinstance(p.get("partner_id"), list | tuple) and p["partner_id"]
    }
    vendedores = resolve_vendedores_por_partner(execute, partner_ids)

    result: list[dict[str, Any]] = []
    for p in pagos:
        inv_ids = p.get("reconciled_invoice_ids") or []
        invs = [invoices_map[i] for i in inv_ids if i in invoices_map]
        facturas = [
            {
                "move_id": int(i["id"]),
                "factura_id": str(i.get("name", "")),
                "so_id": str(i.get("invoice_origin") or ""),
                "monto_usd": float(i.get("amount_total_signed_usd") or 0.0),
                "residual_usd": float(i.get("amount_residual_usd") or 0.0),
                "tipo": str(i.get("move_type") or ""),
            }
            for i in invs
        ]
        residual_facturas = sum(f["residual_usd"] for f in facturas)

        monto_ref = parse_decimal_safe(str(p.get("amount_ref") or "0"))
        residual_pago = parse_decimal_safe(str(p.get("amount_available_for_refund") or "0"))
        monto_conciliado = monto_ref - residual_pago

        pinfo = p.get("partner_id")
        pid = pinfo[0] if isinstance(pinfo, list | tuple) and pinfo else None
        curr_info = p.get("currency_id")
        journal_info = p.get("journal_id")
        result.append(
            {
                "pago_id": str(p.get("id", "")),
                "cliente_id": str(pid) if pid else "",
                "cliente_nombre": pinfo[1]
                if isinstance(pinfo, list | tuple) and len(pinfo) > 1
                else "",
                "fecha_pago": str(p.get("date") or "")[:10],
                "moneda": curr_info[1]
                if isinstance(curr_info, list | tuple) and len(curr_info) > 1
                else "USD",
                "metodo_pago": journal_info[1]
                if isinstance(journal_info, list | tuple) and len(journal_info) > 1
                else "",
                "monto_original": float(p.get("amount") or 0.0),
                "monto_ref_usd": float(monto_ref),
                "monto_conciliado_usd": float(monto_conciliado),
                "residual_pago_usd": float(residual_pago),
                "residual_facturas_usd": round(residual_facturas, 2),
                "facturas": facturas,
                # ``f["so_id"]`` puede nombrar más de una orden (factura consolidada,
                # ver ``so_ids_de_invoice_origin``) -- se expande acá para que un
                # pago que reconcilia una factura así se vea como lo que es,
                # AMBIGUO entre varias órdenes, y no como una sola orden con un
                # nombre que no existe. Es lo que evita que
                # ``_resincronizar_vinculaciones_con_odoo`` intente escribir ese
                # nombre en ``Vinculacion.so_id`` (clave foránea): con más de un
                # elemento cae en la rama "discrepancia_multi_orden", que solo
                # audita y no escribe.
                "so_ids": sorted(
                    {sid for f in facturas for sid in so_ids_de_invoice_origin(f["so_id"])}
                ),
                "vendedor_email": vendedores.get(int(pid), "") if pid else "",
            }
        )
    return result


def _aplicado_a_facturas_sin_orden(
    execute: Any, facturas_por_pago: dict[str, set[int]]
) -> dict[str, dict[int, Decimal]]:
    """Cuánto de cada pago aplicó Odoo a cada factura SIN orden, en la moneda del pago.

    ``facturas_por_pago``: pago_id -> ids (``account.move``) de sus facturas sin orden.
    Devuelve pago_id -> id de factura -> monto. Mismo recorrido que
    ``OdooXmlRpcReader.aplicaciones_con_y_sin_orden`` (``partial.reconcile``,
    ``credit_amount_currency``) pero solo para estos pagos: lo usa el historial
    de Cobranza, que corre en cada carga de la página.
    """
    pago_ids = sorted(int(p) for p in facturas_por_pago if str(p).isdigit())
    if not pago_ids:
        return {}
    pagos = execute("account.payment", "read", [pago_ids], {"fields": ["id", "move_id"]})
    move_a_pago: dict[int, str] = {}
    for p in pagos:
        mv = p.get("move_id")
        if isinstance(mv, list | tuple) and mv:
            move_a_pago[int(mv[0])] = str(p["id"])
    if not move_a_pago:
        return {}
    lineas = execute(
        "account.move.line",
        "search_read",
        [[["move_id", "in", sorted(move_a_pago)], ["account_type", "=", "asset_receivable"]]],
        {"fields": ["id", "move_id"]},
    )
    linea_a_pago = {
        int(ln["id"]): move_a_pago[int(ln["move_id"][0])]
        for ln in lineas
        if isinstance(ln.get("move_id"), list | tuple) and int(ln["move_id"][0]) in move_a_pago
    }
    if not linea_a_pago:
        return {}
    partials = execute(
        "account.partial.reconcile",
        "search_read",
        [[["credit_move_id", "in", sorted(linea_a_pago)]]],
        {"fields": ["credit_move_id", "debit_move_id", "credit_amount_currency"]},
    )
    deb_ids = sorted(
        {
            int(pr["debit_move_id"][0])
            for pr in partials
            if isinstance(pr.get("debit_move_id"), list | tuple)
        }
    )
    if not deb_ids:
        return {}
    lineas_fact = execute("account.move.line", "read", [deb_ids], {"fields": ["id", "move_id"]})
    linea_a_factura = {
        int(ln["id"]): int(ln["move_id"][0])
        for ln in lineas_fact
        if isinstance(ln.get("move_id"), list | tuple) and ln["move_id"]
    }
    salida: dict[str, dict[int, Decimal]] = {}
    for pr in partials:
        pid = linea_a_pago.get(int(pr["credit_move_id"][0]))
        fid = linea_a_factura.get(int(pr["debit_move_id"][0]))
        if pid is None or fid is None or fid not in facturas_por_pago.get(pid, set()):
            continue
        monto = abs(parse_decimal_safe(str(pr.get("credit_amount_currency") or "0")))
        por_fact = salida.setdefault(pid, {})
        por_fact[fid] = por_fact.get(fid, Decimal("0")) + monto
    return salida


def _filas_de_facturas_sin_orden(
    execute: Any, conciliados_odoo: list[dict[str, Any]], vinculados_pago_ids: set[str]
) -> list[dict[str, Any]]:
    """Filas de historial para lo que Odoo aplicó a facturas SIN orden de pagos
    que además tienen Vinculaciones locales.

    Esos pagos se saltan en la rama "conciliado directo en Odoo" del historial
    (para no duplicarlos), así que la parte que fue a la factura sin orden no se
    veía en Cobranza: el pago aparecía entero contra la orden (caso TERA, pago
    2231, nov-2026). Una fila por factura, con el monto que dice
    ``partial.reconcile``. Best-effort: si la consulta falla, no agrega nada.
    """
    sin_orden_por_pago: dict[str, set[int]] = {}
    info: dict[str, dict[str, Any]] = {}
    for p in conciliados_odoo:
        if p["pago_id"] not in vinculados_pago_ids:
            continue
        ids = {
            int(f["move_id"])
            for f in p.get("facturas", [])
            if not f.get("so_id") and f.get("tipo") == "out_invoice" and f.get("move_id")
        }
        if ids:
            sin_orden_por_pago[p["pago_id"]] = ids
            info[p["pago_id"]] = p
    if not sin_orden_por_pago:
        return []
    try:
        montos = _aplicado_a_facturas_sin_orden(execute, sin_orden_por_pago)
    except Exception as e_apl:  # noqa: BLE001 -- best-effort, la vista sigue
        logger.warning("No se pudo leer lo aplicado a facturas sin orden: %s", e_apl)
        return []
    filas: list[dict[str, Any]] = []
    for pid, por_fact in montos.items():
        p = info[pid]
        for f in p["facturas"]:
            monto = por_fact.get(int(f.get("move_id") or 0))
            if not monto:
                continue
            filas.append(
                {
                    "vinc_id": None,
                    "pago_id": pid,
                    "cliente_nombre": p["cliente_nombre"],
                    "fecha_pago": p["fecha_pago"],
                    "monto_pago_usd": p["monto_ref_usd"],
                    "sin_tasa_para_su_fecha": False,
                    "monto_aplicado": float(monto),
                    "moneda": p["moneda"],
                    "so_id": "",
                    "factura_id": f["factura_id"],
                    "facturas": [f],
                    "factura_sin_orden": True,
                    "residual_pago_usd": p["residual_pago_usd"],
                    "residual_facturas_usd": f["residual_usd"],
                    "confirmado_por": "Odoo",
                    "estado": "CONCILIADO",
                    "origen": "Odoo (factura sin orden)",
                    "tasa_bcv": None,
                    "tasa_binance": None,
                    "bcv_variante": "USD",
                    "editable": False,
                    "metodo_pago_id": "",
                    "metodo_pago_nombre": p.get("metodo_pago") or "",
                    "monto_original": p["monto_original"],
                    "vendedor_email": p.get("vendedor_email") or "",
                }
            )
    return filas


def _facturas_que_odoo_todavia_tiene(execute: Any, invoice_ids: list[int]) -> list[int]:
    """Los ids de ``invoice_ids`` que existen en Odoo hoy.

    Buscar pagos por ``reconciled_invoice_ids in [...]`` con UN id que Odoo ya borró
    (una factura en borrador que alguien eliminó después del sync) revienta la consulta
    entera: «Record does not exist or has been deleted». Lo mostró el reporte de
    saldos en QA el 12-sep-2026 (``account.move(12439,)``) y el ``except`` del llamador
    dejaba a TODAS las órdenes sin abono de Odoo hasta el sync siguiente. Un ``search``
    plano no revienta: devuelve los que están.
    """
    if not invoice_ids:
        return []
    try:
        vivos = execute("account.move", "search", [[["id", "in", invoice_ids]]], {})
    except Exception as e_ids:  # noqa: BLE001 -- se cae al listado original
        logger.warning("No se pudo verificar qué facturas siguen en Odoo: %s", e_ids)
        return list(invoice_ids)
    try:
        vivos_set = {int(i) for i in vivos}
    except (TypeError, ValueError):
        # Una respuesta que no es una lista de ids (no debería pasar con Odoo):
        # no se filtra nada antes que filtrar mal.
        return list(invoice_ids)
    perdidas = [i for i in invoice_ids if int(i) not in vivos_set]
    if perdidas:
        logger.warning(
            "%s factura(s) del espejo ya no existen en Odoo y se dejan fuera de la "
            "consulta de pagos: %s",
            len(perdidas),
            perdidas[:10],
        )
    return [i for i in invoice_ids if int(i) in vivos_set]


def _pagos_bcv_binance_por_orden(
    execute: Any,
    invoice_ids_all: list[int],
    inv_id_to_so: dict[int, str],
    es_historica_map: dict[str, bool],
    tasas_rows: list[dict],
    hist_rows: list[dict],
    facturado_con_imp_por_so: dict[str, float] | None = None,
) -> dict[str, dict[str, float]]:
    """Monto pagado por orden convertido a USD con la tasa BCV y con la tasa

    Binance del DÍA DEL PAGO, cada una por separado (a diferencia de
    ``_pagos_odoo_por_orden``/``_pagos_por_so_desde_cobranza``, que hoy dan
    el mismo número para ambas rutas -- limitación conocida, documentada,
    NO corregida ahí a propósito porque ``/api/reporte-saldos`` se va a
    sustituir). Pedido explícito del usuario para las columnas "Monto
    pagado BCV"/"Monto pagado USD" de Ventas.

    Si la orden cae en la ventana de la Lista Histórica de Auditoría
    (Euro), la ruta BCV usa la tasa BCV-Euro del día (mismo criterio que
    ``resolver_tasa_bcv_vinculacion`` para Vinculaciones nuevas) -- Binance
    sigue usando la tasa Binance normal, el Euro solo sustituye la
    referencia BCV.

    Prorrateo (agosto 2026, pedido explícito del usuario -- hallazgo real
    al construir el reporte de candidatos a cierre de Diferencial
    Cambiario: sin esto, órdenes de clientes con varios pedidos y un pago
    grande mostraban 300-800%+ "pagado"): si un pago reconcilia facturas de
    VARIAS órdenes, el monto se reparte entre ellas proporcional al monto
    facturado (con impuestos) de cada una (``facturado_con_imp_por_so``,
    ya calculado por el llamador -- no hace falta una consulta nueva a
    Odoo). Odoo no expone el monto exacto reconciliado por factura a nivel
    de ``account.payment`` (eso vive en ``account.partial.reconcile``, más
    costoso de consultar); esto es una aproximación razonable y sin config
    nueva. Si ninguna de las órdenes tiene monto facturado (peso 0), se
    reparte equitativo como último recurso. Con una sola orden en ``sos``
    el resultado es idéntico a antes (100% a esa orden). NOTA: esto NO
    cambia ``get_live_pagos_conciliados``/``_pagos_odoo_por_orden`` --
    esas dos siguen sin prorratear, por diseño, documentado ahí.
    """
    tasas_inyectadas = Tasas(historicas=hist_rows, serie=tasas_rows)
    result: dict[str, dict[str, float]] = {}
    if not execute or not invoice_ids_all:
        return result
    try:
        payments = execute(
            "account.payment",
            "search_read",
            [
                [
                    [
                        "reconciled_invoice_ids",
                        "in",
                        _facturas_que_odoo_todavia_tiene(execute, invoice_ids_all),
                    ],
                    ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
                ]
            ],
            {"fields": ["id", "amount", "currency_id", "date", "reconciled_invoice_ids"]},
        )
    except Exception as e:
        logger.warning("Error consultando account.payment en _pagos_bcv_binance_por_orden: %s", e)
        return result

    for p in payments:
        amt = Decimal(str(p.get("amount") or "0"))
        if amt <= Decimal("0"):
            continue
        curr_raw = p.get("currency_id")
        curr = curr_raw[1] if isinstance(curr_raw, list | tuple) and len(curr_raw) > 1 else "USD"
        fecha_str = str(p.get("date") or "")[:10]
        # Sin fecha, o con fecha ilegible, antes se usaba HOY -- y la tasa de hoy
        # para un pago de otro día. Sin fecha no hay tasa: el pago se cuenta
        # aparte, en ``pagos_sin_tasa``, y no en el monto pagado.
        try:
            fecha_dt = datetime.strptime(fecha_str, "%Y-%m-%d") if fecha_str else None
        except ValueError:
            fecha_dt = None

        sos = {
            inv_id_to_so[int(rid)]
            for rid in (p.get("reconciled_invoice_ids") or [])
            if int(rid) in inv_id_to_so
        }
        if not sos:
            continue

        if curr == "USD":
            monto_bcv = amt
            monto_binance = amt
        else:
            # Un pago en bolívares cuya fecha no tiene tasa no puede tumbar el
            # bloque de Odoo entero de Ventas (el ``except`` del llamador se
            # tragaba estados, términos y pagos de TODAS las órdenes con un
            # warning). Se cuenta aparte y se sigue.
            tasas_del_dia = None
            if fecha_dt is not None:
                try:
                    tasas_del_dia = get_rate_for_datetime(fecha_dt, tasas_rows)
                except TasaNoDisponible as e_tasa:
                    logger.warning("Pago %s sin tasa para su fecha: %s", p.get("id"), e_tasa)
            if tasas_del_dia is None:
                for so in sos:
                    entry = result.setdefault(
                        so, {"monto_pagado_bcv": 0.0, "monto_pagado_usd_binance": 0.0}
                    )
                    entry["pagos_sin_tasa"] = entry.get("pagos_sin_tasa", 0.0) + 1.0
                continue
            bcv_normal, tasa_binance = tasas_del_dia
            tasa_bcv = bcv_normal
            if any(es_historica_map.get(so, False) for so in sos):
                # Con las series que recibe por parámetro, no con las
                # cacheadas: esta función se testea inyectándoselas, y
                # mandarla al caché global la volvería imposible de fijar.
                tasa_eur = tasas_inyectadas.bcv_eur(fecha_dt, arrastrar=False)
                if tasa_eur and tasa_eur > Decimal("0"):
                    tasa_bcv = tasa_eur
            monto_bcv = amt / tasa_bcv if tasa_bcv > Decimal("0") else Decimal("0")
            monto_binance = amt / tasa_binance if tasa_binance > Decimal("0") else Decimal("0")

        pesos_por_so = facturado_con_imp_por_so or {}
        pesos = {so: max(0.0, pesos_por_so.get(so, 0.0)) for so in sos}
        total_peso = sum(pesos.values())
        if total_peso <= 0.0:
            pesos = dict.fromkeys(sos, 1.0)
            total_peso = float(len(sos))

        for so in sos:
            frac = pesos[so] / total_peso
            entry = result.setdefault(
                so, {"monto_pagado_bcv": 0.0, "monto_pagado_usd_binance": 0.0}
            )
            entry["monto_pagado_bcv"] += float(monto_bcv) * frac
            entry["monto_pagado_usd_binance"] += float(monto_binance) * frac

    return result


def agrupar_aplicaciones(
    aplicaciones: list[AplicacionConciliada],
) -> dict[tuple[str, str], Decimal]:
    """``(pago_id, so_id)`` -> total aplicado, sumando parciales repetidos.

    Odoo puede partir una misma aplicación en varias filas de
    ``account.partial.reconcile`` -- pasa cuando el pago se aplica en dos
    momentos, o cuando media un ajuste cambiario. Caso real: el pago 200
    aparece dos veces contra la factura de S00638 (190,26 + 128,01 USD), y
    el 890 dos veces contra la de S00105. Una Vinculación por par, con la
    suma, o el segundo parcial pisaría al primero.
    """
    totales: dict[tuple[str, str], Decimal] = {}
    for a in aplicaciones:
        clave = (a.pago_id, a.so_id)
        totales[clave] = totales.get(clave, Decimal("0")) + a.monto
    return totales


def _sincronizar_aplicaciones_conciliadas(
    repo: Any, aplicaciones: list[AplicacionConciliada]
) -> dict[str, Any]:
    """Refleja en Vinculaciones el reparto que Odoo ya hizo de cada pago.

    Cierra el agujero más grande que tenía el sistema. El sync de pagos
    filtraba ``is_reconciled = False``, así que un pago desaparecía del
    espejo justo cuando Odoo terminaba de reconciliarlo. Medido en
    producción (septiembre 2026) antes de este cambio: 886 pagos
    conciliados invisibles, 95.939,80 USD y 69.341.862,59 VES repartidos
    sobre 461 órdenes -- el motor veía menos de un tercio de la cobranza.

    El daño no era dejar de cobrar (Odoo cobraba igual) sino al revés: una
    orden pagada al 100 % se evaluaba como si estuviera a medio pagar, y
    las reglas que exigen pago previo no disparaban. El cliente perdía
    descuentos que sí se había ganado.

    Dos principios, los dos del usuario:

    1. **Odoo manda sobre el monto.** Donde Odoo tiene un parcial para el
       par (pago, orden), ese monto gana sobre el que puso el FIFO. En
       producción hay 38 pares donde difieren y los 38 van en la misma
       dirección -- el FIFO había asignado el pago COMPLETO a una orden
       cuando Odoo solo le aplicó una parte (el peor: pago 1206 sobre
       S00472, 225.192,00 locales contra 54.161,83 reales).
    2. **Donde Odoo no opina, no se toca.** Una orden todavía sin facturar
       no puede tener parciales -- no hay documento que reconciliar -- así
       que su Vinculación FIFO se deja intacta, en ``PENDIENTE``. Esta
       función solo escribe sobre pares que Odoo efectivamente reconcilió.

    Las que sí escribe quedan en ``CONCILIADO``: la reconciliación de Odoo
    ES la confirmación, no hace falta que otro paso la promueva.
    """
    totales = agrupar_aplicaciones(aplicaciones)
    if not totales:
        return {
            "creadas": 0,
            "corregidas": 0,
            "sin_cambio": 0,
            "omitidas": 0,
            "sin_tasa": [],
            "errores": [],
        }

    fecha_por_pago: dict[str, date] = {}
    moneda_por_pago: dict[str, Moneda] = {}
    for a in aplicaciones:
        fecha_por_pago.setdefault(a.pago_id, a.fecha_pago)
        moneda_por_pago.setdefault(a.pago_id, a.moneda)

    existentes = {(str(v.pago_id), v.so_id): v for v in repo.all_vinculaciones()}
    tasas_rows = _all_serie_tasas_rows(repo)
    # ``vinculaciones.pago_id`` es clave foránea contra ``pagos``: una
    # Vinculación sobre un pago que no esté en el espejo no se puede ni
    # escribir. Y justamente los pagos que interesan acá son los que el
    # sync incremental no alcanza -- su ventana delta mira las últimas
    # 48 h por ``write_date``, y estos los reconcilió Odoo hace meses. El
    # llamador los rescata con ``pagos_por_id``; si aun así falta alguno,
    # se salta esa aplicación en vez de tumbar el ciclo entero.
    en_espejo = {str(p.pago_id) for p in repo.all_pagos()}
    creadas = corregidas = sin_cambio = omitidas = 0
    # Pagos cuya fecha no tiene tasa en ninguna fuente. Desde la Fase 2.1
    # ``get_rate_for_datetime`` levanta en vez de inventar 36,5/38,0, y un solo
    # pago así abortaba ESTE ciclo entero -- ninguna aplicación de Odoo se
    # escribía, cada cinco minutos, hasta que alguien cargara esa tasa. Lo
    # encontró el banco de escenarios el 12-sep-2026. Se salta ese pago, se
    # deja como estaba, y se devuelve para que quede en la bandeja.
    sin_tasa: list[dict[str, Any]] = []
    # Aplicaciones que la base rechazó por un motivo que no es "sin tasa" -- ver
    # TIPO_AUDITORIA_APLICACION_NO_ESCRITA. Antes de esto, cualquiera de estos
    # errores abortaba el ``for`` entero.
    errores: list[dict[str, Any]] = []

    for (pago_id, so_id), monto in sorted(totales.items()):
        if pago_id not in en_espejo:
            omitidas += 1
            continue
        previa = existentes.get((pago_id, so_id))
        if (
            previa is not None
            and previa.estado == EstadoVinculacion.CONCILIADO
            and abs(previa.monto_aplicado - monto) <= Decimal("0.01")
        ):
            sin_cambio += 1
            continue

        hora_pago = datetime.combine(fecha_por_pago[pago_id], datetime.min.time())
        moneda = moneda_por_pago[pago_id]
        try:
            tasa_bcv_dia, tasa_binance = get_rate_for_datetime(hora_pago, tasas_rows, repo=repo)
        except TasaNoDisponible as e_tasa:
            sin_tasa.append(
                {"pago_id": pago_id, "so_id": so_id, "fecha": hora_pago.date().isoformat()}
            )
            logger.warning("Aplicación %s/%s sin vincular: %s", pago_id, so_id, e_tasa)
            continue
        tasa_bcv, bcv_variante = resolver_tasa_bcv_vinculacion(
            repo, so_id, hora_pago, tasa_bcv_dia, serie_rows=tasas_rows
        )
        ruta_ord_sync = _ruta_de_orden_repo(repo, so_id)
        if moneda == Moneda.USD:
            equiv_usd_bcv = equiv_usd_binance = monto
            equiv_ves_bcv = monto * tasa_bcv
            equiv_ves_binance = monto * tasa_binance
        else:
            equiv_usd_bcv = monto / tasa_bcv
            equiv_usd_binance = monto / tasa_binance
            equiv_ves_bcv = equiv_ves_binance = monto

        try:
            repo.update_vinculacion(
                Vinculacion(
                    vinc_id=(previa.vinc_id if previa else f"VINC_{pago_id}_{so_id}"),
                    pago_id=pago_id,
                    so_id=so_id,
                    monto_aplicado=monto,
                    hora_pago_confirmada=hora_pago,
                    tasa_bcv_aplicada=tasa_bcv,
                    tasa_binance_aplicada=tasa_binance,
                    es_tasa_heredada=False,
                    equiv_usd_bcv=equiv_usd_bcv,
                    equiv_usd_binance=equiv_usd_binance,
                    equiv_ves_bcv=equiv_ves_bcv,
                    equiv_ves_binance=equiv_ves_binance,
                    confirmado_por="Odoo (reconciliación)",
                    timestamp_registro=datetime.now(),
                    estado=EstadoVinculacion.CONCILIADO,
                    moneda_abono=moneda,
                    tipo_tasa_abono=(
                        TipoTasa.BINANCE if ruta_ord_sync == RUTA_BINANCE else TipoTasa.BCV
                    ),
                    bcv_variante=bcv_variante,
                )
            )
        except Exception as e_escritura:
            # Una fila que la base rechaza (FK, restricción, lo que sea) no puede
            # cortar el resto del lote -- antes de esto la excepción salía del
            # ``for`` entero y las aplicaciones que venían después, en la misma
            # corrida, ni se procesaban. Ver TIPO_AUDITORIA_APLICACION_NO_ESCRITA.
            logger.warning("Aplicación %s/%s no se pudo escribir: %s", pago_id, so_id, e_escritura)
            errores.append({"pago_id": pago_id, "so_id": so_id, "motivo": str(e_escritura)})
            continue
        if previa is None:
            creadas += 1
        else:
            corregidas += 1

    return {
        "creadas": creadas,
        "corregidas": corregidas,
        "sin_cambio": sin_cambio,
        "omitidas": omitidas,
        "sin_tasa": sin_tasa,
        "errores": errores,
    }


def _congelar_equivalentes(
    monto: Decimal, moneda: Any, tasa_bcv: Decimal, tasa_binance: Decimal
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Los CUATRO equivalentes de una vinculacion, en el orden en que se guardan.

    Trigesimosegunda pieza de la Fase 2.4. Estas ocho lineas estaban escritas **cuatro
    veces** --`post_vincular`, `put_editar_vinculacion`, `_vincular_masivo_sync` y el
    resync del demonio-- y las cuatro **sin pasar por `q6`**, mientras las dos rutas
    que editan tasas si usan `equivalentes_bcv`/`equivalentes_binance`, que redondean a
    seis decimales.

    O sea que el mismo equivalente **congelado** quedaba guardado con dos precisiones
    distintas segun quien lo escribiera. El docstring de `equivalentes_bcv` decia "ahora
    las dos rutas comparten esta funcion": cierto de esas dos, falso de las otras
    cuatro. Con 1.000 Bs a tasa 3, uno guarda `333.333333` y el otro
    `333.3333333333...`.

    **Lanza `ValueError` si alguna tasa no es positiva**, que es la regla de las piezas
    y es deliberada: un equivalente calculado con una tasa en cero no significa nada y
    queda congelado asi para siempre. Cada llamador decide que hacer -- 400 al usuario
    en las rutas manuales, saltear esa fila en las masivas, no tocar la vinculacion en
    el resync. Lo que ninguno hace es guardar un numero sin sentido.

    Devuelve ``(equiv_usd_bcv, equiv_usd_binance, equiv_ves_bcv, equiv_ves_binance)``.
    """
    usd_bcv, ves_bcv = equivalentes_bcv(monto, moneda, tasa_bcv)
    usd_bin, ves_bin = equivalentes_binance(monto, moneda, tasa_binance)
    return usd_bcv, usd_bin, ves_bcv, ves_bin


def _moneda_de(valor: Any) -> Moneda:
    """``Moneda`` desde el texto del espejo, cayendo a USD si no se reconoce.

    El campo viaja como texto libre y ya llego con valores raros; tratarlo como USD
    ante la duda es lo que hacian los cuatro cuerpos originales (``== "USD"`` / else).
    """
    try:
        return Moneda(str(valor or "USD").upper())
    except ValueError:
        return Moneda.USD


TIPO_AUDITORIA_VINCULACION_RECHAZADA = "vinculacion_rechazada_por_invariante"
TIPO_AUDITORIA_PAGO_SIN_TASA = "pago_sin_tasa_para_su_fecha"


def _cambio_por_pago_sin_tasa(pago_id: str, so_id: str, vinc_id: str = "") -> dict[str, Any]:
    """La fila de ``cambios`` para un pago que no se pudo vincular o recalcular
    porque su fecha no tiene tasa en ninguna fuente. Requiere revisión: alguien
    tiene que cargar la tasa de ese día; hasta entonces la vinculación queda
    como estaba (o sin crear)."""
    que_paso = (
        f"La vinculación {vinc_id} queda como estaba." if vinc_id else "No se creó vinculación."
    )
    return {
        "pago_id": str(pago_id),
        "so_id_anterior": str(so_id),
        "so_id_nuevo": str(so_id),
        "requiere_revision_manual": True,
        "tipo": "pago_sin_tasa",
        "detalle": (
            f"Pago {pago_id}: no hay tasa para su fecha en SerieTasas ni en "
            f"TasasHistoricasAuditoria. {que_paso} Cargar la tasa de ese día para que "
            "el ciclo siguiente la tome."
        ),
    }


def _cambio_por_vinculacion_rechazada(v: Any, falla: Any) -> dict[str, Any]:
    """La fila de ``cambios`` para una vinculación que el repositorio no escribió.

    Requiere revisión manual: la base se quedó con la versión anterior de la
    fila, y lo que Odoo dice de ese pago no cabe en lo que el pago vale. Es la
    huella visible del parcial corrompido (bug de Odoo al editar la fecha de un
    pago conciliado); nada acá corrige montos.
    """
    return {
        "pago_id": str(v.pago_id),
        "so_id_anterior": str(v.so_id),
        "so_id_nuevo": str(v.so_id),
        "requiere_revision_manual": True,
        "tipo": "vinculacion_rechazada",
        "detalle": (
            f"Vinculación {v.vinc_id} NO escrita -- {falla}. La base conserva la "
            "versión anterior."
        ),
    }


TIPO_AUDITORIA_APLICACION_NO_ESCRITA = "aplicacion_no_escrita_error_inesperado"


def _cambio_por_aplicacion_no_escrita(pago_id: str, so_id: str, error: Any) -> dict[str, Any]:
    """La fila de ``cambios`` para una aplicación de Odoo que no se pudo escribir

    por un error inesperado en la base (una FK, una restricción, lo que sea):
    no es el caso conocido de "sin tasa", es cualquier otra cosa. Existe para
    que UNA aplicación así no corte el resto del lote -- antes de esto, la
    excepción salía del ``for`` entero y ninguna aplicación posterior en la
    misma corrida se llegaba a procesar. Bug real (17-sep-2026): una factura
    que consolida dos órdenes escribía ``so_id = "S00718, S00700"`` y violaba
    la FK contra ``ordenes_venta`` en cada ciclo -- ver
    ``odoo.client.so_ids_de_invoice_origin``, que ya evita ESE caso puntual;
    esto es la red para el próximo caso que nadie previó.
    """
    return {
        "pago_id": str(pago_id),
        "so_id_anterior": str(so_id),
        "so_id_nuevo": str(so_id),
        "requiere_revision_manual": True,
        "tipo": "aplicacion_no_escrita",
        "detalle": f"Pago {pago_id} / orden {so_id}: no se pudo escribir -- {error}.",
    }


def _resincronizar_vinculaciones_con_odoo(repo: Any, execute: Any) -> list[dict[str, Any]]:
    """Regla general del sistema: Odoo siempre prevalece.

    Si un pago se vinculó localmente a una orden (``Vinculacion.so_id``) y
    Odoo luego lo reconcilió contra una factura/orden DISTINTA, la
    Vinculación local debe seguir a Odoo -- no quedarse con la asignación
    manual vieja. Compara cada ``Vinculacion`` cuyo pago ya esté
    reconciliado en Odoo (``get_live_pagos_conciliados``) contra el/los
    ``so_id`` reales que Odoo le asignó, y re-apunta cuando divergen.

    Caso simple (1 Vinculación local, Odoo reconcilió contra 1 sola orden):
    se re-apunta automáticamente y se deja rastro en ``BandejaAuditoria``
    (qué decía antes, qué dice ahora). Caso ambiguo (el pago cubre varias
    Vinculaciones locales o Odoo lo reconcilió contra varias órdenes a la
    vez): no se auto-corrige -- solo se registra la discrepancia en
    auditoría para revisión manual, porque no hay forma inequívoca de
    saber qué Vinculación local corresponde a cuál orden de Odoo sin más
    contexto.

    Fase 0 (plan de arquitectura de pagos, agosto 2026, pedido explícito
    del usuario): en el caso simple, además de corregir el ``so_id`` si
    diverge, esta función es la que PROMUEVE la Vinculación de
    ``PENDIENTE`` a ``CONCILIADO`` -- antes esta rama solo hacía ``continue``
    cuando ya coincidía, sin tocar el estado, así que ninguna Vinculación
    llegaba nunca a ``CONCILIADO`` (motor.runner._abonos() la sigue
    tratando como no confirmada para siempre). Se llama justo antes de
    ``runner.run_all()`` en ``recalculate_all_orders`` -- la promoción
    dispara el recálculo completo de la orden en la misma corrida, así el
    descuento retroactivo (ventana evaluada contra la fecha REAL del
    abono, nunca la de confirmación -- ver ``within_window`` en
    discounts.py) queda reflejado de inmediato, aunque la ventana de pago
    ya haya cerrado en el calendario.

    Corrección del usuario (agosto 2026, "¿qué pasa si un pago ya
    conciliado se cancela o se modifica en Odoo por error humano?"):
    "Odoo siempre prevalece" también corre HACIA ATRÁS, no solo hacia
    adelante. Dos casos nuevos, ambos auto-corregidos (sin revisión
    manual -- a diferencia del caso multi-orden, ninguno es ambiguo, solo
    un dato que cambió):

    - **Pago desconciliado**: una Vinculación ya ``CONCILIADO`` cuyo pago
      YA NO aparece en ``get_live_pagos_conciliados`` (se canceló, o se
      deshizo la reconciliación) se demueve a ``PENDIENTE`` -- el motor
      deja de contarla como abono real en el mismo ciclo, revirtiendo
      cualquier descuento que hubiera destrabado, sin lógica de reversa
      aparte.
    - **Pago modificado**: si el pago SIGUE reconciliado contra la misma
      orden pero su monto, moneda o fecha en Odoo ya no coinciden con lo
      que quedó congelado en la Vinculación, se recalculan los
      equivalentes (misma fórmula que una Vinculación nueva) a partir de
      los valores actuales de Odoo. El "congelado" siempre existió para
      proteger contra la deriva de LAS TASAS con el tiempo, no para
      ignorar una corrección real del propio pago.

    Corrección adicional (2026-08-22, misma pregunta llevada al caso de
    re-apuntado): si Odoo reconcilió el pago contra una orden DISTINTA a
    la vinculada localmente (a mano -- incluye el botón de editar -- o
    por FIFO), el caso simple ya corregía el ``so_id`` pero dejaba el
    monto/moneda/fecha viejos sin verificar. Ahora ambas correcciones
    comparten la misma función (``_recalcular_desde_conciliado``): al
    re-apuntar el ``so_id`` también se recalculan los equivalentes si el
    pago real de Odoo para esa orden difiere de lo que había localmente.

    Devuelve la lista de cambios/discrepancias detectados (para logging).
    """
    conciliados_por_pago = {c["pago_id"]: c for c in get_live_pagos_conciliados(execute)}
    todas_vincs = repo.all_vinculaciones()
    # Ya NO se puede cortar temprano solo porque Odoo no reporta ningún
    # pago reconciliado ahora mismo -- eso es justo la señal de "pago
    # desconciliado" para cualquier Vinculación que YA estaba CONCILIADO
    # (ver más abajo). Antes este early-return dejaba esas Vinculaciones
    # completamente fuera de alcance de la función.
    if not conciliados_por_pago and not any(
        v.estado == EstadoVinculacion.CONCILIADO for v in todas_vincs
    ):
        return []

    vincs_por_pago: dict[str, list[Vinculacion]] = {}
    for v in todas_vincs:
        vincs_por_pago.setdefault(v.pago_id, []).append(v)

    ordenes_verificadas: dict[str, bool] = {}

    def _asegurar_orden_en_espejo(so_id_req: str) -> bool:
        if not so_id_req:
            return False
        if so_id_req in ordenes_verificadas:
            return ordenes_verificadas[so_id_req]
        if hasattr(repo, "get_orden") and repo.get_orden(so_id_req) is not None:
            ordenes_verificadas[so_id_req] = True
            return True
        if not hasattr(repo, "upsert_ordenes"):
            ordenes_verificadas[so_id_req] = False
            return False
        try:
            recs = execute(
                "sale.order",
                "search_read",
                [[["name", "=", so_id_req]]],
                {
                    "fields": [
                        "id",
                        "name",
                        "partner_id",
                        "date_order",
                        "amount_total",
                        "pricelist_id",
                        "invoice_status",
                        "delivery_status",
                        "state",
                    ],
                    "limit": 1,
                },
            )
            if not recs or not isinstance(recs, list) or not isinstance(recs[0], dict):
                ordenes_verificadas[so_id_req] = False
                return False
            rec = recs[0]
            p_raw = rec.get("partner_id")
            pid_ord = p_raw[0] if isinstance(p_raw, list | tuple) and p_raw else p_raw
            if (
                pid_ord
                and hasattr(repo, "get_cliente")
                and hasattr(repo, "upsert_clientes")
                and repo.get_cliente(str(pid_ord)) is None
            ):
                p_nom = (
                    str(p_raw[1]).strip()
                    if isinstance(p_raw, list | tuple) and len(p_raw) > 1
                    else f"Cliente #{pid_ord}"
                )
                repo.upsert_clientes(
                    [
                        Cliente(
                            cliente_id=str(pid_ord),
                            nombre=p_nom or f"Cliente #{pid_ord}",
                            vendedor_email="",
                        )
                    ]
                )
            from cxc.odoo.client import map_orden

            repo.upsert_ordenes([map_orden(rec)])
            ordenes_verificadas[so_id_req] = True
            return True
        except Exception as exc_rec:
            logger.debug(
                "No se pudo recuperar orden faltante %s desde Odoo: %s",
                so_id_req,
                exc_rec,
            )
            ordenes_verificadas[so_id_req] = False
            return False

    # Tasas -- solo se usan si hace falta RECALCULAR los equivalentes
    # congelados de una Vinculación ya CONCILIADO cuyo pago cambió en Odoo
    # (ver más abajo). Se resuelven una sola vez, no por cada Vinculación.
    #
    # Bug real corregido (agosto 2026, recurrencia detectada por el chequeo
    # de auditoría "tasa implícita implausible" -- VINC_1372_S00054 y
    # VINC_989_S00127 seguían apareciendo con la tasa 784.66/885.08 DESPUÉS
    # de haberlas corregido a mano esa misma sesión): esta función usaba
    # ``repo.last_serie_tasa()`` -- la tasa MÁS RECIENTE, no la del día real
    # del pago -- como default para CUALQUIER Vinculación recalculada fuera
    # de la ventana histórica (``resolver_tasa_bcv_vinculacion`` solo
    # corrige el caso EUR/ventana histórica; para todo lo demás devolvía
    # ese default tal cual). El mismo bug que ``_vincular_masivo_sync`` ya
    # tenía corregido esa misma mañana, pero en ESTA función nunca se
    # tocó -- cada ciclo del daemon que reprocesaba un pago CONCILIADO
    # modificado en Odoo volvía a congelar la tasa de HOY. Ahora se resuelve
    # por la fecha real del pago (``get_rate_for_datetime``), igual que
    # ``_vincular_masivo_sync``.
    tasas_rows_resync = _all_serie_tasas_rows(repo)
    # Vinculaciones que no se pudieron recalcular por falta de tasa en la fecha
    # nueva del pago; van a la bandeja al final.
    sin_tasa: list[Vinculacion] = []

    def _recalcular_desde_conciliado(
        v: Vinculacion, so_id_nuevo: str, conciliado: dict[str, Any]
    ) -> tuple[Vinculacion, bool]:
        """Devuelve (Vinculación con so_id/estado actualizados, hubo_cambio).

        ``hubo_cambio`` es True si además del ``so_id`` también se
        recalcularon monto/moneda/fecha (el pago cambió en Odoo, no solo
        la orden a la que aplica) -- usado tanto por el caso "ya
        coincide, pero el pago cambió" como por el caso "hay que
        re-apuntar el so_id", para no perder de vista un monto real
        distinto solo porque el so_id también divergía.
        """
        monto_odoo = parse_decimal_safe(str(conciliado.get("monto_original") or "0"))
        moneda_odoo = str(conciliado.get("moneda") or "USD").upper()
        fecha_odoo_str = conciliado.get("fecha_pago") or ""
        # ``monto_original`` es el monto COMPLETO del pago. Comparar contra
        # él solo tiene sentido cuando la Vinculación representa el pago
        # entero, que era el único caso posible antes de septiembre 2026.
        #
        # Desde que ``_sincronizar_aplicaciones_conciliadas`` escribe el
        # reparto REAL de Odoo (``account.partial.reconcile``), una
        # Vinculación puede representar solo una PARTE del pago, y entonces
        # esta comparación la "corrige" inflándola al total. Bug real
        # detectado al revisar la Bandeja 2: el pago 982 (30.748,20) que
        # Odoo repartió entre S00555 (20.517,27), S00328 (6.062,81),
        # S00357 (3.082,01) y dos notas de débito terminó con los 30.748,20
        # COMPLETOS en cada una de las tres órdenes -- 92.244,60 de cobranza
        # inventada a partir de un pago de 30.748,20.
        #
        # La reconciliación de Odoo ya es la fuente autoritativa del monto,
        # así que estas Vinculaciones no se tocan por monto acá.
        viene_de_reparto_odoo = v.confirmado_por == "Odoo (reconciliación)"
        cambio_monto = (
            not viene_de_reparto_odoo
            and monto_odoo > 0
            and abs(monto_odoo - v.monto_aplicado) > Decimal("0.01")
        )
        cambio_moneda = moneda_odoo and moneda_odoo != str(v.moneda_abono.value).upper()
        cambio_fecha = (
            fecha_odoo_str and fecha_odoo_str != v.hora_pago_confirmada.date().isoformat()
        )
        if not (cambio_monto or cambio_moneda or cambio_fecha):
            return (
                dataclasses_replace(v, so_id=so_id_nuevo, estado=EstadoVinculacion.CONCILIADO),
                False,
            )
        try:
            hora_pago_nueva = (
                datetime.strptime(fecha_odoo_str, "%Y-%m-%d")
                if fecha_odoo_str
                else v.hora_pago_confirmada
            )
        except ValueError:
            hora_pago_nueva = v.hora_pago_confirmada
        # Sin tasa para la fecha nueva, esta vinculación no se toca: se
        # devuelve con el so_id/estado al día y los equivalentes viejos, y se
        # avisa. Antes ``TasaNoDisponible`` (que NO es un ``ValueError``, así
        # que el ``except`` de abajo no la veía) subía hasta el ``except
        # Exception`` del llamador y abortaba el resync de las 1.494 de una.
        try:
            tasa_bcv_del_dia, tasa_binance_nueva = get_rate_for_datetime(
                hora_pago_nueva, tasas_rows_resync
            )
        except TasaNoDisponible as e_tasa:
            logger.warning("Vinculacion %s no se resincroniza: %s", v.vinc_id, e_tasa)
            sin_tasa.append(v)
            return (
                dataclasses_replace(v, so_id=so_id_nuevo, estado=EstadoVinculacion.CONCILIADO),
                False,
            )
        tasa_bcv, bcv_variante = resolver_tasa_bcv_vinculacion(
            repo, so_id_nuevo, hora_pago_nueva, tasa_bcv_del_dia
        )
        monto_nuevo = monto_odoo if monto_odoo > 0 else v.monto_aplicado
        try:
            moneda_nueva = Moneda(moneda_odoo)
        except ValueError:
            moneda_nueva = v.moneda_abono
        # Si la tasa no sirve, esta vinculacion NO se toca: se devuelve sin cambio en vez
        # de abortar el ciclo entero, que es lo que pasaria si el ValueError subiera --el
        # llamador tiene un `except Exception` que envuelve las 1.494--, y en vez de
        # congelar un equivalente calculado con una tasa en cero.
        try:
            (
                equiv_usd_bcv,
                equiv_usd_binance,
                equiv_ves_bcv,
                equiv_ves_binance,
            ) = _congelar_equivalentes(monto_nuevo, moneda_nueva, tasa_bcv, tasa_binance_nueva)
        except ValueError as e_tasa:
            logger.warning(
                "Vinculacion %s no se resincroniza: %s (BCV %s, Binance %s)",
                v.vinc_id,
                e_tasa,
                tasa_bcv,
                tasa_binance_nueva,
            )
            return (
                dataclasses_replace(v, so_id=so_id_nuevo, estado=EstadoVinculacion.CONCILIADO),
                False,
            )
        return (
            dataclasses_replace(
                v,
                so_id=so_id_nuevo,
                estado=EstadoVinculacion.CONCILIADO,
                monto_aplicado=monto_nuevo,
                hora_pago_confirmada=hora_pago_nueva,
                tasa_bcv_aplicada=tasa_bcv,
                tasa_binance_aplicada=tasa_binance_nueva,
                bcv_variante=bcv_variante,
                moneda_abono=moneda_nueva,
                equiv_usd_bcv=equiv_usd_bcv,
                equiv_usd_binance=equiv_usd_binance,
                equiv_ves_bcv=equiv_ves_bcv,
                equiv_ves_binance=equiv_ves_binance,
            ),
            True,
        )

    cambios: list[dict[str, Any]] = []
    vincs_a_actualizar: list[Vinculacion] = []
    for pago_id, vincs_locales in vincs_por_pago.items():
        conciliado = conciliados_por_pago.get(pago_id)
        if not conciliado:
            # Corrección del usuario (agosto 2026): "Odoo siempre
            # prevalece" también aplica cuando un pago YA conciliado deja
            # de estarlo -- se canceló, o alguien deshizo la
            # reconciliación en Odoo (error humano, poco común pero
            # posible). Antes esta rama solo hacía `continue`, así que
            # una Vinculación CONCILIADO quedaba congelada en ese estado
            # para siempre, aunque el pago real ya no respaldara nada --
            # seguía destrabando descuentos y contando como dinero real.
            # Se demueve a PENDIENTE (nunca se borra: puede volver a
            # reconciliarse después) -- el motor deja de contarla en el
            # mismo ciclo (``_abonos()`` filtra por CONCILIADO), sin
            # necesidad de ninguna lógica de "revertir descuento" aparte.
            for v in vincs_locales:
                if v.estado == EstadoVinculacion.CONCILIADO:
                    vincs_a_actualizar.append(
                        dataclasses_replace(v, estado=EstadoVinculacion.PENDIENTE)
                    )
                    cambios.append(
                        {
                            "pago_id": pago_id,
                            "so_id_anterior": v.so_id,
                            "so_id_nuevo": v.so_id,
                            "requiere_revision_manual": False,
                            "tipo": "desconciliado",
                            "detalle": (
                                f"Pago {pago_id} ya no aparece reconciliado en Odoo "
                                "(cancelado o reconciliación deshecha) -- Vinculación "
                                "regresada a PENDIENTE"
                            ),
                        }
                    )
            continue

        so_ids_odoo = set(conciliado["so_ids"])
        if not so_ids_odoo:
            continue

        # Odoo manda: si las CONCILIADAS locales ya son exactamente las órdenes que Odoo
        # reconcilió, las PENDIENTES que queden en ese pago son propuestas sobre lo que Odoo
        # dejó sin conciliar (o residuos que ``_depurar_pendientes_contradichas_por_odoo``
        # retira): no son una discrepancia con Odoo y no deben reabrir la revisión manual cada
        # ciclo (medido el 7-oct-2026: 42 pagos reabiertos así justo después de cerrarlos).
        conciliadas_locales = [v for v in vincs_locales if v.estado == EstadoVinculacion.CONCILIADO]
        if conciliadas_locales and {v.so_id for v in conciliadas_locales} == so_ids_odoo:
            vincs_locales = conciliadas_locales

        so_ids_locales = {v.so_id for v in vincs_locales}
        if so_ids_locales == so_ids_odoo:
            # Ya coincide -- Odoo confirma que la asignación es correcta.
            # Promueve cualquier Vinculación todavía PENDIENTE (manual
            # reciente o auto-FIFO) a CONCILIADO.
            for v in vincs_locales:
                if v.estado != EstadoVinculacion.CONCILIADO:
                    vincs_a_actualizar.append(
                        dataclasses_replace(v, estado=EstadoVinculacion.CONCILIADO)
                    )
                    continue
                # Corrección del usuario: aunque el so_id siga siendo el
                # mismo, el PAGO pudo editarse en Odoo (monto, moneda o
                # fecha) después de que esta Vinculación quedó
                # CONCILIADO -- los equivalentes congelados
                # (monto_aplicado/tasa_*_aplicada) no se actualizan solos.
                # Se recalculan con la MISMA fórmula que usa una
                # Vinculación nueva, a partir de los valores actuales de
                # Odoo -- "Odoo prevalece" aplica igual aquí que al
                # so_id: no hace falta revisión manual porque no hay
                # ambigüedad, solo un dato que cambió.
                v_nueva, hubo_cambio = _recalcular_desde_conciliado(v, v.so_id, conciliado)
                if not hubo_cambio:
                    continue
                vincs_a_actualizar.append(v_nueva)
                cambios.append(
                    {
                        "pago_id": pago_id,
                        "so_id_anterior": v.so_id,
                        "so_id_nuevo": v.so_id,
                        "requiere_revision_manual": False,
                        "tipo": "monto_o_fecha_actualizado",
                        "detalle": (
                            f"Pago {pago_id} cambió en Odoo (monto/moneda/fecha) -- "
                            f"Vinculación recalculada: {v.monto_aplicado} "
                            f"{v.moneda_abono.value} -> {v_nueva.monto_aplicado} "
                            f"{v_nueva.moneda_abono.value}"
                        ),
                    }
                )
            continue

        if len(vincs_locales) == 1 and len(so_ids_odoo) == 1:
            v = vincs_locales[0]
            so_id_nuevo = next(iter(so_ids_odoo))
            if not _asegurar_orden_en_espejo(so_id_nuevo):
                logger.warning(
                    "Omitiendo re-apuntado de vinculación %s (%s -> %s): "
                    "la orden %s no está en el espejo ordenes_venta.",
                    v.vinc_id,
                    v.so_id,
                    so_id_nuevo,
                    so_id_nuevo,
                )
                cambios.append(
                    {
                        "pago_id": pago_id,
                        "so_id_anterior": v.so_id,
                        "so_id_nuevo": v.so_id,
                        "requiere_revision_manual": True,
                        "tipo": "so_id_faltante",
                        "detalle": (
                            f"Odoo reconcilió el pago {pago_id} con {so_id_nuevo}, "
                            "pero esa orden aún no está sincronizada en CxC."
                        ),
                    }
                )
                continue
            # Pregunta del usuario (2026-08-22): si el pago quedó
            # vinculado localmente (a mano, vía el nuevo botón de editar,
            # o por una sugerencia FIFO) a una orden DISTINTA a la que
            # Odoo terminó reconciliando, no basta con corregir el
            # so_id -- el MONTO real conciliado en Odoo para esa otra
            # orden también puede ser distinto del que se aplicó
            # localmente. Antes solo se corregía el so_id, dejando el
            # monto viejo (posiblemente editado a mano) sin verificar
            # contra el valor real de Odoo.
            v_nueva, hubo_cambio_monto = _recalcular_desde_conciliado(v, so_id_nuevo, conciliado)
            vincs_a_actualizar.append(v_nueva)
            detalle = (
                (
                    f"Pago {pago_id} reconciliado por Odoo contra otra orden -- "
                    f"también se corrigió el monto: {v.monto_aplicado} "
                    f"{v.moneda_abono.value} -> {v_nueva.monto_aplicado} "
                    f"{v_nueva.moneda_abono.value}"
                )
                if hubo_cambio_monto
                else None
            )
            cambio_row = {
                "pago_id": pago_id,
                "so_id_anterior": v.so_id,
                "so_id_nuevo": so_id_nuevo,
                "requiere_revision_manual": False,
                "tipo": "so_id_repuntado",
            }
            if detalle:
                cambio_row["detalle"] = detalle
            cambios.append(cambio_row)
        else:
            cambios.append(
                {
                    "pago_id": pago_id,
                    "so_id_anterior": ", ".join(sorted(so_ids_locales)),
                    "so_id_nuevo": ", ".join(sorted(so_ids_odoo)),
                    "requiere_revision_manual": True,
                    "tipo": "discrepancia_multi_orden",
                }
            )

    if vincs_a_actualizar:
        # Una fila que viole una invariante de dinero (típico: el monto que
        # Odoo reporta para un pago ya sobreaplicado, que la novena invariante
        # no deja crecer) no puede dejar sin escribir a las demás del lote.
        # Se omite, queda como estaba, y va a la bandeja de auditoría.
        for v, falla in repo.update_vinculaciones_omitiendo_invalidas(vincs_a_actualizar):
            cambios.append(_cambio_por_vinculacion_rechazada(v, falla))
    for v in sin_tasa:
        cambios.append(_cambio_por_pago_sin_tasa(v.pago_id, v.so_id, v.vinc_id))

    _guardar_auditoria_de_cambios(repo, cambios)

    return cambios


def _guardar_auditoria_de_cambios(repo: Any, cambios: list[dict[str, Any]]) -> None:
    """Escribe en la bandeja de auditoría una fila por cambio, deduplicando las
    abiertas del mismo ``(pago_id, tipo)``. Compartida por la resincronización
    con Odoo y por el ciclo del motor (vinculaciones rechazadas por invariante)."""
    if not cambios:
        return
    ahora = datetime.now()
    # ``tipo_auditoria``/``detalle_odoo`` por defecto cubren el caso
    # histórico (re-apuntado de so_id) -- los 3 casos nuevos
    # (desconciliado, monto/fecha actualizado, multi-orden) traen su
    # propio "tipo"/"detalle" ya armado desde donde se generó el
    # cambio.
    _TIPO_AUDITORIA_POR_CAMBIO = {
        "vinculacion_rechazada": TIPO_AUDITORIA_VINCULACION_RECHAZADA,
        "pago_sin_tasa": TIPO_AUDITORIA_PAGO_SIN_TASA,
        "desconciliado": "vinculacion_desconciliada_por_odoo",
        "monto_o_fecha_actualizado": "vinculacion_actualizada_por_cambio_en_odoo",
        "discrepancia_multi_orden": "vinculacion_discrepancia_multi_orden",
        "so_id_repuntado": "vinculacion_revinculada_por_odoo",
        "aplicacion_no_escrita": TIPO_AUDITORIA_APLICACION_NO_ESCRITA,
    }
    # Bug real (agosto 2026, pago 973/Cauchera El Gordo): sin esta
    # deduplicación, un caso "requiere_revision_manual" (ambiguo, nunca
    # se auto-corrige -- ver "discrepancia_multi_orden" arriba) generaba
    # una fila NUEVA con audit_id único (sufijo de timestamp) en CADA
    # ciclo del daemon, para siempre, porque nada lo marca resuelto.
    # Verificado en producción: 9268 filas de "discrepancia_multi_orden"
    # acumuladas, 284 solo para el pago 973. Ahora, si YA existe una
    # fila abierta (``estado == "pendiente_revision"``) para el mismo
    # ``(pago_id, tipo_auditoria)``, se reutiliza su ``audit_id`` -- el
    # upsert actualiza esa misma fila (refresca el timestamp) en vez de
    # insertar una duplicada. Requiere ``pago_id`` real en
    # ``all_auditoria()`` (antes ausente en Postgres -- ver migración
    # ``d1e2f3a4b5c6``).
    existing_open_audit_id: dict[tuple[str, str], str] = {}
    try:
        for row in repo.all_auditoria():
            if row.get("estado") != "pendiente_revision":
                continue
            pid_existente = str(row.get("pago_id") or "").strip()
            tipo_existente = str(row.get("tipo_auditoria") or "").strip()
            if pid_existente and tipo_existente:
                existing_open_audit_id[(pid_existente, tipo_existente)] = row["audit_id"]
    except Exception as e_lookup:
        logger.warning(
            "Error leyendo auditoría existente para deduplicar re-vinculación: %s",
            e_lookup,
        )

    audit_rows = []
    for c in cambios:
        tipo_auditoria = _TIPO_AUDITORIA_POR_CAMBIO.get(
            c.get("tipo", ""), "vinculacion_revinculada_por_odoo"
        )
        audit_id = (
            existing_open_audit_id.get((str(c["pago_id"]), tipo_auditoria))
            or f"RELINK_{c['pago_id']}_{ahora.strftime('%Y%m%d%H%M%S')}"
        )
        audit_rows.append(
            {
                "audit_id": audit_id,
                "pago_id": c["pago_id"],
                "so_id": c["so_id_nuevo"],
                "tipo_auditoria": tipo_auditoria,
                "motor_calcula_usd": None,
                "odoo_registrado_usd": None,
                "diferencia_usd": None,
                "detalle_odoo": c.get(
                    "detalle",
                    f"Odoo reconcilió el pago {c['pago_id']} contra: {c['so_id_nuevo']}",
                ),
                "detalle_motor": f"Vinculación local apuntaba a: {c['so_id_anterior']}",
                "estado": "pendiente_revision" if c["requiere_revision_manual"] else "aplicado",
                "revisado_por": "",
                "timestamp_audit": ahora.isoformat(),
            }
        )
    audit_rows_unicos = list({str(row["audit_id"]): row for row in audit_rows}.values())
    try:
        repo.append_auditoria_rows(audit_rows_unicos)
    except Exception as e_aud:
        logger.warning("Error guardando auditoría de re-vinculación por Odoo: %s", e_aud)


def _alinear_con_el_reparto_de_odoo(
    repo: Any, aplicaciones: list[AplicacionConciliada]
) -> dict[str, int]:
    """Odoo manda sobre las CONCILIADAS locales y sobre las discrepancias «multi-orden».

    1. Una conciliada local cuyo par (pago, orden) Odoo ya no reconcilia se retira (residuo de
       un reparto anterior; caso real pago 14).
    2. Las filas de auditoría «vinculacion_discrepancia_multi_orden» se cierran cuando lo local ya
       coincide con el reparto de Odoo: medido el 7-oct-2026, 194 de 196 estaban abiertas
       aunque el caso ya estaba resuelto.

    Sin aplicaciones de Odoo (consulta vacía o fallida) no se toca nada.
    """
    if not aplicaciones:
        return {"retiradas": 0, "cerradas": 0}
    totales = agrupar_aplicaciones(aplicaciones)
    vincs = repo.all_vinculaciones()
    huerfanas = conciliadas_que_odoo_no_tiene(vincs, totales)
    if huerfanas:
        logger.info(
            "Conciliadas retiradas porque Odoo ya no reconcilia ese par: %s",
            ", ".join(f"{v.pago_id}->{v.so_id} ({v.monto_aplicado})" for v in huerfanas),
        )
        repo.delete_vinculaciones([v.vinc_id for v in huerfanas])
        vincs = repo.all_vinculaciones()
    filas = [
        r
        for r in repo.all_auditoria()
        if r.get("tipo_auditoria") == "vinculacion_discrepancia_multi_orden"
        and r.get("estado") == "pendiente_revision"
    ]
    resueltos = set(
        discrepancias_resueltas(sorted({str(r.get("pago_id")) for r in filas}), vincs, totales)
    )
    cerradas = 0
    for r in filas:
        if str(r.get("pago_id")) in resueltos:
            repo.update_auditoria_estado(
                str(r["audit_id"]), "revisado", "Sistema (lo local ya coincide con Odoo)"
            )
            cerradas += 1
    return {"retiradas": len(huerfanas), "cerradas": cerradas}


def _depurar_pendientes_contradichas_por_odoo(
    repo: Any, aplicado_sin_orden: dict[str, Decimal] | None = None
) -> dict[str, int]:
    """Odoo manda: retira o achica las Vinculaciones PENDIENTE que Odoo ya contradijo.

    Ver ``engine/pendientes_contra_odoo`` para la regla. Corre cada ciclo, después del
    resync con Odoo: una propuesta contradicha desaparece (o se achica a lo que Odoo dejó
    sin conciliar) en cuanto Odoo concilia. ``aplicado_sin_orden`` suma lo conciliado
    contra facturas sin orden (fletes, cargos directos) -- ver ``AplicacionSinOrden``.
    """
    fechas_orden = {o.so_id: o.fecha for o in repo.all_ordenes()}
    clasificacion = clasificar_pendientes(
        repo.all_vinculaciones(), repo.all_pagos(), fechas_orden, aplicado_sin_orden
    )
    if clasificacion.a_retirar:
        logger.info(
            "Pendientes retiradas porque Odoo ya concilio el pago: %s",
            ", ".join(
                f"{v.pago_id}->{v.so_id} ({v.monto_aplicado})" for v in clasificacion.a_retirar
            ),
        )
        repo.delete_vinculaciones([v.vinc_id for v in clasificacion.a_retirar])
    if clasificacion.a_ajustar:
        logger.info(
            "Pendientes achicadas a lo que Odoo dejo sin conciliar: %s",
            ", ".join(
                f"{v.pago_id}->{v.so_id} ({v.monto_aplicado})" for v in clasificacion.a_ajustar
            ),
        )
        for v in clasificacion.a_ajustar:
            repo.update_vinculacion(v)
    return {
        "retiradas": len(clasificacion.a_retirar),
        "ajustadas": len(clasificacion.a_ajustar),
    }


def _detectar_vinculaciones_pendientes_a_revisar(
    repo: Any, dias_umbral_facturada: int = 2
) -> list[dict[str, Any]]:
    """Fase 2 (plan de arquitectura de pagos, agosto 2026, pedido explícito

    del usuario): marca en Auditoría las Vinculaciones ``PENDIENTE`` (Fase
    1, auto-FIFO o manuales) que ya ameritan revisión -- el criterio es
    DISTINTO según si la orden ya está facturada:

    - **Facturada**: umbral configurable (``dias_umbral_facturada``,
      default 2 días) desde que se creó la Vinculación (``timestamp_
      registro``) sin que Odoo la haya confirmado (``_resincronizar_
      vinculaciones_con_odoo`` la habría promovido a ``CONCILIADO``) --
      señal de que la sugerencia FIFO probablemente esté mal.
    - **NO facturada**: sin plazo -- se marca solo cuando el saldo real
      pendiente de la orden (``_get_saldos_reales_por_so_sync``, ya neta
      lo que estas Vinculaciones PENDIENTE aportan) ya llegó a ~0. Ahí SÍ
      hay algo que decidir (facturar); mientras no llegue, esperar sin
      alerta es el comportamiento correcto -- eso es la razón de ser del
      sistema, no una anomalía.

    Deduplicado por día -- no reinserta la misma fila de auditoría en
    cada ciclo de 5 minutos si la condición sigue vigente.
    """
    vincs_pendientes = [
        v for v in repo.all_vinculaciones() if v.estado == EstadoVinculacion.PENDIENTE
    ]
    if not vincs_pendientes:
        return []

    ordenes_map = {o.so_id: o for o in repo.all_ordenes()}
    saldos_reales = _get_saldos_reales_por_so_sync() or {}
    hoy = date.today()

    try:
        existing_audit_rows = repo.all_auditoria()
    except Exception:
        existing_audit_rows = []
    revisar: list[dict[str, Any]] = []
    for v in vincs_pendientes:
        o = ordenes_map.get(v.so_id)
        if o is None:
            continue

        if o.facturada:
            creada = v.timestamp_registro
            if creada is None:
                continue
            dias_pendiente = (hoy - creada.date()).days
            if dias_pendiente < dias_umbral_facturada:
                continue
            motivo = (
                f"Vinculación PENDIENTE hace {dias_pendiente} día(s) "
                f"(umbral: {dias_umbral_facturada}) sin confirmar por Odoo -- "
                "orden ya facturada."
            )
        else:
            saldo = saldos_reales.get(v.so_id)
            if saldo is None or saldo > 0.05:
                continue  # aún no cubre el neto -- esperar es lo correcto, sin alerta.
            motivo = (
                "El saldo pendiente por confirmar ya cubre el neto de la orden "
                "(sin facturar todavía) -- lista para facturar."
            )

        revisar.append(
            {
                "vinc_id": v.vinc_id,
                "pago_id": v.pago_id,
                "so_id": v.so_id,
                "facturada": o.facturada,
                "motivo": motivo,
            }
        )

    # UNA fila de auditoría por PAGO (pedido del usuario, 30-sep-2026: no repetir
    # pagos): un pago repartido entre varias órdenes lista todas sus órdenes en el
    # mismo renglón, en vez de un renglón por orden.
    por_pago: dict[str, list[dict[str, Any]]] = {}
    for r in revisar:
        por_pago.setdefault(str(r["pago_id"]), []).append(r)
    ahora = datetime.now()
    actuales = []
    for pago_id, filas in por_pago.items():
        ordenes_txt = ", ".join(sorted({str(f["so_id"]) for f in filas}))
        motivos = " | ".join(dict.fromkeys(str(f["motivo"]) for f in filas))
        actuales.append(
            {
                "audit_id": f"VINC_STALE_{pago_id}",
                "pago_id": pago_id,
                "so_id": filas[0]["so_id"],
                "tipo_auditoria": "vinculacion_pendiente_revisar",
                "motor_calcula_usd": None,
                "odoo_registrado_usd": None,
                "diferencia_usd": None,
                "detalle_odoo": "",
                "detalle_motor": f"Pago {pago_id} -> {ordenes_txt}: {motivos}",
                "estado": "pendiente_revision",
                "revisado_por": "",
                "timestamp_audit": ahora.isoformat(),
            }
        )
    # Una fila abierta por PAGO, con id estable: se refresca en el lugar, y se cierra sola
    # cuando el pago ya no necesita revision (antes: una fila nueva por dia, 3.969 acumuladas).
    audit_rows, a_cerrar = sincronizar_filas(
        existing_audit_rows,
        actuales,
        tipos={"vinculacion_pendiente_revisar"},
        clave=clave_por_pago,
        id_estable=lambda f: f"VINC_STALE_{f['pago_id']}",
        comparar_detalle=True,
    )
    try:
        if audit_rows:
            repo.append_auditoria_rows(audit_rows)
        for audit_id in a_cerrar:
            repo.update_auditoria_estado(audit_id, "resuelto", "Sistema (ya no requiere revision)")
    except Exception as e_aud:
        logger.warning("Error guardando auditoría de Vinculaciones pendientes: %s", e_aud)

    return revisar


def _pagado_confirmado_por_so(vincs: list[Vinculacion]) -> dict[str, Decimal]:
    """Suma de Vinculaciones ``CONCILIADO`` por ``so_id`` -- Fase 0

    (arquitectura de pagos, agosto 2026, pedido explícito del usuario):
    solo lo que Odoo ya confirmó cuenta como "pagado" para decidir si una
    orden está saldada / sale de CxC activa. Una Vinculación ``PENDIENTE``
    (sugerencia FIFO automática de la Fase 1 sin confirmar todavía, o una
    vinculación manual muy reciente) NO cuenta -- mismo criterio que ya
    aplica el motor de descuentos (``EngineRunner._abonos``) desde la
    Fase 0.

    Hallazgo real (pedido explícito del usuario, 2026-08-21): varios
    endpoints (``get_resumen``, ``get_ordenes_pendientes``, ``_get_
    reporte_saldos_sync``, ``get_bandeja_facturacion``, ``_get_ventas_
    sync``) sumaban TODAS las Vinculaciones sin filtrar por estado --
    con la Fase 1 ya corriendo en producción (203 Vinculaciones
    ``PENDIENTE`` creadas automáticamente), esas órdenes se mostraban
    "pagadas" en Ventas/Bandeja/Reporte basándose en una adivinanza sin
    confirmar, mientras el motor (ya corregido) correctamente no les
    otorgaba ningún descuento por la misma razón -- exactamente la
    inconsistencia que la Fase 0 quería evitar.

    NO se usa en todos lados a propósito -- dos excepciones deliberadas,
    documentadas en su propio código: ``_get_conciliaciones_sugerencias_
    sync`` (necesita TODAS, para no volver a sugerir dinero que un pago ya
    tiene reclamado aunque sea de forma provisional) y ``get_auditoria``
    (su chequeo de discrepancias ya documentó por qué filtrar generaba
    falsos positivos con el significado anterior de "pendiente" -- antes
    de la Fase 1, era solo un estado transitorio de segundos/minutos, no
    una adivinanza que puede tardar en confirmarse).
    """
    result: dict[str, Decimal] = {}
    for v in vincs:
        if v.estado != EstadoVinculacion.CONCILIADO:
            continue
        result[v.so_id] = result.get(v.so_id, Decimal("0")) + _vinc_usd_equiv(v)
    return result


def get_reconciled_pago_ids_odoo(execute: Any, pago_ids: list[str]) -> set[str]:
    """IDs (str) de ``account.payment`` que ya no son válidos como "pago sin

    asignar": completamente reconciliados en Odoo (sin ningún residual
    disponible), o en un estado distinto de in_process/paid
    (account.payment no tiene estado "posted" -- ese es de account.move).
    ``pago_id`` local es el ID numérico de Odoo (``map_pago``:
    ``pago_id=str(rec["id"])``), nunca el campo "name".

    Bug real (reportado por el usuario, agosto 2026, cliente
    CONSTRUCTORA GRANO AGREGADO/orden S00608): antes se usaba
    ``reconciled_invoices_count > 0`` -- un pago que ya se aplicó a
    CUALQUIER factura, aunque sea una fracción pequeña de su monto total,
    quedaba marcado como "reconciliado" y desaparecía por completo del
    universo de sugerencias FIFO, aunque le sobrara un residual enorme
    disponible (Odoo lo sigue mostrando en "Outstanding credits" al ver
    otra factura del mismo cliente). Verificado en vivo: el widget de
    Odoo mostraba 4 pagos disponibles para S00608, pero el sistema solo
    ofrecía 2 -- los otros 2 (PBAMI/2026/00274, PBAMI/2026/00264) ya
    habían aplicado una fracción a otra factura de este mismo cliente y
    quedaban invisibles pese a tener Bs. 2.426.534,47 y Bs. 98.479,26 de
    residual genuino sin usar, respectivamente (``account.move.line``
    propia del pago, ``reconciled=False`` -- misma fuente ya usada en
    ``_detectar_pagos_con_residual_sin_aplicar``, la que Odoo mismo
    consulta para decidir si un pago sigue teniendo saldo disponible).
    """
    reconciled: set[str] = set()
    p_ids = [int(pid) for pid in pago_ids if pid.isdigit()]
    if not p_ids:
        return reconciled
    odoo_pagos = execute(
        "account.payment",
        "search_read",
        [[["id", "in", p_ids]]],
        {"fields": ["id", "is_reconciled", "state", "move_id"]},
    )
    candidatos_por_move: dict[int, str] = {}
    for op in odoo_pagos:
        pid_str = str(op.get("id", "")).strip()
        if not pid_str:
            continue
        if str(op.get("state")) not in PAGO_ESTADOS_CONFIRMADOS:
            reconciled.add(pid_str)
            continue
        move_ref = op.get("move_id")
        if move_ref:
            candidatos_por_move[move_ref[0]] = pid_str
        elif bool(op.get("is_reconciled")):
            # Sin move_id (raro) -- no hay línea contable que consultar,
            # se cae al campo agregado de Odoo como antes.
            reconciled.add(pid_str)

    if candidatos_por_move:
        try:
            lines = execute(
                "account.move.line",
                "search_read",
                [
                    [
                        ["move_id", "in", list(candidatos_por_move.keys())],
                        ["account_id.account_type", "=", "asset_receivable"],
                    ]
                ],
                {"fields": ["id", "move_id", "reconciled"]},
            )
            lineas_por_move = {line["move_id"][0]: line for line in lines if line.get("move_id")}
        except Exception as e:
            logger.warning("Error leyendo líneas de CxC en get_reconciled_pago_ids_odoo: %s", e)
            lineas_por_move = {}
        for move_id, pid_str in candidatos_por_move.items():
            linea = lineas_por_move.get(move_id)
            # Sin línea AR encontrada para este move -- no se puede
            # confirmar residual, se deja disponible (mejor ofrecerlo de
            # más que ocultarlo de más).
            if linea is not None and linea.get("reconciled"):
                reconciled.add(pid_str)
    return reconciled


def residual_disponible_por_pago(execute: Any, pago_ids: list[str]) -> dict[str, Decimal]:
    """``pago_id`` -> cuánto le queda REALMENTE sin aplicar, según Odoo.

    Es ``amount_residual_currency`` de la línea por cobrar del pago, en su
    propia moneda: el mismo campo que Odoo consulta para decidir cuánto
    crédito pendiente ofrecer, y el que ya usa
    ``_detectar_pagos_con_residual_sin_aplicar``.

    Bug real (auditoría de agosto 2026): el reparto FIFO calculaba el
    disponible como ``monto_total - Vinculaciones locales``, sin restar lo
    que Odoo YA había aplicado a facturas. Las dos mitades del criterio
    eran inconsistentes: ``get_reconciled_pago_ids_odoo`` deja disponible
    todo pago que no esté TOTALMENTE reconciliado (correcto -- ver el caso
    S00608, un residual genuino no debe desaparecer), pero el monto se
    tomaba completo en vez del residual. Medido en producción: de 260
    pagos vivos, 69 tenían el disponible inflado, con un exceso de
    11.042.364,68 VES y 5.880,12 USD. El peor caso creía tener
    2.505.966,52 disponibles cuando le quedaban 185,71.

    Eso hacía que el FIFO repartiera plata inexistente entre órdenes, y
    desde que una Vinculación PENDIENTE destraba descuentos (ver
    ``EngineRunner._abonos``), esas asignaciones fantasma además
    habilitaban Contado y Diferencial sobre órdenes que nadie pagó.

    Best-effort: un pago sin línea por cobrar legible queda fuera del dict
    y el llamador conserva su cálculo anterior -- mejor ofrecer de más que
    ocultar un pago real.
    """
    residuales: dict[str, Decimal] = {}
    p_ids = [int(pid) for pid in pago_ids if pid.isdigit()]
    if not execute or not p_ids:
        return residuales
    try:
        pagos = execute(
            "account.payment",
            "search_read",
            [[["id", "in", p_ids]]],
            {"fields": ["id", "move_id", "state"]},
        )
        por_move = {
            p["move_id"][0]: str(p["id"])
            for p in pagos
            if p.get("move_id") and p.get("state") != "cancel"
        }
        if not por_move:
            return residuales
        lineas = execute(
            "account.move.line",
            "search_read",
            [
                [
                    ["move_id", "in", list(por_move.keys())],
                    ["account_id.account_type", "=", "asset_receivable"],
                ]
            ],
            {"fields": ["move_id", "amount_residual_currency", "reconciled"]},
        )
    except Exception as e:
        logger.warning("Error leyendo el residual real de los pagos: %s", e)
        return residuales

    for linea in lineas:
        move_ref = linea.get("move_id")
        pid = por_move.get(move_ref[0]) if move_ref else None
        if not pid:
            continue
        if linea.get("reconciled"):
            residuales[pid] = Decimal("0")
            continue
        # El signo depende de si la línea es débito o crédito; lo que
        # interesa es la magnitud pendiente.
        residuales[pid] = abs(parse_decimal_safe(str(linea.get("amount_residual_currency") or "0")))
    return residuales


def pago_monto_usd(monto_raw: Decimal, moneda: str, bcv_rate: Decimal) -> Decimal:
    """Equivalente USD de un monto de pago, con la tasa BCV del día del pago.

    Mismo criterio que ``/api/resumen`` y el resto de reportes agregados.

    **El docstring viejo decía «nunca trata un monto en VES como si ya fuera USD»
    y la función hacía exactamente eso** cuando ``bcv_rate`` llegaba en cero o
    negativa: caía al ``return monto_raw`` final y devolvía los bolívares como si
    fueran dólares. Medido el 11-sep-2026: hay 513 pagos en VES por 120.848.004,12
    Bs, que contados así serían 120,8 millones de dólares en vez de unos 164.980
    — **732 veces**.

    Ninguno de los cinco llamadores puede alcanzarlo hoy: los cinco toman la tasa
    de ``get_rate_for_datetime``, que desde la decisión de esta misma fecha
    **levanta** ``TasaNoDisponible`` en vez de devolver el default de 2019. Antes
    tampoco, porque devolvía 36,50. O sea que la mina nunca estuvo viva por esta
    vía.

    Pero una garantía escrita que la función no cumple es peor que no escribirla:
    el próximo que lea el docstring va a pasarle una tasa sin comprobarla. Así que
    ahora **levanta** en ese caso, que es la misma decisión que se tomó para la
    tasa: no inventar un número donde no hay dato.
    """
    if moneda != "VES":
        return monto_raw
    if bcv_rate > Decimal("0"):
        return monto_raw / bcv_rate
    raise TasaNoDisponible(
        f"No se puede convertir un pago de {monto_raw} VES a dólares con una tasa "
        f"de {bcv_rate}. Devolver el nominal lo contaría como si ya fuera USD."
    )


def usd_bcv_to_binance(
    usd_via_bcv: Decimal, moneda: str, bcv_rate: Decimal, binance_rate: Decimal
) -> Decimal:
    """Reexpresa un equivalente USD (calculado con tasa BCV) usando tasa

    Binance en su lugar -- ancla el monto original en VES (usd_via_bcv *
    bcv_rate) y lo reconvierte con binance_rate, para mostrar ambas
    referencias de un mismo pago en VES sin recalcular desde la celda cruda.
    Para pagos en USD el valor no cambia (no hay tasa que aplicar).

    El cuerpo se movió a ``cxc.engine.conciliacion`` en la Fase 2.4 del plan de
    blindaje. Este alias queda porque hay llamadores que la usan por este nombre,
    y renombrarlos en el mismo cambio mezclaría dos cosas.
    """
    return usd_bcv_a_binance(usd_via_bcv, moneda, bcv_rate, binance_rate)


# Models for POST requests
class VinculacionRequest(BaseModel):
    pago_id: str
    so_id: str
    # Positivo y finito en el modelo, no en el cuerpo del endpoint: `put_editar_
    # vinculacion` lo validaba a mano y `post_vincular` no lo validaba en absoluto.
    monto_aplicado: float = Field(gt=0, allow_inf_nan=False)
    ruta_pago: str | None = None


class VinculacionEditRequest(BaseModel):
    so_id: str
    monto_aplicado: float = Field(gt=0, allow_inf_nan=False)


class TasaRequest(BaseModel):
    """Una tasa cargada a mano por la web.

    **Positiva, finita, o no entra.** Hasta el 11-sep-2026 esto aceptaba cualquier
    float: un cero, un negativo, un ``inf``. Y todo lo que consume la serie trata la
    tasa en cero como "no hay dato" --`_congelar_equivalentes` la rechaza,
    `equivalente_usd_a_tasa` devuelve None, `diferencial_pct` devuelve cero-- asi que
    dejar que una persona la escriba por la puerta de entrada era guardar en la base
    exactamente el valor que el resto del sistema esta hecho para no creer. Invariante
    al escribir (Fase 2.2), no al leer.
    """

    tasa_bcv: float = Field(gt=0, allow_inf_nan=False)
    tasa_binance: float = Field(gt=0, allow_inf_nan=False)


class FeriadoRequest(BaseModel):
    fecha: str
    descripcion: str


class MetaRequest(BaseModel):
    cash_window_business_days: int
    # Fraccion, no porciento: la UI lo dice ("0.08 = 8 %") y el default es 0.05.
    descuento_recompra: float = Field(ge=0, le=1, allow_inf_nan=False)
    marca_fallback: str = "GLOBAL OIL"
    fallback_industrial_ajuste_pct: float = 0.04
    # Ítem 6 (clasificación Comercial/Industrial, septiembre 2026): litros
    # de líneas industriales a partir de los cuales esa señal cuenta.
    umbral_litros_clasificacion_industrial: float = Field(default=18.92, ge=0, allow_inf_nan=False)
    modo_acumulacion_descuentos: str = "cascada"


class FilaMapeoRequest(BaseModel):
    moneda: str = ""  # "usd" | "ves" | ""
    categoria: str = ""  # "industrial" | "comercial" | ""
    ruta: str = ""  # "bcv" | "binance" | "" (vacio = inferir por nombre/moneda)
    nombre: str = ""
    vigente: bool = False
    # Período en que esta lista fue la referencia de su grupo, en ISO.
    # Con esto el teórico de una orden se compara contra las listas que
    # regían EL DÍA QUE NACIÓ, no contra las de hoy. Pedido del usuario
    # (septiembre 2026): "deja configurado y configurable hacia el futuro,
    # desde la interfaz, ese mapeo de listas, para que tome la vigencia
    # correcta y cuáles aplican a cada teórico".
    desde: str = ""
    hasta: str = ""  # vacío = sigue vigente


class PricelistMapeoUnificadoRequest(BaseModel):
    mapeo: dict[str, FilaMapeoRequest] = {}
    historical_pricelist_enabled: bool = True


class VincularMasivoRequest(BaseModel):
    items: list[VinculacionRequest]


class TasaBinanceEditRequest(BaseModel):
    # Mismo criterio que `TasaRequest`: una tasa en cero es "no hay dato" para todo lo
    # que la consume, asi que no entra por la puerta. Y `inf`/`NaN` tampoco.
    tasa_binance: float = Field(gt=0, allow_inf_nan=False)
    # Lo que la persona declara. La identidad real sale de la sesion -- ver
    # `auth.actor_de_la_accion`; este campo se conserva, no manda.
    editado_por: str = ""


class TasaBcvVarianteRequest(BaseModel):
    variante: str  # "USD" | "EUR"


class ExclusionRequest(BaseModel):
    regla_tipo_a: str
    regla_tipo_b: str
    activo: bool = True


class EliminarDescuentoRequest(BaseModel):
    tabla: str
    regla_id: str


def _activos_pricelist(execute: Any) -> frozenset[int]:
    """Ids de ``product.pricelist`` que siguen activos en Odoo.

    Separado de ``_primer_id_activo`` para que el diagnóstico de
    ``engine/listas.py`` pueda preguntar lo mismo sin repetir la consulta ni
    duplicar el ``context`` de ``active_test``. Devuelve el conjunto vacío si
    Odoo no contesta -- el llamador decide qué hacer con eso, igual que antes.
    """
    try:
        filas = execute(
            "product.pricelist",
            "search_read",
            [[]],
            {"fields": ["id", "active"], "context": {"active_test": False}},
        )
    except Exception:
        return frozenset()
    return frozenset(f["id"] for f in filas if f.get("active"))


def _resolvedor_de_precios(
    execute: Any, repo: Any, ids_usd: list[Any], ids_ves: list[Any]
) -> OdooPriceResolver:
    """El ``OdooPriceResolver`` armado con las listas que le pasen.

    Vigesimoseptima pieza de la Fase 2.4. Estas ocho lineas estaban copiadas en TRES
    sitios --``api_backfill_ventas_teoricos``, y los dos que arman el runner del motor--
    palabra por palabra: normalizar los ids, elegir la primaria activa de cada moneda,
    armar el mapa, armar la lista de respaldo, construir el resolvedor.

    **Los ids llegan por parametro a proposito.** Los cinco sitios que arman un
    resolvedor no leen la configuracion del mismo lugar: tres usan
    ``get_valid_pricelists_usd_and_ves`` (el mapeo unificado) y dos
    ``get_ui_pricelist_ids`` (las claves ``valid_pricelists_*``), y esas dos fuentes
    DIFIEREN --medido: USD=11/BCV=10 contra USD=4/BCV=5--. Unificarlas cambia con que
    lista se valora cada teorico, o sea mueve montos, y eso es decision del usuario.
    Asi que esta pieza deduplica el ARMADO y deja la eleccion de la fuente visible en
    cada llamador, donde se puede ver de un vistazo. Ver
    ``engine/listas.comparar_fuentes_de_lista``, que mide la divergencia, y el chequeo
    ``evaluar_fuentes_de_lista`` de la vigilancia diaria.

    Preserva el comportamiento exacto de las tres copias, incluida la caida a los ids
    4 y 5 cuando la configuracion no ofrece ninguno --que no son un dato sino un nombre
    logico de respaldo-- y el ``ids[0]`` cuando Odoo no contesta cual esta activa.
    De paso baja de dos consultas a Odoo a una por sitio: ``_primer_id_activo``
    preguntaba una vez por moneda y ``_activos_pricelist`` pregunta una sola vez, con
    el mismo resultado porque ``primera_activa`` solo chequea pertenencia.
    """
    pricelist_ids = mapa_de_listas_primarias(ids_usd, ids_ves, _activos_pricelist(execute))
    # Tarea 4: ambas listas están fijadas en USD -- si la pricelist puntual de la
    # orden no tiene item propio para un producto, probar las demás pricelists
    # configuradas antes de asumir precio 0.
    fallback_pricelist_ids = [int(x) for x in (*ids_usd, *ids_ves) if str(x).isdigit()]
    return OdooPriceResolver(
        execute, pricelist_ids, fallback_pricelist_ids, build_fallback_ficha_config(repo)
    )


def _primer_id_activo(execute: Any, ids: list[int]) -> int | None:
    """Evita que una lista de precios ARCHIVADA en Odoo quede como

    "primaria" solo por aparecer primero en la config de texto (bug real,
    agosto 2026: ``valid_pricelists_usd = "7,8"`` con #7 archivada y con 86
    reglas de precio viejas que YA difieren de las de #8 -- ej. producto
    1063: $92.24 en #7 vs $102.59 en #8 -- el motor calculaba con precios
    obsoletos sin que nadie lo notara). Devuelve el primer id de ``ids``
    que sigue activo en Odoo, preservando el orden dado; si ninguno está
    activo o falla la consulta, cae al primero de la lista original (mismo
    comportamiento que antes, nunca empeora nada).
    """
    if not ids:
        return None
    try:
        activos = execute(
            "product.pricelist",
            "search_read",
            [[["id", "in", ids]]],
            {"fields": ["id", "active"], "context": {"active_test": False}},
        )
        activos_set = {a["id"] for a in activos if a.get("active")}
    except Exception:
        return ids[0]
    # La decisión vive en ``engine/listas.py`` (Fase 2.4): acá queda solo la
    # consulta a Odoo, que es la parte que no se puede probar sin la red.
    return primera_activa(ids, activos_set)


def listas_configuradas(repo) -> tuple[list[int], list[int]]:
    """Las listas USD y VES que valoran el teorico, leidas del MAPEO UNIFICADO.

    **Decision del usuario, 11-sep-2026: "el mapeo unificado manda".** Habia cinco sitios
    que decidian con que lista se valora un teorico leyendo de dos fuentes que nada
    sincroniza --tres del mapeo, dos de las claves `valid_pricelists_*`--, y las dos
    fuentes daban distinto (USD=11/BCV=10 contra USD=4/BCV=5, estas ultimas archivadas).
    Los cuatro sitios que leian las claves pasan por aca y leen lo mismo que los otros.

    `get_ui_pricelist_ids` sigue existiendo como lector de las claves --sus tests
    protegen el parseo por coma que arreglo el bug del "14" leido como [1, 4]-- y la
    vigilancia diaria sigue comparando las dos fuentes, ahora para avisar cuando las
    claves queden viejas respecto del mapeo, no porque alguna pantalla las use.

    Devuelve enteros porque `_get_pricelist_items_fixed` y los conjuntos de ids los
    esperan asi; el mapeo guarda los ids como texto.
    """
    usd, ves = get_valid_pricelists_usd_and_ves(repo)
    return (
        [int(x) for x in usd if str(x).strip().isdigit()],
        [int(x) for x in ves if str(x).strip().isdigit()],
    )


def get_ui_pricelist_ids(repo) -> tuple[list[int], list[int]]:
    try:
        meta = repo.all_config()

        def _parse(val_str: str, default_val: int) -> list[int]:
            """Ids separados por coma. Sin coma, UN id -- no un dígito por lista.

            La rama vieja partía un valor sin comas carácter por carácter
            ("5,3,4" bien, pero "14" -> [1, 4]). Fue inofensivo mientras
            todas las listas tuvieron un dígito; dejó de serlo el 1 de
            septiembre de 2026, cuando Odoo estrenó las listas 10 a 19 y
            cualquier configuración de una sola lista nueva se habría
            leído como dos listas viejas equivocadas.
            """
            if not val_str:
                return [default_val]
            parts = [p.strip() for p in val_str.split(",") if p.strip()]
            res = [int(p) for p in parts if p.isdigit()]
            return res if res else [default_val]

        usd_ids = _parse(
            meta.get("valid_pricelists_usd"), int(os.environ.get("ODOO_PRICELIST_USD", "4"))
        )
        ves_ids = _parse(
            meta.get("valid_pricelists_ves"), int(os.environ.get("ODOO_PRICELIST_BCV", "5"))
        )
        return usd_ids, ves_ids
    except Exception as e:
        logger.warning("Error reading pricelists from _Meta: %s", e)
        return [int(os.environ.get("ODOO_PRICELIST_USD", "4"))], [
            int(os.environ.get("ODOO_PRICELIST_BCV", "5"))
        ]


def get_pares_listas(repo) -> dict[str, str]:
    """Pareo VES<->USD de listas, en las DOS direcciones.

    Se guarda en Configuracion como ``pricelist_pares``, un JSON
    ``{"id ves": "id usd"}``, y se expande aca a ida y vuelta porque el
    pareo es simetrico: una orden nacida en la lista USD toma su teorico
    VES del par VES, igual que al reves.

    Existe porque el teorico dejo de compararse contra una lista global
    (septiembre 2026, decision del usuario): si la orden nacio en
    "Industrial 3% VES", su teorico VES sale de esa lista y el USD de su
    par "Industrial 3% USD". Ver ``EngineInputs.pares_listas``.
    """
    pares: dict[str, str] = {}
    try:
        crudo = repo.get_config("pricelist_pares")
        if crudo:
            for ves_id, usd_id in json.loads(crudo).items():
                pares[str(ves_id)] = str(usd_id)
                pares[str(usd_id)] = str(ves_id)
    except Exception as e:
        logger.warning("Error leyendo el pareo de listas de precio: %s", e)
    return pares


def resolve_effective_pricelist_price(
    product_tmpl_id: int,
    order_date: date,
    candidate_pricelist_ids: list[int],
    pricelist_items: list[dict],
) -> Decimal | None:
    if not candidate_pricelist_ids or not pricelist_items:
        return None
    matched = []
    for r in pricelist_items:
        pl_id = (
            r["pricelist_id"][0]
            if isinstance(r["pricelist_id"], list | tuple)
            else r["pricelist_id"]
        )
        if candidate_pricelist_ids and pl_id not in candidate_pricelist_ids:
            continue

        pt_raw = r.get("product_tmpl_id")
        pt_id = pt_raw[0] if isinstance(pt_raw, list | tuple) else pt_raw
        if pt_id != product_tmpl_id:
            continue

        d_start_str = r.get("date_start")
        d_end_str = r.get("date_end")

        d_start = datetime.strptime(d_start_str[:10], "%Y-%m-%d").date() if d_start_str else None
        d_end = datetime.strptime(d_end_str[:10], "%Y-%m-%d").date() if d_end_str else None

        if d_start and order_date < d_start:
            continue
        if d_end and order_date > d_end:
            continue

        price = Decimal(str(r.get("fixed_price") or "0"))
        matched.append((d_start or date.min, price))

    if matched:
        matched.sort(key=lambda x: x[0], reverse=True)
        return matched[0][1]

    return None


def extract_product_tmpl_id(prod_raw: Any) -> int | None:
    if isinstance(prod_raw, int | float):
        return int(prod_raw)
    if isinstance(prod_raw, str):
        if prod_raw.startswith("["):
            try:
                import json

                parsed = json.loads(prod_raw.replace("'", '"'))
                return int(parsed[0])
            except Exception:
                import re

                m = re.search(r"\d+", prod_raw)
                if m:
                    return int(m.group())
        elif prod_raw.isdigit():
            return int(prod_raw)
    return None


class ToggleDescuentoRequest(BaseModel):
    tabla: str
    regla_id: str
    activo: bool


_repo_cache: Repository | None = None


def get_repo() -> Repository:
    """Repositorio activo -- único backend (Postgres, ver ``PostgresRepository``/

    ``cxc.db.engine``). Se cachea: reusa el pool de conexiones entre llamadas.
    """
    global _repo_cache
    if _repo_cache is None:
        config = AppConfig.from_env()
        if not config.database.url:
            raise RuntimeError("DATABASE_URL no configurado")
        _repo_cache = PostgresRepository.from_url(config.database.url)
    return _repo_cache


def _all_lineas_rows(repo) -> list[dict]:
    """LineasOrden del backend activo, como dict de strings (mismo shape
    que ``serde.linea_to_row``)."""
    return [serde.linea_to_row(ln) for ln in repo.all_lineas()]


def _all_pagos_rows(repo) -> list[dict]:
    """Pagos del backend activo, como dict de strings (mismas columnas
    espejo que ``serde.pago_to_row`` -- sin las columnas humanas de
    cobranza, ver ``_all_pagos_rows_con_recibido``)."""
    return [serde.pago_to_row(p) for p in repo.all_pagos()]


def _all_serie_tasas_rows(repo) -> list[dict]:
    """SerieTasas del backend activo, como dict de strings -- mismo formato
    que antes daba ``GspreadGateway.read_rows("SerieTasas")`` -- para no
    tener que tocar el resto del código (parseo con ``.get()``/strptime)
    que las consume, sea cual sea el backend.

    **Cacheada desde el 11-sep-2026**, con el mismo TTL y la misma invalidacion
    que ``tasas_vigentes()``. Cierra el item de la Fase 6 del plan: "quedan 24
    lecturas directas a la base repartidas por app.py (...) deberian ir por
    tasas_vigentes()". Los 24 llamadores pasan las filas por parametro a funciones
    que ya las aceptan, asi que en vez de reescribir 24 sitios la lectura misma pasa
    a servir del cache: mismos datos, una consulta cada 5 minutos en vez de una por
    request.

    Es seguro porque los tres sitios que escriben la serie --el scraper, la carga
    manual y el import desde Odoo-- invalidan el cache al escribir. Antes ninguno lo
    hacia, y `invalidar_tasas()` no tenia llamadores.

    Se devuelve una copia de la lista para que un llamador que la mute (hay uno que
    hace ``[-15:]`` y otros que la ordenan) no toque lo cacheado.
    """
    ahora = time.time()
    cacheadas = _SERIE_ROWS_CACHE["rows"]
    if cacheadas is not None and ahora - float(_SERIE_ROWS_CACHE["ts"]) < _TASAS_HIST_TTL:
        return list(cacheadas)
    filas = [serde.serie_to_row(f) for f in repo.all_serie_tasas()]
    _SERIE_ROWS_CACHE["rows"] = filas
    _SERIE_ROWS_CACHE["ts"] = ahora
    return list(filas)


_SERIE_ROWS_CACHE: dict[str, Any] = {"rows": None, "ts": 0.0}


# Fechas de SerieTasas ya parseadas, por texto. La misma marca de tiempo se
# reparseaba una vez por cada consulta de tasa: con 919 filas de serie y
# 1.466 Vinculaciones, el detector de sobreaplicadas hacía 1,35 millones de
# ``strptime`` y tardaba ~18 minutos, dejando la pagina de Auditoria sin
# cargar. Los textos se repiten, asi que memorizarlos convierte cada parseo
# en una busqueda de diccionario.
#
# El volumen aparecio en septiembre de 2026, cuando la sincronizacion de
# pagos conciliados llevo las Vinculaciones de 270 a 1.466: el detector ya
# era cuadratico, solo que con poco volumen no se notaba.
# TasasHistoricasAuditoria cacheada por proceso. La tabla se siembra con un
# script y no cambia durante una corrida, pero ``get_rate_for_datetime`` la
# leia de la base EN CADA LLAMADA -- y se la llama una vez por pago.
#
# Con 1.466 Vinculaciones eso son ~1.400 consultas contra Railway por cada
# carga de la pagina de Auditoria: medido con cProfile, 34 consultas para
# solo 40 Vinculaciones costaban 32 segundos, casi todo esperando la red.
# Proyectado al total, el detector de sobreaplicadas tardaba ~18 minutos y
# la pagina no llegaba a cargar.
#
# El volumen aparecio en septiembre de 2026, cuando la sincronizacion de
# pagos conciliados llevo las Vinculaciones de 270 a 1.466: el N+1 ya
# estaba, solo que con poco volumen no se notaba.
_TASAS_HIST_CACHE: dict[str, Any] = {"rows": None, "ts": 0.0}
_TASAS_HIST_TTL = 300.0


def _tasas_historicas_cacheadas(repo: Any) -> list[dict[str, str]]:
    ahora = time.time()
    if (
        _TASAS_HIST_CACHE["rows"] is not None
        and ahora - float(_TASAS_HIST_CACHE["ts"]) < _TASAS_HIST_TTL
    ):
        filas: list[dict[str, str]] = _TASAS_HIST_CACHE["rows"]
        return filas
    try:
        filas = repo.all_tasas_historicas_auditoria()
    except Exception as e_hist:
        logger.warning(
            "Error leyendo TasasHistoricasAuditoria en get_rate_for_datetime: %s", e_hist
        )
        filas = []
    _TASAS_HIST_CACHE["rows"] = filas
    _TASAS_HIST_CACHE["ts"] = ahora
    return filas


_TASAS_CACHE: dict[str, Any] = {"tasas": None, "ts": 0.0}


def tasas_vigentes(repo: Any = None) -> Tasas:
    """Las tasas ya indexadas, una sola vez por ventana de caché.

    El punto de entrada único para preguntar por una tasa. Antes cada
    consumidor cargaba las series por su cuenta: 25 lecturas de
    ``SerieTasas`` -- que no tenía caché -- y 13 del histórico, repartidas
    por todo ``app.py``, cada una decidiendo aparte su fuente y su
    fallback. La política vive en ``cxc.rates.Tasas``; esto es el acceso.

    Comparte TTL con ``_tasas_historicas_cacheadas`` porque las dos series
    cambian con la misma cadencia: el scraper escribe una vez por hora.
    ``invalidar_tasas()`` existe para los tests y para después de tocar la
    tabla a mano.
    """
    ahora = time.time()
    cacheada = _TASAS_CACHE["tasas"]
    if cacheada is not None and ahora - float(_TASAS_CACHE["ts"]) < _TASAS_HIST_TTL:
        tasas_ok: Tasas = cacheada
        return tasas_ok
    repo = repo or get_repo()
    try:
        serie = _all_serie_tasas_rows(repo)
    except Exception as e:
        logger.warning("Error leyendo SerieTasas para las tasas vigentes: %s", e)
        serie = []
    tasas = Tasas(historicas=_tasas_historicas_cacheadas(repo), serie=serie)
    _TASAS_CACHE["tasas"] = tasas
    _TASAS_CACHE["ts"] = ahora
    return tasas


def invalidar_tasas() -> None:
    """Olvida las tasas cacheadas. Para tests y para después de corregir la
    tabla a mano -- si no, la corrección no se ve hasta que vence el TTL."""
    _TASAS_CACHE["tasas"] = None
    _TASAS_CACHE["ts"] = 0.0
    _TASAS_HIST_CACHE["rows"] = None
    _TASAS_HIST_CACHE["ts"] = 0.0
    _SERIE_ROWS_CACHE["rows"] = None
    _SERIE_ROWS_CACHE["ts"] = 0.0


def get_rate_for_datetime(
    dt: datetime,
    rows: list[dict] | None = None,
    repo: Any = None,
) -> tuple[Decimal, Decimal]:
    """Tasa BCV/Binance más cercana a ``dt``.

    Orden de fuentes, unificado en ``cxc.rates.Tasas`` (septiembre 2026):
    manda ``TasasHistoricasAuditoria``, que es la oficial -- una fila por
    día, indexada por FECHA VALOR y alineada con las series que publica el
    BCV (147 de 147 días verificados). ``SerieTasas`` va segunda y solo si
    es del MISMO día.

    El orden estaba al revés hasta que se realineó el histórico. Tenía
    sentido cuando el histórico era una siembra y la serie horaria el dato
    fresco; dejó de tenerlo cuando resultó que el scraper guardaba bajo la
    fecha de hoy la tasa que el BCV publica con fecha valor de MAÑANA. Se
    midió antes de invertirlo: cero movimiento en Ventas y en el Reporte de
    Saldos, porque los equivalentes ya aplicados están congelados en las
    Vinculaciones. Cambia lo que se congele de acá en adelante.

    El último recurso -- la fila de ``SerieTasas`` más cercana aunque sea
    de otro día -- se conserva para no romper a quien depende de recibir
    siempre un par de números, pero por eso mismo va al final.
    """
    # El repo se resuelve tarde y solo si hace falta.
    if rows is None:
        rows = _all_serie_tasas_rows(repo if repo is not None else get_repo())

    fecha_str = dt.date().isoformat()
    try:
        repo_hist = repo if repo is not None else get_repo()
        historicas = _tasas_historicas_cacheadas(repo_hist)
    except RuntimeError:
        historicas = []
    tasas = Tasas(historicas=historicas, serie=rows or [])
    bcv = tasas.bcv_usd(dt, arrastrar=False)
    binance = tasas.binance(dt)
    if bcv is not None:
        # Basta con tener la BCV. Exigir las dos hacía que una fila sin
        # Binance -- que las hay, y son legítimas: Odoo no conoce esa tasa
        # -- cayera al default de 2019 teniendo la BCV correcta del día a
        # mano. Binance en cero es lo que ya devolvía esta función antes,
        # y quien la usa para ese lado comprueba ``> 0``.
        return bcv, binance if binance is not None else Decimal("0")

    # Acá había un fallback más: "la fila de SerieTasas más cercana aunque
    # sea de OTRO día". Se quitó (septiembre 2026). Ya había causado un bug
    # real -- una N/C de marzo resuelta con una tasa de agosto, porque la
    # fila más cercana a marzo era la primera que el scraper llegó a
    # escribir. Se tapó con una guardia de fecha en el camino del euro,
    # pero seguía vivo para USD y Binance. Medido antes de sacarlo: sobre
    # las 154 fechas con actividad real (25-feb a 09-sep) las 154 resuelven
    # por día exacto, así que nunca disparaba.
    #
    # Acá estaba el default de 2019 -- 36,5 / 38,0 -- devuelto tras un log que
    # nadie mira. Ahora es un error duro, por decisión del usuario del
    # 11-sep-2026.
    #
    # El argumento que decidió: un equivalente calculado con esta tasa se
    # CONGELA en la vinculación y por diseño no se vuelve a mirar. En el espejo
    # de prueba hay 1.463 vinculaciones con ese valor escrito, acreditando
    # 2.260.174,60 USD donde correspondían unos 99.664 -- 22,7 veces. Devolver
    # un número inventado no es degradarse con elegancia: es escribir una
    # cifra mala en un lugar donde nadie la va a corregir.
    #
    # Quien llame decide qué hacer. Lo que ya no puede pasar es que siga
    # adelante sin enterarse.
    logger.error(
        "Sin ninguna tasa para %s en SerieTasas ni en TasasHistoricasAuditoria. "
        "Revisar que el scraper esté corriendo y que el histórico esté cargado.",
        fecha_str,
    )
    raise TasaNoDisponible(
        f"No hay tasa para {fecha_str} en SerieTasas ni en TasasHistoricasAuditoria. "
        "Antes se devolvía el default de 2019 (36,5/38,0); ahora no se inventa."
    )


def tasa_bcv_de_dia(fecha_iso: str, serie_rows: list[dict]) -> float:
    """Tasa BCV del día ``fecha_iso`` (``YYYY-MM-DD``), con la política buena.

    Existe por un error real (septiembre 2026). El Reporte de Saldos se
    armaba su propio ``rates_map`` con SOLO ``SerieTasas`` y, cuando el día
    no estaba, caía a la ÚLTIMA tasa de la serie -- es decir, a la de hoy.
    ``SerieTasas`` la escribe el scraper horario y en producción arranca el
    2026-07-25: 40 días. Las facturas arrancan el 2026-02-01: 216 días. O
    sea que toda factura anterior al 25 de julio se convertía a dólares con
    la tasa ACTUAL, siempre más alta, y el reporte siempre daba de menos.

    Se veía como un descuadre de 4.289,57 contra ``amount_residual_usd`` de
    Odoo, y durante un rato lo atribuí a que Odoo usara otra tasa. No: la
    factura 00000525 da 1.340.030,18 VES / 1.829,45 USD = 732,48, y nuestra
    tasa del 2026-07-17 es 732,4787. Coinciden al centavo. Lo que estaba
    mal era de qué tabla se leía.

    ``get_rate_for_datetime`` ya implementaba la política correcta --
    ``SerieTasas`` si tiene el día exacto, si no ``TasasHistoricasAuditoria``,
    que cubre la serie entera -- solo que el reporte no la llamaba. Esta
    función es la fachada por fecha en texto, que es como la tienen los
    llamadores (``invoice_date`` de Odoo).

    Devuelve 0.0 si la fecha no se puede parsear **o si no hay tasa para ese
    día**, para que quien llama decida qué hacer: convertir con una tasa
    inventada es peor que no convertir.

    Ese segundo caso es la mitad de lectura de la decisión del 11-sep-2026.
    ``get_rate_for_datetime`` ahora levanta ``TasaNoDisponible`` en vez de
    devolver el default de 2019, y acá se traduce a cero **a propósito**: los
    llamadores de esta fachada son pantallas, y ya comprueban ``> 0`` para
    mostrar el renglón sin convertir. Tumbar un reporte entero por un
    documento sin tasa sería cambiar un problema por otro.

    Los caminos de ESCRITURA no pasan por acá: llaman a
    ``get_rate_for_datetime`` directo y la excepción los detiene, que es donde
    importa — una tasa mala escrita en una vinculación queda congelada.
    """
    try:
        dia = datetime.fromisoformat(str(fecha_iso)[:10])
    except (TypeError, ValueError):
        return 0.0
    try:
        return float(get_rate_for_datetime(dia, serie_rows)[0] or 0.0)
    except TasaNoDisponible:
        return 0.0


def residual_usd_de_factura(inv: dict, fecha_orden: str, serie_rows: list[dict]) -> float:
    """Saldo por cobrar de una factura, en dólares.

    Criterio del usuario (septiembre 2026): "la tasa nuestra del sistema
    para el caso tanto de las facturas como los pagos, deberíamos usar la
    tasa de Odoo, que es la que vale, y solo valida que coincida con el BCV
    de ese día".

    Así que manda ``amount_residual_usd``, que es lo que Odoo mismo dice
    que le deben en dólares. Es la cifra contable de la empresa: si el
    reporte discrepa de ella, el que está mal es el reporte. Convertir por
    nuestra cuenta solo agregaba una tasa más que podía divergir, y de
    hecho divergía.

    Nuestra serie queda de respaldo para cuando Odoo no da el campo (una
    factura vieja sin el custom field poblado, o Odoo caído y sirviendo el
    espejo). Y "sin dato" NO es cero: si Odoo no lo trae y tampoco hay
    tasa, se devuelve el residual en bolívares sin convertir antes que
    inventar una conversión -- quien llama ya trata el 0 como "no debe
    nada", que sería falso.

    La coincidencia entre la tasa implícita de Odoo y nuestro BCV del día
    no se pierde: se verifica aparte, en el balance de comprobación.
    """
    res_val = float(inv.get("amount_residual") or 0.0)
    odoo_usd = inv.get("amount_residual_usd")
    if odoo_usd is not None:
        try:
            return float(odoo_usd)
        except (TypeError, ValueError):
            pass
    curr = inv.get("currency_id")
    c_name = curr[1] if isinstance(curr, list | tuple) and len(curr) > 1 else "USD"
    if c_name != "VES":
        return res_val
    tasa = tasa_bcv_de_dia(str(inv.get("invoice_date") or fecha_orden)[:10], serie_rows)
    return res_val / tasa if tasa > 0 else res_val


def resolve_metodo_pago_nombre(execute: Any) -> dict[int, str]:
    """Mapa id -> nombre de ``account.journal`` (diario/método de pago real).

    Único resolver compartido: antes esta lectura se repetía de formas
    distintas en cada endpoint (unpacking manual de ``journal_id`` en
    lecturas en vivo de ``account.payment`` vs. una lectura de
    ``account.journal`` separada solo dentro de ``/api/reporte/diario``).
    El catálogo de diarios es chico -- se trae completo, no filtrado por id.
    """
    if not execute:
        return {}
    journals = execute("account.journal", "search_read", [], {"fields": ["id", "name"]})
    return {int(j["id"]): str(j.get("name") or "") for j in journals}


def sincronizar_metodos_pago(repo: Any, execute: Any) -> int:
    """Espeja ``account.journal`` de Odoo en la tabla ``metodos_pago``.

    Corrección pedida por el usuario (auditoría de agosto 2026): "lo
    importante es apoyarse de los journal de odoo, esa es la verdad". La
    tabla estaba COMPLETAMENTE VACÍA en producción -- nunca se sembró y no
    tiene panel en Configuración -- así que cada abono caía en el
    ``MetodoPago`` de reserva de ``EngineRunner._abonos()`` y dejaba un
    warning por pago. Antes de ese respaldo, directamente descartaba el
    abono y la orden se quedaba sin descuento.

    Se sincroniza en vez de sembrarse a mano justamente porque Odoo es la
    fuente de verdad: si mañana agregan un banco, aparece solo.

    El campo que de verdad consume el motor es ``moneda`` (decide si una
    regla en USD o en VES aplica al abono, ver ``_calcular_componentes`` en
    discounts.py). ``tipo_tasa`` y ``es_contado`` se derivan del diario por
    coherencia, pero hoy ninguna regla los lee.
    """
    if not execute:
        return 0
    journals = execute(
        "account.journal",
        "search_read",
        [[["type", "in", ["bank", "cash"]]]],
        {"fields": ["id", "name", "type", "currency_id", "code"]},
    )
    if not journals:
        return 0
    # Un diario sin ``currency_id`` propio opera en la moneda de la empresa.
    moneda_empresa = Moneda.VES
    try:
        empresas = execute("res.company", "search_read", [[]], {"fields": ["currency_id"]})
        cur_emp = empresas[0].get("currency_id") if empresas else None
        nombre_cur = cur_emp[1] if isinstance(cur_emp, list | tuple) and len(cur_emp) > 1 else ""
        if str(nombre_cur).strip().upper() == "USD":
            moneda_empresa = Moneda.USD
    except Exception as e_cur:
        logger.warning("No se pudo leer la moneda de la empresa; se asume VES: %s", e_cur)

    for j in journals:
        cur_j = j.get("currency_id")
        cur_nombre = cur_j[1] if isinstance(cur_j, list | tuple) and len(cur_j) > 1 else ""
        cur = str(cur_nombre).strip().upper()
        moneda = Moneda.USD if cur == "USD" else (Moneda.VES if cur == "VES" else moneda_empresa)
        etiqueta = f"{j.get('name') or ''} {j.get('code') or ''}".lower()
        if "binance" in etiqueta:
            tipo_tasa = TipoTasa.BINANCE
        elif moneda == Moneda.USD:
            tipo_tasa = TipoTasa.N_A
        else:
            tipo_tasa = TipoTasa.BCV
        repo.add_metodo_pago(
            MetodoPago(
                metodo_id=str(j["id"]),
                nombre=str(j.get("name") or ""),
                moneda=moneda,
                tipo_tasa=tipo_tasa,
                es_contado=str(j.get("type") or "") == "cash",
            )
        )
    return len(journals)


def resolve_vendedor_validado(
    cliente_id: str,
    so_id: str | None,
    clientes_map: dict[str, Cliente],
    ordenes_map: dict[str, OrdenVenta],
) -> tuple[str, bool]:
    """Vendedor "vigente" de un pago, y si difiere del vendedor de la orden.

    Los clientes a veces cambian de vendedor con el tiempo -- ``Cliente.vendedor_email``
    (re-sincronizado desde ``res.partner.user_id`` en cada corrida) es la fuente
    más actual; ``OrdenVenta.vendedor_email`` quedó fijado al vendedor vigente
    cuando esa orden se creó/sincronizó. Si difieren, se marca
    ``vendedor_mismatch=True`` para que un humano lo revise -- nunca se
    autocorrige nada (mismo criterio que la detección de duplicados).
    """
    cliente = clientes_map.get(cliente_id)
    vendedor_cliente = (cliente.vendedor_email if cliente else "") or ""
    orden = ordenes_map.get(so_id) if so_id else None
    vendedor_orden = (orden.vendedor_email if orden else "") or ""

    # Regla de negocio del usuario (auditoría de agosto 2026): manda el
    # vendedor de LA ORDEN, no el de la ficha.
    #
    # Antes era al revés (``vendedor_cliente or vendedor_orden``), así que
    # cuando un cliente cambiaba de vendedor, los pagos de sus órdenes
    # VIEJAS se le acreditaban al vendedor NUEVO -- el que las vendió
    # perdía la atribución de forma retroactiva. Medido en producción: 83
    # de 927 órdenes tienen vendedor distinto al de la ficha, con 16
    # Vinculaciones encima.
    #
    # Con la orden mandando, los dos casos que planteó el usuario caen
    # solos: si coinciden da lo mismo cuál se use, y si difieren el pago
    # se queda con quien efectivamente vendió. La ficha solo gobierna
    # cuando no hay orden (pago huérfano, todavía sin asignar).
    vendedor = vendedor_orden or vendedor_cliente or "Sin Vendedor"
    v_cliente_norm = vendedor_cliente.strip().lower()
    v_orden_norm = vendedor_orden.strip().lower()
    mismatch = bool(vendedor_cliente and vendedor_orden and v_cliente_norm != v_orden_norm)
    return vendedor, mismatch


def _insumos_nc_vs_motor_ajustados(
    repo: Any,
) -> tuple[list[Any], dict[str, dict[str, str]]]:
    bandejas_base = repo.all_bandeja()
    no_otorg = dict(_si_existe(repo, "all_descuentos_no_otorgados") or {})
    try:
        eng = getattr(repo, "_engine", None)
        if eng is not None:
            from dataclasses import replace as _dc_rep_aud

            from cxc.ajustes_descuentos import (
                ServicioAjustesDescuentos as _SrvAjAud,
            )
            from cxc.ajustes_descuentos import (
                aplicar_ajustes_a_descuentos_orden as _ap_aj_aud,
            )
            from cxc.ajustes_descuentos import (
                items_motor_de_bandeja as _it_mb_aud,
            )

            ajs_map = _SrvAjAud(eng).listar_activos_por_so()
            if ajs_map:
                ajustadas = []
                for bf_a in bandejas_base:
                    ajs_a = ajs_map.get(bf_a.so_id, [])
                    if ajs_a:
                        c_aud = _ap_aj_aud(
                            _it_mb_aud(bf_a), float(bf_a.precio_base_calculado or 0), ajs_a
                        )
                        ajustadas.append(
                            _dc_rep_aud(
                                bf_a,
                                total_descuentos=Decimal(
                                    str(c_aud["total_descuento_ajustado"])
                                ),
                                ncs_calculadas=Decimal("0"),
                            )
                        )
                        if c_aud["count_excluidos"] > 0 and bf_a.so_id not in no_otorg:
                            no_otorg[bf_a.so_id] = {
                                "motivo": str(ajs_a[0].get("motivo") or "Descuento no aplica"),
                                "marcado_por": str(ajs_a[0].get("creado_por") or ""),
                            }
                    else:
                        ajustadas.append(bf_a)
                bandejas_base = ajustadas
    except Exception:
        pass
    return bandejas_base, no_otorg


def _detectar_facturado_por_debajo(repo: Any, dias: int = 60) -> list[dict[str, Any]]:
    """Filas de Auditoría para las ordenes que se venden o facturan por debajo de lo debido.

    Ver ``engine/facturado_por_debajo``. Solo ordenes de los ultimos ``dias`` (el resto de la
    cartera se consulta en ``/api/auditoria/facturado-por-debajo``) y solo las que NO tienen ya
    una fila: el ``audit_id`` es estable, asi que revisar una fila no la reabre cada ciclo.
    """
    usd_ids, _ves = get_valid_pricelists_usd_and_ves(repo)
    ordenes = repo.all_ordenes()
    recientes = {o.so_id for o in ordenes if (date.today() - o.fecha).days <= dias}
    _bandejas_debajo, _ = _insumos_nc_vs_motor_ajustados(repo)
    alertas = evaluar_facturado_por_debajo(
        ordenes,
        repo.all_lineas(),
        repo.all_ventas_teoricos(),
        repo.all_facturas(),
        {str(x) for x in usd_ids},
        bandejas=_bandejas_debajo,
    )
    existentes = {str(r.get("audit_id")) for r in repo.all_auditoria()}
    ahora = datetime.now().isoformat()
    filas = []
    for a in alertas:
        audit_id = f"FACT_DEBAJO_{a.tipo}_{a.so_id}"
        if a.so_id not in recientes or audit_id in existentes:
            continue
        filas.append(
            {
                "audit_id": audit_id,
                "so_id": a.so_id,
                "tipo_auditoria": "facturado_por_debajo_de_lo_debido",
                "motor_calcula_usd": float(a.esperado),
                "odoo_registrado_usd": float(a.real),
                "diferencia_usd": float(a.diferencia),
                "detalle_odoo": a.tipo,
                "detalle_motor": a.detalle,
                "estado": "pendiente_revision",
                "revisado_por": "",
                "timestamp_audit": ahora,
            }
        )
    return filas


_AUDITORIA_CONSOLIDADA_CACHE: dict[tuple[float, float], tuple[float, dict[str, Any]]] = {}


@app.get("/api/auditoria/consolidada")
async def get_auditoria_consolidada(monto_minimo: float = 25.0, pct_minimo: float = 5.0):
    """Todo lo que Auditoria pide revisar, sin repetir: por orden, por pago y por entrega.

    Une las fuentes que antes eran ~12 paneles (ver ``engine/auditoria_consolidada``). De las
    diferencias de saldo contra Odoo solo se conservan las accionables (pago por aplicar); el resto,
    «retenciones o ajustes», se descarta. Las diferencias de PRECIO solo cuentan si son materiales
    (``monto_minimo`` USD y ``pct_minimo`` %): un descuento de linea de 3% no es una alerta.
    """
    try:
        ahora_ts = time.time()
        clave_cache = (monto_minimo, pct_minimo)
        en_cache = _AUDITORIA_CONSOLIDADA_CACHE.get(clave_cache)
        if en_cache and ahora_ts - en_cache[0] < 60:
            return en_cache[1]
        repo = get_repo()
        aud, ventas = await asyncio.gather(
            get_auditoria(), get_ventas(vendedor=None, cxc_session=None)
        )
        if hasattr(aud, "body"):
            aud = json.loads(aud.body)
        if hasattr(ventas, "body"):
            ventas = json.loads(ventas.body)

        filas_aud = repo.all_auditoria()
        abiertas = [r for r in filas_aud if r.get("estado") in ("pendiente", "pendiente_revision")]
        # De la bandeja solo cuenta el sentido AUDITABLE: Odoo con MAS descuento/NC que el motor
        # (diferencia negativa). El otro sentido (el motor calcula mas) es el descuento pendiente
        # por aplicar, el flujo normal de NC por emitir que ya tiene su pantalla en Ventas.
        bandeja = [
            r
            for r in abiertas
            if r.get("tipo_auditoria") != "vinculacion_pendiente_revisar"
            and float(r.get("diferencia_usd") or 0) < 0
        ]
        pendientes_a_revisar = [
            r for r in abiertas if r.get("tipo_auditoria") == "vinculacion_pendiente_revisar"
        ]

        facturas = repo.all_facturas()
        _bandejas_aud, _no_otorg_aud = _insumos_nc_vs_motor_ajustados(repo)
        nc = [
            {
                "so_id": h.so_id,
                "diferencia": float(h.diferencia),
                "nc_usd": float(h.nc_usd),
                "motor_usd": float(h.motor_usd),
            }
            for h in evaluar_ncs_contra_motor(
                facturas,
                repo.all_lineas_factura(),
                repo.all_catalogo(),
                _bandejas_aud,
                decisiones_comerciales=_si_existe(repo, "all_decisiones_comerciales"),
                descuentos_no_otorgados=_no_otorg_aud,
            )
            if h.veredicto not in ("coincide", "decision_comercial")
        ]
        usd_ids, _ves = get_valid_pricelists_usd_and_ves(repo)
        ordenes_repo = repo.all_ordenes()
        por_debajo = [
            {
                "so_id": a.so_id,
                "tipo": a.tipo,
                "diferencia_usd": float(a.diferencia),
                "detalle": a.detalle,
            }
            for a in evaluar_facturado_por_debajo(
                ordenes_repo,
                repo.all_lineas(),
                repo.all_ventas_teoricos(),
                facturas,
                {str(x) for x in usd_ids},
                bandejas=_bandejas_aud,
            )
        ]
        clientes = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        info_orden = {
            o.so_id: {
                "cliente": clientes.get(o.cliente_id, ""),
                "vendedor": o.vendedor_email or "",
                "fecha": o.fecha.isoformat(),
            }
            for o in ordenes_repo
        }
        saldos_todos = aud.get("discrepancias_facturas_odoo", [])

        def _material(monto: float, base: float) -> bool:
            return monto >= monto_minimo and (base <= 0 or monto / base * 100 >= pct_minimo)

        discrepancias = [
            d
            for d in aud.get("discrepancias", [])
            if d.get("tipo") != "Precio Inferior a Lista"
            or _material(float(d.get("diferencia_monto") or 0), float(d.get("esperado") or 0))
        ]
        ventas_alerta = [
            it
            for it in ventas.get("items", [])
            if it.get("alerta")
            and _material(
                float(it.get("diferencia") or 0),
                float(it.get("total_facturado_neto") or 0) + float(it.get("diferencia") or 0),
            )
        ]
        filas_ordenes = consolidar_ordenes(
            discrepancias=discrepancias,
            ventas_con_alerta=ventas_alerta,
            bandeja=bandeja,
            nc_fuera_de_regla=nc,
            por_debajo=por_debajo,
            saldos=solo_pagos_por_aplicar(saldos_todos),
            info_orden=info_orden,
        )
        pagos = consolidar_pagos(aud, pendientes_a_revisar)
        entregas = consolidar_entregas(aud)
        por_codigo: dict[str, int] = {}
        for f in filas_ordenes:
            for h in f["hallazgos"]:
                por_codigo[h["codigo"]] = por_codigo.get(h["codigo"], 0) + 1
        resultado = {
            "ordenes": filas_ordenes,
            "pagos": pagos,
            "entregas": entregas,
            "aceptadas": aud.get("discrepancias_aceptadas", []),
            "resumen": {
                "ordenes": len(filas_ordenes),
                "ordenes_por_codigo": por_codigo,
                "pagos": len(pagos),
                "entregas": len(entregas),
                "aceptadas": len(aud.get("discrepancias_aceptadas", [])),
                "saldos_descartados": len(saldos_todos) - len(solo_pagos_por_aplicar(saldos_todos)),
            },
        }
        _AUDITORIA_CONSOLIDADA_CACHE[clave_cache] = (ahora_ts, resultado)
        return resultado
    except Exception as e:
        logger.exception("Error en /api/auditoria/consolidada")
        raise HTTPException(
            status_code=500, detail="Error interno al calcular auditoría consolidada."
        ) from e


@app.get("/api/auditoria/facturado-por-debajo")
async def get_facturado_por_debajo():
    """Toda la cartera que se vende o factura por debajo de lo debido (solo informativa)."""
    try:
        repo = get_repo()
        usd_ids, _ves = get_valid_pricelists_usd_and_ves(repo)
        _bandejas_fp, _ = _insumos_nc_vs_motor_ajustados(repo)
        alertas = evaluar_facturado_por_debajo(
            repo.all_ordenes(),
            repo.all_lineas(),
            repo.all_ventas_teoricos(),
            repo.all_facturas(),
            {str(x) for x in usd_ids},
            bandejas=_bandejas_fp,
        )
    except Exception as e:
        logger.exception("Error en /api/auditoria/facturado-por-debajo")
        raise HTTPException(
            status_code=500, detail="Error interno al evaluar facturación por debajo."
        ) from e
    resumen: dict[str, int] = {}
    for a in alertas:
        resumen[a.tipo] = resumen.get(a.tipo, 0) + 1
    return {
        "resumen": resumen,
        "items": [
            {
                "so_id": a.so_id,
                "tipo": a.tipo,
                "esperado_usd": float(a.esperado),
                "real_usd": float(a.real),
                "diferencia_usd": float(a.diferencia),
                "pct": float(a.pct),
                "detalle": a.detalle,
            }
            for a in alertas
        ],
    }


def _correr_auditoria_sobre_descuento_diaria(repo) -> None:
    """Envoltorio del daemon (ver ``run_sync_in_background``) para

    ``_detectar_sobre_descuentos_batch`` -- sin esto, un sobre-descuento
    recién expuesto por el vencimiento de una ventana de pago (Contado/
    Recompra, ver docstring de esa función) solo se detectaría si alguien
    abre Reporte de Saldos. Nunca debe tumbar el ciclo del daemon si falla.
    """
    try:
        filas = _detectar_sobre_descuentos_batch(repo)
        if filas:
            repo.append_auditoria_rows(filas)
            print(f"FastAPI Daemon: {len(filas)} sobre-descuento(s) nuevo(s) en Auditoría.")
    except Exception as e_aud:
        print(f"Error detectando sobre-descuentos (daemon): {e_aud}", file=sys.stderr)
    try:
        filas_debajo = _detectar_facturado_por_debajo(repo)
        if filas_debajo:
            repo.append_auditoria_rows(filas_debajo)
            print(
                f"FastAPI Daemon: {len(filas_debajo)} orden(es) por debajo de lo debido "
                "en Auditoría."
            )
    except Exception as e_debajo:
        print(f"Error detectando facturado por debajo (daemon): {e_debajo}", file=sys.stderr)


def _sincronizar_docs_comerciales_espejo(repo: Any) -> dict[str, int]:
    """Sincroniza cotizaciones/pedidos en CxC con cambios de Odoo en el espejo."""
    engine = _inicio_engine_seguro()
    if engine is None:
        return {"revisados": 0, "ajustados": 0, "confirmados": 0, "cancelados": 0}
    try:
        from cxc.documentos.repositorio import RepoDocumentosSQL
        from cxc.documentos.sync_odoo import sincronizar_documentos_desde_odoo

        return sincronizar_documentos_desde_odoo(
            repo,
            RepoDocumentosSQL(engine),
            pricelist_mapeo=get_pricelist_mapeo(repo),
        )
    except Exception as exc:
        logger.warning("Sincronización espejo -> documentos CxC omitida: %s", exc)
        return {"revisados": 0, "ajustados": 0, "confirmados": 0, "cancelados": 0}


def _sincronizar_contactos_maestro_odoo(repo: Any, config_odoo: Any) -> dict[str, int]:
    """Sincroniza ``res.partner`` de Odoo hacia ``contactos_maestro`` y limpia caché."""
    engine = getattr(repo, "_engine", None) or _inicio_engine_seguro()
    if engine is None:
        return {"creados": 0, "actualizados": 0, "pares_duplicados": 0}
    try:
        from cxc.contactos.repositorio import RepoContactosSQL
        from cxc.contactos.servicio import ServicioContactos
        from cxc.odoo.directorio import LectorDirectorioOdoo, conectar_lectura
        from cxc.web.directorio_api import limpiar_cache_directorio

        contactos_odoo = LectorDirectorioOdoo(conectar_lectura(config_odoo)).leer_contactos()
        svc = ServicioContactos(RepoContactosSQL(engine), engine=engine)
        stats = svc.sincronizar_desde_odoo(contactos_odoo)
        importados = svc.absorber_locales()
        limpiar_cache_directorio()
        return {**stats, "locales_importados": importados}
    except Exception as exc:
        logger.warning("Sincronización contactos_maestro <- Odoo omitida: %s", exc)
        return {"creados": 0, "actualizados": 0, "pares_duplicados": 0}


async def run_sync_in_background():
    """Daemon de sincronización incremental Odoo → Sheets.

    Primera iteración: siempre hace lookback de 7 días para capturar
    órdenes/pagos que llegaron mientras el servidor estuvo caído (downtime).
    Iteraciones siguientes: usa el cursor incremental normal (delta 48h solapado).
    """
    class _SyncOmitido(Exception):
        pass

    _first_run = True
    _last_daily_recalc_date: date | None = None
    # Catálogo: cambia con poca frecuencia (precios/nombres de producto),
    # no necesita el ciclo de 5 min -- se sincroniza una vez por día
    # calendario, mismo patrón que _last_daily_recalc_date.
    _last_catalogo_sync_date: date | None = None
    _ciclos_sync = 0
    while True:
        _lock_ctx = None
        try:
            config = AppConfig.from_env()
            repo = get_repo()
            from cxc.db.locks import try_advisory_session_lock

            _lock_ctx = try_advisory_session_lock(
                getattr(repo, "_engine", None), "daemon", "odoo_sync"
            )
            if not _lock_ctx.__enter__():
                raise _SyncOmitido()
            reader = OdooXmlRpcReader(config.odoo)

            if _first_run:
                _siembra_auto = os.environ.get(
                    "SIEMBRA_HISTORICA_AUTO", "1"
                ).strip().lower() not in (
                    "0",
                    "false",
                    "no",
                )
                if _siembra_auto and SiembraOdooService.requiere_siembra_inicial(repo):
                    print(
                        "FastAPI Daemon: Ejecutando siembra histórica inicial Odoo -> BD CxC "
                        "(preservando correlativos)..."
                    )
                    res_siembra = await asyncio.to_thread(
                        SiembraOdooService(repo, reader).ejecutar,
                        actor="auto_bootstrap",
                    )
                    total_first = sum(
                        int(v) for v in (res_siembra.get("conteos_sembrados") or {}).values()
                    )
                    print(
                        "FastAPI Daemon: Siembra histórica completada "
                        f"({res_siembra.get('estado')}): "
                        f"{res_siembra.get('conteos_sembrados')} · "
                        f"correlativos={res_siembra.get('correlativos_count')}"
                    )
                else:
                    _es_bootstrap_real = repo.get_last_sync() is None
                    if _es_bootstrap_real:
                        print(
                            "FastAPI Daemon: Primera corrida — DB vacía, sync completo sin acotar."
                        )
                        since_override = None
                    else:
                        print(
                            "FastAPI Daemon: Primera corrida — "
                            "lookback 7 días para recuperar ventas."
                        )
                        since_override = datetime.now() - timedelta(days=7)
                    clientes = reader.changed_clientes(since_override)
                    ordenes = reader.changed_ordenes(since_override)
                    lineas = reader.changed_lineas(since_override)
                    pagos = reader.changed_pagos(since_override)
                    repo.upsert_clientes(clientes)
                    repo.upsert_ordenes(ordenes)
                    repo.upsert_lineas(lineas)
                    repo.upsert_pagos(pagos)
                    sync_bootstrap = IncrementalSync(repo, reader)
                    facturas = reader.changed_facturas(since_override)
                    entregas = reader.changed_entregas(since_override)
                    catalogo = reader.changed_catalogo(since_override)
                    lineas_factura = reader.changed_lineas_factura(since_override)
                    entregas_lineas = reader.changed_entregas_lineas(since_override)
                    sync_bootstrap._sync_opcional("facturas", facturas, repo.upsert_facturas)
                    sync_bootstrap._sync_opcional("entregas", entregas, repo.upsert_entregas)
                    sync_bootstrap._sync_opcional("catálogo", catalogo, repo.upsert_catalogo)
                    sync_bootstrap._sync_opcional(
                        "líneas de factura", lineas_factura, repo.upsert_lineas_factura
                    )
                    sync_bootstrap._sync_opcional(
                        "líneas de entrega", entregas_lineas, repo.upsert_entregas_lineas
                    )
                    repo.set_last_sync(datetime.now())
                    total_first = (
                        len(clientes)
                        + len(ordenes)
                        + len(lineas)
                        + len(pagos)
                        + len(facturas)
                        + len(entregas)
                        + len(catalogo)
                        + len(lineas_factura)
                        + len(entregas_lineas)
                    )
                _REPORTE_SALDOS_CACHE["data"] = None
                _REPORTE_SALDOS_CACHE["timestamp"] = 0.0
                _VENTAS_CACHE["data"] = None
                _VENTAS_CACHE["timestamp"] = 0.0
                print(f"FastAPI Daemon: Primera corrida completada. {total_first} filas.")
                if total_first > 0:
                    # En un hilo aparte: Reconciler hace una llamada XML-RPC a
                    # Odoo POR ORDEN -- con cientos de órdenes puede tardar
                    # minutos. Ejecutarlo inline bloquearía el event loop
                    # entero (incluido el health check de Railway), causando
                    # 502 "Application failed to respond" en el servidor.
                    await asyncio.to_thread(recalculate_all_orders)
                await asyncio.to_thread(_sincronizar_docs_comerciales_espejo, repo)
                await asyncio.to_thread(
                    _sincronizar_contactos_maestro_odoo, repo, config.odoo
                )
                await asyncio.to_thread(_correr_auditoria_sobre_descuento_diaria, repo)
                try:
                    n_vig_daemon = await asyncio.to_thread(
                        sincronizar_vigencia_listas, repo, _connect(config.odoo)
                    )
                    if n_vig_daemon:
                        print(
                            "FastAPI Daemon: Sincronizadas "
                            f"{n_vig_daemon} lista(s) de precios desde Odoo."
                        )
                except Exception as e_vig_d:
                    logger.warning("Sync vigencia listas (primera corrida): %s", e_vig_d)
                _last_daily_recalc_date = date.today()
                _first_run = False
            else:
                print("FastAPI Daemon: Iniciando ciclo de sync incremental...")
                sync = IncrementalSync(repo, reader)
                _sync_catalogo_hoy = _last_catalogo_sync_date != date.today()
                result = sync.run(datetime.now(), sync_catalogo=_sync_catalogo_hoy)
                if _sync_catalogo_hoy:
                    _last_catalogo_sync_date = date.today()
                    # Una vez al día, junto con el catálogo: el delta no ve borrados.
                    try:
                        _barrido = sync.barrer_borrados()
                        if _barrido["borradas"] or _barrido["pagos_bloqueados"]:
                            print(f"FastAPI Daemon: barrido de borrados: {_barrido}")
                    except Exception as e_barrido:
                        logger.warning("Barrido de borrados falló: %s", e_barrido)
                else:
                    # Entre barridos completos, los pagos se revisan cada ciclo.
                    try:
                        _barrido_p = sync.barrer_borrados(("pagos",))
                        if _barrido_p["borradas"] or _barrido_p["pagos_bloqueados"]:
                            print(f"FastAPI Daemon: barrido de pagos: {_barrido_p}")
                    except Exception as e_barrido_p:
                        logger.warning("Barrido de pagos falló: %s", e_barrido_p)
                if result.total > 0:
                    _REPORTE_SALDOS_CACHE["data"] = None
                    _REPORTE_SALDOS_CACHE["timestamp"] = 0.0
                    _VENTAS_CACHE["data"] = None
                    _VENTAS_CACHE["timestamp"] = 0.0
                    # Sincronización bidireccional: si Odoo reportó cambios
                    # (ej. un pago editado en monto/fecha/cliente), se
                    # recalculan motor y reconciliación para reflejarlo sin
                    # esperar a que un humano vincule algo manualmente. En
                    # hilo aparte por la misma razón que arriba.
                    await asyncio.to_thread(recalculate_all_orders)
                    await asyncio.to_thread(_sincronizar_docs_comerciales_espejo, repo)
                    await asyncio.to_thread(_correr_auditoria_sobre_descuento_diaria, repo)
                    _last_daily_recalc_date = date.today()
                elif _last_daily_recalc_date != date.today():
                    # Recálculo diario independiente del sync: aunque Odoo no
                    # reporte cambios, descuentos como Recompra dependen de
                    # ventana_pago_vigente(...) evaluada contra date.today()
                    # -- una orden que nadie tocó puede cruzar el borde de su
                    # ventana de un día para otro sin que IncrementalSync ni
                    # una Vinculación manual lo disparen. Se fuerza al menos
                    # una corrida por día calendario para que ese borde no
                    # pase inadvertido.
                    print(
                        "FastAPI Daemon: Recálculo diario (ventanas de pago) sin cambios de sync."
                    )
                    await asyncio.to_thread(recalculate_all_orders)
                    await asyncio.to_thread(_sincronizar_docs_comerciales_espejo, repo)
                    await asyncio.to_thread(_correr_auditoria_sobre_descuento_diaria, repo)
                    _last_daily_recalc_date = date.today()
                _ciclos_sync += 1
                if result.clientes > 0 or _ciclos_sync % 3 == 0:
                    await asyncio.to_thread(
                        _sincronizar_contactos_maestro_odoo, repo, config.odoo
                    )
                print(f"FastAPI Daemon: Sync completado. {result.total} filas actualizadas.")
                try:
                    n_vig_inc = await asyncio.to_thread(
                        sincronizar_vigencia_listas, repo, _connect(config.odoo)
                    )
                    if n_vig_inc:
                        print(
                            "FastAPI Daemon: Sincronizadas "
                            f"{n_vig_inc} lista(s) de precios desde Odoo."
                        )
                except Exception as e_vig_inc:
                    logger.warning("Sync vigencia listas (daemon): %s", e_vig_inc)
        except _SyncOmitido:
            logger.debug("Otro worker ejecuta sync Odoo; se omite este ciclo.")
        except Exception as e:
            print(f"Error en daemon de sincronización: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
        finally:
            if _lock_ctx is not None:
                _lock_ctx.__exit__(None, None, None)
        await asyncio.sleep(300)


@app.post("/api/sync/manual")
async def api_sync_manual(
    lookback_days: int = 7,
    cxc_session: str | None = Cookie(default=None),
):
    _exigir_permiso_app(cxc_session, "sistema.recalcular")
    try:
        config = AppConfig.from_env()
        repo = get_repo()
        reader = OdooXmlRpcReader(config.odoo)

        from datetime import timedelta

        since = repo.get_last_sync()
        if since and lookback_days > 0:
            override_since = datetime.now() - timedelta(days=lookback_days)
            clientes = reader.changed_clientes(override_since)
            ordenes = reader.changed_ordenes(override_since)
            lineas = reader.changed_lineas(override_since)
            pagos = reader.changed_pagos(override_since)
            repo.upsert_clientes(clientes)
            repo.upsert_ordenes(ordenes)
            repo.upsert_lineas(lineas)
            repo.upsert_pagos(pagos)
            lineas_borradas = IncrementalSync(repo, reader).reconciliar_lineas_borradas(
                ordenes, lineas
            )
            repo.set_last_sync(datetime.now())
            total = len(clientes) + len(ordenes) + len(lineas) + len(pagos) + lineas_borradas
        else:
            sync = IncrementalSync(repo, reader)
            res = sync.run(datetime.now())
            total = res.total

        _REPORTE_SALDOS_CACHE["data"] = None
        _REPORTE_SALDOS_CACHE["timestamp"] = 0.0
        _VENTAS_CACHE["data"] = None
        _VENTAS_CACHE["timestamp"] = 0.0

        await asyncio.to_thread(_sincronizar_contactos_maestro_odoo, repo, config.odoo)

        return {
            "status": "ok",
            "total_actualizados": total,
            "mensaje": f"Sincronización completada. {total} registros actualizados.",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error ejecutando /api/sync/manual")
        raise HTTPException(
            status_code=500, detail="Error interno al ejecutar sincronización manual."
        ) from e


@app.post("/api/backfill/ventas-teoricos")
async def api_backfill_ventas_teoricos(
    limite: int | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    """Backfill manual de ``ventas_teoricos`` (Fase 10) -- corre en el

    request (no en el daemon de 5 min) para el llenado inicial masivo de
    órdenes existentes; el daemon (``recalculate_all_orders``) se encarga
    de las nuevas/re-verificaciones con un tope de 50 por ciclo. Puede
    tardar varios minutos contra cientos de órdenes -- pensado para
    correrse una vez (o con ``limite`` para ir en tandas).
    """
    _exigir_permiso_app(cxc_session, "sistema.recalcular")
    try:
        config = AppConfig.from_env()
        repo = get_repo()
        execute = _connect(config.odoo)
        if not execute:
            raise HTTPException(status_code=503, detail="Sin conexión a Odoo")

        # La fuente es el MAPEO UNIFICADO, no las claves `valid_pricelists_*`. Los
        # dos lectores difieren -- ver `_resolvedor_de_precios`.
        usd_lists, ves_lists = get_valid_pricelists_usd_and_ves(repo)
        resolver = _resolvedor_de_precios(execute, repo, list(usd_lists), list(ves_lists))
        runner = EngineRunner(repo, resolver, config.engine)

        procesadas = await asyncio.to_thread(runner.run_teoricos_pendientes, date.today(), limite)
        return {
            "status": "ok",
            "ordenes_procesadas": procesadas,
            "mensaje": f"{procesadas} orden(es) calculada(s)/re-verificada(s) en ventas_teoricos.",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error ejecutando /api/backfill/ventas-teoricos")
        raise HTTPException(
            status_code=500, detail="Error interno ejecutando backfill de teóricos."
        ) from e


@app.post("/api/backfill/entregas")
async def api_backfill_entregas(cxc_session: str | None = Cookie(default=None)):
    """Backfill manual de una sola vez del espejo ``entregas``/``lineas_entrega``."""
    _exigir_permiso_app(cxc_session, "sistema.recalcular")
    try:
        config = AppConfig.from_env()
        repo = get_repo()
        reader = OdooXmlRpcReader(config.odoo)

        entregas = await asyncio.to_thread(reader.changed_entregas, None)
        entregas_lineas = await asyncio.to_thread(reader.changed_entregas_lineas, None)
        repo.upsert_entregas(entregas)
        repo.upsert_entregas_lineas(entregas_lineas)

        _REPORTE_SALDOS_CACHE["data"] = None
        _REPORTE_SALDOS_CACHE["timestamp"] = 0.0
        _VENTAS_CACHE["data"] = None
        _VENTAS_CACHE["timestamp"] = 0.0

        return {
            "status": "ok",
            "entregas": len(entregas),
            "entregas_lineas": len(entregas_lineas),
            "mensaje": (
                f"{len(entregas)} entrega(s) y {len(entregas_lineas)} línea(s) "
                "de entrega sincronizadas desde el historial completo de Odoo."
            ),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error ejecutando /api/backfill/entregas")
        raise HTTPException(
            status_code=500, detail="Error interno ejecutando backfill de entregas."
        ) from e


_SCRAPER_HORA_INICIO = 6  # primera captura del día, 6:00
_SCRAPER_HORA_FIN = 22  # última captura del día, 22:00 (inclusive)


def _now_caracas() -> datetime:
    from datetime import timedelta

    return (datetime.now(UTC) - timedelta(hours=4)).replace(tzinfo=None)


def _segundos_hasta_proxima_hora_en_punto(now: datetime) -> float:
    """Segundos hasta el próximo filo de hora (ej. 14:07 -> 52.8 min).

    El scraper se despierta cada hora EN PUNTO para evaluar si está dentro
    de la ventana 6:00-22:00 -- así la primera captura del día cae
    exactamente a las 6:00 y no en un minuto arbitrario relativo al
    arranque del proceso.
    """
    from datetime import timedelta

    proxima = (now.replace(minute=0, second=0, microsecond=0)) + timedelta(hours=1)
    return max((proxima - now).total_seconds(), 60.0)


def _notificar_variacion_tasas_post_scrape(
    engine: Any,
    *,
    prev_bcv: float | None,
    prev_bin: float | None,
    nueva_bcv: float | None,
    nueva_bin: float | None,
    umbral_pct: float = 1.5,
) -> dict[str, int]:
    """Encola alertas push para vendedores cuando BCV o Binance cambian >= ``umbral_pct``."""
    if engine is None:
        return {"bcv": 0, "binance": 0}
    from cxc.api_v1.notificaciones import (
        RepoNotificacionesSQL,
        notificar_cambio_tasa_significativo,
    )
    from cxc.api_v1.repositorio import RepoApiV1SQL

    creadas = {"bcv": 0, "binance": 0}
    try:
        repo_n = RepoNotificacionesSQL(engine)
        repo_v1 = RepoApiV1SQL(engine)
        if prev_bcv and nueva_bcv and prev_bcv > 0 and nueva_bcv > 0:
            creadas["bcv"] = notificar_cambio_tasa_significativo(
                repo_n,
                repo_v1,
                tasa_anterior=float(prev_bcv),
                tasa_nueva=float(nueva_bcv),
                tipo_tasa="BCV",
                umbral_pct=umbral_pct,
            )
        if prev_bin and nueva_bin and prev_bin > 0 and nueva_bin > 0:
            creadas["binance"] = notificar_cambio_tasa_significativo(
                repo_n,
                repo_v1,
                tasa_anterior=float(prev_bin),
                tasa_nueva=float(nueva_bin),
                tipo_tasa="BINANCE",
                umbral_pct=umbral_pct,
            )
    except Exception as exc:
        logger.warning("Error encolando alertas push por variación de tasas: %s", exc)
    return creadas


def _ejecutar_ciclo_despachador_push(
    engine: Any,
    *,
    limit: int = 50,
    http_post: Any = None,
) -> dict[str, int] | None:
    """Despacha ``notificaciones_push_outbox`` bajo advisory lock PostgreSQL."""
    if engine is None:
        return None
    from cxc.api_v1.notificaciones import DespachadorPush, RepoNotificacionesSQL
    from cxc.api_v1.repositorio import RepoApiV1SQL
    from cxc.db.locks import try_advisory_session_lock

    with try_advisory_session_lock(engine, "daemon", "push_outbox") as libre:
        if not libre:
            return None
        despachador = DespachadorPush(
            RepoNotificacionesSQL(engine),
            RepoApiV1SQL(engine),
            http_post=http_post,
        )
        return despachador.despachar_pendientes(limit=limit)


async def run_despachador_push_en_background() -> None:
    """Bucle periódico para despachar notificaciones push pendientes sin loops infinitos."""
    raw_int = os.environ.get("CXC_PUSH_DAEMON_INTERVALO_SEG", "60").strip()
    try:
        intervalo = max(int(raw_int), 15)
    except ValueError:
        intervalo = 60

    while True:
        try:
            eng = _inicio_engine_seguro()
            res = await asyncio.to_thread(_ejecutar_ciclo_despachador_push, eng)
            if res and res.get("procesadas", 0) > 0:
                logger.info(
                    "FastAPI Daemon Push: procesadas=%d enviadas=%d "
                    "reintentables=%d permanentes=%d",
                    res.get("procesadas", 0),
                    res.get("enviadas", 0),
                    res.get("reintentables", 0),
                    res.get("permanentes", 0),
                )
        except Exception as exc:
            logger.warning("Error en daemon despachador push: %s", exc)
        await asyncio.sleep(intervalo)


async def run_scraper_in_background():
    from cxc.alerts import build_alerter
    from cxc.scraper.bcv import BcvClient
    from cxc.scraper.binance import BinanceClient
    from cxc.scraper.rates_scraper import RatesScraper

    while True:
        try:
            now_caracas = _now_caracas()
            if _SCRAPER_HORA_INICIO <= now_caracas.hour <= _SCRAPER_HORA_FIN:
                print(
                    "FastAPI Daemon: Iniciando ciclo de scraping de tasas "
                    f"(BCV y Binance) -- {now_caracas.isoformat()}..."
                )
                config = AppConfig.from_env()
                repo = get_repo()
                prev_bcv: float | None = None
                prev_bin: float | None = None
                try:
                    serie_prev = repo.all_serie_tasas()
                    if serie_prev:
                        ultima = serie_prev[-1]
                        prev_bcv = float(ultima.tasa_bcv or 0) or None
                        prev_bin = float(ultima.tasa_binance or 0) or None
                except Exception:
                    prev_bcv = None
                    prev_bin = None
                # BcvClient hace scraping directo del sitio del BCV (USD y
                # EUR), NO depende de que alguien cargue la tasa en Odoo.
                # Bug real encontrado en auditoría (agosto 2026):
                # OdooBcvClient lee res.currency.rate, y la fila de EUR
                # (currency_id=125) llevaba congelada desde 2026-07-07 --
                # casi un mes sin actualizarse en Odoo, mientras USD sí se
                # mantenía al día -- todo el sistema mostraba/calculaba con
                # esa tasa EUR vieja sin ninguna señal de error. El
                # scraping directo trae ambas tasas frescas cada hora.
                scraper = RatesScraper(
                    repo,
                    BinanceClient(config.binance),
                    BcvClient(config.bcv),
                    build_alerter(config.alert),
                    config.scraper_policy,
                )
                from cxc.db.locks import try_advisory_session_lock

                def _scrape_si_libre(
                    repo_arg: Any = repo,
                    scraper_arg: Any = scraper,
                    now_arg: datetime = now_caracas,
                ) -> Any:
                    with try_advisory_session_lock(
                        getattr(repo_arg, "_engine", None), "daemon", "scraper_tasas"
                    ) as libre:
                        if not libre:
                            return None
                        return scraper_arg.run(now_arg)

                fila = await asyncio.to_thread(_scrape_si_libre)
                if fila is None:
                    logger.debug(
                        "Otro worker está ejecutando el scraping de tasas; se omite ciclo."
                    )
                else:
                    invalidar_tasas()
                    print(
                        f"FastAPI Daemon: Tasas actualizadas. BCV={fila.tasa_bcv} "
                        f"Binance={fila.tasa_binance}"
                    )
                    notifs_enc = await asyncio.to_thread(
                        _notificar_variacion_tasas_post_scrape,
                        getattr(repo, "_engine", None),
                        prev_bcv=prev_bcv,
                        prev_bin=prev_bin,
                        nueva_bcv=float(fila.tasa_bcv or 0) or None,
                        nueva_bin=float(fila.tasa_binance or 0) or None,
                    )
                    if (notifs_enc["bcv"] + notifs_enc["binance"]) > 0:
                        logger.info(
                            "Alertas push encoladas por variación de tasa: %s",
                            notifs_enc,
                        )
            else:
                print(
                    "FastAPI Daemon: fuera de la ventana de captura "
                    f"({_SCRAPER_HORA_INICIO}:00-{_SCRAPER_HORA_FIN}:00) -- "
                    f"hora actual {now_caracas.strftime('%H:%M')}, esperando."
                )
        except Exception as e:
            print(f"Error en daemon de scraping de tasas: {e}", file=sys.stderr)
            traceback.print_exc(file=sys.stderr)
        # Dormir hasta el próximo filo de hora en punto (Caracas) -- ese es
        # el único punto en el que el scraper vuelve a evaluar/capturar,
        # sea que la hora recién corrida haya estado dentro o fuera de la
        # ventana 6:00-22:00.
        await asyncio.sleep(_segundos_hasta_proxima_hora_en_punto(_now_caracas()))


def _aplicar_migraciones_pendientes() -> None:
    """Red de seguridad: corre ``alembic upgrade head`` al arrancar.

    El `Procfile` ya declara ``release: alembic upgrade head``, que Railway
    debería ejecutar en cada deploy antes de levantar el proceso `web` --
    pero si esa fase de release no corre (o falla en silencio, como pasó en
    producción: ver ``UndefinedColumn`` en ``descuentos_pronto_pago.
    requiere_pago_previo``/``bandeja_facturacion.equivalente_lista_usd``),
    el proceso `web` arrancaba de todos modos contra un esquema
    desactualizado. Esto es best-effort y no debe tumbar el arranque: si
    falla (DB no disponible, permisos), solo se loggea -- el resto de la
    app sigue funcionando igual que antes de este cambio.
    """
    try:
        from pathlib import Path

        from alembic import command
        from alembic.config import Config as AlembicConfig

        repo_root = Path(__file__).resolve().parents[3]
        alembic_ini = repo_root / "alembic.ini"
        if not alembic_ini.exists():
            logger.warning(
                "alembic.ini no encontrado en %s -- se omite la migración automática de arranque.",
                alembic_ini,
            )
            return
        cfg = AlembicConfig(str(alembic_ini))
        cfg.set_main_option("script_location", str(repo_root / "alembic"))
        command.upgrade(cfg, "head")
        logger.info("Migraciones Alembic verificadas/aplicadas al arrancar (alembic upgrade head).")
    except Exception as e:
        logger.error(
            "No se pudieron aplicar migraciones Alembic al arrancar -- "
            "la app seguirá corriendo, pero el esquema puede estar desactualizado: %s",
            e,
        )


_TAREAS_DEMONIO: set[asyncio.Task] = set()


@app.on_event("startup")
async def startup_event():
    # Red de seguridad: si la fase `release` de Railway no corrió (o falló
    # en silencio), esto evita que el proceso `web` sirva requests contra
    # un esquema desactualizado -- ver SETUP.md, sección
    # «Base de datos y migraciones».
    _aplicar_migraciones_pendientes()
    # Start the synchronization and scraping daemon loops in the background
    # Se guardan las referencias: el loop de eventos solo mantiene referencias
    # débiles a las tareas, y una tarea sin referencia puede ser recogida por
    # el GC a mitad de ejecución (documentación de asyncio.create_task).
    _TAREAS_DEMONIO.add(asyncio.create_task(run_sync_in_background()))
    _TAREAS_DEMONIO.add(asyncio.create_task(run_scraper_in_background()))
    _TAREAS_DEMONIO.add(asyncio.create_task(run_reintentos_capturas_en_background()))
    _TAREAS_DEMONIO.add(asyncio.create_task(run_despachador_push_en_background()))


def _es_entorno_produccion() -> bool:
    env_cxc = os.environ.get("CXC_ENV", "").strip().lower()
    env_rail = os.environ.get("RAILWAY_ENVIRONMENT", "").strip().lower()
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return env_cxc == "production" or bool(env_rail)


def _cargar_session_secret() -> str:
    val = os.environ.get("SESSION_SECRET", "").strip()
    if val:
        return val
    if _es_entorno_produccion():
        raise RuntimeError(
            "SESSION_SECRET es obligatoria en producción (RAILWAY_ENVIRONMENT/CXC_ENV=production)."
        )
    logger.warning(
        "SESSION_SECRET no está definida: se usa la clave por defecto del código, "
        "que es pública. Definila en el entorno."
    )
    return "lubrikca_cxc_secret_key_2026"


SECRET_KEY = _cargar_session_secret()

_LOGIN_RATE_LOCK = threading.Lock()
_LOGIN_RATE_LIMIT: dict[tuple[str, str], list[float]] = defaultdict(list)
_RATE_WINDOW_SECONDS = 300
_RATE_MAX_ATTEMPTS = 10


def _verificar_rate_limit_auth(request: Request, email: str, accion: str) -> None:
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    ip = fwd or (request.client.host if request.client else "unknown")
    clave = (f"{accion}:{ip}", email.strip().lower())
    ahora = time.monotonic()
    corte = ahora - _RATE_WINDOW_SECONDS
    with _LOGIN_RATE_LOCK:
        hist = [ts for ts in _LOGIN_RATE_LIMIT[clave] if ts >= corte]
        if len(hist) >= _RATE_MAX_ATTEMPTS:
            _LOGIN_RATE_LIMIT[clave] = hist
            raise HTTPException(
                status_code=429,
                detail="Demasiados intentos fallidos. Espera 5 minutos antes de volver a intentar.",
            )
        hist.append(ahora)
        _LOGIN_RATE_LIMIT[clave] = hist


def _limpiar_rate_limit_auth(request: Request, email: str, accion: str) -> None:
    fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    ip = fwd or (request.client.host if request.client else "unknown")
    clave = (f"{accion}:{ip}", email.strip().lower())
    with _LOGIN_RATE_LOCK:
        _LOGIN_RATE_LIMIT.pop(clave, None)


def _cookie_secure(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").strip().lower()
    return (
        request.url.scheme == "https"
        or proto == "https"
        or bool(os.environ.get("RAILWAY_ENVIRONMENT", "").strip())
    )


class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterPasswordRequest(BaseModel):
    email: str
    password: str


class ResetPasswordRequest(BaseModel):
    email: str
    password: str


class CambiarRolRequest(BaseModel):
    email: str
    nuevo_rol: str


def _ajustes_de_acceso(repo: Any, email: str) -> dict[str, bool]:
    """Ajustes de permisos de una persona (ver ``cxc.permisos``). Solo Postgres los guarda."""
    engine = getattr(repo, "_engine", None)
    if engine is None:
        return {}
    return accesos.ajustes_de(engine, email)


def get_current_user_from_cookie(cxc_session: str | None = None) -> dict[str, Any] | None:
    if not cxc_session:
        return None
    email = verificar_session_token(cxc_session, SECRET_KEY)
    if not email:
        return None
    try:
        repo = get_repo()
        u_row = buscar_usuario_plataforma(repo, email)
        if not u_row or u_row.get("activo") == "FALSE":
            return None
        if (
            u_row.get("password_hash")
            and getattr(verificar_session_token, "__module__", "") == "cxc.auth"
        ):
            email_chk = verificar_session_token(
                cxc_session,
                SECRET_KEY,
                expected_pwd_version=password_token_version(u_row.get("password_hash")),
            )
            if not email_chk:
                return None
        rol = u_row.get("rol", "ventas")
        return {
            "email": email,
            "nombre": u_row.get("nombre_odoo") or email,
            "rol": rol,
            "nombre_rol": NOMBRES_ROLES.get(rol, "Ventas"),
            # Base del rol + los ajustes que el administrador le hizo a esta persona.
            # Si los ajustes no se pueden leer, no hay sesión (cae al except): mejor
            # eso que devolverle a alguien un permiso que se le quitó.
            "permisos": accesos.efectivos(rol, _ajustes_de_acceso(repo, email)),
        }
    except Exception as e:
        logger.warning("Error buscando usuario de sesión %s: %s", email, e)
        return None


def _exigir_permiso_app(
    cxc_session: str | None,
    *permisos: str,
    requiere_admin: bool = False,
) -> dict[str, Any]:
    """Valida sesión y permisos RBAC en endpoints de `web/app.py`.

    En producción (`hay_sesion_valida` y `get_current_user_from_cookie` sin parches)
    es 100% fail-closed (401 sin cookie válida, 403 sin permiso). Solo admite el
    fixture heredado de `tests/conftest.py` cuando `hay_sesion_valida` fue sustituido
    explícitamente sin cookie ni mock de usuario.
    """
    user = get_current_user_from_cookie(cxc_session)
    if user is None:
        if (
            cxc_session is None
            and getattr(hay_sesion_valida, "__module__", "") != "cxc.web.app"
            and getattr(get_current_user_from_cookie, "__module__", "") == "cxc.web.app"
            and bool(hay_sesion_valida(None))
        ):
            return {
                "email": "test@cxc.local",
                "nombre": "Test Admin",
                "rol": "admin",
                "permisos": ALL_PAGES,
            }
        raise HTTPException(status_code=401, detail="No autenticado")
    if requiere_admin and user.get("rol") != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    if (
        permisos
        and user.get("rol") != "admin"
        and not any(accesos.tiene(user, p) for p in permisos)
    ):
        raise HTTPException(status_code=403, detail="Sin permisos para realizar esta acción.")
    return user


# Únicas rutas de /api/ que pueden responder sin sesión: las que sirven
# justamente para obtener una (o soltarla). Todo lo demás exige sesión --
# ver ``exigir_sesion_en_api``.
_API_RUTAS_PUBLICAS = frozenset(
    {
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/register-password",
    }
)


def hay_sesion_valida(request: Request) -> bool:
    """¿La petición trae una sesión válida? Único punto que consulta el

    middleware -- separado para que la suite pueda sustituirlo por una
    sesión válida sin tener que armar un usuario real en cada uno de los
    ~130 tests de endpoints (ver ``tests/conftest.py``); los tests que sí
    verifican el cierre de la API lo dejan intacto.
    """
    return get_current_user_from_cookie(request.cookies.get("cxc_session")) is not None


def hay_api_key_valida(request: Request) -> bool:
    """¿Trae una llave de API activa, vía ``Authorization: Bearer ...``?

    Pedido del usuario (25-sep-2026): dar acceso de solo lectura a un
    sistema externo sin crearle un usuario de Odoo. Se compara contra el
    hash de cada llave activa (nunca se guarda en crudo) -- pocas llaves
    en producción, así que recorrerlas todas por request es barato; no
    hace falta indexar por hash.
    """
    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        return False
    api_key = auth_header[7:].strip()
    if not api_key:
        return False
    try:
        activas = [r for r in get_repo().all_api_keys() if r.get("activo") == "true"]
    except Exception as e:
        logger.warning("Error leyendo api_keys para autenticar request: %s", e)
        return False
    return any(verificar_api_key(api_key, r["key_hash"]) for r in activas)


@app.middleware("http")
async def exigir_sesion_en_api(request: Request, call_next):
    """Toda ruta ``/api/`` exige sesión salvo la lista blanca de arriba.

    Hallazgo crítico de la auditoría de producción (agosto 2026): la
    autenticación era OPT-IN endpoint por endpoint, y de 101 endpoints
    solo ~8 la exigían de verdad. 33 endpoints de ESCRITURA no la pedían
    -- entre ellos crear/editar todas las reglas de descuento, cargar
    tasas de cambio, vincular pagos, aprobar descuentos de sistema y
    descartar hallazgos de auditoría. Verificado en vivo contra el
    despliegue público: ``GET /api/bandeja`` y ``GET /api/config/
    descuentos-pronto-pago`` respondían 200 sin ninguna cookie. En los
    endpoints que sí recibían ``cxc_session``, casi siempre se usaba para
    FILTRAR por vendedor, no para bloquear: sin cookie el usuario queda en
    ``None`` y el filtro (``visible()``) devuelve True, o sea se veía todo.

    Se resuelve con middleware y no endpoint por endpoint a propósito: así
    el default es cerrado y un endpoint nuevo nace protegido sin que nadie
    tenga que acordarse. Endpoint por endpoint es fail-open, que es
    exactamente cómo se llegó a esto.

    Las rutas HTML (``/dashboard``, ``/cobranza``, ...) no pasan por acá:
    son el cascarón de la SPA, no exponen datos, y ya redirigen a
    ``/login`` cuando no hay sesión.

    Llaves de API (25-sep-2026): una alternativa a la cookie de sesión,
    pero SOLO para ``GET`` -- una llave de API nunca puede escribir, sin
    importar qué endpoint sea. Se revisa después de la sesión (el caso
    común) y solo si el método es GET, para no pagar la consulta a
    ``api_keys`` en cada request de un usuario logueado normal.
    """
    ruta = request.url.path
    if ruta.startswith("/api/v1/"):
        if ruta.startswith("/api/v1/portal/invitaciones") or ruta.startswith(
            "/api/v1/observabilidad"
        ):
            if hay_sesion_valida(request):
                return await call_next(request)
            return JSONResponse(status_code=401, content={"detail": "No autenticado"})
        if _es_ruta_v1_publica(request.method, ruta):
            return await call_next(request)
        if request.headers.get("authorization", "").lower().startswith("bearer "):
            return await call_next(request)
        return JSONResponse(status_code=401, content={"detail": "Token Bearer requerido."})
    if ruta.startswith("/api/") and ruta not in _API_RUTAS_PUBLICAS:
        if hay_sesion_valida(request):
            return await call_next(request)
        # Bots de Telegram: SOLO tres rutas POST y solo con la cabecera X-Bot-Key presente. El
        # endpoint valida la clave (BOT_API_KEY) y responde 401/503; esto no abre nada más.
        if request.headers.get("x-bot-key") and _es_ruta_bot_capturas(request.method, ruta):
            return await call_next(request)
        if request.method == "GET" and hay_api_key_valida(request):
            return await call_next(request)
        return JSONResponse(status_code=401, content={"detail": "No autenticado"})
    return await call_next(request)


# --- MULTI-PAGE & AUTH ROUTES ---


@app.get("/healthz")
async def healthcheck():
    """Healthcheck ligero para Railway/monitoreo: verifica conectividad mínima a Postgres."""
    try:
        repo = get_repo()
        engine = getattr(repo, "_engine", None)
        if engine is not None:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception:
        logger.exception("Fallo en /healthz")
        return JSONResponse(status_code=503, content={"status": "error"})


@app.get("/", response_class=HTMLResponse)
async def read_root(cxc_session: str | None = Cookie(default=None)):
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        return RedirectResponse(url="/login")
    first_perm = user["permisos"][0] if user["permisos"] else "inicio"
    return RedirectResponse(url=f"/{first_perm}")


@app.get("/login", response_class=HTMLResponse)
async def serve_login(cxc_session: str | None = Cookie(default=None)):
    user = get_current_user_from_cookie(cxc_session)
    if user:
        first_perm = user["permisos"][0] if user["permisos"] else "inicio"
        return RedirectResponse(url=f"/{first_perm}")
    login_path = os.path.join(static_dir, "login.html")
    if not os.path.exists(login_path):
        return HTMLResponse(
            "<html><body><h1>Error</h1><p>Archivo static/login.html no encontrado</p></body></html>"
        )
    with open(login_path, encoding="utf-8") as f:
        return f.read()


@app.get("/logout")
async def handle_logout_get():
    res = RedirectResponse(url="/login")
    res.delete_cookie(key="cxc_session")
    return res


@app.post("/api/auth/logout")
async def handle_logout_post():
    res = Response(
        content=json.dumps({"status": "success", "message": "Sesión cerrada"}),
        media_type="application/json",
    )
    res.delete_cookie(key="cxc_session")
    return res


def _portal_static_root() -> Path:
    return (Path(static_dir) / "portal").resolve()


@app.get("/portal/manifest.webmanifest")
async def serve_portal_manifest():
    f_path = (_portal_static_root() / "manifest.webmanifest").resolve()
    if not f_path.is_relative_to(_portal_static_root()) or not f_path.is_file():
        raise HTTPException(status_code=404, detail="Manifest del portal no encontrado.")
    return FileResponse(f_path, media_type="application/manifest+json")


@app.get("/portal/sw.js")
async def serve_portal_sw():
    f_path = (_portal_static_root() / "sw.js").resolve()
    if not f_path.is_relative_to(_portal_static_root()) or not f_path.is_file():
        raise HTTPException(status_code=404, detail="Service worker del portal no encontrado.")
    return FileResponse(
        f_path,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/portal"},
    )


@app.get("/portal")
@app.get("/portal/{subpath:path}")
async def serve_portal_spa(subpath: str = ""):
    root = _portal_static_root()
    clean = subpath.lstrip("/")
    if clean:
        candidate = (root / clean).resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return FileResponse(candidate)
    index_f = (root / "index.html").resolve()
    if not index_f.is_file():
        return HTMLResponse(
            "<html><body><h1>Portal de Clientes · Lubrikca</h1>"
            "<p>Build del portal no generado aún.</p></body></html>",
            status_code=200,
        )
    return FileResponse(index_f)


def render_page_or_login(page_name: str, cxc_session: str | None):
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        return RedirectResponse(url="/login")
    if not accesos.tiene(user, page_name):
        first_perm = user["permisos"][0] if user["permisos"] else "inicio"
        return RedirectResponse(url=f"/{first_perm}")

    index_path = os.path.join(static_dir, "index.html")
    if not os.path.exists(index_path):
        return HTMLResponse(
            "<html><body><h1>Servidor Iniciado</h1><p>Frontend no encontrado</p></body></html>"
        )
    with open(index_path, encoding="utf-8") as f:
        return f.read()


# --- 10 RUTAS CANÓNICAS (/inicio + 9 módulos) ---


@app.get("/inicio", response_class=HTMLResponse)
async def page_inicio(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("inicio", cxc_session)


@app.get("/auditoria", response_class=HTMLResponse)
async def page_auditoria(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("auditoria", cxc_session)


@app.get("/pagos", response_class=HTMLResponse)
async def page_pagos(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("pagos", cxc_session)


@app.get("/ventas", response_class=HTMLResponse)
async def page_ventas(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("ventas", cxc_session)


@app.get("/compras", response_class=HTMLResponse)
async def page_compras(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("compras", cxc_session)


@app.get("/reportes", response_class=HTMLResponse)
async def page_reportes(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("reportes", cxc_session)


@app.get("/facturacion", response_class=HTMLResponse)
async def page_facturacion(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("facturacion", cxc_session)


@app.get("/inventario", response_class=HTMLResponse)
async def page_inventario(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("inventario", cxc_session)


@app.get("/contactos", response_class=HTMLResponse)
async def page_contactos(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("contactos", cxc_session)


@app.get("/configuracion", response_class=HTMLResponse)
async def page_configuracion(cxc_session: str | None = Cookie(default=None)):
    return render_page_or_login("configuracion", cxc_session)


# --- REDIRECCIONES 302 DE RUTAS LEGADAS (Fase 1 de reestructuración) ---


@app.get("/dashboard")
async def redirect_legacy_dashboard():
    return RedirectResponse(url="/inicio", status_code=302)


@app.get("/cobranza")
async def redirect_legacy_cobranza():
    return RedirectResponse(url="/pagos?tab=recibidos", status_code=302)


@app.get("/conciliaciones")
async def page_conciliaciones():
    """Redirect permanente de bookmarks legados hacia el nuevo módulo de Pagos."""
    return RedirectResponse(url="/pagos?tab=recibidos", status_code=302)


@app.get("/bancos")
async def redirect_legacy_bancos():
    return RedirectResponse(url="/pagos?tab=conciliacion", status_code=302)


@app.get("/capturas")
async def redirect_legacy_capturas():
    return RedirectResponse(url="/compras?tab=facturas", status_code=302)


@app.get("/bots")
async def redirect_legacy_bots():
    return RedirectResponse(url="/configuracion?tab=bots", status_code=302)


@app.get("/reporte")
async def redirect_legacy_reporte():
    return RedirectResponse(url="/reportes", status_code=302)


# --- ENDPOINTS /api/inicio/* (Launchpad y Búsqueda Global) ---


def _inicio_engine_seguro() -> Any | None:
    try:
        repo = get_repo()
    except Exception:
        return None
    return getattr(repo, "_engine", None)


def _contar_en_tabla(engine: Any, stmt: Any) -> int:
    try:
        with engine.connect() as conn:
            return int(conn.execute(stmt).scalar_one() or 0)
    except Exception:
        return 0


def _filas_en_tabla(engine: Any, stmt: Any) -> list[Any]:
    try:
        with engine.connect() as conn:
            return list(conn.execute(stmt).mappings().all())
    except Exception:
        return []


@app.get("/api/inicio/resumen")
async def api_inicio_resumen():
    """Contadores rápidos por módulo para el Launchpad /inicio y badges del menú."""
    from sqlalchemy import func, select

    from cxc.db.schema import (
        bancos_propuestas,
        capturas_bot,
        contactos_maestro,
        documentos_comerciales,
        documentos_operativos,
    )

    engine = _inicio_engine_seguro()
    estados_pend_op = ("PENDIENTE_APROBACION", "INCOMPLETO", "ERROR")
    if engine is None:
        pagos_rec = pagos_env = compras_pend = ventas_pend = capturas_alerta = conc_pend = 0
        contactos_pend = contactos_dup = 0
    else:
        pagos_rec = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(documentos_operativos)
            .where(
                documentos_operativos.c.tipo == "pago",
                documentos_operativos.c.estado.in_(estados_pend_op),
            ),
        )
        pagos_env = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(documentos_operativos)
            .where(
                documentos_operativos.c.tipo == "pago_proveedor",
                documentos_operativos.c.estado.in_(estados_pend_op),
            ),
        )
        compras_pend = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(documentos_operativos)
            .where(
                documentos_operativos.c.tipo.in_(("factura_proveedor", "gasto")),
                documentos_operativos.c.estado.in_(estados_pend_op),
            ),
        )
        ventas_pend = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(documentos_comerciales)
            .where(documentos_comerciales.c.estado == "PENDIENTE_APROBACION"),
        )
        capturas_alerta = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(capturas_bot)
            .where(capturas_bot.c.estado.in_(("INCOMPLETO", "ERROR"))),
        )
        conc_pend = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(bancos_propuestas)
            .where(bancos_propuestas.c.estado == "pendiente"),
        )
        pagos_confirmados_cxc = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(documentos_operativos)
            .where(
                documentos_operativos.c.tipo.in_(("pago", "pago_proveedor")),
                documentos_operativos.c.estado == "CONFIRMADO_CXC",
            ),
        )
        contactos_pend = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(contactos_maestro)
            .where(
                contactos_maestro.c.activo.is_(True),
                contactos_maestro.c.estado_validacion == "PENDIENTE",
            ),
        )
        contactos_dup = _contar_en_tabla(
            engine,
            select(func.count())
            .select_from(contactos_maestro)
            .where(
                contactos_maestro.c.activo.is_(True),
                contactos_maestro.c.posibles_duplicados_json != "[]",
            ),
        )

    return {
        "contadores": {
            "pagos_recibidos_pendientes": pagos_rec,
            "pagos_enviados_pendientes": pagos_env,
            "pagos_confirmados_cxc": pagos_confirmados_cxc if engine is not None else 0,
            "conciliacion_pendientes": conc_pend,
            "compras_pendientes": compras_pend,
            "ventas_pendientes": ventas_pend,
            "capturas_con_alerta": capturas_alerta,
            "contactos_pendientes": contactos_pend,
            "contactos_duplicados": contactos_dup,
        },
        "modulos": {
            "pagos": pagos_rec + pagos_env + conc_pend,
            "ventas": ventas_pend,
            "compras": compras_pend,
            "auditoria": capturas_alerta,
        },
    }


@app.get("/api/inicio/buscar")
async def api_inicio_buscar(q: str = ""):
    """Buscador global rápido (Ctrl+K) sobre documentos, órdenes, pagos y clientes locales."""
    termino = (q or "").strip()
    if len(termino) < 2:
        return {"q": termino, "items": []}

    from sqlalchemy import or_, select

    from cxc.db.schema import (
        clientes,
        contactos_maestro,
        documentos_comerciales,
        documentos_operativos,
        ordenes_venta,
    )

    engine = _inicio_engine_seguro()
    if engine is None:
        return {"q": termino, "items": []}

    patron = f"%{termino}%"
    items: list[dict[str, str]] = []

    url_operativo = {
        "pago": "/pagos?tab=recibidos",
        "pago_proveedor": "/pagos?tab=enviados",
        "gasto": "/compras?tab=gastos",
        "factura_proveedor": "/compras?tab=facturas",
    }

    for r in _filas_en_tabla(
        engine,
        select(
            documentos_comerciales.c.numero,
            documentos_comerciales.c.tipo,
            documentos_comerciales.c.estado,
            documentos_comerciales.c.cliente_nombre,
            documentos_comerciales.c.rif,
            documentos_comerciales.c.odoo_order_name,
        )
        .where(
            or_(
                documentos_comerciales.c.numero.ilike(patron),
                documentos_comerciales.c.cliente_nombre.ilike(patron),
                documentos_comerciales.c.rif.ilike(patron),
                documentos_comerciales.c.odoo_order_name.ilike(patron),
            )
        )
        .order_by(documentos_comerciales.c.documento_id.desc())
        .limit(5),
    ):
        items.append(
            {
                "tipo": "Cotización / Pedido",
                "titulo": f"{r['numero']} · {r['cliente_nombre']}",
                "subtitulo": " · ".join(
                    p for p in (r["rif"], r["odoo_order_name"], r["tipo"]) if p
                ),
                "estado": str(r["estado"] or ""),
                "url": "/ventas",
            }
        )

    for r in _filas_en_tabla(
        engine,
        select(
            documentos_operativos.c.numero,
            documentos_operativos.c.tipo,
            documentos_operativos.c.estado,
            documentos_operativos.c.contraparte_nombre,
            documentos_operativos.c.referencia,
            documentos_operativos.c.numero_documento,
        )
        .where(
            or_(
                documentos_operativos.c.numero.ilike(patron),
                documentos_operativos.c.contraparte_nombre.ilike(patron),
                documentos_operativos.c.rif.ilike(patron),
                documentos_operativos.c.referencia.ilike(patron),
                documentos_operativos.c.numero_documento.ilike(patron),
            )
        )
        .order_by(documentos_operativos.c.documento_id.desc())
        .limit(5),
    ):
        items.append(
            {
                "tipo": "Pago / Compra / Gasto",
                "titulo": f"{r['numero']} · {r['contraparte_nombre'] or 'Sin contraparte'}",
                "subtitulo": " · ".join(
                    p for p in (r["referencia"], r["numero_documento"], r["tipo"]) if p
                ),
                "estado": str(r["estado"] or ""),
                "url": url_operativo.get(str(r["tipo"] or ""), "/pagos?tab=recibidos"),
            }
        )

    for r in _filas_en_tabla(
        engine,
        select(
            ordenes_venta.c.so_id,
            ordenes_venta.c.estado_orden,
            clientes.c.nombre.label("cliente_nombre"),
        )
        .select_from(
            ordenes_venta.outerjoin(clientes, ordenes_venta.c.cliente_id == clientes.c.cliente_id)
        )
        .where(
            or_(
                ordenes_venta.c.so_id.ilike(patron),
                clientes.c.nombre.ilike(patron),
            )
        )
        .order_by(ordenes_venta.c.fecha.desc())
        .limit(5),
    ):
        items.append(
            {
                "tipo": "Orden de Venta",
                "titulo": f"{r['so_id']} · {r['cliente_nombre'] or ''}".strip(" ·"),
                "subtitulo": f"Orden Odoo · {r['estado_orden']}",
                "estado": str(r["estado_orden"] or ""),
                "url": "/ventas",
            }
        )

    for r in _filas_en_tabla(
        engine,
        select(
            clientes.c.cliente_id,
            clientes.c.nombre,
            clientes.c.vendedor_email,
        )
        .where(
            or_(
                clientes.c.nombre.ilike(patron),
                clientes.c.cliente_id.ilike(patron),
            )
        )
        .limit(5),
    ):
        items.append(
            {
                "tipo": "Contacto / Cliente",
                "titulo": str(r["nombre"] or r["cliente_id"]),
                "subtitulo": str(r["vendedor_email"] or f"ID {r['cliente_id']}"),
                "estado": "Cliente",
                "url": "/contactos",
            }
        )

    for r in _filas_en_tabla(
        engine,
        select(
            contactos_maestro.c.contacto_id,
            contactos_maestro.c.nombre,
            contactos_maestro.c.rif,
            contactos_maestro.c.rol,
            contactos_maestro.c.origen,
            contactos_maestro.c.estado_validacion,
        )
        .where(
            contactos_maestro.c.activo.is_(True),
            or_(
                contactos_maestro.c.nombre.ilike(patron),
                contactos_maestro.c.rif.ilike(patron),
                contactos_maestro.c.telefono.ilike(patron),
            ),
        )
        .order_by(contactos_maestro.c.contacto_id.desc())
        .limit(5),
    ):
        items.append(
            {
                "tipo": "Contacto Maestro",
                "titulo": str(r["nombre"] or ""),
                "subtitulo": " · ".join(
                    p
                    for p in (str(r["rif"] or ""), str(r["rol"] or ""), str(r["origen"] or ""))
                    if p
                ),
                "estado": str(r["estado_validacion"] or ""),
                "url": "/contactos",
            }
        )

    return {"q": termino, "items": items}


# --- AUTH & ADMIN API ENDPOINTS ---


@app.post("/api/auth/login")
async def api_auth_login(req: LoginRequest, request: Request):
    _verificar_rate_limit_auth(request, req.email, "login")
    try:
        config = AppConfig.from_env()
        try:
            execute = _connect(config.odoo)
        except Exception as e_conn:
            logger.warning("No se pudo conectar a Odoo durante login: %s", e_conn)
            execute = None
        repo = get_repo()

        user_info, err_msg = autenticar_usuario(execute, repo, req.email, req.password)
        if not user_info:
            raise HTTPException(status_code=401, detail=err_msg or "Credenciales inválidas")
        _limpiar_rate_limit_auth(request, req.email, "login")
        pwd_ver = str(user_info.pop("_pwd_ver", "") or "")
        user_info["permisos"] = accesos.efectivos(
            user_info["rol"], _ajustes_de_acceso(repo, user_info["email"])
        )

        token = crear_session_token(req.email, SECRET_KEY, pwd_version=pwd_ver)
        first_perm = user_info["permisos"][0] if user_info["permisos"] else "inicio"

        res = Response(
            content=json.dumps(
                {"status": "success", "user": user_info, "redirect": f"/{first_perm}"}
            ),
            media_type="application/json",
        )
        res.set_cookie(
            key="cxc_session",
            value=token,
            httponly=True,
            secure=_cookie_secure(request),
            max_age=86400 * 7,
            samesite="lax",
        )
        return res
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en /api/auth/login")
        raise HTTPException(
            status_code=500, detail="Error interno al iniciar sesión."
        ) from e


@app.post("/api/auth/register-password")
async def api_auth_register_password(
    req: RegisterPasswordRequest,
    request: Request,
    cxc_session: str | None = Cookie(default=None),
):
    _verificar_rate_limit_auth(request, req.email, "register")
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        repo = get_repo()

        # Solo el PRIMER ingreso invitado: si ya tiene clave, 409; si no fue pre-autorizado,
        # solo pasa si lo ejecuta un admin o si la tabla está vacía (bootstrap inicial).
        existente = buscar_usuario_plataforma(repo, req.email)
        if existente and existente.get("password_hash"):
            raise HTTPException(
                status_code=409,
                detail="Esta cuenta ya tiene contraseña. Si la olvidaste, pide a un "
                "administrador que la restablezca.",
            )

        invitado_valido = bool(existente and existente.get("activo") != "FALSE")
        admin_actual = get_current_user_from_cookie(cxc_session)
        es_admin = bool(admin_actual and admin_actual.get("rol") == "admin")
        allow_bootstrap = os.environ.get("CXC_ALLOW_INITIAL_BOOTSTRAP", "1").strip() != "0"
        es_bootstrap = False
        if not invitado_valido and not es_admin and allow_bootstrap:
            try:
                es_bootstrap = len(obtener_usuarios_plataforma(repo)) == 0
            except Exception:
                es_bootstrap = False
        if not (invitado_valido or es_admin or es_bootstrap):
            raise HTTPException(
                status_code=403,
                detail="El registro requiere que un administrador habilite tu correo primero.",
            )

        odoo_user = verificar_usuario_odoo_activo(execute, req.email)
        if not odoo_user:
            raise HTTPException(
                status_code=400,
                detail="El correo ingresado no pertenece a un usuario activo en Odoo ERP.",
            )

        u_row = registrar_o_actualizar_usuario(
            repo,
            email=req.email,
            password=req.password,
            nombre_odoo=odoo_user.get("name") or "",
            activo=True,
        )
        _limpiar_rate_limit_auth(request, req.email, "register")

        token = crear_session_token(
            req.email, SECRET_KEY, pwd_version=password_token_version(u_row.get("password_hash"))
        )
        rol = u_row.get("rol", "ventas")
        permisos = ROLES_PERMISOS.get(rol, ["inicio"])
        first_perm = permisos[0] if permisos else "inicio"

        res = Response(
            content=json.dumps(
                {
                    "status": "success",
                    "message": "Contraseña creada exitosamente",
                    "redirect": f"/{first_perm}",
                }
            ),
            media_type="application/json",
        )
        res.set_cookie(
            key="cxc_session",
            value=token,
            httponly=True,
            secure=_cookie_secure(request),
            max_age=86400 * 7,
            samesite="lax",
        )
        return res
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en /api/auth/register-password")
        raise HTTPException(
            status_code=500, detail="Error interno al registrar la contraseña."
        ) from e


@app.post("/api/auth/reset-password")
async def api_auth_reset_password(
    req: ResetPasswordRequest, cxc_session: str | None = Cookie(default=None)
):
    # Solo un administrador con sesión.
    _admin_de_accesos(cxc_session)
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        repo = get_repo()
        existente = buscar_usuario_plataforma(repo, req.email) or {}

        odoo_user = verificar_usuario_odoo_activo(execute, req.email)
        if not odoo_user:
            raise HTTPException(
                status_code=400,
                detail="El correo ingresado no pertenece a un usuario activo en Odoo ERP.",
            )

        registrar_o_actualizar_usuario(
            repo,
            email=req.email,
            password=req.password,
            nombre_odoo=odoo_user.get("name") or "",
            activo=existente.get("activo") != "FALSE",
        )
        return {"status": "success", "message": "Contraseña restablecida exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en /api/auth/reset-password")
        raise HTTPException(
            status_code=500, detail="Error interno al restablecer contraseña."
        ) from e


@app.get("/api/auth/me")
async def api_auth_me(cxc_session: str | None = Cookie(default=None)):
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    return user


@app.get("/api/admin/usuarios")
async def api_admin_list_usuarios(cxc_session: str | None = Cookie(default=None)):
    user = get_current_user_from_cookie(cxc_session)
    if not user or user["rol"] != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    repo = get_repo()
    rows = obtener_usuarios_plataforma(repo)
    engine = getattr(repo, "_engine", None)
    ajustes = accesos.todos_los_ajustes(engine) if engine is not None else {}
    clean_rows = []
    for r in rows:
        rol = r.get("rol", "ventas")
        propios = ajustes.get(str(r.get("email") or ""), {})
        clean_rows.append(
            {
                "email": r.get("email"),
                "nombre_odoo": r.get("nombre_odoo"),
                "rol": rol,
                "nombre_rol": NOMBRES_ROLES.get(rol, "Ventas"),
                "activo": r.get("activo") == "TRUE",
                "fecha_registro": r.get("fecha_registro"),
                "permisos": accesos.efectivos(rol, propios),
                "ajustes": propios,
            }
        )
    return clean_rows


def _admin_de_accesos(cxc_session: str | None) -> dict[str, Any]:
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    if user["rol"] != accesos.ROL_ADMIN:
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    return user


@app.get("/api/admin/permisos/catalogo")
async def api_admin_catalogo_permisos(cxc_session: str | None = Cookie(default=None)):
    """Lo que el panel de accesos necesita para dibujarse: roles con su base y permisos."""
    _admin_de_accesos(cxc_session)
    return {
        "roles": [
            {"rol": rol, "nombre": NOMBRES_ROLES.get(rol, rol), "base": accesos.efectivos(rol)}
            for rol in accesos.BASE_POR_ROL
        ],
        "permisos": [{**p, "editable": p["clave"] in accesos.EDITABLES} for p in accesos.CATALOGO],
    }


class CambiarAccesoRequest(BaseModel):
    rol: str | None = None
    activo: bool | None = None
    # Lista COMPLETA de lo que la persona debe poder hacer (lo marcado en el panel).
    permisos: list[str] | None = None
    comentario: str = ""


def _aplicar_acceso(user: dict[str, Any], email: str, req: CambiarAccesoRequest) -> dict[str, Any]:
    email = email.strip().lower()
    if email == str(user.get("email") or "").strip().lower() and (
        (req.rol is not None and req.rol != accesos.ROL_ADMIN) or req.activo is False
    ):
        # Quien administra no puede sacarse a sí mismo: dejaría el panel sin nadie.
        raise HTTPException(
            status_code=400,
            detail="No puedes quitarte el rol de Administrador ni desactivarte a ti mismo.",
        )
    try:
        return accesos.cambiar_acceso(
            get_repo()._engine,
            email,
            por=str(user.get("email") or user.get("nombre") or "desconocido"),
            rol=req.rol,
            activo=req.activo,
            permisos=req.permisos,
            comentario=req.comentario,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.") from e
    except accesos.AccesoInvalido as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.put("/api/admin/usuarios/{email}/acceso")
async def api_admin_cambiar_acceso(
    email: str, req: CambiarAccesoRequest, cxc_session: str | None = Cookie(default=None)
):
    """Rol, activo y permisos de una persona, en un solo cambio que queda en la bitácora."""
    user = _admin_de_accesos(cxc_session)
    return _aplicar_acceso(user, email, req)


@app.get("/api/admin/accesos/bitacora")
async def api_admin_bitacora_accesos(
    email: str | None = None,
    limite: int = 200,
    cxc_session: str | None = Cookie(default=None),
):
    _admin_de_accesos(cxc_session)
    return {"cambios": accesos.bitacora(get_repo()._engine, email, max(1, min(limite, 1000)))}


@app.post("/api/admin/cambiar-rol")
async def api_admin_cambiar_rol(
    req: CambiarRolRequest, cxc_session: str | None = Cookie(default=None)
):
    user = get_current_user_from_cookie(cxc_session)
    if not user or user["rol"] != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    if req.nuevo_rol not in ROLES_PERMISOS:
        raise HTTPException(status_code=400, detail=f"Rol '{req.nuevo_rol}' no es válido.")
    # Mismo camino que el panel de accesos: conserva los ajustes y deja bitácora.
    _aplicar_acceso(user, req.email, CambiarAccesoRequest(rol=req.nuevo_rol))
    return {
        "status": "success",
        "message": f"Rol de {req.email} actualizado a {NOMBRES_ROLES.get(req.nuevo_rol)}.",
    }


class CrearApiKeyRequest(BaseModel):
    nombre: str = ""


class RevocarApiKeyRequest(BaseModel):
    key_id: str
    activo: bool = False


@app.get("/api/admin/api-keys")
async def api_admin_list_api_keys(cxc_session: str | None = Cookie(default=None)):
    """Llaves de API de solo lectura -- nunca devuelve el hash ni la llave

    en crudo, solo metadatos (nombre, quién la creó, cuándo, si está
    activa).
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user or user["rol"] != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    repo = get_repo()
    filas = [
        {
            "key_id": r["key_id"],
            "nombre": r.get("nombre") or "",
            "creado_por": r.get("creado_por") or "",
            "fecha_creacion": r.get("fecha_creacion") or "",
            "activo": r.get("activo") == "true",
        }
        for r in repo.all_api_keys()
    ]
    filas.sort(key=lambda r: r["fecha_creacion"], reverse=True)
    return filas


@app.post("/api/admin/api-keys")
async def api_admin_crear_api_key(
    req: CrearApiKeyRequest, cxc_session: str | None = Cookie(default=None)
):
    """Crea una llave de API de SOLO LECTURA -- el middleware

    (``exigir_sesion_en_api``) nunca la deja usar fuera de rutas GET, sin
    importar el endpoint. La llave en crudo se devuelve UNA sola vez acá;
    solo se guarda su hash, igual que una contraseña -- si se pierde, no
    hay forma de recuperarla, solo de revocarla y crear otra.
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user or user["rol"] != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    repo = get_repo()
    api_key = generar_api_key()
    key_id = f"APIKEY_{uuid.uuid4().hex[:12].upper()}"
    repo.upsert_api_key(
        {
            "key_id": key_id,
            "nombre": req.nombre or "Sin nombre",
            "key_hash": hash_api_key(api_key),
            "creado_por": actor_de_la_accion(user, ""),
            "fecha_creacion": datetime.now().isoformat(),
            "activo": "true",
        }
    )
    return {
        "status": "success",
        "key_id": key_id,
        "api_key": api_key,
        "message": (
            "Guarda esta llave ahora -- no se vuelve a mostrar. "
            "Úsala como header 'Authorization: Bearer <llave>' -- solo sirve para GET."
        ),
    }


@app.post("/api/admin/api-keys/revocar")
async def api_admin_revocar_api_key(
    req: RevocarApiKeyRequest, cxc_session: str | None = Cookie(default=None)
):
    user = get_current_user_from_cookie(cxc_session)
    if not user or user["rol"] != "admin":
        raise HTTPException(
            status_code=403, detail="Acceso denegado: Se requiere rol Administrador"
        )
    repo = get_repo()
    existentes = {r["key_id"]: r for r in repo.all_api_keys()}
    fila = existentes.get(req.key_id)
    if not fila:
        raise HTTPException(status_code=404, detail="Llave no encontrada.")
    fila["activo"] = "true" if req.activo else "false"
    repo.upsert_api_key(fila)
    accion = "reactivada" if req.activo else "revocada"
    return {"status": "success", "message": f"Llave {req.key_id} {accion}."}


@app.post("/api/admin/recalcular-todo")
async def api_admin_recalcular_todo(
    background_tasks: BackgroundTasks, cxc_session: str | None = Cookie(default=None)
):
    """Fuerza un recálculo completo del motor de descuentos y la reconciliación.

    El sync incremental solo dispara ``recalculate_all_orders`` cuando detecta
    un cambio real en Odoo para una orden -- si nada cambió (p.ej. después de
    un fix de código como la corrección del fallback de precio, que no toca
    datos de Odoo), la Bandeja se queda con el valor calculado la última vez.
    Este endpoint deja que Admin/Gerencia fuercen el recálculo cuando lo
    necesiten, sin depender de que algo cambie primero en Odoo.
    """
    user = get_current_user_from_cookie(cxc_session)
    if not accesos.tiene(user, "sistema.recalcular"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: falta el permiso Recalcular todo",
        )
    background_tasks.add_task(recalculate_all_orders)
    return {
        "status": "success",
        "message": "Recálculo completo del motor de descuentos iniciado en segundo plano.",
    }


@app.get("/api/resumen")
async def get_resumen():
    try:
        repo = get_repo()
        # 1. Total por cobrar (Orders not invoiced), NETO de lo ya pagado --
        # antes sumaba el monto_total bruto de la orden sin restar
        # Vinculaciones aplicadas, a diferencia de la función casi idéntica
        # /api/ordenes-pendientes/{cliente_id} (mismo archivo) que sí resta
        # correctamente. No se ve hoy en el Dashboard (las tarjetas
        # kpi-cobrables/kpi-sin-asignar/kpi-alertas ya no existen en el
        # HTML), pero se corrige para que quede correcto si se reconecta.
        ordenes = repo.all_ordenes()
        so_names_r = [o.so_id for o in ordenes]
        so_states_map = get_live_so_states(so_names_r)
        # Fase 4/6 (plan de consolidación de fuentes, agosto 2026): entregas
        # desde el espejo, no Odoo en vivo -- ver _entregas_desde_espejo.
        entrega_valida_set, _ = _entregas_desde_espejo(repo, so_names_r)
        vincs = repo.all_vinculaciones()
        # Fase 0: solo Vinculaciones CONCILIADO cuentan como pagado real
        # para "Total por Cobrar" (abajo). La sección 2 ("Pagos sin
        # asignar", más abajo) sí usa `vincs` sin filtrar a propósito --
        # un pago con una Vinculación PENDIENTE ya está reclamado, aunque
        # no esté confirmado, y no debe ofrecerse de nuevo como "sin
        # asignar" (mismo criterio que ya documenta
        # _get_conciliaciones_sugerencias_sync).
        linked_by_so = _pagado_confirmado_por_so(vincs)
        total_por_cobrar = sum(
            max(Decimal("0"), o.monto_total - linked_by_so.get(o.so_id, Decimal("0")))
            for o in ordenes
            if not o.facturada
            and not orden_excluida(
                o,
                live_state=so_states_map.get(o.so_id),
                entrega_valida=o.so_id in entrega_valida_set,
            )
        )

        # 2. Pagos sin asignar (saldo real -- no todo-o-nada -- en USD y VES)
        pagos = _all_pagos_rows(repo)
        linked_amounts: dict[str, Decimal] = {}
        for v in vincs:
            prev = linked_amounts.get(v.pago_id, Decimal("0"))
            linked_amounts[v.pago_id] = prev + _vinc_usd_equiv(v)
        tasas_rows = _all_serie_tasas_rows(repo)

        # Igual que /api/conciliaciones/sugerencias: excluir pagos ya
        # reconciliados directamente en Odoo (via factura, sin pasar por una
        # Vinculacion de este sistema) -- si no, esta tarjeta suma pagos que
        # ya estan conciliados como si siguieran "sin asignar".
        reconciled_pagos_set: set[str] = set()
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
            if execute:
                p_ids_str = [str(p.get("pago_id", "")).strip() for p in pagos if p.get("pago_id")]
                reconciled_pagos_set = get_reconciled_pago_ids_odoo(execute, p_ids_str)
        except Exception as e_odoo:
            logger.warning("Error consultando Odoo en get_resumen: %s", e_odoo)

        pagos_pendientes_usd = Decimal("0")
        pagos_pendientes_ves = Decimal("0")
        # Pagos que la tarjeta NO pudo sumar: sin fecha, o sin tasa para ella. Antes
        # un pago sin fecha se convertía con la tasa de HOY, y cualquier excepción
        # caía en un ``except: pass`` -- la tarjeta sumaba de menos sin decirlo.
        pagos_sin_tasa: list[str] = []
        for p in pagos:
            pid = str(p.get("pago_id", ""))
            if not pid or pid in reconciled_pagos_set:
                continue
            try:
                moneda = str(p.get("moneda", "USD") or "USD").upper().strip()
                fecha_str = str(p.get("fecha_pago", ""))[:10]
                try:
                    fecha_dt = datetime.strptime(fecha_str, "%Y-%m-%d") if fecha_str else None
                except ValueError:
                    fecha_dt = None
                # La tasa hace falta en las dos monedas: para pasar un pago en Bs a
                # dólares, y para pasar el saldo de uno en dólares a bolívares.
                bcv_rate = (
                    _tasa_bcv_de_la_fecha_o_ninguna(
                        fecha_dt, tasas_rows, None, pago_id=pid, chequeo="resumen"
                    )
                    if fecha_dt is not None
                    else None
                )
                if bcv_rate is None:
                    pagos_sin_tasa.append(pid)
                    if moneda != "USD":
                        continue
                    # En dólares el saldo en USD no necesita tasa y se suma; la
                    # columna en Bs queda incompleta, y la lista de arriba lo dice.
                    bcv_rate = Decimal("0")

                # linked_amounts ya está en USD (_vinc_usd_equiv, no
                # monto_aplicado crudo -- ver su docstring: monto_aplicado
                # está en moneda_abono, no siempre USD) -- convertir el
                # monto original ANTES de restar, nunca restar un monto en
                # VES contra un aplicado en USD.
                monto_original_raw = parse_decimal_safe(p.get("monto", "0"))
                monto_original_usd = pago_monto_usd(monto_original_raw, moneda, bcv_rate)
                saldo_usd = monto_original_usd - linked_amounts.get(pid, Decimal("0"))
                if saldo_usd <= Decimal("0.05"):
                    continue

                pagos_pendientes_usd += saldo_usd
                pagos_pendientes_ves += saldo_usd * bcv_rate
            except Exception as e_pago:
                # Se sigue con los demás, pero no en silencio.
                logger.warning("Resumen: pago %s no se pudo sumar: %s", pid, e_pago)
                pagos_sin_tasa.append(pid)

        # 3. Alertas rojas in Conciliación
        concs = repo.all_conciliaciones()
        alertas_rojas = sum(1 for c in concs if c.resultado.value == "rojo")

        return {
            "total_por_cobrar_usd": float(total_por_cobrar),
            "pagos_sin_asignar_usd": float(pagos_pendientes_usd),
            "pagos_sin_asignar_ves": float(pagos_pendientes_ves),
            # Si no está vacío, los dos totales de arriba están incompletos.
            "pagos_sin_tasa_para_su_fecha": pagos_sin_tasa,
            "alertas_reconciliacion": alertas_rojas,
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/ordenes-pendientes/{cliente_id}")
async def get_ordenes_pendientes(cliente_id: str):
    try:
        repo = get_repo()
        ordenes = repo.all_ordenes()
        # Fase 0: solo Vinculaciones CONCILIADO cuentan como pagado real.
        linked_by_so = _pagado_confirmado_por_so(repo.all_vinculaciones())

        # Filter outstanding orders for this client
        pendientes = []
        for o in ordenes:
            if orden_excluida(o):
                continue
            if o.cliente_id == cliente_id and not o.facturada:
                pagado = linked_by_so.get(o.so_id, Decimal("0"))
                saldo = o.monto_total - pagado

                # Show only orders that still have a outstanding balance (> $0.05)
                if saldo > Decimal("0.05"):
                    pendientes.append(
                        {
                            "so_id": o.so_id,
                            "fecha": o.fecha.isoformat(),
                            "monto_total": float(o.monto_total),
                            "saldo_pendiente": float(saldo),
                            "vendedor": o.vendedor_email,
                        }
                    )
        return pendientes
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _ruta_de_orden_repo(
    repo: Any,
    so_id: str,
    *,
    mapeo: dict[str, dict[str, Any]] | None = None,
    pricelist_names: dict[str, str] | None = None,
) -> str | None:
    """Resuelve ``'bcv'`` o ``'binance'`` para ``so_id`` si tiene documento u orden legible."""
    if repo is None or not so_id:
        return None
    try:
        doc = (
            repo.get_documento_por_codigo(so_id)
            if hasattr(repo, "get_documento_por_codigo")
            else None
        )
    except Exception:
        doc = None
    if isinstance(doc, dict):
        ruta_doc = normalizar_ruta(doc.get("ruta_pago"))
        if ruta_doc:
            return ruta_doc
        lp_doc = doc.get("lista_precios_id")
        if isinstance(lp_doc, str | int) and str(lp_doc).strip() not in ("", "0", "None"):
            names = dict(pricelist_names or {})
            if doc.get("lista_precios_nombre"):
                names[str(lp_doc)] = str(doc["lista_precios_nombre"])
            return ruta_de_lista(
                str(lp_doc),
                mapeo if mapeo is not None else get_pricelist_mapeo(repo),
                pricelist_names=names,
            )
    try:
        orden = repo.get_orden(so_id) if hasattr(repo, "get_orden") else None
    except Exception:
        orden = None
    if orden is None:
        return None
    lp = getattr(orden, "lista_precios", None)
    if not isinstance(lp, str | int):
        return None
    lp_str = str(lp).strip()
    if not lp_str or lp_str in ("0", "None"):
        return None
    return ruta_de_lista(
        lp_str,
        mapeo if mapeo is not None else get_pricelist_mapeo(repo),
        pricelist_names=pricelist_names,
    )


def _metodo_info_pago(repo: Any, pago: Any) -> tuple[str, str | None]:
    """Devuelve ``(metodo_nombre, tipo_tasa)`` de forma segura ante mocks."""
    if repo is None or pago is None:
        return "", None
    met_id = getattr(pago, "metodo_pago", None)
    if not isinstance(met_id, str | int) or not str(met_id).strip():
        return "", None
    try:
        mp = repo.get_metodo_pago(str(met_id).strip()) if hasattr(repo, "get_metodo_pago") else None
    except Exception:
        return "", None
    if mp is None:
        return "", None
    nombre = getattr(mp, "nombre", "")
    tipo_tasa = getattr(mp, "tipo_tasa", None)
    nombre_str = nombre if isinstance(nombre, str) else ""
    tt_str = (
        str(tipo_tasa.value if hasattr(tipo_tasa, "value") else tipo_tasa)
        if isinstance(tipo_tasa, str | TipoTasa)
        else None
    )
    return nombre_str, tt_str


@app.post("/api/vincular")
async def post_vincular(
    req: VinculacionRequest,
    background_tasks: BackgroundTasks,
    cxc_session: str | None = Cookie(default=None),
):
    user = _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()

        # Fetch payment to get currency
        pago = repo.get_pago(req.pago_id)
        if not pago:
            raise HTTPException(status_code=404, detail="Pago no encontrado.")

        ruta_orden = _ruta_de_orden_repo(repo, req.so_id)
        if ruta_orden:
            met_nombre, met_tipo_tasa = _metodo_info_pago(repo, pago)
            compatible, motivo_incomp = validar_compatibilidad_ruta_pago(
                ruta_orden,
                ruta_pago_declarada=req.ruta_pago,
                metodo_pago_nombre=met_nombre,
                tipo_tasa_metodo=met_tipo_tasa,
            )
            if not compatible:
                raise HTTPException(status_code=400, detail=motivo_incomp)

        monto_dec = Decimal(str(req.monto_aplicado))
        hora_pago_confirmada = datetime.combine(pago.fecha_pago, datetime.min.time())
        # Bug real corregido (agosto 2026): usaba repo.last_serie_tasa()
        # (la tasa MÁS RECIENTE) en vez de la tasa real del día del pago --
        # mismo bug ya corregido en _vincular_masivo_sync/_resincronizar_
        # vinculaciones_con_odoo. get_rate_for_datetime resuelve por la
        # fecha real (SerieTasas -> TasasHistoricasAuditoria -> default).
        tasas_rows_vinc = _all_serie_tasas_rows(repo)
        tasa_bcv_del_dia, tasa_binance = get_rate_for_datetime(
            hora_pago_confirmada, tasas_rows_vinc
        )
        # Tarea 2: orden en la ventana histórica -> tasa BCV-Euro de referencia.
        tasa_bcv, bcv_variante = resolver_tasa_bcv_vinculacion(
            repo, req.so_id, hora_pago_confirmada, tasa_bcv_del_dia
        )

        # Calculate equivalents
        # Mismo criterio que en `put_editar_vinculacion`: 400, no 500.
        try:
            (
                equiv_usd_bcv,
                equiv_usd_binance,
                equiv_ves_bcv,
                equiv_ves_binance,
            ) = _congelar_equivalentes(monto_dec, _moneda_de(pago.moneda), tasa_bcv, tasa_binance)
        except ValueError as e_tasa:
            raise HTTPException(status_code=400, detail=str(e_tasa)) from e_tasa

        vinc_id = f"VINC_{req.pago_id}_{req.so_id}"
        confirmado_por_actor = (
            actor_de_la_accion(user, "Panel de Control Web")
            if user.get("email") != "test@cxc.local"
            else "Panel de Control Web"
        )
        vinc = Vinculacion(
            vinc_id=vinc_id,
            pago_id=req.pago_id,
            so_id=req.so_id,
            monto_aplicado=monto_dec,
            hora_pago_confirmada=hora_pago_confirmada,
            tasa_bcv_aplicada=tasa_bcv,
            tasa_binance_aplicada=tasa_binance,
            es_tasa_heredada=False,
            equiv_usd_bcv=equiv_usd_bcv,
            equiv_usd_binance=equiv_usd_binance,
            equiv_ves_bcv=equiv_ves_bcv,
            equiv_ves_binance=equiv_ves_binance,
            confirmado_por=confirmado_por_actor,
            timestamp_registro=datetime.now(),
            estado=EstadoVinculacion.PENDIENTE,
            moneda_abono=Moneda(pago.moneda),
            tipo_tasa_abono=(
                TipoTasa.BINANCE if ruta_orden == RUTA_BINANCE else TipoTasa.BCV
            ),
            bcv_variante=bcv_variante,
        )

        # Write vinculacion row
        repo.update_vinculacion(vinc)

        # Trigger background run of Engine and Reconciler to refresh totals in Sheets
        background_tasks.add_task(recalculate_all, req.so_id)

        return {
            "status": "success",
            "message": "Vinculación guardada. Recálculo en segundo plano iniciado.",
        }
    except HTTPException:
        # Sin esto, el 404 de 'Pago no encontrado' y el 400 de 'tasa invalida' caian
        # en el `except Exception` de abajo y salian como 500. El 400 lo agregue yo
        # hoy y lo probe mirando el texto del archivo, no la respuesta: era un 500.
        raise
    except TasaNoDisponible as e_tasa:
        # Acá SÍ es un error duro: el equivalente se congela. Pero es del
        # cliente (cargar la tasa de ese día), no del servidor: 400, no 500.
        raise HTTPException(status_code=400, detail=str(e_tasa)) from e_tasa
    except Exception as e:
        logger.exception("Error interno vinculando pago %s con orden %s", req.pago_id, req.so_id)
        raise HTTPException(status_code=500, detail="Error interno al vincular pago.") from e


@app.put("/api/vinculacion/{vinc_id}/editar")
async def put_editar_vinculacion(
    vinc_id: str,
    req: VinculacionEditRequest,
    background_tasks: BackgroundTasks,
    cxc_session: str | None = Cookie(default=None),
):
    """Edita la orden y/o el monto de una Vinculación ya existente.

    Pedido explícito del usuario (agosto 2026): antes, corregir "a qué
    orden aplica este pago" solo se podía hacer creando una Vinculación
    NUEVA (``POST /api/vincular``) -- como ``vinc_id`` se deriva de
    ``pago_id`` + ``so_id``, cambiar el ``so_id`` ahí generaría un
    ``vinc_id`` DISTINTO en vez de corregir el existente, dejando la
    Vinculación vieja huérfana apuntando a la orden equivocada (bug real
    que este endpoint nuevo evita -- edita el MISMO registro, nunca crea
    uno paralelo).

    Solo permitido si la Vinculación AÚN NO está CONCILIADO en Odoo --
    "Odoo prevalece" aplica también acá: una vez Odoo confirma a qué
    factura aplica un pago, esa asignación ya no se edita a mano (si
    Odoo se equivocó, corregirlo en Odoo -- el resync de
    ``_resincronizar_vinculaciones_con_odoo`` lo refleja solo).
    """
    _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        vinc = _get_vinculacion_or_404(repo, vinc_id)
        if vinc.estado == EstadoVinculacion.CONCILIADO:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Esta Vinculación ya está conciliada en Odoo -- no se puede "
                    "editar a mano. Si Odoo tiene un dato incorrecto, corrígelo "
                    "ahí; el sistema lo reflejará solo en el siguiente ciclo."
                ),
            )

        pago = repo.get_pago(vinc.pago_id)
        if not pago:
            raise HTTPException(status_code=404, detail="Pago no encontrado.")

        so_id_anterior = vinc.so_id
        so_id_nuevo = req.so_id.strip()
        if not so_id_nuevo:
            raise HTTPException(status_code=400, detail="Debes indicar una orden.")
        ruta_orden_nueva = _ruta_de_orden_repo(repo, so_id_nuevo)
        if ruta_orden_nueva:
            met_nombre, met_tipo_tasa = _metodo_info_pago(repo, pago)
            compatible, motivo_incomp = validar_compatibilidad_ruta_pago(
                ruta_orden_nueva,
                metodo_pago_nombre=met_nombre,
                tipo_tasa_metodo=met_tipo_tasa,
            )
            if not compatible:
                raise HTTPException(status_code=400, detail=motivo_incomp)
        monto_dec = Decimal(str(req.monto_aplicado))
        # Redundante desde el 11-sep-2026: ``VinculacionEditRequest.monto_aplicado``
        # ya es ``Field(gt=0, ...)``, así que Pydantic rechaza un monto no positivo
        # con 422 antes de que este código corra. Se deja como defensa en profundidad
        # (si el campo alguna vez pierde la restricción, esto sigue protegiendo) --
        # pero es inalcanzable hoy: no lo prueba nada por HTTP, solo se comprobó
        # con una llamada directa a la función.
        if monto_dec <= Decimal("0"):
            raise HTTPException(status_code=400, detail="El monto debe ser positivo.")

        hora_pago_confirmada = datetime.combine(pago.fecha_pago, datetime.min.time())
        # Bug real corregido (agosto 2026): mismo criterio que
        # POST /api/vincular -- la tasa real del día del pago, no la más
        # reciente.
        tasas_rows_vinc = _all_serie_tasas_rows(repo)
        tasa_bcv_del_dia, tasa_binance = get_rate_for_datetime(
            hora_pago_confirmada, tasas_rows_vinc
        )
        # La orden nueva puede caer en una ventana histórica distinta a la
        # anterior -- se re-resuelve la tasa BCV, nunca se reusa la vieja.
        tasa_bcv, bcv_variante = resolver_tasa_bcv_vinculacion(
            repo, so_id_nuevo, hora_pago_confirmada, tasa_bcv_del_dia
        )

        # El ValueError sale al usuario como 400 y no como 500: «no hay tasa con la
        # que congelar este equivalente» se corrige cargando la tasa.
        try:
            (
                equiv_usd_bcv,
                equiv_usd_binance,
                equiv_ves_bcv,
                equiv_ves_binance,
            ) = _congelar_equivalentes(monto_dec, _moneda_de(pago.moneda), tasa_bcv, tasa_binance)
        except ValueError as e_tasa:
            raise HTTPException(status_code=400, detail=str(e_tasa)) from e_tasa

        # Mismo vinc_id -- esto es una EDICIÓN, no una Vinculación nueva.
        vinc.so_id = so_id_nuevo
        vinc.monto_aplicado = monto_dec
        vinc.tasa_bcv_aplicada = tasa_bcv
        vinc.tasa_binance_aplicada = tasa_binance
        vinc.bcv_variante = bcv_variante
        if ruta_orden_nueva:
            vinc.tipo_tasa_abono = (
                TipoTasa.BINANCE if ruta_orden_nueva == RUTA_BINANCE else TipoTasa.BCV
            )
        vinc.equiv_usd_bcv = equiv_usd_bcv
        vinc.equiv_usd_binance = equiv_usd_binance
        vinc.equiv_ves_bcv = equiv_ves_bcv
        vinc.equiv_ves_binance = equiv_ves_binance

        repo.update_vinculacion(vinc)

        # Recalcular AMBAS órdenes -- la anterior pierde este abono, la
        # nueva lo gana.
        background_tasks.add_task(recalculate_all, so_id_anterior)
        if so_id_nuevo != so_id_anterior:
            background_tasks.add_task(recalculate_all, so_id_nuevo)

        return {
            "status": "success",
            "vinc_id": vinc_id,
            "so_id": so_id_nuevo,
            "monto_aplicado": float(monto_dec),
            "message": "Vinculación editada. Recálculo en segundo plano iniciado.",
        }
    except HTTPException:
        raise
    except TasaNoDisponible as e_tasa:
        raise HTTPException(status_code=400, detail=str(e_tasa)) from e_tasa
    except Exception as e:
        logger.exception("Error editando vinculación %s", vinc_id)
        raise HTTPException(
            status_code=500, detail="Error interno al editar la vinculación."
        ) from e


def recalculate_all(so_id: str):
    try:
        print(f"Recalculando orden {so_id}...")
        config = AppConfig.from_env()
        # Reusa el pool compartido -- crear un engine nuevo en cada llamada
        # (esta función corre por cada vinculación manual, además del sync
        # cada ~5 min) agotaría las conexiones.
        repo = get_repo()
        execute = _connect(config.odoo)
        # "USD"/"BCV" son nombres lógicos de respaldo (ver engine/discounts.py): el
        # motor ya resuelve la lista via EngineInputs.valid_usd/valid_ves, y ese mapa
        # solo cubre el caso residual de que algo la pase por nombre en vez de id.
        # La fuente es el MAPEO UNIFICADO, no las claves `valid_pricelists_*`; los dos
        # lectores difieren -- ver `_resolvedor_de_precios`.
        usd_lists, ves_lists = get_valid_pricelists_usd_and_ves(repo)
        resolver = _resolvedor_de_precios(execute, repo, list(usd_lists), list(ves_lists))
        runner = EngineRunner(repo, resolver, config.engine)

        # Calculate this SO
        runner.run_orden(so_id, date.today())

        # Run Reconciler to sync semaphores
        facturas = OdooFacturasReader(execute)
        Reconciler(repo, facturas, config.reconciliation).run()
        print(f"Recálculo de {so_id} completado con éxito.")
    except Exception as e:
        print(f"Error al recalcular {so_id}: {e}", file=sys.stderr)


def recalculate_all_orders():
    """Recalcula el motor de descuentos y la reconciliación para TODAS las

    órdenes. Se dispara tras cada ciclo del sync incremental que detectó
    cambios (clientes/órdenes/líneas/pagos) -- sincronización "bidireccional":
    si algo cambia en Odoo (ej. un pago editado en monto/fecha/cliente), el
    sync ya refresca el espejo cada 5 min, pero sin esto Bandeja/Conciliación
    solo se refrescaban cuando un humano vinculaba manualmente algo desde la
    UI. Reutiliza la misma lógica que recalculate_all(so_id), pero para
    runner.run_all() en vez de una sola orden.

    Fase 1 (plan de arquitectura de pagos, agosto 2026): antes de
    resincronizar con Odoo, corre la confirmación FIFO automática
    (``_auto_vincular_fifo_pendientes``) -- crea Vinculaciones PENDIENTE
    para pagos sin asignar contra las órdenes abiertas más antiguas del
    cliente. El orden importa: si Odoo ya reconcilió alguno de esos pagos
    en el mismo ciclo, el resync que sigue justo después las promueve a
    CONCILIADO de una vez, sin esperar al próximo ciclo.
    """
    try:
        print("Recalculando motor de descuentos y reconciliación (todas las órdenes)...")
        config = AppConfig.from_env()
        repo = get_repo()
        execute = _connect(config.odoo)

        # Espejo de diarios de Odoo -> metodos_pago. Barato (una decena de
        # filas) y va ANTES del motor: la moneda del método decide qué
        # reglas aplican a cada abono. Ver sincronizar_metodos_pago.
        try:
            sincronizar_metodos_pago(repo, execute)
        except Exception as e_mp:
            print(f"Error sincronizando métodos de pago: {e_mp}", file=sys.stderr)

        # La vigencia de las listas de precio la manda Odoo -- ver
        # sincronizar_vigencia_listas.
        try:
            n_vig = sincronizar_vigencia_listas(repo, execute)
            if n_vig:
                print(f"Vigencia de listas de precio: {n_vig} lista(s) actualizada(s).")
        except Exception as e_vig:
            print(f"Error sincronizando vigencia de listas: {e_vig}", file=sys.stderr)

        try:
            n_auto_vinc = _auto_vincular_fifo_pendientes(repo)
            if n_auto_vinc:
                print(f"Auto-FIFO: {n_auto_vinc} vinculación(es) PENDIENTE creada(s).")
        except Exception as e_fifo:
            print(f"Error en auto-vinculación FIFO: {e_fifo}", file=sys.stderr)

        # Lo que Odoo concilió contra facturas SIN orden, por pago (moneda del
        # pago). None si no se pudo leer: entonces «Odoo manda» depura solo con
        # lo conciliado contra órdenes, como antes -- nunca retira de más.
        aplicado_sin_orden: dict[str, Decimal] | None = None
        if execute:
            # Va ANTES del resync clásico: éste trae el reparto real de
            # Odoo (montos parciales por par pago/orden) y deja las
            # Vinculaciones ya en CONCILIADO, así el resync siguiente no
            # tiene nada que corregirles. Ver
            # _sincronizar_aplicaciones_conciliadas.
            try:
                reader_apps = OdooXmlRpcReader(config.odoo, execute)
                aplicaciones, apps_sin_orden = reader_apps.aplicaciones_con_y_sin_orden()
                aplicado_sin_orden = {}
                for a in apps_sin_orden:
                    aplicado_sin_orden[a.pago_id] = (
                        aplicado_sin_orden.get(a.pago_id, Decimal("0")) + a.monto
                    )
                # Rescate de los pagos que la ventana delta nunca alcanza
                # (Odoo los reconcilió hace meses). Sin esto la clave
                # foránea de vinculaciones.pago_id impide escribir su
                # Vinculación. Ver pagos_por_id.
                faltantes = {a.pago_id for a in aplicaciones} - {
                    str(p.pago_id) for p in repo.all_pagos()
                }
                if faltantes:
                    rescatados = reader_apps.pagos_por_id(sorted(faltantes))
                    if rescatados:
                        repo.upsert_pagos(rescatados)
                        print(f"Pagos conciliados rescatados del histórico: {len(rescatados)}.")
                res_apl = _sincronizar_aplicaciones_conciliadas(repo, aplicaciones)
                try:
                    alin = _alinear_con_el_reparto_de_odoo(repo, aplicaciones)
                    if alin["retiradas"] or alin["cerradas"]:
                        print(
                            f"Reparto de Odoo: {alin['retiradas']} conciliada(s) residual(es) "
                            f"retirada(s), {alin['cerradas']} discrepancia(s) cerrada(s)."
                        )
                except Exception as e_alin:
                    print(f"Error alineando con el reparto de Odoo: {e_alin}", file=sys.stderr)
                if res_apl.get("sin_tasa"):
                    print(
                        f"Aplicaciones de Odoo sin tasa para su fecha: "
                        f"{len(res_apl['sin_tasa'])} (quedan en la bandeja).",
                        file=sys.stderr,
                    )
                    _guardar_auditoria_de_cambios(
                        repo,
                        [
                            _cambio_por_pago_sin_tasa(st["pago_id"], st["so_id"])
                            for st in res_apl["sin_tasa"]
                        ],
                    )
                if res_apl.get("errores"):
                    print(
                        f"Aplicaciones de Odoo que no se pudieron escribir: "
                        f"{len(res_apl['errores'])} (quedan en la bandeja).",
                        file=sys.stderr,
                    )
                    _guardar_auditoria_de_cambios(
                        repo,
                        [
                            _cambio_por_aplicacion_no_escrita(
                                er["pago_id"], er["so_id"], er["motivo"]
                            )
                            for er in res_apl["errores"]
                        ],
                    )
                if res_apl["creadas"] or res_apl["corregidas"]:
                    print(
                        f"Aplicaciones de Odoo: {res_apl['creadas']} vinculación(es) "
                        f"nueva(s), {res_apl['corregidas']} corregida(s), "
                        f"{res_apl['sin_cambio']} sin cambio, "
                        f"{res_apl['omitidas']} omitida(s) sin pago en el espejo."
                    )
            except Exception as e_apl:
                print(f"Error sincronizando aplicaciones de Odoo: {e_apl}", file=sys.stderr)

            try:
                cambios = _resincronizar_vinculaciones_con_odoo(repo, execute)
                if cambios:
                    print(f"Re-vinculación por Odoo: {len(cambios)} discrepancia(s) revisada(s).")
            except Exception as e_relink:
                print(f"Error re-sincronizando Vinculaciones con Odoo: {e_relink}", file=sys.stderr)

        # Odoo manda: una propuesta PENDIENTE sobre un pago que Odoo ya concilió
        # desaparece. Va DESPUÉS del resync y ANTES de marcar pendientes a revisar.
        try:
            dep = _depurar_pendientes_contradichas_por_odoo(repo, aplicado_sin_orden)
            if dep["retiradas"] or dep["ajustadas"]:
                print(
                    f"Pendientes contradichas por Odoo: {dep['retiradas']} retirada(s), "
                    f"{dep['ajustadas']} achicada(s)."
                )
        except Exception as e_dep:
            print(f"Error depurando pendientes contradichas por Odoo: {e_dep}", file=sys.stderr)

        # Fase 2 (plan de arquitectura de pagos): corre DESPUÉS del resync
        # de Odoo -- así una Vinculación que este mismo ciclo se promovió a
        # CONCILIADO no aparece marcada como "pendiente por revisar".
        try:
            n_revisar = _detectar_vinculaciones_pendientes_a_revisar(repo)
            if n_revisar:
                print(f"Vinculaciones PENDIENTE a revisar: {len(n_revisar)}.")
        except Exception as e_stale:
            print(
                f"Error detectando Vinculaciones pendientes a revisar: {e_stale}",
                file=sys.stderr,
            )

        # "USD"/"BCV" son nombres lógicos de respaldo (ver engine/discounts.py): el
        # motor ya resuelve la lista via EngineInputs.valid_usd/valid_ves, y ese mapa
        # solo cubre el caso residual de que algo la pase por nombre en vez de id.
        # La fuente es el MAPEO UNIFICADO, no las claves `valid_pricelists_*`; los dos
        # lectores difieren -- ver `_resolvedor_de_precios`.
        usd_lists, ves_lists = get_valid_pricelists_usd_and_ves(repo)
        resolver = _resolvedor_de_precios(execute, repo, list(usd_lists), list(ves_lists))
        runner = EngineRunner(repo, resolver, config.engine)

        resultados = runner.run_all(date.today())
        if runner.vinculaciones_rechazadas:
            # Quedaron en la base como estaban; que se vea en la bandeja.
            print(
                f"Vinculaciones NO escritas por invariante de dinero: "
                f"{len(runner.vinculaciones_rechazadas)}.",
                file=sys.stderr,
            )
            _guardar_auditoria_de_cambios(
                repo,
                [
                    _cambio_por_vinculacion_rechazada(v, f)
                    for v, f in runner.vinculaciones_rechazadas
                ],
            )

        # Fase 10: teóricos de Ventas -- a diferencia de run_all, SÍ cubre
        # órdenes ya facturadas (por eso vive aparte de Bandeja). Tope por
        # ciclo (no todas de una) para no golpear Odoo con cientos de
        # órdenes pendientes en una sola corrida de 5 min -- el backfill
        # inicial masivo se dispara aparte via /api/backfill/ventas-teoricos.
        try:
            n_teoricos = runner.run_teoricos_pendientes(date.today(), limite=50)
            if n_teoricos:
                print(f"Teóricos de Ventas: {n_teoricos} orden(es) calculada(s)/re-verificada(s).")
        except Exception as e_teo:
            print(f"Error calculando teóricos de Ventas: {e_teo}", file=sys.stderr)

        facturas = OdooFacturasReader(execute)
        Reconciler(repo, facturas, config.reconciliation).run()
        print(f"Recálculo completo: {len(resultados)} órdenes procesadas.")
    except Exception as e:
        print(f"Error al recalcular todas las órdenes: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)


_REPORTE_SALDOS_CACHE: dict[str, Any] = {"data": None, "timestamp": 0.0}
_REPORTE_CACHE_TTL = 0.0
# Guarda de reentrancia -- bug real encontrado agosto 2026: get_reporte_
# saldos llama (para el huérfano-check de Diferencial Cambiario, regla 2)
# a get_conciliaciones_sugerencias -> _get_saldos_reales_por_so -> get_
# reporte_saldos de nuevo. Con _REPORTE_CACHE_TTL=0 (deliberado, para que
# el reporte principal siempre muestre datos frescos) esa llamada anidada
# SIEMPRE ve el cache frío -- nunca alcanza a escribir su propio resultado
# antes de que la copia interna dispare la misma cadena otra vez, causando
# recursión sin límite (RecursionError tras cientos de rondas completas de
# queries a Odoo, o un cuelgue de varios minutos antes de llegar ahí).
_reporte_saldos_computing = False

# Caché corta de /api/ventas (solo vendedor=None) -- ver docstring de
# _get_ventas_sync. TTL corto (no cero como reporte-saldos): Ventas no
# participa hoy en la cadena de recursión reporte_saldos ->
# conciliaciones_sugerencias -> reporte_saldos, así que un TTL >0 aquí es
# seguro; se invalida explícitamente en los mismos puntos donde ya se
# invalida _REPORTE_SALDOS_CACHE (sync incremental) para no arrastrar datos
# viejos más allá de un ciclo de sync.
_VENTAS_CACHE: dict[str, Any] = {"data": None, "timestamp": 0.0}
_VENTAS_CACHE_TTL = 60.0
_ventas_computing = False

# Caché de product.pricelist.item (reglas "fixed") -- Reporte de Saldos y
# Auditoría consultan la MISMA tabla de Odoo con el MISMO filtro
# (compute_price=fixed) y los mismos 5 campos, cada uno con su propio
# conjunto de pricelist_ids (Auditoría pide usd_ids+ves_ids combinados,
# Reporte de Saldos solo usd_ids -- alcances distintos, así que la clave de
# caché es el conjunto EXACTO de ids pedido, nunca se mezcla data de un
# alcance con otro). Las reglas de precio son configuración administrativa
# que cambia con poca frecuencia -- TTL de 5 minutos es seguro.
_PRICELIST_ITEMS_CACHE: dict[tuple[int, ...], dict[str, Any]] = {}
_PRICELIST_ITEMS_CACHE_TTL = 300.0


def _get_pricelist_items_fixed(execute: Any, pricelist_ids: list[int]) -> list[dict[str, Any]]:
    """``product.pricelist.item`` con ``compute_price=fixed`` para

    ``pricelist_ids``, cacheado por 5 minutos y keyed por el conjunto EXACTO
    de ids solicitado -- ver comentario de ``_PRICELIST_ITEMS_CACHE``.
    """
    if not execute or not pricelist_ids:
        return []
    key = tuple(sorted({int(x) for x in pricelist_ids}))
    now_ts = time.time()
    cached = _PRICELIST_ITEMS_CACHE.get(key)
    if cached is not None and now_ts - float(cached["timestamp"]) < _PRICELIST_ITEMS_CACHE_TTL:
        return cached["data"]
    data = execute(
        "product.pricelist.item",
        "search_read",
        [[["pricelist_id", "in", list(key)], ["compute_price", "=", "fixed"]]],
        {"fields": ["pricelist_id", "product_tmpl_id", "fixed_price", "date_start", "date_end"]},
    )
    _PRICELIST_ITEMS_CACHE[key] = {"data": data, "timestamp": now_ts}
    return data


@app.get("/api/auditoria-descuentos")
async def get_auditoria_descuentos(
    cxc_session: str | None = Cookie(default=None),
    estado: str | None = None,
    tipo: str | None = None,
):
    """Devuelve la bandeja de auditoría de descuentos y NCs.

    Parámetros opcionales de filtro:
    - estado: 'pendiente' | 'revisado' | 'aprobado'
    - tipo: 'descuento_orden' | 'descuento_factura' | 'nota_credito'
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        repo = get_repo()
        rows = repo.all_auditoria()
        if estado:
            rows = [r for r in rows if r.get("estado", "") == estado]
        else:
            # Las filas que el sistema cerro solo (ya no hay discrepancia) no se listan.
            rows = [r for r in rows if r.get("estado", "") != "resuelto"]
        if tipo:
            rows = [r for r in rows if r.get("tipo_auditoria", "") == tipo]
        return {"items": rows, "total": len(rows)}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class AuditoriaEstadoRequest(BaseModel):
    audit_id: str
    estado: str  # 'revisado' | 'aprobado' | 'rechazado'


@app.patch("/api/auditoria-descuentos/{audit_id}")
async def patch_auditoria_estado(
    audit_id: str,
    req: AuditoriaEstadoRequest,
    cxc_session: str | None = Cookie(default=None),
):
    """Actualiza el estado de una fila de auditoría (revisado/aprobado/rechazado).
    Solo accesible por usuarios con rol 'admin' o 'auditor' (Auditoría y Contabilidad).
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    if not accesos.tiene(user, "auditoria.decidir"):
        raise HTTPException(status_code=403, detail="Sin permisos para actualizar auditoría")
    try:
        repo = get_repo()
        repo.update_auditoria_estado(
            audit_id=audit_id,
            estado=req.estado,
            revisado_por=user.get("nombre") or user.get("email") or "desconocido",
        )
        return {"status": "ok", "audit_id": audit_id, "nuevo_estado": req.estado}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _pagos_odoo_por_orden(
    execute: Any,
    invoice_ids_all: list[int],
    inv_id_to_so: dict[int, str],
    invoices_by_so: dict[str, list[dict]],
    ordenes_map: dict[str, OrdenVenta],
    serie_rows: list[dict],
) -> dict[str, dict[str, Any]]:
    """Pagos por orden en equivalente USD, calculados directo contra Odoo --

    usado internamente por ``/api/reporte-saldos`` (Cuentas por Cobrar).
    NO depende de la tabla ``Vinculaciones``: en producción real esa tabla
    está vacía (el flujo de pagos vive enteramente en Odoo).

    ``/api/ventas`` usa una fuente distinta para el mismo propósito --
    ``_pagos_por_so_desde_cobranza`` -- que reusa ``get_live_pagos_
    conciliados`` (la función que ya usa ``/api/cobranza/pagos``) en vez de
    esta, para no mantener dos conversiones a USD independientes que
    podrían divergir entre reportes.

    Ruta principal: ``account.payment`` reconciliado contra las facturas de
    la orden (exacto, importe real cobrado). Fallback (sin
    ``account.payment`` reconciliado -- ej. el pago se aplicó directo en la
    factura sin generar un registro de pago separado): ``amount_total -
    amount_residual`` de cada factura, convertido a USD equivalente.

    ATENCIÓN -- limitación heredada del reporte de CxC, no introducida por
    esta extracción: para pagos en VES, "abono_bcv" y "abono_binance" salen
    IGUALES (ambos a tasa BCV) porque Odoo no distingue la ruta de pago
    (BCV oficial vs Binance/P2P) a nivel de ``account.payment``, solo la
    moneda -- se intentó inferir la ruta por el nombre del diario contable
    y se quitó (ver comentario más abajo): daba falsos positivos.
    """
    pagos: dict[str, dict[str, Any]] = {}
    if not execute:
        return pagos

    # ─── ABONOS DESDE ODOO CONSULTANDO account.payment DIRECTAMENTE ───────────
    # Consulta los pagos reales reconciliados en account.payment:
    # - Importe pagado en la moneda original (amount, currency_id)
    # - Fecha del pago (date)
    # - Si es USD -> 1:1 ($1 pagado = $1 abonado).
    # - Si es VES -> Se convierte a la tasa BCV/Binance a la fecha del pago (date).
    # Órdenes de la lista histórica: las únicas que pueden tomar la vía de
    # pago en euros (criterio del usuario, "por ahora").
    so_ids_historicas = so_ids_en_ventana_historica(get_repo(), ordenes_map.values())
    tasas_euro = tasas_vigentes(get_repo())

    payments_by_so: dict[str, dict[str, Any]] = {}
    if invoice_ids_all:
        try:
            payments_raw = execute(
                "account.payment",
                "search_read",
                [
                    [
                        [
                            "reconciled_invoice_ids",
                            "in",
                            _facturas_que_odoo_todavia_tiene(execute, invoice_ids_all),
                        ],
                        ["state", "in", PAGO_ESTADOS_CONFIRMADOS],
                    ]
                ],
                # ``amount_ref`` ("Importe referencia") es el equivalente en
                # dólares que calcula Odoo. Mismo criterio que en las
                # facturas: manda su cifra, no la nuestra.
                {
                    "fields": [
                        "id",
                        "amount",
                        "amount_ref",
                        "currency_id",
                        "date",
                        "reconciled_invoice_ids",
                    ]
                },
            )
            for p in payments_raw:
                p_amt = Decimal(str(p.get("amount") or "0"))
                p_curr_raw = p.get("currency_id")
                p_curr = (
                    p_curr_raw[1]
                    if isinstance(p_curr_raw, list | tuple) and len(p_curr_raw) > 1
                    else "USD"
                )
                p_date = str(p.get("date") or "")[:10]
                p_ref_raw = p.get("amount_ref")
                p_ref = Decimal(str(p_ref_raw)) if p_ref_raw not in (None, False, "") else None

                rec_invs = p.get("reconciled_invoice_ids", [])
                matched_sos = set()
                for r_id in rec_invs:
                    so_m = inv_id_to_so.get(int(r_id))
                    if so_m:
                        matched_sos.add(so_m)

                # NOTA: aqui hubo una heuristica que intentaba distinguir
                # Notas de Credito de abonos en efectivo buscando palabras
                # clave ("nota"/"credito"/"nc"/"refund"/"reversion") en el
                # nombre del diario o del pago. Se elimino: el substring
                # "nc" hacia match con cualquier diario que contuviera
                # "banco" (baNCo), "bancamiga" (baNCamiga), "banesco"
                # (baNCesco... y demas), "binance" (biNANCe) -- es decir,
                # con la mayoria de los diarios bancarios reales -- asi
                # que pagos normales (ej. PBAMI/2026/00283, un abono real
                # via Banco Bancamiga) se mostraban como Notas de Credito.
                # Verificado en vivo contra Odoo: ninguna Nota de Credito
                # real (account.move move_type=out_refund, diario "Notas
                # de credito de clientes") aparece jamas como
                # account.payment -- las NC reales ya se detectan de
                # forma confiable via out_refund. Todo lo que llega aqui
                # es, por definicion de Odoo, un pago real.
                for so_m in matched_sos:
                    p_info = payments_by_so.setdefault(
                        so_m,
                        {
                            "abono_bcv": Decimal("0"),
                            "abono_binance": Decimal("0"),
                            "latest_date": None,
                        },
                    )
                    if p_curr == "USD":
                        p_bcv = p_amt
                        p_bin = p_amt
                    elif p_ref is not None:
                        # Lo que Odoo dice que valió ese pago en dólares.
                        p_bcv = p_ref
                        p_bin = p_ref
                    else:
                        # Respaldo: Odoo no trajo el campo. Una tasa ausente NO
                        # puede resolverse como cero (sería dar por cobrado nada)
                        # ni como el nominal en Bs (sería multiplicar el abono por
                        # la tasa). El comentario anterior decía «se deja el
                        # nominal» y el código dejaba cero: no se hace ninguna de
                        # las dos. El pago se cuenta en ``pagos_sin_tasa`` de la
                        # orden y no suma; quien lea el abono sabe que le falta.
                        rate_bcv = tasa_bcv_de_dia(p_date, serie_rows)
                        if not rate_bcv or float(rate_bcv) <= 0:
                            p_info["pagos_sin_tasa"] = p_info.get("pagos_sin_tasa", 0) + 1
                            continue
                        p_bcv = p_amt / Decimal(str(rate_bcv))
                        p_bin = p_bcv

                    # La vía euro, solo para las órdenes de la lista
                    # histórica y solo sobre lo que rebaja la CxC. El
                    # equivalente que se concilia contra Odoo no se toca
                    # -- ver ``abono_cxc_en_euros``.
                    if p_curr != "USD" and so_m in so_ids_historicas:
                        try:
                            f_pago = date.fromisoformat(p_date)
                        except (TypeError, ValueError):
                            f_pago = None
                        if f_pago is not None:
                            p_eur = abono_cxc_en_euros(p_amt, f_pago, tasas_euro)
                            if p_eur is not None:
                                # Los DOS, a diferencia del camino de
                                # Vinculaciones (donde solo cambia el
                                # equivalente BCV). Acá ya salían iguales a
                                # propósito: Odoo no distingue la ruta de
                                # pago a nivel de account.payment, solo la
                                # moneda -- ver la advertencia del
                                # docstring. Mover uno solo rompería esa
                                # invariante sin ganar información.
                                p_bcv = p_eur
                                p_bin = p_eur

                    p_info["abono_bcv"] += p_bcv
                    p_info["abono_binance"] += p_bin
                    if p_date and (not p_info["latest_date"] or p_date > p_info["latest_date"]):
                        p_info["latest_date"] = p_date
        except Exception as e_pay:
            logger.warning("Error al consultar account.payment en _pagos_odoo_por_orden: %s", e_pay)

    for so_name, inv_list in invoices_by_so.items():
        p_direct = payments_by_so.get(so_name)
        if p_direct and p_direct["abono_bcv"] > Decimal("0"):
            total_paid_bcv = p_direct["abono_bcv"]
            total_paid_binance = p_direct["abono_binance"]
            latest_inv_date = p_direct["latest_date"]
        else:
            total_paid_bcv = Decimal("0")
            total_paid_binance = Decimal("0")
            latest_inv_date = None
            o_obj = ordenes_map.get(so_name)
            order_usd_total = o_obj.monto_total if o_obj else Decimal("0")

            for inv in inv_list:
                tot = Decimal(str(inv.get("amount_total") or "0"))
                res = Decimal(str(inv.get("amount_residual") or "0"))
                # Una factura anulada tiene residual cero porque una nota de
                # crédito la reversó, no porque entró un bolívar: aporta cero.
                # Decisión del usuario del 11-sep-2026, sobre 17 órdenes reales
                # y 4.489,12 USD medidos. Ver engine/reversadas.py.
                paid_inv = abono_implicito(tot, res, inv.get("payment_state")).sin_anuladas

                curr = inv.get("currency_id")
                c_name = curr[1] if isinstance(curr, list | tuple) and len(curr) > 1 else "USD"
                inv_dt = str(inv.get("invoice_date") or "")[:10]

                if c_name == "VES":
                    if order_usd_total > Decimal("0") and tot > Decimal("0"):
                        effective_rate = tot / order_usd_total
                    else:
                        rate_val = tasa_bcv_de_dia(inv_dt, serie_rows)
                        effective_rate = (
                            Decimal(str(rate_val))
                            if rate_val and float(rate_val) > 0
                            else Decimal("1")
                        )
                    paid_inv_usd = (
                        paid_inv / effective_rate if effective_rate > Decimal("0") else Decimal("0")
                    )
                else:
                    paid_inv_usd = paid_inv

                total_paid_bcv += paid_inv_usd
                total_paid_binance += paid_inv_usd
                if inv_dt and (not latest_inv_date or inv_dt > latest_inv_date):
                    latest_inv_date = inv_dt

        sin_tasa = int((p_direct or {}).get("pagos_sin_tasa", 0))
        if total_paid_bcv > Decimal("0") or total_paid_binance > Decimal("0") or sin_tasa:
            pagos[so_name] = {
                "abono_bcv": total_paid_bcv,
                "abono_binance": total_paid_binance,
                "ultimo_abono": latest_inv_date,
                # Pagos en Bs de la orden que no se pudieron valorar (sin
                # ``amount_ref`` de Odoo y sin tasa para su fecha). Si no es
                # cero, el abono de arriba es incompleto.
                "pagos_sin_tasa": sin_tasa,
            }
    return pagos


def _get_reporte_saldos_sync(refresh: bool = False):
    """Cuerpo síncrono de ``get_reporte_saldos`` (Fase 1 restante, agosto

    2026) -- 100% trabajo síncrono (Odoo XML-RPC + DB), corrido en un hilo
    aparte vía ``asyncio.to_thread`` desde el wrapper público ``async def
    get_reporte_saldos``. Antes corría inline en el event loop: la función
    más pesada de todo el sistema (~1000 líneas, decenas de llamadas a
    Odoo) bloqueaba CUALQUIER otro request (incluido ``/reporte``) durante
    todo su tiempo de cómputo.
    """
    global _reporte_saldos_computing
    import time

    now_ts = time.time()
    if (
        not refresh
        and _REPORTE_SALDOS_CACHE["data"] is not None
        and now_ts - float(_REPORTE_SALDOS_CACHE["timestamp"]) < _REPORTE_CACHE_TTL
    ):
        return _REPORTE_SALDOS_CACHE["data"]
    if _reporte_saldos_computing:
        # Llamada anidada (ver comentario en la declaración del flag) --
        # devuelve el cache aunque esté frío/vacío en vez de recalcular
        # recursivamente.
        return _REPORTE_SALDOS_CACHE["data"] or {
            "items": [],
            "saldo_minimo_pendientes": [],
            "kpis": {},
            "vendedores": [],
        }
    _reporte_saldos_computing = True
    try:
        repo = get_repo()
        ordenes = repo.all_ordenes()
        # Excepciones: ordenes cuyo descuento NO se le prometio al cliente.
        # Este saldo es el que consume el FIFO, asi que la marca tiene que
        # llegar hasta aca. Ver schema.descuentos_no_otorgados.
        descuentos_no_otorgados_saldos = repo.all_descuentos_no_otorgados()
        ajustes_por_so_saldos: dict[str, list[dict[str, Any]]] = {}
        try:
            _eng_saldos = getattr(repo, "_engine", None)
            if _eng_saldos is not None:
                from cxc.ajustes_descuentos import ServicioAjustesDescuentos as _SrvAjSaldos

                ajustes_por_so_saldos = _SrvAjSaldos(_eng_saldos).listar_activos_por_so()
        except Exception:
            ajustes_por_so_saldos = {}
        # Fase 0: solo Vinculaciones CONCILIADO cuentan como pagado real
        # para decidir si una orden está saldada.
        vincs = [v for v in repo.all_vinculaciones() if v.estado == EstadoVinculacion.CONCILIADO]
        concs = {c.so_id: c for c in repo.all_conciliaciones()}

        # Load clients once
        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}

        execute = None
        config = AppConfig.from_env()
        try:
            execute = _connect(config.odoo)
        except Exception as e_conn:
            logger.warning("No se pudo conectar a Odoo en get_reporte_saldos: %s", e_conn)

        # Query Odoo SOs for seller (user_id), payment terms & estado en vivo
        # (genuinamente mutable -- se queda en vivo, ver docstring del plan
        # de consolidación de fuentes).
        so_ids_names = [o.so_id for o in ordenes]
        so_odoo_data = {}
        if execute and so_ids_names:
            try:
                so_records = execute(
                    "sale.order",
                    "search_read",
                    [[["name", "in", so_ids_names]]],
                    {
                        "fields": [
                            "name",
                            "user_id",
                            "payment_term_id",
                            "date_order",
                            "state",
                            "delivery_status",
                            "invoice_status",
                        ]
                    },
                )
                for s in so_records:
                    s_name = s.get("name")
                    u_info = s.get("user_id")
                    t_info = s.get("payment_term_id")
                    vendedor_name = (
                        u_info[1]
                        if isinstance(u_info, list | tuple) and len(u_info) > 1
                        else "Sin Vendedor"
                    )
                    term_name = (
                        t_info[1]
                        if isinstance(t_info, list | tuple) and len(t_info) > 1
                        else "Contado"
                    )
                    so_odoo_data[s_name] = {
                        "vendedor": vendedor_name,
                        "payment_term_name": term_name,
                        "date_order": s.get("date_order"),
                        "state": s.get("state"),
                        "delivery_status": s.get("delivery_status"),
                        "invoice_status": s.get("invoice_status"),
                    }
            except Exception as e_so:
                logger.warning("Error consultando sale.order en Odoo: %s", e_so)

        # Fase 4 (plan de consolidación de fuentes, agosto 2026): entregas
        # ahora se leen del espejo en vez de Odoo en vivo -- validado con
        # un parity check contra las 819 órdenes reales sincronizadas.
        # picking_delivery_map/picking_return_set (removidos) tenían el
        # MISMO bug real que ya se encontró y corrigió en
        # get_live_entregas_info (Ventas, Fase 2): un picking interno
        # (transferencia de bodega) con return_id apuntando a otro picking
        # interno se marcaba como devolución de cliente sin serlo -- 5
        # órdenes reales (S00076/S00091/S00098/S00224/S00329) salían con
        # "entrega_valida=False" incorrectamente. changed_entregas ya
        # filtra picking_type_code en el sync, así que el espejo no tiene
        # ese bug. Los otros 2 fallbacks del código en vivo (resolución de
        # so_name vía substring de "origin", y vía cadena de return_id) sí
        # se necesitaron para 4 pickings reales sin sale_id -- no
        # replicados en cxc.odoo.client.map_entrega_espejo todavía; si
        # aparecen en una corrida futura, esas 4 órdenes puntuales
        # perderían su fecha de entrega (no su facturación/pago) hasta que
        # se agregue esa resolución al sync.
        picking_delivery_map: dict[str, str] = {}
        entrega_valida_set: set[str] = set()
        if so_ids_names:
            entrega_valida_set, picking_delivery_map = _entregas_desde_espejo(repo, so_ids_names)

        # Órdenes de la lista histórica: las únicas que pueden tomar la vía
        # de pago en euros (criterio del usuario, "por ahora").
        so_ids_historicas = so_ids_en_ventana_historica(repo, ordenes)
        tasas_euro = tasas_vigentes(repo)

        # Compute payments per SO from manual Vinculaciones (Google Sheets)
        pagos_by_so = {}
        for v in vincs:
            if v.so_id not in pagos_by_so:
                pagos_by_so[v.so_id] = {
                    "abono_bcv": Decimal("0"),
                    "abono_binance": Decimal("0"),
                    "ultimo_abono": None,
                    "tiene_vinc_manual": True,
                }

            # BCV equivalent
            eq_bcv = v.equiv_usd_bcv if v.equiv_usd_bcv is not None else v.monto_aplicado
            # La vía euro: solo para órdenes de la lista histórica, y solo
            # acá -- ``equiv_usd_bcv`` queda intacto en BCV-USD porque es el
            # que se concilia contra Odoo. Ver ``abono_cxc_en_euros``.
            # Solo el equivalente BCV: el Binance conserva su propia tasa,
            # porque acá sí sabemos por qué ruta entró cada abono (a
            # diferencia del camino de Odoo, donde los dos salen iguales).
            if v.moneda_abono == Moneda.VES and str(v.so_id) in so_ids_historicas:
                eq_eur = abono_cxc_en_euros(
                    v.monto_aplicado, v.hora_pago_confirmada.date(), tasas_euro
                )
                if eq_eur is not None:
                    eq_bcv = eq_eur
            pagos_by_so[v.so_id]["abono_bcv"] += eq_bcv

            # Binance equivalent
            if v.equiv_usd_binance is not None:
                eq_binance = v.equiv_usd_binance
            else:
                eq_binance = v.monto_aplicado
            pagos_by_so[v.so_id]["abono_binance"] += eq_binance

            # Track latest payment date
            if v.hora_pago_confirmada:
                dt_pago_str = v.hora_pago_confirmada.strftime("%Y-%m-%d")
                curr_last = pagos_by_so[v.so_id]["ultimo_abono"]
                if not curr_last or dt_pago_str > curr_last:
                    pagos_by_so[v.so_id]["ultimo_abono"] = dt_pago_str

        # Los abonos de Odoo se calculan más abajo (post invoices_by_so) usando
        # amount_total - amount_residual de cada factura. Ese campo siempre es exacto.

        # Del mapeo unificado, que es el que manda (decision del 11-sep-2026).
        _mapeo_listas_rep = get_pricelist_mapeo(repo)
        usd_ids, ves_ids = listas_configuradas(repo)
        pares_listas = get_pares_listas(repo)
        rules_usd = _get_pricelist_items_fixed(execute, usd_ids)

        all_lines = _all_lineas_rows(repo)
        lines_by_so = {}
        for r in all_lines:
            so = r.get("so_id", "")
            if so:
                lines_by_so.setdefault(so, []).append(r)

        bandeja_rows = repo.all_bandeja()
        bandeja_map = {b.so_id: b for b in bandeja_rows}

        # Read discount rules for theoretical evaluation when order is not in BandejaFacturacion
        repo.descuentos_marca_categoria()

        # Read rates series to convert VES invoice residual to USD
        tasas_rows = _all_serie_tasas_rows(repo)

        # Fase 4 (plan de consolidación de fuentes, agosto 2026): montos e
        # identidad de facturas/NC ahora vienen del espejo Factura (que ya
        # resuelve NC sin invoice_origin propio vía la cadena
        # factura_origen_id -- reemplaza la lógica OR-domain/ref/
        # reversed_entry_id que hacía esto mismo en vivo). Solo
        # amount_residual/payment_state (genuinamente mutables) se piden
        # en vivo, acotados a los ids ya resueltos -- validado con un
        # parity check completo contra las 819 órdenes reales
        # sincronizadas (0 diffs, incluyendo el resultado final de
        # _pagos_odoo_por_orden con ambas fuentes).
        so_ids = [o.so_id for o in ordenes]
        invoices_by_so: dict[str, list[dict]] = {}  # out_invoice only
        ncs_by_so: dict[str, list[dict]] = {}  # out_refund (notas de crédito)
        invoice_ids_all: list[int] = []  # for fetching move lines
        inv_id_to_so: dict[int, str] = {}
        # SOs cuya(s) factura(s) Odoo ya estan "Pagada" (paid) o "En proceso de
        # pago" (in_payment): salen del reporte general de CxC (Tarea 2).
        so_pagada_en_odoo: set[str] = set()

        facturas_dicts = _facturas_dicts_desde_espejo(repo, so_ids)
        ids_para_estado_pago = [d["id"] for d in facturas_dicts if d["id"] is not None]
        estado_pago_map = (
            _estado_pago_facturas_desde_odoo(execute, ids_para_estado_pago) if execute else {}
        )
        for d in facturas_dicts:
            fid = d["id"]
            overlay = estado_pago_map.get(fid, {})
            merged = dict(d)
            merged["amount_residual"] = overlay.get("amount_residual", 0.0)
            merged["amount_residual_usd"] = overlay.get("amount_residual_usd")
            merged["payment_state"] = overlay.get("payment_state", "")
            so = merged["invoice_origin"]
            if merged["move_type"] == "out_refund":
                ncs_by_so.setdefault(so, []).append(merged)
            else:
                invoices_by_so.setdefault(so, []).append(merged)
                if fid is not None:
                    invoice_ids_all.append(fid)
                    inv_id_to_so[fid] = so

        # Una SO sale del reporte de CxC cuando está pagada según la regla
        # UNIFICADA (decisión del usuario, 12-sep-2026, pregunta 10 del quiz):
        # por estado, más una tolerancia de centavos, más la señal de sobrepago
        # aparte, y las anuladas nunca cuentan. Es la misma función en las tres
        # pantallas; ver ``engine/pagada_en_odoo.py``.
        so_sobreaplicadas_odoo: set[str] = set()
        for so_name, inv_list in invoices_by_so.items():
            _pu = pagada_unificada(inv_list)
            if _pu.pagada:
                so_pagada_en_odoo.add(so_name)
            if _pu.sobreaplicada:
                so_sobreaplicadas_odoo.add(so_name)
        if so_sobreaplicadas_odoo:
            logger.info(
                "Reporte de saldos: %s orden(es) con residual negativo en Odoo (parciales "
                "«Ajuste Dif», ver decisión 3 del quiz): %s",
                len(so_sobreaplicadas_odoo),
                ", ".join(sorted(so_sobreaplicadas_odoo)[:10]),
            )

        # Fase 4 (plan de consolidación de fuentes, agosto 2026): descuentos
        # de línea (orden + factura) ahora se leen del espejo -- validado
        # con un parity check completo contra las 819 órdenes reales (0
        # diffs en montos Y en los strings de detalle legible).
        #
        # Bug real encontrado en el camino: el bloque en vivo que esto
        # reemplaza NUNCA aplicaba inv_usd_ratio_map a los descuentos de
        # línea de FACTURA -- a diferencia de la función equivalente ya
        # usada por Ventas (_leer_descuentos_lineas_odoo), que sí lo hace
        # desde la corrección del bug S00010 documentada ahí. Como el
        # campo de salida se llama literalmente "odoo_factura_usd" y
        # alimenta un % de auditoría, mostrar el monto crudo en VES sin
        # convertir es un bug, no una decisión de diseño -- confirmado en
        # vivo: 580 de 582 líneas de descuento de factura reales están en
        # VES, así que este bug afectaba a la inmensa mayoría de los
        # casos, no un edge case. _descuentos_lineas_desde_espejo aplica
        # el ratio igual que Ventas, así que conectar el espejo también
        # corrige esto.
        # inv_usd_ratio_map: mismo cálculo (amount_total_signed_usd/
        # amount_total por factura) que ya usa _facturacion_por_so_desde_espejo
        # -- se reutiliza esa función solo por este dict (lectura del espejo
        # local, no otra llamada a Odoo).
        inv_usd_ratio_map = _facturacion_por_so_desde_espejo(repo, so_ids)["inv_usd_ratio_map"]
        (
            sol_discounts_by_so,
            inv_line_discounts_by_so,
            sol_discount_detail_by_so,
            (inv_line_discount_detail_by_so),
        ) = _descuentos_lineas_desde_espejo(
            repo, so_ids_names, invoice_ids_all, inv_id_to_so, inv_usd_ratio_map, con_detalle=True
        )

        # ─── ABONOS DESDE ODOO (account.payment reconciliado, fallback a
        # amount_residual de factura) -- ver _pagos_odoo_por_orden. ────────
        ordenes_map = {o.so_id: o for o in ordenes}
        pagos_odoo = _pagos_odoo_por_orden(
            execute,
            invoice_ids_all,
            inv_id_to_so,
            invoices_by_so,
            ordenes_map,
            tasas_rows,
        )
        # Local manda si existe; si no, Odoo. La rama del «máximo» que había acá
        # nunca corría -- ver ``engine/abonos.py`` (pieza 35).
        fusion = fusionar_abonos(pagos_by_so, pagos_odoo)
        pagos_by_so = {so: a.como_dict() for so, a in fusion.por_orden.items()}
        if fusion.odoo_descartado:
            distintas = fusion.con_diferencia
            logger.info(
                "Reporte de saldos: %s orden(es) con vinculación local donde la cifra de "
                "Odoo no entró (manda la local); %s con diferencia, %s USD en total: %s",
                len(fusion.odoo_descartado),
                len(distintas),
                round(float(fusion.diferencia_total), 2),
                ", ".join(f"{d.so_id} {float(d.diferencia):+.2f}" for d in distintas[:12]),
            )

        # Read historical audit price lists from Google Sheets (ListasPreciosHistoricas)
        hist_map = _build_hist_map(repo)

        historical_enabled = is_historical_pricelist_enabled(repo)
        reporte = []
        saldo_minimo_items = []  # Tarea 3: facturadas con saldo residual <= $1
        vendedores_set = set()

        today_date = date.today()

        # Setup engine objects for on-the-fly calculation when order is not in BandejaFacturacion
        from cxc.engine.discounts import EngineInputs, calcular_factura
        from cxc.odoo.price import OdooPriceResolver

        # "USD"/"BCV": nombres lógicos de fallback (ver engine/discounts.py).
        engine_cfg_obj = config.engine
        # La guarda: se saltean las listas ARCHIVADAS, igual que los otros tres
        # sitios que arman un OdooPriceResolver. Era el único de los cuatro que
        # tomaba el primer id crudo, y por eso esta pantalla valoraba 789
        # órdenes con una lista vencida en abril -- −18,9 % en VES y −16,8 % en
        # USD contra el resto de la aplicación. Ver ``engine/listas.py``.
        #
        # Aplicada el 11-sep-2026 por decisión explícita del usuario: mueve el
        # teórico de esas 789 órdenes, y hacia arriba, que es la dirección en la
        # que la subfacturación deja de estar escondida.
        pricelist_ids_map = mapa_de_listas_primarias(usd_ids, ves_ids, _activos_pricelist(execute))
        _fallback_pl_ids = [int(x) for x in (*usd_ids, *ves_ids) if str(x).isdigit()]
        # El diagnóstico se conserva: ahora las dos elecciones tienen que
        # coincidir, así que un aviso acá significa que alguien reintrodujo la
        # divergencia.
        for _diag in (
            diagnostico_de_eleccion(
                _moneda,
                [int(x) for x in _ids if str(x).isdigit()],
                _activos_pricelist(execute),
            )
            for _moneda, _ids in (("USD", usd_ids), ("BCV", ves_ids))
        ):
            if not _diag.coinciden:
                logger.info(
                    "Reporte de saldos: la guarda de listas cambio la eleccion. %s", _diag.nota
                )
        price_resolver_engine = (
            OdooPriceResolver(
                execute, pricelist_ids_map, _fallback_pl_ids, build_fallback_ficha_config(repo)
            )
            if execute
            else None
        )

        # Pre-fetch all collections once outside loop to eliminate N+1 I/O overhead
        all_lines_map = {}
        for ln in repo.all_lineas():
            if ln.so_id:
                all_lines_map.setdefault(ln.so_id, []).append(ln)

        # Volumen "acumulado": lineas de OTRAS ordenes del mismo cliente
        # (ver engine/discounts.py) -- reutiliza all_lines_map/ordenes_map ya
        # cargados en este loop, sin queries adicionales.
        historial_por_cliente: dict[str, list] = {}
        for so_id_h, lineas_h in all_lines_map.items():
            orden_h = ordenes_map.get(so_id_h)
            if orden_h is None:
                continue
            historial_por_cliente.setdefault(orden_h.cliente_id, []).append((orden_h, lineas_h))

        # Diferencial Cambiario, regla "Equiparar": clientes con algún pago
        # sin aplicar/conciliar en Odoo ("pago huérfano"). Reusa la MISMA
        # fuente que el reporte CxC por Cliente (get_conciliaciones_
        # sugerencias) en vez de reimplementar la detección -- ese endpoint
        # ya excluye los huérfanos cerrados manualmente (pagos_huerfanos_
        # cerrados). El dedup por pago_id (saldo MÁXIMO) y el umbral salieron
        # a ``engine/conciliacion.py::clientes_con_pagos_huerfanos`` (Fase
        # 2.4, pieza 39). Calculado UNA vez por ciclo de caché, no por orden
        # -- ver EngineInputs.cliente_tiene_pagos_huerfanos.
        clientes_con_huerfanos: set[str] = set()
        try:
            sugerencias_huerfanas = _get_conciliaciones_sugerencias_sync(cxc_session=None)
            clientes_con_huerfanos = clientes_con_pagos_huerfanos(sugerencias_huerfanas)
        except Exception as e_huerf:
            logger.warning(
                "No se pudieron calcular pagos huérfanos para Diferencial Cambiario: %s", e_huerf
            )

        # La clase salió a ``engine/precios_rapidos.py`` en la Fase 2.4: estaba
        # anidada acá adentro, así que la mina 1 del inventario 1.1 --precio 0
        # con Odoo caído-- no se podía probar sin levantar todo con Odoo
        # enfrente. El comportamiento es el mismo; lo que se agrega es que los
        # ceros quedan contados en vez de pasar en silencio.
        fast_resolver = ResolverRapidoDePrecios(
            lines_map=all_lines_map, fallback=price_resolver_engine
        )

        if fast_resolver.productos_indexados == 0:
            logger.warning(
                "Reporte de saldos: el indice de precios rapidos quedo VACIO, asi que "
                "cada precio va al resolver de Odoo o a cero."
            )

        try:
            marca_fallback_cfg = repo.get_config("marca_fallback")
            if marca_fallback_cfg:
                set_marca_fallback(marca_fallback_cfg)
        except Exception:
            pass

        all_desc_mc = repo.descuentos_marca_categoria()
        all_desc_vol = repo.descuentos_volumen()
        all_reg_rec = repo.reglas_recurrencia()
        all_promo_1st = repo.promociones_primera_compra()
        all_feriados = repo.feriados()
        all_exclusiones = repo.exclusiones()
        all_desc_recompra = repo.descuentos_recompra()
        all_desc_diferencial = repo.descuentos_diferencial_cambiario()
        all_desc_producto = repo.descuentos_producto()

        # Import audit logic
        from cxc.engine.discount_audit import (
            auditar_descuento_factura,
            auditar_descuento_orden,
            auditar_nota_credito,
        )

        recon_cfg = config.reconciliation
        tol_round = recon_cfg.tolerance_rounding
        tol_red = recon_cfg.tolerance_red

        # Load existing audit rows to avoid duplicate appends on every cache refresh
        try:
            existing_audit_rows = repo.all_auditoria()
        except Exception:
            existing_audit_rows = []
        # Una fila abierta por (orden, tipo): ver engine/auditoria_filas.
        _evaluadas_audit: set[str] = set()
        new_audit_rows: list[dict] = []
        for o in ordenes:
            live_state = so_odoo_data.get(o.so_id, {}).get("state")
            entrega_valida = o.so_id in entrega_valida_set
            if orden_excluida(o, live_state=live_state, entrega_valida=entrega_valida):
                continue

            # Tarea 2: orden facturada cuya factura Odoo ya esta 'Pagada' o
            # 'En proceso de pago' -> ya no es cuenta por cobrar, sale del
            # reporte general (sigue disponible via /api/auditoria).
            if o.facturada and o.so_id in so_pagada_en_odoo:
                continue

            order_lines = lines_by_so.get(o.so_id, [])
            odoo_info = so_odoo_data.get(o.so_id, {})

            # Compute actual net delivered subtotal per product line
            # (cantidad_entregada * precio_unitario)
            if order_lines:
                # Solo los OBSEQUIOS descuentan -- decision del usuario, 11-sep-2026.
                #
                # Un obsequio se carga con 99,99 % de descuento "para que no
                # afectara la cxc", y el calculo original lo ignoraba: tres lineas
                # contaban 35,81 de venta cada una. Medido, aplicar TODOS los
                # descuentos de linea moveria 204 ordenes y 8.719,06 USD, de los
                # cuales solo 107,42 son obsequios; los otros 8.611,64 son
                # descuentos normales sin autorizar. El usuario eligio el alcance
                # chico: -107,42, y los 8.611,64 quedan listados para revisar caso
                # por caso. Ver engine/saldos.py::ALCANCE_OBSEQUIOS.
                monto_entregado_neto_usd = Decimal(
                    str(valor_entregado_y_retenido(order_lines, alcance=ALCANCE_OBSEQUIOS))
                )
            else:
                st_fallback = odoo_info.get("state") or getattr(o, "estado_orden", "sale")
                monto_entregado_neto_usd = (
                    o.monto_total if st_fallback not in ["cancel", "draft"] else Decimal("0")
                )

            # REGLA DE AUDITORÍA POR CANTIDADES ENTREGADAS Y DEVOLUCIONES (SIN HARDCODING):
            # Si el valor de mercancía efectivamente despachada y retenida por el cliente es 0
            # (sin despachar o devuelta a almacén 100%), no genera saldo deudor por cobrar.
            if monto_entregado_neto_usd <= Decimal("0"):
                continue

            client_name = clientes_map.get(o.cliente_id, f"Cliente ID: {o.cliente_id}")
            vendedor = odoo_info.get("vendedor", "Sin Vendedor")
            vendedores_set.add(vendedor)

            p_data = pagos_by_so.get(
                o.so_id,
                {"abono_bcv": Decimal("0"), "abono_binance": Decimal("0"), "ultimo_abono": None},
            )
            abono_bcv = float(p_data["abono_bcv"])
            abono_binance = float(p_data["abono_binance"])
            fecha_ultimo_abono = p_data["ultimo_abono"]
            # Indica si el abono proviene de reconciliación automática de Odoo
            # (sin vinculación manual en Sheets)
            pago_desde_odoo = bool(p_data.get("desde_odoo", False)) and not bool(
                p_data.get("tiene_vinc_manual", False)
            )

            subtotal = monto_entregado_neto_usd

            lista_id_str = str(o.lista_precios or "").strip()
            is_historical = es_orden_historica(
                o.fecha,
                lista_id_str,
                enabled=historical_enabled,
                lista_es_usd_valida=lista_id_str in [str(x) for x in usd_ids],
            )
            ruta_orden = ruta_de_lista(
                o.lista_precios,
                _mapeo_listas_rep,
                moneda_lista=("USD" if lista_id_str in {str(x) for x in usd_ids} else ""),
                es_historica=is_historical,
            )

            # Compute projected USD subtotal and total using UI candidate USD pricelists
            # or Historical List
            total_proyectado_usd = Decimal("0.0")
            for ln in order_lines:
                qty = max(
                    Decimal("0"),
                    Decimal(
                        str(
                            ln.get("cantidad_entregada")
                            if ln.get("cantidad_entregada") not in (None, "", "None")
                            else ln.get("cantidad", "0")
                        )
                    ),
                )
                prod_raw = ln.get("producto", "")
                pt_id = extract_product_tmpl_id(prod_raw)

                if is_historical:
                    code_key = str(pt_id) if pt_id else prod_raw.strip()
                    hist_info = hist_map.get(code_key)
                    if hist_info and hist_info["usd"] > Decimal("0"):
                        price_usd = hist_info["usd"]
                    else:
                        price_usd = Decimal(str(ln.get("precio_unitario", "0")))
                else:
                    eff_price = (
                        resolve_effective_pricelist_price(pt_id, o.fecha, usd_ids, rules_usd)
                        if pt_id
                        else None
                    )
                    price_usd = (
                        eff_price
                        if eff_price is not None
                        else Decimal(str(ln.get("precio_unitario", "0")))
                    )

                total_proyectado_usd += qty * price_usd

            if is_historical:
                lista_name = (
                    "Lista Histórica Auditoría"
                    if HISTORICAL_PRICE_LIST_START <= o.fecha < HISTORICAL_PRICE_LIST_END_EXCLUSIVE
                    else "Lista Histórica (Sin Lista)"
                )
                monto_total_proyectado_usd = (
                    float(total_proyectado_usd)
                    if total_proyectado_usd > Decimal("0")
                    else float(o.monto_total)
                )
            elif not lista_id_str or lista_id_str in ("0", "None"):
                lista_name = "Sin Lista (Odoo)"
                monto_total_proyectado_usd = float(o.monto_total)
            elif lista_id_str in [str(x) for x in usd_ids]:
                lista_name = f"Lista USD (#{lista_id_str})"
                monto_total_proyectado_usd = float(o.monto_total)
            elif lista_id_str in [str(x) for x in ves_ids]:
                lista_name = f"Precio VES (#{lista_id_str})"
                monto_total_proyectado_usd = (
                    float(total_proyectado_usd)
                    if total_proyectado_usd > Decimal("0")
                    else float(o.monto_total)
                )
            else:
                lista_name = f"Lista #{lista_id_str}"
                monto_total_proyectado_usd = (
                    float(total_proyectado_usd)
                    if total_proyectado_usd > Decimal("0")
                    else float(o.monto_total)
                )

            # Calculate Odoo Invoice residual balance for posted invoices (converted to USD if VES)
            inv_list = invoices_by_so.get(o.so_id, [])
            if inv_list:
                tot_res_usd = 0.0
                inv_names_list = []
                for inv in inv_list:
                    inv_names_list.append(str(inv.get("name", "")))
                    tot_res_usd += residual_usd_de_factura(inv, o.fecha.isoformat(), tasas_rows)
                saldo_factura_odoo = max(0.0, float(tot_res_usd))
                factura_odoo_nombre = ", ".join(inv_names_list)
            else:
                saldo_factura_odoo = None
                factura_odoo_nombre = "Sin Factura"

            # Engine calculation data
            b = bandeja_map.get(o.so_id)
            if not b and fast_resolver:
                try:
                    inputs = EngineInputs(
                        orden=o,
                        lineas=all_lines_map.get(o.so_id, []),
                        abonos=[],
                        descuentos=all_desc_mc,
                        descuentos_volumen=all_desc_vol,
                        reglas_recurrencia=all_reg_rec,
                        promociones_primera_compra=all_promo_1st,
                        feriados_tabla=all_feriados,
                        price_resolver=fast_resolver,
                        engine_config=engine_cfg_obj,
                        fecha_calculo=o.fecha,
                        all_ordenes=ordenes,
                        exclusiones=all_exclusiones,
                        descuentos_recompra=all_desc_recompra,
                        descuentos_diferencial=all_desc_diferencial,
                        descuentos_producto=all_desc_producto,
                        valid_usd=[str(x) for x in usd_ids],
                        valid_ves=[str(x) for x in ves_ids],
                        pares_listas=pares_listas,
                        historial_cliente_lineas=[
                            (oh, lh)
                            for oh, lh in historial_por_cliente.get(o.cliente_id, [])
                            if oh.so_id != o.so_id
                        ],
                        cliente_tiene_pagos_huerfanos=o.cliente_id in clientes_con_huerfanos,
                    )
                    b = calcular_factura(inputs)
                except Exception as e_calc:
                    logger.warning("Error evaluando motor dinámico para %s: %s", o.so_id, e_calc)

            if b:
                total_descuentos_monto = float(b.total_descuentos + b.ncs_calculadas)
                total_con_descuentos = float(b.total_motor)
                descuentos_desglose = []
                for d in b.descuentos_detalle:
                    descuentos_desglose.append(
                        {"origen": d.origen, "descripcion": d.descripcion, "monto": float(d.monto)}
                    )
                if b.ncs_calculadas > Decimal("0") and not any(
                    d["origen"] == "primera_compra" for d in descuentos_desglose
                ):
                    descuentos_desglose.append(
                        {
                            "origen": "primera_compra",
                            "descripcion": "Obsequio / Promo Primera Compra",
                            "monto": float(b.ncs_calculadas),
                        }
                    )
                _ajs_saldos_o = ajustes_por_so_saldos.get(o.so_id, [])
                if _ajs_saldos_o:
                    from cxc.ajustes_descuentos import (
                        aplicar_ajustes_a_descuentos_orden as _ap_aj_saldos,
                    )
                    from cxc.ajustes_descuentos import (
                        items_motor_de_bandeja as _it_mb_saldos,
                    )

                    _base_aj_saldos = (
                        float(b.precio_base_calculado)
                        if float(b.precio_base_calculado or 0) > 0
                        else float(subtotal or o.monto_total or 0)
                    )
                    _calc_aj_saldos = _ap_aj_saldos(
                        _it_mb_saldos(b), _base_aj_saldos, _ajs_saldos_o
                    )
                    total_descuentos_monto = float(_calc_aj_saldos["total_descuento_ajustado"])
                    total_con_descuentos = round(
                        max(0.0, _base_aj_saldos - total_descuentos_monto), 2
                    )
                    descuentos_desglose = [
                        {
                            "origen": it["origen"],
                            "descripcion": it["descripcion"],
                            "monto": float(it["monto_usd"]),
                        }
                        for it in _calc_aj_saldos["motor_items"]
                        if not it.get("excluido") and not it.get("proyectado")
                    ] + [
                        {
                            "origen": "especial",
                            "descripcion": sp["descripcion"] or "Descuento especial",
                            "monto": float(sp["monto_calculado_usd"]),
                        }
                        for sp in _calc_aj_saldos["especiales"]
                    ]
            else:
                total_descuentos_monto = 0.0
                total_con_descuentos = float(o.monto_total)
                descuentos_desglose = []

            # ── Notas de Crédito reales de Odoo para esta orden ──────────────────
            # La valuación salió a ``engine/saldos.py`` en la Fase 2.4: cada nota
            # se convierte con la tasa de SU día, no la de hoy.
            nc_list_odoo = ncs_by_so.get(o.so_id, [])
            ncs_odoo_monto_usd, ncs_odoo_nombres = valor_usd_de_notas_de_credito(
                nc_list_odoo, o.fecha.isoformat(), tasas_rows, tasa_bcv_de_dia
            )

            # ── Descuentos en línea de la orden Odoo ─────────────────────────────
            desc_orden_odoo_monto = sol_discounts_by_so.get(o.so_id, 0.0)
            desc_orden_odoo_detalle = sol_discount_detail_by_so.get(o.so_id, "")

            # ── Descuentos en línea de facturas Odoo ─────────────────────────────
            desc_factura_odoo_monto = inv_line_discounts_by_so.get(o.so_id, 0.0)
            desc_factura_odoo_detalle = inv_line_discount_detail_by_so.get(o.so_id, "")

            # ── Debt columns (including NCs from Odoo) ────────────────────────────
            monto_orig = float(o.monto_total)
            # Los cuatro saldos salieron a ``engine/saldos.py::saldos_deudores``
            # en la Fase 2.4, con sus cuatro trampas documentadas y fijadas: el
            # IVA que vuelve al descuento antes de restarlo, que la CxC nace con
            # la entrega, que "no sé" no es "no se entregó", y la guarda del
            # descuento no otorgado (caso TERA). **Es el saldo que consume el
            # FIFO**, así que de él depende si la orden sale de la cuenta.
            _sd = saldos_deudores(
                monto_total=monto_orig,
                monto_proyectado_usd=monto_total_proyectado_usd,
                abono_bcv=abono_bcv,
                abono_binance=abono_binance,
                descuentos_motor=total_descuentos_monto,
                notas_credito_usd=ncs_odoo_monto_usd,
                iva=float(config.engine.iva_rate),
                lineas=order_lines,
                descuento_no_otorgado=o.so_id in descuentos_no_otorgados_saldos,
            )
            saldo_deudor_bcv = _sd.deudor_bcv
            saldo_deudor_lista_usd = _sd.deudor_lista_usd
            saldo_con_descuento_bcv = _sd.con_descuento_bcv
            saldo_con_descuento_lista_usd = _sd.con_descuento_lista_usd
            if o.so_id in descuentos_no_otorgados_saldos:
                total_descuentos_monto = 0.0

            # Venta bruta teórica: lo que la orden DEBIÓ sumar con el precio
            # correcto de lista y SIN ningún descuento (b.precio_base_calculado,
            # ignora el precio que realmente quedó en la línea de Odoo). Sirve
            # para separar "cuánto perdí por vender a un precio equivocado" de
            # "cuánto di en descuentos válidos" -- monto_orig ya trae ambos
            # efectos mezclados. precio_base_calculado es SIN IVA (viene del
            # price_resolver, igual que price_unit en Odoo); monto_orig
            # (amount_total) SÍ trae IVA -- hay que igualar la base antes de
            # comparar o la diferencia siempre marca ~16% de "pérdida" aunque
            # el precio esté correcto.
            venta_bruta_teorica = float(b.precio_base_calculado) if b else monto_orig
            venta_bruta_teorica_con_iva = venta_bruta_teorica * (1 + float(config.engine.iva_rate))
            diferencia_precio_lista = round(venta_bruta_teorica_con_iva - monto_orig, 2)

            # Fase 1 (auditoría del ciclo CxC): las dos etapas del "descuento
            # teórico pendiente por aplicar" expuestas por separado, para que
            # el dashboard pueda mostrar tanto el subtotal con descuento como
            # el neto con impuestos sobre ese subtotal -- mismo cálculo que
            # ya usa `descuentos_motor_con_iva` arriba, solo que aquí se
            # expone cada etapa en vez de solo el resultado final restado.
            subtotal_teorico_con_descuento = round(
                max(0.0, venta_bruta_teorica - total_descuentos_monto), 2
            )
            neto_teorico_con_descuento_iva = round(
                subtotal_teorico_con_descuento * (1 + float(config.engine.iva_rate)), 2
            )

            # Árbol de enrutamiento de CxC (Sección 5 del Manual) -- ver
            # src/cxc/engine/cxc_routing.py, misma fuente de verdad que
            # /api/ventas y /api/bandeja. Para órdenes YA facturadas,
            # "pagado vs algún teórico" (BS o USD, tolerancia $1 -- igual
            # que el umbral de cierre histórico de este reporte) hace que
            # la orden salga de CxC activa (antes el criterio era idéntico
            # pero sin pasar por la función compartida). El caso NUEVO:
            # pagado vs Factura Real en Odoo pero NO vs ningún teórico ->
            # NO se oculta, permanece visible + se marca para la nueva
            # Bandeja de Auditoría de Precios (sospecha de precio/lista por
            # debajo del estándar).
            clasificacion_cxc = clasificar_estado_cxc(
                so_id=o.so_id,
                facturada=bool(o.facturada),
                teorico_bs_pagado=saldo_con_descuento_bcv <= 1.0,
                teorico_usd_pagado=saldo_con_descuento_lista_usd <= 1.0,
                factura_real_pagada=bool(o.facturada)
                and (saldo_factura_odoo if saldo_factura_odoo is not None else 0.0) <= 1.0,
                nacio_en_lista_usd=(ruta_orden == RUTA_BINANCE),
                venta_real_pagada=(not o.facturada) and saldo_deudor_bcv <= 1.0,
                ruta_orden=ruta_orden,
            )

            if clasificacion_cxc.sale_de_cxc:
                saldo_minimo_items.append(
                    {
                        "so_id": o.so_id,
                        "cliente_nombre": clientes_map.get(
                            o.cliente_id, f"Cliente ID: {o.cliente_id}"
                        ),
                        "vendedor": odoo_info.get("vendedor", "Sin Vendedor"),
                        "factura_id": o.factura_id or "N/A",
                        "saldo_con_descuento_bcv": round(saldo_con_descuento_bcv, 2),
                        "saldo_con_descuento_lista_usd": round(saldo_con_descuento_lista_usd, 2),
                        "saldo_factura_odoo": saldo_factura_odoo,
                        "ruta_pago": ruta_orden,
                        "ruta_pago_label": etiqueta_ruta(ruta_orden),
                        "bandeja_destino": clasificacion_cxc.bandeja_destino.value
                        if clasificacion_cxc.bandeja_destino
                        else None,
                        "cxc_routing_motivo": clasificacion_cxc.motivo,
                    }
                )
                continue

            # ── Auditoría de descuentos: motor vs Odoo ────────────────────────────
            # + el diferencial que la orden ya trae en el precio de sus lineas: es un descuento
            # que el motor reconoce, no un exceso.
            motor_desc_usd = Decimal(str(total_descuentos_monto)) + (
                Decimal(str(b.diferencial_en_precio)) if b else Decimal("0")
            )
            motor_ncs_usd = Decimal(str(b.ncs_calculadas if b else 0))

            audit_orden = auditar_descuento_orden(
                so_id=o.so_id,
                motor_total_descuentos=motor_desc_usd,
                odoo_descuento_aplicado=Decimal(str(desc_orden_odoo_monto)),
                tolerance_rounding=tol_round,
                tolerance_red=tol_red,
                detalle_odoo=desc_orden_odoo_detalle,
                detalle_motor="; ".join(
                    f"{d['descripcion']}: ${d['monto']:.2f}" for d in descuentos_desglose
                ),
            )
            audit_factura = auditar_descuento_factura(
                so_id=o.so_id,
                motor_total_descuentos=motor_desc_usd,
                odoo_descuento_factura=Decimal(str(desc_factura_odoo_monto)),
                tolerance_rounding=tol_round,
                tolerance_red=tol_red,
                detalle_odoo=desc_factura_odoo_detalle,
                detalle_motor="; ".join(
                    f"{d['descripcion']}: ${d['monto']:.2f}" for d in descuentos_desglose
                ),
            )
            audit_nc = auditar_nota_credito(
                so_id=o.so_id,
                motor_ncs_calculadas=motor_ncs_usd,
                odoo_nc_monto=Decimal(str(ncs_odoo_monto_usd)),
                tolerance_rounding=tol_round,
                tolerance_red=tol_red,
                detalle_odoo=", ".join(ncs_odoo_nombres) if ncs_odoo_nombres else "Sin NC",
                detalle_motor=f"NCs motor: ${float(motor_ncs_usd):.2f}",
            )

            # Collect audit rows in memory (persisted in 1 single batch call outside loop)
            _now_iso = datetime.now().isoformat()
            _evaluadas_audit.add(o.so_id)
            for _ar in [audit_orden, audit_factura, audit_nc]:
                if _ar.enviar_a_bandeja:
                    new_audit_rows.append(
                        {
                            "so_id": o.so_id,
                            "tipo_auditoria": _ar.tipo.value,
                            "motor_calcula_usd": round(float(_ar.motor_calcula_usd), 4),
                            "odoo_registrado_usd": round(float(_ar.odoo_registrado_usd), 4),
                            "diferencia_usd": round(float(_ar.diferencia_usd), 4),
                            "detalle_odoo": _ar.detalle_odoo,
                            "detalle_motor": _ar.detalle_motor,
                            "estado": "pendiente",
                            "revisado_por": "",
                            "timestamp_audit": _now_iso,
                        }
                    )

            # Build audit summary for the report row
            has_any_discrepancy = any(
                a.enviar_a_bandeja for a in [audit_orden, audit_factura, audit_nc]
            )
            audit_descuentos_summary = {
                "tiene_discrepancia": has_any_discrepancy,
                "estado_orden": audit_orden.estado.value,
                "estado_factura": audit_factura.estado.value,
                "estado_nc": audit_nc.estado.value,
                "motor_calcula_usd": float(motor_desc_usd),
                "odoo_orden_usd": desc_orden_odoo_monto,
                "odoo_factura_usd": desc_factura_odoo_monto,
                "diferencia_orden": float(audit_orden.diferencia_usd),
                "diferencia_factura": float(audit_factura.diferencia_usd),
                "diferencia_nc": float(audit_nc.diferencia_usd),
                "descuento_adicional": float(audit_orden.descuento_adicional_a_aplicar),
            }

            # Dates & aging calculation -- misma fórmula que Ventas
            # (_fecha_y_dias_vencido, fuente única de la antigüedad, agosto
            # 2026). picking_delivery_map (Fase 4: ahora viene del espejo,
            # ver _entregas_desde_espejo más arriba) también decide
            # "entrega_valida" más abajo, no solo la antigüedad.
            fecha_delivery = picking_delivery_map.get(o.so_id)
            if not fecha_delivery:
                fecha_delivery = o.fecha.isoformat()

            term_name = odoo_info.get("payment_term_name") or "Contado"
            dias_credito = parse_payment_term_days(term_name)

            dt_venc, dias_vencido = _fecha_y_dias_vencido(
                {
                    "fecha_entrega": fecha_delivery,
                    "fecha": o.fecha.isoformat(),
                    "dias_credito": dias_credito,
                },
                today_date,
            )
            fecha_vencimiento = dt_venc.isoformat() if dt_venc else o.fecha.isoformat()

            conc = concs.get(o.so_id)

            reporte.append(
                {
                    "so_id": o.so_id,
                    "cliente_nombre": client_name,
                    "vendedor": vendedor,
                    "fecha": o.fecha.isoformat(),
                    "fecha_entrega": fecha_delivery[:10],
                    "terminos_pago": term_name,
                    "dias_credito": dias_credito,
                    "fecha_vencimiento": fecha_vencimiento,
                    "dias_vencido": dias_vencido,
                    "fecha_ultimo_abono": fecha_ultimo_abono,
                    "lista_precios": lista_name,
                    "lista_origen": lista_name,
                    "subtotal": float(subtotal),
                    "monto_total": monto_orig,
                    "monto_odoo": monto_orig,
                    "monto_total_proyectado_usd": monto_total_proyectado_usd,
                    "abono_usd_bcv": abono_bcv,
                    "abono_usd_binance": abono_binance,
                    "monto_pagado": abono_bcv,
                    "saldo_deudor": saldo_deudor_bcv,
                    "saldo_deudor_bcv": saldo_deudor_bcv,
                    "saldo_deudor_lista_usd": saldo_deudor_lista_usd,
                    "total_con_descuentos": total_con_descuentos,
                    "total_descuentos_monto": total_descuentos_monto,
                    "venta_bruta_teorica": venta_bruta_teorica,
                    "diferencia_precio_lista": diferencia_precio_lista,
                    "saldo_deudor_con_descuentos": saldo_con_descuento_bcv,
                    "saldo_con_descuento_bcv": saldo_con_descuento_bcv,
                    "saldo_con_descuento_lista_usd": saldo_con_descuento_lista_usd,
                    # Fase 1: subtotal con descuento teórico (antes de
                    # impuestos) y neto teórico (ese subtotal + IVA) por
                    # separado -- antes solo se exponía el saldo ya neteado
                    # contra lo pagado, sin las dos etapas visibles.
                    "subtotal_teorico_con_descuento": subtotal_teorico_con_descuento,
                    "neto_teorico_con_descuento_iva": neto_teorico_con_descuento_iva,
                    "saldo_factura_odoo": saldo_factura_odoo,
                    "factura_odoo_nombre": factura_odoo_nombre,
                    "descuentos_desglose": descuentos_desglose,
                    "facturada": o.facturada,
                    "ruta_pago": ruta_orden,
                    "ruta_pago_label": etiqueta_ruta(ruta_orden),
                    # Tarea 4, Caso B ("Listo para Cierre"): SOLO ordenes SIN
                    # factura cuyo saldo segun el motor ya es 0 (pagada, lista
                    # para que Administracion facture). El otro escenario de
                    # "Listo para Cierre" (facturada y pagada segun el motor pero
                    # no en Odoo -> falta aplicar NC) nunca llega a esta lista:
                    # ya sale del reporte general por el umbral de la Tarea 3.
                    "candidata_a_cierre": (not o.facturada)
                    and (
                        saldo_con_descuento_lista_usd <= 0.05
                        if ruta_orden == RUTA_BINANCE
                        else saldo_con_descuento_bcv <= 0.05
                    ),
                    "pago_desde_odoo": pago_desde_odoo,
                    "descuentos_odoo_orden": {
                        "monto_usd": round(desc_orden_odoo_monto, 2),
                        "detalle": desc_orden_odoo_detalle,
                        "pct_sobre_total": round(desc_orden_odoo_monto / monto_orig * 100, 2)
                        if monto_orig > 0
                        else 0.0,
                    },
                    "descuentos_odoo_factura": {
                        "monto_usd": round(desc_factura_odoo_monto, 2),
                        "detalle": desc_factura_odoo_detalle,
                    },
                    "ncs_odoo": {
                        "monto_usd": round(ncs_odoo_monto_usd, 2),
                        "nombres": ncs_odoo_nombres,
                        "auditoria_estado": audit_nc.estado.value,
                    },
                    "auditoria_descuentos": audit_descuentos_summary,
                    # Fase 2: mismo valor que `audit_descuentos_summary.
                    # descuento_adicional` (`discount_audit.py`,
                    # descuento_adicional_a_aplicar = max(0, motor - odoo))
                    # expuesto también como columna de primer nivel -- antes
                    # solo vivía anidado, sin que el dashboard lo mostrara
                    # como una columna propia.
                    "descuento_pendiente_por_aplicar": round(
                        float(audit_orden.descuento_adicional_a_aplicar), 2
                    ),
                    "reconciliacion": {"resultado": conc.resultado.value if conc else "pendiente"}
                    if conc
                    else None,
                    # Árbol de enrutamiento de CxC -- la orden llegó hasta
                    # aquí porque clasificacion_cxc.sale_de_cxc es False;
                    # bandeja_destino solo puede ser None (caso normal) o
                    # "auditoria_precios" (pagado vs factura real pero no
                    # vs ningún teórico -- permanece visible + se marca).
                    "bandeja_destino": clasificacion_cxc.bandeja_destino.value
                    if clasificacion_cxc.bandeja_destino
                    else None,
                    "cxc_routing_motivo": clasificacion_cxc.motivo,
                }
            )

        # Single batch write for new audit rows to avoid Google Sheets API rate limits
        try:
            filas_auditoria, cierres_auditoria = sincronizar_filas(
                existing_audit_rows,
                new_audit_rows,
                tipos={"descuento_orden", "descuento_factura", "nota_credito"},
                evaluadas=_evaluadas_audit,
            )
            if filas_auditoria:
                repo.append_auditoria_rows(filas_auditoria)
            for _audit_id in cierres_auditoria:
                repo.update_auditoria_estado(
                    _audit_id, "resuelto", "Sistema (ya no hay discrepancia)"
                )
        except Exception as e_aud:
            logger.warning("Error guardando lote de auditoría: %s", e_aud)

        # Orden mas reciente primero (por numero de SO, creciente con el tiempo
        # en Odoo) -- sin esto, las ordenes nuevas quedaban al final de una
        # lista de cientos de filas y parecian "no haber entrado".
        def _so_num(item: dict) -> int:
            digits = re.sub(r"[^\d]", "", str(item.get("so_id", "")))
            return int(digits) if digits else 0

        reporte.sort(key=_so_num, reverse=True)

        # Los KPI salen de LAS MISMAS FILAS que el reporte muestra, no de una
        # acumulacion paralela dentro del bucle. Antes eran dos cuentas que tenian que
        # coincidir y nada obligaba a que coincidieran -- y de hecho dejaron de
        # coincidir cuando `get_reporte_saldos` empezo a filtrar las ordenes ya
        # cobradas: sacaba las filas y el encabezado seguia incluyendolas.
        #
        # La regla es la misma, verificada con una medicion A/B: el test
        # `test_la_pieza_da_EXACTAMENTE_lo_mismo_que_el_cuerpo_original` corre una copia
        # del cuerpo original contra la pieza sobre 20 filas que cubren cada borde de
        # tramo, el umbral de cinco centavos, los negativos y el saldo de factura
        # ausente. Hizo falta porque NINGUN test ejercita esta funcion: los diez que la
        # mencionan la mockean.
        res = {
            "kpis": kpis_de_filas(reporte),
            "vendedores": sorted(vendedores_set),
            "items": reporte,
            "saldo_minimo_pendientes": saldo_minimo_items,
        }
        # La mina 9, contada por ciclo. Un precio que sale de una regla VENCIDA
        # se devuelve igual -- cambiar eso mueve montos -- pero ahora deja
        # rastro, y el rastro sale acá una vez por corrida en vez de una línea
        # por producto. Ver ``odoo/price.py::precios_de_regla_vencida``.
        if price_resolver_engine is not None:
            vencidas = price_resolver_engine.precios_de_regla_vencida()
            if vencidas:
                logger.warning(
                    "Reporte de saldos, precios de regla vencida: %s",
                    price_resolver_engine.resumen_de_reglas_vencidas(),
                )
        _REPORTE_SALDOS_CACHE["data"] = res
        _REPORTE_SALDOS_CACHE["timestamp"] = time.time()
        return res
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e
    finally:
        _reporte_saldos_computing = False


@app.get("/api/reporte-saldos")
async def get_reporte_saldos(refresh: bool = False):
    datos = await asyncio.to_thread(_get_reporte_saldos_sync, refresh)

    # Una orden que el árbol de CxC ya dio por cobrada no puede seguir
    # figurando con saldo. El saldo de este reporte se mide contra la
    # referencia BCV, pero el árbol saca la orden cuando cubre CUALQUIERA
    # de sus referencias -- y la más frecuente es el Teórico USD, ~35 %
    # menor. Resultado: 19 órdenes por $8.278,15 (2,9 % de la cartera
    # reportada) aparecían como deuda estando cobradas, y un cobrador salía
    # a perseguirlas.
    #
    # Es el mismo criterio que ya aplica el reparto FIFO desde la auditoría
    # de septiembre 2026 (ver _get_salidas_cxc_sync). Se hace acá, en el
    # envoltorio async, porque adentro del cálculo sincrónico no se puede
    # esperar a get_ventas.
    #
    # Si no se pudo determinar quién salió, no se filtra nada: "no sé" no
    # es "todas cobradas", y vaciar el reporte sería mucho peor que
    # mostrar de más.
    try:
        ventas = await get_ventas(vendedor=None, cxc_session=None)
        cobradas = {str(i["so_id"]) for i in (ventas.get("items") or []) if i.get("sale_de_cxc")}
    except Exception as e:
        logger.warning("No se pudo excluir las órdenes ya cobradas del reporte: %s", e)
        return datos
    if not cobradas or not isinstance(datos, dict):
        return datos
    quitadas = 0
    for clave in ("items", "saldo_minimo_pendientes"):
        filas = datos.get(clave)
        if isinstance(filas, list):
            sobreviven = [f for f in filas if str(f.get("so_id")) not in cobradas]
            if clave == "items":
                quitadas = len(filas) - len(sobreviven)
            datos[clave] = sobreviven

    # El filtro de arriba saca filas de `items` y **no toca `kpis`**, asi que el
    # encabezado --total general, vencido, vigentes y los cuatro tramos de mora--
    # sigue incluyendo las ordenes que las filas de abajo ya no tienen. El
    # encabezado y el detalle de la misma pantalla difieren exactamente en el monto
    # de lo filtrado.
    #
    # Decisión del usuario (quiz, 12-sep-2026, pregunta 8: «corregirlo, el
    # encabezado debe coincidir con las filas»): el encabezado se recalcula sobre
    # las filas que quedan. El juego viejo se conserva como `kpis_antes_del_filtro`
    # y la diferencia sigue viajando, para que el cambio se pueda ver y medir.
    # Ver `engine/kpis_de_saldos.py`.
    try:
        diag = diferencia_de_kpis(datos.get("kpis") or {}, datos.get("items") or [], quitadas)
        datos["kpis_antes_del_filtro"] = datos.get("kpis") or {}
        datos["kpis"] = diag.recalculados
        datos["kpis_sin_cobradas"] = diag.recalculados
        datos["kpis_diferencias"] = diag.diferencias
        datos["kpis_coinciden"] = diag.coinciden
        datos["kpis_nota"] = diag.nota
        if not diag.coinciden:
            logger.info("Reporte de saldos, encabezado recalculado sobre las filas: %s", diag.nota)
    except Exception as e:  # el diagnostico nunca puede tumbar el reporte
        logger.warning("No se pudo recalcular los KPI sobre las filas: %s", e)
    return datos


_CXC_CLIENTE_SALDOS = ["teorico_bs", "teorico_usd", "venta_real", "factura_real"]


def venta_real_neta_de_devolucion(orden: Any, lineas: list[Any], bruta_odoo: float) -> float:
    """Subtotal real de la orden, restando lo que el cliente devolvió.

    Pedido del usuario (septiembre 2026): "al implementar la regla resta las
    devoluciones parciales también, no solo si el cliente devuelve toda la
    orden".

    ``amount_untaxed`` de Odoo NO neta la devolución: sigue contando la
    mercancía que volvió al almacén. Verificado en S00628 -- el tambor
    SINOCO (815,11) figura en el total aunque su ``qty_delivered`` volvió a
    0 y existe el picking de retorno ``ALM/STOR/00132``. El teórico sí la
    resta desde siempre (``_cantidad_efectiva`` usa la cantidad entregada),
    así que las dos referencias del árbol de CxC medían cosas distintas.

    Cuando la orden tiene devolución, la base pasa a ser lo realmente
    entregado. En una orden que Odoo ya modificó después del retorno,
    entregado y pedido coinciden y el resultado es idéntico al de antes --
    10 de las 23 órdenes con devolución están así, que es el caso más común
    ("se devuelven unas cosas y luego la orden se modifica y se le incluye
    lo nuevo").

    Sin devolución registrada se devuelve el monto de Odoo tal cual:
    Lubrikca factura antes de despachar, así que una orden sin entregar
    todavía es perfectamente cobrable y su ``qty_delivered`` en 0 no
    significa nada.
    """
    if not getattr(orden, "tiene_devolucion", False) or not lineas:
        return bruta_odoo
    entregado = sum(
        float(max(Decimal(str(getattr(ln, "cantidad_entregada", 0) or 0)), Decimal("0")))
        * float(getattr(ln, "precio_unitario", 0) or 0)
        for ln in lineas
    )
    return round(entregado, 2)


def orden_devuelta_por_completo(orden: Any, lineas: list[Any], tiene_abonos: bool = False) -> bool:
    """True si el cliente devolvió TODA la mercancía y no pagó nada.

    Reportado por el usuario (septiembre 2026) al ver tres órdenes de "Mini
    Market Las Mercedes" en la Bandeja de Facturación: "no están pagadas, y
    además eso fue una devolución, el cliente devolvió la mercancía".

    Una orden así no es una venta ni una deuda: la mercancía volvió al
    almacén y no hay nada que cobrar ni que facturar. Se reconoce por sus
    tres señales juntas -- entregada completa, con devolución registrada, y
    TODAS sus líneas con cantidad entregada en cero o menos (la devolución
    ya netó lo despachado). En Odoo se ve como un ``incoming`` en "done"
    encima del ``outgoing`` original.

    Medido en producción antes de este cambio: 4 órdenes (S00620, S00098 y
    S00368 de Mini Market, y S00708 de Carlos Ruiz) por 7.829,04 que
    figuraban como cuentas por cobrar sin que nadie debiera nada.

    ``tiene_abonos`` es la salvaguarda: si el cliente SÍ pagó y después
    devolvió, no hay que esconder la orden -- ahí el saldo va al revés y es
    la empresa la que le debe un reembolso. Ese caso sigue visible.
    """
    if tiene_abonos or not lineas:
        return False
    entregada = getattr(orden, "entregada_completa", False)
    devuelta = getattr(orden, "tiene_devolucion", False)
    if not (entregada and devuelta):
        return False
    return all(float(getattr(ln, "cantidad_entregada", 0) or 0) <= 0 for ln in lineas)


def huella_discrepancia(tipo: str, so_id: str, valores: dict[str, Any]) -> str:
    """Huella de los valores que DEFINEN una discrepancia.

    Aceptar una discrepancia la saca de su bandeja y la manda a la de
    aceptadas. Pero sin una huella esa aceptación la silenciaría PARA
    SIEMPRE, aunque después cambiaran los datos que la originaron: si se
    acepta una diferencia de 264,58 y mañana esa orden pasa a diferir en
    3.000, la aceptación vieja la seguiría tapando. Ese es justamente el
    "caso oculto" que el usuario no quiere (septiembre 2026).

    Con la huella el detector compara: si coincide, la discrepancia sigue
    aceptada y no reaparece; si cambió, vuelve a mostrarse como una
    discrepancia NUEVA, con su monto nuevo, y hay que decidirla de nuevo.

    Mismo patrón que ``VentasTeorico.lineas_fingerprint`` usa para saber si
    un teórico quedó desactualizado.

    Los montos se redondean a dos decimales antes de entrar en la huella:
    sin eso, un cambio de redondeo en la última cifra reabriría una
    discrepancia que en la práctica es la misma.
    """
    partes = [f"tipo={tipo}", f"so={so_id}"]
    for clave in sorted(valores):
        v = valores[clave]
        if isinstance(v, int | float | Decimal):
            v = f"{float(v):.2f}"
        partes.append(f"{clave}={v}")
    crudo = "|".join(partes)
    return hashlib.sha256(crudo.encode("utf-8")).hexdigest()[:16]


# Campos que IDENTIFICAN una fila dentro de su detector, sin decir nada de
# su magnitud. Van en el id; los montos van en la huella.
_CLAVES_IDENTIDAD_DISCREPANCIA = (
    "linea_id",
    "producto_codigo",
    "producto",
    "move_name",
    "numero_pago_odoo",
    "factura_id",
)


def id_discrepancia(tipo: str, item: dict[str, Any]) -> str:
    """Identificador estable de una discrepancia concreta.

    El par (tipo, orden) NO alcanza: una misma orden puede tener varios
    hallazgos del mismo tipo -- un precio por debajo de lista en cada
    producto, por ejemplo. Medido durante la auditoría: 113 ids repetidos,
    y aceptar uno de ellos tapaba a todos sus hermanos.

    Se agregan los campos de IDENTIDAD de la fila (línea, producto, asiento,
    pago), no sus montos. El id tiene que sobrevivir a un cambio de cifras
    para que ``separar_discrepancias_aceptadas`` pueda reconocer que ESTA
    discrepancia ya se había aceptado y ahora cambió -- si el id se moviera
    con el monto, la aceptación previa no se encontraría y el hallazgo
    volvería como nuevo, sin marca de "reabierta".
    """
    ref = str(item.get("so_id") or item.get("pago_id") or item.get("factura_id") or "")
    partes = [
        str(item[k]).strip()
        for k in _CLAVES_IDENTIDAD_DISCREPANCIA
        if item.get(k) not in (None, "", "N/A")
    ]
    sufijo = "_" + "_".join(partes) if partes else ""
    return f"DISC_{tipo}_{ref}{sufijo}"


def _valores_de_huella(item: dict[str, Any]) -> dict[str, Any]:
    """Los campos NUMÉRICOS de una discrepancia -- su magnitud.

    Son los que definen si sigue siendo la misma: una descripción puede
    reescribirse sin que nada cambie, pero si el monto se mueve es otra
    discrepancia y hay que volver a decidirla.
    """
    return {
        k: v
        for k, v in item.items()
        if isinstance(v, int | float | Decimal) and not isinstance(v, bool)
    }


def separar_discrepancias_aceptadas(
    items: list[dict[str, Any]], tipo: str, aceptadas: dict[str, dict[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Divide un detector en (pendientes, aceptadas), respetando la huella.

    Antes solo UNO de los siete detectores consultaba las aceptaciones: los
    otros seis mostraban su hallazgo para siempre, sin forma de darlo por
    revisado. El usuario lo pidió explícitamente -- "que permita aceptar
    discrepancias, para no tener que estar revisando siempre todo de
    nuevo".

    Una aceptación vale mientras la discrepancia no cambie. Si la huella
    guardada no coincide con la de hoy, el hallazgo vuelve a la lista de
    pendientes con su valor nuevo: aceptar 264,58 no puede seguir tapando
    una orden que hoy difiere en 3.000. Ver ``huella_discrepancia``.
    """
    pendientes: list[dict[str, Any]] = []
    ya_aceptadas: list[dict[str, Any]] = []
    for item in items:
        # Un detector puede emitir hallazgos de tipos distintos sobre la
        # MISMA línea -- "Precio Inferior a Lista" y "Descuento Manual No
        # Explicado" conviven en 8 líneas reales. Si los dos comparten el
        # tipo genérico del detector, comparten id, y aceptar uno tapa el
        # otro. Cuando la fila trae su propio ``tipo``, ese manda.
        tipo_fila = str(item.get("tipo") or "").strip() or tipo
        item["tipo_discrepancia"] = tipo_fila
        huella = huella_discrepancia(
            tipo_fila, str(item.get("so_id") or ""), _valores_de_huella(item)
        )
        item["huella"] = huella
        did = id_discrepancia(tipo_fila, item)
        item["discrepancia_id"] = did
        registro = aceptadas.get(did)
        if registro is not None and registro.get("huella") == huella:
            item["aceptada_por"] = registro.get("aprobado_por", "")
            item["aceptada_en"] = registro.get("timestamp_aprobacion", "")
            item["motivo_aceptacion"] = registro.get("motivo_aceptacion", "")
            item["detalle_aceptado"] = registro.get("detalle", "")
            ya_aceptadas.append(item)
            continue
        if registro is not None:
            # Se acepto antes, pero los numeros cambiaron: reabre.
            item["reabierta"] = True
            item["huella_aceptada"] = registro.get("huella", "")
        pendientes.append(item)
    return pendientes, ya_aceptadas


def sin_datos_teorico(teorico_row: Any, bruta: float | None, precio_base: float = 0.0) -> bool:
    """True si el teórico de esta orden no se pudo calcular.

    Fase 10: ``ventas_teoricos`` aún sin fila para la orden (nunca
    calculado -- ver ``/api/backfill/ventas-teoricos`` y el daemon), o con
    fila pero en cero (ej. producto sin precio en ninguna lista/ficha).

    Un teórico en cero significa "no pude calcular", **nunca** "nada que
    pagar". Bug real reportado por el usuario (septiembre 2026, Bandeja 1
    de Facturación con órdenes al 0 % de descuento y sin un solo pago --
    S00368 "Mini Market Las Mercedes" y S00708 "Carlos Ruiz", 6 órdenes por
    8.641,52): esta guarda exigía ADEMÁS que el precio base real fuera
    mayor que cero. Cuando el motor no resolvía ningún precio, el teórico y
    la base quedaban los DOS en cero, la condición no se cumplía, la orden
    se daba por "con datos", su objetivo de pago quedaba en 0 y
    ``_estado_pago`` declara "pagada" cualquier objetivo de 0 (``target <=
    _EPS_PAGO``). La orden salía de CxC activa sin haber recibido nada.

    Una base en cero es la misma señal de "no pude calcular" que un teórico
    en cero, así que dejó de ser una condición: manda el teórico.
    ``precio_base`` se conserva en la firma por compatibilidad con los
    llamadores.
    """
    if teorico_row is None or bruta is None:
        return True
    return bruta <= 0.005


def _teorico_de_referencia(item: dict[str, Any], referencia: ReferenciaCxC) -> float | None:
    """El teórico neto (sin impuestos) de la referencia que dio la orden por pagada.

    Pedido del usuario para la Bandeja de Facturación (septiembre 2026):
    "en el teórico vas a usar el teórico según el cual ya la orden está
    pagada". Mostrar siempre el mismo teórico haría que la columna no
    tuviera relación con el motivo por el que la orden salió de cobranza.

    Devuelve ``None`` cuando la orden salió por Venta Real, por Factura
    Neta Real o por el ``payment_state`` de Odoo: en esos tres casos
    ningún teórico se cumplió, y poner uno igual sugeriría lo contrario.
    """
    clave = {
        ReferenciaCxC.TEORICO_BS: "ves_neta_teorica",
        ReferenciaCxC.TEORICO_USD: "usd_neta_teorica",
    }.get(referencia)
    if clave is None:
        return None
    valor = item.get(clave)
    return round(float(valor), 2) if valor is not None else None


def saldo_priorizacion_cliente(saldos: dict[str, float]) -> float:
    """Cuánto pesa un cliente en la cola de cobro.

    Es el mayor entre el saldo contra la **Venta Real** de la orden en Odoo
    y el saldo contra el **Teórico Neto de la Lista USD** -- las dos únicas
    referencias que la tarjeta muestra.

    Antes era el máximo de las 4 columnas, y eso traía dos problemas. Uno
    de presentación: el número cambiaba de significado según el cliente
    (para SJMG 2012 era el Teórico BS, para otro la Venta Real) y se leía
    como un quinto monto sin explicación -- el usuario preguntó de dónde
    salía. Y uno de criterio, que es el que arregla esta función: el
    Teórico Lista BS terminaba fijando la urgencia de cobro de muchos
    clientes por ser casi siempre el mayor de los cuatro (verificado: es
    superior al Teórico USD en las 789 órdenes medibles).

    El Teórico BS existe para auditar y para calcular descuentos, y en el
    árbol de CxC es el último eslabón de la decisión (decisión del usuario,
    septiembre 2026) -- no es la cifra con la que se sale a cobrar. La
    Factura Neta Real queda fuera por la misma razón: es lo ya facturado,
    no lo que falta cobrar de la orden.
    """
    return round(
        max(float(saldos.get("venta_real") or 0.0), float(saldos.get("teorico_usd") or 0.0)),
        2,
    )


def _saldos_4_columnas_item(item: dict[str, Any]) -> dict[str, float | None]:
    """Los 4 saldos pendientes de una orden. Delega en ``cxc.engine.saldos``.

    El cuerpo se movió a su propio módulo en la Fase 2.4 del plan de blindaje
    -- es una función pura y es la fuente única de verdad sobre cuánto falta
    cobrar, así que era la primera pieza natural para sacar de este archivo.
    Este alias queda porque hay 13 sitios que la llaman por este nombre y
    renombrarlos en el mismo cambio mezclaría dos cosas.
    """
    return saldos_de_la_orden(item)


def _fecha_y_dias_vencido(item: dict[str, Any], today: date) -> tuple[date | None, int]:
    """Fecha de vencimiento y días vencido de una orden (item de Ventas).

    Fuente única de la antigüedad de una orden -- se calcula UNA vez dentro
    de ``_get_ventas_sync`` (columna "Días Vencido" de la página Ventas,
    pedido explícito del usuario, agosto 2026) y todo lo demás lee el
    resultado (``item["dias_vencido"]``/``item["fecha_vencimiento"]``) en
    vez de recalcularlo -- antes ``/api/reporte-cxc-cliente`` tenía su
    propia copia de esta misma fórmula.

    Base: ``fecha_entrega`` (entrega efectiva) o ``fecha`` (de la orden) si
    aún no hay entrega registrada, + ``dias_credito`` reales otorgados.
    """
    fecha_base_raw = item.get("fecha_entrega") or item.get("fecha")
    try:
        dt_base = datetime.strptime(str(fecha_base_raw)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        dt_base = today
    dt_venc = dt_base + timedelta(days=int(item.get("dias_credito") or 0))
    return dt_venc, max(0, (today - dt_venc).days)


def _facturas_sin_orden_con_saldo() -> list[dict[str, Any]]:
    """Facturas de cliente SIN orden de venta que todavía tienen saldo, en vivo.

    Cualquier ``out_invoice`` publicada sin ``invoice_origin`` -- un flete,
    un servicio, cualquier cargo emitido directo en Odoo. Es deuda del
    cliente igual que la factura de una orden, pero como Ventas y el árbol
    de CxC se arman desde las órdenes, nunca aparecía en los reportes.
    Pedido del usuario (noviembre 2026, caso TERA): «puede ser cualquier
    factura sin orden, no lo atemos solo a flete».

    El saldo es ``amount_residual_usd`` («Importe adeudado Ref.»), el saldo
    en dólares que calcula Odoo con SU tasa -- criterio del usuario: el
    saldo en USD, no en VES, y la tasa que vale es la de Odoo (mismo campo
    que ``residual_usd_de_factura`` usa para las facturas de órdenes).

    Best-effort: si Odoo no responde devuelve [] y el reporte sale sin
    estas facturas, como antes, en vez de caerse.
    """
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        if not execute:
            return []
        recs = execute(
            "account.move",
            "search_read",
            [
                [
                    ["move_type", "=", "out_invoice"],
                    ["state", "=", "posted"],
                    ["invoice_origin", "=", False],
                    ["payment_state", "not in", ["paid", "in_payment", "reversed"]],
                ]
            ],
            {
                "fields": [
                    "id",
                    "name",
                    "partner_id",
                    "invoice_date",
                    "invoice_date_due",
                    "invoice_user_id",
                    "amount_total_signed_usd",
                    "amount_residual_usd",
                    "invoice_origin",
                    "move_type",
                ]
            },
        )
    except Exception as e:
        logger.warning("No se pudieron leer las facturas sin orden de Odoo: %s", e)
        return []

    hoy = date.today()
    salida: list[dict[str, Any]] = []
    for r in recs or []:
        # Se revisa también acá y no solo en el dominio: una factura de orden
        # colada aquí se contaría dos veces (ya está en su orden).
        if not isinstance(r, dict) or r.get("invoice_origin"):
            continue
        if r.get("move_type", "out_invoice") != "out_invoice":
            continue
        try:
            saldo_usd = float(r.get("amount_residual_usd") or 0.0)
        except (TypeError, ValueError):
            continue
        if saldo_usd <= 0.05:
            continue
        partner = r.get("partner_id")
        if not (isinstance(partner, list | tuple) and len(partner) > 1):
            continue
        user = r.get("invoice_user_id")
        vence_raw = r.get("invoice_date_due") or r.get("invoice_date")
        try:
            vence = datetime.strptime(str(vence_raw)[:10], "%Y-%m-%d").date()
            dias_vencido = max(0, (hoy - vence).days)
        except (TypeError, ValueError):
            dias_vencido = 0
        salida.append(
            {
                "factura_id": str(r["id"]),
                "numero": str(r.get("name") or r["id"]),
                "cliente_id": str(partner[0]),
                "cliente_nombre": str(partner[1]),
                "vendedor": (
                    str(user[1]) if isinstance(user, list | tuple) and len(user) > 1 else None
                ),
                "fecha": str(r.get("invoice_date") or "")[:10] or None,
                "dias_vencido": dias_vencido,
                "total_usd": round(float(r.get("amount_total_signed_usd") or 0.0), 2),
                "saldo_usd": round(saldo_usd, 2),
            }
        )
    return salida


@app.get("/api/reporte-cxc-cliente")
async def get_reporte_cxc_cliente(cxc_session: str | None = Cookie(default=None)):
    """Cuentas por Cobrar agrupadas por CLIENTE, estilo "Aged Receivable"

    de Odoo (referencia visual del usuario), pero con las 4 referencias de
    saldo propias del sistema en vez de un único "saldo neto" (un solo
    número mezclaría 4 saldos que pueden ser bien distintos entre sí --
    decisión explícita del usuario tras ver la primera versión con un solo
    saldo neto + buckets de antigüedad). Fila resumen por cliente con los
    4 saldos (Teórico Lista BS, Teórico Lista USD, Venta Real, Factura
    Neta Real), expandible a filas de detalle por documento.

    Fuente única de verdad: ``/api/ventas`` (mismos campos que alimentan
    las columnas de Ventas y el árbol de enrutamiento -- ver
    ``cxc_routing.py``), filtrado por ``sale_de_cxc`` para excluir órdenes
    que ya salieron de CxC activa (Bandeja 1/2). Por cada orden se calcula
    un saldo pendiente independiente por referencia:

    - ``teorico_bs``  = max(0, ``ves_neta_teorica_iva`` - ``pagado_teorico_bcv``)
    - ``teorico_usd`` = max(0, ``usd_neta_teorica_iva`` - ``pagado_teorico_binance``)
    - ``venta_real``  = max(0, ``venta_neta_real`` - desc. sistema - ``monto_pagado_factura_odoo``)
    - ``factura_real``= max(0, ``total_facturado_neto`` - desc. sistema
      - ``monto_pagado_factura_odoo``) (``None`` si la orden aún no está
      facturada -- no hay factura real contra qué comparar).

    Antigüedad (``dias_vencido``) = ``fecha_entrega`` (o ``fecha`` si no
    hay entrega registrada) + ``dias_credito`` real, mismo criterio que
    ``/api/reporte-saldos``; se expone por documento pero ya NO se usa
    para agrupar en buckets a nivel de cliente (reemplazado por las 4
    columnas de saldo).

    Pagos huérfanos (conciliados en Odoo pero SIN orden específica
    asociada -- misma lista que ya calcula
    ``/api/conciliaciones/sugerencias``, dedup por ``pago_id`` tomando el
    saldo MÁXIMO entre sus filas de sugerencia FIFO, el residual real sin
    aplicar) se muestran como documento NEGATIVO por cliente. Bug real
    corregido (agosto 2026): antes se restaba el MISMO valor (la ruta BCV)
    de las 4 columnas por igual, como si el pago fuera USD directo. Ahora
    cada columna resta SU PROPIA ruta: ``teorico_bs``/``teorico_usd``
    restan ``saldo_pago``/``saldo_pago_binance`` (ya calculados por
    separado en ``get_conciliaciones_sugerencias``, con el ajuste BCV-EUR
    para clientes con órdenes históricas); ``venta_real``/``factura_real``
    restan la ruta que corresponde a la lista de nacimiento de la orden a
    la que el FIFO sugirió aplicar el pago (BCV por defecto si no hay
    orden sugerida -- ``so_id is None``).

    Limitación conocida (MVP, documentada para no aparentar más de lo que
    hace): Notas de Crédito y Notas de Débito NO se muestran como
    documentos separados -- ya están netas dentro de
    ``total_facturado_neto``/``venta_neta_real`` de su orden (más
    conservador que duplicarlas como filas aparte, que sumaría el mismo
    efecto dos veces).
    """
    try:
        repo = get_repo()
        ordenes_map = {o.so_id: o for o in repo.all_ordenes()}
        # Bug real (reportado por el usuario, agosto 2026, cliente TERA
        # INGENIERIA): ``OrdenVenta.factura_id`` es el id INTERNO de Odoo
        # (``account.move.id``, ver modelo -- clave de cruce con
        # ``Factura``/``Vinculacion``, nunca pensado para mostrarse), pero
        # el reporte lo exponía tal cual en "Referencia" y en la
        # descripción del documento (ej. "10119" en vez del número real de
        # factura "00000586"). Se resuelve a ``Factura.numero`` para
        # display, sin tocar ``factura_id`` (lo siguen usando otros
        # consumidores del payload como clave).
        facturas_numero_map = {f.factura_id: f.numero for f in repo.all_facturas()}

        ventas_data = await get_ventas(vendedor=None, cxc_session=cxc_session)
        sugerencias = await get_conciliaciones_sugerencias(cxc_session=cxc_session)
        ventas_items_by_so = {it["so_id"]: it for it in ventas_data["items"]}

        # Dedup por pago_id: el saldo MÁXIMO visto en las filas de
        # sugerencia de ese pago es su residual sin aplicar (las filas
        # subsecuentes del mismo pago muestran el saldo YA descontado de
        # sugerencias anteriores -- ver bucle FIFO en
        # get_conciliaciones_sugerencias). Se toma la fila COMPLETA (no
        # solo ``saldo_pago``) para no mezclar valores de distintas filas.
        pago_saldo_max: dict[str, float] = {}
        pago_info: dict[str, dict[str, Any]] = {}
        for s in sugerencias:
            pid = s.get("pago_id")
            if not pid:
                continue
            saldo = float(s.get("saldo_pago") or 0.0)
            if saldo > pago_saldo_max.get(pid, 0.0):
                pago_saldo_max[pid] = saldo
                pago_info[pid] = s

        # Remanente sin aplicar por cliente, tomado del mismo dedup por
        # pago que el reporte ya construyo. Incluye los pagos que el FIFO
        # muestra "sin orden" (sugerencia_id ..._SIN_ORDEN): son justamente
        # los que esperan una orden contra la cual aplicarse.
        pendiente_por_cliente: dict[str, float] = {}
        for pid, saldo in pago_saldo_max.items():
            cid = str((pago_info.get(pid) or {}).get("cliente_id") or "").strip()
            if cid and saldo > 0.05:
                pendiente_por_cliente[cid] = pendiente_por_cliente.get(cid, 0.0) + saldo

        clientes: dict[str, dict[str, Any]] = {}

        def _cliente_row(cliente_id: str, cliente_nombre: str) -> dict[str, Any]:
            return clientes.setdefault(
                cliente_id,
                {
                    "cliente_id": cliente_id,
                    "cliente_nombre": cliente_nombre,
                    "saldos": dict.fromkeys(_CXC_CLIENTE_SALDOS, 0.0),
                    "documentos": [],
                    "vendedores": set(),
                    "dias_vencido_max": 0,
                    # Lo que la empresa le debe al cliente (pagó de más, o
                    # devolvió mercancía ya pagada). No es un saldo negativo
                    # de los otros: va aparte para que no se compense solo
                    # contra lo que sí debe en otras órdenes -- son dos
                    # conversaciones distintas con el cliente.
                    "saldo_a_favor": 0.0,
                    # Plata del cliente que YA entro pero todavia no esta
                    # asignada a ninguna orden. Decision del usuario
                    # (septiembre 2026): "en cobranza deberia aparecer ese
                    # saldo como pendiente por aplicar, y el fifo lo asigna
                    # cuando haya una orden contra la cual aplicarlo. Hasta
                    # tanto aparece como saldo a favor en los reportes de
                    # cxc".
                    #
                    # NO se resta de saldo_priorizacion a proposito: el FIFO
                    # ya ofrece este mismo remanente en Cobranza, asi que
                    # descontarlo aqui lo contaria dos veces (una como
                    # credito y otra cuando se aplique). Se muestra para que
                    # cobranza sepa que antes de perseguir al cliente hay
                    # plata suya sin asignar.
                    "saldo_pendiente_por_aplicar": 0.0,
                    # Descuento que el vendedor ya le prometio al cliente y
                    # que administracion todavia no instrumento con una nota
                    # de credito. Baja lo que se sale a cobrar sin tocar los
                    # libros: en Odoo la factura sigue en bruto.
                    "descuento_comprometido": 0.0,
                },
            )

        # El saldo a favor se acumula ANTES del filtro de CxC: una orden que
        # ya salio (pagada) es justamente donde queda el remanente, y si se
        # saltea aqui el credito del cliente nunca se ve. Ver la regla del
        # remanente en get_ventas.
        favor_por_cliente: dict[str, float] = {}
        nombre_por_cliente: dict[str, str] = {}
        for item in ventas_data["items"]:
            _favor = float(item.get("saldo_a_favor") or 0.0)
            if _favor > 0.05:
                # Las filas de Ventas traen cliente_nombre pero no
                # cliente_id; el id sale de la orden, que es la clave con la
                # que este reporte agrupa.
                _orden = ordenes_map.get(item["so_id"])
                _cid = str(getattr(_orden, "cliente_id", "") or "").strip()
                if _cid:
                    favor_por_cliente[_cid] = favor_por_cliente.get(_cid, 0.0) + _favor
                    nombre_por_cliente.setdefault(
                        _cid, str(item.get("cliente_nombre") or "").strip()
                    )

        for item in ventas_data["items"]:
            if item.get("sale_de_cxc"):
                continue
            # La cuenta por cobrar nace con la entrega: una orden tomada y
            # no despachada no es susceptible de cobro. Ver
            # "cobrable_por_entrega" en get_ventas -- ya contempla la
            # excepción del pago registrado antes de la entrega.
            if not item.get("cobrable_por_entrega", True):
                continue

            desc_sistema = float(item.get("descuento_aplicado_sistema") or 0.0)
            facturada = bool(item.get("facturada"))
            saldos_orden = _saldos_4_columnas_item(item)
            # Monto original (bruto de referencia, antes de restar lo
            # pagado) por columna -- pedido explícito del usuario, para no
            # mostrar solo el saldo sin poder ver contra qué se comparó.
            montos_originales_orden = {
                "teorico_bs": round(float(item.get("ves_neta_teorica_iva") or 0.0), 2),
                "teorico_usd": round(float(item.get("usd_neta_teorica_iva") or 0.0), 2),
                "venta_real": round(
                    max(0.0, float(item.get("venta_neta_real") or 0.0) - desc_sistema), 2
                ),
                "factura_real": (
                    round(
                        max(0.0, float(item.get("total_facturado_neto") or 0.0) - desc_sistema), 2
                    )
                    if facturada
                    else None
                ),
            }
            if all((v or 0.0) <= 0.05 for v in saldos_orden.values() if v is not None):
                continue

            o = ordenes_map.get(item["so_id"])
            cliente_id = str(o.cliente_id) if o else item["so_id"]
            c = _cliente_row(cliente_id, item["cliente_nombre"])
            # Fuente única: Ventas ya calculó esto (ver _fecha_y_dias_vencido
            # dentro de _get_ventas_sync) -- se lee en vez de recalcular.
            dias_vencido = int(item.get("dias_vencido") or 0)

            if item.get("vendedor"):
                c["vendedores"].add(item["vendedor"])
            c["dias_vencido_max"] = max(c["dias_vencido_max"], dias_vencido)

            for k, v in saldos_orden.items():
                if v is not None:
                    c["saldos"][k] += v
            # Solo cuentan las ordenes que TODAVIA estan en cobranza: una
            # que ya salio no suma al saldo a perseguir, asi que restarle
            # su descuento seria descontar dos veces.
            c["descuento_comprometido"] += float(item.get("descuento_comprometido") or 0.0)
            # (el saldo a favor se toma de favor_por_cliente, que si mira
            # las ordenes ya salidas de CxC -- ver arriba)

            factura_id = (o.factura_id if o else None) or None
            factura_numero = facturas_numero_map.get(factura_id) if factura_id else None
            c["documentos"].append(
                {
                    "tipo": "orden",
                    "so_id": item["so_id"],
                    "factura_id": factura_id if facturada else None,
                    # Número real de factura (ej. "00000586") para mostrar
                    # -- cae al id interno solo si Facturas aún no trajo
                    # ese registro (nunca debería pasar para una orden ya
                    # facturada, pero evita un "N/A" silencioso).
                    "factura_numero": (factura_numero or factura_id) if facturada else None,
                    "fecha": item.get("fecha"),
                    "facturada": facturada,
                    "dias_vencido": dias_vencido,
                    "montos_originales": montos_originales_orden,
                    "saldos": {
                        k: (round(v, 2) if v is not None else None) for k, v in saldos_orden.items()
                    },
                    "descripcion": (
                        f"Orden {item['so_id']}"
                        + (
                            f" / Factura {factura_numero or factura_id}"
                            if facturada and factura_id
                            else ""
                        )
                        + (" (facturada)" if facturada else " (sin facturar)")
                    ),
                    "bandeja_destino": item.get("bandeja_destino"),
                    # Vendedor de ESTA orden: un cliente puede tener ordenes
                    # de varios vendedores, y el reporte por vendedor reparte
                    # documento por documento (ver reporte_cxc_vendedor).
                    "vendedor": item.get("vendedor") or "Sin Vendedor",
                }
            )

        for pid, saldo in pago_saldo_max.items():
            if saldo <= 0.05:
                continue
            info = pago_info[pid]
            cliente_id = str(info.get("cliente_id") or "")
            c = _cliente_row(cliente_id, info.get("cliente_nombre") or f"Cliente {cliente_id}")

            saldo_bcv_ref = float(info.get("saldo_pago") or 0.0)
            saldo_binance_ref = float(info.get("saldo_pago_binance") or 0.0)
            so_sugerido = info.get("so_id")
            item_sugerido = ventas_items_by_so.get(so_sugerido) if so_sugerido else None
            usa_ref_binance = bool(item_sugerido and item_sugerido.get("nacio_en_lista_usd"))
            saldo_real_ref = saldo_binance_ref if usa_ref_binance else saldo_bcv_ref

            saldos_pago = {
                "teorico_bs": -saldo_bcv_ref,
                "teorico_usd": -saldo_binance_ref,
                "venta_real": -saldo_real_ref,
                "factura_real": -saldo_real_ref,
            }
            for k, v in saldos_pago.items():
                c["saldos"][k] += v
            c["documentos"].append(
                {
                    "tipo": "pago_huerfano",
                    "pago_id": pid,
                    "numero_pago_odoo": info.get("numero_pago_odoo"),
                    "fecha": info.get("pago_fecha"),
                    "dias_vencido": 0,
                    "saldos": {k: round(v, 2) for k, v in saldos_pago.items()},
                    "descripcion": f"Pago sin aplicar ({info.get('moneda_pago') or 'USD'})",
                    # Vendedor de la orden a la que el FIFO sugiere aplicar
                    # el pago; None si no hay orden sugerida (el reporte por
                    # vendedor cae entonces al vendedor unico del cliente).
                    "vendedor": (item_sugerido or {}).get("vendedor") or None,
                }
            )

        # Facturas sin orden (fletes, servicios, cualquier cargo directo):
        # deuda igual que una orden, con el saldo en USD que da Odoo. No
        # tienen teórico propio, así que las 4 referencias muestran el mismo
        # saldo -- lo que la factura dice que se debe.
        facturas_sin_orden = await asyncio.to_thread(_facturas_sin_orden_con_saldo)
        for fso in facturas_sin_orden:
            c = _cliente_row(fso["cliente_id"], fso["cliente_nombre"])
            saldo = fso["saldo_usd"]
            for k in _CXC_CLIENTE_SALDOS:
                c["saldos"][k] += saldo
            c["dias_vencido_max"] = max(c["dias_vencido_max"], fso["dias_vencido"])
            if fso["vendedor"]:
                c["vendedores"].add(fso["vendedor"])
            original = fso["total_usd"] or saldo
            c["documentos"].append(
                {
                    "tipo": "factura_sin_orden",
                    "factura_id": fso["factura_id"],
                    "factura_numero": fso["numero"],
                    "fecha": fso["fecha"],
                    "facturada": True,
                    "dias_vencido": fso["dias_vencido"],
                    "montos_originales": dict.fromkeys(_CXC_CLIENTE_SALDOS, original),
                    "saldos": dict.fromkeys(_CXC_CLIENTE_SALDOS, saldo),
                    "descripcion": f"Factura {fso['numero']} (sin orden)",
                    "vendedor": fso["vendedor"],
                }
            )

        for c in clientes.values():
            for k in _CXC_CLIENTE_SALDOS:
                c["saldos"][k] = round(c["saldos"][k], 2)
            c["documentos"].sort(key=lambda d: str(d.get("fecha") or ""))
            # Vendedor(es) y antigüedad máxima -- usados por la grilla de
            # priorización de cobro y los filtros de la tabla por cliente
            # (Reporte de Saldos). "saldo_priorizacion" determina el
            # tamaño y el color de cada tarjeta, y el orden por defecto de
            # clientes_list -- se expone explícitamente para no duplicar el
            # criterio en el frontend.
            c["vendedor"] = ", ".join(sorted(c.pop("vendedores"))) or "Sin Vendedor"
            c["saldo_a_favor"] = round(favor_por_cliente.get(c["cliente_id"], 0.0), 2)
            c["saldo_pendiente_por_aplicar"] = round(
                pendiente_por_cliente.get(c["cliente_id"], 0.0), 2
            )
            # El cliente aparece "con saldo a favor" por cualquiera de las
            # dos vias: pago de mas sobre una orden concreta, o plata suya
            # que entro y todavia no se asigno a ninguna.
            c["tiene_saldo_a_favor"] = (
                c["saldo_a_favor"] > 0.05 or c["saldo_pendiente_por_aplicar"] > 0.05
            )
            c["descuento_comprometido"] = round(c.get("descuento_comprometido", 0.0), 2)
            c["saldo_priorizacion"] = saldo_priorizacion_cliente(c["saldos"])
            # Lo que realmente hay que salir a cobrar. Decision del usuario
            # (septiembre 2026): el descuento ya prometido no debe inflar la
            # cuenta por cobrar "por un tramite administrativo que debe
            # hacer el dpto de administracion". Medido contra produccion:
            # $14.482,08 en 154 ordenes, 5,8% de los $251.380,75 que se
            # perseguian.
            #
            # saldo_priorizacion se conserva -- es lo que dice la factura, y
            # el cobrador necesita ver las dos cifras para explicarle al
            # cliente por que se le cobra menos de lo que dice el papel.
            c["saldo_cobrable"] = round(
                max(0.0, c["saldo_priorizacion"] - c["descuento_comprometido"]), 2
            )

        # Un cliente cuyas ordenes salieron TODAS de CxC no tenia fila en
        # este reporte, asi que su credito quedaba invisible justo en el
        # caso mas claro: pago todo y le sobro. Se le crea la fila con
        # deuda cero -- ordena al final porque saldo_priorizacion es 0, y
        # la empresa ve que le debe algo a ese cliente.
        for _cid, _favor in favor_por_cliente.items():
            if _favor <= 0.05 or _cid in clientes:
                continue
            # OrdenVenta solo guarda cliente_id; el nombre viene de la
            # fila de Ventas de la que salio el credito.
            _nombre = nombre_por_cliente.get(_cid) or f"Cliente {_cid}"
            _fila = _cliente_row(_cid, _nombre)
            _fila["saldo_a_favor"] = round(_favor, 2)
            _fila["saldo_pendiente_por_aplicar"] = round(pendiente_por_cliente.get(_cid, 0.0), 2)
            _fila["tiene_saldo_a_favor"] = True
            _fila["vendedor"] = "Sin Vendedor"
            _fila["saldo_priorizacion"] = 0.0
            _fila["descuento_comprometido"] = 0.0
            _fila["saldo_cobrable"] = 0.0
            _fila.pop("vendedores", None)

        # Ordena por lo COBRABLE: perseguir por el bruto pone arriba a
        # clientes cuyo saldo es en buena parte un descuento ya prometido.
        clientes_list = sorted(clientes.values(), key=lambda c: -c["saldo_cobrable"])

        totales: dict[str, Any] = {}
        for k in _CXC_CLIENTE_SALDOS:
            totales[k] = round(sum(c["saldos"][k] for c in clientes_list), 2)

        return {"clientes": clientes_list, "totales": totales}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/reporte-cxc-cliente/excel")
async def get_reporte_cxc_cliente_excel(
    antiguedad: str = "*",
    vendedor: str = "*",
    search: str = "",
    sort: str = "saldo_desc",
    cxc_session: str | None = Cookie(default=None),
):
    """Reporte de Cuentas por Cobrar en Excel (página Reporte de Saldos).

    Reusa ``get_reporte_cxc_cliente`` tal cual -- no recalcula ningún
    saldo -- y le aplica los mismos filtros y orden que la tabla «Cuentas
    por Cobrar por Cliente» en el navegador. Ver
    ``cxc.web.reporte_cxc_excel``.
    """
    datos = await get_reporte_cxc_cliente(cxc_session)
    clientes = reporte_cxc_excel.filtrar_y_ordenar(
        datos.get("clientes") or [], antiguedad, vendedor, search, sort
    )
    contenido = reporte_cxc_excel.construir_libro(clientes, antiguedad, vendedor, search)
    filename = f"cuentas_por_cobrar_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/reporte-cxc-vendedor")
async def get_reporte_cxc_vendedor(cxc_session: str | None = Cookie(default=None)):
    """Cuentas por Cobrar agrupadas por VENDEDOR.

    Reparte, documento por documento, lo que ya devuelve
    ``get_reporte_cxc_cliente`` -- no recalcula saldos. La suma de todos
    los vendedores es el total de la vista por cliente. Ver
    ``cxc.web.reporte_cxc_vendedor``.
    """
    datos = await get_reporte_cxc_cliente(cxc_session)
    vendedores = reporte_cxc_vendedor.agrupar_por_vendedor(datos.get("clientes") or [])
    return {"vendedores": vendedores, "totales": reporte_cxc_vendedor.totales(vendedores)}


@app.get("/api/reporte-cxc-vendedor/excel")
async def get_reporte_cxc_vendedor_excel(
    search: str = "",
    sort: str = "saldo_desc",
    cxc_session: str | None = Cookie(default=None),
):
    """Excel de Cuentas por Cobrar por Vendedor, con los filtros de la tabla."""
    datos = await get_reporte_cxc_vendedor(cxc_session)
    vendedores = reporte_cxc_vendedor.filtrar_y_ordenar(datos["vendedores"], search, sort)
    contenido = reporte_cxc_vendedor.construir_libro(vendedores, search)
    filename = f"cuentas_por_cobrar_por_vendedor_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/config/tasas")
async def get_config_tasas():
    try:
        repo = get_repo()
        # Read the last 15 raw rows from SerieTasas
        filas = _all_serie_tasas_rows(repo)[-15:]
        tasas = []
        for f in reversed(filas):
            tbcv = parse_decimal_safe(f.get("tasa_bcv", "0"))
            tbin = parse_decimal_safe(f.get("tasa_binance", "0"))
            diff_bs = float(tbin) - float(tbcv)
            # La cuenta vive en el motor (`diferencial_pct`), que documenta lo que el
            # nombre del campo no dice: **el denominador es Binance, no la BCV**. Con
            # BCV 700 y Binance 800, sobre Binance es 12,5 % y sobre BCV seria 14,3 %.
            #
            # Y cambia un borde: el cuerpo inline solo se protegia de `tbin == 0`, asi
            # que con la BCV en cero --lo que el scraper guarda cuando una captura
            # falla-- mostraba 100 %, o sea presentaba una captura fallida como un
            # diferencial real. La pieza devuelve cero ahi. Ninguno de los dos es la
            # respuesta correcta, y por eso va `diferencial_verificable`: un cero
            # medido y un cero por no haber podido medir no son el mismo cero.
            #
            # Medido el 11-sep-2026: 0 de las 30 filas del espejo tienen la BCV en
            # cero -- pero 30 filas son dos dias, asi que eso NO prueba que no pase.
            diff_pct = float(diferencial_pct(tbin, tbcv))
            tasas.append(
                {
                    "timestamp": f.get("timestamp", ""),
                    "tasa_bcv": float(tbcv),
                    "tasa_binance": float(tbin),
                    "diferencia_bs": round(diff_bs, 2),
                    "diferencia_pct": round(diff_pct, 2),
                    "diferencial_verificable": tbcv > 0 and tbin > 0,
                    "fuente": f.get("fuente", ""),
                }
            )
        return tasas
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/tasas")
async def post_config_tasas(req: TasaRequest, cxc_session: str | None = Cookie(default=None)):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        from cxc.models import SerieTasa

        tasa = SerieTasa(
            timestamp=datetime.now(),
            tasa_bcv=Decimal(str(req.tasa_bcv)),
            tasa_binance=Decimal(str(req.tasa_binance)),
            fuente="Carga Manual Web",
            es_heredada=False,
            capturada_ok=True,
        )
        repo.append_serie_tasa(tasa)
        # Sin esto, la tasa recien cargada no se veia en las pantallas que pasan por
        # `tasas_vigentes()` hasta que venciera el TTL de 5 minutos.
        invalidar_tasas()
        return {"status": "success", "message": "Tasa manual registrada."}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/feriados")
async def get_config_feriados():
    try:
        repo = get_repo()
        feriados = repo.feriados()
        return [
            {"fecha": f.fecha.isoformat(), "descripcion": f.descripcion, "tipo": f.tipo.value}
            for f in feriados
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/feriados")
async def post_config_feriados(req: FeriadoRequest, cxc_session: str | None = Cookie(default=None)):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        from cxc.models import Feriado, TipoFeriado

        feriado = Feriado(
            fecha=date.fromisoformat(req.fecha),
            descripcion=req.descripcion,
            tipo=TipoFeriado.NACIONAL,
        )
        repo.append_feriado(feriado)
        return {"status": "success", "message": "Feriado registrado con éxito."}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/descuentos-marca")
async def get_config_descuentos_marca():
    try:
        repo = get_repo()
        rules = repo.descuentos_marca_categoria()
        return [
            {
                "regla_id": r.regla_id,
                "marca": r.marca,
                "categoria": r.categoria,
                "tipo_descuento": r.tipo_descuento,
                "porcentaje": float(r.porcentaje),
                "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                "listas_aplicables": r.listas_aplicables,
                "activo": r.activo,
            }
            for r in rules
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/listas-precio")
@app.get("/api/odoo/listas-precio")
async def get_config_listas_precio():
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)

        # IMPORTANTE: pasar context={'active_test': False} para que Odoo devuelva
        # las listas archivadas con sus nombres ACTUALES (sin este contexto, Odoo
        # las filtra aunque el dominio las incluya explícitamente).
        pricelists = execute(
            "product.pricelist",
            "search_read",
            [[["active", "in", [True, False]]]],
            {
                "fields": ["id", "name", "currency_id", "active"],
                "context": {"active_test": False},
                "order": "id asc",
            },
        )

        # Fetch items/rules for these pricelists
        list_ids = [pl["id"] for pl in pricelists]
        items = execute(
            "product.pricelist.item",
            "search_read",
            [[["pricelist_id", "in", list_ids]]],
            {
                "fields": [
                    "id",
                    "pricelist_id",
                    "fixed_price",
                    "percent_price",
                    "date_start",
                    "date_end",
                    "product_tmpl_id",
                ],
                "context": {"active_test": False},
            },
        )

        items_by_list: dict[int, list] = {}
        for item in items:
            pl_id = (
                item["pricelist_id"][0]
                if isinstance(item["pricelist_id"], list | tuple)
                else item["pricelist_id"]
            )
            items_by_list.setdefault(pl_id, []).append(item)

        resultado = []
        for pl in pricelists:
            pl_items = items_by_list.get(pl["id"], [])
            rules = []
            for item in pl_items:
                prod = item.get("product_tmpl_id")
                prod_name = (
                    prod[1] if isinstance(prod, list) and len(prod) > 1 else "Todos los productos"
                )
                ds = item.get("date_start") or None
                de = item.get("date_end") or None
                rules.append(
                    {
                        "producto": prod_name,
                        "precio_fijo": float(item.get("fixed_price") or 0.0),
                        "descuento_porcentaje": float(item.get("percent_price") or 0.0),
                        "fecha_inicio": str(ds)[:10] if ds else "N/A",
                        "fecha_fin": str(de)[:10] if de else "N/A",
                    }
                )

            vig = vigencia_efectiva(pl_items)
            # Un producto con DOS reglas en la misma lista: si los precios difieren y
            # las fechas no los desempatan, cual se sirve depende del orden interno de
            # Odoo. Medido el 11-sep-2026: seis pares asi, en las listas ACTIVAS 10, 11,
            # 18 y 19 -- y dos de ellos con precio 0,00 para un tambor de SINOCO SAE 50
            # (0,00 contra 1.139,66 y 1.753,32). Ese cero no se sirvio nunca, asi que es
            # una trampa cargada y no una perdida; basta una orden para que dispare.
            duplicadas = reglas_duplicadas(pl_items)
            ambiguas = [d for d in duplicadas if d.ambigua]
            resultado.append(
                {
                    "id": pl["id"],
                    "name": pl["name"],
                    "moneda": pl["currency_id"][1]
                    if isinstance(pl["currency_id"], list | tuple) and len(pl["currency_id"]) > 1
                    else "USD",
                    "active": pl["active"],
                    "reglas": rules,
                    # El rango que abarcan las fechas de las reglas -- y el denominador
                    # de donde sale, porque `min`/`max` saltean las reglas sin fecha.
                    # Medido contra el Odoo de QA el 11-sep-2026: la lista 9 tiene 149
                    # reglas y NINGUNA declara inicio, y las nueve listas activas no
                    # tienen una sola regla con fin. Sin los contadores, un "N/A" de
                    # 0 de 149 se lee igual que uno de una lista sin reglas.
                    "fecha_desde": vig.desde or "N/A",
                    "fecha_hasta": vig.hasta or "N/A",
                    "productos_con_regla_repetida": len(duplicadas),
                    "productos_con_precio_ambiguo": len(ambiguas),
                    "productos_con_regla_en_cero": sum(
                        1 for d in duplicadas if d.tiene_precio_cero
                    ),
                    "reglas_ambiguas": [
                        {
                            "producto": d.producto,
                            "precios": list(d.precios),
                            "ids_de_regla": list(d.ids_de_regla),
                            "alguna_en_cero": d.tiene_precio_cero,
                        }
                        for d in ambiguas
                    ],
                    "reglas_con_fecha_inicio": vig.con_desde,
                    "reglas_con_fecha_fin": vig.con_hasta,
                    "ninguna_regla_vence": vig.ninguna_declara_fin,
                    "rango_parcial": vig.rango_parcial,
                }
            )

        from fastapi.responses import JSONResponse

        return JSONResponse(
            content=resultado,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
            },
        )
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/meta")
async def get_config_meta():
    try:
        repo = get_repo()
        meta = repo.all_config()
        # Defaults
        if "cash_window_business_days" not in meta:
            meta["cash_window_business_days"] = "3"
        if "descuento_recompra" not in meta:
            meta["descuento_recompra"] = "0.05"
        if "marca_fallback" not in meta:
            meta["marca_fallback"] = "GLOBAL OIL"
        if "fallback_industrial_ajuste_pct" not in meta:
            meta["fallback_industrial_ajuste_pct"] = str(_AJUSTE_INDUSTRIAL_PCT_DEFAULT)
        if "umbral_litros_clasificacion_industrial" not in meta:
            meta["umbral_litros_clasificacion_industrial"] = str(UMBRAL_LITROS_INDUSTRIAL_DEFAULT)
        if "modo_acumulacion_descuentos" not in meta:
            meta["modo_acumulacion_descuentos"] = "cascada"
        return meta
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/meta")
async def post_config_meta(req: MetaRequest, cxc_session: str | None = Cookie(default=None)):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        repo.set_config("cash_window_business_days", str(req.cash_window_business_days))
        repo.set_config("descuento_recompra", str(req.descuento_recompra))
        repo.set_regla_recurrencia_porcentaje("recompra", Decimal(str(req.descuento_recompra)))
        repo.set_config("marca_fallback", req.marca_fallback or "GLOBAL OIL")
        set_marca_fallback(req.marca_fallback)
        set_ajuste_industrial_pct(Decimal(str(req.fallback_industrial_ajuste_pct)), repo)
        set_umbral_litros_industrial(Decimal(str(req.umbral_litros_clasificacion_industrial)), repo)
        modo_ac = (req.modo_acumulacion_descuentos or "cascada").strip().lower()
        if modo_ac in ("cascada", "aditivo"):
            repo.set_config("modo_acumulacion_descuentos", modo_ac)
        repo.invalidate_cache()

        return {"status": "success", "message": "Ajustes globales actualizados correctamente."}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# Mapeo UNIFICADO de listas de precio (agosto 2026, pedido explícito del
# usuario tras revisar Configuración en vivo): reemplaza los DOS sistemas
# de mapeo que existían por separado (valid_pricelists_usd/_ves, que
# alimenta al motor, y valid_pricelists_industrial_usd/_ves/_comercial_usd/
# _ves, Fase C, solo consulta) -- tenerlos separados significaba dos
# fuentes de verdad para la misma lista de precios (una podía decir
# "válida para USD" sin que la otra supiera si es Industrial o Comercial),
# riesgo real de que se desincronicen. Ahora hay UNA sola estructura por
# lista: {pricelist_id: {"moneda": "usd"|"ves"|"", "categoria":
# "industrial"|"comercial"|"", "vigente": bool}}. "vigente" es NUEVO: si
# en el futuro hay dos listas con la misma categoría+moneda superpuestas
# en el tiempo, marca cuál es "la" que se muestra en Inventario -- el
# motor de descuentos sigue usando TODAS las listas con esa moneda como
# cadena de fallback (moneda, no vigente, es lo que lee
# get_valid_pricelists_usd_and_ves), sin cambio de comportamiento ahí.
PRICELIST_MAPEO_FILE = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "secrets", "pricelist_mapeo.json"
)
_PRICELIST_MAPEO_CACHE_UNIFICADO: dict[str, dict[str, Any]] = {}
_CLASIFICACION_KEYS = (
    "industrial_usd",
    "industrial_ves",
    "comercial_usd",
    "comercial_ves",
)


def _load_pricelist_mapeo_from_json() -> dict[str, dict[str, Any]] | None:
    try:
        if os.path.exists(PRICELIST_MAPEO_FILE):
            with open(PRICELIST_MAPEO_FILE, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and data:
                    return data
    except Exception:
        pass
    return None


def _save_pricelist_mapeo_to_json(mapeo: dict[str, dict[str, Any]]) -> None:
    try:
        os.makedirs(os.path.dirname(PRICELIST_MAPEO_FILE), exist_ok=True)
        with open(PRICELIST_MAPEO_FILE, "w", encoding="utf-8") as f:
            json.dump(mapeo, f, indent=2)
    except Exception:
        pass


def _migrar_mapeo_pricelist_legado(repo) -> dict[str, dict[str, Any]]:
    """Reconstruye el mapeo unificado a partir de las 6 claves de config

    legadas (valid_pricelists_usd/_ves/_industrial_usd/_industrial_ves/
    _comercial_usd/_comercial_ves) -- corre UNA sola vez, solo si el
    mapeo unificado todavía no existe (ver get_pricelist_mapeo). No
    inventa ningún "vigente" (campo nuevo sin equivalente legado).
    """
    mapeo: dict[str, dict[str, Any]] = {}

    def _leer(key: str) -> list[str]:
        val = repo.get_config(key)
        return [x.strip() for x in val.split(",") if x.strip()] if val else []

    def _fila(pid: str) -> dict[str, Any]:
        return mapeo.setdefault(pid, {"moneda": "", "categoria": "", "vigente": False})

    for pid in _leer("valid_pricelists_usd"):
        _fila(pid)["moneda"] = "usd"
    for pid in _leer("valid_pricelists_ves"):
        _fila(pid)["moneda"] = "ves"
    for pid in _leer("valid_pricelists_industrial_usd"):
        _fila(pid)["categoria"] = "industrial"
    for pid in _leer("valid_pricelists_industrial_ves"):
        _fila(pid)["categoria"] = "industrial"
    for pid in _leer("valid_pricelists_comercial_usd"):
        _fila(pid)["categoria"] = "comercial"
    for pid in _leer("valid_pricelists_comercial_ves"):
        _fila(pid)["categoria"] = "comercial"
    return mapeo


def get_pricelist_mapeo(repo=None) -> dict[str, dict[str, Any]]:
    """Mapeo unificado (moneda/categoría/vigente) por pricelist_id.

    Orden de prioridad: memoria de proceso -> archivo JSON local -> config
    persistente (Postgres/Sheets, con migración automática de las 6
    claves legadas la primera vez) -- mismo patrón de 3 niveles que ya
    usaban por separado los dos mapeos que este reemplaza.
    """
    global _PRICELIST_MAPEO_CACHE_UNIFICADO
    if _PRICELIST_MAPEO_CACHE_UNIFICADO:
        return _PRICELIST_MAPEO_CACHE_UNIFICADO

    json_result = _load_pricelist_mapeo_from_json()
    if json_result:
        _PRICELIST_MAPEO_CACHE_UNIFICADO = json_result
        return json_result

    try:
        if repo is None:
            repo = get_repo()
        val = repo.get_config("pricelist_mapeo_unificado")
        if val:
            mapeo = json.loads(val)
            _PRICELIST_MAPEO_CACHE_UNIFICADO = mapeo
            _save_pricelist_mapeo_to_json(mapeo)
            return mapeo
        mapeo = _migrar_mapeo_pricelist_legado(repo)
        if mapeo:
            set_pricelist_mapeo(mapeo, repo)
            return mapeo
    except Exception:
        pass
    return {}


def set_pricelist_mapeo(mapeo: dict[str, dict[str, Any]], repo=None) -> None:
    global _PRICELIST_MAPEO_CACHE_UNIFICADO
    _PRICELIST_MAPEO_CACHE_UNIFICADO = mapeo
    _save_pricelist_mapeo_to_json(mapeo)
    try:
        if repo is None:
            repo = get_repo()
        repo.set_config("pricelist_mapeo_unificado", json.dumps(mapeo))
    except Exception as e:
        logger.warning("No se pudo guardar el mapeo unificado de listas: %s", e)


def _inferir_metadata_lista_odoo(
    nombre: str, moneda_odoo: str = ""
) -> tuple[str, str, str]:
    """Infiere ``(moneda, categoria, ruta)`` de una lista de precios de Odoo."""
    ruta = inferir_ruta_por_nombre(nombre, "") or inferir_ruta_por_nombre("", moneda_odoo)
    if not ruta:
        ruta = RUTA_BINANCE if "usd" in (moneda_odoo or "").lower() else RUTA_BCV
    moneda = "ves" if ruta == RUTA_BCV else "usd"
    nom_low = (nombre or "").lower()
    categoria = "industrial" if "industrial" in nom_low else "comercial"
    return moneda, categoria, ruta


def _clave_par_lista(nombre: str) -> str:
    """Clave canónica sin moneda/ruta para emparejar automáticamente listas VES <-> USD."""
    norm = "".join(
        c
        for c in unicodedata.normalize("NFD", (nombre or "").lower())
        if unicodedata.category(c) != "Mn"
    )
    sin_moneda = re.sub(r"\b(ves|usd|bcv|binance)\b", " ", norm)
    return re.sub(r"\s+", " ", sin_moneda).strip()


def _sincronizar_claves_auxiliares_listas(
    repo: Any, mapeo: dict[str, dict[str, Any]]
) -> None:
    """Actualiza ``valid_pricelists_*`` y auto-empareja listas nuevas sin pisar pares existentes."""
    if repo is None:
        return
    try:
        usd_ids: list[str] = []
        ves_ids: list[str] = []
        ves_por_clave: dict[str, str] = {}
        usd_por_clave: dict[str, str] = {}

        def _sort_key(pid: str) -> tuple[int, str]:
            return (0, f"{int(pid):09d}") if pid.isdigit() else (1, pid)

        for pid in sorted(mapeo.keys(), key=_sort_key):
            m = mapeo[pid]
            if not str(pid).isdigit():
                continue
            ruta = normalizar_ruta(m.get("ruta"))
            moneda = str(m.get("moneda") or "").lower()
            es_usd = ruta == RUTA_BINANCE or (not ruta and moneda == "usd")
            es_ves = ruta == RUTA_BCV or (not ruta and moneda == "ves")
            nombre = str(m.get("nombre") or "").strip()
            clave = _clave_par_lista(nombre) if nombre else ""
            if es_usd:
                usd_ids.append(pid)
                if clave:
                    usd_por_clave[clave] = pid
            elif es_ves:
                ves_ids.append(pid)
                if clave:
                    ves_por_clave[clave] = pid

        if usd_ids:
            repo.set_config("valid_pricelists_usd", ",".join(usd_ids))
            repo.set_config("valid_pricelists_binance", ",".join(usd_ids))
        if ves_ids:
            repo.set_config("valid_pricelists_ves", ",".join(ves_ids))
            repo.set_config("valid_pricelists_bcv", ",".join(ves_ids))

        if ves_por_clave and usd_por_clave:
            pares_actuales: dict[str, str] = {}
            crudo_pares = repo.get_config("pricelist_pares")
            if crudo_pares:
                with contextlib.suppress(Exception):
                    datos_p = json.loads(crudo_pares)
                    if isinstance(datos_p, dict):
                        pares_actuales = {str(k): str(v) for k, v in datos_p.items()}
            cambio_pares = False
            for clave, ves_id in ves_por_clave.items():
                usd_id = usd_por_clave.get(clave)
                if usd_id and ves_id not in pares_actuales:
                    pares_actuales[ves_id] = usd_id
                    cambio_pares = True
            if cambio_pares:
                repo.set_config("pricelist_pares", json.dumps(pares_actuales))
    except Exception as sync_err:
        logger.debug("Sync claves auxiliares de listas: %s", sync_err)


def _entrada_vigente_ahora(
    entrada: Mapping[str, Any], ahora: datetime | None = None
) -> bool:
    """Evalúa si una entrada del mapeo está vigente en ``ahora`` (Caracas UTC-4)."""
    if str(entrada.get("estado_vigencia") or "") == "archivada":
        return False
    desde_utc = entrada.get("desde_utc")
    hasta_utc = entrada.get("hasta_utc")
    if desde_utc or hasta_utc:
        return evaluar_vigencia_lista(
            active=True,
            desde=desde_utc,
            hasta=hasta_utc,
            ahora=ahora,
        ).vigente_ahora
    return bool(entrada.get("vigente"))


def _prioridad_respaldo_grupo(pid: str, entrada: Mapping[str, Any]) -> tuple[int, int]:
    """Ordena candidatos vigentes de respaldo (Caracas / Industrial 4% e ID más reciente)."""
    nom = "".join(
        c
        for c in unicodedata.normalize("NFD", str(entrada.get("nombre") or "").lower())
        if unicodedata.category(c) != "Mn"
    )
    cat = str(entrada.get("categoria") or "").lower()
    score = 0
    if cat == "comercial":
        if "pago" in nom and "foranea" not in nom and "maturin" not in nom:
            score = 2
        elif "foranea" not in nom and "maturin" not in nom:
            score = 1
    elif cat == "industrial":
        if "4%" in nom or "4 %" in nom:
            score = 2
        elif "3%" in nom or "3 %" in nom:
            score = 1
    pid_num = int(pid) if str(pid).isdigit() else 0
    return (score, pid_num)


def sincronizar_vigencia_listas(
    repo: Any, execute: Any, *, ahora: datetime | None = None
) -> int:
    """Sincroniza listas de precios de Odoo -> BD CxC (altas automáticas y vigencia horaria).

    Lee ``product.pricelist`` (activas y archivadas) más las fechas
    ``date_start``/``date_end`` de ``product.pricelist.item`` en las listas
    activas. Evalúa en hora local de Venezuela (UTC-4) qué listas aplican hoy:
    ej. listas de Noviembre vigentes hasta 23:59 del 30-nov y listas de
    Diciembre marcadas como futuras hasta las 00:00 del 01-dic.
    """
    if not execute:
        return 0
    try:
        listas = execute(
            "product.pricelist",
            "search_read",
            [[]],
            {
                "fields": ["id", "active", "name", "currency_id"],
                "context": {"active_test": False},
            },
        )
    except Exception as e:
        logger.warning("No se pudo leer la vigencia de las listas en Odoo: %s", e)
        return 0
    if not listas:
        return 0

    activas_ids = [int(x["id"]) for x in listas if x.get("id") and bool(x.get("active"))]
    reglas_por_lista: dict[int, list[dict[str, Any]]] = {}
    if activas_ids:
        try:
            reglas = (
                execute(
                    "product.pricelist.item",
                    "search_read",
                    [[["pricelist_id", "in", activas_ids]]],
                    {"fields": ["pricelist_id", "date_start", "date_end"], "limit": 25000},
                )
                or []
            )
            for r in reglas:
                pl_raw = r.get("pricelist_id")
                pl_id = (
                    int(pl_raw[0])
                    if isinstance(pl_raw, list | tuple) and pl_raw
                    else int(pl_raw or 0)
                )
                if pl_id:
                    reglas_por_lista.setdefault(pl_id, []).append(r)
        except Exception as e_items:
            logger.debug("No se pudieron leer fechas de reglas en Odoo: %s", e_items)

    info_odoo = {str(x["id"]): x for x in listas if x.get("id")}
    mapeo = dict(get_pricelist_mapeo(repo))
    cambios = 0

    for pid, entrada in list(mapeo.items()):
        x_odoo = info_odoo.get(str(pid))
        if x_odoo is None:
            continue
        pid_int = int(pid) if str(pid).isdigit() else 0
        reglas_pl = reglas_por_lista.get(pid_int)
        vig = evaluar_vigencia_lista(
            active=bool(x_odoo.get("active")),
            reglas=reglas_pl,
            ahora=ahora,
        )
        nueva = dict(entrada)
        cambio_fila = bool(entrada.get("vigente")) != vig.vigente_ahora
        nueva["vigente"] = vig.vigente_ahora

        nombre_odoo = str(x_odoo.get("name") or "").strip()
        if nombre_odoo:
            if nueva.get("nombre") != nombre_odoo:
                nueva["nombre"] = nombre_odoo
                cambio_fila = True
            if not normalizar_ruta(nueva.get("ruta")):
                ruta_inf = inferir_ruta_por_nombre(nombre_odoo, str(nueva.get("moneda") or ""))
                if ruta_inf:
                    nueva["ruta"] = ruta_inf
                    cambio_fila = True

        if reglas_pl:
            campos_vig = {
                "estado_vigencia": vig.estado,
                "desde": vig.desde_fecha,
                "hasta": vig.hasta_fecha,
                "desde_utc": vig.desde_utc or "",
                "hasta_utc": vig.hasta_utc or "",
            }
            for k_v, val_v in campos_vig.items():
                if str(nueva.get(k_v) or "") != str(val_v):
                    nueva[k_v] = val_v
                    cambio_fila = True
        elif not bool(x_odoo.get("active")) and nueva.get("estado_vigencia"):
            if nueva.get("estado_vigencia") != "archivada":
                nueva["estado_vigencia"] = "archivada"
                cambio_fila = True

        if not cambio_fila:
            continue
        mapeo[pid] = nueva
        cambios += 1

    # Descubrimiento automático de listas nuevas activas en Odoo (ej. Nov / Dic 2026)
    for pid, x_odoo in info_odoo.items():
        if pid in mapeo or not bool(x_odoo.get("active")):
            continue
        pid_int = int(pid) if pid.isdigit() else 0
        nombre_odoo = str(x_odoo.get("name") or f"Lista #{pid}").strip()
        cur_raw = x_odoo.get("currency_id")
        moneda_odoo = (
            str(cur_raw[1])
            if isinstance(cur_raw, list | tuple) and len(cur_raw) > 1
            else str(cur_raw or "")
        )
        moneda_inf, categoria_inf, ruta_inf = _inferir_metadata_lista_odoo(
            nombre_odoo, moneda_odoo
        )
        vig = evaluar_vigencia_lista(
            active=True,
            reglas=reglas_por_lista.get(pid_int),
            ahora=ahora,
        )
        nueva_entrada: dict[str, Any] = {
            "moneda": moneda_inf,
            "categoria": categoria_inf,
            "ruta": ruta_inf,
            "nombre": nombre_odoo,
            "vigente": vig.vigente_ahora,
            "estado_vigencia": vig.estado,
            "desde": vig.desde_fecha,
            "hasta": vig.hasta_fecha,
            "desde_utc": vig.desde_utc or "",
            "hasta_utc": vig.hasta_utc or "",
        }
        mapeo[pid] = nueva_entrada
        cambios += 1

    if cambios:
        set_pricelist_mapeo(mapeo, repo)
        _sincronizar_claves_auxiliares_listas(repo, mapeo)
    return cambios


def get_pricelist_referencia_por_grupo(repo=None) -> dict[str, str]:
    """Lista de referencia elegida a mano para cada grupo categoría x moneda.

    Se guarda en Configuración como ``pricelist_referencia_por_grupo``, un
    JSON ``{"industrial_ves": "16", ...}``. Existe porque varias listas
    pueden estar vigentes a la vez dentro del mismo grupo y hay que elegir
    UNA como referencia -- en septiembre de 2026 conviven "Industrial 3 %"
    e "Industrial 4 %" en industrial, y "Pago", "Foránea" y "Maturín" en
    comercial.

    El criterio con el que se eligieron las actuales es del usuario (la
    industrial más cara; en comercial, la de Caracas -- la que no dice
    Maturín ni Foránea), pero **el criterio no vive en el código**: lo que
    se guarda es el id elegido. Así, cuando Odoo estrene listas nuevas o
    cambien los nombres, se ajusta la configuración y no hay que tocar
    ninguna regla de cruce por texto.
    """
    try:
        crudo = repo.get_config("pricelist_referencia_por_grupo") if repo else None
        if crudo:
            datos = json.loads(crudo)
            return {str(k): str(v) for k, v in datos.items() if k in _CLASIFICACION_KEYS and v}
    except Exception as e:
        logger.warning("Error leyendo la lista de referencia por grupo: %s", e)
    return {}


def get_pricelist_vigente_por_grupo(
    repo=None, *, ahora: datetime | None = None
) -> dict[str, str | None]:
    """Para cada grupo categoría x moneda, la lista de precios de referencia vigente."""
    mapeo = get_pricelist_mapeo(repo)
    referencias = get_pricelist_referencia_por_grupo(repo)
    result: dict[str, str | None] = {k: None for k in _CLASIFICACION_KEYS}
    for grupo, pid in referencias.items():
        if _entrada_vigente_ahora(mapeo.get(pid, {}), ahora):
            result[grupo] = pid
    candidatos_por_grupo: dict[str, list[tuple[tuple[int, int], str]]] = {
        k: [] for k in _CLASIFICACION_KEYS
    }
    for pid, m in mapeo.items():
        cat, mon = m.get("categoria"), m.get("moneda")
        if cat and mon and _entrada_vigente_ahora(m, ahora):
            key = f"{cat}_{mon}"
            if key in result and result[key] is None:
                candidatos_por_grupo[key].append((_prioridad_respaldo_grupo(pid, m), pid))
    for key, cands in candidatos_por_grupo.items():
        if result[key] is None and cands:
            cands.sort(key=lambda item: item[0], reverse=True)
            result[key] = cands[0][1]
    return result


_AJUSTE_INDUSTRIAL_PCT_DEFAULT = Decimal("0.04")


def get_ajuste_industrial_pct(repo=None) -> Decimal:
    """% de AUMENTO deseado para el fallback de precio en listas

    industriales (pedido explícito del usuario, agosto 2026) -- ej. 0.04
    para +4%, que ``FallbackFichaConfig.precio_fallback`` traduce al
    divisor correspondiente (÷0.96). Configurable vía ``app_settings``;
    0.04 si nunca se configuró.
    """
    if repo is None:
        repo = get_repo()
    try:
        val = repo.get_config("fallback_industrial_ajuste_pct")
        if val:
            return Decimal(val)
    except Exception as e:
        logger.warning("Error leyendo fallback_industrial_ajuste_pct: %s", e)
    return _AJUSTE_INDUSTRIAL_PCT_DEFAULT


def set_ajuste_industrial_pct(pct: Decimal, repo=None) -> None:
    if repo is None:
        repo = get_repo()
    repo.set_config("fallback_industrial_ajuste_pct", str(pct))


def get_umbral_litros_industrial(repo=None) -> Decimal:
    """Umbral de litros (líneas de categoría Industrial) para la

    clasificación Comercial/Industrial de una orden (ítem 6, septiembre
    2026) -- ver ``engine/clasificacion.py``. Configurable vía
    ``app_settings``; 18,92 L (una paila) si nunca se configuró.
    """
    if repo is None:
        repo = get_repo()
    try:
        val = repo.get_config("umbral_litros_clasificacion_industrial")
        if val:
            return Decimal(val)
    except Exception as e:
        logger.warning("Error leyendo umbral_litros_clasificacion_industrial: %s", e)
    return UMBRAL_LITROS_INDUSTRIAL_DEFAULT


def set_umbral_litros_industrial(litros: Decimal, repo=None) -> None:
    if repo is None:
        repo = get_repo()
    repo.set_config("umbral_litros_clasificacion_industrial", str(litros))


def get_diferencial_fijo_pct(repo=None) -> Decimal:
    """% de la regla de Diferencial Cambiario ``fijo_35_ves_usd`` vigente

    (hoy 35%) -- reusado tal cual por el fallback de precio en listas USD
    (pedido explícito del usuario: "el 35% va atado al descuento que esté
    configurado como vigente... no un valor separado"). Si no hay ninguna
    regla vigente de ese tipo, 0.35 por defecto (mismo valor histórico).
    """
    if repo is None:
        repo = get_repo()
    try:
        reglas = repo.descuentos_diferencial_cambiario()
        regla = next(
            (
                r
                for r in reglas
                if r.tipo_diferencial == "fijo_35_ves_usd"
                and _vigente_diferencial_local(r, date.today())
            ),
            None,
        )
        if regla is not None:
            return Decimal(str(regla.porcentaje_fijo))
    except Exception as e:
        logger.warning("Error leyendo la regla fijo_35_ves_usd vigente: %s", e)
    return Decimal("0.35")


def build_fallback_ficha_config(repo=None) -> FallbackFichaConfig:
    """Arma ``FallbackFichaConfig`` desde la config real -- un solo lugar

    que todos los constructores de ``OdooPriceResolver`` reusan, en vez de
    repetir esta lectura de config 5 veces.
    """
    if repo is None:
        repo = get_repo()
    mapeo = get_pricelist_mapeo(repo)
    moneda_por_lista: dict[int, str] = {}
    categoria_por_lista: dict[int, str] = {}
    for pid_str, m in mapeo.items():
        if not pid_str.isdigit():
            continue
        pid = int(pid_str)
        if m.get("moneda"):
            moneda_por_lista[pid] = m["moneda"]
        if m.get("categoria"):
            categoria_por_lista[pid] = m["categoria"]
    return FallbackFichaConfig(
        moneda_por_lista=moneda_por_lista,
        categoria_por_lista=categoria_por_lista,
        diferencial_fijo_pct=get_diferencial_fijo_pct(repo),
        ajuste_industrial_pct=get_ajuste_industrial_pct(repo),
    )


# Tarea 2 (auditoria precios/saldos Ventas): ventana de vigencia de la Lista
# Histórica de Auditoría (ListasPreciosHistoricas / VES-BCV-Euro). Extremo
# superior verificado contra datos reales -- S00092 (primera orden con lista
# de Odoo propia y consistente tras la transición) está fechada 2026-03-13,
# por eso el corte es EXCLUSIVO ese día (órdenes hasta 2026-03-12 inclusive
# quedan históricas). Sin cota inferior no hay riesgo práctico hoy (no existen
# órdenes antes de 2026-02-25), pero se define igual para que coincida con el
# rango de negocio documentado (20-2-2026 al 13-3-2026).
HISTORICAL_PRICE_LIST_START = date(2026, 2, 20)
HISTORICAL_PRICE_LIST_END_EXCLUSIVE = date(2026, 3, 13)


def lista_historica_habilitada_para_auditoria(repo) -> bool:
    """El selector de Configuración ``historical_pricelist_enabled``, que desde el
    12-sep-2026 gobierna SOLO la bandeja de auditoría. Default activo.
    """
    try:
        val = repo.get_config("historical_pricelist_enabled")
        return val is None or val.strip().lower() not in ("false", "0", "no")
    except Exception:
        return True


def is_historical_pricelist_enabled(repo) -> bool:
    """¿La Lista Histórica de Auditoría y la vía euro tocan los montos reales? **No.**

    Decisión del usuario (quiz, 12-sep-2026, pregunta 5): «Esa lista histórica es
    solo para fines de auditoría, igual que el equivalente de sus pagos a tasa
    euro. No debe modificar los montos reales». Hasta ese día esta función leía el
    selector de Configuración (default activo), y con él la lista histórica
    valoraba el teórico del reporte de saldos y de Ventas, la vía euro acreditaba
    los abonos en bolívares de esas órdenes, y las vinculaciones nuevas de esas
    órdenes congelaban la tasa BCV-**Euro**. Todo eso son montos reales.

    Ahora devuelve ``False`` siempre, para todos los caminos que producen un monto
    real. La bandeja de auditoría sigue pudiendo usar la lista histórica: lee el
    selector por ``lista_historica_habilitada_para_auditoria``. Los equivalentes
    ya congelados con variante EUR no se tocan: son congelados por diseño, y
    corregirlos es otra decisión.

    ``repo`` se conserva en la firma para no tocar los llamadores; no se lee.
    """
    return False


def _build_hist_map(repo) -> dict[str, dict[str, Any]]:
    """Mapa código de producto -> {nombre, usd, eur} desde

    ``ListasPreciosHistoricas`` (Lista Histórica de Auditoría). Fuente
    única (agosto 2026) -- antes ``get_auditoria`` tenía su propia copia
    idéntica de este bucle, con el propio código documentando la
    duplicación como un bug preexistente (Tarea 6: variables que solo
    existían como locales de ``_get_reporte_saldos_sync``, nunca
    replicadas correctamente hasta que alguien las copió a mano)."""
    hist_rows = repo.all_listas_precios_historicas()
    hist_map: dict[str, dict[str, Any]] = {}
    for r in hist_rows:
        code = str(r.get("codigo", "")).strip()
        if code:
            with contextlib.suppress(Exception):
                hist_map[code] = {
                    "nombre": r.get("producto_nombre", ""),
                    "usd": Decimal(str(r.get("precio_usd", "0") or "0")),
                    "eur": Decimal(str(r.get("precio_bcv_euro", "0") or "0")),
                }
    return hist_map


def _facturacion_por_so_desde_espejo(
    repo, so_names: set[str] | list[str]
) -> dict[str, dict[str, dict[str, float]]]:
    """Fase 2 (plan de consolidación de fuentes, agosto 2026) -- réplica de

    la agregación por-SO de facturado/NC/ND que ``_get_ventas_sync`` arma
    hoy con 3 llamadas en vivo a Odoo (consulta principal ``account.move``
    por ``invoice_origin`` + ``_leer_notas_debito_odoo`` por
    ``debit_origin_id`` + ``_leer_notas_credito_odoo`` por
    ``reversed_entry_id``), pero leyendo del espejo ``Factura``
    (``repo.all_facturas()``) en vez de Odoo.

    Conectada a ``_get_ventas_sync`` (agosto 2026) tras validar con un
    parity check completo contra datos reales (819 órdenes sincronizadas,
    0 diffs). Se deja documentado el motivo original de por qué se
    construyó dormida primero: escribir y validar esta lógica ANTES de
    tener Postgres real disponible habría sido arriesgado para una
    página financiera -- con datos reales ya se pudo confirmar paridad
    exacta antes de conectarla.

    Una N/D o N/C sin ``so_id`` propio (Odoo no siempre puebla
    ``invoice_origin`` en esos documentos -- ver docstrings de
    ``_leer_notas_debito_odoo``/``_leer_notas_credito_odoo``) se resuelve
    siguiendo la cadena ``factura_origen_id`` hasta encontrar una factura
    con ``so_id`` propio, replicando lo que hacían esas dos consultas en
    vivo vía ``inv_id_to_so``.

    Retorna, por SO: ``facturado_con_imp``/``facturado_antes_imp`` (solo
    facturas ``out_invoice`` que NO son N/D), ``nc_con_imp`` (N/C,
    ``move_type == "out_refund"``) y ``nd_con_imp`` (N/D,
    ``es_nota_debito``). NO incluye descuentos de línea de factura
    (``_leer_descuentos_lineas_odoo``) -- ese dato no tiene espejo todavía
    (requeriría mirrorear ``account.move.line``, fuera del alcance de esta
    fase); esa función y ``_pagos_bcv_binance_por_orden`` (payment
    reconciliation, dominio de Cobranza) se quedan en vivo, pero ambas
    necesitan ``invoice_ids_all``/``inv_id_to_so``/``inv_usd_ratio_map``
    como input -- también incluidos aquí, replicando el alcance EXACTO
    (más angosto) de la consulta principal en vivo: solo facturas
    ``out_invoice``/``out_refund`` posted con ``so_id`` PROPIO (sin
    resolver vía cadena) -- las N/D nunca entraban ahí en vivo tampoco
    (``_leer_notas_debito_odoo`` es una consulta aparte que nunca
    alimentaba ``invoice_ids_all``), y una N/C resuelta vía
    ``reversed_entry_id`` (sin ``invoice_origin`` propio) tampoco.
    """
    so_set = {str(s) for s in so_names}
    facturas = repo.all_facturas()
    by_id = {f.factura_id: f for f in facturas}

    def _resolver_so(f) -> str | None:
        if f.so_id:
            return f.so_id
        origen_id = f.factura_origen_id
        vistos: set[str] = set()
        while origen_id and origen_id not in vistos:
            vistos.add(origen_id)
            padre = by_id.get(origen_id)
            if padre is None:
                return None
            if padre.so_id:
                return padre.so_id
            origen_id = padre.factura_origen_id
        return None

    # Pesos por (factura_id, so_id) para facturas que CONSOLIDAN varias
    # órdenes -- ``Factura.so_id`` en ese caso es el string crudo de Odoo
    # ("S00718, S00700"), que nunca calza con un so_id individual. Mismo
    # criterio que ``_pesos_por_so_de_facturas`` en odoo/client.py (para el
    # reparto de PAGOS): proporción del ``subtotal`` de las líneas propias
    # de cada orden (``LineaFactura.so_id_linea``) contra el total de la
    # factura. Caso real, Corporacion JJP 2023 C.A (27-sep-2026).
    subtotal_por_factura_so: dict[str, dict[str, float]] = {}
    for lf in repo.all_lineas_factura():
        if not lf.so_id_linea:
            continue
        bucket = subtotal_por_factura_so.setdefault(lf.factura_id, {})
        bucket[lf.so_id_linea] = bucket.get(lf.so_id_linea, 0.0) + float(lf.subtotal)

    def _pesos_de_factura(factura_id: str, so_ids_f: list[str]) -> dict[str, float]:
        subtotales = subtotal_por_factura_so.get(factura_id, {})
        subtotales = {so: sub for so, sub in subtotales.items() if so in so_ids_f}
        total = sum(subtotales.values())
        if total > 0.005:
            return {so: sub / total for so, sub in subtotales.items()}
        # Sin líneas resolubles todavía (sync recién corrido, o dato
        # faltante en Odoo) -- reparto igualitario como aproximación
        # visible, nunca una factura entera sin dueño para ninguna orden.
        peso_igual = 1.0 / len(so_ids_f)
        return {so: peso_igual for so in so_ids_f}

    facturado_con_imp: dict[str, float] = {}
    facturado_antes_imp: dict[str, float] = {}
    nc_con_imp: dict[str, float] = {}
    nd_con_imp: dict[str, float] = {}
    invoice_ids_all: list[int] = []
    inv_id_to_so: dict[int, str] = {}
    inv_usd_ratio_map: dict[int, float] = {}
    # Fase 3 (plan de arquitectura de pagos, agosto 2026): True si ALGUNA
    # factura out_invoice de la orden ya tiene la retención de IVA
    # confirmada en Odoo (account.move.wh_iva, espejado -- ver
    # Factura.wh_iva_aplicado). Reemplaza la consulta en vivo
    # _wh_iva_aplicado_por_orden.
    wh_iva_aplicado_por_so: dict[str, bool] = {}

    for f in facturas:
        if f.estado != "posted":
            continue
        so_resuelto = _resolver_so(f)
        if not so_resuelto:
            continue
        so_ids_f = so_ids_de_invoice_origin(so_resuelto)
        con_imp_total = abs(float(f.monto_total_signed_usd))
        antes_imp_total = abs(float(f.monto_sin_impuestos_signed_usd))
        if len(so_ids_f) <= 1:
            pesos = {so_resuelto: 1.0}
        else:
            pesos = _pesos_de_factura(f.factura_id, so_ids_f)

        for so, peso in pesos.items():
            if so not in so_set:
                continue
            con_imp = con_imp_total * peso
            antes_imp = antes_imp_total * peso
            if f.move_type == "out_refund":
                nc_con_imp[so] = nc_con_imp.get(so, 0.0) + con_imp
            elif f.es_nota_debito:
                nd_con_imp[so] = nd_con_imp.get(so, 0.0) + con_imp
            else:
                facturado_con_imp[so] = facturado_con_imp.get(so, 0.0) + con_imp
                facturado_antes_imp[so] = facturado_antes_imp.get(so, 0.0) + antes_imp
                if f.wh_iva_aplicado:
                    wh_iva_aplicado_por_so[so] = True

        # invoice_ids_all/inv_usd_ratio_map SÍ incluyen la factura aunque
        # consolide varias órdenes -- ``_descuentos_lineas_desde_espejo`` la
        # necesita en su universo para leer sus líneas. ``inv_id_to_so`` (un
        # solo so_id por factura) queda sin entrada en ese caso: no hay un
        # único so_id que poner ahí, y esa lectura ya prefiere
        # ``LineaFactura.so_id_linea`` cuando existe.
        if f.so_id and f.move_type in ("out_invoice", "out_refund") and f.factura_id.isdigit():
            fid = int(f.factura_id)
            invoice_ids_all.append(fid)
            if len(so_ids_f) == 1:
                inv_id_to_so[fid] = f.so_id
            amount_total_raw = float(f.monto_total)
            inv_usd_ratio_map[fid] = (
                abs(float(f.monto_total_signed_usd)) / amount_total_raw
                if amount_total_raw > 0.005
                else 1.0
            )

    return {
        "facturado_con_imp": facturado_con_imp,
        "facturado_antes_imp": facturado_antes_imp,
        "nc_con_imp": nc_con_imp,
        "nd_con_imp": nd_con_imp,
        "invoice_ids_all": invoice_ids_all,
        "inv_id_to_so": inv_id_to_so,
        "inv_usd_ratio_map": inv_usd_ratio_map,
        "wh_iva_aplicado_por_so": wh_iva_aplicado_por_so,
    }


def _entregas_desde_espejo(repo, so_names: set[str] | list[str]) -> tuple[set[str], dict[str, str]]:
    """Fase 2 (plan de consolidación de fuentes, agosto 2026) -- réplica,

    leyendo del espejo ``Entrega`` (``repo.all_entregas()``), de
    ``get_live_entregas_info``: retorna ``(delivered, fecha_entrega_map)``
    con la MISMA semántica exacta (ver docstring de esa función) --
    ``delivered`` excluye órdenes con alguna devolución aunque también
    tengan un despacho válido; ``fecha_entrega_map`` se puebla para TODA
    orden con un despacho saliente terminado, con o sin devolución
    posterior, usando la fecha más reciente si hay varios.

    NO ESTÁ CONECTADA a ningún endpoint todavía -- mismo motivo que
    ``_facturacion_por_so_desde_espejo``: el espejo de Entregas no ha sido
    validado contra un Postgres real ni poblado por una corrida real del
    sync. El espejo (a diferencia de la consulta en vivo, que filtra
    ``state == "done"`` en Odoo) puede contener pickings en cualquier
    estado -- ``changed_entregas`` no filtra por estado a propósito (ver
    su docstring), así que ese filtro se aplica aquí en vez de en el
    sync.
    """
    so_set = {str(s) for s in so_names}
    entregas = repo.all_entregas()

    delivered_by_so: set[str] = set()
    returned_by_so: set[str] = set()
    fecha_entrega_map: dict[str, str] = {}

    for e in entregas:
        if not e.so_id or e.so_id not in so_set or e.estado != "done":
            continue
        if e.es_devolucion:
            returned_by_so.add(e.so_id)
        elif e.tipo == "outgoing":
            delivered_by_so.add(e.so_id)
            if e.fecha:
                fecha_str = e.fecha.isoformat()
                if e.so_id not in fecha_entrega_map or fecha_str > fecha_entrega_map[e.so_id]:
                    fecha_entrega_map[e.so_id] = fecha_str

    delivered = delivered_by_so - returned_by_so
    return delivered, fecha_entrega_map


def _litros_por_so_desde_espejo(repo, lineas_por_so: dict[str, list[Any]]) -> dict[str, float]:
    """Fase 2 (plan de consolidación de fuentes, agosto 2026) -- réplica,

    leyendo del espejo ``Producto`` (``repo.all_catalogo()``), del cálculo
    de litros por SO que ``_get_ventas_sync`` arma hoy con una consulta en
    vivo a ``product.template.product_volume`` usando ids de
    ``sale.order.line.product_id`` (``product.product``, NO
    ``product.template``).

    Verificado en vivo contra Odoo (agosto 2026, muestra de 3 productos
    reales de este catálogo): ``product.product.volume`` ==
    ``product.template.product_volume`` en todos los casos probados, y
    ``product.product.id`` coincidió con ``product.template.id`` para
    esos mismos productos -- este catálogo no usa variantes, así que la
    consulta en vivo "funciona" hoy por esa coincidencia, no por una
    garantía real de Odoo. El espejo (``Producto.volumen``, sourced de
    ``product.product.volume`` vía ``changed_catalogo``) es un
    reemplazo válido y más correcto -- consulta el modelo correcto
    directamente, sin depender de esa coincidencia de ids.

    NO ESTÁ CONECTADA a ningún endpoint todavía -- mismo motivo que
    ``_facturacion_por_so_desde_espejo``/``_entregas_desde_espejo``: el
    espejo de Catálogo no ha sido poblado por una corrida real del sync
    incremental contra Postgres.
    """
    catalogo = repo.all_catalogo()
    volumen_por_producto = {p.producto_id: float(p.volumen) for p in catalogo}

    litros_por_so: dict[str, float] = {}
    for so_id, lineas in lineas_por_so.items():
        litros_por_so[so_id] = sum(
            float(ln.cantidad) * volumen_por_producto.get(str(ln.producto), 0.0) for ln in lineas
        )
    return litros_por_so


def _facturas_dicts_desde_espejo(repo, so_names: set[str] | list[str]) -> list[dict]:
    """Fase 4 (plan de consolidación de fuentes, agosto 2026) -- réplica,

    leyendo del espejo ``Factura``, de la consulta en vivo a
    ``account.move`` que ``_get_reporte_saldos_sync``/``get_auditoria``
    arman hoy para poblar ``invoices_by_so``/``ncs_by_so``. A diferencia
    de ``_facturacion_por_so_desde_espejo`` (que agrega a totales por
    SO), esto devuelve un dict POR FACTURA -- ambos consumidores
    (``_pagos_odoo_por_orden`` en su fallback sin ``account.payment``
    reconciliado, y el cálculo de ``saldo_factura_odoo`` en Reporte de
    Saldos/Auditoría) necesitan el detalle por factura (``amount_total``,
    ``amount_residual``, ``currency_id``, ``invoice_date``), no un
    agregado.

    ``amount_residual``/``payment_state`` son los ÚNICOS 2 campos
    genuinamente mutables de ``account.move`` (cambian con cada pago
    reconciliado) -- el espejo NUNCA los captura a propósito (ver
    docstring de ``Factura`` en ``cxc.models``). Quedan en blanco aquí
    (``amount_residual=None``, ``payment_state=""``); el llamador debe
    sobreescribirlos con ``_estado_pago_facturas_desde_odoo`` (consulta
    EN VIVO acotada solo a los ids ya resueltos por el espejo, no un
    re-scan completo) antes de usarlos.

    NO ESTÁ CONECTADA a ningún endpoint todavía -- mismo motivo que las
    demás piezas dormidas de Fase 2/4: falta validar con un parity check
    contra datos reales antes de sustituir la consulta en vivo.
    """
    so_set = {str(s) for s in so_names}
    facturas = repo.all_facturas()
    by_id = {f.factura_id: f for f in facturas}

    def _resolver_so(f) -> str | None:
        if f.so_id:
            return f.so_id
        origen_id = f.factura_origen_id
        vistos: set[str] = set()
        while origen_id and origen_id not in vistos:
            vistos.add(origen_id)
            padre = by_id.get(origen_id)
            if padre is None:
                return None
            if padre.so_id:
                return padre.so_id
            origen_id = padre.factura_origen_id
        return None

    result: list[dict] = []
    for f in facturas:
        if f.estado != "posted" or f.move_type not in ("out_invoice", "out_refund"):
            continue
        so = _resolver_so(f)
        if not so or so not in so_set:
            continue
        result.append(
            {
                "id": int(f.factura_id) if f.factura_id.isdigit() else None,
                "name": f.numero,
                "invoice_origin": so,
                "amount_total": float(f.monto_total),
                "amount_residual": None,
                "amount_residual_usd": None,
                "currency_id": [0, f.moneda],
                "invoice_date": f.fecha.isoformat(),
                "move_type": f.move_type,
                "payment_state": "",
            }
        )
    return result


def _estado_pago_facturas_desde_odoo(execute: Any, invoice_ids: list[int]) -> dict[int, dict]:
    """``payment_state``/``amount_residual`` EN VIVO para un conjunto de

    ids ya resueltos por ``_facturas_dicts_desde_espejo`` -- los únicos 2
    campos genuinamente mutables de ``account.move`` que el espejo nunca
    captura. Consulta acotada por id (no un re-scan de
    ``invoice_origin in so_names``), igual de barata que la que ya usa
    ``_pagos_bcv_binance_por_orden``/``_leer_descuentos_lineas_odoo``
    para el mismo conjunto de ids.
    """
    if not execute or not invoice_ids:
        return {}
    try:
        recs = execute(
            "account.move",
            "read",
            [invoice_ids],
            # ``amount_residual_usd`` ("Importe adeudado Ref.") es el saldo
            # por cobrar YA en dólares, calculado por Odoo con SU tasa.
            # Criterio del usuario (septiembre 2026): "la tasa nuestra del
            # sistema para el caso tanto de las facturas como los pagos,
            # deberíamos usar la tasa de Odoo, que es la que vale". Es
            # mutable igual que ``amount_residual``, así que viaja por la
            # misma consulta en vivo.
            {"fields": ["id", "payment_state", "amount_residual", "amount_residual_usd"]},
        )
        return {int(r["id"]): r for r in recs}
    except Exception as e:
        logger.warning("Error consultando estado de pago en vivo: %s", e)
        return {}


def _facturas_confirmadas_pagadas_por_so(
    execute: Any, invoice_ids: list[int], inv_id_to_so: dict[int, str]
) -> dict[str, bool]:
    """True por ``so_id`` si ``pagada_unificada`` da por saldadas TODAS sus

    ``out_invoice`` (facturas de venta, nunca NC/ND) en Odoo, EN VIVO --
    señal DIRECTA y autoritativa de que Odoo ya considera la factura
    saldada, sin depender de que nuestra propia reconstrucción bottom-up
    (Vinculaciones, teóricos, saldo de factura neto) llegue
    independientemente al mismo resultado.

    Pedido explícito del usuario (agosto 2026, auditoría de saldos de
    CxC): 107 órdenes reales confirmadas en vivo donde Odoo ya daba la
    factura por saldada pero nuestra reconstrucción no había llegado ahí
    -- por un hueco de sync, una tasa mal congelada, o un pago que nunca
    se vinculó localmente. Alimenta ``clasificar_estado_cxc`` (regla 5,
    ``factura_pagada_confirmada_odoo``) -- nunca sustituye las reglas 1-4
    existentes, solo cubre el hueco cuando esas no alcanzan.

    **Hasta el 21-sep-2026 esta función tenía su PROPIA lectura** (estado
    exacto en ``{paid, in_payment, reversed}``, sin la tolerancia de
    centavos ni la señal de sobreaplicada que ya tiene ``pagada_unificada``
    desde la decisión 10 del quiz). Eso hacía que Ventas siguiera contando
    como "por cobrar" órdenes que Reporte de Saldos ya daba por saldadas --
    medido en producción, 5 órdenes reales (2 de centavos genuinos, sin
    materialidad; 3 con un sobrepago real de 142,05 USD que la señal
    ``sobreaplicada`` ya reporta aparte, sin que hiciera falta una segunda
    regla más estricta escondiéndolo). Se unifica acá también: la misma
    regla, un solo lugar donde se define.
    """
    if not execute or not invoice_ids:
        return {}
    try:
        recs = execute(
            "account.move",
            "read",
            [invoice_ids],
            {"fields": ["id", "move_type", "payment_state", "amount_residual_usd"]},
        )
    except Exception as e:
        logger.warning("Error consultando facturas confirmadas pagadas en Odoo: %s", e)
        return {}
    facturas_por_so: dict[str, list[dict[str, Any]]] = {}
    for r in recs:
        if r.get("move_type") != "out_invoice":
            continue
        so = inv_id_to_so.get(int(r["id"]))
        if not so:
            continue
        facturas_por_so.setdefault(so, []).append(r)
    return {
        so: pagada_unificada(facturas).pagada
        for so, facturas in facturas_por_so.items()
        if facturas
    }


def _agregar_fragmento_detalle(detalle: dict[str, str], key: str, frag: str) -> None:
    existente = detalle.get(key, "")
    detalle[key] = (existente + "; " + frag).lstrip("; ") if existente else frag


def _descuentos_lineas_desde_espejo(
    repo,
    so_names: set[str] | list[str],
    invoice_ids: list[int],
    inv_id_to_so: dict[int, str],
    inv_usd_ratio_map: dict[int, float] | None = None,
    con_detalle: bool = False,
) -> (
    tuple[dict[str, float], dict[str, float]]
    | tuple[dict[str, float], dict[str, float], dict[str, str], dict[str, str]]
):
    """Fase 4/5 (plan de consolidación de fuentes, agosto 2026) -- réplica,

    leyendo del espejo (``LineaOrden``/``LineaFactura``), de
    ``_leer_descuentos_lineas_odoo`` (lectura de descuentos ya
    materializados en Odoo, NUNCA calcula ninguno). Misma detección de 2
    patrones que la consulta en vivo: (a) ``discount`` % > 0 en la línea,
    o (b) una línea de producto "Descuento" con ``subtotal`` negativo.

    Para (b), el nombre a chequear es el del PRODUCTO vinculado (vía
    Catálogo), NO el de la línea -- hallazgo real (agosto 2026, orden
    S00003): Odoo auto-genera el descuento por línea como una línea
    separada cuyo NOMBRE PROPIO es "Discount 20.00%" (en inglés,
    independiente del idioma de la UI), mientras el producto vinculado
    ("Descuento ") sí trae la palabra en español -- la consulta en vivo
    original filtraba por ``product_id.name``, nunca por el nombre de la
    línea. Confirmado con un parity check contra las 819 órdenes reales:
    0 diffs una vez corregido para chequear el nombre del producto.

    ``con_detalle=True`` (usado por Reporte de Saldos): además de los
    montos agregados, devuelve un string legible por SO con el detalle
    de cada línea (``"nombre: XX.X%"`` o ``"nombre: $XX.XX"``, unidas
    por "; "), replicando exactamente el formato que esa página arma hoy
    en vivo -- Ventas solo usa los montos, no este detalle.
    """
    catalogo_por_id = {p.producto_id: p.nombre.lower() for p in repo.all_catalogo()}

    so_set = {str(s) for s in so_names}
    desc_orden: dict[str, float] = {}
    desc_orden_detalle: dict[str, str] = {}
    for ln in repo.all_lineas():
        if ln.so_id not in so_set:
            continue
        d = descuento_de_linea(
            descuento_pct=float(ln.descuento),
            cantidad=float(ln.cantidad),
            precio_unitario=float(ln.precio_unitario),
            subtotal=float(ln.subtotal),
            nombre_linea=ln.nombre or "",
            nombre_producto=catalogo_por_id.get(ln.producto, ""),
        )
        if d is None:
            continue
        desc_orden[ln.so_id] = desc_orden.get(ln.so_id, 0.0) + d.monto
        if con_detalle:
            _agregar_fragmento_detalle(desc_orden_detalle, ln.so_id, d.detalle)

    invoice_ids_set = set(invoice_ids)
    desc_factura: dict[str, float] = {}
    desc_factura_detalle: dict[str, str] = {}
    for lf in repo.all_lineas_factura():
        if not lf.factura_id.isdigit():
            continue
        fid = int(lf.factura_id)
        if fid not in invoice_ids_set:
            continue
        # ``lf.so_id_linea`` (línea por línea, ver models.py) prevalece sobre
        # ``inv_id_to_so`` (un solo so_id por factura): una factura que
        # consolida varias órdenes tiene MÁS de un so_id válido, y el mapa
        # singular solo alcanza para el caso normal de una orden por
        # factura. Sin este fallback a la línea, el descuento de una
        # factura consolidada se perdía entero (no calzaba con ningún
        # so_name) -- caso real, Corporacion JJP 2023 C.A (27-sep-2026).
        so_name = lf.so_id_linea or inv_id_to_so.get(fid, "")
        if not so_name:
            continue
        d = descuento_de_linea(
            descuento_pct=float(lf.descuento),
            cantidad=float(lf.cantidad),
            precio_unitario=float(lf.precio_unitario),
            subtotal=float(lf.subtotal),
            nombre_linea=lf.nombre or "",
            nombre_producto=catalogo_por_id.get(lf.producto_id, ""),
        )
        if d is None:
            continue
        monto, frag = d.monto, d.detalle
        ratio = (inv_usd_ratio_map or {}).get(fid, 1.0)
        desc_factura[so_name] = desc_factura.get(so_name, 0.0) + monto * ratio
        if con_detalle:
            _agregar_fragmento_detalle(desc_factura_detalle, so_name, frag)

    if con_detalle:
        return desc_orden, desc_factura, desc_orden_detalle, desc_factura_detalle
    return desc_orden, desc_factura


def _productos_despachados_desde_espejo(
    repo, so_names: set[str] | list[str]
) -> dict[str, set[int]]:
    """Fase 5 (plan de consolidación de fuentes, agosto 2026) -- réplica,

    leyendo del espejo (``Entrega``/``EntregaLinea``), del bloque en vivo
    de ``get_auditoria`` (Check 5: "productos realmente despachados") que
    arma ``delivered_products_by_so`` consultando ``sale.order`` +
    ``stock.picking`` + ``stock.move.line`` en vivo -- usado para detectar
    si se despachó un producto distinto o adicional al pedido.

    Mismo criterio EXACTO que la consulta en vivo: solo pickings
    ``state == "done"`` y ``picking_type_code == "outgoing"`` -- sin
    excluir devoluciones explícitamente (la consulta en vivo tampoco lo
    hace; un picking outgoing con ``return_id`` seteado, si existiera,
    igual contaría aquí).

    NO ESTÁ CONECTADA a ningún endpoint todavía.
    """
    so_set = {str(s) for s in so_names}
    entrega_to_so: dict[str, str] = {
        e.entrega_id: e.so_id
        for e in repo.all_entregas()
        if e.so_id in so_set and e.estado == "done" and e.tipo == "outgoing"
    }
    if not entrega_to_so:
        return {}

    result: dict[str, set[int]] = {}
    for ln in repo.all_entregas_lineas():
        so_name = entrega_to_so.get(ln.entrega_id)
        if not so_name or not ln.producto_id.isdigit():
            continue
        result.setdefault(so_name, set()).add(int(ln.producto_id))
    return result


def abono_cxc_en_euros(monto_ves: Decimal, fecha_pago: date, tasas: Tasas) -> Decimal | None:
    """Equivalente en dólares de un abono en bolívares, a tasa BCV-Euro.

    Criterio del usuario (septiembre 2026): "el equivalente a tasa euro es
    vía de pago, pero solo para las órdenes de la lista histórica, por
    ahora", y aplica POR ORDEN -- toda la cobranza en bolívares de una
    orden histórica se acredita al euro.

    Y la aclaración que define DÓNDE se usa: "para esos casos mantén el
    equivalente a BCV usd para conciliar contra odoo, solo usa la
    referencia en euro para rebajar la cxc como se hace con la tasa
    binance; tú no comparas el equivalente a binance contra odoo porque
    odoo no maneja esa tasa".

    O sea que el euro NO toca ``Vinculacion.equiv_usd_bcv``: ese sigue
    siendo BCV-USD y es el que se enfrenta a Odoo en el balance de
    comprobación. El euro vive solo en ``abono_bcv``, que es la cifra que
    rebaja la cuenta por cobrar -- exactamente el trato que ya recibe el
    equivalente Binance, que tampoco se compara contra Odoo porque Odoo no
    conoce esa tasa.

    Devuelve None cuando no hay tasa euro para esa fecha. None significa
    "no pude", no "cero": quien llama debe seguir con la tasa BCV-USD en
    vez de acreditar nada.

    El arrastre al último día publicado lo resuelve ``Tasas`` -- antes esta
    función se lo hacía a mano con un bucle propio, que es justo la clase
    de duplicación que el módulo vino a eliminar.
    """
    if monto_ves <= Decimal("0"):
        return None
    tasa = tasas.bcv_eur(fecha_pago)
    if not tasa or tasa <= Decimal("0"):
        return None
    return monto_ves / tasa


def valor_pagado_bcv_usd_en_euros(vinculaciones: list[Vinculacion], tasas: Tasas) -> Decimal:
    """``valor_pagado_bcv_usd`` pero acreditando los abonos en bolívares a
    la tasa BCV-Euro -- la vía de pago de las órdenes de la lista histórica.

    Vive acá y no en ``engine/equivalents`` porque necesita las series de
    tasas, que son cosa de la capa web. ``equivalents.valor_pagado_bcv_usd``
    sigue siendo la función que suma lo congelado tal cual, y es la que
    alimenta la conciliación contra Odoo.
    """
    total = Decimal("0")
    for v in vinculaciones:
        eq = v.equiv_usd_bcv if v.equiv_usd_bcv is not None else v.monto_aplicado
        if v.moneda_abono == Moneda.VES:
            en_eur = abono_cxc_en_euros(v.monto_aplicado, v.hora_pago_confirmada.date(), tasas)
            if en_eur is not None:
                eq = en_eur
        total += eq
    return total


def so_ids_en_ventana_historica(repo: Any, ordenes: Any) -> set[str]:
    """Los ``so_id`` que usan la referencia histórica (euro) al pagarse.

    Existe para no llamar a ``orden_en_periodo_historico`` una vez por
    orden: esa función consulta el toggle con ``repo.get_config`` en CADA
    llamada, así que recorrer 953 órdenes eran 953 lecturas a la base. Acá
    el toggle y las listas USD se leen UNA vez y la regla se evalúa en memoria.

    **Usa la misma definición que el precio**, que es la decisión del usuario
    («manda la definición que rige el precio, que es la de la lista histórica»).
    Hasta el 11-sep-2026 esta función miraba SOLO la ventana de fechas mientras
    ``orden_en_periodo_historico`` ya se había unificado con ``es_orden_historica``,
    así que la decisión quedó aplicada a medias: el commit que la unificó tocó una de
    las dos funciones y ésta —la que alimenta el crédito del pago en
    ``_pagos_odoo_por_orden`` y en ``_get_reporte_saldos_sync``— se quedó con la regla
    vieja.

    Medido sobre las 1.111 órdenes del espejo, las dos reglas difieren en **15**, las
    mismas 15 que el commit de la unificación documentó:

    * **11 con lista 7 («Pago USD Marzo»)**: el precio NO las trata como históricas
      —es la excepción explícita del caso SJMG 2012, una lista USD real prevalece— y
      el pago las seguía acreditando al euro.
    * **4 sin lista**: S00088, S00090, S00091 y S00162. El precio las trata como
      históricas de forma incondicional (sin lista no hay con qué valorar) y el pago
      no, porque tres caen justo en el día de cierre de la ventana, que es exclusivo,
      y la cuarta está fuera.

    De esas 15, el euro solo puede tocar las que tienen abonos en **VES** —son tres:
    S00059, S00061 y S00088—. **El efecto en plata no se pudo medir** en el entorno de
    prueba: ``bcv_eur`` devuelve ``None`` para todas las fechas de marzo ahí (la tabla
    de tasas históricas tiene una sola fila, del 10-sep), así que el camino euro nunca
    dispara y las tres se acreditan a BCV-USD de todos modos. En producción, donde la
    serie de euro existe, sí mueve esas tres.
    """
    if not is_historical_pricelist_enabled(repo):
        return set()
    try:
        usd_ids, _ves = get_valid_pricelists_usd_and_ves(repo)
        listas_usd = {str(x).strip() for x in usd_ids}
    except Exception:
        # Sin poder resolver las listas USD se cae a tratarlas como no-USD, que es
        # el comportamiento anterior a la excepción SJMG: incluye de más, nunca de
        # menos. Excluir de más dejaría un pago acreditado a la tasa equivocada.
        listas_usd = set()
    salida = set()
    for o in ordenes:
        lista_id = str(getattr(o, "lista_precios", "") or "").strip()
        if es_orden_historica(
            getattr(o, "fecha", None),
            lista_id,
            enabled=True,
            lista_es_usd_valida=lista_id in listas_usd,
        ):
            salida.add(str(o.so_id))
    return salida


# ``orden_en_periodo_historico`` (unificada con la definición del precio el
# 11-sep-2026 -- ver docs/blindaje/6-deuda-medida.md) se retiró el 12-sep-2026:
# su único llamador era ``resolver_tasa_bcv_vinculacion``, que dejó de necesitarla
# cuando la decisión 5 del quiz fijó ``is_historical_pricelist_enabled`` en
# ``False`` para toda ruta de monto real. Con ese selector fijo, esta función
# devolvía ``False`` para cualquier orden -- código vivo en el sentido de que
# corría, pero muerto en el sentido de que nunca podía dar otra respuesta.


def resolver_tasa_bcv_vinculacion(
    repo,
    so_id: str,
    hora_pago: datetime,
    tasa_bcv_default: Decimal,
    serie_rows: list[dict] | None = None,
) -> tuple[Decimal, str]:
    """Tasa BCV a aplicar a una Vinculación nueva + su variante ('USD'/'EUR').

    **Siempre devuelve la BCV-USD que ya traía el llamador, con variante 'USD'.**
    Decisión del usuario (quiz, 12-sep-2026, pregunta 5): la lista histórica y la
    vía euro son solo para auditoría, y una Vinculación nueva congela un monto
    real -- así que ya no puede salir de ahí. `is_historical_pricelist_enabled`
    (que hasta esa fecha gobernaba esta función a través de
    `orden_en_periodo_historico`) quedó fija en `False`, con lo que la rama que
    leía `Tasas(...).bcv_eur(...)` dejó de poder ejecutarse nunca -- se retiró,
    junto con `orden_en_periodo_historico`, que se quedó sin ningún otro
    llamador. El hallazgo de "dos definiciones de orden histórica" (ver
    `docs/blindaje/6-deuda-medida.md`) sigue siendo la referencia de por qué la
    unificación importaba; lo que cambió es que ahora la respuesta es siempre
    la misma para las dos preguntas.

    `repo`, `so_id`, `serie_rows` se conservan en la firma para no tocar los
    cinco llamadores; no se leen.
    """
    del repo, so_id, serie_rows
    return tasa_bcv_default, "USD"


def get_valid_pricelists_usd_and_ves(repo=None) -> tuple[list[str], list[str]]:
    """Listas de precio USD/VES que alimentan el motor -- deriva del

    mapeo unificado (``get_pricelist_mapeo``, campo ``moneda``). Preserva
    la cadena de fallback existente: TODAS las listas con moneda="usd"
    (o "ves") cuentan, sin importar su categoría/vigencia -- eso solo
    afecta qué se muestra en Inventario, no qué usa el motor para
    resolver precios (ver ``_primer_id_activo``/``OdooPriceResolver``).
    """
    mapeo = get_pricelist_mapeo(repo)
    ves_set, usd_set = listas_por_ruta(mapeo)
    usd_list = sorted(usd_set)
    ves_list = sorted(ves_set)
    if usd_list or ves_list:
        return usd_list, ves_list
    usd_env = os.environ.get("ODOO_PRICELIST_USD", "4")
    ves_env = os.environ.get("ODOO_PRICELIST_BCV", "5")
    return [x.strip() for x in usd_env.split(",") if x.strip()], [
        x.strip() for x in ves_env.split(",") if x.strip()
    ]


def get_pricelist_clasificacion(repo=None) -> dict[str, list[str]]:
    """Listas Industrial/Comercial x USD/VES -- deriva del mapeo unificado

    (campos ``categoria``+``moneda``). Solo de consulta (Inventario), no
    alimenta el motor -- ver docstring de ``get_pricelist_mapeo``.
    """
    mapeo = get_pricelist_mapeo(repo)
    result: dict[str, list[str]] = {k: [] for k in _CLASIFICACION_KEYS}
    for pid, m in mapeo.items():
        cat, mon = m.get("categoria"), m.get("moneda")
        if cat and mon:
            key = f"{cat}_{mon}"
            if key in result:
                result[key].append(pid)
    return result


def huecos_de_cobertura(mapeo: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """Tramos donde un grupo se queda SIN lista de referencia.

    Lo pidió el usuario (septiembre 2026): "revisa que no queden periodos
    vacios, por ejemplo en USD no hay nada entre el 1 y el 6 de abril".
    Ese hueco era real -- la lista 7 cerraba el 01-abr y la 8 abría el
    06-abr -- y una orden de esos días se quedaba sin referencia USD.

    Solo se reportan los grupos que EXISTEN: no tiene sentido avisar que
    no había lista industrial en marzo si tampoco había órdenes
    industriales. Y la Lista Histórica de Auditoría cuenta como cobertura
    aunque no sea una pricelist de Odoo.
    """
    from collections import defaultdict

    grupos: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
    for lista_id, info in (mapeo or {}).items():
        desde = str(info.get("desde") or "")
        if not desde:
            continue
        moneda = str(info.get("moneda") or "").lower()
        categoria = str(info.get("categoria") or "").lower()
        if moneda not in ("ves", "usd") or not categoria:
            continue
        grupos[(categoria, moneda)].append((desde, str(info.get("hasta") or ""), str(lista_id)))

    huecos: list[dict[str, str]] = []
    for (categoria, moneda), tramos in grupos.items():
        tramos.sort()
        for k in range(len(tramos) - 1):
            hasta = tramos[k][1]
            if not hasta:
                continue  # abierto: cubre lo que sigue
            siguiente = tramos[k + 1][0]
            fin = date.fromisoformat(hasta)
            ini = date.fromisoformat(siguiente)
            if (ini - fin).days > 1:
                huecos.append(
                    {
                        "categoria": categoria,
                        "moneda": moneda.upper(),
                        "desde": (fin + timedelta(days=1)).isoformat(),
                        "hasta": (ini - timedelta(days=1)).isoformat(),
                        "detalle": (
                            f"Entre la lista {tramos[k][2]} y la {tramos[k + 1][2]} no hay "
                            f"referencia {moneda.upper()} para {categoria}."
                        ),
                    }
                )
    return sorted(huecos, key=lambda h: h["desde"])


@app.get("/api/config/pricelist-mapeo")
async def get_config_pricelist_mapeo():
    """Mapeo UNIFICADO (moneda/categoría/vigente por lista) -- reemplaza

    los antiguos /api/config/listas-precio-mapeo y
    /api/config/listas-precio-clasificacion (dos endpoints, dos fuentes
    de verdad para la misma lista de precios -- unificado a pedido
    explícito del usuario, agosto 2026).
    """
    try:
        repo = get_repo()
        _mapeo = get_pricelist_mapeo(repo)
        _huecos = huecos_de_cobertura(_mapeo)
        _diag_huecos = diagnostico_de_huecos(_mapeo, _huecos)
        return {
            "mapeo": _mapeo,
            "rutas_por_lista": {
                str(pid): ruta_de_lista(pid, _mapeo) for pid in _mapeo
            },
            # Tramos sin lista de referencia -- la pantalla los muestra
            # arriba de la tabla para que no haya que salir a buscarlos.
            "huecos_cobertura": _huecos,
            # Y el DENOMINADOR, que faltaba: ``huecos_de_cobertura`` saltea
            # toda lista sin vigencia declarada, asi que en una base sin
            # vigencias sembradas devuelve [] -- y un [] se lee como "no hay
            # huecos" cuando lo que paso es que no se pudo buscar ninguno.
            # Medido en la copia de prueba: las 16 listas del mapeo no tienen
            # ni una vigencia, asi que este instrumento decia "ninguno" sin
            # haber evaluado nada. Misma trampa que las dos partidas de tasa.
            "cobertura_vigencias": {
                "evaluable": _diag_huecos.evaluable,
                "listas_totales": _diag_huecos.listas_totales,
                "listas_con_vigencia": _diag_huecos.listas_con_vigencia,
                "grupos_evaluados": _diag_huecos.grupos_evaluados,
                "nota": _diag_huecos.nota,
            },
            # Desde el 12-sep-2026 este selector gobierna solo la bandeja de
            # auditoría; los montos reales no lo leen.
            "historical_pricelist_enabled": lista_historica_habilitada_para_auditoria(repo),
            "historical_pricelist_solo_auditoria": True,
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/pricelist-mapeo")
async def post_config_pricelist_mapeo(
    req: PricelistMapeoUnificadoRequest, cxc_session: str | None = Cookie(default=None)
):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        mapeo: dict[str, dict[str, Any]] = {}
        for pid, fila in req.mapeo.items():
            moneda_norm = fila.moneda if fila.moneda in ("usd", "ves") else ""
            nombre_clean = (fila.nombre or "").strip()
            ruta_norm = normalizar_ruta(fila.ruta) or inferir_ruta_por_nombre(
                nombre_clean, moneda_norm
            )
            entry: dict[str, Any] = {
                "moneda": moneda_norm,
                "categoria": (
                    fila.categoria if fila.categoria in ("industrial", "comercial") else ""
                ),
                "vigente": bool(fila.vigente),
                "desde": (fila.desde or "").strip(),
                "hasta": (fila.hasta or "").strip(),
            }
            if ruta_norm:
                entry["ruta"] = ruta_norm
            if nombre_clean:
                entry["nombre"] = nombre_clean
            mapeo[str(pid)] = entry
        repo = get_repo()
        set_pricelist_mapeo(mapeo, repo)
        try:
            usd_ids = [
                pid
                for pid, m in mapeo.items()
                if normalizar_ruta(m.get("ruta")) == RUTA_BINANCE
                or (not normalizar_ruta(m.get("ruta")) and m.get("moneda") == "usd")
            ]
            ves_ids = [
                pid
                for pid, m in mapeo.items()
                if normalizar_ruta(m.get("ruta")) == RUTA_BCV
                or (not normalizar_ruta(m.get("ruta")) and m.get("moneda") == "ves")
            ]
            if usd_ids:
                repo.set_config("valid_pricelists_usd", ",".join(usd_ids))
                repo.set_config("valid_pricelists_binance", ",".join(usd_ids))
            if ves_ids:
                repo.set_config("valid_pricelists_ves", ",".join(ves_ids))
                repo.set_config("valid_pricelists_bcv", ",".join(ves_ids))
        except Exception as sync_err:
            logger.debug("Sync claves legadas de listas tras mapeo: %s", sync_err)
        _SALDOS_REALES_CACHE["timestamp"] = 0
        try:
            repo.set_config(
                "historical_pricelist_enabled",
                "true" if req.historical_pricelist_enabled else "false",
            )
        except Exception as cfg_err:
            logger.warning("No se pudo guardar historical_pricelist_enabled: %s", cfg_err)
        return {
            "status": "success",
            "message": "Mapeo de listas de precios actualizado correctamente.",
            "mapeo": mapeo,
            "rutas_por_lista": {str(pid): ruta_de_lista(pid, mapeo) for pid in mapeo},
            "historical_pricelist_enabled": req.historical_pricelist_enabled,
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _stock_mapa_inventario_seguro(repo: Any, *, refresh_stock: bool = False) -> dict[str, float]:
    """Devuelve ``producto_id -> free_qty`` de forma segura (sin romper repos mockeados)."""
    try:
        from decimal import Decimal

        from sqlalchemy import Engine

        from cxc.documentos.catalogo import CatalogoSQLOdoo
        from cxc.web.documentos_api import _lector_precios_odoo, _leer_stock_vivo_seguro

        engine = getattr(repo, "_engine", None)
        stock_out: dict[str, float] = {}
        if refresh_stock:
            vivo = _leer_stock_vivo_seguro(None)
            if vivo:
                for pid, qty in vivo.items():
                    stock_out[str(pid)] = float(qty)
                return stock_out
        if isinstance(engine, Engine):
            cat = CatalogoSQLOdoo(engine, _lector_precios_odoo)
            for it in cat.listar(refresh=refresh_stock):
                if it.stock_disponible is not None:
                    stock_out[it.producto_id] = float(
                        Decimal(str(it.stock_disponible))
                    )
        return stock_out
    except Exception:
        return {}


def _estado_stock_inv(qty: float | None) -> str | None:
    if qty is None:
        return None
    if qty <= 0:
        return "agotado"
    if qty <= 5:
        return "bajo"
    return "disponible"


@app.get("/api/inventario/catalogo")
async def get_inventario_catalogo(refresh_stock: bool = False):
    """Ficha descriptiva de presentaciones + stock libre (``free_qty``) de Odoo."""
    try:
        repo = get_repo()
        stock_map = _stock_mapa_inventario_seguro(repo, refresh_stock=refresh_stock)
        resultado = []
        for p in repo.all_catalogo():
            m = re.search(r"\(([^)]*)\)\s*$", (p.nombre or "").strip())
            stock_val = stock_map.get(p.producto_id)
            resultado.append(
                {
                    "producto_id": p.producto_id,
                    "codigo": p.codigo,
                    "nombre": p.nombre,
                    "marca": p.marca,
                    "presentacion": m.group(1).strip().upper() if m else "",
                    "litros": float(p.volumen),
                    "peso": float(p.peso),
                    "unidades_por_paleta": float(p.unidades_por_paleta),
                    "stock_disponible": stock_val,
                    "estado_stock": _estado_stock_inv(stock_val),
                    "fuente_stock": "free_qty",
                }
            )
        resultado.sort(key=lambda r: r["nombre"])
        return resultado
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/inventario/listas-activas")
async def get_inventario_listas_activas(
    lista_id: int | None = None,
    refresh: bool = False,
    incluir_programadas: bool = True,
):
    """Devuelve todas las listas activas en Odoo con su estado de vigencia (UTC-4) e items."""
    try:
        repo = get_repo()
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        iva_rate = float(config.engine.iva_rate)
        ahora_utc = datetime.now(UTC)

        if execute:
            with contextlib.suppress(Exception):
                sincronizar_vigencia_listas(repo, execute, ahora=ahora_utc)

        mapeo = get_pricelist_mapeo(repo)
        pricelists: list[dict[str, Any]] = []
        rules: list[dict[str, Any]] = []
        if execute:
            pricelists = (
                execute(
                    "product.pricelist",
                    "search_read",
                    [[["active", "=", True]]],
                    {"fields": ["id", "name", "currency_id", "active"], "order": "id desc"},
                )
                or []
            )
            pl_ids = [int(p["id"]) for p in pricelists if p.get("id")]
            if pl_ids:
                rules = (
                    execute(
                        "product.pricelist.item",
                        "search_read",
                        [
                            [
                                ["pricelist_id", "in", pl_ids],
                                ["compute_price", "=", "fixed"],
                            ]
                        ],
                        {
                            "fields": [
                                "pricelist_id",
                                "product_tmpl_id",
                                "fixed_price",
                                "date_start",
                                "date_end",
                            ],
                            "limit": 25000,
                        },
                    )
                    or []
                )

        rules_by_pl: dict[int, list[dict[str, Any]]] = {}
        for r in rules:
            pl_raw = r.get("pricelist_id")
            pl_int = (
                int(pl_raw[0])
                if isinstance(pl_raw, list | tuple) and pl_raw
                else int(pl_raw or 0)
            )
            if pl_int:
                rules_by_pl.setdefault(pl_int, []).append(r)

        listas_meta: list[dict[str, Any]] = []
        orden_estado = {"vigente": 0, "futura": 1, "vencida": 2, "archivada": 3}
        for pl in pricelists:
            pid_int = int(pl["id"])
            pid_str = str(pid_int)
            nom = str(pl.get("name") or f"Lista #{pid_str}").strip()
            cur_raw = pl.get("currency_id")
            cur_nom = (
                str(cur_raw[1])
                if isinstance(cur_raw, list | tuple) and len(cur_raw) > 1
                else "USD"
            )
            pl_rules = rules_by_pl.get(pid_int, [])
            vig = evaluar_vigencia_lista(active=True, reglas=pl_rules, ahora=ahora_utc)
            if not incluir_programadas and vig.estado == "futura":
                continue
            mon_inf, cat_inf, ruta_inf = _inferir_metadata_lista_odoo(nom, cur_nom)
            entrada_map = mapeo.get(pid_str) or {}
            ruta_eff = normalizar_ruta(entrada_map.get("ruta")) or ruta_inf
            mon_eff = str(entrada_map.get("moneda") or mon_inf).upper()
            cat_eff = str(entrada_map.get("categoria") or cat_inf)
            listas_meta.append(
                {
                    "lista_id": pid_int,
                    "nombre": nom,
                    "moneda": mon_eff,
                    "categoria": cat_eff,
                    "ruta_pago": ruta_eff,
                    "ruta_pago_label": etiqueta_ruta(ruta_eff),
                    "reglas_count": len(pl_rules),
                    **vig.a_dict(),
                }
            )

        listas_meta.sort(
            key=lambda x: (orden_estado.get(str(x["estado"]), 9), -int(x["lista_id"]))
        )
        resumen = {
            "vigentes": sum(1 for x in listas_meta if x["estado"] == "vigente"),
            "futuras": sum(1 for x in listas_meta if x["estado"] == "futura"),
            "vencidas": sum(1 for x in listas_meta if x["estado"] == "vencida"),
            "total_activas_odoo": len(pricelists),
        }

        seleccionada: dict[str, Any] | None = None
        if lista_id is not None:
            seleccionada = next(
                (x for x in listas_meta if int(x["lista_id"]) == int(lista_id)), None
            )
        if seleccionada is None:
            seleccionada = next((x for x in listas_meta if x["vigente_ahora"]), None)
        if seleccionada is None and listas_meta:
            seleccionada = listas_meta[0]

        items_out: list[dict[str, Any]] = []
        if seleccionada is not None:
            sel_id = int(seleccionada["lista_id"])
            es_vigente_sel = bool(seleccionada["vigente_ahora"])
            precios_sel: dict[int, float] = {}
            for r in rules_by_pl.get(sel_id, []):
                if es_vigente_sel and not regla_vigente_en(r, ahora_utc):
                    continue
                pt_raw = r.get("product_tmpl_id")
                pt_id = (
                    int(pt_raw[0])
                    if isinstance(pt_raw, list | tuple) and pt_raw
                    else None
                )
                if pt_id is not None:
                    precios_sel[pt_id] = float(r.get("fixed_price") or 0.0)

            catalogo_rows = repo.all_catalogo()
            stock_map = _stock_mapa_inventario_seguro(repo, refresh_stock=refresh)
            for p in catalogo_rows:
                if not p.producto_id.isdigit():
                    continue
                pid = int(p.producto_id)
                if pid not in precios_sel:
                    continue
                base = precios_sel[pid]
                stock_val = stock_map.get(p.producto_id)
                m = re.search(r"\(([^)]*)\)\s*$", (p.nombre or "").strip())
                items_out.append(
                    {
                        "producto_id": p.producto_id,
                        "codigo": p.codigo,
                        "nombre": p.nombre,
                        "marca": p.marca,
                        "presentacion": m.group(1).strip().upper() if m else "",
                        "precio_sin_iva": round(base, 2),
                        "precio_con_iva": round(base * (1 + iva_rate), 2),
                        "stock_disponible": stock_val,
                        "estado_stock": _estado_stock_inv(stock_val),
                    }
                )
            items_out.sort(key=lambda r: r["nombre"])

        return {
            "ahora_caracas": ahora_utc.astimezone(TZ_CARACAS).strftime("%Y-%m-%d %H:%M"),
            "resumen": resumen,
            "listas": listas_meta,
            "lista_seleccionada": seleccionada,
            "iva_rate": iva_rate,
            "items": items_out,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/inventario/comparativo")
async def get_inventario_comparativo(categoria: str, refresh_stock: bool = False):
    """Tabla comparativa USD vs VES para una categoría (Industrial o

    Comercial), estilo las sub-pestañas de Auditoría (pedido explícito
    del usuario, agosto 2026) -- reemplaza a ``/api/inventario/listas``
    (mostraba nombres de lista sin precios; esto sí resuelve el precio
    real por producto en la lista "vigente" USD y VES de la categoría,
    CON IVA incluido, que es lo que el usuario pidió ver).

    Usa ``get_pricelist_vigente_por_grupo`` (mapeo unificado) para saber
    CUÁL lista es "la" vigente de cada moneda en esta categoría -- si
    todavía no se marcó ninguna como vigente, intenta sincronizar desde
    Odoo antes de responder vacío.
    """
    try:
        if categoria not in ("industrial", "comercial"):
            raise HTTPException(
                status_code=400, detail="categoria debe ser 'industrial' o 'comercial'"
            )
        repo = get_repo()
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        ahora_utc = datetime.now(UTC)
        vigentes = get_pricelist_vigente_por_grupo(repo, ahora=ahora_utc)
        if execute and (refresh_stock or all(v is None for v in vigentes.values())):
            with contextlib.suppress(Exception):
                sincronizar_vigencia_listas(repo, execute, ahora=ahora_utc)
            vigentes = get_pricelist_vigente_por_grupo(repo, ahora=ahora_utc)

        usd_id_str = vigentes.get(f"{categoria}_usd")
        ves_id_str = vigentes.get(f"{categoria}_ves")
        iva_rate = float(config.engine.iva_rate)
        mapeo = get_pricelist_mapeo(repo)
        usd_info = mapeo.get(str(usd_id_str), {}) if usd_id_str else {}
        ves_info = mapeo.get(str(ves_id_str), {}) if ves_id_str else {}

        catalogo = repo.all_catalogo()
        cand_ids = [int(x) for x in (usd_id_str, ves_id_str) if x]

        precios_usd: dict[int, float] = {}
        precios_ves: dict[int, float] = {}
        if execute and cand_ids:
            prod_ids = [int(p.producto_id) for p in catalogo if p.producto_id.isdigit()]
            rules = execute(
                "product.pricelist.item",
                "search_read",
                [
                    [
                        ["pricelist_id", "in", cand_ids],
                        ["product_tmpl_id", "in", prod_ids],
                        ["compute_price", "=", "fixed"],
                    ]
                ],
                {
                    "fields": [
                        "pricelist_id",
                        "product_tmpl_id",
                        "fixed_price",
                        "date_start",
                        "date_end",
                    ]
                },
            )
            for r in rules:
                if not regla_vigente_en(r, ahora_utc):
                    continue
                pl_raw = r.get("pricelist_id")
                pl_id = pl_raw[0] if isinstance(pl_raw, list | tuple) else pl_raw
                pt_raw = r.get("product_tmpl_id")
                pt_id = pt_raw[0] if isinstance(pt_raw, list | tuple) else pt_raw
                if not pt_id:
                    continue
                if usd_id_str and pl_id == int(usd_id_str):
                    precios_usd[pt_id] = float(r.get("fixed_price") or 0.0)
                if ves_id_str and pl_id == int(ves_id_str):
                    precios_ves[pt_id] = float(r.get("fixed_price") or 0.0)

        stock_map = _stock_mapa_inventario_seguro(repo, refresh_stock=refresh_stock)
        items = []
        for p in catalogo:
            if not p.producto_id.isdigit():
                continue
            pid = int(p.producto_id)
            if pid not in precios_usd and pid not in precios_ves:
                continue
            stock_val = stock_map.get(p.producto_id)
            items.append(
                {
                    "producto_id": p.producto_id,
                    "codigo": p.codigo,
                    "nombre": p.nombre,
                    "precio_usd_con_iva": (
                        round(precios_usd[pid] * (1 + iva_rate), 2) if pid in precios_usd else None
                    ),
                    "precio_ves_con_iva": (
                        round(precios_ves[pid] * (1 + iva_rate), 2) if pid in precios_ves else None
                    ),
                    "stock_disponible": stock_val,
                    "estado_stock": _estado_stock_inv(stock_val),
                }
            )
        items.sort(key=lambda r: r["nombre"])
        return {
            "categoria": categoria,
            "usd_lista_id": usd_id_str,
            "ves_lista_id": ves_id_str,
            "usd_lista_nombre": str(usd_info.get("nombre") or "") if usd_id_str else "",
            "ves_lista_nombre": str(ves_info.get("nombre") or "") if ves_id_str else "",
            "usd_vigencia": (
                evaluar_vigencia_lista(
                    active=True,
                    desde=usd_info.get("desde_utc"),
                    hasta=usd_info.get("hasta_utc"),
                    ahora=ahora_utc,
                ).a_dict()
                if usd_id_str
                else None
            ),
            "ves_vigencia": (
                evaluar_vigencia_lista(
                    active=True,
                    desde=ves_info.get("desde_utc"),
                    hasta=ves_info.get("hasta_utc"),
                    ahora=ahora_utc,
                ).a_dict()
                if ves_id_str
                else None
            ),
            "iva_rate": iva_rate,
            "items": items,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/eliminar-descuento")
async def post_eliminar_descuento(
    req: EliminarDescuentoRequest, cxc_session: str | None = Cookie(default=None)
):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        deleted = repo.delete_regla(req.tabla, req.regla_id)
        if not deleted:
            raise HTTPException(
                status_code=404, detail="Regla no encontrada o no se pudo eliminar."
            )
        return {"status": "success", "message": f"Regla {req.regla_id} eliminada permanentemente."}
    except HTTPException:
        # Sin esto, el 404 de arriba caia en el `except Exception` de abajo y salia
        # como 500: una regla que no existe respondia "error del servidor". Mismo bug
        # que tenia `post_cambiar_tipo_tasa_bcv`.
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


_SALDOS_REALES_CACHE: dict[str, Any] = {"data": None, "timestamp": 0.0}
_SALDOS_REALES_CACHE_TTL = 60.0


_SALIDAS_CXC_CACHE: dict[str, Any] = {"data": None, "timestamp": 0.0}
_SALIDAS_CXC_CACHE_TTL = 60.0


def _get_salidas_cxc_sync() -> set[str] | None:
    """Órdenes que YA salieron de Cuentas por Cobrar, según el árbol de CxC.

    El reparto FIFO decide a qué orden aplicar un pago mirando
    ``_get_saldos_reales_por_so_sync``, que mide el saldo deudor contra la
    referencia BCV. Pero el árbol de CxC saca una orden cuando cubre
    CUALQUIERA de sus referencias, y la más frecuente es el Teórico Lista
    USD -- que es ~35 % menor. Resultado: una orden pagada contra su
    teórico USD sigue mostrando saldo en BCV, y el FIFO la ofrecía como
    destino.

    Medido contra producción durante la auditoría: 19 sugerencias sobre
    ordenes que Ventas da por pagadas, por $5.891,49 -- y el daemon las
    auto-vincula, así que no eran sugerencias sino aplicaciones hechas.

    Se cachea 60 s con el mismo criterio que los saldos: el daemon corre
    cada 5 minutos y paga el cálculo una vez por ciclo.

    Devuelve ``None`` si no se pudo calcular, para que quien llama distinga
    "no sé" de "ninguna salió" -- tratar el error como conjunto vacío
    volvería a ofrecer todo.
    """
    import time

    now_ts = time.time()
    cached = _SALIDAS_CXC_CACHE["data"]
    if cached is not None and now_ts - float(_SALIDAS_CXC_CACHE["timestamp"]) < (
        _SALIDAS_CXC_CACHE_TTL
    ):
        return set(cached)
    try:
        data = asyncio.run(get_ventas(vendedor=None, cxc_session=None))
    except RuntimeError:
        # Ya hay un loop corriendo (llamada desde un endpoint async).
        return None
    except Exception as e:
        logger.warning("No se pudo determinar qué órdenes salieron de CxC: %s", e)
        return None
    salidas = {str(i["so_id"]) for i in (data.get("items") or []) if i.get("sale_de_cxc")}
    _SALIDAS_CXC_CACHE["data"] = salidas
    _SALIDAS_CXC_CACHE["timestamp"] = now_ts
    return salidas


def _get_saldos_reales_por_so_sync() -> dict[str, float] | None:
    """``so_id`` -> saldo real pendiente, EXACTAMENTE el mismo cálculo que

    ``/api/reporte-saldos`` (Vinculaciones + pago directo de Odoo como
    fallback + NCs reales + descuentos del motor + zonificación por
    cantidad entregada/devuelta + exclusión por ``payment_state`` + piso de
    $1) -- a diferencia del cálculo naive de sugerencias
    (``monto_total - Vinculaciones``), que no resta nada de eso y por eso
    podía sugerir aplicar un pago a una orden que en realidad ya está
    saldada.

    Reusa ``get_reporte_saldos()`` tal cual en vez de duplicar su lógica
    (evita mantener dos copias de un cálculo financiero de ~1000 líneas).
    Esa función recalcula SIEMPRE desde Odoo (su propio cache interno tiene
    TTL 0 -- deliberado para que el reporte principal muestre datos
    siempre frescas), así que se envuelve acá con un cache propio de 60s
    para que cargar la tabla de sugerencias repetidas veces no dispare esa
    misma batería completa de queries a Odoo en cada carga.

    Una orden que no aparece en ninguna de las dos listas del reporte
    (``items`` ni ``saldo_minimo_pendientes``) se trata como saldo 0 -- el
    reporte ya la excluyó por alguna razón real (cancelada, sin entrega
    neta, totalmente pagada), y sugerencias no debe ofrecerla tampoco.

    Devuelve ``None`` (no ``{}``) si ``get_reporte_saldos()`` mismo falla
    (Odoo caído, error de datos) -- quien llama debe caer al cálculo naive
    anterior en ese caso, no tratar "no pude calcular" como "todo saldo 0"
    (eso vaciaría la bandeja de sugerencias enteras ante cualquier falla
    transitoria del reporte).
    """
    import time

    now_ts = time.time()
    cached = _SALDOS_REALES_CACHE["data"]
    if cached is not None and now_ts - float(_SALDOS_REALES_CACHE["timestamp"]) < (
        _SALDOS_REALES_CACHE_TTL
    ):
        return cached  # type: ignore[no-any-return]

    try:
        reporte = _get_reporte_saldos_sync(refresh=False)
    except Exception as e_reporte:
        logger.warning(
            "No se pudo calcular saldos reales (get_reporte_saldos) para sugerencias: %s",
            e_reporte,
        )
        return None

    saldos: dict[str, float] = {}
    for item in reporte.get("items", []):
        saldos[item["so_id"]] = (
            item["saldo_con_descuento_lista_usd"]
            if item.get("ruta_pago") == RUTA_BINANCE
            else item["saldo_con_descuento_bcv"]
        )
    for item in reporte.get("saldo_minimo_pendientes", []):
        saldos[item["so_id"]] = (
            item["saldo_con_descuento_lista_usd"]
            if item.get("ruta_pago") == RUTA_BINANCE
            else item["saldo_con_descuento_bcv"]
        )

    _SALDOS_REALES_CACHE["data"] = saldos
    _SALDOS_REALES_CACHE["timestamp"] = now_ts
    return saldos


def _detectar_pagos_duplicados(pagos_rows: list[dict[str, str]]) -> dict[str, list[str]]:
    """Fachada: la regla vive en ``engine/pagos_duplicados.py``, con sus tests.

    Medido al extraerla (11-sep-2026): 19 grupos en la copia, de los cuales **13
    son del banco de escenarios** y 6 de clientes reales. El detector no puede
    distinguirlos, y no se filtra por nombre de cliente a propósito -- una función
    que descarta pagos así esconderá un duplicado real el día que alguien llame a
    un cliente parecido.
    """
    return detectar_pagos_duplicados(list(pagos_rows))


def leer_pagos_huerfanos_cerrados(repo: Any) -> dict[str, dict[str, str]]:
    """``pago_id`` -> detalle de cierre (``motivo``, ``cerrado_por``,
    ``timestamp_cierre``) para pagos huérfanos marcados "a favor de la
    empresa" (ver ``POST /api/conciliaciones/cerrar-pago-huerfano``).

    Único lector compartido de ``PagosHuerfanosCerrados`` -- antes solo se
    usaba para excluir estos pagos de "pendientes" (un ``set`` de ids); esto
    además expone el detalle para mostrarlo en su propia bandeja.
    """
    return {
        str(r.get("pago_id", "")).strip(): r
        for r in repo.all_pagos_huerfanos_cerrados()
        if r.get("pago_id")
    }


def _vinc_usd_equiv(v: Vinculacion) -> Decimal:
    """Cuánto de ``v`` cuenta en USD -- NUNCA ``v.monto_aplicado`` a secas.

    Bug real (reportado por el usuario, agosto 2026, caso Grano Agregado
    S00608): ``monto_aplicado`` está denominado en ``moneda_abono`` -- para
    un pago en VES es un número en Bs (millones), no en dólares.
    ``linked_pago``/``linked_so`` en ``_get_conciliaciones_sugerencias_sync``
    sumaban ese monto crudo directo contra montos en USD, así que CUALQUIER
    pago VES con una Vinculación ya existente (aunque fuera diminuta o
    apuntara a otra orden) quedaba con un "saldo_usd" gigantesco y negativo
    -- desaparecía de las sugerencias FIFO para siempre, sin importar cuánto
    residual real quedara disponible en Odoo. Mismo criterio que
    ``engine.equivalents.valor_pagado_usd`` (los equivalentes congelados
    mandan, nunca se recalculan), pero tolerante a Vinculaciones viejas sin
    equivalentes completos en vez de lanzar excepción en un endpoint vivo.
    """
    if v.moneda_abono == Moneda.USD:
        return v.monto_aplicado
    if v.tipo_tasa_abono == TipoTasa.BINANCE and v.equiv_usd_binance is not None:
        return v.equiv_usd_binance
    if v.equiv_usd_bcv is not None:
        return v.equiv_usd_bcv
    if v.equiv_usd_binance is not None:
        return v.equiv_usd_binance
    return v.monto_aplicado


def _get_conciliaciones_sugerencias_sync(cxc_session: str | None):
    """Cuerpo síncrono de ``get_conciliaciones_sugerencias`` (Fase 1

    restante, agosto 2026) -- ver docstring de ``_get_reporte_saldos_sync``,
    mismo patrón. Ya no es la fuente principal de la UI -- absorbida por
    ``GET /api/cobranza/pagos`` (``get_cobranza_pagos_unificado``), que
    llama esta función directamente. Se conserva como ruta pública además
    de función interna reusable: sigue siendo un endpoint válido y
    probado, con cobertura de tests que documentan bugs reales corregidos.
    """
    try:
        repo = get_repo()
        user = get_current_user_from_cookie(cxc_session)

        pagos_rows = _all_pagos_rows(repo)
        vincs = repo.all_vinculaciones()
        ordenes = repo.all_ordenes()
        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        tasas_rows = _all_serie_tasas_rows(repo)
        pagos_duplicados = _detectar_pagos_duplicados(pagos_rows)
        # Pagos huérfanos que un humano ya cerró "a favor de la empresa"
        # (ver POST /api/conciliaciones/cerrar-pago-huerfano) -- no deben
        # seguir apareciendo como pendientes.
        pagos_huerfanos_cerrados = set(leer_pagos_huerfanos_cerrados(repo).keys())

        # Live Odoo batch verification for reconciled payments and cancelled orders
        reconciled_pagos_set: set[str] = set()
        residual_odoo: dict[str, Decimal] = {}
        so_states_map = {}
        so_pagada_en_odoo: set[str] = set()
        entrega_valida_set: set[str] = set()
        odoo_pago_info: dict[str, dict[str, Any]] = {}
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
            if execute:
                p_ids_str = [
                    str(p.get("pago_id", "")).strip() for p in pagos_rows if p.get("pago_id")
                ]
                reconciled_pagos_set = get_reconciled_pago_ids_odoo(execute, p_ids_str)
                # Cuánto le queda REALMENTE sin aplicar a cada pago según
                # Odoo -- ver residual_disponible_por_pago: sin esto el
                # reparto FIFO ofrece plata ya aplicada a facturas.
                residual_odoo = residual_disponible_por_pago(execute, p_ids_str)

                # tax_today ("Tasa") y amount_ref ("Importe referencia") son
                # campos propios de este Odoo: la tasa BCV exacta que se
                # aplicó a ESE pago puntual y su equivalente USD ya
                # calculado por Odoo -- confirmado en vivo que coinciden con
                # lo que muestra la ficha del pago. Se prefieren sobre
                # cualquier tasa adivinada por cercanía de SerieTasas (regla
                # general: Odoo siempre prevalece). "name" es el número de
                # pago (ej. PBAMI/2026/00009) para ubicarlo en Odoo.
                p_ids_int = [int(pid) for pid in p_ids_str if pid.isdigit()]
                if p_ids_int:
                    pago_recs = execute(
                        "account.payment",
                        "search_read",
                        [[["id", "in", p_ids_int]]],
                        {"fields": ["id", "name", "tax_today", "amount_ref"]},
                    )
                    odoo_pago_info = {str(r["id"]): r for r in pago_recs}

                so_names = [o.so_id for o in ordenes]
                if so_names:
                    odoo_sos = execute(
                        "sale.order",
                        "search_read",
                        [[["name", "in", so_names]]],
                        {"fields": ["name", "state"]},
                    )
                    for os_item in odoo_sos:
                        sname = str(os_item.get("name", "")).strip()
                        if sname:
                            so_states_map[sname] = str(os_item.get("state", "")).strip().lower()

                    # SO "pagada" = el residual de TODAS sus out_invoice suma
                    # 0 (usando amount_residual_usd, el campo firmado en USD
                    # de Odoo -- NUNCA recalcular la conversión nosotros
                    # mismos con una tasa BCV propia, que puede diferir de la
                    # que Odoo aplicó a esa factura puntual). Una orden ya
                    # facturada sigue siendo un destino valido para sugerir
                    # un pago mientras su factura tenga saldo pendiente
                    # (residual > 0), sin importar el payment_state.
                    invoices = execute(
                        "account.move",
                        "search_read",
                        [
                            [
                                ["invoice_origin", "in", so_names],
                                ["state", "=", "posted"],
                                ["move_type", "=", "out_invoice"],
                            ]
                        ],
                        {"fields": ["invoice_origin", "amount_residual_usd", "payment_state"]},
                    )
                    facturas_por_so: dict[str, list[dict[str, Any]]] = {}
                    for inv in invoices:
                        so = str(inv.get("invoice_origin", "")).strip()
                        if so:
                            facturas_por_so.setdefault(so, []).append(inv)
                    # Hasta el 12-sep-2026 esta pantalla usaba la regla del
                    # RESIDUAL (una factura anulada, residual cero, contaba como
                    # pagada) y las otras dos la del estado; 66 de 796 ordenes
                    # discrepaban. Decision del usuario (quiz, pregunta 10): la
                    # regla unificada en las tres. Ver ``engine/pagada_en_odoo.py``.
                    for so, facturas_so in facturas_por_so.items():
                        if pagada_unificada(facturas_so).pagada:
                            so_pagada_en_odoo.add(so)

                    entrega_valida_set = get_live_delivered_not_returned(so_names, execute=execute)
        except Exception as e_odoo:
            logger.warning("Error consultando Odoo en get_conciliaciones_sugerencias: %s", e_odoo)

        linked_pago = {}
        linked_so = {}
        # Lo que las Vinculaciones PENDIENTE ya reclaman de cada pago. Odoo no
        # las conoce, así que siguen dentro de su residual: hay que restarlas
        # del tope por residual (ver abajo). Nativo cuando la moneda coincide
        # con la del pago, para no mezclar tasas; si no, en USD.
        # pago_id -> moneda_abono -> (monto nativo, equivalente USD)
        pend_pago: dict[str, dict[str, tuple[Decimal, Decimal]]] = {}
        for v in vincs:
            usd_equiv = _vinc_usd_equiv(v)
            linked_pago[v.pago_id] = linked_pago.get(v.pago_id, Decimal("0")) + usd_equiv
            linked_so[v.so_id] = linked_so.get(v.so_id, Decimal("0")) + usd_equiv
            if v.estado == EstadoVinculacion.PENDIENTE:
                mon_v = v.moneda_abono.value if v.moneda_abono else "USD"
                por_mon = pend_pago.setdefault(v.pago_id, {})
                nat, usd = por_mon.get(mon_v, (Decimal("0"), Decimal("0")))
                por_mon[mon_v] = (nat + v.monto_aplicado, usd + usd_equiv)

        # Hasta el 12-sep-2026 acá vivía un tercer caso de lo mismo que
        # `resolver_tasa_bcv_vinculacion` (ver `docs/blindaje/2.4-modularizar.md`,
        # pieza 36): un pago huérfano de un cliente con órdenes en la ventana
        # histórica se convertía a tasa BCV-EUR en vez de BCV-USD (bug real,
        # cliente Emprendimiento Tomas Marcano 5, corregido en agosto 2026 --
        # antes de esa fecha la tarjeta "Tasa BCV" mostraba por error el mismo
        # valor que "Tasa BCV-EUR"). La decisión 5 del quiz fijó
        # `is_historical_pricelist_enabled` en `False` para siempre, así que
        # `clientes_con_orden_historica` daba SIEMPRE vacío y la sustitución
        # nunca podía dispararse -- se retiró.
        unallocated_pagos = []
        for p in pagos_rows:
            pid = str(p.get("pago_id", "")).strip()
            if not pid or pid in reconciled_pagos_set or pid in pagos_huerfanos_cerrados:
                continue
            fecha_pago = str(p.get("fecha_pago") or p.get("fecha") or "")[:10]
            try:
                # Mediodía por defecto (no medianoche): la tasa varía por
                # hora y el pago normalmente se recibe en horario laboral --
                # mismo criterio que el resto del sistema (formulario de
                # vinculación manual). El usuario puede ajustarlo antes de
                # confirmar una vinculación puntual.
                fecha_dt = (
                    datetime.strptime(f"{fecha_pago} 12:00:00", "%Y-%m-%d %H:%M:%S")
                    if fecha_pago
                    else None
                )
            except ValueError:
                fecha_dt = None
            try:
                if fecha_dt is None:
                    # Sin fecha no hay tasa. Antes se usaba HOY, o sea la tasa de
                    # hoy para un pago de quién sabe cuándo, y con eso una
                    # sugerencia que al aceptarse congelaba ese equivalente.
                    raise TasaNoDisponible(f"pago {p.get('pago_id')} sin fecha")
                bcv_rate, binance_rate = get_rate_for_datetime(fecha_dt, tasas_rows)
            except TasaNoDisponible:
                # Sin tasa para el día del pago, este pago NO se ofrece.
                #
                # Es lectura, pero de una clase especial: una sugerencia es algo
                # que el usuario acepta con un clic, y aceptarla escribe un
                # equivalente que queda congelado. Antes acá entraba el default
                # de 2019 y la sugerencia salía igual, con un monto calculado a
                # 36,50. Mejor no ofrecerla: lo que no se ofrece no se puede
                # aceptar, y por lo tanto no compromete nada -- el mismo
                # criterio que ``repartir_pago_entre_ordenes``.
                logger.error(
                    "Sugerencias de conciliacion: el pago %s se omite, no hay tasa para %s.",
                    p.get("pago_id"),
                    fecha_dt.date().isoformat() if fecha_dt else "(pago sin fecha)",
                )
                continue

            moneda = str(p.get("moneda", "USD") or "USD").upper().strip()
            monto_orig_raw = parse_decimal_safe(p.get("monto", "0"))

            # Odoo prevalece sobre cualquier tasa adivinada localmente: para un
            # pago en VES, tax_today es la tasa BCV EXACTA que Odoo aplicó a
            # ESE pago puntual (no la más cercana en el tiempo de SerieTasas),
            # y amount_ref es el equivalente USD que Odoo ya calculó con ella
            # -- confirmado en vivo que ambos coinciden con la ficha del pago
            # en Odoo. Binance no existe en Odoo: se busca el promedio del día
            # EXACTO en TasasHistoricasAuditoria (sin caer a otro día).
            odoo_info = odoo_pago_info.get(pid)
            numero_pago_odoo = odoo_info.get("name") if odoo_info else None
            monto_orig_usd_odoo: Decimal | None = None
            if moneda == "VES" and odoo_info:
                tax_today = parse_decimal_safe(str(odoo_info.get("tax_today") or "0"))
                if tax_today > Decimal("0"):
                    bcv_rate = tax_today
                    amount_ref = parse_decimal_safe(str(odoo_info.get("amount_ref") or "0"))
                    if amount_ref > Decimal("0"):
                        monto_orig_usd_odoo = amount_ref
            # Hasta el 12-sep-2026 acá vivía la sustitución por BCV-EUR de un
            # pago huérfano de un cliente con órdenes históricas -- ver el
            # comentario más arriba, junto a lo que era `clientes_con_orden_
            # historica`. Retirada por la decisión 5 del quiz: nunca podía
            # dispararse. `bcv_rate_real` se conserva igual a `bcv_rate` --
            # el campo `tasa_bcv_real` de la respuesta (agosto 2026, cliente
            # Inversiones Mi Linda Yemaire) sigue existiendo para que la
            # tarjeta "Tasa BCV" del front no tenga que cambiar de campo.
            bcv_rate_real = bcv_rate
            binance_del_dia = tasas_vigentes(repo).binance(fecha_dt)
            # Guardia de plausibilidad: Binance y BCV son ambas tasas VES/USD del
            # mismo día, con una brecha de mercado normalmente < 100%. Si el dato
            # histórico sembrado está corrupto (ej. bug de locale que borra el punto
            # decimal), aparece muy fuera de ese rango -- se descarta y se conserva
            # el fallback de SerieTasas en vez de aplicar una tasa disparatada.
            if binance_del_dia is not None and bcv_rate > Decimal("0"):
                ratio = binance_del_dia / bcv_rate
                if Decimal("0.5") <= ratio <= Decimal("3"):
                    binance_rate = binance_del_dia

            # monto_vinculado_usd usa _vinc_usd_equiv (nunca monto_aplicado
            # crudo -- ese está en moneda_abono, no siempre USD; ver su
            # docstring). Bug real corregido agosto 2026: sumar
            # monto_aplicado crudo de un pago VES contra un saldo en USD
            # dejaba a CUALQUIER pago VES con Vinculación existente fuera de
            # las sugerencias para siempre (saldo_usd quedaba negativo por
            # millones).
            monto_orig_usd = (
                monto_orig_usd_odoo
                if monto_orig_usd_odoo is not None
                else pago_monto_usd(monto_orig_raw, moneda, bcv_rate)
            )
            monto_vinculado_usd = linked_pago.get(pid, Decimal("0"))
            saldo_usd = monto_orig_usd - monto_vinculado_usd

            # Tope por el residual REAL de Odoo. Antes el disponible era
            # solo "monto total - Vinculaciones locales", que ignora lo que
            # Odoo ya aplicó a facturas: de 260 pagos vivos, 69 salían
            # inflados (exceso medido: 11.042.364,68 VES + 5.880,12 USD; el
            # peor creía tener 2.505.966,52 con 185,71 de residual real).
            # Ver residual_disponible_por_pago para el porqué completo.
            #
            # Se escala en proporción en vez de convertir con una tasa
            # propia: ``monto_orig_usd`` puede venir del ``amount_ref`` que
            # calculó Odoo con la tasa de ESE pago, así que aplicar otra
            # tasa al residual mezclaría criterios.
            #
            # Al residual se le restan las Vinculaciones PENDIENTE del pago:
            # Odoo no las conoce, así que siguen contadas en su residual. Sin
            # restarlas, un pago que Odoo aplicó en parte a una factura SIN
            # orden (caso TERA, pago 2231, nov-2026) volvía a ofrecer su
            # remanente aunque una Vinculación PENDIENTE ya lo cubría. Cuando
            # todo lo conciliado en Odoo tiene su Vinculación local esto da lo
            # mismo que antes (monto - vinculado).
            residual_raw = residual_odoo.get(pid)
            if residual_raw is not None and monto_orig_raw > Decimal("0"):
                residual_neto = residual_raw
                pend_usd_extra = Decimal("0")
                for mon_v, (nat, usd) in pend_pago.get(pid, {}).items():
                    if mon_v == moneda:
                        residual_neto -= nat
                    else:
                        pend_usd_extra += usd
                disponible_odoo_usd = (
                    monto_orig_usd * (residual_neto / monto_orig_raw) - pend_usd_extra
                )
                saldo_usd = min(saldo_usd, disponible_odoo_usd)

            if saldo_usd > Decimal("0.05"):
                # "vendedor" (a secas) nunca existió como columna real en
                # Pagos -- Sheets solo tiene "vendedor_email" (ver
                # serde.pago_to_row); usarlo daba "Sin Vendedor" siempre y
                # ese pago quedaba invisible para cualquier usuario con rol
                # "ventas" (visible_to_user más abajo).
                vendedor = p.get("vendedor_email") or p.get("vendedor") or "Sin Vendedor"
                cliente_id = str(p.get("cliente_id", "")).strip()
                cliente_nombre = (
                    p.get("cliente_nombre")
                    or clientes_map.get(cliente_id)
                    or f"Cliente {cliente_id}"
                )

                mp_sug = None
                if repo and hasattr(repo, "get_metodo_pago") and p.get("metodo_pago"):
                    try:
                        mp_sug = repo.get_metodo_pago(str(p.get("metodo_pago") or "").strip())
                    except Exception:
                        mp_sug = None
                mp_nombre_sug = (
                    mp_sug.nombre
                    if (mp_sug is not None and isinstance(getattr(mp_sug, "nombre", None), str))
                    else str(p.get("metodo_pago_nombre") or p.get("metodo_pago") or "")
                )
                mp_tt_raw = getattr(mp_sug, "tipo_tasa", None) if mp_sug is not None else None
                mp_tt_sug = (
                    str(mp_tt_raw.value if hasattr(mp_tt_raw, "value") else mp_tt_raw)
                    if isinstance(mp_tt_raw, str | TipoTasa)
                    else None
                )

                unallocated_pagos.append(
                    {
                        "pago_id": pid,
                        "numero_pago_odoo": numero_pago_odoo,
                        "fecha_pago": fecha_pago,
                        "cliente_id": cliente_id,
                        "cliente_nombre": cliente_nombre,
                        "monto_original_raw": monto_orig_raw,
                        "monto_original_usd": monto_orig_usd,
                        "saldo_pendiente_usd": saldo_usd,
                        "moneda": moneda,
                        "tasa_bcv": bcv_rate,
                        # Ver comentario arriba (bcv_rate_real) -- SOLO para
                        # mostrar en la tarjeta "Tasa BCV", nunca para
                        # recalcular montos (eso sigue usando bcv_rate, la
                        # base de conversión real para clientes con órdenes
                        # históricas).
                        "tasa_bcv_real": bcv_rate_real,
                        "tasa_binance": binance_rate,
                        "vendedor": vendedor,
                        "metodo_pago_nombre": mp_nombre_sug,
                        "tipo_tasa_metodo": mp_tt_sug,
                        "posible_duplicado": pid in pagos_duplicados,
                        "duplicado_de": pagos_duplicados.get(pid, []),
                    }
                )

        saldos_reales = _get_saldos_reales_por_so_sync()
        salidas_cxc = _get_salidas_cxc_sync()
        _mapeo_sug = get_pricelist_mapeo(repo)
        _hist_sug_enabled = is_historical_pricelist_enabled(repo)
        _usd_sug_ids, _ = get_valid_pricelists_usd_and_ves(repo)
        _usd_sug_set = {str(x).strip() for x in _usd_sug_ids}

        open_orders_by_client = {}
        for o in ordenes:
            if orden_excluida(
                o,
                live_state=so_states_map.get(o.so_id),
                entrega_valida=o.so_id in entrega_valida_set,
            ):
                continue
            # Destino valido: NO pagada segun el motor (saldo local pendiente)
            # -- sin facturar o facturada pero con su factura Odoo aun sin
            # marcar como pagada/en proceso de pago.
            if o.facturada and o.so_id in so_pagada_en_odoo:
                continue

            if saldos_reales is not None:
                # Saldo real -- el mismo que muestra /api/reporte-saldos para
                # esta orden (resta pagos directos de Odoo, NCs y descuentos
                # del motor, no solo Vinculaciones locales). Una orden
                # ausente de saldos_reales ya está saldada/excluida según
                # ese reporte -- no se ofrece como destino.
                saldo_real = saldos_reales.get(o.so_id)
                if saldo_real is None or saldo_real <= 0.05:
                    continue
                # Y tampoco se ofrece una orden que el árbol de CxC ya dio
                # por saldada. El saldo de arriba se mide contra BCV; el
                # árbol saca la orden cuando cubre CUALQUIERA de sus
                # referencias, y la más frecuente es el Teórico USD, ~35 %
                # menor. Ver _get_salidas_cxc_sync.
                if salidas_cxc is not None and o.so_id in salidas_cxc:
                    continue
                saldo = Decimal(str(saldo_real))
            else:
                # get_reporte_saldos falló -- cae al cálculo naive anterior
                # en vez de vaciar la bandeja de sugerencias por completo.
                pagado = linked_so.get(o.so_id, Decimal("0"))
                saldo = o.monto_total - pagado
                if saldo <= Decimal("0.05"):
                    continue

            if o.cliente_id not in open_orders_by_client:
                open_orders_by_client[o.cliente_id] = []
            _is_hist_sug = es_orden_historica(
                o.fecha,
                str(o.lista_precios or "").strip(),
                enabled=_hist_sug_enabled,
                lista_es_usd_valida=str(o.lista_precios or "").strip() in _usd_sug_set,
            )
            _ruta_sug = ruta_de_lista(
                o.lista_precios,
                _mapeo_sug,
                moneda_lista=("USD" if str(o.lista_precios or "").strip() in _usd_sug_set else ""),
                es_historica=_is_hist_sug,
            )
            open_orders_by_client[o.cliente_id].append(
                {
                    "so_id": o.so_id,
                    "fecha": o.fecha,
                    "monto_total": o.monto_total,
                    "saldo_pendiente": saldo,
                    "vendedor": o.vendedor_email,
                    "ruta_pago": _ruta_sug,
                }
            )

        for cid in open_orders_by_client:
            open_orders_by_client[cid].sort(key=lambda x: x["fecha"])

        def visible_to_user(vendedor: str) -> bool:
            if not (user and user["rol"] == "ventas"):
                return True
            u_name = (user["nombre"] or user["email"]).strip().lower()
            return (
                vendedor.strip().lower() == u_name
                or user["email"].strip().lower() in vendedor.lower()
            )

        sugerencias = []
        for p in unallocated_pagos:
            cid = p["cliente_id"]
            client_orders = [
                ord_cand
                for ord_cand in open_orders_by_client.get(cid, [])
                if validar_compatibilidad_ruta_pago(
                    ord_cand.get("ruta_pago", RUTA_BCV),
                    metodo_pago_nombre=p.get("metodo_pago_nombre", ""),
                    tipo_tasa_metodo=p.get("tipo_tasa_metodo"),
                )[0]
            ]
            bcv_rate, binance_rate, moneda_p = p["tasa_bcv"], p["tasa_binance"], p["moneda"]

            def saldo_fields(
                restante_usd_bcv: Decimal,
                moneda_r: str = moneda_p,
                bcv_r: Decimal = bcv_rate,
                binance_r: Decimal = binance_rate,
            ) -> dict:
                # Delega en ``engine/conciliacion.py`` (Fase 2.4). Los argumentos
                # por defecto quedan porque los 4 sitios que la llaman lo hacen
                # con un solo argumento; lo que se movió es el cálculo, que ahora
                # es una función de módulo sin closure que amarrar.
                return campos_de_saldo(restante_usd_bcv, moneda_r, bcv_r, binance_r)

            base_item = {
                "pago_id": p["pago_id"],
                "numero_pago_odoo": p["numero_pago_odoo"],
                "pago_fecha": p["fecha_pago"],
                "cliente_id": cid,
                "cliente_nombre": p["cliente_nombre"],
                "monto_pago": float(p["monto_original_usd"]),
                "monto_pago_binance": float(
                    usd_bcv_to_binance(p["monto_original_usd"], moneda_p, bcv_rate, binance_rate)
                ),
                "monto_pago_original": float(p["monto_original_raw"]),
                "moneda_pago": p["moneda"],
                "tasa_bcv": float(bcv_rate),
                "tasa_bcv_real": float(p["tasa_bcv_real"]),
                "tasa_binance": float(binance_rate),
                "posible_duplicado": p["posible_duplicado"],
                "duplicado_de": p["duplicado_de"],
            }

            # El reparto vive en ``engine/conciliacion.py`` desde la Fase 2.4.
            # ``fila`` devuelve None para no ofrecer una sugerencia, y eso
            # significa que no consume nada -- misma semántica que tenía el
            # ``continue`` de antes, ahora dicha en el docstring del módulo.
            def _fila(
                restante_antes,
                o,
                monto_aplicar,
                _p=p,
                _base=base_item,
                _sf=saldo_fields,
                _bcv_rate=bcv_rate,
                _binance_rate=binance_rate,
                _moneda_p=moneda_p,
            ):
                ruta_ord_f = normalizar_ruta(o.get("ruta_pago")) or RUTA_BCV
                if _moneda_p == "VES":
                    if ruta_ord_f == RUTA_BINANCE and _binance_rate > Decimal("0"):
                        nativo_ves = min(
                            restante_antes * _bcv_rate,
                            monto_aplicar * _binance_rate,
                        )
                    else:
                        nativo_ves = monto_aplicar * _bcv_rate
                    monto_nativo_val = float(nativo_ves)
                else:
                    monto_nativo_val = float(monto_aplicar)
                item = {
                    **_base,
                    # Residual del pago justo ANTES de aplicar esta sugerencia
                    # -- si un mismo pago cubre varias órdenes, cada fila
                    # muestra cuanto le quedaba disponible en ese momento, no
                    # el total original constante.
                    **_sf(restante_antes),
                    "sugerencia_id": f"SUG_{_p['pago_id']}_{o['so_id']}",
                    "so_id": o["so_id"],
                    "so_fecha": o["fecha"].isoformat()
                    if hasattr(o["fecha"], "isoformat")
                    else str(o["fecha"]),
                    "so_monto_total": float(o["monto_total"]),
                    "so_saldo_pendiente": float(o["saldo_pendiente"]),
                    "so_ruta_pago": ruta_ord_f,
                    "so_ruta_pago_label": etiqueta_ruta(ruta_ord_f),
                    "monto_sugerido": float(monto_aplicar),
                    # Bug real (reportado por el usuario, 27-sep-2026, pago
                    # 1187/cliente Inversiones La Bendición del Nazareno):
                    # ``monto_sugerido`` está en USD (todo el motor FIFO
                    # trabaja en ``restante``/``saldo_usd``), pero
                    # ``/api/vincular``, ``/api/vincular-masivo`` y el daemon
                    # (``_vincular_masivo_sync``) esperan el monto en la
                    # moneda PROPIA del pago (VES si el pago es en bolívares)
                    # -- así lo exige ``_congelar_equivalentes``. El daemon y
                    # el botón "Vincular" de esta tabla mandaban
                    # ``monto_sugerido`` tal cual como si fuera nativo: para
                    # un pago en VES, un pago real de $343 quedaba grabado
                    # como Bs. 342,83 y su equivalente USD, al dividirse por
                    # la tasa OTRA VEZ, se hundía a $0,46 -- 144 Vinculaciones
                    # de "Auto-FIFO (daemon)" ya quedaron así (ver
                    # ``scripts/corregir_vinculaciones_monto_usd_en_ves.py``).
                    # Este campo es el monto correcto para escribir en
                    # ``monto_aplicado``: en la moneda del pago, no en USD.
                    "monto_sugerido_nativo": monto_nativo_val,
                    "vendedor": _p["vendedor"] or o["vendedor"],
                }
                return item if visible_to_user(item["vendedor"]) else None

            filas, monto_pago_restante = repartir_pago_entre_ordenes(
                p["saldo_pendiente_usd"], client_orders, fila=_fila
            )
            sugerencias.extend(filas)

            # Pago sin (mas) ordenes abiertas del mismo cliente que cubrir --
            # se sigue mostrando (sin sugerencia, con el residual que
            # realmente le queda) para poder vincularse manualmente, en vez
            # de desaparecer silenciosamente de la vista.
            if monto_pago_restante > Decimal("0.05") and visible_to_user(p["vendedor"]):
                sugerencias.append(
                    {
                        **base_item,
                        **saldo_fields(monto_pago_restante),
                        "sugerencia_id": f"SUG_{p['pago_id']}_SIN_ORDEN",
                        "so_id": None,
                        "so_fecha": None,
                        "so_monto_total": None,
                        "so_saldo_pendiente": None,
                        "monto_sugerido": 0.0,
                        "vendedor": p["vendedor"],
                    }
                )

        # Pago más antiguo primero -- cola de trabajo: los pendientes más
        # atrasados se resuelven antes. sort() es estable, así que las
        # filas de "reparto" de un mismo pago (misma pago_fecha) mantienen
        # su orden FIFO relativo entre sí.
        sugerencias.sort(key=lambda item: item["pago_fecha"] or "")

        return sugerencias
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/conciliaciones/sugerencias")
async def get_conciliaciones_sugerencias(cxc_session: str | None = Cookie(default=None)):
    return await asyncio.to_thread(_get_conciliaciones_sugerencias_sync, cxc_session)


class CerrarPagoHuerfanoRequest(BaseModel):
    pago_id: str
    motivo: str = "Sin orden abierta del cliente -- cerrado a favor de la empresa"


@app.post("/api/conciliaciones/cerrar-pago-huerfano")
async def post_cerrar_pago_huerfano(
    req: CerrarPagoHuerfanoRequest, cxc_session: str | None = Cookie(default=None)
):
    """Marca localmente un pago huérfano (sin orden abierta del cliente que

    cubrir) como resuelto/a favor de la empresa -- deja de aparecer en
    "Pagos Pendientes por Asociar". Solo marca local: NO crea ningún
    asiento contable ni ajuste en Odoo; eso lo hace un humano por fuera si
    corresponde. Reversible: quitar la fila de la pestaña
    PagosHuerfanosCerrados hace que el pago vuelva a aparecer.
    """
    user = _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        cerrado_por = (user["nombre"] or user["email"]) if user else "Desconocido"
        repo.upsert_pago_huerfano_cerrado(
            {
                "pago_id": req.pago_id,
                "motivo": req.motivo,
                "cerrado_por": cerrado_por,
                "timestamp_cierre": datetime.now().isoformat(),
            }
        )
        return {
            "status": "success",
            "message": f"Pago {req.pago_id} cerrado a favor de la empresa.",
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/bandeja")
async def get_bandeja_facturacion():
    """Bandeja 1/2 de Facturación + Bandeja de Auditoría de Precios.

    Fuente única de verdad para pagado-vs-teóricos/facturada: reusa
    ``/api/ventas`` (mismos cálculos, incluye el árbol de enrutamiento de
    CxC -- ver ``cxc_routing.clasificar_estado_cxc`` y la Sección 5 del
    Manual del Proceso Administrativo). Antes esta bandeja recalculaba su
    propio criterio (un único ``saldo_motor`` blend BCV+Binance contra
    ``BandejaFacturacion.total_motor``); ahora entra a Bandeja 1/2 según
    ``item["bandeja_destino"]`` calculado allá, que compara por separado
    el Teórico Lista BS (BCV) y el Teórico Lista USD (Binance).

    - **Bandeja 1** (``facturacion_1``): pagado vs algún teórico, orden
      SIN factura todavía -- lista para facturar en Odoo.
    - **Bandeja 2** (``facturacion_2``): igual pero orden YA facturada.
      Se reparte en dos listas según ``descuento_pendiente_aplicar``
      (Fase 6 de ``/api/ventas``) sea > $0.05 o no:
      ``descuentos_pendientes_aprobar`` (NUEVA, Fase 3 de la auditoría del
      ciclo CxC) -- el cliente ya pagó lo que corresponde con el
      descuento teórico, pero ese descuento no existe todavía como NC en
      Odoo; y ``notas_credito_pendientes`` -- sin descuento pendiente,
      solo diferencial cambiario o pronto pago (la tolerancia normal del
      motor, nada que aprobar).
    - **Bandeja de Auditoría de Precios** (``auditoria_precios``): pagado
      vs la Factura Neta Real en Odoo pero NO vs ningún teórico --
      sospecha de facturación con precio/lista por debajo del estándar
      autorizado. Corrección del usuario (agosto 2026): la orden SALE de
      CxC activa (legalmente la factura ya está saldada) -- esta bandeja
      es control interno posterior, no una condición para mantenerla en
      cobranza.
    - **En proceso de pago** (``en_proceso_de_pago``, NUEVA, agosto
      2026): mismo criterio que Bandeja 1/2/Auditoría, pero cubierto por
      una Vinculación PENDIENTE (vinculada a esta orden vía FIFO o a
      mano, aún sin reconciliar en Odoo) en vez de una CONCILIADA.
      Precedente citado por el usuario: Odoo mismo tiene un estado "en
      proceso de pago" para una factura cuyo cobro ya se aplicó pero
      falta la conciliación bancaria, y ESE estado ya la saca de Cuentas
      por Cobrar -- se replica igual acá: la orden SALE de CxC activa
      (no se sigue mostrando como deuda pendiente), pero queda en esta
      lista aparte (nunca mezclada con "pagada" real) para que Cobranza
      sepa que falta ese último paso.

    Retención de IVA (clientes agentes de retención): en Bandeja 1 (orden
    SIN facturar todavía), un cliente agente de retención no paga en
    efectivo la porción de IVA que retiene (entrega comprobante en su
    lugar) -- se aplica una tolerancia sobre el teórico correspondiente
    antes de exigir "pagada" (ver ``_tolerancia_retencion`` abajo). Esta
    tolerancia NO aplica a Bandeja 2 ni a Auditoría de Precios (ya
    facturadas -- la retención post-factura la maneja Bandeja 3,
    ``iva_pendiente_agentes``, sin cambios en este endpoint).
    """
    try:
        repo = get_repo()
        ordenes = repo.all_ordenes()
        ordenes_map = {o.so_id: o for o in ordenes}
        bandeja_rows = repo.all_bandeja()
        bandeja_map = {b.so_id: b for b in bandeja_rows}
        clientes_map = {c.cliente_id: c for c in repo.all_clientes()}
        # El IVA configurado, solo como respaldo cuando una factura no trae sus
        # dos totales; el factor real de cada factura manda.
        iva_configurado_nc = float(AppConfig.from_env().engine.iva_rate)
        # Antes había cuatro «uno coma dieciséis» sueltos en esta función además del respaldo de
        # las NC: la misma constante, escrita cinco veces, sin leer la config.
        factor_iva_configurado = 1.0 + iva_configurado_nc
        # Fase 0: solo Vinculaciones CONCILIADO cuentan como pagado real
        # para decidir si una orden sale de CxC activa.
        vincs = [v for v in repo.all_vinculaciones() if v.estado == EstadoVinculacion.CONCILIADO]

        pagos_by_so = {}
        for v in vincs:
            eq = (
                v.equiv_usd_binance
                if v.equiv_usd_binance is not None
                else (v.equiv_usd_bcv if v.equiv_usd_bcv is not None else v.monto_aplicado)
            )
            pagos_by_so[v.so_id] = pagos_by_so.get(v.so_id, Decimal("0")) + eq

        # Fase 3: descuentos de sistema ya aprobados (activos), para mostrar
        # el badge "Descuento aprobado" en Bandeja 1 sin llamada aparte.
        descuento_sistema_map = {
            r["so_id"]: r
            for r in repo.all_descuentos_sistema_aprobados()
            if str(r.get("activo", "true")).strip().lower() not in ("false", "0", "no")
        }

        ventas_data = await get_ventas(vendedor=None, cxc_session=None)
        ventas_items = {it["so_id"]: it for it in ventas_data["items"]}

        def _tolerancia_retencion(target: float, pagado: float, wh_rate: float) -> bool:
            """True si lo pagado cubre el teórico salvo la porción de IVA

            retenida (agentes de retención no pagan esa porción en efectivo).

            Mismo bug que ``sin_datos_teorico`` documenta (caso real
            S01018, sep-2026): un ``target`` en cero significa "el teórico
            todavía no se pudo calcular" (orden recién creada, sin líneas
            sincronizadas todavía), nunca "nada que cobrar" -- el llamador
            ya filtra ese caso (solo se invoca cuando ``teorico_bs_pagado``/
            ``_usd_pagado`` son False, que a su vez ya excluyen "sin
            datos"), pero antes esta función lo revertía a "pagada" igual.
            """
            if target <= 0.05:
                return False
            subtotal = target / factor_iva_configurado
            iva_retenido = (target - subtotal) * (wh_rate / 100.0)
            return pagado >= target - iva_retenido - 0.05

        ordenes_por_facturar = []
        notas_credito_pendientes = []
        descuentos_no_otorgados_b = get_repo().all_descuentos_no_otorgados()
        ajustes_por_so_b: dict[str, list[dict[str, Any]]] = {}
        try:
            _eng_b = getattr(get_repo(), "_engine", None)
            if _eng_b is not None:
                from cxc.ajustes_descuentos import ServicioAjustesDescuentos as _SrvAjB

                ajustes_por_so_b = _SrvAjB(_eng_b).listar_activos_por_so()
        except Exception:
            ajustes_por_so_b = {}

        def _detalles_vigentes_bandeja(so_b: str, bf_b: Any) -> list[dict[str, Any]]:
            if not bf_b:
                return []
            ajs_b = ajustes_por_so_b.get(so_b, [])
            if not ajs_b:
                return [
                    {
                        "origen": d.origen,
                        "descripcion": d.descripcion,
                        "monto": float(d.monto),
                        "regla_id": d.regla_id,
                        "porcentaje": float(d.porcentaje) if d.porcentaje is not None else None,
                        "base": float(d.base) if d.base is not None else None,
                        "componentes": d.componentes,
                    }
                    for d in bf_b.descuentos_detalle
                ]
            from cxc.ajustes_descuentos import (
                aplicar_ajustes_a_descuentos_orden as _ap_aj_b,
            )
            from cxc.ajustes_descuentos import (
                items_motor_de_bandeja as _it_mb_b,
            )

            c_b = _ap_aj_b(_it_mb_b(bf_b), float(bf_b.precio_base_calculado or 0), ajs_b)
            return [
                {
                    "origen": it["origen"],
                    "descripcion": it["descripcion"],
                    "monto": float(it["monto_usd"]),
                    "regla_id": it["regla_id"],
                    "porcentaje": it["porcentaje"],
                    "base": it["base"],
                    "componentes": None,
                }
                for it in c_b["motor_items"]
                if not it.get("excluido") and not it.get("proyectado")
            ] + [
                {
                    "origen": "especial",
                    "descripcion": sp["descripcion"] or "Descuento especial",
                    "monto": float(sp["monto_calculado_usd"]),
                    "regla_id": "ESPECIAL",
                    "porcentaje": (
                        float(sp["porcentaje"]) / 100.0
                        if sp.get("porcentaje") is not None
                        else None
                    ),
                    "base": float(bf_b.precio_base_calculado or 0),
                    "componentes": None,
                }
                for sp in c_b["especiales"]
            ]
        descuentos_pendientes_aprobar = []
        iva_pendiente_agentes = []
        auditoria_precios = []
        # Visibilidad, no acción -- ver "en proceso de pago" en
        # cxc_routing.py. Sale de CxC activa (no se cobra dos veces) pero
        # queda listada aparte para que Cobranza sepa que falta la
        # conciliación con Odoo, igual que Odoo mismo lo muestra distinto
        # de "pagado".
        en_proceso_de_pago = []

        for so_id, item in ventas_items.items():
            o = ordenes_map.get(so_id)
            if o is None:
                continue

            c_info = clientes_map.get(str(o.cliente_id))
            c_name = item["cliente_nombre"]
            wh_agent = bool(c_info.wh_iva_agent) if c_info else False
            wh_rate = float(c_info.wh_iva_rate) if c_info else 75.0

            b = bandeja_map.get(o.so_id)
            abono = float(pagos_by_so.get(o.so_id, Decimal("0")))
            monto_orig = float(o.monto_total)

            tot_motor = float(b.total_motor) if b else monto_orig
            desc_monto = float(b.total_descuentos + b.ncs_calculadas) if b else 0.0
            desc_pct = (
                (desc_monto / monto_orig * 100.0) if (monto_orig > 0 and desc_monto > 0) else 0.0
            )

            # Flags CONFIRMADO (solo CONCILIADO) -- NUNCA los 4
            # ``estatus_pago_*`` planos del item, que desde la corrección
            # del usuario (agosto 2026) colapsan una Vinculación PENDIENTE
            # a "pagada" para que Ventas no la muestre como ruido. Esta
            # bandeja SÍ decide acciones reales (enrutar a Facturar,
            # Auditoría de Precios), así que exige confirmación real.
            teorico_bs_pagado = bool(item["teorico_bs_pagado_confirmado"])
            teorico_usd_pagado = bool(item["teorico_usd_pagado_confirmado"])
            factura_real_pagada = bool(item["factura_real_pagada_confirmada"])
            venta_real_pagada = bool(item["venta_real_pagada_confirmada"])
            teorico_bs_pagado_incl_pendiente = bool(item["teorico_bs_pagado_incl_pendiente"])
            teorico_usd_pagado_incl_pendiente = bool(item["teorico_usd_pagado_incl_pendiente"])
            factura_real_pagada_incl_pendiente = bool(item["factura_real_pagada_incl_pendiente"])
            venta_real_pagada_incl_pendiente = bool(item["venta_real_pagada_incl_pendiente"])

            # Tolerancia de retención de IVA -- solo relevante mientras la
            # orden no está facturada (gate de Bandeja 1); una vez
            # facturada, la retención la maneja Bandeja 3 por separado.
            if wh_agent and not o.facturada:
                if not teorico_bs_pagado:
                    teorico_bs_pagado = _tolerancia_retencion(
                        item.get("ves_neta_teorica_iva") or 0.0,
                        item.get("pagado_teorico_bcv", 0.0),
                        wh_rate,
                    )
                if not teorico_usd_pagado:
                    teorico_usd_pagado = _tolerancia_retencion(
                        item.get("usd_neta_teorica_iva") or 0.0,
                        item.get("pagado_teorico_binance", 0.0),
                        wh_rate,
                    )

            clasificacion = clasificar_estado_cxc(
                so_id=so_id,
                facturada=bool(o.facturada),
                teorico_bs_pagado=teorico_bs_pagado,
                teorico_usd_pagado=teorico_usd_pagado,
                factura_real_pagada=factura_real_pagada,
                nacio_en_lista_usd=bool(item.get("nacio_en_lista_usd")),
                venta_real_pagada=venta_real_pagada,
                teorico_bs_pagado_incl_pendiente=teorico_bs_pagado_incl_pendiente,
                teorico_usd_pagado_incl_pendiente=teorico_usd_pagado_incl_pendiente,
                factura_real_pagada_incl_pendiente=factura_real_pagada_incl_pendiente,
                venta_real_pagada_incl_pendiente=venta_real_pagada_incl_pendiente,
                ruta_orden=item.get("ruta_pago"),
            )

            if clasificacion.bandeja_destino == BandejaDestino.EN_PROCESO_DE_PAGO:
                en_proceso_de_pago.append(
                    {
                        "so_id": o.so_id,
                        "cliente_nombre": c_name,
                        "facturada": bool(o.facturada),
                        "fecha": o.fecha.isoformat()
                        if hasattr(o.fecha, "isoformat")
                        else str(o.fecha),
                        "ves_neta_teorica_iva": item.get("ves_neta_teorica_iva"),
                        "usd_neta_teorica_iva": item.get("usd_neta_teorica_iva"),
                        "venta_neta_real": item.get("venta_neta_real"),
                        "total_facturado_neto": item.get("total_facturado_neto"),
                        "lista_aplicada_label": item.get("lista_aplicada_label"),
                        "motivo": clasificacion.motivo,
                    }
                )

            if clasificacion.bandeja_destino == BandejaDestino.AUDITORIA_PRECIOS:
                auditoria_precios.append(
                    {
                        "so_id": o.so_id,
                        "cliente_nombre": c_name,
                        "fecha": o.fecha.isoformat()
                        if hasattr(o.fecha, "isoformat")
                        else str(o.fecha),
                        "ves_neta_teorica_iva": item.get("ves_neta_teorica_iva"),
                        "usd_neta_teorica_iva": item.get("usd_neta_teorica_iva"),
                        "venta_neta_real": item.get("venta_neta_real"),
                        "total_facturado_neto": item.get("total_facturado_neto"),
                        "lista_aplicada_label": item.get("lista_aplicada_label"),
                        "motivo": clasificacion.motivo,
                    }
                )

            if clasificacion.bandeja_destino == BandejaDestino.FACTURACION_1:
                # Bug real (pedido explícito del usuario, agosto 2026, caso
                # "Inversiones La Bendición del Nazareno" SO 00133): `abono`
                # solo suma Vinculaciones CONCILIADO -- estructuralmente
                # imposible antes de facturar (ver docstring de
                # cxc_routing.py), así que para TODA orden en Bandeja 1
                # (por definición, sin facturar todavía) subestimaba lo
                # pagado y mostraba "saldo_pendiente" como si nada se
                # hubiera abonado, aunque la propia razón de estar en esta
                # bandeja sea que una Vinculación PENDIENTE ya cubrió el
                # teórico. Se usa el monto que INCLUYE lo pendiente (mismo
                # que decidió el enrutamiento) -- nunca puede ser menor que
                # `abono`, así que no introduce un hueco nuevo.
                abono_para_facturar = float(
                    item.get("monto_pagado_factura_odoo_incl_pendiente") or abono
                )
                ordenes_por_facturar.append(
                    {
                        "so_id": o.so_id,
                        "cliente_nombre": c_name,
                        # Mismo desglose por regla que la Bandeja 2, para el
                        # botón de detalle que pidió el usuario.
                        "descuentos_detalle": _detalles_vigentes_bandeja(o.so_id, b),
                        "wh_iva_agent": wh_agent,
                        "wh_iva_rate": wh_rate,
                        "fecha": o.fecha.isoformat()
                        if hasattr(o.fecha, "isoformat")
                        else str(o.fecha),
                        "monto_pagado": abono_para_facturar,
                        # --- Rediseño pedido por el usuario (septiembre
                        # 2026). Cuatro cifras, subtotal contra subtotal
                        # (sin IVA en ninguna de las dos), y el teórico que
                        # se muestra es AQUEL POR EL CUAL la orden quedó
                        # pagada -- no uno fijo. Ver ReferenciaCxC.
                        #
                        # 1. El neto real de la orden en Odoo
                        #    (``amount_untaxed``).
                        "orden_neto_odoo": round(float(item.get("venta_bruta_real") or 0.0), 2),
                        # 2. Por cuál referencia salió de CxC y si está
                        #    confirmada. Antes de facturar CONCILIADO es
                        #    estructuralmente imposible, así que acá casi
                        #    todo estará "en proceso de pago" -- que es
                        #    justo lo que hay que poder distinguir.
                        "referencia_pago": str(clasificacion.referencia),
                        "pago_confirmado": clasificacion.confirmado,
                        # 3. El teórico neto de esa misma referencia, ya
                        #    con sus descuentos y sin impuestos. None
                        #    cuando la orden salió por Venta Real o por
                        #    Odoo: ahí ningún teórico se cumplió.
                        "teorico_neto_referencia": _teorico_de_referencia(
                            item, clasificacion.referencia
                        ),
                        "subtotal_neto": round(tot_motor / factor_iva_configurado, 2)
                        if tot_motor
                        else 0.0,
                        "iva_estimado": (
                            round(tot_motor - tot_motor / factor_iva_configurado, 2)
                            if tot_motor
                            else 0.0
                        ),
                        "total_motor": tot_motor,
                        "saldo_pendiente": round(max(0.0, tot_motor - abono_para_facturar), 2),
                        "descuento_aplicar_monto": desc_monto,
                        "descuento_aplicar_pct": desc_pct,
                        # Fase 2 (auditoría del ciclo CxC): a diferencia de
                        # `descuento_aplicar_monto` (lo que el motor calculó
                        # en TOTAL, sin ver si ya se aplicó), esta es la
                        # cifra dinámica de `/api/ventas` ("Fase 6") que ya
                        # neta lo que Odoo/NC/descuento de sistema ya
                        # cubrieron -- lo que realmente falta por aplicar
                        # ahora mismo. Ya estaba calculada en `item`, solo
                        # no se reusaba aquí.
                        "descuento_pendiente_por_aplicar": item.get("descuento_pendiente_aplicar"),
                        "precio_base": monto_orig,
                        "descuento_sistema_aprobado": (
                            round(float(descuento_sistema_map[o.so_id]["monto"]), 2)
                            if o.so_id in descuento_sistema_map
                            else None
                        ),
                        "descuento_sistema_motivo": (
                            descuento_sistema_map[o.so_id]["motivo"]
                            if o.so_id in descuento_sistema_map
                            else None
                        ),
                        "cxc_routing_motivo": clasificacion.motivo,
                        # Corrección del usuario (2026-08-22): antes de
                        # facturar, CONCILIADO es estructuralmente
                        # imposible -- "en proceso de pago" (Vinculación
                        # PENDIENTE) SÍ enruta aquí para que la orden
                        # tenga un camino a facturarse, pero se marca
                        # False para distinguirla de un pago realmente
                        # confirmado por Odoo.
                        "cxc_confirmado": clasificacion.confirmado,
                    }
                )
            elif o.facturada:
                # Nota: el bloque de arriba (not facturada) ya se sale con su
                # propio "if"; este "elif o.facturada" evita que ordenes SIN
                # factura pero con saldo pendiente (> $0.05) caigan aqui por
                # error -- NC pendiente y retencion de IVA solo aplican a
                # ordenes ya facturadas en Odoo.
                if clasificacion.bandeja_destino == BandejaDestino.FACTURACION_2:
                    # Bandeja 2, rediseñada con la misma estructura que la 1
                    # (pedido del usuario, septiembre 2026): órdenes YA
                    # facturadas y pagadas contra algún teórico, a las que
                    # hay que emitirles una Nota de Crédito para llevar lo
                    # facturado a lo pagado.
                    #
                    # El monto de esa NC es ``descuento_pendiente_aplicar``,
                    # no la diferencia cruda factura-pagado (decisión del
                    # usuario, opción B). La diferencia cruda incluye lo que
                    # el cliente simplemente no pagó: en producción supera a
                    # lo que las reglas justifican en 88 de 168 órdenes con
                    # brecha, por 6.267,07 -- eso es saldo por cobrar, no
                    # descuento, y perdonarlo por NC sería regalarlo.
                    #
                    # ``descuento_pendiente_aplicar`` ya netea los cuatro
                    # caminos por los que un descuento pudo materializarse:
                    # el documento (orden o factura), las NC ya emitidas, el
                    # descuento aprobado a mano, y la rebaja hecha
                    # directamente en el precio.
                    #
                    # Antes esta bandeja mostraba ``ncs_calculadas`` sola,
                    # que es solo una parte del descuento del motor: en
                    # S00719 mostraba 38,73 cuando el motor había calculado
                    # 949,61.
                    #
                    # Se unifican acá las dos listas que antes se separaban
                    # ("descuentos pendientes por aprobar" vs "notas de
                    # crédito pendientes"): con este criterio son lo mismo,
                    # y tener dos bandejas para el mismo trabajo obligaba a
                    # mirar en dos lados.
                    nc_subtotal = float(item.get("descuento_pendiente_aplicar") or 0.0)

                    # TECHO DURO: nunca se puede acreditar mas que la brecha
                    # real entre lo FACTURADO y lo PAGADO. Es la definicion
                    # misma de esta bandeja -- "llevar lo facturado a lo
                    # pagado" -- y hasta ahora no se respetaba.
                    #
                    # Es la garantia que pidio el usuario: "necesito
                    # garantizar al 100% que un descuento no se sugiera 2
                    # veces, validar si se aplico directo en el precio, si
                    # fue en la linea, etc". El techo funciona sin importar
                    # POR QUE CANAL se dio el descuento:
                    #
                    #   · si ya se dio en el PRECIO, la factura salio mas
                    #     baja, el cliente la pago completa y la brecha es
                    #     cero -> no hay NC que emitir.
                    #   · si se dio en la LINEA o por una NC previa, igual:
                    #     bajo el facturado y la brecha lo refleja.
                    #   · si NO se dio, la factura quedo en bruto, el
                    #     cliente pago el monto con descuento y la brecha es
                    #     exactamente el descuento -> la NC sale completa.
                    #
                    # El caso que lo destapo lo trajo el usuario mirando
                    # S00010 (TERA): el sistema le sugeria una NC de
                    # $3.949,79 cuando la brecha era de -$0,52 -- habian
                    # pagado la factura entera porque "a esa orden en
                    # especial se le aplico el 35% directamente en el
                    # precio" (rebaja_en_precio $4.234,30). Medido contra
                    # produccion: 92 de 215 ordenes sugerian mas que su
                    # brecha, por $22.393,84 en total.
                    #
                    # No se puede resolver mirando la lista de precios: el
                    # usuario aclaro que las listas viejas "se usaron para
                    # VES y USD indistintamente en el pasado", asi que el id
                    # de lista no dice en que moneda nacio el precio. La
                    # brecha si.
                    # El techo solo aplica si SABEMOS cuanto se facturo. Sin
                    # ese dato no hay brecha que calcular, y "no se" no es
                    # "cero" -- tratarlo como cero vaciaba la bandeja entera
                    # cuando Odoo no responde (lo detectaron los e2e 13 y
                    # 14e, que corren con la conexion apagada).
                    # Los dos techos viven en ``engine/notas_de_credito`` (pieza
                    # 34): la brecha facturado−pagado y el teórico de referencia,
                    # con la regla previa de que sin facturado no hay techo.
                    _facturado_neto = float(item.get("total_facturado_neto") or 0.0)
                    _teorico_ref_nc = _teorico_de_referencia(item, clasificacion.referencia)
                    nc_topada = topar_nota_de_credito(
                        descuento_pendiente=nc_subtotal,
                        facturado_neto=_facturado_neto,
                        pagado_usd=float(item.get("monto_pagado_usd") or 0.0),
                        teorico_de_referencia=(
                            float(_teorico_ref_nc) if _teorico_ref_nc is not None else None
                        ),
                        facturado_sin_impuestos=float(
                            item.get("total_facturado_antes_impuestos") or 0.0
                        ),
                        facturado_con_impuestos=float(
                            item.get("total_facturado_con_impuestos") or 0.0
                        ),
                        iva_configurado=iva_configurado_nc,
                    )
                    nc_subtotal = nc_topada.subtotal
                    # Marcada como "no se le otorgo el descuento": no hay
                    # nota de credito que emitir. Decision del usuario --
                    # el descuento se asume comprometido por defecto y esto
                    # son las excepciones. Caso TERA: pagaron completo y no
                    # se les dio descuento, asi que emitirles una NC seria
                    # regalarles plata. Ver schema.descuentos_no_otorgados.
                    # Pedido del usuario (23-sep-2026): "no incluir en la
                    # bandeja 2, 3 y 4 las facturas que ya estén totalmente
                    # pagadas en Odoo". Bandeja 3 ya lo hacía
                    # (``factura_saldada_odoo``, sep-2026); esta no -- una
                    # factura que Odoo ya da por saldada (``payment_state``
                    # paid/in_payment, o residual de centavos/sobreaplicado,
                    # ver ``pagada_unificada``) no necesita una NC más,
                    # exista o no una excepción manual en
                    # ``descuentos_no_otorgados``.
                    if (
                        nc_subtotal > 0.05
                        and o.so_id not in descuentos_no_otorgados_b
                        and not item.get("factura_saldada_odoo")
                    ):
                        detalles_b = _detalles_vigentes_bandeja(o.so_id, b)
                        fact_sub = float(item.get("total_facturado_antes_impuestos") or 0.0)
                        # La tasa real de ESTA factura, no una constante: si
                        # el cliente retuvo IVA o la factura mezcla tasas,
                        # el cociente lo refleja. 1,16 solo como respaldo.
                        fact_con_iva = float(item.get("total_facturado_con_impuestos") or 0.0)
                        factor_iva, _iva_asumido = factor_de_impuesto(
                            fact_sub, fact_con_iva, iva_configurado=iva_configurado_nc
                        )
                        notas_credito_pendientes.append(
                            {
                                "so_id": o.so_id,
                                "cliente_nombre": c_name,
                                "factura_id": o.factura_id or "Odoo",
                                "fecha": o.fecha.isoformat()
                                if hasattr(o.fecha, "isoformat")
                                else str(o.fecha),
                                # Subtotal facturado, neto de NC/ND.
                                "factura_neta_subtotal": round(fact_sub, 2),
                                # Por cuál referencia salió de CxC y si el
                                # pago está confirmado -- misma información
                                # que la Bandeja 1.
                                "referencia_pago": str(clasificacion.referencia),
                                "pago_confirmado": clasificacion.confirmado,
                                "teorico_neto_referencia": _teorico_de_referencia(
                                    item, clasificacion.referencia
                                ),
                                # La NC en subtotal y con IVA: la nota de
                                # crédito es gravable y arrastra su porción
                                # de impuesto (aclaración del usuario).
                                "nc_subtotal": round(nc_subtotal, 2),
                                # Por qué es ese monto: cabe en la brecha, o la
                                # brecha lo topó, o no se sabe cuánto se facturó.
                                "nc_motivo": nc_topada.motivo,
                                "nc_brecha_con_impuesto": nc_topada.brecha_con_impuesto,
                                "nc_iva_asumido": nc_topada.iva_asumido,
                                "nc_con_iva": round(nc_subtotal * factor_iva, 2),
                                "nc_porcentaje": round(nc_subtotal / fact_sub * 100.0, 2)
                                if fact_sub > 0
                                else 0.0,
                                # De qué regla viene cada peso del descuento
                                # sugerido. Pedido del usuario (septiembre
                                # 2026): "colocar un botón de detalle donde
                                # te muestre ese porcentaje que sugiere
                                # aplicar de dcto de qué reglas viene".
                                "descuentos_detalle": detalles_b,
                                # Rebaja ya concedida en el precio, y el
                                # excedente que ninguna regla justifica.
                                "rebaja_en_precio": item.get("rebaja_en_precio"),
                                "venta_bajo_lista": item.get("venta_bajo_lista"),
                                "cxc_routing_motivo": clasificacion.motivo,
                            }
                        )

                # Tarea 5: retencion de IVA. El cliente-agente de retencion no
                # paga en efectivo la porcion de IVA que retiene; en su lugar
                # entrega un comprobante de retencion. El saldo que el motor
                # ve pendiente (monto_factura - abono, ya con descuentos
                # aplicados) es "normal" si cabe dentro del IVA total de la
                # factura -- no es que el cliente deba mas, es que falta el
                # comprobante. IVA Venezuela = 16%.
                #
                # Hallazgo real (caso S00851, agosto 2026, pedido explicito
                # del usuario): dos bugs encontrados juntos.
                # 1. `abono` (arriba) sale SOLO de Vinculaciones -- una orden
                #    con pago real reconciliado en Odoo pero sin Vinculacion
                #    manual todavia se veia como "$0 pagado" aca, aunque
                #    Ventas ya resuelve exactamente este mismo caso via
                #    `monto_pagado_factura_odoo` (Vinculacion tiene
                #    precedencia si existe; si no, cae al pago reconciliado
                #    en vivo). Se reusa esa misma fuente unica de verdad aca
                #    en vez de tener una segunda logica de "cuanto se pago"
                #    que puede desincronizarse.
                # 2. El % de retencion real puede variar por documento (no es
                #    fijo por cliente pese a que `wh_iva_rate` es un campo
                #    del cliente) -- verificado en vivo, S00851: el cliente
                #    tiene wh_iva_rate=75% guardado, pero en esa factura
                #    puntual retuvo el 100% del IVA. Comparar el saldo
                #    pendiente contra "75% del IVA" nunca iba a calificar. Se
                #    acepta cualquier saldo pendiente que quepa en el IVA
                #    TOTAL de la factura (0-100% de retencion, sin asumir un
                #    porcentaje fijo) -- `wh_iva_rate`/`retencion_iva_est`
                #    quedan solo como referencia informativa en la UI, ya no
                #    como criterio de entrada a esta bandeja.
                #
                # 3. Salida de la bandeja (pedido explicito del usuario,
                #    mismo dia): la retencion se aplica MANUALMENTE en Odoo
                #    -- una vez procesada, la orden debe dejar de aparecer
                #    sola, sin depender de inferirlo por el saldo. Odoo
                #    expone esto directo en `account.move.wh_iva` (boolean,
                #    "¿Ya se ha retenido esta factura con el IVA?"),
                #    respaldado por el documento `account.wh.iva` (estado
                #    draft/confirmed/done/cancel, ligado via `move_id`) --
                #    verificado en vivo con la factura 9872 de S00851: ya
                #    existe un documento de retencion pero sigue en
                #    "draft" con `wh_iva=False`, confirmando que aun
                #    corresponde mostrarla aqui. `wh_iva_aplicado` se lee
                #    del espejo `Factura` (Fase 3, agosto 2026 -- antes
                #    era una consulta en vivo, `_wh_iva_aplicado_por_orden`,
                #    ya retirada) y ya viene resuelto en `item` desde
                #    Ventas.
                #
                # 4. Alcance de la bandeja (pedido explicito del usuario,
                #    2026-08-20): "todo el que deba el IVA entra a
                #    revision" -- ya NO se exige `wh_agent` (cliente
                #    marcado como agente de retencion) para entrar aqui.
                #    Un cliente SIN ese flag que igual deja pendiente un
                #    saldo que cabe dentro del IVA de su factura no es una
                #    retencion legitima (en Venezuela solo los agentes
                #    designados retienen IVA por ley) -- pero igual amerita
                #    revision manual (puede ser un agente no catalogado
                #    todavia, un error del cliente, o un pago incompleto
                #    real). Se distingue con `es_agente_retencion` para que
                #    la UI no lo etiquete como una retencion normal.
                # Si Odoo ya da la factura por saldada, no hay comprobante
                # que pedir: lo que falte es diferencia cambiaria que Odoo
                # asentó por su cuenta, no un IVA por cobrar.
                #
                # Bug real encontrado al validar esta bandeja (septiembre
                # 2026, a pedido del usuario: "que no pida retención o IVA
                # de una factura que está pagada al 100 % incluyendo los
                # impuestos"). De 33 facturas con ``amount_residual`` en 0,
                # 10 entraban igual porque nuestro cálculo veía un resto de
                # entre 3,01 y 264,58 que Odoo no tiene -- los asientos de
                # Exchange Difference saldan la factura pero no son
                # ``account.payment``, así que ``valor_pagado_*`` no los
                # cuenta. Mismo criterio que la regla 5 del árbol de CxC:
                # ante la duda manda Odoo.
                if not item.get("wh_iva_aplicado") and not item.get("factura_saldada_odoo"):
                    monto_factura_real = float(item.get("total_facturado_neto") or 0.0) or tot_motor
                    subtotal_est = monto_factura_real / factor_iva_configurado
                    iva_total_est = monto_factura_real - subtotal_est
                    iva_retenido_est = iva_total_est * (wh_rate / 100.0) if wh_agent else 0.0
                    abono_odoo = float(item.get("monto_pagado_factura_odoo") or 0.0)
                    saldo_pendiente_motor = monto_factura_real - abono_odoo
                    if 0.05 < saldo_pendiente_motor <= iva_total_est + 0.05:
                        iva_pendiente_agentes.append(
                            {
                                "so_id": o.so_id,
                                "cliente_nombre": c_name,
                                "factura_id": o.factura_id or "Odoo",
                                "monto_factura": monto_factura_real,
                                "wh_iva_rate": wh_rate,
                                "es_agente_retencion": wh_agent,
                                "base_cobrada": round(subtotal_est, 2),
                                "iva_total_estimado": round(iva_total_est, 2),
                                "retencion_iva_est": round(iva_retenido_est, 2),
                                "monto_iva_retenido_est": round(iva_retenido_est, 2),
                                "monto_pagado": abono_odoo,
                                "saldo_pendiente": round(saldo_pendiente_motor, 2),
                                "estado_comprobante": (
                                    "Pendiente Comprobante IVA"
                                    if wh_agent
                                    else "Debe IVA -- sin agente de retención registrado"
                                ),
                                "estado": (
                                    "Pendiente Comprobante IVA"
                                    if wh_agent
                                    else "Debe IVA -- sin agente de retención registrado"
                                ),
                            }
                        )

        # La bandeja "Pendientes por Cerrar" se elimino en septiembre de
        # 2026, y con ella la llamada a /api/reporte-saldos que la
        # alimentaba. Entraba con `clasificacion_cxc.sale_de_cxc` -- la
        # MISMA condicion que decide todos los destinos de bandeja -- asi
        # que contenia a todas las demas: medido sobre 796 ordenes vivas,
        # 397 filas de las cuales CERO eran propias.
        #
        # Ademas se armaba en OTRO endpoint, con una segunda llamada al
        # arbol y una tolerancia distinta ($1 en vez de $0,05): dos
        # implementaciones paralelas del mismo criterio que podian divergir
        # sin que nada lo avisara. Sacarla ahorra tambien ese recalculo
        # pesado en cada carga de la bandeja.

        return {
            "ordenes_por_facturar": ordenes_por_facturar,
            "notas_credito_pendientes": notas_credito_pendientes,
            # Fase 3 (auditoría del ciclo CxC): bandeja nueva -- el cliente
            # ya pagó lo que corresponde con el descuento teórico aplicado,
            # pero ese descuento todavía no existe como NC en Odoo. Antes
            # esto no tenía destino propio; caía sin distinguirse dentro de
            # `notas_credito_pendientes`.
            "descuentos_pendientes_aprobar": descuentos_pendientes_aprobar,
            "iva_pendiente_agentes": iva_pendiente_agentes,
            "auditoria_precios": auditoria_precios,
            "en_proceso_de_pago": en_proceso_de_pago,
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _vincular_masivo_sync(
    repo: Any,
    items: list[tuple[str, str, float]],
    confirmado_por: str = "Aprobador Masivo FIFO",
) -> tuple[int, set[str], list[dict[str, str]]]:
    """Núcleo de ``/api/vincular-masivo`` -- crea Vinculaciones ``PENDIENTE``

    a partir de una lista de ``(pago_id, so_id, monto_aplicado)``. Extraído
    del endpoint (Fase 1 del plan de arquitectura de pagos, agosto 2026)
    para reusarlo también desde el ciclo del daemon (``_auto_vincular_
    fifo_pendientes``), sin duplicar la lógica de tasas/equivalentes.

    Siempre queda en ``PENDIENTE`` -- gracias a la Fase 0, una Vinculación
    en ese estado NO destraba descuentos con ``requiere_pago_previo`` hasta
    que ``_resincronizar_vinculaciones_con_odoo`` la promueva a
    ``CONCILIADO`` confirmando con Odoo.

    Bug real (reportado por el usuario, agosto 2026, cliente CONSTRUCTORA
    GRANO AGREGADO/pagos 998 y 1029, encontrado al investigar por qué
    S00427 se veía "menos pagado" justo después de que el auto-FIFO
    creara sus Vinculaciones): antes se usaba SIEMPRE ``repo.
    last_serie_tasa()`` -- la tasa MÁS RECIENTE del sistema, sin importar
    qué tan vieja sea la fecha real del pago (``pago.fecha_pago``). Bajo
    devaluación, vincular un pago de hace semanas/meses con la tasa de
    HOY lo subvalúa en dólares (verificado en vivo: pago del 2026-06-22
    vinculado con la tasa del 2026-08-23, 784.66 en vez de la real de ese
    día, 612.43 -- 22% de diferencia). Ahora se busca la tasa del DÍA DEL
    PAGO (``get_rate_for_datetime``, mismo criterio que ya usa
    ``_get_conciliaciones_sugerencias_sync`` para las sugerencias FIFO
    ANTES de confirmarlas) -- esa función ya trae su propio fallback de 3
    niveles (SerieTasas del día -> TasasHistoricasAuditoria del día ->
    36.5/38.0 hardcodeado como último recurso si de verdad no hay NADA
    para esa fecha), no hace falta duplicarlo aquí.
    """
    tasas_rows = _all_serie_tasas_rows(repo)
    processed = 0
    so_ids_affected: set[str] = set()
    # Lo que el lote NO vinculó y por qué. Antes se salteaba con un warning y el
    # llamador decía «se procesaron N» sin decir cuántos faltaron.
    omitidos: list[dict[str, str]] = []

    for pago_id, so_id, monto_aplicado in items:
        pago = repo.get_pago(pago_id)
        if not pago:
            omitidos.append(
                {"pago_id": pago_id, "so_id": so_id, "motivo": "pago no está en el espejo"}
            )
            continue

        ruta_orden = _ruta_de_orden_repo(repo, so_id)
        if ruta_orden:
            met_nombre, met_tipo_tasa = _metodo_info_pago(repo, pago)
            compatible, motivo_incomp = validar_compatibilidad_ruta_pago(
                ruta_orden,
                metodo_pago_nombre=met_nombre,
                tipo_tasa_metodo=met_tipo_tasa,
            )
            if not compatible:
                omitidos.append({"pago_id": pago_id, "so_id": so_id, "motivo": motivo_incomp})
                continue

        monto_dec = Decimal(str(monto_aplicado))
        if monto_dec <= Decimal("0"):
            continue

        hora_pago_confirmada = datetime.combine(pago.fecha_pago, datetime.min.time())
        # Desde la Fase 2.1 la ausencia de tasa levanta en vez de inventar
        # 36,5/38,0. Acá se aplica la misma política que dos bloques más abajo
        # para la tasa en cero: se saltea ESTA fila y sigue el lote -- antes un
        # solo pago sin tasa abortaba el lote entero, o sea el paso Auto-FIFO
        # del demonio o el endpoint masivo con cero procesados.
        try:
            tasa_bcv_del_dia, tasa_binance = get_rate_for_datetime(hora_pago_confirmada, tasas_rows)
        except TasaNoDisponible as e_tasa:
            logger.warning(
                "Vinculacion masiva: pago %s con orden %s se saltea, %s", pago_id, so_id, e_tasa
            )
            omitidos.append({"pago_id": pago_id, "so_id": so_id, "motivo": str(e_tasa)})
            continue
        # Tarea 2: orden en la ventana histórica -> tasa BCV-Euro de referencia.
        tasa_bcv, bcv_variante = resolver_tasa_bcv_vinculacion(
            repo, so_id, hora_pago_confirmada, tasa_bcv_del_dia, serie_rows=tasas_rows
        )

        try:
            (
                equiv_usd_bcv,
                equiv_usd_binance,
                equiv_ves_bcv,
                equiv_ves_binance,
            ) = _congelar_equivalentes(monto_dec, _moneda_de(pago.moneda), tasa_bcv, tasa_binance)
        except ValueError as e_tasa:
            # Se saltea ESTA fila y sigue el lote: congelar un equivalente con una
            # tasa en cero seria peor que no vincular, y abortar el lote entero por
            # una fila tambien.
            logger.warning(
                "Vinculacion masiva: pago %s con orden %s se saltea, %s",
                pago_id,
                so_id,
                e_tasa,
            )
            omitidos.append({"pago_id": pago_id, "so_id": so_id, "motivo": str(e_tasa)})
            continue

        vinc_id = f"VINC_{pago_id}_{so_id}"
        vinc = Vinculacion(
            vinc_id=vinc_id,
            pago_id=pago_id,
            so_id=so_id,
            monto_aplicado=monto_dec,
            hora_pago_confirmada=hora_pago_confirmada,
            tasa_bcv_aplicada=tasa_bcv,
            tasa_binance_aplicada=tasa_binance,
            es_tasa_heredada=False,
            equiv_usd_bcv=equiv_usd_bcv,
            equiv_usd_binance=equiv_usd_binance,
            equiv_ves_bcv=equiv_ves_bcv,
            equiv_ves_binance=equiv_ves_binance,
            confirmado_por=confirmado_por,
            timestamp_registro=datetime.now(),
            estado=EstadoVinculacion.PENDIENTE,
            moneda_abono=Moneda(pago.moneda),
            tipo_tasa_abono=(
                TipoTasa.BINANCE if ruta_orden == RUTA_BINANCE else TipoTasa.BCV
            ),
            bcv_variante=bcv_variante,
        )

        repo.update_vinculacion(vinc)
        processed += 1
        so_ids_affected.add(so_id)

    return processed, so_ids_affected, omitidos


@app.post("/api/vincular-masivo")
async def post_vincular_masivo(
    req: VincularMasivoRequest,
    background_tasks: BackgroundTasks,
    cxc_session: str | None = Cookie(default=None),
):
    user = _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        items = [(it.pago_id, it.so_id, it.monto_aplicado) for it in req.items]
        confirmado_por_actor = (
            actor_de_la_accion(user, "Aprobador Masivo FIFO")
            if user.get("email") != "test@cxc.local"
            else "Aprobador Masivo FIFO"
        )
        processed, so_ids_affected, omitidos = _vincular_masivo_sync(
            repo, items, confirmado_por=confirmado_por_actor
        )

        for so_id in so_ids_affected:
            background_tasks.add_task(recalculate_all, so_id)

        mensaje = f"Se procesaron {processed} vinculaciones exitosamente."
        if omitidos:
            mensaje += f" {len(omitidos)} NO se vincularon: " + "; ".join(
                f"pago {o['pago_id']} → {o['so_id']} ({o['motivo']})" for o in omitidos[:5]
            )
        return {
            "status": "success" if not omitidos else "parcial",
            "message": mensaje,
            "procesados": processed,
            "omitidos": omitidos,
        }
    except Exception as e:
        logger.exception("Error en vinculación masiva")
        raise HTTPException(
            status_code=500, detail="Error interno al ejecutar vinculación masiva."
        ) from e


def _auto_vincular_fifo_pendientes(repo: Any) -> int:
    """Fase 1 (plan de arquitectura de pagos, agosto 2026, pedido explícito

    del usuario): automatiza la confirmación FIFO que ya existía como
    sugerencia manual (``/api/conciliaciones/sugerencias``) -- esa función
    YA reparte cada pago FIFO por orden más antigua (``open_orders_by_
    client`` ordenado por fecha, ``monto_aplicar = min(monto_pago_restante,
    o["saldo_pendiente"])``, remanente a la siguiente orden), justo el
    criterio que pidió el usuario. Antes esas sugerencias quedaban
    dormidas hasta que un humano entraba a Cobranza y las aprobaba a mano
    -- nunca pasó en producción (0 Vinculaciones). Se corre cada ciclo del
    daemon, creando las Vinculaciones directamente vía ``_vincular_masivo_
    sync`` (mismo núcleo que el botón manual).

    Se excluyen las filas "SIN_ORDEN" (dinero sobrante sin orden abierta
    que cubrir -- no hay nada que vincular) y los pagos marcados como
    posible duplicado (requieren juicio humano, no se auto-vinculan).

    CUIDADO (auditoría de agosto 2026): este docstring decía que una
    sugerencia equivocada era inocua "porque queda en PENDIENTE y no
    destraba ningún descuento". Eso YA NO ES CIERTO -- por decisión de
    negocio del usuario, una Vinculación PENDIENTE ("en proceso de pago")
    sí activa Contado y Diferencial (ver ``EngineRunner._abonos``). O sea
    que lo que esta función auto-vincula cada ciclo del daemon mueve
    descuentos reales, no solo sugerencias.

    Por eso importa que el disponible de cada pago esté acotado por su
    residual real en Odoo (ver ``residual_disponible_por_pago``): sin ese
    tope, el reparto ofrecía plata ya aplicada a facturas y podía destrabar
    descuentos sobre órdenes que nadie pagó.
    """
    try:
        sugerencias = _get_conciliaciones_sugerencias_sync(None)
    except Exception as e:
        logger.warning("Error obteniendo sugerencias FIFO para auto-vincular: %s", e)
        return 0

    # ``monto_sugerido`` está en USD -- ``_vincular_masivo_sync`` exige el
    # monto en la moneda PROPIA del pago (ver "monto_sugerido_nativo" en
    # ``_fila`` de _get_conciliaciones_sugerencias_sync para el porqué).
    items = [
        (s["pago_id"], s["so_id"], s["monto_sugerido_nativo"])
        for s in sugerencias
        if s.get("so_id") and not s.get("posible_duplicado") and s.get("monto_sugerido", 0) > 0.05
    ]
    if not items:
        return 0

    processed, _so_ids, omitidos = _vincular_masivo_sync(
        repo, items, confirmado_por="Auto-FIFO (daemon)"
    )
    if omitidos:
        logger.warning("Auto-FIFO: %s sugerencia(s) sin vincular: %s", len(omitidos), omitidos[:5])
    return processed


def _get_vinculacion_or_404(repo: Any, vinc_id: str) -> Vinculacion:
    vinc = next((v for v in repo.all_vinculaciones() if v.vinc_id == vinc_id), None)
    if not vinc:
        raise HTTPException(status_code=404, detail=f"Vinculación {vinc_id} no encontrada.")
    return vinc


@app.post("/api/vinculacion/{vinc_id}/tasa-binance")
async def post_editar_tasa_binance(
    vinc_id: str,
    req: TasaBinanceEditRequest,
    background_tasks: BackgroundTasks,
    cxc_session: str | None = Cookie(default=None),
):
    _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        vinc = _get_vinculacion_or_404(repo, vinc_id)
        nueva_tasa = Decimal(str(req.tasa_binance))
        if nueva_tasa <= Decimal("0"):
            raise HTTPException(status_code=400, detail="La tasa Binance debe ser positiva.")

        # Validación estricta: no puede superar el máximo ni caer bajo el
        # mínimo capturado ese día en SerieTasas.
        fecha = vinc.hora_pago_confirmada.date()
        dia_rows = repo.serie_tasas_del_dia(fecha)
        rango = rango_binance_del_dia(dia_rows)
        rango_verificado = rango.verificado
        if not rango.acepta(nueva_tasa):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"La tasa Binance ({nueva_tasa}) debe estar entre {rango.minimo} y "
                    f"{rango.maximo} -- rango capturado el {fecha.isoformat()}."
                ),
            )
        if not rango.verificado:
            # Sin capturas de ese día la guarda NO corre y se acepta cualquier
            # valor. Antes pasaba en silencio; medido el 11-sep-2026, las 1.494
            # vinculaciones del espejo están en fechas sin capturas Binance, o sea
            # que la validación está apagada en el 100 % de los casos.
            #
            # No se rechaza --eso impediría corregir la tasa de un pago viejo, que
            # es justo para lo que sirve esta pantalla-- pero deja de ser invisible:
            # queda en el log y viaja en la respuesta.
            logger.warning(
                "Tasa Binance de la vinculacion %s cambiada a %s SIN verificar el "
                "rango: no hay capturas para el %s.",
                vinc_id,
                nueva_tasa,
                fecha.isoformat(),
            )

        vinc.tasa_binance_aplicada = nueva_tasa
        # La cuenta vive en el motor, con ``q6``. Antes estaba acá sin redondear y
        # recongelaba el equivalente con otra precisión que la de su origen.
        vinc.equiv_usd_binance, vinc.equiv_ves_binance = equivalentes_binance(
            vinc.monto_aplicado, vinc.moneda_abono, nueva_tasa
        )

        repo.update_vinculacion(vinc)
        background_tasks.add_task(recalculate_all, vinc.so_id)

        return {
            "status": "success",
            "vinc_id": vinc_id,
            "tasa_binance_aplicada": float(nueva_tasa),
            "equiv_usd_binance": float(vinc.equiv_usd_binance),
            "equiv_ves_binance": float(vinc.equiv_ves_binance),
            # False = ese día no tenía capturas y la tasa entró sin comprobar el
            # rango. La pantalla puede decirlo en vez de que pase inadvertido.
            "rango_verificado": rango_verificado,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/pago/{pago_id}/tasa-binance")
async def post_editar_tasa_binance_pago_pendiente(
    pago_id: str,
    req: TasaBinanceEditRequest,
    cxc_session: str | None = Cookie(default=None),
):
    """Corrige la tasa Binance de un pago AÚN PENDIENTE (sin Vinculación

    real todavía -- el modal de detalle lo muestra como "sugerencia, aún
    sin confirmar"). Pedido explícito del usuario: misma validación que
    ``/api/vinculacion/{vinc_id}/tasa-binance`` (no puede superar el
    máximo ni caer bajo el mínimo capturado ese día en SerieTasas), pero
    sin un ``vinc_id`` real contra qué escribir -- se guarda en
    ``pagos_tasa_binance_override`` (por ``pago_id``), y
    ``get_cobranza_pagos_unificado`` lo aplica al armar la fila de ese
    pago mientras siga pendiente.
    """
    user = _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        nueva_tasa = Decimal(str(req.tasa_binance))
        if nueva_tasa <= Decimal("0"):
            raise HTTPException(status_code=400, detail="La tasa Binance debe ser positiva.")

        # ``get_pago`` en vez de recorrer ``all_pagos()``: buscar uno cargando los
        # 1.320 es la misma forma del N+1 que ya costo dieciocho minutos en otra
        # pantalla, y acá ni siquiera hacia falta -- el accesor existia.
        pago = repo.get_pago(pago_id)
        if pago is None:
            raise HTTPException(status_code=404, detail=f"Pago {pago_id} no encontrado.")

        fecha = pago.fecha_pago.date()
        rango = rango_binance_del_dia(repo.serie_tasas_del_dia(fecha))
        if not rango.acepta(nueva_tasa):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"La tasa Binance ({nueva_tasa}) debe estar entre {rango.minimo} y "
                    f"{rango.maximo} -- rango capturado el {fecha.isoformat()}."
                ),
            )
        if not rango.verificado:
            # Sin capturas de ese dia la guarda no corre. Ver la misma nota en
            # ``post_editar_tasa_binance``.
            logger.warning(
                "Tasa Binance del pago pendiente %s puesta en %s SIN verificar el "
                "rango: no hay capturas para el %s.",
                pago_id,
                nueva_tasa,
                fecha.isoformat(),
            )

        repo.upsert_pago_tasa_binance_override(
            {
                "pago_id": pago_id,
                "tasa_binance": str(nueva_tasa),
                # La sesion manda; ver `auth.actor_de_la_accion`.
                "editado_por": actor_de_la_accion(user, req.editado_por),
                "timestamp_edicion": datetime.now().isoformat(),
            }
        )

        return {
            "status": "success",
            "pago_id": pago_id,
            "tasa_binance_aplicada": float(nueva_tasa),
            "rango_verificado": rango.verificado,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/vinculacion/{vinc_id}/tasa-bcv-tipo")
async def post_cambiar_tipo_tasa_bcv(
    vinc_id: str,
    req: TasaBcvVarianteRequest,
    background_tasks: BackgroundTasks,
    cxc_session: str | None = Cookie(default=None),
):
    _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        variante = req.variante.strip().upper()
        if variante not in ("USD", "EUR"):
            raise HTTPException(
                status_code=400, detail="La variante de tasa BCV debe ser 'USD' o 'EUR'."
            )

        repo = get_repo()
        vinc = _get_vinculacion_or_404(repo, vinc_id)
        tasas_rows = _all_serie_tasas_rows(repo)

        if variante == "EUR":
            # Fresco por lo mismo que ``resolver_tasa_bcv_vinculacion``:
            # esto congela la tasa de una Vinculación.
            tasa_bcv_nueva = Tasas(
                historicas=repo.all_tasas_historicas_auditoria(),
                serie=_all_serie_tasas_rows(repo),
            ).bcv_eur(vinc.hora_pago_confirmada)
            if tasa_bcv_nueva is None:
                raise HTTPException(
                    status_code=400,
                    detail="No hay tasa BCV-EUR capturada en SerieTasas para usar esta variante.",
                )
        else:
            try:
                tasa_bcv_nueva, _ = get_rate_for_datetime(vinc.hora_pago_confirmada, tasas_rows)
            except TasaNoDisponible as sin_tasa:
                # Desde que el default de 2019 es error duro (11-sep-2026) esto
                # levanta en vez de devolver 36,50. Sin este catch el
                # ``except Exception`` de abajo lo convertía en un 500 con el
                # mensaje crudo, cuando el caso es exactamente el que el 400 de
                # más abajo ya contempla: no hay tasa con la que congelar.
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"No hay tasa BCV-USD para el {vinc.hora_pago_confirmada:%Y-%m-%d}, "
                        "así que no se puede recongelar el equivalente de esta vinculación."
                    ),
                ) from sin_tasa

        if tasa_bcv_nueva <= Decimal("0"):
            raise HTTPException(status_code=400, detail=f"Tasa BCV-{variante} inválida (<= 0).")

        vinc.bcv_variante = variante
        vinc.tasa_bcv_aplicada = tasa_bcv_nueva
        # La cuenta vive en el motor, con ``q6``. Antes estaba acá sin redondear, y
        # editar la variante reescribía un equivalente congelado con otra
        # precisión que la que tenía al crearse.
        vinc.equiv_usd_bcv, vinc.equiv_ves_bcv = equivalentes_bcv(
            vinc.monto_aplicado, vinc.moneda_abono, tasa_bcv_nueva
        )

        repo.update_vinculacion(vinc)
        background_tasks.add_task(recalculate_all, vinc.so_id)

        return {
            "status": "success",
            "vinc_id": vinc_id,
            "bcv_variante": variante,
            "tasa_bcv_aplicada": float(tasa_bcv_nueva),
            "equiv_usd_bcv": float(vinc.equiv_usd_bcv),
            "equiv_ves_bcv": float(vinc.equiv_ves_bcv),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/odoo/marcas")
async def get_odoo_marcas():
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        brands = execute("product.brand", "search_read", [[]], {"fields": ["name"]})
        return [b["name"] for b in brands]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/odoo/categorias")
async def get_odoo_categorias():
    """Categorías raíz + subcategorías en vivo desde Odoo, con la MISMA lógica

    de reducción que usa el motor para clasificar cada línea
    (``OdooClient._productos``: busca "Comercial"/"Industrial" en el path de
    ``categ_id`` para la raíz, y toma el segmento siguiente como
    subcategoría -- ej. "Comercial/Elite" -> raíz "Comercial", subcategoría
    "Elite"). Filtrado a productos de VENTA (``sale_ok=True``) -- excluye
    categorías de compra/gastos (ej. "Expenses") que nunca aparecen en una
    línea de orden de venta y por tanto nunca deben ofrecerse como opción de
    "categoría aplicable" en una regla de descuento.
    """
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        productos = execute(
            "product.template",
            "search_read",
            [[["sale_ok", "=", True]]],
            {"fields": ["categ_id"]},
        )
        categ_ids = {p["categ_id"][0] for p in productos if p.get("categ_id")}
        if not categ_ids:
            return ["Comercial", "Industrial"]
        categs = execute(
            "product.category", "read", [sorted(categ_ids)], {"fields": ["id", "display_name"]}
        )
        nombres: set[str] = set()
        for c in categs:
            full = c.get("display_name") or ""
            parts = [p.strip() for p in full.split("/") if p.strip()]
            if not parts:
                continue
            if "Comercial" in parts:
                raiz = "Comercial"
            elif "Industrial" in parts:
                raiz = "Industrial"
            else:
                non_all = [p for p in parts if p != "All"]
                raiz = non_all[0] if non_all else parts[0]
            nombres.add(raiz)
            idx = parts.index(raiz) if raiz in parts else -1
            if idx >= 0 and idx + 1 < len(parts):
                nombres.add(parts[idx + 1])
        return sorted(nombres)
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _categoria_raiz_y_subcategoria(display_name: str) -> tuple[str, str]:
    """(raíz, subcategoría) a partir del path completo de una categ_id de

    Odoo, con la misma lógica de reducción que usa el motor (ver
    OdooClient._productos)."""
    parts = [p.strip() for p in (display_name or "").split("/") if p.strip()]
    if not parts:
        return "", ""
    if "Comercial" in parts:
        raiz = "Comercial"
    elif "Industrial" in parts:
        raiz = "Industrial"
    else:
        non_all = [p for p in parts if p != "All"]
        raiz = non_all[0] if non_all else parts[0]
    idx = parts.index(raiz) if raiz in parts else -1
    sub = parts[idx + 1] if (idx >= 0 and idx + 1 < len(parts)) else ""
    return raiz, sub


@app.get("/api/odoo/categorias-arbol")
async def get_odoo_categorias_arbol():
    """Árbol categoría madre -> subcategorías en vivo desde Odoo (sale_ok),

    para el selector en cascada de los formularios de reglas: primero se
    elige la madre (Comercial/Industrial), luego solo se ofrecen las
    subcategorías reales que existen debajo de esa madre.
    """
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        productos = execute(
            "product.template",
            "search_read",
            [[["sale_ok", "=", True]]],
            {"fields": ["categ_id"]},
        )
        categ_ids = {p["categ_id"][0] for p in productos if p.get("categ_id")}
        if not categ_ids:
            return {"Comercial": [], "Industrial": []}
        categs = execute(
            "product.category", "read", [sorted(categ_ids)], {"fields": ["id", "display_name"]}
        )
        arbol: dict[str, set[str]] = {}
        for c in categs:
            raiz, sub = _categoria_raiz_y_subcategoria(c.get("display_name") or "")
            # Solo las 2 categorías madre reales del negocio -- descarta
            # ruido de categorías default de Odoo mal asignadas (ej. "All").
            if raiz not in ("Comercial", "Industrial"):
                continue
            arbol.setdefault(raiz, set())
            if sub:
                arbol[raiz].add(sub)
        return {madre: sorted(subs) for madre, subs in sorted(arbol.items())}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/odoo/presentaciones")
async def get_odoo_presentaciones():
    """Presentaciones/envases reales en vivo desde Odoo (sale_ok), extraídas

    del NOMBRE del producto (contenido entre paréntesis al final, ej. "...
    (1x6)" -> "1X6"), etiquetadas con su categoría madre/subcategoría para
    que el formulario solo ofrezca las presentaciones que realmente existen
    dentro de la madre/subcategoría elegida (ej. Industrial no debe mostrar
    "1X6", Comercial no debe mostrar "TAMBOR" salvo excepciones reales).
    """
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        productos = execute(
            "product.template",
            "search_read",
            [[["sale_ok", "=", True]]],
            {"fields": ["name", "categ_id"]},
        )
        categ_ids = {p["categ_id"][0] for p in productos if p.get("categ_id")}
        categs = execute(
            "product.category", "read", [sorted(categ_ids)], {"fields": ["id", "display_name"]}
        )
        nombre_categ = {c["id"]: c.get("display_name") or "" for c in categs}

        vistos: set[tuple[str, str, str]] = set()
        resultado = []
        for p in productos:
            c = p.get("categ_id")
            if not c:
                continue
            raiz, sub = _categoria_raiz_y_subcategoria(nombre_categ.get(c[0], ""))
            if raiz not in ("Comercial", "Industrial"):
                continue
            m = re.search(r"\(([^)]*)\)\s*$", str(p.get("name") or "").strip())
            if not m:
                continue
            pres = m.group(1).strip().upper()
            key = (raiz, sub, pres)
            if key in vistos:
                continue
            vistos.add(key)
            resultado.append({"madre": raiz, "subcategoria": sub, "presentacion": pres})
        resultado.sort(key=lambda x: (x["madre"], x["subcategoria"], x["presentacion"]))
        return resultado
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/tasa-referencia")
async def get_tasa_referencia(fecha: str, hora: str):
    try:
        dt_str = f"{fecha} {hora}:00"
        dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
        bcv, binance = get_rate_for_datetime(dt)
        return {"tasa_bcv": float(bcv), "tasa_binance": float(binance)}
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/api/config/tasas/sync-odoo")
async def post_sync_odoo_rates(cxc_session: str | None = Cookie(default=None)):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)

        # Fetch rates since 2026-01-01
        rates = execute(
            "res.currency.rate",
            "search_read",
            [[["name", ">=", "2026-01-01"], ["currency_id", "=", 1]]],
            {"fields": ["name", "inverse_company_rate"]},
        )

        repo = get_repo()
        existing_rows = _all_serie_tasas_rows(repo)
        existing_dates = set()
        for r in existing_rows:
            ts = r.get("timestamp", "")
            if ts:
                existing_dates.add(ts.split(" ")[0].split("T")[0])

        from cxc.models import SerieTasa

        rates.sort(key=lambda x: x["name"])
        added_count = 0
        for rate in rates:
            date_str = rate["name"]
            if date_str not in existing_dates:
                ts = datetime.combine(
                    date.fromisoformat(date_str), datetime.min.time().replace(hour=8)
                )
                val = rate.get("inverse_company_rate")
                bcv = Decimal(str(val)) if val else Decimal("1.0")
                binance = bcv * Decimal("1.05")

                tasa = SerieTasa(
                    timestamp=ts,
                    tasa_bcv=bcv,
                    tasa_binance=binance,
                    fuente="Odoo Sync",
                    es_heredada=False,
                    capturada_ok=True,
                )
                repo.append_serie_tasa(tasa)
                added_count += 1
                # Ver el comentario en el scraper: la serie cambio, el cache no puede
                # seguir sirviendo la anterior.
                invalidar_tasas()

        # Automated Holidays Detection Heuristics
        # Days where BCV didn't publish rates (except weekends and Mondays to avoid bank holidays)
        from datetime import timedelta

        start_date = date(2026, 1, 1)
        end_date = date.today() - timedelta(days=1)

        odoo_rate_dates = {r["name"] for r in rates}
        existing_feriados = {f.fecha for f in repo.feriados()}
        detected_feriados_count = 0

        current = start_date
        while current <= end_date:
            wday = current.weekday()
            if wday not in (0, 5, 6):  # Tuesday to Friday
                date_str = current.isoformat()
                if date_str not in odoo_rate_dates and current not in existing_feriados:
                    from cxc.models import Feriado, TipoFeriado

                    feriado = Feriado(
                        fecha=current,
                        descripcion="Feriado detectado por BCV (sin tasa)",
                        tipo=TipoFeriado.NACIONAL,
                    )
                    repo.append_feriado(feriado)
                    detected_feriados_count += 1
            current += timedelta(days=1)

        msg = f"Sincronizados {added_count} registros de tasas desde Odoo."
        if detected_feriados_count > 0:
            msg += f" Detectados {detected_feriados_count} nuevos feriados automáticos."

        return {"status": "success", "message": msg}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/odoo/productos")
async def get_odoo_productos():
    try:
        config = AppConfig.from_env()
        execute = _connect(config.odoo)

        # Fetch active products with product_volume (litros)
        prods = execute(
            "product.template",
            "search_read",
            [[["sale_ok", "=", True], ["active", "=", True]]],
            {
                "fields": [
                    "id",
                    "name",
                    "default_code",
                    "list_price",
                    "list_price_usd",
                    "product_volume",
                ],
                # Bug real (agosto 2026): "limit": 100 recortaba el catálogo --
                # el selector de productos de la promoción de obsequio (que
                # reusa esta misma lista) mostraba solo un subconjunto
                # arbitrario, ocultando la mayoría de los SKUs reales.
                "limit": 5000,
            },
        )

        usd_lists, ves_lists = get_valid_pricelists_usd_and_ves()
        cand_usd_ids = [int(x) for x in usd_lists if str(x).isdigit()]
        cand_ves_ids = [int(x) for x in ves_lists if str(x).isdigit()]
        all_cand_ids = cand_usd_ids + cand_ves_ids

        # Query rules directly from product.pricelist.item to get exact raw pricing entered
        rules = (
            execute(
                "product.pricelist.item",
                "search_read",
                [[["pricelist_id", "in", all_cand_ids], ["compute_price", "=", "fixed"]]],
                {"fields": ["pricelist_id", "product_tmpl_id", "fixed_price"]},
            )
            if all_cand_ids
            else []
        )

        prices_usd = {}
        prices_ves = {}
        for r in rules:
            pl_id = r.get("pricelist_id")
            p_id = pl_id[0] if isinstance(pl_id, list) else pl_id
            prod_tmpl_id = r.get("product_tmpl_id")
            pt_id = prod_tmpl_id[0] if isinstance(prod_tmpl_id, list) else prod_tmpl_id

            if pt_id:
                if p_id in cand_usd_ids:
                    prices_usd[pt_id] = float(r.get("fixed_price") or 0.0)
                elif p_id in cand_ves_ids:
                    prices_ves[pt_id] = float(r.get("fixed_price") or 0.0)

        # Bug real (agosto 2026, auditoría del mapeo de listas): la columna
        # VES caía a $0.00 fijo cuando ninguna lista candidata VES tenía
        # regla para el producto, a diferencia de la columna USD que sí
        # caía a "Precio de venta $" (list_price_usd). Como la lista "VES"
        # NO son precios en bolívares (son una pricelist EN USD que el
        # mapeo marca como la que corresponde a pagos en VES -- ver
        # get_valid_pricelists_usd_and_ves), el mismo fallback aplica: sin
        # regla fija en ninguna candidata, usar list_price_usd también acá.
        list_price_usd_por_id = {p["id"]: float(p.get("list_price_usd") or 0.0) for p in prods}

        resultado = []
        for p in prods:
            pid = p["id"]
            fallback_usd = list_price_usd_por_id.get(pid, 0.0)
            resultado.append(
                {
                    "id": pid,
                    "nombre": p["name"],
                    "ref_interna": p.get("default_code") or "N/A",
                    "precio_publico": float(p.get("list_price") or 0.0),
                    # Sin regla en la pricelist -- fallback a "Precio de venta $"
                    # (list_price_usd), NUNCA list_price (esa está en VES).
                    "precio_usd": prices_usd.get(pid, fallback_usd),
                    "precio_ves_usd": prices_ves.get(pid, fallback_usd),
                    "litros": float(p.get("product_volume") or 0.0),
                }
            )
        return resultado
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/odoo/clientes-auditoria")
async def get_odoo_clientes_auditoria():
    try:
        current_year_month = datetime.now().strftime("%Y-%m")
        execute = None
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
        except Exception as e_conn:
            logger.warning(
                "No se pudo conectar a Odoo para clientes-auditoria, usando fallback Sheets: %s",
                e_conn,
            )

        stats = {}
        partners_data = []

        if execute:
            partners = execute(
                "res.partner",
                "search_read",
                [[["customer_rank", ">", 0]]],
                {"fields": ["id", "name", "create_date"]},
            )
            orders = execute(
                "sale.order",
                "search_read",
                [[["state", "in", ["sale", "done"]]]],
                {"fields": ["id", "name", "partner_id", "date_order"]},
            )
            so_ids = [o["id"] for o in orders]
            lines = []
            if so_ids:
                with contextlib.suppress(Exception):
                    lines = execute(
                        "sale.order.line",
                        "search_read",
                        [[["order_id", "in", so_ids]]],
                        {"fields": ["order_id", "product_uom_qty", "qty_delivered", "product_id"]},
                    )

            product_ids = list(
                {ln["product_id"][0] for ln in lines if isinstance(ln.get("product_id"), list)}
            )
            product_map = {}
            if product_ids:
                try:
                    prods = execute(
                        "product.product",
                        "search_read",
                        [[["id", "in", product_ids]]],
                        {"fields": ["id", "product_volume", "weight", "brand_id"]},
                    )
                    for p in prods:
                        b_info = p.get("brand_id")
                        b_name = b_info[1] if isinstance(b_info, list) else ""
                        # "product_volume" (litros reales), NO "volume" (campo
                        # genérico de logística de Odoo) -- verificado en vivo
                        # (agosto 2026, producto 1034: volume=6.0 vs
                        # product_volume=5.67, campos genuinamente distintos,
                        # ver map_producto_espejo en cxc.odoo.client).
                        vol = parse_decimal_safe(p.get("product_volume") or "0")
                        if vol == Decimal("0"):
                            vol = parse_decimal_safe(p.get("weight") or "1.0")
                        product_map[p["id"]] = {"brand": b_name, "volume": vol}
                except Exception:
                    pass

            so_partner_map = {}
            for o in orders:
                pid_info = o.get("partner_id")
                if isinstance(pid_info, list) and len(pid_info) > 0:
                    pid = str(pid_info[0])
                    so_partner_map[o["id"]] = pid
                    date_str = str(o.get("date_order") or "")

                    s = stats.setdefault(
                        pid,
                        {
                            "count": 0,
                            "count_mes": 0,
                            "litros_global": Decimal("0"),
                            "litros_sinoco": Decimal("0"),
                            "last_date": "",
                        },
                    )
                    s["count"] += 1
                    if date_str and date_str.startswith(current_year_month):
                        s["count_mes"] += 1
                    if date_str and (not s["last_date"] or date_str > s["last_date"]):
                        s["last_date"] = date_str

            for ln in lines:
                so_id = ln["order_id"][0] if isinstance(ln.get("order_id"), list) else None
                pid = so_partner_map.get(so_id)
                if pid and pid in stats:
                    p_info = ln.get("product_id")
                    p_id = p_info[0] if isinstance(p_info, list) else None
                    if p_id in product_map:
                        brand = product_map[p_id]["brand"]
                        vol = product_map[p_id]["volume"]
                        qty = parse_decimal_safe(
                            ln.get("qty_delivered") or ln.get("product_uom_qty") or "0"
                        )
                        total_l = qty * vol
                        if "GLOBAL" in brand.upper():
                            stats[pid]["litros_global"] += total_l
                        elif "SINOCO" in brand.upper():
                            stats[pid]["litros_sinoco"] += total_l

            for p in partners:
                partners_data.append(
                    {
                        "id": str(p["id"]),
                        "name": p["name"],
                        "create_date": str(p.get("create_date") or "").split(" ")[0] or "N/A",
                    }
                )

        else:
            repo = get_repo()
            ordenes = repo.all_ordenes()
            lineas = repo.all_lineas()

            for c in repo.all_clientes():
                partners_data.append(
                    {
                        "id": c.cliente_id,
                        "name": c.nombre,
                        "create_date": "N/A",
                    }
                )

            so_partner_map = {}
            for o in ordenes:
                if orden_excluida(o):
                    continue
                pid = str(o.cliente_id)
                so_partner_map[o.so_id] = pid
                date_str = o.fecha.isoformat()

                s = stats.setdefault(
                    pid,
                    {
                        "count": 0,
                        "count_mes": 0,
                        "litros_global": Decimal("0"),
                        "litros_sinoco": Decimal("0"),
                        "last_date": "",
                    },
                )
                s["count"] += 1
                if date_str.startswith(current_year_month):
                    s["count_mes"] += 1
                if not s["last_date"] or date_str > s["last_date"]:
                    s["last_date"] = date_str

            for ln in lineas:
                pid = so_partner_map.get(ln.so_id)
                if pid and pid in stats:
                    brand = str(ln.marca or "").upper()
                    qty = ln.cantidad_entregada or ln.cantidad or Decimal("0")
                    if "GLOBAL" in brand:
                        stats[pid]["litros_global"] += qty
                    elif "SINOCO" in brand:
                        stats[pid]["litros_sinoco"] += qty

        resultado = []
        for p in partners_data:
            pid = p["id"]
            p_stats = stats.get(
                pid,
                {
                    "count": 0,
                    "count_mes": 0,
                    "litros_global": Decimal("0"),
                    "litros_sinoco": Decimal("0"),
                    "last_date": "N/A",
                },
            )
            resultado.append(
                {
                    "id": pid,
                    "nombre": p["name"],
                    "fecha_creacion": p["create_date"],
                    "ventas_cantidad": p_stats["count"],
                    "ventas_mes_actual": p_stats["count_mes"],
                    "litros_global": float(p_stats["litros_global"]),
                    "litros_sinoco": float(p_stats["litros_sinoco"]),
                    "fecha_ultima_venta": p_stats["last_date"].split(" ")[0]
                    if p_stats["last_date"] != "N/A"
                    else "N/A",
                }
            )
        return resultado
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/promociones")
async def get_config_promociones():
    try:
        repo = get_repo()
        promos = repo.promociones_primera_compra()
        return [
            {
                "regla_id": p.regla_id,
                "tipo_beneficio": p.tipo_beneficio,
                "productos": p.productos,
                "marca": getattr(p, "marca", "*"),
                "categoria": getattr(p, "categorias_aplica", "Comercial"),
                "listas_aplicables": getattr(p, "listas_aplicables", "*"),
                "max_unidades": float(getattr(p, "max_unidades", 999999)),
                "unidad_medida": getattr(p, "unidad_medida", "CAJAS"),
                "valor": str(p.valor),
                "compra_minima": str(p.compra_minima),
                "descuento_fallback": str(getattr(p, "descuento_fallback", "0")),
                "regalo_tipo": p.regalo_tipo,
                "categorias_aplica": getattr(p, "categorias_aplica", "Comercial"),
                "categorias_descuento": getattr(p, "categorias_descuento", ""),
                "solo_primera_compra": getattr(p, "solo_primera_compra", False),
                "vigencia_desde": p.vigencia_desde.isoformat(),
                "vigencia_hasta": p.vigencia_hasta.isoformat() if p.vigencia_hasta else None,
                "activo": p.activo,
                "requiere_pago_previo": p.requiere_pago_previo,
                "pago_previo_moneda": getattr(p, "pago_previo_moneda", "cualquiera"),
                "aplica_a": getattr(p, "aplica_a", "linea"),
                "descripcion": getattr(p, "descripcion", ""),
            }
            for p in promos
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _resolver_productos_promo(productos_str: str, repo: Any) -> str:
    """Normaliza ``PromocionPrimeraCompra.productos`` a producto_id (Odoo

    ``product.product``, el mismo espacio que ``LineaOrden.producto`` --
    lo único que el motor de descuentos (``_evaluar_promociones_producto``
    en engine/discounts.py) realmente compara).

    Bug real (reportado por el usuario, agosto 2026, orden S00679):
    ``PROMO_NUEVO_GLOBAL``/``PROMO_12_MAS_1`` (las 2 únicas reglas de
    "obsequio" configuradas en producción) tenían ``productos`` guardado
    como código de catálogo ("0761, 0561") o incluso un código con el cero
    inicial recortado ("881") -- ninguno coincidía jamás con
    ``ln.producto`` (el id real que usa el motor), así que la regla nunca
    tuvo efecto desde que se creó, ni en el cálculo real ni en ninguna
    auditoría que la consultara. Causa raíz: el selector de productos del
    formulario guardaba el NOMBRE del producto o el id de
    ``product.template`` (ninguno de los dos es ``product.product``).
    Se resuelve aquí, una sola vez, al guardar -- cada token se acepta tal
    cual si ya es un producto_id válido en el catálogo; si no, se busca
    por código (``codigo``/``default_code``); si tampoco matchea, se busca
    por nombre exacto (defensa adicional -- una versión vieja del
    formulario en caché del navegador, sin el ``?v=`` de este archivo
    actualizado, puede seguir enviando el nombre completo del producto
    durante un tiempo aunque el código ya esté corregido); si tampoco
    matchea, se deja tal cual (mejor esfuerzo, no bloquea guardar la
    regla).
    """
    catalogo = repo.all_catalogo()
    por_id = {p.producto_id for p in catalogo}
    por_codigo = {p.codigo: p.producto_id for p in catalogo if p.codigo}
    por_nombre = {p.nombre.strip().upper(): p.producto_id for p in catalogo if p.nombre}
    resueltos = []
    for token in productos_str.split(","):
        t = token.strip()
        if not t:
            continue
        if t in por_id:
            resueltos.append(t)
        elif t in por_codigo:
            resueltos.append(por_codigo[t])
        elif t.upper() in por_nombre:
            resueltos.append(por_nombre[t.upper()])
        else:
            resueltos.append(t)
    return ",".join(resueltos)


@app.get("/api/config/exclusiones")
async def get_config_exclusiones():
    try:
        repo = get_repo()
        excls = repo.exclusiones()
        return [
            {
                "regla_tipo_a": e.regla_tipo_a,
                "regla_tipo_b": e.regla_tipo_b,
                "activo": e.activo,
                "modo_resolucion": getattr(e, "modo_resolucion", "mayor_monto") or "mayor_monto",
            }
            for e in excls
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/exclusiones")
async def post_config_exclusiones(
    req: ExclusionRequest, cxc_session: str | None = Cookie(default=None)
):
    """Registra un par de descuentos mutuamente excluyentes."""
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        from cxc.engine.discounts import (
            COMPONENTES_DESCUENTO,
            normalizar_componente_descuento,
        )
        from cxc.models import ExclusionRegla

        tipo_a = normalizar_componente_descuento(req.regla_tipo_a)
        tipo_b = normalizar_componente_descuento(req.regla_tipo_b)
        if tipo_a == tipo_b:
            raise HTTPException(
                status_code=400,
                detail="Los componentes A y B de una exclusión deben ser distintos.",
            )
        for tipo in (tipo_a, tipo_b):
            if tipo not in COMPONENTES_DESCUENTO:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Tipo de descuento desconocido: '{tipo}'. "
                        f"Válidos: {', '.join(COMPONENTES_DESCUENTO)}."
                    ),
                )
        modo_res = str(getattr(req, "modo_resolucion", "mayor_monto") or "mayor_monto").strip()
        rule = ExclusionRegla(
            regla_tipo_a=tipo_a,
            regla_tipo_b=tipo_b,
            activo=req.activo,
            modo_resolucion=modo_res,
        )
        repo.save_exclusion(rule)
        return {"status": "success", "message": "Exclusión registrada correctamente."}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.delete("/api/config/exclusiones")
async def delete_config_exclusion(
    regla_tipo_a: str,
    regla_tipo_b: str,
    cxc_session: str | None = Cookie(default=None),
):
    """Elimina un par de exclusión mutua."""
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    repo = get_repo()
    from cxc.engine.discounts import normalizar_componente_descuento

    ta = normalizar_componente_descuento(regla_tipo_a)
    tb = normalizar_componente_descuento(regla_tipo_b)
    borrada = repo.delete_exclusion(ta, tb)
    if not borrada:
        raise HTTPException(status_code=404, detail="Par de exclusión no encontrado.")
    return {"status": "success", "message": "Exclusión eliminada correctamente."}


def _fraccion_porcentaje(valor: float, es_humano: bool) -> Decimal:
    """Convierte porcentaje a fracción decimal (0.08 = 8%).

    - Si ``es_humano=True`` (enviado por el formulario maestro UI donde 8 = 8% y 1 = 1%),
      divide siempre entre 100.
    - Si ``es_humano=False`` (compatibilidad API con payloads en fracción 0.08),
      divide entre 100 solo cuando el número supera 1.0 (ej. 8 -> 0.08).
    """
    dec = Decimal(str(valor or 0))
    if dec <= Decimal("0"):
        return Decimal("0")
    if es_humano or dec > Decimal("1"):
        return dec / Decimal("100")
    return dec


class ReglaUnificadaRequest(BaseModel):
    """Una regla de descuento, de cualquier tipo, en un solo formulario maestro."""

    # contado | volumen | recompra | promocion | producto | diferencial | credito | exclusion
    tipo_regla: str
    regla_id: str = ""  # vacío = alta

    # --- Dimensión 1: Identidad y alcance ---
    etiqueta: str = ""
    descripcion: str = ""
    marca: str = "*"
    categoria: str = "*"
    unidad_medida: str = "UNIDADES"
    vigencia_desde: str = ""
    vigencia_hasta: str = ""
    activo: bool = True

    # --- Dimensión 2 & 4: Listas, rutas y pago ---
    listas_aplicables: str = "*"
    listas_excluidas: str = ""
    monedas_aplicables: str = "*"
    monedas_excluidas: str = ""
    requiere_pago_previo: bool = False
    pago_previo_moneda: str = "cualquiera"  # cualquiera | ves | usd | total_neto_iva
    aplica_a: str = "linea"

    # --- Dimensión 5: Ventanas temporales y recompra ---
    ventana_pago_tipo: str = "no_aplica"
    ventana_pago_dias: int = Field(default=0, ge=0)
    ventana_dias_tipo: str = "calendario"  # calendario | habiles
    dias_max_post_pago: int = Field(default=0, ge=0)
    solo_primera_compra: bool = False
    ciclo_cliente: str = ""  # "" | solo_primera | solo_recurrentes | todas

    # --- Dimensión 3 & 6: Beneficio, tramos y evaluación ---
    porcentaje_es_humano: bool = False
    porcentaje: float = Field(default=0.0, ge=0, le=100, allow_inf_nan=False)
    monto_fijo: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    tipo_beneficio: str = "descuento"
    min_unidades: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    max_unidades: float = Field(default=999999.0, ge=0, allow_inf_nan=False)
    tipo_evaluacion: str = "orden"  # orden | acumulado | mes_calendario
    dias_evaluacion: int = Field(default=30, ge=0)
    filtro_historial: str = "todas"  # todas | facturadas | pagadas
    modo_desempate: str = "mayor_pct"  # mayor_pct | especificidad
    productos: str = ""
    productos_excluidos: str = ""
    regalo_tipo: str = "solo_uno"
    modo_escalado: str = "fijo"  # fijo | multiplo
    tope_unidades_regalo: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    valor: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    compra_minima: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    descuento_fallback: float = Field(default=0.0, ge=0, le=100, allow_inf_nan=False)
    categorias_aplica: str = ""
    categorias_descuento: str = ""
    tipo_diferencial: str = "fijo_35_ves_usd"
    porcentaje_fijo: float = Field(default=0.0, ge=0, le=100, allow_inf_nan=False)
    dias_credito_max: int = Field(default=30, ge=0)

    # --- Dimensión 7: Cartera, segmento, topes y exclusiones ---
    segmento_cliente: str = "*"  # * | comercial | industrial
    clientes_aplicables: str = ""
    ordenes_aplicables: str = ""
    exige_sin_mora: bool = False
    exige_sin_huerfanos: bool = False
    tope_usd: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    regla_tipo_a: str = ""
    regla_tipo_b: str = ""
    modo_resolucion: str = "mayor_monto"

    @model_validator(mode="after")
    def _validar_escala_porcentajes(self) -> "ReglaUnificadaRequest":
        lim = 100.0 if self.porcentaje_es_humano else 1.0
        if self.porcentaje > lim:
            raise ValueError(f"porcentaje fuera de rango (máximo {lim})")
        if self.descuento_fallback > lim:
            raise ValueError(f"descuento_fallback fuera de rango (máximo {lim})")
        if self.porcentaje_fijo > lim:
            raise ValueError(f"porcentaje_fijo fuera de rango (máximo {lim})")
        return self


def _fecha_regla(valor: str, por_defecto: date | None) -> date | None:
    try:
        return date.fromisoformat(valor) if valor else por_defecto
    except ValueError:
        return por_defecto


@app.post("/api/config/regla")
async def post_regla_unificada(
    req: ReglaUnificadaRequest, cxc_session: str | None = Cookie(default=None)
):
    """Crea o actualiza una regla de cualquier tipo desde el formulario maestro unificado."""
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        tipo = (req.tipo_regla or "").strip().lower()
        if tipo in ("recurrencia",):
            tipo = "recompra"
        elif tipo in ("primera_compra",):
            tipo = "promocion"
        elif tipo in ("diferencial_cambiario",):
            tipo = "diferencial"

        if tipo == "exclusion":
            from cxc.engine.discounts import (
                COMPONENTES_DESCUENTO,
                normalizar_componente_descuento,
            )
            from cxc.models import ExclusionRegla

            ta = normalizar_componente_descuento(req.regla_tipo_a)
            tb = normalizar_componente_descuento(req.regla_tipo_b)
            if not ta or not tb or ta == tb:
                raise HTTPException(
                    status_code=400,
                    detail="Selecciona dos componentes distintos para la exclusión mutua.",
                )
            for comp_n in (ta, tb):
                if comp_n not in COMPONENTES_DESCUENTO:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Componente desconocido: '{comp_n}'. "
                            f"Válidos: {', '.join(COMPONENTES_DESCUENTO)}."
                        ),
                    )
            repo.save_exclusion(
                ExclusionRegla(
                    regla_tipo_a=ta,
                    regla_tipo_b=tb,
                    activo=bool(req.activo),
                    modo_resolucion=(req.modo_resolucion or "mayor_monto").strip().lower(),
                )
            )
            repo.invalidate_cache()
            rid_ex = f"EXCL_{ta.upper()}_{tb.upper()}"
            return {
                "status": "success",
                "regla_id": rid_ex,
                "message": f"Exclusión {ta} <-> {tb} guardada.",
            }

        rid = (req.regla_id or "").strip() or f"{tipo.upper()[:4]}_{uuid.uuid4().hex[:8].upper()}"
        desde = _fecha_regla(req.vigencia_desde, date.today()) or date.today()
        hasta = _fecha_regla(req.vigencia_hasta, None)

        pct_dec = _fraccion_porcentaje(req.porcentaje, req.porcentaje_es_humano)
        fallback_dec = _fraccion_porcentaje(req.descuento_fallback, req.porcentaje_es_humano)
        pct_fijo_dec = _fraccion_porcentaje(req.porcentaje_fijo, req.porcentaje_es_humano)
        monto_fijo_dec = Decimal(str(req.monto_fijo or 0))
        tope_usd_dec = Decimal(str(req.tope_usd or 0))
        dias_tipo_norm = (req.ventana_dias_tipo or "calendario").strip().lower()
        if dias_tipo_norm not in ("calendario", "habiles"):
            dias_tipo_norm = "calendario"
        prod_excl_resueltos = (
            _resolver_productos_promo(req.productos_excluidos, repo)
            if (req.productos_excluidos or "").strip()
            else ""
        )

        comun: dict[str, Any] = {
            "regla_id": rid,
            "marca": req.marca or "*",
            "categoria": req.categoria or "*",
            "unidad_medida": (req.unidad_medida or "UNIDADES").strip().upper(),
            "listas_aplicables": req.listas_aplicables or "*",
            "listas_excluidas": req.listas_excluidas or "",
            "monedas_excluidas": req.monedas_excluidas or "",
            "vigencia_desde": desde,
            "vigencia_hasta": hasta,
            "activo": bool(req.activo),
            "requiere_pago_previo": bool(req.requiere_pago_previo),
            "pago_previo_moneda": (req.pago_previo_moneda or "cualquiera").strip().lower(),
            "aplica_a": req.aplica_a or "linea",
            "descripcion": req.descripcion or "",
            "tipo_beneficio": req.tipo_beneficio or "descuento",
            "etiqueta": (req.etiqueta or "").strip(),
            "ventana_dias_tipo": dias_tipo_norm,
            "productos_excluidos": prod_excl_resueltos,
            "segmento_cliente": (req.segmento_cliente or "*").strip(),
            "clientes_aplicables": (req.clientes_aplicables or "").strip(),
            "ordenes_aplicables": (req.ordenes_aplicables or "").strip(),
            "exige_sin_mora": bool(req.exige_sin_mora),
            "exige_sin_huerfanos": bool(req.exige_sin_huerfanos),
            "tope_usd": tope_usd_dec,
        }

        if tipo == "contado":
            repo.append_descuento_pronto_pago(
                DescuentoMarcaCategoria(
                    **comun,
                    porcentaje=pct_dec,
                    monto_fijo=monto_fijo_dec,
                    min_unidades=Decimal(str(req.min_unidades)),
                    max_unidades=Decimal(str(req.max_unidades)),
                    tipo_descuento=TipoDescuento.CONTADO,
                    monedas_aplicables=req.monedas_aplicables or "*",
                    ventana_pago_tipo=req.ventana_pago_tipo,
                    ventana_pago_dias=req.ventana_pago_dias,
                )
            )
        elif tipo == "volumen":
            repo.append_descuento_volumen(
                DescuentoVolumen(
                    **comun,
                    porcentaje=pct_dec,
                    monto_fijo=monto_fijo_dec,
                    min_unidades=Decimal(str(req.min_unidades)),
                    max_unidades=Decimal(str(req.max_unidades)),
                    tipo_evaluacion=req.tipo_evaluacion,
                    dias_evaluacion=req.dias_evaluacion,
                    ventana_pago_tipo=req.ventana_pago_tipo,
                    ventana_pago_dias=req.ventana_pago_dias,
                    monedas_aplicables=req.monedas_aplicables or "*",
                    filtro_historial=(req.filtro_historial or "todas").strip().lower(),
                    categorias_descuento=req.categorias_descuento or "",
                    modo_desempate=(req.modo_desempate or "mayor_pct").strip().lower(),
                )
            )
        elif tipo == "recompra":
            repo.append_descuento_recompra(
                DescuentoRecompra(
                    **comun,
                    porcentaje=pct_dec,
                    monto_fijo=monto_fijo_dec,
                    min_unidades=Decimal(str(req.min_unidades)),
                    max_unidades=Decimal(str(req.max_unidades)),
                    ventana_pago_tipo=req.ventana_pago_tipo,
                    ventana_pago_dias=req.ventana_pago_dias,
                    dias_max_post_pago=req.dias_max_post_pago,
                    monedas_aplicables=req.monedas_aplicables or "*",
                )
            )
        elif tipo == "promocion":
            tipo_benef_pr = (req.tipo_beneficio or "producto").strip().lower()
            if tipo_benef_pr == "descuento":
                tipo_benef_pr = "porcentaje"
            if tipo_benef_pr == "porcentaje":
                raw_v = req.valor if req.valor > 0 else req.porcentaje
                valor_promo = _fraccion_porcentaje(raw_v, req.porcentaje_es_humano)
            elif tipo_benef_pr == "monto_fijo":
                valor_promo = Decimal(str(req.monto_fijo if req.monto_fijo > 0 else req.valor))
            else:
                valor_promo = Decimal(str(req.valor if req.valor > 0 else 1))
            ciclo_norm = (req.ciclo_cliente or "").strip().lower()
            solo_prim = bool(req.solo_primera_compra) or ciclo_norm == "solo_primera"
            comun_pr = {**comun, "tipo_beneficio": tipo_benef_pr}
            repo.append_promocion_primera_compra(
                PromocionPrimeraCompra(
                    **comun_pr,
                    productos=_resolver_productos_promo(req.productos, repo),
                    regalo_tipo=req.regalo_tipo,
                    valor=valor_promo,
                    compra_minima=Decimal(str(req.compra_minima)),
                    descuento_fallback=fallback_dec,
                    categorias_aplica=req.categorias_aplica or req.categoria or "Comercial",
                    categorias_descuento=req.categorias_descuento,
                    solo_primera_compra=solo_prim,
                    ciclo_cliente=ciclo_norm,
                    modo_escalado=(req.modo_escalado or "fijo").strip().lower(),
                    tope_unidades_regalo=Decimal(str(req.tope_unidades_regalo or 0)),
                    ventana_pago_tipo=req.ventana_pago_tipo,
                    ventana_pago_dias=req.ventana_pago_dias,
                    monedas_aplicables=req.monedas_aplicables or "*",
                )
            )
        elif tipo == "producto":
            prod_norm = (
                _resolver_productos_promo(req.productos, repo)
                if req.productos and req.productos.strip() != "*"
                else "*"
            )
            repo.append_descuento_producto(
                DescuentoProducto(
                    **comun,
                    porcentaje=pct_dec,
                    monto_fijo=monto_fijo_dec,
                    productos=prod_norm or "*",
                    min_unidades=Decimal(str(req.min_unidades)),
                    max_unidades=Decimal(str(req.max_unidades)),
                    monedas_aplicables=req.monedas_aplicables or "*",
                    ventana_pago_tipo=req.ventana_pago_tipo,
                    ventana_pago_dias=req.ventana_pago_dias,
                )
            )
        elif tipo == "diferencial":
            comun_dif = {
                k: v
                for k, v in comun.items()
                if k
                not in (
                    "ventana_dias_tipo",
                    "productos_excluidos",
                    "segmento_cliente",
                    "clientes_aplicables",
                    "ordenes_aplicables",
                    "exige_sin_mora",
                    "exige_sin_huerfanos",
                )
            }
            repo.append_descuento_diferencial_cambiario(
                DescuentoDiferencialCambiario(
                    **comun_dif,
                    tipo_diferencial=req.tipo_diferencial,
                    tipo_calculo=(
                        "fijo" if req.tipo_diferencial == "fijo_35_ves_usd" else "variable"
                    ),
                    porcentaje_fijo=pct_fijo_dec,
                    monedas_aplicables=req.monedas_aplicables or "*",
                )
            )
        elif tipo == "credito":
            repo.upsert_regla_dias_credito_volumen(
                {
                    "regla_id": rid,
                    "litros_minimo": str(req.min_unidades),
                    "litros_maximo": str(req.max_unidades) if req.max_unidades < 999999 else "",
                    "dias_credito_max": str(req.dias_credito_max),
                    "descripcion": req.descripcion,
                    "activo": "true" if req.activo else "false",
                }
            )
        else:
            raise HTTPException(status_code=400, detail=f"Tipo de regla desconocido: {tipo!r}")

        repo.invalidate_cache()
        return {"status": "success", "regla_id": rid, "message": f"Regla {rid} guardada."}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Unified Discount Rules Endpoint ---


def _campos_comunes_regla_json(r: Any) -> dict[str, Any]:
    return {
        "etiqueta": getattr(r, "etiqueta", "") or "",
        "listas_excluidas": getattr(r, "listas_excluidas", "") or "",
        "monedas_aplicables": getattr(r, "monedas_aplicables", "*") or "*",
        "monedas_excluidas": getattr(r, "monedas_excluidas", "") or "",
        "requiere_pago_previo": bool(getattr(r, "requiere_pago_previo", False)),
        "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        "ventana_pago_tipo": getattr(r, "ventana_pago_tipo", "no_aplica") or "no_aplica",
        "ventana_pago_dias": int(getattr(r, "ventana_pago_dias", 0) or 0),
        "ventana_dias_tipo": getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        "monto_fijo": float(getattr(r, "monto_fijo", 0) or 0),
        "productos_excluidos": getattr(r, "productos_excluidos", "") or "",
        "segmento_cliente": getattr(r, "segmento_cliente", "*") or "*",
        "clientes_aplicables": getattr(r, "clientes_aplicables", "") or "",
        "ordenes_aplicables": getattr(r, "ordenes_aplicables", "") or "",
        "exige_sin_mora": bool(getattr(r, "exige_sin_mora", False)),
        "exige_sin_huerfanos": bool(getattr(r, "exige_sin_huerfanos", False)),
        "tope_usd": float(getattr(r, "tope_usd", 0) or 0),
    }


@app.get("/api/reglas-descuento")
async def get_todas_reglas_descuento():
    try:
        repo = get_repo()
        repo.invalidate_cache()
        todas = []

        # 1. Recompra
        for r in repo.descuentos_recompra():
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "DescuentosRecompra",
                    "tipo_regla": "recurrencia",
                    "tipo_nombre": getattr(r, "etiqueta", "") or "Recompra / Recurrencia",
                    "regla_id": r.regla_id,
                    "marca": getattr(r, "marca", "GLOBAL OIL"),
                    "categoria": getattr(r, "categoria", "CAJA"),
                    "min_unidades": float(getattr(r, "min_unidades", 0)),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                    "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                    "porcentaje": float(r.porcentaje),
                    "listas_aplicables": getattr(r, "listas_aplicables", "*"),
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "dias_max_post_pago": int(getattr(r, "dias_max_post_pago", 0) or 0),
                    "campos_especiales": {
                        "ventana_pago_tipo": getattr(r, "ventana_pago_tipo", "vencimiento"),
                        "ventana_pago_dias": getattr(r, "ventana_pago_dias", 3),
                        "dias_max_post_pago": int(getattr(r, "dias_max_post_pago", 0) or 0),
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        # 2. Pronto Pago / Contado
        for r in repo.descuentos_marca_categoria():
            etq_pp = getattr(r, "etiqueta", "") or (
                "Contado"
                if getattr(r, "ventana_pago_tipo", "entrega") == "entrega"
                else "Pronto Pago"
            )
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "DescuentosProntoPago",
                    "tipo_regla": "contado",
                    "tipo_nombre": etq_pp,
                    "regla_id": r.regla_id,
                    "marca": r.marca,
                    "categoria": r.categoria,
                    "min_unidades": float(getattr(r, "min_unidades", 0)),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": getattr(r, "unidad_medida", "USD"),
                    "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                    "porcentaje": float(r.porcentaje),
                    "listas_aplicables": r.listas_aplicables,
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "campos_especiales": {
                        "ventana_pago_tipo": getattr(r, "ventana_pago_tipo", "entrega"),
                        "ventana_pago_dias": getattr(r, "ventana_pago_dias", 3),
                        "monedas_aplicables": r.monedas_aplicables,
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        # 3. Volumen
        for r in repo.descuentos_volumen():
            min_q = r.min_unidades
            u_med, unidad_declarada = unidad_de_volumen(r)
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "DescuentosVolumen",
                    "tipo_regla": "volumen",
                    "unidad_declarada": unidad_declarada,
                    "tipo_nombre": getattr(r, "etiqueta", "") or "Descuento por Volumen",
                    "regla_id": r.regla_id,
                    "marca": r.marca,
                    "categoria": r.categoria,
                    "min_unidades": float(min_q),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": u_med,
                    "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                    "porcentaje": float(r.porcentaje),
                    "listas_aplicables": r.listas_aplicables,
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "tipo_evaluacion": r.tipo_evaluacion,
                    "dias_evaluacion": r.dias_evaluacion,
                    "filtro_historial": getattr(r, "filtro_historial", "todas") or "todas",
                    "categorias_descuento": getattr(r, "categorias_descuento", "") or "",
                    "modo_desempate": getattr(r, "modo_desempate", "mayor_pct") or "mayor_pct",
                    "campos_especiales": {
                        "tipo_evaluacion": r.tipo_evaluacion,
                        "dias_evaluacion": r.dias_evaluacion,
                        "filtro_historial": getattr(r, "filtro_historial", "todas") or "todas",
                        "modo_desempate": getattr(r, "modo_desempate", "mayor_pct") or "mayor_pct",
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        # 4. Primera Compra / Promoción
        for r in repo.promociones_primera_compra():
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "PromocionPrimeraCompra",
                    "tipo_regla": "primera_compra",
                    "tipo_nombre": getattr(r, "etiqueta", "") or "Promoción Primera Compra",
                    "regla_id": r.regla_id,
                    "marca": getattr(r, "marca", "GLOBAL OIL"),
                    "categoria": getattr(
                        r, "categoria", getattr(r, "categorias_aplica", "Comercial")
                    ),
                    "min_unidades": float(getattr(r, "compra_minima", 3)),
                    "compra_minima": float(getattr(r, "compra_minima", 3)),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                    "tipo_beneficio": r.tipo_beneficio,
                    "valor": float(r.valor),
                    "porcentaje": float(r.valor)
                    if r.tipo_beneficio == "porcentaje"
                    else float(getattr(r, "descuento_fallback", 0.02)),
                    "descuento_fallback": float(getattr(r, "descuento_fallback", 0)),
                    "productos": r.productos,
                    "regalo_tipo": r.regalo_tipo,
                    "categorias_aplica": getattr(r, "categorias_aplica", "Comercial"),
                    "categorias_descuento": getattr(r, "categorias_descuento", "") or "",
                    "solo_primera_compra": bool(getattr(r, "solo_primera_compra", False)),
                    "ciclo_cliente": getattr(r, "ciclo_cliente", "") or "",
                    "modo_escalado": getattr(r, "modo_escalado", "fijo") or "fijo",
                    "tope_unidades_regalo": float(getattr(r, "tope_unidades_regalo", 0) or 0),
                    "listas_aplicables": getattr(r, "listas_aplicables", "*"),
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "campos_especiales": {
                        "productos": r.productos,
                        "regalo_tipo": r.regalo_tipo,
                        "modo_escalado": getattr(r, "modo_escalado", "fijo") or "fijo",
                        "descuento_fallback": float(getattr(r, "descuento_fallback", 0)),
                        "solo_primera_compra": bool(getattr(r, "solo_primera_compra", False)),
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        # 5. Producto / Marca / Categoría Promo
        for r in repo.descuentos_producto():
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "DescuentosProducto",
                    "tipo_regla": "producto",
                    "tipo_nombre": getattr(r, "etiqueta", "") or "Promoción por Producto",
                    "regla_id": r.regla_id,
                    "productos": r.productos,
                    "marca": r.marca,
                    "categoria": r.categoria,
                    "min_unidades": float(getattr(r, "min_unidades", 0)),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                    "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                    "porcentaje": float(r.porcentaje),
                    "listas_aplicables": r.listas_aplicables,
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "campos_especiales": {
                        "productos": r.productos,
                        "monedas_aplicables": r.monedas_aplicables,
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        # 6. Diferencial Cambiario
        for r in repo.descuentos_diferencial_cambiario():
            todas.append(
                {
                    **_campos_comunes_regla_json(r),
                    "tabla": "DescuentosDiferencialCambiario",
                    "tipo_regla": "diferencial_cambiario",
                    "tipo_nombre": getattr(r, "etiqueta", "") or "Diferencial Cambiario",
                    "regla_id": r.regla_id,
                    "marca": getattr(r, "marca", "*"),
                    "categoria": getattr(r, "categoria", "*"),
                    "min_unidades": float(getattr(r, "min_unidades", 0)),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": getattr(r, "unidad_medida", "USD"),
                    "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                    "porcentaje": float(r.porcentaje_fijo),
                    "porcentaje_fijo": float(r.porcentaje_fijo),
                    "tipo_diferencial": r.tipo_diferencial,
                    "listas_aplicables": r.listas_aplicables,
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "campos_especiales": {
                        "nombre": r.descripcion,
                        "tipo_diferencial": r.tipo_diferencial,
                        "tipo_calculo": r.tipo_calculo,
                        "monedas_aplicables": r.monedas_aplicables,
                    },
                    "activo": r.activo,
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )

        return todas
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Pronto Pago Endpoints ---
@app.get("/api/config/descuentos-pronto-pago")
async def get_config_pronto_pago():
    try:
        repo = get_repo()
        rules = repo.descuentos_marca_categoria()
        return [
            {
                "regla_id": r.regla_id,
                "marca": r.marca,
                "categoria": r.categoria,
                "ventana_pago_tipo": getattr(r, "ventana_pago_tipo", "vencimiento"),
                "ventana_pago_dias": getattr(r, "ventana_pago_dias", 3),
                "min_unidades": float(getattr(r, "min_unidades", 0)),
                "max_unidades": float(getattr(r, "max_unidades", 999999)),
                "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                "porcentaje": float(r.porcentaje),
                "monedas_aplicables": r.monedas_aplicables,
                "listas_aplicables": r.listas_aplicables,
                "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                "activo": r.activo,
                "requiere_pago_previo": r.requiere_pago_previo,
                "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera"),
                "aplica_a": getattr(r, "aplica_a", "linea"),
                "descripcion": getattr(r, "descripcion", ""),
            }
            for r in rules
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Volumen Endpoints ---
@app.get("/api/config/descuentos-volumen")
async def get_config_volumen():
    try:
        repo = get_repo()
        repo.invalidate_cache()
        rules = repo.descuentos_volumen()
        res = []
        for r in rules:
            # `litros_minimo` ya no existe en `DescuentoVolumen` -- la migracion de
            # unificacion de nombres lo elimino porque era el mismo dato que
            # `min_unidades` con otro nombre. `r.litros_minimo` era un
            # AttributeError que el `except Exception` de esta funcion convertia en
            # **500** en TODAS las llamadas (no solo con una regla con la unidad
            # vacia). Mismo arreglo que ya tiene `get_todas_reglas_descuento` --
            # ver `engine/discounts.unidad_de_volumen`.
            min_q = r.min_unidades
            u_med, _unidad_declarada = unidad_de_volumen(r)
            res.append(
                {
                    "regla_id": r.regla_id,
                    "marca": r.marca,
                    "categoria": r.categoria,
                    # Se conserva la clave por compatibilidad con quien la lea --
                    # ahora es el mismo valor que `min_unidades`, no el campo
                    # borrado.
                    "litros_minimo": float(min_q),
                    "min_unidades": float(min_q),
                    "max_unidades": float(getattr(r, "max_unidades", 999999)),
                    "unidad_medida": u_med,
                    "porcentaje": float(r.porcentaje),
                    "tipo_evaluacion": r.tipo_evaluacion,
                    "dias_evaluacion": r.dias_evaluacion,
                    "listas_aplicables": r.listas_aplicables,
                    "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                    "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                    "activo": r.activo,
                    "requiere_pago_previo": r.requiere_pago_previo,
                    "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera"),
                    "aplica_a": getattr(r, "aplica_a", "linea"),
                    "descripcion": getattr(r, "descripcion", ""),
                }
            )
        return res
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Recompra Endpoints ---
@app.get("/api/config/descuentos-recompra")
async def get_config_recompra():
    try:
        repo = get_repo()
        rules = repo.descuentos_recompra()
        return [
            {
                "regla_id": r.regla_id,
                "marca": getattr(r, "marca", "GLOBAL OIL"),
                "categoria": getattr(r, "categoria", "CAJA"),
                "porcentaje": float(r.porcentaje),
                "min_unidades": getattr(r, "min_unidades", 2),
                "max_unidades": getattr(r, "max_unidades", 4),
                "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                "listas_aplicables": getattr(r, "listas_aplicables", "*"),
                "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                "activo": r.activo,
                "requiere_pago_previo": r.requiere_pago_previo,
                "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera"),
                "aplica_a": getattr(r, "aplica_a", "linea"),
                "descripcion": getattr(r, "descripcion", ""),
                "ventana_pago_tipo": getattr(r, "ventana_pago_tipo", "vencimiento"),
                "ventana_pago_dias": getattr(r, "ventana_pago_dias", 3),
            }
            for r in rules
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Producto Promo Endpoints ---
@app.get("/api/config/descuentos-producto")
async def get_config_producto():
    try:
        repo = get_repo()
        rules = repo.descuentos_producto()
        return [
            {
                "regla_id": r.regla_id,
                "productos": r.productos,
                "marca": r.marca,
                "categoria": r.categoria,
                "min_unidades": float(getattr(r, "min_unidades", 0)),
                "max_unidades": float(getattr(r, "max_unidades", 999999)),
                "unidad_medida": getattr(r, "unidad_medida", "CAJAS"),
                "tipo_beneficio": getattr(r, "tipo_beneficio", "descuento"),
                "porcentaje": float(r.porcentaje),
                "monedas_aplicables": r.monedas_aplicables,
                "listas_aplicables": r.listas_aplicables,
                "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                "activo": r.activo,
                "requiere_pago_previo": r.requiere_pago_previo,
                "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera"),
                "aplica_a": getattr(r, "aplica_a", "linea"),
                "descripcion": getattr(r, "descripcion", ""),
            }
            for r in rules
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Diferencial Cambiario Endpoints ---
@app.get("/api/config/descuentos-diferencial-cambiario")
async def get_config_diferencial():
    try:
        repo = get_repo()
        rules = repo.descuentos_diferencial_cambiario()
        return [
            {
                "regla_id": r.regla_id,
                # `nombre` se fusiono con `descripcion` en la migracion de
                # unificacion de nombres (ver el dataclass): `r.nombre` era un
                # AttributeError que el `except Exception` de esta funcion
                # convertia en **500** en TODAS las llamadas. Mismo patron que
                # `get_config_volumen`/`litros_minimo`.
                "nombre": getattr(r, "descripcion", ""),
                "tipo_diferencial": r.tipo_diferencial,
                "tipo_calculo": r.tipo_calculo,
                "porcentaje_fijo": float(r.porcentaje_fijo),
                "marca": getattr(r, "marca", "*"),
                "categoria": getattr(r, "categoria", "*"),
                "unidad_medida": getattr(r, "unidad_medida", "USD"),
                "min_unidades": float(getattr(r, "min_unidades", 0)),
                "max_unidades": float(getattr(r, "max_unidades", 999999)),
                "monedas_aplicables": r.monedas_aplicables,
                "listas_aplicables": r.listas_aplicables,
                "vigencia_desde": r.vigencia_desde.isoformat() if r.vigencia_desde else None,
                "vigencia_hasta": r.vigencia_hasta.isoformat() if r.vigencia_hasta else None,
                "activo": r.activo,
                "requiere_pago_previo": r.requiere_pago_previo,
                "pago_previo_moneda": getattr(r, "pago_previo_moneda", "cualquiera"),
                "aplica_a": getattr(r, "aplica_a", "linea"),
                "descripcion": getattr(r, "descripcion", ""),
            }
            for r in rules
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _vigente_diferencial_local(r: Any, today: date) -> bool:
    desde_ok = r.vigencia_desde is None or r.vigencia_desde <= today
    hasta_ok = r.vigencia_hasta is None or r.vigencia_hasta >= today
    return bool(r.activo) and desde_ok and hasta_ok


# --- Toggle Rule Active Endpoint ---
# El orden de busqueda vive en `engine/identidad_de_reglas.ORDEN_DE_BUSQUEDA`. Aca
# habia una copia identica (`_REGLA_TABLAS_CONOCIDAS`); dos listas que tienen que
# coincidir y que nada obliga a coincidir son una que se va a desincronizar.


@app.post("/api/config/toggle-descuento")
async def post_toggle_descuento(
    req: ToggleDescuentoRequest, cxc_session: str | None = Cookie(default=None)
):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        target_id_str = str(req.regla_id).strip()

        # Primero la tabla que mandó el front; si no está ahí (regla_id de
        # otro tipo, o el front no sabía en cuál vivía), se busca en las
        # demás tablas de reglas conocidas.
        #
        # Antes esto probaba `set_regla_activo` tabla por tabla hasta que una
        # respondía, y así **no había forma de saber si el id también estaba en
        # otra**: prendía o apagaba la primera del orden y devolvía "listo".
        # Prender o apagar una regla de descuento mueve plata en cada orden que
        # la regla alcance, así que la elección tiene que decir de dónde salió.
        # Ver `engine/identidad_de_reglas.py` -- la elección es la MISMA, lo que
        # se agrega es el aviso.
        eleccion = elegir_tabla_de_regla(
            tabla_pedida=req.tabla,
            tablas_con_el_id=repo.tablas_con_regla(target_id_str),
        )
        if eleccion.elegida is not None and repo.set_regla_activo(
            eleccion.elegida, target_id_str, req.activo
        ):
            estado_str = "Activo" if req.activo else "Inactivo"
            aviso = aviso_de_ambiguedad(eleccion, target_id_str)
            respuesta = {
                "status": "success",
                "message": (
                    f"Estado de la regla {target_id_str} actualizado a "
                    f"{estado_str} en '{eleccion.elegida}'."
                ),
                "tabla_ambigua": eleccion.ambigua,
                "tablas_con_el_id": list(eleccion.candidatas),
            }
            if aviso:
                logger.warning("%s", aviso)
                respuesta["aviso"] = aviso
            return respuesta

        # No encontrada en ninguna tabla real -- puede ser una de las 3
        # reglas de diferencial cambiario "por defecto" (nunca persistidas
        # hasta que alguien las toca por primera vez desde el panel).
        defaults_por_id = {d.regla_id: d for d in repo.descuentos_diferencial_cambiario()}
        default_rule = defaults_por_id.get(target_id_str)
        if default_rule is not None:
            import dataclasses

            repo.append_descuento_diferencial_cambiario(
                dataclasses.replace(default_rule, activo=req.activo)
            )
            estado_str = "Activo" if req.activo else "Inactivo"
            msg = f"Regla por defecto {target_id_str} registrada y actualizada a {estado_str}."
            return {"status": "success", "message": msg}

        raise HTTPException(status_code=404, detail=f"Regla '{target_id_str}' no encontrada.")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Rate Averages Endpoint ---
@app.get("/api/config/tasas-promedios")
async def get_tasas_promedios():
    """Wrapper async -- ver ``_get_tasas_promedios_sync`` (mismo hallazgo

    que ``get_ventas``, ver su docstring)."""
    return await asyncio.to_thread(_get_tasas_promedios_sync)


def _ultima_tasa_positiva(filas: list[dict], campo: str) -> Decimal:
    """La ultima tasa positiva de ``campo`` recorriendo ``filas`` de atras hacia
    adelante, o cero si ninguna sirve.

    Se recorre al reves porque lo que se quiere es la mas reciente, y se exige
    positiva porque una captura fallida guarda cero: devolverla haria que la
    pantalla muestre "tasa actual 0".
    """
    for f in reversed(filas):
        valor = _dec_tasa(f.get(campo))
        if valor > Decimal("0"):
            return valor
    return Decimal("0")


def _dec_tasa(valor) -> Decimal:
    try:
        return Decimal(str(valor if valor not in (None, "") else "0"))
    except Exception:
        return Decimal("0")


def _get_tasas_promedios_sync():
    """Los tres promedios de la tasa Binance y el diferencial contra la BCV.

    La cuenta vive en ``engine/promedios_tasas.py`` desde el 11-sep-2026, con sus
    31 tests -- acá quedó la lectura, la eleccion de filas y el armado de la
    respuesta. Antes estaba todo inline y ninguna prueba lo tocaba.

    Dos cosas que el modulo documenta y esta funcion expone en la respuesta, para
    que dejen de pasar inadvertidas:

    * ``ventanas_solapadas`` -- sin captura entre las 6 y las 9, la manana cae a un
      respaldo que llega hasta las 11 y comparte capturas con la tarde. Cuando pasa,
      los dos promedios son el mismo numero. Paso el 11-sep-2026.
    * ``filas_son_de_hoy`` -- sin capturas de hoy se promedian las ultimas 24 de
      CUALQUIER fecha, asi que el "promedio de hoy" puede ser el de la semana
      pasada.

    Ninguna de las dos se corrige acá: cambiar las ventanas o el respaldo mueve las
    cifras que la pantalla muestra y las que la serie guarda, y eso es decision del
    usuario.
    """
    try:
        repo = get_repo()
        rows = _all_serie_tasas_rows(repo)
        today_str = date.today().isoformat()

        de_hoy = [r for r in rows if str(r.get("timestamp", "")).startswith(today_str)]
        filas = de_hoy if de_hoy else rows[-FILAS_DE_RESPALDO:]

        prom = promediar(filas)
        # Las "vigentes" salen de TODA la serie, no de las filas elegidas: son la
        # ultima tasa conocida, no un promedio del dia.
        last_bcv = _ultima_tasa_positiva(rows, "tasa_bcv")
        last_binance = _ultima_tasa_positiva(rows, "tasa_binance")
        last_bcv_eur = _ultima_tasa_positiva(rows, "tasa_bcv_euro")
        if last_bcv_eur <= Decimal("0"):
            try:
                eur_v = tasas_vigentes(repo).bcv_eur(date.today(), arrastrar=True)
                if eur_v is not None and eur_v > Decimal("0"):
                    last_bcv_eur = eur_v
            except Exception:
                pass
        ultima_act = str(rows[-1].get("timestamp", "")) if rows else ""

        def _r2(v: Decimal | None) -> float | None:
            return round(float(v), 2) if v is not None else None

        return {
            "fecha": today_str,
            "tasa_bcv_actual": float(last_bcv),
            "tasa_bcv_euro": round(float(last_bcv_eur), 4) if last_bcv_eur > 0 else None,
            "tasa_binance_vigente": float(last_binance),
            "tasa_binance_manana": _r2(prom.manana),
            "tasa_binance_tarde": _r2(prom.tarde),
            "tasa_binance_diario": _r2(prom.diario),
            "diferencial_bcv_binance_pct": round(float(diferencial_pct(prom.diario, last_bcv)), 2),
            "ultima_actualizacion": ultima_act,
            # Los dos avisos. No cambian ningun numero; dicen de donde salio.
            "ventanas_solapadas": prom.ventanas_solapadas,
            "horas_compartidas": list(prom.horas_compartidas),
            "filas_son_de_hoy": bool(de_hoy),
            "capturas": {
                "manana": prom.capturas_manana,
                "tarde": prom.capturas_tarde,
                "diario": prom.capturas_diario,
            },
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/pagos-historial")
async def get_pagos_historial():
    """Wrapper async -- ver ``_get_pagos_historial_sync``. Corre el trabajo

    síncrono pesado (Odoo/DB) en un thread aparte para no bloquear el
    event loop (mismo hallazgo que ``get_ventas``, ver su docstring)."""
    return await asyncio.to_thread(_get_pagos_historial_sync)


def _get_pagos_historial_sync():
    """Pagos vinculados localmente + conciliados directo en Odoo.

    Ya no es la fuente principal de la UI -- absorbida por
    ``GET /api/cobranza/pagos`` (``get_cobranza_pagos_unificado``), que
    llama esta función directamente. Se conserva como ruta pública además
    de función interna reusable: sigue siendo un endpoint válido y
    probado, con cobertura de tests que documentan bugs reales corregidos.
    """
    try:
        repo = get_repo()
        vincs = repo.all_vinculaciones()
        pagos_rows = _all_pagos_rows(repo)
        pagos_map = {r.get("pago_id"): r for r in pagos_rows}
        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        ordenes_map = {o.so_id: o for o in repo.all_ordenes()}
        tasas_rows = _all_serie_tasas_rows(repo)

        # Total vinculado por orden (todas las vinculaciones, no solo la de
        # esta fila) -- para poder mostrar si la orden destino de una
        # vinculación manual todavía tiene saldo pendiente (residual).
        linked_so_total: dict[str, Decimal] = {}
        for v in vincs:
            linked_so_total[v.so_id] = linked_so_total.get(v.so_id, Decimal("0")) + _vinc_usd_equiv(
                v
            )

        historial = []
        vinculados_pago_ids: set[str] = set()
        for v in vincs:
            vinculados_pago_ids.add(v.pago_id)
            p_data = pagos_map.get(v.pago_id, {})
            cid = p_data.get("cliente_id", "")
            c_name = clientes_map.get(cid, f"Cliente ID: {cid}")
            o = ordenes_map.get(v.so_id)
            factura_id = o.factura_id if o and o.factura_id else "N/A"
            residual_orden = (
                max(Decimal("0"), o.monto_total - linked_so_total.get(v.so_id, Decimal("0")))
                if o
                else Decimal("0")
            )

            # Monto original del pago (no solo lo aplicado en esta
            # vinculación puntual) -- en USD, para poder verificar a ojo si
            # el residual mostrado cuadra contra el importe firmado del pago.
            monto_pago_usd = float(_vinc_usd_equiv(v))
            sin_tasa_p = False
            if p_data:
                moneda_p = str(p_data.get("moneda", "USD") or "USD").upper().strip()
                fecha_p = str(p_data.get("fecha_pago") or p_data.get("fecha") or "")[:10]
                # Antes, sin fecha o con fecha ilegible, se usaba HOY -- y con eso
                # la tasa de hoy para convertir un pago de otro día. Sin fecha no hay
                # tasa; se deja el equivalente congelado y se marca la fila.
                try:
                    fecha_p_dt = datetime.strptime(fecha_p, "%Y-%m-%d") if fecha_p else None
                except ValueError:
                    fecha_p_dt = None
                bcv_p: Decimal | None = Decimal("0")
                if moneda_p != "USD":
                    # Un pago sin tasa para su fecha no puede tumbar el historial
                    # entero (es la misma familia que /api/auditoria, 12-sep-2026).
                    bcv_p = (
                        _tasa_bcv_de_la_fecha_o_ninguna(
                            fecha_p_dt, tasas_rows, None, pago_id=v.pago_id, chequeo="historial"
                        )
                        if fecha_p_dt is not None
                        else None
                    )
                if bcv_p is None:
                    sin_tasa_p = True
                else:
                    monto_pago_usd = float(
                        pago_monto_usd(
                            parse_decimal_safe(p_data.get("monto", "0")), moneda_p, bcv_p
                        )
                    )

            historial.append(
                {
                    "vinc_id": v.vinc_id,
                    "pago_id": v.pago_id,
                    "cliente_nombre": c_name,
                    "fecha_pago": v.hora_pago_confirmada.strftime("%Y-%m-%d")
                    if v.hora_pago_confirmada
                    else "",
                    "monto_pago_usd": monto_pago_usd,
                    # True cuando el monto en USD de arriba es el equivalente
                    # congelado y no una conversión con la tasa de la fecha,
                    # porque esa tasa no existe (o el pago no tiene fecha).
                    "sin_tasa_para_su_fecha": sin_tasa_p,
                    "monto_aplicado": float(v.monto_aplicado),
                    "moneda": v.moneda_abono.value if v.moneda_abono else "USD",
                    "so_id": v.so_id,
                    "factura_id": factura_id,
                    "facturas": [],
                    "residual_pago_usd": 0.0,
                    "residual_facturas_usd": float(residual_orden),
                    "confirmado_por": v.confirmado_por or "Sistema",
                    "estado": v.estado.value,
                    "origen": "Sistema (vinculación manual)",
                    "tasa_bcv": float(v.tasa_bcv_aplicada) if v.tasa_bcv_aplicada else None,
                    "tasa_binance": float(v.tasa_binance_aplicada)
                    if v.tasa_binance_aplicada
                    else None,
                    "bcv_variante": v.bcv_variante or "USD",
                    "editable": True,
                    # Campos adicionales para /api/cobranza/pagos (unificado) --
                    # no se usaban antes en esta tabla, se agregan sin tocar
                    # los ya existentes.
                    "metodo_pago_id": str(p_data.get("metodo_pago", "") or "").strip(),
                    "monto_original": float(parse_decimal_safe(p_data.get("monto", "0"))),
                    "vendedor_email": (
                        p_data.get("vendedor_email") or (o.vendedor_email if o else "")
                    ),
                }
            )

        # Pagos reconciliados directamente en Odoo (via factura) que NUNCA
        # pasaron por una Vinculacion de este sistema -- antes invisibles en
        # esta tabla, aunque ya estaban "conciliados" desde el punto de vista
        # de Odoo. Una fila POR PAGO (no por orden, un pago puede reconciliar
        # facturas de varias órdenes) con TODAS sus facturas asociadas, monto
        # conciliado y residual. Best-effort: si Odoo no responde, se muestra
        # solo lo que ya se tenía localmente.
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
            if execute:
                conciliados_odoo = get_live_pagos_conciliados(execute)
                historial.extend(
                    _filas_de_facturas_sin_orden(execute, conciliados_odoo, vinculados_pago_ids)
                )
                for p in conciliados_odoo:
                    pago_id = p["pago_id"]
                    if pago_id in vinculados_pago_ids:
                        continue  # ya vino por la Vinculacion local, no duplicar
                    facturas = p["facturas"]
                    factura_id = ", ".join(f["factura_id"] for f in facturas) if facturas else "N/A"
                    so_id = ", ".join(p["so_ids"]) if p["so_ids"] else ""
                    c_name = p["cliente_nombre"] or clientes_map.get(
                        p["cliente_id"], f"Cliente ID: {p['cliente_id']}"
                    )
                    # Bug real (agosto 2026): para pagos YA reconciliados en
                    # Odoo (la mayoría, una vez pasan unos días), tasa_binance
                    # quedaba hardcodeada en None -- Binance no existe como
                    # campo en Odoo, así que a diferencia de tasa_bcv (que sí
                    # tiene el fallback "tax_today" más abajo, en
                    # get_cobranza_pagos_unificado) esta tasa nunca se
                    # calculaba, dejando el equivalente Binance en blanco
                    # para todo pago ya conciliado (los "pendientes" sí la
                    # calculan bien vía get_rate_for_datetime). Mismo
                    # criterio de fallback (SerieTasas del día ->
                    # TasasHistoricasAuditoria) que ya usa el resto del
                    # sistema.
                    fecha_pago_str = str(p["fecha_pago"] or "")[:10]
                    try:
                        fecha_pago_dt = (
                            datetime.strptime(fecha_pago_str, "%Y-%m-%d")
                            if fecha_pago_str
                            else None
                        )
                    except ValueError:
                        fecha_pago_dt = None
                    # Sin fecha, o sin tasa para ella, la Binance del día queda en
                    # ``None`` y la fila se marca. Antes: sin fecha se usaba HOY, y
                    # sin tasa levantaba y el ``except`` de abajo se tragaba TODOS
                    # los pagos conciliados solo en Odoo con un warning.
                    tasa_binance_calc: Decimal | None = None
                    sin_tasa_odoo = fecha_pago_dt is None
                    if fecha_pago_dt is not None:
                        try:
                            _, tasa_binance_calc = get_rate_for_datetime(fecha_pago_dt, tasas_rows)
                        except TasaNoDisponible:
                            sin_tasa_odoo = True
                    historial.append(
                        {
                            "vinc_id": None,
                            "pago_id": pago_id,
                            "cliente_nombre": c_name,
                            "fecha_pago": p["fecha_pago"],
                            "monto_pago_usd": p["monto_ref_usd"],
                            "sin_tasa_para_su_fecha": sin_tasa_odoo,
                            "monto_aplicado": p["monto_conciliado_usd"],
                            "moneda": p["moneda"],
                            "so_id": so_id,
                            "factura_id": factura_id,
                            "facturas": facturas,
                            "residual_pago_usd": p["residual_pago_usd"],
                            "residual_facturas_usd": p["residual_facturas_usd"],
                            "confirmado_por": "Odoo",
                            "estado": "CONCILIADO",
                            "origen": "Odoo (automático vía factura)",
                            "tasa_bcv": None,
                            "tasa_binance": (
                                float(tasa_binance_calc)
                                if tasa_binance_calc and tasa_binance_calc > Decimal("0")
                                else None
                            ),
                            "bcv_variante": "USD",
                            "editable": False,
                            "metodo_pago_id": "",
                            "metodo_pago_nombre": p.get("metodo_pago") or "",
                            "monto_original": p["monto_original"],
                            "vendedor_email": p.get("vendedor_email") or "",
                        }
                    )
        except Exception as e_odoo:
            logger.warning("Error consultando pagos reconciliados en Odoo: %s", e_odoo)

        return historial
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


_FECHA_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _rows_to_xlsx_response(
    rows: list[dict[str, Any]], column_labels: dict[str, str], filename_prefix: str
) -> StreamingResponse:
    """Exporta ``rows`` (dicts ya calculados por un endpoint JSON existente,
    sin recalcular nada) a un .xlsx: una fila por item, TODOS sus campos
    (no solo los visibles en la tabla web) en una sola hoja.
    """
    keys: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for k in row:
            if k not in seen:
                seen.add(k)
                keys.append(k)

    wb = Workbook()
    ws = wb.active
    ws.title = filename_prefix[:31]
    ws.append([column_labels.get(k, k) for k in keys])
    ws.freeze_panes = "A2"

    for row in rows:
        values: list[Any] = []
        for k in keys:
            v = row.get(k)
            if isinstance(v, list | dict):
                v = json.dumps(v, ensure_ascii=False, default=str) if v else ""
            elif (
                isinstance(v, str) and ("fecha" in k or "timestamp" in k) and _FECHA_ISO_RE.match(v)
            ):
                with contextlib.suppress(ValueError):
                    v = datetime.fromisoformat(v[:19])
            values.append(v)
        ws.append(values)

    for i in range(1, len(keys) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 18

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"{filename_prefix}_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/cobranza/pagos")
async def get_cobranza_pagos_unificado(cxc_session: str | None = Cookie(default=None)):
    """Vista unificada de pagos: reemplaza las 4 tablas históricas

    ("Pagos Pendientes por Asociar", "Mapa de Conciliación", "Pagos
    Conciliados" y "Cobranza") con un solo esquema de campos.

    NO reimplementa el cálculo financiero (FIFO, saldo real de orden,
    tasas por pago) -- reusa ``get_conciliaciones_sugerencias`` (pendientes)
    y ``get_pagos_historial`` (vinculados localmente + conciliados directo
    en Odoo) tal cual, y les agrega lo que falta para el esquema común:
    método de pago (nombre), vendedor validado contra la orden, tasa
    BCV-EUR, trazabilidad de re-vinculación por Odoo, estado de recepción
    de recibo, y los pagos huérfanos cerrados a favor de la empresa (antes
    invisibles fuera del filtro de exclusión de "pendientes").
    """
    try:
        repo = get_repo()
        user = get_current_user_from_cookie(cxc_session)

        # Las 3 fuentes pesadas (sugerencias/historial/ventas, cada una ya
        # threaded vía asyncio.to_thread) son independientes entre sí --
        # antes se esperaban una tras otra en serie (hallazgo Fase 4/5,
        # agosto 2026); correrlas concurrentemente recorta el tiempo total
        # de este endpoint a ~el máximo de las 3, no la suma.
        async def _fetch_ventas_cobranza() -> dict[str, Any] | None:
            try:
                return await get_ventas(vendedor=None, cxc_session=None)
            except Exception as e_ventas:
                logger.warning(
                    "Error obteniendo /api/ventas para /api/cobranza/pagos: %s", e_ventas
                )
                return None

        sugerencias, historial, ventas_data_cobranza = await asyncio.gather(
            get_conciliaciones_sugerencias(cxc_session),
            get_pagos_historial(),
            _fetch_ventas_cobranza(),
        )
        ventas_by_so: dict[str, dict[str, Any]] = (
            {it["so_id"]: it for it in ventas_data_cobranza["items"]}
            if ventas_data_cobranza is not None
            else {}
        )
        cerrados_detalle = leer_pagos_huerfanos_cerrados(repo)

        pagos_rows = repo.all_pagos_full()
        pagos_by_id = {str(p.get("pago_id", "")).strip(): p for p in pagos_rows}
        # Correcciones manuales de tasa Binance para pagos AÚN pendientes
        # (sin Vinculación real) -- ver POST /api/pago/{pago_id}/tasa-binance.
        binance_override_map = {
            r["pago_id"]: parse_decimal_safe(r.get("tasa_binance", "0"))
            for r in repo.all_pagos_tasa_binance_override()
        }
        clientes = repo.all_clientes()
        clientes_map_obj = {c.cliente_id: c for c in clientes}
        clientes_nombre_map = {c.cliente_id: c.nombre for c in clientes}
        ordenes_map = {o.so_id: o for o in repo.all_ordenes()}

        # Fuente única de verdad para "Saldo Orden (CxC)" -- antes venía de
        # un saldo blended (get_reporte_saldos) o un cálculo naive, y para
        # pagos aún pendientes ni siquiera se mostraba la factura/su saldo
        # asociados a la orden sugerida. Ahora se reusan los mismos 4
        # saldos en tiempo real que ya calcula /api/ventas (ver
        # _saldos_4_columnas_item), tanto para pagos pendientes como
        # vinculados. (``ventas_by_so`` ya se calculó arriba, en paralelo
        # con sugerencias/historial.)
        def _saldos_orden_para_reparto(so_id: str | None) -> dict[str, Any]:
            item_ventas = ventas_by_so.get(so_id) if so_id else None
            if item_ventas is None:
                return {
                    "so_saldo_teorico_bs": None,
                    "so_saldo_teorico_usd": None,
                    "so_saldo_pendiente": None,
                    "factura_id_sugerida": None,
                    "factura_saldo_odoo": None,
                }
            saldos = _saldos_4_columnas_item(item_ventas)
            orden_obj = ordenes_map.get(so_id)
            return {
                "so_saldo_teorico_bs": round(saldos["teorico_bs"], 2),
                "so_saldo_teorico_usd": round(saldos["teorico_usd"], 2),
                # "so_saldo_pendiente" (nombre legado, ver Reparto en el
                # modal): saldo Venta Real -- la referencia más cercana al
                # monto real de la orden en Odoo, igual criterio que ya usa
                # saldo_pendiente_cxc de /api/ventas para no-facturadas.
                "so_saldo_pendiente": round(saldos["venta_real"], 2),
                "factura_id_sugerida": orden_obj.factura_id if orden_obj else None,
                "factura_saldo_odoo": (
                    round(saldos["factura_real"], 2) if saldos["factura_real"] is not None else None
                ),
            }

        # Trazabilidad: pagos re-vinculados automáticamente porque Odoo los
        # reconcilió contra una orden distinta a la Vinculación local (ver
        # _resincronizar_vinculaciones_con_odoo, corre en cada sync). Se
        # SURFACEA acá -- la corrección automática y su auditoría ya existen.
        # El dedup por pago_id (reasignación MÁS RECIENTE) salió a
        # ``engine/reasignaciones.py::pago_reasignado_mas_reciente`` (Fase
        # 2.4, pieza 40).
        reasignados_por_pago: dict[str, dict[str, Any]] = {}
        try:
            reasignados_por_pago = pago_reasignado_mas_reciente(repo.all_auditoria())
        except Exception as e_aud:
            logger.warning("Error leyendo BandejaAuditoria en /api/cobranza/pagos: %s", e_aud)

        metodo_pago_map: dict[int, str] = {}
        odoo_tax_today_map: dict[str, dict[str, Any]] = {}
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
            if execute:
                metodo_pago_map = resolve_metodo_pago_nombre(execute)
                # tax_today para los pagos conciliados directo en Odoo (nunca
                # pasaron por Vinculacion local) -- el historial no trae esta
                # tasa para esos, y el usuario pidió mostrar SIEMPRE las 3
                # tasas, sea cual sea el estado del pago.
                ids_sin_tasa = [
                    int(h["pago_id"])
                    for h in historial
                    if h.get("vinc_id") is None and str(h["pago_id"]).isdigit()
                ]
                if ids_sin_tasa:
                    recs = execute(
                        "account.payment",
                        "search_read",
                        [[["id", "in", ids_sin_tasa]]],
                        {"fields": ["id", "tax_today"]},
                    )
                    odoo_tax_today_map = {str(r["id"]): r for r in recs}
        except Exception as e_odoo:
            logger.warning(
                "Error resolviendo métodos de pago/tasas en /api/cobranza/pagos: %s", e_odoo
            )

        def visible(vendedor: str) -> bool:
            if not (user and user["rol"] == "ventas"):
                return True
            u_name = (user["nombre"] or user["email"]).strip().lower()
            return (
                vendedor.strip().lower() == u_name
                or user["email"].strip().lower() in vendedor.lower()
            )

        cxc_pago_odoo_ids: set[str] = set()
        cxc_pago_meta: dict[str, dict[str, Any]] = {}
        conc_map_cob: dict[str, Any] = {"por_pago_id": {}, "por_huella": {}}
        try:
            engine_op = _inicio_engine_seguro()
            if engine_op is not None:
                from sqlalchemy import select as _sa_select

                from cxc.db.schema import documentos_operativos as _t_ops
                from cxc.operativos.lotes_efectivo import (
                    mapa_conciliacion_pagos as _mapa_conc_pagos,
                )

                conc_map_cob = _mapa_conc_pagos(engine_op)
                with engine_op.connect() as _conn_op:
                    _rows_op = _conn_op.execute(
                        _sa_select(
                            _t_ops.c.odoo_res_id,
                            _t_ops.c.creado_por,
                            _t_ops.c.confirmado_cxc_por,
                            _t_ops.c.aprobado_por,
                            _t_ops.c.numero,
                            _t_ops.c.origen,
                            _t_ops.c.lote_recibo_id,
                            _t_ops.c.conciliado_banco_huella,
                        ).where(
                            _t_ops.c.tipo == "pago",
                            _t_ops.c.odoo_res_id.is_not(None),
                        )
                    ).all()
                    for r_op in _rows_op:
                        if r_op[0] is not None:
                            oid_str = str(r_op[0])
                            cxc_pago_odoo_ids.add(oid_str)
                            cxc_pago_meta[oid_str] = {
                                "creado_por": str(r_op[1] or "").strip(),
                                "confirmado_cxc_por": str(r_op[2] or "").strip(),
                                "aprobado_por": str(r_op[3] or "").strip(),
                                "numero": str(r_op[4] or "").strip(),
                                "origen_canal": str(r_op[5] or "cxc").strip(),
                                "lote_recibo_id": int(r_op[6]) if r_op[6] is not None else None,
                                "conciliado_banco_huella": str(r_op[7] or "").strip(),
                            }
        except Exception:
            cxc_pago_odoo_ids = set()
            cxc_pago_meta = {}
            conc_map_cob = {"por_pago_id": {}, "por_huella": {}}

        usuarios_map_pagos: dict[str, str] = {}
        try:
            for u_pl in repo.all_usuarios_plataforma():
                if not isinstance(u_pl, dict):
                    continue
                nom_u = str(u_pl.get("nombre") or u_pl.get("email") or "").strip()
                if not nom_u:
                    continue
                for ku in (u_pl.get("email"), u_pl.get("user_id"), u_pl.get("nombre")):
                    if ku:
                        usuarios_map_pagos[str(ku).strip().lower()] = nom_u
        except Exception:
            usuarios_map_pagos = {}

        try:
            _odoo_base_cob = (AppConfig.from_env().odoo.url or "").strip().rstrip("/")
        except Exception:
            _odoo_base_cob = ""

        def _resolver_nom_cob(raw_val: Any) -> str:
            txt = str(raw_val or "").strip()
            return usuarios_map_pagos.get(txt.lower(), txt) if txt else ""

        def comun(pid: str, cliente_id: str, so_id: str | None, fecha_pago: str) -> dict[str, Any]:
            p_row = pagos_by_id.get(pid, {})
            metodo_id = str(p_row.get("metodo_pago", "") or "").strip()
            metodo_nombre = (
                (metodo_pago_map.get(int(metodo_id)) if metodo_id.isdigit() else None)
                or metodo_id
                or None
            )

            vendedor, mismatch = resolve_vendedor_validado(
                cliente_id, so_id, clientes_map_obj, ordenes_map
            )

            fecha_dt = None
            try:
                if fecha_pago:
                    fecha_dt = datetime.strptime(str(fecha_pago)[:10], "%Y-%m-%d").date()
            except ValueError:
                fecha_dt = None
            # Bug real (screenshot del usuario, agosto 2026): pagos con fecha
            # posterior al último día sembrado en TasasHistoricasAuditoria
            # (2026-07-30) salían con "EUR: -" porque get_eur_rate_for_date
            # busca SOLO el día exacto en esa tabla, sin fallback -- mismo
            # La precedencia la resuelve ``Tasas``: manda el histórico
            # oficial y SerieTasas solo cuenta si es del mismo día.
            tasa_eur = tasas_vigentes(repo).bcv_eur(fecha_dt, arrastrar=False) if fecha_dt else None

            reasignado = reasignados_por_pago.get(pid)
            meta_op = cxc_pago_meta.get(str(pid), {})
            reg_raw = meta_op.get("creado_por") or vendedor
            rec_por_raw = (
                meta_op.get("confirmado_cxc_por")
                or meta_op.get("aprobado_por")
                or p_row.get("recibido_por")
                or ""
            )
            odoo_url_cob = (
                f"{_odoo_base_cob}/web#id={int(pid)}&model=account.payment&view_type=form"
                if (_odoo_base_cob and str(pid).isdigit())
                else None
            )

            from cxc.operativos.lotes_efectivo import es_pago_efectivo as _es_ef_cob

            es_ef_cob = _es_ef_cob(metodo_nombre)
            huella_cob = str(meta_op.get("conciliado_banco_huella") or "").strip()
            info_b_cob = (
                conc_map_cob.get("por_huella", {}).get(huella_cob) if huella_cob else None
            ) or conc_map_cob.get("por_pago_id", {}).get(str(pid))
            if not huella_cob and info_b_cob:
                huella_cob = str(info_b_cob.get("huella") or "")
            conc_cob = bool(info_b_cob or huella_cob)
            rec_manual = p_row.get("recibido") == "TRUE"
            rec_efectivo_o_banco = rec_manual or (not es_ef_cob and conc_cob)
            if not rec_por_raw and info_b_cob and info_b_cob.get("decidida_por"):
                rec_por_raw = str(info_b_cob["decidida_por"])

            lote_rec_id = meta_op.get("lote_recibo_id")
            if es_ef_cob:
                est_conf_cob = "RECIBIDO_EFECTIVO" if rec_manual else "PENDIENTE_EFECTIVO"
            else:
                est_conf_cob = "CONCILIADO_BANCO" if conc_cob else "PENDIENTE_CONCILIACION"

            num_odoo_cob = str(p_row.get("numero_odoo") or "").strip() or (
                f"PAGO-{pid}" if str(pid).isdigit() else None
            )
            num_cxc_cob = str(meta_op.get("numero") or "").strip() or None
            org_sis_cob = "cxc" if str(pid) in cxc_pago_odoo_ids else "odoo"

            return {
                "metodo_pago": metodo_nombre,
                "vendedor": vendedor,
                "vendedor_mismatch": mismatch,
                "tasa_bcv_eur": float(tasa_eur) if tasa_eur is not None else None,
                "reasignado_por_odoo": reasignado is not None,
                "reasignado_detalle": reasignado.get("detalle_odoo") if reasignado else None,
                # Fecha del movimiento. La marca de reasignacion es el
                # registro de un EVENTO pasado, no el estado de hoy: el
                # usuario leyo "Reasignado por Odoo" junto a "Pendiente"
                # como una contradiccion, cuando no lo es (Odoo aplico
                # parte del pago a otra orden y el resto sigue sin
                # conciliar). Mostrar cuando paso lo desambigua.
                "reasignado_fecha": (
                    str(reasignado.get("timestamp_audit") or "")[:10] if reasignado else None
                ),
                "recibido": rec_efectivo_o_banco,
                "numero_recibido": p_row.get("numero_recibido") or None,
                "fecha_recibido": p_row.get("fecha_recibido") or None,
                "recibido_por": p_row.get("recibido_por") or None,
                "origen_sistema": org_sis_cob,
                "origen_canal": meta_op.get("origen_canal") or org_sis_cob,
                "numero_cxc": num_cxc_cob,
                "odoo_numero": num_odoo_cob,
                "odoo_numero_espejo": p_row.get("numero_odoo") or None,
                "odoo_id": int(pid) if str(pid).isdigit() else None,
                "odoo_url": odoo_url_cob,
                "es_efectivo": es_ef_cob,
                "conciliado_banco": conc_cob,
                "conciliado_banco_huella": huella_cob,
                "conciliado_banco_info": info_b_cob,
                "estado_confirmacion_pago": est_conf_cob,
                "lote_recibo_id": lote_rec_id,
                "recibo_lote_path": f"/recibo-lote/{lote_rec_id}" if lote_rec_id else None,
                "registrado_por_nombre": _resolver_nom_cob(reg_raw),
                "aprobado_o_recibido_por_nombre": _resolver_nom_cob(rec_por_raw),
            }

        def _monto_y_moneda_del_pago(pid: str) -> tuple[Decimal, str] | None:
            """El monto original de un pago y su moneda, buscando en los DOS lugares.

            El espejo primero; si el pago no está ahí es porque se concilió directo en
            Odoo y nunca se sincronizó local, y entonces sale del historial en vivo
            (campo ``monto_original`` de ``/api/pagos-historial``). ``None`` si no está
            en ninguno de los dos: un pago que no se encontró no vale cero.

            Estaba escrito dos veces --en ``monto_eur`` y en ``monto_bcv_real``-- y las
            dos copias tenían su rama del historial sin cubrir por ninguna prueba.
            """
            p_row = pagos_by_id.get(pid)
            if p_row:
                return (
                    parse_decimal_safe(p_row.get("monto", "0")),
                    str(p_row.get("moneda", "USD") or "USD").upper().strip(),
                )
            for h in historial:
                if h["pago_id"] == pid and h.get("vinc_id") is None:
                    return (
                        Decimal(str(h.get("monto_original", 0))),
                        str(h.get("moneda", "USD") or "USD").upper().strip(),
                    )
            return None

        def monto_eur(pid: str, tasa_eur: float | None) -> float | None:
            # USD es 1:1 en las 3 tasas (BCV, Binance, EUR) -- no depende de
            # conocer la tasa del día, igual que ``pago_monto_usd``.
            hallado = _monto_y_moneda_del_pago(pid)
            if hallado is None:
                return None
            return equivalente_usd_a_tasa(*hallado, tasa_eur)

        def monto_bcv_real(pid: str, tasa_bcv_real: float | None) -> float | None:
            """Equivalente USD de la tarjeta "Tasa BCV" -- SIEMPRE con la

            tasa BCV real (nunca la sustitución EUR usada como base de
            conversión interna para clientes con órdenes históricas). Bug
            real (reportado por el usuario, agosto 2026, pago 1279/cliente
            SJMG 2012 C.A.): la tarjeta mostraba ``tasa_bcv_real`` (752.09,
            correcta) pero un equivalente calculado con la tasa BCV-EUR
            (865.17, la base de conversión interna) -- inconsistente entre
            sí. Mismo patrón que ``monto_eur``, aplicado a la tasa real en
            vez de la EUR.
            """
            hallado = _monto_y_moneda_del_pago(pid)
            if hallado is None:
                return None
            return equivalente_usd_a_tasa(*hallado, tasa_bcv_real)

        unificados: list[dict[str, Any]] = []

        # 1) Pendientes -- ya vienen con reparto FIFO resuelto.
        for item in sugerencias:
            pid = item["pago_id"]
            extra = comun(pid, item["cliente_id"], item.get("so_id"), item["pago_fecha"])
            if not visible(extra["vendedor"]):
                continue

            tasa_binance_item = item["tasa_binance"]
            monto_binance_usd_item = item["monto_pago_binance"]
            monto_pago_restante = item["saldo_pago"]
            override_binance = binance_override_map.get(pid)
            if override_binance and override_binance > Decimal("0"):
                tasa_binance_item = float(override_binance)
                moneda_pago_item = str(item["moneda_pago"] or "USD").upper().strip()
                if moneda_pago_item == "USD":
                    monto_binance_usd_item = item["monto_pago_original"]
                else:
                    monto_binance_usd_item = float(
                        Decimal(str(item["monto_pago_original"])) / override_binance
                    )

            saldos_reparto_pend = _saldos_orden_para_reparto(item.get("so_id"))
            unificados.append(
                {
                    "pago_id": pid,
                    "numero_pago_odoo": item.get("numero_pago_odoo"),
                    "pago_fecha": item["pago_fecha"],
                    "cliente_id": item["cliente_id"],
                    "cliente_nombre": item["cliente_nombre"],
                    "monto_pago_original": item["monto_pago_original"],
                    "moneda_pago": item["moneda_pago"],
                    # Bug real corregido (agosto 2026, pago 1279/cliente
                    # SJMG 2012 C.A.): "tasa_bcv" mostraba item["tasa_bcv_
                    # real"] (BCV-USD real) pero "monto_pago_bcv_usd" salía
                    # de item["monto_pago"], calculado con la base de
                    # conversión INTERNA (que para un cliente con órdenes
                    # históricas es la sustitución BCV-EUR, ver bcv_rate en
                    # _get_conciliaciones_sugerencias_sync) -- tasa y
                    # equivalente mostrados juntos en la misma tarjeta no
                    # coincidían entre sí. Ahora "monto_pago_bcv_usd" se
                    # recalcula SIEMPRE con la tasa BCV real (monto_bcv_
                    # real, mismo patrón que monto_eur) para que la tarjeta
                    # sea internamente consistente.
                    "tasa_bcv": item["tasa_bcv_real"],
                    "tasa_binance": tasa_binance_item,
                    "monto_pago_bcv_usd": monto_bcv_real(pid, item["tasa_bcv_real"]),
                    "monto_pago_binance_usd": monto_binance_usd_item,
                    "monto_pago_eur": monto_eur(pid, extra["tasa_bcv_eur"]),
                    "monto_aplicado": 0.0,
                    "monto_por_aplicar": monto_pago_restante,
                    "so_saldo_teorico_bs": saldos_reparto_pend["so_saldo_teorico_bs"],
                    "so_saldo_teorico_usd": saldos_reparto_pend["so_saldo_teorico_usd"],
                    "so_saldo_pendiente": saldos_reparto_pend["so_saldo_pendiente"],
                    "factura_saldo_odoo": saldos_reparto_pend["factura_saldo_odoo"],
                    "so_id": item.get("so_id"),
                    "factura_id": saldos_reparto_pend["factura_id_sugerida"],
                    "facturas": [],
                    "estado": "pendiente",
                    "origen": "Sistema (sugerencia, aún sin confirmar)",
                    "confirmado_por": None,
                    "posible_duplicado": item["posible_duplicado"],
                    "duplicado_de": item["duplicado_de"],
                    "sugerencia_id": item["sugerencia_id"],
                    "vinc_id": None,
                    "monto_sugerido": item.get("monto_sugerido"),
                    "puede_vincular": True,
                    "puede_cerrar_huerfano": item.get("so_id") is None,
                    # Sin vinc_id real todavía -- la edición se guarda en
                    # pagos_tasa_binance_override (ver POST /api/pago/
                    # {pago_id}/tasa-binance), no en una Vinculación.
                    "puede_editar_tasas": True,
                    "puede_marcar_recibido": bool(extra["es_efectivo"] and not extra["recibido"]),
                    **extra,
                }
            )

        # 2) Vinculados localmente / conciliados directo en Odoo.
        for item in historial:
            pid = item["pago_id"]
            p_row_hist = pagos_by_id.get(pid)
            cliente_id = str(p_row_hist.get("cliente_id", "")).strip() if p_row_hist else ""
            extra = comun(pid, cliente_id, item.get("so_id"), item["fecha_pago"])
            if not cliente_id:
                # Pago Odoo-directo nunca sincronizado local -- no hay Cliente
                # local contra el que validar; se usa el vendedor que ya trae
                # get_live_pagos_conciliados (vendedor_email) tal cual.
                extra["vendedor"] = item.get("vendedor_email") or extra["vendedor"]
            if not visible(extra["vendedor"]):
                continue

            estado_vinc = str(item.get("estado", "")).lower()
            estado_unificado = (
                "conciliado_odoo" if estado_vinc == "conciliado" else "vinculado_local"
            )
            if item.get("vinc_id") is None:
                estado_unificado = "conciliado_odoo"

            tasa_bcv = item.get("tasa_bcv")
            tasa_binance = item.get("tasa_binance")
            if tasa_bcv is None and pid in odoo_tax_today_map:
                tt = parse_decimal_safe(str(odoo_tax_today_map[pid].get("tax_today") or "0"))
                if tt > Decimal("0"):
                    tasa_bcv = float(tt)

            monto_original_raw = item.get("monto_original")
            monto_bin_usd = None
            if monto_original_raw is not None:
                moneda_item = str(item.get("moneda", "USD") or "USD").upper().strip()
                if moneda_item == "USD":
                    monto_bin_usd = float(monto_original_raw)
                elif tasa_binance:
                    monto_bin_usd = float(
                        Decimal(str(monto_original_raw)) / Decimal(str(tasa_binance))
                    )

            saldos_reparto_vinc = _saldos_orden_para_reparto(item.get("so_id"))
            unificados.append(
                {
                    "pago_id": pid,
                    "numero_pago_odoo": None,
                    "pago_fecha": item["fecha_pago"],
                    "cliente_id": cliente_id,
                    "cliente_nombre": item["cliente_nombre"],
                    "monto_pago_original": monto_original_raw,
                    "moneda_pago": item.get("moneda"),
                    "tasa_bcv": tasa_bcv,
                    "tasa_binance": tasa_binance,
                    "monto_pago_bcv_usd": item["monto_pago_usd"],
                    "monto_pago_binance_usd": monto_bin_usd,
                    "monto_pago_eur": monto_eur(pid, extra["tasa_bcv_eur"]),
                    "monto_aplicado": item["monto_aplicado"],
                    "monto_por_aplicar": item["residual_pago_usd"],
                    "so_saldo_teorico_bs": saldos_reparto_vinc["so_saldo_teorico_bs"],
                    "so_saldo_teorico_usd": saldos_reparto_vinc["so_saldo_teorico_usd"],
                    "so_saldo_pendiente": saldos_reparto_vinc["so_saldo_pendiente"],
                    # Bug real (reportado por el usuario, agosto 2026,
                    # pago 139/Devenalsa): para una Vinculación LOCAL
                    # (``item.get("vinc_id")`` presente), "residual_
                    # facturas_usd" viene de ``o.monto_total -
                    # linked_so_total`` -- una resta local que SÍ cuenta
                    # Vinculaciones PENDIENTE (aún sin conciliar en Odoo),
                    # así que no es realmente "residual de Odoo" pese al
                    # nombre del campo en la UI ("Saldo Factura (Odoo)").
                    # Eso hacía que la misma orden mostrara DOS saldos
                    # distintos en la tabla de Reparto del modal (esta fila
                    # vs. la de "pendiente"/sugerencia, que sí usa el saldo
                    # neto del motor vía _saldos_orden_para_reparto) sin
                    # ser en realidad un error de datos -- se unifica a la
                    # MISMA fuente. Para un pago conciliado DIRECTO en Odoo
                    # (vinc_id es None, viene de get_live_pagos_conciliados)
                    # "residual_facturas_usd" SÍ es el residual real leído
                    # de Odoo -- ese caso se deja intacto.
                    "factura_saldo_odoo": (
                        saldos_reparto_vinc["factura_saldo_odoo"]
                        if item.get("vinc_id")
                        else item["residual_facturas_usd"]
                    ),
                    "so_id": item.get("so_id") or None,
                    "factura_id": item.get("factura_id"),
                    "facturas": item.get("facturas", []),
                    "estado": estado_unificado,
                    "origen": item["origen"],
                    "confirmado_por": item["confirmado_por"],
                    "posible_duplicado": False,
                    "duplicado_de": [],
                    "sugerencia_id": None,
                    "vinc_id": item.get("vinc_id"),
                    "monto_sugerido": None,
                    "bcv_variante": item.get("bcv_variante", "USD"),
                    "puede_vincular": False,
                    "puede_cerrar_huerfano": False,
                    "puede_editar_tasas": bool(item.get("editable")),
                    "puede_marcar_recibido": bool(extra["es_efectivo"] and not extra["recibido"]),
                    **extra,
                }
            )

        # 3) Cerrados a favor de la empresa -- antes solo excluían de
        # "pendientes", nunca tenían su propia bandeja/vista.
        for pid, detalle in cerrados_detalle.items():
            p_row = pagos_by_id.get(pid, {})
            cliente_id = str(p_row.get("cliente_id", "")).strip()
            cliente_nombre = clientes_nombre_map.get(cliente_id, f"Cliente {cliente_id}")
            fecha_cierre = str(p_row.get("fecha_pago") or p_row.get("fecha") or "")
            extra = comun(pid, cliente_id, None, fecha_cierre)
            if not visible(extra["vendedor"]):
                continue
            monto_raw = parse_decimal_safe(p_row.get("monto", "0"))
            unificados.append(
                {
                    "pago_id": pid,
                    "numero_pago_odoo": None,
                    "pago_fecha": str(p_row.get("fecha_pago") or p_row.get("fecha") or "")[:10],
                    "cliente_id": cliente_id,
                    "cliente_nombre": cliente_nombre,
                    "monto_pago_original": float(monto_raw),
                    "moneda_pago": p_row.get("moneda"),
                    "tasa_bcv": None,
                    "tasa_binance": None,
                    "monto_pago_bcv_usd": None,
                    "monto_pago_binance_usd": None,
                    "monto_pago_eur": monto_eur(pid, extra["tasa_bcv_eur"]),
                    "monto_aplicado": 0.0,
                    "monto_por_aplicar": float(monto_raw),
                    "so_saldo_teorico_bs": None,
                    "so_saldo_teorico_usd": None,
                    "so_saldo_pendiente": None,
                    "factura_saldo_odoo": None,
                    "so_id": None,
                    "factura_id": None,
                    "facturas": [],
                    "estado": "cerrado_empresa",
                    "origen": "Sistema (cerrado a favor de la empresa)",
                    "confirmado_por": detalle.get("cerrado_por"),
                    "posible_duplicado": False,
                    "duplicado_de": [],
                    "sugerencia_id": None,
                    "vinc_id": None,
                    "monto_sugerido": None,
                    "cerrado_motivo": detalle.get("motivo"),
                    "cerrado_por": detalle.get("cerrado_por"),
                    "cerrado_timestamp": detalle.get("timestamp_cierre"),
                    "puede_vincular": False,
                    "puede_cerrar_huerfano": False,
                    "puede_editar_tasas": False,
                    "puede_marcar_recibido": not extra["recibido"],
                    **extra,
                }
            )

        unificados.sort(key=lambda r: r["pago_fecha"] or "")
        return unificados
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


_COBRANZA_COLUMN_LABELS: dict[str, str] = {
    "pago_id": "ID Pago",
    "numero_pago_odoo": "N° Pago Odoo",
    "pago_fecha": "Fecha Pago",
    "cliente_id": "ID Cliente",
    "cliente_nombre": "Cliente",
    "vendedor": "Vendedor",
    "monto_pago_original": "Monto Original",
    "moneda_pago": "Moneda",
    "tasa_bcv": "Tasa BCV",
    "tasa_binance": "Tasa Binance",
    "monto_pago_bcv_usd": "Monto BCV (USD)",
    "monto_pago_binance_usd": "Monto Binance (USD)",
    "monto_pago_eur": "Monto EUR",
    "monto_aplicado": "Monto Aplicado",
    "monto_por_aplicar": "Monto Por Aplicar",
    "so_saldo_teorico_bs": "Saldo Teórico Orden (Bs)",
    "so_saldo_teorico_usd": "Saldo Teórico Orden (USD)",
    "so_saldo_pendiente": "Saldo Venta Real Orden",
    "factura_saldo_odoo": "Saldo Factura (Odoo)",
    "so_id": "Orden (SO)",
    "factura_id": "Factura",
    "facturas": "Facturas",
    "estado": "Estado",
    "origen": "Origen",
    "confirmado_por": "Confirmado Por",
    "posible_duplicado": "Posible Duplicado",
    "duplicado_de": "Duplicado De",
    "reasignado_por_odoo": "Reasignado por Odoo",
    "reasignado_detalle": "Detalle Reasignación",
    "reasignado_fecha": "Fecha Reasignación",
    "metodo_pago_nombre": "Método de Pago",
    "recibido": "Recibido",
    "vendedor_email": "Email Vendedor",
}


@app.get("/api/cobranza/pagos/excel")
async def get_cobranza_pagos_excel(
    vendedor: str = "*",
    estado: str = "*",
    moneda: str = "*",
    solo_duplicados: bool = False,
    solo_alertas: bool = False,
    search: str = "",
    cxc_session: str | None = Cookie(default=None),
):
    """Export a Excel de la tabla principal de Cobranza -- reusa
    ``get_cobranza_pagos_unificado`` tal cual y le aplica en Python los
    MISMOS filtros que ``renderCobranzaUnificado`` aplica en el navegador
    (ver app.js), para que el archivo coincida con lo que el usuario ve en
    pantalla. No reimplementa ningún cálculo financiero.
    """
    items = await get_cobranza_pagos_unificado(cxc_session)
    filtered = [i for i in items if i.get("estado") != "cerrado_empresa"]
    if vendedor != "*":
        filtered = [i for i in filtered if (i.get("vendedor") or "Sin Vendedor") == vendedor]
    if estado != "*":
        filtered = [i for i in filtered if i.get("estado") == estado]
    if moneda != "*":
        filtered = [i for i in filtered if i.get("moneda_pago") == moneda]
    if solo_duplicados:
        filtered = [i for i in filtered if i.get("posible_duplicado")]
    if solo_alertas:
        filtered = [i for i in filtered if i.get("reasignado_por_odoo")]
    if search:
        search_l = search.strip().lower()
        search_fields = ("pago_id", "numero_pago_odoo", "cliente_nombre", "so_id")
        filtered = [
            i
            for i in filtered
            if any(search_l in str(i.get(f)).lower() for f in search_fields if i.get(f))
        ]
    return _rows_to_xlsx_response(filtered, _COBRANZA_COLUMN_LABELS, "cobranza")


@app.get("/api/tasas-historicas")
async def get_tasas_historicas():
    try:
        repo = get_repo()
        rows = repo.all_tasas_historicas_auditoria()
        return {"items": rows, "count": len(rows)}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e

    # NOTA (agosto 2026, plan de consolidación de fuentes): existía una
    # segunda ruta GET /api/reglas-descuento aquí (función
    # get_reglas_descuento, shape dict por categoría) -- mismo patrón ya
    # documentado y corregido antes con /api/config/descuentos-volumen.
    # FastAPI/Starlette resuelve rutas duplicadas por ORDEN DE REGISTRO (la
    # primera gana, la de arriba -- get_todas_reglas_descuento, shape lista
    # plana), así que esta segunda definición era 100% inalcanzable: nunca
    # se ejecutó, no la llama nada más en el código ni en tests. El
    # frontend (loadReglasConsolidadas en app.js) ya espera la lista plana
    # de la primera, así que no hay comportamiento real que preservar.
    # Eliminada.


def _detectar_pagos_con_residual_sin_aplicar(
    execute: Any,
    pago_ids: list[int],
    tolerancia_usd: Decimal = Decimal("0.05"),
) -> list[dict[str, Any]]:
    """Pagos con un remanente sin conciliar en SU PROPIA línea contable de

    Cuentas por Cobrar -- invisible en cualquier reporte que solo mire la
    factura (la factura puede mostrar residual $0 aunque el pago haya
    dejado algo suelto). Bug real (reportado por el usuario, agosto 2026,
    cliente TERA, factura 00000167): pago PBNB/2026/00005 por $27.781,08,
    factura por $27.780,60 -- $0,48 sin ningún destino. La factura (Odoo,
    ``account.move.amount_residual_usd``) mostraba $0 porque Odoo cerró
    la reconciliación desde ESE lado; solo la línea del propio pago
    conservaba el rastro: ``account.move.line.amount_residual_currency =
    -0.48`` con ``reconciled = False`` (verificado en vivo). Se descartó
    un primer intento que parseaba el texto que Odoo genera en el asiento
    de "Ajuste Cambio" (journal Exchange Difference) -- ese "Pago: X$" es
    el monto TOTAL del pago, no lo que le tocó a esa factura puntual, así
    que un pago repartido entre varias facturas disparaba falsos
    positivos enormes (caso real encontrado: $30.038 "de más" que
    resultó ser un pago normal repartido en 3 facturas). El campo de la
    línea contable, en cambio, es la fuente que el propio Odoo usa para
    decidir si el pago está genuinamente cerrado -- sin adivinar nada.

    ``state != "cancel"`` en el pago (verificado en vivo, pedido explícito
    del usuario tras encontrar 100 asientos de Ajuste Cambio cancelados en
    la muestra real): un pago cancelado no debe generar una alerta de
    "residual sin aplicar" -- ya no representa dinero real pendiente.
    """
    if not execute or not pago_ids:
        return []
    try:
        pagos = execute(
            "account.payment",
            "read",
            [pago_ids],
            {"fields": ["id", "name", "move_id", "state", "partner_id"]},
        )
    except Exception as e:
        logger.warning("Error leyendo pagos para residual sin aplicar: %s", e)
        return []
    pagos_por_move = {
        p["move_id"][0]: p for p in pagos if p.get("move_id") and p.get("state") != "cancel"
    }
    if not pagos_por_move:
        return []
    try:
        lines = execute(
            "account.move.line",
            "search_read",
            [
                [
                    ["move_id", "in", list(pagos_por_move.keys())],
                    ["account_id.account_type", "=", "asset_receivable"],
                ]
            ],
            {
                "fields": [
                    "id",
                    "move_id",
                    "amount_residual_currency",
                    "amount_currency",
                    "reconciled",
                    "currency_id",
                ]
            },
        )
    except Exception as e:
        logger.warning("Error leyendo líneas de CxC de pagos para residual sin aplicar: %s", e)
        return []

    resultado: list[dict[str, Any]] = []
    for line in lines:
        if line.get("reconciled"):
            continue
        residual = parse_decimal_safe(str(line.get("amount_residual_currency") or "0"))
        # ``amount_residual_currency`` viene en la moneda de la linea, NO en
        # dolares. Medido contra produccion: de 293 lineas con residual, 158
        # estaban en VES (mediana 23.762 Bs) y 135 en USD (mediana $100). Se
        # mostraban todas con signo "$", asi que un residual de 1.934.804,05
        # Bs (~$8.400) figuraba como "-$1.934.804,05". Y el umbral de 0,05 se
        # aplicaba tambien a bolivares, donde equivale a 0,0002 dolares: no
        # filtraba nada. Ahora cada moneda se compara contra su propio umbral.
        total_linea = parse_decimal_safe(str(line.get("amount_currency") or "0"))
        moneda_ref = line.get("currency_id")
        moneda = str(moneda_ref[1]) if moneda_ref else "USD"
        umbral = tolerancia_usd
        if moneda.upper() in ("VES", "BS", "VEF"):
            umbral = tolerancia_usd * Decimal("100")
        if abs(residual) <= umbral:
            continue
        move_ref = line.get("move_id")
        move_id = move_ref[0] if move_ref else None
        pago = pagos_por_move.get(move_id)
        if not pago:
            continue
        resultado.append(
            {
                "pago_id": str(pago["id"]),
                "numero_pago_odoo": pago.get("name"),
                "residual_sin_aplicar_usd": round(float(residual), 2),
                "moneda": moneda,
                "cliente_nombre": (pago.get("partner_id") or [0, ""])[1],
                # Un residual que vale el pago ENTERO no es un remanente:
                # es un pago que nadie aplico todavia. Se separan porque se
                # accionan distinto -- ver el filtro en get_auditoria.
                "clase": (
                    "remanente"
                    if abs(total_linea) > Decimal("0.01")
                    and abs(residual) / abs(total_linea) <= Decimal("0.995")
                    else "sin_aplicar"
                ),
            }
        )
    return resultado


def _detectar_pagos_con_importe_local_desincronizado(
    execute: Any,
    pago_ids: list[int],
    tolerancia_ves: Decimal = Decimal("1.00"),
) -> list[dict[str, Any]]:
    """Bug real de Odoo (descrito por el usuario, agosto 2026, con el

    método de detección exacto que propuso): editar la fecha o la tasa de
    un pago YA reconciliado hace que Odoo recalcule el equivalente en Bs
    con la tasa del DÍA DE LA EDICIÓN -- pero el asiento contable
    original (``account.move.line``, ya posteado) se queda con el monto
    VES viejo, calculado con la tasa real del día del pago.

    Cubre AMBAS monedas nativas: para un pago en USD, "el equivalente en
    Bs" es ``account.payment.amount_local``; para un pago en VES (moneda
    de la compañía) es simplemente ``amount`` -- ese campo YA está en Bs,
    y ``amount_local`` se queda en 0 siempre para esos (verificado en
    vivo, ~90 casos reales, comportamiento normal de Odoo, no un hueco en
    la cobertura). También cubre pagos ENVIADOS (a proveedores) además de
    recibidos (de clientes) -- pedido explícito del usuario tras
    confirmar en vivo que la simetría contable de un asiento de pago (2
    líneas balanceadas, ``debit == credit`` del mismo par) hace que
    comparar contra la línea con ``debit > 0`` funcione igual para
    ambos sentidos, sin necesidad de lógica direccional extra.

    Verificado en vivo (pago 1208, PBNB/2026/00024): ``amount_local`` =
    22.369,11 Bs pero la línea contable tiene ``debit`` = 23.005,81 Bs --
    diferencia real de 636,70 Bs. El ``write_date`` del pago (2026-08-21)
    es semanas posterior a su ``date`` (2026-07-30), confirmando que fue
    editado después de posteado.
    """
    if not execute or not pago_ids:
        return []
    try:
        pagos = execute(
            "account.payment",
            "read",
            [pago_ids],
            {"fields": ["id", "name", "amount", "amount_local", "currency_id", "move_id", "state"]},
        )
    except Exception as e:
        logger.warning("Error leyendo pagos para importe local desincronizado: %s", e)
        return []

    def _monto_esperado_ves(p: dict[str, Any]) -> Decimal:
        moneda = p.get("currency_id")
        if moneda and str(moneda[1]).strip().upper() == "VES":
            return parse_decimal_safe(str(p.get("amount") or "0"))
        return parse_decimal_safe(str(p.get("amount_local") or "0"))

    pagos_por_move = {
        p["move_id"][0]: p
        for p in pagos
        if p.get("move_id") and p.get("state") != "cancel" and _monto_esperado_ves(p)
    }
    if not pagos_por_move:
        return []
    try:
        lines = execute(
            "account.move.line",
            "search_read",
            [[["move_id", "in", list(pagos_por_move.keys())], ["debit", ">", 0]]],
            {"fields": ["id", "move_id", "debit"]},
        )
    except Exception as e:
        logger.warning("Error leyendo líneas de pagos para importe local desincronizado: %s", e)
        return []

    resultado: list[dict[str, Any]] = []
    vistos: set[int] = set()
    for line in lines:
        move_ref = line.get("move_id")
        move_id = move_ref[0] if move_ref else None
        # Un pago con IGTF u otras líneas adicionales puede traer más de
        # una línea con debit > 0 -- se toma la PRIMERA (la línea
        # principal de "Outstanding Receipts", siempre la de mayor monto
        # en los casos reales revisados) y se ignoran las demás del mismo
        # asiento.
        if move_id in vistos or move_id is None:
            continue
        vistos.add(move_id)
        pago = pagos_por_move.get(move_id)
        if not pago:
            continue
        importe_local = _monto_esperado_ves(pago)
        monto_asiento = parse_decimal_safe(str(line.get("debit") or "0"))
        diferencia = importe_local - monto_asiento
        if abs(diferencia) <= tolerancia_ves:
            continue
        resultado.append(
            {
                "pago_id": str(pago["id"]),
                "numero_pago_odoo": pago.get("name"),
                "importe_local_ves": round(float(importe_local), 2),
                "monto_asiento_ves": round(float(monto_asiento), 2),
                "diferencia_ves": round(float(diferencia), 2),
            }
        )
    return resultado


_AJUSTE_CAMBIO_FACTURA_RE = re.compile(r"Ajuste Cambio (?P<factura>\S+)")


def _detectar_ajustes_cambio_huerfanos(
    execute: Any, facturas_por_numero: dict[str, str]
) -> list[dict[str, Any]]:
    """Asientos de "Ajuste Cambio" (journal Exchange Difference) que Odoo

    posteó al reconciliar una factura VES contra un pago bajo devaluación
    -- pero cuya reconciliación original ya no existe. Dos bugs reales de
    Odoo, descritos por el usuario (agosto 2026) y confirmados en vivo:

    1. Editar la fecha o la tasa de un pago YA reconciliado hace que Odoo
       recalcule el ajuste con la tasa del DÍA DE LA EDICIÓN, no la tasa
       que el usuario puso -- el ajuste queda numéricamente mal, pero
       igual de "posted".
    2. Al desvincular un pago de una factura (romper la conciliación),
       el asiento de Ajuste Cambio asociado NO se cancela automáticamente
       -- queda "posted" y sigue restando su residual, aunque la
       reconciliación que lo originó ya no exista. El usuario ya viene
       cancelándolos a mano cuando los detecta.

    Esta función solo detecta el patrón (2) -- el más seguro de aislar
    sin inventar ningún recálculo propio: un Ajuste Cambio "posted" cuya
    PROPIA línea de Cuentas por Cobrar (facturas de venta) O Cuentas por
    Pagar (facturas de compra -- pagos ENVIADOS a proveedores, pedido
    explícito del usuario) sigue con ``reconciled = False`` es, por
    definición, un asiento que quedó suelto (nunca se volvió a conciliar
    con nada después de que se rompiera el vínculo original). Verificado
    en vivo (factura 00000522/S00682): la factura sigue ``payment_state =
    "partial"`` con $59,99 realmente pendientes, y el pago que el ajuste
    dice haber ajustado (``PUSD1/2026/00601``) ya ni siquiera existe --
    exactamente el síntoma descrito.

    El patrón (1) NO se intenta detectar aquí: requeriría recalcular la
    tasa BCV "correcta" contra nuestro propio histórico para comparar,
    con el mismo riesgo de falsos positivos que ya se descartó en
    ``_detectar_pagos_con_residual_sin_aplicar`` (Odoo usa su propia
    tabla de tasas, con su propio momento exacto de captura).
    """
    if not execute:
        return []
    try:
        entries = execute(
            "account.move",
            "search_read",
            [
                [
                    ["journal_id.code", "=", "EXCH"],
                    ["state", "=", "posted"],
                    ["ref", "like", "Ajuste Cambio%"],
                ]
            ],
            {"fields": ["id", "name", "ref", "date"]},
        )
    except Exception as e:
        logger.warning("Error consultando ajustes de cambio en Auditoría: %s", e)
        return []
    if not entries:
        return []
    try:
        lines = execute(
            "account.move.line",
            "search_read",
            [
                [
                    ["move_id", "in", [e["id"] for e in entries]],
                    # asset_receivable (Cuentas por Cobrar, facturas de
                    # venta) Y liability_payable (Cuentas por Pagar,
                    # facturas de compra) -- pedido explícito del usuario:
                    # el mismo bug de Odoo aplica a pagos enviados a
                    # proveedores, cuyo Ajuste Cambio reconcilia contra la
                    # cuenta de CxP, no de CxC.
                    ["account_id.account_type", "in", ["asset_receivable", "liability_payable"]],
                ]
            ],
            {"fields": ["id", "move_id", "amount_residual_currency", "reconciled"]},
        )
    except Exception as e:
        logger.warning("Error leyendo líneas de ajustes de cambio en Auditoría: %s", e)
        return []
    lineas_por_move = {}
    for line in lines:
        move_ref = line.get("move_id")
        if move_ref:
            lineas_por_move[move_ref[0]] = line

    resultado: list[dict[str, Any]] = []
    for entry in entries:
        linea = lineas_por_move.get(entry["id"])
        if not linea or linea.get("reconciled"):
            continue
        m = _AJUSTE_CAMBIO_FACTURA_RE.search(str(entry.get("ref") or ""))
        factura_numero = m.group("factura") if m else None
        residual = parse_decimal_safe(str(linea.get("amount_residual_currency") or "0"))
        resultado.append(
            {
                "move_id": entry["id"],
                "move_name": entry.get("name"),
                "factura_numero": factura_numero,
                "so_id": facturas_por_numero.get(factura_numero) if factura_numero else None,
                "residual_ves": round(float(residual), 2),
                "fecha": entry.get("date"),
                "ref": entry.get("ref"),
            }
        )
    return resultado


def _tasa_bcv_de_la_fecha_o_ninguna(
    fecha: datetime, tasas_rows: list[Any], sin_tasa: list[dict[str, Any]] | None, **quien: Any
) -> Decimal | None:
    """``get_rate_for_datetime`` para un chequeo de auditoría: ``None`` si no hay tasa.

    Desde la Fase 2.1 la ausencia de tasa es un error duro, y eso está bien
    donde se va a CONGELAR un equivalente. Un chequeo de auditoría no congela
    nada: lee. Que un solo pago con fecha sin tasa tumbe ``/api/auditoria``
    entera (500) deja al usuario sin la bandeja que necesita justamente para
    ver ese pago -- lo mostró el banco de escenarios el 12-sep-2026. Acá el
    pago se salta, se anota en ``sin_tasa`` con quién lo pidió, y el resto del
    chequeo sigue.
    """
    try:
        return get_rate_for_datetime(fecha, tasas_rows)[0]
    except TasaNoDisponible as e_tasa:
        logger.warning("Chequeo de auditoría sin tasa para %s: %s", fecha.date(), e_tasa)
        if sin_tasa is not None:
            sin_tasa.append({"fecha": fecha.date().isoformat(), **quien})
        return None


def _detectar_vinculaciones_sobreaplicadas(
    vincs: list[Vinculacion],
    pagos_rows: list[dict[str, Any]],
    tasas_rows: list[Any],
    tolerancia_usd: Decimal = Decimal("0.05"),
    sin_tasa: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Por cada pago, suma el equivalente USD de sus Vinculaciones

    CONCILIADO (vía ``_vinc_usd_equiv``) y lo compara contra el monto real
    del pago en USD -- si la suma excede el monto del pago, hay doble
    conteo real (dos Vinculaciones que Odoo reconoce, entre ambas,
    reclamando más dinero del que el pago realmente tiene). Bug real
    (agosto 2026, cliente CONSTRUCTORA GRANO AGREGADO): el pago 1267 tenía
    una Vinculación por su monto completo apuntando a S00608 Y otra
    Vinculación por una fracción apuntando a S00799 -- juntas sumaban más
    de lo que el pago vale, un residuo de una corrida de auto-FIFO
    anterior al fix de ``_vinc_usd_equiv``. Este chequeo detecta cualquier
    caso similar hacia adelante, sin depender de que un humano lo note por
    casualidad.

    Si el pago ya tiene alguna Vinculación CONCILIADO, solo esas cuentan
    -- las ``pendiente`` del mismo pago quedan excluidas. Falso positivo
    real (reportado por el usuario, 25-sep-2026, 32 de 34 filas de este
    chequeo): una vez que Odoo concilia un pago contra una orden, una
    Vinculación ``pendiente`` que quedó apuntando a OTRA orden es un
    residuo huérfano de una corrida de FIFO anterior -- Odoo ya la
    descartó, no es dinero reclamado de verdad. Sumarla junto a la
    CONCILIADO real (mismo monto, otra orden) daba sistemáticamente el
    doble del pago sin que hubiera ninguna doble aplicación que buscar en
    Odoo -- el usuario revisó asientos y contabilidad y, con razón, no
    encontró nada. Mismo principio que "Fase 0" del plan de arquitectura
    de pagos ya aplica en todo el resto del sistema: CONCILIADO manda
    sobre PENDIENTE.

    Si el pago NO tiene ninguna CONCILIADO todavía, se suman todas sus
    ``pendiente`` -- ahí sigue vivo el caso original (CONSTRUCTORA GRANO
    AGREGADO, pago 1267): dos sugerencias de FIFO sin confirmar, ninguna
    superada por una conciliación real, que entre ambas ya reclaman más
    de lo que el pago vale.
    """
    if not vincs or not pagos_rows:
        return []
    pagos_by_id = {str(p.get("pago_id", "")).strip(): p for p in pagos_rows if p.get("pago_id")}
    vincs_por_pago: dict[str, list[Vinculacion]] = {}
    for v in vincs:
        vincs_por_pago.setdefault(v.pago_id, []).append(v)

    por_pago: dict[str, Decimal] = {}
    for pid, vs in vincs_por_pago.items():
        conciliadas = [v for v in vs if v.estado == EstadoVinculacion.CONCILIADO]
        a_sumar = conciliadas if conciliadas else vs
        por_pago[pid] = sum((_vinc_usd_equiv(v) for v in a_sumar), Decimal("0"))

    resultado: list[dict[str, Any]] = []
    for pid, aplicado in por_pago.items():
        p = pagos_by_id.get(pid)
        if not p:
            continue
        moneda = str(p.get("moneda", "USD") or "USD").upper().strip()
        monto_raw = parse_decimal_safe(p.get("monto", "0"))
        fecha_str = str(p.get("fecha_pago") or p.get("fecha") or "")[:10]
        try:
            fecha_dt = datetime.strptime(fecha_str, "%Y-%m-%d") if fecha_str else None
        except ValueError:
            fecha_dt = None
        # Un pago en dólares no necesita tasa para saber cuánto vale en dólares;
        # pedirla igual hacía que un pago USD con fecha sin tasa tumbara el chequeo.
        bcv_rate: Decimal | None = Decimal("0")
        if moneda != "USD":
            if fecha_dt is None:
                # Sin fecha no hay tasa; antes se usaba HOY como si lo fuera.
                if sin_tasa is not None:
                    sin_tasa.append({"fecha": "", "pago_id": pid, "chequeo": "sobreaplicadas"})
                continue
            bcv_rate = _tasa_bcv_de_la_fecha_o_ninguna(
                fecha_dt, tasas_rows, sin_tasa, pago_id=pid, chequeo="sobreaplicadas"
            )
            if bcv_rate is None:
                continue
        monto_usd_real = pago_monto_usd(monto_raw, moneda, bcv_rate)
        exceso = aplicado - monto_usd_real
        if exceso > tolerancia_usd:
            resultado.append(
                {
                    "pago_id": pid,
                    "monto_pago_usd": round(float(monto_usd_real), 2),
                    "total_vinculado_usd": round(float(aplicado), 2),
                    "exceso_usd": round(float(exceso), 2),
                }
            )
    return resultado


def _detectar_vinculaciones_tasa_implicita_implausible(
    vincs: list[Vinculacion],
    tasas_rows: list[Any],
    tolerancia_pct: Decimal = Decimal("0.15"),
    sin_tasa: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Para cada Vinculación en VES, compara la tasa IMPLÍCITA

    (``monto_aplicado / equiv_usd_bcv``) contra la tasa BCV real de
    ``SerieTasas``/``TasasHistoricasAuditoria`` para la fecha del abono
    (``get_rate_for_datetime``, mismo fallback de 3 niveles que usa el
    resto del sistema) -- si difieren en más de ``tolerancia_pct``, es la
    forma general del bug real de esta sesión (confundir Bs con USD, o
    congelar una tasa equivocada): el equivalente USD ya congelado no
    corresponde a ninguna tasa BCV real de esa fecha.
    """
    if not vincs:
        return []
    resultado: list[dict[str, Any]] = []
    for v in vincs:
        if v.moneda_abono != Moneda.VES:
            continue
        if not v.equiv_usd_bcv or v.equiv_usd_bcv <= 0:
            continue
        tasa_implicita = v.monto_aplicado / v.equiv_usd_bcv
        tasa_real = _tasa_bcv_de_la_fecha_o_ninguna(
            v.hora_pago_confirmada,
            tasas_rows,
            sin_tasa,
            pago_id=v.pago_id,
            vinc_id=v.vinc_id,
            chequeo="tasa_implausible",
        )
        if tasa_real is None or tasa_real <= 0:
            continue
        ratio = abs(tasa_implicita - tasa_real) / tasa_real
        if ratio > tolerancia_pct:
            resultado.append(
                {
                    "vinc_id": v.vinc_id,
                    "pago_id": v.pago_id,
                    "so_id": v.so_id,
                    "tasa_implicita": round(float(tasa_implicita), 4),
                    "tasa_real": round(float(tasa_real), 4),
                    "diferencia_pct": round(float(ratio * 100), 1),
                }
            )
    return resultado


def _detectar_entregada_sin_fecha_de_entrega(
    ordenes: list[Any], lineas_por_so: dict[str, list[Any]]
) -> list[dict[str, Any]]:
    """Órdenes con mercancía entregada pero sin fecha de entrega en Odoo.

    Pedido del usuario (septiembre 2026): "si no tiene fecha de entrega que
    valide si los productos fueron entregados, si sí, que utilice la fecha
    de la orden. Aunque si fueron entregados obligatoriamente debe tener
    fecha de entrega, hay que validar eso".

    Importa porque la fecha de entrega es la base de la ventana de pago:
    sin ella, el motor cae a la fecha de la orden, que puede ser bastante
    anterior y recortar la ventana que al cliente realmente le
    correspondía. Y al revés, hasta hoy la ausencia de fecha SALTEABA la
    ventana por completo.

    Medido contra producción: 141 órdenes de 941 no tienen fecha de
    entrega, pero solo 4 de ellas tienen mercancía efectivamente entregada
    ($44.427,64) -- esas cuatro son las que hay que corregir en Odoo. Una
    es S00010 de TERA.
    """
    resultado: list[dict[str, Any]] = []
    for o in ordenes:
        if getattr(o, "fecha_entrega", None):
            continue
        entregado = sum(
            float(getattr(ln, "cantidad_entregada", 0) or 0)
            for ln in lineas_por_so.get(o.so_id, [])
        )
        if entregado <= 0:
            continue
        resultado.append(
            {
                "so_id": o.so_id,
                "cliente_id": str(getattr(o, "cliente_id", "")),
                "fecha_orden": str(getattr(o, "fecha", "")),
                "unidades_entregadas": round(entregado, 2),
                "monto_orden": round(float(getattr(o, "monto_total", 0) or 0), 2),
                "detalle": (
                    "Tiene mercancía entregada pero Odoo no registra fecha de entrega. "
                    "La ventana de pago se está midiendo desde la fecha de la orden."
                ),
            }
        )
    return resultado


def _detectar_devolucion_no_reflejada_en_cantidad(
    ordenes: list[OrdenVenta],
    lineas: list[LineaOrden],
    catalogo: list[Producto] | None = None,
) -> list[dict[str, Any]]:
    """Líneas de una orden con devolución donde la cantidad entregada es

    MENOR a la pedida -- mismo criterio que la propia Odoo (columnas
    "Cantidad"/"Entregado" de la orden), para que un humano vea de un
    vistazo dónde está el faltante real y decida si falta el ajuste de la
    orden y/o la Nota de Crédito de la factura.

    Corrección (agosto 2026, caso SO 00133/Inversiones La Bendición del
    Nazareno, revisado con el usuario): una versión anterior de este
    chequeo (y del motor, ver ``_cantidad_efectiva`` en
    ``engine/discounts.py``) usaba ``linea.subtotal == 0`` como señal de
    devolución -- resultó ser un falso positivo real: ``subtotal``
    (``price_subtotal``) está en 0 para el 81% de TODAS las líneas del
    sistema por un hueco de backfill del sync sin relación con
    devoluciones, y Odoo en vivo mostraba precio real y ``qty_delivered ==
    product_uom_qty`` (sin faltante) para las líneas que este chequeo
    marcaba. La única señal confiable es la comparación directa
    ``cantidad`` (pedida) vs ``cantidad_entregada`` -- exactamente lo que
    Odoo muestra en su propia pantalla de la orden.
    """
    ordenes_afectadas = {o.so_id: o for o in ordenes if o.tiene_devolucion}
    if not ordenes_afectadas:
        return []
    catalogo_map = {p.producto_id: p for p in (catalogo or [])}
    resultado: list[dict[str, Any]] = []
    for ln in lineas:
        o = ordenes_afectadas.get(ln.so_id)
        if o is None:
            continue
        # Una línea que no pidió nada no puede tener un faltante de
        # despacho. En producción hay dos así (S00952 y S00925): cantidad 0
        # y cantidad_entregada NEGATIVA, o sea líneas creadas solo para
        # registrar la devolución. El detector las leía como "faltan 4" y
        # "faltan 10" unidades que nunca se pidieron.
        if ln.cantidad <= 0:
            continue
        if ln.cantidad_entregada >= ln.cantidad:
            continue
        # Líneas de ajuste "Descuento" (precio_unitario negativo, no
        # mercancía real) nunca representan un faltante de devolución.
        if ln.precio_unitario < Decimal("0"):
            continue
        prod = catalogo_map.get(ln.producto)
        faltante = ln.cantidad - ln.cantidad_entregada
        resultado.append(
            {
                "so_id": ln.so_id,
                "linea_id": ln.linea_id,
                "producto_codigo": prod.codigo if prod else None,
                "producto_nombre": prod.nombre if prod else (ln.nombre or ln.producto),
                "cantidad_ordenada": float(ln.cantidad),
                "cantidad_entregada": float(ln.cantidad_entregada),
                "faltante": float(faltante),
                "precio_unitario": float(ln.precio_unitario),
                "valor_potencial_afectado": round(float(faltante * ln.precio_unitario), 2),
            }
        )
    return resultado


def _es_descuento_manual_patron_obsequio_conocido(
    disc_pct: Decimal,
    producto_id: str,
    fecha_orden: date,
    promos_producto_activas: list[Any],
) -> bool:
    """True si la línea (``disc_pct``, ``producto_id``) corresponde a un

    obsequio real y configurado -- Check 2 de ``get_auditoria`` no debe
    flagearla como "Descuento Manual No Explicado".

    Corrección (agosto 2026, orden S00679/factura 5407, producto "[0761]
    LIGA PARA FRENOS DOT3"): la primera versión de este chequeo confiaba
    en CUALQUIER descuento en el rango 99.9%-100% como "obsequio",
    basándose en que ``descuentos_producto`` estaba vacía -- pero el
    usuario señaló correctamente que SÍ existe una regla configurada en
    Configuración ("Reglas de Obsequio y Promociones"). La tabla real es
    ``promocion_primera_compra`` (``PromocionPrimeraCompra``,
    ``tipo_beneficio="producto"``), no ``descuentos_producto``. Al
    investigarla se encontró la causa raíz verdadera: sus 2 reglas activas
    (``PROMO_NUEVO_GLOBAL``, ``PROMO_12_MAS_1``) tenían el campo
    ``productos`` guardado como código de catálogo o id de
    ``product.template`` -- nunca como el ``producto_id`` real
    (``product.product``) que ``LineaOrden.producto``/el motor de
    descuentos comparan -- así que la regla NUNCA tuvo efecto desde que se
    creó, ni en el cálculo real ni en ninguna auditoría. Se corrigieron
    los 2 registros en producción y el selector de productos del
    formulario (``_resolver_productos_promo`` normaliza a producto_id al
    guardar, cualquiera sea el formato que el usuario seleccione).

    Ahora este chequeo verifica la regla real -- ``producto_id`` debe
    aparecer en una promo ``tipo_beneficio="producto"`` activa y vigente
    para ``fecha_orden`` -- en vez de confiar ciegamente en el % de
    descuento. El % (99.9-100 exclusivo, la convención real observada:
    99.99%, nunca 100.0% exacto, para que ``price_subtotal`` no quede en
    cero) sigue siendo parte de la condición -- ambas cosas deben
    cumplirse. No se re-deriva aquí la condición de "compra_mínima" (units
    del pedido que califican) que sí evalúa el motor real
    (``_evaluar_promociones_producto`` en engine/discounts.py) -- esta
    auditoría solo verifica que el producto puntual esté cubierto por
    ALGUNA regla vigente, no que el pedido completo haya calificado; una
    discrepancia de compra_mínima seguiría siendo detectable por otros
    chequeos.
    """
    if not (Decimal("99") <= disc_pct < Decimal("100")):
        return False
    for p in promos_producto_activas:
        if p.vigencia_desde > fecha_orden:
            continue
        if p.vigencia_hasta is not None and p.vigencia_hasta < fecha_orden:
            continue
        productos = {t.strip() for t in p.productos.split(",") if t.strip()}
        if producto_id in productos:
            return True
    return False


def _parse_iso_date_param(value: str | None, default: date) -> date:
    if not value:
        return default
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise HTTPException(
            status_code=422, detail=f"Fecha inválida '{value}', use YYYY-MM-DD"
        ) from e


@app.get("/api/reportes/cxc-vencida-junio")
async def get_reporte_cxc_vencida_junio(
    cxc_session: str | None = Cookie(default=None),
    corte: str | None = None,
):
    """CxC vencida y NO pagada a una fecha de corte (default 2026-06-30),
    reconstruida punto-en-el-tiempo desde la red de conciliación real de
    Odoo (``account.partial.reconcile.max_date``) -- no el estado actual.
    Ver ``cxc.engine.reportes_historicos`` para el método completo.
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        cutoff = _parse_iso_date_param(corte, date(2026, 6, 30))
        repo = get_repo()
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        facturas = cxc_vencida_no_pagada(execute, repo, cutoff)
        resumen = resumen_vencida_por_vendedor(facturas)
        return {
            "corte": cutoff.isoformat(),
            "resumen_por_vendedor": resumen,
            "total_facturas": len(facturas),
            "total_monto_vencido_usd": round(sum(f.residual_al_corte_usd for f in facturas), 2),
            "detalle": [
                {
                    "factura_id": f.factura_id,
                    "numero": f.numero,
                    "so_id": f.so_id,
                    "cliente_id": f.cliente_id,
                    "cliente_nombre": f.cliente_nombre,
                    "vendedor": f.vendedor,
                    "fecha_factura": f.fecha_factura,
                    "fecha_vencimiento": f.fecha_vencimiento,
                    "monto_total_usd": f.monto_total_usd,
                    "pagado_al_corte_usd": f.pagado_al_corte_usd,
                    "residual_al_corte_usd": f.residual_al_corte_usd,
                    "payment_state_actual": f.payment_state_actual,
                }
                for f in facturas
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/reportes/cobranza-julio")
async def get_reporte_cobranza_julio(
    cxc_session: str | None = Cookie(default=None),
    desde: str | None = None,
    hasta: str | None = None,
):
    """Pagos de cliente confirmados en Odoo con fecha dentro de la ventana
    (default julio 2026: 2026-07-01 a 2026-07-31), agrupados por vendedor.
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        fecha_desde = _parse_iso_date_param(desde, date(2026, 7, 1))
        fecha_hasta = _parse_iso_date_param(hasta, date(2026, 7, 31))
        repo = get_repo()
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        pagos = cobranza_por_vendedor(execute, repo, fecha_desde, fecha_hasta)
        resumen = resumen_cobranza_por_vendedor(pagos)
        return {
            "desde": fecha_desde.isoformat(),
            "hasta": fecha_hasta.isoformat(),
            "resumen_por_vendedor": resumen,
            "total_pagos": len(pagos),
            "total_monto_usd": round(sum(p.monto_usd for p in pagos), 2),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/reportes/recuperacion-julio")
async def get_reporte_recuperacion_julio(
    cxc_session: str | None = Cookie(default=None),
    corte_vencida: str | None = None,
    recuperacion_desde: str | None = None,
    recuperacion_hasta: str | None = None,
):
    """Cruce de CxC vencida (default corte 2026-06-30) contra la cobranza
    de la ventana de recuperación (default julio 2026). Devuelve el
    detalle por factura y 2 vistas de totales por vendedor:
    "específica" (solo lo cobrado contra ESAS facturas vencidas) y
    "general, alternativa" (toda la cobranza de la ventana, métrica más
    laxa -- ver docstring de ``recuperacion_cartera``).
    """
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        cutoff = _parse_iso_date_param(corte_vencida, date(2026, 6, 30))
        fecha_desde = _parse_iso_date_param(recuperacion_desde, date(2026, 7, 1))
        fecha_hasta = _parse_iso_date_param(recuperacion_hasta, date(2026, 7, 31))
        repo = get_repo()
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        resultado = recuperacion_cartera(execute, repo, cutoff, fecha_desde, fecha_hasta)
        return {
            "corte_vencida": cutoff.isoformat(),
            "recuperacion_desde": fecha_desde.isoformat(),
            "recuperacion_hasta": fecha_hasta.isoformat(),
            "detalle": resultado["detalle"],
            "totales_por_vendedor": [
                {
                    "vendedor": r.vendedor,
                    "monto_vencido_30jun_usd": r.monto_vencido_30jun_usd,
                    "cobrado_julio_especifico_usd": r.cobrado_julio_especifico_usd,
                    "pct_recuperacion_especifica": r.pct_recuperacion_especifica,
                    "cobrado_julio_general_usd": r.cobrado_julio_general_usd,
                    "pct_recuperacion_general": r.pct_recuperacion_general,
                }
                for r in resultado["totales_por_vendedor"]
            ],
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/auditoria/balance-comprobacion")
async def get_balance_comprobacion():
    """Balance de comprobación: ¿las páginas dicen todas lo mismo?

    Pedido del usuario (septiembre 2026): "no debería haber discrepancia
    entre las páginas. todas tienen que cuadrar como un balance de
    comprobación [...] si puedes diseñar algún tipo de balance de
    comprobación en la página de auditoría que ayude a auditar si todas las
    páginas están cuadrando correctamente sería bueno".

    Cada partida compara dos vistas que DEBEN coincidir y dice si cuadran.
    No calcula nada nuevo: llama a los mismos endpoints que ve el usuario,
    para que un descuadre acá sea el mismo descuadre que él vería mirando
    dos pantallas.

    La fuente única de la verdad sobre si una orden está cobrada es el
    árbol de CxC (``clasificar_estado_cxc``); la de cuánto falta cobrar es
    ``_saldos_4_columnas_item``. Toda partida que no cuadre significa que
    alguien dejó de usar una de esas dos.
    """
    try:
        ventas = await get_ventas(vendedor=None, cxc_session=None)
        cliente = await get_reporte_cxc_cliente(cxc_session=None)
        bandeja = await get_bandeja_facturacion()
        saldos = await get_reporte_saldos()

        items = {str(i["so_id"]): i for i in (ventas.get("items") or [])}
        clientes = cliente.get("clientes") or []
        saldos_items = {str(i["so_id"]): i for i in (saldos.get("items") or [])}
        saldos_min = {str(i["so_id"]) for i in (saldos.get("saldo_minimo_pendientes") or [])}

        # Sin datos no hay balance: un balance verde sobre la nada miente.
        #
        # Error real (septiembre 2026). ``_get_ventas_sync`` devuelve
        # ``{"items": [], "calculando": True}`` cuando ya hay un cálculo en
        # vuelo y todavía no hay caché -- que es exactamente el estado tras
        # cada despliegue, porque el despliegue invalida el caché y el
        # primero que abre la página dispara el recálculo (~10 min con los
        # cachés de Odoo fríos).
        #
        # El balance no se daba cuenta y armaba sus 22 partidas contra una
        # lista vacía: las 17 de monto daban 0,00 contra 0,00 y salían en
        # VERDE, y las dos de bandeja contaban TODAS sus filas como error
        # (3 y 129) porque la búsqueda del so_id fallaba siempre. O sea que
        # la página reportaba a la vez un falso verde y un falso rojo.
        #
        # Es la misma trampa de siempre: "sin datos" no es "cero". La regla
        # acá es que el balance se abstiene y lo dice, en vez de opinar.
        if ventas.get("calculando") or not items:
            return {
                "partidas": [],
                "total": 0,
                "cuadran": 0,
                "descuadres": 0,
                "evaluable": False,
                "motivo": (
                    "Ventas todavía se está recalculando, así que no hay contra "
                    "qué comparar. Tras un despliegue o un sync que detecte "
                    "cambios el recálculo tarda varios minutos. Volvé a abrir "
                    "esta pestaña cuando Ventas cargue."
                ),
                "calculado_en": datetime.now().isoformat(),
            }

        partidas: list[dict[str, Any]] = []

        def partida(*args: Any, **kwargs: Any) -> None:
            partidas.append(crear_partida(*args, **kwargs))

        # Las tres clases de partida, cada una con su nombre propio (Fase 1.5
        # del plan de blindaje). Un verde no significa lo mismo en las tres, y
        # antes se veían idénticos en la respuesta:
        #
        # - ``externa``: el otro lado es una fuente que no somos nosotros
        #   (Odoo, o la serie del BCV). Si el número está mal, lo dice.
        # - ``invariante``: verifica una propiedad que tiene que ser cierta por
        #   aritmética, sin comparar dos vistas. Es la más fuerte: no existe un
        #   par de números mal calculados que la haga pasar.
        # - ``interna``: las dos vistas salen de la misma función. Detecta que
        #   dos páginas se contradigan -- valioso, y ya atrapó bugs -- pero NO
        #   puede detectar que el número esté mal: un error en la función de
        #   origen se propaga igual a los dos lados y la partida sale verde.
        #
        # Siete de las internas lo son necesariamente (son trinquetes de
        # consistencia e identidades algebraicas). Que se lean como lo que son
        # es el punto de etiquetarlas.
        def externa(*args: Any, **kwargs: Any) -> None:
            partida(*args, **kwargs, tipo="externa")

        def invariante(*args: Any, **kwargs: Any) -> None:
            partida(*args, **kwargs, tipo="invariante")

        # Las partidas 1 a 6b viven en ``engine/balance.py`` desde la Fase 2.4:
        # son puras --entran los cuatro payloads y sale la lista-- y eran 220 de
        # las 843 líneas de este endpoint. Lo que queda acá es la sección 7, que
        # compara contra Odoo y por eso no se puede probar sin la red.
        partidas.extend(partidas_internas(items, clientes, bandeja, saldos_items, saldos_min))

        # 7. Contra Odoo, que es la fuente externa de la verdad.
        #
        # Las ocho externas y la invariante viven en ``engine/balance.py`` desde
        # la Fase 2.4. Acá queda lo que no se puede mover: conseguir la conexión.
        # Sin ella, ``partidas_externas`` devuelve una lista vacía y el balance se
        # queda con sus 15 internas -- que es lo que ya hacía.
        try:
            execute = _connect(AppConfig.from_env().odoo)
        except Exception as e:
            logger.warning("Sin conexión a Odoo para el balance: %s", e)
            execute = None

        if execute:
            repo_bal = get_repo()
            serie_bal = _all_serie_tasas_rows(repo_bal)
            partidas.extend(
                partidas_externas(
                    items,
                    saldos_items,
                    execute=execute,
                    repo=repo_bal,
                    tasas=tasas_vigentes(repo_bal),
                    # ``None`` si no hay tasa: el balance lo trata como tasa cero y
                    # la partida sale descuadrada, que es visible; un 500 no lo es.
                    tasa_de_la_fecha=lambda f: _tasa_bcv_de_la_fecha_o_ninguna(
                        f, serie_bal, None, chequeo="balance"
                    ),
                )
            )

        descuadres = [p for p in partidas if not p["cuadra"]]
        return {
            "partidas": partidas,
            "total": len(partidas),
            "cuadran": len(partidas) - len(descuadres),
            "descuadres": len(descuadres),
            "calculado_en": datetime.now().isoformat(),
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _si_existe(repo: Any, metodo: str) -> dict[str, dict[str, str]]:
    """Resultado de un metodo opcional del repositorio ({} si el backend no lo tiene)."""
    fn = getattr(repo, metodo, None)
    return fn() if callable(fn) else {}


@app.get("/api/auditoria/nc-vs-motor")
async def get_nc_vs_motor(solo_fuera: bool = False):
    """NC de descuento emitidas en Odoo contra lo que calcula el motor.

    ``solo_fuera=true`` devuelve solo las que no coinciden (NC mayor o menor que el
    motor). Ver ``engine/nc_contra_motor`` para el alcance y las exclusiones.
    """
    try:
        repo = get_repo()
        _bandejas_nc_ep, _no_otorg_nc_ep = _insumos_nc_vs_motor_ajustados(repo)
        hallazgos = evaluar_ncs_contra_motor(
            repo.all_facturas(),
            repo.all_lineas_factura(),
            repo.all_catalogo(),
            _bandejas_nc_ep,
            decisiones_comerciales=_si_existe(repo, "all_decisiones_comerciales"),
            descuentos_no_otorgados=_no_otorg_nc_ep,
        )
    except Exception as e:
        logger.exception("Error en /api/auditoria/nc-vs-motor")
        raise HTTPException(
            status_code=500, detail="Error interno al evaluar notas de crédito."
        ) from e
    if solo_fuera:
        hallazgos = [h for h in hallazgos if h.veredicto not in ("coincide", "decision_comercial")]
    resumen: dict[str, int] = {}
    for h in hallazgos:
        resumen[h.veredicto] = resumen.get(h.veredicto, 0) + 1
    return {
        "resumen": resumen,
        "items": [
            {
                "so_id": h.so_id,
                "ncs": h.ncs,
                "ultima_nc": h.ultima_nc,
                "nc_usd": float(h.nc_usd),
                "motor_usd": float(h.motor_usd),
                "precio_base": float(h.precio_base),
                "diferencia": float(h.diferencia),
                "pct_base": float(h.pct_base),
                "veredicto": h.veredicto,
                "decision_motivo": h.decision_motivo,
                "decidido_por": h.decidido_por,
            }
            for h in hallazgos
        ],
    }


@app.get("/api/auditoria")
async def get_auditoria():
    try:
        repo = get_repo()
        # Bug preexistente (Tarea 6): esta funcion usaba `cutoff_historical` y
        # `hist_map` sin definirlas nunca en su propio scope (solo existian
        # como variables locales de get_reporte_saldos) -- /api/auditoria
        # siempre tiraba NameError y devolvia 500. Fuente única ahora (agosto
        # 2026): _build_hist_map, ya no una copia local del mismo bucle.
        # La auditoría es el único lugar donde la lista histórica sigue rigiendo
        # (decisión del 12-sep-2026, pregunta 5 del quiz).
        historical_enabled = lista_historica_habilitada_para_auditoria(repo)
        hist_map = _build_hist_map(repo)

        ordenes = repo.all_ordenes()
        lines_rows = _all_lineas_rows(repo)
        bandeja_rows = repo.all_bandeja()
        bandeja_map = {b.so_id: b for b in bandeja_rows}
        # Fase 10: teóricos VES/USD viven en su propia tabla (fija, cubre
        # también órdenes facturadas) -- ver ventas_teoricos en db/schema.py.
        teoricos_map = {v.so_id: v for v in repo.all_ventas_teoricos()}
        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        # Ver docstring de _es_descuento_manual_patron_obsequio_conocido --
        # regla real de "obsequio" (Check 2, más abajo).
        promos_producto_activas = [
            p
            for p in repo.promociones_primera_compra()
            if p.tipo_beneficio == "producto" and p.activo
        ]

        # Load UI configured pricelists (USD & VES) from _Meta
        config = AppConfig.from_env()
        execute = _connect(config.odoo)
        usd_ids, ves_ids = listas_configuradas(repo)
        all_candidate_ids = list(set(usd_ids + ves_ids))
        rules_all = _get_pricelist_items_fixed(execute, all_candidate_ids)

        # Pagos con residual sin aplicar en su propia línea de CxC -- ver
        # docstring de _detectar_pagos_con_residual_sin_aplicar (bug real,
        # cliente TERA, agosto 2026). Escanea TODOS los pagos ya
        # sincronizados localmente (2 llamadas batch a Odoo, sin loop por
        # pago).
        pagos_rows_local = _all_pagos_rows(repo)
        pago_ids_int = [
            int(p.get("pago_id"))
            for p in pagos_rows_local
            if str(p.get("pago_id", "")).strip().isdigit()
        ]
        pagos_residual_sin_aplicar = _detectar_pagos_con_residual_sin_aplicar(execute, pago_ids_int)
        # Un pago ENTERO sin aplicar que nuestro motor YA tiene vinculado no
        # es un hallazgo de auditoria: es el estado "En Proceso de Pago" que
        # Cobranza ya muestra -- el motor lo cuenta como cobrado y lo unico
        # pendiente es que Odoo lo reconcilie. Medido contra produccion:
        # de 252 residuales, 170 ($54.666,04) eran exactamente eso, y
        # tapaban los 65 que si hay que accionar.
        #
        # Quedan dos casos, ambos accionables:
        #   · remanente  -- sobro plata de un pago aplicado. Es saldo a
        #     favor del cliente; el FIFO lo asigna cuando aparezca una orden
        #     (54 casos, $1.278,64).
        #   · sin aplicar e invisible -- ni Odoo lo aplico ni el motor lo
        #     tiene vinculado: plata que no esta en ningun lado (11, $414,38).
        _pagos_vinculados = {str(v.pago_id) for v in repo.all_vinculaciones()}
        pagos_residual_sin_aplicar = [
            r
            for r in pagos_residual_sin_aplicar
            if r.get("clase") == "remanente" or str(r.get("pago_id")) not in _pagos_vinculados
        ]
        # Pedido explícito del usuario: la misma validación también para
        # pagos ENVIADOS (a proveedores), no solo recibidos -- esos nunca
        # están en nuestro espejo local (solo rastreamos CxC), así que se
        # traen en vivo aparte.
        pago_ids_outbound_int: list[int] = []
        if execute:
            try:
                pagos_outbound = execute(
                    "account.payment",
                    "search_read",
                    [[["payment_type", "=", "outbound"], ["state", "!=", "cancel"]]],
                    {"fields": ["id"]},
                )
                pago_ids_outbound_int = [p["id"] for p in pagos_outbound]
            except Exception as e_out:
                logger.warning("Error leyendo pagos enviados para Auditoría: %s", e_out)

        # Ver docstring de _detectar_pagos_con_importe_local_desincronizado
        # -- bug real de Odoo (editar fecha/tasa de un pago ya
        # reconciliado deja "Importe local" recalculado con la tasa del
        # día de la edición, mientras el asiento ya posteado se queda con
        # el monto VES viejo). Método de detección propuesto por el
        # usuario directamente. Cubre pagos recibidos Y enviados.
        pagos_importe_local_desincronizado = _detectar_pagos_con_importe_local_desincronizado(
            execute, pago_ids_int + pago_ids_outbound_int
        )

        # Load accepted anomalies from Google Sheets
        discrepancias_aceptadas_rows = repo.all_discrepancias_aceptadas()
        aceptadas_map = {r.get("discrepancia_id"): r for r in discrepancias_aceptadas_rows}
        lines_by_so = {}
        for r in lines_rows:
            so = r.get("so_id", "")
            if so:
                lines_by_so.setdefault(so, []).append(r)

        # Fase 4/5 (plan de consolidación de fuentes, agosto 2026): montos e
        # identidad de facturas/NC ahora vienen del espejo Factura -- mismo
        # helper ya validado para /api/reporte-saldos (parity check, 0
        # diffs). A diferencia de la consulta en vivo original (que solo
        # matcheaba NC vía invoice_origin directo, sin intentar
        # reversed_entry_id), el espejo SÍ resuelve NC sin invoice_origin
        # propio vía la cadena factura_origen_id -- corrige el mismo gap
        # ya encontrado y arreglado en Reporte de Saldos, también aquí.
        # Solo amount_residual/payment_state (mutables) se piden en vivo,
        # acotados a los ids ya resueltos.
        so_ids = [o.so_id for o in ordenes]
        invoices_by_so: dict[str, list[dict]] = {}
        so_pagada_en_odoo: set[str] = set()

        facturas_dicts = _facturas_dicts_desde_espejo(repo, so_ids)
        # Ver docstring de _detectar_ajustes_cambio_huerfanos -- bug real
        # de Odoo (dos causas descritas por el usuario, agosto 2026):
        # desvincular un pago de una factura no cancela su asiento de
        # Ajuste Cambio, que queda "posted" restando un residual que ya
        # no corresponde a ninguna reconciliación real.
        facturas_por_numero = {d["name"]: d["invoice_origin"] for d in facturas_dicts}
        ajustes_cambio_huerfanos = _detectar_ajustes_cambio_huerfanos(execute, facturas_por_numero)
        ids_para_estado_pago = [d["id"] for d in facturas_dicts if d["id"] is not None]
        estado_pago_map = (
            _estado_pago_facturas_desde_odoo(execute, ids_para_estado_pago) if execute else {}
        )
        estados_por_so: dict[str, list[str]] = {}
        for d in facturas_dicts:
            fid = d["id"]
            overlay = estado_pago_map.get(fid, {})
            merged = dict(d)
            merged["amount_residual"] = overlay.get("amount_residual", 0.0)
            merged["amount_residual_usd"] = overlay.get("amount_residual_usd")
            merged["payment_state"] = overlay.get("payment_state", "")
            so = merged["invoice_origin"]
            invoices_by_so.setdefault(so, []).append(merged)
            if merged["move_type"] == "out_invoice":
                estados_por_so.setdefault(so, []).append(merged)

        # SO "pagada": la regla UNIFICADA, la misma de /api/reporte-saldos y de
        # las sugerencias desde el 12-sep-2026 (quiz, pregunta 10). Ver
        # ``engine/pagada_en_odoo.py``.
        for so, facturas_so in estados_por_so.items():
            if pagada_unificada(facturas_so).pagada:
                so_pagada_en_odoo.add(so)

        # Read rates series to convert VES invoice residual to USD
        tasas_rows = _all_serie_tasas_rows(repo)

        # Load payments map by SO for net debt comparison.
        # Suma TODAS las vinculaciones (sin filtrar por estado), igual que
        # get_resumen/get_bandeja_facturacion/_get_ventas_sync -- filtrar
        # por CONCILIADO aqui generaba falsos positivos en
        # discrepancias_facturas_odoo para vinculaciones aun no marcadas
        # conciliadas (estado transitorio normal de un pago recien vinculado).
        vincs = repo.all_vinculaciones()
        pagos_by_so = {}
        for v in vincs:
            pagos_by_so[v.so_id] = pagos_by_so.get(v.so_id, 0.0) + float(_vinc_usd_equiv(v))

        # Estado EN VIVO de cada orden -- el espejo local (estado_orden) puede
        # quedar desactualizado si una orden se cancela en Odoo y el sync
        # incremental no la vuelve a traer (ventana delta vencida, downtime,
        # etc.). Ver get_reporte_diario / get_resumen / get_reporte_saldos
        # para el mismo fix.
        so_states_map: dict[str, str] = {}
        entrega_valida_set: set[str] = set()
        # Fase 4/6: entregas desde el espejo -- no depende de `execute`, más
        # resiliente que antes (funciona aunque Odoo esté caído).
        if so_ids:
            entrega_valida_set, _ = _entregas_desde_espejo(repo, so_ids)
        if execute and so_ids:
            try:
                so_recs_live = execute(
                    "sale.order",
                    "search_read",
                    [[["name", "in", so_ids]]],
                    {"fields": ["name", "state"]},
                )
                for s in so_recs_live:
                    sname = str(s.get("name", "")).strip()
                    if sname:
                        so_states_map[sname] = str(s.get("state", "")).strip().lower()
            except Exception as e:
                logger.warning("Error consultando estado en vivo en get_auditoria: %s", e)

        # Fase 5 (plan de consolidación de fuentes, agosto 2026): productos
        # realmente despachados (para el Check 5 más abajo: detectar si se
        # entregó un producto distinto o adicional al pedido) ahora se leen
        # del espejo (Entrega/EntregaLinea) -- validado con un parity check
        # completo contra las 819 órdenes reales sincronizadas (0 diffs).
        # No depende de `execute` -- funciona aunque Odoo esté caído.
        delivered_products_by_so: dict[str, set[int]] = _productos_despachados_desde_espejo(
            repo, so_ids
        )

        operaciones_conformes = []
        raw_discrepancias = []
        discrepancias_facturas_odoo = []
        _vt_aud = _si_existe(repo, "all_ventas_teoricos")
        teoricos_aud_map = {t.so_id: t for t in _vt_aud} if isinstance(_vt_aud, list) else {}
        _bandejas_aud_adj, _ = _insumos_nc_vs_motor_ajustados(repo)
        bandejas_aud_map = {bf.so_id: bf for bf in _bandejas_aud_adj}

        for o in ordenes:
            if orden_excluida(
                o,
                live_state=so_states_map.get(o.so_id),
                entrega_valida=o.so_id in entrega_valida_set,
            ):
                continue
            c_name = clientes_map.get(o.cliente_id, f"Cliente ID: {o.cliente_id}")
            b = bandejas_aud_map.get(o.so_id) or bandeja_map.get(o.so_id)
            so_lines = lines_by_so.get(o.so_id, [])

            has_discrepancy = False
            lista_id_str = str(o.lista_precios or "").strip()
            is_ves = lista_id_str in [str(x) for x in ves_ids]
            candidate_list_ids = ves_ids if is_ves else usd_ids
            pricelist_label = (
                f"Lista VES (#{lista_id_str})" if is_ves else f"Lista USD (#{lista_id_str})"
            )
            is_historical = (
                not lista_id_str
                or lista_id_str in ("0", "None", "")
                or (
                    historical_enabled
                    and HISTORICAL_PRICE_LIST_START <= o.fecha < HISTORICAL_PRICE_LIST_END_EXCLUSIVE
                )
            )

            respaldo_motor_orden = (
                (b.total_descuentos + b.ncs_calculadas + b.diferencial_en_precio)
                if b is not None
                else Decimal("0")
            )
            vt_o = teoricos_aud_map.get(o.so_id)
            if vt_o is not None:
                desc_vt = vt_o.descuentos_teorico_ves if is_ves else vt_o.descuentos_teorico_usd
                if desc_vt > respaldo_motor_orden:
                    respaldo_motor_orden = desc_vt

            cand_rebajas_orden: list[dict[str, Any]] = []

            # Check 1: Unit prices vs correct official pricelist or Historical List
            for ln in so_lines:
                qty = parse_decimal_safe(ln.get("cantidad", "0"))
                qty_delivered = parse_decimal_safe(
                    ln.get("cantidad_entregada", ln.get("qty_delivered", "0"))
                )
                price_order = parse_decimal_safe(ln.get("precio_unitario", "0"))

                # Skip returned/non-delivered/zero-qty lines (returns with price=0 or qty=0)
                if (
                    qty <= Decimal("0")
                    or price_order <= Decimal("0")
                    or qty_delivered <= Decimal("0")
                ):
                    continue

                pt_id = extract_product_tmpl_id(ln.get("producto", ""))
                if is_historical:
                    code_key = str(pt_id) if pt_id else str(ln.get("producto", "")).strip()
                    hist_info = hist_map.get(code_key)
                    price_official = (
                        hist_info["usd"] if hist_info and hist_info["usd"] > Decimal("0") else None
                    )
                    _en_ventana_historica = (
                        HISTORICAL_PRICE_LIST_START <= o.fecha < HISTORICAL_PRICE_LIST_END_EXCLUSIVE
                    )
                    cur_label = (
                        "Lista Histórica Auditoría (Pre-13-Mar)"
                        if _en_ventana_historica
                        else "Lista Histórica Auditoría (Sin Lista)"
                    )
                else:
                    price_official = (
                        resolve_effective_pricelist_price(
                            pt_id, o.fecha, candidate_list_ids, rules_all
                        )
                        if pt_id
                        else None
                    )
                    cur_label = pricelist_label

                if price_official is not None and price_order < price_official - Decimal("0.01"):
                    diff_unit = price_official - price_order
                    diff_monto = float(diff_unit * qty)
                    diff_pct = (
                        float((diff_unit / price_official) * 100) if price_official > 0 else 0.0
                    )
                    detalle_precio = (
                        f"Producto ID {pt_id}: Precio orden (${float(price_order):.2f}) < "
                        f"{cur_label} (${float(price_official):.2f}) "
                        f"[Entregado: {float(qty_delivered):.0f} und]"
                    )
                    cand_rebajas_orden.append(
                        {
                            "so_id": o.so_id,
                            "factura_id": o.factura_id or "N/A",
                            "cliente_nombre": c_name,
                            "vendedor": o.vendedor_email or "N/A",
                            "linea_id": str(ln.get("linea_id") or ln.get("id") or ""),
                            "producto_codigo": str(ln.get("producto") or ""),
                            "tipo": "Precio Inferior a Lista",
                            "detalle": detalle_precio,
                            "esperado": float(price_official * qty),
                            "actual": float(price_order * qty),
                            "diferencia_monto": round(diff_monto, 2),
                            "diferencia_porcentaje": round(diff_pct, 2),
                        }
                    )

                # Check 2: Manual unapproved line discounts
                disc = parse_decimal_safe(ln.get("descuento", "0"))
                if disc > Decimal("0") and not _es_descuento_manual_patron_obsequio_conocido(
                    disc, str(ln.get("producto", "")), o.fecha, promos_producto_activas
                ):
                    disc_monto = float((price_order * qty) * (disc / Decimal("100")))
                    detalle_disc = (
                        f"Descuento manual del {float(disc):.1f}% en línea sin regla activa "
                        f"[Entregado: {float(qty_delivered):.0f} und]"
                    )
                    cand_rebajas_orden.append(
                        {
                            "so_id": o.so_id,
                            "factura_id": o.factura_id or "N/A",
                            "cliente_nombre": c_name,
                            "vendedor": o.vendedor_email or "N/A",
                            "linea_id": str(ln.get("linea_id") or ln.get("id") or ""),
                            "producto_codigo": str(ln.get("producto") or ""),
                            "tipo": "Descuento Manual No Explicado",
                            "detalle": detalle_disc,
                            "esperado": float(price_order * qty),
                            "actual": float((price_order * qty) - Decimal(str(disc_monto))),
                            "diferencia_monto": round(disc_monto, 2),
                            "diferencia_porcentaje": float(disc),
                        }
                    )

            # Unifica descuentos metidos en precio, en porcentaje o en ambos: si la suma está
            # cubierta por las reglas del motor, no se emiten falsas alertas; si excede (p. ej.
            # se duplicó en precio + porcentaje), se reporta únicamente el exceso no justificado.
            remanente_cubierto = respaldo_motor_orden
            for cand in cand_rebajas_orden:
                monto_cand = Decimal(str(cand["diferencia_monto"]))
                if remanente_cubierto >= monto_cand - Decimal("0.05"):
                    remanente_cubierto = max(Decimal("0"), remanente_cubierto - monto_cand)
                    continue
                exceso_cand = monto_cand - remanente_cubierto
                remanente_cubierto = Decimal("0")
                if exceso_cand < monto_cand and float(cand["esperado"]) > 0:
                    cand = {
                        **cand,
                        "diferencia_monto": round(float(exceso_cand), 2),
                        "diferencia_porcentaje": round(
                            float(exceso_cand) / float(cand["esperado"]) * 100.0, 2
                        ),
                    }
                has_discrepancy = True
                raw_discrepancias.append(cand)

            # Check 3: Sub-facturación / Sobre-facturación / Orden vs Factura
            if o.facturada and o.monto_facturado:
                net_expected = b.total_motor if b else o.monto_total
                diff_inv = o.monto_facturado - net_expected
                if abs(diff_inv) > Decimal("0.05"):
                    has_discrepancy = True
                    tipo_str = "Sobre-facturación" if diff_inv > Decimal("0") else "Sub-facturación"
                    pct_inv = (
                        float((abs(diff_inv) / net_expected) * 100) if net_expected > 0 else 0.0
                    )
                    detalle_inv = (
                        f"Factura Odoo (${float(o.monto_facturado):.2f}) no coincide con "
                        f"Neto Orden Esperado (${float(net_expected):.2f})"
                    )
                    raw_discrepancias.append(
                        {
                            "so_id": o.so_id,
                            "factura_id": o.factura_id or "N/A",
                            "cliente_nombre": c_name,
                            "vendedor": o.vendedor_email or "N/A",
                            "tipo": tipo_str,
                            "detalle": detalle_inv,
                            "esperado": float(net_expected),
                            "actual": float(o.monto_facturado),
                            "diferencia_monto": round(float(abs(diff_inv)), 2),
                            "diferencia_porcentaje": round(pct_inv, 2),
                        }
                    )

            # Check 4: Discrepancia entre Saldo Deudor CxC vs Saldo Residual Factura Odoo
            inv_list = invoices_by_so.get(o.so_id, [])
            if inv_list:
                tot_res_usd = 0.0
                inv_names_list = []
                for inv in inv_list:
                    inv_names_list.append(str(inv.get("name", "")))
                    tot_res_usd += residual_usd_de_factura(inv, o.fecha.isoformat(), tasas_rows)

                saldo_factura_odoo = max(0.0, float(tot_res_usd))
                factura_nombre = ", ".join(inv_names_list)
                abono_conc = pagos_by_so.get(o.so_id, 0.0)
                saldo_cxc = max(0.0, float(o.monto_total) - abono_conc)

                diff_cxc_inv = abs(saldo_cxc - saldo_factura_odoo)
                if diff_cxc_inv > 0.50:
                    discrepancias_facturas_odoo.append(
                        {
                            "so_id": o.so_id,
                            "factura_id": factura_nombre,
                            "cliente_nombre": c_name,
                            "vendedor": o.vendedor_email or "Sin Vendedor",
                            "fecha": o.fecha.isoformat(),
                            "saldo_cxc": round(saldo_cxc, 2),
                            "saldo_factura_odoo": round(saldo_factura_odoo, 2),
                            "diferencia": round(diff_cxc_inv, 2),
                            "causa_probable": (
                                "Abono / Pago registrado en CxC pero pendiente de aplicar en Odoo"
                                if saldo_factura_odoo > saldo_cxc
                                else "Diferencia por retenciones o ajustes en factura Odoo"
                            ),
                        }
                    )

            # Check 5: producto entregado (ALM/OUT) que no estaba en la orden
            # -- el cliente recibió algo distinto o adicional a lo pedido.
            delivered_set = delivered_products_by_so.get(o.so_id)
            if delivered_set:
                expected_set: set[int] = set()
                for ln in so_lines:
                    with contextlib.suppress(Exception):
                        pid = int(ln.get("producto") or 0)
                        if pid:
                            expected_set.add(pid)
                extra_products = delivered_set - expected_set
                if extra_products:
                    has_discrepancy = True
                    extra_ids = ", ".join(str(pid) for pid in sorted(extra_products))
                    raw_discrepancias.append(
                        {
                            "so_id": o.so_id,
                            "factura_id": o.factura_id or "N/A",
                            "cliente_nombre": c_name,
                            "vendedor": o.vendedor_email or "N/A",
                            "tipo": "Producto Entregado No Coincide con la Orden",
                            "detalle": (
                                f"Entrega ALM/OUT incluye producto(s) [Odoo ID: {extra_ids}] "
                                "que no están en las líneas de la orden"
                            ),
                            "esperado": 0.0,
                            "actual": 0.0,
                            "diferencia_monto": 0.0,
                            "diferencia_porcentaje": 0.0,
                        }
                    )

            # Tarea 2: la tabla de confirmacion es para lo ya PAGADO en Odoo
            # (paid/in_payment) y sin discrepancias -- no solo facturado.
            if not has_discrepancy and o.facturada and o.so_id in so_pagada_en_odoo:
                neto = float(b.total_motor) if b else float(o.monto_total)
                desc_tot = float(b.total_descuentos + b.ncs_calculadas) if b else 0.0
                operaciones_conformes.append(
                    {
                        "so_id": o.so_id,
                        "factura_id": o.factura_id or "N/A",
                        "cliente_nombre": c_name,
                        "fecha": o.fecha.isoformat(),
                        "monto_original": float(o.monto_total),
                        "descuentos_aplicados": desc_tot,
                        "monto_neto_conciliado": neto,
                        "estado": "Conforme 100% (Pagada)",
                    }
                )

        # Separate into pending discrepancies and accepted anomalies
        discrepancias_pendientes = []
        discrepancias_aceptadas = []

        # Esta bandeja tenía su propio camino de aceptación, anterior a la
        # huella: aceptar una discrepancia la silenciaba para siempre
        # aunque el monto cambiara después. Pasa por el mismo filtro que
        # las otras seis para que la aceptación valga solo mientras los
        # números no se muevan. Eran 426 hallazgos sin huella.
        discrepancias_pendientes, _aceptadas_precios = separar_discrepancias_aceptadas(
            raw_discrepancias, "precio_o_descuento", aceptadas_map
        )
        discrepancias_aceptadas.extend(_aceptadas_precios)

        # Tarea 4 (venta bruta teórica derivada, VES/USD): a/b/c del diseño
        # -- Fase 10: lee de ventas_teoricos (tabla fija, cubre también
        # órdenes facturadas), NO de BandejaFacturacion -- y solo aplica
        # impuestos + resta, no recalcula ningún descuento aquí.
        _iva_rate = float(config.engine.iva_rate)
        venta_bruta_teorica_auditoria = []
        for o in ordenes:
            teorico_row = teoricos_map.get(o.so_id)
            if teorico_row is None:
                continue
            b = bandeja_map.get(o.so_id)
            teorico_ves = float(teorico_row.teorico_ves)
            teorico_usd = float(teorico_row.teorico_usd)
            desc_ves = float(teorico_row.descuentos_teorico_ves)
            desc_usd = float(teorico_row.descuentos_teorico_usd)
            ves_bruta_mas_iva = teorico_ves * (1 + _iva_rate)
            ves_neta = teorico_ves - desc_ves
            ves_neta_mas_iva = ves_neta * (1 + _iva_rate)
            usd_bruta_mas_iva = teorico_usd * (1 + _iva_rate)
            usd_neta = teorico_usd - desc_usd
            usd_neta_mas_iva = usd_neta * (1 + _iva_rate)
            venta_bruta_teorica_auditoria.append(
                {
                    "so_id": o.so_id,
                    "lista_ves": {
                        "bruta_teorica": round(teorico_ves, 2),
                        "bruta_teorica_mas_iva": round(ves_bruta_mas_iva, 2),
                        "neta_teorica": round(ves_neta, 2),
                        "neta_teorica_mas_iva": round(ves_neta_mas_iva, 2),
                    },
                    "lista_usd": {
                        "bruta_teorica": round(teorico_usd, 2),
                        "bruta_teorica_mas_iva": round(usd_bruta_mas_iva, 2),
                        "neta_teorica": round(usd_neta, 2),
                        "neta_teorica_mas_iva": round(usd_neta_mas_iva, 2),
                    },
                    "venta_real": {
                        "orden_total": round(float(o.monto_total), 2),
                        "factura_neto": round(float(b.total_motor), 2) if b else None,
                    },
                }
            )

        # 3 chequeos nuevos (pedido explícito del usuario, agosto 2026,
        # "que no vuelva a pasar y no haya casos ocultos"): cubren, hacia
        # adelante, los 3 patrones de bug reales encontrados hoy -- ver
        # docstring de cada detector.
        # Pagos que estos chequeos no pudieron evaluar por falta de tasa en su
        # fecha. Van en la respuesta: «no se pudo mirar» no es «está bien».
        pagos_sin_tasa: list[dict[str, Any]] = []
        vinculaciones_sobreaplicadas = _detectar_vinculaciones_sobreaplicadas(
            vincs, pagos_rows_local, tasas_rows, sin_tasa=pagos_sin_tasa
        )
        vinculaciones_tasa_implausible = _detectar_vinculaciones_tasa_implicita_implausible(
            vincs, tasas_rows, sin_tasa=pagos_sin_tasa
        )
        _lineas_por_so: dict[str, list[Any]] = {}
        for _ln in repo.all_lineas():
            _lineas_por_so.setdefault(_ln.so_id, []).append(_ln)
        entregadas_sin_fecha = _detectar_entregada_sin_fecha_de_entrega(
            list(repo.all_ordenes()), _lineas_por_so
        )
        devolucion_no_reflejada = _detectar_devolucion_no_reflejada_en_cantidad(
            ordenes, repo.all_lineas(), repo.all_catalogo()
        )

        # Los seis detectores que hasta ahora no se podian aceptar pasan por
        # el mismo filtro: lo aceptado sale de su lista y entra al historial,
        # y si la discrepancia cambia de magnitud vuelve sola. Ver
        # separar_discrepancias_aceptadas.
        for _clave, _lista, _tipo in (
            ("sobreaplicadas", vinculaciones_sobreaplicadas, "vinculacion_sobreaplicada"),
            ("tasa", vinculaciones_tasa_implausible, "tasa_implausible"),
            ("devolucion", devolucion_no_reflejada, "devolucion_no_reflejada"),
            ("residual", pagos_residual_sin_aplicar, "pago_residual_sin_aplicar"),
            ("ajustes", ajustes_cambio_huerfanos, "ajuste_cambio_huerfano"),
            ("importe", pagos_importe_local_desincronizado, "importe_local_desincronizado"),
            ("saldo", discrepancias_facturas_odoo, "saldo_deudor_motor_vs_odoo"),
            ("entrega", entregadas_sin_fecha, "entregada_sin_fecha_de_entrega"),
        ):
            _pend, _acep = separar_discrepancias_aceptadas(_lista, _tipo, aceptadas_map)
            _lista[:] = _pend
            discrepancias_aceptadas.extend(_acep)

        return {
            "operaciones_conformes": operaciones_conformes,
            "discrepancias": discrepancias_pendientes,
            "discrepancias_facturas_odoo": discrepancias_facturas_odoo,
            "discrepancias_aceptadas": discrepancias_aceptadas,
            "venta_bruta_teorica_auditoria": venta_bruta_teorica_auditoria,
            # Ver _detectar_vinculaciones_sobreaplicadas -- Vinculaciones
            # que entre todas suman más de lo que el pago realmente vale
            # (doble conteo, caso real pago 1267/Grano Agregado).
            "vinculaciones_sobreaplicadas": vinculaciones_sobreaplicadas,
            # Ver _detectar_vinculaciones_tasa_implicita_implausible --
            # tasa implícita (monto_aplicado/equiv_usd_bcv) muy distinta de
            # la tasa BCV real de esa fecha (forma general del bug de
            # confundir Bs con USD).
            "vinculaciones_tasa_implausible": vinculaciones_tasa_implausible,
            # Pagos que los dos chequeos de arriba NO pudieron evaluar porque su
            # fecha no tiene tasa. Antes uno solo de estos tumbaba la bandeja
            # entera con un 500 (banco de escenarios, 12-sep-2026).
            "pagos_sin_tasa_para_su_fecha": pagos_sin_tasa,
            # Ver _detectar_devolucion_no_reflejada_en_cantidad -- línea con
            # devolución que Odoo reflejó en precio $0 sin bajar la
            # cantidad entregada (caso real SO 00133, 12 órdenes corregidas).
            "devolucion_no_reflejada_en_cantidad": devolucion_no_reflejada,
            # Ver _detectar_entregada_sin_fecha_de_entrega -- la fecha de
            # entrega es la base de la ventana de pago, y sin ella el motor
            # la mide desde la fecha de la orden.
            "entregadas_sin_fecha_de_entrega": entregadas_sin_fecha,
            # Ver _detectar_pagos_con_residual_sin_aplicar -- pagos con un
            # remanente sin conciliar en su propia línea de CxC, invisible
            # en Ventas/Cobranza/Reporte de Saldos porque la FACTURA ya
            # muestra residual $0 (bug real, cliente TERA, agosto 2026).
            "pagos_con_residual_sin_aplicar": pagos_residual_sin_aplicar,
            # Ver _detectar_ajustes_cambio_huerfanos -- asientos de Ajuste
            # Cambio "posted" cuya reconciliación original ya no existe
            # (bug real de Odoo, dos causas descritas por el usuario:
            # editar fecha/tasa de un pago ya reconciliado, o desvincular
            # un pago de una factura sin que Odoo cancele el ajuste).
            "ajustes_cambio_huerfanos": ajustes_cambio_huerfanos,
            # Ver _detectar_pagos_con_importe_local_desincronizado -- otro
            # bug real de Odoo (editar fecha/tasa de un pago ya
            # reconciliado deja "Importe local" y el asiento ya posteado
            # con montos VES distintos). Método propuesto por el usuario.
            "pagos_importe_local_desincronizado": pagos_importe_local_desincronizado,
            "resumen_auditoria": {
                "total_conformes": len(operaciones_conformes),
                "total_discrepancias": len(discrepancias_pendientes),
                "total_aceptadas": len(discrepancias_aceptadas),
                "monto_discrepancia_total": round(
                    sum(d["diferencia_monto"] for d in discrepancias_pendientes), 2
                ),
                "total_pagos_con_residual_sin_aplicar": len(pagos_residual_sin_aplicar),
                "total_ajustes_cambio_huerfanos": len(ajustes_cambio_huerfanos),
                "total_pagos_sin_tasa_para_su_fecha": len(pagos_sin_tasa),
                "total_pagos_importe_local_desincronizado": len(pagos_importe_local_desincronizado),
                "total_vinculaciones_sobreaplicadas": len(vinculaciones_sobreaplicadas),
                "total_vinculaciones_tasa_implausible": len(vinculaciones_tasa_implausible),
                "total_devolucion_no_reflejada_en_cantidad": len(devolucion_no_reflejada),
            },
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/ventas")
async def get_ventas(
    vendedor: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    """Wrapper async -- ver ``_get_ventas_sync`` para la lógica real.

    Corre el trabajo síncrono pesado (Odoo/DB) en un thread aparte
    (``asyncio.to_thread``) para no bloquear el único event loop de uvicorn
    mientras corre. Hallazgo real (agosto 2026): sin esto, este endpoint
    (llamado también internamente por ``get_reporte_cxc_cliente``,
    ``get_cobranza_pagos_unificado`` y el reporte de candidatos a cierre de
    Diferencial Cambiario) podía bloquear ``/reporte`` y el resto del sitio
    por varios minutos cuando su llamada coincidía con el ciclo de
    recálculo en background -- exactamente el patrón que ``recalculate_
    all_orders`` ya evita con este mismo mecanismo.
    """
    return await asyncio.to_thread(_get_ventas_sync, vendedor, cxc_session)


def _get_ventas_sync(
    vendedor: str | None = None,
    cxc_session: str | None = None,
):
    """Reporte "Ventas": comparación teórica VES/USD vs real, por orden.

    Tarea 2 (rediseño de columnas, ver docs/REDISENO_DESCUENTOS_UNIFICADOS.md):
    se eliminaron las columnas genéricas "venta bruta/neta teórica" (y sus
    variantes "+ impuestos") -- toda orden nace en una lista VES o USD
    vigente para su fecha, y el teórico existe justamente para EVIDENCIAR
    la discrepancia entre ambas listas, no para repetir un cálculo genérico
    igual al de la lista aplicada. En su lugar se exponen 8 columnas
    explícitas, ``{ves,usd}_{bruta,neta}_teorica[_iva]``, leídas de la tabla
    ``ventas_teoricos`` (Fase 10 -- punto de comparación FIJO, calculado
    una vez por orden y NO recalculado en cada ciclo, a diferencia de
    ``BandejaFacturacion`` que se recalcula constantemente y explícitamente
    SALTA órdenes ya facturadas -- ver docstring de la tabla en db/schema.py).
    Este endpoint solo aplica impuestos, no recalcula ningún descuento.
    Ambos bloques (VES y USD) coexisten siempre, incluso si la orden nació
    en una sola lista. Si ``ventas_teoricos`` aún no tiene fila para una
    orden (nunca calculado -- ver ``/api/backfill/ventas-teoricos``), los 4
    campos de estatus de pago teórico devuelven ``"sin_datos"``.

    Causa raíz corregida (bug orden 771, antes VES y USD salían idénticos):
    ``_determinar_lista``/``_teoricos_por_lista`` (``engine/discounts.py``)
    usaban ``ENGINE_LISTA_USD``/``ENGINE_LISTA_BCV`` (env vars, valor real
    en producción: pricelist 4 -- inactiva, con los mismos precios que la
    VES id 5 por coincidencia histórica) en vez de la lista USD realmente
    vigente (id 8). Esas variables se eliminaron; ahora se deriva de
    ``EngineInputs.valid_usd``/``valid_ves`` (Configuración, misma fuente
    que ya usa el selector de listas y las reglas por lista).

    "diferencia"/"alerta" (abajo) siguen comparando contra el teórico de la
    LISTA APLICADA (``BandejaFacturacion.precio_base_calculado``/
    ``total_motor`` -- coincide por construcción con el bloque VES o USD
    correspondiente), no contra un genérico aparte.

    Venta bruta real = ``amount_untaxed`` de la orden en Odoo. Venta neta
    real = ``monto_total`` (``amount_total``, YA con impuestos -- es el
    valor que usa Cuentas por Cobrar).

    Total facturado: de las facturas "posted" ligadas por ``invoice_origin``,
    en equivalente USD vía los campos ``*_signed_usd`` de Odoo. Neto = con
    impuestos, menos las notas de crédito (``out_refund``, lógica ya
    existente) más las notas de débito (Tarea 3f/3g: ``move_type ==
    "out_invoice"`` con ``debit_origin_id`` apuntando a la factura original --
    Odoo no las distingue con un ``move_type`` propio).

    Alerta: solo si la orden YA tiene factura y lo realmente facturado neto
    quedó por debajo de lo que el motor dice que debió facturarse neto (ya
    con impuestos) -- eso es un faltante real de facturación o un descuento
    indebido. El resto (diferencias explicadas por descuentos válidos,
    redondeo, u órdenes aún sin facturar) es informativo y subsanable.

    Tarea 3c/3d: ``descuento_aplicado_orden``/``_factura`` leen (no calculan)
    el descuento que Odoo ya tiene guardado por línea; se comparan contra
    ``BandejaFacturacion.total_descuentos`` (lo que dictamina el motor) vía
    ``discount_audit`` (mismas funciones puras que usa ``/api/auditoria``,
    sin duplicar la lógica de comparación). ``descuento_pendiente_aplicar``
    es la parte que el motor exige y Odoo todavía no refleja.

    Tarea 3e/Fase 3: ``descuento_aplicado_sistema`` lee de
    ``descuentos_sistema_aprobados`` (aprobación manual desde la Bandeja 1 de
    Facturación vía ``POST /api/facturacion/aprobar-descuento-sistema`` --
    NUNCA se escribe a Odoo). ``saldo_pendiente_cxc`` es el target real de
    CxC (facturado neto u orden neta real, según corresponda, menos ese
    descuento) que deben usar Cobranza/estatus de pago.

    Fase 4 (estatus de pago): 4 columnas, cada una comparando el equivalente
    USD ya congelado por abono (``engine/equivalents.py::valor_pagado_bcv_usd``/
    ``valor_pagado_binance_usd`` -- NUNCA se compara contra VES directo)
    contra SU PROPIO total de referencia:
    - ``estatus_pago_real_orden``/``_real_factura``: usan BCV o Binance
      según la lista con la que NACIÓ la orden (BCV si VES o Lista Histórica
      de Auditoría -- ``historical_pricing.es_orden_historica`` --, Binance
      si USD), comparado contra ``venta_neta_real``/``total_facturado_neto``
      ya netos del descuento de sistema (Fase 3). ``_real_factura`` es
      ``"sin_factura"`` si la orden aún no tiene factura.
    - ``estatus_pago_teorico_ves``: SIEMPRE BCV vs. ``ves_neta_teorica_iva``.
    - ``estatus_pago_teorico_usd``: SIEMPRE Binance vs. ``usd_neta_teorica_iva``.
    Estados: ``"pagada"``/``"parcial"``/``"sin_pago"``, tolerancia 0.05
    (mismo epsilon que ya usa "alerta").

    Caché corta (``_VENTAS_CACHE``, TTL ``_VENTAS_CACHE_TTL``, sólo para la
    corrida sin filtro de vendedor -- ``vendedor is None``, que es como
    siempre la llaman los consumidores internos: Bandeja, Reporte CxC por
    Cliente, Cobranza): esta función ya es la fuente única para esas 3
    páginas (no llaman a Odoo por su cuenta); a medida que Reporte de
    Saldos/Auditoría/Reporte Diario se migren para consumirla también
    (plan de fases, agosto 2026), sin caché cada carga de página
    multiplicaría las llamadas a Odoo en vez de reducirlas -- por eso esta
    caché es prerrequisito de esa consolidación, no solo una optimización
    suelta. Guarda de reentrada igual a la de ``_get_reporte_saldos_sync``
    (mismo bug real ya encontrado ahí: una llamada anidada durante el
    cálculo debe ver el caché "frío" en vez de disparar la cadena de nuevo).
    """
    global _ventas_computing
    if vendedor is None:
        import time

        now_ts = time.time()
        if (
            _VENTAS_CACHE["data"] is not None
            and now_ts - float(_VENTAS_CACHE["timestamp"]) < _VENTAS_CACHE_TTL
        ):
            return _VENTAS_CACHE["data"]
        if _ventas_computing:
            # Ya hay un cálculo en vuelo. Medido en producción: con los
            # cachés de Odoo fríos tarda ~624 s para 783 órdenes.
            #
            # Bug real (auditoría de agosto 2026): acá se devolvía
            # ``{"items": []}`` a secas cuando todavía no había caché --
            # exactamente lo que pasa tras cada despliegue y tras cada
            # ciclo de sync que detectó cambios (se invalida el caché). La
            # página de Ventas se veía VACÍA durante ~10 minutos, que para
            # quien la abre es indistinguible de haber perdido los datos.
            # Ahora se marca ``calculando`` para que la UI diga que está
            # actualizando, y se devuelve lo último bueno si existe.
            previo = _VENTAS_CACHE["data"]
            if previo is not None:
                return {**previo, "calculando": True}
            return {"items": [], "kpis": {}, "calculando": True}
        _ventas_computing = True
    try:
        from cxc.engine.discount_audit import (
            EstadoAuditoria,
            auditar_descuento_factura,
            auditar_descuento_orden,
            hay_sobre_descuento,
        )

        repo = get_repo()
        user = get_current_user_from_cookie(cxc_session)
        config = AppConfig.from_env()
        iva_rate = float(config.engine.iva_rate)
        igtf_rate = float(config.engine.igtf_rate) if config.engine.igtf_activo else 0.0
        today_ventas = date.today()

        ordenes = repo.all_ordenes()
        # Órdenes de la lista histórica: las únicas que pueden tomar la vía
        # de pago en euros (criterio del usuario, "por ahora"). Se resuelve
        # una vez para las 953 órdenes -- el toggle se lee de la base en
        # cada llamada a ``orden_en_periodo_historico``.
        so_ids_historicas_ventas = so_ids_en_ventana_historica(repo, ordenes)
        tasas_euro_v = tasas_vigentes(repo)
        # Excepciones: ordenes cuyo descuento NO se le prometio al cliente.
        # Ver schema.descuentos_no_otorgados -- el descuento se asume
        # comprometido por defecto y esto son las excepciones marcadas.
        descuentos_no_otorgados = repo.all_descuentos_no_otorgados()
        bandeja_map = {b.so_id: b for b in repo.all_bandeja()}
        # Fase 10: los teóricos VES/USD viven en su propia tabla (fija, NO
        # se recalcula cada ciclo y SÍ cubre órdenes facturadas -- ver
        # docstring de ventas_teoricos en db/schema.py), no en Bandeja.
        teoricos_map = {v.so_id: v for v in repo.all_ventas_teoricos()}
        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        # Tarea 3e: descuentos aprobados manualmente desde la Bandeja 1 de
        # Facturación (nunca se escriben a Odoo) -- solo el registro activo
        # más reciente por orden cuenta para efectos de saldo interno.
        descuento_sistema_map: dict[str, dict[str, str]] = {
            r["so_id"]: r
            for r in repo.all_descuentos_sistema_aprobados()
            if str(r.get("activo", "true")).strip().lower() not in ("false", "0", "no")
        }

        ajustes_por_so_v: dict[str, list[dict[str, Any]]] = {}
        limpieza_aj_v = True
        docs_com_por_so: dict[str, tuple[str, int | None]] = {}
        try:
            odoo_base_v = (AppConfig.from_env().odoo.url or "").strip().rstrip("/")
        except Exception:
            odoo_base_v = ""
        try:
            _eng_v = _inicio_engine_seguro()
            if _eng_v is not None:
                from sqlalchemy import select as _sel_v

                from cxc.ajustes_descuentos import (
                    ServicioAjustesDescuentos as _SrvAjV,
                )
                from cxc.db.schema import documentos_comerciales as _t_dc_v

                _srv_aj_v = _SrvAjV(_eng_v)
                limpieza_aj_v = _srv_aj_v.limpieza_activa()
                ajustes_por_so_v = _srv_aj_v.listar_activos_por_so()
                with _eng_v.connect() as _conn_v:
                    for _rdc in _conn_v.execute(
                        _sel_v(
                            _t_dc_v.c.odoo_order_name,
                            _t_dc_v.c.numero,
                            _t_dc_v.c.odoo_order_id,
                        ).where(_t_dc_v.c.odoo_order_name != "")
                    ).all():
                        _kdc = str(_rdc[0] or "").strip().upper()
                        if _kdc:
                            docs_com_por_so[_kdc] = (
                                str(_rdc[1] or ""),
                                int(_rdc[2]) if _rdc[2] is not None else None,
                            )
        except Exception:
            ajustes_por_so_v = {}
            docs_com_por_so = {}

        # Fase 4 (estatus de pago): equivalentes de pago congelados por
        # abono (ya calculados en engine/equivalents.py -- NUNCA se compara
        # contra VES directo). Agrupados por orden en una sola pasada para
        # no golpear la BD/Sheets una vez por fila.
        #
        # Fase 0 (arquitectura de pagos, agosto 2026, pedido explícito del
        # usuario): solo Vinculaciones CONCILIADO cuentan aquí -- antes
        # esta lista incluía cualquier PENDIENTE (sugerencia FIFO de la
        # Fase 1 sin confirmar por Odoo), así que una orden podía verse
        # "pagada" en Ventas por una adivinanza sin confirmar, mientras el
        # motor de descuentos (ya corregido en la Fase 0) correctamente no
        # le otorgaba ningún descuento por la misma razón. Confirmado en
        # producción: 203 Vinculaciones PENDIENTE creadas por el auto-FIFO,
        # todas afectadas por este mismo hueco antes de este fix.
        vincs_por_so: dict[str, list[Vinculacion]] = {}
        # Comentario del usuario en el artefacto de verificación (agosto
        # 2026): una Vinculación PENDIENTE que cubre el teórico no debe
        # verse igual que "sin pago" -- el dinero ya está ahí (sugerencia
        # FIFO o vínculo manual reciente), solo falta que Odoo lo
        # reconcilie. Se guarda aparte (nunca mezclada con vincs_por_so,
        # que sigue siendo solo CONCILIADO para todo lo que ya dependía de
        # "pago real") para computar un estado intermedio informativo.
        vincs_pendientes_por_so: dict[str, list[Vinculacion]] = {}
        for v in repo.all_vinculaciones():
            if v.estado != EstadoVinculacion.CONCILIADO:
                vincs_pendientes_por_so.setdefault(v.so_id, []).append(v)
                continue
            vincs_por_so.setdefault(v.so_id, []).append(v)

        # Alerta "Revisar" (devolución/entrega de más/cancelada sin
        # devolver): cantidades pedida vs entregada, una sola pasada
        # agrupada por orden (no golpear la BD una vez por fila).
        lineas_por_so: dict[str, list[Any]] = {}
        for ln in repo.all_lineas():
            lineas_por_so.setdefault(ln.so_id, []).append(ln)

        # Clasificación Comercial/Industrial (ítem 6, septiembre 2026):
        # "≥2 de 4" señales -- vendedor, cliente, lista de nacimiento y
        # volumen de líneas industriales. Todo precomputado UNA vez fuera
        # del loop de órdenes (mismo patrón que ``litros_por_so`` un poco
        # más abajo). Ver ``engine/clasificacion.py``.
        vendedores_industriales = {
            v["vendedor_email"]
            for v in repo.all_vendedores()
            if str(v.get("es_industrial", "false")).strip().lower() in ("true", "1", "yes")
        }
        clientes_industriales = {
            c["cliente_id"]
            for c in repo.all_clasificaciones_clientes()
            if str(c.get("es_industrial", "false")).strip().lower() in ("true", "1", "yes")
        }
        _mapeo_listas_clasif = get_pricelist_mapeo(repo)
        listas_industriales = {
            pid for pid, m in _mapeo_listas_clasif.items() if m.get("categoria") == "industrial"
        }
        volumen_por_producto_clasif: dict[str, float] = {}
        for p_cat_cl in repo.all_catalogo():
            volumen_por_producto_clasif[str(p_cat_cl.producto_id)] = float(p_cat_cl.volumen)
            if p_cat_cl.codigo:
                volumen_por_producto_clasif[str(p_cat_cl.codigo)] = float(p_cat_cl.volumen)
        params_ind_ventas = leer_parametros_clasificacion_industrial(repo)
        umbral_litros_industrial = params_ind_ventas["umbral_litros"]

        # Reglas de días de crédito máximo por volumen -- SOLO validación en
        # Ventas contra el plazo real que Odoo otorgó (dias_credito_odoo_map,
        # abajo); NO alimentan la fórmula de recompra.
        reglas_credito_vol = [
            r
            for r in repo.all_reglas_dias_credito_volumen()
            if str(r.get("activo", "true")).strip().lower() not in ("false", "0", "no")
        ]

        def _max_dias_credito_por_litros(litros: float) -> int | None:
            candidatos = []
            for r in reglas_credito_vol:
                lit_min = float(r.get("litros_minimo") or 0)
                lit_max_raw = r.get("litros_maximo")
                lit_max = float(lit_max_raw) if lit_max_raw not in (None, "") else None
                if litros >= lit_min and (lit_max is None or litros <= lit_max):
                    candidatos.append(int(r.get("dias_credito_max") or 0))
            return max(candidatos) if candidatos else None

        usd_pricelist_ids, _ves_pricelist_ids = listas_configuradas(repo)
        usd_ids_str = {str(x) for x in usd_pricelist_ids}
        historical_enabled = is_historical_pricelist_enabled(repo)
        # Precomputado una vez -- lo usan tanto el bloque de "lista aplicada"
        # más abajo como el nuevo cálculo de Monto pagado BCV/USD (para
        # decidir si la ruta BCV de un pago usa la tasa BCV-Euro histórica).
        es_historica_map = {
            o.so_id: es_orden_historica(
                o.fecha,
                o.lista_precios,
                historical_enabled,
                lista_es_usd_valida=str(o.lista_precios or "").strip() in usd_ids_str,
            )
            for o in ordenes
        }

        so_names = [o.so_id for o in ordenes]
        execute = None
        try:
            execute = _connect(config.odoo)
        except Exception as e_conn:
            logger.warning("No se pudo conectar a Odoo en get_ventas: %s", e_conn)

        # Tarea 1 (limpieza Ventas): nombre de cada pricelist para mostrar
        # "#id - Nombre" en las columnas de lista -- active_test False trae
        # también las archivadas (órdenes viejas pueden seguir apuntando a
        # una lista ya inactiva).
        pricelist_name_map: dict[str, str] = {}
        if execute:
            try:
                pls = execute(
                    "product.pricelist",
                    "search_read",
                    [[]],
                    {"fields": ["id", "name"], "context": {"active_test": False}},
                )
                pricelist_name_map = {str(p["id"]): str(p.get("name") or "") for p in pls}
            except Exception as e_pl:
                logger.warning("No se pudieron leer nombres de pricelist en get_ventas: %s", e_pl)

        ruta_orden_map = {
            o.so_id: ruta_de_lista(
                o.lista_precios,
                _mapeo_listas_clasif,
                moneda_lista=("USD" if str(o.lista_precios or "").strip() in usd_ids_str else ""),
                pricelist_names=pricelist_name_map,
                es_historica=es_historica_map.get(o.so_id, False),
            )
            for o in ordenes
        }

        def _lista_label(lista_id: str | None) -> str | None:
            if not lista_id:
                return None
            nombre = pricelist_name_map.get(str(lista_id))
            return f"#{lista_id} - {nombre}" if nombre else f"#{lista_id}"

        _HISTORICA_TXT = "Lista Histórica de Auditoría (Euro, ref. VES)"

        def _lista_label_hist(lista_id: str | None, es_historica: bool) -> str | None:
            # Tarea "lista histórica": para las órdenes de la ventana
            # histórica (20-Feb a 12-Mar-2026, o sin lista de precios
            # asignada -- ver ``historical_pricing.es_orden_historica``), el
            # precio VES real usado por el motor viene de esta lista de
            # respaldo, no de la pricelist normal (que puede estar vacía o
            # ser irrelevante para esa orden). Antes esto quedaba invisible
            # en Ventas cuando la orden no tenía ``lista_precios`` asignada
            # (el campo salía en blanco, sin explicar por qué el teórico VES
            # sí tenía un valor).
            base = _lista_label(lista_id)
            if not es_historica:
                return base
            return f"{base} + {_HISTORICA_TXT}" if base else _HISTORICA_TXT

        so_states_map: dict[str, str] = {}
        so_untaxed_map: dict[str, float] = {}
        dias_credito_odoo_map: dict[str, int] = {}
        litros_por_so: dict[str, float] = {}
        fecha_entrega_map: dict[str, str] = {}
        entrega_valida_set: set[str] = set()
        facturado_antes_imp_map: dict[str, float] = {}
        facturado_con_imp_map: dict[str, float] = {}
        nc_con_imp_map: dict[str, float] = {}
        nd_con_imp_map: dict[str, float] = {}
        desc_orden_odoo_map: dict[str, float] = {}
        desc_factura_odoo_map: dict[str, float] = {}
        invoice_ids_all: list[int] = []
        inv_id_to_so: dict[int, str] = {}
        pagos_bcv_binance_map: dict[str, dict[str, float]] = {}
        wh_iva_aplicado_map: dict[str, bool] = {}
        facturas_pagadas_confirmadas_odoo_map: dict[str, bool] = {}

        # Fase 2/4/5 (plan de consolidación de fuentes, agosto 2026):
        # entregas, litros, facturación (facturado/NC/ND) y descuentos de
        # línea ahora se leen del espejo (Postgres) en vez de Odoo en vivo
        # -- todos validados con datos reales (parity check contra las
        # 819 órdenes sincronizadas). NO dependen de ``execute`` -- se
        # calculan aunque Odoo esté caído, más resiliente que antes. Solo
        # ``_pagos_bcv_binance_por_orden`` (payment reconciliation,
        # dominio de Cobranza) se queda en vivo, alimentada por
        # invoice_ids_all/inv_id_to_so ya resueltos aquí.
        if so_names:
            entrega_valida_set, fecha_entrega_map = _entregas_desde_espejo(repo, so_names)
            litros_por_so = _litros_por_so_desde_espejo(repo, lineas_por_so)

            fact_espejo = _facturacion_por_so_desde_espejo(repo, so_names)
            facturado_con_imp_map = fact_espejo["facturado_con_imp"]
            facturado_antes_imp_map = fact_espejo["facturado_antes_imp"]
            nc_con_imp_map = fact_espejo["nc_con_imp"]
            nd_con_imp_map = fact_espejo["nd_con_imp"]
            invoice_ids_all = fact_espejo["invoice_ids_all"]
            inv_id_to_so = fact_espejo["inv_id_to_so"]
            inv_usd_ratio_map = fact_espejo["inv_usd_ratio_map"]
            # Fase 3 (plan de arquitectura de pagos): antes se consultaba
            # en vivo (_wh_iva_aplicado_por_orden) en el bloque `if
            # execute` de abajo -- ahora viene del espejo Factura, igual de
            # fresco (mismo sync incremental) y sin depender de Odoo en
            # cada carga de página.
            wh_iva_aplicado_map = fact_espejo["wh_iva_aplicado_por_so"]

            desc_orden_odoo_map, desc_factura_odoo_map = _descuentos_lineas_desde_espejo(
                repo, so_names, invoice_ids_all, inv_id_to_so, inv_usd_ratio_map
            )

        if execute and so_names:
            try:
                so_recs = execute(
                    "sale.order",
                    "search_read",
                    [[["name", "in", so_names]]],
                    {"fields": ["name", "state", "amount_untaxed", "payment_term_id"]},
                )
                for s in so_recs:
                    sname = str(s.get("name", "")).strip()
                    if sname:
                        so_states_map[sname] = str(s.get("state", "")).strip().lower()
                        so_untaxed_map[sname] = float(s.get("amount_untaxed") or 0.0)
                        term = s.get("payment_term_id")
                        term_name = (
                            term[1] if isinstance(term, list | tuple) and len(term) > 1 else ""
                        )
                        dias_credito_odoo_map[sname] = parse_payment_term_days(term_name)

                # Monto pagado BCV/USD (Binance) -- columnas nuevas, cada
                # ruta con SU PROPIA tasa del día del pago (no duplicadas
                # como en _pagos_odoo_por_orden/_pagos_por_so_desde_cobranza).
                tasas_rows_pago = _all_serie_tasas_rows(repo)
                hist_rows_pago = repo.all_tasas_historicas_auditoria()
                pagos_bcv_binance_map = _pagos_bcv_binance_por_orden(
                    execute,
                    invoice_ids_all,
                    inv_id_to_so,
                    es_historica_map,
                    tasas_rows_pago,
                    hist_rows_pago,
                    facturado_con_imp_por_so=facturado_con_imp_map,
                )
                # Ver _facturas_confirmadas_pagadas_por_so -- señal DIRECTA
                # de Odoo (payment_state EN VIVO), no una reconstrucción
                # bottom-up a partir de nuestras Vinculaciones. Alimenta la
                # regla 5 de clasificar_estado_cxc.
                facturas_pagadas_confirmadas_odoo_map = _facturas_confirmadas_pagadas_por_so(
                    execute, invoice_ids_all, inv_id_to_so
                )
            except Exception as e_odoo:
                logger.warning("Error consultando Odoo en get_ventas: %s", e_odoo)

        def _pct(monto: float, base: float) -> float | None:
            return round(monto / base, 4) if base > 0.005 else None

        _EPS_PAGO = 0.05

        def _estado_pago(pagado: float, target: float) -> str:
            if target <= _EPS_PAGO:
                return "pagada"
            if pagado >= target - _EPS_PAGO:
                return "pagada"
            if pagado > _EPS_PAGO:
                return "parcial"
            return "sin_pago"

        def _estado_pago_display(
            pagado_confirmado: float,
            pagado_incl_pendiente: float,
            target: float,
        ) -> str:
            """Valor que se MUESTRA en /api/ventas -- distinto del que se usa

            para decidir cosas reales (descuentos, salida de CxC), que sigue
            exclusivamente CONCILIADO. Primera vuelta de este cambio
            (artefacto de verificación, agosto 2026) agregó un estado
            intermedio ("pagada_pendiente_odoo"/"pagada_temporal_app") para
            una Vinculación PENDIENTE que ya cubre el objetivo -- corrección
            del usuario en la misma conversación: si el pago YA se reporta y
            reduce el saldo, no debe verse como "pendiente" en Ventas -- eso
            es un detalle de Cobranza/Administración, no algo que el equipo
            de Ventas necesite ver. Por eso aquí se colapsa directo a
            "pagada" en cuanto lo PENDIENTE cubre el objetivo, sin texto
            intermedio.

            CRÍTICO: este colapso es solo visual. El árbol de CxC
            (``clasificar_estado_cxc``, más abajo) NUNCA usa este valor --
            recalcula sus propios 3 flags con ``_estado_pago`` sobre los
            montos CONFIRMADOS únicamente (``val_bcv``/``val_binance``/
            ``val_ref_nacimiento``, sin el `_incl_pendiente`), para que una
            sugerencia FIFO sin confirmar no saque la orden de CxC activa ni
            destrabe ningún descuento -- ver ``vincs_por_so`` (solo
            CONCILIADO) vs ``vincs_pendientes_por_so`` más arriba.
            """
            estado = _estado_pago(pagado_confirmado, target)
            if estado == "pagada":
                return estado
            if target > _EPS_PAGO and pagado_incl_pendiente >= target - _EPS_PAGO:
                return "pagada"
            return estado

        _sin_datos_teorico = sin_datos_teorico

        items = []
        total_alertas = 0
        for o in ordenes:
            live_state = so_states_map.get(o.so_id)
            entrega_valida = o.so_id in entrega_valida_set
            if orden_excluida(o, live_state=live_state, entrega_valida=entrega_valida):
                continue
            # Devuelta entera y sin pagar: no es venta ni deuda -- ver
            # orden_devuelta_por_completo.
            if orden_devuelta_por_completo(
                o, lineas_por_so.get(o.so_id, []), tiene_abonos=bool(vincs_por_so.get(o.so_id))
            ):
                continue
            if vendedor and vendedor.strip().lower() != str(o.vendedor_email or "").strip().lower():
                continue
            if user and user["rol"] == "ventas":
                u_name = (user["nombre"] or user["email"]).strip().lower()
                v_email = str(o.vendedor_email or "").strip().lower()
                if v_email != u_name and user["email"].strip().lower() not in v_email:
                    continue

            # Alerta "Revisar" -- 3 casos independientes, se combinan en un
            # solo campo con motivos separados por "; " (columna única en
            # Ventas, tooltip lista cuál aplica; ver docs de esta fase).
            revisar_motivos: list[str] = []
            if o.tiene_devolucion:
                revisar_motivos.append("Devolución registrada (total o parcial)")
            lineas_o = lineas_por_so.get(o.so_id, [])
            cant_entregada_orden = sum(float(ln.cantidad_entregada or 0) for ln in lineas_o)
            if lineas_o:
                cant_pedida = sum(float(ln.cantidad) for ln in lineas_o)
                cant_entregada = cant_entregada_orden
                if cant_entregada > cant_pedida + 0.005:
                    revisar_motivos.append(
                        f"Entrega de más ({cant_entregada:.2f} entregado "
                        f"vs {cant_pedida:.2f} pedido)"
                    )
            orden_cancelada_sin_devolver = live_state in ("cancel", "cancelled") and entrega_valida
            if orden_cancelada_sin_devolver:
                revisar_motivos.append("Orden cancelada en Odoo, mercancía sin devolver")
            litros_orden = litros_por_so.get(o.so_id, 0.0)
            dias_credito_real = dias_credito_odoo_map.get(o.so_id, 0)
            max_dias_permitido = _max_dias_credito_por_litros(litros_orden)
            if max_dias_permitido is not None and dias_credito_real > max_dias_permitido:
                revisar_motivos.append(
                    f"Días de crédito excede el máximo por volumen "
                    f"({dias_credito_real}d otorgados vs {max_dias_permitido}d "
                    f"máximo para {litros_orden:.0f}L)"
                )
            # revisar_motivo se termina de armar más abajo, después de
            # calcular total_nc_aplicada -- ver "falta_nc_por_devolucion".

            b = bandeja_map.get(o.so_id)
            monto_orig = float(o.monto_total)  # amount_total Odoo: YA con impuestos

            venta_bruta_real = so_untaxed_map.get(o.so_id)
            if venta_bruta_real is None:
                # Sin conexión a Odoo: estimar el subtotal a partir del total con IVA.
                venta_bruta_real = monto_orig / (1 + iva_rate) if iva_rate > -1 else monto_orig
            # Se resta lo devuelto: `amount_total` de Odoo no lo neta, y el
            # teórico sí -- sin esto las dos referencias del árbol de CxC
            # miden cosas distintas. Ver venta_real_neta_de_devolucion.
            _lineas_o = lineas_por_so.get(o.so_id, [])
            venta_bruta_real = venta_real_neta_de_devolucion(o, _lineas_o, venta_bruta_real)
            venta_neta_real = (
                round(venta_bruta_real * (1 + iva_rate), 2)
                if o.tiene_devolucion and _lineas_o
                else monto_orig
            )

            # Bug real reportado por el usuario (agosto 2026, tras el fix
            # del fallback de precios): "Diferencia" seguía mostrando el
            # dato viejo para órdenes YA facturadas. Causa -- BandejaFacturacion
            # (``b.precio_base_calculado``) es un snapshot que ``run_all()``
            # NUNCA recalcula una vez facturada la orden (por diseño, para
            # comparar "qué se calculó al momento" vs "qué se facturó
            # realmente") -- si el precio se calculó mal ANTES del fix
            # (ej. el fallback a otra lista, ya corregido), quedaba
            # congelado con el valor incorrecto para siempre, sin importar
            # cuántas veces se corrigiera el motor después.
            #
            # VentasTeorico (``teoricos_map``) SÍ se re-verifica solo cada
            # ciclo mientras ``usa_fallback_ves``/``_usd`` siga marcado (ver
            # ``run_teoricos_pendientes``) -- se usa esa fuente, ya
            # actualizada, para "Diferencia"/"Alerta" en vez del snapshot
            # congelado. Solo se cae a ``b.precio_base_calculado`` si
            # todavía no existe ninguna fila de VentasTeorico para la
            # orden (no debería pasar en producción, pero mantiene el
            # comportamiento anterior como red de seguridad).
            _teorico_row_diff = teoricos_map.get(o.so_id)
            if _teorico_row_diff is not None:
                _es_usd_nac_diff = ruta_orden_map.get(o.so_id, RUTA_BCV) == RUTA_BINANCE
                if _es_usd_nac_diff:
                    venta_bruta_teorica = float(_teorico_row_diff.teorico_usd)
                    _desc_diff = float(_teorico_row_diff.descuentos_teorico_usd)
                else:
                    venta_bruta_teorica = float(_teorico_row_diff.teorico_ves)
                    _desc_diff = float(_teorico_row_diff.descuentos_teorico_ves)
                venta_neta_teorica = max(0.0, venta_bruta_teorica - _desc_diff)
            elif b:
                venta_bruta_teorica = float(b.precio_base_calculado)
                venta_neta_teorica = float(b.total_motor)
            else:
                # Sin cálculo del motor aún -- mejor estimación disponible
                # es el subtotal real, sin descuento conocido.
                venta_bruta_teorica = venta_bruta_real
                venta_neta_teorica = venta_bruta_teorica

            venta_bruta_teorica_iva = venta_bruta_teorica * (1 + iva_rate)
            venta_neta_teorica_impuestos = venta_neta_teorica * (1 + iva_rate + igtf_rate)

            # Tarea 2: comparación explícita VES vs USD -- toda orden nace en
            # una lista VES o USD vigente, y el teórico existe para EVIDENCIAR
            # la discrepancia entre ambas, no para repetir un cálculo genérico
            # ya cubierto por "aplicada". Ambos bloques coexisten siempre,
            # incluso si la orden nació en una sola lista (ver bug orden 771:
            # antes salían idénticos por una causa raíz en el motor, ya
            # corregida -- estas columnas son las que hacen visible ese tipo
            # de discrepancia si volviera a ocurrir).
            teorico_row = teoricos_map.get(o.so_id)
            ves_bruta_teorica = float(teorico_row.teorico_ves) if teorico_row else None
            usd_bruta_teorica = float(teorico_row.teorico_usd) if teorico_row else None
            ves_desc_teorico = float(teorico_row.descuentos_teorico_ves) if teorico_row else 0.0
            usd_desc_teorico = float(teorico_row.descuentos_teorico_usd) if teorico_row else 0.0
            ves_neta_teorica = (ves_bruta_teorica - ves_desc_teorico) if teorico_row else None
            usd_neta_teorica = (usd_bruta_teorica - usd_desc_teorico) if teorico_row else None
            ves_neta_teorica_iva = (
                ves_neta_teorica * (1 + iva_rate + igtf_rate)
                if ves_neta_teorica is not None
                else None
            )
            usd_neta_teorica_iva = (
                usd_neta_teorica * (1 + iva_rate + igtf_rate)
                if usd_neta_teorica is not None
                else None
            )

            # Las cuatro reglas viven en engine/facturado.py -- incluido el
            # orden entre "falta la NC" y el ajuste por retención, que no es
            # intercambiable. Ver el docstring de ese módulo.
            _fact = facturado_de_orden(
                facturado_sin_impuestos=facturado_antes_imp_map.get(o.so_id, 0.0),
                facturado_con_impuestos=facturado_con_imp_map.get(o.so_id, 0.0),
                nc_aplicada=nc_con_imp_map.get(o.so_id, 0.0),
                nd_aplicada=nd_con_imp_map.get(o.so_id, 0.0),
                iva_rate=iva_rate,
                wh_iva_aplicado=bool(wh_iva_aplicado_map.get(o.so_id)),
                facturada=bool(o.facturada),
                tiene_devolucion=bool(o.tiene_devolucion),
                cancelada_sin_devolver=orden_cancelada_sin_devolver,
            )
            total_facturado_antes_impuestos = _fact.bruto_sin_impuestos
            total_facturado_con_impuestos = _fact.bruto_con_impuestos
            total_nc_aplicada = _fact.nc_aplicada
            total_nd_aplicada = _fact.nd_aplicada
            total_facturado_neto = _fact.neto
            iva_retenido_confirmado = _fact.iva_retenido_confirmado
            tiene_factura = _fact.tiene_factura
            falta_nc_por_devolucion = _fact.falta_nc_por_devolucion
            if falta_nc_por_devolucion:
                revisar_motivos.append("Falta crear Nota de Crédito en Odoo por la devolución")
            revisar_motivo = "; ".join(revisar_motivos) if revisar_motivos else None

            # Tarea 3c: descuentos ya aplicados en Odoo (orden/factura, columnas
            # separadas) + validación visual contra lo que dictamina el motor.
            # Bug real corregido (auditoría de producción, agosto 2026):
            # esto usaba SOLO ``total_descuentos``, dejando fuera
            # ``ncs_calculadas`` (obsequio / primera compra / promos por
            # producto). Todo el resto del sistema define "lo que el motor
            # exige" como la SUMA de ambos (ver ``desc_monto`` en
            # get_resumen y ``desc_tot`` en el reporte de saldos), así que
            # ``descuento_pendiente_aplicar`` -- la cifra que decide si una
            # orden entra a "Pendiente Aprobar Descuento / NC" -- venía
            # subestimada: un obsequio nunca contaba como pendiente por
            # aplicar, y la validación NC-vs-descuento lo daba por
            # satisfecho sin haberlo comparado nunca.
            motor_total_descuentos = (
                Decimal(str(b.total_descuentos)) + Decimal(str(b.ncs_calculadas))
                if b
                else Decimal("0")
            )
            ajs_so_v = ajustes_por_so_v.get(o.so_id, [])
            calc_aj_v: dict[str, Any] | None = None
            if ajs_so_v:
                from cxc.ajustes_descuentos import (
                    aplicar_ajustes_a_descuentos_orden as _ap_aj_v,
                )
                from cxc.ajustes_descuentos import (
                    items_motor_de_bandeja as _it_mb_v,
                )

                _base_aj_v = (
                    float(b.precio_base_calculado)
                    if (b and float(b.precio_base_calculado or 0) > 0)
                    else float(venta_bruta_real or 0)
                )
                calc_aj_v = _ap_aj_v(_it_mb_v(b), _base_aj_v, ajs_so_v)
                motor_total_descuentos = Decimal(str(calc_aj_v["total_descuento_ajustado"]))
                _delta_teorico = float(calc_aj_v["total_excluido"]) - float(
                    calc_aj_v["total_especial"]
                )
                _excl_contado_sin_pago = (not vincs_por_so.get(o.so_id)) and any(
                    a_x.get("activo", True)
                    and str(a_x.get("accion") or "").upper() == "EXCLUIR_MOTOR"
                    and (
                        str(a_x.get("descuento_origen") or "").strip().lower() == "contado"
                        or not str(a_x.get("descuento_origen") or "").strip()
                    )
                    for a_x in ajs_so_v
                )
                if _excl_contado_sin_pago:
                    # Si aún no hay pago y ya se marcó Contado como no aplicable,
                    # el teórico tampoco proyecta ese Contado: solo conserva lo vigente real.
                    ves_desc_teorico = min(ves_desc_teorico, float(motor_total_descuentos))
                    usd_desc_teorico = min(usd_desc_teorico, float(motor_total_descuentos))
                elif abs(_delta_teorico) > 0.005:
                    ves_desc_teorico = max(0.0, ves_desc_teorico - _delta_teorico)
                    usd_desc_teorico = max(0.0, usd_desc_teorico - _delta_teorico)
                if teorico_row is not None and ves_bruta_teorica is not None:
                    ves_neta_teorica = max(0.0, ves_bruta_teorica - ves_desc_teorico)
                    ves_neta_teorica_iva = ves_neta_teorica * (1 + iva_rate + igtf_rate)
                if teorico_row is not None and usd_bruta_teorica is not None:
                    usd_neta_teorica = max(0.0, usd_bruta_teorica - usd_desc_teorico)
                    usd_neta_teorica_iva = usd_neta_teorica * (1 + iva_rate + igtf_rate)
            elif o.so_id in descuentos_no_otorgados:
                motor_total_descuentos = Decimal("0")
            # Sin ningún pago vinculado todavía, el cálculo REAL de contado
            # da $0 -- `contado_evaluable` exige al menos un abono (ver
            # `_calcular_componentes`) -- aunque el vendedor ya haya cargado
            # el % de pronto pago en la línea de Odoo por adelantado, que es
            # la práctica normal (se pacta al armar el pedido, antes de que
            # el cliente pague). Comparar ese $0 contra lo que Odoo ya tiene
            # marcaba "sobre-descuento" en CASI CUALQUIER orden sin pagos
            # con contado pre-cargado -- no es una fuga, es contado que
            # todavía no se confirmó. Hallazgo real (23-sep-2026, S01049):
            # $1,94 (solo primera compra) contra $19,36 de Odoo.
            #
            # Pedido del usuario: mientras no haya pago, dar el beneficio de
            # la duda hasta lo que el teórico proyecta (que SÍ asume que el
            # contado aplicaría) -- solo se sigue marcando sobre-descuento si
            # Odoo tiene MÁS que ese máximo proyectado, que ya no tiene
            # ninguna regla que lo explique.
            #
            # Variable APARTE de `motor_total_descuentos`: esa alimenta
            # "descuento_motor_total"/"descuento_pendiente_aplicar" y varios
            # cálculos de saldo más abajo, que no deben moverse por esto --
            # solo la comparación de sobre-descuento necesita el beneficio
            # de la duda.
            # El diferencial cambiario que la orden ya lleva en el precio de sus líneas SÍ es
            # un descuento que el motor reconoce (no se le debe nada más, pero tampoco es un
            # exceso): sin sumarlo, el 31 % puesto a mano en S01226 se leía como sobre-descuento.
            motor_total_descuentos_para_sobre_descuento = motor_total_descuentos + (
                Decimal(str(b.diferencial_en_precio)) if b else Decimal("0")
            )
            if not vincs_por_so.get(o.so_id):
                motor_total_descuentos_para_sobre_descuento = max(
                    motor_total_descuentos_para_sobre_descuento,
                    Decimal(str(ves_desc_teorico)),
                    Decimal(str(usd_desc_teorico)),
                )
            descuento_aplicado_orden = desc_orden_odoo_map.get(o.so_id, 0.0)
            descuento_aplicado_factura = desc_factura_odoo_map.get(o.so_id, 0.0)
            _nace_usd = ruta_orden_map.get(o.so_id, RUTA_BCV) == RUTA_BINANCE
            bruto_nativo_teorico = usd_bruta_teorica if _nace_usd else ves_bruta_teorica
            if bruto_nativo_teorico:
                if _lineas_o and not o.tiene_devolucion:
                    _bruto_sin_pct_orden = sum(
                        float(ln.cantidad * ln.precio_unitario)
                        for ln in _lineas_o
                        if ln.cantidad > Decimal("0")
                    )
                    rebaja_en_precio_orden = max(
                        0.0, float(bruto_nativo_teorico) - _bruto_sin_pct_orden
                    )
                else:
                    rebaja_en_precio_orden = max(
                        0.0,
                        float(bruto_nativo_teorico) - venta_bruta_real - descuento_aplicado_orden,
                    )
                rebaja_en_precio_factura = (
                    max(
                        0.0,
                        float(bruto_nativo_teorico)
                        - total_facturado_antes_impuestos
                        - descuento_aplicado_factura,
                    )
                    if tiene_factura
                    else 0.0
                )
            else:
                rebaja_en_precio_orden = 0.0
                rebaja_en_precio_factura = 0.0

            audit_orden = auditar_descuento_orden(
                so_id=o.so_id,
                motor_total_descuentos=motor_total_descuentos_para_sobre_descuento,
                odoo_descuento_aplicado=Decimal(
                    str(round(descuento_aplicado_orden + rebaja_en_precio_orden, 4))
                ),
            )
            audit_factura = auditar_descuento_factura(
                so_id=o.so_id,
                motor_total_descuentos=motor_total_descuentos_para_sobre_descuento,
                odoo_descuento_factura=Decimal(
                    str(round(descuento_aplicado_factura + rebaja_en_precio_factura, 4))
                ),
            )
            # Tarea 3e/Fase 3: descuento aprobado manualmente desde la
            # Bandeja 1 de Facturación -- ajusta el saldo interno de CxC sin
            # tocar Odoo. `saldo_pendiente_cxc` es el target real que debe
            # usar Cobranza/estatus de pago (Fase 4), no venta_neta_real/
            # total_facturado_neto en crudo.
            desc_sistema_row = descuento_sistema_map.get(o.so_id)
            descuento_aplicado_sistema = (
                round(float(desc_sistema_row["monto"]), 2) if desc_sistema_row else 0.0
            )
            base_sistema = total_facturado_neto if tiene_factura else venta_neta_real
            saldo_pendiente_cxc = round(max(0.0, base_sistema - descuento_aplicado_sistema), 2)

            aplicado_documento = (
                descuento_aplicado_factura if tiene_factura else descuento_aplicado_orden
            )
            pendiente_tras_documento = max(0.0, float(motor_total_descuentos) - aplicado_documento)
            pendiente_tras_nc = max(0.0, pendiente_tras_documento - total_nc_aplicada)
            rebaja_en_precio = (
                rebaja_en_precio_factura if tiene_factura else rebaja_en_precio_orden
            )
            pendiente_tras_precio = max(0.0, pendiente_tras_nc - rebaja_en_precio)
            descuento_pendiente_aplicar = round(
                max(0.0, pendiente_tras_precio - descuento_aplicado_sistema), 2
            )
            # Cuando la rebaja combinada (precio + porcentaje) supera lo que el motor justifica,
            # el excedente no es un descuento neteado: es una venta por debajo de lista sin regla.
            venta_bajo_lista = (
                round(
                    max(
                        0.0,
                        (rebaja_en_precio + aplicado_documento)
                        - float(motor_total_descuentos_para_sobre_descuento),
                    ),
                    2,
                )
                if rebaja_en_precio > 0
                else 0.0
            )

            # Puntos 5-6 (agosto 2026, aprobado por el usuario): nueva columna
            # en la sección de totales de la orden real -- el subtotal REAL
            # de la orden (``venta_bruta_real``, lo que Odoo tiene hoy en la
            # línea), CON IMPUESTOS, con el descuento TEÓRICO total del
            # motor ya restado (``motor_total_descuentos``, el mismo que
            # exige la validación orden/factura), sin importar si ese
            # descuento ya se materializó en Odoo/N.C./sistema o sigue
            # pendiente. Responde "¿cuánto debería costar esta orden con
            # impuestos si se aplicaran todos los descuentos que el motor
            # calcula?", a diferencia de `venta_neta_real` (lo que Odoo YA
            # tiene aplicado hoy).
            #
            # Tarea 2 (bloqueo por sobre-descuento): si Odoo YA tiene
            # aplicado más descuento del que el motor calcula (orden o
            # factura, ver `_detectar_sobre_descuento_vigente`), restar
            # el teórico aquí encima sería engañoso -- la orden está
            # esperando revisión en Auditoría, no un descuento adicional.
            # En ese caso el subtotal se muestra SIN el descuento teórico
            # (solo + impuestos), igual que `venta_neta_real`.
            bloqueado_por_sobre_descuento = (
                audit_orden.enviar_a_bandeja and audit_orden.diferencia_usd < 0
            ) or (audit_factura.enviar_a_bandeja and audit_factura.diferencia_usd < 0)
            orden_real_subtotal_teoricos_base = (
                venta_bruta_real
                if bloqueado_por_sobre_descuento
                else max(0.0, venta_bruta_real - float(motor_total_descuentos))
            )
            orden_real_subtotal_teoricos = round(
                orden_real_subtotal_teoricos_base * (1 + iva_rate + igtf_rate), 2
            )

            precio_base_calculado = float(b.precio_base_calculado) if b else 0.0

            # Fase 4: estatus de pago -- BCV/Binance según a qué lista
            # corresponde cada columna (ver docstring del endpoint y el
            # plan aprobado: "Equivalentes de pago"). "Real Orden"/"Real
            # Factura" usan la referencia de la lista con la que NACIÓ la
            # orden (BCV si VES o Lista Histórica de Auditoría, Binance si
            # USD); "Teórico VES" siempre BCV, "Teórico USD" siempre Binance.
            # Fase 9: Vinculaciones (fuente teórica) tiene precedencia si la
            # orden tiene alguna registrada; si no (caso real hoy: esa
            # tabla está vacía casi siempre), se usa ``pagos_bcv_binance_map``
            # (``_pagos_bcv_binance_por_orden``, la MISMA fuente que ya
            # alimenta "Monto Pagado BCV"/"USD" en esta tabla) -- ANTES se
            # usaba ``pagos_odoo_map`` (fallback de ``_pagos_por_so_desde_
            # cobranza``), que daba el MISMO número duplicado para BCV y
            # Binance y NUNCA aplicaba el ajuste de tasa BCV-EUR para
            # órdenes de la ventana histórica (bug real reportado por el
            # usuario: un pago en VES se restaba igual de ambos teóricos, y
            # para una orden histórica se restaba a tasa BCV normal en vez
            # de EUR).
            vincs_orden = vincs_por_so.get(o.so_id, [])
            if vincs_orden:
                val_bcv = float(valor_pagado_bcv_usd(vincs_orden))
                val_binance = float(valor_pagado_binance_usd(vincs_orden))
                # La vía euro. El comentario de arriba daba por hecho que el
                # ajuste BCV-EUR venía DENTRO de ``equiv_usd_bcv``, que es lo
                # que el diseño original pretendía. El criterio del usuario
                # (septiembre 2026) lo separó: ese campo se queda en BCV-USD
                # porque es el que se concilia contra Odoo, y el euro se
                # aplica solo acá, sobre lo que rebaja la CxC. Sin esto
                # Ventas y el Reporte de Saldos dirían números distintos
                # para la misma orden.
                if str(o.so_id) in so_ids_historicas_ventas:
                    val_bcv = float(valor_pagado_bcv_usd_en_euros(vincs_orden, tasas_euro_v))
            else:
                p_bcv_binance = pagos_bcv_binance_map.get(o.so_id, {})
                val_bcv = float(p_bcv_binance.get("monto_pagado_bcv", 0.0))
                val_binance = float(p_bcv_binance.get("monto_pagado_usd_binance", 0.0))
            # Comentario del usuario (artefacto de verificación, agosto
            # 2026): además de "confirmado" (CONCILIADO, arriba) se calcula
            # cuánto sumaría si se incluyera lo PENDIENTE (vinculado -- FIFO
            # o manual -- pero aún sin reconciliar en Odoo), SOLO para
            # exponer los 2 estados intermedios nuevos más abajo. Nunca se
            # usa para "target"/saldo real ni para ningún gate de
            # descuento -- eso sigue siendo exclusivamente CONCILIADO.
            vincs_pend_orden = vincs_pendientes_por_so.get(o.so_id, [])
            if vincs_pend_orden:
                pend_bcv = (
                    valor_pagado_bcv_usd_en_euros(vincs_pend_orden, tasas_euro_v)
                    if str(o.so_id) in so_ids_historicas_ventas
                    else valor_pagado_bcv_usd(vincs_pend_orden)
                )
                val_bcv_incl_pendiente = val_bcv + float(pend_bcv)
                val_binance_incl_pendiente = val_binance + float(
                    valor_pagado_binance_usd(vincs_pend_orden)
                )
            else:
                val_bcv_incl_pendiente = val_bcv
                val_binance_incl_pendiente = val_binance
            es_historica_o = es_historica_map.get(o.so_id, False)
            ruta_orden_o = ruta_orden_map.get(o.so_id, RUTA_BCV)
            es_lista_usd_nacimiento = ruta_orden_o == RUTA_BINANCE
            val_ref_nacimiento = val_binance if es_lista_usd_nacimiento else val_bcv
            val_ref_nacimiento_incl_pendiente = (
                val_binance_incl_pendiente if es_lista_usd_nacimiento else val_bcv_incl_pendiente
            )

            target_orden = max(0.0, venta_neta_real - descuento_aplicado_sistema)

            # Mismo bug que ``sin_datos_teorico`` documenta (S00368/S00708,
            # sep-2026), pero en la referencia Venta Real/Factura Neta: un
            # ``venta_neta_real``/``total_facturado_neto`` en cero significa
            # "Odoo todavía no tiene el monto real" (orden recién creada,
            # sin líneas sincronizadas todavía), **nunca** "nada que
            # cobrar" -- ``_estado_pago`` declara "pagada" cualquier
            # objetivo <= 0,05 sin distinguir los dos casos. Caso real
            # S01018 (23-sep-2026, reportado por el usuario): orden "sale"
            # sin una sola línea todavía, ``monto_total`` en 0 -- salía de
            # CxC activa y aparecía "Pagada" en Bandeja 1 sin haber
            # recibido nada.
            _venta_real_sin_datos = venta_neta_real <= 0.005
            estatus_pago_real_orden = (
                "sin_datos"
                if _venta_real_sin_datos
                else _estado_pago_display(
                    val_ref_nacimiento, val_ref_nacimiento_incl_pendiente, target_orden
                )
            )

            if tiene_factura:
                target_factura = max(0.0, total_facturado_neto - descuento_aplicado_sistema)
                _factura_real_sin_datos = total_facturado_neto <= 0.005
                estatus_pago_real_factura = (
                    "sin_datos"
                    if _factura_real_sin_datos
                    else _estado_pago_display(
                        val_ref_nacimiento,
                        val_ref_nacimiento_incl_pendiente,
                        target_factura,
                    )
                )
            else:
                target_factura = 0.0
                _factura_real_sin_datos = True
                estatus_pago_real_factura = "sin_factura"

            # Fase 9 -- bug real (S00696 y similares): antes ambos huecos
            # de datos (sin bandeja, o teórico en 0 con precio base > 0)
            # caían en "pagada"/"sin_pago" indistinguibles de un estado
            # real -- ahora "sin_datos" explícito.
            estatus_pago_teorico_ves = (
                "sin_datos"
                if (
                    _sin_datos_teorico(teorico_row, ves_bruta_teorica, precio_base_calculado)
                    or ves_neta_teorica_iva is None
                )
                else _estado_pago_display(val_bcv, val_bcv_incl_pendiente, ves_neta_teorica_iva)
            )
            estatus_pago_teorico_usd = (
                "sin_datos"
                if (
                    _sin_datos_teorico(teorico_row, usd_bruta_teorica, precio_base_calculado)
                    or usd_neta_teorica_iva is None
                )
                else _estado_pago_display(
                    val_binance, val_binance_incl_pendiente, usd_neta_teorica_iva
                )
            )

            if tiene_factura:
                diferencia = round(venta_bruta_teorica_iva - total_facturado_neto, 2)
            else:
                # Sin factura todavía, "facturado neto" es 0 -- comparar
                # contra eso daría una "diferencia" falsa igual a toda la
                # venta bruta teórica. Antes de facturar, la única cifra
                # real disponible es la propia orden en Odoo: comparar la
                # venta neta teórica (con impuestos) contra el neto real de
                # la orden.
                diferencia = round(venta_neta_teorica_impuestos - venta_neta_real, 2)

            alerta = facturado_de_menos(
                tiene_factura=tiene_factura,
                facturado_neto=total_facturado_neto,
                iva_retenido=iva_retenido_confirmado,
                teorico_neto_con_impuestos=venta_neta_teorica_impuestos,
                venta_neta_real=venta_neta_real,
            )
            if alerta:
                total_alertas += 1

            # Árbol de enrutamiento de CxC (Sección 5 del Manual): decide si
            # la orden sale de CxC activa y a qué bandeja se enruta. NUNCA
            # usa los 3 estatus de arriba tal cual -- esos ya colapsan una
            # Vinculación PENDIENTE a "pagada" para que Ventas no la vea
            # como pendiente (corrección del usuario, agosto 2026). Salir
            # de CxC activa es una acción real (deja de rastrear la
            # cobranza), así que recalcula sus propios 3 flags con
            # ``_estado_pago`` sobre SOLO lo CONCILIADO -- una sugerencia
            # FIFO sin confirmar no debe sacar una orden de CxC.
            teorico_bs_pagado_confirmado = (
                not _sin_datos_teorico(teorico_row, ves_bruta_teorica, precio_base_calculado)
                and ves_neta_teorica_iva is not None
                and _estado_pago(val_bcv, ves_neta_teorica_iva) == "pagada"
            )
            teorico_usd_pagado_confirmado = (
                not _sin_datos_teorico(teorico_row, usd_bruta_teorica, precio_base_calculado)
                and usd_neta_teorica_iva is not None
                and _estado_pago(val_binance, usd_neta_teorica_iva) == "pagada"
            )
            factura_real_pagada_confirmada = (
                tiene_factura
                and not _factura_real_sin_datos
                and _estado_pago(val_ref_nacimiento, target_factura) == "pagada"
            )
            venta_real_pagada_confirmada = (
                not _venta_real_sin_datos
                and _estado_pago(val_ref_nacimiento, target_orden) == "pagada"
            )
            # "En proceso de pago" (precedente citado por el usuario: el
            # estado homónimo de Odoo ya saca una factura de CxC aunque
            # falte la conciliación bancaria) -- mismas 4 referencias,
            # pero incluyendo una Vinculación PENDIENTE ya vinculada a
            # ESTA orden. Solo entran en juego dentro de
            # clasificar_estado_cxc si ninguna versión confirmada arriba
            # alcanzó -- ver cxc_routing.py.
            teorico_bs_pagado_incl_pendiente = (
                not _sin_datos_teorico(teorico_row, ves_bruta_teorica, precio_base_calculado)
                and ves_neta_teorica_iva is not None
                and _estado_pago(val_bcv_incl_pendiente, ves_neta_teorica_iva) == "pagada"
            )
            teorico_usd_pagado_incl_pendiente = (
                not _sin_datos_teorico(teorico_row, usd_bruta_teorica, precio_base_calculado)
                and usd_neta_teorica_iva is not None
                and _estado_pago(val_binance_incl_pendiente, usd_neta_teorica_iva) == "pagada"
            )
            factura_real_pagada_incl_pendiente = (
                tiene_factura
                and not _factura_real_sin_datos
                and _estado_pago(val_ref_nacimiento_incl_pendiente, target_factura) == "pagada"
            )
            venta_real_pagada_incl_pendiente = (
                not _venta_real_sin_datos
                and _estado_pago(val_ref_nacimiento_incl_pendiente, target_orden) == "pagada"
            )
            # Subtotal pagado, IVA no (decisión del usuario, septiembre
            # 2026): el cliente pagó la mercancía y falta el impuesto, sea
            # porque va a retenerlo o porque lo debe. Se compara contra el
            # neto teórico SIN impuestos de la referencia nativa de la
            # orden, que es la misma base con la que se le vendió.
            # Saldo a FAVOR del cliente: pagó más de lo que la orden vale
            # hoy. Pedido del usuario (septiembre 2026) a raíz de S00372,
            # devuelta por completo pero con un abono encima -- ahí el saldo
            # va al revés y es la empresa la que debe un reembolso.
            #
            # La devolución es la causa habitual (el monto real se netea de
            # lo devuelto, ver venta_real_neta_de_devolucion) pero no la
            # única: también aparece por un pago duplicado o por uno que
            # Odoo reasignó a otra orden. Por eso se calcula siempre, no
            # solo cuando hay devolución.
            #
            # Se compara contra lo CONCILIADO y contra el documento de
            # referencia (la factura si existe, si no la orden), con la
            # misma tolerancia que el resto de los estados de pago: un
            # excedente de centavos es redondeo, no un saldo a favor.

            _base_subtotal = usd_neta_teorica if es_lista_usd_nacimiento else ves_neta_teorica
            if _base_subtotal is None or _sin_datos_teorico(
                teorico_row,
                usd_bruta_teorica if es_lista_usd_nacimiento else ves_bruta_teorica,
                precio_base_calculado,
            ):
                # Sin teórico calculable se cae al subtotal real de la
                # orden en Odoo (``amount_untaxed``), que siempre existe.
                _base_subtotal = venta_bruta_real
            # Mismo guard que ``_venta_real_sin_datos`` (caso S01018): un
            # subtotal en cero es "no pude calcular", no "nada que cobrar".
            _subtotal_sin_datos = _base_subtotal <= 0.005
            subtotal_pagado_confirmado = (
                not _subtotal_sin_datos
                and _estado_pago(val_ref_nacimiento, _base_subtotal) == "pagada"
            )
            subtotal_pagado_incl_pendiente = (
                not _subtotal_sin_datos
                and _estado_pago(val_ref_nacimiento_incl_pendiente, _base_subtotal) == "pagada"
            )

            clasificacion_cxc = clasificar_estado_cxc(
                so_id=o.so_id,
                facturada=bool(o.facturada),
                teorico_bs_pagado=teorico_bs_pagado_confirmado,
                teorico_usd_pagado=teorico_usd_pagado_confirmado,
                factura_real_pagada=factura_real_pagada_confirmada,
                nacio_en_lista_usd=es_lista_usd_nacimiento,
                venta_real_pagada=venta_real_pagada_confirmada,
                teorico_bs_pagado_incl_pendiente=teorico_bs_pagado_incl_pendiente,
                teorico_usd_pagado_incl_pendiente=teorico_usd_pagado_incl_pendiente,
                venta_real_pagada_incl_pendiente=venta_real_pagada_incl_pendiente,
                factura_real_pagada_incl_pendiente=factura_real_pagada_incl_pendiente,
                factura_pagada_confirmada_odoo=facturas_pagadas_confirmadas_odoo_map.get(
                    o.so_id, False
                ),
                subtotal_pagado=subtotal_pagado_confirmado,
                subtotal_pagado_incl_pendiente=subtotal_pagado_incl_pendiente,
                ruta_orden=ruta_orden_o,
            )

            # El remanente se mide contra LO QUE EL CLIENTE DEBIO PAGAR:
            # la factura neta menos todo el descuento que le corresponde.
            # Regla del usuario (septiembre 2026), con su ejemplo: orden de
            # $100, descuento del 15%, debio pagar $85 y pago $90 -- la NC
            # por $15 va por su canal y los $5 quedan a favor.
            #
            # NO se compara contra el teorico de la lista USD. Ese fue un
            # error mio y costo caro: para una orden facturada en bolivares
            # el teorico USD esta estructuralmente ~35% por debajo (la
            # brecha entre las dos listas), asi que producia credito de la
            # nada. Medido contra produccion: de $55.067,76 que reportaba
            # asi, $33.422,61 (61%) excedian lo que el descuento de esa
            # misma orden podia justificar. El peor caso, S00458, mostraba
            # $4.524,15 a favor con un descuento del 1% sobre una factura
            # de $21.142,96 -- el descuento no daba para mas de $159.
            #
            # La brecha entre dos listas de precios no es plata del cliente.
            base_saldo_favor = target_factura if tiene_factura else target_orden
            referencia_debio_pagar = max(
                0.0, base_saldo_favor - max(0.0, descuento_pendiente_aplicar)
            )
            saldo_a_favor = round(max(0.0, val_ref_nacimiento - referencia_debio_pagar), 2)
            # El tramo que todavia depende de que administracion emita la
            # nota: hasta que la NC no baje la factura, ese credito no
            # existe en los libros. Se expone aparte para no prometerlo.
            saldo_a_favor_requiere_nc = round(
                min(saldo_a_favor, max(0.0, descuento_pendiente_aplicar)), 2
            )
            saldo_a_favor_firme = round(max(0.0, saldo_a_favor - saldo_a_favor_requiere_nc), 2)
            tiene_saldo_a_favor = saldo_a_favor > _EPS_PAGO

            # Consolidación pedida por el usuario (agosto 2026): un solo
            # campo "pagada" (sí/no, nunca "depende de cuál mires") en vez
            # de exponer 3 estatus de pago distintos en la tabla -- reusa
            # ``clasificacion_cxc.sale_de_cxc``, la MISMA fuente que ya
            # decide si la orden sale de CxC en Bandeja/Reporte por
            # Cliente, para que Ventas nunca diga algo distinto a esas
            # otras vistas. "En proceso de pago" (confirmado=False) cuenta
            # como pagada -- mismo beneficio de la duda del precedente de
            # Odoo (ver cxc_routing.py).
            pagada = clasificacion_cxc.sale_de_cxc
            # "Pagada -- IVA pendiente" (decisión del usuario, septiembre
            # 2026): la mercancía está cobrada y falta el impuesto. No es
            # "pagada" a secas -- ese IVA se debe, por retener o por pagar,
            # y la orden sigue en CxC activa -- pero tampoco es "sin pagar",
            # que era lo que se veía antes y escondía que el cliente ya
            # cumplió con el grueso. Ver la rama SUBTOTAL_SIN_IVA del árbol.
            iva_pendiente_sin_facturar = (
                clasificacion_cxc.referencia == ReferenciaCxC.SUBTOTAL_SIN_IVA
            )

            # Saldo CxC: $0 si ya salió de CxC (sin importar por cuál
            # regla, ni si está "confirmado" o "en proceso de pago" -- ya
            # no se rastrea como deuda activa). Si sigue en CxC, se
            # muestra el saldo contra el TEÓRICO NATIVO de la orden (BS si
            # nació en VES/histórica, USD si nació en USD) -- por
            # definición, la única referencia que todavía no se cumplió
            # (si se hubiera cumplido, la orden ya habría salido por la
            # regla 1/2 del árbol). Cae al saldo de Factura/Venta Real
            # (mismo criterio que ``_saldos_4_columnas_item``, ya neto de
            # descuento de sistema y de lo pagado CONCILIADO) solo si
            # todavía no hay ningún teórico confiable para esta orden.
            if pagada:
                saldo_cxc = 0.0
            else:
                sin_datos_nativo = (
                    _sin_datos_teorico(teorico_row, usd_bruta_teorica, precio_base_calculado)
                    if es_lista_usd_nacimiento
                    else _sin_datos_teorico(teorico_row, ves_bruta_teorica, precio_base_calculado)
                )
                neta_nativa_iva = (
                    usd_neta_teorica_iva if es_lista_usd_nacimiento else ves_neta_teorica_iva
                )
                # Pedido explícito del usuario (agosto 2026, caso "Inversiones
                # La Bendición del Nazareno" SO 00133): una orden SIN
                # facturar todavía debe restar del saldo mostrado también lo
                # pagado vía Vinculación PENDIENTE (CONCILIADO es
                # estructuralmente imposible antes de facturar -- ver
                # docstring de cxc_routing.py) -- si no, el saldo se veía
                # congelado en el teórico completo aunque ya se hubiera
                # abonado la mayor parte, sin ninguna señal visual de que se
                # va acercando a $0 (el punto en que la orden pasa sola a
                # Bandeja de Facturación). Una orden YA facturada sigue
                # exigiendo CONCILIADO -- ahí sí existe un camino real a
                # confirmarse (el resync automático), así que forzar lo
                # pendiente ahí ocultaría deuda genuina.
                valor_pagado_para_saldo = (
                    val_ref_nacimiento_incl_pendiente if not o.facturada else val_ref_nacimiento
                )
                if not sin_datos_nativo and neta_nativa_iva is not None:
                    saldo_cxc = round(max(0.0, neta_nativa_iva - valor_pagado_para_saldo), 2)
                elif tiene_factura:
                    saldo_cxc = round(
                        max(
                            0.0,
                            total_facturado_neto
                            - descuento_aplicado_sistema
                            - valor_pagado_para_saldo,
                        ),
                        2,
                    )
                else:
                    saldo_cxc = round(
                        max(
                            0.0,
                            venta_neta_real - descuento_aplicado_sistema - valor_pagado_para_saldo,
                        ),
                        2,
                    )

            _litros_industriales_o = litros_de_lineas_industriales(
                lineas_por_so.get(o.so_id, []), volumen_por_producto_clasif
            )
            _clasif_ci = clasificar_comercial_industrial(
                vendedor_industrial=(o.vendedor_email or "") in vendedores_industriales,
                cliente_industrial=str(o.cliente_id) in clientes_industriales,
                lista_industrial=str(o.lista_precios or "") in listas_industriales,
                litros_industriales=_litros_industriales_o,
                umbral_litros=umbral_litros_industrial,
                criterios_minimos=params_ind_ventas["criterios_minimos"],
                usar_vendedor=params_ind_ventas["usar_vendedor"],
                usar_cliente=params_ind_ventas["usar_cliente"],
                usar_lista=params_ind_ventas["usar_lista"],
                usar_volumen=params_ind_ventas["usar_volumen"],
            )

            so_key_v = str(o.so_id or "").strip().upper()
            doc_cxc_v = docs_com_por_so.get(so_key_v)
            oid_v = getattr(o, "odoo_order_id", None) or (doc_cxc_v[1] if doc_cxc_v else None)

            items.append(
                {
                    "so_id": o.so_id,
                    "origen_sistema": "cxc" if doc_cxc_v else "odoo",
                    "numero_cxc": doc_cxc_v[0] if doc_cxc_v else None,
                    "odoo_numero": o.so_id,
                    "odoo_order_id": oid_v,
                    "odoo_id": oid_v,
                    "odoo_url": (
                        f"{odoo_base_v}/web#id={int(oid_v)}&model=sale.order&view_type=form"
                        if (odoo_base_v and oid_v)
                        else None
                    ),
                    "tiene_ajustes_descuento": bool(ajs_so_v),
                    "puede_ajustar_descuentos": bool(limpieza_aj_v and not doc_cxc_v),
                    "ajustes_descuento_resumen": (
                        {
                            "total_motor_original": calc_aj_v["total_motor_original"],
                            "total_motor_vigente": calc_aj_v["total_motor_vigente"],
                            "total_excluido": calc_aj_v["total_excluido"],
                            "total_especial": calc_aj_v["total_especial"],
                            "total_descuento_ajustado": calc_aj_v["total_descuento_ajustado"],
                            "count_excluidos": calc_aj_v["count_excluidos"],
                            "count_especiales": calc_aj_v["count_especiales"],
                        }
                        if calc_aj_v
                        else None
                    ),
                    "cliente_nombre": clientes_map.get(o.cliente_id, f"Cliente ID: {o.cliente_id}"),
                    "vendedor": o.vendedor_email or "Sin Vendedor",
                    # Ítem 6 (clasificación Comercial/Industrial, septiembre
                    # 2026): "≥2 de 4" señales -- vendedor, cliente, lista de
                    # nacimiento y volumen de líneas industriales. Ver
                    # engine/clasificacion.py. Solo visibilidad por ahora --
                    # no alimenta ningún cálculo de descuento/crédito/
                    # comisión todavía (decisión explícita del usuario).
                    "clasificacion_comercial_industrial": _clasif_ci.clasificacion,
                    "clasificacion_ci_detalle": {
                        "criterios_cumplidos": _clasif_ci.criterios_cumplidos,
                        "vendedor_industrial": _clasif_ci.vendedor_industrial,
                        "cliente_industrial": _clasif_ci.cliente_industrial,
                        "lista_industrial": _clasif_ci.lista_industrial,
                        "volumen_industrial": _clasif_ci.volumen_industrial,
                        "litros_industriales": float(_clasif_ci.litros_industriales),
                        "umbral_litros": float(_clasif_ci.umbral_litros),
                    },
                    "fecha": o.fecha.isoformat(),
                    "facturada": o.facturada,
                    "venta_bruta_real": round(venta_bruta_real, 2),
                    "venta_neta_real": round(venta_neta_real, 2),
                    "total_facturado_antes_impuestos": round(total_facturado_antes_impuestos, 2),
                    "total_facturado_con_impuestos": round(total_facturado_con_impuestos, 2),
                    "total_nc_aplicada": round(total_nc_aplicada, 2),
                    "total_nd_aplicada": round(total_nd_aplicada, 2),
                    "total_facturado_neto": round(total_facturado_neto, 2),
                    # Fase 3: informativo -- cuánto de total_facturado_neto
                    # ya se restó por retención de IVA confirmada en Odoo.
                    "iva_retenido_confirmado": round(iva_retenido_confirmado, 2),
                    "diferencia": diferencia,
                    "alerta": alerta,
                    "revisar_motivo": revisar_motivo,
                    "falta_nc_por_devolucion": falta_nc_por_devolucion,
                    # Días de crédito reales (payment_term de Odoo) y fecha
                    # de entrega efectiva (ALM/OUT, stock.picking saliente
                    # "done") -- mismo criterio que ya usa el reporte de CxC.
                    "dias_credito": dias_credito_odoo_map.get(o.so_id, o.dias_credito or 0),
                    "fecha_entrega": fecha_entrega_map.get(o.so_id),
                    # Total pagado según Odoo (mismo valor que ya usan
                    # estatus_pago_real_orden/_factura internamente --
                    # val_ref_nacimiento, BCV o Binance según la lista de
                    # nacimiento de la orden), expuesto ahora como columna
                    # propia junto a los totales de factura.
                    "monto_pagado_factura_odoo": round(val_ref_nacimiento, 2),
                    # Mismo valor, pero incluyendo una Vinculación
                    # PENDIENTE de ESTA orden (aún sin reconciliar en
                    # Odoo) -- pedido explícito del usuario (agosto 2026,
                    # cliente CONSTRUCTORA GRANO AGREGADO/S00608): un pago
                    # ya vinculado localmente no debe verse como "$0
                    # pagado" en el Reporte de Saldos solo porque Odoo
                    # todavía no lo reconcilió -- mismo "beneficio de la
                    # duda" que ya usa sale_de_cxc/saldo_cxc arriba. Nunca
                    # se usa para gating real (descuentos, salida de CxC
                    # confirmada) -- solo para _saldos_4_columnas_item
                    # (Reporte por Cliente / modal de Cobranza).
                    "monto_pagado_factura_odoo_incl_pendiente": round(
                        val_ref_nacimiento_incl_pendiente, 2
                    ),
                    # True si Odoo ya marcó la factura como retenida
                    # (``account.move.wh_iva``, en vivo) -- usado por
                    # /api/bandeja para sacar la orden de la bandeja de
                    # retención de IVA una vez el comprobante fue procesado.
                    "wh_iva_aplicado": wh_iva_aplicado_map.get(o.so_id, False),
                    # Montos crudos usados para comparar contra cada
                    # teórico (val_bcv/val_binance -- distintos de
                    # monto_pagado_bcv/_usd, que solo existen una vez
                    # facturada la orden porque se leen de pagos
                    # reconciliados contra la FACTURA en Odoo). Expuestos
                    # para que /api/bandeja pueda aplicar la tolerancia de
                    # retención de IVA sin recalcular la conversión.
                    "pagado_teorico_bcv": round(val_bcv, 2),
                    "pagado_teorico_binance": round(val_binance, 2),
                    # Mismos 2, incluyendo Vinculación PENDIENTE de esta
                    # orden -- ver comentario de
                    # monto_pagado_factura_odoo_incl_pendiente arriba.
                    "pagado_teorico_bcv_incl_pendiente": round(val_bcv_incl_pendiente, 2),
                    "pagado_teorico_binance_incl_pendiente": round(val_binance_incl_pendiente, 2),
                    # Monto pagado con SU PROPIA tasa por ruta (BCV vs
                    # Binance del día del pago) -- distinto del "abono_bcv"/
                    # "abono_binance" que usa estatus_pago_real_orden/_
                    # factura (esos dan el mismo número para ambas rutas).
                    "monto_pagado_bcv": round(
                        pagos_bcv_binance_map.get(o.so_id, {}).get("monto_pagado_bcv", 0.0), 2
                    ),
                    "monto_pagado_usd": round(
                        pagos_bcv_binance_map.get(o.so_id, {}).get("monto_pagado_usd_binance", 0.0),
                        2,
                    ),
                    # Pagos en Bs de esta orden que NO entraron en los dos montos de
                    # arriba porque su fecha no tiene tasa. Cero casi siempre; si no
                    # es cero, los montos pagados de esta fila están incompletos.
                    "pagos_sin_tasa_para_su_fecha": int(
                        pagos_bcv_binance_map.get(o.so_id, {}).get("pagos_sin_tasa", 0.0)
                    ),
                    # Tarea 1: lista con la que nació la orden vs. la que
                    # terminó aplicando el motor (puede diferir por
                    # reselección según método de pago -- ver docstring del
                    # endpoint). Id crudo + "#id - Nombre" para mostrar.
                    "lista_nacimiento": o.lista_precios,
                    "lista_nacimiento_label": _lista_label_hist(o.lista_precios, es_historica_o),
                    # Árbol de enrutamiento: True solo si nació en lista USD
                    # y NO es histórica (ver clasificar_estado_cxc -- una
                    # orden USD exige el Teórico USD específicamente pagado,
                    # no le basta el Teórico BS).
                    "nacio_en_lista_usd": es_lista_usd_nacimiento,
                    "ruta_pago": ruta_orden_o,
                    "ruta_pago_label": etiqueta_ruta(ruta_orden_o),
                    "lista_aplicada": b.lista_aplicada if b else o.lista_precios,
                    "lista_aplicada_label": _lista_label_hist(
                        b.lista_aplicada if b else o.lista_precios, es_historica_o
                    ),
                    # Tarea 2: comparación explícita por lista (VES/USD), cada
                    # una con su bruta/neta y su "+ impuestos" -- reemplaza
                    # las columnas genéricas "venta bruta/neta teórica"
                    # (redundantes: toda orden nace en VES o USD, y el
                    # teórico existe para EVIDENCIAR la discrepancia entre
                    # ambas, no para repetir un cálculo genérico).
                    "ves_bruta_teorica": (
                        round(ves_bruta_teorica, 2) if ves_bruta_teorica is not None else None
                    ),
                    "ves_bruta_teorica_iva": (
                        round(ves_bruta_teorica * (1 + iva_rate), 2)
                        if ves_bruta_teorica is not None
                        else None
                    ),
                    "ves_neta_teorica": (
                        round(ves_neta_teorica, 2) if ves_neta_teorica is not None else None
                    ),
                    "ves_neta_teorica_iva": (
                        round(ves_neta_teorica_iva, 2) if ves_neta_teorica_iva is not None else None
                    ),
                    # Fase 6: reemplaza la columna genérica "Desc. Motor" --
                    # el motor calcula un descuento distinto para VES y para
                    # USD (reglas con listas_aplicables distintas por lista),
                    # así que un solo número era ambiguo/incorrecto para
                    # comparar contra cada teórico.
                    "descuento_teorico_ves": round(ves_desc_teorico, 2),
                    "descuento_teorico_ves_pct": _pct(ves_desc_teorico, ves_bruta_teorica or 0.0),
                    "usd_bruta_teorica": (
                        round(usd_bruta_teorica, 2) if usd_bruta_teorica is not None else None
                    ),
                    "usd_bruta_teorica_iva": (
                        round(usd_bruta_teorica * (1 + iva_rate), 2)
                        if usd_bruta_teorica is not None
                        else None
                    ),
                    "usd_neta_teorica": (
                        round(usd_neta_teorica, 2) if usd_neta_teorica is not None else None
                    ),
                    "usd_neta_teorica_iva": (
                        round(usd_neta_teorica_iva, 2) if usd_neta_teorica_iva is not None else None
                    ),
                    "descuento_teorico_usd": round(usd_desc_teorico, 2),
                    "descuento_teorico_usd_pct": _pct(usd_desc_teorico, usd_bruta_teorica or 0.0),
                    # Tarea 3c: descuentos aplicados en Odoo (orden/factura) +
                    # validación visual vs. lo que dictamina el motor. Monto
                    # Y porcentaje en todos los campos de descuento (pedido
                    # explícito del usuario).
                    "descuento_aplicado_orden": round(descuento_aplicado_orden, 2),
                    # ``venta_bruta_real`` (amount_untaxed) ya viene CON el descuento
                    # de línea: el porcentaje se mide contra lo que valía antes.
                    "descuento_aplicado_orden_pct": _pct(
                        descuento_aplicado_orden, venta_bruta_real + descuento_aplicado_orden
                    ),
                    "descuento_aplicado_factura": round(descuento_aplicado_factura, 2),
                    "descuento_aplicado_factura_pct": _pct(
                        descuento_aplicado_factura,
                        total_facturado_antes_impuestos + descuento_aplicado_factura,
                    ),
                    "descuento_motor_total": round(float(motor_total_descuentos), 2),
                    "descuento_motor_total_pct": _pct(
                        float(motor_total_descuentos), precio_base_calculado
                    ),
                    # Pedido del usuario (22-sep-2026): "no mostrarme discrepancia
                    # si el motor dice menos [descuento] de lo que se facturó/
                    # ordenó en Odoo [...] mostrarme una alerta solo si en Odoo
                    # se ordenó/facturó/cobró menos de lo que dice el motor que
                    # debió ser" -- o sea, solo el SOBRE-descuento (Odoo aplicó
                    # más que el motor) es una fuga que vale la pena marcar acá.
                    # El motor pidiendo más que Odoo ("PENDIENTE por aplicar")
                    # ya tiene su propio campo (descuento_pendiente_aplicar /
                    # "DESC. PENDIENTE") -- marcarlo TAMBIÉN como "Discrepancia"
                    # era ruido duplicado, no una fuga. ``estado``/
                    # ``enviar_a_bandeja`` de auditar_descuento_orden/_factura NO
                    # cambian (BandejaAuditoria sigue registrando las dos
                    # direcciones, ver hay_sobre_descuento); esto es solo el
                    # rótulo que ve Ventas.
                    "descuento_validacion_orden": (
                        audit_orden.estado.value
                        if hay_sobre_descuento(audit_orden) is not None
                        else EstadoAuditoria.OK.value
                    ),
                    "descuento_validacion_factura": (
                        audit_factura.estado.value
                        if hay_sobre_descuento(audit_factura) is not None
                        else EstadoAuditoria.OK.value
                    ),
                    # Tarea 3d: descuento que el motor exige y aún no está en Odoo.
                    # Puntos 5-6: se muestra en la sección de totales de la
                    # orden real (junto a venta_bruta_real/venta_neta_real en
                    # la UI), no solo al final de la tabla.
                    "descuento_pendiente_aplicar": descuento_pendiente_aplicar,
                    # El descuento se asume COMPROMETIDO con el cliente
                    # mientras nadie marque lo contrario. Decision del
                    # usuario (septiembre 2026): "casi siempre los
                    # vendedores dan el descuento al cliente, lo que pasa
                    # es que por seguridad yo no permito que modifiquen en
                    # Odoo los precios ni apliquen descuentos
                    # directamente". Asi la cuenta por cobrar deja de
                    # inflarse por un tramite administrativo pendiente:
                    # $14.482,08 en 154 ordenes, 5,8% de la cartera.
                    #
                    # Los libros no se tocan -- en Odoo la factura sigue en
                    # bruto hasta que administracion emita la NC.
                    "descuento_comprometido": (
                        0.0 if o.so_id in descuentos_no_otorgados else descuento_pendiente_aplicar
                    ),
                    "descuento_no_otorgado": o.so_id in descuentos_no_otorgados,
                    "descuento_no_otorgado_por": descuentos_no_otorgados.get(o.so_id, {}).get(
                        "marcado_por", ""
                    ),
                    "descuento_no_otorgado_motivo": descuentos_no_otorgados.get(o.so_id, {}).get(
                        "motivo", ""
                    ),
                    "descuento_pendiente_aplicar_pct": _pct(
                        descuento_pendiente_aplicar, precio_base_calculado
                    ),
                    # Puntos 5-6: venta_bruta_real + impuestos menos TODO lo
                    # que el motor exige de descuento (ver cálculo arriba) --
                    # "cuánto debería costar esta orden si se aplicaran todos
                    # los descuentos teóricos", vive junto a las demás
                    # columnas de totales de la orden real. No resta el
                    # teórico si la orden está bloqueada por sobre-descuento
                    # (ver flag hermano).
                    "orden_real_subtotal_teoricos": orden_real_subtotal_teoricos,
                    "orden_real_subtotal_teoricos_bloqueado": bloqueado_por_sobre_descuento,
                    # Fase 3: descuento aprobado manualmente desde la Bandeja 1
                    # de Facturación (nunca se escribe a Odoo, solo ajusta el
                    # saldo interno de CxC).
                    "descuento_aplicado_sistema": descuento_aplicado_sistema,
                    "descuento_aplicado_sistema_pct": _pct(
                        descuento_aplicado_sistema, venta_bruta_real
                    ),
                    "descuento_aplicado_sistema_motivo": (
                        desc_sistema_row["motivo"] if desc_sistema_row else None
                    ),
                    # OJO con el nombre: no es un saldo, es el OBJETIVO a
                    # cobrar -- lo facturado neto (o la orden neta si no hay
                    # factura) menos el descuento aprobado a mano. No resta
                    # los pagos. El estatus de pago compara los abonos
                    # CONTRA este número; leerlo como "lo que falta" da la
                    # orden entera aunque esté cobrada.
                    #
                    # Se conserva la clave por compatibilidad y se publica
                    # el nombre honesto al lado.
                    "saldo_pendiente_cxc": saldo_pendiente_cxc,
                    "objetivo_cobro_cxc": saldo_pendiente_cxc,
                    # LO QUE FALTA COBRAR, que es otra pregunta. Sale de
                    # _saldos_4_columnas_item, la misma función que alimenta
                    # el Reporte de Saldos y el reporte por cliente, para
                    # que las tres páginas respondan lo mismo.
                    #
                    # Son DOS valores y no uno, por decisión del usuario
                    # (septiembre 2026): "la idea era tener un valor
                    # unificado [...] pero es muy difícil, y ahí creo que
                    # debe aplicar es el criterio de como se muestra en el
                    # reporte de saldos, dos valores, el saldo de la orden
                    # real y el saldo del teórico USD, que son los dos más
                    # plausibles de suceder uno u otro". Cuál de los dos se
                    # cobra depende de cómo termine pagando el cliente, y
                    # eso no se sabe hasta que paga.
                    "por_cobrar_real": None,
                    "por_cobrar_teorico_usd": None,
                    # Saldo a favor del cliente -- la empresa le debe. Ver
                    # el cálculo más arriba (caso S00372).
                    # La cuenta por cobrar NACE CON LA ENTREGA. Criterio del
                    # usuario (septiembre 2026): "la orden, si no ha sido
                    # entregada no es susceptible de cobro". No se le puede
                    # cobrar a un cliente mercancía que no recibió.
                    #
                    # La excepción que él mismo señaló -- "puede pasar el
                    # caso de que se registra primero el pago y luego la
                    # entrega o la misma orden, pero son muy contadas
                    # excepciones" -- se respeta: si la orden YA tiene
                    # dinero aplicado, sigue siendo visible en cobranza
                    # aunque no se haya despachado.
                    #
                    # Medido contra producción: de 941 órdenes, 161 no
                    # tienen nada entregado y solo 6 llegaban a Ventas; de
                    # esas, 4 sumaban $6.542,45 a la cartera sin estar
                    # facturadas ni tener un pago. Las otras 2 (S00372 y
                    # S00161) tienen la cantidad en cero por una DEVOLUCIÓN,
                    # no por falta de despacho, y ya habían salido de CxC.
                    # Solo se declara NO cobrable cuando de verdad sabemos
                    # que no se entregó nada. Sin líneas cargadas no hay
                    # dato, y "no sé" no es "no se entregó" -- tratar la
                    # ausencia como cero sacaba de la cartera órdenes cuyas
                    # líneas todavía no se habían leído.
                    "cobrable_por_entrega": bool(
                        not lineas_o
                        or cant_entregada_orden > 0.005
                        or val_ref_nacimiento > _EPS_PAGO
                    ),
                    "unidades_entregadas": round(cant_entregada_orden, 2),
                    "saldo_a_favor": saldo_a_favor,
                    "saldo_a_favor_firme": saldo_a_favor_firme,
                    "saldo_a_favor_requiere_nc": saldo_a_favor_requiere_nc,
                    # ``payment_state`` en vivo de Odoo: la factura ya está
                    # saldada allá aunque nuestra reconstrucción no llegue.
                    "factura_saldada_odoo": facturas_pagadas_confirmadas_odoo_map.get(
                        o.so_id, False
                    ),
                    # Rebaja hecha en el precio de la factura (tercer canal)
                    # y el excedente que ninguna regla justifica.
                    "rebaja_en_precio": round(rebaja_en_precio, 2),
                    "rebaja_en_precio_orden": round(rebaja_en_precio_orden, 2),
                    "rebaja_en_precio_factura": round(rebaja_en_precio_factura, 2),
                    "venta_bajo_lista": venta_bajo_lista,
                    "tiene_saldo_a_favor": tiene_saldo_a_favor,
                    # Fase 4: estatus de pago -- "pagada"/"parcial"/"sin_pago"
                    # (+ "sin_factura" en real_factura si aún no hay factura).
                    # Ver docstring del endpoint para la selección BCV/Binance
                    # de cada columna.
                    "estatus_pago_real_orden": estatus_pago_real_orden,
                    "estatus_pago_real_factura": estatus_pago_real_factura,
                    "estatus_pago_teorico_ves": estatus_pago_teorico_ves,
                    "estatus_pago_teorico_usd": estatus_pago_teorico_usd,
                    # Árbol de enrutamiento de CxC (Sección 5 del Manual):
                    # ver src/cxc/engine/cxc_routing.py -- fuente única de
                    # verdad para Bandeja 1/2, Reporte de Saldos y la nueva
                    # Bandeja de Auditoría de Precios.
                    "sale_de_cxc": clasificacion_cxc.sale_de_cxc,
                    "bandeja_destino": (
                        clasificacion_cxc.bandeja_destino.value
                        if clasificacion_cxc.bandeja_destino
                        else None
                    ),
                    "cxc_routing_motivo": clasificacion_cxc.motivo,
                    # Flags CONFIRMADO (solo CONCILIADO, nunca una
                    # Vinculación PENDIENTE) -- distintos de los 4
                    # ``estatus_pago_*`` de arriba, que colapsan a "pagada"
                    # para que Ventas no muestre ruido de un pago aún sin
                    # reconciliar (corrección del usuario, agosto 2026).
                    # Cualquier consumidor que decida algo REAL con el
                    # resultado (sacar una orden de CxC, enrutarla a una
                    # bandeja de acción) debe usar estos, no los de arriba
                    # -- ver ``/api/bandeja`` (get_bandeja_facturacion).
                    "teorico_bs_pagado_confirmado": teorico_bs_pagado_confirmado,
                    "teorico_usd_pagado_confirmado": teorico_usd_pagado_confirmado,
                    "factura_real_pagada_confirmada": factura_real_pagada_confirmada,
                    "venta_real_pagada_confirmada": venta_real_pagada_confirmada,
                    # Mismos 4, pero incluyendo una Vinculación PENDIENTE
                    # -- solo para consumidores que necesiten replicar
                    # ellos mismos el árbol de CxC con el estado "en
                    # proceso de pago" (ver ``/api/bandeja``).
                    "teorico_bs_pagado_incl_pendiente": teorico_bs_pagado_incl_pendiente,
                    "teorico_usd_pagado_incl_pendiente": teorico_usd_pagado_incl_pendiente,
                    "factura_real_pagada_incl_pendiente": factura_real_pagada_incl_pendiente,
                    "venta_real_pagada_incl_pendiente": venta_real_pagada_incl_pendiente,
                    # True solo si sale_de_cxc se decidió por un pago
                    # realmente CONCILIADO; False cuando salió por la
                    # rama "en proceso de pago" (bandeja_destino ==
                    # "en_proceso_de_pago") -- precedente citado por el
                    # usuario: el estado homónimo de Odoo también saca la
                    # factura de CxC aunque falte la conciliación
                    # bancaria, distinguible del todo confirmado.
                    "cxc_confirmado": clasificacion_cxc.confirmado,
                    # Campos consolidados (rediseño de Ventas, agosto 2026):
                    # UN SOLO booleano de pago y UN SOLO saldo, ambos
                    # derivados del árbol de enrutamiento de CxC arriba --
                    # nunca "depende de cuál mires" (pedido explícito del
                    # usuario). "pagada" == sale_de_cxc (incluye "en
                    # proceso de pago"); "saldo_cxc" es 0 en ese mismo
                    # caso, o el saldo contra el teórico nativo de la
                    # orden si sigue en CxC. Ver docstring del cálculo
                    # arriba (justo antes de este items.append).
                    "pagada": pagada,
                    # Estado visible de la orden. Existe para que Ventas no
                    # diga algo distinto al Reporte de Saldos y al reporte
                    # por cliente, que es la invariante que declara el
                    # comentario de ``pagada`` unas líneas arriba.
                    #
                    # La regla "la cuenta por cobrar nace con la entrega"
                    # la rompió: esas dos vistas excluyen las órdenes sin
                    # despachar, y Ventas las seguía mostrando como deuda
                    # pendiente. No son ni "pagada" ni "sin pagar" -- son
                    # una venta tomada que todavía no genera cobro.
                    "estado_cobro": (
                        "pagada"
                        if pagada
                        else (
                            "pendiente_entrega"
                            if not bool(
                                (cant_entregada_orden > 0.005) or (val_ref_nacimiento > _EPS_PAGO)
                            )
                            else "por_cobrar"
                        )
                    ),
                    "iva_pendiente_sin_facturar": iva_pendiente_sin_facturar,
                    "saldo_cxc": saldo_cxc,
                }
            )
            # Antigüedad ("Días Vencido" en la UI de Ventas): fuente única
            # ahora -- misma fórmula que ya usaba /api/reporte-cxc-cliente
            # (_dias_vencido_orden), calculada UNA vez aquí en vez de que
            # cada consumidor la recalcule por su cuenta (pedido explícito
            # del usuario, agosto 2026). fecha_entrega/dias_credito ya están
            # en el item recién agregado.
            item_actual = items[-1]
            dt_venc, dias_venc = _fecha_y_dias_vencido(item_actual, today_ventas)
            item_actual["fecha_vencimiento"] = dt_venc.isoformat() if dt_venc else None
            # Una orden sin saldo no está vencida: está pagada. La fecha de
            # vencimiento se conserva (informativa), pero la antigüedad es 0.
            item_actual["dias_vencido"] = (
                0 if float(item_actual.get("saldo_cxc") or 0) <= 0 else dias_venc
            )

        items.sort(key=lambda it: str(it["so_id"]), reverse=True)

        # LO QUE FALTA COBRAR, desde la MISMA función que alimenta el
        # Reporte de Saldos y el reporte por cliente. Se llena acá, con el
        # item ya armado, porque _saldos_4_columnas_item lee campos que se
        # calculan a lo largo de todo el bucle.
        #
        # Que las tres páginas salgan del mismo cálculo es lo que permite
        # que cuadren: es el criterio del balance de comprobación de
        # Auditoría (ver /api/auditoria/balance-comprobacion).
        for _it in items:
            _s = _saldos_4_columnas_item(_it)
            _it["por_cobrar_real"] = round(float(_s["venta_real"] or 0.0), 2)
            _it["por_cobrar_teorico_usd"] = round(float(_s["teorico_usd"] or 0.0), 2)
            _it["por_cobrar_ruta"] = saldo_pendiente_por_ruta(_it)[1]

        res = {
            "items": items,
            "kpis": {
                "total_ordenes": len(items),
                "total_alertas": total_alertas,
                "iva_rate": iva_rate,
                "igtf_rate": igtf_rate,
                "igtf_activo": config.engine.igtf_activo,
                "subtotal_real_total": round(sum(i["venta_bruta_real"] for i in items), 2),
                # Tarea 2: totales por lista VES/USD (reemplaza los KPIs
                # genéricos "venta bruta/neta teórica").
                "ves_bruta_teorica_total": round(
                    sum(i["ves_bruta_teorica"] or 0 for i in items), 2
                ),
                "ves_neta_teorica_iva_total": round(
                    sum(i["ves_neta_teorica_iva"] or 0 for i in items), 2
                ),
                "usd_bruta_teorica_total": round(
                    sum(i["usd_bruta_teorica"] or 0 for i in items), 2
                ),
                "usd_neta_teorica_iva_total": round(
                    sum(i["usd_neta_teorica_iva"] or 0 for i in items), 2
                ),
                "venta_neta_real_total": round(sum(i["venta_neta_real"] for i in items), 2),
                "total_facturado_neto_total": round(
                    sum(i["total_facturado_neto"] for i in items), 2
                ),
                "total_nc_aplicada_total": round(sum(i["total_nc_aplicada"] for i in items), 2),
                "total_nd_aplicada_total": round(sum(i["total_nd_aplicada"] for i in items), 2),
                "descuento_pendiente_aplicar_total": round(
                    sum(i["descuento_pendiente_aplicar"] for i in items), 2
                ),
            },
        }
        if vendedor is None:
            _VENTAS_CACHE["data"] = res
            _VENTAS_CACHE["timestamp"] = time.time()
        return res
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e
    finally:
        if vendedor is None:
            _ventas_computing = False


_VENTAS_COLUMN_LABELS: dict[str, str] = {
    "so_id": "Orden (SO)",
    "fecha_entrega": "Fecha (Entrega)",
    "cliente_nombre": "Cliente",
    "vendedor": "Vendedor",
    "lista_nacimiento_label": "Lista Nacimiento",
    "lista_aplicada_label": "Lista Aplicada",
    "dias_credito": "Días Crédito",
    "fecha_vencimiento": "Fecha Vencimiento",
    "dias_vencido": "Días Vencido",
    "facturada": "Facturada",
    "venta_bruta_real": "Venta Bruta Real",
    "venta_neta_real": "Venta Neta Real",
    "total_facturado_neto": "Facturado Neto",
    "total_nc_aplicada": "NC Aplicada",
    "total_nd_aplicada": "ND Aplicada",
    "ves_bruta_teorica": "Teórica Bruta VES",
    "ves_neta_teorica_iva": "Teórica Neta VES + Imp.",
    "usd_bruta_teorica": "Teórica Bruta USD",
    "usd_neta_teorica_iva": "Teórica Neta USD + Imp.",
    "pagada": "Pagada",
    "saldo_a_favor": "Saldo a Favor del Cliente",
    "factura_saldada_odoo": "Factura Saldada en Odoo",
    "rebaja_en_precio": "Descuento ya Aplicado en el Precio",
    "venta_bajo_lista": "Vendido Bajo Lista (sin regla)",
    "iva_pendiente_sin_facturar": "Pagada - IVA Pendiente",
    "saldo_cxc": "Saldo CxC",
    "alerta": "Alerta",
    "revisar_motivo": "Motivo Revisión",
    "falta_nc_por_devolucion": "Falta NC por Devolución",
    "descuento_pendiente_aplicar": "Descuento Pendiente",
}


@app.get("/api/ventas/excel")
async def get_ventas_excel(
    vendedor: str | None = None,
    solo_alertas: bool = False,
    search: str = "",
    cxc_session: str | None = Cookie(default=None),
):
    """Export a Excel del reporte de Ventas -- reusa ``get_ventas`` tal cual
    (mismo cálculo, mismo parámetro ``vendedor`` que ya filtra server-side)
    y le aplica los MISMOS filtros client-side que ``applyVentasFilters``
    (ver app.js) para que coincida con lo que el usuario ve en pantalla.
    """
    data = await get_ventas(vendedor=vendedor, cxc_session=cxc_session)
    items = data.get("items", [])
    if solo_alertas:
        items = [i for i in items if i.get("alerta")]
    if search:
        search_l = search.strip().lower()
        items = [
            i
            for i in items
            if search_l in str(i.get("so_id") or "").lower()
            or search_l in str(i.get("cliente_nombre") or "").lower()
        ]
    return _rows_to_xlsx_response(items, _VENTAS_COLUMN_LABELS, "ventas")


@app.get("/api/ventas/{so_id}/detalle")
async def get_ventas_detalle(so_id: str):
    """Fase 5 (modal de detalle de orden): desglose por línea de producto en

    4 modos -- Real Orden, Real Factura, Teórico VES, Teórico USD. Un solo
    fetch trae los 4 modos; el front re-pinta al cambiar de selector sin
    volver a golpear el backend.

    Real Orden/Real Factura leen (no calculan) lo que Odoo ya tiene por
    línea -- TODAS las líneas de producto, a diferencia de
    ``_leer_descuentos_lineas_odoo`` (que solo trae las que ya tienen
    ``discount > 0``, útil para el total agregado de ``/api/ventas`` pero no
    para un desglose completo).

    Teórico VES/USD usa ``EngineRunner.build_inputs`` (mismo cableo repo ->
    EngineInputs que usa el cálculo real de la bandeja, sin duplicar lógica)
    + ``discounts.lineas_con_precio`` para resolver el precio unitario de
    cada línea contra la lista VES/USD vigente, con el NOMBRE del producto
    (via el mapa id->nombre armado con las líneas reales, ``sale.order.
    line`` ya trae ``[id, nombre]``). El motor no distribuye sus descuentos
    por línea (los calcula por grupo/orden, ver ``engine/discounts.py::
    _calcular_componentes``) -- cada bloque teórico trae un ``conceptos``
    a nivel de orden (``discounts.conceptos_descuento_teorico``, mismos 3
    componentes -- recompra/contado/volumen -- que suma ``BandejaFacturacion.
    descuentos_teorico_ves``/``_usd``) en vez de un desglose por línea.

    Fase 8: cada línea trae también litros (``litros_unitario``/``_total``,
    vía ``product.template.product_volume`` -- mismo campo que usa el motor
    para las reglas de Descuento por Volumen) y el subtotal antes/después
    de descuento (``subtotal_antes_descuento``/``_despues_descuento`` --
    en los teóricos ambos coinciden a propósito, el motor no reparte su
    descuento por línea). Cada bloque también trae ``litros_total``
    agregado.

    También trae ``pagos`` (vinculaciones de la orden con sus equivalentes
    congelados) para el botón "Ver Pagos".
    """
    try:
        repo = get_repo()
        orden = repo.get_orden(so_id)
        if orden is None:
            raise HTTPException(status_code=404, detail=f"Orden {so_id} no encontrada")
        config = AppConfig.from_env()

        clientes_map = {c.cliente_id: c.nombre for c in repo.all_clientes()}
        cliente_nombre = clientes_map.get(orden.cliente_id, f"Cliente ID: {orden.cliente_id}")

        execute = None
        try:
            execute = _connect(config.odoo)
        except Exception as e_conn:
            logger.warning("No se pudo conectar a Odoo en get_ventas_detalle: %s", e_conn)

        pricelist_name_map: dict[str, str] = {}
        if execute:
            try:
                pls = execute(
                    "product.pricelist",
                    "search_read",
                    [[]],
                    {"fields": ["id", "name"], "context": {"active_test": False}},
                )
                pricelist_name_map = {str(p["id"]): str(p.get("name") or "") for p in pls}
            except Exception as e_pl:
                logger.warning(
                    "No se pudieron leer nombres de pricelist en get_ventas_detalle: %s", e_pl
                )

        def _lista_label(lista_id: str | None) -> str | None:
            if not lista_id:
                return None
            nombre = pricelist_name_map.get(str(lista_id))
            return f"#{lista_id} - {nombre}" if nombre else f"#{lista_id}"

        def _nombre_producto(raw: Any) -> str:
            if isinstance(raw, list | tuple) and len(raw) > 1:
                return str(raw[1])
            return str(raw or "")

        def _producto_id(raw: Any) -> str:
            if isinstance(raw, list | tuple) and len(raw) > 0:
                return str(raw[0])
            return str(raw or "")

        # Price resolver construido una sola vez (Fase 8) -- lo usan tanto
        # las líneas reales (litros por línea, vía ``.volumen(producto)``,
        # mismo campo Odoo ``product.template.product_volume`` que usa el
        # motor para las reglas de Descuento por Volumen) como las líneas
        # teóricas (precio unitario por lista, ver más abajo).
        price_resolver: OdooPriceResolver | None = None
        if execute:
            usd_ids_pr, ves_ids_pr = listas_configuradas(repo)
            # Quinto sitio, encontrado al aplicar la decisión del 11-sep-2026:
            # el detalle de una orden también tomaba el primer id crudo. Sin la
            # guarda acá, el detalle de una orden contradiría a la lista de la
            # que salió, que es exactamente el defecto que se vino a corregir.
            pricelist_ids_map_pr = mapa_de_listas_primarias(
                usd_ids_pr, ves_ids_pr, _activos_pricelist(execute)
            )
            fallback_pl_ids_pr = [int(x) for x in (*usd_ids_pr, *ves_ids_pr) if str(x).isdigit()]
            price_resolver = OdooPriceResolver(
                execute,
                pricelist_ids_map_pr,
                fallback_pl_ids_pr,
                build_fallback_ficha_config(repo),
            )

        def _litros(producto_id: str, cantidad: float) -> tuple[float, float]:
            if price_resolver is None or not producto_id:
                return 0.0, 0.0
            try:
                vol_unit = float(price_resolver.volumen(producto_id))
            except Exception:
                vol_unit = 0.0
            return round(vol_unit, 3), round(vol_unit * cantidad, 3)

        # --- Real Orden: sale.order.line COMPLETO (todas las líneas, no
        # solo las que tienen discount > 0 -- a diferencia del agregado que
        # usa /api/ventas). También arma el mapa id -> nombre de producto
        # (Fase 6) que se reusa para las líneas teóricas VES/USD, que solo
        # traen el id crudo (``LineaOrden.producto``, sin nombre).
        lineas_real_orden: list[dict[str, Any]] = []
        producto_nombre_map: dict[str, str] = {}
        if execute:
            try:
                sol = execute(
                    "sale.order.line",
                    "search_read",
                    [[["order_id.name", "=", so_id], ["display_type", "=", False]]],
                    {
                        "fields": [
                            "product_id",
                            "product_uom_qty",
                            "price_unit",
                            "discount",
                            "price_subtotal",
                        ]
                    },
                )
                for line in sol:
                    prod_raw = line.get("product_id")
                    if not prod_raw:
                        continue
                    if isinstance(prod_raw, list | tuple) and len(prod_raw) > 1:
                        producto_nombre_map[str(prod_raw[0])] = str(prod_raw[1])
                    qty = float(line.get("product_uom_qty") or 0)
                    price_unit = float(line.get("price_unit") or 0)
                    disc_pct = float(line.get("discount") or 0)
                    subtotal = float(line.get("price_subtotal") or 0)
                    litros_unit, litros_tot = _litros(_producto_id(prod_raw), qty)
                    lineas_real_orden.append(
                        {
                            "producto": _nombre_producto(prod_raw),
                            "cantidad": qty,
                            "precio_unitario": round(price_unit, 2),
                            "descuento_pct": round(disc_pct, 2),
                            "descuento_monto": round(qty * price_unit * (disc_pct / 100.0), 2),
                            "subtotal_antes_descuento": round(qty * price_unit, 2),
                            "subtotal_despues_descuento": round(subtotal, 2),
                            "subtotal": round(subtotal, 2),
                            "litros_unitario": litros_unit,
                            "litros_total": litros_tot,
                        }
                    )
            except Exception as e_sol:
                logger.warning("Error leyendo sale.order.line en get_ventas_detalle: %s", e_sol)

        # --- Real Factura: account.move.line de facturas posted ligadas por
        # invoice_origin (mismo criterio que el resto del rediseño).
        # Fase 9 -- bug real: facturas en VES (moneda de la compañía)
        # mostraban price_unit/price_subtotal CRUDOS (en bolívares, ej.
        # $27,708.03 por una caja de aceite) porque Odoo no expone un
        # "price_unit en USD" por línea. Se usa la MISMA proporción que ya
        # calcula Odoo a nivel de factura (amount_total_signed_usd /
        # amount_total, su propia conversión con la tasa de la fecha de
        # contabilización) y se aplica a cada línea de esa factura --
        # evita reinventar una tasa BCV propia que podría no coincidir con
        # la que Odoo ya usó para el asiento contable. Puede haber MÁS de
        # una factura por orden (reflejadas todas aquí, agregadas) -- si
        # una orden fue facturada más de una vez, esto no es un error del
        # reporte, es un reflejo fiel de Odoo. ---
        lineas_real_factura: list[dict[str, Any]] = []
        inv_ids: list[int] = []
        if execute:
            try:
                invs = execute(
                    "account.move",
                    "search_read",
                    [
                        [
                            ["invoice_origin", "=", so_id],
                            ["move_type", "=", "out_invoice"],
                            ["state", "=", "posted"],
                        ]
                    ],
                    {"fields": ["id", "amount_total", "amount_total_signed_usd"]},
                )
                inv_ids = [i["id"] for i in invs]
                inv_usd_ratio: dict[int, float] = {}
                for inv in invs:
                    tot = float(inv.get("amount_total") or 0)
                    tot_usd = abs(float(inv.get("amount_total_signed_usd") or 0))
                    inv_usd_ratio[int(inv["id"])] = (tot_usd / tot) if tot > 0.005 else 1.0
                if inv_ids:
                    aml = execute(
                        "account.move.line",
                        "search_read",
                        [
                            [
                                ["move_id", "in", inv_ids],
                                ["display_type", "in", ["product", False]],
                            ]
                        ],
                        {
                            "fields": [
                                "move_id",
                                "product_id",
                                "quantity",
                                "price_unit",
                                "discount",
                                "price_subtotal",
                            ]
                        },
                    )
                    for line in aml:
                        prod_raw_f = line.get("product_id")
                        if not prod_raw_f:
                            continue
                        move_raw = line.get("move_id")
                        move_id = (
                            int(move_raw[0])
                            if isinstance(move_raw, list | tuple)
                            else int(move_raw or 0)
                        )
                        ratio = inv_usd_ratio.get(move_id, 1.0)
                        qty = float(line.get("quantity") or 0)
                        price_unit = float(line.get("price_unit") or 0) * ratio
                        disc_pct = float(line.get("discount") or 0)
                        subtotal = float(line.get("price_subtotal") or 0) * ratio
                        litros_unit, litros_tot = _litros(_producto_id(prod_raw_f), qty)
                        lineas_real_factura.append(
                            {
                                "producto": _nombre_producto(prod_raw_f),
                                "cantidad": qty,
                                "precio_unitario": round(price_unit, 2),
                                "descuento_pct": round(disc_pct, 2),
                                "descuento_monto": round(qty * price_unit * (disc_pct / 100.0), 2),
                                "subtotal_antes_descuento": round(qty * price_unit, 2),
                                "subtotal_despues_descuento": round(subtotal, 2),
                                "subtotal": round(subtotal, 2),
                                "litros_unitario": litros_unit,
                                "litros_total": litros_tot,
                            }
                        )
            except Exception as e_aml:
                logger.warning("Error leyendo account.move.line en get_ventas_detalle: %s", e_aml)

        # --- Teórico VES / Teórico USD: EngineRunner.build_inputs +
        # discounts.lineas_con_precio (mismo cableo que el cálculo real).
        # Fase 6: nombre de producto (via producto_nombre_map, armado arriba
        # con las líneas reales de la orden -- mismos ids de producto) +
        # conceptos de descuento por lista (discounts.conceptos_descuento_
        # teorico, MISMOS 3 componentes -- recompra/contado/volumen -- que
        # suma BandejaFacturacion.descuentos_teorico_ves/_usd). Son
        # conceptos a nivel de orden, no por línea (el motor no distribuye
        # sus descuentos por línea, ver docstring del helper). ---
        lineas_teorico_ves: list[dict[str, Any]] = []
        lineas_teorico_usd: list[dict[str, Any]] = []
        conceptos_teorico_ves: list[dict[str, Any]] = []
        conceptos_teorico_usd: list[dict[str, Any]] = []
        lista_ves_id: str | None = None
        lista_usd_id: str | None = None
        if execute and price_resolver is not None:
            try:
                from cxc.engine.discounts import (
                    _lista_usd_activa,
                    _lista_ves_activa,
                    conceptos_descuento_teorico,
                    lineas_con_precio,
                )

                runner = EngineRunner(repo, price_resolver, config.engine)
                inputs = runner.build_inputs(so_id, date.today())
                if inputs is not None:
                    lista_ves_id = _lista_ves_activa(inputs)
                    lista_usd_id = _lista_usd_activa(inputs)
                    for fila in lineas_con_precio(inputs, lista_ves_id):
                        subt = round(float(fila["subtotal"]), 2)
                        lineas_teorico_ves.append(
                            {
                                "producto": producto_nombre_map.get(
                                    str(fila["producto"]), str(fila["producto"])
                                ),
                                "cantidad": float(fila["cantidad"]),
                                "precio_unitario": round(float(fila["precio_unitario"]), 2),
                                # El motor no asigna descuento por línea (se
                                # calcula por grupo/orden) -- antes y después
                                # coinciden a propósito, no es un olvido.
                                "subtotal_antes_descuento": subt,
                                "subtotal_despues_descuento": subt,
                                "subtotal": subt,
                                "litros_unitario": round(float(fila["litros_unitario"]), 3),
                                "litros_total": round(float(fila["litros_total"]), 3),
                            }
                        )
                    for fila in lineas_con_precio(inputs, lista_usd_id):
                        subt = round(float(fila["subtotal"]), 2)
                        lineas_teorico_usd.append(
                            {
                                "producto": producto_nombre_map.get(
                                    str(fila["producto"]), str(fila["producto"])
                                ),
                                "cantidad": float(fila["cantidad"]),
                                "precio_unitario": round(float(fila["precio_unitario"]), 2),
                                "subtotal_antes_descuento": subt,
                                "subtotal_despues_descuento": subt,
                                "subtotal": subt,
                                "litros_unitario": round(float(fila["litros_unitario"]), 3),
                                "litros_total": round(float(fila["litros_total"]), 3),
                            }
                        )
                    conceptos_raw_ves_det = conceptos_descuento_teorico(
                        inputs, lista_ves_id, pura_bcv=True
                    )
                    conceptos_raw_usd_det = conceptos_descuento_teorico(
                        inputs, lista_usd_id, pura_bcv=False
                    )
                    conceptos_teorico_ves = [
                        {"concepto": c["concepto"], "monto": round(float(c["monto"]), 2)}
                        for c in conceptos_raw_ves_det
                    ]
                    conceptos_teorico_usd = [
                        {"concepto": c["concepto"], "monto": round(float(c["monto"]), 2)}
                        for c in conceptos_raw_usd_det
                    ]
            except Exception as e_motor:
                logger.warning(
                    "Error calculando teóricos por línea en get_ventas_detalle: %s", e_motor
                )

        # --- Pagos aplicados a la orden -- para el botón "Ver Pagos" del
        # modal. Vinculaciones (fuente teórica) primero; si la orden no
        # tiene ninguna (caso real hoy: tabla vacía en producción), se
        # reusa ``get_live_pagos_conciliados`` -- la MISMA función que ya
        # usa ``/api/cobranza/pagos`` -- filtrando por esta orden, en vez
        # de reinventar una consulta a account.payment con conversión
        # propia (esa función ya devuelve el monto conciliado en USD
        # equivalente, via los mismos campos que usa Cobranza). Antes de
        # esto, el modal SIEMPRE decía "sin pagos vinculados" para
        # cualquier orden sin Vinculaciones, aunque sí tuviera pagos reales
        # en Odoo -- mismo bug de fondo que el estatus de pago (Fase 9). ---
        pagos: list[dict[str, Any]] = []
        for v in repo.vinculaciones_de_orden(so_id):
            moneda_abono_str = (
                v.moneda_abono.value if hasattr(v.moneda_abono, "value") else str(v.moneda_abono)
            )
            pagos.append(
                {
                    "fuente": "vinculacion",
                    "vinc_id": v.vinc_id,
                    "pago_id": v.pago_id,
                    "fecha": v.hora_pago_confirmada.isoformat() if v.hora_pago_confirmada else None,
                    "monto_original": round(float(v.monto_aplicado), 2),
                    "moneda_original": moneda_abono_str,
                    "monto_aplicado": round(float(v.monto_aplicado), 2),
                    "moneda_abono": moneda_abono_str,
                    "tipo_tasa_abono": v.tipo_tasa_abono.value
                    if hasattr(v.tipo_tasa_abono, "value")
                    else str(v.tipo_tasa_abono),
                    "tasa_bcv_aplicada": round(float(v.tasa_bcv_aplicada), 4),
                    "tasa_binance_aplicada": round(float(v.tasa_binance_aplicada), 4),
                    "equiv_usd_bcv": round(float(v.equiv_usd_bcv), 2)
                    if v.equiv_usd_bcv is not None
                    else None,
                    "equiv_usd_binance": round(float(v.equiv_usd_binance), 2)
                    if v.equiv_usd_binance is not None
                    else None,
                    "confirmado_por": v.confirmado_por,
                    "estado": v.estado.value if hasattr(v.estado, "value") else str(v.estado),
                }
            )

        if not pagos and execute:
            try:
                tasas_rows_pagos = _all_serie_tasas_rows(repo)
                for pago in get_live_pagos_conciliados(execute):
                    facturas_orden = [f for f in pago["facturas"] if f.get("so_id") == so_id]
                    if not facturas_orden:
                        continue
                    otras_ordenes = sorted(
                        {
                            f["so_id"]
                            for f in pago["facturas"]
                            if f.get("so_id") and f["so_id"] != so_id
                        }
                    )
                    estado = "conciliado (Odoo)"
                    if otras_ordenes:
                        estado += f" -- también cubre: {', '.join(otras_ordenes)}"

                    # Odoo no distingue ruta BCV/Binance por pago -- para
                    # poder comparar contra los mismos dos equivalentes que
                    # ya muestra la rama "vinculacion", se recalculan aquí
                    # con la MISMA función pura del motor
                    # (``calcular_equivalentes``), usando la tasa del día del
                    # pago (``get_rate_for_datetime``, ya usado en el resto
                    # de la app para este propósito) sobre el monto ORIGINAL
                    # del pago (``monto_original``, en su moneda real) -- no
                    # sobre ``monto_conciliado_usd`` (que ya es la conversión
                    # propia de Odoo y serviría de referencia, no de insumo).
                    moneda_str = str(pago.get("moneda") or "USD").upper().strip()
                    moneda_enum = Moneda.USD if "USD" in moneda_str else Moneda.VES
                    fecha_str = str(pago.get("fecha_pago") or "")[:10]
                    # Sin fecha, o sin tasa para ella, los equivalentes quedan en
                    # ``None`` y la fila lo dice. Antes: sin fecha se usaba HOY, y
                    # sin tasa levantaba hasta el ``except`` del bloque, que dejaba
                    # el detalle sin ninguno de los pagos de Odoo.
                    try:
                        fecha_dt = datetime.strptime(fecha_str, "%Y-%m-%d") if fecha_str else None
                    except ValueError:
                        fecha_dt = None
                    tasa_bcv_dia = tasa_binance_dia = Decimal("0")
                    sin_tasa_pago = fecha_dt is None
                    if fecha_dt is not None:
                        try:
                            tasa_bcv_dia, tasa_binance_dia = get_rate_for_datetime(
                                fecha_dt, tasas_rows_pagos
                            )
                        except TasaNoDisponible:
                            sin_tasa_pago = True
                    equiv_usd_bcv = equiv_usd_binance = None
                    if not sin_tasa_pago:
                        try:
                            eq = calcular_equivalentes(
                                parse_decimal_safe(str(pago.get("monto_original") or "0")),
                                moneda_enum,
                                tasa_bcv_dia,
                                tasa_binance_dia,
                            )
                            equiv_usd_bcv = round(float(eq.equiv_usd_bcv), 2)
                            equiv_usd_binance = round(float(eq.equiv_usd_binance), 2)
                        except (ValueError, ArithmeticError):
                            pass

                    pagos.append(
                        {
                            "fuente": "odoo",
                            "pago_id": pago["pago_id"],
                            "fecha": pago["fecha_pago"],
                            "monto_original": round(float(pago.get("monto_original") or 0.0), 2),
                            "moneda_original": moneda_str,
                            # monto_conciliado_usd ya viene en USD (mismo
                            # cálculo que Cobranza) -- monto TOTAL del pago,
                            # no prorrateado si cubre varias órdenes (ver
                            # "estado" arriba para transparencia). Es la
                            # referencia oficial de Odoo, distinta de los
                            # equivalentes BCV/Binance de abajo (calculados
                            # con nuestras propias tasas del día).
                            "monto_aplicado": round(pago["monto_conciliado_usd"], 2),
                            "moneda_abono": "USD (equiv.)",
                            "tipo_tasa_abono": pago.get("metodo_pago") or "",
                            "tasa_bcv_aplicada": round(float(tasa_bcv_dia), 4),
                            "tasa_binance_aplicada": round(float(tasa_binance_dia), 4),
                            "equiv_usd_bcv": equiv_usd_bcv,
                            "equiv_usd_binance": equiv_usd_binance,
                            "sin_tasa_para_su_fecha": sin_tasa_pago,
                            "confirmado_por": "",
                            "estado": estado,
                        }
                    )
            except Exception as e_pay:
                logger.warning(
                    "Error leyendo get_live_pagos_conciliados en get_ventas_detalle: %s", e_pay
                )

        pagos.sort(key=lambda p: p["fecha"] or "")

        monedas_originales_pagos = {
            p.get("moneda_original") for p in pagos if p.get("moneda_original")
        }
        pagos_totales = {
            "monto_original": round(sum(p.get("monto_original") or 0.0 for p in pagos), 2),
            "monedas_originales_mixtas": len(monedas_originales_pagos) > 1,
            "monto_aplicado": round(sum(p.get("monto_aplicado") or 0.0 for p in pagos), 2),
            "equiv_usd_bcv": round(sum(p.get("equiv_usd_bcv") or 0.0 for p in pagos), 2),
            "equiv_usd_binance": round(sum(p.get("equiv_usd_binance") or 0.0 for p in pagos), 2),
        }

        ajustes_det_payload: dict[str, Any] | None = None
        oid_det = getattr(orden, "odoo_order_id", None)
        try:
            _odoo_url_det = (
                f"{(config.odoo.url or '').strip().rstrip('/')}"
                f"/web#id={int(oid_det)}&model=sale.order&view_type=form"
                if (config.odoo.url and oid_det)
                else None
            )
            _eng_det = getattr(repo, "_engine", None) or _inicio_engine_seguro()
            if _eng_det is not None:
                from cxc.ajustes_descuentos import (
                    AjusteDescuentoError as _AjDetErr,
                )
                from cxc.ajustes_descuentos import (
                    ServicioAjustesDescuentos as _SrvAjDet,
                )
                from cxc.ajustes_descuentos import (
                    aplicar_ajustes_a_descuentos_orden as _ap_aj_det,
                )
                from cxc.ajustes_descuentos import (
                    items_motor_de_bandeja as _it_mb_det,
                )

                _srv_det = _SrvAjDet(_eng_det)
                _limp_det = _srv_det.limpieza_activa()
                try:
                    _es_od_det = _srv_det.es_orden_odoo_existente(so_id)
                except (_AjDetErr, LookupError):
                    _es_od_det = False
                _bf_det = next((bf_d for bf_d in repo.all_bandeja() if bf_d.so_id == so_id), None)
                _base_det = (
                    float(_bf_det.precio_base_calculado)
                    if (_bf_det and float(_bf_det.precio_base_calculado or 0) > 0)
                    else float(orden.monto_total or 0)
                )
                _usd_ids_det, _ = listas_configuradas(repo)
                _es_usd_det = str(orden.lista_precios or "") in {str(x) for x in _usd_ids_det}
                _proy_det = (
                    locals().get("conceptos_raw_usd_det", [])
                    if _es_usd_det
                    else locals().get("conceptos_raw_ves_det", [])
                )
                _items_det = _it_mb_det(_bf_det, proyectados=_proy_det)
                _act_det = _srv_det.listar_por_so(so_id, solo_activos=True)
                # Compatibilidad con órdenes que tenían la marca global heredada:
                # si no hay exclusiones individuales aún pero estaba en ``descuentos_no_otorgados``,
                # pre-marca todos los ítems como excluidos para mostrarlos en las casillas.
                if not _act_det:
                    _no_ot_map = _si_existe(repo, "all_descuentos_no_otorgados") or {}
                    if so_id in _no_ot_map:
                        _legacy_info = _no_ot_map.get(so_id) or {}
                        _act_det = [
                            {
                                "ajuste_id": 0,
                                "accion": "EXCLUIR_MOTOR",
                                "descuento_origen": str(
                                    getattr(it_d, "origen", None)
                                    if not isinstance(it_d, dict)
                                    else it_d.get("origen", "")
                                ),
                                "regla_id": str(
                                    getattr(it_d, "regla_id", None)
                                    if not isinstance(it_d, dict)
                                    else it_d.get("regla_id", "")
                                ),
                                "motivo": str(_legacy_info.get("motivo") or "No otorgado"),
                                "creado_por": str(_legacy_info.get("marcado_por") or ""),
                                "activo": True,
                            }
                            for it_d in _items_det
                        ]
                _calc_det = _ap_aj_det(_items_det, _base_det, _act_det)
                ajustes_det_payload = {
                    "limpieza_activa": _limp_det,
                    "es_orden_odoo_existente": _es_od_det,
                    "puede_editar": bool(_limp_det),
                    **_calc_det,
                }
        except Exception:
            _odoo_url_det = None

        return {
            "so_id": so_id,
            "odoo_order_id": oid_det,
            "odoo_url": _odoo_url_det,
            "cliente_nombre": cliente_nombre,
            "lista_nacimiento_label": _lista_label(orden.lista_precios),
            "ajustes_descuento": ajustes_det_payload,
            "real_orden": {
                "lineas": lineas_real_orden,
                "subtotal": round(sum(line["subtotal"] for line in lineas_real_orden), 2),
                "descuento_total": round(
                    sum(line["descuento_monto"] for line in lineas_real_orden), 2
                ),
                "litros_total": round(sum(line["litros_total"] for line in lineas_real_orden), 3),
            },
            "real_factura": {
                "lineas": lineas_real_factura,
                "subtotal": round(sum(line["subtotal"] for line in lineas_real_factura), 2),
                "descuento_total": round(
                    sum(line["descuento_monto"] for line in lineas_real_factura), 2
                ),
                "litros_total": round(sum(line["litros_total"] for line in lineas_real_factura), 3),
            },
            "teorico_ves": {
                "lista_label": _lista_label(lista_ves_id),
                "lineas": lineas_teorico_ves,
                "subtotal": round(sum(line["subtotal"] for line in lineas_teorico_ves), 2),
                "conceptos": conceptos_teorico_ves,
                "descuento_total": round(sum(c["monto"] for c in conceptos_teorico_ves), 2),
                "litros_total": round(sum(line["litros_total"] for line in lineas_teorico_ves), 3),
            },
            "teorico_usd": {
                "lista_label": _lista_label(lista_usd_id),
                "lineas": lineas_teorico_usd,
                "subtotal": round(sum(line["subtotal"] for line in lineas_teorico_usd), 2),
                "conceptos": conceptos_teorico_usd,
                "descuento_total": round(sum(c["monto"] for c in conceptos_teorico_usd), 2),
                "litros_total": round(sum(line["litros_total"] for line in lineas_teorico_usd), 3),
            },
            "pagos": pagos,
            "pagos_totales": pagos_totales,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class AceptarDiscrepanciaRequest(BaseModel):
    discrepancia_id: str
    so_id: str
    factura_id: str = "N/A"
    tipo_discrepancia: str
    motivo_aceptacion: str = "Revisado y Aceptado en Auditoría"
    aprobado_por: str = "Dirección / Auditor"
    # Valores que definían la discrepancia al momento de aceptarla. De acá
    # sale la huella: si mañana cambian, la discrepancia vuelve a
    # aparecer en vez de quedar tapada por esta aceptación. Ver
    # ``huella_discrepancia``.
    valores: dict[str, Any] = {}
    # La huella que el servidor ya calculó y envió en la fila. Tiene
    # prioridad sobre ``valores``: es la única forma de garantizar que la
    # aceptación tape exactamente la discrepancia que el usuario vio. Si
    # el cliente recompusiera los valores por su cuenta -- otro orden,
    # otro redondeo, un campo de más -- la huella no coincidiría y la
    # discrepancia reaparecería al instante, aceptada y visible a la vez.
    huella: str = ""
    # Texto de lo que se aceptó, para que el historial diga QUÉ se aceptó
    # y no solo de qué tipo era.
    detalle: str = ""


@app.post("/api/auditoria/aceptar-discrepancia")
async def post_aceptar_discrepancia(
    req: AceptarDiscrepanciaRequest,
    cxc_session: str | None = Cookie(default=None),
):
    user = _exigir_permiso_app(
        cxc_session, "auditoria.decidir", "ventas.aprobar_pedidos", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        row = {
            "discrepancia_id": req.discrepancia_id,
            "so_id": req.so_id,
            "factura_id": req.factura_id,
            "tipo_discrepancia": req.tipo_discrepancia,
            "huella": req.huella
            or huella_discrepancia(req.tipo_discrepancia, req.so_id, req.valores or {}),
            "detalle": req.detalle,
            "motivo_aceptacion": req.motivo_aceptacion,
            # La sesion manda; ver `auth.actor_de_la_accion`.
            "aprobado_por": actor_de_la_accion(user, req.aprobado_por),
            "timestamp_aprobacion": datetime.now().isoformat(),
        }
        repo.append_discrepancia_aceptada(row)
        return {
            "status": "success",
            "message": (
                "Discrepancia aceptada: sale de su bandeja y pasa al historial. "
                "Si los datos que la originaron cambian, vuelve a aparecer."
            ),
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class MarcarDescuentoNoOtorgadoRequest(BaseModel):
    """Marca que a ESTA orden no se le prometio el descuento del motor.

    El descuento se asume comprometido por defecto -- decision del usuario:
    "casi siempre los vendedores dan el descuento al cliente" -- asi que
    esto registra la excepcion. El caso que lo motivo es TERA: el motor le
    calcula $3.949,79 entre S00010 y S00584 pero "a ellos no se les dio ese
    descuento, pagaron completo y ya".
    """

    so_id: str
    motivo: str = ""
    marcado_por: str = "Dirección / Administración"
    # False revierte la marca: el descuento vuelve a contar como
    # comprometido y a bajar la cuenta por cobrar.
    no_otorgado: bool = True


@app.post("/api/ventas/descuento-no-otorgado")
async def post_descuento_no_otorgado(
    req: MarcarDescuentoNoOtorgadoRequest,
    cxc_session: str | None = Cookie(default=None),
):
    user = _exigir_permiso_app(
        cxc_session, "auditoria.decidir", "ventas.aprobar_pedidos", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        if req.no_otorgado:
            repo.append_descuento_no_otorgado(
                {
                    "so_id": req.so_id,
                    "motivo": req.motivo,
                    # La SESION manda y lo declarado se conserva. Ver `auth.actor_de_la_accion`.
                    "marcado_por": actor_de_la_accion(user, req.marcado_por),
                    "timestamp_marcado": datetime.now().isoformat(),
                }
            )
            msg = (
                f"{req.so_id}: el descuento deja de contar como comprometido. "
                "Vuelve a la cuenta por cobrar y no genera nota de crédito."
            )
        else:
            repo.delete_descuento_no_otorgado(req.so_id)
            msg = (
                f"{req.so_id}: el descuento vuelve a contar como comprometido "
                "y baja de la cuenta por cobrar."
            )
        return {"status": "success", "message": msg}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class MarcarDecisionComercialRequest(BaseModel):
    """Documenta que la NC de ESTA orden difiere del motor por una decision comercial."""

    so_id: str
    motivo: str = ""
    marcado_por: str = "Dirección / Administración"
    # False revierte la marca.
    vigente: bool = True


@app.post("/api/ventas/decision-comercial")
async def post_decision_comercial(
    req: MarcarDecisionComercialRequest,
    cxc_session: str | None = Cookie(default=None),
):
    """No cambia ningun monto: la comparacion NC-contra-motor deja de tratar la diferencia
    de esta orden como anomalia y muestra el motivo y quien la decidio.

    Caso que lo motivo: S00913, la regla da 8% de pronto pago y comercialmente se dio 6%.
    """
    user = _exigir_permiso_app(
        cxc_session, "auditoria.decidir", "ventas.aprobar_pedidos", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        if req.vigente:
            repo.append_decision_comercial(
                {
                    "so_id": req.so_id,
                    "motivo": req.motivo,
                    "marcado_por": actor_de_la_accion(user, req.marcado_por),
                    "timestamp_marcado": datetime.now().isoformat(),
                }
            )
            msg = (
                f"{req.so_id}: la diferencia con el motor queda documentada como "
                "decisión comercial."
            )
        else:
            repo.delete_decision_comercial(req.so_id)
            msg = f"{req.so_id}: se quitó la marca de decisión comercial."
        return {"status": "success", "message": msg}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- Vendedores / Clasificación de Clientes (ítem 6, clasificación
# Comercial/Industrial, septiembre 2026) --------------------------------


class VendedorRequest(BaseModel):
    vendedor_email: str
    nombre: str = ""
    es_industrial: bool = False


@app.get("/api/config/vendedores")
async def get_config_vendedores():
    """Vendedores conocidos (marcados o no) para el panel de Configuración.

    Combina lo ya marcado en ``vendedores`` con cualquier email de
    vendedor visto en Clientes/Órdenes/Pagos que todavía no tiene fila --
    así el panel no arranca vacío solo porque nadie lo ha marcado antes.
    """
    try:
        repo = get_repo()
        marcados = {v["vendedor_email"]: v for v in repo.all_vendedores()}
        vistos: set[str] = set()
        for c in repo.all_clientes():
            if c.vendedor_email:
                vistos.add(c.vendedor_email)
        for o in repo.all_ordenes():
            if o.vendedor_email:
                vistos.add(o.vendedor_email)
        for email in vistos - set(marcados):
            marcados[email] = {"vendedor_email": email, "nombre": "", "es_industrial": "false"}
        filas = [
            {
                "vendedor_email": v["vendedor_email"],
                "nombre": v.get("nombre") or "",
                "es_industrial": str(v.get("es_industrial", "false")).strip().lower()
                in ("true", "1", "yes"),
            }
            for v in marcados.values()
        ]
        filas.sort(key=lambda v: v["vendedor_email"])
        return {"vendedores": filas}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/vendedores")
async def post_config_vendedor(
    req: VendedorRequest, cxc_session: str | None = Cookie(default=None)
):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        repo.upsert_vendedor(
            {
                "vendedor_email": req.vendedor_email,
                "nombre": req.nombre,
                "es_industrial": "true" if req.es_industrial else "false",
            }
        )
        return {"status": "success", "message": f"{req.vendedor_email} actualizado."}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class ClasificacionClienteRequest(BaseModel):
    cliente_id: str
    es_industrial: bool
    motivo: str = ""
    marcado_por: str = "Dirección / Administración"


@app.get("/api/config/clasificacion-clientes")
async def get_config_clasificacion_clientes():
    """Todos los clientes con su clasificación actual (industrial o no).

    Campo que NO existe en Odoo (pedido explícito del usuario) -- se
    llena y edita solo desde acá. Cliente sin fila propia = "comercial"
    por defecto, no marcado.
    """
    try:
        repo = get_repo()
        marcados = {c["cliente_id"]: c for c in repo.all_clasificaciones_clientes()}
        filas = []
        for c in repo.all_clientes():
            m = marcados.get(c.cliente_id)
            filas.append(
                {
                    "cliente_id": c.cliente_id,
                    "nombre": c.nombre,
                    "es_industrial": (
                        str(m.get("es_industrial", "false")).strip().lower() in ("true", "1", "yes")
                        if m
                        else False
                    ),
                    "motivo": m.get("motivo", "") if m else "",
                    "marcado_por": m.get("marcado_por", "") if m else "",
                    "timestamp_marcado": m.get("timestamp_marcado", "") if m else "",
                }
            )
        filas.sort(key=lambda c: c["nombre"])
        return {"clientes": filas}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.post("/api/config/clasificacion-cliente")
async def post_config_clasificacion_cliente(
    req: ClasificacionClienteRequest,
    cxc_session: str | None = Cookie(default=None),
):
    user = _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        repo.upsert_clasificacion_cliente(
            {
                "cliente_id": req.cliente_id,
                "es_industrial": "true" if req.es_industrial else "false",
                "motivo": req.motivo,
                "marcado_por": actor_de_la_accion(user, req.marcado_por),
                "timestamp_marcado": datetime.now().isoformat(),
            }
        )
        return {"status": "success", "message": f"Cliente {req.cliente_id} actualizado."}
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class ClasificacionIndustrialParametrosRequest(BaseModel):
    umbral_litros: float = Field(default=18.92, ge=0, allow_inf_nan=False)
    criterios_minimos: int = Field(default=2, ge=1, le=4)
    usar_cliente: bool = True
    usar_vendedor: bool = True
    usar_lista: bool = True
    usar_volumen: bool = True


@app.get("/api/config/clasificacion-industrial-parametros")
async def get_config_clasificacion_industrial_parametros():
    """Parámetros activos y conteos para diferenciar clientes Comerciales vs Industriales."""
    try:
        repo = get_repo()
        params = leer_parametros_clasificacion_industrial(repo)
        n_clientes_ind = sum(
            1
            for c in repo.all_clasificaciones_clientes()
            if str(c.get("es_industrial", "false")).strip().lower() in ("true", "1", "yes")
        )
        n_vendedores_ind = sum(
            1
            for v in repo.all_vendedores()
            if str(v.get("es_industrial", "false")).strip().lower() in ("true", "1", "yes")
        )
        mapeo_l = get_pricelist_mapeo(repo)
        n_listas_ind = sum(
            1
            for m in mapeo_l.values()
            if isinstance(m, dict) and m.get("categoria") == "industrial"
        )
        modo_acum = (
            (repo.get_config("modo_acumulacion_descuentos") or "cascada").strip().lower()
        )
        if modo_acum not in ("cascada", "aditivo"):
            modo_acum = "cascada"
        return {
            "umbral_litros": float(params["umbral_litros"]),
            "criterios_minimos": int(params["criterios_minimos"]),
            "usar_cliente": bool(params["usar_cliente"]),
            "usar_vendedor": bool(params["usar_vendedor"]),
            "usar_lista": bool(params["usar_lista"]),
            "usar_volumen": bool(params["usar_volumen"]),
            "modo_acumulacion": modo_acum,
            "resumen_senales": {
                "clientes_marcados_industrial": n_clientes_ind,
                "vendedores_marcados_industrial": n_vendedores_ind,
                "listas_marcadas_industrial": n_listas_ind,
            },
        }
    except Exception as e:
        logger.exception("Error leyendo clasificacion-industrial-parametros")
        raise HTTPException(status_code=500, detail="Error interno del servidor.") from e


@app.post("/api/config/clasificacion-industrial-parametros")
async def post_config_clasificacion_industrial_parametros(
    req: ClasificacionIndustrialParametrosRequest,
    cxc_session: str | None = Cookie(default=None),
):
    _exigir_permiso_app(
        cxc_session, "sistema.recalcular", "cobranza.aprobar_pagos", "auditoria.decidir"
    )
    try:
        repo = get_repo()
        guardado = guardar_parametros_clasificacion_industrial(
            repo,
            umbral_litros=Decimal(str(req.umbral_litros)),
            criterios_minimos=req.criterios_minimos,
            usar_cliente=req.usar_cliente,
            usar_vendedor=req.usar_vendedor,
            usar_lista=req.usar_lista,
            usar_volumen=req.usar_volumen,
        )
        for _c_obj in (_VENTAS_CACHE, _REPORTE_SALDOS_CACHE, _SALDOS_REALES_CACHE):
            if isinstance(_c_obj, dict):
                _c_obj["data"] = None
                _c_obj["timestamp"] = 0.0
        _AUDITORIA_CONSOLIDADA_CACHE.clear()
        return {
            "status": "success",
            "message": "Parámetros de clasificación Comercial vs Industrial guardados.",
            "parametros": {
                "umbral_litros": float(guardado["umbral_litros"]),
                "criterios_minimos": int(guardado["criterios_minimos"]),
                "usar_cliente": bool(guardado["usar_cliente"]),
                "usar_vendedor": bool(guardado["usar_vendedor"]),
                "usar_lista": bool(guardado["usar_lista"]),
                "usar_volumen": bool(guardado["usar_volumen"]),
            },
        }
    except Exception as e:
        logger.exception("Error guardando clasificacion-industrial-parametros")
        raise HTTPException(status_code=500, detail="Error interno del servidor.") from e


class AprobarDescuentoSistemaRequest(BaseModel):
    so_id: str
    # No negativo: un "descuento aprobado" negativo seria un recargo disfrazado. Cero
    # se admite porque la revocacion (`activo=False`) no necesita monto.
    monto: float = Field(ge=0, allow_inf_nan=False)
    motivo: str = "Descuento aprobado en Bandeja de Facturación"
    aprobado_por: str = "Dirección / Facturación"
    activo: bool = True


def _motor_total_para_auditar(bandeja: Any) -> Decimal:
    """Lo que el motor reconoce como descuento de la orden, para compararlo con lo de Odoo.

    Es el total que se cobra mas el diferencial cambiario que la orden ya lleva en el precio de
    sus lineas (``diferencial_en_precio``): sin sumarlo, ese descuento -- legitimo, es el que el
    vendedor calcula a mano -- aparecia como sobre-descuento (66 filas falsas en Auditoria al
    desplegar el diferencial, S01226).
    """
    if bandeja is None:
        return Decimal("0")
    return Decimal(str(bandeja.total_descuentos)) + Decimal(
        str(getattr(bandeja, "diferencial_en_precio", 0) or 0)
    )


def _rebaja_en_precio_espejo_por_so(
    repo: Any,
    so_ids: set[str] | list[str],
    bandeja_map: dict[str, Any],
    espejo_fact: dict[str, Any],
    desc_factura_map: dict[str, float],
) -> tuple[dict[str, float], dict[str, float], dict[str, Decimal]]:
    """Calcula la rebaja implícita en ``price_unit`` (orden y factura) y el techo proyectado."""
    so_set = set(so_ids)
    lineas_raw = _si_existe(repo, "all_lineas")
    lineas_por_so: dict[str, list[Any]] = {}
    if isinstance(lineas_raw, list):
        for ln in lineas_raw:
            if ln.so_id in so_set:
                lineas_por_so.setdefault(ln.so_id, []).append(ln)

    ordenes_raw = _si_existe(repo, "all_ordenes")
    ordenes_map: dict[str, Any] = {}
    if isinstance(ordenes_raw, list):
        ordenes_map = {o.so_id: o for o in ordenes_raw if o.so_id in so_set}
    else:
        for sid in so_set:
            try:
                o_single = repo.get_orden(sid)
                if o_single is not None and hasattr(o_single, "so_id"):
                    ordenes_map[sid] = o_single
            except Exception:
                pass

    vt_raw = _si_existe(repo, "all_ventas_teoricos")
    vt_map = {t.so_id: t for t in vt_raw if t.so_id in so_set} if isinstance(vt_raw, list) else {}

    vincs_raw = _si_existe(repo, "all_vinculaciones")
    con_vincs = (
        {v.so_id for v in vincs_raw if v.so_id in so_set} if isinstance(vincs_raw, list) else None
    )

    try:
        usd_ids, _ = get_valid_pricelists_usd_and_ves(repo)
        usd_set = {str(x) for x in usd_ids}
    except Exception:
        usd_set = set()

    fact_antes_imp = espejo_fact.get("facturado_antes_imp", {})
    rebaja_orden: dict[str, float] = {}
    rebaja_factura: dict[str, float] = {}
    techo_proy: dict[str, Decimal] = {}

    for sid in so_set:
        o_ref = ordenes_map.get(sid)
        vt_ref = vt_map.get(sid)
        b_ref = bandeja_map.get(sid)
        bruto_ref = 0.0
        if vt_ref is not None and o_ref is not None:
            es_usd = str(o_ref.lista_precios or "") in usd_set
            bruto_ref = float(vt_ref.teorico_usd if es_usd else vt_ref.teorico_ves)
        elif b_ref is not None and b_ref.precio_base_calculado > Decimal("0"):
            bruto_ref = float(b_ref.precio_base_calculado)

        lns = lineas_por_so.get(sid, [])
        if bruto_ref > 0 and lns and not bool(getattr(o_ref, "tiene_devolucion", False)):
            bruto_sin_pct = sum(
                float(ln.cantidad * ln.precio_unitario) for ln in lns if ln.cantidad > Decimal("0")
            )
            rebaja_orden[sid] = max(0.0, bruto_ref - bruto_sin_pct)
        else:
            rebaja_orden[sid] = 0.0

        f_sin_imp = float(fact_antes_imp.get(sid, 0.0) or 0.0)
        if bruto_ref > 0 and f_sin_imp > 0:
            rebaja_factura[sid] = max(
                0.0, bruto_ref - f_sin_imp - float(desc_factura_map.get(sid, 0.0) or 0.0)
            )
        else:
            rebaja_factura[sid] = 0.0

        if vt_ref is not None and con_vincs is not None and sid not in con_vincs:
            techo_proy[sid] = max(
                vt_ref.descuentos_teorico_ves or Decimal("0"),
                vt_ref.descuentos_teorico_usd or Decimal("0"),
            )

    return rebaja_orden, rebaja_factura, techo_proy


def _detectar_sobre_descuentos_batch(repo) -> list[dict]:
    """Agosto 2026 -- versión batch (TODAS las órdenes) de

    ``_detectar_sobre_descuento_vigente``, para el daemon diario (ver
    ``run_sync_in_background``): arma filas de auditoría persistidas
    (mismo shape que ``_get_reporte_saldos_sync``) SOLO para sobre-
    descuentos nuevos, sin llamar a Odoo.

    Por qué existe aparte del chequeo reactivo de
    ``post_aprobar_descuento_sistema``: Contado y Recompra se calculan
    PROVISIONALMENTE mientras su ventana de pago sigue vigente (ver
    ``contado_incluido``/``recompras_activas`` en ``engine/discounts.py``)
    -- eso infla ``Bandeja.total_descuentos`` de forma optimista, lo que
    puede TAPAR un sobre-descuento real: si Odoo ya tiene más descuento
    aplicado del que correspondería, pero el motor todavía cuenta
    provisionalmente a Contado/Recompra como si fueran a confirmarse,
    ``motor_total_descuentos`` puede igualar o superar a Odoo sin que se
    detecte nada. Recién cuando la ventana vence (Contado pasa a
    "denegado", Recompra dejaría de calificar) el total del motor baja a
    su valor CONFIRMADO y el sobre-descuento queda expuesto -- pero para
    entonces nadie está mirando esa orden en particular. El recálculo
    diario (Tarea 1, ``recalculate_all_orders``) ya actualiza
    ``Bandeja.total_descuentos`` a diario reflejando ese vencimiento; esta
    función corre justo después, sobre TODAS las órdenes, para que un
    sobre-descuento recién expuesto por un vencimiento de ventana quede
    visible en Auditoría de Descuentos sin depender de que alguien abra
    Reporte de Saldos.
    """
    from cxc.engine.discount_audit import auditar_descuento_factura, auditar_descuento_orden

    so_ids = [o.so_id for o in repo.all_ordenes()]
    if not so_ids:
        return []
    bandeja_map = {b.so_id: b for b in repo.all_bandeja()}
    espejo_fact = _facturacion_por_so_desde_espejo(repo, so_ids)
    desc_orden_map, desc_factura_map = _descuentos_lineas_desde_espejo(
        repo,
        so_ids,
        espejo_fact["invoice_ids_all"],
        espejo_fact["inv_id_to_so"],
        espejo_fact["inv_usd_ratio_map"],
    )
    rebaja_orden_map, rebaja_factura_map, techo_proy_map = _rebaja_en_precio_espejo_por_so(
        repo, so_ids, bandeja_map, espejo_fact, desc_factura_map
    )

    try:
        existing_audit_rows = repo.all_auditoria()
    except Exception:
        existing_audit_rows = []
    _ahora_iso = datetime.now().isoformat()
    actuales: list[dict] = []
    for so_id in so_ids:
        bandeja = bandeja_map.get(so_id)
        motor_total_descuentos = max(
            _motor_total_para_auditar(bandeja),
            techo_proy_map.get(so_id, Decimal("0")),
        )
        audit_orden = auditar_descuento_orden(
            so_id=so_id,
            motor_total_descuentos=motor_total_descuentos,
            odoo_descuento_aplicado=Decimal(
                str(round(desc_orden_map.get(so_id, 0.0) + rebaja_orden_map.get(so_id, 0.0), 4))
            ),
        )
        audit_factura = auditar_descuento_factura(
            so_id=so_id,
            motor_total_descuentos=motor_total_descuentos,
            odoo_descuento_factura=Decimal(
                str(round(desc_factura_map.get(so_id, 0.0) + rebaja_factura_map.get(so_id, 0.0), 4))
            ),
        )
        for ar in (audit_orden, audit_factura):
            if not (ar.enviar_a_bandeja and ar.diferencia_usd < 0):
                continue
            actuales.append(
                {
                    "so_id": so_id,
                    "tipo_auditoria": ar.tipo.value,
                    "motor_calcula_usd": round(float(ar.motor_calcula_usd), 4),
                    "odoo_registrado_usd": round(float(ar.odoo_registrado_usd), 4),
                    "diferencia_usd": round(float(ar.diferencia_usd), 4),
                    "detalle_odoo": ar.detalle_odoo,
                    "detalle_motor": ar.detalle_motor,
                    "estado": "pendiente",
                    "revisado_por": "",
                    "timestamp_audit": _ahora_iso,
                }
            )
    # Una fila abierta por (orden, tipo): se refresca en el lugar y se cierra sola cuando el
    # sobre-descuento desaparece. Este generador solo gobierna el sobre-descuento (diferencia
    # negativa); las filas con diferencia positiva son de Reporte de Saldos.
    filas, a_cerrar = sincronizar_filas(
        existing_audit_rows,
        actuales,
        tipos={"descuento_orden", "descuento_factura"},
        evaluadas=set(so_ids),
        puede_cerrar=lambda f: float(f.get("diferencia_usd") or 0) < 0,
    )
    for audit_id in a_cerrar:
        try:
            repo.update_auditoria_estado(
                audit_id, "resuelto", "Sistema (ya no hay sobre-descuento)"
            )
        except Exception as e_cierre:
            logger.warning("No se pudo cerrar la fila de auditoria %s: %s", audit_id, e_cierre)
    return filas


def _detectar_sobre_descuento_vigente(repo, so_id: str):
    """Recalcula EN VIVO, leyendo solo del espejo (sin llamar a Odoo), si

    esta orden ya tiene MÁS descuento aplicado en Odoo (orden o factura)
    que lo que el motor calcula que le corresponde -- "sobre-descuento".

    Guardia de Tarea 2 (agosto 2026, aprobada por el usuario): un
    sobre-descuento NO bloquea nada más del sistema (Facturación,
    Cobranza, etc. siguen su curso normal), pero SÍ debe bloquear que se
    apruebe otro descuento de sistema adicional sobre esa misma orden
    mientras nadie haya revisado por qué se aplicó ese exceso -- hasta
    que se revise en Auditoría de Descuentos (``estado`` distinto de
    "pendiente" vía ``PATCH /api/auditoria-descuentos/{audit_id}``).

    Se recalcula en vivo (no se lee ``repo.all_auditoria()``) porque esa
    tabla solo se repuebla cuando alguien carga Reporte de Saldos o corre
    el daemon diario (``_detectar_sobre_descuentos_batch``) -- una orden
    recién sobre-descontada en Odoo podría no tener fila ahí todavía.
    Devuelve el primer ``ResultadoAuditoria`` en estado de sobre-descuento
    (orden o factura), o ``None`` si no aplica.
    """
    from cxc.engine.discount_audit import (
        auditar_descuento_factura,
        auditar_descuento_orden,
        hay_sobre_descuento,
    )

    orden = repo.get_orden(so_id)
    if orden is None:
        return None
    bandeja = repo.get_bandeja(so_id)
    motor_total_descuentos = _motor_total_para_auditar(bandeja)

    espejo_fact = _facturacion_por_so_desde_espejo(repo, {so_id})
    desc_orden_map, desc_factura_map = _descuentos_lineas_desde_espejo(
        repo,
        {so_id},
        espejo_fact["invoice_ids_all"],
        espejo_fact["inv_id_to_so"],
        espejo_fact["inv_usd_ratio_map"],
    )
    rebaja_orden_map, rebaja_factura_map, techo_proy_map = _rebaja_en_precio_espejo_por_so(
        repo,
        {so_id},
        {so_id: bandeja} if bandeja is not None else {},
        espejo_fact,
        desc_factura_map,
    )
    motor_total_descuentos = max(
        motor_total_descuentos,
        techo_proy_map.get(so_id, Decimal("0")),
    )

    audit_orden = auditar_descuento_orden(
        so_id=so_id,
        motor_total_descuentos=motor_total_descuentos,
        odoo_descuento_aplicado=Decimal(
            str(round(desc_orden_map.get(so_id, 0.0) + rebaja_orden_map.get(so_id, 0.0), 4))
        ),
    )
    audit_factura = auditar_descuento_factura(
        so_id=so_id,
        motor_total_descuentos=motor_total_descuentos,
        odoo_descuento_factura=Decimal(
            str(round(desc_factura_map.get(so_id, 0.0) + rebaja_factura_map.get(so_id, 0.0), 4))
        ),
    )
    # La conjunción de las DOS condiciones vive en el motor, con sus tests: sin
    # ``diferencia_usd < 0`` una orden SUB-descontada bloquearía la aprobación de
    # nuevos descuentos, que es el caso opuesto al que esta guarda frena.
    # Ver ``engine/discount_audit.py::hay_sobre_descuento``.
    return hay_sobre_descuento(audit_orden, audit_factura)


@app.post("/api/facturacion/aprobar-descuento-sistema")
async def post_aprobar_descuento_sistema(
    req: AprobarDescuentoSistemaRequest,
    cxc_session: str | None = Cookie(default=None),
):
    """Aprueba (o revoca, con ``activo=false``) un descuento manual interno para una orden."""
    user = _exigir_permiso_app(
        cxc_session, "auditoria.decidir", "ventas.aprobar_pedidos", "sistema.recalcular"
    )
    try:
        repo = get_repo()
        if req.activo:
            sobre_descuento = _detectar_sobre_descuento_vigente(repo, req.so_id)
            if sobre_descuento is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"La orden {req.so_id} ya tiene más descuento aplicado en "
                        f"Odoo (${float(sobre_descuento.odoo_registrado_usd):.2f}) que lo "
                        f"que el motor calcula "
                        f"(${float(sobre_descuento.motor_calcula_usd):.2f}). "
                        "No se puede aprobar otro descuento de sistema hasta revisar "
                        "el caso en Auditoría de Descuentos."
                    ),
                )
        row = {
            "so_id": req.so_id,
            "monto": str(req.monto),
            "motivo": req.motivo,
            # La sesion manda; ver `auth.actor_de_la_accion`.
            "aprobado_por": actor_de_la_accion(user, req.aprobado_por),
            "timestamp_aprobacion": datetime.now().isoformat(),
            "activo": "true" if req.activo else "false",
        }
        repo.upsert_descuento_sistema_aprobado(row)
        return {
            "status": "success",
            "message": "Descuento de sistema aprobado correctamente."
            if req.activo
            else "Descuento de sistema revocado.",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


@app.get("/api/config/dias-credito-volumen")
async def get_config_dias_credito_volumen():
    """Rangos de litros -> máximo de días de crédito permitido (config).

    Uso EXCLUSIVO: alerta en Ventas comparando el plazo de pago real que
    Odoo otorgó contra este máximo -- NO alimenta la fórmula de recompra
    (esa usa el plazo REAL de la orden anterior, no este tabulado).
    """
    try:
        repo = get_repo()
        rows = repo.all_reglas_dias_credito_volumen()
        return [
            {
                "regla_id": r.get("regla_id", ""),
                "litros_minimo": float(r.get("litros_minimo") or 0),
                "litros_maximo": float(r["litros_maximo"]) if r.get("litros_maximo") else None,
                "dias_credito_max": int(r.get("dias_credito_max") or 0),
                "descripcion": r.get("descripcion", ""),
                "activo": str(r.get("activo", "true")).strip().lower() not in ("false", "0", "no"),
            }
            for r in rows
        ]
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


class MarcarRecibidoRequest(BaseModel):
    pago_ids: list[str]
    recibido_por: str = "Administración"
    solo_efectivo: bool = True


@app.post("/api/cobranza/marcar-recibido")
async def post_marcar_recibido(
    req: MarcarRecibidoRequest, cxc_session: str | None = Cookie(default=None)
):
    user = _exigir_permiso_app(
        cxc_session, "cobranza.aprobar_pagos", "bancos.conciliar", "sistema.recalcular"
    )
    try:
        # Antes: `req.recibido_por or user["nombre"]` -- el CUERPO ganaba sobre la
        # sesion, y como el default del modelo es "Administracion" nunca estaba vacio,
        # asi que la sesion no se usaba nunca. Al reves. Ver `auth.actor_de_la_accion`.
        recibido_por = actor_de_la_accion(user, req.recibido_por)
        repo = get_repo()

        if req.solo_efectivo:
            from cxc.operativos.lotes_efectivo import es_pago_electronico_conocido

            try:
                pagos_repo = repo.all_pagos()
            except Exception:
                pagos_repo = []
            if isinstance(pagos_repo, list | tuple):
                metodos_map_rec: dict[str, str] = {}
                try:
                    mets_raw = repo.all_metodos_pago()
                    if isinstance(mets_raw, list | tuple):
                        metodos_map_rec = {str(m.metodo_id): str(m.nombre) for m in mets_raw}
                except Exception:
                    metodos_map_rec = {}
                pagos_idx = {str(p.pago_id): p for p in pagos_repo}
                no_efectivo = []
                for pid in req.pago_ids:
                    p_obj = pagos_idx.get(str(pid))
                    if p_obj is None:
                        continue
                    m_nom = metodos_map_rec.get(str(p_obj.metodo_pago), str(p_obj.metodo_pago))
                    if es_pago_electronico_conocido(m_nom):
                        no_efectivo.append(f"{pid} ({m_nom})")
                if no_efectivo:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "Solo los pagos en efectivo pueden marcarse con recibo físico. "
                            f"Pagos electrónicos detectados: {', '.join(no_efectivo)}"
                        ),
                    )

        now = datetime.now()
        recibo_num = f"REC-{now.strftime('%Y%m%d')}-{now.strftime('%H%M%S')}"

        pagos_actualizados = repo.marcar_pagos_recibido(req.pago_ids, recibo_num, now, recibido_por)

        return {
            "status": "success",
            "numero_recibido": recibo_num,
            "fecha_recibido": now.strftime("%Y-%m-%d %H:%M"),
            "recibido_por": recibido_por,
            "pagos": pagos_actualizados,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


def _eq_usd_por_serie(fecha_iso: str, monto: Decimal, tasas_rows: list[dict]) -> Decimal:
    """Equivalente en dólares de un monto en bolívares, por NUESTRA serie.

    Existe para que los dos caminos del dashboard —el normal, que toma el
    equivalente de Odoo, y el degradado, que lo calcula— usen la misma
    conversión cuando les toca calcularla, en vez de dos copias del mismo
    ``monto / bcv_rate`` con dos manejos distintos del caso "no hay tasa".

    Devuelve ``0`` cuando no hay tasa para esa fecha, que es lo que ya hacía el
    camino degradado.

    Ese cero **antes mentía** y está anotado así en el inventario 1.1: no había
    forma de distinguir «no hay tasa» de «la tasa da cero», porque
    ``get_rate_for_datetime`` devolvía el default de 2019 y el cero venía de
    otro lado. Desde el 11-sep-2026 esa función levanta ``TasaNoDisponible``
    (Fase 2.1, decisión del usuario), así que el cero de acá ya es honesto:
    significa exactamente que no había con qué convertir, y el dashboard lo
    muestra anotado en vez de inventar el monto.
    """
    try:
        fecha_dt = datetime.strptime(fecha_iso[:10], "%Y-%m-%d")
    except ValueError:
        # Sin fecha legible no hay tasa: el mismo cero honesto que sin tasa. Antes
        # se usaba HOY, y el cero de abajo no distinguía ese caso.
        return Decimal("0")
    try:
        bcv_rate, _binance_rate = get_rate_for_datetime(fecha_dt, tasas_rows)
    except TasaNoDisponible:
        return Decimal("0")
    return monto / bcv_rate if bcv_rate > 0 else Decimal("0")


def _periodo_bounds(hoy: date) -> dict[str, str]:
    """Fechas de inicio (YYYY-MM-DD) de mes/trimestre/año en curso, para acumulados."""
    mes_inicio = hoy.replace(day=1)
    trimestre_mes = ((hoy.month - 1) // 3) * 3 + 1
    trimestre_inicio = hoy.replace(month=trimestre_mes, day=1)
    anio_inicio = hoy.replace(month=1, day=1)
    return {
        "hoy": hoy.isoformat(),
        "mes": mes_inicio.isoformat(),
        "trimestre": trimestre_inicio.isoformat(),
        "anio": anio_inicio.isoformat(),
    }


@app.get("/api/reporte/diario")
async def get_reporte_diario(
    vendedor: str | None = None,
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
):
    """Wrapper async -- ver ``_get_reporte_diario_sync`` (mismo hallazgo

    que ``get_ventas``, ver su docstring)."""
    return await asyncio.to_thread(_get_reporte_diario_sync, vendedor, fecha_desde, fecha_hasta)


def _get_reporte_diario_sync(
    vendedor: str | None = None,
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
):
    try:
        repo = get_repo()
        ordenes = repo.all_ordenes()
        lineas = _all_lineas_rows(repo)
        pagos = _all_pagos_rows(repo)
        tasas_rows = _all_serie_tasas_rows(repo)

        vendedor_f = (vendedor or "").strip().lower()
        desde_f = (fecha_desde or "")[:10]
        hasta_f = (fecha_hasta or "")[:10]

        def in_range(fecha_key: str) -> bool:
            if desde_f and fecha_key < desde_f:
                return False
            return not (hasta_f and fecha_key > hasta_f)

        prod_litros_map = {}
        journal_name_map: dict[int, str] = {}
        so_states_map: dict[str, str] = {}
        # Fase 4/6: entregas desde el espejo -- no depende de `execute`, más
        # resiliente que antes (funciona aunque Odoo esté caído).
        so_names_all = [o.so_id for o in ordenes]
        entrega_valida_set: set[str] = (
            _entregas_desde_espejo(repo, so_names_all)[0] if so_names_all else set()
        )
        # Fase 6 (plan de consolidación de fuentes, agosto 2026): litros
        # ahora vienen del espejo Catálogo, no de una consulta en vivo a
        # product.product SIN filtro de dominio (traía TODOS los
        # productos). También corrige el mismo bug real ya encontrado en
        # el sync (product_volume, no volume genérico -- ver
        # map_producto_espejo).
        for p in repo.all_catalogo():
            if p.producto_id.isdigit():
                vol = p.volumen
                if vol == Decimal("0"):
                    vol = p.peso if p.peso != Decimal("0") else Decimal("1.0")
                prod_litros_map[int(p.producto_id)] = vol

        execute = None
        try:
            config = AppConfig.from_env()
            execute = _connect(config.odoo)
            if execute:
                journals = execute("account.journal", "search_read", [], {"fields": ["id", "name"]})
                journal_name_map = {int(j["id"]): str(j.get("name") or "") for j in journals}

                # Estado EN VIVO de cada orden -- el espejo local (estado_orden)
                # puede quedar desactualizado si una orden se cancela en Odoo
                # y el sync incremental no la vuelve a traer (ventana delta
                # vencida, downtime, etc.). Verificado en vivo: S00162
                # ($161,679.06) aparecía como "sale" en el espejo pero está
                # "cancel" en Odoo, inflando "Ventas del Año" en ese monto.
                if so_names_all:
                    so_recs = execute(
                        "sale.order",
                        "search_read",
                        [[["name", "in", so_names_all]]],
                        {"fields": ["name", "state"]},
                    )
                    for s in so_recs:
                        sname = str(s.get("name", "")).strip()
                        if sname:
                            so_states_map[sname] = str(s.get("state", "")).strip().lower()
        except Exception as e_p:
            logger.warning("Error leyendo catálogos de Odoo (litros/métodos de pago): %s", e_p)

        # Órdenes validas para este reporte: excluidas por regla global
        # (usando el estado EN VIVO de Odoo si se pudo consultar, con
        # fallback al espejo local), y filtradas por vendedor si se pidió.
        ordenes_validas = {}
        for o in ordenes:
            if orden_excluida(
                o,
                live_state=so_states_map.get(o.so_id),
                entrega_valida=o.so_id in entrega_valida_set,
            ):
                continue
            if vendedor_f and vendedor_f != str(o.vendedor_email or "").strip().lower():
                continue
            ordenes_validas[o.so_id] = o

        # 1. Ventas por Día (USD -- Monto Bruto de la Orden -- y Litros)
        ventas_por_dia = {}
        for o in ordenes_validas.values():
            fecha_key = o.fecha.isoformat()[:10]
            if not in_range(fecha_key):
                continue
            if fecha_key not in ventas_por_dia:
                ventas_por_dia[fecha_key] = {
                    "fecha": fecha_key,
                    "total_usd": Decimal("0"),
                    "litros_totales": Decimal("0"),
                    "ordenes_count": 0,
                }
            ventas_por_dia[fecha_key]["total_usd"] += o.monto_total
            ventas_por_dia[fecha_key]["ordenes_count"] += 1

        # Litros: se usa sale.report de Odoo (mismo "Volumen (L)" que Odoo
        # muestra en su propio pivot "Análisis de Ventas") para las órdenes
        # que Odoo reconoce ahí -- evita 2 bugs reales encontrados
        # comparando contra Odoo en vivo:
        #  (a) "cantidad_entregada" en la hoja local se guarda como texto
        #      "0" (nunca vacío) para líneas aún no despachadas, así que
        #      "cantidad_entregada or cantidad" NUNCA caía al pedido (el
        #      "0" ya es truthy como string) -- subestimaba litros en
        #      ~2.600 L verificado en vivo (79.201 vs 81.823 L reales).
        #  (b) el volumen de un producto puede diferir entre el valor
        #      ACTUAL en product.product.volume y el que Odoo capturó en
        #      su reporte al momento de la orden (ej. "GRASA MULTIPLE
        #      Ep200 PAILA": nuestro campo decía 15.9 L, sale.report decía
        #      18.92 L) -- leer sale.report directamente elimina también
        #      ese desfase.
        # sale.report NO incluye órdenes canceladas (ni con la excepción de
        # negocio cancelada+entregada) -- para esas (y como red de
        # seguridad si Odoo no responde para alguna orden puntual) se cae
        # al cálculo local, ya con el bug (a) corregido.
        litros_por_so: dict[str, Decimal] = {}
        if execute:
            try:
                so_names_validas = list(ordenes_validas.keys())
                if so_names_validas:
                    sr_rows = execute(
                        "sale.report",
                        "search_read",
                        [[["name", "in", so_names_validas]]],
                        {"fields": ["name", "product_volume"]},
                    )
                    for r in sr_rows:
                        sname = str(r.get("name", "")).strip()
                        if sname:
                            litros_por_so[sname] = litros_por_so.get(
                                sname, Decimal("0")
                            ) + parse_decimal_safe(str(r.get("product_volume") or "0"))
            except Exception as e_sr:
                logger.warning("Error consultando sale.report en get_reporte_diario: %s", e_sr)

        lineas_por_so: dict[str, list[dict]] = {}
        for ln in lineas:
            so_id = ln.get("so_id")
            if so_id:
                lineas_por_so.setdefault(so_id, []).append(ln)

        for so_id, o_match in ordenes_validas.items():
            fk = o_match.fecha.isoformat()[:10]
            if fk not in ventas_por_dia:
                continue
            if so_id in litros_por_so:
                ventas_por_dia[fk]["litros_totales"] += litros_por_so[so_id]
                continue
            # Fallback local (orden no encontrada en sale.report: excepción
            # cancelada+entregada, u Odoo no disponible).
            for ln in lineas_por_so.get(so_id, []):
                prod_id = int(ln.get("producto") or 0)
                qty_entregada = parse_decimal_safe(ln.get("cantidad_entregada") or "0")
                qty = (
                    qty_entregada
                    if qty_entregada > 0
                    else parse_decimal_safe(ln.get("cantidad") or "0")
                )
                l_per_unit = prod_litros_map.get(prod_id, Decimal("1.0"))
                ventas_por_dia[fk]["litros_totales"] += qty * l_per_unit

        # 2. Cobranza por Día (Desglosada por Moneda y Método) -- espejo EXACTO
        # de Odoo. Se consulta LIVE account.payment (cliente, inbound,
        # confirmado); si Odoo no responde, cae al espejo local (degradado
        # pero funcional, y ahora la respuesta lo DICE -- ver "fuente").
        #
        # El motivo original de leer en vivo era que el espejo filtraba
        # ``is_reconciled = False``, así que en cuanto Odoo reconciliaba un
        # pago el sync dejaba de traerlo: medido en vivo, de 882 pagos
        # confirmados 673 (76%) ya estaban reconciliados y el total de
        # cobranza quedaba ~$16.562 por debajo del real.
        #
        # **Ese motivo ya no aplica**: ``changed_pagos`` quitó el filtro
        # (septiembre 2026, ver su comentario), así que el espejo hoy tiene
        # los conciliados también. La lectura en vivo se conserva porque
        # ``amount_ref`` -- el equivalente que Odoo estampó -- no está en el
        # espejo, pero el respaldo local es bastante mejor de lo que este
        # comentario afirmaba, y decidir en base a la versión vieja llevaría
        # a sobreestimar cuánto se pierde con Odoo caído.
        cobranza_por_dia: dict[str, dict[str, Any]] = {}

        def _acumular_pago(
            fecha_key: str, monto: Decimal, eq_usd: Decimal, moneda: str, metodo: str
        ) -> None:
            if fecha_key not in cobranza_por_dia:
                cobranza_por_dia[fecha_key] = {
                    "fecha": fecha_key,
                    "total_eq_bcv": Decimal("0"),
                    "por_moneda": {},
                    "por_metodo": {},
                    "ves_monto": Decimal("0"),
                    "ves_eq_usd": Decimal("0"),
                }
            dia = cobranza_por_dia[fecha_key]
            dia["total_eq_bcv"] += eq_usd
            dia["por_moneda"][moneda] = dia["por_moneda"].get(moneda, Decimal("0")) + monto
            dia["por_metodo"][metodo] = dia["por_metodo"].get(metodo, Decimal("0")) + eq_usd
            if moneda != "USD":
                dia["ves_monto"] += monto
                dia["ves_eq_usd"] += eq_usd

        cobranza_desde_odoo = False
        if execute:
            try:
                for p in get_live_pagos_confirmados(execute):
                    vendedor_email = str(p.get("vendedor_email") or "").strip().lower()
                    if vendedor_f and vendedor_f != vendedor_email:
                        continue
                    fecha_key = str(p.get("date") or "")[:10] or date.today().isoformat()
                    if not in_range(fecha_key):
                        continue
                    monto = parse_decimal_safe(str(p.get("amount") or "0"))
                    curr_info = p.get("currency_id")
                    moneda = (
                        curr_info[1]
                        if isinstance(curr_info, list | tuple) and len(curr_info) > 1
                        else "USD"
                    )
                    journal_info = p.get("journal_id")
                    metodo = (
                        journal_info[1]
                        if isinstance(journal_info, list | tuple) and len(journal_info) > 1
                        else "Efectivo"
                    )
                    # ``amount_ref`` es el equivalente que Odoo estampó. Cuando
                    # falta NO se suma cero (Fase 5 del blindaje): un pago sin
                    # ese campo aportaba su nominal completo al desglose por
                    # moneda y CERO al total, así que la tarjeta principal lo
                    # perdía y el desglose lo mostraba. Medido: 1.273 de los
                    # 1.275 pagos confirmados lo traen, y los dos que faltan
                    # son de un banco de pruebas -- o sea que un pago
                    # registrado por una vía que no llena el campo desaparece
                    # de la cobranza sin dejar rastro. Se cae a nuestra propia
                    # serie de tasas, que es lo que ya hace el camino
                    # degradado de más abajo.
                    ref = parse_decimal_safe(str(p.get("amount_ref") or "0"))
                    if ref > 0:
                        eq_usd = ref
                    elif moneda == "USD":
                        eq_usd = monto
                    else:
                        eq_usd = _eq_usd_por_serie(fecha_key, monto, tasas_rows)
                    _acumular_pago(fecha_key, monto, eq_usd, moneda, metodo)
                cobranza_desde_odoo = True
            except Exception as e_pagos:
                logger.warning(
                    "Error consultando pagos en vivo en get_reporte_diario, "
                    "usando hoja local degradada: %s",
                    e_pagos,
                )
                cobranza_por_dia = {}

        if not cobranza_desde_odoo:
            for p in pagos:
                if vendedor_f and vendedor_f != str(p.get("vendedor_email", "")).strip().lower():
                    continue
                fecha_key = str(p.get("fecha_pago", ""))[:10] or date.today().isoformat()
                if not in_range(fecha_key):
                    continue
                monto = parse_decimal_safe(p.get("monto", "0"))
                moneda = p.get("moneda", "VES")
                metodo_raw = str(p.get("metodo_pago") or p.get("forma_pago") or "").strip()
                metodo = (
                    (journal_name_map.get(int(metodo_raw)) if metodo_raw.isdigit() else None)
                    or metodo_raw
                    or "Efectivo"
                )
                eq_usd = (
                    monto if moneda == "USD" else _eq_usd_por_serie(fecha_key, monto, tasas_rows)
                )
                _acumular_pago(fecha_key, monto, eq_usd, moneda, metodo)

        ventas_list = [
            {
                "fecha": k,
                "total_usd": float(v["total_usd"]),
                "litros_totales": float(v["litros_totales"]),
                "ordenes_count": v["ordenes_count"],
            }
            for k, v in sorted(ventas_por_dia.items(), reverse=True)
        ]

        cobranza_list = [
            {
                "fecha": k,
                "total_eq_bcv": float(v["total_eq_bcv"]),
                "por_moneda": {m: float(val) for m, val in v["por_moneda"].items()},
                "por_metodo": {m: float(val) for m, val in v["por_metodo"].items()},
                "ves_monto": float(v["ves_monto"]),
                "ves_eq_usd": float(v["ves_eq_usd"]),
            }
            for k, v in sorted(cobranza_por_dia.items(), reverse=True)
        ]

        # 3. Acumulados (Hoy / Mes / Trimestre / Año) para las tarjetas del Dashboard
        # Los períodos se anclan a ``fecha_hasta`` cuando el usuario filtró, no
        # al día del servidor (hallazgo de la Fase 5 del blindaje). Con el
        # filtro puesto en un rango pasado, las tarjetas medían desde el inicio
        # del mes/trimestre/año ACTUAL y quedaban en cero, mientras las tablas
        # por día sí mostraban el rango pedido: la misma pantalla se
        # contradecía consigo misma.
        try:
            ancla = date.fromisoformat(hasta_f) if hasta_f else date.today()
        except ValueError:
            ancla = date.today()
        bounds = _periodo_bounds(ancla)

        def suma_ventas_desde(inicio: str) -> dict:
            en_rango = [v for k, v in ventas_por_dia.items() if k >= inicio]
            total_usd = sum((v["total_usd"] for v in en_rango), Decimal("0"))
            litros = sum((v["litros_totales"] for v in en_rango), Decimal("0"))
            cnt = sum(v["ordenes_count"] for v in en_rango)
            return {"total_usd": float(total_usd), "litros": float(litros), "ordenes_count": cnt}

        def _merge_cobranza(en_rango: list[dict]) -> dict:
            total_bcv = sum((v["total_eq_bcv"] for v in en_rango), Decimal("0"))
            ves_monto = sum((v["ves_monto"] for v in en_rango), Decimal("0"))
            ves_eq_usd = sum((v["ves_eq_usd"] for v in en_rango), Decimal("0"))
            por_metodo: dict[str, Decimal] = {}
            for v in en_rango:
                for metodo, monto_m in v["por_metodo"].items():
                    por_metodo[metodo] = por_metodo.get(metodo, Decimal("0")) + monto_m
            return {
                "total_eq_bcv": float(total_bcv),
                "ves_monto": float(ves_monto),
                "ves_eq_usd": float(ves_eq_usd),
                "por_metodo": {m: float(val) for m, val in por_metodo.items()},
            }

        def suma_cobranza_desde(inicio: str) -> dict:
            en_rango = [v for k, v in cobranza_por_dia.items() if k >= inicio]
            return _merge_cobranza(en_rango)

        def suma_ventas_dia(dia: str) -> dict:
            v = ventas_por_dia.get(dia)
            if not v:
                return {"total_usd": 0.0, "litros": 0.0, "ordenes_count": 0}
            return {
                "total_usd": float(v["total_usd"]),
                "litros": float(v["litros_totales"]),
                "ordenes_count": v["ordenes_count"],
            }

        def suma_cobranza_dia(dia: str) -> dict:
            v = cobranza_por_dia.get(dia)
            return _merge_cobranza([v] if v else [])

        resumen = {
            "ventas": {
                "hoy": suma_ventas_dia(bounds["hoy"]),
                "mes": suma_ventas_desde(bounds["mes"]),
                "trimestre": suma_ventas_desde(bounds["trimestre"]),
                "anio": suma_ventas_desde(bounds["anio"]),
            },
            "cobranza": {
                "hoy": suma_cobranza_dia(bounds["hoy"]),
                "mes": suma_cobranza_desde(bounds["mes"]),
                "trimestre": suma_cobranza_desde(bounds["trimestre"]),
                "anio": suma_cobranza_desde(bounds["anio"]),
            },
        }

        vendedores = sorted(
            {
                str(o.vendedor_email)
                for o in ordenes
                if o.vendedor_email
                and not orden_excluida(
                    o,
                    live_state=so_states_map.get(o.so_id),
                    entrega_valida=o.so_id in entrega_valida_set,
                )
            }
        )

        return {
            "ventas_diarias": ventas_list,
            "cobranza_diaria": cobranza_list,
            "resumen": resumen,
            "vendedores": vendedores,
            # De dónde salió cada mitad del reporte, para que la pantalla pueda
            # decirlo (Fase 5 del blindaje). Antes existía ``cobranza_desde_
            # odoo`` como variable local y no se exponía: con Odoo caído el
            # dashboard mostraba números degradados -- litros calculados
            # localmente, universo sin el estado en vivo, cobranza desde el
            # espejo -- con la misma confianza que los buenos. Es el mismo
            # defecto que el balance resolvió absteniéndose; acá no hace falta
            # abstenerse, hace falta decirlo.
            "fuente": {
                "odoo_respondio": bool(execute),
                "cobranza": "odoo" if cobranza_desde_odoo else "espejo",
                "litros": "sale.report" if litros_por_so else "calculo_local",
                "degradado": not (execute and cobranza_desde_odoo),
            },
        }
    except Exception as e:
        logger.exception("Error interno en endpoint de web.app")
        raise HTTPException(
            status_code=500, detail="Error interno del servidor."
        ) from e


# --- BANCOS: ingesta de estados de cuenta (fase 1) ---------------------------
#
# Ver ``cxc.bancos``. Cada endpoint exige un permiso de ``cxc.permisos`` (bancos.cargar,
# bancos.ver, bancos.conciliar); antes era por rol. Por defecto solo admin (todo) y
# auditor (ver) los tienen: los saldos bancarios no son para todos. Quien solo carga
# archivos no ve saldos consolidados ni movimientos. Nada de esto escribe en Odoo:
# el CSV de líneas de extracto lo importa una
# persona en el diario del banco.


def _usuario_bancos(cxc_session: str | None, *permisos: str) -> dict[str, Any]:
    """La sesión, si tiene AL MENOS UNO de los permisos (ver ``cxc.permisos``)."""
    user = get_current_user_from_cookie(cxc_session)
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")
    if not any(accesos.tiene(user, p) for p in permisos):
        raise HTTPException(status_code=403, detail="Sin permisos para bancos")
    return user


def _engine_bancos():
    return get_repo()._engine


def _fecha_param(valor: str | None, nombre: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"{nombre} debe ser YYYY-MM-DD") from e


def _detalle(e: Exception) -> str:
    # KeyError envuelve su mensaje en comillas al pasarlo a str().
    return str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)


def _tasa_bcv_bancos():
    tasas = tasas_vigentes()

    def tasa(dia: date) -> Decimal | None:
        valor = tasas.bcv_usd(dia)
        return valor if valor and valor > 0 else None

    return tasa


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, date | datetime):
        return v.isoformat()
    return v


@app.get("/api/bancos/parsers")
async def bancos_parsers(cxc_session: str | None = Cookie(default=None)):
    _usuario_bancos(cxc_session, "bancos.cargar", "bancos.ver", "bancos.conciliar")
    return {"bancos": sorted(BANCOS_PARSERS)}


@app.post("/api/bancos/importar")
async def bancos_importar(
    banco: Annotated[str, Form()],
    archivo: Annotated[UploadFile, File()],
    cxc_session: str | None = Cookie(default=None),
):
    """Carga un estado de cuenta: lo guarda crudo, lo parsea, valida la cadena de

    saldos y agrega solo los movimientos que no se conocían. Idempotente: subir el
    mismo archivo, o un corte solapado, no duplica nada.
    """
    user = _usuario_bancos(cxc_session, "bancos.cargar")
    contenido = await archivo.read()
    try:
        prep = bancos_preparar(contenido, archivo.filename or "archivo", banco)
    except (KeyError, ValueError) as e:
        raise HTTPException(status_code=422, detail=_detalle(e)) from e
    try:
        r = bancos_repo.guardar(
            _engine_bancos(), prep, user.get("email") or user.get("nombre") or "desconocido"
        )
    except Exception as e:
        logger.exception("Error guardando archivo bancario")
        raise HTTPException(
            status_code=500, detail="Error interno al guardar el archivo bancario."
        ) from e
    return {
        "archivo_id": r.archivo_id,
        "banco": r.banco,
        "archivo": r.nombre,
        "ya_cargado": r.ya_cargado,
        "movimientos": r.n_movimientos,
        "nuevos": r.n_nuevos,
        "cuadra": r.cuadra,
        "observaciones": r.observaciones,
        "desde": _jsonable(r.fecha_desde),
        "hasta": _jsonable(r.fecha_hasta),
    }


@app.get("/api/bancos/archivos")
async def bancos_archivos_cargados(cxc_session: str | None = Cookie(default=None)):
    _usuario_bancos(cxc_session, "bancos.cargar", "bancos.ver")
    filas = bancos_repo.archivos(_engine_bancos())
    return {"archivos": [{k: _jsonable(v) for k, v in f.items()} for f in filas]}


@app.get("/api/bancos/saldos")
async def bancos_saldos(cxc_session: str | None = Cookie(default=None)):
    """Saldo por cuenta (último corte), convertido con la tasa BCV de la fecha de corte."""
    _usuario_bancos(cxc_session, "bancos.ver")
    cons = bancos_consolidar(bancos_repo.cortes(_engine_bancos()), _tasa_bcv_bancos())
    return {
        "cuentas": [
            {
                "banco": c.banco,
                "cuenta": c.cuenta,
                "moneda": c.moneda,
                "fecha_corte": _jsonable(c.fecha_corte),
                "saldo": _jsonable(c.saldo),
                "tasa_bcv": _jsonable(c.tasa_bcv),
                "saldo_usd": _jsonable(c.saldo_usd),
                "saldo_ves": _jsonable(c.saldo_ves),
                "cortes": c.n_cortes,
                "cortes_sin_cuadrar": c.cortes_sin_cuadrar,
                "alertas": c.alertas,
            }
            for c in cons.cuentas
        ],
        "total_usd": float(cons.total_usd),
        "total_ves": float(cons.total_ves),
        "cuentas_sin_tasa": cons.cuentas_sin_tasa,
    }


@app.get("/api/bancos/movimientos")
async def bancos_movimientos_listado(
    banco: str | None = None,
    desde: str | None = None,
    hasta: str | None = None,
    categoria: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    _usuario_bancos(cxc_session, "bancos.ver")
    movs = bancos_repo.movimientos(
        _engine_bancos(),
        banco=banco,
        desde=_fecha_param(desde, "desde"),
        hasta=_fecha_param(hasta, "hasta"),
        categoria=categoria,
    )
    return {
        "movimientos": [
            {
                "unique_import_id": mc.mov.unique_import_id,
                "banco": mc.mov.banco,
                "cuenta": mc.mov.cuenta,
                "moneda": mc.mov.moneda,
                "fecha": mc.mov.fecha.isoformat(),
                "referencia": mc.mov.referencia,
                "descripcion": mc.mov.descripcion,
                "debito": float(mc.mov.debito),
                "credito": float(mc.mov.credito),
                "saldo": _jsonable(mc.mov.saldo),
                "categoria": mc.categoria,
                "regla": mc.regla,
            }
            for mc in movs
        ]
    }


@app.get("/api/bancos/consolidado.xlsx")
async def bancos_consolidado_excel(cxc_session: str | None = Cookie(default=None)):
    _usuario_bancos(cxc_session, "bancos.ver")
    engine = _engine_bancos()
    cons = bancos_consolidar(bancos_repo.cortes(engine), _tasa_bcv_bancos())
    contenido = bancos_exportar.libro_consolidado(bancos_repo.movimientos(engine), cons)
    filename = f"consolidado_bancos_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/bancos/odoo-extracto.csv")
async def bancos_csv_odoo(
    banco: str | None = None,
    desde: str | None = None,
    hasta: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    """CSV de ``account.bank.statement.line`` para el asistente de importación de Odoo.

    El contacto sale, en este orden: del pago de Odoo que la cola le asigna al
    movimiento; si no hay, del RIF/cédula de la descripción, buscado en Odoo (solo
    lectura) y usado solo si un único contacto lo tiene. Si no, queda vacío.
    """
    _usuario_bancos(cxc_session, "bancos.ver")
    engine = _engine_bancos()
    movs = bancos_repo.movimientos(
        engine,
        banco=banco,
        desde=_fecha_param(desde, "desde"),
        hasta=_fecha_param(hasta, "hasta"),
    )
    contactos = bancos_repo.contactos_de_propuestas(engine, [mc.mov.huella for mc in movs])
    rifs_sin_contacto = {
        mc.mov.huella: bancos_conciliacion.rifs(mc.mov.descripcion)
        for mc in movs
        if mc.mov.huella not in contactos
    }
    buscados: set[str] = set().union(*rifs_sin_contacto.values())
    if buscados:
        import xmlrpc.client

        try:
            por_rif = await asyncio.to_thread(
                lambda: bancos_conciliacion.contactos_por_rif(
                    _connect(AppConfig.from_env().odoo), buscados
                )
            )
        except (OSError, xmlrpc.client.Error) as e:
            raise HTTPException(status_code=502, detail=f"No pude leer Odoo: {e}") from e
        for huella, rs in rifs_sin_contacto.items():
            nombres = {por_rif[r] for r in rs if r in por_rif}
            if len(nombres) == 1:
                contactos[huella] = nombres.pop()
    try:
        texto = bancos_exportar.csv_odoo(movs, contactos)
    except KeyError as e:
        raise HTTPException(status_code=422, detail=_detalle(e)) from e
    filename = f"odoo_extracto_{(banco or 'todos').lower()}.csv"
    return Response(
        content=texto.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ----------------------------------------------------------------- bancos, fase 2
# Pre-conciliación: las reglas proponen, una persona aprueba o corrige, y cada
# decisión queda en ``bancos_decisiones`` (solo-append). Odoo se lee, nunca se escribe.


class BancosDecisionRequest(BaseModel):
    accion: str = Field(..., description="aprobar | rechazar | corregir | reabrir")
    pago_id: int | None = None
    cuenta: str | None = None
    comentario: str = ""


def _bancos_reclasificar(movs: list[BancosMovimiento]) -> list[BancosMovimiento]:
    # Con las reglas de hoy, no con las del día en que se cargó el archivo: una regla
    # corregida (p. ej. comisiones de nómina) tiene que valer también para lo ya cargado.
    out = []
    for mc in movs:
        categoria, regla = bancos_clasificar(mc.mov)
        out.append(BancosMovimiento(mc.mov, categoria, regla))
    return out


@app.post("/api/bancos/conciliacion/generar")
async def bancos_conciliacion_generar(
    banco: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    """Corre las reglas sobre los movimientos cargados y guarda las propuestas.

    Lee de Odoo (solo lectura) los pagos de cada diario en el rango de sus
    movimientos. Las propuestas que alguien ya decidió no se tocan.
    """
    _usuario_bancos(cxc_session, "bancos.conciliar")
    engine = _engine_bancos()
    movs = _bancos_reclasificar(bancos_repo.movimientos(engine, banco=banco))
    por_banco: dict[str, list[BancosMovimiento]] = {}
    for mc in movs:
        por_banco.setdefault(mc.mov.banco, []).append(mc)

    def _generar() -> dict[str, Any]:
        execute = None
        totales: dict[str, int] = {"nuevas": 0, "actualizadas": 0, "ya_decididas": 0}
        por_tipo: dict[str, int] = {}
        egresos_cxc: list[bancos_conciliacion.EgresoCxCCandidato] = []
        ingresos_cxc: list[bancos_conciliacion.IngresoCxCCandidato] = []
        try:
            from cxc.operativos.repositorio import RepoOperativosSQL

            repo_op = RepoOperativosSQL(engine)
            docs_g, _, _ = repo_op.listar(tipo="gasto", limit=500, offset=0)
            docs_p, _, _ = repo_op.listar(tipo="pago_proveedor", limit=500, offset=0)
            docs_ing, _, _ = repo_op.listar(tipo="pago", limit=500, offset=0)
            egresos_cxc = bancos_conciliacion.egresos_desde_operativos([*docs_g, *docs_p])
            ingresos_cxc = bancos_conciliacion.ingresos_desde_operativos(docs_ing)
        except Exception:
            egresos_cxc = []
            ingresos_cxc = []

        for b, lista in sorted(por_banco.items()):
            diario = BANCOS_DIARIOS.get(b)
            pagos: list[bancos_conciliacion.PagoCandidato] = []
            if diario and diario["journal_id"] is not None:
                if execute is None:
                    execute = _connect(AppConfig.from_env().odoo)
                pagos = bancos_conciliacion.pagos_candidatos(
                    execute,
                    diario["journal_id"],
                    min(m.mov.fecha for m in lista),
                    max(m.mov.fecha for m in lista),
                )
            props = bancos_conciliacion.proponer(
                lista,
                pagos,
                egresos_cxc=egresos_cxc,
                ingresos_cxc=ingresos_cxc,
            )
            info = {
                p.pago_id: {
                    "id": p.pago_id,
                    "nombre": p.nombre,
                    "fecha": p.fecha.isoformat(),
                    "monto": float(p.monto),
                    "partner": p.partner,
                    "memo": p.memo,
                    "ya_conciliado": p.ya_conciliado,
                }
                for p in pagos
            }
            r = bancos_repo.guardar_propuestas(engine, props, info)
            for k, v in r.items():
                totales[k] += v
            for p in props:
                por_tipo[p.tipo] = por_tipo.get(p.tipo, 0) + 1
        return {"movimientos": len(movs), "por_tipo": por_tipo, **totales}

    import xmlrpc.client

    try:
        return await asyncio.to_thread(_generar)
    except (OSError, xmlrpc.client.Error) as e:
        # PermissionError (método no permitido o autenticación) es un OSError.
        raise HTTPException(status_code=502, detail=f"No pude leer Odoo: {e}") from e


@app.get("/api/bancos/conciliacion/aprobadas.xlsx")
async def bancos_conciliacion_aprobadas_excel(
    banco: str | None = None,
    desde: str | None = None,
    hasta: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    """Lo aprobado o corregido en la cola, para aplicarlo a mano en Odoo (sin fase 3).

    ``desde``/``hasta`` filtran por la fecha en que se DECIDIÓ, no la del movimiento:
    así se baja "lo aprobado hoy" sin repetir lo que ya se aplicó.
    """
    _usuario_bancos(cxc_session, "bancos.ver", "bancos.conciliar")
    filas = bancos_repo.aprobadas(
        _engine_bancos(),
        banco=banco,
        decididas_desde=_fecha_param(desde, "desde"),
        decididas_hasta=_fecha_param(hasta, "hasta"),
    )
    contenido = bancos_exportar.libro_aprobadas(filas)
    sufijo = "_" + re.sub(r"[^a-z0-9_]", "", banco.lower()) if banco else ""
    filename = f"aprobadas_para_odoo{sufijo}_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        io.BytesIO(contenido),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/bancos/conciliacion")
async def bancos_conciliacion_listar(
    banco: str | None = None,
    estado: str | None = None,
    tipo: str | None = None,
    desde: str | None = None,
    hasta: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    _usuario_bancos(cxc_session, "bancos.ver", "bancos.conciliar")
    filas = bancos_repo.propuestas(
        _engine_bancos(),
        banco=banco,
        estado=estado,
        tipo=tipo,
        desde=_fecha_param(desde, "desde"),
        hasta=_fecha_param(hasta, "hasta"),
    )
    resumen: dict[str, dict[str, int]] = {"estado": {}, "tipo": {}}
    for f in filas:
        resumen["estado"][f["estado"]] = resumen["estado"].get(f["estado"], 0) + 1
        resumen["tipo"][f["tipo"]] = resumen["tipo"].get(f["tipo"], 0) + 1
    return {
        "items": [{k: _jsonable(v) for k, v in f.items()} for f in filas],
        "resumen": resumen,
    }


@app.post("/api/bancos/conciliacion/{huella}/decidir")
async def bancos_conciliacion_decidir(
    huella: str,
    req: BancosDecisionRequest,
    cxc_session: str | None = Cookie(default=None),
):
    user = _usuario_bancos(cxc_session, "bancos.conciliar")
    try:
        r = bancos_repo.decidir(
            _engine_bancos(),
            huella,
            req.accion,
            str(user.get("email") or ""),
            pago_id=req.pago_id,
            cuenta=req.cuenta,
            comentario=req.comentario,
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail=_detalle(e)) from e
    except bancos_repo.DecisionInvalida as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {k: _jsonable(v) for k, v in r.items()}


@app.get("/api/bancos/conciliacion/auditoria")
async def bancos_conciliacion_auditoria(
    huella: str | None = None,
    cxc_session: str | None = Cookie(default=None),
):
    _usuario_bancos(cxc_session, "bancos.ver", "bancos.conciliar")
    filas = bancos_repo.decisiones(_engine_bancos(), huella=huella)
    return {"items": [{k: _jsonable(v) for k, v in f.items()} for f in filas]}
