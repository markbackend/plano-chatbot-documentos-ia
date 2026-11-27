/*
 * Widget de chat embebible. Uso en la web del cliente (una sola línea, antes de </body>):
 *
 *   <script src="https://SU-SERVIDOR/widget.js" data-titulo="Consultas" data-color="#1f6feb" defer></script>
 *
 * Opcionales: data-titulo, data-color, data-bienvenida, data-servidor (por defecto, el mismo origen del script).
 * El dominio de la web tiene que estar en ORIGENES_PERMITIDOS del servidor (CORS).
 * Todo el texto se muestra con textContent (nunca innerHTML con datos): una respuesta no puede inyectar HTML.
 */
(function () {
  "use strict";
  if (window.__docbotCargado) return;
  window.__docbotCargado = true;

  var script = document.currentScript || document.querySelector('script[src*="widget.js"]');
  var cfg = (script && script.dataset) || {};
  var servidor = (cfg.servidor || (script ? new URL(script.src, location.href).origin : "")).replace(/\/$/, "");
  var titulo = cfg.titulo || "Consultas";
  var color = /^#[0-9a-fA-F]{3,8}$/.test(cfg.color || "") ? cfg.color : "#1f6feb";
  var bienvenida = cfg.bienvenida || "Hola. Escribí tu consulta y te respondo con nuestra información.";

  function idSesion() {
    var clave = "docbot_sesion";
    try {
      var s = localStorage.getItem(clave);
      if (s && /^[A-Za-z0-9_-]{8,64}$/.test(s)) return s;
      s = (window.crypto && crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now())
        .replace(/[^A-Za-z0-9_-]/g, "");
      localStorage.setItem(clave, s);
      return s;
    } catch (e) {
      return "s" + String(Math.random()).slice(2, 14);
    }
  }
  var sesion = idSesion();

  var anfitrion = document.createElement("div");
  anfitrion.id = "docbot-widget";
  document.body.appendChild(anfitrion);
  var raiz = anfitrion.attachShadow ? anfitrion.attachShadow({ mode: "open" }) : anfitrion;

  var estilo = document.createElement("style");
  estilo.textContent =
    ":host{all:initial}" +
    ".boton{position:fixed;right:20px;bottom:20px;width:56px;height:56px;border-radius:50%;border:0;cursor:pointer;" +
    "background:" + color + ";color:#fff;font:600 22px system-ui,sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.25);z-index:2147483000}" +
    ".panel{position:fixed;right:20px;bottom:88px;width:360px;max-width:calc(100vw - 32px);height:520px;" +
    "max-height:calc(100vh - 110px);background:#fff;color:#1d1d1f;border-radius:12px;display:none;flex-direction:column;" +
    "box-shadow:0 8px 30px rgba(0,0,0,.25);font:14px/1.45 system-ui,sans-serif;overflow:hidden;z-index:2147483000}" +
    ".panel.abierto{display:flex}" +
    ".cabecera{background:" + color + ";color:#fff;padding:12px 14px;font-weight:600;display:flex;justify-content:space-between}" +
    ".cabecera button{background:none;border:0;color:#fff;font-size:18px;cursor:pointer}" +
    ".mensajes{flex:1;overflow-y:auto;padding:12px;background:#f6f7f9}" +
    ".msg{margin:6px 0;padding:8px 11px;border-radius:10px;max-width:85%;white-space:pre-wrap;word-wrap:break-word}" +
    ".yo{background:" + color + ";color:#fff;margin-left:auto}" +
    ".bot{background:#fff;border:1px solid #e3e5e8}" +
    ".fuentes{margin-top:6px;font-size:12px;color:#555}" +
    ".fuentes a{color:inherit}" +
    ".form{display:flex;border-top:1px solid #e3e5e8}" +
    ".form input{flex:1;border:0;padding:12px;font:inherit;outline:none;min-width:0}" +
    ".form button{border:0;background:none;color:" + color + ";font-weight:600;padding:0 14px;cursor:pointer}" +
    ".aviso{font-size:11px;color:#777;padding:4px 12px 8px;background:#fff}" +
    "@media (max-width:480px){.panel{right:8px;left:8px;width:auto;bottom:80px;height:70vh}}";
  raiz.appendChild(estilo);

  function el(tag, clase, texto) {
    var e = document.createElement(tag);
    if (clase) e.className = clase;
    if (texto) e.textContent = texto;
    return e;
  }

  var boton = el("button", "boton", "?");
  boton.setAttribute("aria-label", "Abrir chat de consultas");
  var panel = el("div", "panel");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", titulo);
  var cabecera = el("div", "cabecera");
  cabecera.appendChild(el("span", "", titulo));
  var cerrar = el("button", "", "×");
  cerrar.setAttribute("aria-label", "Cerrar");
  cabecera.appendChild(cerrar);
  var lista = el("div", "mensajes");
  lista.setAttribute("aria-live", "polite");
  var form = el("form", "form");
  var entrada = el("input");
  entrada.placeholder = "Escribí tu consulta";
  entrada.maxLength = 500;
  entrada.setAttribute("aria-label", "Tu consulta");
  var enviar = el("button", "", "Enviar");
  enviar.type = "submit";
  form.appendChild(entrada);
  form.appendChild(enviar);
  var aviso = el("div", "aviso", "Respuestas generadas con IA a partir de nuestros documentos. Pueden contener errores.");
  panel.appendChild(cabecera);
  panel.appendChild(lista);
  panel.appendChild(aviso);
  panel.appendChild(form);
  raiz.appendChild(boton);
  raiz.appendChild(panel);

  function agregar(texto, clase, fuentes) {
    var m = el("div", "msg " + clase, texto);
    if (fuentes && fuentes.length) {
      var f = el("div", "fuentes");
      f.appendChild(document.createTextNode("Fuente: "));
      fuentes.forEach(function (fu, i) {
        if (i) f.appendChild(document.createTextNode(" · "));
        var nombre = fu.documento + (fu.pagina ? " (pág. " + fu.pagina + ")" : "");
        if (fu.url && /^https?:\/\//i.test(fu.url)) {
          var a = el("a", "", nombre);
          a.href = fu.url;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          f.appendChild(a);
        } else {
          f.appendChild(document.createTextNode(nombre));
        }
      });
      m.appendChild(f);
    }
    lista.appendChild(m);
    lista.scrollTop = lista.scrollHeight;
    return m;
  }

  var saludado = false;
  function abrir(abierto) {
    panel.classList.toggle("abierto", abierto);
    if (abierto && !saludado) {
      agregar(bienvenida, "bot");
      saludado = true;
    }
    if (abierto) entrada.focus();
  }
  boton.addEventListener("click", function () { abrir(!panel.classList.contains("abierto")); });
  cerrar.addEventListener("click", function () { abrir(false); });

  var ocupado = false;
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var pregunta = entrada.value.trim();
    if (!pregunta || ocupado) return;
    ocupado = true;
    enviar.disabled = true;
    entrada.value = "";
    agregar(pregunta, "yo");
    var pensando = agregar("...", "bot");
    fetch(servidor + "/api/preguntar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pregunta: pregunta, sesion: sesion })
    })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, d: d }; });
      })
      .then(function (x) {
        pensando.remove();
        if (x.ok) agregar(x.d.respuesta || "", "bot", x.d.fuentes);
        else agregar((x.d && x.d.error) || "No pude responder. Probá de nuevo.", "bot");
      })
      .catch(function () {
        pensando.remove();
        agregar("No hay conexión con el servidor. Probá de nuevo en un rato.", "bot");
      })
      .then(function () {
        ocupado = false;
        enviar.disabled = false;
        entrada.focus();
      });
  });
})();
