# Editor Vídeo Sindical: instruções para a IA

Esta pasta tem um editor de vídeo falado em pé (Reels). Quando a pessoa pedir para editar um vídeo, use o
`editar.py` desta pasta. Fale em português simples e não mostre comandos nem logs para ela.

## Passo a passo

1. Rode tudo de dentro desta pasta, com caminho absoluto do vídeo entre aspas:
   `uv run editar.py "<VIDEO>" --so-texto`
   Mostra a fala com os tempos. Leia e procure palavras que a transcrição errou.
2. Escolha os destaques: 1 a 3 trechos curtos (1 a 3 palavras) que a pessoa DISSE e que resumem a mensagem
   (data, nome, número, pedido). Se ela já disse quais, use os dela. Marque com `*` a palavra que vai na cor.
3. Edite:
   `uv run editar.py "<VIDEO>" --destaque "dia *25*" --destaque "assembleia *hoje*" --troca "errado=certo"`
   - `--troca "de=para"` corrige a transcrição (vale para várias palavras seguidas).
   - `--estilo Convocação|Campanha|Informativo` muda o visual. Cores, logo, chamada final e @ vêm da identidade salva pela janela.
   - `--prompt "Fetraf, Contraf"` ajuda a transcrição com nomes difíceis (use antes do passo 1).
4. Leia a saída. Se aparecer "Ficaram N pausa(s) curta(s)", rode de novo com `--limiar -30` (mais alto que o
   automático corta mais); palavra com o fim cortado: `--limiar -40` (mais baixo corta menos).
5. Diga onde ficou o vídeo (`<nome>-editado.mp4`, ao lado do original), o que foi feito e o que a pessoa
   precisa conferir.

## Regras

- Nunca altere nem apague o vídeo original.
- Nada de texto na tela que a pessoa não disse.
- Na primeira vez o reconhecimento de fala é baixado (uns 1,6 GB), a não ser que tenha vindo no instalador.
- Precisa de `uv` e `ffmpeg` instalados. Faltou algum: explique e peça para instalar.
