"""``PostgresRepository`` — implementación de ``Repository`` sobre Postgres.

Traduce cada método del repositorio a SQL vía SQLAlchemy Core, igual que
``SheetsRepository`` (``cxc.sheets.repository``) lo hace hoy para Sheets --
mismo contrato, mismo comportamiento observable (el motor de descuentos, el
sync incremental y el reconciliador no distinguen cuál de las dos
implementaciones están usando).

Diferencia clave de plomería respecto a Sheets: donde ``GspreadGateway``
necesita un merge parcial de columnas para no pisar campos editados a mano
(ver ``gateway.py``), acá un ``UPDATE``/``INSERT ... ON CONFLICT`` que solo
nombra las columnas que cada escritor posee ya tiene esa propiedad de forma
nativa -- no hace falta ningún truco adicional.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, and_, delete, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..engine.identidad_de_reglas import ORDEN_DE_BUSQUEDA
from ..models import (
    BandejaFacturacion,
    Cliente,
    Conciliacion,
    Condicion,
    DescuentoAplicado,
    DescuentoDiferencialCambiario,
    DescuentoMarcaCategoria,
    DescuentoProducto,
    DescuentoProntoPago,
    DescuentoRecompra,
    DescuentoVolumen,
    Entrega,
    EntregaLinea,
    EstadoBandeja,
    EstadoVinculacion,
    ExclusionRegla,
    Factura,
    Feriado,
    LineaFactura,
    LineaOrden,
    MetodoPago,
    Moneda,
    OrdenVenta,
    Pago,
    Producto,
    PromocionPrimeraCompra,
    ReglaRecurrencia,
    ResultadoConciliacion,
    SerieTasa,
    TipoBeneficio,
    TipoDescuento,
    TipoFeriado,
    TipoTasa,
    VentasTeorico,
    Vinculacion,
)
from ..repositories import Repository
from . import schema as t
from .engine import make_engine
from .invariantes import (
    Violacion,
    exigir,
    verificar_no_sobreaplica,
    verificar_teorico,
    verificar_vinculacion,
)

_META_LAST_SYNC = "last_sync"

# --- Defaults de diferencial cambiario -- mismos 3 que SheetsRepository
# usa cuando la tabla está vacía (ver sheets/repository.py). Se replican acá
# para que el motor de descuentos tenga las mismas reglas por defecto sin
# importar qué backend esté activo.
_DIFERENCIAL_DEFAULTS = [
    DescuentoDiferencialCambiario(
        regla_id="DIF_35_VES",
        tipo_diferencial="fijo_35_ves_usd",
        tipo_calculo="fijo",
        porcentaje_fijo=Decimal("0.35"),
        unidad_medida="USD",
        monedas_aplicables="USD",
        listas_aplicables="LISTAS_VES",
    ),
    DescuentoDiferencialCambiario(
        regla_id="DIF_EQUIPARAR",
        tipo_diferencial="equiparar_binance",
        tipo_calculo="variable",
        porcentaje_fijo=Decimal("0"),
        unidad_medida="USD",
        monedas_aplicables="*",
        listas_aplicables="LISTAS_VES",
    ),
]


def _dataclass_row(obj: Any) -> dict[str, Any]:
    """dataclass de cxc.models -> dict listo para SQLAlchemy: Decimal/date/
    bool tal cual, Enum como su .value -- válido porque en cada tabla de
    config el nombre de cada campo del dataclass coincide 1:1 con el nombre
    de columna (ver cxc.db.schema)."""
    from dataclasses import fields
    from enum import Enum

    out: dict[str, Any] = {}
    for f in fields(obj):
        val = getattr(obj, f.name)
        out[f.name] = val.value if isinstance(val, Enum) else val
    return out


def _upsert(conn: Any, table: Any, rows: list[dict[str, Any]], pk_cols: list[str]) -> None:
    """INSERT ... ON CONFLICT DO UPDATE, solo con las columnas presentes en

    ``rows`` -- un escritor que no conoce una columna (p.ej. el sync de
    Pagos no conoce ``recibido``) simplemente nunca la toca.

    En lotes de a lo sumo 5000 filas: Postgres limita una sentencia a
    65535 parámetros totales -- un solo INSERT multi-fila sin cotas
    revienta ("number of parameters must be between 0 and 65535") apenas
    una tabla crece lo suficiente (hallazgo real, agosto 2026: el primer
    sync de lineas_factura, con muchas más filas por documento que
    facturas/entregas, lo disparó de inmediato). 5000 filas es un margen
    amplio incluso para las tablas con más columnas de este esquema.
    """
    if not rows:
        return
    update_col_names = [col for col in rows[0] if col not in pk_cols]
    batch_size = 5000
    for i in range(0, len(rows), batch_size):
        batch = rows[i : i + batch_size]
        stmt = pg_insert(table).values(batch)
        if update_col_names:
            stmt = stmt.on_conflict_do_update(
                index_elements=pk_cols,
                set_={col: stmt.excluded[col] for col in update_col_names},
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=pk_cols)
        conn.execute(stmt)


class PostgresRepository(Repository):
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @classmethod
    def from_url(cls, database_url: str) -> PostgresRepository:
        return cls(make_engine(database_url))

    # --- SerieTasas (append-only) --------------------------------------------
    def last_serie_tasa(self) -> SerieTasa | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.serie_tasas).order_by(t.serie_tasas.c.timestamp.desc()).limit(1)
            ).first()
        return _row_to_serie(row) if row else None

    def append_serie_tasa(self, fila: SerieTasa) -> None:
        with self._engine.begin() as conn:
            conn.execute(insert(t.serie_tasas).values(**_serie_to_row(fila)))

    def trailing_failed_captures(self) -> int:
        """Cuenta capturas fallidas consecutivas desde la más reciente.

        Fase 4 (agosto 2026, plan de rendimiento del usuario): antes traía
        la tabla ENTERA (``serie_tasas`` crece indefinidamente, una fila
        por ciclo de scraping) solo para contar desde el principio -- ahora
        limita a las últimas 100 filas. Ninguna racha real de fallos
        consecutivos se acerca a ese número (el scraper alerta mucho antes
        -- ver ``_chequear_alerta``); si alguna vez lo hiciera, el conteo
        queda truncado a 100 en vez de reflejar la racha completa, un
        trade-off aceptable frente a escanear toda la tabla en cada ciclo.
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.serie_tasas).order_by(t.serie_tasas.c.timestamp.desc()).limit(100)
            ).all()
        count = 0
        for row in rows:
            if row.capturada_ok:
                break
            count += 1
        return count

    def serie_tasas_del_dia(self, fecha: date) -> list[SerieTasa]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.serie_tasas).where(
                    t.serie_tasas.c.timestamp >= datetime.combine(fecha, datetime.min.time()),
                    t.serie_tasas.c.timestamp < datetime.combine(fecha, datetime.max.time()),
                )
            ).all()
        return [_row_to_serie(r) for r in rows]

    # --- Cursor de sync (app_settings) ---------------------------------------
    def get_last_sync(self) -> datetime | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.app_settings.c.value).where(t.app_settings.c.key == _META_LAST_SYNC)
            ).first()
        return datetime.fromisoformat(row.value) if row and row.value else None

    def set_last_sync(self, cursor: datetime) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.app_settings,
                [{"key": _META_LAST_SYNC, "value": cursor.isoformat()}],
                ["key"],
            )

    # --- Configuración genérica (app_settings) --------------------------------
    def get_config(self, key: str) -> str | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.app_settings.c.value).where(t.app_settings.c.key == key)
            ).first()
        return row.value if row else None

    def set_config(self, key: str, value: str) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.app_settings, [{"key": key, "value": value}], ["key"])

    def all_config(self) -> dict[str, str]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.app_settings)).all()
        return {r.key: r.value for r in rows}

    # --- Usuarios de la plataforma ---------------------------------------------
    def get_usuario_plataforma(self, email: str) -> dict[str, str] | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.usuarios_plataforma).where(
                    t.usuarios_plataforma.c.email == email.strip().lower()
                )
            ).first()
        return _row_to_usuario(row) if row else None

    def all_usuarios_plataforma(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.usuarios_plataforma)).all()
        return [_row_to_usuario(r) for r in rows]

    def upsert_usuario_plataforma(self, row: dict[str, str]) -> None:
        pg_row = {
            "email": row["email"].strip().lower(),
            "nombre": row.get("nombre_odoo") or row.get("nombre") or "",
            "rol": row.get("rol") or "",
            "password_hash": row.get("password_hash") or None,
            "salt": row.get("salt") or None,
            "activo": str(row.get("activo", "TRUE")).strip().upper() != "FALSE",
            "fecha_registro": row.get("fecha_registro") or "",
        }
        with self._engine.begin() as conn:
            _upsert(conn, t.usuarios_plataforma, [pg_row], ["email"])

    # --- Espejo (upsert por PK, el sync es el único escritor) ---------------
    def upsert_clientes(self, filas: list[Cliente]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.clientes, [_cliente_to_row(c) for c in filas], ["cliente_id"])

    def upsert_ordenes(self, filas: list[OrdenVenta]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.ordenes_venta, [_orden_to_row(o) for o in filas], ["so_id"])

    def upsert_lineas(self, filas: list[LineaOrden]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.lineas_orden, [_linea_to_row(ln) for ln in filas], ["linea_id"])

    def delete_lineas(self, linea_ids: list[str]) -> None:
        if not linea_ids:
            return
        with self._engine.begin() as conn:
            conn.execute(t.lineas_orden.delete().where(t.lineas_orden.c.linea_id.in_(linea_ids)))

    def upsert_pagos(self, filas: list[Pago]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.pagos, [_pago_to_row(p) for p in filas], ["pago_id"])

    def upsert_pagos_proveedores_odoo(self, filas: list[dict[str, Any]]) -> None:
        if not filas:
            return
        norm: list[dict[str, Any]] = []
        ahora = datetime.now()
        for f in filas:
            fecha_p = f.get("fecha_pago")
            if isinstance(fecha_p, datetime):
                fecha_p = fecha_p.date()
            elif isinstance(fecha_p, str):
                fecha_p = date.fromisoformat(fecha_p[:10])
            norm.append(
                {
                    "pago_id": str(f["pago_id"]),
                    "numero_odoo": str(f.get("numero_odoo") or ""),
                    "partner_odoo_id": f.get("partner_odoo_id"),
                    "proveedor_nombre": str(f.get("proveedor_nombre") or ""),
                    "rif": str(f.get("rif") or ""),
                    "monto": Decimal(str(f.get("monto") or 0)),
                    "moneda": str(f.get("moneda") or "USD"),
                    "diario_id": f.get("diario_id"),
                    "diario_nombre": str(f.get("diario_nombre") or ""),
                    "referencia": str(f.get("referencia") or ""),
                    "fecha_pago": fecha_p or ahora.date(),
                    "estado_odoo": str(f.get("estado_odoo") or "posted"),
                    "reconciliado": bool(f.get("reconciliado")),
                    "move_id": f.get("move_id"),
                    "actualizado_en": f.get("actualizado_en") or ahora,
                }
            )
        with self._engine.begin() as conn:
            _upsert(conn, t.pagos_proveedores_odoo, norm, ["pago_id"])

    def all_pagos_proveedores_odoo(self) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.pagos_proveedores_odoo).order_by(
                    t.pagos_proveedores_odoo.c.fecha_pago.desc(),
                    t.pagos_proveedores_odoo.c.pago_id.desc(),
                )
            ).all()
        return [
            {
                "pago_id": str(r.pago_id),
                "numero_odoo": str(r.numero_odoo or ""),
                "partner_odoo_id": (
                    int(r.partner_odoo_id) if r.partner_odoo_id is not None else None
                ),
                "proveedor_nombre": str(r.proveedor_nombre or ""),
                "rif": str(r.rif or ""),
                "monto": float(r.monto) if r.monto is not None else 0.0,
                "moneda": str(r.moneda or "USD"),
                "diario_id": int(r.diario_id) if r.diario_id is not None else None,
                "diario_nombre": str(r.diario_nombre or ""),
                "referencia": str(r.referencia or ""),
                "fecha_pago": r.fecha_pago.isoformat() if r.fecha_pago else "",
                "estado_odoo": str(r.estado_odoo or "posted"),
                "reconciliado": bool(r.reconciliado),
                "move_id": int(r.move_id) if r.move_id is not None else None,
            }
            for r in rows
        ]

    def upsert_compras_gastos_odoo(self, filas: list[dict[str, Any]]) -> None:
        if not filas:
            return
        norm: list[dict[str, Any]] = []
        ahora = datetime.now()
        for f in filas:
            fecha_d = f.get("fecha_documento")
            if isinstance(fecha_d, datetime):
                fecha_d = fecha_d.date()
            elif isinstance(fecha_d, str):
                fecha_d = date.fromisoformat(fecha_d[:10])
            fecha_v = f.get("fecha_vencimiento")
            if isinstance(fecha_v, datetime):
                fecha_v = fecha_v.date()
            elif isinstance(fecha_v, str) and fecha_v.strip():
                fecha_v = date.fromisoformat(fecha_v.strip()[:10])
            elif not isinstance(fecha_v, date):
                fecha_v = None
            norm.append(
                {
                    "move_id": str(f["move_id"]),
                    "numero_odoo": str(f.get("numero_odoo") or ""),
                    "move_type": str(f.get("move_type") or "in_invoice"),
                    "tipo_cxc": str(f.get("tipo_cxc") or "factura_proveedor"),
                    "partner_odoo_id": f.get("partner_odoo_id"),
                    "proveedor_nombre": str(f.get("proveedor_nombre") or ""),
                    "rif": str(f.get("rif") or ""),
                    "monto_total": Decimal(str(f.get("monto_total") or 0)),
                    "moneda": str(f.get("moneda") or "VES"),
                    "diario_id": f.get("diario_id"),
                    "diario_nombre": str(f.get("diario_nombre") or ""),
                    "referencia": str(f.get("referencia") or ""),
                    "fecha_documento": fecha_d or ahora.date(),
                    "fecha_vencimiento": fecha_v,
                    "estado_odoo": str(f.get("estado_odoo") or "posted"),
                    "estado_pago": str(f.get("estado_pago") or ""),
                    "actualizado_en": f.get("actualizado_en") or ahora,
                }
            )
        with self._engine.begin() as conn:
            _upsert(conn, t.compras_gastos_odoo, norm, ["move_id"])

    def all_compras_gastos_odoo(self) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.compras_gastos_odoo).order_by(
                    t.compras_gastos_odoo.c.fecha_documento.desc(),
                    t.compras_gastos_odoo.c.move_id.desc(),
                )
            ).all()
        return [
            {
                "move_id": str(r.move_id),
                "numero_odoo": str(r.numero_odoo or ""),
                "move_type": str(r.move_type or "in_invoice"),
                "tipo_cxc": str(r.tipo_cxc or "factura_proveedor"),
                "partner_odoo_id": (
                    int(r.partner_odoo_id) if r.partner_odoo_id is not None else None
                ),
                "proveedor_nombre": str(r.proveedor_nombre or ""),
                "rif": str(r.rif or ""),
                "monto_total": float(r.monto_total) if r.monto_total is not None else 0.0,
                "moneda": str(r.moneda or "VES"),
                "diario_id": int(r.diario_id) if r.diario_id is not None else None,
                "diario_nombre": str(r.diario_nombre or ""),
                "referencia": str(r.referencia or ""),
                "fecha_documento": r.fecha_documento.isoformat() if r.fecha_documento else "",
                "fecha_vencimiento": (
                    r.fecha_vencimiento.isoformat()
                    if getattr(r, "fecha_vencimiento", None)
                    else ""
                ),
                "estado_odoo": str(r.estado_odoo or "posted"),
                "estado_pago": str(r.estado_pago or ""),
            }
            for r in rows
        ]

    def upsert_facturas(self, filas: list[Factura]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.facturas, [_factura_to_row(f) for f in filas], ["factura_id"])

    def all_facturas(self) -> list[Factura]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.facturas)).all()
        return [_row_to_factura(r) for r in rows]

    # --- Barrido de borrados ---------------------------------------------------
    # Lista blanca: solo tablas-espejo SIN dependientes de trabajo humano.
    _TABLAS_BARRIDO = {
        "pagos": ("pagos", "pago_id"),
        "facturas": ("facturas", "factura_id"),
        "lineas_factura": ("lineas_factura", "linea_id"),
        "lineas_entrega": ("lineas_entrega", "linea_id"),
    }

    def ids_espejo(self, tabla: str) -> set[str]:
        nombre, col = self._TABLAS_BARRIDO[tabla]
        tabla_sa = getattr(t, nombre)
        with self._engine.connect() as conn:
            return {str(r[0]) for r in conn.execute(select(tabla_sa.c[col])).all()}

    def borrar_espejo(self, tabla: str, ids: list[str]) -> int:
        nombre, col = self._TABLAS_BARRIDO[tabla]
        tabla_sa = getattr(t, nombre)
        borradas = 0
        with self._engine.begin() as conn:
            for i in range(0, len(ids), 500):
                lote = ids[i : i + 500]
                borradas += conn.execute(
                    tabla_sa.delete().where(tabla_sa.c[col].in_(lote))
                ).rowcount
        return borradas

    def pago_ids_con_vinculaciones(self, pago_ids: list[str]) -> set[str]:
        if not pago_ids:
            return set()
        with self._engine.connect() as conn:
            filas = conn.execute(
                select(t.vinculaciones.c.pago_id)
                .where(t.vinculaciones.c.pago_id.in_(pago_ids))
                .distinct()
            ).all()
        return {str(r[0]) for r in filas}

    def upsert_entregas(self, filas: list[Entrega]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.entregas, [_entrega_to_row(e) for e in filas], ["entrega_id"])

    def all_entregas(self) -> list[Entrega]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.entregas)).all()
        return [_row_to_entrega(r) for r in rows]

    def upsert_catalogo(self, filas: list[Producto]) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.catalogo, [_catalogo_to_row(p) for p in filas], ["producto_id"])

    def all_catalogo(self) -> list[Producto]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.catalogo)).all()
        return [_row_to_catalogo(r) for r in rows]

    def upsert_lineas_factura(self, filas: list[LineaFactura]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.lineas_factura,
                [_linea_factura_to_row(ln) for ln in filas],
                ["linea_id"],
            )

    def all_lineas_factura(self) -> list[LineaFactura]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.lineas_factura)).all()
        return [_row_to_linea_factura(r) for r in rows]

    def upsert_entregas_lineas(self, filas: list[EntregaLinea]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.lineas_entrega,
                [_entrega_linea_to_row(ln) for ln in filas],
                ["linea_id"],
            )

    def all_entregas_lineas(self) -> list[EntregaLinea]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.lineas_entrega)).all()
        return [_row_to_entrega_linea(r) for r in rows]

    # --- Lecturas para el motor -----------------------------------------------
    def get_cliente(self, cliente_id: str) -> Cliente | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.clientes).where(t.clientes.c.cliente_id == cliente_id)
            ).first()
        return _row_to_cliente(row) if row else None

    def all_clientes(self) -> list[Cliente]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.clientes)).all()
        return [_row_to_cliente(r) for r in rows]

    def get_orden(self, so_id: str) -> OrdenVenta | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.ordenes_venta).where(t.ordenes_venta.c.so_id == so_id)
            ).first()
        return _row_to_orden(row) if row else None

    def all_ordenes(self) -> list[OrdenVenta]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.ordenes_venta)).all()
        return [_row_to_orden(r) for r in rows]

    def lineas_de_orden(self, so_id: str) -> list[LineaOrden]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.lineas_orden).where(t.lineas_orden.c.so_id == so_id)).all()
        return [_row_to_linea(r) for r in rows]

    def all_lineas(self) -> list[LineaOrden]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.lineas_orden)).all()
        return [_row_to_linea(r) for r in rows]

    def get_pago(self, pago_id: str) -> Pago | None:
        with self._engine.connect() as conn:
            row = conn.execute(select(t.pagos).where(t.pagos.c.pago_id == pago_id)).first()
        return _row_to_pago(row) if row else None

    def all_pagos(self) -> list[Pago]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.pagos)).all()
        return [_row_to_pago(r) for r in rows]

    def all_pagos_full(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.pagos)).all()
        return [_row_to_pago_full(r) for r in rows]

    def marcar_pagos_recibido(
        self, pago_ids: list[str], numero_recibido: str, fecha_recibido: datetime, recibido_por: str
    ) -> list[dict[str, str]]:
        if not pago_ids:
            return []
        with self._engine.begin() as conn:
            conn.execute(
                update(t.pagos)
                .where(t.pagos.c.pago_id.in_(pago_ids))
                .values(
                    recibido=True,
                    numero_recibido=numero_recibido,
                    fecha_recibido=fecha_recibido,
                    recibido_por=recibido_por,
                )
            )
            rows = conn.execute(select(t.pagos).where(t.pagos.c.pago_id.in_(pago_ids))).all()
        return [_row_to_pago_full(r) for r in rows]

    def get_metodo_pago(self, metodo_id: str) -> MetodoPago | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.metodos_pago).where(t.metodos_pago.c.metodo_id == metodo_id)
            ).first()
        return _row_to_metodo(row) if row else None

    def add_metodo_pago(self, metodo: MetodoPago) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.metodos_pago,
                [
                    {
                        "metodo_id": metodo.metodo_id,
                        "nombre": metodo.nombre,
                        "moneda": metodo.moneda.value,
                        "tipo_tasa": metodo.tipo_tasa.value,
                        "es_contado": metodo.es_contado,
                    }
                ],
                ["metodo_id"],
            )

    def all_serie_tasas(self) -> list[SerieTasa]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.serie_tasas).order_by(t.serie_tasas.c.timestamp)).all()
        return [_row_to_serie(r) for r in rows]

    def vinculaciones_de_orden(self, so_id: str) -> list[Vinculacion]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.vinculaciones).where(t.vinculaciones.c.so_id == so_id)
            ).all()
        return [_row_to_vinc(r) for r in rows]

    def vinculaciones_de_pago(self, pago_id: str) -> list[Vinculacion]:
        """Las vinculaciones de un pago. Existe para la novena invariante.

        Se lee por pago y no filtrando ``all_vinculaciones()`` porque esto corre en
        cada escritura: con 1.466 filas, traerlas todas para mirar una sería el
        mismo N+1 que ya costó dieciocho minutos en otra pantalla.
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.vinculaciones).where(t.vinculaciones.c.pago_id == pago_id)
            ).all()
        return [_row_to_vinc(r) for r in rows]

    def all_vinculaciones(self) -> list[Vinculacion]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.vinculaciones)).all()
        return [_row_to_vinc(r) for r in rows]

    def update_vinculacion(self, vinc: Vinculacion) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.vinculaciones, [_vinc_to_row(vinc)], ["vinc_id"])

    def update_vinculaciones(self, vincs: list[Vinculacion]) -> None:
        if not vincs:
            return
        # Fase 2.2 del plan de blindaje: la base ya rechaza una fila imposible
        # con un CHECK, pero el error sale como un IntegrityError crudo a veinte
        # marcos de profundidad. Esto falla igual --no cambia qué se acepta--
        # diciendo QUÉ vinculación y con QUÉ valores. Ver ``db/invariantes.py``.
        exigir(f for _v, f in self._violaciones_del_lote(vincs))
        with self._engine.begin() as conn:
            _upsert(conn, t.vinculaciones, [_vinc_to_row(v) for v in vincs], ["vinc_id"])

    def update_vinculaciones_omitiendo_invalidas(
        self, vincs: list[Vinculacion]
    ) -> list[tuple[Vinculacion, Violacion]]:
        """Escribe las que pasan las invariantes; devuelve las que no, con su motivo.

        Para los lotes del demonio (el motor y la resincronización con Odoo),
        que escriben cientos de filas de una. Con la versión estricta, UNA fila
        que viole la novena invariante tumbaba el lote entero -- el 12-sep-2026
        el banco de escenarios lo mostró: diez pagos ya sobreaplicados en Odoo
        dejaban sin escribir todas las vinculaciones de cada ciclo. Acá la fila
        que viola se omite (queda en la base como estaba) y el llamador decide
        cómo avisar; las demás se escriben.
        """
        if not vincs:
            return []
        rechazadas = self._violaciones_del_lote(vincs)
        ids_rechazados = {str(v.vinc_id) for v, _f in rechazadas}
        buenas = [v for v in vincs if str(v.vinc_id) not in ids_rechazados]
        if buenas:
            with self._engine.begin() as conn:
                _upsert(conn, t.vinculaciones, [_vinc_to_row(v) for v in buenas], ["vinc_id"])
        return rechazadas

    def _violaciones_del_lote(
        self, vincs: list[Vinculacion]
    ) -> list[tuple[Vinculacion, Violacion]]:
        """Las invariantes por fila y la de suma, sin escribir nada."""
        fallas: list[tuple[Vinculacion, Violacion]] = [
            (v, f) for v in vincs for f in verificar_vinculacion(v)
        ]
        # La novena invariante (11-sep-2026): las vinculaciones de un pago no
        # pueden sumar más que el pago. No es un CHECK porque habla de la suma de
        # varias filas, así que se comprueba acá.
        #
        # Sólo impide que el exceso CREZCA: los diez pagos que ya están
        # sobreaplicados en producción -- 1.269,25 USD -- se pueden reescribir
        # iguales o menores, no corregirlos ni agrandarlos. Corregirlos mueve
        # montos y es decisión del usuario.
        # Ver ``db/invariantes.py::verificar_no_sobreaplica``.
        for pago_id in {str(v.pago_id) for v in vincs if getattr(v, "pago_id", None)}:
            pago = self.get_pago(pago_id)
            if pago is None:
                continue
            # Todas, de cualquier estado: es el mismo universo que suma
            # ``_detectar_vinculaciones_sobreaplicadas``, para que el detector y la
            # invariante no puedan discrepar sobre el mismo pago.
            existentes = self.vinculaciones_de_pago(pago_id)
            nuevas = [v for v in vincs if str(v.pago_id) == pago_id]
            # Cada fila del lote se compara contra el estado que tendría la base
            # con las anteriores del lote ya aplicadas; la versión vieja de la
            # propia fila sigue en ``acumuladas`` para que la invariante sepa
            # cuánto sumaba el pago antes.
            acumuladas: list[Vinculacion] = list(existentes)
            for nueva in nuevas:
                fallas.extend(
                    (nueva, f) for f in verificar_no_sobreaplica(nueva, acumuladas, pago.monto)
                )
                acumuladas = [v for v in acumuladas if str(v.vinc_id) != str(nueva.vinc_id)]
                acumuladas.append(nueva)
        return fallas

    def delete_vinculaciones(self, vinc_ids: list[str]) -> int:
        if not vinc_ids:
            return 0
        with self._engine.begin() as conn:
            result = conn.execute(
                t.vinculaciones.delete().where(t.vinculaciones.c.vinc_id.in_(vinc_ids))
            )
        return int(result.rowcount or 0)

    # --- Reglas de descuento (config, solo lectura en esta fase) -------------
    def descuentos_marca_categoria(self) -> list[DescuentoMarcaCategoria]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_pronto_pago)).all()
        return [_row_to_pronto_pago(r) for r in rows]

    def append_descuento_pronto_pago(self, regla: DescuentoMarcaCategoria) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.descuentos_pronto_pago, [_dataclass_row(regla)], ["regla_id"])

    def descuentos_volumen(self) -> list[DescuentoVolumen]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_volumen)).all()
        return [_row_to_volumen(r) for r in rows]

    def append_descuento_volumen(self, regla: DescuentoVolumen) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.descuentos_volumen, [_dataclass_row(regla)], ["regla_id"])

    def descuentos_recompra(self) -> list[DescuentoRecompra]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_recompra)).all()
        return [_row_to_recompra(r) for r in rows]

    def append_descuento_recompra(self, regla: DescuentoRecompra) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.descuentos_recompra, [_dataclass_row(regla)], ["regla_id"])

    def descuentos_diferencial_cambiario(self) -> list[DescuentoDiferencialCambiario]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_diferencial_cambiario)).all()
        if not rows:
            return list(_DIFERENCIAL_DEFAULTS)
        return [_row_to_diferencial(r) for r in rows]

    def append_descuento_diferencial_cambiario(self, regla: DescuentoDiferencialCambiario) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.descuentos_diferencial_cambiario, [_dataclass_row(regla)], ["regla_id"])

    def descuentos_producto(self) -> list[DescuentoProducto]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_producto)).all()
        return [_row_to_producto(r) for r in rows]

    def append_descuento_producto(self, regla: DescuentoProducto) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.descuentos_producto, [_dataclass_row(regla)], ["regla_id"])

    def reglas_recurrencia(self) -> list[ReglaRecurrencia]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.reglas_recurrencia)).all()
        return [_row_to_regla_recurrencia(r) for r in rows]

    def set_regla_recurrencia_porcentaje(self, condicion: str, valor: Decimal) -> None:
        with self._engine.begin() as conn:
            result = conn.execute(
                update(t.reglas_recurrencia)
                .where(t.reglas_recurrencia.c.condicion == condicion)
                .values(valor=valor)
            )
            if result.rowcount == 0:
                conn.execute(
                    insert(t.reglas_recurrencia).values(
                        condicion=condicion,
                        tipo_beneficio=TipoBeneficio.PORCENTAJE.value,
                        valor=valor,
                        vigencia_desde=date.today(),
                        activo=True,
                    )
                )

    def promociones_primera_compra(self) -> list[PromocionPrimeraCompra]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.promocion_primera_compra)).all()
        return [_row_to_promocion(r) for r in rows]

    def append_promocion_primera_compra(self, regla: PromocionPrimeraCompra) -> None:
        with self._engine.begin() as conn:
            _upsert(conn, t.promocion_primera_compra, [_dataclass_row(regla)], ["regla_id"])

    _REGLA_TABLAS = {
        "DescuentosRecompra": "descuentos_recompra",
        "DescuentosProntoPago": "descuentos_pronto_pago",
        "DescuentosMarcaCategoria": "descuentos_pronto_pago",
        "DescuentosVolumen": "descuentos_volumen",
        "PromocionPrimeraCompra": "promocion_primera_compra",
        "DescuentosProducto": "descuentos_producto",
        "DescuentosDiferencialCambiario": "descuentos_diferencial_cambiario",
    }

    def _regla_table(self, tabla: str) -> Any:
        table_name = self._REGLA_TABLAS.get(tabla)
        return getattr(t, table_name) if table_name else None

    def delete_regla(self, tabla: str, regla_id: str) -> bool:
        table = self._regla_table(tabla)
        if table is None:
            return False
        with self._engine.begin() as conn:
            result = conn.execute(delete(table).where(table.c.regla_id == regla_id))
        return bool(result.rowcount)

    def set_regla_activo(self, tabla: str, regla_id: str, activo: bool) -> bool:
        table = self._regla_table(tabla)
        if table is None:
            return False
        with self._engine.begin() as conn:
            result = conn.execute(
                update(table).where(table.c.regla_id == regla_id).values(activo=activo)
            )
        return bool(result.rowcount)

    def tablas_con_regla(self, regla_id: str) -> list[str]:
        encontradas = []
        with self._engine.connect() as conn:
            for tabla in ORDEN_DE_BUSQUEDA:
                table = self._regla_table(tabla)
                if table is None:
                    continue
                existe = conn.execute(
                    select(table.c.regla_id).where(table.c.regla_id == regla_id).limit(1)
                ).first()
                if existe is not None:
                    encontradas.append(tabla)
        return encontradas

    def all_decisiones_comerciales(self) -> dict[str, dict[str, str]]:
        """``so_id`` -> decision comercial documentada (ver ``schema.decisiones_comerciales``)."""
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.decisiones_comerciales)).all()
        return {
            r.so_id: {
                "so_id": r.so_id,
                "motivo": r.motivo,
                "marcado_por": r.marcado_por,
                "timestamp_marcado": r.timestamp_marcado,
            }
            for r in rows
        }

    def append_decision_comercial(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.decisiones_comerciales,
                [
                    {
                        "so_id": row["so_id"],
                        "motivo": row.get("motivo", ""),
                        "marcado_por": row.get("marcado_por", ""),
                        "timestamp_marcado": row.get("timestamp_marcado", ""),
                    }
                ],
                ["so_id"],
            )

    def delete_decision_comercial(self, so_id: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                t.decisiones_comerciales.delete().where(t.decisiones_comerciales.c.so_id == so_id)
            )

    def all_descuentos_no_otorgados(self) -> dict[str, dict[str, str]]:
        """``so_id`` -> quién marcó que ese descuento NO se le dio al cliente.

        Ver ``schema.descuentos_no_otorgados``: el descuento se asume
        comprometido por defecto y esto registra las excepciones.
        """
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_no_otorgados)).all()
        return {
            r.so_id: {
                "so_id": r.so_id,
                "motivo": r.motivo,
                "marcado_por": r.marcado_por,
                "timestamp_marcado": r.timestamp_marcado,
            }
            for r in rows
        }

    def append_descuento_no_otorgado(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.descuentos_no_otorgados,
                [
                    {
                        "so_id": row["so_id"],
                        "motivo": row.get("motivo", ""),
                        "marcado_por": row.get("marcado_por", ""),
                        "timestamp_marcado": row.get("timestamp_marcado", ""),
                    }
                ],
                ["so_id"],
            )

    def delete_descuento_no_otorgado(self, so_id: str) -> None:
        """Revierte la marca: el descuento vuelve a contar como comprometido."""
        with self._engine.begin() as conn:
            conn.execute(
                t.descuentos_no_otorgados.delete().where(t.descuentos_no_otorgados.c.so_id == so_id)
            )

    def all_discrepancias_aceptadas(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.discrepancias_aceptadas)).all()
        return [
            {
                "discrepancia_id": r.discrepancia_id,
                "so_id": r.so_id,
                "factura_id": r.factura_id,
                "tipo_discrepancia": r.tipo_discrepancia,
                "huella": r.huella,
                "detalle": r.detalle,
                "motivo_aceptacion": r.motivo_aceptacion,
                "aprobado_por": r.aprobado_por,
                "timestamp_aprobacion": r.timestamp_aprobacion.isoformat(),
            }
            for r in rows
        ]

    def append_discrepancia_aceptada(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.discrepancias_aceptadas,
                [
                    {
                        "discrepancia_id": row["discrepancia_id"],
                        "so_id": row.get("so_id", ""),
                        "factura_id": row.get("factura_id", ""),
                        "tipo_discrepancia": row.get("tipo_discrepancia", ""),
                        "huella": row.get("huella", ""),
                        "detalle": row.get("detalle", ""),
                        "motivo_aceptacion": row.get("motivo_aceptacion", ""),
                        "aprobado_por": row.get("aprobado_por", ""),
                        "timestamp_aprobacion": datetime.fromisoformat(row["timestamp_aprobacion"])
                        if row.get("timestamp_aprobacion")
                        else datetime.now(),
                    }
                ],
                ["discrepancia_id"],
            )

    def all_auditoria(self) -> list[dict[str, Any]]:
        """Fase de consolidación (agosto 2026) -- hallazgo real: la tabla

        ``bandeja_auditoria`` existe en el esquema desde el inicio, pero
        estos 3 métodos nunca se implementaron aquí (solo en
        ``SheetsRepository``) -- en Postgres, ``GET /api/auditoria-
        descuentos`` y la persistencia de sobre-descuentos silenciosamente
        no hacían nada (guardas ``hasattr(repo, ...)`` en ``web/app.py``).
        """
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.bandeja_auditoria)).all()
        return [
            {
                "audit_id": r.audit_id,
                "so_id": r.so_id,
                "pago_id": r.pago_id or "",
                "tipo_auditoria": r.tipo_auditoria,
                "motor_calcula_usd": str(r.motor_calcula_usd)
                if r.motor_calcula_usd is not None
                else "",
                "odoo_registrado_usd": str(r.odoo_registrado_usd)
                if r.odoo_registrado_usd is not None
                else "",
                "diferencia_usd": str(r.diferencia_usd) if r.diferencia_usd is not None else "",
                "detalle_odoo": r.detalle_odoo,
                "detalle_motor": r.detalle_motor,
                "estado": r.estado,
                "revisado_por": r.revisado_por or "",
                "timestamp_audit": r.timestamp_audit.isoformat() if r.timestamp_audit else "",
            }
            for r in rows
        ]

    def append_auditoria_rows(self, filas: list[dict[str, Any]]) -> None:
        if not filas:
            return
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.bandeja_auditoria,
                [
                    {
                        "audit_id": f["audit_id"],
                        "so_id": f.get("so_id", ""),
                        "pago_id": f.get("pago_id") or None,
                        "tipo_auditoria": f.get("tipo_auditoria", ""),
                        "motor_calcula_usd": f.get("motor_calcula_usd"),
                        "odoo_registrado_usd": f.get("odoo_registrado_usd"),
                        "diferencia_usd": f.get("diferencia_usd"),
                        "detalle_odoo": f.get("detalle_odoo", ""),
                        "detalle_motor": f.get("detalle_motor", ""),
                        "estado": f.get("estado") or "pendiente",
                        "revisado_por": f.get("revisado_por", ""),
                        "timestamp_audit": (
                            datetime.fromisoformat(f["timestamp_audit"])
                            if isinstance(f.get("timestamp_audit"), str)
                            and f.get("timestamp_audit")
                            else datetime.now()
                        ),
                    }
                    for f in filas
                ],
                ["audit_id"],
            )

    def update_auditoria_estado(self, audit_id: str, estado: str, revisado_por: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                update(t.bandeja_auditoria)
                .where(t.bandeja_auditoria.c.audit_id == audit_id)
                .values(estado=estado, revisado_por=revisado_por)
            )

    def delete_auditoria_rows(self, audit_ids: list[str]) -> None:
        if not audit_ids:
            return
        with self._engine.begin() as conn:
            conn.execute(
                delete(t.bandeja_auditoria).where(t.bandeja_auditoria.c.audit_id.in_(audit_ids))
            )

    def all_listas_precios_historicas(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.listas_precios_historicas)).all()
        return [
            {
                "codigo": r.codigo,
                "producto_nombre": r.producto_nombre,
                "precio_usd": str(r.precio_usd),
                "precio_bcv_euro": str(r.precio_bcv_euro),
                "producto_id_odoo": str(r.producto_id_odoo) if r.producto_id_odoo else "",
            }
            for r in rows
        ]

    def replace_listas_precios_historicas(self, rows: list[dict[str, str]]) -> None:
        with self._engine.begin() as conn:
            conn.execute(delete(t.listas_precios_historicas))
            if rows:
                conn.execute(
                    insert(t.listas_precios_historicas),
                    [
                        {
                            "codigo": r.get("codigo") or "",
                            "producto_nombre": r.get("producto_nombre") or "",
                            "precio_usd": r.get("precio_usd") or "0",
                            "precio_bcv_euro": r.get("precio_bcv_euro") or "0",
                            "producto_id_odoo": int(r["producto_id_odoo"])
                            if r.get("producto_id_odoo")
                            else None,
                        }
                        for r in rows
                    ],
                )

    def all_tasas_historicas_auditoria(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(t.tasas_historicas_auditoria).order_by(t.tasas_historicas_auditoria.c.fecha)
            ).all()
        return [_row_to_tasa_historica(r) for r in rows]

    def replace_tasas_historicas_auditoria(self, rows: list[dict[str, str]]) -> None:
        with self._engine.begin() as conn:
            conn.execute(delete(t.tasas_historicas_auditoria))
            if rows:
                conn.execute(
                    insert(t.tasas_historicas_auditoria),
                    [
                        {
                            "fecha": date.fromisoformat(str(r["fecha"])[:10]),
                            "tasa_bcv_usd": r.get("tasa_bcv_usd") or None,
                            "tasa_bcv_euro": r.get("tasa_bcv_euro") or None,
                            "tasa_binance_promedio_diario": r.get("tasa_binance_promedio_diario")
                            or None,
                            "diferencial_bcv_binance_pct": r.get("diferencial_bcv_binance_pct")
                            or "",
                            "fuente": r.get("fuente") or "",
                            "notas": r.get("notas") or "",
                        }
                        for r in rows
                    ],
                )

    def upsert_tasa_historica_auditoria(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.tasas_historicas_auditoria,
                [
                    {
                        "fecha": date.fromisoformat(str(row["fecha"])[:10]),
                        "tasa_bcv_usd": row.get("tasa_bcv_usd") or None,
                        "tasa_bcv_euro": row.get("tasa_bcv_euro") or None,
                        "tasa_binance_promedio_diario": row.get("tasa_binance_promedio_diario")
                        or None,
                        "diferencial_bcv_binance_pct": row.get("diferencial_bcv_binance_pct") or "",
                        "fuente": row.get("fuente") or "",
                        "notas": row.get("notas") or "",
                    }
                ],
                ["fecha"],
            )

    def all_pagos_huerfanos_cerrados(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.pagos_huerfanos_cerrados)).all()
        return [
            {
                "pago_id": r.pago_id,
                "motivo": r.motivo or "",
                "cerrado_por": r.cerrado_por or "",
                "timestamp_cierre": r.timestamp_cierre.isoformat(),
            }
            for r in rows
        ]

    def upsert_pago_huerfano_cerrado(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.pagos_huerfanos_cerrados,
                [
                    {
                        "pago_id": row["pago_id"],
                        "motivo": row.get("motivo") or "",
                        "cerrado_por": row.get("cerrado_por") or "",
                        "timestamp_cierre": datetime.fromisoformat(row["timestamp_cierre"]),
                    }
                ],
                ["pago_id"],
            )

    def all_pagos_tasa_binance_override(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.pagos_tasa_binance_override)).all()
        return [
            {
                "pago_id": r.pago_id,
                "tasa_binance": str(r.tasa_binance),
                "editado_por": r.editado_por or "",
                "timestamp_edicion": r.timestamp_edicion.isoformat(),
            }
            for r in rows
        ]

    def upsert_pago_tasa_binance_override(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.pagos_tasa_binance_override,
                [
                    {
                        "pago_id": row["pago_id"],
                        "tasa_binance": row["tasa_binance"],
                        "editado_por": row.get("editado_por") or "",
                        "timestamp_edicion": datetime.fromisoformat(row["timestamp_edicion"]),
                    }
                ],
                ["pago_id"],
            )

    def all_descuentos_sistema_aprobados(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.descuentos_sistema_aprobados)).all()
        return [
            {
                "so_id": r.so_id,
                "monto": str(r.monto),
                "motivo": r.motivo or "",
                "aprobado_por": r.aprobado_por or "",
                "timestamp_aprobacion": r.timestamp_aprobacion.isoformat(),
                "activo": "true" if r.activo else "false",
            }
            for r in rows
        ]

    def upsert_descuento_sistema_aprobado(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.descuentos_sistema_aprobados,
                [
                    {
                        "so_id": row["so_id"],
                        "monto": Decimal(str(row.get("monto") or "0")),
                        "motivo": row.get("motivo") or "",
                        "aprobado_por": row.get("aprobado_por") or "",
                        "timestamp_aprobacion": datetime.fromisoformat(row["timestamp_aprobacion"]),
                        "activo": str(row.get("activo", "true")).strip().lower()
                        not in ("false", "0", "no"),
                    }
                ],
                ["so_id"],
            )

    def all_reglas_dias_credito_volumen(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.reglas_dias_credito_volumen)).all()
        return [
            {
                "regla_id": r.regla_id,
                "litros_minimo": str(r.litros_minimo),
                "litros_maximo": str(r.litros_maximo) if r.litros_maximo is not None else "",
                "dias_credito_max": str(r.dias_credito_max),
                "descripcion": r.descripcion or "",
                "activo": "true" if r.activo else "false",
            }
            for r in rows
        ]

    def upsert_regla_dias_credito_volumen(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.reglas_dias_credito_volumen,
                [
                    {
                        "regla_id": row["regla_id"],
                        "litros_minimo": Decimal(str(row.get("litros_minimo") or "0")),
                        "litros_maximo": Decimal(str(row["litros_maximo"]))
                        if row.get("litros_maximo")
                        else None,
                        "dias_credito_max": int(row["dias_credito_max"]),
                        "descripcion": row.get("descripcion") or "",
                        "activo": str(row.get("activo", "true")).strip().lower()
                        not in ("false", "0", "no"),
                    }
                ],
                ["regla_id"],
            )

    def all_vendedores(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.vendedores)).all()
        return [
            {
                "vendedor_email": r.vendedor_email,
                "nombre": r.nombre or "",
                "es_industrial": "true" if r.es_industrial else "false",
            }
            for r in rows
        ]

    def upsert_vendedor(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.vendedores,
                [
                    {
                        "vendedor_email": row["vendedor_email"],
                        "nombre": row.get("nombre") or "",
                        "es_industrial": str(row.get("es_industrial", "false")).strip().lower()
                        not in ("false", "0", "no"),
                    }
                ],
                ["vendedor_email"],
            )

    def all_clasificaciones_clientes(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.clasificacion_clientes)).all()
        return [
            {
                "cliente_id": r.cliente_id,
                "es_industrial": "true" if r.es_industrial else "false",
                "motivo": r.motivo or "",
                "marcado_por": r.marcado_por or "",
                "timestamp_marcado": r.timestamp_marcado or "",
            }
            for r in rows
        ]

    def upsert_clasificacion_cliente(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.clasificacion_clientes,
                [
                    {
                        "cliente_id": row["cliente_id"],
                        "es_industrial": str(row.get("es_industrial", "false")).strip().lower()
                        not in ("false", "0", "no"),
                        "motivo": row.get("motivo") or "",
                        "marcado_por": row.get("marcado_por") or "",
                        "timestamp_marcado": row.get("timestamp_marcado") or "",
                    }
                ],
                ["cliente_id"],
            )

    def all_api_keys(self) -> list[dict[str, str]]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.api_keys)).all()
        return [
            {
                "key_id": r.key_id,
                "nombre": r.nombre or "",
                "key_hash": r.key_hash,
                "creado_por": r.creado_por or "",
                "fecha_creacion": r.fecha_creacion or "",
                "activo": "true" if r.activo else "false",
                "ultimo_uso": r.ultimo_uso or "",
            }
            for r in rows
        ]

    def upsert_api_key(self, row: dict[str, str]) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.api_keys,
                [
                    {
                        "key_id": row["key_id"],
                        "nombre": row.get("nombre") or "",
                        "key_hash": row["key_hash"],
                        "creado_por": row.get("creado_por") or "",
                        "fecha_creacion": row.get("fecha_creacion") or "",
                        "activo": str(row.get("activo", "true")).strip().lower()
                        not in ("false", "0", "no"),
                        "ultimo_uso": row.get("ultimo_uso") or None,
                    }
                ],
                ["key_id"],
            )

    def feriados(self) -> list[Feriado]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.feriados)).all()
        return [_row_to_feriado(r) for r in rows]

    def append_feriado(self, feriado: Feriado) -> None:
        with self._engine.begin() as conn:
            _upsert(
                conn,
                t.feriados,
                [
                    {
                        "fecha": feriado.fecha,
                        "descripcion": feriado.descripcion,
                        "tipo": feriado.tipo.value,
                    }
                ],
                ["fecha"],
            )

    def exclusiones(self) -> list[ExclusionRegla]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.exclusiones)).all()
        return [_row_to_exclusion(r) for r in rows]

    def save_exclusion(self, rule: ExclusionRegla) -> None:
        with self._engine.begin() as conn:
            existing = conn.execute(
                select(t.exclusiones.c.id).where(
                    or_(
                        and_(
                            t.exclusiones.c.regla_tipo_a == rule.regla_tipo_a,
                            t.exclusiones.c.regla_tipo_b == rule.regla_tipo_b,
                        ),
                        and_(
                            t.exclusiones.c.regla_tipo_a == rule.regla_tipo_b,
                            t.exclusiones.c.regla_tipo_b == rule.regla_tipo_a,
                        ),
                    )
                )
            ).first()
            if existing:
                conn.execute(
                    update(t.exclusiones)
                    .where(t.exclusiones.c.id == existing.id)
                    .values(
                        regla_tipo_a=rule.regla_tipo_a,
                        regla_tipo_b=rule.regla_tipo_b,
                        activo=rule.activo,
                        modo_resolucion=getattr(rule, "modo_resolucion", "mayor_monto")
                        or "mayor_monto",
                    )
                )
            else:
                conn.execute(
                    insert(t.exclusiones).values(
                        regla_tipo_a=rule.regla_tipo_a,
                        regla_tipo_b=rule.regla_tipo_b,
                        activo=rule.activo,
                        modo_resolucion=getattr(rule, "modo_resolucion", "mayor_monto")
                        or "mayor_monto",
                    )
                )

    def delete_exclusion(self, regla_tipo_a: str, regla_tipo_b: str) -> bool:
        with self._engine.begin() as conn:
            res = conn.execute(
                delete(t.exclusiones).where(
                    or_(
                        and_(
                            t.exclusiones.c.regla_tipo_a == regla_tipo_a,
                            t.exclusiones.c.regla_tipo_b == regla_tipo_b,
                        ),
                        and_(
                            t.exclusiones.c.regla_tipo_a == regla_tipo_b,
                            t.exclusiones.c.regla_tipo_b == regla_tipo_a,
                        ),
                    )
                )
            )
            return bool(res.rowcount)

    # --- Bandeja de facturación (salida del motor) ---------------------------
    def upsert_bandeja(self, fila: BandejaFacturacion) -> None:
        self.upsert_bandejas([fila])

    def upsert_bandejas(self, filas: list[BandejaFacturacion]) -> None:
        if not filas:
            return
        with self._engine.begin() as conn:
            _upsert(conn, t.bandeja_facturacion, [_bandeja_to_row(b) for b in filas], ["so_id"])
            for b in filas:
                conn.execute(
                    delete(t.descuento_aplicado).where(t.descuento_aplicado.c.so_id == b.so_id)
                )
                if b.descuentos_detalle:
                    conn.execute(
                        insert(t.descuento_aplicado),
                        [
                            {
                                "so_id": b.so_id,
                                "origen": d.origen,
                                "descripcion": d.descripcion,
                                "monto": d.monto,
                                "regla_id": d.regla_id,
                                "porcentaje": d.porcentaje,
                                "base": d.base,
                                "componentes": (
                                    json.dumps(d.componentes, default=str) if d.componentes else ""
                                ),
                            }
                            for d in b.descuentos_detalle
                        ],
                    )

    def get_bandeja(self, so_id: str) -> BandejaFacturacion | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.bandeja_facturacion).where(t.bandeja_facturacion.c.so_id == so_id)
            ).first()
            if not row:
                return None
            descuentos = conn.execute(
                select(t.descuento_aplicado).where(t.descuento_aplicado.c.so_id == so_id)
            ).all()
        return _row_to_bandeja(row, [_row_to_descuento_aplicado(d) for d in descuentos])

    def all_bandeja(self) -> list[BandejaFacturacion]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.bandeja_facturacion)).all()
            all_descuentos = conn.execute(select(t.descuento_aplicado)).all()
        descuentos_por_so: dict[str, list[DescuentoAplicado]] = {}
        for d in all_descuentos:
            descuentos_por_so.setdefault(d.so_id, []).append(_row_to_descuento_aplicado(d))
        return [_row_to_bandeja(r, descuentos_por_so.get(r.so_id, [])) for r in rows]

    # --- Teóricos de Ventas (Fase 10) -----------------------------------------
    def upsert_ventas_teorico(self, fila: VentasTeorico) -> None:
        exigir(verificar_teorico(fila))
        with self._engine.begin() as conn:
            _upsert(conn, t.ventas_teoricos, [_dataclass_row(fila)], ["so_id"])

    def get_ventas_teorico(self, so_id: str) -> VentasTeorico | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(t.ventas_teoricos).where(t.ventas_teoricos.c.so_id == so_id)
            ).first()
        return _row_to_ventas_teorico(row) if row else None

    def all_ventas_teoricos(self) -> list[VentasTeorico]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.ventas_teoricos)).all()
        return [_row_to_ventas_teorico(r) for r in rows]

    # --- Conciliación ----------------------------------------------------------
    def upsert_conciliacion(self, fila: Conciliacion) -> None:
        self.upsert_conciliaciones([fila])

    def upsert_conciliaciones(self, filas: list[Conciliacion]) -> None:
        if not filas:
            return
        with self._engine.begin() as conn:
            _upsert(conn, t.conciliacion, [_conciliacion_to_row(c) for c in filas], ["so_id"])

    def all_conciliaciones(self) -> list[Conciliacion]:
        with self._engine.connect() as conn:
            rows = conn.execute(select(t.conciliacion)).all()
        return [_row_to_conciliacion(r) for r in rows]


# --- Mapeo fila <-> dataclass (un par por tabla, espejo de cxc.sheets.serde) --


def _cliente_to_row(c: Cliente) -> dict[str, Any]:
    return {
        "cliente_id": c.cliente_id,
        "nombre": c.nombre,
        "vendedor_email": c.vendedor_email,
        "wh_iva_agent": c.wh_iva_agent,
        "wh_iva_rate": Decimal(str(c.wh_iva_rate)),
    }


def _row_to_cliente(r: Any) -> Cliente:
    return Cliente(
        cliente_id=r.cliente_id,
        nombre=r.nombre,
        vendedor_email=r.vendedor_email,
        wh_iva_agent=r.wh_iva_agent,
        wh_iva_rate=float(r.wh_iva_rate),
    )


def _orden_to_row(o: OrdenVenta) -> dict[str, Any]:
    return {
        "so_id": o.so_id,
        "cliente_id": o.cliente_id,
        "fecha": o.fecha,
        "fecha_entrega": o.fecha_entrega,
        "monto_total": o.monto_total,
        "lista_precios": o.lista_precios,
        "vendedor_email": o.vendedor_email,
        "es_primera_compra": o.es_primera_compra,
        "facturada": o.facturada,
        "factura_id": o.factura_id,
        "monto_facturado": o.monto_facturado,
        "estado_orden": o.estado_orden,
        "estado_entrega": o.estado_entrega,
        "entregada_completa": o.entregada_completa,
        "tiene_devolucion": o.tiene_devolucion,
        "dias_credito": o.dias_credito,
        "odoo_order_id": o.odoo_order_id,
    }


def _row_to_orden(r: Any) -> OrdenVenta:
    raw_oid = getattr(r, "odoo_order_id", None)
    return OrdenVenta(
        so_id=r.so_id,
        cliente_id=r.cliente_id,
        fecha=r.fecha,
        fecha_entrega=r.fecha_entrega,
        monto_total=r.monto_total,
        lista_precios=r.lista_precios,
        vendedor_email=r.vendedor_email,
        es_primera_compra=r.es_primera_compra,
        facturada=r.facturada,
        factura_id=r.factura_id,
        monto_facturado=r.monto_facturado,
        estado_orden=r.estado_orden,
        estado_entrega=r.estado_entrega,
        entregada_completa=r.entregada_completa,
        tiene_devolucion=r.tiene_devolucion,
        dias_credito=getattr(r, "dias_credito", 0) or 0,
        odoo_order_id=int(raw_oid) if raw_oid is not None else None,
    )


def _factura_to_row(f: Factura) -> dict[str, Any]:
    return {
        "factura_id": f.factura_id,
        "numero": f.numero,
        "so_id": f.so_id,
        "move_type": f.move_type,
        "es_nota_debito": f.es_nota_debito,
        "fecha": f.fecha,
        "moneda": f.moneda,
        "monto_total": f.monto_total,
        "monto_sin_impuestos": f.monto_sin_impuestos,
        "estado": f.estado,
        "factura_origen_id": f.factura_origen_id,
        "monto_total_signed_usd": f.monto_total_signed_usd,
        "monto_sin_impuestos_signed_usd": f.monto_sin_impuestos_signed_usd,
        "wh_iva_aplicado": f.wh_iva_aplicado,
    }


def _row_to_factura(r: Any) -> Factura:
    return Factura(
        factura_id=r.factura_id,
        numero=r.numero,
        so_id=r.so_id,
        move_type=r.move_type,
        es_nota_debito=r.es_nota_debito,
        fecha=r.fecha,
        moneda=r.moneda,
        monto_total=r.monto_total,
        monto_sin_impuestos=r.monto_sin_impuestos,
        estado=r.estado,
        factura_origen_id=r.factura_origen_id,
        monto_total_signed_usd=r.monto_total_signed_usd,
        monto_sin_impuestos_signed_usd=r.monto_sin_impuestos_signed_usd,
        wh_iva_aplicado=getattr(r, "wh_iva_aplicado", False) or False,
    )


def _entrega_to_row(e: Entrega) -> dict[str, Any]:
    return {
        "entrega_id": e.entrega_id,
        "so_id": e.so_id,
        "tipo": e.tipo,
        "fecha": e.fecha,
        "estado": e.estado,
        "es_devolucion": e.es_devolucion,
        "entrega_origen_id": e.entrega_origen_id,
    }


def _row_to_entrega(r: Any) -> Entrega:
    return Entrega(
        entrega_id=r.entrega_id,
        so_id=r.so_id,
        tipo=r.tipo,
        fecha=r.fecha,
        estado=r.estado,
        es_devolucion=r.es_devolucion,
        entrega_origen_id=r.entrega_origen_id,
    )


def _catalogo_to_row(p: Producto) -> dict[str, Any]:
    return {
        "producto_id": p.producto_id,
        "codigo": p.codigo,
        "nombre": p.nombre,
        "marca": p.marca,
        "volumen": p.volumen,
        "peso": p.peso,
        "unidades_por_paleta": p.unidades_por_paleta,
    }


def _row_to_catalogo(r: Any) -> Producto:
    return Producto(
        producto_id=r.producto_id,
        codigo=r.codigo,
        nombre=r.nombre,
        marca=r.marca,
        volumen=r.volumen,
        peso=r.peso,
        unidades_por_paleta=getattr(r, "unidades_por_paleta", None) or Decimal("0"),
    )


def _linea_factura_to_row(ln: LineaFactura) -> dict[str, Any]:
    return {
        "linea_id": ln.linea_id,
        "factura_id": ln.factura_id,
        "nombre": ln.nombre,
        "cantidad": ln.cantidad,
        "precio_unitario": ln.precio_unitario,
        "descuento": ln.descuento,
        "subtotal": ln.subtotal,
        "producto_id": ln.producto_id,
        "so_id_linea": ln.so_id_linea,
    }


def _row_to_linea_factura(r: Any) -> LineaFactura:
    return LineaFactura(
        linea_id=r.linea_id,
        factura_id=r.factura_id,
        nombre=r.nombre,
        cantidad=r.cantidad,
        precio_unitario=r.precio_unitario,
        descuento=r.descuento,
        subtotal=r.subtotal,
        producto_id=getattr(r, "producto_id", "") or "",
        so_id_linea=getattr(r, "so_id_linea", None),
    )


def _entrega_linea_to_row(ln: EntregaLinea) -> dict[str, Any]:
    return {
        "linea_id": ln.linea_id,
        "entrega_id": ln.entrega_id,
        "producto_id": ln.producto_id,
    }


def _row_to_entrega_linea(r: Any) -> EntregaLinea:
    return EntregaLinea(
        linea_id=r.linea_id,
        entrega_id=r.entrega_id,
        producto_id=r.producto_id,
    )


def _linea_to_row(ln: LineaOrden) -> dict[str, Any]:
    return {
        "linea_id": ln.linea_id,
        "so_id": ln.so_id,
        "producto": ln.producto,
        "marca": ln.marca,
        "categoria": ln.categoria,
        "cantidad": ln.cantidad,
        "precio_unitario": ln.precio_unitario,
        "cantidad_entregada": ln.cantidad_entregada,
        "descuento": ln.descuento,
        "subcategoria": ln.subcategoria,
        "presentacion_odoo": ln.presentacion_odoo,
        "nombre": ln.nombre,
        "subtotal": ln.subtotal,
    }


def _row_to_linea(r: Any) -> LineaOrden:
    return LineaOrden(
        linea_id=r.linea_id,
        so_id=r.so_id,
        producto=r.producto,
        marca=r.marca,
        categoria=r.categoria,
        cantidad=r.cantidad,
        precio_unitario=r.precio_unitario,
        cantidad_entregada=r.cantidad_entregada,
        descuento=r.descuento,
        subcategoria=getattr(r, "subcategoria", "") or "",
        presentacion_odoo=getattr(r, "presentacion_odoo", "") or "",
        nombre=getattr(r, "nombre", "") or "",
        subtotal=getattr(r, "subtotal", None) or Decimal("0"),
    )


def _pago_to_row(p: Pago) -> dict[str, Any]:
    # Solo columnas de espejo -- recibido/numero_recibido/fecha_recibido/
    # recibido_por (humanas, /api/cobranza/marcar-recibido) no forman parte
    # del dataclass Pago y por eso nunca entran en este dict ni se tocan.
    return {
        "pago_id": p.pago_id,
        "cliente_id": p.cliente_id,
        "monto": p.monto,
        "moneda": p.moneda.value,
        "metodo_pago": p.metodo_pago,
        "fecha_pago": p.fecha_pago,
        "vendedor_email": p.vendedor_email,
        "numero_odoo": p.numero_odoo,
        "referencia": p.referencia,
    }


def _row_to_pago(r: Any) -> Pago:
    return Pago(
        pago_id=r.pago_id,
        cliente_id=r.cliente_id,
        monto=r.monto,
        moneda=Moneda(r.moneda),
        metodo_pago=r.metodo_pago,
        fecha_pago=r.fecha_pago,
        vendedor_email=r.vendedor_email,
        numero_odoo=getattr(r, "numero_odoo", "") or "",
        referencia=getattr(r, "referencia", "") or "",
    )


def _row_to_pago_full(r: Any) -> dict[str, str]:
    return {
        "pago_id": r.pago_id,
        "cliente_id": r.cliente_id,
        "monto": str(r.monto),
        "moneda": r.moneda,
        "metodo_pago": r.metodo_pago,
        "fecha_pago": r.fecha_pago.isoformat(),
        "vendedor_email": r.vendedor_email,
        "recibido": "TRUE" if r.recibido else "FALSE",
        "numero_recibido": r.numero_recibido or "",
        "fecha_recibido": r.fecha_recibido.isoformat()[:19] if r.fecha_recibido else "",
        "recibido_por": r.recibido_por or "",
        "numero_odoo": getattr(r, "numero_odoo", "") or "",
        "referencia": getattr(r, "referencia", "") or "",
    }


def _row_to_metodo(r: Any) -> MetodoPago:
    return MetodoPago(
        metodo_id=r.metodo_id,
        nombre=r.nombre,
        moneda=Moneda(r.moneda),
        tipo_tasa=TipoTasa(r.tipo_tasa),
        es_contado=r.es_contado,
    )


def _serie_to_row(s: SerieTasa) -> dict[str, Any]:
    return {
        "timestamp": s.timestamp,
        "tasa_bcv": s.tasa_bcv,
        "tasa_binance": s.tasa_binance,
        "fuente": s.fuente,
        "es_heredada": s.es_heredada,
        "capturada_ok": s.capturada_ok,
        "tasa_binance_manana": s.tasa_binance_manana,
        "tasa_binance_tarde": s.tasa_binance_tarde,
        "tasa_binance_diario": s.tasa_binance_diario,
        "diferencial_bcv_binance_pct": s.diferencial_bcv_binance_pct,
        "tasa_bcv_euro": s.tasa_bcv_euro,
    }


def _row_to_serie(r: Any) -> SerieTasa:
    return SerieTasa(
        timestamp=r.timestamp,
        tasa_bcv=r.tasa_bcv,
        tasa_binance=r.tasa_binance,
        fuente=r.fuente,
        es_heredada=r.es_heredada,
        capturada_ok=r.capturada_ok,
        tasa_binance_manana=r.tasa_binance_manana,
        tasa_binance_tarde=r.tasa_binance_tarde,
        tasa_binance_diario=r.tasa_binance_diario,
        diferencial_bcv_binance_pct=r.diferencial_bcv_binance_pct,
        tasa_bcv_euro=r.tasa_bcv_euro,
    )


def _row_to_pronto_pago(r: Any) -> DescuentoProntoPago:
    return DescuentoProntoPago(
        regla_id=r.regla_id,
        marca=r.marca,
        categoria=r.categoria,
        unidad_medida=r.unidad_medida,
        tipo_beneficio=r.tipo_beneficio,
        ventana_pago_tipo=r.ventana_pago_tipo,
        ventana_pago_dias=r.ventana_pago_dias,
        porcentaje=r.porcentaje,
        monedas_aplicables=r.monedas_aplicables,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        activo=r.activo,
        tipo_descuento=TipoDescuento(r.tipo_descuento),
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        min_unidades=getattr(r, "min_unidades", None) or Decimal("0"),
        max_unidades=getattr(r, "max_unidades", None) or Decimal("999999"),
        monto_fijo=getattr(r, "monto_fijo", None) or Decimal("0"),
        etiqueta=getattr(r, "etiqueta", "") or "",
        ventana_dias_tipo=getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        productos_excluidos=getattr(r, "productos_excluidos", "") or "",
        segmento_cliente=getattr(r, "segmento_cliente", "*") or "*",
        exige_sin_mora=bool(getattr(r, "exige_sin_mora", False)),
        exige_sin_huerfanos=bool(getattr(r, "exige_sin_huerfanos", False)),
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
        clientes_aplicables=getattr(r, "clientes_aplicables", "") or "",
        ordenes_aplicables=getattr(r, "ordenes_aplicables", "") or "",
    )


def _row_to_volumen(r: Any) -> DescuentoVolumen:
    return DescuentoVolumen(
        regla_id=r.regla_id,
        marca=r.marca,
        categoria=r.categoria,
        porcentaje=r.porcentaje,
        min_unidades=r.min_unidades,
        max_unidades=r.max_unidades,
        unidad_medida=r.unidad_medida,
        tipo_beneficio=getattr(r, "tipo_beneficio", "descuento") or "descuento",
        tipo_evaluacion=r.tipo_evaluacion,
        dias_evaluacion=r.dias_evaluacion,
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        monto_fijo=getattr(r, "monto_fijo", None) or Decimal("0"),
        etiqueta=getattr(r, "etiqueta", "") or "",
        ventana_pago_tipo=getattr(r, "ventana_pago_tipo", "no_aplica") or "no_aplica",
        ventana_pago_dias=int(getattr(r, "ventana_pago_dias", 0) or 0),
        ventana_dias_tipo=getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        monedas_aplicables=getattr(r, "monedas_aplicables", "*") or "*",
        filtro_historial=getattr(r, "filtro_historial", "todas") or "todas",
        categorias_descuento=getattr(r, "categorias_descuento", "") or "",
        modo_desempate=getattr(r, "modo_desempate", "mayor_pct") or "mayor_pct",
        productos_excluidos=getattr(r, "productos_excluidos", "") or "",
        segmento_cliente=getattr(r, "segmento_cliente", "*") or "*",
        exige_sin_mora=bool(getattr(r, "exige_sin_mora", False)),
        exige_sin_huerfanos=bool(getattr(r, "exige_sin_huerfanos", False)),
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
        clientes_aplicables=getattr(r, "clientes_aplicables", "") or "",
        ordenes_aplicables=getattr(r, "ordenes_aplicables", "") or "",
    )


def _row_to_recompra(r: Any) -> DescuentoRecompra:
    return DescuentoRecompra(
        regla_id=r.regla_id,
        marca=r.marca,
        categoria=r.categoria,
        min_unidades=r.min_unidades,
        max_unidades=r.max_unidades,
        unidad_medida=r.unidad_medida,
        tipo_beneficio=r.tipo_beneficio,
        porcentaje=r.porcentaje,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        ventana_pago_tipo=r.ventana_pago_tipo,
        ventana_pago_dias=r.ventana_pago_dias,
        monto_fijo=getattr(r, "monto_fijo", None) or Decimal("0"),
        etiqueta=getattr(r, "etiqueta", "") or "",
        ventana_dias_tipo=getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        dias_max_post_pago=int(getattr(r, "dias_max_post_pago", 0) or 0),
        monedas_aplicables=getattr(r, "monedas_aplicables", "*") or "*",
        productos_excluidos=getattr(r, "productos_excluidos", "") or "",
        segmento_cliente=getattr(r, "segmento_cliente", "*") or "*",
        exige_sin_mora=bool(getattr(r, "exige_sin_mora", False)),
        exige_sin_huerfanos=bool(getattr(r, "exige_sin_huerfanos", False)),
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
        clientes_aplicables=getattr(r, "clientes_aplicables", "") or "",
        ordenes_aplicables=getattr(r, "ordenes_aplicables", "") or "",
    )


def _row_to_diferencial(r: Any) -> DescuentoDiferencialCambiario:
    return DescuentoDiferencialCambiario(
        regla_id=r.regla_id,
        tipo_diferencial=r.tipo_diferencial,
        tipo_calculo=r.tipo_calculo,
        porcentaje_fijo=r.porcentaje_fijo,
        marca=r.marca,
        categoria=r.categoria,
        unidad_medida=r.unidad_medida,
        tipo_beneficio=r.tipo_beneficio,
        monedas_aplicables=r.monedas_aplicables,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        etiqueta=getattr(r, "etiqueta", "") or "",
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
    )


def _row_to_tasa_historica(r: Any) -> dict[str, str]:
    return {
        "fecha": r.fecha.isoformat(),
        "tasa_bcv_usd": str(r.tasa_bcv_usd) if r.tasa_bcv_usd is not None else "",
        "tasa_bcv_euro": str(r.tasa_bcv_euro) if r.tasa_bcv_euro is not None else "",
        "tasa_binance_promedio_diario": str(r.tasa_binance_promedio_diario)
        if r.tasa_binance_promedio_diario is not None
        else "",
        "diferencial_bcv_binance_pct": r.diferencial_bcv_binance_pct or "",
        "fuente": r.fuente or "",
        "notas": r.notas or "",
    }


def _row_to_usuario(r: Any) -> dict[str, str]:
    return {
        "email": r.email,
        "nombre_odoo": r.nombre or "",
        "password_hash": r.password_hash or "",
        "salt": r.salt or "",
        "rol": r.rol or "",
        "activo": "TRUE" if r.activo else "FALSE",
        "fecha_registro": r.fecha_registro or "",
    }


def _row_to_producto(r: Any) -> DescuentoProducto:
    return DescuentoProducto(
        regla_id=r.regla_id,
        productos=r.productos,
        marca=r.marca,
        categoria=r.categoria,
        min_unidades=r.min_unidades,
        max_unidades=r.max_unidades,
        unidad_medida=r.unidad_medida,
        tipo_beneficio=r.tipo_beneficio,
        porcentaje=r.porcentaje,
        monedas_aplicables=r.monedas_aplicables,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        monto_fijo=getattr(r, "monto_fijo", None) or Decimal("0"),
        etiqueta=getattr(r, "etiqueta", "") or "",
        ventana_pago_tipo=getattr(r, "ventana_pago_tipo", "no_aplica") or "no_aplica",
        ventana_pago_dias=int(getattr(r, "ventana_pago_dias", 0) or 0),
        ventana_dias_tipo=getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        productos_excluidos=getattr(r, "productos_excluidos", "") or "",
        segmento_cliente=getattr(r, "segmento_cliente", "*") or "*",
        exige_sin_mora=bool(getattr(r, "exige_sin_mora", False)),
        exige_sin_huerfanos=bool(getattr(r, "exige_sin_huerfanos", False)),
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
        clientes_aplicables=getattr(r, "clientes_aplicables", "") or "",
        ordenes_aplicables=getattr(r, "ordenes_aplicables", "") or "",
    )


def _row_to_regla_recurrencia(r: Any) -> ReglaRecurrencia:
    return ReglaRecurrencia(
        condicion=Condicion(r.condicion),
        tipo_beneficio=TipoBeneficio(r.tipo_beneficio),
        valor=r.valor,
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
    )


def _row_to_promocion(r: Any) -> PromocionPrimeraCompra:
    return PromocionPrimeraCompra(
        regla_id=r.regla_id,
        tipo_beneficio=r.tipo_beneficio,
        productos=r.productos,
        valor=r.valor,
        compra_minima=r.compra_minima,
        regalo_tipo=r.regalo_tipo,
        vigencia_desde=r.vigencia_desde,
        vigencia_hasta=r.vigencia_hasta,
        descuento_fallback=r.descuento_fallback,
        categorias_aplica=r.categorias_aplica,
        categorias_descuento=getattr(r, "categorias_descuento", "") or "",
        marca=r.marca,
        categoria=r.categoria,
        unidad_medida=r.unidad_medida,
        listas_aplicables=r.listas_aplicables,
        listas_excluidas=getattr(r, "listas_excluidas", "") or "",
        monedas_excluidas=getattr(r, "monedas_excluidas", "") or "",
        solo_primera_compra=r.solo_primera_compra,
        activo=r.activo,
        requiere_pago_previo=r.requiere_pago_previo,
        pago_previo_moneda=getattr(r, "pago_previo_moneda", "cualquiera") or "cualquiera",
        aplica_a=r.aplica_a,
        descripcion=r.descripcion,
        etiqueta=getattr(r, "etiqueta", "") or "",
        ciclo_cliente=getattr(r, "ciclo_cliente", "") or "",
        modo_escalado=getattr(r, "modo_escalado", "fijo") or "fijo",
        tope_unidades_regalo=getattr(r, "tope_unidades_regalo", None) or Decimal("0"),
        ventana_pago_tipo=getattr(r, "ventana_pago_tipo", "no_aplica") or "no_aplica",
        ventana_pago_dias=int(getattr(r, "ventana_pago_dias", 0) or 0),
        ventana_dias_tipo=getattr(r, "ventana_dias_tipo", "calendario") or "calendario",
        monedas_aplicables=getattr(r, "monedas_aplicables", "*") or "*",
        productos_excluidos=getattr(r, "productos_excluidos", "") or "",
        segmento_cliente=getattr(r, "segmento_cliente", "*") or "*",
        exige_sin_mora=bool(getattr(r, "exige_sin_mora", False)),
        exige_sin_huerfanos=bool(getattr(r, "exige_sin_huerfanos", False)),
        tope_usd=getattr(r, "tope_usd", None) or Decimal("0"),
        clientes_aplicables=getattr(r, "clientes_aplicables", "") or "",
        ordenes_aplicables=getattr(r, "ordenes_aplicables", "") or "",
    )


def _row_to_feriado(r: Any) -> Feriado:
    return Feriado(fecha=r.fecha, descripcion=r.descripcion, tipo=TipoFeriado(r.tipo))


def _row_to_exclusion(r: Any) -> ExclusionRegla:
    return ExclusionRegla(
        regla_tipo_a=r.regla_tipo_a,
        regla_tipo_b=r.regla_tipo_b,
        activo=r.activo,
        modo_resolucion=getattr(r, "modo_resolucion", "mayor_monto") or "mayor_monto",
    )


def _vinc_to_row(v: Vinculacion) -> dict[str, Any]:
    return {
        "vinc_id": v.vinc_id,
        "pago_id": v.pago_id,
        "so_id": v.so_id,
        "monto_aplicado": v.monto_aplicado,
        "hora_pago_confirmada": v.hora_pago_confirmada,
        "tasa_bcv_aplicada": v.tasa_bcv_aplicada,
        "tasa_binance_aplicada": v.tasa_binance_aplicada,
        "es_tasa_heredada": v.es_tasa_heredada,
        "equiv_usd_bcv": v.equiv_usd_bcv,
        "equiv_usd_binance": v.equiv_usd_binance,
        "equiv_ves_bcv": v.equiv_ves_bcv,
        "equiv_ves_binance": v.equiv_ves_binance,
        "confirmado_por": v.confirmado_por,
        "timestamp_registro": v.timestamp_registro,
        "estado": v.estado.value,
        "moneda_abono": v.moneda_abono.value,
        "tipo_tasa_abono": v.tipo_tasa_abono.value,
        "bcv_variante": v.bcv_variante,
    }


def _row_to_vinc(r: Any) -> Vinculacion:
    return Vinculacion(
        vinc_id=r.vinc_id,
        pago_id=r.pago_id,
        so_id=r.so_id,
        monto_aplicado=r.monto_aplicado,
        hora_pago_confirmada=r.hora_pago_confirmada,
        tasa_bcv_aplicada=r.tasa_bcv_aplicada,
        tasa_binance_aplicada=r.tasa_binance_aplicada,
        es_tasa_heredada=r.es_tasa_heredada,
        equiv_usd_bcv=r.equiv_usd_bcv,
        equiv_usd_binance=r.equiv_usd_binance,
        equiv_ves_bcv=r.equiv_ves_bcv,
        equiv_ves_binance=r.equiv_ves_binance,
        confirmado_por=r.confirmado_por,
        timestamp_registro=r.timestamp_registro,
        estado=EstadoVinculacion(r.estado),
        moneda_abono=Moneda(r.moneda_abono),
        tipo_tasa_abono=TipoTasa(r.tipo_tasa_abono),
        bcv_variante=r.bcv_variante,
    )


def _bandeja_to_row(b: BandejaFacturacion) -> dict[str, Any]:
    return {
        "so_id": b.so_id,
        "lista_aplicada": b.lista_aplicada,
        "precio_base_calculado": b.precio_base_calculado,
        "total_descuentos": b.total_descuentos,
        "ncs_calculadas": b.ncs_calculadas,
        "total_motor": b.total_motor,
        "requiere_revision": b.requiere_revision,
        "candidata_a_cierre": b.candidata_a_cierre,
        "aprobado_por": b.aprobado_por,
        "estado": b.estado.value,
        "equivalente_lista_usd": b.equivalente_lista_usd,
        "teorico_lista_ves": b.teorico_lista_ves,
        "teorico_lista_usd": b.teorico_lista_usd,
        "descuentos_teorico_ves": b.descuentos_teorico_ves,
        "descuentos_teorico_usd": b.descuentos_teorico_usd,
        "diferencial_en_precio": b.diferencial_en_precio,
    }


def _row_to_bandeja(r: Any, descuentos: Sequence[DescuentoAplicado]) -> BandejaFacturacion:
    return BandejaFacturacion(
        so_id=r.so_id,
        lista_aplicada=r.lista_aplicada,
        precio_base_calculado=r.precio_base_calculado,
        descuentos_detalle=list(descuentos),
        total_descuentos=r.total_descuentos,
        ncs_calculadas=r.ncs_calculadas,
        total_motor=r.total_motor,
        requiere_revision=r.requiere_revision,
        candidata_a_cierre=r.candidata_a_cierre,
        aprobado_por=r.aprobado_por,
        estado=EstadoBandeja(r.estado),
        equivalente_lista_usd=r.equivalente_lista_usd,
        teorico_lista_ves=r.teorico_lista_ves,
        teorico_lista_usd=r.teorico_lista_usd,
        descuentos_teorico_ves=r.descuentos_teorico_ves,
        descuentos_teorico_usd=r.descuentos_teorico_usd,
        diferencial_en_precio=r.diferencial_en_precio,
    )


def _row_to_descuento_aplicado(r: Any) -> DescuentoAplicado:
    return DescuentoAplicado(
        origen=r.origen,
        descripcion=r.descripcion,
        monto=r.monto,
        regla_id=getattr(r, "regla_id", "") or "",
        porcentaje=getattr(r, "porcentaje", None),
        base=getattr(r, "base", None),
        componentes=json.loads(getattr(r, "componentes", "") or "[]"),
    )


def _row_to_ventas_teorico(r: Any) -> VentasTeorico:
    return VentasTeorico(
        so_id=r.so_id,
        teorico_ves=r.teorico_ves,
        teorico_usd=r.teorico_usd,
        descuentos_teorico_ves=r.descuentos_teorico_ves,
        descuentos_teorico_usd=r.descuentos_teorico_usd,
        lista_ves_id=r.lista_ves_id,
        lista_usd_id=r.lista_usd_id,
        usa_fallback_ves=r.usa_fallback_ves,
        usa_fallback_usd=r.usa_fallback_usd,
        calculado_en=r.calculado_en,
        lineas_fingerprint=getattr(r, "lineas_fingerprint", "") or "",
    )


def _conciliacion_to_row(c: Conciliacion) -> dict[str, Any]:
    return {
        "so_id": c.so_id,
        "total_motor": c.total_motor,
        "monto_odoo": c.monto_odoo,
        "ncs_odoo": c.ncs_odoo,
        "diferencia": c.diferencia,
        "resultado": c.resultado.value,
        "revisado_por": c.revisado_por,
    }


def _row_to_conciliacion(r: Any) -> Conciliacion:
    return Conciliacion(
        so_id=r.so_id,
        total_motor=r.total_motor,
        monto_odoo=r.monto_odoo,
        ncs_odoo=r.ncs_odoo,
        diferencia=r.diferencia,
        resultado=ResultadoConciliacion(r.resultado),
        revisado_por=r.revisado_por,
    )
