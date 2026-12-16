"""plan_action backend selection: the local ollama path stays the default."""

import importlib

from not_nova_act import planner

OBS = {"screenshot_png": b"", "candidates": [], "a11y": ""}


def test_plan_action_default_backend_is_ollama(monkeypatch):
    seen = {}

    def fake_ollama(task, obs, model, timeout):
        seen["model"] = model
        return planner.ActionPlan(action="wait")

    monkeypatch.delenv("NOT_NOVA_ACT_PLANNER_BACKEND", raising=False)
    try:
        importlib.reload(planner)
        assert planner.PLANNER_BACKEND == "ollama"
        monkeypatch.setattr(planner, "_plan_ollama", fake_ollama)
        assert planner.plan_action("t", OBS).action == "wait"
        assert seen["model"] == planner.PLANNER_MODEL
    finally:
        monkeypatch.undo()
        importlib.reload(planner)
