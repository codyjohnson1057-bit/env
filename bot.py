

def run_bot():
    if not config.BOT_TOKEN:
        raise SystemExit(
            "BOT_TOKEN is missing. Check that .env exists in the project folder "
            "and that config.py starts with:\n"
            "    from dotenv import load_dotenv\n"
            "    load_dotenv()"
        )
    app = build_app()
    log.info("Bot starting (polling)")
    app.run_polling(drop_pending_updates=True, bootstrap_retries=-1)


if __name__ == "__main__":
    run_bot()