"""SQLite: documentos, fragmentos, vectores, preguntas, preguntas sin respuesta y uso de la IA.

Fechas en UTC con zona (ISO 8601). Toda consulta con parámetros. Una conexión por operación (sirve con los
hilos de FastAPI) y WAL para que leer y escribir a la vez no dé "database is locked".
"""

import array
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS documentos (
    id INTEGER PRIMARY KEY,
    nombre TEXT NOT NULL,
    origen TEXT NOT NULL CHECK (origen IN ('archivo', 'web', 'respuestas')),
    tipo TEXT NOT NULL,
    url TEXT,
    creado TEXT NOT NULL,
    caracteres INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_documentos ON documentos (origen, nombre);
CREATE TABLE IF NOT EXISTS fragmentos (
    id INTEGER PRIMARY KEY,
    documento_id INTEGER NOT NULL REFERENCES documentos (id) ON DELETE CASCADE,
    orden INTEGER NOT NULL,
    texto TEXT NOT NULL,
    pagina INTEGER,
    seccion TEXT,
    sospecha TEXT,                       -- motivo si parece inyección de prompt
    aprobado INTEGER NOT NULL DEFAULT 0  -- el dueño lo revisó y lo permite
);
CREATE INDEX IF NOT EXISTS ix_fragmentos_doc ON fragmentos (documento_id, orden);
CREATE TABLE IF NOT EXISTS vectores (
    fragmento_id INTEGER PRIMARY KEY REFERENCES fragmentos (id) ON DELETE CASCADE,
    modelo TEXT NOT NULL,
    vector BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS preguntas (
    id INTEGER PRIMARY KEY,
    fecha TEXT NOT NULL,
    canal TEXT NOT NULL,
    sesion TEXT NOT NULL,
    visitante TEXT NOT NULL,             -- IP o teléfono: para el límite por hora
    pregunta TEXT NOT NULL,
    respuesta TEXT NOT NULL,
    sabe INTEGER NOT NULL,
    fuentes TEXT NOT NULL DEFAULT '[]',
    tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_preguntas_sesion ON preguntas (sesion, id);
CREATE INDEX IF NOT EXISTS ix_preguntas_visitante ON preguntas (visitante, fecha);
CREATE TABLE IF NOT EXISTS sin_respuesta (
    id INTEGER PRIMARY KEY,
    clave TEXT NOT NULL UNIQUE,
    pregunta TEXT NOT NULL,
    canal TEXT NOT NULL,
    veces INTEGER NOT NULL DEFAULT 1,
    primera TEXT NOT NULL,
    ultima TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'pendiente' CHECK (estado IN ('pendiente', 'resuelta', 'descartada')),
    respuesta TEXT,
    resuelta TEXT
);
CREATE TABLE IF NOT EXISTS uso (
    dia TEXT PRIMARY KEY,
    tokens INTEGER NOT NULL DEFAULT 0,
    llamadas INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS whatsapp_recibidos (
    id TEXT PRIMARY KEY,
    fecha TEXT NOT NULL
);
"""


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(fecha: datetime) -> str:
    if fecha.tzinfo is None:
        raise ValueError("fecha sin zona horaria")
    return fecha.astimezone(timezone.utc).isoformat(timespec="seconds")


def vector_a_bytes(v: list[float]) -> bytes:
    return array.array("f", v).tobytes()


def bytes_a_vector(b: bytes) -> list[float]:
    a = array.array("f")
    a.frombytes(b)
    return a.tolist()


class Almacen:
    def __init__(self, ruta: str):
        self.ruta = ruta
        if ruta != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._memoria = sqlite3.connect(":memory:", check_same_thread=False) if ruta == ":memory:" else None
        with self._conexion() as c:
            c.executescript(ESQUEMA)

    @contextmanager
    def _conexion(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            c = self._memoria or sqlite3.connect(self.ruta, timeout=10)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            if self._memoria is None:
                c.execute("PRAGMA journal_mode = WAL")
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                if self._memoria is None:
                    c.close()

    # ------------------------------------------------------------------------------ documentos
    def guardar_documento(self, nombre: str, origen: str, tipo: str, url: str | None,
                          fragmentos: list[dict], fecha: datetime) -> int:
        """Crea o reemplaza (mismo origen y nombre) un documento con sus fragmentos, en una transacción."""
        with self._conexion() as c:
            c.execute("DELETE FROM documentos WHERE origen = ? AND nombre = ?", (origen, nombre))
            cur = c.execute(
                "INSERT INTO documentos (nombre, origen, tipo, url, creado, caracteres) VALUES (?, ?, ?, ?, ?, ?)",
                (nombre, origen, tipo, url, iso(fecha), sum(len(f["texto"]) for f in fragmentos)))
            doc_id = cur.lastrowid
            c.executemany(
                "INSERT INTO fragmentos (documento_id, orden, texto, pagina, seccion, sospecha, aprobado) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(doc_id, f["orden"], f["texto"], f.get("pagina"), f.get("seccion"), f.get("sospecha"),
                  int(f.get("aprobado", 0))) for f in fragmentos])
            return doc_id

    def documentos(self) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute(
                "SELECT d.id, d.nombre, d.origen, d.tipo, d.url, d.creado, d.caracteres, "
                "COUNT(f.id) AS fragmentos, SUM(f.sospecha IS NOT NULL AND f.aprobado = 0) AS sospechosos "
                "FROM documentos d LEFT JOIN fragmentos f ON f.documento_id = d.id "
                "GROUP BY d.id ORDER BY d.creado DESC, d.id DESC").fetchall()
        return [{**dict(f), "sospechosos": f["sospechosos"] or 0} for f in filas]

    def documento(self, doc_id: int) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM documentos WHERE id = ?", (doc_id,)).fetchone()
        return dict(fila) if fila else None

    def borrar_documento(self, doc_id: int) -> bool:
        with self._conexion() as c:
            return c.execute("DELETE FROM documentos WHERE id = ?", (doc_id,)).rowcount > 0

    def fragmentos_usables(self) -> list[dict]:
        """Fragmentos que la IA puede usar: los no sospechosos y los sospechosos que el dueño aprobó."""
        with self._conexion() as c:
            filas = c.execute(
                "SELECT f.id, f.texto, f.pagina, f.seccion, d.nombre, d.origen, d.url, d.id AS documento_id "
                "FROM fragmentos f JOIN documentos d ON d.id = f.documento_id "
                "WHERE f.sospecha IS NULL OR f.aprobado = 1 ORDER BY f.id").fetchall()
        return [dict(f) for f in filas]

    def fragmentos_sospechosos(self, limite: int = 200) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute(
                "SELECT f.id, f.texto, f.sospecha, f.pagina, d.nombre FROM fragmentos f "
                "JOIN documentos d ON d.id = f.documento_id WHERE f.sospecha IS NOT NULL AND f.aprobado = 0 "
                "ORDER BY f.id LIMIT ?", (limite,)).fetchall()
        return [dict(f) for f in filas]

    def aprobar_fragmento(self, frag_id: int) -> bool:
        with self._conexion() as c:
            return c.execute("UPDATE fragmentos SET aprobado = 1 WHERE id = ? AND sospecha IS NOT NULL",
                             (frag_id,)).rowcount > 0

    def borrar_fragmento(self, frag_id: int) -> bool:
        with self._conexion() as c:
            return c.execute("DELETE FROM fragmentos WHERE id = ?", (frag_id,)).rowcount > 0

    # ------------------------------------------------------------------------------ vectores
    def vectores(self, modelo: str) -> dict[int, list[float]]:
        with self._conexion() as c:
            filas = c.execute("SELECT fragmento_id, vector FROM vectores WHERE modelo = ?", (modelo,)).fetchall()
        return {f["fragmento_id"]: bytes_a_vector(f["vector"]) for f in filas}

    def guardar_vectores(self, modelo: str, vectores: dict[int, list[float]]) -> None:
        with self._conexion() as c:
            c.executemany("INSERT OR REPLACE INTO vectores (fragmento_id, modelo, vector) VALUES (?, ?, ?)",
                          [(fid, modelo, vector_a_bytes(v)) for fid, v in vectores.items()])

    # ------------------------------------------------------------------------------ preguntas
    def registrar_pregunta(self, canal: str, sesion: str, visitante: str, pregunta: str, respuesta: str,
                           sabe: bool, fuentes: list[dict], tokens: int, fecha: datetime) -> int:
        with self._conexion() as c:
            return c.execute(
                "INSERT INTO preguntas (fecha, canal, sesion, visitante, pregunta, respuesta, sabe, fuentes, tokens) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (iso(fecha), canal, sesion, visitante, pregunta, respuesta, int(sabe), json.dumps(fuentes, ensure_ascii=False),
                 tokens)).lastrowid

    def historial(self, sesion: str, limite: int) -> list[dict]:
        """Últimos intercambios de la sesión, del más viejo al más nuevo."""
        if limite <= 0:
            return []
        with self._conexion() as c:
            filas = c.execute("SELECT pregunta, respuesta FROM preguntas WHERE sesion = ? ORDER BY id DESC LIMIT ?",
                              (sesion, limite)).fetchall()
        return [dict(f) for f in reversed(filas)]

    def preguntas_desde(self, visitante: str, desde: datetime) -> int:
        with self._conexion() as c:
            return c.execute("SELECT COUNT(*) FROM preguntas WHERE visitante = ? AND fecha >= ?",
                             (visitante, iso(desde))).fetchone()[0]

    def ultimas_preguntas(self, limite: int = 50) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT id, fecha, canal, pregunta, respuesta, sabe, fuentes FROM preguntas "
                              "ORDER BY id DESC LIMIT ?", (min(limite, 500),)).fetchall()
        return [{**dict(f), "fuentes": json.loads(f["fuentes"])} for f in filas]

    # ------------------------------------------------------------------------------ sin respuesta
    def registrar_sin_respuesta(self, clave: str, pregunta: str, canal: str, fecha: datetime) -> None:
        """Junta las preguntas repetidas (misma clave normalizada) y cuenta cuántas veces se hicieron.

        Si una pregunta ya resuelta vuelve a quedar sin respuesta, se reabre.
        """
        with self._conexion() as c:
            c.execute(
                "INSERT INTO sin_respuesta (clave, pregunta, canal, primera, ultima) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (clave) DO UPDATE SET veces = veces + 1, ultima = excluded.ultima, "
                "estado = CASE WHEN estado = 'descartada' THEN 'descartada' ELSE 'pendiente' END",
                (clave, pregunta, canal, iso(fecha), iso(fecha)))

    def sin_respuesta(self, estado: str = "pendiente", limite: int = 100) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM sin_respuesta WHERE estado = ? ORDER BY veces DESC, ultima DESC, id "
                              "LIMIT ?", (estado, min(limite, 500))).fetchall()
        return [dict(f) for f in filas]

    def pregunta_sin_respuesta(self, pid: int) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM sin_respuesta WHERE id = ?", (pid,)).fetchone()
        return dict(fila) if fila else None

    def resolver(self, pid: int, respuesta: str, fecha: datetime) -> bool:
        with self._conexion() as c:
            return c.execute("UPDATE sin_respuesta SET estado = 'resuelta', respuesta = ?, resuelta = ? WHERE id = ?",
                             (respuesta, iso(fecha), pid)).rowcount > 0

    def descartar(self, pid: int) -> bool:
        with self._conexion() as c:
            return c.execute("UPDATE sin_respuesta SET estado = 'descartada' WHERE id = ?", (pid,)).rowcount > 0

    def respuestas_del_dueno(self) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT id, pregunta, respuesta FROM sin_respuesta WHERE respuesta IS NOT NULL "
                              "AND estado = 'resuelta' ORDER BY id").fetchall()
        return [dict(f) for f in filas]

    # ------------------------------------------------------------------------------ uso de la IA
    def sumar_uso(self, dia: str, tokens: int) -> None:
        with self._conexion() as c:
            c.execute("INSERT INTO uso (dia, tokens, llamadas) VALUES (?, ?, 1) "
                      "ON CONFLICT (dia) DO UPDATE SET tokens = tokens + excluded.tokens, llamadas = llamadas + 1",
                      (dia, tokens))

    def uso_del_dia(self, dia: str) -> int:
        with self._conexion() as c:
            fila = c.execute("SELECT tokens FROM uso WHERE dia = ?", (dia,)).fetchone()
        return fila[0] if fila else 0

    def uso(self, dias: int = 30) -> list[dict]:
        with self._conexion() as c:
            return [dict(f) for f in c.execute("SELECT * FROM uso ORDER BY dia DESC LIMIT ?", (dias,)).fetchall()]

    # ------------------------------------------------------------------------------ WhatsApp
    def marcar_whatsapp(self, mensaje_id: str, fecha: datetime) -> bool:
        """True si es la primera vez que llega ese mensaje (Meta reintenta y puede mandar duplicados)."""
        with self._conexion() as c:
            c.execute("DELETE FROM whatsapp_recibidos WHERE fecha < ?", (iso(fecha - timedelta(days=7)),))
            return c.execute("INSERT OR IGNORE INTO whatsapp_recibidos (id, fecha) VALUES (?, ?)",
                             (mensaje_id, iso(fecha))).rowcount > 0
