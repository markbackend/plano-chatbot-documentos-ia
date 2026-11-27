"""Lógica de respuesta: buscar fragmentos -> preguntarle a la IA -> validar -> responder con fuentes.

Si no hay fragmentos relevantes, la IA dice que no sabe, o la respuesta no pasa la validación, se responde
"no sé" y la pregunta queda en el panel de preguntas sin respuesta para que el dueño la complete.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .almacen import Almacen
from .buscador import Buscador, Resultado
from .ia import MARCA_NO_SE, ErrorIA, FragmentoPrompt, Proveedor
from .seguridad import validar_respuesta
from .texto import clave_pregunta, sin_acentos, tokens

log = logging.getLogger("docbot.chat")

PROMPT_SISTEMA = (Path(__file__).parent / "prompt_sistema.md").read_text(encoding="utf-8")

MENSAJES = {
    "no_se": "No tengo esa información en los documentos de {negocio}. Dejé tu consulta registrada para que el "
             "equipo la complete.",
    "respaldo": "Ahora no puedo responder. Probá de nuevo en unos minutos o contactá al equipo de {negocio}.",
    "limite": "Hiciste muchas preguntas seguidas. Probá de nuevo en un rato.",
    "saludo": "Hola, soy el asistente de {negocio}. Preguntame lo que necesites y te respondo con nuestra "
              "información.",
    "gracias": "De nada. Si tenés otra consulta, escribime.",
}
_SALUDOS = {"hola", "buenas", "buen dia", "buenos dias", "buenas tardes", "buenas noches", "hi", "hello", "hey",
            "ola", "que tal", "hola que tal", "holis"}
_GRACIAS = {"gracias", "muchas gracias", "mil gracias", "genial gracias", "ok gracias", "perfecto gracias",
            "thanks", "thank you", "obrigado", "obrigada", "listo gracias", "dale gracias"}
_CITA = re.compile(r"\[\s*(F\d+(?:\s*[,;y]\s*F\d+)*)\s*\]", re.I)


class LimiteExcedido(Exception):
    pass


@dataclass
class Respuesta:
    texto: str
    sabe: bool
    fuentes: list[dict] = field(default_factory=list)
    tokens: int = 0
    motivo: str = ""  # por qué no se respondió (para el log y el panel)

    def como_dict(self) -> dict:
        return {"respuesta": self.texto, "sabe": self.sabe, "fuentes": self.fuentes}


def describir_fuente(f: dict) -> str:
    if f.get("origen") == "respuestas":
        return "Respuestas del equipo"
    partes = [f["nombre"]]
    if f.get("pagina"):
        partes.append(f"pág. {f['pagina']}")
    if f.get("seccion"):
        partes.append(f["seccion"])
    return ", ".join(partes)


def extraer_citas(texto: str) -> tuple[str, list[str]]:
    """Saca las marcas [F1], [F1, F3] del texto y devuelve (texto limpio, etiquetas en orden sin repetir)."""
    etiquetas: list[str] = []
    for m in _CITA.finditer(texto):
        for e in re.findall(r"F\d+", m.group(1), re.I):
            e = e.upper()
            if e not in etiquetas:
                etiquetas.append(e)
    limpio = _CITA.sub("", texto)
    limpio = re.sub(r"[ \t]+([.,;:!?])", r"\1", limpio)
    return re.sub(r"[ \t]{2,}", " ", limpio).strip(), etiquetas


def _con_negocio(texto: str, negocio: str) -> str:
    """Pone el nombre del negocio cuidando la contracción: 'de el negocio' -> 'del negocio'."""
    if negocio.startswith("el "):
        resto = negocio[3:]
        texto = re.sub(r"\b([Dd]e|[Aa]) \{negocio\}", lambda m: f"{m.group(1)}l {resto}", texto)
    return texto.replace("{negocio}", negocio)


class Asistente:
    def __init__(self, almacen: Almacen, buscador: Buscador, ia: Proveedor, *, negocio: str = "el negocio",
                 fragmentos_por_respuesta: int = 5, max_tokens: int = 400, tope_tokens_dia: int = 0,
                 max_preguntas_hora: int = 0, max_largo_pregunta: int = 500, historial_mensajes: int = 6,
                 zona_horaria: str = "America/Argentina/Buenos_Aires", prompt: str = PROMPT_SISTEMA):
        self.almacen, self.buscador, self.ia = almacen, buscador, ia
        self.negocio = negocio
        self.k = fragmentos_por_respuesta
        self.max_tokens = max_tokens
        self.tope_tokens_dia = tope_tokens_dia
        self.max_preguntas_hora = max_preguntas_hora
        self.max_largo = max_largo_pregunta
        self.historial_mensajes = historial_mensajes
        self.zona = ZoneInfo(zona_horaria)
        self.sistema = _con_negocio(prompt, negocio)

    @classmethod
    def desde_config(cls, config, almacen, buscador, ia) -> "Asistente":
        return cls(almacen, buscador, ia, negocio=config.nombre_negocio,
                   fragmentos_por_respuesta=config.fragmentos_por_respuesta, max_tokens=config.max_tokens_respuesta,
                   tope_tokens_dia=config.tope_tokens_dia, max_preguntas_hora=config.max_preguntas_hora,
                   max_largo_pregunta=config.max_largo_pregunta, historial_mensajes=config.historial_mensajes,
                   zona_horaria=config.zona_horaria)

    def _msg(self, clave: str) -> str:
        return _con_negocio(MENSAJES[clave], self.negocio)

    def preguntar(self, pregunta: str, canal: str, sesion: str, ahora: datetime,
                  visitante: str | None = None) -> Respuesta:
        """Responde una pregunta. `sesion` agrupa la conversación (historial); `visitante` (IP o teléfono) se usa
        para el límite por hora. `ahora` tiene que tener zona horaria. Tira ValueError si la pregunta es inválida
        y LimiteExcedido si el visitante superó el máximo por hora."""
        visitante = visitante or sesion
        pregunta = " ".join((pregunta or "").split())
        if not pregunta:
            raise ValueError("La pregunta está vacía")
        if len(pregunta) > self.max_largo:
            raise ValueError(f"La pregunta es demasiado larga (máximo {self.max_largo} caracteres)")
        if self.max_preguntas_hora and self.almacen.preguntas_desde(visitante, ahora - timedelta(hours=1)) \
                >= self.max_preguntas_hora:
            raise LimiteExcedido(self._msg("limite"))

        respuesta = self._responder(pregunta, sesion, ahora)
        if not respuesta.sabe and respuesta.motivo != "respaldo":
            self.almacen.registrar_sin_respuesta(clave_pregunta(pregunta), pregunta, canal, ahora)
        if respuesta.motivo and respuesta.motivo not in ("sin fragmentos",):
            log.info("Sin respuesta para %r (%s)", pregunta[:80], respuesta.motivo)
        self.almacen.registrar_pregunta(canal, sesion, visitante, pregunta, respuesta.texto, respuesta.sabe,
                                        respuesta.fuentes, respuesta.tokens, ahora)
        return respuesta

    def _responder(self, pregunta: str, sesion: str, ahora: datetime) -> Respuesta:
        normal = " ".join(re.findall(r"[a-z]+", sin_acentos(pregunta)))
        if normal in _SALUDOS:
            return Respuesta(self._msg("saludo"), True)
        if normal in _GRACIAS:
            return Respuesta(self._msg("gracias"), True)

        historial = self.almacen.historial(sesion, self.historial_mensajes)
        consulta = pregunta
        if historial and len(tokens(pregunta)) < 3:
            # "¿y a Córdoba?" se entiende con la pregunta anterior
            consulta = f"{historial[-1]['pregunta']} {pregunta}"
        resultados = self.buscador.buscar(consulta, k=self.k)
        if not resultados:
            return Respuesta(self._msg("no_se"), False, motivo="sin fragmentos")

        dia = ahora.astimezone(self.zona).date().isoformat()
        if self.tope_tokens_dia and self.almacen.uso_del_dia(dia) >= self.tope_tokens_dia:
            log.warning("Tope diario de tokens alcanzado (%s)", self.tope_tokens_dia)
            return Respuesta(self._msg("respaldo"), False, motivo="respaldo")

        por_etiqueta = {f"F{i}": r for i, r in enumerate(resultados, start=1)}
        fragmentos = [FragmentoPrompt(e, describir_fuente(r.fragmento), r.fragmento["texto"])
                      for e, r in por_etiqueta.items()]
        mensajes_previos = []
        for h in historial:
            mensajes_previos += [{"role": "user", "content": h["pregunta"]},
                                 {"role": "assistant", "content": h["respuesta"]}]
        try:
            salida = self.ia.responder(self.sistema, mensajes_previos, pregunta, fragmentos, self.max_tokens)
        except ErrorIA as e:
            log.error("La IA no respondió: %s", e)
            return Respuesta(self._msg("respaldo"), False, motivo="respaldo")
        self.almacen.sumar_uso(dia, salida.tokens)

        if MARCA_NO_SE in salida.texto.upper().replace(" ", ""):
            return Respuesta(self._msg("no_se"), False, tokens=salida.tokens, motivo="la IA no lo encontró")
        texto, etiquetas = extraer_citas(salida.texto)
        citados = [por_etiqueta[e] for e in etiquetas if e in por_etiqueta]
        if len(citados) != len(etiquetas):
            # Citar algo que no se le dio es señal de que inventó (o de que un documento la manipuló)
            log.warning("Respuesta descartada (cita fragmentos que no existen: %s): %r", etiquetas, salida.texto[:200])
            return Respuesta(self._msg("no_se"), False, tokens=salida.tokens,
                             motivo="respuesta descartada: cita fragmentos que no existen")
        validacion = validar_respuesta(texto, [r.fragmento["texto"] for r in citados])
        if not validacion.ok or not texto:
            log.warning("Respuesta descartada (%s): %r", validacion.motivo or "vacía", salida.texto[:200])
            return Respuesta(self._msg("no_se"), False, tokens=salida.tokens,
                             motivo=f"respuesta descartada: {validacion.motivo or 'vacía'}")
        return Respuesta(texto, True, [self._fuente(r) for r in citados], salida.tokens)

    @staticmethod
    def _fuente(r: Resultado) -> dict:
        f = r.fragmento
        return {"documento": describir_fuente(f) if f.get("origen") == "respuestas" else f["nombre"],
                "pagina": f.get("pagina"), "seccion": f.get("seccion"), "url": f.get("url"),
                "extracto": " ".join(f["texto"].split())[:240]}
