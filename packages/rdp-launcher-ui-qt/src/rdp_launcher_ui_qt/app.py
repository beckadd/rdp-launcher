"""Qt6 / QML UiFrontend plugin implementation for RDP Launcher."""

from __future__ import annotations

import sys

from rdp_launcher.protocols import AuthProvider, SessionHandler

from . import qml_path


class QtUiFrontend:
    """UiFrontend plugin backed by PySide6 + QML (Qt Quick Controls 2)."""

    def run(self, *, auth: AuthProvider, session: SessionHandler) -> int:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQml import QQmlApplicationEngine

        from .controller import LauncherController

        app = QGuiApplication(sys.argv)
        app.setApplicationName("RDP Launcher")
        app.setOrganizationDomain("io.github.beckadd")

        controller = LauncherController(auth=auth, session=session)
        app.aboutToQuit.connect(controller.disconnectSession)

        engine = QQmlApplicationEngine()
        engine.rootContext().setContextProperty("ctrl", controller)
        engine.load(QUrl.fromLocalFile(str(qml_path("Main.qml"))))
        if not engine.rootObjects():
            return 1
        return int(app.exec())
