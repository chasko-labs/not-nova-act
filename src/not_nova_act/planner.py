"""Planner: observation -> strict JSON action. Two backends behind plan_action.

bedrock: an amazon nova vision model on Bedrock Converse (opt in with
NOT_NOVA_ACT_PLANNER_BACKEND=bedrock).
ollama (default): a local qwen3-vl model over the ollama HTTP API.
Both use prompt-level JSON discipline and parse the reply the same way."""

from __future__ import annotations

import functools
import json
import os
from typing import Any, Literal

from pydantic import BaseModel, Field

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
PLANNER_MODEL = os.environ.get("NOT_NOVA_ACT_PLANNER_MODEL", "qwen3-vl:8b")

PLANNER_BACKEND = os.environ.get("NOT_NOVA_ACT_PLANNER_BACKEND", "ollama")
BEDROCK_MODEL = os.environ.get("NOT_NOVA_ACT_BEDROCK_MODEL", "amazon.nova-lite-v1:0")
BEDROCK_REGION = os.environ.get("NOT_NOVA_ACT_BEDROCK_REGION", "us-west-2")
# Unset means the boto3 default credential chain. This box sets it to
# jitsi-video-hosting in the service environment, not in code.
BEDROCK_PROFILE = os.environ.get("NOT_NOVA_ACT_BEDROCK_PROFILE") or None


class ActionPlan(BaseModel):
    action: Literal["click", "fill", "select", "scroll", "goto", "wait", "done"]
    target_ref: str = ""
    text: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


def _prompt(task: str, obs: dict[str, Any]) -> str:
    lines = [
        "You are a browser operator. Output ONE JSON object only, no prose:",
        '{"action": "click|fill|select|scroll|goto|wait|done", '
        '"target_ref": "cN", "text": "value for fill/select/goto", '
        '"confidence": 0.0-1.0}',
        "target_ref must be a ref from Candidates (for example c1), not a name.",
        f"User task: {task}",
        "Candidates:",
    ]
    for c in obs.get("candidates", []):
        lines.append(f'  {c["ref"]}: {c["role"]} name="{c["name"]}" box={c["box"]}')
    a11y = str(obs.get("a11y", ""))[:1500]
    if a11y:
        lines.append("Accessibility tree (structure reference):")
        lines.append(a11y)
    lines.append("Reply with the JSON object only.")
    return "\n".join(lines)


def _extract_json(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        text = text.rsplit("```", 1)[0]
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start:end + 1]
    return text


PLAN_IMAGE_WIDTH = 768


def _shrink_jpeg(png_bytes: bytes) -> bytes:
    """Downscale to JPEG for fast prefill on partial GPU offload. Full-res
    screenshots stay in artifacts; planning never needs them."""
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    if im.width > PLAN_IMAGE_WIDTH:
        im = im.resize((PLAN_IMAGE_WIDTH, int(im.height * PLAN_IMAGE_WIDTH / im.width)))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def _shrink_for_planning(png_bytes: bytes) -> str:
    import base64

    return base64.b64encode(_shrink_jpeg(png_bytes)).decode()


@functools.lru_cache(maxsize=8)
def _bedrock_for(timeout: int, region: str, profile: str | None) -> Any:
    import boto3
    from botocore.config import Config

    session = boto3.Session(profile_name=profile, region_name=region)
    return session.client(
        "bedrock-runtime",
        config=Config(read_timeout=timeout, retries={"max_attempts": 2}),
    )


def _bedrock(timeout: int, region: str = BEDROCK_REGION,
             profile: str | None = BEDROCK_PROFILE) -> Any:
    """Bedrock-runtime client, cached per (timeout, region, profile). A named
    profile comes from ~/.aws/config; credentials are never read from code."""
    return _bedrock_for(timeout, region, profile)


def _plan_bedrock(task: str, obs: dict[str, Any], model: str, timeout: int,
                  client: Any = None) -> ActionPlan:
    if client is None:
        client = _bedrock(timeout)
    jpeg = _shrink_jpeg(obs["screenshot_png"])
    response = client.converse(
        modelId=model,
        messages=[{"role": "user", "content": [
            {"image": {"format": "jpeg", "source": {"bytes": jpeg}}},
            {"text": _prompt(task, obs)},
        ]}],
        inferenceConfig={"maxTokens": 300, "temperature": 0.0},
    )
    text = "".join(
        block.get("text", "")
        for block in response["output"]["message"]["content"]
    )
    return ActionPlan.model_validate_json(_extract_json(text))


def _plan_ollama(task: str, obs: dict[str, Any], model: str, timeout: int) -> ActionPlan:
    import httpx

    shot_b64 = _shrink_for_planning(obs["screenshot_png"])
    body = {"model": model, "prompt": _prompt(task, obs),
            "images": [shot_b64], "stream": False,
            "think": False, "options": {"num_ctx": 8192}}
    r = httpx.post(f"{OLLAMA_URL}/api/generate", json=body, timeout=timeout)
    r.raise_for_status()
    text = r.json().get("response", "")
    return ActionPlan.model_validate_json(_extract_json(text))


def plan_action(task: str, obs: dict[str, Any],
                model: str | None = None, timeout: int = 280) -> ActionPlan:
    """One planner call on the configured backend. Raises on transport or
    parse failure (caller retries). model=None picks the backend default."""
    if PLANNER_BACKEND == "ollama":
        return _plan_ollama(task, obs, model or PLANNER_MODEL, timeout)
    if PLANNER_BACKEND == "bedrock":
        return _plan_bedrock(task, obs, model or BEDROCK_MODEL, timeout)
    raise ValueError(f"unknown NOT_NOVA_ACT_PLANNER_BACKEND: {PLANNER_BACKEND}")
