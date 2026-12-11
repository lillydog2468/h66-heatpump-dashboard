"""Command line for the read-only poller."""

from __future__ import annotations

import argparse
import logging
import sys

from poller.config import load_config
from poller.fetch import ReadOnlyError
from poller.loop import dry_run, run


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read the Husdata H66 home page and publish a dashboard. Read-only.",
    )
    parser.add_argument("--config", help="Path to config.json. Defaults to ./config.json or H66_CONFIG.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Read once, export JSON, then exit.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read once, print a summary, and write nothing.",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="Write the JSON files but do not commit or push them.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        cfg = load_config(args.config)
    except (OSError, ValueError, ReadOnlyError, KeyError) as exc:
        logging.error("config: %s", exc)
        return 2
    if cfg.poll_interval_seconds < 10 or cfg.poll_interval_seconds > 120:
        logging.warning(
            "poll interval is %ss; 10 to 120 seconds is the intended range",
            cfg.poll_interval_seconds,
        )
    if args.dry_run:
        return dry_run(cfg)
    try:
        return run(cfg, once=args.once, push=not args.no_push)
    except KeyboardInterrupt:
        logging.info("stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
