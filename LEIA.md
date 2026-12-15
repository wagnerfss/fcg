# Editor Vídeo Sindical (versão básica)

Editor gratuito que roda no próprio computador. Pega um vídeo falado gravado em pé e:

1. transcreve a fala no próprio computador (Whisper);
2. tira as pausas e os respiros, medindo o volume do áudio;
3. põe a legenda, com até 3 palavras por vez;
4. escreve grande os trechos que você escolher, cada palavra na hora em que é dita;
5. acerta o volume para o padrão das redes (-14 LUFS) e segura 1,5 s de imagem parada no fim;
6. confere se sobrou algum respiro.

Sai em 1080x1920 (Reels, TikTok, Shorts), com no máximo 90 segundos.

## Jeito mais fácil: a janela (sem IA, sem custo)

Dois cliques no atalho **Editor Vídeo Sindical** (na área de trabalho ou nesta pasta):

1. **Escolher...** o vídeo (gravado em pé, até 90 segundos).
2. Em **Frases em destaque**, uma por linha, escritas como foram ditas. `*palavra*` sai colorida.
   Não sabe o que foi dito? Clique em **Ver o que foi dito**.
   Tem roteiro da skill **roteiro-video-sindical** (Fecha Com a Gente)? Clique em **Colar roteiro...** e cole o roteiro
   inteiro: os destaques saem dos textos de tela que a pessoa fala, o estilo sai do eixo temático e a fala do roteiro
   ajuda a legenda a acertar os nomes.
3. Se a legenda errar uma palavra, escreva em **Correções**: `errado=certo`.
4. Escolha o **estilo**: Convocação (letras em caixa colorida), Campanha (letras soltas) ou Informativo (legenda em tarja, mais sóbrio).
   Ou escolha **"Copiar de um vídeo de exemplo..."**: o editor lê legenda, destaque e ritmo de um vídeo que você gosta (arquivo ou link de Reels/TikTok/Shorts, baixado só para a análise e apagado depois) e cria o **"Meu estilo"**. Fonte exata, animações e efeitos não são copiados; as cores continuam as do sindicato. A cada vídeo novo a janela pergunta se quer atualizar esse estilo.

   **"Ver prévia"** mostra em segundos como ficam destaque, legenda e logo, com as faixas que o Instagram cobre marcadas. Legenda, destaque e logo ficam sempre fora delas; o canto do logo se escolhe em Dados do sindicato. A caixa **"Som quando o destaque aparece"** põe um efeito curto, gerado pelo próprio editor, no instante em que o destaque entra.
5. Na primeira vez, abra **Dados do sindicato** e preencha. O jeito mais fácil é **Importar do site ou PDF...**:
   cole o endereço do site do sindicato (ou escolha o PDF do manual de marca) e o editor sugere as cores e o logo.
   Confira e troque o que vier errado (clique na cor). Instagram e Facebook não funcionam (pedem login).
   Fica salva. O estilo não: ele é escolhido em cada vídeo.
6. **Editar vídeo**. O vídeo pronto fica ao lado do original, com `-editado` no nome.

Dúvidas: botão **Ajuda (F1)** na janela (abre o AJUDA.html no navegador). Letra pequena: botões **A+ / A−** no alto da janela.

Tudo roda no computador: nenhuma conta, assinatura ou IA paga. Na primeira vez baixa o reconhecimento de fala (1,6 GB, uma vez só).

## Pedir para uma IA (opcional)

"Edita o vídeo X com o editor vídeo sindical, destaca 'dia 25' e 'assembleia hoje'."

## Comandos

```bash
uv run editar.py "C:/caminho/video.mp4" --so-texto
```
Mostra a fala com os tempos, para escolher os destaques e ver o que a transcrição errou.

```bash
uv run editar.py "C:/caminho/video.mp4" --destaque "dia *25*" --destaque "assembleia *hoje*" --troca "chamar todo=chamar todo mundo"
```

| opção | o que faz |
|---|---|
| `--destaque "texto"` | trecho dito, escrito grande; `*palavra*` sai na cor |
| `--troca "de=para"` | corrige a transcrição (vale para várias palavras seguidas) |
| `--prompt "Fetraf, Contraf"` | nomes difíceis, para a transcrição acertar |
| `--cor "#e30613"` | cor do destaque (padrão laranja) |
| `--segura 1.5` | segundos de imagem parada no fim |
| `--limiar -35` | se cortar fim de palavra, use um número mais baixo; se sobrar respiro, mais alto |
| `--saida arquivo.mp4` | onde salvar (padrão: `<nome>-editado.mp4` ao lado do vídeo) |
| `--teste` | autoteste do programa |

## O que ainda não faz

Enquadrar pelo rosto, zoom automático, efeitos sonoros, trilha, animações (listas, selos), vídeo deitado
virando em pé com inteligência (hoje corta o centro), várias tomadas da mesma frase (ele mantém todas).

Fonte Anton: SIL Open Font License (`fontes/OFL.txt`).

## Gerar o instalador para outros computadores

```bash
uv run criar_instalador.py
```
Cria `dist/EditorVideoSindical-instalador.zip` (1,5 GB), já com o reconhecimento de fala. Quem recebe extrai o ZIP e dá dois cliques em `Instalar.cmd` (instruções no `LEIA-PRIMEIRO.txt` dentro do pacote). Precisa de internet só na instalação, para o Python e as bibliotecas.

## Publicar uma atualização

```bash
uv run publicar_atualizacao.py "o que mudou, em uma frase"
```
Envia a versão nova para o GitHub (github.com/wagnerfss/fcg). Quem instalou recebe o aviso ao abrir o editor e atualiza com um clique; cada arquivo é conferido pela impressão digital (SHA-256) antes da troca. Mudança no reconhecimento de fala ou no uv exige gerar e mandar o instalador de novo.
