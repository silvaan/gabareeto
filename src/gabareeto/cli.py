"""Command line: ``gabareeto ui|import|export``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import quote

from . import __version__, open
from .core import GabareetoError, default_folder, resolve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gabareeto", description="A versioned golden set in one SQLite file."
    )
    parser.add_argument("--version", action="version", version=f"gabareeto {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    ui = commands.add_parser("ui", help="open the web interface (needs gabareeto[web])")
    ui.add_argument(
        "target",
        nargs="?",
        help="a folder of golden sets, a golden set name or a .db file "
        "(default: GABAREETO_DIR, or the current folder)",
    )
    ui.add_argument("--port", type=int, default=8000, help="port on 127.0.0.1 (default 8000)")

    imp = commands.add_parser("import", help="add examples from a CSV file")
    imp.add_argument("golden_set", help="golden set name or .db file")
    imp.add_argument("csv")

    exp = commands.add_parser("export", help="write the active examples to a CSV file")
    exp.add_argument("golden_set", help="golden set name or .db file")
    exp.add_argument("csv")

    args = parser.parse_args(argv)
    try:
        if args.command == "ui":
            return _ui(args.target, args.port)
        with open(args.golden_set) as gs:
            if args.command == "import":
                r = gs.import_csv(args.csv)
                print(
                    f"Imported {r.added} example(s); skipped {r.skipped_empty} empty and "
                    f"{r.skipped_duplicate} duplicate row(s)."
                )
            else:
                n = gs.export_csv(args.csv)
                print(f"Exported {n} active example(s) to {args.csv}.")
    except (GabareetoError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def ui_target(target: str | None) -> tuple[Path, str]:
    """What ``gabareeto ui`` serves: a folder (start at the list of golden sets) or the
    folder of one golden set (start at that set, creating it if it does not exist)."""
    if target is None or Path(target).expanduser().is_dir():
        folder = default_folder() if target is None else Path(target).expanduser()
        if not folder.is_dir():
            raise GabareetoError(f"the folder {folder} (from GABAREETO_DIR) does not exist")
        return folder, "/"
    path = resolve(target)
    open(path).close()  # create the file and schema before serving
    return path, f"/s/{quote(path.stem)}"


def _ui(target: str | None, port: int) -> int:
    try:
        import uvicorn

        from .web.app import create_app
    except ImportError:
        print(
            "error: the web interface needs the extra: pip install 'gabareeto[web]'",
            file=sys.stderr,
        )
        return 1
    path, start = ui_target(target)
    print(f"gabareeto {__version__}: http://127.0.0.1:{port}{start}  (Ctrl+C to stop)")
    uvicorn.run(create_app(path), host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
