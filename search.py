# search.py
# Baidu Qianfan AI Search — async wrapper.
# Payload structure and response parsing follow search_bkp.py (the working reference).

import datetime
import hashlib
import json
import os
from typing import List, Dict, Any

import httpx
from dotenv import load_dotenv

load_dotenv()

_API_URL  = os.getenv(
    "BAIDU_SEARCH_API_URL",
    "https://qianfan.baidubce.com/v2/ai_search/chat/completions",
)
# The env value is expected to be the full Authorization header value, e.g. "Bearer xxxx"
_API_KEY  = os.getenv("BAIDU_SEARCH_API_KEY", "")

_DEFAULT_TOPK = 6


def _build_payload(query: str, topk: int) -> str:
    """Build request payload matching the Qianfan AI Search v2 spec."""
    payload = {
        "messages": [{"content": query, "role": "user"}],
        "resource_type_filter": [{"type": "web", "top_k": topk}],
        "search_source": "baidu_search_v2",
    }
    return json.dumps(payload, ensure_ascii=False)


def _parse_references(data: dict) -> List[Dict[str, Any]]:
    """
    Extract structured results from the API response.
    Mirrors the parsing logic in search_bkp.py.
    """
    results = []
    for ref in data.get("references", []):
        title   = ref.get("title", "")
        snippet = ref.get("content", "")[:680]
        link    = ref.get("url", "")
        url_md5 = hashlib.md5(link.encode()).hexdigest() if link else ""

        date_str = ref.get("date")
        publish_time = 0
        if date_str:
            try:
                dt = datetime.datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
                publish_time = int(dt.timestamp())
            except Exception:
                publish_time = 0

        text = "date: {}, title: {} content: {}".format(
            date_str or "", title, snippet
        )
        results.append({
            "hit": {
                "metadata": {
                    "url_md5": url_md5,
                    "title": title,
                    "snippet": snippet,
                    "link": link,
                    "author": ref.get("Author", {}),
                    "article_type": ref.get("type", ""),
                    "interactions": ref.get("Interactions", {}),
                    "content_source": "baidu",
                    "content_publish_time": publish_time,
                    "content_publish_time_str": date_str,
                },
                "text": text,
                "id": url_md5,
            },
            "score": -1,
        })
    return results


def _results_to_summary(results: List[Dict[str, Any]], max_items: int = 4) -> str:
    """
    Convert structured results to a concise plain-text summary for the LLM.
    Keeps only the most relevant snippets so the reply prompt doesn't bloat.
    """
    if not results:
        return ""
    lines = []
    for item in results[:max_items]:
        text = item["hit"]["text"]
        if text.strip():
            lines.append(text)
    return "\n\n".join(lines)


async def search(query: str, topk: int = _DEFAULT_TOPK) -> str:
    """
    Async web search via Baidu Qianfan.
    Returns a plain-text summary of top results, or "" on failure / missing key.
    """
    if not _API_KEY:
        print("[search] BAIDU_SEARCH_API_KEY not set — skipping")
        return ""

    headers = {
        "Content-Type": "application/json",
        "Authorization": _API_KEY,   # value already includes "Bearer " prefix
    }

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                _API_URL,
                content=_build_payload(query, topk),
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()

        results = _parse_references(data)
        summary = _results_to_summary(results)
        print(f"[search] OK  query={query!r}  refs={len(results)}  summary_len={len(summary)}")
        return summary

    except Exception as e:
        print(f"[search] Failed: {e}")
        return ""
