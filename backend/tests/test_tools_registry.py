"""도구 레지스트리 (tools/registry.py, 오케스트레이터 기획서 8장)."""
import asyncio
from typing import Optional

import pytest

from core.errors import InvalidRequestError
from tools import registry
from tools.registry import ToolSpec, error_of, invoke


def _fake(ticker: str, as_of: Optional[str] = None, relational_db=None) -> dict:
    if ticker == "boom":
        raise RuntimeError("postgres://secret")
    if ticker == "down":
        return {"ticker": ticker, "error": "price_unavailable"}
    return {"ticker": ticker, "as_of": as_of, "reason": None if as_of else "no_data"}


@pytest.fixture(autouse=True)
def fake_tool(monkeypatch):
    monkeypatch.setattr(registry, "_TOOLS", {})
    registry.register(ToolSpec(name="fake", description="테스트", fn=_fake, allowed_callers=frozenset({"debate"})))


def run(coro):
    return asyncio.run(coro)


def test_invoke_returns_data_and_keeps_function_defaults():
    result = run(invoke("fake", {"ticker": "005930"}, caller="debate"))
    assert result.data == {"ticker": "005930", "as_of": None, "reason": "no_data"} and result.error is None


def test_failure_is_error_not_empty_data():
    assert run(invoke("fake", {"ticker": "down"}, caller="debate")).error == "price_unavailable"
    raised = run(invoke("fake", {"ticker": "boom"}, caller="debate"))
    assert raised.data is None and raised.error == "fake_failed"


def test_args_and_caller_are_checked():
    with pytest.raises(InvalidRequestError):
        run(invoke("fake", {"ticker": "005930"}, caller="trend_report"))
    with pytest.raises(InvalidRequestError):
        run(invoke("fake", {}, caller="debate"))  # 필수 인자 없음
    with pytest.raises(InvalidRequestError):
        run(invoke("fake", {"ticker": "005930", "relational_db": object()}, caller="debate"))  # 주입 인자는 열지 않음
    with pytest.raises(InvalidRequestError):
        run(invoke("nope", {}, caller="debate"))


def test_error_of_separates_no_data_from_failure():
    assert error_of({"reason": "no_data"}) is None
    assert error_of({"results": [], "reason": "search_unavailable"}) == "search_unavailable"
    assert error_of({"alternatives": None, "error": "alternatives_unavailable"}) == "alternatives_unavailable"


def test_mvp_tools_register_with_schemas(monkeypatch):
    import importlib
    import sys

    sys.modules.pop("tools.specs", None)
    importlib.import_module("tools.specs")
    names = {spec.name for spec in registry.list_for("trend_report")}
    assert {"resolve_company", "get_agent_context", "search_documents", "suggest_alternatives", "get_metric"} <= names
    assert len(names) == 15
    assert "relational_db" not in registry.get("get_price_data").args_schema.model_fields
    # 시뮬레이션 엔진 입력은 시뮬레이션만 부른다
    assert "get_simulation_params" not in names
    assert "get_simulation_params" in {spec.name for spec in registry.list_for("simulation")}
