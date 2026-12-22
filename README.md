# Polymarket Football Value Scanner

Compares Polymarket football moneyline prices with an independent Poisson (Dixon-Coles style)
model built from football-data.co.uk results. Read-only: no API keys, no orders.

```bash
pip install -r requirements.txt
streamlit run app.py        # dashboard
python football_scanner.py  # terminal version
```

The model ignores injuries and line-ups and has not been backtested. Not financial advice.
Check the laws where you live before trading.
