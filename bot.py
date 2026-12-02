import os
import asyncio
import logging
from io import BytesIO

import ccxt.async_support as ccxt
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("liqbot")

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
EXCHANGES = {
    "binance": ccxt.binanceusdm({"enableRateLimit": True}),
    "bybit": ccxt.bybit({"enableRateLimit": True}),
    "okx": ccxt.okx({"enableRateLimit": True}),
}
TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d"]
# Illustrative leverage assumptions; actual user leverage/margin tiers vary.
LEVERAGE_SCENARIOS = [5, 10, 20, 50]


async def get_exchange_data(exchange, symbol):
    try:
        await exchange.load_markets()
        market = exchange.market(symbol)
        ticker = await exchange.fetch_ticker(symbol)
        price = ticker.get("last")
        if not price:
            return None
        oi = None
        try:
            oi_data = await exchange.fetch_open_interest(symbol)
            oi = oi_data.get("openInterestAmount") or oi_data.get("openInterestValue")
        except Exception:
            pass
        return {"price": float(price), "oi": float(oi) if oi else None,
                "base": market.get("base"), "quote": market.get("quote")}
    except Exception as e:
        log.warning("%s %s: %s", exchange.id, symbol, e)
        return None


def estimate_levels(price):
    # Simplified price-distance estimates only; not actual exchange liquidation levels.
    long_levels, short_levels = [], []
    for lev in LEVERAGE_SCENARIOS:
        distance = 1.0 / lev
        long_levels.append(price * (1 - distance * 0.9))
        short_levels.append(price * (1 + distance * 0.9))
    return long_levels, short_levels


def make_chart(symbol, exchange_name, price):
    longs, shorts = estimate_levels(price)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.axhline(price, color="black", linewidth=2, label=f"Текущая цена: {price:g}")
    for lev, level in zip(LEVERAGE_SCENARIOS, longs):
        ax.axhline(level, color="#d95f5f", alpha=.55, linestyle="--")
        ax.text(level and 0.01, level, f" Лонг ~{lev}x", transform=ax.get_yaxis_transform(),
                va="center", color="#a83232")
    for lev, level in zip(LEVERAGE_SCENARIOS, shorts):
        ax.axhline(level, color="#3a9d75", alpha=.55, linestyle="--")
        ax.text(0.72, level, f"Шорт ~{lev}x ", transform=ax.get_yaxis_transform(),
                va="center", color="#23734f")
    ax.set_title(f"{symbol} — {exchange_name}: оценочные уровни")
    ax.set_ylabel("Цена")
    ax.set_xticks([])
    ax.grid(axis="y", alpha=.2)
    ax.legend(loc="upper left")
    fig.tight_layout()
    out = BytesIO()
    fig.savefig(out, format="png", dpi=140)
    plt.close(fig)
    out.seek(0)
    return out


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Бот мониторинга деривативов запущен. Команды:\\n"
        "/coins — список USDT-перпетуалов Binance\\n"
        "/map BTC/USDT — оценочная карта BTC\\n"
        "/price BTC/USDT — цена и доступный open interest\\n"
        "/timeframes — поддерживаемые интервалы: " + ", ".join(TIMEFRAMES)
    )


async def coins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ex = EXCHANGES["binance"]
    try:
        markets = await ex.load_markets()
        symbols = [s for s, m in markets.items()
                   if m.get("swap") and m.get("quote") == "USDT" and m.get("active")]
        symbols.sort()
        await update.message.reply_text(
            f"Найдено {len(symbols)} активных USDT-свопов Binance. "
            "Показываю первые 80:\\n" + ", ".join(symbols[:80])
        )
    except Exception as e:
        await update.message.reply_text(f"Не удалось загрузить рынки: {e}")


async def parse_symbol(update, context):
    raw = context.args[0].upper() if context.args else "BTC/USDT"
    if ":" not in raw and raw.endswith("/USDT"):
        raw += ":USDT"
    return raw


async def price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbol = await parse_symbol(update, context)
    lines = []
    for name, ex in EXCHANGES.items():
        data = await get_exchange_data(ex, symbol)
        if data:
            oi_text = f"{data['oi']:,.2f}" if data["oi"] is not None else "нет данных"
            lines.append(f"{name}: цена {data['price']:,.6g}; OI {oi_text}")
    await update.message.reply_text("\\n".join(lines) if lines else
                                    "Нет данных по символу. Проверьте формат, например BTC/USDT.")


async def liquidation_map(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbol = await parse_symbol(update, context)
    results = []
    for name, ex in EXCHANGES.items():
        data = await get_exchange_data(ex, symbol)
        if data:
            results.append((name, data["price"]))
    if not results:
        await update.message.reply_text("Не удалось получить котировку на подключённых биржах.")
        return
    for name, px in results:
        chart = make_chart(symbol, name, px)
        await update.message.reply_photo(
            photo=chart,
            caption=("Оценочная схема уровней для " + symbol + " на " + name +
                     ". Это сценарии по условному плечу 5x/10x/20x/50x, "
                     "а не фактические кластеры чужих ликвидаций.")
        )


async def timeframes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Интервалы для анализа свечей: 5m, 15m, 1h, 4h, 1d. "
        "В этой стартовой версии график уровней строится от текущей цены; "
        "свечные подтверждения и алерты добавляются следующим этапом."
    )


async def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("coins", coins))
    app.add_handler(CommandHandler("price", price))
    app.add_handler(CommandHandler("map", liquidation_map))
    app.add_handler(CommandHandler("timeframes", timeframes))
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    log.info("Bot is running")
    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        for ex in EXCHANGES.values():
            await ex.close()


if __name__ == "__main__":
    asyncio.run(main())
