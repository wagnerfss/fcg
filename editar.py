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
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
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
LIMITE_S = 90      # Reels do sindicato nunca passam disso
PERFIL_ARQ = Path.home() / ".editor-video-sindical" / "perfil.json"
PERFIL_PADRAO = {"cor1": "#ff7a1a", "cor2": "#ffd400", "logo": "", "chamada": "", "rede": "", "letra": 10}
# cor1 = cor principal do sindicato, cor2 = cor de apoio. O estilo decide onde cada uma entra.
ESTILOS = {
    "Convocação": {"fonte": "Anton", "leg_tam": 74, "leg_caixa": False, "leg_maiusc": True, "dest_tam": 150, "dest_caixa": True},
    "Campanha": {"fonte": "Anton", "leg_tam": 74, "leg_caixa": False, "leg_maiusc": False, "dest_tam": 150, "dest_caixa": False},
    "Informativo": {"fonte": "Montserrat", "leg_tam": 54, "leg_caixa": True, "leg_maiusc": False, "dest_tam": 110, "dest_caixa": False},
}
ZOOM_CORTE, ZOOM_DESTAQUE = 1.08, 1.16  # leve a cada corte (disfarça o pulo); mais perto no destaque
ESTILO_PADRAO = {"leg_y": 390, "palavras": 3, "dest_y": 1230, "zoom": ZOOM_CORTE}  # o que os estilos prontos não dizem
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
    e = ESTILOS[estilo]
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


def renderizar(video: Path, saida: Path, trechos: list[tuple[float, float]], segura: float, logo: str = "",
               final: bool = False, janelas: list[tuple[float, float]] = (), zoom_corte: float = ZOOM_CORTE) -> None:
    f = []
    for i, (a, b) in enumerate(trechos):
        f.append(f"[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.01,"
                 f"afade=t=out:st={b - a - 0.01:.3f}:d=0.01[a{i}]")
    pedacos = pedacos_zoom(trechos, list(janelas), zoom_corte)
    for i, (a, b, z) in enumerate(pedacos):  # rosto fica no terço de cima: o zoom puxa para lá
        f.append(f"[0:v]trim={a:.3f}:{b:.3f},setpts=PTS-STARTPTS,scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H},scale={round(W * z / 2) * 2}:{round(H * z / 2) * 2},crop={W}:{H}:(iw-{W})/2:(ih-{H})*0.35,"
                 f"setsar=1[v{i}]")
    f.append("".join(f"[v{i}]" for i in range(len(pedacos))) + f"concat=n={len(pedacos)}:v=1:a=0[vc]")
    f.append("".join(f"[a{i}]" for i in range(len(trechos))) + f"concat=n={len(trechos)}:v=0:a=1[ac]")
    # caminhos relativos à pasta do script: o filtro subtitles não aceita "C:" sem escapar
    total = sum(b - a for a, b in trechos)
    f.append(f"[vc]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps=30,"
             f"tpad=stop_mode=clone:stop_duration={segura},subtitles=trabalho/legenda.ass:fontsdir=fontes"
             + ("[vs]" if logo else "[vo]"))
    if logo:  # pequeno no canto durante a fala; grande no cartão final
        claro, alt = medir_logo(logo)
        canto = (f"color=c=black@0.55:s={LOGO_CANTO + 40}x{alt + 24},format=rgba[pl];[pl][ls]overlay=20:12:shortest=1[lp]"
                 if claro else "[ls]null[lp]")  # logo branco some em parede clara: ganha placa escura
        f.append(f"[1:v]format=rgba,split[l1][l2];[l1]scale={LOGO_CANTO}:-2[ls];{canto};[l2]scale=420:-1[lg]")
        f.append(f"[vs][lp]overlay=x=940-overlay_w:y=240:enable='lt(t,{total:.3f})'"
                 + (f"[vl];[vl][lg]overlay=x=(W-overlay_w)/2:y=560:enable='gte(t,{total:.3f})'[vo]" if final else "[vo]"))
    f.append(f"[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,apad=pad_dur={segura}[ao]")
    entrada_logo = ["-i", logo] if logo else []
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), *entrada_logo,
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


def rgba(imagem: str | Path, largura: int) -> np.ndarray:
    """Todos os pixels (R, G, B, A) da imagem reduzida para `largura`, um por linha."""
    r = subprocess.run([ffmpeg(), "-v", "error", "-i", str(imagem), "-vf", f"scale={largura}:-2,format=rgba",
                        "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, **SEM_JANELA)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, 4)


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
    print("autoteste ok")


def fala(video: Path, prompt: str = "", trocas=(), refazer: bool = False, audio=None) -> list[dict]:
    """A fala do vídeo, palavra por palavra, já com as correções."""
    return aplicar_trocas(transcrever(video, audio, prompt, refazer), list(trocas))


def editar(video: Path, destaques=(), trocas=(), prompt: str = "", estilo: str = "Campanha", perfil: dict | None = None,
           segura: float = 1.5, limiar: float | None = None, saida: Path | None = None, refazer: bool = False,
           log=print) -> Path:
    """Edita o vídeo inteiro e devolve o caminho do arquivo pronto."""
    perfil = {**PERFIL_PADRAO, **(perfil if perfil is not None else carregar_perfil())}
    final = bool(perfil["chamada"] or perfil["rede"])
    segura = max(segura, 2.5) if final else segura  # tempo de ler a chamada
    logo = perfil["logo"] if perfil["logo"] and Path(perfil["logo"]).is_file() else ""
    if perfil["logo"] and not logo:
        log("Atenção: não achei o arquivo do logo, então o vídeo vai sair sem ele. "
            "Escolha o logo de novo em Dados do sindicato.")
    for aviso in avisos_de_cor(perfil, estilo):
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
    saida = Path(saida or video.with_name(f"{video.stem}-editado.mp4")).resolve()
    log(f"Pausas cortadas: o vídeo foi de {len(audio) / SR:.0f} s para {total:.0f} s.")
    log("Montando o vídeo final...")
    renderizar(video, saida, trechos, segura, logo, final, janelas, ESTILOS[estilo]["zoom"])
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
