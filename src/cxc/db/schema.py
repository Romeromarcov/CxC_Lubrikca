"""Esquema PostgreSQL — reemplazo de las 23 hojas de Google Sheets.

Tablas definidas con SQLAlchemy Core (no ORM): tipadas, componibles, sin
sesiones ni mapeo automático objeto-fila -- las dataclasses de ``cxc.models``
siguen siendo el contrato de datos; ``PostgresRepository``
(``cxc.db.postgres_repository``) es quien traduce entre fila y dataclass,
igual que ``cxc.sheets.serde`` lo hace hoy para Sheets.

Convenciones:
    - Dinero/cantidades: ``NUMERIC(18, 4)``. Tasas de cambio (más precisión
      relativa): ``NUMERIC(14, 6)``. Porcentajes de descuento, siempre
      fraccionarios (0.05, nunca 5): ``NUMERIC(7, 4)``.
    - Enumerados de ``cxc.models`` -> ENUM nativo de Postgres, mismos
      valores literales (incluye el mixed-case ``TipoTasa.BINANCE="Binance"``).
    - Fechas -> ``DATE``; timestamps -> ``TIMESTAMP`` SIN zona horaria
      (``DateTime(timezone=False)``), a propósito: todo el resto del código
      (lecturas de Odoo XML-RPC, ``datetime.now()``) usa datetimes naive en
      hora local (America/Caracas); si esta capa devolviera datetimes
      tz-aware, cualquier comparación naive-vs-aware existente rompería con
      ``TypeError``. El valor se guarda y se lee tal cual, sin conversión.
    - Cadena vacía en Sheets == ``NULL`` aquí para columnas opcionales
      (``factura_id``, ``aprobado_por``, ``revisado_por``, etc.).
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

metadata = MetaData()

MONEY = Numeric(18, 4)
RATE = Numeric(14, 6)
PCT = Numeric(7, 4)

# --- Enums nativos (mismos valores que los StrEnum de cxc.models) -----------
moneda_enum = Enum("USD", "VES", name="moneda")
tipo_tasa_enum = Enum("BCV", "Binance", "N_A", name="tipo_tasa")
condicion_enum = Enum("primera_compra", "recompra", name="condicion")
tipo_beneficio_enum = Enum("nota_credito", "porcentaje", name="tipo_beneficio_regla")
tipo_feriado_enum = Enum("nacional", "regional", "bancario", name="tipo_feriado")
estado_vinculacion_enum = Enum(
    "pendiente", "aprobado", "facturado", "conciliado", name="estado_vinculacion"
)
estado_bandeja_enum = Enum("calculado", "aprobado", "facturado", name="estado_bandeja")
resultado_conciliacion_enum = Enum("verde", "amarillo", "rojo", name="resultado_conciliacion")

# --- 3.1 Clientes (espejo, sync-owned) ---------------------------------------
clientes = Table(
    "clientes",
    metadata,
    Column("cliente_id", String, primary_key=True),
    Column("nombre", String, nullable=False),
    Column("vendedor_email", String, nullable=False, server_default=""),
    Column("wh_iva_agent", Boolean, nullable=False, server_default="false"),
    Column("wh_iva_rate", Numeric(7, 4), nullable=False, server_default="75.0"),
)

# --- 3.2 OrdenesVenta (espejo, sync-owned) -----------------------------------
ordenes_venta = Table(
    "ordenes_venta",
    metadata,
    Column("so_id", String, primary_key=True),
    Column("odoo_order_id", Integer, nullable=True, index=True),
    Column("cliente_id", String, ForeignKey("clientes.cliente_id"), nullable=False, index=True),
    Column("fecha", Date, nullable=False),
    Column("fecha_entrega", Date, nullable=True),
    Column("monto_total", MONEY, nullable=False),
    Column("lista_precios", String, nullable=False, server_default=""),
    Column("vendedor_email", String, nullable=False, server_default=""),
    Column("es_primera_compra", Boolean, nullable=False, server_default="false"),
    Column("facturada", Boolean, nullable=False, server_default="false"),
    Column("factura_id", String, nullable=True),
    Column("monto_facturado", MONEY, nullable=True),
    Column("estado_orden", String, nullable=False, server_default="sale"),
    Column("estado_entrega", String, nullable=False, server_default=""),
    Column("entregada_completa", Boolean, nullable=False, server_default="false"),
    Column("tiene_devolucion", Boolean, nullable=False, server_default="false"),
    Column("dias_credito", Integer, nullable=False, server_default="0"),
)

# --- 3.2b Facturas (espejo, sync-owned -- Fase 0 del plan de consolidación
# de fuentes, agosto 2026). Contenido INMUTABLE de account.move (facturas,
# NC y ND de cliente): NO incluye amount_residual (varía con cada pago
# aplicado -- eso sigue siendo dominio de Cobranza, consultado en vivo).
# so_id SIN ForeignKey a propósito: el sync de facturas puede correr antes
# de que la orden de origen esté sincronizada, o el invoice_origin puede no
# calzar exactamente con ninguna SO conocida -- un FK duro tumbaría el
# upsert en esos casos. -----------------------------------------------------
facturas = Table(
    "facturas",
    metadata,
    Column("factura_id", String, primary_key=True),
    Column("numero", String, nullable=False, server_default=""),
    Column("so_id", String, nullable=True, index=True),
    Column("move_type", String, nullable=False, server_default="out_invoice"),
    Column("es_nota_debito", Boolean, nullable=False, server_default="false"),
    Column("fecha", Date, nullable=False),
    Column("moneda", String, nullable=False, server_default="USD"),
    Column("monto_total", MONEY, nullable=False),
    Column("monto_sin_impuestos", MONEY, nullable=False),
    Column("estado", String, nullable=False, server_default="posted"),
    Column("factura_origen_id", String, nullable=True),
    Column("monto_total_signed_usd", MONEY, nullable=False, server_default="0"),
    Column("monto_sin_impuestos_signed_usd", MONEY, nullable=False, server_default="0"),
    # Fase 3 (plan de arquitectura de pagos, agosto 2026): account.move.
    # wh_iva espejado -- ver docstring de Factura.wh_iva_aplicado.
    Column("wh_iva_aplicado", Boolean, nullable=False, server_default="false"),
)

# --- 3.2c Entregas (espejo, sync-owned -- Fase 0 del plan de consolidación
# de fuentes, agosto 2026). Contenido INMUTABLE de stock.picking una vez
# "done". so_id SIN ForeignKey, mismo criterio que facturas.so_id. ----------
entregas = Table(
    "entregas",
    metadata,
    Column("entrega_id", String, primary_key=True),
    Column("so_id", String, nullable=True, index=True),
    Column("tipo", String, nullable=False, server_default="outgoing"),
    Column("fecha", Date, nullable=True),
    Column("estado", String, nullable=False, server_default="draft"),
    Column("es_devolucion", Boolean, nullable=False, server_default="false"),
    Column("entrega_origen_id", String, nullable=True),
)

# --- 3.2d Catálogo (espejo, sync-owned -- Fase 0 del plan de consolidación
# de fuentes, agosto 2026). Referencia de product.product (volumen/peso/
# marca) -- cambia con poca frecuencia, sync delta normal. -------------------
catalogo = Table(
    "catalogo",
    metadata,
    Column("producto_id", String, primary_key=True),
    Column("codigo", String, nullable=False, server_default=""),
    Column("nombre", String, nullable=False, server_default=""),
    Column("marca", String, nullable=False, server_default=""),
    Column("volumen", MONEY, nullable=False, server_default="0"),
    Column("peso", MONEY, nullable=False, server_default="0"),
    Column("unidades_por_paleta", MONEY, nullable=False, server_default="0"),
)

# --- 3.2e LineasFactura (espejo, sync-owned -- Fase 4/5 del plan de
# consolidación de fuentes, agosto 2026). Contenido INMUTABLE una vez
# publicada la factura. factura_id SIN ForeignKey, mismo criterio que
# facturas.so_id (sync no garantiza orden). --------------------------------
lineas_factura = Table(
    "lineas_factura",
    metadata,
    Column("linea_id", String, primary_key=True),
    Column("factura_id", String, nullable=False, index=True),
    Column("nombre", String, nullable=False, server_default=""),
    Column("cantidad", MONEY, nullable=False, server_default="0"),
    Column("precio_unitario", MONEY, nullable=False, server_default="0"),
    Column("descuento", MONEY, nullable=False, server_default="0"),
    Column("subtotal", MONEY, nullable=False, server_default="0"),
    Column("producto_id", String, nullable=False, server_default=""),
    # SIN índice de FK a ordenes_venta -- mismo criterio que factura_id/so_id
    # de arriba: una factura consolidando varias órdenes es un caso real
    # (Odoo lo permite), y forzar la FK rompería el sync justo en ese caso.
    Column("so_id_linea", String, nullable=True),
)

# --- 3.2f LineasEntrega (espejo, sync-owned -- Fase 5 del plan de
# consolidación de fuentes, agosto 2026). Contenido INMUTABLE una vez que
# el picking padre queda "done". entrega_id SIN ForeignKey, mismo criterio
# que facturas.so_id. --------------------------------------------------------
lineas_entrega = Table(
    "lineas_entrega",
    metadata,
    Column("linea_id", String, primary_key=True),
    Column("entrega_id", String, nullable=False, index=True),
    Column("producto_id", String, nullable=False, server_default=""),
)

# --- 3.3 LineasOrden (espejo, sync-owned) ------------------------------------
lineas_orden = Table(
    "lineas_orden",
    metadata,
    Column("linea_id", String, primary_key=True),
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), nullable=False, index=True),
    Column("producto", String, nullable=False, server_default=""),
    Column("marca", String, nullable=False, server_default=""),
    Column("categoria", String, nullable=False, server_default=""),
    Column("cantidad", MONEY, nullable=False),
    Column("precio_unitario", MONEY, nullable=False),
    Column("cantidad_entregada", MONEY, nullable=False, server_default="0"),
    Column("descuento", MONEY, nullable=False, server_default="0"),
    # Subcategoría real (2do nivel de categ_id, ej. "Comercial/Elite" ->
    # "Elite") y presentación/envase real (parseada del nombre del producto
    # en Odoo, ej. "... (1x6)" -> "1X6") -- ver OdooClient._productos.
    # Agregadas despues del sync inicial de lineas_orden (agosto 2026);
    # sin backfill, lineas viejas quedan con estas columnas vacias hasta
    # el proximo sync o hasta correr el script de backfill.
    Column("subcategoria", String, nullable=False, server_default=""),
    Column("presentacion_odoo", String, nullable=False, server_default=""),
    # nombre/subtotal (agosto 2026, Fase 4/5) -- ver docstring de
    # LineaOrden en cxc.models.
    Column("nombre", String, nullable=False, server_default=""),
    Column("subtotal", MONEY, nullable=False, server_default="0"),
)

# --- 3.4 Pagos (espejo, sync-owned + columnas humanas de cobranza) ----------
# Las columnas recibido/numero_recibido/fecha_recibido/recibido_por las
# escribe /api/cobranza/marcar-recibido (humano); el sync (upsert_pagos)
# nunca las toca -- en SQL esto se garantiza simplemente no incluyendo esas
# columnas en el UPDATE/INSERT del sync, no hace falta partir la tabla.
pagos = Table(
    "pagos",
    metadata,
    Column("pago_id", String, primary_key=True),
    Column("cliente_id", String, ForeignKey("clientes.cliente_id"), nullable=False, index=True),
    Column("monto", MONEY, nullable=False),
    Column("moneda", moneda_enum, nullable=False),
    Column("metodo_pago", String, nullable=False, server_default=""),
    Column("fecha_pago", DateTime(timezone=False), nullable=False),
    Column("vendedor_email", String, nullable=False, server_default=""),
    Column("recibido", Boolean, nullable=False, server_default="false"),
    Column("numero_recibido", String, nullable=True),
    Column("fecha_recibido", DateTime(timezone=False), nullable=True),
    Column("recibido_por", String, nullable=True),
    Column("numero_odoo", String, nullable=False, server_default=""),
    Column("referencia", String, nullable=False, server_default=""),
)

# --- 3.5 MetodosPago (catálogo) ----------------------------------------------
metodos_pago = Table(
    "metodos_pago",
    metadata,
    Column("metodo_id", String, primary_key=True),
    Column("nombre", String, nullable=False),
    Column("moneda", moneda_enum, nullable=False),
    Column("tipo_tasa", tipo_tasa_enum, nullable=False),
    Column("es_contado", Boolean, nullable=False, server_default="false"),
)

# --- 3.6 SerieTasas (auditoría inmutable, append-only) -----------------------
# El rol de la app no tiene UPDATE/DELETE sobre esta tabla (REVOKE explícito
# en la migración Alembic) -- refuerza en SQL lo que hoy es solo convención
# de código ("el sync NUNCA la toca").
serie_tasas = Table(
    "serie_tasas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("timestamp", DateTime(timezone=False), nullable=False, index=True),
    Column("tasa_bcv", RATE, nullable=False),
    Column("tasa_binance", RATE, nullable=False),
    Column("fuente", String, nullable=False, server_default=""),
    Column("es_heredada", Boolean, nullable=False, server_default="false"),
    Column("capturada_ok", Boolean, nullable=False, server_default="true"),
    Column("tasa_binance_manana", RATE, nullable=True),
    Column("tasa_binance_tarde", RATE, nullable=True),
    Column("tasa_binance_diario", RATE, nullable=True),
    Column("diferencial_bcv_binance_pct", PCT, nullable=True),
    Column("tasa_bcv_euro", RATE, nullable=True),
)

# --- 3.7 DescuentosProntoPago (config; alias histórico DescuentosMarcaCategoria) ---
descuentos_pronto_pago = Table(
    "descuentos_pronto_pago",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("marca", String, nullable=False, server_default="*"),
    Column("categoria", String, nullable=False, server_default="*"),
    Column("unidad_medida", String, nullable=False, server_default="USD"),
    Column("tipo_beneficio", String, nullable=False, server_default="descuento"),
    Column("ventana_pago_tipo", String, nullable=False, server_default="vencimiento"),
    Column("ventana_pago_dias", Integer, nullable=False, server_default="3"),
    Column("porcentaje", PCT, nullable=False, server_default="0.05"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("tipo_descuento", String, nullable=False, server_default="contado"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="true"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("min_unidades", MONEY, nullable=False, server_default="0"),
    Column("max_unidades", MONEY, nullable=False, server_default="999999"),
    Column("monto_fijo", MONEY, nullable=False, server_default="0"),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("ventana_dias_tipo", String, nullable=False, server_default="calendario"),
    Column("productos_excluidos", String, nullable=False, server_default=""),
    Column("segmento_cliente", String, nullable=False, server_default="*"),
    Column("exige_sin_mora", Boolean, nullable=False, server_default="false"),
    Column("exige_sin_huerfanos", Boolean, nullable=False, server_default="false"),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
    Column("clientes_aplicables", String, nullable=False, server_default=""),
    Column("ordenes_aplicables", String, nullable=False, server_default=""),
)

# --- 3.7_vol DescuentosVolumen (config) --------------------------------------
descuentos_volumen = Table(
    "descuentos_volumen",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("marca", String, nullable=False, server_default="*"),
    Column("categoria", String, nullable=False, server_default="*"),
    Column("porcentaje", PCT, nullable=False, server_default="0.05"),
    # El tramo va siempre en min/max_unidades; unidad_medida dice en qué se
    # cuenta. ``litros_minimo`` era el mismo dato con otro nombre.
    Column("min_unidades", MONEY, nullable=False, server_default="0"),
    Column("max_unidades", MONEY, nullable=False, server_default="999999"),
    Column("unidad_medida", String, nullable=False, server_default="UNIDADES"),
    Column("tipo_beneficio", String, nullable=False, server_default="descuento"),
    Column("tipo_evaluacion", String, nullable=False, server_default="orden"),
    Column("dias_evaluacion", Integer, nullable=False, server_default="30"),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="false"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("monto_fijo", MONEY, nullable=False, server_default="0"),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("ventana_pago_tipo", String, nullable=False, server_default="no_aplica"),
    Column("ventana_pago_dias", Integer, nullable=False, server_default="0"),
    Column("ventana_dias_tipo", String, nullable=False, server_default="calendario"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("filtro_historial", String, nullable=False, server_default="todas"),
    Column("categorias_descuento", String, nullable=False, server_default=""),
    Column("modo_desempate", String, nullable=False, server_default="mayor_pct"),
    Column("productos_excluidos", String, nullable=False, server_default=""),
    Column("segmento_cliente", String, nullable=False, server_default="*"),
    Column("exige_sin_mora", Boolean, nullable=False, server_default="false"),
    Column("exige_sin_huerfanos", Boolean, nullable=False, server_default="false"),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
    Column("clientes_aplicables", String, nullable=False, server_default=""),
    Column("ordenes_aplicables", String, nullable=False, server_default=""),
)

# --- 3.7c PromocionPrimeraCompra (config) ------------------------------------
promocion_primera_compra = Table(
    "promocion_primera_compra",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("tipo_beneficio", String, nullable=False, server_default="producto"),
    Column("productos", String, nullable=False, server_default=""),
    Column("valor", MONEY, nullable=False, server_default="1"),
    Column("compra_minima", MONEY, nullable=False, server_default="3"),
    Column("regalo_tipo", String, nullable=False, server_default="solo_uno"),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("descuento_fallback", PCT, nullable=False, server_default="0.02"),
    # QUE UNIDADES CALIFICAN para el minimo de compra. NO es sobre que lineas se
    # aplica el descuento -- eso es ``categorias_descuento``, mas abajo. Los dos
    # campos existen porque son dos preguntas distintas y confundirlas cuesta
    # plata: el 11-sep-2026 intente reusar este para el descuento y dos tests lo
    # desmintieron.
    Column("categorias_aplica", String, nullable=False, server_default="Comercial"),
    # SOBRE QUE LINEAS se aplica el porcentaje. Vacio = todas, que es lo que la
    # rama de reglas configuradas hacia siempre, asi que una regla vieja no
    # cambia de comportamiento.
    #
    # Existe por el 2 % de primera compra: vive como respaldo cableado que suma
    # solo las lineas Comercial, y sin este campo configurarlo como regla de la
    # tabla ensanchaba la base a TODAS las lineas. Medido: 122 ordenes de la copia
    # de produccion tienen lineas de las dos categorias.
    Column("categorias_descuento", String, nullable=False, server_default=""),
    Column("marca", String, nullable=False, server_default="GLOBAL OIL"),
    Column("categoria", String, nullable=False, server_default="CAJA"),
    Column("unidad_medida", String, nullable=False, server_default="CAJAS"),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("solo_primera_compra", Boolean, nullable=False, server_default="false"),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="false"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("ciclo_cliente", String, nullable=False, server_default=""),
    Column("modo_escalado", String, nullable=False, server_default="fijo"),
    Column("tope_unidades_regalo", MONEY, nullable=False, server_default="0"),
    Column("ventana_pago_tipo", String, nullable=False, server_default="no_aplica"),
    Column("ventana_pago_dias", Integer, nullable=False, server_default="0"),
    Column("ventana_dias_tipo", String, nullable=False, server_default="calendario"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("productos_excluidos", String, nullable=False, server_default=""),
    Column("segmento_cliente", String, nullable=False, server_default="*"),
    Column("exige_sin_mora", Boolean, nullable=False, server_default="false"),
    Column("exige_sin_huerfanos", Boolean, nullable=False, server_default="false"),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
    Column("clientes_aplicables", String, nullable=False, server_default=""),
    Column("ordenes_aplicables", String, nullable=False, server_default=""),
)

# --- 3.7d DescuentoRecompra (config) -----------------------------------------
descuentos_recompra = Table(
    "descuentos_recompra",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("marca", String, nullable=False, server_default="GLOBAL OIL"),
    Column("categoria", String, nullable=False, server_default="CAJA"),
    # Rango en el que aplica la regla, en la unidad de ``unidad_medida``
    # (Unidades / Litros / USD). Reemplaza a min_cajas/max_cajas, que eran
    # enteros y no admitían litros ni dólares con decimales -- ver la
    # migración c9e1f2a3b4d5.
    Column("min_unidades", MONEY, nullable=False, server_default="2"),
    Column("max_unidades", MONEY, nullable=False, server_default="4"),
    Column("unidad_medida", String, nullable=False, server_default="CAJAS"),
    Column("tipo_beneficio", String, nullable=False, server_default="descuento"),
    Column("porcentaje", PCT, nullable=False, server_default="0.03"),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="false"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("ventana_pago_tipo", String, nullable=False, server_default="vencimiento"),
    Column("ventana_pago_dias", Integer, nullable=False, server_default="3"),
    Column("monto_fijo", MONEY, nullable=False, server_default="0"),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("ventana_dias_tipo", String, nullable=False, server_default="calendario"),
    Column("dias_max_post_pago", Integer, nullable=False, server_default="0"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("productos_excluidos", String, nullable=False, server_default=""),
    Column("segmento_cliente", String, nullable=False, server_default="*"),
    Column("exige_sin_mora", Boolean, nullable=False, server_default="false"),
    Column("exige_sin_huerfanos", Boolean, nullable=False, server_default="false"),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
    Column("clientes_aplicables", String, nullable=False, server_default=""),
    Column("ordenes_aplicables", String, nullable=False, server_default=""),
)

# --- 3.7e DescuentoProducto (config) -----------------------------------------
descuentos_producto = Table(
    "descuentos_producto",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("productos", String, nullable=False, server_default="*"),
    Column("marca", String, nullable=False, server_default="*"),
    Column("categoria", String, nullable=False, server_default="*"),
    Column("min_unidades", MONEY, nullable=False, server_default="0"),
    Column("max_unidades", MONEY, nullable=False, server_default="999999"),
    Column("unidad_medida", String, nullable=False, server_default="CAJAS"),
    Column("tipo_beneficio", String, nullable=False, server_default="descuento"),
    Column("porcentaje", PCT, nullable=False, server_default="0.05"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="false"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("monto_fijo", MONEY, nullable=False, server_default="0"),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("ventana_pago_tipo", String, nullable=False, server_default="no_aplica"),
    Column("ventana_pago_dias", Integer, nullable=False, server_default="0"),
    Column("ventana_dias_tipo", String, nullable=False, server_default="calendario"),
    Column("productos_excluidos", String, nullable=False, server_default=""),
    Column("segmento_cliente", String, nullable=False, server_default="*"),
    Column("exige_sin_mora", Boolean, nullable=False, server_default="false"),
    Column("exige_sin_huerfanos", Boolean, nullable=False, server_default="false"),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
    Column("clientes_aplicables", String, nullable=False, server_default=""),
    Column("ordenes_aplicables", String, nullable=False, server_default=""),
)

# --- 3.7f DescuentoDiferencialCambiario (config) -----------------------------
descuentos_diferencial_cambiario = Table(
    "descuentos_diferencial_cambiario",
    metadata,
    Column("regla_id", String, primary_key=True),
    # ``nombre`` se fusionó con ``descripcion``, el campo que ya tienen
    # todas las demás reglas: era el mismo dato con dos nombres y solo
    # esta tabla cargaba los dos.
    Column("tipo_diferencial", String, nullable=False, server_default="fijo_35_ves_usd"),
    Column("tipo_calculo", String, nullable=False, server_default="fijo"),
    Column("porcentaje_fijo", PCT, nullable=False, server_default="0.35"),
    Column("marca", String, nullable=False, server_default="*"),
    Column("categoria", String, nullable=False, server_default="*"),
    Column("unidad_medida", String, nullable=False, server_default="USD"),
    Column("tipo_beneficio", String, nullable=False, server_default="descuento"),
    Column("monedas_aplicables", String, nullable=False, server_default="*"),
    Column("listas_aplicables", String, nullable=False, server_default="*"),
    # Exclusión, que es como el usuario razona la regla (septiembre 2026):
    # "cuando dice que aplica a las listas VES, quiere decir que NUNCA debe
    # aplicar a orden nacida con lista USD, porque aplicaría dos veces el
    # 35%, pero no que aplique a todas las órdenes en lista VES".
    #
    # Decir "aplica a X" obliga a enumerar todo lo permitido y una lista
    # nueva entra sin querer; decir "nunca a Y" fija la prohibición, que es
    # lo que de verdad protege. Acepta ids ("3,4") o los tokens
    # LISTAS_USD / LISTAS_VES. Vacío = no excluye nada.
    Column("listas_excluidas", String, nullable=False, server_default=""),
    # Lo mismo para la moneda del pago: "USD" prohíbe la regla cuando el
    # pago fue en dólares, sin tener que enumerar las permitidas.
    Column("monedas_excluidas", String, nullable=False, server_default=""),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="true"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("etiqueta", String, nullable=False, server_default=""),
    Column("tope_usd", MONEY, nullable=False, server_default="0"),
)

# --- 3.8 ReglasRecurrencia (config, effective dating, sin id natural) -------
reglas_recurrencia = Table(
    "reglas_recurrencia",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("condicion", condicion_enum, nullable=False),
    Column("tipo_beneficio", tipo_beneficio_enum, nullable=False),
    Column("valor", MONEY, nullable=False),
    Column("vigencia_desde", Date, nullable=False),
    Column("vigencia_hasta", Date, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("requiere_pago_previo", Boolean, nullable=False, server_default="false"),
    Column("pago_previo_moneda", String, nullable=False, server_default="cualquiera"),
    Column("aplica_a", String, nullable=False, server_default="linea"),
    Column("descripcion", Text, nullable=False, server_default=""),
)

# --- 3.8b Feriados (config) ---------------------------------------------------
feriados = Table(
    "feriados",
    metadata,
    Column("fecha", Date, primary_key=True),
    Column("descripcion", String, nullable=False, server_default=""),
    Column("tipo", tipo_feriado_enum, nullable=False),
)

# --- 3.9 Vinculaciones (trabajo humano; el sync NUNCA la toca) --------------
vinculaciones = Table(
    "vinculaciones",
    metadata,
    Column("vinc_id", String, primary_key=True),
    Column("pago_id", String, ForeignKey("pagos.pago_id"), nullable=False, index=True),
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), nullable=False, index=True),
    Column("monto_aplicado", MONEY, nullable=False),
    Column("hora_pago_confirmada", DateTime(timezone=False), nullable=False),
    Column("tasa_bcv_aplicada", RATE, nullable=False),
    Column("tasa_binance_aplicada", RATE, nullable=False),
    Column("es_tasa_heredada", Boolean, nullable=False, server_default="false"),
    # Equivalentes congelados -- calculados UNA vez, nunca recalculados.
    Column("equiv_usd_bcv", MONEY, nullable=True),
    Column("equiv_usd_binance", MONEY, nullable=True),
    Column("equiv_ves_bcv", MONEY, nullable=True),
    Column("equiv_ves_binance", MONEY, nullable=True),
    Column("confirmado_por", String, nullable=False, server_default=""),
    Column("timestamp_registro", DateTime(timezone=False), nullable=True),
    Column(
        "estado",
        estado_vinculacion_enum,
        nullable=False,
        server_default="pendiente",
    ),
    Column("moneda_abono", moneda_enum, nullable=False, server_default="VES"),
    Column("tipo_tasa_abono", tipo_tasa_enum, nullable=False, server_default="N_A"),
    Column("bcv_variante", String, nullable=False, server_default="USD"),
)

# --- 3.10 BandejaFacturacion (salida del motor + trabajo humano) -----------
bandeja_facturacion = Table(
    "bandeja_facturacion",
    metadata,
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), primary_key=True),
    Column("lista_aplicada", String, nullable=False, server_default=""),
    Column("precio_base_calculado", MONEY, nullable=False),
    Column("total_descuentos", MONEY, nullable=False, server_default="0"),
    Column("ncs_calculadas", MONEY, nullable=False, server_default="0"),
    Column("total_motor", MONEY, nullable=False, server_default="0"),
    Column("requiere_revision", Boolean, nullable=False, server_default="false"),
    Column("candidata_a_cierre", Boolean, nullable=False, server_default="false"),
    Column("aprobado_por", String, nullable=True),
    Column("estado", estado_bandeja_enum, nullable=False, server_default="calculado"),
    # Tarea 3 (rediseño de Ventas) -- equivalentes/teóricos por lista.
    Column("equivalente_lista_usd", MONEY, nullable=False, server_default="0"),
    Column("teorico_lista_ves", MONEY, nullable=False, server_default="0"),
    Column("teorico_lista_usd", MONEY, nullable=False, server_default="0"),
    Column("descuentos_teorico_ves", MONEY, nullable=False, server_default="0"),
    Column("descuentos_teorico_usd", MONEY, nullable=False, server_default="0"),
    Column("diferencial_en_precio", MONEY, nullable=False, server_default="0"),
)

# --- VentasTeoricos (Fase 10) -----------------------------------------------
# El teórico VES/USD de una orden es el punto de comparación FIJO contra el
# que se audita lo real (venta/factura) -- por eso vive en su propia tabla
# del módulo Ventas, NO en BandejaFacturacion (que es la bandeja de trabajo
# de Facturación: se recalcula constantemente y explícitamente SALTA
# órdenes ya facturadas -- EngineRunner.run_all -- así que sus teóricos
# quedaban ausentes justo para las órdenes donde más se necesita comparar).
# Se calcula UNA VEZ por orden (nueva orden que llega, o backfill) y NO se
# recalcula salvo que algún producto de la orden haya usado el precio de
# fallback de la ficha (no encontrado en la lista VES/USD específica) --
# ahí sí puede cambiar si luego se completa esa lista de precios.
ventas_teoricos = Table(
    "ventas_teoricos",
    metadata,
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), primary_key=True),
    Column("teorico_ves", MONEY, nullable=False, server_default="0"),
    Column("teorico_usd", MONEY, nullable=False, server_default="0"),
    Column("descuentos_teorico_ves", MONEY, nullable=False, server_default="0"),
    Column("descuentos_teorico_usd", MONEY, nullable=False, server_default="0"),
    Column("lista_ves_id", String, nullable=False, server_default=""),
    Column("lista_usd_id", String, nullable=False, server_default=""),
    # True si algún producto de la orden NO tenía precio fijo en la lista
    # VES/USD específica y se resolvió por fallback (otra pricelist
    # configurada, o el precio de venta $ de la ficha) -- señal de que este
    # teórico debe re-verificarse cuando esa lista se complete.
    Column("usa_fallback_ves", Boolean, nullable=False, server_default="false"),
    Column("usa_fallback_usd", Boolean, nullable=False, server_default="false"),
    Column("calculado_en", DateTime(timezone=False), nullable=False),
    # Huella de las líneas de la orden al momento del cálculo -- si ya no
    # coincide con las líneas actuales (orden editada en Odoo después),
    # dispara un recálculo aunque no haya fallback de precio (agosto 2026,
    # ver docstring de VentasTeorico). "" en filas viejas = desactualizada.
    Column("lineas_fingerprint", String, nullable=False, server_default=""),
)

# Hija normalizada de BandejaFacturacion.descuentos_detalle (antes un blob
# JSON en una celda de Sheets) -- DescuentoAplicado ya es un dataclass propio.
descuento_aplicado = Table(
    "descuento_aplicado",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "so_id",
        String,
        ForeignKey("bandeja_facturacion.so_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("origen", String, nullable=False),
    Column("descripcion", String, nullable=False, server_default=""),
    Column("monto", MONEY, nullable=False),
    # Qué regla produjo el descuento. Sin esto no se puede auditar el
    # motor: el detalle solo decía el origen ("volumen") y con cinco
    # reglas de volumen activas era imposible saber cuál lo dio. Lo pidió
    # el usuario al revisar el caso TERA. Ver migración a4c2e8f10d3b.
    Column("regla_id", String, nullable=False, server_default=""),
    Column("porcentaje", MONEY, nullable=True),
    Column("base", MONEY, nullable=True),
    # JSON con el desglose cuando intervino más de una regla (volumen y
    # producto apilan varias): por cada una, id, porcentaje y aporte.
    Column("componentes", Text, nullable=False, server_default=""),
)

# --- 3.11 Conciliacion (computada) -------------------------------------------
conciliacion = Table(
    "conciliacion",
    metadata,
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), primary_key=True),
    Column("total_motor", MONEY, nullable=False),
    Column("monto_odoo", MONEY, nullable=False),
    Column("ncs_odoo", MONEY, nullable=False),
    Column("diferencia", MONEY, nullable=False),
    Column("resultado", resultado_conciliacion_enum, nullable=False),
    Column("revisado_por", String, nullable=True),
)

# --- 3.12 Exclusiones (pares de descuentos mutuamente excluyentes) ----------
# El par se trata como no ordenado en el código de aplicación (se busca (a,b)
# y (b,a) antes de upsertar); se mantiene esa misma semántica aquí en vez de
# forzar un orden canónico, para no tocar la lógica que la consume.
exclusiones = Table(
    "exclusiones",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("regla_tipo_a", String, nullable=False),
    Column("regla_tipo_b", String, nullable=False),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("modo_resolucion", String, nullable=False, server_default="mayor_monto"),
    UniqueConstraint("regla_tipo_a", "regla_tipo_b", name="uq_exclusiones_par"),
)

# --- _Meta (cursor de sync + config global, key/value) -----------------------
app_settings = Table(
    "app_settings",
    metadata,
    Column("key", String, primary_key=True),
    Column("value", Text, nullable=False, server_default=""),
)

# --- UsuariosPlataforma (roles del panel web) --------------------------------
# Mismas columnas que la pestaña Sheets "UsuariosPlataforma" (ver cxc.auth):
# nombre == nombre_odoo, + salt/activo/fecha_registro, necesarias para
# verificar_password() y para desactivar un usuario sin borrar su historial.
usuarios_plataforma = Table(
    "usuarios_plataforma",
    metadata,
    Column("email", String, primary_key=True),
    Column("nombre", String, nullable=False, server_default=""),
    Column("rol", String, nullable=False, server_default=""),
    Column("password_hash", String, nullable=True),
    Column("salt", String, nullable=True),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("fecha_registro", String, nullable=False, server_default=""),
)

# --- Permisos por usuario (nov-2026, ver cxc.permisos) -------------------------
# Solo la diferencia con la base del rol: concedido=True agrega, False quita.
usuarios_permisos = Table(
    "usuarios_permisos",
    metadata,
    Column("email", String, ForeignKey("usuarios_plataforma.email"), primary_key=True),
    Column("permiso", String, primary_key=True),
    Column("concedido", Boolean, nullable=False),
    Column("actualizado_por", String, nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# Cada cambio de acceso (rol, activo, permisos), con el antes y el después. Solo-append
# (trigger), como bancos_decisiones: es el registro de quién le dio qué a quién.
accesos_bitacora = Table(
    "accesos_bitacora",
    metadata,
    Column("cambio_id", Integer, primary_key=True, autoincrement=True),
    Column("email", String, nullable=False, index=True),
    Column("antes", Text, nullable=False),  # JSON {rol, activo, permisos}
    Column("despues", Text, nullable=False),
    Column("comentario", Text, nullable=False, server_default=""),
    Column("usuario", String, nullable=False),
    Column("cambiado_en", DateTime(timezone=False), nullable=False),
)

# --- BandejaAuditoria (log de discrepancias motor vs. Odoo) ------------------
bandeja_auditoria = Table(
    "bandeja_auditoria",
    metadata,
    Column("audit_id", String, primary_key=True),
    Column("so_id", String, nullable=False, index=True),
    # Bug real (agosto 2026): esta tabla nunca tuvo columna pago_id --
    # _resincronizar_vinculaciones_con_odoo (web/app.py) siempre construyó
    # sus filas con pago_id, pero PostgresRepository lo descartaba en
    # silencio (nunca estuvo en el schema), así que la trazabilidad
    # "reasignado_por_odoo" de Cobranza nunca funcionó contra Postgres (el
    # backend real de producción) y, sin pago_id para deduplicar, el
    # resync -- que corre cada ciclo del daemon -- reescribía una fila
    # NUEVA por cada discrepancia sin resolver en cada corrida (9268+ filas
    # casi duplicadas acumuladas, pago 973 solo con 284). Ver
    # tipo_auditoria+pago_id como clave de deduplicación en
    # _resincronizar_vinculaciones_con_odoo.
    Column("pago_id", String, nullable=True, index=True),
    Column("tipo_auditoria", String, nullable=False, server_default=""),
    Column("motor_calcula_usd", MONEY, nullable=True),
    Column("odoo_registrado_usd", MONEY, nullable=True),
    Column("diferencia_usd", MONEY, nullable=True),
    Column("detalle_odoo", Text, nullable=False, server_default=""),
    Column("detalle_motor", Text, nullable=False, server_default=""),
    Column("estado", String, nullable=False, server_default=""),
    Column("revisado_por", String, nullable=True),
    Column("timestamp_audit", DateTime(timezone=False), nullable=False),
)

# --- AnomaliasAceptadas (waivers de discrepancias de facturación) ----------
# Órdenes donde el descuento que calcula el motor NO se le prometió al
# cliente, así que no debe bajar la cuenta por cobrar ni terminar en una
# nota de crédito.
#
# Decisión del usuario (septiembre 2026): el descuento se asume
# COMPROMETIDO por defecto -- "casi siempre los vendedores dan el
# descuento al cliente" -- y las excepciones se marcan a mano. El caso que
# lo motivó es TERA: el motor le calcula $3.949,79 en S00010 y S00584,
# pero "a ellos no se les dio ese descuento, pagaron completo y ya".
#
# Existe porque el usuario no permite que los vendedores toquen precios ni
# descuentos en Odoo (hay desajustes históricos, intencionales o no), así
# que el descuento vive en el motor hasta que administración emita la NC.
descuentos_no_otorgados = Table(
    "descuentos_no_otorgados",
    metadata,
    Column("so_id", String, primary_key=True),
    Column("motivo", Text, nullable=False, server_default=""),
    Column("marcado_por", String, nullable=False, server_default=""),
    Column("timestamp_marcado", String, nullable=False, server_default=""),
)


# --- Decisiones comerciales (7-oct-2026). Documenta que la NC de una orden difiere del
# motor A PROPOSITO (p. ej. S00913: la regla da 8% de pronto pago y comercialmente se dio 6%).
# No cambia ningun monto: solo le dice a la comparacion NC-contra-motor que esa diferencia ya
# esta decidida y por quien. Para el remanente que no se va a dar, sigue valiendo
# ``descuentos_no_otorgados``; para una NC por ENCIMA de la regla, esta es la unica marca.
decisiones_comerciales = Table(
    "decisiones_comerciales",
    metadata,
    Column("so_id", String, primary_key=True),
    Column("motivo", Text, nullable=False, server_default=""),
    Column("marcado_por", String, nullable=False, server_default=""),
    Column("timestamp_marcado", String, nullable=False, server_default=""),
)


# --- Vendedores (config, septiembre 2026) -- ítem 6 de la lista del usuario:
# hoy "vendedor" es solo un email suelto repetido en Cliente/OrdenVenta/Pago,
# sin tabla propia. Nace acá porque hace falta un lugar donde marcar
# es_industrial por vendedor; el email es la clave natural (no hay otro id
# estable de vendedor en Odoo que el sistema traiga hoy).
vendedores = Table(
    "vendedores",
    metadata,
    Column("vendedor_email", String, primary_key=True),
    Column("nombre", String, nullable=False, server_default=""),
    Column("es_industrial", Boolean, nullable=False, server_default="false"),
)

# --- ApiKeys (config, septiembre 2026) -- acceso de SOLO LECTURA para un
# sistema externo, pedido explícito del usuario: "cómo puedo dar acceso a
# otro software para que se conecte a nuestro sistema vía API". Nunca se
# guarda la llave en crudo -- solo su hash (mismo patrón que
# ``usuarios_plataforma.password_hash``); se muestra una única vez, al
# crearla. El middleware que la valida (``exigir_sesion_en_api`` en
# web/app.py) la deja usar SOLO en rutas GET, sin importar qué endpoint
# sea -- una llave de API nunca puede escribir, por diseño, no por
# convención de quien la use.
api_keys = Table(
    "api_keys",
    metadata,
    Column("key_id", String, primary_key=True),
    Column("nombre", String, nullable=False, server_default=""),
    Column("key_hash", String, nullable=False),
    Column("creado_por", String, nullable=False, server_default=""),
    Column("fecha_creacion", String, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("ultimo_uso", String, nullable=True),
)

# --- ClasificacionClientes (config, septiembre 2026) -- ítem 6. Tabla
# APARTE de ``clientes`` a propósito: el sync de Odoo reconstruye ``Cliente``
# completo en cada ciclo (``upsert_clientes``), así que un campo ahí se
# borraría en el siguiente sync. Este flag no existe en Odoo (pedido
# explícito del usuario: "habría que llenarlo desde este Sistema, no existe
# ese campo en odoo"), así que vive en su propia tabla que el sync nunca
# toca.
clasificacion_clientes = Table(
    "clasificacion_clientes",
    metadata,
    Column("cliente_id", String, ForeignKey("clientes.cliente_id"), primary_key=True),
    Column("es_industrial", Boolean, nullable=False, server_default="false"),
    Column("motivo", Text, nullable=False, server_default=""),
    Column("marcado_por", String, nullable=False, server_default=""),
    Column("timestamp_marcado", String, nullable=False, server_default=""),
)


discrepancias_aceptadas = Table(
    "discrepancias_aceptadas",
    metadata,
    Column("discrepancia_id", String, primary_key=True),
    Column("so_id", String, nullable=False, index=True),
    Column("factura_id", String, nullable=False, server_default=""),
    Column("tipo_discrepancia", String, nullable=False, server_default=""),
    # Huella de los valores que DEFINEN la discrepancia. Aceptarla la
    # silencia solo mientras esos valores no cambien: si cambian, el
    # detector la vuelve a mostrar como una discrepancia nueva en vez de
    # dejarla tapada por una aceptación vieja. Ver ``huella_discrepancia``
    # y la migración d4f5a6b7c8e9.
    Column("huella", String, nullable=False, server_default=""),
    # Qué decía exactamente la discrepancia cuando se aceptó -- la
    # trazabilidad que pidió el usuario, junto con quién la aceptó.
    Column("detalle", Text, nullable=False, server_default=""),
    Column("motivo_aceptacion", String, nullable=False, server_default=""),
    Column("aprobado_por", String, nullable=False, server_default=""),
    Column("timestamp_aprobacion", DateTime(timezone=False), nullable=False),
)

# --- TasasHistoricasAuditoria (archivo diario BCV/Binance -- una fila por
# día, regenerada por scripts/cargar_tasas_historicas.py desde Odoo +
# SerieTasas; la usa get_binance_rate_for_date() para convertir pagos VES a
# USD con la tasa del día EXACTO del pago). Columnas reales de Sheets --
# diferencial_bcv_binance_pct y notas quedan como texto libre (vienen con
# "%" y comentarios humanos, no son valores numéricos limpios). -----------
tasas_historicas_auditoria = Table(
    "tasas_historicas_auditoria",
    metadata,
    Column("fecha", Date, primary_key=True),
    Column("tasa_bcv_usd", RATE, nullable=True),
    Column("tasa_bcv_euro", RATE, nullable=True),
    Column("tasa_binance_promedio_diario", RATE, nullable=True),
    Column("diferencial_bcv_binance_pct", String, nullable=True),
    Column("fuente", String, nullable=False, server_default=""),
    Column("notas", String, nullable=False, server_default=""),
)

# --- ListasPreciosHistoricas (precios de catálogo de referencia antes de un
# corte -- mantenida a mano, la lee /api/reporte-saldos y /api/auditoria para
# comparar contra el precio vigente) -----------------------------------------
listas_precios_historicas = Table(
    "listas_precios_historicas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("codigo", String, nullable=False, index=True),
    Column("producto_nombre", String, nullable=False, server_default=""),
    Column("precio_usd", MONEY, nullable=False, server_default="0"),
    Column("precio_bcv_euro", MONEY, nullable=False, server_default="0"),
    # Crosswalk resuelto (código interno de Lubrikca -> product.product.id
    # de Odoo): ``codigo`` es la numeración propia de la lista histórica
    # (CSV origen), NO el default_code de Odoo ni el product_id -- y
    # ``LineaOrden.producto`` (usado en tiempo de ejecución por
    # ``_precio_unitario_linea``) es el product_id de Odoo. Sin esta
    # columna el override histórico NUNCA hace match contra una orden real
    # (bug real encontrado en auditoría, agosto 2026 -- ver
    # scripts/cruzar_codigos_lista_historica.py). Null = sin match
    # resuelto todavía.
    Column("producto_id_odoo", Integer, nullable=True, index=True),
)

# --- PagosHuerfanosCerrados (marca local -- pago sin orden abierta del
# cliente, cerrado "a favor de la empresa" por un humano; no crea asiento
# contable ni toca Odoo, solo deja de aparecer en sugerencias) -------------
pagos_huerfanos_cerrados = Table(
    "pagos_huerfanos_cerrados",
    metadata,
    Column("pago_id", String, primary_key=True),
    Column("motivo", String, nullable=False, server_default=""),
    Column("cerrado_por", String, nullable=False, server_default=""),
    Column("timestamp_cierre", DateTime(timezone=False), nullable=False),
)

# --- PagosTasaBinanceOverride (corrección manual de la tasa Binance de un
# pago AÚN PENDIENTE -- sin Vinculación real todavía, así que no hay dónde
# guardar la corrección salvo aquí por pago_id. Una vez el pago se vincula
# a una orden, la Vinculación real (tasa_binance_aplicada) toma el control
# y este registro deja de leerse para ese pago) -------------------------
pagos_tasa_binance_override = Table(
    "pagos_tasa_binance_override",
    metadata,
    Column("pago_id", String, primary_key=True),
    Column("tasa_binance", MONEY, nullable=False),
    Column("editado_por", String, nullable=False, server_default=""),
    Column("timestamp_edicion", DateTime(timezone=False), nullable=False),
)

# --- DescuentosSistemaAprobados (descuento aprobado manualmente desde la
# Bandeja 1 de Facturación -- NUNCA se escribe a Odoo, solo ajusta los
# saldos internos de CxC en /api/ventas. Un registro activo por orden;
# "activo=false" revoca sin perder el historial de aprobaciones previas) ---
descuentos_sistema_aprobados = Table(
    "descuentos_sistema_aprobados",
    metadata,
    Column("so_id", String, ForeignKey("ordenes_venta.so_id"), primary_key=True),
    Column("monto", MONEY, nullable=False, server_default="0"),
    Column("motivo", String, nullable=False, server_default=""),
    Column("aprobado_por", String, nullable=False, server_default=""),
    Column("timestamp_aprobacion", DateTime(timezone=False), nullable=False),
    Column("activo", Boolean, nullable=False, server_default="true"),
)

# --- ReglasDiasCreditoVolumen (config; alerta, NO alimenta la formula de ----
# recompra) -- rangos de volumen (litros) de la orden -> maximo de dias de
# credito que Odoo debería haber otorgado. Se usa SOLO para comparar contra
# el plazo de pago real (payment_term de la orden en Odoo) y generar una
# alerta en Ventas si Odoo otorgó más días de los que correspondían -- la
# ventana de recompra (dias de gracia) sigue usando el plazo REAL de pago de
# la orden anterior, no este máximo tabulado.
reglas_dias_credito_volumen = Table(
    "reglas_dias_credito_volumen",
    metadata,
    Column("regla_id", String, primary_key=True),
    Column("litros_minimo", MONEY, nullable=False, server_default="0"),
    # NULL = sin tope superior (ej. "501 en adelante").
    Column("litros_maximo", MONEY, nullable=True),
    Column("dias_credito_max", Integer, nullable=False),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true"),
)

# --- FechasHistoricas (fecha histórica alterna por orden) -------------------
fechas_historicas = Table(
    "fechas_historicas",
    metadata,
    Column("so_id", String, primary_key=True),
    Column("fecha_historica", Date, nullable=False),
)

# --- Bancos (fase 1 de la ingesta bancaria, nov-2026) ------------------------
# Tercer mundo de datos: ni espejo de Odoo ni trabajo humano. ``bancos_archivos``
# guarda cada estado de cuenta TAL CUAL llegó (bytes + sha256): es la evidencia y
# permite re-parsear si un parser cambia. Es solo-append: la migración le pone un
# trigger que rechaza UPDATE y DELETE. ``bancos_movimientos`` es el modelo canónico,
# deduplicado por ``huella`` (ver ``cxc.bancos.modelos``); un corte solapado no
# duplica: sus movimientos ya vistos se ignoran.
bancos_archivos = Table(
    "bancos_archivos",
    metadata,
    Column("archivo_id", Integer, primary_key=True, autoincrement=True),
    Column("sha256", String(64), nullable=False, unique=True),
    Column("banco", String, nullable=False, index=True),
    Column("cuenta", String, nullable=False),
    Column("moneda", String(3), nullable=False),
    Column("nombre_archivo", String, nullable=False),
    Column("contenido", LargeBinary, nullable=False),
    Column("cargado_en", DateTime(timezone=False), nullable=False),
    Column("cargado_por", String, nullable=False, server_default=""),
    Column("n_movimientos", Integer, nullable=False),
    Column("n_nuevos", Integer, nullable=False),
    Column("fecha_desde", Date, nullable=True),
    Column("fecha_hasta", Date, nullable=True),
    Column("saldo_inicial", MONEY, nullable=True),
    Column("saldo_final", MONEY, nullable=True),
    Column("saldo_inicial_derivado", Boolean, nullable=False, server_default="false"),
    Column("cuadra", Boolean, nullable=False),
    Column("observaciones", Text, nullable=False, server_default=""),
)

bancos_movimientos = Table(
    "bancos_movimientos",
    metadata,
    Column("huella", String(24), primary_key=True),
    Column("unique_import_id", String, nullable=False, unique=True),
    Column("banco", String, nullable=False),
    Column("cuenta", String, nullable=False),
    Column("moneda", String(3), nullable=False),
    Column("fecha", Date, nullable=False),
    Column("referencia", String, nullable=False, server_default=""),
    Column("correlativo", String, nullable=False, server_default=""),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("codigo", String, nullable=False, server_default=""),
    Column("debito", MONEY, nullable=False),
    Column("credito", MONEY, nullable=False),
    Column("saldo", MONEY, nullable=True),
    Column("orden", Integer, nullable=False),
    Column("categoria", String, nullable=False),
    Column("regla", String, nullable=False),
    Column(
        "archivo_id", Integer, ForeignKey("bancos_archivos.archivo_id"), nullable=False, index=True
    ),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    CheckConstraint("debito >= 0", name="ck_bmov_debito_no_negativo"),
    CheckConstraint("credito >= 0", name="ck_bmov_credito_no_negativo"),
    Index("ix_bmov_banco_fecha", "banco", "fecha"),
)

# --- Bancos, fase 2: pre-conciliación -------------------------------------------
# Una propuesta por movimiento (la última que generaron las reglas) y su estado. Las
# decisiones de las personas quedan además en ``bancos_decisiones``, solo-append.
bancos_propuestas = Table(
    "bancos_propuestas",
    metadata,
    Column("huella", String(24), ForeignKey("bancos_movimientos.huella"), primary_key=True),
    Column("tipo", String, nullable=False),  # pago | cuenta | ambiguo | sin_propuesta
    Column("regla", String, nullable=False),
    Column("motivo", Text, nullable=False, server_default=""),
    Column("pago_id", Integer, nullable=True),
    Column("pago_nombre", String, nullable=False, server_default=""),
    Column("cuenta", String, nullable=False, server_default=""),
    Column("puntaje", Integer, nullable=False, server_default="0"),
    Column("candidatos", Text, nullable=False, server_default="[]"),  # JSON: ids de pago
    Column("generada_en", DateTime(timezone=False), nullable=False),
    # pendiente | aprobada | rechazada | corregida
    Column("estado", String, nullable=False, server_default="pendiente", index=True),
    Column("decidida_por", String, nullable=False, server_default=""),
    Column("decidida_en", DateTime(timezone=False), nullable=True),
)

bancos_decisiones = Table(
    "bancos_decisiones",
    metadata,
    Column("decision_id", Integer, primary_key=True, autoincrement=True),
    Column(
        "huella", String(24), ForeignKey("bancos_movimientos.huella"), nullable=False, index=True
    ),
    Column("accion", String, nullable=False),  # aprobar | rechazar | corregir | reabrir
    Column("antes", Text, nullable=False),  # JSON de la propuesta antes de decidir
    Column("despues", Text, nullable=False),  # JSON de lo que quedó
    Column("comentario", Text, nullable=False, server_default=""),
    Column("usuario", String, nullable=False),
    Column("decidida_en", DateTime(timezone=False), nullable=False),
)

# --- Capturas de los bots de Telegram (nov-2026) ----------------------------------
# Cuarto mundo de datos: lo que los vendedores y la administración mandan por Telegram
# (contactos, pedidos, pagos de clientes y pagos a proveedores) y su camino a Odoo. NO es
# espejo de Odoo (el sync no la toca) ni trabajo humano de conciliación. Los JSON se
# guardan como texto, igual que el resto del esquema. ``idempotency_key`` es único: el
# mismo mensaje de Telegram nunca se registra dos veces.
capturas_bot = Table(
    "capturas_bot",
    metadata,
    Column("captura_id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String, nullable=False, index=True),  # contacto|pedido|pago|pago_proveedor
    Column("idempotency_key", String, nullable=False, unique=True),
    # PENDIENTE | INCOMPLETO | ENVIADO | ERROR
    Column("estado", String, nullable=False, server_default="PENDIENTE", index=True),
    Column("payload", Text, nullable=False),  # JSON: el borrador tal como lo confirmó el bot
    Column("fuente", Text, nullable=False, server_default="{}"),  # JSON: chat, mensaje, vendedor
    Column("auto", Boolean, nullable=False, server_default="false"),
    Column("incompleto", Text, nullable=False, server_default="[]"),  # JSON: lo que falta
    Column("resultado", Text, nullable=False, server_default="{}"),  # JSON: ids resueltos, etc.
    Column("odoo_ref", String, nullable=False, server_default=""),  # «modelo:id»
    Column("error", Text, nullable=False, server_default=""),  # mensaje legible
    Column("intentos", Integer, nullable=False, server_default="0"),
    Column("creada_en", DateTime(timezone=False), nullable=False),
    Column("actualizada_en", DateTime(timezone=False), nullable=False),
)

# Bitácora de cada captura (solo-append): recibida, intento de envío, creada en Odoo,
# error, completada, reintento manual. Es la evidencia de qué se escribió en Odoo y cuándo.
capturas_bot_eventos = Table(
    "capturas_bot_eventos",
    metadata,
    Column("evento_id", Integer, primary_key=True, autoincrement=True),
    Column(
        "captura_id", Integer, ForeignKey("capturas_bot.captura_id"), nullable=False, index=True
    ),
    Column("evento", String, nullable=False),
    Column("detalle", Text, nullable=False, server_default=""),
    Column("actor", String, nullable=False, server_default="sistema"),
    Column("en", DateTime(timezone=False), nullable=False),
)

# --- Panel de bots de Telegram (nov-2026) ------------------------------------------
# Plano de control de la familia de bots (pedidos, cobranza, compras, eventos, asana): cada
# bot reporta su latido y recibe de aquí su configuración. Mundo aparte: el sync de Odoo no
# lo toca. NUNCA se guardan tokens de Telegram ni API keys (viven en el entorno de cada bot).
bots_registro = Table(
    "bots_registro",
    metadata,
    Column("bot", String, primary_key=True),  # pedidos | cobranza | compras | eventos | asana
    Column("nombre", String, nullable=False, server_default=""),
    Column("habilitado", Boolean, nullable=False, server_default="true"),
    Column("parametros", Text, nullable=False, server_default="{}"),  # JSON
    Column("chats", Text, nullable=False, server_default="{}"),  # JSON {respaldo, grupo}
    Column("url_panel", String, nullable=False, server_default=""),
    Column("mensaje", String, nullable=False, server_default=""),
    Column("version", String, nullable=False, server_default=""),
    Column("estado", Text, nullable=False, server_default="{}"),  # JSON del último latido
    Column("ultimo_latido", DateTime(timezone=False), nullable=True),
    Column("actualizado_por", String, nullable=False, server_default="sistema"),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
    Column("creado_en", DateTime(timezone=False), nullable=False),
)

bots_usuarios = Table(
    "bots_usuarios",
    metadata,
    Column("telegram_id", BigInteger, primary_key=True, autoincrement=False),
    Column("email", String, nullable=False, server_default=""),
    Column("nombre", String, nullable=False, server_default=""),
    Column("bots", Text, nullable=False, server_default="[]"),  # JSON: ids de bots permitidos
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
)

# Un renglón por bot y día (retención corta: se podan los de más de 30 días).
bots_latidos = Table(
    "bots_latidos",
    metadata,
    Column("bot", String, primary_key=True),
    Column("dia", Date, primary_key=True),
    Column("latidos", Integer, nullable=False, server_default="0"),
    Column("mensajes", Integer, nullable=False, server_default="0"),
    Column("errores", Integer, nullable=False, server_default="0"),
    Column("ultimo", DateTime(timezone=False), nullable=False),
)

# Cambios hechos desde el panel (quién, qué, antes y después). Solo-append (trigger).
bots_bitacora = Table(
    "bots_bitacora",
    metadata,
    Column("cambio_id", Integer, primary_key=True, autoincrement=True),
    Column("entidad", String, nullable=False, index=True),  # «bot:pedidos» | «usuario:123»
    Column("accion", String, nullable=False),  # actualizar | alta | baja
    Column("antes", Text, nullable=False, server_default="{}"),
    Column("despues", Text, nullable=False, server_default="{}"),
    Column("usuario", String, nullable=False),
    Column("cambiado_en", DateTime(timezone=False), nullable=False),
)

# --- Documentos Comerciales: Cotizaciones y Pedidos (nov-2026) ---------------------
# Documentos creados desde los bots de Telegram o directamente desde la sección de Ventas en CxC,
# integrados con el catálogo real de productos de Odoo y desde donde las cotizaciones/pedidos
# pueden revisarse, editarse y enviarse a Odoo (``sale.order`` en borrador).
documentos_comerciales = Table(
    "documentos_comerciales",
    metadata,
    Column("documento_id", Integer, primary_key=True, autoincrement=True),
    Column("numero", String, nullable=False, unique=True),  # COT-00001 | PED-00001
    Column("token_preview", String(64), nullable=False, server_default="", index=True),
    Column("tipo", String, nullable=False, index=True),  # cotizacion | pedido
    # BORRADOR | PENDIENTE_APROBACION | ENVIADO_ODOO | RECHAZADO | ERROR
    Column("estado", String, nullable=False, server_default="BORRADOR", index=True),
    Column("origen", String, nullable=False, server_default="web"),  # bot | web
    Column("captura_id", Integer, nullable=True, index=True),
    Column("partner_odoo_id", Integer, nullable=True),
    Column("tipo_contacto", String, nullable=False, server_default="prospecto"),
    Column("cliente_nombre", String, nullable=False),
    Column("rif", String, nullable=False, server_default=""),
    Column("email", String, nullable=False, server_default=""),
    Column("telefono", String, nullable=False, server_default=""),
    Column("direccion", Text, nullable=False, server_default=""),
    Column("plus_code", String, nullable=False, server_default=""),
    Column("latitud", Numeric(12, 6), nullable=True),
    Column("longitud", Numeric(12, 6), nullable=True),
    Column("es_primera_compra", Boolean, nullable=False, server_default="true"),
    Column("moneda_lista", String, nullable=False, server_default="VES"),  # VES | USD
    Column("lista_precios_id", String, nullable=False, server_default=""),
    Column("lista_precios_nombre", String, nullable=False, server_default=""),
    Column("ruta_pago", String(24), nullable=False, server_default=""),
    Column("dias_credito", Integer, nullable=False, server_default="0"),
    Column("descuentos_especiales_json", Text, nullable=False, server_default="[]"),
    Column("vendedor_email", String, nullable=False, server_default=""),
    Column("fecha_entrega", Date, nullable=True),
    Column("condiciones_negociacion", Text, nullable=False, server_default=""),
    Column("observaciones", Text, nullable=False, server_default=""),
    Column("descuentos_json", Text, nullable=False, server_default="[]"),
    Column("validacion_motor_json", Text, nullable=False, server_default="{}"),
    Column("subtotal", MONEY, nullable=False, server_default="0"),
    Column("total_descuentos", MONEY, nullable=False, server_default="0"),
    Column("subtotal_neto", MONEY, nullable=False, server_default="0"),
    Column("monto_iva", MONEY, nullable=False, server_default="0"),
    Column("total_con_iva", MONEY, nullable=False, server_default="0"),
    Column("total_litros", MONEY, nullable=False, server_default="0"),
    Column("aprobado_por", String, nullable=False, server_default=""),
    Column("aprobado_en", DateTime(timezone=False), nullable=True),
    Column("auto_enviado", Boolean, nullable=False, server_default="false"),
    Column("motivos_retencion_json", Text, nullable=False, server_default="[]"),
    Column("evaluacion_politica_json", Text, nullable=False, server_default="{}"),
    Column("odoo_order_id", Integer, nullable=True),
    Column("odoo_order_name", String, nullable=False, server_default=""),
    Column("error_odoo", Text, nullable=False, server_default=""),
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

documentos_comerciales_lineas = Table(
    "documentos_comerciales_lineas",
    metadata,
    Column("linea_id", Integer, primary_key=True, autoincrement=True),
    Column(
        "documento_id",
        Integer,
        ForeignKey("documentos_comerciales.documento_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("orden", Integer, nullable=False, server_default="1"),
    Column("producto_id", String, nullable=False, server_default=""),
    Column("codigo", String, nullable=False, server_default=""),
    Column("descripcion", String, nullable=False),
    Column("presentacion", String, nullable=False, server_default=""),
    Column("litros_unidad", MONEY, nullable=False, server_default="0"),
    Column("cantidad", MONEY, nullable=False),
    Column("precio_unitario", MONEY, nullable=False, server_default="0"),
    Column("descuento_pct", PCT, nullable=False, server_default="0"),
    Column("subtotal", MONEY, nullable=False, server_default="0"),
)

# --- Cuentas Zelle de Terceros / Proveedores (Fase 2, nov-2026) -----------------
# Cuentas de Zelle pertenecientes a terceros (proveedores) donde clientes pagan
# y en Odoo generan asiento contable (Debito CxP Proveedor / Credito CxC Cliente)
# sin tocar los diarios bancarios de la empresa.
cuentas_terceros = Table(
    "cuentas_terceros",
    metadata,
    Column("cuenta_id", Integer, primary_key=True, autoincrement=True),
    Column("alias", String, nullable=False, unique=True),
    Column("titular", String, nullable=False, server_default=""),
    Column("correo_telefono", String, nullable=False, server_default=""),
    Column("proveedor_odoo_id", Integer, nullable=False, index=True),
    Column("proveedor_nombre", String, nullable=False, server_default=""),
    Column("diario_odoo_id", Integer, nullable=True),
    Column("diario_odoo_nombre", String, nullable=False, server_default=""),
    Column("cuenta_cxp_override_id", Integer, nullable=True),
    Column("cuenta_cxc_override_id", Integer, nullable=True),
    Column("moneda", String, nullable=False, server_default="USD"),
    Column("notas", Text, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true"),
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Espejo de Pagos Salientes a Proveedores en Odoo (account.payment outbound) -
pagos_proveedores_odoo = Table(
    "pagos_proveedores_odoo",
    metadata,
    Column("pago_id", String, primary_key=True),
    Column("numero_odoo", String, nullable=False, server_default=""),
    Column("partner_odoo_id", Integer, nullable=True, index=True),
    Column("proveedor_nombre", String, nullable=False, server_default=""),
    Column("rif", String, nullable=False, server_default=""),
    Column("monto", MONEY, nullable=False),
    Column("moneda", String, nullable=False, server_default="USD"),
    Column("diario_id", Integer, nullable=True),
    Column("diario_nombre", String, nullable=False, server_default=""),
    Column("referencia", String, nullable=False, server_default=""),
    Column("fecha_pago", Date, nullable=False, index=True),
    Column("estado_odoo", String, nullable=False, server_default="posted"),
    Column("reconciliado", Boolean, nullable=False, server_default="false"),
    Column("move_id", Integer, nullable=True),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Espejo de Compras y Gastos en Odoo (in_invoice / in_refund / entry GAS) -----
compras_gastos_odoo = Table(
    "compras_gastos_odoo",
    metadata,
    Column("move_id", String, primary_key=True),
    Column("numero_odoo", String, nullable=False, server_default=""),
    Column("move_type", String, nullable=False, server_default="in_invoice"),
    Column("tipo_cxc", String, nullable=False, server_default="factura_proveedor"),
    Column("partner_odoo_id", Integer, nullable=True, index=True),
    Column("proveedor_nombre", String, nullable=False, server_default=""),
    Column("rif", String, nullable=False, server_default=""),
    Column("monto_total", MONEY, nullable=False, server_default="0"),
    Column("moneda", String, nullable=False, server_default="VES"),
    Column("diario_id", Integer, nullable=True),
    Column("diario_nombre", String, nullable=False, server_default=""),
    Column("referencia", String, nullable=False, server_default=""),
    Column("fecha_documento", Date, nullable=False, index=True),
    Column("fecha_vencimiento", Date, nullable=True),
    Column("estado_odoo", String, nullable=False, server_default="posted"),
    Column("estado_pago", String, nullable=False, server_default=""),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Lotes de Caja Chica para rendición de gastos menores (Fase 4) -------------
lotes_caja_chica = Table(
    "lotes_caja_chica",
    metadata,
    Column("lote_id", Integer, primary_key=True, autoincrement=True),
    Column("codigo", String, nullable=False, unique=True),
    Column("responsable", String, nullable=False, server_default=""),
    Column("moneda", String, nullable=False, server_default="USD"),
    Column("monto_total", MONEY, nullable=False, server_default="0"),
    Column("estado", String, nullable=False, server_default="ABIERTO"),
    Column("notas", Text, nullable=False, server_default=""),
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("cerrado_en", DateTime(timezone=False), nullable=True),
)

# --- Documentos Operativos: Pagos recibidos, Facturas prov., Pagos prov. y Gastos (nov-2026) --
# Flujo homologado Bot <-> CxC (Validacion + Preview + Aprobacion) <-> Odoo: cada documento
# pasa por validacion en vivo y preview antes de ser autorizado para crearse en borrador en Odoo.
documentos_operativos = Table(
    "documentos_operativos",
    metadata,
    Column("documento_id", Integer, primary_key=True, autoincrement=True),
    Column("numero", String, nullable=False, unique=True),  # PAG-/FPR-/PPR-/GAS-00001
    Column("token_preview", String(64), nullable=False, unique=True, index=True),
    # pago | factura_proveedor | pago_proveedor | gasto
    Column("tipo", String, nullable=False, index=True),
    # BORRADOR | INCOMPLETO | PENDIENTE_APROBACION | CONFIRMADO_CXC |
    # ENVIADO_ODOO | RECHAZADO | ERROR
    Column("estado", String, nullable=False, server_default="PENDIENTE_APROBACION", index=True),
    Column("origen", String, nullable=False, server_default="web"),  # bot | web
    Column("captura_id", Integer, nullable=True, index=True),
    Column("partner_odoo_id", Integer, nullable=True),
    Column("contraparte_nombre", String, nullable=False, server_default=""),
    Column("rif", String, nullable=False, server_default=""),
    Column("monto", MONEY, nullable=True),
    Column("base_imponible", MONEY, nullable=True),
    Column("iva", MONEY, nullable=True),
    Column("moneda", String, nullable=False, server_default="VES"),
    Column("metodo_pago", String, nullable=False, server_default=""),
    Column("banco", String, nullable=False, server_default=""),
    Column("diario_id", Integer, nullable=True),
    Column("diario_nombre", String, nullable=False, server_default=""),
    Column("cuenta_contable_id", Integer, nullable=True),
    Column("cuenta_contable_codigo", String, nullable=False, server_default=""),
    Column("cuenta_contable_nombre", String, nullable=False, server_default=""),
    Column("referencia", String, nullable=False, server_default=""),
    Column("numero_documento", String, nullable=False, server_default=""),
    Column("numero_control", String, nullable=False, server_default=""),
    Column("pedido_ref", String, nullable=False, server_default=""),
    Column("factura_ref", String, nullable=False, server_default=""),
    Column("orden_ref", String, nullable=False, server_default=""),
    Column("categoria", String, nullable=False, server_default=""),
    Column("concepto", Text, nullable=False, server_default=""),
    Column("sin_factura", Boolean, nullable=False, server_default="false"),
    Column("fecha_documento", Date, nullable=True),
    Column("fecha_vencimiento", Date, nullable=True),
    Column("proveedor_telefono", String, nullable=False, server_default=""),
    Column("proveedor_email", String, nullable=False, server_default=""),
    Column("proveedor_direccion", Text, nullable=False, server_default=""),
    Column("notas", Text, nullable=False, server_default=""),
    Column("validacion_json", Text, nullable=False, server_default="{}"),
    Column("faltantes_json", Text, nullable=False, server_default="[]"),
    Column("aprobado_por", String, nullable=False, server_default=""),
    Column("aprobado_en", DateTime(timezone=False), nullable=True),
    Column("rechazo_motivo", Text, nullable=False, server_default=""),
    Column("odoo_model", String, nullable=False, server_default=""),
    Column("odoo_res_id", Integer, nullable=True),
    Column("odoo_ref", String, nullable=False, server_default=""),
    Column("error_odoo", Text, nullable=False, server_default=""),
    Column("es_zelle_tercero", Boolean, nullable=False, server_default="false"),
    Column(
        "cuenta_tercero_id",
        Integer,
        ForeignKey("cuentas_terceros.cuenta_id"),
        nullable=True,
        index=True,
    ),
    Column("beneficiario_tercero", String, nullable=False, server_default=""),
    Column("confirmado_cxc", Boolean, nullable=False, server_default="false"),
    Column("confirmado_cxc_por", String, nullable=False, server_default=""),
    Column("confirmado_cxc_en", DateTime(timezone=False), nullable=True),
    Column("numero_recibo", String, nullable=False, server_default="", index=True),
    Column("recibo_emitido_en", DateTime(timezone=False), nullable=True),
    Column(
        "lote_caja_chica_id",
        Integer,
        ForeignKey("lotes_caja_chica.lote_id"),
        nullable=True,
        index=True,
    ),
    Column("cuenta_contrapartida_id", Integer, nullable=True),
    Column("conciliado_banco_huella", String(64), nullable=False, server_default=""),
    Column("lote_recibo_id", Integer, nullable=True, index=True),
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
    Index(
        "uq_documentos_operativos_numero_recibo",
        "numero_recibo",
        unique=True,
        postgresql_where=text("numero_recibo <> ''"),
        sqlite_where=text("numero_recibo <> ''"),
    ),
)

# --- Política de Crédito y Auto-Envío por Cliente (Fase 3, nov-2026) -------------
politica_credito_cliente = Table(
    "politica_credito_cliente",
    metadata,
    Column("partner_odoo_id", Integer, primary_key=True, autoincrement=False),
    Column("cliente_nombre", String, nullable=False, server_default=""),
    Column("limite_credito_usd", MONEY, nullable=True),
    Column("limite_facturas_pendientes", Integer, nullable=True),
    Column("dias_mora_max", Integer, nullable=True),
    Column("bloquear_auto_envio", Boolean, nullable=False, server_default="false"),
    Column("notas", Text, nullable=False, server_default=""),
    Column("actualizado_por", String, nullable=False, server_default="sistema"),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Fase 5: Catálogo de correlativos Odoo + CxC y Bitácora de Siembra Histórica ---
correlativos_sistema = Table(
    "correlativos_sistema",
    metadata,
    Column("entidad", String, primary_key=True),
    Column("prefijo", String, primary_key=True),
    Column("ultimo_numero", Integer, nullable=False, server_default="0"),
    Column("ejemplo_maximo", String, nullable=False, server_default=""),
    Column("fuente", String, nullable=False, server_default="odoo"),  # odoo | cxc
    Column("total_registros", Integer, nullable=False, server_default="0"),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

siembra_bitacora = Table(
    "siembra_bitacora",
    metadata,
    Column("siembra_id", Integer, primary_key=True, autoincrement=True),
    Column("tipo", String, nullable=False, server_default="completa"),
    # EN_PROGRESO | COMPLETADA | COMPLETADA_CON_AVISOS | ERROR
    Column("estado", String, nullable=False, server_default="EN_PROGRESO", index=True),
    Column("actor", String, nullable=False, server_default="sistema"),
    Column("iniciada_en", DateTime(timezone=False), nullable=False),
    Column("finalizada_en", DateTime(timezone=False), nullable=True),
    Column("duracion_seg", Numeric(10, 2), nullable=True),
    Column("conteos_json", Text, nullable=False, server_default="{}"),
    Column("correlativos_json", Text, nullable=False, server_default="[]"),
    Column("avisos_json", Text, nullable=False, server_default="[]"),
    Column("error", Text, nullable=False, server_default=""),
)

# --- Fase 6: Maestro Único de Contactos (Odoo + Bots + CxC) y Anti-Duplicados ---
contactos_maestro = Table(
    "contactos_maestro",
    metadata,
    Column("contacto_id", Integer, primary_key=True, autoincrement=True),
    Column("odoo_partner_id", Integer, unique=True, nullable=True, index=True),
    Column("origen", String, nullable=False, server_default="cxc", index=True),  # odoo | bot | cxc
    # prospecto | cliente | proveedor | ambos
    Column("rol", String, nullable=False, server_default="prospecto", index=True),
    Column("nombre", String, nullable=False, server_default=""),
    Column("nombre_normalizado", String, nullable=False, server_default="", index=True),
    Column("rif", String, nullable=False, server_default=""),
    Column("rif_normalizado", String, nullable=False, server_default="", index=True),
    Column("telefono", String, nullable=False, server_default=""),
    Column("telefono_normalizado", String, nullable=False, server_default="", index=True),
    Column("email", String, nullable=False, server_default=""),
    Column("direccion", Text, nullable=False, server_default=""),
    Column("ciudad", String, nullable=False, server_default=""),
    Column("latitud", Numeric(10, 7), nullable=True),
    Column("longitud", Numeric(10, 7), nullable=True),
    Column("plus_code", String, nullable=False, server_default=""),
    Column("vendedor_email", String, nullable=False, server_default=""),
    # PENDIENTE | VALIDADO | ENVIADO_ODOO | DUPLICADO | DESCARTADO
    Column("estado_validacion", String, nullable=False, server_default="PENDIENTE", index=True),
    Column("completitud_pct", Integer, nullable=False, server_default="0"),
    Column("campos_faltantes_json", Text, nullable=False, server_default="[]"),
    Column("duplicado_de_id", Integer, nullable=True, index=True),
    Column("posibles_duplicados_json", Text, nullable=False, server_default="[]"),
    Column("es_borrador_telegram", Boolean, nullable=False, server_default="false"),
    Column("captura_id", Integer, nullable=True, index=True),
    Column("creado_por", String, nullable=False, server_default="sistema"),
    Column("validado_por", String, nullable=False, server_default=""),
    Column("notas", Text, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true", index=True),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Trazabilidad, Recibos de Efectivo por Lote y Ajustes de Descuento (Odoo Cleanup) ---
lotes_recibo_efectivo = Table(
    "lotes_recibo_efectivo",
    metadata,
    Column("lote_id", Integer, primary_key=True, autoincrement=True),
    Column("numero_recibo", String, unique=True, nullable=False, index=True),
    Column("vendedor_email", String, nullable=False, server_default="", index=True),
    Column("vendedor_nombre", String, nullable=False, server_default=""),
    Column("fecha_lote", Date, nullable=False, index=True),
    Column("cantidad_pagos", Integer, nullable=False, server_default="0"),
    Column("total_usd", MONEY, nullable=False, server_default="0"),
    Column("total_ves", MONEY, nullable=False, server_default="0"),
    Column("total_eur", MONEY, nullable=False, server_default="0"),
    Column("total_equivalente_usd", MONEY, nullable=False, server_default="0"),
    Column("pagos_ref_json", Text, nullable=False, server_default="[]"),
    Column("recibido_por", String, nullable=False, server_default=""),
    Column("recibido_en", DateTime(timezone=False), nullable=False),
    Column("observaciones", Text, nullable=False, server_default=""),
    Column("estado", String, nullable=False, server_default="EMITIDO", index=True),
)

orden_descuentos_ajustes = Table(
    "orden_descuentos_ajustes",
    metadata,
    Column("ajuste_id", Integer, primary_key=True, autoincrement=True),
    Column("so_id", String, nullable=False, index=True),
    # EXCLUIR_MOTOR | ESPECIAL
    Column("accion", String, nullable=False, index=True),
    Column("descuento_origen", String, nullable=False, server_default=""),
    Column("regla_id", String, nullable=False, server_default=""),
    # porcentaje | monto_fijo | exclusion
    Column("tipo_valor", String, nullable=False, server_default="porcentaje"),
    Column("porcentaje", Numeric(8, 4), nullable=True),
    Column("monto_usd", MONEY, nullable=True),
    Column("descripcion", Text, nullable=False, server_default=""),
    Column("motivo", Text, nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true", index=True),
    Column("creado_por", String, nullable=False, server_default=""),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("anulado_por", String, nullable=False, server_default=""),
    Column("anulado_en", DateTime(timezone=False), nullable=True),
)

# --- Vinculaciones bidireccionales de Ventas y Compras/Gastos (CxC + Odoo) ---
vinculaciones_ventas_op = Table(
    "vinculaciones_ventas_op",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("pago_operativo_id", Integer, nullable=True, index=True),
    Column("pago_odoo_id", String(64), nullable=True, index=True),
    Column("so_id", String(64), nullable=False, index=True),
    Column("documento_comercial_id", Integer, nullable=True, index=True),
    Column("partner_odoo_id", Integer, nullable=True, index=True),
    Column("monto_aplicado", Numeric(14, 2), nullable=False),
    Column("moneda", String(8), nullable=False, server_default="USD"),
    Column("equiv_usd_bcv", Numeric(14, 2), nullable=False, server_default="0"),
    Column("tasa_bcv", Numeric(14, 6), nullable=True),
    Column("tasa_binance_aplicada", RATE, nullable=True),
    Column("equiv_usd_binance", Numeric(14, 2), nullable=True),
    Column("origen_vinculacion", String(20), nullable=False, server_default="manual"),
    Column("estado", String(32), nullable=False, server_default="VINCULADO_CXC"),
    Column("odoo_reconciliado", Boolean, nullable=False, server_default="false"),
    Column("odoo_move_id", Integer, nullable=True),
    Column("odoo_detalle", Text, nullable=False, server_default=""),
    Column("vinculado_por", String(160), nullable=False, server_default=""),
    Column("creado_en", DateTime(timezone=False), nullable=False),
)

vinculaciones_compras = Table(
    "vinculaciones_compras",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("proveedor_odoo_id", Integer, nullable=True, index=True),
    Column("proveedor_nombre", String(255), nullable=False, server_default=""),
    Column("pago_operativo_id", Integer, nullable=True, index=True),
    Column("pago_odoo_id", String(64), nullable=True, index=True),
    Column("pago_ref", String(100), nullable=False, server_default=""),
    Column("compra_operativo_id", Integer, nullable=True, index=True),
    Column("compra_odoo_move_id", String(64), nullable=True, index=True),
    Column("compra_ref", String(100), nullable=False, server_default=""),
    Column("monto_aplicado", Numeric(14, 2), nullable=False),
    Column("moneda", String(8), nullable=False, server_default="USD"),
    Column("equiv_usd_bcv", Numeric(14, 2), nullable=False, server_default="0"),
    Column("tasa_bcv", Numeric(14, 6), nullable=True),
    Column("origen_vinculacion", String(20), nullable=False, server_default="manual"),
    Column("estado", String(32), nullable=False, server_default="VINCULADO_CXC"),
    Column("odoo_reconciliado", Boolean, nullable=False, server_default="false"),
    Column("odoo_move_id", Integer, nullable=True),
    Column("odoo_detalle", Text, nullable=False, server_default=""),
    Column("vinculado_por", String(160), nullable=False, server_default=""),
    Column("creado_en", DateTime(timezone=False), nullable=False),
)

# --- Fase 0: Cuentas Receptoras Propias de Lubrikca (validación de destino) ---
cuentas_receptoras_lubrikca = Table(
    "cuentas_receptoras_lubrikca",
    metadata,
    Column("cuenta_id", Integer, primary_key=True, autoincrement=True),
    Column("nombre", String(120), nullable=False, server_default=""),
    # banco_ves | banco_usd | pago_movil | zelle | binance | efectivo
    Column("tipo_canal", String(32), nullable=False, server_default="banco_ves", index=True),
    Column("banco_codigo_sudeban", String(4), nullable=False, server_default="", index=True),
    Column("banco_nombre", String(120), nullable=False, server_default=""),
    Column("numero_cuenta", String(40), nullable=False, server_default=""),
    Column("numero_cuenta_norm", String(40), nullable=False, server_default="", index=True),
    Column("titular_nombre", String(160), nullable=False, server_default=""),
    Column("titular_rif", String(32), nullable=False, server_default=""),
    Column("titular_rif_norm", String(32), nullable=False, server_default="", index=True),
    Column("telefono", String(32), nullable=False, server_default=""),
    Column("telefono_norm", String(32), nullable=False, server_default="", index=True),
    Column("email_zelle", String(160), nullable=False, server_default=""),
    Column("email_norm", String(160), nullable=False, server_default="", index=True),
    Column("binance_id", String(120), nullable=False, server_default="", index=True),
    Column("moneda", String(10), nullable=False, server_default="VES"),
    Column("diario_odoo_id", Integer, nullable=True, index=True),
    Column("diario_odoo_codigo", String(32), nullable=False, server_default=""),
    Column("diario_odoo_nombre", String(120), nullable=False, server_default=""),
    Column("activa", Boolean, nullable=False, server_default="true", index=True),
    Column("es_propia", Boolean, nullable=False, server_default="true"),
    Column("notas", Text, nullable=False, server_default=""),
    Column("creado_por", String(160), nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

# --- Fase 1: API v1 Móvil Offline y Portal Web/Mobile de Clientes -------------
auth_refresh_tokens = Table(
    "auth_refresh_tokens",
    metadata,
    Column("token_id", Integer, primary_key=True, autoincrement=True),
    Column("familia_id", String(64), nullable=False, index=True),
    Column("token_hash", String(128), nullable=False, unique=True, index=True),
    # vendedor | cliente_portal
    Column("sujeto_tipo", String(32), nullable=False, index=True),
    Column("sujeto_id", String(160), nullable=False, index=True),
    Column("device_id", String(120), nullable=False, server_default="", index=True),
    Column("password_version", String(32), nullable=False, server_default=""),
    Column("ip_origen", String(64), nullable=False, server_default=""),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("expira_en", DateTime(timezone=False), nullable=False, index=True),
    Column("rotado_en", DateTime(timezone=False), nullable=True),
    Column("revocado_en", DateTime(timezone=False), nullable=True),
)

dispositivos_moviles = Table(
    "dispositivos_moviles",
    metadata,
    Column("device_id", String(120), primary_key=True),
    Column("sujeto_tipo", String(32), nullable=False, index=True),
    Column("sujeto_id", String(160), nullable=False, index=True),
    Column("plataforma", String(32), nullable=False, server_default="android"),
    Column("push_token", String(255), nullable=False, server_default=""),
    Column("app_version", String(40), nullable=False, server_default=""),
    Column("ultimo_sync_en", DateTime(timezone=False), nullable=True),
    Column("ultimo_cursor", String(64), nullable=False, server_default=""),
    Column("activo", Boolean, nullable=False, server_default="true", index=True),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

clientes_portal_cuentas = Table(
    "clientes_portal_cuentas",
    metadata,
    Column("cuenta_id", Integer, primary_key=True, autoincrement=True),
    Column("cliente_id", String(64), nullable=False, index=True),
    Column("partner_odoo_id", Integer, nullable=True, index=True),
    Column("cliente_nombre", String(200), nullable=False, server_default=""),
    Column("email", String(160), nullable=False, unique=True, index=True),
    Column("telefono", String(40), nullable=False, server_default=""),
    Column("password_hash", String(255), nullable=False),
    Column("salt", String(64), nullable=False),
    # titular | compras | tesoreria
    Column("rol_portal", String(32), nullable=False, server_default="titular"),
    Column("activo", Boolean, nullable=False, server_default="true", index=True),
    Column("verificado_en", DateTime(timezone=False), nullable=True),
    Column("ultimo_acceso_en", DateTime(timezone=False), nullable=True),
    Column("creado_por", String(160), nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)

clientes_portal_invitaciones = Table(
    "clientes_portal_invitaciones",
    metadata,
    Column("invitacion_id", Integer, primary_key=True, autoincrement=True),
    Column("token_hash", String(128), nullable=False, unique=True, index=True),
    Column("cliente_id", String(64), nullable=False, index=True),
    Column("partner_odoo_id", Integer, nullable=True, index=True),
    Column("cliente_nombre", String(200), nullable=False, server_default=""),
    Column("email", String(160), nullable=False, index=True),
    Column("rol_portal", String(32), nullable=False, server_default="titular"),
    Column("creado_por", String(160), nullable=False, server_default="sistema"),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("expira_en", DateTime(timezone=False), nullable=False),
    Column("consumido_en", DateTime(timezone=False), nullable=True),
)

sync_idempotency_keys = Table(
    "sync_idempotency_keys",
    metadata,
    Column("idempotency_key", String(128), primary_key=True),
    Column("actor_tipo", String(32), nullable=False, index=True),
    Column("actor_id", String(160), nullable=False, index=True),
    Column("endpoint", String(120), nullable=False, server_default=""),
    Column("payload_hash", String(64), nullable=False),
    Column("status_code", Integer, nullable=False, server_default="200"),
    Column("response_json", Text, nullable=False, server_default="{}"),
    Column("creado_en", DateTime(timezone=False), nullable=False, index=True),
)

adjuntos_objeto = Table(
    "adjuntos_objeto",
    metadata,
    Column("adjunto_id", Integer, primary_key=True, autoincrement=True),
    Column("sha256", String(64), nullable=False, index=True),
    Column("storage_key", String(255), nullable=False, unique=True),
    Column("storage_backend", String(32), nullable=False, server_default="local"),
    Column("mime", String(80), nullable=False),
    Column("bytes", Integer, nullable=False),
    Column("nombre_archivo", String(200), nullable=False, server_default=""),
    Column("subido_por_tipo", String(32), nullable=False, server_default=""),
    Column("subido_por_id", String(160), nullable=False, server_default=""),
    Column("entidad_tipo", String(40), nullable=False, server_default=""),
    Column("entidad_id", String(64), nullable=False, server_default=""),
    Column("creado_en", DateTime(timezone=False), nullable=False),
)

# --- Fase 4: Notificaciones Push Multicanal y Suscripciones Web Push -------
notificaciones_push_outbox = Table(
    "notificaciones_push_outbox",
    metadata,
    Column("notificacion_id", Integer, primary_key=True, autoincrement=True),
    Column("dedupe_key", String(160), nullable=False, unique=True),
    Column("canal", String(32), nullable=False),
    Column("sujeto_tipo", String(32), nullable=False, index=True),
    Column("sujeto_id", String(160), nullable=False, index=True),
    Column("evento_tipo", String(64), nullable=False, index=True),
    Column("titulo", String(180), nullable=False),
    Column("cuerpo", Text, nullable=False),
    Column("datos_json", Text, nullable=False, server_default="{}"),
    Column("estado", String(32), nullable=False, server_default="PENDIENTE", index=True),
    Column("intentos", Integer, nullable=False, server_default="0"),
    Column("max_intentos", Integer, nullable=False, server_default="3"),
    Column("ultimo_error", Text, nullable=False, server_default=""),
    Column("leida_en", DateTime(timezone=False), nullable=True),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("enviado_en", DateTime(timezone=False), nullable=True),
)

web_push_suscripciones = Table(
    "web_push_suscripciones",
    metadata,
    Column("suscripcion_id", Integer, primary_key=True, autoincrement=True),
    Column("sujeto_tipo", String(32), nullable=False, index=True),
    Column("sujeto_id", String(160), nullable=False, index=True),
    Column("endpoint", String(500), nullable=False, unique=True),
    Column("p256dh", String(255), nullable=False, server_default=""),
    Column("auth", String(255), nullable=False, server_default=""),
    Column("user_agent", String(200), nullable=False, server_default=""),
    Column("activa", Boolean, nullable=False, server_default="true", index=True),
    Column("creado_en", DateTime(timezone=False), nullable=False),
    Column("actualizado_en", DateTime(timezone=False), nullable=False),
)
