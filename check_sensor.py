"""
check_sensor.py
----------------
Diagnóstico completo del VLP-16 y reset del motor si es necesario.

Uso:
    python check_sensor.py                  # diagnóstico completo
    python check_sensor.py --reset-motor    # forzar RPM a 600 vía HTTP
    python check_sensor.py --set-rpm 600    # configurar RPM específico
    python check_sensor.py --status         # solo leer telemetría (RPM, temp)
"""

import argparse
import socket
import struct
import sys
import time
import urllib.request
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

PACKET_SIZE  = 1206
BLOCK_HEADER = 0xFFEE
SENSOR_VLP16 = 0x22
RETURN_MODES = {0x37: "Strongest", 0x38: "Last", 0x39: "Dual"}
SENSOR_IP    = "192.168.3.201"
PC_IP        = "192.168.3.4"


# ─── Telemetría vía UDP puerto 8308 ───────────────────────────────────────────

def read_telemetry(timeout: float = 3.0) -> dict:
    """
    Lee el paquete de telemetría del VLP-16 (puerto 8308).
    Retorna RPM real, temperatura, voltaje y timestamp GPS.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.settimeout(timeout)
    try:
        sock.bind((PC_IP, 8308))
        data, addr = sock.recvfrom(512)
        if len(data) < 512:
            return {"error": f"Paquete corto: {len(data)} bytes"}

        # Estructura del paquete de telemetría VLP-16 (512 bytes)
        # Bytes 0-3:   Timestamp NMEA (µs desde inicio del día)
        # Bytes 14-15: RPM del motor (uint16 LE, en centésimas de RPM)
        # Bytes 16-17: Temperature (uint16 LE, en centésimas de °C)

        # RPM: bytes 14-15, en centésimas de RPM
        rpm_raw  = struct.unpack_from('<H', data, 14)[0]
        rpm_real = rpm_raw / 100.0

        # Temperatura: bytes 198-199
        temp_raw = struct.unpack_from('<H', data, 198)[0]
        temp_c   = temp_raw / 100.0

        return {
            "rpm":         rpm_real,
            "rpm_raw":     rpm_raw,
            "temperature": temp_c,
            "source_ip":   addr[0],
            "pkt_size":    len(data),
        }
    except socket.timeout:
        return {"error": "Timeout — sensor no responde en puerto 8308"}
    except OSError as e:
        return {"error": str(e)}
    finally:
        sock.close()


# ─── Control vía HTTP (interfaz web del sensor) ───────────────────────────────

def set_motor_rpm(rpm: int, sensor_ip: str = SENSOR_IP) -> bool:
    """
    Configura el RPM del motor vía HTTP POST a la interfaz web del sensor.
    Equivale a cambiar el valor en http://192.168.3.201 y presionar Save.
    """
    url  = f"http://{sensor_ip}/cgi/setting"
    data = urllib.parse.urlencode({"rpm": str(rpm)}).encode()
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"  ⚠ HTTP POST fallido: {e}")
        return False


def reset_sensor(sensor_ip: str = SENSOR_IP) -> bool:
    """Envía señal de reset al sensor vía HTTP."""
    url = f"http://{sensor_ip}/cgi/reset"
    try:
        req = urllib.request.Request(url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"  ⚠ Reset HTTP fallido: {e}")
        return False


# ─── Diagnóstico completo ─────────────────────────────────────────────────────

def check(pc_ip: str = PC_IP, sensor_ip: str = SENSOR_IP,
          data_port: int = 2368, timeout: float = 4.0):

    print(f"\n{'='*55}")
    print(f"  DIAGNÓSTICO VLP-16")
    print(f"  Sensor: {sensor_ip}   PC: {pc_ip}:{data_port}")
    print(f"{'='*55}\n")

    # ── 1. Telemetría ─────────────────────────────────────────────────────────
    print("  [1/4] Leyendo telemetría (puerto 8308)...")
    tel = read_telemetry()
    if "error" in tel:
        print(f"        ⚠ {tel['error']}")
        print(f"        (El sensor puede seguir funcionando sin telemetría)")
    else:
        rpm  = tel["rpm"]
        temp = tel["temperature"]
        rpm_ok = 500 < rpm < 700

        print(f"        RPM actual:    {rpm:.1f}  {'✓' if rpm_ok else '✗ MOTOR DETENIDO'}")
        print(f"        Temperatura:   {temp:.1f} °C")

        if rpm == 0:
            print(f"\n  ⛔ MOTOR EN 0 RPM — causa probable:")
            print(f"     El campo 'Motor RPM' en la interfaz web está en 0.")
            print(f"     Solución: ejecutar  python check_sensor.py --reset-motor")
            print(f"     O entrar a http://{sensor_ip} y cambiar RPM a 600\n")

        elif rpm < 300:
            print(f"\n  ⚠ RPM muy bajo ({rpm:.0f}) — puede ser problema de alimentación")
            print(f"     Verificar voltaje en la Interface Box (debe ser 9-18V)\n")

    # ── 2. Puerto de datos 2368 ───────────────────────────────────────────────
    print("  [2/4] Esperando datos en puerto 2368...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    sock.settimeout(timeout)
    received = False
    try:
        sock.bind(("0.0.0.0", data_port))
        raw, addr = sock.recvfrom(PACKET_SIZE + 42)
        received = True
        print(f"        ✓ Paquete recibido de {addr[0]} ({len(raw)} bytes)")
    except socket.timeout:
        print(f"        ✗ Timeout {timeout}s — sin datos en puerto {data_port}")
        if "rpm" in tel and tel.get("rpm", 0) == 0:
            print(f"          → Normal: el motor está en 0 RPM, no hay datos LiDAR")
        else:
            print(f"          → Verificar firewall: puerto UDP {data_port}")
    except OSError as e:
        print(f"        ✗ Error de socket: {e}")
    finally:
        sock.close()

    if not received:
        if "rpm" in tel and tel.get("rpm", 0) == 0:
            print(f"\n  Diagnóstico: el motor está detenido (0 RPM).")
            print(f"  Ejecutar: python check_sensor.py --reset-motor")
        print(f"\n{'='*55}")
        return False

    # ── 3. Analizar paquete ───────────────────────────────────────────────────
    print(f"\n  [3/4] Analizando paquete UDP...")
    data = raw[-PACKET_SIZE:]
    return_mode = data[1204]
    sensor_type = data[1205]

    print(f"        Sensor:      0x{sensor_type:02X} "
          f"({'VLP-16 ✓' if sensor_type == SENSOR_VLP16 else '¿otro?'})")
    print(f"        Return mode: 0x{return_mode:02X} "
          f"({RETURN_MODES.get(return_mode, 'desconocido')} "
          f"{'✓' if return_mode == 0x37 else '⚠ esperado Strongest=0x37'})")

    valid_blocks = sum(
        1 for blk in range(12)
        if struct.unpack_from('<H', data, blk * 100)[0] == BLOCK_HEADER
    )
    print(f"        Bloques:     {valid_blocks}/12 "
          f"{'✓' if valid_blocks == 12 else '⚠'}")

    # ── 4. Tasa de paquetes ───────────────────────────────────────────────────
    print(f"\n  [4/4] Midiendo tasa de paquetes (2 segundos)...")
    sock2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock2.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock2.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock2.settimeout(0.5)
    count = 0
    t0 = time.time()
    try:
        sock2.bind(("0.0.0.0", data_port))
        while time.time() - t0 < 2.0:
            try:
                sock2.recvfrom(PACKET_SIZE + 42)
                count += 1
            except socket.timeout:
                pass
    finally:
        sock2.close()

    rate    = count / 2.0
    rpm_est = (rate / 75.4) * 60
    ok_rate = 600 < rate < 900

    print(f"        Paquetes/s:  {rate:.0f} (esperado ~754 a 600 RPM) "
          f"{'✓' if ok_rate else '⚠'}")
    print(f"        RPM estimado:{rpm_est:.0f} "
          f"{'✓' if 500 < rpm_est < 700 else '⚠'}")

    # ── Resumen ───────────────────────────────────────────────────────────────
    all_ok = received and valid_blocks == 12 and ok_rate
    print(f"\n{'='*55}")
    if all_ok:
        print(f"  ✓ SENSOR OK — listo para operar")
        print(f"    Próximo paso: python main.py --real")
    else:
        print(f"  ⚠ SENSOR CON ADVERTENCIAS — revisar items marcados")
    print(f"{'='*55}\n")
    return all_ok


# ─── Solo leer estado ─────────────────────────────────────────────────────────

def print_status(sensor_ip: str = SENSOR_IP):
    print(f"\n  Estado del sensor VLP-16 ({sensor_ip})")
    print(f"  {'─'*40}")
    tel = read_telemetry()
    if "error" in tel:
        print(f"  Telemetría: {tel['error']}")
    else:
        rpm  = tel["rpm"]
        temp = tel["temperature"]
        estado = "GIRANDO ✓" if rpm > 100 else "DETENIDO ✗"
        print(f"  Motor RPM:    {rpm:.1f}  [{estado}]")
        print(f"  Temperatura:  {temp:.1f} °C")
    print()


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Diagnóstico VLP-16")
    parser.add_argument("--ip",          default=SENSOR_IP, help="IP del sensor")
    parser.add_argument("--pc-ip",       default=PC_IP,     help="IP del PC")
    parser.add_argument("--port",        type=int, default=2368)
    parser.add_argument("--reset-motor", action="store_true",
                        help="Forzar RPM a 600 y reiniciar el motor")
    parser.add_argument("--set-rpm",     type=int, default=None,
                        help="Configurar RPM específico (ej: 600)")
    parser.add_argument("--status",      action="store_true",
                        help="Solo mostrar RPM y temperatura actuales")
    args = parser.parse_args()

    if args.status:
        print_status(args.ip)
        return

    if args.reset_motor or args.set_rpm is not None:
        rpm_target = args.set_rpm if args.set_rpm is not None else 600
        print(f"\n  Configurando motor a {rpm_target} RPM en {args.ip}...")

        ok = set_motor_rpm(rpm_target, args.ip)
        if ok:
            print(f"  ✓ RPM configurado a {rpm_target}")
        else:
            print(f"  ⚠ No se pudo configurar via HTTP")
            print(f"    Entrar manualmente a http://{args.ip}")
            print(f"    y cambiar Motor RPM a {rpm_target}")

        print(f"  Esperando 5s para que el motor arranque...")
        time.sleep(5)
        print_status(args.ip)

        if input("  ¿Ejecutar diagnóstico completo ahora? [s/N]: ").lower() in ("s","si","sí","y"):
            check(args.pc_ip, args.ip, args.port)
        return

    check(args.pc_ip, args.ip, args.port)


if __name__ == "__main__":
    main()
