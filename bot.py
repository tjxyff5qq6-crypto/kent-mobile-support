import asyncio
import logging
import os

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Update
from aiogram.exceptions import TelegramBadRequest

from config import load_settings
from database.connection import connect, close
from handlers.start import router as start_router
from handlers.tickets import router as tickets_router
from handlers.staff import router as staff_router
from handlers.owner import router as owner_router, record_update
from handlers.owner_dashboard import router as owner_dashboard_router


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    settings = load_settings()
    public_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    webhook_secret = os.getenv("WEBHOOK_SECRET", "").strip()
    port = int(os.getenv("PORT", "10000"))

    if not public_url:
        raise RuntimeError("RENDER_EXTERNAL_URL is missing; deploy this app as a Render Web Service")
    if len(webhook_secret) < 16:
        raise RuntimeError("WEBHOOK_SECRET must be set to a random value of at least 16 characters")

    await connect(settings.database_url, settings.db_ssl)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(start_router)
    dp.include_router(tickets_router)
    dp.include_router(staff_router)
    dp.include_router(owner_router)
    dp.include_router(owner_dashboard_router)

    webhook_path = f"/telegram/{webhook_secret}"
    webhook_url = f"{public_url}{webhook_path}"

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "kent-mobile-support"})

    async def telegram_webhook(request: web.Request) -> web.Response:
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != webhook_secret:
            raise web.HTTPUnauthorized()
        try:
            data = await request.json()
            update = Update.model_validate(data, context={"bot": bot})
            started_at = asyncio.get_running_loop().time()
            failed = False
            try:
                await dp.feed_update(bot, update)
            except TelegramBadRequest as exc:
                error_text = str(exc).lower()
                if update.callback_query is not None and (
                    "query is too old" in error_text or "query id is invalid" in error_text
                ):
                    logging.warning(
                        "Ignoring expired callback query from user %s: %s",
                        update.callback_query.from_user.id,
                        exc,
                    )
                    return web.Response(text="OK")
                failed = True
                raise
            except Exception:
                failed = True
                raise
            finally:
                duration_ms = (asyncio.get_running_loop().time() - started_at) * 1000
                record_update(duration_ms, failed)
        except (ValueError, TypeError):
            logging.exception("Invalid Telegram update")
            raise web.HTTPBadRequest(text="Invalid update")
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_post(webhook_path, telegram_webhook)

    runner = web.AppRunner(app)
    try:
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=port)
        await site.start()
        await bot.set_webhook(
            webhook_url,
            secret_token=webhook_secret,
            allowed_updates=dp.resolve_used_update_types(),
            drop_pending_updates=False,
        )
        logging.info("KENT MOBILE webhook server started on port %s", port)
        await asyncio.Event().wait()
    finally:
        try:
            await bot.delete_webhook()
        except Exception:
            logging.exception("Could not delete webhook during shutdown")
        await runner.cleanup()
        await bot.session.close()
        await close()


if __name__ == "__main__":
    asyncio.run(main())
