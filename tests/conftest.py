"""Fixtures compartidas. Nada usa internet: la web, las IAs y WhatsApp se simulan."""

import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from docbot.almacen import Almacen
from docbot.app import crear_app
from docbot.buscador import Buscador
from docbot.chat import Asistente
from docbot.config import Config
from docbot.ia import ProveedorFalso, RespuestaIA
from docbot.web import LectorWeb
from docbot.whatsapp import ClienteConsola

EJEMPLOS = Path(__file__).parent.parent / "ejemplos"
CLAVE = "clave-de-prueba-larga"
SECRETO = "secreto-meta"
VERIFICAR = "verificar"  # valor de prueba, no es una clave real
AHORA = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
IP_PUBLICA = "93.184.215.14"


class IAGuion:
    """IA que responde lo que le digan (para simular respuestas buenas, malas o comprometidas)."""

    nombre = "guion"

    def __init__(self, *respuestas: str):
        self.respuestas = list(respuestas)
        self.llamadas: list[dict] = []

    def responder(self, sistema, historial, pregunta, fragmentos, max_tokens):
        self.llamadas.append({"sistema": sistema, "historial": historial, "pregunta": pregunta,
                              "fragmentos": fragmentos})
        texto = self.respuestas.pop(0) if len(self.respuestas) > 1 else self.respuestas[0]
        return RespuestaIA(texto, 100, 20)


class Web:
    """Sitio web falso: rutas -> (status, cuerpo, content-type, encabezados extra)."""

    def __init__(self, paginas: dict | None = None):
        self.paginas = paginas or {}
        self.pedidos: list[str] = []

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        self.pedidos.append(str(pedido.url))
        clave = f"{pedido.url.host}{pedido.url.path}"
        if clave not in self.paginas:
            return httpx.Response(404, text="no")
        status, cuerpo, tipo, *extra = self.paginas[clave]
        headers = {"content-type": tipo, **(extra[0] if extra else {})}
        return httpx.Response(status, content=cuerpo.encode() if isinstance(cuerpo, str) else cuerpo, headers=headers)


def lector_falso(web: Web, resolver=None, **kw) -> LectorWeb:
    return LectorWeb(http=httpx.Client(transport=httpx.MockTransport(web)),
                     resolver=resolver or (lambda host: [IP_PUBLICA]), **kw)


def firmar(cuerpo: bytes, secreto: str = SECRETO) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


def aviso_whatsapp(texto: str = "hola", mid: str = "wamid.1", tel: str = "5491155550000", tipo: str = "text") -> bytes:
    mensaje = {"id": mid, "from": tel, "timestamp": "1795000000", "type": tipo}
    if tipo == "text":
        mensaje["text"] = {"body": texto}
    return json.dumps({"entry": [{"changes": [{"value": {"contacts": [{"wa_id": tel, "profile": {"name": "Ana"}}],
                                                         "messages": [mensaje]}}]}]}).encode()


@pytest.fixture
def almacen(tmp_path) -> Almacen:
    return Almacen(str(tmp_path / "prueba.db"))


def cargar_ejemplos(biblioteca, ahora=AHORA) -> None:
    for nombre in ("lista-de-precios.pdf", "politica-de-envios.docx", "preguntas-frecuentes.md"):
        biblioteca.cargar_archivo(nombre, (EJEMPLOS / nombre).read_bytes(), ahora)


@pytest.fixture
def config() -> Config:
    return Config(admin_clave=CLAVE, whatsapp_verify_token=VERIFICAR, whatsapp_app_secret=SECRETO,
                  nombre_negocio="Mueblería Roble Claro", tamano_fragmento=600, solapamiento=100,
                  max_preguntas_hora=100, origenes_permitidos=["https://www.cliente.com.ar"])


@pytest.fixture
def web() -> Web:
    return Web()


@pytest.fixture
def armar(tmp_path, config, web):
    """Arma la app con lo que haga falta. Devuelve (cliente, app)."""

    def _armar(ia=None, cfg: Config | None = None, embebedor=None, cargar=True):
        alm = Almacen(str(tmp_path / f"app-{id(ia)}-{id(cfg)}.db"))
        app = crear_app(cfg or config, almacen=alm, ia=ia or ProveedorFalso(), embebedor=embebedor,
                        lector_web=lector_falso(web), cliente_whatsapp=ClienteConsola(), reloj=lambda: AHORA)
        if cargar:
            cargar_ejemplos(app.state.biblioteca)
        return TestClient(app), app

    return _armar


@pytest.fixture
def admin() -> dict:
    return {"Authorization": f"Bearer {CLAVE}"}


@pytest.fixture
def asistente_con(almacen):
    """Asistente con los documentos de ejemplo y la IA que se pase."""
    from docbot.biblioteca import Biblioteca

    def _armar(ia, **kw):
        buscador = Buscador(almacen)
        biblioteca = Biblioteca(almacen, buscador, tamano=600, solapamiento=100)
        cargar_ejemplos(biblioteca)
        return Asistente(almacen, buscador, ia, negocio="Mueblería Roble Claro", **kw), biblioteca

    return _armar
