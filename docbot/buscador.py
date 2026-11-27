"""Búsqueda de fragmentos: BM25 local (sin servicios pagos) y embeddings opcionales detrás de una interfaz.

- `IndiceBM25`: el clásico de los buscadores (Robertson y Zaragoza). Funciona sin internet, con acentos y
  plurales normalizados (ver texto.py). Alcanza para la mayoría de los negocios (cientos o miles de fragmentos).
- `Embebedor`: interfaz para vectores semánticos ("¿cuánto sale?" encuentra "precio"). Implementaciones:
  OpenAI (o compatible) y una falsa para pruebas. Si falla, se sigue solo con BM25.
- `Buscador`: junta los dos con Reciprocal Rank Fusion (no hay que calibrar puntajes de escalas distintas).
"""

import hashlib
import logging
import math
import time
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

import httpx

from .texto import sin_acentos, tokens

log = logging.getLogger("docbot.buscador")


@dataclass(frozen=True)
class Resultado:
    fragmento: dict
    puntaje: float
    terminos: int  # cuántos términos distintos de la pregunta aparecen en el fragmento (BM25)


class IndiceBM25:
    def __init__(self, fragmentos: list[dict], k1: float = 1.5, b: float = 0.75):
        self.fragmentos = fragmentos
        self.k1, self.b = k1, b
        self.tf: list[Counter] = []
        df: Counter = Counter()
        for f in fragmentos:
            # La sección y el nombre del documento también describen el fragmento ("Envíos" > "llega en 48 h")
            contador = Counter(tokens(f"{f.get('seccion') or ''} {f['texto']}"))
            self.tf.append(contador)
            df.update(contador.keys())
        n = len(fragmentos)
        self.largo_medio = (sum(sum(c.values()) for c in self.tf) / n) if n else 0
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def buscar(self, consulta: str, k: int = 5) -> list[Resultado]:
        terminos = set(tokens(consulta))
        if not terminos or not self.fragmentos:
            return []
        resultados = []
        for i, tf in enumerate(self.tf):
            largo = sum(tf.values()) or 1
            puntaje, encontrados = 0.0, 0
            for t in terminos:
                frec = tf.get(t, 0)
                if not frec:
                    continue
                encontrados += 1
                puntaje += self.idf[t] * frec * (self.k1 + 1) / (
                    frec + self.k1 * (1 - self.b + self.b * largo / (self.largo_medio or 1)))
            if puntaje > 0:
                resultados.append(Resultado(self.fragmentos[i], puntaje, encontrados))
        resultados.sort(key=lambda r: (-r.puntaje, r.fragmento["id"]))
        return resultados[:k]


# --------------------------------------------------------------------------------------- embeddings
class ErrorEmbeddings(RuntimeError):
    pass


class Embebedor(Protocol):
    modelo: str

    def embeber(self, textos: list[str]) -> list[list[float]]: ...


def normalizar(v: list[float]) -> list[float]:
    largo = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / largo for x in v]


class EmbebedorFalso:
    """Vectores de mentira (trigramas de letras con hashing): parecidos para textos parecidos. Sin red."""

    modelo = "falso-trigramas-256"

    def __init__(self, dimensiones: int = 256):
        self.dimensiones = dimensiones
        self.llamadas = 0

    def embeber(self, textos: list[str]) -> list[list[float]]:
        self.llamadas += 1
        vectores = []
        for texto in textos:
            v = [0.0] * self.dimensiones
            for palabra in sin_acentos(texto).split():
                palabra = f" {palabra} "
                for i in range(len(palabra) - 2):
                    h = int(hashlib.md5(palabra[i:i + 3].encode()).hexdigest()[:8], 16)
                    v[h % self.dimensiones] += 1.0
            vectores.append(normalizar(v))
        return vectores


class EmbebedorOpenAI:
    """POST /v1/embeddings (OpenAI o compatible). Hasta 2048 textos por pedido; se manda en lotes de 100."""

    LOTE = 100

    def __init__(self, api_key: str, modelo: str = "text-embedding-3-small", url: str = "https://api.openai.com",
                 http: httpx.Client | None = None, timeout: float = 30):
        if not api_key:
            raise ErrorEmbeddings("Falta OPENAI_API_KEY para EMBEDDINGS=openai")
        self.modelo = modelo
        self.url = url.rstrip("/") + "/v1/embeddings"
        self.http = http or httpx.Client(timeout=timeout)
        self.encabezados = {"Authorization": f"Bearer {api_key}"}

    def embeber(self, textos: list[str]) -> list[list[float]]:
        resultado: list[list[float]] = []
        for inicio in range(0, len(textos), self.LOTE):
            lote = [t.strip()[:24000] or "." for t in textos[inicio:inicio + self.LOTE]]  # no acepta vacíos
            datos = self._post({"model": self.modelo, "input": lote})
            try:
                filas = sorted(datos["data"], key=lambda d: d["index"])
                vectores = [normalizar([float(x) for x in d["embedding"]]) for d in filas]
            except (KeyError, TypeError, ValueError) as e:
                raise ErrorEmbeddings("Respuesta de embeddings con formato inesperado") from e
            if len(vectores) != len(lote):
                raise ErrorEmbeddings("La API devolvió una cantidad distinta de vectores")
            resultado.extend(vectores)
        return resultado

    def _post(self, cuerpo: dict) -> dict:
        for intento in range(2):
            try:
                r = self.http.post(self.url, json=cuerpo, headers=self.encabezados)
            except httpx.HTTPError as e:
                if intento == 0:
                    continue
                raise ErrorEmbeddings(f"No se pudo conectar con la API de embeddings ({type(e).__name__})") from e
            if r.status_code < 400:
                return r.json()
            if r.status_code in (408, 429, 500, 502, 503, 504) and intento == 0:
                try:
                    espera = min(float(r.headers.get("retry-after", "1")), 5)
                except ValueError:
                    espera = 1
                time.sleep(espera)
                continue
            raise ErrorEmbeddings(f"La API de embeddings respondió {r.status_code}")
        raise ErrorEmbeddings("La API de embeddings no respondió")


def crear_embebedor(config, http: httpx.Client | None = None) -> Embebedor | None:
    if config.embeddings == "falso":
        return EmbebedorFalso()
    if config.embeddings == "openai":
        return EmbebedorOpenAI(config.openai_api_key, config.embeddings_modelo, config.embeddings_url, http)
    return None


# --------------------------------------------------------------------------------------- buscador
class Buscador:
    """Índice en memoria que se reconstruye desde la base cada vez que cambian los documentos."""

    RRF_K = 60

    def __init__(self, almacen, embebedor: Embebedor | None = None, umbral_embeddings: float = 0.35):
        self.almacen = almacen
        self.embebedor = embebedor
        self.umbral = umbral_embeddings
        self._bm25 = IndiceBM25([])
        self._vectores: dict[int, list[float]] = {}
        self.reconstruir()

    @property
    def cantidad(self) -> int:
        return len(self._bm25.fragmentos)

    def reconstruir(self) -> None:
        fragmentos = self.almacen.fragmentos_usables()
        vectores: dict[int, list[float]] = {}
        if self.embebedor is not None and fragmentos:
            vectores = self.almacen.vectores(self.embebedor.modelo)
            faltan = [f for f in fragmentos if f["id"] not in vectores]
            if faltan:
                try:
                    nuevos = self.embebedor.embeber([f"{f.get('seccion') or ''}\n{f['texto']}" for f in faltan])
                    nuevos_por_id = {f["id"]: v for f, v in zip(faltan, nuevos)}
                    self.almacen.guardar_vectores(self.embebedor.modelo, nuevos_por_id)
                    vectores.update(nuevos_por_id)
                except ErrorEmbeddings:
                    log.exception("No se pudieron calcular los embeddings: se busca solo con BM25")
        # Se reemplaza de una vez (los pedidos en curso siguen con el índice anterior)
        self._bm25, self._vectores = IndiceBM25(fragmentos), vectores

    def buscar(self, consulta: str, k: int = 5) -> list[Resultado]:
        bm25, vectores = self._bm25, self._vectores
        por_bm25 = bm25.buscar(consulta, k=max(k * 4, 20))
        if self.embebedor is None or not vectores:
            return por_bm25[:k]
        try:
            q = self.embebedor.embeber([consulta])[0]
        except ErrorEmbeddings:
            log.warning("Falló el embedding de la consulta: se usa solo BM25")
            return por_bm25[:k]
        por_id = {f["id"]: f for f in bm25.fragmentos}
        similares = sorted(((sum(a * b for a, b in zip(q, v)), fid) for fid, v in vectores.items() if fid in por_id),
                           key=lambda x: (-x[0], x[1]))
        similares = [(s, fid) for s, fid in similares[: max(k * 4, 20)] if s >= self.umbral]
        terminos = {r.fragmento["id"]: r.terminos for r in por_bm25}
        fusion: dict[int, float] = {}
        for rango, r in enumerate(por_bm25):
            fusion[r.fragmento["id"]] = fusion.get(r.fragmento["id"], 0) + 1 / (self.RRF_K + rango + 1)
        for rango, (_s, fid) in enumerate(similares):
            fusion[fid] = fusion.get(fid, 0) + 1 / (self.RRF_K + rango + 1)
        orden = sorted(fusion.items(), key=lambda x: (-x[1], x[0]))[:k]
        return [Resultado(por_id[fid], p, terminos.get(fid, 0)) for fid, p in orden]
