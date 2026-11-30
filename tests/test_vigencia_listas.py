"""La vigencia de las listas de precio la manda Odoo, no un tilde local.

Decisión del usuario (septiembre 2026): "la vigencia está en Odoo". El
campo ``vigente`` del mapeo unificado era una marca manual que se ponía una
vez y quedaba a la deriva. Cuando Odoo archivó las listas viejas (3, 4, 5,
7, 8, 9) y estrenó las de septiembre (10 a 19), el mapeo siguió declarando
vigentes a la 5, la 8 y la 9 -- listas que ya nadie usa.

Alimenta solo la tabla comparativa de Inventario. El motor de descuentos no
mira este campo: resuelve precios contra las listas configuradas como
VES/USD sin importar su vigencia.
"""

from __future__ import annotations

from cxc.web.app import sincronizar_vigencia_listas


class _Repo:
    def __init__(self, mapeo):
        self.cfg = {}
        self._mapeo = mapeo

    def get_config(self, k):
        return self.cfg.get(k)

    def set_config(self, k, v):
        self.cfg[k] = v


def _execute(activas: dict[int, bool]):
    def execute(model, method, args, kwargs=None):
        if model == "product.pricelist":
            return [{"id": i, "active": a} for i, a in activas.items()]
        return []

    return execute


def _preparar(monkeypatch, mapeo):
    """El mapeo vive detrás de un caché de proceso y un archivo JSON."""
    import cxc.web.app as app

    guardado = {}
    monkeypatch.setattr(app, "get_pricelist_mapeo", lambda repo=None: dict(mapeo))
    monkeypatch.setattr(
        app, "set_pricelist_mapeo", lambda m, repo=None: guardado.update({"mapeo": m})
    )
    return guardado


_MAPEO = {
    "5": {"moneda": "ves", "categoria": "comercial", "vigente": True},
    "8": {"moneda": "usd", "categoria": "comercial", "vigente": True},
    "9": {"moneda": "ves", "categoria": "industrial", "vigente": True},
    "15": {"moneda": "ves", "categoria": "industrial", "vigente": False},
}


def test_una_lista_archivada_en_odoo_deja_de_estar_vigente(monkeypatch) -> None:
    """El caso real de septiembre 2026."""
    g = _preparar(monkeypatch, _MAPEO)
    n = sincronizar_vigencia_listas(
        _Repo(_MAPEO), _execute({5: False, 8: False, 9: False, 15: True})
    )
    assert n == 4
    m = g["mapeo"]
    assert [m[k]["vigente"] for k in ("5", "8", "9", "15")] == [False, False, False, True]


def test_no_toca_la_moneda_ni_la_categoria(monkeypatch) -> None:
    g = _preparar(monkeypatch, _MAPEO)
    sincronizar_vigencia_listas(_Repo(_MAPEO), _execute({5: False, 8: False, 9: False, 15: True}))
    assert g["mapeo"]["9"]["categoria"] == "industrial"
    assert g["mapeo"]["9"]["moneda"] == "ves"


def test_sin_cambios_no_reescribe_nada(monkeypatch) -> None:
    g = _preparar(monkeypatch, _MAPEO)
    assert sincronizar_vigencia_listas(_Repo(_MAPEO), _execute({5: True, 8: True, 9: True})) == 0
    assert g == {}


def test_una_lista_que_odoo_no_reporta_se_deja_como_esta(monkeypatch) -> None:
    g = _preparar(monkeypatch, _MAPEO)
    sincronizar_vigencia_listas(_Repo(_MAPEO), _execute({15: True}))
    assert g["mapeo"]["5"]["vigente"] is True


def test_sin_odoo_no_revienta(monkeypatch) -> None:
    _preparar(monkeypatch, _MAPEO)
    assert sincronizar_vigencia_listas(_Repo(_MAPEO), None) == 0
    assert sincronizar_vigencia_listas(_Repo(_MAPEO), _execute({})) == 0


def test_un_error_de_odoo_no_tumba_el_ciclo(monkeypatch) -> None:
    _preparar(monkeypatch, _MAPEO)

    def revienta(*a, **k):
        raise RuntimeError("Odoo caído")

    assert sincronizar_vigencia_listas(_Repo(_MAPEO), revienta) == 0


def test_evaluar_vigencia_noviembre_vs_diciembre_caracas() -> None:
    from datetime import UTC, datetime

    from cxc.engine.listas import evaluar_vigencia_lista

    reglas_nov = [
        {"date_start": "2026-11-10 04:00:00", "date_end": "2026-12-01 03:59:00"},
    ]
    reglas_dic = [
        {"date_start": "2026-12-01 04:00:00", "date_end": False},
    ]

    # 30-nov-2026 23:59 VET == 01-dic-2026 03:59 UTC -> Nov vigente, Dic programada
    ahora_30_nov = datetime(2026, 12, 1, 3, 59, 0, tzinfo=UTC)
    v_nov_antes = evaluar_vigencia_lista(active=True, reglas=reglas_nov, ahora=ahora_30_nov)
    v_dic_antes = evaluar_vigencia_lista(active=True, reglas=reglas_dic, ahora=ahora_30_nov)
    assert v_nov_antes.estado == "vigente"
    assert v_nov_antes.vigente_ahora is True
    assert v_nov_antes.hasta_local == "2026-11-30 23:59"
    assert v_dic_antes.estado == "futura"
    assert v_dic_antes.vigente_ahora is False
    assert v_dic_antes.desde_local == "2026-12-01 00:00"

    # 01-dic-2026 00:00 VET == 01-dic-2026 04:00 UTC -> Nov vencida, Dic vigente
    ahora_01_dic = datetime(2026, 12, 1, 4, 0, 0, tzinfo=UTC)
    v_nov_desp = evaluar_vigencia_lista(active=True, reglas=reglas_nov, ahora=ahora_01_dic)
    v_dic_desp = evaluar_vigencia_lista(active=True, reglas=reglas_dic, ahora=ahora_01_dic)
    assert v_nov_desp.estado == "vencida"
    assert v_nov_desp.vigente_ahora is False
    assert v_dic_desp.estado == "vigente"
    assert v_dic_desp.vigente_ahora is True


def test_autodiscovery_nuevas_listas_pares_y_transicion_vigente(monkeypatch) -> None:
    import json
    from datetime import UTC, datetime

    import cxc.web.app as app

    guardado: dict[str, object] = {}
    repo = _Repo({})
    # Simula un par manual existente que no debe ser sobrescrito
    repo.set_config("pricelist_pares", json.dumps({"10": "11"}))

    monkeypatch.setattr(app, "get_pricelist_mapeo", lambda r=None: dict(guardado.get("mapeo", {})))
    monkeypatch.setattr(app, "set_pricelist_mapeo", lambda m, r=None: guardado.update({"mapeo": m}))

    def fake_execute(model, method, args, kwargs=None):
        if model == "product.pricelist":
            return [
                {
                    "id": 10,
                    "active": False,
                    "name": "Pago VES Sept 2026",
                    "currency_id": [1, "USD"],
                },
                {"id": 20, "active": True, "name": "Pago USD Nov 2026", "currency_id": [1, "USD"]},
                {"id": 21, "active": True, "name": "Pago VES Nov 2026", "currency_id": [1, "USD"]},
                {
                    "id": 28,
                    "active": True,
                    "name": "Industrial 4% USD Nov 2026",
                    "currency_id": [1, "USD"],
                },
                {
                    "id": 29,
                    "active": True,
                    "name": "Industrial 4% VES Nov 2026",
                    "currency_id": [1, "USD"],
                },
                {"id": 30, "active": True, "name": "Pago VES Dic 2026", "currency_id": [1, "USD"]},
                {"id": 31, "active": True, "name": "Pago USD Dic 2026", "currency_id": [1, "USD"]},
            ]
        if model == "product.pricelist.item":
            items = []
            for pid in (20, 21, 28, 29):
                items.append(
                    {
                        "pricelist_id": [pid, ""],
                        "date_start": "2026-11-10 04:00:00",
                        "date_end": "2026-12-01 03:59:00",
                    }
                )
            for pid in (30, 31):
                items.append(
                    {
                        "pricelist_id": [pid, ""],
                        "date_start": "2026-12-01 04:00:00",
                        "date_end": False,
                    }
                )
            return items
        return []

    ahora_nov = datetime(2026, 11, 30, 18, 0, 0, tzinfo=UTC)
    cambios = sincronizar_vigencia_listas(repo, fake_execute, ahora=ahora_nov)
    assert cambios == 6  # las 6 activas nuevas (la 10 archivada no se agrega)

    m = guardado["mapeo"]
    assert isinstance(m, dict)
    assert m["21"]["vigente"] is True
    assert m["21"]["estado_vigencia"] == "vigente"
    assert m["21"]["moneda"] == "ves"
    assert m["21"]["ruta"] == "bcv"
    assert m["29"]["categoria"] == "industrial"
    assert m["30"]["vigente"] is False
    assert m["30"]["estado_vigencia"] == "futura"

    pares = json.loads(repo.get_config("pricelist_pares"))
    assert pares["10"] == "11"  # par manual intacto
    assert pares["21"] == "20"
    assert pares["29"] == "28"
    assert pares["30"] == "31"
    assert "20" in repo.get_config("valid_pricelists_usd")
    assert "21" in repo.get_config("valid_pricelists_ves")

    # Transición horaria automática sin volver a llamar Odoo
    vig_nov = app.get_pricelist_vigente_por_grupo(repo, ahora=ahora_nov)
    assert vig_nov["comercial_ves"] == "21"
    assert vig_nov["comercial_usd"] == "20"
    assert vig_nov["industrial_ves"] == "29"

    ahora_dic = datetime(2026, 12, 1, 4, 5, 0, tzinfo=UTC)
    vig_dic = app.get_pricelist_vigente_por_grupo(repo, ahora=ahora_dic)
    assert vig_dic["comercial_ves"] == "30"
    assert vig_dic["comercial_usd"] == "31"
