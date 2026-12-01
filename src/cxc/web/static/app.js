// Sesión vencida o ausente -> de vuelta al login. Desde la auditoría de
// agosto 2026 el backend exige sesión en TODA ruta /api/ (ver
// exigir_sesion_en_api en web/app.py); antes respondía datos sin cookie,
// así que el frontend nunca necesitó manejar el 401. Se envuelve fetch una
// sola vez en vez de tocar las ~200 llamadas existentes.
(function redirigirAlLoginSi401() {
    const fetchOriginal = window.fetch;
    window.fetch = async function (...args) {
        const res = await fetchOriginal.apply(this, args);
        if (res.status === 401 && !window.location.pathname.startsWith("/login")) {
            window.location.href = "/login";
        }
        return res;
    };
})();

document.addEventListener("DOMContentLoaded", () => {
    function formatListasDisplay(raw) {
        if (!raw || raw === "*") return "Todas (*)";
        return raw.split(",").map(x => `#${x.trim()}`).join(", ");
    }

    // State
    let selectedPayment = null;
    let reporteData = []; // Cache for live filtering
    
    // Elements - Navigation
    const tabButtons = document.querySelectorAll(".tab-btn");
    const tabPanels = document.querySelectorAll(".tab-panel");

    // Subpáginas de Configuración (Descuentos / Usuarios / Listas de Precio /
    // Otras / Motor) -- agrupa las secciones existentes de #tab-config sin
    // mover sus endpoints ni su markup interno, solo oculta/muestra por
    // data-subpage. Ver docs/REDISENO_DESCUENTOS_UNIFICADOS.md.
    const configSubnavButtons = document.querySelectorAll(".config-subnav-btn");
    const configSubpageSections = document.querySelectorAll("#tab-config [data-subpage]");

    function applyConfigSubpage(subpage) {
        configSubpageSections.forEach((section) => {
            const tokens = (section.getAttribute("data-subpage") || "").split(/\s+/).filter(Boolean);
            section.classList.toggle("config-subpage-hidden", !tokens.includes(subpage));
        });
        configSubnavButtons.forEach((btn) => {
            btn.classList.toggle("active", btn.getAttribute("data-config-subpage") === subpage);
        });
        try {
            sessionStorage.setItem("cxc_config_subpage", subpage);
        } catch (_e) {
            // sessionStorage no disponible (modo privado, etc.) -- no es crítico.
        }
        if (subpage === "industrial") {
            if (typeof window.loadParametrosClasificacionIndustrial === "function") {
                window.loadParametrosClasificacionIndustrial();
            }
            if (typeof window.loadVendedores === "function") window.loadVendedores();
            if (typeof window.loadClasificacionClientes === "function") window.loadClasificacionClientes();
        }
    }

    if (configSubnavButtons.length) {
        configSubnavButtons.forEach((btn) => {
            btn.addEventListener("click", () => {
                applyConfigSubpage(btn.getAttribute("data-config-subpage"));
            });
        });
        let initialSubpage = "descuentos";
        try {
            initialSubpage = sessionStorage.getItem("cxc_config_subpage") || "descuentos";
        } catch (_e) {
            // ignorar
        }
        applyConfigSubpage(initialSubpage);
    }
    window.irACriteriosClienteIndustrial = function () {
        applyConfigSubpage("industrial");
        const card = document.getElementById("clasificacion-industrial-params-card");
        if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    // Elements - KPIs
    const kpiCobrables = document.getElementById("kpi-cobrables");
    const kpiSinAsignar = document.getElementById("kpi-sin-asignar");
    const kpiAlertas = document.getElementById("kpi-alertas");
    
    // Elements - Dashboard/Payments
    const formPagoId = document.getElementById("form-pago-id");
    const formClienteNombre = document.getElementById("form-cliente-nombre");
    const formClienteId = document.getElementById("form-cliente-id");
    const formPagoMoneda = document.getElementById("form-pago-moneda");
    const formPagoDisponible = document.getElementById("form-pago-disponible");
    const formSoSelect = document.getElementById("form-so-select");
    const formMontoAplicar = document.getElementById("form-monto-aplicar");
    const btnSubmit = document.getElementById("btn-submit");
    const vinculacionForm = document.getElementById("vinculacion-form");
    const bandejaTableBody = document.getElementById("bandeja-table-body");

    // Elements - Payment Allocator VES dynamic rate adjuster
    const groupFechaHoraPago = document.getElementById("group-fecha-hora-pago");
    const groupTasasReferencia = document.getElementById("group-tasas-referencia");
    const formPagoFecha = document.getElementById("form-pago-fecha");
    const formPagoHora = document.getElementById("form-pago-hora");
    const lblTasaBcv = document.getElementById("lbl-tasa-bcv");
    const lblTasaBinance = document.getElementById("lbl-tasa-binance");
    const lblEqBcv = document.getElementById("lbl-eq-bcv");
    const lblEqBinance = document.getElementById("lbl-eq-binance");

    // Elements - Config
    const settingsForm = document.getElementById("settings-form");
    const cfgMetaDays = document.getElementById("cfg-meta-days");
    const cfgMetaRecompra = document.getElementById("cfg-meta-recompra");
    const cfgMetaMarcaFallback = document.getElementById("cfg-meta-marca-fallback");
    const cfgMetaAjusteIndustrial = document.getElementById("cfg-meta-ajuste-industrial");
    const cfgMetaUmbralLitrosIndustrial = document.getElementById("cfg-meta-umbral-litros-industrial");

    const tasaForm = document.getElementById("tasa-form");
    const cfgTasaBcv = document.getElementById("cfg-tasa-bcv");
    const cfgTasaBinance = document.getElementById("cfg-tasa-binance");
    const btnSyncOdooRates = document.getElementById("btn-sync-odoo-rates");
    const tasasTableBody = document.getElementById("tasas-table-body");
    
    const feriadoForm = document.getElementById("feriado-form");
    const cfgFeriadoFecha = document.getElementById("cfg-feriado-fecha");
    const cfgFeriadoDesc = document.getElementById("cfg-feriado-desc");
    const feriadosTableBody = document.getElementById("feriados-table-body");

    const descuentoForm = document.getElementById("descuento-form");
    const cfgDescMarca = document.getElementById("cfg-desc-marca");
    const cfgDescCat = document.getElementById("cfg-desc-cat");
    const cfgDescTipo = document.getElementById("cfg-desc-tipo");
    const cfgDescPorcentaje = document.getElementById("cfg-desc-porcentaje");
    const cfgDescDesde = document.getElementById("cfg-desc-desde");
    const cfgDescHasta = document.getElementById("cfg-desc-hasta");
    const cfgDescListas = document.getElementById("cfg-desc-listas");
    const descuentosTableBody = document.getElementById("descuentos-table-body");

    const listasPrecioTableBody = document.getElementById("listas-precio-table-body");
    const productosTableBody = document.getElementById("productos-table-body");
    const clientesAuditoriaTableBody = document.getElementById("clientes-auditoria-table-body");

    // Elements - Promociones Primera Compra
    const promoForm = document.getElementById("promo-form");
    const cfgPromoTipoBeneficio = document.getElementById("cfg-promo-tipo-beneficio");
    const cfgPromoProductos = document.getElementById("cfg-promo-productos");
    const cfgPromoProductosBuscar = document.getElementById("cfg-promo-productos-buscar");
    const cfgPromoProductosCount = document.getElementById("promo-productos-count");
    const cfgPromoRegaloTipo = document.getElementById("cfg-promo-regalo-tipo");
    const cfgPromoValor = document.getElementById("cfg-promo-valor");
    const cfgPromoCompraMinima = document.getElementById("cfg-promo-compra-minima");
    const cfgPromoFallback = document.getElementById("cfg-promo-fallback");
    const cfgPromoDesde = document.getElementById("cfg-promo-desde");
    const cfgPromoHasta = document.getElementById("cfg-promo-hasta");
    const promosTableBody = document.getElementById("promos-table-body");
    const promoProductosSection = document.getElementById("promo-productos-section");
    const promoRegaloTipoSection = document.getElementById("promo-regalo-tipo-section");
    const promoPorcentajeSection = document.getElementById("promo-porcentaje-section");

    // Elements - Exclusiones
    const exclusionForm = document.getElementById("exclusion-form");
    const cfgExclTipoA = document.getElementById("cfg-excl-tipo-a");
    const cfgExclTipoB = document.getElementById("cfg-excl-tipo-b");
    const excluisionesTableBody = document.getElementById("exclusiones-table-body");

    // Elements - Descuentos por Volumen
    const descuentoVolumenForm = document.getElementById("descuento-volumen-form");
    const cfgDescVolMarca = document.getElementById("cfg-desc-vol-marca");
    const cfgDescVolCat = document.getElementById("cfg-desc-vol-cat");
    const cfgDescVolLitros = document.getElementById("cfg-desc-vol-litros");
    const cfgDescVolPorcentaje = document.getElementById("cfg-desc-vol-porcentaje");
    const cfgDescVolDesde = document.getElementById("cfg-desc-vol-desde");
    const cfgDescVolHasta = document.getElementById("cfg-desc-vol-hasta");
    const cfgDescVolListas = document.getElementById("cfg-desc-vol-listas");
    const descuentosVolumenTableBody = document.getElementById("descuentos-volumen-table-body");

    // Elements - 3 Bandejas Dashboard
    const bandeja1TableBody = document.getElementById("bandeja1-table-body");
    const bandeja2TableBody = document.getElementById("bandeja2-table-body");
    const bandeja3TableBody = document.getElementById("bandeja3-table-body");
    const bandejaEnProcesoDePagoTableBody = document.getElementById("bandeja-en-proceso-de-pago-table-body");

    // User Session & Multi-Page Initialization
    let currentUserSession = null;

    async function initUserSession() {
        try {
            const res = await fetch("/api/auth/me");
            if (res.ok) {
                currentUserSession = await res.json();
                renderUserProfile(currentUserSession);
                filterNavbarByPermissions(currentUserSession);
                // Bug real (25-sep-2026, reportado por el usuario): en una
                // carga directa de /configuracion (F5, o entrar por URL en
                // vez de clic en el menú), initCurrentPage() ya corrió y
                // decidió si cargar la lista de usuarios ANTES de que esta
                // función (fetch a /api/auth/me, siempre asíncrono) supiera
                // el rol -- currentUserSession todavía era null, así que el
                // gate "es admin" nunca se cumplía y el panel se quedaba
                // colgado en "Cargando..." para siempre, sin ni siquiera
                // pedir /api/admin/usuarios. Si para cuando el rol SÍ se
                // conoce ya estamos en Configuración y es admin, se dispara
                // acá -- la misma condición que initCurrentPage() ya
                // evalúa, solo que esta vez con el dato correcto.
                if (
                    currentUserSession.rol === "admin" &&
                    window.location.pathname.toLowerCase().replace(/^\/+|\/+$/g, "").split("/")[0] === "configuracion"
                ) {
                    if (typeof loadAdminUsuarios === "function") loadAdminUsuarios();
                    if (typeof loadApiKeys === "function") loadApiKeys();
                }
            }
        } catch (err) {
            console.error("Error fetching user session:", err);
        }
    }

    function renderUserProfile(user) {
        const nameEl = document.getElementById("header-user-name");
        const roleEl = document.getElementById("header-user-role");
        const avatarEl = document.getElementById("header-avatar");

        if (nameEl) nameEl.textContent = user.nombre || user.email;
        if (roleEl) roleEl.textContent = user.nombre_rol || user.rol;
        if (avatarEl) {
            const initial = (user.nombre || user.email || "U").charAt(0).toUpperCase();
            avatarEl.textContent = initial;
        }
    }

    function filterNavbarByPermissions(user) {
        const navLinks = document.querySelectorAll(".nav-link");
        const perms = user.permisos || ["reporte"];
        const isAdm = user.rol === "admin";

        navLinks.forEach(link => {
            const page = link.dataset.page;
            const isDashboardCard = link.parentElement && link.parentElement.id === "dashboard-quick-actions";
            
            if (!page || page === "dashboard" || isAdm || perms.includes(page)) {
                link.style.display = isDashboardCard ? "block" : "inline-flex";
            } else {
                link.style.display = "none";
            }
        });

        const adminPanel = document.getElementById("admin-user-mgmt-panel");
        if (adminPanel) {
            adminPanel.style.display = isAdm ? "block" : "none";
        }
        const apiKeysPanel = document.getElementById("admin-api-keys-panel");
        if (apiKeysPanel) {
            apiKeysPanel.style.display = isAdm ? "block" : "none";
        }
        const bitacoraAccesos = document.getElementById("admin-accesos-bitacora-panel");
        if (bitacoraAccesos) {
            bitacoraAccesos.style.display = isAdm ? "block" : "none";
        }

        const reciboBtnContainer = document.getElementById("btn-generar-recibo-container");
        if (reciboBtnContainer) {
            const canGenerateReceipt = isAdm || perms.includes("cobranza.recibo");
            reciboBtnContainer.style.display = canGenerateReceipt ? "block" : "none";
        }

        const recalcularTodoContainer = document.getElementById("recalcular-todo-container");
        if (recalcularTodoContainer) {
            const canRecalcularTodo = isAdm || perms.includes("sistema.recalcular");
            recalcularTodoContainer.style.display = canRecalcularTodo ? "block" : "none";
        }
    }

    // Page Route Initialization
    function initCurrentPage() {
        let rawPath = window.location.pathname.toLowerCase();
        let path = rawPath.replace(/^\/+|\/+$/g, '').split('/')[0].split('?')[0].split('#')[0].trim();
        if (!path || path === "index.html") path = "dashboard";

        const pageToTabMap = {
            "dashboard": "tab-dashboard",
            "facturacion": "tab-facturacion",
            "cobranza": "tab-cobranza",
            "ventas": "tab-ventas",
            "reporte": "tab-reporte",
            "auditoria": "tab-auditoria",
            "inventario": "tab-inventario",
            "bancos": "tab-bancos",
            "capturas": "tab-capturas",
            "bots": "tab-bots",
            "configuracion": "tab-config"
        };

        const targetTabId = pageToTabMap[path] || "tab-dashboard";

        // Active Link Highlight
        document.querySelectorAll(".nav-link").forEach(link => {
            if (link.dataset.page === path) {
                link.classList.add("active");
            } else {
                link.classList.remove("active");
            }
        });

        // Active Tab Panel Show
        const tabPanels = document.querySelectorAll(".tab-panel");
        tabPanels.forEach(panel => {
            if (panel.id === targetTabId) {
                panel.classList.add("active");
            } else {
                panel.classList.remove("active");
            }
        });

        // Load data for active page safely
        try {
            if (path === "dashboard") {
                if (typeof loadTasasPromedios === "function") loadTasasPromedios();
                if (typeof loadReporteDiario === "function") loadReporteDiario();
                // Las tarjetas de saldos ahora viven en el Dashboard (movidas
                // desde Reporte); loadReporte() las llena vía /api/reporte-saldos.
                if (typeof loadReporte === "function") loadReporte();
            } else if (path === "facturacion") {
                if (typeof loadBandeja === "function") loadBandeja();
            } else if (path === "cobranza") {
                if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
            } else if (path === "ventas") {
                if (typeof loadVentas === "function") loadVentas();
            } else if (path === "reporte") {
                if (typeof loadReporte === "function") loadReporte();
                if (typeof loadReporteCxcCliente === "function") loadReporteCxcCliente();
            } else if (path === "auditoria") {
                if (typeof loadBalanceComprobacion === "function") loadBalanceComprobacion();
                if (typeof loadAuditoria === "function") loadAuditoria();
            } else if (path === "inventario") {
                if (typeof loadInventario === "function") loadInventario();
            } else if (path === "bancos") {
                if (typeof loadBancos === "function") loadBancos();
            } else if (path === "capturas") {
                if (typeof loadCapturas === "function") loadCapturas();
            } else if (path === "bots") {
                if (typeof loadBots === "function") loadBots();
            } else if (path === "configuracion") {
                if (typeof loadConfigData === "function") loadConfigData();
                if (typeof loadPricelistMapeo === "function") loadPricelistMapeo();
                if (typeof loadReglasConsolidadas === "function") loadReglasConsolidadas();
                if (currentUserSession && currentUserSession.rol === "admin") {
                    if (typeof loadAdminUsuarios === "function") loadAdminUsuarios();
                    if (typeof loadApiKeys === "function") loadApiKeys();
                }
            }
        } catch (err) {
            console.error("Error cargando datos para la página " + path + ":", err);
        }
    }
    window.initCurrentPage = initCurrentPage;

    window.recalcularTodo = async function() {
        const btn = document.getElementById("btn-recalcular-todo");
        const statusEl = document.getElementById("recalcular-todo-status");
        if (!confirm("¿Forzar el recálculo completo del motor de descuentos para TODAS las órdenes? Puede tardar varios minutos en segundo plano.")) {
            return;
        }
        try {
            if (btn) btn.disabled = true;
            if (statusEl) statusEl.textContent = "Iniciando recálculo en segundo plano...";
            const res = await fetch("/api/admin/recalcular-todo", { method: "POST" });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
                if (statusEl) statusEl.textContent = "✅ " + (data.message || "Recálculo iniciado.") + " Los reportes se actualizarán en unos minutos.";
            } else {
                if (statusEl) statusEl.textContent = "❌ Error: " + (data.detail || "No se pudo iniciar el recálculo.");
            }
        } catch (err) {
            if (statusEl) statusEl.textContent = "❌ Error de red al iniciar el recálculo.";
            console.error(err);
        } finally {
            if (btn) btn.disabled = false;
        }
    };

    // --- Panel de accesos (nov-2026): rol como base + ajustes por persona. ---
    // Ver cxc/permisos.py. Cada cambio queda en la bitácora de accesos.
    const _accEsc = (v) => String(v == null ? "" : v)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    let _accCatalogo = null;
    let _accUsuarios = [];
    let _accAbierto = null;

    async function _accCargarCatalogo() {
        if (_accCatalogo) return _accCatalogo;
        const res = await fetch("/api/admin/permisos/catalogo");
        if (!res.ok) throw new Error("No se pudo leer el catálogo de permisos");
        _accCatalogo = await res.json();
        return _accCatalogo;
    }

    function _accBase(rol) {
        const r = (_accCatalogo.roles || []).find(x => x.rol === rol);
        return new Set(r ? r.base : []);
    }

    function _accNombreRol(rol) {
        const r = _accCatalogo ? (_accCatalogo.roles || []).find(x => x.rol === rol) : null;
        return r ? r.nombre : rol;
    }

    function _accNombres() {
        return _accCatalogo ? Object.fromEntries(_accCatalogo.permisos.map(p => [p.clave, p.nombre])) : {};
    }

    function _accResumen(u) {
        if (u.rol === "admin") return '<span style="color:#475569;">Todo (Administrador)</span>';
        const nombres = _accNombres();
        const ajustes = Object.entries(u.ajustes || {});
        const mas = ajustes.filter(([, v]) => v).map(([k]) => nombres[k] || k);
        const menos = ajustes.filter(([, v]) => !v).map(([k]) => nombres[k] || k);
        if (!mas.length && !menos.length) return '<span style="color:#64748b;">Lo del rol</span>';
        return [
            ...mas.map(n => `<span class="acc-chip acc-mas">+ ${_accEsc(n)}</span>`),
            ...menos.map(n => `<span class="acc-chip acc-menos">− ${_accEsc(n)}</span>`),
        ].join(" ");
    }

    function _accFila(u, i) {
        const nombre = u.nombre_odoo && u.nombre_odoo !== u.email
            ? `<div style="font-size:0.78rem; color:#64748b;">${_accEsc(u.nombre_odoo)}</div>` : "";
        return `<tr>
            <td><strong>${_accEsc(u.email)}</strong>${nombre}</td>
            <td>${_accEsc(_accNombreRol(u.rol))}</td>
            <td style="max-width:360px;">${_accResumen(u)}</td>
            <td><span class="state-badge ${u.activo ? "cierre" : ""}">${u.activo ? "Activo" : "Desactivado"}</span></td>
            <td style="white-space:nowrap;">
                <button type="button" class="btn btn-primary" data-acc-editar="${i}" style="padding:0.3rem 0.65rem; font-size:0.78rem;">${_accAbierto === i ? "Cerrar" : "Editar accesos"}</button>
                <button type="button" class="btn btn-secondary" data-acc-clave="${i}" style="padding:0.3rem 0.65rem; font-size:0.78rem;">🔒 Restablecer clave</button>
            </td>
        </tr>` + (_accAbierto === i ? `<tr class="acc-editor-fila"><td colspan="5">${_accEditor(u, i)}</td></tr>` : "");
    }

    function _accCasillas(rol, marcados) {
        const base = _accBase(rol);
        const esAdmin = rol === "admin";
        const hayBancos = [...marcados].some(c => c.startsWith("bancos."));
        const grupos = {};
        _accCatalogo.permisos.forEach(p => { (grupos[p.grupo] = grupos[p.grupo] || []).push(p); });
        return Object.entries(grupos).map(([grupo, ps]) => `
            <fieldset class="acc-grupo">
                <legend>${_accEsc(grupo)}</legend>
                ${ps.map(p => {
                    let on = esAdmin || marcados.has(p.clave);
                    if (!esAdmin && p.clave === "bancos") on = hayBancos;
                    if (p.clave === "dashboard") on = true;
                    const fijo = esAdmin || !p.editable;
                    const difiere = !esAdmin && p.editable && on !== base.has(p.clave);
                    const marca = difiere
                        ? ` <span class="acc-chip ${on ? "acc-mas" : "acc-menos"}">${on ? "agregado" : "quitado"}</span>` : "";
                    return `<label class="acc-permiso${fijo ? " acc-fijo" : ""}">
                        <input type="checkbox" data-acc-permiso="${_accEsc(p.clave)}" ${on ? "checked" : ""} ${fijo ? "disabled" : ""}>
                        <span><strong>${_accEsc(p.nombre)}</strong>${marca}<small>${_accEsc(p.descripcion)}</small></span>
                    </label>`;
                }).join("")}
            </fieldset>`).join("");
    }

    function _accEditor(u, i) {
        const opciones = _accCatalogo.roles.map(r =>
            `<option value="${_accEsc(r.rol)}" ${r.rol === u.rol ? "selected" : ""}>${_accEsc(r.nombre)}</option>`).join("");
        const yo = !!(currentUserSession && currentUserSession.email === u.email);
        const bloqueo = yo ? ' disabled title="No puedes cambiar tu propio rol ni desactivarte"' : "";
        return `<div class="acc-editor" data-acc-i="${i}">
            <div class="acc-editor-top">
                <label>Rol (base) <select data-acc-rol class="filter-select"${bloqueo}>${opciones}</select></label>
                <label class="acc-activo"><input type="checkbox" data-acc-activo ${u.activo ? "checked" : ""}${bloqueo}> Activo</label>
            </div>
            <p class="acc-nota">Marca lo que esta persona debe poder hacer. Lo que difiere de su rol queda señalado como <em>agregado</em> o <em>quitado</em>. Si cambias el rol, se cargan los permisos base de ese rol.</p>
            <div class="acc-casillas">${_accCasillas(u.rol, new Set(u.permisos))}</div>
            <div class="acc-editor-pie">
                <input type="text" data-acc-comentario class="filter-select" placeholder="Motivo del cambio (queda en la bitácora)" maxlength="300">
                <button type="button" class="btn btn-primary" data-acc-guardar="${i}">Guardar</button>
                <button type="button" class="btn btn-secondary" data-acc-cancelar>Cancelar</button>
                <span data-acc-msg class="acc-msg"></span>
            </div>
        </div>`;
    }

    function _accRender() {
        const tbody = document.getElementById("admin-usuarios-table-body");
        if (!tbody) return;
        if (!_accUsuarios.length) {
            tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No hay usuarios registrados en la plataforma.</td></tr>';
            return;
        }
        tbody.innerHTML = _accUsuarios.map(_accFila).join("");
    }

    window.loadAdminUsuarios = async function() {
        const tbody = document.getElementById("admin-usuarios-table-body");
        if (!tbody) return;
        tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Cargando usuarios...</td></tr>';
        try {
            await _accCargarCatalogo();
            const res = await fetch("/api/admin/usuarios");
            if (!res.ok) throw new Error((await res.json()).detail || "Error en servidor");
            _accUsuarios = await res.json();
            _accAbierto = null;
            _accRender();
            loadAccesosBitacora();
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="5" class="table-empty">❌ ${_accEsc(err.message)}</td></tr>`;
            console.error(err);
        }
    };

    async function _accGuardar(i, editor) {
        const u = _accUsuarios[i];
        const msg = editor.querySelector("[data-acc-msg]");
        const permisos = [...editor.querySelectorAll("[data-acc-permiso]")]
            .filter(c => c.checked && !c.disabled).map(c => c.dataset.accPermiso);
        const cuerpo = {
            rol: editor.querySelector("[data-acc-rol]").value,
            activo: editor.querySelector("[data-acc-activo]").checked,
            permisos,
            comentario: editor.querySelector("[data-acc-comentario]").value,
        };
        msg.textContent = "Guardando...";
        msg.style.color = "#475569";
        try {
            const res = await fetch(`/api/admin/usuarios/${encodeURIComponent(u.email)}/acceso`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(cuerpo),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || "Error en servidor");
            Object.assign(u, { rol: data.rol, activo: data.activo, permisos: data.permisos, ajustes: data.ajustes });
            _accAbierto = null;
            _accRender();
            loadAccesosBitacora();
        } catch (err) {
            msg.textContent = "❌ " + err.message;
            msg.style.color = "#be123c";
        }
    }

    document.addEventListener("click", (ev) => {
        const t = ev.target.closest("[data-acc-editar],[data-acc-clave],[data-acc-guardar],[data-acc-cancelar]");
        if (!t) return;
        if (t.dataset.accEditar !== undefined) {
            const i = Number(t.dataset.accEditar);
            _accAbierto = _accAbierto === i ? null : i;
            _accRender();
        } else if (t.dataset.accClave !== undefined) {
            adminResetPassword(_accUsuarios[Number(t.dataset.accClave)].email);
        } else if (t.dataset.accGuardar !== undefined) {
            _accGuardar(Number(t.dataset.accGuardar), t.closest(".acc-editor"));
        } else {
            _accAbierto = null;
            _accRender();
        }
    });

    document.addEventListener("change", (ev) => {
        const editor = ev.target.closest(".acc-editor");
        if (!editor) return;
        const rol = editor.querySelector("[data-acc-rol]").value;
        let marcados;
        if (ev.target.matches("[data-acc-rol]")) {
            marcados = _accBase(rol);
        } else if (ev.target.matches("[data-acc-permiso]")) {
            marcados = new Set([...editor.querySelectorAll("[data-acc-permiso]")]
                .filter(c => c.checked).map(c => c.dataset.accPermiso));
        } else {
            return;
        }
        editor.querySelector(".acc-casillas").innerHTML = _accCasillas(rol, marcados);
    });

    function _accDiff(c) {
        const a = c.antes, d = c.despues, partes = [];
        const nombres = _accNombres();
        if (a.rol !== d.rol) partes.push(`Rol: ${_accEsc(_accNombreRol(a.rol))} → ${_accEsc(_accNombreRol(d.rol))}`);
        if (a.activo !== d.activo) partes.push(d.activo ? "Activado" : "Desactivado");
        const antes = new Set(a.permisos), despues = new Set(d.permisos);
        const mas = d.permisos.filter(p => !antes.has(p)).map(p => nombres[p] || p);
        const menos = a.permisos.filter(p => !despues.has(p)).map(p => nombres[p] || p);
        if (mas.length) partes.push(`<span class="acc-chip acc-mas">+ ${mas.map(_accEsc).join(", ")}</span>`);
        if (menos.length) partes.push(`<span class="acc-chip acc-menos">− ${menos.map(_accEsc).join(", ")}</span>`);
        return partes.join(" · ") || "Sin cambios visibles";
    }

    window.loadAccesosBitacora = async function() {
        const tbody = document.getElementById("admin-accesos-bitacora-body");
        if (!tbody) return;
        try {
            const res = await fetch("/api/admin/accesos/bitacora?limite=100");
            if (!res.ok) throw new Error((await res.json()).detail || "Error en servidor");
            const { cambios } = await res.json();
            tbody.innerHTML = cambios.length ? cambios.map(c => `<tr>
                <td style="white-space:nowrap;">${_accEsc(c.cambiado_en.replace("T", " "))}</td>
                <td>${_accEsc(c.email)}</td>
                <td>${_accDiff(c)}</td>
                <td>${_accEsc(c.comentario || "")}</td>
                <td>${_accEsc(c.usuario)}</td>
            </tr>`).join("") : '<tr><td colspan="5" class="table-empty">Todavía no hay cambios de acceso registrados.</td></tr>';
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="5" class="table-empty">❌ ${_accEsc(err.message)}</td></tr>`;
        }
    };

    window.adminResetPassword = async function(email) {
        const newPassword = prompt(`Introduce la nueva contraseña para el usuario ${email}:`);
        if (!newPassword || newPassword.trim().length < 6) {
            if (newPassword !== null) alert("❌ La contraseña debe tener al menos 6 caracteres.");
            return;
        }
        try {
            const res = await fetch("/api/auth/reset-password", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ email, password: newPassword.trim() })
            });
            if (res.ok) {
                alert(`✅ Contraseña de ${email} restablecida exitosamente.`);
            } else {
                const err = await res.json();
                alert(`❌ Error: ${err.detail || 'No se pudo restablecer'}`);
            }
        } catch (err) {
            alert("❌ Error de red.");
        }
    };

    // --- Llaves de API de solo lectura (septiembre 2026) -----------------
    window.loadApiKeys = async function() {
        const tbody = document.getElementById("admin-api-keys-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Cargando llaves de API...</td></tr>';
            const res = await fetch("/api/admin/api-keys");
            if (!res.ok) throw new Error("HTTP " + res.status);
            const keys = await res.json();
            if (keys.length === 0) {
                tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No hay llaves de API creadas.</td></tr>';
                return;
            }
            tbody.innerHTML = "";
            keys.forEach(k => {
                const row = document.createElement("tr");
                row.innerHTML = `
                    <td><strong>${k.nombre}</strong></td>
                    <td><small>${k.creado_por || '-'}</small></td>
                    <td><small>${k.fecha_creacion ? k.fecha_creacion.replace("T", " ").split(".")[0] : '-'}</small></td>
                    <td><span class="state-badge ${k.activo ? 'cierre' : ''}">${k.activo ? 'Activa' : 'Revocada'}</span></td>
                    <td>
                        <button class="btn btn-secondary" onclick="toggleApiKey('${k.key_id}', ${!k.activo})" style="padding: 0.3rem 0.65rem; font-size: 0.78rem;">${k.activo ? '🚫 Revocar' : '♻️ Reactivar'}</button>
                    </td>
                `;
                tbody.appendChild(row);
            });
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Error cargando llaves de API.</td></tr>';
            console.error(err);
        }
    };

    window.toggleApiKey = async function(keyId, nuevoActivo) {
        if (!nuevoActivo && !confirm("¿Revocar esta llave? El sistema externo que la use dejará de poder conectarse de inmediato.")) return;
        try {
            const res = await fetch("/api/admin/api-keys/revocar", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ key_id: keyId, activo: nuevoActivo })
            });
            if (res.ok) {
                loadApiKeys();
            } else {
                const err = await res.json();
                alert(`❌ Error: ${err.detail || 'No se pudo actualizar la llave'}`);
            }
        } catch (err) {
            alert("❌ Error de red.");
        }
    };

    const crearApiKeyForm = document.getElementById("crear-api-key-form");
    if (crearApiKeyForm) {
        crearApiKeyForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const nombreInput = document.getElementById("api-key-nombre");
            const aviso = document.getElementById("api-key-nueva-aviso");
            try {
                const res = await fetch("/api/admin/api-keys", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ nombre: nombreInput ? nombreInput.value : "" })
                });
                const data = await res.json();
                if (res.ok && aviso) {
                    aviso.style.display = "block";
                    aviso.innerHTML = `
                        <strong>✅ Llave creada -- guárdala ahora, no se vuelve a mostrar:</strong>
                        <div style="margin-top:0.5rem;font-family:monospace;background:white;padding:0.6rem;border-radius:6px;border:1px solid #ddd6fe;word-break:break-all;user-select:all;">${data.api_key}</div>
                        <div style="margin-top:0.5rem;font-size:0.82rem;color:#475569;">Úsala como header <code>Authorization: Bearer ${data.api_key}</code>. Solo sirve para leer (GET) -- nunca puede crear, editar ni borrar nada.</div>
                    `;
                    if (nombreInput) nombreInput.value = "";
                    loadApiKeys();
                } else {
                    alert(`❌ Error: ${data.detail || 'No se pudo crear la llave'}`);
                }
            } catch (err) {
                alert("❌ Error de red al crear la llave.");
            }
        });
    }

    // Run user session setup
    initUserSession();

    // Fetch and render KPIs
    async function loadKPIs() {
        try {
            const res = await fetch("/api/resumen");
            if (res.ok) {
                const data = await res.json();
                if (kpiCobrables) kpiCobrables.textContent = new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(data.total_por_cobrar_usd);
                if (kpiSinAsignar) kpiSinAsignar.textContent = new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(data.pagos_sin_asignar_usd);
                const kpiSinAsignarVes = document.getElementById("kpi-sin-asignar-ves");
                if (kpiSinAsignarVes) kpiSinAsignarVes.textContent = "Bs. " + new Intl.NumberFormat('es-VE', { minimumFractionDigits: 2 }).format(data.pagos_sin_asignar_ves || 0);
                if (kpiAlertas) {
                    kpiAlertas.textContent = data.alertas_reconciliacion;
                    if (data.alertas_reconciliacion > 0) {
                        kpiAlertas.classList.add("danger");
                    } else {
                        kpiAlertas.classList.remove("danger");
                    }
                }
            }
        } catch (err) {
            console.error("Error loading KPIs:", err);
        }
    }

    // Abre el modal de vinculación manual pre-cargado con un pago de la
    // tabla unificada "Pagos Pendientes por Asociar" (fusiona lo que antes
    // eran dos paneles/listas separados con datos potencialmente distintos).
    window.abrirModalVincularManual = function(idx) {
        const item = currentSugerenciasList[idx];
        const modal = document.getElementById("modal-vincular-manual");
        if (!item || !modal) return;
        const esVes = item.moneda_pago === "VES";
        // saldo_pago ya viene en USD (equivalente BCV) desde el backend;
        // reconvertir a la moneda original para reusar selectPayment() tal
        // cual, que trabaja con el monto en moneda original + recalcula
        // los equivalentes en vivo.
        const bcv = item.tasa_bcv || 36.5;
        const binance = item.tasa_binance || bcv;
        const montoOriginalMoneda = esVes ? item.saldo_pago * bcv : item.saldo_pago;
        const payment = {
            pago_id: item.pago_id,
            cliente_id: item.cliente_id,
            cliente_nombre: item.cliente_nombre,
            moneda: item.moneda_pago,
            monto: montoOriginalMoneda,
            fecha: item.pago_fecha,
            equiv_usd_bcv: item.saldo_pago,
            equiv_usd_binance: esVes ? montoOriginalMoneda / binance : item.saldo_pago,
        };
        modal.style.display = "flex";
        selectPayment(payment, null);
    };

    window.cerrarModalVincularManual = function() {
        const modal = document.getElementById("modal-vincular-manual");
        if (modal) modal.style.display = "none";
    };

    // Handle payment selection (desde el modal de vinculación manual)
    async function selectPayment(payment, element) {
        if (element) {
            document.querySelectorAll(".payment-item").forEach(item => item.classList.remove("active"));
            element.classList.add("active");
        }

        selectedPayment = payment;
        
        formPagoId.value = payment.pago_id;
        formClienteNombre.value = payment.cliente_nombre;
        formClienteId.value = payment.cliente_id;
        formPagoMoneda.textContent = payment.moneda;
        formPagoDisponible.value = payment.monto.toFixed(2);
        
        formSoSelect.innerHTML = '<option value="">Cargando órdenes del cliente...</option>';
        formSoSelect.disabled = true;
        formMontoAplicar.value = "";
        formMontoAplicar.disabled = true;
        btnSubmit.disabled = true;

        // Reset and show/hide VES converter elements
        if (payment.moneda === "VES") {
            groupFechaHoraPago.style.display = "block";
            groupTasasReferencia.style.display = "block";
            
            // Prefill date and hour from payment
            let pDate = new Date().toISOString().split("T")[0];
            let pHour = "12:00";
            if (payment.fecha) {
                const parts = payment.fecha.split("T");
                if (parts[0]) pDate = parts[0];
                if (parts[1]) pHour = parts[1].substring(0, 5);
            }
            formPagoFecha.value = pDate;
            formPagoHora.value = pHour;
            
            // Fetch rates for this prefilled date/hour
            updateVESCalculatedEquivalents();
        } else {
            groupFechaHoraPago.style.display = "none";
            groupTasasReferencia.style.display = "none";
        }
        
        try {
            const res = await fetch(`/api/ordenes-pendientes/${payment.cliente_id}`);
            if (res.ok) {
                const orders = await res.json();
                if (orders.length === 0) {
                    formSoSelect.innerHTML = '<option value="">No hay órdenes pendientes para este cliente.</option>';
                    return;
                }
                
                formSoSelect.innerHTML = '<option value="">Selecciona una orden de venta...</option>';
                orders.forEach(o => {
                    const opt = document.createElement("option");
                    opt.value = o.so_id;
                    opt.textContent = `${o.so_id} - ${o.fecha} (Saldo: ${new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(o.saldo_pendiente)} / Total: ${new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(o.monto_total)})`;
                    formSoSelect.appendChild(opt);
                });
                
                formSoSelect.disabled = false;
                formMontoAplicar.disabled = false;
                
                // Bug real (27-sep-2026, pago 1187): este campo se manda tal
                // cual a /api/vincular como "monto_aplicado", que exige la
                // moneda PROPIA del pago (VES si el pago es en bolívares) --
                // acá se pre-llenaba con el equivalente en USD, no en VES.
                // payment.monto ya viene en la moneda nativa (ver
                // abrirModalVincularManual / selectPayment más arriba).
                formMontoAplicar.value = payment.monto.toFixed(2);
                formMontoAplicar.max = payment.monto * 1.5;
                btnSubmit.disabled = false;
            }
        } catch (err) {
            formSoSelect.innerHTML = '<option value="">Error al cargar órdenes.</option>';
            console.error("Error fetching client orders:", err);
        }
    }

    // Trigger update when date/hour changes on payment allocator
    if (formPagoFecha && formPagoHora) {
        formPagoFecha.addEventListener("change", updateVESCalculatedEquivalents);
        formPagoHora.addEventListener("change", updateVESCalculatedEquivalents);
    }

    async function updateVESCalculatedEquivalents() {
        if (!selectedPayment || selectedPayment.moneda !== "VES") return;
        const fecha = formPagoFecha.value;
        const hora = formPagoHora.value;
        if (!fecha || !hora) return;

        try {
            const res = await fetch(`/api/config/tasa-referencia?fecha=${fecha}&hora=${hora}`);
            if (res.ok) {
                const data = await res.json();
                const bcv = data.tasa_bcv;
                const binance = data.tasa_binance;

                lblTasaBcv.textContent = bcv.toFixed(4);
                lblTasaBinance.textContent = binance.toFixed(4);

                const amt = selectedPayment.monto;
                const eqBcv = amt / bcv;
                const eqBinance = amt / binance;

                const fmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);
                lblEqBcv.textContent = fmt(eqBcv);
                lblEqBinance.textContent = fmt(eqBinance);

                // El monto a aplicar va en la moneda NATIVA del pago (VES
                // acá), no en su equivalente USD -- mismo bug que el de
                // arriba (selectPayment/fetch de órdenes).
                formMontoAplicar.value = amt.toFixed(2);
                formMontoAplicar.max = amt * 1.5;
            }
        } catch (err) {
            console.error("Error fetching reference rates:", err);
        }
    }

    // Submit Vinculacion
    vinculacionForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        
        if (!selectedPayment) return;
        
        const payload = {
            pago_id: formPagoId.value,
            so_id: formSoSelect.value,
            monto_aplicado: parseFloat(formMontoAplicar.value)
        };
        
        btnSubmit.disabled = true;
        btnSubmit.textContent = "Procesando...";
        
        try {
            const res = await fetch("/api/vincular", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            
            if (res.ok) {
                alert("✅ Cobro asignado y vinculado con éxito. El motor recalculando balances en segundo plano.");
                vinculacionForm.reset();
                formSoSelect.innerHTML = '<option value="">Selecciona una orden...</option>';
                formSoSelect.disabled = true;
                formMontoAplicar.disabled = true;
                btnSubmit.disabled = true;
                btnSubmit.textContent = "Asignar Cobro";
                selectedPayment = null;

                groupFechaHoraPago.style.display = "none";
                groupTasasReferencia.style.display = "none";
                window.cerrarModalVincularManual();

                loadKPIs();
                if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
                loadBandeja();
            } else {
                const errData = await res.json();
                alert(`❌ Error al vincular: ${errData.detail || "Error desconocido"}`);
                btnSubmit.disabled = false;
                btnSubmit.textContent = "Asignar Cobro";
            }
        } catch (err) {
            alert("❌ Error de red al vincular el cobro.");
            btnSubmit.disabled = false;
            btnSubmit.textContent = "Asignar Cobro";
            console.error(err);
        }
    });

    // Fase 3: aprobación de descuento de sistema (Bandeja 1) -- SOLO ajusta
    // saldos internos de CxC, NUNCA factura ni escribe nada en Odoo.
    // El "Aprobar Descuento" de la Bandeja 1 se retiró en el rediseño de
    // septiembre 2026 (decisión del usuario): la aprobación pasa a ser el
    // acto de facturar en Odoo, y ahí la orden desaparece de la bandeja.
    // El endpoint /api/facturacion/aprobar-descuento-sistema sigue vivo y
    // los descuentos ya aprobados se siguen restando de lo pendiente por
    // aplicar -- solo dejó de haber una vía para crear nuevos desde acá.


    // Cuentas por Cobrar agrupadas por cliente (estilo "Aged Receivable" de
    // Odoo) -- fila resumen por cliente, expandible a documentos. Incluye la
    // grilla de priorización de cobro por color (antigüedad x monto) y los
    // filtros/orden/buscador de la tabla, agosto 2026.
    let fullClientesCxc = [];

    // Clasifica por RANKING relativo entre los clientes con saldo pendiente
    // (no por límites de monto fijos, que quedan obsoletos apenas cambia el
    // tamaño de la cartera) -- el 25% con la combinación más urgente de
    // antigüedad + monto es "Crítico", el siguiente 25% "Alto", etc. Un
    // cliente puede pasar de Crítico a Alto simplemente porque apareció
    // otro cliente peor, no porque su propia deuda cambió.
    function _clasificarPorRanking(conSaldo) {
        const n = conSaldo.length;
        const porAntiguedad = [...conSaldo].sort((a, b) => (b.dias_vencido_max || 0) - (a.dias_vencido_max || 0));
        const porMonto = [...conSaldo].sort((a, b) => (b.saldo_priorizacion || 0) - (a.saldo_priorizacion || 0));
        const rankAntiguedad = new Map();
        porAntiguedad.forEach((c, i) => rankAntiguedad.set(c.cliente_id, i));
        const rankMonto = new Map();
        porMonto.forEach((c, i) => rankMonto.set(c.cliente_id, i));

        const clasePorCliente = new Map();
        conSaldo.forEach(c => {
            // Promedio de percentiles (0 = más urgente, 1 = menos urgente)
            const pctAnt = n > 1 ? rankAntiguedad.get(c.cliente_id) / (n - 1) : 0;
            const pctMonto = n > 1 ? rankMonto.get(c.cliente_id) / (n - 1) : 0;
            const urgencia = (pctAnt + pctMonto) / 2;

            // "orden": posición del grupo de color (0 = más urgente/arriba),
            // usada para ordenar las tarjetas por color antes que por monto.
            let clase, label, orden;
            if (urgencia < 0.25) { clase = "prioridad-critico"; label = "🔴 Crítico"; orden = 0; }
            else if (urgencia < 0.50) { clase = "prioridad-alto"; label = "🟠 Alto"; orden = 1; }
            else if (urgencia < 0.75) { clase = "prioridad-medio"; label = "🟡 Medio"; orden = 2; }
            else { clase = "prioridad-bajo"; label = "🟢 Bajo"; orden = 3; }
            clasePorCliente.set(c.cliente_id, { clase, label, orden });
        });
        return clasePorCliente;
    }

    // Tamaño de la tarjeta proporcional al monto (área ~ monto, vía raíz
    // cuadrada -- si fuera lineal, un cliente con 10x más deuda tendría un
    // cuadro 10x más ancho Y 10x más alto, dominando toda la grilla).
    // PRIORIDAD_GRID_UNIT_PX debe calzar con "minmax(...)"/"grid-auto-rows"
    // de ``.prioridad-grid`` en styles.css -- es la celda base de la que
    // cada tarjeta ocupa N columnas x M filas (``grid-column``/``grid-row:
    // span``), para que auto-flow: dense pueda reempacar sin dejar huecos.
    const PRIORIDAD_GRID_UNIT_PX = 65;
    const PRIORIDAD_CARD_MIN_PX = 130;
    const PRIORIDAD_CARD_MAX_PX = 260;

    function _tamanoCardPrioridad(monto, maxMonto) {
        if (!maxMonto || maxMonto <= 0) return PRIORIDAD_CARD_MIN_PX;
        const ratio = Math.sqrt(Math.max(0, monto) / maxMonto);
        return Math.round(PRIORIDAD_CARD_MIN_PX + ratio * (PRIORIDAD_CARD_MAX_PX - PRIORIDAD_CARD_MIN_PX));
    }

    function _ordenarPorColorYMonto(lista, clasePorCliente) {
        return [...lista].sort((a, b) => {
            const ordenA = clasePorCliente.get(a.cliente_id)?.orden ?? 9;
            const ordenB = clasePorCliente.get(b.cliente_id)?.orden ?? 9;
            if (ordenA !== ordenB) return ordenA - ordenB;
            return (b.saldo_priorizacion || 0) - (a.saldo_priorizacion || 0);
        });
    }

    function _crearCardPrioridad(c, clasePorCliente, maxMonto, fmt) {
        const { clase, label } = clasePorCliente.get(c.cliente_id) || { clase: "prioridad-bajo", label: "" };
        const px = _tamanoCardPrioridad(c.saldo_priorizacion || 0, maxMonto);
        const card = document.createElement("div");
        card.className = `prioridad-card ${clase}`;
        // Spans de grid (no ancho/alto en px) -- ver comentario de
        // PRIORIDAD_GRID_UNIT_PX: así auto-flow: dense puede reempacar
        // tarjetas chicas en los huecos que dejan las grandes.
        const colSpan = Math.max(1, Math.round(px / PRIORIDAD_GRID_UNIT_PX));
        const rowSpan = Math.max(1, Math.round((px * 0.72) / PRIORIDAD_GRID_UNIT_PX));
        card.style.gridColumn = `span ${colSpan}`;
        card.style.gridRow = `span ${rowSpan}`;
        // Tipografía también escala un poco con el tamaño, para que las
        // tarjetas chicas no queden con texto más grande que la propia tarjeta.
        const scale = (0.8 + 0.4 * (px - PRIORIDAD_CARD_MIN_PX) / (PRIORIDAD_CARD_MAX_PX - PRIORIDAD_CARD_MIN_PX)).toFixed(2);
        card.style.fontSize = `${scale}rem`;
        card.innerHTML = `
            <div class="prioridad-cliente" title="${c.cliente_nombre || c.cliente_id}">${c.cliente_nombre || c.cliente_id}</div>
            <!-- Acá iban dos líneas más: "Cobrable X · facturado Y (NC
                 pendiente Z)" y "A favor $N (por aplicar)". Las quitó el
                 usuario (septiembre 2026): "el saldo a favor ya lo muestra
                 el saldo neto, y lo cobrable vs facturado eso es para uso
                 de facturación, para el vendedor es ruido".
                 Tenía razón en las dos. Esta tarjeta la usa el vendedor
                 para decidir a quién llamar, y ahí lo único que importa es
                 cuánto debe: el saldo a favor ya está descontado en los
                 montos de abajo, y la brecha entre cobrable y facturado es
                 un trámite de administración que él no puede resolver.
                 Los dos datos siguen estando, cada uno donde le sirve a
                 quien lo necesita: la NC pendiente en la Bandeja 2 de
                 Facturación, y el saldo a favor en el Reporte por Cliente. -->
            <div class="prioridad-saldos">
                <div title="Saldo contra la Venta Real de la orden en Odoo">
                    <span class="prioridad-saldo-label">Orden</span>
                    <span class="prioridad-saldo-monto">${fmt((c.saldos || {}).venta_real || 0)}</span>
                </div>
                <div title="Saldo contra el Teórico Neto de la Lista USD">
                    <span class="prioridad-saldo-label">Teórico USD</span>
                    <span class="prioridad-saldo-monto">${fmt((c.saldos || {}).teorico_usd || 0)}</span>
                </div>
            </div>
            <div class="prioridad-meta">${label} · ${c.dias_vencido_max || 0} días vencido · ${c.vendedor || 'Sin Vendedor'}</div>
        `;
        card.addEventListener("click", () => {
            document.querySelectorAll(".prioridad-card.selected").forEach(el => el.classList.remove("selected"));
            const searchEl = document.getElementById("reporte-cliente-search");
            if (searchEl) {
                const already = searchEl.value === (c.cliente_nombre || "");
                searchEl.value = already ? "" : (c.cliente_nombre || "");
                if (!already) card.classList.add("selected");
                applyReporteClienteFilters();
            }
            document.getElementById("reporte-cxc-cliente-table-body")?.scrollIntoView({ behavior: "smooth", block: "center" });
        });
        return card;
    }

    let fullPrioridadClientes = [];

    function renderPrioridadGrid(clientes) {
        fullPrioridadClientes = clientes;
        const grid = document.getElementById("reporte-prioridad-grid");
        if (!grid) return;

        const antiguedadVal = document.getElementById("reporte-prioridad-antiguedad-filter")?.value || "*";
        const vendedorVal = document.getElementById("reporte-prioridad-vendedor-filter")?.value || "*";
        const agruparVal = document.getElementById("reporte-prioridad-agrupar")?.value || "ninguno";

        // Poblar dropdown de vendedores (una sola vez por carga de datos)
        const vendedorSelect = document.getElementById("reporte-prioridad-vendedor-filter");
        if (vendedorSelect && !vendedorSelect.dataset.populated) {
            const vendedores = [...new Set(clientes.map(c => c.vendedor).filter(Boolean))].sort();
            vendedores.forEach(v => {
                const opt = document.createElement("option");
                opt.value = v;
                opt.textContent = v;
                vendedorSelect.appendChild(opt);
            });
            vendedorSelect.dataset.populated = "true";
        }

        let conSaldo = clientes.filter(c => (c.saldo_priorizacion || 0) > 0.05);

        if (vendedorVal !== "*") {
            conSaldo = conSaldo.filter(c => c.vendedor === vendedorVal);
        }
        if (antiguedadVal !== "*") {
            conSaldo = conSaldo.filter(c => {
                const dv = c.dias_vencido_max || 0;
                if (antiguedadVal === "vencido_total") return dv > 0;
                if (antiguedadVal === "vigentes") return dv <= 0;
                if (antiguedadVal === "1_30") return dv >= 1 && dv <= 30;
                if (antiguedadVal === "31_60") return dv >= 31 && dv <= 60;
                if (antiguedadVal === "61_90") return dv >= 61 && dv <= 90;
                if (antiguedadVal === "mas_90") return dv > 90;
                return true;
            });
        }

        if (conSaldo.length === 0) {
            grid.innerHTML = '<div class="table-empty">No hay clientes con saldo pendiente que coincidan con los filtros.</div>';
            return;
        }

        const fmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v || 0);
        const clasePorCliente = _clasificarPorRanking(conSaldo);
        const maxMonto = Math.max(...conSaldo.map(c => c.saldo_priorizacion || 0));
        grid.innerHTML = "";

        if (agruparVal === "ninguno") {
            // Prioritarios arriba: ordenado por color (grupo de urgencia)
            // primero, y dentro de cada color por monto de mayor a menor.
            const ordenados = _ordenarPorColorYMonto(conSaldo, clasePorCliente);
            ordenados.forEach(c => grid.appendChild(_crearCardPrioridad(c, clasePorCliente, maxMonto, fmt)));
            return;
        }

        // Agrupado por Vendedor o por Antigüedad: un bloque por grupo, cada
        // uno ordenado igual (color, luego monto) puertas adentro.
        const grupos = new Map();
        const grupoKey = (c) => {
            if (agruparVal === "vendedor") return c.vendedor || "Sin Vendedor";
            const dv = c.dias_vencido_max || 0;
            if (dv <= 0) return "Vigentes";
            if (dv <= 30) return "Vencidas 1-30 días";
            if (dv <= 60) return "Vencidas 31-60 días";
            if (dv <= 90) return "Vencidas 61-90 días";
            return "Vencidas +90 días";
        };
        conSaldo.forEach(c => {
            const key = grupoKey(c);
            if (!grupos.has(key)) grupos.set(key, []);
            grupos.get(key).push(c);
        });
        // Orden de los grupos: por la suma de saldo del grupo, mayor a menor.
        const gruposOrdenados = [...grupos.entries()].sort(
            (a, b) => b[1].reduce((s, c) => s + (c.saldo_priorizacion || 0), 0)
                - a[1].reduce((s, c) => s + (c.saldo_priorizacion || 0), 0)
        );
        gruposOrdenados.forEach(([key, items]) => {
            const groupDiv = document.createElement("div");
            groupDiv.className = "prioridad-group";
            const totalGrupo = items.reduce((s, c) => s + (c.saldo_priorizacion || 0), 0);
            const header = document.createElement("div");
            header.className = "prioridad-group-header";
            header.innerHTML = `<span>${key}</span><span class="prioridad-group-count">${items.length} cliente${items.length !== 1 ? 's' : ''} · ${fmt(totalGrupo)}</span>`;
            groupDiv.appendChild(header);
            const cardsWrap = document.createElement("div");
            cardsWrap.className = "prioridad-grid";
            cardsWrap.style.marginBottom = "0";
            const ordenados = _ordenarPorColorYMonto(items, clasePorCliente);
            ordenados.forEach(c => cardsWrap.appendChild(_crearCardPrioridad(c, clasePorCliente, maxMonto, fmt)));
            groupDiv.appendChild(cardsWrap);
            grid.appendChild(groupDiv);
        });
    }

    function renderReporteClienteTable(clientes) {
        const tbody = document.getElementById("reporte-cxc-cliente-table-body");
        if (!tbody) return;
        const fmt = (v) => v == null ? "-" : new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);
        const colorFmt = (v) => v == null ? "-" : `<span style="color:${v >= 0 ? '#dc2626' : '#059669'}"><strong>${fmt(v)}</strong></span>`;
        // Monto original / saldo pendiente en la misma celda (pedido
        // explícito del usuario) -- solo disponible para documentos
        // "orden" (montos_originales); los pagos huérfanos no tienen
        // un "original" propio distinto de su saldo.
        const cellFmt = (original, saldo) => {
            if (original == null) return colorFmt(saldo);
            return `${fmt(original)}<br><span style="font-size:0.85em">${colorFmt(saldo)}</span>`;
        };

        if (clientes.length === 0) {
            tbody.innerHTML = '<tr><td colspan="8" class="table-empty">No hay saldos pendientes que coincidan con los filtros.</td></tr>';
            return;
        }

        tbody.innerHTML = "";
        clientes.forEach((c, idx) => {
            const rowId = `cxc-cliente-detalle-${idx}`;
            const row = document.createElement("tr");
            row.style.cursor = "pointer";
            row.innerHTML = `
                <td><span id="${rowId}-toggle">▶</span></td>
                <td><strong>${c.cliente_nombre || c.cliente_id}</strong></td>
                <td><small>${c.vendedor || 'Sin Vendedor'}</small></td>
                <td>${c.dias_vencido_max || 0}</td>
                <td>${colorFmt(c.saldos.teorico_bs)}</td>
                <td>${colorFmt(c.saldos.teorico_usd)}</td>
                <td>${colorFmt(c.saldos.venta_real)}</td>
                <td>${colorFmt(c.saldos.factura_real)}</td>
            `;
            row.addEventListener("click", () => {
                const existing = document.getElementById(rowId);
                const toggle = document.getElementById(`${rowId}-toggle`);
                if (existing) {
                    existing.remove();
                    if (toggle) toggle.textContent = "▶";
                    return;
                }
                if (toggle) toggle.textContent = "▼";
                const detailRow = document.createElement("tr");
                detailRow.id = rowId;
                const docsHtml = (c.documentos || []).map(d => {
                    const orig = d.montos_originales || {};
                    const ref = d.tipo === 'orden'
                        ? (d.factura_numero ? `${d.so_id} / ${d.factura_numero}` : d.so_id)
                        : d.tipo === 'factura_sin_orden'
                            ? `Factura ${d.factura_numero} (sin orden)`
                            : (d.numero_pago_odoo || d.pago_id);
                    return `
                    <tr>
                        <td>${ref}</td>
                        <td>${d.descripcion || (d.tipo === 'pago_huerfano' ? 'Pago sin aplicar' : '')}</td>
                        <td>${d.fecha || ''}</td>
                        <td>${d.dias_vencido || 0}</td>
                        <td>${cellFmt(orig.teorico_bs, d.saldos.teorico_bs)}</td>
                        <td>${cellFmt(orig.teorico_usd, d.saldos.teorico_usd)}</td>
                        <td>${cellFmt(orig.venta_real, d.saldos.venta_real)}</td>
                        <td>${cellFmt(orig.factura_real, d.saldos.factura_real)}</td>
                    </tr>
                    `;
                }).join("");
                const totalRow = `
                    <tr style="border-top:2px solid #cbd5e1;font-weight:600">
                        <td colspan="4">Total (saldo neto)</td>
                        <td>${colorFmt(c.saldos.teorico_bs)}</td>
                        <td>${colorFmt(c.saldos.teorico_usd)}</td>
                        <td>${colorFmt(c.saldos.venta_real)}</td>
                        <td>${colorFmt(c.saldos.factura_real)}</td>
                    </tr>
                `;
                detailRow.innerHTML = `
                    <td colspan="8" style="background:#f8fafc;padding:0.75rem 1.5rem">
                        <table class="cxc-table" style="margin:0">
                            <thead>
                                <tr>
                                    <th>Referencia (Orden / Factura)</th>
                                    <th>Descripción</th>
                                    <th>Fecha</th>
                                    <th>Días Vencido</th>
                                    <th>Teórico Lista BS ($)</th>
                                    <th>Teórico Lista USD ($)</th>
                                    <th>Venta Real ($)</th>
                                    <th>Factura Neta Real ($)</th>
                                </tr>
                            </thead>
                            <tbody>${docsHtml || '<tr><td colspan="8" class="table-empty">Sin documentos.</td></tr>'}${docsHtml ? totalRow : ''}</tbody>
                        </table>
                    </td>
                `;
                row.after(detailRow);
            });
            tbody.appendChild(row);
        });
    }

    function applyReporteClienteFilters() {
        const antiguedadVal = document.getElementById("reporte-cliente-antiguedad-filter")?.value || "*";
        const vendedorVal = document.getElementById("reporte-cliente-vendedor-filter")?.value || "*";
        const sortVal = document.getElementById("reporte-cliente-sort")?.value || "saldo_desc";
        const searchVal = (document.getElementById("reporte-cliente-search")?.value || "").toLowerCase().trim();

        let filtered = fullClientesCxc.filter(c => {
            const dv = c.dias_vencido_max || 0;
            const matchVendedor = (vendedorVal === "*") || (c.vendedor === vendedorVal);

            let matchAntiguedad = true;
            if (antiguedadVal === "vencido_total") matchAntiguedad = (dv > 0);
            else if (antiguedadVal === "vigentes") matchAntiguedad = (dv <= 0);
            else if (antiguedadVal === "1_30") matchAntiguedad = (dv >= 1 && dv <= 30);
            else if (antiguedadVal === "31_60") matchAntiguedad = (dv >= 31 && dv <= 60);
            else if (antiguedadVal === "61_90") matchAntiguedad = (dv >= 61 && dv <= 90);
            else if (antiguedadVal === "mas_90") matchAntiguedad = (dv > 90);

            const matchSearch = !searchVal ||
                (c.cliente_nombre && c.cliente_nombre.toLowerCase().includes(searchVal)) ||
                (c.vendedor && c.vendedor.toLowerCase().includes(searchVal));

            return matchVendedor && matchAntiguedad && matchSearch;
        });

        filtered.sort((a, b) => {
            switch (sortVal) {
                case "saldo_asc": return (a.saldo_priorizacion || 0) - (b.saldo_priorizacion || 0);
                case "antiguedad_desc": return (b.dias_vencido_max || 0) - (a.dias_vencido_max || 0);
                case "antiguedad_asc": return (a.dias_vencido_max || 0) - (b.dias_vencido_max || 0);
                case "cliente_asc": return (a.cliente_nombre || "").localeCompare(b.cliente_nombre || "");
                case "vendedor_asc": return (a.vendedor || "").localeCompare(b.vendedor || "");
                case "saldo_desc":
                default: return (b.saldo_priorizacion || 0) - (a.saldo_priorizacion || 0);
            }
        });

        renderReporteClienteTable(filtered);
    }
    window.applyReporteClienteFilters = applyReporteClienteFilters;

    // Excel de Cuentas por Cobrar: el servidor aplica los mismos filtros y
    // orden que applyReporteClienteFilters, así el archivo coincide con la tabla.
    // Se baja con fetch (no window.location) para poder mostrar "Generando..."
    // durante los ~5 s que tarda el servidor y avisar si falla.
    async function _descargarExcel(url, btn, nombrePorDefecto) {
        const textoOriginal = btn ? btn.textContent : "";
        if (btn) { btn.disabled = true; btn.textContent = "⏳ Generando Excel..."; }
        try {
            const res = await fetch(url, { cache: "no-store" });
            if (!res.ok) throw new Error("HTTP " + res.status);
            const blob = await res.blob();
            const cd = res.headers.get("content-disposition") || "";
            const m = cd.match(/filename="?([^";]+)"?/);
            const nombre = m ? m[1] : `${nombrePorDefecto}_${new Date().toISOString().slice(0, 10)}.xlsx`;
            const objUrl = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = objUrl;
            a.download = nombre;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
        } catch (err) {
            console.error("Error descargando el Excel:", err);
            alert("No se pudo generar el Excel (" + err.message + "). Intenta de nuevo.");
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = textoOriginal; }
        }
    }

    function descargarReporteCxcExcel(btn) {
        const params = new URLSearchParams();
        const antiguedadVal = document.getElementById("reporte-cliente-antiguedad-filter")?.value || "*";
        const vendedorVal = document.getElementById("reporte-cliente-vendedor-filter")?.value || "*";
        const sortVal = document.getElementById("reporte-cliente-sort")?.value || "saldo_desc";
        const searchVal = (document.getElementById("reporte-cliente-search")?.value || "").trim();
        if (antiguedadVal !== "*") params.set("antiguedad", antiguedadVal);
        if (vendedorVal !== "*") params.set("vendedor", vendedorVal);
        if (sortVal !== "saldo_desc") params.set("sort", sortVal);
        if (searchVal) params.set("search", searchVal);
        return _descargarExcel("/api/reporte-cxc-cliente/excel?" + params.toString(), btn, "cuentas_por_cobrar");
    }
    window.descargarReporteCxcExcel = descargarReporteCxcExcel;

    // ── Reporte de Saldos: sub-pestañas Por Cliente / Por Vendedor ────────
    let fullVendedoresCxc = null;  // null = todavía no cargado

    window.switchReporteSubtab = function(name) {
        document.querySelectorAll(".subtab-btn[data-rep-subtab]").forEach(btn => {
            btn.classList.toggle("active", btn.dataset.repSubtab === name);
        });
        document.querySelectorAll(".subtab-panel[data-rep-subtab-panel]").forEach(panel => {
            panel.style.display = (panel.dataset.repSubtabPanel === name) ? "block" : "none";
        });
        // Se carga al abrir la pestaña: el cálculo tarda unos segundos y la
        // mayoría de las visitas solo miran la vista por cliente.
        if (name === "vendedor" && fullVendedoresCxc === null) loadReporteCxcVendedor();
    };

    const _TRAMOS = ["vigente", "1_30", "31_60", "61_90", "mas_90"];

    function _celdasMontoVendedor(acc, colorFmt) {
        const a = acc.antiguedad || {};
        const s = acc.saldos || {};
        return _TRAMOS.map(k => `<td>${colorFmt(a[k])}</td>`).join("") +
            `<td>${colorFmt(acc.pagos_sin_aplicar)}</td>` +
            `<td>${colorFmt(s.venta_real)}</td>` +
            `<td>${colorFmt(s.teorico_usd)}</td>` +
            `<td>${colorFmt(s.teorico_bs)}</td>` +
            `<td>${colorFmt(s.factura_real)}</td>`;
    }

    function renderReporteVendedorTable(vendedores) {
        const tbody = document.getElementById("reporte-cxc-vendedor-table-body");
        if (!tbody) return;
        const fmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v || 0);
        const colorFmt = (v) => {
            if (v == null) return "-";
            if (Math.abs(v) < 0.005) return '<span style="color:#94a3b8">$0.00</span>';
            return `<span style="color:${v > 0 ? '#dc2626' : '#059669'}"><strong>${fmt(v)}</strong></span>`;
        };
        const esc = (t) => String(t ?? "").replace(/[&<>"]/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]));

        if (!vendedores.length) {
            tbody.innerHTML = '<tr><td colspan="14" class="table-empty">No hay vendedores que coincidan con la búsqueda.</td></tr>';
            return;
        }
        tbody.innerHTML = "";
        vendedores.forEach((v, idx) => {
            const row = document.createElement("tr");
            row.style.cursor = "pointer";
            const toggleId = `cxc-vend-toggle-${idx}`;
            row.innerHTML = `
                <td><span id="${toggleId}">▶</span></td>
                <td><strong>${esc(v.vendedor)}</strong></td>
                <td>${v.n_clientes}</td>
                <td>${v.dias_vencido_max || 0}</td>
                ${_celdasMontoVendedor(v, colorFmt)}
            `;
            const filasClientes = [];
            row.addEventListener("click", () => {
                const toggle = document.getElementById(toggleId);
                if (filasClientes.length) {
                    filasClientes.splice(0).forEach(r => r.remove());
                    if (toggle) toggle.textContent = "▶";
                    return;
                }
                if (toggle) toggle.textContent = "▼";
                let ultimo = row;
                (v.clientes || []).forEach(c => {
                    const tr = document.createElement("tr");
                    tr.style.background = "#f8fafc";
                    tr.style.fontSize = "0.9em";
                    tr.innerHTML = `
                        <td></td>
                        <td style="padding-left:1.5rem">${esc(c.cliente_nombre)}</td>
                        <td><small>${c.n_ordenes} doc.</small></td>
                        <td>${c.dias_vencido_max || 0}</td>
                        ${_celdasMontoVendedor(c, colorFmt)}
                    `;
                    ultimo.after(tr);
                    ultimo = tr;
                    filasClientes.push(tr);
                });
            });
            tbody.appendChild(row);
        });

        // Fila de totales de lo que se está viendo.
        const t = { antiguedad: {}, saldos: {}, pagos_sin_aplicar: 0 };
        _TRAMOS.forEach(k => { t.antiguedad[k] = vendedores.reduce((s, v) => s + (v.antiguedad[k] || 0), 0); });
        ["venta_real", "teorico_usd", "teorico_bs", "factura_real"].forEach(k => {
            t.saldos[k] = vendedores.reduce((s, v) => s + (v.saldos[k] || 0), 0);
        });
        t.pagos_sin_aplicar = vendedores.reduce((s, v) => s + (v.pagos_sin_aplicar || 0), 0);
        const totalRow = document.createElement("tr");
        totalRow.style.borderTop = "2px solid #cbd5e1";
        totalRow.style.fontWeight = "600";
        totalRow.innerHTML = `
            <td></td>
            <td>TOTAL (${vendedores.length} vendedor${vendedores.length !== 1 ? 'es' : ''})</td>
            <td>${vendedores.reduce((s, v) => s + v.n_clientes, 0)}</td>
            <td></td>
            ${_celdasMontoVendedor(t, colorFmt)}
        `;
        tbody.appendChild(totalRow);
    }

    function applyReporteVendedorFilters() {
        if (!fullVendedoresCxc) return;
        const sortVal = document.getElementById("reporte-vendedor-sort")?.value || "saldo_desc";
        const searchVal = (document.getElementById("reporte-vendedor-search")?.value || "").toLowerCase().trim();
        const vencido = (v) => _TRAMOS.filter(k => k !== "vigente").reduce((s, k) => s + (v.antiguedad[k] || 0), 0);
        const filtered = fullVendedoresCxc
            .filter(v => !searchVal || (v.vendedor || "").toLowerCase().includes(searchVal))
            .sort((a, b) => {
                switch (sortVal) {
                    case "saldo_asc": return (a.saldo_priorizacion || 0) - (b.saldo_priorizacion || 0);
                    case "vencido_desc": return vencido(b) - vencido(a);
                    case "vendedor_asc": return (a.vendedor || "").localeCompare(b.vendedor || "");
                    default: return (b.saldo_priorizacion || 0) - (a.saldo_priorizacion || 0);
                }
            });
        renderReporteVendedorTable(filtered);
    }

    async function loadReporteCxcVendedor() {
        const tbody = document.getElementById("reporte-cxc-vendedor-table-body");
        if (!tbody) return;
        tbody.innerHTML = '<tr><td colspan="14" class="table-empty">Cargando cuentas por cobrar por vendedor...</td></tr>';
        try {
            const res = await fetch("/api/reporte-cxc-vendedor", { cache: "no-store" });
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            fullVendedoresCxc = data.vendedores || [];
            const sortEl = document.getElementById("reporte-vendedor-sort");
            if (sortEl && !sortEl.dataset.listenerAttached) {
                sortEl.addEventListener("change", applyReporteVendedorFilters);
                sortEl.dataset.listenerAttached = "true";
            }
            const searchEl = document.getElementById("reporte-vendedor-search");
            if (searchEl && !searchEl.dataset.listenerAttached) {
                searchEl.addEventListener("input", applyReporteVendedorFilters);
                searchEl.dataset.listenerAttached = "true";
            }
            applyReporteVendedorFilters();
        } catch (err) {
            console.error("Error loading reporte-cxc-vendedor:", err);
            tbody.innerHTML = '<tr><td colspan="14" class="table-empty">Error al cargar cuentas por cobrar por vendedor.</td></tr>';
        }
    }
    window.loadReporteCxcVendedor = loadReporteCxcVendedor;

    function descargarReporteVendedorExcel(btn) {
        const params = new URLSearchParams();
        const sortVal = document.getElementById("reporte-vendedor-sort")?.value || "saldo_desc";
        const searchVal = (document.getElementById("reporte-vendedor-search")?.value || "").trim();
        if (sortVal !== "saldo_desc") params.set("sort", sortVal);
        if (searchVal) params.set("search", searchVal);
        return _descargarExcel("/api/reporte-cxc-vendedor/excel?" + params.toString(), btn, "cuentas_por_cobrar_por_vendedor");
    }
    window.descargarReporteVendedorExcel = descargarReporteVendedorExcel;

    async function loadReporteCxcCliente() {
        const tbody = document.getElementById("reporte-cxc-cliente-table-body");
        if (!tbody) return;
        tbody.innerHTML = '<tr><td colspan="8" class="table-empty">Cargando cuentas por cobrar por cliente...</td></tr>';
        try {
            const res = await fetch("/api/reporte-cxc-cliente");
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            fullClientesCxc = data.clientes || [];

            ["reporte-prioridad-antiguedad-filter", "reporte-prioridad-vendedor-filter", "reporte-prioridad-agrupar"].forEach(id => {
                const el = document.getElementById(id);
                if (el && !el.dataset.listenerAttached) {
                    el.addEventListener("change", () => renderPrioridadGrid(fullPrioridadClientes));
                    el.dataset.listenerAttached = "true";
                }
            });
            renderPrioridadGrid(fullClientesCxc);

            const vendedorSelect = document.getElementById("reporte-cliente-vendedor-filter");
            if (vendedorSelect) {
                const currentVal = vendedorSelect.value || "*";
                const vendedores = [...new Set(fullClientesCxc.map(c => c.vendedor).filter(Boolean))].sort();
                vendedorSelect.innerHTML = '<option value="*">Todos los Vendedores</option>';
                vendedores.forEach(v => {
                    const opt = document.createElement("option");
                    opt.value = v;
                    opt.textContent = v;
                    vendedorSelect.appendChild(opt);
                });
                vendedorSelect.value = currentVal;
                if (!vendedorSelect.dataset.listenerAttached) {
                    vendedorSelect.addEventListener("change", applyReporteClienteFilters);
                    vendedorSelect.dataset.listenerAttached = "true";
                }
            }

            ["reporte-cliente-antiguedad-filter", "reporte-cliente-sort"].forEach(id => {
                const el = document.getElementById(id);
                if (el && !el.dataset.listenerAttached) {
                    el.addEventListener("change", applyReporteClienteFilters);
                    el.dataset.listenerAttached = "true";
                }
            });
            const searchEl = document.getElementById("reporte-cliente-search");
            if (searchEl && !searchEl.dataset.listenerAttached) {
                searchEl.addEventListener("input", applyReporteClienteFilters);
                searchEl.dataset.listenerAttached = "true";
            }

            applyReporteClienteFilters();
        } catch (err) {
            console.error("Error loading reporte-cxc-cliente:", err);
            tbody.innerHTML = '<tr><td colspan="8" class="table-empty">Error al cargar cuentas por cobrar por cliente.</td></tr>';
        }
    }
    window.loadReporteCxcCliente = loadReporteCxcCliente;

    // Fetch and render the 3 Dashboard Approval Trays
    async function loadBandeja() {
        try {
            if (bandeja1TableBody) bandeja1TableBody.innerHTML = '<tr><td colspan="9" class="table-empty">Cargando órdenes pendientes por facturar...</td></tr>';
            if (bandeja2TableBody) bandeja2TableBody.innerHTML = '<tr><td colspan="9" class="table-empty">Cargando órdenes pendientes por nota de crédito...</td></tr>';
            if (bandeja3TableBody) bandeja3TableBody.innerHTML = '<tr><td colspan="7" class="table-empty">Cargando facturas pendientes por IVA...</td></tr>';
            if (bandejaEnProcesoDePagoTableBody) bandejaEnProcesoDePagoTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando órdenes en proceso de pago...</td></tr>';

            const res = await fetch("/api/bandeja");
            if (res.ok) {
                const data = await res.json();
                const fmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);

                // Handle legacy array format or structured 3 trays dict
                const tray1 = data.ordenes_por_facturar || (Array.isArray(data) ? data.filter(x => !x.facturada) : []);
                const tray2 = data.notas_credito_pendientes || (Array.isArray(data) ? data.filter(x => x.ncs_calculadas > 0) : []);
                const tray3 = data.iva_pendiente_agentes || [];
                const trayEnProceso = data.en_proceso_de_pago || [];

                // Render Tray 1
                if (bandeja1TableBody) {
                    if (tray1.length === 0) {
                        bandeja1TableBody.innerHTML = '<tr><td colspan="9" class="table-empty">No hay órdenes pendientes por facturar.</td></tr>';
                    } else {
                        bandeja1TableBody.innerHTML = "";
                        tray1.forEach(item => {
                            const row = document.createElement("tr");
                            const isAgent = item.wh_iva_agent ? `<span class="state-badge cierre" style="background:#e0f2fe;color:#0369a1">Agente (${item.wh_iva_rate || 75}%)</span>` : '<span class="state-badge">No</span>';
                            // Sin descuento pendiente no se muestra "$0.00
                            // (0%)": ese badge parecía anunciar un
                            // descuento de cero en vez de decir que no hay
                            // nada pendiente que aprobar, y confundía
                            // contra el modal de Detalle (item 4, pedido
                            // del usuario, 23-sep -- caso real S00743: ya
                            // cubierto, nada por aplicar).
                            const sinPendiente = !(item.descuento_pendiente_por_aplicar > 0);
                            const descText = sinPendiente
                                ? '<span style="opacity:0.5">—</span>'
                                : `${fmt(item.descuento_pendiente_por_aplicar)} (${((item.descuento_pendiente_por_aplicar / (item.orden_neto_odoo || 1)) * 100).toFixed(1)}%)`;

                            // Estado: por cuál referencia salió de CxC, y si el
                            // pago está confirmado. Antes de facturar CONCILIADO
                            // es estructuralmente imposible (Odoo no puede
                            // reconciliar contra un documento que no existe), así
                            // que casi todo estará "en proceso de pago" -- que es
                            // justo lo que hay que poder distinguir.
                            const REFERENCIA_TXT = {
                                teorico_usd: "Teórico USD",
                                teorico_bs: "Teórico BS",
                                subtotal_sin_iva: "Subtotal (falta el IVA)",
                                venta_real: "Venta Real",
                                factura_real: "Factura Neta",
                                odoo: "Odoo la da por saldada",
                            };
                            const refTxt = REFERENCIA_TXT[item.referencia_pago] || "—";
                            const confirmado = item.pago_confirmado !== false;
                            // La rama del subtotal es la única que llega a
                            // esta bandeja SIN salir de CxC: el cliente pagó la
                            // mercancía y todavía debe el IVA, por retener o por
                            // pagar. Se factura igual para que nazca la
                            // obligación legal del impuesto.
                            const soloSubtotal = item.referencia_pago === "subtotal_sin_iva";
                            const estadoHtml = (soloSubtotal
                                ? `<span class="state-badge" style="background:#fef9c3;color:#854d0e">Pagada — IVA pendiente</span>`
                                : `<span class="state-badge cierre" style="background:#dcfce7;color:#166534">Pagada</span>`)
                                + `
                                <div style="font-size:0.7rem;opacity:0.85;margin-top:2px">vs ${refTxt}</div>` +
                                (confirmado
                                    ? ''
                                    : `<div style="font-size:0.68rem;color:#1d4ed8" title="${(item.cxc_routing_motivo || '').replace(/"/g, '&quot;')}">⏳ en proceso de pago</div>`);

                            // Sin teórico cumplido (salió por Venta Real, Factura
                            // Neta u Odoo) no se muestra ninguno: poner uno
                            // sugeriría que se cumplió y no es así.
                            const teoricoHtml = item.teorico_neto_referencia != null
                                ? `<strong>${fmt(item.teorico_neto_referencia)}</strong>`
                                : '<span style="opacity:0.5">—</span>';

                            row.innerHTML = `
                                <td><strong>${item.so_id}</strong></td>
                                <td>${item.cliente_nombre || item.so_id}</td>
                                <td>${isAgent}</td>
                                <td>${item.fecha || ''}</td>
                                <td>${fmt(item.orden_neto_odoo || 0)}</td>
                                <td>${estadoHtml}</td>
                                <td>${teoricoHtml}</td>
                                <td>${sinPendiente ? descText : `<strong style="color:#d97706">${descText}</strong>`}</td>
                                <td>${btnDetalleReglas(item)}</td>
                            `;
                            bandeja1TableBody.appendChild(row);
                        });
                    }
                }

                // Render Tray 2
                if (bandeja2TableBody) {
                    if (tray2.length === 0) {
                        bandeja2TableBody.innerHTML = '<tr><td colspan="9" class="table-empty">No hay órdenes pendientes por Nota de Crédito.</td></tr>';
                    } else {
                        bandeja2TableBody.innerHTML = "";
                        tray2.forEach(item => {
                            const row = document.createElement("tr");
                            // Misma lectura que la Bandeja 1: por cuál
                            // referencia salió de CxC y si el pago está
                            // confirmado.
                            const REF2 = {
                                teorico_usd: "Teórico USD",
                                teorico_bs: "Teórico BS",
                                venta_real: "Venta Real",
                                factura_real: "Factura Neta",
                                odoo: "Odoo la da por saldada",
                                subtotal_sin_iva: "Subtotal (falta el IVA)",
                            };
                            const estado2 = `<span class="state-badge cierre" style="background:#dcfce7;color:#166534">Pagada</span>
                                <div style="font-size:0.7rem;opacity:0.85;margin-top:2px">vs ${REF2[item.referencia_pago] || "—"}</div>`
                                + (item.pago_confirmado === false
                                    ? `<div style="font-size:0.68rem;color:#1d4ed8" title="${(item.cxc_routing_motivo || '').replace(/"/g, '&quot;')}">⏳ en proceso de pago</div>`
                                    : '');
                            const teorico2 = item.teorico_neto_referencia != null
                                ? `<strong>${fmt(item.teorico_neto_referencia)}</strong>`
                                : '<span style="opacity:0.5">—</span>';
                            // La N/C es gravable: se muestra el subtotal y,
                            // debajo, el total con su impuesto.
                            const nc2 = `<strong style="color:#dc2626">${fmt(item.nc_subtotal || 0)} (${(item.nc_porcentaje || 0).toFixed(1)}%)</strong>`
                                + `<div style="font-size:0.7rem;opacity:0.85">con IVA ${fmt(item.nc_con_iva || 0)}</div>`
                                + (item.venta_bajo_lista > 0.05
                                    ? `<div style="font-size:0.68rem;color:#b45309" title="Se facturó por debajo de la lista sin una regla que lo sustente">⚠ bajo lista ${fmt(item.venta_bajo_lista)}</div>`
                                    : '');
                            row.innerHTML = `
                                <td><strong>${item.so_id}</strong></td>
                                <td>${item.cliente_nombre || item.so_id}</td>
                                <td><span class="state-badge">${item.factura_id || 'Odoo'}</span></td>
                                <td>${item.fecha || ''}</td>
                                <td>${fmt(item.factura_neta_subtotal || 0)}</td>
                                <td>${estado2}</td>
                                <td>${teorico2}</td>
                                <td>${nc2}</td>
                                <td>${btnDetalleReglas(item)}</td>
                            `;
                            bandeja2TableBody.appendChild(row);
                        });
                    }
                }

                // La bandeja "Descuentos Pendientes por Aprobar" se fusionó
                // dentro de la Bandeja 2 en septiembre de 2026: con el
                // criterio del usuario son el mismo trabajo, y tenerlas
                // separadas obligaba a mirar en dos lados.
                // Render Tray 3
                if (bandeja3TableBody) {
                    if (tray3.length === 0) {
                        bandeja3TableBody.innerHTML = '<tr><td colspan="7" class="table-empty">No hay facturas pendientes por comprobante de retención IVA.</td></tr>';
                    } else {
                        bandeja3TableBody.innerHTML = "";
                        tray3.forEach(item => {
                            const row = document.createElement("tr");
                            row.innerHTML = `
                                <td><span class="state-badge">${item.factura_id}</span></td>
                                <td><strong>${item.so_id}</strong></td>
                                <td>${item.cliente_nombre}</td>
                                <td><span class="state-badge cierre" style="background:#e0f2fe;color:#0369a1">${item.wh_iva_rate || 75}%</span></td>
                                <td><strong style="color:#059669">${fmt(item.base_cobrada)}</strong></td>
                                <td><strong style="color:#2563eb">${fmt(item.retencion_iva_est)}</strong></td>
                                <td><span class="state-badge abiertas">${item.estado_comprobante || 'Pendiente'}</span></td>
                            `;
                            bandeja3TableBody.appendChild(row);
                        });
                    }
                }

                // Render Tray "En Proceso de Pago" (precedente de Odoo citado por
                // el usuario -- ya salió de CxC, falta la conciliación bancaria)
                if (bandejaEnProcesoDePagoTableBody) {
                    if (trayEnProceso.length === 0) {
                        bandejaEnProcesoDePagoTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay órdenes en proceso de pago.</td></tr>';
                    } else {
                        bandejaEnProcesoDePagoTableBody.innerHTML = "";
                        trayEnProceso.forEach(item => {
                            const row = document.createElement("tr");
                            row.innerHTML = `
                                <td><strong>${item.so_id}</strong></td>
                                <td>${item.cliente_nombre || item.so_id}</td>
                                <td>${item.fecha || ''}</td>
                                <td>${item.facturada ? 'Sí' : 'No'}</td>
                                <td>${item.lista_aplicada_label || ''}</td>
                                <td>${item.ves_neta_teorica_iva != null ? fmt(item.ves_neta_teorica_iva) : '-'}</td>
                                <td>${item.usd_neta_teorica_iva != null ? fmt(item.usd_neta_teorica_iva) : '-'}</td>
                                <td>${item.venta_neta_real != null ? fmt(item.venta_neta_real) : '-'}</td>
                                <td>${item.total_facturado_neto != null ? fmt(item.total_facturado_neto) : '-'}</td>
                                <td><span class="state-badge" style="background:#dbeafe;color:#1d4ed8" title="${item.motivo || ''}">⏳ En proceso de pago</span></td>
                            `;
                            bandejaEnProcesoDePagoTableBody.appendChild(row);
                        });
                    }
                }

                // La bandeja "Pendientes por Cerrar" se elimino en
                // septiembre de 2026: contenia a todas las demas (397 filas
                // sobre 796 ordenes vivas, cero propias) y se armaba con una
                // segunda llamada al arbol en otro endpoint, con otra
                // tolerancia.

                // Badges de conteo en las bandejas colapsables (3 y auditoría de precios)
                const badge3 = document.getElementById("bandeja3-count-badge");
                if (badge3) badge3.textContent = String(tray3.length);
                const badgeEnProceso = document.getElementById("bandeja-en-proceso-de-pago-count-badge");
                if (badgeEnProceso) badgeEnProceso.textContent = String(trayEnProceso.length);
            }
        } catch (err) {
            console.error("Error loading bandeja:", err);
            if (bandeja1TableBody) bandeja1TableBody.innerHTML = '<tr><td colspan="9" class="table-empty">Error al cargar bandeja 1.</td></tr>';
            if (bandeja2TableBody) bandeja2TableBody.innerHTML = '<tr><td colspan="8" class="table-empty">Error al cargar bandeja 2.</td></tr>';
            if (bandeja3TableBody) bandeja3TableBody.innerHTML = '<tr><td colspan="7" class="table-empty">Error al cargar bandeja 3.</td></tr>';
        }
    }

    window.guardarTasaBinance = async function(id, esVinculado) {
        const input = document.querySelector(`.input-tasa-binance[data-vinc="${id}"]`);
        if (!input) return;
        const tasa = parseFloat(input.value);
        if (!tasa || tasa <= 0) {
            alert("Ingresa una tasa Binance válida.");
            return;
        }
        // Con Vinculación real (pago ya vinculado a una orden): corrige la
        // Vinculación. Sin ella (pago aún pendiente, "sugerencia sin
        // confirmar"): guarda la corrección por pago_id -- ver POST
        // /api/pago/{pago_id}/tasa-binance.
        const endpoint = esVinculado
            ? `/api/vinculacion/${id}/tasa-binance`
            : `/api/pago/${id}/tasa-binance`;
        try {
            const res = await fetch(endpoint, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tasa_binance: tasa }),
            });
            const data = await res.json();
            if (!res.ok) {
                alert(data.detail || "No se pudo actualizar la tasa Binance.");
                return;
            }
            if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
        } catch (err) {
            alert("Error de red al actualizar la tasa Binance.");
            console.error(err);
        }
    };

    window.guardarTipoTasaBcv = async function(vincId) {
        const select = document.querySelector(`.select-bcv-variante[data-vinc="${vincId}"]`);
        if (!select) return;
        try {
            const res = await fetch(`/api/vinculacion/${vincId}/tasa-bcv-tipo`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ variante: select.value }),
            });
            const data = await res.json();
            if (!res.ok) {
                alert(data.detail || "No se pudo cambiar el tipo de tasa BCV.");
                return;
            }
            if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
        } catch (err) {
            alert("Error de red al cambiar el tipo de tasa BCV.");
            console.error(err);
        }
    };

    // --- Tab 2: Accounts Receivable Report ---
    // Reporte de Saldos, agosto 2026: se eliminaron las tablas "Reporte
    // General" (por orden) y "Mora Crítica" -- reemplazadas por la tabla
    // por cliente (ver loadReporteCxcCliente) + la grilla de priorización
    // por color. loadReporte() ahora solo alimenta las tarjetas KPI del
    // Dashboard (que siguen viniendo de /api/reporte-saldos).
    async function loadReporte() {
        try {
            const res = await fetch("/api/reporte-saldos?refresh=true&t=" + Date.now(), { cache: "no-store" });
            if (res.ok) {
                const data = await res.json();
                const kpis = data.kpis || {};
                const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);

                // Helper to update 4 sub-balances in a KPI card
                const setKpiSubBalances = (prefix, kpiObj) => {
                    const obj = kpiObj || { deudor_bcv: 0, desc_bcv: 0, desc_usd: 0, factura_odoo: 0 };
                    const elDeudorBCV = document.getElementById(`${prefix}-deudor-bcv`);
                    const elDescBCV = document.getElementById(`${prefix}-desc-bcv`);
                    const elDescUSD = document.getElementById(`${prefix}-desc-usd`);
                    const elFacturaOdoo = document.getElementById(`${prefix}-factura-odoo`);

                    if (elDeudorBCV) elDeudorBCV.textContent = fmt(obj.deudor_bcv);
                    if (elDescBCV) elDescBCV.textContent = fmt(obj.desc_bcv);
                    if (elDescUSD) elDescUSD.textContent = fmt(obj.desc_usd);
                    if (elFacturaOdoo) elFacturaOdoo.textContent = fmt(obj.factura_odoo);
                };

                setKpiSubBalances("kpi-total-general", kpis.total_general);
                setKpiSubBalances("kpi-total-vencido", kpis.total_vencido);
                setKpiSubBalances("kpi-vigentes", kpis.vigentes);
                setKpiSubBalances("kpi-1-30", kpis.vencidas_1_30);
                setKpiSubBalances("kpi-31-60", kpis.vencidas_31_60);
                setKpiSubBalances("kpi-61-90", kpis.vencidas_61_90);
                setKpiSubBalances("kpi-mas-90", kpis.vencidas_mas_90);

                // Attach Click Handlers to Interactive KPI Cards -- las
                // tarjetas viven en el Dashboard; un clic navega al Reporte
                // de Saldos y filtra la tabla por cliente por esa antigüedad.
                document.querySelectorAll(".interactive-kpi").forEach(card => {
                    if (!card.dataset.listenerAttached) {
                        card.addEventListener("click", () => {
                            const targetVal = card.dataset.antiguedad;
                            const selectEl = document.getElementById("reporte-cliente-antiguedad-filter");
                            if (selectEl) {
                                selectEl.value = (selectEl.value === targetVal) ? "*" : targetVal;
                                if (typeof applyReporteClienteFilters === "function") applyReporteClienteFilters();
                            }
                            const currentPath = window.location.pathname.toLowerCase()
                                .replace(/^\/+|\/+$/g, '').split('/')[0];
                            if (currentPath !== "reporte") {
                                history.pushState(null, "", "/reporte");
                                initCurrentPage();
                            }
                        });
                        card.dataset.listenerAttached = "true";
                    }
                });
            }
        } catch (err) {
            console.error("Error cargando KPIs de reporte de saldos:", err);
        }
    }

    // ── Página Ventas: teórico (bruta/neta, con y sin impuestos) vs real ──
    let ventasData = [];
    // Reintento mientras el backend calcula (ver "calculando" en loadVentas).
    let ventasRecalculoTimer = null;

    async function loadVentas() {
        const tbody = document.getElementById("ventas-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="16" class="table-empty">Cargando reporte de ventas...</td></tr>';
            const res = await fetch("/api/ventas?t=" + Date.now(), { cache: "no-store" });
            if (!res.ok) {
                tbody.innerHTML = '<tr><td colspan="16" class="table-empty">Error al cargar el reporte de ventas.</td></tr>';
                return;
            }
            const data = await res.json();
            ventasData = data.items || [];

            // El backend avisa que hay un cálculo en vuelo. Sin caché previo
            // (tras un despliegue o un ciclo de sync con cambios) tarda
            // varios minutos, y antes se veía una tabla vacía: idéntico a
            // "no hay ventas". Se muestra el estado real y se reintenta solo.
            if (ventasRecalculoTimer) { clearTimeout(ventasRecalculoTimer); ventasRecalculoTimer = null; }
            if (data.calculando && ventasData.length === 0) {
                tbody.innerHTML = '<tr><td colspan="16" class="table-empty">'
                    + 'Calculando el reporte de ventas… Puede tardar varios minutos '
                    + 'después de una actualización del sistema. Esta página se '
                    + 'refresca sola cuando esté listo.</td></tr>';
                ventasRecalculoTimer = setTimeout(loadVentas, 30000);
                return;
            }
            if (data.calculando) {
                // Hay datos, pero son los del cálculo anterior.
                ventasRecalculoTimer = setTimeout(loadVentas, 30000);
            }

            const kpis = data.kpis || {};
            const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);

            const setText = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = val; };
            setText("ventas-kpi-subtotal-real", fmt(kpis.subtotal_real_total));
            setText("ventas-kpi-ves-bruta", fmt(kpis.ves_bruta_teorica_total));
            setText("ventas-kpi-ves-neta-iva", fmt(kpis.ves_neta_teorica_iva_total));
            setText("ventas-kpi-usd-bruta", fmt(kpis.usd_bruta_teorica_total));
            setText("ventas-kpi-usd-neta-iva", fmt(kpis.usd_neta_teorica_iva_total));
            setText("ventas-kpi-neta-real", fmt(kpis.venta_neta_real_total));
            setText("ventas-kpi-facturado-neto", fmt(kpis.total_facturado_neto_total));

            const ivaPct = ((kpis.iva_rate || 0) * 100).toFixed(0);
            const igtfInfo = kpis.igtf_activo ? ` · IGTF ${((kpis.igtf_rate || 0) * 100).toFixed(0)}%` : ' · IGTF inactivo';
            setText("ventas-iva-info", `Tasas de impuesto configuradas: IVA ${ivaPct}%${igtfInfo}`);

            // Poblar filtro de vendedores
            const vendedorSelect = document.getElementById("ventas-vendedor-filter");
            if (vendedorSelect) {
                const currentVal = vendedorSelect.value || "*";
                const vendedores = [...new Set(ventasData.map(it => it.vendedor).filter(Boolean))].sort();
                vendedorSelect.innerHTML = '<option value="*">Todos los Vendedores</option>';
                vendedores.forEach(v => {
                    const opt = document.createElement("option");
                    opt.value = v;
                    opt.textContent = v;
                    vendedorSelect.appendChild(opt);
                });
                vendedorSelect.value = currentVal;
                if (!vendedorSelect.dataset.listenerAttached) {
                    vendedorSelect.addEventListener("change", applyVentasFilters);
                    vendedorSelect.dataset.listenerAttached = "true";
                }
            }

            const soloAlertasEl = document.getElementById("ventas-solo-alertas");
            if (soloAlertasEl && !soloAlertasEl.dataset.listenerAttached) {
                soloAlertasEl.addEventListener("change", applyVentasFilters);
                soloAlertasEl.dataset.listenerAttached = "true";
            }

            const searchEl = document.getElementById("ventas-search");
            if (searchEl && !searchEl.dataset.listenerAttached) {
                searchEl.addEventListener("input", applyVentasFilters);
                searchEl.dataset.listenerAttached = "true";
            }

            applyVentasFilters();
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="16" class="table-empty">Error de red al cargar el reporte de ventas.</td></tr>';
            console.error(err);
        }
    }

    function applyVentasFilters() {
        const vendedorVal = document.getElementById("ventas-vendedor-filter")?.value || "*";
        const soloAlertas = document.getElementById("ventas-solo-alertas")?.checked || false;
        const searchVal = (document.getElementById("ventas-search")?.value || "").toLowerCase().trim();

        let filtered = ventasData;
        if (vendedorVal !== "*") {
            filtered = filtered.filter(it => it.vendedor === vendedorVal);
        }
        if (soloAlertas) {
            filtered = filtered.filter(it => it.alerta);
        }
        if (searchVal) {
            filtered = filtered.filter(it =>
                (it.so_id || "").toLowerCase().includes(searchVal) ||
                (it.cliente_nombre || "").toLowerCase().includes(searchVal)
            );
        }
        renderVentasTable(filtered);
    }

    function descargarVentasExcel() {
        const vendedorVal = document.getElementById("ventas-vendedor-filter")?.value || "*";
        const soloAlertas = document.getElementById("ventas-solo-alertas")?.checked || false;
        const searchVal = (document.getElementById("ventas-search")?.value || "").trim();

        const params = new URLSearchParams();
        if (vendedorVal !== "*") params.set("vendedor", vendedorVal);
        if (soloAlertas) params.set("solo_alertas", "true");
        if (searchVal) params.set("search", searchVal);

        window.location.href = "/api/ventas/excel?" + params.toString();
    }
    window.descargarVentasExcel = descargarVentasExcel;

    function renderVentasTable(items) {
        const tbody = document.getElementById("ventas-table-body");
        if (!tbody) return;
        if (!items || items.length === 0) {
            tbody.innerHTML = '<tr><td colspan="17" class="table-empty">No hay órdenes que coincidan con los filtros seleccionados.</td></tr>';
            return;
        }
        const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);
        tbody.innerHTML = "";
        items.forEach(item => {
            const row = document.createElement("tr");
            if (item.alerta) {
                row.style.background = "#fef2f2";
            }
            if (item.revisar_motivo) {
                row.style.background = "#fffbeb";
            }
            // falta_nc_por_devolucion: acción pendiente concreta (crear la
            // NC en Odoo), no solo una señal de "revisar" -- badge propio,
            // más urgente, para que no se confunda con el resto de motivos.
            const revisarCell = item.falta_nc_por_devolucion
                ? `<span class="state-badge" style="background:#fee2e2;color:#991b1b;font-weight:700;cursor:help;" title="${item.revisar_motivo}">📄 Falta NC</span>`
                : (item.revisar_motivo
                    ? `<span class="state-badge" style="background:#fef3c7;color:#92400e;font-weight:700;cursor:help;" title="${item.revisar_motivo}">🔍 Revisar</span>`
                    : '<span class="state-badge" style="background:#f1f5f9;color:#64748b;">—</span>');

            const naVal = (v) => v != null ? fmt(v) : '—';
            const facturadaCell = item.facturada
                ? '<span class="state-badge" style="background:#dcfce7;color:#15803d;">✓ Sí</span>'
                : '<span class="state-badge" style="background:#f1f5f9;color:#64748b;">Sin facturar</span>';
            // Saldo a favor: la empresa le debe al cliente (pagó de más, o
            // devolvió mercancía ya pagada). Gana sobre los demás estados --
            // es lo que hay que resolver con ese cliente.
            const favorCell = item.tiene_saldo_a_favor
                ? `<span class="state-badge" style="background:#ede9fe;color:#5b21b6;font-weight:600;" title="Plata del cliente que no está cobrando esta deuda: pagó de más, devolvió mercancía ya pagada, o tiene un pago sin asignar a ninguna orden. Lo 'por aplicar' lo asigna el FIFO cuando haya una orden contra la cual aplicarlo.">↩ A favor ${fmt((item.saldo_a_favor || 0) + (item.saldo_pendiente_por_aplicar || 0))}${(item.saldo_pendiente_por_aplicar > 0.05 ? ` · ${fmt(item.saldo_pendiente_por_aplicar)} por aplicar` : "")}</span>`
                : null;
            // Subtotal pagado y falta el IVA: ni "pagada" ni "pendiente" --
            // el cliente cumplió con la mercancía y debe el impuesto, por
            // pagar o por retener. Ver la rama SUBTOTAL_SIN_IVA del árbol.
            const ivaPendCell = item.iva_pendiente_sin_facturar
                ? '<span class="state-badge" style="background:#fef9c3;color:#854d0e;font-weight:600;" title="Pagó el subtotal; falta el IVA (por pagar o por retener)">Pagada — IVA pendiente</span>'
                : null;
            const pagadaCell = favorCell || ivaPendCell || (item.pagada
                ? `<span class="state-badge" style="background:#dcfce7;color:#15803d;font-weight:600;" title="${item.cxc_confirmado ? 'Pago conciliado en Odoo' : 'En proceso de pago -- vinculado, aún sin conciliar en Odoo'}">✓ ${item.cxc_confirmado ? 'Pagada' : 'En proceso'}</span>`
                : '<span class="state-badge" style="background:#fee2e2;color:#991b1b;font-weight:600;">✗ Pendiente</span>');

            // Item 6 (clasificación Comercial/Industrial, septiembre 2026):
            // "≥2 de 4" señales -- solo un badge informativo, con el
            // desglose en el title. No cambia ningún cálculo todavía.
            const ciDet = item.clasificacion_ci_detalle || {};
            const esIndustrial = item.clasificacion_comercial_industrial === "industrial";
            const ciTitle = `${ciDet.criterios_cumplidos || 0}/4 señales -- ` +
                `vendedor:${ciDet.vendedor_industrial ? 'sí' : 'no'}, cliente:${ciDet.cliente_industrial ? 'sí' : 'no'}, ` +
                `lista:${ciDet.lista_industrial ? 'sí' : 'no'}, volumen:${ciDet.volumen_industrial ? 'sí' : 'no'} ` +
                `(${(ciDet.litros_industriales || 0).toFixed(2)} L de ${(ciDet.umbral_litros || 0).toFixed(2)} L)`;
            const clasifCell = esIndustrial
                ? `<span class="state-badge" style="background:#ede9fe;color:#5b21b6;" title="${ciTitle}">🏭 Industrial</span>`
                : `<span class="state-badge" style="background:#f1f5f9;color:#64748b;" title="${ciTitle}">Comercial</span>`;

            const ajBadgeVenta = item.tiene_ajustes_descuento
                ? `<div><span class="state-badge" style="background:#ede9fe;color:#5b21b6;font-size:0.7rem;">✏️ Desc. Ajustado</span></div>`
                : '';

            row.innerHTML = `
                <td><strong>${item.so_id}</strong>${ajBadgeVenta}</td>
                <td><small>${item.fecha_entrega ?? '—'}</small></td>
                <td>${item.cliente_nombre}</td>
                <td>${clasifCell}</td>
                <td><small title="${item.lista_nacimiento ?? ''}">${item.lista_nacimiento_label ?? '—'}</small></td>
                <td style="text-align:right">${item.dias_credito ?? 0}</td>
                <td style="text-align:right" title="Vence: ${item.fecha_vencimiento ?? '—'}">${
                    (item.saldo_cxc || 0) <= 0
                        ? '<span style="color:#059669">Pagada</span>'
                        : (item.dias_vencido || 0) > 0
                            ? `<strong style="color:#dc2626">${item.dias_vencido} d</strong>`
                            : '<span style="color:#059669">Vigente</span>'
                }</td>
                <td>${facturadaCell}</td>
                <td><strong>${fmt(item.venta_neta_real)}</strong></td>
                <td><strong>${fmt(item.total_facturado_neto)}</strong></td>
                <td><strong style="color:#2563eb;">${naVal(item.ves_neta_teorica_iva)}</strong></td>
                <td><strong style="color:#2563eb;">${naVal(item.usd_neta_teorica_iva)}</strong></td>
                <td>${pagadaCell}</td>
                <td><strong style="color:${item.saldo_cxc > 0 ? '#b91c1c' : '#059669'};">${fmt(item.saldo_cxc)}</strong></td>
                <td>${revisarCell}</td>
                <td><button class="btn-primary" style="padding:4px 8px;font-size:0.75rem" onclick="abrirModalDetalleOrden('${item.so_id}')">Ver Detalle</button></td>
                <td><button class="btn-primary" style="padding:4px 8px;font-size:0.75rem;background:#0369a1" onclick="abrirModalPagosOrden('${item.so_id}')">Ver Pagos</button></td>
            `;
            tbody.appendChild(row);
        });
    }

    // ── Modal de detalle de orden (Fase 5) ────────────────────────────────────
    let _detalleOrdenData = null;

    function _renderDetalleOrdenModo(modo) {
        const body = document.getElementById("modal-detalle-orden-body");
        if (!body || !_detalleOrdenData) return;
        const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);

        const bloque = _detalleOrdenData[modo];
        if (!bloque || !bloque.lineas || bloque.lineas.length === 0) {
            body.innerHTML = '<p class="table-empty">Sin líneas para este modo.</p>';
            return;
        }
        const tieneDescuento = modo === "real_orden" || modo === "real_factura";
        const esTeorico = modo === "teorico_ves" || modo === "teorico_usd";
        const listaLabel = bloque.lista_label ? `<p style="color:#64748b;font-size:0.8rem;margin:0 0 0.5rem 0;">Lista: ${bloque.lista_label}</p>` : '';
        const fmtLitros = (v) => new Intl.NumberFormat('es-US', { minimumFractionDigits: 1, maximumFractionDigits: 3 }).format(v || 0);

        let rows = bloque.lineas.map(l => `
            <tr>
                <td>${l.producto}</td>
                <td style="text-align:right">${l.cantidad}</td>
                <td style="text-align:right">${fmtLitros(l.litros_unitario)} L</td>
                <td style="text-align:right"><strong>${fmtLitros(l.litros_total)} L</strong></td>
                <td style="text-align:right">${fmt(l.precio_unitario)}</td>
                <td style="text-align:right">${fmt(l.subtotal_antes_descuento)}</td>
                ${tieneDescuento ? `<td style="text-align:right">${fmt(l.descuento_monto)} (${(l.descuento_pct || 0).toFixed(1)}%)</td>` : ''}
                <td style="text-align:right"><strong>${fmt(l.subtotal_despues_descuento)}</strong></td>
            </tr>
        `).join('');

        // Fase 6: el motor no distribuye sus descuentos por línea (los
        // calcula por grupo/orden) -- para los modos teóricos se muestra un
        // desglose de CONCEPTOS a nivel de orden (qué reglas aplicaron:
        // recompra/contado/volumen) en vez de una columna de descuento por
        // línea, que sería inventada.
        const conceptos = bloque.conceptos || [];
        const conceptosHtml = esTeorico
            ? `<div style="margin-top:1rem;">
                <h4 style="margin:0 0 0.5rem 0;font-size:0.9rem;">Conceptos de descuento aplicados</h4>
                ${conceptos.length === 0
                    ? '<p class="table-empty" style="margin:0;">Ningún concepto de descuento aplica para esta lista.</p>'
                    : `<ul style="margin:0;padding-left:1.2rem;font-size:0.85rem;">${
                        conceptos.map(c => `<li>${c.concepto}: <strong>${fmt(c.monto)}</strong></li>`).join('')
                    }</ul>`}
              </div>`
            : '';

        body.innerHTML = `
            ${listaLabel}
            <div style="overflow-x:auto;">
                <table class="cxc-table">
                    <thead>
                        <tr>
                            <th>Producto</th>
                            <th style="text-align:right">Cantidad</th>
                            <th style="text-align:right">Litros/Unid.</th>
                            <th style="text-align:right">Litros Línea</th>
                            <th style="text-align:right">Precio Unit.</th>
                            <th style="text-align:right">Subtotal antes Desc.</th>
                            ${tieneDescuento ? '<th style="text-align:right">Descuento</th>' : ''}
                            <th style="text-align:right">Subtotal después Desc.</th>
                        </tr>
                    </thead>
                    <tbody>${rows}</tbody>
                </table>
            </div>
            <div style="margin-top:0.75rem;text-align:right;font-size:0.9rem;">
                ${(tieneDescuento || esTeorico) ? `<div>Descuento total: <strong>${fmt(bloque.descuento_total)}</strong></div>` : ''}
                <div>Total litros: <strong>${fmtLitros(bloque.litros_total)} L</strong></div>
                <div>Subtotal: <strong style="font-size:1.05rem;">${fmt(bloque.subtotal)}</strong></div>
            </div>
            ${conceptosHtml}
        `;
    }

    // Rediseño de Ventas (agosto 2026): la tabla principal se redujo a lo
    // esencial (orden/cliente/pago) -- todo lo demás que antes vivía como
    // columna propia (vendedor, teóricos brutos/descuentos por lista,
    // validación orden/factura, desglose de descuentos, N/C-N/D, montos
    // pagados por ruta, Diferencia/Alerta) se muestra aquí, en el resumen
    // del modal de Detalle. Lee del mismo `ventasData` que ya alimenta la
    // tabla (sin pegarle de nuevo al backend) -- el item ya trae todos
    // estos campos desde /api/ventas.
    function _renderDetalleOrdenResumen(item) {
        const cont = document.getElementById("modal-detalle-orden-resumen");
        if (!cont) return;
        if (!item) {
            cont.innerHTML = "";
            return;
        }
        const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);
        const naVal = (v) => v != null ? fmt(v) : '—';
        const pctTxt = (p) => p != null ? ` (${(p * 100).toFixed(1)}%)` : '';
        const descMontoPct = (monto, pct) => `${fmt(monto)}<small style="color:#64748b;">${pctTxt(pct)}</small>`;
        const valColor = (v) => v === 'ok' ? '#059669' : (v === 'discrepancia_menor' ? '#b45309' : '#b91c1c');
        const valLabel = (v) => v === 'ok' ? '✓ OK' : (v === 'discrepancia_menor' ? '~ Menor' : '⚠ Discrepancia');
        const difColor = item.diferencia > 0.05 ? "#b91c1c" : (item.diferencia < -0.05 ? "#0369a1" : "#059669");

        const ciDet = item.clasificacion_ci_detalle || {};
        const esIndOrden = String(item.clasificacion_comercial_industrial || "").toLowerCase() === "industrial";
        const flagsActivos = [];
        if (ciDet.cliente_industrial) flagsActivos.push("Cliente industrial");
        if (ciDet.vendedor_industrial) flagsActivos.push("Vendedor industrial");
        if (ciDet.lista_industrial) flagsActivos.push("Lista industrial");
        if (ciDet.volumen_industrial) flagsActivos.push(`Volumen ind. (${Number(ciDet.litros_industriales || 0).toFixed(1)}L ≥ ${Number(ciDet.umbral_litros || 18.92).toFixed(2)}L)`);
        const nFlagsOrden = ciDet.criterios_cumplidos != null ? ciDet.criterios_cumplidos : flagsActivos.length;
        const ciTitle = flagsActivos.length > 0
            ? `Flags cumplidos (${nFlagsOrden}): ${flagsActivos.join(" · ")}`
            : "0 flags industriales cumplidos -> Cliente Comercial";
        const ciBadge = esIndOrden
            ? `<span class="state-badge" style="background:#ccfbf1;color:#0f766e;font-weight:700;">🏭 Industrial (${nFlagsOrden} flag${nFlagsOrden === 1 ? '' : 's'})</span>`
            : `<span class="state-badge" style="background:#dbeafe;color:#1e40af;font-weight:700;">👤 Comercial (${nFlagsOrden} flag${nFlagsOrden === 1 ? '' : 's'})</span>`;

        const rebOrden = Number(item.rebaja_en_precio_orden || 0);
        const pctOrden = Number(item.descuento_aplicado_orden || 0);
        const totDescOrdenDoc = pctOrden + rebOrden;
        const brutaOrdenBase = (item.venta_bruta_real || 0) + totDescOrdenDoc;
        const pctOrdenTotal = brutaOrdenBase > 0 ? (totDescOrdenDoc / brutaOrdenBase) : null;
        const notaCanalOrden = rebOrden > 0.01 && pctOrden > 0.01
            ? `<div style="font-size:0.7rem;color:#0f766e;">(${fmt(rebOrden)} precio + ${fmt(pctOrden)} %)</div>`
            : (rebOrden > 0.01 ? `<div style="font-size:0.7rem;color:#0f766e;">(en precio)</div>` : "");

        const rebFact = Number(item.rebaja_en_precio_factura || 0);
        const pctFact = Number(item.descuento_aplicado_factura || 0);
        const totDescFactDoc = pctFact + rebFact;
        const brutaFactBase = (item.total_facturado_antes_impuestos || 0) + totDescFactDoc;
        const pctFactTotal = brutaFactBase > 0 ? (totDescFactDoc / brutaFactBase) : null;
        const notaCanalFact = rebFact > 0.01 && pctFact > 0.01
            ? `<div style="font-size:0.7rem;color:#0f766e;">(${fmt(rebFact)} precio + ${fmt(pctFact)} %)</div>`
            : (rebFact > 0.01 ? `<div style="font-size:0.7rem;color:#0f766e;">(en precio)</div>` : "");

        const campo = (label, valorHtml, title) => `
            <div style="min-width:150px;" ${title ? `title="${title}"` : ''}>
                <div style="font-size:0.72rem;color:#64748b;text-transform:uppercase;letter-spacing:0.03em;">${label}</div>
                <div style="font-size:0.9rem;">${valorHtml}</div>
            </div>`;

        // Saldo por fila -- MISMO target que usa cada estatus_pago_* en el
        // backend (ver _get_ventas_sync): los teóricos comparan contra su
        // propia neta+imp (sin restar Desc. Sistema, que solo aplica a lo
        // real); Real Orden/Real Factura restan Desc. Sistema antes de
        // comparar. Nunca deben coincidir entre sí -- son 4 referencias
        // distintas -- por diseño solo UNA de ellas alimenta el "Saldo CxC"
        // consolidado (ver estrella más abajo).
        const saldoTeoricoVes = item.ves_neta_teorica_iva != null
            ? Math.max(0, item.ves_neta_teorica_iva - (item.monto_pagado_bcv || 0)) : null;
        const saldoTeoricoUsd = item.usd_neta_teorica_iva != null
            ? Math.max(0, item.usd_neta_teorica_iva - (item.monto_pagado_usd || 0)) : null;
        const targetOrden = Math.max(0, (item.venta_neta_real || 0) - (item.descuento_aplicado_sistema || 0));
        const saldoRealOrden = Math.max(0, targetOrden - (item.monto_pagado_factura_odoo || 0));
        const targetFactura = Math.max(0, (item.total_facturado_neto || 0) - (item.descuento_aplicado_sistema || 0));
        const saldoRealFactura = item.facturada
            ? Math.max(0, targetFactura - (item.monto_pagado_factura_odoo || 0)) : null;

        // ¿Cuál de las 4 referencias es la que realmente alimenta el
        // "Saldo CxC" consolidado de la fila principal? MISMA lógica que
        // el backend (ver saldo_cxc en app.py): la lista con la que nació
        // la orden, o Real Factura/Real Orden como fallback si esa lista
        // no tiene teórico calculado todavía.
        const esUsdNacimiento = !!item.nacio_en_lista_usd;
        const netaNativaTeorica = esUsdNacimiento ? item.usd_neta_teorica_iva : item.ves_neta_teorica_iva;
        const refKey = netaNativaTeorica != null
            ? (esUsdNacimiento ? 'usd' : 'ves')
            : (item.facturada ? 'factura' : 'orden');
        const refBadge = (key) => key === refKey
            ? ' <span title="Esta es la referencia que alimenta el Saldo CxC consolidado de la orden" style="color:#b45309;">★</span>'
            : '';

        cont.innerHTML = `
            <div style="display:flex;flex-wrap:wrap;gap:0.9rem 1.5rem;padding:0.85rem 1rem;background:#f8fafc;border-radius:10px;border:1px solid hsl(var(--border-card));margin-bottom:0.25rem;">
                ${campo('Vendedor', item.vendedor || 'Sin Vendedor')}
                ${campo('Segmento Cliente', ciBadge, ciTitle)}
                ${campo('Fecha de orden', item.fecha || '—')}
                ${campo('Lista aplicada', item.lista_aplicada_label || '—', item.lista_aplicada ?? '')}
                ${campo('Validación Orden', `<span style="color:${valColor(item.descuento_validacion_orden)};font-weight:600;">${valLabel(item.descuento_validacion_orden)}</span>`)}
                ${campo('Validación Factura', `<span style="color:${valColor(item.descuento_validacion_factura)};font-weight:600;">${valLabel(item.descuento_validacion_factura)}</span>`)}
                ${campo('Diferencia', `<strong style="color:${difColor};">${fmt(item.diferencia)}</strong>`, 'Venta teórica (lista aplicada) + IVA − Facturado Neto')}
                ${item.alerta ? campo('Alerta', '<span class="state-badge" style="background:#fee2e2;color:#991b1b;font-weight:700;">⚠️ Facturado de menos</span>') : ''}
            </div>
            <div style="overflow-x:auto;margin-bottom:0.25rem;">
                <table class="cxc-table" style="font-size:0.82rem;">
                    <thead>
                        <tr>
                            <th></th>
                            <th style="text-align:right">Bruta</th>
                            <th style="text-align:right">Desc. Motor</th>
                            <th style="text-align:right">Neta</th>
                            <th style="text-align:right">Neta + Imp.</th>
                            <th style="text-align:right">Pagado</th>
                            <th style="text-align:right">Saldo</th>
                            <th style="text-align:right">Estatus</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr>
                            <td>Teórico VES (BCV)${refBadge('ves')}</td>
                            <td style="text-align:right">${naVal(item.ves_bruta_teorica)}</td>
                            <td style="text-align:right">${descMontoPct(item.descuento_teorico_ves, item.descuento_teorico_ves_pct)}</td>
                            <td style="text-align:right">${naVal(item.ves_neta_teorica)}</td>
                            <td style="text-align:right"><strong>${naVal(item.ves_neta_teorica_iva)}</strong></td>
                            <td style="text-align:right">${fmt(item.monto_pagado_bcv)}</td>
                            <td style="text-align:right"><strong>${naVal(saldoTeoricoVes)}</strong></td>
                            <td style="text-align:right">${item.estatus_pago_teorico_ves ?? '—'}</td>
                        </tr>
                        <tr>
                            <td>Teórico USD (Binance)${refBadge('usd')}</td>
                            <td style="text-align:right">${naVal(item.usd_bruta_teorica)}</td>
                            <td style="text-align:right">${descMontoPct(item.descuento_teorico_usd, item.descuento_teorico_usd_pct)}</td>
                            <td style="text-align:right">${naVal(item.usd_neta_teorica)}</td>
                            <td style="text-align:right"><strong>${naVal(item.usd_neta_teorica_iva)}</strong></td>
                            <td style="text-align:right">${fmt(item.monto_pagado_usd)}</td>
                            <td style="text-align:right"><strong>${naVal(saldoTeoricoUsd)}</strong></td>
                            <td style="text-align:right">${item.estatus_pago_teorico_usd ?? '—'}</td>
                        </tr>
                        <tr>
                            <td>Real Orden${refBadge('orden')}</td>
                            <td style="text-align:right">${fmt(brutaOrdenBase)}</td>
                            <td style="text-align:right">${descMontoPct(totDescOrdenDoc, pctOrdenTotal)}${notaCanalOrden}</td>
                            <td style="text-align:right">${fmt(item.venta_bruta_real)}</td>
                            <td style="text-align:right"><strong>${fmt(item.venta_neta_real)}</strong></td>
                            <td style="text-align:right">${fmt(item.monto_pagado_factura_odoo)}</td>
                            <td style="text-align:right"><strong>${fmt(saldoRealOrden)}</strong></td>
                            <td style="text-align:right">${item.estatus_pago_real_orden ?? '—'}</td>
                        </tr>
                        <tr>
                            <td>Real Factura${refBadge('factura')}</td>
                            <td style="text-align:right">${fmt(brutaFactBase)}</td>
                            <td style="text-align:right">${descMontoPct(totDescFactDoc, pctFactTotal)}${notaCanalFact}</td>
                            <td style="text-align:right">${fmt(item.total_facturado_antes_impuestos)}</td>
                            <td style="text-align:right"><strong>${fmt(item.total_facturado_neto)}</strong></td>
                            <td style="text-align:right">${fmt(item.monto_pagado_factura_odoo)}</td>
                            <td style="text-align:right"><strong>${naVal(saldoRealFactura)}</strong></td>
                            <td style="text-align:right">${item.estatus_pago_real_factura ?? '—'}</td>
                        </tr>
                    </tbody>
                </table>
            </div>
            <div style="display:flex;flex-wrap:wrap;gap:0.9rem 1.5rem;padding:0.6rem 1rem;font-size:0.85rem;">
                ${campo('N/C Aplicada', fmt(item.total_nc_aplicada))}
                ${campo('N/D Aplicada', fmt(item.total_nd_aplicada))}
                ${campo('Desc. Pendiente', descMontoPct(item.descuento_pendiente_aplicar, item.descuento_pendiente_aplicar_pct))}
                ${campo('Desc. Sistema', descMontoPct(item.descuento_aplicado_sistema, item.descuento_aplicado_sistema_pct), item.descuento_aplicado_sistema_motivo ?? '')}
                ${campo('Orden Real c/ Desc. Teóricos', `${fmt(item.orden_real_subtotal_teoricos)}${item.orden_real_subtotal_teoricos_bloqueado ? ' 🔒' : ''}`, 'Cuánto debería costar la orden si se aplicaran TODOS los descuentos que calcula el motor (aplicados o no) -- valor hipotético, no el saldo real')}
            </div>
        `;
    }

    function _escDetalleHtml(s) {
        return String(s == null ? "" : s)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function _renderDetalleOrdenDescuentos(soId, ajustesData) {
        const cont = document.getElementById("modal-detalle-orden-descuentos");
        if (!cont) return;
        if (!ajustesData) {
            cont.innerHTML = "";
            return;
        }
        const resumen = ajustesData.resumen || {};
        const items = Array.isArray(ajustesData.motor_items)
            ? ajustesData.motor_items
            : (Array.isArray(resumen.motor_items) ? resumen.motor_items : []);
        const especiales = Array.isArray(ajustesData.especiales)
            ? ajustesData.especiales
            : (Array.isArray(resumen.especiales) ? resumen.especiales : []);
        const puedeEditar = Boolean(ajustesData.puede_editar);
        const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);

        if (items.length === 0 && especiales.length === 0) {
            cont.innerHTML = `
                <div style="padding:0.75rem 1rem; background:#f8fafc; border:1px solid #e2e8f0; border-radius:10px; font-size:0.84rem; color:#64748b; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                    <span>ℹ️ El motor no sugiere descuentos automáticos para esta orden.</span>
                    ${puedeEditar && typeof window.abrirModalAjustesDescuentos === "function"
                        ? `<button type="button" class="btn btn-secondary" style="padding:0.28rem 0.65rem; font-size:0.76rem;" onclick="abrirModalAjustesDescuentos('${_escDetalleHtml(soId)}')">➕ Agregar descuento especial</button>`
                        : ""}
                </div>`;
            return;
        }

        const motivoPrevio = (items.find(m => m.excluido && m.motivo_exclusion) || {}).motivo_exclusion || "";
        const todosMarcados = items.length > 0 && items.every(m => Boolean(m.excluido));
        const nMarcados = items.filter(m => Boolean(m.excluido)).length;

        const filasHtml = items.map((m, idx) => {
            const checked = m.excluido ? "checked" : "";
            const disabled = puedeEditar ? "" : "disabled";
            const proyBadge = m.proyectado
                ? ` <span class="state-badge" style="background:#fef3c7;color:#92400e;font-size:0.68rem;">Proyectado</span>`
                : "";
            const ridBadge = m.regla_id
                ? ` <code style="font-size:0.72rem;background:#f1f5f9;padding:1px 5px;border-radius:4px;color:#334155;">${_escDetalleHtml(m.regla_id)}</code>`
                : "";
            const estadoBadge = m.excluido
                ? `<span class="state-badge" style="background:#fee2e2;color:#991b1b;font-size:0.7rem;font-weight:700;">No aplica</span>`
                : `<span class="state-badge" style="background:#dcfce7;color:#166534;font-size:0.7rem;font-weight:700;">Aplica</span>`;
            const strikeStyle = m.excluido ? "text-decoration:line-through;opacity:0.65;" : "";
            return `
                <tr data-mdo-row="${idx}" style="${m.excluido ? 'background:#fff5f5;' : ''}">
                    <td style="width:42px; text-align:center;">
                        <input type="checkbox" class="mdo-chk-desc"
                            data-origen="${_escDetalleHtml(m.origen || '')}"
                            data-regla-id="${_escDetalleHtml(m.regla_id || '')}"
                            ${checked} ${disabled}
                            style="width:16px;height:16px;cursor:${puedeEditar ? 'pointer' : 'not-allowed'};">
                    </td>
                    <td>
                        <div style="${strikeStyle}font-weight:600;color:#0f172a;">${_escDetalleHtml(m.descripcion || m.origen)}${ridBadge}${proyBadge}</div>
                        <div style="font-size:0.73rem;color:#64748b;">Componente: ${_escDetalleHtml(m.origen || 'motor')}${m.motivo_exclusion ? ' · Motivo: ' + _escDetalleHtml(m.motivo_exclusion) : ''}</div>
                    </td>
                    <td style="text-align:right; font-weight:700; ${strikeStyle}">${fmt(m.monto_usd)}</td>
                    <td style="text-align:center; width:95px;">${estadoBadge}</td>
                </tr>`;
        }).join("");

        const especialesHtml = especiales.length > 0
            ? `<div style="margin-top:0.5rem; font-size:0.8rem; color:#475569;">
                <strong>Descuentos especiales activos:</strong>
                ${especiales.map(e => `<span class="state-badge" style="background:#ede9fe;color:#5b21b6;margin-left:4px;">${_escDetalleHtml(e.descripcion || 'Especial')}: ${fmt(e.monto_calculado_usd)}</span>`).join(" ")}
               </div>`
            : "";

        cont.innerHTML = `
            <div style="padding:0.9rem 1rem; background:#f8fafc; border:1px solid #cbd5e1; border-left:4px solid #1f6f5c; border-radius:10px;">
                <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:0.65rem;">
                    <div>
                        <strong style="font-size:0.92rem; color:#0f172a;">🎯 Descuentos Sugeridos por el Motor (Selección Individual)</strong>
                        <div style="font-size:0.78rem; color:#475569;">Marca la casilla de los descuentos que <strong>NO aplican</strong> a esta orden. Los no marcados siguen vigentes.</div>
                    </div>
                    <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
                        ${items.length > 0 ? `
                        <label style="display:inline-flex; align-items:center; gap:6px; font-size:0.82rem; font-weight:700; color:#991b1b; background:#fef2f2; border:1px solid #fecaca; padding:0.3rem 0.65rem; border-radius:6px; cursor:${puedeEditar ? 'pointer' : 'not-allowed'};">
                            <input type="checkbox" id="mdo-chk-all" ${todosMarcados ? 'checked' : ''} ${puedeEditar ? '' : 'disabled'} style="width:15px;height:15px;">
                            Seleccionar todos (Ninguno aplica)
                        </label>` : ""}
                        <span id="mdo-excl-counter" style="font-size:0.76rem; color:#64748b;">${nMarcados} de ${items.length} marcados como «No aplica»</span>
                    </div>
                </div>
                ${items.length > 0 ? `
                <div style="overflow-x:auto;">
                    <table class="cxc-table" style="font-size:0.83rem; margin-bottom:0.6rem; background:#fff;">
                        <thead>
                            <tr>
                                <th style="text-align:center; width:42px;" title="Marcar si el descuento NO aplica">No aplica</th>
                                <th>Descuento / Regla sugerida</th>
                                <th style="text-align:right; width:120px;">Monto USD</th>
                                <th style="text-align:center; width:95px;">Estado</th>
                            </tr>
                        </thead>
                        <tbody id="mdo-descuentos-tbody">${filasHtml}</tbody>
                    </table>
                </div>` : ""}
                ${especialesHtml}
                ${puedeEditar ? `
                <div style="display:flex; gap:0.6rem; align-items:center; flex-wrap:wrap; margin-top:0.5rem;">
                    <input type="text" id="mdo-motivo-excl" value="${_escDetalleHtml(motivoPrevio)}" placeholder="Motivo opcional (ej. Cliente no cumplió condición / no se ofreció)" style="flex:1; min-width:220px; padding:0.4rem 0.65rem; border:1px solid #cbd5e1; border-radius:6px; font-size:0.82rem;">
                    <button type="button" class="btn btn-primary" id="mdo-btn-guardar-excl" onclick="window.guardarExclusionesDetalleOrden('${_escDetalleHtml(soId)}')" style="padding:0.42rem 0.9rem; font-size:0.82rem;">💾 Guardar selección</button>
                    ${typeof window.abrirModalAjustesDescuentos === "function"
                        ? `<button type="button" class="btn btn-secondary" onclick="abrirModalAjustesDescuentos('${_escDetalleHtml(soId)}')" style="padding:0.4rem 0.7rem; font-size:0.78rem;">➕ Descuento especial</button>`
                        : ""}
                    <span id="mdo-excl-msg" style="font-size:0.82rem;"></span>
                </div>` : `<div style="font-size:0.78rem; color:#64748b; margin-top:0.35rem;">🔒 Modo lectura para esta orden.</div>`}
            </div>
        `;

        const chkAll = document.getElementById("mdo-chk-all");
        const chks = Array.from(cont.querySelectorAll(".mdo-chk-desc"));
        const counter = document.getElementById("mdo-excl-counter");
        const syncCounter = () => {
            const marcados = chks.filter(c => c.checked).length;
            if (counter) counter.textContent = `${marcados} de ${chks.length} marcados como «No aplica»`;
            if (chkAll) {
                chkAll.checked = chks.length > 0 && marcados === chks.length;
                chkAll.indeterminate = marcados > 0 && marcados < chks.length;
            }
        };
        if (chkAll) {
            chkAll.indeterminate = nMarcados > 0 && nMarcados < chks.length;
            chkAll.addEventListener("change", () => {
                chks.forEach(c => { if (!c.disabled) c.checked = chkAll.checked; });
                syncCounter();
            });
        }
        chks.forEach(c => c.addEventListener("change", syncCounter));
    }

    window.guardarExclusionesDetalleOrden = async function(soId) {
        const cont = document.getElementById("modal-detalle-orden-descuentos");
        if (!cont || !soId) return;
        const btn = document.getElementById("mdo-btn-guardar-excl");
        const msg = document.getElementById("mdo-excl-msg");
        const motivoInput = document.getElementById("mdo-motivo-excl");
        const chks = Array.from(cont.querySelectorAll(".mdo-chk-desc"));
        const exclusiones = chks.filter(c => c.checked).map(c => ({
            descuento_origen: c.getAttribute("data-origen") || "",
            regla_id: c.getAttribute("data-regla-id") || "",
        }));
        const motivo = (motivoInput ? motivoInput.value.trim() : "") || "Descuento marcado como No aplica en Detalle de Orden";

        if (btn) btn.disabled = true;
        if (msg) { msg.textContent = "Guardando..."; msg.style.color = "#475569"; }
        try {
            const res = await fetch(`/api/ordenes/${encodeURIComponent(soId)}/ajustes-descuentos/sincronizar-exclusiones`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ excluidos: exclusiones, motivo }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                throw new Error(data.detail || ("HTTP " + res.status));
            }
            if (typeof loadVentas === "function") await loadVentas();
            if (typeof loadBandeja === "function") loadBandeja();
            if (typeof loadReporte === "function") loadReporte();
            if (typeof loadAuditoria === "function") loadAuditoria();
            if (window.CxC && window.CxC.ventas && typeof window.CxC.ventas.cargar === "function") {
                window.CxC.ventas.cargar();
            }
            _renderDetalleOrdenResumen(ventasData.find(it => it.so_id === soId));
            const resDet = await fetch(`/api/ventas/${encodeURIComponent(soId)}/detalle`);
            if (resDet.ok) {
                const detActualizado = await resDet.json();
                _detalleOrdenData = {
                    real_orden: detActualizado.real_orden,
                    real_factura: detActualizado.real_factura,
                    teorico_ves: detActualizado.teorico_ves,
                    teorico_usd: detActualizado.teorico_usd,
                };
                _renderDetalleOrdenDescuentos(soId, detActualizado.ajustes_descuento);
                const modoSel = document.getElementById("modal-detalle-orden-modo");
                _renderDetalleOrdenModo(modoSel ? modoSel.value : "real_orden");
            }
            const msgPost = document.getElementById("mdo-excl-msg");
            if (msgPost) {
                msgPost.textContent = "✓ Selección guardada.";
                msgPost.style.color = "#059669";
            }
        } catch (err) {
            if (msg) {
                msg.textContent = "✕ " + (err.message || "Error al guardar");
                msg.style.color = "#dc2626";
            }
        } finally {
            const btnPost = document.getElementById("mdo-btn-guardar-excl");
            if (btnPost) btnPost.disabled = false;
        }
    };

    async function abrirModalDetalleOrden(soId) {
        const modal = document.getElementById("modal-detalle-orden");
        const titulo = document.getElementById("modal-detalle-orden-titulo");
        const subtitulo = document.getElementById("modal-detalle-orden-subtitulo");
        const body = document.getElementById("modal-detalle-orden-body");
        const modoSelect = document.getElementById("modal-detalle-orden-modo");
        if (!modal) return;

        titulo.textContent = `Detalle de Orden ${soId}`;
        subtitulo.textContent = "Cargando...";
        body.innerHTML = '<p class="table-empty">Cargando líneas...</p>';
        modal.style.display = "flex";
        _detalleOrdenData = null;
        let itemResumen = Array.isArray(ventasData) ? ventasData.find(it => it.so_id === soId) : null;
        if (!itemResumen && typeof loadVentas === "function") {
            try {
                await loadVentas();
                itemResumen = Array.isArray(ventasData) ? ventasData.find(it => it.so_id === soId) : null;
            } catch (_e) {
                // ignorar si no está disponible
            }
        }
        _renderDetalleOrdenResumen(itemResumen);
        _renderDetalleOrdenDescuentos(soId, null);

        try {
            const res = await fetch(`/api/ventas/${encodeURIComponent(soId)}/detalle`);
            if (!res.ok) {
                subtitulo.textContent = "";
                body.innerHTML = '<p class="table-empty">Error al cargar el detalle de la orden.</p>';
                return;
            }
            const data = await res.json();
            _detalleOrdenData = {
                real_orden: data.real_orden,
                real_factura: data.real_factura,
                teorico_ves: data.teorico_ves,
                teorico_usd: data.teorico_usd,
            };
            subtitulo.innerHTML = `${data.cliente_nombre || ''} — Lista nacimiento: ${data.lista_nacimiento_label || '—'}`
                + (data.odoo_order_id ? ` · <strong>Odoo ID #${data.odoo_order_id}</strong>` : '')
                + (data.odoo_url ? ` <a href="${data.odoo_url}" target="_blank" rel="noopener" style="color:#0284c7;">Abrir en Odoo ↗</a>` : '');
            _renderDetalleOrdenDescuentos(soId, data.ajustes_descuento || null);
            if (modoSelect) modoSelect.value = "real_orden";
            _renderDetalleOrdenModo("real_orden");
        } catch (err) {
            subtitulo.textContent = "";
            body.innerHTML = '<p class="table-empty">Error de red al cargar el detalle de la orden.</p>';
            console.error(err);
        }
    }

    function cerrarModalDetalleOrden() {
        const modal = document.getElementById("modal-detalle-orden");
        if (modal) modal.style.display = "none";
        _detalleOrdenData = null;
        _renderDetalleOrdenResumen(null);
        _renderDetalleOrdenDescuentos("", null);
    }

    window.loadVentas = loadVentas;
    window.loadReporte = loadReporte;
    window.abrirModalDetalleOrden = abrirModalDetalleOrden;
    window.cerrarModalDetalleOrden = cerrarModalDetalleOrden;

    const modalDetalleOrdenModoSelect = document.getElementById("modal-detalle-orden-modo");
    if (modalDetalleOrdenModoSelect) {
        modalDetalleOrdenModoSelect.addEventListener("change", (e) => {
            _renderDetalleOrdenModo(e.target.value);
        });
    }

    // ── Modal de pagos aplicados a una orden (Fase 6) ─────────────────────────
    async function abrirModalPagosOrden(soId) {
        const modal = document.getElementById("modal-pagos-orden");
        const titulo = document.getElementById("modal-pagos-orden-titulo");
        const body = document.getElementById("modal-pagos-orden-body");
        if (!modal) return;

        titulo.textContent = `Pagos de la Orden ${soId}`;
        body.innerHTML = '<p class="table-empty">Cargando pagos...</p>';
        modal.style.display = "flex";

        const fmt = (val) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(val || 0);
        const fmtTasa = (val) => val != null ? new Intl.NumberFormat('es-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 }).format(val) : '—';
        // monto_aplicado viene en la moneda ORIGINAL del abono para
        // Vinculaciones (VES o USD, según moneda_abono) y ya en USD
        // equivalente para pagos de fuente "odoo" ("USD (equiv.)",
        // reusando get_live_pagos_conciliados de Cobranza) -- NUNCA asumir
        // USD ciegamente (bug real: mostraba montos VES con el símbolo $,
        // ej. "$943,654.40" para un pago que en realidad era Bs.
        // 943.654,40).
        const fmtMonto = (val, moneda) => {
            const num = new Intl.NumberFormat('es-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(val || 0);
            return (moneda || '').toUpperCase().startsWith('USD') ? `$${num}` : `${num} ${moneda || ''}`;
        };
        const fuenteBadge = (f) => f === 'odoo'
            ? '<span class="state-badge" style="background:#e0f2fe;color:#0369a1;">Odoo directo</span>'
            : '<span class="state-badge" style="background:#f1f5f9;color:#64748b;">Vinculación</span>';

        try {
            const res = await fetch(`/api/ventas/${encodeURIComponent(soId)}/detalle`);
            if (!res.ok) {
                body.innerHTML = '<p class="table-empty">Error al cargar los pagos de la orden.</p>';
                return;
            }
            const data = await res.json();
            const pagos = data.pagos || [];
            const totales = data.pagos_totales || null;
            if (pagos.length === 0) {
                body.innerHTML = '<p class="table-empty">Esta orden no tiene pagos vinculados todavía.</p>';
                return;
            }
            const rows = pagos.map(p => `
                <tr>
                    <td>${fuenteBadge(p.fuente)}</td>
                    <td>${p.pago_id}</td>
                    <td><small>${(p.fecha || '').substring(0, 16).replace('T', ' ') || '—'}</small></td>
                    <td style="text-align:right">${fmtMonto(p.monto_original, p.moneda_original)}</td>
                    <td style="text-align:right"><strong>${fmtMonto(p.monto_aplicado, p.moneda_abono)}</strong></td>
                    <td>${p.tipo_tasa_abono || '—'}</td>
                    <td style="text-align:right">${fmtTasa(p.tasa_bcv_aplicada)}</td>
                    <td style="text-align:right">${fmtTasa(p.tasa_binance_aplicada)}</td>
                    <td style="text-align:right">${p.equiv_usd_bcv != null ? fmt(p.equiv_usd_bcv) : '—'}</td>
                    <td style="text-align:right">${p.equiv_usd_binance != null ? fmt(p.equiv_usd_binance) : '—'}</td>
                    <td><small>${p.confirmado_por || '—'}</small></td>
                    <td><small>${p.estado || '—'}</small></td>
                </tr>
            `).join('');
            const totalesRow = totales ? `
                <tr style="font-weight:600;background:#f8fafc;">
                    <td colspan="3">Totales${totales.monedas_originales_mixtas ? ' <small style="font-weight:400;color:#b91c1c;">(monedas originales mixtas, suma referencial)</small>' : ''}</td>
                    <td style="text-align:right">${new Intl.NumberFormat('es-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(totales.monto_original || 0)}</td>
                    <td style="text-align:right">${fmt(totales.monto_aplicado)}</td>
                    <td colspan="3"></td>
                    <td style="text-align:right">${fmt(totales.equiv_usd_bcv)}</td>
                    <td style="text-align:right">${fmt(totales.equiv_usd_binance)}</td>
                    <td colspan="2"></td>
                </tr>
            ` : '';
            body.innerHTML = `
                <p style="color:#64748b;font-size:0.8rem;margin:0 0 0.5rem 0;">Montos en su moneda original (no se suman entre VES/USD; el total de importe original es referencial si hay monedas mixtas).</p>
                <div style="overflow-x:auto;">
                    <table class="cxc-table">
                        <thead>
                            <tr>
                                <th>Fuente</th>
                                <th>Pago</th>
                                <th>Fecha</th>
                                <th style="text-align:right">Importe Original</th>
                                <th style="text-align:right">Importe Referencia (Odoo)</th>
                                <th>Ruta</th>
                                <th style="text-align:right">Tasa BCV</th>
                                <th style="text-align:right">Tasa Binance</th>
                                <th style="text-align:right">Equiv. USD BCV</th>
                                <th style="text-align:right">Equiv. USD Binance</th>
                                <th>Confirmado por</th>
                                <th>Estado</th>
                            </tr>
                        </thead>
                        <tbody>${rows}${totalesRow}</tbody>
                    </table>
                </div>
            `;
        } catch (err) {
            body.innerHTML = '<p class="table-empty">Error de red al cargar los pagos de la orden.</p>';
            console.error(err);
        }
    }

    function cerrarModalPagosOrden() {
        const modal = document.getElementById("modal-pagos-orden");
        if (modal) modal.style.display = "none";
    }

    window.abrirModalPagosOrden = abrirModalPagosOrden;
    window.cerrarModalPagosOrden = cerrarModalPagosOrden;

    // Form submit handlers for new discount panels
    const recompraForm = document.getElementById("recompra-form");
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    const prontoPagoForm = document.getElementById("pronto-pago-form");
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    // NOTA: existía un segundo listener duplicado de promoForm.submit aquí
    // (mismos campos, mismo endpoint) -- cada submit creaba DOS reglas de
    // promoción. Eliminado; el listener real (más completo, con contador de
    // productos) está más abajo junto a loadExclusiones.

    const productoPromoForm = document.getElementById("producto-promo-form");
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    const diferencialForm = document.getElementById("diferencial-form");
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    // --- Tab 3: Configuration Panels ---
    async function loadConfigData() {
        const loaders = [
            loadTasasPromedios,
            loadProntoPago,
            loadRecompra,
            loadProductoPromo,
            loadDiferencial,
            loadDiasCredito,
            loadParametrosClasificacionIndustrial,
            loadVendedores,
            loadClasificacionClientes,
            loadTasas,
            loadFeriados,
            populateBrandsAndCategories,
            loadCategoriaArbolYPresentaciones,
            loadDescuentosMarca,
            loadDescuentosVolumen,
            loadPromociones,
            loadExclusiones,
            loadListasPrecio,
            loadPricelistMapeo,
            loadOdooProductos,
            loadClientesAuditoria,
            loadSettingsMeta
        ];
        // Cada loader pega a un endpoint independiente y pinta su propia
        // sección del DOM -- no comparten estado entre sí, así que corrían
        // en serie sin necesidad (Fase 5 del audit de rendimiento, agosto
        // 2026): 19 round-trips uno detrás del otro podían tardar varios
        // segundos en abrir Configuración. Promise.allSettled preserva el
        // aislamiento de errores por loader (uno que falla no frena a los
        // demás) que ya tenía el try/catch secuencial.
        const resultados = await Promise.allSettled(
            loaders.filter((fn) => typeof fn === "function").map((fn) => fn())
        );
        resultados.forEach((r, i) => {
            if (r.status === "rejected") {
                console.error(`Error ejecutando ${loaders[i].name || 'loader'}:`, r.reason);
            }
        });
    }

    function _actualizarBadgeModoAcumulacionUI(modo) {
        const badge = document.getElementById("ru-modo-acumulacion-badge");
        if (!badge) return;
        const esAditivo = String(modo || "").trim().toLowerCase() === "aditivo";
        badge.textContent = esAditivo
            ? "➕ Acumulación: Suma Aditiva · Unifica Precio + %"
            : "🔗 Acumulación: Efecto Cascada · Unifica Precio + %";
        badge.style.background = esAditivo ? "#e0f2fe" : "#dcfce7";
        badge.style.color = esAditivo ? "#0369a1" : "#166534";
    }

    // Load general Settings meta variables
    async function loadSettingsMeta() {
        try {
            const res = await fetch("/api/config/meta");
            if (res.ok) {
                const data = await res.json();
                if (cfgMetaDays) cfgMetaDays.value = data.cash_window_business_days || 3;
                if (cfgMetaRecompra) cfgMetaRecompra.value = data.descuento_recompra || 0.05;
                if (cfgMetaMarcaFallback) cfgMetaMarcaFallback.value = data.marca_fallback || "GLOBAL OIL";
                if (cfgMetaAjusteIndustrial) cfgMetaAjusteIndustrial.value = data.fallback_industrial_ajuste_pct || 0.04;
                if (cfgMetaUmbralLitrosIndustrial) cfgMetaUmbralLitrosIndustrial.value = data.umbral_litros_clasificacion_industrial || 18.92;
                const selAcum = document.getElementById("cfg-meta-modo-acumulacion");
                const modoAc = String(data.modo_acumulacion_descuentos || "cascada").trim().toLowerCase();
                if (selAcum) selAcum.value = modoAc === "aditivo" ? "aditivo" : "cascada";
                _actualizarBadgeModoAcumulacionUI(modoAc);
            }
        } catch (err) {
            console.error("Error loading settings meta:", err);
        }
    }

    // Save global settings variables
    if (settingsForm) {
        settingsForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const selAcum = document.getElementById("cfg-meta-modo-acumulacion");
            const modoAcVal = selAcum ? selAcum.value : "cascada";
            const payload = {
                cash_window_business_days: parseInt(cfgMetaDays.value),
                descuento_recompra: parseFloat(cfgMetaRecompra.value),
                marca_fallback: (cfgMetaMarcaFallback?.value || "GLOBAL OIL").trim(),
                fallback_industrial_ajuste_pct: parseFloat(cfgMetaAjusteIndustrial?.value || "0.04"),
                umbral_litros_clasificacion_industrial: parseFloat(cfgMetaUmbralLitrosIndustrial?.value || "18.92"),
                modo_acumulacion_descuentos: modoAcVal,
            };

            try {
                const res = await fetch("/api/config/meta", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload)
                });

                if (res.ok) {
                    alert("✅ Ajustes generales del motor guardados correctamente en Google Sheets.");
                    loadSettingsMeta();
                } else {
                    alert("❌ Error al guardar los ajustes.");
                }
            } catch (err) {
                alert("❌ Error de red al guardar ajustes.");
                console.error(err);
            }
        });
    }

    async function loadTasas() {
        if (!tasasTableBody) return;
        try {
            tasasTableBody.innerHTML = '<tr><td colspan="4" class="table-empty">Cargando tasas...</td></tr>';
            const res = await fetch("/api/config/tasas");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    tasasTableBody.innerHTML = '<tr><td colspan="4" class="table-empty">No hay tasas registradas.</td></tr>';
                    return;
                }
                
                tasasTableBody.innerHTML = "";
                data.forEach(t => {
                    const row = document.createElement("tr");
                    const diffBs = t.diferencia_bs !== undefined ? t.diferencia_bs : (t.tasa_binance - t.tasa_bcv);
                    const diffPct = t.diferencia_pct !== undefined ? t.diferencia_pct : (t.tasa_binance > 0 ? ((diffBs / t.tasa_binance) * 100) : 0);
                    row.innerHTML = `
                        <td>${t.timestamp}</td>
                        <td><strong>${t.tasa_bcv.toFixed(4)} Bs</strong></td>
                        <td><strong>${t.tasa_binance.toFixed(4)} Bs</strong></td>
                        <td><strong style="color: #d97706">+Bs. ${diffBs.toFixed(2)} (${diffPct.toFixed(1)}%)</strong></td>
                    `;
                    tasasTableBody.appendChild(row);
                });
            }
        } catch (err) {
            console.error(err);
        }
    }

    // Sync Odoo currency rates trigger
    if (btnSyncOdooRates) {
        btnSyncOdooRates.addEventListener("click", async () => {
            btnSyncOdooRates.disabled = true;
            btnSyncOdooRates.textContent = "Sincronizando...";
            try {
                const res = await fetch("/api/config/tasas/sync-odoo", { method: "POST" });
                if (res.ok) {
                    const data = await res.json();
                    alert(`✅ ${data.message}`);
                    loadTasas();
                } else {
                    alert("❌ Error al sincronizar tasas de Odoo.");
                }
            } catch (err) {
                alert("❌ Error de red al sincronizar tasas.");
                console.error(err);
            } finally {
                btnSyncOdooRates.disabled = false;
                btnSyncOdooRates.textContent = "🔄 Sincronizar Odoo";
            }
        });
    }

    // --- Load Rates Averages & Differential ---
    async function loadTasasPromedios() {
        try {
            const res = await fetch("/api/config/tasas-promedios");
            if (res.ok) {
                const d = await res.json();
                const bcvLbl = document.getElementById("lbl-rate-bcv-actual");
                const vigLbl = document.getElementById("lbl-rate-binance-vigente");
                const mLbl = document.getElementById("lbl-rate-binance-manana");
                const tLbl = document.getElementById("lbl-rate-binance-tarde");
                const dLbl = document.getElementById("lbl-rate-binance-diario");
                const diffLbl = document.getElementById("lbl-rate-diferencial-pct");

                if (bcvLbl) bcvLbl.textContent = d.tasa_bcv_actual ? `Bs. ${d.tasa_bcv_actual.toFixed(2)}` : "-";
                if (vigLbl) vigLbl.textContent = d.tasa_binance_vigente ? `Bs. ${d.tasa_binance_vigente.toFixed(2)}` : "-";
                if (mLbl) mLbl.textContent = d.tasa_binance_manana ? `Bs. ${d.tasa_binance_manana.toFixed(2)}` : "N/A";
                if (tLbl) tLbl.textContent = d.tasa_binance_tarde ? `Bs. ${d.tasa_binance_tarde.toFixed(2)}` : "N/A";
                if (dLbl) dLbl.textContent = d.tasa_binance_diario ? `Bs. ${d.tasa_binance_diario.toFixed(2)}` : "N/A";
                if (diffLbl) diffLbl.textContent = `${d.diferencial_bcv_binance_pct.toFixed(2)}%`;
            }
        } catch (err) {
            console.error("Error loading tasas promedios:", err);
        }
    }

    // Helper for interactive toggle switch
    async function toggleRuleActive(tabla, reglaId, newActive) {
        try {
            const res = await fetch("/api/config/toggle-descuento", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tabla: tabla, regla_id: reglaId, activo: newActive })
            });
            if (res.ok) {
                if (window.loadReglasConsolidadas) window.loadReglasConsolidadas();
            } else {
                alert("❌ Error al cambiar estado de la regla.");
            }
        } catch (err) {
            console.error("Error toggling rule:", err);
        }
    }
    window.toggleReglaActiva = toggleRuleActive;

    window.eliminarRegla = async function(tabla, reglaId) {
        if (!confirm(`⚠️ ¿Estás seguro de que deseas ELIMINAR permanentemente la regla ${reglaId}?`)) return;
        try {
            const res = await fetch("/api/config/eliminar-descuento", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tabla: tabla, regla_id: reglaId })
            });
            const data = await res.json();
            if (res.ok) {
                alert("🗑️ " + (data.message || "Regla eliminada permanentemente."));
                if (window.loadReglasConsolidadas) window.loadReglasConsolidadas();
                if (window.loadDescuentosVolumen) window.loadDescuentosVolumen();
                if (window.loadDescuentosProntoPago) window.loadDescuentosProntoPago();
                if (window.loadRecompra) window.loadRecompra();
                if (window.loadDescuentosProducto) window.loadDescuentosProducto();
                if (window.loadDescuentosDiferencial) window.loadDescuentosDiferencial();
            } else {
                alert("❌ Error: " + (data.detail || "No se pudo eliminar la regla."));
            }
        } catch (err) {
            console.error("Error eliminando regla:", err);
            alert("❌ Error de red al eliminar la regla.");
        }
    };

    // --- Load Pronto Pago Rules ---
    async function loadProntoPago() {
        const tbody = document.getElementById("pronto-pago-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando pronto pago...</td></tr>';
            const res = await fetch("/api/config/descuentos-pronto-pago");
            if (res.ok) {
                const rules = await res.json();
                if (rules.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay reglas de pronto pago.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                rules.forEach(r => tbody.appendChild(renderStandardRuleRow(r, "DescuentosProntoPago")));
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Error al cargar pronto pago.</td></tr>';
        }
    }
    window.loadDescuentosProntoPago = loadProntoPago;

    // --- Load Recompra Rules ---
    async function loadRecompra() {
        const tbody = document.getElementById("recompra-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando reglas de recompra...</td></tr>';
            const res = await fetch("/api/config/descuentos-recompra");
            if (res.ok) {
                const rules = await res.json();
                if (rules.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay reglas de recompra.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                rules.forEach(r => tbody.appendChild(renderStandardRuleRow(r, "DescuentosRecompra")));
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Error al cargar recompra.</td></tr>';
        }
    }
    window.loadRecompra = loadRecompra;

    // --- Load Producto Promo Rules ---
    async function loadProductoPromo() {
        const tbody = document.getElementById("producto-promo-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando promociones de productos...</td></tr>';
            const res = await fetch("/api/config/descuentos-producto");
            if (res.ok) {
                const rules = await res.json();
                if (rules.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay promociones por producto.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                rules.forEach(r => tbody.appendChild(renderStandardRuleRow(r, "DescuentosProducto")));
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Error al cargar promociones de producto.</td></tr>';
        }
    }
    window.loadDescuentosProducto = loadProductoPromo;

    // --- Load Diferencial Rules ---
    async function loadDiferencial() {
        const tbody = document.getElementById("diferencial-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando reglas de diferencial...</td></tr>';
            const res = await fetch("/api/config/descuentos-diferencial-cambiario");
            if (res.ok) {
                const rules = await res.json();
                if (rules.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay reglas de diferencial cambiario.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                rules.forEach(r => tbody.appendChild(renderStandardRuleRow(r, "DescuentosDiferencialCambiario")));
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Error al cargar diferencial cambiario.</td></tr>';
        }
    }
    window.loadDescuentosDiferencial = loadDiferencial;

    const diasCreditoForm = document.getElementById("dias-credito-form");
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    async function loadDiasCredito() {
        const tbody = document.getElementById("dias-credito-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Cargando reglas de días de crédito...</td></tr>';
            const res = await fetch("/api/config/dias-credito-volumen");
            if (res.ok) {
                const rules = await res.json();
                if (rules.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No hay reglas de días de crédito.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                rules.forEach(r => {
                    const tr = document.createElement("tr");
                    const tramo = `${r.litros_minimo}L - ${r.litros_maximo != null ? r.litros_maximo + 'L' : 'sin tope'}`;
                    tr.innerHTML = `
                        <td><strong>${r.regla_id}</strong></td>
                        <td>${tramo}</td>
                        <td>${r.dias_credito_max}</td>
                        <td><small>${r.descripcion || ''}</small></td>
                        <td>${r.activo ? '<span class="state-badge" style="background:#dcfce7;color:#15803d;">Activo</span>' : '<span class="state-badge" style="background:#fee2e2;color:#991b1b;">Inactivo</span>'}</td>
                    `;
                    tbody.appendChild(tr);
                });
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="5" class="table-empty">Error al cargar reglas de días de crédito.</td></tr>';
        }
    }
    window.loadDiasCredito = loadDiasCredito;

    // --- Vendedores / Clasificación de Clientes (item 6, clasificación
    // Comercial/Industrial) --------------------------------------------
    let _vendedoresCache = [];
    let _clasifClientesCache = [];

    function _renderVendedores(filtro) {
        const tbody = document.getElementById("vendedores-table-body");
        if (!tbody) return;
        const f = (filtro || "").trim().toLowerCase();
        const filas = _vendedoresCache.filter(v =>
            !f || v.vendedor_email.toLowerCase().includes(f) || (v.nombre || "").toLowerCase().includes(f)
        );
        if (filas.length === 0) {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Sin vendedores que coincidan.</td></tr>';
            return;
        }
        tbody.innerHTML = "";
        filas.forEach(v => {
            const tr = document.createElement("tr");
            tr.innerHTML = `
                <td><strong>${v.vendedor_email}</strong></td>
                <td>${v.nombre || ''}</td>
                <td><label style="display:flex;align-items:center;gap:0.4rem;cursor:pointer;">
                    <input type="checkbox" data-vendedor="${v.vendedor_email}" ${v.es_industrial ? 'checked' : ''}>
                    Industrial
                </label></td>
            `;
            tbody.appendChild(tr);
        });
        tbody.querySelectorAll("input[data-vendedor]").forEach(cb => {
            cb.addEventListener("change", async () => {
                const email = cb.dataset.vendedor;
                const v = _vendedoresCache.find(x => x.vendedor_email === email);
                try {
                    const res = await fetch("/api/config/vendedores", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            vendedor_email: email,
                            nombre: v ? v.nombre : "",
                            es_industrial: cb.checked
                        })
                    });
                    if (!res.ok) throw new Error("HTTP " + res.status);
                    if (v) v.es_industrial = cb.checked;
                } catch (err) {
                    alert("❌ No se pudo actualizar " + email + ": " + err.message);
                    cb.checked = !cb.checked;
                }
            });
        });
    }

    async function loadVendedores() {
        const tbody = document.getElementById("vendedores-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Cargando vendedores...</td></tr>';
            const res = await fetch("/api/config/vendedores");
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            _vendedoresCache = data.vendedores || [];
            const search = document.getElementById("vendedores-search");
            if (search && !search.dataset.listenerAttached) {
                search.addEventListener("input", () => _renderVendedores(search.value));
                search.dataset.listenerAttached = "true";
            }
            _renderVendedores(search ? search.value : "");
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Error al cargar vendedores.</td></tr>';
        }
    }
    window.loadVendedores = loadVendedores;

    function _renderClasificacionClientes(filtro) {
        const tbody = document.getElementById("clasificacion-clientes-table-body");
        if (!tbody) return;
        const f = (filtro || "").trim().toLowerCase();
        const filas = _clasifClientesCache.filter(c =>
            !f || (c.nombre || "").toLowerCase().includes(f) || c.cliente_id.toLowerCase().includes(f)
        );
        if (filas.length === 0) {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Sin clientes que coincidan.</td></tr>';
            return;
        }
        tbody.innerHTML = "";
        filas.slice(0, 200).forEach(c => {
            const tr = document.createElement("tr");
            const marcado = c.marcado_por ? `<small>${c.marcado_por}${c.motivo ? ' — ' + c.motivo : ''}</small>` : '';
            tr.innerHTML = `
                <td><strong>${c.nombre}</strong><div style="font-size:0.7rem;opacity:0.7">${c.cliente_id}</div></td>
                <td><input type="checkbox" data-cliente="${c.cliente_id}" ${c.es_industrial ? 'checked' : ''}></td>
                <td>${marcado}</td>
            `;
            tbody.appendChild(tr);
        });
        if (filas.length > 200) {
            const tr = document.createElement("tr");
            tr.innerHTML = `<td colspan="3" class="table-empty">... y ${filas.length - 200} más. Refina la búsqueda.</td>`;
            tbody.appendChild(tr);
        }
        tbody.querySelectorAll("input[data-cliente]").forEach(cb => {
            cb.addEventListener("change", async () => {
                const clienteId = cb.dataset.cliente;
                let motivo = "";
                if (cb.checked) {
                    motivo = prompt(`¿Por qué ${clienteId} es un cliente industrial?`, "") || "";
                    if (motivo === null) { cb.checked = false; return; }
                }
                try {
                    const res = await fetch("/api/config/clasificacion-cliente", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ cliente_id: clienteId, es_industrial: cb.checked, motivo })
                    });
                    if (!res.ok) throw new Error("HTTP " + res.status);
                    loadClasificacionClientes();
                } catch (err) {
                    alert("❌ No se pudo actualizar " + clienteId + ": " + err.message);
                    cb.checked = !cb.checked;
                }
            });
        });
    }

    async function loadClasificacionClientes() {
        const tbody = document.getElementById("clasificacion-clientes-table-body");
        if (!tbody) return;
        try {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Cargando clientes...</td></tr>';
            const res = await fetch("/api/config/clasificacion-clientes");
            if (!res.ok) throw new Error("HTTP " + res.status);
            const data = await res.json();
            _clasifClientesCache = data.clientes || [];
            const search = document.getElementById("clasificacion-clientes-search");
            if (search && !search.dataset.listenerAttached) {
                search.addEventListener("input", () => _renderClasificacionClientes(search.value));
                search.dataset.listenerAttached = "true";
            }
            _renderClasificacionClientes(search ? search.value : "");
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="3" class="table-empty">Error al cargar clientes.</td></tr>';
        }
    }
    window.loadClasificacionClientes = loadClasificacionClientes;

    window.actualizarResumenCriteriosIndustrialUI = function () {
        const resBox = document.getElementById("cfg-ind-live-resumen");
        const selMin = document.getElementById("cfg-ind-criterios-minimos");
        const inpUmb = document.getElementById("cfg-ind-umbral-litros");
        const cCli = document.getElementById("cfg-ind-usar-cliente");
        const cVen = document.getElementById("cfg-ind-usar-vendedor");
        const cLis = document.getElementById("cfg-ind-usar-lista");
        const cVol = document.getElementById("cfg-ind-usar-volumen");
        if (!resBox || !selMin) return;

        const umb = parseFloat(inpUmb ? inpUmb.value : "18.92") || 18.92;
        const nombres = [];
        if (!cCli || cCli.checked) nombres.push("Cliente marcado Industrial");
        if (!cVen || cVen.checked) nombres.push("Vendedor marcado Industrial");
        if (!cLis || cLis.checked) nombres.push("Lista Industrial");
        if (!cVol || cVol.checked) nombres.push(`Litros Industriales ≥ ${umb.toFixed(2)} L`);

        const totalHabilitados = nombres.length;
        Array.from(selMin.options).forEach((opt) => {
            const v = parseInt(opt.value, 10);
            opt.disabled = totalHabilitados > 0 && v > totalHabilitados;
        });
        let minReq = parseInt(selMin.value, 10) || 2;
        if (totalHabilitados > 0 && minReq > totalHabilitados) {
            minReq = totalHabilitados;
            selMin.value = String(minReq);
        }

        if (totalHabilitados === 0) {
            resBox.style.background = "#fef2f2";
            resBox.style.borderColor = "#fecaca";
            resBox.style.color = "#991b1b";
            resBox.innerHTML = "⚠️ <strong>Sin flags seleccionados:</strong> ningún cliente/orden calificará como Industrial (todos se evaluarán como <strong>👤 Comerciales</strong>).";
        } else {
            resBox.style.background = "#ecfdf5";
            resBox.style.borderColor = "#a7f3d0";
            resBox.style.color = "#065f46";
            resBox.innerHTML = `✅ <strong>Regla activa:</strong> evaluando <strong>${totalHabilitados}</strong> flag${totalHabilitados === 1 ? "" : "s"} (${nombres.join(" · ")}); califica como <strong>🏭 Industrial</strong> al cumplir <strong>al menos ${minReq} de ${totalHabilitados}</strong> (si cumple menos: <strong>👤 Comercial</strong>).`;
        }
    };

    async function loadParametrosClasificacionIndustrial() {
        const card = document.getElementById("clasificacion-industrial-params-card");
        if (!card) return;
        try {
            const res = await fetch("/api/config/clasificacion-industrial-parametros");
            if (!res.ok) return;
            const d = await res.json();
            const selMin = document.getElementById("cfg-ind-criterios-minimos");
            const inpUmb = document.getElementById("cfg-ind-umbral-litros");
            const cCli = document.getElementById("cfg-ind-usar-cliente");
            const cVen = document.getElementById("cfg-ind-usar-vendedor");
            const cLis = document.getElementById("cfg-ind-usar-lista");
            const cVol = document.getElementById("cfg-ind-usar-volumen");
            if (selMin && d.criterios_minimos != null) selMin.value = String(d.criterios_minimos);
            if (inpUmb && d.umbral_litros != null) inpUmb.value = String(d.umbral_litros);
            if (cfgMetaUmbralLitrosIndustrial && d.umbral_litros != null) {
                cfgMetaUmbralLitrosIndustrial.value = String(d.umbral_litros);
            }
            if (cCli) cCli.checked = d.usar_cliente !== false;
            if (cVen) cVen.checked = d.usar_vendedor !== false;
            if (cLis) cLis.checked = d.usar_lista !== false;
            if (cVol) cVol.checked = d.usar_volumen !== false;
            if (d.modo_acumulacion) _actualizarBadgeModoAcumulacionUI(d.modo_acumulacion);
            const rs = d.resumen_senales || {};
            const stCli = document.getElementById("cfg-ind-stat-clientes");
            const stVen = document.getElementById("cfg-ind-stat-vendedores");
            const stLis = document.getElementById("cfg-ind-stat-listas");
            if (stCli) stCli.textContent = `(${rs.clientes_marcados_industrial || 0} clientes marcados hoy)`;
            if (stVen) stVen.textContent = `(${rs.vendedores_marcados_industrial || 0} vendedores marcados hoy)`;
            if (stLis) stLis.textContent = `(${rs.listas_marcadas_industrial || 0} listas industriales activas)`;
            window.actualizarResumenCriteriosIndustrialUI();
        } catch (err) {
            console.error("Error cargando parámetros de clasificación industrial:", err);
        }
    }
    window.loadParametrosClasificacionIndustrial = loadParametrosClasificacionIndustrial;

    window.guardarParametrosClasificacionIndustrial = async function() {
        const msg = document.getElementById("cfg-ind-params-msg");
        const selMin = document.getElementById("cfg-ind-criterios-minimos");
        const inpUmb = document.getElementById("cfg-ind-umbral-litros");
        const cCli = document.getElementById("cfg-ind-usar-cliente");
        const cVen = document.getElementById("cfg-ind-usar-vendedor");
        const cLis = document.getElementById("cfg-ind-usar-lista");
        const cVol = document.getElementById("cfg-ind-usar-volumen");
        if (msg) { msg.textContent = "Guardando..."; msg.style.color = "#475569"; }
        try {
            const payload = {
                criterios_minimos: parseInt(selMin ? selMin.value : "2", 10) || 2,
                umbral_litros: parseFloat(inpUmb ? inpUmb.value : "18.92") || 18.92,
                usar_cliente: cCli ? Boolean(cCli.checked) : true,
                usar_vendedor: cVen ? Boolean(cVen.checked) : true,
                usar_lista: cLis ? Boolean(cLis.checked) : true,
                usar_volumen: cVol ? Boolean(cVol.checked) : true,
            };
            const res = await fetch("/api/config/clasificacion-industrial-parametros", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || ("HTTP " + res.status));
            if (msg) {
                msg.textContent = "✓ Parámetros guardados. Recalcula el motor para aplicarlos a toda la cartera.";
                msg.style.color = "#059669";
            }
            loadParametrosClasificacionIndustrial();
        } catch (err) {
            if (msg) {
                msg.textContent = "✕ " + (err.message || "No se pudo guardar");
                msg.style.color = "#dc2626";
            }
        }
    };

    async function loadFeriados() {
        try {
            feriadosTableBody.innerHTML = '<tr><td colspan="3" class="table-empty">Cargando feriados...</td></tr>';
            const res = await fetch("/api/config/feriados");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    feriadosTableBody.innerHTML = '<tr><td colspan="3" class="table-empty">No hay feriados registrados.</td></tr>';
                    return;
                }
                
                feriadosTableBody.innerHTML = "";
                data.forEach(f => {
                    const row = document.createElement("tr");
                    row.innerHTML = `
                        <td><strong>${f.fecha}</strong></td>
                        <td>${f.descripcion}</td>
                        <td><span class="state-badge">${f.tipo}</span></td>
                    `;
                    feriadosTableBody.appendChild(row);
                });
            }
        } catch (err) {
            console.error(err);
        }
    }

    // Populate Brands and Categories from Odoo in discount registration dropdowns
    async function populateBrandsAndCategories() {
        try {
            // Prefijos de los 5 formularios de reglas de descuento que usan
            // checkboxes M2M de marca (antes harcodeados en el HTML).
            // "dif" (Diferencial Cambiario) no tiene marca/categoría -- se
            // calcula por abono, no por producto/línea (ver panel-header).
            const prefixes = ["rec", "pp", "vol", "promo", "prod"];

            const fillM2MBox = (selectorClass, values, valueToLabel) => {
                const inputs = document.querySelectorAll(selectorClass);
                if (inputs.length === 0) return;
                // inputs[0].parentElement es el <label> de ESE checkbox, no el
                // div contenedor de todo el grupo -- usar ese parent hacía que
                // el HTML nuevo quedara anidado dentro del primer <label> viejo
                // (checkboxes desalineados) y dejaba los demás labels viejos
                // (ej. "SINOCO", "Todas (*)") sueltos sin reemplazar
                // (duplicados). closest("div") sube hasta el div contenedor real.
                const parent = inputs[0].closest("div");
                if (!parent) return;
                const currentChecked = Array.from(inputs).filter(i => i.checked).map(i => i.value);
                const elClass = selectorClass.replace(".", "");
                let html = values.map(v => {
                    const checked = currentChecked.includes(v) ? "checked" : "";
                    return `<label><input type="checkbox" class="${elClass}" value="${v}" ${checked}> ${valueToLabel ? valueToLabel(v) : v}</label>`;
                }).join(" ");
                const isTodasChecked = currentChecked.includes("*") || currentChecked.length === 0;
                html += ` <label><input type="checkbox" class="${elClass}" value="*" ${isTodasChecked ? "checked" : ""}> Todas (*)</label>`;
                parent.innerHTML = html;
            };

            // Fetch brands (ya vivas desde Odoo — product.brand)
            const bRes = await fetch("/api/odoo/marcas");
            if (bRes.ok) {
                const brands = await bRes.json();
                prefixes.forEach(p => fillM2MBox(`.m2m-${p}-marca`, brands));
            }

            // Fetch products for product promo multiselect
            const pRes = await fetch("/api/odoo/productos");
            if (pRes.ok) {
                const prods = await pRes.json();
                const prodSel = document.getElementById("cfg-prod-select");
                if (prodSel) {
                    prodSel.innerHTML = "";
                    prods.forEach(p => {
                        const opt = document.createElement("option");
                        const code = (p.ref_interna && p.ref_interna !== "N/A") ? p.ref_interna : (p.default_code || p.id);
                        const name = p.nombre || p.name || `Producto ${p.id}`;
                        opt.value = code;
                        opt.textContent = `[${code}] ${name}`;
                        prodSel.appendChild(opt);
                    });
                }
            }
        } catch (err) {
            console.error("Error populating dropdowns:", err);
        }
    }

    async function loadDescuentosMarca() {
        if (!descuentosTableBody) return;
        try {
            descuentosTableBody.innerHTML = '<tr><td colspan="9" class="table-empty">Cargando descuentos...</td></tr>';
            const res = await fetch("/api/config/descuentos-marca");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    descuentosTableBody.innerHTML = '<tr><td colspan="9" class="table-empty">No hay reglas registradas.</td></tr>';
                    return;
                }

                descuentosTableBody.innerHTML = "";
                data.forEach(r => {
                    const row = document.createElement("tr");
                    const listasText = formatListasDisplay(r.listas_aplicables);
                    row.innerHTML = `
                        <td><strong>${r.regla_id}</strong></td>
                        <td>${r.marca}</td>
                        <td>${r.categoria}</td>
                        <td><span class="state-badge">${r.tipo_descuento}</span></td>
                        <td><strong>${(r.porcentaje * 100).toFixed(2)}%</strong></td>
                        <td>${r.vigencia_desde || 'N/A'}</td>
                        <td>${r.vigencia_hasta || 'N/A'}</td>
                        <td><span class="state-badge" style="background:#f3f4f6; color:#374151;">${listasText}</span></td>
                        <td><span class="semaphore ${r.activo ? 'verde' : 'rojo'}">${r.activo ? 'Activo' : 'Inactivo'}</span></td>
                    `;
                    descuentosTableBody.appendChild(row);
                });
            }
        } catch (err) {
            console.error(err);
        }
    }

    async function loadListasPrecio() {
        if (!listasPrecioTableBody) return;
        try {
            listasPrecioTableBody.innerHTML = '<tr><td colspan="6" class="table-empty">Cargando listas de precios de Odoo...</td></tr>';
            // Añadir timestamp para evitar que el browser cachee la respuesta
            const res = await fetch(`/api/config/listas-precio?_t=${Date.now()}`);
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    listasPrecioTableBody.innerHTML = '<tr><td colspan="6" class="table-empty">No hay listas de precios en Odoo.</td></tr>';
                    return;
                }

                listasPrecioTableBody.innerHTML = "";
                data.forEach(pl => {
                    const row = document.createElement("tr");

                    // Usar fechas pre-calculadas del servidor (más precisas que buscar en reglas)
                    const startVal = pl.fecha_desde || "N/A";
                    const endVal = pl.fecha_hasta || "N/A";

                    row.innerHTML = `
                        <td><strong>#${pl.id}</strong></td>
                        <td>${pl.name}</td>
                        <td><strong>${pl.moneda}</strong></td>
                        <td><span class="semaphore ${pl.active ? 'verde' : 'rojo'}">${pl.active ? 'Vigente' : 'Archivado'}</span></td>
                        <td><strong>${pl.reglas.length} reglas</strong></td>
                        <td>Desde: ${startVal} / Hasta: ${endVal}</td>
                    `;
                    listasPrecioTableBody.appendChild(row);
                });
            }
        } catch (err) {
            listasPrecioTableBody.innerHTML = '<tr><td colspan="6" class="table-empty">Error de red al cargar listas de precios.</td></tr>';
            console.error(err);
        }
    }

    // Load Odoo Product catalog with USD & VES pricelists prices & litros (Public price removed)
    async function loadOdooProductos() {
        if (!productosTableBody) return;
        try {
            productosTableBody.innerHTML = '<tr><td colspan="5" class="table-empty">Cargando catálogo de productos Odoo...</td></tr>';
            const res = await fetch("/api/odoo/productos");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    productosTableBody.innerHTML = '<tr><td colspan="5" class="table-empty">No hay productos disponibles.</td></tr>';
                    return;
                }

                productosTableBody.innerHTML = "";
                data.forEach(p => {
                    const row = document.createElement("tr");
                    const fmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);
                    
                    row.innerHTML = `
                        <td><strong>${p.ref_interna}</strong></td>
                        <td>${p.nombre}</td>
                        <td><strong>${p.litros ? p.litros.toFixed(2) : "0.00"} L</strong></td>
                        <td><strong style="color: #059669">${fmt(p.precio_usd)}</strong></td>
                        <td><strong style="color: #d97706">${fmt(p.precio_ves_usd)}</strong></td>
                    `;
                    productosTableBody.appendChild(row);
                });

                // Populate promotions products select dropdown
                if (cfgPromoProductos) {
                    cfgPromoProductos.innerHTML = '';
                    data.forEach(p => {
                        const opt = document.createElement("option");
                        // Bug real (agosto 2026): usar p.nombre/p.id aquí guardaba
                        // el NOMBRE del producto o el id de product.template (Odoo)
                        // en la regla -- ninguno de los dos coincide con
                        // LineaOrden.producto (product.product, el id real que
                        // compara el motor de descuentos) ni con el que espera el
                        // backend, dejando la regla de obsequio sin efecto nunca.
                        // ref_interna (codigo/default_code) es estable y el
                        // backend lo resuelve al producto_id correcto al guardar.
                        opt.value = p.ref_interna || p.id;
                        opt.textContent = `[${p.ref_interna || 'N/A'}] ${p.nombre}`;
                        cfgPromoProductos.appendChild(opt);
                    });
                }

                // El mismo catálogo para el formulario único.
                const selRU = document.getElementById("ru-productos");
                if (selRU) {
                    selRU.innerHTML = '';
                    data.forEach(p => {
                        const opt = document.createElement("option");
                        opt.value = p.ref_interna || p.id;
                        opt.textContent = `[${p.ref_interna || 'N/A'}] ${p.nombre}`;
                        selRU.appendChild(opt);
                    });
                }
            } else {
                productosTableBody.innerHTML = '<tr><td colspan="5" class="table-empty">No se pudieron cargar los productos desde Odoo (Servidor retornó error).</td></tr>';
            }
        } catch (err) {
            productosTableBody.innerHTML = '<tr><td colspan="5" class="table-empty">Error de red al cargar productos de Odoo.</td></tr>';
            console.error("Error al cargar productos de Odoo:", err);
        }
    }

    // Load Odoo Client Sales stats for recurrence audit
    async function loadClientesAuditoria() {
        if (!clientesAuditoriaTableBody) return;
        try {
            clientesAuditoriaTableBody.innerHTML = '<tr><td colspan="8" class="table-empty">Cargando auditoría de clientes desde Odoo...</td></tr>';
            const res = await fetch("/api/odoo/clientes-auditoria");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    clientesAuditoriaTableBody.innerHTML = '<tr><td colspan="8" class="table-empty">No hay clientes con estadísticas en Odoo.</td></tr>';
                    return;
                }

                clientesAuditoriaTableBody.innerHTML = "";
                data.forEach(c => {
                    const row = document.createElement("tr");
                    const litG = parseFloat(c.litros_global || 0).toLocaleString('es-VE', { minimumFractionDigits: 0, maximumFractionDigits: 1 });
                    const litS = parseFloat(c.litros_sinoco || 0).toLocaleString('es-VE', { minimumFractionDigits: 0, maximumFractionDigits: 1 });
                    row.innerHTML = `
                        <td><strong>#${c.id}</strong></td>
                        <td>${c.nombre}</td>
                        <td>${c.fecha_creacion}</td>
                        <td><strong style="color: #2563eb">${c.ventas_cantidad}</strong></td>
                        <td><strong style="color: #059669">${c.ventas_mes_actual || 0}</strong></td>
                        <td><span style="font-weight: 600; color: #1e293b">${litG} L</span></td>
                        <td><span style="font-weight: 600; color: #1e293b">${litS} L</span></td>
                        <td>${c.fecha_ultima_venta}</td>
                    `;
                    clientesAuditoriaTableBody.appendChild(row);
                });
            }
        } catch (err) {
            clientesAuditoriaTableBody.innerHTML = '<tr><td colspan="8" class="table-empty">Error de red al cargar clientes de Odoo.</td></tr>';
            console.error(err);
        }
    }

    // Save exchange rates
    tasaForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = {
            tasa_bcv: parseFloat(cfgTasaBcv.value),
            tasa_binance: parseFloat(cfgTasaBinance.value)
        };

        try {
            const res = await fetch("/api/config/tasas", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });

            if (res.ok) {
                alert("✅ Tasas de cambio manuales cargadas exitosamente.");
                tasaForm.reset();
                loadTasas();
            } else {
                alert("❌ Error al guardar las tasas.");
            }
        } catch (err) {
            alert("❌ Error de red al registrar tasas.");
            console.error(err);
        }
    });

    // --- Load Master Consolidated Rules Matrix ---
    async function loadReglasConsolidadas() {
        const tbody = document.getElementById("reglas-consolidadas-table-body");
        if (!tbody) return;
        tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando matriz consolidada de reglas de descuento...</td></tr>';
        try {
            const res = await fetch("/api/reglas-descuento");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    tbody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay reglas de descuento registradas.</td></tr>';
                    return;
                }
                tbody.innerHTML = "";
                data.forEach(r => {
                    const row = document.createElement("tr");
                    
                    // Format Beneficio
                    let beneficioText = "";
                    if (r.tipo_beneficio === "producto" || r.tipo_beneficio === "obsequio") {
                        beneficioText = `🎁 Obsequio (${r.campos_especiales?.productos || 'Producto'})`;
                    } else {
                        const pctVal = (parseFloat(r.porcentaje || 0) * 100).toFixed(2);
                        beneficioText = `💲 ${pctVal}%`;
                    }

                    // Format Tramo
                    const minQ = r.min_unidades !== undefined ? r.min_unidades : 0;
                    const maxQ = r.max_unidades !== undefined ? r.max_unidades : 999999;
                    const tramoText = (maxQ >= 99999) ? `>= ${minQ}` : `${minQ} a ${maxQ}`;

                    // Format Listas
                    const rawListasCons = (r.listas_aplicables !== undefined && r.listas_aplicables !== null && String(r.listas_aplicables).trim() !== "" && String(r.listas_aplicables) !== "undefined")
                        ? String(r.listas_aplicables)
                        : "*";
                    const listasText = rawListasCons === "*" ? "Todas (*)" : (rawListasCons === "LISTAS_VES" ? "Listas VES (Mapeo)" : (rawListasCons === "LISTAS_USD" ? "Listas USD (Mapeo)" : (rawListasCons === "4" ? "Lista USD (#4)" : (rawListasCons === "5" ? "Lista VES (#5)" : rawListasCons))));

                    // Format Campos Especiales
                    let espArr = [];
                    if (r.campos_especiales) {
                        for (const [k, v] of Object.entries(r.campos_especiales)) {
                            if (v !== null && v !== undefined && v !== "" && v !== 0) {
                                espArr.push(`<small style="display:block; color:var(--text-muted)"><strong>${k}:</strong> ${v}</small>`);
                            }
                        }
                    }
                    const espText = espArr.length > 0 ? espArr.join("") : "—";

                    // Format Vigencia
                    const vigText = `${r.vigencia_desde || 'N/A'}<br><small style="color:var(--text-muted)">hasta ${r.vigencia_hasta || 'Indefinida'}</small>`;

                    // Format Interactive Switch
                    const switchHtml = `
                        <label class="switch" style="position:relative; display:inline-block; width:44px; height:22px;">
                            <input type="checkbox" ${r.activo ? 'checked' : ''} onchange="window.toggleReglaActiva('${r.tabla}', '${r.regla_id}', this.checked)" style="opacity:0; width:0; height:0;">
                            <span class="slider round" style="position:absolute; cursor:pointer; top:0; left:0; right:0; bottom:0; background-color:${r.activo ? '#10b981' : '#ef4444'}; transition:.3s; border-radius:22px;"></span>
                        </label>
                        <span style="font-size:0.75rem; font-weight:600; display:block; margin-top:2px; color:${r.activo ? '#10b981' : '#ef4444'}">${r.activo ? 'ACTIVA' : 'INACTIVA'}</span>
                    `;

                    const unidadCons = r.unidad_medida || (r.tipo_regla === "volumen" ? "LITROS" : (r.tabla === "DescuentosDiferencialCambiario" || r.tipo_regla === "bcv_completo" || r.tipo_regla === "diferencial" || r.tipo_diferencial ? "USD" : "UNIDADES"));

                    row.innerHTML = `
                        <td><strong>${r.tipo_nombre}</strong><br><small style="color:var(--text-muted)">${r.regla_id}</small></td>
                        <td><span class="state-badge" style="background:#e0f2fe; color:#0369a1; font-weight:600;">${r.marca || '*'}</span></td>
                        <td><span class="state-badge" style="background:#fef3c7; color:#92400e; font-weight:600;">${r.categoria || '*'}</span></td>
                        <td><strong>${tramoText}</strong></td>
                        <td><span class="state-badge" style="background:#f3f4f6; color:#374151;">${unidadCons}</span></td>
                        <td><strong style="color:#059669">${beneficioText}</strong></td>
                        <td><span class="state-badge" style="background:#f3f4f6; color:#374151;">${listasText}</span></td>
                        <td>${vigText}</td>
                        <td>${espText}</td>
                        <td>${switchHtml}</td>
                    `;
                    tbody.appendChild(row);
                });
            }
        } catch (err) {
            tbody.innerHTML = '<tr><td colspan="10" class="table-empty">Error de red al cargar la matriz de reglas.</td></tr>';
            console.error("Error cargando reglas consolidadas:", err);
        }
    }
    window.loadReglasConsolidadas = loadReglasConsolidadas;

    window.toggleReglaActiva = async function(tabla, reglaId, activo) {
        try {
            const res = await fetch("/api/config/toggle-descuento", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ tabla: tabla, regla_id: reglaId, activo: activo })
            });
            if (res.ok) {
                loadReglasConsolidadas();
                if (window.loadRecompra) window.loadRecompra();
                if (window.loadDescuentosProntoPago) window.loadDescuentosProntoPago();
                if (window.loadDescuentosVolumen) window.loadDescuentosVolumen();
                if (window.loadPromociones) window.loadPromociones();
                if (window.loadDescuentosProducto) window.loadDescuentosProducto();
                if (window.loadDescuentosDiferencial) window.loadDescuentosDiferencial();
            } else {
                alert("❌ No se pudo actualizar el estado de la regla.");
            }
        } catch (err) {
            console.error("Error toggle regla:", err);
            alert("❌ Error de comunicación al alternar estado.");
        }
    };

    // Save custom holiday
    if (feriadoForm) {
        feriadoForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const payload = {
                fecha: cfgFeriadoFecha.value,
                descripcion: cfgFeriadoDesc.value
            };

            try {
                const res = await fetch("/api/config/feriados", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload)
                });

                if (res.ok) {
                    alert("✅ Feriado registrado correctamente en Google Sheets.");
                    feriadoForm.reset();
                    loadFeriados();
                } else {
                    alert("❌ Error al guardar el feriado.");
                }
            } catch (err) {
                alert("❌ Error de red al registrar feriado.");
                console.error(err);
            }
        });
    }

    // Save Brand Discount Rule
    // El formulario de descuento por marca ya no existe en la pagina (su id
    // `descuento-form` no esta en index.html), asi que este manejador nunca se
    // enganchaba y su POST a /api/config/descuentos-marca era inalcanzable.
    // Retirado el 11-sep-2026 con el resto de los editores viejos.

    // Promo tipo beneficio toggle
    if (cfgPromoTipoBeneficio) {
        cfgPromoTipoBeneficio.addEventListener("change", () => {
            const isProducto = cfgPromoTipoBeneficio.value === "producto";
            if (promoProductosSection) promoProductosSection.style.display = isProducto ? "" : "none";
            if (promoRegaloTipoSection) promoRegaloTipoSection.style.display = isProducto ? "" : "none";
            if (promoPorcentajeSection) promoPorcentajeSection.style.display = isProducto ? "none" : "";
        });
    }

    // Update product count display
    if (cfgPromoProductos) {
        cfgPromoProductos.addEventListener("change", () => {
            if (cfgPromoProductosCount) cfgPromoProductosCount.textContent = cfgPromoProductos.selectedOptions.length;
        });
    }

    // Buscador y contador del selector de productos del formulario único
    // -- misma mecánica que el de la promoción: filtra las <option> ya
    // cargadas sin volver a pedirlas.
    const selProdRU = document.getElementById("ru-productos");
    const buscarProdRU = document.getElementById("ru-productos-buscar");
    if (selProdRU) {
        selProdRU.addEventListener("change", () => {
            const c = document.getElementById("ru-productos-count");
            if (c) c.textContent = selProdRU.selectedOptions.length;
        });
    }
    if (buscarProdRU && selProdRU) {
        buscarProdRU.addEventListener("input", () => {
            const q = buscarProdRU.value.trim().toLowerCase();
            Array.from(selProdRU.options).forEach(opt => {
                opt.hidden = q.length > 0 && !opt.textContent.toLowerCase().includes(q);
            });
        });
    }

    // Buscador de productos en la promoción de obsequio -- filtra las
    // <option> ya cargadas por nombre/referencia sin volver a pedirlas.
    if (cfgPromoProductosBuscar && cfgPromoProductos) {
        cfgPromoProductosBuscar.addEventListener("input", () => {
            const q = cfgPromoProductosBuscar.value.trim().toLowerCase();
            Array.from(cfgPromoProductos.options).forEach(opt => {
                opt.hidden = q.length > 0 && !opt.textContent.toLowerCase().includes(q);
            });
        });
    }

    // --- Helper to extract M2M Checkbox Values ---
    function getM2MCheckedValues(parentForm, selectorClass) {
        if (!parentForm) return "*";
        const cbs = parentForm.querySelectorAll(selectorClass);
        if (!cbs || cbs.length === 0) return "*";
        const checked = Array.from(cbs).filter(cb => cb.checked).map(cb => cb.value);
        const specific = checked.filter(val => val !== "*");
        if (specific.length > 0) {
            return specific.join(",");
        }
        return "*";
    }

    // --- Categoría madre -> subcategoría -> presentación (cascada, en vivo desde Odoo) ---
    window._categoriaArbol = window._categoriaArbol || {};
    window._presentacionesOdoo = window._presentacionesOdoo || [];
    const CASCADA_PREFIJOS = ["rec", "pp", "vol", "promo", "prod", "ru"];

    function madresChecked(prefix) {
        return Array.from(document.querySelectorAll(`.m2m-${prefix}-madre:checked`)).map(cb => cb.value);
    }

    // "Todas (*)" en madre no restringe -- se expande a las madres reales
    // (Comercial/Industrial) solo para decidir qué subcategorías/
    // presentaciones mostrar, nunca se manda así al backend (eso lo maneja
    // getCategoriaCombinada, que ya trata "*" como "sin restricción").
    function madresEfectivas(prefix) {
        const checked = madresChecked(prefix);
        if (checked.length === 0) return [];
        if (checked.includes("*")) return Object.keys(window._categoriaArbol || {});
        return checked;
    }

    function subsChecked(prefix) {
        return Array.from(document.querySelectorAll(`.m2m-${prefix}-sub:checked`))
            .map(cb => cb.value)
            .filter(v => v !== "*");
    }

    function refreshSubcategorias(prefix) {
        const box = document.querySelector(`.m2m-${prefix}-sub-box`);
        if (!box) return;
        const madres = madresEfectivas(prefix);
        const prevChecked = subsChecked(prefix);
        if (madres.length === 0) {
            box.innerHTML = '<small style="color:var(--text-muted)">Elige una categoría madre arriba para ver sus subcategorías.</small>';
            return;
        }
        const subs = new Set();
        madres.forEach(m => (window._categoriaArbol[m] || []).forEach(s => subs.add(s)));
        let html = Array.from(subs).sort().map(s => {
            const checked = prevChecked.includes(s) ? "checked" : "";
            return `<label><input type="checkbox" class="m2m-${prefix}-sub" value="${s}" ${checked}> ${s}</label>`;
        }).join(" ");
        html += ` <label><input type="checkbox" class="m2m-${prefix}-sub" value="*"> Todas (*)</label>`;
        box.innerHTML = html;
        box.querySelectorAll(`.m2m-${prefix}-sub`).forEach(cb => {
            cb.addEventListener("change", () => refreshPresentaciones(prefix));
        });
    }

    function refreshPresentaciones(prefix) {
        const box = document.querySelector(`.m2m-${prefix}-pres-box`);
        if (!box) return;
        const madres = madresEfectivas(prefix);
        const subs = subsChecked(prefix);
        const prevChecked = Array.from(document.querySelectorAll(`.m2m-${prefix}-pres:checked`)).map(cb => cb.value);
        if (madres.length === 0) {
            box.innerHTML = '<small style="color:var(--text-muted)">Elige una categoría madre arriba para ver sus presentaciones.</small>';
            return;
        }
        const matches = window._presentacionesOdoo.filter(p => {
            if (!madres.includes(p.madre)) return false;
            if (subs.length > 0 && !subs.includes(p.subcategoria)) return false;
            return true;
        });
        const valores = new Set(matches.map(p => p.presentacion));
        let html;
        if (valores.size === 0) {
            html = '<small style="color:var(--text-muted)">Sin presentaciones registradas para esta selección.</small>';
        } else {
            html = Array.from(valores).sort().map(v => {
                const checked = prevChecked.includes(v) ? "checked" : "";
                return `<label><input type="checkbox" class="m2m-${prefix}-pres" value="${v}" ${checked}> ${v}</label>`;
            }).join(" ");
        }
        html += ` <label><input type="checkbox" class="m2m-${prefix}-pres" value="*"> Todas (*)</label>`;
        box.innerHTML = html;
    }

    async function loadCategoriaArbolYPresentaciones() {
        try {
            const [rArbol, rPres, rMarcas] = await Promise.all([
                fetch("/api/odoo/categorias-arbol"),
                fetch("/api/odoo/presentaciones"),
                fetch("/api/odoo/marcas"),
            ]);
            if (rArbol.ok) window._categoriaArbol = await rArbol.json();
            if (rPres.ok) window._presentacionesOdoo = await rPres.json();
            // Las marcas del catálogo de Odoo (product.brand), para que el
            // formulario único no dependa de una lista escrita a mano.
            if (rMarcas.ok) window._marcasOdoo = await rMarcas.json();
        } catch (err) {
            console.error("Error cargando árbol de categorías/presentaciones:", err);
        }
        const cajaMarcas = document.querySelector(".m2m-ru-marca-box");
        if (cajaMarcas && Array.isArray(window._marcasOdoo) && window._marcasOdoo.length) {
            const previas = Array.from(document.querySelectorAll(".m2m-ru-marca:checked")).map(c => c.value);
            cajaMarcas.innerHTML = window._marcasOdoo.map(m =>
                `<label><input type="checkbox" class="m2m-ru-marca" value="${m}" ${previas.includes(m) ? "checked" : ""}> ${m}</label>`
            ).join(" ") + ` <label><input type="checkbox" class="m2m-ru-marca" value="*" ${previas.length && !previas.includes("*") ? "" : "checked"}> Todas (*)</label>`;
        }
        CASCADA_PREFIJOS.forEach(prefix => {
            refreshSubcategorias(prefix);
            refreshPresentaciones(prefix);
            document.querySelectorAll(`.m2m-${prefix}-madre`).forEach(cb => {
                cb.addEventListener("change", () => {
                    refreshSubcategorias(prefix);
                    refreshPresentaciones(prefix);
                });
            });
        });
    }
    window.loadCategoriaArbolYPresentaciones = loadCategoriaArbolYPresentaciones;

    // Combina madre + subcategoría + presentación elegidos en el campo
    // `categoria` (CSV) que ya consume el motor (_match_categoria hace OR
    // contra categoria/categoria_madre/subcategoria/presentacion). Si se
    // eligió subcategoría/presentación (más específico), NO se agrega la
    // madre también -- agregarla ampliaría el match a TODA la madre y
    // anularía el propósito de elegir algo más específico.
    function getCategoriaCombinada(form, prefix) {
        const madres = getM2MCheckedValues(form, `.m2m-${prefix}-madre`);
        const subs = getM2MCheckedValues(form, `.m2m-${prefix}-sub`);
        const pres = getM2MCheckedValues(form, `.m2m-${prefix}-pres`);
        const especificos = [];
        if (subs && subs !== "*") especificos.push(subs);
        if (pres && pres !== "*") especificos.push(pres);
        if (especificos.length > 0) return especificos.join(",");
        if (madres && madres !== "*") return madres;
        return "*";
    }

    // --- Helper to Render Standardized 10-Column Rule Row ---
    window._reglasCache = window._reglasCache || {};

    function renderStandardRuleRow(r, tabla) {
        window._reglasCache[`${tabla}::${r.regla_id}`] = r;
        const row = document.createElement("tr");
        
        let beneficioText = "";
        if (r.tipo_beneficio === "producto" || r.tipo_beneficio === "obsequio") {
            const escTxt = r.modo_escalado === "multiplo" ? ` × múltiplo` : "";
            beneficioText = `🎁 Obsequio (${r.productos || r.campos_especiales?.productos || 'Producto'}${escTxt})`;
        } else if (r.tipo_beneficio === "monto_fijo") {
            const mf = parseFloat(r.monto_fijo || r.valor || 0).toFixed(2);
            beneficioText = `💵 $${mf} USD`;
        } else {
            const val = r.porcentaje !== undefined ? r.porcentaje : (r.porcentaje_fijo !== undefined ? r.porcentaje_fijo : (r.valor !== undefined ? r.valor : 0));
            const pctVal = (parseFloat(val || 0) * 100).toFixed(2);
            beneficioText = `💲 ${pctVal}%`;
        }

        const minQ = r.min_unidades !== undefined ? r.min_unidades : (r.litros_minimo !== undefined ? r.litros_minimo : (r.compra_minima !== undefined ? r.compra_minima : 0));
        const maxQ = r.max_unidades !== undefined ? r.max_unidades : 999999;
        const tramoText = (maxQ >= 99999) ? `>= ${minQ}` : `${minQ} a ${maxQ}`;

        const rawListasStd = (r.listas_aplicables !== undefined && r.listas_aplicables !== null && String(r.listas_aplicables).trim() !== "" && String(r.listas_aplicables) !== "undefined")
            ? String(r.listas_aplicables)
            : "*";
        const listasText = formatListasDisplay(rawListasStd) + (r.listas_excluidas ? ` (sin ${r.listas_excluidas})` : "");

        let espArr = [];
        const VENTANA_PAGO_LABELS = { entrega: "Entrega", emision: "Emisión", vencimiento: "Vencimiento", no_aplica: "No aplica" };
        const vTipo = r.ventana_pago_tipo || r.campos_especiales?.ventana_pago_tipo;
        const vDias = r.ventana_pago_dias ?? r.campos_especiales?.ventana_pago_dias ?? 0;
        if (vTipo && vTipo !== "no_aplica") {
            const dTipo = r.ventana_dias_tipo === "habiles" ? "háb." : "cal.";
            espArr.push(`Ventana: ${VENTANA_PAGO_LABELS[vTipo] || vTipo} +${vDias}d (${dTipo})`);
        }
        const dPost = r.dias_max_post_pago ?? r.campos_especiales?.dias_max_post_pago ?? 0;
        if (dPost > 0) espArr.push(`Post-pago: <=${dPost}d`);
        if (r.pago_previo_moneda === "total_neto_iva") espArr.push(`Cobro: 100% Neto+IVA`);
        if (r.tipo_evaluacion || r.campos_especiales?.tipo_evaluacion) {
            const te = r.tipo_evaluacion || r.campos_especiales.tipo_evaluacion;
            const de = r.dias_evaluacion ?? r.campos_especiales?.dias_evaluacion ?? 0;
            espArr.push(te === "orden" ? "Eval: por orden" : `Eval: ${te} (${de}d)`);
        }
        if (r.solo_primera_compra || r.campos_especiales?.solo_primera_compra) espArr.push("Solo 1era compra");
        if (r.descuento_fallback) espArr.push(`Fallback: ${(parseFloat(r.descuento_fallback)*100).toFixed(2)}%`);
        if (r.regalo_tipo) espArr.push(`Modo: ${r.regalo_tipo}`);
        const monAp = r.monedas_aplicables || r.campos_especiales?.monedas_aplicables;
        if (monAp && monAp !== "*") espArr.push(`Monedas: ${monAp}`);
        if (r.aplica_a === "subtotal") {
            espArr.push("Base: Subtotal global orden (sin IVA)");
        } else {
            espArr.push("Base: Subtotal sin IVA (calificables)");
        }
        if (r.tope_usd && Number(r.tope_usd) > 0) espArr.push(`Tope: $${Number(r.tope_usd).toFixed(2)}`);
        const segCli = String(r.segmento_cliente || "*").trim().toLowerCase();
        if (segCli === "comercial") espArr.push("Cliente: Solo Comerciales");
        else if (segCli === "industrial") espArr.push("Cliente: Solo Industriales");
        if (r.productos && r.productos !== "*") espArr.push(`SKUs: ${r.productos}`);
        if (r.clientes_aplicables) espArr.push(`Clientes: ${r.clientes_aplicables}`);
        if (r.ordenes_aplicables) espArr.push(`Órdenes: ${r.ordenes_aplicables}`);
        if (r.tipo_diferencial || r.campos_especiales?.tipo_diferencial) {
            espArr.push(`Dif: ${r.tipo_diferencial || r.campos_especiales.tipo_diferencial}`);
        }

        const espText = espArr.length > 0 ? espArr.join(" | ") : "—";
        const vigText = `${r.vigencia_desde || 'N/A'}<br><small style="color:var(--text-muted)">hasta ${r.vigencia_hasta || 'Indefinida'}</small>`;

        const actionsHtml = `
            <div style="display:flex; align-items:center; gap:8px;">
                <div>
                    <label class="switch" style="position:relative; display:inline-block; width:38px; height:20px;">
                        <input type="checkbox" ${r.activo ? 'checked' : ''} onchange="window.toggleReglaActiva('${tabla}', '${r.regla_id}', this.checked)" style="opacity:0; width:0; height:0;">
                        <span class="slider round" style="position:absolute; cursor:pointer; top:0; left:0; right:0; bottom:0; background-color:${r.activo ? '#10b981' : '#ef4444'}; transition:.3s; border-radius:20px;"></span>
                    </label>
                    <span style="font-size:0.7rem; font-weight:600; display:block; text-align:center; color:${r.activo ? '#10b981' : '#ef4444'}">${r.activo ? 'ACTIVA' : 'INACTIVA'}</span>
                </div>
                <button type="button" class="btn btn-sm" onclick="window.editarRegla('${tabla}', '${r.regla_id}')" style="background:#e0f2fe; color:#0369a1; border:1px solid #7dd3fc; padding:4px 8px; border-radius:6px; font-size:0.8rem; cursor:pointer;" title="Editar esta regla en el constructor maestro">✏️</button>
                <button type="button" class="btn btn-sm" onclick="window.eliminarRegla('${tabla}', '${r.regla_id}')" style="background:#fee2e2; color:#dc2626; border:1px solid #fca5a5; padding:4px 8px; border-radius:6px; font-size:0.8rem; cursor:pointer;" title="Eliminar regla permanentemente">🗑️</button>
            </div>
        `;

        let unidadStd = r.unidad_medida;
        if (!unidadStd || String(unidadStd).trim() === "" || String(unidadStd) === "undefined") {
            const minVal = parseFloat(r.min_unidades !== undefined ? r.min_unidades : r.litros_minimo || 0);
            if (tabla === "DescuentosVolumen" || r.tipo_regla === "volumen") {
                unidadStd = (minVal >= 500 || (r.regla_id && String(r.regla_id).includes("FID_"))) ? "LITROS" : "UNIDADES";
            } else if (tabla === "DescuentosDiferencialCambiario" || r.tipo_regla === "bcv_completo" || r.tipo_diferencial) {
                unidadStd = "USD";
            } else {
                unidadStd = "UNIDADES";
            }
        }

        const esReglaDif = tabla === "DescuentosDiferencialCambiario" || r.tipo_regla === "bcv_completo" || Boolean(r.tipo_diferencial);
        const clienteSegBadge = esReglaDif
            ? ""
            : (segCli === "comercial"
                ? `<div style="margin-top:4px;"><span class="state-badge" style="background:#dbeafe; color:#1e40af; font-weight:700; font-size:0.72rem;">👤 Cliente: Comercial</span></div>`
                : (segCli === "industrial"
                    ? `<div style="margin-top:4px;"><span class="state-badge" style="background:#ccfbf1; color:#0f766e; font-weight:700; font-size:0.72rem;">🏭 Cliente: Industrial</span></div>`
                    : `<div style="margin-top:4px;"><span class="state-badge" style="background:#f1f5f9; color:#475569; font-size:0.7rem;">👥 Cliente: Todos</span></div>`));

        const subNombre = r.descripcion || r.etiqueta || r.tipo_nombre || r.nombre || tabla;
        row.innerHTML = `
            <td><strong>${r.regla_id || 'REGLA'}</strong>${r.etiqueta ? ` <span class="state-badge" style="background:#dcfce7;color:#166534;font-size:0.7rem;">${r.etiqueta}</span>` : ''}<br><small style="color:var(--text-muted)">${subNombre}</small></td>
            <td><span class="state-badge" style="background:#e0f2fe; color:#0369a1; font-weight:600;">${r.marca || '*'}</span></td>
            <td><span class="state-badge" style="background:#fef3c7; color:#92400e; font-weight:600;">📦 ${r.categoria || r.categorias_aplica || '*'}</span>${clienteSegBadge}</td>
            <td><strong>${tramoText}</strong></td>
            <td><span class="state-badge" style="background:#f3f4f6; color:#374151;">${unidadStd}</span></td>
            <td><strong style="color:#059669">${beneficioText}</strong></td>
            <td><span class="state-badge" style="background:#f3f4f6; color:#374151;">${listasText}</span></td>
            <td>${vigText}</td>
            <td><small style="color:var(--text-muted)">${espText}</small></td>
            <td>${actionsHtml}</td>
        `;
        return row;
    }

    // --- Edición de reglas existentes (antes solo se podían crear/eliminar/desactivar) ---
    function setM2MChecked(form, selectorClass, valueStr) {
        const raw = (valueStr === undefined || valueStr === null || String(valueStr).trim() === "")
            ? "*" : String(valueStr).trim();
        const values = raw.split(",").map(v => v.trim());
        form.querySelectorAll(selectorClass).forEach(cb => {
            cb.checked = values.includes(cb.value);
        });
    }

    function setFieldValue(id, value) {
        const el = document.getElementById(id);
        if (el && value !== undefined && value !== null) el.value = value;
    }

    function setEditMode(form, reglaId) {
        form.dataset.editRegla = reglaId;
        const btn = form.querySelector('button[type="submit"]');
        if (btn) {
            if (!btn.dataset.originalText) btn.dataset.originalText = btn.textContent;
            btn.textContent = `💾 Actualizar Regla ${reglaId}`;
        }
        let cancelBtn = form.querySelector(".btn-cancelar-edicion");
        if (!cancelBtn && btn) {
            cancelBtn = document.createElement("button");
            cancelBtn.type = "button";
            cancelBtn.className = "btn btn-sm btn-cancelar-edicion";
            cancelBtn.style.cssText = "margin-left:8px; background:#f3f4f6; color:#374151; border:1px solid #d1d5db; padding:8px 14px; border-radius:6px; cursor:pointer;";
            cancelBtn.textContent = "✖ Cancelar edición";
            cancelBtn.onclick = () => clearEditMode(form);
            btn.after(cancelBtn);
        }
        if (cancelBtn) cancelBtn.style.display = "inline-block";
    }

    function clearEditMode(form) {
        delete form.dataset.editRegla;
        const btn = form.querySelector('button[type="submit"]');
        if (btn && btn.dataset.originalText) btn.textContent = btn.dataset.originalText;
        const cancelBtn = form.querySelector(".btn-cancelar-edicion");
        if (cancelBtn) cancelBtn.style.display = "none";
        form.reset();
    }

    // Reconstruye la selección madre/subcategoría/presentación a partir del
    // CSV guardado en `categoria` -- infiere a qué madre pertenece cada
    // valor específico (subcategoría o presentación) cruzando contra el
    // árbol/presentaciones ya cargados, para poder marcar los checkboxes en
    // cascada al editar una regla existente.
    function prefillCategoriaCascada(form, prefix, categoriaCSV) {
        const valores = String(categoriaCSV || "*").split(",").map(v => v.trim()).filter(Boolean);
        form.querySelectorAll(`.m2m-${prefix}-madre`).forEach(cb => { cb.checked = false; });
        if (valores.length === 0 || valores.includes("*")) {
            refreshSubcategorias(prefix);
            refreshPresentaciones(prefix);
            return;
        }
        const madresDirectas = valores.filter(v => v === "Comercial" || v === "Industrial");
        const otros = valores.filter(v => !madresDirectas.includes(v));
        const madresInferidas = new Set(madresDirectas);
        otros.forEach(v => {
            Object.entries(window._categoriaArbol || {}).forEach(([madre, subs]) => {
                if (subs.includes(v)) madresInferidas.add(madre);
            });
            (window._presentacionesOdoo || []).forEach(p => {
                if (p.presentacion === v) madresInferidas.add(p.madre);
            });
        });
        form.querySelectorAll(`.m2m-${prefix}-madre`).forEach(cb => {
            cb.checked = madresInferidas.has(cb.value);
        });
        refreshSubcategorias(prefix);
        refreshPresentaciones(prefix);
        document.querySelectorAll(`.m2m-${prefix}-sub`).forEach(cb => {
            if (otros.includes(cb.value)) cb.checked = true;
        });
        document.querySelectorAll(`.m2m-${prefix}-pres`).forEach(cb => {
            if (otros.includes(cb.value)) cb.checked = true;
        });
    }

    function _aPctHumano(val, fallbackPct) {
        if (val === undefined || val === null || val === "") return fallbackPct;
        const n = Number(val);
        if (!Number.isFinite(n)) return fallbackPct;
        const pct = (n > 0 && n <= 1) ? (n * 100) : n;
        return Number(pct.toFixed(4));
    }

    window.limpiarFormularioReglaUnificada = function () {
        const form = document.getElementById("form-regla-unificada");
        if (form) {
            delete form.dataset.editRegla;
            form.reset();
        }
        const tit = document.getElementById("ru-panel-titulo");
        if (tit) tit.textContent = "⚙️ Constructor Maestro de Reglas de Descuento y Crédito";
        const btnG = document.getElementById("ru-btn-guardar");
        if (btnG) btnG.textContent = "💾 Guardar regla";
        const btnC = document.getElementById("ru-btn-cancelar-edicion");
        if (btnC) btnC.style.display = "none";
        const idIn = document.getElementById("ru-regla-id");
        if (idIn) idIn.value = "";
        const msg = document.getElementById("ru-mensaje");
        if (msg) msg.textContent = "";
        if (typeof window.cambiarTipoRegla === "function") window.cambiarTipoRegla();
    };

    window.editarRegla = function (tabla, reglaId) {
        const r = window._reglasCache[`${tabla}::${reglaId}`];
        if (!r) {
            alert("No se encontró la regla en caché -- recarga Configuración e intenta de nuevo.");
            return;
        }
        const form = document.getElementById("form-regla-unificada");
        const panel = document.getElementById("regla-unificada-panel");
        if (!form) return;

        const MAPA_TABLA_TIPO = {
            "DescuentosProntoPago": "contado",
            "DescuentosMarcaCategoria": "contado",
            "DescuentosVolumen": "volumen",
            "DescuentosRecompra": "recompra",
            "PromocionPrimeraCompra": "promocion",
            "DescuentosProducto": "producto",
            "DescuentosDiferencialCambiario": "diferencial",
            "ReglasDiasCredito": "credito",
        };
        const tipo = MAPA_TABLA_TIPO[tabla] || r.tipo_regla || "contado";
        setFieldValue("ru-tipo", tipo);
        window.cambiarTipoRegla();

        setFieldValue("ru-regla-id", r.regla_id || reglaId);
        setFieldValue("ru-etiqueta", r.etiqueta || "");
        setFieldValue("ru-descripcion", r.descripcion || r.campos_especiales?.nombre || "");
        setFieldValue("ru-desde", r.vigencia_desde || "");
        setFieldValue("ru-hasta", r.vigencia_hasta || "");
        const chkAct = document.getElementById("ru-activo");
        if (chkAct) chkAct.checked = r.activo !== false;

        setM2MChecked(form, ".m2m-ru-marca", r.marca || "*");
        prefillCategoriaCascada(form, "ru", r.categoria || r.categorias_aplica || "*");

        const uMed = String(r.unidad_medida || (tipo === "credito" ? "LITROS" : "UNIDADES")).toUpperCase();
        const uNormal = (uMed === "CAJAS") ? "UNIDADES" : uMed;
        setFieldValue("ru-unidad", uNormal);
        setFieldValue("ru-min", r.min_unidades ?? r.litros_minimo ?? r.compra_minima ?? 0);
        setFieldValue("ru-max", r.max_unidades ?? r.litros_maximo ?? 999999);

        const listasRaw = String(r.listas_aplicables || "*").trim();
        if (["*", "LISTAS_VES", "LISTAS_USD"].includes(listasRaw)) {
            setFieldValue("ru-listas", listasRaw);
            setFieldValue("ru-listas-csv", "");
        } else {
            setFieldValue("ru-listas", "*");
            setFieldValue("ru-listas-csv", listasRaw);
        }
        setFieldValue("ru-listas-excluidas", r.listas_excluidas || "");
        setFieldValue("ru-monedas-aplicables", r.monedas_aplicables || r.campos_especiales?.monedas_aplicables || "*");
        setFieldValue("ru-monedas-excluidas", r.monedas_excluidas || "");

        const reqPago = Boolean(r.requiere_pago_previo);
        const monPrev = String(r.pago_previo_moneda || "cualquiera").toLowerCase();
        setFieldValue("ru-cobertura-pago", !reqPago ? "no_requiere" : monPrev);

        const vTipo = r.ventana_pago_tipo || r.campos_especiales?.ventana_pago_tipo || "no_aplica";
        const vDias = r.ventana_pago_dias ?? r.campos_especiales?.ventana_pago_dias ?? 0;
        setFieldValue("ru-ventana-tipo", vTipo);
        setFieldValue("ru-ventana-dias", vDias);
        setFieldValue("ru-ventana-dias-tipo", r.ventana_dias_tipo || "calendario");
        setFieldValue("ru-dias-post-pago", r.dias_max_post_pago ?? r.campos_especiales?.dias_max_post_pago ?? 0);

        setFieldValue("ru-evaluacion", r.tipo_evaluacion || r.campos_especiales?.tipo_evaluacion || "orden");
        setFieldValue("ru-dias-eval", r.dias_evaluacion ?? r.campos_especiales?.dias_evaluacion ?? 30);
        setFieldValue("ru-filtro-historial", r.filtro_historial || r.campos_especiales?.filtro_historial || "todas");
        setFieldValue("ru-modo-desempate", r.modo_desempate || r.campos_especiales?.modo_desempate || "mayor_pct");

        const tBenef = r.tipo_beneficio || "descuento";
        setFieldValue("ru-tipo-beneficio", tBenef === "monto_fijo" ? "monto_fijo" : "descuento");
        setFieldValue("ru-porcentaje", _aPctHumano(r.porcentaje, 5));
        setFieldValue("ru-monto-fijo", r.monto_fijo ?? 0);
        setFieldValue("ru-aplica-a", r.aplica_a || "linea");
        setFieldValue("ru-vol-categorias-descuento", r.categorias_descuento || "");

        const prodsStr = r.productos || r.campos_especiales?.productos || "";
        const skus = String(prodsStr).split(",").map(s => s.trim()).filter(Boolean).filter(s => s !== "*");
        const selProd = document.getElementById("ru-productos");
        const matchedSkus = new Set();
        if (selProd) {
            Array.from(selProd.options).forEach(o => {
                const hit = skus.includes(o.value);
                o.selected = hit;
                if (hit) matchedSkus.add(o.value);
            });
            const cnt = document.getElementById("ru-productos-count");
            if (cnt) cnt.textContent = String(selProd.selectedOptions.length);
        }
        const unmatchedSkus = skus.filter(s => !matchedSkus.has(s));
        setFieldValue("ru-productos-csv", unmatchedSkus.join(", "));

        if (tipo === "promocion") {
            const pTipo = r.tipo_beneficio || "producto";
            setFieldValue("ru-promo-tipo-benef", pTipo);
            setFieldValue("ru-regalo", r.regalo_tipo || r.campos_especiales?.regalo_tipo || "solo_uno");
            const valPromo = pTipo === "porcentaje" ? _aPctHumano(r.valor ?? r.porcentaje, 2) : (r.valor ?? 1);
            setFieldValue("ru-valor", valPromo);
            setFieldValue("ru-compra-minima", r.compra_minima ?? r.min_unidades ?? 0);
            setFieldValue("ru-modo-escalado", r.modo_escalado || r.campos_especiales?.modo_escalado || "fijo");
            setFieldValue("ru-tope-regalo", r.tope_unidades_regalo ?? 0);
            const ciclo = r.ciclo_cliente || "";
            const solo1 = Boolean(r.solo_primera_compra ?? r.campos_especiales?.solo_primera_compra);
            setFieldValue("ru-frecuencia", ciclo === "solo_recurrentes" ? "solo_recurrentes" : (solo1 || ciclo === "solo_primera" ? "una_vez" : "recurrente"));
            setFieldValue("ru-categorias-aplica", r.categorias_aplica || r.categoria || "Comercial");
            setFieldValue("ru-categorias-descuento", r.categorias_descuento ?? "");
            setFieldValue("ru-fallback", _aPctHumano(r.descuento_fallback ?? r.campos_especiales?.descuento_fallback ?? 0, 0));
        }

        if (tipo === "diferencial") {
            setFieldValue("ru-tipo-dif", r.tipo_diferencial || r.campos_especiales?.tipo_diferencial || "fijo_35_ves_usd");
            setFieldValue("ru-tope", _aPctHumano(r.porcentaje_fijo ?? r.porcentaje, 35));
        }

        if (tipo === "credito") {
            setFieldValue("ru-dias-credito", r.dias_credito_max ?? 30);
        }

        setFieldValue("ru-segmento-cliente", r.segmento_cliente || "*");
        setFieldValue("ru-clientes-aplicables", r.clientes_aplicables || "");
        setFieldValue("ru-ordenes-aplicables", r.ordenes_aplicables || "");
        setFieldValue("ru-tope-usd", r.tope_usd ?? 0);
        setFieldValue("ru-productos-excluidos", r.productos_excluidos || "");
        const chkMora = document.getElementById("ru-exige-sin-mora");
        if (chkMora) chkMora.checked = Boolean(r.exige_sin_mora);
        const chkHuer = document.getElementById("ru-exige-sin-huerfanos");
        if (chkHuer) chkHuer.checked = Boolean(r.exige_sin_huerfanos);
        const detAv = document.getElementById("ru-detalles-avanzados");
        if (detAv && (r.clientes_aplicables || r.ordenes_aplicables || Number(r.tope_usd) > 0 || r.productos_excluidos || r.exige_sin_mora || r.exige_sin_huerfanos)) {
            detAv.open = true;
        }

        if (typeof window.actualizarVisibilidadBeneficioRU === "function") window.actualizarVisibilidadBeneficioRU();

        form.dataset.editRegla = reglaId;
        const tit = document.getElementById("ru-panel-titulo");
        if (tit) tit.textContent = `✏️ Editando Regla: ${reglaId}`;
        const btnG = document.getElementById("ru-btn-guardar");
        if (btnG) btnG.textContent = `💾 Actualizar Regla ${reglaId}`;
        const btnC = document.getElementById("ru-btn-cancelar-edicion");
        if (btnC) btnC.style.display = "inline-block";
        if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    // Load Promociones Primera Compra
    const TIPO_LABELS = {
        "primera_compra": "Primera Compra / Obsequio", "recurrencia": "Recompra / Recurrencia",
        "contado": "Contado / Pronto Pago (USD)", "contado_ves": "Contado / Pronto Pago VES (BCV)",
        "volumen": "Volumen", "bcv_completo": "Diferencial Cambiario", "producto": "Promoción Producto"
    };
    const MODO_EXCL_LABELS = {
        "mayor_monto": "Mayor monto USD",
        "gana_a": "Prevalece A",
        "gana_b": "Prevalece B",
        "reevaluar_usd": "Reevalúa ruta USD",
    };

    async function loadPromociones() {
        if (!promosTableBody) return;
        try {
            promosTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando promociones...</td></tr>';
            const res = await fetch("/api/config/promociones");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    promosTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay promociones registradas.</td></tr>';
                    return;
                }
                promosTableBody.innerHTML = "";
                data.forEach(p => promosTableBody.appendChild(renderStandardRuleRow(p, "PromocionPrimeraCompra")));
            }
        } catch (err) {
            console.error(err);
        }
    }
    window.loadPromociones = loadPromociones;

    // Save Promotion Rule
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    // Load Exclusiones
    async function loadExclusiones() {
        if (!excluisionesTableBody) return;
        try {
            excluisionesTableBody.innerHTML = '<tr><td colspan="6" class="table-empty">Cargando exclusiones...</td></tr>';
            const res = await fetch("/api/config/exclusiones");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    excluisionesTableBody.innerHTML = '<tr><td colspan="6" class="table-empty">No hay exclusiones configuradas.</td></tr>';
                    return;
                }
                excluisionesTableBody.innerHTML = "";
                data.forEach(exc => {
                    const row = document.createElement("tr");
                    const modoTxt = MODO_EXCL_LABELS[exc.modo_resolucion || "mayor_monto"] || exc.modo_resolucion || "Mayor monto USD";
                    row.innerHTML = `
                        <td><strong>${TIPO_LABELS[exc.regla_tipo_a] || exc.regla_tipo_a}</strong></td>
                        <td style="text-align:center">⟷</td>
                        <td><strong>${TIPO_LABELS[exc.regla_tipo_b] || exc.regla_tipo_b}</strong></td>
                        <td><span class="state-badge" style="background:#f1f5f9;color:#334155;">${modoTxt}</span></td>
                        <td><span class="semaphore ${exc.activo ? 'verde' : 'rojo'}">${exc.activo ? 'Activa' : 'Inactiva'}</span></td>
                        <td style="white-space:nowrap;">
                            <button type="button" class="btn btn-sm" onclick="window.editarExclusionEnConstructor('${exc.regla_tipo_a}', '${exc.regla_tipo_b}', '${exc.modo_resolucion || 'mayor_monto'}', ${Boolean(exc.activo)})" style="background:#e0f2fe; color:#0369a1; border:1px solid #7dd3fc; padding:3px 7px; border-radius:6px; font-size:0.78rem; cursor:pointer;" title="Editar exclusión">✏️</button>
                            <button type="button" class="btn btn-sm" onclick="window.eliminarExclusion('${exc.regla_tipo_a}', '${exc.regla_tipo_b}')" style="background:#fee2e2; color:#dc2626; border:1px solid #fca5a5; padding:3px 7px; border-radius:6px; font-size:0.78rem; cursor:pointer;" title="Eliminar exclusión">🗑️</button>
                        </td>
                    `;
                    excluisionesTableBody.appendChild(row);
                });
            }
        } catch (err) {
            console.error(err);
        }
    }
    window.loadExclusiones = loadExclusiones;

    window.nuevaExclusionEnConstructor = function () {
        setFieldValue("ru-tipo", "exclusion");
        window.cambiarTipoRegla();
        document.getElementById("regla-unificada-panel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    window.editarExclusionEnConstructor = function (tipoA, tipoB, modo, activo) {
        setFieldValue("ru-tipo", "exclusion");
        window.cambiarTipoRegla();
        setFieldValue("ru-excl-a", tipoA);
        setFieldValue("ru-excl-b", tipoB);
        setFieldValue("ru-excl-modo", modo || "mayor_monto");
        const chk = document.getElementById("ru-excl-activo");
        if (chk) chk.checked = Boolean(activo);
        document.getElementById("regla-unificada-panel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    };

    window.eliminarExclusion = async function (tipoA, tipoB) {
        if (!confirm(`¿Eliminar la exclusión mutua ${tipoA} ↔ ${tipoB}?`)) return;
        try {
            const res = await fetch(`/api/config/exclusiones?regla_tipo_a=${encodeURIComponent(tipoA)}&regla_tipo_b=${encodeURIComponent(tipoB)}`, {
                method: "DELETE",
            });
            if (res.ok) {
                loadExclusiones();
            } else {
                const d = await res.json().catch(() => ({}));
                alert(`❌ ${d.detail || "No se pudo eliminar la exclusión."}`);
            }
        } catch (err) {
            console.error(err);
        }
    };

    // Save Exclusion Rule
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    // Load Volume Discount Rules
    async function loadDescuentosVolumen() {
        if (!descuentosVolumenTableBody) return;
        try {
            descuentosVolumenTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">Cargando descuentos por volumen...</td></tr>';
            const res = await fetch("/api/config/descuentos-volumen");
            if (res.ok) {
                const data = await res.json();
                if (data.length === 0) {
                    descuentosVolumenTableBody.innerHTML = '<tr><td colspan="10" class="table-empty">No hay reglas de volumen registradas.</td></tr>';
                    return;
                }
                descuentosVolumenTableBody.innerHTML = "";
                data.forEach(r => descuentosVolumenTableBody.appendChild(renderStandardRuleRow(r, "DescuentosVolumen")));
            }
        } catch (err) {
            console.error(err);
        }
    }
    window.loadDescuentosVolumen = loadDescuentosVolumen;

    // Save Volume Discount Rule
    // El editor viejo de esta familia se retiro el 11-sep-2026: habia dos
    // maneras de guardar la misma regla. El formulario unico (POST
    // /api/config/regla) es el unico editor; el listado de abajo se queda.

    window.generarReciboSeleccionados = async function() {
        const checked = Array.from(document.querySelectorAll(".check-cobranza-item:checked")).map(cb => cb.value);
        if (checked.length === 0) {
            alert("⚠️ Por favor selecciona al menos un pago para generar el Recibo de Entrega.");
            return;
        }

        try {
            const res = await fetch("/api/cobranza/marcar-recibido", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ pago_ids: checked })
            });

            if (!res.ok) throw new Error("Error registrando entrega de recibo");
            const data = await res.json();

            // Populate printable receipt preview
            document.getElementById("recibo-num-1").textContent = data.numero_recibido;
            document.getElementById("recibo-num-2").textContent = data.numero_recibido;
            document.getElementById("recibo-fecha-1").textContent = `Fecha: ${data.fecha_recibido}`;
            document.getElementById("recibo-fecha-2").textContent = `Fecha: ${data.fecha_recibido}`;
            
            const firstPago = data.pagos[0] || {};
            const vendedorName = firstPago.vendedor || "Vendedor";
            document.getElementById("recibo-vendedor-1").textContent = vendedorName;
            document.getElementById("recibo-vendedor-2").textContent = vendedorName;
            document.getElementById("recibo-cajero-1").textContent = data.recibido_por;
            document.getElementById("recibo-cajero-2").textContent = data.recibido_por;

            document.getElementById("recibo-entregado-firma-1").textContent = `Firma: ${vendedorName}`;
            document.getElementById("recibo-entregado-firma-2").textContent = `Firma: ${vendedorName}`;
            document.getElementById("recibo-recibido-firma-1").textContent = `Firma: ${data.recibido_por}`;
            document.getElementById("recibo-recibido-firma-2").textContent = `Firma: ${data.recibido_por}`;

            const rowsHtml = data.pagos.map(p => `
                <tr>
                    <td><strong>${p.pago_id}</strong></td>
                    <td>${p.fecha || '-'}</td>
                    <td>${p.metodo_pago || 'Efectivo'} (${p.referencia || 'S/R'})</td>
                    <td><strong>${p.moneda || 'USD'} ${parseFloat(p.monto || 0).toFixed(2)}</strong></td>
                    <td>Bs. ${parseFloat(p.tasa_bcv || 0).toFixed(2)}</td>
                    <td><strong>$${parseFloat(p.equivalente_bcv_usd || p.monto || 0).toFixed(2)}</strong></td>
                    <td>${p.so_id || 'Pendiente'}</td>
                </tr>
            `).join('');

            document.getElementById("recibo-items-1").innerHTML = rowsHtml;
            document.getElementById("recibo-items-2").innerHTML = rowsHtml;

            document.getElementById("recibo-modal").style.display = "flex";
            if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
        } catch (err) {
            alert("❌ Error: " + err.message);
            console.error(err);
        }
    };

    window.cerrarReciboModal = function() {
        document.getElementById("recibo-modal").style.display = "none";
    };

    // REPORTE DIARIO DE VENTAS Y COBRANZA
    async function loadReporteDiario() {
        const vTbody = document.getElementById("diario-ventas-table-body");
        const cTbody = document.getElementById("diario-cobranza-table-body");
        if (!vTbody || !cTbody) return;

        vTbody.innerHTML = '<tr><td colspan="4" class="table-empty">Cargando reporte de ventas...</td></tr>';
        cTbody.innerHTML = '<tr><td colspan="4" class="table-empty">Cargando reporte de cobranza...</td></tr>';

        const vendedorSel = document.getElementById("dashboard-vendedor-filter");
        const fechaDesdeEl = document.getElementById("dashboard-fecha-desde");
        const fechaHastaEl = document.getElementById("dashboard-fecha-hasta");
        const vendedorVal = vendedorSel && vendedorSel.value !== "*" ? vendedorSel.value : "";
        const fechaDesdeVal = fechaDesdeEl ? fechaDesdeEl.value : "";
        const fechaHastaVal = fechaHastaEl ? fechaHastaEl.value : "";

        const params = new URLSearchParams();
        if (vendedorVal) params.set("vendedor", vendedorVal);
        if (fechaDesdeVal) params.set("fecha_desde", fechaDesdeVal);
        if (fechaHastaVal) params.set("fecha_hasta", fechaHastaVal);

        try {
            const res = await fetch("/api/reporte/diario?" + params.toString());
            if (!res.ok) throw new Error("Error consultando reporte diario");
            const data = await res.json();

            // Ventas
            if (data.ventas_diarias.length === 0) {
                vTbody.innerHTML = '<tr><td colspan="4" class="table-empty">No hay registros de ventas.</td></tr>';
            } else {
                vTbody.innerHTML = data.ventas_diarias.map(v => `
                    <tr>
                        <td><strong>${v.fecha}</strong></td>
                        <td>${v.ordenes_count} órds.</td>
                        <td><strong style="color:#2563eb">$${v.total_usd.toLocaleString('es-VE', {minimumFractionDigits:2})}</strong></td>
                        <td><strong style="color:#059669">${v.litros_totales.toLocaleString('es-VE', {minimumFractionDigits:1})} L</strong></td>
                    </tr>
                `).join('');
            }

            // Cobranza
            if (data.cobranza_diaria.length === 0) {
                cTbody.innerHTML = '<tr><td colspan="4" class="table-empty">No hay registros de cobranza.</td></tr>';
            } else {
                cTbody.innerHTML = data.cobranza_diaria.map(c => {
                    const monedaStr = Object.entries(c.por_moneda).map(([m, val]) => `${m}: ${val.toFixed(2)}`).join(' | ');
                    const metodoStr = Object.entries(c.por_metodo).map(([m, val]) => `${m}: $${val.toFixed(2)}`).join(' | ');
                    return `
                        <tr>
                            <td><strong>${c.fecha}</strong></td>
                            <td><strong style="color:#2563eb">$${c.total_eq_bcv.toLocaleString('es-VE', {minimumFractionDigits:2})}</strong></td>
                            <td><small>${monedaStr}</small></td>
                            <td><small>${metodoStr}</small></td>
                        </tr>
                    `;
                }).join('');
            }

            // Aviso de modo degradado. `fuente` lo agrega el backend (Fase 5
            // del blindaje): antes existia como variable local y no se exponia,
            // asi que con Odoo caido la pantalla mostraba numeros de respaldo
            // sin decirlo.
            const avisoEl = document.getElementById("dashboard-degradado");
            if (avisoEl) {
                const f = data.fuente || {};
                if (f.degradado) {
                    const partes = [];
                    if (!f.odoo_respondio) {
                        partes.push("Odoo no respondio: los litros se calcularon localmente y el estado de las ordenes sale del espejo, no en vivo");
                    }
                    if (f.cobranza !== "odoo") {
                        partes.push("la cobranza se calculo con nuestra serie de tasas, no con el equivalente que estampa Odoo");
                    }
                    avisoEl.innerHTML = "<strong>Datos de respaldo.</strong> " + partes.join("; ") + ".";
                    avisoEl.hidden = false;
                } else {
                    avisoEl.hidden = true;
                }
            }

            // Acumulados Hoy / Mes / Trimestre / Año
            const r = data.resumen || {};
            const fmtUsd = (val) => `$${(val || 0).toLocaleString('es-VE', {minimumFractionDigits:2})}`;
            const fmtL = (val) => `${(val || 0).toLocaleString('es-VE', {minimumFractionDigits:1})} L`;
            const fmtBs = (val) => `Bs. ${(val || 0).toLocaleString('es-VE', {minimumFractionDigits:2})}`;
            ["hoy", "mes", "trimestre", "anio"].forEach(periodo => {
                const vEl = document.getElementById(`dash-ventas-${periodo}-usd`);
                const lEl = document.getElementById(`dash-ventas-${periodo}-litros`);
                const cEl = document.getElementById(`dash-cobranza-${periodo}-usd`);
                const vesEl = document.getElementById(`dash-cobranza-${periodo}-ves`);
                const metodosEl = document.getElementById(`dash-cobranza-${periodo}-metodos`);
                const ventas = (r.ventas || {})[periodo] || {};
                const cobranza = (r.cobranza || {})[periodo] || {};
                if (vEl) vEl.textContent = fmtUsd(ventas.total_usd);
                if (lEl) lEl.textContent = fmtL(ventas.litros);
                if (cEl) cEl.textContent = fmtUsd(cobranza.total_eq_bcv);
                if (vesEl) vesEl.textContent = `${fmtBs(cobranza.ves_monto)} (${fmtUsd(cobranza.ves_eq_usd)})`;
                if (metodosEl) {
                    const porMetodo = cobranza.por_metodo || {};
                    const entries = Object.entries(porMetodo).sort((a, b) => b[1] - a[1]);
                    metodosEl.innerHTML = entries.length === 0
                        ? '<span style="color:#94a3b8;">Sin desglose por método.</span>'
                        : entries.map(([metodo, monto]) => `<div style="display:flex; justify-content:space-between;"><span>${metodo}:</span> <strong>${fmtUsd(monto)}</strong></div>`).join('');
                }
            });

            // Filtro de Vendedor (poblar dropdown una sola vez)
            if (vendedorSel && data.vendedores && !vendedorSel.dataset.populated) {
                const currentVal = vendedorSel.value || "*";
                data.vendedores.forEach(v => {
                    const opt = document.createElement("option");
                    opt.value = v;
                    opt.textContent = v;
                    vendedorSel.appendChild(opt);
                });
                vendedorSel.value = currentVal;
                vendedorSel.dataset.populated = "true";
            }

            if (vendedorSel && !vendedorSel.dataset.listenerAttached) {
                vendedorSel.addEventListener("change", loadReporteDiario);
                vendedorSel.dataset.listenerAttached = "true";
            }
            [fechaDesdeEl, fechaHastaEl].forEach(el => {
                if (el && !el.dataset.listenerAttached) {
                    el.addEventListener("change", loadReporteDiario);
                    el.dataset.listenerAttached = "true";
                }
            });
            const clearBtn = document.getElementById("dashboard-filter-clear");
            if (clearBtn && !clearBtn.dataset.listenerAttached) {
                clearBtn.addEventListener("click", () => {
                    if (vendedorSel) vendedorSel.value = "*";
                    if (fechaDesdeEl) fechaDesdeEl.value = "";
                    if (fechaHastaEl) fechaHastaEl.value = "";
                    loadReporteDiario();
                });
                clearBtn.dataset.listenerAttached = "true";
            }
        } catch (err) {
            console.error("Error cargando reporte diario:", err);
        }
    }

    // --- MAPEO UNIFICADO DE LISTAS DE PRECIO (agosto 2026) -- reemplaza los
    // 2 mapeos separados (USD/VES para el motor, Industrial/Comercial solo
    // consulta) que existían antes: una sola tabla, un solo endpoint, sin
    // dos fuentes de verdad para la misma lista de precios.
    window.loadPricelistMapeo = async function() {
        // Aviso de cobertura: tramos donde un grupo se queda sin lista de
        // referencia. Antes había que salir a buscarlos a mano -- el hueco
        // de USD entre el 1 y el 6 de abril lo encontró el usuario leyendo
        // la tabla.
        const pintarHuecos = (huecos) => {
            const caja = document.getElementById("pricelist-huecos");
            if (!caja) return;
            if (!huecos || !huecos.length) {
                caja.innerHTML = '<div style="color:#059669; font-size:0.85rem;">✓ Todos los períodos están cubiertos: no hay días sin lista de referencia.</div>';
                return;
            }
            caja.innerHTML = huecos.map(h => `
                <div style="background:#fef3c7; border-left:3px solid #b45309; padding:0.5rem 0.75rem; margin-bottom:0.4rem; font-size:0.85rem;">
                    <strong>${h.desde} a ${h.hasta}</strong> — sin referencia
                    <strong>${h.moneda}</strong> para ${h.categoria}.
                    <div style="opacity:.8; font-size:0.8rem;">${h.detalle}</div>
                </div>`).join('');
        };

        if (typeof cambiarTipoRegla === "function") cambiarTipoRegla();
        const body = document.getElementById("pricelist-mapeo-table-body");
        if (!body) return;

        try {
            body.innerHTML = '<tr><td colspan="5" class="table-empty">Cargando...</td></tr>';
            const [plRes, mapRes] = await Promise.all([
                fetch('/api/config/listas-precio'),
                fetch('/api/config/pricelist-mapeo')
            ]);
            const pricelists = await plRes.json();
            const mapData = await mapRes.json();
            pintarHuecos(mapData.huecos_cobertura);
            const mapeo = mapData.mapeo || {};

            const histCheckbox = document.getElementById("cfg-historical-pricelist-enabled");
            if (histCheckbox) {
                histCheckbox.checked = mapData.historical_pricelist_enabled !== false;
            }

            if (!Array.isArray(pricelists) || pricelists.length === 0) {
                body.innerHTML = '<tr><td colspan="5" class="table-empty">No se encontraron listas de precios en Odoo.</td></tr>';
                return;
            }

            body.innerHTML = pricelists.map(pl => {
                const fila = mapeo[String(pl.id)] || { moneda: "", categoria: "", vigente: false };
                const estado = pl.active === false
                    ? '<span style="color:#dc2626; font-weight:700;" title="Lista archivada en Odoo -- sus precios pueden estar congelados">⚠ Archivada</span>'
                    : '<span style="color:#059669;">✓ Vigente en Odoo</span>';
                return `
                    <tr data-pricelist-id="${pl.id}">
                        <td><strong>#${pl.id}</strong> ${pl.name} (${pl.moneda})</td>
                        <td>${estado}</td>
                        <td>
                            <select class="pm-moneda" style="padding:0.3rem;">
                                <option value="" ${fila.moneda === "" ? "selected" : ""}>—</option>
                                <option value="usd" ${fila.moneda === "usd" ? "selected" : ""}>USD</option>
                                <option value="ves" ${fila.moneda === "ves" ? "selected" : ""}>VES</option>
                            </select>
                        </td>
                        <td>
                            <select class="pm-categoria" style="padding:0.3rem;">
                                <option value="" ${fila.categoria === "" ? "selected" : ""}>—</option>
                                <option value="industrial" ${fila.categoria === "industrial" ? "selected" : ""}>Industrial</option>
                                <option value="comercial" ${fila.categoria === "comercial" ? "selected" : ""}>Comercial</option>
                            </select>
                        </td>
                        <td style="text-align:center;">
                            <input type="checkbox" class="pm-vigente" ${fila.vigente ? "checked" : ""}>
                        </td>
                        <td><input type="date" class="pm-desde" value="${fila.desde || ""}" style="padding:0.25rem;"></td>
                        <td><input type="date" class="pm-hasta" value="${fila.hasta || ""}" style="padding:0.25rem;" title="Vacío = sigue siendo la referencia"></td>
                    </tr>
                `;
            }).join('');

            // Dynamically populate M2M Listas checkboxes in all rule forms.
            const ruleFormListContainers = [
                { selector: ".m2m-rec-lista", parent: "m2m-rec-listas-box" },
                { selector: ".m2m-pp-lista", parent: "m2m-pp-listas-box" },
                { selector: ".m2m-vol-lista", parent: "m2m-vol-listas-box" },
                { selector: ".m2m-promo-lista", parent: "m2m-promo-listas-box" },
                { selector: ".m2m-prod-lista", parent: "m2m-prod-listas-box" },
                { selector: ".m2m-dif-lista", parent: "m2m-dif-listas-box" }
            ];

            ruleFormListContainers.forEach(cfg => {
                const elClass = cfg.selector.replace('.', '');
                const inputs = document.querySelectorAll(cfg.selector);
                if (inputs.length > 0) {
                    const parent = inputs[0].parentElement?.parentElement || document.getElementById(cfg.parent);
                    if (parent) {
                        // Solo los checks de mapeo (por vigencia VES/USD) + Todas --
                        // se quitaron los checks de listas individuales harcodeadas
                        // (#3, #4, #5...) por pedido explícito: las listas concretas
                        // cambian con el tiempo, el mapeo por vigencia ya resuelve
                        // cuál aplica en cada momento.
                        const currentChecked = Array.from(inputs).filter(i => i.checked).map(i => i.value);
                        const esListaEspecificaVieja = currentChecked.some(
                            v => v !== 'LISTAS_VES' && v !== 'LISTAS_USD' && v !== '*'
                        );
                        const isVesChecked = currentChecked.includes('LISTAS_VES')
                            || (elClass === 'm2m-dif-lista' && currentChecked.length === 0);
                        const isUsdChecked = currentChecked.includes('LISTAS_USD');
                        const isTodasChecked = currentChecked.includes('*') || esListaEspecificaVieja;

                        let html = `<label><input type="checkbox" class="${elClass}" value="LISTAS_VES" ${isVesChecked ? 'checked' : ''}> Listas VES (Mapeo)</label> `;
                        html += `<label><input type="checkbox" class="${elClass}" value="LISTAS_USD" ${isUsdChecked ? 'checked' : ''}> Listas USD (Mapeo)</label> `;
                        html += `<label><input type="checkbox" class="${elClass}" value="*" ${isTodasChecked ? 'checked' : ''}> Todas (*)</label>`;
                        parent.innerHTML = html;
                    }
                }
            });
        } catch (err) {
            console.error("Error cargando mapeo de listas:", err);
            body.innerHTML = '<tr><td colspan="7" class="table-empty" style="color:#ef4444;">Error al cargar listas.</td></tr>';
        }
    };

    window.savePricelistMapeo = async function(event) {
        if (event) event.preventDefault();
        const rows = document.querySelectorAll("#pricelist-mapeo-table-body tr[data-pricelist-id]");
        const mapeo = {};
        rows.forEach(row => {
            const pid = row.dataset.pricelistId;
            mapeo[pid] = {
                moneda: row.querySelector(".pm-moneda")?.value || "",
                categoria: row.querySelector(".pm-categoria")?.value || "",
                vigente: row.querySelector(".pm-vigente")?.checked || false,
                // Sin estas dos, guardar el mapeo borraba las vigencias y
                // el teórico volvía a compararse contra las listas de hoy.
                desde: row.querySelector(".pm-desde")?.value || "",
                hasta: row.querySelector(".pm-hasta")?.value || "",
            };
        });

        const hayUsd = Object.values(mapeo).some(f => f.moneda === "usd");
        const hayVes = Object.values(mapeo).some(f => f.moneda === "ves");
        if (!hayUsd && !hayVes) {
            alert("⚠️ Debes marcar al menos una lista con Moneda USD y una con VES.");
            return;
        }

        // Aviso (no bloqueante) si dos listas activas comparten el mismo
        // grupo Categoría+Moneda y ambas están "Vigente" -- ambiguo para
        // Inventario, que espera UNA vigente por grupo.
        const vigentesPorGrupo = {};
        Object.values(mapeo).forEach(f => {
            if (f.categoria && f.moneda && f.vigente) {
                const key = `${f.categoria}_${f.moneda}`;
                vigentesPorGrupo[key] = (vigentesPorGrupo[key] || 0) + 1;
            }
        });
        const gruposDuplicados = Object.entries(vigentesPorGrupo).filter(([, n]) => n > 1).map(([k]) => k);
        if (gruposDuplicados.length > 0) {
            if (!confirm(`⚠️ Hay más de una lista "Vigente" en el mismo grupo (${gruposDuplicados.join(", ")}). Inventario usará una cualquiera de ellas. ¿Guardar de todas formas?`)) {
                return;
            }
        }

        const histCheckbox = document.getElementById("cfg-historical-pricelist-enabled");
        const histEnabled = histCheckbox ? histCheckbox.checked : true;

        try {
            const res = await fetch('/api/config/pricelist-mapeo', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ mapeo, historical_pricelist_enabled: histEnabled })
            });
            const data = await res.json();
            if (res.ok) {
                alert("✅ Mapeo de listas guardado exitosamente.");
            } else {
                alert("❌ Error: " + (data.detail || "No se pudo guardar."));
            }
        } catch (err) {
            console.error("Error guardando mapeo de listas:", err);
            alert("❌ Error de red al guardar la configuración.");
        }
    };

    // --- INVENTARIO (Fase D, agosto 2026) ---
    let _inventarioCatalogoData = [];

    function _renderInventarioCatalogo(filtro) {
        const body = document.getElementById("inventario-catalogo-table-body");
        if (!body) return;
        const f = (filtro || "").trim().toLowerCase();
        const filas = f
            ? _inventarioCatalogoData.filter(p =>
                (p.codigo || "").toLowerCase().includes(f) || (p.nombre || "").toLowerCase().includes(f))
            : _inventarioCatalogoData;

        if (filas.length === 0) {
            body.innerHTML = '<tr><td colspan="7" class="table-empty">No hay productos que coincidan.</td></tr>';
            return;
        }
        body.innerHTML = filas.map(p => `
            <tr>
                <td><strong>${p.codigo || 'N/A'}</strong></td>
                <td>${p.nombre}</td>
                <td>${p.marca || '—'}</td>
                <td>${p.presentacion || '—'}</td>
                <td>${(p.litros || 0).toFixed(2)} L</td>
                <td>${(p.peso || 0).toFixed(2)}</td>
                <td>${p.unidades_por_paleta > 0 ? p.unidades_por_paleta : '—'}</td>
            </tr>
        `).join('');
    }

    const _inventarioComparativoCargado = { activas: false, industrial: false, comercial: false };
    let _inventarioListasMeta = [];
    let _inventarioListaActivaData = null;
    let _inventarioRefreshFlag = false;

    function _invEsc(val) {
        return String(val ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function _iconoVigenciaLista(estado) {
        if (estado === "vigente") return "🟢";
        if (estado === "futura") return "🕒";
        if (estado === "vencida") return "🔴";
        return "⚪";
    }

    function _filtrarListasActivasSelector() {
        const selectEl = document.getElementById("inventario-lista-activa-select");
        if (!selectEl) return;
        const filtro = (document.getElementById("inventario-lista-filtro-estado") || {}).value || "vigentes";
        const filtradas = _inventarioListasMeta.filter((l) => {
            if (filtro === "vigentes") return Boolean(l.vigente_ahora);
            if (filtro === "bcv") return l.ruta_pago === "bcv";
            if (filtro === "binance") return l.ruta_pago === "binance";
            return true;
        });
        const actualId = _inventarioListaActivaData?.lista_seleccionada?.lista_id
            ? String(_inventarioListaActivaData.lista_seleccionada.lista_id)
            : "";
        if (filtradas.length === 0) {
            selectEl.innerHTML = '<option value="">Sin listas en este filtro</option>';
            return;
        }
        selectEl.innerHTML = filtradas.map((l) => {
            const ico = _iconoVigenciaLista(l.estado);
            const selected = String(l.lista_id) === actualId ? " selected" : "";
            return `<option value="${l.lista_id}"${selected}>${ico} #${l.lista_id} · ${_invEsc(l.nombre)} (${_invEsc(l.etiqueta)})</option>`;
        }).join('');
        if (!filtradas.some((l) => String(l.lista_id) === actualId)) {
            _loadInventarioListasActivas(Number(filtradas[0].lista_id), _inventarioRefreshFlag);
        }
    }

    function _renderInventarioListaActivaTabla() {
        const body = document.getElementById("inventario-lista-activa-body");
        if (!body || !_inventarioListaActivaData) return;
        const f = ((document.getElementById("inventario-lista-activa-search") || {}).value || "").trim().toLowerCase();
        const fmt = (v) => v == null ? '—' : new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);
        const filas = (_inventarioListaActivaData.items || []).filter((it) =>
            !f || (it.codigo || "").toLowerCase().includes(f) || (it.nombre || "").toLowerCase().includes(f)
        );
        if (filas.length === 0) {
            body.innerHTML = '<tr><td colspan="4" class="table-empty">Sin productos con regla fija para esta lista.</td></tr>';
            return;
        }
        body.innerHTML = filas.map(it => `
            <tr>
                <td><strong>${_invEsc(it.codigo || 'N/A')}</strong></td>
                <td>${_invEsc(it.nombre)}</td>
                <td>${fmt(it.precio_sin_iva)}</td>
                <td><strong>${fmt(it.precio_con_iva)}</strong></td>
            </tr>
        `).join('');
    }

    async function _loadInventarioListasActivas(listaId = null, refresh = false) {
        const resumenEl = document.getElementById("inventario-listas-resumen");
        const bannerEl = document.getElementById("inventario-lista-activa-banner");
        const bodyEl = document.getElementById("inventario-lista-activa-body");
        if (!bodyEl) return;
        try {
            const params = new URLSearchParams();
            if (listaId != null && listaId !== "") params.set("lista_id", String(listaId));
            if (refresh) params.set("refresh", "true");
            const qs = params.toString() ? `?${params.toString()}` : "";
            const res = await fetch(`/api/inventario/listas-activas${qs}`);
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || "Error al cargar listas activas");

            _inventarioComparativoCargado.activas = true;
            _inventarioListasMeta = data.listas || [];
            _inventarioListaActivaData = data;

            if (resumenEl && data.resumen) {
                const r = data.resumen;
                resumenEl.innerHTML = `
                    <span style="background:#dcfce7; color:#166534; padding:3px 10px; border-radius:99px; font-size:0.78rem; font-weight:700;">🟢 ${r.vigentes} Vigentes ahora</span>
                    <span style="background:#fef3c7; color:#92400e; padding:3px 10px; border-radius:99px; font-size:0.78rem; font-weight:700;">🕒 ${r.futuras} Programadas</span>
                    ${r.vencidas > 0 ? `<span style="background:#fee2e2; color:#991b1b; padding:3px 10px; border-radius:99px; font-size:0.78rem; font-weight:700;">🔴 ${r.vencidas} Vencidas</span>` : ''}
                    <span style="background:#f1f5f9; color:#334155; padding:3px 10px; border-radius:99px; font-size:0.78rem; font-weight:600;">Total activas Odoo: ${r.total_activas_odoo} · Hora VE: ${_invEsc(data.ahora_caracas || '')}</span>
                `;
            }

            if (bannerEl) {
                const sel = data.lista_seleccionada;
                if (sel) {
                    const ico = _iconoVigenciaLista(sel.estado);
                    bannerEl.innerHTML = `${ico} <strong>#${sel.lista_id} · ${_invEsc(sel.nombre)}</strong> — ${_invEsc(sel.ruta_pago_label)} · <span>${_invEsc(sel.etiqueta)}</span> · IVA ${(data.iva_rate * 100).toFixed(0)}% incluido`;
                } else {
                    bannerEl.textContent = "No se encontraron listas de precio activas en Odoo.";
                }
            }

            _filtrarListasActivasSelector();
            _renderInventarioListaActivaTabla();
        } catch (err) {
            console.error("Error cargando listas activas Odoo:", err);
            if (bannerEl) bannerEl.textContent = "Error cargando listas activas desde Odoo.";
            bodyEl.innerHTML = '<tr><td colspan="4" class="table-empty" style="color:#dc2626;">Error de red al cargar las listas de Odoo.</td></tr>';
        }
    }

    window.switchInventarioSubtab = function(name) {
        document.querySelectorAll(".subtab-btn[data-inv-subtab]").forEach(btn => {
            btn.classList.toggle("active", btn.dataset.invSubtab === name);
        });
        document.querySelectorAll(".subtab-panel[data-inv-subtab-panel]").forEach(panel => {
            panel.style.display = (panel.dataset.invSubtabPanel === name) ? "block" : "none";
        });
        if (!_inventarioComparativoCargado[name]) {
            if (name === "activas") {
                _loadInventarioListasActivas(null, _inventarioRefreshFlag);
            } else {
                _loadInventarioComparativo(name, _inventarioRefreshFlag);
            }
        }
    };

    async function _loadInventarioComparativo(categoria, refresh = false) {
        const header = document.getElementById(`inventario-comparativo-${categoria}-header`);
        const body = document.getElementById(`inventario-comparativo-${categoria}-body`);
        if (!body) return;
        const fmt = (v) => v == null ? '—' : new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v);
        try {
            const qs = refresh ? "&refresh=true" : "";
            const res = await fetch(`/api/inventario/comparativo?categoria=${categoria}${qs}`);
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Error al cargar');

            _inventarioComparativoCargado[categoria] = true;
            if (header) {
                const usdNom = data.usd_lista_nombre ? ` · ${data.usd_lista_nombre}` : '';
                const vesNom = data.ves_lista_nombre ? ` · ${data.ves_lista_nombre}` : '';
                const usdVig = data.usd_vigencia?.etiqueta ? ` (${data.usd_vigencia.etiqueta})` : '';
                const vesVig = data.ves_vigencia?.etiqueta ? ` (${data.ves_vigencia.etiqueta})` : '';
                const usdTxt = data.usd_lista_id ? `Lista #${data.usd_lista_id}${usdNom} USD${usdVig}` : 'sin lista USD vigente asignada';
                const vesTxt = data.ves_lista_id ? `Lista #${data.ves_lista_id}${vesNom} VES${vesVig}` : 'sin lista VES vigente asignada';
                header.textContent = `Comparando: ${usdTxt} vs. ${vesTxt} -- precios con IVA (${(data.iva_rate * 100).toFixed(0)}%) incluido.`;
            }
            if (data.items.length === 0) {
                body.innerHTML = '<tr><td colspan="4" class="table-empty">Sin productos con precio en las listas vigentes de esta categoría -- revisa el Mapeo de Listas en Configuración.</td></tr>';
                return;
            }
            body.innerHTML = data.items.map(it => `
                <tr>
                    <td><strong>${_invEsc(it.codigo || 'N/A')}</strong></td>
                    <td>${_invEsc(it.nombre)}</td>
                    <td>${fmt(it.precio_usd_con_iva)}</td>
                    <td>${fmt(it.precio_ves_con_iva)}</td>
                </tr>
            `).join('');
        } catch (err) {
            console.error(`Error cargando comparativo Inventario (${categoria}):`, err);
            if (header) header.textContent = 'Error al cargar.';
            body.innerHTML = '<tr><td colspan="4" class="table-empty" style="color:#dc2626;">Error de red al cargar el comparativo.</td></tr>';
        }
    }

    window.loadInventario = async function(refresh = false) {
        const catalogoBody = document.getElementById("inventario-catalogo-table-body");
        if (
            !catalogoBody
            && !document.getElementById("inventario-comparativo-industrial-body")
            && !document.getElementById("inventario-lista-activa-body")
        ) return;

        _inventarioRefreshFlag = Boolean(refresh);
        _inventarioComparativoCargado.activas = false;
        _inventarioComparativoCargado.industrial = false;
        _inventarioComparativoCargado.comercial = false;
        const activeSubtab = document.querySelector(".subtab-btn[data-inv-subtab].active")?.dataset.invSubtab || "activas";
        if (activeSubtab === "activas") {
            _loadInventarioListasActivas(null, _inventarioRefreshFlag);
        } else {
            _loadInventarioComparativo(activeSubtab, _inventarioRefreshFlag);
        }

        if (catalogoBody) {
            try {
                const res = await fetch('/api/inventario/catalogo');
                _inventarioCatalogoData = await res.json();
                _renderInventarioCatalogo(document.getElementById("inventario-catalogo-search")?.value);
            } catch (err) {
                console.error("Error cargando catálogo de Inventario:", err);
                catalogoBody.innerHTML = '<tr><td colspan="7" class="table-empty">Error de red al cargar el catálogo.</td></tr>';
            }
        }
    };

    const _invListaFiltroEl = document.getElementById("inventario-lista-filtro-estado");
    if (_invListaFiltroEl) {
        _invListaFiltroEl.addEventListener("change", _filtrarListasActivasSelector);
    }
    const _invListaSelectEl = document.getElementById("inventario-lista-activa-select");
    if (_invListaSelectEl) {
        _invListaSelectEl.addEventListener("change", () => {
            const val = _invListaSelectEl.value;
            if (val) _loadInventarioListasActivas(Number(val), _inventarioRefreshFlag);
        });
    }
    const _invListaSearchEl = document.getElementById("inventario-lista-activa-search");
    if (_invListaSearchEl) {
        _invListaSearchEl.addEventListener("input", _renderInventarioListaActivaTabla);
    }

    const _inventarioSearchEl = document.getElementById("inventario-catalogo-search");
    if (_inventarioSearchEl) {
        _inventarioSearchEl.addEventListener("input", () => _renderInventarioCatalogo(_inventarioSearchEl.value));
    }

    // --- PAGOS PENDIENTES POR ASOCIAR (fusiona sugerencias FIFO + vinculación manual) ---
    let currentSugerenciasList = [];

    // monto_sugerido_nativo: bug real (27-sep-2026, pago 1187) -- /api/vincular
    // exige el monto en la moneda PROPIA del pago (VES si el pago es en
    // bolívares), no en USD. monto_sugerido sigue siendo USD y solo se usa
    // para el texto de confirmación.
    window.aprobarSugerenciaIndividual = async function(pago_id, so_id, monto_sugerido, monto_sugerido_nativo) {
        if (!confirm(`¿Confirmar asociación de $${monto_sugerido.toFixed(2)} del Pago ${pago_id} a la Orden ${so_id}?`)) return;

        try {
            const res = await fetch('/api/vincular', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    pago_id: pago_id,
                    so_id: so_id,
                    monto_aplicado: monto_sugerido_nativo
                })
            });
            const data = await res.json();
            if (res.ok) {
                alert("✅ Vinculación completada con éxito.");
                if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
                loadKPIs();
            } else {
                alert("❌ Error: " + (data.detail || "No se pudo vincular."));
            }
        } catch (err) {
            console.error("Error al vincular sugerencia:", err);
            alert("❌ Error de red.");
        }
    };

    window.cerrarPagoHuerfano = async function(pago_id) {
        const motivo = prompt(`¿Por qué se cierra el pago ${pago_id} a favor de la empresa?\n(Sin orden abierta del cliente para aplicarlo -- esto NO crea ningún ajuste contable en Odoo, solo lo marca como resuelto acá)`, "Sin orden abierta del cliente -- cerrado a favor de la empresa");
        if (motivo === null) return; // cancelado

        try {
            const res = await fetch('/api/conciliaciones/cerrar-pago-huerfano', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pago_id: pago_id, motivo: motivo || undefined })
            });
            const data = await res.json();
            if (res.ok) {
                alert("✅ Pago cerrado a favor de la empresa.");
                if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
                loadKPIs();
            } else {
                alert("❌ Error: " + (data.detail || "No se pudo cerrar el pago."));
            }
        } catch (err) {
            console.error("Error al cerrar pago huérfano:", err);
            alert("❌ Error de red.");
        }
    };

    // COBRANZA UNIFICADA -- reemplaza las 4 tablas históricas (Pagos
    // Pendientes por Asociar, Mapa de Conciliación, Pagos Conciliados y el
    // registro de Cobranza) con una sola fuente de datos (/api/cobranza/pagos)
    // y una sola tabla. Reusa TAL CUAL las acciones ya existentes
    // (aprobarSugerenciaIndividual, abrirModalVincularManual, cerrarPagoHuerfano,
    // generarReciboSeleccionados/toggleAllCobranza)
    // -- currentSugerenciasList se repuebla acá con los pendientes de la
    // tabla unificada (con alias de campos para que esas funciones, que
    // esperan el esquema viejo de /api/conciliaciones/sugerencias, sigan
    // funcionando sin tocarlas.
    let cobranzaUnificadaData = [];

    async function loadCobranzaUnificado() {
        const tbody = document.getElementById("cobranza-table-body");
        const vSelect = document.getElementById("cobranza-vendedor-filter");
        if (!tbody) return;

        tbody.innerHTML = '<tr><td colspan="12" class="table-empty">Cargando pagos (pendientes, vinculados y conciliados en Odoo)...</td></tr>';
        try {
            const res = await fetch("/api/cobranza/pagos");
            if (!res.ok) throw new Error("Error al obtener los pagos");
            cobranzaUnificadaData = await res.json();

            if (vSelect) {
                const curVal = vSelect.value;
                const vendedores = [...new Set(cobranzaUnificadaData.map(i => i.vendedor || "Sin Vendedor"))].sort();
                vSelect.innerHTML = '<option value="*">Todos los Vendedores</option>';
                vendedores.forEach(v => {
                    const opt = document.createElement("option");
                    opt.value = v;
                    opt.textContent = v;
                    vSelect.appendChild(opt);
                });
                vSelect.value = curVal || "*";
            }

            ["cobranza-vendedor-filter", "cobranza-estado-filter", "cobranza-moneda-filter",
             "cobranza-solo-duplicados", "cobranza-solo-alertas", "cobranza-sort"].forEach(id => {
                const el = document.getElementById(id);
                if (el && !el.dataset.wired) {
                    el.addEventListener("change", renderCobranzaUnificado);
                    el.dataset.wired = "1";
                }
            });
            const searchEl = document.getElementById("cobranza-search");
            if (searchEl && !searchEl.dataset.wired) {
                searchEl.addEventListener("input", renderCobranzaUnificado);
                searchEl.dataset.wired = "1";
            }

            renderCobranzaUnificado();
            renderCobranzaCerrados();
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="12" class="table-empty danger">Error cargando pagos: ${err.message}</td></tr>`;
            console.error(err);
        }
    }
    window.loadCobranzaUnificado = loadCobranzaUnificado;

    function descargarCobranzaExcel() {
        const params = new URLSearchParams();
        const selVend = (document.getElementById("cobranza-vendedor-filter") || {}).value || "*";
        const selEstado = (document.getElementById("cobranza-estado-filter") || {}).value || "*";
        const selMoneda = (document.getElementById("cobranza-moneda-filter") || {}).value || "*";
        const soloDup = (document.getElementById("cobranza-solo-duplicados") || {}).checked;
        const soloAlertas = (document.getElementById("cobranza-solo-alertas") || {}).checked;
        const search = ((document.getElementById("cobranza-search") || {}).value || "").trim();

        if (selVend !== "*") params.set("vendedor", selVend);
        if (selEstado !== "*") params.set("estado", selEstado);
        if (selMoneda !== "*") params.set("moneda", selMoneda);
        if (soloDup) params.set("solo_duplicados", "true");
        if (soloAlertas) params.set("solo_alertas", "true");
        if (search) params.set("search", search);

        window.location.href = "/api/cobranza/pagos/excel?" + params.toString();
    }
    window.descargarCobranzaExcel = descargarCobranzaExcel;

    function renderCobranzaUnificado() {
        const tbody = document.getElementById("cobranza-table-body");
        const countBadge = document.getElementById("badge-cobranza-count");
        if (!tbody) return;

        const selVend = (document.getElementById("cobranza-vendedor-filter") || {}).value || "*";
        const selEstado = (document.getElementById("cobranza-estado-filter") || {}).value || "*";
        const selMoneda = (document.getElementById("cobranza-moneda-filter") || {}).value || "*";
        const soloDup = (document.getElementById("cobranza-solo-duplicados") || {}).checked;
        const soloAlertas = (document.getElementById("cobranza-solo-alertas") || {}).checked;
        const search = ((document.getElementById("cobranza-search") || {}).value || "").trim().toLowerCase();
        const sortBy = (document.getElementById("cobranza-sort") || {}).value || "pago_fecha_desc";

        // "Cerrados a favor de la empresa" tienen su propia bandeja (ver
        // sección debajo) -- no se muestran en la tabla principal.
        let filtered = cobranzaUnificadaData.filter(i => i.estado !== "cerrado_empresa");
        if (selVend !== "*") filtered = filtered.filter(i => (i.vendedor || "Sin Vendedor") === selVend);
        if (selEstado !== "*") filtered = filtered.filter(i => i.estado === selEstado);
        if (selMoneda !== "*") filtered = filtered.filter(i => i.moneda_pago === selMoneda);
        if (soloDup) filtered = filtered.filter(i => i.posible_duplicado);
        if (soloAlertas) filtered = filtered.filter(i => i.reasignado_por_odoo);
        if (search) {
            filtered = filtered.filter(i => [i.pago_id, i.numero_pago_odoo, i.cliente_nombre, i.so_id]
                .some(v => v && String(v).toLowerCase().includes(search)));
        }

        const sorters = {
            pago_fecha_asc: (a, b) => (a.pago_fecha || "").localeCompare(b.pago_fecha || ""),
            pago_fecha_desc: (a, b) => (b.pago_fecha || "").localeCompare(a.pago_fecha || ""),
            monto_desc: (a, b) => (b.monto_pago_bcv_usd || b.monto_pago_original || 0) - (a.monto_pago_bcv_usd || a.monto_pago_original || 0),
            cliente_asc: (a, b) => (a.cliente_nombre || "").localeCompare(b.cliente_nombre || ""),
        };
        filtered = [...filtered].sort(sorters[sortBy] || sorters.pago_fecha_desc);

        // Una sola fila por pago (pedido del usuario, 30-sep-2026): un pago repartido
        // entre varias órdenes aparece una vez, con sus órdenes dentro de la fila.
        const grupos = [];
        const idxGrupo = {};
        filtered.forEach(i => {
            if (idxGrupo[i.pago_id] === undefined) { idxGrupo[i.pago_id] = grupos.length; grupos.push([]); }
            grupos[idxGrupo[i.pago_id]].push(i);
        });
        if (countBadge) countBadge.textContent = `${grupos.length} Pagos`;

        if (filtered.length === 0) {
            tbody.innerHTML = '<tr><td colspan="12" class="table-empty">No hay pagos para el filtro seleccionado.</td></tr>';
            currentSugerenciasList = [];
            return;
        }

        // currentSugerenciasList repuebla el array que ya consumen
        // aprobarSugerenciaIndividual/abrirModalVincularManual/aprobarSugerenciasSeleccionadas
        // -- alias de campos hacia el esquema viejo que esas funciones esperan.
        currentSugerenciasList = filtered
            .filter(i => i.estado === "pendiente")
            .map(i => ({
                ...i,
                saldo_pago: i.monto_por_aplicar,
                saldo_pago_original: i.monto_pago_original,
                monto_pago: i.monto_pago_bcv_usd,
                monto_pago_binance: i.monto_pago_binance_usd,
            }));
        const idxByPagoSug = {};
        currentSugerenciasList.forEach((it, idx) => { idxByPagoSug[it.sugerencia_id] = idx; });

        const fmt = (v) => v == null ? "-" : new Intl.NumberFormat("es-US", { style: "currency", currency: "USD" }).format(v);
        const estadoBadge = {
            pendiente: '<span class="badge" style="background:#fef3c7; color:#92400e; font-weight:700;">⏳ Pendiente</span>',
            vinculado_local: '<span class="badge" style="background:#dbeafe; color:#1e40af; font-weight:700;">🔗 Vinculado</span>',
            conciliado_odoo: '<span class="badge" style="background:#dcfce7; color:#166534; font-weight:700;">✓ Conciliado (Odoo)</span>',
        };

        tbody.innerHTML = grupos.map(grupo => {
            const item = grupo[0];
            const total = grupo.length;
            const pagoCell = `<strong>${item.pago_id}</strong>`
                + (item.numero_pago_odoo ? `<br><small style="color:#64748b;">${item.numero_pago_odoo}</small>` : '')
                + (total > 1 ? `<br><small style="color:#64748b;" title="Este pago cubre ${total} documentos -- no está duplicado">cubre ${total} ${grupo.every(g => g.so_id) ? 'órdenes' : 'documentos'}</small>` : '');

            const montoCell = item.moneda_pago === "VES"
                ? `Bs. ${Number(item.monto_pago_original).toLocaleString('es-VE', { minimumFractionDigits: 2 })}`
                : fmt(item.monto_pago_original);
            const tasasCell = `
                <span style="font-size:0.72rem; color:#2563eb; display:block;">BCV: ${fmt(item.monto_pago_bcv_usd)}</span>
                <span style="font-size:0.72rem; color:#d97706; display:block;">Binance: ${fmt(item.monto_pago_binance_usd)}</span>
                <span style="font-size:0.72rem; color:#7c3aed; display:block;">EUR: ${fmt(item.monto_pago_eur)}</span>`;

            const estadoCorto = {
                pendiente: '⏳',
                vinculado_local: '🔗',
                conciliado_odoo: '✓',
            };
            // Sin orden pero conciliado en Odoo contra una factura: es una factura
            // sin orden de venta (flete, servicio...). Se muestra la factura, no
            // "Sin orden" -- eso queda para el pago que de verdad no tiene destino.
            const esFacturaSinOrden = (it) => !it.so_id && it.estado === 'conciliado_odoo'
                && it.factura_id && it.factura_id !== 'N/A';
            const ordenCell = grupo.map(it => it.so_id
                ? `<div style="margin-bottom:3px;"><span class="badge blue">${it.so_id}</span>`
                    + (total > 1 ? ` <small title="${(estadoBadge[it.estado] || it.estado).replace(/<[^>]*>/g, '')}">${estadoCorto[it.estado] || ''}</small>` : '')
                    + (it.factura_id ? `<br><small>${it.factura_id}</small>` : '') + `</div>`
                : esFacturaSinOrden(it)
                    ? `<div style="margin-bottom:3px;"><span class="badge" style="background:#f1f5f9; color:#334155;" title="Factura sin orden de venta">Fact. ${it.factura_id}</span>`
                        + (total > 1 ? ` <small title="Conciliado (Odoo)">✓</small>` : '')
                        + `<br><small style="color:#64748b;">sin orden</small></div>`
                    : `<span style="color:#94a3b8; font-size:0.8rem;">Sin orden</span>`).join('');

            const vendedorCell = `<small>${item.vendedor || 'Sin Vendedor'}</small>`;

            const alertas = [];
            if (grupo.some(g => g.posible_duplicado)) alertas.push(`<span title="Mismo cliente/monto/moneda/método/fecha que: ${(item.duplicado_de || []).join(', ')}" style="font-size:0.68rem; color:#b91c1c; font-weight:700;">⚠️ Posible duplicado</span>`);
            // Evento pasado, no estado actual: sin la fecha se leia como
            // una contradiccion junto a "Pendiente". No lo es -- Odoo pudo
            // haber aplicado parte del pago a otra orden y el resto seguir
            // sin conciliar.
            if (grupo.some(g => g.reasignado_por_odoo)) alertas.push(`<span title="${item.reasignado_detalle || ''}" style="font-size:0.68rem; color:#0369a1; font-weight:600;">🔄 Odoo lo movió${item.reasignado_fecha ? ` el ${item.reasignado_fecha}` : ''}</span>`);
            const alertasCell = alertas.length ? alertas.join('<br>') : '<span style="color:#94a3b8;">-</span>';

            const reciboCell = item.recibido
                ? `<span class="semaphore green" title="Entregado a Administración">✓ Recibido</span>`
                : `<span class="semaphore yellow">⏳ Pendiente</span>`;

            let accionesExtra = '';
            let checkboxCell = '<td></td>';
            for (const it of grupo.filter(g => g.estado === "pendiente")) {
                const tieneSugerencia = !!it.so_id;
                const sugIdx = idxByPagoSug[it.sugerencia_id];
                const etiquetaOrden = total > 1 && it.so_id ? ` ${it.so_id}` : '';
                if (tieneSugerencia && !it.posible_duplicado && sugIdx !== undefined) {
                    // Aprobación masiva retirada (pedido del usuario,
                    // 2026-08-22): Auto-FIFO (daemon) ya vincula estas
                    // filas automáticamente cada ciclo -- el botón "Bulk"
                    // solo aprobaba EXACTAMENTE este mismo subconjunto
                    // (con so_id, no duplicado), nunca los casos que sí
                    // requieren juicio humano (duplicados, sin orden). El
                    // botón individual "✓ Vincular" sigue para quien no
                    // quiera esperar al siguiente ciclo.
                    accionesExtra += `<button class="btn btn-sm btn-primary" onclick="aprobarSugerenciaIndividual('${it.pago_id}', '${it.so_id}', ${it.monto_sugerido}, ${it.monto_sugerido_nativo})" style="padding:3px 8px; font-size:0.75rem;">✓ Vincular${etiquetaOrden}</button>
                        <button class="btn btn-sm btn-secondary" onclick="abrirModalVincularManual(${sugIdx})" style="padding:3px 8px; font-size:0.72rem;">✏️ Otra orden${etiquetaOrden}</button>`;
                } else if (sugIdx !== undefined) {
                    accionesExtra += `<button class="btn btn-sm btn-secondary" onclick="abrirModalVincularManual(${sugIdx})" style="padding:3px 8px; font-size:0.75rem;">🔗 Vincular manualmente${etiquetaOrden}</button>`
                        + (!tieneSugerencia ? `<button class="btn btn-sm btn-secondary" onclick="cerrarPagoHuerfano('${it.pago_id}')" style="padding:3px 8px; font-size:0.7rem; color:#92400e;">💰 Cerrar a favor de la empresa</button>` : '');
                }
            }
            // Independiente del estado (corrección del usuario,
            // 2026-08-22): un pago YA reportado se puede recibir/generar
            // recibo aunque todavía esté "pendiente" de vincular a una
            // orden -- puede_marcar_recibido ya viene así calculado desde
            // el backend para filas "pendiente" también, el checkbox no
            // debe depender de a qué rama de vinculación cayó la fila.
            if (item.puede_marcar_recibido) {
                checkboxCell = `<td style="text-align:center;"><input type="checkbox" class="check-cobranza-item" value="${item.pago_id}" data-vendedor="${item.vendedor || ''}"></td>`;
            }

            return `
                <tr>
                    ${checkboxCell}
                    <td>${pagoCell}</td>
                    <td>${item.pago_fecha || '-'}</td>
                    <td>${item.cliente_nombre || '-'}</td>
                    <td>${vendedorCell}</td>
                    <td>${montoCell}</td>
                    <td>${tasasCell}</td>
                    <td>${ordenCell}</td>
                    <td>${[...new Set(grupo.map(g => g.estado))].map(e => estadoBadge[e] || e).join('<br>')}</td>
                    <td>${alertasCell}</td>
                    <td>${reciboCell}</td>
                    <td>
                        <div style="display:flex; flex-direction:column; gap:3px;">
                            <button class="btn btn-sm btn-secondary" onclick="abrirModalDetallePago('${item.pago_id}')" style="padding:3px 8px; font-size:0.75rem;">👁️ Detalle</button>
                            ${accionesExtra}
                        </div>
                    </td>
                </tr>
            `;
        }).join('');
    }
    window.renderCobranzaUnificado = renderCobranzaUnificado;

    // Bandeja "Cerrados a Favor de la Empresa" -- pagos huérfanos marcados
    // como resueltos (ver cerrarPagoHuerfano). Antes eran invisibles fuera
    // del filtro de exclusión de "pendientes"; ahora tienen su propia vista,
    // sourced del mismo payload unificado (sin endpoint nuevo).
    function renderCobranzaCerrados() {
        const tbody = document.getElementById("cobranza-cerrados-table-body");
        const countBadge = document.getElementById("badge-cobranza-cerrados-count");
        if (!tbody) return;

        const cerrados = cobranzaUnificadaData.filter(i => i.estado === "cerrado_empresa");
        if (countBadge) countBadge.textContent = `${cerrados.length} Pagos`;

        if (cerrados.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="table-empty">No hay pagos cerrados a favor de la empresa.</td></tr>';
            return;
        }

        const fmt = (v) => v == null ? "-" : new Intl.NumberFormat("es-US", { style: "currency", currency: "USD" }).format(v);
        tbody.innerHTML = cerrados.map(item => `
            <tr>
                <td><strong>${item.pago_id}</strong></td>
                <td>${item.cliente_nombre || '-'}</td>
                <td>${item.moneda_pago === 'VES'
                    ? 'Bs. ' + Number(item.monto_pago_original).toLocaleString('es-VE', { minimumFractionDigits: 2 })
                    : fmt(item.monto_pago_original)}</td>
                <td>${item.cerrado_motivo || '-'}</td>
                <td>${item.cerrado_por || item.confirmado_por || '-'}</td>
                <td>${(item.cerrado_timestamp || '').slice(0, 19).replace('T', ' ') || '-'}</td>
            </tr>
        `).join('');
    }
    window.renderCobranzaCerrados = renderCobranzaCerrados;

    window.toggleAllCobranza = function(el) {
        document.querySelectorAll(".check-cobranza-item").forEach(cb => cb.checked = el.checked);
    };

    window.abrirModalDetallePago = function(pago_id) {
        const modal = document.getElementById("modal-detalle-pago");
        const body = document.getElementById("modal-detalle-pago-body");
        if (!modal || !body) return;
        const filas = cobranzaUnificadaData.filter(i => i.pago_id === pago_id);
        if (filas.length === 0) return;
        const fmt = (v) => v == null ? "-" : new Intl.NumberFormat("es-US", { style: "currency", currency: "USD" }).format(v);
        const base = filas[0];

        const campo = (icon, label, valor) => `<div style="margin-bottom:0.5rem;"><span style="font-size:0.75rem; color:#64748b; display:block;">${icon ? icon + ' ' : ''}${label}</span><strong>${valor ?? '-'}</strong></div>`;

        // Tarjeta tasa + equivalente SIEMPRE emparejados (pedido explícito
        // del usuario) -- una por cada una de las 3 rutas de conversión.
        const tarjetaTasa = (icon, nombre, color, tasa, equiv) => `
            <div style="background:#fff; border:1px solid #e2e8f0; border-radius:10px; padding:0.75rem 1rem; text-align:center;">
                <div style="font-size:0.75rem; color:#64748b; font-weight:600; margin-bottom:0.35rem;">${icon} ${nombre}</div>
                <div style="font-size:1.05rem; font-weight:700; color:${color};">${tasa != null ? tasa.toFixed(4) : '-'}</div>
                <div style="border-top:1px dashed #e2e8f0; margin:0.4rem 0;"></div>
                <div style="font-size:0.7rem; color:#94a3b8;">Equivalente</div>
                <div style="font-size:0.95rem; font-weight:600; color:#0f172a;">${fmt(equiv)}</div>
            </div>`;

        let html = `<div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(180px,1fr)); gap:0.5rem 1rem; margin-bottom:1rem;">
            ${campo('🆔', 'Pago ID', base.pago_id)}
            ${campo('🧾', 'N° Pago Odoo', base.numero_pago_odoo)}
            ${campo('📅', 'Fecha', base.pago_fecha)}
            ${campo('👤', 'Cliente', base.cliente_nombre)}
            ${campo('🧑‍💼', 'Vendedor', base.vendedor)}
            ${campo('💳', 'Método de Pago', base.metodo_pago)}
            ${campo('💰', 'Monto Original', (base.moneda_pago === 'VES' ? 'Bs. ' + Number(base.monto_pago_original).toLocaleString('es-VE', {minimumFractionDigits:2}) : fmt(base.monto_pago_original)))}
            ${campo('📌', 'Estado', base.estado)}
            ${campo('📥', 'Origen', base.origen)}
            ${campo('✅', 'Confirmado Por', base.confirmado_por)}
            ${campo('🧾', 'Recibido', base.recibido ? `Sí (${base.numero_recibido || ''}, ${base.fecha_recibido || ''}, ${base.recibido_por || ''})` : 'No')}
        </div>`;

        html += `<div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(150px,1fr)); gap:0.75rem; margin-bottom:1rem;">
            ${tarjetaTasa('🏦', 'Tasa BCV', '#0369a1', base.tasa_bcv, base.monto_pago_bcv_usd)}
            ${tarjetaTasa('🟡', 'Tasa Binance', '#b45309', base.tasa_binance, base.monto_pago_binance_usd)}
            ${tarjetaTasa('💶', 'Tasa BCV-EUR', '#7c3aed', base.tasa_bcv_eur, base.monto_pago_eur)}
        </div>`;

        if (base.reasignado_por_odoo) {
            html += `<div style="background:#eff6ff; border:1px solid #bfdbfe; border-radius:8px; padding:0.75rem; margin-bottom:1rem; font-size:0.85rem; color:#1e40af;">
                🔄 <strong>Odoo movió este pago${base.reasignado_fecha ? ` el ${base.reasignado_fecha}` : ''}.</strong>
                ${base.reasignado_detalle || ''}
                <div style="margin-top:0.4rem; opacity:0.85;">Es el registro de un movimiento pasado, no el estado de hoy: el estado actual de cada vinculación se ve más abajo.</div>
            </div>`;
        }
        if (base.posible_duplicado) {
            html += `<div style="background:#fef2f2; border:1px solid #fecaca; border-radius:8px; padding:0.75rem; margin-bottom:1rem; font-size:0.85rem; color:#b91c1c;">
                ⚠️ <strong>Posible duplicado</strong> de: ${(base.duplicado_de || []).join(', ')}
            </div>`;
        }

        if (base.puede_editar_tasas && (base.vinc_id || base.pago_id)) {
            // Sin vinc_id (pago aún pendiente, "sugerencia sin confirmar"):
            // se guarda en pagos_tasa_binance_override por pago_id -- ver
            // POST /api/pago/{pago_id}/tasa-binance. Con vinc_id (pago ya
            // vinculado a una orden): se corrige la Vinculación real.
            const targetId = base.vinc_id || base.pago_id;
            const esVinculado = !!base.vinc_id;
            html += `<div style="background:#f8fafc; border:1px dashed #cbd5e1; border-radius:8px; padding:0.75rem; margin-bottom:1rem;">
                <label style="font-weight:700; font-size:0.85rem; display:block; margin-bottom:0.5rem;">Editar Tasas Aplicadas</label>
                <div style="display:flex; gap:0.5rem; align-items:center; margin-bottom:0.5rem; flex-wrap:wrap;">
                    <input type="number" step="0.0001" class="input-tasa-binance" data-vinc="${targetId}" data-es-vinculado="${esVinculado}" value="${base.tasa_binance ?? ''}" placeholder="Tasa Binance" style="width:120px; padding:4px 6px; font-size:0.8rem;">
                    <button class="btn btn-sm btn-secondary" onclick="guardarTasaBinance('${targetId}', ${esVinculado})" style="padding:4px 10px; font-size:0.75rem;">Guardar Binance</button>
                </div>
                ${esVinculado ? `
                <div style="display:flex; gap:0.5rem; align-items:center; flex-wrap:wrap;">
                    <select class="select-bcv-variante" data-vinc="${targetId}" style="padding:4px 6px; font-size:0.8rem;">
                        <option value="USD">BCV USD</option>
                        <option value="EUR">BCV EUR</option>
                    </select>
                    <button class="btn btn-sm btn-secondary" onclick="guardarTipoTasaBcv('${targetId}')" style="padding:4px 10px; font-size:0.75rem;">Guardar Variante BCV</button>
                </div>` : ''}
            </div>`;
        }

        // Pedido explícito del usuario (2026-08-22): editar a qué orden y
        // con qué monto aplica un pago YA vinculado, mientras Odoo no lo
        // haya conciliado todavía -- "Odoo prevalece" una vez conciliado,
        // ya no se edita a mano (ver PUT /api/vinculacion/{vinc_id}/editar).
        if (base.vinc_id && base.estado !== 'conciliado_odoo') {
            html += `<div style="background:#f8fafc; border:1px dashed #cbd5e1; border-radius:8px; padding:0.75rem; margin-bottom:1rem;">
                <label style="font-weight:700; font-size:0.85rem; display:block; margin-bottom:0.5rem;">✏️ Editar Orden y Monto Aplicado</label>
                <div style="display:flex; gap:0.5rem; align-items:center; flex-wrap:wrap;">
                    <select id="edit-vinc-so-select" data-vinc="${base.vinc_id}" data-cliente="${base.cliente_id}" style="min-width:220px; padding:4px 6px; font-size:0.8rem;">
                        <option value="${base.so_id || ''}">${base.so_id || 'Cargando órdenes...'}</option>
                    </select>
                    <input type="number" step="0.01" id="edit-vinc-monto" value="${base.monto_aplicado ?? ''}" placeholder="Monto aplicado" style="width:140px; padding:4px 6px; font-size:0.8rem;">
                    <button class="btn btn-sm btn-secondary" onclick="guardarEdicionVinculacion('${base.vinc_id}')" style="padding:4px 10px; font-size:0.75rem;">Guardar Cambios</button>
                </div>
            </div>`;
        }

        html += `<h3 style="margin:1rem 0 0.5rem;">📋 Reparto / Órdenes y Facturas</h3>
            <div style="overflow-x:auto;">
            <table class="cxc-table"><thead><tr>
                <th>Orden</th><th>Factura</th><th>Monto Aplicado</th><th>Por Aplicar</th>
                <th>Saldo Teórico BS</th><th>Saldo Teórico USD</th>
                <th>Saldo Venta Real</th><th>Saldo Factura (Odoo)</th>
            </tr></thead><tbody>`;
        filas.forEach(f => {
            html += `<tr>
                <td>${f.so_id || '-'}</td>
                <td>${f.factura_id || '-'}</td>
                <td>${fmt(f.monto_aplicado)}</td>
                <td>${fmt(f.monto_por_aplicar)}</td>
                <td>${fmt(f.so_saldo_teorico_bs)}</td>
                <td>${fmt(f.so_saldo_teorico_usd)}</td>
                <td>${fmt(f.so_saldo_pendiente)}</td>
                <td>${fmt(f.factura_saldo_odoo)}</td>
            </tr>`;
        });
        html += `</tbody></table></div>`;

        body.innerHTML = html;
        const bcvVarianteSelect = body.querySelector(`.select-bcv-variante[data-vinc="${base.vinc_id}"]`);
        if (bcvVarianteSelect && base.bcv_variante) bcvVarianteSelect.value = base.bcv_variante;

        // Poblar el selector de "Editar Orden" con las órdenes reales del
        // cliente -- la orden actual siempre queda como primera opción
        // (aunque ya no aparezca "pendiente" en Odoo) para que el campo
        // nunca se quede vacío ni pierda el valor actual mientras carga.
        const editSoSelect = document.getElementById("edit-vinc-so-select");
        if (editSoSelect && base.cliente_id) {
            fetch(`/api/ordenes-pendientes/${base.cliente_id}`)
                .then(res => res.ok ? res.json() : [])
                .then(orders => {
                    const actual = base.so_id || '';
                    const vistas = new Set();
                    let opts = '';
                    if (actual) {
                        opts += `<option value="${actual}">${actual} (orden actual)</option>`;
                        vistas.add(actual);
                    }
                    orders.forEach(o => {
                        if (vistas.has(o.so_id)) return;
                        vistas.add(o.so_id);
                        opts += `<option value="${o.so_id}">${o.so_id} - ${o.fecha} (Saldo: ${new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(o.saldo_pendiente)})</option>`;
                    });
                    editSoSelect.innerHTML = opts || `<option value="${actual}">${actual}</option>`;
                    editSoSelect.value = actual;
                })
                .catch(err => console.error("Error cargando órdenes para editar vinculación:", err));
        }

        modal.style.display = "flex";
    };

    window.guardarEdicionVinculacion = async function(vincId) {
        const soSelect = document.getElementById("edit-vinc-so-select");
        const montoInput = document.getElementById("edit-vinc-monto");
        if (!soSelect || !montoInput) return;
        const so_id = soSelect.value;
        const monto_aplicado = parseFloat(montoInput.value);
        if (!so_id || !monto_aplicado || monto_aplicado <= 0) {
            alert("Selecciona una orden e indica un monto válido.");
            return;
        }
        try {
            const res = await fetch(`/api/vinculacion/${vincId}/editar`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ so_id, monto_aplicado })
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok) {
                alert("✅ Vinculación editada. Recálculo en segundo plano iniciado.");
                cerrarModalDetallePago();
                if (typeof loadCobranzaUnificado === "function") loadCobranzaUnificado();
            } else {
                alert(`❌ ${data.detail || "Error al editar la vinculación."}`);
            }
        } catch (err) {
            console.error("Error editando vinculación:", err);
            alert("❌ Error al editar la vinculación.");
        }
    };

    window.cerrarModalDetallePago = function() {
        const modal = document.getElementById("modal-detalle-pago");
        if (modal) modal.style.display = "none";
    };

    // Initial Load for Dashboard
    loadTasasPromedios();
    
    // --- Auditoría consolidada (9-oct-2026) --------------------------------------------
    // Una fila por orden con TODOS sus hallazgos (antes ~12 paneles listaban la misma realidad
    // varias veces), y los pagos y las entregas en sus propias tablas. Fuente única:
    // /api/auditoria/consolidada.
    let audData = null;
    const AUD_COLOR = {
        PRECIO: ["#fee2e2", "#b91c1c"], FACTURA: ["#ffedd5", "#c2410c"],
        DESCUENTO: ["#fef3c7", "#92400e"], NC: ["#ede9fe", "#6d28d9"],
        ENTREGA: ["#dbeafe", "#1d4ed8"], SALDO: ["#e2e8f0", "#475569"],
    };
    const audFmt = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v || 0);
    const audEsc = (str) => (str === null || str === undefined) ? '' : String(str)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#039;");

    async function loadAuditoria() {
        const body = document.getElementById("aud-ordenes-body");
        if (body) body.innerHTML = '<tr><td colspan="6" class="table-empty">Cargando auditoría...</td></tr>';
        const minimo = parseFloat(document.getElementById("aud-monto-minimo")?.value || "25");
        try {
            const res = await fetch(
                `/api/auditoria/consolidada?monto_minimo=${isNaN(minimo) ? 25 : minimo}`,
                { cache: "no-store" });
            if (!res.ok) {
                if (body) body.innerHTML = '<tr><td colspan="6" class="table-empty">Error al cargar la auditoría.</td></tr>';
                return;
            }
            audData = await res.json();
            renderAuditoria();
        } catch (err) {
            console.error("Error al cargar la auditoría:", err);
            if (body) body.innerHTML = '<tr><td colspan="6" class="table-empty">Error de red al cargar la auditoría.</td></tr>';
        }
    }
    window.loadAuditoria = loadAuditoria;

    function renderAuditoria() {
        if (!audData) return;
        const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        const r = audData.resumen || {};

        // --- Órdenes (filtros del lado del cliente) ---
        const activos = new Set(Array.from(document.querySelectorAll("[data-aud-codigo]:checked"))
            .map(c => c.dataset.audCodigo));
        const q = (document.getElementById("aud-ordenes-buscar")?.value || "").trim().toLowerCase();
        const ordenes = (audData.ordenes || []).map(o => Object.assign({}, o, {
            visibles: o.hallazgos.filter(h => activos.has(h.codigo)),
        })).filter(o => o.visibles.length > 0 && (!q ||
            [o.so_id, o.cliente, o.vendedor].some(t => String(t || "").toLowerCase().includes(q))));
        const body = document.getElementById("aud-ordenes-body");
        if (body) {
            if (ordenes.length === 0) {
                body.innerHTML = '<tr><td colspan="6" class="table-empty" style="color:#059669">✅ Nada por revisar con estos filtros.</td></tr>';
            } else {
                body.innerHTML = ordenes.slice(0, 400).map(o => {
                    const chips = o.visibles.map(h => {
                        const [bg, fg] = AUD_COLOR[h.codigo] || ["#f1f5f9", "#334155"];
                        const monto = h.monto > 0 ? ` ${audFmt(h.monto)}` : '';
                        return `<span class="state-badge" style="background:${bg}; color:${fg}; font-weight:600; margin:1px; display:inline-block;" title="Fuentes: ${audEsc((h.fuentes || []).join(', '))}">${audEsc(h.etiqueta)}${monto}</span>`;
                    }).join(' ');
                    const detalle = o.visibles.map(h =>
                        `<div><small><strong>${audEsc(h.etiqueta)}:</strong> ${audEsc((h.detalle || '').substring(0, 160))}</small></div>`).join('');
                    const aceptables = o.visibles.flatMap(h => h.aceptar || []).filter(a => a && a.discrepancia_id);
                    const tieneNC = o.visibles.some(h => h.codigo === 'NC');
                    const acciones = [
                        `<button class="btn btn-secondary" onclick="abrirModalDetalleOrden('${audEsc(o.so_id)}')" title="Abrir Detalle de Orden para ver o marcar qué descuentos aplican" style="padding:0.25rem 0.6rem; font-size:0.75rem;">👁 Ver Orden</button>`,
                        aceptables.length ? `<button class="btn btn-secondary" onclick="aceptarHallazgos('${encodeURIComponent(JSON.stringify(aceptables.map(audPayloadAceptar)))}')" style="padding:0.25rem 0.6rem; font-size:0.75rem;">Aceptar${aceptables.length > 1 ? ' (' + aceptables.length + ')' : ''}</button>` : '',
                        tieneNC ? `<button class="btn btn-secondary" onclick="decisionComercial('${audEsc(o.so_id)}')" title="Documenta que la NC difiere del motor a propósito" style="padding:0.25rem 0.6rem; font-size:0.75rem;">Decisión comercial</button>` : '',
                    ].filter(Boolean).join(' ');
                    return `<tr>
                        <td><strong>${audEsc(o.so_id)}</strong><br><small style="color:#64748b;">${audEsc(o.fecha)}</small></td>
                        <td>${audEsc(o.cliente)}</td>
                        <td><small>${audEsc(o.vendedor)}</small></td>
                        <td>${chips}</td>
                        <td>${detalle}</td>
                        <td>${acciones}</td>
                    </tr>`;
                }).join('') + (ordenes.length > 400 ? `<tr><td colspan="6" class="table-empty">Mostrando 400 de ${ordenes.length}: afina con los filtros o la búsqueda.</td></tr>` : '');
            }
        }
        setTxt("aud-ordenes-conteo", `${ordenes.length} de ${r.ordenes || 0} órdenes`);

        // --- Pagos y vinculaciones ---
        const pagos = audData.pagos || [];
        const bodyPagos = document.getElementById("aud-pagos-body");
        if (bodyPagos) {
            bodyPagos.innerHTML = pagos.length === 0
                ? '<tr><td colspan="7" class="table-empty" style="color:#059669">✅ Sin pagos ni vinculaciones por revisar.</td></tr>'
                : pagos.map(p => {
                    const monto = p.moneda === 'VES'
                        ? 'Bs. ' + Number(p.monto || 0).toLocaleString('es-VE', { minimumFractionDigits: 2 })
                        : (p.monto ? audFmt(p.monto) : '—');
                    return `<tr>
                        <td><span class="state-badge">${audEsc(p.tipo)}</span></td>
                        <td><strong>${audEsc(p.pago)}</strong></td>
                        <td><small>${audEsc(p.referencia)}</small></td>
                        <td>${audEsc(p.cliente)}</td>
                        <td><small>${audEsc((p.detalle || '').substring(0, 160))}</small></td>
                        <td>${monto}</td>
                        <td>${p.aceptar ? btnAceptarDiscrepancia(p.aceptar) : ''}</td>
                    </tr>`;
                }).join('');
        }

        // --- Entregas y devoluciones ---
        const entregas = audData.entregas || [];
        const bodyEntregas = document.getElementById("aud-entregas-body");
        if (bodyEntregas) {
            bodyEntregas.innerHTML = entregas.length === 0
                ? '<tr><td colspan="5" class="table-empty" style="color:#059669">✅ Sin entregas ni devoluciones por revisar.</td></tr>'
                : entregas.map(e => `<tr>
                    <td><span class="state-badge">${audEsc(e.tipo)}</span></td>
                    <td><strong>${audEsc(e.so_id)}</strong></td>
                    <td><small>${audEsc((e.detalle || '').substring(0, 200))}</small></td>
                    <td>${e.monto ? audFmt(e.monto) : '—'}</td>
                    <td>${e.aceptar ? btnAceptarDiscrepancia(e.aceptar) : ''}</td>
                </tr>`).join('');
        }

        // --- Aceptadas ---
        const aceptadas = audData.aceptadas || [];
        const bodyAceptadas = document.getElementById("discrepancias-aceptadas-table-body");
        if (bodyAceptadas) {
            bodyAceptadas.innerHTML = aceptadas.length === 0
                ? '<tr><td colspan="9" class="table-empty">No hay discrepancias aceptadas en el historial.</td></tr>'
                : aceptadas.map(a => `<tr>
                    <td><small><code>${audEsc(a.discrepancia_id || '')}</code></small></td>
                    <td><strong>${audEsc(a.so_id || '')}</strong></td>
                    <td>${audEsc(a.factura_id || 'N/A')}</td>
                    <td><span class="state-badge">${audEsc(a.tipo_discrepancia || '')}</span></td>
                    <td><small>${audEsc(a.detalle || a.detalle_aceptado || 'Sin detalle registrado')}</small></td>
                    <td><small>${audEsc(a.motivo_aceptacion || '')}</small></td>
                    <td><small><strong>${audEsc(a.aprobado_por || a.aceptada_por || '')}</strong></small></td>
                    <td><small>${(a.timestamp_aprobacion || a.aceptada_en) ? String(a.timestamp_aprobacion || a.aceptada_en).substring(0, 16).replace('T', ' ') : '-'}</small></td>
                    <td><small><code style="font-size:0.68rem; color:#64748b;">${audEsc(a.huella || '')}</code></small></td>
                </tr>`).join('');
        }

        // --- KPIs y contadores ---
        const montoOrdenes = (audData.ordenes || []).reduce((a, o) => a + (o.monto_mayor || 0), 0);
        const porCodigo = r.ordenes_por_codigo || {};
        setTxt("audit-kpi-ordenes", String(r.ordenes || 0));
        setTxt("audit-kpi-ordenes-sub", Object.keys(porCodigo).length
            ? Object.entries(porCodigo).map(([c, n]) => `${(AUD_COLOR[c] ? c : c)} ${n}`).join(' · ') : "");
        setTxt("audit-kpi-pagos", String(r.pagos || 0));
        setTxt("audit-kpi-pagos-sub", "residuales, ajustes, sobreaplicadas, propuestas");
        setTxt("audit-kpi-entregas", String(r.entregas || 0));
        setTxt("audit-kpi-entregas-sub", "faltantes de devolución y entregas sin fecha");
        const reabiertas = [].concat(pagos.map(p => p.aceptar), entregas.map(e => e.aceptar))
            .filter(x => x && x.reabierta).length;
        setTxt("audit-kpi-aceptadas", String(r.aceptadas || 0));
        setTxt("audit-kpi-aceptadas-sub", reabiertas > 0 ? `${reabiertas} reabiertas: cambiaron los montos` : "ninguna reabierta");
        setTxt("auditoria-subtab-badge-ordenes", String(r.ordenes || 0));
        setTxt("auditoria-subtab-badge-pagos", String(r.pagos || 0));
        setTxt("auditoria-subtab-badge-entregas", String(r.entregas || 0));
        setTxt("auditoria-subtab-badge-historico", String(r.aceptadas || 0));
    }

    function audPayloadAceptar(item) {
        return {
            discrepancia_id: item.discrepancia_id,
            so_id: String(item.so_id || ''),
            factura_id: String(item.factura_id || 'N/A'),
            tipo_discrepancia: String(item.tipo_discrepancia || ''),
            huella: String(item.huella || ''),
            detalle: String(item.detalle || item.causa_probable || '')
        };
    }

    // Acepta de una vez todas las filas aceptables de una orden: pide el motivo UNA vez.
    window.aceptarHallazgos = async function(encoded) {
        const filas = JSON.parse(decodeURIComponent(encoded));
        const motivo = prompt(
            `Motivo para aceptar ${filas.length} hallazgo(s) de ${filas[0].so_id}:\n\n` +
            `Salen de la lista y pasan al historial. Si los montos que los originaron cambian, vuelven a aparecer.`,
            "Revisado y aceptado en auditoría");
        if (motivo === null) return;
        const quien = prompt("¿Quién lo acepta?", "Dirección / Auditor");
        if (quien === null) return;
        try {
            for (const f of filas) {
                const res = await fetch("/api/auditoria/aceptar-discrepancia", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(Object.assign({}, f, { motivo_aceptacion: motivo, aprobado_por: quien }))
                });
                if (!res.ok) { alert("❌ Error al aceptar un hallazgo."); break; }
            }
            loadAuditoria();
        } catch (err) {
            console.error("Error aceptando hallazgos:", err);
        }
    };

    // Documenta que la NC de la orden difiere del motor a propósito (no cambia ningún monto).
    window.decisionComercial = async function(soId) {
        const motivo = prompt(`Decisión comercial sobre ${soId}: ¿por qué la NC difiere del motor?`, "");
        if (motivo === null || !motivo.trim()) return;
        try {
            const res = await fetch("/api/ventas/decision-comercial", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ so_id: soId, motivo: motivo.trim() })
            });
            if (res.ok) loadAuditoria(); else alert("❌ No se pudo registrar la decisión comercial.");
        } catch (err) {
            console.error("Error registrando la decisión comercial:", err);
        }
    };

    document.querySelectorAll("[data-aud-codigo]").forEach(el => {
        el.addEventListener("change", () => renderAuditoria());
    });
    document.getElementById("aud-ordenes-buscar")?.addEventListener("input", () => renderAuditoria());
    document.getElementById("aud-monto-minimo")?.addEventListener("change", () => loadAuditoria());

    // Balance de comprobación: enfrenta dos páginas por partida y dice si
    // cuadran. Lo pidió el usuario para poder auditar que todo cierre sin
    // ir comparando pantallas a mano.
    async function loadBalanceComprobacion() {
        const body = document.getElementById("balance-comprobacion-body");
        const resumen = document.getElementById("balance-resumen");
        if (!body) return;
        const fmt = (v) => new Intl.NumberFormat('es-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(v || 0);
        const esc = (t) => String(t ?? '').replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        try {
            const res = await fetch("/api/auditoria/balance-comprobacion?t=" + Date.now(), { cache: "no-store" });
            if (!res.ok) {
                body.innerHTML = '<tr><td colspan="6" class="table-empty">No se pudo calcular el balance.</td></tr>';
                return;
            }
            const data = await res.json();
            // El balance se abstiene cuando Ventas todavía se está
            // recalculando (tras cada despliegue tarda varios minutos). Sin
            // esto la tabla mostraba 17 partidas en verde comparando 0,00
            // contra 0,00 y dos en rojo con TODAS sus filas: un falso verde
            // y un falso rojo a la vez.
            if (data.evaluable === false) {
                if (resumen) {
                    resumen.textContent = "Todavía no se puede calcular";
                    resumen.style.color = "#b45309";
                }
                body.innerHTML = `<tr><td colspan="6" class="table-empty">${esc(data.motivo || "Sin datos suficientes para cuadrar.")}</td></tr>`;
                return;
            }
            if (resumen) {
                const ok = data.descuadres === 0;
                resumen.textContent = ok
                    ? `✓ ${data.cuadran} de ${data.total} partidas cuadran`
                    : `${data.descuadres} de ${data.total} no cuadran`;
                resumen.style.color = ok ? "#059669" : "#dc2626";
            }
            body.innerHTML = (data.partidas || []).map(p => `
                <tr style="${p.cuadra ? '' : 'background:#fef2f2;'}">
                    <td>${p.cuadra ? '<span style="color:#059669">✓</span>' : '<span style="color:#dc2626">✕</span>'}
                        <strong>${esc(p.concepto)}</strong>
                        ${p.nota ? `<div style="font-size:.75rem;opacity:.75">${esc(p.nota)}</div>` : ''}</td>
                    <td><small>${esc(p.izquierda.vista)}</small></td>
                    <td style="text-align:right">${fmt(p.izquierda.valor)}</td>
                    <td><small>${esc(p.derecha.vista)}</small></td>
                    <td style="text-align:right">${fmt(p.derecha.valor)}</td>
                    <td style="text-align:right; font-weight:600; color:${p.cuadra ? '#64748b' : '#dc2626'}">${fmt(p.diferencia)}</td>
                </tr>`).join('');
        } catch (err) {
            body.innerHTML = '<tr><td colspan="6" class="table-empty">Error de red al calcular el balance.</td></tr>';
            console.error("Error en el balance de comprobación:", err);
        }
    }
    window.loadBalanceComprobacion = loadBalanceComprobacion;


    // Sub-navegación de la página Auditoría (Discrepancias / Descuentos y
    // NCs / Alertas de Venta / Histórico Conforme) -- agrupa lo que antes
    // eran 7 tablas en un solo scroll largo, sin eliminar ninguna.
    window.switchAuditoriaSubtab = function(name) {
        document.querySelectorAll(".subtab-btn[data-subtab]").forEach(btn => {
            btn.classList.toggle("active", btn.dataset.subtab === name);
        });
        document.querySelectorAll(".subtab-panel[data-subtab-panel]").forEach(panel => {
            panel.style.display = (panel.dataset.subtabPanel === name) ? "flex" : "none";
        });
    };

    // El boton de "aceptar" que va en las SIETE bandejas de discrepancias.
    // Manda la huella que el servidor ya calculo y puso en la fila: es la
    // unica forma de que la aceptacion tape exactamente la discrepancia
    // que el usuario esta viendo. Ver separar_discrepancias_aceptadas.
    // "No se le otorgó el descuento" -- la excepción a la regla de que el
    // descuento se asume comprometido con el cliente. Vive en dos lados
    // porque son conjuntos DISTINTOS de órdenes (cero solapamiento medido
    // en producción): en Ventas están las 152 órdenes sin pagar cuyo
    // descuento infla la cuenta por cobrar ($14.675,59), y en la Bandeja 2
    // las 216 ya pagadas que esperan la nota de crédito.
    // ── Detalle de reglas: de dónde viene el descuento sugerido ───────────
    // Pedido del usuario (septiembre 2026): "me gustaría ver en el detalle
    // de la orden cómo cada regla se aplica en monto y en %". Antes el
    // motor no registraba QUÉ regla producía cada descuento -- solo el
    // origen ("volumen") -- y con cinco reglas de volumen activas era
    // imposible auditar de dónde salía el monto. Ahora cada componente
    // trae su regla_id, su porcentaje y su base.
    window.verDetalleReglas = function(soId, detalleJson, ctxJson) {
        let detalle = [];
        try { detalle = JSON.parse(decodeURIComponent(detalleJson)) || []; } catch (e) { detalle = []; }
        let ctx = { sugerido: null, motivo: null };
        try { ctx = Object.assign(ctx, JSON.parse(decodeURIComponent(ctxJson || '')) || {}); } catch (e) { /* sin contexto */ }
        const fmt2 = (v) => new Intl.NumberFormat('es-US', { style: 'currency', currency: 'USD' }).format(v || 0);
        const pct = (v) => (v === null || v === undefined) ? '—' : (v * 100).toFixed(2) + '%';
        const esc = (t) => String(t === null || t === undefined ? '' : t)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

        let filas = '';
        let total = 0;
        for (const d of detalle) {
            total += (d.monto || 0);
            const comps = (d.componentes && d.componentes.length) ? d.componentes : null;
            if (comps) {
                // Un descuento que suma varias reglas: se abre una fila por
                // regla, que es lo que permite auditarlo.
                filas += `<tr style="background:#f8fafc;"><td colspan="5"><strong>${esc(d.origen)}</strong> — ${esc(d.descripcion)} · total <strong>${fmt2(d.monto)}</strong></td></tr>`;
                for (const c of comps) {
                    filas += `<tr>
                        <td style="padding-left:1.5rem;">${esc(d.origen)}</td>
                        <td><code>${esc(c.regla_id) || '<em style="opacity:.6">sin regla</em>'}</code></td>
                        <td>${esc(c.descripcion)}${c.alcance ? ` <small style="opacity:.7">(${esc(c.alcance)})</small>` : ''}</td>
                        <td style="text-align:right">${pct(c.porcentaje !== undefined && c.porcentaje !== null ? Number(c.porcentaje) : null)}</td>
                        <td style="text-align:right"><strong>${fmt2(Number(c.monto))}</strong>${c.base ? `<div style="font-size:.7rem;opacity:.7">sobre ${fmt2(Number(c.base))}</div>` : ''}</td>
                    </tr>`;
                }
            } else {
                filas += `<tr>
                    <td>${esc(d.origen)}</td>
                    <td><code>${esc(d.regla_id) || '<em style="opacity:.6">sin regla</em>'}</code></td>
                    <td>${esc(d.descripcion)}</td>
                    <td style="text-align:right">${pct(d.porcentaje)}</td>
                    <td style="text-align:right"><strong>${fmt2(d.monto)}</strong>${d.base ? `<div style="font-size:.7rem;opacity:.7">sobre ${fmt2(d.base)}</div>` : ''}</td>
                </tr>`;
            }
        }
        if (!filas) filas = '<tr><td colspan="5" class="table-empty">Esta orden no tiene descuentos calculados por el motor.</td></tr>';

        // Motivo de por qué lo que hay que aplicar AHORA es distinto del
        // total que calculó el motor por reglas (ver btnDetalleReglas).
        const MOTIVO_TXT = {
            topada_por_brecha: "topado: no se puede acreditar más que la brecha real entre lo facturado y lo pagado",
            sin_brecha: "sin brecha: lo facturado ya coincide con lo pagado, no hay NC que emitir",
            facturado_bajo_teorico: "lo facturado ya quedó por debajo del teórico -- no hay NC que emitir",
            sin_facturado: "no se sabe cuánto se facturó todavía -- sale el total del motor, sin topar",
            cabe_en_la_brecha: "cabe entera en la brecha facturado-pagado",
        };
        const hayPendiente = ctx.sugerido !== null && ctx.sugerido !== undefined;
        const difiere = hayPendiente && Math.abs(ctx.sugerido - total) > 0.01;
        const bannerPendiente = hayPendiente ? `
            <div style="margin:0 0 0.75rem;padding:0.6rem 0.8rem;border-radius:6px;background:${difiere ? '#fffbeb' : '#f0fdf4'};border:1px solid ${difiere ? '#fde68a' : '#bbf7d0'};font-size:0.85rem;">
                <strong>Pendiente por aplicar ahora: ${fmt2(ctx.sugerido)}</strong>
                ${difiere ? ` -- distinto del total que calculó el motor por reglas (${fmt2(total)}).` : ''}
                ${ctx.motivo ? `<div style="margin-top:2px;color:#475569;">${esc(MOTIVO_TXT[ctx.motivo] || ctx.motivo)}</div>` : (difiere ? `<div style="margin-top:2px;color:#475569;">Ya cubierto en lo que Odoo/una NC/un descuento de sistema ya reconoció.</div>` : '')}
            </div>` : '';

        const cont = document.getElementById("modal-detalle-reglas-body");
        if (cont) {
            cont.innerHTML = `
                <p style="margin:0 0 0.75rem;color:#475569;font-size:0.85rem;">
                    Orden <strong>${esc(soId)}</strong> — de dónde sale el descuento que el motor calculó.
                    Una fila por regla: si dice <em>sin regla</em>, el monto no viene de ninguna regla configurada.
                </p>
                ${bannerPendiente}
                <div class="table-wrapper"><table class="cxc-table">
                    <thead><tr><th>Origen</th><th>Regla</th><th>Detalle</th><th style="text-align:right">%</th><th style="text-align:right">Monto</th></tr></thead>
                    <tbody>${filas}</tbody>
                    <tfoot><tr><td colspan="4" style="text-align:right"><strong>Total calculado por el motor</strong></td><td style="text-align:right"><strong>${fmt2(total)}</strong></td></tr></tfoot>
                </table></div>`;
        }
        const modal = document.getElementById("modal-detalle-reglas");
        if (modal) modal.style.display = "flex";
    };

    window.cerrarDetalleReglas = function() {
        const modal = document.getElementById("modal-detalle-reglas");
        if (modal) modal.style.display = "none";
    };

    // ── Formulario único de reglas ────────────────────────────────────────
    // Paso 4 del plan de unificación. Antes había seis formularios, uno por
    // tabla, y cada uno ofrecía solo su propio subconjunto de campos: no se
    // podía armar un descuento por producto con ventana de pago, aunque el
    // motor lo soporta. Los 37 campos son un núcleo común más un bloque
    // corto por tipo; el desplegable decide cuál se muestra.
    window.actualizarVisibilidadBeneficioRU = function() {
        const tipo = document.getElementById("ru-tipo")?.value || "contado";
        const tBenef = document.getElementById("ru-tipo-beneficio")?.value || "descuento";
        const wPct = document.getElementById("ru-wrap-porcentaje");
        const wFijo = document.getElementById("ru-wrap-monto-fijo");
        if (wPct && wFijo) {
            wPct.style.display = tBenef === "monto_fijo" ? "none" : "";
            wFijo.style.display = tBenef === "monto_fijo" ? "" : "none";
        }
        if (tipo === "promocion") {
            const pBenef = document.getElementById("ru-promo-tipo-benef")?.value || "producto";
            const lbl = document.getElementById("ru-lbl-valor-promo");
            if (lbl) {
                lbl.textContent = pBenef === "porcentaje"
                    ? "Porcentaje promoción (%) (ej. 2 = 2%)"
                    : (pBenef === "monto_fijo" ? "Monto fijo promoción (USD)" : "Unidades de obsequio");
            }
        }
    };

    window.cambiarTipoRegla = function() {
        const tipo = document.getElementById("ru-tipo")?.value || "contado";
        const editando = Boolean(document.getElementById("form-regla-unificada")?.dataset.editRegla);
        document.querySelectorAll(".ru-bloque").forEach(b => {
            const tipos = (b.dataset.tipos || "").split(/\s+/);
            b.style.display = tipos.includes(tipo) ? "" : "none";
        });
        const uni = document.getElementById("ru-unidad");
        if (uni && tipo === "credito") uni.value = "LITROS";
        if (!editando) {
            const cob = document.getElementById("ru-cobertura-pago");
            const vTipo = document.getElementById("ru-ventana-tipo");
            const vDias = document.getElementById("ru-ventana-dias");
            const dPost = document.getElementById("ru-dias-post-pago");
            const etq = document.getElementById("ru-etiqueta");
            if (tipo === "contado") {
                if (cob) cob.value = "total_neto_iva";
                if (vTipo) vTipo.value = "entrega";
                if (vDias) vDias.value = "3";
                if (etq && !etq.value) etq.placeholder = "Ej: Contado o Pronto Pago";
            } else if (tipo === "recompra") {
                if (cob) cob.value = "no_requiere";
                if (vTipo) vTipo.value = "vencimiento";
                if (vDias) vDias.value = "3";
                if (dPost) dPost.value = "3";
            } else if (tipo === "diferencial") {
                if (cob) cob.value = "cualquiera";
            } else {
                if (cob) cob.value = "no_requiere";
                if (vTipo) vTipo.value = "no_aplica";
                if (vDias) vDias.value = "0";
            }
        }
        window.actualizarVisibilidadBeneficioRU();
    };

    window.guardarReglaUnificada = async function() {
        const v = (id, def) => {
            const el = document.getElementById(id);
            if (!el) return def;
            if (el.type === "checkbox") return el.checked;
            return el.value === "" ? def : el.value;
        };
        const num = (id, def) => {
            const raw = String(v(id, def)).replace(",", ".");
            const n = parseFloat(raw);
            return Number.isFinite(n) ? n : def;
        };
        const tipo = v("ru-tipo", "contado");
        const msg = document.getElementById("ru-mensaje");
        const form = document.getElementById("form-regla-unificada");

        const cobModo = v("ru-cobertura-pago", "no_requiere");
        const requierePagoPrevio = cobModo !== "no_requiere";
        const pagoPrevioMoneda = cobModo === "no_requiere" ? "cualquiera" : cobModo;

        const listasCsv = String(v("ru-listas-csv", "")).trim();
        const listasAplicables = listasCsv ? listasCsv : v("ru-listas", "*");

        const freq = v("ru-frecuencia", "una_vez");
        const soloPrimera = freq === "una_vez";
        const cicloCliente = freq === "una_vez" ? "solo_primera" : (freq === "solo_recurrentes" ? "solo_recurrentes" : "todas");

        const tipoBeneficio = tipo === "promocion"
            ? v("ru-promo-tipo-benef", "producto")
            : v("ru-tipo-beneficio", "descuento");
        const catDescuento = tipo === "volumen"
            ? v("ru-vol-categorias-descuento", "")
            : v("ru-categorias-descuento", "");

        const payload = {
            tipo_regla: tipo,
            regla_id: v("ru-regla-id", ""),
            etiqueta: v("ru-etiqueta", ""),
            descripcion: v("ru-descripcion", ""),
            marca: getM2MCheckedValues(form, ".m2m-ru-marca") || "*",
            categoria: getCategoriaCombinada(form, "ru"),
            unidad_medida: v("ru-unidad", "UNIDADES"),
            vigencia_desde: v("ru-desde", ""),
            vigencia_hasta: v("ru-hasta", ""),
            activo: tipo === "exclusion" ? v("ru-excl-activo", true) : v("ru-activo", true),
            listas_aplicables: listasAplicables,
            listas_excluidas: v("ru-listas-excluidas", ""),
            monedas_aplicables: v("ru-monedas-aplicables", "*"),
            monedas_excluidas: v("ru-monedas-excluidas", ""),
            requiere_pago_previo: requierePagoPrevio,
            pago_previo_moneda: pagoPrevioMoneda,
            aplica_a: v("ru-aplica-a", "linea"),
            ventana_pago_tipo: v("ru-ventana-tipo", "no_aplica"),
            ventana_pago_dias: num("ru-ventana-dias", 0),
            ventana_dias_tipo: v("ru-ventana-dias-tipo", "calendario"),
            dias_max_post_pago: num("ru-dias-post-pago", 0),
            solo_primera_compra: soloPrimera,
            ciclo_cliente: cicloCliente,
            porcentaje_es_humano: true,
            tipo_beneficio: tipoBeneficio,
            porcentaje: num("ru-porcentaje", 0),
            monto_fijo: num("ru-monto-fijo", 0),
            min_unidades: num("ru-min", 0),
            max_unidades: num("ru-max", 999999),
            tipo_evaluacion: v("ru-evaluacion", "orden"),
            dias_evaluacion: num("ru-dias-eval", 30),
            filtro_historial: v("ru-filtro-historial", "todas"),
            modo_desempate: v("ru-modo-desempate", "mayor_pct"),
            productos: (() => {
                const fromSel = Array.from(
                    document.getElementById("ru-productos")?.selectedOptions || []
                ).map(o => o.value.trim()).filter(Boolean);
                const fromCsv = String(v("ru-productos-csv", ""))
                    .split(",")
                    .map(s => s.trim())
                    .filter(Boolean);
                return Array.from(new Set([...fromSel, ...fromCsv])).join(",");
            })(),
            productos_excluidos: v("ru-productos-excluidos", ""),
            regalo_tipo: v("ru-regalo", "solo_uno"),
            modo_escalado: v("ru-modo-escalado", "fijo"),
            tope_unidades_regalo: num("ru-tope-regalo", 0),
            valor: num("ru-valor", 0),
            compra_minima: num("ru-compra-minima", 0),
            categorias_aplica: v("ru-categorias-aplica", "Comercial"),
            categorias_descuento: catDescuento,
            descuento_fallback: num("ru-fallback", 0),
            tipo_diferencial: v("ru-tipo-dif", "fijo_35_ves_usd"),
            porcentaje_fijo: num("ru-tope", 35),
            dias_credito_max: num("ru-dias-credito", 30),
            segmento_cliente: v("ru-segmento-cliente", "*"),
            clientes_aplicables: v("ru-clientes-aplicables", ""),
            ordenes_aplicables: v("ru-ordenes-aplicables", ""),
            exige_sin_mora: v("ru-exige-sin-mora", false),
            exige_sin_huerfanos: v("ru-exige-sin-huerfanos", false),
            tope_usd: num("ru-tope-usd", 0),
            regla_tipo_a: v("ru-excl-a", ""),
            regla_tipo_b: v("ru-excl-b", ""),
            modo_resolucion: v("ru-excl-modo", "mayor_monto"),
        };
        if (msg) { msg.textContent = "Guardando..."; msg.style.color = "#64748b"; }
        try {
            const res = await fetch("/api/config/regla", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (res.ok) {
                window.limpiarFormularioReglaUnificada();
                if (msg) { msg.textContent = "✓ " + (data.message || "Guardada."); msg.style.color = "#059669"; }
                if (typeof loadReglasConsolidadas === "function") loadReglasConsolidadas();
                if (typeof loadExclusiones === "function") loadExclusiones();
                if (typeof loadReglasDiasCredito === "function") loadReglasDiasCredito();
            } else {
                if (msg) { msg.textContent = "✕ " + (data.detail || "No se pudo guardar."); msg.style.color = "#dc2626"; }
            }
        } catch (err) {
            if (msg) { msg.textContent = "✕ Error de red."; msg.style.color = "#dc2626"; }
            console.error("Error guardando la regla:", err);
        }
    };

    window.btnDetalleReglas = function(item) {
        const det = item && item.descuentos_detalle ? item.descuentos_detalle : [];
        const btnOrden = item && item.so_id
            ? `<button class="btn btn-secondary" onclick="abrirModalDetalleOrden('${item.so_id}')" style="padding:0.25rem 0.55rem;font-size:0.75rem;margin-left:0.25rem;" title="Abrir Detalle de Orden para seleccionar individualmente qué descuentos aplican">👁 Detalle Orden</button>`
            : '';
        if (!det.length) return `<span style="opacity:.5;font-size:.75rem">sin reglas</span>${btnOrden}`;
        const payload = encodeURIComponent(JSON.stringify(det));
        const sugerido = (item.nc_subtotal !== undefined && item.nc_subtotal !== null)
            ? item.nc_subtotal
            : item.descuento_pendiente_por_aplicar;
        const ctx = encodeURIComponent(JSON.stringify({
            sugerido: (typeof sugerido === "number") ? sugerido : null,
            motivo: item.nc_motivo || null,
        }));
        return `<button class="btn btn-secondary" onclick="verDetalleReglas('${item.so_id}', '${payload}', '${ctx}')" style="padding:0.25rem 0.6rem;font-size:0.75rem;" title="Ver de qué reglas viene el descuento total que calculó el motor">Reglas</button>${btnOrden}`;
    };

    window.btnDescuentoNoOtorgado = function() {
        return '';
    };

    window.marcarDescuentoNoOtorgado = async function(soId, noOtorgado, recargar) {
        let motivo = '';
        let quien = '';
        if (noOtorgado) {
            motivo = prompt(
                `${soId} — ¿por qué NO se le otorgó el descuento?

` +
                `El monto vuelve a la cuenta por cobrar y la orden deja de pedir nota de crédito.`,
                "El cliente pagó completo, no se le ofreció descuento");
            if (motivo === null) return;
            quien = prompt("¿Quién lo marca?", "Dirección / Administración");
            if (quien === null) return;
        } else if (!confirm(`${soId}: el descuento vuelve a contar como comprometido y baja de la cuenta por cobrar. ¿Confirmas?`)) {
            return;
        }
        try {
            const res = await fetch("/api/ventas/descuento-no-otorgado", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    so_id: soId, no_otorgado: noOtorgado,
                    motivo: motivo, marcado_por: quien || "Dirección / Administración"
                })
            });
            if (res.ok) {
                const data = await res.json();
                alert("✅ " + (data.message || "Listo."));
                if (typeof window[recargar] === "function") window[recargar]();
            } else {
                alert("❌ No se pudo registrar el cambio.");
            }
        } catch (err) {
            console.error("Error marcando descuento no otorgado:", err);
        }
    };

    window.btnAceptarDiscrepancia = function(item) {
        if (!item || !item.discrepancia_id) return '';
        const reabierta = item.reabierta
            ? '<span class="state-badge" style="background:#fef3c7; color:#92400e; margin-right:0.35rem;" title="Se acepto antes, pero los montos cambiaron">reabierta</span>'
            : '';
        const payload = encodeURIComponent(JSON.stringify({
            discrepancia_id: item.discrepancia_id,
            so_id: String(item.so_id || ''),
            factura_id: String(item.factura_id || 'N/A'),
            tipo_discrepancia: String(item.tipo_discrepancia || ''),
            huella: String(item.huella || ''),
            detalle: String(item.detalle || item.causa_probable || '')
        }));
        return reabierta + `<button class="btn btn-secondary" onclick="aceptarDiscrepancia('${payload}')" style="padding:0.25rem 0.6rem; font-size:0.75rem;">Aceptar</button>`;
    };

    window.aceptarDiscrepancia = async function(payloadJson) {
        const base = JSON.parse(decodeURIComponent(payloadJson));
        const motivo = prompt(
            `Motivo para aceptar esta discrepancia (${base.so_id} - ${base.tipo_discrepancia}):

` +
            `Sale de su bandeja y pasa al historial. Si los montos que la originaron cambian, vuelve a aparecer.`,
            "Revisado y aceptado en auditoría");
        if (motivo === null) return;
        const quien = prompt("¿Quién la acepta?", "Dirección / Auditor");
        if (quien === null) return;
        try {
            const res = await fetch("/api/auditoria/aceptar-discrepancia", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(Object.assign({}, base, {
                    motivo_aceptacion: motivo, aprobado_por: quien
                }))
            });
            if (res.ok) {
                const data = await res.json();
                alert("✅ " + (data.message || "Discrepancia aceptada."));
                loadAuditoria();
            } else {
                alert("❌ Error al aceptar la discrepancia.");
            }
        } catch (err) {
            console.error("Error aceptando discrepancia:", err);
        }
    };

    // Auto-refresh Dashboard every 30 seconds
    setInterval(() => {
        const activeTab = document.querySelector(".tab-navigation .active");
        if (activeTab && activeTab.dataset.page === "dashboard") {
            if (typeof loadTasasPromedios === "function") loadTasasPromedios();
        }
    }, 30000);

    // ===================================================================
    // BANCOS: ingesta de estados de cuenta (fase 1). Ver docs/BANCOS.md.
    // ===================================================================
    const _bancosEsc = (v) => String(v == null ? "" : v)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    const _bancosNum = new Intl.NumberFormat("es-VE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const _bancosTasa = new Intl.NumberFormat("es-VE", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
    const _bancosMonto = (v) => v == null ? "—" : _bancosNum.format(v);
    const _bancosFecha = (iso) => {
        if (!iso) return "—";
        const [a, m, d] = String(iso).slice(0, 10).split("-");
        return `${d}/${m}/${a}`;
    };
    const _BANCOS_MAX_FILAS = 1000;
    let _bancosMovimientos = [];
    let _bancosParsersCargados = false;

    async function _bancosGet(url) {
        const res = await fetch(url);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || `Error ${res.status}`);
        return data;
    }

    async function _bancosCargarParsers() {
        if (_bancosParsersCargados) return;
        const data = await _bancosGet("/api/bancos/parsers");
        const opciones = data.bancos.map(b => `<option value="${_bancosEsc(b)}">${_bancosEsc(b)}</option>`).join("");
        document.getElementById("bancos-carga-banco").innerHTML = `<option value="">Banco...</option>${opciones}`;
        document.getElementById("bancos-mov-banco").innerHTML = `<option value="">Todos los bancos</option>${opciones}`;
        document.getElementById("bancos-conc-banco").innerHTML = `<option value="">Todos los bancos</option>${opciones}`;
        _bancosParsersCargados = true;
    }

    async function loadBancosSaldos() {
        const body = document.getElementById("bancos-saldos-body");
        try {
            const data = await _bancosGet("/api/bancos/saldos");
            const alertas = data.cuentas.reduce((n, c) => n + c.alertas.length, 0);
            document.getElementById("bancos-total-usd").textContent = "$ " + _bancosMonto(data.total_usd);
            document.getElementById("bancos-total-ves").textContent = "Bs " + _bancosMonto(data.total_ves);
            document.getElementById("bancos-n-cuentas").textContent = data.cuentas.length;
            document.getElementById("bancos-sin-tasa").textContent = data.cuentas_sin_tasa.length
                ? "Sin tasa (fuera del total): " + data.cuentas_sin_tasa.join(", ")
                : "Todas convertidas";
            const nAlertas = document.getElementById("bancos-n-alertas");
            nAlertas.textContent = alertas;
            nAlertas.style.color = alertas ? "#e11d48" : "";
            if (!data.cuentas.length) {
                body.innerHTML = `<tr><td colspan="9" class="table-empty">Todavía no hay estados de cuenta cargados.</td></tr>`;
                return;
            }
            body.innerHTML = data.cuentas.map(c => {
                const estado = c.alertas.length
                    ? `<span class="semaphore rojo">Revisar</span><div style="font-size:0.72rem; color:#be123c; margin-top:0.3rem;">${c.alertas.map(_bancosEsc).join("<br>")}</div>`
                    : `<span class="semaphore verde">Cuadra</span>`;
                return `<tr>
                    <td><strong>${_bancosEsc(c.banco)}</strong></td>
                    <td>${_bancosEsc(c.moneda)}</td>
                    <td>${_bancosFecha(c.fecha_corte)}</td>
                    <td style="text-align:right;">${_bancosMonto(c.saldo)}</td>
                    <td style="text-align:right;">${c.tasa_bcv == null ? "—" : _bancosTasa.format(c.tasa_bcv)}</td>
                    <td style="text-align:right;">${_bancosMonto(c.saldo_usd)}</td>
                    <td style="text-align:right;">${_bancosMonto(c.saldo_ves)}</td>
                    <td>${c.cortes}${c.cortes_sin_cuadrar ? ` <span style="color:#be123c;">(${c.cortes_sin_cuadrar} sin cuadrar)</span>` : ""}</td>
                    <td>${estado}</td>
                </tr>`;
            }).join("");
        } catch (err) {
            body.innerHTML = `<tr><td colspan="9" class="table-empty">❌ ${_bancosEsc(err.message)}</td></tr>`;
        }
    }

    async function loadBancosArchivos() {
        const body = document.getElementById("bancos-archivos-body");
        try {
            const data = await _bancosGet("/api/bancos/archivos");
            if (!data.archivos.length) {
                body.innerHTML = `<tr><td colspan="10" class="table-empty">Sin archivos cargados.</td></tr>`;
                return;
            }
            body.innerHTML = data.archivos.map(a => `<tr>
                <td style="white-space:nowrap;">${_bancosFecha(a.cargado_en)} ${_bancosEsc(String(a.cargado_en || "").slice(11, 16))}</td>
                <td><strong>${_bancosEsc(a.banco)}</strong></td>
                <td>${_bancosEsc(a.nombre_archivo)}</td>
                <td style="white-space:nowrap;">${_bancosFecha(a.fecha_desde)} – ${_bancosFecha(a.fecha_hasta)}</td>
                <td style="text-align:right;">${a.n_movimientos}</td>
                <td style="text-align:right;">${a.n_nuevos}</td>
                <td style="text-align:right;">${_bancosMonto(a.saldo_final)}</td>
                <td>${a.cuadra ? '<span class="semaphore verde">Sí</span>' : '<span class="semaphore rojo">No</span>'}</td>
                <td style="font-size:0.75rem; color:#475569; max-width:360px;">${_bancosEsc(a.observaciones) || "—"}</td>
                <td style="font-size:0.75rem;">${_bancosEsc(a.cargado_por)}</td>
            </tr>`).join("");
        } catch (err) {
            body.innerHTML = `<tr><td colspan="10" class="table-empty">❌ ${_bancosEsc(err.message)}</td></tr>`;
        }
    }

    function _bancosFiltros(conCategoria) {
        const p = new URLSearchParams();
        const banco = document.getElementById("bancos-mov-banco").value;
        const desde = document.getElementById("bancos-mov-desde").value;
        const hasta = document.getElementById("bancos-mov-hasta").value;
        if (banco) p.set("banco", banco);
        if (desde) p.set("desde", desde);
        if (hasta) p.set("hasta", hasta);
        if (conCategoria) {
            const cat = document.getElementById("bancos-mov-categoria").value;
            if (cat) p.set("categoria", cat);
        }
        return p;
    }

    function _renderBancosMovimientos() {
        const body = document.getElementById("bancos-mov-body");
        const q = (document.getElementById("bancos-mov-buscar").value || "").trim().toUpperCase();
        const filas = q
            ? _bancosMovimientos.filter(m => m.descripcion.toUpperCase().includes(q) || m.referencia.toUpperCase().includes(q))
            : _bancosMovimientos;
        const deb = filas.reduce((s, m) => s + m.debito, 0);
        const cre = filas.reduce((s, m) => s + m.credito, 0);
        document.getElementById("bancos-mov-resumen").textContent =
            `${filas.length} movimientos · Débitos ${_bancosMonto(deb)} · Créditos ${_bancosMonto(cre)}` +
            (filas.length > _BANCOS_MAX_FILAS ? ` · se muestran los primeros ${_BANCOS_MAX_FILAS}; usa los filtros o el Excel` : "");
        if (!filas.length) {
            body.innerHTML = `<tr><td colspan="8" class="table-empty">Sin movimientos para estos filtros.</td></tr>`;
            return;
        }
        body.innerHTML = filas.slice(0, _BANCOS_MAX_FILAS).map(m => {
            const porRevisar = m.categoria.includes("por_revisar");
            return `<tr>
                <td style="white-space:nowrap;">${_bancosFecha(m.fecha)}</td>
                <td>${_bancosEsc(m.banco)}</td>
                <td>${_bancosEsc(m.referencia) || "—"}</td>
                <td>${_bancosEsc(m.descripcion)}</td>
                <td style="text-align:right; color:${m.debito ? "#be123c" : "#94a3b8"};">${m.debito ? _bancosMonto(m.debito) : "—"}</td>
                <td style="text-align:right; color:${m.credito ? "#047857" : "#94a3b8"};">${m.credito ? _bancosMonto(m.credito) : "—"}</td>
                <td style="text-align:right;">${_bancosMonto(m.saldo)}</td>
                <td><span class="state-badge${porRevisar ? " abierta" : ""}" title="Regla: ${_bancosEsc(m.regla)}">${_bancosEsc(m.categoria)}</span></td>
            </tr>`;
        }).join("");
    }

    async function loadBancosMovimientos() {
        const body = document.getElementById("bancos-mov-body");
        body.innerHTML = `<tr><td colspan="8" class="table-empty">Cargando...</td></tr>`;
        try {
            const data = await _bancosGet("/api/bancos/movimientos?" + _bancosFiltros(true).toString());
            _bancosMovimientos = data.movimientos;
            const sel = document.getElementById("bancos-mov-categoria");
            const actual = sel.value;
            const cats = new Set([...sel.options].map(o => o.value).filter(Boolean));
            _bancosMovimientos.forEach(m => cats.add(m.categoria));
            sel.innerHTML = `<option value="">Todas las categorías</option>` +
                [...cats].sort().map(c => `<option value="${_bancosEsc(c)}">${_bancosEsc(c)}</option>`).join("");
            sel.value = actual;
            _renderBancosMovimientos();
        } catch (err) {
            body.innerHTML = `<tr><td colspan="8" class="table-empty">❌ ${_bancosEsc(err.message)}</td></tr>`;
        }
    }
    window.loadBancosMovimientos = loadBancosMovimientos;

    async function _bancosSesion() {
        // En una carga directa de /bancos, initCurrentPage() corre antes de que
        // initUserSession() termine (mismo caso que Configuración, 25-sep-2026):
        // si la sesión todavía no está, se pide acá.
        if (currentUserSession) return currentUserSession;
        try {
            const res = await fetch("/api/auth/me");
            return res.ok ? await res.json() : null;
        } catch (err) {
            return null;
        }
    }

    async function loadBancos() {
        // Cada sección según el permiso de la persona (cxc/permisos.py); la API
        // exige lo mismo, esto solo evita mostrar lo que respondería 403.
        const u = await _bancosSesion();
        const puede = (p) => !!u && (u.rol === "admin" || (u.permisos || []).includes(p));
        const cargar = puede("bancos.cargar"), ver = puede("bancos.ver"), conciliar = puede("bancos.conciliar");
        const mostrar = (id, si) => { const el = document.getElementById(id); if (el) el.style.display = si ? "" : "none"; };
        mostrar("bancos-carga-panel", cargar);
        mostrar("bancos-saldos-panel", ver);
        mostrar("bancos-archivos-panel", cargar || ver);
        mostrar("bancos-mov-panel", ver);
        mostrar("bancos-conc-panel", ver || conciliar);
        mostrar("bancos-conc-generar", conciliar);
        _bancosConcAdmin = conciliar;
        try {
            await _bancosCargarParsers();
        } catch (err) {
            console.error("Bancos: no se pudo cargar la lista de bancos", err);
        }
        await Promise.all([
            ver ? loadBancosSaldos() : null,
            cargar || ver ? loadBancosArchivos() : null,
            ver ? loadBancosMovimientos() : null,
            ver || conciliar ? loadBancosConciliacion() : null,
        ]);
    }
    window.loadBancos = loadBancos;

    window.descargarBancosExcel = function() {
        window.location.href = "/api/bancos/consolidado.xlsx";
    };

    window.descargarBancosCsvOdoo = function() {
        const p = _bancosFiltros(false).toString();
        window.location.href = "/api/bancos/odoo-extracto.csv" + (p ? "?" + p : "");
    };

    // --- Pre-conciliación (fase 2): las reglas proponen, una persona decide. ---
    let _bancosConc = [];
    let _bancosConcAdmin = false;
    const _BANCOS_CONC_ESTADO = {
        pendiente: ["Pendiente", ""],
        aprobada: ["Aprobada", "verde"],
        corregida: ["Corregida", "verde"],
        rechazada: ["Rechazada", "rojo"],
    };
    const _bancosChico = (html) => `<div style="font-size:0.72rem; color:#64748b; margin-top:0.2rem;">${html}</div>`;

    function _bancosConcPropuesta(p) {
        const cands = p.candidatos || [];
        if (p.tipo === "pago") {
            const c = cands.find(x => x.id === p.pago_id) || {};
            const detalle = [c.partner, c.fecha ? _bancosFecha(c.fecha) : "", c.memo].filter(Boolean).map(_bancosEsc).join(" · ");
            return `<strong>${_bancosEsc(p.pago_nombre || ("Pago #" + p.pago_id))}</strong>` +
                (detalle ? _bancosChico(detalle) : "") +
                (c.ya_conciliado ? `<div style="font-size:0.72rem; color:#b45309;">Ya conciliado en Odoo</div>` : "") +
                _bancosChico(_bancosEsc(String(p.motivo || "").replace(" (ya conciliado en Odoo)", "")));
        }
        if (p.tipo === "cuenta") {
            return `<strong>${_bancosEsc(p.cuenta)}</strong>` + _bancosChico(_bancosEsc(`${p.regla} · ${p.motivo}`));
        }
        if (p.tipo === "ambiguo") {
            return `<span style="color:#b45309; font-weight:600;">Ambigua</span>: ${cands.length} pagos posibles` +
                _bancosChico(_bancosEsc(p.motivo));
        }
        return `<span style="color:#94a3b8;">Sin propuesta</span>` + _bancosChico(_bancosEsc(p.motivo || ""));
    }

    function _bancosConcAcciones(p, i) {
        if (!_bancosConcAdmin) return "—";
        const b = (accion, texto, clase) =>
            `<button type="button" class="${clase}" data-conc-accion="${accion}" data-conc-i="${i}" style="padding:0.25rem 0.6rem; font-size:0.75rem; margin:0.1rem;">${texto}</button>`;
        if (p.estado !== "pendiente") return b("reabrir", "Reabrir", "btn-secondary");
        return (["pago", "cuenta"].includes(p.tipo) ? b("aprobar", "✓ Aprobar", "btn-primary") : "") +
            b("corregir", "Corregir", "btn-secondary") + b("rechazar", "Rechazar", "btn-secondary");
    }

    function _renderBancosConciliacion(resumen) {
        const body = document.getElementById("bancos-conc-body");
        const est = resumen ? Object.entries(resumen.estado).map(([k, v]) => `${v} ${k}`).join(" · ") : "";
        const tip = resumen ? Object.entries(resumen.tipo).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ") : "";
        document.getElementById("bancos-conc-resumen").textContent =
            `${_bancosConc.length} movimientos` + (est ? ` · ${est}` : "") + (tip ? ` · propuestas: ${tip}` : "") +
            (_bancosConc.length > _BANCOS_MAX_FILAS ? ` · se muestran los primeros ${_BANCOS_MAX_FILAS}` : "");
        if (!_bancosConc.length) {
            body.innerHTML = `<tr><td colspan="7" class="table-empty">Sin propuestas para estos filtros${_bancosConcAdmin ? ". Usa “Generar propuestas”." : "."}</td></tr>`;
            return;
        }
        body.innerHTML = _bancosConc.slice(0, _BANCOS_MAX_FILAS).map((p, i) => {
            const [etq, color] = _BANCOS_CONC_ESTADO[p.estado] || [p.estado, ""];
            const quien = p.decidida_por ? _bancosChico(`${_bancosEsc(p.decidida_por)} · ${_bancosFecha(p.decidida_en)}`) : "";
            return `<tr id="bancos-conc-fila-${i}">
                <td style="white-space:nowrap;">${_bancosFecha(p.fecha)}</td>
                <td>${_bancosEsc(p.banco)}</td>
                <td>${_bancosEsc(p.descripcion)}${p.referencia ? _bancosChico("Ref. " + _bancosEsc(p.referencia)) : ""}</td>
                <td style="text-align:right; white-space:nowrap; color:${p.monto < 0 ? "#be123c" : "#047857"};">${_bancosMonto(p.monto)} <span style="color:#94a3b8; font-size:0.7rem;">${_bancosEsc(p.moneda)}</span></td>
                <td style="max-width:340px;">${_bancosConcPropuesta(p)}</td>
                <td><span class="semaphore ${color}">${_bancosEsc(etq)}</span>${quien}</td>
                <td style="white-space:nowrap;">${_bancosConcAcciones(p, i)}</td>
            </tr>`;
        }).join("");
    }

    async function loadBancosConciliacion() {
        const body = document.getElementById("bancos-conc-body");
        body.innerHTML = `<tr><td colspan="7" class="table-empty">Cargando...</td></tr>`;
        const q = new URLSearchParams();
        for (const [param, id] of [["banco", "bancos-conc-banco"], ["estado", "bancos-conc-estado"], ["tipo", "bancos-conc-tipo"]]) {
            const v = document.getElementById(id).value;
            if (v) q.set(param, v);
        }
        try {
            const data = await _bancosGet("/api/bancos/conciliacion?" + q.toString());
            _bancosConc = data.items;
            _renderBancosConciliacion(data.resumen);
        } catch (err) {
            body.innerHTML = `<tr><td colspan="7" class="table-empty">❌ ${_bancosEsc(err.message)}</td></tr>`;
        }
    }
    window.loadBancosConciliacion = loadBancosConciliacion;

    window.descargarBancosAprobadas = function() {
        // Las fechas son de cuándo se DECIDIÓ: "lo aprobado hoy" sin repetir lo de ayer.
        const p = new URLSearchParams();
        const banco = document.getElementById("bancos-conc-banco").value;
        const desde = document.getElementById("bancos-conc-exp-desde").value;
        const hasta = document.getElementById("bancos-conc-exp-hasta").value;
        if (banco) p.set("banco", banco);
        if (desde) p.set("desde", desde);
        if (hasta) p.set("hasta", hasta);
        const q = p.toString();
        window.location.href = "/api/bancos/conciliacion/aprobadas.xlsx" + (q ? "?" + q : "");
    };

    window.generarBancosPropuestas = async function() {
        const btn = document.getElementById("bancos-conc-generar");
        const out = document.getElementById("bancos-conc-resumen");
        const banco = document.getElementById("bancos-conc-banco").value;
        btn.disabled = true;
        out.textContent = "Leyendo pagos de Odoo y corriendo las reglas...";
        try {
            const res = await fetch("/api/bancos/conciliacion/generar" + (banco ? "?banco=" + encodeURIComponent(banco) : ""), { method: "POST" });
            const r = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(r.detail || `Error ${res.status}`);
            await loadBancosConciliacion();
            out.textContent = `Propuestas: ${r.nuevas} nuevas, ${r.actualizadas} actualizadas, ${r.ya_decididas} ya decididas (no se tocan). ` + out.textContent;
        } catch (err) {
            out.textContent = "❌ " + err.message;
        } finally {
            btn.disabled = false;
        }
    };

    function _bancosConcEditor(i, accion) {
        const p = _bancosConc[i];
        document.querySelectorAll(".bancos-conc-editor").forEach(el => el.remove());
        const fila = document.getElementById(`bancos-conc-fila-${i}`);
        let campos = "";
        if (accion === "corregir") {
            const ops = (p.candidatos || []).map(c =>
                `<option value="${c.id}">${_bancosEsc([c.nombre || ("#" + c.id), c.partner, c.fecha ? _bancosFecha(c.fecha) : "", c.memo].filter(Boolean).join(" · "))}</option>`).join("");
            campos = `<label style="font-size:0.8rem;">Pago de Odoo
                    <select class="filter-select" data-conc-campo="pago"><option value="">—</option>${ops}</select></label>
                <label style="font-size:0.8rem;">o id de pago <input type="number" min="1" class="filter-select" data-conc-campo="pago_libre" style="width:7rem; cursor:text;"></label>
                <label style="font-size:0.8rem;">o cuenta <input type="text" class="filter-select" data-conc-campo="cuenta" placeholder="6.2.1.1.01.02 Bank Fees" style="min-width:16rem; cursor:text;"></label>`;
        }
        const obligatorio = accion === "rechazar" || accion === "reabrir";
        const textoBtn = { corregir: "Guardar corrección", rechazar: "Rechazar", reabrir: "Reabrir" }[accion];
        const tr = document.createElement("tr");
        tr.className = "bancos-conc-editor";
        tr.innerHTML = `<td colspan="7" style="background:#f8fafc;">
            <div style="display:flex; gap:0.75rem; align-items:center; flex-wrap:wrap;">
                ${campos}
                <label style="font-size:0.8rem;">Comentario${obligatorio ? " (obligatorio)" : ""}
                    <input type="text" class="filter-select" data-conc-campo="comentario" style="min-width:16rem; cursor:text;"></label>
                <button type="button" class="btn-primary" data-conc-confirmar="${accion}" data-conc-i="${i}" style="padding:0.3rem 0.8rem; font-size:0.8rem;">${textoBtn}</button>
                <button type="button" class="btn-secondary" data-conc-cancelar="1" style="padding:0.3rem 0.8rem; font-size:0.8rem;">Cancelar</button>
                <span data-conc-error style="color:#be123c; font-size:0.8rem;"></span>
            </div></td>`;
        fila.after(tr);
    }

    async function _bancosConcDecidir(i, accion, editor) {
        const p = _bancosConc[i];
        const valor = (campo) => {
            const el = editor && editor.querySelector(`[data-conc-campo="${campo}"]`);
            return el ? el.value.trim() : "";
        };
        const body = { accion, comentario: valor("comentario") };
        if (accion === "corregir") {
            const pago = valor("pago") || valor("pago_libre");
            if (pago) body.pago_id = Number(pago);
            if (valor("cuenta")) body.cuenta = valor("cuenta");
        }
        const error = editor ? editor.querySelector("[data-conc-error]") : null;
        try {
            const res = await fetch(`/api/bancos/conciliacion/${encodeURIComponent(p.huella)}/decidir`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body),
            });
            const r = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(typeof r.detail === "string" ? r.detail : `Error ${res.status}`);
            await loadBancosConciliacion();
        } catch (err) {
            if (error) error.textContent = "❌ " + err.message;
            else document.getElementById("bancos-conc-resumen").textContent = "❌ " + err.message;
        }
    }

    const _bancosConcBody = document.getElementById("bancos-conc-body");
    if (_bancosConcBody) {
        _bancosConcBody.addEventListener("click", (e) => {
            const btn = e.target.closest("button");
            if (!btn) return;
            if (btn.dataset.concCancelar) {
                btn.closest(".bancos-conc-editor").remove();
                return;
            }
            const i = Number(btn.dataset.concI);
            if (btn.dataset.concConfirmar) {
                _bancosConcDecidir(i, btn.dataset.concConfirmar, btn.closest(".bancos-conc-editor"));
                return;
            }
            const accion = btn.dataset.concAccion;
            if (accion === "aprobar") _bancosConcDecidir(i, "aprobar", null);
            else if (accion) _bancosConcEditor(i, accion);
        });
    }
    for (const id of ["bancos-conc-estado", "bancos-conc-tipo", "bancos-conc-banco"]) {
        const el = document.getElementById(id);
        if (el) el.addEventListener("change", loadBancosConciliacion);
    }

    const _bancosBuscarEl = document.getElementById("bancos-mov-buscar");
    if (_bancosBuscarEl) _bancosBuscarEl.addEventListener("input", _renderBancosMovimientos);
    const _bancosCatEl = document.getElementById("bancos-mov-categoria");
    if (_bancosCatEl) _bancosCatEl.addEventListener("change", loadBancosMovimientos);

    const _bancosForm = document.getElementById("bancos-carga-form");
    if (_bancosForm) {
        _bancosForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const banco = document.getElementById("bancos-carga-banco").value;
            const input = document.getElementById("bancos-carga-archivo");
            const btn = document.getElementById("bancos-carga-btn");
            const out = document.getElementById("bancos-carga-resultado");
            if (!banco || !input.files.length) return;
            const fd = new FormData();
            fd.append("banco", banco);
            fd.append("archivo", input.files[0]);
            btn.disabled = true;
            out.innerHTML = `<p style="color:#475569;">Procesando ${_bancosEsc(input.files[0].name)}...</p>`;
            try {
                const res = await fetch("/api/bancos/importar", { method: "POST", body: fd });
                const r = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(r.detail || `Error ${res.status}`);
                const color = r.ya_cargado ? "#475569" : (r.cuadra ? "#047857" : "#b45309");
                const titulo = r.ya_cargado
                    ? "Este archivo ya estaba cargado: no se agregó nada."
                    : `${r.nuevos} movimientos nuevos de ${r.movimientos} (${_bancosFecha(r.desde)} – ${_bancosFecha(r.hasta)}).`;
                const cuadra = r.cuadra
                    ? "La cadena de saldos cuadra al céntimo."
                    : "⚠️ La cadena de saldos NO cuadra: se guardó igual, revisa las observaciones.";
                out.innerHTML = `<div style="border-left:4px solid ${color}; padding:0.5rem 0.85rem; background:#f8fafc; border-radius:6px;">
                    <strong style="color:${color};">${_bancosEsc(r.banco)} · ${_bancosEsc(r.archivo)}</strong>
                    <div>${titulo} ${cuadra}</div>
                    ${r.observaciones ? `<div style="font-size:0.75rem; color:#475569; margin-top:0.25rem;">${_bancosEsc(r.observaciones)}</div>` : ""}
                </div>`;
                input.value = "";
                await Promise.all([loadBancosSaldos(), loadBancosArchivos(), loadBancosMovimientos()]);
            } catch (err) {
                out.innerHTML = `<div style="border-left:4px solid #e11d48; padding:0.5rem 0.85rem; background:#fff1f2; border-radius:6px; color:#9f1239;">❌ ${_bancosEsc(err.message)}</div>`;
            } finally {
                btn.disabled = false;
            }
        });
    }

    // ===================================================================
    // CAPTURAS TELEGRAM: borradores de los bots y su envío a Odoo.
    // API: GET /api/bots/capturas, GET /api/bots/capturas/{id},
    //      POST /api/bots/capturas/{id}/reintentar. Ver docs del PR.
    // ===================================================================
    const _CAP_PAGINA = 25;
    const _CAP_MAX_BUSQUEDA = 500;   // la API no filtra por texto: con búsqueda se traen hasta N y se filtra aquí
    // «Completar» necesita POST /api/bots/capturas/{id}/completar, que hoy solo acepta la llave del bot
    // (X-Bot-Key), no la sesión de una persona. Cuando el backend lo abra a sesión, basta poner esto en true.
    const _CAP_COMPLETAR_POR_SESION = false;
    const _CAP_ESTADOS = {
        PENDIENTE: ["Pendiente", "amarillo"],
        INCOMPLETO: ["Incompleto", "amarillo"],
        ERROR: ["Error", "rojo"],
        ENVIADO: ["Enviado", "verde"],
    };
    const _CAP_TIPOS = {
        pedido: "Pedido",
        contacto: "Contacto",
        pago: "Pago de cliente",
        pago_proveedor: "Pago a proveedor",
        proveedor: "Proveedor",
        factura_proveedor: "Factura de proveedor",
        gasto: "Gasto (compra menor)",
    };
    let _capOffset = 0;
    let _capItems = [];          // filas visibles en la tabla (para abrir el detalle)
    let _capPuedeGestionar = false;
    let _capCargaId = 0;         // descarta respuestas viejas si el usuario cambia de filtro rápido

    const _capEsc = (v) => _bancosEsc(v);
    const _capTexto = (v) => (v == null || v === "" ? "—" : _capEsc(v));
    const _capMonto = (v) => {
        const n = Number(v);
        return v == null || v === "" || !Number.isFinite(n) ? "—" : _bancosNum.format(n);
    };
    const _capFechaHora = (iso) => {
        if (!iso) return "—";
        const d = new Date(iso);
        if (isNaN(d)) return _capEsc(String(iso).slice(0, 16).replace("T", " "));
        return d.toLocaleString("es-VE", {
            timeZone: "America/Caracas", day: "2-digit", month: "2-digit", year: "numeric",
            hour: "2-digit", minute: "2-digit", hour12: false,
        });
    };
    const _capFechaSolo = (iso) => (iso ? _bancosFecha(iso) : "—");

    async function _capSesion() { return _bancosSesion(); }

    async function _capGet(url) {
        const res = await fetch(url);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || data.error || `Error ${res.status}`);
        return data;
    }

    function _capBadge(estado) {
        const [txt, clase] = _CAP_ESTADOS[estado] || [estado || "—", ""];
        return `<span class="semaphore ${clase}">${_capEsc(txt)}</span>`;
    }

    // Una línea de resumen legible por tipo (lo que la gente busca de un vistazo).
    function _capResumen(c) {
        const p = c.payload || {};
        const gris = (t) => `<div class="cap-sub">${t}</div>`;
        if (c.kind === "pedido") {
            const n = Array.isArray(p.lineas) ? p.lineas.length : 0;
            return `<strong>${_capTexto(p.cliente)}</strong>${gris(`${_capEsc(p.rif || "sin RIF")} · ${n} producto${n === 1 ? "" : "s"}`)}`;
        }
        if (c.kind === "contacto") {
            return `<strong>${_capTexto(p.nombre)}</strong>${gris(_capEsc([p.telefono, p.email].filter(Boolean).join(" · ") || "sin teléfono"))}`;
        }
        if (c.kind === "pago") {
            const quien = p.cliente || p.rif || p.pedido_ref;
            return `<strong>${_capTexto(quien)}</strong>${gris(`${_capMonto(p.monto)} ${_capEsc(p.moneda || "")} · ref ${_capEsc(p.referencia || "—")}`)}`;
        }
        if (c.kind === "pago_proveedor") {
            return `<strong>${_capTexto(p.proveedor)}</strong>${gris(`${_capMonto(p.monto)} ${_capEsc(p.moneda || "")} · ref ${_capEsc(p.referencia || "—")}`)}`;
        }
        if (c.kind === "proveedor") {
            return `<strong>${_capTexto(p.nombre)}</strong>${gris(_capEsc([p.rif, p.telefono].filter(Boolean).join(" · ") || "sin RIF"))}`;
        }
        if (c.kind === "factura_proveedor" || c.kind === "gasto") {
            return `<strong>${_capTexto(p.proveedor)}</strong>${gris(`${_capMonto(p.monto_total)} ${_capEsc(p.moneda || "")} · doc ${_capEsc(p.numero_factura || "sin número")}`)}`;
        }
        return "—";
    }

    // Texto plano del payload para la búsqueda (cliente, proveedor, referencias, RIF, nombre…).
    function _capTextoBusqueda(c) {
        const p = c.payload || {};
        return [p.cliente, p.proveedor, p.nombre, p.rif, p.referencia, p.pedido_ref, p.factura_ref, p.telefono, p.email,
                c.odoo_ref]
            .filter(Boolean).join(" ").toUpperCase();
    }

    function _capFila(c, i) {
        const aviso = c.error
            ? `<div class="cap-sub" style="color:#be123c;">${_capEsc(c.error)}</div>`
            : (c.estado === "INCOMPLETO" && (c.incompleto || []).length
                ? `<div class="cap-sub" style="color:#b45309;">Falta: ${(c.incompleto || []).map(_capEsc).join(", ")}</div>` : "");
        const auto = c.auto ? `<div class="cap-sub">Enviada sola (sin respuesta en el grupo)</div>` : "";
        return `<tr>
            <td style="white-space:nowrap;">${_capFechaHora(c.fecha_creacion)}</td>
            <td>${_capEsc(_CAP_TIPOS[c.kind] || c.kind)}</td>
            <td>${_capResumen(c)}</td>
            <td>${_capBadge(c.estado)}${aviso}${auto}</td>
            <td style="font-size:0.78rem;">${c.odoo_ref ? _capEsc(c.odoo_ref) : "—"}</td>
            <td style="white-space:nowrap;"><button type="button" class="btn-secondary" data-cap-ver="${i}">Ver detalle</button></td>
        </tr>`;
    }

    async function _capContadores() {
        const estados = Object.keys(_CAP_ESTADOS);
        const kind = document.getElementById("capturas-kind").value;
        await Promise.all(estados.map(async (e) => {
            const el = document.getElementById("capturas-n-" + e);
            if (!el) return;
            try {
                const p = new URLSearchParams({ estado: e, limit: "1", offset: "0" });
                if (kind) p.set("kind", kind);
                const data = await _capGet("/api/bots/capturas?" + p.toString());
                el.textContent = data.total ?? 0;
                el.style.color = (e === "ERROR" || e === "INCOMPLETO") && data.total ? "#e11d48" : "";
            } catch (err) {
                el.textContent = "—";
            }
        }));
    }

    function _capPaginacion(total, desde, hasta, local) {
        const cont = document.getElementById("capturas-paginacion");
        if (!total) { cont.innerHTML = ""; return; }
        const ant = desde > 0, sig = hasta < total;
        cont.innerHTML = `<span>${desde + 1}–${hasta} de ${total}</span>
            <button type="button" class="btn-secondary" data-cap-pag="ant" ${ant ? "" : "disabled"}>← Anterior</button>
            <button type="button" class="btn-secondary" data-cap-pag="sig" ${sig ? "" : "disabled"}>Siguiente →</button>`;
        cont.dataset.local = local ? "1" : "";
    }

    async function loadCapturasLista() {
        const body = document.getElementById("capturas-body");
        const resumen = document.getElementById("capturas-resumen");
        const estado = document.getElementById("capturas-estado").value;
        const kind = document.getElementById("capturas-kind").value;
        const q = (document.getElementById("capturas-buscar").value || "").trim().toUpperCase();
        const miCarga = ++_capCargaId;
        const p = new URLSearchParams();
        if (estado) p.set("estado", estado);
        if (kind) p.set("kind", kind);
        if (q) { p.set("limit", String(_CAP_MAX_BUSQUEDA)); p.set("offset", "0"); }
        else { p.set("limit", String(_CAP_PAGINA)); p.set("offset", String(_capOffset)); }
        try {
            const data = await _capGet("/api/bots/capturas?" + p.toString());
            if (miCarga !== _capCargaId) return;   // llegó una respuesta de un filtro anterior
            let filas = data.items || [];
            let total = data.total ?? filas.length;
            let desde = _capOffset;
            if (q) {
                filas = filas.filter(c => _capTextoBusqueda(c).includes(q));
                total = filas.length;
                desde = Math.min(_capOffset, Math.max(0, total - 1));
                desde = desde - (desde % _CAP_PAGINA);
                _capOffset = desde;
                filas = filas.slice(desde, desde + _CAP_PAGINA);
                resumen.textContent = `${total} coincidencia${total === 1 ? "" : "s"} entre las últimas ${_CAP_MAX_BUSQUEDA} capturas del filtro.`;
            } else {
                resumen.textContent = total ? `${total} captura${total === 1 ? "" : "s"}` : "";
            }
            _capItems = filas;
            if (!filas.length) {
                body.innerHTML = `<tr><td colspan="6" class="table-empty">${
                    (estado || kind || q) ? "No hay capturas con esos filtros." : "Todavía no llegan capturas desde Telegram."}</td></tr>`;
                _capPaginacion(0, 0, 0, !!q);
                return;
            }
            body.innerHTML = filas.map(_capFila).join("");
            _capPaginacion(total, desde, desde + filas.length, !!q);
        } catch (err) {
            if (miCarga !== _capCargaId) return;
            _capItems = [];
            body.innerHTML = `<tr><td colspan="6" class="table-empty">❌ ${_capEsc(err.message)}</td></tr>`;
            document.getElementById("capturas-paginacion").innerHTML = "";
            resumen.textContent = "";
        }
    }

    async function loadCapturas() {
        const u = await _capSesion();
        _capPuedeGestionar = !!u && (u.rol === "admin" || (u.permisos || []).includes("capturas.gestionar"));
        await Promise.all([_capContadores(), loadCapturasLista()]);
    }
    window.loadCapturas = loadCapturas;

    // --- Detalle ---------------------------------------------------------------
    const _capFilaDato = (etiqueta, valorHtml) =>
        `<tr><th style="text-align:left; width:38%; color:#475569; font-weight:600; padding:0.35rem 0.5rem 0.35rem 0; vertical-align:top;">${etiqueta}</th>` +
        `<td style="padding:0.35rem 0;">${valorHtml}</td></tr>`;
    const _capTablaDatos = (filas) =>
        `<table style="width:100%; border-collapse:collapse; font-size:0.88rem;">${filas.join("")}</table>`;

    function _capGps(u) {
        if (!u || u.latitud == null || u.longitud == null) return "—";
        const lat = Number(u.latitud), lon = Number(u.longitud);
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) return "—";
        const prec = u.precision_m != null && Number.isFinite(Number(u.precision_m)) ? ` (±${Math.round(Number(u.precision_m))} m)` : "";
        return `<a href="https://www.google.com/maps?q=${lat},${lon}" target="_blank" rel="noopener noreferrer">${lat.toFixed(5)}, ${lon.toFixed(5)}</a>${prec}`;
    }

    function _capDetallePedido(p) {
        const lineas = (p.lineas || []).map(l => `<tr>
            <td>${_capTexto(l.producto)}</td>
            <td style="text-align:right;">${_capMonto(l.cantidad)}</td>
            <td style="text-align:right;">${l.precio_unitario == null ? "—" : _capMonto(l.precio_unitario)}</td>
        </tr>`).join("");
        const entrega = p.entrega_igual_fiscal ? "La misma dirección fiscal" : _capTexto(p.direccion_entrega);
        return _capTablaDatos([
            _capFilaDato("Cliente", _capTexto(p.cliente)),
            _capFilaDato("RIF", _capTexto(p.rif)),
            _capFilaDato("Correo", _capTexto(p.email)),
            _capFilaDato("Teléfono", _capTexto(p.telefono)),
            _capFilaDato("Dirección fiscal", _capTexto(p.direccion_fiscal)),
            _capFilaDato("Dirección de entrega", entrega),
            _capFilaDato("Ubicación GPS", _capGps(p.ubicacion)),
            _capFilaDato("Fecha de entrega", _capFechaSolo(p.fecha_entrega)),
            _capFilaDato("Observaciones", _capTexto(p.observaciones)),
        ]) + `<h4 style="margin:1rem 0 0.4rem 0;">Productos</h4>
            <div class="table-wrapper"><table class="cxc-table"><thead><tr><th>Producto</th><th style="text-align:right;">Cantidad</th><th style="text-align:right;">Precio</th></tr></thead>
            <tbody>${lineas || `<tr><td colspan="3" class="table-empty">Sin productos.</td></tr>`}</tbody></table></div>`;
    }

    function _capDetallePago(p, proveedor) {
        return _capTablaDatos([
            proveedor ? _capFilaDato("Proveedor", _capTexto(p.proveedor)) : _capFilaDato("Cliente", _capTexto(p.cliente)),
            proveedor ? _capFilaDato("Factura", _capTexto(p.factura_ref)) : _capFilaDato("RIF", _capTexto(p.rif)),
            proveedor ? "" : _capFilaDato("Pedido o factura", _capTexto(p.pedido_ref)),
            _capFilaDato("Monto", `<strong>${_capMonto(p.monto)}</strong> ${_capEsc(p.moneda || "")}`),
            _capFilaDato("Método de pago", _capTexto(p.metodo_pago)),
            _capFilaDato("Referencia", _capTexto(p.referencia)),
            _capFilaDato("Banco", _capTexto(p.banco)),
            _capFilaDato("Fecha del pago", _capFechaSolo(p.fecha_pago)),
        ].filter(Boolean));
    }

    function _capDetalleContacto(p) {
        return _capTablaDatos([
            _capFilaDato("Nombre", _capTexto(p.nombre)),
            _capFilaDato("Teléfono", _capTexto(p.telefono)),
            _capFilaDato("Correo", _capTexto(p.email)),
            _capFilaDato("Ubicación GPS", _capGps(p.ubicacion)),
            _capFilaDato("Notas", _capTexto(p.notas)),
        ]);
    }

    // Gasto (compra menor ya pagada) o factura de proveedor: todo escapado con _capTexto/_capMonto.
    function _capDetalleGasto(p) {
        return _capTablaDatos([
            _capFilaDato("Proveedor", _capTexto(p.proveedor)),
            _capFilaDato("RIF", _capTexto(p.rif)),
            _capFilaDato("Dirección", _capTexto(p.proveedor_direccion)),
            _capFilaDato("Teléfono", _capTexto(p.proveedor_telefono)),
            _capFilaDato("Correo", _capTexto(p.proveedor_email)),
            _capFilaDato("N.º de documento", _capTexto(p.numero_factura)),
            _capFilaDato("N.º de control", _capTexto(p.numero_control)),
            _capFilaDato("Fecha de emisión", _capTexto(p.fecha_emision)),
            _capFilaDato("Moneda", _capTexto(p.moneda)),
            _capFilaDato("Base imponible", _capMonto(p.base_imponible)),
            _capFilaDato("IVA", _capMonto(p.iva)),
            _capFilaDato("Monto total", _capMonto(p.monto_total)),
            _capFilaDato("Categoría", _capTexto(p.categoria)),
            _capFilaDato("Concepto", _capTexto(p.concepto)),
            _capFilaDato("Notas", _capTexto(p.notas)),
        ]);
    }

    // Campos que se pueden completar en un pago incompleto (formulario deshabilitado hasta que el backend lo permita).
    const _CAP_CAMPOS_COMPLETAR = {
        pago: [["monto", "Monto"], ["moneda", "Moneda"], ["metodo_pago", "Método de pago"], ["referencia", "Referencia"],
               ["banco", "Banco"], ["fecha_pago", "Fecha del pago"], ["cliente", "Cliente"], ["rif", "RIF"], ["pedido_ref", "Pedido"]],
        pago_proveedor: [["proveedor", "Proveedor"], ["monto", "Monto"], ["moneda", "Moneda"], ["metodo_pago", "Método de pago"],
                         ["referencia", "Referencia"], ["banco", "Banco"], ["fecha_pago", "Fecha del pago"], ["factura_ref", "Factura"]],
    };

    function _capFormCompletar(c) {
        const campos = _CAP_CAMPOS_COMPLETAR[c.kind];
        if (!campos || c.estado !== "INCOMPLETO") return "";
        const dis = _CAP_COMPLETAR_POR_SESION && _capPuedeGestionar ? "" : "disabled";
        const aviso = !_CAP_COMPLETAR_POR_SESION
            ? "Por ahora los datos que faltan se completan desde el grupo de Telegram («✏️ Completar») o directamente en Odoo; desde esta pantalla todavía no."
            : (!_capPuedeGestionar ? "Necesitas el permiso «gestionar capturas» para completar." : "");
        const inputs = campos.map(([k, et]) => {
            const falta = (c.incompleto || []).some(x => String(x).toLowerCase().startsWith(k.split("_")[0]));
            const tipo = k === "fecha_pago" ? "date" : "text";
            return `<label style="display:flex; flex-direction:column; font-size:0.78rem; color:#475569; gap:0.2rem;">
                ${_capEsc(et)}${falta ? ' <span style="color:#b45309;">(falta)</span>' : ""}
                <input type="${tipo}" class="filter-select" data-cap-campo="${k}" ${dis} style="cursor:text;" value="${_capEsc((c.payload || {})[k] || "")}">
            </label>`;
        }).join("");
        return `<h4 style="margin:1rem 0 0.4rem 0;">Completar datos</h4>
            ${aviso ? `<p style="color:#92400e; background:#fffbeb; border-left:4px solid #f59e0b; padding:0.5rem 0.75rem; border-radius:6px; font-size:0.82rem; margin:0 0 0.75rem 0;">${_capEsc(aviso)}</p>` : ""}
            <form id="cap-form-completar" data-cap-id="${_capEsc(c.id)}" style="display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:0.6rem;">
                ${inputs}
                <div style="grid-column:1/-1;"><button type="submit" class="btn-primary" ${dis} style="padding:0.5rem 1rem;">Guardar datos</button></div>
            </form>`;
    }

    function _capDetalle(c) {
        const p = c.payload || {};
        const fuente = c.fuente || {};
        const vendedor = c.vendedor || c.vendedor_email || fuente.vendedor_email || p.vendedor;
        let contenido = "";
        if (c.kind === "pedido") contenido = _capDetallePedido(p);
        else if (c.kind === "pago") contenido = _capDetallePago(p, false);
        else if (c.kind === "pago_proveedor") contenido = _capDetallePago(p, true);
        else if (c.kind === "contacto") contenido = _capDetalleContacto(p);
        else if (c.kind === "gasto" || c.kind === "factura_proveedor") contenido = _capDetalleGasto(p);
        else contenido = `<pre style="white-space:pre-wrap; font-size:0.8rem;">${_capEsc(JSON.stringify(p, null, 2))}</pre>`;

        const faltan = (c.incompleto || []).length
            ? `<div style="border-left:4px solid #f59e0b; background:#fffbeb; padding:0.5rem 0.85rem; border-radius:6px; color:#92400e; margin-bottom:0.75rem;">
                 <strong>Falta:</strong> ${(c.incompleto || []).map(_capEsc).join(", ")}</div>` : "";
        const error = c.error
            ? `<div style="border-left:4px solid #e11d48; background:#fff1f2; padding:0.5rem 0.85rem; border-radius:6px; color:#9f1239; margin-bottom:0.75rem;">
                 <strong>Error:</strong> ${_capEsc(c.error)}</div>` : "";
        const reintentar = _capPuedeGestionar && (c.estado === "ERROR" || c.estado === "PENDIENTE")
            ? `<button type="button" class="btn-primary" data-cap-reintentar="${_capEsc(c.id)}" style="padding:0.5rem 1rem;">↻ Reintentar envío a Odoo</button>` : "";
        const resultado = c.resultado && Object.keys(c.resultado).length
            ? `<details style="margin-top:1rem;"><summary style="cursor:pointer; color:#475569; font-size:0.85rem;">Resultado técnico</summary>
                 <pre style="white-space:pre-wrap; font-size:0.78rem; background:#f8fafc; padding:0.6rem; border-radius:6px;">${_capEsc(JSON.stringify(c.resultado, null, 2))}</pre></details>` : "";

        return `<div style="display:flex; gap:0.5rem; align-items:center; flex-wrap:wrap; margin-bottom:0.75rem;">
                ${_capBadge(c.estado)}
                <span class="state-badge">${_capEsc(_CAP_TIPOS[c.kind] || c.kind)}</span>
                ${c.auto ? '<span class="state-badge abierta" title="Nadie respondió en el grupo a tiempo y se envió sola">Enviada sola</span>' : ""}
            </div>
            ${faltan}${error}
            ${_capTablaDatos([
                _capFilaDato("Recibida", _capFechaHora(c.fecha_creacion)),
                _capFilaDato("Última actualización", _capFechaHora(c.fecha_actualizacion)),
                _capFilaDato("Vendedor", _capTexto(vendedor)),
                _capFilaDato("En Odoo", c.odoo_ref ? `<strong>${_capEsc(c.odoo_ref)}</strong>` : "Todavía no"),
            ])}
            <h4 style="margin:1rem 0 0.4rem 0;">Borrador</h4>
            ${contenido}
            ${_capFormCompletar(c)}
            ${resultado}
            <div style="margin-top:1.25rem; display:flex; gap:0.6rem; flex-wrap:wrap;">${reintentar}
                <button type="button" class="btn-secondary" onclick="cerrarModalCaptura()">Cerrar</button></div>
            <div id="cap-accion-resultado" style="margin-top:0.75rem;"></div>`;
    }

    function _capMostrarModal(titulo, html) {
        document.getElementById("modal-captura-titulo").textContent = titulo;
        document.getElementById("modal-captura-body").innerHTML = html;
        document.getElementById("modal-captura").style.display = "flex";
    }

    window.cerrarModalCaptura = function() {
        document.getElementById("modal-captura").style.display = "none";
    };

    async function _capAbrirDetalle(id, previo) {
        _capMostrarModal("Captura", `<p class="table-empty" style="padding:1rem !important;">Cargando...</p>`);
        try {
            const c = await _capGet("/api/bots/capturas/" + encodeURIComponent(id));
            _capMostrarModal(`${_CAP_TIPOS[c.kind] || "Captura"} · ${_capFechaHora(c.fecha_creacion)}`, _capDetalle(c));
        } catch (err) {
            if (previo) {   // sin el detalle individual, se muestra lo que ya trae la lista
                _capMostrarModal(`${_CAP_TIPOS[previo.kind] || "Captura"} · ${_capFechaHora(previo.fecha_creacion)}`, _capDetalle(previo));
            } else {
                _capMostrarModal("Captura", `<div style="border-left:4px solid #e11d48; padding:0.5rem 0.85rem; background:#fff1f2; border-radius:6px; color:#9f1239;">❌ ${_capEsc(err.message)}</div>`);
            }
        }
    }

    async function _capReintentar(id, btn) {
        if (!confirm("¿Reintentar el envío de esta captura a Odoo?")) return;
        const out = document.getElementById("cap-accion-resultado");
        btn.disabled = true;
        try {
            const res = await fetch(`/api/bots/capturas/${encodeURIComponent(id)}/reintentar`, { method: "POST" });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || data.error || `Error ${res.status}`);
            await _capAbrirDetalle(id);
            const out2 = document.getElementById("cap-accion-resultado");
            if (out2) out2.innerHTML = `<div style="border-left:4px solid #10b981; padding:0.5rem 0.85rem; background:#ecfdf5; border-radius:6px; color:#065f46;">✅ Reintento solicitado. El envío a Odoo se hace en segundo plano: actualiza en unos segundos.</div>`;
            await loadCapturas();
        } catch (err) {
            if (out) out.innerHTML = `<div style="border-left:4px solid #e11d48; padding:0.5rem 0.85rem; background:#fff1f2; border-radius:6px; color:#9f1239;">❌ ${_capEsc(err.message)}</div>`;
            btn.disabled = false;
        }
    }

    async function _capCompletar(form) {
        const id = form.dataset.capId;
        const cambios = {};
        form.querySelectorAll("[data-cap-campo]").forEach(inp => {
            const v = inp.value.trim();
            if (v) cambios[inp.dataset.capCampo] = v;
        });
        const out = document.getElementById("cap-accion-resultado");
        if (!Object.keys(cambios).length) {
            out.innerHTML = `<div style="color:#9f1239;">Escribe al menos un dato.</div>`;
            return;
        }
        try {
            const res = await fetch(`/api/bots/capturas/${encodeURIComponent(id)}/completar`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cambios }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || data.error || `Error ${res.status}`);
            await _capAbrirDetalle(id);
            await loadCapturas();
        } catch (err) {
            out.innerHTML = `<div style="border-left:4px solid #e11d48; padding:0.5rem 0.85rem; background:#fff1f2; border-radius:6px; color:#9f1239;">❌ ${_capEsc(err.message)}</div>`;
        }
    }

    // --- Eventos de la pantalla ---------------------------------------------------
    (function _capEventos() {
        const estadoEl = document.getElementById("capturas-estado");
        const kindEl = document.getElementById("capturas-kind");
        const buscarEl = document.getElementById("capturas-buscar");
        if (!estadoEl) return;
        const refiltrar = () => { _capOffset = 0; loadCapturasLista(); };
        estadoEl.addEventListener("change", refiltrar);
        kindEl.addEventListener("change", () => { _capOffset = 0; _capContadores(); loadCapturasLista(); });
        let t = null;
        buscarEl.addEventListener("input", () => { clearTimeout(t); t = setTimeout(refiltrar, 300); });

        const irAEstado = (e) => { estadoEl.value = e; refiltrar(); };
        document.querySelectorAll(".cap-kpi").forEach(k => {
            k.addEventListener("click", () => irAEstado(k.dataset.capEstado));
            k.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); irAEstado(k.dataset.capEstado); } });
        });

        document.getElementById("capturas-body").addEventListener("click", (e) => {
            const b = e.target.closest("[data-cap-ver]");
            if (!b) return;
            const c = _capItems[Number(b.dataset.capVer)];
            if (c) _capAbrirDetalle(c.id, c);
        });
        document.getElementById("capturas-paginacion").addEventListener("click", (e) => {
            const b = e.target.closest("[data-cap-pag]");
            if (!b || b.disabled) return;
            _capOffset = Math.max(0, _capOffset + (b.dataset.capPag === "sig" ? _CAP_PAGINA : -_CAP_PAGINA));
            loadCapturasLista();
        });
        const modal = document.getElementById("modal-captura");
        modal.addEventListener("click", (e) => {
            if (e.target === modal) window.cerrarModalCaptura();
            const r = e.target.closest("[data-cap-reintentar]");
            if (r) _capReintentar(r.dataset.capReintentar, r);
        });
        modal.addEventListener("submit", (e) => {
            if (e.target.id === "cap-form-completar") { e.preventDefault(); _capCompletar(e.target); }
        });
        document.addEventListener("keydown", (e) => { if (e.key === "Escape") window.cerrarModalCaptura(); });
    })();

    // ===================================================================
    // DIRECTORIO DE CONTACTOS Y PLAN DE CUENTAS EN ODOO (Solo lectura)
    // API: GET /api/odoo/contactos, GET /api/odoo/plan-cuentas
    // Clasifica contactos en Prospectos, Clientes, Proveedores y Ambos, y
    // propone cómo clasificar compras y gastos contra el plan de cuentas.
    // ===================================================================
    const _DIR_PAGINA = 50;
    let _dirOffset = 0;
    let _dirCargaId = 0;
    let _dirCargadoUnaVez = false;
    let _ctaCargaId = 0;
    let _ctaCargadoUnaVez = false;
    let _ctaTodasCuentas = [];

    function _dirBadgeClasificacion(c) {
        const mapa = {
            prospecto: ["amarillo", "Prospecto"],
            cliente: ["verde", "Cliente"],
            proveedor: ["abierta", "Proveedor"],
            ambos: ["cierre", "Cliente y proveedor"],
        };
        const [clase, et] = mapa[c.clasificacion] || ["", c.clasificacion_etiqueta || c.clasificacion];
        const bot = c.es_borrador_telegram
            ? ` <span class="state-badge" style="background:#eff6ff; color:#1d4ed8; border:1px solid #bfdbfe;" title="Creado como borrador desde los bots de Telegram">📲 Borrador Telegram</span>`
            : "";
        return `<span class="semaphore ${clase}">${_capEsc(et)}</span>${bot}`;
    }

    function _dirFilaContacto(c) {
        const tipoPersona = c.es_empresa ? "🏢 Empresa" : "👤 Persona";
        const contactoInfo = [
            c.telefono ? `📞 ${_capEsc(c.telefono)}` : "",
            c.email ? `✉️ ${_capEsc(c.email)}` : "",
        ].filter(Boolean).join("<br>") || "—";
        const ubicacionVend = [
            c.ciudad ? `📍 ${_capEsc(c.ciudad)}` : "",
            c.vendedor ? `🧑‍💼 ${_capEsc(c.vendedor)}` : "",
        ].filter(Boolean).join("<br>") || "—";
        const origenNotas = [
            c.referencia ? `<code>${_capEsc(c.referencia)}</code>` : "",
            c.notas ? `<span style="color:#475569; font-size:0.78rem;">${_capEsc(c.notas.slice(0, 120))}${c.notas.length > 120 ? "…" : ""}</span>` : "",
        ].filter(Boolean).join("<br>") || "—";
        return `<tr>
            <td style="white-space:nowrap; color:#64748b;">#${Number(c.id)}</td>
            <td><strong>${_capEsc(c.nombre)}</strong><div style="font-size:0.75rem; color:#64748b;">${tipoPersona}</div></td>
            <td style="white-space:nowrap;">${c.rif ? `<code>${_capEsc(c.rif)}</code>` : '<span style="color:#94a3b8;">Sin RIF</span>'}</td>
            <td>${_dirBadgeClasificacion(c)}</td>
            <td style="font-size:0.82rem;">${contactoInfo}</td>
            <td style="font-size:0.82rem;">${ubicacionVend}</td>
            <td style="font-size:0.82rem; max-width:260px;">${origenNotas}</td>
        </tr>`;
    }

    function _dirPaginacion(total, desde, hasta) {
        const cont = document.getElementById("dir-paginacion");
        if (!cont) return;
        if (!total) { cont.innerHTML = ""; return; }
        const ant = desde > 0, sig = hasta < total;
        cont.innerHTML = `<span>${desde + 1}–${hasta} de ${total}</span>
            <button type="button" class="btn-secondary" data-dir-pag="ant" ${ant ? "" : "disabled"}>← Anterior</button>
            <button type="button" class="btn-secondary" data-dir-pag="sig" ${sig ? "" : "disabled"}>Siguiente →</button>`;
    }

    async function loadContactosOdoo(refresh = false) {
        const body = document.getElementById("dir-contactos-body");
        const resumenEl = document.getElementById("dir-resumen");
        if (!body) return;
        const clasificacion = (document.getElementById("dir-clasificacion")?.value || "").trim();
        const q = (document.getElementById("dir-buscar")?.value || "").trim();
        const miCarga = ++_dirCargaId;

        if (refresh) _dirOffset = 0;
        body.innerHTML = `<tr><td colspan="7" class="table-empty">Consultando contactos en Odoo...</td></tr>`;

        const p = new URLSearchParams({
            limit: String(_DIR_PAGINA),
            offset: String(_dirOffset),
        });
        if (clasificacion) p.set("clasificacion", clasificacion);
        if (q) p.set("q", q);
        if (refresh) p.set("refresh", "true");

        try {
            const data = await _capGet("/api/odoo/contactos?" + p.toString());
            if (miCarga !== _dirCargaId) return;
            _dirCargadoUnaVez = true;
            const r = data.resumen || {};
            const setKpi = (id, val) => {
                const el = document.getElementById(id);
                if (el) el.textContent = val ?? 0;
            };
            setKpi("dir-n-total", r.total);
            setKpi("dir-n-prospectos", r.prospectos);
            setKpi("dir-n-clientes", r.clientes_total ?? r.clientes);
            setKpi("dir-n-proveedores", r.proveedores_total ?? r.proveedores);
            setKpi("dir-n-ambos", r.ambos);
            setKpi("dir-n-borradores", r.borradores_telegram);

            const filas = data.items || [];
            const totalFiltrado = data.total_filtrado ?? filas.length;
            if (resumenEl) {
                resumenEl.textContent = `${totalFiltrado} contacto${totalFiltrado === 1 ? "" : "s"} encontrado${totalFiltrado === 1 ? "" : "s"}`;
            }
            if (!filas.length) {
                body.innerHTML = `<tr><td colspan="7" class="table-empty">No se encontraron contactos con esos filtros.</td></tr>`;
                _dirPaginacion(0, 0, 0);
                return;
            }
            body.innerHTML = filas.map(_dirFilaContacto).join("");
            _dirPaginacion(totalFiltrado, _dirOffset, _dirOffset + filas.length);
        } catch (err) {
            if (miCarga !== _dirCargaId) return;
            body.innerHTML = `<tr><td colspan="7" class="table-empty">❌ ${_capEsc(err.message)}</td></tr>`;
            if (resumenEl) resumenEl.textContent = "";
            _dirPaginacion(0, 0, 0);
        }
    }
    window.loadContactosOdoo = loadContactosOdoo;

    function _ctaChipCuenta(cta) {
        if (!cta) return `<span style="color:#94a3b8;">Sin cuenta sugerida en el plan actual</span>`;
        const codigo = cta.code ? `<strong>${_capEsc(cta.code)}</strong> · ` : "";
        return `<div style="background:#eff6ff; border:1px solid #bfdbfe; color:#1e3a8a; padding:0.35rem 0.6rem; border-radius:6px; font-size:0.82rem; display:inline-block;">
            ${codigo}${_capEsc(cta.name)}
            <div style="font-size:0.72rem; color:#3b82f6;">${_capEsc(cta.tipo_nombre || cta.account_type)}</div>
        </div>`;
    }

    function _ctaFilaPropuesta(p) {
        const tipoBot = p.kind_bot === "factura_proveedor"
            ? `<span class="state-badge cierre">Factura de proveedor</span>`
            : `<span class="state-badge abierta">Gasto (compra menor)</span>`;
        const ejemplos = (p.ejemplos || []).map(e => `<li>${_capEsc(e)}</li>`).join("");
        const alts = (p.alternativas || []).length
            ? (p.alternativas || []).map(a => `<div style="font-size:0.78rem; color:#334155; margin-bottom:0.2rem;">• <code>${_capEsc(a.code || "—")}</code> ${_capEsc(a.name)}</div>`).join("")
            : `<span style="color:#94a3b8; font-size:0.78rem;">—</span>`;
        const cxp = p.cuenta_cxp_sugerida
            ? `<div style="margin-top:0.35rem; font-size:0.76rem; color:#0f766e;"><strong>Haber (CxP):</strong> <code>${_capEsc(p.cuenta_cxp_sugerida.code)}</code> ${_capEsc(p.cuenta_cxp_sugerida.name)}</div>`
            : "";
        return `<tr>
            <td>
                <strong style="font-size:0.92rem; color:#0f172a; text-transform:capitalize;">${_capEsc(p.categoria)}</strong>
                <div style="font-size:0.78rem; color:#475569; margin:0.15rem 0 0.35rem 0;">${_capEsc(p.titulo)}</div>
                ${tipoBot}
            </td>
            <td><ul style="margin:0; padding-left:1.1rem; font-size:0.8rem; color:#334155;">${ejemplos}</ul></td>
            <td>${_ctaChipCuenta(p.cuenta_sugerida)}</td>
            <td>${alts}</td>
            <td style="font-size:0.8rem; color:#475569; max-width:290px;">${_capEsc(p.criterio_contable || "")}${cxp}</td>
        </tr>`;
    }

    function _ctaRenderCatalogoLocal() {
        const body = document.getElementById("cta-catalogo-body");
        const resumenEl = document.getElementById("cta-resumen");
        if (!body) return;
        const grupo = (document.getElementById("cta-grupo")?.value || "").trim().toLowerCase();
        const q = (document.getElementById("cta-buscar")?.value || "").trim().toLowerCase();

        let filtradas = _ctaTodasCuentas;
        if (grupo) {
            filtradas = filtradas.filter(c => (c.grupo || "").toLowerCase() === grupo);
        }
        if (q) {
            filtradas = filtradas.filter(c =>
                `${c.code || ""} ${c.name || ""} ${c.tipo_nombre || ""} ${c.account_type || ""}`.toLowerCase().includes(q)
            );
        }
        if (resumenEl) {
            resumenEl.textContent = `${filtradas.length} cuenta${filtradas.length === 1 ? "" : "s"} mostrada${filtradas.length === 1 ? "" : "s"}`;
        }
        if (!filtradas.length) {
            body.innerHTML = `<tr><td colspan="5" class="table-empty">No hay cuentas contables que coincidan con el filtro.</td></tr>`;
            return;
        }
        const grupoBadge = {
            gastos: ["amarillo", "Gastos / Costos"],
            pasivo: ["rojo", "Pasivo / CxP"],
            activo: ["verde", "Activo"],
            ingreso: ["abierta", "Ingreso"],
            otros: ["", "Otros"],
        };
        body.innerHTML = filtradas.map(c => {
            const [cl, et] = grupoBadge[c.grupo] || ["", c.grupo];
            return `<tr>
                <td style="white-space:nowrap;"><code><strong>${_capEsc(c.code || "—")}</strong></code></td>
                <td><strong>${_capEsc(c.name)}</strong></td>
                <td style="font-size:0.82rem; color:#475569;">${_capEsc(c.tipo_nombre || c.account_type)} <small style="color:#94a3b8;">(${_capEsc(c.account_type)})</small></td>
                <td><span class="semaphore ${cl}">${_capEsc(et)}</span></td>
                <td>${c.reconcile ? "Sí" : "No"}</td>
            </tr>`;
        }).join("");
    }

    async function loadPlanCuentasOdoo(refresh = false) {
        const propBody = document.getElementById("cta-propuestas-body");
        const catBody = document.getElementById("cta-catalogo-body");
        if (!propBody || !catBody) return;
        const miCarga = ++_ctaCargaId;
        propBody.innerHTML = `<tr><td colspan="5" class="table-empty">Consultando plan de cuentas en Odoo...</td></tr>`;
        catBody.innerHTML = `<tr><td colspan="5" class="table-empty">Cargando catálogo contable...</td></tr>`;

        const p = new URLSearchParams();
        if (refresh) p.set("refresh", "true");

        try {
            const data = await _capGet("/api/odoo/plan-cuentas?" + p.toString());
            if (miCarga !== _ctaCargaId) return;
            _ctaCargadoUnaVez = true;
            const r = data.resumen || {};
            const setKpi = (id, val) => {
                const el = document.getElementById(id);
                if (el) el.textContent = val ?? 0;
            };
            setKpi("cta-n-total", r.total);
            setKpi("cta-n-gastos", r.gastos);
            setKpi("cta-n-costo", r.costo_directo);
            setKpi("cta-n-pasivo", r.pasivo);
            setKpi("cta-n-activo", r.activo);

            const propuestas = data.propuestas || [];
            propBody.innerHTML = propuestas.length
                ? propuestas.map(_ctaFilaPropuesta).join("")
                : `<tr><td colspan="5" class="table-empty">No se encontraron cuentas en Odoo para armar propuestas.</td></tr>`;

            _ctaTodasCuentas = data.cuentas || [];
            _ctaRenderCatalogoLocal();
        } catch (err) {
            if (miCarga !== _ctaCargaId) return;
            propBody.innerHTML = `<tr><td colspan="5" class="table-empty">❌ ${_capEsc(err.message)}</td></tr>`;
            catBody.innerHTML = `<tr><td colspan="5" class="table-empty">❌ ${_capEsc(err.message)}</td></tr>`;
        }
    }
    window.loadPlanCuentasOdoo = loadPlanCuentasOdoo;

    async function _ctaSimularConcepto(ev) {
        ev.preventDefault();
        const inp = document.getElementById("cta-concepto-input");
        const out = document.getElementById("cta-simulador-resultado");
        if (!inp || !out) return;
        const concepto = inp.value.trim();
        if (!concepto) {
            out.innerHTML = `<div style="color:#9f1239; font-size:0.85rem;">Escribe el concepto de la compra o gasto para clasificarlo.</div>`;
            return;
        }
        out.innerHTML = `<div style="color:#475569; font-size:0.85rem;">Clasificando concepto...</div>`;
        try {
            const data = await _capGet("/api/odoo/plan-cuentas?concepto=" + encodeURIComponent(concepto));
            const s = data.sugerencia_concepto;
            if (!s) {
                out.innerHTML = "";
                return;
            }
            const tipoBot = s.kind_bot === "factura_proveedor" ? "Factura de proveedor (CxP)" : "Gasto (compra menor)";
            const kws = (s.palabras_detectadas || []).length
                ? `Palabras clave detectadas: <code>${s.palabras_detectadas.map(_capEsc).join(", ")}</code>`
                : "Clasificación por defecto (revisar categoría si aplica otra específica)";
            out.innerHTML = `<div style="background:#ffffff; border:1px solid #cbd5e1; border-left:4px solid #10b981; border-radius:8px; padding:0.85rem 1rem; display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:0.75rem; align-items:start;">
                <div>
                    <div style="font-size:0.75rem; color:#64748b; text-transform:uppercase; font-weight:600;">Categoría Propuesta</div>
                    <strong style="font-size:1rem; color:#0f172a; text-transform:capitalize;">${_capEsc(s.categoria_sugerida)}</strong>
                    <div style="font-size:0.8rem; color:#475569;">${_capEsc(s.titulo_categoria)} · <strong>${_capEsc(tipoBot)}</strong></div>
                    <div style="font-size:0.75rem; color:#64748b; margin-top:0.25rem;">${kws}</div>
                </div>
                <div>
                    <div style="font-size:0.75rem; color:#64748b; text-transform:uppercase; font-weight:600; margin-bottom:0.25rem;">Cuenta Contable Sugerida en Odoo</div>
                    ${_ctaChipCuenta(s.cuenta_sugerida)}
                </div>
                <div style="font-size:0.8rem; color:#334155;">
                    <div style="font-size:0.75rem; color:#64748b; text-transform:uppercase; font-weight:600;">Criterio Contable</div>
                    ${_capEsc(s.criterio_contable || "")}
                </div>
            </div>`;
        } catch (err) {
            out.innerHTML = `<div style="border-left:4px solid #e11d48; padding:0.5rem 0.85rem; background:#fff1f2; border-radius:6px; color:#9f1239;">❌ ${_capEsc(err.message)}</div>`;
        }
    }

    function applyCapturasSubpage(subpage) {
        const panels = document.querySelectorAll("#tab-capturas [data-capturas-panel]");
        const buttons = document.querySelectorAll(".capturas-subnav-btn");
        panels.forEach((panel) => {
            panel.classList.toggle(
                "config-subpage-hidden",
                panel.getAttribute("data-capturas-panel") !== subpage
            );
        });
        buttons.forEach((btn) => {
            btn.classList.toggle("active", btn.getAttribute("data-capturas-subpage") === subpage);
        });
        if (subpage === "contactos" && !_dirCargadoUnaVez) {
            loadContactosOdoo(false);
        } else if (subpage === "cuentas" && !_ctaCargadoUnaVez) {
            loadPlanCuentasOdoo(false);
        }
    }

    window.irACapturasSubpage = function(subpage) {
        history.pushState(null, "", "/capturas");
        initCurrentPage();
        applyCapturasSubpage(subpage);
    };

    (function _dirYPlanEventos() {
        document.querySelectorAll(".capturas-subnav-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                applyCapturasSubpage(btn.getAttribute("data-capturas-subpage"));
            });
        });

        const dirClasif = document.getElementById("dir-clasificacion");
        const dirBuscar = document.getElementById("dir-buscar");
        if (dirClasif && dirBuscar) {
            const refiltrarDir = () => { _dirOffset = 0; loadContactosOdoo(false); };
            dirClasif.addEventListener("change", refiltrarDir);
            let tDir = null;
            dirBuscar.addEventListener("input", () => {
                clearTimeout(tDir);
                tDir = setTimeout(refiltrarDir, 300);
            });
            document.querySelectorAll(".dir-kpi").forEach((k) => {
                const activar = () => {
                    dirClasif.value = k.dataset.dirClasificacion || "";
                    refiltrarDir();
                };
                k.addEventListener("click", activar);
                k.addEventListener("keydown", (ev) => {
                    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); activar(); }
                });
            });
            document.getElementById("dir-paginacion")?.addEventListener("click", (e) => {
                const b = e.target.closest("[data-dir-pag]");
                if (!b || b.disabled) return;
                _dirOffset = Math.max(0, _dirOffset + (b.dataset.dirPag === "sig" ? _DIR_PAGINA : -_DIR_PAGINA));
                loadContactosOdoo(false);
            });
        }

        const ctaGrupo = document.getElementById("cta-grupo");
        const ctaBuscar = document.getElementById("cta-buscar");
        if (ctaGrupo && ctaBuscar) {
            ctaGrupo.addEventListener("change", _ctaRenderCatalogoLocal);
            ctaBuscar.addEventListener("input", _ctaRenderCatalogoLocal);
        }
        document.getElementById("cta-form-simulador")?.addEventListener("submit", _ctaSimularConcepto);
    })();

    // ===================================================================
    // BOTS DE TELEGRAM: panel de administración de la familia de bots.
    // API: GET /api/bots, GET /api/bots/{bot}, PATCH /api/bots/{bot}, GET /api/bots/destinos,
    //      GET|POST /api/bots/usuarios, DELETE /api/bots/usuarios/{telegram_id}.
    // Permisos: bots.ver (consultar) y bots.gestionar (cambiar). No maneja tokens ni claves.
    // ===================================================================
    const _BT_BOTS = {
        pedidos: { nombre: "Ventas", detalle: "Pedidos, cotizaciones y contactos" },
        cobranza: { nombre: "Cobranzas", detalle: "Pagos de clientes" },
        compras: { nombre: "Compras", detalle: "Pagos, facturas y proveedores" },
        eventos: { nombre: "Eventos", detalle: "Activaciones y calendario" },
        asana: { nombre: "Asana", detalle: "Tareas del equipo en Asana" },
    };
    const _BT_TIPOS_CAPTURA = {
        pedido: "Pedido", contacto: "Contacto", pago: "Pago de cliente",
        pago_proveedor: "Pago a proveedor", proveedor: "Proveedor", factura_proveedor: "Factura de proveedor",
        gasto: "Gasto (compra menor)",
    };
    const _BT_ESTADO_DESTINO = {
        ok: ["verde", "Conectado"], error: ["rojo", "Con error"], desactivado: ["gris", "Desactivado"],
        sin_clave: ["amarillo", "Sin clave"], sin_datos: ["gris", "Sin datos"],
    };
    const _BT_REFRESCO_MS = 30000;
    let _btPuedeGestionar = false;
    let _btBots = [];
    let _btUsuarios = [];
    let _btCarga = 0;
    let _btTimer = null;
    let _btModalBot = null;

    const _btEsc = (v) => _bancosEsc(v);

    async function _btFetch(url, opts) {
        const res = await fetch(url, opts);
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || data.detail || `Error ${res.status}`);
        return data;
    }

    const _btJson = (metodo, cuerpo) => ({
        method: metodo, headers: { "Content-Type": "application/json" }, body: JSON.stringify(cuerpo),
    });

    function _btMensaje(tipo, texto) {
        const [borde, fondo, color, icono] = tipo === "ok"
            ? ["#10b981", "#ecfdf5", "#065f46", "✅"] : ["#e11d48", "#fff1f2", "#9f1239", "❌"];
        return `<div style="border-left:4px solid ${borde}; padding:0.5rem 0.85rem; background:${fondo}; border-radius:6px; color:${color};">${icono} ${_btEsc(texto)}</div>`;
    }

    function _btHace(segundos) {
        if (segundos == null) return "nunca";
        if (segundos < 60) return `hace ${Math.max(segundos, 0)} s`;
        if (segundos < 3600) return `hace ${Math.floor(segundos / 60)} min`;
        if (segundos < 86400) return `hace ${Math.floor(segundos / 3600)} h`;
        return `hace ${Math.floor(segundos / 86400)} d`;
    }

    function _btSemaforo(estado) {
        const [clase, texto] = _BT_ESTADO_DESTINO[estado] || ["gris", estado || "—"];
        return `<span class="bt-dot ${clase}" aria-hidden="true"></span>${_btEsc(texto)}`;
    }

    // ── Salud de destinos ─────────────────────────────────────────────────────
    function _btRenderDestinos(d) {
        const tarjeta = (titulo, bloque, pie) => `<div class="bt-dest"><h4>${_btEsc(titulo)}</h4><strong>${_btSemaforo(bloque.estado)}</strong><small>${pie}</small></div>`;
        const porBot = (b) => {
            const lista = Object.entries(b.por_bot || {}).map(([bot, e]) => `${_btEsc((_BT_BOTS[bot] || {}).nombre || bot)}: ${_btEsc(e)}`);
            return lista.length ? lista.join(" · ") : "Ningún bot en línea lo reporta";
        };
        const c = d.capturas || {};
        document.getElementById("bots-destinos").innerHTML = [
            tarjeta("Omni ERP", d.omni, porBot(d.omni)),
            tarjeta("CxC", d.cxc, porBot(d.cxc)),
            tarjeta("Gemini (IA)", d.gemini, porBot(d.gemini)),
            `<div class="bt-dest"><h4>Cola de reintentos</h4><strong>${Number(d.outbox_pendientes) || 0} pendiente${Number(d.outbox_pendientes) === 1 ? "" : "s"}</strong><small>Envíos que esperan a que un destino vuelva</small></div>`,
            `<div class="bt-dest"><h4>Capturas con problema</h4><strong>${Number(c.INCOMPLETO) || 0} incompletas · ${Number(c.ERROR) || 0} con error</strong><small><a href="/capturas" data-page="capturas" class="nav-link">Ver capturas →</a></small></div>`,
            `<div class="bt-dest"><h4>Bots en línea</h4><strong>${Number(d.bots_en_linea) || 0} de ${Number(d.bots_total) || 0}</strong><small>Latido en los últimos 3 minutos</small></div>`,
        ].join("");
    }

    // ── Tarjetas de bots ──────────────────────────────────────────────────────
    function _btTarjeta(b) {
        const meta = _BT_BOTS[b.bot] || { nombre: b.nombre, detalle: "" };
        const estado = !b.visto_alguna_vez ? ["gris", "Nunca visto"]
            : b.en_linea ? ["verde", "En línea"] : ["rojo", "Fuera de línea"];
        const e = b.estado || {};
        const pausa = !b.habilitado;
        const visto = b.visto_alguna_vez ? `Último latido ${_btHace(b.hace_segundos)}${b.version ? " · v" + _btEsc(b.version) : ""}` : "Todavía no se ha conectado";
        const chips = ["omni", "cxc", "gemini"].map((k) => {
            const [clase, texto] = _BT_ESTADO_DESTINO[e[k]] || ["gris", "—"];
            return `<span class="bt-chip"><span class="bt-dot ${clase}" aria-hidden="true"></span>${k === "gemini" ? "Gemini" : k === "omni" ? "Omni" : "CxC"}: ${_btEsc(texto)}</span>`;
        }).join("");
        const seguro = typeof b.url_panel === "string" && /^https?:\/\//i.test(b.url_panel);
        const enlace = b.bot === "asana" && seguro
            ? `<a class="btn-secondary" href="${_btEsc(b.url_panel)}" target="_blank" rel="noopener noreferrer">Abrir su panel ↗</a>`
            : (b.bot === "asana" ? `<span class="cap-sub">Configura la dirección de su panel en «Configurar».</span>` : "");
        return `<article class="card bt-card${pausa ? " bt-pausa" : ""}" data-bt-bot="${_btEsc(b.bot)}">
            <div class="bt-card-cab">
                <div><h3>${_btEsc(meta.nombre)}</h3><p>${_btEsc(meta.detalle)}</p></div>
                <span class="bt-estado"><span class="bt-dot ${estado[0]}" aria-hidden="true"></span>${estado[1]}</span>
            </div>
            <div class="cap-sub" style="margin:0;">${_btEsc(visto)}${e.modo ? " · " + _btEsc(e.modo) : ""}</div>
            ${pausa ? `<div class="bt-aviso">⏸ En pausa: el bot no atiende mensajes hasta que lo reanudes.</div>` : ""}
            ${b.mensaje ? `<div class="cap-sub">📣 ${_btEsc(b.mensaje)}</div>` : ""}
            <div class="bt-metricas">
                <div><b>${Number(e.mensajes_hoy) || 0}</b><span>Mensajes hoy</span></div>
                <div><b>${Number(e.errores_hoy) || 0}</b><span>Errores hoy</span></div>
                <div><b>${Number(e.outbox_pendientes) || 0}</b><span>En cola</span></div>
            </div>
            <div class="bt-chips">${chips}<span class="bt-chip">👥 ${Number(b.n_usuarios) || 0} usuario${Number(b.n_usuarios) === 1 ? "" : "s"}</span></div>
            ${e.ultimo_error ? `<div class="bt-error">Último error: ${_btEsc(e.ultimo_error)}</div>` : ""}
            <div class="bt-acciones">
                <button type="button" class="btn-secondary" data-bt-config="${_btEsc(b.bot)}">${_btPuedeGestionar ? "Configurar" : "Ver detalle"}</button>
                ${_btPuedeGestionar ? `<button type="button" class="btn-secondary" data-bt-pausar="${_btEsc(b.bot)}" data-bt-habilitado="${b.habilitado ? "1" : "0"}">${b.habilitado ? "⏸ Pausar" : "▶ Reanudar"}</button>` : ""}
                ${enlace}
            </div>
        </article>`;
    }

    // ── Usuarios autorizados ──────────────────────────────────────────────────
    function _btRenderUsuarios() {
        const body = document.getElementById("bots-usuarios-body");
        if (!_btUsuarios.length) {
            body.innerHTML = `<tr><td colspan="5" class="table-empty">Todavía no hay usuarios autorizados: los bots ignoran a todo el mundo hasta que agregues a alguien.</td></tr>`;
            return;
        }
        body.innerHTML = _btUsuarios.map((u, i) => `<tr>
            <td style="white-space:nowrap;">${_btEsc(u.telegram_id)}</td>
            <td>${u.nombre ? _btEsc(u.nombre) : "—"}</td>
            <td>${u.email ? _btEsc(u.email) : "—"}</td>
            <td><div class="bt-chips">${(u.bots || []).map((b) => `<span class="bt-chip">${_btEsc((_BT_BOTS[b] || {}).nombre || b)}</span>`).join("")}</div></td>
            <td style="white-space:nowrap;">${_btPuedeGestionar
                ? `<button type="button" class="btn-secondary" data-bt-editar="${i}">Editar</button> <button type="button" class="btn-secondary" data-bt-borrar="${i}">Quitar</button>` : ""}</td>
        </tr>`).join("");
    }

    function _btPrepararFormUsuario() {
        const form = document.getElementById("bots-form-usuario");
        form.style.display = _btPuedeGestionar ? "block" : "none";
        document.getElementById("bots-u-bots").innerHTML = Object.entries(_BT_BOTS).map(([id, m]) =>
            `<label><input type="checkbox" value="${id}" data-bt-u-bot> ${_btEsc(m.nombre)}</label>`).join("");
    }

    function _btLimpiarFormUsuario() {
        document.getElementById("bots-form-usuario").reset();
        document.getElementById("bots-u-id").readOnly = false;
        document.getElementById("bots-form-titulo").textContent = "Agregar usuario";
        document.getElementById("bots-u-cancelar").style.display = "none";
    }

    async function _btGuardarUsuario(ev) {
        ev.preventDefault();
        const out = document.getElementById("bots-u-resultado");
        const bots = [...document.querySelectorAll("[data-bt-u-bot]:checked")].map((c) => c.value);
        out.innerHTML = "";
        try {
            await _btFetch("/api/bots/usuarios", _btJson("POST", {
                telegram_id: document.getElementById("bots-u-id").value.trim(),
                nombre: document.getElementById("bots-u-nombre").value.trim(),
                email: document.getElementById("bots-u-email").value.trim(),
                bots,
            }));
            _btLimpiarFormUsuario();
            out.innerHTML = _btMensaje("ok", "Usuario guardado. Los bots lo aplican en menos de un minuto.");
            await loadBots();
        } catch (err) {
            out.innerHTML = _btMensaje("error", err.message);
        }
    }

    async function _btBorrarUsuario(u) {
        if (!confirm(`¿Quitar a ${u.nombre || u.telegram_id} de los bots? Dejará de poder usarlos.`)) return;
        try {
            await _btFetch(`/api/bots/usuarios/${encodeURIComponent(u.telegram_id)}`, { method: "DELETE" });
            await loadBots();
        } catch (err) {
            document.getElementById("bots-aviso").innerHTML = _btMensaje("error", err.message);
        }
    }

    // ── Pausar / reanudar ─────────────────────────────────────────────────────
    async function _btPausar(bot, habilitado) {
        const nombre = (_BT_BOTS[bot] || {}).nombre || bot;
        if (habilitado && !confirm(`¿Pausar el bot de ${nombre}? Dejará de atender mensajes hasta que lo reanudes.`)) return;
        try {
            await _btFetch(`/api/bots/${encodeURIComponent(bot)}`, _btJson("PATCH", { habilitado: !habilitado }));
            await loadBots();
        } catch (err) {
            document.getElementById("bots-aviso").innerHTML = _btMensaje("error", err.message);
        }
    }

    // ── Detalle y configuración (modal) ───────────────────────────────────────
    function _btCapturasHtml(lista) {
        if (!lista.length) return `<p class="cap-sub">Este bot todavía no ha enviado capturas a CxC.</p>`;
        return `<div class="table-wrapper"><table class="cxc-table"><thead><tr><th>Recibida</th><th>Tipo</th><th>Estado</th><th>Detalle</th></tr></thead><tbody>${lista.map((c) => {
            const clase = { ENVIADO: "verde", ERROR: "rojo", INCOMPLETO: "amarillo", PENDIENTE: "amarillo" }[c.estado] || "";
            const nota = c.error ? _btEsc(c.error) : ((c.incompleto || []).length ? "Falta: " + c.incompleto.map(_btEsc).join(", ") : (c.odoo_ref ? _btEsc(c.odoo_ref) : "—"));
            return `<tr><td style="white-space:nowrap;">${_capFechaHora(c.creada_en)}</td><td>${_btEsc(_BT_TIPOS_CAPTURA[c.kind] || c.kind)}</td><td><span class="semaphore ${clase}">${_btEsc(c.estado)}</span></td><td>${nota}</td></tr>`;
        }).join("")}</tbody></table></div>`;
    }

    function _btResumenCambio(c) {
        const antes = c.antes || {};
        const despues = c.despues || {};
        const claves = [...new Set([...Object.keys(antes), ...Object.keys(despues)])];
        const corto = (v) => (v && typeof v === "object" ? JSON.stringify(v) : String(v == null ? "—" : v));
        return claves.map((k) => `${_btEsc(k)}: ${_btEsc(corto(antes[k]))} → ${_btEsc(corto(despues[k]))}`).join("; ") || "—";
    }

    function _btDetalleHtml(d) {
        const p = d.parametros || {};
        const ch = d.chats || {};
        const dis = _btPuedeGestionar ? "" : " disabled";
        const modelos = (d.modelos_sugeridos || []).map((m) => `<option value="${_btEsc(m)}"></option>`).join("");
        const hist = (d.historial || []).length
            ? `<table class="cxc-table"><thead><tr><th>Día</th><th>Latidos</th><th>Mensajes</th><th>Errores</th></tr></thead><tbody>${d.historial.map((h) => `<tr><td>${_btEsc(h.dia)}</td><td>${Number(h.latidos) || 0}</td><td>${Number(h.mensajes) || 0}</td><td>${Number(h.errores) || 0}</td></tr>`).join("")}</tbody></table>`
            : `<p class="cap-sub">Sin actividad registrada en los últimos días.</p>`;
        const bit = (d.bitacora || []).length
            ? `<table class="cxc-table"><thead><tr><th>Cuándo</th><th>Quién</th><th>Cambio</th></tr></thead><tbody>${d.bitacora.map((c) => `<tr><td style="white-space:nowrap;">${_capFechaHora(c.en)}</td><td>${_btEsc(c.usuario)}</td><td>${_btResumenCambio(c)}</td></tr>`).join("")}</tbody></table>`
            : `<p class="cap-sub">Nadie ha cambiado la configuración de este bot.</p>`;
        const claveGemini = (d.estado || {}).gemini;
        return `<form id="bot-form-config" data-bt-bot="${_btEsc(d.bot)}" autocomplete="off">
            <div class="bt-cfg">
                <label>Estado del bot
                    <span><label style="flex-direction:row; align-items:center; gap:0.4rem;"><input type="checkbox" id="bot-c-habilitado"${d.habilitado ? " checked" : ""}${dis}> Activo (atiende mensajes)</label></span>
                </label>
                <label>Envío automático tras (minutos)<input type="number" id="bot-c-auto" min="1" max="120" value="${_btEsc(p.auto_envio_min)}"${dis}></label>
                <label>Modelo de Gemini<input type="text" id="bot-c-modelo" list="bot-modelos" maxlength="60" value="${_btEsc(p.gemini_model)}"${dis}><datalist id="bot-modelos">${modelos}</datalist></label>
                <label>Chat de respaldo (id)<input type="text" id="bot-c-respaldo" inputmode="numeric" placeholder="-100…" value="${ch.respaldo == null ? "" : _btEsc(ch.respaldo)}"${dis}></label>
                <label>Chat del grupo (id)<input type="text" id="bot-c-grupo" inputmode="numeric" placeholder="-100…" value="${ch.grupo == null ? "" : _btEsc(ch.grupo)}"${dis}></label>
                <label>Dirección de su panel<input type="url" id="bot-c-url" maxlength="300" placeholder="https://…" value="${_btEsc(d.url_panel)}"${dis}></label>
                <label class="bt-ancho">Mensaje para el equipo (opcional, hasta 280 caracteres)<input type="text" id="bot-c-mensaje" maxlength="280" value="${_btEsc(d.mensaje)}"${dis}></label>
            </div>
            <p class="cap-sub">La clave de Gemini y el token de Telegram no se guardan aquí: se configuran en el entorno del bot${claveGemini === "sin_clave" ? " (este bot reporta que <b>no tiene clave de Gemini</b>)" : ""}.</p>
            ${_btPuedeGestionar ? `<div style="display:flex; gap:0.6rem; align-items:center; flex-wrap:wrap;"><button type="submit" class="btn btn-primary" style="padding:0.4rem 0.9rem;">Guardar cambios</button><span id="bot-c-resultado"></span></div>` : `<p class="cap-sub">Necesitas el permiso «administrar los bots» para cambiar esto.</p>`}
        </form>
        <div class="bt-sec"><h4>Actividad de los últimos días</h4>${hist}</div>
        <div class="bt-sec"><h4>Capturas recientes de este bot</h4>${_btCapturasHtml(d.capturas || [])}</div>
        <div class="bt-sec"><h4>Cambios de configuración</h4>${bit}</div>`;
    }

    function _btAbrirModal(titulo, html) {
        document.getElementById("modal-bot-titulo").textContent = titulo;
        document.getElementById("modal-bot-body").innerHTML = html;
        document.getElementById("modal-bot").style.display = "flex";
    }

    window.cerrarModalBot = function() {
        document.getElementById("modal-bot").style.display = "none";
        _btModalBot = null;
    };

    async function _btAbrirDetalle(bot) {
        _btModalBot = bot;
        const nombre = (_BT_BOTS[bot] || {}).nombre || bot;
        _btAbrirModal(`Bot de ${nombre}`, `<p class="table-empty" style="padding:1rem !important;">Cargando...</p>`);
        try {
            const d = await _btFetch(`/api/bots/${encodeURIComponent(bot)}`);
            if (_btModalBot === bot) _btAbrirModal(`Bot de ${nombre}`, _btDetalleHtml(d));
        } catch (err) {
            _btAbrirModal(`Bot de ${nombre}`, _btMensaje("error", err.message));
        }
    }

    async function _btGuardarConfig(form) {
        const bot = form.dataset.btBot;
        const out = document.getElementById("bot-c-resultado");
        const valor = (id) => document.getElementById(id).value.trim();
        const cuerpo = {
            habilitado: document.getElementById("bot-c-habilitado").checked,
            parametros: { auto_envio_min: valor("bot-c-auto"), gemini_model: valor("bot-c-modelo") },
            chats: { respaldo: valor("bot-c-respaldo"), grupo: valor("bot-c-grupo") },
            url_panel: valor("bot-c-url"),
            mensaje: valor("bot-c-mensaje"),
        };
        out.innerHTML = "";
        try {
            await _btFetch(`/api/bots/${encodeURIComponent(bot)}`, _btJson("PATCH", cuerpo));
            await _btAbrirDetalle(bot);
            const nuevo = document.getElementById("bot-c-resultado");
            if (nuevo) nuevo.innerHTML = _btMensaje("ok", "Guardado. El bot lo aplica en menos de un minuto.");
            await loadBots();
        } catch (err) {
            out.innerHTML = _btMensaje("error", err.message);
        }
    }

    // ── Carga de la pantalla ──────────────────────────────────────────────────
    async function loadBots() {
        const miCarga = ++_btCarga;
        const u = await _bancosSesion();
        _btPuedeGestionar = !!u && (u.rol === "admin" || (u.permisos || []).includes("bots.gestionar"));
        _btPrepararFormUsuarioUnaVez();
        const aviso = document.getElementById("bots-aviso");
        try {
            const [lista, destinos, usuarios] = await Promise.all([
                _btFetch("/api/bots"), _btFetch("/api/bots/destinos"), _btFetch("/api/bots/usuarios"),
            ]);
            if (miCarga !== _btCarga) return;   // llegó una carga más nueva
            _btBots = lista.items || [];
            _btUsuarios = usuarios.items || [];
            aviso.innerHTML = "";
            _btRenderDestinos(destinos);
            document.getElementById("bots-grid").innerHTML = _btBots.map(_btTarjeta).join("");
            _btRenderUsuarios();
        } catch (err) {
            if (miCarga !== _btCarga) return;
            aviso.innerHTML = _btMensaje("error", err.message);
            document.getElementById("bots-grid").innerHTML = "";
        }
        clearTimeout(_btTimer);
        _btTimer = setTimeout(() => {   // se refresca solo mientras la pantalla de bots esté abierta
            if (location.pathname.replace(/\/+$/, "") === "/bots" && !document.hidden && !_btModalBot) loadBots();
        }, _BT_REFRESCO_MS);
    }
    window.loadBots = loadBots;

    let _btFormListo = false;
    function _btPrepararFormUsuarioUnaVez() {
        if (!_btFormListo) { _btPrepararFormUsuario(); _btFormListo = true; }
        else document.getElementById("bots-form-usuario").style.display = _btPuedeGestionar ? "block" : "none";
    }

    // --- Eventos de la pantalla ---------------------------------------------------
    (function _btEventos() {
        const grid = document.getElementById("bots-grid");
        if (!grid) return;
        grid.addEventListener("click", (e) => {
            const cfg = e.target.closest("[data-bt-config]");
            if (cfg) { _btAbrirDetalle(cfg.dataset.btConfig); return; }
            const pa = e.target.closest("[data-bt-pausar]");
            if (pa) _btPausar(pa.dataset.btPausar, pa.dataset.btHabilitado === "1");
        });
        document.getElementById("bots-usuarios-body").addEventListener("click", (e) => {
            const ed = e.target.closest("[data-bt-editar]");
            const bo = e.target.closest("[data-bt-borrar]");
            if (bo) { const u = _btUsuarios[Number(bo.dataset.btBorrar)]; if (u) _btBorrarUsuario(u); return; }
            if (!ed) return;
            const u = _btUsuarios[Number(ed.dataset.btEditar)];
            if (!u) return;
            document.getElementById("bots-u-id").value = u.telegram_id;
            document.getElementById("bots-u-id").readOnly = true;
            document.getElementById("bots-u-nombre").value = u.nombre || "";
            document.getElementById("bots-u-email").value = u.email || "";
            document.querySelectorAll("[data-bt-u-bot]").forEach((c) => { c.checked = (u.bots || []).includes(c.value); });
            document.getElementById("bots-form-titulo").textContent = `Editar a ${u.nombre || u.telegram_id}`;
            document.getElementById("bots-u-cancelar").style.display = "inline-block";
            document.getElementById("bots-u-id").scrollIntoView({ block: "center" });
        });
        document.getElementById("bots-form-usuario").addEventListener("submit", _btGuardarUsuario);
        document.getElementById("bots-u-cancelar").addEventListener("click", _btLimpiarFormUsuario);
        const modal = document.getElementById("modal-bot");
        modal.addEventListener("click", (e) => { if (e.target === modal) window.cerrarModalBot(); });
        modal.addEventListener("submit", (e) => {
            if (e.target.id === "bot-form-config") { e.preventDefault(); _btGuardarConfig(e.target); }
        });
        document.addEventListener("keydown", (e) => { if (e.key === "Escape") window.cerrarModalBot(); });
    })();

    // SPA navigation click handling for nav links and dashboard cards
    document.querySelectorAll(".nav-link").forEach(link => {
        link.addEventListener("click", (e) => {
            const targetPage = link.dataset.page;
            if (targetPage) {
                e.preventDefault();
                history.pushState(null, "", "/" + targetPage);
                initCurrentPage();
            }
        });
    });

    window.addEventListener("popstate", () => {
        initCurrentPage();
    });

    // Initialize current page tab and load its data after all functions are declared
    initCurrentPage();
});
