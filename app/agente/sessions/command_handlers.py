import logging
from datetime import datetime
from pathlib import Path

from agente import config
from agente.colors import GREEN, RED, YELLOW, RESET
from agente.history import HistoryManager

logger = logging.getLogger(__name__)


def handle_exportar(history_manager: HistoryManager) -> None:
    turnos = history_manager.listar_turnos()
    if not turnos:
        print(f"{YELLOW}Histórico vazio.{RESET}")
        return

    candidatos = [
        Path(config.PROJECT_ROOT) / "exports",
        Path.home() / "metis_exports",
    ]
    export_dir = None
    for d in candidatos:
        try:
            d.mkdir(parents=True, exist_ok=True)
            export_dir = d
            break
        except OSError as _e:
            logger.debug("Exceção silenciosa tratada: %s", _e, exc_info=True)
    if export_dir is None:
        print(f"{RED}Erro ao exportar: nenhum diretório gravável ({', '.join(str(c) for c in candidatos)}).{RESET}")
        return
    if export_dir != candidatos[0]:
        print(f"{YELLOW}Diretório padrão indisponível; exportando em {export_dir}.{RESET}")

    nome = export_dir / f"conversa_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    try:
        with open(nome, "w", encoding="utf-8") as f:
            f.write(f"# Conversa — {datetime.now().strftime('%d/%m/%Y %H:%M')}\n")
            for t in turnos:
                f.write(f"## 🧑 Você\n{t['user']}\n")
                f.write(f"## 🤖 Assistente\n{t['assistant']}\n\n---\n\n")
        print(f"{GREEN}Conversa exportada: {nome}{RESET}")
    except Exception as e:
        print(f"{RED}Erro ao exportar: {e}{RESET}")
