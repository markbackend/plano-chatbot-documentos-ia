import io
import zipfile

import pytest

from conftest import EJEMPLOS
from docbot.biblioteca import nombre_seguro
from docbot.cargadores import ErrorDocumento, leer
from docbot.fragmentos import fragmentar
from ejemplos.crear_ejemplos import pdf_con_texto


def test_pdf_lee_texto_con_acentos_y_paginas():
    bloques = leer("precios.pdf", pdf_con_texto([["Mesa de comedor: $ 485.000"], ["Garantía de 12 meses. Ñandú."]]))
    assert bloques[0].pagina == 1 and "485.000" in bloques[0].texto
    assert bloques[-1].pagina == 2 and "Garantía" in bloques[-1].texto and "Ñandú" in bloques[-1].texto


def test_pdf_de_ejemplo_real():
    texto = " ".join(b.texto for b in leer("lista.pdf", (EJEMPLOS / "lista-de-precios.pdf").read_bytes()))
    assert "590.000" in texto and "12 meses de garantía" in texto


def test_pdf_falso_se_rechaza():
    with pytest.raises(ErrorDocumento, match="no es un PDF"):
        leer("factura.pdf", b"MZ\x90\x00 esto es un exe renombrado")


def test_pdf_sin_texto_avisa_que_es_escaneo():
    with pytest.raises(ErrorDocumento, match="OCR"):
        leer("escaneo.pdf", pdf_con_texto([[]]))


def test_pdf_danado():
    with pytest.raises(ErrorDocumento):
        leer("roto.pdf", b"%PDF-1.4\nbasura sin estructura")


def test_pdf_con_contrasena():
    from pypdf import PdfReader, PdfWriter

    escritor = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_con_texto([["Secreto"]]))))
    try:
        escritor.encrypt(user_password="1234", owner_password="dueño", algorithm="RC4-128")
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"pypdf no puede cifrar sin dependencias extra: {e}")
    salida = io.BytesIO()
    escritor.write(salida)
    with pytest.raises(ErrorDocumento, match="contraseña|protegido"):
        leer("privado.pdf", salida.getvalue())


def test_docx_titulos_secciones_y_tablas():
    bloques = leer("envios.docx", (EJEMPLOS / "politica-de-envios.docx").read_bytes())
    secciones = {b.seccion for b in bloques}
    assert {"Envíos en CABA y GBA", "Envíos al interior", "Retiro en el taller"} <= secciones
    tabla = next(b for b in bloques if "|" in b.texto)
    assert "CABA | $ 25.000" in tabla.texto


def test_docx_que_no_es_word():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("otra/cosa.txt", "hola")
    with pytest.raises(ErrorDocumento, match="no es un .docx"):
        leer("x.docx", buffer.getvalue())


def test_docx_bomba_zip(monkeypatch):
    import docbot.cargadores as c

    monkeypatch.setattr(c, "MAX_DESCOMPRIMIDO", 1000)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "a" * 5000)
    with pytest.raises(ErrorDocumento, match="demasiado grande"):
        leer("bomba.docx", buffer.getvalue())


def test_markdown_secciones():
    bloques = leer("faq.md", "# FAQ\n\n## Envíos\n\nLlega en 48 h.\n\n## Pagos\n\nTransferencia.\n".encode())
    assert [(b.seccion, b.texto) for b in bloques] == [("Envíos", "Llega en 48 h."), ("Pagos", "Transferencia.")]


@pytest.mark.parametrize("contenido", ["Atención: años y señas".encode("cp1252"),
                                       "Atención: años y señas".encode("utf-16"),
                                       "\ufeffAtención: años y señas".encode("utf-8")])
def test_txt_en_distintas_codificaciones(contenido):
    assert leer("notas.txt", contenido)[0].texto == "Atención: años y señas"


def test_html_subido_como_archivo_saca_scripts():
    bloques = leer("pagina.html", b"<html><body><script>alert(1)</script><p>Abrimos a las 9.</p></body></html>")
    assert [b.texto for b in bloques] == ["Abrimos a las 9."]


@pytest.mark.parametrize("nombre,mensaje", [("viejo.doc", ".docx"), ("virus.exe", "no permitido"),
                                            ("sin_extension", "no permitido")])
def test_formatos_no_permitidos(nombre, mensaje):
    with pytest.raises(ErrorDocumento, match=mensaje):
        leer(nombre, b"algo")


def test_vacio_y_binario():
    with pytest.raises(ErrorDocumento, match="vacío"):
        leer("a.txt", b"")
    with pytest.raises(ErrorDocumento, match="binario"):
        leer("a.txt", b"\x00\x01\x02binario")


def test_nombre_seguro_no_permite_rutas():
    assert nombre_seguro("../../etc/passwd.pdf") == "passwd.pdf"
    assert nombre_seguro("C:\\Users\\x\\precios.pdf") == "precios.pdf"
    assert nombre_seguro("\x00\x07.") == "documento"


# ------------------------------------------------------------------------------------------ fragmentos
def _bloques(n, largo=200, seccion=None):
    from docbot.cargadores import Bloque

    return [Bloque(f"Párrafo {i} " + ("palabra " * (largo // 8)).strip() + ".", 1, seccion) for i in range(n)]


def test_fragmentos_respetan_el_tamano_y_solapan():
    fr = fragmentar(_bloques(12), tamano=500, solapamiento=80)
    assert len(fr) > 3
    assert all(len(f.texto) <= 502 for f in fr)
    for anterior, siguiente in zip(fr, fr[1:]):
        cola = anterior.texto.split()[-3:]
        assert " ".join(cola) in siguiente.texto  # el final del anterior se repite al principio del siguiente


def test_fragmentos_no_mezclan_secciones():
    fr = fragmentar(_bloques(1, 100, "Envíos") + _bloques(1, 100, "Pagos"), 600, 100)
    assert [f.seccion for f in fr] == ["Envíos", "Pagos"]


def test_parrafo_gigante_se_corta_en_oraciones_sin_cortar_palabras():
    from docbot.cargadores import Bloque

    texto = " ".join(f"Oración número {i} con algo de contenido útil." for i in range(80))
    fr = fragmentar([Bloque(texto, 3, None)], 400, 60)
    assert len(fr) > 5 and all(f.pagina == 3 for f in fr)
    palabras_validas = set(texto.split())
    assert all(p in palabras_validas for f in fr for p in f.texto.split())


def test_palabra_absurda_no_rompe_el_tamano():
    from docbot.cargadores import Bloque

    fr = fragmentar([Bloque("x" * 5000, None, None)], 300, 50)
    assert all(len(f.texto) <= 302 for f in fr)
    assert sum(f.texto.count("x") for f in fr) >= 5000  # no se pierde texto
