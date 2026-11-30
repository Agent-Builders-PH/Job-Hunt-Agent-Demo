"""Cached mode: search_jobs and read_posting. You don't need to edit this.

Claude's web search and web fetch run on Anthropic's servers and read the real
web, so no two people get the same results. For the session, these two strict
tools stand in for them and read the 10 fictional posts in postings/:

    live     web_search    web_fetch      (server tools: Anthropic runs them)
    cached   search_jobs   read_posting   (your tools: this file runs them)

Same agent, same instructions, different tools: that swap is TODO 3.

read_posting also remembers each page it returned, which is how save_job knows
a job was read before it was saved.
"""
from __future__ import annotations

import json

from agno.tools.function import Function

from . import jobs, settings


def load_index() -> list[dict]:
    """postings/index.json: one entry per sample post (url, title, company, snippet, file)."""
    return json.loads(settings.INDEX_JSON.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- the Python behind each tool

def _search_jobs(query: str) -> str:
    posts = load_index()
    lines = [f'RESULTS: {len(posts)} posts for "{query}" (cached mode returns the same sample posts for any query).']
    for n, post in enumerate(posts, 1):
        lines += [f"{n}. {post['title']}, {post['company']}", f"   {post['url']}", f"   {post['snippet']}"]
    return "\n".join(lines)


def _read_posting(url: str) -> str:
    wanted = jobs.same_page(url)
    # Only the pages named in index.json can be read, never any other file.
    post = next((p for p in load_index() if jobs.same_page(p["url"]) == wanted), None)
    if post is None:
        return f"ERROR: no page at {url}. Read only URLs that search_jobs returned, exactly as printed."
    text = (settings.POSTINGS_DIR / post["file"]).read_text(encoding="utf-8")
    jobs.remember_page(post["url"], text)
    return f"PAGE {post['url']}\n\n{text}"


# --------------------------------------------------------------------------- the schemas Claude sees

search_jobs = Function(
    name="search_jobs",
    description="Search job posts. Returns a numbered list: title, company, URL and one line about each post.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Search words, e.g. 'junior AI engineer remote Philippines'."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    strict=True,
    entrypoint=_search_jobs,
)

read_posting = Function(
    name="read_posting",
    description="Read the full text of one job post. Use a URL exactly as search_jobs printed it.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The posting's URL."},
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    strict=True,
    entrypoint=_read_posting,
)
