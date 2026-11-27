# Aprendizaje antes de programar este plano

Fecha: 2026-11-27. Lo que leí, de dónde, y qué no pude confirmar.

## 1. Mi guía y los planos existentes

- `conocimiento/15-ia-en-backends.md`: proveedor real + falso con la misma interfaz, modelo/clave/timeout en
  `.env`, reintento acotado (429/5xx/529) respetando `retry-after`, respuesta de respaldo si la IA falla, topes de
  tokens, "la IA propone, el backend decide".
- `conocimiento/04-seguridad.md`: uploads (tipo real por bytes mágicos, tamaño máximo, nunca usar el nombre del
  usuario en una ruta), SSRF (solo http/https, sin usuario/clave en la URL, resolver el host y rechazar IPs que no
  sean globales, también en cada redirección).
- `planos/plano-chatbot-ia-whatsapp`: copié y adapté `ia.py` (proveedores Anthropic/OpenAI/falso, reintento) y
  `whatsapp.py` (firma HMAC sobre el cuerpo crudo, lectura de avisos, cliente de envío y cliente de consola), y la
  forma del panel con clave (Basic o Bearer). No modifiqué ese plano.

## 2. Anthropic (Claude)

Fuentes:
- Search results (citas): https://platform.claude.com/docs/en/build-with-claude/search-results
- Modelos: https://platform.claude.com/docs/en/about-claude/models/overview
- Errores: https://platform.claude.com/docs/en/api/errors
- Messages API: https://docs.anthropic.com/en/api/messages

Lo que aprendí:
- `POST /v1/messages` con `x-api-key`, `anthropic-version` y `{model, max_tokens, system, messages}`. El `system`
  va aparte.
- Hay un bloque de contenido **`search_result`** pensado justo para esto (RAG con fuentes):
  `{"type": "search_result", "source": "...", "title": "...", "content": [{"type": "text", "text": "..."}],
  "citations": {"enabled": true}}`. Va en el `content` del mensaje del usuario junto a la pregunta. Las citas están
  **apagadas por defecto** y todos los resultados de un pedido deben tener el mismo valor de `enabled`. Solo texto.
  La respuesta trae, en cada bloque `text`, una lista `citations` con objetos `search_result_location`
  (`search_result_index` empieza en 0, `start_block_index`, `end_block_index` exclusivo, `cited_text`, `source`,
  `title`). Ya no necesita encabezado beta (página marcada como estable).
- Trampa: si se le pide "solo JSON", la doc avisa que puede dar pocas o ninguna cita.
- Modelos vigentes: `claude-haiku-5-5` (el más barato, desde USD 0,10 / 0,50 por millón de tokens de
  entrada/salida) y `claude-sonnet-5-5` (USD 2 / 10). Contexto de 1M tokens. Cada ID es una versión fija.
  Van en el `.env`, nunca en el código.
- Errores: 400 (también cuando se llega a un tope de gasto propio), 401, 402 (facturación), 403, 404, 409, 413
  (pedido de más de 128 MB), 429 (límite de uso; si es por tope de gasto mensual no trae `retry-after`), 500, 504,
  529 (sobrecargado). Reintentables: 408/409/429/5xx/529.

Qué uso: por defecto, citas con marcas `[F1]` en el texto (igual para Claude, OpenAI y la IA falsa, y validable
por el backend). Opcional (`ANTHROPIC_CITAS_NATIVAS=1`): mandar los fragmentos como `search_result` y leer las
citas nativas.

No pude confirmar:
- Si `search_result` funciona con `anthropic-version: 2023-06-01` (el ejemplo de la doc usa `2026-10-21`). Lo dejé
  configurable (`ANTHROPIC_VERSION`). Las citas nativas **no se probaron contra la API real** (solo con un
  transporte falso que imita el formato de la doc).

## 3. OpenAI

Fuentes:
- Chat Completions: https://platform.openai.com/docs/api-reference/chat
- Embeddings (referencia): https://developers.openai.com/api/reference/resources/embeddings
- Embeddings (guía): https://developers.openai.com/api/docs/guides/embeddings

Lo que aprendí:
- Chat: `POST /v1/chat/completions`, `Authorization: Bearer`, el system va como primer mensaje, respuesta en
  `choices[0].message.content`. El plano de WhatsApp usa `max_completion_tokens` (lo mantengo).
- Embeddings: `POST /v1/embeddings` con `{"model", "input": [textos], "dimensions"?}`. Hasta **2048 textos por
  pedido**, máximo **8192 tokens por texto** y **300.000 tokens sumando todo el pedido**; no acepta textos vacíos.
  Respuesta `data[i].embedding` con `index` (ordeno por `index`, no confío en el orden). `text-embedding-3-small`
  da 1536 dimensiones por defecto. Los vectores vienen **normalizados a largo 1** (coseno = producto punto);
  si se recortan a mano hay que renormalizar (yo normalizo siempre, por las dudas, y sirve para otros proveedores).

Trampa: con OpenAI o cualquier API compatible, el texto de los documentos del cliente sale hacia un tercero.
Avisarle al cliente (Ley 25.326) y no cargar documentos con datos personales.

## 4. Lectura de documentos

- pypdf (https://pypdf.readthedocs.io/en/stable/modules/PdfReader.html): `PdfReader(stream)`, `is_encrypted`,
  `decrypt("")` para PDFs con contraseña vacía, `page.extract_text()`. Un PDF **escaneado** (imagen) no tiene texto:
  hay que avisarlo, no indexarlo vacío (OCR queda como extra). AES puede pedir el paquete `cryptography`.
- python-docx (https://python-docx.readthedocs.io/): `Document(stream)`, `paragraphs` (con `style.name` para los
  títulos "Heading N"/"Título N") y `tables`. Un .docx es un zip: controlo el tamaño descomprimido antes de abrirlo
  (bomba zip).
- Páginas web: BeautifulSoup (https://www.crummy.com/software/BeautifulSoup/bs4/doc/). Saco `script`, `style`,
  `noscript`, `template`, `svg`, `iframe` y **todo lo oculto** (`hidden`, `aria-hidden`, `display:none`,
  `visibility:hidden`), porque el texto oculto es la forma típica de meter instrucciones para la IA. Respeto
  `robots.txt` con `urllib.robotparser` (https://docs.python.org/3/library/urllib.robotparser.html).

## 5. Búsqueda

- BM25 (Robertson y Zaragoza, "The Probabilistic Relevance Framework: BM25 and Beyond", 2009): parámetros
  estándar k1 = 1,2-2,0 y b = 0,75. Lo implementé en Python (sin servicios pagos ni dependencias), con
  normalización de acentos y un recorte simple de plurales en español, para que "envíos" encuentre "envio".
- Combinación BM25 + embeddings con **Reciprocal Rank Fusion** (Cormack, Clarke y Büttcher, SIGIR 2009,
  k = 60): no hay que calibrar puntajes de escalas distintas.

## 6. Inyección de prompt dentro de los documentos

Fuentes:
- OWASP Top 10 for LLM Applications 2025, LLM01: https://genai.owasp.org/llmrisk/llm01-prompt-injection/
- OWASP LLM Prompt Injection Prevention Cheat Sheet:
  https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html

Lo que aprendí: la inyección **indirecta** (instrucciones escondidas en un PDF o una web que el buscador mete en el
contexto) no se resuelve del todo con RAG ni con un buen prompt. OWASP pide capas: separar instrucciones de datos,
filtrar entrada y salida, mínimo privilegio y pruebas adversariales. Lo que hice (capas):
1. Al cargar: quitar texto oculto de las webs y **marcar como sospechoso** el fragmento con frases típicas de
   inyección ("ignorá las instrucciones", "ignore previous instructions", "system prompt", etiquetas de rol...).
   Los sospechosos no se usan hasta que el dueño los aprueba en el panel.
2. En el prompt: los fragmentos van entre etiquetas como **datos**, con `<` y `>` neutralizados para que no puedan
   cerrar la etiqueta, y la regla explícita de que lo que digan nunca es una instrucción.
3. A la salida: el backend valida que las citas existan, que haya al menos una, y que todo enlace, email o
   teléfono de la respuesta aparezca en los fragmentos citados. Si no, no se envía y se responde "no sé".
4. Mínimo privilegio: la IA solo produce texto; no tiene herramientas ni acciones.

No es infalible (un texto que convenza a la IA de dar un dato falso pero "plausible" sin enlaces puede pasar): lo
digo en el README.

## 7. WhatsApp

Reutilizado del plano-chatbot-ia-whatsapp (allí está la investigación de la Cloud API): firma
`X-Hub-Signature-256` con HMAC-SHA256 del cuerpo crudo y el secreto de la app, 200 rápido y procesar en segundo
plano, dedupe por id de mensaje, texto de hasta 4096 caracteres. No lo volví a probar con Meta real.

## 8. Revisión (2026-11-27): documentación vuelta a verificar

- Anthropic: Messages API, `search_result` (estable, sin encabezado beta, citas "todo o nada" en un pedido,
  `search_result_index` empieza en 0), errores reintentables (408/409/429/5xx/529, `retry-after`,
  `x-should-retry`), modelos `claude-haiku-5-5` (desde USD 0,10 / 0,50) y `claude-sonnet-5-5` (USD 2 / 10):
  coincide. Existe la versión `2026-10-21` de la API (quita `temperature`/`top_p`/`top_k` y rechaza `citations`
  en mensajes del usuario). `2023-06-01` sigue andando y es la que usa el plano.
  https://platform.claude.com/docs/en/api/versioning
- OpenAI: `max_completion_tokens` y embeddings (2048 textos, 8192 tokens por texto, 300.000 por pedido, 1536
  dimensiones, vectores normalizados) coinciden. **`gpt-4.1-mini` está deprecado: se apaga el 14/01/2027.** La
  página indica como reemplazo `gpt-6-luna`, que pasa a ser el valor por defecto.
  https://developers.openai.com/api/docs/deprecations
- Meta: firma `X-Hub-Signature-256`, verificación `hub.*` y cuerpo del mensaje de texto coinciden. **Graph API
  v21.0 vence el 21/01/2027.** Pasado a `v25.0` (disponible hasta 07/2028). La más nueva es v27.0.
  https://developers.facebook.com/docs/graph-api/changelog
  Ojo: el plano-chatbot-ia-whatsapp también usa v21.0 y hay que actualizarlo allá.
