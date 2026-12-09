<p align="center">
  <img src="snaplin/assets/icons/hicolor/scalable/apps/io.github.snaplin.SnapLin.svg" alt="SnapLin Logo" width="112" />
</p>

<h1 align="center">SnapLin</h1>

<p align="center">
  <strong>Snapshot + Linux</strong> — Captura de tela, anotações vetoriais em imagem e vídeo, biblioteca local e gravação MP4 para Linux (X11 e Wayland).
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
- **Editor Vetorial Não-Destrutivo (Imagem e Vídeo)**:
  - 13 ferramentas interativas (*Mover, Seta, Balão, Texto, Forma, Linha, Destaque, Desfoque/Tarja pixelada/suave/sólida, Caneta, Passo numerado, Carimbo, Lupa e Recorte*), Desfazer/Refazer ilimitado, estilos rápidos, sombra projetada, bordas e exportação para **PNG, JPEG, GIF, PDF vetorial e Clipboard**.
- **Gravador e Editor de Vídeo MP4 com Timeline Interativa**:
  - **Gravação isolada + HUD flutuante inteligente**: gravação via GStreamer em subprocesso dedicado (tela + microfone) com HUD que acopla automaticamente nas bordas da tela em modo horizontal ou vertical, botão de **silenciar/ativar microfone ao vivo** e atalhos globais de **Pausar/Retomar** (`Ctrl+Shift+P`) e **Encerrar** (`Ctrl+Shift+E`).
  - **Anotações temporais sobre vídeo (`✏️ Anotar Vídeo`)**: adicione desfoque, setas, balões, textos, destaques e formas com intervalo `[Início, Fim]` respeitado tanto na prévia quanto na renderização (`✓ Aplicar Anotações`, MP4 e GIF). Novas anotações herdam `IN → OUT` se você marcou um trecho customizado ou nascem automaticamente com **3,0s a partir do playhead**.
  - **Linha do tempo redimensionável com ícones de efeito/anotação**: arraste a barra divisória acima da timeline para ajustar a altura livremente (salva nas configurações). A faixa inferior exibe cada anotação/efeito empilhado com **ícone vetorial Cairo**; clique para selecionar e ir ao trecho, ou arraste as bordas/corpo para ajustar início e fim diretamente na timeline (mesmo fora do modo *Anotar Vídeo*).
  - **Zoom adaptativo da linha do tempo (`−` / `1.0×` / `+` e `Ctrl+Scroll`)**: a régua de tempo reajusta automaticamente o espaçamento e a granularidade dos intervalos (de `600s` até `0.1s` com *minor ticks* proporcionais), acompanhando o playhead durante a reprodução.
  - **Edição e exportação universal**: corte (`Cut`/`Trim`), duplicação, captura de frame, **Vídeo → GIF animado**, `Espaço` para Play/Pause instantâneo e presets de compressão MP4 (**H.264 Constrained Baseline**, `yuv420p`, FPS constante, **AAC-LC 44.1 kHz estéreo** e `faststart`) prontos para **WhatsApp, Discord e navegadores**.
- **Biblioteca Local e Arquivos Importados (Copy-on-Edit)**:
  - **Biblioteca**: busca por título ou tag, filtros por tipo (*Todos, Imagens, Vídeos*), ordenação por data de criação, alteração ou nome, agrupamento por data, alternância entre **Grade e Lista** e **zoom dos itens** (`Ctrl+Scroll`, `Ctrl++`, `Ctrl+-`, `Ctrl+0`).
  - **Arquivos Importados**: importe imagens, vídeos ou pastas inteiras do computador para editar no SnapLin sem nunca alterar os arquivos originais — qualquer edição cria automaticamente uma cópia em `~/Pictures/snapLin` e na Biblioteca.
- **Aba Exportações**: fila dedicada na barra superior do Editor com indicador de carregamento animado no tema do SnapLin durante compressões/exportações em segundo plano, comparação de tamanho antes/depois, cópia direta do arquivo e atalho para abrir a pasta de destino.
- **Bandeja do Sistema (System Tray) e Splash de Carregamento**: inicialização rápida com ícone nativo na bandeja contendo **ScreenShot**, **Vídeo**, **Abrir SnapLin**, **Configurações** e **Sair**.
- **Configurações Completas (ícone de Engrenagem)**:
  - Iniciar junto com o sistema (XDG Autostart) e manter ativo em segundo plano.
  - Pasta padrão de salvamento criada automaticamente em `~/Pictures/snapLin` (alterável a qualquer momento).
  - Atalhos globais personalizáveis para cada função de captura e controle de gravação.
  - Idioma (**Português do Brasil** e **English US**) com troca ao vivo e temas **Escuro** e **Claro**.

---

## Prévia do SnapLin

### Janela Principal de Captura
![Janela de Captura do SnapLin](docs/screenshots/capture-window.png)

### Editor Vetorial & Bandeja de Capturas Recentes
![Editor Vetorial do SnapLin](docs/screenshots/editor-window.png)

### Editor de Vídeo, Anotações Temporais & Timeline Interativa Redimensionável
![Editor de Vídeo e Timeline Interativa do SnapLin](docs/screenshots/video-editor-window.png)

### Arquivos Importados, Fila de Exportações & HUD Flutuante de Gravação
![Arquivos Importados, Exportações e HUD de Gravação do SnapLin](docs/screenshots/imported-and-exports.png)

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
git clone https://github.com/JMielli/snaplin.git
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
| `recording_pause` — Gravação (Pausar / Retomar) | `Ctrl+Shift+P` |
| `recording_stop` — Gravação (Encerrar) | `Ctrl+Shift+E` |

### Atalhos no Editor e Navegação
- `Espaço`: Reproduzir / Pausar vídeo aberto no Editor.
- `Ctrl+Z` / `Ctrl+Y`: Desfazer / Refazer anotações (imagem e vídeo).
- `Del` / `Backspace`: Excluir anotação selecionada.
- `Ctrl+C`: Copiar imagem editada ou arquivo de vídeo para o Clipboard.
- `Ctrl+Scroll` na timeline de vídeo: Zoom In / Zoom Out na linha do tempo.
- `Ctrl+Scroll`, `Ctrl++`, `Ctrl+-`, `Ctrl+0` na **Biblioteca** e em **Arquivos Importados**: ajustar o tamanho dos cartões/linhas.

> **Nota sobre Wayland:** por restrição de segurança do compositor Wayland, aplicativos não podem capturar atalhos globais de teclado diretamente via `XGrabKey`. No Wayland, associe o comando `snaplin --capture-action <função>` nos atalhos de teclado do próprio ambiente (GNOME/KDE).

---

## Guia para Desenvolvedores Futuros

Esta seção documenta a arquitetura interna, os padrões de código, os invariantes de segurança e o fluxo de testes do SnapLin para facilitar a evolução e manutenção do projeto.

### 1. Executando em Desenvolvimento

```bash
# Executar diretamente a partir do repositório (sem precisar reinstalar)
./bin/snaplin --show
./bin/snaplin --editor

# Verificar dependências do sistema via CLI
python3 -m snaplin.deps --check

# Executar a suíte completa de testes automatizados
python3 -m unittest discover -s tests -v

# Regenerar os screenshots determinísticos do README (docs/screenshots/*.png)
python3 scripts/generate_screenshots.py
```

### 2. Mapa de Arquitetura e Módulos

| Caminho | Responsabilidade |
| --- | --- |
| `snaplin/main.py` | Ponto de entrada (`Adw.Application`), ciclo de vida da bandeja, despacho de atalhos globais e roteamento CLI. |
| `snaplin/config.py` | `AppConfig`, perfis rápidos por modo (`ModeCaptureSettings`) e persistência atômica XDG em `~/.config/snaplin/config.json` (incluindo `editor_sidebar_width`, `editor_tray_height`, `video_timeline_height`, zoom de mídia e atalhos). |
| `snaplin/i18n.py` | Traduções `pt_BR` e `en_US` com função `tr(key, **kwargs)`. Todas as chaves devem manter paridade estrita entre os dois idiomas. |
| `snaplin/system.py` | Integração XDG Autostart, criação da pasta de capturas, sanitização de nomes ASCII (`sanitize_ascii_filename`), sufixos sem colisão (`next_copy_name`) e salvamento seguro de mídia. |
| `snaplin/deps.py` & `snaplin/installer_ui.py` | Detecção de gerenciador de pacotes (`apt`, `dnf`, `pacman`, `zypper`), verificação de dependências e instalador visual GTK4. |
| `snaplin/capture/` | Máquina de estados de captura (`base.py`), detecção X11/Wayland (`detector.py`), backends (`x11_backend.py`, `wayland_backend.py`), overlay multi-monitor com mira/lupa (`region_overlay.py`), posicionamento/acoplamento do HUD (`window_pos.py`) e atalhos globais (`hotkeys.py`). |
| `snaplin/models/` | Modelo vetorial não-destrutivo (`scene.py`: `Scene`, `Annotation` com `start_sec`/`end_sec`, `ImageEffects`), `CaptureFrame`/`Rect` (`frame.py`), `CaptureSpec` (`capture_spec.py`) e padrão Command simétrico (`commands.py`: `UndoStack`). |
| `snaplin/editor/` | Canvas GTK4 de imagem (`canvas_widget.py`), renderizador Cairo + PangoCairo 1:1 (`renderer.py`), efeitos de imagem (`effects.py`) e carimbos (`stamps.py`). |
| `snaplin/video/` | Gravador MP4 em subprocesso worker GStreamer (`recorder.py`: `--worker`), `remux_mp4_faststart`, `trim_video`, `cut_video_segment`, `compress_video`, `render_annotated_video`, `export_video_to_gif` e captura rolante (`scrolling.py`). |
| `snaplin/library/store.py` | Persistência SQLite (`SCHEMA_VERSION = 3`) com tabelas `captures` e `imported_files`, escrita atômica de `project.json` (imagem e vídeo) e recuperação de crash. |
| `snaplin/export/still.py` | Codificação e exportação PNG, JPEG, GIF, PDF vetorial e integração com Clipboard (X11/Wayland). |
| `snaplin/ui/` | Interface GTK4/Adwaita: fábricas reutilizáveis (`widgets.py`), janela de captura (`capture_window.py`), editor principal (`editor_window.py`), player/timeline de vídeo (`video_editor_widget.py`), biblioteca (`library_view.py`), arquivos importados (`imported_view.py`), fila de exportações (`exports_view.py`), configurações (`settings_window.py`), splash (`splash_window.py`), bandeja (`tray.py`) e estilos (`style.css`). |

### 3. Convenções de Engenharia e Padrões de UI

O repositório inclui guias operacionais em `.agents/skills/` (`snaplin-button-standards`, `snaplin-reuse-components` e `snaplin-tdd-testing`) que resumem as regras do projeto:

1. **Separe lógica pura de widgets GTK4**:
   - Cálculos de geometria, timeline, empilhamento de faixas, hit-testing, nomenclatura e acoplamento do HUD devem viver em funções puras de nível superior (ex.: `compute_default_annotation_span`, `choose_ruler_step`, `choose_ruler_sub_step`, `pack_annotation_lanes`, `compute_timeline_layout`, `pick_timeline_interaction`, `widget_to_video_coords`, `compute_hud_orientation`, `next_copy_name`) para permitir testes rápidos e headless sem servidor gráfico.
2. **Reutilize fábricas de UI (`snaplin/ui/widgets.py`)**:
   - Use `create_action_button`, `create_toggle_button`, `show_popover_menu`, `build_media_filter_buttons`, `build_view_mode_buttons` e `build_item_zoom_controls` em vez de duplicar boilerplate GTK4.
   - Ações secundárias devem ir em menus contextuais (`show_popover_menu`) para evitar barras sobrecarregadas.
3. **Armadilhas importantes do GTK4 / PyGObject**:
   - **`Gtk.FileChooserNative`**: sempre mantenha uma referência forte em Python (ex.: `self._active_chooser = chooser`) até o callback `response` disparar; caso contrário o coletor de lixo destrói o diálogo antes da escolha do usuário.
   - **Operações assíncronas (FFmpeg/GStreamer)**: execute em thread/subprocesso fora da main loop, desabilite botões durante a operação e reabilite via `GLib.idle_add` tanto em sucesso quanto em erro.
   - **`Gtk.SpinButton` antes de exportar**: chame `.update()` nos spinboxes antes de serializar a cena para garantir que valores digitados sem pressionar Enter sejam efetivados.
   - **Barra de espaço no Editor de Vídeo**: `EditorWindow._on_window_key_pressed` intercepta `Space` na fase `CAPTURE` para Play/Pause quando um vídeo está aberto — não dependa de `Space` para acionar botões focados na tela de vídeo.
   - **Renderização Cairo em Linux**: evite depender de fontes emoji no Toy Font API do Cairo (`cr.show_text`) para ícones de UI; prefira ícones vetoriais Cairo puros (como `draw_annotation_kind_icon` em `video_editor_widget.py`) ou `PangoCairo`.
4. **Internacionalização obrigatória**:
   - Todo texto visível e tooltip deve passar por `tr("...")` com chaves presentes em **ambos** `pt_BR` e `en_US` em `snaplin/i18n.py`. A paridade é validada automaticamente por `tests/test_settings_branding_i18n.py`.

### 4. Invariantes de Segurança e Estabilidade

Nunca enfraqueça os mecanismos abaixo ao modificar o projeto (todos são cobertos por `tests/test_security_fixes.py`):

- **Isolamento do gravador GStreamer**: `ScreenVideoRecorder` executa o pipeline GStreamer em um processo filho (`--worker`) comunicando-se via JSON em stdin/stdout, impedindo que alocações nativas de drivers VAAPI/Mesa corrompam o processo GTK4 principal.
- **Proteção contra injeção em pipelines GStreamer**: nunca interpole caminhos de arquivo diretamente em strings `Gst.parse_launch`; sempre vincule via `fsink.set_property("location", str(path))`.
- **Proteção FFmpeg / FFprobe**: mantenha `-protocol_whitelist file` em todas as invocações que leem arquivos locais e passe caminhos resolvidos com `-i` explícito.
- **Permissões e atomicidade**: arquivos de banco/configuração/projeto devem manter escrita atômica (`tempfile.NamedTemporaryFile` + `fsync` + `os.replace`) e permissões restritivas (`0o700` para diretórios, `0o600` para arquivos).

### 5. Suíte de Testes e Fluxo TDD

Novas funcionalidades e correções devem seguir o ciclo **Red → Green → Refactor** usando `unittest` padrão:

| Módulo de teste | Cobertura principal |
| --- | --- |
| `tests/test_video_editor.py` | Matemática da timeline, zoom/régua, *lane packing*, hit-testing, renderização Cairo dos 11 ícones vetoriais, playback/preroll GStreamer, `trim`/`cut`/compressão MP4 e burn-in temporal de anotações (blur + overlay). |
| `tests/test_scene_commands.py` | Serialização estrita de `Scene`, `UndoStack`, hit-test e auto-expansão do canvas. |
| `tests/test_renderer_export.py` | Renderização Cairo/PangoCairo das 13 ferramentas e exportação PNG/JPEG/GIF/PDF/Clipboard. |
| `tests/test_library_store.py` | Migrações SQLite (`v1 → v2 → v3`), CRUD, busca, arquivos importados, ordenação/agrupamento e nomes ASCII. |
| `tests/test_capture_state_machine.py` | Máquina de estados de captura, multi-monitor e backends X11/Wayland Portal. |
| `tests/test_recording_hud_and_shortcuts.py` | Acoplamento do HUD nas bordas com histerese, mute de microfone ao vivo e despacho de atalhos. |
| `tests/test_scrolling_stitch.py` | Costura vertical de página longa e ciclo de vida do worker de gravação. |
| `tests/test_settings_branding_i18n.py` | `AppConfig`, perfis por modo, paridade `pt_BR`/`en_US`, SVG/branding e classes CSS. |
| `tests/test_tray_splash_installer.py` | Instalador, symlink launcher, menu DBusMenu/StatusNotifierItem e splash. |
| `tests/test_security_fixes.py` | Arquivos temporários exclusivos, `-protocol_whitelist file`, permissões `0o600`/`0o700` e escaping `.desktop`. |
| `tests/test_deps.py` | Detecção de distro/gerenciador de pacotes e CLI `--check`. |

> **Atenção em pipelines GStreamer de teste:** não fixe `h264parse` em pipelines `videotestsrc` de teste (nem todo ambiente Linux tem esse plugin instalado); prefira `x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! video/x-h264,profile=constrained-baseline ! queue ! mux.`.
