"""Proveedores de IA: Anthropic (Claude), OpenAI (o compatible) y uno falso para pruebas y demo.

Adaptado del plano-chatbot-ia-whatsapp. Todos cumplen la misma interfaz:

    responder(sistema, historial, pregunta, fragmentos, max_tokens) -> RespuestaIA

Los fragmentos se marcan F1, F2... y la IA cita con [F1]. Con Anthropic se puede usar además el bloque nativo
`search_result` con citas (ANTHROPIC_CITAS_NATIVAS=1): las citas que devuelve se convierten a marcas [Fn] para
que el resto del sistema las trate igual.
"""

import html
import logging
import re
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from .seguridad import neutralizar
from .texto import tokens

log = logging.getLogger("docbot.ia")

MARCA_NO_SE = "[NO_SE]"
REINTENTABLES = {408, 409, 429, 500, 502, 503, 504, 529}


class ErrorIA(RuntimeError):
    """La IA no pudo contestar (sin clave, sin conexión, error de la API, respuesta vacía...)."""


@dataclass(frozen=True)
class FragmentoPrompt:
    etiqueta: str   # F1, F2...
    fuente: str     # "Lista de precios.pdf, pág. 2"
    texto: str      # texto original del documento (se neutraliza al armar el prompt)


@dataclass(frozen=True)
class RespuestaIA:
    texto: str
    tokens_entrada: int = 0
    tokens_salida: int = 0

    @property
    def tokens(self) -> int:
        return self.tokens_entrada + self.tokens_salida


class Proveedor(Protocol):
    nombre: str

    def responder(self, sistema: str, historial: list[dict], pregunta: str,
                  fragmentos: list[FragmentoPrompt], max_tokens: int) -> RespuestaIA: ...


def contexto_en_texto(fragmentos: list[FragmentoPrompt]) -> str:
    partes = [f'<fragmento id="{f.etiqueta}" fuente="{neutralizar(f.fuente).replace(chr(34), chr(39))}">\n'
              f"{neutralizar(f.texto)}\n</fragmento>" for f in fragmentos]
    return "<fragmentos>\n" + "\n".join(partes) + "\n</fragmentos>"


def mensaje_usuario(pregunta: str, fragmentos: list[FragmentoPrompt]) -> str:
    return (f"{contexto_en_texto(fragmentos)}\n\nPregunta del visitante (respondé solo con los fragmentos de arriba):"
            f"\n<pregunta>\n{neutralizar(pregunta)}\n</pregunta>")


def armar_mensajes(historial: list[dict], ultimo: object) -> list[dict]:
    """Historial (user/assistant alternados, empezando por user) + el mensaje actual."""
    mensajes: list[dict] = []
    for m in historial:
        texto = (m.get("content") or "").strip()
        if not texto or m.get("role") not in ("user", "assistant"):
            continue
        if mensajes and mensajes[-1]["role"] == m["role"]:
            mensajes[-1] = {"role": m["role"], "content": mensajes[-1]["content"] + "\n" + texto}
        else:
            mensajes.append({"role": m["role"], "content": texto})
    while mensajes and mensajes[0]["role"] != "user":
        mensajes.pop(0)
    if mensajes and mensajes[-1]["role"] == "user":
        mensajes.pop()  # quedaría user-user: se descarta el suelto
    mensajes.append({"role": "user", "content": ultimo})
    return mensajes


def _post_con_reintento(http: httpx.Client, url: str, cuerpo: dict, encabezados: dict, servicio: str) -> dict:
    """POST con un reintento si la API está saturada. Convierte cualquier falla en ErrorIA."""
    for intento in range(2):
        try:
            r = http.post(url, json=cuerpo, headers=encabezados)
        except httpx.HTTPError as e:
            if intento == 0:
                log.warning("%s: error de conexión (%s), reintento", servicio, type(e).__name__)
                continue
            raise ErrorIA(f"{servicio}: no se pudo conectar ({type(e).__name__})") from e
        if r.status_code < 400:
            try:
                return r.json()
            except ValueError as e:
                raise ErrorIA(f"{servicio}: respuesta que no es JSON") from e
        if r.status_code in REINTENTABLES and intento == 0 and r.headers.get("x-should-retry") != "false":
            try:
                espera = min(float(r.headers.get("retry-after", "1") or 1), 5)
            except ValueError:
                espera = 1
            log.warning("%s respondió %s, reintento en %.0fs", servicio, r.status_code, espera)
            time.sleep(espera)
            continue
        raise ErrorIA(f"{servicio} respondió {r.status_code}: {r.text[:300]}")
    raise ErrorIA(f"{servicio}: sin respuesta")


class ProveedorAnthropic:
    """Claude por la Messages API (https://platform.claude.com/docs), con httpx directo."""

    nombre = "anthropic"

    def __init__(self, api_key: str, modelo: str = "claude-haiku-5-5", url: str = "https://api.anthropic.com",
                 http: httpx.Client | None = None, timeout: float = 25, version: str = "2023-06-01",
                 citas_nativas: bool = False):
        if not api_key:
            raise ErrorIA("Falta ANTHROPIC_API_KEY")
        self.modelo = modelo
        self.citas_nativas = citas_nativas
        self.url = url.rstrip("/") + "/v1/messages"
        self.http = http or httpx.Client(timeout=timeout)
        self.encabezados = {"x-api-key": api_key, "anthropic-version": version, "content-type": "application/json"}

    def _contenido(self, pregunta: str, fragmentos: list[FragmentoPrompt]) -> object:
        if not self.citas_nativas:
            return mensaje_usuario(pregunta, fragmentos)
        bloques: list[dict] = [{
            "type": "search_result", "source": f.etiqueta, "title": f.fuente[:300],
            "content": [{"type": "text", "text": f.texto}], "citations": {"enabled": True},
        } for f in fragmentos]
        bloques.append({"type": "text", "text": f"Pregunta del visitante (respondé solo con los resultados de "
                                                f"arriba):\n<pregunta>\n{neutralizar(pregunta)}\n</pregunta>"})
        return bloques

    def responder(self, sistema, historial, pregunta, fragmentos, max_tokens) -> RespuestaIA:
        cuerpo = {"model": self.modelo, "max_tokens": max_tokens, "system": sistema,
                  "messages": armar_mensajes(historial, self._contenido(pregunta, fragmentos))}
        datos = _post_con_reintento(self.http, self.url, cuerpo, self.encabezados, "Anthropic")
        partes = []
        for bloque in datos.get("content") or []:
            if bloque.get("type") != "text":
                continue
            texto = bloque.get("text", "")
            citas = []
            for c in bloque.get("citations") or []:
                indice = c.get("search_result_index")
                if c.get("type") == "search_result_location" and isinstance(indice, int) and 0 <= indice < len(fragmentos):
                    marca = f"[{fragmentos[indice].etiqueta}]"
                    if marca not in citas:
                        citas.append(marca)
            partes.append(texto + (" " + " ".join(citas) if citas else ""))
        texto = "".join(partes).strip()
        if not texto:
            raise ErrorIA(f"Anthropic devolvió una respuesta vacía (stop_reason={datos.get('stop_reason')})")
        uso = datos.get("usage") or {}
        return RespuestaIA(texto, int(uso.get("input_tokens", 0) or 0), int(uso.get("output_tokens", 0) or 0))


class ProveedorOpenAI:
    """Modelos de OpenAI (o compatibles, como OpenRouter o un servidor local) por Chat Completions."""

    nombre = "openai"

    def __init__(self, api_key: str, modelo: str = "gpt-4.1-mini", url: str = "https://api.openai.com",
                 http: httpx.Client | None = None, timeout: float = 25):
        if not api_key:
            raise ErrorIA("Falta OPENAI_API_KEY")
        self.modelo = modelo
        self.url = url.rstrip("/") + "/v1/chat/completions"
        self.http = http or httpx.Client(timeout=timeout)
        self.encabezados = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}

    def responder(self, sistema, historial, pregunta, fragmentos, max_tokens) -> RespuestaIA:
        mensajes = armar_mensajes(historial, mensaje_usuario(pregunta, fragmentos))
        cuerpo = {"model": self.modelo, "max_completion_tokens": max_tokens,
                  "messages": [{"role": "system", "content": sistema}, *mensajes]}
        datos = _post_con_reintento(self.http, self.url, cuerpo, self.encabezados, "OpenAI")
        try:
            texto = (datos["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise ErrorIA("OpenAI devolvió un formato inesperado") from e
        if not texto:
            raise ErrorIA("OpenAI devolvió una respuesta vacía")
        uso = datos.get("usage") or {}
        return RespuestaIA(texto, int(uso.get("prompt_tokens", 0) or 0), int(uso.get("completion_tokens", 0) or 0))


class ProveedorFalso:
    """IA de mentira para pruebas y demo: no usa internet ni claves.

    Elige el fragmento que más palabras comparte con la pregunta y responde con sus primeras oraciones, citándolo.
    Si ninguno comparte palabras, responde [NO_SE] (como debería hacer la IA real). No redacta ni resume.
    """

    nombre = "falso"

    def __init__(self, falla: bool = False):
        self.falla = falla
        self.llamadas: list[dict] = []

    def responder(self, sistema, historial, pregunta, fragmentos, max_tokens) -> RespuestaIA:
        self.llamadas.append({"sistema": sistema, "historial": historial, "pregunta": pregunta,
                              "fragmentos": fragmentos, "max_tokens": max_tokens})
        if self.falla:
            raise ErrorIA("IA falsa configurada para fallar")
        buscadas = set(tokens(pregunta))
        mejor, puntos = None, 0
        for f in fragmentos:
            coincidencias = len(buscadas & set(tokens(f.texto)))
            if coincidencias > puntos:
                mejor, puntos = f, coincidencias
        if mejor is None:
            texto = f"{MARCA_NO_SE} No encontré eso en la información que tengo."
        else:
            # Las 2 oraciones del fragmento que más palabras comparten con la pregunta, en su orden original
            oraciones = [o.strip() for o in re.split(r"(?<=\w\w\w[.!?])\s+|\n+", html.unescape(mejor.texto)) if o.strip()]
            puntajes = [(len(buscadas & set(tokens(o))), i) for i, o in enumerate(oraciones)]
            elegidas = sorted(i for p, i in sorted(puntajes, key=lambda x: (-x[0], x[1]))[:2] if p > 0)
            extracto = " ".join(" ".join(oraciones[i].split()) for i in elegidas) or oraciones[0]
            texto = f"{extracto[:400]} [{mejor.etiqueta}]"
        largo_prompt = len(sistema) + sum(len(f.texto) for f in fragmentos) + len(pregunta)
        return RespuestaIA(texto, tokens_entrada=largo_prompt // 4, tokens_salida=len(texto) // 4)


def crear_proveedor(config, http: httpx.Client | None = None) -> Proveedor:
    if config.proveedor_ia == "falso":
        return ProveedorFalso()
    if config.proveedor_ia == "openai":
        return ProveedorOpenAI(config.openai_api_key, config.openai_modelo, config.openai_url, http, config.timeout_ia)
    return ProveedorAnthropic(config.anthropic_api_key, config.anthropic_modelo, config.anthropic_url, http,
                              config.timeout_ia, config.anthropic_version, config.anthropic_citas_nativas)
