"""Khởi chạy: python main.py (Python 3.10–3.12)."""

import sys
from PyQt6.QtWidgets import QApplication
from gui import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Coffee Sorter AI")
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
