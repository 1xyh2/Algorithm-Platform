from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from alg_crawl.browser import InteractiveBrowserSession
from alg_crawl.cache import DEFAULT_CACHE_DIR, CrawlerCache, atomic_write_text
from alg_crawl.http_client import PoliteHttpClient, resolve_site_cookies
from alg_crawl.mappings import load_mappings
from alg_crawl.models import MAX_IMPORT_BATCH_SIZE, ConversionReport, CrawlerError, SiteName
from alg_crawl.packager import convert_cached_target
from alg_crawl.parsers import NormalizedTarget, normalize_site
from alg_crawl.parsers.atcoder import fetch_atcoder_target, normalize_atcoder_target
from alg_crawl.parsers.codeforces import fetch_codeforces_target, normalize_codeforces_target
from alg_crawl.parsers.luogu import fetch_luogu_target, normalize_luogu_target
from alg_crawl.pusher import (
    LoadedImportPackage,
    format_push_summary,
    load_push_package,
    push_package,
)


def _add_push_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--api-url", default=None, help="Platform API base URL (or ALG_API_URL)")
    parser.add_argument("--token", default=None, help="Import API bearer token (or ALG_IMPORT_TOKEN)")
    parser.add_argument(
        "--on-conflict",
        choices=("skip", "update_statement"),
        default="skip",
        help="Duplicate policy for (source_platform, external_id)",
    )
    parser.add_argument(
        "--visibility",
        choices=("platform_public", "org_only", "private"),
        default=None,
        help="Optional visibility override within token scope",
    )
    parser.add_argument(
        "--auto-generate-tests",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Request server-side AI Test Case Generator on imported problems",
    )
    parser.add_argument(
        "--auto-translate",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Request server-side bilingual AI translation on foreign problems",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=MAX_IMPORT_BATCH_SIZE,
        help=f"Maximum items per push batch (1..{MAX_IMPORT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and plan batches without sending HTTP requests",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Write machine-readable JSON report to this path",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds for push requests",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="alg-crawl",
        description="Standalone two-stage crawler CLI for Luogu, Codeforces, and AtCoder.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch raw HTML/JSON/images into .crawler-cache/")
    p_fetch.add_argument("site", help="Target site: luogu, codeforces, or atcoder")
    p_fetch.add_argument("target", help="Problem ID, contest ID, or URL")
    p_fetch.add_argument("--contest", action="store_true", help="Treat target as a full contest")
    p_fetch.add_argument("--lang", choices=("en", "ja"), default="en", help="Preferred language")
    p_fetch.add_argument("--cookie-file", type=Path, default=None, help="Netscape or JSON cookie file")
    p_fetch.add_argument(
        "--browser",
        action="store_true",
        help="Use L2 visible local Playwright browser profile for manual verification",
    )
    p_fetch.add_argument(
        "--from-html",
        type=Path,
        default=None,
        help="Use L3 offline browser-saved HTML file or directory",
    )
    p_fetch.add_argument(
        "--allow-luogu-mirror",
        action="store_true",
        help="Allow CF*/AT* mirror problems on Luogu",
    )
    p_fetch.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(DEFAULT_CACHE_DIR),
        help="Two-stage cache directory (default: .crawler-cache)",
    )
    p_fetch.add_argument("--force", action="store_true", help="Re-fetch already cached items")
    p_fetch.add_argument(
        "--push",
        action="store_true",
        help="Convert and push immediately after fetching",
    )
    p_fetch.add_argument("--mappings", type=Path, default=None, help="Custom mappings.yaml path")
    p_fetch.add_argument("--output", type=Path, default=None, help="Output package path for --push")
    p_fetch.add_argument(
        "--allow-missing-assets",
        action="store_true",
        help="Continue with placeholder when assets are missing during --push convert",
    )
    p_fetch.add_argument(
        "--force-unsupported",
        action="store_true",
        help="Allow unsupported single problems as draft during --push convert",
    )
    _add_push_flags(p_fetch)

    p_convert = sub.add_parser(
        "convert",
        help="Convert cached HTML/JSON/images offline into a Problem Importer v1 package",
    )
    p_convert.add_argument("site", help="Target site: luogu, codeforces, or atcoder")
    p_convert.add_argument("target", help="Cached problem ID, contest ID, or URL")
    p_convert.add_argument(
        "--cache-dir",
        type=Path,
        default=Path(DEFAULT_CACHE_DIR),
        help="Two-stage cache directory (default: .crawler-cache)",
    )
    p_convert.add_argument("--output", type=Path, default=None, help="Output .zip or .json path")
    p_convert.add_argument(
        "--format",
        choices=("zip", "json"),
        default=None,
        help="Package format (default: zip, or inferred from --output)",
    )
    p_convert.add_argument("--lang", choices=("en", "ja", "zh"), default="en", help="Preferred language")
    p_convert.add_argument("--mappings", type=Path, default=None, help="Custom mappings.yaml path")
    p_convert.add_argument(
        "--force",
        action="store_true",
        help="Allow unsupported single problems as draft with warning",
    )
    p_convert.add_argument(
        "--allow-luogu-mirror",
        action="store_true",
        help="Allow CF*/AT* mirror problems on Luogu",
    )
    p_convert.add_argument(
        "--allow-missing-assets",
        action="store_true",
        help="Continue with placeholder text when an asset is missing",
    )
    p_convert.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Write machine-readable conversion report JSON",
    )

    p_push = sub.add_parser(
        "push",
        help="Pre-validate, auto-batch (<=100), and push a package to POST /api/v1/import/problems",
    )
    p_push.add_argument("package_path", type=Path, help="Path to .zip, .json, or cache directory")
    p_push.add_argument("--mappings", type=Path, default=None, help="Custom mappings.yaml path")
    p_push.add_argument("--lang", choices=("en", "ja", "zh"), default="en", help="Preferred language")
    p_push.add_argument("--force", action="store_true", help="Force unsupported single problem")
    p_push.add_argument("--allow-luogu-mirror", action="store_true", help="Allow Luogu mirrors")
    p_push.add_argument(
        "--allow-missing-assets",
        action="store_true",
        help="Allow missing assets when pushing directly from a raw cache directory",
    )
    _add_push_flags(p_push)

    return parser


def _format_conversion_summary(report: ConversionReport) -> str:
    lines = [
        f"[CONVERT] site={report.site} target={report.target} mode={report.mode} "
        f"converted={report.converted} skipped_unsupported={report.skipped_unsupported} "
        f"blocked_unsupported={report.blocked_unsupported} failed={report.failed}"
    ]
    if report.output_path:
        lines.append(f"  output={report.output_path}")
    for item in report.items:
        warn_part = f" warnings={item.warnings}" if item.warnings else ""
        err_part = f" error={item.error_code}: {item.error}" if item.error else ""
        lines.append(f"  - [{item.status}] {item.external_id}{warn_part}{err_part}")
    return "\n".join(lines)


def _run_fetch(args: argparse.Namespace) -> int:
    site = normalize_site(args.site)
    mappings = load_mappings(args.mappings)
    cache = CrawlerCache(args.cache_dir)

    if site == "luogu":
        if args.contest:
            raise CrawlerError(
                "UNSUPPORTED_CONTEST_MODE",
                "Luogu crawler supports single-problem fetch only (P*/B*)",
            )
        target = normalize_luogu_target(
            args.target,
            mappings=mappings,
            allow_mirror=args.allow_luogu_mirror,
        )
    elif site == "codeforces":
        target = normalize_codeforces_target(args.target, force_contest=args.contest)
    else:
        target = normalize_atcoder_target(args.target, force_contest=args.contest)

    if args.browser and args.from_html is not None:
        raise CrawlerError("CONFLICTING_FLAGS", "Use either --browser or --from-html, not both")

    if args.from_html is not None:
        result = _dispatch_fetch(
            site,
            target,
            cache=cache,
            from_html=args.from_html,
            force_fetch=args.force,
        )
    elif args.browser:
        profile_dir = Path(args.cache_dir) / "_browser_profiles" / site
        with InteractiveBrowserSession(site, profile_dir=profile_dir) as browser:
            result = _dispatch_fetch(
                site,
                target,
                cache=cache,
                browser=browser,
                force_fetch=args.force,
            )
    else:
        cookies = resolve_site_cookies(site, cookie_file=args.cookie_file)
        with PoliteHttpClient(site, cookies=cookies) as client:
            result = _dispatch_fetch(
                site,
                target,
                cache=cache,
                http_client=client,
                force_fetch=args.force,
            )

    print(
        f"[FETCH] site={site} target={target.cache_key} mode={target.mode} "
        f"fetched={result['fetched']} skipped_cached={result['skipped_cached']} "
        f"cache={cache.target_dir(site, target.cache_key)}"
    )

    if not args.push:
        return 0

    conv_report, envelope, assets = convert_cached_target(
        site,
        target.cache_key,
        cache=cache,
        mappings_path=args.mappings,
        output_path=args.output,
        lang=args.lang,
        force=args.force_unsupported,
        allow_luogu_mirror=args.allow_luogu_mirror,
        allow_missing_assets=args.allow_missing_assets,
    )
    print(_format_conversion_summary(conv_report))
    if envelope is None or conv_report.blocked_unsupported > 0 or conv_report.failed > 0:
        return 1

    push_report = push_package(
        LoadedImportPackage(envelope=envelope, assets_by_rel_path=assets),
        api_url=args.api_url,
        token=args.token,
        on_conflict=args.on_conflict,
        visibility=args.visibility,
        auto_generate_tests=args.auto_generate_tests,
        auto_translate=args.auto_translate,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
        timeout=args.timeout,
    )
    print(format_push_summary(push_report))
    if args.report_json is not None:
        atomic_write_text(
            args.report_json,
            json.dumps(
                {"convert": conv_report.to_dict(), "push": push_report.to_dict()},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    return 0 if push_report.failed == 0 else 1


def _dispatch_fetch(
    site: SiteName,
    target: NormalizedTarget,
    *,
    cache: CrawlerCache,
    http_client: PoliteHttpClient | None = None,
    browser: InteractiveBrowserSession | None = None,
    from_html: Path | None = None,
    force_fetch: bool = False,
) -> dict:
    if site == "luogu":
        return fetch_luogu_target(
            target,
            cache=cache,
            http_client=http_client,
            browser=browser,
            from_html=from_html,
            force_fetch=force_fetch,
        )
    if site == "codeforces":
        return fetch_codeforces_target(
            target,
            cache=cache,
            http_client=http_client,
            browser=browser,
            from_html=from_html,
            force_fetch=force_fetch,
        )
    return fetch_atcoder_target(
        target,
        cache=cache,
        http_client=http_client,
        browser=browser,
        from_html=from_html,
        force_fetch=force_fetch,
    )


def _run_convert(args: argparse.Namespace) -> int:
    cache = CrawlerCache(args.cache_dir)
    report, envelope, _assets = convert_cached_target(
        args.site,
        args.target,
        cache=cache,
        mappings_path=args.mappings,
        output_path=args.output,
        output_format=args.format,
        lang=args.lang,
        force=args.force,
        allow_luogu_mirror=args.allow_luogu_mirror,
        allow_missing_assets=args.allow_missing_assets,
    )
    print(_format_conversion_summary(report))
    if args.report_json is not None:
        atomic_write_text(
            args.report_json,
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        )
    if envelope is None or report.blocked_unsupported > 0 or report.failed > 0:
        return 1
    return 0


def _run_push(args: argparse.Namespace) -> int:
    pkg = load_push_package(
        args.package_path,
        mappings_path=args.mappings,
        lang=args.lang,
        force=args.force,
        allow_luogu_mirror=args.allow_luogu_mirror,
        allow_missing_assets=args.allow_missing_assets,
    )
    report = push_package(
        pkg,
        api_url=args.api_url,
        token=args.token,
        on_conflict=args.on_conflict,
        visibility=args.visibility,
        auto_generate_tests=args.auto_generate_tests,
        auto_translate=args.auto_translate,
        batch_size=args.batch_size,
        dry_run=args.dry_run,
        timeout=args.timeout,
    )
    print(format_push_summary(report))
    if args.report_json is not None:
        atomic_write_text(
            args.report_json,
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        )
    return 0 if report.failed == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "fetch":
            return _run_fetch(args)
        if args.command == "convert":
            return _run_convert(args)
        if args.command == "push":
            return _run_push(args)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except CrawlerError as exc:
        print(f"[ERROR] {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"[ERROR] NOT_FOUND: {exc}", file=sys.stderr)
        return 1
