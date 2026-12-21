
import os
import socket

_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

import urllib.request
urllib.request.getproxies = lambda: {}

import logging
import threading

import bot
import web

log = logging.getLogger("gc.run")


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    t = threading.Thread(target=web.run_web, daemon=True, name="web")
    t.start()
    log.info("Web listening on %s:%s", web.config.WEB_HOST, web.config.WEB_PORT)

    bot.run_bot()


if __name__ == "__main__":
    main()