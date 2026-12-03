"""Al-Haitham launcher (also the PyInstaller entry point)."""
import multiprocessing
import os
import sys

if __name__ == "__main__":
    # A windowed executable has no console: give print/traceback somewhere harmless to write.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    # Render and conversion workers are spawned copies of this executable; this hands them over
    # to multiprocessing before any interface code is imported.
    multiprocessing.freeze_support()
    from al_haitham.app import main
    sys.exit(main(sys.argv))
