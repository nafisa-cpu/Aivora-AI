from abc import ABC, abstractmethod
import ipaddress
import socket
from urllib.parse import parse_qs, unquote, urlparse
from bs4 import BeautifulSoup
import httpx

from app.config import get_settings


def _is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.hostname
        if not host or host.lower() in ("localhost", "127.0.0.1", "::1"):
            return False
        # Resolve IP and block private/link-local/loopback ranges (SSRF protection)
        for info in socket.getaddrinfo(host, None):
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                return False
        return True
    except Exception:
        return False


class BaseSearchProvider(ABC):
    name: str = "base"

    @abstractmethod
    async def search(self, query: str, max_results: int = 4) -> list[dict]:
        ...


class DuckDuckGoHtmlProvider(BaseSearchProvider):
    name = "duckduckgo"

    async def search(self, query: str, max_results: int = 4) -> list[dict]:
        settings = get_settings()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AIVORA/1.0"
        }
        async with httpx.AsyncClient(
            timeout=settings.WEB_RESEARCH_TIMEOUT,
            follow_redirects=True,
            headers=headers,
        ) as client:
            resp = await client.get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
            )
            resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        results = []
        for block in soup.select(".result"):
            link = block.select_one(".result__a")
            snippet_el = block.select_one(".result__snippet")
            if not link:
                continue
            raw_href = link.get("href", "")
            url = self._unwrap_ddg_url(raw_href)
            if not url or not url.startswith(("http://", "https://")):
                continue
            results.append(
                {
                    "title": link.get_text(" ", strip=True),
                    "url": url,
                    "snippet": snippet_el.get_text(" ", strip=True) if snippet_el else "",
                }
            )
            if len(results) >= max_results:
                break
        return results

    @staticmethod
    def _unwrap_ddg_url(href: str) -> str:
        if "duckduckgo.com/l/?" in href or href.startswith("//duckduckgo.com/l/?"):
            parsed = urlparse("https:" + href if href.startswith("//") else href)
            qs = parse_qs(parsed.query)
            if "uddg" in qs and qs["uddg"]:
                return unquote(qs["uddg"][0])
        return href


class SearXNGProvider(BaseSearchProvider):
    name = "searxng"

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    async def search(self, query: str, max_results: int = 4) -> list[dict]:
        settings = get_settings()
        async with httpx.AsyncClient(timeout=settings.WEB_RESEARCH_TIMEOUT) as client:
            resp = await client.get(
                f"{self.base_url}/search",
                params={"q": query, "format": "json"},
            )
            resp.raise_for_status()
            data = resp.json()

        results = []
        for item in data.get("results", [])[:max_results]:
            url = item.get("url", "")
            if url.startswith(("http://", "https://")):
                results.append(
                    {
                        "title": item.get("title", "Untitled"),
                        "url": url,
                        "snippet": item.get("content", ""),
                    }
                )
        return results


def get_search_provider() -> BaseSearchProvider | None:
    settings = get_settings()
    provider = (settings.WEB_SEARCH_PROVIDER or "none").lower().strip()
    if provider == "none":
        return None
    if provider == "searxng" and settings.SEARXNG_URL:
        return SearXNGProvider(settings.SEARXNG_URL)
    if provider == "duckduckgo":
        return DuckDuckGoHtmlProvider()
    return None


async def fetch_webpage_excerpt(url: str, max_chars: int = 1600) -> str:
    if not _is_safe_public_url(url):
        return ""
    settings = get_settings()
    try:
        async with httpx.AsyncClient(
            timeout=min(8, settings.WEB_RESEARCH_TIMEOUT),
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 AIVORA/1.0"},
        ) as client:
            resp = await client.get(url)
            if resp.status_code >= 400:
                return ""
            ctype = resp.headers.get("content-type", "")
            if "html" not in ctype and "text" not in ctype:
                return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
            tag.decompose()
        text = " ".join(soup.get_text(" ", strip=True).split())
        return text[:max_chars]
    except Exception:
        return ""


async def run_web_research(query: str, max_results: int = 3) -> dict:
    provider = get_search_provider()
    if provider is None:
        return {
            "available": False,
            "provider": "none",
            "reason": "Web search provider is not configured (WEB_SEARCH_PROVIDER=none). Answering using local knowledge only.",
            "results": [],
        }

    try:
        items = await provider.search(query, max_results=max_results)
        enriched = []
        for item in items:
            excerpt = await fetch_webpage_excerpt(item["url"])
            enriched.append(
                {
                    "title": item["title"],
                    "url": item["url"],
                    "snippet": item.get("snippet", ""),
                    "excerpt": excerpt or item.get("snippet", ""),
                }
            )
        return {
            "available": True,
            "provider": provider.name,
            "reason": "",
            "results": enriched,
        }
    except Exception as exc:
        return {
            "available": False,
            "provider": provider.name,
            "reason": f"Live web search is currently unreachable ({type(exc).__name__}). Answering using local model knowledge without live web data.",
            "results": [],
        }
