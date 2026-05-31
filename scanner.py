import ccxt
import time
import sys
from datetime import datetime
from typing import List, Optional, Dict, Any

# ---------- parameters ----------
MIN_FVG_PCT     = 0.3      # Minimum FVG size in %
MAX_FVG_PCT     = 100.00   # Maximum FVG size in %
CONFIRM_CLOSE_PCT = 0.02   # Confirm close within 2% of inversion candle
FRESH_CANDLES   = 30
MAX_CANDLES     = 200
SCAN_INTERVAL   = 300
TOP_PAIRS       = 200
TIMEFRAMES      = ['5m', '15m', '1h']

# ---------- deduplication ----------
seen_signals: Dict[str, set] = {}   # key: "SYMBOL_TF", value: set of candle timestamps (ms)

# ---------- fallback pairs (if ticker fetch fails) ----------
FALLBACK_PAIRS = [
    "BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT",
    "DOGE/USDT", "ADA/USDT", "AVAX/USDT", "DOT/USDT", "MATIC/USDT",
    "LINK/USDT", "UNI/USDT", "SHIB/USDT", "LTC/USDT", "ATOM/USDT",
    "ETC/USDT", "XLM/USDT", "BCH/USDT", "ALGO/USDT", "VET/USDT",
    "ICP/USDT", "FIL/USDT", "TRX/USDT", "NEAR/USDT", "FTM/USDT",
    "SAND/USDT", "MANA/USDT", "AXS/USDT", "GALA/USDT", "PEOPLE/USDT",
]

def log(msg, level="INFO"):
    icons = {"INFO": "ℹ️", "SUCCESS": "✅", "WARNING": "⚠️", "ERROR": "❌"}
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{icons.get(level,'ℹ️')} [{ts}] {msg}")

def log_progress(symbol):
    ts = datetime.now().strftime("%H:%M:%S")
    sys.stdout.write(f"\r⏳ [{ts}] Scanning: {symbol:<15}")
    sys.stdout.flush()

def body(c):
    """Тело свечи = |close - open|"""
    return abs(c[4] - c[1])

def detect_fbo_ifvg(candles, symbol, tf):
    """
    6-свечной паттерн FBO & IFVG:
    
    C1, C2 - формируют FVG
    C3 - sweep/FBO (1 свеча, снимает ликвидность, не соприкасается с C1)
    I1, I2, I3 - формируют IFVG
    POE - точка входа
    
    Структура индексов:
    idx_c1 = idx_poe - 6
    idx_c2 = idx_poe - 5
    idx_c3 = idx_poe - 4  (orig_impulse_open = c3[1])
    idx_i1 = idx_poe - 3
    idx_i2 = idx_poe - 2
    idx_i3 = idx_poe - 1
    idx_poe = idx_poe
    """
    n = len(candles)
    if n < 10:  # минимум 6 свечей + запас
        return None
    
    search_end = n - 1
    search_start = max(6, n - FRESH_CANDLES)
    
    for idx_poe in range(search_end, search_start - 1, -1):
        # Получаем все 6 свечей
        idx_i3 = idx_poe - 1
        idx_i2 = idx_poe - 2
        idx_i1 = idx_poe - 3
        idx_c3 = idx_poe - 4
        idx_c2 = idx_poe - 5
        idx_c1 = idx_poe - 6
        
        if idx_c1 < 0:
            continue
        
        c1 = candles[idx_c1]
        c2 = candles[idx_c2]
        c3 = candles[idx_c3]
        i1 = candles[idx_i1]
        i2 = candles[idx_i2]
        i3 = candles[idx_i3]
        poe = candles[idx_poe]
        
        orig_impulse_open = c3[1]  # open свечи C3
        
        # ===== Определяем тип FVG =====
        # FVG UP (медвежий): c1[high] > c2[low]
        # FVG DOWN (бычий): c1[low] < c2[high]
        
        fvg_up = c1[2] > c2[3]      # медвежий (разворот на SHORT)
        fvg_down = c1[3] < c2[2]    # бычий (разворот на LONG)
        
        if not (fvg_up or fvg_down):
            continue
        
        # ===== Проверка: C3 и C1 не соприкасаются =====
        if fvg_up:
            # FVG UP: C1 high > C2 low
            # C3 не должна соприкасаться: C3 должна быть ниже C1 low
            if c3[2] >= c1[3]:  # C3 high >= C1 low -> соприкасаются
                continue
        elif fvg_down:
            # FVG DOWN: C1 low < C2 high
            # C3 не должна соприкасаться: C3 должна быть выше C1 high
            if c3[3] <= c1[2]:  # C3 low <= C1 high -> соприкасаются
                continue
        
        # ===== FVG UP (SHORT) =====
        if fvg_up:
            direction = "SHORT"
            
            # Проверка из ТЗ: if c1[2] < c3[3]: continue (для FVG up)
            if c1[2] < c3[3]:
                continue
            
            # FVG зона: от c2[low] до c1[high]
            fvg_low = c2[3]
            fvg_high = c1[2]
            
            # Валидация FVG размера
            if fvg_high <= fvg_low:
                continue
            
            fvg_size_pct = ((fvg_high - fvg_low) / fvg_low) * 100
            if not (MIN_FVG_PCT <= fvg_size_pct <= MAX_FVG_PCT):
                continue
            
            # C3 должна пробить fvg_high (sweep)
            if c3[2] <= fvg_high:
                continue
            
            fbo_level = c3[2]  # high свечи C3
            
            # ===== IFVG SHORT Проверки (FVG bull → IFVG bear) =====
            
            # Из ТЗ: if i2[4] < i2[1]: continue (i2 должна быть медвежьей)
            if i2[4] < i2[1]:
                continue
            
            # Из ТЗ: if i1[3] > i3[2]: continue
            if i1[3] > i3[2]:
                continue
            
            # Из ТЗ: if i2[4] < orig_impulse_open: continue
            if i2[4] < orig_impulse_open:
                continue
            
            # Тело i2 > Тело c2
            if body(i2) <= body(c2):
                continue
            
            # i2 должна закрыться выше open c2 (для медвежего FVG - SHORT)
            if i2[4] <= c2[1]:
                continue
            
            # Проверка i3:
            # - Тело < 50% от i2
            if body(i3) >= body(i2) * 0.5:
                continue
            
            # - Закрытие в пределах 2% от i2[4]
            close_diff = abs(i3[4] - i2[4])
            close_diff_pct = (close_diff / i2[4]) * 100
            if close_diff_pct > CONFIRM_CLOSE_PCT * 100:
                continue
            
            sl = fbo_level
            entry_price = poe[1]  # POE open
            risk = abs(entry_price - sl)
            
            if risk == 0:
                continue
            
            tp = entry_price - risk * 2.0
        
        # ===== FVG DOWN (LONG) =====
        elif fvg_down:
            direction = "LONG"
            
            # Проверка из ТЗ: if c3[2] < c1[3]: continue (для FVG down)
            if c3[2] < c1[3]:
                continue
            
            # FVG зона: от c1[low] до c2[high]
            fvg_low = c1[3]
            fvg_high = c2[2]
            
            # Валидация FVG размера
            if fvg_high <= fvg_low:
                continue
            
            fvg_size_pct = ((fvg_high - fvg_low) / fvg_low) * 100
            if not (MIN_FVG_PCT <= fvg_size_pct <= MAX_FVG_PCT):
                continue
            
            # C3 должна пробить fvg_low (sweep)
            if c3[3] >= fvg_low:
                continue
            
            fbo_level = c3[3]  # low свечи C3
            
            # ===== IFVG LONG Проверки (FVG bear → IFVG bull) =====
            
            # Из ТЗ: if i2[4] > i2[1]: continue (i2 должна быть бычьей)
            if i2[4] > i2[1]:
                continue
            
            # Из ТЗ: if i3[3] > i1[2]: continue
            if i3[3] > i1[2]:
                continue
            
            # Из ТЗ: if i2[4] > orig_impulse_open: continue
            if i2[4] > orig_impulse_open:
                continue
            
            # Тело i2 > Тело c2
            if body(i2) <= body(c2):
                continue
            
            # i2 должна закрыться ниже open c2 (для бычего FVG - LONG)
            if i2[4] >= c2[1]:
                continue
            
            # Проверка i3:
            # - Тело < 50% от i2
            if body(i3) >= body(i2) * 0.5:
                continue
            
            # - Закрытие в пределах 2% от i2[4]
            close_diff = abs(i3[4] - i2[4])
            close_diff_pct = (close_diff / i2[4]) * 100
            if close_diff_pct > CONFIRM_CLOSE_PCT * 100:
                continue
            
            sl = fbo_level
            entry_price = poe[1]  # POE open
            risk = abs(entry_price - sl)
            
            if risk == 0:
                continue
            
            tp = entry_price + risk * 2.0
        
        else:
            continue
        
        # ===== СИГНАЛ НАЙДЕН =====
        return {
            "direction": direction,
            "symbol": symbol,
            "timeframe": tf,
            "fvg_low": round(fvg_low, 8),
            "fvg_high": round(fvg_high, 8),
            "fvg_size_pct": round(fvg_size_pct, 3),
            "fbo_level": round(fbo_level, 8),
            "entry_price": round(entry_price, 8),
            "sl": round(sl, 8),
            "tp": round(tp, 8),
            "risk_pct": round(risk / entry_price * 100, 2),
            "candle_timestamp": poe[0],
            "signal_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    
    return None

def print_signal(s):
    arrow = "▲ LONG" if s['direction'] == "LONG" else "▼ SHORT"
    print("\n" + "═" * 70)
    print(f"  🚀  FBO & IFVG СИГНАЛ  {arrow}")
    print("═" * 70)
    print(f"  Пара              : {s['symbol']}  [{s['timeframe']}]")
    print(f"  FVG зона          : {s['fvg_low']} → {s['fvg_high']}  ({s['fvg_size_pct']}%)")
    print(f"  FBO (Sweep)       : {s['fbo_level']}")
    print(f"  Entry (POE)       : {s['entry_price']}")
    print(f"  SL                : {s['sl']}  ({s['risk_pct']}%)")
    print(f"  TP                : {s['tp']}  (RR 1:2)")
    print(f"  Время             : {s['signal_time']}")
    print("═" * 70 + "\n")

def get_exchange():
    """Create a Binance spot exchange with explicit spot forcing."""
    ex = ccxt.binance({
        'enableRateLimit': True,
        'options': {
            'defaultType': 'spot',
        }
    })
    try:
        ex.load_markets(params={'type': 'spot'})
    except Exception as e:
        log(f"Не удалось загрузить spot-рынки: {e}", "WARNING")
    return ex

def get_top_pairs(ex):
    """Fetch top USDT pairs with spot‑only fallback."""
    try:
        tickers = ex.fetch_tickers()
        pairs = [
            (sym, t.get('quoteVolume', 0))
            for sym, t in tickers.items()
            if sym.endswith('/USDT')
            and 'UP/' not in sym
            and 'DOWN/' not in sym
            and 'BULL' not in sym
            and 'BEAR' not in sym
            and t.get('quoteVolume') is not None
        ]
        pairs.sort(key=lambda x: x[1], reverse=True)
        result = [p[0] for p in pairs[:TOP_PAIRS]]
        log(f"Загружено {len(result)} пар")
        return result
    except Exception as e:
        log(f"Ошибка загрузки пар: {e}", "ERROR")
        log(f"Использую резервный список ({len(FALLBACK_PAIRS)} пар)", "WARNING")
        return FALLBACK_PAIRS

def fetch_ohlcv(ex, symbol, tf):
    try:
        return ex.fetch_ohlcv(symbol, tf, limit=MAX_CANDLES)
    except Exception as e:
        log(f"Ошибка {symbol} {tf}: {e}", "WARNING")
        return None

def is_duplicate(symbol, tf, candle_ts):
    key = f"{symbol}_{tf}"
    if key not in seen_signals:
        seen_signals[key] = set()
    if candle_ts in seen_signals[key]:
        return True
    seen_signals[key].add(candle_ts)
    return False

def clean_old_timestamps(expiry_seconds=7200):
    """Remove timestamps older than expiry_seconds from memory."""
    now = time.time() * 1000
    for key in list(seen_signals.keys()):
        seen_signals[key] = {ts for ts in seen_signals[key] if now - ts < expiry_seconds * 1000}
        if not seen_signals[key]:
            del seen_signals[key]

def main():
    log("FBO & IFVG Scanner — старт", "SUCCESS")
    ex = get_exchange()
    pairs = get_top_pairs(ex)
    total_signals = 0
    while True:
        cycle_start   = time.time()
        cycle_signals = 0
        for symbol in pairs:
            log_progress(symbol)
            for tf in TIMEFRAMES:
                candles = fetch_ohlcv(ex, symbol, tf)
                if not candles or len(candles) < 10:
                    continue
                signal = detect_fbo_ifvg(candles, symbol, tf)
                if signal:
                    ts = signal["candle_timestamp"]
                    if not is_duplicate(symbol, tf, ts):
                        print_signal(signal)
                        total_signals += 1
                        cycle_signals += 1
            time.sleep(0.08)
        clean_old_timestamps(expiry_seconds=7200)
        elapsed    = int(time.time() - cycle_start)
        sleep_time = max(10, SCAN_INTERVAL - elapsed)
        print(f"\n📊 Цикл: {elapsed}с | Сигналов: {cycle_signals} | Всего: {total_signals}")
        print(f"⏳ Следующий цикл через {sleep_time}с\n")
        time.sleep(sleep_time)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n🛑 Сканер остановлен.")
