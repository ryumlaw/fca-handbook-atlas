"""Command line:  python -m fca <command>

  fetch tree                      download the handbook tree
  fetch glossary [--filter-by X]  download the glossary
  fetch chapters [options]        download chapters (missing + previous errors by default)
  load [--force]                  load every changed raw file into data/db/fca.db
  status                          progress, row counts, broken links
  update [--max N] [--glossary]   fetch tree, load, fetch missing/stale chapters, load
  web [--port 8765]               local web UI (status + buttons to fetch/process)
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys

from fca.config import PATHS, ConfigError, load_settings
from fca.db import connect

log = logging.getLogger("fca")

EXIT_OK, EXIT_FAIL, EXIT_CONFIG, EXIT_INTERRUPTED = 0, 1, 2, 130


def _setup_logging(verbose: bool) -> None:
    PATHS.log_dir.mkdir(parents=True, exist_ok=True)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
    logfile = logging.handlers.RotatingFileHandler(PATHS.log_dir / "fca.log", maxBytes=5_000_000,
                                                   backupCount=3, encoding="utf-8")
    logfile.setLevel(logging.DEBUG)
    logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers[:] = [console, logfile]
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m fca", description="FCA Handbook fetch/load pipeline")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("fetch", help="download raw JSON from the API")
    fsub = f.add_subparsers(dest="what", required=True)
    fsub.add_parser("tree")
    g = fsub.add_parser("glossary")
    g.add_argument("--filter-by", help="optional API filter (saved to a separate file, not loaded)")
    c = fsub.add_parser("chapters")
    _chapter_args(c)
    c.add_argument("--sourcebook", nargs="+", metavar="SB", help="only these sourcebooks (e.g. PRIN SYSC)")
    c.add_argument("--chapter", nargs="+", metavar="ID", help="only these chapters (always refetched)")
    c.add_argument("--force", action="store_true", help="refetch even if the file exists")
    c.add_argument("--dry-run", action="store_true", help="list what would be fetched")

    ld = sub.add_parser("load", help="load changed raw files into SQLite")
    ld.add_argument("--force", action="store_true", help="reload every unit even if unchanged")
    ld.add_argument("--chapter", nargs="+", metavar="ID", help="only these chapters (tree/glossary still checked)")

    sub.add_parser("status", help="progress and broken links")

    w = sub.add_parser("web", help="open the local web UI")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--no-browser", action="store_true")

    u = sub.add_parser("update", help="fetch tree, load, fetch missing/stale chapters, load")
    _chapter_args(u)
    u.add_argument("--glossary", action="store_true", help="also refetch the glossary (35 MB)")
    return p


def _chapter_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max", type=int, metavar="N", help="at most N chapters this run")
    p.add_argument("--stale", action="store_true", default=None,
                   help="also refetch chapters whose tree date is newer than the file")
    p.add_argument("--delay", type=float, help="seconds between calls (default FCA_DELAY_SECONDS or 0)")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    _setup_logging(args.verbose)
    try:
        return _dispatch(args)
    except ConfigError as exc:
        log.error("%s", exc)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        log.warning("interrupted; re-run the same command to resume")
        return EXIT_INTERRUPTED


def _dispatch(args: argparse.Namespace) -> int:
    from fca import fetch, load, status  # imported here so `--help` stays fast

    if args.command == "web":
        from fca import web
        web.serve(args.port, open_browser=not args.no_browser)
        return EXIT_OK

    conn = connect(PATHS.db_file)
    try:
        if args.command == "status":
            print(status.report(conn))
            return EXIT_OK

        if args.command == "load":
            chapters = {c.lower() for c in args.chapter} if args.chapter else None
            return _do_load(load, conn, args.force, chapters)

        settings = load_settings()
        from fca.api import ApiError, FcaClient
        client = FcaClient(settings)

        if args.command == "fetch":
            if args.what == "tree":
                return _guard(ApiError, lambda: fetch.fetch_tree(client, settings, PATHS, conn))
            if args.what == "glossary":
                return _guard(ApiError, lambda: fetch.fetch_glossary(client, settings, PATHS, conn, args.filter_by))
            jobs = fetch.select_chapters(conn, PATHS, sourcebooks=args.sourcebook, chapters=args.chapter,
                                         force=args.force, stale=bool(args.stale), limit=args.max)
            return _do_fetch_chapters(fetch, client, settings, conn, jobs, args.delay, args.dry_run)

        if args.command == "update":
            rc = _guard(ApiError, lambda: fetch.fetch_tree(client, settings, PATHS, conn))
            if rc == EXIT_OK and args.glossary:
                rc = _guard(ApiError, lambda: fetch.fetch_glossary(client, settings, PATHS, conn))
            if rc != EXIT_OK:
                return rc
            rc = _do_load(load, conn, False, None)
            stale = True if args.stale is None else args.stale
            jobs = fetch.select_chapters(conn, PATHS, stale=stale, limit=args.max)
            rc = max(rc, _do_fetch_chapters(fetch, client, settings, conn, jobs, args.delay, False))
            if jobs:
                rc = max(rc, _do_load(load, conn, False, None))
            print(status.report(conn))
            return rc
    finally:
        conn.close()
    return EXIT_FAIL


def _guard(exc_type, fn) -> int:
    try:
        fn()
        return EXIT_OK
    except exc_type as exc:
        log.error("%s", exc)
        return EXIT_FAIL


def _do_load(load, conn, force: bool, chapters) -> int:
    rep = load.run_load(conn, PATHS, force=force, chapters=chapters)
    log.info("load: %d loaded, %d unchanged, %d failed%s", len(rep.loaded), rep.skipped, len(rep.failed),
             f", missing files: {', '.join(rep.missing)}" if rep.missing else "")
    for unit_id, err in rep.failed:
        log.error("  %s: %s", unit_id, err)
    return EXIT_FAIL if rep.failed else EXIT_OK


def _do_fetch_chapters(fetch, client, settings, conn, jobs, delay, dry_run: bool) -> int:
    if not jobs:
        log.info("no chapters to fetch")
        return EXIT_OK
    d = settings.delay_seconds if delay is None else delay
    log.info("%d chapter(s) to fetch, %.0fs apart (~%.0f min)", len(jobs), d, len(jobs) * d / 60)
    if dry_run:
        for j in jobs:
            print(f"  {j.chapter_id:<14} sourcebook={j.sourcebook_code:<8} {j.reason:<9} -> {PATHS.rel(j.path)}")
        return EXIT_OK
    rep = fetch.fetch_chapters(client, settings, PATHS, conn, jobs, delay)
    log.info("fetch: %d ok, %d failed%s", len(rep.ok), len(rep.failed), f" (aborted: {rep.aborted})" if rep.aborted else "")
    return EXIT_FAIL if rep.failed else EXIT_OK
