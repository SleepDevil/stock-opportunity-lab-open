# Backend Scripts

Utility scripts for local data maintenance and read-only portfolio synchronization:

- `sync_portfolio_qmt.py`: Read-only local QMT log parser and portfolio/L1 quote mirror.
- `sync_portfolio_adb.py`: Optional Android brokerage UI read-only portfolio sync helper.
- `sync_portfolio_image.py`: Remote portfolio screenshot sync CLI (configured via environment variables).
- `update_stock_search_directory.py`: Stock search directory updater.

You can place additional custom screening or scheduled automation scripts in this directory and invoke them with `PYTHONPATH=backend python backend/scripts/<script>.py`.
