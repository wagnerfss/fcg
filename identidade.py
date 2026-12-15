"""Editor Vídeo Sindical: importa a identidade visual (cores e logo) do site do sindicato ou do PDF da marca.

Sem IA: mede cores e procura imagens. O resultado é uma sugestão que a pessoa confere na janela.
"""
from __future__ import annotations

import re
import subprocess
import sys
import urllib.request
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import numpy as np

import editar

PASTA = editar.PERFIL_ARQ.parent
LOGO = PASTA / "logo-importado.png"
AGENTE = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) EditorVideoSindical/1.0"}
REDES_FECHADAS = ("instagram.com", "facebook.com", "fb.com", "tiktok.com", "x.com", "twitter.com", "linkedin.com")


# ------------------------------------------------------------------ cores

def cores_dominantes(rgb: np.ndarray, n: int = 3) -> list[str]:
    """As cores vivas que mais aparecem (ignora branco, preto, cinza e tons de pele lavados)."""
    px = rgb.reshape(-1, 3).astype(float) / 255
    mx, mn = px.max(1), px.min(1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    px = px[(sat > 0.35) & (mx > 0.15)] * 255
    if not len(px):
        return []
    q = (px // 24).astype(int)  # agrupa tons quase iguais; a cor devolvida é a média real do grupo
    chaves = q[:, 0] * 10000 + q[:, 1] * 100 + q[:, 2]
    _, grupo, conta = np.unique(chaves, return_inverse=True, return_counts=True)
    soma = np.zeros((len(conta), 3))
    np.add.at(soma, grupo.ravel(), px)  # uma passada só, em vez de uma máscara por grupo
    escolhidas: list[np.ndarray] = []
    for g in np.argsort(-conta, kind="stable")[:200]:
        cor = soma[g] / conta[g]
        if all(((cor - e) ** 2).sum() > 60 ** 2 for e in escolhidas):
            escolhidas.append(cor)
        if len(escolhidas) == n:
            break
    return ["#%02x%02x%02x" % tuple(int(round(x)) for x in c) for c in escolhidas]


def viva(hexa: str) -> bool:
    return bool(cores_dominantes(np.array([editar.rgb(hexa)], np.uint8)))


def cores_do_css(css: str) -> list[str]:
    """Cores vivas mais repetidas no CSS (#rrggbb, #rgb e rgb())."""
    achadas = []
    for h in re.findall(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", css):
        achadas.append("#" + (h if len(h) == 6 else "".join(c * 2 for c in h)).lower())
    for r, g, b in re.findall(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})", css):
        achadas.append("#%02x%02x%02x" % tuple(min(int(x), 255) for x in (r, g, b)))
    vivas = {c for c in set(achadas) if viva(c)}  # testa cada cor uma vez, não cada repetição
    return [c for c, _ in Counter(c for c in achadas if c in vivas).most_common(5)]


# ------------------------------------------------------------------ imagens (via ffmpeg, sem bibliotecas novas)

def para_png(origem: bytes | Path, destino: Path) -> tuple[int, int] | None:
    """Converte qualquer imagem (png, jpg, webp, ico) em PNG; devolve (largura, altura)."""
    entrada = ["-i", str(origem)] if isinstance(origem, Path) else ["-i", "-"]
    r = subprocess.run([editar.ffmpeg(), "-v", "error", "-y", *entrada, "-frames:v", "1", "-update", "1", str(destino)],
                       input=None if isinstance(origem, Path) else origem, capture_output=True, **editar.SEM_JANELA)
    return tamanho(destino) if r.returncode == 0 and destino.exists() else None


def tamanho(png: Path) -> tuple[int, int]:
    d = png.read_bytes()[16:24]  # cabeçalho IHDR do PNG
    return int.from_bytes(d[:4], "big"), int.from_bytes(d[4:], "big")


def pixels(img: Path) -> np.ndarray:
    px = editar.rgba(img, 200)
    return px[px[:, 3] > 128, :3]


# ------------------------------------------------------------------ site

class _Pagina(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tema, self.css, self.estilos, self.logos, self.icones, self.og = "", [], [], [], [], ""

    def handle_starttag(self, tag: str, attrs) -> None:
        a = {k: (v or "") for k, v in attrs}
        tudo = " ".join(a.values()).lower()
        if tag == "meta" and a.get("name", "").lower() in ("theme-color", "msapplication-tilecolor"):
            self.tema = self.tema or a.get("content", "")
        elif tag == "meta" and a.get("property", "").lower() == "og:image":
            self.og = a.get("content", "")
        elif tag == "link" and "stylesheet" in a.get("rel", "").lower():
            self.css.append(a.get("href", ""))
        elif tag == "link" and "icon" in a.get("rel", "").lower():
            self.icones.append((a.get("sizes", ""), a.get("href", "")))
        elif tag == "img" and "logo" in tudo:
            self.logos.append(a.get("src") or a.get("data-src") or "")
        if a.get("style"):
            self.estilos.append(a["style"])

    def handle_data(self, data: str) -> None:
        if "{" in data and ":" in data:  # <style> embutido
            self.estilos.append(data)


def baixar(url: str, limite: int = 3_000_000) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENTE), timeout=15) as r:
        return r.read(limite)


def de_site(url: str) -> dict:
    url = url.strip()
    if not urlparse(url).scheme:
        url = "https://" + url
    host = urlparse(url).netloc.lower()
    if any(host == d or host.endswith("." + d) for d in REDES_FECHADAS):
        return {"cores": [], "logo": "", "avisos": [
            "Instagram, Facebook e outras redes não deixam ler a página sem login. Use o site do sindicato ou o PDF "
            "da marca. Se não houver, salve a foto de perfil e escolha como logo."]}
    try:
        html = baixar(url).decode("utf-8", "replace")
    except Exception as e:  # site fora do ar, endereço errado, sem internet
        return {"cores": [], "logo": "", "avisos": [f"Não consegui abrir {url} ({e.__class__.__name__}). Confira o endereço."]}
    pg = _Pagina()
    pg.feed(html)
    css = "\n".join(pg.estilos)
    for href in pg.css[:4]:
        try:
            css += "\n" + baixar(urljoin(url, href), 1_000_000).decode("utf-8", "replace")
        except Exception:
            pass  # uma folha de estilo que não abre não impede o resto
    avisos, logo, tipo = [], "", ""
    eh_svg = lambda u: u.lower().split("?")[0].endswith(".svg")
    cores_svg = []  # logo vetorial: não dá para mostrar, mas as cores dele são as oficiais
    for u in [x for x in pg.logos if x and eh_svg(x)][:2]:
        try:
            cores_svg += cores_do_css(baixar(urljoin(url, u), 500_000).decode("utf-8", "replace"))
        except Exception:
            pass
    for m in list(re.finditer(r"<svg\b[^>]*>.*?</svg>", html, re.S | re.I))[:20]:  # logo desenhado na página
        if "logo" in m[0][:300].lower() or "logo" in html[max(m.start() - 300, 0):m.start()].lower():
            cores_svg += cores_do_css(m[0])
    icones = sorted(pg.icones, key=lambda i: -max((int(x) for x in re.findall(r"\d+", i[0])), default=0))
    candidatos = [(x, "logo") for x in pg.logos if x and not eh_svg(x)] + \
                 [(h, "ícone") for _, h in icones if not eh_svg(h)] + \
                 [("/apple-touch-icon.png", "ícone"), ("/favicon.ico", "ícone")] + ([(pg.og, "foto")] if pg.og else [])
    PASTA.mkdir(parents=True, exist_ok=True)
    for c, t in candidatos:
        try:
            tam = para_png(baixar(urljoin(url, c)), LOGO)
        except Exception:
            continue
        if tam and min(tam) >= (32 if t != "ícone" else 64):
            logo, tipo = str(LOGO), t
            if t == "foto":
                avisos.append("Não achei o logo no site; peguei a imagem de compartilhamento, que costuma ser uma foto. "
                              "Confira e, se não for o logo, escolha o arquivo no campo Logo.")
            elif tam[0] < 300:
                avisos.append(f"O logo achado é pequeno ({tam[0]}x{tam[1]} px) e pode ficar borrado no fim do vídeo. "
                              "Se tiver um arquivo melhor, escolha no campo Logo.")
            break
    if cores_svg and tipo != "logo":
        avisos.append("O logo do site é vetorial (SVG): usei as cores dele, mas o arquivo precisa ser escolhido à mão.")
    if not logo:
        avisos.append("Não achei o logo no site. Escolha o arquivo no campo Logo.")
    cores = ([pg.tema.lower()] if re.fullmatch(r"#[0-9a-fA-F]{6}", pg.tema) and viva(pg.tema) else [])
    cores += cores_svg + (cores_dominantes(pixels(Path(logo)), 6) if tipo in ("logo", "ícone") else []) + cores_do_css(css)
    return {"cores": list(dict.fromkeys(cores))[:8], "logo": logo, "avisos": avisos}


# ------------------------------------------------------------------ PDF

def de_pdf(caminho: Path) -> dict:
    import pypdfium2 as pdfium  # só quem importa PDF precisa dele
    from pypdfium2 import raw
    doc = pdfium.PdfDocument(str(caminho))
    amostra, maior = [], None
    for n in range(min(len(doc), 6)):
        pag = doc[n]
        amostra.append(pag.render(scale=0.5).to_numpy()[..., :3].reshape(-1, 3))
        for obj in pag.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
            try:
                bmp = obj.get_bitmap(render=True).to_numpy()
            except Exception:
                continue
            area = bmp.shape[0] * bmp.shape[1]
            if area > 64 * 64 and (maior is None or area > maior[0]) and 0.2 < bmp.shape[1] / bmp.shape[0] < 6:
                maior = (area, bmp)
    avisos, logo = [], ""
    if maior is not None:
        bmp = maior[1]
        fmt = {3: "bgr24", 4: "bgra"}.get(bmp.shape[2] if bmp.ndim == 3 else 1, "gray")
        PASTA.mkdir(parents=True, exist_ok=True)
        destino = LOGO
        r = subprocess.run([editar.ffmpeg(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", fmt, "-s",
                            f"{bmp.shape[1]}x{bmp.shape[0]}", "-i", "-", "-frames:v", "1", str(destino)],
                           input=np.ascontiguousarray(bmp).tobytes(), capture_output=True, **editar.SEM_JANELA)
        if r.returncode == 0:
            logo = str(destino)
            avisos.append("Peguei a maior imagem do PDF como logo; confira se é mesmo o logo.")
    if not logo:
        avisos.append("O logo do PDF é desenho vetorial ou não achei; escolha o arquivo no campo Logo.")
    cores = cores_dominantes(np.concatenate(amostra)[:, ::-1], 6)  # pdfium entrega BGR
    return {"cores": cores, "logo": logo, "avisos": avisos}


def par_de_cores(cores: list[str]) -> tuple[str | None, str | None]:
    """Cor principal = a primeira; cor de apoio = a primeira bem diferente dela (tons da mesma cor não servem)."""
    rgb = lambda h: np.array(editar.rgb(h), float)
    if not cores:
        return None, None
    apoio = next((c for c in cores[1:] if np.linalg.norm(rgb(c) - rgb(cores[0])) > 100 and rgb(c).max() > 110), None)
    return cores[0], apoio


def importar(origem: str) -> dict:
    o = origem.strip().strip('"')
    return de_pdf(Path(o)) if o.lower().endswith(".pdf") and Path(o).is_file() else de_site(o)


def autoteste() -> None:
    img = np.zeros((10, 10, 3), np.uint8)
    img[:6] = (200, 16, 46)        # vermelho da marca
    img[6:8] = (255, 255, 255)     # branco: ignora
    img[8:] = (255, 212, 0)        # amarelo de apoio
    assert cores_dominantes(img) == ["#c8102e", "#ffd400"], cores_dominantes(img)
    assert cores_do_css("a{color:#C8102E} b{color:#c8102e;background:#fff} c{color:rgb(0,90,170)}")[:2] == \
        ["#c8102e", "#005aaa"]
    pg = _Pagina()
    pg.feed('<meta name="theme-color" content="#c8102e"><link rel="stylesheet" href="/a.css">'
            '<img class="site-logo" src="/img/marca.png"><link rel="icon" sizes="192x192" href="/i.png">')
    assert (pg.tema, pg.css, pg.logos, pg.icones) == ("#c8102e", ["/a.css"], ["/img/marca.png"], [("192x192", "/i.png")])
    assert de_site("instagram.com/sindicato")["avisos"]
    assert par_de_cores(["#ed1d25", "#f14c52", "#f7941d"]) == ("#ed1d25", "#f7941d")
    assert par_de_cores(["#ed1d25", "#f14c52", "#3c1f21"]) == ("#ed1d25", None) and par_de_cores([]) == (None, None)
    print("autoteste identidade ok")


if __name__ == "__main__":
    autoteste() if sys.argv[1:] == ["--teste"] else print(importar(sys.argv[1]))
