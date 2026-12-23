from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.config import CONFIG
from app.services.client_auth import ClientAuthError, require_client_auth
from app.services.regulatory_alerts import load_regulatory_alerts
from app.services.regulatory_rules import RULE_EFFECTIVE_DATE
from app.services.stock_quotes import SHANGHAI_TZ
from app.services.watchlist_schedule import get_server_watchlist
from app.utils import normalize_trade_date


router = APIRouter()


@router.get("/api/regulatory-alerts")
def regulatory_alerts(request: Request, date: str | None = None, user_email: str | None = None, refresh: bool = False) -> dict[str, Any]:
    try:
        user_email = (user_email or "").strip()
        if user_email:
            require_client_auth(request, CONFIG)
        today = datetime.now(SHANGHAI_TZ).strftime("%Y%m%d")
        trade_date = normalize_trade_date(date or today)
        if not RULE_EFFECTIVE_DATE <= trade_date <= today:
            raise ValueError("请选择2026年7月6日起至今的交易日期，避免套用不同版本的异动规则")
        stocks = get_server_watchlist(CONFIG, user_email)["stocks"] if user_email else []
        return load_regulatory_alerts(CONFIG, trade_date, stocks, refresh=refresh)
    except ClientAuthError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="异动数据暂不可用，请稍后刷新") from exc
