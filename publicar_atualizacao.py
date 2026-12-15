"""Publica uma versão nova do editor no GitHub; quem já instalou recebe o aviso ao abrir.

Uso:  uv run publicar_atualizacao.py "o que mudou, em uma frase"
Sobe o número da versão, grava a impressão digital (SHA-256) de cada arquivo em versao.json e envia ao GitHub.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import atualizar


def proxima(v: str) -> str:
    partes = list(atualizar.numero(v)) + [0]
    return f"{partes[0]}.{partes[1] + 1}" if v != "0" else "1.0"


def gerar(notas: str) -> dict:
    v = proxima(atualizar.versao_local()["versao"])
    arquivos = {n: hashlib.sha256((atualizar.AQUI / n).read_bytes()).hexdigest() for n in atualizar.ARQUIVOS}
    dados = {"versao": v, "notas": notas, "arquivos": arquivos}
    atualizar.LOCAL.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    return dados


def git(*args: str) -> None:
    subprocess.run(["git", *args], cwd=atualizar.AQUI, check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--teste"]:
        assert proxima("0") == "1.0" and proxima("1.0") == "1.1" and proxima("1.9") == "1.10"
        print("autoteste publicar ok")
        sys.exit()
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        sys.exit('Diga o que mudou: uv run publicar_atualizacao.py "legenda mais baixa"')
    if "OWNER/" in atualizar.REPO:
        sys.exit("Defina REPO em atualizar.py (usuário/repositório no GitHub) antes de publicar.")
    d = gerar(sys.argv[1].strip())
    git("add", "-A")
    git("commit", "-m", f"Versão {d['versao']}: {d['notas']}")
    git("push", "origin", "main")
    print(f"publicada a versão {d['versao']}")
