"""Servidor FastAPI: API de preguntas, widget, panel del dueño y webhook de WhatsApp."""

import base64
import html
import json
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import config as cfg
from .almacen import Almacen
from .biblioteca import Biblioteca
from .buscador import Buscador, ErrorEmbeddings, crear_embebedor
from .cargadores import ErrorDocumento
from .chat import Asistente, LimiteExcedido
from .ia import ErrorIA, Proveedor, crear_proveedor
from .web import LectorWeb
from .whatsapp import ClienteConsola, ClienteWhatsApp, Entrante, Salida, firma_valida, leer_mensajes
from .estilo import ESTILO_BASE

log = logging.getLogger("docbot.app")
ESTATICO = Path(__file__).parent / "estatico"
VERSION = "1.0.0"


class PreguntaEntrada(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pregunta: str = Field(min_length=1, max_length=2000, examples=["¿Hacen envíos al interior?"])
    sesion: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$",
                               description="Id aleatorio que genera el widget para mantener el hilo")


class Fuente(BaseModel):
    documento: str
    pagina: int | None = None
    seccion: str | None = None
    url: str | None = None
    extracto: str


class PreguntaSalida(BaseModel):
    respuesta: str
    sabe: bool = Field(description="False si no estaba en los documentos (queda registrada para el dueño)")
    fuentes: list[Fuente]


class WebEntrada(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2000, examples=["https://www.ejemplo.com.ar/preguntas-frecuentes"])
    recorrer: bool = Field(default=False, description="Leer también las páginas enlazadas del mismo sitio")
    max_paginas: int = Field(default=10, ge=1, le=200)


class ResolverEntrada(BaseModel):
    model_config = ConfigDict(extra="forbid")
    respuesta: str = Field(min_length=1, max_length=4000)


def _error(status: int, mensaje: str, request: Request, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": mensaje, "id_pedido": getattr(request.state, "id_pedido", None)},
                        status_code=status, headers=headers)


def crear_app(config: cfg.Config | None = None, *, almacen: Almacen | None = None, ia: Proveedor | None = None,
              embebedor=None, lector_web: LectorWeb | None = None, cliente_whatsapp=None,
              reloj: Callable[[], datetime] | None = None) -> FastAPI:
    config = config or cfg.cargar()
    almacen = almacen or Almacen(config.base_datos)
    ia = ia or crear_proveedor(config)
    if embebedor is None:
        embebedor = crear_embebedor(config)
    buscador = Buscador(almacen, embebedor)
    lector_web = lector_web or LectorWeb(dominios=config.web_dominios_permitidos, user_agent=config.web_user_agent)
    biblioteca = Biblioteca(almacen, buscador, lector_web, config.tamano_fragmento, config.solapamiento,
                            config.max_mb_archivo * 1024 * 1024)
    asistente = Asistente.desde_config(config, almacen, buscador, ia)
    reloj = reloj or (lambda: datetime.now(timezone.utc))
    zona = ZoneInfo(config.zona_horaria)
    if cliente_whatsapp is None:
        if config.whatsapp_token and config.whatsapp_phone_number_id:
            cliente_whatsapp = ClienteWhatsApp(config.whatsapp_token, config.whatsapp_phone_number_id,
                                               config.whatsapp_api_version)
        else:
            cliente_whatsapp = ClienteConsola()

    app = FastAPI(title="Chatbot con los documentos del negocio", version=VERSION,
                  description="Responde preguntas usando solo los documentos cargados, citando la fuente. "
                              "Las rutas /admin piden la clave ADMIN_CLAVE (Bearer o usuario/clave del navegador).")
    app.state.almacen, app.state.buscador, app.state.biblioteca = almacen, buscador, biblioteca
    app.state.asistente, app.state.cliente_whatsapp = asistente, cliente_whatsapp

    if config.origenes_permitidos:
        app.add_middleware(CORSMiddleware, allow_origins=config.origenes_permitidos, allow_methods=["POST"],
                           allow_headers=["Content-Type"], allow_credentials=False, max_age=600)

    limite_cuerpo = config.max_mb_archivo * 1024 * 1024 + 64 * 1024

    @app.middleware("http")
    async def id_y_seguridad(request: Request, call_next):
        request.state.id_pedido = uuid.uuid4().hex[:12]
        largo = request.headers.get("content-length", "")
        if largo.isdigit() and int(largo) > limite_cuerpo:
            return _error(413, "El pedido es demasiado grande", request)
        respuesta = await call_next(request)
        respuesta.headers["X-Id-Pedido"] = request.state.id_pedido
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/admin"):
            respuesta.headers["X-Frame-Options"] = "DENY"
            respuesta.headers["Cache-Control"] = "no-store"
            respuesta.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'unsafe-inline'; "
                                                            "form-action 'self'; frame-ancestors 'none'")
        return respuesta

    @app.exception_handler(StarletteHTTPException)
    async def error_http(request: Request, exc: StarletteHTTPException):
        return _error(exc.status_code, str(exc.detail), request, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def error_validacion(request: Request, exc: RequestValidationError):
        detalles = "; ".join(f"{'.'.join(str(x) for x in e['loc'][1:])}: {e['msg']}" for e in exc.errors()[:5])
        return _error(422, f"Datos inválidos ({detalles})", request)

    @app.exception_handler(Exception)
    async def error_interno(request: Request, exc: Exception):
        log.exception("Error interno en %s (id %s)", request.url.path, request.state.id_pedido)
        return _error(500, "Error interno. Si se repite, avisá con este id de pedido.", request)

    def ip_de(request: Request) -> str:
        if config.confiar_proxy and request.headers.get("x-forwarded-for"):
            # La última IP la agrega nuestro proxy; las anteriores las puede inventar el visitante.
            return request.headers["x-forwarded-for"].split(",")[-1].strip()[:64]
        return request.client.host if request.client else "desconocida"

    # ================================================================== público
    @app.get("/salud", tags=["público"])
    def salud():
        return {"estado": "ok", "version": VERSION, "ia": ia.nombre, "fragmentos": buscador.cantidad,
                "embeddings": embebedor.modelo if embebedor else None, "whatsapp": config.whatsapp_activo}

    @app.post("/api/preguntar", response_model=PreguntaSalida, tags=["público"],
              responses={429: {"description": "Demasiadas preguntas por hora desde la misma IP"}})
    def preguntar(datos: PreguntaEntrada, request: Request):
        """Pregunta del widget o de cualquier sistema. Responde solo con los documentos y cita las fuentes."""
        ip = ip_de(request)
        # La sesión la elige el navegador: se ata a la IP para que nadie pueda "entrar" al hilo de otro.
        sesion = f"web:{ip}:{datos.sesion}" if datos.sesion else f"web:{ip}"
        try:
            r = asistente.preguntar(datos.pregunta, "web", sesion, reloj(), visitante=f"ip:{ip}")
        except LimiteExcedido as e:
            raise HTTPException(429, str(e), headers={"Retry-After": "3600"}) from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return r.como_dict()

    @app.get("/widget.js", include_in_schema=False)
    def widget():
        return Response((ESTATICO / "widget.js").read_text(encoding="utf-8"), media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=300"})

    @app.get("/demo", response_class=HTMLResponse, include_in_schema=False)
    def demo():
        return (ESTATICO / "demo.html").read_text(encoding="utf-8")

    # ================================================================== WhatsApp (opcional)
    def responder_whatsapp(mensajes: list[Entrante]) -> None:
        for m in mensajes:
            try:
                if not almacen.marcar_whatsapp(m.id, reloj()):
                    log.info("Mensaje de WhatsApp repetido, se ignora: %s", m.id)
                    continue
                if m.tipo not in ("text", "interactive", "button") or not m.texto.strip():
                    texto = "Por ahora solo puedo leer mensajes de texto. Escribime tu consulta."
                else:
                    try:
                        r = asistente.preguntar(m.texto[:config.max_largo_pregunta], "whatsapp", f"wa:{m.telefono}",
                                                reloj(), visitante=f"wa:{m.telefono}")
                        texto = r.texto
                        nombres = []
                        for f in r.fuentes:
                            n = f["documento"] + (f" (pág. {f['pagina']})" if f.get("pagina") else "")
                            if n not in nombres:
                                nombres.append(n)
                        if nombres:
                            texto += "\n\nFuente: " + "; ".join(nombres[:3])
                    except LimiteExcedido as e:
                        texto = str(e)
                    except ValueError as e:
                        texto = str(e)
                cliente_whatsapp.enviar(Salida(m.telefono, texto))
            except Exception:  # noqa: BLE001 - un mensaje con error no frena a los demás
                log.exception("Error respondiendo el mensaje de WhatsApp %s", m.id)

    @app.get("/webhook", response_class=PlainTextResponse, tags=["whatsapp"])
    def whatsapp_verificar(modo: str = Query(alias="hub.mode", default=""),
                           token: str = Query(alias="hub.verify_token", default=""),
                           desafio: str = Query(alias="hub.challenge", default="")):
        """Meta llama acá una sola vez al configurar el webhook."""
        if not config.whatsapp_activo:
            raise HTTPException(404, "WhatsApp no está configurado")
        if modo == "subscribe" and secrets.compare_digest(token.encode(), config.whatsapp_verify_token.encode()):
            return desafio
        raise HTTPException(403, "Token de verificación incorrecto")

    @app.post("/webhook", tags=["whatsapp"])
    async def whatsapp_recibir(request: Request, tareas: BackgroundTasks,
                               firma: str | None = Header(default=None, alias="X-Hub-Signature-256")):
        if not config.whatsapp_activo:
            raise HTTPException(404, "WhatsApp no está configurado")
        cuerpo = await request.body()
        if not firma_valida(cuerpo, firma, config.whatsapp_app_secret):
            log.warning("Aviso de WhatsApp con firma inválida rechazado")
            raise HTTPException(401, "Firma inválida")
        try:
            mensajes = leer_mensajes(json.loads(cuerpo))
        except (json.JSONDecodeError, AttributeError, TypeError):
            raise HTTPException(400, "JSON inválido") from None
        if mensajes:
            tareas.add_task(responder_whatsapp, mensajes)  # Meta necesita el 200 rápido
        return {"ok": True, "recibidos": len(mensajes)}

    # ================================================================== panel del dueño
    def autorizado(request: Request, authorization: str | None = Header(default=None)) -> None:
        """'Bearer <clave>' (scripts) o usuario/clave del navegador (Basic, cualquier usuario)."""
        if not config.admin_clave:
            raise HTTPException(503, "Panel deshabilitado: falta ADMIN_CLAVE en el .env")
        clave, navegador = "", False
        if authorization and authorization.startswith("Bearer "):
            clave = authorization.removeprefix("Bearer ").strip()
        elif authorization and authorization.startswith("Basic "):
            navegador = True
            try:
                clave = base64.b64decode(authorization.removeprefix("Basic ")).decode().split(":", 1)[1]
            except (ValueError, IndexError, UnicodeDecodeError):
                clave = ""
        if not clave or not secrets.compare_digest(clave.encode(), config.admin_clave.encode()):
            raise HTTPException(401, "No autorizado", headers={"WWW-Authenticate": 'Basic realm="panel"'})
        if navegador and request.method not in ("GET", "HEAD"):
            # El navegador reenvía usuario/clave solo: un formulario de otro sitio podría usarlos (CSRF).
            origen = request.headers.get("origin") or request.headers.get("referer") or ""
            if urlsplit(origen).netloc != request.headers.get("host", ""):
                raise HTTPException(403, "Pedido de otro sitio rechazado")

    admin = [Depends(autorizado)]

    # ---- API JSON
    @app.get("/admin/api/documentos", dependencies=admin, tags=["panel"])
    def api_documentos():
        return {"documentos": almacen.documentos()}

    async def _leer_subida(archivo: UploadFile) -> bytes:
        maximo = config.max_mb_archivo * 1024 * 1024
        datos = await archivo.read(maximo + 1)
        if len(datos) > maximo:
            raise HTTPException(413, f"El archivo supera {config.max_mb_archivo} MB")
        return datos

    @app.post("/admin/api/documentos", dependencies=admin, status_code=201, tags=["panel"])
    async def api_subir(archivo: UploadFile = File(...)):
        """Sube un PDF, .docx, .txt, .md o .html. Si ya hay uno con el mismo nombre, lo reemplaza."""
        datos = await _leer_subida(archivo)
        try:
            return biblioteca.cargar_archivo(archivo.filename or "documento", datos, reloj())
        except ErrorDocumento as e:
            raise HTTPException(422, str(e)) from None

    @app.post("/admin/api/web", dependencies=admin, status_code=201, tags=["panel"])
    def api_web(datos: WebEntrada):
        """Lee una página web (o el sitio entero con recorrer=true). Respeta robots.txt; no lee redes internas."""
        try:
            return biblioteca.cargar_web(datos.url, reloj(), datos.recorrer, min(datos.max_paginas,
                                                                                config.web_max_paginas))
        except ErrorDocumento as e:
            raise HTTPException(422, str(e)) from None

    @app.delete("/admin/api/documentos/{doc_id}", dependencies=admin, status_code=204, tags=["panel"])
    def api_borrar(doc_id: int):
        if not biblioteca.borrar(doc_id):
            raise HTTPException(404, "No existe ese documento")
        return Response(status_code=204)

    @app.get("/admin/api/sin-respuesta", dependencies=admin, tags=["panel"])
    def api_sin_respuesta(estado: str = Query("pendiente", pattern="^(pendiente|resuelta|descartada)$"),
                          limite: int = Query(100, ge=1, le=500)):
        return {"preguntas": almacen.sin_respuesta(estado, limite)}

    @app.post("/admin/api/sin-respuesta/{pid}/resolver", dependencies=admin, tags=["panel"])
    def api_resolver(pid: int, datos: ResolverEntrada):
        """El dueño escribe la respuesta: queda como documento 'Respuestas del equipo' y el bot ya la usa."""
        try:
            if not biblioteca.resolver_pregunta(pid, datos.respuesta, reloj()):
                raise HTTPException(404, "No existe esa pregunta")
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return {"ok": True}

    @app.post("/admin/api/sin-respuesta/{pid}/descartar", dependencies=admin, tags=["panel"])
    def api_descartar(pid: int):
        if not almacen.descartar(pid):
            raise HTTPException(404, "No existe esa pregunta")
        return {"ok": True}

    @app.get("/admin/api/sospechosos", dependencies=admin, tags=["panel"])
    def api_sospechosos():
        """Fragmentos que parecen inyección de prompt: no se usan hasta que el dueño los apruebe."""
        return {"fragmentos": almacen.fragmentos_sospechosos()}

    @app.post("/admin/api/sospechosos/{fid}/aprobar", dependencies=admin, tags=["panel"])
    def api_aprobar(fid: int):
        if not biblioteca.aprobar_fragmento(fid):
            raise HTTPException(404, "No existe ese fragmento en revisión")
        return {"ok": True}

    @app.delete("/admin/api/sospechosos/{fid}", dependencies=admin, status_code=204, tags=["panel"])
    def api_borrar_sospechoso(fid: int):
        if not biblioteca.borrar_fragmento(fid):
            raise HTTPException(404, "No existe ese fragmento")
        return Response(status_code=204)

    @app.get("/admin/api/preguntas", dependencies=admin, tags=["panel"])
    def api_preguntas(limite: int = Query(50, ge=1, le=500)):
        return {"preguntas": almacen.ultimas_preguntas(limite), "uso_ia": almacen.uso()}

    # ---- Panel HTML (formularios simples, sin JavaScript)
    def volver(aviso: str) -> RedirectResponse:
        return RedirectResponse(f"/admin?aviso={quote(aviso[:300])}", status_code=303)

    def fecha_local(texto: str | None) -> str:
        if not texto:
            return ""
        try:
            return datetime.fromisoformat(texto).astimezone(zona).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            return texto

    @app.get("/admin", response_class=HTMLResponse, dependencies=admin, include_in_schema=False)
    def panel(aviso: str = ""):
        e = html.escape
        pendientes = "".join(
            f"<tr><td>{e(p['pregunta'])}<br><small>{p['veces']} vez/veces · última: {e(fecha_local(p['ultima']))}"
            f" · {e(p['canal'])}</small></td><td>"
            f"<form method='post' action='/admin/sin-respuesta/{p['id']}/resolver'>"
            f"<textarea name='respuesta' required maxlength='4000' rows='2' placeholder='Respuesta para el bot'>"
            f"</textarea><button>Guardar respuesta</button></form>"
            f"<form method='post' action='/admin/sin-respuesta/{p['id']}/descartar'>"
            f"<button class='sec'>Descartar</button></form></td></tr>"
            for p in almacen.sin_respuesta("pendiente"))
        documentos = "".join(
            f"<tr><td>{e(d['nombre'])}</td><td>{e(d['origen'])}</td><td>{d['fragmentos']}</td>"
            f"<td>{'<b>' + str(d['sospechosos']) + '</b>' if d['sospechosos'] else '0'}</td>"
            f"<td>{e(fecha_local(d['creado']))}</td><td><form method='post' action='/admin/documentos/{d['id']}/borrar'>"
            f"<button class='sec'>Borrar</button></form></td></tr>" for d in almacen.documentos())
        sospechosos = "".join(
            f"<tr><td><small>{e(s['nombre'])}{', pág. ' + str(s['pagina']) if s['pagina'] else ''} · "
            f"{e(s['sospecha'])}</small><pre>{e(s['texto'][:800])}</pre></td><td>"
            f"<form method='post' action='/admin/sospechosos/{s['id']}/aprobar'><button class='sec'>Es contenido "
            f"normal: usarlo</button></form><form method='post' action='/admin/sospechosos/{s['id']}/borrar'>"
            f"<button>Borrar</button></form></td></tr>" for s in almacen.fragmentos_sospechosos())
        ultimas = "".join(
            f"<tr><td>{e(fecha_local(p['fecha']))}</td><td>{e(p['canal'])}</td><td>{e(p['pregunta'])}</td>"
            f"<td>{'sí' if p['sabe'] else '<b>no</b>'}</td><td>{e(p['respuesta'][:300])}</td></tr>"
            for p in almacen.ultimas_preguntas(30))
        uso = "".join(f"<li>{e(u['dia'])}: {u['tokens']} tokens en {u['llamadas']} respuestas</li>"
                      for u in almacen.uso(14))
        cuerpo = (
            (f"<p class='aviso'>{e(aviso)}</p>" if aviso else "")
            + f"<h2>Preguntas sin respuesta</h2><p>Lo que preguntaron y no estaba en los documentos. Escribí la "
              f"respuesta y el bot la usa desde ese momento.</p><table>{pendientes or '<tr><td>No hay pendientes.</td></tr>'}"
              f"</table><h2>Documentos</h2><form method='post' action='/admin/subir' enctype='multipart/form-data'>"
              f"<input type='file' name='archivo' required accept='.pdf,.docx,.txt,.md,.html,.htm'> "
              f"<button>Subir documento</button></form><form method='post' action='/admin/web'>"
              f"<input name='url' type='url' required placeholder='https://www.sitio.com/pagina' size='45'> "
              f"<label><input type='checkbox' name='recorrer' value='1'> todo el sitio</label> "
              f"<button>Leer página</button></form><table><tr><th>Nombre</th><th>Origen</th><th>Fragmentos</th>"
              f"<th>En revisión</th><th>Cargado</th><th></th></tr>{documentos or '<tr><td colspan=6>Sin documentos.</td></tr>'}"
              f"</table>"
            + (f"<h2>Fragmentos en revisión</h2><p>Parecen instrucciones para la IA (inyección de prompt). No se usan "
               f"hasta que los apruebes.</p><table>{sospechosos}</table>" if sospechosos else "")
            + f"<h2>Últimas preguntas</h2><table><tr><th>Fecha</th><th>Canal</th><th>Pregunta</th><th>Sabía</th>"
              f"<th>Respuesta</th></tr>{ultimas or '<tr><td colspan=5>Todavía no hay preguntas.</td></tr>'}</table>"
              f"<h2>Uso de la IA</h2><ul>{uso or '<li>Sin uso todavía</li>'}</ul>")
        return _pagina("Panel del chatbot", cuerpo)

    @app.post("/admin/subir", dependencies=admin, include_in_schema=False)
    async def form_subir(archivo: UploadFile = File(...)):
        datos = await _leer_subida(archivo)
        try:
            r = biblioteca.cargar_archivo(archivo.filename or "documento", datos, reloj())
        except ErrorDocumento as e:
            return volver(f"No se cargó: {e}")
        extra = f" ({r['sospechosos']} en revisión)" if r["sospechosos"] else ""
        return volver(f"Cargado {r['nombre']}: {r['fragmentos']} fragmentos{extra}.")

    @app.post("/admin/web", dependencies=admin, include_in_schema=False)
    def form_web(url: str = Form(..., max_length=2000), recorrer: str = Form("")):
        try:
            r = biblioteca.cargar_web(url, reloj(), recorrer == "1", config.web_max_paginas)
        except ErrorDocumento as e:
            return volver(f"No se cargó: {e}")
        return volver(f"Leídas {len(r['paginas'])} páginas" + (f", {len(r['errores'])} con error." if r["errores"] else "."))

    @app.post("/admin/documentos/{doc_id}/borrar", dependencies=admin, include_in_schema=False)
    def form_borrar(doc_id: int):
        return volver("Documento borrado." if biblioteca.borrar(doc_id) else "Ese documento ya no existe.")

    @app.post("/admin/sin-respuesta/{pid}/resolver", dependencies=admin, include_in_schema=False)
    def form_resolver(pid: int, respuesta: str = Form(..., max_length=4000)):
        try:
            ok = biblioteca.resolver_pregunta(pid, respuesta, reloj())
        except ValueError as e:
            return volver(str(e))
        return volver("Respuesta guardada: el bot ya la usa." if ok else "Esa pregunta ya no existe.")

    @app.post("/admin/sin-respuesta/{pid}/descartar", dependencies=admin, include_in_schema=False)
    def form_descartar(pid: int):
        return volver("Pregunta descartada." if almacen.descartar(pid) else "Esa pregunta ya no existe.")

    @app.post("/admin/sospechosos/{fid}/aprobar", dependencies=admin, include_in_schema=False)
    def form_aprobar(fid: int):
        return volver("Fragmento aprobado." if biblioteca.aprobar_fragmento(fid) else "Ese fragmento ya no existe.")

    @app.post("/admin/sospechosos/{fid}/borrar", dependencies=admin, include_in_schema=False)
    def form_borrar_sospechoso(fid: int):
        return volver("Fragmento borrado." if biblioteca.borrar_fragmento(fid) else "Ese fragmento ya no existe.")

    return app


def _pagina(titulo: str, cuerpo: str) -> str:
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(titulo)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1000px;margin:20px auto;padding:0 16px;color:#222}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px}}td,th{{border-bottom:1px solid #ddd;padding:6px;
text-align:left;vertical-align:top}}textarea{{width:100%;box-sizing:border-box}}form{{margin:4px 0}}
button{{padding:4px 10px;cursor:pointer}}button.sec{{background:#f3f3f3}}small{{color:#666}}
pre{{white-space:pre-wrap;background:#fff6e5;padding:6px}}.aviso{{background:#eef6ff;padding:8px 12px;
border-left:4px solid #1f6feb}}{ESTILO_BASE}</style></head><body><h1>{html.escape(titulo)}</h1>{cuerpo}</body></html>"""


def crear_app_por_defecto() -> FastAPI:
    """Punto de entrada: `uvicorn docbot.app:crear_app_por_defecto --factory`."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return crear_app()
    except (ErrorIA, ErrorEmbeddings, ValueError) as error:
        log.error("No se pudo arrancar: %s. Revisá el .env (PROVEEDOR_IA=falso sirve para probar sin clave).", error)
        raise SystemExit(1) from None
