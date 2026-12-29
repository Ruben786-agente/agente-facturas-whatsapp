# -*- coding: utf-8 -*-
"""
Acciones del panel sobre lo pendiente: abrir la carpeta en OneDrive o Google Drive, marcar como revisado,
y corregir a mano una factura en Revisión para añadirla al Excel.
"""

import logging

from validar_cif import comprobar as comprobar_cif
from io import BytesIO

from flask import Blueprint, request, redirect, session, render_template_string, url_for, flash, send_file

from almacenamiento_tenant import storage_para_tenant
from basededatos import (obtener_estado_conexiones, marcar_revisada, obtener_carpeta_sin_identificar,
                         obtener_revision, resolver_sin_identificar, resolver_empresa_cliente_por_cif,
                         listar_proveedores_aprendidos, olvidar_proveedor_aprendido,
                         obtener_sin_identificar, obtener_informe_periodo, listar_empresas_activas, eliminar_tickets_de_empresa, olvidar_documentos_vistos, listar_sin_identificar_ilegibles)
from estilo_web import pagina
from basededatos import registrar_actividad
from panel_web import login_requerido
from periodo_fiscal import nombres_excel_posibles, periodo_efectivo, MESES
from procesamiento import reprocesar_revision, asignar_sin_identificar, marcar_venta_propia
from clasificador_documentos import nombre_archivo_destino

log = logging.getLogger("revision_web")
bp_revision = Blueprint("revision", __name__)

FILAS_DESGLOSE = 4


def _storage(tenant_id):
    return storage_para_tenant(tenant_id)


def _numero(texto):
    """'1.234,56 €' / '1234.56' / '' -> float o None. Acepta coma decimal."""
    t = (texto or "").replace("€", "").replace(" ", "").strip()
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    return float(t)


# ---------------------------------------------------------------------------
# Marcar como revisado / abrir
# ---------------------------------------------------------------------------

@bp_revision.route("/revision/<factura_id>/restaurar", methods=["POST"])
@login_requerido
def restaurar(factura_id):
    from basededatos import restaurar_descartada
    if restaurar_descartada(session["tenant_id"], factura_id):
        registrar_actividad(session["tenant_id"], "Factura restaurada", f"Factura {factura_id[:8]} devuelta a pendientes")
        flash("Restaurada: vuelve a estar en la lista de pendientes.")
    else:
        flash("No se ha podido restaurar (han pasado más de 30 días o ya no está).")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/revision/<factura_id>/revisada", methods=["POST"])
@login_requerido
def revisada(factura_id):
    if marcar_revisada(session["tenant_id"], factura_id, descartada=True):
        registrar_actividad(session["tenant_id"], "Factura quitada de la lista", f"Factura {factura_id[:8]} (se puede restaurar 30 días)")
        flash("Quitada de la lista. Si se arrepiente, puede restaurarla durante 30 días desde «Quitadas de la lista» en el panel.")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/revision/quitar-todas", methods=["POST"])
@login_requerido
def quitar_todas():
    from basededatos import marcar_todas_revisadas
    n = marcar_todas_revisadas(session["tenant_id"])
    if n:
        registrar_actividad(session["tenant_id"], "Facturas quitadas de la lista de golpe", f"{n} facturas (se pueden restaurar 30 días)")
        flash(f"Quitadas {n} facturas de la lista, sin añadirlas al Excel. Si se arrepiente, puede restaurarlas una a una durante 30 días desde «Quitadas de la lista».")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/sin-identificar/<documento_id>/revisado", methods=["POST"])
@login_requerido
def sin_identificar_revisado(documento_id):
    if resolver_sin_identificar(session["tenant_id"], documento_id):
        registrar_actividad(session["tenant_id"], "Documento sin identificar quitado", f"Documento {documento_id[:8]}")
        flash("Documento quitado de la lista de sin identificar.")
    return redirect(url_for("panel.panel"))


def _abrir(enlace_fn):
    try:
        storage = _storage(session["tenant_id"])
        if not storage:
            raise RuntimeError("No hay almacenamiento conectado")
        return redirect(enlace_fn(storage))
    except Exception:
        log.exception("No se pudo abrir el enlace de OneDrive")
        flash("No se ha podido abrir la carpeta. Puede que ya no exista o que haya que volver a conectar el almacenamiento.")
        return redirect(url_for("panel.panel"))


@bp_revision.route("/abrir/revision/<factura_id>")
@login_requerido
def abrir_revision(factura_id):
    r = obtener_revision(session["tenant_id"], factura_id)
    if not r:
        return redirect(url_for("panel.panel"))
    carpeta = r["empresa"]["carpeta_revision_id"]
    nombre = (r["datos"] or {}).get("archivo")

    def enlace(storage):
        if nombre:
            archivo = storage.buscar_archivo_por_nombre(carpeta, nombre)
            if archivo:
                return storage.obtener_enlace(archivo.id)
        return storage.obtener_enlace(carpeta)
    return _abrir(enlace)


def _tipo_archivo(nombre, contenido):
    """Tipo de contenido para enseñar el original en el navegador (PDF o imagen)."""
    n = (nombre or "").lower()
    if contenido[:5] == b"%PDF-" or n.endswith(".pdf"):
        return "application/pdf"
    if contenido[:3] == b"\xff\xd8\xff" or n.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if contenido[:8] == b"\x89PNG\r\n\x1a\n" or n.endswith(".png"):
        return "image/png"
    return "application/octet-stream"


@bp_revision.route("/ver/revision/<factura_id>")
@login_requerido
def ver_revision(factura_id):
    """Enseña la factura original en el navegador, leyéndola del almacenamiento a través del agente
    (no hace falta abrir OneDrive ni Google Drive)."""
    r = obtener_revision(session["tenant_id"], factura_id)
    if not r:
        return redirect(url_for("panel.panel"))
    nombre = (r["datos"] or {}).get("archivo")
    try:
        storage = _storage(session["tenant_id"])
        if not storage:
            raise RuntimeError("No hay almacenamiento conectado")
        archivo = storage.buscar_archivo_por_nombre(r["empresa"]["carpeta_revision_id"], nombre) if nombre else None
        if not archivo:
            flash("No se encuentra el original en la carpeta de revisión (puede que lo haya movido o borrado).")
            return redirect(url_for("panel.panel"))
        contenido = storage.descargar_archivo(archivo.id)
    except Exception:
        log.exception("No se pudo leer la factura original")
        flash("No se ha podido abrir la factura. Compruebe que el almacenamiento sigue conectado en Conexiones.")
        return redirect(url_for("panel.panel"))
    tipo = _tipo_archivo(nombre, contenido)
    return send_file(BytesIO(contenido), mimetype=tipo, as_attachment=(tipo == "application/octet-stream"),
                     download_name=nombre or "factura")


@bp_revision.route("/sin-identificar/reintentar", methods=["POST"])
@login_requerido
def reintentar_ilegibles():
    """Devuelve a la carpeta Entrada lo que se apartó como «ilegible o borroso» (p. ej. porque la IA no estaba disponible) para que se lea de
    nuevo. Si el PDF original sigue en Entrada/Procesados se devuelve él entero (así se vuelve a dividir bien); si no, las páginas sueltas."""
    import re
    from almacenamiento_tenant import proveedor_almacenamiento
    from sondeo_entrada import asegurar_carpetas
    tenant_id = session["tenant_id"]
    docs = listar_sin_identificar_ilegibles(tenant_id)
    carpeta_sin = obtener_carpeta_sin_identificar(tenant_id)
    try:
        storage = _storage(tenant_id)
        if not docs or not storage or not carpeta_sin:
            flash("No hay documentos que volver a leer.")
            return redirect(url_for("panel.panel"))
        carpetas = asegurar_carpetas(storage, tenant_id, proveedor_almacenamiento(tenant_id))
        procesados, _ = storage.listar_contenido(carpetas["procesados"])
        originales = {}
        devueltos_originales, devueltas_paginas = 0, 0
        for d in docs:
            nombre_pagina = nombre_archivo_destino(d["nombre_archivo"], "REVISION", d["motivo"])
            base = re.sub(r"_p\d+(-\d+)?(\.\w+)?$", "", d["nombre_archivo"])
            if base not in originales:
                originales[base] = next((a for a in procesados if re.fullmatch(r"\d{8}-\d{6}_" + re.escape(base) + r"\.\w+", a.nombre)), None)
                if originales[base] is not None:
                    ext = originales[base].nombre.rsplit(".", 1)[-1]
                    storage.mover_o_renombrar(originales[base].id, carpetas["entrada"], f"{base}.{ext}")
                    devueltos_originales += 1
            archivo = storage.buscar_archivo_por_nombre(carpeta_sin, nombre_pagina)
            if originales[base] is not None:
                if archivo:
                    storage.eliminar_archivo(archivo.id)   # la página suelta sobra: se vuelve a leer el PDF entero
            elif archivo:
                storage.mover_o_renombrar(archivo.id, carpetas["entrada"], d["nombre_archivo"])
                devueltas_paginas += 1
            resolver_sin_identificar(tenant_id, d["id"])
    except Exception:
        log.exception("No se pudieron devolver los documentos a Entrada")
        flash("No se ha podido completar. Compruebe que el almacenamiento sigue conectado en Conexiones e inténtelo de nuevo.")
        return redirect(url_for("panel.panel"))
    flash(f"Hecho: {devueltos_originales + devueltas_paginas} archivo(s) devueltos a la carpeta Entrada. Se leerán de nuevo en unos minutos.")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/revision/<factura_id>/aceptar", methods=["POST"])
@login_requerido
def aceptar(factura_id):
    """La gestoría da por buena la lectura del agente tal como está y la añade al Excel (sin tener que rellenar el formulario)."""
    tenant_id = session["tenant_id"]
    r = obtener_revision(tenant_id, factura_id)
    if not r or r["destino"] != "REVISION" or not r["datos"] or not r["datos"].get("factura"):
        flash("Esta factura no se puede añadir desde aquí.")
        return redirect(url_for("panel.panel"))
    try:
        storage = _storage(tenant_id)
        if not storage:
            raise RuntimeError("No hay almacenamiento conectado")
        res = reprocesar_revision(storage, tenant_id, factura_id, r["datos"]["factura"])
    except Exception:
        log.exception("Fallo aceptando la factura %s", factura_id)
        flash("Ha habido un problema al guardar. Inténtelo de nuevo.")
        return redirect(url_for("panel.panel"))
    if res["accion"] in ("procesada", "duplicado_exacto"):
        registrar_actividad(tenant_id, "Factura aceptada tal cual", f"{(r['datos']['factura'].get('num_factura') or '')} · {r['empresa']['nombre']}")
    if res["accion"] == "procesada":
        flash(f"Añadida al Excel de {r['empresa']['nombre']}.")
    elif res["accion"] == "duplicado_exacto":
        flash("Esa factura ya estaba anotada; se ha quitado de la lista.")
    else:
        flash(f"No se ha podido añadir tal cual ({res.get('motivo') or 'datos incompletos'}). Corríjala a mano.")
        return redirect(url_for("revision.corregir", factura_id=factura_id))
    return redirect(url_for("panel.panel"))


@bp_revision.route("/revision/<factura_id>/venta-propia", methods=["POST"])
@login_requerido
def venta_propia(factura_id):
    """El emisor sin CIF es el propio cliente: se anota como venta suya (y, si se pide, también las demás iguales)."""
    tenant_id = session["tenant_id"]
    try:
        storage = _storage(tenant_id)
        if not storage:
            raise RuntimeError("No hay almacenamiento conectado")
        res = marcar_venta_propia(storage, tenant_id, factura_id, aplicar_a_todas=request.form.get("todas") == "1")
    except Exception:
        log.exception("Fallo en venta propia %s", factura_id)
        flash("Ha habido un problema al guardar. Inténtelo de nuevo.")
        return redirect(url_for("panel.panel"))
    registrar_actividad(tenant_id, "Marcadas como venta del cliente", f"{res['hechas']} añadida(s)")
    partes = []
    if res["hechas"]:
        partes.append(f"{res['hechas']} factura(s) añadida(s) como venta del cliente")
    if res["duplicadas"]:
        partes.append(f"{res['duplicadas']} ya estaban anotadas")
    if res["fallidas"]:
        partes.append(f"{res['fallidas']} no se han podido añadir (revíselas con «Corregir y añadir»)")
    flash(". ".join(partes) + "." if partes else "No se ha podido añadir.")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/tickets/<cif>/devolver", methods=["POST"])
@login_requerido
def devolver_tickets(cif):
    """Devuelve a Entrada los archivos de la carpeta Tickets de un cliente y quita sus tickets de la lista, para que se lean de nuevo
    (p. ej. facturas del propio cliente que cayeron en Tickets por error)."""
    from almacenamiento_tenant import proveedor_almacenamiento
    from sondeo_entrada import asegurar_carpetas
    tenant_id = session["tenant_id"]
    empresa = resolver_empresa_cliente_por_cif(tenant_id, [cif])
    try:
        storage = _storage(tenant_id)
        if not empresa or not storage or not empresa.get("carpeta_tickets_id"):
            flash("No se ha encontrado la carpeta de tickets de ese cliente.")
            return redirect(url_for("panel.panel"))
        carpetas = asegurar_carpetas(storage, tenant_id, proveedor_almacenamiento(tenant_id))
        _, archivos = storage.listar_contenido(empresa["carpeta_tickets_id"])
        for a in archivos:
            storage.mover_o_renombrar(a.id, carpetas["entrada"], a.nombre)
        eliminar_tickets_de_empresa(tenant_id, empresa["id"])
        olvidar_documentos_vistos(tenant_id)   # si no, al releerlos se saltarían por «ya leídos» y se perderían
    except Exception:
        log.exception("No se pudieron devolver los tickets de %s", cif)
        flash("No se ha podido completar. Compruebe que el almacenamiento sigue conectado en Conexiones e inténtelo de nuevo.")
        return redirect(url_for("panel.panel"))
    flash(f"Hecho: {len(archivos)} archivo(s) de Tickets devueltos a Entrada. Se leerán de nuevo en unos minutos.")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/sin-identificar/<documento_id>/ver")
@login_requerido
def ver_sin_identificar(documento_id):
    """Enseña un documento de «Sin identificar» leyéndolo a través del agente."""
    d = obtener_sin_identificar(session["tenant_id"], documento_id)
    carpeta = obtener_carpeta_sin_identificar(session["tenant_id"])
    if not d or not carpeta:
        return redirect(url_for("panel.panel"))
    nombre = nombre_archivo_destino(d["nombre_archivo"], "REVISION", d["motivo"])
    try:
        storage = _storage(session["tenant_id"])
        archivo = storage.buscar_archivo_por_nombre(carpeta, nombre) if storage else None
        if not archivo:
            flash("No se encuentra el documento en la carpeta «Sin identificar» (puede que lo haya movido o borrado).")
            return redirect(url_for("panel.panel"))
        contenido = storage.descargar_archivo(archivo.id)
    except Exception:
        log.exception("No se pudo leer el documento sin identificar")
        flash("No se ha podido abrir el documento. Compruebe que el almacenamiento sigue conectado en Conexiones.")
        return redirect(url_for("panel.panel"))
    tipo = _tipo_archivo(nombre, contenido)
    return send_file(BytesIO(contenido), mimetype=tipo, as_attachment=(tipo == "application/octet-stream"), download_name=nombre)




@bp_revision.route("/sin-identificar/<documento_id>/asignar", methods=["GET", "POST"])
@login_requerido
def asignar(documento_id):
    tenant_id = session["tenant_id"]
    d = obtener_sin_identificar(tenant_id, documento_id)
    if not d:
        flash("Ese documento ya no está pendiente.")
        return redirect(url_for("panel.panel"))
    error = None
    if request.method == "POST":
        try:
            storage = _storage(tenant_id)
            if not storage:
                raise RuntimeError("No hay almacenamiento conectado")
            res = asignar_sin_identificar(storage, tenant_id, d, request.form.get("cif_empresa", ""))
            if res["accion"] == "error":
                error = res["motivo"]
            else:
                destino = {"procesada": "Anotada en el Excel.", "duplicado_exacto": "Ya estaba anotada, no se ha duplicado.",
                           "ticket": "Guardada como ticket.", "revision": "Ha quedado en la Revisión de ese cliente para que la corrija (" + str(res.get("motivo") or "") + ")."
                           }.get(res["accion"], "Hecho.")
                registrar_actividad(tenant_id, "Documento asignado a un cliente", f"{res['empresa']}: {res['accion']}")
                flash(f"Asignada a {res['empresa']}. {destino}")
                return redirect(url_for("panel.panel"))
        except Exception:
            log.exception("Fallo asignando el documento %s", documento_id)
            error = "Ha habido un problema. Inténtelo de nuevo."
    return render_template_string(PLANTILLA_ASIGNAR, documento_id=documento_id, motivo=d["motivo"] or "-", error=error,
                                  empresas=listar_empresas_activas(tenant_id),
                                  gestoria_nombre=obtener_estado_conexiones(tenant_id)["nombre"])


@bp_revision.route("/abrir/sin-identificar")
@login_requerido
def abrir_sin_identificar():
    carpeta = obtener_carpeta_sin_identificar(session["tenant_id"])
    if not carpeta:
        return redirect(url_for("panel.panel"))
    return _abrir(lambda storage: storage.obtener_enlace(carpeta))


@bp_revision.route("/abrir/excel")
@login_requerido
def abrir_excel():
    """Abre en OneDrive o Google Drive el Excel de un cliente y periodo (o, si ya no está, la carpeta de Excel)."""
    empresa = resolver_empresa_cliente_por_cif(session["tenant_id"], [request.args.get("cif", "")])
    periodo = request.args.get("periodo", "")
    if not empresa or not empresa.get("carpeta_excel_id"):
        return redirect(url_for("panel.panel"))
    carpeta = empresa["carpeta_excel_id"]
    nombres = nombres_excel_posibles(empresa["cif_nif"], periodo_efectivo(session["tenant_id"], empresa["cif_nif"], periodo))

    def enlace(storage):
        for nombre in nombres:
            archivo = storage.buscar_archivo_por_nombre(carpeta, nombre)
            if archivo:
                return storage.obtener_enlace(archivo.id)
        return storage.obtener_enlace(carpeta)
    return _abrir(enlace)


PLANTILLA_INFORME = pagina("Informe de comprobación", """
<style>
  .informe h1 { font-size: 34px; }
  .cifras { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 14px; margin: 22px 0; }
  .cifra { background: var(--superficie); border: 1px solid var(--linea); border-radius: 10px; padding: 14px 16px; }
  .cifra b { display: block; font-size: 26px; }
  .cifra span { color: var(--tinta-2); font-size: 14px; }
  .informe h2 { font-size: 21px; margin: 28px 0 8px; }
  @media print { .barra, .no-imprimir { display: none !important; } }
</style>
<main class="pagina informe">
  <p class="no-imprimir"><a href="{{ url_for('panel.panel') }}">&larr; Volver al panel</a></p>
  <h1>Informe de comprobación</h1>
  <p class="tenue">{{ i.empresa }} ({{ i.cif }}) &middot; {{ etiqueta }}. Resumen para comprobar rápido lo que ha hecho el agente.</p>
  <div class="cifras">
    <div class="cifra"><b>{{ i.ventas }}</b><span>ventas &middot; {{ i.ventas_total|eur }}</span></div>
    <div class="cifra"><b>{{ i.compras }}</b><span>compras &middot; {{ i.compras_total|eur }}</span></div>
    <div class="cifra"><b>{{ i.dudosas|length }}</b><span>en revisión (no están en el Excel)</span></div>
    <div class="cifra"><b>{{ i.tickets }}</b><span>tickets &middot; {{ i.tickets_total|eur }}</span></div>
    {% if i.revisadas %}<div class="cifra"><b>{{ i.revisadas }}</b><span>revisadas por usted</span></div>{% endif %}
  </div>

  <h2>Huecos en la numeración de ventas</h2>
  {% if i.huecos %}<p class="alerta">Faltan estos números entre las ventas de este periodo: <strong>{{ i.huecos|join(", ") }}</strong>. Pueden ser facturas anuladas o archivos que no han llegado.</p>
  {% else %}<p class="tenue">No se detectan huecos (se comprueba entre la primera y la última factura de cada serie).</p>{% endif %}

  <h2>Posibles duplicadas</h2>
  {% if i.duplicadas %}<p class="alerta">Hay más de una factura con el mismo número, proveedor e importe: <strong>{{ i.duplicadas|join(", ") }}</strong>.</p>
  {% else %}<p class="tenue">Ninguna.</p>{% endif %}

  <h2>Posibles facturas que faltan</h2>
  {% if i.faltan_habituales %}
  <p class="tenue">Proveedores que mandaron factura en al menos 2 de los 3 periodos anteriores y en este todavía no. Es solo un aviso: puede ser un gasto que no se repite.</p>
  <div class="tabla"><table class="apilable">
    <tr><th>Proveedor</th><th class="num">Veces (últimos 3)</th><th>Última factura</th><th class="num">Importe</th></tr>
    {% for h in i.faltan_habituales %}
    <tr><td data-label="Proveedor">{{ h.nombre }}<span class="sec">{{ h.cif }}</span></td><td data-label="Veces" class="num">{{ h.veces }}</td>
      <td data-label="Última factura">{{ h.ultima_fecha }}</td><td data-label="Importe" class="num">{{ h.ultimo_total|eur }}</td></tr>
    {% endfor %}
  </table></div>
  <p class="no-imprimir" style="margin-top:12px;"><button class="btn" type="button" id="copiar-falta">Copiar mensaje para el cliente</button>
    <span id="copiado" class="tenue" style="margin-left:10px;"></span></p>
  <textarea id="texto-falta" style="position:absolute;left:-9999px;" readonly>{{ mensaje_falta }}</textarea>
  <script>
    document.getElementById('copiar-falta').addEventListener('click', function () {
      var t = document.getElementById('texto-falta'), aviso = document.getElementById('copiado');
      t.select();
      try { document.execCommand('copy'); aviso.textContent = 'Copiado.'; } catch (e) { aviso.textContent = 'No se ha podido copiar; seleccione el texto a mano.'; }
    });
  </script>
  {% else %}<p class="tenue">No se detecta ningún proveedor habitual sin factura (hace falta que haya al menos 2 de los 3 periodos anteriores).</p>{% endif %}

  <h2>Facturas dudosas</h2>
  {% if i.dudosas %}
  <div class="tabla"><table class="apilable">
    <tr><th>Fecha</th><th>Nº factura</th><th>Proveedor</th><th class="num">Total</th><th>Motivo</th><th></th></tr>
    {% for d in i.dudosas %}
    <tr><td data-label="Fecha">{{ d.fecha }}</td><td data-label="Nº factura">{{ d.num }}</td><td data-label="Proveedor">{{ d.proveedor }}</td>
      <td data-label="Total" class="num">{{ d.total|eur }}</td><td data-label="Motivo">{{ d.motivo }}</td>
      <td class="no-imprimir"><a class="btn discreto" href="{{ url_for('revision.ver_revision', factura_id=d.id) }}" target="_blank" rel="noopener">Ver original</a>
        {% if d.corregible %}<a class="btn" href="{{ url_for('revision.corregir', factura_id=d.id) }}">Corregir</a>{% endif %}</td></tr>
    {% endfor %}
  </table></div>
  {% else %}<p class="tenue">No hay facturas pendientes de revisar en este periodo.</p>{% endif %}

  <p class="no-imprimir" style="margin-top:26px;"><button class="btn" type="button" onclick="window.print()">Imprimir o guardar como PDF</button></p>
  <p class="tenue" style="margin-top:14px;font-size:14px;">Este informe no sustituye a su revisión: indica dónde mirar primero. Los huecos y duplicadas son avisos, no errores seguros.</p>
</main>
""", activa="panel")


@bp_revision.route("/informe")
@login_requerido
def informe_comprobacion():
    """Informe de comprobación de un cliente y periodo; solo se genera cuando el usuario lo pide con el botón del panel."""
    clave = request.args.get("clave", "")
    i = obtener_informe_periodo(session["tenant_id"], request.args.get("cif", ""), clave)
    if not i:
        return redirect(url_for("panel.panel"))
    anio, _, resto = clave.partition("-")
    etiqueta = f"{resto[1:]}T {anio}" if resto.startswith("T") else f"{MESES[int(resto) - 1]} {anio}"
    mensaje_falta = ""
    if i["faltan_habituales"]:
        lineas = "\n".join(f"- {h['nombre']} (la última, del {h['ultima_fecha']}, por {format(h['ultimo_total'], '.2f').replace('.', ',')} €)" for h in i["faltan_habituales"])
        mensaje_falta = (f"Buenos días. Revisando {etiqueta} de {i['empresa']}, no hemos recibido todavía estas facturas que suelen llegar cada periodo:\n"
                         f"{lineas}\n¿Nos las puede enviar, o confirmarnos si este periodo no hay? Gracias.")
    return render_template_string(PLANTILLA_INFORME, i=i, etiqueta=etiqueta, mensaje_falta=mensaje_falta)


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _tandas_abiertas(storage, tenant_id, empresa, periodo_texto, pendientes=None):
    """[(tanda, contenido)] de los Excel de compras/ventas abiertos de un cliente y periodo (los que aún no se han descargado)."""
    from basededatos import tandas_pendientes
    from periodo_fiscal import periodo_a_slug
    slug = periodo_a_slug(periodo_efectivo(tenant_id, empresa["cif_nif"], periodo_texto))
    grupo = (pendientes if pendientes is not None else tandas_pendientes(tenant_id)).get((empresa["cif_nif"], slug), [])
    salida = []
    for t in grupo:
        if t["cerrada_en"] is not None:
            continue
        archivo = storage.buscar_archivo_por_nombre(empresa["carpeta_excel_id"], t["nombre"])
        if archivo:
            salida.append((t, storage.descargar_archivo(archivo.id)))
    return salida


def _archivos_tandas(programa, items):
    """(archivos, convertido): los ficheros a entregar para unos Excel de tanda. Siempre uno de compras y otro de ventas, nunca juntos.
    Para ContaSOL, Sage 50 y Holded van además sus ficheros de importación y el LEEME."""
    from exportadores import convertir
    from generar_excel_mieos import juntar_tandas
    res = None
    try:
        res = convertir(programa, juntar_tandas([(t["tipo"], c) for t, c in items]))
    except Exception:
        log.exception("No se pudo convertir el Excel al formato del programa contable; se entrega el de miEOS")
    if res:
        archivos, leeme = res
        return [("LEEME.txt", leeme)] + list(archivos) + [("original_" + t["nombre"], c) for t, c in items], True
    return [(t["nombre"], c) for t, c in items], False


def _archivos_antiguo(programa, nombre, contenido):
    """Lo mismo para el Excel acumulado de antes (COMPRAS y VENTAS en dos hojas): miEOS sale en dos archivos separados."""
    from exportadores import convertir
    from generar_excel_mieos import separar_por_tipo
    res = None
    try:
        res = convertir(programa, contenido)
    except Exception:
        log.exception("No se pudo convertir el Excel antiguo al formato del programa contable")
    if res:
        archivos, leeme = res
        return [("LEEME.txt", leeme)] + list(archivos) + [("original_" + nombre, contenido)], True
    resto = nombre[len("Export_"):] if nombre.startswith("Export_") else nombre
    return [(("Compras_" if tipo == "COMPRAS" else "Ventas_") + resto, b) for tipo, b in separar_por_tipo(contenido)], False


def _entrega(archivos, convertido, base):
    """Un solo Excel se entrega tal cual; varios, en un ZIP."""
    if not convertido and len(archivos) == 1:
        return send_file(BytesIO(archivos[0][1]), as_attachment=True, download_name=archivos[0][0], mimetype=XLSX_MIME)
    import zipfile
    b = BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, c in archivos:
            z.writestr(n, c)
    b.seek(0)
    return send_file(b, as_attachment=True, download_name=base + (" - importacion.zip" if convertido else ".zip"), mimetype="application/zip")


def _antiguo(storage, tenant_id, empresa, periodo_texto):
    """(nombre, contenido) del Excel acumulado de antes de ese cliente y periodo, o (None, None) si ya no está."""
    for candidato in nombres_excel_posibles(empresa["cif_nif"], periodo_efectivo(tenant_id, empresa["cif_nif"], periodo_texto)):
        archivo = storage.buscar_archivo_por_nombre(empresa["carpeta_excel_id"], candidato)
        if archivo:
            return candidato, storage.descargar_archivo(archivo.id)
    return None, None


@bp_revision.route("/descargar/excels")
@login_requerido
def descargar_excels():
    """Descarga en un solo ZIP los Excel nuevos de todos los clientes de un periodo (mes o trimestre)."""
    import time
    import zipfile
    from basededatos import obtener_resumen_panel, obtener_programa, tandas_pendientes, cerrar_tandas, periodos_con_tandas
    from periodo_fiscal import periodo_a_slug
    clave = request.args.get("clave", "").strip()
    tenant_id = session["tenant_id"]
    datos = obtener_resumen_panel(tenant_id, trimestre=clave or None)
    clientes = [c for c in datos["clientes"] if c["facturas"] and (not clave or c["clave"] == clave)]
    if not clientes:
        flash("No hay Excel que descargar en ese periodo.")
        return redirect(url_for("panel.panel"))
    storage = _storage(tenant_id)
    if not storage:
        flash("No hay almacenamiento conectado. Conéctelo en Conexiones.")
        return redirect(url_for("panel.panel"))
    programa_t = obtener_programa(tenant_id)
    pendientes, con_tandas = tandas_pendientes(tenant_id), periodos_con_tandas(tenant_id)
    inicio, buffer, faltan, cerrar, n_archivos = time.time(), BytesIO(), [], [], 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for c in clientes:
            if time.time() - inicio > 90:   # el servidor corta las peticiones largas: lo que no cabe se avisa dentro del ZIP
                faltan.append(f"{c['empresa']} ({c['cif']}): no ha dado tiempo, descárguelo desde el panel")
                continue
            try:
                empresa = resolver_empresa_cliente_por_cif(tenant_id, [c["cif"]])
                if not empresa or not empresa.get("carpeta_excel_id"):
                    raise RuntimeError("sin carpeta de Excel")
                slug = periodo_a_slug(periodo_efectivo(tenant_id, empresa["cif_nif"], c["periodo"]))
                items = _tandas_abiertas(storage, tenant_id, empresa, c["periodo"], pendientes)
                if items:
                    archivos, convertido = _archivos_tandas(programa_t, items)
                    cerrar += [t["id"] for t, _ in items]
                elif (empresa["cif_nif"], slug) in con_tandas:
                    continue   # todo lo de este cliente ya está descargado
                else:
                    nombre, contenido_c = _antiguo(storage, tenant_id, empresa, c["periodo"])
                    if not nombre:
                        raise RuntimeError("el Excel ya no está en la carpeta")
                    archivos, convertido = _archivos_antiguo(programa_t, nombre, contenido_c)
                carpeta = f"{empresa['cif_nif']}_{slug}/"
                for n_c, b_c in archivos:
                    z.writestr(carpeta + n_c, b_c)
                    n_archivos += 1
            except Exception as e:
                log.warning("No se pudo añadir el Excel de un cliente al ZIP: %s", e)
                faltan.append(f"{c['empresa']} ({c['cif']}): no se ha podido descargar")
        if faltan:
            z.writestr("LEEME.txt", "No se han incluido estos Excel:\n" + "\n".join(faltan) + "\n")
    if not n_archivos and not faltan:
        flash("No hay Excel nuevos que descargar: todo lo de este periodo ya está descargado.")
        return redirect(url_for("panel.panel"))
    cerrar_tandas(tenant_id, cerrar)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name=f"Excel_{clave or 'todos'}.zip", mimetype="application/zip")


@bp_revision.route("/descargar/excel")
@login_requerido
def descargar_excel():
    """Descarga los Excel nuevos (uno de compras y otro de ventas) de un cliente y periodo a través del agente.
    Al descargarlos se cierran: las facturas que lleguen después irán a otros Excel y no se duplicarán asientos al importar."""
    from basededatos import cerrar_tandas, hay_tandas
    from periodo_fiscal import periodo_a_slug
    tenant_id = session["tenant_id"]
    empresa = resolver_empresa_cliente_por_cif(tenant_id, [request.args.get("cif", "")])
    if not empresa or not empresa.get("carpeta_excel_id"):
        return redirect(url_for("panel.panel"))
    periodo = request.args.get("periodo", "")
    try:
        storage = _storage(tenant_id)
        if not storage:
            raise RuntimeError("No hay almacenamiento conectado")
        from basededatos import obtener_programa
        programa = obtener_programa(tenant_id)
        items = _tandas_abiertas(storage, tenant_id, empresa, periodo)
        if items:
            archivos, convertido = _archivos_tandas(programa, items)
            base = f"Excel_{empresa['cif_nif']}_{periodo_a_slug(periodo_efectivo(tenant_id, empresa['cif_nif'], periodo))}"
            respuesta = _entrega(archivos, convertido, base)
            cerrar_tandas(tenant_id, [t["id"] for t, _ in items])
            return respuesta
        slug = periodo_a_slug(periodo_efectivo(tenant_id, empresa["cif_nif"], periodo))
        if hay_tandas(tenant_id, empresa["cif_nif"], slug):
            flash("No hay Excel nuevos: todo lo de este cliente ya está descargado. Si necesita volver a bajar uno, use «Descargar otra vez».")
            return redirect(url_for("panel.panel"))
        nombre, contenido = _antiguo(storage, tenant_id, empresa, periodo)
        if not nombre:
            flash("Ese Excel ya no está en la carpeta (puede que lo haya retirado). Las facturas nuevas irán a uno nuevo.")
            return redirect(url_for("panel.panel"))
        archivos, convertido = _archivos_antiguo(programa, nombre, contenido)
        return _entrega(archivos, convertido, nombre.rsplit(".", 1)[0])
    except Exception:
        log.exception("No se pudo descargar el Excel")
        flash("No se ha podido descargar el Excel. Compruebe que el almacenamiento sigue conectado en Conexiones.")
        return redirect(url_for("panel.panel"))


@bp_revision.route("/descargar/tanda/<tanda_id>")
@login_requerido
def descargar_tanda(tanda_id):
    """Vuelve a descargar un Excel que ya se había descargado y aún no se ha marcado como importado."""
    from basededatos import obtener_tanda, obtener_programa
    tenant_id = session["tenant_id"]
    t = obtener_tanda(tenant_id, tanda_id)
    empresa = resolver_empresa_cliente_por_cif(tenant_id, [t["cif"]]) if t else None
    if not t or not empresa or not empresa.get("carpeta_excel_id"):
        return redirect(url_for("panel.panel"))
    try:
        storage = _storage(tenant_id)
        archivo = storage.buscar_archivo_por_nombre(empresa["carpeta_excel_id"], t["nombre"]) if storage else None
        if not archivo:
            flash("Ese Excel ya no está en la carpeta (puede que lo haya retirado).")
            return redirect(url_for("panel.panel"))
        archivos, convertido = _archivos_tandas(obtener_programa(tenant_id), [(t, storage.descargar_archivo(archivo.id))])
        return _entrega(archivos, convertido, t["nombre"].rsplit(".", 1)[0])
    except Exception:
        log.exception("No se pudo volver a descargar el Excel")
        flash("No se ha podido descargar el Excel. Compruebe que el almacenamiento sigue conectado en Conexiones.")
        return redirect(url_for("panel.panel"))


@bp_revision.route("/excel/<tanda_id>/importado", methods=["POST"])
@login_requerido
def tanda_importada(tanda_id):
    from basededatos import marcar_tanda_importada
    if marcar_tanda_importada(session["tenant_id"], tanda_id):
        registrar_actividad(session["tenant_id"], "Excel marcado como importado", f"Excel {tanda_id[:8]}")
        flash("Hecho: ese Excel ya no aparece en la lista. El archivo sigue en su carpeta por si lo necesita.")
    return redirect(url_for("panel.panel"))


@bp_revision.route("/excel/antiguo/importado", methods=["POST"])
@login_requerido
def antiguo_importado():
    from basededatos import marcar_antiguo_importado
    from periodo_fiscal import periodo_a_slug
    tenant_id = session["tenant_id"]
    empresa = resolver_empresa_cliente_por_cif(tenant_id, [request.form.get("cif", "")])
    if empresa:
        slug = periodo_a_slug(periodo_efectivo(tenant_id, empresa["cif_nif"], request.form.get("periodo", "")))
        marcar_antiguo_importado(tenant_id, empresa["cif_nif"], slug)
        registrar_actividad(tenant_id, "Excel anterior marcado como importado", f"{empresa['nombre']} · {slug}")
        flash("Hecho: ese Excel ya no aparece en la lista. El archivo sigue en su carpeta por si lo necesita.")
    return redirect(url_for("panel.panel"))


# ---------------------------------------------------------------------------
# Corregir y añadir al Excel
# ---------------------------------------------------------------------------

CSS_CORREGIR = """
<style>
  .volver { display: inline-block; margin-bottom: 18px; text-decoration: none; color: var(--tinta-2); }
  .volver:hover { color: var(--marca); }
  .motivo { margin: 18px 0 0; }
  .formulario { margin-top: 24px; background: var(--superficie); border: 1px solid var(--linea); border-radius: 10px; padding: 8px 28px 28px; }
  .fila { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 0 18px; }
  .desglose { width: 100%; min-width: 0; border-collapse: separate; border-spacing: 0 6px; margin-top: 4px; }
  .desglose th { padding: 4px 6px 2px; border: 0; }
  .desglose td { padding: 0 6px 0 0; border: 0; }
  .desglose input { padding: 8px 10px; }
  .desglose-envoltorio { overflow-x: auto; }
  .desglose-envoltorio .desglose { min-width: 560px; }
  .pie-formulario { display: flex; gap: 12px; align-items: center; margin-top: 22px; flex-wrap: wrap; }
  .otra-via { margin-top: 44px; padding-top: 18px; border-top: 1px solid var(--linea); display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }
  .otra-via p { margin: 0; flex: 1 1 260px; }
  .trabajando { position: fixed; inset: 0; z-index: 50; display: none; align-items: center; justify-content: center; flex-direction: column; gap: 16px;
    background: rgba(255,255,255,.92); text-align: center; padding: 24px; }
  .trabajando.activo { display: flex; }
  .trabajando .rueda { width: 44px; height: 44px; border-radius: 50%; border: 4px solid var(--linea); border-top-color: var(--marca); animation: gira 0.9s linear infinite; }
  .trabajando strong { font-size: 20px; }
  @keyframes gira { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) { .trabajando .rueda { animation: none; } }
</style>
"""

PLANTILLA_CORREGIR = pagina("Corregir factura", """
<main class="pagina estrecha" style="max-width:860px;">
  <a class="volver" href="{{ url_for('panel.panel') }}">&larr; Volver al panel</a>
  <h1 style="font-size:36px;">Corregir factura de {{ empresa }}</h1>
  <p class="alerta motivo">Motivo de la revisión: <strong>{{ motivo }}</strong></p>
  {% if error %}<p class="alerta error" role="alert">Sigue sin poder añadirse: <strong>{{ error }}</strong>. Revise los importes.</p>{% endif %}
  <form class="formulario" method="post">
    <div class="fila">
      <div><label for="fecha">Fecha (dd/mm/aaaa)</label><input id="fecha" name="fecha" value="{{ v.fecha }}" required></div>
      <div><label for="numero">Nº de factura</label><input id="numero" name="numero" value="{{ v.numero }}" required></div>
      <div><label for="total">Total factura (€)</label><input id="total" name="total" value="{{ v.total }}" required inputmode="decimal"></div>
    </div>
    <div class="fila">
      <div><label for="emisor_nombre">Proveedor</label><input id="emisor_nombre" name="emisor_nombre" value="{{ v.emisor_nombre }}"></div>
      <div><label for="emisor_cif">CIF del proveedor</label><input id="emisor_cif" name="emisor_cif" value="{{ v.emisor_cif }}"></div>
    </div>
    <label>Desglose por tipo de IVA <small>(deje en blanco las filas que no use)</small></label>
    <div class="desglose-envoltorio"><table class="desglose">
      <tr><th>Base</th><th>% IVA</th><th>Cuota IVA</th><th>Cuota recargo</th><th>Cuota retención</th></tr>
      {% for d in v.desgloses %}
      <tr>
        <td><input name="base{{ loop.index0 }}" value="{{ d.base }}" inputmode="decimal" aria-label="Base, fila {{ loop.index }}"></td>
        <td><input name="pct_iva{{ loop.index0 }}" value="{{ d.pct_iva }}" inputmode="decimal" aria-label="Porcentaje de IVA, fila {{ loop.index }}"></td>
        <td><input name="cuota_iva{{ loop.index0 }}" value="{{ d.cuota_iva }}" inputmode="decimal" aria-label="Cuota de IVA, fila {{ loop.index }}"></td>
        <td><input name="cuota_recargo{{ loop.index0 }}" value="{{ d.cuota_recargo }}" inputmode="decimal" aria-label="Cuota de recargo, fila {{ loop.index }}"></td>
        <td><input name="cuota_retencion{{ loop.index0 }}" value="{{ d.cuota_retencion }}" inputmode="decimal" aria-label="Cuota de retención, fila {{ loop.index }}"></td>
      </tr>
      {% endfor %}
    </table></div>
    <div class="pie-formulario">
      <button class="btn principal grande" type="submit" name="accion" value="anadir">Añadir al Excel</button>
      <a class="btn" href="{{ url_for('revision.ver_revision', factura_id=factura_id) }}" target="_blank" rel="noopener">Ver el original</a>
    </div>
    <div class="otra-via">
      <p class="tenue">¿Ya la ha gestionado por otra vía? Puede retirarla de la lista sin añadirla al Excel.</p>
      <button class="btn discreto" type="submit" name="accion" value="gestionada" formnovalidate
        onclick="return confirm('¿Marcar como gestionada? Ya no aparecerá en el panel y no se añadirá al Excel desde aquí.');">Marcar como gestionada</button>
    </div>
  </form>
</main>
<div class="trabajando" id="trabajando" role="alert" aria-live="assertive">
  <div class="rueda" aria-hidden="true"></div>
  <strong id="trabajando-texto">Añadiendo al Excel…</strong>
  <span class="tenue">Puede tardar unos segundos. No cierre ni recargue esta página.</span>
</div>
<script>
(function () {
  var f = document.querySelector("form.formulario"), enviado = false;
  f.addEventListener("submit", function (e) {
    if (enviado) { e.preventDefault(); return; }
    enviado = true;
    var b = e.submitter, h = document.createElement("input");
    h.type = "hidden"; h.name = "accion"; h.value = b ? b.value : "anadir"; f.appendChild(h);
    document.getElementById("trabajando-texto").textContent = (h.value === "gestionada") ? "Guardando…" : "Añadiendo al Excel…";
    document.getElementById("trabajando").classList.add("activo");
    setTimeout(function () { f.querySelectorAll("button").forEach(function (x) { x.disabled = true; }); }, 0);
  });
  window.addEventListener("pageshow", function (ev) {  // al volver atrás con el navegador, se vuelve a poder usar
    if (ev.persisted) { enviado = false; document.getElementById("trabajando").classList.remove("activo"); f.querySelectorAll("button").forEach(function (x) { x.disabled = false; }); }
  });
})();
</script>
""", extra_head=CSS_CORREGIR)


PLANTILLA_CONFIRMACION = pagina("Hecho", """
<main class="pagina estrecha" style="max-width:700px;">
  <div class="mensaje" role="status" style="margin-top:28px; padding:22px 24px;">
    <h1 style="font-size:30px; margin:0 0 8px;">&#10003; {{ titulo }}</h1>
    <p style="margin:0;">{{ detalle }}</p>
  </div>
  <div class="pie-formulario" style="margin-top:24px;">
    <a class="btn principal grande" href="{{ url_for('panel.panel') }}">Volver al panel</a>
    <a class="btn" href="{{ url_for('revision.recordados') }}">Proveedores recordados</a>
    {% if otra %}<a class="btn" href="{{ url_for('revision.corregir', factura_id=otra) }}">Corregir la siguiente en Revisión</a>{% endif %}
  </div>
</main>
""", extra_head=CSS_CORREGIR)


PLANTILLA_ASIGNAR = pagina("Asignar a un cliente", """
<main class="pagina estrecha" style="max-width:700px;">
  <a class="volver" href="{{ url_for('panel.panel') }}">&larr; Volver al panel</a>
  <h1 style="font-size:36px;">¿De qué cliente es este documento?</h1>
  <p class="alerta motivo">Por qué está sin identificar: <strong>{{ motivo }}</strong></p>
  {% if error %}<p class="alerta error" role="alert">{{ error }}</p>{% endif %}
  <form class="formulario" method="post">
    <label for="cif_empresa">Cliente al que pertenece</label>
    <select id="cif_empresa" name="cif_empresa" required>
      {% if empresas|length != 1 %}<option value="">Elija un cliente…</option>{% endif %}
      {% for e in empresas %}<option value="{{ e.cif_nif }}" {% if empresas|length == 1 %}selected{% endif %}>{{ e.nombre }} ({{ e.cif_nif }})</option>{% endfor %}
    </select>
    <p class="tenue" style="margin-top:10px;">El agente volverá a leer el documento con ese cliente como comprador. Si todo cuadra, lo anota en el Excel; si algo
    es dudoso, lo deja en la Revisión de ese cliente para que lo corrija.</p>
    <div class="pie-formulario">
      <button class="btn principal grande" type="submit">Asignar y añadir</button>
      <a class="btn" href="{{ url_for('revision.ver_sin_identificar', documento_id=documento_id) }}" target="_blank" rel="noopener">Ver el documento</a>
    </div>
  </form>
</main>
<div class="trabajando" id="trabajando" role="alert" aria-live="assertive">
  <div class="rueda" aria-hidden="true"></div>
  <strong>Leyendo y añadiendo…</strong>
  <span class="tenue">Puede tardar unos segundos. No cierre ni recargue esta página.</span>
</div>
<script>
(function () {
  var f = document.querySelector("form.formulario"), enviado = false;
  f.addEventListener("submit", function (e) {
    if (enviado) { e.preventDefault(); return; }
    enviado = true; document.getElementById("trabajando").classList.add("activo");
    setTimeout(function () { f.querySelectorAll("button").forEach(function (x) { x.disabled = true; }); }, 0);
  });
  window.addEventListener("pageshow", function (ev) {
    if (ev.persisted) { enviado = false; document.getElementById("trabajando").classList.remove("activo"); f.querySelectorAll("button").forEach(function (x) { x.disabled = false; }); }
  });
})();
</script>
""", extra_head=CSS_CORREGIR)


def _confirmacion(tenant_id, titulo, detalle, excluir=None):
    try:
        from basededatos import obtener_otra_revision
        otra = obtener_otra_revision(tenant_id, excluir)
    except Exception:
        otra = None
    return render_template_string(PLANTILLA_CONFIRMACION, titulo=titulo, detalle=detalle, otra=otra,
                                  gestoria_nombre=obtener_estado_conexiones(tenant_id)["nombre"])


def _valores_formulario(factura):
    def f(x):
        return "" if x is None else x
    desgloses = [
        {"base": f(d.get("base")), "pct_iva": f(d.get("pct_iva")), "cuota_iva": f(d.get("cuota_iva")),
         "cuota_recargo": f(d.get("cuota_recargo")), "cuota_retencion": f(d.get("cuota_retencion"))}
        for d in (factura.get("desgloses") or [])[:FILAS_DESGLOSE]
    ]
    while len(desgloses) < FILAS_DESGLOSE:
        desgloses.append({"base": "", "pct_iva": "", "cuota_iva": "", "cuota_recargo": "", "cuota_retencion": ""})
    emisor = factura.get("emisor") or {}
    return {
        "fecha": f(factura.get("fecha_factura")), "numero": f(factura.get("num_factura")),
        "total": f(factura.get("total_factura")), "emisor_nombre": f(emisor.get("nombre")),
        "emisor_cif": f(emisor.get("cif_nif")), "desgloses": desgloses,
    }


def _factura_desde_formulario(original, form):
    """Mezcla lo escrito en el formulario con la lectura original (domicilio, destinatario...)."""
    desgloses = []
    previos = original.get("desgloses") or []
    for i in range(FILAS_DESGLOSE):
        base = _numero(form.get(f"base{i}"))
        if base is None:
            continue
        previo = previos[i] if i < len(previos) else {}
        desgloses.append({
            "base": base, "pct_iva": _numero(form.get(f"pct_iva{i}")) or 0,
            "cuota_iva": _numero(form.get(f"cuota_iva{i}")) or 0,
            "pct_recargo": previo.get("pct_recargo"), "cuota_recargo": _numero(form.get(f"cuota_recargo{i}")),
            "pct_retencion": previo.get("pct_retencion"), "cuota_retencion": _numero(form.get(f"cuota_retencion{i}")),
        })
    if not desgloses:
        raise ValueError("Hace falta al menos una fila de desglose.")
    cif, error_cif = comprobar_cif(form.get("emisor_cif", ""))
    if error_cif and form.get("emisor_cif", "").strip():
        raise ValueError(error_cif)     # escrito pero mal; en blanco se admite (hay proveedores que no lo ponen)
    emisor = {**(original.get("emisor") or {}), "nombre": form.get("emisor_nombre", "").strip(), "cif_nif": cif}
    return {**original, "fecha_factura": form.get("fecha", "").strip(), "num_factura": form.get("numero", "").strip(),
            "total_factura": _numero(form.get("total")), "emisor": emisor, "desgloses": desgloses}


PLANTILLA_RECORDADOS = pagina("Proveedores recordados", """
<main class="pagina" style="max-width:820px;">
  <h1 style="font-size:34px;">Proveedores recordados</h1>
  <p class="tenue" style="margin-top:10px;">Cuando usted corrige a mano el CIF de un proveedor, el agente lo recuerda. Si una factura posterior de ese mismo
  proveedor llega con el CIF ilegible o incompleto, lo completa con el que usted confirmó. Nunca cambia un CIF que haya leído bien.
  Aquí puede ver lo que recuerda y borrarlo.</p>
  {% with m = get_flashed_messages() %}{% if m %}<p class="mensaje" role="status" style="margin-top:16px;">{{ m[0] }}</p>{% endif %}{% endwith %}
  {% if filas %}
  <div class="tabla" style="margin-top:22px;"><table class="apilable">
    <tr><th>Proveedor</th><th>CIF recordado</th><th class="num">Veces usado</th><th></th></tr>
    {% for f in filas %}
    <tr>
      <td data-label="Proveedor">{{ f.nombre }}</td><td data-label="CIF recordado">{{ f.cif_nif }}</td><td data-label="Veces usado" class="num">{{ f.veces }}</td>
      <td><form method="post" action="{{ url_for('revision.olvidar', aprendido_id=f.id) }}"><button class="btn" type="submit">Olvidar</button></form></td>
    </tr>
    {% endfor %}
  </table></div>
  {% else %}
  <div class="vacio" style="margin-top:22px;"><strong>Todavía no recuerda ningún proveedor.</strong>Aparecerán aquí cuando corrija el CIF de una factura en Revisión.</div>
  {% endif %}
  <p style="margin-top:22px;"><a class="btn" href="{{ url_for('panel.panel') }}">Volver al panel</a></p>
</main>
""")


@bp_revision.route("/proveedores-recordados")
@login_requerido
def recordados():
    tenant_id = session["tenant_id"]
    return render_template_string(PLANTILLA_RECORDADOS, filas=listar_proveedores_aprendidos(tenant_id),
                                  gestoria_nombre=obtener_estado_conexiones(tenant_id)["nombre"])


@bp_revision.route("/proveedores-recordados/<aprendido_id>/olvidar", methods=["POST"])
@login_requerido
def olvidar(aprendido_id):
    flash("Hecho: el agente ya no recuerda ese proveedor." if olvidar_proveedor_aprendido(session["tenant_id"], aprendido_id)
          else "Ese proveedor ya no estaba en la lista.")
    return redirect(url_for("revision.recordados"))


@bp_revision.route("/revision/<factura_id>/corregir", methods=["GET", "POST"])
@login_requerido
def corregir(factura_id):
    tenant_id = session["tenant_id"]
    r = obtener_revision(tenant_id, factura_id)
    if not r or r["destino"] != "REVISION" or not r["datos"] or not r["datos"].get("factura"):
        flash("Esta factura no se puede corregir desde aquí.")
        return redirect(url_for("panel.panel"))
    original = r["datos"]["factura"]
    error, valores = None, _valores_formulario(original)

    if request.method == "POST" and request.form.get("accion") == "gestionada":
        if marcar_revisada(tenant_id, factura_id):
            registrar_actividad(tenant_id, "Factura marcada como gestionada", f"Factura {factura_id[:8]}")
            return _confirmacion(tenant_id, "Marcada como gestionada",
                                 "Ya no aparece en la lista de Revisión. No se ha añadido nada al Excel.", factura_id)
        flash("Esta factura ya no estaba pendiente.")
        return redirect(url_for("panel.panel"))

    if request.method == "POST":
        try:
            nueva = _factura_desde_formulario(original, request.form)
            valores = _valores_formulario(nueva)
            storage = _storage(tenant_id)
            if not storage:
                raise RuntimeError("No hay almacenamiento conectado")
            res = reprocesar_revision(storage, tenant_id, factura_id, nueva)
            resumen = f"Factura {nueva.get('num_factura') or ''} de {(nueva.get('emisor') or {}).get('nombre') or 'su proveedor'}, total {nueva.get('total_factura')} €."
            if res["accion"] in ("procesada", "duplicado_exacto"):
                registrar_actividad(tenant_id, "Factura corregida y añadida", resumen)
            if res["accion"] == "procesada":
                return _confirmacion(tenant_id, "Factura añadida al Excel",
                                     f"{resumen} Se ha anotado en el Excel de {r['empresa']['nombre']}"
                                     + (f" ({res['excel']})." if res.get("excel") else "."), factura_id)
            if res["accion"] == "duplicado_exacto":
                return _confirmacion(tenant_id, "Esa factura ya estaba en el Excel",
                                     f"{resumen} Ya estaba anotada, así que no se ha duplicado y se ha quitado de la lista.", factura_id)
            error = res.get("motivo") or "no se pudo añadir"
        except ValueError as e:
            error = str(e) or "revise que los números estén bien escritos"
        except Exception:
            log.exception("Fallo corrigiendo la factura %s", factura_id)
            error = "ha habido un problema al guardar en su almacenamiento; inténtelo de nuevo"

    return render_template_string(PLANTILLA_CORREGIR, factura_id=factura_id, empresa=r["empresa"]["nombre"],
                                  motivo=r["motivo"] or "-", v=valores, error=error,
                                  gestoria_nombre=obtener_estado_conexiones(tenant_id)["nombre"])
