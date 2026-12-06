"""Follow-up questions: detection, carrying scope over, search context, prompt and API."""

from __future__ import annotations

import pytest

import app.ask.service as svc
from app.ask.followup import is_followup, resolve
from app.ask.router import analyse
from app.ask.service import AskInput
from tests.test_ask import _resp, _service, api  # noqa: F401 - pytest fixtures
from tests.test_query_understanding import grid  # noqa: F401 - pytest fixture
from tests.test_retrieval import loaded  # noqa: F401 - pytest fixture

PREV = "Why was Max Verstappen penalised at the British Grand Prix?"


def _resolve(db, q: str, history: list[str]):
    scope = analyse(db, q)
    return scope, resolve(q, scope, history, lambda h: analyse(db, h))


@pytest.mark.parametrize("q,expected", [
    ("Why?", True), ("And the reason?", True), ("What about Leclerc?", True),
    ("Which rule did he break?", True), ("Was that decision appealed?", True),
    ("What is the penalty for exceeding it?", True),
    ("DRS detection zone", False),
    ("When may a driver rejoin the track after leaving it?", False),
    ("Can a driver leave his car on the track after a crash?", False),
    ("When may a driver rejoin after he leaves the track?", False),
    ("Did he gain an advantage by overtaking Tsunoda off the track?", True),
])
def test_followup_detection(grid, q, expected):  # noqa: F811
    assert is_followup(q, analyse(grid, q)) is expected


def test_followup_carries_event_and_driver(grid):  # noqa: F811
    s, f = _resolve(grid, "Which rule did he break?", [PREV])
    assert f.active and (s.event_id, s.driver_id) == ("2025-british-grand-prix", "max-verstappen")
    assert f.kept == ["British Grand Prix 2025", "Max Verstappen"] and f.previous == PREV
    # a newly named driver keeps the event only when phrased as a continuation
    s, f = _resolve(grid, "What about Leclerc?", [PREV])
    assert (s.event_id, s.driver_id) == ("2025-british-grand-prix", "charles-leclerc")
    # a newly named event: a new topic unless "he" etc. refers back
    s, f = _resolve(grid, "What happened in Austria?", [PREV])
    assert not f.active and (s.event_id, s.driver_id) == ("2025-austrian-grand-prix", None)
    s, f = _resolve(grid, "What did he do in Austria?", [PREV])
    assert f.active and (s.event_id, s.driver_id) == ("2025-austrian-grand-prix", "max-verstappen")


def test_followup_chains_and_limits(grid):  # noqa: F811
    s, f = _resolve(grid, "Was it appealed?", [PREV, "Why?"])  # carried through "Why?"
    assert (s.event_id, s.driver_id) == ("2025-british-grand-prix", "max-verstappen")
    s, f = _resolve(grid, "Why?", [])
    assert not f.active and s.event_id is None
    s, f = _resolve(grid, "DRS detection zone", [PREV])  # self-contained: starts afresh
    assert not f.active and s.event_id is None
    # only the last 4 turns count
    s, f = _resolve(grid, "Why?", [PREV, "a", "b", "c", "When may a driver rejoin the track?"])
    assert f.active and s.event_id is None


def test_service_uses_history_in_search_and_prompt(loaded, monkeypatch):  # noqa: F811
    monkeypatch.setattr(svc, "MIN_DENSE_SCORE", 0.0)
    prompts: list[str] = []

    def gen(req):
        prompts.append(req.prompt)
        return _resp({"status": "insufficient_evidence", "claims": [], "missing_information": "x"})

    prev = "Why was Test Driver Alpha penalised at the Synthetic Test Grand Prix in car 7?"
    res = _service(loaded, gen).ask(AskInput("Why?", include_synthetic=True, history=[prev]))
    assert res.follow_up and res.scope.driver_name == "Test Driver Alpha"
    assert res.warnings[0].startswith("Read as a follow-up to your previous question; kept "
                                      "Synthetic Test Grand Prix 2099, Test Driver Alpha")
    assert res.evidence and "Earlier questions in this conversation" in prompts[0]
    assert f"- {prev}" in prompts[0] and prompts[0].index(prev) < prompts[0].index("Question: Why?")
    # numbers the user wrote in earlier questions count as support for a claim
    ev, data = res.evidence, {"status": "answered", "claims": [
        {"text": "The question was about lap 9876.", "evidence_ids": [res.evidence[0].id]}]}
    assert svc.validate_answer(data, ev, "Why?")  # 9876 is in no evidence: rejected
    assert svc.validate_answer(data, ev, "What happened on lap 9876?\nWhy?") == []
    # without history the same question is not a follow-up and the prompt has no history
    prompts.clear()
    res = _service(loaded, gen).ask(AskInput("Why?", include_synthetic=True))
    assert not res.follow_up and all("Earlier questions" not in p for p in prompts)


def test_ask_api_accepts_history(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(svc, "MIN_DENSE_SCORE", 0.0)
    prev = "Why was Test Driver Alpha penalised at the Synthetic Test Grand Prix?"
    r = api.post("/api/v1/ask", json={"question": "Why?", "history": [prev],
                                      "filters": {"include_synthetic": True}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["coverage"]["follow_up"] is True
    assert body["coverage"]["driver"] == "Test Driver Alpha"
    too_many = api.post("/api/v1/ask", json={"question": "Why?", "history": ["a"] * 5})
    assert too_many.status_code == 422
    too_long = api.post("/api/v1/ask", json={"question": "Why?", "history": ["x" * 1001]})
    assert too_long.status_code == 422
