<p align="center"><img src="ui/icone.png" width="160" alt="SABOR Convert"></p>

<h1 align="center">SABOR Convert</h1>

<p align="center">Conversor de áudio, vídeo e imagem para Windows, com visual inspirado no menu de canais do Wii.<br>Converte entre mais de 200 formatos usando o FFmpeg.</p>

---

## Download

Baixe o **SABOR Convert.exe** na página de [Releases](../../releases). É um arquivo só: não precisa instalar nada (nem Python, nem FFmpeg).

Requisito: Windows 10 ou 11 (usa o Microsoft Edge WebView2, que já vem no Windows).

## O que ele faz

- **Qualquer formato para qualquer formato**: vídeo (MP4, MKV, WEBM, AVI, MOV…), áudio (MP3, WAV, OGG, FLAC, AAC, OPUS…) e imagem (PNG, JPG, WEBP, GIF, ICO…), além de todos os outros formatos que o FFmpeg sabe gravar.
- **Capa no áudio**: ao tirar o áudio de um vídeo, o thumbnail do vídeo vira a capa do MP3/M4A/FLAC/OGG/OPUS.
- **Várias faixas de áudio**: em vídeos/áudios com mais de uma faixa (ex.: gravação do OBS com jogo + microfone), mostra as faixas e deixa escolher entre juntar tudo numa faixa só ou manter separado.
- **Pasta inteira**: converte todos os arquivos de uma pasta (e subpastas) de uma vez.
- **Onde salvar**: numa pasta de saída ou na mesma pasta do arquivo original (em Opções).
- **Truques entre tipos**: vídeo → GIF animado, vídeo → imagem (um quadro), áudio → vídeo com a onda sonora, imagem → vídeo.
- **Opções**: qualidade, resolução, cortar início/fim e conversão rápida "sem recodificar".
- Arraste arquivos ou pastas direto para a janela.

## Rodar pelo código

Precisa do [Python](https://www.python.org/downloads/) 3.10 ou mais novo.

```bash
pip install pywebview imageio-ffmpeg
python server.py
```

Para gerar o `.exe`, rode o **Gerar EXE.bat**. O arquivo sai em `dist\SABOR Convert.exe`.

## Feito com

Python, [pywebview](https://pywebview.flowrl.com/), [FFmpeg](https://ffmpeg.org/) e HTML/CSS/JS.

O `.exe` inclui o FFmpeg (licença GPL), na versão distribuída pelo projeto [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg).

---

<sub>Projeto de fã, sem ligação com a Nintendo. "Wii" é uma marca da Nintendo.</sub>
