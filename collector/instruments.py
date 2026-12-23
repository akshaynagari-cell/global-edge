"""What is ranked, and where each instrument's data comes from."""

MAJORS = ["USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF"]
CROSSES = """EURUSD GBPUSD AUDUSD NZDUSD USDJPY USDCHF USDCAD EURGBP EURJPY EURCHF EURAUD EURNZD EURCAD GBPJPY
GBPCHF GBPAUD GBPNZD GBPCAD AUDJPY AUDCHF AUDCAD AUDNZD NZDJPY NZDCHF NZDCAD CADJPY CADCHF CHFJPY""".split()

NAMES = {"USD": "US Dollar", "EUR": "Euro", "GBP": "British Pound", "JPY": "Japanese Yen", "AUD": "Australian Dollar",
         "NZD": "New Zealand Dollar", "CAD": "Canadian Dollar", "CHF": "Swiss Franc"}
CURRENCY_TV = {"USD": "TVC:DXY", "EUR": "TVC:EXY", "GBP": "TVC:BXY", "JPY": "TVC:JXY", "AUD": "TVC:AXY",
               "NZD": "TVC:ZXY", "CAD": "TVC:CXY", "CHF": "TVC:SXY"}

# CFTC contract codes (legacy futures-only report)
CURRENCY_COT = {"USD": "098662", "EUR": "099741", "GBP": "096742", "JPY": "097741", "AUD": "232741",
                "NZD": "112741", "CAD": "090741", "CHF": "092741"}
CURRENCY_ETF = {"USD": "UUP", "EUR": "FXE", "GBP": "FXB", "JPY": "FXY", "AUD": "FXA", "CAD": "FXC", "CHF": "FXF"}

# id, name, class, yahoo symbol, TradingView symbol, COT code, option ETF, macro area (indices only)
_OTHERS = [
    ("SPX", "S&P 500", "index", "^GSPC", "SP:SPX", "13874A", "SPY", "USD"),
    ("NAS100", "Nasdaq 100", "index", "^NDX", "NASDAQ:NDX", "209742", "QQQ", "USD"),
    ("US30", "Dow Jones 30", "index", "^DJI", "DJ:DJI", "124603", "DIA", "USD"),
    ("RUSSELL", "Russell 2000", "index", "^RUT", "TVC:RUT", "239742", "IWM", "USD"),
    ("GER40", "Germany 40", "index", "^GDAXI", "XETR:DAX", None, None, "EUR"),
    ("UK100", "UK 100", "index", "^FTSE", "TVC:UKX", None, None, "GBP"),
    ("JP225", "Japan 225", "index", "^N225", "TVC:NI225", None, None, "JPY"),
    ("EU50", "Euro Stoxx 50", "index", "^STOXX50E", "TVC:SX5E", None, None, "EUR"),
    ("XAUUSD", "Gold", "metal", "GC=F", "TVC:GOLD", "088691", "GLD", None),
    ("XAGUSD", "Silver", "metal", "SI=F", "TVC:SILVER", "084691", "SLV", None),
    ("COPPER", "Copper", "metal", "HG=F", "COMEX:HG1!", "085692", "CPER", None),
    ("PLATINUM", "Platinum", "metal", "PL=F", "TVC:PLATINUM", "076651", "PPLT", None),
    ("PALLADIUM", "Palladium", "metal", "PA=F", "TVC:PALLADIUM", "075651", None, None),
    ("USOIL", "WTI Crude Oil", "energy", "CL=F", "TVC:USOIL", "067651", "USO", None),
    ("UKOIL", "Brent Crude Oil", "energy", "BZ=F", "TVC:UKOIL", None, None, None),
    ("NATGAS", "Natural Gas", "energy", "NG=F", "NYMEX:NG1!", "023651", "UNG", None),
    ("BTCUSD", "Bitcoin", "crypto", "BTC-USD", "BITSTAMP:BTCUSD", "133741", "IBIT", None),
    ("ETHUSD", "Ether", "crypto", "ETH-USD", "BITSTAMP:ETHUSD", "146021", "ETHA", None),
    ("US10Y", "US 10-Year Note", "bond", "ZN=F", "CBOT:ZN1!", "043602", "TLT", None),
    ("DXY", "US Dollar Index", "dollar", "DX-Y.NYB", "TVC:DXY", "098662", "UUP", None),
]


def _build():
    out = [{"id": c, "name": NAMES[c], "class": "currency", "symbol": None, "tv": CURRENCY_TV[c],
            "cot": CURRENCY_COT.get(c), "etf": CURRENCY_ETF.get(c), "area": c} for c in MAJORS]
    for p in CROSSES:
        base, quote = p[:3], p[3:]
        out.append({"id": p, "name": f"{NAMES[base]} / {NAMES[quote]}", "class": "fx", "base": base, "quote": quote,
                    "symbol": p + "=X", "tv": "FX:" + p, "cot": None, "etf": None,
                    "area": None})
    keys = ("id", "name", "class", "symbol", "tv", "cot", "etf", "area")
    return out + [dict(zip(keys, row)) for row in _OTHERS]


INSTRUMENTS = _build()
BY_ID = {i["id"]: i for i in INSTRUMENTS}
PRICE_SYMBOLS = {i["id"]: i["symbol"] for i in INSTRUMENTS if i["symbol"]}
COT_CODES = sorted({i["cot"] for i in INSTRUMENTS if i["cot"]})
ETFS = sorted({i["etf"] for i in INSTRUMENTS if i["etf"]})
