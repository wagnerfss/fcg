"""Monta o instalador do Editor Vídeo Sindical: dist/EditorVideoSindical-instalador.zip.

O pacote leva o programa, o uv (que instala o Python sozinho) e o reconhecimento de fala (1,6 GB), para ninguém
precisar baixar o modelo. O Python e as bibliotecas ainda são baixados uma vez, na instalação (precisa de internet).
Uso:  uv run criar_instalador.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import atualizar

AQUI = Path(__file__).resolve().parent
DIST = AQUI / "dist"
PACOTE = DIST / "EditorVideoSindical"
ARQUIVOS = atualizar.ARQUIVOS + ["versao.json"]  # versao.json: o editor sabe qual versão tem
UV = Path.home() / ".local" / "bin"
MODELO = Path.home() / ".cache" / "huggingface" / "hub" / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"
ARQUIVOS_MODELO = ["config.json", "model.bin", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"]

INSTALAR_CMD = r"""@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
echo.
pause
"""

INSTALAR_PS1 = r"""param([string]$Destino = (Join-Path $env:USERPROFILE 'EditorVideoSindical'), [switch]$SemAtalho)
$ErrorActionPreference = 'Stop'
try {
    $app = Join-Path $PSScriptRoot 'app'
    if (-not (Test-Path (Join-Path $app 'janela.py'))) {
        throw 'Não achei os arquivos do programa. Extraia o ZIP inteiro para uma pasta antes de rodar o Instalar.'
    }
    Write-Host ''
    Write-Host 'Editor Vídeo Sindical: instalação' -ForegroundColor Cyan
    Write-Host "Pasta: $Destino"
    Write-Host ''
    Write-Host '1/3 Copiando os arquivos (inclui o reconhecimento de fala, 1,6 GB)...'
    New-Item -ItemType Directory -Force $Destino | Out-Null
    Copy-Item -Path (Join-Path $app '*') -Destination $Destino -Recurse -Force
    Write-Host '2/3 Baixando o Python e as bibliotecas. Só desta vez; precisa de internet e pode levar uns 10 minutos...'
    & (Join-Path $Destino 'uv.exe') run --quiet --python 3.13 (Join-Path $Destino 'janela.py') --preparar
    if ($LASTEXITCODE -ne 0) { throw 'A preparação falhou. Confira a internet e rode o Instalar de novo.' }
    if (-not $SemAtalho) {
        Write-Host '3/3 Criando os atalhos (área de trabalho e menu Iniciar)...'
        $shell = New-Object -ComObject WScript.Shell
        foreach ($pasta in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
            $atalho = $shell.CreateShortcut((Join-Path $pasta 'Editor Vídeo Sindical.lnk'))
            $atalho.TargetPath = Join-Path $Destino 'uvw.exe'
            $atalho.Arguments = 'run --python 3.13 --gui-script janela.py'
            $atalho.WorkingDirectory = $Destino
            $atalho.Description = 'Editor de Reels do sindicato'
            $atalho.Save()
        }
    }
    Write-Host ''
    Write-Host 'Pronto! Abra pelo atalho "Editor Vídeo Sindical" na área de trabalho.' -ForegroundColor Green
    Write-Host 'Dúvidas: dentro do editor, aperte F1.'
} catch {
    Write-Host ''
    Write-Host ('Não consegui instalar: ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
"""

LEIA_PRIMEIRO = """EDITOR VÍDEO SINDICAL - COMO INSTALAR

Precisa de: Windows 10 ou 11 (64 bits), uns 5 GB livres e internet só durante a instalação.

1. Clique com o botão direito no arquivo ZIP e escolha "Extrair tudo...".
   (Não rode de dentro do ZIP sem extrair.)
2. Abra a pasta extraída e dê dois cliques em "Instalar.cmd".
   Se aparecer "O Windows protegeu o computador", clique em "Mais informações" e depois em
   "Executar assim mesmo". O aviso aparece porque o instalador não é de uma loja de aplicativos.
3. Espere a janela preta terminar (uns 10 minutos na primeira vez) e aperte uma tecla para fechar.
4. Abra pelo atalho "Editor Vídeo Sindical" na área de trabalho.

O programa fica em: sua pasta de usuário\\EditorVideoSindical
Depois de instalado, a pasta extraída e o ZIP podem ser apagados.
Dúvidas: dentro do editor, aperte F1.
Tudo roda no computador: sem conta, sem assinatura, sem IA paga.
"""

LICENCAS = """LICENÇAS DOS COMPONENTES

Editor Vídeo Sindical: programa próprio.
Reconhecimento de fala (pasta modelo-voz): Whisper large-v3 turbo, da OpenAI, convertido pela Mobius Labs
  (mobiuslabsgmbh/faster-whisper-large-v3-turbo). Licença MIT.
uv / uvw (instalam o Python e as bibliotecas): Astral Software. Licença MIT ou Apache 2.0.
Fontes Anton e Montserrat (pasta fontes): SIL Open Font License, textos na própria pasta.
Bibliotecas baixadas na instalação (faster-whisper, numpy, rapidocr, onnxruntime, pypdfium2, static-ffmpeg) e o
  ffmpeg: cada uma com a sua licença livre, baixadas dos repositórios oficiais.
"""


def modelo_local() -> Path:
    fotos = sorted((MODELO / "snapshots").glob("*"))
    if not fotos or not all((fotos[-1] / a).exists() for a in ARQUIVOS_MODELO):
        sys.exit("Não achei o reconhecimento de fala neste computador. Use o editor uma vez para baixá-lo.")
    return fotos[-1]


def montar() -> Path:
    if not (AQUI / "versao.json").exists():
        sys.exit("Publique uma versão antes (uv run publicar_atualizacao.py \"notas\"): o instalador leva o versao.json.")
    shutil.rmtree(PACOTE, ignore_errors=True)
    app = PACOTE / "app"
    (app / "modelo-voz").mkdir(parents=True)
    for nome in ARQUIVOS:
        shutil.copy2(AQUI / nome, app / nome)
    shutil.copytree(AQUI / "fontes", app / "fontes")
    for exe in ("uv.exe", "uvw.exe"):
        shutil.copy2(UV / exe, app / exe)
    origem = modelo_local()
    for nome in ARQUIVOS_MODELO:
        shutil.copyfile(origem / nome, app / "modelo-voz" / nome)  # copyfile segue links do cache
    (PACOTE / "Instalar.cmd").write_text(INSTALAR_CMD, encoding="ascii", newline="\r\n")
    (PACOTE / "instalar.ps1").write_text(INSTALAR_PS1, encoding="utf-8-sig", newline="\r\n")  # PowerShell 5 precisa do BOM
    (PACOTE / "LEIA-PRIMEIRO.txt").write_text(LEIA_PRIMEIRO, encoding="utf-8-sig", newline="\r\n")
    (app / "LICENCAS.txt").write_text(LICENCAS, encoding="utf-8-sig", newline="\r\n")
    zipado = DIST / "EditorVideoSindical-instalador.zip"
    zipado.unlink(missing_ok=True)
    subprocess.run(["tar", "-a", "-c", "-f", str(zipado), "-C", str(DIST), PACOTE.name], check=True)
    return zipado


def autoteste() -> None:
    assert "--preparar" in INSTALAR_PS1 and "gui-script janela.py" in INSTALAR_PS1
    assert all(n in ARQUIVOS_MODELO for n in ("model.bin", "tokenizer.json"))
    assert set(atualizar.ARQUIVOS) <= {p.name for p in AQUI.iterdir()}, "falta arquivo do programa"
    print("autoteste instalador ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--teste"]:
        autoteste()
    else:
        z = montar()
        print(f"pronto: {z} ({z.stat().st_size / 1e9:.2f} GB)")
