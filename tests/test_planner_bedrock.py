"""Bedrock planner backend: request shape and reply parsing, no network.

A fake Converse client stands in for bedrock-runtime. The live model call is
covered by tests/browser/test_ai_self_feedback.py behind RUN_AI_TESTS=1."""

import base64
import io

import pytest
from PIL import Image
from pydantic import ValidationError

from not_nova_act import planner


def _png(width=1200, height=800) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


OBS = {
    "screenshot_png": _png(),
    "candidates": [{"ref": "c1", "role": "button", "name": "Launch", "box": [1, 2, 3, 4]}],
    "a11y": "button Launch",
}


class FakeClient:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return {"output": {"message": {"role": "assistant",
                                       "content": [{"text": self.text}]}}}


def test_reply_parses_into_action_plan():
    client = FakeClient('{"action": "click", "target_ref": "c1", "confidence": 0.9}')
    plan = planner._plan_bedrock("press launch", OBS, "amazon.nova-lite-v1:0", 60,
                                 client=client)
    assert plan.action == "click"
    assert plan.target_ref == "c1"
    assert plan.confidence == 0.9


def test_fenced_reply_is_unwrapped():
    text = '```json\n{"action": "wait", "confidence": 0.5}\n```'
    plan = planner._plan_bedrock("wait", OBS, "amazon.nova-lite-v1:0", 60,
                                 client=FakeClient(text))
    assert plan.action == "wait"


def test_request_sends_jpeg_image_and_task_text():
    client = FakeClient('{"action": "done"}')
    planner._plan_bedrock("finish up", OBS, "amazon.nova-lite-v1:0", 60, client=client)
    call = client.calls[0]
    assert call["modelId"] == "amazon.nova-lite-v1:0"
    image_block, text_block = call["messages"][0]["content"]
    assert image_block["image"]["format"] == "jpeg"
    jpeg = image_block["image"]["source"]["bytes"]
    assert jpeg[:2] == b"\xff\xd8"
    assert Image.open(io.BytesIO(jpeg)).width == planner.PLAN_IMAGE_WIDTH
    assert "User task: finish up" in text_block["text"]
    assert "target_ref must be a ref from Candidates" in text_block["text"]
    assert call["inferenceConfig"]["temperature"] == 0.0


def test_invalid_action_fails_validation():
    client = FakeClient('{"action": "teleport"}')
    with pytest.raises(ValidationError):
        planner._plan_bedrock("x", OBS, "amazon.nova-lite-v1:0", 60, client=client)


def test_plan_action_dispatches_to_bedrock_when_selected(monkeypatch):
    seen = {}

    def fake_plan(task, obs, model, timeout, client=None):
        seen["model"] = model
        return planner.ActionPlan(action="done")

    monkeypatch.setattr(planner, "PLANNER_BACKEND", "bedrock")
    monkeypatch.setattr(planner, "BEDROCK_MODEL", "amazon.nova-lite-v1:0")
    monkeypatch.setattr(planner, "_plan_bedrock", fake_plan)
    assert planner.plan_action("t", OBS).action == "done"
    assert seen["model"] == "amazon.nova-lite-v1:0"


def test_bedrock_client_builds_without_a_named_profile():
    client = planner._bedrock(60, region="us-west-2", profile=None)
    assert client.meta.region_name == "us-west-2"
    assert client.meta.service_model.service_name == "bedrock-runtime"


def test_bedrock_client_cache_follows_its_arguments():
    a = planner._bedrock(60, region="us-west-2", profile=None)
    b = planner._bedrock(90, region="us-west-2", profile=None)
    c = planner._bedrock(60, region="us-east-1", profile=None)
    assert a is planner._bedrock(60, region="us-west-2", profile=None)
    assert a is not b
    assert c.meta.region_name == "us-east-1"


def test_unknown_backend_is_rejected(monkeypatch):
    monkeypatch.setattr(planner, "PLANNER_BACKEND", "carrier-pigeon")
    with pytest.raises(ValueError):
        planner.plan_action("t", OBS)


def test_planning_image_is_base64_of_the_same_jpeg():
    raw = planner._shrink_jpeg(OBS["screenshot_png"])
    assert base64.b64decode(planner._shrink_for_planning(OBS["screenshot_png"])) == raw
