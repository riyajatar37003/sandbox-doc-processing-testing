"""Switch the LLM used by the deck evals (coherence, content fidelity) with one line.

Endpoints are the same lab gateways as visionnet/src/quality_grade.py:
    openai        gpt-5.4            (Azure OpenAI chat/completions)
    gemini_flash  gemini-3.5-flash   (Gemini generateContent format)
    claude        claude-fable-5-1   (Bedrock Converse format)

Use it without touching any eval code:

    import deck_eval.core.llm_switch as llm_switch
    llm_switch.use("claude")                      # openai | gemini_flash | claude; every LLMClient() now calls it
    # ...run coherence / content eval as usual (evaluate_coherence, batch_content_eval, ...)

Or call directly:  llm_switch.complete("prompt", provider="gemini_flash", images=["slide.png"])
Default provider: env LLM_PROVIDER, else "openai".

TLS verification is off for these gateways (as in quality_grade.py / llm.py); use only on the internal network.
"""
from __future__ import annotations

import base64
import mimetypes
import os
import time
from typing import List, Optional

import requests
import urllib3

urllib3.disable_warnings()

BASE_HEADERS = {"Content-Type": "application/json", "Accept": "application/json",
                "x-now-transaction-id": "dummy-transaction-id"}
PROVIDERS = {
    "openai": {"format": "openai", "headers": {}, "url": (
        "https://llmproxy-qe-gateway-carthagelab009.dva402.service-now.com"
        "/azure/openai/deployments/gpt-5.4/chat/completions?api-version=2023-05-15")},
    "gemini_flash": {"format": "gemini", "headers": {},
                     "url": "https://llmgateway-lab-default-snck8s001.dvb401.service-now.com/gcp/gemini/models/gemini-3.5-flash"},
    "claude": {"format": "claude", "url": (
        "https://llmproxy-qe-gateway-carthagelab007.dvb402.service-now.com/aws/claude/model/claude-fable-5-1"),
        "headers": {
            "Auth-Sub-Identities": "scope=sn_amz_bedrock_spk,user=system,source=javascript,client=InternalRESTClient",
            "X-SN-META": "smoke-test", "X-SNC-INTEGRATION-SOURCE": "dummy-integration-source",
            "X-Allow-Routing": "global"}},
}
TIMEOUT, MAX_TOKENS, RETRIES = 120, 4096, 3
_provider = os.environ.get("LLM_PROVIDER", "openai")


def _img(path: str):
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        return mime, base64.b64encode(f.read()).decode()


def _payload(fmt: str, prompt: str, images: List[str], system: Optional[str]) -> dict:
    imgs = [_img(p) for p in images]
    if fmt == "gemini":
        p = {"contents": [{"role": "user", "parts": [{"text": prompt}] +
                           [{"inlineData": {"mimeType": m, "data": b}} for m, b in imgs]}],
             "generation_config": {"thinkingConfig": {"includeThoughts": False, "thinkingBudget": 0},
                                   "temperature": 0.0, "maxOutputTokens": MAX_TOKENS, "candidateCount": 1}}
        if system: p["systemInstruction"] = {"parts": [{"text": system}]}
        return p
    if fmt == "claude":   # Bedrock Converse
        p = {"messages": [{"role": "user", "content": [{"text": prompt}] +
                           [{"image": {"format": m.split("/")[-1].replace("jpg", "jpeg"), "source": {"bytes": b}}} for m, b in imgs]}],
             "inferenceConfig": {"maxTokens": MAX_TOKENS}}
        if system: p["system"] = [{"text": system}]
        return p
    msgs = [{"role": "system", "content": system}] if system else []
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": f"data:{m};base64,{b}"}} for m, b in imgs]
    return {"messages": msgs + [{"role": "user", "content": content}],
            "temperature": 0, "seed": 0, "max_completion_tokens": MAX_TOKENS}


def _text(fmt: str, data: dict) -> str:
    if fmt == "gemini":
        return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought"))
    if fmt == "claude":
        return "".join(b["text"] for b in data["output"]["message"]["content"] if "text" in b)
    return data["choices"][0]["message"]["content"]


def complete(prompt: str, provider: Optional[str] = None, images: Optional[List[str]] = None,
             system: Optional[str] = None) -> str:
    """One chat completion on the chosen provider. images = optional list of image file paths."""
    name = provider or _provider
    if name not in PROVIDERS:
        raise ValueError(f"unknown provider {name!r}; choose from {list(PROVIDERS)}")
    cfg = PROVIDERS[name]
    payload = _payload(cfg["format"], prompt, images or [], system)
    headers = {**BASE_HEADERS, **cfg["headers"]}
    for attempt in range(RETRIES):
        try:
            r = requests.post(cfg["url"], headers=headers, json=payload, timeout=TIMEOUT, verify=False)
            r.raise_for_status()
            return _text(cfg["format"], r.json())
        except (requests.RequestException, KeyError) as e:
            if attempt == RETRIES - 1:
                raise RuntimeError(f"[{name}] LLM call failed: {e}") from e
            time.sleep(2 * (attempt + 1))


def use(provider: str) -> None:
    """Make every deck_eval LLMClient() (coherence, content eval, ...) call `provider` from now on."""
    global _provider
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; choose from {list(PROVIDERS)}")
    _provider = provider
    from deck_eval.core.llm_client import LLMClient
    LLMClient.complete = lambda self, prompt, model=None: complete(prompt)
    LLMClient.complete_vision = lambda self, prompt, image_path, model=None: complete(prompt, images=[image_path])
    LLMClient.complete_vision_multi = lambda self, prompt, image_paths, model=None: complete(prompt, images=list(image_paths))
