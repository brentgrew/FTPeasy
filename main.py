import ctypes
import sys

from PySide6.QtWidgets import QApplication

from ftpeasy.main_window import MainWindow
from ftpeasy.win_theme import load_app_icon


def main() -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FTPeasy.Desktop.1.0")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("FTPeasy")
    app.setStyle("Fusion")

    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = MainWindow()
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
