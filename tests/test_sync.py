"""Tests del sync incremental delta (sección 2 + regla de oro 1.2)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from cxc.models import Moneda, SerieTasa, TipoTasa
from cxc.odoo.client import OdooReader
from cxc.repositories import InMemoryRepository
from cxc.sync.incremental import IncrementalSync

from . import builders as b


class FakeOdooReader(OdooReader):
    """Reader controlable: devuelve distintas filas según el cursor."""

    def __init__(self) -> None:
        self.full = {
            "clientes": [b.cliente("C1")],
            "ordenes": [b.orden("SO1")],
            "lineas": [b.linea("L1")],
            "pagos": [b.pago("PG1")],
        }
        self.delta = {
            "clientes": [],
            "ordenes": [b.orden("SO1", monto_total="2000")],  # cambió
            "lineas": [],
            "pagos": [],
        }

    def _pick(self, key: str, since: datetime | None) -> list:
        return self.full[key] if since is None else self.delta[key]

    def changed_clientes(self, since: datetime | None) -> list:
        return self._pick("clientes", since)

    def changed_ordenes(self, since: datetime | None) -> list:
        return self._pick("ordenes", since)

    def changed_lineas(self, since: datetime | None) -> list:
        return self._pick("lineas", since)

    def changed_pagos(self, since: datetime | None) -> list:
        return self._pick("pagos", since)

    def lineas_vigentes_por_orden(self, so_ids: list[str]) -> dict[str, set[str]]:
        vigentes: dict[str, set[str]] = {so_id: set() for so_id in so_ids}
        for ln in self.full["lineas"] + self.delta["lineas"]:
            if ln.so_id in vigentes:
                vigentes[ln.so_id].add(ln.linea_id)
        return vigentes


def test_full_load_luego_delta() -> None:
    repo = InMemoryRepository()
    reader = FakeOdooReader()
    sync = IncrementalSync(repo, reader)

    r1 = sync.run(datetime(2026, 6, 27, 10, 0))
    assert (r1.clientes, r1.ordenes, r1.lineas, r1.pagos) == (1, 1, 1, 1)
    assert r1.desde is None
    assert repo.get_last_sync() == datetime(2026, 6, 27, 10, 0)
    assert repo.get_orden("SO1").monto_total == Decimal("1000")

    r2 = sync.run(datetime(2026, 6, 27, 11, 0))
    assert r2.desde == datetime(2026, 6, 27, 10, 0)
    assert r2.total == 1  # solo la orden cambiada
    # El upsert refrescó la orden con el nuevo monto.
    assert repo.get_orden("SO1").monto_total == Decimal("2000")


def test_sync_borra_lineas_que_ya_no_existen_en_odoo() -> None:
    """Hallazgo real orden S00792 (agosto 2026): un producto sacado de la

    orden en Odoo nunca aparecía en ``changed_lineas`` (delta por
    write_date, sin rastro de lo borrado) y quedaba fantasma para siempre
    en el espejo local. El sync ahora reconcilia contra el set vigente que
    reporta Odoo para las órdenes tocadas en el ciclo."""
    repo = InMemoryRepository()
    reader = FakeOdooReader()
    # Primera corrida: trae L1 (única línea de SO1).
    IncrementalSync(repo, reader).run(datetime(2026, 6, 27, 10, 0))
    assert len(repo.lineas_de_orden("SO1")) == 1
    assert repo.lineas_de_orden("SO1")[0].linea_id == "L1"

    # Odoo: la orden cambió (ej. se le quitó la línea L1) y ya no reporta
    # ninguna línea vigente para SO1.
    reader.delta["ordenes"] = [b.orden("SO1", monto_total="500")]
    reader.full["lineas"] = []  # lineas_vigentes_por_orden ya no ve L1

    r2 = IncrementalSync(repo, reader).run(datetime(2026, 6, 27, 11, 0))
    assert r2.lineas_borradas == 1
    assert repo.lineas_de_orden("SO1") == []


def test_sync_no_borra_lineas_de_ordenes_no_tocadas() -> None:
    repo = InMemoryRepository()
    reader = FakeOdooReader()
    reader.full["ordenes"] = [b.orden("SO1"), b.orden("SO2")]
    reader.full["lineas"] = [b.linea("L1", so_id="SO1"), b.linea("L2", so_id="SO2")]
    IncrementalSync(repo, reader).run(datetime(2026, 6, 27, 10, 0))
    assert len(repo.lineas_de_orden("SO2")) == 1

    # Delta solo toca SO1 -- SO2 no debe reconciliarse ni perder su línea.
    reader.delta["ordenes"] = [b.orden("SO1", monto_total="2000")]
    r2 = IncrementalSync(repo, reader).run(datetime(2026, 6, 27, 11, 0))
    assert r2.lineas_borradas == 0
    assert len(repo.lineas_de_orden("SO2")) == 1


def test_sync_nunca_toca_vinculaciones_ni_serietasas() -> None:
    repo = InMemoryRepository()
    # Sembrar trabajo humano + auditoría que el sync NO debe tocar.
    vinc = b.vinculacion("V1", moneda_abono=Moneda.VES, tipo_tasa_abono=TipoTasa.BCV)
    repo.add_vinculacion(vinc)
    serie = SerieTasa(
        timestamp=datetime(2026, 6, 27, 9, 0),
        tasa_bcv=Decimal("36"),
        tasa_binance=Decimal("40"),
        fuente="seed",
    )
    repo.append_serie_tasa(serie)

    IncrementalSync(repo, FakeOdooReader()).run(datetime(2026, 6, 27, 10, 0))

    # Intactas.
    assert repo.all_vinculaciones() == [vinc]
    assert repo.all_serie_tasas() == [serie]


def test_resincronizar_vinculaciones_recupera_o_omite_so_id_faltante() -> None:
    from unittest.mock import patch

    from cxc.web.app import _resincronizar_vinculaciones_con_odoo

    from . import builders as b

    repo = InMemoryRepository()
    repo.upsert_clientes([b.cliente("10")])
    repo.upsert_ordenes([b.orden("S01513", cliente_id="10")])
    repo.add_metodo_pago(b.metodo("1", moneda=Moneda.USD, es_contado=True))
    repo.upsert_pagos([b.pago("P1", cliente_id="10", monto="50", metodo_id="1")])
    repo.add_vinculacion(
        b.vinculacion(
            "V1",
            pago_id="P1",
            so_id="S01513",
            monto_aplicado="50",
            moneda_abono=Moneda.USD,
            tipo_tasa_abono=TipoTasa.N_A,
            hora=datetime(2026, 11, 20, 10, 0),
        )
    )

    # Caso 1: Odoo dice que P1 se aplicó a S01447, ausente en espejo pero recuperable vía sale.order
    def exec_recupera(model: str, method: str, args: list, kwargs: dict) -> list:
        if model == "account.payment":
            return [{"id": 1, "state": "posted", "name": "P1", "amount": 50.0}]
        if model == "sale.order":
            return [
                {
                    "id": 1447,
                    "name": "S01447",
                    "partner_id": [10, "Cliente 10"],
                    "date_order": "2026-11-18 10:00:00",
                    "amount_total": 50.0,
                    "pricelist_id": [1, "Lista"],
                    "invoice_status": "to invoice",
                    "delivery_status": "full",
                    "state": "sale",
                }
            ]
        return []

    with patch(
        "cxc.web.app.get_live_pagos_conciliados",
        return_value=[
            {
                "pago_id": "P1",
                "monto_original": 50.0,
                "moneda": "USD",
                "fecha_pago": "2026-11-20",
                "so_ids": ["S01447"],
            }
        ],
    ):
        cambios = _resincronizar_vinculaciones_con_odoo(repo, exec_recupera)

    assert repo.get_orden("S01447") is not None
    assert [v.so_id for v in repo.all_vinculaciones() if v.pago_id == "P1"] == ["S01447"]
    assert any(c.get("so_id_nuevo") == "S01447" for c in cambios)

    # Caso 2: S99999 tampoco existe en Odoo -> omite sin lanzar error ni romper FK
    def exec_no_existe(model: str, method: str, args: list, kwargs: dict) -> list:
        if model == "account.payment":
            return [{"id": 1, "state": "posted", "name": "P1", "amount": 50.0}]
        return []

    with patch(
        "cxc.web.app.get_live_pagos_conciliados",
        return_value=[
            {
                "pago_id": "P1",
                "monto_original": 50.0,
                "moneda": "USD",
                "fecha_pago": "2026-11-20",
                "so_ids": ["S99999"],
            }
        ],
    ):
        cambios2 = _resincronizar_vinculaciones_con_odoo(repo, exec_no_existe)

    assert [v.so_id for v in repo.all_vinculaciones() if v.pago_id == "P1"] == ["S01447"]
    assert any(c.get("tipo") == "so_id_faltante" for c in cambios2)


def test_sincronizar_contactos_maestro_odoo_upsert_y_limpia_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock

    from cxc.odoo.directorio import mapear_contacto
    from cxc.web.app import _sincronizar_contactos_maestro_odoo

    repo = InMemoryRepository()
    repo._engine = object()  # type: ignore[attr-defined]
    calls: dict[str, int] = {"cache": 0}
    svc_mock = MagicMock()
    svc_mock.sincronizar_desde_odoo.return_value = {
        "creados": 2,
        "actualizados": 1,
        "pares_duplicados": 0,
    }
    svc_mock.absorber_locales.return_value = 0

    monkeypatch.setattr("cxc.odoo.directorio.conectar_lectura", lambda cfg: object())
    monkeypatch.setattr(
        "cxc.odoo.directorio.LectorDirectorioOdoo.leer_contactos",
        lambda self: [mapear_contacto({"id": 1, "name": "Uno", "customer_rank": 1})],
    )
    monkeypatch.setattr("cxc.contactos.repositorio.RepoContactosSQL", lambda eng: object())
    monkeypatch.setattr("cxc.contactos.servicio.ServicioContactos", lambda r, engine=None: svc_mock)
    monkeypatch.setattr(
        "cxc.web.directorio_api.limpiar_cache_directorio",
        lambda: calls.__setitem__("cache", calls["cache"] + 1),
    )

    stats = _sincronizar_contactos_maestro_odoo(repo, object())
    assert stats["creados"] == 2
    assert stats["locales_importados"] == 0
    assert calls["cache"] == 1


def test_resincronizar_vinculaciones_deduplica_audit_id_por_pago() -> None:
    """Varios ``so_id`` sin tasa para el mismo ``pago_id`` no duplican ``audit_id`` en el batch."""
    from unittest.mock import patch

    from cxc.web.app import _resincronizar_vinculaciones_con_odoo

    from . import builders as b

    class _RepoConAuditoria(InMemoryRepository):
        def __init__(self) -> None:
            super().__init__()
            self.auditorias_guardadas: list[list[dict]] = []

        def append_auditoria_rows(self, rows: list[dict]) -> None:
            self.auditorias_guardadas.append(list(rows))

    repo = _RepoConAuditoria()
    repo.upsert_clientes([b.cliente("10")])
    repo.upsert_ordenes([b.orden("SO_A", cliente_id="10"), b.orden("SO_B", cliente_id="10")])
    repo.add_metodo_pago(b.metodo("1", moneda=Moneda.VES, es_contado=True))
    repo.upsert_pagos(
        [
            b.pago(
                "156",
                cliente_id="10",
                monto="1000",
                moneda=Moneda.VES,
                metodo_id="1",
            )
        ]
    )
    for idx, so in enumerate(("SO_A", "SO_B"), start=1):
        repo.add_vinculacion(
            b.vinculacion(
                f"V_{idx}",
                pago_id="156",
                so_id=so,
                monto_aplicado="500",
                moneda_abono=Moneda.VES,
                tipo_tasa_abono=TipoTasa.BCV,
                hora=datetime(2026, 4, 21, 10, 0),
            )
        )

    def exec_ok(model: str, method: str, args: list, kwargs: dict) -> list:
        return []

    with patch(
        "cxc.web.app.get_live_pagos_conciliados",
        return_value=[
            {
                "pago_id": "156",
                "monto_original": 1000.0,
                "moneda": "VES",
                "fecha_pago": "2026-04-21",
                "so_ids": ["SO_A"],
            }
        ],
    ):
        _resincronizar_vinculaciones_con_odoo(repo, exec_ok)

    assert len(repo.auditorias_guardadas) == 1
    ids = [str(r["audit_id"]) for r in repo.auditorias_guardadas[0]]
    assert len(ids) == len(set(ids))


