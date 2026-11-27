"""Configuración: todo sale de variables de entorno (archivo .env). Ver .env.example."""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv


def _entero(nombre: str, defecto: int) -> int:
    valor = os.getenv(nombre, "").strip()
    try:
        return int(valor) if valor else defecto
    except ValueError as e:
        raise ValueError(f"{nombre} tiene que ser un número entero (vale {valor!r})") from e


def _decimal(nombre: str, defecto: float) -> float:
    valor = os.getenv(nombre, "").strip()
    try:
        return float(valor) if valor else defecto
    except ValueError as e:
        raise ValueError(f"{nombre} tiene que ser un número (vale {valor!r})") from e


def _bool(nombre: str, defecto: bool = False) -> bool:
    valor = os.getenv(nombre, "").strip().lower()
    return defecto if not valor else valor in ("1", "si", "sí", "true", "yes")


def _lista(nombre: str) -> list[str]:
    return [x.strip() for x in os.getenv(nombre, "").split(",") if x.strip()]


@dataclass
class Config:
    # IA que redacta las respuestas
    proveedor_ia: str = "falso"              # anthropic | openai | falso
    anthropic_api_key: str = ""
    anthropic_modelo: str = "claude-haiku-5-5"
    anthropic_url: str = "https://api.anthropic.com"
    anthropic_version: str = "2023-06-01"
    anthropic_citas_nativas: bool = False
    openai_api_key: str = ""
    openai_modelo: str = "gpt-4.1-mini"
    openai_url: str = "https://api.openai.com"
    max_tokens_respuesta: int = 400
    tope_tokens_dia: int = 300_000
    timeout_ia: float = 25

    # Búsqueda
    embeddings: str = "ninguno"              # ninguno | openai | falso
    embeddings_modelo: str = "text-embedding-3-small"
    embeddings_url: str = "https://api.openai.com"
    fragmentos_por_respuesta: int = 5
    tamano_fragmento: int = 900              # caracteres
    solapamiento: int = 150                  # caracteres que se repiten entre fragmentos seguidos

    # Datos y límites
    base_datos: str = "datos/docbot.db"
    max_mb_archivo: int = 15
    max_preguntas_hora: int = 30             # por visitante (IP o teléfono). 0 = sin límite
    max_largo_pregunta: int = 500
    historial_mensajes: int = 6
    zona_horaria: str = "America/Argentina/Buenos_Aires"
    nombre_negocio: str = "el negocio"

    # Web
    web_dominios_permitidos: list[str] = field(default_factory=list)  # vacío = cualquiera público
    web_max_paginas: int = 30
    web_user_agent: str = "DocBot/1.0 (+lector de documentos del sitio)"

    # Widget y panel
    origenes_permitidos: list[str] = field(default_factory=list)       # CORS del widget
    admin_clave: str = ""
    confiar_proxy: bool = False              # usar X-Forwarded-For para la IP (solo detrás de un proxy propio)

    # WhatsApp (Cloud API de Meta), opcional
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_api_version: str = "v21.0"

    @property
    def whatsapp_activo(self) -> bool:
        return bool(self.whatsapp_verify_token and self.whatsapp_app_secret)


def cargar(archivo_env: str | None = ".env") -> Config:
    if archivo_env:
        load_dotenv(archivo_env, override=False)
    c = Config(
        proveedor_ia=os.getenv("PROVEEDOR_IA", "falso").strip().lower(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        anthropic_modelo=os.getenv("ANTHROPIC_MODELO", "claude-haiku-5-5").strip(),
        anthropic_url=os.getenv("ANTHROPIC_URL", "https://api.anthropic.com").strip(),
        anthropic_version=os.getenv("ANTHROPIC_VERSION", "2023-06-01").strip(),
        anthropic_citas_nativas=_bool("ANTHROPIC_CITAS_NATIVAS"),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_modelo=os.getenv("OPENAI_MODELO", "gpt-4.1-mini").strip(),
        openai_url=os.getenv("OPENAI_URL", "https://api.openai.com").strip(),
        max_tokens_respuesta=_entero("MAX_TOKENS_RESPUESTA", 400),
        tope_tokens_dia=_entero("TOPE_TOKENS_DIA", 300_000),
        timeout_ia=_decimal("TIMEOUT_IA", 25),
        embeddings=os.getenv("EMBEDDINGS", "ninguno").strip().lower(),
        embeddings_modelo=os.getenv("EMBEDDINGS_MODELO", "text-embedding-3-small").strip(),
        embeddings_url=os.getenv("EMBEDDINGS_URL", "https://api.openai.com").strip(),
        fragmentos_por_respuesta=_entero("FRAGMENTOS_POR_RESPUESTA", 5),
        tamano_fragmento=_entero("TAMANO_FRAGMENTO", 900),
        solapamiento=_entero("SOLAPAMIENTO", 150),
        base_datos=os.getenv("BASE_DATOS", "datos/docbot.db").strip(),
        max_mb_archivo=_entero("MAX_MB_ARCHIVO", 15),
        max_preguntas_hora=_entero("MAX_PREGUNTAS_HORA", 30),
        max_largo_pregunta=_entero("MAX_LARGO_PREGUNTA", 500),
        historial_mensajes=_entero("HISTORIAL_MENSAJES", 6),
        zona_horaria=os.getenv("ZONA_HORARIA", "America/Argentina/Buenos_Aires").strip(),
        nombre_negocio=os.getenv("NOMBRE_NEGOCIO", "el negocio").strip() or "el negocio",
        web_dominios_permitidos=[d.lower() for d in _lista("WEB_DOMINIOS_PERMITIDOS")],
        web_max_paginas=_entero("WEB_MAX_PAGINAS", 30),
        origenes_permitidos=_lista("ORIGENES_PERMITIDOS"),
        admin_clave=os.getenv("ADMIN_CLAVE", "").strip(),
        confiar_proxy=_bool("CONFIAR_PROXY"),
        whatsapp_token=os.getenv("WHATSAPP_TOKEN", "").strip(),
        whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
        whatsapp_verify_token=os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip(),
        whatsapp_app_secret=os.getenv("WHATSAPP_APP_SECRET", "").strip(),
        whatsapp_api_version=os.getenv("WHATSAPP_API_VERSION", "v21.0").strip(),
    )
    validar(c)
    return c


def validar(c: Config) -> None:
    if c.proveedor_ia not in ("anthropic", "openai", "falso"):
        raise ValueError("PROVEEDOR_IA tiene que ser anthropic, openai o falso")
    if c.embeddings not in ("ninguno", "openai", "falso"):
        raise ValueError("EMBEDDINGS tiene que ser ninguno, openai o falso")
    if c.tamano_fragmento < 200:
        raise ValueError("TAMANO_FRAGMENTO tiene que ser al menos 200")
    if not 0 <= c.solapamiento < c.tamano_fragmento // 2:
        raise ValueError("SOLAPAMIENTO tiene que ser menor que la mitad de TAMANO_FRAGMENTO")
    if not 1 <= c.fragmentos_por_respuesta <= 20:
        raise ValueError("FRAGMENTOS_POR_RESPUESTA tiene que estar entre 1 y 20")
