"""
llm.py
Calls a local model through Ollama.

Defaults: model qwen3:8b, temperature 0. Override with environment variables
AGENT_MODEL, AGENT_TEMPERATURE and AGENT_SEED, or build a caller with
make_call_model() (the evaluation harness does this for each run).

Small models sometimes get stuck repeating one token in JSON mode, and Ollama
aborts the reply ("token repeat limit reached"). When that happens, the call is
retried ONCE without JSON mode and with a repeat penalty (the agent's parser
already extracts the JSON object from free text). Every fallback is counted in
STATS so the evaluation can report it. If the retry also fails, the error is
raised as a model OUTPUT error, which is different from Ollama being down.
"""

import os

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/chat")
MODEL_NAME = os.environ.get("AGENT_MODEL", "qwen3:8b")
TEMPERATURE = float(os.environ.get("AGENT_TEMPERATURE", "0"))
SEED = os.environ.get("AGENT_SEED", "")

STATS = {"json_mode_fallbacks": 0, "model_output_errors": 0}


class ModelOutputError(RuntimeError):
    """Ollama was reachable, but the model failed to produce a usable reply."""


def _post(body):
    response = requests.post(OLLAMA_URL, json=body, timeout=180)
    if response.status_code != 200:
        raise RuntimeError("Ollama HTTP " + str(response.status_code) + ": " + response.text[:500])
    return response.json()["message"]["content"]


def make_call_model(model=MODEL_NAME, temperature=TEMPERATURE, seed=None):
    options = {"temperature": temperature}
    if seed is not None and str(seed) != "":
        options["seed"] = int(seed)

    def call_model(messages):
        body = {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": "json",
            "options": options,
        }
        try:
            return _post(body)
        except RuntimeError as error:
            if "repeat limit" not in str(error):
                raise
        # Fallback: no JSON mode, mild repeat penalty.
        STATS["json_mode_fallbacks"] += 1
        retry = dict(body)
        retry.pop("format")
        retry["options"] = dict(options, repeat_penalty=1.15)
        try:
            return _post(retry)
        except RuntimeError as error:
            STATS["model_output_errors"] += 1
            raise ModelOutputError("model_output_error: " + str(error))

    return call_model


call_model = make_call_model(MODEL_NAME, TEMPERATURE, SEED)
