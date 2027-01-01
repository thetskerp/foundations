"""Navigation must fit a small window even with wide Windows font metrics."""

import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from oif.ui.main_window import MainWindow


class WindowLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_long_navigation_at_large_font_does_not_enforce_a_wide_window(self):
        with tempfile.TemporaryDirectory() as directory:
            window = MainWindow(Path(directory) / "catalog.sqlite")
            try:
                window._open_screen("Исходные параметры")
                window.breadcrumb.setStyleSheet("font-size: 22px;")
                window.breadcrumb.setText("Расчёты → Мелкое заложение → Исходные параметры фундамента")
                window.show()
                self.app.processEvents()
                window.resize(1024, 768)
                self.app.processEvents()
                self.assertLessEqual(window.width(), 1024)
                self.assertLessEqual(window.height(), 768)
                self.assertTrue(window.breadcrumb.isVisible())
                self.assertGreater(window.breadcrumb.height(), window.breadcrumb.fontMetrics().height())
            finally:
                window.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
