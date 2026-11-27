"""Parte los bloques de un documento en fragmentos de tamaño parecido, con solapamiento.

Reglas:
- Un fragmento no mezcla secciones ni páginas distintas (así la cita "sección Envíos" o "pág. 2" es correcta).
- Se corta en párrafos; si un párrafo es más largo que el tamaño, en oraciones; y si una oración es enorme,
  en palabras. Nunca se corta una palabra por la mitad.
- Cada fragmento nuevo empieza repitiendo el final del anterior (SOLAPAMIENTO caracteres, en palabras enteras),
  para que una respuesta que cae justo en el corte no se pierda.
"""

import re
from dataclasses import dataclass

from .cargadores import Bloque


@dataclass(frozen=True)
class Fragmento:
    orden: int
    texto: str
    pagina: int | None
    seccion: str | None


def _partir_largo(texto: str, tamano: int) -> list[str]:
    """Parte un texto más largo que `tamano` en oraciones y, si hace falta, en palabras."""
    piezas: list[str] = []
    for oracion in re.split(r"(?<=[.!?;:])\s+", texto):
        if len(oracion) <= tamano:
            piezas.append(oracion)
            continue
        actual = ""
        palabras = []
        for palabra in oracion.split():
            # una "palabra" absurda (una URL gigante, una tabla sin espacios) se parte para no romper el tamaño
            palabras.extend(palabra[i:i + tamano] for i in range(0, len(palabra), tamano))
        for palabra in palabras:
            if actual and len(actual) + 1 + len(palabra) > tamano:
                piezas.append(actual)
                actual = palabra
            else:
                actual = f"{actual} {palabra}".strip()
        if actual:
            piezas.append(actual)
    return piezas


def _cola(texto: str, solapamiento: int) -> str:
    """Las últimas palabras de `texto` que entran en `solapamiento` caracteres."""
    if solapamiento <= 0:
        return ""
    palabras, cola = texto.split(), ""
    for palabra in reversed(palabras):
        if len(cola) + len(palabra) + 1 > solapamiento:
            break
        cola = f"{palabra} {cola}".strip()
    return cola


def fragmentar(bloques: list[Bloque], tamano: int = 900, solapamiento: int = 150) -> list[Fragmento]:
    fragmentos: list[Fragmento] = []
    # Agrupa bloques seguidos de la misma sección y la misma página (así la cita "pág. 2" es correcta)
    grupos: list[tuple[tuple[str | None, int | None], list[Bloque]]] = []
    for b in bloques:
        if grupos and grupos[-1][0] == (b.seccion, b.pagina):
            grupos[-1][1].append(b)
        else:
            grupos.append(((b.seccion, b.pagina), [b]))

    for (seccion, _pagina), grupo in grupos:
        # (texto, página, sigue_el_mismo_párrafo) de cada pieza que entra en un fragmento
        piezas: list[tuple[str, int | None, bool]] = []
        for b in grupo:
            if len(b.texto) <= tamano - solapamiento:
                piezas.append((b.texto, b.pagina, False))
            else:
                partes = _partir_largo(b.texto, tamano - solapamiento)
                piezas.extend((p, b.pagina, i > 0) for i, p in enumerate(partes))

        actual, pagina, solo_cola = "", None, False
        for texto, pag, sigue in piezas:
            if actual and len(actual) + 2 + len(texto) > tamano:
                if not solo_cola:
                    fragmentos.append(Fragmento(len(fragmentos), actual, pagina, seccion))
                cola = _cola(actual, solapamiento)
                actual, pagina, solo_cola = cola, pag, bool(cola)
                if not cola:
                    actual = ""
            if not actual:
                actual, pagina, solo_cola = texto, pag, False
            else:
                separador = " " if sigue else "\n\n"
                actual, solo_cola = f"{actual}{separador}{texto}", False
                pagina = pagina if pagina is not None else pag
        if actual and not solo_cola:
            fragmentos.append(Fragmento(len(fragmentos), actual, pagina, seccion))
    return fragmentos
