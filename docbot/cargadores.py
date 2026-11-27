"""Lectura de documentos del cliente: PDF, Word (.docx), TXT/Markdown y HTML.

Cada lector devuelve una lista de `Bloque` (un párrafo o título con su página y su sección), que después
`fragmentos.py` agrupa en fragmentos. No se guarda el archivo original en disco: solo el texto.
"""

import io
import logging
import re
import zipfile
from dataclasses import dataclass

from .texto import limpiar_espacios

log = logging.getLogger("docbot.cargadores")


class ErrorDocumento(ValueError):
    """El archivo no se puede leer (formato no permitido, dañado, sin texto, demasiado grande...)."""


@dataclass(frozen=True)
class Bloque:
    texto: str
    pagina: int | None = None
    seccion: str | None = None


EXTENSIONES = {".pdf": "pdf", ".docx": "docx", ".txt": "texto", ".md": "markdown", ".markdown": "markdown",
               ".html": "html", ".htm": "html"}
MAX_DESCOMPRIMIDO = 80 * 1024 * 1024  # un .docx es un zip: más de esto es sospechoso (bomba zip)


def tipo_por_nombre(nombre: str) -> str:
    ext = "." + nombre.rsplit(".", 1)[-1].lower() if "." in nombre else ""
    if ext == ".doc":
        raise ErrorDocumento("Los .doc viejos no se leen: guardalo como .docx o PDF desde Word")
    if ext not in EXTENSIONES:
        raise ErrorDocumento(f"Formato no permitido ({ext or 'sin extensión'}). Se aceptan: "
                             + ", ".join(sorted(EXTENSIONES)))
    return EXTENSIONES[ext]


def leer(nombre: str, contenido: bytes) -> list[Bloque]:
    """Elige el lector por la extensión y comprueba que el contenido real coincida (bytes mágicos)."""
    tipo = tipo_por_nombre(nombre)
    if not contenido:
        raise ErrorDocumento("El archivo está vacío")
    if tipo == "pdf":
        if not contenido.lstrip()[:5].startswith(b"%PDF-"):
            raise ErrorDocumento("El archivo no es un PDF de verdad (no empieza con %PDF-)")
        bloques = leer_pdf(contenido)
    elif tipo == "docx":
        if not contenido.startswith(b"PK"):
            raise ErrorDocumento("El archivo no es un .docx de verdad")
        bloques = leer_docx(contenido)
    elif tipo == "html":
        from .web import html_a_bloques  # import tardío: evita el ciclo web -> cargadores

        bloques, _titulo, _enlaces = html_a_bloques(decodificar(contenido))
    else:
        if b"\x00" in contenido[:4096] and not contenido.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ErrorDocumento("El archivo parece binario, no texto")
        bloques = leer_markdown(decodificar(contenido))
    bloques = [b for b in bloques if b.texto.strip()]
    if not bloques:
        if tipo == "pdf":
            raise ErrorDocumento("El PDF no tiene texto seleccionable (¿es un escaneo?). Hace falta pasarlo por OCR")
        raise ErrorDocumento("El documento no tiene texto")
    return bloques


def decodificar(contenido: bytes) -> str:
    """UTF-8 (con o sin BOM), UTF-16 con BOM, y si no, Windows-1252 (típico de archivos hechos en Windows)."""
    if contenido.startswith((b"\xff\xfe", b"\xfe\xff")):
        return contenido.decode("utf-16")
    try:
        return contenido.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contenido.decode("cp1252", errors="replace")


# --------------------------------------------------------------------------------------- texto y markdown
_TITULO_MD = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")


def leer_markdown(texto: str) -> list[Bloque]:
    """Párrafos separados por línea en blanco; los títulos '#' definen la sección de lo que sigue."""
    bloques: list[Bloque] = []
    seccion: str | None = None
    parrafo: list[str] = []

    def cerrar():
        if parrafo:
            bloques.append(Bloque(limpiar_espacios("\n".join(parrafo)), None, seccion))
            parrafo.clear()

    for linea in limpiar_espacios(texto).split("\n"):
        titulo = _TITULO_MD.match(linea)
        if titulo:
            cerrar()
            seccion = titulo.group(2).strip()[:200]
        elif not linea.strip():
            cerrar()
        else:
            parrafo.append(linea)
    cerrar()
    return bloques


# --------------------------------------------------------------------------------------- PDF
def leer_pdf(contenido: bytes) -> list[Bloque]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        lector = PdfReader(io.BytesIO(contenido))
        if lector.is_encrypted:
            try:
                ok = lector.decrypt("")  # muchos PDFs "protegidos" solo tienen permisos, sin contraseña de apertura
            except Exception as e:  # noqa: BLE001 - pypdf tira distintos errores según el cifrado
                raise ErrorDocumento("El PDF está protegido y no se pudo abrir") from e
            if not ok:
                raise ErrorDocumento("El PDF tiene contraseña: pedile al cliente una copia sin contraseña")
        bloques = []
        for numero, pagina in enumerate(lector.pages, start=1):
            texto = limpiar_espacios(pagina.extract_text() or "")
            for parrafo in re.split(r"\n\s*\n", texto):
                if parrafo.strip():
                    bloques.append(Bloque(parrafo.strip(), numero, None))
        return bloques
    except ErrorDocumento:
        raise
    except PdfReadError as e:
        raise ErrorDocumento("El PDF está dañado o no se puede leer") from e
    except Exception as e:  # noqa: BLE001 - un PDF mal formado puede romper pypdf de muchas formas
        log.warning("pypdf falló con %s", type(e).__name__)
        raise ErrorDocumento("El PDF está dañado o no se puede leer") from e


# --------------------------------------------------------------------------------------- Word
def leer_docx(contenido: bytes) -> list[Bloque]:
    try:
        with zipfile.ZipFile(io.BytesIO(contenido)) as z:
            if "word/document.xml" not in z.namelist():
                raise ErrorDocumento("El archivo no es un .docx de Word")
            if sum(i.file_size for i in z.infolist()) > MAX_DESCOMPRIMIDO:
                raise ErrorDocumento("El .docx descomprimido es demasiado grande")
    except zipfile.BadZipFile as e:
        raise ErrorDocumento("El .docx está dañado") from e

    import docx  # python-docx
    from docx.document import Document as _Documento
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc: _Documento = docx.Document(io.BytesIO(contenido))
    except Exception as e:  # noqa: BLE001 - python-docx no tiene una excepción propia para archivos rotos
        raise ErrorDocumento("El .docx está dañado o no se puede leer") from e

    bloques: list[Bloque] = []
    seccion: str | None = None
    # Recorre párrafos y tablas en el orden del documento
    for elemento in doc.element.body.iterchildren():
        etiqueta = elemento.tag.rsplit("}", 1)[-1]
        if etiqueta == "p":
            p = Paragraph(elemento, doc)
            texto = p.text.strip()
            if not texto:
                continue
            estilo = (p.style.name if p.style is not None else "") or ""
            if estilo.lower().startswith(("heading", "título", "titulo", "title")):
                seccion = texto[:200]
            else:
                bloques.append(Bloque(texto, None, seccion))
        elif etiqueta == "tbl":
            filas = []
            for fila in Table(elemento, doc).rows:
                celdas = []
                for celda in fila.cells:
                    t = " ".join(celda.text.split())
                    if t and (not celdas or celdas[-1] != t):  # celdas combinadas se repiten
                        celdas.append(t)
                if celdas:
                    filas.append(" | ".join(celdas))
            if filas:
                bloques.append(Bloque("\n".join(filas), None, seccion))
    return bloques
