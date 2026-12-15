# /// script
# requires-python = ">=3.10,<3.14"
# dependencies = ["faster-whisper>=1.1", "numpy>=1.26", "static-ffmpeg>=2.7", "pypdfium2>=4.30", "rapidocr>=3.4", "onnxruntime>=1.17", "yt-dlp>=2026.12.12"]
# ///
# shortcut: o yt-dlp fica na versão da instalação; quando as redes mudarem, suba a versão mínima acima e publique
"""Editor Vídeo Sindical: a janela. Escolha o vídeo, escreva os destaques e clique em Editar."""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk

import atualizar
import editar
import estilo_video
import identidade

COPIAR = "Copiar de um vídeo de exemplo..."
VIDEOS = [("Vídeos", "*.mp4 *.mov *.m4v *.mkv *.webm"), ("Todos", "*.*")]


def estilo_inicial() -> str:
    return estilo_video.NOME if estilo_video.NOME in editar.ESTILOS else "Campanha"

TITULO = "Editor Vídeo Sindical"
AJUDA = Path(__file__).with_name("AJUDA.html")


class Janela:
    def __init__(self, raiz: tk.Tk) -> None:
        self.raiz, self.fila, self.pronto = raiz, queue.Queue(), None
        self.perfil = editar.carregar_perfil()
        self.prompt = ""  # a fala do roteiro colado: ajuda a transcrição a acertar nomes
        raiz.title(TITULO)
        raiz.minsize(600, 0)
        raiz.maxsize(raiz.winfo_screenwidth(), raiz.winfo_screenheight() - 90)  # nunca passa da tela (barra de tarefas)
        # letra ajustável (A+/A−, Ctrl +/−): o Tkinter ignora o "aumentar texto" do Windows
        self.letra = int(self.perfil.get("letra", 10))
        self.fontes = {"texto": (0, "normal"), "titulo": (0, "bold"), "botao": (2, "bold"), "leitura": (1, "normal"),
                       "painel": (-1, "normal")}
        self.f = {k: tkfont.Font(family="Segoe UI", weight=w) for k, (_, w) in self.fontes.items()}
        self.aplicar_letra()
        q = ttk.Frame(raiz, padding=16)
        q.pack(fill="both", expand=True)

        topo = ttk.Frame(q)
        topo.pack(fill="x", pady=(0, 8))
        self.topo = topo
        ttk.Button(topo, text="Ajuda (F1)", command=self.ajuda).pack(side="right")
        ttk.Button(topo, text="A+", width=4, command=lambda: self.mudar_letra(1)).pack(side="right", padx=(0, 12))
        ttk.Button(topo, text="A−", width=4, command=lambda: self.mudar_letra(-1)).pack(side="right", padx=(0, 4))
        ttk.Label(topo, text="Tamanho da letra:").pack(side="right", padx=(0, 6))
        raiz.bind("<F1>", lambda _e: self.ajuda())
        for tecla, d in (("plus", 1), ("equal", 1), ("KP_Add", 1), ("minus", -1), ("KP_Subtract", -1)):
            raiz.bind(f"<Control-{tecla}>", lambda _e, d=d: self.mudar_letra(d))

        ttk.Label(q, text="1. Vídeo (gravado em pé, até 90 segundos)", font=self.f["titulo"]).pack(anchor="w")
        linha = ttk.Frame(q)
        linha.pack(fill="x", pady=(4, 12))
        self.video = tk.StringVar()
        ttk.Entry(linha, textvariable=self.video).pack(side="left", fill="x", expand=True)
        ttk.Button(linha, text="Escolher...", command=self.escolher).pack(side="left", padx=(8, 0))

        linha = ttk.Frame(q)
        linha.pack(fill="x")
        ttk.Label(linha, text="2. Frases em destaque (uma por linha; *palavra* sai colorida)",
                  font=self.f["titulo"]).pack(side="left")
        ttk.Button(linha, text="Colar roteiro...", command=self.colar_roteiro).pack(side="right")
        ttk.Label(q, text="Escreva exatamente como foi dito. Ex.: dia *25*", foreground="#666").pack(anchor="w")
        self.destaques = tk.Text(q, height=3, font=self.f["texto"])
        self.destaques.pack(fill="x", pady=(4, 12))

        ttk.Label(q, text="3. Correções da legenda (opcional; uma por linha, ex.: Itau=Itaú)",
                  font=self.f["titulo"]).pack(anchor="w")
        self.trocas = tk.Text(q, height=2, font=self.f["texto"])
        self.trocas.pack(fill="x", pady=(4, 12))
        for t in (self.destaques, self.trocas):  # Tab vai para o próximo campo, em vez de escrever um espaço
            t.bind("<Tab>", lambda e: (e.widget.tk_focusNext().focus_set(), "break")[1])
            t.bind("<Shift-Tab>", lambda e: (e.widget.tk_focusPrev().focus_set(), "break")[1])

        linha = ttk.Frame(q)
        linha.pack(fill="x", pady=(0, 12))
        ttk.Label(linha, text="4. Estilo:", font=self.f["titulo"]).pack(side="left")
        self.estilo = tk.StringVar(value=estilo_inicial())
        self.lista_estilos = ttk.Combobox(linha, textvariable=self.estilo, state="readonly", width=30)
        self.lista_estilos.pack(side="left", padx=8)
        self.lista_estilos.bind("<<ComboboxSelected>>", lambda _e: self.copiar_estilo() if self.estilo.get() == COPIAR else None)
        self.atualizar_estilos()
        self.som = tk.BooleanVar(value=self.perfil["som"])
        ttk.Checkbutton(linha, text="Som quando o destaque aparece", variable=self.som).pack(side="left", padx=8)

        # identidade é preenchida uma vez: fica recolhida, a não ser para quem ainda não preencheu
        self.b_sindicato = ttk.Button(q, command=self.mostrar_sindicato)
        self.b_sindicato.pack(anchor="w", pady=(0, 12))
        self.caixa = caixa = ttk.LabelFrame(q, text=" Dados do sindicato (ficam salvos para as próximas vezes) ",
                                            padding=10)
        self.amostras = {}
        linha = ttk.Frame(caixa)
        linha.pack(fill="x")
        for chave, nome in (("cor1", "Cor principal"), ("cor2", "Cor de apoio")):
            ttk.Label(linha, text=nome + ":").pack(side="left")
            b = tk.Button(linha, width=4, bg=self.perfil[chave], activebackground=self.perfil[chave], relief="solid",
                          bd=2, highlightthickness=3, highlightcolor="#000000", cursor="hand2",
                          command=lambda c=chave: self.trocar_cor(c))  # botão: o teclado alcança (Tab + Espaço)
            b.pack(side="left", padx=(6, 16))
            self.amostras[chave] = b
        ttk.Label(linha, text="(clique na cor para trocar)", foreground="#666").pack(side="left")
        ttk.Button(linha, text="Importar do site ou PDF...", command=self.importar).pack(side="right")
        linha = ttk.Frame(caixa)
        linha.pack(fill="x", pady=(8, 0))
        ttk.Label(linha, text="Logo:", width=16).pack(side="left")
        self.logo = tk.StringVar(value=self.perfil["logo"])
        ttk.Entry(linha, textvariable=self.logo).pack(side="left", fill="x", expand=True)
        ttk.Button(linha, text="Escolher...", command=self.escolher_logo).pack(side="left", padx=(8, 0))
        linha = ttk.Frame(caixa)
        linha.pack(fill="x", pady=(8, 0))
        ttk.Label(linha, text="Canto do logo:", width=16).pack(side="left")
        nomes = {v: k for k, v in editar.CANTOS.items()}
        self.canto = tk.StringVar(value=nomes.get(self.perfil["logo_pos"], "Em cima, à direita"))
        ttk.Combobox(linha, textvariable=self.canto, values=list(editar.CANTOS), state="readonly", width=22).pack(side="left")
        ttk.Label(linha, text="sempre fora da área que o Instagram cobre", foreground="#666").pack(side="left", padx=(8, 0))
        self.campos = {}
        for chave, nome, ex in (("chamada", "Chamada final:", "ex.: Vote dia 25"),
                                ("rede", "@ da rede social:", "ex.: @sindicato")):
            linha = ttk.Frame(caixa)
            linha.pack(fill="x", pady=(8, 0))
            ttk.Label(linha, text=nome, width=16).pack(side="left")
            self.campos[chave] = tk.StringVar(value=self.perfil[chave])
            ttk.Entry(linha, textvariable=self.campos[chave]).pack(side="left", fill="x", expand=True)
            ttk.Label(linha, text=ex, foreground="#666").pack(side="left", padx=(8, 0))

        self.acoes = linha = ttk.Frame(q)
        self.b_fala = ttk.Button(linha, text="Ver o que foi dito", command=lambda: self.rodar("fala"))
        self.b_fala.pack(side="left", anchor="s")
        self.b_previa = ttk.Button(linha, text="Ver prévia", command=lambda: self.rodar("previa"))
        self.b_previa.pack(side="left", anchor="s", padx=8)
        self.b_editar = tk.Button(linha, text="5. Editar vídeo", command=self.rodar, font=self.f["botao"],
                                  relief="flat", cursor="hand2", padx=24, pady=8, highlightthickness=3,
                                  highlightcolor="#000000", highlightbackground="SystemButtonFace")
        self.b_editar.pack(side="right")
        self.b_abrir = ttk.Button(linha, text="Abrir vídeo pronto", command=self.abrir, state="disabled")
        self.b_abrir.pack(side="right", anchor="s", padx=8)
        self.pintar_botao()

        self.barra = ttk.Progressbar(q, mode="indeterminate")  # só aparece enquanto trabalha
        self.log = tk.Text(q, height=4, font=self.f["painel"], wrap="word", state="disabled", bg="#f6f6f6",
                           relief="flat", padx=6, pady=4)
        # botões e painel presos embaixo: com letra grande a janela passa da tela e o resto é que encolhe
        self.log.pack(side="bottom", fill="x", before=self.topo)
        self.acoes.pack(side="bottom", fill="x", pady=(0, 8), before=self.topo)
        aberto = not (self.perfil["logo"] or self.perfil["chamada"] or self.perfil["rede"])
        self.mostrar_sindicato(aberto)
        self.escrever("Escolha um vídeo para começar. Na primeira vez, o editor baixa o reconhecimento de fala "
                      "(1,6 GB, uma vez só) e pode levar alguns minutos.")
        raiz.after(100, self.ler_fila)
        threading.Thread(target=lambda: self.fila.put(("atualizacao", atualizar.ha_nova())), daemon=True).start()

    # ---------------------------------------------------------------- ações

    def escolher(self) -> None:
        f = filedialog.askopenfilename(title="Escolha o vídeo",
                                       filetypes=VIDEOS)
        if f:
            self.video.set(f)
            tem = estilo_video.NOME in editar.ESTILOS
            if messagebox.askyesno(TITULO, "Quer copiar o estilo de outro vídeo de exemplo?\n\n"
                                   + ("Não: continua com o \"Meu estilo\" salvo." if tem else
                                      "Não: usa um dos estilos prontos.")):
                self.copiar_estilo()

    def atualizar_estilos(self, escolher: str = "") -> None:
        self.lista_estilos["values"] = list(editar.ESTILOS) + [COPIAR]
        if escolher:
            self.estilo.set(escolher)

    def copiar_estilo(self) -> None:
        self.estilo.set(estilo_inicial())
        jan = tk.Toplevel(self.raiz)
        jan.title("Copiar o estilo de um vídeo de exemplo")
        jan.transient(self.raiz)
        ttk.Label(jan, padding=(10, 10, 10, 4), justify="left",
                  text="Cole o link de um Reels, TikTok ou Shorts de que você gosta,\n"
                       "ou escolha um vídeo que já está no computador.").pack(anchor="w")
        link = tk.StringVar()
        campo = ttk.Entry(jan, textvariable=link, width=60)
        campo.pack(fill="x", padx=10)
        campo.focus_set()

        def comecar(origem: str) -> None:
            jan.destroy()
            self.ocupado(True)
            log = lambda m: self.fila.put(("log", m))

            def ir() -> None:
                try:
                    copiar = estilo_video.copiar_do_link if origem.startswith("http") else \
                        (lambda o, lg: estilo_video.copiar_estilo(Path(o), lg))
                    self.fila.put(("estilo", copiar(origem, log)))
                except BaseException as e:
                    self.fila.put(("erro", str(e) or e.__class__.__name__))
            threading.Thread(target=ir, daemon=True).start()

        def usar_link() -> None:
            if not link.get().strip().startswith("http"):
                messagebox.showinfo(TITULO, "Cole um link que comece com http, ou escolha um arquivo.", parent=jan)
                return
            comecar(link.get().strip())

        def arquivo() -> None:
            f = filedialog.askopenfilename(parent=jan, title="Vídeo de exemplo, com o estilo que você quer copiar",
                                           filetypes=VIDEOS)
            if f:
                comecar(f)

        linha = ttk.Frame(jan, padding=10)
        linha.pack(fill="x")
        ttk.Button(linha, text="Usar o link (Enter)", command=usar_link).pack(side="left")
        ttk.Button(linha, text="Escolher arquivo...", command=arquivo).pack(side="left", padx=8)
        ttk.Button(linha, text="Cancelar (Esc)", command=jan.destroy).pack(side="right")
        campo.bind("<Return>", lambda _e: usar_link())
        jan.bind("<Escape>", lambda _e: jan.destroy())

    def colar_roteiro(self) -> None:
        jan = tk.Toplevel(self.raiz)
        jan.title("Colar roteiro")
        jan.transient(self.raiz)
        ttk.Label(jan, text="Cole aqui o roteiro inteiro, como veio da IA (cabeçalho e tabela de cenas):",
                  padding=(10, 10, 10, 4)).pack(anchor="w")
        caixa = tk.Text(jan, width=80, height=20, font=self.f["texto"])
        caixa.pack(fill="both", expand=True, padx=10)
        jan.bind("<Escape>", lambda _e: jan.destroy())

        def usar() -> None:
            r = editar.ler_roteiro(caixa.get("1.0", "end"))
            if not (r["destaques"] or r["prompt"]):
                messagebox.showwarning(TITULO, "Não achei a tabela de cenas neste texto. Cole o roteiro inteiro.",
                                       parent=jan)
                return
            if r["destaques"]:
                self.destaques.delete("1.0", "end")
                self.destaques.insert("1.0", "\n".join(r["destaques"]))
            if r["estilo"]:
                self.estilo.set(r["estilo"])
            self.prompt = r["prompt"]
            self.escrever("Roteiro lido. Destaques: " + (", ".join(r["destaques"]) or "nenhum texto de tela que seja falado")
                          + (f". Estilo: {r['estilo']}." if r["estilo"] else "."))
            jan.destroy()

        ttk.Button(jan, text="Usar este roteiro (Ctrl+Enter)", command=usar).pack(pady=10)
        jan.bind("<Control-Return>", lambda _e: usar())
        caixa.focus_set()

    def mostrar_fala(self, texto: str) -> None:
        jan = tk.Toplevel(self.raiz)
        jan.title("A fala do vídeo")
        jan.transient(self.raiz)
        ttk.Label(jan, padding=(10, 10, 10, 4), justify="left",
                  text="Selecione com o mouse um trecho curto (1 a 4 palavras) e clique em \"Usar como destaque\".\n"
                       "Ele vai para o campo 2. Se a fala tiver palavra errada, corrija no campo 3 (errado=certo).").pack(anchor="w")
        caixa = tk.Text(jan, width=70, height=12, wrap="word", font=self.f["leitura"])
        caixa.insert("1.0", texto)
        caixa.bind("<Key>", lambda e: None if e.keysym in ("Left", "Right", "Up", "Down") or e.state & 4 else "break")
        caixa.pack(fill="both", expand=True, padx=10)  # só leitura, mas dá para selecionar e copiar

        def usar() -> None:
            try:
                trecho = " ".join(caixa.get("sel.first", "sel.last").split()).strip(".,!?;:")
            except tk.TclError:
                messagebox.showinfo(TITULO, "Selecione antes um trecho da fala com o mouse.", parent=jan)
                return
            atual = self.destaques.get("1.0", "end").strip()
            self.destaques.delete("1.0", "end")
            self.destaques.insert("1.0", (atual + "\n" if atual else "") + trecho)
            self.escrever(f"Destaque adicionado: {trecho}. Ponha *asteriscos* na palavra que deve sair colorida.")

        linha = ttk.Frame(jan, padding=10)
        linha.pack(fill="x")
        ttk.Button(linha, text="Usar como destaque (Enter)", command=usar).pack(side="left")
        ttk.Button(linha, text="Fechar (Esc)", command=jan.destroy).pack(side="right")
        caixa.bind("<Return>", lambda _e: (usar(), "break")[1])
        jan.bind("<Escape>", lambda _e: jan.destroy())

    def mostrar_previa(self, png: Path) -> None:
        jan = tk.Toplevel(self.raiz)
        jan.title("Prévia do vídeo")
        jan.transient(self.raiz)
        img = tk.PhotoImage(file=str(png))
        passo = max(1, -(-img.height() // max(self.raiz.winfo_screenheight() - 260, 300)))  # cabe na tela
        img = img.subsample(passo)
        rotulo = ttk.Label(jan, image=img)
        rotulo.image = img  # sem esta referência o Tk apaga a imagem
        rotulo.pack(padx=10, pady=(10, 4))
        ttk.Label(jan, padding=(10, 0), wraplength=img.width(), justify="left",
                  text="A prévia mostra o primeiro destaque (se houver) e um trecho com legenda. As faixas escuras mostram onde o Instagram "
                       "põe nome, texto e botões: legenda, destaque e logo ficam fora delas. "
                       "Para mudar o canto do logo, abra Dados do sindicato.").pack(anchor="w")
        linha = ttk.Frame(jan, padding=10)
        linha.pack(fill="x")
        ttk.Button(linha, text="Está bom: editar o vídeo", command=lambda: (jan.destroy(), self.rodar())).pack(side="left")
        ttk.Button(linha, text="Fechar (Esc)", command=jan.destroy).pack(side="right")
        jan.bind("<Escape>", lambda _e: jan.destroy())

    def importar(self) -> None:
        jan = tk.Toplevel(self.raiz)
        jan.title("Importar identidade")
        jan.transient(self.raiz)
        q = ttk.Frame(jan, padding=12)
        q.pack(fill="both", expand=True)
        ttk.Label(q, justify="left", text="Endereço do site do sindicato (ex.: www.sindicato.org.br)\n"
                  "ou o PDF do manual de marca. Instagram e Facebook não funcionam.").pack(anchor="w")
        origem = tk.StringVar()
        linha = ttk.Frame(q)
        linha.pack(fill="x", pady=8)
        campo = ttk.Entry(linha, textvariable=origem, width=60)
        campo.pack(side="left", fill="x", expand=True)
        campo.focus_set()

        def pdf() -> None:
            f = filedialog.askopenfilename(title="PDF da marca", filetypes=[("PDF", "*.pdf")], parent=jan)
            if f:
                origem.set(f)

        def ir() -> None:
            if not origem.get().strip():
                return
            self.escrever("Procurando cores e logo...")
            self.ocupado(True)
            threading.Thread(target=lambda: self.fila.put(("identidade", identidade.importar(origem.get()))),
                             daemon=True).start()
            jan.destroy()

        ttk.Button(linha, text="Escolher PDF...", command=pdf).pack(side="left", padx=(8, 0))
        ttk.Button(q, text="Importar", command=ir).pack()
        jan.bind("<Return>", lambda _e: ir())
        jan.bind("<Escape>", lambda _e: jan.destroy())

    def aplicar_identidade(self, r: dict) -> None:
        cor1, cor2 = identidade.par_de_cores(r["cores"])
        for chave, cor in (("cor1", cor1), ("cor2", cor2)):
            if cor:
                self.por_cor(chave, cor)
        if r["logo"]:
            self.logo.set(r["logo"])
        self.mostrar_sindicato(True)
        achou = [x for x, ok in (("cor principal", cor1), ("cor de apoio", cor2), ("logo", r["logo"])) if ok]
        msg = ("Achei: " + ", ".join(achou) + "." if achou else "Não achei cores nem logo.") + \
              "\nConfira em Dados do sindicato: clique numa cor para trocar." + \
              "".join("\n\n" + a for a in r["avisos"])
        self.escrever(msg.replace("\n\n", " ").replace("\n", " "))
        messagebox.showinfo(TITULO, msg)

    def escolher_logo(self) -> None:
        f = filedialog.askopenfilename(title="Escolha o logo", filetypes=[("Imagens", "*.png *.jpg *.jpeg"), ("Todos", "*.*")])
        if f:
            self.logo.set(f)

    def trocar_cor(self, chave: str) -> None:
        c = colorchooser.askcolor(self.perfil[chave], title="Escolha a cor")[1]
        if c:
            self.por_cor(chave, c)

    def por_cor(self, chave: str, cor: str) -> None:
        self.perfil[chave] = cor
        self.amostras[chave].config(bg=cor, activebackground=cor)
        self.pintar_botao()

    def aplicar_letra(self) -> None:
        for k, (extra, _) in self.fontes.items():
            self.f[k].configure(size=self.letra + extra)
        for nome in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):  # rótulos e botões ttk
            tkfont.nametofont(nome).configure(size=self.letra)

    def mudar_letra(self, passo: int) -> None:
        self.letra = max(9, min(16, self.letra + passo))
        self.aplicar_letra()
        self.raiz.update_idletasks()
        if self.raiz.winfo_y() + self.raiz.winfo_height() > self.raiz.winfo_screenheight() - 60:
            self.raiz.geometry(f"+{self.raiz.winfo_x()}+0")  # cresceu para baixo da tela: sobe a janela
        self.perfil["letra"] = self.letra
        editar.salvar_perfil(self.perfil)

    def ajuda(self) -> None:
        os.startfile(AJUDA)  # abre no navegador; ali dá para aumentar a letra (Ctrl +) e usar leitor de tela

    def pintar_botao(self) -> None:
        """O botão principal na cor do sindicato, com letra branca ou preta, a que for mais legível."""
        cor = self.perfil["cor1"]
        letra = "#ffffff" if editar.contraste("#ffffff", cor) >= editar.contraste("#000000", cor) else "#000000"
        self.b_editar.config(bg=cor, fg=letra, activebackground=cor, activeforeground=letra, disabledforeground="#777")

    def mostrar_sindicato(self, abrir: bool | None = None) -> None:
        """Abre ou fecha os dados do sindicato (sem argumento: inverte)."""
        abrir = not self.caixa.winfo_ismapped() if abrir is None else abrir
        if abrir:
            self.caixa.pack(fill="x", pady=(0, 12), after=self.b_sindicato)
        else:
            self.caixa.pack_forget()
        self.b_sindicato.config(text=("▾ " if abrir else "▸ ") + "Dados do sindicato (cores, logo, chamada final, @)")

    def atualizar(self, remota: dict) -> None:
        try:
            atualizar.aplicar(remota)
            self.fila.put(("atualizado", remota["versao"]))
        except Exception as e:
            self.fila.put(("erro", f"Não consegui atualizar ({e}). O editor continua na versão de antes."))

    def reabrir(self) -> None:
        aqui = Path(__file__).resolve().parent
        uvw = aqui / "uvw.exe" if (aqui / "uvw.exe").exists() else shutil.which("uvw")
        if uvw:
            subprocess.Popen([str(uvw), "run", "--python", "3.13", "--gui-script", "janela.py"], cwd=aqui)
        self.raiz.destroy()

    def abrir(self) -> None:
        if self.pronto:
            os.startfile(self.pronto)  # shortcut: só Windows, que é onde a janela é usada

    def rodar(self, modo: str = "editar") -> None:
        video = Path(self.video.get().strip().strip('"'))
        if not video.is_file():
            messagebox.showwarning(TITULO, "Escolha primeiro o vídeo.")
            return
        linhas = lambda t: [x.strip() for x in t.get("1.0", "end").splitlines() if x.strip()]
        trocas = [x for x in linhas(self.trocas) if "=" in x]
        destaques = linhas(self.destaques)
        self.perfil.update({k: v.get().strip() for k, v in self.campos.items()},
                           logo=self.logo.get().strip().strip('"'), logo_pos=editar.CANTOS[self.canto.get()],
                           som=self.som.get())
        editar.salvar_perfil(self.perfil)
        self.ocupado(True)
        threading.Thread(target=self.trabalho, args=(video, destaques, trocas, modo), daemon=True).start()

    def trabalho(self, video: Path, destaques: list[str], trocas: list[str], modo: str) -> None:
        log = lambda m: self.fila.put(("log", m))
        try:
            if modo == "previa":
                log("Montando a prévia (na primeira vez o editor ouve o vídeo, cerca de 1 minuto)...")
                self.fila.put(("previa", editar.editar(video, destaques, trocas, self.prompt, estilo=self.estilo.get(),
                                                       perfil=dict(self.perfil), log=log, so_previa=True)))
            elif modo == "fala":
                log("Ouvindo o vídeo (cerca de 1 minuto)...")
                palavras = editar.fala(video, self.prompt, trocas)
                self.fila.put(("fala", " ".join(p["txt"] for p in palavras)))
                self.fila.put(("fim", None))
            else:
                self.fila.put(("fim", editar.editar(video, destaques, trocas, self.prompt, estilo=self.estilo.get(), perfil=dict(self.perfil), log=log)))
        except BaseException as e:  # sys.exit dos erros do editar vira mensagem, não fecha a janela
            self.fila.put(("erro", str(e) or e.__class__.__name__))

    # ---------------------------------------------------------------- tela

    def ler_fila(self) -> None:
        while not self.fila.empty():
            tipo, valor = self.fila.get()
            if tipo not in ("log", "fala", "atualizacao"):
                self.ocupado(False)
            if tipo == "log":
                self.escrever(valor)
            elif tipo == "fala":
                self.mostrar_fala(valor)
            elif tipo == "previa":
                self.mostrar_previa(valor)
            elif tipo == "estilo":
                self.atualizar_estilos(estilo_video.NOME)
                self.escrever("Estilo copiado: " + "; ".join(valor))
                messagebox.showinfo(TITULO, "Pronto, criei o \"Meu estilo\" a partir do vídeo de exemplo:\n\n- "
                                    + "\n- ".join(valor) + "\n\nAs cores continuam as do sindicato.")
            elif tipo == "atualizacao":
                if valor and messagebox.askyesno(TITULO, f"Há uma versão nova do editor ({valor['versao']}):\n\n"
                                                 f"{valor.get('notas', '')}\n\nAtualizar agora? Leva poucos segundos."):
                    self.ocupado(True)
                    self.escrever("Atualizando o editor...")
                    threading.Thread(target=self.atualizar, args=(valor,), daemon=True).start()
            elif tipo == "atualizado":
                messagebox.showinfo(TITULO, f"Editor atualizado para a versão {valor}. Ele vai fechar e abrir de novo.")
                self.reabrir()
            elif tipo == "identidade":
                self.aplicar_identidade(valor)
            elif tipo == "erro":
                self.escrever(valor)
                messagebox.showerror(TITULO, valor[:600] + "\n\nDúvidas? Aperte F1 para abrir a Ajuda.")
            else:
                if valor:
                    self.pronto = valor
                    self.b_abrir.config(state="normal")
                    messagebox.showinfo(TITULO, f"Vídeo pronto! Clique em \"Abrir vídeo pronto\" para assistir.\n\nEle ficou em:\n{valor}")
        self.raiz.after(100, self.ler_fila)

    def escrever(self, m: str) -> None:
        self.log.config(state="normal")
        self.log.insert("end", m + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def ocupado(self, sim: bool) -> None:
        estado = "disabled" if sim else "normal"
        self.b_fala.config(state=estado)
        self.b_previa.config(state=estado)
        self.b_editar.config(state=estado)
        self.b_editar.config(text="Trabalhando..." if sim else "5. Editar vídeo")
        self.b_editar.config(bg="#d9d9d9") if sim else self.pintar_botao()  # cinza enquanto trabalha
        if sim:
            self.barra.pack(side="bottom", fill="x", pady=(0, 8), before=self.acoes)
            self.barra.start(12)
        else:
            self.barra.stop()
            self.barra.pack_forget()


def preparar() -> None:
    """Usado pelo instalador: baixa agora tudo o que o primeiro uso baixaria (ffmpeg, leitor de texto)."""
    print("ffmpeg:", editar.ffmpeg())
    import faster_whisper, pypdfium2, yt_dlp  # noqa: F401  (confirma que as bibliotecas instalaram)
    from rapidocr import RapidOCR
    RapidOCR()  # baixa os modelos do leitor de texto (uns 15 MB)
    print("modelo de voz no pacote:", editar.MODELO_LOCAL.is_dir())
    print("pronto")


if __name__ == "__main__":
    if sys.argv[1:] == ["--preparar"]:
        preparar()
        sys.exit()
    try:  # sem isso o Windows estica a janela em telas com escala (125%, 150%) e a letra fica borrada
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    raiz = tk.Tk()
    Janela(raiz)
    raiz.mainloop()
