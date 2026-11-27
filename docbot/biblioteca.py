"""Alta, baja y revisión de los documentos del cliente. Después de cada cambio se reconstruye el índice."""

import logging
import re
from datetime import datetime

from .almacen import Almacen
from .buscador import Buscador
from .cargadores import Bloque, ErrorDocumento, leer, tipo_por_nombre
from .fragmentos import fragmentar
from .seguridad import motivo_sospecha
from .web import LectorWeb

log = logging.getLogger("docbot.biblioteca")

NOMBRE_RESPUESTAS = "Respuestas del equipo"


def nombre_seguro(nombre: str) -> str:
    """Solo el nombre del archivo, sin carpetas ni caracteres de control. Nunca se usa como ruta en disco."""
    nombre = re.split(r"[\\/]", nombre or "")[-1]
    nombre = re.sub(r"[\x00-\x1f\x7f]", "", nombre).strip(" .")
    return nombre[:150] or "documento"


class Biblioteca:
    def __init__(self, almacen: Almacen, buscador: Buscador, lector_web: LectorWeb | None = None,
                 tamano: int = 900, solapamiento: int = 150, max_bytes: int = 15 * 1024 * 1024):
        self.almacen, self.buscador = almacen, buscador
        self.lector_web = lector_web or LectorWeb()
        self.tamano, self.solapamiento = tamano, solapamiento
        self.max_bytes = max_bytes

    def _guardar(self, nombre: str, origen: str, tipo: str, url: str | None, bloques: list[Bloque],
                 ahora: datetime, confiable: bool = False) -> dict:
        fragmentos = []
        for f in fragmentar(bloques, self.tamano, self.solapamiento):
            sospecha = None if confiable else motivo_sospecha(f.texto)
            fragmentos.append({"orden": f.orden, "texto": f.texto, "pagina": f.pagina, "seccion": f.seccion,
                               "sospecha": sospecha, "aprobado": 0})
        doc_id = self.almacen.guardar_documento(nombre, origen, tipo, url, fragmentos, ahora)
        sospechosos = sum(1 for f in fragmentos if f["sospecha"])
        if sospechosos:
            log.warning("%s: %d fragmentos parecen inyección de prompt y quedan en revisión", nombre, sospechosos)
        return {"id": doc_id, "nombre": nombre, "origen": origen, "fragmentos": len(fragmentos),
                "sospechosos": sospechosos}

    def cargar_archivo(self, nombre: str, contenido: bytes, ahora: datetime, reindexar: bool = True) -> dict:
        nombre = nombre_seguro(nombre)
        if len(contenido) > self.max_bytes:
            raise ErrorDocumento(f"El archivo supera el máximo de {self.max_bytes // (1024 * 1024)} MB")
        tipo = tipo_por_nombre(nombre)
        resultado = self._guardar(nombre, "archivo", tipo, None, leer(nombre, contenido), ahora)
        if reindexar:
            self.buscador.reconstruir()
        return resultado

    def cargar_web(self, url: str, ahora: datetime, recorrer: bool = False, max_paginas: int = 30) -> dict:
        """Lee una página (o el sitio, si recorrer=True). Cada página queda como un documento propio."""
        if recorrer:
            paginas, errores = self.lector_web.recorrer(url, max_paginas)
        else:
            paginas, errores = [self.lector_web.leer_pagina(url)], []
        cargados = []
        for p in paginas:
            if not any(b.texto.strip() for b in p.bloques):
                errores.append(f"{p.url}: sin texto")
                continue
            nombre = (p.titulo if p.titulo and p.titulo != p.url else p.url)[:120]
            if nombre != p.url:
                nombre = f"{nombre} ({p.url})"[:300]
            cargados.append(self._guardar(nombre, "web", "html", p.url, p.bloques, ahora))
        if not cargados:
            raise ErrorDocumento("No se pudo leer ninguna página: " + "; ".join(errores[:5]))
        self.buscador.reconstruir()
        return {"paginas": cargados, "errores": errores}

    def borrar(self, doc_id: int) -> bool:
        ok = self.almacen.borrar_documento(doc_id)
        if ok:
            self.buscador.reconstruir()
        return ok

    def aprobar_fragmento(self, frag_id: int) -> bool:
        ok = self.almacen.aprobar_fragmento(frag_id)
        if ok:
            self.buscador.reconstruir()
        return ok

    def borrar_fragmento(self, frag_id: int) -> bool:
        ok = self.almacen.borrar_fragmento(frag_id)
        if ok:
            self.buscador.reconstruir()
        return ok

    def resolver_pregunta(self, pid: int, respuesta: str, ahora: datetime) -> bool:
        """El dueño completa una pregunta sin respuesta. La respuesta pasa a ser un documento más."""
        respuesta = (respuesta or "").strip()
        if not respuesta:
            raise ValueError("La respuesta está vacía")
        if len(respuesta) > 4000:
            raise ValueError("La respuesta es demasiado larga (máximo 4000 caracteres)")
        if not self.almacen.resolver(pid, respuesta, ahora):
            return False
        self.actualizar_respuestas(ahora)
        return True

    def actualizar_respuestas(self, ahora: datetime) -> None:
        filas = self.almacen.respuestas_del_dueno()
        # Una sección por pregunta: cada respuesta queda en su propio fragmento. La respuesta la escribe el dueño,
        # pero la pregunta la escribió un visitante: si parece una inyección de prompt, no se copia.
        bloques = []
        for f in filas:
            pregunta = f["pregunta"] if not motivo_sospecha(f["pregunta"]) else "(pregunta de un visitante)"
            bloques.append(Bloque(f"Pregunta: {pregunta}\nRespuesta: {f['respuesta']}", None, pregunta[:200]))
        if bloques:
            # Lo escribe el dueño desde el panel con clave: es confiable, no se marca como sospechoso
            self._guardar(NOMBRE_RESPUESTAS, "respuestas", "respuestas", None, bloques, ahora, confiable=True)
        self.buscador.reconstruir()
