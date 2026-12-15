"""Editor Vídeo Sindical: copia o estilo de um vídeo de exemplo.

Lê os textos que aparecem na tela (RapidOCR, gratuito, roda no computador) e mede posição, tamanho, maiúsculas,
palavras por vez, tarja ou contorno, letra larga ou estreita; mede também o ritmo de cortes. As cores continuam
vindo da identidade do sindicato. Não gera vídeo: só lê quadros.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np

import editar

ARQ = editar.ESTILOS_ARQ
NOME = "Meu estilo"
LW, LH = 540, 960  # quadros analisados em meia resolução


def quadros(video: Path, maximo: int = 60) -> tuple[np.ndarray, float]:
    """Até `maximo` quadros espalhados pelo vídeo, em 540x960 (preenchendo a tela vertical, como o editor faz)."""
    dur = editar.duracao(video)
    fps = min(2.0, maximo / max(dur, 1))
    r = subprocess.run([editar.ffmpeg(), "-v", "error", "-i", str(video), "-vf",
                        f"fps={fps:.4f},scale={LW}:{LH}:force_original_aspect_ratio=increase,crop={LW}:{LH}",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, **editar.SEM_JANELA)
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, LH, LW, 3), dur


def cortes_por_segundo(video: Path, dur: float) -> float:
    r = subprocess.run([editar.ffmpeg(), "-hide_banner", "-i", str(video), "-vf", "scale=270:-2,scdet=threshold=12",
                        "-an", "-f", "null", "-"], capture_output=True, text=True, **editar.SEM_JANELA)
    return len(re.findall(r"lavfi\.scd\.time", r.stderr)) / max(dur, 1)


def anel(img: np.ndarray, x0: int, y0: int, x1: int, y1: int, d: int) -> np.ndarray:
    """Os pixels de um contorno retangular a `d` pixels do texto."""
    a, b, c, e = max(y0 - d, 0), min(y1 + d, LH - 1), max(x0 - d, 0), min(x1 + d, LW - 1)
    return np.concatenate([img[a, c:e], img[b, c:e], img[a:b, c], img[a:b, e]]).astype(float)


def tarja(img: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> bool:
    """Há tarja ou caixa atrás do texto? Tarja: logo em volta é bem mais escuro que um pouco mais longe.
    Caixa colorida: logo em volta tem cor forte. Contorno preto fino não passa em nenhum dos dois."""
    # a caixa do leitor varia uns pixels: usa o anel mais escuro entre 2 e 5 px do texto
    perto = min((anel(img, x0, y0, x1, y1, d) for d in (2, 3, 4, 5)), key=lambda a: a.mean())
    longe = anel(img, x0, y0, x1, y1, 10)
    mx, mn = perto.max(1), perto.min(1)
    saturacao = float(np.mean((mx - mn) / np.maximum(mx, 1)))
    return bool(longe.mean() - perto.mean() > 15 or (saturacao > 0.5 and perto.mean(1).std() < 25))


def ler_textos(fotos: np.ndarray) -> list[dict]:
    from rapidocr import RapidOCR  # só quem copia estilo precisa dele
    ocr = RapidOCR(params={"Det.limit_type": "max", "Det.limit_side_len": LH})  # padrão aumenta o quadro: 2,4x mais lento
    textos = []
    for n, img in enumerate(fotos):
        r = ocr(img, use_cls=False)  # legenda está sempre de pé: pula o detector de rotação
        if r.boxes is None:
            continue
        for caixa, txt, nota in zip(r.boxes, r.txts, r.scores):
            xs, ys = caixa[:, 0], caixa[:, 1]
            x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
            if nota < 0.7 or not re.search(r"\w", txt) or y1 - y0 < 8:
                continue
            claro = float(np.percentile(img[y0:y1, x0:x1].mean(2), 95)) > 200  # legenda é letra clara
            textos.append({"q": n, "txt": txt.strip(), "x0": x0, "y0": y0, "x1": x1, "y1": y1, "claro": claro,
                           "tarja": tarja(img, x0, y0, x1, y1)})
    return textos


def so_legendas(textos: list[dict], n_quadros: int) -> list[dict]:
    """Tira o que não é legenda: cenário (camiseta, placa, logo) se repete em muitos quadros ou é escuro;
    o fim do vídeo costuma ter cartão final. Legenda é clara, muda o tempo todo e fica centrada."""
    vezes = Counter(t["txt"].lower() for t in textos)
    return [t for t in textos
            if t["claro"] and t["q"] < n_quadros * 0.85
            and vezes[t["txt"].lower()] <= max(3, n_quadros * 0.25)
            and abs((t["x0"] + t["x1"]) / 2 - LW / 2) < LW * 0.15
            and t["y0"] > LH * 0.12]


def medir(textos: list[dict], cps: float) -> tuple[dict, list[str]]:
    """Transforma as medidas em parâmetros do editor (tela de 1080x1920)."""
    e = dict(editar.ESTILOS["Campanha"])
    e["zoom"] = 1.10 if cps > 0.5 else 1.08 if cps > 0.2 else 1.04
    copiado = [f"ritmo: {cps * 60:.0f} cortes por minuto (zoom {'forte' if cps > 0.5 else 'leve'})"]
    if not textos:
        return e, copiado + ["não achei legenda no vídeo: mantive legenda e destaque do estilo Campanha"]
    alt = np.array([t["y1"] - t["y0"] for t in textos], float)
    base = np.median(alt)
    grande = alt >= base * 1.4
    leg = [t for t, g in zip(textos, grande) if not g]
    dest = [t for t, g in zip(textos, grande) if g]
    escala = 1920 / LH
    letras = "".join(c for t in leg for c in t["txt"] if c.isalpha())
    larg = np.median([(t["x1"] - t["x0"]) / max(len(t["txt"]), 1) / (t["y1"] - t["y0"]) for t in leg])
    fonte = "Anton" if larg < 0.40 else "Montserrat"  # medido: Anton 0,35-0,39; Montserrat 0,41-0,57
    tam = 0.87 if fonte == "Anton" else 0.70  # tamanho da fonte / altura lida, medido nos estilos prontos
    e.update(
        fonte=fonte,
        leg_tam=int(np.clip(base * escala * tam, 40, 110)),
        leg_y=int(np.clip(1920 - np.median([t["y1"] for t in leg]) * escala, 150, 1300)),
        leg_maiusc=bool(letras) and sum(c.isupper() for c in letras) / len(letras) > 0.8,
        leg_caixa=sum(t["tarja"] for t in leg) > len(leg) / 2,
        palavras=int(np.clip(round(np.median([len(t["txt"].split()) for t in leg])), 1, 4)),
    )
    copiado += [
        f"legenda: {e['palavras']} palavra(s) por vez, letra {'estreita (Anton)' if e['fonte'] == 'Anton' else 'larga (Montserrat)'}, "
        f"{'MAIÚSCULAS' if e['leg_maiusc'] else 'minúsculas'}, {'com tarja' if e['leg_caixa'] else 'com contorno'}, "
        f"{'baixa' if e['leg_y'] < 500 else 'no meio' if e['leg_y'] < 900 else 'alta'} na tela"]
    if dest:
        e.update(dest_tam=int(np.clip(np.median(alt[grande]) * escala * tam, 70, 200)),
                 dest_y=int(np.clip(np.median([(t["y0"] + t["y1"]) / 2 for t in dest]) * escala, 300, 1600)),
                 dest_caixa=sum(t["tarja"] for t in dest) > len(dest) / 2)
        copiado.append(f"destaque: letras grandes {'em caixa colorida' if e['dest_caixa'] else 'soltas'}, "
                       f"{'na parte de cima' if e['dest_y'] < 800 else 'no meio' if e['dest_y'] < 1300 else 'embaixo'}")
    else:
        copiado.append("o vídeo não tem letras grandes de destaque: mantive o destaque do estilo Campanha")
    return e, copiado


def copiar_estilo(video: Path, log=print, origem: str = "") -> list[str]:
    """Analisa o vídeo de exemplo, salva o estilo como "Meu estilo" e devolve o que foi copiado."""
    log("Lendo o vídeo de exemplo (de meio minuto a 2 minutos, conforme o tamanho)...")
    fotos, dur = quadros(video)
    textos = so_legendas(ler_textos(fotos), len(fotos))
    estilo, copiado = medir(textos, cortes_por_segundo(video, dur))
    estilo["origem"] = origem or video.name
    ARQ.parent.mkdir(parents=True, exist_ok=True)
    ARQ.write_text(json.dumps({NOME: estilo}, ensure_ascii=False, indent=2, default=lambda o: o.item()),  # numpy -> python
                   encoding="utf-8")
    editar.ESTILOS[NOME] = estilo
    return copiado


def copiar_do_link(url: str, log=print) -> list[str]:
    """Baixa o vídeo do link só para medir o estilo e apaga em seguida: nada dele entra no vídeo do sindicato."""
    if not re.match(r"https?://", url):
        raise ValueError("Cole um link que comece com http.")
    import yt_dlp
    log("Baixando o vídeo de exemplo...")
    pasta = Path(tempfile.mkdtemp())
    try:
        opcoes = {"format": "best[height<=720][ext=mp4]/best[height<=720]/best", "noplaylist": True,
                  "outtmpl": str(pasta / "exemplo.%(ext)s"), "quiet": True, "no_warnings": True, "noprogress": True,
                  "ffmpeg_location": editar.ffmpeg(), "match_filter": yt_dlp.utils.match_filter_func("duration <=? 180")}
        try:
            with yt_dlp.YoutubeDL(opcoes) as y:
                y.download([url])
        except Exception as e:
            raise ValueError("Não consegui baixar deste link. Alguns sites, como o Instagram, às vezes pedem login. "
                             "Salve o vídeo no celular, passe para o computador e use \"Escolher arquivo\".") from e
        baixados = [f for f in pasta.iterdir() if f.suffix != ".part"]
        if not baixados or editar.duracao(baixados[0]) > 180:
            raise ValueError("Esse vídeo passa de 3 minutos ou não pôde ser baixado. Use um vídeo de exemplo mais curto.")
        return copiar_estilo(baixados[0], log, url)
    finally:
        shutil.rmtree(pasta, ignore_errors=True)  # o vídeo baixado não fica no computador


def autoteste() -> None:
    img = np.full((LH, LW, 3), 120, np.uint8)
    img[708:752, 163:387] = 20               # tarja escura (7 px além do texto)
    img[715:745, 170:380] = 255              # texto
    img[105:125, 175:375] = 255              # outro texto, com contorno preto fino
    img[100:130, 170:380][[0, 1, -2, -1]] = 0
    img[400:440, 160:390] = (200, 16, 46)    # caixa vermelha
    assert tarja(img, 170, 715, 380, 745) and not tarja(img, 170, 100, 380, 130) and tarja(img, 170, 410, 380, 430)
    leg = [{"q": i, "txt": f"palavra{i} nova", "x0": 175, "y0": 760, "x1": 365, "y1": 790, "tarja": True, "claro": True}
           for i in range(16)]
    cena = [{"q": i, "txt": "segunda", "x0": 230, "y0": 500, "x1": 310, "y1": 520, "tarja": False, "claro": True}
            for i in range(16)]
    escura = [{"q": 2, "txt": "quinta", "x0": 230, "y0": 540, "x1": 310, "y1": 560, "tarja": False, "claro": False}]
    fim = [{"q": 19, "txt": "@sindicato", "x0": 200, "y0": 670, "x1": 340, "y1": 700, "tarja": False, "claro": True}]
    dest = [{"q": 3, "txt": "DIA 25", "x0": 210, "y0": 560, "x1": 330, "y1": 620, "tarja": False, "claro": True}]
    t = so_legendas(leg + cena + escura + fim + dest, 20)
    assert len(t) == 17 and {x["txt"] for x in t} & {"segunda", "quinta", "@sindicato"} == set(), [x["txt"] for x in t]
    e, _ = medir(t, 0.6)
    assert e["fonte"] == "Montserrat" and e["leg_caixa"] and not e["leg_maiusc"] and e["palavras"] == 2, e
    assert e["zoom"] == 1.10 and 1100 < e["dest_y"] < 1250 and e["leg_y"] > 300, e
    print("autoteste estilo ok")


if __name__ == "__main__":
    autoteste() if sys.argv[1:] == ["--teste"] else print("\n".join(copiar_estilo(Path(sys.argv[1]))))
