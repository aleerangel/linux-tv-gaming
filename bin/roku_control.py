#!/usr/bin/env python3

import time
import sys
import socket
import re
import urllib.request
import urllib.error
import subprocess
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import settings  # noqa: E402

_CFG = settings.load_config()

CACHE_FILE = Path.home() / ".cache/linux-tv-gaming/roku_ip.txt"
CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)

SSDP_ADDR = "239.255.255.250"
SSDP_PORT = 1900

# Saídas de áudio carregadas do config.json
TV_AUDIO_SINK = _CFG["audio"]["tv_sink"]
DEFAULT_AUDIO_SINK = _CFG["audio"]["default_sink"]


SSDP_REQUEST = (
    "M-SEARCH * HTTP/1.1\r\n"
    f"HOST: {SSDP_ADDR}:{SSDP_PORT}\r\n"
    'MAN: "ssdp:discover"\r\n'
    "MX: 2\r\n"
    "ST: ssdp:all\r\n\r\n"
).encode("utf-8")


def discover_roku_ip(timeout=3):
    """Localiza uma Roku via SSDP sem travar em loop infinito."""
    sock = socket.socket(
        socket.AF_INET,
        socket.SOCK_DGRAM,
        socket.IPPROTO_UDP
    )

    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.settimeout(0.5)

    deadline = time.time() + timeout

    try:
        sock.sendto(SSDP_REQUEST, (SSDP_ADDR, SSDP_PORT))

        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
                response = data.decode("utf-8", errors="ignore")

                # Procura cabeçalho LOCATION ou resposta de dispositivo Roku
                if "roku" in response.lower() or ":8060" in response:
                    match = re.search(
                        r"LOCATION:\s*http://([^:/]+):8060",
                        response,
                        re.IGNORECASE
                    )

                    if match:
                        ip = match.group(1)
                        CACHE_FILE.write_text(ip)
                        return ip

                    # Fallback: pega o IP da origem do pacote
                    ip = addr[0]
                    CACHE_FILE.write_text(ip)
                    return ip

            except socket.timeout:
                continue

    finally:
        sock.close()

    # Fallback: varredura direta na sub-rede local
    return scan_local_subnet_for_roku()


def scan_local_subnet_for_roku():
    """Varre a sub-rede local em busca da porta 8060."""
    try:
        # Descobre o IP local da máquina
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()

        subnet = ".".join(local_ip.split(".")[:-1])

    except Exception:
        return None

    for i in range(1, 255):
        ip = f"{subnet}.{i}"

        if ip == local_ip:
            continue

        try:
            test_sock = socket.socket(
                socket.AF_INET,
                socket.SOCK_STREAM
            )

            test_sock.settimeout(0.03)

            result = test_sock.connect_ex((ip, 8060))
            test_sock.close()

            if result == 0:
                CACHE_FILE.write_text(ip)
                return ip

        except Exception:
            pass

    return None


def get_roku_ip():
    """Lê do cache ou descobre a Roku."""
    if CACHE_FILE.exists():
        ip = CACHE_FILE.read_text().strip()

        if ip:
            return ip

    return discover_roku_ip()


def query_endpoint(endpoint, retry=True):
    """Envia requisição GET para consultar estado atual da Roku (XML)."""
    ip = get_roku_ip()
    if not ip:
        return None

    url = f"http://{ip}:8060/{endpoint}"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            if resp.status == 200:
                return resp.read().decode("utf-8", errors="ignore")
    except (urllib.error.URLError, TimeoutError, OSError):
        if retry:
            CACHE_FILE.unlink(missing_ok=True)
            new_ip = discover_roku_ip()
            if new_ip and new_ip != ip:
                return query_endpoint(endpoint, retry=False)
    return None


def is_tv_powered_on():
    """Retorna True se a tela da Roku TV já estiver ligada (power-mode == PowerOn)."""
    xml = query_endpoint("query/device-info")
    if not xml:
        return False
    m = re.search(r"<power-mode>\s*([^<]+?)\s*</power-mode>", xml, re.IGNORECASE)
    if not m:
        return False
    return m.group(1).strip().lower() == "poweron"


def is_active_hdmi(hdmi_port):
    """Retorna True se a TV já estiver sintonizada na entrada `tvinput.<hdmi_port>`."""
    xml = query_endpoint("query/active-app")
    if not xml:
        return False
    return f"tvinput.{hdmi_port.lower()}" in xml.lower()


def send_command(endpoint, retry=True):
    """Envia requisição POST para a Roku."""
    ip = get_roku_ip()

    if not ip:
        print(
            "Erro: Nenhuma TV Roku encontrada na rede.",
            file=sys.stderr
        )
        return False

    url = f"http://{ip}:8060/{endpoint}"

    try:
        req = urllib.request.Request(
            url,
            data=b"",
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200

    except (urllib.error.URLError, TimeoutError, OSError):
        if retry:
            CACHE_FILE.unlink(missing_ok=True)

            new_ip = discover_roku_ip()

            if new_ip and new_ip != ip:
                return send_command(endpoint, retry=False)

        print(
            f"Falha ao comunicar com a Roku no IP {ip}",
            file=sys.stderr
        )

        return False


def set_audio_sink(sink):
    """
    Define o sink padrão do PipeWire/PulseAudio
    e move os aplicativos que já estão reproduzindo áudio.
    """
    try:
        # Define o novo sink padrão
        result = subprocess.run(
            ["pactl", "set-default-sink", sink],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            print(
                f"Erro ao mudar saída de áudio: "
                f"{result.stderr.strip()}",
                file=sys.stderr
            )
            return False

        # Descobre os aplicativos atualmente reproduzindo áudio
        result = subprocess.run(
            ["pactl", "list", "short", "sink-inputs"],
            capture_output=True,
            text=True
        )

        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if not line.strip():
                    continue

                # Formato típico:
                # 123 53 ... application ...
                parts = line.split()

                if not parts:
                    continue

                sink_input_id = parts[0]

                subprocess.run(
                    [
                        "pactl",
                        "move-sink-input",
                        sink_input_id,
                        sink
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )

        print(f"Saída de áudio: {sink}")
        return True

    except FileNotFoundError:
        print(
            "Erro: comando 'pactl' não encontrado.",
            file=sys.stderr
        )
        return False

    except Exception as e:
        print(
            f"Erro ao configurar saída de áudio: {e}",
            file=sys.stderr
        )
        return False


def _is_wireless_headset_awake(sink_name: str) -> bool:
    """
    Verifica indícios no sistema de que um headset sem fio com dongle USB está realmente ligado.
    1. Se `headsetcontrol` estiver instalado e suportar o modelo, usa `-b` (erro/offline = desligado).
    2. Verifica `/sys/class/power_supply/*` de escopo Device (bateria HID reportando online=0).
    Se o dongle não expuser telemetria de RF no kernel, assume True (disponível).
    """
    if "usb-" not in sink_name.lower():
        return True

    # 1. Tenta headsetcontrol (se instalado)
    try:
        hc = subprocess.run(
            ["headsetcontrol", "-b", "-c"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        out = hc.stdout.strip()
        if hc.returncode == 0 and out == "-1":
            return False
    except Exception:
        pass

    # 2. Verifica baterias HID em /sys/class/power_supply
    psy_root = Path("/sys/class/power_supply")
    if psy_root.is_dir():
        for psy in psy_root.iterdir():
            try:
                scope_file = psy / "scope"
                if not scope_file.exists() or scope_file.read_text().strip() != "Device":
                    continue
                name_lower = psy.name.lower()
                if "ucsi" in name_lower:
                    continue
                online_file = psy / "online"
                if online_file.exists() and online_file.read_text().strip() == "0":
                    return False
                present_file = psy / "present"
                if present_file.exists() and present_file.read_text().strip() == "0":
                    return False
            except Exception:
                pass

    return True


def get_available_sinks() -> list[str]:
    """Lista os sinks existentes no PipeWire cuja porta ativa não esteja marcada como 'not available'."""
    short_res = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True)
    if short_res.returncode != 0:
        return []

    all_sinks: list[str] = []
    for line in short_res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            all_sinks.append(parts[1])

    # Filtra sinks cuja porta ativa esteja explicitamente indisponível
    full_res = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True)
    unavailable: set[str] = set()
    if full_res.returncode == 0:
        cur_name = None
        active_port = None
        not_avail_ports: set[str] = set()
        for raw in full_res.stdout.splitlines():
            s = raw.strip()
            if s.startswith("Sink #"):
                if cur_name and active_port and active_port in not_avail_ports:
                    unavailable.add(cur_name)
                cur_name = None
                active_port = None
                not_avail_ports = set()
            elif s.startswith("Name:") or s.startswith("Nome:"):
                cur_name = s.split(":", 1)[1].strip()
            elif "not available)" in s or "indisponível)" in s:
                port_id = s.split(":", 1)[0].strip()
                not_avail_ports.add(port_id)
            elif s.startswith("Active Port:") or s.startswith("Porta ativa:"):
                active_port = s.split(":", 1)[1].strip()
        if cur_name and active_port and active_port in not_avail_ports:
            unavailable.add(cur_name)

    return [sk for sk in all_sinks if sk not in unavailable and _is_wireless_headset_awake(sk)]


def restore_or_fallback_audio(preferred_sink: str | None = None) -> bool:
    """
    Restaura `preferred_sink` se ele continuar conectado e ativo;
    caso contrário, escolhe automaticamente fone USB/BT disponível ou cai para o áudio interno.
    """
    avail = get_available_sinks()
    non_tv = [sk for sk in avail if sk != TV_AUDIO_SINK]

    if preferred_sink and preferred_sink in non_tv:
        return set_audio_sink(preferred_sink)

    # Prioriza fones Bluetooth ou USB conectados e acordados
    for sk in non_tv:
        if "bluez" in sk.lower() or "usb-" in sk.lower():
            return set_audio_sink(sk)

    if DEFAULT_AUDIO_SINK in non_tv:
        return set_audio_sink(DEFAULT_AUDIO_SINK)

    if non_tv:
        return set_audio_sink(non_tv[0])

    return set_audio_sink(preferred_sink or DEFAULT_AUDIO_SINK)

def launch_steam_big_picture():
    """Abre a Steam diretamente no modo Big Picture."""
    try:
        subprocess.Popen(
            ["steam", "-bigpicture"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )

        print("Steam Big Picture iniciada.")
        return True

    except FileNotFoundError:
        print(
            "Erro: comando 'steam' não encontrado.",
            file=sys.stderr
        )
        return False

    except Exception as e:
        print(
            f"Erro ao abrir Steam Big Picture: {e}",
            file=sys.stderr
        )
        return False


def turn_on_and_switch(hdmi_port, set_tv_audio=True):
    """
    Garante que a TV esteja ligada e na entrada HDMI desejada.
    - Se estiver desligada, envia PowerOn (com confirmação) e aguarda ligar.
    - Só envia troca de HDMI se ela ainda não estiver nessa entrada (evita piscar a tela).
    """
    if not get_roku_ip():
        subprocess.run(
            [
                "notify-send",
                "Roku TV não encontrada",
                "TV desligada da rede. Ative 'Início rápido da TV' em Sistema → Energia na TV.",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return False

    already_on = is_tv_powered_on()
    if not already_on:
        ok = send_command("keypress/PowerOn")
        if not ok:
            # Segunda tentativa rápida caso o Wi-Fi da Roku estivesse acordando do standby
            time.sleep(1.0)
            ok = send_command("keypress/PowerOn")
        if not ok:
            return False

        # Aguarda até ~5s a TV confirmar PowerOn
        deadline = time.time() + 5.0
        while time.time() < deadline:
            time.sleep(0.8)
            if is_tv_powered_on():
                break

    if not is_active_hdmi(hdmi_port):
        send_command(f"launch/tvinput.{hdmi_port}")
        if set_tv_audio:
            time.sleep(1.0)

    if set_tv_audio:
        set_audio_sink(TV_AUDIO_SINK)
    else:
        set_audio_sink(DEFAULT_AUDIO_SINK)
    return True


def main():
    if len(sys.argv) < 2:
        print(
            "Uso: roku_control.py [pc|steam|xbox|on|off|volup|voldown|mute|hdmi1|hdmi2|find]"
        )
        sys.exit(1)

    action = sys.argv[1].lower()

    if action == "find":
        CACHE_FILE.unlink(missing_ok=True)

        print("Buscando TV Roku na rede...")

        ip = discover_roku_ip()

        if ip:
            print(f"Roku encontrada no IP: {ip}")
        else:
            print(
                "Nenhuma Roku encontrada. "
                "Verifique se a TV está ligada/em stand-by "
                "na mesma rede."
            )

    elif action in ("pc", "notebook"):
        # Liga a TV, HDMI 1 e direciona áudio do notebook para a TV
        if turn_on_and_switch("hdmi1", set_tv_audio=True):
            print("TV ligada no HDMI 1 (Notebook) com áudio direcionado.")

    elif action in ("steam", "game", "on"):
        # Liga a TV, HDMI 1, direciona áudio e abre Steam Big Picture
        if turn_on_and_switch("hdmi1", set_tv_audio=True):
            launch_steam_big_picture()
            print("TV ligada no HDMI 1 com Steam Big Picture.")

    elif action in ("xbox",):
        # Liga a TV, HDMI 2 e mantém/restaura áudio padrão no notebook
        if turn_on_and_switch("hdmi2", set_tv_audio=False):
            print("TV ligada no HDMI 2 (Xbox).")

    elif action == "off":
        # Desliga a TV
        send_command("keypress/PowerOff")

        # Se estiver no Modo Jogo, executa a mesma reversão do F6
        game_state = Path("/tmp/game_mode_state.json")
        if game_state.exists():
            game_mode_script = Path(__file__).resolve().parent / "game_mode.py"
            subprocess.run([str(game_mode_script)], check=False)
        else:
            # Retorna o áudio com fallback inteligente (fone ativo -> áudio interno)
            restore_or_fallback_audio()

    elif action in ("voldown", "down", "diminuir", "abaixar", "vol-"):
        steps = 1
        if len(sys.argv) > 2:
            try:
                steps = int(sys.argv[2])
            except ValueError:
                steps = 1
        for i in range(steps):
            send_command("keypress/VolumeDown")
            if i < steps - 1:
                time.sleep(0.05)

    elif action in ("volup", "up", "aumentar", "vol+"):
        steps = 1
        if len(sys.argv) > 2:
            try:
                steps = int(sys.argv[2])
            except ValueError:
                steps = 1
        for i in range(steps):
            send_command("keypress/VolumeUp")
            if i < steps - 1:
                time.sleep(0.05)

    elif action in ("mute", "mutar"):
        send_command("keypress/VolumeMute")

    elif action.startswith("hdmi"):
        send_command(f"keypress/tvinput.{action}")

    else:
        print(f"Ação desconhecida: {action}")


if __name__ == "__main__":
    main()