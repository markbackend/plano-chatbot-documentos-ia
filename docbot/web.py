"""Descarga páginas web del cliente de forma segura y las convierte en bloques de texto.

Seguridad (OWASP API7, SSRF): solo http/https, sin usuario/clave en la URL, el host se resuelve y se rechaza
cualquier IP que no sea pública (127.0.0.1, 10.x, 192.168.x, 169.254.169.254...), también en cada redirección.
Opcionalmente, solo dominios de una lista blanca. Tamaño y tiempo máximos. Respeta robots.txt.

Inyección de prompt: se descarta el texto oculto (display:none, hidden, aria-hidden...), que es donde suelen
esconderse instrucciones para la IA.
"""

import ipaddress
import logging
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from .cargadores import Bloque, ErrorDocumento, decodificar
from .texto import limpiar_espacios

log = logging.getLogger("docbot.web")

MAX_BYTES_PAGINA = 3 * 1024 * 1024
MAX_REDIRECCIONES = 5
TIPOS_TEXTO = ("text/html", "application/xhtml+xml", "text/plain")
_OCULTO = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])",
                     re.I)
# Clases de Tailwind, Bootstrap y WordPress que ocultan el texto (también sirven para esconder instrucciones)
_CLASES_OCULTAS = {"hidden", "d-none", "invisible", "hide", "sr-only", "visually-hidden", "screen-reader-text"}

Resolvedor = Callable[[str], list[str]]
_BLOQUES = ["h1", "h2", "h3", "h4", "p", "li", "td", "th", "dt", "dd", "pre", "blockquote", "figcaption", "caption",
            "div", "section", "article", "table", "ul", "ol"]


def resolver_dns(host: str) -> list[str]:
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})
    except socket.gaierror as e:
        raise ErrorDocumento(f"No existe el dominio {host}") from e


def url_segura(url: str, resolver: Resolvedor = resolver_dns, dominios: list[str] | None = None) -> str:
    """Devuelve la URL normalizada o tira ErrorDocumento si no se puede descargar sin riesgo."""
    url = (url or "").strip()
    partes = urlsplit(url)
    if partes.scheme not in ("http", "https"):
        raise ErrorDocumento("Solo se aceptan direcciones http:// o https://")
    if partes.username or partes.password:
        raise ErrorDocumento("La dirección no puede llevar usuario ni contraseña")
    host = (partes.hostname or "").lower().rstrip(".")
    if not host:
        raise ErrorDocumento("La dirección no tiene dominio")
    try:
        _ = partes.port  # puerto inválido -> ValueError
    except ValueError as e:
        raise ErrorDocumento("Puerto inválido") from e
    if dominios and not any(host == d or host.endswith("." + d) for d in dominios):
        raise ErrorDocumento(f"El dominio {host} no está en WEB_DOMINIOS_PERMITIDOS")
    try:
        ips = [host] if ipaddress.ip_address(host) else []
    except ValueError:
        ips = resolver(host)
    if not ips:
        raise ErrorDocumento(f"No se pudo resolver {host}")
    for ip in ips:
        direccion = ipaddress.ip_address(ip.split("%")[0])
        if getattr(direccion, "ipv4_mapped", None):
            direccion = direccion.ipv4_mapped
        if not direccion.is_global:
            raise ErrorDocumento(f"{host} apunta a una dirección interna ({ip}): no se descarga")
    return urldefrag(url)[0]


@dataclass(frozen=True)
class Pagina:
    url: str
    titulo: str
    bloques: list[Bloque]
    enlaces: list[str]


class LectorWeb:
    """Descarga páginas. Se le puede pasar un httpx.Client falso y un resolvedor de DNS para probar sin red."""

    def __init__(self, http: httpx.Client | None = None, resolver: Resolvedor = resolver_dns,
                 dominios: list[str] | None = None, user_agent: str = "DocBot/1.0", timeout: float = 15):
        self.http = http or httpx.Client(timeout=timeout)
        self.resolver = resolver
        self.dominios = dominios or []
        self.user_agent = user_agent
        self._robots: dict[str, RobotFileParser | None] = {}

    def _descargar(self, url: str) -> tuple[str, str, str]:
        """Devuelve (url_final, tipo, texto). Sigue redirecciones a mano para validar cada salto."""
        actual = url_segura(url, self.resolver, self.dominios)
        for _ in range(MAX_REDIRECCIONES + 1):
            try:
                with self.http.stream("GET", actual, headers={"User-Agent": self.user_agent},
                                      follow_redirects=False) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        actual = url_segura(urljoin(actual, r.headers["location"]), self.resolver, self.dominios)
                        continue
                    if r.status_code >= 400:
                        raise ErrorDocumento(f"La página respondió {r.status_code}")
                    tipo = r.headers.get("content-type", "text/html").split(";")[0].strip().lower()
                    if tipo not in TIPOS_TEXTO:
                        raise ErrorDocumento(f"La dirección no es una página de texto ({tipo})")
                    largo = r.headers.get("content-length")
                    if largo and largo.isdigit() and int(largo) > MAX_BYTES_PAGINA:
                        raise ErrorDocumento("La página es demasiado grande")
                    datos = bytearray()
                    for trozo in r.iter_bytes():
                        datos.extend(trozo)
                        if len(datos) > MAX_BYTES_PAGINA:
                            raise ErrorDocumento("La página es demasiado grande")
                    return actual, tipo, _decodificar_respuesta(bytes(datos), r.headers.get("content-type", ""))
            except httpx.HTTPError as e:
                raise ErrorDocumento(f"No se pudo descargar {actual} ({type(e).__name__})") from e
        raise ErrorDocumento("Demasiadas redirecciones")

    def permitido_por_robots(self, url: str) -> bool:
        partes = urlsplit(url)
        base = f"{partes.scheme}://{partes.netloc}"
        if base not in self._robots:
            parser: RobotFileParser | None = RobotFileParser()
            try:
                _, _, texto = self._descargar(base + "/robots.txt")
                parser.parse(texto.splitlines())
            except ErrorDocumento:
                parser = None  # sin robots.txt (404, error): se permite
            self._robots[base] = parser
        parser = self._robots[base]
        return parser is None or parser.can_fetch(self.user_agent, url)

    def leer_pagina(self, url: str) -> Pagina:
        url = url_segura(url, self.resolver, self.dominios)
        if not self.permitido_por_robots(url):
            raise ErrorDocumento("El robots.txt del sitio no permite leer esa página")
        final, tipo, texto = self._descargar(url)
        if tipo == "text/plain":
            from .cargadores import leer_markdown

            return Pagina(final, final, leer_markdown(texto), [])
        bloques, titulo, enlaces = html_a_bloques(texto)
        return Pagina(final, titulo or final, bloques, [urldefrag(urljoin(final, e))[0] for e in enlaces])

    def recorrer(self, inicio: str, max_paginas: int = 30) -> tuple[list[Pagina], list[str]]:
        """Lee la página de inicio y las enlazadas del mismo sitio (hasta max_paginas). Devuelve (páginas, errores)."""
        inicio = url_segura(inicio, self.resolver, self.dominios)
        host = urlsplit(inicio).hostname
        pendientes, vistas, paginas, errores = [inicio], {inicio}, [], []
        while pendientes and len(paginas) < max_paginas:
            url = pendientes.pop(0)
            try:
                pagina = self.leer_pagina(url)
            except ErrorDocumento as e:
                errores.append(f"{url}: {e}")
                continue
            paginas.append(pagina)
            for enlace in pagina.enlaces:
                partes = urlsplit(enlace)
                if (partes.scheme in ("http", "https") and partes.hostname == host and enlace not in vistas
                        and not re.search(r"\.(pdf|jpe?g|png|gif|webp|svg|zip|mp4|mp3|docx?|xlsx?)$", partes.path, re.I)):
                    vistas.add(enlace)
                    pendientes.append(enlace)
        return paginas, errores


def _decodificar_respuesta(datos: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type, re.I)
    if m:
        try:
            return datos.decode(m.group(1), errors="replace")
        except LookupError:
            pass
    return decodificar(datos)


def _es_oculto(etiqueta) -> bool:
    attrs = etiqueta.attrs or {}
    if "hidden" in attrs or str(attrs.get("aria-hidden", "")).lower() == "true":
        return True
    clases = attrs.get("class") or []
    if isinstance(clases, str):
        clases = clases.split()
    if _CLASES_OCULTAS & {c.lower() for c in clases}:
        return True
    if etiqueta.name == "input" and str(attrs.get("type", "")).lower() == "hidden":
        return True
    return bool(_OCULTO.search(str(attrs.get("style", ""))))


def html_a_bloques(html: str) -> tuple[list[Bloque], str, list[str]]:
    """HTML -> (bloques visibles, título, enlaces). Los h1-h4 definen la sección."""
    sopa = BeautifulSoup(html, "html.parser")
    titulo = " ".join((sopa.title.get_text(" ") if sopa.title else "").split())[:200]
    enlaces = [a.get("href") for a in sopa.find_all("a") if a.get("href")]
    for basura in sopa(["script", "style", "noscript", "template", "svg", "iframe", "object", "embed", "head",
                        "form", "button", "select"]):
        basura.decompose()
    for oculto in [e for e in sopa.find_all(True) if _es_oculto(e)]:
        if not oculto.decomposed:
            oculto.decompose()
    for comentario in sopa.find_all(string=lambda s: s.__class__.__name__ == "Comment"):
        comentario.extract()

    bloques: list[Bloque] = []
    seccion: str | None = None
    for el in sopa.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "th", "dt", "dd", "pre", "blockquote",
                             "figcaption", "caption", "div", "section", "article"]):
        if el.find_parent(["p", "li", "td", "th", "dd", "pre", "blockquote"]):
            continue  # ya se toma con el padre
        if el.name in ("div", "section", "article") and el.find(_BLOQUES):
            continue  # contenedor: se toman sus hijos
        texto = limpiar_espacios(el.get_text(" "))
        if not texto:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            seccion = texto[:200]
        else:
            bloques.append(Bloque(texto, None, seccion))
    if not bloques:  # página sin etiquetas de bloque (todo en divs): se toma el texto entero
        cuerpo = sopa.body or sopa
        texto = limpiar_espacios(cuerpo.get_text("\n"))
        bloques = [Bloque(p.strip(), None, None) for p in texto.split("\n") if len(p.strip()) > 2]
    return bloques, titulo, enlaces
