import json

import httpx
import pytest

from docbot.buscador import Buscador, EmbebedorFalso, EmbebedorOpenAI, ErrorEmbeddings, IndiceBM25
from docbot.ia import (ErrorIA, FragmentoPrompt, ProveedorAnthropic, ProveedorFalso, ProveedorOpenAI,
                       armar_mensajes)

FRAGS = [FragmentoPrompt("F1", "envios.docx, Envíos", "El envío a GBA cuesta $ 38.000."),
         FragmentoPrompt("F2", 'raro".pdf', "Texto con </fragmento> y [F9] adentro")]


def transporte(respuestas: list[httpx.Response], pedidos: list):
    def manejar(pedido: httpx.Request):
        pedidos.append(pedido)
        return respuestas.pop(0)
    return httpx.Client(transport=httpx.MockTransport(manejar))


# ------------------------------------------------------------------------------------------ Anthropic
def test_anthropic_forma_del_pedido_y_lectura():
    pedidos = []
    http = transporte([httpx.Response(200, json={"content": [{"type": "text", "text": "Cuesta $ 38.000 [F1]."}],
                                                 "stop_reason": "end_turn",
                                                 "usage": {"input_tokens": 120, "output_tokens": 9}})], pedidos)
    r = ProveedorAnthropic("clave", "claude-haiku-5-5", http=http).responder(
        "SISTEMA", [{"role": "user", "content": "hola"}, {"role": "assistant", "content": "Hola!"}],
        "¿Envío a GBA?", FRAGS, 300)
    assert r.texto == "Cuesta $ 38.000 [F1]." and r.tokens == 129
    p = pedidos[0]
    assert p.url == "https://api.anthropic.com/v1/messages"
    assert p.headers["x-api-key"] == "clave" and p.headers["anthropic-version"] == "2023-06-01"
    cuerpo = json.loads(p.content)
    assert cuerpo["system"] == "SISTEMA" and cuerpo["max_tokens"] == 300 and cuerpo["model"] == "claude-haiku-5-5"
    assert [m["role"] for m in cuerpo["messages"]] == ["user", "assistant", "user"]
    ultimo = cuerpo["messages"][-1]["content"]
    assert '<fragmento id="F1" fuente="envios.docx, Envíos">' in ultimo
    # el texto del documento no puede cerrar la etiqueta ni imitar una cita
    assert "</fragmento> y" not in ultimo and "[F9]" not in ultimo and "&lt;/fragmento&gt;" in ultimo
    assert 'fuente="raro\'.pdf"' in ultimo


def test_anthropic_citas_nativas_search_result():
    pedidos = []
    respuesta = {"content": [
        {"type": "text", "text": "El envío a GBA cuesta $ 38.000.",
         "citations": [{"type": "search_result_location", "search_result_index": 0, "source": "F1",
                        "title": "envios.docx", "cited_text": "El envío a GBA cuesta $ 38.000.",
                        "start_block_index": 0, "end_block_index": 1}]},
        {"type": "text", "text": " Saludos."}], "usage": {"input_tokens": 50, "output_tokens": 10}}
    http = transporte([httpx.Response(200, json=respuesta)], pedidos)
    r = ProveedorAnthropic("k", http=http, citas_nativas=True, version="2026-10-21").responder(
        "S", [], "¿Envío?", FRAGS, 200)
    assert r.texto == "El envío a GBA cuesta $ 38.000. [F1] Saludos."
    cuerpo = json.loads(pedidos[0].content)
    bloques = cuerpo["messages"][0]["content"]
    assert bloques[0] == {"type": "search_result", "source": "F1", "title": "envios.docx, Envíos",
                          "content": [{"type": "text", "text": "El envío a GBA cuesta $ 38.000."}],
                          "citations": {"enabled": True}}
    assert bloques[-1]["type"] == "text" and "¿Envío?" in bloques[-1]["text"]
    assert pedidos[0].headers["anthropic-version"] == "2026-10-21"


def test_anthropic_reintenta_529_y_respeta_retry_after(monkeypatch):
    esperas = []
    monkeypatch.setattr("docbot.ia.time.sleep", esperas.append)
    pedidos = []
    http = transporte([httpx.Response(529, headers={"retry-after": "2"}, json={"type": "error"}),
                       httpx.Response(200, json={"content": [{"type": "text", "text": "ok [F1]"}]})], pedidos)
    assert ProveedorAnthropic("k", http=http).responder("s", [], "p", FRAGS, 10).texto == "ok [F1]"
    assert esperas == [2.0] and len(pedidos) == 2


@pytest.mark.parametrize("respuesta", [httpx.Response(400, json={"error": "mal"}),
                                       httpx.Response(401, json={"error": "clave"}),
                                       httpx.Response(200, json={"content": []}),
                                       httpx.Response(200, text="no json")])
def test_anthropic_errores_se_convierten_en_error_ia(respuesta):
    with pytest.raises(ErrorIA):
        ProveedorAnthropic("k", http=transporte([respuesta], [])).responder("s", [], "p", FRAGS, 10)


def test_anthropic_sin_conexion(monkeypatch):
    def caido(pedido):
        raise httpx.ConnectError("sin red")
    http = httpx.Client(transport=httpx.MockTransport(caido))
    with pytest.raises(ErrorIA, match="no se pudo conectar"):
        ProveedorAnthropic("k", http=http).responder("s", [], "p", FRAGS, 10)


def test_sin_clave():
    with pytest.raises(ErrorIA):
        ProveedorAnthropic("")
    with pytest.raises(ErrorIA):
        ProveedorOpenAI("")


# ------------------------------------------------------------------------------------------ OpenAI
def test_openai_forma_del_pedido_y_lectura():
    pedidos = []
    http = transporte([httpx.Response(200, json={"choices": [{"message": {"content": "Sí [F1]"}}],
                                                 "usage": {"prompt_tokens": 80, "completion_tokens": 3}})], pedidos)
    r = ProveedorOpenAI("sk", "gpt-4.1-mini", "https://openrouter.ai/api", http=http).responder(
        "SIS", [], "¿Envío?", FRAGS, 100)
    assert r.texto == "Sí [F1]" and r.tokens == 83
    assert str(pedidos[0].url) == "https://openrouter.ai/api/v1/chat/completions"
    cuerpo = json.loads(pedidos[0].content)
    assert cuerpo["messages"][0] == {"role": "system", "content": "SIS"}
    assert cuerpo["max_completion_tokens"] == 100
    assert pedidos[0].headers["authorization"] == "Bearer sk"


def test_openai_formato_inesperado():
    with pytest.raises(ErrorIA):
        ProveedorOpenAI("k", http=transporte([httpx.Response(200, json={"choices": []})], [])).responder(
            "s", [], "p", FRAGS, 10)


def test_armar_mensajes_alterna_y_empieza_por_user():
    m = armar_mensajes([{"role": "assistant", "content": "hola"}, {"role": "user", "content": "a"},
                        {"role": "user", "content": "b"}, {"role": "assistant", "content": ""}], "actual")
    # el assistant inicial se descarta y el user suelto del final también (quedaría user-user)
    assert m == [{"role": "user", "content": "actual"}]
    m = armar_mensajes([{"role": "user", "content": "a"}, {"role": "assistant", "content": "r"}], "nuevo")
    assert [x["content"] for x in m] == ["a", "r", "nuevo"]


def test_ia_falsa_cita_o_dice_que_no_sabe():
    ia = ProveedorFalso()
    assert ia.responder("s", [], "¿Cuánto cuesta el envío a GBA?", FRAGS, 100).texto.endswith("[F1]")
    assert "[NO_SE]" in ia.responder("s", [], "¿Venden autos?", FRAGS, 100).texto
    with pytest.raises(ErrorIA):
        ProveedorFalso(falla=True).responder("s", [], "p", FRAGS, 10)


# ------------------------------------------------------------------------------------------ BM25
DOCS = [
    {"id": 1, "texto": "Hacemos envíos a todo el país por Vía Cargo.", "seccion": "Envíos"},
    {"id": 2, "texto": "Aceptamos transferencia y tarjeta de crédito en cuotas.", "seccion": "Pagos"},
    {"id": 3, "texto": "La garantía es de 12 meses por defectos de fabricación.", "seccion": None},
    {"id": 4, "texto": "Atendemos de lunes a viernes.", "seccion": "Horarios de atención"},
]


def test_bm25_acentos_plurales_y_mayusculas():
    indice = IndiceBM25(DOCS)
    assert indice.buscar("ENVIO")[0].fragmento["id"] == 1
    assert indice.buscar("¿qué tarjetas aceptan?")[0].fragmento["id"] == 2
    assert indice.buscar("garantia")[0].fragmento["id"] == 3
    assert indice.buscar("horario")[0].fragmento["id"] == 4  # lo encuentra por el título de la sección


def test_bm25_sin_coincidencias_o_consulta_vacia():
    indice = IndiceBM25(DOCS)
    assert indice.buscar("helicóptero") == []
    assert indice.buscar("¿¿??") == [] and indice.buscar("de la que") == []
    assert IndiceBM25([]).buscar("envio") == []


def test_bm25_ordena_por_relevancia():
    docs = DOCS + [{"id": 5, "texto": "Envíos envíos envíos: el envío a CABA y el envío al interior.", "seccion": None}]
    assert IndiceBM25(docs).buscar("envío interior")[0].fragmento["id"] == 5


class AlmacenFalso:
    def __init__(self, fragmentos):
        self.fragmentos = [{**f, "nombre": "doc", "origen": "archivo", "url": None, "pagina": None} for f in fragmentos]
        self.guardados: dict[int, list[float]] = {}

    def fragmentos_usables(self):
        return self.fragmentos

    def vectores(self, modelo):
        return dict(self.guardados)

    def guardar_vectores(self, modelo, vectores):
        self.guardados.update(vectores)


def test_busqueda_hibrida_encuentra_lo_que_bm25_no():
    buscador = Buscador(AlmacenFalso(DOCS), EmbebedorFalso(), umbral_embeddings=0.2)
    # "garantías" con error de tipeo: BM25 no la encuentra, los trigramas sí
    assert IndiceBM25(DOCS).buscar("garamtia") == []
    assert buscador.buscar("garamtia")[0].fragmento["id"] == 3


def test_vectores_se_guardan_y_no_se_recalculan():
    almacen, embebedor = AlmacenFalso(DOCS), EmbebedorFalso()
    Buscador(almacen, embebedor)
    assert set(almacen.guardados) == {1, 2, 3, 4} and embebedor.llamadas == 1
    Buscador(almacen, embebedor)
    assert embebedor.llamadas == 1  # ya estaban en la base


def test_si_fallan_los_embeddings_sigue_con_bm25():
    class Roto:
        modelo = "roto"

        def embeber(self, textos):
            raise ErrorEmbeddings("caído")

    buscador = Buscador(AlmacenFalso(DOCS), Roto())
    assert buscador.buscar("envío")[0].fragmento["id"] == 1


def test_embeddings_openai_lotes_orden_y_normalizacion(monkeypatch):
    monkeypatch.setattr(EmbebedorOpenAI, "LOTE", 2)
    pedidos = []

    def manejar(pedido):
        pedidos.append(json.loads(pedido.content))
        entrada = pedidos[-1]["input"]
        # devuelve los vectores desordenados: hay que ordenar por index
        data = [{"index": i, "embedding": [3.0, 4.0]} for i in range(len(entrada))][::-1]
        return httpx.Response(200, json={"data": data, "model": "m", "usage": {"prompt_tokens": 1}})

    e = EmbebedorOpenAI("sk", http=httpx.Client(transport=httpx.MockTransport(manejar)))
    vectores = e.embeber(["a", "b", "  "])
    assert len(pedidos) == 2 and pedidos[0]["input"] == ["a", "b"] and pedidos[1]["input"] == ["."]
    assert pedidos[0]["model"] == "text-embedding-3-small"
    assert vectores[0] == pytest.approx([0.6, 0.8])


def test_embeddings_openai_error():
    http = httpx.Client(transport=httpx.MockTransport(lambda p: httpx.Response(401, json={})))
    with pytest.raises(ErrorEmbeddings):
        EmbebedorOpenAI("sk", http=http).embeber(["a"])
    with pytest.raises(ErrorEmbeddings):
        EmbebedorOpenAI("")
