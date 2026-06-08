#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


DEFAULT_PROFILE = "https://www.zhihu.com/people/ban-ma-ban-ma-30-2"
DEFAULT_OUT_DIR = Path("data/zhihu/jingshui2008")
ZHihu_HOST = "www.zhihu.com"


@dataclass(frozen=True)
class KindConfig:
    path: str
    label: str
    sort_by: str | None
    include: str


KIND_CONFIGS: dict[str, KindConfig] = {
    "answers": KindConfig(
        path="answers",
        label="answer",
        sort_by="created",
        include=(
            "data[*].id,content,excerpt,created_time,updated_time,"
            "voteup_count,comment_count,url,question.id,question.title,"
            "question.url,author.name,author.url_token,author.headline"
        ),
    ),
    "articles": KindConfig(
        path="articles",
        label="article",
        sort_by="created",
        include=(
            "data[*].id,title,content,excerpt,created,updated,url,"
            "voteup_count,comment_count,author.name,author.url_token,"
            "author.headline"
        ),
    ),
    "pins": KindConfig(
        path="pins",
        label="pin",
        sort_by=None,
        include=(
            "data[*].id,content,excerpt,created,updated,url,"
            "voteup_count,comment_count,author.name,author.url_token,"
            "author.headline"
        ),
    ),
}


class CrawlStopped(RuntimeError):
    pass


class MarkdownHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []
        self.href_stack: list[str | None] = []
        self.list_stack: list[dict[str, int | str]] = []
        self.in_pre = False
        self.skip_depth = 0

    def emit(self, text: str) -> None:
        if self.skip_depth:
            return
        self.parts.append(text)

    def newline(self, count: int = 1) -> None:
        if self.skip_depth:
            return
        current = "".join(self.parts)
        existing = len(current) - len(current.rstrip("\n"))
        missing = max(0, count - existing)
        if missing:
            self.parts.append("\n" * missing)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key.lower(): value or "" for key, value in attrs}
        tag = tag.lower()

        if tag in {"script", "style", "svg"}:
            self.skip_depth += 1
            return

        if tag in {"p", "div", "section", "article", "figure"}:
            self.newline(2)
        elif tag == "br":
            self.newline(1)
        elif tag in {"strong", "b"}:
            self.emit("__")
        elif tag in {"em", "i"}:
            self.emit("_")
        elif tag == "blockquote":
            self.newline(2)
            self.emit("> ")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(tag[1])
            self.newline(2)
            self.emit("#" * level + " ")
        elif tag == "a":
            href = attrs_dict.get("href")
            if href:
                href = urllib.parse.urljoin("https://www.zhihu.com/", href)
            self.href_stack.append(href)
            self.emit("[")
        elif tag == "img":
            src = attrs_dict.get("src") or attrs_dict.get("data-original") or ""
            alt = attrs_dict.get("alt") or "image"
            if src:
                src = urllib.parse.urljoin("https://www.zhihu.com/", src)
                self.emit(f"![{escape_inline(alt)}]({src})")
        elif tag == "pre":
            self.newline(2)
            self.emit("```\n")
            self.in_pre = True
        elif tag == "code" and not self.in_pre:
            self.emit("`")
        elif tag in {"ul", "ol"}:
            self.newline(2)
            self.list_stack.append({"tag": tag, "index": 1})
        elif tag == "li":
            self.newline(1)
            if self.list_stack and self.list_stack[-1]["tag"] == "ol":
                index = int(self.list_stack[-1]["index"])
                self.emit(f"{index}. ")
                self.list_stack[-1]["index"] = index + 1
            else:
                self.emit("- ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()

        if tag in {"script", "style", "svg"}:
            if self.skip_depth:
                self.skip_depth -= 1
            return

        if self.skip_depth:
            return

        if tag in {"p", "div", "section", "article", "figure", "blockquote"}:
            self.newline(2)
        elif tag in {"strong", "b"}:
            self.emit("__")
        elif tag in {"em", "i"}:
            self.emit("_")
        elif tag == "a":
            href = self.href_stack.pop() if self.href_stack else None
            if href:
                self.emit(f"]({href})")
            else:
                self.emit("]")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.newline(2)
        elif tag == "pre":
            self.emit("\n```")
            self.newline(2)
            self.in_pre = False
        elif tag == "code" and not self.in_pre:
            self.emit("`")
        elif tag in {"ul", "ol"}:
            if self.list_stack:
                self.list_stack.pop()
            self.newline(2)

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        if self.in_pre:
            self.emit(html.unescape(data))
            return
        text = html.unescape(data)
        text = re.sub(r"[ \t\r\n]+", " ", text)
        self.emit(text)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


def html_to_markdown(value: str | None) -> str:
    if not value:
        return ""
    parser = MarkdownHTMLParser()
    parser.feed(value)
    parser.close()
    markdown = "".join(parser.parts)
    markdown = re.sub(r"[ \t]+\n", "\n", markdown)
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    return markdown.strip()


def escape_inline(value: str) -> str:
    return value.replace("[", "\\[").replace("]", "\\]")


def parse_profile_token(value: str) -> str:
    value = value.strip()
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme and parsed.netloc:
        parts = [part for part in parsed.path.split("/") if part]
        if "people" in parts:
            index = parts.index("people")
            if index + 1 < len(parts):
                return urllib.parse.unquote(parts[index + 1])
        raise SystemExit(f"Cannot find profile token in URL: {value}")
    return value.strip("/")


def build_url(token: str, kind: str, offset: int, limit: int) -> str:
    config = KIND_CONFIGS[kind]
    params: dict[str, str | int] = {
        "include": config.include,
        "offset": offset,
        "limit": limit,
    }
    if config.sort_by:
        params["sort_by"] = config.sort_by
    query = urllib.parse.urlencode(params, safe="*,[]")
    return f"https://{ZHihu_HOST}/api/v4/members/{token}/{config.path}?{query}"


def safe_next_url(raw_url: str | None, token: str, kind: str) -> str | None:
    if not raw_url:
        return None
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.netloc and parsed.netloc != ZHihu_HOST:
        return None
    path = parsed.path
    expected = f"/api/v4/members/{token}/{KIND_CONFIGS[kind].path}"
    if path != expected:
        return None
    netloc = parsed.netloc or ZHihu_HOST
    return urllib.parse.urlunparse(("https", netloc, path, "", parsed.query, ""))


def iso_from_timestamp(value: Any) -> str:
    if value in {None, ""}:
        return ""
    try:
        timestamp = int(value)
    except (TypeError, ValueError):
        return str(value)
    return dt.datetime.fromtimestamp(timestamp, tz=dt.UTC).isoformat()


def now_utc() -> str:
    return dt.datetime.now(tz=dt.UTC).isoformat(timespec="seconds")


def slugify(value: str, fallback: str) -> str:
    value = html.unescape(value or "").strip()
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", value)
    value = value.strip(".- ")
    if not value:
        value = fallback
    return value[:90].strip(".- ") or fallback


def yaml_quote(value: Any) -> str:
    if value is None:
        return '""'
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    text = text.replace("\n", "\\n")
    return f'"{text}"'


def item_created(item: dict[str, Any]) -> str:
    return iso_from_timestamp(item.get("created_time") or item.get("created"))


def item_updated(item: dict[str, Any]) -> str:
    return iso_from_timestamp(item.get("updated_time") or item.get("updated"))


def item_url(kind: str, item: dict[str, Any]) -> str:
    raw = item.get("url")
    if isinstance(raw, str) and raw:
        if raw.startswith("http"):
            return raw
        return urllib.parse.urljoin("https://www.zhihu.com/", raw)

    item_id = str(item.get("id") or "")
    if kind == "answers":
        question = item.get("question") if isinstance(item.get("question"), dict) else {}
        question_id = question.get("id") or ""
        if question_id and item_id:
            return f"https://www.zhihu.com/question/{question_id}/answer/{item_id}"
    if kind == "articles" and item_id:
        return f"https://zhuanlan.zhihu.com/p/{item_id}"
    if kind == "pins" and item_id:
        return f"https://www.zhihu.com/pins/{item_id}"
    return ""


def pin_text_from_blocks(value: Any) -> str:
    if isinstance(value, str):
        return html_to_markdown(value)
    if not isinstance(value, list):
        return ""

    parts: list[str] = []
    for block in value:
        if not isinstance(block, dict):
            continue
        text = block.get("own_text") or block.get("content") or block.get("title") or ""
        if isinstance(text, str) and text.strip():
            parts.append(html_to_markdown(text))
    return "\n\n".join(part for part in parts if part).strip()


def pin_blocks_to_markdown(value: Any) -> str:
    if isinstance(value, str):
        return html_to_markdown(value)
    if not isinstance(value, list):
        return ""

    parts: list[str] = []
    for block in value:
        if not isinstance(block, dict):
            continue

        block_type = str(block.get("type") or "")
        if block_type == "image":
            image_url = block.get("original_url") or block.get("url")
            if isinstance(image_url, str) and image_url:
                parts.append(f"![image]({image_url})")
            continue

        link_url = block.get("url") or block.get("original_url")
        text = block.get("own_text") or block.get("content") or block.get("title") or ""
        if isinstance(text, str):
            text = html_to_markdown(text)
        else:
            text = ""
        if isinstance(link_url, str) and link_url and text:
            parts.append(f"[{text}]({link_url})")
        elif text:
            parts.append(text)

    return "\n\n".join(parts).strip()


def item_content_markdown(kind: str, item: dict[str, Any]) -> str:
    if kind == "pins":
        return pin_blocks_to_markdown(item.get("content") or item.get("excerpt"))
    return html_to_markdown(str(item.get("content") or item.get("excerpt") or ""))


def item_title(kind: str, item: dict[str, Any]) -> str:
    if kind == "answers":
        question = item.get("question") if isinstance(item.get("question"), dict) else {}
        title = question.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
        return f"answer-{item.get('id', 'unknown')}"
    if kind == "pins":
        title = pin_text_from_blocks(item.get("content") or item.get("excerpt"))
        first_line = next((line.strip() for line in title.splitlines() if line.strip()), "")
        return first_line[:60] or f"{KIND_CONFIGS[kind].label}-{item.get('id', 'unknown')}"
    title = item.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    excerpt = item.get("excerpt") or item.get("content") or ""
    markdown = html_to_markdown(str(excerpt))
    first_line = next((line.strip() for line in markdown.splitlines() if line.strip()), "")
    return first_line[:60] or f"{KIND_CONFIGS[kind].label}-{item.get('id', 'unknown')}"


def item_author(item: dict[str, Any]) -> str:
    author = item.get("author")
    if isinstance(author, dict):
        name = author.get("name")
        if isinstance(name, str):
            return name
    return ""


def item_markdown(kind: str, item: dict[str, Any], source_profile: str) -> tuple[str, dict[str, str]]:
    item_id = str(item.get("id") or "")
    title = item_title(kind, item)
    url = item_url(kind, item)
    created = item_created(item)
    updated = item_updated(item)
    author = item_author(item)
    content = item_content_markdown(kind, item)
    label = KIND_CONFIGS[kind].label

    if not content:
        content = "_No content returned by the list API._"

    front_matter = {
        "source": "zhihu",
        "kind": label,
        "id": item_id,
        "title": title,
        "url": url,
        "profile": source_profile,
        "author": author,
        "created": created,
        "updated": updated,
        "crawled_at": now_utc(),
    }

    lines = ["---"]
    for key, value in front_matter.items():
        lines.append(f"{key}: {yaml_quote(value)}")
    lines.extend(
        [
            "---",
            "",
            f"# {title}",
            "",
        ]
    )
    if url:
        lines.append(f"Source: [{label}]({url})")
    if created:
        lines.append(f"Created: {created}")
    if updated:
        lines.append(f"Updated: {updated}")
    if author:
        lines.append(f"Author: {author}")
    lines.extend(["", content, ""])

    record = {
        "key": f"{kind}:{item_id}",
        "kind": label,
        "id": item_id,
        "title": title,
        "url": url,
        "created": created,
        "updated": updated,
        "author": author,
    }
    return "\n".join(lines), record


def read_cookie(cookie_file: Path | None) -> str | None:
    if not cookie_file:
        return None
    text = cookie_file.read_text(encoding="utf-8").strip()
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    return text or None


def build_headers(token: str, user_agent: str, cookie: str | None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": f"https://www.zhihu.com/people/{token}",
        "User-Agent": user_agent,
    }
    if cookie:
        headers["Cookie"] = cookie
    return headers


def looks_like_risk_page(body: bytes) -> bool:
    text = body[:5000].decode("utf-8", errors="ignore").lower()
    markers = [
        "captcha",
        "verify",
        "unusual",
        "安全验证",
        "验证码",
        "请进行验证",
        "访问过于频繁",
        "need_login",
    ]
    return any(marker in text for marker in markers)


def fetch_json(
    url: str,
    headers: dict[str, str],
    timeout: float,
    retries: int,
    retry_sleep: float,
) -> dict[str, Any]:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                status = response.status
                content_type = response.headers.get("content-type", "")
        except urllib.error.HTTPError as exc:
            body = exc.read()
            status = exc.code
            if status in {401, 403, 429} or looks_like_risk_page(body):
                raise CrawlStopped(
                    f"Stopped after HTTP {status}. Zhihu asked for login, verification, or throttling."
                ) from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        else:
            if status in {401, 403, 429} or looks_like_risk_page(body):
                raise CrawlStopped(
                    f"Stopped after HTTP {status}. Zhihu asked for login, verification, or throttling."
                )
            if "json" not in content_type.lower() and looks_like_risk_page(body):
                raise CrawlStopped("Stopped because Zhihu returned a verification page instead of JSON.")
            try:
                decoded = body.decode("utf-8")
                data = json.loads(decoded)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                snippet = body[:200].decode("utf-8", errors="replace")
                raise RuntimeError(f"Expected JSON but got: {snippet}") from exc
            if isinstance(data, dict):
                return data
            raise RuntimeError("Expected a JSON object response.")

        if attempt < retries:
            time.sleep(retry_sleep * (attempt + 1))

    assert last_error is not None
    raise RuntimeError(f"Request failed after {retries + 1} attempts: {last_error}") from last_error


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    records: dict[str, dict[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        key = str(record.get("key") or "")
        if key:
            records[key] = record
    return records


def write_manifest(path: Path, records: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(records.values(), key=lambda item: item.get("created") or "", reverse=True)
    text = "".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in ordered)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def write_index(path: Path, records: dict[str, dict[str, str]], profile_url: str) -> None:
    ordered = sorted(records.values(), key=lambda item: item.get("created") or "", reverse=True)
    lines = [
        "# Zhihu crawl index",
        "",
        f"Profile: {profile_url}",
        f"Items: {len(ordered)}",
        f"Updated: {now_utc()}",
        "",
    ]
    for record in ordered:
        file_name = record.get("file", "")
        title = record.get("title") or record.get("id") or "untitled"
        created = record.get("created") or ""
        kind = record.get("kind") or ""
        if file_name:
            lines.append(f"- {created} [{kind}] [{title}]({file_name})")
        else:
            lines.append(f"- {created} [{kind}] {title}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def state_for_kind(state: dict[str, Any], kind: str) -> dict[str, Any]:
    kinds = state.setdefault("kinds", {})
    return kinds.setdefault(
        kind,
        {
            "offset": 0,
            "next_url": None,
            "done": False,
            "pages": 0,
            "items": 0,
        },
    )


def sleep_between_requests(min_seconds: float, max_seconds: float) -> None:
    if max_seconds <= 0:
        return
    if min_seconds < 0:
        min_seconds = 0
    if max_seconds < min_seconds:
        max_seconds = min_seconds
    duration = random.uniform(min_seconds, max_seconds)
    if duration > 0:
        time.sleep(duration)


def save_item(
    out_dir: Path,
    kind: str,
    item: dict[str, Any],
    source_profile: str,
    overwrite: bool,
) -> tuple[str, dict[str, str]]:
    markdown, record = item_markdown(kind, item, source_profile)
    created = record.get("created") or ""
    date_prefix = created[:10] if len(created) >= 10 else "unknown-date"
    fallback = f"{kind}-{record['id'] or 'unknown'}"
    slug = slugify(record.get("title") or "", fallback=fallback)
    file_name = f"{date_prefix}-{kind}-{record['id'] or 'unknown'}-{slug}.md"
    kind_dir = out_dir / kind
    kind_dir.mkdir(parents=True, exist_ok=True)
    path = kind_dir / file_name
    if overwrite or not path.exists():
        path.write_text(markdown, encoding="utf-8")
    record["file"] = f"{kind}/{file_name}"
    return record["file"], record


def crawl_kind(
    token: str,
    profile_url: str,
    kind: str,
    args: argparse.Namespace,
    state: dict[str, Any],
    records: dict[str, dict[str, str]],
) -> tuple[int, int]:
    kind_state = state_for_kind(state, kind)
    if args.force_kinds:
        kind_state.update(
            {
                "offset": 0,
                "next_url": None,
                "done": False,
                "pages": 0,
                "items": 0,
            }
        )
    if kind_state.get("done"):
        print(f"[{kind}] already done, skipping")
        return 0, 0

    headers = build_headers(token, args.user_agent, read_cookie(args.cookie_file))
    pages_this_run = 0
    saved_this_run = 0

    while True:
        if args.max_pages and pages_this_run >= args.max_pages:
            print(f"[{kind}] reached --max-pages={args.max_pages}")
            break
        if args.max_items and saved_this_run >= args.max_items:
            print(f"[{kind}] reached --max-items={args.max_items}")
            break

        next_url = safe_next_url(kind_state.get("next_url"), token=token, kind=kind)
        if kind_state.get("next_url") and not next_url:
            kind_state["next_url"] = None
        offset = int(kind_state.get("offset") or 0)
        url = next_url or build_url(token, kind, offset=offset, limit=args.limit)

        print(f"[{kind}] page={kind_state.get('pages', 0) + 1} offset={offset} url={redact_query(url)}")
        data = fetch_json(
            url=url,
            headers=headers,
            timeout=args.timeout,
            retries=args.retries,
            retry_sleep=args.retry_sleep,
        )
        page_items = data.get("data") or []
        if not isinstance(page_items, list):
            raise RuntimeError(f"[{kind}] expected data list, got {type(page_items).__name__}")

        page_saved = 0
        for item in page_items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "")
            if not item_id:
                continue
            key = f"{kind}:{item_id}"
            if key in records and not args.overwrite:
                continue
            _, record = save_item(args.out_dir, kind, item, profile_url, overwrite=args.overwrite)
            records[key] = record
            page_saved += 1
            saved_this_run += 1

        pages_this_run += 1
        kind_state["pages"] = int(kind_state.get("pages") or 0) + 1
        kind_state["items"] = int(kind_state.get("items") or 0) + page_saved

        paging = data.get("paging") if isinstance(data.get("paging"), dict) else {}
        is_end = bool(paging.get("is_end"))
        safe_next = safe_next_url(paging.get("next"), token=token, kind=kind)
        if is_end or not page_items or not safe_next:
            kind_state["done"] = True
            kind_state["next_url"] = None
            print(f"[{kind}] done, saved {saved_this_run} new items in this run")
            break

        kind_state["next_url"] = safe_next
        parsed_next = urllib.parse.urlparse(safe_next)
        next_params = urllib.parse.parse_qs(parsed_next.query)
        next_offset = next_params.get("offset", [offset + args.limit])[0]
        try:
            kind_state["offset"] = int(next_offset)
        except ValueError:
            kind_state["offset"] = offset + args.limit

        write_json(args.state_file, state)
        write_manifest(args.manifest_file, records)
        write_index(args.out_dir / "index.md", records, profile_url)

        if args.max_items and saved_this_run >= args.max_items:
            break
        sleep_between_requests(args.sleep_min, args.sleep_max)

    write_json(args.state_file, state)
    write_manifest(args.manifest_file, records)
    write_index(args.out_dir / "index.md", records, profile_url)
    return pages_this_run, saved_this_run


def redact_query(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    compact = {}
    for key in ("offset", "limit", "sort_by"):
        if key in params:
            compact[key] = params[key][0]
    query = urllib.parse.urlencode(compact)
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", query, ""))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Crawl a Zhihu profile's authored answers, articles, and pins into Markdown.",
    )
    parser.add_argument(
        "profile",
        nargs="?",
        default=DEFAULT_PROFILE,
        help=f"Zhihu profile URL or token. Default: {DEFAULT_PROFILE}",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help=f"Output directory. Default: {DEFAULT_OUT_DIR}",
    )
    parser.add_argument(
        "--kinds",
        nargs="+",
        choices=sorted(KIND_CONFIGS),
        default=["answers", "articles", "pins"],
        help="Content kinds to crawl.",
    )
    parser.add_argument("--limit", type=int, default=20, help="Items per API page.")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Maximum pages per kind in this run. 0 means no explicit limit.",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=0,
        help="Maximum newly saved items per kind in this run. 0 means no explicit limit.",
    )
    parser.add_argument("--sleep-min", type=float, default=1.5, help="Minimum seconds between pages.")
    parser.add_argument("--sleep-max", type=float, default=4.0, help="Maximum seconds between pages.")
    parser.add_argument("--timeout", type=float, default=20.0, help="Request timeout in seconds.")
    parser.add_argument("--retries", type=int, default=2, help="Network retries for transient errors.")
    parser.add_argument("--retry-sleep", type=float, default=5.0, help="Base retry sleep in seconds.")
    parser.add_argument(
        "--cookie-file",
        type=Path,
        default=None,
        help="Optional file containing your own Zhihu Cookie header.",
    )
    parser.add_argument(
        "--user-agent",
        default=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0 Safari/537.36"
        ),
        help="User-Agent header.",
    )
    parser.add_argument("--overwrite", action="store_true", help="Rewrite existing Markdown files.")
    parser.add_argument("--force-kinds", action="store_true", help="Re-crawl selected kinds from offset 0.")
    args = parser.parse_args(argv)

    if args.limit <= 0 or args.limit > 20:
        raise SystemExit("--limit must be between 1 and 20")
    if args.max_pages < 0:
        raise SystemExit("--max-pages must be >= 0")
    if args.max_items < 0:
        raise SystemExit("--max-items must be >= 0")

    args.out_dir = args.out_dir.resolve()
    args.state_file = args.out_dir / ".crawl-state.json"
    args.manifest_file = args.out_dir / "manifest.jsonl"
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    token = parse_profile_token(args.profile)
    profile_url = f"https://www.zhihu.com/people/{token}"
    args.out_dir.mkdir(parents=True, exist_ok=True)

    state = load_json(
        args.state_file,
        {
            "profile": profile_url,
            "token": token,
            "created_at": now_utc(),
            "kinds": {},
        },
    )
    state["profile"] = profile_url
    state["token"] = token
    state["updated_at"] = now_utc()

    records = load_manifest(args.manifest_file)

    print(f"profile={profile_url}")
    print(f"out_dir={args.out_dir}")
    print(f"kinds={','.join(args.kinds)} limit={args.limit} sleep={args.sleep_min}-{args.sleep_max}s")

    total_pages = 0
    total_saved = 0
    try:
        for kind in args.kinds:
            pages, saved = crawl_kind(
                token=token,
                profile_url=profile_url,
                kind=kind,
                args=args,
                state=state,
                records=records,
            )
            total_pages += pages
            total_saved += saved
            sleep_between_requests(args.sleep_min, args.sleep_max)
    except KeyboardInterrupt:
        print("\nInterrupted. State has been saved for resume.", file=sys.stderr)
        write_json(args.state_file, state)
        write_manifest(args.manifest_file, records)
        write_index(args.out_dir / "index.md", records, profile_url)
        return 130
    except CrawlStopped as exc:
        print(str(exc), file=sys.stderr)
        write_json(args.state_file, state)
        write_manifest(args.manifest_file, records)
        write_index(args.out_dir / "index.md", records, profile_url)
        return 2

    print(f"finished pages={total_pages} new_items={total_saved} total_items={len(records)}")
    print(f"index={args.out_dir / 'index.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
