"""Fase D (plan de Inventario/Catalogo, agosto 2026, pedido explicito del

usuario): pagina nueva "Inventario" -- listas de precio agrupadas
Industrial/Comercial x USD/VES, y ficha de catalogo (codigo, presentacion,
litros, peso, unidades por paleta), sin datos hardcodeados.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from cxc.models import Producto
from cxc.web import app as app_module
from cxc.web.app import app

client = TestClient(app)


def _producto(**kwargs) -> Producto:
    defaults = {
        "producto_id": "1",
        "codigo": "SKU-1",
        "nombre": "ELITE API SP SAE 0W-20 (1x6)",
        "marca": "Global Oil",
        "volumen": Decimal("5.67"),
        "peso": Decimal("5.3"),
        "unidades_por_paleta": Decimal("150"),
    }
    defaults.update(kwargs)
    return Producto(**defaults)


def test_inventario_catalogo_deriva_presentacion_del_nombre():
    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto()]
    with patch("cxc.web.app.get_repo", return_value=repo):
        res = client.get("/api/inventario/catalogo")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["presentacion"] == "1X6"
    assert data[0]["litros"] == 5.67
    assert data[0]["unidades_por_paleta"] == 150.0


def test_inventario_catalogo_sin_parentesis_presentacion_vacia():
    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto(nombre="Agua Desmineralizada")]
    with patch("cxc.web.app.get_repo", return_value=repo):
        res = client.get("/api/inventario/catalogo")
    assert res.json()[0]["presentacion"] == ""


def test_inventario_catalogo_ordena_por_nombre():
    repo = MagicMock()
    repo.all_catalogo.return_value = [
        _producto(producto_id="1", nombre="Z Producto"),
        _producto(producto_id="2", nombre="A Producto"),
    ]
    with patch("cxc.web.app.get_repo", return_value=repo):
        res = client.get("/api/inventario/catalogo")
    nombres = [r["nombre"] for r in res.json()]
    assert nombres == ["A Producto", "Z Producto"]


def test_inventario_comparativo_usa_lista_vigente_y_suma_iva():
    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto(producto_id="100", nombre="Producto Comparado")]

    def fake_execute(model, method, args, kwargs=None):
        assert model == "product.pricelist.item"
        return [
            {"pricelist_id": [8, "Pago USD"], "product_tmpl_id": [100, "P"], "fixed_price": 100.0},
            {"pricelist_id": [5, "USD"], "product_tmpl_id": [100, "P"], "fixed_price": 90.0},
        ]

    with (
        patch("cxc.web.app.get_repo", return_value=repo),
        patch("cxc.web.app._connect", return_value=fake_execute),
        patch.object(
            app_module,
            "get_pricelist_vigente_por_grupo",
            return_value={
                "comercial_usd": "8",
                "comercial_ves": "5",
                "industrial_usd": None,
                "industrial_ves": None,
            },
        ),
    ):
        res = client.get("/api/inventario/comparativo?categoria=comercial")

    assert res.status_code == 200
    data = res.json()
    assert data["usd_lista_id"] == "8"
    assert data["ves_lista_id"] == "5"
    assert len(data["items"]) == 1
    item = data["items"][0]
    # IVA 16% (default de config en tests) sobre el precio fijo de la regla.
    assert item["precio_usd_con_iva"] == 116.0
    assert item["precio_ves_con_iva"] == 104.4


def test_inventario_comparativo_sin_lista_vigente_devuelve_items_vacios():
    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto()]
    with (
        patch("cxc.web.app.get_repo", return_value=repo),
        patch("cxc.web.app._connect", return_value=None),
        patch.object(
            app_module,
            "get_pricelist_vigente_por_grupo",
            return_value={k: None for k in app_module._CLASIFICACION_KEYS},
        ),
    ):
        res = client.get("/api/inventario/comparativo?categoria=industrial")
    assert res.status_code == 200
    data = res.json()
    assert data["usd_lista_id"] is None
    assert data["items"] == []


def test_inventario_comparativo_categoria_invalida_400():
    res = client.get("/api/inventario/comparativo?categoria=rara")
    assert res.status_code == 400


def test_pagina_inventario_incluida_en_permisos_de_todos_los_roles():
    from cxc.auth import ALL_PAGES, ROLES_PERMISOS

    assert "inventario" in ALL_PAGES
    for rol, permisos in ROLES_PERMISOS.items():
        assert "inventario" in permisos, f"rol {rol} sin acceso a inventario"


def test_inventario_listas_activas_muestra_vigentes_y_programadas(monkeypatch):
    from datetime import UTC, datetime

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 11, 30, 20, 0, 0)
            return base.replace(tzinfo=UTC) if tz else base

    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto(producto_id="100", nombre="ELITE 0W-20 (1x6)")]
    repo.get_config.return_value = None

    def fake_execute(model, method, args, kwargs=None):
        if model == "product.pricelist":
            return [
                {"id": 31, "name": "Pago USD Dic 2026", "currency_id": [1, "USD"], "active": True},
                {"id": 21, "name": "Pago VES Nov 2026", "currency_id": [1, "USD"], "active": True},
            ]
        if model == "product.pricelist.item":
            return [
                {
                    "pricelist_id": [21, "Pago VES Nov 2026"],
                    "product_tmpl_id": [100, "P"],
                    "fixed_price": 50.0,
                    "date_start": "2026-11-10 04:00:00",
                    "date_end": "2026-12-01 03:59:00",
                },
                {
                    "pricelist_id": [31, "Pago USD Dic 2026"],
                    "product_tmpl_id": [100, "P"],
                    "fixed_price": 60.0,
                    "date_start": "2026-12-01 04:00:00",
                    "date_end": False,
                },
            ]
        return []

    monkeypatch.setattr(app_module, "datetime", _FixedDatetime)
    with (
        patch("cxc.web.app.get_repo", return_value=repo),
        patch("cxc.web.app._connect", return_value=fake_execute),
        patch.object(app_module, "get_pricelist_mapeo", return_value={}),
        patch.object(app_module, "set_pricelist_mapeo"),
    ):
        res = client.get("/api/inventario/listas-activas")
        assert res.status_code == 200
        body = res.json()
        assert body["resumen"]["vigentes"] == 1
        assert body["resumen"]["futuras"] == 1
        assert body["lista_seleccionada"]["lista_id"] == 21
        assert body["lista_seleccionada"]["estado"] == "vigente"
        assert body["items"][0]["precio_sin_iva"] == 50.0
        assert body["items"][0]["precio_con_iva"] == 58.0

        # Permite inspeccionar manualmente una lista futura programada
        res_dic = client.get("/api/inventario/listas-activas?lista_id=31")
        assert res_dic.status_code == 200
        body_dic = res_dic.json()
        assert body_dic["lista_seleccionada"]["lista_id"] == 31
        assert body_dic["lista_seleccionada"]["estado"] == "futura"
        assert body_dic["items"][0]["precio_sin_iva"] == 60.0


def test_inventario_comparativo_dispara_autosync_si_no_hay_vigentes():
    repo = MagicMock()
    repo.all_catalogo.return_value = [_producto(producto_id="100", nombre="Producto AutoSync")]

    def fake_execute(model, method, args, kwargs=None):
        assert model == "product.pricelist.item"
        return [
            {
                "pricelist_id": [20, "Pago USD Nov 2026"],
                "product_tmpl_id": [100, "P"],
                "fixed_price": 100.0,
            },
            {
                "pricelist_id": [21, "Pago VES Nov 2026"],
                "product_tmpl_id": [100, "P"],
                "fixed_price": 120.0,
            },
        ]

    llamadas = {"n": 0}

    def fake_vigentes(r, ahora=None):
        llamadas["n"] += 1
        if llamadas["n"] == 1:
            return {k: None for k in app_module._CLASIFICACION_KEYS}
        return {
            "comercial_usd": "20",
            "comercial_ves": "21",
            "industrial_usd": None,
            "industrial_ves": None,
        }

    with (
        patch("cxc.web.app.get_repo", return_value=repo),
        patch("cxc.web.app._connect", return_value=fake_execute),
        patch.object(app_module, "get_pricelist_vigente_por_grupo", side_effect=fake_vigentes),
        patch.object(app_module, "sincronizar_vigencia_listas", return_value=2) as mock_sync,
        patch.object(app_module, "get_pricelist_mapeo", return_value={}),
    ):
        res = client.get("/api/inventario/comparativo?categoria=comercial")

    assert mock_sync.call_count == 1
    assert res.status_code == 200
    assert res.json()["usd_lista_id"] == "20"
    assert res.json()["ves_lista_id"] == "21"
