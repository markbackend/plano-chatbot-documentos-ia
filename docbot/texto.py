"""Normalización de texto en español (acentos, mayúsculas, plurales) para buscar y comparar."""

import re
import unicodedata

PALABRAS_VACIAS = set("""
a al algo algun alguna algunas alguno algunos ante antes aqui asi aun cada como con contra cual cuales cuando
de del desde donde dos e el ella ellas ello ellos en entre era es esa esas ese eso esos esta estan estas este
esto estos fue ha hay la las le les lo los mas me mi mis mucho muy nada ni no nos o otra otro para pero poco
por porque puede pueden que quien se sea ser si sin sobre son su sus tambien tan te tener tengo tiene tienen
todo todos tu tus un una uno unos unas usted ustedes vos y ya yo hola buenas buen dia dias tardes noches
quiero queria quisiera saber necesito podes puedo pueden decir decime gracias favor
the a an and are as at be by do does for from how i in is it me my of on or that the this to what when where
which who why with you your can could would please
""".split())


def sin_acentos(texto: str) -> str:
    """'Envíos AÑO' -> 'envios ano'. Quita tildes y diéresis (la ñ queda como n)."""
    descompuesto = unicodedata.normalize("NFKD", texto.lower())
    return "".join(c for c in descompuesto if not unicodedata.combining(c))


def raiz(palabra: str) -> str:
    """Recorte simple de plurales y diminutivos comunes: 'envios' y 'envio' dan lo mismo.

    No es un lematizador completo (no hace falta para encontrar fragmentos), pero evita los casos más comunes
    en los que una búsqueda exacta falla.
    """
    if len(palabra) <= 4 or palabra.isdigit():
        return palabra
    for sufijo, reemplazo in (("ciones", "cion"), ("siones", "sion"), ("mente", ""), ("ces", "z")):
        if palabra.endswith(sufijo) and len(palabra) - len(sufijo) >= 4:
            return palabra[: -len(sufijo)] + reemplazo
    if palabra.endswith("s") and len(palabra) > 4:
        palabra = palabra[:-1]
    # "muebles" y "mueble" tienen que dar lo mismo, igual que "colores" y "color": se saca la "e" final
    if palabra.endswith("e") and len(palabra) > 4:
        palabra = palabra[:-1]
    return palabra


def tokens(texto: str) -> list[str]:
    """Palabras normalizadas y sin palabras vacías, listas para el índice."""
    return [raiz(p) for p in re.findall(r"[a-z0-9]+", sin_acentos(texto)) if p not in PALABRAS_VACIAS and len(p) > 1]


def clave_pregunta(texto: str) -> str:
    """Forma canónica de una pregunta para juntar repetidas ('¿Hacen envíos?' == 'hacen envios')."""
    return " ".join(re.findall(r"[a-z0-9]+", sin_acentos(texto)))[:300]


def limpiar_espacios(texto: str) -> str:
    texto = texto.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    texto = re.sub(r"[ \t ]+", " ", texto)
    texto = re.sub(r" *\n *", "\n", texto)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()
