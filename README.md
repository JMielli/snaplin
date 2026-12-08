<p align="center">
  <img src="snaplin/assets/icons/hicolor/scalable/apps/io.github.snaplin.SnapLin.svg" alt="SnapLin Logo" width="112" />
</p>

<h1 align="center">SnapLin</h1>

<p align="center">
  <strong>Snapshot + Linux</strong> — Captura de tela, anotações vetoriais, biblioteca local e gravação de vídeo MP4 para Linux (X11 e Wayland).
</p>

<p align="center">
  <code>Linux X11 &amp; Wayland</code> • <code>GTK 4 / Libadwaita</code> • <code>Python 3.10+</code> • <code>PT-BR &amp; EN-US</code>
</p>

---

## Principais Recursos

- **Captura All-in-One, Imagem e Vídeo**:
  - **✦ All-in-One (Captura Inteligente)**: selecione primeiro a região ou janela na tela (com mira de precisão e lupa 4×) e escolha **depois**, no menu flutuante junto ao cursor, se deseja abrir no Editor, copiar para o Clipboard, gravar Vídeo MP4 ou capturar Página Longa.
  - **📷 Imagem e 🎥 Vídeo**: selecione **Região**, **Janela**, **Tela Cheia** (com suporte a múltiplos monitores) ou **Página Longa (Auto-Scroll)** com costura vertical automática.
- **Perfis Rápidos por Modo e Persistência Automática**:
  - Perfis rápidos contextualizados para cada modo (**All-in-One**, **Imagem** e **Vídeo**) cobrindo todos os tipos de seleção aplicáveis (*Região*, *Janela*, *Tela Cheia* e *Página Longa* para Imagem; *Região com/sem áudio*, *Janela* e *Tela Cheia* para Vídeo), com destaque visual para o perfil ativo.
  - Persistência imediata e independente por modo em `~/.config/snaplin/config.json` (modo ativo, perfil rápido, tipo de seleção, atraso, cursor, abrir no editor, clipboard, microfone e monitor), mantida mesmo após fechar o aplicativo ou reiniciar o computador.
- **Editor Vetorial Não-Destrutivo**: 13 ferramentas interativas (*Mover, Seta, Balão, Texto, Forma, Linha, Destaque, Desfoque/Tarja pixelada, Caneta, Passo numerado, Carimbo, Lupa e Recorte*), Desfazer/Refazer ilimitado, estilos rápidos, sombra projetada, bordas e exportação para **PNG, JPEG, GIF, PDF vetorial e Clipboard**.
- **Biblioteca Local Organizada**: busca por título ou tag, filtros por tipo (*Todos, Imagens, Vídeos*), ordenação por data de criação, alteração ou nome, agrupamento por data e alternância entre visualização em grade ou lista.
- **Gravador e Editor de Vídeo MP4**: gravação via GStreamer em subprocesso isolado (tela + microfone), janela flutuante com pausa/retomada, linha do tempo com alças **IN/OUT**, corte (`Cut`/`Trim`), captura de frame, **Vídeo → GIF animado** e presets de compressão MP4 com estimativa de tamanho e codificação universal (**H.264 Constrained Baseline**, `yuv420p`, FPS constante, **AAC-LC 44.1 kHz estéreo** e `faststart`) pronta para **WhatsApp, Discord e navegadores**.
- **Aba Exportações**: fila dedicada na barra superior do Editor com indicador de carregamento animado no tema do SnapLin durante compressões/exportações em segundo plano, comparação de tamanho antes/depois, cópia direta do arquivo e atalho para abrir a pasta de destino.
- **Bandeja do Sistema (System Tray) e Splash de Carregamento**: inicialização rápida com ícone nativo na bandeja contendo **ScreenShot**, **Vídeo**, **Abrir SnapLin**, **Configurações** e **Sair**.
- **Configurações Completas (ícone de Engrenagem)**:
  - Iniciar junto com o sistema (XDG Autostart).
  - Pasta padrão de salvamento criada automaticamente em `~/Pictures/snapLin` (alterável a qualquer momento).
  - Atalhos globais personalizáveis para cada função de captura.
  - Idioma (**Português do Brasil** e **English US**) com troca ao vivo.
  - Tema **Escuro** e **Claro**.

---

## Prévia do SnapLin

### Janela Principal de Captura
![Janela de Captura do SnapLin](docs/screenshots/capture-window.png)

### Editor Vetorial & Bandeja de Capturas Recentes
![Editor Vetorial do SnapLin](docs/screenshots/editor-window.png)

### Configurações (Sistema, Pasta de Capturas, Idioma, Tema e Atalhos)
![Configurações do SnapLin](docs/screenshots/settings-window.png)

### Carregamento Inicial (Splash) & Ícone na Bandeja do Sistema
![Splash e Ícone Tray do SnapLin](docs/screenshots/tray-and-splash.png)

---

## Requisitos do Sistema

### Ubuntu / Debian
```bash
sudo apt update
sudo apt install -y \
  python3 python3-gi python3-gi-cairo python3-pil \
  gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-pango-1.0 \
  gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-plugins-ugly gstreamer1.0-libav \
  ffmpeg xclip
```

> **Fedora / Arch Linux:** instale os pacotes equivalentes de `python3-gobject`, `gtk4`, `libadwaita`, `python3-pillow`, `gstreamer1` (base/good/ugly/libav), `ffmpeg` e `xclip`/`wl-clipboard`.

---

## Instalação Rápida

```bash
git clone https://github.com/SEU-USUARIO/snaplin.git
cd snaplin
./install.sh
```

> **Instalação automática de dependências:** ao executar `./install.sh`, o instalador verifica automaticamente todas as bibliotecas necessárias (`GTK 4`, `Libadwaita`, `PyGObject`, `PyCairo`, `Pillow`, `GStreamer`, `FFmpeg` e `xclip`/`wl-clipboard`) e instala o que estiver faltando via `apt`, `dnf`, `pacman` ou `zypper` (solicitando senha `sudo`/`pkexec` apenas se houver pacotes pendentes).
>
> Flags opcionais: `./install.sh --headless` (instalação somente via terminal) ou `./install.sh --skip-deps` (pula a verificação de pacotes do sistema).

O instalador realiza automaticamente:
1. Verificação e instalação das bibliotecas de sistema necessárias.
2. Encerramento seguro de instância antiga em segundo plano (em atualizações).
3. Criação da pasta padrão de capturas em `~/Pictures/snapLin` (com botão **Configurações** na tela final do instalador para alterá-la imediatamente, se desejar).
4. Instalação do comando `~/.local/bin/snaplin`, do ícone vetorial SVG e do atalho no menu de aplicativos (`io.github.snaplin.SnapLin.desktop`).

---

## Como Usar

Após instalar, abra o **SnapLin** pelo menu de aplicativos ou pelo terminal:

```bash
snaplin
```

> **Dica:** se `~/.local/bin` não estiver no seu `PATH`, adicione `export PATH="$HOME/.local/bin:$PATH"` ao seu `~/.bashrc` ou `~/.zshrc`.

### Modos de Captura e Perfis Rápidos

Ao alternar entre **All-in-One**, **Imagem** e **Vídeo**, o painel **Perfis rápidos** exibe predefinições específicas para o modo selecionado, e todas as suas preferências são salvas automaticamente por modo (mantidas entre reinicializações):

| Modo | O que faz | Perfis rápidos integrados |
| --- | --- | --- |
| **✦ All-in-One** | Seleciona a área ou janela primeiro e escolhe depois entre Imagem (Editor/Clipboard), Vídeo MP4 ou Página Longa | *Região Inteligente*, *Janela Inteligente*, *Região com Atraso (3s)*, *Tela Cheia Rápida* |
| **📷 Imagem** | Captura estática ou página rolante com atraso configurável e cópia opcional automática para o Clipboard | *Região para Clipboard*, *Janela para Editor*, *Tela Cheia (3s)*, *Página Longa (Auto-Scroll)* |
| **🎥 Vídeo** | Gravação em MP4 da área, janela ou tela inteira com opção de incluir cursor e áudio do microfone | *Região MP4 (Com Áudio)*, *Região MP4 (Sem Áudio)*, *Janela MP4*, *Tela Cheia MP4 (3s)* |

### Comandos CLI úteis
| Comando | Ação |
| --- | --- |
| `snaplin` | Inicia com tela de carregamento e ativa o ícone na bandeja do sistema |
| `snaplin --show` | Abre diretamente a janela principal de captura |
| `snaplin --editor` | Abre diretamente o Editor e a Biblioteca |
| `snaplin --settings` | Abre diretamente a janela de Configurações |
| `snaplin --capture` | Dispara uma captura rápida usando o último modo e configurações persistidas |
| `snaplin --capture-action <função>` | Dispara diretamente uma função específica de captura |
| `snaplin --background` | Inicia silenciosamente na bandeja aguardando atalhos |
| `snaplin --quit` | Encerra com segurança a instância em execução na bandeja |

### Atalhos Globais Padrão

| Função (`--capture-action`) | Atalho padrão (X11) |
| --- | --- |
| `all_in_one` — All-in-One (Captura Inteligente) | `Ctrl+Shift+S` |
| `image_region` — Imagem (Região) | `Ctrl+Shift+1` |
| `image_window` — Imagem (Janela) | `Ctrl+Shift+2` |
| `image_fullscreen` — Imagem (Tela Cheia) | `Ctrl+Shift+3` |
| `image_scrolling` — Imagem (Página Longa) | `Ctrl+Shift+4` |
| `video_region` — Vídeo MP4 (Região) | `Ctrl+Shift+5` |
| `video_fullscreen` — Vídeo MP4 (Tela Cheia) | `Ctrl+Shift+6` |

> **Nota sobre Wayland:** por restrição de segurança do compositor Wayland, aplicativos não podem capturar atalhos globais de teclado diretamente via `XGrabKey`. No Wayland, associe o comando `snaplin --capture-action <função>` nos atalhos de teclado do próprio ambiente (GNOME/KDE).

---

## Desenvolvimento e Testes

```bash
python3 -m unittest discover -s tests -v
```

### Estrutura do Projeto
- `snaplin/branding.py` e `snaplin/assets/`: identidade visual SVG do SnapLin.
- `snaplin/config.py`: persistência XDG de configurações (`~/.config/snaplin/config.json`), perfis rápidos por modo e atalhos.
- `snaplin/i18n.py`: tradução completa (`pt_BR` e `en_US`).
- `snaplin/system.py`: integração com XDG Autostart e pasta de capturas (`~/Pictures/snapLin`).
- `snaplin/capture/`: máquina de estados, backend X11, backend Wayland (XDG Desktop Portal + PipeWire), overlay multi-monitor com mira/lupa e gerenciador de atalhos globais.
- `snaplin/models/` e `snaplin/editor/`: modelo vetorial não-destrutivo, pilha Undo/Redo, 13 ferramentas, efeitos de imagem e renderização Cairo + PangoCairo.
- `snaplin/export/`: exportação PNG, JPEG, GIF, PDF e Clipboard.
- `snaplin/library/`: biblioteca SQLite com escrita atômica e recuperação automática.
- `snaplin/video/`: gravação MP4 via GStreamer, edição na linha do tempo, captura de frame, Vídeo → GIF e captura rolante.
- `snaplin/ui/`: janela principal, editor, biblioteca, aba de exportações (`exports_view.py`), configurações, splash screen e ícone tray (`StatusNotifierItem` + `DBusMenu`).
