import pandas as pd
import pytest

from app.services.financials import (
    enrich_indicator_rows,
    enrich_statement_comparisons,
    percentage_change,
    run_stock_financials,
)


def demingli_rows():
    return [
        {"report_date": "20260930", "revenue": 28555260110.13, "net_profit": 8745688431.00},
        {"report_date": "20260630", "revenue": 16910558920.73, "net_profit": 6017114995.48},
        {"report_date": "20260331", "revenue": 7538357736.63, "net_profit": 3346185437.62},
        {"report_date": "20251231", "revenue": 10789100246.68, "net_profit": 688329031.23},
        {"report_date": "20250930", "revenue": 6659109690.74, "net_profit": -27076510.69},
        {"report_date": "20250630", "revenue": 4109036587.28, "net_profit": -117945626.96},
        {"report_date": "20250331", "revenue": 1252045531.07, "net_profit": -69087664.28},
    ]


def test_official_cumulative_growth_and_single_quarter_growth_use_matching_periods():
    rows = enrich_statement_comparisons(demingli_rows())
    current = rows[0]
    assert current["revenue_growth"] == 328.81
    assert current["net_profit_growth"] == 32399.91
    assert current["quarter_revenue"] == 11644701189.40
    assert current["quarter_net_profit"] == 2728573435.52
    assert current["revenue_qoq_growth"] == 24.25
    assert current["net_profit_qoq_growth"] == 2.16
    enriched = enrich_indicator_rows([{"report_date": "20260930", "net_profit_growth": None}], rows)[0]
    assert enriched["net_profit_growth"] == 32399.91
    assert enriched["revenue_qoq_growth"] == 24.25


def test_first_quarter_compares_against_prior_year_fourth_quarter():
    rows = enrich_statement_comparisons([
        {"report_date": "20260331", "revenue": 33, "net_profit": 1},
        {"report_date": "20251231", "revenue": 100, "net_profit": 10},
        {"report_date": "20250930", "revenue": 70, "net_profit": 12},
    ])
    assert rows[0]["quarter_revenue"] == 33
    assert rows[0]["revenue_qoq_growth"] == 10
    assert rows[0]["net_profit_qoq_growth"] == 150


def test_missing_intermediate_quarter_is_not_replaced_by_the_previous_available_report():
    rows = enrich_statement_comparisons([
        {"report_date": "20260930", "revenue": 200, "net_profit": 10},
        {"report_date": "20260331", "revenue": 50, "net_profit": 2},
    ])
    assert rows[0]["quarter_revenue"] is None
    assert rows[0]["revenue_qoq_growth"] is None
    assert rows[0]["net_profit_qoq_growth"] is None


@pytest.mark.parametrize(
    ("current", "previous", "expected"),
    [(0, 100, -100), (-60, -100, 40), (100, -100, 200), (1, 0, None), (None, 1, None)],
)
def test_zero_and_loss_bases_are_explicit(current, previous, expected):
    assert percentage_change(current, previous) == expected


def test_missing_prior_period_keeps_upstream_yoy_but_zero_base_clears_it():
    rows = enrich_statement_comparisons([
        {"report_date": "20260930", "revenue": 100, "revenue_growth": 42, "net_profit": 10, "net_profit_growth": 50},
        {"report_date": "20250930", "net_profit": 0},
    ])
    assert rows[0]["revenue_growth"] == 42
    assert rows[0]["net_profit_growth"] is None


def test_service_computes_using_full_history_before_display_window_is_truncated():
    class Provider:
        def financial_report(self, symbol, statement):
            if statement != "利润表":
                return pd.DataFrame()
            return pd.DataFrame([
                {"报告日": row["report_date"], "营业收入": row["revenue"],
                 "归属于母公司所有者的净利润": row["net_profit"]}
                for row in demingli_rows()
            ])

        def financial_indicators(self, *args):
            return pd.DataFrame([{"日期": "20250930"}])

        def disclosure_reports(self, *args, **kwargs):
            return pd.DataFrame()

    result = run_stock_financials(Provider(), "001309", years=1)
    assert len(result["statements"]) == 4
    assert result["summary"]["latest_revenue_growth"] == 328.81
    assert result["summary"]["latest_net_profit_growth"] == 32399.91
    assert result["summary"]["latest_revenue_qoq_growth"] == 24.25
    assert result["summary"]["latest_net_profit_qoq_growth"] == 2.16
    assert result["statements"][-1]["quarter_revenue"] == 4129990555.94
    assert result["statements"][-1]["revenue_qoq_growth"] is not None
    assert result["indicators"][0]["report_date"] == "20250930"
    assert result["indicators"][0]["net_profit_qoq_growth"] is not None
