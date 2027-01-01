"""Qt raster export for the same vector diagram displayed by the interface."""

from PySide6.QtCore import QByteArray, QRectF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def stress_diagram_image(svg: str, width: int = 2800) -> QImage:
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    if not renderer.isValid():
        raise ValueError("Не удалось прочитать векторную эпюру")
    size = renderer.defaultSize()
    height = round(width*size.height()/size.width())
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill("white")
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, width, height))
    finally:
        painter.end()
    return image
