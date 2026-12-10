"""Entry point of the packaged isomill.exe (PyInstaller needs a script, not -m).

The exe keeps its console window: it shows the GUI address and the log, and
closing it stops Isomill. If Isomill stops with an error, the window waits for
Enter so the message can be read instead of vanishing."""
import sys
import traceback

from isomill.__main__ import main

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        if e.code not in (None, 0):
            input("\nIsomill stopped. Press Enter to close this window.")
        raise
    except BaseException:
        traceback.print_exc()
        input("\nIsomill stopped with an error. Press Enter to close this window.")
        sys.exit(1)
