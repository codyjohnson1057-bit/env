"""Start the web API and Telegram polling process."""
import logging
import threading

import bot
import web


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    web_thread = threading.Thread(
        target=web.run_web, daemon=True, name="web"
    )
    web_thread.start()
    logging.getLogger("gc.run").info(
        "Web listening on %s:%s", web.config.WEB_HOST, web.config.WEB_PORT
    )

    # Do not globally rewrite DNS or remove proxy environment variables:
    # doing so can break Telegram connectivity on restricted networks.
    bot.run_bot()


if __name__ == "__main__":
    main()
