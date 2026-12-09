"""Pluggable LLM/VLM client for the QuizBank pipeline.

Talks OpenAI-compatible chat-completions (`POST {base_url}/chat/completions`), which
covers Ollama, vLLM, LM Studio, OpenRouter, and most self-hosted open-source model
servers unchanged. Swapping to a different backend later (e.g. your own
GAIC-routed model) is just env vars -- no code changes:

    PPTX_EVAL_LLM_BASE_URL   default: http://localhost:11434/v1  (local Ollama)
    PPTX_EVAL_LLM_API_KEY    default: "ollama" (Ollama ignores it; real backends need a real key)
    PPTX_EVAL_LLM_MODEL      default: "llama3.1"   -- used for Construction + Exam Evaluation (text-only)
    PPTX_EVAL_VLM_MODEL      default: "llava"       -- used for per-slide Extraction (needs vision)

If your backend serves one model for both roles, set both env vars to that model
name. To go further and swap the transport itself (e.g. a native Anthropic/OpenAI
SDK, or your GAIC provider client) rather than an OpenAI-compatible HTTP endpoint,
implement `LLMClient`'s two methods against that SDK -- everything downstream
(quizbank/construct.py, quizbank/evaluate.py) only calls `complete()`/`complete_vision()`.

Internal ServiceNow GAIC backend (opt-in, VPN/internal network required):

    PPTX_EVAL_BACKEND         "ollama" (default) or "gaic" -- sets both text+vision
    PPTX_EVAL_TEXT_BACKEND    per-modality override, same values
    PPTX_EVAL_VISION_BACKEND  per-modality override, same values
    PPTX_EVAL_GAIC_VISION_URL   the gpt-5.4 QE gateway URL (image_vlm_request_lab.sh)
    PPTX_EVAL_GAIC_VISION_CACERT  path to the internal CA bundle for that gateway
                                  (mosaic_certs_lab/server-trusted.pem works)

Text and vision both go through `_complete_gaic_gateway()` -- the same plain
Azure-OpenAI-compatible endpoint, just with the image_url content part omitted for
text-only calls. No JWT, client cert, or capability provisioning needed for this
path; confirmed reading chart values correctly where local llava invented numbers.

`_complete_gaic_mosaic()` is a second, unused-by-default GAIC path (the Mosaic
capability API, mTLS client cert + Glide-JWT, same request shape as
evals/sandbox_doc_qa_ship/scripts/refresh_jwt.py's test_mosaic_curl). It's kept in
the code but not wired up as the "gaic" default for text because every capability
ID tried against it came back "no capability hierarchy found" for the lab instance
used to test it -- an instance-provisioning gap, not a code bug. Needs
PPTX_EVAL_MOSAIC_URL / PPTX_EVAL_MOSAIC_CERTS_DIR / PPTX_EVAL_MOSAIC_JWT /
PPTX_EVAL_GAIC_CAPABILITY_ID if you want to call it directly once a working
capability ID is confirmed.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
from dataclasses import dataclass
from typing import Optional

import requests

from deck_eval.core.config import DEFAULT_LLM_SETTINGS, LLMSettings


@dataclass
class LLMClient:
    settings: LLMSettings = DEFAULT_LLM_SETTINGS

    def complete(self, prompt: str, model: Optional[str] = None) -> str:
        """Text-only completion. Used by QuizBank Construction (Forensic Analyst,
        Critic, Exam Setter) and Quiz Evaluation, all of which reason over extracted
        text/Markdown rather than raw images."""
        if (self.settings.text_backend or self.settings.backend) == "gaic":
            # The gpt-5.4 gateway (image_vlm_request_lab.sh) is a plain Azure OpenAI
            # chat-completions endpoint -- no JWT/mTLS/capability provisioning needed,
            # and it's already confirmed reachable. Use it for text too (just omit the
            # image), rather than the Mosaic capability path, which is blocked right
            # now on capability-hierarchy provisioning for this lab instance (see
            # _complete_gaic_mosaic's docstring -- kept below, not deleted, in case
            # that gets sorted out and the capability route is wanted later).
            return self._complete_gaic_gateway(prompt)
        return self._chat(
            messages=[{"role": "user", "content": prompt}],
            model=model or self.settings.text_model,
        )

    def complete_vision(self, prompt: str, image_path: str, model: Optional[str] = None) -> str:
        """Vision completion for the Single Slide Extraction step (Fig 22), which must
        read the rendered slide image directly."""
        return self.complete_vision_multi(prompt, [image_path], model=model)

    def complete_vision_multi(self, prompt: str, image_paths: list[str], model: Optional[str] = None) -> str:
        """Vision completion over several images in ONE call (GAIC's gateway and
        OpenAI-compatible chat/completions both accept multiple image_url content
        parts per message). Used to batch several rendered slides into a single
        VLM call instead of one call per slide."""
        if (self.settings.vision_backend or self.settings.backend) == "gaic":
            return self._complete_gaic_gateway(prompt, image_paths)
        content: list = [{"type": "text", "text": prompt}]
        for image_path in image_paths:
            b64 = base64.b64encode(open(image_path, "rb").read()).decode("utf-8")
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
        return self._chat(
            messages=[{"role": "user", "content": content}],
            model=model or self.settings.vision_model,
        )

    def _chat(self, messages: list, model: str) -> str:
        resp = requests.post(
            f"{self.settings.base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": messages,
                "temperature": self.settings.temperature,
                "max_tokens": self.settings.max_tokens,
            },
            timeout=self.settings.request_timeout_s,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    def _complete_gaic_mosaic(self, prompt: str) -> str:
        """Text via the internal Mosaic capability API -- same mTLS client-cert +
        Glide-JWT request shape as refresh_jwt.py's test_mosaic_curl(). Requires
        PPTX_EVAL_MOSAIC_URL / PPTX_EVAL_MOSAIC_CERTS_DIR / PPTX_EVAL_MOSAIC_JWT /
        PPTX_EVAL_GAIC_CAPABILITY_ID -- all supplied by the caller, nothing
        instance-specific is hardcoded here."""
        s = self.settings
        missing = [n for n, v in [
            ("PPTX_EVAL_MOSAIC_URL", s.gaic_mosaic_url),
            ("PPTX_EVAL_MOSAIC_CERTS_DIR", s.gaic_mosaic_certs_dir),
            ("PPTX_EVAL_MOSAIC_JWT", s.gaic_mosaic_jwt),
            ("PPTX_EVAL_GAIC_CAPABILITY_ID", s.gaic_capability_id),
        ] if not v]
        if missing:
            raise RuntimeError(f"PPTX_EVAL_BACKEND=gaic text calls need env vars: {', '.join(missing)}")

        payload = {"capabilityRequests": [{
            "payload": {"textToSummarize": prompt},
            "capabilityId": s.gaic_capability_id,
        }]}
        result = subprocess.run(
            [
                "curl", "-s", "-w", "\n%{http_code}",
                "--key", f"{s.gaic_mosaic_certs_dir.rstrip('/')}/nextwavecs-mock.key.pem",
                "--cert", f"{s.gaic_mosaic_certs_dir.rstrip('/')}/nextwavecs-mock.chain.pem",
                "--cacert", f"{s.gaic_mosaic_certs_dir.rstrip('/')}/server-trusted.pem",
                "-H", "Content-Type: application/json",
                "-H", f"Glide-JWT: {s.gaic_mosaic_jwt}",
                "-X", "POST",
                "-d", json.dumps(payload),
                s.gaic_mosaic_url,
            ],
            capture_output=True, text=True, timeout=s.request_timeout_s,
        )
        output = result.stdout.strip()
        lines = output.rsplit("\n", 1)
        status_code, body = (lines[-1], lines[0]) if len(lines) > 1 else ("unknown", output)
        if status_code != "200":
            raise RuntimeError(f"Mosaic capability API HTTP {status_code}: {body[:1000]}")
        data = json.loads(body)
        return _extract_mosaic_text(data, s.gaic_capability_id)

    def _complete_gaic_gateway(self, prompt: str, image_paths: Optional[list[str]] = None) -> str:
        """Text AND vision via the internal Azure-OpenAI-compatible gpt-5.4 QE
        gateway -- same request shape as image_vlm_request_lab.sh, just with the
        image_url content parts omitted for text-only calls. Accepts multiple
        images in one call (confirmed the gateway handles several image_url
        content parts per message, same as OpenAI-compatible chat/completions).
        No JWT/mTLS/capability provisioning needed (unlike _complete_gaic_mosaic
        below), only the internal CA bundle for TLS verification
        (PPTX_EVAL_GAIC_VISION_CACERT, e.g. mosaic_certs_lab/server-trusted.pem)."""
        s = self.settings
        if not s.gaic_vision_url:
            raise RuntimeError("PPTX_EVAL_BACKEND=gaic calls need PPTX_EVAL_GAIC_VISION_URL")
        content: list = [{"type": "text", "text": prompt}]
        for image_path in (image_paths or []):
            b64 = base64.b64encode(open(image_path, "rb").read()).decode("utf-8")
            content.append({"image_url": {"url": f"data:image/png;base64,{b64}"}, "type": "image_url"})
        resp = requests.post(
            s.gaic_vision_url,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={
                "messages": [{"role": "user", "content": content}],
                "temperature": 0,
                "seed": 0,
                "max_completion_tokens": s.max_tokens,
                "response_format": None,
            },
            verify=s.gaic_vision_cacert or True,
            timeout=s.request_timeout_s,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


def _extract_mosaic_text(data: dict, capability_id: str) -> str:
    """Pulls the generated text out of a Mosaic capabilityRequests response.

    No successful response has actually been observed yet against this backend
    (every capability tried during setup came back VALIDATION_ERROR -- "no
    capability hierarchy found" for the given capabilityId/instance, an
    instance-provisioning gap, not a parsing issue). This checks the response
    shapes that would plausibly hold the answer; if none match, it raises with
    the full raw body rather than silently returning something wrong, so the
    real shape is visible the first time a call actually succeeds."""
    capabilities = data.get("capabilities", {})
    cap_result = capabilities.get(capability_id, {})
    for candidate in (
        cap_result.get("response"),
        cap_result.get("result"),
        cap_result.get("output"),
        data.get("response"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
        if isinstance(candidate, dict):
            for key in ("text", "answer", "content", "textToSummarize"):
                if isinstance(candidate.get(key), str) and candidate[key].strip():
                    return candidate[key]
    raise RuntimeError(
        f"Mosaic response for capability {capability_id!r} didn't match any known "
        f"success shape -- inspect and extend _extract_mosaic_text(). Raw body: "
        f"{json.dumps(data)[:1500]}"
    )


def extract_json(text: str) -> dict:
    """LLMs wrap JSON in prose or markdown fences fairly often; pull out the first
    top-level {...} object rather than assuming a clean response."""
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else text
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError(f"no JSON object found in LLM response: {text[:500]!r}")
    return json.loads(match.group(0))

def extract_json_list(text: str, key: str) -> list:
    """Pull a JSON ARRAY out of an LLM response, however it was wrapped.

    Handles: a bare `[...]`, a ```json fenced `[...]` (claude does this, and the original
    `raw.strip().startswith("[")` check missed it -> the whole stage crashed with
    "Extra data"), and an object like {"<key>": [...]}. Returns [] only when there is
    genuinely no array to be found.
    """
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", stripped, re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()
    if stripped.startswith("["):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    try:
        obj = extract_json(text)
        if isinstance(obj, dict) and isinstance(obj.get(key), list):
            return obj[key]
    except ValueError:
        pass
    match = re.search(r"\[.*\]", stripped, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return []

