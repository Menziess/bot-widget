"""python -m botwidget starts the widget."""

import sys

if "--instances" in sys.argv[1:]:
    from botwidget.instance import instances_main

    sys.exit(instances_main())

# Task commands write tasks.json and must run with no Qt (a test blocks PySide6).
if sys.argv[1:2] == ["task"]:
    from botwidget.task_cli import main as task_main

    sys.exit(task_main(sys.argv[2:]))

from botwidget.qt_ui.app import main

main()
