# -*- coding: utf-8 -*-
"""
Panel web para que cada gestoría vea el estado de sus facturas.
Login simple (email + contraseña, una cuenta por gestoría), sin chat ni IA
de por medio -- solo números y una tabla de lo pendiente.
"""

import os
from functools import wraps

import logging
from flask import Blueprint, request, redirect, session, render_template_string, url_for, get_flashed_messages

from basededatos import (login_bloqueado, registrar_fallo_login, limpiar_fallos_login,
                         verificar_login, obtener_descartadas, obtener_resumen_panel, obtener_estado_conexiones, obtener_avisos, marcar_avisos_vistos, TIPOS_AVISO_INFORMATIVO)
from estilo_web import acceso, eur, pagina

log = logging.getLogger("panel_web")
bp_panel = Blueprint("panel", __name__)
bp_panel.add_app_template_filter(eur, "eur")


def login_requerido(vista):
    @wraps(vista)
    def envoltorio(*args, **kwargs):
        if "tenant_id" not in session:
            return redirect(url_for("panel.login"))
        return vista(*args, **kwargs)
    return envoltorio


PLANTILLA_LOGIN = acceso("Entrar", """
  <h2>Entrar</h2>
  <p class="tenue">Acceda al panel de su gestoría.</p>
  <form method="post">
    <label for="email">Email</label>
    <input id="email" type="email" name="email" autocomplete="email" required autofocus>
    <label for="password">Contraseña</label>
    <input id="password" type="password" name="password" autocomplete="current-password" required>
    {% if error %}<p class="error-texto" role="alert">{{ error }}</p>{% endif %}
    <button class="btn principal grande" type="submit">Entrar</button>
  </form>
  <p class="pie">¿Aún no tiene cuenta? <a href="{{ url_for('alta.registro') }}">Pruébelo 14 días gratis</a></p>
""")

CSS_PANEL = """
<style>
  /* Tabla de clientes: filas centradas y botones del Excel en una sola línea, todos del mismo tamaño */
  .tabla-clientes td { vertical-align: middle; }
  .tabla-clientes th, .tabla-clientes td { padding-left: 10px; padding-right: 10px; }
  .tabla-clientes th:first-child, .tabla-clientes td:first-child { padding-left: 18px; min-width: 170px; }
  .tabla-clientes .acciones .btn { padding: 6px 11px; font-size: 13.5px; }
  .tabla-clientes .acciones { flex-wrap: nowrap; }
  .tabla-clientes .acciones .btn { white-space: nowrap; }
  @media (max-width: 720px) { .tabla-clientes .acciones { flex-wrap: wrap; } }
  /* Plazo del modelo 303: lo primero que se ve */
  .cierre { display: grid; grid-template-columns: minmax(0, 1fr) 340px; gap: 40px; align-items: end; padding: 8px 0 8px; }
  .cierre h1 { font-size: clamp(32px, 4.4vw, 50px); line-height: 1.08; }
  .cierre .sub { color: var(--tinta-2); font-size: 17px; margin: 12px 0 0; }
  .progreso .texto { display: flex; justify-content: space-between; gap: 12px; font-size: 14px; color: var(--tinta-2); margin-bottom: 8px; }
  .progreso .texto strong { color: var(--tinta); font-weight: 600; }
  .pista { height: 6px; border-radius: 3px; background: var(--linea); overflow: hidden; }
  .pista > span { display: block; height: 100%; width: var(--w); background: var(--marca); border-radius: 3px; animation: llenar .9s cubic-bezier(.2,.7,.2,1) both; }
  .cierre.urgente .pista > span { background: var(--aviso); }
  .cierre.critico .pista > span { background: var(--error); }
  @keyframes llenar { from { width: 0; } }
  @media (prefers-reduced-motion: reduce) { .pista > span { animation: none; } }

  /* Cifras */
  .sin-envios { margin: 22px 0 0; color: var(--tinta-2); max-width: 80ch; }
  .sin-envios strong { color: var(--tinta); font-weight: 600; }
  .cifras { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 1px; margin-top: 36px; background: var(--linea);
            border: 1px solid var(--linea); border-radius: 10px; overflow: hidden; }
  .cifra { background: var(--superficie); padding: 20px 22px 18px; }
  .cifra .valor { font: 500 36px/1.05 var(--serif); letter-spacing: -.02em; font-variant-numeric: lining-nums; }
  .cifra .valor small { font-size: 18px; color: var(--tinta-3); margin-left: 3px; }
  .cifra .nombre { margin-top: 8px; color: var(--tinta-2); font-size: 14px; }
  .cifra .detalle { color: var(--tinta-3); font-size: 12.5px; margin-top: 2px; }
  .cifra.destacada .valor { color: var(--marca); }

  .vacio { background: var(--superficie); border: 1px dashed var(--linea-fuerte); border-radius: 10px; padding: 28px; color: var(--tinta-2); }
  .vacio strong { display: block; font: 500 20px/1.3 var(--serif); color: var(--tinta); margin-bottom: 4px; }

  @media (max-width: 960px) {
    .cierre { grid-template-columns: 1fr; gap: 22px; }
    .cifras { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cifra:last-child { grid-column: 1 / -1; }
  }
</style>
"""

PLANTILLA_PANEL = pagina("Panel", """
<main class="pagina">
  {% for m in mensajes %}<p class="mensaje" role="status">{{ m }}</p>{% endfor %}

  {% if avisos_info %}
  <div class="alerta info">
    <p>{% if avisos_info|length == 1 %}Empresa nueva detectada: <strong>{{ avisos_info[0].mensaje }}</strong>. Se ha creado su carpeta;
      revise su primera factura por si el nombre o el CIF no son los esperados.
      {% else %}{{ avisos_info|length }} empresas nuevas detectadas: <strong>{{ avisos_info|map(attribute='mensaje')|join(', ') }}</strong>.
      Se han creado sus carpetas; revise la primera factura de cada una por si el nombre o el CIF no son los esperados.{% endif %}</p>
    <form method="post" action="{{ url_for('panel.avisos_vistos', grupo='info') }}"><button class="btn" type="submit">Entendido</button></form>
  </div>
  {% endif %}
  {% if avisos %}
  <div class="alerta error">
    {% for a in avisos %}<p>{{ a.mensaje }} <small>({{ a.creado_en.strftime("%d/%m/%Y %H:%M") }})</small></p>{% endfor %}
    <form method="post" action="{{ url_for('panel.avisos_vistos', grupo='alertas') }}"><button class="btn" type="submit">Entendido</button></form>
  </div>
  {% endif %}
  {% if aviso %}
  <div class="alerta"><p>{{ aviso }}</p><a class="btn" href="{{ url_for('alta.conexiones') }}">Resolver en Conexiones</a></div>
  {% endif %}

  {% if plazo %}
  {% set pendientes = plazo.con_revision %}
  <section class="cierre {% if plazo.dias <= 3 %}critico{% elif plazo.dias <= 7 %}urgente{% endif %}">
    <div>
      <h1>{% if plazo.dias == 0 %}El modelo 303 vence hoy{% elif plazo.dias == 1 %}Queda 1 día para el modelo 303{% else %}Quedan {{ plazo.dias }} días para el modelo 303{% endif %}</h1>
      <p class="sub">IVA del {{ plazo.trimestre }}T {{ plazo.anio }}, hasta el {{ plazo.plazo.strftime("%d/%m/%Y") }}.</p>
    </div>
    <div class="progreso">
      {% if plazo.clientes == 0 %}
        <div class="texto"><span>Todavía no hay facturas de este trimestre.</span></div>
        <div class="pista"><span style="--w:0%"></span></div>
      {% else %}
        <div class="texto"><span><strong>{{ plazo.clientes - pendientes }} de {{ plazo.clientes }}</strong> clientes sin nada pendiente</span></div>
        <div class="pista"><span style="--w:{{ ((plazo.clientes - pendientes) * 100 / plazo.clientes)|round|int }}%"></span></div>
      {% endif %}
    </div>
  </section>
  {% elif cierre %}
  {% set pendientes = cierre.con_revision %}
  <section class="cierre">
    <div>
      <h1>Cierre de {{ cierre.etiqueta }}</h1>
      <p class="sub">Para tener el Excel del mes listo para importar.</p>
    </div>
    <div class="progreso">
      {% if cierre.clientes == 0 %}
        <div class="texto"><span>Todavía no hay facturas de este mes.</span></div>
        <div class="pista"><span style="--w:0%"></span></div>
      {% else %}
        <div class="texto"><span><strong>{{ cierre.clientes - pendientes }} de {{ cierre.clientes }}</strong> clientes sin nada pendiente</span></div>
        <div class="pista"><span style="--w:{{ ((cierre.clientes - pendientes) * 100 / cierre.clientes)|round|int }}%"></span></div>
      {% endif %}
    </div>
  </section>
  {% else %}
  <section class="cierre"><div><h1>Panel de facturas</h1><p class="sub">Lo que el agente ha leído y lo que necesita que mires.</p></div></section>
  {% endif %}

  <section class="cifras" aria-label="Resumen">
    <div class="cifra"><div class="valor">{{ resumen.PROCESADA }}</div><div class="nombre">Procesadas</div><div class="detalle">en el Excel de su cliente</div></div>
    <div class="cifra"><div class="valor">{{ resumen.TICKETS }}</div><div class="nombre">Tickets</div><div class="detalle">archivados aparte</div></div>
    <div class="cifra"><div class="valor">{{ resumen.REVISION }}</div><div class="nombre">En revisión</div><div class="detalle">esperan su visto bueno</div></div>
    <div class="cifra"><div class="valor">{{ resumen.SIN_IDENTIFICAR }}</div><div class="nombre">Sin identificar</div><div class="detalle">sin empresa asignada</div></div>
    <div class="cifra destacada" title="Facturas leídas y archivadas este mes × {{ ahorro.minutos_por_doc }} min cada una">
      <div class="valor">{% if ahorro.horas %}{{ ahorro.horas }}<small>h</small> {% endif %}{{ ahorro.minutos }}<small>min</small></div>
      <div class="nombre">Tiempo ahorrado este mes</div><div class="detalle">{{ ahorro.documentos }} facturas × {{ ahorro.minutos_por_doc }} min</div>
    </div>
  </section>

  {% if resumen.ILEGIBLES %}
  <section class="seccion" style="border-left:4px solid var(--aviso); padding-left:16px;">
    <p style="margin:0 0 8px;"><strong>{{ resumen.ILEGIBLES }} documento(s) se apartaron como «ilegibles o borrosos».</strong>
    Si el motivo fue un fallo del servicio de lectura (y no el estado del papel), puede devolverlos a la carpeta Entrada para que se lean de nuevo.</p>
    <form method="post" action="{{ url_for('revision.reintentar_ilegibles') }}"><button class="btn principal" type="submit"
      onclick="return confirm('¿Volver a leer estos documentos? Se devolverán a la carpeta Entrada y el agente los leerá de nuevo.');">Volver a leer estos documentos</button></form>
  </section>
  {% endif %}

  <section class="seccion">
    <div class="seccion-cab"><h2>Qué tiene que revisar</h2>{% if atencion %}<span class="cuenta">{{ atencion|length }}</span>{% endif %}</div>
    {% if resumen.REVISION and resumen.REVISION > 1 %}<form method="post" action="{{ url_for('revision.quitar_todas') }}" style="margin:0 0 12px;"><button class="btn discreto" type="submit"
      onclick="return confirm('Esto quita de la lista las {{ resumen.REVISION }} facturas en revisión SIN añadirlas al Excel. Puede restaurarlas una a una durante 30 días. ¿Seguro?');">Quitar de la lista las {{ resumen.REVISION }} en revisión (sin añadir)</button></form>{% endif %}
    {% if atencion %}
    <div class="tabla"><table class="apilable">
      <tr><th>Documento</th><th>Fecha</th><th class="num">Total</th><th>Estado y motivo</th><th>Acciones</th></tr>
      {% for p in atencion %}
      <tr>
        <td data-label="Documento">{{ p.proveedor }}<span class="sec">{{ p.empresa }}</span></td>
        <td data-label="Fecha">{{ p.fecha }}</td>
        <td data-label="Total" class="num">{% if p.total is not none %}{{ p.total|eur }}{% else %}-{% endif %}</td>
        <td data-label="Estado"><span class="estado {{ p.destino }}">{{ {"REVISION": "En revisión", "SIN_IDENTIFICAR": "Sin identificar"}.get(p.destino, p.destino) }}</span>
            <span class="sec">{{ p.motivo or "" }}</span></td>
        <td data-label="Acciones"><div class="acciones">
          {% if p.destino == "REVISION" %}
            {% if p.corregible %}<form class="en-linea aparte" method="post" action="{{ url_for('revision.aceptar', factura_id=p.id) }}"><button class="btn principal" type="submit"
              onclick="return confirm('¿Añadir al Excel tal como la ha leído el agente? Compruebe antes con «Ver factura» que los datos son correctos.');">Añadir al Excel tal cual</button></form>
            <a class="btn" href="{{ url_for('revision.corregir', factura_id=p.id) }}">Corregir y añadir</a>
            {% if p.sin_cif_emisor %}<form class="en-linea aparte" method="post" action="{{ url_for('revision.venta_propia', factura_id=p.id) }}"><button class="btn" type="submit"
              onclick="return confirm('¿La ha emitido el propio cliente ({{ p.empresa }})? Se anotará como VENTA suya. Si en realidad es una compra, use «Corregir y añadir».');">Es una venta del propio cliente</button></form>
            {% if p.otras_mismo_emisor %}<form class="en-linea aparte" method="post" action="{{ url_for('revision.venta_propia', factura_id=p.id) }}"><input type="hidden" name="todas" value="1"><button class="btn" type="submit"
              onclick="return confirm('Se anotarán como ventas de {{ p.empresa }} esta factura y otras {{ p.otras_mismo_emisor }} del mismo emisor sin CIF. ¿Seguro?');">…y las otras {{ p.otras_mismo_emisor }} iguales</button></form>{% endif %}{% endif %}{% endif %}
            <a class="btn" href="{{ url_for('revision.ver_revision', factura_id=p.id) }}" target="_blank" rel="noopener">Ver factura</a>
            <a class="btn discreto" href="{{ url_for('revision.abrir_revision', factura_id=p.id) }}" target="_blank" rel="noopener">Abrir carpeta</a>
            <form class="en-linea aparte" method="post" action="{{ url_for('revision.revisada', factura_id=p.id) }}"><button class="btn discreto" type="submit" onclick="return confirm('Esto quita la factura de la lista SIN añadirla al Excel. ¿Seguro?');">Quitar de la lista (sin añadir)</button></form>
          {% else %}
            <a class="btn principal" href="{{ url_for('revision.asignar', documento_id=p.id) }}">Asignar a un cliente</a>
            <a class="btn" href="{{ url_for('revision.ver_sin_identificar', documento_id=p.id) }}" target="_blank" rel="noopener">Ver documento</a>
            <form class="en-linea aparte" method="post" action="{{ url_for('revision.sin_identificar_revisado', documento_id=p.id) }}"><button class="btn discreto" type="submit" onclick="return confirm('¿Marcar como gestionado? Desaparecerá de esta lista.');">Marcar como gestionado</button></form>
          {% endif %}
        </div></td>
      </tr>
      {% endfor %}
    </table></div>
    <p class="nota">«Añadir al Excel tal cual» da por buena la lectura del agente. «Corregir y añadir» le deja arreglar los datos antes. «Quitar de la lista» solo retira la línea, sin añadirla al Excel, cuando ya la ha resuelto por su cuenta.</p>
    {% else %}
    <div class="vacio"><strong>No hay nada pendiente.</strong>Si una factura necesita su revisión, aparecerá aquí.</div>
    {% endif %}
    {% if descartadas %}
    <details style="margin-top:18px;"><summary class="tenue" style="cursor:pointer;">Quitadas de la lista ({{ descartadas|length }}) · se pueden restaurar durante 30 días</summary>
      <div class="tabla-envoltorio"><table>
        <tr><th>Cliente</th><th>Factura</th><th>Proveedor</th><th>Total</th><th>Quitada el</th><th></th></tr>
        {% for d in descartadas %}<tr><td data-label="Cliente">{{ d.empresa }}</td><td data-label="Factura">{{ d.num_factura }}</td><td data-label="Proveedor">{{ d.proveedor }}</td>
          <td data-label="Total">{{ "%.2f"|format(d.total) }} €</td><td data-label="Quitada el">{{ d.descartada }}</td>
          <td><form method="post" action="{{ url_for('revision.restaurar', factura_id=d.id) }}"><button class="btn discreto" type="submit">Restaurar</button></form></td></tr>{% endfor %}
      </table></div>
    </details>
    {% endif %}
  </section>

  <section class="seccion">
    <div class="seccion-cab"><h2>{% if periodicidad == "mensual" %}Excel del mes por cliente{% else %}Excel del trimestre por cliente{% endif %}</h2>
      {% if periodos %}
      <form method="get"><label for="t" style="display:inline;margin:0 8px 0 0;">{% if periodicidad == "mensual" %}Mes{% else %}Trimestre{% endif %}</label>
        <select id="t" name="t" onchange="try { sessionStorage.setItem('posPanel', String(window.scrollY)); } catch (e) {} this.form.submit()">
          {% if periodicidad != "mensual" %}<option value="">Todos</option>{% endif %}
          {% for clave, etiqueta in periodos %}<option value="{{ clave }}" {% if periodo_activo == clave %}selected{% endif %}>{{ etiqueta }}</option>{% endfor %}
        </select>
      </form>
      {% endif %}
    </div>
    <script>
      // Al cambiar de mes la página se recarga: se vuelve al punto donde estaba. Se espera a que cargue entera, si no aún no hay dónde bajar.
      (function () {
        var pos = null;
        try { pos = sessionStorage.getItem('posPanel'); sessionStorage.removeItem('posPanel'); } catch (e) {}
        if (pos === null) { return; }
        pos = parseInt(pos, 10) || 0;
        try { history.scrollRestoration = 'manual'; } catch (e) {}
        function ir() { window.scrollTo(0, pos); }
        window.addEventListener('load', function () { ir(); setTimeout(ir, 60); setTimeout(ir, 250); });
      })();
    </script>
    {% if clientes and periodo_activo %}<p style="margin:0 0 12px;"><a class="btn discreto" href="{{ url_for('revision.descargar_excels', clave=periodo_activo) }}">Descargar todos los Excel de este periodo (ZIP)</a></p>{% endif %}
    {% if clientes %}
    <div class="tabla"><table class="apilable tabla-clientes">
      <tr><th>Cliente</th>{% if periodicidad != "mensual" %}<th>Trimestre</th>{% endif %}<th class="num">Facturas</th><th class="num">Total</th><th class="num">Tickets</th><th class="num">En revisión</th><th>Estado</th><th>Excel</th></tr>
      {% for c in clientes %}
      <tr>
        <td data-label="Cliente">{{ c.empresa }}<span class="sec">{{ c.cif }}</span></td>
        {% if periodicidad != "mensual" %}<td data-label="Trimestre">{{ c.etiqueta }}</td>{% endif %}
        <td data-label="Facturas" class="num">{{ c.facturas }}</td>
        <td data-label="Total" class="num">{{ c.total|eur }}</td>
        <td data-label="Tickets" class="num">{{ c.tickets }}{% if c.ventas_en_tickets %}<span class="sec">{{ c.ventas_en_tickets }} son facturas del propio cliente</span>
          <form class="en-linea aparte" method="post" action="{{ url_for('revision.devolver_tickets', cif=c.cif) }}"><button class="btn" type="submit"
            onclick="return confirm('Se devolverán a Entrada TODOS los archivos de la carpeta Tickets de {{ c.empresa }} y se quitarán sus tickets de la lista, para leerlos de nuevo. ¿Seguro?');">Volver a leer los tickets</button></form>{% endif %}</td>
        <td data-label="En revisión" class="num">{{ c.revision }}</td>
        <td data-label="Estado"><span class="estado {{ c.estado }}">{{ {"LISTO": "Listo para importar", "REVISAR": "Tiene pendientes", "SIN_FACTURAS": "Sin facturas"}[c.estado] }}</span></td>
        <td data-label="Excel">{% if c.facturas %}<div class="acciones">
          {% if c.abiertas %}<a class="btn principal" href="{{ url_for('revision.descargar_excel', cif=c.cif, periodo=c.periodo) }}">Descargar Excel nuevo</a>
          {% elif c.excel_antiguo %}<a class="btn principal" href="{{ url_for('revision.descargar_excel', cif=c.cif, periodo=c.periodo) }}">Descargar Excel</a>{% endif %}
          <a class="btn" href="{{ url_for('revision.abrir_excel', cif=c.cif, periodo=c.periodo) }}" target="_blank" rel="noopener">Abrir carpeta</a>
          <a class="btn" href="{{ url_for('revision.informe_comprobacion', cif=c.cif, clave=c.clave) }}">Informe</a></div>
          {% if c.abiertas %}<span class="sec">Nuevo: {{ c.abiertas|map(attribute="etiqueta")|join(" y ") }}. Al descargarlo se cierra y lo que llegue después irá a otro Excel.</span>{% endif %}
          {% for t in c.descargadas %}<span class="sec">{{ t.etiqueta|capitalize }} descargado el {{ t.cerrada_txt }}:
            <a href="{{ url_for('revision.descargar_tanda', tanda_id=t.id) }}">descargar otra vez</a>
            <form class="en-linea aparte" method="post" action="{{ url_for('revision.tanda_importada', tanda_id=t.id) }}"><button class="btn discreto" type="submit"
              onclick="return confirm('¿Ya lo ha importado? Desaparecerá de esta lista (el archivo sigue en su carpeta).');">Ya importado</button></form></span>{% endfor %}
          {% if c.excel_antiguo %}<span class="sec">Excel acumulado de antes:
            <form class="en-linea aparte" method="post" action="{{ url_for('revision.antiguo_importado') }}"><input type="hidden" name="cif" value="{{ c.cif }}"><input type="hidden" name="periodo" value="{{ c.periodo }}"><button class="btn discreto" type="submit"
              onclick="return confirm('¿Ya lo ha importado? Desaparecerá de esta lista (el archivo sigue en su carpeta).');">Ya importado</button></form></span>{% endif %}
          {% if c.al_dia %}<span class="sec">Todo importado.</span>{% endif %}
        {% else %}<span class="sec">-</span>{% endif %}</td>
      </tr>
      {% endfor %}
    </table></div>
    {% endif %}
    {% if sin_envio and clientes %}
    <div class="tabla" style="margin-top:22px;"><table class="apilable">
      <tr><th>Clientes que aún no han mandado nada este periodo</th><th class="num">Último envío</th></tr>
      {% for c in sin_envio %}
      <tr>
        <td data-label="Cliente">{{ c.nombre }}<span class="sec">{{ c.cif }}</span></td>
        <td data-label="Último envío" class="num">{% if c.dias is none %}nunca ha mandado{% elif c.dias == 0 %}hoy{% elif c.dias == 1 %}hace 1 día{% else %}hace {{ c.dias }} días{% endif %}</td>
      </tr>
      {% endfor %}
    </table></div>
    {% endif %}
    {% if not clientes %}
    <div class="vacio"><strong>Todavía no hay facturas procesadas.</strong>Cuando lleguen facturas a su correo, o las <a href="{{ url_for('subida.subir') }}">suba usted directamente</a>, verá aquí cada cliente con su Excel.</div>
    {% endif %}
  </section>
</main>
""", activa="panel", extra_head=CSS_PANEL + '<meta http-equiv="refresh" content="30">')


def _ip_cliente():
    return (request.headers.get("X-Forwarded-For", "") or request.remote_addr or "").split(",")[0].strip()


@bp_panel.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        clave_cuenta, clave_ip = f"cuenta:{email}", f"ip:{_ip_cliente()}"
        espera = max(login_bloqueado(clave_cuenta), login_bloqueado(clave_ip))
        if espera:
            minutos = max(1, -(-espera // 60))
            return render_template_string(PLANTILLA_LOGIN, error=f"Demasiados intentos. Espere {minutos} minutos y vuelva a probar.")
        tenant_id = verificar_login(email, request.form.get("password", ""))
        if tenant_id:
            limpiar_fallos_login(clave_cuenta)
            session.clear()  # sesión nueva al entrar
            session["tenant_id"] = tenant_id
            session.permanent = True
            return redirect(url_for("panel.panel"))
        registrar_fallo_login(clave_cuenta, maximo=8)
        registrar_fallo_login(clave_ip, maximo=40)
        return render_template_string(PLANTILLA_LOGIN, error="Email o contraseña incorrectos")
    return render_template_string(PLANTILLA_LOGIN, error=None)


@bp_panel.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("panel.login"))


def _anadir_estado_excel(tenant_id, clientes):
    """A cada cliente del panel le añade el estado de sus Excel: abiertos (nuevos), descargados sin marcar como importados,
    y si aún hay un Excel acumulado de antes sin marcar."""
    from basededatos import tandas_pendientes, periodos_con_tandas, antiguos_importados
    from periodo_fiscal import periodo_a_slug, periodo_efectivo
    try:
        pendientes, con_tandas, antiguos = tandas_pendientes(tenant_id), periodos_con_tandas(tenant_id), antiguos_importados(tenant_id)
        for c in clientes:
            slug = periodo_a_slug(periodo_efectivo(tenant_id, c["cif"], c["periodo"]))
            grupo = pendientes.get((c["cif"], slug), [])
            for t in grupo:
                t["etiqueta"] = "compras" if t["tipo"] == "COMPRAS" else "ventas"
                t["cerrada_txt"] = t["cerrada_en"].strftime("%d/%m") if t["cerrada_en"] else ""
            c["abiertas"] = [t for t in grupo if t["cerrada_en"] is None]
            c["descargadas"] = [t for t in grupo if t["cerrada_en"] is not None]
            c["excel_antiguo"] = (c["cif"], slug) not in con_tandas and (c["cif"], slug) not in antiguos
            c["al_dia"] = not grupo and not c["excel_antiguo"]
    except Exception:
        log.exception("No se pudo calcular el estado de los Excel del panel")
        for c in clientes:
            c.setdefault("abiertas", []); c.setdefault("descargadas", []); c.setdefault("excel_antiguo", True); c.setdefault("al_dia", False)


@bp_panel.route("/panel")
@login_requerido
def panel():
    filtro = request.args.get("t", "").strip()
    datos = obtener_resumen_panel(session["tenant_id"], trimestre=filtro or None)
    _anadir_estado_excel(session["tenant_id"], datos["clientes"])
    e = obtener_estado_conexiones(session["tenant_id"])
    aviso = e["correo_error"] or (None if e["almacenamiento"] else "Falta conectar OneDrive o Google Drive.") \
        or (None if e["correo"] else "Falta conectar su correo (Gmail u Outlook).")
    todos_avisos = obtener_avisos(session["tenant_id"])
    return render_template_string(
        PLANTILLA_PANEL, resumen=datos["resumen"], atencion=datos["atencion"], clientes=datos["clientes"],
        periodos=datos["periodos"], periodo_activo=datos["periodo_activo"], periodicidad=datos["periodicidad"],
        plazo=datos["plazo"], cierre=datos["cierre"], ahorro=datos["ahorro"], sin_envio=datos["sin_envio"] if not filtro else [], filtro=filtro, aviso=aviso,
        mensajes=get_flashed_messages(), gestoria_nombre=e["nombre"], descartadas=obtener_descartadas(session["tenant_id"]),
        avisos=[a for a in todos_avisos if a["tipo"] not in TIPOS_AVISO_INFORMATIVO],
        avisos_info=[a for a in todos_avisos if a["tipo"] in TIPOS_AVISO_INFORMATIVO])


@bp_panel.route("/avisos/vistos", methods=["POST"])
@login_requerido
def avisos_vistos():
    marcar_avisos_vistos(session["tenant_id"], grupo=request.args.get("grupo"))
    return redirect(url_for("panel.panel"))
