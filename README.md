# Minimalist yt-dlp GUI

Uma interface **minimalista** para o [yt-dlp](https://github.com/yt-dlp/yt-dlp): só uma barra de endereço e um botão circular. Cole o link, veja a miniatura aparecer dentro do círculo e toque nele para baixar. O círculo vai se enchendo conforme o download avança.

<!-- Coloque aqui uma captura de tela do programa, por exemplo: -->
<!-- ![Captura de tela](docs/screenshot.png) -->

## Recursos

- **Interface mínima:** a barra de endereço e o círculo, e mais nada.
- **Prévia do vídeo:** ao colar o link, a miniatura aparece dentro do círculo, com título, canal e duração.
- **Animações suaves:** brilho na borda e leve aumento ao passar o mouse, efeito de mola ao clicar e preenchimento do círculo durante o download.
- **Vídeo ou áudio:** vídeo em MP4 compatível (H.264 + AAC) ou só o áudio em MP3.
- **Qualidade configurável:** melhor disponível, 1080p, 720p, 480p ou 360p, com reconversão opcional para máxima compatibilidade.
- **Primeiro uso automático:** o programa baixa sozinho o `yt-dlp` e o `ffmpeg`, **sem precisar de administrador**.
- **Atualização em um clique:** o botão de atualizar o yt-dlp fica nos ajustes.
- **Cancelável** a qualquer momento.
- **Leve e rápido para abrir:** feito em Rust com Tauri, o programa tem poucos MB.

## Instalação (para usuários)

**Requisitos:** Windows 10 ou 11 (64 bits) e conexão com a internet no primeiro uso. A janela usa o WebView2 da Microsoft, que já vem no Windows 11 e na maioria dos Windows 10 atualizados.

1. Baixe o arquivo `Minimalist yt-dlp GUI.exe` na aba [**Releases**](../../releases) deste repositório.
2. Abra o programa. No **primeiro uso**, o círculo mostra o progresso enquanto ele baixa o `yt-dlp` e o `ffmpeg` (algumas dezenas de MB). Isso acontece só uma vez.
3. Pronto. Cole um link e use.

### Aviso do Windows (SmartScreen)

Como o programa não tem assinatura digital paga, o Windows pode mostrar "O Windows protegeu seu PC". Isso é comum em programas pequenos. Para abrir, clique em **Mais informações** e depois em **Executar assim mesmo**.

Se preferir conferir a integridade do arquivo, compare o hash com o publicado na página da Release:

```powershell
Get-FileHash ".\Minimalist yt-dlp GUI.exe" -Algorithm SHA256
```

Às vezes antivírus acusam falso positivo em programas pequenos sem assinatura digital. Se isso o preocupar, o código-fonte está todo aqui e você pode gerar o seu próprio `.exe` (veja [Para desenvolvedores](#para-desenvolvedores)).

## Como usar

1. **Cole o link** do vídeo na barra, ou clique no ícone de colar. Se houver um link copiado quando o programa abre, ele já é colado sozinho.
2. A **miniatura** aparece no círculo, com o título logo abaixo.
3. **Toque no círculo** (ou aperte Enter na barra) para baixar.
4. Durante o download, o círculo se enche e mostra a porcentagem. **Tocar nele cancela.**
5. Ao terminar, o círculo mostra um ✓. **Tocar nele abre a pasta** do arquivo.

Os **ajustes** ficam no ícone de controles ao lado da barra:

| Opção | O que faz |
|---|---|
| Formato | Vídeo (MP4) ou Áudio (MP3) |
| Qualidade | Limite de resolução do vídeo |
| Reconverter para H.264 + AAC | Recodifica o vídeo para máxima compatibilidade (mais lento) |
| Salvar em | Pasta de destino (padrão: sua pasta *Vídeos*) |
| Atualizar yt-dlp | Baixa a versão mais recente do yt-dlp |

> Links de um vídeo dentro de uma playlist baixam **só aquele vídeo**. Já um link que seja apenas de playlist baixa a playlist inteira.

## Onde ficam os arquivos

| O quê | Onde |
|---|---|
| Ferramentas (yt-dlp, ffmpeg, ffprobe) | `%LOCALAPPDATA%\Minimalist yt-dlp GUI\tools` |
| Configurações | `%USERPROFILE%\.minimalist_ytdlp_gui.json` |
| Downloads | Pasta escolhida nos ajustes (padrão: *Vídeos*) |

O programa procura as ferramentas nesta ordem: pasta do programa, subpastas `tools` e `bin` ao lado dele, a pasta de ferramentas do usuário (a da tabela acima) e, por fim, o PATH do sistema. Se você já tem o `yt-dlp` e o `ffmpeg` instalados, ele os usa e não baixa nada.

## Desinstalar

Apague o `.exe` e a pasta `%LOCALAPPDATA%\Minimalist yt-dlp GUI`. Se quiser, apague também o arquivo de configurações citado acima. O programa não instala nada no sistema nem mexe no registro.

## Problemas comuns

**Um vídeo parou de baixar ou deu erro.** Os sites mudam com frequência e o yt-dlp precisa acompanhar. Abra os ajustes e clique em **Atualizar yt-dlp**.

**"Falha ao baixar as ferramentas".** Verifique a conexão, o firewall ou o antivírus. Você também pode colocar manualmente os arquivos `yt-dlp.exe`, `ffmpeg.exe` e `ffprobe.exe` na pasta de ferramentas indicada acima, ou numa pasta `tools` ao lado do programa.

**A janela não abre.** Instale o *WebView2 Runtime* da Microsoft (procure por esse nome no site da Microsoft) e tente de novo.

## Para desenvolvedores

O programa é feito em **Rust** com o [Tauri](https://tauri.app): a parte em Rust controla o yt-dlp e a interface é HTML, CSS e JavaScript puros.

**Para compilar você precisa de:**
- [Rust](https://rustup.rs) (instalado pelo `rustup`);
- Microsoft C++ Build Tools, com a opção "Desenvolvimento para desktop com C++";
- WebView2 (já vem no Windows 11);
- a CLI do Tauri: `cargo install tauri-cli --version "^2.0.0" --locked`.

**Rodar em modo de desenvolvimento:**

```bash
cargo tauri dev
```

**Testar a lógica (sem abrir a janela):**

```bash
cd src-tauri
cargo test
```

**Gerar o `.exe`:**

```bash
cargo tauri build --no-bundle
```

O arquivo sai em `src-tauri\target\release\minimalist-ytdlp-gui.exe`. O ícone usado é o `src-tauri\icons\icon.ico`.

**Estrutura:**

```
src/index.html              interface (HTML, CSS e JavaScript)
src-tauri/src/lib.rs        comandos em Rust (yt-dlp, downloads, ferramentas)
src-tauri/src/logic.rs      lógica pura e testes
src-tauri/tauri.conf.json   configuração da janela
src-tauri/capabilities/     permissões
src-tauri/icons/            ícones
```

A versão anterior, escrita em Python, continua disponível na branch `python-version`.

## Aviso legal

Este programa é uma interface para o yt-dlp e serve para uso pessoal. **Você é responsável por respeitar os direitos autorais e os termos de uso dos sites dos quais baixa conteúdo.** Baixe apenas o que você tem direito de baixar. O autor não se responsabiliza pelo uso indevido da ferramenta.

Este projeto **não é afiliado** ao YouTube, ao projeto yt-dlp, ao FFmpeg nem a qualquer plataforma de vídeo.

## Créditos e licenças de terceiros

O programa **não distribui** o yt-dlp nem o ffmpeg: ele os baixa dos sites originais (o yt-dlp do GitHub oficial do projeto e o ffmpeg do [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) ou, como alternativa, do [BtbN](https://github.com/BtbN/FFmpeg-Builds)). Cada um tem a sua própria licença, que vale para quem o utiliza:

- [yt-dlp](https://github.com/yt-dlp/yt-dlp)
- [FFmpeg](https://ffmpeg.org) (as builds usadas incluem componentes sob GPL)
- [Tauri](https://tauri.app)

## Licença

O código deste repositório é distribuído sob a licença **MIT**. Veja o arquivo [LICENSE](LICENSE).
