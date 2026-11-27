"""Genera los documentos de ejemplo (negocio ficticio "Mueblería Roble Claro") en esta carpeta.

    .venv/Scripts/python.exe -m ejemplos.crear_ejemplos

Crea un PDF (lista de precios, 2 páginas) y un Word (política de envíos). El .md ya está escrito a mano.
`pdf_con_texto()` también la usan las pruebas: arma un PDF mínimo válido sin dependencias.
"""

from pathlib import Path

CARPETA = Path(__file__).parent


def _escapar_pdf(texto: str) -> bytes:
    crudo = texto.encode("cp1252", errors="replace")
    return crudo.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def pdf_con_texto(paginas: list[list[str]]) -> bytes:
    """PDF con texto real (Helvetica, WinAnsi). Cada página es una lista de líneas; '' deja un renglón vacío."""
    objetos: list[bytes] = []
    n_pag = len(paginas)
    # 1: catálogo, 2: páginas, 3: fuente, después (página, contenido) por cada hoja
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n_pag))
    objetos.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objetos.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pag} >>".encode())
    objetos.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    for i, lineas in enumerate(paginas):
        flujo = b"BT /F1 11 Tf 15 TL 50 790 Td\n"
        for linea in lineas:
            flujo += b"(" + _escapar_pdf(linea) + b") Tj T*\n"
        flujo += b"ET"
        objetos.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {5 + 2 * i} 0 R >>".encode())
        objetos.append(b"<< /Length " + str(len(flujo)).encode() + b" >>\nstream\n" + flujo + b"\nendstream")
    salida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    posiciones = []
    for numero, obj in enumerate(objetos, start=1):
        posiciones.append(len(salida))
        salida += f"{numero} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(salida)
    salida += f"xref\n0 {len(objetos) + 1}\n0000000000 65535 f \n".encode()
    for p in posiciones:
        salida += f"{p:010d} 00000 n \n".encode()
    salida += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(salida)


LISTA_DE_PRECIOS = [
    [
        "Mueblería Roble Claro - Lista de precios noviembre 2026",
        "",
        "Precios en pesos argentinos, con IVA incluido. Válidos hasta el 31/12/2026.",
        "",
        "Mesa de comedor Roble 160 x 90 cm: $ 485.000.",
        "Mesa de comedor Roble 200 x 100 cm: $ 590.000.",
        "Silla Nórdica tapizada en lino: $ 98.000 cada una.",
        "Rack de TV Roble 180 cm con dos cajones: $ 342.000.",
        "",
        "Medios de pago: transferencia bancaria con 10% de descuento, tarjeta de crédito",
        "en hasta 6 cuotas sin interés, y Mercado Pago.",
    ],
    [
        "Garantía y cuidados",
        "",
        "Todos los muebles tienen 12 meses de garantía por defectos de fabricación.",
        "La garantía no cubre golpes, humedad ni daños por mudanza.",
        "Para limpiar la madera usar un paño apenas húmedo; no usar alcohol ni lavandina.",
        "Se puede pedir aceite de mantenimiento por $ 15.000 el litro.",
    ],
]


def crear_docx(ruta: Path) -> None:
    import docx

    d = docx.Document()
    d.add_heading("Política de envíos y retiros", level=1)
    d.add_heading("Envíos en CABA y GBA", level=2)
    d.add_paragraph("Hacemos envíos a domicilio en CABA y GBA con flete propio. El envío en CABA cuesta "
                    "$ 25.000 y en GBA $ 38.000. Llega entre 3 y 5 días hábiles después de la compra.")
    d.add_heading("Envíos al interior", level=2)
    d.add_paragraph("Enviamos al interior del país por Vía Cargo o el transporte que elija el cliente. El costo "
                    "lo paga el cliente al recibir y depende del peso y del destino. Embalamos sin cargo.")
    d.add_heading("Retiro en el taller", level=2)
    d.add_paragraph("También se puede retirar sin costo por el taller, en Av. Warnes 1234, Villa Crespo, de lunes "
                    "a viernes de 9 a 17 h. Avisar por WhatsApp al +54 9 11 5555-0101 un día antes.")
    tabla = d.add_table(rows=3, cols=2)
    for fila, (zona, costo) in enumerate([("Zona", "Costo"), ("CABA", "$ 25.000"), ("GBA", "$ 38.000")]):
        tabla.rows[fila].cells[0].text, tabla.rows[fila].cells[1].text = zona, costo
    d.save(str(ruta))


if __name__ == "__main__":
    (CARPETA / "lista-de-precios.pdf").write_bytes(pdf_con_texto(LISTA_DE_PRECIOS))
    crear_docx(CARPETA / "politica-de-envios.docx")
    print("Listo: lista-de-precios.pdf y politica-de-envios.docx")
