# -*- coding: utf-8 -*-
"""
«Subir facturas»: la gestoría arrastra PDF, fotos o ZIP en el panel y el agente los lee como si hubieran llegado por correo.

Los archivos se guardan en «Agente Facturas / Entrada» de su OneDrive o Google Drive (una carpeta que crea el propio agente,
así que con Google Drive también la puede ver) y los recoge el mismo proceso que ya vigila esa carpeta (sondeo_entrada).
"""

import json
import logging
import os
import re
import secrets
from datetime import datetime, timezone

from basededatos import registrar_actividad
from flask import Blueprint, jsonify, render_template_string, request, session

from autenticacion_google import ErrorAutorizacionGoogle
from autenticacion_onedrive import ErrorAutorizacionMicrosoft
from basededatos import crear_subida, listar_subidas, pedir_cancelar_subida, obtener_estado_conexiones, tenant_tiene_acceso
from estilo_web import pagina
from formatos import EXTENSIONES, tipo_real
from panel_web import login_requerido

log = logging.getLogger("subida_web")
bp_subida = Blueprint("subida", __name__)

MAX_BYTES = 25 * 1024 * 1024
PROVEEDORES = {"onedrive", "gdrive"}

CSS_SUBIDA = """
<style>
  .zona { margin-top: 24px; border: 2px dashed var(--linea-fuerte); border-radius: 12px; background: var(--superficie);
          padding: 40px 24px; text-align: center; transition: border-color .15s, background .15s; }
  .solo-tactil { display: none; }
  @media (hover: none) and (pointer: coarse) { .solo-tactil { display: inline-flex; } p.solo-tactil, strong.solo-tactil { display: block; } .solo-raton { display: none !important; } }
  .oculto { position: absolute; width: 1px; height: 1px; opacity: 0; overflow: hidden; }
  .zona.encima { border-color: var(--marca); background: var(--marca-clara); outline: none; }
  .zona strong { display: block; font-size: 20px; margin-bottom: 6px; }
  .zona p { margin: 0; color: var(--tinta-2); }
  .lista { list-style: none; margin: 22px 0 0; padding: 0; display: grid; gap: 8px; }
  .lista li { display: flex; gap: 12px; align-items: center; justify-content: space-between; background: var(--superficie);
              border: 1px solid var(--linea); border-radius: 8px; padding: 10px 14px; }
  .lista .nombre { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .lista .estado { flex: none; font-size: 14px; color: var(--tinta-3); }
  .lista .ok .estado { color: var(--ok); font-weight: 500; }
  .lista .mal .estado { color: var(--error); font-weight: 500; text-align: right; }
  .lista li { flex-wrap: wrap; }
  .lista .estado { max-width: 100%; text-align: right; }
  .progreso { flex-basis: 100%; height: 6px; border-radius: 3px; background: var(--linea); overflow: hidden; }
  .progreso > i { display: block; height: 100%; width: 0; background: var(--marca); transition: width .4s; }
  .lista .ok .progreso > i { background: var(--ok); }
  .lista .aviso .progreso > i { background: #d9a400; }
  .lista .mal .progreso > i { background: var(--error); }
  .lista .aviso .estado { color: #8a6500; font-weight: 500; }
  .lista li { padding: 14px 18px; border-radius: 12px; row-gap: 12px; box-shadow: 0 1px 2px rgba(20,40,50,.04); }
  .lista .nombre { font-weight: 500; }
  .lista .estado { display: inline-flex; align-items: center; gap: 8px; margin-left: auto; padding: 4px 12px; border-radius: 999px; background: var(--marca-clara); color: var(--marca); font-weight: 500; }
  .lista .estado::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: currentColor; flex: none; }
  .lista .curso .estado::before { animation: latido 1.2s ease-in-out infinite; }
  .lista .ok .estado { background: #E4F2EA; }
  .lista .aviso .estado { background: #FBF1D6; }
  .lista .mal .estado { background: #F8E6E5; }
  .progreso { height: 8px; border-radius: 999px; }
  .progreso > i { border-radius: 999px; }
  .lista .curso .progreso > i { background-image: linear-gradient(45deg, rgba(255,255,255,.22) 25%, transparent 25%, transparent 50%, rgba(255,255,255,.22) 50%, rgba(255,255,255,.22) 75%, transparent 75%); background-size: 18px 18px; animation: rayas 1s linear infinite; }
  .lista .quitar { text-decoration: none; border: 1px solid var(--linea-fuerte); border-radius: 999px; padding: 4px 14px; color: var(--tinta-2); }
  .lista .quitar:hover { border-color: var(--marca); color: var(--marca); background: var(--marca-clara); }
  @keyframes latido { 0%, 100% { opacity: 1; } 50% { opacity: .25; } }
  @keyframes rayas { from { background-position: 0 0; } to { background-position: 18px 0; } }
  @media (prefers-reduced-motion: reduce) { .lista .curso .estado::before, .lista .curso .progreso > i { animation: none; } }
  .lista .quitar { flex: none; background: none; border: 0; color: var(--tinta-3); text-decoration: underline; cursor: pointer; font: inherit; font-size: 14px; padding: 0 4px; }
  .lista .quitar:hover { color: var(--marca); }
  .lista .detalle { flex-basis: 100%; font-size: 14px; color: var(--tinta-2); margin: 0; }
</style>
"""

PLANTILLA_SUBIR = pagina("Subir facturas", """
<main class="pagina estrecha" style="max-width:760px;">
  <h1 style="font-size:38px;">Subir facturas</h1>
  <p class="tenue" style="margin-top:6px;">Arrastre aquí facturas, tickets o fotos de facturas. El agente las lee y las archiva igual que las del correo. Abajo verá cómo va cada archivo.</p>

  {% if not conectado %}
    <p class="alerta" role="alert" style="margin-top:20px;">Antes de subir facturas hace falta conectar su almacenamiento (OneDrive o Google Drive).
      <a class="btn" href="{{ url_for('alta.conexiones') }}">Ir a Conexiones</a></p>
  {% elif not acceso %}
    <p class="alerta error" role="alert" style="margin-top:20px;">Su prueba gratuita ha terminado. Suscríbase en
      <a href="{{ url_for('alta.conexiones') }}">Conexiones y suscripción</a> para seguir subiendo facturas.</p>
  {% else %}
  <form id="formulario" method="post" onsubmit="return false;">
    <div class="zona" id="zona">
      <strong class="solo-raton">Arrastre los archivos aquí</strong><strong class="solo-tactil">Suba sus facturas desde el móvil</strong>
      <p class="solo-raton">PDF, fotos (JPG, PNG, HEIC...), ZIP o factura electrónica (XML). Hasta 25 MB cada uno. También puede arrastrar una carpeta entera.</p>
      <div style="margin-top:18px; display:flex; gap:10px; justify-content:center; flex-wrap:wrap;">
        <button type="button" id="abrir-camara" class="btn principal grande solo-tactil">📷 Hacer fotos de facturas</button>
        <label class="btn principal grande solo-raton" for="archivos">Elegir archivos</label>
        <label class="btn grande solo-tactil" for="archivos">Elegir de la galería o archivos</label>
        <label class="btn grande solo-raton" for="carpeta">Subir una carpeta entera</label>
      </div>
      <p class="tenue solo-tactil" style="margin:14px 0 0;font-size:14px;">Para una buena lectura: con buena luz, la factura entera y plana, sin sombras ni dedos. Una foto por factura: pulse el disparador tantas veces como facturas tenga.</p>
    </div>
    <input id="archivos" class="oculto" type="file" multiple accept="{{ aceptar }}">
    <input id="camara" class="oculto" type="file" accept="image/*" capture="environment">
    <input id="carpeta" class="oculto" type="file" webkitdirectory multiple>
  </form>
  <div id="capa-camara" hidden style="position:fixed;inset:0;z-index:50;background:#000;display:none;flex-direction:column;">
    <video id="video-camara" playsinline muted autoplay style="flex:1;min-height:0;width:100%;object-fit:cover;"></video>
    <div style="display:flex;align-items:center;justify-content:space-between;padding:14px 20px calc(14px + env(safe-area-inset-bottom));background:#000;color:#fff;gap:12px;">
      <span id="contador-camara" style="min-width:90px;font-size:15px;">0 fotos</span>
      <button type="button" id="disparador" aria-label="Hacer foto" style="width:68px;height:68px;border-radius:50%;border:4px solid #fff;background:#ffffff33;"></button>
      <button type="button" id="cerrar-camara" class="btn" style="min-width:90px;">Listo</button>
    </div>
  </div>
  <ul class="lista" id="lista" aria-live="polite"></ul>
  <p class="tenue" id="resumen" style="margin-top:16px;"></p>
  <p style="margin-top:8px;"><button type="button" id="limpiar" class="btn discreto" hidden>Quitar de la lista las terminadas</button></p>
  <script>
  (function () {
    var zona = document.getElementById('zona'), entrada = document.getElementById('archivos');
    var lista = document.getElementById('lista'), resumen = document.getElementById('resumen');
    var token = (document.querySelector('input[name=csrf_token]') || {}).value || '';
    var MAX = 25 * 1024 * 1024, cola = [], locales = [], remotos = [], activos = 0, PARALELO = 5, omitidos = 0, temporizador = null;
    var VALIDAS = '{{ aceptar }}'.split(',');
    function valida(nombre) { var i = nombre.lastIndexOf('.'); return i > 0 && VALIDAS.indexOf(nombre.slice(i).toLowerCase()) >= 0; }
    ['dragenter', 'dragover'].forEach(function (n) { zona.addEventListener(n, function (e) { e.preventDefault(); zona.classList.add('encima'); }); });
    ['dragleave', 'drop'].forEach(function (n) { zona.addEventListener(n, function (e) { e.preventDefault(); zona.classList.remove('encima'); }); });
    var carpeta = document.getElementById('carpeta');
    zona.addEventListener('drop', function (e) {
      var items = e.dataTransfer.items;
      if (items && items.length && items[0].webkitGetAsEntry) {
        var entradas = [];
        for (var i = 0; i < items.length; i++) { var en = items[i].webkitGetAsEntry(); if (en) { entradas.push(en); } }
        recoger(entradas);
      } else { anadir(e.dataTransfer.files); }
    });
    entrada.addEventListener('change', function () { anadir(entrada.files); entrada.value = ''; });
    carpeta.addEventListener('change', function () { anadir(carpeta.files); carpeta.value = ''; });
    var camara = document.getElementById('camara');
    var fotos = 0;
    camara.addEventListener('change', function () {
      // La cámara llama «image.jpg» a todas las fotos: se les da un nombre único para que no se pisen.
      var nuevas = [], d = new Date(), p2 = function (n) { return (n < 10 ? '0' : '') + n; };
      var sello = d.getFullYear() + p2(d.getMonth() + 1) + p2(d.getDate()) + '_' + p2(d.getHours()) + p2(d.getMinutes()) + p2(d.getSeconds());
      Array.prototype.forEach.call(camara.files, function (f) {
        var i = f.name.lastIndexOf('.'), ext = i > 0 ? f.name.slice(i).toLowerCase() : '.jpg';
        fotos++;
        try { nuevas.push(new File([f], 'foto_' + sello + '_' + fotos + ext, { type: f.type })); } catch (e) { nuevas.push(f); }
      });
      anadir(nuevas); camara.value = '';
    });
    // Cámara continua: se abre una vez y cada disparo sube una foto en segundo plano.
    var capa = document.getElementById('capa-camara'), video = document.getElementById('video-camara'), flujo = null, hechas = 0;
    function cerrarCamara() {
      if (flujo) { flujo.getTracks().forEach(function (t) { t.stop(); }); flujo = null; }
      capa.style.display = 'none'; capa.hidden = true; video.srcObject = null;
    }
    document.getElementById('abrir-camara').addEventListener('click', function () {
      if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) { camara.click(); return; }
      navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' }, width: { ideal: 2560 }, height: { ideal: 1920 } }, audio: false })
        .then(function (f) {
          flujo = f; video.srcObject = f; hechas = 0; document.getElementById('contador-camara').textContent = '0 fotos';
          capa.hidden = false; capa.style.display = 'flex';
        })
        .catch(function () { camara.click(); });   // sin permiso o sin soporte: cámara normal del móvil
    });
    document.getElementById('cerrar-camara').addEventListener('click', cerrarCamara);
    document.getElementById('disparador').addEventListener('click', function () {
      if (!flujo || !video.videoWidth) { return; }
      var lienzo = document.createElement('canvas'), ancho = video.videoWidth, alto = video.videoHeight, escala = Math.min(1, 2400 / Math.max(ancho, alto));
      lienzo.width = Math.round(ancho * escala); lienzo.height = Math.round(alto * escala);
      lienzo.getContext('2d').drawImage(video, 0, 0, lienzo.width, lienzo.height);
      lienzo.toBlob(function (b) {
        if (!b) { return; }
        var d = new Date(), p2 = function (n) { return (n < 10 ? '0' : '') + n; };
        fotos++; hechas++;
        var nombre = 'foto_' + d.getFullYear() + p2(d.getMonth() + 1) + p2(d.getDate()) + '_' + p2(d.getHours()) + p2(d.getMinutes()) + p2(d.getSeconds()) + '_' + fotos + '.jpg';
        var f; try { f = new File([b], nombre, { type: 'image/jpeg' }); } catch (e) { b.name = nombre; f = b; }
        anadir([f]);
        document.getElementById('contador-camara').textContent = hechas + (hechas === 1 ? ' foto' : ' fotos');
        if (navigator.vibrate) { navigator.vibrate(30); }
      }, 'image/jpeg', 0.88);
    });


    // Arrastrar carpetas: se recorren (con sus subcarpetas) y se suben los archivos que sirven.
    function recoger(entradas) {
      var pendientes = 0, encontrados = [];
      function fin() { if (pendientes === 0) { anadir(encontrados); } }
      function visitar(en) {
        if (en.isFile) {
          pendientes++;
          en.file(function (f) { encontrados.push(f); pendientes--; fin(); }, function () { pendientes--; fin(); });
        } else if (en.isDirectory) {
          pendientes++;
          var lector = en.createReader(), todos = [];
          (function leer() {
            lector.readEntries(function (lote) {
              if (lote.length) { todos = todos.concat(Array.prototype.slice.call(lote)); leer(); }
              else { todos.forEach(visitar); pendientes--; fin(); }
            }, function () { pendientes--; fin(); });
          })();
        }
      }
      entradas.forEach(visitar);
    }

    function anadir(archivos) {
      Array.prototype.forEach.call(archivos, function (f) {
        if (f.name.charAt(0) === '.' || f.name.charAt(0) === '~' || !valida(f.name)) { omitidos++; return; }
        var it = { nombre: f.name, texto: 'En espera', clase: 'curso', pct: 2 };
        locales.unshift(it);
        if (f.size > MAX) { it.texto = 'Pesa más de 25 MB'; it.clase = 'error'; it.pct = 100; return; }
        cola.push({ f: f, it: it });
      });
      pintar();
      for (var k = 0; k < PARALELO; k++) { siguiente(); }
    }
    function siguiente() {
      if (activos >= PARALELO || !cola.length) { return; }
      activos++;
      var t = cola.shift(); t.it.texto = 'Subiendo...'; t.it.pct = 6; pintar();
      var datos = new FormData(); datos.append('archivo', t.f);
      fetch('{{ url_for("subida.subir_archivo") }}', { method: 'POST', body: datos, headers: { 'X-CSRF-Token': token }, credentials: 'same-origin' })
        .then(function (r) { return r.json().catch(function () { return { ok: false, mensaje: 'Error inesperado' }; }); })
        .then(function (j) {
          if (j.ok) { locales.splice(locales.indexOf(t.it), 1); consultar(); }
          else { t.it.texto = j.mensaje || 'No se pudo subir'; t.it.clase = 'error'; t.it.pct = 100; }
        })
        .catch(function () { t.it.texto = 'Sin conexión. Inténtelo de nuevo'; t.it.clase = 'error'; t.it.pct = 100; })
        .then(function () { activos--; pintar(); siguiente(); });
    }

    function fila(it) {
      var li = document.createElement('li'), n = document.createElement('span'), s = document.createElement('span'), b = document.createElement('div');
      li.className = it.clase === 'ok' ? 'ok' : it.clase === 'aviso' ? 'aviso' : it.clase === 'error' ? 'mal' : 'curso';
      n.className = 'nombre'; n.textContent = it.nombre; s.className = 'estado'; s.textContent = it.texto; if (it.clase === 'curso' && it.pct) { s.textContent = it.texto + ' · ' + Math.round(it.pct) + '%'; }
      b.className = 'progreso'; var i = document.createElement('i'); i.style.width = (it.pct || 0) + '%'; b.appendChild(i);
      li.appendChild(n); li.appendChild(s);
      if (it.clase === 'curso' && it.id && it.texto.indexOf('Cancelando') !== 0) {
        var c = document.createElement('button'); c.type = 'button'; c.className = 'quitar'; c.textContent = 'Cancelar'; c.setAttribute('aria-label', 'Cancelar ' + it.nombre);
        c.addEventListener('click', function () { cancelar(it, c); });
        li.appendChild(c);
      }
      if (it.clase !== 'curso') {
        var q = document.createElement('button'); q.type = 'button'; q.className = 'quitar'; q.textContent = 'Quitar'; q.setAttribute('aria-label', 'Quitar ' + it.nombre + ' de la lista');
        q.addEventListener('click', function () { quitar(it); });
        li.appendChild(q);
      }
      li.appendChild(b);
      if (it.detalle) { var d = document.createElement('p'); d.className = 'detalle'; d.textContent = it.detalle; li.appendChild(d); }
      return li;
    }
    function cancelar(it, boton) {
      if (!window.confirm('¿Cancelar «' + it.nombre + '»? Lo que ya se haya anotado en el Excel se queda; el resto no se procesará.')) { return; }
      boton.disabled = true;
      fetch('/subir/' + encodeURIComponent(it.id) + '/cancelar', { method: 'POST', headers: { 'X-CSRF-Token': token }, credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (j) { if (!j.ok) { window.alert(j.mensaje || 'No se ha podido cancelar.'); } consultar(); })
        .catch(function () { boton.disabled = false; window.alert('Sin conexión. Inténtelo de nuevo.'); });
    }
    var ocultas = [];
    try { ocultas = JSON.parse(localStorage.getItem('subidasOcultas') || '[]'); } catch (e) {}
    function guardarOcultas() { try { localStorage.setItem('subidasOcultas', JSON.stringify(ocultas.slice(-300))); } catch (e) {} }
    function quitar(it) {
      if (it.id) { ocultas.push(it.id); guardarOcultas(); }
      else { var i = locales.indexOf(it); if (i >= 0) { locales.splice(i, 1); } }
      pintar();
    }
    function limpiar() {
      remotos.forEach(function (r) { if (r.clase !== 'curso') { ocultas.push(r.id); } });
      guardarOcultas();
      locales = locales.filter(function (l) { return l.clase === 'curso'; });
      pintar();
    }
    document.getElementById('limpiar').addEventListener('click', limpiar);
    function pintar() {
      lista.textContent = '';
      var visibles = remotos.filter(function (r) { return ocultas.indexOf(r.id) < 0; });
      locales.concat(visibles).forEach(function (it) { lista.appendChild(fila(it)); });
      var terminadas = locales.concat(visibles).filter(function (r) { return r.clase !== 'curso'; }).length;
      document.getElementById('limpiar').hidden = terminadas < 2;
      var enCurso = remotos.filter(function (r) { return r.clase === 'curso'; }).length;
      resumen.textContent = (omitidos ? omitidos + ' archivo(s) omitido(s) por no ser PDF, imagen, ZIP o XML. ' : '') +
        (enCurso ? 'El agente está trabajando en ' + enCurso + ' archivo(s); esta página se actualiza sola, no hace falta quedarse.' : '');
    }
    function consultar() {
      clearTimeout(temporizador);
      fetch('{{ url_for("subida.estado") }}', { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (j) {
        remotos = j.subidas || []; pintar();
        var enCurso = remotos.some(function (r) { return r.clase === 'curso'; }) || locales.length;
        temporizador = setTimeout(consultar, enCurso ? 3000 : 30000);
      }).catch(function () { temporizador = setTimeout(consultar, 8000); });
    }
    consultar();
  })();
  </script>
  {% endif %}
</main>
""", activa="subir", extra_head=CSS_SUBIDA)


def _nombre_seguro(nombre):
    base = os.path.basename((nombre or "").replace("\\", "/"))
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", base).strip(" .") or "factura"
    raiz, ext = os.path.splitext(base)
    return f"{secrets.token_hex(3)}_{raiz[:80]}{ext.lower()[:10]}"


@bp_subida.route("/subir")
@login_requerido
def subir():
    tenant_id = session["tenant_id"]
    estado = obtener_estado_conexiones(tenant_id)
    return render_template_string(
        PLANTILLA_SUBIR, gestoria_nombre=estado["nombre"], conectado=estado["almacenamiento"] in PROVEEDORES,
        acceso=tenant_tiene_acceso(tenant_id), aceptar=",".join(sorted(EXTENSIONES)))


@bp_subida.route("/subir/archivo", methods=["POST"])
@login_requerido
def subir_archivo():
    """Recibe UN archivo y lo deja en «Entrada». Responde JSON para que la página muestre el resultado de cada uno."""
    from almacenamiento_tenant import proveedor_almacenamiento, storage_para_tenant
    from sondeo_entrada import asegurar_carpetas
    tenant_id = session["tenant_id"]
    if not tenant_tiene_acceso(tenant_id):
        return jsonify(ok=False, mensaje="Su prueba gratuita ha terminado"), 403
    archivo = request.files.get("archivo")
    if archivo is None or not archivo.filename:
        return jsonify(ok=False, mensaje="No se ha recibido ningún archivo"), 400
    ext = os.path.splitext(archivo.filename)[1].lower()
    if ext not in EXTENSIONES:
        return jsonify(ok=False, mensaje="Formato no admitido (use PDF, imagen, ZIP o XML)"), 400
    contenido = archivo.read(MAX_BYTES + 1)
    if len(contenido) > MAX_BYTES:
        return jsonify(ok=False, mensaje="Pesa más de 25 MB"), 400
    if not contenido or tipo_real(contenido) is None:
        return jsonify(ok=False, mensaje="El archivo está vacío o no se puede leer"), 400
    try:
        proveedor = proveedor_almacenamiento(tenant_id)
        if proveedor not in PROVEEDORES:
            return jsonify(ok=False, mensaje="Conecte primero su almacenamiento"), 400
        storage = storage_para_tenant(tenant_id)
        if storage is None:
            return jsonify(ok=False, mensaje="Conecte primero su almacenamiento"), 400
        carpetas = asegurar_carpetas(storage, tenant_id, proveedor, comprobar=True)
        guardado = _nombre_seguro(archivo.filename)
        storage.subir_archivo(carpetas["entrada"], guardado, contenido)
        crear_subida(tenant_id, os.path.basename(archivo.filename), guardado)
        registrar_actividad(tenant_id, "Archivo subido", os.path.basename(archivo.filename))
    except (ErrorAutorizacionGoogle, ErrorAutorizacionMicrosoft):
        return jsonify(ok=False, mensaje="Vuelva a conectar su almacenamiento en Conexiones"), 409
    except Exception:
        log.exception("No se pudo guardar '%s' de la gestoría %s", archivo.filename, tenant_id)
        return jsonify(ok=False, mensaje="No se pudo guardar. Inténtelo de nuevo"), 500
    return jsonify(ok=True)


def _describir(s):
    """(texto, clase, porcentaje, detalle) de una subida: clase = curso | ok | aviso | error."""
    estado, total, hechos = s["estado"], s["total"] or 0, s["hechos"] or 0
    try:
        resumen = json.loads(s["resumen"]) if s["resumen"] else {}
    except ValueError:
        resumen = {}
    antiguo = (datetime.now(timezone.utc) - s["actualizado_en"]).total_seconds() > 8 * 60 if s["actualizado_en"] else False
    if estado == "terminado":
        buenas = resumen.get("procesada", 0)
        partes = []
        if buenas:
            partes.append(f"{buenas} factura(s) anotada(s) en el Excel")
        if resumen.get("ticket"):
            partes.append(f"{resumen['ticket']} ticket(s) archivado(s)")
        dudosas = resumen.get("revision", 0)
        sin_id = resumen.get("sin_identificar", 0)
        if dudosas:
            partes.append(f"{dudosas} en Revisión")
        if sin_id:
            partes.append(f"{sin_id} sin identificar")
        if resumen.get("duplicado_exacto"):
            partes.append(f"{resumen['duplicado_exacto']} duplicada(s), no se vuelven a anotar")
        if resumen.get("ya_visto"):
            partes.append(f"{resumen['ya_visto']} ya leída(s) antes")
        if resumen.get("ignorado"):
            partes.append(f"{resumen['ignorado']} página(s) que no eran facturas")
        if resumen.get("error") or resumen.get("en_espera"):
            partes.append(f"{resumen.get('error', 0) + resumen.get('en_espera', 0)} con fallo")
        if not partes:
            partes.append("Terminado")
        huecos = resumen.get("_huecos") or []
        necesita = dudosas or sin_id or resumen.get("error") or resumen.get("en_espera") or huecos
        detalle = "Mírelas en el panel: lo que está en Revisión o Sin identificar necesita su decisión." if (dudosas or sin_id) else None
        if buenas:    # hoja de cuadre del lote: cuántas coinciden con el texto del propio PDF y cuánto suman
            conf = resumen.get("_confirmadas", 0)
            suma = f"{resumen.get('_suma', 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            cuadre = (f"Cuadre: {conf} de las {buenas} anotadas coinciden con el texto del propio PDF (total, número y NIF); "
                      f"las otras {buenas - conf} son fotos, escaneos o no coinciden del todo, y conviene comprobarlas. Suma de los totales anotados: {suma} €.")
            detalle = f"{detalle} {cuadre}" if detalle else cuadre
        if huecos:
            aviso = ("Faltan estos números en la numeración de facturas emitidas: " + ", ".join(huecos[:12])
                     + (f" y {len(huecos) - 12} más" if len(huecos) > 12 else "")
                     + ". Pueden ser facturas anuladas o que no se hayan leído: compruébelo.")
            detalle = f"{detalle} {aviso}" if detalle else aviso
        return "Terminado: " + ", ".join(partes), ("aviso" if necesita else "ok"), 100, detalle
    if estado == "cancelando":
        return "Cancelando… se para al terminar la factura que está en marcha.", "curso", 50, None
    if estado == "cancelado":
        hechas = resumen.get("procesada", 0) + resumen.get("ticket", 0) + resumen.get("revision", 0) + resumen.get("sin_identificar", 0)
        if resumen.get("antes_de_empezar"):
            return "Cancelado antes de empezar. No se ha anotado nada.", "aviso", 100, "El archivo está en Entrada / No procesables."
        return (f"Cancelado: {hechas} ya anotada(s) y {resumen.get('cancelada', 0)} sin procesar.", "aviso", 100,
                "Lo ya anotado se queda en el Excel. Si vuelve a subir el PDF, las ya leídas se saltan (durante 2 días) y se procesan solo las que faltan.")
    if estado == "problema":
        return resumen.get("mensaje") or "No se ha podido procesar este archivo.", "error", 100, None
    if estado == "esperando":
        return "El servicio de lectura no está disponible ahora. Su archivo espera y se leerá solo.", "curso", 15, None
    if estado == "reintentando":
        return "Ha habido un fallo y se está reintentando.", "curso", 30, None
    lento = "Tarda más de lo normal; si sigue así, avísenos." if antiguo else None
    if estado == "leyendo":
        pct = 15 + (int(45 * hechos / total) if total else 10)
        return (f"Leyendo las facturas ({hechos} de {total})" if total > 1 else "Leyendo la factura…"), "curso", pct, lento
    if estado == "guardando":
        pct = 60 + (int(38 * hechos / total) if total else 20)
        return (f"Anotando en el Excel ({hechos} de {total})" if total > 1 else "Anotando en el Excel…"), "curso", pct, lento
    return "Recibido. Esperando su turno (menos de un minuto)", "curso", 12, lento


@bp_subida.route("/subir/estado")
@login_requerido
def estado():
    """Cómo va cada archivo subido hace poco (lo pide la página cada pocos segundos)."""
    salida = []
    for s in listar_subidas(session["tenant_id"]):
        texto, clase, pct, detalle = _describir(s)
        hace = (datetime.now(timezone.utc) - s["actualizado_en"]).total_seconds() if s["actualizado_en"] else 0
        if clase == "ok" and hace > 10 * 60:
            continue   # lo que salió bien se retira solo a los 10 minutos; lo que tiene problema o necesita decisión se queda hasta que se quite
        salida.append({"id": s["id"], "nombre": s["nombre"], "texto": texto, "clase": clase, "pct": pct, "detalle": detalle})
    return jsonify(subidas=salida)


@bp_subida.route("/subir/<subida_id>/cancelar", methods=["POST"])
@login_requerido
def cancelar(subida_id):
    """Pide parar un archivo en marcha. Se para entre una factura y la siguiente; lo ya anotado se queda."""
    ok = pedir_cancelar_subida(session["tenant_id"], subida_id)
    return jsonify(ok=ok, mensaje=None if ok else "Ya no se puede cancelar: el archivo ha terminado o ya se está cancelando.")
