"""Qt/asyncio launcher and isolated packaged smoke test."""

import argparse
import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

from PySide6.QtCore import QLockFile, QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QMessageBox
from qasync import QEventLoop

from . import __version__
from .window import Window


def main() -> int:
    parser = argparse.ArgumentParser(description="S16 Smart Trainer")
    parser.add_argument("--mock", action="store_true", help="launch with simulated devices")
    parser.add_argument("--smoke-test", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--ble-scan", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("S16 Smart Trainer")
    app.setApplicationVersion(__version__)
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setStyle("Fusion")
    if sys.platform == "win32":
        from bleak.backends.winrt.util import allow_sta
        # qasync runs the tasks on Qt's native Windows message loop.
        allow_sta()
    smoke = args.smoke_test
    if smoke:
        smoke = smoke.absolute()
    loc = QStandardPaths.StandardLocation
    data = smoke / "state" if smoke else Path(QStandardPaths.writableLocation(loc.AppLocalDataLocation))
    documents = smoke if smoke else Path(QStandardPaths.writableLocation(loc.DocumentsLocation))
    data.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(data / "trainer.log", maxBytes=1_500_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.info("启动 S16 Smart Trainer %s · %s", __version__, "模拟" if args.mock or smoke else "实机")
    lock = QLockFile(str(data / "app.lock"))
    if not lock.tryLock(0):
        if not smoke:
            QMessageBox.information(None, "S16 Smart Trainer", "训练器已在运行。")
        return 2

    examples = Path(__file__).resolve().parent.parent / "examples"
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)
    exit_code = 0

    async def boot():
        nonlocal exit_code
        try:
            await window.initialize()
            if smoke:
                from .smoke import exercise_window
                await exercise_window(window, smoke, real_scan=args.ble_scan)
        except Exception:
            logging.exception("启动检查失败")
            if smoke:
                exit_code = 1
            else:
                window.footer.setText("启动设备连接失败，详情见诊断日志。")
        finally:
            if smoke:
                window.close()

    try:
        with loop:
            window = Window(data, documents, examples, args.mock or smoke is not None)
            window.show()
            loop.create_task(boot())
            loop.run_forever()
    except Exception:
        logging.exception("运行失败")
        if not smoke:
            QMessageBox.critical(None, "S16 Smart Trainer", f"启动失败。日志位于\n{data}")
        return 1
    finally:
        lock.unlock()
        logging.shutdown()
    return exit_code
