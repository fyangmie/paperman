from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path
from typing import Optional

import requests
import os
import json
import time
import re
import html
import hashlib
from contextvars import ContextVar
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit


CONFIG_PATH = Path(os.environ.get("PAPERMAN_CONFIG", str(Path.home() / ".config" / "paperman" / "config.ini"))).expanduser()


def _load_proxy() -> str:
    cfg = ConfigParser()
    try:
        if CONFIG_PATH.exists():
            cfg.read(CONFIG_PATH)
            return cfg.get("settings", "proxy", fallback="")
    except Exception:
        pass
    return ""


def _load_proxy_mode() -> str:
    cfg = ConfigParser()
    try:
        if CONFIG_PATH.exists():
            cfg.read(CONFIG_PATH)
            return cfg.get("settings", "proxy_mode", fallback="auto").strip().lower()
    except Exception:
        pass
    return "auto"


class RoutedSession(requests.Session):
    """Optional exact-host routes, also used by streaming and paced requests.

    A route is selected for the initial URL and retained for its redirect chain.
    Explicit per-request proxies take precedence over the configured host rule.
    """
    def __init__(self):
        super().__init__()
        self.host_routes = {}
        self.route_proxy = ""
        self._redirect_route = ContextVar("paperman_redirect_route", default=None)

    def routed_proxies(self, url, explicit=None):
        if explicit is not None:
            return explicit
        route = self.host_routes.get((urlsplit(url).hostname or "").lower())
        if route == "direct":
            return {"http": None, "https": None, "all": None}
        if route == "proxy":
            if not self.route_proxy:
                raise ValueError("A proxy host route requires settings.proxy")
            return {"http": self.route_proxy, "https": self.route_proxy, "all": None}
        return None

    def request(self, method, url, **kwargs):
        kwargs["proxies"] = self.routed_proxies(url, kwargs.get("proxies"))
        token = self._redirect_route.set(kwargs["proxies"])
        try:
            return super().request(method, url, **kwargs)
        finally:
            self._redirect_route.reset(token)

    def rebuild_proxies(self, prepared_request, proxies):
        forced = self._redirect_route.get()
        return super().rebuild_proxies(prepared_request, forced if forced is not None else proxies)


class HTTPClient:
    def __init__(self):
        self.sess = RoutedSession()
        self.sess.headers.update({
            "User-Agent": "Paperman/0.1 (mailto:paperman@localhost)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        self._apply_proxy()

    def _apply_proxy(self) -> None:
        proxy = _load_proxy()
        direct = _load_proxy_mode() == "direct"
        cfg = ConfigParser()
        try:
            cfg.read(CONFIG_PATH)
            rules = dict(cfg.items("routes")) if cfg.has_section("routes") else {}
        except Exception:
            rules = {}
        rules = {host.strip().lower(): value.strip().lower() for host, value in rules.items()}
        if any(value not in ("direct", "proxy") or not re.fullmatch(r"[a-z0-9.-]+", host) for host, value in rules.items()):
            raise ValueError("Network routes must map exact hostnames to direct or proxy")
        if "proxy" in rules.values() and not proxy:
            raise ValueError("A proxy host route requires settings.proxy")
        self.sess.host_routes = rules
        self.sess.route_proxy = proxy
        self.sess.trust_env = not (direct or proxy)
        # Keep explicit CA configuration even when bypassing environment proxies.
        self.sess.verify = ((os.environ.get("REQUESTS_CA_BUNDLE")
                             or os.environ.get("CURL_CA_BUNDLE") or True) if not self.sess.trust_env else True)
        if proxy and not direct:
            self.sess.proxies = {"http": proxy, "https": proxy}
        else:
            self.sess.proxies = {}

    def _health_key(self, url, options=None):
        host = urlsplit(url).hostname or ""
        selected = self.sess.routed_proxies(url, (options or {}).get("proxies"))
        settings = self.sess.merge_environment_settings(url, dict(selected or {}), False, None, None)
        proxy = requests.utils.select_proxy(url, settings["proxies"])
        route = hashlib.sha256(proxy.encode()).hexdigest()[:16] if proxy else "direct"
        return host + ":" + route, host

    def _health_allowed(self, url, options=None):
        if not os.environ.get("PAPERMAN_HEALTH_DIR"):
            return True
        from paperman.source_health import allow
        return allow(*self._health_key(url, options))

    def _diagnose(self, url, resp=None, error=None, started=None, method=None, request_options=None):
        target = os.environ.get("PAPERMAN_DIAGNOSTICS")
        health = bool(os.environ.get("PAPERMAN_HEALTH_DIR"))
        if not target and not health:
            return
        def clean(value):
            parts = urlsplit(value or "")
            return urlunsplit((parts.scheme, parts.hostname or "", parts.path, "", ""))
        row = {"time": datetime.now(timezone.utc).isoformat(),
               "doi": os.environ.get("PAPERMAN_CURRENT_DOI", ""),
               "source": os.environ.get("PAPERMAN_CURRENT_SOURCE", ""),
               "url": clean(url), "error": error}
        if started is not None:
            row["elapsed_seconds"] = round(time.monotonic() - started, 6)
        row["method"] = method
        try:
            selected = self.sess.routed_proxies(url, (request_options or {}).get("proxies"))
            settings = self.sess.merge_environment_settings(url, dict(selected or {}), False, None, None)
            proxy = requests.utils.select_proxy(url, settings["proxies"])
            if proxy:
                parts = urlsplit(proxy)
                row["route"] = "proxy"
                row["proxy_endpoint"] = f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
            else:
                row["route"] = "direct"
        except (ValueError, TypeError):
            row["route"] = "unknown"
        if resp is not None:
            # Never consume a streaming response merely to diagnose it.
            buffered = getattr(resp, "_content", None)
            body = buffered if isinstance(buffered, bytes) else b""
            text = body[:100000].lower()
            match = re.search(rb"<title[^>]*>(.*?)</title>", body[:100000], re.I | re.S)
            title = html.unescape(match[1].decode("utf-8", errors="replace")).strip() if match else ""
            challenge = (resp.headers.get("cf-mitigated") == "challenge"
                         or b"<title>ddos-guard" in text
                         or b"<title>just a moment" in text
                         or b"<title>radware bot manager captcha" in text
                         or b"/akamai/interstitial.html" in text
                         or any(word in title.lower() for word in (
                             "checking your browser", "client challenge", "проверка на робота", "机器人", "ロボット", "captcha")))
            row.update(status=resp.status_code, final_url=clean(resp.url),
                       content_type=resp.headers.get("Content-Type", ""),
                       bytes=len(body) if isinstance(buffered, bytes) else None,
                       body_buffered=isinstance(buffered, bytes), challenge=challenge, title=title[:250],
                       headers_elapsed_seconds=resp.elapsed.total_seconds(),
                       is_pdf=b"%PDF" in body[:1024])
        if health:
            from paperman.source_health import observe
            # A resolver redirect must not pause every publisher via doi.org.
            actual = resp.url if resp is not None else url
            observe(*self._health_key(actual, request_options), status=row.get("status"),
                    error=error, challenge=row.get("challenge", False),
                    retry_after=resp.headers.get("Retry-After", "") if resp is not None else "")
        if not target:
            return
        try:
            with open(target, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def reload_proxy(self) -> None:
        self._apply_proxy()

    def get(self, url: str, timeout: int = 30, **kwargs) -> Optional[requests.Response]:
        if not self._health_allowed(url, kwargs):
            return None
        started = time.monotonic()
        try:
            resp = self.sess.get(url, timeout=timeout, **kwargs)
            self._diagnose(url, resp=resp, started=started, method="GET", request_options=kwargs)
            resp.raise_for_status()
            return resp
        except (requests.RequestException, UnicodeError) as exc:
            if getattr(exc, "response", None) is None:
                self._diagnose(url, error=type(exc).__name__, started=started, method="GET", request_options=kwargs)
            return None

    def head(self, url: str, timeout: int = 15, **kwargs) -> Optional[requests.Response]:
        if not self._health_allowed(url, kwargs):
            return None
        started = time.monotonic()
        try:
            resp = self.sess.head(url, timeout=timeout, allow_redirects=True, **kwargs)
            self._diagnose(url, resp=resp, started=started, method="HEAD", request_options=kwargs)
            return resp
        except (requests.RequestException, UnicodeError) as exc:
            if getattr(exc, "response", None) is None:
                self._diagnose(url, error=type(exc).__name__, started=started, method="HEAD", request_options=kwargs)
            return None

    def post(self, url: str, timeout: int = 30, **kwargs) -> Optional[requests.Response]:
        if not self._health_allowed(url, kwargs):
            return None
        started = time.monotonic()
        try:
            resp = self.sess.post(url, timeout=timeout, **kwargs)
            self._diagnose(url, resp=resp, started=started, method="POST", request_options=kwargs)
            resp.raise_for_status()
            return resp
        except (requests.RequestException, UnicodeError) as exc:
            if getattr(exc, "response", None) is None:
                self._diagnose(url, error=type(exc).__name__, started=started, method="POST", request_options=kwargs)
            return None


http = HTTPClient()
