"""Editor Vídeo Sindical: atualização automática pelo GitHub.

Ao abrir, o editor lê o versao.json publicado no repositório. Se houver versão nova, pergunta ao usuário e, com o sim,
baixa cada arquivo do programa, confere a impressão digital (SHA-256) e só então troca, guardando a versão anterior em
`versao-anterior/`. Os dados do sindicato e o "Meu estilo" ficam em outra pasta e nunca são tocados.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
REPO = "wagnerfss/fcg"  # usuário/repositório no GitHub
BASE = f"https://raw.githubusercontent.com/{REPO}/main/"
ARQUIVOS = ["janela.py", "editar.py", "identidade.py", "estilo_video.py", "atualizar.py", "AJUDA.html"]  # o que é atualizado
LOCAL = AQUI / "versao.json"
ANTERIOR = AQUI / "versao-anterior"


def numero(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def versao_local() -> dict:
    try:
        return json.loads(LOCAL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"versao": "0", "arquivos": {}}


def baixar(nome: str, limite: int = 5_000_000) -> bytes:
    with urllib.request.urlopen(BASE + nome, timeout=15) as r:  # só HTTPS, do repositório fixo acima
        return r.read(limite)


def ha_nova() -> dict | None:
    """O versao.json publicado, se for mais novo que o instalado. Sem internet ou na cópia de quem desenvolve: None."""
    if (AQUI / ".git").exists() or "OWNER/" in REPO:
        return None  # quem desenvolve publica, não recebe
    try:
        remota = json.loads(baixar("versao.json", 200_000))
    except Exception:
        return None  # sem internet: segue com a versão atual
    return remota if numero(remota["versao"]) > numero(versao_local()["versao"]) else None


def aplicar(remota: dict) -> None:
    """Baixa e confere tudo antes de trocar qualquer arquivo; se algo falhar, nada muda."""
    novos = {}
    for nome, sha in remota["arquivos"].items():
        if "/" in nome or "\\" in nome or nome.startswith("."):
            raise ValueError(f"nome de arquivo inesperado na atualização: {nome}")
        dados = baixar(nome)
        if hashlib.sha256(dados).hexdigest() != sha:
            raise ValueError(f"o arquivo {nome} chegou diferente do publicado; atualização cancelada")
        novos[nome] = dados
    shutil.rmtree(ANTERIOR, ignore_errors=True)
    ANTERIOR.mkdir()
    for nome in list(novos) + ["versao.json"]:
        if (AQUI / nome).exists():
            shutil.copy2(AQUI / nome, ANTERIOR / nome)
    try:
        for nome, dados in novos.items():
            (AQUI / nome).write_bytes(dados)
        LOCAL.write_text(json.dumps(remota, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        for f in ANTERIOR.iterdir():  # falhou no meio: volta a versão anterior
            shutil.copy2(f, AQUI / f.name)
        raise


def autoteste() -> None:
    import tempfile
    global AQUI, LOCAL, ANTERIOR, baixar
    assert numero("1.10") > numero("1.9") > numero("1") > numero("0")
    pasta = Path(tempfile.mkdtemp())
    AQUI, LOCAL, ANTERIOR = pasta, pasta / "versao.json", pasta / "versao-anterior"
    (pasta / "editar.py").write_text("velho", encoding="utf-8")
    LOCAL.write_text(json.dumps({"versao": "1.0", "arquivos": {}}), encoding="utf-8")
    publicado = {"editar.py": b"novo"}
    remota = {"versao": "1.1", "notas": "teste",
              "arquivos": {n: hashlib.sha256(d).hexdigest() for n, d in publicado.items()}}
    baixar = lambda nome, limite=0: publicado[nome]
    aplicar(remota)
    assert (pasta / "editar.py").read_text(encoding="utf-8") == "novo"
    assert (ANTERIOR / "editar.py").read_text(encoding="utf-8") == "velho" and versao_local()["versao"] == "1.1"
    publicado["editar.py"] = b"adulterado"  # impressão digital não bate: nada muda
    try:
        aplicar({**remota, "versao": "1.2"})
        raise AssertionError("aceitou arquivo adulterado")
    except ValueError:
        pass
    assert (pasta / "editar.py").read_text(encoding="utf-8") == "novo" and versao_local()["versao"] == "1.1"
    shutil.rmtree(pasta)
    print("autoteste atualizar ok")


if __name__ == "__main__":
    autoteste()
