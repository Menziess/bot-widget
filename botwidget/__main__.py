"""python -m botwidget starts the widget."""

import sys

if "--instances" in sys.argv[1:]:
    from botwidget.instance import instances_main

    sys.exit(instances_main())

# Task commands write tasks.json and must run with no Qt (a test blocks PySide6).
if sys.argv[1:2] == ["task"]:
    from botwidget.task_cli import main as task_main

    sys.exit(task_main(sys.argv[2:]))

# The Telegram channel polls the Bot API and must run with no Qt either.
if sys.argv[1:2] == ["telegram"]:
    from botwidget.telegram import main as telegram_main

    sys.exit(telegram_main(sys.argv[2:]))

# Before Qt: --help used to fall through and open a widget.
from botwidget.cli import help_requested, print_help

if help_requested(sys.argv[1:]):
    print_help()
    sys.exit(0)

from botwidget.qt_ui.app import main

main()
