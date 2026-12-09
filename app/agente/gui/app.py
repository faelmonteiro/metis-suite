"""Ponto de entrada da GUI PyQt6 do Metis.

Instancia unica via QLocalSocket, icone e loop de eventos. Vive separado de
`main_window.py` para que a janela possa ser importada sem arrastar o
`sys.excepthook` global nem a criacao do QApplication.
"""

from PyQt6.QtWidgets import QApplication

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon

import sys

from agente import config
from agente.gui.main_window import MetisMainWindow
from agente.utils import logger

def main():
    def global_excepthook(exc_type, exc_value, exc_traceback):
        import traceback
        err_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        logger.error(f"Exceção não tratada capturada pelo Metis: {err_msg}")
        print(f"\n[AVISO METIS] Exceção capturada: {err_msg}", file=sys.stderr)

    sys.excepthook = global_excepthook

    app = QApplication(sys.argv)
    app.setApplicationName("Metis Oracle System")
    app.setDesktopFileName("metis")

    # Verificação de instância única via QLocalSocket (impede janelas duplicadas ao teclar Super + R)
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket

    socket_name = "metis_oracle_single_instance"
    # `gui.py --voz` (Super+Shift+V): so a janelinha de voz rapida.
    voz_rapida = "--voz" in sys.argv[1:]
    socket = QLocalSocket()
    socket.connectToServer(socket_name)
    if socket.waitForConnected(200):
        # Outra instância do Metis já está em execução: envia sinal para alternar/focar e encerra a nova
        socket.write(b"voz\n" if voz_rapida else b"toggle\n")
        socket.waitForBytesWritten(500)
        socket.disconnectFromServer()
        sys.exit(0)

    config.ligar_log_em_arquivo()   # só a instância que fica aberta grava o log

    # Limpa eventual socket órfão de execução anterior
    QLocalServer.removeServer(socket_name)
    server = QLocalServer()
    if not server.listen(socket_name):
        logger.warning(f"Não foi possível registrar QLocalServer no socket {socket_name}")

    icon_path = config.PROJECT_ROOT / "assets" / "icons" / "icon_128x128.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    window = MetisMainWindow()

    def on_new_connection():
        client = server.nextPendingConnection()
        if client:
            def handle_read():
                recado = ""
                try:
                    recado = bytes(client.readAll()).decode("utf-8").strip()
                except Exception:
                    pass
                client.disconnectFromServer()
                if recado == "voz":
                    window.quick_voice()
                else:
                    window.toggle_or_focus()

            client.readyRead.connect(handle_read)

    server.newConnection.connect(on_new_connection)
    app.aboutToQuit.connect(lambda: QLocalServer.removeServer(socket_name))

    if voz_rapida:
        # A janela principal fica oculta; o app segue rodando depois que a
        # janelinha some, para a proxima chamada abrir na hora.
        QTimer.singleShot(0, window.quick_voice)
    else:
        window.show()
    sys.exit(app.exec())
if __name__ == "__main__":
    main()
