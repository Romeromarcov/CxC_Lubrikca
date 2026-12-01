"""Servicio de Documentos Operativos (Pagos, Facturas de Proveedor, Pagos a Proveedor y Gastos)."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from cxc.capturas.modelos import buscar_orden_por_ref, es_efectivo, normalizar_nombre
from cxc.capturas.repositorio import RepoCapturas
from cxc.capturas.servicio import _Incompleto, resolver_diario
from cxc.db.locks import advisory_lock_engine
from cxc.decimal_utils import q2
from cxc.engine.saldos_propios import indice_tasas_bcv_local, tasa_bcv_en_fecha
from cxc.odoo.directorio import (
    ContactoOdoo,
    CuentaContable,
    proponer_clasificacion_gastos,
)
from cxc.odoo.escritura import (
    NOTA_PROVEEDOR_DE_DOCUMENTO,
    EscritorOdoo,
    OdooEscrituraError,
)
from cxc.repositories import Repository

from .contabilidad_gastos import (
    cargar_config_gastos,
    resolver_cuenta_credito_gasto,
    resolver_cuenta_debito_gasto,
)
from .cuentas_receptoras import CuentaReceptora, _mismo_rif, validar_destino_pago
from .modelos import (
    BORRADOR,
    CATEGORIAS_GASTO,
    CONFIRMADO_CXC,
    ENVIADO_ODOO,
    ERROR_ODOO,
    INCOMPLETO,
    PENDIENTE_APROBACION,
    RECHAZADO,
    TIPO_FACTURA_PROVEEDOR,
    TIPO_GASTO,
    TIPO_PAGO,
    TIPO_PAGO_PROVEEDOR,
    TIPOS_OPERATIVOS,
    DocumentoOperativo,
    OperativoEstadoInvalido,
    OperativoInvalido,
    OperativoNoEncontrado,
    OperativoYaEnviado,
    extraer_campos_canonicos,
)
from .repositorio import RepoOperativos
from .terceros import CuentaTercero, RepoCuentasTerceros
from .validador import listar_diarios_bancarios, validar_documento_operativo

logger = logging.getLogger("cxc.operativos.servicio")

FabricaEscritor = Callable[[], EscritorOdoo | None]
ProveedorContactos = Callable[[], Sequence[ContactoOdoo]]
ProveedorCuentas = Callable[[], Sequence[CuentaContable]]


def _sin_lista(fn: ProveedorContactos | None) -> Sequence[ContactoOdoo]:
    if fn is None:
        return ()
    try:
        return fn()
    except Exception as e:
        logger.warning("No se pudo consultar contactos de Odoo para validación: %s", e)
        return ()


def _sin_cuentas(fn: ProveedorCuentas | None) -> Sequence[CuentaContable]:
    if fn is None:
        return ()
    try:
        return fn()
    except Exception as e:
        logger.warning("No se pudo consultar plan de cuentas de Odoo para validación: %s", e)
        return ()


class ServicioOperativos:
    """Gestiona ciclo de vida, validación en vivo, Preview, aprobación CxC y envío a Odoo."""

    def __init__(
        self,
        repo: RepoOperativos,
        fabrica_escritor: FabricaEscritor,
        *,
        repo_cxc: Repository | None = None,
        obtener_contactos: ProveedorContactos | None = None,
        obtener_cuentas: ProveedorCuentas | None = None,
        diarios_extra: dict[str, int] | None = None,
        repo_capturas: RepoCapturas | None = None,
        repo_terceros: RepoCuentasTerceros | None = None,
        repo_cuentas_receptoras: Any | None = None,
    ) -> None:
        self._repo = repo
        self._fabrica = fabrica_escritor
        self._repo_cxc = repo_cxc
        self._obtener_contactos = obtener_contactos
        self._obtener_cuentas = obtener_cuentas
        self._diarios_extra = diarios_extra or {}
        self._repo_capturas = repo_capturas
        self._repo_terceros = repo_terceros
        self._repo_cuentas_receptoras = repo_cuentas_receptoras

    def _cuentas_terceros(self, *, solo_activas: bool = False) -> list[CuentaTercero]:
        if self._repo_terceros is None:
            return []
        try:
            return self._repo_terceros.listar(solo_activas=solo_activas)
        except Exception as e:
            logger.warning("No se pudo listar cuentas de terceros: %s", e)
            return []

    def _cuentas_receptoras_activas(self) -> list[CuentaReceptora]:
        if self._repo_cuentas_receptoras is None:
            return []
        try:
            return list(
                self._repo_cuentas_receptoras.listar(solo_activas=True, solo_propias=True)
            )
        except Exception as e:
            logger.warning("No se pudo listar cuentas receptoras propias: %s", e)
            return []

    def catalogos(self) -> dict[str, Any]:
        cuentas = list(_sin_cuentas(self._obtener_cuentas))
        cuentas_gasto = [
            c.a_dict()
            for c in cuentas
            if c.grupo in ("gastos", "activo")
            and c.account_type not in ("asset_receivable", "asset_cash")
        ]
        cuentas_contrapartida = [
            c.a_dict()
            for c in cuentas
            if c.account_type == "asset_cash" or c.code.startswith(("1.1.1", "1101", "111"))
        ]
        propuestas = proponer_clasificacion_gastos(cuentas) if cuentas else []
        diarios_compras: list[dict[str, Any]] = []
        diarios_generales: list[dict[str, Any]] = []
        try:
            escritor = self._fabrica()
            if escritor is not None:
                ves_id = escritor.diario_compras_ves_id()
                if ves_id is not None:
                    diarios_compras.append(
                        {
                            "id": ves_id,
                            "nombre": "Diario Compras VES (Por defecto)",
                            "defecto": True,
                        }
                    )
                diarios_generales = escritor.diarios_generales()
        except Exception:
            pass

        return {
            "diarios_bancarios": listar_diarios_bancarios(self._diarios_extra),
            "diarios_compras": diarios_compras,
            "diarios_generales": diarios_generales,
            "categorias_gasto": list(CATEGORIAS_GASTO),
            "cuentas_contables": cuentas_gasto[:400],
            "cuentas_contrapartida": cuentas_contrapartida[:150],
            "propuestas_categorias": propuestas,
            "cuentas_terceros": [c.a_dict() for c in self._cuentas_terceros(solo_activas=True)],
            "cuentas_receptoras": [c.a_dict() for c in self._cuentas_receptoras_activas()],
        }

    def validar_en_vivo(
        self, tipo: str, raw_datos: dict[str, Any], *, excluir_id: int | None = None
    ) -> dict[str, Any]:
        if tipo not in TIPOS_OPERATIVOS:
            raise OperativoInvalido(f"Tipo de documento operativo inválido: {tipo!r}.")
        contactos = _sin_lista(self._obtener_contactos)
        cuentas = _sin_cuentas(self._obtener_cuentas)
        datos, validacion = validar_documento_operativo(
            tipo,
            raw_datos,
            excluir_id=excluir_id,
            repo_operativos=self._repo,
            repo_cxc=self._repo_cxc,
            contactos_odoo=contactos,
            cuentas_odoo=cuentas,
            diarios_extra=self._diarios_extra,
            cuentas_terceros=self._cuentas_terceros(solo_activas=False),
            cuentas_receptoras=self._cuentas_receptoras_activas(),
        )
        return {
            "tipo": tipo,
            "datos_normalizados": {
                k: (
                    v.isoformat()
                    if hasattr(v, "isoformat")
                    else (float(v) if isinstance(v, Decimal) else v)
                )
                for k, v in datos.items()
            },
            **validacion,
        }

    def _aplicar_sugerencias(
        self,
        datos: dict[str, Any],
        validacion: dict[str, Any],
        *,
        sobreescribir_manual: bool = False,
    ) -> None:
        contraparte = validacion.get("contraparte_resuelta")
        if isinstance(contraparte, dict):
            if not datos.get("partner_odoo_id") and contraparte.get("id"):
                datos["partner_odoo_id"] = int(contraparte["id"])
            if not datos.get("contraparte_nombre") and contraparte.get("nombre"):
                datos["contraparte_nombre"] = str(contraparte["nombre"])
            if not datos.get("rif") and contraparte.get("rif"):
                datos["rif"] = str(contraparte["rif"])

        diario_sug = validacion.get("diario_sugerido")
        if (
            isinstance(diario_sug, dict)
            and diario_sug.get("id")
            and (sobreescribir_manual or not datos.get("diario_id"))
        ):
            datos["diario_id"] = int(diario_sug["id"])
            datos["diario_nombre"] = str(diario_sug.get("nombre") or "")

        cuenta_sug = validacion.get("cuenta_sugerida")
        if (
            isinstance(cuenta_sug, dict)
            and cuenta_sug.get("id")
            and not datos.get("cuenta_contable_id")
        ):
            datos["cuenta_contable_id"] = int(cuenta_sug["id"])
            datos["cuenta_contable_codigo"] = str(cuenta_sug.get("code") or "")
            datos["cuenta_contable_nombre"] = str(cuenta_sug.get("name") or "")

        if datos.get("tipo") == TIPO_GASTO and not datos.get("categoria"):
            cat_sug = str(validacion.get("categoria_sugerida") or "").strip()
            if cat_sug:
                datos["categoria"] = cat_sug

    def crear(
        self,
        raw_datos: dict[str, Any],
        *,
        origen: str = "web",
        captura_id: int | None = None,
        actor: str = "",
    ) -> DocumentoOperativo:
        if captura_id is not None:
            previo = self._repo.obtener_por_captura(captura_id)
            if previo is not None:
                if previo.estado == ENVIADO_ODOO:
                    return previo
                return self.editar(previo.documento_id, raw_datos, actor=actor or "bot")

        tipo = str(raw_datos.get("tipo") or raw_datos.get("kind") or "").strip()
        if tipo not in TIPOS_OPERATIVOS:
            raise OperativoInvalido(f"Tipo de documento operativo inválido: {tipo!r}.")

        contactos = _sin_lista(self._obtener_contactos)
        cuentas = _sin_cuentas(self._obtener_cuentas)
        datos, validacion = validar_documento_operativo(
            tipo,
            raw_datos,
            repo_operativos=self._repo,
            repo_cxc=self._repo_cxc,
            contactos_odoo=contactos,
            cuentas_odoo=cuentas,
            diarios_extra=self._diarios_extra,
            cuentas_terceros=self._cuentas_terceros(solo_activas=False),
            cuentas_receptoras=self._cuentas_receptoras_activas(),
        )
        self._aplicar_sugerencias(datos, validacion)

        faltantes = list(validacion.get("faltantes") or [])
        estado = INCOMPLETO if faltantes else PENDIENTE_APROBACION

        campos = {
            **datos,
            "token_preview": secrets.token_urlsafe(18),
            "estado": estado,
            "origen": origen,
            "captura_id": captura_id,
            "validacion": validacion,
            "faltantes": faltantes,
            "creado_por": actor or ("bot_telegram" if origen == "bot" else "usuario"),
        }
        return self._repo.crear(campos)

    def obtener(self, documento_id: int) -> DocumentoOperativo:
        doc = self._repo.obtener(documento_id)
        if doc is None:
            raise OperativoNoEncontrado(f"Documento operativo #{documento_id} no encontrado.")
        return doc

    def obtener_por_token(self, token_preview: str) -> DocumentoOperativo:
        doc = self._repo.obtener_por_token(token_preview)
        if doc is None:
            raise OperativoNoEncontrado("Comprobante no encontrado.")
        return doc

    def listar(
        self,
        *,
        tipo: str | None = None,
        grupo: str | None = None,
        estado: str | None = None,
        q: str | None = None,
        es_zelle_tercero: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DocumentoOperativo], int, dict[str, int]]:
        return self._repo.listar(
            tipo=tipo,
            grupo=grupo,
            estado=estado,
            q=q,
            es_zelle_tercero=es_zelle_tercero,
            limit=limit,
            offset=offset,
        )

    def _merge_para_edicion(
        self, doc: DocumentoOperativo, cambios: dict[str, Any]
    ) -> dict[str, Any]:
        """Combina valores actuales con cambios explícitos del editor."""
        base: dict[str, Any] = {
            "tipo": doc.tipo,
            "partner_odoo_id": doc.partner_odoo_id,
            "contraparte_nombre": doc.contraparte_nombre,
            "rif": doc.rif,
            "monto": doc.monto,
            "base_imponible": doc.base_imponible,
            "iva": doc.iva,
            "moneda": doc.moneda,
            "metodo_pago": doc.metodo_pago,
            "banco": doc.banco,
            "diario_id": doc.diario_id,
            "diario_nombre": doc.diario_nombre,
            "cuenta_contable_id": doc.cuenta_contable_id,
            "cuenta_contable_codigo": doc.cuenta_contable_codigo,
            "cuenta_contable_nombre": doc.cuenta_contable_nombre,
            "referencia": doc.referencia,
            "numero_documento": doc.numero_documento,
            "numero_control": doc.numero_control,
            "pedido_ref": doc.pedido_ref,
            "factura_ref": doc.factura_ref,
            "orden_ref": doc.orden_ref,
            "categoria": doc.categoria,
            "concepto": doc.concepto,
            "sin_factura": doc.sin_factura,
            "fecha_documento": doc.fecha_documento.isoformat() if doc.fecha_documento else None,
            "fecha_vencimiento": (
                doc.fecha_vencimiento.isoformat() if doc.fecha_vencimiento else None
            ),
            "proveedor_telefono": doc.proveedor_telefono,
            "proveedor_email": doc.proveedor_email,
            "proveedor_direccion": doc.proveedor_direccion,
            "es_zelle_tercero": doc.es_zelle_tercero,
            "cuenta_tercero_id": doc.cuenta_tercero_id,
            "beneficiario_tercero": doc.beneficiario_tercero,
            "lote_caja_chica_id": doc.lote_caja_chica_id,
            "cuenta_contrapartida_id": doc.cuenta_contrapartida_id,
            "conciliado_banco_huella": doc.conciliado_banco_huella,
            "notas": doc.notas,
            **((doc.validacion or {}).get("datos_destino") or {}),
        }
        cambios_norm = dict(cambios)
        if cambios_norm.get("es_zelle_tercero") is False and not cambios_norm.get(
            "cuenta_tercero_id"
        ):
            cambios_norm["cuenta_tercero_id"] = None
            cambios_norm["beneficiario_tercero"] = cambios_norm.get("beneficiario_tercero") or ""
        if "contraparte_nombre" not in cambios_norm:
            for alias in ("cliente", "proveedor", "nombre"):
                if alias in cambios_norm and cambios_norm[alias] not in (None, ""):
                    cambios_norm["contraparte_nombre"] = cambios_norm[alias]
                    break
        if "monto" not in cambios_norm and "monto_total" in cambios_norm:
            cambios_norm["monto"] = cambios_norm["monto_total"]
        if "numero_documento" not in cambios_norm and "numero_factura" in cambios_norm:
            cambios_norm["numero_documento"] = cambios_norm["numero_factura"]
        if "fecha_documento" not in cambios_norm:
            for alias_f in ("fecha_pago", "fecha_emision"):
                if alias_f in cambios_norm:
                    cambios_norm["fecha_documento"] = cambios_norm[alias_f]
                    break

        norm_cambios = extraer_campos_canonicos(doc.tipo, {**base, **cambios_norm})
        # Respetar borrado explícito de campos clave cuando vienen como "" o None en cambios
        for k in (
            "referencia",
            "numero_documento",
            "numero_control",
            "banco",
            "diario_id",
            "cuenta_contable_id",
            "partner_odoo_id",
            "pedido_ref",
            "factura_ref",
            "orden_ref",
            "cuenta_tercero_id",
            "beneficiario_tercero",
            "lote_caja_chica_id",
            "cuenta_contrapartida_id",
            "conciliado_banco_huella",
            "banco_origen",
            "banco_destino",
            "cuenta_destino",
            "rif_destino",
            "telefono_destino",
            "titular_destino",
            "email_destino",
            "notas",
        ):
            if k in cambios and cambios[k] in (None, ""):
                norm_cambios[k] = None if k.endswith("_id") else ""
        if cambios.get("es_zelle_tercero") is False and "cuenta_tercero_id" not in cambios:
            norm_cambios["cuenta_tercero_id"] = None
            norm_cambios["es_zelle_tercero"] = False
        if "banco" in cambios and "diario_id" not in cambios:
            norm_cambios["diario_id"] = None
            norm_cambios["diario_nombre"] = ""
        if doc.tipo == TIPO_GASTO and "sin_factura" not in cambios:
            norm_cambios["sin_factura"] = not bool(norm_cambios.get("numero_documento"))
        elif cambios.get("sin_factura") is True and not cambios.get("numero_documento"):
            norm_cambios["numero_documento"] = ""
        return norm_cambios

    def editar(
        self, documento_id: int, cambios: dict[str, Any], *, actor: str = ""
    ) -> DocumentoOperativo:
        doc = self.obtener(documento_id)
        if doc.estado == ENVIADO_ODOO:
            raise OperativoYaEnviado(f"{doc.numero} ya fue enviado a Odoo ({doc.odoo_ref}).")
        fusionado = self._merge_para_edicion(doc, cambios)
        contactos = _sin_lista(self._obtener_contactos)
        cuentas = _sin_cuentas(self._obtener_cuentas)
        datos, validacion = validar_documento_operativo(
            doc.tipo,
            fusionado,
            excluir_id=doc.documento_id,
            repo_operativos=self._repo,
            repo_cxc=self._repo_cxc,
            contactos_odoo=contactos,
            cuentas_odoo=cuentas,
            diarios_extra=self._diarios_extra,
            cuentas_terceros=self._cuentas_terceros(solo_activas=False),
            cuentas_receptoras=self._cuentas_receptoras_activas(),
        )
        # Si cambió cuenta_contable_id manualmente, completar código y nombre desde plan de cuentas
        if datos.get("cuenta_contable_id") and cuentas:
            cta_obj = next((c for c in cuentas if c.id == int(datos["cuenta_contable_id"])), None)
            if cta_obj:
                datos["cuenta_contable_codigo"] = cta_obj.code
                datos["cuenta_contable_nombre"] = cta_obj.name
        self._aplicar_sugerencias(datos, validacion)

        faltantes = list(validacion.get("faltantes") or [])
        if faltantes:
            nuevo_estado = INCOMPLETO
        elif doc.confirmado_cxc:
            nuevo_estado = CONFIRMADO_CXC
        else:
            nuevo_estado = PENDIENTE_APROBACION
        return self._repo.actualizar(
            doc.documento_id,
            {
                **datos,
                "estado": nuevo_estado,
                "validacion": validacion,
                "faltantes": faltantes,
                "error_odoo": "",
            },
        )

    def confirmar_por_token(
        self, token_preview: str, cambios: dict[str, Any] | None = None, *, actor: str = "preview"
    ) -> DocumentoOperativo:
        """Completa datos faltantes de un borrador ``INCOMPLETO`` desde el Preview público.

        Nunca permite mutar documentos ya confirmados (``CONFIRMADO_CXC``), pendientes de
        aprobación ni enviados/rechazados, ni editar campos financieros/contables.
        """
        doc = self.obtener_por_token(token_preview)
        if doc.estado == ENVIADO_ODOO:
            raise OperativoYaEnviado(f"{doc.numero} ya fue enviado a Odoo ({doc.odoo_ref}).")
        if doc.estado == RECHAZADO:
            raise OperativoEstadoInvalido(f"{doc.numero} fue rechazado y no puede reactivarse.")
        if doc.estado != INCOMPLETO:
            raise OperativoEstadoInvalido(
                f"{doc.numero} está en estado {doc.estado} y no puede "
                "modificarse desde el enlace público."
            )
        campos_publicos_permitidos = {
            "referencia",
            "banco",
            "banco_origen",
            "banco_destino",
            "cuenta_destino",
            "rif_destino",
            "rif_cedula_destino",
            "telefono_destino",
            "correo_destino",
            "email_destino",
            "titular_destino",
            "beneficiario_destino",
            "fecha",
            "fecha_pago",
            "fecha_emision",
            "fecha_documento",
            "contraparte_nombre",
            "cliente",
            "proveedor",
            "nombre",
            "rif",
            "numero_documento",
            "numero_factura",
            "numero_control",
            "concepto",
            "notas",
        }
        cambios_limpios = {
            k: v for k, v in (cambios or {}).items() if k in campos_publicos_permitidos
        }
        actualizado = self.editar(doc.documento_id, cambios_limpios, actor=actor)
        if actualizado.faltantes:
            raise OperativoInvalido(
                "Faltan datos obligatorios: " + ", ".join(actualizado.faltantes),
                list(actualizado.faltantes),
            )
        return actualizado

    def rechazar(
        self, documento_id: int, *, motivo: str = "", actor: str = ""
    ) -> DocumentoOperativo:
        doc = self.obtener(documento_id)
        if doc.estado == ENVIADO_ODOO:
            raise OperativoYaEnviado(
                f"{doc.numero} ya está en Odoo ({doc.odoo_ref}) y no puede rechazarse aquí."
            )
        return self._repo.actualizar(
            doc.documento_id,
            {
                "estado": RECHAZADO,
                "rechazo_motivo": motivo.strip(),
                "aprobado_por": actor,
                "aprobado_en": datetime.now(),
            },
        )

    def _verificar_partner_id(self, escritor: EscritorOdoo, pid: int | None) -> int | None:
        if pid is None:
            return None
        if escritor.leer_partner(pid) is None:
            return None
        return pid

    def _rif_es_de_lubrikca(self, doc: DocumentoOperativo, rif: str) -> bool:
        if not rif:
            return False
        datos_dest = (doc.validacion or {}).get("datos_destino") or {}
        rif_dest = str(datos_dest.get("rif_destino") or "").strip()
        if rif_dest and _mismo_rif(rif, rif_dest):
            return True
        return any(
            getattr(cr, "titular_rif", "") and _mismo_rif(rif, str(cr.titular_rif))
            for cr in self._cuentas_receptoras_activas()
        )

    def _invalidar_cache_y_sincronizar_partner(
        self,
        partner_id: int,
        escritor: EscritorOdoo,
        *,
        rol: str = "proveedor",
        datos: dict[str, Any] | None = None,
    ) -> None:
        """Limpia la caché del directorio y refleja el partner creado/usado en maestro/clientes."""
        try:
            from cxc.web.directorio_api import limpiar_cache_directorio

            limpiar_cache_directorio()
        except Exception:
            pass
        ficha: dict[str, Any] = {}
        try:
            ficha = escritor.leer_partner(partner_id) or {}
        except Exception:
            ficha = {}
        nombre = str(ficha.get("name") or (datos or {}).get("nombre") or "").strip()
        if not nombre:
            return
        try:
            if self._repo_cxc is not None and hasattr(self._repo_cxc, "upsert_clientes"):
                from cxc.models import Cliente

                self._repo_cxc.upsert_clientes(
                    [Cliente(cliente_id=str(partner_id), nombre=nombre, vendedor_email="")]
                )
        except Exception:
            pass
        eng = getattr(self._repo, "_engine", None)
        if eng is not None:
            try:
                from cxc.contactos.repositorio import RepoContactosSQL
                from cxc.contactos.servicio import ServicioContactos

                svc_c = ServicioContactos(RepoContactosSQL(eng), engine=eng)
                c_rank = int(ficha.get("customer_rank") or 0)
                s_rank = int(ficha.get("supplier_rank") or 0)
                clasif = (
                    "ambos"
                    if (c_rank > 0 and s_rank > 0)
                    else ("proveedor" if (s_rank > 0 or rol == "proveedor") else "cliente")
                )
                svc_c.sincronizar_desde_odoo(
                    [
                        {
                            "id": partner_id,
                            "nombre": nombre,
                            "rif": str(ficha.get("vat") or (datos or {}).get("rif") or ""),
                            "email": str(ficha.get("email") or (datos or {}).get("email") or ""),
                            "telefono": str(
                                ficha.get("phone")
                                or ficha.get("mobile")
                                or (datos or {}).get("telefono")
                                or ""
                            ),
                            "direccion": str(
                                ficha.get("street") or (datos or {}).get("direccion") or ""
                            ),
                            "clasificacion": clasif,
                            "es_borrador_telegram": False,
                            "notas": str(ficha.get("comment") or ""),
                        }
                    ]
                )
            except Exception as exc:
                logger.debug(
                    "No se pudo reflejar partner #%s en contactos_maestro: %s", partner_id, exc
                )

    def _resolver_cliente_pago(self, doc: DocumentoOperativo, escritor: EscritorOdoo) -> int:
        pid = self._verificar_partner_id(escritor, doc.partner_odoo_id)
        if pid is not None:
            return pid
        if doc.rif and not self._rif_es_de_lubrikca(doc, doc.rif):
            ids_r = escritor.partners_por_rif(doc.rif)
            if len(ids_r) == 1:
                return ids_r[0]
            if len(ids_r) > 1:
                raise OperativoInvalido(
                    f"El RIF {doc.rif} corresponde a varios contactos en Odoo; "
                    "selecciona el cliente en el editor.",
                    ["partner_odoo_id"],
                )
        if doc.contraparte_nombre:
            ids_n = escritor.partners_por_nombre(doc.contraparte_nombre)
            if len(ids_n) == 1:
                return ids_n[0]
            if len(ids_n) > 1:
                raise OperativoInvalido(
                    f"Hay {len(ids_n)} contactos llamados «{doc.contraparte_nombre}» "
                    "en Odoo; selecciona el correcto.",
                    ["partner_odoo_id"],
                )
            # Respaldo insensible a acentos/espacios sobre el directorio leído de Odoo
            nom_norm = normalizar_nombre(doc.contraparte_nombre)
            if nom_norm:
                contactos = _sin_lista(self._obtener_contactos)
                exactos_dir = [
                    c.id
                    for c in contactos
                    if normalizar_nombre(c.nombre) == nom_norm
                ]
                if len(exactos_dir) == 1 and escritor.leer_partner(exactos_dir[0]) is not None:
                    return exactos_dir[0]
                if len(exactos_dir) > 1:
                    raise OperativoInvalido(
                        f"Hay {len(exactos_dir)} contactos llamados «{doc.contraparte_nombre}» "
                        "en Odoo; selecciona el correcto.",
                        ["partner_odoo_id"],
                    )
        if doc.pedido_ref:
            so = buscar_orden_por_ref(self._repo_cxc, doc.pedido_ref)
            if so is not None and str(so.cliente_id).isdigit():
                cid = int(str(so.cliente_id))
                if escritor.leer_partner(cid) is not None:
                    return cid
            fn_orden = getattr(escritor, "partner_de_orden", None)
            if callable(fn_orden):
                encontrado = fn_orden(doc.pedido_ref)
                if encontrado is not None:
                    return int(encontrado[0])
        raise OperativoInvalido(
            "No pude identificar al cliente en Odoo. Edita el documento "
            "y selecciona el cliente exacto.",
            ["partner_odoo_id"],
        )

    def _resolver_proveedor_pago(self, doc: DocumentoOperativo, escritor: EscritorOdoo) -> int:
        pid = self._verificar_partner_id(escritor, doc.partner_odoo_id)
        if pid is not None:
            return pid
        if doc.rif:
            ids_r = escritor.partners_por_rif(doc.rif)
            if len(ids_r) == 1:
                return ids_r[0]
            if len(ids_r) > 1:
                raise OperativoInvalido(
                    f"El RIF {doc.rif} está duplicado en Odoo; "
                    "selecciona el proveedor en el editor.",
                    ["partner_odoo_id"],
                )
        if doc.contraparte_nombre:
            for buscador in (escritor.proveedores_por_nombre, escritor.partners_por_nombre):
                ids_n = buscador(doc.contraparte_nombre)
                if len(ids_n) == 1:
                    return ids_n[0]
                if len(ids_n) > 1:
                    raise OperativoInvalido(
                        f"«{doc.contraparte_nombre}» es ambiguo en Odoo; "
                        "selecciona el proveedor correcto.",
                        ["partner_odoo_id"],
                    )
        raise OperativoInvalido(
            "El proveedor no existe en Odoo. Selecciona un proveedor o créalo primero.",
            ["partner_odoo_id"],
        )

    def _resolver_o_crear_proveedor_doc(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str
    ) -> tuple[int, bool]:
        clave_lock = doc.rif or doc.contraparte_nombre or str(doc.documento_id)
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "resolver_proveedor_odoo", clave_lock.strip().lower()):
            return self._resolver_o_crear_proveedor_doc_locked(doc, escritor, marca)

    def _resolver_o_crear_proveedor_doc_locked(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str
    ) -> tuple[int, bool]:
        pid = self._verificar_partner_id(escritor, doc.partner_odoo_id)
        if pid is not None:
            return pid, False
        propio = escritor.partner_por_marca(marca)
        if propio is not None:
            return propio, True
        if doc.rif:
            ids_r = escritor.partners_por_rif(doc.rif)
            if len(ids_r) == 1:
                return ids_r[0], False
            if len(ids_r) > 1:
                raise OperativoInvalido(
                    f"El RIF {doc.rif} aparece en {len(ids_r)} contactos de Odoo; "
                    "selecciona el proveedor.",
                    ["partner_odoo_id"],
                )
        if doc.contraparte_nombre:
            for buscador in (escritor.proveedores_por_nombre, escritor.partners_por_nombre):
                ids_n = buscador(doc.contraparte_nombre)
                if len(ids_n) == 1:
                    return ids_n[0], False
                if len(ids_n) > 1:
                    raise OperativoInvalido(
                        f"Hay {len(ids_n)} contactos llamados «{doc.contraparte_nombre}»; "
                        "selecciona el proveedor.",
                        ["partner_odoo_id"],
                    )
        if not doc.contraparte_nombre:
            raise OperativoInvalido(
                "Indica el nombre del proveedor para poder crearlo en Odoo.",
                ["contraparte_nombre"],
            )
        datos_prov = {
            "nombre": doc.contraparte_nombre,
            "rif": doc.rif or None,
            "telefono": doc.proveedor_telefono or None,
            "email": doc.proveedor_email or None,
            "direccion": doc.proveedor_direccion or None,
            "nota": NOTA_PROVEEDOR_DE_DOCUMENTO,
        }
        nuevo_id = escritor.crear_proveedor(datos_prov, marca)
        self._invalidar_cache_y_sincronizar_partner(
            nuevo_id, escritor, rol="proveedor", datos=datos_prov
        )
        return nuevo_id, True

    def _enviar_pago(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str, *, actor: str
    ) -> tuple[str, int, str, int, int]:
        if doc.tipo == TIPO_PAGO and doc.es_zelle_tercero:
            return self._enviar_zelle_tercero(doc, escritor, marca, actor=actor)
        es_cliente = doc.tipo == TIPO_PAGO
        partner_id = (
            self._resolver_cliente_pago(doc, escritor)
            if es_cliente
            else self._resolver_proveedor_pago(doc, escritor)
        )
        moneda_id = escritor.moneda_id(doc.moneda)
        if moneda_id is None:
            raise OperativoInvalido(f"Moneda «{doc.moneda}» no existe en Odoo.", ["moneda"])

        journal_id = doc.diario_id
        if journal_id is None:
            banco_resolver = doc.banco
            if not es_cliente and not banco_resolver:
                banco_resolver = str(
                    ((doc.validacion or {}).get("datos_destino") or {}).get("banco_origen") or ""
                ).strip()
            try:
                journal_id = resolver_diario(
                    {"moneda": doc.moneda, "banco": banco_resolver, "metodo_pago": doc.metodo_pago},
                    self._diarios_extra,
                )
            except _Incompleto as e:
                raise OperativoInvalido(
                    "Selecciona el diario bancario o caja antes de autorizar.", ["diario_id"]
                ) from e

        factura_txt = f"Factura {doc.factura_ref}" if doc.factura_ref else ""
        if not es_cliente and doc.factura_ref:
            fid = escritor.factura_proveedor_por_ref(partner_id, doc.factura_ref)
            if fid is not None:
                factura_txt += f" [account.move {fid}]"

        # Regla estricta Odoo: memo vacío si efectivo; SOLO referencia si transferencia/digital
        memo_limpio = (
            None
            if es_efectivo(doc.metodo_pago)
            else (doc.referencia.strip() if doc.referencia.strip() else None)
        )
        etq = "Pago recibido" if es_cliente else "Pago a proveedor"
        partes = [
            f"{marca} · {etq} autorizado en CxC por {actor}",
            f"Contraparte: {doc.contraparte_nombre}",
            f"Monto: {doc.monto} {doc.moneda}",
            f"Método: {doc.metodo_pago}" if doc.metodo_pago else "",
            f"Banco/Diario: {doc.diario_nombre or doc.banco}"
            if (doc.diario_nombre or doc.banco)
            else "",
            f"Ref: {doc.referencia}" if doc.referencia else "Sin referencia (efectivo)",
            f"Aplica a pedido: {doc.pedido_ref}" if (es_cliente and doc.pedido_ref) else "",
            factura_txt,
            (
                "[OVERRIDE DESTINO AUDITADO] Autorizado por "
                f"{(doc.validacion or {})['override_destino'].get('por')}: "
                f"{(doc.validacion or {})['override_destino'].get('motivo')}"
                if isinstance((doc.validacion or {}).get("override_destino"), dict)
                else ""
            ),
            f"Notas: {doc.notas}" if doc.notas else "",
        ]
        nota_chatter = "\n".join(p for p in partes if p)
        fecha_str = doc.fecha_documento.isoformat() if doc.fecha_documento else None
        assert doc.monto is not None
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "odoo_correlativo", f"pago:{journal_id}"):
            pago_id = escritor.crear_pago(
                partner_id=partner_id,
                monto=doc.monto,
                journal_id=journal_id,
                moneda_id=moneda_id,
                es_cliente=es_cliente,
                marca=marca,
                memo=memo_limpio,
                nota_chatter=nota_chatter,
                fecha=fecha_str,
            )
        return "account.payment", pago_id, f"account.payment:{pago_id}", partner_id, journal_id

    def _tasa_bcv_para_fecha(self, fecha: Any) -> Decimal | None:
        if self._repo_cxc is None:
            return None
        try:
            por_fecha, fallback = indice_tasas_bcv_local(self._repo_cxc)
            fecha_d = fecha.date() if isinstance(fecha, datetime) else fecha
            if fecha_d is not None:
                tasa = tasa_bcv_en_fecha(fecha_d, por_fecha, fallback)
                if tasa > 0:
                    return Decimal(str(tasa))
            if fallback > 0:
                return Decimal(str(fallback))
            ultima = self._repo_cxc.last_serie_tasa()
            if ultima is not None and ultima.tasa_bcv > 0:
                return Decimal(str(ultima.tasa_bcv))
        except Exception:
            return None
        return None

    def _enviar_zelle_tercero(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str, *, actor: str
    ) -> tuple[str, int, str, int, int]:
        """Registra Zelle a tercero como asiento borrador (Débito CxP / Crédito CxC).

        Nunca toca diarios bancarios propios ni crea ``account.payment``.
        """
        if doc.cuenta_tercero_id is None or self._repo_terceros is None:
            raise OperativoInvalido(
                "Selecciona una cuenta Zelle de tercero configurada antes de enviar a Odoo.",
                ["cuenta_tercero_id"],
            )
        cuenta = self._repo_terceros.obtener(doc.cuenta_tercero_id)
        if cuenta is None or not cuenta.activo:
            raise OperativoInvalido(
                "La cuenta Zelle de tercero seleccionada no existe o está inactiva.",
                ["cuenta_tercero_id"],
            )

        cliente_id = self._resolver_cliente_pago(doc, escritor)
        ctas_cli = escritor.leer_cuentas_partner(cliente_id)
        ctas_prov = escritor.leer_cuentas_partner(cuenta.proveedor_odoo_id)
        cuenta_cxc_id = cuenta.cuenta_cxc_override_id or ctas_cli.get("receivable_id")
        cuenta_cxp_id = cuenta.cuenta_cxp_override_id or ctas_prov.get("payable_id")
        if cuenta_cxp_id is None:
            prov_lbl = cuenta.proveedor_nombre or cuenta.proveedor_odoo_id
            raise OperativoInvalido(
                f"No pude resolver la cuenta por pagar (CxP) del proveedor {prov_lbl}. "
                "Configura un override en Tesorería y Terceros.",
                ["cuenta_tercero_id"],
            )
        if cuenta_cxc_id is None:
            raise OperativoInvalido(
                "No pude resolver la cuenta por cobrar (CxC) del cliente en Odoo.",
                ["partner_odoo_id"],
            )

        journal_id = cuenta.diario_odoo_id or escritor.diario_general_por_defecto()
        if journal_id is None:
            raise OperativoInvalido(
                "No hay un diario contable de operaciones varias («general») configurado en Odoo.",
                ["diario_id"],
            )

        assert doc.monto is not None
        fecha_str = (
            doc.fecha_documento.isoformat()
            if doc.fecha_documento
            else datetime.now().date().isoformat()
        )
        tasa_bcv = (
            self._tasa_bcv_para_fecha(doc.fecha_documento)
            if str(doc.moneda or "").upper() != "VES"
            else None
        )
        ref_txt = doc.referencia.strip() or doc.numero
        marca_zt = f"ZELLE3-{doc.numero}"
        benef_txt = (
            doc.beneficiario_tercero or cuenta.titular or cuenta.correo_telefono or cuenta.alias
        )
        rec_part = f" · Recibo: {doc.numero_recibo}" if doc.numero_recibo else ""
        partes_chatter = [
            f"{marca_zt} · Zelle a cuenta de Tercero (Confirmado en CxC por {actor})",
            f"Documento CxC: {doc.numero}{rec_part}",
            f"Cliente: {doc.contraparte_nombre} (Odoo #{cliente_id})",
            f"Cuenta Tercero: {cuenta.alias} · Beneficiario: {benef_txt}",
            f"Proveedor contrapartida (CxP): {cuenta.proveedor_nombre or cuenta.proveedor_odoo_id}",
            f"Monto: {doc.monto} {doc.moneda} · Ref Zelle: {ref_txt}",
            f"Aplica a pedido: {doc.pedido_ref}" if doc.pedido_ref else "",
            f"Notas: {doc.notas}" if doc.notas else "",
        ]
        nota_chatter = "\n".join(p for p in partes_chatter if p)
        narration_txt = (
            f"{marca} · Zelle 3ro {cuenta.alias} ref {ref_txt} "
            f"({doc.contraparte_nombre} -> {cuenta.proveedor_nombre})"
        )
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "odoo_correlativo", f"asiento:{journal_id}"):
            move_id = escritor.crear_asiento_contable(
                journal_id=journal_id,
                fecha=fecha_str,
                ref=f"ZELLE3-{ref_txt}",
                moneda_codigo=doc.moneda or cuenta.moneda or "USD",
                marca=marca_zt,
                narration=narration_txt,
                tasa_compania=tasa_bcv,
                nota_chatter=nota_chatter,
                lineas=[
                    {
                        "account_id": cuenta_cxp_id,
                        "partner_id": cuenta.proveedor_odoo_id,
                        "name": f"Pago CxP Zelle 3ro {ref_txt} ({doc.contraparte_nombre})",
                        "debito": doc.monto,
                        "credito": Decimal("0"),
                    },
                    {
                        "account_id": cuenta_cxc_id,
                        "partner_id": cliente_id,
                        "name": f"Cobro CxC Zelle 3ro {ref_txt} ({cuenta.alias})"
                        + (f" · {doc.pedido_ref}" if doc.pedido_ref else ""),
                        "debito": Decimal("0"),
                        "credito": doc.monto,
                    },
                ],
            )
        return "account.move", move_id, f"account.move:{move_id}", cliente_id, journal_id

    def confirmar_en_cxc(
        self,
        documento_id: int,
        *,
        actor: str = "",
        enviar_a_odoo: bool = False,
    ) -> DocumentoOperativo:
        """Confirma primero en CxC emitiendo recibo numerado (``REC-``/``EGR-``)."""
        doc = self.obtener(documento_id)
        if doc.tipo not in (TIPO_PAGO, TIPO_PAGO_PROVEEDOR):
            raise OperativoEstadoInvalido(
                "Solo pagos recibidos y pagos a proveedores emiten recibo de confirmación en CxC."
            )
        if doc.estado == ENVIADO_ODOO:
            raise OperativoYaEnviado(f"{doc.numero} ya fue enviado a Odoo ({doc.odoo_ref}).")
        if doc.estado == RECHAZADO:
            raise OperativoEstadoInvalido(f"{doc.numero} está rechazado y no puede confirmarse.")
        if doc.faltantes:
            raise OperativoInvalido(
                "Faltan datos obligatorios antes de confirmar en CxC: " + ", ".join(doc.faltantes),
                list(doc.faltantes),
            )
        ahora = datetime.now()
        num_recibo = doc.numero_recibo
        if not num_recibo:
            pref = "REC" if doc.tipo == TIPO_PAGO else "EGR"
            num_recibo = self._repo.siguiente_numero_recibo(pref, ahora.date())
        confirmado = self._repo.actualizar(
            doc.documento_id,
            {
                "estado": CONFIRMADO_CXC,
                "confirmado_cxc": True,
                "confirmado_cxc_por": actor or doc.confirmado_cxc_por or "sistema",
                "confirmado_cxc_en": doc.confirmado_cxc_en or ahora,
                "numero_recibo": num_recibo,
                "recibo_emitido_en": doc.recibo_emitido_en or ahora,
                "error_odoo": "",
            },
        )
        if enviar_a_odoo:
            return self.aprobar_y_enviar_a_odoo(documento_id, actor=actor)
        return confirmado

    def _enviar_asiento_gasto_sin_factura(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str, *, actor: str
    ) -> tuple[str, int, str, int | None, int | None]:
        """Contabiliza un gasto menor sin factura como asiento borrador (``entry``).

        Débito a la cuenta de gasto (6.x) / Crédito a caja chica o banco contrapartida,
        sin crear ``in_invoice`` ni contaminar el Libro de Compras SENIAT.
        """
        cuentas = _sin_cuentas(self._obtener_cuentas)
        cfg = cargar_config_gastos(self._repo_cxc)

        cuenta_deb_id, cuenta_deb_lbl = resolver_cuenta_debito_gasto(doc, cfg, cuentas)
        if cuenta_deb_id is None:
            raise OperativoInvalido(
                "Selecciona la cuenta contable de gasto (6.x) antes de contabilizar.",
                ["cuenta_contable_id"],
            )

        cuenta_cred_id, cuenta_cred_lbl = resolver_cuenta_credito_gasto(doc, cfg, cuentas)
        if cuenta_cred_id is None:
            raise OperativoInvalido(
                "Configura una cuenta contrapartida (Caja Chica o Banco) en "
                "Tesorería o en el documento.",
                ["cuenta_contrapartida_id"],
            )

        journal_id = cfg.get("diario_general_id") or escritor.diario_general_por_defecto()
        if journal_id is None:
            raise OperativoInvalido(
                "No hay un diario contable general («Operaciones Varias») configurado en Odoo.",
                ["diario_id"],
            )

        partner_id: int | None = None
        if doc.partner_odoo_id or doc.contraparte_nombre or doc.rif:
            partner_id, _ = self._resolver_o_crear_proveedor_doc(doc, escritor, marca)

        assert doc.monto is not None
        concepto = doc.concepto.strip() or (
            f"Gasto menor en {doc.contraparte_nombre or 'Comercio'}"
        )
        ref_asiento = f"S/N-{doc.numero}"
        marca_asiento = f"GASTO-{doc.numero}"
        detalles = [
            f"Gasto sin factura / compra menor al contado ({marca})",
            f"Autorizado en CxC ({doc.numero}) por: {actor}",
            f"Proveedor/Comercio: {doc.contraparte_nombre}" + (f" ({doc.rif})" if doc.rif else ""),
            f"Categoría: {doc.categoria}" if doc.categoria else "",
            f"Débito Gasto: {cuenta_deb_lbl}",
            f"Crédito Contrapartida: {cuenta_cred_lbl}",
            f"Monto total: {doc.monto} {doc.moneda}",
            f"Método/Ref pago gasto: {doc.metodo_pago} {doc.referencia}".strip()
            if (doc.metodo_pago or doc.referencia)
            else "",
            f"Notas: {doc.notas}" if doc.notas else "",
        ]
        narration = " · ".join(x for x in detalles if x)
        nota_chatter = "\n".join(x for x in [marca, marca_asiento, *detalles] if x)
        fecha_str = (
            doc.fecha_documento.isoformat()
            if doc.fecha_documento
            else datetime.now().date().isoformat()
        )
        tasa_bcv = (
            self._tasa_bcv_para_fecha(doc.fecha_documento)
            if str(doc.moneda or "").upper() != "VES"
            else None
        )
        lbl_pago = " ".join(
            x for x in (doc.metodo_pago or "caja chica", doc.referencia or doc.numero) if x
        )
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "odoo_correlativo", f"asiento:{int(journal_id)}"):
            move_id = escritor.crear_asiento_contable(
                journal_id=int(journal_id),
                fecha=fecha_str,
                ref=ref_asiento,
                moneda_codigo=doc.moneda or "VES",
                marca=marca_asiento,
                narration=narration,
                tasa_compania=tasa_bcv,
                nota_chatter=nota_chatter,
                lineas=[
                    {
                        "account_id": int(cuenta_deb_id),
                        "partner_id": partner_id,
                        "name": f"Gasto menor ({doc.categoria or 'general'}): {concepto}",
                        "debito": doc.monto,
                        "credito": Decimal("0"),
                    },
                    {
                        "account_id": int(cuenta_cred_id),
                        "partner_id": partner_id,
                        "name": f"Contrapartida {lbl_pago}",
                        "debito": Decimal("0"),
                        "credito": doc.monto,
                    },
                ],
            )
        return "account.move", move_id, f"account.move:{move_id}", partner_id, int(journal_id)

    def _enviar_documento_compra(
        self, doc: DocumentoOperativo, escritor: EscritorOdoo, marca: str, *, actor: str
    ) -> tuple[str, int, str, int | None, int | None]:
        es_gasto = doc.tipo == TIPO_GASTO
        if es_gasto and (doc.sin_factura or not doc.numero_documento.strip()):
            return self._enviar_asiento_gasto_sin_factura(doc, escritor, marca, actor=actor)
        partner_id, prov_creado = self._resolver_o_crear_proveedor_doc(doc, escritor, marca)
        numero = doc.numero_documento.strip()
        propio = escritor.factura_por_marca(marca)
        if propio is not None:
            return (
                "account.move",
                propio,
                f"account.move:{propio}",
                partner_id,
                doc.diario_id,
            )
        if numero and not prov_creado:
            ajena = escritor.factura_proveedor_por_ref(partner_id, numero)
            if ajena is not None:
                raise OperativoInvalido(
                    f"La factura {numero} ya existe en Odoo para ese proveedor "
                    f"(account.move {ajena}).",
                    ["numero_documento"],
                )

        moneda_id = escritor.moneda_id(doc.moneda)
        if moneda_id is None:
            raise OperativoInvalido(f"Moneda «{doc.moneda}» no existe en Odoo.", ["moneda"])

        # Siempre por defecto al diario de compras en VES, salvo diario_id explícito en CxC
        diario_id = doc.diario_id if doc.diario_id is not None else escritor.diario_compras_ves_id()
        usa_base = (
            not es_gasto and doc.base_imponible is not None and doc.base_imponible > Decimal("0")
        )
        iva_dec = Decimal(str(doc.iva)) if doc.iva is not None else Decimal("0")
        tax_ids: list[int] | None = None
        aviso_tax = ""
        if usa_base and iva_dec > Decimal("0") and hasattr(escritor, "buscar_impuesto_compra"):
            base_dec = Decimal(str(doc.base_imponible))
            tasa_pct = q2((iva_dec / base_dec) * Decimal("100"))
            if abs(tasa_pct - Decimal("16")) <= Decimal("0.5"):
                tasa_pct = Decimal("16")
            tax_id = escritor.buscar_impuesto_compra(tasa_pct)
            if tax_id is not None:
                tax_ids = [tax_id]
                monto_linea = base_dec
            else:
                monto_linea = Decimal(str(doc.monto))
                tax_ids = []
                aviso_tax = (
                    f"Aviso CxC: sin impuesto compra {tasa_pct}% en Odoo; "
                    "enviado monto total sin tax_ids."
                )
        else:
            monto_linea_opt = doc.base_imponible if usa_base else doc.monto
            assert monto_linea_opt is not None
            monto_linea = Decimal(str(monto_linea_opt))

        etiqueta_num = numero or f"S/N-{doc.numero}"
        concepto = doc.concepto.strip() or (
            f"Gasto menor en {doc.contraparte_nombre}"
            if es_gasto
            else f"Factura proveedor {etiqueta_num}"
        )

        titulo_doc = (
            "Gasto sin factura / compra menor al contado"
            if (es_gasto and not numero)
            else ("Gasto / compra menor" if es_gasto else f"Factura de proveedor {etiqueta_num}")
        )
        cta_txt = (
            f"{doc.cuenta_contable_codigo} {doc.cuenta_contable_nombre}".strip()
            if (doc.cuenta_contable_codigo or doc.cuenta_contable_nombre)
            else ""
        )
        detalles = [
            f"{titulo_doc}",
            f"Autorizado en CxC ({doc.numero}) por: {actor}",
            f"Proveedor: {doc.contraparte_nombre}" + (f" ({doc.rif})" if doc.rif else ""),
            f"Categoría: {doc.categoria}" if doc.categoria else "",
            f"Cuenta contable asignada: {cta_txt}" if cta_txt else "",
            f"Nº Control: {doc.numero_control}" if doc.numero_control else "",
            f"IVA: {doc.iva}" if doc.iva is not None else "",
            f"Monto total: {doc.monto} {doc.moneda}",
            f"Método/Ref pago gasto: {doc.metodo_pago} {doc.referencia}".strip()
            if (es_gasto and (doc.metodo_pago or doc.referencia))
            else "",
            f"Orden de compra: {doc.orden_ref}" if doc.orden_ref else "",
            aviso_tax,
            f"Notas: {doc.notas}" if doc.notas else "",
        ]
        resumen_str = " · ".join(x for x in detalles if x)
        nota_chatter = "\n".join(x for x in [marca, *detalles] if x)
        fecha_str = (
            doc.fecha_documento.isoformat()
            if doc.fecha_documento
            else datetime.now().date().isoformat()
        )
        venc_str = (
            None
            if es_gasto
            else (doc.fecha_vencimiento.isoformat() if doc.fecha_vencimiento else None)
        )
        kwargs_fac: dict[str, Any] = {}
        if tax_ids is not None:
            kwargs_fac["tax_ids"] = tax_ids
        if doc.numero_control and doc.numero_control.strip():
            kwargs_fac["numero_control"] = doc.numero_control.strip()
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "odoo_correlativo", "compra:in_invoice"):
            move_id = escritor.crear_factura_proveedor(
                partner_id=partner_id,
                numero=etiqueta_num,
                fecha_emision=fecha_str,
                fecha_vencimiento=venc_str,
                moneda_id=moneda_id,
                monto=monto_linea,
                concepto=concepto,
                marca=marca,
                narration=resumen_str,
                journal_id=diario_id,
                account_id=doc.cuenta_contable_id,
                nota_chatter=nota_chatter,
                **kwargs_fac,
            )
        if not es_gasto and hasattr(escritor, "verificar_totales_factura"):
            verif_odoo = escritor.verificar_totales_factura(
                move_id,
                esperado_subtotal=monto_linea if tax_ids else None,
                esperado_iva=iva_dec if tax_ids else None,
                esperado_total=Decimal(str(doc.monto)) if doc.monto is not None else None,
            )
            val_actual = dict(doc.validacion or {})
            val_actual["verificacion_odoo"] = verif_odoo
            self._repo.actualizar(doc.documento_id, {"validacion": val_actual})
        return "account.move", move_id, f"account.move:{move_id}", partner_id, diario_id

    def aprobar_y_enviar_a_odoo(
        self,
        documento_id: int,
        *,
        actor: str = "",
        forzar_destino: bool = False,
        motivo_override_destino: str = "",
        diario_id_override: int | None = None,
    ) -> DocumentoOperativo:
        eng = getattr(self._repo, "_engine", None)
        with advisory_lock_engine(eng, "operativo_enviar_odoo", str(documento_id)):
            return self._aprobar_y_enviar_a_odoo_locked(
                documento_id,
                actor=actor,
                forzar_destino=forzar_destino,
                motivo_override_destino=motivo_override_destino,
                diario_id_override=diario_id_override,
            )

    def _aprobar_y_enviar_a_odoo_locked(
        self,
        documento_id: int,
        *,
        actor: str = "",
        forzar_destino: bool = False,
        motivo_override_destino: str = "",
        diario_id_override: int | None = None,
    ) -> DocumentoOperativo:
        doc = self.obtener(documento_id)
        if doc.estado == ENVIADO_ODOO:
            raise OperativoYaEnviado(f"{doc.numero} ya fue enviado a Odoo ({doc.odoo_ref}).")
        if doc.estado == RECHAZADO:
            raise OperativoEstadoInvalido(f"{doc.numero} está rechazado y no puede aprobarse.")
        if doc.faltantes:
            raise OperativoInvalido(
                "No se puede aprobar porque faltan campos obligatorios: "
                + ", ".join(doc.faltantes),
                list(doc.faltantes),
            )
        if doc.estado not in (PENDIENTE_APROBACION, CONFIRMADO_CXC, ERROR_ODOO, BORRADOR):
            raise OperativoEstadoInvalido(f"Estado inválido para aprobar: {doc.estado}")

        if doc.tipo == TIPO_PAGO and not doc.es_zelle_tercero and not es_efectivo(doc.metodo_pago):
            ctas_prop = self._cuentas_receptoras_activas()
            val_prev = dict(doc.validacion or {})
            dest_val: dict[str, Any] | None
            if ctas_prop:
                datos_dest_eval = {
                    **(val_prev.get("datos_destino") or {}),
                    "banco": doc.banco,
                    "moneda": doc.moneda,
                }
                dest_val = validar_destino_pago(
                    datos_dest_eval,
                    ctas_prop,
                    es_zelle_tercero=False,
                    es_efectivo_flag=False,
                )
            else:
                dest_val = val_prev.get("destino_validacion")
            if isinstance(dest_val, dict) and dest_val.get("bloqueante"):
                if not forzar_destino or not motivo_override_destino.strip():
                    raise OperativoInvalido(
                        str(
                            dest_val.get("mensaje")
                            or "La cuenta destino del pago no pertenece a Lubrikca."
                        ),
                        ["banco_destino"],
                    )
                val_prev["override_destino"] = {
                    "por": actor or "admin",
                    "motivo": motivo_override_destino.strip(),
                    "en": datetime.now().isoformat(),
                    "estado_previo": dest_val,
                }
                cambios_ov: dict[str, Any] = {"validacion": val_prev}
                if diario_id_override is not None:
                    cambios_ov["diario_id"] = int(diario_id_override)
                doc = self._repo.actualizar(doc.documento_id, cambios_ov)

        if doc.tipo in (TIPO_PAGO, TIPO_PAGO_PROVEEDOR) and not doc.confirmado_cxc:
            doc = self.confirmar_en_cxc(doc.documento_id, actor=actor, enviar_a_odoo=False)

        escritor = self._fabrica()
        if escritor is None:
            raise OperativoInvalido(
                "La escritura en Odoo está desactivada (CAPTURAS_ODOO_ESCRITURA=0)."
            )

        marca = f"CXC-{doc.numero}"
        pid: int | None
        jid: int | None
        try:
            if doc.tipo in (TIPO_PAGO, TIPO_PAGO_PROVEEDOR):
                modelo, res_id, ref, pid, jid = self._enviar_pago(
                    doc, escritor, marca, actor=actor or "sistema"
                )
            else:
                modelo, res_id, ref, pid, jid = self._enviar_documento_compra(
                    doc, escritor, marca, actor=actor or "sistema"
                )
        except OperativoInvalido as e:
            self._repo.actualizar(doc.documento_id, {"error_odoo": str(e)})
            raise
        except OdooEscrituraError as e:
            self._repo.actualizar(doc.documento_id, {"estado": ERROR_ODOO, "error_odoo": str(e)})
            raise RuntimeError(str(e)) from e

        campos_ok: dict[str, Any] = {
            "estado": ENVIADO_ODOO,
            "partner_odoo_id": pid,
            "diario_id": jid,
            "aprobado_por": actor,
            "aprobado_en": datetime.now(),
            "odoo_model": modelo,
            "odoo_res_id": res_id,
            "odoo_ref": ref,
            "error_odoo": "",
        }
        if pid is not None and not doc.contraparte_nombre:
            try:
                ficha_p = escritor.leer_partner(pid) or {}
                if ficha_p.get("name"):
                    campos_ok["contraparte_nombre"] = str(ficha_p["name"]).strip()
            except Exception:
                pass
        if doc.tipo == TIPO_PAGO and doc.pedido_ref:
            so_norm = buscar_orden_por_ref(self._repo_cxc, doc.pedido_ref)
            if so_norm is not None and so_norm.so_id != doc.pedido_ref:
                campos_ok["pedido_ref"] = so_norm.so_id
        actualizado = self._repo.actualizar(doc.documento_id, campos_ok)
        eng_op = getattr(self._repo, "_engine", None) or getattr(self._repo_cxc, "_engine", None)
        try:
            from cxc.sync.siembra_odoo import registrar_correlativo_actual

            registrar_correlativo_actual(
                self._repo_cxc,
                engine=eng_op,
                entidad="cxc_operativos",
                fuente="cxc",
                numero=actualizado.numero,
            )
            if pid is not None:
                registrar_correlativo_actual(
                    self._repo_cxc,
                    engine=eng_op,
                    entidad="contactos_odoo",
                    fuente="odoo",
                    numero=f"PARTNER-{int(pid)}",
                )
            ult_corr = getattr(escritor, "_ultimo_correlativo", None)
            if isinstance(ult_corr, dict):
                nom_corr = str(ult_corr.get("nombre") or "").strip()
                if not nom_corr:
                    cinfo = ult_corr.get("correlativo_info")
                    if isinstance(cinfo, dict):
                        nom_corr = str(cinfo.get("nombre_esperado") or "").strip()
                if nom_corr:
                    ent_map = {
                        TIPO_PAGO: "pagos_recibidos",
                        TIPO_PAGO_PROVEEDOR: "pagos_proveedores",
                        TIPO_FACTURA_PROVEEDOR: "compras_gastos",
                        TIPO_GASTO: "compras_gastos",
                    }
                    ent_odoo = ent_map.get(doc.tipo)
                    if ent_odoo:
                        registrar_correlativo_actual(
                            self._repo_cxc,
                            engine=eng_op,
                            entidad=ent_odoo,
                            fuente="odoo",
                            numero=nom_corr,
                        )
        except Exception:
            pass
        if doc.captura_id is not None and self._repo_capturas is not None:
            try:
                self._repo_capturas.actualizar(
                    doc.captura_id,
                    odoo_ref=ref,
                    resultado={
                        "modo": "aprobado_en_cxc",
                        "documento_id": actualizado.documento_id,
                        "documento_numero": actualizado.numero,
                        "odoo_ref": ref,
                    },
                )
                self._repo_capturas.evento(
                    doc.captura_id, "aprobada_y_enviada_odoo", ref, actor or "cxc"
                )
            except Exception as e:
                logger.warning(
                    "No se pudo actualizar captura #%s tras aprobar: %s", doc.captura_id, e
                )
        return actualizado
