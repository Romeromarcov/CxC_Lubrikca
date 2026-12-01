"""Pruebas unitarias para validación de correlativos Odoo y eliminación de falsos duplicados."""

from __future__ import annotations

import xmlrpc.client
from decimal import Decimal
from typing import Any

from sqlalchemy import create_engine, select

from cxc.db.schema import correlativos_sistema, metadata
from cxc.documentos.modelos import PEDIDO
from cxc.documentos.servicio import ServicioDocumentos
from cxc.engine.pagos_duplicados import detectar_pagos_duplicados
from cxc.odoo.escritura import EscritorOdoo
from cxc.operativos.modelos import TIPO_PAGO
from cxc.operativos.validador import validar_documento_operativo
from cxc.repositories import InMemoryRepository
from cxc.sync.siembra_odoo import registrar_correlativo_actual
from tests.test_documentos_comerciales import (
    CATALOGO_PRUEBA,
    CatalogoMemoria,
    RepoDocumentosMemoria,
)


class _RepoPagosFalso(InMemoryRepository):
    def __init__(self, filas_pagos: list[dict[str, Any]]) -> None:
        super().__init__()
        self._filas_pagos = filas_pagos

    def all_pagos_full(self) -> list[dict[str, Any]]:
        return list(self._filas_pagos)


def _filtro_dom(dom: list[Any], campo: str, op: str = "=") -> Any:
    for d in dom:
        if isinstance(d, list) and len(d) >= 3 and d[0] == campo and d[1] == op:
            return d[2]
    return None


class OdooCorrelativosFalso:
    """Doble de Odoo que simula secuencias, diarios, contactos y documentos con estado."""

    def __init__(self, *, seq_next: int = 1534, permitir_write_seq: bool = True) -> None:
        self.seq_next = seq_next
        self.permitir_write_seq = permitir_write_seq
        self.orders: list[dict[str, Any]] = [
            {
                "id": 1532,
                "name": "S01532",
                "state": "sale",
                "partner_id": [10, "Cli A"],
                "client_order_ref": False,
            },
            {
                "id": 1533,
                "name": "S01533",
                "state": "sale",
                "partner_id": [20, "Cli B"],
                "client_order_ref": "DOC-5",
            },
        ]
        self.partners: list[dict[str, Any]] = [
            {
                "id": 20,
                "name": "Erendira Socorro",
                "vat": "V-10118298-0",
                "ref": "BOT-38",
                "active": True,
            },
        ]
        self.moves: list[dict[str, Any]] = [
            {
                "id": 25173,
                "name": "00000394",
                "move_type": "in_invoice",
                "state": "posted",
                "journal_id": 10,
                "partner_id": 31,
                "ref": "FAC-394",
                "supplier_invoice_number": "FAC-394",
            },
            {
                "id": 25239,
                "name": "00000452",
                "move_type": "entry",
                "state": "posted",
                "journal_id": 11,
                "partner_id": False,
                "ref": "ASI-452",
            },
        ]
        self.payments: list[dict[str, Any]] = [
            {
                "id": 3083,
                "name": "PUSD1/2026/01157",
                "state": "in_process",
                "journal_id": 29,
                "date": "2026-11-30",
            },
        ]
        self.messages: list[dict[str, Any]] = []
        self._next_id = 5000

    def __call__(self, model: str, method: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
        if method == "fields_get":
            campos_map = {
                "res.partner": [
                    "name",
                    "vat",
                    "email",
                    "phone",
                    "street",
                    "street2",
                    "customer_rank",
                    "supplier_rank",
                    "comment",
                    "message_ids",
                    "ref",
                ],
                "sale.order": [
                    "name",
                    "partner_id",
                    "client_order_ref",
                    "pricelist_id",
                    "message_ids",
                ],
                "sale.order.line": ["discount"],
                "account.payment": ["memo", "amount", "journal_id", "currency_id", "message_ids"],
                "account.move": [
                    "move_type",
                    "partner_id",
                    "journal_id",
                    "ref",
                    "supplier_invoice_number",
                    "invoice_date",
                    "invoice_date_due",
                    "currency_id",
                    "invoice_line_ids",
                    "narration",
                    "message_ids",
                    "made_sequence_gap",
                    "duplicated_ref_ids",
                    "name",
                ],
                "account.move.line": [
                    "tax_ids",
                    "name",
                    "account_id",
                    "currency_id",
                    "amount_currency",
                    "debit",
                    "credit",
                ],
            }
            return dict.fromkeys(campos_map.get(model, []), {})

        dom = args[0] if args else []

        if model == "ir.sequence":
            if method == "search_read":
                code = _filtro_dom(dom, "code") or "sale.order"
                if code == "sale.order":
                    return [
                        {
                            "id": 18,
                            "name": "Sales Order",
                            "prefix": "S",
                            "padding": 5,
                            "number_next_actual": self.seq_next,
                            "implementation": "standard",
                        }
                    ]
                return [
                    {
                        "id": 2,
                        "name": "Payment",
                        "prefix": "PAY",
                        "padding": 5,
                        "number_next_actual": 18,
                        "implementation": "standard",
                    }
                ]
            if method == "write":
                if not self.permitir_write_seq:
                    raise xmlrpc.client.Fault(1, "Access Error ir.sequence")
                self.seq_next = int(args[1]["number_next_actual"])
                return True

        if model == "res.currency" and method == "search_read":
            return [{"id": 1, "name": "USD"}, {"id": 2, "name": "VES"}]

        if model == "res.company" and method == "search_read":
            return [{"id": 1, "currency_id": [2, "VES"]}]

        if model == "account.journal" and method == "search_read":
            return [
                {
                    "id": 10,
                    "name": "Vendor Bills",
                    "code": "BILL",
                    "type": "purchase",
                    "currency_id": False,
                },
                {
                    "id": 11,
                    "name": "Miscellaneous Operations",
                    "code": "MISC",
                    "type": "general",
                    "currency_id": False,
                },
                {
                    "id": 29,
                    "name": "Efectivo USD",
                    "code": "USD1",
                    "type": "cash",
                    "currency_id": [1, "USD"],
                },
            ]

        if model == "sale.order":
            if method == "search":
                ref = _filtro_dom(dom, "client_order_ref")
                return [
                    o["id"]
                    for o in self.orders
                    if o.get("client_order_ref") == ref and o.get("state") != "cancel"
                ]
            if method == "search_read":
                oid = _filtro_dom(dom, "id")
                if oid is not None:
                    return [o for o in self.orders if o["id"] == oid]
                return list(self.orders)
            if method == "search_count":
                nom = _filtro_dom(dom, "name")
                return sum(1 for o in self.orders if o.get("name") == nom)
            if method == "create":
                vals = dict(args[0])
                oid = self._next_id
                self._next_id += 1
                if not vals.get("name"):
                    vals["name"] = f"S{self.seq_next:05d}"
                    self.seq_next += 1
                self.orders.append({"id": oid, "state": "draft", **vals})
                return oid
            if method == "read":
                return [o for o in self.orders if o["id"] in args[0]]

        if model == "res.partner":
            if method == "search":
                ref = _filtro_dom(dom, "ref")
                if ref is not None:
                    return [
                        p["id"]
                        for p in self.partners
                        if p.get("ref") == ref and p.get("active", True)
                    ]
                vat_list = _filtro_dom(dom, "vat", "in")
                if vat_list is not None:
                    cands = {str(v).replace("-", "").upper() for v in vat_list}
                    return [
                        p["id"]
                        for p in self.partners
                        if p.get("active", True)
                        and str(p.get("vat") or "").replace("-", "").upper() in cands
                    ]
                return []
            if method == "search_read":
                pid = _filtro_dom(dom, "id")
                if pid is not None:
                    return [p for p in self.partners if p["id"] == pid]
                return sorted(self.partners, key=lambda x: -x["id"])
            if method == "read":
                return [p for p in self.partners if p["id"] in args[0]]
            if method == "write":
                for p in self.partners:
                    if p["id"] in args[0]:
                        p.update(args[1])
                return True
            if method == "create":
                vals = dict(args[0])
                pid = self._next_id
                self._next_id += 1
                self.partners.append({"id": pid, "active": True, **vals})
                return pid

        if model == "account.move":
            if method == "search":
                nar = _filtro_dom(dom, "narration", "ilike")
                mt = _filtro_dom(dom, "move_type")
                if nar is not None:
                    return [
                        m["id"]
                        for m in self.moves
                        if m.get("move_type") == mt
                        and nar in str(m.get("narration") or "")
                        and m.get("state") != "cancel"
                    ]
                ref = _filtro_dom(dom, "ref")
                sup = _filtro_dom(dom, "supplier_invoice_number")
                if ref is not None or sup is not None:
                    return [
                        m["id"]
                        for m in self.moves
                        if m.get("move_type") == mt
                        and m.get("state") != "cancel"
                        and (
                            (ref and m.get("ref") == ref)
                            or (sup and m.get("supplier_invoice_number") == sup)
                        )
                    ]
                return []
            if method == "search_read":
                mt = _filtro_dom(dom, "move_type")
                jid = _filtro_dom(dom, "journal_id")
                return [
                    m
                    for m in self.moves
                    if (mt is None or m.get("move_type") == mt)
                    and (jid is None or m.get("journal_id") == jid)
                    and m.get("state") == "posted"
                ]
            if method == "search_count":
                nom = _filtro_dom(dom, "name")
                return sum(1 for m in self.moves if m.get("name") == nom)
            if method == "create":
                vals = dict(args[0])
                mid = self._next_id
                self._next_id += 1
                self.moves.append(
                    {
                        "id": mid,
                        "name": False,
                        "state": "draft",
                        "made_sequence_gap": False,
                        "duplicated_ref_ids": [],
                        **vals,
                    }
                )
                return mid
            if method == "read":
                return [m for m in self.moves if m["id"] in args[0]]

        if model == "account.payment":
            if method == "search_read":
                pid = _filtro_dom(dom, "id")
                if pid is not None:
                    return [
                        p
                        for p in self.payments
                        if p["id"] == pid and p.get("state") != "cancel"
                    ]
                jid = _filtro_dom(dom, "journal_id")
                return [
                    p
                    for p in self.payments
                    if (jid is None or p.get("journal_id") == jid) and p.get("name")
                ]
            if method == "search_count":
                return 0
            if method == "create":
                vals = dict(args[0])
                pid = self._next_id
                self._next_id += 1
                self.payments.append({"id": pid, "name": False, "state": "draft", **vals})
                return pid

        if model == "mail.message" and method == "search_read":
            patrones = [
                str(d[2]).strip("<>")
                for d in dom
                if isinstance(d, list) and len(d) == 3 and d[0] == "body"
            ]
            return [m for m in self.messages if any(p in m["body"] for p in patrones)]

        if method == "message_post":
            self.messages.append(
                {"id": 900, "res_id": int(args[0][0]), "body": str(kwargs.get("body") or "")}
            )
            return 900

        if model == "res.users" and method == "search":
            return []

        return []


def test_venta_corrige_secuencia_adelantada_o_atrasada_sin_duplicar() -> None:
    # Caso 1: ir.sequence adelantada (1536 tras borrar S01534/S01535) debe regresar a 1534
    odoo_gap = OdooCorrelativosFalso(seq_next=1536)
    esc = EscritorOdoo(odoo_gap)
    oid1 = esc.crear_pedido(
        partner_id=20, lineas=[{"product_id": 1033, "cantidad": 1}], marca="DOC-6"
    )
    assert esc.nombre_pedido(oid1) == "S01534"
    oid2 = esc.crear_pedido(
        partner_id=20, lineas=[{"product_id": 1033, "cantidad": 1}], marca="DOC-7"
    )
    assert esc.nombre_pedido(oid2) == "S01535"

    # Caso 2: ir.sequence atrasada (1532) alinea a 1534 para NO duplicar S01532/S01533
    odoo_lag = OdooCorrelativosFalso(seq_next=1532)
    esc_lag = EscritorOdoo(odoo_lag)
    oid_lag = esc_lag.crear_pedido(
        partner_id=20, lineas=[{"product_id": 1033, "cantidad": 1}], marca="DOC-8"
    )
    assert esc_lag.nombre_pedido(oid_lag) == "S01534"

    # Caso 3: si Odoo niega write a ir.sequence, asigna nombre explícito libre S01534
    odoo_acl = OdooCorrelativosFalso(seq_next=1532, permitir_write_seq=False)
    esc_acl = EscritorOdoo(odoo_acl)
    oid_acl = esc_acl.crear_pedido(
        partner_id=20, lineas=[{"product_id": 1033, "cantidad": 1}], marca="DOC-9"
    )
    assert esc_acl.nombre_pedido(oid_acl) == "S01534"


def test_venta_marca_colision_otro_cliente_no_secuestra_orden_existente() -> None:
    odoo = OdooCorrelativosFalso(seq_next=1534)
    esc = EscritorOdoo(odoo)
    # DOC-5 ya pertenece a partner 20 (S01533); otro partner (99) no debe reutilizar S01533
    oid_nuevo = esc.crear_pedido(
        partner_id=99, lineas=[{"product_id": 1033, "cantidad": 1}], marca="DOC-5"
    )
    assert oid_nuevo != 1533
    assert esc.nombre_pedido(oid_nuevo) == "S01534"


def test_contacto_no_duplica_rif_ni_secuestra_marca_ajena() -> None:
    odoo = OdooCorrelativosFalso()
    esc = EscritorOdoo(odoo)

    # Mismo RIF de Erendira (20) con distinta marca -> reutiliza #20 sin duplicar
    pid_dup = esc.crear_contacto_borrador(
        {"nombre": "Erendira Socorro", "rif": "V101182980", "telefono": "04122879629"},
        "BOT-999",
    )
    assert pid_dup == 20
    assert len(odoo.partners) == 1

    # Misma marca BOT-38 pero otro cliente distinto -> crea contacto nuevo sin tocar #20
    pid_nuevo = esc.crear_contacto_borrador(
        {
            "nombre": "Cliente Completamente Distinto",
            "rif": "J-500001112",
            "telefono": "04140001111",
        },
        "BOT-38",
    )
    assert pid_nuevo != 20
    assert len(odoo.partners) == 2


def test_compra_pago_y_asiento_validan_correlativos_y_campos_sin_falsos_duplicados() -> None:
    odoo = OdooCorrelativosFalso()
    esc = EscritorOdoo(odoo)

    # Compra: escribe supplier_invoice_number y calcula próximo correlativo BILL (00000395)
    mid_c = esc.crear_factura_proveedor(
        partner_id=31,
        numero="FAC-999",
        fecha_emision="2026-12-01",
        fecha_vencimiento=None,
        moneda_id=2,
        monto=Decimal("100"),
        concepto="Servicio",
        marca="CXC-FPR-00005",
        narration="Prueba correlativo",
        journal_id=10,
    )
    assert mid_c >= 5000
    assert esc._ultimo_correlativo is not None
    assert esc._ultimo_correlativo["correlativo_info"]["nombre_esperado"] == "00000395"
    assert esc.factura_proveedor_por_ref(31, "FAC-394") == 25173

    # Pago: ignora chatter si el pago fue cancelado y calcula próximo correlativo del diario
    odoo.payments.append({"id": 4001, "name": False, "state": "cancel", "journal_id": 29})
    odoo.messages.append({"id": 88, "res_id": 4001, "body": "CXC-PAG-00020 · Pago cancelado"})
    pid_p = esc.crear_pago(
        partner_id=20,
        monto=Decimal("50"),
        journal_id=29,
        moneda_id=1,
        es_cliente=True,
        marca="CXC-PAG-00020",
        memo="99887766",
    )
    assert pid_p != 4001
    assert esc._ultimo_correlativo is not None
    assert esc._ultimo_correlativo["correlativo_info"]["nombre_esperado"] == "PUSD1/2026/01158"

    # Asiento contable: próximo correlativo MISC (00000453)
    mid_a = esc.crear_asiento_contable(
        journal_id=11,
        fecha="2026-12-01",
        ref="Z3-001",
        moneda_codigo="VES",
        marca="GASTO-GAS-00010",
        narration="Gasto menor",
        lineas=[
            {"account_id": 100, "name": "Debe", "debito": Decimal("10"), "credito": Decimal("0")},
            {"account_id": 101, "name": "Haber", "debito": Decimal("0"), "credito": Decimal("10")},
        ],
    )
    assert mid_a >= 5000
    assert esc._ultimo_correlativo is not None
    assert esc._ultimo_correlativo["correlativo_info"]["nombre_esperado"] == "00000453"

    diag = esc.validar_correlativos_odoo()
    assert diag["venta"]["nombre_esperado"] == "S01534"
    assert diag["compra"]["nombre_esperado"] == "00000395"
    assert diag["asiento"]["nombre_esperado"] == "00000453"
    assert diag["contacto"]["max_id"] >= 20


def test_validador_y_pagos_duplicados_sin_falsas_alertas() -> None:
    repo = _RepoPagosFalso(
        [
            {
                "pago_id": "3083",
                "cliente_id": "999",
                "cliente": "Otro Cliente",
                "monto": 90.0,
                "moneda": "USD",
                "referencia": "",
                "memo": "Pago total 1528",
                "estado": "in_process",
            },
            {
                "pago_id": "3084",
                "cliente_id": "2290",
                "cliente": "Erendira Socorro",
                "monto": 64200.0,
                "moneda": "VES",
                "referencia": "985924354",
                "memo": "985924354",
                "estado": "posted",
            },
        ]
    )

    # Referencia corta "1528" en otro cliente y otro monto NO debe disparar falsa alerta
    _, val_ok = validar_documento_operativo(
        TIPO_PAGO,
        {
            "partner_odoo_id": 2290,
            "contraparte_nombre": "Erendira Socorro",
            "monto": "120.00",
            "moneda": "USD",
            "metodo_pago": "Transferencia",
            "referencia": "1528",
        },
        repo_cxc=repo,
    )
    assert val_ok["posibles_duplicados"] == []

    # Referencia real exacta de 9 dígitos SÍ detecta duplicado
    _, val_dup = validar_documento_operativo(
        TIPO_PAGO,
        {
            "partner_odoo_id": 2290,
            "contraparte_nombre": "Erendira Socorro",
            "monto": "64200.00",
            "moneda": "VES",
            "metodo_pago": "Transferencia",
            "referencia": "985924354",
        },
        repo_cxc=repo,
    )
    assert len(val_dup["posibles_duplicados"]) == 1

    # Pagos sin cliente ni referencia no se agrupan ni referencias distintas chocan
    dups = detectar_pagos_duplicados(
        [
            {
                "pago_id": "op-24",
                "cliente_id": "",
                "monto": "90.00",
                "moneda": "USD",
                "metodo_pago": "Zelle",
                "fecha_pago": "2026-11-30",
                "referencia": "",
            },
            {
                "pago_id": "op-25",
                "cliente_id": "",
                "monto": "90.00",
                "moneda": "USD",
                "metodo_pago": "Zelle",
                "fecha_pago": "2026-11-30",
                "referencia": "",
            },
            {
                "pago_id": "p1",
                "cliente_id": "20",
                "monto": "50.00",
                "moneda": "USD",
                "metodo_pago": "Zelle",
                "fecha_pago": "2026-11-30",
                "referencia": "REF-A",
            },
            {
                "pago_id": "p2",
                "cliente_id": "20",
                "monto": "50.00",
                "moneda": "USD",
                "metodo_pago": "Zelle",
                "fecha_pago": "2026-11-30",
                "referencia": "REF-B",
            },
        ]
    )
    assert dups == {}


def test_enviar_pedido_actualiza_espejo_y_correlativos_sistema() -> None:
    eng = create_engine("sqlite:///:memory:")
    metadata.create_all(eng)
    repo_cxc = InMemoryRepository()
    repo_cxc._engine = eng  # type: ignore[attr-defined]
    repo_docs = RepoDocumentosMemoria()
    repo_docs._engine = eng  # type: ignore[attr-defined]
    odoo = OdooCorrelativosFalso(seq_next=1536)

    srv = ServicioDocumentos(
        repo_docs,  # type: ignore[arg-type]
        CatalogoMemoria(CATALOGO_PRUEBA),
        lambda: EscritorOdoo(odoo),
        repo_cxc=repo_cxc,
    )
    ped = srv.crear(
        {
            "tipo": PEDIDO,
            "partner_odoo_id": 20,
            "cliente_nombre": "Erendira Socorro",
            "rif": "V-10118298-0",
            "email": "e@x.com",
            "direccion": "Guatire",
            "condiciones_negociacion": "Contado",
            "lineas": [{"producto_id": "1033", "cantidad": "2"}],
        },
        auto_enviar=False,
    )
    enviado = srv.enviar_a_odoo(ped.documento_id, actor="tester@lubrikca.com")
    assert enviado.odoo_order_name == "S01534"
    ord_espejo = repo_cxc.get_orden("S01534")
    assert ord_espejo is not None and ord_espejo.cliente_id == "20"

    registrar_correlativo_actual(
        repo_cxc, engine=eng, entidad="ordenes_venta", fuente="odoo", numero="S01534"
    )
    with eng.connect() as conn:
        row = conn.execute(
            select(correlativos_sistema).where(
                correlativos_sistema.c.entidad == "ordenes_venta",
                correlativos_sistema.c.prefijo == "S",
            )
        ).first()
    assert row is not None and row.ultimo_numero == 1534 and row.ejemplo_maximo == "S01534"
