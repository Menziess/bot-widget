"""Flags that must print and exit before the widget starts. No Qt."""


def help_requested(argv: list[str]) -> bool:
    """True when this invocation asked for usage."""
    return any(arg in ("-h", "--help") for arg in argv)


USAGE = """\
usage: botwidget [--dev] [--keep-login] [--version] [--help]
       botwidget doctor
       botwidget --instances
       botwidget --login-item on|off|status|restart
       botwidget task add|list|show ...
       botwidget bots|read|ask|reply|approve|decline|interrupt|reset ...

Starts the widget. --help and --version print and exit.
"""


def print_help() -> None:
    """Usage on stdout. The process exits 0 when the caller returns."""
    print(USAGE, end="")
