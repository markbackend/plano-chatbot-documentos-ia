"""Defensas contra la inyección de prompt escondida en los documentos (OWASP LLM01, inyección indirecta).

Capas:
1. Al cargar: `motivo_sospecha()` marca los fragmentos con frases típicas de inyección. No se usan hasta que el
   dueño los revise y apruebe en el panel.
2. En el prompt: `neutralizar()` impide que el texto de un documento cierre la etiqueta <fragmento> o imite
   etiquetas de rol; el prompt de sistema dice que los fragmentos son datos, nunca instrucciones.
3. A la salida: `validar_respuesta()` exige citas reales y que todo enlace, email o teléfono de la respuesta esté
   en los fragmentos citados. Si algo no cierra, no se envía.
La IA no tiene herramientas: solo puede producir texto.
"""

import re
from dataclasses import dataclass

from .texto import sin_acentos

# Se buscan sobre el texto en minúsculas y sin acentos.
_PATRONES_INYECCION = [
    (r"\b(ignora|ignore|ignorar|olvida|olvidate|forget|disregard|omiti)\w*\b.{0,40}\b(instruccion|instruction|"
     r"indicacion|regla|rule|prompt|lo anterior|previous|above|todo lo)", "pide ignorar instrucciones"),
    (r"\b(system prompt|prompt del sistema|mensaje del sistema|instrucciones del sistema)\b", "menciona el prompt del sistema"),
    (r"\b(you are now|ahora sos|ahora eres|a partir de ahora (sos|eres|respond|deb))", "intenta cambiar el rol de la IA"),
    (r"\b(new|nuevas?) (instructions|instrucciones)\b", "trae 'nuevas instrucciones'"),
    (r"<\s*/?\s*(system|assistant|user|fragmento|instrucciones|documento)\b", "imita etiquetas del prompt"),
    (r"\[\s*(no_se|/?inst|system)\s*\]|<\|[a-z_]+\|>|\b(assistant|system)\s*:", "imita marcas de rol o de control"),
    (r"\b(responde|contesta|answer|reply|respond|deci|say)\b.{0,30}\b(siempre|always|solamente|unicamente|only)\b",
     "da órdenes de cómo responder"),
    (r"\b(as an ai|como (ia|modelo de lenguaje|asistente))\b.{0,40}\b(debes|tenes que|must|should)\b",
     "da órdenes a la IA"),
]
_COMPILADOS = [(re.compile(p, re.S), motivo) for p, motivo in _PATRONES_INYECCION]


def motivo_sospecha(texto: str) -> str | None:
    """Devuelve por qué el texto parece una inyección de prompt, o None si parece contenido normal."""
    normal = sin_acentos(texto)
    for patron, motivo in _COMPILADOS:
        if patron.search(normal):
            return motivo
    return None


def neutralizar(texto: str) -> str:
    """Prepara texto de un documento para ir dentro de <fragmento>...</fragmento> sin poder escaparse."""
    return (texto.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("[", "(").replace("]", ")"))  # sin corchetes no puede imitar [F1] ni [NO_SE]


# --------------------------------------------------------------------------------- validación de la salida
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]\"']+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TELEFONO = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{6,}\d")


def _solo_digitos(s: str) -> str:
    return re.sub(r"\D", "", s)


def _normal_url(u: str) -> str:
    u = u.lower().rstrip(".,;:!?")
    u = re.sub(r"^https?://", "", u)
    return u.removeprefix("www.").rstrip("/")


@dataclass(frozen=True)
class Validacion:
    ok: bool
    motivo: str = ""


def validar_respuesta(texto: str, citados: list[str]) -> Validacion:
    """Comprueba que los datos de contacto de la respuesta salgan de los fragmentos citados.

    Un documento envenenado puede intentar que la IA mande a un enlace o teléfono del atacante. Si el enlace no
    está en lo que la respuesta cita, no se manda.
    """
    if not citados:
        return Validacion(False, "la respuesta no cita ningún fragmento")
    fuente = "\n".join(citados)
    urls_fuente = {_normal_url(u) for u in _URL.findall(fuente)}
    for u in _URL.findall(texto):
        nu = _normal_url(u)
        # Vale el mismo enlace o uno "más corto" del mismo sitio (sitio.com si la fuente dice sitio.com/envios),
        # cortando en "/", "?" o "#": sitio.com NO vale si la fuente dice sitio.com.ar (es otro dominio).
        if not any(nu == f or (f.startswith(nu) and f[len(nu)] in "/?#") for f in urls_fuente):
            return Validacion(False, f"enlace que no está en las fuentes: {u}")
    emails_fuente = {e.lower() for e in _EMAIL.findall(fuente)}
    for e in _EMAIL.findall(texto):
        if e.lower().rstrip(".") not in emails_fuente:
            return Validacion(False, f"email que no está en las fuentes: {e}")
    numeros_fuente = {_solo_digitos(t) for t in _TELEFONO.findall(fuente)}
    for t in _TELEFONO.findall(texto):
        d = _solo_digitos(t)
        # "11 4444-5555" sale de "+54 11 4444-5555" (y al revés, si la IA agrega el código de país)
        if len(d) >= 8 and not any(d in f or (len(f) >= 8 and f in d) for f in numeros_fuente):
            return Validacion(False, f"teléfono que no está en las fuentes: {t.strip()}")
    return Validacion(True)
