# 🎮 Linux TV & Desk Gaming Setup (GNOME Wayland + Roku TV + Hybrid AMD)

Automação completa para alternar sem atrito entre **jogar no sofá (TV Roku via HDMI)**, **jogar na mesa (Monitor Ultrawide)** ou **jogar só na tela do notebook**, mantendo todos os monitores ligados no **GNOME Wayland (Fedora)**.

> **Nota:** Este repositório foi desenhado sob medida para o meu setup pessoal (notebook ASUS TUF a16 fa617xs Ryzen 9 7940HS + Radeon 780M iGPU + Radeon RX 7600S dGPU, 4 telas e Roku TV), mas todos os conectores, IDs de GPU e saídas de áudio estão centralizados no [`config.json`](config.json) para fácil adaptação.

---

## ✨ Problemas reais que este projeto resolve no Linux

1. **Jogos abrindo no monitor errado no GNOME Wayland:**
   - Combina **2 camadas** para cravar qualquer jogo (Steam, Proton, Wine `.exe`, Heroic Games Launcher / Rockstar Launcher) na tela certa **mantendo os 4 monitores ligados**:
     - **Camada 1 (`bin/x11_pin_monitor.py`):** daemon X11/XWayland que envia `_NET_WM_FULLSCREEN_MONITORS` direto ao Mutter assim que a janela do jogo nasce (cobrindo *splash screens* e janelas DX12/Vulkan que abrem segundos depois).
     - **Camada 2 (`gnome-extension/game-tv-mover@local`):** extensão nativa do GNOME Shell 50/51 que move janelas Wayland e XWayland dentro do compositor via `Meta.Window.move_to_monitor()`.
2. **Resolução duplicada (2x) no XWayland por causa de escala fracionária:**
   - Quando a tela embutida (`2560x1600`) usa escala quebrada (`1.333`), o GNOME dobra todo o framebuffer do XWayland (fazendo um monitor `3440x1440` parecer `6880x2880` pros jogos e derrubando o FPS).
   - Ao entrar no Modo Jogo, o script ajusta temporariamente a escala da tela embutida para `1.0` **mantendo os `2560x1600@240Hz` nativos** e compensando `+640px` nas coordenadas `x` dos monitores vizinhos (e restaura `1.333` ao sair).
3. **Controle automático da Roku TV (ECP na rede local, zero piscada à toa):**
   - Descobre o IP da Roku TV automaticamente via SSDP (sem IP fixo hardcoded).
   - Consulta `query/device-info` e `query/active-app`: liga a TV se estiver em standby e **só troca para o HDMI 1 se ela ainda não estiver nele** (evitando piscar a tela).
4. **Sincronização automática da Steam + GPU Dedicada:**
   - Injeta automaticamente o wrapper `game_launch.sh %command%` (`DRI_PRIME=1` + `MESA_VK_DEVICE_SELECT` + `gamemoderun`) em jogos recém-instalados na Steam (`localconfig.vdf` com backup automático).
5. **Praticidade de console ("Sofá / Zero teclado"):**
   - **Atalho no Controle (`Select + Start` por ~0,5s):** entra direto no Modo TV (ou restaura o PC ao segurar novamente), rodando em repouso com `0%` de CPU via `select()` em `/dev/input/event*`.
   - **Controle por Voz via Siri (iPhone / Apple Watch):** serviço em background (`bin/siri_server.py`) que escuta comandos via **relay HTTPS (`ntfy.sh`)** com tópico secreto gerado localmente (fora do Git) — funcionando em qualquer Wi-Fi ou 4G/5G sem precisar abrir porta no roteador (além de fallback HTTP local na porta `8787`).
   - **Modo Notebook automático:** se os monitores externos estiverem desconectados, pula o menu de escolha e já abre direto na tela do note corrigindo a escala.
   - **Não Perturbe automático** no GNOME durante a jogatina + **fallback inteligente de áudio** (volta para o fone USB/Bluetooth se disponível, ou cai para o áudio interno).

---

## ⌨️ Atalhos Configurados

| Atalho | Ação |
| :--- | :--- |
| **`F6`** | **Modo Jogo (Toggle):** abre seletor `TV` vs `PC` (timeout de 8s padrão para TV, ou entra direto no notebook se desconectado). Apertar `F6` novamente sai do Big Picture e restaura telas, escalas, áudio e notificações (mantendo a TV ligada). |
| **`Select + Start` (0,5s)** | **Toggle pelo Controle:** entra direto no Modo TV; segurar novamente executa a mesma restauração do `F6`. |
| **`F7`** | Liga a Roku TV no HDMI 1 e joga o áudio para a TV (sem abrir a Steam). |
| **`F8`** | Desliga a Roku TV e reverte automaticamente o Modo Jogo (se ativo) ou restaura o áudio com fallback inteligente. |
| **`F9` / `F10`** | Diminui / Aumenta o volume da Roku TV via rede. |

---

## 🚀 Instalação (ou restauração pós-formatação)

### Pré-requisitos (Fedora)
```bash
sudo dnf install python3 yad gamemode steam xorg-x11-server-utils pulseaudio-utils libnotify
sudo usermod -aG gamemode $USER
```

### Instalar em 1 comando
```bash
git clone https://github.com/aleerangel/linux-tv-gaming.git ~/Projetos/linux-tv-gaming
cd ~/Projetos/linux-tv-gaming
./install.sh
```
*(Na primeira vez que instalar a extensão do GNOME Shell, encerre a sessão do GNOME e entre novamente para ativar a Camada 2).*

### 🎙️ Configurando a Siri no iPhone
1. Gere e visualize suas URLs privadas no terminal (o tópico secreto fica salvo localmente em `~/.config/linux-tv-gaming/ntfy_topic` e nunca vai pro Git):
   ```bash
   ~/.local/bin/siri_server.py --info
   ```
2. No app **Atalhos** (*Shortcuts*) do iPhone:
   - Toque em **`+`** $\rightarrow$ **Adicionar Ação** $\rightarrow$ **"Obter Conteúdo de URL"** (*Get Contents of URL*, método `GET`).
   - Cole a URL HTTPS da ação desejada (ex.: `https://ntfy.sh/ltvg-.../publish?message=tv`).
   - Renomeie o atalho com a frase que você quer falar para a Siri (ex.: *"Jogar na TV"*, *"Jogar no PC"*, *"Sair do jogo"*, *"Desligar a TV"*).

*(Opcional — modo 100% LAN sem internet: o mesmo serviço também escuta em dual-stack IPv4/IPv6 na porta `8787` com token em `~/.config/linux-tv-gaming/siri_token`, exibido no `--info` caso seu roteador não isole dispositivos no Wi-Fi).*

---

## ⚙️ Adaptando para outro PC (`config.json`)

Edite o arquivo [`config.json`](config.json) na raiz:
- **`monitors`**: confira os nomes dos conectores com `gdctl show` (ex.: `HDMI-1`, `DP-1`, `eDP-2`).
- **`gpu.vulkan_device`**: confira o ID `vendor:device` da GPU dedicada com `lspci -nn | grep -iE "vga|display"` (deixe `""` se tiver apenas uma GPU).
- **`audio`**: confira os nomes das saídas com `pactl list short sinks`.

---

## 📂 Estrutura do Repositório

```text
├── config.json                        # Conectores, ID da GPU, saídas de áudio e timeouts
├── install.sh                         # Cria symlinks, registra atalhos F6-F10, extensão e systemd
├── bin/
│   ├── game_mode.py                   # Orquestrador principal (telas gdctl, Steam, Não Perturbe)
│   ├── roku_control.py                # Controle da Roku TV via SSDP/ECP + fallback de áudio
│   ├── x11_pin_monitor.py             # Camada 1: fixador X11 (_NET_WM_FULLSCREEN_MONITORS)
│   ├── controller_hotkey.py           # Daemon evdev para Select+Start no controle
│   ├── siri_server.py                 # Integração Siri (relay HTTPS ntfy.sh + webhook local 8787)
│   ├── sync_steam_launch_options.py   # Aplica game_launch.sh automaticamente em jogos novos da Steam
│   ├── game_launch.sh                 # Wrapper de GPU dedicada + gamemoderun + fixador de tela
│   └── settings.py                    # Leitor do config.json
├── config/
│   ├── gamemode.ini                   # Perfil Feral GameMode (governor performance + AMD DPM high)
│   └── systemd/
│       ├── controller-hotkey.service  # Unidade systemd --user do controle (gnome-session.target)
│       └── siri-webhook.service       # Unidade systemd --user do servidor Siri
└── gnome-extension/
    └── game-tv-mover@local/           # Camada 2: extensão nativa GNOME Shell 50/51 (Mutter)
```
