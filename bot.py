import asyncio
import json
import os
import re
import hashlib
import logging
from datetime import datetime

import httpx
from bs4 import BeautifulSoup
from telegram import Bot, Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# ─── Настройки ───────────────────────────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "8888289640:AAHBHZ0Y1lff3mV_LLebIVKOooAlKEkL-sw")
OWNER_ID = int(os.getenv("OWNER_ID", "719107636"))
CHECK_INTERVAL = 60  # секунд между проверками
DATA_FILE = "seen_ads.json"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ─── Хранилище ────────────────────────────────────────────────────────────────
def load_data() -> dict:
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"searches": {}, "seen": {}}

def save_data(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# ─── Парсинг Авито ────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 11; Pixel 5) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9",
}

async def fetch_ads(url: str) -> list[dict]:
    """Парсит объявления с мобильной версии Авито."""
    # Переводим на мобильную версию
    url = url.replace("www.avito.ru", "m.avito.ru")

    try:
        async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=20) as client:
            resp = await client.get(url)
            resp.raise_for_status()
    except Exception as e:
        log.error(f"Ошибка загрузки {url}: {e}")
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    ads = []

    # Ищем карточки объявлений
    for item in soup.select("div[data-marker='item']"):
        try:
            title_el = item.select_one("[data-marker='item-title']")
            price_el = item.select_one("[data-marker='item-price']")
            link_el = item.select_one("a[data-marker='item-title']")

            title = title_el.get_text(strip=True) if title_el else "Без названия"
            price = price_el.get_text(strip=True) if price_el else "Цена не указана"
            href = link_el["href"] if link_el and link_el.get("href") else ""
            link = f"https://www.avito.ru{href}" if href.startswith("/") else href

            ad_id = hashlib.md5(link.encode()).hexdigest()[:12]
            ads.append({"id": ad_id, "title": title, "price": price, "link": link})
        except Exception:
            continue

    return ads

# ─── Команды бота ─────────────────────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Привет! Я слежу за новыми объявлениями на Авито.\n\n"
        "📌 *Команды:*\n"
        "/add — добавить ссылку поиска\n"
        "/list — список отслеживаемых поисков\n"
        "/del — удалить поиск\n"
        "/check — проверить сейчас\n"
        "/help — помощь\n\n"
        "Просто отправь ссылку с Авито — и я начну следить!",
        parse_mode="Markdown"
    )

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔍 *Как пользоваться:*\n\n"
        "1. Зайди на avito.ru в браузере\n"
        "2. Введи поиск (например: мобильный кондиционер)\n"
        "3. Настрой фильтры (город, цена)\n"
        "4. Скопируй ссылку из адресной строки\n"
        "5. Отправь мне эту ссылку\n\n"
        "Я буду проверять каждую минуту и присылать новые объявления! 🔔",
        parse_mode="Markdown"
    )

async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    searches = data.get("searches", {})
    if not searches:
        await update.message.reply_text("📭 Нет активных поисков.\n\nОтправь ссылку с Авито чтобы начать!")
        return

    text = "📋 *Активные поиски:*\n\n"
    for i, (sid, info) in enumerate(searches.items(), 1):
        name = info.get("name", "Без имени")
        url = info.get("url", "")
        text += f"{i}. {name}\n`{url[:60]}...`\n\n"
    text += "Чтобы удалить — /del"
    await update.message.reply_text(text, parse_mode="Markdown")

async def cmd_del(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    searches = data.get("searches", {})
    if not searches:
        await update.message.reply_text("Нет поисков для удаления.")
        return

    text = "Отправь номер поиска для удаления:\n\n"
    keys = list(searches.keys())
    for i, sid in enumerate(keys, 1):
        name = searches[sid].get("name", sid)
        text += f"{i}. {name}\n"

    ctx.user_data["del_mode"] = keys
    await update.message.reply_text(text)

async def cmd_check(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    data = load_data()
    if not data.get("searches"):
        await update.message.reply_text("Нет активных поисков.")
        return
    await update.message.reply_text("🔄 Проверяю прямо сейчас...")
    found = await do_check(ctx.bot, data)
    if found == 0:
        await update.message.reply_text("✅ Новых объявлений нет.")

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    # Режим удаления
    if ctx.user_data.get("del_mode"):
        keys = ctx.user_data.pop("del_mode")
        try:
            idx = int(text) - 1
            data = load_data()
            sid = keys[idx]
            name = data["searches"][sid].get("name", sid)
            del data["searches"][sid]
            if sid in data.get("seen", {}):
                del data["seen"][sid]
            save_data(data)
            await update.message.reply_text(f"✅ Удалён поиск: *{name}*", parse_mode="Markdown")
        except (ValueError, IndexError):
            await update.message.reply_text("Неверный номер, попробуй ещё раз /del")
        return

    # Ссылка на Авито
    if "avito.ru" in text:
        await add_search(update, text)
        return

    await update.message.reply_text(
        "Отправь мне ссылку с Авито или используй /help"
    )

async def add_search(update: Update, url: str):
    # Генерируем ID и имя
    sid = hashlib.md5(url.encode()).hexdigest()[:8]

    # Пытаемся определить название из URL
    name = "Поиск на Авито"
    q_match = re.search(r"[?&]q=([^&]+)", url)
    if q_match:
        from urllib.parse import unquote_plus
        name = unquote_plus(q_match.group(1))

    await update.message.reply_text(f"⏳ Добавляю поиск: *{name}*\nПроверяю первые объявления...", parse_mode="Markdown")

    # Загружаем текущие объявления как «уже виденные»
    ads = await fetch_ads(url)
    if not ads:
        await update.message.reply_text(
            "⚠️ Не удалось загрузить объявления.\n"
            "Проверь что ссылка рабочая и попробуй ещё раз."
        )
        return

    data = load_data()
    data.setdefault("searches", {})[sid] = {"url": url, "name": name}
    data.setdefault("seen", {})[sid] = [a["id"] for a in ads]
    save_data(data)

    await update.message.reply_text(
        f"✅ *{name}* добавлен!\n"
        f"Сейчас {len(ads)} объявлений. Буду присылать новые 🔔\n\n"
        f"Проверка каждую минуту.",
        parse_mode="Markdown"
    )

# ─── Фоновая проверка ────────────────────────────────────────────────────────
async def do_check(bot: Bot, data: dict = None) -> int:
    if data is None:
        data = load_data()

    searches = data.get("searches", {})
    seen = data.setdefault("seen", {})
    found_total = 0

    for sid, info in searches.items():
        url = info.get("url", "")
        ads = await fetch_ads(url)
        if not ads:
            continue

        known = set(seen.get(sid, []))
        new_ads = [a for a in ads if a["id"] not in known]

        for ad in new_ads:
            try:
                msg = (
                    f"🆕 *Новое объявление!*\n\n"
                    f"📦 {ad['title']}\n"
                    f"💰 {ad['price']}\n"
                    f"🔗 [Открыть]({ad['link']})"
                )
                await bot.send_message(OWNER_ID, msg, parse_mode="Markdown")
                found_total += 1
                await asyncio.sleep(0.5)
            except Exception as e:
                log.error(f"Ошибка отправки: {e}")

        # Обновляем виденные
        seen[sid] = list({a["id"] for a in ads} | known)[-500:]  # храним последние 500

    save_data(data)
    return found_total

async def background_checker(app: Application):
    """Фоновая задача — проверяет объявления каждые N секунд."""
    await asyncio.sleep(10)  # ждём старта бота
    while True:
        try:
            await do_check(app.bot)
        except Exception as e:
            log.error(f"Ошибка фоновой проверки: {e}")
        await asyncio.sleep(CHECK_INTERVAL)

# ─── Запуск ───────────────────────────────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("del", cmd_del))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Запускаем фоновую проверку
    app.job_queue.run_repeating(
        lambda ctx: asyncio.ensure_future(do_check(ctx.bot)),
        interval=CHECK_INTERVAL,
        first=15
    )

    log.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
