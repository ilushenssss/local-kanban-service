"""Bounded, static PNG stickers. Qt codecs are shared by preview and storage."""
from pathlib import Path
import sys
from PyQt5.QtCore import QBuffer, QByteArray, QCoreApplication, QIODevice, QSize, Qt
from PyQt5.QtGui import QImageReader

MAX_SOURCE = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000
MAX_PNG = 2 * 1024 * 1024
STICKER_SIDE = 512


def read_image(source, max_side, *, png_only=False):
    if sys.platform == 'win32':
        QCoreApplication.addLibraryPath(str(Path(__file__).parent / 'qt_plugins'))
    if len(source) > MAX_SOURCE:
        raise ValueError('Изображение превышает 10 МБ')
    if png_only and (len(source) > MAX_PNG or not source.startswith(b'\x89PNG\r\n\x1a\n')):
        raise ValueError('Повреждённый стикер')
    data = QByteArray(source)
    buffer = QBuffer(data)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    if bytes(reader.format()).lower() not in (b'png', b'jpeg', b'jpg', b'webp'):
        raise ValueError('Выберите изображение PNG, JPG или WebP')
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > MAX_PIXELS:
        raise ValueError('Изображение повреждено или превышает 25 миллионов пикселей')
    if max(size.width(), size.height()) > max_side:
        if png_only:
            raise ValueError('Стикер превышает допустимые размеры')
        scaled = size.scaled(max_side, max_side, Qt.KeepAspectRatio)
        reader.setScaledSize(scaled.expandedTo(QSize(1, 1)))
    image = reader.read()
    if image.isNull():
        raise ValueError('Не удалось прочитать изображение')
    if max(image.width(), image.height()) > max_side:
        image = image.scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return image


def prepare_sticker(source):
    image = read_image(source, STICKER_SIDE)
    output = QByteArray()
    dest = QBuffer(output)
    dest.open(QIODevice.WriteOnly)
    if not image.save(dest, 'PNG') or len(output) > MAX_PNG:
        raise ValueError('Не удалось подготовить стикер')
    return bytes(output), image.width(), image.height()
