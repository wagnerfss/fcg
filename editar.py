# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["faster-whisper>=1.1", "numpy>=1.26", "static-ffmpeg>=2.7"]
# ///
"""Editor Vídeo Sindical: editor básico de vídeo falado em pé (Reels): tira as pausas, põe legenda e destaques grandes.

    uv run editar.py VIDEO [--destaque "dia *25*"] [--troca "chamar todo=chamar todo mundo"]
                           [--prompt "Fetraf, Contraf"] [--segura 1.5] [--saida final.mp4]
    uv run editar.py VIDEO --so-texto     # só mostra a fala com os tempos (para escolher os destaques)
    uv run editar.py --teste              # autoteste

Destaque: trecho da fala escrito grande, palavra por palavra na hora em que é dita. *palavra* sai na cor.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import wave
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

AQUI = Path(__file__).resolve().parent
TRABALHO = AQUI / "trabalho"
SR = 16000
JANELA = 0.01      # 10 ms por medida de volume
PAUSA_MIN = 0.25   # silêncio a partir disto vira corte
FOLGA = 0.06       # silêncio mantido de cada lado da emenda (emenda fica com ~0,12 s)
W, H = 1080, 1920
# área útil do Reels: em cima, embaixo e à direita o Instagram põe nome, texto do post e botões por cima do vídeo
SEGURA_TOPO, SEGURA_BAIXO, SEGURA_DIR, SEGURA_ESQ = 250, 420, 140, 60
CANTOS = {"Em cima, à direita": "sup-dir", "Em cima, à esquerda": "sup-esq",
          "Embaixo, à direita": "inf-dir", "Embaixo, à esquerda": "inf-esq"}
LIMITE_S = 90      # Reels do sindicato nunca passam disso
PERFIL_ARQ = Path.home() / ".editor-video-sindical" / "perfil.json"
PERFIL_PADRAO = {"cor1": "#ff7a1a", "cor2": "#ffd400", "logo": "", "chamada": "", "rede": "", "letra": 10, "logo_pos": "sup-dir", "som": True}
# cor1 = cor principal do sindicato, cor2 = cor de apoio. O estilo decide onde cada uma entra.
ESTILOS = {
    "Convocação": {"fonte": "Anton", "leg_tam": 74, "leg_caixa": False, "leg_maiusc": True, "dest_tam": 150, "dest_caixa": True},
    "Campanha": {"fonte": "Anton", "leg_tam": 74, "leg_caixa": False, "leg_maiusc": False, "dest_tam": 150, "dest_caixa": False},
    "Informativo": {"fonte": "Montserrat", "leg_tam": 54, "leg_caixa": True, "leg_maiusc": False, "dest_tam": 110, "dest_caixa": False, "som": "clique"},
}
ZOOM_CORTE, ZOOM_DESTAQUE = 1.08, 1.16  # leve a cada corte (disfarça o pulo); mais perto no destaque
ESTILO_PADRAO = {"leg_y": 390, "palavras": 3, "dest_y": 1230, "zoom": ZOOM_CORTE, "som": "woosh"}  # o que os estilos prontos não dizem
ESTILOS_ARQ = PERFIL_ARQ.parent / "estilos.json"  # "Meu estilo", copiado de um vídeo de exemplo (estilo_video.py)
try:
    ESTILOS.update(json.loads(ESTILOS_ARQ.read_text(encoding="utf-8")))
except (OSError, ValueError):
    pass
ESTILOS = {k: {**ESTILO_PADRAO, **v} for k, v in ESTILOS.items()}  # vale também para estilo salvo por versão antiga
MODELO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
MODELO_LOCAL = AQUI / "modelo-voz"  # vem dentro do instalador: assim ninguém precisa baixar 1,6 GB
SEM_JANELA = {"creationflags": 0x08000000} if os.name == "nt" else {}  # sem janela preta piscando no Windows
_FFMPEG: str | None = None


def ffmpeg() -> str:
    """O ffmpeg do sistema; sem ele, baixa uma cópia pronta (static-ffmpeg) na primeira vez."""
    global _FFMPEG
    if _FFMPEG is None:
        _FFMPEG = shutil.which("ffmpeg")
        if _FFMPEG is None:
            from static_ffmpeg import run
            _FFMPEG = run.get_or_fetch_platform_executables_else_raise()[0]
    return _FFMPEG


# ------------------------------------------------------------------ áudio e corte

def ler_audio(video: Path) -> np.ndarray:
    r = subprocess.run([ffmpeg(), "-v", "error", "-i", str(video), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True, **SEM_JANELA)
    if r.returncode or not r.stdout:
        sys.exit("Não consegui ouvir este vídeo. O arquivo pode estar danificado ou num formato diferente. "
                 "Tente outro arquivo ou grave de novo.")
    return np.frombuffer(r.stdout, np.float32)


def volume_db(audio: np.ndarray) -> np.ndarray:
    n = int(SR * JANELA)
    a = audio[: len(audio) // n * n].reshape(-1, n)
    return 20 * np.log10(np.sqrt((a ** 2).mean(1)) + 1e-9)


def limiar_auto(db: np.ndarray) -> float:
    # shortcut: limiar fixo 18 dB abaixo da fala; fim de consoante fraca pode ser mordido, use --limiar se acontecer
    return max(np.percentile(db, 10) + 10, np.percentile(db, 90) - 18)


def corridas(mascara: np.ndarray) -> list[list[float]]:
    """[início, fim] em segundos de cada sequência de True."""
    b = np.flatnonzero(np.diff(np.concatenate([[False], mascara, [False]]).astype(int)))
    return [[x * JANELA, y * JANELA] for x, y in zip(b[::2], b[1::2])]


def trechos_de_fala(db: np.ndarray, limiar: float) -> list[tuple[float, float]]:
    """(início, fim) em segundos da fala, partindo em toda pausa >= PAUSA_MIN, com FOLGA de cada lado."""
    juntas: list[list[float]] = []
    for c in corridas(db > limiar):
        if juntas and c[0] - juntas[-1][1] < PAUSA_MIN:
            juntas[-1][1] = c[1]
        else:
            juntas.append(c)
    dur = len(db) * JANELA
    return [(max(0.0, a - FOLGA), min(dur, b + FOLGA)) for a, b in juntas if b - a >= 0.08]  # < 80 ms é estalo


def silencios(db: np.ndarray, limiar: float, ate: float) -> list[tuple[float, float]]:
    """Pausas >= PAUSA_MIN que sobraram, só até o segundo `ate`."""
    return [(x, y) for x, y in corridas(db[: int(ate / JANELA)] <= limiar) if y - x >= PAUSA_MIN]


def para_corte(t: float, trechos: list[tuple[float, float]]) -> float:
    """Tempo do vídeo original -> tempo no vídeo cortado (dentro de uma pausa: vai para o próximo trecho)."""
    antes = 0.0
    for a, b in trechos:
        if t < b:
            return antes + max(0.0, t - a)
        antes += b - a
    return antes


# ------------------------------------------------------------------ fala

def sem_acento(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in s if unicodedata.category(c) != "Mn"))


_MODELO = None


def modelo_voz():
    """Carrega o modelo de voz uma vez só (1,6 GB): a janela edita vários vídeos na mesma sessão."""
    global _MODELO
    if _MODELO is None:
        from faster_whisper import WhisperModel
        if MODELO_LOCAL.is_dir():
            _MODELO = WhisperModel(str(MODELO_LOCAL), device="cpu", compute_type="int8")
            return _MODELO
        try:
            _MODELO = WhisperModel(MODELO, device="cpu", compute_type="int8", local_files_only=True)
        except Exception:
            print("Baixando o reconhecimento de fala (1,6 GB, uma vez só)...", flush=True)
            _MODELO = WhisperModel(MODELO, device="cpu", compute_type="int8")
    return _MODELO


def transcrever(video: Path, audio: np.ndarray | None, prompt: str, refazer: bool) -> list[dict]:
    cache = TRABALHO / f"{video.stem}.palavras.json"
    if cache.exists() and not refazer:
        dados = json.loads(cache.read_text(encoding="utf-8"))
        if dados.get("prompt") == prompt and dados.get("tamanho") == video.stat().st_size:
            return dados["palavras"]
    audio = ler_audio(video) if audio is None else audio  # só lê o áudio se não houver cache
    segs, _ = modelo_voz().transcribe(audio, language="pt", word_timestamps=True, initial_prompt=prompt or None)
    palavras = [{"t": round(w.start, 3), "f": round(w.end, 3), "txt": w.word.strip()}
                for s in segs for w in s.words if w.word.strip()]
    TRABALHO.mkdir(exist_ok=True)
    cache.write_text(json.dumps({"prompt": prompt, "tamanho": video.stat().st_size, "palavras": palavras},
                                ensure_ascii=False), encoding="utf-8")
    return palavras


def parecida(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def achar(palavras: list[dict], frase: str, desde: int = 0, tolerante: bool = False) -> int:
    """Índice da primeira palavra de `frase` na fala, a partir de `desde`; -1 se não achar.
    Tolerante: palavras de 4+ letras podem diferir um pouco (agências/agência), as curtas não."""
    alvo = [sem_acento(p) for p in frase.split() if sem_acento(p)]
    chaves = [sem_acento(p["txt"]) for p in palavras]
    igual = lambda a, b: a == b or (tolerante and min(len(a), len(b)) >= 4 and parecida(a, b) >= 0.8)
    for i in range(desde, len(chaves) - len(alvo) + 1):
        if all(igual(a, b) for a, b in zip(alvo, chaves[i:i + len(alvo)])):
            return i
    return -1


def mais_parecido(palavras: list[dict], frase: str) -> str:
    """O trecho da fala, do mesmo tamanho, que mais lembra `frase` (para o aviso)."""
    alvo = sem_acento(frase)
    n = len(frase.split())
    trechos = [" ".join(p["txt"] for p in palavras[i:i + n]) for i in range(max(len(palavras) - n + 1, 1))]
    return max(trechos, key=lambda t: parecida(alvo, sem_acento(t)), default="")


def aplicar_trocas(palavras: list[dict], trocas: list[str]) -> list[dict]:
    """'de=para': a sequência inteira vira uma palavra só, com o tempo das originais."""
    for troca in trocas:
        de, _, para = troca.partition("=")
        n, i = len(de.split()), achar(palavras, de)
        while i >= 0:
            palavras[i:i + n] = [{"t": palavras[i]["t"], "f": palavras[i + n - 1]["f"], "txt": para.strip()}]
            i = achar(palavras, de, i + 1)
    return palavras


# ------------------------------------------------------------------ identidade

def carregar_perfil() -> dict:
    try:
        salvo = json.loads(PERFIL_ARQ.read_text(encoding="utf-8"))
        salvo.pop("estilo", None)  # versões antigas guardavam o estilo; agora ele é de cada vídeo
        return {**PERFIL_PADRAO, **salvo}
    except (OSError, ValueError):
        return dict(PERFIL_PADRAO)


def salvar_perfil(perfil: dict) -> None:
    PERFIL_ARQ.parent.mkdir(parents=True, exist_ok=True)
    PERFIL_ARQ.write_text(json.dumps(perfil, ensure_ascii=False, indent=2), encoding="utf-8")


# ------------------------------------------------------------------ roteiro (skill roteiro-video-sindical)

ESTILO_DO_EIXO = (("transi", "Convocação"), ("comunidade", "Convocação"), ("dores", "Campanha"),
                  ("dados", "Informativo"), ("guia", "Informativo"))


def ler_roteiro(texto: str) -> dict:
    """Tira do roteiro, como a skill entrega, o que a edição precisa: estilo, destaques e a fala (ajuda a transcrição)."""
    linhas = texto.splitlines()
    cab = lambda chave: next((l for l in linhas if chave in sem_acento(l.split(":")[0])), "")
    eixo = sem_acento(cab("eixo"))
    estilo = next((e for chave, e in ESTILO_DO_EIXO if chave in eixo), "")
    falas, telas = [], []
    for l in linhas:  # linhas da tabela de cenas: markdown com | ou colada do chat com tabulação
        c = [x.strip() for x in (l.strip().strip("|").split("|") if "|" in l else l.split("\t"))]
        if len(c) >= 4 and re.search(r"\d", c[1]) and not set(c[1]) <= set("-: "):
            falas.append(re.sub(r"\[[^\]]*\]|\bSFX\b[^.]*\.?", " ", c[2]))
            telas += re.findall(r'["“]([^"”]+)["”]', c[3])
    fala = " ".join(" ".join(falas).replace('"', " ").replace("“", " ").replace("”", " ").split())
    ditas = [{"txt": w} for w in fala.split()]
    destaques = []
    for t in telas:  # só texto de tela que a pessoa vai falar, curto
        t = " ".join(t.split()).strip(".!?,")
        if 1 <= len(t.split()) <= 5 and achar(ditas, t, tolerante=True) >= 0:
            ws = t.split()
            k = next((i for i, w in enumerate(ws) if re.search(r"\d", w)), len(ws) - 1)
            ws[k] = f"*{ws[k]}*"
            if " ".join(ws) not in destaques:
                destaques.append(" ".join(ws))
    return {"estilo": estilo, "destaques": destaques[:3], "prompt": fala[:700]}


# ------------------------------------------------------------------ legenda (ASS)

def tempo_ass(s: float) -> str:
    cs = int(round(max(s, 0) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def rgb(hexa: str) -> tuple[int, int, int]:
    h = hexa.lstrip("#")
    h = "".join(c * 2 for c in h) if len(h) == 3 else h  # aceita #fff
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def cor_ass(hexa: str) -> str:
    r, g, b = rgb(hexa)
    return f"&H00{b:02X}{g:02X}{r:02X}&"


def montar_ass(palavras: list[dict], destaques: list[str], total: float, segura: float, estilo: str = "Campanha",
               perfil: dict | None = None, log=print, janelas: list | None = None) -> str:
    e = dict(ESTILOS[estilo])
    e["leg_y"] = max(e["leg_y"], SEGURA_BAIXO)  # estilo copiado pode vir baixo demais: sobe para fora dos botões
    e["dest_y"] = max(SEGURA_TOPO + e["dest_tam"], min(e["dest_y"], H - SEGURA_BAIXO - 2 * e["leg_tam"] - e["dest_tam"] // 2))
    perfil = {**PERFIL_PADRAO, **(perfil or {})}
    cor_marca = perfil["cor2"] if e["dest_caixa"] else perfil["cor1"]  # na caixa (cor1) a marca vai na cor2
    tem_final = bool(perfil["chamada"] or perfil["rede"])
    pinta = lambda w: r"{\c" + cor_ass(cor_marca) + "}" + w + r"{\c&H00FFFFFF&}"  # palavra na cor de marca
    eventos, usadas, desde = [], set(), 0
    achados = []
    for d in destaques:
        i = achar(palavras, d.replace("*", ""), desde, tolerante=True)
        if i < 0:
            log(f"Atenção: o destaque \"{d}\" ficou de fora, porque não achei essas palavras na fala. "
                f"O mais parecido que ouvi: \"{mais_parecido(palavras, d.replace('*', ''))}\". "
                "Copie do jeito que foi dito (botão Ver o que foi dito).")
            continue
        achados.append((i, d))
        desde = i + len(d.split())
    for k, (i, d) in enumerate(achados):
        partes = d.split()
        idx = list(range(i, i + len(partes)))
        usadas.update(idx)
        fim_fala = palavras[idx[-1]]["f"]
        prox = palavras[achados[k + 1][0]]["t"] - 0.05 if k + 1 < len(achados) else None
        if prox is not None:
            fim = min(prox, fim_fala + 1.5)
        else:
            fim = (total if tem_final else total + segura) if total - fim_fala < 2.5 else fim_fala + 1.5
        if idx[-1] + 1 < len(palavras) and (k + 1 >= len(achados) or achados[k + 1][0] > idx[-1] + 1):
            # a fala seguinte vira legenda: o destaque sai quando ela começa, para não ficar junto da legenda
            fim = min(fim, max(palavras[idx[-1] + 1]["t"], fim_fala + 0.3))
        if len(partes) > 5:
            log(f"Dica: o destaque \"{d}\" é longo ({len(partes)} palavras); fica mais forte com até 4.")
        if janelas is not None:
            janelas.append((max(palavras[idx[0]]["t"] - 0.05, 0), min(fim, total)))
        texto = " ".join(partes).upper()
        tam = max(int(e["dest_tam"] * 0.55), min(e["dest_tam"], 1500 // max(len(texto), 1)))
        for j in range(len(partes)):
            vistas = []
            for n, p in enumerate(partes):
                limpo = p.replace("*", "").upper()
                if p.startswith("*"):
                    limpo = pinta(limpo)
                vistas.append(limpo if n <= j else r"{\alpha&HFF&}" + limpo + r"{\alpha&H00&}")
            ini = max(palavras[idx[j]]["t"] - 0.05, 0)
            ate = palavras[idx[j + 1]]["t"] - 0.05 if j + 1 < len(partes) else fim
            pop = r"\fscx70\fscy70\t(0,120,\fscx100\fscy100)" if j == 0 else ""
            eventos.append(f"Dialogue: 1,{tempo_ass(ini)},{tempo_ass(ate)},Destaque,,0,0,0,,"
                           f"{{\\an5\\pos(540,{e['dest_y']})\\fs{tam}{pop}}}" + " ".join(vistas))
    # legenda: até 3 palavras, quebra na pontuação ou em pausa; palavras do destaque ficam de fora
    grupo: list[dict] = []
    grupos = []
    for n, p in enumerate(palavras):
        if n in usadas or (grupo and (len(grupo) == e["palavras"] or p["t"] - grupo[-1]["f"] > 0.6)):
            grupos.append(grupo)
            grupo = []
        if n in usadas:
            continue
        grupo.append(p)
        if p["txt"][-1] in ",.!?":
            grupos.append(grupo)
            grupo = []
    grupos = [g for g in grupos + [grupo] if g]
    for k, g in enumerate(grupos):
        fim = g[-1]["f"] + 0.4
        if k + 1 < len(grupos):
            fim = min(fim, grupos[k + 1][0]["t"])
        ws = [p["txt"] for p in g]
        ws[-1] = ws[-1].rstrip(",.")
        ws = [w.upper() for w in ws] if e["leg_maiusc"] else ws
        for j, p in enumerate(g):  # uma linha por palavra: a que está sendo dita acende na cor
            ini = g[0]["t"] if j == 0 else p["t"]
            ate = g[j + 1]["t"] if j + 1 < len(g) else fim
            linha = " ".join(pinta(w) if n == j else w for n, w in enumerate(ws))
            eventos.append(f"Dialogue: 0,{tempo_ass(ini)},{tempo_ass(ate)},Legenda,,0,0,0,,{linha}")
    if tem_final:  # cartão final no quadro parado: fundo escuro, chamada e @ (o logo grande entra no render)
        ini, fim = tempo_ass(total), tempo_ass(total + segura)
        eventos.append(f"Dialogue: 2,{ini},{fim},Legenda,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&H000000&\\1a&H50&\\p1}}"
                       f"m 0 0 l {W} 0 {W} {H} 0 {H}")
        if perfil["chamada"]:
            ch = perfil["chamada"].upper()
            eventos.append(f"Dialogue: 3,{ini},{fim},Destaque,,0,0,0,,{{\\an5\\pos(540,1180)"
                           f"\\fs{max(70, min(e['dest_tam'], 1400 // max(len(ch), 1)))}"
                           f"\\fscx70\\fscy70\\t(0,150,\\fscx100\\fscy100)}}{ch}")
        if perfil["rede"]:
            eventos.append(f"Dialogue: 3,{ini},{fim},Legenda,,0,0,0,,{{\\an5\\pos(540,1360)}}{perfil['rede']}")
    branco, preto, sombra = "&H00FFFFFF", "&H00000000", "&H80000000"
    leg_borda = (3, "&H60000000", 14) if e["leg_caixa"] else (1, preto, 5)
    dest_borda = (3, cor_ass(perfil["cor1"]).rstrip("&"), 18) if e["dest_caixa"] else (1, preto, 10)
    negrito = -1 if e["fonte"] == "Montserrat" else 0
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Legenda,{e["fonte"]},{e["leg_tam"]},{branco},{branco},{leg_borda[1]},{sombra},{negrito},0,0,0,100,100,1,0,{leg_borda[0]},{leg_borda[2]},2,2,140,140,{e["leg_y"]},1
Style: Destaque,{e["fonte"]},{e["dest_tam"]},{branco},{branco},{dest_borda[1]},{sombra},{negrito},0,0,0,100,100,2,0,{dest_borda[0]},{dest_borda[2]},4,5,140,140,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" + "\n".join(eventos) + "\n"


# ------------------------------------------------------------------ render

def pedacos_zoom(trechos: list[tuple[float, float]], janelas: list[tuple[float, float]],
                 zoom_corte: float = ZOOM_CORTE) -> list[tuple[float, float, float]]:
    """(início, fim no vídeo original, zoom). Trechos alternam 1.0/ZOOM_CORTE; o tempo de destaque vira pedaço próprio."""
    out, o = [], 0.0
    for i, (a, b) in enumerate(trechos):
        dur = b - a
        cortes = sorted({0.0, dur} | {min(max(t - o, 0), dur) for j in janelas for t in j})
        cortes = [c for k, c in enumerate(cortes) if k == 0 or c - cortes[k - 1] >= 0.1 or c == dur]
        if len(cortes) > 2 and cortes[-1] - cortes[-2] < 0.1:
            cortes.pop(-2)
        for x, y in zip(cortes, cortes[1:]):
            meio = o + (x + y) / 2
            z = ZOOM_DESTAQUE if any(ja <= meio < jb for ja, jb in janelas) else (zoom_corte if i % 2 else 1.0)
            out.append((a + x, a + y, z))
        o += dur
    return out


def enquadrar(z: float) -> str:
    """Filtro que leva o quadro a 1080x1920 com zoom z; o rosto fica no terço de cima, então o zoom puxa para lá."""
    return (f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"scale={round(W * z / 2) * 2}:{round(H * z / 2) * 2},crop={W}:{H}:(iw-{W})/2:(ih-{H})*0.35,setsar=1")


def pos_logo(canto: str, leg_y: int, leg_tam: int) -> tuple[str, str]:
    """(x, y) do logo pequeno, como expressão do ffmpeg, sempre dentro da área útil."""
    x = f"{SEGURA_ESQ}" if canto.endswith("esq") else f"{W - SEGURA_DIR}-overlay_w"
    y = f"{SEGURA_TOPO}" if canto.startswith("sup") else f"{H - max(leg_y, SEGURA_BAIXO) - 2 * leg_tam - 40}-overlay_h"
    return x, y  # embaixo: logo fica logo acima da legenda


def filtro_logo(logo: str, entrada: str, total: float, final: bool, janelas, canto: str, e: dict) -> list[str]:
    """Pequeno no canto escolhido durante a fala; grande no cartão final."""
    claro, alt = medir_logo(logo)
    placa = (f"color=c=black@0.55:s={LOGO_CANTO + 40}x{alt + 24},format=rgba[pl];[pl][ls]overlay=20:12:shortest=1[lp]"
             if claro else "[ls]null[lp]")  # logo branco some em parede clara: ganha placa escura
    x, y = pos_logo(canto, e["leg_y"], e["leg_tam"])
    quando = f"lt(t,{total:.3f})"
    if canto.startswith("inf"):  # embaixo ele divide espaço com o destaque: sai enquanto o destaque aparece
        quando += "".join(f"*not(between(t,{a:.3f},{b:.3f}))" for a, b in janelas)
    grande = ",split[l1][l2];[l2]scale=420:-1[lg];[l1]" if final else ","  # o logo grande só existe com cartão final
    return [f"[1:v]format=rgba{grande}scale={LOGO_CANTO}:-2[ls];{placa}",
            f"[{entrada}][lp]overlay=x={x}:y={y}:enable='{quando}'"
            + (f"[vl];[vl][lg]overlay=x=(W-overlay_w)/2:y=560:enable='gte(t,{total:.3f})'[vo]" if final else "[vo]")]


def som_destaque(tipo: str) -> tuple[Path, float]:
    """Gera o som curto que acompanha a entrada do destaque (feito aqui, sem arquivo de terceiros). Devolve (wav, pico)."""
    sr, rng = 48000, np.random.default_rng(7)
    if tipo == "clique":
        t = np.arange(int(0.06 * sr)) / sr
        x, pico = (np.sin(2 * np.pi * 1800 * t) * 0.6 + rng.standard_normal(len(t)) * 0.4) * np.exp(-t / 0.008), 0.0
    else:  # woosh: ruído que cresce, passa e some; o filtro abre até o pico e fecha depois
        t = np.arange(int(0.45 * sr)) / sr
        pico = 0.18
        abre = np.interp(t, [0, pico, t[-1]], [0.02, 0.35, 0.03])
        ruido, y, acc = rng.standard_normal(len(t)), np.zeros(len(t)), 0.0
        for i in range(len(t)):
            acc += abre[i] * (ruido[i] - acc)
            y[i] = acc
        x = y * np.interp(t, [0, pico, t[-1]], [0, 1, 0]) ** 2
    x = x / np.abs(x).max() * 0.9
    TRABALHO.mkdir(exist_ok=True)
    arq = TRABALHO / f"som-{tipo}.wav"
    with wave.open(str(arq), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    return arq, pico


def renderizar(video: Path, saida: Path, trechos: list[tuple[float, float]], segura: float, logo: str = "",
               final: bool = False, janelas: list[tuple[float, float]] = (), estilo: str = "Campanha",
               canto: str = "sup-dir", som: str = "") -> None:
    e = ESTILOS[estilo]
    f = []
    for i, (a, b) in enumerate(trechos):
        f.append(f"[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.01,"
                 f"afade=t=out:st={b - a - 0.01:.3f}:d=0.01[a{i}]")
    pedacos = pedacos_zoom(trechos, list(janelas), e["zoom"])
    for i, (a, b, z) in enumerate(pedacos):
        f.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS,{enquadrar(z)}[v{i}]")
    f.append("".join(f"[v{i}]" for i in range(len(pedacos))) + f"concat=n={len(pedacos)}:v=1:a=0[vc]")
    f.append("".join(f"[a{i}]" for i in range(len(trechos))) + f"concat=n={len(trechos)}:v=0:a=1[ac]")
    # caminhos relativos à pasta do script: o filtro subtitles não aceita "C:" sem escapar
    total = sum(b - a for a, b in trechos)
    f.append(f"[vc]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps=30,"
             f"tpad=stop_mode=clone:stop_duration={segura},subtitles=trabalho/legenda.ass:fontsdir=fontes"
             + ("[vs]" if logo else "[vo]"))
    if logo:
        f += filtro_logo(logo, "vs", total, final, janelas, canto, e)
    sons = [a + 0.05 for a, _ in janelas] if som else []  # +0,05: a palavra começa logo depois da janela
    f.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000" + ("[an]" if sons else f",apad=pad_dur={segura}[ao]"))
    entradas = ["-i", logo] if logo else []
    if sons:  # o pico do som cai exatamente quando a palavra do destaque entra
        arq, pico = som_destaque(som)
        k = 2 if logo else 1
        entradas += ["-i", str(arq)]
        f.append(f"[{k}:a]aresample=48000,asplit={len(sons)}" + "".join(f"[s{i}]" for i in range(len(sons))))
        for i, t in enumerate(sons):
            f.append(f"[s{i}]adelay={max(t - pico, 0) * 1000:.0f}:all=1,volume=0.25[d{i}]")
        f.append("[an]" + "".join(f"[d{i}]" for i in range(len(sons))) + f"amix=inputs={len(sons) + 1}:normalize=0:"
                 f"duration=first,alimiter=limit=0.84,apad=pad_dur={segura}[ao]")
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), *entradas,
                        "-filter_complex", ";".join(f), "-map", "[vo]", "-map", "[ao]",
                        "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(saida)],
                       cwd=AQUI, capture_output=True, text=True, **SEM_JANELA)
    if r.returncode:
        sys.exit("Não consegui montar o vídeo. Tente de novo. Se repetir, mande o detalhe abaixo para quem "
                 "cuida do editor.\n\nDetalhe técnico:\n" + r.stderr[-1500:])


def luminancia(hexa: str) -> float:
    c = [x / 255 for x in rgb(hexa)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contraste(a: str, b: str) -> float:
    la, lb = sorted((luminancia(a), luminancia(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def avisos_de_cor(perfil: dict, estilo: str) -> list[str]:
    """Combinações de cor que deixam o texto difícil de ler (contraste WCAG para texto grande)."""
    c1, c2 = perfil["cor1"], perfil["cor2"]
    if ESTILOS[estilo]["dest_caixa"]:
        av = [f"o texto branco fica difícil de ler sobre a cor principal ({c1}); escolha uma cor principal mais escura"
              ] if contraste("#ffffff", c1) < 3 else []
        return av + ([f"a cor de apoio ({c2}) quase some sobre a cor principal ({c1}); escolha cores mais diferentes"]
                     if contraste(c1, c2) < 2 else [])
    return [f"a cor principal ({c1}) é escura demais para aparecer com contorno preto; escolha uma mais viva ou clara"
            ] if contraste(c1, "#000000") < 3 else []


LOGO_CANTO = 220  # largura do logo no canto, em px


def previa(video: Path, png: Path, trechos, instantes: list[float], logo: str, final: bool, janelas, estilo: str,
           canto: str) -> None:
    """Quadros do vídeo pronto nos instantes pedidos, lado a lado, com as faixas que o Instagram cobre marcadas."""
    quadros = []
    for n, t in enumerate(instantes):
        quadros.append(png.with_name(f"previa-{n}.png"))
        quadro(video, quadros[-1], trechos, t, logo, final, janelas, estilo, canto)
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
                        *[x for q in quadros for x in ("-i", str(q))], "-filter_complex", _juntar(len(quadros)),
                        "-frames:v", "1", str(png)],
                       capture_output=True, text=True, **SEM_JANELA)
    if r.returncode:
        sys.exit("Não consegui montar a prévia.\n\nDetalhe técnico:\n" + r.stderr[-1500:])


def _juntar(n: int) -> str:
    """Filtro que põe n quadros lado a lado, com uma faixa branca entre eles."""
    if n == 1:
        return "[0]null"
    pads = "".join(f"[{i}]pad=iw+30:ih:0:0:white[p{i}];" for i in range(n - 1))
    return pads + "".join(f"[p{i}]" for i in range(n - 1)) + f"[{n - 1}]hstack={n}"


def quadro(video: Path, png: Path, trechos, t: float, logo: str, final: bool, janelas, estilo: str, canto: str) -> None:
    """Um quadro do vídeo pronto, no instante t, com as faixas que o Instagram cobre marcadas por cima."""
    o = 0.0
    for a, b, z in pedacos_zoom(trechos, list(janelas), ESTILOS[estilo]["zoom"]):
        if o + (b - a) > t:
            break
        o += b - a
    fonte = "fontes/Montserrat-Variable.ttf"
    faixa = lambda y, h, x=0, w=W: f"drawbox=x={x}:y={y}:w={w}:h={h}:color=black@0.45:t=fill"
    nota = lambda y, txt: f"drawtext=fontfile={fonte}:text='{txt}':fontsize=56:fontcolor=white:borderw=4:bordercolor=black:x=(w-tw)/2:y={y}"
    guias = ",".join([faixa(0, SEGURA_TOPO), faixa(H - SEGURA_BAIXO, SEGURA_BAIXO),
                      faixa(900, H - SEGURA_BAIXO - 900, W - SEGURA_DIR, SEGURA_DIR),
                      nota(SEGURA_TOPO - 80, "Área coberta pelo Instagram"),
                      nota(H - SEGURA_BAIXO + 30, "Área coberta pelo Instagram")])
    f = [f"[0:v]setpts=PTS-STARTPTS+{t:.3f}/TB,{enquadrar(z)},fps=30,"  # relógio em t: legenda e logo do instante certo
         f"subtitles=trabalho/legenda.ass:fontsdir=fontes" + ("[vs]" if logo else "[vo]")]
    if logo:
        f += filtro_logo(logo, "vs", sum(b - a for a, b in trechos), final, janelas, canto, ESTILOS[estilo])
    f.append(f"[vo]{guias}[vg]")
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{a + t - o:.3f}", "-i", str(video),
                        *(["-i", logo] if logo else []), "-filter_complex", ";".join(f), "-map", "[vg]",
                        "-frames:v", "1", str(png)], cwd=AQUI, capture_output=True, text=True, **SEM_JANELA)
    if r.returncode:
        sys.exit("Não consegui montar a prévia.\n\nDetalhe técnico:\n" + r.stderr[-1500:])


def rgba(imagem: str | Path, largura: int) -> np.ndarray:
    """Todos os pixels (R, G, B, A) da imagem reduzida para `largura`, um por linha."""
    r = subprocess.run([ffmpeg(), "-v", "error", "-i", str(imagem), "-vf", f"scale={largura}:-2,format=rgba",
                        "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, **SEM_JANELA)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, 4)


def logo_sem_fundo(logo: str) -> str:
    """Logo em JPG (ou PNG sem transparência) vem num quadrado de fundo, que no vídeo parece uma borda.
    Tira só o fundo ligado às bordas da imagem: o branco de dentro do desenho (letras, símbolo) fica."""
    fonte = Path(logo)
    chave = hashlib.sha256(f"{fonte.resolve()}|{fonte.stat().st_mtime}".encode()).hexdigest()[:10]
    pronto = PERFIL_ARQ.parent / f"logo-sem-fundo-{chave}.png"  # refaz só se o logo mudar
    if pronto.exists():
        return str(pronto)
    larg = 840
    px = rgba(logo, larg)
    im = px.reshape(len(px) // larg, larg, 4).copy()
    if (im[..., 3] < 250).mean() > 0.02:
        return logo  # já tem fundo transparente
    borda = np.concatenate([im[0], im[-1], im[:, 0], im[:, -1]])[:, :3].astype(float)
    cor_fundo = np.median(borda, 0)
    if (np.abs(borda - cor_fundo).max(1) < 40).mean() < 0.6:
        return logo  # borda sem cor única (foto, degradê): melhor não mexer
    dist = np.abs(im[..., :3].astype(float) - cor_fundo).max(-1)
    parecido = dist < 40
    fundo = np.zeros_like(parecido)
    fundo[[0, -1]], fundo[:, [0, -1]] = parecido[[0, -1]], parecido[:, [0, -1]]
    while True:  # espalha a partir da borda só por pixels da cor do fundo
        novo = fundo.copy()
        novo[1:] |= fundo[:-1]
        novo[:-1] |= fundo[1:]
        novo[:, 1:] |= fundo[:, :-1]
        novo[:, :-1] |= fundo[:, 1:]
        novo &= parecido
        if (novo == fundo).all():
            break
        fundo = novo
    beira = np.zeros_like(fundo)  # contorno do desenho: meio transparente, sem serrilhado nem halo
    beira[1:] |= fundo[:-1]
    beira[:-1] |= fundo[1:]
    beira[:, 1:] |= fundo[:, :-1]
    beira[:, :-1] |= fundo[:, 1:]
    beira &= ~fundo
    im[..., 3][fundo] = 0
    im[..., 3][beira] = np.clip((dist[beira] - 20) / 60 * 255, 0, 255).astype(np.uint8)
    pronto.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{larg}x{len(im)}",
                    "-i", "-", "-frames:v", "1", str(pronto)], input=im.tobytes(), check=True, **SEM_JANELA)
    return str(pronto)


def medir_logo(logo: str) -> tuple[bool, int]:
    """(o logo é quase todo claro?, altura dele com LOGO_CANTO de largura). Decide a placa atrás dele."""
    px = rgba(logo, LOGO_CANTO)
    vis = px[px[:, 3] > 128, :3]
    return len(vis) == 0 or float(vis.mean()) > 150, len(px) // LOGO_CANTO


def duracao(arquivo: Path) -> float:
    r = subprocess.run([ffmpeg(), "-hide_banner", "-i", str(arquivo)], capture_output=True, text=True, **SEM_JANELA)
    h = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    return int(h[1]) * 3600 + int(h[2]) * 60 + float(h[3]) if h else 0.0


# ------------------------------------------------------------------ principal

def autoteste() -> None:
    db = np.full(300, -60.0)
    db[10:100] = -20     # fala
    db[110:150] = -20    # pausa de 0,1 s antes: junta
    db[220:290] = -20    # pausa de 0,7 s antes: corta
    db[180] = -20        # estalo isolado de 10 ms: some
    t = trechos_de_fala(db, -40)
    assert [(round(a, 2), round(b, 2)) for a, b in t] == [(0.04, 1.56), (2.14, 2.96)], t
    assert abs(para_corte(2.3, t) - (1.52 + 0.16)) < 1e-9
    assert abs(para_corte(1.7, t) - 1.52) < 1e-9  # dentro da pausa: começo do próximo trecho
    p = [{"t": 0, "f": 1, "txt": w} for w in ["É", "só", "Fetraf,", "que", "chamar", "todo"]]
    assert achar(p, "so fetraf") == 1 and achar(p, "fetraf que", 3) == -1
    q = [{"txt": w} for w in "Trabalhei anos em agência do Itaú E um dia".split()]
    assert achar(q, "trabalhei anos em agências do Itaú.", tolerante=True) == 0
    assert achar(q, "trabalhei anos em agências do Itaú") == -1  # trocas continuam exatas
    assert achar(q, "anos na agência", tolerante=True) == -1  # palavra curta diferente não passa
    assert mais_parecido(q, "agências do Itau") == "agência do Itaú"
    assert [w["txt"] for w in aplicar_trocas(p, ["chamar todo=chamar todo mundo"])][-1] == "chamar todo mundo"
    assert cor_ass("#ff7a1a") == "&H001A7AFF&" and tempo_ass(61.234) == "0:01:01.23"
    w = [{"t": 0.0, "f": 0.4, "txt": "dia"}, {"t": 0.5, "f": 0.9, "txt": "25"}]
    ass = montar_ass(w + [{"t": 2.0, "f": 2.4, "txt": "vem"}, {"t": 2.5, "f": 2.9, "txt": "junto"}],
                     ["dia *25*"], 9.0, 1.5)
    assert "0:00:00.45,0:00:02.00,Destaque" in ass, ass  # sai quando a legenda "vem junto" entra
    for nome in ESTILOS:
        ass = montar_ass(w, ["dia *25*"], 1.0, 2.5, nome, {"chamada": "Vote", "rede": "@sind"})
        assert "Dialogue: 3,0:00:01.00,0:00:03.50,Destaque" in ass and "@sind" in ass, nome
        assert "0:00:00.45,0:00:01.00,Destaque" in ass, nome  # o último destaque para antes do cartão final
    r = ler_roteiro("""- Finalidade: publicação
- Eixo temático e etapa do funil: Transição de Carreira & Oferta (conversão)
| Cena | Tempo | Áudio | Vídeo / Visual |
|---|---|---|---|
| 1 | 0-3s | [firme] Dia 25 tem assembleia. | Close. Texto na tela: "DIA 25" |
| 2 | 3-8s | Só junto a gente garante o reajuste. SFX: batida. | Texto na tela: “Só junto”; e "Filie-se já" |""")
    assert r == {"estilo": "Convocação", "destaques": ["DIA *25*", "Só *junto*"],
                 "prompt": "Dia 25 tem assembleia. Só junto a gente garante o reajuste."}, r
    pz = pedacos_zoom([(1.0, 3.0), (5.0, 6.0)], [(1.5, 2.2)])
    assert pz == [(1.0, 2.5, 1.0), (2.5, 3.0, ZOOM_DESTAQUE), (5.0, 5.2, ZOOM_DESTAQUE), (5.2, 6.0, ZOOM_CORTE)], pz
    assert pedacos_zoom([(0.0, 2.0)], [(1.95, 3.0)]) == [(0.0, 2.0, 1.0)]  # pedaço minúsculo não vira corte
    ass = montar_ass(w + [{"t": 2.0, "f": 2.4, "txt": "vem"}, {"t": 2.5, "f": 2.9, "txt": "junto."}], [], 9.0, 1.5)
    assert "2.00,0:00:02.50,Legenda,,0,0,0,,{\\c&H001A7AFF&}vem{\\c&H00FFFFFF&} junto" in ass, ass
    assert "junto.{" not in ass and "{\\c&H001A7AFF&}junto{" in ass
    assert avisos_de_cor({"cor1": "#ffd400", "cor2": "#ffffff"}, "Convocação") and \
        not avisos_de_cor({"cor1": "#c8102e", "cor2": "#ffd400"}, "Convocação")
    assert avisos_de_cor({"cor1": "#0a1a3a", "cor2": "#fff"}, "Campanha") and \
        not avisos_de_cor({"cor1": "#ff7a1a", "cor2": "#ffd400"}, "Campanha")
    ass = montar_ass(w, [], 1.0, 1.5, "Campanha")  # legenda nunca abaixo da área útil
    assert f",140,140,{SEGURA_BAIXO},1" in ass, ass
    assert pos_logo("sup-dir", 390, 74) == (f"{W - SEGURA_DIR}-overlay_w", f"{SEGURA_TOPO}")
    assert pos_logo("inf-esq", 420, 74) == (f"{SEGURA_ESQ}", f"{H - 420 - 148 - 40}-overlay_h")
    for tipo in ("woosh", "clique"):
        arq, pico = som_destaque(tipo)
        with wave.open(str(arq)) as wv:
            x = np.abs(np.frombuffer(wv.readframes(wv.getnframes()), np.int16).astype(float))
        assert abs(np.convolve(x, np.ones(480) / 480, "same").argmax() / 48000 - pico) < 0.05, tipo  # pico onde diz
    import tempfile
    pasta = Path(tempfile.mkdtemp())
    desenho = np.full((200, 200, 3), 255, np.uint8)  # fundo branco, círculo vermelho com miolo branco
    yy, xx = np.mgrid[:200, :200]
    desenho[(yy - 100) ** 2 + (xx - 100) ** 2 < 80 ** 2] = (180, 20, 30)
    desenho[(yy - 100) ** 2 + (xx - 100) ** 2 < 20 ** 2] = 255
    jpg = pasta / "logo.png"
    subprocess.run([ffmpeg(), "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "200x200", "-i", "-",
                    str(jpg)], input=desenho.tobytes(), check=True, **SEM_JANELA)
    global PERFIL_ARQ
    PERFIL_ARQ, antes = pasta / "perfil.json", PERFIL_ARQ
    limpo = rgba(logo_sem_fundo(str(jpg)), 840).reshape(840, 840, 4)
    PERFIL_ARQ = antes
    assert limpo[5, 5, 3] == 0 and limpo[420, 420, 3] == 255 and limpo[420, 200, 3] == 255  # fundo sai, miolo fica
    shutil.rmtree(pasta)
    print("autoteste ok")


def fala(video: Path, prompt: str = "", trocas=(), refazer: bool = False, audio=None) -> list[dict]:
    """A fala do vídeo, palavra por palavra, já com as correções."""
    return aplicar_trocas(transcrever(video, audio, prompt, refazer), list(trocas))


def editar(video: Path, destaques=(), trocas=(), prompt: str = "", estilo: str = "Campanha", perfil: dict | None = None,
           segura: float = 1.5, limiar: float | None = None, saida: Path | None = None, refazer: bool = False,
           log=print, so_previa: bool = False) -> Path:
    """Edita o vídeo inteiro e devolve o caminho do arquivo pronto (ou só a imagem de prévia)."""
    perfil = {**PERFIL_PADRAO, **(perfil if perfil is not None else carregar_perfil())}
    final = bool(perfil["chamada"] or perfil["rede"])
    segura = max(segura, 2.5) if final else segura  # tempo de ler a chamada
    logo = perfil["logo"] if perfil["logo"] and Path(perfil["logo"]).is_file() else ""
    logo = logo_sem_fundo(logo) if logo else ""
    if perfil["logo"] and not logo:
        log("Atenção: não achei o arquivo do logo, então o vídeo vai sair sem ele. "
            "Escolha o logo de novo em Dados do sindicato.")
    for aviso in avisos_de_cor(perfil, estilo) if not so_previa else []:
        log("Atenção: " + aviso)
    log("Ouvindo o vídeo (cerca de 1 minuto)...")
    audio = ler_audio(video)
    palavras = fala(video, prompt, trocas, refazer, audio)
    db = volume_db(audio)
    limiar = limiar if limiar is not None else limiar_auto(db)
    trechos = trechos_de_fala(db, limiar)
    total = sum(b - a for a, b in trechos)
    if total > LIMITE_S:
        sys.exit(f"O vídeo ficaria com {total:.0f} s, e o limite é {LIMITE_S} s. "
                 "Corte o começo ou o fim no editor do celular e tente de novo.")
    no_corte = [{**p, "t": para_corte(p["t"], trechos), "f": para_corte(p["f"], trechos)} for p in palavras]
    TRABALHO.mkdir(exist_ok=True)
    janelas: list = []
    (TRABALHO / "legenda.ass").write_text(montar_ass(no_corte, list(destaques), total, segura, estilo, perfil, log,
                                                     janelas), encoding="utf-8")
    canto = perfil["logo_pos"] if perfil["logo_pos"] in CANTOS.values() else "sup-dir"
    if so_previa:  # o primeiro destaque inteiro na tela e um trecho só com legenda (onde o logo de baixo aparece)
        png = TRABALHO / "previa.png"
        fora = [p["f"] - 0.05 for p in no_corte if p["t"] > 0.5 and not any(a <= p["t"] <= b for a, b in janelas)]
        instantes = ([janelas[0][1] - 0.15] if janelas else []) + [fora[0] if fora else total * 0.4]
        previa(video, png, trechos, instantes, logo, final, janelas, estilo, canto)
        return png
    saida = Path(saida or video.with_name(f"{video.stem}-editado.mp4")).resolve()
    log(f"Pausas cortadas: o vídeo foi de {len(audio) / SR:.0f} s para {total:.0f} s.")
    log("Montando o vídeo final...")
    renderizar(video, saida, trechos, segura, logo, final, janelas, estilo, canto,
               ESTILOS[estilo]["som"] if perfil["som"] else "")
    db_saida = volume_db(ler_audio(saida))  # o volume mudou no loudnorm: mede o limiar de novo
    sobra = silencios(db_saida, limiar_auto(db_saida), total)
    log("Volume ajustado para o padrão das redes sociais.")  # loudnorm em -14 LUFS no render
    if sobra:
        log(f"Ficaram {len(sobra)} pausa(s) curta(s), aos " + ", ".join(f"{x:.0f} s" for x, _ in sobra)
            + ". Se incomodarem, avise.")
    log("Vídeo pronto! Clique em \"Abrir vídeo pronto\" para assistir.")
    return saida


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", nargs="?", type=Path)
    ap.add_argument("--destaque", action="append", default=[], help='trecho dito, escrito grande; *palavra* na cor')
    ap.add_argument("--troca", action="append", default=[], help='corrige a fala: "de=para"')
    ap.add_argument("--prompt", default="", help="nomes difíceis da fala, separados por vírgula")
    ap.add_argument("--estilo", default="Campanha", choices=list(ESTILOS))
    ap.add_argument("--cor", help="cor principal (sobrepõe a da identidade salva)")
    ap.add_argument("--segura", type=float, default=1.5, help="segundos de imagem parada no fim")
    ap.add_argument("--limiar", type=float, help="volume (dB) abaixo do qual é pausa; padrão automático")
    ap.add_argument("--saida", type=Path)
    ap.add_argument("--so-texto", action="store_true", help="só mostra a fala com os tempos")
    ap.add_argument("--retranscrever", action="store_true")
    ap.add_argument("--teste", action="store_true")
    a = ap.parse_args()
    if a.teste:
        return autoteste()
    if not a.video or not a.video.exists():
        sys.exit("diga qual vídeo editar (caminho do arquivo)")
    if a.so_texto:
        for p in fala(a.video.resolve(), a.prompt, a.troca, a.retranscrever):
            print(f"{p['t']:6.2f}  {p['txt']}")
        return
    perfil = carregar_perfil()
    if a.cor:
        perfil["cor1"] = a.cor
    editar(a.video.resolve(), a.destaque, a.troca, a.prompt, a.estilo, perfil, a.segura, a.limiar, a.saida, a.retranscrever)


if __name__ == "__main__":
    main()
