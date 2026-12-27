"""Bounded public search for Dangdang catalog pages. No user-supplied links required."""
import json
import re

from tools.dangdang_cover import cloud_links


def parse_results(raw, title):
    """Extract only result URLs, not arbitrary links embedded in snippets."""
    links = []
    for line in raw.decode("utf-8").split("\n"):
        line = line.removeprefix("data: ").strip()
        if not line.startswith("{"):
            continue
        payload = json.loads(line)
        result = payload.get("result", {})
        if "error" in payload or result.get("isError"):
            raise ValueError("SEARCH_ERROR")
        for part in result.get("content", []):
            for match in re.finditer(r"^Title: ([^\n]+)\r?\nURL: (\S+)", part.get("text", ""), re.M):
                if title in match[1]:
                    links.extend(cloud_links(match[2]))
    return list(dict.fromkeys(links))[:4]


def external(info):
    import requests
    query = f'site:e.dangdang.com/touch/products/ "{info["title"]}" {info["author"]}'
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "web_search_exa", "arguments": {"query": query, "numResults": 10}}}
    with requests.post("https://mcp.exa.ai/mcp", json=body, allow_redirects=False,
                       headers={"Accept": "application/json, text/event-stream"}, stream=True,
                       timeout=(4, 10)) as response:
        if response.status_code != 200:
            raise ValueError("SEARCH_UNAVAILABLE")
        raw = bytearray()
        for block in response.iter_content(16384):
            raw.extend(block)
            if len(raw) > 1_048_576:
                raise ValueError("SEARCH_TOO_LARGE")
    return parse_results(raw, info["title"])
