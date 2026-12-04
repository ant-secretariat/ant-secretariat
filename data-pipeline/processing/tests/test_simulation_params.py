"""get_simulation_params: GARCH 파라미터·시나리오 베타 (시뮬레이션 기획서 5절)."""
from datetime import date

import pytest

from processing.functions.get_simulation_params import get_simulation_params


class FakeConnection:
    """execute마다 준비한 행 목록을 순서대로 돌려준다(sim_params → sensitivities)."""

    def __init__(self, *results):
        self.results = list(results)
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def execute(self, query, params=None):
        self.queries.append((query, params))
        return self

    def fetchall(self):
        return self.results.pop(0)


def _use(monkeypatch, connection):
    monkeypatch.setattr("crawling.db.postgres.connect", lambda: connection)
    return connection


SIM_OK = (date(2026, 12, 1), "ok", "gjr_garch_fhs_v1", {"omega": 0.05, "std_resid": [0.1, -0.2]})
BETA = (date(2026, 12, 1), "USD_KRW", "multi", 2.0, 0.5, 3.5, False, 3.1)


def test_params_and_betas_until_as_of(monkeypatch):
    connection = _use(monkeypatch, FakeConnection([SIM_OK], [BETA]))

    result = get_simulation_params("005930", as_of="2026-12-03")

    assert connection.queries[0][1] == ("005930", "2026-12-03")           # as_of 이전 가장 최근
    assert "as_of <= %s::date" in connection.queries[0][0]
    assert result["params"] == {"as_of": "2026-12-01", "status": "ok", "status_reason": None,
                                "model_id": "gjr_garch_fhs_v1", "values": SIM_OK[3]}
    assert result["betas"] == {"as_of": "2026-12-01", "factors": [
        {"factor": "USD_KRW", "method": "multi", "beta": 2.0, "ci_low": 0.5, "ci_high": 3.5,
         "direction_uncertain": False, "factor_sigma": 3.1}]}
    assert result["reason"] is None and "error" not in result


def test_not_ok_params_give_reason_but_no_values(monkeypatch):
    sim = (date(2026, 12, 1), "not_converged", "gjr_garch_fhs_v1", {"status_reason": "nonstationary", "omega": 1})
    _use(monkeypatch, FakeConnection([sim], []))

    result = get_simulation_params("373220", as_of="2026-12-03")

    assert (result["params"]["status_reason"], result["params"]["values"], result["betas"]) == ("nonstationary", None, None)


def test_error_status_hides_exception_text(monkeypatch):
    sim = (date(2026, 12, 1), "error", "gjr_garch_fhs_v1", {"status_reason": "RuntimeError: postgresql://SECRET@host"})
    _use(monkeypatch, FakeConnection([sim], []))

    result = get_simulation_params("005930", as_of="2026-12-03")

    assert result["params"]["status"] == "error" and result["params"]["status_reason"] is None


def test_nothing_computed_by_as_of_is_no_data(monkeypatch):
    _use(monkeypatch, FakeConnection([], []))

    result = get_simulation_params("005930", as_of="2026-11-01")

    assert (result["params"], result["betas"], result["reason"]) == (None, None, "no_data")


def test_failure_is_not_no_data(monkeypatch, caplog):
    def fail():
        raise RuntimeError("postgresql://user:SECRET@host/db")

    monkeypatch.setattr("crawling.db.postgres.connect", fail)

    result = get_simulation_params("005930", as_of="2026-12-03")

    assert result["params"] is None and result["error"] == "simulation_params_unavailable"
    assert "SECRET" not in caplog.text


def test_rejects_bad_date(monkeypatch):
    _use(monkeypatch, FakeConnection())
    with pytest.raises(ValueError):
        get_simulation_params("005930", as_of="12/03")
