# Backend Scripts (Open-Core)

This public repository ships the platform base and general-purpose tooling:

- `sync_portfolio_qmt.py`: Read-only local QMT log parser and portfolio/L1 quote mirror.
- `sync_portfolio_adb.py`: Optional Android brokerage UI read-only portfolio sync helper.
- `sync_portfolio_image.py`: Remote portfolio screenshot sync CLI (configured via environment variables).
- `update_stock_search_directory.py`: Stock search directory updater.

Live A-share alpha strategies, tail-end/morning screening scripts, intraday radar, sector anti-nuke diagnostics, three-track outcome auditing, and private trading discipline rules are maintained separately outside the public repository.
