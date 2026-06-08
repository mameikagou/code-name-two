#!/usr/bin/env -S uv run
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright>=1.60.0"]
# ///

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from playwright.async_api import BrowserContext
from playwright.async_api import Page
from playwright.async_api import async_playwright

from zhihu_crawl import DEFAULT_OUT_DIR
from zhihu_crawl import DEFAULT_PROFILE
from zhihu_crawl import KIND_CONFIGS
from zhihu_crawl import CrawlStopped
from zhihu_crawl import build_url
from zhihu_crawl import load_json
from zhihu_crawl import load_manifest
from zhihu_crawl import now_utc
from zhihu_crawl import parse_profile_token
from zhihu_crawl import redact_query
from zhihu_crawl import safe_next_url
from zhihu_crawl import save_item
from zhihu_crawl import sleep_between_requests
from zhihu_crawl import state_for_kind
from zhihu_crawl import write_index
from zhihu_crawl import write_json
from zhihu_crawl import write_manifest


DEFAULT_USER_DATA_DIR = Path(".browser/zhihu")

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except AttributeError:
    pass


def activate_chrome() -> None:
    if platform.system() != "Darwin":
        return
    try:
        subprocess.run(
            ["osascript", "-e", 'tell application "Google Chrome" to activate'],
            check=False,
            timeout=3,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return


async def browser_fetch_json(page: Page, url: str, timeout: float) -> dict[str, Any]:
    result = await page.evaluate(
        """
        async ({ url, timeoutMs }) => {
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), timeoutMs);
          try {
            const response = await fetch(url, {
              method: "GET",
              credentials: "include",
              headers: {
                "Accept": "application/json, text/plain, */*"
              },
              signal: controller.signal
            });
            const text = await response.text();
            return {
              ok: response.ok,
              status: response.status,
              contentType: response.headers.get("content-type") || "",
              text
            };
          } finally {
            clearTimeout(timer);
          }
        }
        """,
        {"url": url, "timeoutMs": int(timeout * 1000)},
    )

    status = int(result.get("status") or 0)
    text = str(result.get("text") or "")
    if status in {401, 403, 429} or looks_like_block(text):
        raise CrawlStopped(f"Stopped after browser fetch HTTP {status}. Login, verification, or throttling is required.")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        snippet = text[:200].replace("\n", " ")
        raise RuntimeError(f"Expected JSON from browser fetch, got: {snippet}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("Expected a JSON object response.")
    return data


def looks_like_block(text: str) -> bool:
    lowered = text[:5000].lower()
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
    return any(marker in lowered for marker in markers)


async def api_ready(page: Page, token: str, timeout: float) -> bool:
    probe_url = build_url(token, "answers", offset=0, limit=1)
    try:
        data = await browser_fetch_json(page, probe_url, timeout=timeout)
    except CrawlStopped:
        return False
    except Exception:
        return False
    return isinstance(data.get("data"), list)


async def wait_for_login(page: Page, token: str, args: argparse.Namespace) -> None:
    if await api_ready(page, token, args.timeout):
        return
    if args.headless:
        raise CrawlStopped("Headless browser is not logged in. Run once without --headless and login first.")

    await page.bring_to_front()
    activate_chrome()
    print("Zhihu API is not ready in this browser session.")
    print("Login or finish verification in the opened browser window. Waiting...")

    deadline = asyncio.get_running_loop().time() + args.login_timeout
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(3)
        if await api_ready(page, token, args.timeout):
            print("Browser session is ready.")
            return
    raise CrawlStopped(f"Login was not completed within {args.login_timeout} seconds.")


async def crawl_kind_with_browser(
    page: Page,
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

    pages_this_run = 0
    saved_this_run = 0
    while True:
        if args.max_pages and pages_this_run >= args.max_pages:
            print(f"[{kind}] reached --max-pages={args.max_pages}")
            break
        if args.max_items and saved_this_run >= args.max_items:
            print(f"[{kind}] reached --max-items={args.max_items}")
            break

        offset = int(kind_state.get("offset") or 0)
        next_url = safe_next_url(kind_state.get("next_url"), token=token, kind=kind)
        if kind_state.get("next_url") and not next_url:
            kind_state["next_url"] = None
        url = next_url or build_url(token, kind, offset=offset, limit=args.limit)
        print(f"[{kind}] page={kind_state.get('pages', 0) + 1} offset={offset} url={redact_query(url)}")

        data = await browser_fetch_json(page, url, timeout=args.timeout)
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


async def launch_context(args: argparse.Namespace) -> BrowserContext:
    playwright = await async_playwright().start()
    launch_args: dict[str, Any] = {
        "headless": args.headless,
        "viewport": {"width": 1365, "height": 900},
        "user_agent": args.user_agent,
    }
    if not args.headless:
        launch_args["args"] = [
            "--new-window",
            "--window-position=80,80",
            "--window-size=1365,900",
        ]
    if args.channel:
        launch_args["channel"] = args.channel
    try:
        context = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(args.user_data_dir),
            **launch_args,
        )
    except Exception:
        await playwright.stop()
        raise
    setattr(context, "_codex_playwright", playwright)
    return context


async def close_context(context: BrowserContext) -> None:
    playwright = getattr(context, "_codex_playwright", None)
    await context.close()
    if playwright is not None:
        await playwright.stop()


async def run(args: argparse.Namespace) -> int:
    token = parse_profile_token(args.profile)
    profile_url = f"https://www.zhihu.com/people/{token}"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.user_data_dir.mkdir(parents=True, exist_ok=True)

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
    print(f"user_data_dir={args.user_data_dir}")
    print(f"kinds={','.join(args.kinds)} limit={args.limit} sleep={args.sleep_min}-{args.sleep_max}s")

    context = await launch_context(args)
    try:
        page = context.pages[0] if context.pages else await context.new_page()
        print("opening profile page in browser...")
        await page.goto(profile_url, wait_until="domcontentloaded", timeout=int(args.nav_timeout * 1000))
        await wait_for_login(page, token, args)

        total_pages = 0
        total_saved = 0
        for kind in args.kinds:
            pages, saved = await crawl_kind_with_browser(
                page=page,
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
    finally:
        write_json(args.state_file, state)
        write_manifest(args.manifest_file, records)
        write_index(args.out_dir / "index.md", records, profile_url)
        await close_context(context)

    print(f"finished pages={total_pages} new_items={total_saved} total_items={len(records)}")
    print(f"index={args.out_dir / 'index.md'}")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Use a Playwright browser session to crawl a Zhihu profile into Markdown.",
    )
    parser.add_argument(
        "profile",
        nargs="?",
        default=DEFAULT_PROFILE,
        help=f"Zhihu profile URL or token. Default: {DEFAULT_PROFILE}",
    )
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--user-data-dir", type=Path, default=DEFAULT_USER_DATA_DIR)
    parser.add_argument(
        "--kinds",
        nargs="+",
        choices=sorted(KIND_CONFIGS),
        default=["answers", "articles", "pins"],
    )
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--max-pages", type=int, default=0)
    parser.add_argument("--max-items", type=int, default=0)
    parser.add_argument("--sleep-min", type=float, default=0.8)
    parser.add_argument("--sleep-max", type=float, default=2.2)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--nav-timeout", type=float, default=60.0)
    parser.add_argument("--login-timeout", type=float, default=300.0)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--channel", default="chrome", help="Playwright browser channel. Default: chrome")
    parser.add_argument(
        "--user-agent",
        default=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0 Safari/537.36"
        ),
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--force-kinds", action="store_true", help="Re-crawl selected kinds from offset 0.")
    args = parser.parse_args(argv)

    if args.limit <= 0 or args.limit > 20:
        raise SystemExit("--limit must be between 1 and 20")
    if args.max_pages < 0:
        raise SystemExit("--max-pages must be >= 0")
    if args.max_items < 0:
        raise SystemExit("--max-items must be >= 0")

    args.out_dir = args.out_dir.resolve()
    args.user_data_dir = args.user_data_dir.resolve()
    args.state_file = args.out_dir / ".crawl-state.json"
    args.manifest_file = args.out_dir / "manifest.jsonl"
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    try:
        return asyncio.run(run(args))
    except CrawlStopped as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
