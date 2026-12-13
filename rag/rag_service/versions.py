"""Version presets: a "version" of the generative service is a configuration
(base model + prompt + parameters), never retrained weights.

Rule of the project: exactly ONE change between consecutive versions.
  baseline -> rag-v1 : add retrieval (sections, top_k 3, tau 0.5)
  rag-v1   -> rag-v2 : only the prompt changes (mandatory [n] citations, no "context" talk)

The decoding options are part of the evaluation protocol, identical for all versions.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .textutil import sha256

ABSTAIN_TEXT = "No encuentro esa información en la documentación."

# num_thread 4: Ollama defaults to PHYSICAL cores (2 on an e2-standard-4); with the 4 vCPUs
# generation goes from 9.7 to 12.9 tok/s (+33 %, calibration of 13/12 on the real node).
COMMON_OPTIONS = {"temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": 384, "num_thread": 4}

PROMPT_BASELINE = (
    "Sos un asistente de soporte de Odoo 18 para usuarios finales. "
    f"Si no sabés la respuesta, respondé exactamente: \"{ABSTAIN_TEXT}\" "
    "Respondé en español, en no más de 6 oraciones."
)

# Same prompt as the PoC "sections" run, so rag-v1 is comparable with the PoC.
PROMPT_RAG_V1 = (
    "Sos un asistente de soporte de Odoo 18 para usuarios finales. "
    "Respondé SOLO con la información del CONTEXTO. "
    "Citá cada dato con el número de su fuente entre corchetes, por ejemplo [1]. "
    f"Si el CONTEXTO no alcanza para responder, respondé exactamente: \"{ABSTAIN_TEXT}\" "
    "Respondé en español, en no más de 6 oraciones."
)

PROMPT_RAG_V2 = (
    "Sos un asistente de soporte de Odoo 18 para usuarios finales. "
    "Usá ÚNICAMENTE la información de las FUENTES numeradas. "
    "Terminá CADA oración con el número de la fuente que usaste entre corchetes, por ejemplo [1] o [2]; "
    "una oración sin número no está permitida. "
    "No menciones las palabras \"contexto\", \"fuente\" ni \"documentación\": respondé directamente. "
    "Si las FUENTES no explican exactamente lo que se pregunta (por ejemplo, si tratan otro módulo de Odoo), "
    f"respondé exactamente: \"{ABSTAIN_TEXT}\" "
    "Respondé en español, en no más de 6 oraciones."
)

PRESETS: dict[str, dict] = {
    "baseline": {
        "rag": False,
        "system_prompt": PROMPT_BASELINE,
        "user_template": "{question}",
    },
    "rag-v1": {
        "rag": True,
        "top_k": 3,
        "tau": 0.5,
        "system_prompt": PROMPT_RAG_V1,
        "user_template": "CONTEXTO:\n{context}\n\nPREGUNTA: {question}",
    },
    "rag-v2": {
        "rag": True,
        "top_k": 3,
        "tau": 0.5,
        "system_prompt": PROMPT_RAG_V2,
        "user_template": "FUENTES:\n{context}\n\nPREGUNTA: {question}",
    },
}


def new_version_id(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return moment.strftime("v%Y%m%d_%H%M%S")


def build_config(name: str, llm_model: str, embed_model: str, option_overrides: dict | None = None) -> dict:
    if name not in PRESETS:
        raise ValueError(f"unknown version preset '{name}' (valid: {', '.join(PRESETS)})")
    preset = PRESETS[name]
    options = {**COMMON_OPTIONS, **(option_overrides or {})}
    config = {
        "name": name,
        "llm_model": llm_model,
        "embed_model": embed_model if preset["rag"] else None,
        "options": options,
        "abstain_text": ABSTAIN_TEXT,
        **preset,
    }
    config["prompt_sha256"] = prompt_hash(config)
    return config


def prompt_hash(config: dict) -> str:
    payload = json.dumps(
        {"system": config["system_prompt"], "user": config["user_template"]},
        ensure_ascii=False, sort_keys=True,
    )
    return sha256(payload)
