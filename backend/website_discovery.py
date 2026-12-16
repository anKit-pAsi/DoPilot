#!/usr/bin/env python3
"""Tavily-powered website discovery module for Inklur."""

from pathlib import Path
from urllib.parse import urlsplit
import logging
import os
import re
import time

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / "Api.env", override=False)

logger = logging.getLogger("inklur")


class DiscoveryError(RuntimeError):
    """Safe, user-facing website discovery error."""


def discover_websites(query, max_results=8, include_domains=None):
    """Find relevant public pages, optionally restricted to a domain."""

    query = str(query or "").strip()
    if len(query) < 3:
        raise DiscoveryError("Please provide a more specific search query.")

    query = query[:400]
    max_results = max(1, min(int(max_results), 10))

    domains = []
    for domain in (include_domains or []):
        value = str(domain or "").strip().lower()
        value = value.removeprefix("https://").removeprefix("http://")
        value = value.split("/")[0].strip(".")
        if value and re.fullmatch(r"[a-z0-9.-]+", value):
            domains.append(value)

    api_key = os.getenv("TAVILY_API_KEY", "").strip()
    if not api_key:
        raise DiscoveryError("Website discovery is not configured.")

    try:
        from tavily import TavilyClient
        client = TavilyClient(api_key=api_key)

        options = {
            "query": query,
            "search_depth": "basic",
            "max_results": max_results,
        }
        if domains:
            options["include_domains"] = domains

        search_started_at = time.perf_counter()
        try:
            response = client.search(**options)
        except Exception:
            logger.warning(
                "Tavily search failed after %.2f seconds.",
                time.perf_counter() - search_started_at,
            )
            raise

        logger.info(
            "Tavily search latency: %.2f seconds (%s results).",
            time.perf_counter() - search_started_at,
            len(response.get("results", [])),
        )
    except Exception:
        raise DiscoveryError(
            "Website discovery is temporarily unavailable."
        ) from None

    results = []
    for item in response.get("results", []):
        if not isinstance(item, dict):
            continue

        url = str(item.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                continue
        except ValueError:
            continue

        results.append({
            "title": str(item.get("title") or "Untitled")[:200],
            "url": url[:2000],
            "description": str(item.get("content") or "")[:1000],
        })

    return results
