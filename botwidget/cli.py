"""Flags that must print and exit before the widget starts. No Qt."""

import sys

from botwidget.remote import COMMANDS


def help_requested(argv: list[str]) -> bool:
    """True when this invocation asked for usage."""
    return any(arg in ("-h", "--help") for arg in argv)


USAGE = (
    "usage: botwidget [--dev] [--keep-login] [--version] [--help]\n"
    "       botwidget doctor\n"
    "       botwidget --instances\n"
    "       botwidget --login-item on|off|status|restart\n"
    "       botwidget telegram\n"
    "       botwidget task add|list|show ...\n"
    f"       botwidget {'|'.join(COMMANDS)} ...\n"
    "\n"
    "Starts the widget. --help and --version print and exit.\n"
)


def print_help() -> None:
    """Usage on stdout. The process exits 0 when the caller returns."""
    print(USAGE, end="")


def cli_exit(argv: list[str]):
    """Handle a remote command or reject an unknown word. None means the widget may start.

    A word that is not a remote command and not a flag used to fall through and start the widget.
    """
    if not argv:
        return None
    word = argv[0]
    if word == "task":
        from botwidget.task_cli import main as task_main
        return task_main(argv[1:])
    if word == "telegram":
        from botwidget.telegram import main as telegram_main
        return telegram_main(argv[1:])
    if word in COMMANDS:
        from botwidget.remote import main as remote_main
        remote_main(argv)
        return 0
    if not word.startswith("-") and word != "doctor":
        print(f"unknown command {word}", file=sys.stderr)
        print_help()
        return 2
    return None
